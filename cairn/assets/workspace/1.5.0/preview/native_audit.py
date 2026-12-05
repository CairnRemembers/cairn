"""Bounded continuation of the existing root/no-final interruption proof.

Only the associated turn and at most 64 later candidates are retained. Overflow
holds that delivery. No absence conclusion is drawn before a complete frontier.
"""
from native_parser import DeliveryHeld


def observe(a,obj,pos,target):
    p=obj.get('payload',{});typ=obj.get('type');event=p.get('type');ts=obj.get('timestamp')
    if typ=='event_msg' and event=='task_started':a['current']=p.get('turn_id')
    if typ=='turn_context':a['current']=p.get('turn_id') or a.get('current')
    actual=p.get('turn_id') or a.get('current')
    if not actual:return
    if actual!=target and target not in a['turns']:return
    if actual not in a['turns']:
        if len(a['turns'])>=65:raise DeliveryHeld('INTERRUPTION_AUDIT_LIMIT')
        a['turns'][actual]={'turn_id':actual,'first':pos,'first_at':ts,'last':pos,'last_at':ts,
                            'root':True,'started':False,'completed':False,'aborted':False,'final':False}
    t=a['turns'][actual];t.update(last=pos,last_at=ts)
    if typ=='event_msg':
        if event=='task_started':t['started']=True
        if event=='task_complete':t['completed']=True;t['completed_at']=ts
        if event in ('turn_aborted','task_aborted'):
            t['aborted']=True;t['abort_source_key']=str(pos);t['aborted_at']=ts
        if event=='item_completed':
            item=p.get('item',{})
            if item.get('author') not in (None,'/root'):t['root']=False
            if item.get('type')=='AgentMessage' and item.get('phase') in ('final','final_answer'):t['final']=True
    if typ=='response_item' and p.get('role')=='assistant' and p.get('phase') in ('final','final_answer'):t['final']=True


def conclude(a,target,why,native):
    t=a['turns'].get(target,{})
    if not t.get('root') or not t.get('started') or t.get('final') or t.get('completed'):return None
    proof=None
    if why=='aborted' and t.get('aborted'):
        proof={'classification':'native_aborted','turn_id':target,'abort_source_key':t['abort_source_key'],'aborted_at':t['aborted_at']}
    elif why=='superseded' and not t.get('aborted'):
        later=[n for n in a['turns'].values() if n['root'] and n['started'] and n['completed'] and n['first']>t['last']]
        if later:
            n=min(later,key=lambda x:x['first'])
            proof={'turn_id':target,'first_event_at':t['first_at'],'last_event_at':t['last_at'],
                   'superseding_turn_id':n['turn_id'],'superseding_completed_at':n['completed_at'],'classification':'dead_no_final'}
    if proof:return ('interrupted:'+target,{'type':'interrupted','native_id':native,**proof,'detail':'This chat stopped before answering one message.'})
