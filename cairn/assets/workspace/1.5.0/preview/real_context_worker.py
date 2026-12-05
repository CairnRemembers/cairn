"""Verified-byte, isolated, read-only Cairn preview worker. Never a server."""
import hashlib
import importlib.abc
import importlib.util
import json
import os
from pathlib import Path
import sqlite3
import sys
import types

CORE = 'bb1c481d5b143cfd1cf36ba3f5f18b8b76998063'
CLOSURE_SHA = 'f37aa08fe64d09e509abee2333d81ed4e010251878dc2f664e23e0306b6309bd'
ROOT = Path(__file__).resolve().parent / 'real-dependency'
MAX_OUTPUT = 256 * 1024
MODULES = ('vault', 'attribution', 'recall_context', 'retrieve', 'readonly_view')


def guarded(path):
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('Absolute non-traversing path required')
    for part in (path, *path.parents):
        st = part.lstat()
        if part.is_symlink() or getattr(st, 'st_file_attributes', 0) & 0x400:
            raise ValueError('Linked path refused')
        if part.is_file() and st.st_nlink != 1:
            raise ValueError('Hard-linked file refused')
    return path


def sources():
    guarded(ROOT)
    raw = guarded(ROOT / 'MANIFEST.json').read_bytes()
    if hashlib.sha256(raw).hexdigest() != CLOSURE_SHA:
        raise ValueError('Closure manifest changed')
    manifest = json.loads(raw)
    actual = set()
    for path in ROOT.rglob('*'):
        guarded(path)
        if path.is_file():
            actual.add(path.relative_to(ROOT).as_posix())
    if actual != set(manifest['files']) | {'MANIFEST.json'} or manifest['core_commit'] != CORE:
        raise ValueError('Closure inventory changed')
    verified = {}
    for name, sha in manifest['files'].items():
        raw = guarded(ROOT / name).read_bytes()
        if hashlib.sha256(raw).hexdigest() != sha:
            raise ValueError('Core source changed')
        verified[name] = raw
    return verified


def install_audit(db_path):
    """Python writes are all denied. SQLite C-level WAL/SHM coordination remains allowed."""
    uri = db_path.resolve().as_uri() + '?mode=ro'
    runtime = Path(sys.base_prefix).resolve()
    mutators = {'os.remove', 'os.rename', 'os.mkdir', 'os.rmdir', 'os.link', 'os.symlink',
                'os.chmod', 'os.chown', 'os.truncate', 'os.utime', 'os.chdir', 'shutil.copyfile',
                'shutil.copymode', 'shutil.copystat', 'os.system', 'os.posix_spawn', 'os.fork',
                'os.forkpty', 'os.exec', 'os.spawn', 'subprocess.Popen', 'sqlite3.load_extension',
                'sqlite3.enable_load_extension', 'ctypes.dlopen', 'ctypes.dlsym'}
    def audit(event, args):
        if event.startswith('socket.') or event in mutators:
            raise PermissionError('Operation denied by read-only preview')
        if event == 'sqlite3.connect' and args[0] != uri:
            raise PermissionError('Unbound database refused')
        if event == 'open':
            name, mode, flags = args
            if flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND):
                raise PermissionError('Python file write refused')
            if isinstance(name, (str, bytes, os.PathLike)):
                path = Path(os.fsdecode(name)).resolve()
                if not path.is_relative_to(runtime):
                    raise PermissionError('Unbound file read refused')
            else:
                raise PermissionError('File descriptor open refused')
    sys.addaudithook(audit)


def load_core(verified):
    if any(n == 'cairn' or n.startswith('cairn.') for n in sys.modules):
        raise ValueError('Ambient Cairn refused')
    package = types.ModuleType('cairn')
    package.__path__ = []
    sys.modules['cairn'] = package
    class ClosedImports(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if fullname == 'cairn' or fullname.startswith('cairn.'):
                raise ImportError('Unreviewed Cairn import refused')
            if fullname.split('.')[0] not in sys.stdlib_module_names:
                raise ImportError('Non-stdlib import refused')
            return None
    sys.meta_path.insert(0, ClosedImports())
    for name in MODULES:
        module = types.ModuleType('cairn.' + name)
        module.__file__ = str(ROOT / 'cairn' / (name + '.py'))
        module.__package__ = 'cairn'
        sys.modules[module.__name__] = module
        setattr(package, name, module)
        exec(compile(verified['cairn/' + name + '.py'], module.__file__, 'exec'), module.__dict__)
    def denied(*args, **kwargs):
        raise PermissionError('Production construction/model loading refused')
    package.vault.Vault.__init__ = denied
    package.vault.Vault.load_embedder = denied
    return package


def main():
    if not sys.flags.isolated or not sys.flags.no_site or not sys.dont_write_bytecode:
        raise ValueError('Isolated no-site worker required')
    if Path.home().resolve() != (ROOT / 'home').resolve():
        raise ValueError('Fixture HOME required')
    request_raw = sys.stdin.buffer.read(8193)
    if len(request_raw) > 8192:
        raise ValueError('Request too large')
    request = json.loads(request_raw)
    if set(request) != {'db_path', 'binding'} or type(request['binding']) is not dict:
        raise ValueError('Malformed worker request')
    binding = request['binding']
    if set(binding) != {'id', 'revision', 'account', 'project', 'query', 'tokens', 'max_bytes'}:
        raise ValueError('Malformed binding')
    db_path = guarded(Path(request['db_path']))
    if not db_path.is_file():
        raise ValueError('Existing database required')
    for suffix in ('-wal', '-shm'):
        side = Path(str(db_path) + suffix)
        if side.exists() or side.is_symlink():
            guarded(side)
    verified = sources()
    install_audit(db_path)
    core = load_core(verified)
    result = core.readonly_view.scoped_preview(db_path, binding['query'], account=binding['account'],
        project=binding['project'], tokens=binding['tokens'], max_bytes=binding['max_bytes'], max_seconds=2.0)
    encoded = json.dumps({'binding': binding, 'result': result}, ensure_ascii=False,
                         allow_nan=False, separators=(',', ':')).encode('utf-8')
    if len(encoded) > MAX_OUTPUT:
        raise ValueError('Output too large')
    sys.stdout.buffer.write(encoded)


if __name__ == '__main__':
    try:
        main()
    except BaseException:
        # Never print private paths, query text, source material or tracebacks.
        sys.exit(2)
