"""Everyday local bootstrap, independent of sealed installation enrollment.

Run ``python garden_control.py`` for the local dashboard. Start creates only
the dedicated Everyday store; native work starts only after an owner Send.
Windows supervises the child with a Job Object; POSIX uses a process group and
lifetime pipe. A POSIX descendant creating a new session can escape that group.
"""
from contextlib import contextmanager, nullcontext, closing
from datetime import datetime, timezone
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys
import threading
import time
import urllib.request
from urllib.parse import urlsplit, parse_qs
import uuid


ROOT = Path(__file__).resolve().parents[1]


def bootstrap():
    """Source-local closure, not an assertion of a sealed installation."""
    sys.path[:0] = [str(ROOT / 'preview'), str(ROOT)]
    import platform_api as loader
    if hasattr(loader, 'pins'): return loader
    sources = {name: (ROOT / name).read_bytes() for name in loader.CLOSURE}
    descriptors = {name: {'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()}
                   for name, raw in sources.items()}
    host = loader.load_verified(ROOT, sources, descriptors)
    sys.modules['platform_api'] = host
    host.bind_assembly(importlib.import_module)
    return host


def record(path, value):
    path = Path(path)
    raw = json.dumps(value, sort_keys=True, separators=(',', ':')).encode()
    stage = path.with_name('.' + path.name + '-' + uuid.uuid4().hex)
    with stage.open('xb') as stream:
        stream.write(raw); stream.flush(); os.fsync(stream.fileno())
    if path.exists(): raise ValueError('Record already exists.')
    os.rename(stage, path)
    return hashlib.sha256(raw).hexdigest()


class Backend:
    def __init__(self, directory, origin, *, workspace_port=56306, discover=None):
        import platform_api as host
        from m2d_setup import Setup
        from m2d_engines import discover as inventory
        self.root = Path(directory)
        if not self.root.is_absolute() or '..' in self.root.parts: raise ValueError('Absolute data root required.')
        self.origin, self.port = origin, workspace_port
        self.everyday_setup = Setup(self.root, discover=discover or inventory)
        self.lease = None
        self.child = None
        self.boot = None
        self.phase = 'STOPPED'
        self.token = None
        self._state_lock = threading.RLock()
        self._stopping = False

    def owner(self): return nullcontext()

    def guard(self):
        import platform_api as host
        host.plain(self.root if self.root.exists() else self.root.parent)

    def preview(self, generation):
        from m2c_admission import digest, need
        saved = self.everyday_setup.read()
        need(saved is not None, 'Choose a project folder and accept Everyday consent before Start.')
        value = {'mode': 'everyday', 'state': 'INSPECTED', 'dashboard_generation': generation,
                 'setup_sha256': digest(saved), 'capture_status': 'UNVERIFIED',
                 'queue_count': 0, 'capture_backlog': None, 'actions': [],
                 'everyday_ready': self.child is None, 'workspaces': saved['workspaces']}
        value['revision'] = digest(value)
        return value

    def start(self, preview):
        import platform_api as host
        from m2c_admission import need, digest
        need(self.child is None and digest(self.everyday_setup.read()) == preview['setup_sha256'])
        if self.lease is None:
            try: self.lease = host.ParentOwner(host.plain(self.root))
            except host.OwnerLeaseRefused as exc:
                from garden_control import PrelaunchOwnerRefused
                self.phase = 'STOPPED'
                raise PrelaunchOwnerRefused('Another workspace dashboard already owns this setup. '
                    'Exit the other Garden dashboard before starting here; closing a browser tab is not enough.') from exc
        self.boot, self.token = uuid.uuid4().hex, secrets.token_urlsafe(32)
        self.run = self.root / ('run-' + self.boot)
        self.run.mkdir()
        record(self.run / 'request.json', {'boot': self.boot, 'token': self.token,
            'root': str(self.root), 'origin': self.origin, 'port': self.port,
            'setup_sha256': preview['setup_sha256']})
        self.phase = 'STARTING'
        try:
            self.child = host.ContainedProcess([str(Path(sys.executable).resolve()), '-I', '-B',
                str(ROOT / 'preview/m2d_entry.py'), '--child', str(self.run)], ROOT)
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                if self.child.wait(0) is not None: raise ValueError('Everyday child exited during startup.')
                ready = self.run / 'ready.json'
                if ready.exists():
                    value = json.loads(host.read(ready, 4096))
                    need(value.get('boot') == self.boot and value.get('state') == 'RUNNING')
                    need(type(value.get('port')) is int and 1 <= value['port'] <= 65535
                         and value.get('garden_origin') == self.origin, 'Child origin differs.')
                    self.port = value['port']; self.phase = 'RUNNING'
                    return self.boot
                time.sleep(.025)
            raise ValueError('Everyday startup did not finish within 15 seconds.')
        except BaseException:
            if self.child is not None: self.child.close(); self.child = None
            self.phase = 'UNCLEAN'
            raise

    def recover(self, preview):
        raise ValueError('Everyday SQLite recovery occurs only during explicit Start.')

    def status(self):
        from release_root import Release
        with self._state_lock:
            # Stop owns child exit/reaping until its durable receipt is complete.
            # Polling must not turn that intentional exit into a crash.
            if not self._stopping and self.child is not None and self.child.wait(0) is not None:
                self.phase = 'UNCLEAN'
                self.child.close(); self.child = None
            return {'state': self.phase, 'boot': self.boot, 'mode': 'everyday', 'release': Release((ROOT/'release.json').read_bytes()).version,
                    'capture_status': 'UNVERIFIED', 'workspace_url': 'http://127.0.0.1:' + str(self.port),
                    'health': {'state': self.phase, 'detail': 'Local history is durable. Vault capture is unverified.'},
                    'supervision': 'Windows Job Objects; POSIX process groups and lifetime pipe (new sessions can escape).'}

    def stop(self, deadline):
        with self._state_lock:
            if self.child is None or self._stopping:
                return {'state': 'UNCLEAN', 'boot': self.boot}
            child = self.child
            self._stopping = True
        try:
            return self._stop_child(child, deadline)
        except BaseException:
            with self._state_lock:
                self.phase = 'UNCLEAN'
            raise
        finally:
            with self._state_lock:
                self.child = None
                self._stopping = False

    def _stop_child(self, child, deadline):
        from m2c_admission import digest
        try:
            req = urllib.request.Request('http://127.0.0.1:' + str(self.port) + '/internal/stop',
                data=b'{}', headers={'Content-Type': 'application/json', 'X-ADE-CSRF': self.token,
                'Origin': 'http://127.0.0.1:' + str(self.port)})
            with urllib.request.urlopen(req, timeout=max(.1, min(3, deadline-time.monotonic()))) as response:
                response.read(4096)
            code = child.wait(max(0, min(35, deadline-time.monotonic())))
            result = json.loads((self.run / 'stop.json').read_bytes()) if code == 0 else {}
            clean = result.get('boot') == self.boot and result.get('state') == 'CLEAN'
        except (OSError, ValueError): clean = False
        finally:
            child.close(deadline=deadline)
        result = {'state': 'CLEAN' if clean else 'UNCLEAN', 'boot': self.boot,
                  'child_exited': True, 'listener_closed': clean, 'workers_closed': clean,
                  'commit_sha256': digest({'boot': self.boot, 'clean': clean})}
        result['receipt_sha256'] = record(self.run / 'parent-stop.json', result)
        result['receipt_durable'] = True
        with self._state_lock:
            self.phase = 'STOPPED' if clean else 'UNCLEAN'
        return result

    def close(self):
        try:
            if self.child is not None: self.stop(time.monotonic() + 40)
        finally:
            if self.lease is not None: self.lease.close(); self.lease = None

    close_owner = close


def initialize_store(root):
    """Create a new dedicated store atomically; never adopt a sealed outbox."""
    import platform_api as host
    import messaging_extras
    import message_request_v2
    import message_store_v3
    target = root / 'everyday.sqlite3'
    if not target.exists():
        stage = root / ('.store-' + uuid.uuid4().hex)
        with closing(sqlite3.connect(stage)) as db:
            db.execute('PRAGMA synchronous=FULL')
            db.execute('CREATE TABLE messages(id TEXT PRIMARY KEY,created TEXT NOT NULL,body TEXT NOT NULL,recipients TEXT NOT NULL,request_sha TEXT NOT NULL,origin TEXT NOT NULL,author TEXT NOT NULL)')
            db.execute('CREATE TABLE metadata(key TEXT PRIMARY KEY,value TEXT NOT NULL)')
            db.executescript(messaging_extras.SCHEMA)
            db.execute('BEGIN IMMEDIATE')
            message_request_v2.add_schema(db); message_store_v3.add_schema(db)
            room = str(uuid.uuid4())
            db.execute('INSERT INTO conversations VALUES(?,?,?,0)', (room, 'Everyday', datetime.now(timezone.utc).isoformat()))
            db.execute("INSERT INTO metadata VALUES('collaboration_id',?)", (room,))
            db.execute('PRAGMA application_id=1128351045')
            db.commit()
        os.link(stage, target); stage.unlink()
    host.plain(target)
    if target.stat().st_nlink != 1: raise ValueError('Linked store refused.')
    # SQLite owns hot-journal recovery under the unique parent lifetime lock.
    # Recovery never resends: unresolved intents become DELIVERY_UNKNOWN.
    with closing(sqlite3.connect(target)) as db:
        if db.execute('PRAGMA application_id').fetchone()[0] != 1128351045:
            raise ValueError('This is not an Everyday store.')
        if db.execute('PRAGMA quick_check').fetchone()[0] != 'ok': raise ValueError('Store requires repair.')
        message_store_v3.check_schema(db)
        room = db.execute("SELECT value FROM metadata WHERE key='collaboration_id'").fetchone()[0]
    return target, room


def seed_everyday_slots(config, saved, room_id, discover):
    """One atomic local bootstrap; never replace edited configuration or send."""
    from m2c_admission import builtin_profiles, digest, encode, slot, snapshot
    state = config.read()
    if state['revision'] or state['slots'] or state['teammates'] or not saved['workspaces'] or not saved['engines']:
        return
    available = {e['id'] for e in discover() if e.get('available') is True and e['id'] in saved['engines']}
    profiles = [p for p in builtin_profiles() if p['default_provider'] in available]
    if not profiles: return
    workspace_id = saved['workspaces'][0]['id']
    try: config.catalog.workspace(workspace_id)
    except (OSError, ValueError): return  # Never seed a different folder implicitly.
    operation = str(uuid.uuid5(uuid.UUID(room_id), 'cairn:everyday-initial-slots:1'))
    values = []
    for profile in profiles:
        provider = profile['default_provider']
        value = slot({'slot_id': str(uuid.uuid5(uuid.UUID(operation), provider)),
            'room_id': room_id, 'teammate_id': profile['id'], 'provider': provider,
            'model': '', 'mode': 'new_chat', 'binding_id': None, 'workspace_id': workspace_id,
            'access_level': 'read_only', 'overrides': {}})
        values.append({'slot': value, 'snapshot': snapshot(profile, value)})
    # Use the store's writer lock, validation, event format and receipt chain.
    # Discovery is deliberately outside this lock and the SQLite transaction.
    with config.writer():
        if not config.path.exists(): config._initialize()
        with config.connection(write=True) as conn:
            state = config._state(conn)
            if state['revision'] or conn.execute('SELECT 1 FROM m2c_events LIMIT 1').fetchone():
                return
            config.catalog.workspace(workspace_id)
            events = [config._append(conn, 'slot', value['slot']['slot_id'], 0, operation, value) for value in values]
            result = {'operation_id': operation, 'store_id': state['store_id'],
                'generation': state['generation'], 'revision': 1, 'saved': True, 'events': events}
            conn.execute('INSERT INTO m2c_operations VALUES(?,?,?,?)',
                (1, operation, digest({'operation_id': operation, 'slots': values}), encode(result).decode()))
            config._state(conn)


class Workspace:
    def __init__(self, root, request, *, execute=None):
        import platform_api as host
        from m2d_setup import Setup
        from m2d_engines import Binaries, discover
        from m2c_admission import Catalog, digest, need
        from m2c_config_store import HybridTeamSetupStore
        from m2c_runtime import Runtime
        from image_storage import Store as ImageStore
        self.root, self.request, self.token = root, request, request['token']
        self.setup = Setup(root, discover=discover)
        saved = self.setup.read()
        need(saved is not None and digest(saved) == request['setup_sha256'], 'Saved setup changed before startup.')
        self.db, self.collaboration_id = initialize_store(root)
        from m2d_linked import LocalCatalog, Helpers, DynamicCodex, Reader
        catalog = LocalCatalog(saved, root)
        config = HybridTeamSetupStore(root, catalog=catalog)
        seed_everyday_slots(config, saved, self.collaboration_id, discover)
        self.stopped = threading.Event(); self.wake = threading.Event(); self.error = None
        def guard(effect):
            need(not self.stopped.is_set() or effect in ('dispatch_receipt', 'capture_receipt'), 'Workspace is stopping.')
            need(digest(self.setup.read()) == request['setup_sha256'], 'Saved setup changed; stop and restart.')
        binaries = Binaries(self.setup)
        self.helpers = Helpers(root, request, catalog, config, guard)
        reader = Reader(catalog, self.helpers)
        from m2d_memory import previews
        self.memory = previews(root, config, guard, host.home())
        self.hybrid = Runtime(self.db, config, guard=guard, binaries={},
            linked={'codex_queue': DynamicCodex(catalog,binaries), 'claude_file_inbox':self.helpers,
                    'gemini_file_inbox': self.helpers},
            captures={p:reader for p in ('claude','codex','gemini')},
            binary_policy=binaries, image_store=ImageStore(root / 'attachments'), memory=self.memory,
            **({'execute': execute} if execute else {}))
        self.everyday_runtime = self.hybrid
        self.hybrid.recover_intents()
        self.helpers.sync()
        self.maintenance_worker = self
        from m2d_relay import Relay
        self.relay = Relay(self)
        from m2d_continuity import Continuity
        self.continuity = Continuity(self)
        from m2d_trust import Trust
        self.trust = Trust(self)
        self.wake_futures = set()
        self.worker = threading.Thread(target=self.work, name='Everyday sends', daemon=True)
        self.worker.start()

    def notify_saved(self): self.wake.set()

    def schedule(self):
        active = self.hybrid.schedule()
        with self.hybrid.lock:
            futures = set(self.hybrid.futures.values())
        for future in futures - self.wake_futures:
            future.add_done_callback(lambda _: self.notify_saved())
        self.wake_futures = futures
        return active

    def waiting_links(self):
        import message_request_v3
        with self.hybrid.connection() as db:
            rows = db.execute("SELECT e.message_id,e.slot_id FROM slot_events e WHERE e.state IN ('QUEUED','CONSUMED') "
                'AND e.id=(SELECT max(id) FROM slot_events WHERE message_id=e.message_id AND slot_id=e.slot_id) LIMIT 16').fetchall()
            return [(mid,sid) for mid,sid in rows if message_request_v3.load_frozen(db,mid)['slots'][sid]['mode']=='link_existing']

    def slot_status(self, item):
        import platform_api as host
        import message_store_v3 as store
        native = None; title = None; state = 'UNAVAILABLE'; binding = None; unavailable_reason = None
        try: label = self.hybrid.catalog.workspace(item['workspace_id']).name
        except (OSError, ValueError):
            label = self.hybrid.catalog.workspaces.get(item['workspace_id'], Path('Saved project folder')).name
            unavailable_reason = 'workspace_unavailable'
        with self.hybrid.connection() as db:
            session = store.session(db,item['slot_id'])
            active = db.execute("SELECT 1 FROM slot_events e WHERE slot_id=? AND state IN ('DISPATCH_INTENT','QUEUED','CONSUMED') "
                'AND id=(SELECT max(id) FROM slot_events WHERE message_id=e.message_id AND slot_id=e.slot_id) LIMIT 1', (item['slot_id'],)).fetchone()
            paused = db.execute("SELECT 1 FROM slot_events e WHERE slot_id=? AND state IN ('DELIVERY_UNKNOWN','SOURCE_CONFLICT','TURN_FINISHED') "
                'AND id=(SELECT max(id) FROM slot_events WHERE message_id=e.message_id AND slot_id=e.slot_id) LIMIT 1', (item['slot_id'],)).fetchone()
        try:
            if unavailable_reason == 'workspace_unavailable':
                raise ValueError('The saved project folder is unavailable.')
            if item['mode'] == 'new_chat':
                native = session['native_id'] if session else None
                found = host.find_cli(item['provider'])
                agy = not found and item['provider'] == 'gemini'
                if agy: found = host.find_cli('agy')
                if found and host.cli_argv(found):
                    if agy and item.get('access_level', 'read_only') != 'workspace_edit':
                        unavailable_reason = 'agy_edit_required'
                    else: state = 'READY'
            else:
                binding = self.hybrid.catalog.binding(item['binding_id'],item['provider'])
                native = binding.get('transcript_session',binding['native_id']); title = binding['title']
                if item['provider'] == 'codex': state = 'READY'
                elif item['provider'] in ('claude', 'gemini'):
                    key = item['provider'] + '_watch'
                    status = item.get(key) or self.helpers.status(item)
                    item = {**item, key:status}
                    state = 'LISTENING' if status and status['ready'] else 'NOT_LISTENING'
        except (OSError,ValueError,sqlite3.Error): pass
        if active: state = 'WORKING'
        if paused: state = 'PAUSED'
        command = None
        if native:
            from m2c_admission import identifier
            identifier(native)
            if item['provider'] in ('codex','claude'):
                command = item['provider'] + (' --resume ' if item['provider']=='claude' else ' resume ') + native
            elif item['provider'] == 'gemini' and item['mode'] == 'new_chat':
                driver = self.hybrid.binary_policy.driver('gemini')
                if driver == 'agy': command = 'agy --conversation ' + native
                elif host.find_cli('gemini'): command = 'gemini --resume ' + native
                elif host.find_cli('agy'): command = 'agy --conversation ' + native
        continuity = self.continuity.view(item, native, binding)
        trust = self.trust.view(item, (continuity['context'] or {}).get('serving_model'))
        return {**item,'status':state,'workspace_label':label,'native_session_id':native,
                'resume_command':command,'linked_title':title,
                **({'unavailable_reason':unavailable_reason} if state == 'UNAVAILABLE' and unavailable_reason else {}),
                **continuity, 'trust': trust}

    def work(self):
        waiting = self.waiting_links()
        active = 0
        while not self.stopped.is_set():
            self.wake.wait(1.5 if waiting or active or self.relay.running() else None); self.wake.clear()
            if self.stopped.is_set(): break
            try:
                # Sends are explicit or part of an owner-authorized bounded relay.
                active = self.schedule()
                waiting = self.waiting_links()
                for mid,sid in waiting:
                    if self.stopped.is_set(): break
                    try: self.hybrid.reconcile(mid,sid)
                    except (OSError,ValueError,sqlite3.Error): pass
                waiting = self.waiting_links()
                if self.relay.advance(): active = self.schedule()
            except Exception as exc:
                self.error = type(exc).__name__
                self.relay.fail()

    def health(self):
        return {'state': 'STOPPED' if self.stopped.is_set() else 'UNCLEAN' if self.error else 'RUNNING',
                'capture_status': 'UNVERIFIED', 'detail': 'Local SQLite history; vault capture unverified.'}

    def stop(self):
        with self.relay.lock:
            self.relay.shutdown()
            self.hybrid.stop(); self.stopped.set(); self.wake.set()
        self.helpers.close()
        self.hybrid.drain(time.monotonic()+25)

    def snapshot(self):
        from workspace_policy import HYBRID_POLICY
        try:
            from cairn import __version__ as cairn_version
        except ImportError:  # Portable standalone bundle outside a Cairn install.
            cairn_version = None
        return {'schema': 'ade-messages/1', 'csrf': self.token, 'members': [], 'messages': [],
            'attachment_usage': self.hybrid.image_store.usage(),
            'capture': {'state': 'UNVERIFIED', 'detail': 'Vault capture is not verified.'},
            'maintenance_worker': self.health(), 'dispatch_by_recipient': {},
            'window': {'has_older': False}, 'everyday': {'schema': 'ade-everyday-ui/3',
            'setup_sha256': self.request['setup_sha256'], 'phase': self.health()['state'], 'text_only': False,
            'request_schema': 'ade-message-request/3', 'draft_scope': self.request['setup_sha256'] + ':' + self.collaboration_id,
            'default_room': self.collaboration_id, 'garden_origin': self.request['origin'],
            'cairn_version': cairn_version,
            'features': {'hybrid': True}, 'policy': HYBRID_POLICY}}


class Handler(BaseHTTPRequestHandler):
    def respond(self, payload, mime='application/json; charset=utf-8', *, status=200):
        self.send_response(status)
        self.send_header('Content-Type', mime); self.send_header('Content-Length', str(len(payload)))
        self.send_header('Cache-Control', 'no-store'); self.send_header('X-Content-Type-Options', 'nosniff')
        frame = "http://127.0.0.1:*" if hasattr(self.server, 'controller') else "'none'"
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self' data:; img-src 'self' data:; frame-src " + frame + "; frame-ancestors " + self.server.garden_origin)
        self.end_headers(); self.wfile.write(payload)

    def dispatch(self):
        from m2c_admission import encode, need
        from m2c_http import strict_body
        parsed = urlsplit(self.path)
        try:
            if hasattr(self.server, 'controller'):
                result = self.server.controller.handle(self)
                if result is not None:
                    self.respond(result[1], status=result[0]); return
            else:
                import m2c_http, m2c_message_http
                if m2c_http.request(self) is not None: return
                if m2c_message_http.request(self) is not None: return
            write = self.command == 'POST'
            self.server.everyday_boundary.check(self, write=write,
                frame_document=parsed.path in ('/', '/index.html'))
            if write:
                need(not parsed.query)
                body = self.server.everyday_boundary.body(self)
                if self.path == '/internal/stop':
                    self.server.messaging.stop()
                    self.respond(b'{}')
                    threading.Thread(target=self.server.shutdown, daemon=True).start(); return
                if self.path == '/api/messages/conversation':
                    from m2c_admission import exact, identifier, text
                    exact(body, {'id', 'title', 'archived'}); identifier(body['id']); text(body['title'], 80, blank=False)
                    need(type(body['archived']) is bool)
                    app = self.server.messaging
                    need(not (body['id'] == app.collaboration_id and body['archived']))
                    with app.hybrid.connection(write=True) as db:
                        db.execute('INSERT INTO conversations VALUES(?,?,?,?) ON CONFLICT(id) DO UPDATE SET title=excluded.title,archived=excluded.archived',
                            (body['id'], body['title'], datetime.now(timezone.utc).isoformat(), int(body['archived'])))
                    self.respond(encode({'id': body['id']})); return
                raise ValueError('Unsupported write route.')
            need(self.command == 'GET')
            app = getattr(self.server, 'messaging', None)
            if parsed.path == '/api/messages':
                need(not parsed.query); self.respond(encode(app.snapshot())); return
            if parsed.path == '/api/messages/image':
                import re
                from m2c_admission import identifier
                need(len(parsed.query) <= 128, 'Invalid picture selection.')
                q = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True, max_num_fields=2)
                need(set(q) == {'id', 'position'} and all(len(v) == 1 for v in q.values()),
                     'Invalid picture selection.')
                mid = identifier(q['id'][0])
                need(re.fullmatch('[0-3]', q['position'][0]) is not None, 'Invalid picture position.')
                with app.hybrid.connection() as db:
                    row = db.execute('SELECT filename,mime,sha256,size FROM attachments WHERE message_id=? AND position=?',
                                     (mid, int(q['position'][0]))).fetchone()
                need(row is not None, 'Picture not found.', 'not_found', 404)
                item = dict(zip(('filename', 'mime', 'sha256', 'size'), row))
                self.respond(app.hybrid.image_store.image(item), item['mime']); return
            if parsed.path == '/api/messages/conversation':
                q = parse_qs(parsed.query, strict_parsing=True)
                need(set(q) <= {'before'} and all(len(v) == 1 for v in q.values()))
                before = int(q['before'][0]) if q else 9223372036854775807
                with app.hybrid.connection() as db:
                    rows = db.execute('SELECT rowid,id,title,created,archived FROM conversations WHERE rowid<? ORDER BY rowid DESC LIMIT 65', (before,)).fetchall()
                rooms = [dict(zip(('rowid','id','title','created','archived'), row), recipients=[]) for row in rows[:64]]
                self.respond(encode({'schema': 'ade-rooms/1', 'scope': app.snapshot()['everyday']['draft_scope'], 'rooms': rooms,
                    'before': rows[63][0] if len(rows) > 64 else None})); return
            if parsed.path == '/api/messages/outbox':
                q = parse_qs(parsed.query, strict_parsing=True)
                need(set(q) == {'room'} and len(q['room']) == 1)
                self.respond(encode({'schema': 'ade-outbox-history/2', 'kind': 'messages', 'conversation_id': q['room'][0],
                    'scope': app.snapshot()['everyday']['draft_scope'], 'messages': [], 'older': None, 'newer': None})); return
            need(not parsed.query)
            payload, mime = asset(parsed.path, dashboard=hasattr(self.server, 'controller'))
            self.respond(payload, mime)
        except Exception as exc:
            self.close_connection = True
            self.respond(encode({'error': str(exc) if isinstance(exc, ValueError) else 'Local request unavailable.'}),
                         status=getattr(exc, 'status', 400))

    do_GET = dispatch
    do_POST = dispatch
    do_DELETE = dispatch
    do_PUT = dispatch
    do_OPTIONS = dispatch
    do_HEAD = dispatch
    def log_message(self, *args): pass


