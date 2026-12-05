"""Independent hardware watchdog process.

The watchdog runs in its own process with its own patched-NVOC connection and
its own SQLite connection. It does not share code paths with the simulator.
While a trial is armed it:

* samples telemetry once per interval and checks the same envelope as the
  controller (temperature, board power, enforced factory power limit,
  voltage ceiling, required readings);
* expects a controller heartbeat and a trial deadline;
* treats a lost controller (pipe closed, process killed) as a trip.

On a trip it terminates the stressor, returns every writable knob to stock,
verifies stock by readback, journals the event and tells the controller. If
stock cannot be verified it journals an unrecoverable event; the controller
then refuses further experiments until ``hardware-recover`` succeeds.
"""

import os
import signal
import sqlite3
import time
from contextlib import closing
from multiprocessing import get_context

from .nvoc import Nvoc, curve_deltas, utc_now
from .safety import ControlFailure, Envelope, telemetry_fault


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
        verified = offsets == {"core": 0, "memory": 0} and not deltas and lock is None
        if not verified:
            problems.append(f"readback offsets={offsets} deltas={deltas} lock={lock}")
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
        _terminate(armed.get("pid"))
        verified, detail = rollback_and_verify(self.driver)
        self.armed = None
        return {"kind": kind if verified else "control", "reason": reason, "verified": verified,
                "detail": detail, "trial": armed.get("trial")}


def _serve(pipe, spec, db_path, envelope, factory_limit_w, interval_s, heartbeat_timeout_s, require_hotspot):
    driver = Nvoc(spec["binary"], spec["gpu"], supervised=True, authorization=spec["authorization"],
                  prefix=spec["prefix"])
    core = WatchdogCore(driver, Envelope(**envelope), factory_limit_w, heartbeat_timeout_s, require_hotspot)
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
                core.arm(*message[1:])
            elif action == "beat":
                core.beat()
            elif action == "disarm":
                core.armed = None
            elif action == "stop":
                return
            elif action == "lost":
                if core.armed is not None:
                    result = core.trip("control", "controller connection lost")
                    _journal(db_path, result["trial"], f"{result['reason']}; stock verified={result['verified']}; "
                                                       f"{result['detail']}")
                return
        trip = core.check()
        if trip:
            result = core.trip(*trip)
            _journal(db_path, result["trial"], f"{result['reason']}; stock verified={result['verified']}; "
                                               f"{result['detail']}")
            try:
                pipe.send(("tripped", result))
            except (OSError, EOFError):
                return


class HardwareWatchdog:
    """Controller-side handle of the watchdog process."""

    def __init__(self, driver, db_path, envelope, factory_limit_w, *, require_hotspot=False, interval_s=1.0,
                 heartbeat_timeout_s=15.0, start_timeout_s=30.0):
        context = get_context("spawn")
        self.pipe, child = context.Pipe()
        spec = {"binary": str(driver.binary), "gpu": driver.gpu, "authorization": driver.authorization,
                "prefix": driver.prefix}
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
        self.process.join(10)
        if self.process.is_alive():
            self.process.kill()
            self.process.join(5)
        self.pipe.close()
