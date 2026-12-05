"""Worker-format summaries; copied pure algorithms, locally owned candidate."""

import json,hashlib

from types import SimpleNamespace

from .redact import scrub

from .codex_native import require

TOOL_RAW_CAP=256*1024
TOOL_META_CAP=1024
_TOOL_SPACE=" \t\r\n"

VERSION="tool-evidence-v1"
MAX_ENTRIES=64
QUERY_CHARS=1000
RESULT_CHARS=400
META_CHARS=200
OVERFLOW_TOOL="cairn:tool-evidence-overflow"

# Pure source SHA256 cc38e3fdced16a04f117574322494eb73843b8311cfa6925c32b8953d4023c6a

def _bounded_raw(text, cap=TOOL_RAW_CAP):
    """(kept, original_chars, truncated). a cut keeps ONLY text that ends at a real whitespace
    boundary at or before cap (the character right after the kept text is whitespace); with no whitespace in the
    retained head nothing is kept. A cut therefore never ends inside a whitespace-free run (a token or secret)."""
    if not isinstance(text, str):
        return ('', 0, False)
    if len(text) <= cap:
        return (text, len(text), False)
    if text[cap] in _TOOL_SPACE:
        return (text[:cap], len(text), True)
    head = text[:cap]
    cut = max((head.rfind(c) for c in _TOOL_SPACE))
    return (head[:cut] if cut > 0 else '', len(text), True)

def _bounded_meta(value):
    kept, _, truncated = _bounded_raw(value if isinstance(value, str) else None, TOOL_META_CAP)
    return (kept if isinstance(value, str) else None, truncated)

def _canonical_json(value):
    if value is None:
        return ''
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), default=str)

def _tool_record(stats, item, tid, line):
    """R4: one normalized tool item (unredacted, bounded). Unattributable items are only counted."""
    itype = item.get('type')
    status, status_cut = _bounded_meta(item.get('status'))
    item_id, id_cut = _bounded_meta(item.get('id'))
    meta_cut = status_cut or id_cut
    duration = item.get('duration')
    latency = None
    if isinstance(duration, dict) and type(duration.get('secs')) is int and (type(duration.get('nanos')) is int) and (duration['secs'] >= 0) and (duration['nanos'] >= 0):
        latency = duration['secs'] * 1000 + duration['nanos'] // 1000000
    is_error = exit_code = result_count = None
    if itype == 'McpToolCall':
        (server, server_cut), (tool, tool_cut) = (_bounded_meta(item.get('server')), _bounded_meta(item.get('tool')))
        meta_cut = meta_cut or server_cut or tool_cut
        name = 'mcp:%s.%s' % (server if server is not None else '?', tool if tool is not None else '?')
        query = _canonical_json(item.get('arguments'))
        result = item.get('result')
        content = result.get('content') if isinstance(result, dict) else None
        if isinstance(content, list):
            result_text, result_count = (_extract_text(content), len(content))
        else:
            result_text = result if isinstance(result, str) else _canonical_json(result)
        if isinstance(result, dict) and isinstance(result.get('isError'), bool):
            is_error = result['isError']
    else:
        name = 'shell'
        command = item.get('command')
        if isinstance(command, list):
            query = ' '.join((c for c in command if isinstance(c, str)))
        else:
            query = command if isinstance(command, str) else ''
        result_text = item.get('aggregated_output') if isinstance(item.get('aggregated_output'), str) else ''
        exit_code = item.get('exit_code') if type(item.get('exit_code')) is int else None
    q, q_chars, q_cut = _bounded_raw(query)
    r, r_chars, r_cut = _bounded_raw(result_text)
    record = dict(item_type=itype, item_id=item_id, line=line, tool=name, query_raw=q, query_chars=q_chars, query_truncated=q_cut, result_raw=r, result_chars=r_chars, result_truncated=r_cut, result_count=result_count, latency_ms=latency, status=status, is_error=is_error, exit_code=exit_code, meta_truncated=meta_cut)
    if isinstance(tid, str) and tid:
        stats.tool_evidence.setdefault(tid, []).append(record)
    else:
        stats.tool_evidence_unassigned += 1

def _extract_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for c in content:
            if isinstance(c, dict) and isinstance(c.get('text'), str):
                out.append(c['text'])
            elif isinstance(c, str):
                out.append(c)
        return '\n'.join(out)
    return ''

# Pure source SHA256 4ee9ae31978a906c30e72c903c4b1f84e5972c43864d91caceb052e2b3516fa1

def _canon(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)

def _sha(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()

def _scrubbed(value, scrub):
    return scrub(value) if isinstance(value, str) else None

def _cap(value, limit):
    return value if value is None or len(value) <= limit else value[:limit]

def entry(record, scrub):
    """Every string is scrubbed WHOLE (as kept by the parser's boundary-safe cut) before it is capped or hashed."""
    query = scrub(record['query_raw']) or ''
    result = scrub(record['result_raw']) or ''
    tool = scrub(record['tool']) or '?'
    status, item_id = (_scrubbed(record['status'], scrub), _scrubbed(record['item_id'], scrub))
    full = dict(version=VERSION, item_type=record['item_type'], item_id=item_id, tool=tool, query=query, result=result, query_chars=record['query_chars'], query_truncated=record['query_truncated'], result_chars=record['result_chars'], result_truncated=record['result_truncated'], result_count=record['result_count'], latency_ms=record['latency_ms'], status=status, is_error=record['is_error'], exit_code=record['exit_code'], meta_truncated=record['meta_truncated'])
    truncated = [name for name, cut in (('metadata', record['meta_truncated'] or any((v is not None and len(v) > META_CHARS for v in (tool, status, item_id)))), ('query', record['query_truncated'] or len(query) > QUERY_CHARS), ('result', record['result_truncated'] or len(result) > RESULT_CHARS)) if cut]
    out = dict(tool=_cap(tool, META_CHARS), query=query[:QUERY_CHARS], result_preview=result[:RESULT_CHARS], latency_ms=record['latency_ms'], result_count=record['result_count'], status=_cap(status, META_CHARS), item_type=record['item_type'], item_id=_cap(item_id, META_CHARS), truncated=truncated, query_chars=record['query_chars'], result_chars=record['result_chars'], evidence_sha256=_sha(_canon(full)))
    if record['is_error'] is not None:
        out['is_error'] = record['is_error']
    if record['exit_code'] is not None:
        out['exit_code'] = record['exit_code']
    return out

def payload(rows, scrub):
    """Canonical serialized list (before the vault's own scrub)."""
    entries = [entry(r, scrub) for r in rows]
    if len(entries) > MAX_ENTRIES:
        kept, rest = (entries[:MAX_ENTRIES - 1], entries[MAX_ENTRIES - 1:])
        kept.append(dict(tool=OVERFLOW_TOOL, query='%d more tool items omitted' % len(rest), result_preview='', latency_ms=None, result_count=len(rest), status=None, item_type=None, item_id=None, truncated=['entries'], evidence_sha256=_sha(_canon([e['evidence_sha256'] for e in rest]))))
        entries = kept
    return _canon(entries)


def summary(items):
    stats=SimpleNamespace(tool_evidence={},tool_evidence_unassigned=0)
    seen=set()
    for item,position in sorted(items,key=lambda pair:pair[1][0]):
        if item.get("type") not in ("CommandExecution","McpToolCall"):
            continue
        require(item["id"] not in seen,"duplicate_summary_item")
        seen.add(item["id"])
        _tool_record(stats,item,"turn",position[0])
    return payload(stats.tool_evidence.get("turn",[]),scrub)
