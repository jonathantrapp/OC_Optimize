"""Independent hardware watchdog process.

The watchdog runs in its own process with its own patched-NVOC connection and
its own SQLite connection. It does not share code paths with the simulator.
While a trial is armed it:

* samples telemetry once per interval and checks the same envelope as the
  controller (temperature, board power, enforced factory power limit,
  voltage ceiling, required readings);
* expects a controller heartbeat and a trial deadline;
* treats a lost controller (pipe closed, process killed) as a trip.

On a trip it first latches the per-GPU emergency stop (``arbiter.py``), then
terminates the stressor, takes the per-GPU write lock (waiting for an
in-flight native write to finish), returns every writable knob to stock and
verifies stock by readback while still holding the lock, journals the event
and tells the controller. Because every writer checks the latch after taking
the write lock, no experimental write can follow the rollback. The watchdog
itself stays tripped: a later ``arm`` only terminates the new stressor. The
latch persists until ``hardware-recover`` verifies stock.
"""

import os
import signal
import sqlite3
import time
from contextlib import closing
from multiprocessing import get_context

from .arbiter import GpuArbiter, LockTimeout
from .nvoc import COMMAND_TIMEOUT_S, Nvoc, curve_deltas, utc_now
from .safety import ControlFailure, Envelope, telemetry_fault

# Long enough for one in-flight native call to finish (each is killed after
# COMMAND_TIMEOUT_S) plus process start-up.
ROLLBACK_LOCK_WAIT_S = 2 * COMMAND_TIMEOUT_S + 5


def _terminate(pid):
    if not pid:
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except (OSError, ProcessLookupError):
        pass


def _journal(db_path, trial_id, detail):
    try:
        with closing(sqlite3.connect(db_path, timeout=10)) as db, db:
            db.execute(
                """CREATE TABLE IF NOT EXISTS hardware_event (id INTEGER PRIMARY KEY, at TEXT NOT NULL,
                   trial_id TEXT, source TEXT NOT NULL, detail TEXT NOT NULL)""")
            db.execute("INSERT INTO hardware_event (at, trial_id, source, detail) VALUES (?,?,?,?)",
                       (utc_now(), trial_id, "watchdog", detail))
    except sqlite3.Error:
        pass


def rollback_and_verify(driver):
    """Stock restore used by the watchdog. Returns (verified, detail)."""
    problems = []
    for action in (driver.unlock, driver.reset_curve, lambda: driver.set_offset("memory", 0),
                   lambda: driver.set_offset("core", 0)):
        try:
            action()
        except Exception as exc:  # noqa: BLE001 - every knob is attempted
            problems.append(str(exc))
    try:
        offsets = driver.offsets()
        deltas = curve_deltas(driver.curve())
        lock = driver.lock_mv()
        memory = {k: v for k, v in driver.memory_deltas().items() if v} if hasattr(driver, "memory_deltas") else {}
        verified = offsets == {"core": 0, "memory": 0} and not deltas and lock is None and not memory
        if not verified:
            problems.append(f"readback offsets={offsets} deltas={deltas} memory_table={memory} lock={lock}")
    except Exception as exc:  # noqa: BLE001
        verified = False
        problems.append(f"readback failed: {exc}")
    return verified, "; ".join(problems)


class WatchdogCore:
    """Decision logic, separate from the process plumbing for testing."""

    def __init__(self, driver, envelope, factory_limit_w, heartbeat_timeout_s, require_hotspot, clock=time.monotonic):
        self.driver = driver
        self.envelope = envelope
        self.factory_limit_w = factory_limit_w
        self.heartbeat_timeout_s = heartbeat_timeout_s
        self.require_hotspot = require_hotspot
        self.clock = clock
        self.armed = None
        self.last_beat = clock()
        self.read_failures = 0

    def arm(self, trial_id, pid, deadline):
        self.armed = {"trial": trial_id, "pid": pid, "deadline": deadline}
        self.last_beat = self.clock()

    def beat(self):
        self.last_beat = self.clock()

    def check(self):
        """Return None or (kind, reason) for an armed trial."""
        if self.armed is None:
            return None
        now = self.clock()
        if now - self.last_beat > self.heartbeat_timeout_s:
            return "control", "controller heartbeat lost"
        if now > self.armed["deadline"]:
            return "control", "trial exceeded its deadline"
        try:
            sample = self.driver.status()
            self.read_failures = 0
        except Exception as exc:  # noqa: BLE001
            self.read_failures += 1
            return ("control", f"telemetry unavailable: {exc}") if self.read_failures >= 3 else None
        fault = telemetry_fault(sample, self.envelope, require_hotspot=self.require_hotspot,
                                factory_limit_w=self.factory_limit_w)
        if fault is None:
            return None
        kind = "control" if fault.startswith("Invalid telemetry") or "power limit" in fault else "limit"
        return kind, fault

    def trip(self, kind, reason):
        armed = self.armed or {}
        arbiter = getattr(self.driver, "arbiter", None)
        if arbiter is not None:
            # Latch first: from here on every experimental write is refused.
            arbiter.latch(f"{kind}: {reason}", armed.get("trial"), source="watchdog")
        _terminate(armed.get("pid"))
        if getattr(self.driver, "supervised", True) is False:
            # Stock diagnostics can terminate load and latch, but neither
            # controller nor watchdog is authorized to issue a native write.
            from .hardware import verify_stock
            try:
                verify_stock(self.driver, envelope=self.envelope)
                verified, detail = True, "read-only stock verification"
            except Exception as exc:
                verified, detail = False, str(exc)
            self.armed = None
            return {"kind": kind if verified else "control", "reason": reason, "verified": verified,
                    "detail": detail, "trial": armed.get("trial")}
        notes = []
        if arbiter is None:
            verified, detail = rollback_and_verify(self.driver)
        else:
            try:
                with arbiter.write(ROLLBACK_LOCK_WAIT_S):
                    verified, detail = rollback_and_verify(self.driver)
            except LockTimeout:
                # A controller hung inside a write: roll back anyway, then try
                # once more under the lock to catch a write that lands late.
                with arbiter.forced():
                    rollback_and_verify(self.driver)
                notes.append("forced rollback: the write lock was not released")
                try:
                    with arbiter.write(ROLLBACK_LOCK_WAIT_S):
                        verified, detail = rollback_and_verify(self.driver)
                except LockTimeout:
                    verified, detail = False, "the write lock was never released; stock cannot be guaranteed"
        self.armed = None
        detail = "; ".join(filter(None, [*notes, detail]))
        return {"kind": kind if verified else "control", "reason": reason, "verified": verified,
                "detail": detail, "trial": armed.get("trial")}


