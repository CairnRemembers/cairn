"""Work status fold for the ADE status strip (pure, read-only, deterministic). R2.

A relay note joins a work row by an explicit line in its LEADING control block:
    WORK: key=<slug>; label=<short text>
It may also state, all verbatim and evidence only:
    NEXT: owner|agent|unknown        (absent -> unknown; TO is kept verbatim as the named destination)
    BLOCKER: <text>                  (absent -> "none stated"; never guessed from STATUS)
    APPROVAL: ref=<node>; scope=<text>   (a reported claim, never authorization; never inherited)

Identity and trust lanes:
  * scope = (account, marker, work key). The account comes from native session provenance (sessions.account,
    joined by the loader), NEVER from FROM text. A missing account is its own 'unknown' lane. A work shared
    by agents on different accounts shows one lane per account under the same (marker, key) heading;
    lanes are never merged by inference.
  * Within a lane the newest LOCAL note governs. An unverified (bridged/cloud) note never supersedes it: a
    newer, differing unverified note is shown as a conflict. The same rule applies to inferred threads.
  * Notes without WORK are never hidden. They are grouped by REPLY_TO root, and the traversal never crosses
    an account, a marker or a keyed work. These groups are labelled inferred.
  * State is folded from FULL history (the loader has no time cutoff). Display may collapse settled
    old inferred threads, but anything with a pending next step stays visible regardless of age, and
    the coverage numbers are always reported.
No writes, no polling, no reminders, no expiry, no auto-close.
"""
from datetime import datetime, timezone
import re

from cairn import owner_actions as oa

STALE_HOURS = 6          # provisional, display-only age marker
RECENT_HOURS = 48        # display window for SETTLED inferred threads only
_SLUG = re.compile(r'^[a-z0-9][a-z0-9._-]{0,63}$')
_NEXT = ('owner', 'agent', 'unknown')
_MIN = datetime.min.replace(tzinfo=timezone.utc)


def _ts(value):
    try:
        t = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
        return t if t.tzinfo else t.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def header_map(header):
    """First occurrence wins, like owner_actions; values are cleaned single lines."""
    out = {}
    for line in header or ():
        name, sep, value = line.partition(':')
        name = name.strip().upper()
        if sep and re.fullmatch(r'[A-Z_]{2,32}', name) and name not in out:
            out[name] = oa._clean(value)
    return out


def note(row):
    """Normalise one vault row into a relay note dict, or None if it is not a qualifying relay note."""
    if row.get('status') != 'active' or row.get('kind') == 'conversation_turn':
        return None
    tags = oa._tags(row)
    if tags is None or oa.derived(row, tags):
        return None
    header = oa.control_block(row.get('query'))
    if header is None:
        return None
    h = header_map(header)
    if not h.get('PROTOCOL', '').startswith('CAIRN_RELAY_') or not h.get('MARKER'):
        return None
    work = oa._fields(h['WORK']) if 'WORK' in h else {}
    key = work.get('key', '').lower()
    approval = oa._fields(h['APPROVAL']) if 'APPROVAL' in h else None
    nxt = h.get('NEXT', '').strip().lower()
    acct = row.get('account')
    return dict(
        id=row['id'], rowid=row.get('rowid', 0), ts=row.get('timestamp'), at=_ts(row.get('timestamp')),
        account=acct if isinstance(acct, str) and acct.strip() else 'unknown',
        trust=oa.provenance(row, tags), marker=h['MARKER'], frm=h.get('FROM', ''), to=h.get('TO', ''),
        status=h.get('STATUS', ''), reply_to=h.get('REPLY_TO', ''),
        return_required=h.get('RETURN_REQUIRED', '').upper().startswith('YES'),
        next_kind=nxt if nxt in _NEXT else 'unknown',
        work_key=key if _SLUG.match(key) else None, work_label=work.get('label') or None,
        work_invalid=('WORK' in h and not _SLUG.match(key)),
        blocker=h.get('BLOCKER') or None,
        approval=None if approval is None else dict(ref=approval.get('ref') or None, scope=approval.get('scope') or None),
    )


def _order(n):
    return (n['at'] or _MIN, n['rowid'], n['id'])


