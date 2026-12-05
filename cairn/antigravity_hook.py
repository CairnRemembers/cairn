"""
cairn/antigravity_hook.py — Cairn capture + orient for Google Antigravity (Gemini).

Antigravity runs hook commands from ~/.gemini/config/hooks.json, passing camelCase
JSON on stdin and reading ONE JSON object from stdout. Hooks are SYNCHRONOUS: the
agent waits for them. So this module is built like codex_hook.py — fail-open,
time-boxed, and incapable of breaking a chat:

  session-start  → inject a bounded Cairn orient (page one + newest protocol) via
                   {"injectSteps":[{"systemMessage":{"systemMessage": ...}}]}
  stop           → capture the conversation's new turns from the transcript

Capture mirrors Claude's turn_hook.py (read the transcript, save each user entry
and each reply with visible text, dedupe by the entry's own id) and Codex's
codex_hook.py (direct vault write under a wall-clock budget, content-free debug
log, CAIRN_CAPTURE=0 / ~/.cairn/CAPTURE_OFF mute).

Transcript (verified on disk 2026-11-21, Antigravity App 2.x):
  ~/.gemini/antigravity/brain/<conversationId>/.system_generated/logs/
      transcript.jsonl (large fields truncated) + transcript_full.jsonl (whole)
  one JSON object per step: step_index, type, source, content, thinking,
  tool_calls, model, ... — USER_INPUT (source USER_EXPLICIT) wraps the prompt in
  <USER_REQUEST>…</USER_REQUEST>; PLANNER_RESPONSE carries the real "model".

Session id: antigravity-<conversationId>. Account defaults to the registered
"Gemini" galaxy (override with CAIRN_ACCOUNT in the hook command's environment).
Dedupe tag: step:<step_index>, so a re-fired or timed-out Stop never writes the
same step twice and a missed turn is picked up on the next Stop.

Usage (human-facing):
  python -X utf8 -m cairn.antigravity_hook status
  python -X utf8 -m cairn.antigravity_hook install     # writes ~/.gemini/config/hooks.json
  python -X utf8 -m cairn.antigravity_hook uninstall   # removes only Cairn's entry
Hook entry points (Antigravity calls these):
  python -X utf8 -m cairn.antigravity_hook session-start
  python -X utf8 -m cairn.antigravity_hook stop

Stdlib only (Cairn law).
"""
from __future__ import annotations

import contextlib
import json
import hashlib
import os
import re
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

GEMINI_HOME   = Path.home() / ".gemini"
HOOKS_JSON    = GEMINI_HOME / "config" / "hooks.json"
BRAIN_ROOT    = GEMINI_HOME / "antigravity" / "brain"
CAIRN_HOME    = Path.home() / ".cairn"
DEBUG_LOG     = CAIRN_HOME / "antigravity_hook_debug.log"

HOOK_NAME     = "cairn"
DEFAULT_ACCOUNT = "Gemini"

# Hard caps. The hook process prints its JSON and exits when the cap is reached,
# whatever the worker thread is doing — a locked vault must never hold a chat.
STOP_BUDGET_SEC  = 6.0
START_BUDGET_SEC = 8.0
# hooks.json timeouts (seconds) sit above the internal caps as a backstop.
STOP_TIMEOUT_SEC  = 15
START_TIMEOUT_SEC = 20

TRUNC_QUERY    = 2000
TRUNC_PREVIEW  = 8000
ORIENT_MAX_CHARS   = 6000
PROTOCOL_MAX_CHARS = 3000

_DEBUG_REASONS = frozenset({
    "stdin is not a JSON object — skipped",
    "no conversationId — skipped",
    "transcript not found — skipped",
    "budget exhausted — partial capture, resumes next turn",
    "unhandled exception in capture",
    "unhandled exception in orient",
    "capture still running at cap — exited, resumes next turn",
    "orient still running at cap — injected nothing",
})


def _debug(reason: str) -> None:
    """Fixed, content-free reasons only — never payloads, text or tracebacks."""
    if reason not in _DEBUG_REASONS:
        reason = "unknown"
    try:
        CAIRN_HOME.mkdir(parents=True, exist_ok=True)
        with open(DEBUG_LOG, "a", encoding="utf-8") as f:
            f.write(f"{datetime.now(timezone.utc).isoformat()} {reason}\n")
    except Exception:
        pass


