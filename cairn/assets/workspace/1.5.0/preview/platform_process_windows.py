"""Windows Job containment and dashboard exclusion; verified facade only."""
import ctypes
from ctypes import wintypes as W
import hashlib
import math
import os
from pathlib import Path
import subprocess
import threading
import time

class Held(ValueError):
    pass

def need(value, message):
    if not value:
        raise Held(message)

class ContainmentRefused(ValueError):
    pass


class STARTUPINFO(ctypes.Structure):
    _fields_ = [("cb", W.DWORD), ("lpReserved", W.LPWSTR),
                ("lpDesktop", W.LPWSTR), ("lpTitle", W.LPWSTR),
                ("dwX", W.DWORD), ("dwY", W.DWORD), ("dwXSize", W.DWORD),
                ("dwYSize", W.DWORD), ("dwXCountChars", W.DWORD),
                ("dwYCountChars", W.DWORD), ("dwFillAttribute", W.DWORD),
                ("dwFlags", W.DWORD), ("wShowWindow", W.WORD),
                ("cbReserved2", W.WORD), ("lpReserved2", ctypes.c_void_p),
                ("hStdInput", W.HANDLE), ("hStdOutput", W.HANDLE),
                ("hStdError", W.HANDLE)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", W.HANDLE), ("hThread", W.HANDLE),
                ("dwProcessId", W.DWORD), ("dwThreadId", W.DWORD)]


class BASIC_LIMIT(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_longlong),
                ("PerJobUserTimeLimit", ctypes.c_longlong),
                ("LimitFlags", W.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", W.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", W.DWORD), ("SchedulingClass", W.DWORD)]


class IO_COUNTERS(ctypes.Structure):
    _fields_ = [(name, ctypes.c_ulonglong) for name in (
        "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
        "ReadTransferCount", "WriteTransferCount", "OtherTransferCount")]


class EXTENDED_LIMIT(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", BASIC_LIMIT),
                ("IoInfo", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t)]


def api():
    if not hasattr(ctypes, "WinDLL"):
        raise ContainmentRefused("Windows process containment is unavailable.")
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    signatures = {
        "CreateJobObjectW": (W.HANDLE, [ctypes.c_void_p, W.LPCWSTR]),
        "SetInformationJobObject": (W.BOOL, [W.HANDLE, ctypes.c_int, ctypes.c_void_p, W.DWORD]),
        "CreateProcessW": (W.BOOL, [W.LPCWSTR, W.LPWSTR, ctypes.c_void_p,
            ctypes.c_void_p, W.BOOL, W.DWORD, ctypes.c_void_p, W.LPCWSTR,
            ctypes.POINTER(STARTUPINFO), ctypes.POINTER(PROCESS_INFORMATION)]),
        "AssignProcessToJobObject": (W.BOOL, [W.HANDLE, W.HANDLE]),
        "ResumeThread": (W.DWORD, [W.HANDLE]),
        "TerminateProcess": (W.BOOL, [W.HANDLE, W.UINT]),
        "WaitForSingleObject": (W.DWORD, [W.HANDLE, W.DWORD]),
        "GetExitCodeProcess": (W.BOOL, [W.HANDLE, ctypes.POINTER(W.DWORD)]),
        "CloseHandle": (W.BOOL, [W.HANDLE]),
    }
    for name, (result, args) in signatures.items():
        fn = getattr(kernel, name)
        fn.restype, fn.argtypes = result, args
    return kernel


