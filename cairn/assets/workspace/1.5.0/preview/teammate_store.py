"""Opt-in local teammate configuration. No vault imports or implicit paths.

Every operation owns its connection. Cooperating processes serialize with an OS
lock, including backup/recovery; SQLite remains the transactional authority.
This is configuration, never an execution grant or a conversation binding.
"""
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
import hashlib
import json
import os
import re
import sqlite3
import time
import uuid
import platform_api as host

APPLICATION_ID = 0x4341544D
MAX_BYTES = 65536
ART = frozenset(('steady', 'scout', 'spark', 'anchor', 'puzzler', 'kin'))
FIELDS = {'id', 'name', 'rock', 'color', 'personality', 'instructions', 'default_roles'}


class StoreError(Exception):
    def __init__(self, code, message, status=400, current=None):
        super().__init__(message)
        self.code, self.status, self.current = code, status, current


def encode(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(',', ':'), allow_nan=False).encode('utf-8')
    except (ValueError, TypeError, UnicodeError) as exc:
        raise StoreError('invalid', 'Invalid UTF-8 JSON data.') from exc


def identifier(value):
    if not isinstance(value, str):
        raise StoreError('invalid', 'A canonical UUID is required.')
    try:
        if str(uuid.UUID(value)) != value:
            raise ValueError()
    except ValueError as exc:
        raise StoreError('invalid', 'A canonical UUID is required.') from exc
    return value


def integer(value):
    if type(value) is not int or value < 0:
        raise StoreError('invalid', 'Revision must be a nonnegative integer.')
    return value


def exact(value, keys):
    if not isinstance(value, dict) or set(value) != set(keys):
        raise StoreError('invalid', 'Unexpected or missing fields.')


def profile(value):
    exact(value, FIELDS)
    identifier(value['id'])
    for key, limit in (('name', 28), ('personality', 240), ('instructions', 400)):
        if not isinstance(value[key], str) or len(value[key]) > limit or '\x00' in value[key]:
            raise StoreError('invalid', f'{key} exceeds its documented limit or contains invalid data.')
    if not value['name'].strip() or not isinstance(value['rock'], str) or value['rock'] not in ART:
        raise StoreError('invalid', 'A name and known character are required.')
    if value['color'] is not None and (not isinstance(value['color'], str) or
            not re.fullmatch(r'#[0-9a-fA-F]{6}', value['color'])):
        raise StoreError('invalid', 'Color must be six-digit hex or null.')
    roles = value['default_roles']
    if (not isinstance(roles, list) or len(roles) > 8 or
            any(not isinstance(r, str) or not r.strip() or '\x00' in r for r in roles) or
            len(', '.join(roles)) > 100):
        raise StoreError('invalid', 'Use up to eight roles within 100 characters.')
    encode(value)
    return dict(value)


def now():
    return datetime.now(timezone.utc).isoformat()


def digest(value):
    return hashlib.sha256(encode(value)).hexdigest()


DDL = (
    'CREATE TABLE meta (singleton INTEGER PRIMARY KEY CHECK(singleton=1), store_id TEXT NOT NULL, generation TEXT NOT NULL)',
    'CREATE TABLE events (seq INTEGER PRIMARY KEY AUTOINCREMENT, teammate_id TEXT NOT NULL, previous INTEGER NOT NULL, operation_id TEXT NOT NULL, at TEXT NOT NULL, payload TEXT NOT NULL, payload_sha256 TEXT NOT NULL)',
    'CREATE TABLE receipts (operation_id TEXT PRIMARY KEY, digest TEXT NOT NULL, result TEXT NOT NULL)',
    'CREATE TABLE recoveries (seq INTEGER PRIMARY KEY, at TEXT NOT NULL, generation TEXT NOT NULL, backup_id TEXT NOT NULL)',
    'CREATE INDEX events_teammate ON events(teammate_id, seq)',
) + tuple(f"CREATE TRIGGER {table}_insert BEFORE INSERT ON {table} WHEN EXISTS(SELECT 1 FROM {table} WHERE {key}=NEW.{key}) BEGIN SELECT RAISE(ABORT, 'append only'); END"
          for table, key in (('events', 'seq'), ('receipts', 'operation_id'), ('recoveries', 'seq'))) + tuple(f"CREATE TRIGGER {table}_{verb.lower()} BEFORE {verb} ON {table} BEGIN SELECT RAISE(ABORT, 'append only'); END"
          for table in ('events', 'receipts', 'recoveries') for verb in ('UPDATE', 'DELETE'))


