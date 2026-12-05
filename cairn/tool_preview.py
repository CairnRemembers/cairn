"""cairn/tool_preview.py — PostToolUse result preview from the INSTALLED event schema.

R8 candidate derived from Claude27; oversized extracted fields suppressed whole.

Evidence (owner-approved key-names-only recorder, vault 018892512258 / 4e77bb8a8d48): the installed Claude
Code PostToolUse stdin carries `tool_response` (dict for Bash/Read, list for MCP tools) and never
`tool_result`. The live hook reads `tool_result`, so every preview has been stored as "{}".

Contract (CALLER-CONTRACT164 section 2): no `tool_result` fallback; missing `tool_response` is a failure;
both present is ambiguous; an empty response is an explicit value; do not assume nested fields beyond the
recorded key names (Bash: stdout/stderr/interrupted/...; Read: file/type; MCP: list).

preview_from_event(event) -> (status, text)
  status: 'ok' | 'empty' | 'missing' | 'ambiguous' | 'error' | 'oversize'
  text:   str (at most SCRUB_WINDOW chars, NOT yet scrubbed, NOT yet cut to PREVIEW_CHARS) when 'ok', else None.
The caller MUST scrub first and cut to PREVIEW_CHARS after, so a secret straddling the cut is never left
half-unredacted. Never raises.
"""
import json

PREVIEW_CHARS = 500          # stored preview length (unchanged from the live hook)
SCRUB_WINDOW = 8192          # text handed to the scrubber before the final cut
STATUSES = ("ok", "empty", "missing", "ambiguous", "error", "oversize")


def bounded_text(text, limit):
    """Cut scrubbed display text without saving a fragment of a longer token.

    This is a display guard, not a substitute for redaction. If an unbroken
    field crosses the cut and has no earlier whitespace, suppress it whole.
    """
    if text is None or len(text) <= limit:
        return text
    end = limit
    if not text[end].isspace() and not text[end - 1].isspace():
        while end and not text[end - 1].isspace():
            end -= 1
    return text[:end].rstrip() or '[capture field omitted: unbroken text exceeds display limit]'


def _compact(value):
    return json.dumps(value, sort_keys=True, separators=(", ", ": "), ensure_ascii=False, default=str)


def _list_text(items):
    parts = []
    for block in items:
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str):
            parts.append(block["text"])
        elif isinstance(block, dict) and isinstance(block.get("type"), str):
            parts.append("[" + block["type"] + "]")      # image/resource/etc.: name only, no payload
        elif isinstance(block, str):
            parts.append(block)
        else:
            parts.append(_compact(block))
    return "\n".join(parts)


def _dict_text(d):
    out, err = d.get("stdout"), d.get("stderr")
    if isinstance(out, str) or isinstance(err, str):     # Bash shape (recorded keys)
        parts = []
        if isinstance(out, str) and out.strip():
            parts.append(out)
        if isinstance(err, str) and err.strip():
            parts.append("[stderr] " + err)
        if parts:
            return "\n".join(parts)
        return "[interrupted]" if d.get("interrupted") is True else ""
    f = d.get("file")                                    # Read shape: only use file.content if it is a str
    if isinstance(f, dict) and isinstance(f.get("content"), str):
        return f["content"]
    for key in ("output", "content", "result", "text"):  # other tools: a plain string field if present
        if isinstance(d.get(key), str):
            return d[key]
    return _compact(d)                                   # unknown shape: canonical JSON, still scrubbed later


def _text(r):
    if r is None:
        return None
    if isinstance(r, str):
        return r
    if isinstance(r, list):
        return _list_text(r)
    if isinstance(r, dict):
        return _dict_text(r)
    return _compact(r)


def preview_from_event(event):
    try:
        if not isinstance(event, dict):
            return ("error", None)
        has_resp, has_res = "tool_response" in event, "tool_result" in event
        if has_resp and has_res:
            return ("ambiguous", None)
        if not has_resp:
            return ("missing", None)
        text = _text(event["tool_response"])
        if text is None or not text.strip():
            return ("empty", None)
        if len(text) > SCRUB_WINDOW:
            return ("oversize", None)
        return ("ok", text)
    except Exception:
        return ("error", None)
