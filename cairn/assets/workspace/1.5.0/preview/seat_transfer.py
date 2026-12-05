"""Durable local seat transfers. SQLite is the commit point; JSON is its export.

No background polling, native sends, or implicit approval. Prepared arrivals are
stored without a binding; previously bound deliveries are never rewritten.
"""
import copy
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import uuid
from contextlib import closing
from datetime import datetime, timezone, timedelta

TRANSFER_TERMINAL = ('COMMITTED', 'CANCELLED', 'REBASELINED')
TRANSFER_TERMINAL_SQL = '(' + ','.join(repr(s) for s in TRANSFER_TERMINAL) + ')'

TERMINAL = ('REPLIED', 'NOT_SENT', 'UNAVAILABLE', 'INTERRUPTED')
SCHEMA = '''
CREATE TABLE IF NOT EXISTS seat_transfers(
 id TEXT PRIMARY KEY,seat TEXT NOT NULL,created TEXT NOT NULL,
 old_sha TEXT NOT NULL,new_sha TEXT NOT NULL,old_config TEXT NOT NULL,
 new_config TEXT NOT NULL,identity TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS seat_transfer_events(
 seq INTEGER PRIMARY KEY,transfer_id TEXT NOT NULL,state TEXT NOT NULL,
 at TEXT NOT NULL,evidence TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS seat_transfer_receipts(
 transfer_id TEXT PRIMARY KEY,body TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS deferred_arrivals(
 message_id TEXT NOT NULL,recipient TEXT NOT NULL,transfer_id TEXT NOT NULL,
 envelope TEXT NOT NULL,PRIMARY KEY(message_id,recipient));
'''

def encoded(value): return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
def sha(raw): return hashlib.sha256(raw).hexdigest()
def now(): return datetime.now(timezone.utc).isoformat()
def config_bytes(config): return (json.dumps(config, ensure_ascii=False, indent=2)+'\n').encode()

def export(path, raw, expected_sha=None):
    tmp=path.with_name(path.name+'.transfer-'+str(uuid.uuid4())+'.tmp')
    try:
        with tmp.open('xb') as f: f.write(raw);f.flush();os.fsync(f.fileno())
        if expected_sha is not None and sha(path.read_bytes()) != expected_sha:
            raise ValueError('Configuration changed before atomic export; dispatch is held.')
        os.replace(tmp,path)
        if path.read_bytes() != raw:raise ValueError('Configuration changed after atomic export; dispatch is held.')
    finally:
        tmp.unlink(missing_ok=True)

def _rebaseline_group(c, transfer_id):
    """Reject incomplete/inconsistent groups even when JSON already looks current."""
    row=c.execute('SELECT body FROM seat_transfer_receipts WHERE transfer_id=?',(transfer_id,)).fetchone()
    if row is None:raise ValueError('Rebaseline receipt missing; dispatch is held.')
    first=json.loads(row[0]);group=first.get('group_id')
    try:namespace=uuid.UUID(group)
    except (TypeError,ValueError,AttributeError):raise ValueError('Invalid rebaseline group.') from None
    if c.execute("SELECT COUNT(*) FROM seat_transfer_receipts WHERE json_extract(body,'$.group_id')=?",(group,)).fetchone()[0]!=2:
        raise ValueError('Incomplete or ambiguous rebaseline group; dispatch is held.')
    signatures=[]
    for seat in ('codex','claude'):
        tid=str(uuid.uuid5(namespace,'rebaseline:'+seat))
        row=c.execute('SELECT t.seat,t.old_sha,t.new_sha,t.old_config,t.new_config,r.body FROM seat_transfers t JOIN seat_transfer_receipts r ON r.transfer_id=t.id WHERE t.id=?',(tid,)).fetchone()
        if row is None:raise ValueError('Incomplete rebaseline group; dispatch is held.')
        receipt=json.loads(row[5])
        events=c.execute('SELECT state,evidence FROM seat_transfer_events WHERE transfer_id=? ORDER BY seq',(tid,)).fetchall()
        if len(events)!=1 or events[0][0]!='REBASELINED':raise ValueError('Rebaseline event group mismatch.')
        event=json.loads(events[0][1])
        if (row[0]!=seat or receipt.get('seat')!=seat or receipt.get('transfer_id')!=tid
                or receipt.get('state')!='REBASELINED' or receipt.get('mode')!='rebaseline'
                or receipt.get('group_id')!=group or event.get('group_id')!=group
                or receipt.get('old_revision')!=row[1] or receipt.get('revision')!=row[2]
                or event.get('revision')!=row[2]
                or event.get('intent_sha256')!=receipt.get('intent_sha256')
                or sha(row[3].encode())!=row[1] or sha(row[4].encode())!=row[2]):
            raise ValueError('Rebaseline group identity or byte hash mismatch.')
        signatures.append((row[1],row[2],row[3],row[4],receipt.get('intent_sha256')))
    if signatures[0]!=signatures[1]:raise ValueError('Rebaseline group configurations disagree.')


