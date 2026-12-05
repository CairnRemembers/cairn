"""Sealed Everyday child bootstrap and private parent protocol.

No import effects; no fixture fallback, environment override or public launch.
The command line selects the private parent channel or the approved operator's
one-shot watcher. The watcher cannot start a runtime or grant its own setup.
A later authorized installation must supply the complete seal/defaults/grant.
"""
from contextlib import contextmanager, nullcontext
import hashlib
import hmac
import json
import math
import os
from pathlib import Path
import re
import socket
import stat
import struct
import sys
import time
import types

HEX = re.compile(r'[0-9a-f]{64}')
BOOT = re.compile(r'[0-9a-f]{32}')
LIMIT = 131072
platform_api = globals().get('_ADE_PLATFORM')

class Held(ValueError):
    pass

def need(value, message):
    if not value:
        raise Held(message)

def canonical(value):
    return json.dumps(value,sort_keys=True,ensure_ascii=False,separators=(',',':'),allow_nan=False).encode()

def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()

def object_bytes(raw):
    def pairs(items):
        result={}
        for k,v in items:
            need(k not in result,'Duplicate protocol field.')
            result[k]=v
        return result
    def constant(_):
        raise Held('Invalid protocol number.')
    value=json.loads(raw.decode('utf-8'),object_pairs_hook=pairs,parse_constant=constant)
    need(type(value) is dict,'A protocol object is required.')
    return value

def plain(path):
    path=Path(path)
    need(path.is_absolute() and '..' not in path.parts,'An exact installed path is required.')
    for p in (path,*path.parents):
        info=p.lstat()
        need(not platform_api.is_link(info),
             'Application paths cannot contain links or junctions.')
    return path.resolve(strict=True)

def read_file(path,limit=1048576):
    path=plain(path)
    before=path.stat()
    need(stat.S_ISREG(before.st_mode),'A regular application file is required.')
    with path.open('rb') as stream:
        opened=os.fstat(stream.fileno()); raw=stream.read(limit+1); after=os.fstat(stream.fileno())
    key=lambda x:(x.st_dev,x.st_ino,x.st_size,x.st_mtime_ns)
    need(len(raw)<=limit and key(before)==key(opened)==key(after)==key(path.stat()),
         'Application file changed or exceeds its size bound.')
    return raw

def bootstrap_read(path, limit):
    """Read-only portable snapshot before any platform code is trusted.

    Junction checks follow using the verified backend, before effects. No bytes
    read here execute unless their expected hash is already pinned by Garden.
    """
    path = Path(path)
    need(path.is_absolute() and '..' not in path.parts, 'An exact installed path is required.')
    for item in (path, *path.parents):
        need(not stat.S_ISLNK(item.lstat().st_mode), 'Application paths cannot contain links or junctions.')
    before = path.stat()
    need(stat.S_ISREG(before.st_mode), 'A regular application file is required.')
    with path.open('rb') as stream:
        opened = os.fstat(stream.fileno()); raw = stream.read(limit + 1); after = os.fstat(stream.fileno())
    key = lambda info: (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)
    need(len(raw) <= limit and key(before) == key(opened) == key(after) == key(path.stat()),
         'Application file changed or exceeds its size bound.')
    return raw


def bootstrap_platform(root, expected):
    """Closed manifest -> verified facade bytes -> verified backend closure."""
    root = Path(root)
    need(isinstance(expected, str) and HEX.fullmatch(expected), 'A sealed manifest pin is required.')
    raw = bootstrap_read(root / 'INSTALL-MANIFEST.json', 262144)
    need(hashlib.sha256(raw).hexdigest() == expected, 'The installation manifest changed.')
    value = object_bytes(raw)
    need(set(value) == {'schema', 'files', 'python'} and value['schema'] == 'ade-install-manifest/1',
         'Unsupported installation manifest.')
    entries = value['files']
    need(type(entries) is dict and 1 <= len(entries) <= 254, 'Invalid installed inventory.')
    folded = set()
    for name, item in entries.items():
        need(type(name) is str, 'Invalid installed name.')
        p = Path(name)
        need(name and not p.anchor and '..' not in p.parts and ':' not in name
             and '\\' not in name and p.as_posix() == name and name.casefold() not in folded,
             'Invalid or colliding installed path.')
        need(type(item) is dict and set(item) == {'sha256', 'bytes'}
             and type(item['bytes']) is int and 0 <= item['bytes'] <= 1048576
             and isinstance(item['sha256'], str) and HEX.fullmatch(item['sha256']),
             'Invalid installed source descriptor.')
        folded.add(name.casefold())
    names = frozenset('preview/' + name + '.py' for name in (
        'platform_api', 'platform_windows', 'platform_process_windows', 'platform_posix', 'claude_watch_windows'))
    need(names <= entries.keys(), 'The sealed platform inventory is incomplete.')
    sources = {}
    for name in names:
        body = bootstrap_read(root / name, 1048576)
        need(len(body) == entries[name]['bytes'] and hashlib.sha256(body).hexdigest() == entries[name]['sha256'],
             'The platform closure changed.')
        sources[name] = body
    loader = types.ModuleType('_ade_platform_bootstrap')
    loader.__file__ = str(root / 'preview/platform_api.py')
    exec(compile(sources['preview/platform_api.py'], loader.__file__, 'exec'), loader.__dict__)
    api = loader.load_verified(root, sources, {name: entries[name] for name in names})
    # Revalidate every path with platform semantics after trust, before effects.
    api.plain(root)
    for name, body in {**sources, 'INSTALL-MANIFEST.json': raw}.items():
        api.plain(root / name)
        need(bootstrap_read(root / name, 1048576) == body, 'The platform bootstrap changed.')
    return api

def inventory(root, entries):
    """Snapshot only installed-relative entries. No historical source resolution."""
    root=plain(root)
    need(type(entries) is dict and 1<=len(entries)<=256,'Invalid installed inventory.')
    result={}; folded=set(); total=0
    for name,item in entries.items():
        need(type(name) is str,'Invalid installed name.')
        p=Path(name)
        need(name and not p.anchor and '..' not in p.parts and ':' not in name
             and '\\' not in name and p.as_posix()==name and name.casefold() not in folded,
             'Invalid or colliding installed path.')
        need(type(item) is dict and set(item)=={'sha256','bytes'}
             and type(item['bytes']) is int and 0<=item['bytes']<=1048576
             and isinstance(item['sha256'],str) and HEX.fullmatch(item['sha256']),
             'Invalid installed source descriptor.')
        raw=read_file(root/p)
        need(len(raw)==item['bytes'] and hashlib.sha256(raw).hexdigest()==item['sha256'],
             'The application files changed: '+name)
        folded.add(name.casefold()); result[name]=raw; total+=len(raw)
        need(total<=8<<20,'The installed closure exceeds its byte bound.')
    return result

