"""Windows-only watcher primitives. No launch, native send or authority source.

Process command inspection fails closed on unsupported Windows implementations.
Only hashes/creation identities leave the probe; never persist command contents.
"""
from contextlib import contextmanager, ExitStack
import ctypes
from ctypes import wintypes as W
import hashlib
import json
import os
from pathlib import Path
import stat

from claude_watch import Held, GateBusy


def need(value, code):
    if not value:raise Held(code)


def api(library, name, result, *arguments):
    fn=getattr(library,name);fn.restype=result;fn.argtypes=arguments;return fn


def kernel():
    need(os.name=='nt','WATCH_WINDOWS_REQUIRED')
    return ctypes.WinDLL('kernel32',use_last_error=True)


def plain(path):
    path=Path(path)
    need(path.is_absolute() and '..' not in path.parts and not str(path).startswith('\\\\')
         and ':' not in str(path)[2:], 'WATCH_PLAIN_LOCAL_PATH_REQUIRED')
    info=path.lstat()
    need(not stat.S_ISLNK(info.st_mode) and not getattr(info,'st_file_attributes',0)&0x400,
         'WATCH_REPARSE_REFUSED')
    return path


@contextmanager
def directory(path):
    """Pin every directory component without delete sharing until I/O finishes.

    Open each as a reparse point, reject reparse attributes, then retain its
    handle before opening children. No component can be renamed behind us.
    """
    path=Path(path);k=kernel()
    create=api(k,'CreateFileW',W.HANDLE,W.LPCWSTR,W.DWORD,W.DWORD,W.LPVOID,W.DWORD,W.DWORD,W.HANDLE)
    close=api(k,'CloseHandle',W.BOOL,W.HANDLE)
    attrs=api(k,'GetFileInformationByHandleEx',W.BOOL,W.HANDLE,ctypes.c_int,W.LPVOID,W.DWORD)
    class Tags(ctypes.Structure):_fields_=[('attributes',W.DWORD),('tag',W.DWORD)]
    handles=[]
    try:
        for component in (*reversed(path.parents),path):
            plain(component)
            # LIST_DIRECTORY is essential: metadata-only access does not
            # participate in Windows sharing checks and cannot pin a name.
            h=create(str(component),0x00100081,3,None,3,0x02200000,None)
            need(h not in (None,ctypes.c_void_p(-1).value),'WATCH_DIRECTORY_OPEN_FAILED')
            handles.append(h);tag=Tags()
            need(attrs(h,9,ctypes.byref(tag),ctypes.sizeof(tag)) and tag.attributes&0x10
                 and not tag.attributes&0x400,'WATCH_DIRECTORY_NOT_PLAIN')
        yield path
    finally:
        for h in reversed(handles):close(h)


@contextmanager
def pinned_file(path, *, shared_write=False):
    """Open an existing plain file; deny replacement and (normally) writes."""
    path=Path(path);k=kernel()
    create=api(k,'CreateFileW',W.HANDLE,W.LPCWSTR,W.DWORD,W.DWORD,W.LPVOID,W.DWORD,W.DWORD,W.HANDLE)
    close=api(k,'CloseHandle',W.BOOL,W.HANDLE)
    with directory(path.parent):
        plain(path)
        h=create(str(path),0x80000000,3 if shared_write else 1,None,3,0x00200000,None)
        if h in (None,ctypes.c_void_p(-1).value):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            plain(path)
            import msvcrt
            fd=msvcrt.open_osfhandle(int(h),os.O_RDONLY|os.O_BINARY);h=None
            with os.fdopen(fd,'rb') as stream:
                info=os.fstat(stream.fileno())
                need(stat.S_ISREG(info.st_mode) and not getattr(info,'st_file_attributes',0)&0x400,
                     'WATCH_FILE_NOT_PLAIN')
                yield stream
        finally:
            if h is not None:close(h)


