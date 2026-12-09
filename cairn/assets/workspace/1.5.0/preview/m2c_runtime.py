"""Owner-send runtime for admitted slot-addressed messaging.

The sealed caller owns the process lock, lifecycle grant and schema adoption.
Constructing this object only inspects an existing store. Dispatch and capture
are explicit operations; no timer, native session, migration or send on GET.
"""
from contextlib import contextmanager, nullcontext
from concurrent.futures import ThreadPoolExecutor, wait
from functools import wraps
from datetime import datetime, timezone
import hashlib
import json
import re
from pathlib import Path
import sqlite3
import subprocess
import threading
import time
import uuid

import platform_api as host
from m2c_admission import need, identifier, encode, digest, Refused, slot, validate_snapshot, exact
import m2c_managed as managed
import message_request_v3 as request
import message_store_v3 as store


def operation(kind):
    def decorate(method):
        @wraps(method)
        def wrapped(self, *args, **kwargs):
            with self.lifecycle.operation(kind) if self.lifecycle else nullcontext():
                return method(self, *args, **kwargs)
        return wrapped
    return decorate


class Runtime:
    def __init__(self, database, config_store, *, guard, binaries, linked, captures,
                 memory=None, image_check=None, execute=managed.execute, lifecycle=None,
                 collaboration_id=None, capture_boot=None, image_store=None, binary_policy=None):
        self.path = host.plain(Path(database))
        need(self.path.is_file() and self.path.stat().st_nlink == 1)
        need(callable(guard) and callable(execute) and type(binaries) is dict
             and type(linked) is dict and type(captures) is dict)
        self.config, self.catalog, self.guard = config_store, config_store.catalog, guard
        self.binaries, self.linked, self.captures = binaries, linked, captures
        if binary_policy is not None:
            from m2d_engines import Binaries
            need(type(binary_policy) is Binaries and lifecycle is None,
                 'Everyday binary discovery cannot override sealed lifecycle pins.')
        self.binary_policy = binary_policy
        self.everyday_mode = binary_policy is not None
        self.memory, self.image_check, self.execute = memory, image_check, execute
        self.image_store = image_store
        if image_store is not None:
            from image_storage import Store
            need(type(image_store) is Store, 'An admitted image store is required.')
            self.image_check = self.image_paths
        self.lifecycle = lifecycle
        if collaboration_id is not None: identifier(collaboration_id)
        need(capture_boot is None or type(capture_boot) is str and 1 <= len(capture_boot) <= 128)
        self.collaboration_id = collaboration_id
        self.capture_boot = lifecycle.boot_id if lifecycle is not None else capture_boot
        need(lifecycle is None or capture_boot is None or capture_boot == lifecycle.boot_id,
             'Owner capture boot differs from reserved lifecycle.')
        if lifecycle is not None:
            from everyday_control import Lifecycle
            need(type(lifecycle) is Lifecycle and lifecycle.guard is guard,
                 'Slot runtime must use the reserved lifecycle guard.')
            self.guard = lifecycle.preflight
        self.lock = threading.RLock()
        self.effect_lock = threading.RLock()
        self.slot_locks = {}
        self.cancelled = threading.Event()
        self.turn_cancels = {}
        self.executor = None
        self.futures = {}
        self.activities = {}
        if self.everyday_mode:
            self.steps = {}; self.tool_steps = {}; self.contexts = {}; self.continuity_local = threading.local()
            self.continuity = None
        with self.connection() as db:
            self.check_schema(db)
            if self.collaboration_id is not None:
                row = db.execute("SELECT value FROM metadata WHERE key='collaboration_id'").fetchone()
                need(row is not None and row[0] == self.collaboration_id,
                     'Owner capture collaboration differs from retained store.')

    @contextmanager
    def connection(self, *, write=False, effect='save_commit'):
        borrowed = getattr(self.continuity_local, 'db', None) if self.everyday_mode else None
        if borrowed is not None:
            yield borrowed
            if write: self.guard(effect)
            return
        need(host.plain(self.path) == self.path and self.path.stat().st_nlink == 1, 'Message store path changed.')
        db = sqlite3.connect(self.path.as_uri() + ('?mode=rw' if write else '?mode=ro'),
                             uri=True, isolation_level=None, timeout=2)
        try:
            db.execute('PRAGMA trusted_schema=OFF')
            db.execute('PRAGMA foreign_keys=ON'); db.execute('PRAGMA recursive_triggers=ON')
            if write: db.execute('PRAGMA synchronous=FULL')
            else: db.execute('PRAGMA query_only=ON')
            db.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            self.check_schema(db)
            yield db
            if write: self.guard(effect)
            db.execute('COMMIT')
        finally:
            if db.in_transaction: db.execute('ROLLBACK')
            db.close()

    def check_schema(self, db):
        store.check_schema(db)
        if self.lifecycle is not None:
            from everyday_consistency import OUTBOX_SCHEMA_SHA256
            need(store.schema_version(db, OUTBOX_SCHEMA_SHA256) == 3,
                 'Reserved slot runtime requires the complete retained schema.')

    def roster(self, room, ids):
        identifier(room)
        config = getattr(self.continuity_local, 'config', self.config) if self.everyday_mode else self.config
        rows = {s['slot_id']: s for s in config.read()['slots'] if s['room_id'] == room and s['slot_id'] in ids}
        need(set(rows) == set(ids), 'Selected slots changed.', 'conflict', 409)
        if self.everyday_mode and self.continuity is not None:
            need(not any(self.continuity.retired(sid) for sid in ids), 'Selected seat is retired.', 'conflict', 409)
        return rows

    def admit_slot(self, item):
        slot({k: item[k] for k in ('slot_id', 'room_id', 'teammate_id', 'provider', 'model',
              'mode', 'binding_id', 'workspace_id', 'overrides')} |
             ({'access_level': item['access_level']} if 'access_level' in item else {}))
        need(validate_snapshot(item['snapshot']) == item['snapshot'], 'Slot behavior snapshot changed.')
        self.catalog.workspace(item['workspace_id'])
        provider = item['provider']
        need(provider in self.captures and callable(self.captures[provider]),
             'Source and capture verification are not admitted for this provider.', 'unavailable', 409)
        if item['mode'] == 'link_existing':
            binding = self.catalog.binding(item['binding_id'], provider)
            need(binding.get('workspace_id') == item['workspace_id']
                 and Path(binding.get('cwd','')) == self.catalog.workspace(item['workspace_id']),
                 'Linked chat belongs to another enrolled workspace.', 'conflict',409)
            adapter = self.linked.get(binding.get('kind'))
            need(adapter is not None, 'Linked chat transport is unavailable.', 'unavailable', 409)
            need(not item['snapshot']['model'] or item['snapshot']['model'] == binding.get('model'),
                 'A linked chat keeps its native model. Choose a matching model or a fresh chat.', 'conflict', 409)
            adapter.check(binding)
            return {**item, 'binding': binding, 'image_capable': adapter.image_capable is True}
        need((provider in self.binaries or self.binary_policy is not None) and provider in ('claude', 'codex', 'gemini'),
             'Fresh chat transport is unavailable for this provider.', 'unavailable', 409)
        if self.everyday_mode and provider == 'gemini':
            if self.binary_policy.driver(provider) is None: self.binary_policy.refresh(provider)
            need(self.binary_policy.driver(provider) != 'agy' or item.get('access_level', 'read_only') == 'workspace_edit',
                 'Antigravity CLI has no qualified read-only mode. Link an existing chat or choose workspace edit explicitly.',
                 'unavailable', 409)
        managed.executable(self.binary(provider, self.catalog.workspace(item['workspace_id'])), provider)
        return {**item, 'binding': None, 'image_capable': True}

    def binary(self, provider, workspace):
        return (self.binary_policy.resolve(provider, workspace) if self.binary_policy is not None
                else self.binaries[provider])

    def render_base(self, owner, sid):
        # No persona, role or memory appears unless expressly selected.
        paths=[]
        if owner['attachments']:
            need(callable(self.image_check), 'Image verification is unavailable.', 'unavailable', 409)
            paths = self.image_check(owner['attachments'])
            need(type(paths) is list and len(paths) == len(owner['attachments']) and all(type(p) is str for p in paths))
        return store.render_base(owner,sid,paths)

    def image_paths(self, images):
        paths = []
        for item in images:
            self.image_store.image(item)
            paths.append(str(self.image_store.root / item['filename']))
        return paths

    def fits(self, item, envelope):
        return store.fits(item,envelope)

    def saved(self, mid):
        identifier(mid)
        with self.connection() as db:
            value = request.load_frozen(db, mid)
            return {'id': mid, 'state': 'SAVED' if value else 'UNCONFIRMED',
                    'request_sha256': digest(value) if value else None}

    def status(self, mid):
        identifier(mid)
        with self.connection() as db:
            value = request.load_frozen(db, mid)
            if value is None: return {'id': mid, 'state': 'UNCONFIRMED', 'slots': [],
                                     'activity': None, 'awaiting_native_approval': False}
            slots = []
            for sid in value['owner']['slot_ids']:
                state = store.state(db, mid, sid)
                slots.append({'slot_id': sid, 'state': state,
                    'capture_status': 'UNVERIFIED' if self.everyday_mode else 'VERIFIED' if state == 'REPLIED' else 'PENDING',
                    'activity': self.activities.get((mid, sid)) if state == 'DISPATCH_INTENT' else None,
                    # A queue acknowledgement proves delivery only. None of the
                    # admitted linked readers currently proves a pending native
                    # permission request, so do not present one as observed.
                    'awaiting_native_approval': False,
                    **({'steps': list(self.steps.get((mid, sid), [])) if state == 'DISPATCH_INTENT' else self.final_steps(db, mid, sid)}
                       if self.everyday_mode else {}),
                    **self.diagnostics(db, mid, sid, value['slots'][sid]['provider'])})
            return {'id': mid, 'state': 'SAVED', 'request_sha256': digest(value),
                    'slots': slots, 'activity': next((s['activity'] for s in slots if s['activity']), None),
                    'awaiting_native_approval': any(s['awaiting_native_approval'] for s in slots)}

    def activity(self, mid, sid, stage):
        need(stage in (None, 'thinking', 'reading', 'using_tool', 'writing'))
        with self.lock:
            if stage is None:
                self.activities.pop((mid, sid), None)
                if self.everyday_mode:
                    self.steps.pop((mid, sid), None); self.tool_steps.pop((mid, sid), None)
            else: self.activities[mid, sid] = stage

    def step(self, mid, sid, value):
        if not self.everyday_mode: return
        from m2d_continuity import bounded_steps, finished_steps
        with self.lock:
            steps = self.steps.setdefault((mid, sid), [])
            clean = bounded_steps([value])
            if clean and (not steps or steps[-1] != clean[0]): steps.append(clean[0])
            self.steps[mid, sid] = steps[-12:]
            tools = self.tool_steps.setdefault((mid, sid), [])
            for step in finished_steps(clean):
                if not tools or tools[-1] != step: tools.append(step)
            self.tool_steps[mid, sid] = tools[-12:]

    def final_steps(self, db, mid, sid):
        from m2d_continuity import finished_steps
        row = db.execute('SELECT receipt FROM slot_finals WHERE message_id=? AND slot_id=?', (mid, sid)).fetchone()
        return finished_steps(json.loads(row[0]).get('steps', [])) if row else []

    def context(self, sid, value):
        if self.everyday_mode:
            with self.lock:
                if getattr(self, 'trust', None) is not None:
                    item = next((s for s in self.config.read()['slots'] if s['slot_id'] == sid), None)
                    if item is not None: self.trust.view(item, value.get('serving_model'))
                self.contexts[sid] = dict(value)

    def blocker(self, db, mid, sid):
        """The earlier delivery that is holding this saved message, if any."""
        row = db.execute('SELECT d.message_id,e.state FROM slot_deliveries d '
            'JOIN slot_events e ON e.id=(SELECT max(id) FROM slot_events WHERE message_id=d.message_id AND slot_id=d.slot_id) '
            'WHERE d.slot_id=? AND e.state NOT IN (' + ','.join('?' * len(store.TERMINAL)) + ') ORDER BY d.rowid LIMIT 1',
            (sid, *sorted(store.TERMINAL))).fetchone()
        return row[0] if row and row[0] != mid and row[1] in ('DELIVERY_UNKNOWN', 'SOURCE_CONFLICT', 'TURN_FINISHED') else None

    def diagnostics(self, db, mid, sid, provider):
        if self.everyday_mode and store.state(db, mid, sid) == 'SAVED':
            held = self.blocker(db, mid, sid)
            if held: return {**managed.diagnostic(provider, 'blocked_by_earlier'), 'blocked_by': held}
        for (raw,) in db.execute('SELECT evidence FROM slot_events WHERE message_id=? AND slot_id=? ORDER BY id DESC', (mid, sid)):
            code = json.loads(raw).get('error_code')
            if code in managed.ERROR_CODES: return managed.diagnostic(provider, code)
        return managed.diagnostic(provider, None)

    def history(self, room_id, after=0):
        identifier(room_id)
        need(type(after) is int and 0 <= after <= 9007199254740991, 'Invalid history cursor.')
        with self.connection() as db:
            rows = db.execute('SELECT m.rowid,m.id,m.created,m.body,r.canonical FROM messages m '
                'JOIN message_requests_v3 r ON r.message_id=m.id '
                "WHERE m.rowid>? AND json_extract(r.canonical,'$.owner.room_id')=? ORDER BY m.rowid LIMIT 21",
                (after, room_id)).fetchall()
            items = []; size = 0; cursor = after
            for rowid, mid, created, body, canonical in rows[:20]:
                value = request.load_frozen(db, mid)
                replies = []
                for sid in value['owner']['slot_ids']:
                    final = db.execute('SELECT body FROM slot_finals WHERE message_id=? AND slot_id=?', (mid, sid)).fetchone()
                    text = final[0] if final else None
                    replies.append({'slot_id': sid, 'provider': value['slots'][sid]['provider'],
                        'capture_status': 'UNVERIFIED' if self.everyday_mode else 'PENDING',
                        'state': store.state(db, mid, sid), 'text': text[:8000] if text else None,
                        'truncated': bool(text and len(text) > 8000),
                        **({'steps': self.final_steps(db, mid, sid)} if self.everyday_mode else {}),
                        **self.diagnostics(db, mid, sid, value['slots'][sid]['provider'])})
                item = {'id': mid, 'created': created, 'text': body,
                        'attachments': value['owner']['attachments'], 'slots': replies,
                        'context': self.context_details(value)}
                length = len(encode(item))
                if size + length > 1 << 20: break
                items.append(item); size += length; cursor = rowid
            return {'schema': 'ade-slot-history/1', 'room_id': room_id, 'messages': items,
                    'next_cursor': str(cursor) if len(items) < len(rows) else None}

    @operation('save')
    def submit(self, payload):
        uploads = None
        if self.image_store is not None:
            import messaging_extras as extras
            need(type(payload) is dict)
            uploads = extras.validate(payload, strict=True)
            payload = {**payload, 'attachments': [dict(extras.public(item), position=n)
                       for n, item in enumerate(uploads)]}
        owner = request.owner_payload(payload); mid = owner['id']
        self.guard('save')
        if self.binary_policy is not None:
            for provider in {s['provider'] for s in self.roster(owner['room_id'], owner['slot_ids']).values()
                             if s['mode'] == 'new_chat' or s['provider'] == 'codex'}:
                self.binary_policy.refresh(provider)
        with self.lock, self.connection(write=True) as db:
            old = request.load_frozen(db, mid)
            if old is not None:
                need(old['owner'] == owner, 'Message ID belongs to different content.', 'conflict', 409)
                store.verify(db, old, self.render_base, lambda sid, value: self.fits(old['slots'][sid], value), allow_unverified=self.everyday_mode)
                return {'id': mid, 'state': 'SAVED', 'request_sha256': digest(old)}
            need(db.execute('SELECT 1 FROM messages WHERE id=?', (mid,)).fetchone() is None,
                 'Message ID belongs to retained history.', 'conflict', 409)
            room = db.execute('SELECT archived FROM conversations WHERE id=?', (owner['room_id'],)).fetchone()
            need(room is not None and room[0] == 0, 'Restore this room before sending.', 'conflict', 409)
            rows = {sid: self.admit_slot(s) for sid, s in self.roster(owner['room_id'], owner['slot_ids']).items()}
            memory = None
            if owner['memory_preview_id'] is not None:
                need(self.memory is not None, 'Memory preview is unavailable.', 'unavailable', 409)
                memory = self.memory.resolve(owner['memory_preview_id'], owner['room_id'], owner['slot_ids'])
            candidates, previous, frontier = store.select_context(db, owner, allow_unverified=self.everyday_mode)
            # Validate the complete selection and canonical request before any
            # upload is published. Paths are derived only from verified bytes.
            render = self.render_base
            if uploads:
                paths = [str(self.image_store.root / i['filename']) for i in uploads]
                render = lambda value, sid: store.render_base(value, sid, paths)
            frozen, envelopes = request.build(owner, rows, candidates, previous_save_event=previous,
                save_event_frontier=frontier, render_base=render,
                fits=lambda sid, value: self.fits(rows[sid], value), memory=memory)
            if uploads:
                with self.lifecycle.effect_boundary() if self.lifecycle else nullcontext():
                    self.guard('save_commit')
                    self.image_store.publish(uploads)
                self.image_paths(owner['attachments'])
            db.execute('INSERT INTO messages VALUES(?,?,?,?,?,?,?)', (mid, datetime.now(timezone.utc).isoformat(),
                owner['text'], encode(owner['slot_ids']).decode(), digest(frozen), 'local_same_origin_ade', 'Owner'))
            request.save_frozen(db, frozen)
            db.execute('INSERT INTO message_conversations VALUES(?,?)', (mid, owner['room_id']))
            for image in owner['attachments']:
                db.execute('INSERT INTO attachments VALUES(?,?,?,?,?,?,?)',
                    (mid, image['position'], image['name'], image['mime'], image['sha256'], image['size'], image['filename']))
            for sid in owner['slot_ids']:
                db.execute('INSERT INTO slot_deliveries VALUES(?,?,?)', (mid, sid, envelopes[sid]))
                store.transition(db, mid, sid, 'SAVED', {'request_sha256': digest(frozen)})
            self.guard('save_commit')
            return {'id': mid, 'state': 'SAVED', 'request_sha256': digest(frozen)}

    def _identity(self, mid, sid, item, native_id):
        self.guard('dispatch_receipt')
        with self.lock, self.connection(write=True, effect='dispatch_receipt') as db:
            need(store.state(db, mid, sid) == 'DISPATCH_INTENT', 'Native identity arrived outside its dispatch.')
            need(native_id not in self.catalog.protected_ids, 'Native ID is protected.')
            store.bind_session(db, item, native_id)

    @staticmethod
    def context_details(value):
        def scrub(text):
            text = re.sub(r'(?i)\bBearer\s+[^\s"\'<>]+', 'Bearer [redacted]', text)
            text = re.sub(r'\bsk-[A-Za-z0-9_-]{8,}', '[redacted]', text)
            return re.sub(r'''(?ix)(\b(?:api[_-]?key|access[_-]?token|refresh[_-]?token|token|password|secret|authorization)\b["']?\s*[:=]\s*)(?:"[^"]*"|'[^']*'|[^\s,;}]+)''', r'\1[redacted]', text)
        result = {}
        for target, peers in value['context'].items():
            result[target] = {}
            for source, quote in peers.items():
                original = quote.get('text', '')
                safe = scrub(original)
                shown = safe.encode()[:2048].decode('utf-8','ignore')
                fields = {k:quote[k] for k in ('state','reason','message_id','source_slot_id','source_key',
                    'source_sha256','completion_id','text_sha256','original_sha256','original_bytes','truncated') if k in quote}
                result[target][source] = {**fields, 'source_name':scrub(value['slots'][source]['snapshot']['name']),
                    'text':shown, 'redacted':safe != original, 'display_truncated':shown != safe}
        return result

    @operation('save')
    def cancel(self, payload):
        exact(payload, {'message_id','slot_id'})
        mid, sid = identifier(payload['message_id']), identifier(payload['slot_id'])
        # Serialize cancellation with actual launch/publication and Stop, but
        # never wait for a whole model turn while holding the database lock.
        with self.lock, self.native_boundary(), self.connection(write=True) as db:
            value = request.load_frozen(db, mid)
            need(value is not None and sid in value['slots'], 'Message slot is unavailable.', 'not_found',404)
            state = store.state(db, mid, sid)
            if state in store.TERMINAL:
                return {'message_id':mid,'slot_id':sid,'state':state}
            if state == 'SAVED':
                target, evidence = 'NOT_SENT', {'cancelled_by_owner':True}
            elif state == 'DISPATCH_INTENT':
                self.turn_cancels.setdefault((mid,sid), threading.Event()).set()
                target, evidence = 'INTERRUPTED', {'cancelled_by_owner':True}
            else:
                need(state in ('DELIVERY_UNKNOWN','SOURCE_CONFLICT','QUEUED','CONSUMED','TURN_FINISHED'))
                target, evidence = 'INTERRUPTED', {'dismissed_by_owner':True,'automatic_retry':False}
            store.transition(db,mid,sid,target,evidence)
            return {'message_id':mid,'slot_id':sid,'state':target}

    @contextmanager
    def native_boundary(self):
        # The actual launch/publication must serialize with Stop, not merely
        # the earlier dispatch-intent transaction. Never hold through a model
        # turn: the managed adapter exits this boundary immediately after spawn.
        with self.lifecycle.effect_boundary() if self.lifecycle else self.effect_lock:
            self.guard('native_dispatch')
            need(not self.cancelled.is_set(), 'Workspace is stopping.')
            yield

    @contextmanager
    def turn_boundary(self, cancellation):
        with self.native_boundary():
            need(not cancellation.is_set(), 'This turn was cancelled before launch.')
            yield

    def refuse(self, db, mid, sid, provider, exc, default):
        """Nothing was launched: end this delivery and release its slot's queue."""
        code = getattr(exc, 'code', 'unavailable')
        store.transition(db, mid, sid, 'UNAVAILABLE' if code == 'unavailable' else 'NOT_SENT',
            {'reason': 'pre_intent_refused', 'refusal_code': code, 'automatic_retry': False,
             **managed.diagnostic(provider, getattr(exc, 'error_code', None) or default)})

    @operation('native')
    def dispatch_one(self, mid, sid):
        identifier(mid); identifier(sid)
        with self.lock: lock = self.slot_locks.setdefault(sid, threading.Lock())
        if not lock.acquire(blocking=False): return False
        with self.lock:
            turn_cancel = self.turn_cancels.setdefault((mid,sid), threading.Event())
        cancellation = managed.Cancellation(self.cancelled, turn_cancel)
        try:
            if self.cancelled.is_set(): return False
            self.guard('native_dispatch')
            if self.binary_policy is not None:
                with self.connection() as db:
                    frozen = request.load_frozen(db, mid)
                if frozen and (frozen['slots'][sid]['mode'] == 'new_chat' or frozen['slots'][sid]['provider'] == 'codex'):
                    provider = frozen['slots'][sid]['provider']
                    try: self.binary_policy.refresh(provider)
                    except (OSError, ValueError, subprocess.SubprocessError) as exc:
                        with self.lock, self.connection(write=True, effect='dispatch_intent') as db:
                            if (mid, sid) not in store.pending(db): return False
                            self.refuse(db, mid, sid, provider, exc, 'cli_unverified')
                        return True
            with self.lock, self.connection(write=True, effect='dispatch_intent') as db:
                if (mid, sid) not in store.pending(db): return False
                if not self.everyday_mode:
                    if self.collaboration_id is None or self.capture_boot is None: return False
                    from capture_maintenance import dispatch_ready
                    if not dispatch_ready(db, mid, self.collaboration_id, self.capture_boot): return False
                value = request.load_frozen(db, mid)
                store.verify(db, value, self.render_base, lambda key, env: self.fits(value['slots'][key], env), allow_unverified=self.everyday_mode)
                item = value['slots'][sid]
                # Changes to a library profile do not alter this saved snapshot.
                # Native identity/archive/protection is nevertheless rechecked.
                try:
                    current = self.admit_slot(item)
                    need(current['binding'] == item['binding'], 'Linked identity changed since save.', 'conflict', 409)
                    envelope = db.execute('SELECT envelope FROM slot_deliveries WHERE message_id=? AND slot_id=?', (mid, sid)).fetchone()[0]
                    command = None; session = store.session(db, sid)
                    if item['mode'] == 'new_chat':
                        if session:
                            need(session['provider'] == item['provider'] and session['workspace_id'] == item['workspace_id']
                                 and session['native_id'].removeprefix('local_') not in self.catalog.protected_ids,
                                 'Managed session binding changed.', 'conflict', 409)
                        native = session['native_id'] if session else (str(uuid.uuid4()) if item['provider'] == 'claude' else None)
                        command = managed.plan(item['provider'], self.binary(item['provider'],
                            self.catalog.workspace(item['workspace_id'])),
                            self.catalog.workspace(item['workspace_id']), native_id=native, first=session is None,
                            model=item['snapshot']['model'], behavior=item['snapshot'], envelope=envelope,
                            access_level=item.get('access_level', 'read_only'),
                            **({'driver': self.binary_policy.driver(item['provider'])} if self.everyday_mode else {}))
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    if not self.everyday_mode: raise
                    # Nothing was attempted: terminally release this slot's queue
                    # without turning an admission failure into a worker error.
                    self.refuse(db, mid, sid, item['provider'], exc, 'not_ready')
                    return True
                self.guard('dispatch_intent')
                store.transition(db, mid, sid, 'DISPATCH_INTENT', {'native_id': command['native_id'] if command else item['binding']['native_id'],
                    'first': session is None if command else False, 'request_sha256': digest(value)})
            # Durable intent has committed; every failure from here is uncertain.
            try:
                self.guard('native_dispatch')
                if self.cancelled.is_set(): raise Refused('Workspace is stopping.')
                if command:
                    command['on_activity'] = lambda stage: self.activity(mid, sid, stage)
                    if self.everyday_mode:
                        command['on_step'] = lambda value: self.step(mid, sid, value)
                        command['on_context'] = lambda value: self.context(sid, value)
                        command['initial_context'] = self.contexts.get(sid)
                    self.activity(mid, sid, 'thinking')
                    receipt = self.execute(command, lambda native: self._identity(mid, sid, item, native),
                        cancelled=cancellation, effect_boundary=lambda: self.turn_boundary(cancellation))
                    status = receipt['state']
                    need(status in ('TURN_FINISHED', 'DELIVERY_UNKNOWN', 'UNAVAILABLE'))
                    if status == 'UNAVAILABLE':
                        need(receipt.get('error_code') == 'auth_expired' and receipt.get('pre_model_failure') is True)
                else:
                    adapter = self.linked[item['binding']['kind']]
                    status, receipt = adapter.deliver(item['binding'], mid, envelope, effect_boundary=lambda: self.turn_boundary(cancellation))
                    need(status == 'QUEUED' and type(receipt) is dict)
            except Exception as exc:
                # A managed launch that provably never happened is not uncertain.
                unsent = self.everyday_mode and getattr(exc, 'launched', True) is False
                code = (('not_started' if unsent else 'turn_stopped') if self.cancelled.is_set() else
                        getattr(exc, 'error_code', None) or ('cli_unverified' if unsent else 'cli_error'))
                status, receipt = 'UNAVAILABLE' if unsent else 'DELIVERY_UNKNOWN', {
                    'reason': type(exc).__name__, 'automatic_retry': False, **managed.diagnostic(item['provider'], code)}
            with self.lock, self.connection(write=True, effect='dispatch_receipt') as db:
                # The owner may have cancelled while the subprocess exited or
                # a late result arrived. A terminal cancellation always wins.
                if store.state(db,mid,sid) in store.TERMINAL: return True
                reply = receipt.pop('reply', '')
                empty = receipt.pop('empty_reason', None) or 'no_reply'
                store.transition(db, mid, sid, status, receipt)
                if self.everyday_mode and status == 'TURN_FINISHED' and not (type(reply) is str and reply.strip()):
                    # Finished, but there is no final to publish. End it visibly;
                    # never invent text or leave an invisible hold on the slot.
                    store.transition(db, mid, sid, 'INTERRUPTED', {'no_final': True, 'automatic_retry': False,
                        **managed.diagnostic(item['provider'], empty)})
                if self.everyday_mode and status == 'TURN_FINISHED' and type(reply) is str and reply.strip():
                    need(len(reply.encode()) <= 1048576)
                    # Local transport output is useful without inventing native
                    # transcript or vault-capture proof. Sealed reconciliation
                    # retains its original source/capture requirements.
                    pin = hashlib.sha256(reply.encode()).hexdigest()
                    db.execute('INSERT INTO slot_finals VALUES(?,?,?,?,?,?)',
                        (mid, sid, 'cli-output:' + mid, pin, reply,
                         encode({'state': 'UNVERIFIED', 'source': 'cli_stdout', 'capture_verified': False,
                                 'steps': list(self.tool_steps.get((mid, sid), []))}).decode()))
                    store.transition(db, mid, sid, 'COMPLETED_UNVERIFIED', {'capture_verified': False})
            return True
        finally:
            self.activity(mid, sid, None)
            with self.lock: self.turn_cancels.pop((mid,sid),None)
            lock.release()

    def dispatch_pending(self):
        with self.connection() as db: pending = store.pending(db)
        if not pending: return []
        # Bounded concurrent native turns: a slow provider does not prevent
        # another slot from dispatching. The explicit caller owns this batch.
        with ThreadPoolExecutor(max_workers=min(16, len(pending))) as workers:
            futures = [workers.submit(self.dispatch_one, mid, sid) for mid, sid in pending]
            return [future.result() for future in futures]

    @operation('capture')
    def reconcile(self, mid, sid):
        self.guard('native_capture_audit')
        with self.connection() as db:
            value = request.load_frozen(db, mid); need(value is not None and sid in value['slots'])
            status = store.state(db, mid, sid)
            if status in store.TERMINAL or status in ('SAVED', 'DISPATCH_INTENT', 'SOURCE_CONFLICT'): return status
            item = value['slots'][sid]; session = store.session(db, sid)
            envelope = db.execute('SELECT envelope FROM slot_deliveries WHERE message_id=? AND slot_id=?', (mid, sid)).fetchone()[0]
        # Reader must prove exact native frame, final association and vault
        # representation. CLI stdout and a queue receipt alone are insufficient.
        proof = self.captures[item['provider']](item, session, mid, envelope)
        need(type(proof) is dict)
        local = self.everyday_mode and item['mode'] == 'link_existing' and proof.get('state') == 'LOCAL_VERIFIED'
        if proof.get('state') != 'VERIFIED' and not local: return status
        need(proof.get('message_id') == mid and proof.get('slot_id') == sid
             and proof.get('envelope_sha256') == hashlib.sha256(envelope.encode()).hexdigest()
             and proof.get('native_id') == (session['native_id'] if session else item['binding']['native_id'])
             and proof.get('consumed') is True and proof.get('final') is True
             and type(proof.get('text')) is str and 0 < len(proof['text'].encode()) <= 1048576
             and type(proof.get('source_key')) is str and 0 < len(proof['source_key']) <= 256
             and type(proof.get('capture_receipt')) is dict
             and proof['capture_receipt'].get('state') == ('UNVERIFIED' if local else 'VERIFIED'),
             'Native source or capture proof differs.')
        pin = proof.get('source_sha256')
        need(type(pin) is str and len(pin) == 64 and all(c in '0123456789abcdef' for c in pin))
        with self.lock, self.connection(write=True, effect='capture_receipt') as db:
            if store.state(db, mid, sid) != status: return store.state(db, mid, sid)
            self.guard('capture_receipt')
            if status != 'CONSUMED': store.transition(db, mid, sid, 'CONSUMED', {'source_key': proof['source_key']})
            db.execute('INSERT INTO slot_finals VALUES(?,?,?,?,?,?)', (mid, sid, proof['source_key'], pin,
                proof['text'], encode({**proof['capture_receipt'],
                    **({'steps': __import__('m2d_continuity').finished_steps(proof.get('steps', []))}
                       if local else {})}).decode()))
            completed = 'COMPLETED_UNVERIFIED' if local else 'REPLIED'
            store.transition(db, mid, sid, completed, {'source_key': proof['source_key'], 'source_sha256': pin})
            return completed

    def stop(self):
        with self.effect_lock:
            self.cancelled.set()

    def recover_intents(self):
        """Explicit startup uncertainty recording; never queues native work."""
        self.guard('recover_intents')
        with self.lock, self.connection(write=True, effect='recover_intents') as db:
            rows = db.execute("SELECT e.message_id,e.slot_id FROM slot_events e WHERE e.state='DISPATCH_INTENT' "
                'AND e.id=(SELECT max(id) FROM slot_events WHERE message_id=e.message_id AND slot_id=e.slot_id)').fetchall()
            for mid, sid in rows:
                store.transition(db, mid, sid, 'DELIVERY_UNKNOWN', {'reason': 'startup_uncertainty', 'automatic_retry': False})
            return len(rows)

    def schedule(self):
        """One bounded pool owned by the Everyday worker, no blocking model turn."""
        self.guard('schedule')
        with self.lock:
            if self.cancelled.is_set(): return 0
            completed = [key for key, future in self.futures.items() if future.done()]
            errors = []
            for key in completed:
                future = self.futures.pop(key)
                try: future.result()
                except Exception as exc: errors.append(exc)
            if errors: raise errors[0]
            with self.connection() as db: pending = store.pending(db)
            if self.executor is None and pending:
                self.executor = ThreadPoolExecutor(max_workers=16, thread_name_prefix='ADE-slot')
            for mid, sid in pending:
                if len(self.futures) >= 16: break
                if sid not in self.futures:
                    self.futures[sid] = self.executor.submit(self.dispatch_one, mid, sid)
            return len(self.futures)

    def reconcile_pending(self):
        with self.connection() as db:
            pending = db.execute("SELECT e.message_id,e.slot_id FROM slot_events e WHERE e.state IN "
                "('QUEUED','TURN_FINISHED','DELIVERY_UNKNOWN','CONSUMED') AND e.id=(SELECT max(id) "
                'FROM slot_events WHERE message_id=e.message_id AND slot_id=e.slot_id) ORDER BY e.id LIMIT 16').fetchall()
        return [self.reconcile(mid, sid) for mid, sid in pending]

    def drain(self, deadline):
        self.stop()
        with self.lock:
            executor, futures = self.executor, list(self.futures.values())
        if executor is not None: executor.shutdown(wait=False, cancel_futures=True)
        _, pending = wait(futures, timeout=max(0, deadline - time.monotonic())) if futures else (set(), set())
        need(not pending, 'Native slots did not drain before the shared deadline.')
        for future in futures:
            if not future.cancelled(): future.result()