class ContainedProcess:
    """Create suspended; assign kill-on-close Job; only then resume.

    No breakaway flag is permitted. Job/process handles are not inherited.
    The process handle, not a reusable PID, is the lifetime authority.
    Caller must retain this instance through dashboard lifespan and call
    close() after its bounded graceful Stop attempt. Dashboard process death
    closes the Job handle in the kernel even if Python cleanup never runs.
    """
    def __init__(self, argv, cwd, *, _kernel=None):
        if (not isinstance(argv, (list, tuple)) or not argv
                or any(not isinstance(x, str) or "\x00" in x for x in argv)):
            raise ContainmentRefused("Invalid child command.")
        if not Path(argv[0]).is_absolute() or not Path(cwd).is_absolute():
            raise ContainmentRefused("Exact absolute process paths are required.")
        plain(argv[0]); plain(cwd)
        if len(subprocess.list2cmdline(argv).encode('utf-16-le')) // 2 + 1 > 32767:
            raise ContainmentRefused('The contained command exceeds its size bound.')
        self._kernel = _kernel or api()
        self._lock = threading.Lock()
        self.job = None
        self.process = None
        self.pid = None
        self._closed = False
        kernel = self._kernel
        info = PROCESS_INFORMATION()
        thread = None
        try:
            # SECURITY_ATTRIBUTES=NULL => non-inheritable handles.
            self.job = kernel.CreateJobObjectW(None, None)
            if not self.job:
                raise ContainmentRefused("The dashboard could not create process containment.")
            limit = EXTENDED_LIMIT()
            limit.BasicLimitInformation.LimitFlags = 0x2000  # KILL_ON_JOB_CLOSE
            if not kernel.SetInformationJobObject(self.job, 9, ctypes.byref(limit),
                                                   ctypes.sizeof(limit)):
                raise ContainmentRefused("Kill-on-close process containment could not be set.")
            start = STARTUPINFO()
            start.cb = ctypes.sizeof(start)
            start.dwFlags = 1  # STARTF_USESHOWWINDOW
            start.wShowWindow = 0  # SW_HIDE
            command = ctypes.create_unicode_buffer(subprocess.list2cmdline(argv))
            # CREATE_SUSPENDED|CREATE_NO_WINDOW; bInheritHandles=False.
            if not kernel.CreateProcessW(argv[0], command, None, None, False,
                                          0x4 | 0x08000000, None, str(cwd),
                                          ctypes.byref(start), ctypes.byref(info)):
                raise ContainmentRefused("The contained workspace could not be created.")
            self.process, self.pid, thread = info.hProcess, info.dwProcessId, info.hThread
            if not kernel.AssignProcessToJobObject(self.job, self.process):
                raise ContainmentRefused("The workspace could not be contained; Start was refused.")
            if kernel.ResumeThread(thread) == 0xFFFFFFFF:
                raise ContainmentRefused("The contained workspace could not be resumed.")
        except BaseException:
            if self.process:
                kernel.TerminateProcess(self.process, 1)
                kernel.WaitForSingleObject(self.process, 5000)
            if self.job:
                kernel.CloseHandle(self.job)
                self.job = None
            if self.process:
                kernel.CloseHandle(self.process)
                self.process = None
            self._closed = True
            raise
        finally:
            if thread:
                kernel.CloseHandle(thread)

    def wait(self, seconds=0):
        if not isinstance(seconds, (int, float)) or not 0 <= seconds <= 40:
            raise ContainmentRefused("Invalid child wait budget.")
        with self._lock:
            if self.process is None:
                raise ContainmentRefused("The process handle is closed.")
            result = self._kernel.WaitForSingleObject(self.process, int(seconds * 1000))
            if result == 258:
                return None
            if result != 0:
                raise ContainmentRefused("The workspace exit could not be verified.")
            code = W.DWORD()
            if not self._kernel.GetExitCodeProcess(self.process, ctypes.byref(code)):
                raise ContainmentRefused("The workspace exit code is unavailable.")
            return code.value

    def close(self, *, deadline=None):
        """End containment without allocating time beyond the parent's Stop.

        Closing a Job forces any remaining child down; it never earns CLEAN.
        On timeout retain the original process handle for a later zero-wait
        exit check. Repeated cleanup cannot extend its first deadline.
        """
        with self._lock:
            if self._closed:
                return
            now=time.monotonic()
            if deadline is not None and (type(deadline) not in (int,float)
                    or not math.isfinite(deadline) or deadline>now+40):
                raise ContainmentRefused('Invalid parent containment deadline.')
            proposed=now+5 if deadline is None else deadline
            self._close_deadline=min(getattr(self,'_close_deadline',proposed),proposed)
            if self.job:
                if not self._kernel.CloseHandle(self.job):
                    raise ContainmentRefused("Process containment could not be closed.")
                self.job = None
            if self.process:
                remaining=max(0,min(5,self._close_deadline-time.monotonic()))
                result = self._kernel.WaitForSingleObject(self.process, int(remaining*1000))
                if result != 0:
                    raise ContainmentRefused("The contained process has not exited.")
                self._kernel.CloseHandle(self.process)
                self.process = None
            self._closed = True


def child_is_contained():
    need(os.name=='nt','Windows containment is required.')
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.GetCurrentProcess.restype=W.HANDLE
    kernel.IsProcessInJob.argtypes=[W.HANDLE,W.HANDLE,ctypes.POINTER(W.BOOL)]
    kernel.IsProcessInJob.restype=W.BOOL
    inside=W.BOOL()
    need(kernel.IsProcessInJob(kernel.GetCurrentProcess(),None,ctypes.byref(inside)) and inside.value,
         'The child is not in a Windows Job.')

class OwnerLeaseRefused(Held):
    """Another dashboard holds the lease; no child was created."""


class ParentOwner:
    """One live dashboard owner per permanent root; no file or outbox writes.

    The non-inheritable named object is held for the backend's whole lifetime.
    Existence, not thread ownership/PID, is the exclusion rule. A second owner
    refuses immediately and closes its handle, so it cannot keep a dead lease.
    """
    def __init__(self, root):
        need(os.name=='nt','Windows owner exclusion is required.')
        self.kernel=ctypes.WinDLL('kernel32',use_last_error=True)
        self.kernel.CreateMutexW.argtypes=[W.LPVOID,W.BOOL,W.LPCWSTR]
        self.kernel.CreateMutexW.restype=W.HANDLE
        self.kernel.CloseHandle.argtypes=[W.HANDLE]; self.kernel.CloseHandle.restype=W.BOOL
        name='Local\\CairnEverydayADE_'+hashlib.sha256(str(plain(root)).casefold().encode()).hexdigest()
        ctypes.set_last_error(0)
        self.handle=self.kernel.CreateMutexW(None,False,name)
        error=ctypes.get_last_error()
        if not self.handle or error==183:
            if self.handle:self.kernel.CloseHandle(self.handle)
            self.handle=None
            if error == 183:
                raise OwnerLeaseRefused('Another workspace dashboard already owns this setup.')
            raise Held('The dashboard owner lease could not be acquired.')
    def close(self):
        if self.handle:
            need(self.kernel.CloseHandle(self.handle),'The dashboard owner handle could not close.')
            self.handle=None
