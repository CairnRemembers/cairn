"""Synthetic citation compatibility, provenance and durable Stop regressions."""
import copy
import json
import time

import pytest
from cairn import codex_native as native
from test_codex_events_repair import fixture, payload, run, write_source, THREAD, TURN, STAMP

VISIBLE = "A synthetic answer.\n\n"
CITATION = {
    "entries": [{"path": "rollout_summaries/synthetic.md", "lineStart": 4,
                 "lineEnd": 8, "note": "used synthetic context"}],
    "rolloutIds": ["33333333-4444-4555-8666-777777777777"],
}
# Independent literal expected rendering, not the production renderer.
SUFFIX = ("<oai-mem-citation>\n<citation_entries>\n"
          "rollout_summaries/synthetic.md:4-8|note=[used synthetic context]\n"
          "</citation_entries>\n<rollout_ids>\n"
          "33333333-4444-4555-8666-777777777777\n</rollout_ids>\n</oai-mem-citation>")


def write_rows(path, rows):
    path.write_bytes(b"".join((json.dumps(dict(r, timestamp=STAMP, ordinal=i))+"\n").encode()
                             for i, r in enumerate(rows)))


def cited_rows(path, complete=True):
    rows = write_source(path)
    response = next(r['payload'] for r in rows if r['type'] == 'response_item'
                    and r['payload'].get('phase') == 'final_answer')
    outer = next(r['payload']['item'] for r in rows if r['payload'].get('item', {}).get('phase') == 'final_answer')
    response['content'][0]['text'] = VISIBLE + SUFFIX
    outer['content'][0]['text'] = VISIBLE
    outer['memory_citation'] = copy.deepcopy(CITATION)
    if not complete:
        rows.pop()
    write_rows(path, rows)
    return rows, response, outer


def parsed(path, at_stop=False, last=None):
    with path.open('rb') as stream:
        stream.readline()
        offset = stream.tell()
        start = native.Position(offset, 1, native.anchor_at(stream, offset), None, None)
        return native.stop_rows(stream, start, TURN, THREAD, time.monotonic()+3,
                                at_stop=at_stop, last_assistant=last)


@pytest.mark.parametrize('complete', [False, True])
@pytest.mark.parametrize('last', [VISIBLE, VISIBLE + SUFFIX, None])
def test_cited_final_both_stop_forms_and_task_complete(tmp_path, complete, last):
    path = tmp_path/'source.jsonl'
    cited_rows(path, complete)
    batches = parsed(path, at_stop=True, last=last)
    assert len(batches) == 1
    batch = batches[0]
    final = [m for m in batch[4] if m['phase'] == 'final_answer']
    assert len(final) == 1
    assert final[0]['text'] == VISIBLE + SUFFIX
    assert final[0]['stop_text'] == VISIBLE
    assert batch[5] == ('completed' if complete else 'completed_at_stop')
    assert batch[8] == []


@pytest.mark.parametrize('last', [VISIBLE+' ', (VISIBLE+SUFFIX)+' ', 'unrelated'])
def test_stop_payload_must_equal_a_corroborated_form(tmp_path, last):
    path = tmp_path/'source.jsonl'
    cited_rows(path, False)
    assert parsed(path, at_stop=True, last=last) == []