def _captured_off() -> bool:
    if os.environ.get("CAIRN_CAPTURE") == "0":
        return True
    try:
        return (CAIRN_HOME / "CAPTURE_OFF").exists()
    except Exception:
        return False


def _identity_env() -> None:
    """Label writes before the vault is imported: the registered Gemini galaxy
    (locks, since it is in accounts.json) and the antigravity harness. An
    explicit value in the hook's environment wins."""
    os.environ.setdefault("CAIRN_ACCOUNT", DEFAULT_ACCOUNT)
    os.environ.setdefault("CAIRN_HARNESS", "antigravity")


# ── transcript ────────────────────────────────────────────────────────────────
def _transcript_path(payload: dict) -> "Path | None":
    """Prefer transcript_full.jsonl (untruncated) beside the given path, then the
    given path, then the known brain/<id> location."""
    cands = []
    tp = payload.get("transcriptPath")
    if isinstance(tp, str) and tp.strip():
        p = Path(tp)
        cands += [p.with_name("transcript_full.jsonl"), p]
    cid = payload.get("conversationId")
    if isinstance(cid, str) and cid.strip():
        logs = BRAIN_ROOT / cid / ".system_generated" / "logs"
        cands += [logs / "transcript_full.jsonl", logs / "transcript.jsonl"]
    for c in cands:
        try:
            if c.is_file():
                return c
        except Exception:
            continue
    return None


_USER_REQUEST = re.compile(r"<USER_REQUEST>\s*(.*?)\s*</USER_REQUEST>", re.DOTALL)
_META_BLOCK   = re.compile(r"<(ADDITIONAL_METADATA|USER_SETTINGS_CHANGE)>.*?</\1>", re.DOTALL)


def user_text(content: str) -> str:
    """The prompt the person typed: the <USER_REQUEST> body, else the content
    with Antigravity's metadata blocks removed."""
    if not isinstance(content, str):
        return ""
    m = _USER_REQUEST.search(content)
    if m:
        return m.group(1).strip()
    return _META_BLOCK.sub("", content).strip()



def _rows(path, offset=0, deadline=float("inf")):
    with open(path, "rb") as stream:
        stream.seek(offset)
        while time.perf_counter() < deadline:
            line = stream.readline()
            if not line or not line.endswith(b"\n"):
                return
            try:
                row = json.loads(line)
            except (ValueError, UnicodeError):
                # A malformed interval cannot prove positional tool pairing.
                yield {"type": "INVALID"}, stream.tell()
                continue
            yield row if isinstance(row, dict) else {"type":"INVALID"}, stream.tell()
        _debug("budget exhausted — partial capture, resumes next turn")


def _tool(call, result, step, index):
    """One evidence pass per field; derive display text from the cleaned values."""
    from cairn.tool_evidence import evidence, ABSENT, canonical, INLINE_BYTES, PROCESS_BYTES
    from cairn.tool_preview import bounded_text
    from cairn.redact import scrub
    from uuid import uuid4
    opt_out = os.environ.get("CAIRN_NO_REDACT") == "1"

    def field(value):
        if not opt_out:
            return evidence(value)
        if value is ABSENT:
            return {"version":1, "status":"withheld", "reason":"missing"}, ABSENT
        raw = canonical(value).encode("utf-8")
        if len(raw) > PROCESS_BYTES:
            return {"version":1, "status":"withheld", "reason":"processing_ceiling"}, ABSENT
        proof = {"version":1, "length":len(raw), "sha256":hashlib.sha256(raw).hexdigest()}
        if len(raw) <= INLINE_BYTES:
            proof.update(status="full", value=value)
        else:
            proof.update(status="partial", preview=bounded_text(raw[:500].decode("utf-8", errors="ignore")+"…", 500))
        return proof, value

    output = ABSENT
    if "content" in result or "error" in result:
        output = result.get("content", "")
        if result.get("error"):
            output = {"content":output, "error":result["error"]}
    inp, clean_input = field(call.get("args", {}))
    out, clean_output = field(output)

    def display(value):
        if value is ABSENT:
            return None
        return value if isinstance(value, str) else canonical(value)

    query, preview = display(clean_input), display(clean_output)
    stamp = result.get("timestamp")
    stamp = stamp if isinstance(stamp, str) else ""
    return {
        "tool":call["name"] if opt_out else scrub(call["name"]),
        "input":inp, "output":out, "tool_use_id":None, "observation_id":str(uuid4()),
        "ts":stamp if opt_out else scrub(stamp),
        "query":bounded_text(query, 500), "preview":bounded_text(preview, 500),
        "query_status":inp.get("reason", "ok" if query else "empty"),
        "preview_status":out.get("reason", "ok" if preview else "empty"),
        "query_truncated":bool(query and len(query)>500),
        "preview_truncated":bool(preview and len(preview)>500),
        "latency_ms":None, "result_count":None,
        "source":"antigravity-transcript", "step":step, "call_index":index,
        "result_step":result.get("step_index"), "status":result.get("status", "MISSING"),
        "is_error":result.get("status") == "ERROR", "id_binding":"positional",
    }


