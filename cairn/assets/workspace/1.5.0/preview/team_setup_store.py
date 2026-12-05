"""Version two local configuration: transactional teammates and inert team setups.

Only explicit paths are accepted. This module never opens the conversation DB.
V1 is inspected without upgrading; migration is a separate confirmed operation.
"""
import copy
from datetime import datetime
import stat
import hashlib
import json
import os
import sqlite3
import shutil
import tempfile
import uuid
import _ade_teammate_store as v1
from _ade_teammate_store import StoreError, encode, digest, identifier, exact, profile, FIELDS, now
from _ade_team_setup_contract import (revision, sha, origin, setup, document, quota, harnesses, drift,
                                  content_digest, roles_digest, SETUP_FIELDS, ASSIGNMENT_FIELDS,
                                  IMPORT_LIMIT, CONTROL_LIMIT)

ADDITIONS = (
    'CREATE TABLE setup_events (seq INTEGER PRIMARY KEY AUTOINCREMENT, setup_id TEXT NOT NULL, previous INTEGER NOT NULL, operation_id TEXT NOT NULL, at TEXT NOT NULL, payload TEXT NOT NULL, payload_sha256 TEXT NOT NULL)',
    'CREATE INDEX setup_events_setup ON setup_events(setup_id, seq)',
    "CREATE TABLE operations_v2 (seq INTEGER PRIMARY KEY AUTOINCREMENT, operation_id TEXT NOT NULL UNIQUE, kind TEXT NOT NULL CHECK(kind IN ('teammate_save','setup_save','collection_import')), generation TEXT NOT NULL, request_sha256 TEXT NOT NULL, at TEXT NOT NULL, result TEXT NOT NULL)",
    'CREATE TABLE migrations_v2 (singleton INTEGER PRIMARY KEY CHECK(singleton=1), migration_id TEXT NOT NULL UNIQUE, from_version INTEGER NOT NULL CHECK(from_version IN (0,1)), to_version INTEGER NOT NULL CHECK(to_version=2), at TEXT NOT NULL, previous_generation TEXT, generation TEXT NOT NULL, backup_id TEXT, backup_sha256 TEXT, legacy_event_max INTEGER NOT NULL CHECK(legacy_event_max>=0), legacy_events_sha256 TEXT NOT NULL, legacy_receipts_sha256 TEXT NOT NULL)',
    "CREATE TABLE origins_v2 (seq INTEGER PRIMARY KEY AUTOINCREMENT, record_type TEXT NOT NULL CHECK(record_type IN ('teammate','setup')), event_seq INTEGER NOT NULL CHECK(event_seq>0), operation_id TEXT NOT NULL, origin_store_id TEXT NOT NULL, origin_generation TEXT NOT NULL, origin_record_id TEXT NOT NULL, origin_rev TEXT NOT NULL CHECK(length(origin_rev) BETWEEN 1 AND 19 AND origin_rev NOT GLOB '*[^0-9]*' AND (origin_rev='0' OR substr(origin_rev,1,1)<>'0') AND (length(origin_rev)<19 OR origin_rev<='9223372036854775807')), UNIQUE(record_type,event_seq))",
    "CREATE TRIGGER receipts_v2_frozen BEFORE INSERT ON receipts BEGIN SELECT RAISE(ABORT, 'legacy receipts frozen'); END",
    "CREATE TRIGGER operations_v2_legacy_collision BEFORE INSERT ON operations_v2 WHEN EXISTS(SELECT 1 FROM receipts WHERE operation_id=NEW.operation_id) BEGIN SELECT RAISE(ABORT, 'operation id already used'); END",
) + tuple(f"CREATE TRIGGER {table}_insert BEFORE INSERT ON {table} WHEN EXISTS(SELECT 1 FROM {table} WHERE {condition}) BEGIN SELECT RAISE(ABORT, 'append only'); END"
          for table, condition in (('setup_events', 'seq=NEW.seq'),
                                   ('operations_v2', 'seq=NEW.seq OR operation_id=NEW.operation_id'),
                                   ('migrations_v2', 'singleton=NEW.singleton OR migration_id=NEW.migration_id'),
                                   ('origins_v2', 'seq=NEW.seq OR (record_type=NEW.record_type AND event_seq=NEW.event_seq)'))) + tuple(
    f"CREATE TRIGGER {table}_{verb.lower()} BEFORE {verb} ON {table} BEGIN SELECT RAISE(ABORT, 'append only'); END"
    for table in ('setup_events', 'operations_v2', 'migrations_v2', 'origins_v2') for verb in ('UPDATE', 'DELETE'))
DDL = v1.DDL + ADDITIONS
REQUEST_KEYS = {'operation_id', 'store_id', 'generation', 'expected_revision'}
RESULT_KEYS = {'operation_id', 'store_id', 'generation', 'saved_at'}


def _rows(conn, sql, params=()):
    return conn.execute(sql, params).fetchall()


def _file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None


def _origin(sid, generation, record_id, rev):
    return {'store_id': sid, 'generation': generation, 'id': record_id, 'rev': str(rev)}


