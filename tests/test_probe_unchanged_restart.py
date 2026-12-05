import io,json,sys
from pathlib import Path
import pytest
import cairn.pending as pending
import cairn.vault as vault
from cairn import turn_hook

def test_restart_accounts_claim_with_unchanged_transcript(tmp_path,monkeypatch):
    monkeypatch.setenv('HOME',str(tmp_path));monkeypatch.setenv('USERPROFILE',str(tmp_path))
    monkeypatch.delenv('CAIRN_CAPTURE',raising=False)
    monkeypatch.setattr(vault,'VAULT_ROOT',tmp_path)
    monkeypatch.setattr(pending,'PENDING_DIR',tmp_path/'.cairn/pending_tools')
    record={'ts':'2026-10-29T00:00:00Z','tool':'unattributed-before-turn'}
    pending.append('s',record)
    entries=[{'type':'user','uuid':'00000000-0000-4000-8000-000000000001','timestamp':'2026-10-29T02:00:00Z','origin':{'kind':'human'},'message':{'role':'user','content':'please do this task'}},
             {'type':'assistant','uuid':'00000000-0000-4000-8000-000000000002','timestamp':'2026-10-29T02:00:10Z','message':{'role':'assistant','model':'m','content':[{'type':'text','text':'A reply long enough to clear the forty character capture threshold.'}]}}]
    transcript=tmp_path/'s.jsonl';transcript.write_text('\n'.join(map(json.dumps,entries)),encoding='utf-8')
    event=json.dumps({'session_id':'s','transcript_path':str(transcript)})
    cursor=tmp_path/'.cairn/capture_cursor_s.json'
    real_replace=turn_hook.os.replace
    injected = []
    def interrupted(src,dst):
        real_replace(src,dst)
        if Path(dst)==cursor:
            state=json.loads(cursor.read_text())
            if state['uuid']=='00000000-0000-4000-8000-000000000002' and not state['held']:
                injected.append(True)
                raise KeyboardInterrupt('crash after final cursor before claim accounting')
    monkeypatch.setattr(turn_hook.os,'replace',interrupted)
    monkeypatch.setattr(sys,'stdin',io.StringIO(event))
    with pytest.raises(KeyboardInterrupt):turn_hook.main()
    assert injected == [True], 'cursor fault injection must execute'
    assert pending.claim_files('s'), 'crash must leave the original claim'
    monkeypatch.setattr(turn_hook.os,'replace',real_replace)
    monkeypatch.setattr(sys,'stdin',io.StringIO(event))
    with pytest.raises(SystemExit):turn_hook.main()
    state=json.loads(cursor.read_text())
    assert any(record in h.get('tools',[]) for h in state['held']), 'unchanged-transcript restart skipped unaccounted claim'
    assert not pending.claim_files('s')