class InstalledSeal:
    """Production-only seal, grounded in the pinned Garden integration.

    INSTALL-MANIFEST hashes the closed leaf/assembly/default/document inventory. FREEZE
    references that manifest; neither metadata file hashes itself. The later
    setup grant hashes all installed files, including both metadata files.
    There is no self-hash cycle. No manifest source-path or fixture field exists.
    """
    def __init__(self, root, expected, freeze_expected):
        global platform_api
        need(isinstance(expected,str) and HEX.fullmatch(expected),'A sealed manifest pin is required.')
        need(isinstance(freeze_expected,str) and HEX.fullmatch(freeze_expected),'An exact freeze pin is required.')
        need(Path(root)==Path(__file__).resolve().parent.parent,
             'Only the permanent installed application is supported.')
        api=bootstrap_platform(root,expected)
        platform_api=api
        self.platform=api
        root=plain(root)
        need(root==Path(__file__).resolve().parent.parent and
             root.parent==api.home()/'.cairn/ade/app',
             'Only the permanent installed application is supported.')
        self.root=root; self.data_root=root.parents[1]; self.sha256=expected
        raw=read_file(root/'INSTALL-MANIFEST.json',262144)
        need(hashlib.sha256(raw).hexdigest()==expected,'The installation manifest changed.')
        value=object_bytes(raw)
        need(set(value)=={'schema','files','python'} and value['schema']=='ade-install-manifest/1',
             'Unsupported installation manifest.')
        entries=value['files']
        need(type(entries) is dict and 1<=len(entries)<=254 and {
            'release.json','preview/release_root.py',
            'assembly-v1.json','preview/assembly.py','preview/everyday_entry.py',
            'preview/everyday_runtime.py','preview/everyday_admission.py','preview/everyday_consistency.py',
            'preview/store_adoption.py','preview/everyday_control.py','preview/serve.py','preview/messaging.py','preview/everyday_timing.py','preview/everyday.mjs',
            'garden_control.py','garden-control.mjs','default-config.json','README.txt'
        }<=entries.keys() and not {'INSTALL-MANIFEST.json','FREEZE-v1.json'}&entries.keys(),
             'The sealed installation inventory is incomplete.')
        need(api.pins.keys() <= entries.keys(), 'The sealed platform inventory is incomplete.')
        self.files=inventory(root,entries)
        need(all(hashlib.sha256(self.files[name]).hexdigest()==pin for name,pin in api.pins.items()),
             'The platform and installation pins differ.')
        py=value['python']
        need(type(py) is dict and set(py)=={'path','sha256'} and HEX.fullmatch(py.get('sha256','')),
             'The installed Python pin is missing.')
        self.python_pin=py['sha256']
        self.python=plain(py['path'])
        # Garden can use a different interpreter; only the child must use this one.
        need(hashlib.sha256(read_file(self.python,512<<20)).hexdigest()==py['sha256'],
             'The installed Python executable changed.')
        freeze=read_file(root/'FREEZE-v1.json',262144)
        need(hashlib.sha256(freeze).hexdigest()==freeze_expected,'The frozen review record changed.')
        record=object_bytes(freeze)
        need(record.get('schema')=='ade-everyday-freeze/1' and record.get('state')=='FROZEN'
             and record.get('install_manifest_sha256')==expected,'This installation is not frozen.')
        self.files.update({'INSTALL-MANIFEST.json':raw,'FREEZE-v1.json':freeze})
        self.package={name:hashlib.sha256(body).hexdigest() for name,body in self.files.items()}
        self.package_sha256=digest(self.package)
        self._modules={}
        self.assembly=None
        self.release=self.module('preview/release_root.py','_ade_release').Release(self.files['release.json'])
        self.release.require_root(root)
        need('version' not in record and record.get('release_descriptor_sha256')==self.release.sha256,
             'The freeze and release descriptor differ.')

    def recheck(self):
        if hasattr(self,'_hybrid_input'):
            need(read_file(self.data_root/'hybrid-setup.json',65536)==self._hybrid_input,
                 'The hybrid enrollment changed; restart and review approval.')
        if hasattr(self,'_operator_input'):
            need(read_file(self.data_root/'operator-setup.json',32768)==self._operator_input,
                 'The operator setup input changed; restart and review approval.')
        if hasattr(self,'_adoption_input'):
            need(read_file(self.data_root/'store-adoption-input.json',8192)==self._adoption_input,
                 'The store adoption input changed; restart and review approval.')
        if hasattr(self,'_reviewer_input'):
            need(read_file(self.data_root/'reviewer-setup.json',16384)==self._reviewer_input,
                 'The reviewer setup input changed; restart and review approval.')
        need(hashlib.sha256(read_file(self.python,512<<20)).hexdigest()==self.python_pin,
             'The installed Python executable changed.')
        for name,raw in self.files.items():
            need(read_file(self.root/name,262144 if name.endswith('.json') else 1048576)==raw,
                 'The application files changed: '+name)
        return self.sha256

    def module(self, relative, name):
        need(relative in self.files and relative.endswith('.py'),'Module outside installed closure.')
        if name in self._modules:
            return self._modules[name]
        module=types.ModuleType(name); module.__file__=str(self.root/relative)
        module._ADE_PLATFORM=self.platform
        exec(compile(self.files[relative],module.__file__,'exec'),module.__dict__)
        self._modules[name]=module
        return module

    def load_assembly(self, *, server=False):
        need(self.assembly is None,'An installed process cannot reload its assembly.')
        loader=self.module('preview/assembly.py','_ade_sealed_assembly')
        self.assembly=loader.Assembly(self.root/'assembly-v1.json',self.package['assembly-v1.json'],platform=self.platform)
        if server:
            return self.assembly.load_server()
        self.assembly.install()
        return self.assembly

    def slot_adoption_scope(self):
        """Offline installer authority; never grants, starts or recovers."""
        need(type(self) is InstalledSeal, 'A sealed installation is required.')
        self.recheck()
        if self.assembly is None:self.load_assembly()
        setup,bindings,grants=self.setup()
        need(setup.value['schema']=='ade-everyday-setup/3', 'Slot adoption requires setup/3.')
        need(bindings.recheck('store_adoption')==setup.sha256, 'Adoption setup changed.')
        return setup,grants.verify()

    def slot_adoption_preview(self):
        self.slot_adoption_scope()
        from m2c_adoption import preview
        return preview(self)

    def slot_adoption_apply(self, expected):
        self.slot_adoption_scope()
        from m2c_adoption import apply
        return apply(self,expected)

    def setup(self):
        """Bind sealed defaults/closure and the separately installed reviewer input.

        The current reviewer seat is selected at installation, outside the sealed
        package. Setup/grant bind its complete descriptor. All subsequent seal
        rechecks reject input drift. M2B's separate operator descriptor selects
        only the fixed operator through its distinct, protected admission path.
        """
        from everyday_admission import Setup, Bindings, Grants
        default=object_bytes(self.files['default-config.json'])
        need(set(default)=={'schema','setup'} and default['schema']=='ade-default-config/2',
             'The installed setup template is incomplete.')
        value=self.release.resolve_setup(default['setup'],self.root)
        need(type(value) is dict and 'package' not in value,'The setup template cannot contain recursive package pins.')
        need(type(value.get('garden')) is dict and set(value['garden'])=={'path'},
             'The setup template must not recursively pin the Garden patch.')
        # Garden embeds the seal/freeze pins. Its hash is bound by the separate
        # setup grant, derived after patching; it cannot be inside its own seal.
        need('reviewer' not in value,'Reviewer identity belongs in the separate setup input.')
        reviewer_raw=read_file(self.data_root/'reviewer-setup.json',16384)
        reviewer=object_bytes(reviewer_raw)
        need(set(reviewer)=={'schema','reviewer'} and reviewer['schema']=='ade-reviewer-input/1'
             and type(reviewer['reviewer']) is dict,'The reviewer setup input is incomplete.')
        if hasattr(self,'_reviewer_input'):
            need(reviewer_raw==self._reviewer_input,'The reviewer setup input changed.')
        need('store_adoptions' not in value,'Adoption pins belong in the separate setup input.')
        adoption_raw=read_file(self.data_root/'store-adoption-input.json',8192)
        adoption=object_bytes(adoption_raw)
        need(set(adoption)=={'schema','receipts'} and adoption['schema']=='ade-store-adoption-input/1',
             'The store adoption input is incomplete.')
        if hasattr(self,'_adoption_input'):
            need(adoption_raw==self._adoption_input,'The store adoption input changed.')
        operator_raw=None
        if value.get('schema') in ('ade-everyday-setup/2','ade-everyday-setup/3'):
            need('operator' not in value,'Operator identity belongs in the separate setup input.')
            operator_raw=read_file(self.data_root/'operator-setup.json',32768)
            operator_input=object_bytes(operator_raw)
            need(set(operator_input)=={'schema','operator'} and operator_input['schema']=='ade-operator-input/1',
                 'The operator setup input is incomplete.')
            if hasattr(self,'_operator_input'):
                need(operator_raw==self._operator_input,'The operator setup input changed.')
            value['operator']=operator_input['operator']
        garden=value['garden']['path']
        hybrid_raw=None
        if value.get('schema')=='ade-everyday-setup/3':
            need('hybrid' not in value,'Hybrid enrollment belongs in the separate setup input.')
            hybrid_raw=read_file(self.data_root/'hybrid-setup.json',65536)
            hybrid_input=object_bytes(hybrid_raw)
            need(set(hybrid_input)=={'schema','hybrid'} and hybrid_input['schema']=='ade-hybrid-input/1',
                 'The hybrid setup input is incomplete.')
            if hasattr(self,'_hybrid_input'):
                need(hybrid_raw==self._hybrid_input,'The hybrid enrollment changed.')
            value={**value,'hybrid':hybrid_input['hybrid']}
        value={**value,'reviewer':reviewer['reviewer'],'package':self.package,'store_adoptions':adoption['receipts'],
               'garden':{'path':garden,'sha256':hashlib.sha256(read_file(garden)).hexdigest()}}
        setup=Setup(value)
        need(Path(value['app_root'])==self.root and Path(value['data_root'])==self.data_root,
             'The setup paths changed.')
        need(Path(value['external']['python']['path'])==self.python,'The setup Python differs from the seal.')
        bindings=Bindings(setup)
        self._reviewer_input=reviewer_raw
        self._adoption_input=adoption_raw
        if operator_raw is not None:
            self._operator_input=operator_raw
        if hybrid_raw is not None:self._hybrid_input=hybrid_raw
        return setup,bindings,Grants(setup,bindings)

