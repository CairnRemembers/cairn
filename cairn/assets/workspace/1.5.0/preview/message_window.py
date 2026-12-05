"""Bounded recent-message publication; never reconcile, capture, or dispatch.

Deferred bodies and replies are labelled explicitly, never passed off as complete.
The historical paged Reader remains the route for complete older records.
"""
import json
import math
import time
from contextlib import nullcontext


def size(value):
    return len(json.dumps(value,ensure_ascii=False,allow_nan=False,separators=(',',':')).encode('utf-8'))


def capture_status(receipt, source_sha, boot, *, now=None):
    """Describe recorded evidence without turning an old check into a fresh audit.

    The caller queries the exact message/recipient/source key. A matching digest
    is also required here. A prior boot's scheduled retry is not a current job.
    """
    pending={'state':'PENDING','detail':'Capture check pending; no audit receipt yet.'}
    if not receipt or receipt[0]!=source_sha:
        return pending
    now=time.time() if now is None else now
    at=receipt[2]
    if type(at) not in (int,float) or not math.isfinite(at) or not 0<=at<=now:
        return pending
    try:
        checked=json.loads(receipt[3])
    except (ValueError,TypeError):
        return pending
    if type(checked) is not dict:
        return pending
    age=now-at;earlier=receipt[1]!=boot
    evidence={**checked,'last_checked_at':at,'age_seconds':age,'earlier_run':earlier}
    if checked.get('state')!='VERIFIED':
        return evidence  # Failure/pending evidence must not become a success.
    label='Saved in Cairn — verified '+time.strftime('%Y-%m-%d %H:%M:%S',time.localtime(at))
    if earlier:
        label+=', earlier run'
    if not earlier and age>60 and checked.get('next_check_at') is not None:
        return {**evidence,'state':'PENDING','detail':label+'; a fresh capture check is pending.'}
    return {**evidence,'state':'VERIFIED_AT' if earlier or age>60 else 'VERIFIED','detail':label}


