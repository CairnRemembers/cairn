"""Separate fixed TEST trial boundary. Never weakens the repair-series boundary.

The reviewer remains the same seat throughout this proposal. No rebaseline,
transfer receipt, config rewrite, old-seat fiction or native approval bypass.
"""
from contextlib import closing
import platform_api as host
import hashlib
import json
import os
from pathlib import Path
import time
import approval_match
import claude_target62
import codex_target
import native_snapshot
from owner_admission import Scope,reserve,require,encoded
from runtime_bridge import Boundary as RepairBoundary
from trial_control import TrialControl

SCHEMA='ade-fixed-test-proposal/1'
TEST_ID='00000000-0000-4000-8000-000000000001'
TEST_TITLE='II Cairn Bug Repair Codex ADE-test'
TEST_ACCOUNT='fixture-owner'
TEST_ROLLOUT=str(host.home()/'.codex/sessions/2000/01/01/rollout-2000-01-01T00-00-00-00000000-0000-4000-8000-000000000001.jsonl')
TRIAL_ID='00000000-0000-4000-9000-000000000009'
EXPECTED='CAIRN-ADE-STEP4 '+TRIAL_ID+' RECEIVED'
TEXT='Cairn ADE one-message live trial '+TRIAL_ID+'. Reply in your final answer with exactly this one line, with no tools, commentary, notes, or additional text:\n'+EXPECTED


def scope_of(runtime):
    return Scope(**{**runtime,'package':tuple(tuple(v) for v in runtime['package']),
        'seats':tuple(tuple(v) for v in runtime['seats']),'effects':tuple(runtime['effects']),
        'launch':tuple(tuple(v) for v in runtime['launch'])})


def build(config, reviewer, runtime):
    cfg=json.loads(config);scope=scope_of(runtime);launch=dict(scope.launch)
    require(set(launch)=={'config','manifest','port','stop_file'},'Exact fixed-trial launch fields required.')
    require(scope.observe_seconds==scope.dispatch_seconds==600 and launch['port']==56306,'Fixed trial lease/port changed.')
    require(set(scope.effects)=={'publication','native_reconcile','capture','dispatch'},'Separate capture and dispatch admission required.')
    require(hashlib.sha256(config).hexdigest()==scope.config_sha256,'Trial config pin mismatch.')
    require(set(cfg)=={'schema','store_directory','legacy_feed','context_monitor','members','cairn_capture'},'Unexpected trial config feature.')
    require(cfg['schema']=='ade-local-messaging/1' and cfg['legacy_feed']=={'enabled':False} and cfg['context_monitor']=={'lifetime':'disabled'},'Optional effects must stay off.')
    require(set(cfg['members'])=={'codex','claude'} and cfg['members']['claude']['kind']=='unavailable','Reviewer cannot receive trial payload.')
    seat=cfg['members']['codex']
    require(set(seat)=={'kind','native_id','label','transcript','executable','executable_sha256'},'Unexpected TEST binding field.')
    require(seat['kind']=='codex_queue' and seat['label']=='Codex ADE-test' and seat['native_id']==TEST_ID and seat['transcript']==TEST_ROLLOUT,'Only the approved TEST binding is permitted.')
    require(cfg['cairn_capture'].get('account')==TEST_ACCOUNT and cfg['cairn_capture'].get('enabled') is True,'TEST capture account mismatch.')
    require(dict(scope.seats)=={'codex':TEST_ID,'claude':reviewer['native_id']},'Fixed reviewer/recipient mismatch.')
    root=Path(launch['config']).parent
    require(Path(launch['config']).is_absolute() and Path(launch['config']).name=='messaging-config.json','Absolute trial config required.')
    require(Path(cfg['store_directory'])==root/'messaging-state' and Path(launch['stop_file'])==root/'STOP','Dedicated trial paths required.')
    require(str(Path(launch['manifest'])) in dict(scope.package),'Trial assembly not pinned.')
    plan=dict(schema=SCHEMA,proposal_id=scope.proposal_id,issued_unix=scope.issued,expires_unix=scope.expires,
        runtime=scope.body(),reviewer=reviewer,recipient=dict(seat,title=TEST_TITLE,account=TEST_ACCOUNT),
        message=TEXT,expected=EXPECTED,reply_seconds=120,request_id_policy='stock_UI_then_one_same_ID_replay_after_terminal_readback')
    plan['intent_sha256']=hashlib.sha256(encoded(plan)).hexdigest()
    return json.loads(encoded(plan))


