"""Highest core voltage between two telemetry samples (read-only).

A telemetry sample is one voltage reading about every 0.85 s, while its clock is
an average over the whole interval. Loads such as the CUDA mix pause for some
50 ms every second or two, and the voltage dips with them (measured on GA104 at
stock, 2026-12-24: 24 dips in 33 s). A sample that lands in a dip pairs a normal
clock with a voltage the card held for a moment only. Reading the voltage every
~15 ms in between gives ``hardware.window_voltage`` the interval's real maximum.

Uses NvAPI_GPU_GetCurrentVoltage only. Anything unexpected (no NVAPI, more than
one GPU, an error, an implausible value) yields None, and the caller falls back
to the telemetry voltages alone, which is the stricter reading.
"""

import ctypes
import sys
import threading

POLL_INTERVAL_S = .015
_INITIALIZE, _ENUM_GPUS, _GET_VOLTAGE = 0x0150E828, 0xE5AC921F, 0x465F9BCF


class _Voltage(ctypes.Structure):
    _fields_ = [("version", ctypes.c_uint32), ("flags", ctypes.c_uint32), ("reserved", ctypes.c_uint32 * 8),
                ("microvolts", ctypes.c_uint32), ("reserved2", ctypes.c_uint32 * 8)]


def open_reader():
    """A function returning the core voltage in mV, or None if unavailable."""
    if sys.platform != "win32":
        return None
    try:
        query = ctypes.WinDLL("nvapi64.dll").nvapi_QueryInterface
        query.restype, query.argtypes = ctypes.c_void_p, [ctypes.c_uint32]

        def function(code, *arguments):
            address = query(code)
            if not address:
                raise OSError(f"NVAPI function {code:#x} is missing")
            return ctypes.CFUNCTYPE(ctypes.c_int32, *arguments)(address)

        handles, count = (ctypes.c_void_p * 64)(), ctypes.c_uint32()
        if function(_INITIALIZE)() != 0:
            return None
        if function(_ENUM_GPUS, ctypes.c_void_p, ctypes.c_void_p)(ctypes.byref(handles), ctypes.byref(count)) != 0:
            return None
        if count.value != 1:  # NVAPI handles carry no UUID, so only a single GPU is unambiguous
            return None
        get, handle = function(_GET_VOLTAGE, ctypes.c_void_p, ctypes.c_void_p), handles[0]
    except (OSError, AttributeError):
        return None

    def read():
        state = _Voltage(version=ctypes.sizeof(_Voltage) | 1 << 16)
        return state.microvolts / 1000 if get(handle, ctypes.byref(state)) == 0 else None

    return read


class VoltagePeak:
    """Polls ``read`` in a thread; ``take`` returns the highest reading since the
    last ``take`` and starts a new interval. Stops for good at the first bad reading."""

    def __init__(self, read, interval_s=POLL_INTERVAL_S):
        self._read, self._interval_s = read, interval_s
        self._lock, self._stop = threading.Lock(), threading.Event()
        self._peak, self._ok, self._thread = None, read is not None, None

    def __enter__(self):
        if self._ok:
            self._thread = threading.Thread(target=self._run, name="voltage-peak", daemon=True)
            self._thread.start()
        return self

    def __exit__(self, *_):
        self._stop.set()
        if self._thread:
            self._thread.join(2)

    def _run(self):
        while not self._stop.is_set():
            try:
                value = self._read()
            except Exception:
                value = None
            with self._lock:
                if value is None or not 300 <= value <= 1300:
                    self._ok = False
                    return
                self._peak = value if self._peak is None else max(self._peak, value)
            self._stop.wait(self._interval_s)

    def take(self):
        with self._lock:
            peak, self._peak = self._peak, None
            return peak if self._ok else None
