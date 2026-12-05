"""Managed native source resolution and final/capture association.

Only enrolled roots and persisted native UUIDs select files. A CLI result,
matching assistant text, or a queue receipt is never completion evidence.
Readers return visible text only and recheck the source after the vault audit.
"""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import sqlite3

import native_snapshot
import platform_api as host
from claude_capture_receipt import Reader as ClaudeCapture, iso, _joined
from m2c_admission import need, identifier


def sha(raw):
    return hashlib.sha256(raw).hexdigest()


def rows(raw):
    native_snapshot._validate(raw)
    result=[]; offset=0
    for line in raw.split(b'\n')[:-1]:
        line+=b'\n'
        need(len(line)<=1<<20, 'Native row exceeds its bound.')
        result.append((offset,json.loads(line),sha(line)))
        offset+=len(line)
    return result


def content(message, kind):
    value=message.get('content')
    if type(value) is str:return value
    need(type(value) is list, 'Native message content is unavailable.')
    texts=[b.get('text') for b in value if type(b) is dict and b.get('type')==kind]
    need(all(type(t) is str for t in texts), 'Native text is malformed.')
    return '\n'.join(texts)


def codex_final(raw, native_id, envelope):
    data=rows(raw); meta=data[0][1]
    need(meta.get('type')=='session_meta' and meta.get('payload',{}).get('id')==native_id,
         'Native session identity changed.')
    turn=None; selected=None; final=None; complete=False; consumed=False; steps=[]
    for offset,obj,pin in data[1:]:
        typ=obj.get('type'); p=obj.get('payload',{}); kind=p.get('type')
        need(not (typ=='session_meta' or typ=='event_msg' and kind=='thread_rolled_back'),
             'Native session was replaced or rolled back.')
        if typ=='turn_context' or typ=='event_msg' and kind=='task_started':
            current=p.get('turn_id')
            need(type(current) is str and current, 'Native turn identity is unavailable.')
            if consumed and not complete and current!=selected:return None
            turn=current
        if typ=='response_item' and kind=='message' and p.get('role')=='user':
            text=content(p,'input_text')
            if text in (envelope,envelope+'\n'):
                need(not consumed, 'Repeated native owner envelope.')
                need(turn is not None, 'Native owner turn is unavailable.')
                consumed=True;selected=turn
            elif consumed and not complete:return None
        if not consumed or complete:continue
        if typ == 'response_item' and kind in ('function_call','custom_tool_call','web_search_call'):
            from m2d_continuity import structured_steps, finished_steps
            steps.extend(finished_steps(structured_steps({'type':'tool_use','tool_name':p.get('name')})))
        if typ=='event_msg' and kind in ('turn_aborted','task_aborted'):return None
        if typ=='response_item' and kind=='message' and p.get('role')=='assistant' and p.get('phase') in ('final','final_answer'):
            need(final is None and turn==selected, 'Native final association is ambiguous.')
            need(type(p.get('id')) is str and p['id'], 'Native final item identity is unavailable.')
            text=content(p,'output_text')
            need(text.strip() and len(text.encode())<=32768, 'Native final exceeds its bound.')
            final={'key':p['id'],'text':text,'row_sha256':pin,'row':obj,'offset':offset,'steps':steps[-12:]}
        if typ=='event_msg' and kind=='task_complete':
            need(p.get('turn_id')==selected, 'Native completion turn differs.')
            if final is None:return None
            complete=True
    return final if complete else None