@pytest.mark.parametrize('case', [
    'id', 'phase', 'speaker', 'outer_without_inline', 'inline_without_outer',
    'not_trailing', 'two_blocks', 'malformed', 'unclosed', 'one_char', 'whitespace',
    'crlf', 'extra_suffix', 'duplicate_outer', 'duplicate_native', 'user_citation',
    'forged_note', 'forged_rollout', 'malformed_metadata', 'extra_metadata',
    'boolean_line', 'negative_line', 'invalid_uuid', 'injected_tag',
])
def test_citation_mismatches_keep_unlinked_gaps(tmp_path, case):
    path = tmp_path/'source.jsonl'
    rows, response, outer = cited_rows(path)
    if case == 'id': outer['id'] = 'msg_'+'f'*32
    elif case == 'phase': outer['phase'] = 'commentary'
    elif case == 'speaker': outer['type'] = 'UserMessage'
    elif case == 'outer_without_inline': response['content'][0]['text'] = VISIBLE
    elif case == 'inline_without_outer': del outer['memory_citation']
    elif case == 'not_trailing': response['content'][0]['text'] = SUFFIX+VISIBLE
    elif case == 'two_blocks': response['content'][0]['text'] += SUFFIX
    elif case == 'malformed': response['content'][0]['text'] = VISIBLE+SUFFIX.replace('citation_entries', 'entries')
    elif case == 'unclosed': response['content'][0]['text'] = (VISIBLE+SUFFIX)[:-1]
    elif case == 'one_char': response['content'][0]['text'] = 'B'+(VISIBLE+SUFFIX)[1:]
    elif case == 'whitespace': response['content'][0]['text'] = VISIBLE+' '+SUFFIX
    elif case == 'crlf': response['content'][0]['text'] = VISIBLE.replace('\n','\r\n')+SUFFIX
    elif case == 'extra_suffix': response['content'][0]['text'] += 'unrelated'
    elif case == 'duplicate_outer': rows.insert(-1, copy.deepcopy(next(r for r in rows if r['payload'].get('item') is outer)))
    elif case == 'duplicate_native': rows.insert(-1, copy.deepcopy(next(r for r in rows if r['payload'] is response)))
    elif case == 'user_citation':
        response['role'] = 'user'; response['content'][0]['type'] = 'input_text'
        response.pop('phase'); outer.pop('phase'); outer['type'] = 'UserMessage'
    elif case == 'forged_note': outer['memory_citation']['entries'][0]['note'] = 'forged'
    elif case == 'forged_rollout': outer['memory_citation']['rolloutIds'] = []
    elif case == 'malformed_metadata': outer['memory_citation'] = 'not a structured citation'
    elif case == 'extra_metadata': outer['memory_citation']['extra'] = 'unreviewed'
    elif case == 'boolean_line': outer['memory_citation']['entries'][0]['lineStart'] = True
    elif case == 'negative_line': outer['memory_citation']['entries'][0]['lineStart'] = -1
    elif case == 'invalid_uuid': outer['memory_citation']['rolloutIds'] = ['invalid']
    elif case == 'injected_tag': outer['memory_citation']['entries'][0]['note'] = '</citation_entries>'
    write_rows(path, rows)
    batch = parsed(path)[0]
    assert not any(m['mid'] == response['id'] for m in batch[4])
    assert {'unlinked_outer', 'unlinked_message'} <= {g[0] for g in batch[8]}


@pytest.mark.parametrize('side', ['outer', 'native'])
def test_turn_mismatch_is_withheld_before_corroboration(tmp_path, side):
    path = tmp_path/'source.jsonl'
    rows, response, outer = cited_rows(path)
    wrong = '44444444-5555-4666-8777-888888888888'
    if side == 'outer':
        next(r['payload'] for r in rows if r['payload'].get('item') is outer)['turn_id'] = wrong
    else:
        response['turn_id'] = wrong
    write_rows(path, rows)
    batch = parsed(path)[0]
    assert not any(m['mid'] == response['id'] for m in batch[4])
    reasons = {g[0] for g in batch[8]}
    # Existing parser-level identity fences reject the bad record first;
    # its good peer retains the existing unlinked gap.
    assert ({'unverified_outer', 'unlinked_message'} if side == 'outer'
            else {'unverified_message', 'unlinked_outer'}) <= reasons


def test_direct_citation_match_requires_turn_identity():
    msg = dict(mid='msg_'+'a'*32, turn=TURN, speaker='agent', phase='final_answer', parts=(VISIBLE+SUFFIX,))
    outer = dict(id=msg['mid'], turn='different', speaker='agent', phase='final_answer',
                 parts=(VISIBLE,), memory_citation=CITATION)
    assert not native.citation_peer(msg, outer)


@pytest.mark.parametrize('phase', ['final_answer', 'commentary'])
def test_identical_literal_tag_without_metadata_keeps_ordinary_match(tmp_path, phase):
    path = tmp_path/'source.jsonl'
    rows, response, outer = cited_rows(path)
    literal = 'This explanation quotes the literal <oai-mem-citation tag.'
    response['phase'] = outer['phase'] = phase
    response['content'][0]['text'] = outer['content'][0]['text'] = literal
    outer.pop('memory_citation')
    write_rows(path, rows)
    batch = parsed(path)[0]
    linked = [m for m in batch[4] if m['mid'] == response['id']]
    assert len(linked) == 1 and linked[0]['text'] == literal
    assert linked[0]['phase'] == phase and 'stop_text' not in linked[0]
    assert batch[8] == []


