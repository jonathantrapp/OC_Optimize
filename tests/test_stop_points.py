"""Stop requests at deterministic points of the hardware-control lifecycle.

A GUI stop reaches the backend as KeyboardInterrupt (the job host turns a
"stop" line, or the loss of its stdin, into ``_thread.interrupt_main``).
These tests inject that interrupt at exact NVOC commands on the production
code path against the test-only emulator, and then check the emulated GPU,
the journal and the emergency-stop latch, not just the exception.
"""

import _thread
import sqlite3
import sys
import threading
import time
import unittest
from contextlib import closing
from unittest.mock import patch

from emulator_support import GPU, NVOC, PREFIX, STRESSOR, Emulator, FakeEvents

from oc_optimize import hardware, nvoc
from oc_optimize.emulator import gpu
from oc_optimize.hardware import HardwareSession, TrialSpec, final_rollback, journal, recover
from oc_optimize.nvoc import Authorization, Nvoc
from oc_optimize.safety import ControlFailure, Envelope

AUTH = Authorization(core_min_mhz=-60, core_max_mhz=250, memory_min_mhz=0, memory_max_mhz=1200,
                     point_min_mhz=-60, point_max_mhz=150, max_lock_mv=1000)
SET = "set-pstate-global-freq-offset"
RESET = ("reset-public-vftable-gpc-lock", "reset-public-vftable-offset", SET)


class StopAt:
    """Raise KeyboardInterrupt at the n-th NVOC command matching ``match``.

    ``when="before"``: the stop arrives before the command is issued.
    ``when="after"``: the stop arrived while the command ran; the command
    completes (as Nvoc._run guarantees) and the stop is delivered after it.
    ``phase`` limits matching to calls made inside restore_all (rollback)."""

    def __init__(self, match, nth=1, when="after", times=1, phase=None):
        self.match, self.nth, self.when, self.times, self.phase = match, nth, when, times, phase
        self.seen = 0
        self.fired = 0
        self.in_restore = False
        self.real = Nvoc._run

    def install(self, case):
        stopper = self
        real_restore = hardware.restore_all

        def run(driver, *args):
            hit = any(m in args for m in stopper.match) and (stopper.phase != "rollback" or stopper.in_restore)
            if hit:
                stopper.seen += 1
            fire = hit and stopper.seen >= stopper.nth and stopper.fired < stopper.times
            if fire and stopper.when == "before":
                stopper.fired += 1
                raise KeyboardInterrupt
            result = stopper.real(driver, *args)
            if fire:
                stopper.fired += 1
                raise KeyboardInterrupt
            return result

        def restore(driver):
            stopper.in_restore = True
            try:
                return real_restore(driver)
            finally:
                stopper.in_restore = False

        patcher = patch.object(Nvoc, "_run", run)
        patcher.start()
        case.addCleanup(patcher.stop)
        patcher = patch.object(hardware, "restore_all", restore)
        patcher.start()
        case.addCleanup(patcher.stop)
        return self