class Channel:
    """Bounded length-prefixed private channel. Deadlines are absolute monotonic."""
    def __init__(self, connection):
        self.connection=connection
        self.connection.set_inheritable(False)
    def _timeout(self,deadline):
        need(type(deadline) in (int,float) and math.isfinite(deadline),'Invalid channel deadline.')
        left=deadline-time.monotonic()
        need(left>0,'The parent channel deadline expired.')
        self.connection.settimeout(left)
    def send(self,value,deadline):
        raw=canonical(value); need(len(raw)<=LIMIT,'Parent frame exceeds its bound.')
        self._timeout(deadline)
        self.connection.sendall(struct.pack('!I',len(raw))+raw)
    def _exact(self,n,deadline):
        result=bytearray()
        while len(result)<n:
            self._timeout(deadline); chunk=self.connection.recv(n-len(result))
            need(chunk,'The owning dashboard channel closed.')
            result.extend(chunk)
        return bytes(result)
    def receive(self,deadline,*,empty_grace_deadline=None):
        if empty_grace_deadline is None:
            header=self._exact(4,deadline)
        else:
            need(type(empty_grace_deadline) in (int,float)
                 and math.isfinite(empty_grace_deadline)
                 and deadline<empty_grace_deadline<=deadline+1.2,
                 'Invalid empty health grace.')
            header=bytearray()
            grace=empty_grace_deadline
            while len(header)<4:
                self._timeout(deadline)
                try:
                    chunk=self.connection.recv(4-len(header))
                except TimeoutError:
                    # Only zero bytes of the whole frame may receive ONE grace.
                    # No second request is sent; partial frames always latch.
                    if header or grace is None:
                        raise
                    deadline,grace=grace,None
                    continue
                need(chunk,'The owning dashboard channel closed.')
                header.extend(chunk)
        size=struct.unpack('!I',header)[0]
        need(0<size<=LIMIT,'Invalid parent frame size.')
        return object_bytes(self._exact(size,deadline))
    def close(self):
        self.connection.close()

def deadline(value,maximum=40):
    need(type(value) in (int,float) and math.isfinite(value)
         and time.monotonic()<value<=time.monotonic()+maximum,'Invalid original parent deadline.')
    return value

def child_is_contained():
    try:platform_api.child_is_contained()
    except ValueError as exc:raise Held(str(exc)) from exc

def identity(message,kind,boot,package):
    need(message.get('kind')==kind and message.get('boot')==boot
         and message.get('package_sha256')==package,'Parent protocol identity changed.')

def prepare_runtime(seal, request, control):
    """Practice branches before admission, Messaging or ordinary preparation."""
    mode=request['mode']; boot=request['boot']
    if mode=='practice':
        server=seal.load_assembly(server=True)
        from everyday_runtime import PracticeRuntime
        runtime=PracticeRuntime(server.EverydayHTTPServer,control.RequestBoundary,
                                boot=boot,package_sha256=seal.package_sha256)
        return runtime, runtime.prepare(), lambda:seal.recheck()
    if mode=='recovery':
        seal.load_assembly()
    else:
        server=seal.load_assembly(server=True)
    setup,bindings,grants=seal.setup()
    need(request.get('setup_sha256')==setup.sha256 and request.get('grant_sha256')==grants.verify(),
         'The approved setup differs from the parent reservation.')
    def guard(effect='start'):
        seal.recheck()
        def check():
            bindings.recheck(effect)
            need(grants.verify()==request['grant_sha256'],'The setup grant changed.')
            from live_prefix import current
            current().checks.append(lambda: getattr(guard,'fence_check',lambda effect:None)(effect))
        return bindings.prove(check)
    guard()
    from everyday_consistency import read_json, digest as record_digest
    if mode=='recovery':
        from everyday_consistency import recover_hot_journal
        preview=request['preview']
        need(preview.get('setup_sha256')==setup.sha256
             and preview.get('grant_sha256')==request['grant_sha256']
             and preview.get('revision')==request['preview_revision'],'Recovery preview identity changed.')
        return None, {'schema':'ade-recovery-child-ready/1','boot':boot,
                       'package_sha256':seal.package_sha256,'dispatch_enabled':False}, guard
    start=read_json(seal.data_root/'sessions'/boot/'start.json')
    need(start.get('boot')==boot and start.get('setup_sha256')==setup.sha256
         and start.get('grant_sha256')==request['grant_sha256']
         and start.get('preview_revision')==request['preview_revision']
         and start.get('generation')==request['generation']
         and record_digest(start)==request['reservation_sha256'],'Start reservation changed.')
    from everyday_control import Lifecycle
    from everyday_runtime import Runtime
    from messaging import Messaging
    from platform_api import EffectFence
    lifecycle=Lifecycle(guard,fence=EffectFence(seal.data_root,boot))
    guard.fence_check=lifecycle.check_fence
    lifecycle.boot_id=boot; lifecycle.setup_sha256=setup.sha256
    lifecycle.store_adoption=setup.adoption_context()
    def admit(config):
        guard('startup')
        expected=read_json(setup.value['config']['path'])
        need(config==expected,'The loaded message configuration changed.')
        return config
    app=Messaging(setup.value['config']['path'],admit=admit,
                  maintenance_admit=lifecycle.admit,maintenance_guard=guard,
                  maintenance_boot=boot,everyday=lifecycle)
    app.garden_origin=setup.value['garden_origin']
    if setup.value['schema']=='ade-everyday-setup/2':
        from m2b_admission import capture_config
        from claude_capture_receipt import Reader
        app.claude_capture_reader=Reader(capture_config(setup.value))
        app.claude_transport=watch_transport(seal,setup,boot,guard)
    try:
        http=server.everyday_server(app,setup.value['garden_origin'],control.RequestBoundary)
        if setup.value['schema']=='ade-everyday-setup/3':
            from m2c_bootstrap import construct
            construct(seal,setup,app,http,guard)
    except BaseException:
        # A constructor failure is never a clean receipt; parent kills containment.
        raise
    runtime=Runtime(app,http)
    return runtime,runtime.prepare(),lambda:guard('start')


