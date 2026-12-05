"""Sleep transaction recovery and honest outcomes, with synthetic databases only."""
import json
from pathlib import Path
import sqlite3
import struct

import pytest

import cairn.vault as V
import cairn.__main__ as M
from cairn.sleep_report import SleepReport


class Embedder:
    def encode(self, texts):
        return [struct.pack('4f', 1, 0, 0, 0)] * len(texts)


@pytest.fixture
def vault(tmp_path, monkeypatch):
    monkeypatch.setattr(V, 'VAULT_ROOT', tmp_path)
    v = V.Vault(tmp_path / 'fixture.db')
    v._embedder = Embedder()
    v.conn.execute('PRAGMA busy_timeout=20')
    v.conn.execute('CREATE TABLE marks(value TEXT)')
    v.conn.commit()
    for i in range(2):
        v.write(V.MicroNode(id=f'fixture-{i}', session='fixture-session',
                          kind='decision', query=f'Synthetic fact {i}'))
    yield v
    v.conn.close()


def test_embed_success_idempotent(vault):
    original = vault.conn.execute('SELECT id,query FROM nodes ORDER BY id').fetchall()
    assert vault.embed_pending() == 2
    assert vault.embed_pending() == 0
    assert not vault.conn.in_transaction
    assert vault.conn.execute('SELECT id,query FROM nodes ORDER BY id').fetchall() == original


def deny_second_embedding(v):
    v.conn.execute("""CREATE TRIGGER fixture_reject BEFORE UPDATE OF embedding ON nodes
        WHEN NEW.id='fixture-1' BEGIN SELECT RAISE(ABORT,'fixture rejects embedding'); END""")
    v.conn.commit()


def test_embed_partial_failure_rolls_back_owned_transaction(vault):
    deny_second_embedding(vault)
    with pytest.raises(sqlite3.IntegrityError, match='fixture rejects') as err:
        vault.embed_pending()
    assert err.value.sqlite_errorname == 'SQLITE_CONSTRAINT_TRIGGER'
    assert not vault.conn.in_transaction
    assert vault.conn.execute('SELECT count(*) FROM nodes WHERE embedding IS NOT NULL').fetchone()[0] == 0


def test_embed_failure_preserves_callers_transaction(vault):
    deny_second_embedding(vault)
    vault.conn.execute("INSERT INTO marks VALUES('caller-owned')")
    with pytest.raises(sqlite3.IntegrityError):
        vault.embed_pending()
    assert vault.conn.in_transaction
    assert vault.conn.execute('SELECT value FROM marks').fetchone()[0] == 'caller-owned'
    # Even the successful earlier UPDATE remains the caller's responsibility.
    assert vault.conn.execute('SELECT count(*) FROM nodes WHERE embedding IS NOT NULL').fetchone()[0] == 1
    vault.conn.rollback()
    assert vault.conn.execute('SELECT count(*) FROM marks').fetchone()[0] == 0


def test_busy_does_not_poison_next_read_and_write(vault):
    peer = sqlite3.connect(vault.db_path)
    try:
        peer.execute("INSERT INTO marks VALUES('peer')")
        with pytest.raises(sqlite3.OperationalError) as err:
            vault.embed_pending()
        assert err.value.sqlite_errorname == 'SQLITE_BUSY'
        assert not vault.conn.in_transaction
        peer.commit()
        assert vault.conn.execute('SELECT value FROM marks').fetchone()[0] == 'peer'
        assert vault.embed_pending() == 2
    finally:
        peer.close()


@pytest.fixture
def command(vault, monkeypatch):
    import cairn.consolidate as C
    import cairn.schedule as S
    import cairn.edges as E
    import cairn.book as B
    import cairn.compile as P
    import cairn.audit as A
    import cairn.registry as R
    monkeypatch.setattr(M, 'Vault', lambda: vault)
    calls = []

    def mark(name):
        assert not vault.conn.in_transaction, f'{name} inherited a transaction'
        vault.conn.execute('INSERT INTO marks VALUES(?)', (name,))
        vault.conn.commit()
        calls.append(name)

    def consolidate(v, **kwargs):
        mark('consolidate')
        return dict(clusters=0, insights=0, procedures=0, members_demoted=0)

    def prune(*args, **kwargs):
        mark('prune'); return 0

    def edges(*args):
        mark('edges')
        return dict(semantic=0, strong=0, medium=0, weak=0, chain=0,
                    dendrite=0, communities=0, labeled_nodes=0, atlas=0)

    monkeypatch.setattr(C, 'consolidate', consolidate)
    monkeypatch.setattr(S, 'demote_cold', prune)
    monkeypatch.setattr(E, 'build_all', edges)
    monkeypatch.setattr(B, 'write_book', lambda v: {'book_lines': 0})
    monkeypatch.setattr(P, 'compile_session', lambda *a: Path('PROTOCOL.md'))
    monkeypatch.setattr(A, 'audit', lambda v: [])
    monkeypatch.setattr(A, 'write_report', lambda *a: None)
    monkeypatch.setattr(R, 'compile_finish_lines', lambda v: 0)
    return calls


