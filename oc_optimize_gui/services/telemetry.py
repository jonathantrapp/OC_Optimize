"""Telemetry polling off the UI thread, and the rolling sample buffer.

The poller runs on its own ``QThread`` at 2 Hz (DESIGN.md 11). A failed read
is reported, never silently skipped: three consecutive failures mark the
telemetry as lost, which the main window shows in the fault banner.
"""

import threading
import time
from collections import deque

from PySide6.QtCore import QObject, Qt, QThread, QTimer, Signal, Slot

from .device import DeviceError

INTERVAL_MS = 500
HISTORY_S = 15 * 60
LOST_AFTER = 3


class TelemetryBuffer:
    def __init__(self, seconds=HISTORY_S, interval_ms=INTERVAL_MS):
        self._data = deque(maxlen=int(seconds * 1000 / interval_ms) + 8)
        self._lock = threading.Lock()

    def append(self, sample):
        with self._lock:
            self._data.append(sample)

    def snapshot(self):
        with self._lock:
            return list(self._data)

    def latest(self):
        with self._lock:
            return self._data[-1] if self._data else None

    def clear(self):
        with self._lock:
            self._data.clear()

    def stats(self, key, window_s=None):
        data = self.snapshot()
        if window_s and data:
            start = data[-1].t - window_s
            data = [s for s in data if s.t >= start]
        values = [getattr(s, key) for s in data if getattr(s, key) is not None]
        if not values:
            return None, None, None
        return min(values), sum(values) / len(values), max(values)


class _Worker(QObject):
    sampled = Signal(object)
    failed = Signal(str, str, bool)  # message, backend detail, telemetry lost

    def __init__(self, device):
        super().__init__()
        self.device = device
        self.failures = 0
        self.timer = None

    @Slot()
    def start(self):
        self.timer = QTimer(self)
        self.timer.setTimerType(Qt.TimerType.CoarseTimer)
        self.timer.timeout.connect(self.poll)
        self.timer.start(INTERVAL_MS)
        self.poll()

    @Slot()
    def stop(self):
        if self.timer:
            self.timer.stop()

    @Slot()
    def poll(self):
        try:
            sample = self.device.sample()
        except DeviceError as exc:
            self.failures += 1
            self.failed.emit(str(exc), exc.detail, self.failures >= LOST_AFTER)
            return
        except Exception as exc:  # a device bug must not kill the poller silently
            self.failures += 1
            self.failed.emit("Telemetry read failed", f"{type(exc).__name__}: {exc}", self.failures >= LOST_AFTER)
            return
        self.failures = 0
        self.sampled.emit(sample)


class TelemetryPoller(QObject):
    sampled = Signal(object)
    failed = Signal(str, str, bool)
    _start = Signal()
    _stop = Signal()

    def __init__(self, device, buffer, parent=None):
        super().__init__(parent)
        self.buffer = buffer
        self.thread = QThread()
        self.thread.setObjectName("telemetry")
        self.worker = _Worker(device)
        self.worker.moveToThread(self.thread)
        self._start.connect(self.worker.start)
        self._stop.connect(self.worker.stop)
        self.worker.sampled.connect(self._on_sample)
        self.worker.failed.connect(self.failed)
        self.thread.start(QThread.Priority.LowPriority)
        self.running = False
        self.last_at = None

    def start(self):
        if not self.running:
            self.running = True
            self._start.emit()

    def pause(self):
        if self.running:
            self.running = False
            self._stop.emit()

    def _on_sample(self, sample):
        self.last_at = time.monotonic()
        self.buffer.append(sample)
        self.sampled.emit(sample)

    def shutdown(self):
        self.pause()
        self.thread.quit()
        self.thread.wait(3000)
