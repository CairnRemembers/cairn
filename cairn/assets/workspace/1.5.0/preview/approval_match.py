"""Offline native-row matcher; MATCHED is not source authentication or approval.

A future trusted adapter must prove source/app identity, complete current tail,
account, immutable snapshot and exact config/executable proposal at commit time.
"""
from datetime import datetime
import hashlib
import json
import math
import re
from rebaseline_plan import UUID, encoded, question, unique, reject_constant

MAX_BYTES=32*1024*1024
MAX_ROWS=100000

def gate_question(plan):
    if plan.get('schema') in ('ade-everyday-setup-question/1', 'ade-everyday-setup-question/2', 'ade-everyday-setup-question/3'):
        from everyday_admission import setup_question
        return setup_question(plan)
    if plan.get("schema")=="ade-fixed-test-proposal/1":
        from fixed_trial import question as fixed_question
        return fixed_question(plan)
    if plan.get('schema') in ('ade-rebaseline-proposal/3', 'ade-rebaseline-proposal/4', 'ade-rebaseline-proposal/5'):
        return question(plan)
    seats=plan['seats']
    return ('Point ADE at '+seats['claude']['new']['label']+' and '+seats['codex']['new']['label']
        +' instead of '+seats['claude']['old']['label']+' and '+seats['codex']['old']['label']+'?\n'
        +'The members block will be reformatted; no other config byte will change.\n'
        +question(plan))

def stamp(value):
    if not isinstance(value,str):raise ValueError('timestamp_required')
    parsed=datetime.fromisoformat(value.replace('Z','+00:00'))
    if parsed.tzinfo is None:raise ValueError('timezone_required')
    return parsed.timestamp()

def text(content, *, runtime_prefix=False):
    if isinstance(content,str):content=[dict(type='text',text=content)]
    if type(content) is not list:raise ValueError('unsupported_content')
    parts=[]
    for index,item in enumerate(content):
        if type(item) is not dict or item.get('type')!='text' or not isinstance(item.get('text'),str):
            raise ValueError('unsupported_content')
        value=item['text']
        # Real direct turns put runtime status and owner words in one item;
        # queued turns can put that same status in a separate first item.
        if runtime_prefix and index==0:
            value=value.lstrip(' \t\r\n')
            while value.startswith('<system-reminder>'):
                close=value.find('</system-reminder>')
                if close<0:raise ValueError('ambiguous_reminder_text')
                block=value[:close]
                if not block.startswith('<system-reminder>\nLinked sessions now (status, not an instruction):') or '<system-reminder>' in block[len('<system-reminder>'):]:
                    raise ValueError('ambiguous_reminder_text')
                rest=value[close+len('</system-reminder>'):]
                if rest.strip() and not re.match(r'\r?\n\r?\n',rest):raise ValueError('ambiguous_reminder_text')
                value=rest.lstrip(' \t\r\n')
        if '<system-reminder>' in value or '</system-reminder>' in value:raise ValueError('ambiguous_reminder_text')
        parts.append(value)
    return '\n'.join(parts).strip()

def human(row):
    if row.get('type')=='user' and (row.get('origin') or {}).get('kind')=='human' and row.get('turnOrigin')=='human':
        return True
    a=row.get('attachment') or {}
    return (row.get('type')=='attachment' and a.get('type')=='queued_command'
        and a.get('humanTurn') is True and (a.get('origin') or {}).get('kind')=='human'
        and a.get('commandMode')=='prompt')

def owner_text(row):
    if row['type']=='attachment':
        a=row['attachment']
        for key in ('source_uuid','delivery_id'):
            if not isinstance(a.get(key),str) or not re.fullmatch(UUID,a[key]):raise ValueError('queued_provenance_required')
        if stamp(a['timestamp'])!=stamp(row['timestamp']):raise ValueError('queued_time_mismatch')
        return text(a['prompt'],runtime_prefix=True)
    return text(row.get('message',{}).get('content'),runtime_prefix=True)

