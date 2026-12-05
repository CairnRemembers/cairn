"""Explicit owner-enrolled context previews; no default database and no cache."""
import platform_api as host
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import threading
import time

HERE = Path(__file__).resolve().parent
ROOT = HERE / 'real-dependency'
CORE = 'bb1c481d5b143cfd1cf36ba3f5f18b8b76998063'
PIN_SHA = '85c01b56a5eb4bdab2f04e791fd7bf7f7b963a35d4c580f135983219df79bf6e'
MAX_CONFIG = 32768
MAX_OUTPUT = 256 * 1024
WALL_SECONDS = 5.0
ID = re.compile(r'[a-z][a-z0-9_-]{0,63}')
SHA = re.compile(r'[0-9a-f]{64}')


class RealContextError(ValueError):
    def __init__(self, code, status=503):
        self.code, self.status = code, status
        super().__init__('Context preview unavailable: ' + code)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def strict_json(raw):
    def unique(pairs):
        obj = {}
        for k, v in pairs:
            if k in obj:
                raise ValueError('Duplicate JSON field')
            obj[k] = v
        return obj
    def nonfinite(_):
        raise ValueError('Nonfinite JSON number')
    return json.loads(raw, object_pairs_hook=unique, parse_constant=nonfinite)


def guarded(path):
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('Absolute path required')
    for part in (path, *path.parents):
        st = part.lstat()
        if host.is_link(st):
            raise ValueError('Linked path refused')
        if part.is_file() and st.st_nlink != 1:
            raise ValueError('Hard-linked file refused')
    return path


def read_bounded(path, cap):
    with guarded(path).open('rb') as stream:
        raw = stream.read(cap + 1)
    if len(raw) > cap:
        raise ValueError('Oversized file')
    return raw


def text_ok(value, limit, *, trimmed=True):
    return (type(value) is str and bool(value.strip()) and len(value) <= limit
        and (not trimmed or value == value.strip())
        and all(ord(c) >= 32 and ord(c) != 127 and not 0xD800 <= ord(c) <= 0xDFFF for c in value))


def load_config(path):
    if path is None:
        raise RealContextError('disabled')
    try:
        raw = read_bounded(path, MAX_CONFIG)
        cfg = strict_json(raw)
        if type(cfg) is not dict or set(cfg) != {'schema', 'enabled', 'revision', 'bindings'}:
            raise ValueError('Invalid config')
        if cfg['schema'] != 'cairn-context-bindings/1' or type(cfg['enabled']) is not bool:
            raise ValueError('Invalid config schema')
        if type(cfg['revision']) is not int or not 1 <= cfg['revision'] <= 2**53-1:
            raise ValueError('Invalid config revision')
        rows = cfg['bindings']
        if type(rows) is not list or len(rows) > 3:
            raise ValueError('Invalid bindings')
        seen = set()
        for row in rows:
            if type(row) is not dict or set(row) != {'id', 'label', 'account', 'project', 'enabled'}:
                raise ValueError('Invalid binding')
            if type(row['id']) is not str or row['id'] not in {'codex', 'claude', 'specs'} or row['id'] in seen:
                raise ValueError('Ambiguous binding ID')
            seen.add(row['id'])
            if type(row['enabled']) is not bool or not text_ok(row['label'], 80) or not text_ok(row['account'], 128) or not text_ok(row['project'], 128):
                raise ValueError('Invalid binding fields')
        if not cfg['enabled']:
            raise RealContextError('disabled')
        return cfg, digest(raw)
    except RealContextError:
        raise
    except (OSError, ValueError, TypeError, RecursionError):
        raise RealContextError('invalid_config') from None


def verified_runtime(runtime):
    if (type(runtime) is not dict or set(runtime) != {'path', 'sha256'}
            or type(runtime['path']) is not str or type(runtime['sha256']) is not str
            or not SHA.fullmatch(runtime['sha256'])):
        raise RealContextError('runtime_not_enrolled')
    try:
        path = guarded(runtime['path'])
        if digest(read_bounded(path, 32 * 1024 * 1024)) != runtime['sha256']:
            raise ValueError('Runtime changed')
        return path
    except (OSError, ValueError):
        raise RealContextError('runtime_verification_failed') from None


