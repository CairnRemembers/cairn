"""Synthetic migration, warm-open and read-only regression tests."""
import hashlib
import sqlite3
import statistics
import time
from pathlib import Path
import pytest
from cairn import vault as mod


def test_fresh_and_upgrade_once(tmp_path, monkeypatch):
    path = tmp_path/'vault.db'
    v = mod.Vault(path)
    assert v.conn.execute('PRAGMA user_version').fetchone()[0] == mod.SCHEMA_VERSION
    v.conn.execute("INSERT INTO sessions(id,started_at) VALUES('s','2026-01-01')")
    v.conn.execute("INSERT INTO nodes(id,session,kind,timestamp,query) VALUES('n','s','decision','2026-01-01','A durable synthetic choice')")
    v.conn.execute('PRAGMA user_version=0')
    v.conn.commit(); v.conn.close()
    original = mod._migrate_connection
    calls = []
    def migrate(conn):
        calls.append(1); original(conn)
    monkeypatch.setattr(mod, '_migrate_connection', migrate)
    v = mod.Vault(path)
    row = v.conn.execute("SELECT importance,gist FROM nodes WHERE id='n'").fetchone()
    assert row['importance'] == 8 and row['gist']
    v.conn.close()
    v = mod.Vault(path); v.conn.close()
    assert calls == [1]


def test_failed_migration_is_not_marked_complete(tmp_path, monkeypatch):
    path = tmp_path/'vault.db'
    def fail(conn): raise RuntimeError('synthetic migration failure')
    monkeypatch.setattr(mod, '_migrate_connection', fail)
    with pytest.raises(RuntimeError): mod.Vault(path)
    with sqlite3.connect(path) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == 0


def test_pre_versioned_schema_upgrades_columns_and_backfills(tmp_path):
    path = tmp_path/'old.db'
    with sqlite3.connect(path) as db:
        db.executescript(mod.SCHEMA)
        db.execute('ALTER TABLE sessions ADD COLUMN account TEXT')
        db.execute("INSERT INTO sessions(id,started_at) VALUES('s','2026-01-01')")
        db.execute("INSERT INTO nodes(id,session,kind,timestamp,query) VALUES('old','s','warning','2026-01-01','A synthetic warning')")
    v = mod.Vault(path)
    assert 'tool_calls' in {r['name'] for r in v.conn.execute('PRAGMA table_info(nodes)')}
    assert tuple(v.conn.execute("SELECT importance,gist FROM nodes WHERE id='old'").fetchone()) == (9,'A synthetic warning')
    v.conn.close()


def test_read_only_keeps_active_wal_bytes(tmp_path):
    path = tmp_path/'wal.db'; writer = mod.Vault(path)
    writer.conn.execute("INSERT INTO sessions(id,started_at) VALUES('s','2026-01-01')")
    writer.conn.commit()
    paths = (path, Path(str(path)+'-wal'))
    before = [hashlib.sha256(p.read_bytes()).hexdigest() for p in paths]
    reader = mod.Vault(path, read_only=True)
    assert reader.conn.execute('SELECT COUNT(*) FROM sessions').fetchone()[0] == 1
    reader.conn.close()
    assert [hashlib.sha256(p.read_bytes()).hexdigest() for p in paths] == before
    writer.conn.close()


def test_fresh_orient_passes_single_vault_to_stamp(tmp_path, monkeypatch):
    from cairn import __main__ as main, book, capture
    from unittest.mock import Mock
    monkeypatch.setattr(Path, 'home', lambda: tmp_path)
    monkeypatch.delenv('CAIRN_CAPTURE', raising=False)
    monkeypatch.setattr(main, 'get_session', lambda: 'synthetic-session')
    v = Mock(); factory = Mock(return_value=v); stamp = Mock()
    monkeypatch.setattr(main, 'Vault', factory)
    monkeypatch.setattr(book, 'page_one', lambda vault, **kw: 'Synthetic page one')
    monkeypatch.setattr(capture, 'write_stamp', stamp)
    main.cmd_orient([])
    factory.assert_called_once_with()
    assert stamp.call_args.kwargs['vault'] is v
    v.conn.close.assert_called_once()


