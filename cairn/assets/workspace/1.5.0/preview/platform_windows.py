"""Windows path, command and lock primitives. No import-time effects."""
import os
from contextlib import contextmanager
from pathlib import Path
import stat
import subprocess
import shutil
import re


def native_local_path(value):
    """Normalize a native drive path lexically; identity is checked separately."""
    value = os.fspath(value)
    if type(value) is not str: raise ValueError('Native path must be text.')
    if value.startswith('\\\\?\\'): value = value[4:]
    if not re.match(r'^[A-Za-z]:[\\/]', value):
        raise ValueError('Native path must be an absolute local drive path.')
    parts = value[3:].replace('/', '\\').split('\\')
    if (not parts or any(not part or part in ('.', '..') or part.endswith((' ', '.'))
            or re.fullmatch(r'(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])', part.split('.')[0])
            or any(ord(c) < 32 or c in '<>:"|?*' for c in part) for part in parts)):
        raise ValueError('Native path has noncanonical components.')
    return Path(value)


def find_cli(name):
    if name not in ('claude', 'codex', 'gemini', 'agy'):
        raise ValueError('Unknown engine.')
    found = shutil.which(name)
    if name == 'agy':
        local = Path(os.environ.get('LOCALAPPDATA', home() / 'AppData/Local'))
        for path in ([Path(found)] if found else []) + [local / 'agy/bin/agy.exe']:
            try:
                candidate = plain(path)
                if candidate.is_file() and candidate.stat().st_nlink == 1 and candidate.stat().st_size:
                    return str(candidate)
            except (OSError, ValueError):
                continue
        return None
    if name != 'codex':
        return str(Path(found).resolve(strict=True)) if found else None
    if found:
        try:
            candidate = plain(found)
            if candidate.is_file() and candidate.stat().st_size:
                return str(candidate)
        except (OSError, ValueError):
            pass
    return _desktop_codex()


def _desktop_codex():
    """Find a real Desktop CLI, never an execution alias or package shim."""
    base = os.environ.get('ProgramW6432') or os.environ.get('ProgramFiles')
    if not base: return None
    root = Path(base) / 'WindowsApps'
    try:
        packages = list(root.iterdir())
    except OSError:
        # WindowsApps commonly permits exact-file reads but denies enumeration.
        # Query current-user registration with a fixed command, without elevation.
        shell = Path(os.environ.get('SystemRoot', 'C:/Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
        try:
            result = run_hidden(subprocess.run, [str(plain(shell)), '-NoProfile', '-NonInteractive',
                '-Command', '[Console]::OutputEncoding=[System.Text.Encoding]::UTF8; Get-AppxPackage -Name OpenAI.Codex | Select-Object -ExpandProperty InstallLocation'],
                capture_output=True, timeout=10, check=True)
            packages = [Path(line.strip()) for line in result.stdout.decode('utf-8-sig').splitlines() if line.strip()]
        except (OSError, ValueError, subprocess.SubprocessError):
            return None
    candidates = []
    for package in packages:
        match = re.fullmatch(r'OpenAI\.Codex_(\d+\.\d+\.\d+\.\d+)_[A-Za-z0-9]+__[A-Za-z0-9]+', package.name)
        if package.parent == root and match:
            candidates.append((tuple(map(int, match[1].split('.'))), package))
    for _, package in sorted(candidates, reverse=True):
        try:
            candidate = plain(package / 'app/resources/codex.exe')
            if candidate.is_file() and candidate.stat().st_size:
                return str(candidate)
        except (OSError, ValueError):
            continue
    return None


def cli_argv(path):
    path = plain(Path(path))
    if not path.is_file(): raise ValueError('CLI is not a file.')
    # Never pass a .cmd/.bat shim to CreateProcess: it can invoke a shell with
    # untrusted prompts. The runtime must qualify a native executable instead.
    if path.suffix.lower() in ('.cmd', '.bat'):
        # Resolve the documented npm package entry; never execute shim text.
        import json
        packages = {'gemini': ('@google/gemini-cli', 'dist/index.js'),
                    'codex': ('@openai/codex', 'bin/codex.js'),
                    'claude': ('@anthropic-ai/claude-code', 'cli.js')}
        package, entry = packages.get(path.stem.lower(), (None, None))
        if package is None: raise ValueError('Unsupported package launcher.')
        root = plain(path.parent / 'node_modules' / package)
        meta = json.loads((root / 'package.json').read_bytes())
        bins = meta.get('bin', {})
        target = bins.get(path.stem.lower()) if type(bins) is dict else bins
        if meta.get('name') != package or target not in (entry, './' + entry):
            raise ValueError('Package entry differs from the supported contract.')
        script = plain(root / entry)
        node = shutil.which('node.exe')
        if node is None: raise ValueError('Installed Node runtime is unavailable.')
        return [str(plain(node)), str(script)]
    if path.suffix.lower() != '.exe': raise ValueError('Unsupported CLI launcher.')
    return [str(path)]


def live_read_busy(exc):
    return isinstance(exc, OSError) and getattr(exc, 'winerror', None) in (32, 33)


def require_supported():
    if os.name != 'nt':
        raise ValueError('This ADE release supports Windows only; Mac/Linux support is pending.')


def home():
    require_supported()
    return Path.home()


def claude_roots():
    local = Path(os.environ.get('LOCALAPPDATA', home()/'AppData/Local'))
    roaming = Path(os.environ.get('APPDATA', home()/'AppData/Roaming'))
    paths = [roaming/'Claude/claude-code-sessions',
        *local.glob('Packages/Claude_*/LocalCache/Roaming/Claude/claude-code-sessions'),
        *local.glob('Claude-Data/claude_*/claude-code-sessions')]
    return [plain(p) for p in paths if p.is_dir()]


def is_link(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, 'st_file_attributes', 0) & 0x400)


def plain(path):
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('An exact installed path is required.')
    for item in (path, *path.parents):
        if is_link(item.lstat()):
            raise ValueError('Application paths cannot contain links or junctions.')
    return path.resolve(strict=True)


def normalize_path(path):
    return os.path.normcase(str(path))


def display_path(path):
    return str(path).removeprefix('\\\\?\\')


def command_bytes(text):
    return len(text.encode('utf-16-le'))


def command_fits(argv):
    return command_bytes(subprocess.list2cmdline(argv)) // 2 + 1 <= 32767


def binary_flag():
    return os.O_BINARY


def hidden_flags():
    return subprocess.CREATE_NO_WINDOW


def child_environment(environ):
    allowed = {'SYSTEMROOT', 'WINDIR', 'SYSTEMDRIVE', 'COMSPEC', 'PATH', 'TEMP',
               'TMP', 'USERPROFILE', 'APPDATA', 'LOCALAPPDATA'}
    return {k: v for k, v in environ.items() if k.upper() in allowed}


def lock_byte(stream):
    import msvcrt
    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)