def asset(route, *, dashboard=False):
    """Serve only source-owned exact assets. No arbitrary filesystem routes."""
    from m2c_admission import need
    if dashboard and route == '/':
        import re
        font = re.search(rb"@font-face\{font-family:CairnAnton;[^}]+\}", (ROOT/'preview/index.html').read_bytes())
        need(font is not None, 'Embedded Anton font is missing.')
        fonts = font[0] + font[0].replace(b'font-family:CairnAnton;', b'font-family:Anton;')
        return (b'<!doctype html><meta charset="utf-8"><title>Cairn Everyday</title><style>' + fonts + b'</style>'
                b'<style>html,body{margin:0;min-height:100%;background:#16140e;color:#e8e2d2;font:14px/1.5 "Segoe UI",system-ui,sans-serif}</style>'
                b'<main id="ade-controls"></main>'
                b'<script type="module" src="/everyday-dashboard.mjs"></script>', 'text/html; charset=utf-8')
    if dashboard and route == '/everyday-dashboard.mjs':
        return (b"import {mountADEControls} from '/garden-control.mjs';let generation=0;"
            b"mountADEControls(document.getElementById('ade-controls'),{onStateChange:async s=>{const g=++generation;"
            b"if(s!=='RUNNING'){document.getElementById('workspace-frame')?.remove();return;}"
            b"try{const v=await(await fetch('/api/ade/status',{cache:'no-store'})).json();"
            b"if(g!==generation||v.state!=='RUNNING'||!v.child?.workspace_url)return;"
            b"v.child.workspace_url=new URL(v.child.workspace_url).href;"
            b"let f=document.getElementById('workspace-frame');if(!f){f=document.createElement('iframe');"
            b"f.id='workspace-frame';f.title='Cairn workspace';f.src=v.child.workspace_url;document.body.append(f);}"
            b"else if(new URL(f.src).href!==new URL(v.child.workspace_url).href)f.src=v.child.workspace_url;"
            b"}catch{if(g===generation)document.getElementById('workspace-frame')?.remove();}}});", 'text/javascript')
    if dashboard and route == '/garden-control.mjs': return (ROOT / 'garden-control.mjs').read_bytes(), 'text/javascript'
    name = 'index.html' if route == '/' else route.removeprefix('/')
    need('/' not in name and '\\' not in name and Path(name).suffix in ('.mjs', '.css', '.html', '.svg'))
    path = ROOT / 'preview' / name
    need(path.is_file() and not path.is_symlink())
    raw = path.read_bytes()
    if name == 'index.html': raw = raw.replace(b'src="workspace.mjs"', b'src="everyday.mjs"')
    mime = {'.mjs': 'text/javascript', '.css': 'text/css', '.html': 'text/html', '.svg': 'image/svg+xml'}[path.suffix]
    return raw, mime


