"""Start a workload as a contained process tree, and end the whole tree.

``Popen.kill()`` plus ``wait()`` only covers the direct child. A workload that
starts descendants (a launcher, a worker process) can outlive it for a while
and keep the log files it inherited open; on Windows those files then cannot be
deleted, and a stressor that is still running must never be mistaken for a
stopped one. Measured with the venv's ``python.exe`` launcher: the interpreter
it starts was still alive about 20 ms after ``wait()`` on the launcher
returned.

Windows: the process is created suspended, assigned to a job object (kill on
close) and only then resumed, so no descendant can start outside the job.
Ending it terminates the job, waits until the job reports no active processes
*and* until every member process object is signalled: the job's count drops
before Windows has closed the exiting process's handles (seen under load as a
WinError 32 on the inherited log right after the count reached zero), while a
process object is signalled only after its handle table is gone. POSIX: the process leads a new session; ending it kills the process
group and waits until the group is empty.
"""

import ctypes
import os
import signal
import subprocess
import time

CREATE_SUSPENDED = 0x00000004
JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x2000
JobObjectBasicAccountingInformation = 1
JobObjectBasicProcessIdList = 3
SYNCHRONIZE = 0x00100000
WAIT_OBJECT_0 = 0
JobObjectExtendedLimitInformation = 9


class TreeError(OSError):
    """The process tree could not be contained or could not be confirmed gone."""


class _Basic(ctypes.Structure):
    _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32), ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t), ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32)]


class _Extended(ctypes.Structure):
    _fields_ = [("BasicLimitInformation", _Basic), ("IoInfo", ctypes.c_uint64 * 6),
                ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]


class _Accounting(ctypes.Structure):
    _fields_ = [("TotalUserTime", ctypes.c_int64), ("TotalKernelTime", ctypes.c_int64),
                ("ThisPeriodTotalUserTime", ctypes.c_int64), ("ThisPeriodTotalKernelTime", ctypes.c_int64),
                ("TotalPageFaultCount", ctypes.c_uint32), ("TotalProcesses", ctypes.c_uint32),
                ("ActiveProcesses", ctypes.c_uint32), ("TotalTerminatedProcesses", ctypes.c_uint32)]


def _kernel32():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateJobObjectW.restype = ctypes.c_void_p
    kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
    kernel32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
    kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    kernel32.TerminateJobObject.argtypes = [ctypes.c_void_p, ctypes.c_uint]
    kernel32.QueryInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p,
                                                   ctypes.c_uint32, ctypes.c_void_p]
    kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
    kernel32.WaitForSingleObject.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel32.WaitForSingleObject.restype = ctypes.c_uint32
    return kernel32


def _id_list(capacity):
    class _List(ctypes.Structure):
        _fields_ = [("NumberOfAssignedProcesses", ctypes.c_uint32), ("NumberOfProcessIdsInList", ctypes.c_uint32),
                    ("ProcessIdList", ctypes.c_size_t * capacity)]
    return _List()


