"""Exact source resolution and evidence for interrupted native root turns."""
import hashlib,json
from pathlib import Path

def resolve_source(bound,native,home=None):
    bound=Path(bound).resolve();home=Path.home()/'.codex' if home is None else Path(home)
    candidates=set()
    for folder in (home/'sessions',home/'archived_sessions'):
        candidates.update(p.resolve() for p in folder.glob('**/*'+native+'.jsonl'))
    matches=[]
    for path in candidates:
        if not any(path.is_relative_to((home/n).resolve()) for n in ('sessions','archived_sessions')):continue
        with path.open(encoding='utf-8') as f:head=json.loads(f.readline())
        if head.get('type')=='session_meta' and head.get('payload',{}).get('id')==native:matches.append((path,head['payload']))
    if len(matches)!=1:raise ValueError('Native source identity is missing or ambiguous.')
    return matches[0]

def inspect(path):
    before=path.stat();turns={};current=None;sha=hashlib.sha256()
    with path.open('rb') as f:
        for seq,raw in enumerate(f):
            sha.update(raw)
            if not raw.endswith(b'\n'):raise ValueError('Incomplete native source record.')
            row=json.loads(raw);p=row.get('payload',{});typ=row.get('type');event=p.get('type');ts=row.get('timestamp')
            if typ=='event_msg' and event=='task_started':
                current=p.get('turn_id')
                if current:
                    t=turns.setdefault(current,{'turn_id':current,'first':seq,'first_at':ts,'last':seq,'last_at':ts,'started':True,'completed':False,'aborted':False,'final':False,'root':True})
                    t['started']=True
            if typ=='turn_context':current=p.get('turn_id') or current
            actual=p.get('turn_id') or current
            if not actual:continue
            t=turns.setdefault(actual,{'turn_id':actual,'first':seq,'first_at':ts,'last':seq,'last_at':ts,'started':False,'completed':False,'aborted':False,'final':False,'root':True})
            t.update(last=seq,last_at=ts)
            if typ=='event_msg':
                if event=='task_complete':t['completed']=True;t['completed_at']=ts
                if event in ('turn_aborted','task_aborted'):t['aborted']=True
                if event=='item_completed':
                    item=p.get('item',{})
                    if item.get('author') not in (None,'/root'):t['root']=False
                    if item.get('type')=='AgentMessage' and item.get('phase') in ('final','final_answer'):t['final']=True
            if typ=='response_item' and p.get('role')=='assistant' and p.get('phase') in ('final','final_answer'):t['final']=True
    after=path.stat()
    if (before.st_size,before.st_mtime_ns)!=(after.st_size,after.st_mtime_ns):raise ValueError('Native source changed during frontier audit.')
    dead=[]
    for t in turns.values():
        if not t['root'] or not t['started'] or t['completed'] or t['aborted'] or t['final']:continue
        later=[n for n in turns.values() if n['root'] and n['started'] and n['completed'] and n['first']>t['last']]
        if later:
            n=min(later,key=lambda x:x['first']);dead.append({'turn_id':t['turn_id'],'first_event_at':t['first_at'],'last_event_at':t['last_at'],'superseding_turn_id':n['turn_id'],'superseding_completed_at':n['completed_at'],'classification':'dead_no_final'})
    return {'sha256':sha.hexdigest(),'size':after.st_size,'mtime_ns':after.st_mtime_ns,'dead_no_final':dead,'turns':turns}
