"""Bounded complete-file evidence for N2. No identity or approval authority.

The trusted caller selects the path/root; this module proves only a stable read
through the observed EOF. It never substitutes another file or retries drift.
"""
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import stat

import platform_api as host

MAX_BYTES = 32 * 1024 * 1024
MAX_ROWS = 100000


class Held(ValueError):
    pass


def native_local_path(value):
    """Host-native lexical normalization; never identity or containment proof."""
    try:
        return host.native_local_path(value)
    except (ValueError, TypeError) as exc:
        raise Held(str(exc)) from exc


def _pairs(items):
    result = {}
    for key, value in items:
        if key in result:
            raise Held('Duplicate JSON key.')
        result[key] = value
    return result


def _constant(value):
    raise Held('Nonfinite JSON constant.')


def _stamp(s):
    if not stat.S_ISREG(s.st_mode) or not s.st_ino:
        raise Held('Source is not an identifiable regular file.')
    return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)


def _resolve(path, root):
    # A caller must supply an absolute exact file, never a prefix/glob. Reject
    # links/junctions rather than silently following a new source generation.
    path, root = Path(path), Path(root)
    if not path.is_absolute() or not root.is_absolute() or '..' in path.parts or '..' in root.parts:
        raise Held('Absolute canonical source and root are required.')
    for p in (path, *path.parents, root, *root.parents):
        s = p.lstat()
        if host.is_link(s):
            raise Held('Reparse or linked source path.')
    resolved, base = path.resolve(strict=True), root.resolve(strict=True)
    if not base.is_dir() or resolved == base or not resolved.is_relative_to(base):
        raise Held('Source is outside the selected root.')
    return resolved, base


def _validate(raw):
    if not raw or not raw.endswith(b'\n'):
        raise Held('Native source has no complete EOF boundary.')
    rows = 0
    # Explicit LF boundaries; bytes.splitlines treats other control bytes as
    # record separators and could conceal malformed source records.
    for line in raw.split(b'\n')[:-1]:
        if not line.strip():
            raise Held('Empty native record.')
        rows += 1
        if rows > MAX_ROWS:
            raise Held('Native record count exceeds bound.')
        row = json.loads(line.decode('utf-8'), object_pairs_hook=_pairs,
                         parse_constant=_constant)
        if not isinstance(row, dict):
            raise Held('Native record is not an object.')
    return rows


@dataclass(frozen=True)
class Snapshot:
    path: str
    root: str
    stamp: tuple
    handle_stamp: tuple
    raw: bytes
    sha256: str
    rows: int
    status: str = 'COMPLETE_FILE_NOT_AUTHENTICATED'


def read_complete(path, root):
    """Read a bounded complete JSONL file once; source drift always holds.

    File/path identity and size/timestamps must agree before and after read and
    parsing. The returned bytes are immutable and must be the matcher input.
    OSError/JSON/Unicode errors also mean refusal; callers must not use a prefix.
    """
    resolved, base = _resolve(path, root)
    before = _stamp(resolved.stat())
    if before[2] > MAX_BYTES:
        raise Held('Native source exceeds byte bound.')
    with resolved.open('rb') as stream:
        opened = _stamp(os.fstat(stream.fileno()))
        # This installed Windows Python reports different ctime values through
        # stat(path) and fstat(handle) for some newly written files. Compare each
        # API's ctime against itself; identity/size/mtime must match across APIs.
        if opened[:4] != before[:4]:
            raise Held('Source changed before open.')
        raw = stream.read(MAX_BYTES + 1)
        if len(raw) > MAX_BYTES or len(raw) != before[2]:
            raise Held('Source grew or shrank during read.')
        # read() reaches actual EOF; a newline-terminated prefix is insufficient.
        if stream.read(1):
            raise Held('Source appended during read.')
        rows = _validate(raw)
        if _stamp(os.fstat(stream.fileno())) != opened:
            raise Held('Open source changed during validation.')
        again, root_again = _resolve(path, root)
        if (again, root_again) != (resolved, base) or _stamp(again.stat()) != before:
            raise Held('Source path changed during validation.')
    return Snapshot(str(resolved), str(base), before, opened, raw,
                    hashlib.sha256(raw).hexdigest(), rows)


def recheck(snapshot):
    """Re-read current EOF and compare all evidence before a later operation.

    This is a point-in-time check, NOT an OS writer lock or atomic DB commit.
    Even a harmless append invalidates this snapshot. No silent refresh/rebind.
    The dataclass is evidence data; constructing one grants no authority.
    """
    if type(snapshot) is not Snapshot:
        raise Held('Expected snapshot evidence.')
    current = read_complete(snapshot.path, snapshot.root)
    if current != snapshot:
        raise Held('Source generation or bytes changed; obtain fresh evidence.')
    return current
