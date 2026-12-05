"""One delivery/page per admitted tick; atomic observations + reader revision.

A rolling anchor detects local prefix edits, not arbitrary old-prefix rewriting.
Missing/archived sources need explicit rebinding; no reset, reemit, or resend.
"""
import platform_api as host
import copy
import hashlib
import json
import os
from pathlib import Path
import stat
import time
from maintenance_runtime import Held
from native_parser import initial, parse, DeliveryHeld
import native_audit
import claude_compaction
import native_snapshot
import live_prefix

PAGE_BYTES=1048576
PAGE_LINES=512
TICK_PAGES=4
TICK_SECONDS=.20
ACTIVE=('QUEUED','DELIVERY_UNKNOWN','CONSUMED')


def encoded(obj):return json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(',',':'))
def sha(raw):return hashlib.sha256(raw).hexdigest()
def identity(info):return [info.st_dev,info.st_ino]


def page(row, previous, *, lines=PAGE_LINES, byte_limit=PAGE_BYTES):
    return live_prefix.run(object(),lambda:_page(row,previous,lines=lines,byte_limit=byte_limit))


def _page(row, previous, *, lines=PAGE_LINES, byte_limit=PAGE_BYTES):
    if not 1<=lines<=PAGE_LINES or not 1<=byte_limit<=PAGE_BYTES:raise ValueError('Invalid page budget')
    binding=json.loads(row['binding']);path=Path(binding['transcript'])
    if binding.get('kind') not in ('codex_queue','claude_file_inbox'):raise DeliveryHeld('UNSUPPORTED_NATIVE_KIND')
    if path.suffix.lower() in ('.gz','.zst','.zip'):raise DeliveryHeld('ARCHIVE_REBIND_REQUIRED')
    try:info=path.lstat()
    except FileNotFoundError:raise DeliveryHeld('ARCHIVE_REBIND_REQUIRED') from None
    if not stat.S_ISREG(info.st_mode) or host.is_link(info):raise DeliveryHeld('SOURCE_CONFLICT')
    if binding['kind']=='claude_file_inbox' and info.st_size>native_snapshot.MAX_BYTES:
        raise DeliveryHeld('CLAUDE_TRANSCRIPT_RETENTION_LIMIT')
    state=copy.deepcopy(previous) if previous else {'offset':0,'identity':identity(info),'anchor_start':0,'anchor_length':0,'anchor_sha':sha(b''),'parser':initial(),'validated':False}
    if state['identity']!=identity(info) or info.st_size<state['offset'] or info.st_size<row['source_offset']:raise DeliveryHeld('SOURCE_CONFLICT')
    auditing=state.get('phase')=='AUDIT'
    observations=[];used=0;count=0;start=state['offset'];chunks=[]
    compact_snapshot=None;compact_proof={}
    state.pop('compaction_snapshot',None)
    with path.open('rb') as f:
        opened=os.fstat(f.fileno())
        if identity(opened)!=state['identity']:raise DeliveryHeld('SOURCE_CONFLICT')
        f.seek(state['anchor_start'])
        if sha(f.read(state['anchor_length']))!=state['anchor_sha']:raise DeliveryHeld('SOURCE_CONFLICT')
        if auditing:
            anchor=state['association_anchor'];f.seek(anchor['start'])
            if sha(f.read(anchor['length']))!=anchor['sha']:raise DeliveryHeld('SOURCE_CONFLICT')
        f.seek(start)
        for _ in range(lines):
            pos=f.tell();remaining=byte_limit-used
            if remaining<=0:break
            raw=f.readline(remaining+1)
            if len(raw)>remaining:
                if used==0 and remaining==PAGE_BYTES:raise DeliveryHeld('OVERSIZE_NATIVE_LINE')
                break
            if not raw or not raw.endswith(b'\n'):break
            end=pos+len(raw)
            if compact_snapshot is not None and end>len(compact_snapshot.raw):break
            if pos<row['source_offset']<end:raise DeliveryHeld('INVALID_SOURCE_FRONTIER')
            try:obj=json.loads(raw)
            except ValueError:
                if binding['kind']=='codex_queue' or pos==0:raise DeliveryHeld('INVALID_NATIVE_JSON') from None
                obj={}
            if not isinstance(obj,dict):raise DeliveryHeld('INVALID_NATIVE_RECORD')
            compact_verified=False
            if binding['kind']=='claude_file_inbox':
                state['claude_rows']=state.get('claude_rows',0)+1
                if state['claude_rows']>native_snapshot.MAX_ROWS:raise DeliveryHeld('CLAUDE_TRANSCRIPT_RETENTION_LIMIT')
                if claude_compaction.marker(obj):
                    if compact_snapshot is None:
                        compact_snapshot=live_prefix.read(path,path.parent)
                        first=json.loads(compact_snapshot.raw.split(b'\n',1)[0])
                        compact_proof,_=claude_compaction.verified(compact_snapshot.raw,
                            binding['transcript_session'],binding.get('cwd',first.get('cwd')),check=compact_snapshot.cycle.check)
                    compact_verified=compact_proof.get(pos)==sha(raw)
            if pos==0:
                if binding['kind']=='codex_queue':
                    valid=obj.get('type')=='session_meta' and obj.get('payload',{}).get('id')==binding['native_id']
                else:valid=obj.get('sessionId')==binding['transcript_session'] and Path(binding['inbox']).name=='claude-inbox'
                if not valid:raise DeliveryHeld('SOURCE_IDENTITY_MISMATCH')
                state['validated']=True
            if auditing:native_audit.observe(state['audit'],obj,pos,state['parser']['turn'])
            else:
                batch=parse(state['parser'],obj,pos,binding,row['message_id'],row['envelope'],
                            bootstrap=pos<row['source_offset'],compaction_verified=compact_verified)
                if binding['kind']=='claude_file_inbox':
                    for _,value in batch:
                        if value.get('type')=='reply':value['native_row_sha256']=sha(raw)
                observations.extend(batch)
            state['offset']=end;used+=len(raw);count+=1;chunks.append(raw)
            if not auditing and state['parser']['stopped']:break
        # Recheck exact bytes read and old anchor before producing a commit token.
        f.seek(start)
        if f.read(used)!=b''.join(chunks):raise DeliveryHeld('SOURCE_CONFLICT')
        f.seek(state['anchor_start'])
        if sha(f.read(state['anchor_length']))!=state['anchor_sha']:raise DeliveryHeld('SOURCE_CONFLICT')
        state['anchor_start']=max(0,state['offset']-4096)
        state['anchor_length']=state['offset']-state['anchor_start']
        f.seek(state['anchor_start']);state['anchor_sha']=sha(f.read(state['anchor_length']))
        after=os.fstat(f.fileno())
        if identity(after)!=state['identity'] or after.st_size<state['offset'] or identity(path.stat())!=state['identity']:raise DeliveryHeld('SOURCE_CONFLICT')
    if compact_snapshot is not None:
        live_prefix.recheck(compact_snapshot)
        if list(compact_snapshot.stamp[:2])!=state['identity']:raise DeliveryHeld('SOURCE_CONFLICT')
        state['compaction_snapshot']={'length':len(compact_snapshot.raw),'sha':compact_snapshot.sha256}
    state['commit_page']={'start':start,'length':used,'sha':sha(b''.join(chunks)),'end':start+used}
    state['bootstrap_remaining']=max(0,row['source_offset']-state['offset'])
    state['source_size_observed']=after.st_size
    state['audit_wait']=False
    parser=state['parser'];target=row['state'];reason=None
    if parser.get('ambiguous'):target='SOURCE_CONFLICT'
    elif parser.get('interrupted'):target='INTERRUPTED'
    elif parser['final']:target='REPLIED'
    elif parser['consumed']:target='CONSUMED'
    if parser.get('audit') and not parser['final']:
        if not auditing:
            state['phase']='AUDIT';state['audit']={'current':None,'turns':{}}
            state['association_anchor']={'start':state['anchor_start'],'length':state['anchor_length'],'sha':state['anchor_sha']}
            state.update(offset=0,anchor_start=0,anchor_length=0,anchor_sha=sha(b''))
        elif state['offset']==after.st_size:
            proof=native_audit.conclude(state['audit'],parser['turn'],parser['audit'],binding['native_id'])
            if proof:observations.append(proof);target='INTERRUPTED'
            else:state['audit_wait']=True
    return state,observations,target,reason,{'lines':count,'bytes':used}


