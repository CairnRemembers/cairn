"""Bounded live-prefix evidence. Appends beyond the frontier convey no authority.

The logical deadline discards late results; it cannot preempt an OS syscall.
Only typed LIVE_SOURCE_DEFER retries; corruption always remains permanent.
"""
from contextvars import ContextVar
from dataclasses import dataclass, field
import hashlib
import json
import os
import time
import platform_api as host
import native_snapshot as strict

class LiveSourceDefer(Exception):
    """LIVE_SOURCE_DEFER: no evidence and no permission for effects."""

_current = ContextVar('live_admission', default=None)

class Cycle:
    def __init__(self, owner, clock=time.monotonic):
        self.owner, self.clock = owner, clock
        self.deadline = clock() + 2.0
        self.memo, self.checks, self.commits, self.sizes = {}, [], [], {}
    def check(self):
        if self.clock() >= self.deadline: raise LiveSourceDefer()
    def finish(self):
        for check in self.checks:
            self.check(); check()
        self.check()
        for commit in self.commits: commit()

def current():
    cycle = _current.get()
    if cycle is None: raise RuntimeError('An admission cycle is required.')
    cycle.check()
    return cycle

def run(owner, operation, *, clock=time.monotonic, sleep=time.sleep):
    active = _current.get()
    if active is not None:
        if active.owner is not owner: raise strict.Held('Mixed admission owners.')
        active.check()
        return operation()
    cycle = Cycle(owner, clock)
    token = _current.set(cycle)
    try:
        for attempt in range(3):
            cycle.memo.clear(); cycle.checks.clear(); cycle.commits.clear(); cycle.sizes.clear()
            try:
                cycle.check()
                result = operation()
                cycle.finish()
                return result
            except LiveSourceDefer:
                cycle.check()
                if attempt == 2: raise
                sleep(min((.02, .04)[attempt], max(0, cycle.deadline-clock())))
        raise LiveSourceDefer()
    finally: _current.reset(token)

@dataclass(frozen=True)
class LivePrefix:
    path: str
    root: str
    stamp: tuple
    handle_stamp: tuple
    raw: bytes
    sha256: str
    rows: int
    cycle: Cycle = field(repr=False, compare=False)
    status: str = 'LIVE_PREFIX_NOT_AUTHENTICATED'

def _size(cycle, key, info, identity, minimum):
    cycle.check()
    stamp = strict._stamp(info)
    if stamp[:2] != identity or stamp[2] < max(minimum, cycle.sizes.get(key, 0)):
        raise strict.Held('Live source replaced or shrank.')
    if stamp[2] > strict.MAX_BYTES: raise strict.Held('Native source exceeds byte bound.')
    cycle.sizes[key] = stamp[2]
    return stamp

def _bytes(stream, size, cycle):
    chunks=[]
    while size:
        cycle.check()
        raw=stream.read(min(65536,size))
        cycle.check()
        if not raw: raise strict.Held('Live source shrank during read.')
        chunks.append(raw); size-=len(raw)
    return b''.join(chunks)

def _read(path, root):
    c=current(); c.check()
    resolved,base=strict._resolve(path,root)
    first=strict._stamp(resolved.stat()); key=object()
    _size(c,key,resolved.stat(),first[:2],first[2])
    try:
        with host.pinned_file(resolved,shared_write=True) as stream:
            opened=_size(c,key,os.fstat(stream.fileno()),first[:2],first[2])
            raw=_bytes(stream,first[2],c)
            frontier=raw.rfind(b'\n')+1
            if not frontier: raise LiveSourceDefer()
            raw=raw[:frontier]; rows=0
            for line in raw.split(b'\n')[:-1]:
                c.check(); rows+=1
                if rows>strict.MAX_ROWS: raise strict.Held('Native record count exceeds bound.')
                if not line.strip(): raise strict.Held('Empty native record.')
                obj=json.loads(line.decode('utf-8'),object_pairs_hook=strict._pairs,parse_constant=strict._constant)
                if not isinstance(obj,dict): raise strict.Held('Native record is not an object.')
            _size(c,key,os.fstat(stream.fileno()),first[:2],first[2])
            again,base_again=strict._resolve(path,root)
            if (again,base_again)!=(resolved,base): raise strict.Held('Live path changed.')
            stamp=_size(c,key,again.stat(),first[:2],first[2])
    except OSError as exc:
        if host.live_read_busy(exc): raise LiveSourceDefer() from None
        raise
    snap=LivePrefix(str(resolved),str(base),stamp,opened,raw,hashlib.sha256(raw).hexdigest(),rows,c)
    c.sizes[id(snap)]=c.sizes.pop(key)
    recheck(snap)
    c.checks.append(lambda:recheck(snap))
    return snap

def read(path, root):
    active=_current.get()
    return run(active.owner if active else object(),lambda:_read(path,root))

def recheck(snap):
    if type(snap) is not LivePrefix: raise strict.Held('Expected live-prefix evidence.')
    c=snap.cycle; c.check()
    path,base=strict._resolve(snap.path,snap.root)
    if (str(path),str(base))!=(snap.path,snap.root): raise strict.Held('Live path changed.')
    try:
        _size(c,id(snap),path.stat(),snap.stamp[:2],snap.stamp[2])
        with host.pinned_file(path,shared_write=True) as stream:
            _size(c,id(snap),os.fstat(stream.fileno()),snap.stamp[:2],snap.stamp[2])
            if _bytes(stream,len(snap.raw),c)!=snap.raw: raise strict.Held('Live prefix changed.')
            _size(c,id(snap),os.fstat(stream.fileno()),snap.stamp[:2],snap.stamp[2])
            again,root_again=strict._resolve(snap.path,snap.root)
            if (again,root_again)!=(path,base): raise strict.Held('Live path changed.')
            _size(c,id(snap),again.stat(),snap.stamp[:2],snap.stamp[2])
    except OSError as exc:
        if host.live_read_busy(exc): raise LiveSourceDefer() from None
        raise
    c.check()
    return snap
