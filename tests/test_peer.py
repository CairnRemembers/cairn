"""Synthetic vaults and mocked native queues; never sends to a real chat."""
import argparse
import io
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

from cairn import peer
from cairn.vault import MicroNode, Vault

ME = 'local_12345678-1234-4567-8901-123456789abc'
ALIAS = '22345678-1234-4567-8901-123456789abc'
SENDER = '32345678-1234-4567-8901-123456789abc'
OTHER = '42345678-1234-4567-8901-123456789abc'
NODE = '123abc456def'


def note(sender=SENDER, to=ME, notify='YES', work='Review'):
    return (f'WORK: {work}\nFROM: Codex ({sender})\nTO: Claude ({to})\n'
            f'NOTIFY: {notify}\nRETURN_REQUIRED: YES\n---\nSynthetic review ready.')


def row(text=None, **kwargs):
    return dict(kind='open_item', agent_role='worker', status='active',
                session='synthetic', query=note() if text is None else text, **kwargs)


def matches(value, work=None):
    return peer.eligible(value, frozenset((ME, ALIAS)), frozenset((SENDER,)), work)


@pytest.mark.parametrize('replacement', [
    {'kind': 'conversation_turn'}, {'kind': 'tool_call'}, {'agent_role': 'curator'},
    {'agent_role': 'consolidator'}, {'status': 'void'}, {'session': 'consolidation-2026-12-09'},
    {'query': note(sender=ME)}, {'query': note(sender=SENDER+'; '+ALIAS)},
    {'query': note(sender=OTHER)}, {'query': note(to=OTHER)}, {'query': note(notify='NO')},
    {'query': 'Quoted note:\n'+note()}, {'query': '[consolidated x2]\n'+note()},
    {'query': '> '+note()}, {'query': '\n'+note()},
])
def test_exclusions(replacement):
    value=row(); value.update(replacement)
    assert not matches(value)


def test_exact_ids_aliases_and_optional_work():
    assert matches(row()) and matches(row(note(to=ALIAS)))
    assert matches(row(), 'Review') and not matches(row(), 'review')
    assert matches(row(note(work='Different task')))  # No --work filter by default.
    for invalid in ('prefix-'+ME, ME+'-suffix'):
        with pytest.raises(ValueError): matches(row(note(to=invalid)))


@pytest.mark.parametrize('text', [
    note().replace('NOTIFY: YES\n', ''), note().replace('NOTIFY: YES','NOTIFY: yes'),
    note().replace('---', 'TO: '+ME+'\n---'), note().replace('---','BODY: value\n---'),
    note().replace('---',' ---'), note().replace('FROM: Codex ('+SENDER+')','FROM: short-id'),
    note().replace(ME, '[REDACTED:HIGH_ENTROPY]'), note().replace('Review', 'Review\t'),
    note().replace('---','REPLY_TO: bad-id\n---'), 'WORK: '+('x'*8200)+'\n---',
])
def test_malformed_headers_fail_visibly(text):
    with pytest.raises(ValueError): matches(row(text))


@pytest.mark.parametrize('value', ['local_12345678', 'Bob', '', ME+',', ME+'-x'])
def test_cli_refuses_partial_ids(value):
    with pytest.raises(argparse.ArgumentTypeError): peer.identities(value)


def test_cli_validation(capsys):
    assert peer.identities(ME+','+ALIAS) == {ME, ALIAS}
    assert peer.cursor('now') == 'now' and peer.cursor('0') == 0
    for bad in ('-1', '1.5', '01', str(2**63)):
        with pytest.raises(argparse.ArgumentTypeError): peer.cursor(bad)
    assert peer.main(['wait','--me',ME,'--from',ME,'--after','now']) == 2
    assert 'overlap' in capsys.readouterr().err


@pytest.fixture
def vault(tmp_path):
    v=Vault(tmp_path/'vault.db')
    yield v
    v.conn.close()


def write(vault, text=None, **kwargs):
    return vault.write(MicroNode(session='synthetic-peer', kind='open_item',
                                query=note() if text is None else text, **kwargs))


def args(vault, after):
    return SimpleNamespace(db=vault.db_path, after=after, me=frozenset((ME,ALIAS)),
                           senders=frozenset((SENDER,)), work=None)


def test_real_redactor_roundtrip_and_read_only(vault):
    from cairn.redact import redact
    cleaned,hits=redact(note())
    assert cleaned == note(), hits
    node=write(vault)
    stored=vault.conn.execute('SELECT * FROM nodes WHERE id=?',(node.id,)).fetchone()
    assert matches(stored)
    before=[tuple(r) for r in vault.conn.execute('SELECT * FROM nodes')]
    reader=Vault(vault.db_path,read_only=True)
    try:
        assert reader.conn.execute('PRAGMA query_only').fetchone()[0] == 1
        with pytest.raises(sqlite3.OperationalError): reader.conn.execute('DELETE FROM nodes')
        found,cur,_=peer.scan(reader.conn,0,{ME},{SENDER})
        assert found == [node.id]
        assert peer.scan(reader.conn,cur,{ME},{SENDER})[0] == []
        assert peer.scan(reader.conn,0,{ME},{SENDER})[0] == [node.id]  # Crash before acknowledgement.
    finally: reader.conn.close()
    assert [tuple(r) for r in vault.conn.execute('SELECT * FROM nodes')] == before


