"""Attach a pinned synthetic context reader without changing the main sources.

Each calculation runs in a bounded worker with its own fixture HOME throughout.
No fixture path is accepted from a request, config, current DB, or saved store.
"""
import platform_api as host
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
from urllib.parse import parse_qs, urlsplit

DEPENDENCY = Path(__file__).resolve().parent.parent / 'context-dependency'
MANIFEST_SHA256 = '8df54cc35adb7fcdf500cb0cd0a26d680e7dcb3eadfe849737ae9e0ac895fd4d'
# Only explicit owner-local runtime enrollment may run this legacy fixture reader.
RUNTIMES = {}



def verified_dependency(root=DEPENDENCY):
    root = Path(root)
    manifest_raw = (root / 'MANIFEST.json').read_bytes()
    if hashlib.sha256(manifest_raw).hexdigest() != MANIFEST_SHA256:
        raise ValueError('Context dependency manifest changed')
    manifest = json.loads(manifest_raw)
    actual = {p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file()}
    if actual != set(manifest['files']) | {'MANIFEST.json'}:
        raise ValueError('Context dependency closure changed')
    verified = {}
    for name, expected in manifest['files'].items():
        relative = Path(name)
        if relative.is_absolute() or '..' in relative.parts:
            raise ValueError('Invalid dependency path')
        path = root / relative
        for part in (path, *path.parents):
            if host.is_link(part.lstat()):
                raise ValueError('Linked dependency refused')
        raw = path.read_bytes()
        if hashlib.sha256(raw).hexdigest() != expected:
            raise ValueError('Context dependency changed')
        verified[name] = raw
    return verified


def worker_environment(source=None):
    return host.context_environment(DEPENDENCY / 'fixture/home', source)



class WorkerApplication:
    def __init__(self):
        worker_path = Path(__file__).with_name('context_worker.py')
        self.worker_sha = json.loads(worker_path.with_name('context-worker-pin.json').read_bytes())['sha256']

    def invoke(self, selection):
        from real_context import verified_runtime, read_bounded, strict_json
        enrollment = os.environ.get('CAIRN_CONTEXT_RUNTIME')
        if not enrollment: raise ValueError('Context runtime is not enrolled')
        runtime = verified_runtime(strict_json(read_bounded(enrollment, 4096)))
        verified_dependency()
        worker_path = Path(__file__).with_name('context_worker.py')
        worker = worker_path.read_bytes()
        if hashlib.sha256(worker).hexdigest() != self.worker_sha:
            raise ValueError('Context worker changed')
        # Compile these exact verified bytes, not a second file read after checking.
        bootstrap = 'exec(compile(' + repr(worker) + ',' + repr(str(worker_path)) + ',"exec"),{"__name__":"__main__","__file__":' + repr(str(worker_path)) + '})'
        env = worker_environment()
        try:
            process = host.run_hidden(subprocess.Popen, [str(runtime), '-I', '-B', '-c', bootstrap],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                env=env, cwd=str(DEPENDENCY))
            # A reader enforces the output cap while the process is running.
            output = bytearray()
            oversized = threading.Event()
            def collect():
                while True:
                    chunk = process.stdout.read(8192)
                    if not chunk:
                        break
                    if len(output) + len(chunk) > 256 * 1024:
                        oversized.set()
                        process.kill()
                        break
                    output.extend(chunk)
            reader = threading.Thread(target=collect, daemon=True)
            reader.start()
            try:
                process.stdin.write(json.dumps(selection, allow_nan=False).encode('utf-8'))
                process.stdin.close()
                process.wait(timeout=15)
            finally:
                if process.poll() is None:
                    process.kill()
                process.wait()
                reader.join(timeout=2)
                process.stdout.close()
            if process.returncode != 0 or oversized.is_set() or reader.is_alive():
                raise ValueError('Synthetic worker failed')
            value = json.loads(bytes(output).decode('utf-8'))
            if type(value) is not dict:
                raise ValueError('Invalid worker result')
            return value
        except (OSError, subprocess.SubprocessError) as exc:
            raise ValueError('Synthetic worker unavailable') from exc

    def config(self):
        return self.invoke({'operation': 'options'})

    def preview(self, query, recipient, tokens):
        return self.invoke({'operation': 'preview', 'query': query, 'recipient': recipient, 'tokens': tokens})


