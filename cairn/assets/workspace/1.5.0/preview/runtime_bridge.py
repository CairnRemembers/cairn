"""Trusted rebaseline-to-runtime bridge. No CLI or network approval endpoint.

Call only after an exact v5 native question/Yes and Codex-side operational owner
authorization. Native Claude provenance is authority; Codex rollout text isn't.
The launcher must pin this module and all adapter/assembly files in the scope.
Stat/read checks cannot atomically exclude a concurrent hop before an effect.
"""
from contextlib import closing,nullcontext
from functools import partial
import hashlib,json,os
from pathlib import Path
import sqlite3,time
import approval_match
import claude_target62
import codex_target
import joint_boundary
import native_snapshot
import rebaseline_plan as proposal
import rebaseline_store as store
from owner_admission import Scope,reserve,require

LARGE_FILE_BYTES=8<<20

def signature(info):return (info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns)

class Boundary:
    def __init__(self,plan,old,new,config,gate,claude_paths,codex_paths,question_id,answer_id,footer,*,clock=time.time):
        proposal.validate(old,new,plan)
        require(plan['schema']=='ade-rebaseline-proposal/5','Runtime requires a v5 proposal.')
        self.plan=json.loads(proposal.encoded(plan));self.old,self.new,self.config=old,new,Path(config)
        r=plan['runtime'];self.scope=Scope(**{**r,'package':tuple(tuple(p) for p in r['package']),'seats':tuple(tuple(p) for p in r['seats']),'effects':tuple(r['effects']),'launch':tuple(tuple(p) for p in r.get('launch',()))})
        self.gate=gate;self.claude_paths=claude_paths;self.codex_paths=codex_paths
        self.question_id,self.answer_id,self.footer=question_id,answer_id,footer;self.clock=clock
        launch=dict(self.scope.launch)
        require(set(launch)=={'config','manifest','port','stop_file'} and Path(launch['config']).resolve()==self.config.resolve() and Path(launch['manifest']).is_absolute() and type(launch['port']) is int and 1024<=launch['port']<=65535,'Exact local launch binding required.')
        require(Path(launch['stop_file']).is_absolute() and not Path(launch['stop_file']).exists(),'Stop control must be an absent absolute local file.')
        pinned=dict(self.scope.package)
        require(str(Path(launch['manifest'])) in pinned,'Assembly manifest must be in the approved package.')
        required={'assembly.py','serve.py','messaging.py','owner_admission.py','runtime_bridge.py','runtime_launch.py','runtime_entry.py','approval_match.py','rebaseline_plan.py','rebaseline_store.py','joint_boundary.py','native_snapshot.py','claude_target62.py','codex_target.py'}
        require(required<={Path(p).name for p in pinned},'Runtime adapter closure is incomplete.')
        self.applied=False;self.evidence=None;self.offset=0;self.native_identity=None;self.package_verified={}
        b=plan['seats']['claude']['new']
        self.claude_record=claude_target62.one_record(b['native_id'],claude_target62.all_records(claude_paths['roots']))[0]
    def _package(self):
        for filename,pin in self.scope.package:
            path=Path(filename);h=hashlib.sha256();total=0
            info=path.stat()
            if self.applied and info.st_size>LARGE_FILE_BYTES and self.package_verified.get(filename)==signature(info):
                continue # Already hashed before reservation/apply; native Codex send hashes again.
            with path.open('rb') as f:
                opened=os.fstat(f.fileno())
                while chunk:=f.read(1048576):
                    total+=len(chunk);require(total<=512<<20,'Package file exceeds bound.');h.update(chunk)
                after=os.fstat(f.fileno())
            require(signature(opened)==signature(after)==signature(path.stat()),'Package changed during read.')
            require(h.hexdigest()==pin,'Pinned runtime package changed.')
            self.package_verified[filename]=signature(after)
    def _codex_current(self):
        b=self.plan['seats']['codex']['new'];profile=self.codex_paths['profile'];path=Path(b['transcript'])
        require(path.is_relative_to(profile/'sessions'),'Current Codex source is outside sessions.')
        with closing(codex_target.ro(profile/'state_5.sqlite')) as c:
            row=c.execute('SELECT archived,rollout_path FROM threads WHERE id=?',(b['native_id'],)).fetchone()
            require(row and row['archived']==0 and native_snapshot.native_local_path(row['rollout_path'])==path,'Codex seat archived or rebound.')
        with path.open('rb') as f:
            info=os.fstat(f.fileno());identity=(info.st_dev,info.st_ino)
            if self.native_identity is None:self.native_identity=identity
            require(identity==self.native_identity and info.st_size>=self.offset,'Codex source replaced or truncated.')
            require(info.st_size-self.offset<=32<<20,'Codex guard scan exceeds bound.')
            f.seek(self.offset)
            while raw:=f.readline(1048577):
                require(len(raw)<=1048576 and raw.endswith(b'\n'),'Incomplete native guard record.')
                value=json.loads(raw);p=value.get('payload',{})
                at=value.get('timestamp')
                if at and approval_match.stamp(at)>=self.scope.issued and value.get('type')=='response_item':
                    typ=p.get('type','');name=p.get('name','');argument=p.get('input',p.get('arguments',''))
                    require(not (typ in ('function_call','custom_tool_call','function_call_output') and ('create_thread' in name or isinstance(argument,str) and 'create_thread' in argument)),'Codex successor action voids runtime grant.')
                self.offset=f.tell()
            after=os.fstat(f.fileno())
            require((after.st_dev,after.st_ino)==identity and after.st_size==self.offset,'Codex source changed during guard scan.')
    def current_scope(self):
        require(self.scope.issued<=self.clock()<(self.runtime_until if self.applied else self.scope.expires),'Runtime scope expired.')
        self._package()
        require(self.config.read_bytes()==(self.new if self.applied else self.old),'Runtime configuration changed.')
        b=self.plan['seats']['claude']['new'];meta=claude_target62.record(self.claude_record)
        require(meta.get('sessionId')==b['native_id'] and meta.get('cliSessionId')==b['transcript_session'] and meta.get('isArchived') is False,'Claude seat archived or rebound.')
        self._codex_current()
        return self.scope.sha256
    def collect(self,plan):
        require(plan==self.plan,'Rebaseline plan changed.');self.current_scope()
        result=joint_boundary.collect(plan,gate=self.gate['claude'],question_id=self.question_id,answer_id=self.answer_id,footer=self.footer,clock=self.clock,recheck_codex=partial(codex_target.recheck,self.gate['codex'],**self.codex_paths),**self.claude_paths)
        store.check_evidence(result,plan)
        path=Path(plan['seats']['claude']['new']['transcript'])
        snapshot=native_snapshot.read_complete(path,self.claude_paths['projects'])
        require(snapshot.sha256==result['approval']['snapshot_sha256'],'Asking snapshot changed.')
        seen=False;last=None
        for raw in snapshot.raw.splitlines():
            row=json.loads(raw)
            if row.get('sessionId')!=plan['seats']['claude']['new']['transcript_session'] or row.get('isSidechain'):continue
            if row.get('uuid')==self.answer_id:seen=True
            if seen and row.get('type')=='assistant':last=row.get('message',{}).get('stop_reason')
        require(last=='end_turn' and self.clock()-path.stat().st_mtime>=15,'Asking Claude chat must be quiet and complete before apply.')
        native_snapshot.recheck(snapshot);self.evidence=result
        return result
    def verify_native_approval(self,scope,question):
        require(scope==self.scope and question==scope.question(),'Runtime question/scope mismatch.')
        evidence=self.collect(self.plan);answer=evidence['approval']
        return dict(state='SOURCE_AND_NATIVE_APPROVAL_VERIFIED',asking_provider='claude',scope_sha256=scope.sha256,snapshot_sha256=answer['snapshot_sha256'],identity_snapshot_sha256=evidence['claude_target']['new']['transcript_sha256'],intent_sha256=self.plan['intent_sha256'],native_evidence_sha256=proposal.sha(proposal.encoded(evidence)))