def _govern(ns):
    """Local governance for one lane: (governing note, conflict dict or None, provenance label)."""
    local = [x for x in ns if x['trust'] == 'local']
    unver = [x for x in ns if x['trust'] != 'local']
    gov = local[-1] if local else unver[-1]
    conflict = None
    if local and unver and _order(unver[-1]) > _order(local[-1]) and (
            unver[-1]['status'] != local[-1]['status'] or unver[-1]['return_required'] != local[-1]['return_required']):
        u = unver[-1]
        conflict = dict(unverified_status=u['status'], unverified_source=u['id'], unverified_at=u['ts'],
                        unverified_return_required=u['return_required'])
    return gov, conflict, ('local' if local else 'unverified-only')


def _summary(n, now):
    age_h = None if (n['at'] is None or now is None) else round((now - n['at']).total_seconds() / 3600, 2)
    pending = n['return_required']
    ap = n['approval']
    return dict(
        status=n['status'], at=n['ts'], age_hours=age_h, source=n['id'], frm=n['frm'], trust=n['trust'],
        claim='agent-reported',
        pending=pending,
        destination=n['to'] if pending else None,             # verbatim TO, only when a return is required
        next=n['next_kind'] if pending else None,              # explicit NEXT, absent -> unknown
        blocker=n['blocker'] or 'none stated',
        approval=('none stated' if ap is None else
                  'approval scope unknown' if not (ap['ref'] and ap['scope']) else
                  'reported: ref %s; scope %s' % (ap['ref'], ap['scope'])),
        stale=bool(pending and age_h is not None and age_h > STALE_HOURS),
    )


def _resolve(n, by_id):
    rt = n['reply_to']
    if not rt:
        return None
    t = by_id.get(rt)
    if t is None and len(rt) >= 8:
        cands = [x for i, x in by_id.items() if i.startswith(rt)]
        t = cands[0] if len(cands) == 1 else None
    return t


def fold(rows, now=None):
    """Return works, inferred threads, invalid WORK lines and coverage, all from the rows given."""
    now = now or datetime.now(timezone.utc)
    notes = sorted((n for n in (note(r) for r in rows) if n), key=_order)
    by_id = {n['id']: n for n in notes}
    works, threads, invalid = {}, {}, []
    for n in notes:
        if n['work_invalid']:
            invalid.append(n['id'])
        if n['work_key']:
            works.setdefault((n['account'], n['marker'], n['work_key']), []).append(n)
            continue
        root, seen = n, set()
        while root['id'] not in seen:
            seen.add(root['id'])
            t = _resolve(root, by_id)
            if t is None or t['work_key'] or t['marker'] != n['marker'] or t['account'] != n['account']:
                break
            root = t
        threads.setdefault((n['account'], n['marker'], root['id']), []).append(n)

    out_works = []
    for (account, marker, key), ns in works.items():
        gov, conflict, prov = _govern(ns)
        local = [x for x in ns if x['trust'] == 'local']
        label = next((x['work_label'] for x in reversed(local or ns) if x['work_label']), key)
        out_works.append(dict(account=account, marker=marker, key=key, label=label, provenance=prov,
                              notes=len(ns), conflict=conflict, **_summary(gov, now)))
    out_works.sort(key=lambda w: (w['marker'], w['key'], w['account']))

    out_threads = []
    for (account, marker, root), ns in threads.items():
        gov, conflict, prov = _govern(ns)
        out_threads.append(dict(account=account, marker=marker, root=root, inferred=True, provenance=prov,
                                notes=len(ns), members=[x['id'] for x in ns], conflict=conflict, **_summary(gov, now)))
    out_threads.sort(key=lambda t: (t['at'] or ''), reverse=True)
    return dict(works=out_works, inferred_threads=out_threads, invalid_work_lines=invalid,
                coverage=dict(relay_notes=len(notes), keyed_notes=sum(len(v) for v in works.values()),
                              inferred_notes=sum(len(v) for v in threads.values())))


def display(result, recent_hours=RECENT_HOURS):
    """Display selection: every work, every PENDING or CONFLICTING inferred thread (any age), and settled inferred
    threads from the recent window. Older settled ones are collapsed but counted, never dropped from the fold."""
    shown, collapsed = [], 0
    for t in result['inferred_threads']:
        recent = t['age_hours'] is not None and t['age_hours'] <= recent_hours
        if t['pending'] or t['conflict'] or recent:
            shown.append(t)
        else:
            collapsed += 1
    return dict(works=result['works'], inferred_threads=shown, collapsed_settled_threads=collapsed,
                coverage=result['coverage'])


