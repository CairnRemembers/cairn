"""Read-only, fail-closed handoff and archive evidence for this collaboration."""
import hashlib
import json
import sqlite3
from pathlib import Path

from canonical_text import body_sql

def receipt_roots(bindings):
    from codex_frontier import resolve_source
    roots=set()
    allowed=(Path.home()/'Documents/Codex').resolve()
    for b in bindings.values():
        if b.get('kind')!='codex_queue':continue
        try:
            _,head=resolve_source(b['transcript'],b['native_id'])
            root=Path(head['cwd']).resolve()
            if root.is_relative_to(allowed):roots.add(root)
        except (OSError,ValueError,KeyError):continue
    return sorted(roots)

TERMINAL = {'REPLIED','NOT_SENT','UNAVAILABLE','INTERRUPTED'}

def session(b):
    return 'codex-'+b['native_id'] if b['kind']=='codex_queue' else b.get('transcript_session')

def recovery(path, raw, r, old, new, collaboration):
    """Verify a timeout using a hash-bound, append-only recovery supplement."""
    suffix=path.name.removeprefix('CUTOVER-RECEIPT-')
    recovered_raw=path.with_name('CUTOVER-RECOVERY-VERIFIED-'+suffix).read_bytes()
    recovered=json.loads(recovered_raw)
    proof=json.loads(path.with_name('CUTOVER-RECOVERY-BINDING-'+suffix).read_bytes())
    if not isinstance(recovered,dict) or not isinstance(proof,dict):return None
    if recovered.get('state')!='LIVE_BINDING_VERIFIED' or proof.get('state')!='LIVE_BINDING_VERIFIED':return None
    expected={'receipt_sha256':hashlib.sha256(raw).hexdigest(), 'recovery_sha256':hashlib.sha256(recovered_raw).hexdigest(),
              'old_config_sha256':r.get('old_config_sha256'), 'config_sha256':r.get('candidate_sha256'),
              'collaboration_id':collaboration,
              'old_native_ids':{s:old['members'][s]['native_id'] for s in ('codex','claude')},
              'new_native_ids':{s:new['members'][s]['native_id'] for s in ('codex','claude')}}
    if any(proof.get(k)!=v for k,v in expected.items()):return None
    members=recovered.get('members')
    if not isinstance(members,list) or len(members)!=2 or not all(isinstance(m,dict) for m in members):return None
    if {m['id']:m['native_id'] for m in members}!=expected['new_native_ids']:return None
    return recovered.get('at')

def receipts(app, messages, bindings, roots=None):
    roots=receipt_roots(bindings) if roots is None else roots
    configs={}
    for root in roots:
        for path in (root/'work').glob('*config*.json'):
            try:
                raw=path.read_bytes(); configs[hashlib.sha256(raw).hexdigest()]=json.loads(raw)
            except (OSError,ValueError):pass
    edges=[]
    for root in roots:
        for path in (root/'outputs').glob('CUTOVER-RECEIPT-*.json'):
            try:
                raw=path.read_bytes();r=json.loads(raw)
                if r.get('collaboration_id')!=app.collaboration_id:continue
                old=configs.get(r.get('old_config_sha256')); new=configs.get(r.get('candidate_sha256'))
                at=r.get('at')
                if r.get('state')=='NEEDS_RECOVERY':
                    if not old or not new or 'old_native_id' in r:continue
                    recovered_at=recovery(path,raw,r,old,new,app.collaboration_id)
                    if not recovered_at:continue
                    at=at or recovered_at
                elif r.get('state')!='LIVE_BINDING_VERIFIED':continue
                # Claude receipts preserve exact IDs/collaboration; no candidate file was saved.
                if 'old_native_id' in r:
                    seat='claude'; a=bindings.get((seat,r['old_native_id'])); b=bindings.get((seat,r['new_native_id']))
                    if not a or not b:continue
                    position=r['frozen_max_message_rowid']
                else:
                    if not old or not new:continue
                    changed=[s for s in ('codex','claude') if old['members'][s]['native_id']!=new['members'][s]['native_id']]
                    if len(changed)!=1:continue
                    seat=changed[0]; a=old['members'][seat]; b=new['members'][seat]
                    count=r['preserved_message_count']
                    if type(count) is not int or not 0<=count<=len(messages):continue
                    position=messages[count-1]['position'] if count else 0
                if type(position) is not int or position<0 or (position and position not in {m['position'] for m in messages}):continue
                if (seat,a['native_id']) not in bindings or (seat,b['native_id']) not in bindings:continue
                edges.append({'seat':seat,'old_native_id':a['native_id'],'new_native_id':b['native_id'],'old_label':a['label'],'new_label':b['label'],'after_position':position,'at':at,'receipt':str(path),'final_receipts':r.get('predecessor_final_receipts',[])})
            except (OSError,ValueError,KeyError,TypeError,IndexError):continue
    # Ambiguous outgoing transitions cannot establish a chain.
    return [e for e in edges if sum(x['seat']==e['seat'] and x['old_native_id']==e['old_native_id'] for x in edges)==1]

def final_text(observations):
    finals=[]
    for row in observations:
        v=json.loads(row['body']); p=v.get('payload',{})
        if v.get('type')=='reply' and v.get('end_turn') is True:finals.append(v['text'])
        elif v.get('type')=='response_item' and p.get('type')=='message' and p.get('role')=='assistant' and p.get('phase') in ('final','final_answer'):
            finals.append('\n'.join(x.get('text','') for x in p.get('content',[]) if x.get('type')=='output_text'))
    return finals[-1] if finals else None

