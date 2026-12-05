"""Gate 3.5: fresh provenance, atomic retirement, read-only nightly visibility."""
import io
import json
import sqlite3
import sys
from pathlib import Path

import pytest

from cairn import vault as vm
from cairn import audit
from test_codex_events_repair import fixture, run, THREAD, TURN


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    home = tmp_path / 'home'
    home.mkdir()
    for key in ('HOME', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA'):
        monkeypatch.setenv(key, str(home))
    for key in ('CAIRN_MODEL', 'CLAUDE_MODEL', 'CAIRN_CAPTURE'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(vm, 'VAULT_ROOT', home / '.cairn')
    monkeypatch.setenv('CAIRN_SESSION', 'gate35-synthetic')
    return home


@pytest.mark.parametrize('writer', ['native', 'post'])
@pytest.mark.parametrize('legacy', [False, True])
def test_tool_labels_and_immutable_replay(fixture, monkeypatch, writer, legacy):
    from cairn import codex_native_items as items, codex_event_store as store
    assert run(fixture) == ('ok', 'completed')
    monkeypatch.setenv('CAIRN_MODEL', 'must-not-guess-this-model')
    module = items if writer == 'native' else store
    real_write = module.write
    def historical_write(db, node):
        node.model = 'unknown'
        return real_write(db, node)
    gaps = []
    if writer == 'native':
        item = dict(type='CommandExecution', id='exec-'+'b'*32,
                    command='echo fixture', parsed_cmd=[],
                    aggregated_output='fixture result', exit_code=0)
        save = lambda: items.save_items(fixture.db, 'codex-'+THREAD, TURN,
                                        [(item, (1, 2, 3, 4))], gaps)
    else:
        event = dict(tool_use_id='call_'+'b'*32, tool_name='fixture_read',
                     tool_input={'file':'fixture.txt'}, tool_response='fixture result',
                     status='completed')
        save = lambda: store.save_tool(fixture.db, 'codex-'+THREAD, TURN, event)
    fixture.db.execute("BEGIN IMMEDIATE")
    # Seed the legacy shape through the real write gate, never UPDATE immutable model.
    with monkeypatch.context() as patch:
        if legacy:
            patch.setattr(module, 'write', historical_write)
        save()
    assert not gaps
    row = fixture.db.execute('SELECT model FROM nodes ORDER BY rowid DESC LIMIT 1').fetchone()
    assert row[0] == ('unknown' if legacy else 'codex-tool')
    fixture.db.commit()
    before = {table: [tuple(r) for r in fixture.db.execute('SELECT * FROM '+table)]
              for table in ('nodes', 'turn_bindings', 'codex_hook_writes')}
    changes = fixture.db.total_changes
    save()
    assert not gaps and fixture.db.total_changes == changes
    assert before == {table: [tuple(r) for r in fixture.db.execute('SELECT * FROM '+table)]
                      for table in before}
    assert fixture.db.execute("SELECT DISTINCT source_model FROM turn_bindings WHERE speaker='user'").fetchone()[0] == 'human'


@pytest.mark.parametrize('declared', [None, 'explicit-model'])
def test_hook_fallbacks_and_explicit_model(isolated, monkeypatch, declared):
    from cairn import capture, compact_hook
    if declared:
        monkeypatch.setenv('CLAUDE_MODEL', declared)
    v = vm.Vault()
    stamp = capture.write_stamp('synthetic intent', session='fixture', vault=v)
    assert stamp.model == (declared or 'cairn-hook')
    stamp = capture.extract_compress_summary({'summary':'synthetic summary'}, 'fixture', v)
    assert stamp.model == (declared or 'claude-hook')
    v.write(vm.MicroNode(session='fixture', kind='open_item', query='unfinished synthetic item'))
    monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps({'session_id':'fixture', 'summary':'compact summary'})))
    monkeypatch.setattr(compact_hook.subprocess, 'Popen', lambda *a, **k: None)
    with pytest.raises(SystemExit) as ex:
        compact_hook.main()
    assert ex.value.code == 0
    rows = v.conn.execute("SELECT kind,model FROM nodes WHERE tags LIKE '%pre-compact%' OR kind='interrupt'").fetchall()
    assert len(rows) == 4
    assert {r['model'] for r in rows} == {declared or 'claude-hook'}
    v.conn.close()


