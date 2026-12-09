"""POSIX flock and process-group supervision (not Windows Job Objects).

New-session descendants can escape the group. This accepted platform limit is
not a sandbox guarantee. Runtime errors still fail closed.
"""
from contextlib import contextmanager, ExitStack
import os
from pathlib import Path
import shutil
import stat
import hashlib
import json
import mmap
import threading
import time
import tempfile


def native_local_path(value):
    value = os.fspath(value)
    if (type(value) is not str or not value.startswith('/') or value.startswith('//')
            or '\x00' in value or any(p in ('', '.', '..') for p in value.split('/')[1:])):
        raise ValueError('Native path must be an absolute canonical POSIX path.')
    return Path(value)


def home():
    return Path.home()


def is_link(info):
    return stat.S_ISLNK(info.st_mode)


def plain(path):
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('An exact installed path is required.')
    for item in (path, *path.parents):
        if is_link(item.lstat()):
            raise ValueError('Application paths cannot contain links.')
    return path.resolve(strict=True)


def normalize_path(path):
    # POSIX may be case-sensitive; never casefold project identity.
    return str(path)


def display_path(path):
    return str(path)


def command_bytes(text):
    return len(os.fsencode(text))


def command_fits(argv):
    if not argv or any(type(arg) is not str or '\x00' in arg for arg in argv): return False
    # A conservative portable per-argument cap plus room for the inherited env.
    sizes = [command_bytes(arg) + 1 for arg in argv]
    budget = os.sysconf('SC_ARG_MAX') - sum(command_bytes(k + '=' + v) + 1 for k, v in os.environ.items()) - 8192
    return max(sizes) <= 131072 and sum(sizes) + 8 * (len(argv) + 1) <= min(131072, budget)


def binary_flag(): return 0


def hidden_flags(): return 0


def child_environment(environ):
    allowed = {'HOME', 'PATH', 'TMPDIR', 'LANG', 'LC_ALL', 'LC_CTYPE', 'USER', 'LOGNAME', 'SHELL'}
    return {k: v for k, v in environ.items() if k in allowed}


def lock_byte(stream):
    import fcntl
    fcntl.lockf(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB, 1, 0)


def unlock_byte(stream):
    import fcntl
    fcntl.lockf(stream.fileno(), fcntl.LOCK_UN, 1, 0)


def open_lock(path, create=False):
    return os.open(path, os.O_RDWR | os.O_NOFOLLOW | (os.O_CREAT if create else 0), 0o600)


def lock_fd(fd):
    import fcntl
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)


def unlock_fd(fd):
    import fcntl
    fcntl.flock(fd, fcntl.LOCK_UN)


def run_hidden(runner, argv, **kwargs):
    return runner(argv, **kwargs)


def claude_roots():
    paths = [home()/'Library/Application Support/Claude/claude-code-sessions',
             home()/'.config/Claude/claude-code-sessions']
    return [plain(p) for p in paths if p.is_dir()]


def find_cli(name):
    if name not in ('claude', 'codex', 'gemini', 'agy'): raise ValueError('Unknown engine.')
    path = shutil.which(name)
    # Package-manager executable symlinks are normal. Workspace links are not.
    return str(Path(path).resolve(strict=True)) if path else None


def cli_argv(path):
    path = plain(path)
    if not path.is_file() or not os.access(path, os.X_OK): raise ValueError('CLI is not executable.')
    return [str(path)]


@contextmanager
def _directory_fd(path):
    path = Path(path)
    if not path.is_absolute() or '..' in path.parts: raise ValueError('Exact directory required.')
    with ExitStack() as stack:
        fd = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        stack.callback(os.close, fd)
        for name in path.parts[1:]:
            fd = os.open(name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=fd)
            stack.callback(os.close, fd)
        yield fd


@contextmanager
def directory(path):
    with _directory_fd(path): yield Path(path)


@contextmanager
def pinned_file(path, *, shared_write=False):
    """Descriptor-relative traversal refuses links at every component.

    A renamed parent cannot redirect this open into an attacker-selected tree.
    Callers compare handle stamps before/after reads because POSIX locks are
    advisory; no Windows deny-write/delete-sharing claim is made here.
    """
    path = Path(path)
    if path.name in ('', '.', '..'): raise ValueError('Exact file required.')
    with _directory_fd(path.parent) as parent:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        with os.fdopen(fd, 'rb') as stream:
            if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode): raise ValueError('Regular file required.')
            yield stream