def validate(config,plan):
    require(plan==build(config,plan['reviewer'],plan['runtime']),'Fixed trial proposal changed.')


def question(plan):
    return (scope_of(plan['runtime']).question()+'\nFixed TEST title: '+TEST_TITLE+'. Account: '+TEST_ACCOUNT+
        '. Rollout: '+TEST_ROLLOUT+'.\nNo seats are changed. Reviewer binding: '+encoded(plan['reviewer']).decode()+
        '.\nReply and pinned redacted capture readback must complete within 120 seconds of durable save, capped by the 600-second lease. '+
        'Use the stock UI request ID; replay it once only after terminal readback. No attachments.\nExact message: '+TEXT+
        '\nExpected final_answer: '+EXPECTED+'\nIntent SHA256 '+plan['intent_sha256']+'.')


def prove_target(binding, *, profile,cairn_root,bin_root,verify_exe=True):
    require(binding['native_id']==TEST_ID and binding['transcript']==TEST_ROLLOUT and binding['title']==TEST_TITLE and binding['account']==TEST_ACCOUNT,'Unapproved TEST recipient.')
    profile,cairn_root,bin_root=map(Path,(profile,cairn_root,bin_root))
    state,_=native_snapshot._resolve(profile/'state_5.sqlite',profile)
    registry,_=native_snapshot._resolve(cairn_root/'accounts.json',cairn_root)
    vault,_=native_snapshot._resolve(cairn_root/'cairn.db',cairn_root)
    accounts=claude_target62._strict(claude_target62._small(registry,65536))
    entry=accounts[TEST_ACCOUNT.casefold()];stable=entry['stable_id']
    require(stable and entry['id_kind']=='openai_account_id' and sum(v.get('stable_id')==stable for v in accounts.values())==1,'Ambiguous registered TEST account.')
    with closing(codex_target.ro(state)) as db,closing(codex_target.ro(vault)) as account_db:
        row=db.execute("SELECT coalesce(nullif(name,''),title) AS name,archived,rollout_path,cwd,originator,creator_account_id FROM threads WHERE id=?",(TEST_ID,)).fetchone()
        require(row and row['name']==TEST_TITLE and row['archived']==0 and row['originator']=='Codex Desktop' and row['creator_account_id']==stable,'TEST native identity changed.')
        locked=account_db.execute('SELECT account,account_locked FROM sessions WHERE id=?',('codex-'+TEST_ID,)).fetchone()
        require(locked and tuple(locked)==(TEST_ACCOUNT,1),'TEST account lock mismatch.')
        path=Path(binding['transcript'])
        require(native_snapshot.native_local_path(row['rollout_path'])==path and path.is_relative_to(profile/'sessions'),'TEST rollout binding mismatch.')
        snap=native_snapshot.read_complete(path,profile/'sessions');meta=None;active=False
        for index,line in enumerate(snap.raw.splitlines()):
            value=json.loads(line);p=value.get('payload',{})
            if value.get('type')=='session_meta':
                require(index==0 and meta is None,'Ambiguous TEST header.');meta=p
            if value.get('type')=='event_msg':
                require(p.get('type')!='thread_rolled_back','TEST rollback refused.')
                if p.get('type')=='task_started':active=True
                elif p.get('type') in ('task_complete','task_aborted','turn_aborted'):active=False
        require(meta and meta.get('id')==meta.get('session_id')==TEST_ID and meta.get('account_scoped') is True and meta.get('source')=='vscode' and meta.get('originator')==row['originator'] and meta.get('creator_account_id')==stable and Path(meta['cwd'])==native_snapshot.native_local_path(row['cwd']),'TEST rollout metadata mismatch.')
        exe=Path(binding['executable'])
        require(exe.name.casefold()=='codex.exe' and exe.parent.parent==bin_root,'TEST executable path mismatch.')
        if verify_exe:require(codex_target.evidence_for_file(exe,bin_root,512<<20)==binding['executable_sha256'],'TEST executable changed.')
        native_snapshot.recheck(snap)
        return dict(native_id=TEST_ID,title=TEST_TITLE,account=TEST_ACCOUNT,creator_account_id=stable,archived=False,
            transcript=str(path),transcript_sha256=snap.sha256,active=active,executable=str(exe),executable_sha256=binding['executable_sha256'])