class Canonical:
    def __init__(self,path):
        self.db=sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=2)
        self.db.row_factory=sqlite3.Row
        self.db.execute('PRAGMA query_only=ON')
        tables={r[0] for r in self.db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.hidden=' AND NOT EXISTS(SELECT 1 FROM archived a WHERE a.node_id=n.id)' if 'archived' in tables else ''
        self.cache={}
    def matching(self,b,text):
        s=session(b)
        if not s or not text:return None
        if s not in self.cache:
            items={}
            for r in self.db.execute(f"SELECT id,model,{body_sql(self.db)} AS full_body FROM nodes n WHERE session=? AND kind='conversation_turn' AND speaker='agent' AND status='active'"+self.hidden,(s,)):
                body=r['full_body']
                if not isinstance(body,str):continue
                if b['kind']=='codex_queue':
                    bound=self.db.execute('SELECT 1 FROM turn_bindings WHERE node_id=? AND session=? AND text_repr_sha256=?',(r['id'],s,hashlib.sha256(body.encode('utf-8')).hexdigest())).fetchone()
                    if not bound:continue
                items[body]=r['id']
            self.cache[s]=items
        return self.cache[s].get(text)
    def verified_final(self,b,r):
        if r.get('verified_full_body') is not True or not r.get('node_id'):return False
        row=self.db.execute("SELECT id FROM nodes n WHERE id=? AND session=? AND kind='conversation_turn' AND speaker='agent' AND status='active'"+self.hidden,(r['node_id'],session(b))).fetchone()
        return bool(row) and all(r.get('checks',{}).get(k) is True for k in ('completed','speaker','active','turn_id','hash','full_text'))

def evaluate(seat,old,current,edges,deliveries,messages,canon):
    def wait(rule,text):return {'ready':False,'rule':rule,'detail':text}
    chain=[]; seen=set(); cursor=old['native_id']
    while cursor!=current['native_id']:
        if cursor in seen:return wait(1,'Waiting for a verified handoff to the current chat.')
        seen.add(cursor)
        found=[e for e in edges if e['seat']==seat and e['old_native_id']==cursor]
        if len(found)!=1:return wait(1,'Waiting for a verified handoff to the current chat.')
        chain.append(found[0]); cursor=found[0]['new_native_id']
    if not chain:return wait(1,'This is the current chat.')
    prior=[d for d in deliveries if d['recipient']==seat and d['binding']['native_id']==old['native_id']]
    if any(d['state'] not in TERMINAL for d in prior):return wait(2,'Waiting for this chat’s unfinished deliveries to be resolved.')
    boundary=max(e['after_position'] for e in chain)
    owners={m['id'] for m in messages if m['author']=='Owner' and m['position']>boundary}
    successor=[d for d in deliveries if d['recipient']==seat and d['binding']['native_id']==current['native_id'] and d['state']=='REPLIED' and d['message_id'] in owners]
    if not successor:return wait(3,'Waiting for your first completed reply from '+current['label']+'.')
    matches=[canon.matching(current,d['final_text']) for d in successor]
    if not any(matches):return wait(4,'Waiting for the successor’s full reply to be verified in Cairn.')
    if seat=='codex':
        finals=chain[0]['final_receipts']
        if not finals or not all(canon.verified_final(old,r) for r in finals):return wait(5,'Waiting for this chat’s final records to be verified in Cairn.')
    elif not all(canon.matching(old,d['final_text']) for d in prior if d['state']=='REPLIED'):
        return wait(5,'Waiting for this chat’s full replies to be verified in Cairn.')
    interrupted=any(d['state']=='INTERRUPTED' for d in prior)
    return {'ready':True,'rule':None,'detail':('This chat stopped before answering one message. ' if interrupted else '')+'Ready to archive — safe to archive this chat in the '+('Codex' if seat=='codex' else 'Claude')+' app. It stays readable here.','successor_node':next(x for x in matches if x)}

def snapshot(app,history):
    with app.connection() as db:
        messages=[dict(r) for r in db.execute('SELECT rowid AS position,id,author FROM messages ORDER BY rowid')]
        bindings={(r['seat'],r['native_id']):json.loads(r['binding']) for r in history}
        deliveries=[]
        for r in db.execute('SELECT message_id,recipient,state,binding FROM deliveries'):
            d=dict(r);d['binding']=json.loads(d['binding'])
            d['final_text']=final_text(db.execute('SELECT body FROM observations WHERE message_id=? AND recipient=? ORDER BY rowid',(d['message_id'],d['recipient'])))
            deliveries.append(d)
    import seat_transfer
    edges=receipts(app,messages,bindings)+seat_transfer.edges(app)
    readiness={}
    canon=None
    try:
        canon=Canonical(app.config['cairn_capture']['vault_path'])
        for r in history:
            b=bindings[(r['seat'],r['native_id'])];current=app.members.get(r['seat'])
            if current and current.get('native_id')!=b['native_id']:
                readiness[(r['seat'],r['native_id'])]=evaluate(r['seat'],b,current,edges,deliveries,messages,canon)
    except (OSError,sqlite3.Error,KeyError,ValueError,TypeError):
        # A failed evidence read never leaves a green result from a partial pass.
        readiness={(r['seat'],r['native_id']):{'ready':False,'rule':None,'detail':'Archive readiness unavailable — saved evidence could not be verified.'} for r in history}
    finally:
        if canon:canon.db.close()
    return [{k:v for k,v in e.items() if k!='final_receipts'} for e in edges],readiness
