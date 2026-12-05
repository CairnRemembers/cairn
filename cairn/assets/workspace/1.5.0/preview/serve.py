"""Private loopback static UI and exact-source read-only feed. No dispatch route."""
import platform_api as host
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit, parse_qs
import hashlib
import os
import argparse
import re
import json
import threading
import time
import types
import sqlite3
import logging
import sys
import importlib.abc
import importlib.util


def source_path(name):
    assembly=globals().get('_ADE_ASSEMBLY')
    return assembly.file(name) if assembly is not None else Path(__file__).resolve().parent/name


class ADEStartupPolicyError(ValueError):
    """Named fail-closed refusal: ADE's start policy (seat-transfer-policy.json) is missing or invalid.
    Stage B R9 (Claude 18). ADE never falls back to an unpinned load."""


class ADEFeedBindingError(ADEStartupPolicyError):
    """Named fail-closed refusal (rc1d, Claude 22): the messaging config's read-only feed binding is incomplete,
    malformed or does not match the Cairn capture identity. ADE never falls back to built-in owner paths when a
    messaging config was supplied."""


LEGACY_FEED_PATHS=('vault','projects','peer_watch','codex_rollout','readiness_lease')


def _lower_sha256(value):
    return isinstance(value,str) and re.fullmatch(r'[0-9a-f]{64}',value) is not None


def _gl_schema_sha(db):
    """G-L H2: the routed ade_capture._schema_sha rule, on a read-only open (attached/temp refusal, sqlite_master rows)."""
    conn=sqlite3.connect(Path(db).resolve().as_uri()+'?mode=ro',uri=True,timeout=5)
    try:
        if any(r[1] not in ('main','temp') for r in conn.execute('PRAGMA database_list')):raise ValueError('attached')
        if conn.execute('SELECT 1 FROM sqlite_temp_master LIMIT 1').fetchone():raise ValueError('temp')
        rows=[tuple(r) for r in conn.execute('SELECT type,name,tbl_name,rootpage,sql FROM main.sqlite_master ORDER BY type,name')]
    finally:conn.close()
    return hashlib.sha256(json.dumps(rows,ensure_ascii=False,separators=(',',':')).encode('utf-8')).hexdigest()

def _gl_admit_schema(cap,vault):
    pin=cap.get('existing_schema_sha256')
    if not _lower_sha256(pin):
        raise ADEFeedBindingError('ADE feed binding: enabled cairn_capture.existing_schema_sha256 must be a lowercase sha256.')
    try:have=_gl_schema_sha(vault)
    except (OSError,ValueError,sqlite3.Error) as exc:
        raise ADEFeedBindingError('ADE feed binding: the capture vault schema could not be read.') from exc
    if have!=pin:raise ADEFeedBindingError('ADE feed binding: the capture vault schema differs from cairn_capture.existing_schema_sha256.')

def _gl_admit_reader(cap):
    rd=cap.get('codex_reader')
    keys=('reader_path','reader_sha256','redact_path','redact_sha256','account')
    if not isinstance(rd,dict) or set(rd)!=set(keys) or any(not isinstance(rd[k],str) or not rd[k] for k in keys):
        raise ADEFeedBindingError('ADE feed binding: enabled cairn_capture.codex_reader needs exactly: '+', '.join(keys)+'.')
    if rd['account']!=cap.get('account'):
        raise ADEFeedBindingError('ADE feed binding: codex_reader.account must equal cairn_capture.account.')
    for path_key,pin_key in (('reader_path','reader_sha256'),('redact_path','redact_sha256')):
        if not _lower_sha256(rd[pin_key]):
            raise ADEFeedBindingError('ADE feed binding: codex_reader.'+pin_key+' must be a lowercase sha256.')
        p=Path(rd[path_key])
        if not p.is_absolute():raise ADEFeedBindingError('ADE feed binding: codex_reader.'+path_key+' must be an absolute path.')
        try:raw=p.read_bytes()
        except OSError as exc:raise ADEFeedBindingError('ADE feed binding: codex_reader file missing: '+str(p)) from exc
        if hashlib.sha256(raw).hexdigest()!=rd[pin_key]:
            raise ADEFeedBindingError('ADE feed binding: codex_reader file does not match codex_reader.'+pin_key+'.')