class Boundary(RepairBoundary):
    def __init__(self,plan,config,gate,claude_paths,codex_paths,question_id,answer_id,footer,*,clock=time.time):
        self.config=Path(dict(plan['runtime']['launch'])['config']);validate(config,plan)
        self.plan=json.loads(encoded(plan));self.old=self.new=config;self.scope=scope_of(plan['runtime'])
        self.gate,self.claude_paths,self.codex_paths=gate,claude_paths,codex_paths
        self.question_id,self.answer_id,self.footer=question_id,answer_id,footer;self.clock=clock
        self.applied=False;self.package_verified={};self.native_identity=None;self.offset=0
        launch=dict(self.scope.launch);self.stop=Path(launch['stop_file'])
        require(not self.stop.exists(),'Trial STOP already exists.')
        required={'assembly.py','serve.py','messaging.py','owner_admission.py','fixed_trial.py','fixed_trial_entry.py','trial_control.py','runtime_bridge.py','runtime_launch.py','approval_match.py','claude_target62.py','native_snapshot.py','codex_target.py','rebaseline_plan.py'}
        required.add('replay_once.py')
        pins=dict(self.scope.package);manifest=Path(launch['manifest']);raw=manifest.read_bytes()
        require(hashlib.sha256(raw).hexdigest()==pins.get(str(manifest)),'Trial assembly pin mismatch.')
        files=json.loads(raw)['files']
        require(required<=files.keys(),'Incomplete trial bootstrap closure.')
        require(all(pins.get(v['path'])==v['sha256'] for v in files.values()),'Assembly source outside native scope.')
        b=plan['reviewer'];self.claude_record=claude_target62.one_record(b['native_id'],claude_target62.all_records(claude_paths['roots']))[0]

    def current_scope(self):
        require(self.scope.issued<=self.clock()<(self.runtime_until if self.applied else self.scope.expires),'Trial scope expired.')
        require(not self.stop.exists(),'Trial STOP requested.')
        self._package();require(self.config.read_bytes()==self.new,'Trial config changed.')
        b=self.plan['reviewer'];meta=claude_target62.record(self.claude_record)
        require(meta.get('sessionId')==b['native_id'] and meta.get('cliSessionId')==b['transcript_session'] and meta.get('isArchived') is False,'Reviewer archived or rebound.')
        current=prove_target(self.plan['recipient'],verify_exe=False,**self.codex_paths)
        for k,v in self.gate['codex'].items():
            if k not in ('active','transcript_sha256'):require(current.get(k)==v,'TEST identity changed since disclosure.')
        return self.scope.sha256

    def collect(self):
        self.current_scope();b=self.plan['reviewer'];cp=self.claude_paths
        snap=native_snapshot.read_complete(b['transcript'],cp['projects'])
        def same(path,root):
            require(Path(path)==Path(snap.path) and Path(root)==Path(snap.root),'Different approval snapshot requested.')
            return snap
        identity=claude_target62.recheck(self.gate['claude'],b,b,reader=same,**cp)
        answer=approval_match.match(snap.raw,self.plan,session_id=b['transcript_session'],question_uuid=self.question_id,answer_uuid=self.answer_id,now=self.clock(),footer=self.footer)
        require(identity['new']['transcript_sha256']==answer['snapshot_sha256'],'Native approval snapshot mismatch.')
        require(identity['account_transition'] is None,'Fixed reviewer account changed.')
        seen=False;last=None
        for raw in snap.raw.splitlines():
            row=json.loads(raw)
            if row.get('sessionId')!=b['transcript_session'] or row.get('isSidechain'):continue
            if row.get('uuid')==self.answer_id:seen=True
            if seen and row.get('type')=='assistant':last=row.get('message',{}).get('stop_reason')
        require(last=='end_turn' and self.clock()-Path(b['transcript']).stat().st_mtime>=15,'Reviewer must be quiet and complete before launch.')
        target=prove_target(self.plan['recipient'],**self.codex_paths)
        require(not target['active'],'TEST recipient is not idle at launch.')
        native_snapshot.recheck(snap)
        return identity,answer

    def verify_native_approval(self,scope,question_text):
        require(scope==self.scope and question_text==scope.question(),'Trial scope/question mismatch.')
        identity,answer=self.collect()
        return dict(state='SOURCE_AND_NATIVE_APPROVAL_VERIFIED',asking_provider='claude',scope_sha256=scope.sha256,
            snapshot_sha256=answer['snapshot_sha256'],identity_snapshot_sha256=identity['new']['transcript_sha256'],
            intent_sha256=self.plan['intent_sha256'])


