"""GPU-free self-test of the independent watchdog process and the e-stop latch.

``oc-optimize self-test`` runs on any machine, including the frozen Windows
bundle, where ``multiprocessing`` spawn needs ``freeze_support``. It starts
the real watchdog process with an in-memory stand-in driver (deliberately
left non-stock), stops heartbeating, and checks that the watchdog:

* trips on the lost heartbeat, restores stock and verifies it by readback;
* latches the per-GPU emergency stop (in a private temporary lock folder);
* journals the event;

and that a controller-side experimental write is then refused. Nothing here
touches a GPU or the user's real lock folder.
"""

import json
import platform
import sqlite3
import sys
import tempfile
import time
from contextlib import closing
from pathlib import Path

from .arbiter import GpuArbiter
from .nvoc import Authorization, VfPoint
from .safety import EmergencyStop, Envelope

SELFTEST_GPU = "GPU-00000000-0000-0000-0000-000000000000"


class SelfTestDriver:
    """In-memory stand-in with the driver interface the watchdog uses."""

    selftest = True
    emulated = True

    def __init__(self, gpu=SELFTEST_GPU, *, lock_dir, start_offset=0):
        self.gpu = gpu
        self.binary = "self-test"
        self.prefix = ()
        self.authorization = Authorization(core_min_mhz=0, core_max_mhz=30)
        self.state = {"core": start_offset, "memory": 0, "points": {}, "lock": None}
        self.arbiter = GpuArbiter(gpu, lock_dir)

    def _write(self, experimental, key, value):
        with self.arbiter.writing(experimental):
            self.state[key] = value

    def set_offset(self, domain, value):
        self._write(value != 0, domain, value)

    def reset_curve(self):
        self._write(False, "points", {})

    def unlock(self):
        self._write(False, "lock", None)

    def offsets(self):
        return {"core": self.state["core"], "memory": self.state["memory"]}

    def curve(self):
        return [VfPoint(0, 800.0, 1500.0 + self.state["points"].get(0, 0), 1500.0, self.state["points"].get(0, 0))]

    def lock_mv(self):
        return self.state["lock"]

    def status(self):
        return {"core_c": 40.0, "hotspot_c": 50.0, "power_draw_w": 20.0, "power_limit_w": 220.0,
                "voltage_mv": 700.0, "clock_mhz": 210.0, "memory_clock_mhz": 405.0}


def run(timeout_s=60):
    from .hwwatchdog import HardwareWatchdog

    report = {"frozen": bool(getattr(sys, "frozen", False)), "platform": platform.platform(),
              "python": platform.python_version()}
    with tempfile.TemporaryDirectory(prefix="oc-optimize-selftest-", ignore_cleanup_errors=True) as folder:
        folder = Path(folder)
        db = folder / "selftest.sqlite3"
        controller = SelfTestDriver(lock_dir=folder / "locks")
        started = time.monotonic()
        dog = HardwareWatchdog(controller, db, Envelope(), 220.0, interval_s=.2, heartbeat_timeout_s=1.0,
                               start_timeout_s=timeout_s)
        report["watchdog_pid"] = dog.pid
        try:
            dog.arm("self-test", None, time.monotonic() + timeout_s)
            deadline = time.monotonic() + timeout_s
            while dog.poll() is None and time.monotonic() < deadline:
                time.sleep(.1)
            trip = dog.poll()
        finally:
            dog.close()
        report["seconds"] = round(time.monotonic() - started, 2)
        report["trip"] = trip
        report["rollback_verified"] = bool(trip and trip.get("verified") and "heartbeat" in trip.get("reason", ""))
        report["latched"] = controller.arbiter.latched() is not None
        try:
            controller.set_offset("core", 15)
            report["write_refused_after_trip"] = False
        except EmergencyStop:
            report["write_refused_after_trip"] = True
        controller.set_offset("core", 0)  # writes back to stock stay allowed
        try:
            with closing(sqlite3.connect(db)) as handle:
                events = handle.execute("SELECT detail FROM hardware_event WHERE source='watchdog'").fetchall()
        except sqlite3.Error:
            events = []
        report["journaled"] = any("stock verified=True" in row[0] for row in events)
    report["ok"] = all(report[key] for key in ("rollback_verified", "latched", "write_refused_after_trip",
                                               "journaled"))
    return report


def command(args):
    report = run()
    text = json.dumps(report, indent=2, default=str)
    if getattr(args, "json", None):
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(text + "\n", encoding="utf-8")
    print(text)
    print("Watchdog self-test " + ("PASSED" if report["ok"] else "FAILED"))
    if not report["ok"]:
        raise SystemExit(1)
    return report