def _turns(path, offset=0, deadline=float("inf"), background=None, done=()):
    """Stream complete visible turns; unclosed tool rounds resume on next Stop."""
    from cairn.hook import skip_tool
    tools = []; waiting = []; visible = None; previous = None
    background = dict(background or {})
    legacy_through = max(done, default=-1) if offset == 0 else -1
    row_start = offset
    usage = {}

    def turn(row, text, speaker, end, calls):
        used = dict(usage) if speaker == "agent" else {}
        if speaker == "agent":
            usage.clear()
        # Legacy nodes have step tags but no byte checkpoint. Delay all costly
        # evidence/redaction until the owning visible turn is known to be new.
        records = []
        if row["step_index"] not in done:
            for call, result, step, index, extra in calls:
                if time.perf_counter() >= deadline:
                    _debug("budget exhausted — partial capture, resumes next turn")
                    return None
                record = _tool(call, result, step, index)
                record.update(extra)
                records.append(record)
        return {"step":row["step_index"], "speaker":speaker, "text":text,
                "model":"human" if speaker == "user" else row.get("model") or "gemini-antigravity",
                "tools":records, "usage":used, "offset":end}

    for row, end in _rows(path, offset, deadline):
        step = row.get("step_index"); kind = row.get("type")
        if type(step) is not int or step < 0:
            # Do not pair a result across malformed input.
            return
        if previous is not None and step <= previous:
            return
        previous = step
        if waiting:
            call, callstep, index = waiting[0]
            if (kind == "GENERIC" and row.get("source") == "MODEL"
                    and step == callstep + index + 1 and row.get("status") in ("DONE","ERROR","RUNNING")):
                waiting.pop(0)
                if not skip_tool(call["name"]):
                    extra = {}
                    content = row.get("content")
                    match = re.search(r"Tool is running as a background task with task id: ([0-9a-f-]+/task-\d+)",
                                      content) if isinstance(content,str) else None
                    if match:
                        extra["task_id"] = match[1]
                        background[match[1]] = {"tool":call["name"], "step":callstep, "call_index":index}
                    tools.append((call, row, callstep, index, extra))
                if not waiting and visible is not None:
                    yield turn(visible, visible["content"], "agent", end, tools)
                    tools = []; visible = None
                row_start = end
                continue
            # Incomplete native results are not reassigned to another tool.
            for call, callstep, index in waiting:
                if not skip_tool(call["name"]):
                    tools.append((call, {}, callstep, index, {}))
            waiting = []
            if visible is not None:
                # Restart at this row on a later Stop; it has not been consumed.
                yield turn(visible, visible["content"], "agent", row_start, tools)
                tools = []; visible = None

        if kind == "USER_INPUT" and row.get("source") == "USER_EXPLICIT":
            if tools:
                # A new user boundary ends a tool-only response, without inventing prose.
                yield turn(tool_owner, "", "agent", row_start, tools)
                tools = []
            text = user_text(row.get("content"))
            if text:
                yield turn(row, text, "user", end, [])
        elif kind == "PLANNER_RESPONSE" and row.get("source") == "MODEL":
            for key in ("input_tokens", "output_tokens", "cache_read_tokens"):
                if type(row.get(key)) is int and row[key] >= 0:
                    usage[key] = usage.get(key, 0) + row[key]
            calls = row.get("tool_calls") or []
            if not isinstance(calls,list) or any(not isinstance(c,dict) or not isinstance(c.get("name"),str) for c in calls):
                return
            if calls:
                tool_owner = row
                waiting = [(c,step,i) for i,c in enumerate(calls)]
            text = row.get("content")
            if isinstance(text,str) and text.strip():
                if waiting:
                    visible = row
                else:
                    yield turn(row, text, "agent", end, tools)
                    tools = []
        elif kind == "SYSTEM_MESSAGE" and row.get("source") == "SYSTEM" and row.get("status") in ("DONE","ERROR"):
            content = row.get("content")
            if isinstance(content,str):
                for task, prior in list(background.items()):
                    if (re.search(r"(?<!\w)sender=" + re.escape(task) + r"(?=[\s>]|$)",content)
                            and 'Task id "' + task + '" finished with result:' in content):
                        if step <= legacy_through:
                            # Legacy capture did not create completion-only nodes.
                            # Track their closure without backfilling old tool work.
                            del background[task]
                            break
                        # Keep only lightweight background identity while replaying
                        # legacy steps; evidence is made when its owning turn is new.
                        tools.append(({"name":prior["tool"],"args":{}}, row, prior["step"], prior["call_index"],
                                      {"task_id":task, "source":"antigravity-background-completion"}))
                        if visible is None and not waiting:
                            yield turn(row, "", "agent", end, tools)
                            tools = []
                        del background[task]
                        break
        row_start = end
    # Without a visible final, leave tool rounds uncaptured and the durable
    # position before their first row. They will join the next visible reply.


