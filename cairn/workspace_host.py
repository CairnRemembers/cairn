"""Bundled Everyday host. Import/status never creates stores or starts children."""
from pathlib import Path
import builtins
import errno
import socket
import hashlib
import importlib.util
import json
import os
import sys
import stat
import threading
import types
from urllib.parse import urlsplit

BUNDLE = Path(__file__).parent / 'assets/workspace/1.5.0'
DEFAULT_WORKSPACE_PORT = 56306


def preferred_workspace_port():
    """Use the stable loopback origin; an occupied port may choose ephemeral 0.

    This probe is repeated on explicit Start, never on status. Another process
    can still win the bind race after the probe; normal child-start verification
    remains authoritative and fails closed in that case.
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        if os.name != 'nt':
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind(('127.0.0.1', DEFAULT_WORKSPACE_PORT))
        except OSError as exc:
            if exc.errno == errno.EADDRINUSE or getattr(exc, 'winerror', None) == 10048:
                return 0
            raise
    return DEFAULT_WORKSPACE_PORT


def hosted_backend(backend_type, directory, garden_origin):
    class HostedBackend(backend_type):
        def start(self, preview):
            if self.child is None:
                self.port = preferred_workspace_port()
            return super().start(preview)
    return HostedBackend(directory, garden_origin, workspace_port=DEFAULT_WORKSPACE_PORT)



def read(path, limit=8 << 20):
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts: raise ValueError('Invalid bundle path')
    for p in (path, *path.parents):
        st = p.lstat()
        if p.is_symlink() or getattr(st, 'st_file_attributes', 0) & 0x400:
            raise ValueError('Linked bundle path')
    with path.open('rb') as stream:
        before = os.fstat(stream.fileno()); raw = stream.read(limit + 1); after = os.fstat(stream.fileno())
    key = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
    if not stat.S_ISREG(before.st_mode) or len(raw) > limit or before.st_nlink != 1 or key(before) != key(after) or key(after) != key(path.stat()):
        raise ValueError('Bundle changed')
    return raw


class Loader:
    """Private module namespace and explicit file imports; no sys.path edits."""
    def __init__(self, root):
        self.root = Path(root).absolute()
        self.modules = {}
        self.lock = threading.RLock()
        self.prefix = '_cairn_workspace_' + hashlib.sha256(str(self.root).encode()).hexdigest()[:16]
        release = json.loads(read(self.root/'release.json', 1024))
        if release != {'schema':'ade-release/1','version':'1.5.0'}: raise ValueError('Wrong workspace release')
        # Generated during Phase 2B from the reviewed payload allowlist.
        manifest = json.loads(read(self.root/'workspace-manifest.json', 1 << 20))
        if manifest.get('schema') != 'cairn-workspace-bundle/1': raise ValueError('Missing bundle manifest')
        self.sources = {}
        for name, descriptor in manifest['files'].items():
            p = Path(name)
            if p.is_absolute() or '..' in p.parts or '\\' in name: raise ValueError('Invalid bundle entry')
            raw = read(self.root/p)
            if descriptor != {'bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest()}:
                raise ValueError('Bundle pin differs')
            self.sources[name] = raw
        actual = {p.relative_to(self.root).as_posix() for p in self.root.rglob('*') if p.is_file()}
        # pip normally compiles package-data Python files. These cache files are
        # never imported: load() executes only hash-verified source bytes below.
        # Permit only cache names for listed sources and this interpreter.
        caches = {Path(importlib.util.cache_from_source(name, optimization=opt)).as_posix()
                  for name in self.sources if name.endswith('.py')
                  for opt in ('', '1', '2')}
        if actual - caches != set(self.sources) | {'workspace-manifest.json'}:
            raise ValueError('Unexpected bundle file')
        self.names = {}
        for name in self.sources:
            p = Path(name)
            if p.suffix == '.py' and (len(p.parts) == 1 or p.parts[0] == 'preview' and len(p.parts) == 2):
                if p.stem in self.names: raise ValueError('Ambiguous module')
                self.names[p.stem] = name
        platform = self.load('platform_api')
        material = {name:self.sources[name] for name in platform.CLOSURE}
        facade = platform.load_verified(self.root, material,
            {name:{'bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest()} for name,raw in material.items()})
        self.modules['platform_api'] = facade
        facade.bind_assembly(self.load)

    def importing(self, name, globals=None, locals=None, fromlist=(), level=0):
        if not level and name in self.names: return self.load(name)
        return builtins.__import__(name, globals, locals, fromlist, level)

    def load(self, name):
        with self.lock:
            if name in self.modules: return self.modules[name]
            relative = self.names[name]
            module = types.ModuleType(self.prefix + '.' + name)
            module.__file__ = str(self.root/relative)
            module.__package__ = ''
            module.__builtins__ = {**vars(builtins), '__import__':self.importing}
            self.modules[name] = module
            sys.modules[module.__name__] = module
            try: exec(compile(self.sources[relative],module.__file__,'exec'),module.__dict__)
            except BaseException:
                self.modules.pop(name,None); sys.modules.pop(module.__name__,None); raise
            return module


def origin(value):
    parsed = urlsplit(value)
    if (parsed.scheme != 'http' or parsed.hostname != '127.0.0.1' or not parsed.port
            or parsed.username or parsed.password or parsed.path or parsed.query or parsed.fragment
            or value != 'http://127.0.0.1:' + str(parsed.port)):
        raise ValueError('Exact Garden origin required')
    return value


def construct(garden_origin, *, bundle=BUNDLE, home=None, mode=None):
    garden_origin = origin(garden_origin)
    home = Path.home() if home is None else Path(home)
    mode = os.environ.get('CAIRN_WORKSPACE_MODE','everyday') if mode is None else mode
    if mode not in ('everyday','strict'): raise ValueError('Unknown workspace mode')
    if mode == 'strict':
        # Explicit local opt-in, never a fallback from an unavailable bundle.
        config = json.loads(read(home/'.cairn/workspace-strict.json', 32768))
        if set(config) != {'root','manifest_sha256','freeze_sha256','control_sha256','entry_sha256'}:
            raise ValueError('Invalid strict enrollment')
        root = Path(config['root']); raw = read(root/'garden_control.py')
        if hashlib.sha256(raw).hexdigest() != config['control_sha256']: raise ValueError('Strict controller changed')
        control = types.ModuleType('_cairn_strict_control'); control.__file__ = str(root/'garden_control.py')
        exec(compile(raw,control.__file__,'exec'),control.__dict__)
        manifest = json.loads(read(root/'INSTALL-MANIFEST.json'))
        if hashlib.sha256(read(root/'INSTALL-MANIFEST.json')).hexdigest() != config['manifest_sha256']:
            raise ValueError('Strict manifest changed')
        script = read(root/'garden-control.mjs')
        if hashlib.sha256(script).hexdigest() != manifest['files']['garden-control.mjs']['sha256']:
            raise ValueError('Strict controls changed')
        backend = control.installed_backend(root,config['manifest_sha256'],config['entry_sha256'],config['freeze_sha256'])
        backend.origin = garden_origin
    else:
        loader = Loader(bundle)
        control = loader.load('garden_control')
        backend = hosted_backend(loader.load('m2d_entry').Backend, home/'.cairn-everyday', garden_origin)
        script = loader.sources['garden-control.mjs']
        backend.bundle_loader = loader
    return control, backend, script


def status(adapter, garden_origin):
    if adapter is None: return {'state':'UNAVAILABLE','reason':'workspace_unavailable'}
    try:
        value = adapter.controller.status()
        state = value['state']
        result = {'state':state if state in ('STOPPED','STARTING','RUNNING','UNCLEAN','UNAVAILABLE') else 'UNAVAILABLE'}
        if state == 'RUNNING':
            child = value['child']
            url = origin(child['workspace_url']) + '/'
            if child.get('boot') != value['boot'] or child.get('state') != 'RUNNING':
                raise ValueError('Child boot differs')
            if adapter.controller.backend.origin != origin(garden_origin): raise ValueError('Garden origin differs')
            result.update(url=url,workspace_url=url,child=child)
        return result
    except (KeyError,TypeError,ValueError,OSError,AttributeError):
        return {'state':'UNAVAILABLE','reason':'workspace_unavailable'}


def register(app, garden_origin):
    from fastapi.responses import JSONResponse, Response
    backend = adapter = None
    script = b'export function mountADEControls(root){root.textContent="Workspace is unavailable.";root.setAttribute("role","alert");}'
    try:
        control, backend, script = construct(garden_origin)
        adapter = control.ASGIControl(control.Controller(backend,garden_origin)).mount(app)
    except Exception:
        if backend is not None:
            try: backend.close_owner()
            except Exception: pass
        @app.api_route('/api/ade/{path:path}',methods=['GET','POST','PUT','PATCH','DELETE','OPTIONS','HEAD'])
        async def unavailable(path: str):
            return JSONResponse({'state':'UNAVAILABLE','error':'Workspace is unavailable.'},status_code=503)
    @app.get('/garden/ade-controls.mjs')
    async def controls_asset():
        return Response(script,media_type='text/javascript',headers={'Cache-Control':'no-store','X-Content-Type-Options':'nosniff'})
    return adapter