def _driver(spec):
    if spec.get("selftest"):
        from .selftest import SelfTestDriver

        return SelfTestDriver(spec["gpu"], lock_dir=spec["lock_dir"], start_offset=30)
    driver = Nvoc(spec["binary"], spec["gpu"], supervised=spec["supervised"], authorization=spec["authorization"],
                  prefix=spec["prefix"])
    driver.arbiter = GpuArbiter(spec["gpu"], spec["lock_dir"])
    return driver


def _report(pipe, db_path, result):
    _journal(db_path, result["trial"], f"{result['reason']}; stock verified={result['verified']}; {result['detail']}")
    try:
        pipe.send(("tripped", result))
    except (OSError, EOFError):
        pass


def _serve(pipe, spec, db_path, envelope, factory_limit_w, interval_s, heartbeat_timeout_s, require_hotspot):
    driver = _driver(spec)
    driver.arbiter.database = os.path.abspath(db_path)
    core = WatchdogCore(driver, Envelope(**envelope), factory_limit_w, heartbeat_timeout_s, require_hotspot)
    tripped = None
    pipe.send(("ready", os.getpid()))
    while True:
        message = None
        try:
            if pipe.poll(interval_s):
                message = pipe.recv()
        except (EOFError, OSError):
            message = ("lost",)
        if message:
            action = message[0]
            if action == "arm":
                if tripped is not None:
                    # Tripped stays tripped: a stressor started after the trip
                    # is terminated at once and nothing is re-armed.
                    _terminate(message[2])
                    _report(pipe, db_path, {**tripped, "reason": f"already tripped: {tripped['reason']}"})
                else:
                    core.arm(*message[1:])
            elif action == "beat":
                core.beat()
            elif action == "disarm":
                core.armed = None
            elif action in ("stop", "lost"):
                if core.armed is not None:
                    reason = ("controller connection lost" if action == "lost"
                              else "watchdog stopped while a trial was armed")
                    _report(pipe, db_path, core.trip("control", reason))
                return
        trip = core.check()
        if trip:
            tripped = core.trip(*trip)
            _report(pipe, db_path, tripped)


class HardwareWatchdog:
    """Controller-side handle of the watchdog process."""

    def __init__(self, driver, db_path, envelope, factory_limit_w, *, require_hotspot=False, interval_s=1.0,
                 heartbeat_timeout_s=15.0, start_timeout_s=30.0):
        context = get_context("spawn")
        self.pipe, child = context.Pipe()
        spec = {"binary": str(driver.binary), "gpu": driver.gpu, "authorization": driver.authorization,
                "supervised": getattr(driver, "supervised", True),
                "prefix": driver.prefix, "lock_dir": str(driver.arbiter.folder),
                "selftest": getattr(driver, "selftest", False)}
        # Not a daemon: it must outlive a controller that is killed.
        self.process = context.Process(
            target=_serve, name="oc-optimize-hardware-watchdog",
            args=(child, spec, str(db_path), envelope.as_dict(), factory_limit_w, interval_s, heartbeat_timeout_s,
                  require_hotspot),
        )
        self.process.start()
        child.close()
        self.tripped = None
        try:
            if not self.pipe.poll(start_timeout_s):
                raise EOFError
            ready = self.pipe.recv()
            if ready[0] != "ready":
                raise EOFError
        except (EOFError, OSError) as exc:
            self.process.kill()
            self.process.join(5)
            raise ControlFailure("The independent hardware watchdog failed to start") from exc
        self.pid = ready[1]

    def _send(self, *message):
        try:
            self.pipe.send(message)
        except (OSError, EOFError):
            self.tripped = {"kind": "control", "reason": "hardware watchdog process is gone"}

    def arm(self, trial_id, pid, deadline):
        # Deadline is converted to the watchdog's own clock domain.
        self._send("arm", trial_id, pid, time.monotonic() + max(1.0, deadline - time.monotonic()))

    def heartbeat(self):
        self._send("beat")

    def disarm(self):
        self._send("disarm")

    def poll(self):
        try:
            while self.pipe.poll(0):
                message = self.pipe.recv()
                if message[0] == "tripped":
                    self.tripped = message[1]
        except (OSError, EOFError):
            self.tripped = self.tripped or {"kind": "control", "reason": "hardware watchdog process is gone"}
        if self.tripped is None and not self.process.is_alive():
            self.tripped = {"kind": "control", "reason": "hardware watchdog process exited"}
        return self.tripped

    def close(self):
        self._send("stop")
        self.process.join(10 + 2 * ROLLBACK_LOCK_WAIT_S)
        if self.process.is_alive():
            self.process.kill()
            self.process.join(5)
        self.pipe.close()