def state(v, nid):
    return tuple(v.conn.execute('SELECT status,memory_tier FROM nodes WHERE id=?', (nid,)).fetchone())


@pytest.mark.parametrize('tier', [0, 1])
@pytest.mark.parametrize('operation', ['void', 'supersede', 'reset'])
@pytest.mark.parametrize('fail', [False, True])
def test_retirement_atomic_tier(isolated, monkeypatch, tier, operation, fail):
    from cairn import __main__ as main, backfill
    v = vm.Vault()
    nid = v.write(vm.MicroNode(session='retirement', kind='insight', query='synthetic claim',
                              model='distilled:fixture', memory_tier=tier)).id
    turn = v.write(vm.MicroNode(session='retirement', kind='conversation_turn', query='synthetic turn',
                               model='fixture', memory_tier=tier)).id
    before = v.conn.execute('SELECT count(*) FROM nodes').fetchone()[0]
    # Failure after UPDATE proves the tier and status roll back together.
    class CommitFailure:
        def __getattr__(self, name): return getattr(real_conn, name)
        def commit(self): raise RuntimeError('synthetic commit failure')
    real_conn = v.conn
    if fail:
        v.conn = CommitFailure()
    monkeypatch.setattr(main, 'Vault', lambda: v)
    action = (lambda: v.void(nid)) if operation == 'void' else (
        (lambda: main.cmd_note(['--supersedes='+nid, 'synthetic successor'])) if operation == 'supersede' else
        (lambda: backfill.reset_session(v, 'retirement', drop_turns=True)))
    if fail:
        with pytest.raises(RuntimeError, match='synthetic commit failure'): action()
        assert state(v, nid) == ('active', tier)
        assert state(v, turn) == ('active', tier)
        assert real_conn.execute('SELECT count(*) FROM nodes').fetchone()[0] == before
    else:
        action()
        assert state(v, nid) == ('void', 2)
        assert state(v, turn) == (('void', 2) if operation == 'reset' else ('active', tier))
        count = real_conn.execute("SELECT count(*) FROM nodes WHERE kind='void_audit'").fetchone()[0]
        assert count == (0 if operation == 'supersede' else 1)
        if operation == 'void':
            assert v.void(nid) is False
        if operation == 'reset':
            assert backfill.reset_session(v, 'retirement', drop_turns=True) == 0
    real_conn.close()


def test_void_commit_false_preserves_caller_rollback(isolated):
    v = vm.Vault()
    nid = v.write(vm.MicroNode(session='s', kind='insight', query='synthetic warm node', memory_tier=1)).id
    assert v.void(nid, commit=False)
    assert state(v, nid) == ('void', 2) and v.conn.in_transaction
    v.conn.rollback()
    assert state(v, nid) == ('active', 1)
    assert v.conn.execute("SELECT count(*) FROM nodes WHERE kind='void_audit'").fetchone()[0] == 0
    v.conn.close()


def seed_report(v, text, stamp='2026-01-02T03:04:05+00:00'):
    return v.write(vm.MicroNode(session='cairn-audit', kind='warning', model='cairn-audit',
                               query=text[:500], output_preview=text, tags=['cairn-audit'], timestamp=stamp))


