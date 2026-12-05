"""Presence-only probe of MCP tools/call request metadata (P-GALAXY F2 diagnosis).

Question it answers: does the client (Claude Desktop's shared "local:cairn" server
connection) send anything per call that could identify the calling chat?

Inert unless the flag file ~/.cairn/mcp-meta-probe.enabled exists (a regular file).
When enabled, each tools/call appends ONE line to ~/.cairn/mcp-meta-probe.jsonl with
key NAMES and value SHAPES only: never values, never arguments, never nested dumps.
  * Key names are emitted only if they match a bounded identifier grammar and carry
    no long letter+digit run (token-like); every other key is only counted. This is a
    heuristic, not a secret detector.
  * Client and tool are written only as exact reviewed names (_CLIENTS / the server's
    own tool names); anything else is "unknown" or "invalid". Length is checked first.
  * A value's shape is one of null/bool/number/string/uuid/local_uuid/object/array/other.
    "uuid" means only that the string is UUID-shaped, never that it is the caller's id.
  * Work is bounded before any value is inspected (at most _SCAN keys per object; the
    UUID test runs only on strings of exactly the UUID lengths).
  * The log is hard-capped. Every append happens under one non-blocking lock shared by
    all server processes; the size check and the single write share that lock. The log
    is never truncated, rotated or deleted; when full, lines are skipped.
  * Framing: under the lock, a non-empty log whose last byte is not a newline is never
    appended to, and a short write stops this process from appending again.
  * Reparse points (symlinks/junctions) at the flag, lock or log path are refused.
  * Any failure skips the line and is counted; the next written line carries
    skipped_before, so a missing line never means "no metadata was sent".
record() never raises and never touches the request or the tool call.
"""
import json
import os
import re
import stat
import sys
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path

CAP = 256 * 1024            # bytes; the log never grows past this
LINE_MAX = 4096             # one record, serialized
_SCAN = 64                  # keys examined per object, at most
_EMIT = 16                  # key names emitted per object, at most
_KEY = re.compile(r'[A-Za-z_$][A-Za-z0-9_.:/$-]{0,39}')
_TOKENISH = re.compile(r'(?=[A-Za-z0-9]{12})(?=[A-Za-z]*[0-9])(?=[0-9]*[A-Za-z])')
_UUID = re.compile(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}')
_CLIENTS = frozenset({"local-agent-mode-cairn", "claude-code", "claude-ai", "codex-mcp-client"})
_REPARSE = 0x400            # FILE_ATTRIBUTE_REPARSE_POINT

_skipped = 0
_reasons = {}
_poisoned = False           # set after a short write: this process never appends again
_write = os.write           # indirection so tests can simulate a short write


def _home():
    return Path.home() / ".cairn"


def _safe_key(k):
    if type(k) is not str or not _KEY.fullmatch(k):
        return False
    return not any(_TOKENISH.match(k, i) for i in range(len(k)))


def shape(v):
    if v is None:
        return "null"
    if type(v) is bool:
        return "bool"
    if type(v) in (int, float):
        return "number"
    if type(v) is str:
        if len(v) == 36 and _UUID.fullmatch(v):
            return "uuid"
        if len(v) == 42 and v.startswith("local_") and _UUID.fullmatch(v, 6):
            return "local_uuid"
        return "string"
    if type(v) is dict:
        return "object"
    if type(v) is list:
        return "array"
    return "other"


def summarize(obj, nested=False, skip=None):
    """Key names (bounded, filtered) and value shapes of ONE object, leaving out the key
    `skip`; optionally one more level for object values. Never values."""
    if type(obj) is not dict:
        return {"type": shape(obj)}
    pairs = ((k, v) for k, v in obj.items() if k != skip) if skip is not None else iter(obj.items())
    items = list(islice(pairs, _SCAN))
    keys, redacted = {}, 0
    for k, v in items:
        if len(keys) < _EMIT and _safe_key(k):
            entry = shape(v)
            if nested and entry == "object":
                entry = summarize(v, nested=False)
            keys[k] = entry
        else:
            redacted += 1
    out = {"type": "object", "keys": dict(sorted(keys.items())), "redacted": redacted}
    total = len(obj) - (1 if skip is not None and skip in obj else 0)
    if total > len(items):
        out["unscanned"] = total - len(items)
    return out