def prepare_runtime(boundary,reservation,*,wall=time.time,monotonic=time.monotonic):
    """Reserve before rebaseline. Failed/partial attempts cannot reuse the grant.

    Returns an immutable lease only after the reviewed paired rebaseline/export
    succeeds. It neither starts a listener nor dispatches a message.
    """
    lease=reserve(boundary.scope,boundary,reservation,wall=wall,monotonic=monotonic)
    try:
        store.commit(boundary.config,boundary.old,boundary.new,boundary.plan,owner_lock=nullcontext(),boundary=boundary.collect,clock=wall)
        boundary.runtime_until=lease.reserved_wall+boundary.scope.observe_seconds
        boundary.applied=True;lease.recheck(boundary)
        return lease
    except BaseException:
        lease.revoke();raise

def runtime_factory(boundary,lease):
    """In-process factory for the full assembled server; consumes one boot once."""
    started=False
    def factory(config,admit):
        nonlocal started
        require(not started and Path(config).resolve()==boundary.config.resolve(),'Runtime already started or wrong configuration.')
        started=True;lease.recheck(boundary)
        import messaging
        def guard(effect):lease.recheck(boundary)
        app=messaging.Messaging(config,admit=admit,maintenance_admit=lease,maintenance_guard=guard,maintenance_boot=lease.boot_id)
        try:
            with app.connection() as c,app.maintenance.bounded(c):
                app.maintenance.require('maintenance_schema')
                c.execute('CREATE TABLE IF NOT EXISTS maintenance_trial_dispatch(boot TEXT,recipient TEXT,message_id TEXT,PRIMARY KEY(boot,recipient))')
                app.dispatch_after_position=c.execute('SELECT COALESCE(MAX(rowid),0) FROM messages').fetchone()[0]
                app.maintenance.require('maintenance_schema')
            app.configure_effects(capture='capture' in lease.scope.effects,dispatch='dispatch' in lease.scope.effects)
            app.maintenance_worker.start()
        except BaseException:
            lease.revoke();app.close();raise
        return app
    return factory