def verified_material(runtime=None):
    try:
        pin_raw = read_bounded(HERE / 'real-context-pin.json', 4096)
        if digest(pin_raw) != PIN_SHA:
            raise ValueError('Pin changed')
        pin = strict_json(pin_raw)
        worker = read_bounded(HERE / 'real_context_worker.py', 65536)
        if digest(worker) != pin['worker_sha256']:
            raise ValueError('Worker changed')
        raw = read_bounded(ROOT / 'MANIFEST.json', 32768)
        if digest(raw) != pin['closure_sha256']:
            raise ValueError('Manifest changed')
        manifest = strict_json(raw)
        if manifest['core_commit'] != CORE or pin['core_commit'] != CORE:
            raise ValueError('Unexpected core')
        actual = set()
        for path in ROOT.rglob('*'):
            guarded(path)
            if path.is_file():
                actual.add(path.relative_to(ROOT).as_posix())
        if actual != set(manifest['files']) | {'MANIFEST.json'}:
            raise ValueError('Closure changed')
        for name, sha in manifest['files'].items():
            if digest(read_bounded(ROOT / name, 2 * 1024 * 1024)) != sha:
                raise ValueError('Source changed')
        verified_runtime(runtime)
        provenance = {'runtime_commit': CORE, 'core_commit': CORE, 'closure_sha256': pin['closure_sha256'],
            'retrieve_sha256': manifest['files']['cairn/retrieve.py'],
            'readonly_view_sha256': manifest['files']['cairn/readonly_view.py'],
            'worker_sha256': pin['worker_sha256'], 'retrieval_mode': 'keyword_fallback'}
        return worker, provenance
    except (OSError, ValueError, TypeError, KeyError, RecursionError):
        raise RealContextError('source_verification_failed') from None


def worker_environment(source=None):
    return host.context_environment(ROOT / 'home', source)



def run_worker(worker, request, deadline, runtime=None, *, file=None, directory=None):
    """Hard wall timer also covers blocked stdin/output; kill and reap on every exit."""
    raw = json.dumps(request, ensure_ascii=False, allow_nan=False, separators=(',', ':')).encode('utf-8')
    if len(raw) > 8192:
        raise RealContextError('invalid_request', 400)
    file = str(file or HERE / 'real_context_worker.py')
    directory = directory or ROOT / 'home'
    bootstrap = 'exec(compile(' + repr(worker) + ',' + repr(file) + ',"exec"),{"__name__":"__main__","__file__":' + repr(file) + '})'
    if time.monotonic() >= deadline:
        raise RealContextError('timeout')
    process = None
    reader = sender = None
    output = bytearray()
    oversized = threading.Event()
    pipe_error = threading.Event()
    try:
        process = host.run_hidden(subprocess.Popen, [str(verified_runtime(runtime)), '-I', '-B', '-S', '-c', bootstrap],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=host.context_environment(directory), cwd=str(directory))
        def collect():
            try:
                while True:
                    chunk = process.stdout.read(8192)
                    if not chunk:
                        return
                    if len(output) + len(chunk) > MAX_OUTPUT:
                        oversized.set()
                        process.kill()
                        return
                    output.extend(chunk)
            except (OSError, ValueError):
                pipe_error.set()
        def send():
            try:
                process.stdin.write(raw)
                process.stdin.close()
            except (OSError, ValueError):
                pipe_error.set()
        reader = threading.Thread(target=collect, daemon=True)
        sender = threading.Thread(target=send, daemon=True)
        reader.start(); sender.start()
        try:
            process.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            raise RealContextError('timeout') from None
    except (OSError, subprocess.SubprocessError):
        raise RealContextError('worker_unavailable') from None
    finally:
        if process is not None:
            cleanup_deadline = time.monotonic() + 2
            kill_failed = False
            if process.poll() is None:
                try:
                    process.kill()
                except OSError:
                    kill_failed = True
            try:
                process.wait(timeout=max(0, cleanup_deadline-time.monotonic()))
            except (OSError, subprocess.TimeoutExpired):
                raise RealContextError('cleanup_failed') from None
            if kill_failed or process.poll() is None:
                raise RealContextError('cleanup_failed')
            for thread in (reader, sender):
                if thread is not None:
                    thread.join(timeout=max(0, cleanup_deadline-time.monotonic()))
            if any(t is not None and t.is_alive() for t in (reader,sender)):
                raise RealContextError('cleanup_failed')
            for stream in (process.stdin, process.stdout):
                try:
                    stream.close()
                except OSError:
                    pass  # Child is reaped; a broken stdin pipe carries no output.
    if oversized.is_set():
        raise RealContextError('output_overflow')
    if time.monotonic() > deadline:
        raise RealContextError('timeout')
    if process.returncode != 0 or pipe_error.is_set() or reader.is_alive() or sender.is_alive():
        raise RealContextError('worker_failed')
    try:
        value = strict_json(bytes(output))
        if type(value) is not dict:
            raise ValueError('Invalid output')
        return value
    except (ValueError, TypeError, RecursionError):
        raise RealContextError('invalid_worker_output') from None