def recover(config_path):
    """Called under the outbox owner lock, before any route is initialized."""
    config_path=Path(config_path)
    path=config_path.parent/'messaging-state/messages.sqlite3'
    if not path.exists():return
    with closing(sqlite3.connect(path)) as c:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='seat_transfer_receipts'").fetchone():return
        row=c.execute('SELECT t.old_sha,t.new_sha,t.new_config,t.id,e.state FROM seat_transfers t JOIN seat_transfer_events e ON e.transfer_id=t.id WHERE e.state IN (\'COMMITTED\',\'REBASELINED\') ORDER BY e.seq DESC LIMIT 1').fetchone()
        if row is not None and row[4]=='REBASELINED':_rebaseline_group(c,row[3])
    if row is None:return
    current=sha(config_path.read_bytes())
    if current==row[1]:return
    if current!=row[0]:raise ValueError('Configuration differs from the durable transfer; dispatch is held.')
    raw=row[2].encode()
    if sha(raw)!=row[1]:raise ValueError('Transfer export hash mismatch.')
    export(config_path,raw,expected_sha=row[0])

class Transfers:
    def __init__(self, app, identity=None, drain=None, fault=None):
        self.app=app
        from seat_transfer_proof import identity as native_identity, drain as native_drain
        self.identity=identity or native_identity
        self.drain=drain or native_drain
        self.fault=fault or (lambda point:None)
        with app.connection() as c:
            c.executescript(SCHEMA)
            for table in ('seat_transfers','seat_transfer_events','seat_transfer_receipts','deferred_arrivals'):
                for action in ('UPDATE','DELETE'):
                    c.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{action} BEFORE {action} ON {table} BEGIN SELECT RAISE(ABORT,'append-only transfer record'); END")

    def event(self,c,tid,state,evidence):
        c.execute('INSERT INTO seat_transfer_events(transfer_id,state,at,evidence) VALUES(?,?,?,?)',(tid,state,now(),encoded(evidence)))

    def active(self,c,seat):
        return c.execute(f"SELECT t.* FROM seat_transfers t WHERE seat=? AND NOT EXISTS(SELECT 1 FROM seat_transfer_events e WHERE e.transfer_id=t.id AND e.state IN {TRANSFER_TERMINAL_SQL}) ORDER BY t.rowid DESC LIMIT 1",(seat,)).fetchone()

    def prepare(self,payload,boundary_check=None,account_transition=None):
        # mode 'live' (default): predecessor drains and its finals are captured.
        # mode 'retired' (Codex): predecessor chat is gone/archived; succession is
        # proven from each predecessor's own native create_thread record plus
        # hash-pinned evidence files. Its unfinished deliveries keep their exact
        # recorded state and binding (never rewritten, never resent).
        required={'seat','expected_revision','successor'};optional={'mode','skipped','evidence_files'}
        if not isinstance(payload,dict) or not required<=set(payload)<=required|optional:raise ValueError('Expected a seat, revision and exact successor binding.')
        mode=payload.get('mode','live');skipped=payload.get('skipped',[]);evidence_files=payload.get('evidence_files',{})
        if mode not in ('live','retired'):raise ValueError('Unknown transfer mode.')
        if not isinstance(skipped,list) or any(not isinstance(b,dict) for b in skipped):raise ValueError('Invalid skipped seats.')
        if mode=='live' and (skipped or evidence_files):raise ValueError('Skipped seats and lineage evidence need retired mode.')
        app=self.app;seat=payload['seat']
        if seat not in ('codex','claude'):raise ValueError('Unknown seat.')
        with app.mutex,app.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            old_raw=app.config_path.read_bytes()
            if sha(old_raw)!=payload['expected_revision'] or json.loads(old_raw)!=app.config:raise ValueError('Configuration revision changed; prepare again.')
            if c.execute(f"SELECT 1 FROM seat_transfers t WHERE NOT EXISTS(SELECT 1 FROM seat_transfer_events e WHERE e.transfer_id=t.id AND e.state IN {TRANSFER_TERMINAL_SQL})").fetchone():raise ValueError('Finish the existing transfer first.')
            old=app.members[seat];new=payload['successor']
            if not isinstance(new,dict):raise ValueError('Invalid successor.')
            mutable={'native_id','label','transcript'} | ({'transcript_session','app_profile','reason'} if seat=='claude' else set())
            addable={'app_profile'} if seat=='claude' else set()
            if not set(old)<=set(new)<=set(old)|addable or any(new[k]!=old[k] for k in old if k not in mutable):raise ValueError('Only native identity fields may change.')
            if seat=='claude' and 'app_profile' not in new:raise ValueError('Claude successor needs its exact app profile.')
            if new['native_id']==old['native_id']:raise ValueError('Successor is already routed.')
            transition=account_transition
            if transition is not None and (seat!='claude' or mode!='live'):
                raise ValueError('Explicit account transitions currently support only live Claude transfers.')
            proof=self.identity(app,seat,old,new,skipped,account_transition=transition) if transition is not None else self.identity(app,seat,old,new,skipped) if skipped else self.identity(app,seat,old,new)
            proof={**proof,'mode':mode}
            if mode=='retired':
                from seat_transfer_proof import lineage
                proof['lineage']=lineage(app,seat,[old,*skipped,new],evidence_files)
                proof['skipped']=[b['native_id'] for b in skipped];proof['skipped_bindings']=skipped
            if boundary_check is not None:boundary_check()
            candidate=copy.deepcopy(app.config);candidate['members'][seat]=new
            raw=config_bytes(candidate);tid=str(uuid.uuid4())
            c.execute('INSERT INTO seat_transfers VALUES(?,?,?,?,?,?,?,?)',(tid,seat,now(),sha(old_raw),sha(raw),old_raw.decode('utf-8-sig'),raw.decode(),encoded(proof)))
            boundary=c.execute('SELECT COALESCE(MAX(rowid),0) FROM messages').fetchone()[0]
            self.event(c,tid,'PREPARED',{'old_native_id':old['native_id'],'new_native_id':new['native_id'],'after_position':boundary})
        return {'id':tid,'state':'PREPARED','old':old['label'],'new':new['label'],'revision':sha(raw)}

    def defer(self,c,mid,seat,envelope):
        row=self.active(c,seat)
        if row is None:return False
        c.execute('INSERT INTO deferred_arrivals VALUES(?,?,?,?)',(mid,seat,row['id'],envelope))
        return True

    def bind_deferred(self,c,row,binding):
        import messaging
        arrivals=c.execute('SELECT * FROM deferred_arrivals WHERE transfer_id=?',(row['id'],)).fetchall()
        old=json.loads(row['old_config'])['members'][row['seat']]
        for arrival in arrivals:
            # Replace only the exact envelope Recipients header, never owner text.
            head,sep,body=arrival['envelope'].partition('\n--- BEGIN USER MESSAGE ---\n')
            lines=head.splitlines()
            for index,line in enumerate(lines):
                if line.startswith('Recipients: '):
                    labels=line[len('Recipients: '):].split(', ')
                    lines[index]='Recipients: '+', '.join(binding['label'] if x==old['label'] else x for x in labels)
            envelope='\n'.join(lines)+sep+body
            offset=messaging.source_frontier(binding['transcript'])
            c.execute('INSERT INTO deliveries VALUES(?,?,?,?,?,?,?)',(arrival['message_id'],row['seat'],encoded(binding),envelope,offset,'SAVED','{}'))
            self.app.transition(c,arrival['message_id'],row['seat'],'SAVED',{'transfer_id':row['id'],'deferred_arrival':True})

    def commit(self,tid,approval,boundary_check=None):
        app=self.app
        if not isinstance(tid,str) or not isinstance(approval,str) or not approval.strip():raise ValueError('An exact owner approval reference is required.')
        # The same mutex covers intent selection in dispatch. Native effects run
        # outside it; their committed intent blocks a seat transfer until drained.
        with app.mutex:
            app.reconcile()
            with app.connection() as c:
                row=c.execute('SELECT * FROM seat_transfers WHERE id=?',(tid,)).fetchone()
                if row is None:raise ValueError('Unknown transfer.')
                committed=c.execute('SELECT body FROM seat_transfer_receipts WHERE transfer_id=?',(tid,)).fetchone()
                if committed:
                    recover(app.config_path)
                    app.config=json.loads(app.config_path.read_bytes());app.members=app.config['members']
                    app.transfer_export_pending=False
                    return json.loads(committed[0])
                active=self.active(c,row['seat'])
                if active is None or active['id']!=tid:raise ValueError('Transfer is no longer prepared.')
                if datetime.now(timezone.utc)>=datetime.fromisoformat(row['created'])+timedelta(minutes=30):raise ValueError('Transfer approval expired; cancel or refresh the prepared transfer.')
                if sha(app.config_path.read_bytes())!=row['old_sha']:raise ValueError('Configuration revision changed.')
                old=json.loads(row['old_config'])['members'][row['seat']]
                new=json.loads(row['new_config'])['members'][row['seat']]
                if app.members[row['seat']]!=old:raise ValueError('Live binding changed.')
                prepared=json.loads(row['identity']);mode=prepared.get('mode','live')
                unresolved=[]
                if mode=='retired':
                    # No drain of a gone chat. Re-prove identity and every hop now;
                    # list (never rewrite) the predecessor's unfinished deliveries.
                    from seat_transfer_proof import lineage
                    skipped=prepared.get('skipped_bindings',[])
                    self.identity(app,row['seat'],old,new,skipped) if skipped else self.identity(app,row['seat'],old,new)
                    hops=lineage(app,row['seat'],[old,*skipped,new],prepared['lineage']['evidence'])
                    if hops!=prepared['lineage']:raise ValueError('Lineage evidence changed since prepare.')
                    unresolved=[{'message_id':m,'state':s} for m,s in c.execute('SELECT message_id,state FROM deliveries WHERE recipient=? AND state NOT IN (?,?,?,?) ORDER BY rowid',(row['seat'],*TERMINAL)).fetchall()]
                    evidence={'final_receipts':[],'lineage':hops};path=None;source_hash=None
                else:
                    pending=c.execute('SELECT message_id,state FROM deliveries WHERE recipient=? AND state NOT IN (?,?,?,?)',(row['seat'],*TERMINAL)).fetchall()
                    if pending:raise ValueError('Predecessor deliveries are still draining; the other seat remains available.')
                    transition=prepared.get('account_transition')
                    if transition is not None:self.identity(app,row['seat'],old,new,account_transition=transition)
                    else:self.identity(app,row['seat'],old,new)
                    evidence=self.drain(app,row['seat'],old)
                    if not evidence.get('ready'):raise ValueError('Predecessor final capture is pending: '+encoded(evidence.get('missing',[])))
                    # Audit and native source are checked again at the commit boundary.
                    path=Path(evidence['source']);source_hash=sha(path.read_bytes())
                    if source_hash!=evidence['source_sha256']:raise ValueError('Predecessor changed during capture audit.')
                self.fault('before_commit')
                if boundary_check is not None:boundary_check()
                c.execute('BEGIN IMMEDIATE')
                if mode=='live' and c.execute('SELECT 1 FROM deliveries WHERE recipient=? AND state NOT IN (?,?,?,?)',(row['seat'],*TERMINAL)).fetchone():raise ValueError('Predecessor deliveries changed during the final check.')
                if sha(app.config_path.read_bytes())!=row['old_sha'] or (path is not None and sha(path.read_bytes())!=source_hash):raise ValueError('Source or configuration changed at commit.')
                position=json.loads(c.execute("SELECT evidence FROM seat_transfer_events WHERE transfer_id=? AND state='PREPARED'",(tid,)).fetchone()[0])['after_position']
                receipt={'transfer_id':tid,'seat':row['seat'],'state':'ROUTE_READY','at':now(),'collaboration_id':app.collaboration_id,'old_native_id':old['native_id'],'new_native_id':new['native_id'],'old_label':old['label'],'new_label':new['label'],'after_position':position,'old_revision':row['old_sha'],'revision':row['new_sha'],'approval':approval,'final_receipts':evidence.get('final_receipts',[]),'predecessor_source':str(path) if path else None,'predecessor_source_sha256':source_hash,'mode':mode}
                if prepared.get('account_transition') is not None:receipt['account_transition']=prepared['account_transition']
                if mode=='retired':receipt.update(lineage=evidence['lineage'],skipped=prepared.get('skipped',[]),unresolved_predecessor_deliveries=unresolved)
                c.execute('INSERT INTO seat_history(seat,native_id,binding,first_seen,source) VALUES(?,?,?,?,?)',(row['seat'],new['native_id'],encoded(new),receipt['at'],'reviewed in-process transfer'))
                self.bind_deferred(c,row,new)
                c.execute('INSERT INTO seat_transfer_receipts VALUES(?,?)',(tid,encoded(receipt)))
                self.event(c,tid,'COMMITTED',{'approval':approval,'revision':row['new_sha']})
            # DB commit is durable before the compatibility JSON is exported.
            # On failure, hold dispatch in this process until export recovery.
            app.transfer_export_pending=True
            self.fault('after_commit')
            export(app.config_path,row['new_config'].encode())
            self.fault('after_export')
            app.config=json.loads(row['new_config']);app.members=app.config['members']
            app.transfer_export_pending=False
            return receipt

    def cancel(self,tid,reason='owner cancelled'):
        with self.app.mutex,self.app.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            row=c.execute('SELECT * FROM seat_transfers WHERE id=?',(tid,)).fetchone()
            active=self.active(c,row['seat']) if row else None
            if active is None or active['id']!=tid:raise ValueError('No prepared transfer to cancel.')
            if sha(self.app.config_path.read_bytes())!=row['old_sha']:raise ValueError('Configuration revision changed.')
            self.bind_deferred(c,row,json.loads(row['old_config'])['members'][row['seat']])
            self.event(c,tid,'CANCELLED',{'reason':reason})

    def expire(self,at=None):
        at=at or datetime.now(timezone.utc)
        with self.app.mutex:
            with self.app.connection() as c:
                rows=[self.active(c,seat) for seat in ('codex','claude')]
            for row in rows:
                if row and at>=datetime.fromisoformat(row['created'])+timedelta(minutes=30):self.cancel(row['id'],'expired after 30 minutes; deferred arrivals returned to original binding')

    def snapshot(self):
        with self.app.connection() as c:
            rows=c.execute('SELECT * FROM seat_transfers ORDER BY rowid').fetchall()
            result=[]
            for row in rows:
                event=c.execute('SELECT state FROM seat_transfer_events WHERE transfer_id=? ORDER BY seq DESC LIMIT 1',(row['id'],)).fetchone()
                old=json.loads(row['old_config'])['members'][row['seat']];new=json.loads(row['new_config'])['members'][row['seat']]
                result.append({'id':row['id'],'seat':row['seat'],'state':'ROUTE_READY' if event[0]=='COMMITTED' else event[0],'old':old['label'],'new':new['label'],'revision':row['new_sha']})
            return result

def edges(app):
    with app.connection() as c:
        if not c.execute("SELECT 1 FROM sqlite_master WHERE name='seat_transfer_receipts'").fetchone():return []
        return [{**json.loads(r[0]),'receipt':'ADE store: '+json.loads(r[0])['transfer_id']} for r in c.execute('SELECT body FROM seat_transfer_receipts') if json.loads(r[0]).get('mode') != 'rebaseline']