def inbox_receipt(row):
    binding=json.loads(row['binding'])
    if row['state']!='DELIVERY_UNKNOWN' or binding.get('kind')!='claude_file_inbox':return None
    inbox=Path(binding['inbox']);path=inbox/(row['message_id']+'.json')
    if path.parent!=inbox or inbox.name!='claude-inbox':raise DeliveryHeld('INVALID_INBOX_BINDING')
    expected=json.dumps({'schema':'ade-claude-inbox/1','id':row['message_id'],'envelope':row['envelope']},ensure_ascii=False,sort_keys=True).encode('utf-8')
    try:
        info=path.lstat()
        if not stat.S_ISREG(info.st_mode) or host.is_link(info):raise DeliveryHeld('INBOX_SOURCE_CONFLICT')
        with path.open('rb') as f:actual=f.read(65537)
    except FileNotFoundError:return 'NOT_SENT',{'source':'published_inbox_file','detail':'No published inbox file; no automatic retry.'}
    if len(actual)>65536:raise DeliveryHeld('INBOX_SOURCE_CONFLICT')
    same=sha(actual)==sha(expected)
    return ('QUEUED' if same else 'SOURCE_CONFLICT'),{'source':'published_inbox_file','sha256':sha(actual),'matched':same}


def verify_page(row,state):
    path=Path(json.loads(row['binding'])['transcript']);token=state['commit_page']
    with path.open('rb') as f:
        info=os.fstat(f.fileno())
        if identity(info)!=state['identity'] or info.st_size<token['end']:raise DeliveryHeld('SOURCE_CONFLICT')
        compact=state.get('compaction_snapshot')
        if compact:
            if not 0<compact['length']<=native_snapshot.MAX_BYTES:raise DeliveryHeld('SOURCE_CONFLICT')
            # The graph proof covered the whole prefix, not just this page.
            if sha(f.read(compact['length']))!=compact['sha']:raise DeliveryHeld('SOURCE_CONFLICT')
        f.seek(token['start'])
        if sha(f.read(token['length']))!=token['sha']:raise DeliveryHeld('SOURCE_CONFLICT')
        for anchor in ({'start':state['anchor_start'],'length':state['anchor_length'],'sha':state['anchor_sha']},state.get('association_anchor')):
            if anchor:
                f.seek(anchor['start'])
                if sha(f.read(anchor['length']))!=anchor['sha']:raise DeliveryHeld('SOURCE_CONFLICT')
        if identity(path.stat())!=state['identity']:raise DeliveryHeld('SOURCE_CONFLICT')