class StopPointCase(unittest.TestCase):
    def setUp(self):
        self.emu = Emulator()
        self.addCleanup(self.emu.close)

    def session(self):
        driver = Nvoc(NVOC, GPU, supervised=True, authorization=AUTH, prefix=PREFIX)
        context = journal(self.emu.db)
        db = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        session = HardwareSession(db, driver, STRESSOR, envelope=Envelope(), events=FakeEvents(self.emu.state),
                                  stressor_prefix=PREFIX, sleep=lambda _s: None, progress=lambda *_a: None)
        session.cooldown_s = 0
        session.establish(reference_workloads=(), seconds=3)
        return session

    def assert_stock(self):
        state = self.emu.read()
        self.assertEqual(state["offsets"], {"core": 0, "memory": 0})
        self.assertEqual(state["points"], {})
        self.assertIsNone(state["lock"])

    def assert_clean(self, session):
        self.assert_stock()
        self.assertIsNone(session.latched())
        states = [row[0] for row in session.db.execute("SELECT state FROM hardware_trial")]
        self.assertNotIn("pending", states)
        self.assertFalse(list((self.emu.path / "locks").glob("*.estop")))
        self.assert_lock_free()

    def assert_lock_free(self):
        """No process holds the emulator state lock. (The lock file itself
        persists by design: the lock is an OS lock on it, never a deletion.)"""
        handle = gpu._open_lock_file(self.emu.state.with_suffix(".lock"))
        try:
            self.assertTrue(gpu._try_lock(handle), "the emulator state lock is still held")
            gpu._unlock(handle)
        finally:
            handle.close()

    def hold_lock_in_child(self):
        """A separate live process that holds the emulator state lock."""
        import os
        import subprocess
        from pathlib import Path

        root = str(Path(gpu.__file__).resolve().parents[2])
        script = ("import sys,time;from oc_optimize.emulator import gpu;"
                  "s=gpu.State(sys.argv[1]);s.__enter__();print('held',flush=True);time.sleep(600)")
        child = subprocess.Popen([sys.executable, "-c", script, str(self.emu.state)], stdout=subprocess.PIPE,
                                 text=True, cwd=root, env=os.environ | {"PYTHONPATH": root})

        def stop():
            child.kill()
            child.wait()
            child.stdout.close()
        self.addCleanup(stop)
        self.assertEqual(child.stdout.readline().strip(), "held")
        return child

    def trial(self, session):
        return session.trial(TrialSpec("trial", "pstate", ("cuda@3",), 3, core_mhz=30))

    def events(self, session):
        return [row[0] for row in session.db.execute("SELECT detail FROM hardware_event")]


class TrialStopTests(StopPointCase):
    def test_stop_before_the_first_write(self):
        session = self.session()
        StopAt((SET,), when="before").install(self)
        with self.assertRaises(KeyboardInterrupt):
            self.trial(session)
        self.assert_clean(session)

    def test_stop_while_a_write_is_running(self):
        session = self.session()
        StopAt((SET,), when="after").install(self)
        with self.assertRaises(KeyboardInterrupt):
            self.trial(session)
        self.assert_clean(session)
        record = session.db.execute("SELECT state FROM hardware_trial ORDER BY rowid DESC LIMIT 1").fetchone()
        self.assertEqual(record[0], "aborted")

    def test_stop_during_the_workload(self):
        session = self.session()
        StopAt(("get-status",), nth=2).install(self)
        with self.assertRaises(KeyboardInterrupt):
            self.trial(session)
        self.assert_clean(session)
        self.assertIsNone(gpu.loaded(self.emu.read()))

    def test_stop_during_the_routine_rollback(self):
        session = self.session()
        StopAt(RESET, phase="rollback").install(self)
        with self.assertRaises(KeyboardInterrupt):
            self.trial(session)
        self.assert_clean(session)
        self.assertIn("stop requested during rollback; finishing the rollback", self.events(session))
        row = session.db.execute("SELECT state FROM hardware_trial ORDER BY rowid DESC LIMIT 1").fetchone()
        self.assertEqual(row[0], "completed")  # the trial itself had passed

    def test_stop_during_rollback_verification(self):
        session = self.session()
        real, real_rollback = hardware.verify_stock, HardwareSession.rollback
        calls = []
        inside = []

        def verify(*args, **kwargs):
            result = real(*args, **kwargs)
            if inside:
                calls.append(1)
                if len(calls) == 1:
                    raise KeyboardInterrupt  # arrived during the readback
            return result

        def rollback(self_, *args):
            inside.append(1)
            try:
                return real_rollback(self_, *args)
            finally:
                inside.clear()

        with patch.object(hardware, "verify_stock", verify), patch.object(HardwareSession, "rollback", rollback),                 self.assertRaises(KeyboardInterrupt):
            self.trial(session)
        self.assertGreaterEqual(len(calls), 2)  # verified again before stopping
        self.assert_clean(session)

    def test_two_stops_during_rollback_latch_and_need_recovery(self):
        session = self.session()
        StopAt(RESET, phase="rollback", times=2).install(self)
        with self.assertRaises(ControlFailure):
            self.trial(session)
        self.assertIsNotNone(session.latched())
        row = session.db.execute("SELECT state FROM hardware_trial ORDER BY rowid DESC LIMIT 1").fetchone()
        self.assertEqual(row[0], "pending")
        recover(session.db, session.driver, envelope=Envelope())
        self.assert_clean(session)

    def test_stops_during_the_workload_and_again_during_rollback(self):
        session = self.session()
        StopAt(("get-status",), nth=2).install(self)
        StopAt(RESET, phase="rollback").install(self)
        with self.assertRaises(KeyboardInterrupt):
            self.trial(session)
        self.assert_clean(session)


