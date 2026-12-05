import io
import json
import sys
import uuid

import pytest

from cairn import hook, pending
from cairn.redact import scrub
from cairn.tool_evidence import native_digest, redact_tool_calls
from cairn.vault import MicroNode, Vault
from test_capture_mid_turn import _stop, _ts, agent, cursor, iso, owner, turns


NATIVE = 'toolu_01Az4BK9c8JwDq62hH7fX3Mv'
SID = 's-mid'
OBS = '6450baab-04ff-4094-9727-65dbc4125236'


def source_call(ident=NATIVE, name='Bash', session=SID, payload=None):
    entry = agent(str(uuid.uuid4()), '', sec=2)
    entry['sessionId'] = session
    entry['message']['content'] = [{'type': 'tool_use', 'id': ident, 'name': name,
                                    'input': payload if payload is not None else {'command': 'echo ' + NATIVE}}]
    return entry


def post(monkeypatch, ident=NATIVE, **fields):
    event = dict(session_id=SID, tool_name='Bash', tool_use_id=ident,
                 timestamp=_ts(4), tool_input={'command': 'echo ' + NATIVE},
                 tool_response={'stdout': NATIVE}, **fields)
    monkeypatch.setattr(sys, 'stdin', io.StringIO(json.dumps(event)))
    try:
        hook.main()
    except SystemExit as exc:
        assert exc.code in (0, None)
    return pending.read(SID)[-1]


def transcript(*calls):
    return [owner(str(uuid.uuid4()), 'Please check this: ' + NATIVE), *calls,
            agent(str(uuid.uuid4()), 'Done checking ' + NATIVE, sec=10)]


@pytest.mark.parametrize(('case', 'expected'), [
    ('main', 'bound'), ('reemitted', 'bound'), ('name conflict', 'unbound:disputed'),
    ('input conflict', 'unbound:disputed'), ('wrong name', 'unbound:no_match'),
    ('other session', 'unbound:no_match'), ('outside turn', 'unbound:no_match'),
    ('missing', 'unbound:no_match'), ('subagent', 'unbound:subagent'),
    ('wrong input', 'unbound:input_mismatch'),
    ('invalid', 'unbound:invalid_or_missing'), ('legacy', 'unbound:legacy'),
])
def test_hook_to_sqlite(tmp_path, monkeypatch, case, expected):
    call = source_call(name='Read' if case == 'wrong name' else 'Bash',
                       session='other' if case == 'other session' else SID,
                       payload={'command':'other'} if case == 'wrong input' else None)
    calls = [] if case in ('missing', 'outside turn') else [call]
    if case in ('reemitted', 'name conflict', 'input conflict'):
        calls.append(source_call(name='Read' if case == 'name conflict' else 'Bash',
                                 payload={'command':'other'} if case == 'input conflict' else None))
    record = post(monkeypatch, ident=(NATIVE + '-suffix') if case == 'invalid' else NATIVE,
                  **({'agent_id': 'child'} if case == 'subagent' else {}))
    assert NATIVE not in json.dumps(record)
    if case == 'legacy':
        record.pop('native_id_candidate')
        pending.buffer_path(SID).write_text(json.dumps(record) + '\n', encoding='utf-8')
    if case == 'outside turn':
        earlier = transcript(call)
        # Already committed transcript and cursor precede the new opener.
        pending.buffer_path(SID).unlink()
        _stop(tmp_path, monkeypatch, earlier)
        pending.append(SID, record)
    else:
        earlier = []
    entries = earlier + transcript(*calls)
    _stop(tmp_path, monkeypatch, entries)
    saved = turns(tmp_path, 'agent')[-1]
    tool, = json.loads(saved['tool_calls'])
    assert tool['id_binding'] == expected
    assert tool['tool_use_id'] == (NATIVE if expected == 'bound' else None)
    assert tool['observation_id'] == record['observation_id']
    assert 'native_id_candidate' not in tool
    assert tool['input']['value']['command'] == 'echo ' + scrub(NATIVE)
    assert NATIVE not in tool['preview'] and NATIVE not in tool['query']
    assert NATIVE not in saved['query']
    assert cursor(tmp_path)['fails'] == 0 and cursor(tmp_path)['held'] == []
    assert not pending.claim_files(SID)
    # A replay of the same claim after the committed row remains idempotent.
    claim = pending.buffer_path(SID).with_suffix('.jsonl.claim-replay')
    claim.write_text(json.dumps(record) + '\n', encoding='utf-8')
    _stop(tmp_path, monkeypatch, entries)
    assert not claim.exists() and cursor(tmp_path)['held'] == []
    assert len(turns(tmp_path, 'agent')) == 1 + bool(earlier)
    if expected == 'bound':
        record['observation_id'] = str(uuid.uuid4())
        claim.write_text(json.dumps(record) + '\n', encoding='utf-8')
        _stop(tmp_path, monkeypatch, entries)
        assert not claim.exists() and cursor(tmp_path)['held'] == []
        assert len(turns(tmp_path, 'agent')) == 1


def test_held_claim_contains_no_native_id(tmp_path, monkeypatch):
    record = post(monkeypatch)
    record['ts'] = _ts(20)
    pending.buffer_path(SID).write_text(json.dumps(record) + '\n', encoding='utf-8')
    _stop(tmp_path, monkeypatch, transcript(source_call()))
    held, = cursor(tmp_path)['held']
    tool, = held['tools']
    assert tool['id_binding'] == 'unbound:unattributed'
    assert tool['observation_id'] == record['observation_id'] and NATIVE not in json.dumps(held)


@pytest.mark.parametrize('kind', ['conversation_turn', 'insight', 'import'])
def test_ordinary_vault_writer_preserves_redaction(tmp_path, kind):
    db = Vault(db_path=tmp_path/'ordinary.db')
    raw = dict(observation_id=OBS, tool_use_id=NATIVE, id_binding='bound',
               nested={'tool_use_id':NATIVE})
    node = db.write(MicroNode(kind=kind, session=SID, query=NATIVE, output_preview=NATIVE,
                              tags=[NATIVE], tool_calls=json.dumps([raw])))
    row = db.conn.execute('SELECT * FROM nodes WHERE id=?', (node.id,)).fetchone()
    assert scrub(NATIVE) == '[REDACTED:HIGH_ENTROPY]'
    for key in ('query', 'output_preview', 'episodic_text', 'tags', 'tool_calls'):
        assert NATIVE not in row[key]


def test_structural_restore_is_exact_and_rejects_duplicate_slots():
    valid = dict(observation_id=OBS, tool_use_id=None, id_binding='bound', nested={'tool_use_id':NATIVE})
    def redact(rows, ident=NATIVE):
        return json.loads(redact_tool_calls(json.dumps(rows), {OBS:ident}, scrub))
    restored, = redact([valid])
    assert restored['tool_use_id'] == NATIVE and restored['nested']['tool_use_id'] == scrub(NATIVE)
    assert all(r['tool_use_id'] is None for r in redact([valid, valid]))
    assert redact([valid], NATIVE + '0')[0]['id_binding'] == 'unbound:write_validation'
    assert redact([dict(valid, tool_use_id='other')])[0]['tool_use_id'] is None
    assert native_digest(NATIVE + '\n') is None
