"""Shared state and physics of the test-only GPU emulator.

The emulator stands in for the patched nvoc-cli and the CUDA stressor so that
the real Python hardware paths (subprocess calls, JSON envelopes, journaling,
watchdog process, rollback, recovery) run end to end in CI. Its silicon model
is synthetic. Nothing produced by it is a hardware measurement.
"""

import json
import os
import time
from pathlib import Path

GPU = "GPU-12345678-abcd-1234-abcd-1234567890ab"
STOCK_PEAK_MV = 1062.5
IDLE_MV = 700.0
P0_MEMORY = 7001.0
P2_MEMORY = 6801.0
EFFECTIVE_RATIO = float(os.environ.get("FAKE_EFFECTIVE_RATIO", ".992"))


def default_curve():
    points = []
    for index in range(80):
        mv = 450 + index * 10
        mhz = min(2100, max(210, 1215 + (mv - 700) * 2.1 if mv >= 700 else 210 + (mv - 450) * 4))
        points.append([index, float(mv), float(int(mhz // 15 * 15))])
    return points


def initial_state(**overrides):
    state = {
        "uuid": GPU, "driver": "617.42", "offsets": {"core": 0, "memory": 0}, "points": {}, "lock": None,
        "boost": 0, "power_limit_w": 220.0, "load": None, "events": 0, "curve": default_curve(),
        # Stable headroom above the stock curve per voltage (synthetic silicon).
        "headroom": [[700, 60], [800, 105], [900, 120], [1000, 90], [1100, 60]],
        "memory_max": 900, "memory_edc_window": 150,
        "faults": {}, "calls": 0,
    }
    state.update(overrides)
    return state


class State:
    """Exclusive access to the emulator state file across processes.

    The lock is an OS byte-range lock (LockFile on Windows, flock elsewhere) on a
    lock file that is never deleted. The OS drops the lock when its holder exits
    or is killed, so there is no stale-lock detection, no PID-reuse ambiguity and
    no delete/recreate window in which two processes could both believe they
    hold the lock (the previous O_EXCL lock file had all three)."""

    def __init__(self, path, timeout=10):
        self.path = Path(path)
        self.lock = self.path.with_suffix(".lock")
        self.timeout = timeout
        self.handle = None

    def __enter__(self):
        deadline = time.monotonic() + self.timeout
        while True:
            handle = _open_lock_file(self.lock)
            if _try_lock(handle):
                self.handle = handle
                break
            handle.close()
            if time.monotonic() > deadline:
                raise TimeoutError("emulator state lock")
            time.sleep(.002)
        try:
            self.data = json.loads(_retry(self.path.read_text))
        except BaseException:
            self._release()
            raise
        return self.data

    def __exit__(self, *exc):
        try:
            temp = self.path.with_suffix(".tmp")
            temp.write_text(json.dumps(self.data))
            _retry(lambda: os.replace(temp, self.path))
        finally:
            self._release()

    def _release(self):
        handle, self.handle = self.handle, None
        if handle is not None:
            try:
                _unlock(handle)
            finally:
                handle.close()


def _open_lock_file(path):
    # A scanner can briefly refuse opening a file that was just written.
    return _retry(lambda: open(path, "a+b"))


def _try_lock(handle):
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return False
    return True


def _unlock(handle):
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle, fcntl.LOCK_UN)


def _retry(action, seconds=5):
    """Windows can briefly refuse replace/unlink while another process
    (or a scanner) still has the file open."""
    deadline = time.monotonic() + seconds
    while True:
        try:
            return action()
        except PermissionError:
            if time.monotonic() > deadline:
                raise
            time.sleep(.005)


def read(path):
    with State(path) as data:
        return json.loads(json.dumps(data))


def write(path, data):
    Path(path).write_text(json.dumps(data))


def point(state, index):
    return next(p for p in state["curve"] if p[0] == index)


def deltas(state):
    """Programmed delta per point. Measured on GA104/617.42: one table; a P0
    core write fills every row and a point write sets its row absolutely.
    ``coupled_core_curve=False`` models a driver that keeps them separate."""
    fill = state.get("core_fill", 0) if state.get("coupled_core_curve", True) else 0
    return {i: state["points"].get(str(i), fill) for i, _, _ in state["curve"]}


def normalize(raw, step=60):
    """Driver normalization measured on the RTX 3070 FE: the smallest curve at
    or above ``raw`` that never decreases and never rises more than ``step``
    MHz between adjacent points. Implemented independently of the app."""
    out = list(raw)
    changed = True
    while changed:  # relaxation to the least fixed point
        changed = False
        for i in range(1, len(out)):
            if out[i] < out[i - 1]:
                out[i], changed = out[i - 1], True
            if out[i - 1] < out[i] - step:
                out[i - 1], changed = out[i] - step, True
    return out


def applied(state):
    """(index, mv, configured frequency) after the driver's normalization."""
    plane = deltas(state)
    raw = [f + plane[i] for i, _, f in state["curve"]]
    return [(i, mv, f) for (i, mv, _), f in zip(state["curve"], normalize(raw))]


def headroom(state, mv):
    table = state["headroom"]
    if mv <= table[0][0]:
        return table[0][1]
    for (v0, h0), (v1, h1) in zip(table, table[1:], strict=False):
        if v0 <= mv <= v1:
            return h0 + (h1 - h0) * (mv - v0) / (v1 - v0)
    return table[-1][1]


def alive(pid):
    if pid is None:
        return True
    if os.name == "nt":
        import ctypes

        kernel = ctypes.windll.kernel32
        handle = kernel.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = kernel.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel.CloseHandle(handle)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def loaded(state):
    """The current load; it ends when the stressor process exits or is killed."""
    load = state.get("load")
    return load if load and load["until"] > time.time() and alive(load.get("pid")) else None


def fault(state, name):
    """A fault set to True is always active; set to "load" only under load."""
    value = state["faults"].get(name)
    return value is not None and value is not False and (value != "load" or loaded(state) is not None) and value


def operating(state):
    """(voltage mV, graphics MHz, memory MHz, pstate) right now."""
    load = loaded(state)
    curve = applied(state)
    if state["lock"] is not None:
        _, mv, freq = next(p for p in curve if p[0] == state["lock"])
        if not state.get("coupled_core_curve", True):
            freq += state["offsets"]["core"]
    elif load:
        # ``heavy_load_mv``: heavy loads are power limited to this voltage; only
        # a light load lets the clock climb to the top of the curve.
        peak = STOCK_PEAK_MV if load["kind"] == "light" else state.get("heavy_load_mv", STOCK_PEAK_MV)
        reachable = [p for p in curve if p[1] <= peak]
        top = max(f for _, _, f in reachable)
        mv = min(v for _, v, f in reachable if f >= top)
        freq = top + (0 if state.get("coupled_core_curve", True) else state["offsets"]["core"])
    else:
        mv, freq = IDLE_MV, 210.0
    if not load:
        return (mv if state["lock"] is not None else IDLE_MV), (freq if state["lock"] is not None else 210.0), 405.0, "P8"
    if load["kind"] == "cuda" or (state.get("cuda_force_p2") and load["kind"] in ("vram", "mixed")):
        # ``cuda_force_p2``: the driver's "CUDA - Force P2 State" holding every
        # CUDA-based stressor load in P2 (measured on 617.42 with the setting On).
        return mv, freq, P2_MEMORY, "P2"
    return mv, freq, P0_MEMORY + state["offsets"]["memory"], "P0"


def unstable(state):
    """Reason string if the current operating point exceeds the silicon."""
    load = loaded(state)
    if not load:
        return None
    mv, freq, memory, pstate = operating(state)
    stock = max((f for _, v, f in state["curve"] if v <= mv), default=freq)
    if freq > stock + headroom(state, mv):
        return "core"
    if pstate == "P0" and load["kind"] in ("vram", "mixed", "vulkan", "light", "memtest") and state["offsets"]["memory"] > state["memory_max"]:
        return "memory"
    return None