@contextmanager
def locked_snapshot(path):
    import fcntl
    with pinned_file(path, shared_write=True) as stream:
        fcntl.lockf(stream.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB, 0, 0)
        try: yield stream
        finally: fcntl.lockf(stream.fileno(), fcntl.LOCK_UN, 0, 0)


@contextmanager
def retain_journal(path, *, error=ValueError):
    # SQLite PERSIST recovery retains the journal inode. POSIX cannot prohibit
    # unlink by another same-user process; detect replacement instead.
    with pinned_file(path, shared_write=True) as stream:
        before = os.fstat(stream.fileno())
        yield
        try: after = Path(path).stat()
        except OSError as exc: raise error('Recovery journal was removed.') from exc
        if (before.st_dev, before.st_ino) != (after.st_dev, after.st_ino):
            raise error('Recovery journal identity changed.')


def live_read_busy(exc):
    import errno
    return isinstance(exc, OSError) and exc.errno in (errno.EAGAIN, errno.EBUSY)


def read(path, limit):
    with pinned_file(path) as stream:
        before = os.fstat(stream.fileno())
        if before.st_size > limit: raise ValueError('WATCH_FILE_TOO_LARGE')
        raw = stream.read(limit + 1)
        after = os.fstat(stream.fileno())
        stamp = lambda s: (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)
        if len(raw) > limit or stamp(before) != stamp(after) or stamp(after) != stamp(Path(path).stat()):
            raise ValueError('WATCH_FILE_CHANGED')
        return raw


def file_sha(path, limit=32 << 20):
    return hashlib.sha256(read(path, limit)).hexdigest()


def token(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def process(pid):
    """Linux identity includes boot ID/start ticks and a retained image handle.

    procfs command bytes never leave this function; only their hash does. A
    pidfd proves liveness across inspection, preventing a recycled PID from
    satisfying an old readiness receipt. Other POSIX kernels fail closed.
    """
    import select
    if type(pid) is not int or pid <= 0: raise ValueError('WATCH_BAD_PID')
    if not Path('/proc/sys/kernel/random/boot_id').is_file():
        return _darwin_process(pid)
    descriptor = None
    if callable(getattr(os, 'pidfd_open', None)):
        try: descriptor = os.pidfd_open(pid, 0)
        except OSError as exc:
            import errno
            if exc.errno not in (errno.ENOSYS, errno.EINVAL): raise
    try:
        def live():
            if descriptor is not None and select.select([descriptor], [], [], 0)[0]:
                raise ValueError('WATCH_PROCESS_NOT_LIVE')
            if descriptor is None: os.kill(pid, 0)
        root = Path('/proc') / str(pid)
        def bounded(path, maximum):
            with path.open('rb') as stream: raw = stream.read(maximum + 1)
            if len(raw) > maximum: raise ValueError('WATCH_PROCESS_BOUND')
            return raw
        def stamp():
            raw = bounded(root/'stat', 8192)
            # comm may contain spaces and parentheses; fields after its last
            # closing parenthesis start at state (field 3).
            fields = raw[raw.rfind(b')') + 2:].split()
            if len(fields) < 20 or fields[0] in (b'Z', b'X'): raise ValueError('WATCH_PROCESS_NOT_LIVE')
            return fields[19].decode('ascii')
        live(); created = stamp()
        boot = bounded(Path('/proc/sys/kernel/random/boot_id'), 128).strip().decode('ascii')
        command = bounded(root/'cmdline', 65536)
        if not command.endswith(b'\0'): raise ValueError('WATCH_COMMAND_UNAVAILABLE')
        arguments = [os.fsdecode(v) for v in command[:-1].split(b'\0')]
        if not 1 <= len(arguments) <= 32: raise ValueError('WATCH_COMMAND_BOUND')
        executable = Path(os.readlink(root/'exe'))
        if not executable.is_absolute() or str(executable).endswith(' (deleted)'):
            raise ValueError('WATCH_IMAGE_UNAVAILABLE')
        # Require an absolute argv[0], just like the admitted helper launcher.
        if not Path(arguments[0]).is_absolute() or Path(arguments[0]).resolve(strict=True) != executable:
            raise ValueError('WATCH_IMAGE_COMMAND_MISMATCH')
        with (root/'exe').open('rb') as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode) or before.st_size > 32 << 20:
                raise ValueError('WATCH_IMAGE_BOUND')
            image = hashlib.sha256(stream.read((32 << 20) + 1)).hexdigest()
            after = os.fstat(stream.fileno())
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
                after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
            raise ValueError('WATCH_IMAGE_CHANGED')
        if (stamp() != created or bounded(root/'cmdline', 65536) != command
                or Path(os.readlink(root/'exe')) != executable): raise ValueError('WATCH_PROCESS_CHANGED')
        live()
        arguments[0] = str(executable)
        return {'pid': pid, 'created': boot + ':' + created, 'image_sha256': image,
                'image_path_sha256': token(arguments[0]), 'command_sha256': token(arguments)}
    finally:
        if descriptor is not None: os.close(descriptor)