def practice_fence(seal):
    """Irreversible child-only capability reduction before practice imports.

    Practice may read sealed application/installed Python files. It cannot open
    SQLite, write any file, read the permanent outbox/vault/native profile,
    connect an outbound socket or create an external process. The parent channel
    is already connected. Parent-owned practice receipts are outside this child.
    This is defense in depth; sealed code still selects the separate runtime.
    """
    roots=(plain(seal.root),plain(sys.base_prefix))
    denied={'sqlite3.connect','subprocess.Popen','os.system','os.exec','os.spawn',
            'os.posix_spawn','os.startfile','socket.connect','socket.connect_ex',
            'ctypes.dlopen','ctypes.dlsym',
            'os.remove','os.rmdir','os.rename','os.mkdir','os.link','os.symlink',
            'os.truncate','os.chmod','os.chown','os.utime'}
    write_flags=os.O_WRONLY|os.O_RDWR|os.O_CREAT|os.O_TRUNC|os.O_APPEND
    def audit(event,args):
        if event in denied:
            raise Held('Practice refuses an external or persistent effect.')
        if event=='open':
            path,mode,flags=args
            need(isinstance(path,(str,bytes,os.PathLike)),'Practice refuses a raw file handle.')
            need(not (isinstance(mode,str) and any(c in mode for c in 'wax+'))
                 and not (type(flags) is int and flags&write_flags),'Practice refuses file writes.')
            target=Path(os.fsdecode(path)).resolve()
            need(any(target==root or target.is_relative_to(root) for root in roots),
                 'Practice refuses data outside the sealed application and Python runtime.')
    sys.addaudithook(audit)

def child_session(seal,channel,request,control):
    """Private protocol state machine. STOP carries the parent's original budget."""
    required={'kind','mode','boot','package_sha256','manifest_sha256','startup_deadline'}
    need(required<=request.keys() and request['kind']=='PREPARE'
         and request['mode'] in ('normal','practice','recovery')
         and BOOT.fullmatch(request.get('boot',''))
         and request['package_sha256']==seal.package_sha256
         and request['manifest_sha256']==seal.sha256,'Invalid parent preparation.')
    boot=request['boot']; mode=request['mode']; package=seal.package_sha256
    startup=deadline(request['startup_deadline'],40)
    if mode=='practice':
        need(set(request)==required,'Practice must not receive config, grant or recipient fields.')
        practice_fence(seal)
    else:
        extra={'setup_sha256','grant_sha256','preview_revision','generation'}
        extra|={'preview'} if mode=='recovery' else {'reservation_sha256'}
        need(set(request)==required|extra,'Invalid everyday parent preparation.')
    runtime=None; completed=False
    try:
        runtime,ready,recheck=prepare_runtime(seal,request,control)
        need(time.monotonic()<startup,'Preparation exceeded the parent deadline.')
        channel.send({'kind':'READY','boot':boot,'package_sha256':package,'result':ready},startup)
        activate=channel.receive(startup)
        identity(activate,'ACTIVATE',boot,package)
        need(set(activate)=={'kind','boot','package_sha256'},'Invalid activation frame.')
        recheck()
        if mode=='recovery':
            from everyday_consistency import recover_hot_journal
            result=recover_hot_journal(seal.data_root,request['preview'],guard=recheck_recovery(recheck),
                adoption=seal.setup()[0].adoption_context())
            channel.send({'kind':'RESULT','boot':boot,'package_sha256':package,'result':result},startup)
            completed=True
            return 0
        runtime.start()
        channel.send({'kind':'RUNNING','boot':boot,'package_sha256':package},startup)
        # A timeout is only a read heartbeat, never a session lifetime limit.
        # Use select so a partial STOP frame cannot reset its receive deadline.
        import select
        while True:
            readable,_,_=select.select([channel.connection],[],[],.25)
            if readable:
                stop=channel.receive(time.monotonic()+5)
                if stop.get('kind') == 'HEALTH' and mode == 'normal':
                    identity(stop,'HEALTH',boot,package)
                    need(set(stop)=={'kind','boot','package_sha256','nonce'}
                         and type(stop.get('nonce')) is str and BOOT.fullmatch(stop['nonce']),
                         'Invalid health frame.')
                    channel.send({'kind':'HEALTH','boot':boot,'package_sha256':package,
                                  'nonce':stop['nonce'],'health':runtime.health()},time.monotonic()+.75)
                    continue
                identity(stop,'STOP',boot,package)
                need(set(stop)=={'kind','boot','package_sha256','deadline'},'Invalid Stop frame.')
                end=deadline(stop['deadline'])
                result=runtime.close(deadline=end)
                channel.send({'kind':'RESULT','boot':boot,'package_sha256':package,'result':result},end)
                completed=True
                return 0 if result.get('local_clean') is True else 3
            if runtime.stopping.is_set():
                raise Held('The child runtime stopped unexpectedly.')
    finally:
        # On parent protocol loss the Job/parent remains the outer bound.
        if not completed and runtime is not None:
            try:runtime.close(deadline=time.monotonic()+1)
            except Exception:pass
        if runtime is not None:
            transport=getattr(runtime.app,'claude_transport',None) if hasattr(runtime,'app') else None
            if transport is not None:transport.fence.close()
            hybrid=getattr(runtime.app,'hybrid',None) if hasattr(runtime,'app') else None
            if hybrid is not None and hasattr(hybrid,'helpers'):hybrid.helpers.close()
            fence=getattr(getattr(runtime,'lifecycle',None),'fence',None)
            if fence is not None:fence.close()

def recheck_recovery(check):
    return lambda effect:check()

def main(argv=None):
    args=list(sys.argv[1:] if argv is None else argv)
    if args and args[0] in ('--claude-watch','--slot-watch'):
        return watch_main(args)
    need(len(args)==5 and args[0]=='--parent','Only the private parent channel is supported.')
    port=int(args[1]); token=args[2]; pin=args[3]; freeze_pin=args[4]
    need(1024<=port<=65535 and HEX.fullmatch(token) and HEX.fullmatch(pin) and HEX.fullmatch(freeze_pin),'Invalid parent channel parameters.')
    need(sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode,
         'The installed isolated Python flags are required.')
    root=Path(__file__).resolve().parents[1]
    seal=InstalledSeal(root,pin,freeze_pin)
    child_is_contained()
    need(plain(sys.executable)==seal.python,'The child Python runtime changed.')
    need(read_file(Path(__file__))==seal.files['preview/everyday_entry.py'],'The running child source changed.')
    control=seal.module('garden_control.py','_ade_child_control')
    connection=socket.create_connection(('127.0.0.1',port),timeout=5)
    channel=Channel(connection)
    try:
        channel.send({'kind':'HELLO','token':token,'pid':os.getpid(),'manifest_sha256':pin},time.monotonic()+5)
        request=channel.receive(time.monotonic()+5)
        return child_session(seal,channel,request,control)
    finally:
        channel.close()