def validate_result(value, binding):
    try:
        if set(value) != {'binding', 'result'} or value['binding'] != binding:
            raise ValueError('Binding mismatch')
        result = value['result']
        if type(result) is not dict or set(result) != {'pack', 'rendered', 'retrieval_mode', 'freshness'}:
            raise ValueError('Invalid result')
        pack, rendered, fresh = result['pack'], result['rendered'], result['freshness']
        if type(pack) is not dict or pack.get('query') != binding['query'] or type(rendered) is not str:
            raise ValueError('Invalid pack')
        encoded = rendered.encode('utf-8')
        if len(encoded) > min(binding['tokens'] * 4, binding['max_bytes']) or pack.get('rendered_bytes') != len(encoded):
            raise ValueError('Budget mismatch')
        if result['retrieval_mode'] != 'keyword_fallback' or type(fresh) is not dict or set(fresh) != {'newest_node_utc', 'consistent_snapshot'}:
            raise ValueError('Invalid retrieval metadata')
        if fresh['consistent_snapshot'] is not True or (fresh['newest_node_utc'] is not None and not text_ok(fresh['newest_node_utc'], 128)):
            raise ValueError('Invalid freshness')
        ids = []
        total = 0
        for group in ('results', 'corrections', 'linked'):
            rows = pack[group]
            if type(rows) is not list or len(rows) > 32:
                raise ValueError('Invalid rows')
            for row in rows:
                total += 1
                if type(row) is not dict or not text_ok(row.get('id'), 256) or type(row.get('account')) is not str or row['account'].strip().lower() != binding['account'].strip().lower() or row.get('project') != binding['project']:
                    raise ValueError('Out of scope source')
                if row['id'] in ids:
                    raise ValueError('Duplicate source')
                ids.append(row['id'])
        if total > 38 or pack.get('context_source_ids') != [] or pack.get('evidence_rows') != total:
            raise ValueError('Invalid evidence set')
        if pack.get('empty_render'):
            ids = []
        return result, ids, digest(encoded)
    except (KeyError, ValueError, TypeError, UnicodeError, RecursionError):
        raise RealContextError('invalid_worker_output') from None