def prepare_runtime(boundary,reservation,*,wall=time.time,monotonic=time.monotonic):
    require(type(boundary) is Boundary,'Fixed trial boundary required.')
    root=boundary.config.parent
    require(Path(reservation)==root/'launch-once.json','Wrong one-use reservation path.')
    require(not (root/'messaging-state').exists(),'Trial requires a new, absent outbox directory.')
    for name in ('seat-transfer-policy.json','seat-follower-policy.json','saved.json','terminal.json','replay.json','replay-client-intent.json','replay-client-receipt.json'):
        require(not (root/name).exists(),'Existing trial state or optional policy refused.')
    lease=reserve(boundary.scope,boundary,reservation,wall=wall,monotonic=monotonic)
    try:
        boundary.runtime_until=lease.reserved_wall+600;boundary.applied=True;lease.recheck(boundary)
        return lease
    except BaseException:lease.revoke();raise


def runtime_factory(boundary,lease):
    started=False
    def factory(config,admit):
        nonlocal started
        require(not started and Path(config).resolve()==boundary.config.resolve(),'Trial already booted or config changed.')
        started=True;lease.recheck(boundary)
        import messaging
        def guard(effect):
            lease.recheck(boundary)
            if hasattr(boundary,'control') and not boundary.control.poll():raise ValueError('Trial deadline or terminal failure.')
        app=messaging.Messaging(config,admit=admit,maintenance_admit=lease,maintenance_guard=guard,maintenance_boot=lease.boot_id)
        try:
            with app.connection() as c,app.maintenance.bounded(c):
                app.maintenance.require('maintenance_schema')
                require(c.execute('SELECT count(*) FROM messages').fetchone()[0]==0,'Nonempty trial outbox.')
                c.execute('CREATE TABLE maintenance_trial_dispatch(boot TEXT,recipient TEXT,message_id TEXT,PRIMARY KEY(boot,recipient))')
                app.dispatch_after_position=0
            app.trial_control=boundary.control=TrialControl(app,lease,TEXT,EXPECTED,boundary.config.parent)
            app.maintenance.admit=boundary.control.admitted
            app.configure_effects(capture='capture' in lease.scope.effects,dispatch='dispatch' in lease.scope.effects)
            app.maintenance_worker.start()
        except BaseException:lease.revoke();app.close();raise
        return app
    return factory