def child(run):
    host = bootstrap(); host.child_is_contained()
    from garden_control import RequestBoundary
    from m2c_http import Service
    run = host.plain(run)
    request = json.loads(host.read(run / 'request.json', 8192))
    root = host.plain(request['root'])
    if run.parent != root or run.name != 'run-' + request['boot']: raise ValueError('Child binding differs.')
    app = Workspace(root, request)
    server = ThreadingHTTPServer(('127.0.0.1', request['port']), Handler)
    server.daemon_threads = True
    server.garden_origin = request['origin']; server.messaging = app
    server.everyday_boundary = RequestBoundary('http://127.0.0.1:' + str(server.server_port), app.token, max_bytes=65536)
    server.everyday_health = app.health
    server.m2c_config = Service(app.hybrid.config, boundary=server.everyday_boundary,
        context_preview=app.memory.create,
        seat_identity={'provider': 'owner', 'collaboration_id': app.collaboration_id})
    server.m2c_config.helpers = app.helpers
    server.m2c_config.slot_status = app.slot_status
    record(run / 'ready.json', {'state': 'RUNNING', 'boot': request['boot'], 'port': server.server_port,
                              'garden_origin': server.garden_origin})
    try: server.serve_forever(poll_interval=.1)
    finally:
        app.stop(); server.server_close(); app.worker.join(30)
        clean = not app.worker.is_alive() and not app.error
        record(run / 'stop.json', {'state': 'CLEAN' if clean else 'UNCLEAN', 'boot': request['boot']})


