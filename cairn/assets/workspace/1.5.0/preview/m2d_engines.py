"""Local engine inventory. Discovery never acquires artifacts or sends prompts."""
from importlib import metadata
import hashlib
import os
from pathlib import Path
import re
import subprocess

import platform_api as host

MAX_BINARY = 512 << 20


def probe(provider):
    return probe_driver(provider)[:2]


def probe_driver(provider):
    """Resolve one installed native launcher; no prompt or credential access."""
    if provider not in ('claude', 'codex', 'gemini'): raise ValueError('Fresh driver is not qualified.')
    driver = provider
    found = host.find_cli(provider)
    if not found and provider == 'gemini':
        driver, found = 'agy', host.find_cli('agy')
    if not found: raise ValueError('The selected engine is not installed.')
    argv = host.cli_argv(found)
    result = host.run_hidden(subprocess.run, argv + ['--version'], stdin=subprocess.DEVNULL,
                            capture_output=True, timeout=5)
    raw = result.stdout[:4096].decode('utf-8', 'replace').strip()
    match = re.search(r'(?<![\w.])v?(\d+\.\d+\.\d+(?:[-+][\w.-]+)?)', raw)
    if result.returncode != 0 or not match: raise ValueError('Unknown CLI version.')
    return found, match[1], driver


def descriptor(path, version):
    """Pin the current executable for one dispatch, not for all future updates."""
    from m2c_admission import need, text
    from m2c_managed import check, CLI_CHANGED, CLI_LINKED
    text(version, 128, blank=False)
    argv = host.cli_argv(path)
    if len(argv) == 2:
        base = descriptor(argv[0], version)
        script = host.plain(Path(argv[1]))
        check(script.stat().st_nlink == 1, CLI_LINKED, 'cli_linked', 'unavailable', 409)
        need(script.stat().st_size <= 32 << 20)
        base['entry'] = {'path': str(script), 'sha256': hashlib.sha256(host.read(script, 32 << 20)).hexdigest()}
        return base
    path = host.plain(Path(path))
    need(path.is_file(), 'Native executable is unavailable.')
    # Installed package directories can deny directory-handle opens (notably
    # WindowsApps). Pin the readable executable handle and compare its identity
    # before/after hashing instead of demanding workspace-style directory locks.
    with path.open('rb') as stream:
        before = os.fstat(stream.fileno())
        check(before.st_nlink == 1, CLI_LINKED, 'cli_linked', 'unavailable', 409)
        need(before.st_size <= MAX_BINARY, 'Native executable exceeds its bound.')
        pin = hashlib.sha256(); size = 0
        while block := stream.read(1 << 20):
            size += len(block); need(size <= MAX_BINARY, 'Native executable exceeds its bound.')
            pin.update(block)
        stamp = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns)
        check(stamp(before) == stamp(os.fstat(stream.fileno())) == stamp(path.stat()),
              CLI_CHANGED, 'cli_changed', 'unavailable', 409)
    return {'path': str(path), 'version': version, 'sha256': pin.hexdigest()}


class Binaries:
    """Everyday-only dispatch policy, rooted in saved consent/project identity.

    The sealed runtime does not instantiate this policy. Each new turn resolves
    the installed launcher again and pins those bytes through launch. No saved
    browser field can choose an executable, and saving setup never sends a prompt.
    """
    def __init__(self, setup):
        from m2d_setup import Setup
        from m2c_admission import need
        need(type(setup) is Setup and not setup.strict, 'Everyday setup is required.')
        self.setup = setup
        self.cache = {}
        self.drivers = {}

    def refresh(self, provider):
        if provider == 'gemini': found, version, driver = probe_driver(provider)
        else:
            found, version = probe(provider)
            driver = provider
        try:
            self.cache[provider] = descriptor(found, version)
        except Exception as exc:
            if getattr(exc, 'error_code', None) == 'cli_changed':
                from m2c_managed import diagnostic
                exc.args = (diagnostic(provider, 'cli_changed')['detail'],)
            raise
        self.drivers[provider] = driver

    def driver(self, provider):
        return self.drivers.get(provider)

    def resolve(self, provider, workspace):
        from m2c_admission import need
        saved = self.setup.read()
        need(saved is not None, 'Complete Everyday setup before Start.', 'unavailable', 409)
        workspace = host.plain(Path(workspace))
        identity = [workspace.stat().st_dev, workspace.stat().st_ino]
        need(any(Path(w['path']) == workspace and w['identity'] == identity for w in saved['workspaces']),
             'Project folder is not in Everyday setup.', 'unavailable', 409)
        if provider not in self.cache: self.refresh(provider)
        return dict(self.cache[provider])


def discover():
    engines = []
    for provider, drivers in (('claude', ('claude',)), ('codex', ('codex',)), ('gemini', ('gemini', 'agy'))):
        found = None; driver = None
        for candidate in drivers:
            path = host.find_cli(candidate)
            if path:
                driver, found = candidate, path
                break
        engine = {'id': provider, 'installed': bool(found), 'version': None,
                  'driver': driver, 'available': False, 'note': 'Not installed. Nothing is downloaded automatically.'}
        if found:
            try:
                argv = host.cli_argv(found)
                result = host.run_hidden(subprocess.run, argv + ['--version'],
                    stdin=subprocess.DEVNULL, capture_output=True, timeout=5)
                raw = result.stdout[:4096].decode('utf-8', 'replace').strip()
                match = re.search(r'(?<![\w.])v?(\d+\.\d+\.\d+(?:[-+][\w.-]+)?)', raw)
                if result.returncode != 0 or not match: raise ValueError('Unknown CLI version.')
                engine.update(version=match[1], available=True,
                    note=('Installed (Antigravity CLI). Uses your existing CLI sign-in.' if driver == 'agy'
                          else 'Installed. Uses your existing CLI sign-in.'))
            except (OSError, ValueError, subprocess.TimeoutExpired):
                engine['note'] = 'Installed, but its native launcher or version could not be verified.'
        elif provider == 'gemini':
            try:
                version = metadata.version('google-antigravity')
                engine.update(installed=True, version=version, driver='google-antigravity',
                    note='Optional SDK installed; a supported fresh driver must be qualified before use.')
            except metadata.PackageNotFoundError:
                pass
        engines.append(engine)
    return engines