def watch_command(seal,setup,boot):
    """One exact argv vector shared by the runtime and operator brief.

    POSIX spelling supports the native Bash tool; OS process verification
    normalizes only argv[0], exactly as claude_watch_windows.process does.
    This function creates no process and exposes no configuration override.
    """
    need(setup.value['schema']=='ade-everyday-setup/2' and isinstance(boot,str) and BOOT.fullmatch(boot),
         'The operator needs an approved M2B boot.')
    return [seal.python.as_posix(),'-X','utf8','-I','-B','-S',
            (seal.root/'preview/everyday_entry.py').as_posix(),'--claude-watch',boot,
            setup.sha256,seal.sha256,seal.package['FREEZE-v1.json']]


def watch_transport(seal,setup,boot,guard):
    from claude_watch import scope
    from claude_watch_io import Transport
    from platform_api import token
    command=watch_command(seal,setup,boot)
    command[0]=platform_api.normalize_path(seal.python)
    binding=setup.value['operator']['binding']
    expected=scope(setup.sha256,boot,binding,seal.package['preview/everyday_entry.py'])
    return Transport(seal.data_root,binding,expected,guard=guard,helper_image=seal.python,
                     helper_command_sha256=token(command))


def watch_brief(seal,setup,boot):
    """Pinned operator instructions, produced later for its exact admitted boot."""
    from claude_watch import arm_prompt
    return arm_prompt(setup.value['operator']['binding'],watch_command(seal,setup,boot))


def watch_main(args):
    """No parent launch, activation, recovery, writer import or grant issuance."""
    slot_watch=bool(args and args[0]=='--slot-watch')
    need((len(args)==7 if slot_watch else len(args)==5 and args[0]=='--claude-watch')
         and BOOT.fullmatch(args[1]) and all(HEX.fullmatch(v) for v in args[2:5]),
         'Invalid one-shot watcher parameters.')
    if slot_watch:
        need(re.fullmatch('[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}',args[5])
             and HEX.fullmatch(args[6]),'Invalid linked binding pin.')
    need(sys.flags.isolated and sys.flags.no_site and sys.dont_write_bytecode and sys.flags.utf8_mode,
         'The installed isolated UTF-8 Python flags are required.')
    _,boot,setup_pin,manifest_pin,freeze_pin=args[:5]
    seal=InstalledSeal(Path(__file__).resolve().parents[1],manifest_pin,freeze_pin)
    need(plain(sys.executable)==seal.python and read_file(Path(__file__))==seal.files['preview/everyday_entry.py'],
         'The running watcher source or Python changed.')
    seal.load_assembly()
    setup,bindings,grants=seal.setup()
    need(setup.sha256==setup_pin and setup.value['schema']==('ade-everyday-setup/3' if slot_watch else 'ade-everyday-setup/2'),
         'The operator setup changed.')
    if slot_watch:
        from m2c_catalog import NativeCatalog
        from m2c_config_store import HybridTeamSetupStore
        from m2c_admission import digest
        catalog=NativeCatalog(setup,lambda _:None)
        config=HybridTeamSetupStore(seal.data_root,catalog=catalog)
        providers={s['provider'] for s in config.read()['slots'] if s['mode']=='link_existing' and s['binding_id']==args[5]}
        need(len(providers)==1 and providers<={'claude','gemini'},'The linked helper provider is not enrolled.')
        binding=catalog.binding(args[5],providers.pop())
        need(digest(binding)==args[6],'The linked helper binding changed.')
    start_path=seal.data_root/'sessions'/boot/'start.json'
    start_raw=read_file(start_path,8192);start=object_bytes(start_raw)
    grant=start.get('grant_sha256')
    need(isinstance(grant,str) and HEX.fullmatch(grant),'The operator grant is incomplete.')
    need(start.get('schema')=='ade-everyday-start/1' and start.get('boot')==boot
         and start.get('setup_sha256')==setup_pin and start.get('grant_sha256')==grant,
         'The operator boot was not reserved for this setup.')
    def guard():
        seal.recheck()
        def check():
            bindings.recheck('claude_watch')
            need(grants.verify()==grant and read_file(start_path,8192)==start_raw,
                 'The operator grant or boot changed.')
            if slot_watch:
                need(catalog.verify_binding(binding) and any(s['mode']=='link_existing'
                     and s['provider']==binding['provider'] and s['binding_id']==args[5] for s in config.read()['slots']),
                     'The linked helper is no longer enrolled in a slot.')
            from live_prefix import current
            current().checks.append(transport._running)
        return bindings.prove(check)
    if slot_watch:
        from m2c_watch import transport as slot_transport
        transport=slot_transport(seal,setup,boot,binding,guard)
    else:transport=watch_transport(seal,setup,boot,guard)
    def emit(frame):
        # Exactly one UTF-8 frame, without newline translation or extra stdout.
        raw=frame.encode('utf-8')
        need(sys.stdout.buffer.write(raw)==len(raw),'The operator frame output was incomplete.')
        sys.stdout.buffer.flush()
    try:
        # The live control, Stop event, runtime identity, exact helper process
        # and singleton are checked inside one_shot/gate before journal/output.
        result=transport.one_shot(emit=emit)
        return 0 if result.get('state')=='EMITTED_AWAITING_NATIVE_PROOF' else 3
    finally:
        transport.fence.close()


def ParentOwner(root):
    try:return platform_api.ParentOwner(root)
    except ValueError as exc:raise Held(str(exc)) from exc

def append_record(root,relative,value):
    """Small immutable control evidence. No config/database/capture import."""
    root=plain(root); p=root/relative
    need(not Path(relative).is_absolute() and '..' not in Path(relative).parts
         and p.is_relative_to(root),'Invalid control receipt destination.')
    for parent in reversed(p.parents):
        if parent==root or parent.is_relative_to(root):
            if not parent.exists():parent.mkdir()
            plain(parent)
    if p.exists():raise Held('A unique control receipt already exists.')
    raw=canonical(value); need(len(raw)<=LIMIT,'Control receipt exceeds its bound.')
    with p.open('xb') as stream:
        need(stream.write(raw)==len(raw),'Incomplete control receipt write.')
        stream.flush(); os.fsync(stream.fileno())
    return hashlib.sha256(raw).hexdigest()

def free_port():
    """Point-in-time exclusive bind proof. Never connects to or kills a listener."""
    probe=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
    try:
        if hasattr(socket,'SO_EXCLUSIVEADDRUSE'):
            probe.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
        probe.bind(('127.0.0.1',56306))
        return True
    except OSError:
        return False
    finally:
        probe.close()

