"""Native identity and canonical predecessor evidence; read-only, fail closed."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import sqlite3

def sha(raw):return hashlib.sha256(raw).hexdigest()
def ro(path):
    c=sqlite3.connect(Path(path).resolve().as_uri()+'?mode=ro',uri=True,timeout=3)
    c.row_factory=sqlite3.Row;c.execute('PRAGMA query_only=ON');return c

PROFILE=re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')

def claude_app_roots():
    """Stage B D7: the same discovery as the port's cairn.accounts._desktop_store_roots()
    (packaged Packages/Claude_*, %APPDATA%/Claude, Claude-Data/claude_*, macOS), in the
    same order, existing roots only, no machine-specific hash. Kept inside this frozen
    module rather than importing cairn. claude_app_record() still requires EXACTLY one
    record across all roots, so a duplicate anywhere is ambiguous and holds."""
    # Codex78 R4 P1: an unreadable candidate makes discovery incomplete -> raise (hold),
    # never silently drop it (a duplicate could then look unique).
    def children(parent,prefix):
        try:names=os.listdir(parent)
        except FileNotFoundError:return []
        except OSError as exc:raise ValueError('Claude app-record discovery is incomplete: '+str(exc)) from None
        return [Path(parent)/n for n in sorted(names) if n.startswith(prefix)]
    roots=[];local=os.environ.get('LOCALAPPDATA');appdata=os.environ.get('APPDATA')
    candidates=[]
    if local:candidates+=[pkg/'LocalCache'/'Roaming'/'Claude'/'claude-code-sessions' for pkg in children(Path(local,'Packages'),'Claude_')]
    if appdata:candidates.append(Path(appdata)/'Claude'/'claude-code-sessions')
    if local:candidates+=[data/'claude-code-sessions' for data in children(Path(local,'Claude-Data'),'claude_')]
    candidates.append(Path.home()/'Library'/'Application Support'/'Claude'/'claude-code-sessions')
    for p in candidates:
        try:st=os.stat(p)
        except FileNotFoundError:continue
        except OSError as exc:raise ValueError('Claude app-record discovery is incomplete: '+str(exc)) from None
        import stat as _stat
        if _stat.S_ISDIR(st.st_mode):roots.append(p)
    return roots

def claude_app_record(native_id,profile,roots=None):
    """The one app record for native_id under the exact account/profile path."""
    if not isinstance(profile,str) or not PROFILE.fullmatch(profile):raise ValueError('Claude app profile must be an exact account/profile pair.')
    if not re.fullmatch(r'local_[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}',native_id or ''):raise ValueError('Invalid Claude native id.')
    found=[p for p in ((r/profile/(native_id+'.json')) for r in (roots or claude_app_roots())) if p.is_file()]
    if len(found)!=1:raise ValueError('Claude native app identity is missing or ambiguous.')
    return found[0]

# Stage B D1: accepted chat series. Titles are PARSED into (series, number) and
# compared within one series; a title is never built for comparison (Codex68 #3).
# Between prefix words a written separator accepts any of - – — ·, a space needs space.
SERIES=('Cairn - Continuity','II Cairn Bug Repair')
_SEP=r'\s*[-–—·]\s*'

def _prefix_pattern(prefix):
    parts=re.split(r'(\s*[-–—·]\s*|\s+)',prefix)
    return ''.join(re.escape(p) if i%2==0 else (_SEP if p.strip() else r'\s+') for i,p in enumerate(parts))

def series_number(title,seat_word):
    """(series, number) for '<series><sep><seat_word> N' in exactly one accepted series, else None."""
    if not isinstance(title,str):return None
    hits=[]
    for prefix in SERIES:
        m=re.fullmatch(_prefix_pattern(prefix)+_SEP+re.escape(seat_word)+r'\s+([0-9]{1,6})',title)
        if m:hits.append((prefix,int(m[1])))
    return hits[0] if len(hits)==1 else None

def numbered(seat,binding):
    """(number, verified native title) in exactly one accepted series; callers
    re-derive the series from that title with series_number()."""
    from native_titles import title_for
    title=title_for(binding)
    found=series_number(title.get('title'),seat.capitalize())
    if not title.get('verified') or not found:raise ValueError('Native continuity title is not verified.')
    number=found[1]
    if not re.fullmatch(seat.capitalize()+r' 0*'+str(number),binding['label']):raise ValueError('Binding label does not match native title.')
    return number,title

def series_of(title,seat):
    found=series_number(title.get('title'),seat.capitalize())
    return found[0] if found else None

def one_series(found):
    if len({series for series,*_ in found})!=1:raise ValueError('Successor chain crosses chat series; reseat explicitly.')

def created_successor(source,successor_id,title):
    """The ONE completed native codex_app create_thread record in the
    predecessor's own transcript that created successor_id under the same series
    and number as title. title is a native title string or a (series, number)
    pair. Cairn notes (any caller) are never lineage evidence. Returns the record hash."""
    expected=tuple(title) if isinstance(title,tuple) else series_number(title,'Codex')
    if (not isinstance(expected,tuple) or len(expected)!=2 or expected[0] not in SERIES
            or type(expected[1]) is not int):raise ValueError('Successor was created under a different title.')
    found=[]
    with Path(source).open('rb') as f:
        for raw in f:
            if b'create_thread' not in raw or not raw.endswith(b'\n'):continue
            row=json.loads(raw);p=row.get('payload',{});item=p.get('item',{})
            if row.get('type')!='event_msg' or p.get('type')!='item_completed' or item.get('type')!='McpToolCall':continue
            if item.get('server')!='codex_app' or item.get('tool')!='create_thread' or item.get('status')!='completed':continue
            try:result=json.loads(item['result']['content'][0]['text'])
            except (KeyError,IndexError,TypeError,ValueError):continue
            if result.get('threadId')==successor_id:
                if series_number(item.get('arguments',{}).get('title'),'Codex')!=expected:raise ValueError('Successor was created under a different title.')
                found.append(sha(raw))
    if len(found)!=1:raise ValueError('Predecessor transcript has no single native creation record for its successor.')
    return found[0]

PROOF_FIELDS={'schema','seat','predecessor_native_id','successor_native_id','predecessor_observers_stopped',
              'successor_observers','challenge','verified_at_unix'}

def succession_proof(app,doc,old,new,now=None):
    """Structured 'ade-succession-proof/1' document, checked field by field (a
    hash pin alone proves nothing about contents). Successor observers must be
    within an unexpired lease; the peer challenge reply must be an active, local
    (non-cloud) Cairn note echoing the exact challenge token."""
    import time
    now=time.time() if now is None else now
    if not isinstance(doc,dict) or set(doc)!=PROOF_FIELDS or doc['schema']!='ade-succession-proof/1':raise ValueError('Succession evidence must be exactly ade-succession-proof/1.')
    if doc['seat']!='codex' or doc['predecessor_native_id']!=old['native_id'] or doc['successor_native_id']!=new['native_id']:raise ValueError('Succession evidence names a different seat or chat.')
    if doc['predecessor_observers_stopped'] is not True:raise ValueError('Succession evidence does not show predecessor observers stopped.')
    obs=doc['successor_observers']
    if not isinstance(obs,dict) or set(obs)!={'peer_pid','context_pid','lease_expires_unix'} or not all(isinstance(obs[k],int) and obs[k]>0 for k in obs):raise ValueError('Succession evidence lacks successor observer PIDs and lease.')
    if obs['lease_expires_unix']<=now:raise ValueError('Successor observer lease has expired.')
    if not isinstance(doc['verified_at_unix'],(int,float)) or not 0<=now-doc['verified_at_unix']<=6*3600:raise ValueError('Succession evidence is stale or from the future.')
    ch=doc['challenge']
    if not isinstance(ch,dict) or set(ch)!={'token','reply_node'} or not re.fullmatch(r'[A-Za-z0-9-]{8,80}',str(ch['token'])) or not re.fullmatch(r'[0-9a-f]{12}',str(ch['reply_node'])):raise ValueError('Succession evidence lacks the challenge token and reply node.')
    c=ro(app.config['cairn_capture']['vault_path'])
    try:row=c.execute("SELECT session,status,query FROM nodes WHERE id=?",(ch['reply_node'],)).fetchone()
    finally:c.close()
    if not row or row['status']!='active' or str(row['session']).startswith('mcp-cairn-cloud-bridge') or ch['token'] not in row['query']:raise ValueError('Challenge reply is missing, inactive, cloud-sourced or does not echo the token.')
    return True

def open_root_turns(report):
    """Started turns with no completion or abort that no LATER completed turn supersedes.
    Ignores inspect's 'root' and 'final' flags: neither records who wrote the item, so a
    child-authored item or final answer must not make a busy turn look finished
    (Codex76 R2 P1-4, Codex77 R3 P1). Only task_complete / abort close a turn."""
    turns=list(report['turns'].values())
    done=[t for t in turns if t.get('started') and t.get('completed')]
    return [t for t in turns if t.get('started') and not (t.get('completed') or t.get('aborted'))
            and not any(n['first']>t['last'] for n in done)]

def succession_facts(chain,inspect=None,resolve=None):
    """D3 (Codex): every predecessor in the chain is quiescent NOW (latest tail: no open
    root turn; a newer start after any old stop counts as open; a partial tail, parse
    failure, source change or wrong id raises, so it holds) and the successor has
    started (at least one completed root turn). Read-only."""
    from codex_frontier import inspect as native_inspect, resolve_source
    inspect=inspect or native_inspect;resolve=resolve or resolve_source
    for b in chain[:-1]:
        source,_=resolve(b['transcript'],b['native_id'])
        if open_root_turns(inspect(Path(source))):raise ValueError('Predecessor '+str(b.get('label'))+' still has a turn in progress; held.')
    source,_=resolve(chain[-1]['transcript'],chain[-1]['native_id'])
    turns=inspect(Path(source))['turns'].values()
    if not any(t.get('started') and t.get('completed') for t in turns):
        raise ValueError('Successor '+str(chain[-1].get('label'))+' has not completed a turn yet; waiting.')
    return True

def _jsonl(path):
    """All records of a complete JSONL file; a partial last line or bad JSON raises."""
    raw=Path(path).read_bytes()
    if raw and not raw.endswith(b'\n'):raise ValueError('Incomplete native source record.')
    return [json.loads(line) for line in raw.splitlines() if line.strip()]

def claude_quiet(path):
    """D3 (Claude): among this session's own main-chain records (sessionId equal to the
    transcript name, not isSidechain), the last user/assistant record is a final
    assistant end_turn. Side chains and foreign-session rows never count (Codex76 P1-3);
    no own record at all is not quiet."""
    own=Path(path).stem
    rows=[r for r in _jsonl(path) if isinstance(r,dict) and r.get('type') in ('user','assistant')
          and r.get('isSidechain') is not True and r.get('sessionId')==own]
    last=rows[-1] if rows else None
    return bool(last and last.get('type')=='assistant' and (last.get('message') or {}).get('stop_reason')=='end_turn')

def stop_marker(cwd):
    """Explicit listing of the workspace and its outputs folder (Codex78 R4 P1): a reason
    if a STOPPED-*.json exists or either folder cannot be read; outputs may be absent."""
    try:names=os.listdir(cwd)
    except OSError:return 'the chat workspace is missing or unreadable'
    try:outs=os.listdir(Path(cwd)/'outputs')
    except FileNotFoundError:outs=[]
    except OSError:return 'the chat outputs folder is unreadable'
    if any(n.startswith('STOPPED-') and n.endswith('.json') for n in names+outs):return 'the chat has written a STOPPED handoff file'
    return None

def stopped_now(binding):
    """Cheap intent-time stop evidence for a followed seat (Codex76 P1-1): a reason if the
    chat has stopped or cannot be read, else None. Codex: STOPPED-*.json in its workspace
    (root or outputs). Claude: its one app record is archived."""
    try:
        if binding.get('kind')=='codex_queue':
            with Path(binding['transcript']).open('rb') as f:head=json.loads(f.readline(2*1024*1024)).get('payload',{})
            if head.get('id')!=binding.get('native_id') or not head.get('cwd'):return 'native source header does not match'
            return stop_marker(Path(head['cwd']))
        if binding.get('kind')=='claude_file_inbox':
            meta=json.loads(claude_app_record(binding['native_id'],binding.get('app_profile')).read_bytes())
            return None if meta.get('isArchived') is False else 'the chat is archived'
        return 'unsupported seat kind'
    except Exception as exc:
        return type(exc).__name__+': '+str(exc)

def claude_succession_facts(chain,profile,roots=None):
    for b in chain[:-1]:
        if not claude_quiet(b['transcript']):raise ValueError('Predecessor '+str(b.get('label'))+' still has a turn in progress; held.')
    meta=json.loads(claude_app_record(chain[-1]['native_id'],profile,roots).read_bytes())
    if type(meta.get('completedTurns')) is not int or meta['completedTurns']<1:
        raise ValueError('Successor '+str(chain[-1].get('label'))+' has not completed a turn yet; waiting.')
    return True

def claude_hop(a,b,expected,profile,final,roots=None,projects=None):
    """D2: one Claude hop a->b from b's own app record (local app lineage evidence,
    not author intent). Returns a hash of the STABLE lineage fields only."""
    meta=json.loads(claude_app_record(b['native_id'],profile,roots).read_bytes())
    spawned=meta.get('spawnedFrom')
    if meta.get('sessionId')!=b['native_id'] or meta.get('cliSessionId')!=b.get('transcript_session'):raise ValueError('Claude identity is mismatched.')
    if not isinstance(spawned,dict) or spawned.get('sessionId')!=a['native_id']:raise ValueError('Claude successor was not started from its predecessor.')
    if series_number(meta.get('title'),'Claude')!=tuple(expected):raise ValueError('Successor was created under a different title.')
    if final and meta.get('isArchived') is not False:raise ValueError('Claude successor is archived.')
    t=Path(b['transcript']);projects=projects or (Path.home()/'.claude/projects')
    if t.name!=str(meta['cliSessionId'])+'.jsonl' or not t.resolve().is_relative_to(Path(projects).resolve()):raise ValueError('Claude transcript does not match its app record.')
    cwd=next((r['cwd'] for r in _jsonl(t) if isinstance(r,dict) and isinstance(r.get('cwd'),str)),None)
    if cwd is None or os.path.normcase(cwd)!=os.path.normcase(str(meta.get('cwd',''))):raise ValueError('Claude transcript cwd does not match its app record.')
    stable={'sessionId':meta['sessionId'],'cliSessionId':meta['cliSessionId'],'title':meta['title'],'cwd':meta.get('cwd'),'spawnedFrom':spawned['sessionId']}
    return sha(json.dumps(stable,sort_keys=True).encode())

def lineage(app,seat,chain,evidence):
    """Retired-predecessor proof. Codex: every hop old->...->new must be the
    predecessor's own native create_thread of the next numbered chat. Claude (D2):
    every successor's own app record names its predecessor in spawnedFrom; skipped seats
    were never bound in this ADE; owner-reviewed evidence files (successor
    challenge/observer receipts, predecessor stop receipts) are hash-pinned."""
    from codex_frontier import resolve_source
    if seat not in ('codex','claude'):raise ValueError('Unknown seat for retired-predecessor transfer.')
    # Stage B D3: native facts re-read on every call (prepare and commit) replace the
    # required observer-lease file; a pinned evidence file stays optional and, if
    # given, is still checked in full. Facts are not part of the returned structure.
    if not isinstance(evidence,dict) or len(evidence)>1:raise ValueError('At most one pinned succession evidence file is allowed.')
    if len(chain)<2:raise ValueError('A retired transfer needs a predecessor and a successor.')
    profile=chain[-1].get('app_profile')
    if seat=='claude':
        # Stage B D2: Claude lineage comes from app records; the Codex-only
        # observer/challenge document does not apply.
        if evidence:raise ValueError('Claude succession uses app lineage records, not evidence files.')
        claude_succession_facts(chain,profile)
    else:succession_facts(chain)
    for path,digest in evidence.items():
        p=Path(path)
        if not p.is_absolute() or not p.is_file() or not re.fullmatch(r'[0-9a-f]{64}',str(digest)) or sha(p.read_bytes())!=digest:raise ValueError('Pinned evidence file is missing or changed: '+str(path))
        succession_proof(app,json.loads(p.read_bytes()),chain[0],chain[-1])
    with app.connection() as db:
        bound={r[0] for r in db.execute('SELECT native_id FROM seat_history WHERE seat=?',(seat,))}
    for b in chain[1:-1]:
        if b['native_id'] in bound:raise ValueError('A skipped seat was bound in this ADE; transfer it normally.')
    found=[]
    for b in chain:
        n,t=numbered(seat,b);found.append((series_of(t,seat),n))
    one_series(found)
    numbers=[n for _,n in found]
    if numbers!=list(range(numbers[0],numbers[0]+len(numbers))):raise ValueError('Successor chain must be consecutive numbered native chats.')
    hops=[]
    for i,((a,b),(series,n)) in enumerate(zip(zip(chain,chain[1:]),found[1:])):
        if seat=='claude':
            hops.append({'from':a['native_id'],'to':b['native_id'],'record_sha256':claude_hop(a,b,(series,n),profile,final=i==len(chain)-2)})
            continue
        source,_=resolve_source(a['transcript'],a['native_id'])
        hops.append({'from':a['native_id'],'to':b['native_id'],'record_sha256':created_successor(source,b['native_id'],(series,n))})
    return {'hops':hops,'evidence':dict(sorted(evidence.items()))}

def identity(app,seat,old,new,skipped=(),account_transition=None):
    from messaging import validate_source
    from messaging_evidence import session
    expected={'codex':'codex_queue','claude':'claude_file_inbox'}[seat]
    if old['kind']!=expected or new['kind']!=expected:raise ValueError('Unsupported native seat.')
    numbers=[];titles=[];found=[]
    for b in (old,*skipped,new):
        if b.get('kind')!=expected:raise ValueError('Unsupported native seat.')
        n,t=numbered(seat,b);numbers.append(n);titles.append(t);found.append((series_of(t,seat),n))
    one_series(found)
    if numbers!=list(range(numbers[0],numbers[0]+len(numbers))):raise ValueError('Successor chain must be consecutive numbered native chats.')
    titles=[titles[0],titles[-1]]
    validate_source(new)
    source=Path(new['transcript']).resolve()
    with source.open('rb') as f:head=json.loads(f.readline(2*1024*1024))
    if seat=='codex':
        if not source.is_relative_to((Path.home()/'.codex/sessions').resolve()):raise ValueError('Successor must have an active native transcript.')
        p=head['payload']
        if p.get('source')!='vscode' or not Path(p.get('cwd','')).resolve().is_relative_to((Path.home()/'Documents/Codex').resolve()):raise ValueError('Wrong native root or workspace.')
        from codex_frontier import resolve_source
        old_source,_=resolve_source(old['transcript'],old['native_id'])
        with Path(old_source).open('rb') as f:old_head=json.loads(f.readline(2*1024*1024))['payload']
        if p.get('creator_account_id')!=old_head.get('creator_account_id') or p.get('creator_user_id')!=old_head.get('creator_user_id'):raise ValueError('Native creator account changed.')
    else:
        if not source.is_relative_to((Path.home()/'.claude/projects').resolve()):raise ValueError('Wrong Claude transcript root.')
        # Same account/profile is enforced by resolving BOTH records under the
        # successor's exact profile. The predecessor may be archived (retired).
        for b,title in zip((old,new),titles):
            profile=b.get('app_profile') if account_transition is not None else new.get('app_profile')
            meta=json.loads(claude_app_record(b['native_id'],profile).read_bytes())
            if meta.get('sessionId')!=b['native_id'] or meta.get('cliSessionId')!=b['transcript_session']:raise ValueError('Claude identity is mismatched.')
            if b is new and meta.get('isArchived') is not False:raise ValueError('Claude successor is archived.')
            if meta.get('title')!=title['title']:raise ValueError('Claude app and transcript titles disagree.')
    # A fresh identity card must have reached canonical capture first. Never infer
    # attribution from a path, channel name, or the provider used by this process.
    c=ro(app.config['cairn_capture']['vault_path'])
    try:
        accounts=[c.execute('SELECT account,account_locked FROM sessions WHERE id=?',(session(b),)).fetchone() for b in (old,new)]
        if not all(r and r['account'] and r['account_locked']==1 for r in accounts):raise ValueError('Same-account canonical identity is not established.')
        if account_transition is not None:
            expected_transition={'seat':seat,'old_native_id':old['native_id'],'new_native_id':new['native_id'],
                                 'old_account':accounts[0]['account'],'new_account':accounts[1]['account']}
            if seat!='claude' or skipped or account_transition!=expected_transition or accounts[0]['account']==accounts[1]['account']:
                raise ValueError('Account transition does not name this exact Claude source, destination and locked account pair.')
            # Each account must have its own exact native Desktop proof. No row
            # is relabelled, and a same-account policy never takes this branch.
            registry=json.loads((Path.home()/'.cairn/accounts.json').read_bytes())
            for b,row in zip((old,new),accounts):
                record=registry.get(row['account'])
                if not isinstance(record,dict) or record.get('stable_id')!=b['app_profile'].split('/')[0]:
                    raise ValueError('Canonical account does not match the exact registered Desktop account.')
        elif accounts[0]['account']!=accounts[1]['account']:
            raise ValueError('Same-account canonical identity is not established.')
        account=accounts[0]['account']
    finally:c.close()
    result={'account':account,'titles':[x['title'] for x in titles],'native_source':str(source),'source_header_sha256':sha(json.dumps(head,sort_keys=True).encode())}
    if account_transition is not None:result['account_transition']=account_transition
    return result

def drain(app,seat,binding):
    from messaging_evidence import Canonical,session
    source=Path(binding['transcript'])
    if seat=='codex':
        from codex_frontier import resolve_source
        source=Path(resolve_source(source,binding['native_id'])[0])
    raw=source.read_bytes()
    if not raw.endswith(b'\n'):raise ValueError('Predecessor source has an incomplete record.')
    if seat=='claude':
        rows=[json.loads(line) for line in raw.splitlines()]
        relevant=[r for r in rows if r.get('sessionId')==binding['transcript_session'] and not r.get('isSidechain') and r.get('type') in ('user','assistant')]
        if not relevant or relevant[-1].get('type')!='assistant' or relevant[-1].get('message',{}).get('stop_reason')!='end_turn':return {'ready':False}
        from messaging_evidence import final_text
        latest='\n'.join(x['text'] for x in relevant[-1].get('message',{}).get('content',[]) if isinstance(x,dict) and x.get('type')=='text')
        finals=[{'position':'last native final','text':latest}]
        with app.connection() as db:
            for delivery in db.execute("SELECT d.message_id,d.binding,m.rowid AS position FROM deliveries d JOIN messages m ON m.id=d.message_id WHERE d.recipient='claude' AND d.state='REPLIED'"):
                if json.loads(delivery['binding'])['native_id']!=binding['native_id']:continue
                text=final_text(db.execute('SELECT body FROM observations WHERE message_id=? AND recipient=\'claude\' ORDER BY rowid',(delivery['message_id'],)))
                finals.append({'position':delivery['position'],'text':text})
        canon=Canonical(app.config['cairn_capture']['vault_path'])
        try:missing=[{'position':item['position'],'sha256':sha((item['text'] or '').encode())} for item in finals if not item['text'] or not canon.matching(binding,item['text'])]
        finally:canon.db.close()
        return {'ready':not missing,'source':str(source),'source_sha256':sha(raw),'final_receipts':[],'missing':missing}
    from codex_frontier import inspect
    frontier=inspect(source);dead={r['turn_id'] for r in frontier['dead_no_final']}
    complete={k for k,t in frontier['turns'].items() if t['root'] and t['completed'] and not t['aborted']}
    pending=[t for k,t in frontier['turns'].items() if t['root'] and not t['completed'] and not t['aborted'] and k not in dead]
    if pending or not complete:return {'ready':False}
    capture=app.config['cairn_capture'];redact=Path(capture['source_root'])/'cairn/redact.py'
    if sha(redact.read_bytes())!=capture['pins']['redact.py']:raise ValueError('Canonical redactor pin changed.')
    spec=importlib.util.spec_from_file_location('transfer_redactor',redact)
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    c=ro(capture['vault_path']);receipts=[];seen=set()
    try:
        for line in raw.splitlines():
            row=json.loads(line);p=row.get('payload',{});item=p.get('item',{})
            if row.get('type')!='event_msg' or p.get('type')!='item_completed' or item.get('type')!='AgentMessage' or item.get('phase') not in ('final','final_answer') or p.get('turn_id') not in complete:continue
            if item.get('author') not in (None,'/root'):raise ValueError('Non-root native final.')
            parts=item.get('content',[])
            text=parts if isinstance(parts,str) else '\n'.join(x if isinstance(x,str) else x['text'] for x in parts if isinstance(x,str) or isinstance(x,dict) and isinstance(x.get('text'),str))
            clean=module.scrub(text)
            r=c.execute("SELECT n.id,n.speaker,n.model,n.episodic_text,n.status,b.text_repr_sha256,b.turn_id FROM turn_bindings b JOIN nodes n ON n.id=b.node_id WHERE b.session=? AND b.id_namespace='codex_item' AND b.msg_id=?",(session(binding),item.get('id'))).fetchone()
            checks={'completed':True,'speaker':bool(r and r['speaker']=='agent'),'active':bool(r and r['status']=='active'),'turn_id':bool(r and r['turn_id']==p['turn_id']),'hash':bool(r and r['text_repr_sha256']==sha(clean.encode())),'full_text':bool(r and r['episodic_text']==(r['model'] or 'agent')+' said: '+clean)}
            receipts.append({'turn_id':p['turn_id'],'message_id':item.get('id'),'node_id':r['id'] if r else None,'verified_full_body':all(checks.values()),'checks':checks});seen.add(p['turn_id'])
    finally:c.close()
    return {'ready':bool(receipts) and seen==complete and all(x['verified_full_body'] for x in receipts),'source':str(source),'source_sha256':sha(raw),'final_receipts':receipts}