def _label(name, allowed):
    """Only an exact reviewed name is ever written; anything else is 'unknown' (a string)
    or 'invalid' (not a string). Length is bounded before any processing."""
    if type(name) is not str:
        return "invalid"
    if len(name) > 64:
        return "unknown"
    return name if name in allowed else "unknown"


def _client(name):
    if type(name) is str and len(name) <= 64:
        name = name.strip().lower()
    return _label(name, _CLIENTS)


def _not_reparse(path):
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return True
    if getattr(st, "st_file_attributes", 0) & _REPARSE or stat.S_ISLNK(st.st_mode):
        return False
    return stat.S_ISREG(st.st_mode)


def enabled():
    try:
        flag = _home() / "mcp-meta-probe.enabled"
        st = os.lstat(flag)
        return stat.S_ISREG(st.st_mode) and not (getattr(st, "st_file_attributes", 0) & _REPARSE)
    except OSError:
        return False


def _skip(reason):
    global _skipped
    _skipped += 1
    _reasons[reason] = _reasons.get(reason, 0) + 1


def _lock(fd):
    if sys.platform == "win32":
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)      # raises OSError when held elsewhere
    else:
        import fcntl
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _unlock(fd):
    try:
        if sys.platform == "win32":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_UN)
    except OSError:
        pass


def _append(data):
    """One bounded append under the shared lock. Returns a skip reason, or None.
    Framing: under the lock, an existing non-empty log whose last byte is not a newline
    (a torn tail from any process) is refused for good, so a later line can never be
    glued onto a fragment. Recovery of such a log is a separate, approved step."""
    global _poisoned
    if _poisoned:
        return "poisoned"
    home = _home()
    if not home.is_dir():
        return "no_home"
    lock_path, log_path = home / "mcp-meta-probe.lock", home / "mcp-meta-probe.jsonl"
    if not (_not_reparse(lock_path) and _not_reparse(log_path)):
        return "reparse_or_not_file"
    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOINHERIT", 0)
    lfd = os.open(lock_path, flags, 0o600)
    try:
        try:
            _lock(lfd)
        except OSError:
            return "locked"
        try:
            try:
                before = os.lstat(log_path)
                size = before.st_size
            except FileNotFoundError:
                before, size = None, 0
            if size + len(data) > CAP:
                return "cap"
            wflags = os.O_RDWR | os.O_APPEND | os.O_CREAT | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOINHERIT", 0)
            fd = os.open(log_path, wflags, 0o600)
            try:
                st = os.fstat(fd)
                if before is not None and (st.st_ino, st.st_dev) != (before.st_ino, before.st_dev):
                    return "swapped"           # path changed between check and open; write nothing
                if st.st_size + len(data) > CAP:
                    return "cap"
                if st.st_size:
                    os.lseek(fd, st.st_size - 1, os.SEEK_SET)
                    if os.read(fd, 1) != b"\n":
                        return "torn_tail"     # never append onto a fragment
                if _write(fd, data) != len(data):
                    _poisoned = True           # never truncated; this process stops appending
                    return "short_write"
            finally:
                os.close(fd)
        finally:
            _unlock(lfd)
    finally:
        os.close(lfd)
    return None


def record(params, client_name="", tool_names=()):
    """Called at the top of tools/call. Never raises; never changes the call."""
    global _skipped
    try:
        if not enabled():
            return
        params = params if type(params) is dict else {}
        line = {
            "v": 2,
            "utc": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "pid": os.getpid(), "ppid": os.getppid(),
            "client": _client(client_name),
            "tool": _label(params.get("name"), frozenset(tool_names)),
            "params": summarize(params, skip="_meta"),
            "meta_present": "_meta" in params,
            "meta": summarize(params.get("_meta"), nested=True) if "_meta" in params else None,
            "skipped_before": _skipped,
            "skip_reasons": dict(sorted(_reasons.items())),
        }
        data = (json.dumps(line, ensure_ascii=True, separators=(",", ":"), sort_keys=True) + "\n").encode("ascii")
        if len(data) > LINE_MAX:
            _skip("line_too_long")
            return
        reason = _append(data)
        if reason:
            _skip(reason)
        else:
            _skipped = 0
            _reasons.clear()
    except Exception:
        try:
            _skip("error")
        except Exception:
            pass
