"""
cairn/hook.py — Claude Code PostToolUse hook

Claude Code calls this after EVERY tool I use.
It reads the event from stdin as JSON, writes one micro-node to the vault.
I never see it happening. The path just accumulates.

Add to .claude/settings.json:
{
  "hooks": {
    "PostToolUse": [{
      "matcher": "*",
      "hooks": [{
        "type": "command",
        "command": "python -X utf8 <path-to-cairn>/cairn/hook.py",
        "timeout": 10
      }]
    }]
  }
}
"""
import sys, json, os
from datetime import datetime, timezone
from pathlib import Path

# self-contained: add cairn package root to path without needing pip install
sys.path.insert(0, str(Path(__file__).parent.parent))


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()

# bookkeeping / meta tools that aren't project reasoning — never capture them
# (task tracking, todo lists, plan-mode toggles, and cairn's own MCP tools
# watching themselves). Keeps the feed signal, not noise.
_SKIP_TOOLS = {
    "TaskCreate", "TaskUpdate", "TaskGet", "TaskList", "TaskStop", "TaskOutput",
    "TodoWrite", "ExitPlanMode", "EnterPlanMode",
}


def extract_query(tool_name: str, tool_input: dict) -> str | None:
    """Pull the most meaningful field from each tool's input."""
    extractors = {
        "Grep":      lambda i: i.get("pattern") or i.get("query"),
        "Read":      lambda i: i.get("file_path"),
        "Glob":      lambda i: i.get("pattern"),
        "Edit":      lambda i: i.get("file_path"),
        "Write":     lambda i: i.get("file_path"),
        "Bash":      lambda i: (i.get("description") or i.get("command") or ""),
        "WebSearch": lambda i: i.get("query"),
        "WebFetch":  lambda i: i.get("url"),
    }
    fn = extractors.get(tool_name)
    result = fn(tool_input) if fn else str(tool_input)
    return str(result) if result else None


def extract_result_count(tool_name: str, tool_result) -> int | None:
    """Estimate result richness from the output."""
    if tool_result is None:
        return None
    text = str(tool_result)
    if not text.strip():
        return 0
    lines = [l for l in text.strip().split("\n") if l.strip()]
    # Grep: each line is a match
    if tool_name == "Grep":
        return len(lines)
    # Read: line count
    if tool_name == "Read":
        return len(lines)
    # Bash: non-empty lines
    return len(lines) if len(lines) > 0 else None


def _model_from_transcript(tpath: str | None) -> str | None:
    """The REAL model for this turn — read from the tail of the transcript
    (each assistant message records message.model). Cheap: only the last chunk
    is read. Authoritative, unlike a stale CAIRN_MODEL env override."""
    if not tpath:
        return None
    try:
        p = Path(tpath)
        if not p.exists():
            return None
        size = p.stat().st_size
        with open(p, "rb") as f:
            if size > 200_000:
                f.seek(size - 200_000)
            tail = f.read().decode("utf-8", errors="replace")
        for line in reversed(tail.splitlines()):
            try:
                e = json.loads(line)
            except Exception:
                continue
            if e.get("type") == "assistant":
                m = (e.get("message") or {}).get("model")
                if m:
                    return m
    except Exception:
        pass
    return None


def skip_tool(name):
    return name in _SKIP_TOOLS or "cairn" in name.lower()