def storage_usage(root, app_root, *, seconds=.05, max_entries=4096):
    """Passive bounded metadata count; never follows links or opens data files."""
    root=plain(root); app_root=Path(app_root)
    end=time.monotonic()+seconds; count=total=0; complete=True; stack=[root]
    while stack:
        directory=stack.pop()
        try:
            with os.scandir(directory) as entries:
                for entry in entries:
                    if count>=max_entries or time.monotonic()>=end:
                        return {'bytes':total,'entries':count,'complete':False}
                    count+=1
                    path=Path(entry.path)
                    # All installed app versions are separate from permanent data.
                    if path==root/'app':continue
                    info=entry.stat(follow_symlinks=False)
                    if platform_api.is_link(info):
                        complete=False;continue
                    if stat.S_ISDIR(info.st_mode):stack.append(path)
                    elif stat.S_ISREG(info.st_mode):total+=info.st_size
        except OSError:complete=False
    return {'bytes':total,'entries':count,'complete':complete}

class InstalledBackend:
    """Trusted parent backend. practice is an install-tool choice, never HTTP.

    Construction validates the installation and reserves a named owner object;
    it never launches, opens an outbox, recovers, issues approval or dispatches.
    Parent status never performs effects. All operational evidence is retained.
    """
    def __init__(self,seal,control,*,practice=False):
        import threading
        need(type(seal) is InstalledSeal and type(practice) is bool,'A sealed parent is required.')
        self.seal,self.control,self.practice=seal,control,practice
        self.owner_handle=ParentOwner(seal.data_root)
        self.lock=threading.RLock()
        self.child=self.channel=None
        self.boot=self.preview_value=self.request=None
        self.phase='STOPPED'; self.terminal=None; self.stop_deadline=None
        self.ready=None; self.startup_deadline=None; self._setup=None
        self.stop_written=False
        self.health=None; self.health_channel_failed=False
        self._fence=None

    @contextmanager
    def _disable_effects(self):
        # Parent order: owner lock -> OS gate. Child/helper guards never acquire
        # the parent lock. No channel receive or child drain retains this gate.
        fence=getattr(self,'_fence',None)
        with fence.held() if fence is not None else nullcontext():
            if fence is not None:fence.stop()
            yield

    def owner(self):
        from contextlib import contextmanager
        @contextmanager
        def locked():
            with self.lock:
                need(self.owner_handle.handle,'The dashboard owner has stopped.')
                yield
        return locked()

    def guard(self):
        self.seal.recheck()
        if self.practice:return self.seal.package_sha256
        if self._setup is None:
            self.seal.load_assembly()
            self._setup,self.bindings,self.grants=self.seal.setup()
        self.grant=self.grants.verify()
        return self._setup.sha256

    def preview(self,generation):
        self.guard()
        if self.practice:
            result={'schema':'ade-practice-preview/1','state':'FIRST_RUN','mode':'practice',
                'dashboard_generation':generation,'package_sha256':self.seal.package_sha256,
                'dispatch_allowed':False,'message_store_opened':False,
                'detail':'Practice Start/Stop sends nothing and does not open the message store.'}
            result['revision']=digest(result)
            return result
        from everyday_consistency import start_preview,read_json
        config=read_json(self._setup.value['config']['path'])
        m2b='operator' in self._setup.value
        value=start_preview(self.seal.data_root,setup_sha256=self._setup.sha256,
            grant_sha256=self.grant,generation=generation,binding=config['members']['codex'],
            adoption=self._setup.adoption_context(),bindings=config['members'] if m2b else None)
        recipient=self._setup.value['recipient']
        value['target']={'native_id':recipient['native_id'],'account':recipient['account']}
        if m2b:
            operator=self._setup.value['operator']['binding']
            value['targets']={'codex':value['target'],
                'claude':{key:operator[key] for key in ('native_id','account')}}
        else:
            value['targets']={'codex':value['target']}
        # Guard above verifies the complete current sealed setup and unrevoked
        # grant. A CLEAN local stop alone says nothing about native queues.
        previous_matches=False
        tip=value.get('boot_index',{}).get('tip')
        if tip:
            start=read_json(self.seal.data_root/'sessions'/tip/'start.json')
            previous_matches=(start.get('setup_sha256')==self._setup.sha256
                              and start.get('grant_sha256')==self.grant)
        idle_reader=getattr(self.bindings,'quick_start_idle',None)
        native_idle=idle_reader() if callable(idle_reader) else {}
        value['quick_start_checks']={'pins_current':True,'previous_matches':previous_matches,
            'no_child':self.child is None,'no_transfer':False,'native_idle':native_idle}
        # Until the admitted binding exposes independent transfer evidence,
        # review remains required. Never infer it from an empty message queue.
        transfer_reader=getattr(self.bindings,'quick_start_no_transfer',None)
        if callable(transfer_reader):
            value['quick_start_checks']['no_transfer']=transfer_reader() is True
        value['revision']=digest({k:v for k,v in value.items() if k!='revision'})
        return value

    def _recheck_preview(self,preview):
        need(type(preview) is dict and preview==self.preview(preview.get('dashboard_generation')),
             'The queue or setup changed; review it again.')
        need(self.child is None,'Another workspace is already running.')
        need(free_port(),'Another workspace is already using the ADE port.')

    def _base_request(self,mode,boot):
        return {'kind':'PREPARE','mode':mode,'boot':boot,
            'manifest_sha256':self.seal.sha256,'package_sha256':self.seal.package_sha256,
            'startup_deadline':self.startup_deadline}

    def _request_identity(self,mode,boot,preview):
        value=self._base_request(mode,boot)
        if mode!='practice':
            value.update(setup_sha256=self._setup.sha256,grant_sha256=self.grant,
                preview_revision=preview['revision'],generation=preview['dashboard_generation'])
        return value

    def _new_boot(self,preview,mode):
        import uuid
        self.boot=uuid.uuid4().hex; self.preview_value=preview
        previous=getattr(self,'_fence',None)
        if previous is not None:previous.close()
        self._fence=None
        if mode=='normal':
            from platform_api import EffectFence
            self._fence=EffectFence(self.seal.data_root,self.boot)
            with self._fence.held():self._fence.check()
        self.phase='STARTING' if mode!='recovery' else 'RECOVERING'
        self.terminal=None; self.stop_deadline=None; self.stop_written=False; self.ready=None; self.request=None
        self.health=None; self.health_channel_failed=False
        self.startup_deadline=time.monotonic()+40
        request=self._request_identity(mode,self.boot,preview)
        if mode=='normal':
            from everyday_consistency import BootHistory
            reservation=BootHistory(self.seal.data_root).reserve(
                expected_revision=preview['boot_index']['revision'],setup_sha256=self._setup.sha256,
                grant_sha256=self.grant,preview_revision=preview['revision'],
                generation=preview['dashboard_generation'],boot=self.boot)
            request['reservation_sha256']=digest(reservation)
        else:
            # Separate receipts avoid a fake everyday boot with a missing outbox.
            reservation={'schema':'ade-'+mode+'-parent-start/1','boot':self.boot,
                'package_sha256':self.seal.package_sha256,'manifest_sha256':self.seal.sha256,
                'preview_revision':preview['revision'],'generation':preview['dashboard_generation'],
                'mode':mode,'at':time.time(),'dispatch_allowed':False}
            append_record(self.seal.data_root,'receipts/'+self.boot+'-'+mode+'-start.json',reservation)
            if mode=='recovery':request['preview']=preview
        self.request=request
        return request

    def _launch(self,request):
        import secrets
        listener=socket.socket(socket.AF_INET,socket.SOCK_STREAM)
        listener.set_inheritable(False)
        try:
            listener.setsockopt(socket.SOL_SOCKET,socket.SO_EXCLUSIVEADDRUSE,1)
            listener.bind(('127.0.0.1',0)); listener.listen(1)
            token=secrets.token_hex(32)
            argv=[str(self.seal.python),'-I','-B','-S',str(self.seal.root/'preview/everyday_entry.py'),
                  '--parent',str(listener.getsockname()[1]),token,self.seal.sha256,self.seal.package['FREEZE-v1.json']]
            self.guard()
            self.child=self.control.ContainedProcess(argv,str(self.seal.root))
            listener.settimeout(max(.001,self.startup_deadline-time.monotonic()))
            conn,peer=listener.accept()
            need(peer[0]=='127.0.0.1','Invalid private channel peer.')
            self.channel=Channel(conn)
            hello=self.channel.receive(self.startup_deadline)
            need(set(hello)=={'kind','token','pid','manifest_sha256'}
                 and hello['kind']=='HELLO' and type(hello['token']) is str
                 and hmac.compare_digest(hello['token'],token)
                 and hello['pid']==self.child.pid and hello['manifest_sha256']==self.seal.sha256,
                 'The contained child handshake did not match.')
            need(self.child.wait(0) is None,'The child exited before preparation.')
            self.channel.send(request,self.startup_deadline)
            ready=self.channel.receive(self.startup_deadline)
            identity(ready,'READY',self.boot,self.seal.package_sha256)
            need(set(ready)=={'kind','boot','package_sha256','result'},'Invalid readiness frame.')
            result=ready['result']; mode=request['mode']
            need(type(result) is dict and result.get('schema')=='ade-'+('everyday' if mode=='normal' else mode)+'-child-ready/1'
                 and result.get('boot')==self.boot and result.get('dispatch_enabled') is False,
                 'The child is not safely prepared.')
            if mode=='normal':
                need(result.get('setup_sha256')==self._setup.sha256,'The prepared child setup changed.')
            else:
                need(result.get('package_sha256')==self.seal.package_sha256,'The prepared child package changed.')
            if mode=='practice':
                need(result.get('message_store_opened') is False and result.get('capture_enabled') is False,
                     'Practice acquired a messaging capability.')
            self.ready=result
            self.guard()
            need(self.child.wait(0) is None,'The prepared child exited.')
            self.channel.send({'kind':'ACTIVATE','boot':self.boot,
                               'package_sha256':self.seal.package_sha256},self.startup_deadline)
            if mode!='recovery':
                running=self.channel.receive(self.startup_deadline)
                identity(running,'RUNNING',self.boot,self.seal.package_sha256)
                need(set(running)=={'kind','boot','package_sha256'} and self.child.wait(0) is None,
                     'The child did not confirm activation.')
                fence=getattr(self,'_fence',None)
                with fence.held() if fence is not None else nullcontext():
                    if fence is not None:fence.check()
                    self.phase='RUNNING'
        finally:
            listener.close()

    def start(self,preview):
        with self.lock:
            self._recheck_preview(preview)
            need(preview['state'] in ('FIRST_RUN','INSPECTED'),'Explicit recovery is required first.')
            request=self._new_boot(preview,'practice' if self.practice else 'normal')
            try:
                self._launch(request)
                return self.boot
            except BaseException:
                self._finish_failure('START_FAILED',self.startup_deadline)
                raise

    def recover(self,preview):
        with self.lock:
            need(not self.practice and preview.get('state')=='RECOVERY_REQUIRED',
                 'Recovery requires its own confirmed preview.')
            self._recheck_preview(preview)
            request=self._new_boot(preview,'recovery')
            try:
                self._launch(request)
                envelope=self.channel.receive(self.startup_deadline)
                identity(envelope,'RESULT',self.boot,self.seal.package_sha256)
                result=envelope.get('result',{})
                need(result.get('schema')=='ade-recovery-result/1'
                     and result.get('state')=='RECOVERED_REVIEW_REQUIRED'
                     and result.get('new_confirmation_required') is True
                     and result.get('dispatch_allowed') is False
                     and result.get('parent_exit_proven') is False,
                     'Recovery result needs inspection.')
                code=self.child.wait(max(0,min(40,self.startup_deadline-time.monotonic())))
                need(code==0 and time.monotonic()<self.startup_deadline,'Recovery child exit was not proved.')
                self.child.close(deadline=self.startup_deadline); self.child=None
                self.channel.close(); self.channel=None
                # File/schema reinspection happens only after the original handle exited.
                self.guard()
                fresh=self.preview(preview['dashboard_generation'])
                need(fresh['state']=='INSPECTED','Recovery requires further attention.')
                receipt={'schema':'ade-recovery-parent-result/1','boot':self.boot,
                    'state':'RECOVERED_REVIEW_REQUIRED','child_exited':True,'exit_code':code,
                    'package_sha256':self.seal.package_sha256,'result':result,
                    'fresh_preview_revision':fresh['revision'],'new_confirmation_required':True,
                    'dispatch_allowed':False,'at':time.time()}
                append_record(self.seal.data_root,'receipts/'+self.boot+'-recovery-result.json',receipt)
                self.phase='STOPPED'; self.terminal=receipt
                return receipt
            except BaseException:
                self._finish_failure('RECOVERY_FAILED',self.startup_deadline)
                raise

    def _read_health(self):
        # Serialized with Start/Stop. This read asks only for child memory; no
        # DB/config/recovery/publication/dispatch and no competing channel reader.
        import secrets
        nonce=secrets.token_hex(16); start=time.monotonic(); end=start+.8
        # Construct against the same bound receive validates. The two floating
        # additions can differ by one ULP at a power-of-two boundary; min also
        # preserves the original two-second total cap without an epsilon.
        grace=min(start+2.0,end+1.2)
        need(math.isfinite(end) and end<grace<=end+1.2,
             'Invalid empty health grace.')  # validate before sending HEALTH
        need(not self.health_channel_failed and self.channel is not None,'Health channel unavailable.')
        self.channel.send({'kind':'HEALTH','boot':self.boot,
                           'package_sha256':self.seal.package_sha256,'nonce':nonce},end)
        reply=self.channel.receive(end,empty_grace_deadline=grace)
        identity(reply,'HEALTH',self.boot,self.seal.package_sha256)
        need(set(reply)=={'kind','boot','package_sha256','nonce','health'} and reply['nonce']==nonce,
             'Health frame identity differs.')
        value=reply['health']
        need(type(value) is dict and set(value)<={'schema','boot','state','phase','detail','sqlite_errorcode','sqlite_errorname'}
             and value.get('schema')=='ade-everyday-health/1' and value.get('boot')==self.boot
             and value.get('state') in ('RUNNING','UNCLEAN') and type(value.get('detail')) is str
             and len(value['detail'])<=240,'Invalid memory health.')
        self.health=value
        if value['state']!='RUNNING':
            with self._disable_effects():self.phase='UNCLEAN'

    def status(self):
        with self.lock:
            return self._status()

    def _status(self):
        # Memory health only. No SQLite, admission, recovery or restart.
        if not self.practice and self.phase=='RUNNING':
            try:
                need(self.child is not None and self.child.wait(0) is None,'Child exited.')
                self._read_health()
            except Exception:
                # A partial frame cannot be retried or mistaken for Stop's result.
                self.health_channel_failed=True
                with self._disable_effects():self.phase='UNCLEAN'
                self.health={'schema':'ade-everyday-health/1','boot':self.boot,'state':'UNCLEAN',
                             'phase':'UNKNOWN','detail':'Paused: workspace health is unavailable. Stop, then Review Start to inspect.'}
        state=self.phase
        if self.child is not None:
            try:
                if self.child.wait(0) is not None and state in ('RUNNING','STARTING','RECOVERING'):
                    state='UNCLEAN'
            except Exception:
                state='UNCLEAN'
        if state=='UNCLEAN' and self.phase!='UNCLEAN':
            with self._disable_effects():self.phase='UNCLEAN'
        value={'state':state,'boot':self.boot,'mode':'practice' if self.practice else 'normal',
               'package_sha256':self.seal.package_sha256,'release':self.seal.release.version,
               'terminal':self.terminal,'health':self.health}
        if not self.practice:
            cached=getattr(self,'_storage_cache',None)
            if cached is None or time.monotonic()-cached[0]>=10:
                try:
                    data=storage_usage(self.seal.data_root,self.seal.root)
                    self._storage_cache=(time.monotonic(),{'app_bytes':sum(map(len,self.seal.files.values())),
                                                        'data':data})
                except (OSError,Held):self._storage_cache=(time.monotonic(),None)
            value['storage']=self._storage_cache[1]
        return value

    def _terminal_path(self):
        mode=self.request['mode']
        return ('sessions/'+self.boot+'/shutdown.json' if mode=='normal'
                else 'receipts/'+self.boot+'-'+mode+'-result.json')

    def _dispose(self,end):
        exited=False; forced=False; code=None
        if self.child is not None:
            try:
                code=self.child.wait(max(0,min(40,end-time.monotonic())))
                exited=code is not None
            except Exception:pass
            forced=not exited
            try:
                self.child.close(deadline=end)
                # close may prove exit after killing, but that never earns CLEAN.
                exited=True; self.child=None
            except Exception:pass  # Retain original handle for zero-wait cleanup.
        if self.channel is not None:
            self.channel.close(); self.channel=None
        return exited,forced,code

    def _record_terminal(self,*,result,exited,forced,code,reason,end):
        with self._disable_effects():
            return self._write_terminal(result=result,exited=exited,forced=forced,code=code,reason=reason,end=end)

    def _write_terminal(self,*,result,exited,forced,code,reason,end):
        mode=self.request['mode']
        valid=type(result) is dict and result.get('boot')==self.boot
        valid=valid and result.get('schema')=='ade-'+('everyday' if mode=='normal' else mode)+'-child-stop/1'
        valid=valid and result.get('local_clean') is True and result.get('parent_exit_proven') is False
        valid=valid and result.get('port_closed_proven') is False and result.get('errors')==[]
        if mode=='normal':
            valid=valid and result.get('setup_sha256')==self._setup.sha256 and result.get('phase')=='STOPPED'
        else:
            valid=valid and result.get('package_sha256')==self.seal.package_sha256
            valid=valid and all(result.get(k) is False for k in ('message_store_opened','capture_enabled','dispatch_enabled'))
        closed=free_port()
        clean=bool(valid and exited and not forced and code==0 and closed and time.monotonic()<end and reason is None)
        receipt={'schema':'ade-'+('everyday' if mode=='normal' else mode)+'-parent-stop/1',
            'boot':self.boot,'state':'CLEAN' if clean else 'UNCLEAN','mode':mode,
            'setup_sha256':self._setup.sha256 if self._setup else None,
            'package_sha256':self.seal.package_sha256,'child_exited':exited,'exit_code':code,
            'listener_closed':closed,'workers_closed':bool(valid and exited and not forced),
            'forced':forced,'reason':reason,'child_result':result,'at':time.time()}
        # A parseable CLEAN file alone is not evidence that its fsync returned.
        # Commit is created only AFTER that barrier. Partial/failed generations
        # stay immutable; a later Stop cannot retry or bless the same receipt.
        self.phase='UNCLEAN'
        self.terminal={**receipt,'state':'UNCLEAN','receipt_durable':False,
                       'reason':'TERMINAL_RECEIPT_INCOMPLETE'}
        try:
            path=self._terminal_path()
            pin=append_record(self.seal.data_root,path,receipt)
            need(time.monotonic()<end,'Terminal receipt exceeded the original Stop deadline.')
            commit={'schema':'ade-parent-stop-commit/1','boot':self.boot,'mode':mode,
                    'receipt_sha256':pin,'package_sha256':self.seal.package_sha256,
                    'receipt_fsync_completed':True,'within_stop_deadline':True}
            commit_path=str(Path(path).with_name(Path(path).stem+'-commit.json'))
            commit_pin=append_record(self.seal.data_root,commit_path,commit)
            need(time.monotonic()<end,'Terminal commit exceeded the original Stop deadline.')
        except Exception as exc:
            self.terminal['persistence_error']=type(exc).__name__
            return self.terminal
        self.terminal={**receipt,'receipt_sha256':pin,'commit_sha256':commit_pin,
                       'receipt_durable':True}
        self.phase='STOPPED' if clean else 'UNCLEAN'
        return self.terminal

    def _finish_failure(self,reason,end):
        with self._disable_effects():self.phase='UNCLEAN'
        exited,forced,code=self._dispose(min(end,time.monotonic()+1))
        if self.request is not None:
            self._record_terminal(result=None,exited=exited,forced=forced,code=code,reason=reason,end=end)

    def stop(self,end):
        with self.lock:
            if self.terminal is not None:return self.terminal
            need(self.request is not None,'No reserved workspace can be stopped.')
            need(type(end) in (int,float) and math.isfinite(end) and end<=time.monotonic()+40,
                 'Invalid original parent Stop deadline.')
            self.stop_deadline=end if self.stop_deadline is None else min(end,self.stop_deadline)
            end=self.stop_deadline; result=None; reason=None
            try:
                with self._disable_effects():
                    self.phase='DRAINING'
                    if not self.stop_written:
                        mode=self.request['mode']
                        path=('sessions/'+self.boot+'/stop-request.json' if mode=='normal'
                              else 'receipts/'+self.boot+'-'+mode+'-stop.json')
                        append_record(self.seal.data_root,path,{'schema':'ade-parent-stop-request/1',
                            'boot':self.boot,'package_sha256':self.seal.package_sha256,
                            'deadline_monotonic':end,'at':time.time()})
                        self.stop_written=True
                need(not self.health_channel_failed and self.channel is not None and self.child is not None,'The owned child channel is unavailable.')
                self.channel.send({'kind':'STOP','boot':self.boot,
                    'package_sha256':self.seal.package_sha256,'deadline':end},end)
                envelope=self.channel.receive(end)
                identity(envelope,'RESULT',self.boot,self.seal.package_sha256)
                need(set(envelope)=={'kind','boot','package_sha256','result'},'Invalid terminal frame.')
                result=envelope['result']
            except Exception as exc:
                reason=type(exc).__name__
            exited,forced,code=self._dispose(end)
            return self._record_terminal(result=result,exited=exited,forced=forced,code=code,reason=reason,end=end)

    def close_owner(self):
        """Called by dashboard lifespan only after Stop/containment cleanup."""
        with self.lock:
            with self._disable_effects():pass
            if self.child is not None:
                self.child.close(deadline=time.monotonic())
                self.child=None
            self.owner_handle.close()
            if getattr(self,'_fence',None) is not None:
                self._fence.close();self._fence=None

if __name__=='__main__':
    try:
        code=main()
    except BaseException:
        # No private config/source text or traceback is printed by the child.
        code=2
    raise SystemExit(code)
