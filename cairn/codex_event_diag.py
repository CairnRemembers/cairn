"""Two bounded event-diagnostic files with a stable Windows byte lock."""
from contextlib import contextmanager
from datetime import datetime, timezone
import errno
import json
import os
if os.name == "nt":
    import msvcrt
else:
    import fcntl
import time

from .capture_fence import windows_lock_busy

NAME = "codex_event_diag.log"
LIMIT = 256 * 1024


@contextmanager
def locked(path):
    with path.with_suffix(".lock").open("a+b") as lock:
        deadline = time.monotonic() + 0.2
        while True:
            lock.seek(0)
            try:
                if os.name == "nt":
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as exc:
                busy = windows_lock_busy(exc) if os.name == "nt" else exc.errno in (errno.EACCES, errno.EAGAIN, errno.EWOULDBLOCK)
                if not busy or time.monotonic() >= deadline:
                    raise
                time.sleep(0.005)
        yield


def append(home, outcome, reason, invocation):
    path = home / NAME
    with locked(path):
        row = dict(ts=datetime.now(timezone.utc).isoformat(), source="codex-event-v1",
                   outcome=outcome, reason=reason, invocation=invocation)
        data = json.dumps(row, separators=(",", ":")).encode() + b"\n"
        if len(data) > LIMIT:
            raise ValueError("event diagnostic too long")
        if path.exists() and path.stat().st_size + len(data) > LIMIT:
            os.replace(path, path.with_suffix(".log.1"))
        with path.open("ab") as stream:
            stream.write(data)


def retained(path):
    # Health stays read-only even on a fresh or disabled vault.
    def read_part(file):
        with file.open("rb") as stream:
            data = stream.read(LIMIT + 1)
        if len(data) > LIMIT:
            raise ValueError("event diagnostic exceeds its limit")
        return data

    with path.with_suffix(".lock").open("rb") as lock:
        if os.name == "nt":
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBRLCK, 1)
        else:
            fcntl.flock(lock.fileno(), fcntl.LOCK_SH | fcntl.LOCK_NB)
        older = path.with_suffix(".log.1")
        return (read_part(older) if older.exists() else b"") + read_part(path)
