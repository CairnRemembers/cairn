"""Additive slot delivery ledger; legacy request bytes and deliveries stay intact.

Only stopped-store adoption calls add_schema. Runtime constructors and readers
never create or migrate. All transitions are append-only and version checked.
"""
import json
import sqlite3
from contextlib import closing
from m2c_admission import need, exact, identifier, encode, digest
import message_request_v3 as request

TABLES = (
    'CREATE TABLE slot_deliveries (message_id TEXT NOT NULL REFERENCES messages(id), slot_id TEXT NOT NULL, envelope TEXT NOT NULL, PRIMARY KEY(message_id,slot_id))',
    'CREATE TABLE slot_events (id INTEGER PRIMARY KEY, message_id TEXT NOT NULL, slot_id TEXT NOT NULL, state TEXT NOT NULL, evidence TEXT NOT NULL, FOREIGN KEY(message_id,slot_id) REFERENCES slot_deliveries(message_id,slot_id))',
    'CREATE TABLE slot_sessions (slot_id TEXT PRIMARY KEY, provider TEXT NOT NULL, native_id TEXT NOT NULL, workspace_id TEXT NOT NULL, UNIQUE(provider,native_id))',
    'CREATE TABLE slot_finals (message_id TEXT NOT NULL, slot_id TEXT NOT NULL, source_key TEXT NOT NULL, source_sha256 TEXT NOT NULL, body TEXT NOT NULL, receipt TEXT NOT NULL, PRIMARY KEY(message_id,slot_id), FOREIGN KEY(message_id,slot_id) REFERENCES slot_deliveries(message_id,slot_id))',
)
KEYS = {'slot_deliveries': 'message_id=NEW.message_id AND slot_id=NEW.slot_id',
        'slot_events': 'id=NEW.id', 'slot_sessions': 'slot_id=NEW.slot_id OR (provider=NEW.provider AND native_id=NEW.native_id)',
        'slot_finals': 'message_id=NEW.message_id AND slot_id=NEW.slot_id'}
DDL = request.DDL + TABLES + tuple(
    f"CREATE TRIGGER {table}_no_{verb.lower()} BEFORE {verb} ON {table} " +
    (f'WHEN EXISTS(SELECT 1 FROM {table} WHERE {key}) ' if verb == 'INSERT' else '') +
    "BEGIN SELECT RAISE(ABORT, 'immutable slot ledger'); END"
    for table, key in KEYS.items() for verb in ('UPDATE', 'DELETE', 'INSERT'))
TERMINAL = frozenset(('REPLIED', 'INTERRUPTED', 'NOT_SENT', 'UNAVAILABLE', 'COMPLETED_UNVERIFIED'))
TRANSITIONS = {None: {'SAVED'}, 'SAVED': {'DISPATCH_INTENT', 'NOT_SENT', 'UNAVAILABLE'},
    'DISPATCH_INTENT': {'QUEUED', 'TURN_FINISHED', 'DELIVERY_UNKNOWN', 'NOT_SENT', 'UNAVAILABLE', 'INTERRUPTED'},
    'QUEUED': {'CONSUMED', 'DELIVERY_UNKNOWN', 'SOURCE_CONFLICT', 'INTERRUPTED'},
    'TURN_FINISHED': {'CONSUMED', 'SOURCE_CONFLICT', 'INTERRUPTED', 'COMPLETED_UNVERIFIED'},
    'DELIVERY_UNKNOWN': {'CONSUMED', 'SOURCE_CONFLICT', 'INTERRUPTED'},
    'SOURCE_CONFLICT': {'INTERRUPTED'},
    'CONSUMED': {'REPLIED', 'SOURCE_CONFLICT', 'INTERRUPTED', 'COMPLETED_UNVERIFIED'}}


def add_schema(db):
    need(db.in_transaction, 'Explicit adoption transaction required.')
    for sql in DDL: db.execute(sql)


def check_schema(db):
    rows = [list(r) for r in db.execute('SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name')]
    actual = [r for r in rows if r[2] in TABLE_NAMES or r[1].startswith(('slot_', 'message_requests_v3'))]
    need(actual == schema_rows(), 'Slot schema differs from the admitted inventory.', 'schema', 409)


TABLE_NAMES = frozenset(('message_requests_v3', 'slot_deliveries', 'slot_events', 'slot_sessions', 'slot_finals'))


def schema_rows():
    # SQLite itself supplies the implicit unique-index inventory. Memory only;
    # neither this reader nor startup performs persistent schema creation.
    with closing(sqlite3.connect(':memory:')) as expected:
        for sql in DDL: expected.execute(sql)
        return [list(r) for r in expected.execute('SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name')]