def report_for(v):
    files = list(v.db_path.parent.joinpath('sleep-runs').glob('*.json'))
    assert len(files) == 1
    return json.loads(files[0].read_text(encoding='utf-8'))


def test_command_success(command, vault, capsys):
    M.cmd_sleep([])
    report = report_for(vault)
    assert report['status'] == 'ok'
    assert report['stages'][1]['nodes_vectorized'] == 2
    assert all(s['status'] == 'ok' for s in report['stages'])
    assert command == ['consolidate', 'prune', 'edges']
    assert 'all stages succeeded' in capsys.readouterr().out
    with pytest.raises(sqlite3.ProgrammingError):
        vault.conn.execute('SELECT 1')


@pytest.mark.parametrize('stage', ['embed', 'consolidate'])
def test_failed_stage_cleans_connection_and_later_stages_work(command, vault, monkeypatch, stage, capsys):
    import cairn.consolidate as C
    peer = sqlite3.connect(vault.db_path)
    seen = []

    def failing(*args, **kwargs):
        peer.execute("INSERT INTO marks VALUES('peer commit')")
        try:
            vault.conn.execute("INSERT INTO marks VALUES('blocked')")
        except sqlite3.OperationalError as exc:
            seen.append(exc)
            assert vault.conn.in_transaction
            raise
        finally:
            peer.commit()

    if stage == 'embed':
        monkeypatch.setattr(vault, 'embed_pending', failing)
    else:
        monkeypatch.setattr(C, 'consolidate', failing)
    try:
        with pytest.raises(SystemExit) as outcome:
            M.cmd_sleep([])
        assert outcome.value.code == 1
        r = report_for(vault)
        row = next(s for s in r['stages'] if s['name'] == stage)
        assert r['status'] == 'failed'
        assert row['error']['sqlite_errorname'] == seen[0].sqlite_errorname == 'SQLITE_BUSY'
        assert row['transaction_cleanup'] == 'rolled_back'
        assert 'prune' in command and 'edges' in command
        assert peer.execute("SELECT count(*) FROM marks WHERE value='blocked'").fetchone()[0] == 0
        out = capsys.readouterr().out
        assert 'sleep cycle failed' in out and 'all stages succeeded' not in out
    finally:
        peer.close()


@pytest.mark.parametrize('exc,skipped', [
    (ModuleNotFoundError('absent optional package', name='sentence_transformers'), True),
    (ModuleNotFoundError('broken installed dependency', name='torch'), False),
    (ImportError('internal import failure'), False),
])
def test_optional_embedder_contract(command, vault, monkeypatch, exc, skipped):
    def missing():
        raise exc
    monkeypatch.setattr(vault, 'embed_pending', missing)
    if skipped:
        M.cmd_sleep([])
    else:
        with pytest.raises(SystemExit) as err:
            M.cmd_sleep([])
        assert err.value.code == 1
    r = report_for(vault)
    assert r['status'] == ('ok' if skipped else 'failed')
    assert r['stages'][1]['status'] == ('skipped' if skipped else 'failed')
    assert command == ['consolidate', 'prune', 'edges']


def test_compile_skipped_when_session_read_failed(command, vault, monkeypatch):
    def fail():
        raise sqlite3.OperationalError('session read failed')
    monkeypatch.setattr(vault, 'all_sessions', fail)
    with pytest.raises(SystemExit):
        M.cmd_sleep([])
    row = next(s for s in report_for(vault)['stages'] if s['name'] == 'compile')
    assert row['status'] == 'skipped'
    assert 'unknown' in row['reason']


def test_initialization_failure_has_durable_failure(tmp_path, monkeypatch):
    monkeypatch.setattr(V, 'VAULT_ROOT', tmp_path)
    def fail():
        raise sqlite3.OperationalError('fixture unavailable')
    monkeypatch.setattr(M, 'Vault', fail)
    with pytest.raises(SystemExit):
        M.cmd_sleep([])
    r = json.loads(next((tmp_path/'sleep-runs').glob('*.json')).read_text())
    assert r['status'] == 'failed'
    assert r['stages'][0]['name'] == 'initialize'


def test_interruption_cleans_and_is_not_swallowed(tmp_path):
    c = sqlite3.connect(':memory:')
    c.execute('CREATE TABLE t(value)')
    r = SleepReport(tmp_path, dry_run=False)
    with pytest.raises(KeyboardInterrupt):
        with r.stage('edges', c):
            c.execute('INSERT INTO t VALUES(1)')
            raise KeyboardInterrupt()
    assert not c.in_transaction
    assert c.execute('SELECT count(*) FROM t').fetchone()[0] == 0
    assert r.finish() == 1
    assert json.loads(r.path.read_text())['stages'][0]['status'] == 'interrupted'
    c.close()