def _darwin_process(pid):
    """macOS identity via libproc start time, executable and bounded ps argv.

    No pidfd exists on Darwin. Recheck start time around inspection; never
    signal a process using this receipt alone.
    """
    import sys
    import ctypes
    if sys.platform != 'darwin': raise ValueError('WATCH_PROCESS_IDENTITY_UNSUPPORTED')
    lib = ctypes.CDLL('/usr/lib/libproc.dylib', use_errno=True)
    lib.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64, ctypes.c_void_p, ctypes.c_int]
    lib.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    class Info(ctypes.Structure):
        _fields_ = [('prefix', ctypes.c_uint32 * 12), ('comm', ctypes.c_char * 16),
                    ('name', ctypes.c_char * 32), ('tail', ctypes.c_uint32 * 6),
                    ('seconds', ctypes.c_uint64), ('microseconds', ctypes.c_uint64)]
    def stamp():
        info = Info()
        if lib.proc_pidinfo(pid, 3, 0, ctypes.byref(info), ctypes.sizeof(info)) != ctypes.sizeof(info):
            raise ValueError('WATCH_PROCESS_NOT_LIVE')
        return str(info.seconds) + ':' + str(info.microseconds)
    created = stamp()
    path = ctypes.create_string_buffer(4096)
    if lib.proc_pidpath(pid, path, len(path)) <= 0: raise ValueError('WATCH_IMAGE_UNAVAILABLE')
    executable = Path(os.fsdecode(path.value))
    system = ctypes.CDLL('/usr/lib/libSystem.B.dylib', use_errno=True)
    system.sysctl.argtypes = [ctypes.POINTER(ctypes.c_int), ctypes.c_uint, ctypes.c_void_p,
                             ctypes.POINTER(ctypes.c_size_t), ctypes.c_void_p, ctypes.c_size_t]
    mib = (ctypes.c_int * 3)(1, 49, pid)  # CTL_KERN, KERN_PROCARGS2
    buffer = ctypes.create_string_buffer(65536); size = ctypes.c_size_t(len(buffer))
    if system.sysctl(mib, 3, buffer, ctypes.byref(size), None, 0) != 0:
        raise ValueError('WATCH_COMMAND_UNAVAILABLE')
    raw = buffer.raw[:size.value]
    argc = int.from_bytes(raw[:4], sys.byteorder)
    if not 1 <= argc <= 32: raise ValueError('WATCH_COMMAND_BOUND')
    start = raw.find(b'\0', 4) + 1
    if start <= 4: raise ValueError('WATCH_COMMAND_UNAVAILABLE')
    while start < len(raw) and raw[start] == 0: start += 1
    arguments = [os.fsdecode(v) for v in raw[start:].split(b'\0')[:argc]]
    if len(arguments) != argc or Path(arguments[0]).resolve(strict=True) != executable:
        raise ValueError('WATCH_IMAGE_COMMAND_MISMATCH')
    arguments[0] = str(executable)
    image = file_sha(executable)
    if stamp() != created: raise ValueError('WATCH_PROCESS_CHANGED')
    return {'pid': pid, 'created': created, 'image_sha256': image,
            'image_path_sha256': token(str(executable)), 'command_sha256': token(arguments)}