def schema_version(db, legacy_sha):
    """Exact v1/v2/v3 closure. V3 must retain the complete historical v2 schema."""
    import message_store_v2
    rows = [list(r) for r in db.execute('SELECT type,name,tbl_name,sql FROM sqlite_master ORDER BY type,name')]
    extra = [r for r in rows if r[2] in TABLE_NAMES]
    if not extra: return message_store_v2.schema_rows(rows, legacy_sha)
    check_schema(db)
    base = [r for r in rows if r[2] not in TABLE_NAMES]
    need(message_store_v2.schema_rows(base, legacy_sha) == 2,
         'Slot adoption requires the retained request-v2 schema.', 'schema', 409)
    return 3


def state(db, mid, sid):
    row = db.execute('SELECT state FROM slot_events WHERE message_id=? AND slot_id=? ORDER BY id DESC LIMIT 1', (mid, sid)).fetchone()
    return row[0] if row else None


def transition(db, mid, sid, new, evidence):
    need(db.in_transaction)
    need(new in TRANSITIONS.get(state(db, mid, sid), set()), 'Invalid slot delivery transition.', 'conflict', 409)
    need(type(evidence) is dict and len(encode(evidence)) <= 16384)
    cursor = db.execute('INSERT INTO slot_events(message_id,slot_id,state,evidence) VALUES(?,?,?,?)',
                       (mid, sid, new, encode(evidence).decode()))
    return cursor.lastrowid


def session(db, sid):
    row = db.execute('SELECT provider,native_id,workspace_id FROM slot_sessions WHERE slot_id=?', (sid,)).fetchone()
    return dict(zip(('provider', 'native_id', 'workspace_id'), row)) if row else None


def bind_session(db, item, native_id):
    need(db.in_transaction); identifier(native_id)
    sid = item['slot_id']; old = session(db, sid)
    value = {k: item[k] for k in ('provider', 'workspace_id')} | {'native_id': native_id}
    if old:
        need(old == value, 'Managed native identity changed.', 'conflict', 409)
    else:
        db.execute('INSERT INTO slot_sessions VALUES(?,?,?,?)', (sid, item['provider'], native_id, item['workspace_id']))


def pending(db):
    # The oldest unresolved delivery occupies its slot. One busy slot never
    # masks another; UNKNOWN/CONFLICT/QUEUED are not eligible for another send.
    rows = db.execute('SELECT d.message_id,d.slot_id,e.state FROM slot_deliveries d '
        'JOIN slot_events e ON e.id=(SELECT max(id) FROM slot_events WHERE message_id=d.message_id AND slot_id=d.slot_id) '
        "WHERE e.state NOT IN ('REPLIED','INTERRUPTED','NOT_SENT','UNAVAILABLE','COMPLETED_UNVERIFIED') ORDER BY d.rowid").fetchall()
    seen = set(); result = []
    for mid, sid, status in rows:
        if sid not in seen and status == 'SAVED': result.append((mid, sid))
        seen.add(sid)
    return result


def select_context(db, owner, *, allow_unverified=False):
    frontier = db.execute('SELECT coalesce(max(id),0) FROM slot_events').fetchone()[0]
    previous = db.execute("SELECT coalesce(max(e.id),0) FROM slot_events e JOIN message_requests_v3 r ON r.message_id=e.message_id "
        "WHERE e.state='SAVED' AND json_extract(r.canonical,'$.owner.room_id')=?", (owner['room_id'],)).fetchone()[0]
    return select_interval(db, owner, previous, frontier, allow_unverified=allow_unverified)


def select_interval(db, owner, previous, frontier, *, allow_unverified=False):
    need(type(allow_unverified) is bool)
    completed = "e.state IN ('REPLIED','COMPLETED_UNVERIFIED')" if allow_unverified else "e.state='REPLIED'"
    ids = owner['slot_ids']; result = {}
    for target in ids:
        peers = {}
        for source in (s for s in ids if s != target and owner['room_sharing']):
            row = db.execute('SELECT e.id,f.message_id,f.source_key,f.source_sha256,f.body,r.canonical '
                'FROM slot_events e JOIN slot_finals f ON f.message_id=e.message_id AND f.slot_id=e.slot_id '
                'JOIN message_requests_v3 r ON r.message_id=f.message_id JOIN messages m ON m.id=f.message_id '
                'WHERE ' + completed + ' AND e.slot_id=? AND e.id>? AND e.id<=? '
                "AND m.author='Owner' AND m.origin='local_same_origin_ade' "
                "AND json_extract(r.canonical,'$.owner.room_id')=? "
                "AND EXISTS(SELECT 1 FROM json_each(r.canonical,'$.owner.slot_ids') WHERE value=?) "
                "AND EXISTS(SELECT 1 FROM json_each(r.canonical,'$.owner.slot_ids') WHERE value=?) "
                'ORDER BY e.id DESC LIMIT 1', (source, previous, frontier, owner['room_id'], target, source)).fetchone()
            peers[source] = None if row is None else {'room_id': owner['room_id'], 'message_id': row[1],
                'source_slot_id': source, 'addressed_slot_ids': json.loads(row[5])['owner']['slot_ids'],
                'source_key': row[2], 'source_sha256': row[3], 'completion_id': row[0], 'text': row[4]}
        result[target] = peers
    return result, previous, frontier