def test_cleanup_failure_stops_continuation(tmp_path):
    class Broken:
        in_transaction = True
        def rollback(self):
            raise RuntimeError('fixture rollback failed')
    r = SleepReport(tmp_path, dry_run=False)
    with pytest.raises(RuntimeError, match='rollback failed'):
        with r.stage('edges', Broken()):
            raise ValueError('original stage error')
    assert r.finish() == 1
    row = json.loads(r.path.read_text())['stages'][0]
    assert row['error']['type'] == 'ValueError'
    assert row['cleanup_error']['type'] == 'RuntimeError'


def test_summary_publish_failure_preserves_previous_json(tmp_path, monkeypatch):
    import cairn.sleep_report as SR
    r = SleepReport(tmp_path, dry_run=False)
    before = r.path.read_bytes()
    real_replace = SR.os.replace
    def fail(*args):
        raise OSError('fixture disk failure')
    monkeypatch.setattr(SR.time, 'sleep', lambda delay: None)
    monkeypatch.setattr(SR.os, 'replace', fail)
    ran = []
    with r.stage('embed'):
        ran.append('embed')
    with r.stage('edges'):
        ran.append('edges')
    assert ran == ['embed', 'edges']
    assert r.path.read_bytes() == before
    monkeypatch.setattr(SR.os, 'replace', real_replace)
    assert r.finish() == 1
    assert json.loads(r.path.read_text())['status'] == 'failed'


def test_transient_publication_retry(tmp_path, monkeypatch):
    import cairn.sleep_report as SR
    real_replace = SR.os.replace
    calls, delays = [], []
    def transient(*args):
        calls.append(args)
        if len(calls) < 3:
            raise PermissionError('handle briefly open')
        return real_replace(*args)
    monkeypatch.setattr(SR.os, 'replace', transient)
    monkeypatch.setattr(SR.time, 'sleep', delays.append)
    r = SleepReport(tmp_path, dry_run=False)
    with r.stage('fixture'):
        pass
    assert r.finish() == 0
    assert delays == [0.25, 0.25]
    assert 'persistence_error' not in r.data


@pytest.mark.parametrize('failure', ['replace', 'mkdir', 'finish'])
def test_report_io_failure_keeps_maintenance_running(command, vault, monkeypatch, failure, capsys):
    import cairn.sleep_report as SR
    real_replace = SR.os.replace
    calls = []
    def fail_replace(*args):
        calls.append(args)
        data = json.loads(Path(args[0]).read_text())
        if failure == 'replace' or data['completed_at'] is not None:
            raise PermissionError('fixture publication denied')
        return real_replace(*args)
    def fail_mkdir(*args, **kwargs):
        raise PermissionError('fixture report directory denied')
    monkeypatch.setattr(SR.time, 'sleep', lambda delay: None)
    if failure == 'mkdir':
        monkeypatch.setattr(Path, 'mkdir', fail_mkdir)
    else:
        monkeypatch.setattr(SR.os, 'replace', fail_replace)
    with pytest.raises(SystemExit) as err:
        M.cmd_sleep([])
    assert err.value.code == 1
    assert command == ['consolidate', 'prune', 'edges']
    out = capsys.readouterr().out
    assert 'saved report may be missing or incomplete' in out
    assert 'all stages succeeded' not in out


def test_run_reports_have_distinct_identity(tmp_path):
    a, b = SleepReport(tmp_path, dry_run=False), SleepReport(tmp_path, dry_run=True)
    assert a.path != b.path
    assert a.data['dry_run'] is False and b.data['dry_run'] is True


@pytest.mark.parametrize('contended', [False, True])
def test_real_downstream_stages_recover_synthetic_vault(vault, monkeypatch, contended):
    import cairn.consolidate as C
    monkeypatch.setattr(M, 'Vault', lambda: vault)
    peer = sqlite3.connect(vault.db_path)
    if contended:
        peer.execute("INSERT INTO marks VALUES('competing writer')")
        real_consolidate = C.consolidate
        def after_release(*args, **kwargs):
            assert not vault.conn.in_transaction
            peer.commit()
            return real_consolidate(*args, **kwargs)
        monkeypatch.setattr(C, 'consolidate', after_release)
    try:
        if contended:
            with pytest.raises(SystemExit) as err:
                M.cmd_sleep([])
            assert err.value.code == 1
        else:
            M.cmd_sleep([])
        r = report_for(vault)
        errors = [s['name'] for s in r['stages'] if s['status'] != 'ok']
        assert errors == (['embed'] if contended else [])
        assert next(s for s in r['stages'] if s['name'] == 'edges')['counts']['atlas'] >= 2
        # Real consolidation re-embeds after contention; real graph/atlas saves
        # placement. Remaining legitimate orphans are not a test failure.
        assert peer.execute("SELECT count(*) FROM nodes WHERE id LIKE 'fixture-%' AND embedding IS NULL").fetchone()[0] == 0
        assert peer.execute("SELECT count(*) FROM nodes WHERE id LIKE 'fixture-%' AND map_x IS NULL").fetchone()[0] == 0
        assert peer.execute("SELECT v FROM atlas_meta WHERE k='rev'").fetchone()[0] > 0
    finally:
        peer.close()
