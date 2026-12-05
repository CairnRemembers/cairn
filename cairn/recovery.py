"""Bounded logical recovery for an exactly recognized Cairn schema.

Archives contain typed data, never executable SQL. No default vault path,
schema repair, overwrite, migration-on-restore, or publication fallback.
"""
from __future__ import annotations

import base64
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import struct
import tempfile
import shutil
from contextlib import contextmanager
from dataclasses import dataclass

from .vault import SCHEMA, _migrate_connection


class RecoveryError(ValueError):
    """Input cannot be recovered under this format's lossless contract."""


@dataclass(frozen=True)
class RecoveryLimits:
    max_bytes: int
    max_record_bytes: int
    max_rows: int
    max_cell_bytes: int

    def __post_init__(self):
        for value in vars(self).values():
            if type(value) is not int or value <= 0:
                raise RecoveryError("Recovery limits must be positive integers")


@dataclass(frozen=True)
class RecoveryReceipt:
    path: Path
    schema_id: str
    sha256: str
    rows: int
    bytes: int


def _quote(name):
    return '"' + name.replace('"', '""') + '"'


def _json(value):
    return (json.dumps(value, ensure_ascii=True, separators=(',', ':'),
                       allow_nan=False) + '\n').encode('ascii')


def _inventory(conn):
    # Include internal autoindexes and sqlite_sequence; never discard objects.
    return [list(row) for row in conn.execute(
        'SELECT type,name,tbl_name,sql FROM sqlite_schema ORDER BY type,name')]


def _template(places=False):
    conn = sqlite3.connect(':memory:')
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(SCHEMA)
        _migrate_connection(conn)
        if places:
            # Exact optional schema from edges.compute_atlas; fixed v1 variant.
            conn.execute('CREATE TABLE IF NOT EXISTS places '
                         '(seed TEXT PRIMARY KEY, born_seq INTEGER, created_at TEXT)')
        conn.row_factory = None
        inventory = _inventory(conn)
        specs = []
        for kind, name, _, sql in inventory:
            if kind != 'table':
                continue
            columns = [tuple(row) for row in conn.execute(
                'PRAGMA table_xinfo(' + _quote(name) + ')')]
            # All known schemas must have ordinary stored columns.
            if any(row[6] for row in columns):
                raise RecoveryError('Unsupported generated/hidden column')
            without_rowid = bool(re.search(r'\bWITHOUT\s+ROWID\b', sql, re.I))
            pks = [row for row in columns if row[5]]
            alias = (pks[0][1] if not without_rowid and len(pks) == 1
                     and pks[0][2].upper() == 'INTEGER' else None)
            names = [row[1] for row in columns]
            specs.append({'name': name, 'columns': names,
                          'rowid': not without_rowid and alias is None,
                          'key': [alias] if alias else
                          [row[1] for row in sorted(pks, key=lambda r: r[5])]})
        specs.sort(key=lambda s: (s['name'] == 'sqlite_sequence', s['name']))
        schema_id = hashlib.sha256(_json(inventory)).hexdigest()
        return conn, inventory, specs, schema_id
    except BaseException:
        conn.close()
        raise


def _int(value):
    if (type(value) is not str or
            not re.fullmatch(r'0|-?[1-9][0-9]{0,18}', value)):
        raise RecoveryError('Invalid canonical integer')
    number = int(value)
    if not -(2**63) <= number < 2**63:
        raise RecoveryError('Integer outside SQLite range')
    return number


def _encode(kind, value, limits):
    if isinstance(kind, bytes):
        kind = kind.decode('ascii')
    if kind == 'null':
        return ['null']
    if kind == 'integer':
        return ['integer', str(value)]
    if kind == 'real':
        if math.isnan(value):
            raise RecoveryError('NaN cannot be stored losslessly')
        return ['real', struct.pack('>d', value).hex()]
    if kind not in ('text', 'blob'):
        raise RecoveryError('Unsupported storage class')
    raw = value.encode('utf-8') if isinstance(value, str) else bytes(value)
    if len(raw) > limits.max_cell_bytes:
        raise RecoveryError('Cell limit exceeded')
    if kind == 'text':
        raw.decode('utf-8', errors='strict')
    return [kind, base64.b64encode(raw).decode('ascii')]


