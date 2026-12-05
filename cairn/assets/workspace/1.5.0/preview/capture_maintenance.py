"""One admitted owner capture per tick; durable intent then external idempotent write.

Receipts follow verified readback, never intent. A crash after the vault effect
reuses ADECapture's deterministic ID; no parallel native reply nodes are minted.
"""
import json
import time
from maintenance_runtime import Held
from native_reconcile import encoded,sha
from ade_capture import capture_identity, capture_source


from owner_capture_source import owner_source


def dispatch_ready(c,mid,collaboration_id,boot):
    """Exact durable owner capture and current audit, before native intent.

    This is local receipt consistency, not a new external vault audit. The
    admitted capture writer alone publishes the current-boot audit status.
    """
    row=c.execute('SELECT rowid AS position,* FROM messages WHERE id=?',(mid,)).fetchone()
    if row is None:return False
    source=owner_source(c, row)
    if source['origin']!='local_same_origin_ade' or source['author']!='Owner':return False
    fingerprint=sha(encoded(source).encode())
    proof=c.execute('SELECT i.source_sha,r.source_sha,r.body,s.boot,s.body '
        'FROM maintenance_capture_intents i JOIN maintenance_capture_receipts r ON r.message_id=i.message_id '
        'JOIN maintenance_capture_status s ON s.message_id=i.message_id WHERE i.message_id=?',(mid,)).fetchone()
    if proof is None or proof[0]!=fingerprint or proof[1]!=fingerprint or proof[3]!=boot:return False
    if len(proof[2].encode())>4096 or proof[2]!=proof[4]:return False
    receipt=json.loads(proof[2]);node,source_sha=capture_identity(source,collaboration_id)
    return (receipt.get('state') in ('CAPTURED','CAPTURED_REDACTED') and receipt.get('node_id')==node
            and receipt.get('session')=='ade-'+collaboration_id and receipt.get('source_sha256')==source_sha)

class CaptureMaintenance:
    def __init__(self,app,writer,*,fault=lambda stage:None):self.app,self.writer,self.fault=app,writer,fault

    def initialize(self):
        m=self.app.maintenance;m.require('maintenance_schema')
        with self.app.connection() as c,m.bounded(c):
            c.execute('BEGIN IMMEDIATE')
            c.execute('CREATE TABLE IF NOT EXISTS maintenance_capture_intents(message_id TEXT PRIMARY KEY,source_sha TEXT NOT NULL)')
            c.execute('CREATE TABLE IF NOT EXISTS maintenance_capture_receipts(message_id TEXT PRIMARY KEY,source_sha TEXT NOT NULL,body TEXT NOT NULL)')
            c.execute('CREATE TABLE IF NOT EXISTS maintenance_capture_status(message_id TEXT PRIMARY KEY,boot TEXT NOT NULL,at REAL NOT NULL,body TEXT NOT NULL)')
            c.execute('CREATE TABLE IF NOT EXISTS maintenance_capture_schedule(id INTEGER PRIMARY KEY CHECK(id=1),position INTEGER NOT NULL)')
            c.execute('INSERT OR IGNORE INTO maintenance_capture_schedule VALUES(1,0)')
            for table in ('maintenance_capture_intents','maintenance_capture_receipts'):
                for action in ('UPDATE','DELETE'):
                    c.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{action} BEFORE {action} ON {table} BEGIN SELECT RAISE(ABORT,'append-only capture receipt'); END")
            m.require('maintenance_schema')

    def step(self):
        app=self.app;m=app.maintenance;m.require('capture')
        with app.connection() as c,m.bounded(c):
            cursor=c.execute('SELECT position FROM maintenance_capture_schedule WHERE id=1').fetchone()[0]
            sql="SELECT rowid AS position,* FROM messages WHERE origin='local_same_origin_ade' AND author='Owner' "
            frontier=getattr(app,'dispatch_after_position',None)
            if frontier is not None:sql+='AND rowid>'+str(int(frontier))+' '
            row=c.execute(sql+'AND rowid>? ORDER BY rowid LIMIT 1',(cursor,)).fetchone()
            if row is None:row=c.execute(sql+'ORDER BY rowid LIMIT 1').fetchone()
            if row is None:return {'state':'IDLE'}
            source=owner_source(c, row)
        if len(source['body'].encode())>24000 or len(source['attachments'])>4:raise Held('Capture source exceeds bound.')
        fingerprint=sha(encoded(source).encode());mid=source['id']
        with app.connection() as c,m.bounded(c):
            c.execute('BEGIN IMMEDIATE');m.require('capture_intent')
            old=c.execute('SELECT source_sha FROM maintenance_capture_intents WHERE message_id=?',(mid,)).fetchone()
            if old and old[0]!=fingerprint:raise Held('Capture source changed after intent.')
            c.execute('INSERT OR IGNORE INTO maintenance_capture_intents VALUES(?,?)',(mid,fingerprint));m.require('capture_intent')
        self.fault('after_intent');m.require('capture_write')
        receipt=self.writer.capture(source)
        self.fault('after_effect');m.require('capture_receipt')
        raw=encoded(receipt)
        if len(raw.encode())>4096:raise Held('Capture receipt exceeds bound.')
        if receipt.get('state') in ('CAPTURED','CAPTURED_REDACTED'):
            expected,source_sha=capture_identity(source,app.collaboration_id)
            if receipt.get('node_id')!=expected or receipt.get('session')!='ade-'+app.collaboration_id or receipt.get('source_sha256')!=source_sha:raise Held('Capture receipt identity mismatch.')
        with app.connection() as c,m.bounded(c):
            c.execute('BEGIN IMMEDIATE');m.require('capture_receipt')
            if receipt.get('state') in ('CAPTURED','CAPTURED_REDACTED'):
                old=c.execute('SELECT source_sha,body FROM maintenance_capture_receipts WHERE message_id=?',(mid,)).fetchone()
                if old and tuple(old)!=(fingerprint,raw):raise Held('Capture receipt conflicts with durable proof.')
                c.execute('INSERT OR IGNORE INTO maintenance_capture_receipts VALUES(?,?,?)',(mid,fingerprint,raw))
            c.execute('INSERT INTO maintenance_capture_status VALUES(?,?,?,?) ON CONFLICT(message_id) DO UPDATE SET boot=excluded.boot,at=excluded.at,body=excluded.body',(mid,m.boot_id,time.time(),raw))
            c.execute('UPDATE maintenance_capture_schedule SET position=? WHERE id=1',(source['position'],))
            self.fault('before_receipt_commit');m.require('capture_receipt')
        return receipt
