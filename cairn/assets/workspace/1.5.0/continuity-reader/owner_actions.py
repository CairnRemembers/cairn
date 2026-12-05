"""Waiting on you — owner-action requests folded from relay notes.

A read-only VIEW of what agents have asked the owner to do. It never grants,
approves or executes anything: existing permission and confirmation rules stay
in charge, and a card (or the owner's "I did this") changes no access.

Requests live in the leading control block of a relay note (the lines before
``---END_CONTROL---``), on a note tagged ``owner-action``:

    OWNER_ACTION: key=<slug>; device=<slug>; step=<exact step>; where=<place>; unlocks=<what it unblocks>[; supersedes=<node id>]
    OWNER_ACTION_DONE: key=<slug>; device=<slug>; evidence=<node id or short receipt>
    OWNER_ACTION_WITHDRAWN: key=<slug>; device=<slug>; reason=<why>

A card's identity is (account, marker, key, device), so the same key in two
relays, two accounts or two devices never collide. Each individual request
also has a ``uid`` (identity + source node), which is what the owner
acknowledges, so one note asking for both a Claude and a Codex step yields two
separately acknowledgeable cards.

A newer request replaces an older one only with ``supersedes=`` AND only when
its source is at least as trusted (a bridged/unverified note can never replace
a local agent's request). Anything else that differs is shown as a conflict.
Only local agents can mark an outcome verified or withdrawn; the owner's own
acknowledgement is recorded per request as owner-reported, never as verified.
Derived/consolidated summaries and headers quoted in a note body never create
or close cards. Every active tagged note is folded (no row cap), so unfinished
work is never silently dropped.
"""
import hashlib
import json
import re

SELECT_TAG = 'owner-action'
ACK_TAG = 'owner-action-ack'
ACK_UID_PREFIX = 'owner-action-uid:'
_CTRL_END = '---END_CONTROL---'
_CLOUD_PREFIX = '[Cloud contribution'
_SLUG = re.compile(r'^[a-z0-9][a-z0-9._-]{0,63}$')
_NODE = re.compile(r'^(?:cloud-)?[0-9a-f]{12,40}$')
_LIMIT = 300
_TRUST = {'local': 2, 'unverified': 1}


def _clean(value):
    """Single-line, bounded, control-character-free text (escaping is the UI's job)."""
    text = re.sub(r'[\x00-\x1f\x7f]+', ' ', str(value or '')).strip()
    return text[:_LIMIT]


def _tags(row):
    raw = row.get('tags')
    try:
        tags = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return None
    if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
        return None
    return tags


def derived(row, tags):
    """Consolidated/curator summaries quote old headers; they are history, not requests."""
    session = row.get('session') or ''
    return (row.get('agent_role') == 'curator'
            or row.get('agent_id') in ('cairn-consolidate', 'cairn-curator')
            or session.startswith(('consolidation-', 'curator-'))
            or any(t in ('consolidated', 'derived', 'curator') or t.startswith(('member:', 'derived:'))
                   for t in tags)
            or (row.get('query') or '').lstrip().startswith('[consolidated '))


def provenance(row, tags):
    """'local' for this machine's MCP agents; 'unverified' for bridged/cloud/unknown callers."""
    if ('caller-unverified' in tags or row.get('agent_id') == 'cairn-cloud-bridge'
            or (row.get('query') or '').lstrip().startswith(_CLOUD_PREFIX)
            or (row.get('session') or '').startswith('mcp-cairn-cloud-bridge')):
        return 'unverified'
    if (row.get('session') or '').startswith('mcp-'):
        return 'local'
    return 'unverified'


def control_block(text):
    """Header lines of the LEADING control block only; body text is never parsed."""
    lines = (text or '').splitlines()
    if lines and lines[0].lstrip().startswith(_CLOUD_PREFIX):
        lines = lines[1:]
    while lines and not lines[0].strip():
        lines = lines[1:]
    short = bool(lines and lines[0] == 'WORK: Cairn · Continuity')
    if not lines or not (short or lines[0].startswith('PROTOCOL:')):
        return None
    header = []
    for line in lines[:60]:
        if line.strip() == ('---' if short else _CTRL_END):
            return header
        header.append(line)
    return None  # unterminated block is not a control block