def collect(app, *, room=None, cursor=None, direction='before', connection=None):
    m2b=getattr(app,'request_v2',False) or getattr(app,'request_v3',False)
    room=room or app.collaboration_id
    enabled=getattr(app,'dispatch_enabled',False)
    result={'schema':'ade-messages/1','collaboration_id':app.collaboration_id,
            'revision':app.config_revision,'messages':[], 'csrf':app.token,'max_bytes':24000,
            'members':[{'id':name,'label':m['label'],'native_id':m.get('native_id'),
                        'model':m.get('model','Unknown'),'kind':m['kind'],'available':enabled and getattr(app,'problems',{}).get(name,'Not audited') is None,
                        'reason':getattr(app,'problems',{}).get(name) or (None if enabled else 'Sending is off; native dispatch is not admitted.'),
                        'native_title':{'title':m['label'],'verified':False}}
                       for name,m in app.members.items()],
            'transfers':[],'lineage':[],'handoffs':[],'conversations':[],
            'transfer_export_pending':getattr(app,'transfer_export_pending',False),
            'dispatch_held':{'state':'ADMITTED' if enabled else 'DISABLED','detail':'Sending is admitted for this runtime.' if enabled else 'Sending is off. Messages cannot be delivered until native dispatch is admitted.'},
            'context_monitor':{'state':'DISABLED','detail':'Context monitoring is off.'},'seat_follower':{'state':'DISABLED','detail':'Automatic chat following is off.'},
            'native_capture':{'state':'NOT_VERIFIED','detail':'Overall capture coverage has not been verified by this runtime.'},
            'maintenance':{'state':'EXPLICIT','detail':'Only the effects admitted for this boot may run.'},
            'window':{'limit':8,'shown':0,'has_older':False,'before':None,
                      'detail':'Recent saved messages only. Older records are retained in the outbox.',
                      'deferred_fields':0}}
    reader=nullcontext(connection) if connection is not None else app.read_connection()
    with reader as c:
        has_capture=c.execute("SELECT 1 FROM sqlite_master WHERE name='maintenance_capture_status'").fetchone() is not None
        has_reply_capture=c.execute("SELECT 1 FROM sqlite_master WHERE name='maintenance_reply_capture'").fetchone() is not None
        has_failures=c.execute("SELECT 1 FROM sqlite_master WHERE name='native_read_failures'").fetchone() is not None
        has_reader=c.execute("SELECT 1 FROM sqlite_master WHERE name='native_reader'").fetchone() is not None
        if getattr(app,'dispatch_after_position',None) is not None:
            for member in result['members']:
                used=c.execute('SELECT 1 FROM maintenance_trial_dispatch WHERE boot=? AND recipient=?',(app.maintenance.boot_id,member['id'])).fetchone()
                if used:member.update(available=False,reason='This seat has used its one-message trial allowance.')
        where='';args=[];order='DESC'
        if m2b:
            if not c.execute('SELECT 1 FROM conversations WHERE id=?',(room,)).fetchone():
                raise ValueError('This room is unavailable.')
            where=' WHERE COALESCE((SELECT conversation_id FROM message_conversations WHERE message_id=m.id),?)=?'
            args=[app.collaboration_id,room]
            if cursor is not None:
                if direction not in ('before','after') or type(cursor) is not int or not 0<cursor<9223372036854775807:
                    raise ValueError('Invalid room history cursor.')
                where+=' AND m.rowid'+('>' if direction=='after' else '<')+'?';args.append(cursor)
                if direction=='after':order='ASC'
            result['conversation_id']=room
        rows=c.execute('SELECT m.rowid,m.id,m.created,substr(m.body,1,24001),length(CAST(m.body AS BLOB)),m.recipients,m.origin,m.author '
                       'FROM messages m'+where+' ORDER BY m.rowid '+order+' LIMIT 9',args).fetchall()
        result['window']['has_older']=len(rows)>8
        for position,mid,created,body,body_bytes,recipients,origin,author in rows[:8]:
            item={'position':position,'id':mid,'created':created,'body':body,'recipients':json.loads(recipients),
                  'origin':origin,'author':author,'attachments':[],'deliveries':[],
                  'conversation_id':app.collaboration_id,'resent_as':{},
                  'capture':{'state':'NOT_VERIFIED','detail':'Capture has not been audited by this maintenance cycle.'}}
            if has_capture:
                cap=c.execute('SELECT boot,at,body FROM maintenance_capture_status WHERE message_id=?',(mid,)).fetchone()
                if cap and cap[0]==app.maintenance.boot_id and 0<=time.time()-cap[1]<=60:
                    item['capture']={**json.loads(cap[2]),'verified_at_unix':cap[1]}
            if body_bytes>24000:
                item['body']='[Message body deferred: exceeds the bounded display limit.]'
                item['body_deferred_bytes']=body_bytes
                result['window']['deferred_fields']+=1
            conv=c.execute('SELECT conversation_id FROM message_conversations WHERE message_id=?',(mid,)).fetchone()
            if conv:item['conversation_id']=conv[0]
            if getattr(app,'request_v2',False):
                from message_store_v2 import load
                saved=load(c,mid)
                if saved is not None:item['request_v2']=saved
            for a in c.execute('SELECT position,name,mime,sha256,size FROM attachments WHERE message_id=? ORDER BY position LIMIT 5',(mid,)):
                if len(item['attachments'])==4:
                    item['attachments_deferred']=True;break
                item['attachments'].append(dict(zip(('position','name','mime','sha256','size'),a)))
                item['attachments'][-1]['url']='/api/messages/image?id='+mid+'&position='+str(a[0])
            ds=c.execute('SELECT recipient,substr(binding,1,8193),length(CAST(binding AS BLOB)),state,substr(evidence,1,8193),length(CAST(evidence AS BLOB)) '
                         'FROM deliveries WHERE message_id=? ORDER BY recipient LIMIT 4',(mid,)).fetchall()
            if len(ds)>3:raise ValueError('Delivery count exceeds configured seat bound.')
            for recipient,binding,nb,state,evidence,ne in ds:
                original=json.loads(binding) if nb<=8192 else {}
                if m2b and (recipient not in ('codex','claude') or
                    original.get('native_id')!=app.members[recipient]['native_id']):
                    raise ValueError('Retained delivery is outside the admitted workspace.')
                d={'recipient':recipient,'label':original.get('label',recipient),'native_id':original.get('native_id'),
                   'state':state,'evidence':json.loads(evidence) if ne<=8192 else {'detail':'Evidence deferred: exceeds display limit.'},
                   'replies':[],'replies_window':{'complete':False,'detail':'Only recent bounded observations are shown.'}}
                if has_reader:
                    reader=c.execute('SELECT revision,held,substr(body,1,32769),length(CAST(body AS BLOB)) FROM native_reader WHERE message_id=? AND recipient=?',(mid,recipient)).fetchone()
                    if reader:d['native_reader']={'revision':reader[0],'state':'HELD' if reader[1] else 'ACTIVE','reason':reader[1]}
                    if reader and reader[3]<=32768 and not reader[1]:
                        progress=json.loads(reader[2]) or {}
                        remaining=progress.get('bootstrap_remaining')
                        if isinstance(remaining,int) and remaining>0 and state in ('QUEUED','DELIVERY_UNKNOWN','CONSUMED'):
                            units=(f'{remaining/1048576:.1f} MB' if remaining>=1048576 else f'{remaining/1024:.0f} KB' if remaining>=1024 else f'{remaining} bytes')
                            d['native_reader'].update(state='CHECKING',remaining_bytes=remaining,detail='Checking earlier transcript history ('+units+' left).')
                if has_failures and 'native_reader' in d:
                    failure=c.execute('SELECT consecutive FROM native_read_failures WHERE message_id=? AND recipient=?',(mid,recipient)).fetchone()
                    count=failure[0] if failure else 0
                    d['native_reader']['consecutive_read_failures']=count
                    if count and not reader[1]:d['native_reader'].update(state='WAIT',reason='SOURCE_UNREADABLE')
                if nb>8192 or ne>8192:result['window']['deferred_fields']+=1
                observations=c.execute('SELECT substr(body,1,32769),length(CAST(body AS BLOB)),source_key,source_sha '
                                       'FROM observations WHERE message_id=? AND recipient=? ORDER BY rowid DESC LIMIT 16',
                                       (mid,recipient)).fetchall()
                for raw,n,key,sha in reversed(observations):
                    if n>32768:
                        result['window']['deferred_fields']+=1;continue
                    value=json.loads(raw);p=value.get('payload',{})
                    text=None;phase=None
                    if value.get('type')=='reply':
                        text=value.get('text');phase='final_answer' if value.get('end_turn') else 'commentary'
                    elif value.get('type')=='response_item' and p.get('type')=='message' and p.get('role')=='assistant':
                        text='\n'.join(x.get('text','') for x in p.get('content',[]) if x.get('type')=='output_text');phase=p.get('phase')
                    if text:
                        if len(text.encode('utf-8'))>8192:
                            text='[Reply deferred: exceeds the bounded display limit.]'
                            result['window']['deferred_fields']+=1
                        reply={'text':text,'phase':phase,'source_key':key,'source_sha256':sha,'capture':{'state':'PENDING','detail':'Capture check pending; no audit receipt yet.'}}
                        if has_reply_capture:
                            cap=c.execute('SELECT source_sha,boot,at,body FROM maintenance_reply_capture WHERE message_id=? AND recipient=? AND source_key=?',(mid,recipient,key)).fetchone()
                            reply['capture']=capture_status(cap,sha,app.maintenance.boot_id)
                        d['replies'].append(reply)
                # Keep newest four visible replies, explicitly advertise partial history.
                d['replies']=d['replies'][-4:]
                item['deliveries'].append(d)
            if getattr(app,'request_v3',False):
                import message_request_v3 as request_v3
                import message_store_v3 as store_v3
                frozen=request_v3.load_frozen(c,mid)
                if frozen is not None:
                    if item['deliveries']:raise ValueError('Slot message has legacy deliveries.')
                    for sid in frozen['owner']['slot_ids']:
                        slot=frozen['slots'][sid]
                        final=c.execute('SELECT substr(body,1,8001),source_key,source_sha256 FROM slot_finals '
                                        'WHERE message_id=? AND slot_id=?',(mid,sid)).fetchone()
                        replies=[]
                        if final:
                            replies=[{'text':final[0][:8000],'phase':'final_answer','source_key':final[1],
                                'source_sha256':final[2],'truncated':len(final[0])>8000,
                                'capture':{'state':'VERIFIED_AT','detail':'Retained source-backed completion; not a fresh native audit.'}}]
                        item['deliveries'].append({'recipient':sid,'slot_id':sid,'provider':slot['provider'],
                            'label':slot['snapshot']['name'],'native_id':None,
                            'state':store_v3.state(c,mid,sid),'replies':replies,
                            'replies_window':{'complete':bool(final and len(final[0])<=8000)}})
            if m2b and sorted(item['recipients'])!=[d['recipient'] for d in item['deliveries']]:
                raise ValueError('Retained recipients and deliveries disagree.')
            result['messages'].append(item)
            if size(result)>196608:
                result['messages'].pop();result['window']['has_older']=True
                if not result['messages']:raise ValueError('One message exceeds publication budget.')
                break
            result['window']['before']=position
        result['messages'].sort(key=lambda m:m['position'])
        result['window']['shown']=len(result['messages'])
    return result