def test_now_arm_boundary_and_stateless_rearm(vault):
    old=write(vault); out=io.StringIO(); emitted=[]
    def arrive(_):
        assert 'READY ' in out.getvalue()  # Ring only after READY.
        emitted.append(write(vault).id)
    peer.wait(args(vault,'now'), output=out, sleep=arrive)
    assert 'DOORBELL '+old.id not in out.getvalue()
    assert 'DOORBELL '+emitted[0] in out.getvalue()
    cur=int(out.getvalue().split('LAST_ROWID=')[1].strip())
    assert peer.scan(vault.conn,cur,{ME},{SENDER})[0] == []
    fresh=write(vault)
    second=io.StringIO();peer.wait(args(vault,cur),output=second,sleep=lambda _:pytest.fail('unexpected wait'))
    assert 'DOORBELL '+fresh.id in second.getvalue()


def test_batches_many_notes_and_ignored_rows(vault):
    ids=[]
    for i in range(270):
        ids.append(write(vault, note(notify='YES' if i in (254,255,256,269) else 'NO')).id)
    found,cur,more=peer.scan(vault.conn,0,{ME},{SENDER})
    assert more and found == ids[254:256]
    found2,cur2,more=peer.scan(vault.conn,cur,{ME},{SENDER})
    assert not more and found2 == [ids[256],ids[269]] and cur2>cur


def test_rejected_header_logs_reason_without_body(vault):
    write(vault,note().replace(ME,'[REDACTED:HIGH_ENTROPY]'))
    messages=[]
    assert peer.scan(vault.conn,0,{ME},{SENDER},warn=messages.append)[0] == []
    assert 'redacted routing identity' in messages[0] and 'Synthetic review' not in messages[0]


def test_missing_vault_never_created(tmp_path,capsys):
    path=tmp_path/'absent'/'vault.db'
    assert peer.main(['wait','--me',ME,'--from',SENDER,'--after','now','--db',str(path)]) == 2
    assert not path.parent.exists()


def test_future_cursor_and_cancel(vault):
    with pytest.raises(ValueError,match='ahead'): peer.wait(args(vault,999),output=io.StringIO())
    def interrupt(_): raise KeyboardInterrupt
    with pytest.raises(KeyboardInterrupt): peer.wait(args(vault,'now'),output=io.StringIO(),sleep=interrupt)
    # Receiver's finally closes its connection; the writable fixture remains independent.
    assert vault.conn.execute('SELECT COUNT(*) FROM nodes').fetchone()[0] == 0


def test_busy_is_bounded_and_errors_fail(monkeypatch,vault):
    calls=[]
    def locked(*a,**k): calls.append(1); raise sqlite3.OperationalError('database is locked')
    monkeypatch.setattr(peer,'scan',locked)
    with pytest.raises(sqlite3.OperationalError):peer.wait(args(vault,0),output=io.StringIO(),sleep=lambda _:None)
    assert len(calls) == 3


def test_resolver_uses_executable_not_latest_directory(tmp_path):
    root=tmp_path/'OpenAI/Codex/bin';good=root/'older';bad=root/'newest';good.mkdir(parents=True);bad.mkdir()
    exe=good/'codex.exe';exe.write_bytes(b'synthetic, never executed');(bad/'rg.exe').write_bytes(b'not codex')
    assert peer.resolve_codex(which=lambda _:None,environ={'LOCALAPPDATA':str(tmp_path)}) == exe.resolve()
    assert peer.resolve_codex(which=lambda _:str(exe),environ={}) == exe.resolve()
    with pytest.raises(ValueError):peer.resolve_codex(which=lambda _:None,environ={})


def test_ring_is_one_queue_not_a_second_writer():
    calls=[];out=io.StringIO()
    def run(argv,**options):calls.append((argv,options));return SimpleNamespace(returncode=0)
    peer.ring_codex(SENDER,NODE,run=run,resolve=lambda:Path('C:/Codex App/codex.exe'),output=out)
    assert calls[0][0][1:] == ['queue','--help']
    assert calls[1][0][1:4] == ['queue','--thread',SENDER]
    assert all(c[1]['shell'] is False and c[1]['timeout']==30 for c in calls)
    assert all('--resume' not in c[0] for c in calls)
    assert 'queued (not read)' in out.getvalue()


@pytest.mark.parametrize('thread,node',[(ME,NODE),(SENDER,'bad;command'),('prefix-'+SENDER,NODE)])
def test_ring_invalid_identifiers_never_executes(thread,node):
    with pytest.raises(ValueError):peer.ring_codex(thread,node,resolve=lambda:pytest.fail('resolved bad input'))


def test_queue_failures_never_claim_delivery():
    out=io.StringIO()
    with pytest.raises(ValueError,match='no usable queue'):
        peer.ring_codex(SENDER,NODE,resolve=lambda:Path('codex.exe'),output=out,
                        run=lambda *a,**k:SimpleNamespace(returncode=2))
    codes=iter((0,7))
    with pytest.raises(ValueError,match='delivery unconfirmed'):
        peer.ring_codex(SENDER,NODE,resolve=lambda:Path('codex.exe'),output=out,
                        run=lambda *a,**k:SimpleNamespace(returncode=next(codes)))
    assert not out.getvalue()


def test_cli_loads_without_site_packages():
    result=subprocess.run([sys.executable,'-S','-B','-m','cairn','peer','--help'],
                          capture_output=True,text=True,timeout=15)
    assert result.returncode == 0,result.stderr
    assert 'ring-codex' in result.stdout