def counts(result, owner_cards=()):
    """Separate numbers; never summed. 'Agent follow-ups' because RETURN_REQUIRED alone is not a review request.
    owner_cards=None means the owner-card section is UNAVAILABLE -> None (rendered 'unavailable', never 0)."""
    rows = result['works']
    return dict(
        owner_action_cards=None if owner_cards is None else
        sum(1 for c in owner_cards if c.get('state') in ('open', 'owner_reported')),
        works_next_owner=sum(1 for w in rows if w['pending'] and w['next'] == 'owner'),
        works_agent_followups_pending=sum(1 for w in rows if w['pending'] and w['next'] == 'agent'),
        works_pending_next_unknown=sum(1 for w in rows if w['pending'] and w['next'] == 'unknown'),
        works_conflicting=sum(1 for w in rows if w['conflict']),
        inferred_threads_pending=sum(1 for t in result['inferred_threads'] if t['pending']),
        works=len(rows), inferred_threads=len(result['inferred_threads']))


def load(vault):
    """Read-only query of ALL active relay notes with native account provenance (no time cutoff)."""
    cur = vault.conn.execute(
        "SELECT n.rowid AS rowid, n.id, n.timestamp, n.status, n.kind, n.session, n.agent_id, n.agent_role, "
        "n.tags, n.query, s.account AS account FROM nodes n LEFT JOIN sessions s ON s.id = n.session "
        "WHERE n.status='active' AND n.query LIKE '%PROTOCOL: CAIRN_RELAY_%' ORDER BY n.timestamp, n.rowid")
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r)) for r in cur.fetchall()]


