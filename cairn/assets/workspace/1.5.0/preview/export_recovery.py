"""Explicit journaled recovery of one already committed transfer's config export.

This never approves a transfer, chooses a seat, dispatches, or reloads runtime
members. A changed config requires a newly admitted runtime. Caller holds the
outbox's exclusive owner lock throughout. Local file bytes are capped at 64KiB.
"""
import hashlib
import os
import re
import stat
from maintenance_runtime import Held
from seat_transfer import _rebaseline_group


def sha(raw):return hashlib.sha256(raw).hexdigest()


def read_small(path):
    info=path.lstat()
    if not stat.S_ISREG(info.st_mode) or getattr(info,'st_file_attributes',0)&0x400:
        raise Held('Configuration recovery requires a regular local file.')
    with path.open('rb') as stream:raw=stream.read(65537)
    if len(raw)>65536:raise Held('Configuration export exceeds 64KiB.')
    return raw


class ExportRecovery:
    def __init__(self, app, *, fault=lambda stage:None):
        self.app,self.fault=app,fault

    def initialize(self):
        m=self.app.maintenance;m.require('maintenance_schema')
        with self.app.connection() as c,m.bounded(c):
            c.execute('BEGIN IMMEDIATE')
            c.execute('CREATE TABLE IF NOT EXISTS maintenance_exports '
                      '(transfer_id TEXT PRIMARY KEY,old_sha TEXT NOT NULL,new_sha TEXT NOT NULL)')
            c.execute('CREATE TABLE IF NOT EXISTS maintenance_export_receipts '
                      '(transfer_id TEXT PRIMARY KEY,new_sha TEXT NOT NULL)')
            for table in ('maintenance_exports','maintenance_export_receipts'):
                for action in ('UPDATE','DELETE'):
                    c.execute(f"CREATE TRIGGER IF NOT EXISTS immutable_{table}_{action} BEFORE {action} ON {table} BEGIN SELECT RAISE(ABORT,'append-only recovery record'); END")
            m.require('maintenance_schema')

    def step(self):
        app=self.app;m=app.maintenance;m.require('config_export_audit')
        if not m.lock.acquire(blocking=False):raise Held('Maintenance is already running.')
        try:return self._step()
        finally:m.lock.release()

    def _step(self):
        app=self.app;m=app.maintenance
        with app.connection() as c,m.bounded(c):
            row=c.execute("SELECT t.id,t.old_sha,t.new_sha,substr(t.new_config,1,65537),length(CAST(t.new_config AS BLOB)),r.transfer_id,e.state "
                          "FROM seat_transfers t JOIN seat_transfer_events e ON e.transfer_id=t.id "
                          "LEFT JOIN seat_transfer_receipts r ON r.transfer_id=t.id "
                          "WHERE e.state IN ('COMMITTED','REBASELINED') ORDER BY e.seq DESC LIMIT 1").fetchone()
            if row is not None and row[6]=='REBASELINED':
                try:_rebaseline_group(c,row[0])
                except (ValueError,TypeError,KeyError) as exc:
                    app.transfer_export_pending=True
                    raise Held('Invalid paired rebaseline group.') from exc
        if row is None:return {'state':'NO_EXPORT','restart_required':False}
        app.transfer_export_pending=True
        tid,old,new,text,n,receipt_id,state=row
        if receipt_id!=tid:raise Held('Committed transfer is missing its durable receipt.')
        if n>65536 or not all(isinstance(v,str) and re.fullmatch('[0-9a-f]{64}',v) for v in (old,new)):
            raise Held('Invalid durable export record.')
        raw=text.encode('utf-8')
        if sha(raw)!=new:raise Held('Durable export bytes do not match their digest.')
        current=sha(read_small(app.config_path))
        if current not in (old,new):raise Held('Configuration differs from both durable revisions.')
        m.require('config_export_intent')
        with app.connection() as c,m.bounded(c):
            c.execute('BEGIN IMMEDIATE')
            prior=c.execute('SELECT old_sha,new_sha FROM maintenance_exports WHERE transfer_id=?',(tid,)).fetchone()
            if prior is not None and tuple(prior)!=(old,new):raise Held('Export intent conflicts with durable transfer.')
            c.execute('INSERT OR IGNORE INTO maintenance_exports VALUES(?,?,?)',(tid,old,new))
            m.require('config_export_intent')
        self.fault('after_intent')
        if current==old and current!=new:
            m.require('config_export')
            # Digest-based temp name contains no caller-supplied path components.
            tmp=app.config_path.with_name(app.config_path.name+'.maintenance-'+new+'.tmp')
            try:
                with tmp.open('xb') as stream:
                    stream.write(raw);stream.flush();os.fsync(stream.fileno())
            except FileExistsError:
                if sha(read_small(tmp))!=new:raise Held('Existing export temporary file conflicts; nothing overwritten.')
            self.fault('after_temp')
            if sha(read_small(app.config_path))!=old:raise Held('Configuration changed before export.')
            m.require('config_export')
            os.replace(tmp,app.config_path)
            self.fault('after_replace')
        if sha(read_small(app.config_path))!=new:raise Held('Export readback failed.')
        m.require('config_export_receipt')
        with app.connection() as c,m.bounded(c):
            c.execute('BEGIN IMMEDIATE')
            prior=c.execute('SELECT new_sha FROM maintenance_export_receipts WHERE transfer_id=?',(tid,)).fetchone()
            if prior is not None and prior[0]!=new:raise Held('Export receipt conflicts.')
            c.execute('INSERT OR IGNORE INTO maintenance_export_receipts VALUES(?,?)',(tid,new))
            m.require('config_export_receipt')
        restart=app.config_revision!=new
        app.transfer_export_pending=restart
        return {'state':'EXPORTED' if current!=new else 'CURRENT','revision':new,'restart_required':restart}
