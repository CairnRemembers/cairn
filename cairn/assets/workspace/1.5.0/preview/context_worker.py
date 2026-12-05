"""One bounded fixture calculation. Executed only as verified in-memory bytes."""
import hashlib
import json
import os
from pathlib import Path
import sys
import types

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent / 'context-dependency'
MANIFEST_SHA256 = '8df54cc35adb7fcdf500cb0cd0a26d680e7dcb3eadfe849737ae9e0ac895fd4d'


def main():
    if not sys.flags.isolated or not sys.dont_write_bytecode or Path.home().resolve() != (ROOT / 'fixture/home').resolve():
        raise ValueError('Worker isolation required')
    raw = (ROOT / 'MANIFEST.json').read_bytes()
    if hashlib.sha256(raw).hexdigest() != MANIFEST_SHA256:
        raise ValueError('Dependency manifest changed')
    manifest = json.loads(raw)
    actual = {p.relative_to(ROOT).as_posix() for p in ROOT.rglob('*') if p.is_file()}
    if actual != set(manifest['files']) | {'MANIFEST.json'}:
        raise ValueError('Dependency closure changed')
    sources = {}
    for name, sha in manifest['files'].items():
        path = ROOT / name
        for part in (path, *path.parents):
            if part.is_symlink() or (hasattr(part, 'is_junction') and part.is_junction()):
                raise ValueError('Linked dependency refused')
        source = path.read_bytes()
        if hashlib.sha256(source).hexdigest() != sha:
            raise ValueError('Dependency changed')
        sources[name] = source
    def forbidden(*args, **kwargs):
        raise ValueError('Operation outside synthetic fixture')
    def audit(event, args):
        if event in ('socket.connect', 'socket.getaddrinfo', 'subprocess.Popen'):
            forbidden()
        if event == 'sqlite3.connect' and args[0] != (ROOT / 'fixture/snapshot.sqlite3').as_uri() + '?mode=ro&immutable=1':
            forbidden()
        if event == 'open' and (args[2] & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)):
            forbidden()
    sys.addaudithook(audit)
    for name in ('context_contract', 'preview_runtime', 'preview_server'):
        if name in sys.modules:
            raise ValueError('Ambient context module refused')
        module = types.ModuleType(name)
        module.__file__ = str(ROOT / (name + '.py'))
        sys.modules[name] = module
        exec(compile(sources[name + '.py'], module.__file__, 'exec'), module.__dict__)
    app = sys.modules['preview_server'].prepare()
    # Production constructor/model loading and any network connect are forbidden
    # in this process. These guards supplement the accepted immutable reader.
    app.reader.vault.Vault.__init__ = forbidden
    app.reader.vault.Vault.load_embedder = forbidden
    request = json.loads(sys.stdin.buffer.read(8193))
    if type(request) is not dict:
        raise ValueError('Invalid request')
    if request == {'operation': 'options'}:
        value = app.config()
    elif set(request) == {'operation', 'query', 'recipient', 'tokens'} and request['operation'] == 'preview':
        value = app.preview(request['query'], request['recipient'], request['tokens'])
    else:
        raise ValueError('Invalid operation')
    encoded = sys.modules['context_contract'].encode(value)
    if len(encoded) > 256 * 1024:
        raise ValueError('Output too large')
    sys.stdout.buffer.write(encoded)


if __name__ == '__main__':
    main()
