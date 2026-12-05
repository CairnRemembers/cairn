"""Read-only Codex watcher report for the ADE readiness contract."""
from datetime import datetime, timezone
from contextlib import contextmanager
import os
import json
from pathlib import Path


@contextmanager
def shared_reader(path):
    """Short-lived shared handle for the legacy lease only.

    This legacy lane must retire before its old watcher is re-armed.
    Do not retarget it to an active mutable watcher.
    """
    if os.name != 'nt':
        with open(path,'rb') as f:yield f
        return
    import ctypes
    from ctypes import wintypes
    import msvcrt
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    create=kernel.CreateFileW
    create.argtypes=[wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,wintypes.LPVOID,wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE]
    create.restype=wintypes.HANDLE
    close=kernel.CloseHandle;close.argtypes=[wintypes.HANDLE];close.restype=wintypes.BOOL
    handle=create(str(path),0x80000000,1|2|4,None,3,0x80,None)
    if handle == ctypes.c_void_p(-1).value:raise ctypes.WinError(ctypes.get_last_error())
    try:fd=msvcrt.open_osfhandle(handle,os.O_RDONLY|os.O_BINARY)
    except BaseException:
        close(handle);raise
    with os.fdopen(fd,'rb') as f:yield f


def _iso(value):
    return value.astimezone(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00', 'Z')


def _time(value):
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def report(lease_path, session, title, now=None):
    now = now or datetime.now(timezone.utc)
    lease_path = Path(lease_path)
    evidence = []
    lease = None
    try:
        with shared_reader(lease_path) as source:
            raw = source.read(16385)
        if len(raw) > 16384:
            raise ValueError('lease exceeds read bound')
        lease = json.loads(raw)
        if not isinstance(lease, dict) or lease.get('target') != session:
            raise ValueError('lease belongs to another chat')
    except (OSError, ValueError, TypeError):
        lease = None

    state = 'unknown'
    listener_state = 'unknown'
    until = None
    if lease is not None:
        heartbeat = _time(lease.get('heartbeat'))
        expires = lease.get('expires_unix')
        try:
            until_dt = datetime.fromtimestamp(expires, timezone.utc) if type(expires) in (int, float) else None
        except (OverflowError, OSError, ValueError):
            until_dt = None
        until = _iso(until_dt) if until_dt else None
        evidence.append(dict(type='codex_watcher_lease', ref=str(lease_path),
                             at=_iso(heartbeat) if heartbeat else None,
                             label='Local watcher lease; app sign-in and native message consumption are not proved.'))
        fresh = heartbeat is not None and 0 <= (now - heartbeat).total_seconds() <= 15
        if lease.get('state') == 'ARMED' and fresh and until_dt and until_dt > now:
            state, listener_state = 'ready', 'active'
        elif lease.get('state') in ('EXPIRED', 'STOPPED') or (until_dt and until_dt <= now):
            state, listener_state = 'needs_reconnect', 'expired' if lease.get('state') != 'STOPPED' else 'stopped'

    steps = [f'Open the Codex chat "{title}".', 'Type: arm your watcher',
             'Wait for a fresh listener lease to be reported.']
    return dict(session=session, state=state,
                label='Listening (reported)' if state == 'ready' else
                      'Needs reconnect' if state == 'needs_reconnect' else 'Availability unknown',
                listener=dict(state=listener_state, until=until, evidence=list(evidence)),
                activity=dict(state='unknown', last_at=None, evidence=[]),
                reconnect=None if state == 'ready' else dict(steps=steps),
                evidence=list(evidence), checked_at=_iso(now))