def main(argv=None):
    import argparse
    parser = argparse.ArgumentParser(description='Cairn Everyday local workspace; no automatic native sends.')
    parser.add_argument('--child', type=Path, help=argparse.SUPPRESS)
    parser.add_argument('--everyday-watch', nargs=6, help=argparse.SUPPRESS)
    parser.add_argument('--data-root', type=Path)
    parser.add_argument('--enroll-memory', nargs=3, metavar=('ACCOUNT','PROJECT','WORKSPACE_ID'),
        help='Explicitly enroll a private Cairn scope for memory previews; never sends or reads the vault.')
    parser.add_argument('--port', type=int, default=56305)
    args = parser.parse_args(argv)
    if args.everyday_watch:
        bootstrap()
        from m2d_linked import helper_main
        return helper_main(args.everyday_watch)
    if args.child: return child(args.child)
    host = bootstrap()
    from garden_control import Controller, RequestBoundary
    root = args.data_root or host.home() / '.cairn-everyday'
    root = root.absolute(); host.plain(root.parent)
    if args.enroll_memory:
        from m2d_memory import enroll
        account, project, workspace_id = args.enroll_memory
        enroll(root, [workspace_id], account, project)
        return
    server = ThreadingHTTPServer(('127.0.0.1', args.port), Handler)
    origin = 'http://127.0.0.1:' + str(server.server_port)
    backend = Backend(root, origin)
    server.controller = Controller(backend, origin)
    server.everyday_boundary = RequestBoundary(origin, server.controller.csrf)
    server.garden_origin = "'none'"
    print('Cairn Everyday: ' + origin, flush=True)
    try: server.serve_forever()
    except KeyboardInterrupt: pass
    finally: backend.close(); server.server_close()


if __name__ == '__main__': main()
