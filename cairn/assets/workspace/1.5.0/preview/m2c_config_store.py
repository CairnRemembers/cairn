"""Append-only M2C teammate and slot configuration at an admitted data root.

No delivery, native creation, or vault effects. Schema-2 migration is an
explicit preview/confirmed append; the legacy tables and receipts are retained.
"""
from contextlib import contextmanager
import copy
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import threading
import uuid

import platform_api as host
from m2c_admission import (Refused, need, exact, identifier, revision, encode, digest,
                           profile, slot, snapshot, validate_snapshot, builtin_profiles)

TABLES = (
    'CREATE TABLE m2c_meta (singleton INTEGER PRIMARY KEY CHECK(singleton=1), store_id TEXT NOT NULL, generation TEXT NOT NULL)',
    'CREATE TABLE m2c_events (seq INTEGER PRIMARY KEY, kind TEXT NOT NULL, record_id TEXT NOT NULL, previous INTEGER NOT NULL, operation_id TEXT NOT NULL, payload TEXT NOT NULL, sha256 TEXT NOT NULL)',
    'CREATE TABLE m2c_operations (seq INTEGER PRIMARY KEY, operation_id TEXT NOT NULL UNIQUE, request_sha256 TEXT NOT NULL, result TEXT NOT NULL)',
    'CREATE TABLE m2c_migrations (singleton INTEGER PRIMARY KEY CHECK(singleton=1), legacy_sha256 TEXT NOT NULL, preview_sha256 TEXT NOT NULL, backup_name TEXT)',
)
FROZEN = tuple(f"CREATE TRIGGER {table}_{verb.lower()} BEFORE {verb} ON {table} BEGIN SELECT RAISE(ABORT, 'append only'); END"
               for table in ('m2c_meta', 'm2c_events', 'm2c_operations', 'm2c_migrations')
               for verb in ('UPDATE', 'DELETE'))
NO_REPLACE = tuple(f"CREATE TRIGGER {table}_insert BEFORE INSERT ON {table} WHEN EXISTS(SELECT 1 FROM {table} WHERE {test}) BEGIN SELECT RAISE(ABORT, 'append only'); END"
    for table, test in (('m2c_meta', 'singleton=NEW.singleton'), ('m2c_events', 'seq=NEW.seq'),
                       ('m2c_operations', 'seq=NEW.seq OR operation_id=NEW.operation_id'),
                       ('m2c_migrations', 'singleton=NEW.singleton')))
DDL = TABLES + FROZEN + NO_REPLACE
APPLICATION_ID = 0x4341544D
REQUEST = {'operation_id', 'store_id', 'generation', 'expected_revision', 'expected_rev'}


def legacy_digest(conn):
    schema = conn.execute("SELECT name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%' AND name NOT LIKE 'm2c_%' ORDER BY name").fetchall()
    tables = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'm2c_%' ORDER BY name").fetchall()
    rows = {}
    for (name,) in tables:
        # Names originate in the inspected SQLite schema, never an SQL request.
        rows[name] = conn.execute('SELECT * FROM "' + name.replace('"', '""') + '" ORDER BY rowid').fetchall()
    return digest({'schema': schema, 'rows': rows})