def admit_config(cfg):
    """Admit ONE parsed messaging config read-only and return its feed/capture binding (rc1d; rc1e R1/R2).

    serve.py calls this twice per start: feed_binding() before any loader or live-capable object exists, and
    Messaging(admit=...) on the exact post-recovery config it loaded under the outbox owner lock. Both must give
    the SAME binding (admission() below). Every gap raises ADEFeedBindingError (startup refuses).
    - legacy_feed absent or {"enabled": false}: the legacy feed/readiness panels are OFF (their routes answer 503).
      {"enabled": true, <every key in LEGACY_FEED_PATHS>: absolute path}: exactly those paths; it needs cairn_capture.
    - cairn_capture absent: allowed only with the legacy feed off.
    - cairn_capture present: a JSON object; 'enabled', when present, is a boolean; absolute source_root; and
      pins['redact.py'] a lowercase sha256 matching <source_root>/cairn/redact.py. The legacy feed uses exactly this
      redactor, the same identity Cairn capture is pinned to (C5), never a hardcoded checkout path.
    - cairn_capture enabled (rc1e R1): the whole identity ADECapture._open later indexes is checked now: an absolute
      vault_path naming an existing file, a non-empty string account, pins['vault.py'] a lowercase sha256 matching
      <source_root>/cairn/vault.py, and the redaction gate not switched off (CAIRN_NO_REDACT=1)."""
    if not isinstance(cfg,dict):raise ADEFeedBindingError('ADE feed binding: messaging config must be a JSON object.')
    legacy=cfg.get('legacy_feed')
    if legacy is None or legacy=={'enabled':False}:paths=None
    elif isinstance(legacy,dict) and legacy.get('enabled') is True and set(legacy)=={'enabled',*LEGACY_FEED_PATHS}:
        paths={}
        for key in LEGACY_FEED_PATHS:
            value=legacy[key]
            if not isinstance(value,str) or not value or not Path(value).is_absolute():
                raise ADEFeedBindingError('ADE feed binding: legacy_feed.'+key+' must be an absolute path.')
            paths[key]=Path(value)
    else:
        raise ADEFeedBindingError('ADE feed binding: legacy_feed must be {"enabled": false} or {"enabled": true} with exactly: '
                                  +', '.join(LEGACY_FEED_PATHS)+'.')
    cap=cfg.get('cairn_capture')
    if cap is None:
        if paths is not None:raise ADEFeedBindingError('ADE feed binding: legacy_feed needs cairn_capture (its redactor identity).')
        return {'redactor':None,'redactor_pin':None,'legacy':None,'capture':None}
    if not isinstance(cap,dict):raise ADEFeedBindingError('ADE feed binding: cairn_capture must be a JSON object.')
    enabled=cap.get('enabled',False)
    if not isinstance(enabled,bool):raise ADEFeedBindingError('ADE feed binding: cairn_capture.enabled must be true or false.')
    root,pins=cap.get('source_root'),cap.get('pins')
    if not isinstance(root,str) or not root or not Path(root).is_absolute():
        raise ADEFeedBindingError('ADE feed binding: cairn_capture.source_root must be an absolute path.')
    pin=pins.get('redact.py') if isinstance(pins,dict) else None
    if not _lower_sha256(pin):
        raise ADEFeedBindingError('ADE feed binding: cairn_capture.pins["redact.py"] must be a lowercase sha256.')
    redactor=Path(root)/'cairn'/'redact.py'
    try:raw=redactor.read_bytes()
    except OSError as exc:raise ADEFeedBindingError('ADE feed binding: capture redactor missing: '+str(redactor)) from exc
    if hashlib.sha256(raw).hexdigest()!=pin:
        raise ADEFeedBindingError('ADE feed binding: capture redactor does not match cairn_capture.pins["redact.py"].')
    if enabled:
        # rc1e R1: never accept an enabled capture that ADECapture._open would only reject after Messaging and
        # dispatch already run (it fails per message, after delivery, so owner messages would go uncaptured).
        vault=cap.get('vault_path')
        if not isinstance(vault,str) or not vault or not Path(vault).is_absolute():
            raise ADEFeedBindingError('ADE feed binding: enabled cairn_capture.vault_path must be an absolute path.')
        if not Path(vault).is_file():
            raise ADEFeedBindingError('ADE feed binding: enabled cairn_capture.vault_path must name an existing vault file.')
        account=cap.get('account')
        if not isinstance(account,str) or not account.strip():
            raise ADEFeedBindingError('ADE feed binding: enabled cairn_capture.account must be a non-empty string.')
        writer_pin=pins.get('vault.py')
        if not _lower_sha256(writer_pin):
            raise ADEFeedBindingError('ADE feed binding: enabled cairn_capture.pins["vault.py"] must be a lowercase sha256.')
        writer=Path(root)/'cairn'/'vault.py'
        try:writer_raw=writer.read_bytes()
        except OSError as exc:raise ADEFeedBindingError('ADE feed binding: capture writer missing: '+str(writer)) from exc
        if hashlib.sha256(writer_raw).hexdigest()!=writer_pin:
            raise ADEFeedBindingError('ADE feed binding: capture writer does not match cairn_capture.pins["vault.py"].')
        if os.environ.get('CAIRN_NO_REDACT')=='1':
            raise ADEFeedBindingError('ADE feed binding: enabled capture requires the secret-redaction gate (CAIRN_NO_REDACT=1 is set).')
        _gl_admit_schema(cap,vault)
        _gl_admit_reader(cap)
    try:identity=json.dumps(cap,sort_keys=True,ensure_ascii=False,allow_nan=False)
    except ValueError as exc:raise ADEFeedBindingError('ADE feed binding: cairn_capture holds a non-finite number.') from exc
    return {'redactor':redactor,'redactor_pin':pin,'legacy':paths,'capture':identity}


def runtime_binding(config_path,cfg):
    try:effective,policy_sha=messaging.capture_runtime_view(config_path,cfg)
    except (OSError,ValueError) as exc:raise ADEFeedBindingError('ADE capture runtime policy refused: '+str(exc)) from exc
    binding=admit_config(effective)
    if policy_sha is not None:binding['capture_runtime_policy_sha256']=policy_sha
    return effective,binding


def feed_binding(messaging_config):
    """None: no --messaging-config -> legacy compatibility: the built-in feed defaults are used unchanged.
    Otherwise read the config once and admit it (admit_config) BEFORE any feed, loader or Messaging object exists."""
    if not messaging_config:return None
    path=Path(messaging_config)
    try:cfg=json.loads(path.read_bytes())
    except (OSError,ValueError) as exc:raise ADEFeedBindingError('ADE feed binding: messaging config unreadable: '+str(path)) from exc
    return runtime_binding(path,cfg)[1]


def admission(binding,config_path=None):
    """rc1e R2: Messaging calls this with the exact config it loaded after seat_transfer.recover, under the outbox
    owner lock, before any outbox write, capture, monitor, follower or dispatch. It must admit to the binding the
    feed loaders were built from; otherwise startup refuses with nothing started. Recovery's export is kept, so the
    next start admits the recovered configuration."""
    def admit(cfg):
        effective,current=runtime_binding(config_path,cfg) if config_path is not None else (cfg,admit_config(cfg))
        if current!=binding:
            raise ADEFeedBindingError('ADE feed binding: the configuration loaded after recovery differs from the admitted '
                                      'capture/feed identity; nothing was started. Restart ADE to admit the recovered configuration.')
        return effective
    return admit


class FeedOff:
    """Legacy feed/readiness disabled by the messaging config (rc1d): their routes answer 503, nothing is read."""
    def poll(self,*_):raise RuntimeError('legacy feed not configured')