def matches(record):
    try: return type(record) is dict and process(record['pid']) == record
    except (OSError, ValueError, TypeError, KeyError): return False


def _coordination_file(name, *, size=0):
    """Private same-user kernel-lock files. Never unlink a live lock inode."""
    root = Path(tempfile.gettempdir()).resolve() / ('cairn-ade-' + str(os.getuid()))
    try: root.mkdir(mode=0o700)
    except FileExistsError: pass
    info = root.lstat()
    if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid()
            or stat.S_IMODE(info.st_mode) != 0o700): raise ValueError('WATCH_PRIVATE_DIRECTORY_REQUIRED')
    with _directory_fd(root) as directory_fd:
        fd = os.open(token(name), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC,
                     0o600, dir_fd=directory_fd)
    try:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) != 0o600): raise ValueError('WATCH_PRIVATE_FILE_REQUIRED')
        if size and info.st_size == 0:
            # Serialize initial sizing without ever resetting an existing Stop.
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            try:
                if os.fstat(fd).st_size == 0: os.ftruncate(fd, size)
            finally: fcntl.flock(fd, fcntl.LOCK_UN)
        if size and os.fstat(fd).st_size != size: raise ValueError('WATCH_FILE_SHAPE_CHANGED')
        return fd, root / token(name)
    except BaseException:
        os.close(fd); raise


_local_locks = {}
_local_guard = threading.Lock()


class Mutex:
    """Reentrant thread gate plus flock; crash markers preserve abandonment.

    flock alone silently releases a dead owner. The durable held marker means
    its successor must explicitly accept abandonment, matching the Windows
    gate contract instead of inferring clean completion from an unlocked file.
    """
    def __init__(self, name):
        self.name = ['mutex', name]
        with _local_guard:
            self.local = _local_locks.setdefault(token(self.name),
                {'lock': threading.RLock(), 'depth': 0, 'fd': None})

    @contextmanager
    def held(self, *, milliseconds=0, abandoned_ok=False, retry_busy=False):
        from claude_watch import Held, GateBusy
        if type(milliseconds) is not int or not 0 <= milliseconds <= 40000:
            raise Held('WATCH_BAD_WAIT')
        end = time.monotonic() + milliseconds / 1000
        acquired = self.local['lock'].acquire(timeout=milliseconds / 1000)
        if not acquired: raise (GateBusy if retry_busy else Held)('WATCH_MUTEX_BUSY')
        fd = None; owned = False; entered = False
        try:
            if not self.local['depth']:
                fd, path = _coordination_file(self.name)
                while True:
                    try: lock_fd(fd); owned = True; break
                    except BlockingIOError:
                        if time.monotonic() >= end:
                            raise (GateBusy if retry_busy else Held)('WATCH_MUTEX_BUSY')
                        time.sleep(min(.01, max(0, end - time.monotonic())))
                info = os.fstat(fd); current = path.stat()
                if (info.st_dev, info.st_ino, info.st_nlink) != (current.st_dev, current.st_ino, 1):
                    raise Held('WATCH_MUTEX_REPLACED')
                if os.pread(fd, 2, 0) and not abandoned_ok: raise Held('WATCH_ABANDONED_GATE')
                os.pwrite(fd, b'1', 0); os.fsync(fd)
                self.local['fd'] = fd
            self.local['depth'] += 1; entered = True
            yield
        finally:
            try:
                if entered:
                    self.local['depth'] -= 1
                    if not self.local['depth']:
                        os.ftruncate(self.local['fd'], 0); os.fsync(self.local['fd'])
                        self.local['fd'] = None
            finally:
                if fd is not None:
                    try:
                        if owned: unlock_fd(fd)
                    finally: os.close(fd)
                self.local['lock'].release()

    def occupied(self):
        fd, _ = _coordination_file(self.name)
        try:
            try: lock_fd(fd)
            except BlockingIOError: return True
            unlock_fd(fd); return False
        finally: os.close(fd)