class Reconciler:
    def __init__(self,app,*,fault=lambda stage:None):self.app,self.fault=app,fault

    def initialize(self):
        m=self.app.maintenance;m.require('maintenance_schema')
        with self.app.connection() as c,m.bounded(c):
            c.execute('BEGIN IMMEDIATE')
            c.execute('CREATE TABLE IF NOT EXISTS native_reader(message_id TEXT NOT NULL,recipient TEXT NOT NULL,revision INTEGER NOT NULL,body TEXT NOT NULL,held TEXT,PRIMARY KEY(message_id,recipient))')
            c.execute('CREATE TABLE IF NOT EXISTS native_read_failures(message_id TEXT NOT NULL,recipient TEXT NOT NULL,consecutive INTEGER NOT NULL,PRIMARY KEY(message_id,recipient))')
            c.execute('CREATE TABLE IF NOT EXISTS native_schedule(id INTEGER PRIMARY KEY CHECK(id=1),position INTEGER NOT NULL)')
            c.execute('INSERT OR IGNORE INTO native_schedule VALUES(1,0)')
            m.require('maintenance_schema')

    def step(self):
        app=self.app;m=app.maintenance;m.require('native_reconcile')
        if not m.lock.acquire(blocking=False):raise Held('Maintenance is already running.')
        try:
            start=time.monotonic();results=[]
            for _ in range(TICK_PAGES):
                result=self._step();results.append(result)
                if result['state']!='PROGRESSED' or not result.get('bootstrap_remaining') or not result.get('bytes') or time.monotonic()-start>=TICK_SECONDS:break
            return {**results[-1],'pages':len(results),'bytes':sum(r.get('bytes',0) for r in results),'lines':sum(r.get('lines',0) for r in results),'elapsed_seconds':time.monotonic()-start}
        finally:m.lock.release()

    def _step(self):
        app=self.app;m=app.maintenance
        with app.connection() as c,m.bounded(c):
            cursor=c.execute('SELECT position FROM native_schedule WHERE id=1').fetchone()[0]
            sql="SELECT d.rowid AS position,d.*,r.revision AS reader_revision,r.body AS reader_body FROM deliveries d LEFT JOIN native_reader r ON r.message_id=d.message_id AND r.recipient=d.recipient WHERE d.state IN ('QUEUED','DELIVERY_UNKNOWN','CONSUMED') AND r.held IS NULL "
            row=c.execute(sql+'AND d.rowid>? ORDER BY d.rowid LIMIT 1',(cursor,)).fetchone()
            if row is None:row=c.execute(sql+'ORDER BY d.rowid LIMIT 1').fetchone()
            if row is None:return {'state':'IDLE'}
            row=dict(row)
        if len(row['binding'].encode())>8192 or len(row['envelope'].encode())>32768:raise Held('Invalid delivery size.')
        previous=json.loads(row['reader_body']) if row['reader_body'] else None
        receipt=None;read_wait=False
        binding=json.loads(row['binding'])
        if row['state']=='DELIVERY_UNKNOWN' and binding.get('kind')=='claude_file_inbox':
            m.require('native_receipt_audit')
        try:
            receipt=inbox_receipt(row)
            if receipt is not None:
                state=previous;observations=[];target=receipt[0];reason=None;budget={}
            else:state,observations,target,reason,budget=page(row,previous)
        except live_prefix.LiveSourceDefer:
            state=previous;observations=[];target=row['state'];reason=None;budget={};read_wait=True
        except FileNotFoundError:
            state=previous;observations=[];target=row['state'];reason='ARCHIVE_REBIND_REQUIRED';budget={}
        except OSError:
            state=previous;observations=[];target=row['state'];reason=None;budget={};read_wait=True
        except (DeliveryHeld,ValueError,TypeError,KeyError,AttributeError) as exc:
            state=previous;observations=[];target=row['state'];reason=str(exc) if isinstance(exc,DeliveryHeld) else 'INVALID_NATIVE_RECORD';budget={}
        body=encoded(state)
        if len(body.encode())>32768:reason='PARSER_STATE_LIMIT';body=row['reader_body'] or 'null';observations=[];target=row['state']
        self.fault('after_read')
        if not reason and not read_wait and state is not None and receipt is None:
            try:verify_page(row,state)
            except (DeliveryHeld,OSError) as exc:
                read_wait=isinstance(exc,OSError) and not isinstance(exc,FileNotFoundError)
                reason=None if read_wait else 'ARCHIVE_REBIND_REQUIRED' if isinstance(exc,FileNotFoundError) else str(exc)
                state=previous;body=row['reader_body'] or 'null';observations=[];target=row['state'];budget={}
        with app.mutex,app.connection() as c,m.bounded(c):
            c.execute('BEGIN IMMEDIATE');m.require('native_reconcile')
            current=c.execute('SELECT binding,envelope,source_offset,state FROM deliveries WHERE message_id=? AND recipient=?',(row['message_id'],row['recipient'])).fetchone()
            if tuple(current or ())!=tuple(row[k] for k in ('binding','envelope','source_offset','state')):raise Held('Delivery changed during native read.')
            old=c.execute('SELECT revision,body,held FROM native_reader WHERE message_id=? AND recipient=?',(row['message_id'],row['recipient'])).fetchone()
            if (old is None)!=(row['reader_revision'] is None) or (old is not None and (old[0]!=row['reader_revision'] or old[1]!=row['reader_body'] or old[2] is not None)):raise Held('Native reader revision changed.')
            for key,value in observations:
                raw=encoded(value);digest=sha(raw.encode())
                prior=c.execute('SELECT source_sha FROM observations WHERE message_id=? AND recipient=? AND source_key=?',(row['message_id'],row['recipient'],key)).fetchone()
                if prior and prior[0]!=digest:
                    reason='OBSERVATION_CONFLICT';body=row['reader_body'] or 'null';observations=[];target='SOURCE_CONFLICT';break
            for key,value in observations:
                raw=encoded(value);digest=sha(raw.encode())
                c.execute('INSERT OR IGNORE INTO observations VALUES(?,?,?,?,?)',(row['message_id'],row['recipient'],key,raw,digest))
            if target!=row['state']:app.transition(c,row['message_id'],row['recipient'],target,receipt[1] if receipt else {'source':'bounded_native_transcript','native_id':json.loads(row['binding']).get('native_id'),'final_visible_reply':target=='REPLIED'})
            c.execute('INSERT INTO native_reader VALUES(?,?,?,?,?) ON CONFLICT(message_id,recipient) DO UPDATE SET revision=excluded.revision,body=excluded.body,held=excluded.held',
                      (row['message_id'],row['recipient'],(row['reader_revision'] or 0)+1,body,reason))
            failures=c.execute('SELECT consecutive FROM native_read_failures WHERE message_id=? AND recipient=?',(row['message_id'],row['recipient'])).fetchone()
            consecutive=(failures[0] if failures else 0)+1 if read_wait else 0
            c.execute('INSERT INTO native_read_failures VALUES(?,?,?) ON CONFLICT(message_id,recipient) DO UPDATE SET consecutive=excluded.consecutive',(row['message_id'],row['recipient'],consecutive))
            c.execute('UPDATE native_schedule SET position=? WHERE id=1',(row['position'],))
            self.fault('before_commit');m.require('native_reconcile')
        return {'state':'HELD' if reason else 'WAIT' if read_wait or state and state.get('audit_wait') else 'PROGRESSED','message_id':row['message_id'],'recipient':row['recipient'],'reason':'SOURCE_UNREADABLE' if read_wait else reason,'consecutive_read_failures':consecutive,'bootstrap_remaining':state.get('bootstrap_remaining',0) if state else 0,**budget}