def verify(db, value, render_base, fits, *, allow_unverified=False):
    request.validate(value)
    owner = value['owner']; mid = owner['id']
    row = db.execute('SELECT body,recipients,request_sha,origin,author FROM messages WHERE id=?', (mid,)).fetchone()
    need(row is not None and tuple(row) == (owner['text'], encode(owner['slot_ids']).decode(), digest(value),
         'local_same_origin_ade', 'Owner'), 'Saved owner or request digest changed.')
    room = db.execute('SELECT conversation_id FROM message_conversations WHERE message_id=?', (mid,)).fetchall()
    need([r[0] for r in room] == [owner['room_id']], 'Saved slot room changed.')
    images = [dict(zip(('position','name','mime','size','sha256','filename'), r)) for r in db.execute(
        'SELECT position,name,mime,size,sha256,filename FROM attachments WHERE message_id=? ORDER BY position LIMIT 5', (mid,))]
    need(images == owner['attachments'], 'Saved slot images changed.')
    rows = db.execute('SELECT slot_id,envelope FROM slot_deliveries WHERE message_id=? ORDER BY slot_id', (mid,)).fetchall()
    need([r[0] for r in rows] == owner['slot_ids'], 'Saved slot fan-out changed.')
    saved = db.execute("SELECT id,slot_id FROM slot_events WHERE message_id=? AND state='SAVED' ORDER BY id", (mid,)).fetchall()
    need(sorted(r[1] for r in saved) == owner['slot_ids'], 'Saved slot event coverage changed.')
    first = min(r[0] for r in saved)
    frontier = db.execute('SELECT coalesce(max(id),0) FROM slot_events WHERE id<?', (first,)).fetchone()[0]
    previous = db.execute("SELECT coalesce(max(e.id),0) FROM slot_events e JOIN message_requests_v3 r ON r.message_id=e.message_id "
        "WHERE e.state='SAVED' AND e.id<? AND json_extract(r.canonical,'$.owner.room_id')=?",
        (first, owner['room_id'])).fetchone()[0]
    need((previous, frontier) == (value['previous_save_event'], value['save_event_frontier']), 'Saved owner frontier changed.')
    for sid, envelope in rows:
        expected = request.render(render_base(owner, sid), value['slots'][sid]['snapshot'], value['memory'], value['context'][sid])
        need(expected == envelope and fits(sid, envelope), 'Saved envelope changed.')
    selected, _, _ = select_interval(db, owner, value['previous_save_event'], value['save_event_frontier'], allow_unverified=allow_unverified)
    strict_selected = None
    for target, peers in value['context'].items():
        for source, quote in peers.items():
            candidate = selected[target][source]
            if quote['state'] == 'absent':
                absent = candidate is None
                if not absent and allow_unverified:
                    # Pre-sharing Everyday saves used the Strict selection rule.
                    # Preserve their frozen absence only if no REPLIED was omitted.
                    if strict_selected is None:
                        strict_selected, _, _ = select_interval(db, owner, value['previous_save_event'],
                            value['save_event_frontier'], allow_unverified=False)
                    absent = strict_selected[target][source] is None
                need(absent, 'Saved context omitted an eligible reply.')
                continue
            need(candidate is not None and all(candidate[k] == quote[k] for k in candidate if k != 'text')
                 and hashlib_sha(candidate['text']) == quote['original_sha256']
                 and candidate['text'].startswith(quote['text']), 'Saved quote provenance changed.')
    return value


def render_base(owner, sid, image_paths):
    """Shared deterministic wire bytes; callers verify local images first."""
    result = ('[ADE user message ' + owner['id'] + ']\nRoom: ' + owner['room_id'] +
              '\nSlot: ' + sid + '\n--- BEGIN USER MESSAGE ---\n' + owner['text'] + '\n--- END USER MESSAGE ---')
    need(type(image_paths) is list and len(image_paths) == len(owner['attachments'])
         and all(type(p) is str for p in image_paths))
    if image_paths:
        result += '\nOwner-attached pictures; open these verified local files before answering:\n' + '\n'.join(image_paths)
    return result


