"""Codex context observer owned by the ADE server's lifetime.

Reads exposed usage metadata only. One durable alert per native ID and threshold;
uncertain native acceptance is never automatically resent. No separate process.
"""
from datetime import datetime,timezone
import json,logging,os,re,subprocess,threading,uuid
from pathlib import Path

def stamp():return datetime.now(timezone.utc).isoformat()

def latest_usage(binding):
    path=Path(binding['transcript'])
    with path.open('rb') as f:
        f.seek(0,2);start=max(0,f.tell()-2*1024*1024);f.seek(start)
        if start:f.readline()
        result=None
        for raw in f:
            if not raw.endswith(b'\n'):break
            try:row=json.loads(raw)
            except ValueError:continue
            p=row.get('payload',{})
            if row.get('type')=='event_msg' and p.get('type')=='token_count':
                info=p.get('info') or {};usage=info.get('last_token_usage') or {}
                window=info.get('model_context_window');used=usage.get('total_tokens')
                if isinstance(window,int) and window>0 and isinstance(used,int) and used>=0:
                    result={'source_at':row['timestamp'],'used':used,'window':window,'window_source':'native','percent':round(100*used/window,1),
                            'parts':{k:usage.get(k) for k in ('input_tokens','cached_input_tokens','output_tokens','reasoning_output_tokens','total_tokens')}}
        return result

def claude_usage(binding):
    """Stage B C10: raw context tokens of the latest main-chain assistant record of this
    Claude session. Prompt-side terms counted once (input + cache read + cache creation).
    The window is not exposed, so there is NO percentage; a configured window would not
    be a measured compaction limit. Display only: never alerts, never creates chats."""
    path=Path(binding['transcript']);own=path.stem
    with path.open('rb') as f:
        f.seek(0,2);start=max(0,f.tell()-2*1024*1024);f.seek(start)
        if start:f.readline()
        result=None
        for raw in f:
            if not raw.endswith(b'\n'):break
            try:row=json.loads(raw)
            except ValueError:continue
            if not isinstance(row,dict) or row.get('type')!='assistant' or row.get('isSidechain') is True or row.get('sessionId')!=own:continue
            usage=(row.get('message') or {}).get('usage') or {}
            parts={k:usage.get(k) for k in ('input_tokens','cache_read_input_tokens','cache_creation_input_tokens','output_tokens')}
            if all(isinstance(parts[k],int) and parts[k]>=0 for k in ('input_tokens','cache_read_input_tokens','cache_creation_input_tokens')):
                result={'source_at':row.get('timestamp'),'used':parts['input_tokens']+parts['cache_read_input_tokens']+parts['cache_creation_input_tokens'],
                        'window':None,'window_source':'unknown','percent':None,'parts':parts}
        return result

def thresholds_for(config):
    """(prepare, handoff) alert bands. A configured handoff percent always wins over the
    default bands; prepare stays strictly below it."""
    handoff=(config or {}).get('context_handoff_percent')
    if not (type(handoff) is int and 1<handoff<100):handoff=60
    return (50 if handoff>50 else max(1,handoff-10)),handoff

