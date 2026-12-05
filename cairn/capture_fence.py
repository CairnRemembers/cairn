"""Windows cooperative hook/worker fence. No deployment or consent inference.

Every participating hook, worker and future cutover operation must hold this
same stable file for its entire mutation interval. Do not remove stale locks:
Windows releases the byte lock on process death. Same-user hostile writes and
pre-existing hooks that do not import this module remain outside this contract.
"""
import errno
import os
if os.name == "nt":
    import msvcrt
else:
    import fcntl
import re
from pathlib import Path
import threading
import time


class FenceHeld(RuntimeError):
    pass


def windows_lock_busy(exc):
    """Classify only LK_NBLCK's documented locking violation.

    EDEADLOCK belongs to the blocking CRT modes, which we do not use.
    A supplied Windows code must also identify a lock violation (33).
    Call only around locking(), never around file open/seek/stat/close.
    """
    return exc.errno == errno.EACCES and getattr(exc, 'winerror', None) in (None, 33)



def normalize_windows_path(path):
    """Strip only an equivalent verbatim drive prefix, before any filesystem I/O."""
    value = os.fspath(path)
    if not isinstance(value, str) or not value or "\x00" in value:
        raise FenceHeld("capture_fence_path")
    windows = value.replace("/", "\\")
    if ".." in windows.split("\\") or windows.startswith(("\\\\.\\", "\\??\\", "\\\\??\\")):
        raise FenceHeld("capture_fence_path")
    if windows.startswith("\\\\?\\"):
        if value != windows or not re.match(r"^\\\\\?\\[A-Za-z]:\\", value):
            raise FenceHeld("capture_fence_path")
        value = value[4:]
        # Verbatim names bypass Win32 trimming/reserved-name semantics. Never
        # turn such a name into an alias for a different file or device.
        parts = value[3:].split("\\")
        for index, part in enumerate(parts):
            if (not part and index != len(parts)-1
                    or part in (".", "..") or part.endswith((" ", "."))
                    or any(ord(c) < 32 or c in '<>:"|?*' for c in part)
                    or re.match(r"(?i)^(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)", part)):
                raise FenceHeld("capture_fence_path")
    return value


def _is_reparse(p):
    if os.name == "nt":
        return bool(p.lstat().st_file_attributes & 0x400)
    return p.is_symlink()


def canonical(path):
    try:
        raw=Path(normalize_windows_path(path)).absolute()
        for p in (raw,*raw.parents):
            if p.exists() and _is_reparse(p):
                raise FenceHeld('capture_fence_reparse')
        result=Path(normalize_windows_path(raw.resolve(strict=True)))
        for p in (result,*result.parents):
            if _is_reparse(p):
                raise FenceHeld('capture_fence_reparse')
        return result
    except OSError:
        raise FenceHeld('capture_fence_unavailable') from None


class CaptureFence:
    def __init__(self,home,deadline=None):
        self.stream=None
        self.home=canonical(home)
        self.path=self.home/'capture-owner.lock'
        self.pid=os.getpid();self.thread=threading.get_ident()
        try:
            if self.path.exists():canonical(self.path)
            self.stream=self.path.open('a+b')
            self.stream.seek(0)
            while True:
                try:
                    if os.name == "nt":
                        msvcrt.locking(self.stream.fileno(),msvcrt.LK_NBLCK,1)
                    else:
                        fcntl.flock(self.stream.fileno(),fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError as exc:
                    busy = windows_lock_busy(exc) if os.name == "nt" else exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK)
                    if not busy:
                        raise
                    remaining=0 if deadline is None else deadline-time.monotonic()
                    if remaining<=0:
                        raise FenceHeld('capture_fence_busy') from None
                    time.sleep(min(0.025,remaining))
            st=os.fstat(self.stream.fileno());self.identity=(st.st_dev,st.st_ino)
            self.assert_active(home)
        except BaseException:
            self.close();raise

    def assert_active(self,home):
        if self.stream is None or self.stream.closed:raise FenceHeld('capture_fence_closed')
        if (self.pid,self.thread)!=(os.getpid(),threading.get_ident()):raise FenceHeld('capture_fence_context')
        if canonical(home)!=self.home:raise FenceHeld('capture_fence_root')
        p=canonical(self.path)
        try:
            a=p.stat();b=os.fstat(self.stream.fileno())
            if (a.st_dev,a.st_ino)!=self.identity or (b.st_dev,b.st_ino)!=self.identity:
                raise FenceHeld('capture_fence_replaced')
        except OSError:raise FenceHeld('capture_fence_unavailable') from None

    def close(self):
        if self.stream is not None:self.stream.close();self.stream=None
    def __enter__(self):return self
    def __exit__(self,*exc):self.close()