def page(result, filt='all', page_no=1, size=50):
    """Page the COMPLETE inferred-thread fold (not display()): filter all|unconfirmed|conflict.
    'unconfirmed' = the governing note requested a return; it is not a verified pending task.
    RETURN_REQUIRED NO is 'no return requested', which does not mean settled or resolved."""
    rows = result['inferred_threads']
    if filt == 'unconfirmed':
        rows = [t for t in rows if t['pending']]
    elif filt == 'conflict':
        rows = [t for t in rows if t['conflict']]
    elif filt != 'all':
        raise ValueError('filter must be all, unconfirmed or conflict')
    size = max(1, min(int(size), 200))
    pages = max(1, -(-len(rows) // size))
    page_no = max(1, min(int(page_no), pages))
    return dict(filter=filt, page=page_no, pages=pages, total=len(rows),
                items=rows[(page_no - 1) * size: page_no * size])


def unkeyed_summary(result):
    t = result['inferred_threads']
    return dict(threads=len(t), unconfirmed_returns=sum(1 for x in t if x['pending']),
                conflicts=sum(1 for x in t if x['conflict']), notes=result['coverage']['inferred_notes'])


def _claude_cli_candidates():
    r"""Desktop CLI paths, packaged roots first, then APPDATA; never search PATH.

    Mirrors accounts._desktop_store_roots() for Windows MSIX backing paths.
    Keep this bounded CLI-only lookup separate from session/account discovery.
    Return unique resolved files with parsed numeric versions and path provenance.
    """
    import os
    from pathlib import Path

    roots = []
    local = os.environ.get('LOCALAPPDATA')
    if local:
        try:
            roots.extend((p / 'LocalCache' / 'Roaming' / 'Claude' / 'claude-code', 'packaged')
                         for p in sorted((Path(local) / 'Packages').glob('Claude_*')))
        except OSError:
            pass
    appdata = os.environ.get('APPDATA')
    if appdata:
        roots.append((Path(appdata) / 'Claude' / 'claude-code', 'appdata'))
    found = {}
    for root, kind in roots:
        try:
            for path in root.glob('*/*/claude.exe'):
                version = path.parent.parent.name
                if not re.fullmatch(r'[0-9]+(?:\.[0-9]+)*', version):
                    continue
                try:
                    resolved = path.resolve(strict=True)
                    if not resolved.is_file():
                        continue
                except (OSError, RuntimeError):
                    continue
                # normcase also collapses case aliases on Windows. Packaged wins
                # provenance when APPDATA points to the same backing executable.
                key = os.path.normcase(str(resolved))
                found.setdefault(key, (tuple(map(int, version.split('.'))), str(resolved), kind))
        except OSError:
            continue
    # Highest numeric version; same-version ties use the lexical resolved path.
    return sorted(sorted(found.values(), key=lambda c: (os.path.normcase(c[1]), c[1])),
                  key=lambda c: c[0], reverse=True)


def claude_runtime(timeout=5):
    r"""ONE read-only `claude agents --json` call per page render (never polled),
    preceded by a capability check. Highest parsed desktop CLI version across
    packaged and %APPDATA%\Claude\claude-code roots, never PATH. Any failure -> state 'unknown'.
    Supplementary only: busy/idle says nothing about whether any work is complete."""
    import json as _json, subprocess
    out = dict(state='unknown', supplementary=True, note='runtime busy/idle is not work completion')
    try:
        exes = _claude_cli_candidates()
        if not exes:
            return dict(out, reason='desktop-bundled CLI not found')
        version, exe, kind = exes[0]
        out['cli_version'] = '.'.join(map(str, version))
        out['cli_path_kind'] = kind
        flags = getattr(subprocess, 'CREATE_NO_WINDOW', 0)
        h = subprocess.run([exe, 'agents', '--help'], capture_output=True, text=True, timeout=timeout, creationflags=flags)
        if h.returncode != 0:
            return dict(out, reason='capability check exited %s' % h.returncode)
        if '--json' not in (h.stdout or ''):
            return dict(out, reason='this CLI has no agents --json')
        r = subprocess.run([exe, 'agents', '--json'], capture_output=True, text=True, timeout=timeout, creationflags=flags)
        if r.returncode != 0:
            return dict(out, reason='agents --json exited %s' % r.returncode)
        sessions = _json.loads(r.stdout)
        if not isinstance(sessions, list):
            return dict(out, reason='unexpected output shape')
        statuses = {}
        for s in sessions:
            st = s.get('status') if isinstance(s, dict) and isinstance(s.get('status'), str) else 'unknown'
            statuses[st] = statuses.get(st, 0) + 1
        return dict(out, state='observed', sessions=len(sessions), statuses=statuses)
    except Exception as exc:
        return dict(out, reason=type(exc).__name__)


def strip_payload(vault, owner_loader, runtime=claude_runtime):
    """Assemble /api/garden/work-status with per-section availability. A failing section reports
    'unavailable: <Type>' and its numbers become None; it never turns into a false zero, and valid
    sections stay usable. A whole-fold failure is reported by the caller as an error, not as empty work."""
    res = fold(load(vault))
    sections = dict(works='ok', owner_cards='ok', runtime='ok')
    try:
        cards = owner_loader(vault)
    except Exception as exc:
        cards, sections['owner_cards'] = None, 'unavailable: ' + type(exc).__name__
    try:
        rt = runtime()
    except Exception as exc:
        rt, sections['runtime'] = dict(state='unknown', reason=type(exc).__name__, supplementary=True), 'unavailable'
    return dict(works=res['works'], counts=counts(res, cards), coverage=res['coverage'], unkeyed=unkeyed_summary(res),
                invalid_work_lines=res['invalid_work_lines'], sections=sections,
                runtime=dict(claude=rt, codex=dict(state='unknown'), specs=dict(state='unknown')))


def relay_note(vault, node_id):
    """Read-only lookup of ONE qualifying relay note for source/member navigation (None if not a relay note)."""
    rows = vault.conn.execute(
        "SELECT n.rowid AS rowid, n.id, n.timestamp, n.status, n.kind, n.session, n.agent_id, n.agent_role, "
        "n.tags, n.query, s.account AS account FROM nodes n LEFT JOIN sessions s ON s.id = n.session WHERE n.id = ?",
        (str(node_id),))
    cols = [d[0] for d in rows.description]
    r = rows.fetchone()
    if r is None:
        return None
    row = dict(zip(cols, r))
    n = note(row)
    if n is None:
        return None
    return dict(id=row['id'], account=n['account'], trust=n['trust'], marker=n['marker'], ts=row['timestamp'],
                header=oa.control_block(row['query']) or [], body=(row['query'] or '').split('---END_CONTROL---', 1)[-1].strip())