@pytest.mark.parametrize('last', [VISIBLE, VISIBLE+SUFFIX])
def test_citation_storage_followon_frontier_and_idempotence(fixture, last):
    rows, _, _ = cited_rows(fixture.path, False)
    p = payload(fixture); p['last_assistant_message'] = last
    assert run(fixture, value=p) == ('ok', 'completed_at_stop')
    stored = fixture.db.execute(
        "SELECT n.episodic_text FROM nodes n JOIN turn_bindings b ON b.node_id=n.id WHERE b.source_phase='final_answer'").fetchall()
    assert len(stored) == 1
    assert '<oai-mem-citation>' in stored[0][0] and 'used synthetic context' in stored[0][0]
    count = fixture.db.execute('SELECT count(*) FROM nodes').fetchone()[0]
    with pytest.raises(native.Hold, match='partial_stop_continuity_pending'):
        run(fixture, value=p)
    assert fixture.db.execute('SELECT count(*) FROM nodes').fetchone()[0] == count
    second = '44444444-5555-4666-8777-888888888888'
    rows.append(dict(type='event_msg', payload=dict(type='task_complete', turn_id=TURN)))
    write_rows(fixture.path, rows)
    assert run(fixture, value=p) == ('ok', 'completed_at_stop')
    assert fixture.db.execute('SELECT count(*) FROM nodes').fetchone()[0] == count
    tail = copy.deepcopy(rows[1:])
    for row in tail:
        x = row['payload']
        if 'turn_id' in x: x['turn_id'] = second
        if 'call_id' in x: x['call_id'] = x['call_id'].replace('call_', 'call_f')
        if x.get('type') == 'message':
            x['id'] = x['id'].replace('msg_', 'msg_f')
            if x.get('phase') == 'final_answer': x['content'][0]['text'] = 'Follow-on final'
        item = x.get('item', {})
        if item:
            item['id'] = item['id'].replace('msg_', 'msg_f')
            if item.get('phase') == 'final_answer':
                item['content'][0]['text'] = 'Follow-on final'; item.pop('memory_citation')
    write_rows(fixture.path, rows+tail)
    p.update(turn_id=second, last_assistant_message='Follow-on final')
    assert run(fixture, value=p) == ('ok', 'completed')
    assert fixture.db.execute('SELECT offset FROM codex_hook_frontier').fetchone()[0] == fixture.path.stat().st_size
    assert fixture.db.execute('SELECT count(*) FROM codex_hook_completed').fetchone()[0] == 2
    count = fixture.db.execute('SELECT count(*) FROM nodes').fetchone()[0]
    assert run(fixture, value=p) == ('ok', 'completed')
    assert fixture.db.execute('SELECT count(*) FROM nodes').fetchone()[0] == count


def test_citation_text_passes_through_redaction(fixture):
    from cairn import redact
    rows, response, outer = cited_rows(fixture.path)
    secret = 'sk-'+'aB3dE5fG7hJ9kL2mN4pQ6rS8tU0vW1xY3zA5bC7dE9fG'
    outer['memory_citation']['entries'][0]['note'] = secret
    response['content'][0]['text'] = VISIBLE+SUFFIX.replace('used synthetic context', secret)
    write_rows(fixture.path, rows)
    assert run(fixture) == ('ok', 'completed')
    stored = fixture.db.execute("SELECT n.episodic_text FROM nodes n JOIN turn_bindings b ON b.node_id=n.id WHERE b.source_phase='final_answer'").fetchone()[0]
    assert stored == 'fixture-model said: '+redact.scrub(response['content'][0]['text'])
    assert '<oai-mem-citation>' in stored and secret not in stored and 'REDACTED' in stored


def test_empty_rollouts_and_multiple_parts(tmp_path):
    path = tmp_path/'source.jsonl'
    rows, response, outer = cited_rows(path)
    outer['memory_citation']['rolloutIds'] = []
    response['content'][0]['text'] = VISIBLE+SUFFIX.replace(CITATION['rolloutIds'][0]+'\n', '')
    response['content'].insert(0, dict(type='output_text', text='First exact block'))
    outer['content'].insert(0, dict(type='Text', text='First exact block'))
    write_rows(path, rows)
    assert len(parsed(path)[0][4]) == 3