def application():
    verified_dependency()
    return WorkerApplication()


def workspace_links(config_path=None):
    """Malformed/missing optional config hides the link; never probes its URL."""
    result = {'garden_url': None}
    if config_path is None:
        return result
    try:
        path = Path(config_path)
        if path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction()):
            return result
        with path.open('rb') as handle:
            raw = handle.read(4097)
        if len(raw) > 4096:
            return result
        def unique(pairs):
            obj = {}
            for key, value in pairs:
                if key in obj:
                    raise ValueError('Duplicate config field')
                obj[key] = value
            return obj
        config = json.loads(raw.decode('utf-8'), object_pairs_hook=unique,
                            parse_constant=lambda _: (_ for _ in ()).throw(ValueError('Nonfinite config value')))
        if type(config) is not dict:
            return result
        url = config.get('garden_url')
        if type(url) is not str or not re.fullmatch(r'http://(?:127\.0\.0\.1|localhost):[1-9][0-9]{3,4}/garden', url):
            return result
        if not 1024 <= urlsplit(url).port <= 65535:
            return result
        return {'garden_url': url}
    except (OSError, ValueError, TypeError, UnicodeError, RecursionError):
        return result


def configure(server, config_path=None):
    server.context_app = application()
    server.context_slots = threading.BoundedSemaphore(2)
    server.workspace_links = workspace_links(config_path)


def request(handler):
    """Return True when this narrow read-only API handled the request."""
    try:
        parsed = urlsplit(handler.path)
    except ValueError:
        return False
    if parsed.path not in ('/api/context/options', '/api/context/preview', '/api/workspace-links'):
        return False
    hosts = {f'127.0.0.1:{handler.server.server_port}', f'localhost:{handler.server.server_port}'}
    if (len(handler.headers.get_all('Host', [])) != 1 or handler.headers.get('Host') not in hosts
            or len(handler.headers.get_all('Origin', [])) > 1
            or handler.headers.get('Origin') not in {None, *('http://' + h for h in hosts)}
            or handler.headers.get('Sec-Fetch-Site') not in (None, 'none', 'same-origin')):
        handler.send_error(403)
        return True
    if handler.command != 'GET':
        handler.send_error(405)
        return True
    if (len(handler.path) > 4096 or not handler.path.startswith('/') or parsed.netloc
            or parsed.scheme or parsed.fragment or '#' in handler.path
            or handler.headers.get('Transfer-Encoding')
            or len(handler.headers.get_all('Content-Length', [])) > 1
            or handler.headers.get('Content-Length') not in (None, '0')):
        handler.send_error(400)
        return True
    def respond(value, status=200):
        handler.respond(json.dumps(value, ensure_ascii=False, allow_nan=False).encode('utf-8'),
                        'application/json; charset=utf-8', status=status)
    if parsed.path == '/api/workspace-links':
        if parsed.query:
            handler.send_error(400)
        else:
            respond(getattr(handler.server, 'workspace_links', {'garden_url': None}))
        return True
    app = getattr(handler.server, 'context_app', None)
    slots = getattr(handler.server, 'context_slots', None)
    if app is None or slots is None or not slots.acquire(blocking=False):
        respond({'error': 'Synthetic preview unavailable. No context was sent.'}, 503)
        return True
    try:
        if parsed.path == '/api/context/options':
            if parsed.query:
                raise ValueError('Unexpected parameters')
            value = app.config()
        else:
            if re.search(r'%(?![0-9A-Fa-f]{2})', parsed.query):
                raise ValueError('Malformed escape')
            query = parse_qs(parsed.query, keep_blank_values=True, strict_parsing=True,
                             encoding='utf-8', errors='strict', max_num_fields=3)
            if set(query) != {'query', 'recipient', 'tokens'} or any(len(v) != 1 for v in query.values()):
                raise ValueError('Invalid parameters')
            if not re.fullmatch(r'[0-9]{1,4}', query['tokens'][0]):
                raise ValueError('Invalid budget')
            value = app.preview(query['query'][0], query['recipient'][0], int(query['tokens'][0]))
        respond(value)
    except (ValueError, OSError, KeyError, TypeError):
        respond({'error': 'Preview unavailable for this selection or checkpoint. No context was sent.'}, 400)
    finally:
        slots.release()
    return True