def fits(item, envelope):
    import platform_api as host
    if len(envelope.encode()) > 32768: return False
    binding = item.get('binding') or {}
    if binding.get('kind') == 'codex_queue':
        return host.command_fits([binding['executable'], 'queue', '--thread', binding['native_id'], '--message', envelope])
    return True


def verify_history(db, root, check_budget):
    """Validate every slot transition and its immutable retained request.

    Receipts are checked for internal consistency, never promoted to fresh
    native/vault evidence by passive inspection.
    """
    from pathlib import Path
    from image_storage import Store
    for table in ('message_requests_v3', 'slot_deliveries'):
        need(db.execute('SELECT 1 FROM '+table+' x LEFT JOIN messages m ON m.id=x.message_id '
                        'WHERE m.id IS NULL LIMIT 1').fetchone() is None, 'Orphan slot record.')
    for table in ('slot_events', 'slot_finals'):
        need(db.execute('SELECT 1 FROM '+table+' x LEFT JOIN slot_deliveries d '
            'ON d.message_id=x.message_id AND d.slot_id=x.slot_id WHERE d.message_id IS NULL LIMIT 1').fetchone() is None,
            'Orphan slot evidence.')
    need(db.execute('SELECT 1 FROM slot_deliveries d LEFT JOIN message_requests_v3 r ON r.message_id=d.message_id '
                    'WHERE r.message_id IS NULL LIMIT 1').fetchone() is None, 'Slot request missing.')
    need(db.execute('SELECT 1 FROM message_requests_v3 r JOIN message_requests_v2 v ON v.message_id=r.message_id LIMIT 1').fetchone() is None,
         'Ambiguous request version.')
    for table in ('deliveries','events','observations'):
        need(db.execute('SELECT 1 FROM '+table+' d JOIN message_requests_v3 r ON r.message_id=d.message_id LIMIT 1').fetchone() is None,
             'Slot message entered legacy delivery history.')
    requests = {}
    for (mid,) in db.execute('SELECT message_id FROM message_requests_v3 ORDER BY rowid'):
        check_budget()
        value = request.load_frozen(db, mid); owner = value['owner']
        paths = []
        for image in owner['attachments']:
            check_budget(); Store(Path(root)/'attachments').image(image)
            paths.append(str(Path(root)/'attachments'/image['filename']))
        verify(db, value, lambda o,s: render_base(o,s,paths), lambda s,e: fits(value['slots'][s],e))
        requests[mid] = value
    for mid, sid in db.execute('SELECT message_id,slot_id FROM slot_deliveries ORDER BY rowid'):
        check_budget(); current = None
        for status, raw in db.execute('SELECT state,evidence FROM slot_events WHERE message_id=? AND slot_id=? ORDER BY id',(mid,sid)):
            check_budget()
            need(type(raw) is str and len(raw.encode())<=16384, 'Oversized slot evidence.')
            evidence = json.loads(raw)
            need(type(evidence) is dict and encode(evidence).decode()==raw, 'Noncanonical slot evidence.')
            need(status in TRANSITIONS.get(current,set()), 'Broken slot state history.')
            current=status
        need(current is not None, 'Slot has no save event.')
        final=db.execute('SELECT source_key,source_sha256,body,receipt FROM slot_finals WHERE message_id=? AND slot_id=?',(mid,sid)).fetchone()
        need((final is not None)==(current=='REPLIED'), 'Slot final and completion disagree.')
        if final:
            key,pin,body,raw=final
            need(type(key) is str and 0<len(key)<=256 and type(pin) is str and len(pin)==64
                 and all(c in '0123456789abcdef' for c in pin) and type(body) is str
                 and 0<len(body.encode())<=1048576 and len(raw.encode())<=16384, 'Invalid retained final.')
            receipt=json.loads(raw)
            need(type(receipt) is dict and receipt.get('state')=='VERIFIED' and encode(receipt).decode()==raw,
                 'Invalid retained capture receipt.')
            need(evidence=={'source_key':key,'source_sha256':pin}, 'Final completion pin differs.')
    for sid,provider,native_id,workspace_id in db.execute('SELECT * FROM slot_sessions'):
        check_budget(); identifier(sid); identifier(native_id); identifier(workspace_id)
        matching=[v['slots'][sid] for v in requests.values() if sid in v['slots']]
        need(matching and all(i['mode']=='new_chat' and i['provider']==provider and i['workspace_id']==workspace_id
                            for i in matching), 'Retained managed session differs from its slot.')
    return requests


def hashlib_sha(text):
    import hashlib
    return hashlib.sha256(text.encode()).hexdigest()