def _decode(cell, limits):
    if type(cell) is not list or not cell or type(cell[0]) is not str:
        raise RecoveryError('Malformed cell')
    if cell == ['null']:
        return None
    if len(cell) != 2 or type(cell[1]) is not str:
        raise RecoveryError('Malformed cell payload')
    kind, payload = cell
    if kind == 'integer':
        return _int(payload)
    if kind == 'real':
        if not re.fullmatch('[0-9a-f]{16}', payload):
            raise RecoveryError('Malformed binary64')
        value = struct.unpack('>d', bytes.fromhex(payload))[0]
        if math.isnan(value):
            raise RecoveryError('NaN is unsupported')
        return value
    if kind not in ('text', 'blob'):
        raise RecoveryError('Unknown cell type')
    if len(payload) > 4 * ((limits.max_cell_bytes + 2) // 3):
        raise RecoveryError('Cell limit exceeded')
    try:
        raw = base64.b64decode(payload, validate=True)
        if (len(raw) > limits.max_cell_bytes or
                base64.b64encode(raw).decode('ascii') != payload):
            raise RecoveryError('Noncanonical/oversized base64')
        return raw.decode('utf-8') if kind == 'text' else raw
    except (ValueError, UnicodeError) as exc:
        raise RecoveryError('Invalid cell encoding') from exc


def _select(spec):
    parts = ['rowid'] if spec['rowid'] else []
    for col in spec['columns']:
        name = _quote(col)
        parts.extend(['typeof(' + name + ')', name])
    return 'SELECT ' + ','.join(parts) + ' FROM ' + _quote(spec['name'])


def _record(row, spec, limits):
    offset = int(spec['rowid'])
    return {'rowid': str(row[0]) if offset else None,
            'values': [_encode(row[i], row[i + 1], limits)
                       for i in range(offset, len(row), 2)]}


def _records(conn, spec, limits):
    order = ['rowid'] if spec['rowid'] else spec['key']
    if not order:
        raise RecoveryError('Table has no supported stable identity')
    sql = _select(spec) + ' ORDER BY ' + ','.join(map(_quote, order))
    for row in conn.execute(sql):
        yield _record(row, spec, limits)


def _insert(conn, spec, record, limits):
    if (type(record) is not dict or set(record) != {'rowid', 'values'}
            or type(record['values']) is not list
            or len(record['values']) != len(spec['columns'])):
        raise RecoveryError('Malformed row')
    values = [_decode(cell, limits) for cell in record['values']]
    columns = list(spec['columns'])
    if spec['rowid']:
        rid = _int(record['rowid'])
        columns.insert(0, 'rowid')
        values.insert(0, rid)
        where, keys = 'rowid = ?', [rid]
    else:
        if record['rowid'] is not None:
            raise RecoveryError('Unexpected hidden rowid')
        where = ' AND '.join(_quote(k) + ' IS ?' for k in spec['key'])
        keys = [values[spec['columns'].index(k)] for k in spec['key']]
    conn.execute('INSERT INTO ' + _quote(spec['name']) + '(' +
                 ','.join(map(_quote, columns)) + ') VALUES (' +
                 ','.join('?' for _ in values) + ')', values)
    actual = conn.execute(_select(spec) + ' WHERE ' + where, keys).fetchall()
    if len(actual) != 1 or _record(actual[0], spec, limits) != record:
        raise RecoveryError('Storage value/affinity/identity changed on INSERT')


def _integrity(conn):
    rows = conn.execute('PRAGMA integrity_check').fetchall()
    if rows not in ([('ok',)], [(b'ok',)]):
        raise RecoveryError('SQLite integrity check failed')
    if conn.execute('PRAGMA foreign_key_check').fetchone():
        raise RecoveryError('SQLite foreign key check failed')
    for left, right in (
            ('SELECT rowid,id FROM nodes',
             'SELECT node_rowid,node_id FROM node_identities'),
            ('SELECT node_rowid,node_id FROM node_identities',
             'SELECT rowid,id FROM nodes')):
        if conn.execute(left + ' EXCEPT ' + right + ' LIMIT 1').fetchone():
            raise RecoveryError('Node/registry mapping is not a bijection')


def _data_hash(conn, specs, limits):
    digest = hashlib.sha256()
    for spec in specs:
        digest.update(_json({'table': spec['name']}))
        for row in _records(conn, spec, limits):
            digest.update(_json(row))
    return digest.digest()


def _probe_guards(conn):
    # All probes are rolled back, including atlas invalidation side effects.
    original = conn.execute('PRAGMA recursive_triggers').fetchone()[0]
    conn.execute('SAVEPOINT recovery_probe')
    try:
        free = []
        rid = -1
        while len(free) < 5:
            if not conn.execute('SELECT 1 FROM nodes WHERE rowid=?', (rid,)).fetchone():
                free.append(rid)
            rid -= 1
        ids = []
        suffix = 0
        while len(ids) < 5:
            candidate = '__cairn_recovery_probe_' + str(suffix)
            if not conn.execute('SELECT 1 FROM nodes WHERE id=?', (candidate,)).fetchone():
                ids.append(candidate)
            suffix += 1
        insert = ('INSERT INTO nodes(rowid,id,session,kind,timestamp) '
                  "VALUES (?,?,'recovery-probe','insight','2000-01-01')")
        conn.execute(insert, (free[0], ids[0]))
        conn.execute(insert, (free[1], ids[1]))

        def denied(sql, args=()):
            try:
                conn.execute(sql, args)
            except sqlite3.IntegrityError:
                return
            raise RecoveryError('Restored append-only protection failed')

        for recursive in (0, 1):
            conn.execute('PRAGMA recursive_triggers=' + str(recursive))
            replace = insert.replace('INSERT INTO', 'INSERT OR REPLACE INTO')
            for args in ((free[2], ids[0]), (free[0], ids[2]), (free[0], ids[1])):
                denied(replace, args)
            denied('DELETE FROM nodes WHERE rowid=?', (free[0],))
            denied('UPDATE nodes SET query=\'changed\' WHERE rowid=?', (free[0],))
            denied('DELETE FROM node_identities WHERE node_rowid=?', (free[0],))
            denied('UPDATE node_identities SET node_id=node_id WHERE node_rowid=?', (free[0],))
            denied('INSERT INTO node_identities VALUES (?,?)', (free[2], ids[2]))
            conn.execute(insert.replace('INSERT INTO', 'INSERT OR IGNORE INTO'),
                         (free[2], ids[0]))
            conn.execute(insert + ' ON CONFLICT DO NOTHING', (free[2], ids[0]))
            conn.execute(insert + ' ON CONFLICT(id) DO UPDATE SET flagged=1',
                         (free[0], ids[0]))
            conn.execute('SAVEPOINT multirow_probe')
            try:
                conn.execute(insert, (free[3], ids[3]))
                denied("INSERT OR REPLACE INTO nodes(rowid,id,session,kind,timestamp) "
                       "VALUES (?,?,'p','insight','t'),(?,?,'p','insight','t')",
                       (free[4], ids[4], free[0], ids[0]))
                if (conn.execute('SELECT 1 FROM nodes WHERE rowid=?', (free[4],)).fetchone()
                        or not conn.execute('SELECT 1 FROM nodes WHERE rowid=?', (free[3],)).fetchone()):
                    raise RecoveryError('Statement rollback contract failed')
            finally:
                conn.execute('ROLLBACK TO multirow_probe')
                conn.execute('RELEASE multirow_probe')
    finally:
        conn.execute('ROLLBACK TO recovery_probe')
        conn.execute('RELEASE recovery_probe')
        conn.execute('PRAGMA recursive_triggers=' + str(original))


def _pairs(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise RecoveryError('Duplicate JSON key')
        out[key] = value
    return out


class _Reader:
    def __init__(self, stream, limits):
        self.stream, self.limits = stream, limits
        self.bytes = 0
        self.digest = hashlib.sha256()

    def read(self, *, footer=False):
        raw = self.stream.readline(self.limits.max_record_bytes + 1)
        self.bytes += len(raw)
        if (not raw.endswith(b'\n') or len(raw) > self.limits.max_record_bytes
                or self.bytes > self.limits.max_bytes):
            raise RecoveryError('Missing/oversized record or archive limit exceeded')
        try:
            result = json.loads(raw, object_pairs_hook=_pairs,
                                parse_constant=lambda _: (_ for _ in ()).throw(
                                    RecoveryError('Non-JSON numeric constant')))
        except (ValueError, UnicodeError, RecursionError) as exc:
            raise RecoveryError('Invalid JSON record') from exc
        if type(result) is not dict:
            raise RecoveryError('Record must be an object')
        if not footer:
            self.digest.update(raw)
        return result


def _header(schema_id, specs):
    return {'magic': 'CAIRN-LOGICAL', 'version': 1, 'schema': schema_id,
            'encoding': 'UTF-8', 'user_version': 0, 'application_id': 0,
            'tables': specs}


def _load(archive, db, limits):
    with open(archive, 'rb') as initial:
        claimed = _Reader(initial, limits).read().get('schema')
    for places in (False, True):
        template, inventory, specs, schema_id = _template(places)
        if type(claimed) is str and claimed == schema_id:
            break
        template.close()
    else:
        raise RecoveryError('Unsupported archive schema')
    conn = sqlite3.connect(str(db))
    try:
        template.backup(conn)
    except BaseException:
        conn.close()
        raise
    finally:
        template.close()
    try:
        # Explicit indexes and triggers are installed only after all data.
        deferred = [(kind, name, sql) for kind, name, _, sql in inventory
                    if kind == 'trigger' or (kind == 'index' and sql is not None)]
        conn.execute('BEGIN')
        for kind, name, _ in deferred:
            conn.execute('DROP ' + kind + ' ' + _quote(name))
        conn.text_factory = bytes
        counts, total = {}, 0
        with open(archive, 'rb') as stream:
            reader = _Reader(stream, limits)
            header = reader.read()
            if (_json(header) != _json(_header(schema_id, specs))):
                raise RecoveryError('Unsupported archive header/schema')
            for spec in specs:
                if reader.read() != {'table': spec['name']}:
                    raise RecoveryError('Missing/out-of-order table')
                if spec['name'] == 'sqlite_sequence':
                    conn.execute('DELETE FROM sqlite_sequence')
                count = 0
                while True:
                    row = reader.read()
                    if set(row) == {'end_table'}:
                        if type(row['end_table']) is not int or row['end_table'] != count:
                            raise RecoveryError('Table count mismatch')
                        break
                    total += 1
                    count += 1
                    if total > limits.max_rows:
                        raise RecoveryError('Row limit exceeded')
                    _insert(conn, spec, row, limits)
                counts[spec['name']] = count
            footer = reader.read(footer=True)
            expected = {'sha256': reader.digest.hexdigest(), 'counts': counts}
            if _json(footer) != _json(expected) or stream.read(1):
                raise RecoveryError('Footer checksum/counts or trailing data invalid')
        for _, _, sql in deferred:
            conn.execute(sql)
        _integrity(conn)
        before = _data_hash(conn, specs, limits)
        _probe_guards(conn)
        if before != _data_hash(conn, specs, limits):
            raise RecoveryError('Protection probes changed restored data')
        conn.text_factory = str
        if _inventory(conn) != inventory:
            raise RecoveryError('Restored schema mismatch')
        conn.commit()
        return schema_id, total
    except (sqlite3.Error, UnicodeError) as exc:
        raise RecoveryError('Cannot restore exact SQLite data') from exc
    finally:
        conn.close()


def _destination(path):
    path = Path(path).absolute()
    if not path.parent.is_dir():
        raise FileNotFoundError(path.parent)
    for candidate in (path, Path(str(path) + '-wal'), Path(str(path) + '-shm'),
                      Path(str(path) + '-journal')):
        if os.path.lexists(candidate):
            raise FileExistsError(candidate)
    return path


def _publish(source, destination):
    _destination(destination)
    # Same-volume hard link publishes complete bytes with no overwrite. No
    # fallback to replacing/renaming/copying into an observable final name.
    os.link(source, destination)


@contextmanager
def _staging(destination):
    scratch = Path(tempfile.mkdtemp(prefix='.cairn-recovery-', dir=destination.parent))
    try:
        yield scratch
    finally:
        try:
            shutil.rmtree(scratch)
        except OSError as exc:
            raise RecoveryError(
                f'Cleanup failed; residual scratch: {scratch}; '
                f'final path: {destination}; exists={os.path.lexists(destination)}') from exc


def _receipt(path, schema_id, rows):
    digest = hashlib.sha256()
    with open(path, 'rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return RecoveryReceipt(path, schema_id, digest.hexdigest(), rows, path.stat().st_size)


def _input(path):
    path = Path(path).resolve(strict=True)
    if not path.is_file():
        raise RecoveryError('Input must be a regular local file')
    return path


def restore_logical(archive: Path, destination: Path, *, limits: RecoveryLimits) -> RecoveryReceipt:
    if type(limits) is not RecoveryLimits:
        raise RecoveryError('Explicit RecoveryLimits required')
    archive, destination = _input(archive), _destination(destination)
    with _staging(destination) as scratch:
        db = Path(scratch) / 'restored.db'
        schema_id, rows = _load(archive, db, limits)
        receipt = _receipt(db, schema_id, rows)
        _publish(db, destination)
    return RecoveryReceipt(destination, receipt.schema_id, receipt.sha256,
                           receipt.rows, receipt.bytes)


def export_logical(source: Path, archive: Path, *, limits: RecoveryLimits) -> RecoveryReceipt:
    if type(limits) is not RecoveryLimits:
        raise RecoveryError('Explicit RecoveryLimits required')
    source, archive = _input(source), _destination(archive)
    conn = sqlite3.connect(source.as_uri() + '?mode=ro', uri=True)
    try:
        conn.execute('PRAGMA query_only=ON')
        conn.execute('BEGIN')
        conn.execute('SELECT count(*) FROM sqlite_schema').fetchone()
        actual_inventory = _inventory(conn)
        template, inventory, specs, schema_id = _template(
            any(row[0] == 'table' and row[1] == 'places' for row in actual_inventory))
        template.close()
        if (actual_inventory != inventory or
                conn.execute('PRAGMA encoding').fetchone()[0] != 'UTF-8' or
                conn.execute('PRAGMA user_version').fetchone()[0] != 0 or
                conn.execute('PRAGMA application_id').fetchone()[0] != 0):
            raise RecoveryError('Unsupported source schema/encoding/version')
        conn.text_factory = bytes
        _integrity(conn)
        with _staging(archive) as scratch:
            staged = Path(scratch) / 'archive.jsonl'
            digest, size, total, counts = hashlib.sha256(), 0, 0, {}
            with open(staged, 'xb') as stream:
                def write(record, *, footer=False):
                    nonlocal size
                    raw = _json(record)
                    size += len(raw)
                    if len(raw) > limits.max_record_bytes or size > limits.max_bytes:
                        raise RecoveryError('Archive/record size limit exceeded')
                    stream.write(raw)
                    if not footer:
                        digest.update(raw)
                write(_header(schema_id, specs))
                for spec in specs:
                    write({'table': spec['name']})
                    count = 0
                    for record in _records(conn, spec, limits):
                        count += 1
                        total += 1
                        if total > limits.max_rows:
                            raise RecoveryError('Row limit exceeded')
                        write(record)
                    counts[spec['name']] = count
                    write({'end_table': count})
                write({'sha256': digest.hexdigest(), 'counts': counts}, footer=True)
                stream.flush()
                os.fsync(stream.fileno())
            # Proof against actual destination affinities, not just a serializer.
            _load(staged, Path(scratch) / 'rehearsal.db', limits)
            receipt = _receipt(staged, schema_id, total)
            _publish(staged, archive)
        return RecoveryReceipt(archive, receipt.schema_id, receipt.sha256,
                               receipt.rows, receipt.bytes)
    except (sqlite3.Error, UnicodeError) as exc:
        raise RecoveryError('Cannot export exact SQLite data') from exc
    finally:
        conn.close()