def _fields(value):
    out = {}
    for part in value.split(';'):
        if '=' not in part:
            continue
        name, _, val = part.partition('=')
        name = name.strip().lower()
        if name and name not in out:
            out[name] = _clean(val)
    return out


def parse(row):
    """Return (header, entries, tags) for a qualifying row, else None."""
    if row.get('status') != 'active' or row.get('kind') == 'conversation_turn':
        return None
    tags = _tags(row)
    if tags is None or derived(row, tags):
        return None
    block = control_block(row.get('query'))
    if block is None:
        return None
    if block and block[0] == 'WORK: Cairn · Continuity':
        seen = set()
        for line in block:
            name, sep, value = line.partition(':')
            if not sep or not name or (name in seen and not name.startswith('OWNER_ACTION')):
                return None
            seen.add(name)
        if len('\n'.join(block)) > 4000:
            return None
    header, entries = {}, []
    for line in block:
        name, sep, value = line.partition(':')
        if not sep:
            continue
        name = name.strip().upper()
        if name in ('OWNER_ACTION', 'OWNER_ACTION_DONE', 'OWNER_ACTION_WITHDRAWN'):
            f = _fields(value)
            if not (_SLUG.match(f.get('key', '')) and _SLUG.match(f.get('device', ''))):
                continue
            if name == 'OWNER_ACTION' and not (f.get('step') and f.get('where') and f.get('unlocks')):
                continue
            entries.append((name, f))
        elif name in ('MARKER', 'WORK', 'FROM', 'TO', 'STATUS') and name not in header:
            header[name] = _clean(value)
    if block and block[0] == 'WORK: Cairn · Continuity':
        # Only explicit tagged OWNER_ACTION entries create owner requests.
        # NEEDS_REPLY alone is a peer request and confers no owner obligation.
        header['MARKER'] = 'Cairn · Continuity'
    return header, entries, tags


def request_uid(account, marker, key, device, node):
    """Stable opaque id for ONE request (identity + source node)."""
    raw = '\x1f'.join((account or '', marker or '', key, device, node))
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()[:24]


def _ack_uid(ack):
    for t in _tags(ack) or []:
        if t.startswith(ACK_UID_PREFIX):
            return t[len(ACK_UID_PREFIX):]
    return None