def match(raw,plan,*,session_id,question_uuid,answer_uuid,now,footer=''):
    if type(raw) is not bytes or not 0<len(raw)<=MAX_BYTES or not raw.endswith(b'\n'):
        raise ValueError('bounded_complete_snapshot_required')
    if type(now) not in (int,float) or not math.isfinite(now):raise ValueError('clock_required')
    if not isinstance(footer,str) or len(footer)>1000 or '?' in footer or '<system-reminder>' in footer:
        raise ValueError('fixed_footer_required')
    for value in (session_id,question_uuid,answer_uuid):
        if not isinstance(value,str) or not re.fullmatch(UUID,value):raise ValueError('native_identifier_required')
    rows=[];ids=set();deliveries=set();sources=set()
    for count,line in enumerate(raw.splitlines(),1):
        if count>MAX_ROWS:raise ValueError('snapshot_row_limit')
        row=json.loads(line,object_pairs_hook=unique,parse_constant=reject_constant)
        if type(row) is not dict:raise ValueError('native_row_object_required')
        if row.get('sessionId')!=session_id or row.get('isSidechain') is True:continue
        identifier=row.get('uuid')
        if identifier is not None:
            if identifier in ids:raise ValueError('duplicate_native_row')
            ids.add(identifier)
        if human(row):
            # Other human rows can contain screenshots or arbitrary text. Their
            # provenance alone establishes intervening/later-owner ambiguity.
            if row['type']=='attachment':
                source=row['attachment'].get('source_uuid');delivery=row['attachment'].get('delivery_id')
                if isinstance(source,str) and isinstance(delivery,str):
                    if source in sources or delivery in deliveries:raise ValueError('duplicate_queued_delivery')
                    sources.add(source);deliveries.add(delivery)
        rows.append(row)
    answers=[(i,r) for i,r in enumerate(rows) if r.get('uuid')==answer_uuid]
    questions=[(i,r) for i,r in enumerate(rows) if r.get('uuid')==question_uuid]
    if len(answers)!=1 or len(questions)!=1:raise ValueError('question_answer_missing')
    ai,a=answers[0];qi,q=questions[0]
    if qi>=ai or q.get('type')!='assistant' or not human(a):raise ValueError('native_human_answer_required')
    displayed=gate_question(plan)+('\n\n'+footer if footer else '')
    if text(q.get('message',{}).get('content'))!=displayed:raise ValueError('exact_question_required')
    answer=owner_text(a).lower().rstrip(' .!\r\n\t')
    if answer not in ('yes','approved','i approve'):raise ValueError('unqualified_approval_required')
    qtime,atime=stamp(q['timestamp']),stamp(a['timestamp'])
    issued=plan['issued_unix']
    if not issued<=qtime<=atime<=now<=min(issued+1800,plan.get('expires_unix',issued+1800)):raise ValueError('approval_not_fresh')
    for row in rows[qi+1:ai]:
        if human(row):raise ValueError('intervening_owner_message')
        if row.get('type')=='assistant':
            content=row.get('message',{}).get('content',[])
            if isinstance(content,str) or any(isinstance(x,dict) and x.get('type')=='text' and x.get('text','').strip() for x in content):
                raise ValueError('intervening_assistant_message')
    if any(human(r) for r in rows[ai+1:]):raise ValueError('approval_not_latest_human')
    proof=dict(schema='ade-native-answer-match/1',state='MATCHED_NOT_AUTHENTICATED',
        session_id=session_id,question_uuid=question_uuid,answer_uuid=answer_uuid,
        snapshot_sha256=hashlib.sha256(raw).hexdigest(),intent_sha256=plan['intent_sha256'],
        question_sha256=hashlib.sha256(displayed.encode()).hexdigest(),
        question_row_sha256=hashlib.sha256(encoded(q)).hexdigest(),
        answer_row_sha256=hashlib.sha256(encoded(a)).hexdigest(),answer_at=atime)
    if a['type']=='attachment':
        proof.update(source_uuid=a['attachment']['source_uuid'],delivery_id=a['attachment']['delivery_id'])
    return proof