class TeammateStore:
    def __init__(self, conversation_db, store_path, timeout=2.0):
        self.source = Path(conversation_db).absolute()
        self.directory = Path(str(self.source) + '.ade')
        self.path = Path(store_path).absolute()
        self.timeout = timeout
        self.guard()

    def guard(self):
        # Reject directory links too: a resolved descendant alone would allow a
        # linked .ade directory to redefine the intended write boundary.
        expected = Path(str(self.source.resolve()) + '.ade')
        if self.directory.resolve() != expected or self.directory.is_symlink():
            raise StoreError('path', 'Configuration directory must not be redirected.')
        if self.path != self.directory / 'teammates.sqlite3' or self.path.resolve() != expected / 'teammates.sqlite3':
            raise StoreError('path', 'Use the dedicated teammate configuration path.')
        protected = [Path(str(self.source) + s) for s in ('', '-wal', '-shm', '-journal')]
        candidates = [Path(str(self.path) + s) for s in ('', '-wal', '-shm', '-journal')]
        candidates += [self.directory / '.lock', self.directory / 'backups', self.directory / '.recovery-pending']
        for p in candidates:
            if p.is_symlink() or p.resolve().parent != expected:
                raise StoreError('path', 'Configuration file path is redirected.')
            for q in protected:
                if p.resolve() == q.resolve() or (p.exists() and q.exists() and os.path.samefile(p, q)):
                    raise StoreError('path', 'Configuration aliases conversation data.')
            if p.is_file() and p.stat().st_nlink != 1:
                raise StoreError('path', 'Hard-linked configuration files are refused.')

    @contextmanager
    def lock(self, create=False):
        self.guard()
        if create:
            self.directory.mkdir(exist_ok=True)
        lock = self.directory / '.lock'
        if not create and not lock.exists():
            raise StoreError('recovery', 'Configuration lock is missing; inspect this store before writing.', 503)
        # The facade preserves each platform's existing locking primitive.
        fd = host.open_lock(lock, create)
        acquired = False
        try:
            start = time.monotonic()
            while True:
                try:
                    host.lock_fd(fd)
                    acquired = True
                    break
                except OSError:
                    if time.monotonic() - start >= self.timeout:
                        raise StoreError('busy', 'Another save is in progress. Retry this same operation.', 503)
                    time.sleep(.02)
            self.guard()
            yield
        finally:
            if acquired:
                host.unlock_fd(fd)
            os.close(fd)

    def connect(self, path=None, writable=False):
        path = path or self.path
        conn = sqlite3.connect(path.as_uri() + ('?mode=rw' if writable else '?mode=ro'),
                               uri=True, timeout=self.timeout, isolation_level=None)
        try:
            conn.execute('PRAGMA trusted_schema=OFF')
            conn.execute('PRAGMA recursive_triggers=ON')
            conn.execute(f'PRAGMA busy_timeout={int(self.timeout * 1000)}')
            if writable:
                if conn.execute('PRAGMA journal_mode').fetchone()[0] != 'delete':
                    raise StoreError('recovery', 'Unexpected journal mode; inspect the store.', 503)
                conn.execute('PRAGMA synchronous=FULL')
        except Exception:
            conn.close()
            raise
        return conn

    def initialize(self):
        # Stage complete schema, then publish once under our cross-process lock.
        # A crash before replace leaves the primary absent, never a half-schema.
        stage = self.directory / ('.init-' + str(uuid.uuid4()))
        conn = sqlite3.connect(stage, isolation_level=None)
        try:
            conn.execute('PRAGMA journal_mode=DELETE')
            conn.execute('PRAGMA synchronous=FULL')
            conn.execute('BEGIN IMMEDIATE')
            for sql in DDL:
                conn.execute(sql)
            conn.execute(f'PRAGMA application_id={APPLICATION_ID}')
            conn.execute('PRAGMA user_version=1')
            conn.execute('INSERT INTO meta VALUES(1,?,?)', (str(uuid.uuid4()), str(uuid.uuid4())))
            conn.execute('COMMIT')
        finally:
            conn.close()
        os.replace(stage, self.path)

    def state(self, conn):
        if (conn.execute('PRAGMA application_id').fetchone()[0] != APPLICATION_ID or
                conn.execute('PRAGMA user_version').fetchone()[0] != 1 or
                conn.execute('PRAGMA quick_check').fetchall() != [('ok',)]):
            raise StoreError('recovery', 'Unsupported or damaged configuration. Original data retained.', 503)
        expected_sql = {sql.split()[2]: sql for sql in DDL}
        actual = dict(conn.execute("SELECT name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'"))
        if actual != expected_sql:
            raise StoreError('recovery', 'Configuration schema changed. Original data retained.', 503)
        rows = conn.execute('SELECT store_id,generation FROM meta WHERE singleton=1').fetchall()
        if len(rows) != 1:
            raise StoreError('recovery', 'Invalid configuration identity.', 503)
        sid, generation = rows[0]
        identifier(sid); identifier(generation)
        teammates = {}
        events = {}
        revision = 0
        try:
            for seq, tid, previous, op, at, raw, payload_hash in conn.execute('SELECT * FROM events ORDER BY seq'):
                if hashlib.sha256(raw.encode('utf-8')).hexdigest() != payload_hash:
                    raise ValueError()
                p = json.loads(raw)
                exact(p, FIELDS | {'schema_version', 'created_at', 'updated_at'})
                if type(p['schema_version']) is not int or p['schema_version'] != 1:
                    raise ValueError()
                profile({k: p[k] for k in FIELDS}); identifier(op)
                old = teammates.get(tid)
                if (seq <= revision or p['id'] != tid or previous != (old['rev'] if old else 0) or
                        p['updated_at'] != at or not isinstance(p['created_at'], str) or
                        (old and p['created_at'] != old['created_at'])):
                    raise ValueError()
                teammates[tid] = {**p, 'rev': seq}
                events[seq] = (tid, op, at)
                revision = seq
            covered = set()
            for op, request_digest, raw in conn.execute('SELECT * FROM receipts'):
                identifier(op)
                if not isinstance(request_digest, str) or not re.fullmatch('[0-9a-f]{64}', request_digest):
                    raise ValueError()
                result = json.loads(raw)
                keys = {'operation_id', 'store_id', 'generation', 'saved_at'}
                exact(result, keys | ({'items'} if 'items' in result else {'id', 'rev'}))
                identifier(result['generation'])
                if result['operation_id'] != op or result['store_id'] != sid or not isinstance(result['saved_at'], str):
                    raise ValueError()
                items = result.get('items', [result])
                if not isinstance(items, list):
                    raise ValueError()
                for item in items:
                    exact(item, keys | {'id', 'rev'})
                    seq = integer(item['rev'])
                    if (seq in covered or events.get(seq) != (item['id'], op, item['saved_at']) or
                            item['operation_id'] != op or item['store_id'] != sid or item['generation'] != result['generation']):
                        raise ValueError()
                    covered.add(seq)
            if covered != set(events):
                raise ValueError()
            for _, at, gen, bid in conn.execute('SELECT * FROM recoveries'):
                identifier(gen); identifier(bid)
                if not isinstance(at, str):
                    raise ValueError()
        except (ValueError, TypeError, KeyError, StoreError) as exc:
            raise StoreError('recovery', 'Invalid event history. Original data retained.', 503) from exc
        return {'status': 'ready', 'schema_version': 1, 'store_id': sid, 'generation': generation,
                'recovered': bool(conn.execute('SELECT COUNT(*) FROM recoveries').fetchone()[0]),
                'revision': revision, 'teammates': list(teammates.values())}

    def read(self):
        self.guard()
        if (self.directory / '.recovery-pending').exists():
            raise StoreError('recovery', 'Recovery was interrupted. Preview and explicitly resume recovery.', 503)
        if not self.path.exists():
            return {'status': 'uninitialized', 'schema_version': 1, 'store_id': None,
                    'generation': None, 'revision': 0, 'teammates': []}
        with self.lock():
            if (self.directory / '.recovery-pending').exists():
                raise StoreError('recovery', 'Recovery must finish before reading saved profiles.', 503)
            conn = self.connect()
            try:
                return self.state(conn)
            except sqlite3.OperationalError as exc:
                if getattr(exc, 'sqlite_errorcode', None) != 776:  # SQLITE_READONLY_ROLLBACK
                    raise
            finally:
                conn.close()
            # SQLite needs write access to roll back an existing hot journal.
            # Never create/fall back. The explicit writer boundary and OS lock
            # apply; only SQLite recovery is permitted on this narrow path.
            recovery = self.connect(writable=True)
            try:
                self.state(recovery)
            finally:
                recovery.close()
            conn = self.connect()
            try:
                return self.state(conn)
            finally:
                conn.close()

    def check_identity(self, state, request):
        if request['store_id'] != state['store_id'] or request['generation'] != state['generation']:
            # Empty identity is only a create based on a previously missing store.
            if not (not state['recovered'] and request['store_id'] is None and request['generation'] is None and request.get('expected_rev') == 0):
                raise StoreError('conflict', 'Store changed or recovered. Reload before saving.', 409, state)

    def mutate(self, request, apply):
        identifier(request['operation_id'])
        raw = encode(request)
        if len(raw) > MAX_BYTES:
            raise StoreError('size', 'Request exceeds 64 KiB.', 413)
        with self.lock(create=True):
            if (self.directory / '.recovery-pending').exists():
                raise StoreError('recovery', 'Recovery must finish before saving.', 503)
            if not self.path.exists():
                if request.get('expected_rev') != 0 or request['store_id'] is not None or request['generation'] is not None:
                    raise StoreError('conflict', 'Configuration is no longer present. Reload before saving.', 409)
                self.initialize()
            conn = self.connect(writable=True)
            try:
                conn.execute('BEGIN IMMEDIATE')
                state = self.state(conn)
                found = conn.execute('SELECT digest,result FROM receipts WHERE operation_id=?', (request['operation_id'],)).fetchone()
                if found:
                    if found[0] != hashlib.sha256(raw).hexdigest():
                        raise StoreError('operation_reused', 'Operation ID already used with different content.', 409)
                    result = json.loads(found[1])
                    if result['generation'] != state['generation']:
                        raise StoreError('conflict', 'Receipt predates recovery. Reload current state.', 409, state)
                else:
                    self.check_identity(state, request)
                    result = apply(conn, state)
                    conn.execute('INSERT INTO receipts VALUES(?,?,?)', (request['operation_id'], hashlib.sha256(raw).hexdigest(), encode(result).decode()))
                conn.execute('COMMIT')
                return result
            finally:
                try:
                    if conn.in_transaction:
                        conn.execute('ROLLBACK')
                finally:
                    conn.close()

    def append(self, conn, state, p, previous, op):
        stamp = now()
        old = next((x for x in state['teammates'] if x['id'] == p['id']), None)
        payload = {**p, 'schema_version': 1, 'created_at': old['created_at'] if old else stamp, 'updated_at': stamp}
        raw = encode(payload)
        cursor = conn.execute('INSERT INTO events(teammate_id,previous,operation_id,at,payload,payload_sha256) VALUES(?,?,?,?,?,?)',
                              (p['id'], previous, op, stamp, raw.decode(), hashlib.sha256(raw).hexdigest()))
        return {'id': p['id'], 'rev': cursor.lastrowid, 'operation_id': op, 'saved_at': stamp,
                'store_id': state['store_id'], 'generation': state['generation']}

    def save(self, request):
        exact(request, {'operation_id', 'store_id', 'generation', 'expected_rev', 'profile'})
        p = profile(request['profile']); integer(request['expected_rev'])
        def apply(conn, state):
            old = next((x for x in state['teammates'] if x['id'] == p['id']), None)
            if request['expected_rev'] != (old['rev'] if old else 0):
                raise StoreError('conflict', 'This teammate changed elsewhere. Your draft is retained.', 409, state)
            return self.append(conn, state, p, request['expected_rev'], request['operation_id'])
        return self.mutate(request, apply)

    def export(self):
        state = self.read()
        return {'schema_version': 1, 'store_id': state['store_id'], 'revision': state['revision'],
                'teammates': [{k: p[k] for k in FIELDS} for p in state['teammates']]}

    def validate_import(self, document):
        exact(document, {'schema_version', 'store_id', 'revision', 'teammates'})
        if type(document['schema_version']) is not int or document['schema_version'] != 1:
            raise StoreError('invalid', 'Unsupported import version.')
        if document['store_id'] is not None:
            identifier(document['store_id'])
        integer(document['revision'])
        if not isinstance(document['teammates'], list) or len(encode(document)) > MAX_BYTES:
            raise StoreError('size', 'Import exceeds 64 KiB or is invalid.', 413)
        profiles = [profile(p) for p in document['teammates']]
        if len({p['id'] for p in profiles}) != len(profiles):
            raise StoreError('invalid', 'Duplicate teammate IDs in import.')
        return profiles

    def preview_import(self, document):
        profiles = self.validate_import(document)
        state = self.read()
        current = {p['id']: {k: p[k] for k in FIELDS} for p in state['teammates']}
        return {'digest': digest(document), 'state': state, 'items': [
            {'id': p['id'], 'name': p['name'], 'status': 'new' if p['id'] not in current else
             'same' if current[p['id']] == p else 'conflict'} for p in profiles]}

    def import_apply(self, request):
        exact(request, {'operation_id', 'store_id', 'generation', 'expected_revision', 'document', 'choices'})
        profiles = self.validate_import(request['document']); integer(request['expected_revision'])
        if not isinstance(request['choices'], dict) or set(request['choices']) != {p['id'] for p in profiles}:
            raise StoreError('invalid', 'Choose an action for every import item.')
        used = set()
        for p in profiles:
            action = request['choices'][p['id']]
            if action not in ('replace', 'skip'):
                identifier(action)
            target = p['id'] if action in ('replace', 'skip') else action
            if target in used:
                raise StoreError('invalid', 'Import targets must be unique.')
            used.add(target)
        def apply(conn, state):
            if request['expected_revision'] != state['revision']:
                raise StoreError('conflict', 'Saved collection changed. Preview the import again.', 409, state)
            current = {p['id']: p for p in state['teammates']}
            results = []
            for p in profiles:
                action = request['choices'][p['id']]
                if action == 'skip':
                    continue
                if action != 'replace':
                    if action in current:
                        raise StoreError('conflict', 'Import-as-new ID already exists.', 409, state)
                    p = {**p, 'id': action}
                old = current.get(p['id'])
                results.append(self.append(conn, state, p, old['rev'] if old else 0, request['operation_id']))
            return {'operation_id': request['operation_id'], 'store_id': state['store_id'],
                    'generation': state['generation'], 'items': results, 'saved_at': now()}
        # Import is allowed only into an initialized store; first Save is explicit.
        return self.mutate(request, apply)

    def backup_path(self, backup_id):
        identifier(backup_id)
        self.guard()
        folder = self.directory / 'backups'
        p = folder / (backup_id + '.sqlite3')
        if p.resolve() != folder.resolve() / p.name or p.is_symlink() or (p.exists() and p.stat().st_nlink != 1):
            raise StoreError('path', 'Backup path is redirected.')
        return p

    def backups(self):
        self.guard()
        folder = self.directory / 'backups'
        if not folder.exists():
            return []
        result = []
        for p in sorted(folder.glob('*.sqlite3')):
            try:
                identifier(p.stem)
                result.append({'id': p.stem})
            except StoreError:
                continue
        return result

    def backup(self):
        with self.lock():
            conn = self.connect()
            target = self.backup_path(str(uuid.uuid4()))
            try:
                self.state(conn)
                target.parent.mkdir(exist_ok=True)
                dest = sqlite3.connect(target)
                try:
                    conn.backup(dest)
                    if dest.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                        raise StoreError('backup', 'Backup did not pass integrity checking.', 503)
                    self.state(dest)
                finally:
                    dest.close()
            except Exception:
                if target.exists():
                    target.unlink()
                raise
            finally:
                conn.close()
            return {'backup_id': target.stem}

    def recovery_preview(self, backup_id):
        with self.lock():
            p = self.backup_path(backup_id)
            conn = self.connect(p)
            try:
                state = self.state(conn)
                if conn.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                    raise StoreError('backup', 'Backup failed integrity checking.', 503)
            finally:
                conn.close()
            return {'backup_id': backup_id, 'backup_digest': hashlib.sha256(p.read_bytes()).hexdigest(),
                    'primary_digest': hashlib.sha256(self.path.read_bytes()).hexdigest() if self.path.exists() else None, 'state': state}

    def recover(self, request):
        exact(request, {'backup_id', 'backup_digest', 'primary_digest', 'confirm'})
        if request['confirm'] is not True:
            raise StoreError('invalid', 'Recovery requires explicit confirmation.')
        with self.lock():
            source = self.backup_path(request['backup_id'])
            if (hashlib.sha256(source.read_bytes()).hexdigest() != request['backup_digest'] or
                    (hashlib.sha256(self.path.read_bytes()).hexdigest() if self.path.exists() else None) != request['primary_digest']):
                raise StoreError('conflict', 'Recovery inputs changed. Preview again.', 409)
            stage = self.directory / ('.restore-' + str(uuid.uuid4()))
            src = self.connect(source)
            dest = sqlite3.connect(stage, isolation_level=None)
            try:
                self.state(src)
                src.backup(dest)
                generation = str(uuid.uuid4())
                dest.execute('PRAGMA synchronous=FULL')
                dest.execute('BEGIN IMMEDIATE')
                dest.execute('UPDATE meta SET generation=?', (generation,))
                dest.execute('INSERT INTO recoveries(at,generation,backup_id) VALUES(?,?,?)', (now(), generation, source.stem))
                dest.execute('COMMIT')
                self.state(dest)
                if dest.execute('PRAGMA integrity_check').fetchall() != [('ok',)]:
                    raise StoreError('recovery', 'Restored copy failed verification.', 503)
            finally:
                src.close(); dest.close()
            marker = self.directory / '.recovery-pending'
            if marker.exists():
                pending_state = json.loads(marker.read_bytes())
                exact(pending_state, {'backup_id', 'preserved'})
                name = pending_state['preserved']
                if not isinstance(name, str) or not name.startswith('preserved-'):
                    raise StoreError('recovery', 'Invalid recovery marker. Original files retained.', 503)
                identifier(name.removeprefix('preserved-'))
                preserved = self.directory / name
            else:
                preserved = self.directory / ('preserved-' + str(uuid.uuid4()))
                marker_stage = self.directory / ('.recovery-marker-' + str(uuid.uuid4()))
                with marker_stage.open('xb') as pending:
                    pending.write(encode({'backup_id': source.stem, 'preserved': preserved.name}))
                    pending.flush(); os.fsync(pending.fileno())
                os.replace(marker_stage, marker)
            # All cooperating connections are closed. Preserve primary and any
            # sidecars before replacement; if interrupted the bytes remain here.
            # A resumed marker stays byte-for-byte intact until recovery completes.
            if self.path.exists() and not preserved.exists():
                os.replace(self.path, preserved)
            for suffix in ('-wal', '-shm', '-journal'):
                sidecar = Path(str(self.path) + suffix)
                if sidecar.exists():
                    destination = Path(str(preserved) + suffix)
                    if destination.exists():
                        raise StoreError('recovery', 'Both original and preserved sidecars exist; inspect before continuing.', 503)
                    os.replace(sidecar, destination)
            os.replace(stage, self.path)
            marker.unlink()
            return {'status': 'recovered', 'generation': generation, 'preserved': preserved.name}
