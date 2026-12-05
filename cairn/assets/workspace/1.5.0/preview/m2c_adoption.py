"""Explicit offline schema-3 adoption; never called by Start or a GET.

The separately authorized installer stages the exact config, receipt chain,
setup enrollment and native grant first. This API cannot issue that grant,
change config, recover a hot journal or start native work. Failure retains
its backup and leaves the schema transaction rolled back, or visibly applied
if commit already completed. There is no automatic retry or recovery.
"""
from contextlib import closing
from pathlib import Path
import os
import sqlite3
import time

import platform_api as host
import everyday_consistency as consistency
import message_store_v3 as ledger
import store_adoption as adoption
from m2c_admission import need, digest, encode

MAX_STORE = 64 << 20


def admitted(seal):
    # The entry module can be loaded under its verified bootstrap name. Keep
    # the exact class check there, not against a second imported class object.
    return seal.slot_adoption_scope()


def inputs(seal):
    setup, grant = admitted(seal)
    root = Path(setup.value['data_root'])
    approved = setup.adoption_context()
    chain = adoption.records(root, approved['pins'])
    need(chain and chain[-1][1]['schema'] == 'ade-store-adoption/3',
         'Exact approved slot adoption receipt required.')
    last = chain[-1][1]
    before, after = (last[k+'_config_utf8'].encode() for k in ('from', 'to'))
    need(adoption.read(root/'messaging-config.json', 65536) == after
         and adoption.sha(after) == setup.value['config']['sha256'], 'Installed config differs.')
    prior = {'pins': approved['pins'][:-1],
             'app_root': str(Path(adoption.parse(before)['cairn_capture']['codex_reader']['reader_path']).parents[1]),
             'reader_sha256': approved['reader_sha256']}
    history = consistency.BootHistory(root).scan()
    shutdown = consistency.previous_shutdown(root, history['tip'])
    need(shutdown['state'] == 'CLEAN', 'A verified clean stopped store is required.')
    path = adoption.plain(root/'messaging-state/messages.sqlite3')
    need(not any(Path(str(path)+s).exists() for s in ('-wal', '-shm')), 'WAL store needs review.')
    raw = adoption.read(path, MAX_STORE)
    journal = Path(str(path)+'-journal')
    journal_raw = adoption.read(journal, MAX_STORE) if journal.exists() else None
    need(journal_raw is None or not any(journal_raw[:8]), 'Hot journal requires separate recovery.')
    identity={'store':consistency.signature(path),
              'journal':consistency.signature(journal) if journal.exists() else None}
    return setup, grant, root, path, raw, journal_raw, history, shutdown, before, after, prior, approved, identity


def inspect_db(db, root, before, after, prior, approved):
    started=time.monotonic();steps=[0]
    def bounded():
        steps[0]+=100
        return int(steps[0]>200000 or time.monotonic()-started>2)
    db.set_progress_handler(bounded,100)
    try:return _inspect_db(db,root,before,after,prior,approved)
    finally:db.set_progress_handler(None,0)


def _inspect_db(db, root, before, after, prior, approved):
    version = ledger.schema_version(db, consistency.OUTBOX_SCHEMA_SHA256)
    need(version in (2, 3), 'Adoption requires the complete retained schema/2.')
    need(db.execute('PRAGMA quick_check(1)').fetchone() == ('ok',)
         and db.execute('PRAGMA foreign_key_check').fetchone() is None, 'Store integrity failed.')
    need(db.execute("SELECT 1 FROM deliveries WHERE state NOT IN "
                    "('REPLIED','INTERRUPTED','NOT_SENT','UNAVAILABLE') LIMIT 1").fetchone() is None,
         'Resolve all retained deliveries before slot adoption.')
    need(db.execute('SELECT 1 FROM maintenance_capture_intents i LEFT JOIN maintenance_capture_receipts r '
                    'ON r.message_id=i.message_id AND r.source_sha=i.source_sha '
                    'WHERE r.message_id IS NULL LIMIT 1').fetchone() is None, 'Unresolved capture intent.')
    consistency.verify_outbox(db, root, seconds=2, config_raw=before if version == 2 else after,
                             adoption=prior if version == 2 else approved)
    original = db.execute("SELECT value FROM metadata WHERE key='everyday_owner'").fetchone()[0]
    cid = db.execute("SELECT value FROM metadata WHERE key='collaboration_id'").fetchone()[0]
    adoption.verify_owner(original, cid, root, after, approved)
    return version