def test_warm_open_no_backfill_or_node_scan(tmp_path, monkeypatch, record_property):
    path = tmp_path/'vault.db'
    v = mod.Vault(path)
    v.conn.execute("INSERT INTO sessions(id,started_at) VALUES('s','2026-01-01')")
    v.conn.executemany("INSERT INTO nodes(id,session,kind,timestamp,gist) VALUES(?,'s','insight','2026-01-01','Synthetic')",
                       ((str(i),) for i in range(72000)))
    v.conn.commit(); v.conn.close()
    original = sqlite3.connect
    statements = []
    def connect(*args, **kwargs):
        conn = original(*args, **kwargs); conn.set_trace_callback(statements.append); return conn
    monkeypatch.setattr(mod.sqlite3, 'connect', connect)
    timings = []
    for _ in range(7):
        start = time.perf_counter(); v = mod.Vault(path)
        timings.append(time.perf_counter()-start); v.conn.close()
    assert not any(x.lstrip().upper().startswith(('UPDATE ', 'CREATE ', 'DROP ', 'ALTER ')) for x in statements)
    assert not any('FROM nodes' in x or 'FROM node_identities' in x for x in statements)
    median = statistics.median(timings)
    record_property('warm_open_median_ms', median*1000)
    assert median < .050, timings


def test_read_only_never_creates_or_migrates(tmp_path, monkeypatch):
    path = tmp_path/'vault.db'
    v = mod.Vault(path); v.conn.execute('PRAGMA user_version=0'); v.conn.commit(); v.conn.close()
    before = hashlib.sha256(path.read_bytes()).hexdigest()
    def fail(*a, **k): raise AssertionError('read-only migration')
    monkeypatch.setattr(mod.Vault, '_migrate', fail)
    v = mod.Vault(path, read_only=True)
    assert v.conn.execute('PRAGMA user_version').fetchone()[0] == 0
    with pytest.raises(sqlite3.OperationalError): v.conn.execute("INSERT INTO sessions(id) VALUES('x')")
    v.conn.close()
    assert hashlib.sha256(path.read_bytes()).hexdigest() == before
    missing = tmp_path/'absent'/'vault.db'
    with pytest.raises(sqlite3.OperationalError): mod.Vault(missing, read_only=True)
    assert not missing.parent.exists()


def test_warm_open_repairs_removed_guard(tmp_path):
    path = tmp_path/'vault.db'; v = mod.Vault(path)
    v.conn.execute('DROP TRIGGER immutable_nodes_delete'); v.conn.commit(); v.conn.close()
    v = mod.Vault(path)
    assert v.conn.execute("SELECT 1 FROM sqlite_master WHERE name='immutable_nodes_delete'").fetchone()
    v.conn.close()


def test_orient_reuses_and_closes_one_vault(monkeypatch):
    from cairn import __main__ as main
    from unittest.mock import Mock
    v = Mock(); factory = Mock(return_value=v)
    monkeypatch.setattr(main, 'Vault', factory)
    seen = []
    monkeypatch.setattr(main, '_orient_with_vault', lambda args, vault: seen.append(vault))
    main.cmd_orient([])
    factory.assert_called_once(); v.conn.close.assert_called_once()
    assert seen == [v]


def test_tool_teaching_routes_live_history_and_full_text():
    from cairn.mcp_server import TOOLS
    from cairn.book import _NAVIGATE
    for name in ('cairn_fetch','cairn_search'):
        text = next(x['description'] for x in TOOLS if x['name']==name)
        assert all(x in text for x in ('embedded history','cairn_logs','cairn_recent','cairn_read','gist','○'))
    assert 'bounded fresh supplement' in TOOLS[0]['description']
    assert all(x in _NAVIGATE for x in ('cairn_logs','cairn_recent','cairn_fetch','cairn_search','cairn_read','cairn_note'))