class FinalRollbackStopTests(StopPointCase):
    def dirty(self, session):
        session.driver.set_offset("core", 45)
        self.assertEqual(self.emu.read()["offsets"]["core"], 45)

    def test_stop_during_final_rollback_finishes_it(self):
        session = self.session()
        self.dirty(session)
        StopAt(RESET, phase="rollback").install(self)
        with self.assertRaises(KeyboardInterrupt):
            final_rollback(session.db, session.driver, Envelope())
        self.assert_clean(session)
        self.assertIn("stop requested during final rollback; finishing the rollback", self.events(session))

    def test_stop_while_final_rollback_verifies_stock(self):
        session = self.session()
        StopAt(("get-settings",), nth=1).install(self)
        with self.assertRaises(KeyboardInterrupt):
            final_rollback(session.db, session.driver, Envelope())
        self.assert_clean(session)

    def test_second_stop_during_final_rollback_latches(self):
        session = self.session()
        self.dirty(session)
        StopAt(RESET, phase="rollback", times=2).install(self)
        with self.assertRaises(KeyboardInterrupt):
            final_rollback(session.db, session.driver, Envelope())
        self.assertIn("interrupted twice", session.latched()["reason"])
        recover(session.db, session.driver, envelope=Envelope())
        self.assert_clean(session)


class NativeCommandTests(StopPointCase):
    def test_a_stop_does_not_kill_a_running_native_command(self):
        """The stop is delivered after the command completes, not by killing it."""
        session = self.session()
        self.emu.update(faults={"delay_command": SET, "delay_seconds": 1.0})
        timer = threading.Timer(.3, _thread.interrupt_main)
        timer.start()
        self.addCleanup(timer.cancel)
        started = time.monotonic()
        with self.assertRaises(KeyboardInterrupt):
            session.driver.set_offset("core", 15)
        # The write ran to completion and released the emulator state lock.
        self.assertGreaterEqual(time.monotonic() - started, .9)
        self.assertEqual(self.emu.read()["offsets"]["core"], 15)
        self.assert_lock_free()
        final_rollback(session.db, session.driver, Envelope())
        self.assert_clean(session)

    def test_an_unresponsive_native_command_is_killed_by_the_timeout(self):
        session = self.session()
        self.emu.update(faults={"hang_command": "get-uuid"})
        with patch.object(nvoc, "COMMAND_TIMEOUT_S", 1), self.assertRaisesRegex(ControlFailure, "watchdog timeout"):
            session.driver.read("get-uuid")

    def test_a_lock_left_by_a_killed_process_is_recovered(self):
        child = self.hold_lock_in_child()
        child.kill()
        child.wait()
        started = time.monotonic()
        with gpu.State(self.emu.state) as data:
            data["calls"] += 0
        self.assertLess(time.monotonic() - started, 2)
        self.assert_lock_free()

    def test_a_leftover_lock_file_from_the_old_format_does_not_block(self):
        import subprocess
        child = subprocess.Popen([sys.executable, "-c", "pass"])
        child.wait()
        self.emu.state.with_suffix(".lock").write_text(str(child.pid))  # pre-0.2.0-alpha.2 leftover
        started = time.monotonic()
        with gpu.State(self.emu.state) as data:
            data["calls"] += 0
        self.assertLess(time.monotonic() - started, 2)
        self.assert_lock_free()

    def test_a_lock_held_by_a_live_process_is_respected(self):
        self.hold_lock_in_child()
        started = time.monotonic()
        with self.assertRaises(TimeoutError):
            with gpu.State(self.emu.state, timeout=.5):
                pass
        self.assertGreaterEqual(time.monotonic() - started, .5)


if __name__ == "__main__":
    unittest.main()