def turns_from_transcript(path: Path) -> list[dict]:
    return list(_turns(path))


def _anchor(path, offset):
    with open(path, "rb") as stream:
        head = stream.read(min(offset,4096))
        stream.seek(max(0,offset-4096))
        tail = stream.read(min(offset,4096))
        if stream.tell() != offset:
            raise ValueError("source shortened")
    return hashlib.sha256(head + tail).hexdigest()


def _captured(vault, session, path):
    done = set(); checkpoint = (0,None); background = {}
    stat = path.stat()
    identity = f"{stat.st_dev}:{stat.st_ino}"
    for row in vault.conn.execute("SELECT tags,tool_calls FROM nodes WHERE session=? ORDER BY timestamp", (session,)):
        tags = json.loads(row[0] or "[]")
        done.update(int(t[5:]) for t in tags if isinstance(t,str) and re.fullmatch(r"step:\d+",t))
        for tool in json.loads(row[1] or "[]"):
            if isinstance(tool,dict) and isinstance(tool.get("task_id"),str):
                if tool.get("source") == "antigravity-background-completion":
                    background.pop(tool["task_id"],None)
                else:
                    background[tool["task_id"]] = tool
        meta = {t.split(":",1)[0]:t.split(":",1)[1] for t in tags if isinstance(t,str) and ":" in t}
        if meta.get("ag-file") and meta["ag-file"] != identity:
            raise ValueError("captured transcript identity changed")
        if meta.get("ag-file") == identity and meta.get("ag-offset","").isdigit():
            offset = int(meta["ag-offset"])
            if offset > checkpoint[0]:
                checkpoint = (offset,meta.get("ag-anchor"))
    offset, anchor = checkpoint
    if offset and (offset > stat.st_size or _anchor(path,offset) != anchor):
        raise ValueError("captured transcript boundary changed")
    return done, offset, background


def _captured_steps(vault, session: str) -> set:
    return {int(t[5:]) for (raw,) in vault.conn.execute("SELECT tags FROM nodes WHERE session=?", (session,))
            for t in json.loads(raw or "[]") if isinstance(t,str) and re.fullmatch(r"step:\d+",t)}


def _last_node_id(vault, session: str):
    row = vault.conn.execute("SELECT id FROM nodes WHERE session=? AND status='active' ORDER BY timestamp DESC LIMIT 1",
                             (session,)).fetchone()
    return row[0] if row else None


