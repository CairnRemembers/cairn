"""Calendar-scoped Garden reader. Read-only; does not infer source identity."""
from datetime import date, datetime, time, timedelta, timezone
import json
import re


def parsed_tags(tags):
    if isinstance(tags, str):
        try:
            tags = json.loads(tags)
        except (ValueError, TypeError):
            return []
    return tags if isinstance(tags, list) else []


def valid_due(tags):
    tags = parsed_tags(tags)
    for tag in tags:
        if not isinstance(tag, str) or not re.fullmatch(r'due:\d{4}-\d{2}-\d{2}', tag):
            continue
        try:
            return date.fromisoformat(tag[4:]).isoformat()
        except ValueError:
            continue
    return None


def session_labels(vault, rows):
    """Display recorded metadata, never authenticate a writer from its ID."""
    result = {}
    for r in rows:
        label = result.setdefault(r['session'], dict(account=None, harness=None, account_locked=None, origins=set()))
        tags = parsed_tags(r['tags'])
        if r['kind'] == 'conversation_turn':
            model = (r['model'] or '').lower()
            if 'codex' in tags and (r['session'] or '').startswith('codex-'):
                label['origins'].add('Codex')
            elif 'claude' in model and 'conversation' in tags:
                label['origins'].add('Claude')
    # Older schemas may not have these metadata columns. No guessed account.
    columns = {r[1] for r in vault.conn.execute('PRAGMA table_info(sessions)')}
    available = [c for c in ('account', 'harness', 'account_locked') if c in columns]
    sessions = list(result)
    if available:
        for offset in range(0, len(sessions), 300):
            chunk = sessions[offset:offset+300]
            for r in vault.conn.execute('SELECT id,' + ','.join(available) +
                    ' FROM sessions WHERE id IN (' + ','.join('?' for _ in chunk) + ')', chunk):
                result[r['id']].update({c: r[c] for c in available})
    for label in result.values():
        origins = label.pop('origins')
        recorded_harness = {'codex': 'Codex', 'claude-code': 'Claude'}.get(label['harness'])
        if recorded_harness:
            origins.add(recorded_harness)
        label['origin'] = ', '.join(sorted(origins)) or 'Source unknown'
    return result


def work_source_metadata(vault, payload):
    """Decorate display only; preserve fold keys, counts, trust and actor claims."""
    columns = {r[1] for r in vault.conn.execute('PRAGMA table_info(sessions)')}
    fields = [c for c in ('account', 'harness', 'account_locked') if c in columns]
    works = payload.get('works', [])
    ids = list({w.get('source') for w in works if w.get('source')})
    metadata = {}
    if fields:
        for offset in range(0, len(ids), 300):
            chunk = ids[offset:offset+300]
            rows = vault.conn.execute('SELECT n.id,n.session,' + ','.join('s.'+c for c in fields) +
                ' FROM nodes n LEFT JOIN sessions s ON s.id=n.session WHERE n.id IN (' +
                ','.join('?' for _ in chunk) + ')', chunk)
            for r in rows:
                metadata[r['id']] = {c: r[c] for c in ['session']+fields}
    return {**payload, 'works': [{**w, 'source_metadata': metadata.get(w.get('source'), {})} for w in works]}


def day_scope(day=None, days_ago=0):
    selected = date.fromisoformat(day) if day else date.today() - timedelta(days=max(0, min(days_ago, 3650)))
    # Naive local midnight -> aware local instant, separately for EACH boundary.
    # Using today's fixed UTC offset for historical dates would break DST days.
    start = datetime.combine(selected, time.min).astimezone()
    end = datetime.combine(selected + timedelta(days=1), time.min).astimezone()
    return dict(day=selected.isoformat(), start=start.astimezone(timezone.utc).isoformat(),
                end=end.astimezone(timezone.utc).isoformat(),
                timezone=f'Server local: {start.tzname()} ({start.strftime("%z")})',
                end_offset=end.strftime('%z'))


CARD_COLUMNS = ('id,kind,gist,query,output_preview,session,model,speaker,timestamp,'
                'memory_tier,importance,stability_days,flagged,status,last_injected,tags')


def daily_rows(vault, scope):
    hidden = vault.hidden_ids()
    rows = vault.conn.execute(
        f"SELECT {CARD_COLUMNS} FROM nodes WHERE status='active' "
        "AND session NOT LIKE 'import-%' AND julianday(timestamp)>=julianday(?) "
        "AND julianday(timestamp)<julianday(?) ORDER BY julianday(timestamp), rowid",
        (scope['start'], scope['end']))
    return [r for r in rows if r['id'] not in hidden]


def conversation(vault, session, day=None, offset=0):
    """New reader contract; legacy /turns endpoint remains unchanged.

    Filter status/kind/hidden before slicing so total and continuation agree.
    Scope uses an absolute date, not an aging days_ago value. Parameterized SQL.
    Only fetch full turn bodies for the current visible page.
    """
    scope = day_scope(day) if day else None
    where = "session=? AND status='active' AND kind='conversation_turn'"
    args = [session]
    if scope:
        where += ' AND julianday(timestamp)>=julianday(?) AND julianday(timestamp)<julianday(?)'
        args += [scope['start'], scope['end']]
    hidden = vault.hidden_ids()
    ids = [r['id'] for r in vault.conn.execute(
        'SELECT id FROM nodes WHERE ' + where + ' ORDER BY julianday(timestamp), rowid', args)
        if r['id'] not in hidden]
    offset = max(0, offset)
    page_ids = ids[offset:offset+300]
    turns = []
    if page_ids:
        rows = vault.conn.execute(
            'SELECT id,kind,speaker,model,timestamp,episodic_text,output_preview,query FROM nodes '
            'WHERE id IN (' + ','.join('?' for _ in page_ids) + ')', page_ids)
        by_id = {r['id']: r for r in rows}
        for nid in page_ids:
            r = by_id[nid]
            turns.append(dict(id=nid, kind=r['kind'], speaker=r['speaker'] or 'agent',
                              model=r['model'] or 'unknown', ts=r['timestamp'] or '',
                              text=r['episodic_text'] or r['output_preview'] or r['query'] or ''))
    return dict(session=session, day=day, scope=scope, turns=turns, count=len(turns),
                offset=offset, total=len(ids), next_offset=offset+len(turns) if offset+len(turns)<len(ids) else None)


def conversation_starts(vault, sessions):
    """Only visible active conversation turns contribute the full-history label."""
    if not sessions:
        return {}
    hidden = vault.hidden_ids()
    result = {}
    # Bound the IN expression; large Today sets still retain every session.
    sessions = list(sessions)
    for offset in range(0, len(sessions), 300):
        chunk = sessions[offset:offset+300]
        rows = vault.conn.execute(
            "SELECT id,session,timestamp FROM nodes WHERE status='active' AND kind='conversation_turn' "
            'AND session IN (' + ','.join('?' for _ in chunk) + ') ORDER BY julianday(timestamp), rowid', chunk)
        for r in rows:
            if r['id'] not in hidden:
                result.setdefault(r['session'], r['timestamp'])
    return result