class FollowerSnapshot(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    """Execute the six reviewed package snapshots; never attest later disk bytes.

    serve.py is pinned by the existing startup helper. The separate transfer
    policy pins these six modules, avoiding any self-hash cycle in this loader.
    """
    snapshot_schema = 'ade-follower-loaded-snapshot/1'
    package = ('ade_capture.py', 'canonical_text.py', 'capture_maintenance.py', 'capture_rebind.py', 'claude_adapter.py', 'codex_frontier.py', 'context_monitor.py', 'export_recovery.py', 'maintenance_runtime.py', 'maintenance_worker.py', 'message_window.py', 'messaging.py', 'messaging_evidence.py', 'messaging_extras.py', 'messaging_lineage.py', 'native_audit.py', 'native_parser.py', 'native_reconcile.py', 'native_titles.py', 'reply_capture.py', 'seat_follower.py', 'seat_transfer.py', 'seat_transfer_proof.py', 'snapshot_boundary.py', 'transfer_expiry.py')

    def __init__(self,root):
        self.root=Path(root).resolve()
        policy_path=source_path('seat-transfer-policy.json') if globals().get('_ADE_ASSEMBLY') is not None else self.root.parent/'seat-transfer-policy.json'
        try:
            policy=json.loads(policy_path.read_bytes())
        except (OSError,ValueError) as exc:
            raise ADEStartupPolicyError('ADE start policy missing or unreadable: '+str(policy_path)
                +'. Regenerate it with ade_workspace/make_ade_policy.py; ADE will not start without it.') from exc
        pins=policy.get('follower_package') if isinstance(policy,dict) else None
        if not isinstance(pins,dict) or set(pins)!=set(self.package):
            raise ADEStartupPolicyError('ADE start policy: Follower startup package pins are incomplete: '+str(policy_path)+'.')
        self.sources={};self.hashes={};self.loaded={}
        # Reject mixed/preloaded generations before executing any package code.
        for name in self.package:
            if name[:-3] in sys.modules:raise ValueError('Follower package module was already loaded: '+name)
            raw=source_path(name).read_bytes();digest=hashlib.sha256(raw).hexdigest()
            if digest!=pins[name]:raise ValueError('Follower startup package pin mismatch: '+name)
            self.sources[name[:-3]]=raw;self.hashes[name]=digest

    def find_spec(self,fullname,path=None,target=None):
        if fullname in self.sources:
            return importlib.util.spec_from_file_location(fullname,str(source_path(fullname+'.py')),loader=self)
        return None

    def create_module(self,spec):return None

    def load(self, name):
        if name not in self.sources:
            raise ImportError('Module outside follower snapshot.')
        if name in sys.modules:
            record = self.loaded.get(name)
            if record is None or record[0] is not sys.modules[name]:
                raise ImportError('Follower module was loaded outside its snapshot.')
            return record[0]
        module = importlib.util.module_from_spec(self.find_spec(name))
        sys.modules[name] = module
        try:
            self.exec_module(module)
        except BaseException:
            if sys.modules.get(name) is module:
                del sys.modules[name]
            raise
        return module

    def exec_module(self,module):
        name=module.__name__;path=source_path(name+'.py')
        if name in self.loaded:raise ImportError('Follower package reload needs a new server generation.')
        raw=self.sources[name]
        if hashlib.sha256(raw).hexdigest()!=self.hashes[name+'.py']:
            raise ImportError('Follower captured source bytes changed.')
        exec(compile(raw,str(path),'exec'),module.__dict__)
        # Record only completed execution of these exact bytes, not an on-disk
        # sample or a promise that a different loader will use them later.
        self.loaded[name]=(module,hashlib.sha256(raw).hexdigest())

    def package_evidence(self):
        files={}
        for filename in self.package:
            name=filename[:-3];record=self.loaded.get(name);module=sys.modules.get(name)
            if (record is None or module is not record[0] or module.__loader__ is not self
                    or Path(module.__file__).resolve()!=Path(source_path(filename)).resolve()
                    or record[1]!=self.hashes[filename]):
                raise ValueError('Follower loaded snapshot is incomplete or replaced: '+filename)
            files[filename]=record[1]
        return {'schema':self.snapshot_schema,'files':files}


_ADE_FOLLOWER_SNAPSHOT=FollowerSnapshot(Path(__file__).resolve().parent)
sys.meta_path.insert(0,_ADE_FOLLOWER_SNAPSHOT)
sys.path.insert(0, str(Path(__file__).resolve().parent))
import messaging
for _follower_module in _ADE_FOLLOWER_SNAPSHOT.package:
    _ADE_FOLLOWER_SNAPSHOT.load(_follower_module[:-3])
# End follower snapshot bootstrap.

HERE=globals().get('_ADE_ASSEMBLY') or Path(__file__).resolve().parent
STATIC={'/':('index.html','text/html; charset=utf-8'),'/index.html':('index.html','text/html; charset=utf-8'),
        '/workspace.mjs':('workspace.mjs','text/javascript; charset=utf-8'),'/live.mjs':('live.mjs','text/javascript; charset=utf-8'),
        '/current.mjs':('current.mjs','text/javascript; charset=utf-8'),
        '/attribution.mjs':('attribution.mjs','text/javascript; charset=utf-8'),
        '/live.css':('live.css','text/css; charset=utf-8'),
        '/release-ui.mjs':('release-ui.mjs','text/javascript; charset=utf-8'),
        '/layout.mjs':('layout.mjs','text/javascript; charset=utf-8'),
        '/unified.mjs':('unified.mjs','text/javascript; charset=utf-8'),
        '/appearance.mjs':('appearance.mjs','text/javascript; charset=utf-8'),
        '/harness-ui.mjs':('harness-ui.mjs','text/javascript; charset=utf-8'),
        '/release.css':('release.css','text/css; charset=utf-8'),
        '/layout.css':('layout.css','text/css; charset=utf-8'),
        '/unified.css':('unified.css','text/css; charset=utf-8')}
STATIC['/messaging.mjs']=('messaging.mjs','text/javascript; charset=utf-8')
STATIC['/everyday.mjs']=('everyday.mjs','text/javascript; charset=utf-8')
STATIC['/stones.mjs']=('stones.mjs','text/javascript; charset=utf-8')
STATIC['/messaging-m2b.mjs']=('messaging-m2b.mjs','text/javascript; charset=utf-8')
STATIC['/pending-m2b.mjs']=('pending-m2b.mjs','text/javascript; charset=utf-8')
STATIC['/messaging-m2b.css']=('messaging-m2b.css','text/css; charset=utf-8')
STATIC['/messaging-identity.mjs']=('messaging-identity.mjs','text/javascript; charset=utf-8')
STATIC['/messaging.css']=('messaging.css','text/css; charset=utf-8')
STATIC['/teammates.mjs']=('teammates.mjs','text/javascript; charset=utf-8')
STATIC['/team-setups.mjs']=('team-setups.mjs','text/javascript; charset=utf-8')
STATIC['/real-context.mjs']=('real-context.mjs','text/javascript; charset=utf-8')
STATIC['/workspace-context.mjs']=('workspace-context.mjs','text/javascript; charset=utf-8')
STATIC['/continuity.css']=('continuity.css','text/css; charset=utf-8')
STATIC['/workspace-context.css']=('workspace-context.css','text/css; charset=utf-8')
CSP="default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; font-src data:; connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
EMBED_PARENT=re.compile(r'http://(127\.0\.0\.1|localhost):([1-9][0-9]{0,4})')
def embed_csp(parents):
    """Allow framing only by explicit loopback Cairn origins; none given = unframeable."""
    for p in parents:
        m=EMBED_PARENT.fullmatch(p)
        if not m or int(m.group(2))>65535:raise ValueError(f'--embed-parent must be http://127.0.0.1:PORT or http://localhost:PORT, got {p!r}')
    return CSP.replace("frame-ancestors 'none'","frame-ancestors "+" ".join(dict.fromkeys(parents))) if parents else CSP

def pinned_imports(binding=None):
    """binding None: legacy defaults (unchanged). binding with legacy None: feed off, nothing loaded (returns None).
    Otherwise the verified FeedReader gets exactly the configured paths and the capture redactor identity (rc1d)."""
    if binding is not None and binding['legacy'] is None:return None
    pins=json.loads((HERE/'runtime-pins.json').read_text(encoding='utf-8'))
    other=HERE.parent/pins['loader_directory']
    if other.parent.resolve()!=HERE.parent.resolve():raise ValueError('Invalid loader directory')
    raw=(other/'MANIFEST.json').read_bytes()
    if hashlib.sha256(raw).hexdigest()!=pins['loader_manifest_sha256']:raise ValueError('Loader manifest changed')
    manifest=json.loads(raw)
    verified={}
    for name,want in manifest['files'].items():
        target=other/name
        if target.parent.resolve()!=other.resolve():raise ValueError('Loader source path changed')
        data=target.read_bytes()
        if hashlib.sha256(data).hexdigest()!=want:raise ValueError('Loader source changed')
        verified[name]=data
    adapter=(HERE/'codex_visible.py').read_bytes()
    if hashlib.sha256(adapter).hexdigest()!=pins['codex_adapter_sha256']:raise ValueError('Codex adapter changed')
    def load_exact(name,path,data):
        module=types.ModuleType(name);module.__file__=str(path)
        exec(compile(data,str(path),'exec'),module.__dict__)
        return module
    codex=load_exact('ade_verified_codex',HERE/'codex_visible.py',adapter)
    feed=load_exact('ade_verified_feed',other/'ade_feed.py',verified['ade_feed.py'])
    if binding is None:
        reader=feed.FeedReader()
        return lambda:reader.poll(codex.read_codex_visible(codex.START,codex.ENDPOINT))
    legacy=binding['legacy']
    reader=feed.FeedReader(paths={'vault':legacy['vault'],'projects':legacy['projects'],'peer_watch':legacy['peer_watch'],
                                  'redactor':binding['redactor'],'redactor_pin':binding['redactor_pin']})
    visible=codex.VisibleReader(path=legacy['codex_rollout'])
    return lambda:reader.poll(visible.poll(codex.START))

def pinned_readiness(binding=None):
    """Same binding rule as pinned_imports (rc1d): off -> None; configured -> only the configured projects/lease."""
    if binding is not None and binding['legacy'] is None:return None
    pins=json.loads((HERE/'runtime-pins.json').read_text(encoding='utf-8'))
    other=HERE.parent/pins['readiness_directory']
    if other.parent.resolve()!=HERE.parent.resolve():raise ValueError('Invalid readiness directory')
    raw=(other/'MANIFEST.json').read_bytes()
    if hashlib.sha256(raw).hexdigest()!=pins['readiness_manifest_sha256']:raise ValueError('Readiness manifest changed')
    manifest=json.loads(raw)
    source=(other/'ade_readiness.py').read_bytes()
    if hashlib.sha256(source).hexdigest()!=manifest['files']['ade_readiness.py']:raise ValueError('Readiness source changed')
    local=(HERE/'codex_readiness.py').read_bytes()
    if hashlib.sha256(local).hexdigest()!=pins['codex_readiness_sha256']:raise ValueError('Codex readiness source changed')
    def load_exact(name,path,data):
        module=types.ModuleType(name);module.__file__=str(path)
        exec(compile(data,str(path),'exec'),module.__dict__)
        return module
    readiness=load_exact('ade_verified_readiness',other/'ade_readiness.py',source)
    codex=load_exact('ade_verified_codex_readiness',HERE/'codex_readiness.py',local)
    if binding is None:
        reader=readiness.ReadinessReader()
        lease=host.legacy_readiness_lease()
    else:
        reader=readiness.ReadinessReader(paths={'projects':binding['legacy']['projects']})
        lease=binding['legacy']['readiness_lease']
    def poll(feed=None):
        report=codex.report(lease,readiness.ENDPOINTS['codex'],'Update Cairn spec references') if lease is not None else {'state':'UNAVAILABLE','reason':'not_enrolled'}
        return reader.poll(codex_readiness=report,feed=feed)
    return poll

def pinned_harness(root=None):
    pins=json.loads((HERE/'runtime-pins.json').read_text(encoding='utf-8'))
    other=HERE.parent/pins['harness_directory']
    if other.parent.resolve()!=HERE.parent.resolve():raise ValueError('Invalid harness directory')
    raw=(other/'MANIFEST.json').read_bytes()
    if hashlib.sha256(raw).hexdigest()!=pins['harness_manifest_sha256']:raise ValueError('Harness manifest changed')
    manifest=json.loads(raw)
    verified={}
    for name in ('harness_shelf.py','workflow_draft.py','example-draft.json'):
        target=other/name
        if target.parent.resolve()!=other.resolve():raise ValueError('Harness source path changed')
        data=target.read_bytes()
        if hashlib.sha256(data).hexdigest()!=manifest['files'][name]:raise ValueError('Harness source changed')
        verified[name]=data
    def load_exact(name,file):
        path=other/file;module=types.ModuleType(name);module.__file__=str(path)
        exec(compile(verified[file],str(path),'exec'),module.__dict__)
        return module
    shelf=load_exact('ade_verified_harness_shelf','harness_shelf.py')
    workflow=load_exact('ade_verified_workflow_draft','workflow_draft.py')
    example=other/'example-draft.json'
    reader=shelf.ShelfReader(root=root)
    return lambda:strict_shelf(reader),lambda:workflow.validate(json.loads(verified['example-draft.json']))

def strict_shelf(reader):
    """Only offer assignments to unambiguous, unchanged, validated raw manifests."""
    result=reader.read()
    def pairs(items):
        obj={}
        for key,value in items:
            if key in obj:raise ValueError('Duplicate manifest field')
            obj[key]=value
        return obj
    checked={};counts={};invalid=[]
    files=sorted((reader.root/'harnesses').glob('*.json'))
    if len(files)>200:raise ValueError('Too many manifests for an unambiguous setup shelf')
    for path in files:
        try:
            if path.is_symlink():raise ValueError('Linked manifest not accepted for assignment')
            with path.open('rb') as handle:raw=handle.read(262145)
            if len(raw)>262144:raise ValueError('Manifest exceeds bound')
            value=json.loads(raw.decode('utf-8'),object_pairs_hook=pairs,
                             parse_constant=lambda _:(_ for _ in ()).throw(ValueError('Nonfinite manifest')))
            hid=value['id'];roles=value['roles']
            if not isinstance(hid,str) or not isinstance(roles,dict):raise ValueError('Invalid role contract')
            counts[hid]=counts.get(hid,0)+1
            checked[path.name]=(hid,hashlib.sha256(raw).hexdigest(),roles)
        except (ValueError,TypeError,KeyError,OSError,UnicodeError,RecursionError):
            invalid.append(path.name)
    for entry in result['entries']:
        verified=checked.get(entry.get('file'))
        if not verified or counts.get(entry['id'])!=1 or verified[0]!=entry['id'] or verified[1]!=entry['digest'] or verified[2]!=entry['contract']['roles']:
            entry['problems']=list(entry.get('problems',[]))+['Manifest cannot be assigned: ambiguous or changed source.']
        else:
            entry['roles_digest']=TEAMMATE_MODULES['team_setup_contract'].roles_digest(verified[2])
    result['errors'].extend({'file':name,'reason':'Strict assignment validation refused this manifest.'} for name in invalid)
    return result

class FeedCache:
    def __init__(self,read):self.read=read;self.value=None;self.checked=0;self.lock=threading.Lock()
    def poll(self):
        with self.lock:
            if self.value is None or time.monotonic()-self.checked>=1:
                self.value=self.read();self.checked=time.monotonic()
            return self.value

MAX_CURRENT_RESPONSE=4*1024*1024

def bounded_current_json(data):
    # Count final UTF-8 bytes including escaping; fail whole page, never alter source.
    body=bytearray()
    for chunk in json.JSONEncoder(ensure_ascii=False,allow_nan=False).iterencode(data):
        encoded=chunk.encode('utf-8')
        if len(body)+len(encoded)>MAX_CURRENT_RESPONSE:
            raise ValueError('Serialized current response exceeds bound')
        body.extend(encoded)
    return bytes(body)

def pinned_teammates():
    pins=json.loads((HERE/'teammate-pins.json').read_bytes())
    modules={}
    for name in ('teammate_store','teammate_routes','team_setup_contract','team_setup_store','team_setup_routes'):
        source=(HERE/(name+'.py')).read_bytes()
        if hashlib.sha256(source).hexdigest()!=pins[name]:raise ValueError('Teammate module changed')
        module=types.ModuleType('_ade_'+name);module.__file__=str(HERE/(name+'.py'))
        sys.modules[module.__name__]=module
        exec(compile(source,module.__file__,'exec'),module.__dict__)
        modules[name]=module
    return modules

TEAMMATE_MODULES=pinned_teammates()

def pinned_context_adapter():
    source=(HERE/'workspace_context.py').read_bytes()
    pin=json.loads((HERE/'context-adapter-pin.json').read_bytes())
    if hashlib.sha256(source).hexdigest()!=pin['sha256']:raise ValueError('Context adapter changed')
    module=types.ModuleType('_ade_workspace_context');module.__file__=str(HERE/'workspace_context.py')
    exec(compile(source,module.__file__,'exec'),module.__dict__)
    return module

class UnavailableContext:
    """Trusted fallback: reject context requests without loading failed bytes."""
    @staticmethod
    def request(handler):
        try:
            parsed=urlsplit(handler.path)
        except ValueError:
            return False
        if parsed.path not in ('/api/context/options','/api/context/preview','/api/workspace-links'):
            return False
        hosts={f'127.0.0.1:{handler.server.server_port}',f'localhost:{handler.server.server_port}'}
        if (len(handler.headers.get_all('Host',[]))!=1 or handler.headers.get('Host') not in hosts
                or len(handler.headers.get_all('Origin',[]))>1
                or handler.headers.get('Origin') not in {None,*('http://'+h for h in hosts)}
                or handler.headers.get('Sec-Fetch-Site') not in (None,'none','same-origin')):
            handler.send_error(403);return True
        if handler.command!='GET':
            handler.send_error(405);return True
        if (len(handler.path)>4096 or not handler.path.startswith('/') or parsed.netloc
                or parsed.scheme or parsed.fragment or '#' in handler.path
                or handler.headers.get('Transfer-Encoding')
                or len(handler.headers.get_all('Content-Length',[]))>1
                or handler.headers.get('Content-Length') not in (None,'0')):
            handler.send_error(400);return True
        if parsed.path=='/api/workspace-links':
            if parsed.query:handler.send_error(400)
            else:handler.respond(b'{"garden_url":null}','application/json; charset=utf-8')
        else:
            handler.respond(b'{"error":"Synthetic preview unavailable. No context was sent."}',
                            'application/json; charset=utf-8',status=503)
        return True


def context_failure(stage, exc):
    # Do not log exception text, config contents, paths or environment values.
    logging.getLogger(__name__).warning('Optional context disabled at %s (%s)',stage,type(exc).__name__)


try:
    CONTEXT=pinned_context_adapter()
except Exception as exc:
    context_failure('adapter integrity/import',exc)
    CONTEXT=UnavailableContext()


def configure_context(server, config_path=None):
    server.context_adapter=CONTEXT
    try:
        if isinstance(CONTEXT,UnavailableContext):return
        CONTEXT.configure(server,config_path)
    except Exception as exc:
        context_failure('dependency/configuration',exc)
        server.context_app=None
        server.context_slots=None
        server.workspace_links={'garden_url':None}
        server.context_adapter=UnavailableContext()


def context_request(handler):
    return getattr(handler.server,'context_adapter',CONTEXT).request(handler)

def pinned_real_context_adapter():
    source=(HERE/'real_context.py').read_bytes()
    pin=json.loads((HERE/'real-context-adapter-pin.json').read_bytes())
    if hashlib.sha256(source).hexdigest()!=pin['sha256']:raise ValueError('Real context adapter changed')
    module=types.ModuleType('_ade_real_context');module.__file__=str(HERE/'real_context.py')
    exec(compile(source,module.__file__,'exec'),module.__dict__)
    return module


try:
    REAL_CONTEXT=pinned_real_context_adapter()
except Exception as exc:
    context_failure('real adapter integrity/import',exc)
    REAL_CONTEXT=None


def configure_real_context(server, config_path=None, db_path=None):
    # Caller alone supplies the database; configuration never chooses a database.
    server.real_context_app=None
    server.real_context_slots=threading.BoundedSemaphore(2)
    if REAL_CONTEXT is None:return
    try:
        server.real_context_app=REAL_CONTEXT.configure(config_path=config_path,db_path=db_path)
    except Exception as exc:
        context_failure('real adapter configuration',exc)


def real_context_request(handler):
    """Guard the opt-in real reader even when its adapter cannot load."""
    try:parsed=urlsplit(handler.path)
    except ValueError:return False
    if parsed.path not in ('/api/real-context/options','/api/real-context/preview'):return False
    hosts={f'127.0.0.1:{handler.server.server_port}',f'localhost:{handler.server.server_port}'}
    if (len(handler.headers.get_all('Host',[]))!=1 or handler.headers.get('Host') not in hosts
            or len(handler.headers.get_all('Origin',[]))>1
            or handler.headers.get('Origin') not in {None,*('http://'+h for h in hosts)}
            or handler.headers.get('Sec-Fetch-Site') not in (None,'none','same-origin')):
        handler.send_error(403);return True
    if handler.command!='GET':handler.send_error(405);return True
    if (len(handler.path)>4096 or not handler.path.startswith('/') or parsed.netloc
            or parsed.scheme or parsed.fragment or '#' in handler.path
            or handler.headers.get('Transfer-Encoding')
            or len(handler.headers.get_all('Content-Length',[]))>1
            or handler.headers.get('Content-Length') not in (None,'0')):
        handler.send_error(400);return True
    def unavailable(status=503):
        reason = 'Review selection changed. Refresh the choices. No context was sent.' if status==409 else (
            'Context preview unavailable for this selection. No context was sent.' if status==400 else
            'Context preview unavailable. No context was sent.')
        handler.respond(json.dumps({'error':reason}).encode('utf-8'),
                        'application/json; charset=utf-8',status=status)
    try:
        query=None
        if parsed.path=='/api/real-context/options':
            if parsed.query:raise ValueError('Unexpected parameters')
        else:
            if re.search(r'%(?![0-9A-Fa-f]{2})',parsed.query):raise ValueError('Malformed escape')
            values=parse_qs(parsed.query,keep_blank_values=True,strict_parsing=True,
                            encoding='utf-8',errors='strict',max_num_fields=4)
            if set(values)!={'binding','revision','query','tokens'} or any(len(v)!=1 for v in values.values()):
                raise ValueError('Invalid parameters')
            query={key:values[key][0] for key in values}
            if (not query['binding'] or not query['revision'] or not query['query'].strip()
                    or not re.fullmatch(r'[0-9]{1,4}',query['tokens'])):
                raise ValueError('Invalid selection')
            query['tokens']=int(query['tokens'])
    except (ValueError,UnicodeError):
        unavailable(400);return True
    app=getattr(handler.server,'real_context_app',None)
    slots=getattr(handler.server,'real_context_slots',None)
    if app is None or slots is None or not slots.acquire(blocking=False):
        unavailable();return True
    try:
        value=app.options() if query is None else app.preview(**query)
        payload=json.dumps(value,ensure_ascii=False,allow_nan=False).encode('utf-8')
        if len(payload)>256*1024:raise ValueError('Real context response exceeds bound')
        handler.respond(payload,'application/json; charset=utf-8')
    except Exception as exc:
        # Only a verified adapter error can choose the documented public status.
        error_class=getattr(REAL_CONTEXT,'RealContextError',())
        status=getattr(exc,'status',503) if isinstance(exc,error_class) else 503
        if status not in (400,409,503):status=503
        context_failure('real request',exc)
        unavailable(status)
    finally:slots.release()
    return True

def everyday_route(handler):
    """Central allowlist before ANY legacy adapter, including GET readers.

    None means this is not an everyday server; True means the request was
    handled/refused here. False permits only the exact messaging/static route.
    The trusted everyday entry must set everyday_mode before accepting clients.
    """
    if getattr(handler.server, 'everyday_mode', False) is not True:
        return None
    def refuse(status=403, message='This feature is not enabled in this workspace.'):
        handler.close_connection=True
        handler.respond(json.dumps({'error':message,'save_state':'UNCONFIRMED'}).encode(),
                        'application/json; charset=utf-8',status=status)
        return True
    boundary=getattr(handler.server,'everyday_boundary',None)
    if boundary is None:return refuse(503,'The workspace request boundary is unavailable.')
    # The sealed runtime supplies m2c_config only after explicit setup admission.
    # Its exact table validates its own CSRF and route-specific body bounds.
    import m2c_http
    configured=m2c_http.request(handler)
    if configured is not None:return configured
    import m2c_message_http
    hybrid=m2c_message_http.request(handler)
    if hybrid is not None:return hybrid
    m2b=any(getattr(getattr(handler.server,'messaging',None),key,False) is True for key in ('request_v2','request_v3'))
    try:
        parsed=urlsplit(handler.path)
        query_paths=('/api/messages/outbox','/api/messages/image','/api/messages/conversation') if m2b else ('/api/messages/outbox',)
        if parsed.fragment or parsed.scheme or parsed.netloc or (parsed.query and parsed.path not in query_paths):
            return refuse(400,'Exact local routes are required.')
        if handler.command=='GET':
            boundary.check(handler,write=False,frame_document=parsed.path in STATIC)
            if parsed.path == '/api/messages':
                # Health must survive failed durable writes and invalid snapshots.
                reader=getattr(handler.server,'everyday_health',None)
                health=reader() if callable(reader) else None
                if not isinstance(health,dict) or health.get('state') != 'RUNNING':
                    detail=(health or {}).get('detail') or 'Paused: workspace health is unavailable. Stop, then Review Start to inspect.'
                    handler.respond(json.dumps({'error':detail,'health':health,
                        'save_state':'UNCONFIRMED'}).encode(),'application/json; charset=utf-8',status=503)
                    return True
                return False
            if parsed.path == '/api/messages/outbox' or parsed.path in STATIC:return False
            if m2b and parsed.path in ('/api/messages/image','/api/messages/conversation'):return False
            return refuse()
        if handler.command=='POST' and (handler.path=='/api/messages/send' or m2b and handler.path=='/api/messages/conversation'):
            # Validate framing and security before the messaging adapter reads.
            boundary.check(handler,write=True,image_message=m2b and handler.path=='/api/messages/send')
            return False
        return refuse(405)
    except Exception:
        return refuse(403,'The local request could not be verified.')


class Handler(TEAMMATE_MODULES['team_setup_routes'].TeamSetupRoutes,BaseHTTPRequestHandler):
    def do_GET(self):
        if everyday_route(self):return
        if messaging.request(self):return
        if real_context_request(self):return
        if context_request(self):return
        if self.teammate_request():return
        if self.headers.get('Host') not in {f'127.0.0.1:{self.server.server_port}',f'localhost:{self.server.server_port}'}:
            self.send_error(403);return
        if self.headers.get('Origin') not in (None,f'http://127.0.0.1:{self.server.server_port}',f'http://localhost:{self.server.server_port}'):
            self.send_error(403);return
        parsed=urlsplit(self.path)
        if parsed.path in ('/api/current-transcript','/api/continuity-transcript'):
            try:
                if len(parsed.query)>4096:raise ValueError('Query too long')
                query=parse_qs(parsed.query,keep_blank_values=True,strict_parsing=True)
                if set(query)-{'day','cursor'} or any(len(v)!=1 for v in query.values()):raise ValueError('Invalid query')
                if not self.server.current_slots.acquire(blocking=False):raise ValueError('Reader busy')
                try:
                    read=self.server.continuity_transcript if parsed.path=='/api/continuity-transcript' else self.server.current_transcript
                    data=read(query.get('day',[None])[0],query.get('cursor',[None])[0])
                    payload=bounded_current_json(data)
                finally:self.server.current_slots.release()
                self.respond(payload,'application/json; charset=utf-8')
            except (ValueError,OverflowError,sqlite3.Error,OSError):
                self.respond(json.dumps({'error':'Current conversation unavailable within the bounded read. Last good messages are retained.'}).encode(),'application/json; charset=utf-8',status=503)
            except Exception:
                logging.getLogger(__name__).exception('Unexpected current transcript reader failure')
                self.respond(b'{"error":"Current conversation unavailable. Last good messages are retained."}','application/json; charset=utf-8',status=500)
            return
        if parsed.query:self.send_error(400);return
        if parsed.path=='/api/feed':
            try:
                feed=self.server.feed.poll()
                tag='"'+feed['revision']+'"'
                if self.headers.get('If-None-Match')==tag:
                    self.send_response(304);self.send_header('ETag',tag);self.send_header('Cache-Control','no-store');self.end_headers();return
                payload=json.dumps(feed,ensure_ascii=False).encode('utf-8')
            except Exception:
                self.send_error(503,'Local conversation sources unavailable');return
            self.respond(payload,'application/json; charset=utf-8',tag);return
        if parsed.path=='/api/readiness':
            try:
                try:feed=self.server.feed.poll()
                except Exception:feed=None
                payload=json.dumps(self.server.readiness(feed),ensure_ascii=False).encode('utf-8')
            except Exception:
                self.send_error(503,'Local readiness sources unavailable');return
            self.respond(payload,'application/json; charset=utf-8');return
        if parsed.path in ('/api/shelf','/api/workflow-example'):
            try:
                read=self.server.harness_shelf if parsed.path=='/api/shelf' else self.server.workflow_example
                payload=json.dumps(read(),ensure_ascii=False).encode('utf-8')
            except Exception:
                self.send_error(503,'Local Harness Library source unavailable');return
            self.respond(payload,'application/json; charset=utf-8');return
        entry=STATIC.get(parsed.path)
        if not entry:self.send_error(404);return
        try:
            payload=(HERE/entry[0]).read_bytes()
            if entry[0]=='index.html' and getattr(self.server,'everyday_mode',False) is True:
                payload=payload.replace(b'src="workspace.mjs"',b'src="everyday.mjs"').replace(
                    b'Cairn workspace design preview',b'Cairn Everyday workspace')
            if entry[0]=='messaging.mjs':
                from ui_overlay import messaging_ui
                payload=messaging_ui(payload)
            elif entry[0]=='messaging.css':
                from ui_overlay import messaging_css
                payload=messaging_css(payload)
        except OSError:self.send_error(404);return
        self.respond(payload,entry[1])
    def do_POST(self):
        if everyday_route(self):return
        if messaging.request(self):return
        if real_context_request(self):return
        if context_request(self):return
        if not self.teammate_request():self.send_error(404)
    do_PUT=do_POST
    def do_DELETE(self):
        if everyday_route(self):return
        if real_context_request(self):return
        if not context_request(self):self.send_error(501)
    do_PATCH=do_DELETE
    do_OPTIONS=do_DELETE
    do_HEAD=do_DELETE
    def respond(self,payload,mime,tag=None,status=200):
        self.send_response(status)
        for key,value in {'Content-Type':mime,'Content-Length':str(len(payload)),'Cache-Control':'no-store',
                          'Content-Security-Policy':getattr(self.server,'everyday_csp',CSP),'X-Content-Type-Options':'nosniff','Referrer-Policy':'no-referrer'}.items():self.send_header(key,value)
        if tag:self.send_header('ETag',tag)
        try:
            self.end_headers();self.wfile.write(payload)
        except (BrokenPipeError,ConnectionResetError,ConnectionAbortedError):
            self.close_connection=True
    def log_message(self,*args):pass


class EverydayHTTPServer(ThreadingHTTPServer):
    """Bounded requests and explicit closure; no worker or lifecycle starts here."""
    daemon_threads=True
    allow_reuse_address=False

    def __init__(self, address, handler):
        self.request_slots=threading.BoundedSemaphore(8)
        self.requests_lock=threading.Lock()
        self.active_requests=set()
        self.closing_requests=False
        super().__init__(address,handler)

    def get_request(self):
        request,address=super().get_request()
        request.settimeout(5)
        return request,address

    def process_request(self,request,address):
        with self.requests_lock:
            if self.closing_requests or not self.request_slots.acquire(blocking=False):
                self.shutdown_request(request)
                return
            self.active_requests.add(request)
        try:super().process_request(request,address)
        except BaseException:
            with self.requests_lock:self.active_requests.discard(request)
            self.request_slots.release()
            raise

    def process_request_thread(self,request,address):
        try:super().process_request_thread(request,address)
        finally:
            with self.requests_lock:self.active_requests.discard(request)
            self.request_slots.release()

    def close_requests(self,deadline):
        # Caller first stops the serve_forever loop and enters DRAINING. Waiting
        # shares its existing deadline; it does not allocate another 40 seconds.
        with self.requests_lock:self.closing_requests=True
        self.server_close()
        while time.monotonic()<deadline:
            with self.requests_lock:
                if not self.active_requests:return True
            time.sleep(min(.02,max(0,deadline-time.monotonic())))
        return False


def everyday_server(app,garden_origin,boundary_type):
    """Only called by the trusted installed bootstrap after Start reservation.

    boundary_type is RequestBoundary from the pinned garden_control snapshot,
    not a browser value. This factory creates a listener but never starts the
    HTTP loop, maintenance worker, capture or native dispatch. No port option.
    """
    from everyday_control import Lifecycle
    if (globals().get('_ADE_ASSEMBLY') is None or type(getattr(app,'everyday',None)) is not Lifecycle
            or app.everyday.phase!='STARTING'):
        raise ADEStartupPolicyError('A sealed, reserved everyday runtime is required.')
    # embed_csp validates exact loopback syntax; require exactly the setup origin.
    csp=embed_csp([garden_origin])
    boundary=boundary_type('http://127.0.0.1:56306',app.token)
    server=EverydayHTTPServer(('127.0.0.1',56306),Handler)
    server.everyday_mode=True
    server.everyday_boundary=boundary
    server.everyday_csp=csp
    server.messaging=app
    return server

def main(*,runtime_factory=None,on_ready=None,disable_context=False):
    parser=argparse.ArgumentParser();parser.add_argument('--port',type=int,default=0)
    parser.add_argument('--current-db',help='Explicit read-only vault/snapshot path; no implicit database')
    parser.add_argument('--current-evidence',help='Optional immutable watcher evidence directory')
    parser.add_argument('--teammates-store',help='Opt-in local config writer; requires explicit --current-db and dedicated .ade path')
    parser.add_argument('--workspace-links-config',default=str(host.home()/'.cairn'/'workspace.json'),
                        help='Read-only shared workspace JSON config; defaults to ~/.cairn/workspace.json; no URL default')
    parser.add_argument('--context-bindings-config',default=str(host.home()/'.cairn'/'context-bindings.json'),
                        help='Explicit owner bindings for optional read-only context; no database fallback')
    parser.add_argument('--embed-parent',action='append',default=[],
                        help='Opt-in: loopback Cairn origin allowed to frame this view, e.g. http://127.0.0.1:7331 (repeatable)')
    parser.add_argument('--messaging-config',help='Explicit standalone local messaging binding')
    parser.add_argument('--review-outbox', metavar='CONFIG_SHA256', help='Read-only outbox startup for an exact config revision')
    parser.add_argument('--controlled-review', action='store_true')
    parser.add_argument('--harness-root', help='Explicit absolute Harness Library folder; omitted means OFF')
    args=parser.parse_args()
    if args.controlled_review and not args.review_outbox:
        parser.error('A controlled review requires an outbox revision')
    global CSP
    try:CSP=embed_csp(args.embed_parent)
    except ValueError as e:parser.error(str(e))
    if args.review_outbox is not None:
        if not args.messaging_config or not _lower_sha256(args.review_outbox):
            parser.error('--review-outbox needs --messaging-config and its SHA256')
        if any((args.teammates_store, args.current_db, args.current_evidence, args.harness_root)):
            parser.error('Outbox review does not support additional stores or sources')
        from outbox_review import run
        return run(args.messaging_config, args.review_outbox, args.port, CSP, controlled=args.controlled_review)
    if args.teammates_store and not args.current_db:parser.error('--teammates-store requires --current-db')
    # rc1e R1/R3: every fallible read-only admission runs BEFORE any live-capable object or thread exists: the
    # feed/capture binding, then the harness, feed, readiness, current and continuity loaders.
    binding=feed_binding(args.messaging_config)
    harness_shelf,workflow_example=pinned_harness(args.harness_root)
    store=TEAMMATE_MODULES['team_setup_store'].TeamSetupStore(args.current_db,args.teammates_store,harness_reader=harness_shelf) if args.teammates_store else None
    read=pinned_imports(binding)
    readiness=pinned_readiness(binding)
    pins=json.loads((HERE/'runtime-pins.json').read_bytes())
    source=(HERE/'current_lane.py').read_bytes()
    if hashlib.sha256(source).hexdigest()!=pins['current_loader_sha256']:raise ValueError('Current loader changed')
    module=types.ModuleType('_ade_current_loader');module.__file__=str(HERE/'current_lane.py')
    exec(compile(source,module.__file__,'exec'),module.__dict__)
    current_transcript=module.reader(args.current_db,args.current_evidence)
    source=(HERE/'continuity_lane.py').read_bytes()
    if hashlib.sha256(source).hexdigest()!=pins['continuity_loader_sha256']:raise ValueError('Continuity loader changed')
    module=types.ModuleType('_ade_continuity_loader');module.__file__=str(HERE/'continuity_lane.py')
    exec(compile(source,module.__file__,'exec'),module.__dict__)
    continuity_transcript=module.reader(args.current_db)
    server=ThreadingHTTPServer(('127.0.0.1',args.port),Handler)
    try:
        server.feed=FeedCache(read) if read is not None else FeedOff()
        server.messaging=None
        TEAMMATE_MODULES['teammate_routes'].configure(server,store)
        server.readiness=readiness or FeedOff().poll
        server.harness_shelf,server.workflow_example=harness_shelf,workflow_example
        server.current_transcript=current_transcript
        server.continuity_transcript=continuity_transcript
        server.current_slots=threading.BoundedSemaphore(2)
        if disable_context:
            server.context_adapter=UnavailableContext();server.context_app=None;server.context_slots=None;server.workspace_links={'garden_url':None}
            server.real_context_app=None;server.real_context_slots=threading.BoundedSemaphore(2)
        else:
            configure_context(server,args.workspace_links_config)
            configure_real_context(server,args.context_bindings_config,args.current_db)
        # rc1e R2: Messaging admits the exact post-recovery config it loaded (owner lock held) to this same binding
        # before any outbox write, capture, monitor, follower or dispatch; the dispatch thread starts only after that.
        if args.messaging_config:
            if runtime_factory is None:raise ADEStartupPolicyError('A trusted, reserved runtime factory is required.')
            server.messaging=runtime_factory(args.messaging_config,admission(binding,args.messaging_config))
    except BaseException:
        server.server_close();raise
    # No implicit dispatch. Runtime admission must be integrated before use.
    info={'url':f'http://127.0.0.1:{server.server_port}/','transcripts_read_only':True,'teammate_writes_enabled':store is not None,'polling':'only while process and visible browser run','embed_parents':list(dict.fromkeys(args.embed_parent))}
    try:
        if on_ready is not None:on_ready(server,info)
        print(json.dumps(info),flush=True)
        server.serve_forever()
    except KeyboardInterrupt:pass
    finally:
        server.server_close()
        if server.messaging:server.messaging.close()

if __name__=='__main__':main()