def fold(rows, accounts=None, acks=()):
    """Fold ALL request rows and owner acknowledgements into cards.

    rows: dicts with id, rowid, kind, status, session, agent_id, agent_role,
    tags, query, timestamp. accounts: {session: account}. acks: resolved nodes
    tagged owner-action-ack + owner-action-uid:<uid> (parent = request node).
    """
    accounts = accounts or {}
    cards = {}
    for row in sorted(rows, key=lambda r: (r.get('timestamp') or '', r.get('rowid') or 0)):
        parsed = parse(row)
        if not parsed:
            continue
        header, entries, tags = parsed
        prov = provenance(row, tags)
        scope = (accounts.get(row.get('session')) or '', header.get('MARKER', ''))
        for name, f in entries:
            ident = scope + (f['key'], f['device'])
            card = cards.get(ident)
            if name == 'OWNER_ACTION':
                req = dict(uid=request_uid(*ident, row['id']), node=row['id'], step=f['step'],
                           where=f['where'], unlocks=f['unlocks'], requester=header.get('FROM', ''),
                           provenance=prov, at=row.get('timestamp'), supersedes=f.get('supersedes'),
                           acknowledged=None)
                if card is None or card['state'] in ('verified', 'withdrawn'):
                    # A new ask after a closed card is a fresh request (re-ask = check failed).
                    card = dict(account=scope[0], marker=scope[1], key=f['key'], device=f['device'],
                                state='open', current=[req], history=[], asks=1, conflict=False,
                                closed_by=None, unverified_claims=[], sources=[row['id']],
                                reopened=card is not None,
                                prior=(card['sources'] if card is not None else []))
                    cards[ident] = card
                    continue
                card['asks'] += 1
                card['sources'].append(row['id'])
                sup = req['supersedes']
                target = next((c for c in card['current'] if c['node'] == sup), None) if sup else None
                eligible = (target is not None and _NODE.match(sup)
                            and _TRUST[prov] >= _TRUST[target['provenance']])
                if eligible:
                    card['current'].remove(target)
                    card['history'].append(target)
                    card['current'].append(req)
                elif (dup := next((c for c in card['current'] if c['step'] == req['step']
                                   and c['where'] == req['where']), None)) is not None:
                    # Identical ask: collapse (removes nothing). Keep the more trusted copy
                    # visible so a local repeat is not shown as "unverified source".
                    if _TRUST[prov] > _TRUST[dup['provenance']]:
                        card['current'][card['current'].index(dup)] = req
                        card['history'].append(dup)
                    else:
                        card['history'].append(req)
                else:
                    card['current'].append(req)  # unlinked/ineligible different instruction: show both
                card['conflict'] = len(card['current']) > 1
            elif card is not None and card['state'] == 'open':
                card['sources'].append(row['id'])
                closer = dict(node=row['id'], by=header.get('FROM', ''), provenance=prov,
                              at=row.get('timestamp'),
                              evidence=f.get('evidence') or f.get('reason') or '')
                if prov != 'local':
                    card['unverified_claims'].append(closer)
                    continue  # bridged/cloud callers cannot verify or withdraw
                card['state'] = 'verified' if name == 'OWNER_ACTION_DONE' else 'withdrawn'
                card['closed_by'] = closer
    acked = {}
    for ack in acks:
        uid = _ack_uid(ack)
        if uid and ack.get('status') == 'active' and ack.get('kind') == 'resolved':
            if uid not in acked or (ack.get('timestamp') or '') > (acked[uid].get('timestamp') or ''):
                acked[uid] = ack
    for card in cards.values():
        latest_ask = max((r['at'] or '') for r in card['current'] + card['history'])
        for req in card['current']:
            ack = acked.get(req['uid'])
            if ack and ack.get('parent') == req['node'] and (ack.get('timestamp') or '') >= latest_ask:
                req['acknowledged'] = dict(node=ack['id'], at=ack.get('timestamp'))
        if card['state'] == 'open' and all(r['acknowledged'] for r in card['current']):
            card['state'] = 'owner_reported'
    out = list(cards.values())
    order = {'open': 0, 'owner_reported': 1, 'verified': 2, 'withdrawn': 3}
    out.sort(key=lambda c: (order[c['state']], c['current'][-1]['at'] or ''))
    return out


def represented_ids(cards):
    """Every node a card accounts for (requests, corrections, closers, claims)."""
    ids = set()
    for c in cards:
        ids.update(c['sources'])
        ids.update(c.get('prior', []))
    return {i for i in ids if isinstance(i, str) and _NODE.match(i)}


def find_open_request(cards, uid):
    """The single open, not-yet-acknowledged request with this uid, else None."""
    hits = [(c, r) for c in cards if c['state'] == 'open'
            for r in c['current'] if r['uid'] == uid and not r['acknowledged']]
    return hits[0] if len(hits) == 1 else None


def load(vault):
    """Fold every active owner-action note (selected through the covering tag index)."""
    conn = vault.conn

    def rows_tagged(tag):
        return [dict(r) for r in conn.execute(
            "SELECT rowid AS rowid, id, kind, status, session, agent_id, agent_role, tags, "
            "query, timestamp, parent FROM nodes WHERE rowid IN ("
            " SELECT rowid FROM nodes WHERE status='active' AND tags LIKE ?) "
            "ORDER BY timestamp, rowid", (f'%"{tag}"%',))]
    requests = rows_tagged(SELECT_TAG)
    acks = rows_tagged(ACK_TAG)
    sessions = {r['session'] for r in requests if r.get('session')}
    accounts = {}
    if sessions:
        marks = ','.join('?' for _ in sessions)
        for s in conn.execute(f'SELECT id, account FROM sessions WHERE id IN ({marks})', tuple(sessions)):
            accounts[s[0]] = s[1] or ''
    return fold(requests, accounts, acks)
