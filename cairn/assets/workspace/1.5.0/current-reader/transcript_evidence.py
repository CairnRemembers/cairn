"""Optional local operator evidence. Bounded reads, no receipt/lease writes."""
from contextlib import contextmanager
import json
import os
from pathlib import Path

from .project_transcript import NODE, UUID, TARGET


@contextmanager
def shared_reader(path):
    """Grant delete sharing; not a promise that Windows can replace an open target.

    Use only immutable receipts and append-only event logs, never mutable lease/state.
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


def read_bytes(path,limit,tail=False):
    with shared_reader(path) as f:
        if tail:
            size=f.seek(0,2);f.seek(max(0,size-limit))
            data=f.read(limit)
            return data.split(b'\n',1)[-1] if size>limit else data
        data=f.read(limit+1)
        if len(data)>limit:raise ValueError('Evidence file exceeds bound')
        return data


def read_json(path):
    try:
        value=json.loads(read_bytes(path,65536))
        return value if isinstance(value,dict) else {}
    except (OSError,ValueError):return {}


class Evidence:
    def __init__(self,root):
        self.root=Path(root)
        self.first_event=None;self.last_failure=None
        self.queued={}
        try:
            for line in read_bytes(self.root/'events.jsonl',2*1024*1024,tail=True).splitlines():
                try:e=json.loads(line)
                except ValueError:continue
                if not isinstance(e,dict):continue
                if isinstance(e.get('at'),str):
                    if self.first_event is None:self.first_event=e['at']
                    if e.get('state')=='FAILED':self.last_failure=e
                if isinstance(e,dict) and e.get('state')=='QUEUED' and NODE.fullmatch(str(e.get('node',''))) and UUID.fullmatch(str(e.get('queue_id',''))):
                    self.queued[e['node']]=e
        except (OSError,ValueError):pass

    def receipt(self,folder,node):
        r=read_json(self.root/folder/(node+'.json'))
        if r.get('target')!=TARGET or r.get('node')!=node or not UUID.fullmatch(str(r.get('turn_id',''))):return {}
        return r

    def delivery(self,node):
        if not NODE.fullmatch(node):return []
        result=[];e=self.queued.get(node)
        if e:result.append({'label':'queued for Codex','queue_id':e['queue_id'],'at':e.get('at'),'source':'events.jsonl (bounded tail)'})
        observed=self.receipt('wake-observed',node)
        if observed.get('basis')=='local_read_thread_native_notice_attestation' and UUID.fullmatch(str(observed.get('item_id',''))) and UUID.fullmatch(str(observed.get('queue_id',''))) and len(observed.get('notice_sha256',''))==64:
            if e is None or observed['queue_id']==e['queue_id']:
                result.append({'label':'notice observed in Codex chat (local attestation)','source':'wake-observed/'+node+'.json','turn_id':observed['turn_id']})
        read=self.receipt('consumed',node)
        if read.get('basis')=='local_read_thread_attestation':
            result.append({'label':'marked read by Codex','at':read.get('at'),'source':'consumed/'+node+'.json','turn_id':read['turn_id']})
        return result

    def health(self):
        # Dispatch/failure logs do not establish current watcher liveness.
        codex={'state':'unknown','reason':'No readable watcher events; current state unknown'}
        if self.last_failure:
            codex.update(reason='Last recorded watcher failure; current state unknown',
                         observed_at=self.last_failure['at'],error_type=self.last_failure.get('error_type','unspecified'))
        elif self.first_event:
            codex.update(reason='No failure recorded in available tail since this observation; current state unknown',
                         observed_at=self.first_event)
        return {'codex':codex,'claude':{'state':'unknown'},'specs':{'state':'unknown'}}