class EffectFence:
    """Boot-specific monotonic shared latch; Stop does no open/rename/fsync.

    The latch is a retained MAP_SHARED page. Gate operations use the same
    cross-process mutex. Files are never removed, including after close, so a
    later helper for the same boot cannot reset its stopped state.
    """
    def __init__(self, root, boot):
        import re
        if type(boot) is not str or not re.fullmatch('[0-9a-f]{32}', boot):
            raise ValueError('WATCH_BOOT_REQUIRED')
        self.key, self.boot = str(plain(root)), boot
        self.lock = Mutex(['gate', self.key])
        self.handle, self.path = _coordination_file(['stop', self.key, boot], size=1)
        self.mapping = mmap.mmap(self.handle, 1)

    @contextmanager
    def held(self):
        with ExitStack() as stack:
            try: stack.enter_context(self.lock.held(milliseconds=1000))
            except BaseException:
                self.stop(); raise
            yield

    def check(self):
        from claude_watch import Held
        if self.handle is None: raise Held('WATCH_BOOT_STOPPED')
        info, current = os.fstat(self.handle), self.path.stat()
        if ((info.st_dev, info.st_ino, info.st_nlink) != (current.st_dev, current.st_ino, 1)
                or self.mapping[0] != 0): raise Held('WATCH_BOOT_STOPPED')

    def stop(self):
        if self.handle is None: raise ValueError('WATCH_STOP_EVENT_UNAVAILABLE')
        self.mapping[0] = 1

    def close(self):
        if self.handle is not None:
            self.mapping.close(); os.close(self.handle); self.handle = None


class OwnerLeaseRefused(ValueError):
    """Another dashboard holds the lease; no child was created."""


class ParentOwner:
    """Non-inheritable lifetime lease; another dashboard refuses immediately."""
    def __init__(self, root):
        self.handle, self.path = _coordination_file(['owner', str(plain(root))])
        try: lock_fd(self.handle)
        except BaseException as exc:
            os.close(self.handle); self.handle = None
            import errno
            if isinstance(exc, OSError) and exc.errno in (errno.EACCES, errno.EAGAIN):
                raise OwnerLeaseRefused('Another workspace dashboard already owns this setup.') from exc
            raise

    def close(self):
        if self.handle is not None:
            try: unlock_fd(self.handle)
            finally: os.close(self.handle); self.handle = None


class ContainmentRefused(ValueError):
    pass


class ContainedProcess:
    """Event-driven session supervision with an explicit process-group limit.

    The parent alone holds the lifetime-pipe writer. Its death signals EOF to
    a separate supervisor, which kills its own session group. No timer polls
    or PID-based parent liveness inference are involved. This primitive does
    NOT contain a descendant that creates another session, unlike a Windows Job.
    """
    def __init__(self, argv, cwd):
        import subprocess
        import sys
        if (type(argv) not in (list, tuple) or not argv or not command_fits(argv)
                or not Path(argv[0]).is_absolute() or not Path(cwd).is_absolute()):
            raise ContainmentRefused('Exact absolute process paths are required.')
        plain(argv[0]); plain(cwd)
        self._lock = threading.Lock()
        self._closed = False
        self._result = None
        parent_read, self._lifetime = os.pipe()
        self._status, status_write = os.pipe()
        self.process = None
        try:
            self.process = subprocess.Popen([sys.executable, '-I', '-S', '-B', __file__,
                '--supervise', str(parent_read), str(status_write), str(cwd), json.dumps(list(argv))],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                close_fds=True, pass_fds=(parent_read, status_write), start_new_session=True)
            self.pid = self.process.pid
        except BaseException:
            os.close(self._lifetime); self._lifetime = None
            os.close(self._status); self._status = None
            raise
        finally:
            os.close(parent_read); os.close(status_write)

    def wait(self, seconds=0):
        import math
        import subprocess
        if type(seconds) not in (int, float) or not math.isfinite(seconds) or not 0 <= seconds <= 40:
            raise ContainmentRefused('Invalid child wait budget.')
        with self._lock:
            if self.process is None: raise ContainmentRefused('The process handle is closed.')
            try: code = self.process.wait(timeout=seconds)
            except subprocess.TimeoutExpired: return None
            if self._result is None:
                # The status writer is supervisor-only and never inherited by
                # application children, so EOF is guaranteed after its exit.
                raw = os.read(self._status, 65)
                if len(raw) > 64: raise ContainmentRefused('Invalid child exit record.')
                try:
                    result = json.loads(raw)
                    if type(result) is not int: raise ValueError()
                    self._result = result
                except (ValueError, UnicodeError): self._result = code if code != 0 else 1
            return self._result

    def close(self, *, deadline=None):
        import math
        import signal
        if self._closed: return
        now = time.monotonic()
        if deadline is not None and (type(deadline) not in (int, float)
                or not math.isfinite(deadline) or deadline > now + 40):
            raise ContainmentRefused('Invalid parent containment deadline.')
        proposed = now + 5 if deadline is None else deadline
        self._close_deadline = min(getattr(self, '_close_deadline', proposed), proposed)
        with self._lock:
            if self._lifetime is not None:
                os.close(self._lifetime); self._lifetime = None
            # The original unreaped supervisor reserves this process-group ID.
            # Force the group down as well as closing its lifetime pipe.
            if self.process is not None:
                try: os.killpg(self.pid, signal.SIGKILL)
                except ProcessLookupError: pass
        if self.wait(max(0, min(5, self._close_deadline - time.monotonic()))) is None:
            raise ContainmentRefused('The contained process has not exited.')
        with self._lock:
            os.close(self._status); self._status = None
            self.process = None; self._closed = True


