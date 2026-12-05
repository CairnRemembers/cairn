"""Bounded, display-only native reply receipts. Never write the Cairn vault.

Fair bounded current, historical and retry lanes; unavailable sources
remain NOT_VERIFIED. A text match alone is not native identity proof.
"""
import json
from pathlib import Path
import sqlite3
import time
from canonical_text import body_sql
from native_reconcile import encoded,sha
from claude_capture_receipt import native_source, Reader as ClaudeReader

class ReplyCapture:
    def __init__(self,app,vault,*,redacted_reader=False,claude_reader=None):
        if type(redacted_reader) is not bool:raise ValueError('Explicit reader mode required.')
        if claude_reader is not None and type(claude_reader) is not ClaudeReader:
            raise ValueError('Trusted Claude capture reader required.')
        self.claude_reader=claude_reader
        self.redacted_reader=redacted_reader
        self.app,self.vault=app,Path(vault)
        self.next_lane=0
    def initialize(self):
        m=self.app.maintenance;m.require('maintenance_schema')
        with self.app.connection() as c,m.bounded(c):
            c.execute('CREATE TABLE IF NOT EXISTS maintenance_reply_capture(message_id TEXT,recipient TEXT,source_key TEXT,source_sha TEXT,boot TEXT,at REAL,body TEXT,PRIMARY KEY(message_id,recipient,source_key))')
            c.execute('CREATE TABLE IF NOT EXISTS maintenance_reply_schedule(id INTEGER PRIMARY KEY CHECK(id=1),position INTEGER NOT NULL)')
            c.execute('INSERT OR IGNORE INTO maintenance_reply_schedule VALUES(1,0)');m.require('maintenance_schema')
            c.execute('CREATE TABLE IF NOT EXISTS maintenance_reply_priority(boot TEXT PRIMARY KEY,position INTEGER NOT NULL)')
            c.execute('INSERT OR IGNORE INTO maintenance_reply_priority VALUES(?,0)',(m.boot_id,))
            c.execute('CREATE TABLE IF NOT EXISTS maintenance_reply_retry(observation_id INTEGER PRIMARY KEY,source_sha TEXT NOT NULL,attempts INTEGER NOT NULL,first_at REAL NOT NULL,next_at REAL NOT NULL)')
            c.execute('CREATE INDEX IF NOT EXISTS maintenance_reply_retry_due ON maintenance_reply_retry(next_at,observation_id)')
    def verify(self,binding,value,*,key=None,reader=None):
        result={'state':'NOT_VERIFIED','detail':'Native reply is visible; exact Cairn receipt is not verified.'}
        if binding.get('kind')=='claude_file_inbox':
            return self.verify_claude(binding,value,key,reader)
        if binding.get('kind')!='codex_queue':return result
        p=value.get('payload',{})
        if value.get('type')!='response_item' or p.get('type')!='message' or p.get('role')!='assistant':return result
        mid=p.get('id');phase=p.get('phase')
        if not isinstance(mid,str) or not mid or phase not in ('commentary','final','final_answer'):return result
        text='\n'.join(x.get('text','') for x in p.get('content',[]) if x.get('type')=='output_text')
        if not text or len(text.encode())>32768:return result
        if self.redacted_reader or getattr(self.app,'trial_control',None) is not None:
            # The fixed test already admits this exact R3/E2 read-only reader.
            # Use its redacted-representation proof for the UI as well as timer.
            # Everyday selects this explicitly, independently of trial_control.
            # Missing/failed pinned readers must never fall through to raw SQL
            # equality or imply authenticated provenance.
            try:
                receipt=self.app.capture.reply_receipt(binding,mid,text)
                if not isinstance(receipt,dict):raise ValueError('Invalid reader receipt.')
            except Exception:
                receipt={'state':'NOT_VERIFIED','detail':'The pinned redacted reply reader is unavailable.'}
            receipt={**receipt,'raw_source_equality':False,'provenance_authenticated':False}
            if receipt.get('state')=='CAPTURED':
                return {**receipt,'state':'VERIFIED','raw_source_equality':False,'provenance_authenticated':False}
            return {**receipt,'state':'NOT_VERIFIED'}
        session='codex-'+binding['native_id'];m=self.app.maintenance
        m.require('native_capture_audit')
        c=sqlite3.connect(self.vault.resolve().as_uri()+'?mode=ro',uri=True,timeout=.05)
        try:
            with m.bounded(c):
                c.execute('PRAGMA query_only=ON');c.execute('BEGIN')
                full=body_sql(c)
                rows=c.execute("SELECT n.id,b.text_repr_sha256,b.source_phase,b.source_speaker,"+full+" FROM turn_bindings b JOIN nodes n ON n.id=b.node_id WHERE b.session=? AND b.id_namespace='codex_item' AND b.msg_id=? AND n.session=b.session AND n.kind='conversation_turn' AND n.speaker='agent' AND n.status='active' LIMIT 2",(session,mid)).fetchall()
                if len(rows)!=1:return result
                nid,digest,got_phase,speaker,body=rows[0]
                if c.execute("SELECT 1 FROM sqlite_master WHERE name='archived'").fetchone() and c.execute('SELECT 1 FROM archived WHERE node_id=?',(nid,)).fetchone():return result
                if body!=text or digest!=sha(text.encode()) or got_phase!=phase or speaker!='agent':return result
                m.require('native_capture_audit')
                return {'state':'VERIFIED','node_id':nid,'detail':'Exact native item and full reply verified in Cairn.'}
        finally:c.close()
    def verify_claude(self,binding,value,key,reader):
        result={'state':'NOT_VERIFIED','detail':'Claude final reply awaits a pinned Cairn representation receipt.',
                'raw_source_equality':False,'provenance_authenticated':False}
        if value.get('type')!='reply':return result
        if value.get('end_turn') is not True:
            return {**result,'state':'NOT_AUDITED',
                    'detail':'ADE audits final replies only; this intermediate reply has not been checked.'}
        if self.claude_reader is None:
            return {**result,'reason':'CAPTURE_READER_NOT_ADMITTED'}
        try:
            with native_source(binding,value,key,reader) as source:
                receipt=self.claude_reader.verify(self.vault,binding,source,self.app.maintenance)
            detail=('Claude reply saved in Cairn; its redacted fields match the pinned capture contract.'
                    if receipt['state']=='VERIFIED' else result['detail'])
            return {**result,**receipt,'detail':detail}
        except Exception:
            return {**result,'reason':'NATIVE_SOURCE_UNPROVED'}
    def step(self):
        # Current replies cannot wait behind history. History always gets four
        # positions and its cursor never wraps. Retry state survives restarts.
        results=[];started=time.monotonic()
        lanes=('current','history','retry_current','retry','current','history','current','history','current','history')
        # Remember the next lane across ticks, including when one slow audit
        # exhausts the cooperative budget. No lane is always last.
        for _ in lanes:
            if time.monotonic()-started>=.20:break
            lane=lanes[self.next_lane];self.next_lane=(self.next_lane+1)%len(lanes)
            result=self._one(lane)
            if result is not None:results.append(result)
        return {'state':'PROGRESSED' if results else 'IDLE','rows':len(results),'elapsed_seconds':time.monotonic()-started}

    def _one(self,lane):
        app=self.app;m=app.maintenance;m.require('native_capture_audit')
        with app.connection() as c,m.bounded(c):
            cursor=c.execute('SELECT position FROM maintenance_reply_schedule WHERE id=1').fetchone()[0]
            sql='SELECT o.rowid,o.message_id,o.recipient,o.source_key,o.source_sha,substr(o.body,1,32769),length(CAST(o.body AS BLOB)),substr(d.binding,1,8193),length(CAST(d.binding AS BLOB)) FROM observations o JOIN deliveries d ON d.message_id=o.message_id AND d.recipient=o.recipient '
            if lane=='current':
                frontier=getattr(app,'dispatch_after_position',None)
                if frontier is None:return None
                pos=c.execute('SELECT position FROM maintenance_reply_priority WHERE boot=?',(m.boot_id,)).fetchone()[0]
                row=c.execute(sql+'JOIN messages msg ON msg.id=o.message_id JOIN maintenance_trial_dispatch t ON t.message_id=o.message_id AND t.recipient=o.recipient WHERE t.boot=? AND msg.rowid>? AND o.rowid>? ORDER BY o.rowid LIMIT 1',(m.boot_id,frontier,pos)).fetchone()
            elif lane=='retry_current':
                frontier=getattr(app,'dispatch_after_position',None)
                if frontier is None:return None
                row=c.execute(sql+'JOIN maintenance_reply_retry r ON r.observation_id=o.rowid JOIN messages msg ON msg.id=o.message_id JOIN maintenance_trial_dispatch t ON t.message_id=o.message_id AND t.recipient=o.recipient WHERE t.boot=? AND msg.rowid>? AND r.next_at<=? ORDER BY r.next_at,o.rowid LIMIT 1',(m.boot_id,frontier,time.time())).fetchone()
            elif lane=='retry':
                frontier=getattr(app,'dispatch_after_position',None)
                exclude=' AND NOT EXISTS (SELECT 1 FROM messages msg JOIN maintenance_trial_dispatch t ON t.message_id=msg.id WHERE msg.id=o.message_id AND msg.rowid>? AND t.boot=? AND t.recipient=o.recipient)' if frontier is not None else ''
                params=(time.time(),frontier,m.boot_id) if frontier is not None else (time.time(),)
                row=c.execute(sql+'JOIN maintenance_reply_retry r ON r.observation_id=o.rowid WHERE r.next_at<=?'+exclude+' ORDER BY r.next_at,o.rowid LIMIT 1',params).fetchone()
            else:row=c.execute(sql+'WHERE o.rowid>? ORDER BY o.rowid LIMIT 1',(cursor,)).fetchone()
            if row is None:return None
            reader=c.execute('SELECT body FROM native_reader WHERE message_id=? AND recipient=?',(row[1],row[2])).fetchone()
            retry=c.execute('SELECT source_sha,attempts,first_at,next_at FROM maintenance_reply_retry WHERE observation_id=?',(row[0],)).fetchone()
            saved=c.execute('SELECT source_sha,boot,at,body FROM maintenance_reply_capture WHERE message_id=? AND recipient=? AND source_key=?',(row[1],row[2],row[3])).fetchone()
            frontier=getattr(app,'dispatch_after_position',None)
            current=frontier is not None and c.execute('SELECT 1 FROM messages msg JOIN maintenance_trial_dispatch t ON t.message_id=msg.id WHERE msg.id=? AND msg.rowid>? AND t.boot=? AND t.recipient=?',(row[1],frontier,m.boot_id,row[2])).fetchone() is not None
        position,mid,recipient,key,fingerprint,raw,n,binding,nb=row
        now=time.time();first=retry[2] if retry and retry[0]==fingerprint else now
        attempts=retry[1] if retry and retry[0]==fingerprint else 0
        if saved and json.loads(saved[3]).get('state')=='VERIFIED':attempts=0;first=now
        skip=not lane.startswith('retry') and saved and saved[0]==fingerprint and saved[1]==m.boot_id
        result={'state':'NOT_VERIFIED','reason':'INVALID_EVIDENCE','detail':'Native evidence is malformed or exceeds the audit limit.'}
        if n<=32768 and nb<=8192:
            try:
                if sha(raw.encode())==fingerprint:
                    value=json.loads(raw);payload=value.get('payload',{})
                    is_reply=value.get('type')=='reply' or (value.get('type')=='response_item' and payload.get('type')=='message' and payload.get('role')=='assistant')
                    if not is_reply:result={'state':'NOT_A_REPLY','detail':'This observation is not a reply.'}
                    elif not skip:result=self.verify(json.loads(binding),value,key=key,reader=reader[0] if reader else None)
            except (OSError,sqlite3.Error):result={'state':'NOT_VERIFIED','reason':'SOURCE_UNAVAILABLE','detail':'The native source or Cairn could not be read.'}
            except (ValueError,KeyError,TypeError,AttributeError):pass
        attempts+=1
        state=result['state'];next_at=1e30
        if state=='NOT_VERIFIED':
            result.setdefault('reason','NO_EXACT_MATCH')
            result.setdefault('detail','An exact saved copy has not been verified.')
            if attempts<6:
                result['state']='PENDING';next_at=now+min(120,15*2**(attempts-1))
            else:next_at=now+3600
        elif state=='VERIFIED' and current:next_at=now+45
        result.update(attempts=attempts,first_checked_at=first,last_checked_at=now,next_check_at=None if next_at==1e30 else next_at)
        if state not in ('VERIFIED','NOT_A_REPLY','NOT_AUDITED'):
            result['detail']+=' Checked '+str(attempts)+' time(s); last check '+time.strftime('%H:%M:%S',time.localtime(now))+'.'
        with app.connection() as c,m.bounded(c):
            c.execute('BEGIN IMMEDIATE');m.require('native_capture_audit')
            if not skip:
                c.execute('INSERT INTO maintenance_reply_capture VALUES(?,?,?,?,?,?,?) ON CONFLICT(message_id,recipient,source_key) DO UPDATE SET source_sha=excluded.source_sha,boot=excluded.boot,at=excluded.at,body=excluded.body',(mid,recipient,key,fingerprint,m.boot_id,now,encoded(result)))
                c.execute('INSERT INTO maintenance_reply_retry VALUES(?,?,?,?,?) ON CONFLICT(observation_id) DO UPDATE SET source_sha=excluded.source_sha,attempts=excluded.attempts,first_at=excluded.first_at,next_at=excluded.next_at',(position,fingerprint,attempts,first,next_at))
            if lane=='history':c.execute('UPDATE maintenance_reply_schedule SET position=? WHERE id=1',(position,))
            elif lane=='current':c.execute('UPDATE maintenance_reply_priority SET position=? WHERE boot=?',(position,m.boot_id))
            m.require('native_capture_audit')
        return result