@contextmanager
def locked_snapshot(path):
    """Read through a shared whole-file lock, including SQLite's lock bytes.

    Existing idle writer handles are allowed, active exclusive locks refuse
    immediately. No database engine opens the source or creates sidecars.
    """
    import msvcrt
    class Overlapped(ctypes.Structure):
        _fields_=[('Internal',ctypes.c_size_t),('InternalHigh',ctypes.c_size_t),
                  ('Offset',W.DWORD),('OffsetHigh',W.DWORD),('hEvent',W.HANDLE)]
    k=kernel()
    lock=api(k,'LockFileEx',W.BOOL,W.HANDLE,W.DWORD,W.DWORD,W.DWORD,W.DWORD,ctypes.POINTER(Overlapped))
    unlock=api(k,'UnlockFileEx',W.BOOL,W.HANDLE,W.DWORD,W.DWORD,W.DWORD,ctypes.POINTER(Overlapped))
    with pinned_file(path,shared_write=True) as stream:
        handle=msvcrt.get_osfhandle(stream.fileno());overlap=Overlapped()
        if not lock(handle,1,0,0xffffffff,0xffffffff,ctypes.byref(overlap)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:yield stream
        finally:
            if not unlock(handle,0,0xffffffff,0xffffffff,ctypes.byref(overlap)):
                raise ctypes.WinError(ctypes.get_last_error())


def read(path, limit):
    with pinned_file(path) as stream:
        need(os.fstat(stream.fileno()).st_size<=limit,'WATCH_FILE_TOO_LARGE')
        raw=stream.read(limit+1)
        need(len(raw)<=limit,'WATCH_FILE_TOO_LARGE')
        return raw


def file_sha(path, limit=32<<20):
    return hashlib.sha256(read(path,limit)).hexdigest()


def token(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()


def process(pid):
    """Read PID, creation FILETIME, executable and command identity atomically.

    NtQueryInformationProcess class 60 is supported by the qualified desktop;
    absent/changed layout is a hold, never a fallback to PID-only evidence.
    The process handle pins identity throughout both queries and liveness checks.
    """
    need(type(pid) is int and pid>0,'WATCH_BAD_PID');k=kernel()
    open_process=api(k,'OpenProcess',W.HANDLE,W.DWORD,W.BOOL,W.DWORD)
    close=api(k,'CloseHandle',W.BOOL,W.HANDLE)
    wait=api(k,'WaitForSingleObject',W.DWORD,W.HANDLE,W.DWORD)
    times=api(k,'GetProcessTimes',W.BOOL,W.HANDLE,*([ctypes.POINTER(W.FILETIME)]*4))
    query=api(k,'QueryFullProcessImageNameW',W.BOOL,W.HANDLE,W.DWORD,W.LPWSTR,ctypes.POINTER(W.DWORD))
    h=open_process(0x1000|0x100000,False,pid)
    need(h,'WATCH_PROCESS_INACCESSIBLE')
    try:
        need(wait(h,0)==258,'WATCH_PROCESS_NOT_LIVE')
        stamps=[W.FILETIME() for _ in range(4)]
        need(times(h,*(ctypes.byref(x) for x in stamps)),'WATCH_CREATION_UNAVAILABLE')
        created=str((stamps[0].dwHighDateTime<<32)|stamps[0].dwLowDateTime)
        image=ctypes.create_unicode_buffer(32768);length=W.DWORD(len(image))
        need(query(h,0,image,ctypes.byref(length)),'WATCH_IMAGE_UNAVAILABLE')
        class Unicode(ctypes.Structure):
            _fields_=[('length',W.USHORT),('maximum',W.USHORT),('buffer',ctypes.c_void_p)]
        nt=ctypes.WinDLL('ntdll',use_last_error=True)
        command=api(nt,'NtQueryInformationProcess',W.LONG,W.HANDLE,W.ULONG,W.LPVOID,W.ULONG,ctypes.POINTER(W.ULONG))
        size=W.ULONG();command(h,60,None,0,ctypes.byref(size))
        need(ctypes.sizeof(Unicode)<=size.value<=65536,'WATCH_COMMAND_BOUND')
        buf=ctypes.create_string_buffer(size.value)
        need(command(h,60,buf,len(buf),ctypes.byref(size))==0,'WATCH_COMMAND_UNAVAILABLE')
        value=Unicode.from_buffer(buf);start=ctypes.addressof(buf)
        need(value.length%2==0 and value.buffer is not None
             and start+ctypes.sizeof(Unicode)<=value.buffer
             and value.buffer+value.length<=start+len(buf),'WATCH_COMMAND_LAYOUT')
        text=ctypes.wstring_at(value.buffer,value.length//2)
        shell=ctypes.WinDLL('shell32',use_last_error=True)
        split=api(shell,'CommandLineToArgvW',ctypes.POINTER(W.LPWSTR),W.LPCWSTR,ctypes.POINTER(ctypes.c_int))
        free=api(k,'LocalFree',W.HLOCAL,W.HLOCAL);count=ctypes.c_int()
        argv=split(text,ctypes.byref(count));need(argv,'WATCH_COMMAND_PARSE')
        try:arguments=[argv[i] for i in range(count.value)]
        finally:free(ctypes.cast(argv,W.HLOCAL))
        need(1<=len(arguments)<=32 and wait(h,0)==258,'WATCH_PROCESS_CHANGED')
        executable=plain(image.value)
        need(os.path.normcase(arguments[0])==os.path.normcase(str(executable)),'WATCH_IMAGE_COMMAND_MISMATCH')
        arguments[0]=os.path.normcase(str(executable))
        return {'pid':pid,'created':created,'image_sha256':file_sha(executable),
                'image_path_sha256':token(arguments[0]),'command_sha256':token(arguments)}
    finally:close(h)


def matches(record):
    try:return isinstance(record,dict) and process(record['pid'])==record
    except (OSError,ValueError,TypeError,KeyError,AttributeError):return False


class Mutex:
    """Thread-owned Windows mutex. Gate waits are bounded; singleton never waits."""
    def __init__(self, name):
        self.name='Local\\CairnADEClaude_'+token(name);self.k=kernel()
        self.create=api(self.k,'CreateMutexW',W.HANDLE,W.LPVOID,W.BOOL,W.LPCWSTR)
        self.wait=api(self.k,'WaitForSingleObject',W.DWORD,W.HANDLE,W.DWORD)
        self.release=api(self.k,'ReleaseMutex',W.BOOL,W.HANDLE)
        self.close=api(self.k,'CloseHandle',W.BOOL,W.HANDLE)

    @contextmanager
    def held(self, *, milliseconds=0, abandoned_ok=False, retry_busy=False):
        h=self.create(None,False,self.name);need(h,'WATCH_MUTEX_UNAVAILABLE');owned=False
        try:
            state=self.wait(h,milliseconds);owned=state in (0,0x80)
            if state==258 and retry_busy:
                raise GateBusy('WATCH_MUTEX_BUSY')
            need(owned,'WATCH_MUTEX_BUSY')
            need(state!=0x80 or abandoned_ok,'WATCH_ABANDONED_GATE')
            yield
        finally:
            if owned:self.release(h)
            self.close(h)

    def occupied(self):
        """Independent check: abandoned or unowned objects never prove readiness."""
        h=self.create(None,False,self.name)
        if not h:return False
        state=self.wait(h,0)
        if state in (0,0x80):self.release(h)
        self.close(h)
        return state==258


class EffectFence:
    """One data-root gate plus a monotonic, boot-specific Stop event.

    Parent, child and helper hold independent handles to the same event. Stop
    needs no filesystem write and cannot be undone within a boot. This also
    disables output when publishing the durable STOPPED record fails.
    """
    def __init__(self, root, boot):
        import re
        need(isinstance(boot,str) and re.fullmatch('[0-9a-f]{32}',boot),'WATCH_BOOT_REQUIRED')
        self.key=os.path.normcase(str(plain(root)));self.boot=boot
        self.lock=Mutex(['gate',self.key]);k=kernel()
        create=api(k,'CreateEventW',W.HANDLE,W.LPVOID,W.BOOL,W.BOOL,W.LPCWSTR)
        self.wait=api(k,'WaitForSingleObject',W.DWORD,W.HANDLE,W.DWORD)
        self.signal=api(k,'SetEvent',W.BOOL,W.HANDLE)
        self.release=api(k,'CloseHandle',W.BOOL,W.HANDLE)
        self.handle=create(None,True,False,'Local\\CairnADEStop_'+token([self.key,boot]))
        need(self.handle,'WATCH_STOP_EVENT_UNAVAILABLE')

    @contextmanager
    def held(self):
        with ExitStack() as stack:
            try:stack.enter_context(self.lock.held(milliseconds=1000))
            except BaseException:
                # A timed-out/abandoned barrier has not proved a clean Stop.
                # Latch the boot anyway so later entrants cannot emit anew.
                self.stop()
                raise
            yield

    def check(self):
        need(self.handle and self.wait(self.handle,0)==258,'WATCH_BOOT_STOPPED')

    def stop(self):
        need(self.handle and self.signal(self.handle),'WATCH_STOP_EVENT_UNAVAILABLE')

    def close(self):
        if self.handle:self.release(self.handle);self.handle=None