def claude_final(raw, native_id, envelope):
    data=rows(raw); seen=set(); chain=set(); consumed=False; final=None
    for offset,obj,pin in data:
        if obj.get('type') not in ('user','assistant'):continue
        if obj.get('sessionId')!=native_id or obj.get('isSidechain'):continue
        key=identifier(obj.get('uuid'))
        need(key not in seen, 'Repeated native message identity.');seen.add(key)
        msg=obj.get('message',{}); role=obj['type']
        need(msg.get('role')==role, 'Native role identity changed.')
        if role=='user':
            body=content(msg,'text')
            blocks=msg.get('content')
            tool_result=(type(blocks) is list and blocks and all(type(b) is dict and b.get('type')=='tool_result' for b in blocks))
            if body==envelope:
                need(not consumed, 'Repeated native owner envelope.')
                consumed=True;chain.add(key);continue
            if consumed and final is None and not tool_result:return None
        if not consumed or final is not None:continue
        need(obj.get('parentUuid') in chain, 'Native response is outside the owner branch.')
        chain.add(key)
        if role=='assistant' and msg.get('stop_reason')=='end_turn':
            text=_joined(msg.get('content'),hook=True)
            need(text.strip() and len(text.encode())<=32768, 'Native final exceeds its bound.')
            need(not any(type(b) is dict and b.get('type')=='tool_use' for b in msg['content']),
                 'Native final has pending tools.')
            model=msg.get('model')
            need(type(model) is str and model not in ('','unknown'), 'Native model is unavailable.')
            final={'key':key,'text':text,'row_sha256':pin,'row':obj,'offset':offset,
                   'source':{'uuid':key,'session':native_id,'text':text,'model':model,'timestamp':iso(obj.get('timestamp'))}}
    return final


class ManagedSources:
    """Resolve only an exact managed session inside setup/3 enrolled scope."""
    def __init__(self, setup, catalog, guard):
        need(setup.value['schema']=='ade-everyday-setup/3' and callable(guard))
        self.value=setup.value;self.catalog=catalog;self.guard=guard

    def resolve(self, item, session):
        self.guard('native_capture_audit')
        if item['mode']=='link_existing':
            need(item['provider'] in ('codex','claude') and session is None, 'Linked capture is unavailable.')
            binding=self.catalog.binding(item['binding_id'],item['provider'])
            need(binding==item['binding'], 'Linked capture identity changed.')
            root=(host.plain(Path(self.value['recipient']['profile']))/'sessions' if item['provider']=='codex'
                  else host.plain(Path(self.value['reviewer']['projects'])))
            return binding,native_snapshot.read_complete(Path(binding['transcript']),root)
        need(item['mode']=='new_chat' and session is not None, 'Managed native identity is not persisted.')
        native=identifier(session['native_id']);provider=item['provider']
        need(session['provider']==provider and session['workspace_id']==item['workspace_id']
             and native not in self.catalog.protected_ids, 'Managed session identity differs.')
        cwd=self.catalog.workspace(item['workspace_id'])
        if provider=='codex':return self.codex(native,cwd)
        need(provider=='claude', 'Unsupported managed provider.')
        return self.claude(native,cwd)

    def locked_account(self, session, expected):
        vault=host.plain(Path(self.value['vault']['path']))
        with closing(sqlite3.connect(vault.as_uri()+'?mode=ro',uri=True,timeout=.1)) as db:
            db.execute('PRAGMA query_only=ON')
            row=db.execute('SELECT account,account_locked FROM sessions WHERE id=?',(session,)).fetchone()
            need(row==(expected,1), 'Native capture account is not locked to the enrolled account.')

    def codex(self, native, cwd):
        entry=self.value['recipient'];root=host.plain(Path(entry['profile']))
        state=host.plain(root/'state_5.sqlite')
        with closing(sqlite3.connect(state.as_uri()+'?mode=ro',uri=True,timeout=.1)) as db:
            db.execute('PRAGMA query_only=ON')
            row=db.execute('SELECT rollout_path,cwd,archived,creator_account_id FROM threads WHERE id=?',(native,)).fetchone()
        need(row is not None and row[2]==0 and row[3]==entry['stable_id'], 'Native Codex metadata is unavailable.')
        path=native_snapshot.native_local_path(row[0])
        need(native_snapshot.native_local_path(row[1])==cwd and path.is_relative_to(root/'sessions')
             and path.name.endswith('-'+native+'.jsonl'), 'Native Codex workspace or source differs.')
        snap=native_snapshot.read_complete(path,root/'sessions');meta=rows(snap.raw)[0][1]
        p=meta.get('payload',{})
        need(meta.get('type')=='session_meta' and p.get('id')==native
             and p.get('source')=='cli' and p.get('creator_account_id')==entry['stable_id']
             and native_snapshot.native_local_path(p.get('cwd'))==cwd,
             'Managed Codex source identity is unproved.')
        self.locked_account('codex-'+native,entry['account'])
        return {'kind':'codex_cli','native_id':native,'transcript':str(path),'account':entry['account']},snap

    def claude(self, native, cwd):
        root=host.plain(Path(self.value['reviewer']['projects']));found=[];count=0
        for directory in root.iterdir():
            if hasattr(self.catalog, 'consume_work'):self.catalog.consume_work()
            count+=1;need(count<=4096, 'Claude project inventory exceeds its bound.')
            directory=host.plain(directory)
            if directory.is_dir():
                path=directory/(native+'.jsonl')
                if path.exists():found.append(path)
        need(len(found)==1, 'Managed Claude source is absent or ambiguous.')
        if hasattr(self.catalog, 'consume_source'):
            self.catalog.consume_source(host.plain(found[0]).stat().st_size)
        snap=native_snapshot.read_complete(found[0],root)
        own=[r for _,r,_ in rows(snap.raw) if r.get('type') in ('user','assistant') and not r.get('isSidechain')]
        need(own and all(r.get('sessionId')==native and Path(r.get('cwd',''))==cwd for r in own),
             'Managed Claude source or workspace differs.')
        account=self.value['operator']['binding']['account']
        self.locked_account(native,account)
        return {'kind':'claude_cli','native_id':native,'transcript_session':native,
                'transcript':str(found[0]),'account':account},snap


