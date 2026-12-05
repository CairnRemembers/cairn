"""Structural proof for the observed Desktop auto-compaction shape.

Never inspect summary prose. An arbitrary isCompactSummary flag is not proof.
The caller supplies a bounded, stable complete snapshot of the bound transcript.
Unknown compaction shapes hold for review instead of ending a delivery as replied.
"""
import hashlib
import json

import claude_target62 as target
import native_snapshot


def marker(row):
    return 'isCompactSummary' in row or row.get('subtype') == 'compact_boundary'


def verified(raw, session, cwd, *, check=lambda:None):
    """Return byte-offset -> row hash for proved boundaries and summaries only.

The complete native graph must still have one unambiguous logical chain. The
boundary's logical parent is the preserved tail, and its named summary must be
reachable through only the three observed non-message setup attachments. No
owner/assistant/tool row can be hidden between that boundary and the summary.
"""
    if len(raw) > native_snapshot.MAX_BYTES:
        raise target.Held('Claude transcript reached the 32 MiB retention limit.')
    native_snapshot._validate(raw)
    chain = target.one_chain(raw, session, cwd, check=check)
    rows = []
    offset = 0
    for line in raw.split(b'\n')[:-1]:
        check()
        row = json.loads(line)
        rows.append((offset, line + b'\n', row))
        offset += len(line) + 1
    by = {r['uuid']: (p, line, r) for p, line, r in rows
          if r.get('sessionId') == session and r.get('isSidechain') is not True
          and isinstance(r.get('uuid'), str)}
    marked = [(p, line, r) for p, line, r in rows if marker(r)]
    proof = {}
    for pos, line, row in marked:
        check()
        if (row.get('sessionId') != session or row.get('isSidechain') is not False
                or by.get(row.get('uuid'), (None,))[0] != pos):
            raise target.Held('COMPACTION_SOURCE_MISMATCH')
        if row.get('subtype') != 'compact_boundary':
            continue
        meta = row.get('compactMetadata')
        if (row.get('type') != 'system' or row.get('parentUuid') is not None
                or not isinstance(meta, dict) or meta.get('trigger') != 'auto'):
            raise target.Held('COMPACTION_BOUNDARY_UNPROVEN')
        segment, preserved = meta.get('preservedSegment'), meta.get('preservedMessages')
        if not isinstance(segment, dict) or not isinstance(preserved, dict):
            raise target.Held('COMPACTION_SEGMENT_UNPROVEN')
        head, anchor, tail = (segment.get(k) for k in ('headUuid', 'anchorUuid', 'tailUuid'))
        if (any(not isinstance(k, str) or k not in by for k in (head, anchor, tail))
                or row.get('logicalParentUuid') != tail or preserved.get('anchorUuid') != anchor):
            raise target.Held('COMPACTION_SEGMENT_UNPROVEN')
        ids, all_ids = preserved.get('uuids'), preserved.get('allUuids')
        if (not isinstance(ids, list) or not ids or not isinstance(all_ids, list) or not all_ids
                or any(not isinstance(k, str) or k not in by or by[k][0] >= pos for k in ids)
                or any(not isinstance(k, str) or not k or len(k)>128 for k in all_ids)
                or len(set(ids)) != len(ids) or len(set(all_ids)) != len(all_ids)
                or not set(ids) <= set(all_ids) or ids[0] != head or ids[-1] != tail
                or all_ids[0] != head or all_ids[-1] != tail
                or [by[k][0] for k in ids] != sorted(by[k][0] for k in ids)):
            raise target.Held('COMPACTION_PRESERVED_ROWS_UNPROVEN')
        # Desktop's allUuids also names auxiliary entries absent from the JSONL
        # (both measured examples). They confer no evidence. Only uuids names
        # retained rows, and every one of those must be proved in the graph.
        summary_pos, summary_line, summary = by[anchor]
        message = summary.get('message')
        if (summary_pos <= pos or summary.get('type') != 'user'
                or summary.get('isCompactSummary') is not True
                or summary.get('isVisibleInTranscriptOnly') is not True
                or summary.get('isMeta') or summary.get('logicalParentUuid') is not None
                or not isinstance(message, dict) or message.get('role') != 'user'
                or not isinstance(message.get('content'), str)):
            raise target.Held('COMPACTION_SUMMARY_UNPROVEN')
        # Walk the exact measured setup chain backwards, never skipping a row
        # merely because its prose or metadata says that it is a summary.
        parent = summary.get('parentUuid')
        for attachment_type in ('date', 'session_context', 'instructions'):
            check()
            if parent not in by:
                raise target.Held('COMPACTION_SETUP_CHAIN_UNPROVEN')
            at, _, link = by[parent]
            if (not pos < at < summary_pos or link.get('type') != 'attachment'
                    or (link.get('attachment') or {}).get('type') != attachment_type
                    or link.get('logicalParentUuid') is not None):
                raise target.Held('COMPACTION_SETUP_CHAIN_UNPROVEN')
            summary_pos = at
            parent = link.get('parentUuid')
        if parent != row['uuid'] or by[anchor][0] in proof:
            raise target.Held('COMPACTION_SUMMARY_ASSOCIATION_UNPROVEN')
        proof[pos] = hashlib.sha256(line).hexdigest()
        proof[by[anchor][0]] = hashlib.sha256(summary_line).hexdigest()
    if any(pos not in proof for pos, _, _ in marked):
        raise target.Held('ORPHAN_COMPACTION_SUMMARY')
    return proof, chain