class ProcessTree:
    """A started workload and every process it starts."""

    def __init__(self, process, job=None):
        self.process = process
        self.pid = process.pid
        self._job = job
        self._members = {}   # pid -> SYNCHRONIZE handle of each job member seen (Windows)

    @classmethod
    def start(cls, command, *, creationflags=0, **popen_args):
        if os.name != "nt":
            process = subprocess.Popen(command, start_new_session=True, **popen_args)
            return cls(process)
        kernel32 = _kernel32()
        job = kernel32.CreateJobObjectW(None, None)
        if not job:
            raise TreeError(f"CreateJobObject failed ({ctypes.get_last_error()})")
        info = _Extended()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(job, JobObjectExtendedLimitInformation, ctypes.byref(info),
                                                ctypes.sizeof(info)):
            error = ctypes.get_last_error()
            kernel32.CloseHandle(job)
            raise TreeError(f"SetInformationJobObject failed ({error})")
        try:
            process = subprocess.Popen(command, creationflags=creationflags | CREATE_SUSPENDED, **popen_args)
        except BaseException:
            kernel32.CloseHandle(job)
            raise
        tree = cls(process, job)
        try:
            if not kernel32.AssignProcessToJobObject(job, int(process._handle)):
                raise TreeError(f"AssignProcessToJobObject failed ({ctypes.get_last_error()})")
            status = ctypes.WinDLL("ntdll").NtResumeProcess(ctypes.c_void_p(int(process._handle)))
            if status != 0:
                raise TreeError(f"NtResumeProcess failed (0x{status & 0xFFFFFFFF:08X})")
        except BaseException:
            tree._terminate_job()
            process.kill()
            process.wait(timeout=10)
            tree.close()
            raise
        return tree

    # -- queries --------------------------------------------------------------
    def poll(self):
        return self.process.poll()

    @property
    def returncode(self):
        return self.process.returncode

    def active(self):
        """Number of live processes in the tree (0 once all have exited)."""
        if os.name == "nt":
            if self._job is None:
                return 0 if self.process.poll() is not None else 1
            info = _Accounting()
            if not _kernel32().QueryInformationJobObject(self._job, JobObjectBasicAccountingInformation,
                                                         ctypes.byref(info), ctypes.sizeof(info), None):
                raise TreeError(f"QueryInformationJobObject failed ({ctypes.get_last_error()})")
            return info.ActiveProcesses
        self.process.poll()  # reap the leader so it does not count as a zombie member
        try:
            os.killpg(self.pid, 0)
        except ProcessLookupError:
            return 0
        except PermissionError:
            return 1
        return 1

    def _track(self):
        """Open a wait handle to every current job member not yet tracked."""
        if os.name != "nt" or self._job is None:
            return
        kernel32 = _kernel32()
        capacity = 64
        while True:
            info = _id_list(capacity)
            if kernel32.QueryInformationJobObject(self._job, JobObjectBasicProcessIdList, ctypes.byref(info),
                                                  ctypes.sizeof(info), None):
                break
            if ctypes.get_last_error() != 234 or capacity >= 65536:   # ERROR_MORE_DATA
                raise TreeError(f"QueryInformationJobObject (process ids) failed ({ctypes.get_last_error()})")
            capacity *= 4
        for pid in info.ProcessIdList[:info.NumberOfProcessIdsInList]:
            if pid and pid not in self._members:
                handle = kernel32.OpenProcess(SYNCHRONIZE, False, pid)
                if handle:   # None: it is already gone
                    self._members[pid] = handle

    def _members_exited(self, deadline):
        if os.name != "nt":
            return True  # POSIX: an empty process group is the confirmation
        kernel32 = _kernel32()
        for pid, handle in list(self._members.items()):
            wait = max(0, int((deadline - time.monotonic()) * 1000))
            if kernel32.WaitForSingleObject(handle, wait) != WAIT_OBJECT_0:
                return False
            kernel32.CloseHandle(handle)
            del self._members[pid]
        return True

    def _confirm(self, deadline):
        while time.monotonic() < deadline:
            if self.active() == 0:
                return self._members_exited(deadline)
            time.sleep(0.005)
        return self.active() == 0 and self._members_exited(deadline)

    # -- ending ---------------------------------------------------------------
    def _terminate_job(self):
        if os.name == "nt" and self._job is not None:
            _kernel32().TerminateJobObject(self._job, 1)

    def kill(self):
        """Kill every process in the tree (does not wait)."""
        if os.name == "nt":
            self._terminate_job()
            if self.process.poll() is None:
                self.process.kill()
        else:
            try:
                os.killpg(self.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass

    def end(self, timeout=10.0):
        """Kill the tree and wait until no process of it is alive. Returns True
        when that was confirmed within ``timeout``; False otherwise (the caller
        must treat the workload as possibly still running)."""
        self._track()
        self.kill()
        deadline = time.monotonic() + timeout
        try:
            self.process.wait(timeout=max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            return False
        return self._confirm(deadline)

    def wait_exited(self, timeout=10.0):
        """After the leader exited on its own: wait for any remaining
        descendants (they hold inherited handles too), then confirm."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self._track()
            if self.active() == 0:
                return self._members_exited(deadline)
            time.sleep(0.005)
        return self.end(timeout=1.0)

    def close(self):
        """Release the job handle. With kill-on-close, Windows ends any process
        still in the job."""
        job, self._job = self._job, None
        members, self._members = self._members, {}
        for handle in members.values():
            _kernel32().CloseHandle(handle)
        if job is not None:
            _kernel32().CloseHandle(job)


def remove_tree(path, attempts=40, delay=0.05):
    """Delete a temporary folder, retrying briefly while Windows still refuses
    (a handle closing, an on-access scan). Returns None on success, or the last
    error as text; never raises, so it cannot replace a workload's outcome."""
    import shutil

    error = None
    for _ in range(attempts):
        try:
            shutil.rmtree(path)
            return None
        except FileNotFoundError:
            return None
        except OSError as exc:
            error = exc
            time.sleep(delay)
    return f"{type(error).__name__}: {error}"