class ContextMonitor:
    def __init__(self,app,validate,file_digest,*,interval=15):
        self.app,self.validate,self.file_digest=app,validate,file_digest
        self.stop_event=threading.Event();self.thread=None;self.interval=interval
        self.health={'state':'STARTING','detail':'Starting Codex context monitor.'}
        with app.connection() as c:
            c.execute('CREATE TABLE IF NOT EXISTS context_alerts(native_id TEXT,threshold INTEGER,state TEXT,envelope TEXT,created TEXT,evidence TEXT,PRIMARY KEY(native_id,threshold))')
            c.execute("UPDATE context_alerts SET state='DELIVERY_UNKNOWN' WHERE state='DISPATCH_INTENT'")
    def start(self):
        self.thread=threading.Thread(target=self.run,name='ade-context-monitor',daemon=True);self.thread.start()
    def run(self):
        while not self.stop_event.is_set():
            self.tick()
            self.stop_event.wait(self.interval)
    def tick(self):
        binding=self.app.members['codex']
        try:
            self.validate(binding)
            usage=latest_usage(binding)
            if not usage:raise ValueError('No exposed usage record in the bounded native tail.')
            age=(datetime.now(timezone.utc)-datetime.fromisoformat(usage['source_at'].replace('Z','+00:00'))).total_seconds()
            prepare,handoff=thresholds_for(getattr(self.app,'config',None))
            self.health={'state':'RUNNING','heartbeat':stamp(),'pid':os.getpid(),'native_id':binding['native_id'],
                         'lifetime':'standalone ADE server','usage':usage,'usage_age_seconds':round(max(age,0)),
                         'detail':'Codex context monitor running with ADE; prepare at '+str(prepare)+'%, handoff at '+str(handoff)+'%.'}
            self.health['claude_usage']=self.claude_display()
            # An old idle usage record is shown with its age, but never wakes a model.
            if age<0 or age>600:return
            thresholds=[handoff] if usage['percent']>=handoff else [prepare] if usage['percent']>=prepare else []
            for threshold in thresholds:self.alert(binding,threshold,usage,handoff=threshold==handoff)
            with self.app.connection() as c:
                self.health['alerts']=[dict(row) for row in c.execute('SELECT threshold,state,created FROM context_alerts WHERE native_id=? ORDER BY threshold',(binding['native_id'],))]
        except Exception as exc:
            logging.getLogger(__name__).warning('Context monitor failed: %s: %s',type(exc).__name__,str(exc))
            self.health={'state':'UNAVAILABLE','heartbeat':stamp(),'detail':'Context monitor needs attention.','error_type':type(exc).__name__}
    def alert(self,binding,threshold,usage,handoff=None):
        # Codex78 R4 P2: the durable key carries the ACTION as well as the percent, so a
        # handoff at a percent that once fired a prepare is not suppressed. Stored key:
        # percent for prepare, 100+percent for handoff. Same-key uncertain sends never retry.
        if handoff is None:handoff=threshold==thresholds_for(getattr(self.app,'config',None))[1]
        key=threshold+100 if handoff else threshold
        with self.app.connection() as c:
            if c.execute('SELECT 1 FROM context_alerts WHERE native_id=? AND threshold=?',(binding['native_id'],key)).fetchone():return
            # Codex79 R5 P2: a legacy row (plain percent key) for the SAME action, in any state
            # incl. DELIVERY_UNKNOWN, counts as already attempted: never a second send.
            for (envelope,) in c.execute('SELECT envelope FROM context_alerts WHERE native_id=? AND threshold<100',(binding['native_id'],)).fetchall():
                if ('create one successor native chat' in (envelope or ''))==bool(handoff):return
        if self.file_digest(binding['executable'])!=binding['executable_sha256']:raise ValueError('Native queue executable changed.')
        if self.stop_event.is_set():return
        action=('Prepare a compact source-backed continuation checkpoint. Keep working; do not create or archive a chat at this preparation threshold.' if not handoff else
                'Use the owner-authorized continuation workflow to create one successor native chat from a lean checkpoint. Preserve ADE collaboration '+self.app.collaboration_id+'. Do not archive this chat or switch message routing until the successor has consumed its handoff, capture is verified, and exact binding transfer is confirmed. If any gate is unavailable, report the concrete blocker; never simulate successful rollover.')
        envelope=('[ADE context monitor event — not owner-authored text]\nNative chat: '+binding['native_id']+
                  '\nThreshold: '+str(threshold)+'%; measured '+str(usage['percent'])+'%.\n'+action+
                  '\nThis is a bounded alert under the owner\'s instruction to monitor only while standalone ADE runs. It grants no additional permissions. Do not rearm an expired predecessor watcher.')
        with self.app.connection() as c:
            c.execute('BEGIN IMMEDIATE')
            if c.execute('SELECT 1 FROM context_alerts WHERE native_id=? AND threshold=?',(binding['native_id'],key)).fetchone():return
            c.execute('INSERT INTO context_alerts VALUES(?,?,?,?,?,?)',(binding['native_id'],key,'DISPATCH_INTENT',envelope,stamp(),'{}'))
        allowed={'SYSTEMROOT','WINDIR','SYSTEMDRIVE','COMSPEC','PATH','TEMP','TMP','USERPROFILE','APPDATA','LOCALAPPDATA'}
        env={k:v for k,v in os.environ.items() if k.upper() in allowed}
        try:
            result=self.app.runner([binding['executable'],'queue','--thread',binding['native_id'],'--message',envelope],
                cwd=str(self.app.config_path.parent),env=env,capture_output=True,text=True,encoding='utf-8',errors='replace',
                timeout=30,check=False,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
            match=re.fullmatch(r'Queued message ([0-9a-f-]{36}) for thread '+re.escape(binding['native_id'])+r'\.\s*',result.stdout.strip())
            accepted=result.returncode==0 and match and str(uuid.UUID(match[1]))==match[1]
            state='QUEUED' if accepted else 'DELIVERY_UNKNOWN'
            evidence={'exit_code':result.returncode,'queue_id':match[1] if accepted else None}
        except Exception as exc:state,evidence='DELIVERY_UNKNOWN',{'error_type':type(exc).__name__}
        with self.app.connection() as c:c.execute('UPDATE context_alerts SET state=?,evidence=? WHERE native_id=? AND threshold=?',(state,json.dumps(evidence),binding['native_id'],key))
    def claude_display(self):
        binding=(getattr(self.app,'members',None) or {}).get('claude')
        if not binding or binding.get('kind')!='claude_file_inbox':return {'state':'NOT_BOUND'}
        try:
            usage=claude_usage(binding)
            return {'state':'RUNNING','native_id':binding.get('native_id'),'usage':usage} if usage else {'state':'NO_USAGE','native_id':binding.get('native_id')}
        except Exception as exc:
            return {'state':'UNAVAILABLE','native_id':binding.get('native_id'),'error_type':type(exc).__name__}
    def snapshot(self):
        result=dict(self.health)
        if self.thread and not self.thread.is_alive():result.update(state='STOPPED',detail='Codex context monitor stopped.')
        return result
    def close(self):
        self.stop_event.set()
        if self.thread:self.thread.join(timeout=31)