def tool_record(event):
    """Build display metadata and redacted evidence without writing any state."""
    tool_name = event.get("tool_name", "unknown")
    from cairn.tool_evidence import ABSENT, observation
    fields, clean_input, clean_output = observation(event)
    tool_input = {} if clean_input is ABSENT else clean_input
    display_event = dict(event)
    if clean_output is not ABSENT:
        display_event['tool_response'] = clean_output
    latency_ms  = event.get("duration_ms") or event.get("latency_ms")

    # 5a: the turn node carries the model (turn_hook reads the REAL model from
    # the transcript at Stop). A buffered tool record needs no per-call model —
    # one less thing to get wrong, and the explosion of model-tagged tool_call
    # nodes is exactly what this rework removes.

    helper_failed = False
    try:
        from cairn.tool_preview import preview_from_event, bounded_text, SCRUB_WINDOW, PREVIEW_CHARS
        if clean_output is ABSENT:
            preview_status, result_text = fields['output']['reason'], None
        else:
            preview_status, result_text = preview_from_event(display_event)
    except Exception:
        helper_failed = True
        SCRUB_WINDOW, PREVIEW_CHARS = 8192, 500
        preview_status, result_text = 'error', ''
        bounded_text = lambda text, limit: '' if isinstance(text, str) else None
    result_text = result_text or ""
    query = (extract_query(tool_name, tool_input if isinstance(tool_input, dict) else {})
             if clean_input is not ABSENT else None)
    query_status = "ok" if query else "empty"
    if helper_failed:
        query, query_status = None, 'helper_unavailable'
    # Do not hand a chopped secret to the scrubber. Oversized fields are
    # explicitly suppressed whole; stored limits are applied AFTER scrubbing.
    if query and len(query) > SCRUB_WINDOW:
        query = None
        query_status = "oversize"
    query_limit = 200 if tool_name == "Bash" or tool_name not in {
        "Grep", "Read", "Glob", "Edit", "Write", "WebSearch", "WebFetch"
    } else 500
    result_count = (extract_result_count(tool_name, result_text)
                    if preview_status in ('ok', 'empty') else None)

    # ── secret redaction — THE safety gate. The vault is append-only: a
    # credential captured here lives forever (void hides, never deletes).
    # Scrub query + result BEFORE the node is built. Opt-out only via
    # CAIRN_NO_REDACT=1 for users who knowingly want raw capture.
    if os.environ.get("CAIRN_NO_REDACT") != "1":
        try:
            from cairn.redact import scrub
            result_text = scrub(result_text)
            query       = scrub(query)
        except Exception:
            # redaction must never crash capture; but if it can't run, fail
            # CLOSED on BOTH fields rather than leak — the query can carry a
            # secret too (a pasted token), so suppress it as well.
            result_text = "[capture suppressed — redactor unavailable]"
            query       = "[capture suppressed — redactor unavailable]"
            preview_status = query_status = "redactor_unavailable"
            fields['input'] = {'version': 1, 'status': 'withheld', 'reason': 'redaction_error'}
            fields['output'] = fields['input'].copy()
            clean_output = ABSENT

    preview_truncated = len(result_text) > PREVIEW_CHARS
    query_truncated = bool(query and len(query) > query_limit)
    result_text = bounded_text(result_text, PREVIEW_CHARS)
    query = bounded_text(query, query_limit)
    output = fields['output']
    if clean_output is not ABSENT:
        if (isinstance(clean_output, str) and preview_status in ('ok', 'empty')
                and (result_text or '') == clean_output):
            output['status'] = 'full'
            output['encoding'] = 'text'
        elif result_text and preview_status == 'ok':
            output['status'] = 'partial'
            if not isinstance(clean_output, str) and not preview_truncated:
                try:
                    from cairn.tool_evidence import canonical
                    if canonical(json.loads(result_text)) == canonical(clean_output):
                        output.update(status='full', encoding='json')
                except ValueError:
                    pass
        else:
            output['reason'] = preview_status

    return {
        **fields,
        "tool":         tool_name,
        "query":        query,
        "preview":      result_text if result_text.strip() else None,
        "preview_status": preview_status,
        "query_status": query_status,
        "preview_truncated": preview_truncated,
        "query_truncated": query_truncated,
        "result_count": result_count,
        "latency_ms":   int(latency_ms) if latency_ms is not None else None,
        "ts":           event.get("timestamp") or _now_iso(),
    }


def main():
    try:
        raw = sys.stdin.read()
        if not raw.strip():
            sys.exit(0)
        event = json.loads(raw)
    except Exception:
        sys.exit(0)  # never block Claude Code on a parse failure

    # ── capture mute: per-chat env switch, or global pause marker ─────────────
    # Lets a user say "don't write THIS chat to my brain" even under global
    # capture (CAIRN_CAPTURE=0), or pause capture everywhere (cairn capture off).
    if os.environ.get("CAIRN_CAPTURE") == "0":
        sys.exit(0)
    if (Path.home() / ".cairn" / "CAPTURE_OFF").exists():
        sys.exit(0)

    session_id  = event.get("session_id", "unknown-session")
    tool_name   = event.get("tool_name", "unknown")

    # ── skip bookkeeping / meta tools — noise, not project reasoning ──────────
    if skip_tool(tool_name):
        sys.exit(0)

    record = tool_record(event)
    # ── 5a: buffer the call instead of minting a node ────────────────────────
    # APPEND a one-line record to ~/.cairn/pending_tools/<session>.jsonl. No
    # node → no explosion. turn_hook.py drains this at Stop and bakes the list
    # into the turn; the dashboard tails it for the live "tools as they fire"
    # stream. last_node.txt is intentionally NOT written here anymore — there's
    # no tool_call node to chain to, and conversation turns chain via capture.
    cairn_dir = Path.home() / ".cairn"
    cairn_dir.mkdir(parents=True, exist_ok=True)

    from cairn.pending import append as _buffer_append
    _buffer_append(session_id, record)

    # expose session ID so CLI (cairn note, cairn status, etc.) uses the same session
    # this is the single source of truth — CLI reads last_session.txt
    (cairn_dir / "last_session.txt").write_text(session_id)

    # ── active injection: surface relevant past context when triggers fire ──
    try:
        from cairn.inject import run_inject
        _lat = record["latency_ms"]
        run_inject(tool_name, record["query"], record["result_count"], _lat, session_id)
    except Exception:
        pass  # never block Claude Code on injection errors

    sys.exit(0)


if __name__ == "__main__":
    main()
