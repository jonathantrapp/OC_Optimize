"""Optional memtest_vulkan workload: VRAM pattern test and P0 bandwidth.

Why. The stressor's ``vram`` work rate is a randomized-kernel proxy that
varies by about +-5 % between identical stock runs (and by much more between
runs of different length), so it cannot detect the 1-2 % bandwidth loss that
GDDR6 error-detection replays cause near the memory limit. memtest_vulkan
(https://github.com/GpuZelenograd/memtest_vulkan, a Vulkan program, so it runs
in P0 even with the default CUDA Force P2 profile) reports written/checked
bandwidth per 30 s interval; at stock on a GA104 its intervals repeat within
0.3 %. It also checks every written pattern and reports errors.

The operator supplies the executable (``--memtest-vulkan PATH``); OC Optimize
records its SHA-256 and never downloads or bundles it.

Process control. memtest_vulkan runs until Ctrl+C and spawns a worker child
that survives the parent's termination. It is started in its own process
group, stopped with CTRL_BREAK_EVENT after the requested duration, and kept in
a Windows job object that kills the worker with the controller; the watchdog
kills the whole process tree on a trip.
"""

import ctypes
import hashlib
import os
import re
import signal
import subprocess
from pathlib import Path
from statistics import median

from .safety import CandidateFailure, ControlFailure

INTERVAL = re.compile(r"^\s*(\d+) iteration\. Passed\s+([\d.]+) seconds\s+written:\s+([\d.]+)GB\s+([\d.]+)GB/sec"
                      r"\s+checked:\s+([\d.]+)GB\s+([\d.]+)GB/sec\s*$", re.MULTILINE)
DEVICE = re.compile(r"^\s*(\d+): Bus=0x([0-9A-Fa-f]+):([0-9A-Fa-f]+) DevId=0x([0-9A-Fa-f]+)\s+\d+GB (.+?)\s*$",
                    re.MULTILINE)
TESTED = re.compile(r"(?:Standard 5-minute test of|Testing) (\d+): ")
PASSED = "memtest_vulkan: no any errors, testing PASSed."
ERRORS = ("ERRORS FOUND", "Error found", "runtime error", "early exit")
MIN_INTERVAL_S = 20
MIN_SECONDS = 40  # one full 30 s interval after the 1 s and 5 s warm-up reports
# v0.5.0 runs a standard 5-minute test and then idles at its prompt: measured
# 2026-12-07, P0 load ended ~280 s after launch. A longer window samples the
# idle tail and fails the P0 verification, so segments stay below it.
MAX_SECONDS = 270


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def metrics(text, gpu_name=None):
    """memtest_vulkan output to bandwidth metrics; raises on errors."""
    devices = [(int(i), name) for i, _, _, _, name in DEVICE.findall(text)]
    tested = TESTED.search(text)
    if not devices or tested is None:
        raise CandidateFailure("memtest_vulkan did not start testing a device")
    nvidia = [index for index, name in devices if "NVIDIA" in name.upper()]
    if len(nvidia) != 1 or int(tested.group(1)) != nvidia[0]:
        raise ControlFailure(f"memtest_vulkan tests the default Vulkan device; it must be the only NVIDIA GPU "
                             f"({devices})")
    name = dict(devices)[nvidia[0]]
    if gpu_name and gpu_name.casefold() not in name.casefold():
        raise ControlFailure(f"memtest_vulkan tested {name!r}, not the target {gpu_name!r}")
    for marker in ERRORS:
        if marker in text:
            raise CandidateFailure(f"memtest_vulkan reported {marker!r}")
    if PASSED not in text:
        raise CandidateFailure("memtest_vulkan did not report a clean pass")
    intervals = [(float(s), float(w), float(c)) for _, s, _, w, _, c in INTERVAL.findall(text)]
    full = [(w, c) for s, w, c in intervals if s >= MIN_INTERVAL_S]
    if not full:
        raise ControlFailure("memtest_vulkan ran too briefly for a bandwidth interval")
    return {
        "bandwidth_gbps": median(w + c for w, c in full),
        "written_gbps": median(w for w, _ in full),
        "checked_gbps": median(c for _, c in full),
        "intervals": len(full),
        "bandwidth_spread": (max(w + c for w, c in full) / min(w + c for w, c in full)) - 1,
    }


def start(command, folder, log, err):
    """memtest_vulkan in a contained process tree (its worker outlives the
    parent; see proctree)."""
    from .proctree import ProcessTree, TreeError

    flags = subprocess.CREATE_NEW_PROCESS_GROUP if os.name == "nt" else 0
    try:
        return ProcessTree.start(command, cwd=folder, stdin=subprocess.PIPE, stdout=log, stderr=err,
                                 creationflags=flags)
    except TreeError as exc:
        raise ControlFailure(f"Could not contain memtest_vulkan in a job object: {exc}") from exc


def stop(process):
    """Ask memtest_vulkan to finish and print its verdict."""
    if process.poll() is not None:
        return
    child = getattr(process, "process", process)
    child.send_signal(signal.CTRL_BREAK_EVENT if os.name == "nt" else signal.SIGINT)
    try:
        child.stdin.write(b"\n")  # its "press any key" prompt
        child.stdin.flush()
    except OSError:
        pass


def release(process):
    """Close the job object: Windows kills any process still in it."""
    child = getattr(process, "process", process)
    if child.stdin is not None:
        try:
            child.stdin.close()
        except OSError:
            pass
    if hasattr(process, "close"):
        process.close()
        return
    job = getattr(process, "job", None)
    if job:
        ctypes.windll.kernel32.CloseHandle(job)
        process.job = None


def kill_tree(pid):
    """Terminate a process and its descendants (the memtest worker outlives
    its parent)."""
    if not pid:
        return
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, timeout=15,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        except (OSError, subprocess.TimeoutExpired):
            pass
    try:
        os.kill(pid, signal.SIGTERM)
    except (OSError, ProcessLookupError):
        pass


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


def _contain(process):
    if os.name != "nt":
        return None
    kernel32 = ctypes.windll.kernel32
    kernel32.CreateJobObjectW.restype = ctypes.c_void_p
    job = kernel32.CreateJobObjectW(None, None)
    if not job:
        process.kill()
        raise ControlFailure("Could not create a job object for memtest_vulkan")
    info = _Extended()
    info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
    ok = kernel32.SetInformationJobObject(ctypes.c_void_p(job), 9, ctypes.byref(info), ctypes.sizeof(info))
    ok = ok and kernel32.AssignProcessToJobObject(ctypes.c_void_p(job), ctypes.c_void_p(int(process._handle)))
    if not ok:
        kernel32.CloseHandle(ctypes.c_void_p(job))
        kill_tree(process.pid)
        raise ControlFailure("Could not contain memtest_vulkan in a job object")
    return ctypes.c_void_p(job)