def child_is_contained():
    # This is membership evidence, not a claim of sandbox or cgroup isolation.
    group = os.environ.get('CAIRN_ADE_POSIX_GROUP', '')
    if (not group.isdecimal() or int(group) <= 1 or os.getsid(0) != int(group)
            or os.getpgid(0) != int(group) or os.getpid() == int(group)):
        raise ContainmentRefused('The child is outside its supervisor session.')


def _supervise(parent_fd, status_fd, cwd, argv):
    """Private child entry; SIGCHLD and parent-pipe EOF are the only wakes."""
    import select
    import signal
    import subprocess
    group = os.getpid()
    if os.getsid(0) != group or os.getpgid(0) != group: raise ContainmentRefused('Supervisor session required.')
    os.set_inheritable(parent_fd, False); os.set_inheritable(status_fd, False)
    wake_read, wake_write = os.pipe()
    os.set_blocking(wake_write, False)
    signal.signal(signal.SIGCHLD, lambda *_: None)
    signal.set_wakeup_fd(wake_write)
    try:
        if select.select([parent_fd], [], [], 0)[0]: return
        environment = {**os.environ, 'CAIRN_ADE_POSIX_GROUP': str(group)}
        child = subprocess.Popen(argv, cwd=cwd, env=environment, close_fds=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        while True:
            if child.poll() is not None:
                os.write(status_fd, json.dumps(child.returncode).encode())
                return
            ready, _, _ = select.select([parent_fd, wake_read], [], [])
            if parent_fd in ready: return
            if wake_read in ready: os.read(wake_read, 4096)
    finally:
        # Includes this supervisor. Its own PID remains reserved until this
        # signal, preventing cleanup from targeting a later unrelated group.
        os.killpg(group, signal.SIGKILL)


def require_supported():
    import sys
    if os.name != 'posix' or sys.platform not in ('linux', 'darwin'):
        raise ValueError('ADE requires Windows, Linux or macOS.')
    import fcntl
    if not all(hasattr(os, name) for name in ('killpg', 'setsid', 'O_NOFOLLOW')):
        raise ValueError('Required POSIX supervision primitives are unavailable.')


if __name__ == '__main__':
    import sys
    if len(sys.argv) != 6 or sys.argv[1] != '--supervise':
        raise SystemExit('Private supervisor entry only.')
    _supervise(int(sys.argv[2]), int(sys.argv[3]), sys.argv[4], json.loads(sys.argv[5]))


def context_environment(directory, source=None):
    source = os.environ if source is None else source
    env = {}
    home = str(directory)
    env.update({'HOME':home,'TMPDIR':home,'TEMP':home,'TMP':home})
    env.update({'HF_HUB_OFFLINE':'1','TRANSFORMERS_OFFLINE':'1','PIP_NO_INDEX':'1',
                'UV_OFFLINE':'1','PYTHON_MANAGER_AUTOMATIC_INSTALL':'false','PYTHONDONTWRITEBYTECODE':'1'})
    return env
