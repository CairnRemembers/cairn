"""Versioned evidence for the two fixture inline-limit experiments."""
import hashlib
import json
import re
import uuid

INLINE_BYTES = 65536
PROCESS_BYTES = 262144
PREVIEW_BYTES = 500
ABSENT = object()
_NATIVE_ID = re.compile(r'toolu_[A-Za-z0-9]{24}')
_DENIAL_PREFIXES = ("Permission for this action was denied",
                    "Permission for this command was denied by a built-in Claude Code safety check",
                    "The user doesn't want to proceed with this tool use")
_LEGACY_DENIAL = re.compile(r"Permission to use [\w.:-]+ has been denied\b")


def _denial_message(content):
    if isinstance(content, list):
        return any(isinstance(block, dict) and block.get("type") == "text"
                   and isinstance(block.get("text"), str) and _denial_message(block["text"])
                   for block in content)
    return isinstance(content, str) and (content.startswith(_DENIAL_PREFIXES)
                                         or _LEGACY_DENIAL.match(content) is not None)


def native_digest(value):
    if isinstance(value, str) and _NATIVE_ID.fullmatch(value):
        return hashlib.sha256(value.encode('ascii')).hexdigest()
    return None


def failed_results(entries, session, opener):
    """Collect explicit errors; an ID with contradictory results has no usable outcome."""
    results = {}
    for i in range(opener + 1, len(entries)):
        entry = entries[i]
        message = entry.get("message") or {}
        if (entry.get("sessionId") != session or entry.get("isSidechain") or entry.get("origin")
                or entry.get("type") != "user" or message.get("role") != "user"
                or not isinstance(entry.get("uuid"), str)
                or not re.fullmatch(r'[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}', entry["uuid"])
                or not isinstance(message.get("content"), list)):
            continue
        permission = entry.get("permissionDecision")
        structured_denial = bool(entry.get("toolDenialKind")) or (
            isinstance(permission, dict) and permission.get("decision") in ("reject", "deny"))
        for block in message["content"]:
            if not isinstance(block, dict) or block.get("type") != "tool_result":
                continue
            digest = native_digest(block.get("tool_use_id"))
            if digest is None:
                continue
            failed = block.get("is_error") is True
            denied = structured_denial or (failed and _denial_message(block.get("content")))
            if digest not in results:
                results[digest] = (i, block, denied) if failed else None
            elif results[digest] is not None:
                prior = results[digest]
                if not failed or prior[1] != block or prior[2] != denied:
                    results[digest] = None
    return {digest: result for digest, result in results.items() if result is not None}


def transcript_calls(entries, session, wanted):
    """Index only requested IDs. Repeated identical calls keep their first position."""
    matches = {}
    if not wanted:
        return matches
    for index, entry in enumerate(entries):
        message = entry.get('message') or {}
        if (entry.get('type') != 'assistant' or entry.get('sessionId') != session
                or entry.get('isSidechain') or message.get('role') != 'assistant'):
            continue
        blocks = message.get('content')
        if not isinstance(blocks, list):
            continue
        for block in blocks:
            if not isinstance(block, dict) or block.get('type') != 'tool_use':
                continue
            ident = block.get('id')
            digest = native_digest(ident)
            if digest is None or digest not in wanted:
                continue
            if digest not in matches:
                matches[digest] = (index, block)
            elif matches[digest] is not None:
                previous = matches[digest][1]
                if (previous.get('name') != block.get('name')
                        or json.dumps(previous.get('input'), sort_keys=True) != json.dumps(block.get('input'), sort_keys=True)):
                    matches[digest] = None
    return matches


def redact_tool_calls(serialized, verified, scrub):
    """Only a Stop-supplied binding may fill a verified record's empty ID slot."""
    cleaned = scrub(serialized)
    if not verified or not cleaned:
        return cleaned
    try:
        records = json.loads(cleaned)
    except (TypeError, ValueError):
        return cleaned
    if not isinstance(records, list):
        return cleaned
    from collections import Counter
    counts = Counter(r['observation_id'] for r in records if isinstance(r, dict)
                     and isinstance(r.get('observation_id'), str))
    for record in records:
        if not isinstance(record, dict) or record.get('id_binding') != 'bound':
            continue
        obs = record.get('observation_id')
        ident = verified.get(obs) if isinstance(obs, str) else None
        if (native_digest(ident) and counts[obs] == 1 and 'tool_use_id' in record
                and record['tool_use_id'] is None):
            record['tool_use_id'] = ident
        else:
            record.update(tool_use_id=None, id_binding='unbound:write_validation')
    return json.dumps(records, ensure_ascii=False)

def canonical(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':'), sort_keys=True,
                      allow_nan=False)

def _clean(value, scrub, sensitive):
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            name = scrub(key)
            if name in result:
                raise ValueError('ambiguous redacted key')
            result[name] = ('[REDACTED:SECRET_ASSIGN]' if sensitive.search(key)
                            else _clean(item, scrub, sensitive))
        return result
    if isinstance(value, list):
        return [_clean(item, scrub, sensitive) for item in value]
    if isinstance(value, str):
        if value.lstrip().startswith(('{', '[')):
            try:
                embedded = json.loads(value)
            except ValueError:
                pass
            else:
                cleaned = _clean(embedded, scrub, sensitive)
                if cleaned != embedded:
                    value = canonical(cleaned)
        return scrub(value)
    return value

def evidence(value, *, output=False):
    """The digest always covers the full canonical, redacted JSON value."""
    record = {'version': 1, 'status': 'withheld'}
    if value is ABSENT:
        return dict(record, reason='missing'), ABSENT
    try:
        from cairn.redact import scrub, _SECRET_FIELD
        from cairn.tool_preview import bounded_text
        sensitive = re.compile(r'(?:^|[_-])(?:' + _SECRET_FIELD +
                               r'|token|authorization|cookie|apiKey|accessToken)$', re.I)
        if len(canonical(value).encode('utf-8')) > PROCESS_BYTES:
            return dict(record, reason='processing_ceiling'), ABSENT
        clean = _clean(value, scrub, sensitive)
        clean = json.loads(scrub(canonical(clean)))
        raw = canonical(clean).encode('utf-8')
        record.update(length=len(raw), sha256=hashlib.sha256(raw).hexdigest())
        if not output:
            if len(raw) <= INLINE_BYTES:
                record.update(status='full', value=clean)
            else:
                prefix = raw[:PREVIEW_BYTES].decode('utf-8', errors='ignore')
                record.update(status='partial', preview=bounded_text(prefix+'…', len(prefix)))
        return record, clean
    except Exception:
        return {'version':1, 'status':'withheld', 'reason':'redaction_error'}, ABSENT

def observation(event):
    inp, clean_input = evidence(event.get('tool_input', ABSENT))
    ambiguous = 'tool_response' in event and 'tool_result' in event
    out, clean_output = evidence(ABSENT if ambiguous else event.get('tool_response', ABSENT), output=True)
    if ambiguous:
        out['reason'] = 'ambiguous'
    digest = native_digest(event.get('tool_use_id'))
    fields = {'input': inp, 'output': out, 'tool_use_id': None,
              'observation_id': str(uuid.uuid4())}
    if event.get('agent_id'):
        fields['id_binding'] = 'unbound:subagent'
    elif digest:
        fields['native_id_candidate'] = digest
    else:
        fields['id_binding'] = 'unbound:invalid_or_missing'
    return fields, clean_input, clean_output
