"""Executor's ONE counted replay after terminal readback, then STOP.

Later launch authority is required to execute this script. No redirects, proxies,
automatic retries, raw response logs, native queue calls or direct vault writes.
The actual POST route requires same-origin + CSRF; neither check is bypassed.
"""
from contextlib import closing
import hashlib
import http.client
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

def require(ok,reason):
    if not ok:raise ValueError(reason)
def encoded(v):return json.dumps(v,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()
def small(p,cap=262144):
    with Path(p).open('rb') as f:raw=f.read(cap+1)
    require(len(raw)<=cap,'File bound exceeded.');return raw
def write_once(p,v):
    with p.open('xb') as f:f.write(encoded(v));f.flush();os.fsync(f.fileno())
def connect(path):
    db=sqlite3.connect(path.resolve().as_uri()+'?mode=ro',uri=True,timeout=2)
    db.row_factory=sqlite3.Row;db.execute('PRAGMA query_only=ON');return db
def exchange(method,path,body=None,headers=None):
    connection=http.client.HTTPConnection('127.0.0.1',56306,timeout=5)
    try:
        connection.request(method,path,body=body,headers=headers or {})
        response=connection.getresponse();raw=response.read(262145)
        require(len(raw)<=262144,'HTTP response bound exceeded.')
        return response.status,json.loads(raw)
    finally:connection.close()
def counts(outbox,vault,mid,test_id):
    with closing(connect(outbox)) as db:
        local={t:db.execute('SELECT count(*) FROM '+t+' WHERE message_id=?',(mid,)).fetchone()[0]
               for t in ('deliveries','events','observations','maintenance_trial_dispatch','maintenance_capture_intents','maintenance_capture_receipts')}
        local['messages']=db.execute('SELECT count(*) FROM messages WHERE id=?',(mid,)).fetchone()[0]
        collaboration=db.execute("SELECT value FROM metadata WHERE key='collaboration_id'").fetchone()[0]
    with closing(connect(vault)) as db:
        local['native_bindings']=db.execute('SELECT count(*) FROM turn_bindings WHERE session=?',('codex-'+test_id,)).fetchone()[0]
        local['native_nodes']=db.execute('SELECT count(*) FROM nodes WHERE session=?',('codex-'+test_id,)).fetchone()[0]
        local['owner_nodes']=db.execute('SELECT count(*) FROM nodes WHERE session=?',('ade-'+collaboration,)).fetchone()[0]
    return local
def reconstruct(outbox,mid):
    with closing(connect(outbox)) as db:
        row=db.execute('SELECT id,body,recipients,request_sha,origin,author FROM messages WHERE id=?',(mid,)).fetchone()
        require(row and row['origin']=='local_same_origin_ade' and row['author']=='Owner','Owner request missing.')
        require(db.execute('SELECT count(*) FROM messages').fetchone()[0]==1,'Expected exactly one saved message.')
        require(db.execute('SELECT count(*) FROM attachments WHERE message_id=?',(mid,)).fetchone()[0]==0,'Attachments refused.')
        conv=db.execute('SELECT conversation_id FROM message_conversations WHERE message_id=?',(mid,)).fetchone()
        payload=dict(id=row['id'],text=row['body'],recipients=json.loads(row['recipients']))
        canonical=dict(text=payload['text'],recipients=payload['recipients'],probe=False)
        if conv:
            extended=dict(canonical,attachments=[],conversation_id=conv[0])
            if hashlib.sha256(encoded(extended)).hexdigest()==row['request_sha']:
                payload.update(attachments=[],conversation_id=conv[0]);canonical=extended
        require(hashlib.sha256(encoded(canonical)).hexdigest()==row['request_sha'],'Exact request could not be reconstructed.')
        return payload
def main(packet):
    packet=Path(packet).resolve();plan=json.loads(small(packet/'proposal.json'))
    require(plan.get('schema')=='ade-fixed-test-proposal/1','Wrong proposal schema.')
    scope=plan['runtime'];launch=dict(scope['launch']);root=Path(launch['config']).parent
    require(launch['port']==56306 and Path(launch['stop_file'])==root/'STOP','Wrong replay destination.')
    own=Path(__file__).resolve();require(hashlib.sha256(own.read_bytes()).hexdigest()==dict(scope['package']).get(str(own)),'Replay helper is not pinned in native scope.')
    require(not (root/'STOP').exists(),'Trial already stopped.')
    result=dict(state='REFUSED',actor='synthetic-reviewer',post_attempts=0)
    try:
        saved=json.loads(small(root/'saved.json'));terminal=json.loads(small(root/'terminal.json'))
        reservation=json.loads(small(root/'launch-once.json'));config=json.loads(small(launch['config']))
        require(hashlib.sha256(small(launch['config'])).hexdigest()==scope['config_sha256'],'Runtime config changed.')
        # Scope.body is canonical JSON with sorted keys, matching owner_admission.
        require(hashlib.sha256(json.dumps(scope,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()==reservation['scope'],'Reservation scope mismatch.')
        require(time.time()<reservation['observe_until'] and time.monotonic()<saved['lease_deadline_monotonic'],'Trial lease expired.')
        require(saved['request_id']==terminal['request_id'] and terminal['proof']['state']=='CAPTURED','Verified terminal readback required.')
        mid=saved['request_id'];outbox=root/'messaging-state/messages.sqlite3';vault=Path(config['cairn_capture']['vault_path'])
        payload=reconstruct(outbox,mid)
        require(payload['text']==plan['message'] and payload['recipients']==['codex'],'Approved request differs.')
        test_id=plan['recipient']['native_id'];require(test_id=='00000000-0000-4000-8000-000000000001','Wrong TEST recipient.')
        before=counts(outbox,vault,mid,test_id)
        status,snapshot=exchange('GET','/api/messages')
        require(status==200 and snapshot.get('schema')=='ade-messages/1','Snapshot unavailable.')
        require(any(m.get('id')=='codex' and m.get('native_id')==test_id for m in snapshot.get('members',[])),'Snapshot recipient mismatch.')
        token=snapshot.get('csrf');require(isinstance(token,str) and token,'CSRF token missing.')
        write_once(root/'replay-client-intent.json',dict(request_id=mid,wall=time.time(),before=before))
        result.update(request_id=mid,post_attempts=1)
        status,response=exchange('POST','/api/messages/send',encoded(payload),{'Origin':'http://127.0.0.1:56306','Content-Type':'application/json','X-ADE-CSRF':token})
        require(status==202 and response.get('id')==mid and response.get('state')=='SAVED','Replay POST failed; no retry.')
        after=counts(outbox,vault,mid,test_id);require(after==before,'Replay changed scoped row counts.')
        receipt=json.loads(small(root/'replay.json'));require(receipt['request_id']==mid,'Counted replay receipt missing.')
        result.update(state='PASS',before=before,after=after)
    except Exception as exc:
        result.update(state='HOLD',reason_type=type(exc).__name__)
        raise
    finally:
        try:write_once(root/'replay-client-receipt.json',result)
        finally:
            with (root/'STOP').open('ab') as f:f.write(b'Executor replay attempt complete; no retry.\n');f.flush();os.fsync(f.fileno())
if __name__=='__main__':
    if len(sys.argv)!=2:raise SystemExit('Needs the exact approved packet directory.')
    try:main(sys.argv[1])
    except Exception as exc:raise SystemExit('Replay held: '+type(exc).__name__+'; inspect metadata receipt; no retry.') from None