def capture(payload: dict, deadline: float, vault=None) -> int:
    if _captured_off():
        return 0
    if time.perf_counter() >= deadline:
        _debug("budget exhausted — partial capture, resumes next turn")
        return 0
    cid = payload.get("conversationId") if isinstance(payload,dict) else None
    if not (isinstance(cid,str) and re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}",cid)):
        _debug("no conversationId — skipped")
        return 0
    path = _transcript_path(payload)
    if path is None:
        _debug("transcript not found — skipped")
        return 0
    _identity_env()
    from cairn.vault import Vault, MicroNode
    vault = vault or Vault()
    # Cooperative writer lock makes step dedupe and node insertion atomic.
    old_timeout = vault.conn.execute("PRAGMA busy_timeout").fetchone()[0]
    written = 0
    try:
        vault.conn.execute("PRAGMA busy_timeout=" + str(max(0,min(100,int((deadline-time.perf_counter())*1000)))))
        vault.conn.execute("BEGIN IMMEDIATE")
        session = f"antigravity-{cid}"
        done, offset, background = _captured(vault,session,path)
        parent = _last_node_id(vault,session)
        stat = path.stat()
        for t in _turns(path,offset,deadline,background,done):
            if t is None:
                break
            if t["step"] in done:
                continue
            if time.perf_counter() >= deadline:
                _debug("budget exhausted — partial capture, resumes next turn")
                break
            if _captured_off():
                break
            # Scrub whole fields before truncation. A failed redactor leaves the
            # step uncommitted, so a later healthy Stop can recover its full text.
            from cairn.redact import scrub
            clean = (lambda value:value) if os.environ.get("CAIRN_NO_REDACT") == "1" else scrub
            text = clean(t["text"])
            # Fields were scrubbed once by evidence(); the Vault write gate
            # still scrubs the serialized record and readback verifies it.
            calls = json.dumps(t["tools"],ensure_ascii=False) if t["tools"] else None
            tags = ["antigravity","conversation",t["speaker"],f"step:{t['step']}",
                    f"ag-offset:{t['offset']}",f"ag-file:{stat.st_dev}:{stat.st_ino}",
                    "ag-anchor:"+_anchor(path,t["offset"])]
            usage=t["usage"]
            node=vault.write(MicroNode(session=session,kind="conversation_turn",query=text[:TRUNC_QUERY],
                output_preview=text[:TRUNC_PREVIEW],episodic_full=text if len(text)>TRUNC_PREVIEW else None,
                parent=parent,speaker=t["speaker"],model=t["model"],agent_role="worker",tags=tags,
                tool_calls=calls,tokens_in=usage.get("input_tokens"),tokens_out=usage.get("output_tokens"),
                tokens_cache_read=usage.get("cache_read_tokens")),commit=False)
            saved = vault.conn.execute("SELECT tags,tool_calls FROM nodes WHERE id=?", (node.id,)).fetchone()
            if not saved or json.loads(saved[0]) != tags or saved[1] != calls:
                raise ValueError("capture write gate changed representation")
            parent=node.id;done.add(t["step"]);written+=1
        vault.conn.commit()
        return written
    finally:
        if vault.conn.in_transaction:
            vault.conn.rollback()
        vault.conn.execute("PRAGMA busy_timeout="+str(old_timeout))


# ── orient ────────────────────────────────────────────────────────────────────
def orient_text(account: str = "") -> str:
    """Bounded orient: live page one for the galaxy + the newest compiled protocol."""
    _identity_env()
    account = account or os.environ.get("CAIRN_ACCOUNT") or DEFAULT_ACCOUNT
    parts = ["CAIRN memory (local vault) — injected at session start by Cairn's Antigravity hook.",
             f"ACTIVITY SCOPE: galaxy {account!r}"]
    try:
        from cairn.book import page_one
        from cairn.vault import Vault
        parts.append(page_one(Vault(), account=account).strip())
    except Exception:
        p1 = CAIRN_HOME / "PAGE_ONE.md"
        if p1.exists():
            parts.append(p1.read_text(encoding="utf-8", errors="replace").strip())
    try:
        protos = list((CAIRN_HOME / "protocols").glob("*/PROTOCOL.md"))
        if protos:
            newest = max(protos, key=lambda p: p.stat().st_mtime)
            body = newest.read_text(encoding="utf-8", errors="replace")
            parts.append("== last session's protocol (truncated) ==\n" + body[:PROTOCOL_MAX_CHARS])
    except Exception:
        pass
    parts.append("Use the cairn MCP tools (cairn_fetch, cairn_read, cairn_note) for more.")
    text = "\n\n".join(p for p in parts if p)
    if len(text) > ORIENT_MAX_CHARS:
        text = text[:ORIENT_MAX_CHARS] + "\n... (truncated; call cairn_orient for the full page)"
    return text


# ── hook runner ───────────────────────────────────────────────────────────────
def _read_payload() -> dict:
    try:
        raw = sys.stdin.read()
        data = json.loads(raw) if raw.strip() else {}
    except Exception:
        data = None
    if not isinstance(data, dict):
        _debug("stdin is not a JSON object — skipped")
        return {}
    return data


def _run_capped(fn, cap: float):
    """Run fn in a daemon thread; return (done, result). Never raises."""
    box = {}

    def _work():
        try:
            box["result"] = fn()
        except Exception:
            box["error"] = True

    th = threading.Thread(target=_work, daemon=True)
    th.start()
    th.join(cap)
    return (not th.is_alive()), box