class Application:
    def __init__(self, config_path=None, db_path=None, *, wall_seconds=WALL_SECONDS, runtime=None):
        # Merely storing paths must never open or even stat the database.
        self.config_path = Path(config_path) if config_path is not None else None
        self.db_path = Path(db_path) if db_path is not None else None
        self.runtime = dict(runtime) if runtime is not None else None
        if type(wall_seconds) not in (int, float) or not math.isfinite(wall_seconds) or not 0 < wall_seconds <= 10:
            raise ValueError('Wall deadline must be within (0, 10] seconds')
        self.wall_seconds = float(wall_seconds)
        self._admission = threading.BoundedSemaphore(1)
        self._poisoned = False

    def material(self):
        return verified_material(self.runtime) if self.runtime is not None else verified_material()

    def run(self, worker, request, deadline):
        return run_worker(worker, request, deadline, runtime=self.runtime)

    def options(self):
        base = {'schema': 'cairn-real-context-options/1', 'enabled': False, 'read_only': True,
                'revision': None, 'bindings': [], 'provenance': None}
        try:
            cfg, rev = load_config(self.config_path)
            if self.db_path is None:
                raise RealContextError('database_not_supplied')
            _, provenance = self.material()
            bindings = [{k: b[k] for k in ('id', 'label', 'account', 'project')} for b in cfg['bindings'] if b['enabled']]
            base.update(enabled=bool(bindings), revision=rev, bindings=bindings, provenance=provenance)
        except RealContextError as exc:
            if exc.code == 'source_verification_failed':
                raise
            base['reason'] = exc.code
        return base

    def _selection(self, binding, revision):
        cfg, current = load_config(self.config_path)
        if current != revision:
            raise RealContextError('stale_selection', 409)
        row = next((r for r in cfg['bindings'] if r['id'] == binding and r['enabled']), None)
        if row is None:
            raise RealContextError('binding_unavailable', 400)
        return row

    def preview(self, binding, revision, query, tokens):
        if type(binding) is not str or not ID.fullmatch(binding) or type(revision) is not str or not SHA.fullmatch(revision) or not text_ok(query, 512, trimmed=False) or type(tokens) is not int or not 0 <= tokens <= 4096:
            raise RealContextError('invalid_request', 400)
        row = self._selection(binding, revision)
        if self.db_path is None:
            raise RealContextError('database_not_supplied')
        if self._poisoned:
            raise RealContextError('cleanup_failed')
        if not self._admission.acquire(blocking=False):
            raise RealContextError('busy')
        try:
            deadline = time.monotonic() + self.wall_seconds
            self._selection(binding, revision)
            worker, provenance = self.material()
            selected = {'id': binding, 'revision': revision, 'account': row['account'],
                        'project': row['project'], 'query': query, 'tokens': tokens,
                        'max_bytes': min(tokens * 4, 16384)}
            args = (worker, {'db_path': str(self.db_path), 'binding': selected}, deadline)
            value = self.run(*args)
            # Config is read again after the worker; changed/disabled enrollments discard all private output.
            self._selection(binding, revision)
            result, ids, sha = validate_result(value, selected)
            return {'schema': 'cairn-real-context-preview/1', 'binding': selected,
                    'provenance': provenance, **result, 'source_ids': ids, 'rendered_sha256': sha,
                    'read_only': True, 'preview_only': True, 'dispatched': False, 'saved': False}
        except RealContextError as exc:
            if exc.code == 'cleanup_failed':
                self._poisoned = True
            raise
        finally:
            if not self._poisoned:
                self._admission.release()


def configure(config_path=None, db_path=None):
    return Application(config_path, db_path)


class EverydayApplication(Application):
    """Uses a reviewed local worker; no missing legacy vendored dependency."""
    def material(self):
        verified_runtime(self.runtime)
        worker = read_bounded(HERE / 'everyday_context_worker.py', 65536)
        pin = '89b0ed367de7b6b3b335cb005a1063a98d18b723d4aaf49e18f3159ef6954f4b'
        if digest(worker) != pin: raise RealContextError('source_verification_failed')
        return worker, {'reader':'cairn-scoped-keyword/1','worker_sha256':pin,
                        'runtime_sha256':self.runtime['sha256'],'retrieval_mode':'keyword_fallback'}

    def run(self, worker, request, deadline):
        # Reparse/hardlink checks apply before the worker opens the exact vault.
        path = guarded(request['db_path'])
        for suffix in ('-wal','-shm'):
            side = Path(str(path)+suffix)
            if side.exists() or side.is_symlink(): guarded(side)
        return run_worker(worker, request, deadline, runtime=self.runtime,
                          file=HERE/'everyday_context_worker.py', directory=HERE)