class Reader:
    def __init__(self, provider, sources, capture, maintenance, vault, linked_command=None):
        need(provider in ('codex','claude') and type(sources) is ManagedSources)
        if provider=='claude':need(type(capture) is ClaudeCapture)
        else:need(callable(capture))
        self.provider,self.sources,self.capture=provider,sources,capture
        self.maintenance,self.vault=maintenance,Path(vault)
        self.linked_command=linked_command

    def __call__(self, item, session, mid, envelope):
        need(item['provider']==self.provider);identifier(mid)
        binding,snap=self.sources.resolve(item,session)
        native=session['native_id'] if session is not None else binding['native_id']
        if self.provider=='claude' and session is None:
            from m2c_claude_source import associated_final
            need(callable(self.linked_command), 'Linked helper command is unavailable.')
            command=self.linked_command(binding,mid,envelope)
            if command is None:return {'state':'WAITING_FOR_INVOCATION'}
            final=associated_final(snap.raw,binding,mid,envelope,command)
        else:
            final=(claude_final if self.provider=='claude' else codex_final)(snap.raw,native,envelope)
        if final is None:return {'state':'WAITING_FOR_FINAL'}
        if self.provider=='claude':
            receipt=self.capture.verify(self.vault,binding,final['source'],self.maintenance)
        else:
            # The existing pinned Codex capture reader's public contract uses
            # codex_queue to select the decoder; this is not dispatch authority.
            receipt=self.capture({**binding,'kind':'codex_queue'},final['key'],final['text'])
            if receipt.get('state')=='CAPTURED':receipt={**receipt,'state':'VERIFIED'}
        if receipt.get('state')!='VERIFIED':return {'state':'CAPTURE_NOT_VERIFIED'}
        again,current=self.sources.resolve(item,session)
        need(again==binding and current==snap, 'Native evidence changed during capture audit.')
        self.sources.guard('native_capture_audit')
        return {'state':'VERIFIED','message_id':mid,'slot_id':item['slot_id'],'native_id':native,
                'envelope_sha256':sha(envelope.encode()),'consumed':True,'final':True,
                'text':final['text'],'source_key':final['key'],'source_sha256':final['row_sha256'],
                'capture_receipt':receipt}
