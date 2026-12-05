"""Incremental native association; private reasoning is never emitted.

Interruption needs a separate bounded full-source audit before classification.
This module marks AUDIT_REQUIRED rather than inferring interruption from absence.
"""
import claude_adapter
import claude_compaction

class DeliveryHeld(ValueError):pass


def initial():
    return {'current':None,'consumed':False,'turn':None,'final':False,
            'stopped':False,'bash':[],'ambiguous':False}


def parse(state, obj, pos, binding, mid, expected, bootstrap=False, *, compaction_verified=False):
    if binding['kind']==claude_adapter.KIND:
        if claude_compaction.marker(obj):
            if not compaction_verified:raise DeliveryHeld('COMPACTION_UNPROVEN')
            return []
        if bootstrap:return []
        return claude(state,obj,pos,binding,mid,expected)
    p=obj.get('payload',{});typ=obj.get('type');event=p.get('type')
    if typ=='turn_context' or (typ=='event_msg' and event=='task_started'):
        state['current']=p.get('turn_id') or state['current']
    if bootstrap:return []
    if state['stopped']:return []
    if state['turn'] and state['current'] and state['current']!=state['turn']:
        state['stopped']=True;state['audit']='superseded';return []
    user=None
    if typ=='event_msg' and event=='user_message':user=p.get('message')
    if typ=='response_item' and event=='message' and p.get('role')=='user':
        user='\n'.join(x.get('text','') for x in p.get('content',[]) if x.get('type')=='input_text')
    if user is not None:
        if user==expected or (typ=='response_item' and user==expected+'\n'):
            state['consumed']=True;state['turn']=state['turn'] or p.get('turn_id') or state['current']
        elif state['consumed']:
            if state['turn'] and state['current']==state['turn']:return []
            state['stopped']=True;return []
    if not state['consumed'] or (typ=='response_item' and event=='reasoning'):return []
    out=[(str(pos),obj)]
    if typ=='response_item' and event=='message' and p.get('role')=='assistant' and p.get('phase') in ('final','final_answer'):
        state['final']=True
    if typ=='event_msg' and event in ('task_complete','turn_aborted','task_aborted'):
        if state['turn'] and p.get('turn_id') not in (None,state['turn']):return out
        if state['turn'] and p.get('turn_id')==state['turn'] and event in ('turn_aborted','task_aborted'):
            state['audit']='aborted'
        state['stopped']=True
    return out


def claude_evidence_row(obj,binding,role):
    """Conversation evidence only; callers retain metadata for source integrity."""
    msg=obj.get('message')
    return (role in ('user','assistant') and obj.get('type')==role
            and isinstance(msg,dict) and msg.get('role')==role
            and obj.get('sessionId')==binding['transcript_session']
            and not obj.get('isSidechain'))


def claude(state,obj,pos,binding,mid,expected):
    if state['stopped'] or not claude_evidence_row(obj,binding,obj.get('type')):return []
    kind=obj.get('type');msg=obj.get('message') or {}
    content=msg.get('content') if isinstance(msg.get('content'),list) else []
    if kind=='user' and state['consumed'] and any(isinstance(b,dict) and b.get('type')=='tool_result'
            and claude_adapter.FRAME_HEAD in '\n'.join(claude_adapter._texts(b.get('content')))
            for b in content):
        state['ambiguous']=True;state['stopped']=True
        return []
    if not state['consumed']:
        if kind=='assistant':
            calls=set(state['bash'])
            calls.update(b.get('id') for b in content if isinstance(b,dict) and b.get('type')=='tool_use' and b.get('name')=='Bash')
            if len(calls)>256:raise DeliveryHeld('BASH_ASSOCIATION_LIMIT')
            state['bash']=list(calls);return []
        for b in content:
            if not isinstance(b,dict) or b.get('type')!='tool_result' or b.get('is_error') or b.get('tool_use_id') not in state['bash']:continue
            text='\n'.join(claude_adapter._texts(b.get('content'))).replace('\r\n','\n')
            if claude_adapter.framed(mid,expected) in text:
                state['consumed']=True;state['ambiguous']=text.count(claude_adapter.FRAME_HEAD)!=1
                return [(str(pos),{'type':'consumed','timestamp':obj.get('timestamp'),
                                  'tool_use_id':b.get('tool_use_id'),'ambiguous':state['ambiguous']})]
        return []
    if claude_adapter._human_turn(obj):
        state['stopped']=True;state['interrupted']=True
        return [(str(pos),{'type':'interrupted','timestamp':obj.get('timestamp')})]
    if kind!='assistant':return []
    text='\n'.join(b.get('text','') for b in content if isinstance(b,dict) and b.get('type')=='text').strip()
    if not text:return []
    end=msg.get('stop_reason')=='end_turn'
    if end:state['final']=not state['ambiguous'];state['stopped']=True
    return [(str(pos),{'type':'reply','text':text,'timestamp':obj.get('timestamp'),'end_turn':end})]