@pytest.mark.parametrize('surface', ['doctor', 'orient'])
@pytest.mark.parametrize('case', ['present', 'clean', 'missing', 'failure'])
def test_visibility_read_only_fail_open(isolated, monkeypatch, capsys, surface, case):
    from cairn import __main__ as main, mcp_server
    path = vm.VAULT_ROOT / 'cairn.db'
    if case != 'missing':
        v = vm.Vault()
        if case == 'present':
            seed_report(v, 'older finding', '2026-01-01T03:04:05+00:00')
            seed_report(v, 'newest nightly finding\n' + ' detail' * 200)
            retired = seed_report(v, 'retired finding', '2026-01-03T03:04:05+00:00')
            v.void(retired.id)
        # An old-schema marker detects constructor-driven migration.
        v.conn.execute('PRAGMA user_version=0')
        v.conn.commit()
        # DELETE journal permits a strict byte/file check without WAL reader lock files.
        v.conn.execute('PRAGMA journal_mode=DELETE')
        v.conn.close()
        if case == 'failure':
            path.write_bytes(b'not a sqlite database')
    before = {str(p.relative_to(isolated)): p.read_bytes() for p in isolated.rglob('*') if p.is_file()}
    def forbidden(*a, **k): raise AssertionError('visibility attempted a write or shared writing vault')
    monkeypatch.setattr(vm.Vault, '_migrate', forbidden)
    monkeypatch.setattr(audit, 'write_report', forbidden)
    monkeypatch.setattr(mcp_server, '_vault', forbidden)
    if surface == 'doctor':
        main.cmd_doctor([])
        out = capsys.readouterr().out
    else:
        out = mcp_server._tool_orient({})
    line, = [line for line in out.splitlines() if 'LAST NIGHTLY REPORT' in line]
    assert 'AUDIT' in line and 'not a live run' in line and len(line) < 620
    if case == 'present':
        assert '2026-01-02T03:04:05+00:00' in line and 'newest nightly finding' in line
        assert 'retired finding' not in line and 'older finding' not in line and '…' in line
    elif case in ('clean', 'missing'):
        assert 'none' in line
    else:
        assert 'unavailable' in line
    after = {str(p.relative_to(isolated)): p.read_bytes() for p in isolated.rglob('*') if p.is_file()}
    assert after == before
    assert ('cairn doctor' in out) if surface == 'doctor' else ('fresh start' in out)


def test_audit_query_budget_fails_open(isolated, monkeypatch):
    v = vm.Vault(); seed_report(v, 'finding'); v.conn.close()
    import time
    ticks = iter([0, 10])
    monkeypatch.setattr(time, 'monotonic', lambda: next(ticks, 10))
    # Force progress callback execution even on this small synthetic database.
    real_connect = sqlite3.connect
    class BudgetConnection:
        def __init__(self, conn): self.conn = conn
        def __getattr__(self, name): return getattr(self.conn, name)
        def set_progress_handler(self, callback, n):
            assert n == 1000
            self.conn.set_progress_handler(callback, 1)
    monkeypatch.setattr(sqlite3, 'connect', lambda *a, **k: BudgetConnection(real_connect(*a, **k)))
    assert 'unavailable' in audit.report_status()


def test_audit_reads_committed_wal_without_writing(isolated, monkeypatch):
    v = vm.Vault()
    seed_report(v, 'fresh report still in WAL')
    assert Path(str(v.db_path) + '-wal').stat().st_size > 0
    before = list(v.conn.iterdump())
    real_connect = sqlite3.connect
    def read_connection(path, **kwargs):
        assert path.endswith('?mode=ro') and kwargs['uri']
        conn = real_connect(path, **kwargs)
        allowed = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
                   sqlite3.SQLITE_PRAGMA}
        conn.set_authorizer(lambda action, *args: sqlite3.SQLITE_OK if action in allowed else sqlite3.SQLITE_DENY)
        return conn
    monkeypatch.setattr(sqlite3, 'connect', read_connection)
    assert 'fresh report still in WAL' in audit.report_status()
    assert list(v.conn.iterdump()) == before
    v.conn.close()