class HybridTeamSetupStore:
    def __init__(self, data_root, *, catalog, legacy_reader=None):
        self.root = host.plain(Path(data_root))
        self.directory = self.root / 'ui-config'
        self.path = self.directory / 'teammates.sqlite3'
        self.catalog, self.legacy_reader = catalog, legacy_reader
        self._lock = threading.RLock()
        self.guard()

    def guard(self):
        need(host.plain(self.root) == self.root, 'Admitted data root changed.', 'path', 409)
        for path in (self.directory, self.path, self.directory / '.lock'):
            if path.exists() or path.is_symlink():
                need(host.plain(path) == path and not path.is_symlink(), 'Configuration path redirected.', 'path', 409)
                if path.is_file():
                    need(path.stat().st_nlink == 1, 'Linked configuration refused.', 'path', 409)

    @contextmanager
    def writer(self):
        with self._lock:
            self.guard()
            self.directory.mkdir(exist_ok=True)
            with (self.directory / '.lock').open('a+b') as stream:
                stream.seek(0)
                try:
                    host.lock_byte(stream)
                except OSError as exc:
                    raise Refused('Another save is active. Retry this same operation.', 'busy', 409) from exc
                try:
                    self.guard()
                    yield
                finally:
                    host.unlock_byte(stream)

    @contextmanager
    def connection(self, *, write=False):
        self.guard()
        conn = sqlite3.connect(self.path.as_uri() + ('?mode=rw' if write else '?mode=ro'),
                               uri=True, isolation_level=None, timeout=2)
        try:
            conn.execute('PRAGMA trusted_schema=OFF')
            conn.execute('PRAGMA recursive_triggers=ON')
            if write:
                need(conn.execute('PRAGMA journal_mode').fetchone()[0] == 'delete', 'Unexpected configuration journal.', 'recovery', 409)
                conn.execute('PRAGMA synchronous=FULL')
            else:
                conn.execute('PRAGMA query_only=ON')
            conn.execute('BEGIN IMMEDIATE' if write else 'BEGIN')
            yield conn
            conn.execute('COMMIT')
        finally:
            if conn.in_transaction:
                conn.execute('ROLLBACK')
            conn.close()

    @staticmethod
    def _install(conn, store_id, generation, legacy, preview, backup):
        for sql in DDL:
            conn.execute(sql)
        conn.execute('INSERT INTO m2c_meta VALUES(1,?,?)', (store_id, generation))
        conn.execute('INSERT INTO m2c_migrations VALUES(1,?,?,?)', (legacy, preview, backup))
        conn.execute(f'PRAGMA application_id={APPLICATION_ID}')
        conn.execute('PRAGMA user_version=3')

    def _initialize(self):
        stage = self.directory / ('.init-' + str(uuid.uuid4()))
        conn = sqlite3.connect(stage, isolation_level=None)
        try:
            conn.execute('PRAGMA journal_mode=DELETE')
            conn.execute('PRAGMA synchronous=FULL')
            conn.execute('BEGIN IMMEDIATE')
            self._install(conn, str(uuid.uuid4()), str(uuid.uuid4()), legacy_digest(conn), digest({}), None)
            conn.execute('COMMIT')
        finally:
            conn.close()
        try:
            os.link(stage, self.path)
        finally:
            stage.unlink()

    def _state(self, conn):
        need(conn.execute('PRAGMA user_version').fetchone()[0] == 3,
             'Preview and confirm configuration migration first.', 'migration_required', 409)
        need(conn.execute('PRAGMA application_id').fetchone()[0] == APPLICATION_ID
             and conn.execute('PRAGMA quick_check').fetchall() == [('ok',)], 'Configuration needs recovery.', 'recovery', 503)
        actual = dict(conn.execute("SELECT name,sql FROM sqlite_master WHERE name LIKE 'm2c_%'"))
        need(actual == {sql.split()[2]: sql for sql in DDL}, 'Configuration schema changed.', 'recovery', 503)
        identities = conn.execute('SELECT store_id,generation FROM m2c_meta').fetchall()
        need(len(identities) == 1, 'Configuration identity changed.', 'recovery', 503)
        sid, generation = identities[0]; identifier(sid); identifier(generation)
        migrations = conn.execute('SELECT legacy_sha256,preview_sha256,backup_name FROM m2c_migrations').fetchall()
        need(len(migrations) == 1 and legacy_digest(conn) == migrations[0][0], 'Legacy configuration changed.', 'recovery', 503)
        records = {'teammate': {}, 'slot': {}}
        events = {}
        for seq, kind, rid, previous, op, raw, pin in conn.execute('SELECT * FROM m2c_events ORDER BY seq'):
            need(kind in records and hashlib.sha256(raw.encode()).hexdigest() == pin,
                 'Configuration event changed.', 'recovery', 503)
            identifier(rid); identifier(op)
            value = json.loads(raw)
            if kind == 'teammate':
                need(profile(value) == value and value['id'] == rid)
                item = {'profile': value, 'rev': seq}
            else:
                exact(value, {'slot', 'snapshot'})
                need(slot(value['slot']) == value['slot'] and value['slot']['slot_id'] == rid)
                need(validate_snapshot(value['snapshot']) == value['snapshot'], 'Slot snapshot changed.', 'recovery', 503)
                item = {**value['slot'], 'snapshot': value['snapshot'], 'rev': seq}
            need(previous == records[kind].get(rid, {}).get('rev', 0), 'Configuration revision chain changed.', 'recovery', 503)
            records[kind][rid] = item
            events.setdefault(op, []).append((kind, rid, seq))
        last = 0; covered = set()
        for seq, op, pin, raw in conn.execute('SELECT * FROM m2c_operations ORDER BY seq'):
            result = json.loads(raw)
            migration = (seq == 1 and result.get('migrated') is True and migrations[0][2] is not None
                         and pin == digest({'operation_id': op, 'preview_sha256': migrations[0][1], 'confirm': True}))
            need(seq == last + 1 and (op in events or migration) and op not in covered, 'Configuration receipt chain changed.', 'recovery', 503)
            need(result.get('operation_id') == op and result.get('revision') == seq
                 and result.get('store_id') == sid and result.get('generation') == generation
                 and type(pin) is str and len(pin) == 64, 'Configuration receipt changed.', 'recovery', 503)
            need(result.get('events') == [list(e) for e in events.get(op, [])], 'Receipt event coverage changed.', 'recovery', 503)
            if op in events: covered.add(op)
            last = seq
        need(covered == set(events), 'Unreceipted configuration events.', 'recovery', 503)
        return {'schema_version': 3, 'store_id': sid, 'generation': generation,
                'revision': last, 'teammates': list(records['teammate'].values()),
                'slots': list(records['slot'].values())}

    def read(self):
        self.guard()
        if not self.path.exists():
            return {'schema_version': 3, 'store_id': None, 'generation': None,
                    'revision': 0, 'teammates': [], 'slots': []}
        with self.connection() as conn:
            return self._state(conn)

    def slots(self, room_id):
        identifier(room_id)
        state = self.read()
        return {'schema': 'ade-room-slots/1', 'revision': state['revision'],
                'slots': [{**s, 'access_level': s.get('access_level', 'read_only'),
                           'status': 'UNKNOWN'} for s in state['slots'] if s['room_id'] == room_id]}

    def _append(self, conn, kind, rid, previous, op, value):
        raw = encode(value).decode()
        seq = conn.execute('SELECT coalesce(max(seq),0)+1 FROM m2c_events').fetchone()[0]
        conn.execute('INSERT INTO m2c_events VALUES(?,?,?,?,?,?,?)',
                     (seq, kind, rid, previous, op, raw, hashlib.sha256(raw.encode()).hexdigest()))
        return [kind, rid, seq]

    def _save(self, request, kind):
        field = 'profile' if kind == 'teammate' else 'slot'
        keys = REQUEST | {field}
        # The published slot contract uses collection CAS without store identity.
        if kind == 'slot':
            keys -= {'store_id', 'generation'}
        exact(request, keys)
        identifier(request['operation_id']); revision(request['expected_revision']); revision(request['expected_rev'])
        value = profile(request[field]) if kind == 'teammate' else slot(request[field])
        raw = encode(request); need(len(raw) <= 65536, 'Configuration request exceeds 64 KiB.', 'size', 413)
        pin = hashlib.sha256(raw).hexdigest()
        rid = value['id'] if kind == 'teammate' else value['slot_id']
        with self.writer():
            if not self.path.exists():
                need((kind == 'slot' or request['store_id'] is None and request['generation'] is None)
                     and request['expected_revision'] == 0 and request['expected_rev'] == 0,
                     'Configuration changed. Reload before saving.', 'conflict', 409)
                self._initialize()
            with self.connection(write=True) as conn:
                state = self._state(conn)
                prior = conn.execute('SELECT request_sha256,result FROM m2c_operations WHERE operation_id=?', (request['operation_id'],)).fetchone()
                if prior:
                    need(prior[0] == pin, 'Operation ID already used with different content.', 'operation_reused', 409)
                    return json.loads(prior[1])
                legacy_tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                for table in ('receipts', 'operations_v2'):
                    if table in legacy_tables:
                        need(conn.execute('SELECT 1 FROM ' + table + ' WHERE operation_id=?', (request['operation_id'],)).fetchone() is None,
                             'Operation ID belongs to retained history.', 'operation_reused', 409)
                bootstrap = state['revision'] == 0 and request.get('store_id') is None and request.get('generation') is None
                need(kind == 'slot' or bootstrap or (request['store_id'], request['generation']) == (state['store_id'], state['generation']),
                     'Configuration identity changed.', 'conflict', 409)
                need(request['expected_revision'] == state['revision'], 'Collection changed. Reload.', 'conflict', 409)
                rows = state['teammates' if kind == 'teammate' else 'slots']
                old = next((r for r in rows if (r['profile']['id'] if kind == 'teammate' else r['slot_id']) == rid), None)
                need(request['expected_rev'] == (old['rev'] if old else 0), 'Record changed. Reload.', 'conflict', 409)
                need(old is not None or len(rows) < 200, 'Configuration record limit reached.', 'quota', 413)
                if kind == 'slot':
                    self.catalog.workspace(value['workspace_id'])
                    if value['mode'] == 'link_existing':
                        linked = self.catalog.binding(value['binding_id'], value['provider'])
                        for other in rows:
                            if other['slot_id'] == rid or other['mode'] != 'link_existing' or other['provider'] != value['provider']: continue
                            identity = self.catalog.binding(other['binding_id'], other['provider'])
                            need(identity['native_id'] != linked['native_id'],
                                 'This native chat already belongs to another slot.', 'conflict', 409)
                    if old:
                        need(all(value[k] == old[k] for k in ('room_id', 'provider', 'mode', 'binding_id', 'workspace_id')),
                             'Create a new slot to change its chat binding.', 'conflict', 409)
                    profiles = {p['id']: p for p in builtin_profiles()}
                    profiles.update({p['profile']['id']: p['profile'] for p in state['teammates']})
                    teammate = profiles.get(value['teammate_id'])
                    need(teammate is not None, 'Teammate is missing.', 'conflict', 409)
                    value = {'slot': value, 'snapshot': snapshot(teammate, value)}
                event = self._append(conn, kind, rid, request['expected_rev'], request['operation_id'], value)
                result = {'operation_id': request['operation_id'], 'store_id': state['store_id'],
                    'generation': state['generation'], 'revision': state['revision'] + 1,
                    'id': rid, 'rev': event[2], 'saved': True, 'events': [event]}
                conn.execute('INSERT INTO m2c_operations VALUES(?,?,?,?)',
                             (result['revision'], request['operation_id'], pin, encode(result).decode()))
                need(len(encode(self._state(conn))) <= 262144, 'Configuration collection exceeds 256 KiB.', 'quota', 413)
                return result

    def save(self, request):
        return self._save(copy.deepcopy(request), 'teammate')

    def save_slot(self, request):
        return self._save(copy.deepcopy(request), 'slot')

    def migration_preview(self):
        need(self.path.exists() and callable(self.legacy_reader), 'Legacy migration reader unavailable.', 'unavailable', 409)
        with self.connection() as conn:
            need(conn.execute('PRAGMA user_version').fetchone()[0] == 2, 'Only schema 2 migrates here.', 'conflict', 409)
            legacy = self.legacy_reader(conn)
            converted = []
            for item in legacy['teammates']:
                converted.append(profile({'id': item['id'], 'name': item['name'], 'rock': item['rock'],
                    'color': item['color'], 'role': ', '.join(item['default_roles']),
                    'personality': item['personality'], 'instructions': item['instructions'],
                    'default_provider': 'codex', 'default_model': ''}))
            result = {'from_version': 2, 'to_version': 3, 'store_id': legacy['store_id'],
                      'generation': legacy['generation'], 'legacy_sha256': legacy_digest(conn),
                      'teammates': converted, 'retained_setups': len(legacy['setups']),
                      'default_provider_requires_review': 'codex'}
            return {**result, 'preview_sha256': digest(result)}

    def migrate(self, request):
        exact(request, {'operation_id', 'preview_sha256', 'confirm'})
        identifier(request['operation_id']); need(request['confirm'] is True, 'Explicit migration confirmation required.')
        with self.writer():
            with self.connection() as conn:
                if conn.execute('PRAGMA user_version').fetchone()[0] == 3:
                    row = conn.execute('SELECT request_sha256,result FROM m2c_operations WHERE operation_id=?', (request['operation_id'],)).fetchone()
                    need(row is not None and row[0] == digest(request), 'Migration changed or already completed.', 'conflict', 409)
                    return json.loads(row[1])
            preview = self.migration_preview()
            need(request['preview_sha256'] == preview['preview_sha256'], 'Migration preview changed.', 'conflict', 409)
            with self.connection(write=True) as conn:
                need(legacy_digest(conn) == preview['legacy_sha256'], 'Legacy data changed.', 'conflict', 409)
                # Serialize an exact consistent old DB before changing its schema.
                backup = 'schema2-' + request['operation_id'] + '.sqlite3'
                path = self.directory / backup
                raw = conn.serialize()
                if path.exists():
                    need(path.read_bytes() == raw, 'Retained migration backup differs.', 'conflict', 409)
                else:
                    with path.open('xb') as stream:
                        stream.write(raw); stream.flush(); os.fsync(stream.fileno())
                generation = str(uuid.uuid4())
                self._install(conn, preview['store_id'], generation, preview['legacy_sha256'], preview['preview_sha256'], backup)
                events = [self._append(conn, 'teammate', p['id'], 0, request['operation_id'], p) for p in preview['teammates']]
                result = {'operation_id': request['operation_id'], 'store_id': preview['store_id'],
                    'generation': generation, 'revision': 1, 'saved': True, 'events': events,
                    'migrated': True, 'backup_name': backup}
                conn.execute('INSERT INTO m2c_operations VALUES(?,?,?,?)', (1, request['operation_id'], digest(request), encode(result).decode()))
                self._state(conn)
                return result