def unlock_byte(stream):
    import msvcrt
    stream.seek(0)
    msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def open_lock(path, create=False):
    return os.open(path, os.O_RDWR | (os.O_CREAT if create else 0), 0o600)


def lock_fd(fd):
    import msvcrt
    os.lseek(fd, 0, 0)
    msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)


def unlock_fd(fd):
    import msvcrt
    os.lseek(fd, 0, 0)
    msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)


@contextmanager
def retain_journal(path, *, error=ValueError):
    """Windows handle permits SQLite reads/writes but denies file deletion.

    Recovery must use PERSIST. If an SQLite path tries DELETE, it fails while
    this handle is open instead of removing retained evidence. Never allows
    a super-journal or an attached database to enter recovery.
    """
    import ctypes
    from ctypes import wintypes as w
    if os.name != 'nt':
        raise error('This recovery implementation requires Windows.')
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [w.LPCWSTR,w.DWORD,w.DWORD,w.LPVOID,w.DWORD,w.DWORD,w.HANDLE]
    create.restype = w.HANDLE
    close = kernel.CloseHandle
    close.argtypes, close.restype = [w.HANDLE], w.BOOL
    # GENERIC_READ; FILE_SHARE_READ|WRITE, deliberately no FILE_SHARE_DELETE.
    handle = create(str(path),0x80000000,3,None,3,0x80,None)
    if handle in (None,ctypes.c_void_p(-1).value):
        raise error('The rollback journal could not be retained.')
    try:
        yield
    finally:
        close(handle)



def run_hidden(runner, argv, **kwargs):
    require_supported()
    return runner(argv, **kwargs, creationflags=subprocess.CREATE_NO_WINDOW)


def legacy_readiness_lease():
    value = os.environ.get('CAIRN_LEGACY_READINESS_LEASE')
    return plain(Path(value)) if value else None


def context_environment(directory, source=None):
    source = os.environ if source is None else source
    env = {k.upper():v for k,v in source.items() if k.upper() == 'SYSTEMROOT'}
    home = str(directory)
    env.update({'HOME':home,'USERPROFILE':home,'APPDATA':home,'LOCALAPPDATA':home,'TEMP':home,'TMP':home})
    env.update({'HF_HUB_OFFLINE':'1','TRANSFORMERS_OFFLINE':'1','PIP_NO_INDEX':'1',
                'UV_OFFLINE':'1','PYTHON_MANAGER_AUTOMATIC_INSTALL':'false','PYTHONDONTWRITEBYTECODE':'1'})
    return env