class TeamSetupStore(v1.TeammateStore):
    def __init__(self, conversation_db, store_path, timeout=2.0, harness_reader=None):
        self.harness_reader = harness_reader
        super().__init__(conversation_db, store_path, timeout)

    IDENTITY_ERRORS = {
        'foreign_backup': 'This backup belongs to a different saved collection, so recovery is blocked. Your current data is untouched.',
        'identity_unknown': "Cairn can't confirm which collection this location belongs to, so one-click recovery is blocked. Your files are preserved; ask for a reviewed recovery.",
        'identity_conflict': 'Saved identity records disagree. Nothing was changed; this needs review.',
    }

    def guard(self):
        super().guard()
        anchor = self.directory / 'store-identity.json'
        if (anchor.is_symlink() or anchor.resolve().parent != self.directory.resolve() or
                (anchor.exists() and (not anchor.is_file() or anchor.stat().st_nlink != 1 or
                 getattr(anchor.stat(), 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 1024)))):
            raise StoreError('path', 'Configuration identity record is redirected.')

    def _identity_anchor(self):
        """Local consistency evidence only; never derived from a selected backup."""
        path = self.directory / 'store-identity.json'
        if not path.exists():
            return None
        try:
            def pairs(items):
                result = {}
                for key, value in items:
                    if key in result:
                        raise ValueError('Duplicate identity field')
                    result[key] = value
                return result
            with path.open('rb') as handle:
                raw = handle.read(4097)
            if len(raw) > 4096:
                raise ValueError('Oversized identity record')
            anchor = json.loads(raw, object_pairs_hook=pairs)
            exact(anchor, {'schema', 'store_id', 'created_at', 'created_by', 'migration_id'})
            if anchor['schema'] != 'cairn-store-identity/1' or anchor['created_by'] not in ('initialize', 'migrate'):
                raise ValueError('Unknown identity record')
            identifier(anchor['store_id']); identifier(anchor['migration_id'])
            if not isinstance(anchor['created_at'], str) or datetime.fromisoformat(anchor['created_at']).tzinfo is None:
                raise ValueError('Invalid identity timestamp')
            return anchor
        except (ValueError, TypeError, KeyError, StoreError, OSError) as exc:
            raise StoreError('identity_conflict', self.IDENTITY_ERRORS['identity_conflict'], 503) from exc

    def _record_identity(self, state, created_by):
        # Exclusive creation: a remnant or earlier anchor is never replaced.
        path = self.directory / 'store-identity.json'
        if path.exists():
            raise StoreError('identity_conflict', self.IDENTITY_ERRORS['identity_conflict'], 503)
        self._write_new(path, {'schema': 'cairn-store-identity/1', 'store_id': state['store_id'],
                              'created_at': now(), 'created_by': created_by, 'migration_id': state['migration_id']})

    def _recovery_identity(self, primary=None):
        anchor = self._identity_anchor()
        primary = self.path if primary is None else primary
        state = None
        if primary.exists():
            try:
                conn = self.connect(primary)
                try:
                    state = (v1.TeammateStore.state(self, conn)
                             if conn.execute('PRAGMA user_version').fetchone()[0] == 1 else self.state(conn))
                finally:
                    conn.close()
            except (sqlite3.Error, StoreError):
                # A damaged primary may use only the separately written anchor.
                state = None
        if state is not None:
            if anchor is not None and state['store_id'] != anchor['store_id']:
                raise StoreError('identity_conflict', self.IDENTITY_ERRORS['identity_conflict'], 503)
            return {'source': 'primary', 'store_id': state['store_id']}
        if anchor is not None:
            return {'source': 'anchor', 'store_id': anchor['store_id']}
        return {'source': 'unknown', 'store_id': None}

    def _identity_check(self, backup_state, primary=None, enforce=True):
        try:
            identity = self._recovery_identity(primary)
            reason = ('identity_unknown' if identity['store_id'] is None else
                      'foreign_backup' if identity['store_id'] != backup_state['store_id'] else None)
        except StoreError as exc:
            if exc.code != 'identity_conflict':
                raise
            identity, reason = {'source': 'unknown', 'store_id': None}, exc.code
        if enforce and reason:
            raise StoreError(reason, self.IDENTITY_ERRORS[reason], 503 if reason == 'identity_conflict' else 409)
        return {'identity': identity, 'backup_store_id': backup_state['store_id'],
                'identity_match': reason is None, 'allowed': reason is None, 'reason': reason}

    def recovery_preview(self, backup_id):
        with self.lock():
            p = self.backup_path(backup_id)
            conn = self.connect(p)
            try:
                state = self.state(conn)
                if _rows(conn, 'PRAGMA integrity_check') != [('ok',)]:
                    raise StoreError('backup', 'Backup failed integrity checking.', 503)
            finally:
                conn.close()
            marker_path = self.directory / '.recovery-pending'
            primary, primary_digest, pending = self.path, _file_hash(self.path), False
            backup_digest = _file_hash(p)
            if marker_path.exists():
                marker = json.loads(marker_path.read_bytes())
                self._validate_restore_marker(marker)
                if (marker['mode'] != 'recover' or marker['backup_id'] != backup_id or
                        marker['backup_digest'] != backup_digest or marker['expected_store_id'] != state['store_id']):
                    raise StoreError('recovery', 'Preview the same recorded recovery operation.', 503)
                preserved = self._restore_paths(marker)['preserved']
                primary = preserved if preserved.exists() else self.path
                identity = self._identity_check(state, primary=primary, enforce=False)
                if identity['allowed'] and identity['identity']['source'] != marker['identity_source']:
                    raise StoreError('identity_conflict', self.IDENTITY_ERRORS['identity_conflict'], 503)
                primary_digest, pending = marker['primary_digest'], True
            return {'backup_id': backup_id, 'backup_digest': backup_digest,
                    'primary_digest': primary_digest, 'state': state, 'pending': pending,
                    **self._identity_check(state, primary=primary, enforce=False)}

    def _migration_row(self, conn, previous, backup_id=None, backup_sha=None):
        generation = str(uuid.uuid4())
        rows = _rows(conn, 'SELECT * FROM events ORDER BY seq')
        high = rows[-1][0] if rows else 0
        receipts = _rows(conn, 'SELECT * FROM receipts ORDER BY operation_id')
        conn.execute('INSERT INTO migrations_v2 VALUES(1,?,?,?,?,?,?,?,?,?,?,?)',
                     (str(uuid.uuid4()), 1 if previous else 0, 2, now(), previous, generation,
                      backup_id, backup_sha, high, digest(rows), digest(receipts)))
        conn.execute('UPDATE meta SET generation=?', (generation,))
        conn.execute('PRAGMA user_version=2')
        return generation

    FIRST_SETUP_ERROR = "Cairn found an unfinished first-time setup it can't verify. Nothing was changed; this needs review."
    INIT_SUFFIXES = ('', '-journal', '-wal', '-shm')
    INIT_PENDING = '.init-quarantine-pending'

    def _init_stages(self):
        return [p for p in self.directory.glob('.init-*')
                if not p.name.startswith('.init-abandoned-') and p.name != self.INIT_PENDING]

    def _init_guard_file(self, path, required=True):
        if (path.is_symlink() or path.resolve().parent != self.directory.resolve() or
                (path.exists() and (not path.is_file() or path.stat().st_nlink != 1 or
                 getattr(path.stat(), 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 1024)))):
            raise ValueError('Redirected initialization evidence')
        if required and not path.exists():
            raise ValueError('Missing initialization evidence')

    def _sync_init_directory(self):
        try:
            fd = os.open(self.directory, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        except OSError:
            pass  # Directory fsync is not supported on every platform.

    def _inspect_init_family(self, files):
        # Original files are byte-copied only. SQLite may roll back or checkpoint
        # the private copy; that never changes the retained original evidence.
        with tempfile.TemporaryDirectory(prefix='.first-save-inspect-', dir=self.directory) as scratch:
            copied = self.directory / scratch / 'stage.sqlite3'
            for suffix, original in files.items():
                shutil.copyfile(original, copied.with_name(copied.name + suffix))
            conn = None
            try:
                conn = sqlite3.connect(copied, isolation_level=None, timeout=self.timeout)
                conn.execute('PRAGMA trusted_schema=OFF')
                tables = conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
                for (table,) in tables:
                    if table in ('meta', 'migrations_v2', 'sqlite_sequence'):
                        continue
                    quoted = '"' + table.replace('"', '""') + '"'
                    try:
                        found = conn.execute('SELECT 1 FROM ' + quoted + ' LIMIT 1').fetchone()
                    except sqlite3.Error:
                        continue
                    if found:
                        raise ValueError('Initialization contains records or operations')
                if ('migrations_v2',) in tables:
                    rows = conn.execute('SELECT from_version FROM migrations_v2').fetchall()
                    if any(row != (0,) for row in rows):
                        raise ValueError('Initialization contains migration history')
                try:
                    state = self.state(conn)
                except (StoreError, sqlite3.Error):
                    state = None
                if state is not None and (state['revision'] or state['teammates'] or
                                          state['setups'] or state['recovered']):
                    raise ValueError('Initialization contains saved history')
            except sqlite3.Error:
                pass  # Partial/unreadable setup is preserved, never adopted.
            finally:
                if conn is not None:
                    conn.close()

    def _quarantine_unanchored_init(self):
        pending = self.directory / self.INIT_PENDING
        try:
            if self.path.exists() or (self.directory / 'store-identity.json').exists():
                raise ValueError('Initialization already has published identity evidence')
            self._init_guard_file(pending, required=False)
            if pending.exists():
                if pending.stat().st_size > CONTROL_LIMIT:
                    raise ValueError('Oversized quarantine marker')
                def pairs(items):
                    obj = {}
                    for key, value in items:
                        if key in obj:
                            raise ValueError('Duplicate quarantine field')
                        obj[key] = value
                    return obj
                marker = json.loads(pending.read_bytes(), object_pairs_hook=pairs)
                exact(marker, {'schema', 'families'})
                if marker['schema'] != 'cairn-init-quarantine/1':
                    raise ValueError('Unknown quarantine marker')
            else:
                bases = set()
                for path in self._init_stages():
                    name = path.name
                    for suffix in self.INIT_SUFFIXES[1:]:
                        if name.endswith(suffix):
                            name = name[:-len(suffix)]
                            break
                    identifier(name[len('.init-'):])
                    bases.add(name)
                families = []
                for name in sorted(bases):
                    main = self.directory / name
                    self._init_guard_file(main)
                    files = {}
                    target = '.init-abandoned-' + str(uuid.uuid4())
                    for suffix in self.INIT_SUFFIXES:
                        original = self.directory / (name + suffix)
                        destination = self.directory / (target + suffix)
                        self._init_guard_file(destination, required=False)
                        if destination.exists():
                            raise ValueError('Quarantine target exists')
                        self._init_guard_file(original, required=False)
                        if original.exists():
                            files[suffix] = _file_hash(original)
                    families.append({'source': name, 'target': target, 'files': files})
                marker = {'schema': 'cairn-init-quarantine/1', 'families': families}
            families = marker['families']
            if not isinstance(families, list) or len(encode(marker)) > CONTROL_LIMIT:
                raise ValueError('Invalid quarantine marker')
            plans, sources, targets, explained = [], set(), set(), set()
            # Validate and inspect all families before recording/moving any bytes.
            for family in families:
                exact(family, {'source', 'target', 'files'})
                source, target, hashes = family['source'], family['target'], family['files']
                if (not isinstance(source, str) or not isinstance(target, str) or
                        not source.startswith('.init-') or not target.startswith('.init-abandoned-')):
                    raise ValueError('Invalid quarantine names')
                identifier(source[len('.init-'):]); identifier(target[len('.init-abandoned-'):])
                if source in sources or target in targets:
                    raise ValueError('Duplicate quarantine family')
                sources.add(source); targets.add(target)
                if not isinstance(hashes, dict) or '' not in hashes or not set(hashes).issubset(self.INIT_SUFFIXES):
                    raise ValueError('Invalid quarantine family')
                files = {}
                for suffix in self.INIT_SUFFIXES:
                    original = self.directory / (source + suffix)
                    destination = self.directory / (target + suffix)
                    self._init_guard_file(original, required=False)
                    self._init_guard_file(destination, required=False)
                    if suffix not in hashes:
                        if original.exists() or destination.exists():
                            raise ValueError('Unexpected family member')
                        continue
                    sha(hashes[suffix])
                    if original.exists() == destination.exists():
                        raise ValueError('Missing or ambiguous quarantine member')
                    actual = original if original.exists() else destination
                    if _file_hash(actual) != hashes[suffix]:
                        raise ValueError('Quarantine evidence changed')
                    files[suffix] = actual
                    explained.add(original.name)
                    if original.exists():
                        plans.append((original, destination))
                self._inspect_init_family(files)
            if any(p.name not in explained for p in self._init_stages()):
                raise ValueError('Unexplained initialization remnant')
            if not families:
                if pending.exists():
                    raise ValueError('Empty quarantine marker')
                return
            if not pending.exists():
                self._write_new(pending, marker)
                self._sync_init_directory()
        except (ValueError, TypeError, KeyError, StoreError, OSError) as exc:
            raise StoreError('identity_unknown', self.FIRST_SETUP_ERROR, 409) from exc
        for original, destination in plans:
            # The marker permits retry even if power is lost between family moves.
            os.rename(original, destination)
            self._sync_init_directory()
        pending.unlink()
        self._sync_init_directory()

    def initialize(self):
        if (self.directory / 'store-identity.json').exists():
            anchor = self._identity_anchor()
            stages = self._init_stages()
            try:
                if (self.path.exists() or (self.directory / self.INIT_PENDING).exists() or
                        anchor['created_by'] != 'initialize' or len(stages) != 1):
                    raise ValueError('Ambiguous initialization')
                stage = stages[0]
                identifier(stage.name[len('.init-'):])
                if (not stage.is_file() or stage.is_symlink() or stage.stat().st_nlink != 1 or
                        stage.resolve().parent != self.directory.resolve() or
                        getattr(stage.stat(), 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 1024)):
                    raise ValueError('Redirected initialization')
                if any(stage.with_name(stage.name + suffix).exists() for suffix in ('-wal', '-shm', '-journal')):
                    raise ValueError('Incomplete initialization journal')
                conn = self.connect(stage)
                try:
                    state = self.state(conn)
                    from_version = conn.execute('SELECT from_version FROM migrations_v2').fetchone()[0]
                finally:
                    conn.close()
                if ((state['store_id'], state['migration_id']) != (anchor['store_id'], anchor['migration_id']) or
                        from_version != 0 or state['revision'] or state['teammates'] or state['setups'] or state['recovered']):
                    raise ValueError('Initialization identity or history changed')
            except (ValueError, sqlite3.Error, StoreError) as exc:
                raise StoreError('identity_unknown', self.FIRST_SETUP_ERROR, 409) from exc
            os.replace(stage, self.path)
            return
        self._quarantine_unanchored_init()
        stage = self.directory / ('.init-' + str(uuid.uuid4()))
        conn = sqlite3.connect(stage, isolation_level=None)
        try:
            conn.execute('PRAGMA journal_mode=DELETE'); conn.execute('PRAGMA synchronous=FULL')
            conn.execute('PRAGMA recursive_triggers=ON'); conn.execute('BEGIN IMMEDIATE')
            for sql in DDL:
                conn.execute(sql)
            conn.execute(f'PRAGMA application_id={v1.APPLICATION_ID}')
            conn.execute('INSERT INTO meta VALUES(1,?,?)', (str(uuid.uuid4()), str(uuid.uuid4())))
            self._migration_row(conn, None)
            state = self.state(conn)
            conn.execute('COMMIT')
        finally:
            conn.close()
        self._record_identity(state, 'initialize')
        os.replace(stage, self.path)

    def state(self, conn):
        try:
            return self._state(conn)
        except (ValueError, TypeError, KeyError, IndexError, StoreError) as exc:
            if isinstance(exc, StoreError) and exc.code in ('migration_required', 'quota'):
                raise
            raise StoreError('recovery', 'Invalid configuration history. Original bytes retained.', 503) from exc

    def _state(self, conn):
        version = conn.execute('PRAGMA user_version').fetchone()[0]
        if version == 1:
            v1.TeammateStore.state(self, conn)
            raise StoreError('migration_required', 'Preview and confirm migration before saving team setups.', 409)
        if (version != 2 or conn.execute('PRAGMA application_id').fetchone()[0] != v1.APPLICATION_ID or
                _rows(conn, 'PRAGMA quick_check') != [('ok',)]):
            raise ValueError('Unsupported store')
        if dict(_rows(conn, "SELECT name,sql FROM sqlite_master WHERE name NOT LIKE 'sqlite_%'")) != {sql.split()[2]: sql for sql in DDL}:
            raise ValueError('Schema mismatch')
        meta = _rows(conn, 'SELECT store_id,generation FROM meta WHERE singleton=1')
        if len(meta) != 1:
            raise ValueError('Identity mismatch')
        sid, generation = meta[0]; identifier(sid); identifier(generation)
        migrations = _rows(conn, 'SELECT * FROM migrations_v2')
        if len(migrations) != 1:
            raise ValueError('Migration missing')
        m = migrations[0]
        _, mid, old_version, new_version, at, old_gen, migration_gen, bid, bhash, high, ehash, rhash = m
        identifier(mid); identifier(migration_gen); revision(high); sha(ehash); sha(rhash)
        if new_version != 2 or not isinstance(at, str):
            raise ValueError('Migration invalid')
        if old_version == 1:
            identifier(old_gen); identifier(bid); sha(bhash)
        elif old_version != 0 or any(x is not None for x in (old_gen, bid, bhash)) or high:
            raise ValueError('Bootstrap invalid')
        event_rows = _rows(conn, 'SELECT * FROM events ORDER BY seq')
        legacy = [r for r in event_rows if r[0] <= high]
        receipts = _rows(conn, 'SELECT * FROM receipts ORDER BY operation_id')
        if digest(legacy) != ehash or digest(receipts) != rhash or (legacy[-1][0] if legacy else 0) != high:
            raise ValueError('Legacy prefix changed')
        records = {'teammate': {}, 'setup': {}}
        all_events = {}
        for kind, rows in (('teammate', event_rows), ('setup', _rows(conn, 'SELECT * FROM setup_events ORDER BY seq'))):
            for seq, rid, previous, op, stamp, raw, payload_hash in rows:
                revision(seq, True); revision(previous); identifier(rid); identifier(op)
                if not isinstance(stamp, str) or hashlib.sha256(raw.encode('utf-8')).hexdigest() != payload_hash:
                    raise ValueError('Event hash mismatch')
                p = json.loads(raw)
                if kind == 'teammate':
                    exact(p, FIELDS | {'schema_version', 'created_at', 'updated_at'})
                    if type(p['schema_version']) is not int or p['schema_version'] != 1:
                        raise ValueError('Payload version')
                    profile({k: p[k] for k in FIELDS})
                else:
                    exact(p, SETUP_FIELDS | {'schema', 'created_at', 'updated_at'})
                    if p['schema'] != 'cairn-team-setup/1':
                        raise ValueError('Setup version')
                    setup({k: p[k] for k in SETUP_FIELDS})
                old = records[kind].get(rid)
                if (p['id'] != rid or previous != (old['rev'] if old else 0) or
                        p['updated_at'] != stamp or not isinstance(p['created_at'], str) or
                        (old and old['created_at'] != p['created_at'])):
                    raise ValueError('Event chain mismatch')
                records[kind][rid] = {**p, 'rev': seq}
                all_events[kind, seq] = {'id': rid, 'op': op, 'at': stamp, 'payload': p}
        covered, generations, operation_kinds = set(), {}, {}
        for op, request_digest, raw in receipts:
            identifier(op); sha(request_digest)
            result = json.loads(raw)
            exact(result, RESULT_KEYS | ({'items'} if 'items' in result else {'id', 'rev'}))
            identifier(result['generation'])
            if result['operation_id'] != op or result['store_id'] != sid or not isinstance(result['saved_at'], str):
                raise ValueError('Legacy receipt mismatch')
            generations[op] = result['generation']; operation_kinds[op] = 'legacy'
            items = result.get('items', [result])
            if not isinstance(items, list):
                raise ValueError('Legacy items invalid')
            for item in items:
                exact(item, RESULT_KEYS | {'id', 'rev'})
                seq = revision(item['rev'], True)
                if seq > high:
                    raise ValueError('Legacy receipt beyond prefix')
                self._cover(item, 'teammate', op, result['generation'], sid, all_events, covered)
        collection_revision = 0
        for seq, op, kind, gen, request_digest, stamp, raw in _rows(conn, 'SELECT * FROM operations_v2 ORDER BY seq'):
            revision(seq, True); identifier(op); identifier(gen); sha(request_digest)
            if op in generations or kind not in ('teammate_save', 'setup_save', 'collection_import'):
                raise ValueError('Operation reused')
            result = json.loads(raw)
            exact(result, RESULT_KEYS | {'kind', 'revision', 'items'} | ({'id', 'rev'} if kind != 'collection_import' else set()))
            if (result['operation_id'] != op or result['store_id'] != sid or result['generation'] != gen or
                    result['saved_at'] != stamp or result['kind'] != kind or result['revision'] != seq or
                    not isinstance(result['items'], list)):
                raise ValueError('Operation result mismatch')
            if kind != 'collection_import' and len(result['items']) != 1:
                raise ValueError('Save receipt cardinality')
            for item in result['items']:
                exact(item, RESULT_KEYS | {'record_type', 'id', 'rev'})
                record_type = item['record_type']
                if record_type not in records or (kind != 'collection_import' and record_type != kind.removesuffix('_save')):
                    raise ValueError('Wrong result namespace')
                if kind != 'collection_import' and (result['id'], result['rev']) != (item['id'], item['rev']):
                    raise ValueError('Save receipt identity')
                self._cover(item, record_type, op, gen, sid, all_events, covered)
            generations[op] = gen; operation_kinds[op] = kind
            collection_revision = seq
        if covered != set(all_events):
            raise ValueError('Uncovered events')
        origins = {}
        for seq, kind, event_seq, op, osid, ogen, oid, orev in _rows(conn, 'SELECT * FROM origins_v2 ORDER BY seq'):
            revision(seq, True)
            key = (kind, event_seq)
            o = origin({'store_id': osid, 'generation': ogen, 'id': oid, 'rev': orev})
            if key in origins or key not in all_events or all_events[key]['op'] != op or operation_kinds.get(op) != 'collection_import':
                raise ValueError('Origin join mismatch')
            origins[key] = o
        for key, event in all_events.items():
            if (operation_kinds[event['op']] == 'collection_import') != (key in origins):
                raise ValueError('Missing or unexpected import origin')
            if key[0] == 'setup':
                for a in event['payload']['roles'].values():
                    if a['state'] == 'assigned':
                        referenced = all_events.get(('teammate', a['local_rev_at_save']))
                        if referenced is None or referenced['id'] != a['teammate_id']:
                            raise ValueError('Dangling local assignment')
        for kind in records:
            for rid, p in records[kind].items():
                event = all_events[kind, p['rev']]
                p['origin'] = origins.get((kind, p['rev']), _origin(sid, generations[event['op']], rid, p['rev']))
        recovery_generations = []
        for _, stamp, gen, backup_id in _rows(conn, 'SELECT * FROM recoveries ORDER BY seq'):
            if not isinstance(stamp, str):
                raise ValueError('Recovery timestamp')
            identifier(gen); identifier(backup_id); recovery_generations.append(gen)
        if generation != migration_gen and generation not in recovery_generations:
            raise ValueError('Unknown generation')
        result = {'status': 'ready', 'schema_version': 2, 'store_id': sid, 'generation': generation,
                  'revision': collection_revision, 'teammates': list(records['teammate'].values()),
                  'setups': list(records['setup'].values()), 'recovered': generation != migration_gen,
                  'migration_id': mid, 'migration_generation': migration_gen}
        result['quota'] = quota(self._export(result))
        return result

    @staticmethod
    def _cover(item, kind, op, gen, sid, events, covered):
        key = (kind, revision(item['rev'], True))
        e = events.get(key)
        if (key in covered or e is None or (e['id'], e['op'], e['at']) != (item['id'], op, item['saved_at']) or
                item['operation_id'] != op or item['store_id'] != sid or item['generation'] != gen):
            raise ValueError('Receipt coverage mismatch')
        covered.add(key)

    def _v1_state(self, conn):
        state = v1.TeammateStore.state(self, conn)
        generations = {}
        for op, _, raw in _rows(conn, 'SELECT * FROM receipts'):
            generations[op] = json.loads(raw)['generation']
        for p in state['teammates']:
            op = conn.execute('SELECT operation_id FROM events WHERE seq=?', (p['rev'],)).fetchone()[0]
            p['origin'] = _origin(state['store_id'], generations[op], p['id'], p['rev'])
        return {**state, 'setups': [], 'migration_required': True}

    def read(self):
        self.guard()
        if (self.directory / '.recovery-pending').exists():
            raise StoreError('recovery', 'Finish the recorded recovery before reading.', 503)
        if not self.path.exists():
            result = {'status': 'uninitialized', 'schema_version': 2, 'store_id': None, 'generation': None,
                      'revision': 0, 'teammates': [], 'setups': []}
            result['quota'] = quota(self._export(result))
            return result
        with self.lock():
            conn = self.connect()
            try:
                result = self._v1_state(conn) if conn.execute('PRAGMA user_version').fetchone()[0] == 1 else self.state(conn)
            finally:
                conn.close()
        shelf = harnesses(self.harness_reader)
        profiles = {p['id']: p for p in result['teammates']}
        for s in result['setups']:
            s['drift'] = drift(s, profiles, shelf)
        return result

    @staticmethod
    def _export(state):
        return {'schema': 'cairn-config-export/2',
                'teammates': [{'profile': {k: p[k] for k in FIELDS}, 'origin': p['origin']} for p in state['teammates']],
                'setups': [{**{k: s[k] for k in SETUP_FIELDS - {'roles'}}, 'origin': s['origin'],
                            'roles': {key: {k: a[k] for k in ASSIGNMENT_FIELDS - {'local_rev_at_save'}}
                                      for key, a in s['roles'].items()}} for s in state['setups']]}

    def export(self):
        result = self._export(self.read()); document(result)
        return result

    def _mutate(self, request, kind, apply):
        identifier(request['operation_id']); revision(request['expected_revision'])
        raw = encode(request)
        bound = IMPORT_LIMIT if kind == 'collection_import' else CONTROL_LIMIT
        if len(raw) > bound:
            raise StoreError('size', 'Request exceeds its documented size limit.', 413)
        with self.lock(create=True):
            if (self.directory / '.recovery-pending').exists():
                raise StoreError('recovery', 'Recovery must finish before saving.', 503)
            if not self.path.exists():
                if request['store_id'] is not None or request['generation'] is not None or request['expected_revision'] != 0:
                    raise StoreError('conflict', 'Store disappeared. Reload before saving.', 409)
                self.initialize()
            conn = self.connect(writable=True)
            try:
                conn.execute('BEGIN IMMEDIATE'); state = self.state(conn)
                legacy = conn.execute('SELECT digest,result FROM receipts WHERE operation_id=?', (request['operation_id'],)).fetchone()
                existing = conn.execute('SELECT kind,generation,request_sha256,result FROM operations_v2 WHERE operation_id=?', (request['operation_id'],)).fetchone()
                if legacy:
                    raise StoreError('operation_reused', 'Operation ID belongs to legacy history. Reload.', 409)
                if existing:
                    if existing[0] != kind or existing[2] != hashlib.sha256(raw).hexdigest():
                        raise StoreError('operation_reused', 'Operation ID already used with different content.', 409)
                    if existing[1] != state['generation']:
                        raise StoreError('conflict', 'Receipt predates recovery.', 409, state)
                    result = json.loads(existing[3])
                else:
                    # First-save requests may have observed an absent store; CAS still arbitrates races.
                    bootstrap = conn.execute('SELECT from_version FROM migrations_v2').fetchone()[0] == 0
                    empty = (request['store_id'] is None and request['generation'] is None and bootstrap and
                             state['revision'] == 0 and not state['teammates'] and not state['setups'] and not state['recovered'])
                    if not empty and (request['store_id'], request['generation']) != (state['store_id'], state['generation']):
                        raise StoreError('conflict', 'Store changed or recovered. Reload.', 409, state)
                    if request['expected_revision'] != state['revision']:
                        raise StoreError('conflict', 'Saved collection changed. Your draft is retained.', 409, state)
                    items = apply(conn, state)
                    stamp = now()
                    next_seq = conn.execute("SELECT seq FROM sqlite_sequence WHERE name='operations_v2'").fetchone()
                    next_seq = (next_seq[0] if next_seq else 0) + 1; revision(next_seq, True)
                    result = {'operation_id': request['operation_id'], 'store_id': state['store_id'],
                              'generation': state['generation'], 'saved_at': stamp, 'kind': kind,
                              'revision': next_seq, 'items': items}
                    if kind != 'collection_import':
                        result.update(id=items[0]['id'], rev=items[0]['rev'])
                    conn.execute('INSERT INTO operations_v2(operation_id,kind,generation,request_sha256,at,result) VALUES(?,?,?,?,?,?)',
                                 (request['operation_id'], kind, state['generation'], hashlib.sha256(raw).hexdigest(), stamp, encode(result).decode()))
                    self.state(conn)
                conn.execute('COMMIT')
                return result
            finally:
                if conn.in_transaction:
                    conn.execute('ROLLBACK')
                conn.close()

    def _append(self, conn, state, kind, p, previous, op, provenance=None):
        if kind == 'teammate':
            receipt = v1.TeammateStore.append(self, conn, state, p, previous, op)
        else:
            stamp = now(); old = next((x for x in state['setups'] if x['id'] == p['id']), None)
            payload = {**p, 'schema': 'cairn-team-setup/1', 'created_at': old['created_at'] if old else stamp, 'updated_at': stamp}
            raw = encode(payload)
            cursor = conn.execute('INSERT INTO setup_events(setup_id,previous,operation_id,at,payload,payload_sha256) VALUES(?,?,?,?,?,?)',
                                  (p['id'], previous, op, stamp, raw.decode(), hashlib.sha256(raw).hexdigest()))
            receipt = {'id': p['id'], 'rev': cursor.lastrowid, 'operation_id': op, 'saved_at': stamp,
                       'store_id': state['store_id'], 'generation': state['generation']}
        receipt['record_type'] = kind
        if provenance:
            origin(provenance)
            conn.execute('INSERT INTO origins_v2(record_type,event_seq,operation_id,origin_store_id,origin_generation,origin_record_id,origin_rev) VALUES(?,?,?,?,?,?,?)',
                         (kind, receipt['rev'], op, provenance['store_id'], provenance['generation'], provenance['id'], provenance['rev']))
        return receipt

    def save(self, request):
        exact(request, REQUEST_KEYS | {'expected_rev', 'profile'})
        p = profile(request['profile']); revision(request['expected_rev'])
        def apply(conn, state):
            old = next((x for x in state['teammates'] if x['id'] == p['id']), None)
            if request['expected_rev'] != (old['rev'] if old else 0):
                raise StoreError('conflict', 'Teammate changed elsewhere.', 409, state)
            return [self._append(conn, state, 'teammate', p, request['expected_rev'], request['operation_id'])]
        return self._mutate(request, 'teammate_save', apply)

    def save_setup(self, request):
        exact(request, REQUEST_KEYS | {'expected_rev', 'setup'}); revision(request['expected_rev'])
        exact(request['setup'], SETUP_FIELDS)
        p = copy.deepcopy(request['setup'])
        # Validate the full input shape before opening or initializing any store.
        # Null derived values are allowed only on an assigned local-save input.
        checked = copy.deepcopy(p)
        if not isinstance(checked['roles'], dict):
            raise StoreError('invalid', 'Roles must be an object.')
        for a in checked['roles'].values():
            exact(a, ASSIGNMENT_FIELDS)
            if a['state'] == 'assigned':
                identifier(a['teammate_id']); revision(a['local_rev_at_save'], True)
                if a['content_digest_at_save'] is None:
                    a['content_digest_at_save'] = '0' * 64
                if a['origin'] is None:
                    a['origin'] = _origin('00000000-0000-0000-0000-000000000000',
                                          '00000000-0000-0000-0000-000000000000', a['teammate_id'], a['local_rev_at_save'])
        setup(checked)
        def apply(conn, state):
            old = next((x for x in state['setups'] if x['id'] == p['id']), None)
            if request['expected_rev'] != (old['rev'] if old else 0):
                raise StoreError('conflict', 'Setup changed elsewhere.', 409, state)
            shelf = harnesses(self.harness_reader); h = shelf.get(p['harness']['id'])
            if h is None or {k: h[k] for k in ('id', 'raw_manifest_sha256', 'roles_digest')} != p['harness'] or set(p['roles']) != h['role_keys']:
                raise StoreError('harness_changed', 'Select and confirm the current valid harness and its roles.', 409)
            profiles = {x['id']: x for x in state['teammates']}
            for a in p['roles'].values():
                exact(a, ASSIGNMENT_FIELDS)
                if a['state'] == 'assigned':
                    target = profiles.get(a['teammate_id'])
                    if target is None or revision(a['local_rev_at_save'], True) != target['rev']:
                        raise StoreError('conflict', 'An assigned teammate changed. Review current profiles.', 409, state)
                    a['content_digest_at_save'] = content_digest(target); a['origin'] = copy.deepcopy(target['origin'])
            for key, a in p['roles'].items():
                if a['state'] == 'unresolved' and (old is None or old['roles'].get(key) != a):
                    raise StoreError('invalid', 'Unresolved links may only be retained from an imported setup.')
            setup(p)
            return [self._append(conn, state, 'setup', p, request['expected_rev'], request['operation_id'])]
        return self._mutate(request, 'setup_save', apply)

    @staticmethod
    def _keep_allowed(kind, imported, existing):
        if existing is None:
            return False
        if kind == 'teammates':
            return imported == {'profile': {k: existing[k] for k in FIELDS}, 'origin': existing['origin']}
        return imported == {**{k: existing[k] for k in SETUP_FIELDS - {'roles'}}, 'origin': existing['origin'],
                            'roles': {key: {k: a[k] for k in ASSIGNMENT_FIELDS - {'local_rev_at_save'}}
                                      for key, a in existing['roles'].items()}}

    def _import_choices(self, doc, state, choices=None):
        """Resolve by source key, never by JSON object iteration position."""
        current = {kind: {x['id']: x for x in state[kind]} for kind in ('teammates', 'setups')}
        if choices is None:
            choices = {kind: {(row['profile']['id'] if kind == 'teammates' else row['id']):
                              'keep' if self._keep_allowed(kind, row, current[kind].get(row['profile']['id'] if kind == 'teammates' else row['id'])) else 'skip'
                              for row in doc[kind]} for kind in current}
        exact(choices, {'teammates', 'setups'})
        mappings = {}
        for kind in current:
            rows = {x['profile']['id'] if kind == 'teammates' else x['id']: x for x in doc[kind]}
            exact(choices[kind], rows)
            mappings[kind] = {}
            for rid, action in choices[kind].items():
                if action not in ('skip', 'replace', 'keep'):
                    identifier(action)
                target = rid if action in ('skip', 'replace', 'keep') else action
                if action == 'keep' and not self._keep_allowed(kind, rows[rid], current[kind].get(rid)):
                    raise StoreError('conflict', 'Keep requires the same current content and source identity. Recheck choices.', 409, state)
                if action not in ('skip', 'replace', 'keep') and target in current[kind]:
                    raise StoreError('conflict', 'Import-as-new target already exists.', 409, state)
                mappings[kind][rid] = target
            if len(set(mappings[kind].values())) != len(mappings[kind]):
                raise StoreError('invalid', 'Import targets must be unique within each record type.')
        return copy.deepcopy(choices), mappings

    @staticmethod
    def _mapped_setup(imported, target, choices, mappings, current):
        p = {k: copy.deepcopy(imported[k]) for k in SETUP_FIELDS}; p['id'] = target
        for a in p['roles'].values():
            a['local_rev_at_save'] = None
            if a['state'] == 'assigned':
                source_id = a['teammate_id']
                mapped = mappings['teammates'].get(source_id) if choices['teammates'].get(source_id) != 'skip' else None
                teammate = current.get(mapped)
                if teammate is None:
                    a['state'] = 'unresolved'; a['teammate_id'] = None
                else:
                    a['teammate_id'] = mapped; a['local_rev_at_save'] = teammate['rev']
        setup(p)
        return p

    def preview_import(self, value, choices=None):
        doc = document(value); state = self.read()
        if state.get('migration_required'):
            raise StoreError('migration_required', 'Migrate the existing store before importing.', 409)
        choices, mappings = self._import_choices(doc, state, choices)
        shelf = harnesses(self.harness_reader)
        incoming = {x['id']: copy.deepcopy(x) for x in state['teammates']}
        for item in doc['teammates']:
            p = item['profile']; action = choices['teammates'][p['id']]
            if action not in ('skip', 'keep'):
                target = mappings['teammates'][p['id']]
                # Preview uses no speculative event sequence in its response.
                incoming[target] = {**p, 'id': target, 'rev': 1, 'origin': item['origin']}
        items = []
        for kind, rows in (('teammate', doc['teammates']), ('setup', doc['setups'])):
            current = {x['id']: x for x in state['teammates' if kind == 'teammate' else 'setups']}
            for row in rows:
                p = row['profile'] if kind == 'teammate' else row
                old = current.get(p['id'])
                same = old and ({k: old[k] for k in FIELDS} == p if kind == 'teammate' else
                                {k: old[k] for k in SETUP_FIELDS - {'roles'}} == {k: p[k] for k in SETUP_FIELDS - {'roles'}} and
                                {key: {k: a[k] for k in ASSIGNMENT_FIELDS - {'local_rev_at_save'}} for key, a in old['roles'].items()} == p['roles'])
                item = {'record_type': kind, 'id': p['id'], 'name': p['name'],
                        'status': 'new' if old is None else 'same' if same else 'conflict',
                        'keep_allowed': self._keep_allowed('teammates' if kind == 'teammate' else 'setups', row, old),
                        'choice': choices['teammates' if kind == 'teammate' else 'setups'][p['id']]}
                if kind == 'setup':
                    action = choices['setups'][p['id']]
                    mapped = (None if action == 'skip' else old if action == 'keep' else
                              self._mapped_setup(p, mappings['setups'][p['id']], choices, mappings, incoming))
                    item['dependencies'] = drift(mapped, incoming, shelf) if mapped else None
                    item['mapped_roles'] = ({key: {k: a[k] for k in ASSIGNMENT_FIELDS - {'local_rev_at_save'}}
                                            for key, a in mapped['roles'].items()} if mapped else None)
                items.append(item)
        return {'digest': digest(doc), 'state': state, 'items': items, 'choices': choices,
                'requires_acceptance': any(self._has_drift(i.get('dependencies')) for i in items)}

    @staticmethod
    def _has_drift(value):
        return bool(value and (value['harness'] != 'unchanged' or any(x not in ('unchanged', 'unassigned') for x in value['roles'].values())))

    def import_apply(self, request):
        exact(request, REQUEST_KEYS | {'document', 'choices', 'accept_drift'})
        if type(request['accept_drift']) is not bool:
            raise StoreError('invalid', 'Explicit dependency acceptance must be a boolean.')
        doc = document(request['document'])
        control = {k: v for k, v in request.items() if k != 'document'}
        if len(encode(control)) > CONTROL_LIMIT:
            raise StoreError('size', 'Import controls exceed 64 KiB.', 413)
        def apply(conn, state):
            choices, mappings = self._import_choices(doc, state, request['choices'])
            working = copy.deepcopy(state)
            current = {p['id']: p for p in working['teammates']}
            results = []
            for item in doc['teammates']:
                p = item['profile']; action = request['choices']['teammates'][p['id']]
                target = mappings['teammates'][p['id']]
                if action in ('skip', 'keep'):
                    continue
                if action != 'replace' and target in current:
                    raise StoreError('conflict', 'Import-as-new teammate already exists.', 409, state)
                p = {**p, 'id': target}; old = current.get(target)
                r = self._append(conn, state, 'teammate', p, old['rev'] if old else 0, request['operation_id'], item['origin'])
                results.append(r)
                current[target] = {**p, 'rev': r['rev'], 'origin': copy.deepcopy(item['origin'])}
            shelf = harnesses(self.harness_reader)
            current_setups = {s['id']: s for s in state['setups']}
            for imported in doc['setups']:
                action = request['choices']['setups'][imported['id']]
                if action == 'skip':
                    continue
                target = mappings['setups'][imported['id']]
                if action not in ('replace', 'keep') and target in current_setups:
                    raise StoreError('conflict', 'Import-as-new setup already exists.', 409, state)
                p = (current_setups[target] if action == 'keep' else
                     self._mapped_setup(imported, target, choices, mappings, current))
                observed = drift(p, current, shelf)
                if self._has_drift(observed) and not request['accept_drift']:
                    raise StoreError('dependencies', 'Preview and explicitly accept changed or unresolved dependencies.', 409)
                if action == 'keep':
                    continue
                old = current_setups.get(target)
                results.append(self._append(conn, state, 'setup', p, old['rev'] if old else 0,
                                            request['operation_id'], imported['origin']))
            return results
        return self._mutate(request, 'collection_import', apply)

    def export_profiles(self):
        """Profile-only portable export, including verified event provenance."""
        result = self.export(); result['setups'] = []
        return result

    def preview_profile_import(self, value, choices=None):
        doc = document(value)
        if doc['setups']:
            raise StoreError('invalid', 'Use collection import for a document containing setups.')
        return self.preview_import(doc, choices)

    def import_profiles_apply(self, request):
        doc = document(request.get('document'))
        if doc['setups']:
            raise StoreError('invalid', 'Use collection import for a document containing setups.')
        return self.import_apply(request)

    def migration_preview(self):
        self.guard()
        if not self.path.exists():
            raise StoreError('missing', 'No existing store needs migration.', 404)
        with self.lock():
            self._not_recovering()
            conn = self.connect()
            try:
                if conn.execute('PRAGMA user_version').fetchone()[0] == 2:
                    state = self.state(conn)
                    return {'status': 'already_migrated', 'migration_id': state['migration_id'],
                            'store_id': state['store_id'], 'generation': state['generation']}
                state = self._v1_state(conn)
                budget = quota(self._export(state))
            finally:
                conn.close()
            return {'status': 'migration_preview', 'source_digest': _file_hash(self.path),
                    'store_id': state['store_id'], 'generation': state['generation'], 'quota': budget}

    def _not_recovering(self):
        if (self.directory / '.recovery-pending').exists():
            raise StoreError('recovery', 'Finish the recorded recovery first.', 503)

    def _backup_locked(self, conn, validator):
        target = self.backup_path(str(uuid.uuid4())); target.parent.mkdir(exist_ok=True)
        dest = sqlite3.connect(target, isolation_level=None)
        try:
            conn.backup(dest)
            if _rows(dest, 'PRAGMA integrity_check') != [('ok',)]:
                raise StoreError('backup', 'Backup failed integrity checking.', 503)
            validator(dest)
        finally:
            dest.close()
        with target.open('r+b') as handle:
            os.fsync(handle.fileno())
        return target

    def migrate(self, request):
        exact(request, {'source_digest', 'store_id', 'generation', 'confirm'})
        sha(request['source_digest']); identifier(request['store_id']); identifier(request['generation'])
        if request['confirm'] is not True:
            raise StoreError('invalid', 'Migration requires explicit confirmation.')
        with self.lock():
            self._not_recovering()
            conn = self.connect(writable=True)
            try:
                if conn.execute('PRAGMA user_version').fetchone()[0] == 2:
                    state = self.state(conn)
                    m = conn.execute('SELECT previous_generation,backup_id,backup_sha256 FROM migrations_v2').fetchone()
                    if state['store_id'] == request['store_id'] and m[0] == request['generation']:
                        backup = self.backup_path(m[1])
                        if _file_hash(backup) == m[2]:
                            # Match the original primary bytes using a separately retained preview hash.
                            receipt = self.directory / ('migration-' + state['migration_id'] + '.json')
                            if receipt.exists() and json.loads(receipt.read_bytes()).get('source_digest') == request['source_digest']:
                                return {'status': 'migrated', 'migration_id': state['migration_id'],
                                        'store_id': state['store_id'], 'generation': state['generation'], 'backup_id': m[1]}
                    raise StoreError('conflict', 'Store already migrated with a different preview.', 409)
                state = self._v1_state(conn); quota(self._export(state))
                if ((state['store_id'], state['generation']) != (request['store_id'], request['generation']) or
                        _file_hash(self.path) != request['source_digest']):
                    raise StoreError('conflict', 'Migration source changed. Preview again.', 409)
                if (self.directory / 'store-identity.json').exists():
                    raise StoreError('identity_conflict', self.IDENTITY_ERRORS['identity_conflict'], 503)
                target = self._backup_locked(conn, lambda c: v1.TeammateStore.state(self, c))
                conn.execute('BEGIN IMMEDIATE')
                state = self._v1_state(conn)
                for sql in ADDITIONS:
                    conn.execute(sql)
                self._migration_row(conn, state['generation'], target.stem, _file_hash(target))
                result = self.state(conn)
                self._record_identity(result, 'migrate')
                # Precommit descriptive receipt permits identical-response reconciliation after a crash.
                receipt_path = self.directory / ('migration-' + result['migration_id'] + '.json')
                self._write_new(receipt_path, {'source_digest': request['source_digest'], 'migration_id': result['migration_id'],
                                               'backup_id': target.stem, 'backup_sha256': _file_hash(target)})
                conn.execute('COMMIT')
                self.state(conn)
                return {'status': 'migrated', 'migration_id': result['migration_id'], 'store_id': result['store_id'],
                        'generation': result['generation'], 'backup_id': target.stem}
            finally:
                if conn.in_transaction:
                    conn.execute('ROLLBACK')
                conn.close()

    @staticmethod
    def _write_new(path, value):
        with path.open('xb') as handle:
            handle.write(encode(value)); handle.flush(); os.fsync(handle.fileno())

    def downgrade_preview(self):
        with self.lock():
            self._not_recovering()
            conn = self.connect()
            try:
                state = self.state(conn)
                m = conn.execute('SELECT from_version,generation,backup_id,backup_sha256 FROM migrations_v2').fetchone()
                if m[0] != 1 or state['generation'] != m[1] or state['revision'] != 0:
                    raise StoreError('downgrade', 'This store is not eligible for v1 downgrade.', 409)
                path = self.backup_path(m[2])
                if _file_hash(path) != m[3]:
                    raise StoreError('backup', 'Migration backup changed or is missing.', 503)
                backup = self.connect(path)
                try:
                    old = v1.TeammateStore.state(self, backup)
                    if old['store_id'] != state['store_id']:
                        raise StoreError('backup', 'Backup identity does not match.', 503)
                finally:
                    backup.close()
                return {'backup_id': m[2], 'backup_digest': m[3], 'primary_digest': _file_hash(self.path),
                        'state': old, **self._identity_check(old, enforce=False)}
            finally:
                conn.close()

    def downgrade(self, request):
        return self._restore(request, downgrade=True)

    def recover(self, request):
        return self._restore(request, downgrade=False)

    def _restore(self, request, downgrade=False):
        exact(request, {'backup_id', 'backup_digest', 'primary_digest', 'confirm'})
        identifier(request['backup_id']); sha(request['backup_digest'])
        if request['primary_digest'] is not None:
            sha(request['primary_digest'])
        if request['confirm'] is not True:
            raise StoreError('invalid', 'Recovery requires explicit confirmation.')
        with self.lock():
            marker_path = self.directory / '.recovery-pending'
            if marker_path.exists():
                return self._resume_restore(json.loads(marker_path.read_bytes()), request, downgrade)
            source = self.backup_path(request['backup_id'])
            if _file_hash(source) != request['backup_digest'] or _file_hash(self.path) != request['primary_digest']:
                raise StoreError('conflict', 'Recovery inputs changed. Preview again.', 409)
            if downgrade:
                c = self.connect()
                try:
                    state = self.state(c)
                    m = c.execute('SELECT from_version,generation,backup_id,backup_sha256 FROM migrations_v2').fetchone()
                    if m != (1, state['generation'], request['backup_id'], request['backup_digest']) or state['revision']:
                        raise StoreError('downgrade', 'V1 downgrade is no longer eligible.', 409)
                finally:
                    c.close()
            src = self.connect(source)
            try:
                source_state = v1.TeammateStore.state(self, src) if downgrade else self.state(src)
                identity = self._identity_check(source_state)['identity']
            finally:
                src.close()
            # No restore stage is created before the identity guard succeeds.
            stage = self.directory / ('.restore-' + str(uuid.uuid4()))
            src = self.connect(source); dest = sqlite3.connect(stage, isolation_level=None)
            try:
                src.backup(dest)
                generation = str(uuid.uuid4())
                dest.execute('PRAGMA synchronous=FULL'); dest.execute('PRAGMA recursive_triggers=ON')
                dest.execute('BEGIN IMMEDIATE')
                dest.execute('UPDATE meta SET generation=?', (generation,))
                dest.execute('INSERT INTO recoveries(at,generation,backup_id) VALUES(?,?,?)', (now(), generation, source.stem))
                dest.execute('COMMIT')
                (v1.TeammateStore.state(self, dest) if downgrade else self.state(dest))
                if _rows(dest, 'PRAGMA integrity_check') != [('ok',)]:
                    raise StoreError('recovery', 'Staged recovery failed verification.', 503)
            finally:
                src.close(); dest.close()
            with stage.open('r+b') as handle:
                os.fsync(handle.fileno())
            preserved = 'preserved-' + str(uuid.uuid4())
            sidecars = {}
            for suffix in ('-wal', '-shm', '-journal'):
                sidecars[suffix] = _file_hash(self.path.with_name(self.path.name + suffix))
            marker = {'operation_id': str(uuid.uuid4()), 'mode': 'downgrade' if downgrade else 'recover',
                      'backup_id': request['backup_id'], 'backup_digest': request['backup_digest'],
                      'primary_digest': request['primary_digest'], 'source_version': 1 if downgrade else 2,
                      'stage': stage.name, 'stage_digest': _file_hash(stage), 'preserved': preserved,
                      'generation': generation, 'store_id': source_state['store_id'], 'sidecars': sidecars,
                      'identity_source': identity['source'], 'expected_store_id': identity['store_id']}
            self._write_new(marker_path, marker)
            return self._resume_restore(marker, request, downgrade)

    def _validate_restore_marker(self, marker):
        exact(marker, {'operation_id', 'mode', 'backup_id', 'backup_digest', 'primary_digest', 'source_version',
                       'stage', 'stage_digest', 'preserved', 'generation', 'store_id', 'sidecars',
                       'identity_source', 'expected_store_id'})
        for key in ('operation_id', 'backup_id', 'generation', 'store_id'):
            identifier(marker[key])
        identifier(marker['expected_store_id'])
        if (marker['identity_source'] not in ('primary', 'anchor') or
                marker['expected_store_id'] != marker['store_id']):
            raise StoreError('identity_conflict', self.IDENTITY_ERRORS['identity_conflict'], 503)
        sha(marker['stage_digest']); sha(marker['backup_digest'])
        if marker['primary_digest'] is not None:
            sha(marker['primary_digest'])
        if marker['mode'] not in ('recover', 'downgrade') or marker['source_version'] != (1 if marker['mode'] == 'downgrade' else 2):
            raise StoreError('recovery', 'Invalid recorded recovery mode.', 503)

    def _restore_paths(self, marker):
        paths = {}
        for key, prefix in (('stage', '.restore-'), ('preserved', 'preserved-')):
            name = marker[key]
            if not isinstance(name, str) or not name.startswith(prefix):
                raise StoreError('path', 'Recovery path is invalid.')
            identifier(name[len(prefix):]); path = self.directory / name
            if path.is_symlink() or path.resolve().parent != self.directory.resolve() or (path.exists() and path.stat().st_nlink != 1):
                raise StoreError('path', 'Recovery path is redirected.')
            paths[key] = path
        return paths

    def _resume_restore(self, marker, request, downgrade):
        self._validate_restore_marker(marker)
        if (marker['mode'] != ('downgrade' if downgrade else 'recover') or marker['source_version'] != (1 if downgrade else 2) or
                any(marker[k] != request[k] for k in ('backup_id', 'backup_digest', 'primary_digest'))):
            raise StoreError('recovery', 'Resume only the recorded recovery operation.', 503)
        paths = self._restore_paths(marker)
        if _file_hash(self.backup_path(marker['backup_id'])) != marker['backup_digest']:
            raise StoreError('recovery', 'Recovery backup changed.', 503)
        stage, preserved = paths['stage'], paths['preserved']
        source = self.connect(self.backup_path(marker['backup_id']))
        try:
            backup_state = v1.TeammateStore.state(self, source) if downgrade else self.state(source)
        finally:
            source.close()
        if backup_state['store_id'] != marker['expected_store_id']:
            raise StoreError('identity_conflict', self.IDENTITY_ERRORS['identity_conflict'], 503)
        # When a move was interrupted, the preserved original is the identity
        # source, not the staged/new primary that came from the chosen backup.
        original = preserved if preserved.exists() else self.path
        identity = self._identity_check(backup_state, primary=original)['identity']
        if identity['source'] != marker['identity_source']:
            raise StoreError('identity_conflict', self.IDENTITY_ERRORS['identity_conflict'], 503)
        # A crash after publication is recognized only by the exact staged bytes.
        published = not stage.exists() and _file_hash(self.path) == marker['stage_digest']
        if not published:
            if _file_hash(stage) != marker['stage_digest']:
                raise StoreError('recovery', 'Staged recovery changed or disappeared.', 503)
            staged = self.connect(stage)
            try:
                staged_state = v1.TeammateStore.state(self, staged) if downgrade else self.state(staged)
                if (staged_state['store_id'], staged_state['generation']) != (marker['expected_store_id'], marker['generation']):
                    raise StoreError('identity_conflict', self.IDENTITY_ERRORS['identity_conflict'], 503)
            finally:
                staged.close()
            primary_hash, preserved_hash = _file_hash(self.path), _file_hash(preserved)
            if marker['primary_digest'] is not None:
                if primary_hash == marker['primary_digest'] and preserved_hash is None:
                    os.replace(self.path, preserved)
                elif primary_hash is not None or preserved_hash != marker['primary_digest']:
                    raise StoreError('recovery', 'Ambiguous primary/preserved recovery state.', 503)
            elif primary_hash is not None or preserved_hash is not None:
                raise StoreError('recovery', 'Unexpected recovery primary.', 503)
            exact(marker['sidecars'], {'-wal', '-shm', '-journal'})
            for suffix, wanted in marker['sidecars'].items():
                src = self.path.with_name(self.path.name + suffix)
                dst = preserved.with_name(preserved.name + suffix)
                if dst.is_symlink() or (dst.exists() and dst.stat().st_nlink != 1):
                    raise StoreError('path', 'Preserved sidecar is redirected.')
                sh, dh = _file_hash(src), _file_hash(dst)
                if wanted is None:
                    if sh is not None or dh is not None:
                        raise StoreError('recovery', 'Unexpected recovery sidecar.', 503)
                elif sh == wanted and dh is None:
                    os.replace(src, dst)
                elif sh is not None or dh != wanted:
                    raise StoreError('recovery', 'Ambiguous recovery sidecar.', 503)
            os.replace(stage, self.path)
        # Publication is not enough: the preserved source must still be intact
        # on both initial completion and an after-publication resume.
        if _file_hash(preserved) != marker['primary_digest']:
            raise StoreError('recovery', 'Preserved primary changed or disappeared.', 503)
        exact(marker['sidecars'], {'-wal', '-shm', '-journal'})
        for suffix, wanted in marker['sidecars'].items():
            if wanted is not None:
                sha(wanted)
            src = self.path.with_name(self.path.name + suffix)
            dst = preserved.with_name(preserved.name + suffix)
            if dst.is_symlink() or (dst.exists() and dst.stat().st_nlink != 1):
                raise StoreError('path', 'Preserved sidecar is redirected.')
            if src.exists() or _file_hash(dst) != wanted:
                raise StoreError('recovery', 'Published recovery has unexpected sidecar state.', 503)
        conn = self.connect()
        try:
            state = v1.TeammateStore.state(self, conn) if downgrade else self.state(conn)
            if (state['generation'], state['store_id']) != (marker['generation'], marker['store_id']):
                raise StoreError('recovery', 'Published recovery identity changed.', 503)
        finally:
            conn.close()
        (self.directory / '.recovery-pending').unlink()
        return {'status': 'downgraded' if downgrade else 'recovered', 'generation': marker['generation'],
                'preserved': marker['preserved'], 'store_id': marker['expected_store_id'],
                'identity_source': marker['identity_source']}