def run_hook(event: str) -> str:
    """Return the JSON string to print. Anything that writes to stdout during the
    work is diverted to stderr so Antigravity only ever sees our one object."""
    payload = _read_payload()
    if event == "stop":
        deadline = time.perf_counter() + STOP_BUDGET_SEC - 0.5
        with contextlib.redirect_stdout(sys.stderr):
            done, box = _run_capped(lambda: capture(payload, deadline), STOP_BUDGET_SEC)
        if not done:
            _debug("capture still running at cap — exited, resumes next turn")
        elif box.get("error"):
            _debug("unhandled exception in capture")
        return "{}"
    if event == "session-start":
        if _captured_off():
            return "{}"
        with contextlib.redirect_stdout(sys.stderr):
            done, box = _run_capped(orient_text, START_BUDGET_SEC)
        if not done:
            _debug("orient still running at cap — injected nothing")
            return "{}"
        if box.get("error") or not box.get("result"):
            _debug("unhandled exception in orient")
            return "{}"
        return json.dumps({"injectSteps": [{"systemMessage": {"systemMessage": box["result"]}}]},
                          ensure_ascii=False)
    return "{}"


# ── install / uninstall / status ─────────────────────────────────────────────
def _command(event: str) -> str:
    return f'"{sys.executable}" -X utf8 -m cairn.antigravity_hook {event}'


def cairn_entry() -> dict:
    return {
        "SessionStart": [{"type": "command", "command": _command("session-start"),
                          "timeout": START_TIMEOUT_SEC}],
        "Stop":         [{"type": "command", "command": _command("stop"),
                          "timeout": STOP_TIMEOUT_SEC}],
    }


def _load_hooks(path: Path):
    if not path.exists() or not path.read_text(encoding="utf-8").strip():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("hooks.json is not a JSON object")
    return data


def install(path: Path = HOOKS_JSON) -> str:
    data = _load_hooks(path)              # raises on unparseable → refuse to clobber
    if data.get(HOOK_NAME) == cairn_entry():
        return f"already installed — {path}"
    if path.exists() and path.read_text(encoding="utf-8").strip():
        bak = path.with_name(path.name + ".bak-cairn-" + datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ"))
        bak.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    data[HOOK_NAME] = cairn_entry()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return f"installed — {path} (other hooks kept: {sorted(k for k in data if k != HOOK_NAME) or 'none'})"


def uninstall(path: Path = HOOKS_JSON) -> str:
    data = _load_hooks(path)
    if HOOK_NAME not in data:
        return f"not installed — {path}"
    del data[HOOK_NAME]
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    return f"removed Cairn's entry — {path}"


def status(path: Path = HOOKS_JSON) -> str:
    lines = []
    try:
        data = _load_hooks(path)
        entry = data.get(HOOK_NAME)
        state = ("INSTALLED" if entry == cairn_entry()
                 else "INSTALLED (differs from this Python/version — re-run install)" if entry
                 else "not installed")
        lines.append(f"cairn antigravity-hook: {state}")
    except Exception as e:
        lines.append(f"cairn antigravity-hook: hooks.json unreadable ({type(e).__name__})")
    lines.append(f"  hooks.json : {path}")
    lines.append(f"  capture    : {'MUTED (CAIRN_CAPTURE=0 or ~/.cairn/CAPTURE_OFF)' if _captured_off() else 'on'}")
    if DEBUG_LOG.exists():
        tail = DEBUG_LOG.read_text(encoding="utf-8", errors="replace").splitlines()[-8:]
        lines.append("  debug log (last lines):")
        lines += ["    " + t for t in tail]
    else:
        lines.append("  debug log  : none (no failures recorded)")
    return "\n".join(lines)


def main(argv=None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    cmd = (argv[0] if argv else "status").lower()
    if cmd in ("stop", "session-start"):
        try:
            out = run_hook(cmd)
        except Exception:
            out = "{}"
        sys.stdout.write(out + "\n")
        sys.stdout.flush()
        os._exit(0)          # don't wait on a capped worker thread
    if cmd == "install":
        print(install())
    elif cmd == "uninstall":
        print(uninstall())
    elif cmd == "status":
        print(status())
    else:
        print("usage: python -X utf8 -m cairn.antigravity_hook status|install|uninstall")
    return 0


if __name__ == "__main__":
    sys.exit(main())