def preview(seal):
    scope = inputs(seal)
    setup, grant, root, path, raw, journal, history, shutdown, before, after, prior, approved, identity = scope
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=.05)) as db:
        db.execute('PRAGMA query_only=ON'); db.execute('BEGIN')
        version = inspect_db(db, root, before, after, prior, approved)
    need(same_inputs(inputs(seal), scope), 'Store or approval changed during preview.')
    result = {'schema':'ade-slot-adoption-preview/1', 'setup_sha256':setup.sha256,
              'grant_sha256':grant, 'receipt_sha256':approved['pins'][-1]['sha256'],
              'store_sha256':adoption.sha(raw), 'journal_sha256':adoption.sha(journal) if journal is not None else None,
              'file_identity':identity,
              'boot_revision':history['revision'], 'shutdown':shutdown,
              'state':'READY' if version == 2 else 'ALREADY_APPLIED'}
    result['revision'] = digest(result)
    return result


def same_inputs(a, b):
    return a[0].sha256 == b[0].sha256 and a[1:] == b[1:]


def _write_new(path, raw):
    adoption.plain(path, absent=True)
    with path.open('xb') as stream:
        stream.write(raw); stream.flush(); os.fsync(stream.fileno())


def apply(seal, expected):
    """One explicit reviewed attempt, under dashboard and outbox exclusion.

    No config/receipt/grant creation here. Preview is caller-visible and must
    match again under both locks; the schema addition is one SQLite commit.
    """
    setup, _ = admitted(seal)
    root = Path(setup.value['data_root'])
    owner = host.ParentOwner(root)
    try:
        with consistency.recovery_lock(root):
            current = preview(seal)
            need(current == expected, 'Adoption changed; review again.')
            if current['state'] == 'ALREADY_APPLIED':
                return current
            scope = inputs(seal)
            _, _, _, path, raw, journal, _, _, before, after, prior, approved, _ = scope
            backup = adoption.plain(root/'store-adoption-backups'/current['revision'], absent=True)
            backup.parent.mkdir(exist_ok=True)
            backup.mkdir()  # Unique attempt. An interrupted backup is never overwritten.
            _write_new(backup/'messages.sqlite3', raw)
            if journal is not None: _write_new(backup/'messages.sqlite3-journal', journal)
            _write_new(backup/'preview.json', encode(current))
            need(same_inputs(inputs(seal), scope), 'Store or approval changed before migration.')
            with closing(sqlite3.connect(path.as_uri()+'?mode=rw', uri=True, timeout=.05)) as db:
                try:
                    db.execute('PRAGMA busy_timeout=50'); db.execute('PRAGMA foreign_keys=ON')
                    need(db.execute('PRAGMA journal_mode=PERSIST').fetchone() == ('persist',))
                    db.execute('PRAGMA synchronous=FULL'); db.execute('BEGIN EXCLUSIVE')
                    need(inspect_db(db, root, before, after, prior, approved) == 2)
                    ledger.add_schema(db)
                    need(inspect_db(db, root, before, after, prior, approved) == 3)
                    fresh, grant = admitted(seal)
                    need(fresh.sha256 == current['setup_sha256'] and grant == current['grant_sha256'])
                    db.commit()
                except BaseException:
                    db.rollback()
                    raise
            result = preview(seal)
            need(result['state'] == 'ALREADY_APPLIED')
            _write_new(backup/'result.json', encode(result))
            return result
    finally:
        owner.close()
