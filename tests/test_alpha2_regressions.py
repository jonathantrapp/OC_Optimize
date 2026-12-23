"""Regression tests for the issues found by independent testing of 0.1.0-alpha.1.

Each test reproduces one reported defect. They were written, and seen to fail,
before the corresponding fix. Emulator tests run the real subprocess, journal
and watchdog-process paths against the test-only GPU emulator; nothing here is
a hardware measurement.
"""

import json
import os
import random
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from emulator_support import GPU, NVOC, PREFIX, Emulator
from test_emulator import AUTH, EmulatorCase

import oc_optimize
from oc_optimize import campaigns, gate, hardware, native, profiles, safety, search, vf, vram
from oc_optimize.hardware import TABLES, HardwareSession, TrialSpec, operating_point, recover
from oc_optimize.hwwatchdog import HardwareWatchdog, WatchdogCore
from oc_optimize.model import ScanError
from oc_optimize.nvoc import INTERFACE, UPSTREAM, Nvoc, VfPoint
from oc_optimize.safety import ControlFailure, Envelope

ROOT = Path(__file__).resolve().parent.parent
OTHER_GPU = "GPU-87654321-abcd-1234-abcd-1234567890ab"


def emergency_stop():
    return getattr(safety, "EmergencyStop", ())


def writes(emu):
    return emu.read().get("writes", [])


# --------------------------------------------------------------------------------------------
# P0: watchdog race, e-stop latch and interprocess write arbitration
# --------------------------------------------------------------------------------------------
class EmergencyStopTests(EmulatorCase):
    def driver(self):
        return Nvoc(NVOC, GPU, supervised=True, authorization=AUTH, prefix=PREFIX)

    def test_reported_sequence_cannot_undo_a_verified_rollback(self):
        """apply +15 @20, heartbeat lost, watchdog verifies stock, controller writes +30 @21."""
        controller, watchdog_driver = self.driver(), self.driver()
        controller.set_point_offset(20, 15)
        core = WatchdogCore(watchdog_driver, Envelope(), 220.0, 1.0, False)
        core.arm("race", None, time.monotonic() + 60)
        result = core.trip("control", "controller heartbeat lost")
        self.assertTrue(result["verified"])
        refused = None
        try:
            controller.set_point_offset(21, 30)
        except ControlFailure as exc:
            refused = exc
        self.assert_stock()
        self.assertIsInstance(refused, emergency_stop())
        controller.set_point_offset(21, 0)  # rollback writes stay allowed while latched
        controller.reset_curve()

    def test_in_flight_write_completes_before_the_watchdog_rolls_back(self):
        controller, watchdog_driver = self.driver(), self.driver()
        self.emu.update(faults={"delay_command": "set-public-vftable-point-offset", "delay_seconds": 1.5})
        started = threading.Event()
        errors = []

        def write():
            started.set()
            try:
                controller.set_point_offset(20, 15)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        thread = threading.Thread(target=write)
        thread.start()
        started.wait()
        time.sleep(.4)  # the write is now in flight inside the native call
        core = WatchdogCore(watchdog_driver, Envelope(), 220.0, 1.0, False)
        core.arm("in-flight", None, time.monotonic() + 60)
        result = core.trip("control", "controller heartbeat lost")
        thread.join(10)
        self.assertEqual(errors, [])
        self.assertTrue(result["verified"], result)
        self.assert_stock()  # the in-flight +15 landed first and was rolled back
        log = [entry[:3] for entry in writes(self.emu)]
        self.assertLess(log.index(["set-public-vftable-point-offset", "20", "15"]),
                        log.index(["reset-public-vftable-offset"]))

    def test_watchdog_process_trip_during_multi_point_apply(self):
        """Actual watchdog process, actual delayed native write, actual journal."""
        session = self.session()
        dog = HardwareWatchdog(session.driver, self.emu.db, Envelope(), 220.0, interval_s=.2,
                               heartbeat_timeout_s=1.0)
        self.addCleanup(dog.close)
        session.watchdog = dog
        self.emu.update(faults={"delay_command": "set-public-vftable-point-offset", "delay_seconds": 2.5})
        with self.assertRaises(ControlFailure):
            session.trial(TrialSpec("race", "vf", ("cuda",), 10, points={20: 15, 21: 30}))
        self.emu.update(faults={"delay_command": None})
        deadline = time.monotonic() + 30
        while dog.poll() is None and time.monotonic() < deadline:
            time.sleep(.1)
        self.assertTrue(dog.poll()["verified"], dog.poll())
        self.assert_stock()
        log = [entry[:3] for entry in writes(self.emu)]
        self.assertNotIn(["set-public-vftable-point-offset", "21", "30"], log)
        events = [row[0] for row in session.db.execute("SELECT detail FROM hardware_event")]
        self.assertTrue(any("stock verified=True" in detail for detail in events), events)
        with self.assertRaises(emergency_stop() or ControlFailure):
            session.trial(TrialSpec("trial", "pstate", ("cuda",), 10, core_mhz=15))
        recover(session.db, session.driver)
        self.assertIsNone(session.driver.arbiter.latched())
        # A tripped watchdog stays tripped; the next command starts a new one.
        with self.assertRaises(ControlFailure):
            session.trial(TrialSpec("trial", "pstate", ("cuda",), 10, core_mhz=15))
        recover(session.db, session.driver)
        session.watchdog = HardwareWatchdog(session.driver, self.emu.db, Envelope(), 220.0, interval_s=.2)
        self.addCleanup(session.watchdog.close)
        self.assertEqual(session.trial(TrialSpec("trial", "pstate", ("cuda",), 10, core_mhz=15))["outcome"],
                         "passed")

    def test_heartbeats_continue_during_a_slow_multi_point_apply(self):
        session = self.session()
        dog = HardwareWatchdog(session.driver, self.emu.db, Envelope(), 220.0, interval_s=.1,
                               heartbeat_timeout_s=1.0)
        self.addCleanup(dog.close)
        session.watchdog = dog
        self.emu.update(faults={"delay_command": "set-public-vftable-point-offset", "delay_seconds": .4})
        record = session.trial(TrialSpec("vf", "vf", ("cuda",), 10, points={20: 15, 21: 15, 22: 15, 23: 15}))
        self.assertEqual(record["outcome"], "passed", record["fault"])
        self.assertIsNone(dog.poll())
        self.assert_stock()

    def test_trip_during_stressor_start_kills_the_stressor(self):
        session = self.session()
        real = subprocess.Popen
        started = []

        def popen(*args, **kwargs):
            process = real(*args, **kwargs)
            started.append(process)
            # The watchdog trips between process creation and arming.
            arbiter = getattr(session.driver, "arbiter", None)
            if arbiter is not None:
                arbiter.latch("test: watchdog tripped during stressor start", None)
            return process

        with patch("oc_optimize.hardware.subprocess.Popen", popen), self.assertRaises(ControlFailure):
            session.trial(TrialSpec("trial", "pstate", ("cuda",), 10, core_mhz=30))
        self.assertTrue(started)
        self.assertIsNotNone(started[0].poll())
        self.assert_stock()

    def test_controller_latches_and_writes_nothing_when_the_watchdog_is_dead(self):
        session = self.session()
        dog = HardwareWatchdog(session.driver, self.emu.db, Envelope(), 220.0, interval_s=.2,
                               heartbeat_timeout_s=60)
        self.addCleanup(dog.close)
        session.watchdog = dog
        dog.process.kill()
        dog.process.join(10)
        with self.assertRaises(ControlFailure):
            session.trial(TrialSpec("trial", "pstate", ("cuda",), 10, core_mhz=30))
        self.assert_stock()
        self.assertNotIn(["set-pstate-global-freq-offset", "core", "30"],
                         [[e[0], e[2], e[5]] for e in writes(self.emu) if len(e) > 5])
        self.assertIsNotNone(session.driver.arbiter.latched())

    def test_watchdog_stopped_while_armed_rolls_back(self):
        driver = self.driver()
        dog = HardwareWatchdog(driver, self.emu.db, Envelope(), 220.0, interval_s=.2, heartbeat_timeout_s=60)
        driver.set_offset("core", 45)
        dog.arm("t-stop", None, time.monotonic() + 60)
        dog.close()
        self.assert_stock()

    def test_final_rollback_is_verified_when_a_session_ends(self):
        campaigns.integration_test(self.emu.args(out=self.emu.path / "gate.json"))
        args = self.emu.args(domain="core", offset_mhz=30, seconds=10, workloads=["cuda"],
                             out=self.emu.path / "trial.json", _no_watchdog=True)
        with campaigns.supervised_session(args, safety_auth()) as (session, _, _):
            session.driver.set_offset("core", 30)  # left behind by a controller bug
        self.assert_stock()


def safety_auth():
    from oc_optimize.nvoc import Authorization

    return Authorization(core_min_mhz=0, core_max_mhz=30)


class ArbitrationTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        patcher = patch.dict(os.environ, {"OC_OPTIMIZE_LOCK_DIR": self.folder.name})
        patcher.start()
        self.addCleanup(patcher.stop)

    def arbiter(self):
        from oc_optimize.arbiter import GpuArbiter

        return GpuArbiter(GPU)

    def hold(self, kind, seconds):
        code = ("import sys,time\nfrom oc_optimize.arbiter import GpuArbiter\n"
                f"with GpuArbiter({GPU!r}).{kind}():\n print('held', flush=True)\n time.sleep({seconds})\n")
        process = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, cwd=ROOT,
                                   env={**os.environ, "PYTHONPATH": str(ROOT)})
        self.addCleanup(process.stdout.close)  # cleanups run last-in first-out: wait, then close
        self.addCleanup(process.wait, 30)
        self.assertEqual(process.stdout.readline().strip(), "held")
        return process

    def test_write_lock_is_exclusive_across_processes(self):
        self.hold("write", 1.0)
        started = time.monotonic()
        with self.arbiter().write(timeout_s=10):
            waited = time.monotonic() - started
        self.assertGreater(waited, .5)

    def test_one_controller_per_gpu_across_databases(self):
        self.hold("session", 5)
        with self.assertRaisesRegex(ScanError, "controls this GPU"), self.arbiter().session():
            pass

    def test_latch_blocks_experimental_writes_but_not_rollback(self):
        arbiter = self.arbiter()
        arbiter.latch("test", "trial-1")
        with self.assertRaises(safety.EmergencyStop), arbiter.writing(experimental=True):
            pass
        with arbiter.writing(experimental=False):
            pass
        self.assertEqual(self.arbiter().latched()["trial"], "trial-1")  # persisted for other processes
        arbiter.clear("verified")
        self.assertIsNone(self.arbiter().latched())

    def test_latch_set_while_a_write_is_held_takes_effect_for_the_next_write(self):
        first, second = self.arbiter(), self.arbiter()
        holding, release, finished = threading.Event(), threading.Event(), []

        def controller():
            with first.writing(experimental=True):
                holding.set()
                release.wait(5)
            try:
                with first.writing(experimental=True):
                    finished.append("wrote")
            except safety.EmergencyStop:
                finished.append("refused")

        thread = threading.Thread(target=controller)
        thread.start()
        holding.wait(5)
        second.latch("watchdog", None)
        acquired = threading.Event()

        def watchdog():
            with second.write(timeout_s=10):
                acquired.set()

        dog = threading.Thread(target=watchdog)
        dog.start()
        self.assertFalse(acquired.wait(.3))  # waits for the in-flight write
        release.set()
        thread.join(10)
        dog.join(10)
        self.assertTrue(acquired.is_set())
        self.assertEqual(finished, ["refused"])

    def test_frozen_style_watchdog_self_test(self):
        from oc_optimize import selftest

        report = selftest.run(timeout_s=30)
        self.assertTrue(report["ok"], report)
        self.assertTrue(report["rollback_verified"])
        self.assertTrue(report["write_refused_after_trip"])


# --------------------------------------------------------------------------------------------
# P0: curve generation
# --------------------------------------------------------------------------------------------
def curve(count=7, start=750, step_mv=50, base=1500, step_mhz=60):
    return [VfPoint(i, start + i * step_mv, base + i * step_mhz, base + i * step_mhz, 0) for i in range(count)]


def tested(point, confirmed=None, failed=None):
    return vf.BinResult(point.index, point.voltage_mv, point.default_mhz, confirmed_offset_mhz=confirmed,
                        first_failed_offset_mhz=failed, coverage="bracketed" if confirmed is not None else "open")


class CurveSafetyTests(unittest.TestCase):
    def test_interpolation_never_crosses_a_failed_bin(self):
        points = curve(5, 800, 25)  # 800, 825, 850, 875, 900 mV
        results = [tested(points[0], 90), tested(points[2], None, 15), tested(points[4], 90)]
        rows = {row["voltage_mv"]: row for row in vf.interpolate(points, results)}
        self.assertIsNone(rows[850]["offset_mhz"])
        self.assertIsNone(rows[825]["offset_mhz"])
        self.assertIsNone(rows[875]["offset_mhz"])
        built = {row["voltage_mv"]: row for row in profiles.build_curve(points, list(rows.values()), 900, 30)}
        self.assertLessEqual(built[850]["offset_mhz"], 0)

    def test_inconclusive_and_unreachable_bins_block_interpolation(self):
        points = curve(3, 800, 50)
        middle = tested(points[1])
        middle.coverage = "unreachable"
        rows = vf.interpolate(points, [tested(points[0], 60), middle, tested(points[2], 60)])
        self.assertIsNone(rows[1]["offset_mhz"])

    def test_curve_never_exceeds_a_confirmed_limit(self):
        points = [VfPoint(0, 800, 1500, 1500, 0), VfPoint(1, 850, 1500, 1500, 0), VfPoint(2, 900, 1560, 1560, 0)]
        rows = [{"index": 0, "voltage_mv": 800, "default_mhz": 1500, "offset_mhz": 150, "source": "measured"},
                {"index": 1, "voltage_mv": 850, "default_mhz": 1500, "offset_mhz": 45, "source": "measured"},
                {"index": 2, "voltage_mv": 900, "default_mhz": 1560, "offset_mhz": 90, "source": "measured"}]
        built = profiles.build_curve(points, rows, 900, 30)
        limits = {0: 1620, 1: 1515, 2: 1620}
        for row in built:
            self.assertLessEqual(row["target_mhz"], limits[row["index"]], row)
        targets = [row["target_mhz"] for row in built]
        self.assertEqual(targets, sorted(targets))
        self.assertEqual(built[0]["target_mhz"], 1515)  # lowered, not the 1515 point raised
        self.assertTrue(built[0]["lowered"])

    def test_points_above_the_stock_peak_are_not_assumed_unreachable(self):
        points = [*curve(3, 700, 50), VfPoint(9, 1200, 2500, 2500, 0)]
        rows = vf.interpolate(points, [tested(points[0], 90), tested(points[1], 90)])
        with self.assertRaisesRegex(ScanError, "infeasible"):
            profiles.build_curve(points, rows, 750, 30)
        self.assertNotIn("reachable_mv", profiles.candidate_profiles.__code__.co_varnames)

    def test_sources_distinguish_measured_interpolated_and_untested_points(self):
        points = curve(6, 750, 50)
        results = [tested(points[1], 90), tested(points[3], 60)]
        rows = profiles.build_curve(points, vf.interpolate(points, results), 1000, 30)
        sources = {row["index"]: row["source"] for row in rows}
        self.assertEqual(sources[1], "measured")
        self.assertEqual(sources[2], "interpolated")
        self.assertEqual(sources[0], "untested (stock)")
        self.assertEqual(sources[5], "untested (stock)")

    def test_negative_margins_are_rejected(self):
        points = curve(3)
        rows = vf.interpolate(points, [tested(points[0], 60), tested(points[2], 60)])
        with self.assertRaises(ValueError):
            profiles.build_curve(points, rows, 900, -30)
        with self.assertRaises(ValueError):
            profiles.candidate_profiles(points, [tested(points[0], 60)], rows, [], GPU, "c", margin_mhz=-15)


# --------------------------------------------------------------------------------------------
# P1: gate and campaign integrity
# --------------------------------------------------------------------------------------------
class JournalCase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = sqlite3.Row
        self.db.executescript(TABLES)
        folder = Path(self.folder.name)
        (folder / "nvoc").write_bytes(b"nvoc")
        (folder / "stressor").write_bytes(b"stressor")
        self.driver = SimpleNamespace(gpu=GPU, binary=folder / "nvoc", emulated=False)
        self.stressor = folder / "stressor"

    def add_gate(self, passed, envelope=None):
        record = {"binding": gate.binding(self.driver, self.stressor, "617.42", envelope or Envelope()),
                  "finished_epoch": time.time(), "passed": passed}
        with self.db:
            self.db.execute("INSERT INTO hardware_gate (gpu, created, passed, record) VALUES (?,?,?,?)",
                            (GPU.casefold(), "now", int(passed), json.dumps(record)))


class GateTests(JournalCase):
    def test_newest_failed_gate_disables_writes(self):
        self.add_gate(True)
        self.add_gate(False)
        with self.assertRaisesRegex(ScanError, "most recent"):
            gate.check_gate(self.db, self.driver, self.stressor, "617.42", Envelope())

    def test_gate_is_bound_to_the_safety_configuration_and_app_version(self):
        self.add_gate(True)
        gate.check_gate(self.db, self.driver, self.stressor, "617.42", Envelope())
        with self.assertRaises(ScanError):
            gate.check_gate(self.db, self.driver, self.stressor, "617.42", Envelope(core_c=75))
        with patch.object(oc_optimize, "__version__", "9.9.9"), self.assertRaises(ScanError):
            gate.check_gate(self.db, self.driver, self.stressor, "617.42", Envelope())

    def test_emulated_gate_never_unlocks_hardware(self):
        self.driver.emulated = True
        self.add_gate(True)
        self.driver.emulated = False
        with self.assertRaises(ScanError):
            gate.check_gate(self.db, self.driver, self.stressor, "617.42", Envelope())


def trial_record(gpu, campaign, sha, phase="vf-screen", offset=30, point=5, workloads=("cuda",), seconds=30):
    return {"id": os.urandom(8).hex(), "uuid": gpu, "campaign": campaign, "campaign_sha": sha, "phase": phase,
            "state": "completed", "outcome": "passed", "workloads": list(workloads), "duration_s": seconds,
            "knobs": {"core_mhz": 0, "memory_mhz": 0, "points": {str(point): offset}, "lock_point": point}}


class CampaignIntegrityTests(JournalCase):
    def config(self, **changes):
        return {"kind": "vf", "gpu": GPU.casefold(), "config": {"screen_seconds": 30, **changes}}

    def insert(self, record):
        hardware.write_record(self.db, record, record["state"])

    def test_resume_with_a_different_configuration_is_rejected(self):
        sha = campaigns.register_campaign(self.db, "c1", self.config(), resume=False)
        self.assertEqual(campaigns.register_campaign(self.db, "c1", self.config(), resume=True), sha)
        with self.assertRaisesRegex(ScanError, "configuration"):
            campaigns.register_campaign(self.db, "c1", self.config(screen_seconds=60), resume=True)
        with self.assertRaisesRegex(ScanError, "Unknown campaign"):
            campaigns.register_campaign(self.db, "nope", self.config(), resume=True)
        with self.assertRaises(ScanError):
            campaigns.register_campaign(self.db, "c1", self.config(), resume=False)  # immutable

    def test_replay_rejects_trials_from_another_gpu(self):
        sha = campaigns.register_campaign(self.db, "c1", self.config(), resume=False)
        self.insert(trial_record(OTHER_GPU, "c1", sha))
        with self.assertRaisesRegex(ScanError, "another GPU"):
            campaigns.replay(self.db, "c1", ("vf-screen",), lambda r: r["id"], gpu=GPU, sha=sha)

    def test_replay_rejects_mismatched_settings_and_workloads(self):
        sha = campaigns.register_campaign(self.db, "c1", self.config(), resume=False)

        def check(record):
            if record["workloads"] != ["cuda"] or record["duration_s"] != 30:
                return "workloads or duration differ"
            return None

        self.insert(trial_record(GPU, "c1", "other-sha"))
        with self.assertRaises(ScanError):
            campaigns.replay(self.db, "c1", ("vf-screen",), lambda r: r["id"], gpu=GPU, sha=sha, check=check)
        self.db.execute("DELETE FROM hardware_trial")
        self.insert(trial_record(GPU, "c1", sha, seconds=10))
        with self.assertRaisesRegex(ScanError, "duration"):
            campaigns.replay(self.db, "c1", ("vf-screen",), lambda r: r["id"], gpu=GPU, sha=sha, check=check)
        self.db.execute("DELETE FROM hardware_trial")
        good = trial_record(GPU, "c1", sha)
        self.insert(good)
        replayed = campaigns.replay(self.db, "c1", ("vf-screen",), lambda r: r["id"], gpu=GPU, sha=sha, check=check)
        self.assertEqual(list(replayed), [good["id"]])

    def test_vram_results_are_scoped_to_gpu_driver_and_calibration(self):
        scope = {"gpu": GPU.casefold(), "driver_version": "617.42", "calibration": {"clock_ratio": 1.0}}
        campaigns.save_result(self.db, "c1", "vram", {"heat_soaked_mhz": 500}, provenance=scope)
        self.assertEqual(campaigns.latest_result(self.db, "vram", **scope)["heat_soaked_mhz"], 500)
        self.assertIsNone(campaigns.latest_result(self.db, "vram", **{**scope, "gpu": OTHER_GPU.casefold()}))
        self.assertIsNone(campaigns.latest_result(self.db, "vram", **{**scope, "driver_version": "620.00"}))
        self.assertIsNone(campaigns.latest_result(self.db, "vram", **{**scope, "calibration": {"clock_ratio": 2.0}}))


# --------------------------------------------------------------------------------------------
# P1: profile validation
# --------------------------------------------------------------------------------------------
def profile_for(points, tier="daily-candidate", **changes):
    rows = vf.interpolate(points, [tested(points[1], 60), tested(points[3], 60)])
    built = profiles.build_curve(points, rows, points[3].voltage_mv, 30)
    profile = {
        "name": "cap-900mV", "tier": tier, "uuid": GPU, "campaign": "c1", "mode": "HARDWARE_MEASURED",
        "created": "now", "cap_mv": points[3].voltage_mv,
        "cap_mhz": next(r["target_mhz"] for r in built if r["index"] == 3), "margin_mhz": 30,
        "memory_offset_mhz": 0, "memory_units": "NVAPI P0 delta MHz", "points": built,
        "applicable_at_startup": False,
        "validation": [{"at": "now", "trial": "t", "outcome": "passed", "fault": None, "seconds": 180,
                        "soak_minutes": 20, "plan": []}] if tier == "daily-candidate" else [],
    }
    profile.update(changes)
    return profile


class ProfileValidationTests(unittest.TestCase):
    def session(self, points, outcome):
        trial = lambda spec: {"id": "t2", "outcome": outcome, "fault": "detector error"}  # noqa: E731
        driver = SimpleNamespace(gpu=GPU, curve=lambda: points)
        return SimpleNamespace(driver=driver, trial=trial, mode="HARDWARE_MEASURED")

    def test_failed_revalidation_revokes_daily_candidate(self):
        points = curve(6, 750, 50)
        profile = profile_for(points)
        profile, _ = profiles.validate_profile(self.session(points, "unstable"), profile, 180, 20)
        self.assertNotEqual(profile["tier"], "daily-candidate")
        self.assertEqual(profile["revoked"][-1]["trial"], "t2")

    def test_short_validation_does_not_grant_daily_candidate(self):
        points = curve(6, 750, 50)
        profile = profile_for(points, tier="extended")
        profile, _ = profiles.validate_profile(self.session(points, "passed"), profile, 10, 1)
        self.assertEqual(profile["tier"], "extended")

    def test_full_pass_that_never_reached_the_curve_top_is_not_a_daily_candidate(self):
        points = curve(6, 750, 50)
        cap = profile_for(points)["cap_mhz"]
        # Measured: a light render alone fell to P3 at 780 MHz; loaded clocks sit just under the target.
        for clock, tier in ((780.0, "extended"), (cap - 5, "daily-candidate")):
            with self.subTest(clock=clock):
                session = self.session(points, "passed")
                samples = [{"workload": "light", "clock_mhz": clock}, {"workload": "mixed", "clock_mhz": cap}]
                session.trial = lambda spec, samples=samples: {"id": "t3", "outcome": "passed", "fault": None,
                                                               "samples": samples}
                profile, _ = profiles.validate_profile(session, profile_for(points, tier="extended"), 180, 20)
                self.assertEqual(profile["tier"], tier, profile["validation"][-1])
                self.assertEqual(profile["validation"][-1]["curve_top_reached"], tier == "daily-candidate")

    def test_profile_schema_and_consistency_are_validated(self):
        points = curve(6, 750, 50)
        profiles.check_profile(profile_for(points))
        bad_point = profile_for(points)
        bad_point["points"][2]["target_mhz"] += 45  # target no longer default + offset
        unsafe_offset = profile_for(points)
        unsafe_offset["points"][0]["offset_mhz"] = 400
        unsafe_offset["points"][0]["target_mhz"] = unsafe_offset["points"][0]["default_mhz"] + 400
        non_monotonic = profile_for(points)
        non_monotonic["points"][0]["offset_mhz"] += 300
        non_monotonic["points"][0]["target_mhz"] += 300
        cases = {
            "negative margin": profile_for(points, margin_mhz=-30),
            "startup flag": profile_for(points, applicable_at_startup=True),
            "bad uuid": profile_for(points, uuid="GPU-nope"),
            "path name": profile_for(points, name="../evil"),
            "no provenance": profile_for(points, campaign=None, mode=None),
            "memory": profile_for(points, memory_offset_mhz=-50),
            "daily without validation": profile_for(points, validation=[]),
            "short validation": profile_for(points, validation=[{"outcome": "passed", "seconds": 10,
                                                                  "soak_minutes": 1, "trial": "t"}]),
            "inconsistent point": bad_point, "offset bounds": unsafe_offset, "non-monotonic": non_monotonic,
        }
        for name, profile in cases.items():
            with self.subTest(name), self.assertRaises(ScanError):
                profiles.check_profile(profile)


class OperatingPointTests(unittest.TestCase):
    def test_any_post_warmup_overclock_fails(self):
        samples = [{"voltage_mv": 900.0, "clock_mhz": 1800.0, "memory_clock_mhz": 7001.0} for _ in range(25)]
        for index in (8, 12, 16, 20, 24):
            samples[index] = {**samples[index], "clock_mhz": 2100.0}
        _, problem = operating_point(samples, {"voltage_mv": 900.0, "frequency_mhz": 1800.0})
        self.assertIsNotNone(problem)
        self.assertIs(problem[0], ControlFailure)

    def test_overclock_during_warmup_also_fails(self):
        samples = [{"voltage_mv": 900.0, "clock_mhz": 1800.0} for _ in range(25)]
        samples[1] = {**samples[1], "clock_mhz": 2100.0}
        _, problem = operating_point(samples, {"voltage_mv": 900.0, "frequency_mhz": 1800.0})
        self.assertIsNotNone(problem)
        self.assertIs(problem[0], ControlFailure)


class EvidenceLabelTests(EmulatorCase):
    def test_emulator_evidence_is_labelled_emulated(self):
        session = self.session()
        self.assertTrue(session.driver.emulated)
        record = session.trial(TrialSpec("trial", "pstate", ("cuda",), 10, core_mhz=15))
        self.assertEqual(record["mode"], "EMULATED")
        from argparse import Namespace

        from oc_optimize import hwreport

        data = hwreport.command(Namespace(db=self.emu.db, out=self.emu.path / "report"))
        self.assertEqual(data["mode"], "EMULATED")
        self.assertIn("EMULATED", (self.emu.path / "report" / "characterization.md").read_text())


# --------------------------------------------------------------------------------------------
# P2: search boundaries and termination
# --------------------------------------------------------------------------------------------
class MemorySession:
    """In-memory stand-in for HardwareSession.trial in VRAM tests."""

    def __init__(self, limit, soak_limit=None, inconclusive=()):
        self.limit, self.soak_limit, self.inconclusive = limit, soak_limit, set(inconclusive)
        self.baseline = SimpleNamespace(reference={"vram": {"workload": "vram", "work_rate": {"x": 100.0}}},
                                        stock_memory_mhz=7001.0)
        self.probes = []

    def trial(self, spec):
        offset = spec.memory_mhz
        self.probes.append((spec.phase, offset))
        limit = self.soak_limit if spec.phase == "vram-soak" and self.soak_limit is not None else self.limit
        outcome = ("inconclusive" if offset in self.inconclusive else "passed" if offset <= limit else "unstable")
        return {"id": f"{spec.phase}-{offset}", "outcome": outcome, "fault": None,
                "results": {"vram": {"workload": "vram", "work_rate": {"x": 100.0 + offset * .001}}}}


def run_memory(session, config, timeout=10):
    box = {}

    def target():
        try:
            box["result"] = vram.characterize_memory(session, config, "c", {"clock_ratio": 1.0},
                                                     progress=lambda *_a: None)
        except Exception as exc:  # noqa: BLE001
            box["error"] = exc

    thread = threading.Thread(target=target, daemon=True)
    thread.start()
    thread.join(timeout)
    if thread.is_alive():
        raise AssertionError("characterize_memory did not terminate")
    if "error" in box:
        raise box["error"]
    return box["result"]


class SearchBoundaryTests(unittest.TestCase):
    def test_empty_grid_is_rejected(self):
        for low, high, step in ((1, 14, 15), (30, 0, 15), (16, 29, 15)):
            with self.subTest(low=low, high=high), self.assertRaises(ValueError):
                search.Bracket(low, high, step)

    def test_vram_minimum_is_honoured(self):
        session = MemorySession(limit=450)
        result = run_memory(session, vram.VramConfig(max_mhz=600, min_mhz=300, step_mhz=50, soak_minutes=5))
        screened = [offset for phase, offset in session.probes if phase == "vram-screen"]
        self.assertTrue(screened)
        self.assertTrue(all(300 <= offset <= 600 for offset in screened), screened)
        self.assertEqual(result["screened_stable_mhz"], 450)
        self.assertEqual(result["baseline"]["offset_mhz"], 0)

    def test_zero_margin_failed_soak_terminates(self):
        session = MemorySession(limit=500, soak_limit=200)
        result = run_memory(session, vram.VramConfig(max_mhz=600, step_mhz=50, margin_mhz=0, soak_minutes=5))
        soaks = [offset for phase, offset in session.probes if phase == "vram-soak"]
        self.assertEqual(len(soaks), len(set(soaks)))
        self.assertEqual(result["heat_soaked_mhz"], 200)

    def test_invalid_vram_bounds_are_rejected(self):
        for kwargs in ({"max_mhz": 600, "min_mhz": 610}, {"max_mhz": 40, "min_mhz": 10, "step_mhz": 50}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                vram.VramConfig(**kwargs)


class SearchPropertyTests(unittest.TestCase):
    """Randomized properties over bounds, non-monotonic and noisy outcomes, and budgets."""

    def test_bracket_properties(self):
        rng = random.Random(20261205)
        for case in range(3000):
            step = rng.choice((5, 10, 15, 50))
            low, high = sorted(rng.randint(-400, 400) for _ in range(2))
            hint = rng.randint(-450, 450)
            grid = [v for v in range(-450, 451) if v % step == 0 and low <= v <= high]
            if not grid:
                with self.assertRaises(ValueError):
                    search.Bracket(low, high, step, hint)
                continue
            bracket = search.Bracket(low, high, step, hint)
            noise = rng.random() * .3
            threshold = rng.randint(-450, 450)
            seen = []
            while (value := bracket.next()) is not None:
                self.assertNotIn(value, seen, (case, seen))
                self.assertIn(value, grid, (case, low, high, step))
                seen.append(value)
                self.assertLessEqual(len(seen), len(grid), case)
                roll = rng.random()
                outcome = ("inconclusive" if roll < .02 else
                           ("fail" if value > threshold else "pass") if roll > noise else rng.choice(("pass", "fail")))
                bracket.record(value, outcome)
            if bracket.stable is not None and bracket.ceiling is not None:
                self.assertLess(bracket.stable, bracket.ceiling)

    def test_vram_characterization_properties(self):
        rng = random.Random(7)
        for _case in range(300):
            step = rng.choice((10, 25, 50))
            low = rng.randrange(0, 400, step)
            high = low + rng.randrange(step, 600, step)
            margin = rng.choice((0, 10, 25, 50, 75))
            session = MemorySession(limit=rng.randint(-50, 900), soak_limit=rng.randint(-50, 900),
                                    inconclusive={rng.randrange(low, high + 1, step)} if rng.random() < .2 else ())
            config = vram.VramConfig(max_mhz=high, min_mhz=low, step_mhz=step, margin_mhz=margin, soak_minutes=5,
                                     max_trials=rng.randint(1, 40))
            try:
                result = run_memory(session, config, timeout=5)
            except ScanError as exc:
                self.assertIn("budget", str(exc))
                result = None
            self.assertLessEqual(len(session.probes), config.max_trials)
            self.assertEqual(len(session.probes), len(set(session.probes)))
            self.assertTrue(all(low <= offset <= high for _, offset in session.probes), session.probes)
            if result and result["heat_soaked_mhz"] is not None:
                self.assertGreaterEqual(result["heat_soaked_mhz"], low)

    def test_vf_characterization_properties(self):
        rng = random.Random(11)
        points = [VfPoint(i, 700 + i * 25, 1400 + i * 50, 1400 + i * 50, 0) for i in range(8)]
        for _case in range(200):
            limits = {p.index: rng.randint(-200, 200) for p in points}
            flaky = rng.random() * .2

            def trial(spec, limits=limits, flaky=flaky):
                ((index, offset),) = spec.points.items() if spec.points else ((spec.lock_point, 0),)
                probes.append((spec.phase, index, offset))
                ok = offset <= limits[index] and rng.random() >= flaky
                return {"id": f"{len(probes)}", "outcome": "passed" if ok else rng.choice(("unstable", "limit"))}

            probes = []
            config = vf.VfConfig(offset_min_mhz=-150, offset_max_mhz=150, max_trials=rng.randint(1, 120))
            vf.characterize(SimpleNamespace(trial=trial), points, config, "c", progress=lambda *_a: None)
            self.assertLessEqual(len(probes), config.max_trials)
            self.assertEqual(len(probes), len(set(probes)))
            self.assertTrue(all(-150 <= offset <= 150 and offset % 15 == 0 for _, _, offset in probes))


# --------------------------------------------------------------------------------------------
# P2: packaging and provenance
# --------------------------------------------------------------------------------------------
class PackagingTests(unittest.TestCase):
    def folder(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        return Path(temp.name)

    def manifest(self, files):
        folder = self.folder()
        for name in files:
            (folder / name).write_bytes(name.encode())
        return folder

    def test_empty_or_partial_manifest_is_rejected(self):
        folder = self.manifest(("nvoc-cli.exe", "cli-stressor-cuda-rs.exe"))
        hashes = {name: native.sha256(folder / name) for name in ("nvoc-cli.exe", "cli-stressor-cuda-rs.exe")}
        manifest = json.loads(json.dumps({"interface": INTERFACE, "upstream_commit": UPSTREAM}))
        for files, ok in (({}, False), ({"nvoc-cli.exe": hashes["nvoc-cli.exe"]}, False),
                          ({**hashes, "extra.dll": "abc"}, False), ({**hashes, "../x": "0" * 64}, False),
                          (hashes, True)):
            with self.subTest(files=list(files)):
                (folder / "manifest.json").write_text(json.dumps({**manifest, "files": files}))
                self.assertEqual(native.verify_manifest(folder)["ok"], ok, native.verify_manifest(folder))

    def test_fractional_voltage_profile_names_are_preserved(self):
        folder = self.folder()
        points = curve(6, 750, 50)
        profile = profile_for(points, name="cap-862.5mV")
        path = profiles.write_profile(profile, folder)
        self.assertEqual(path.name, "cap-862.5mV.json")
        self.assertTrue((folder / "cap-862.5mV.nvoc.csv").is_file())
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["cap-862.5mV.json", "cap-862.5mV.nvoc.csv"])

    def test_bundle_includes_validation_docs_and_installer(self):
        listing = (ROOT / "packaging" / "bundle-files.txt").read_text().split()
        for required in ("docs/windows-validation.md", "docs/architecture.md", "scripts/install.ps1", "README.md"):
            self.assertIn(required, listing)
            self.assertTrue((ROOT / required).is_file(), required)
        build = (ROOT / "packaging" / "build-windows.ps1").read_text()
        self.assertIn("packaging/bundle-files.txt", build)
        self.assertIn("packaging/licenses", build)
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text()
        self.assertIn("packaging/build-windows.ps1", workflow)
        self.assertIn("self-test", workflow)
        self.assertIn("OC_OPTIMIZE_FROZEN_HOST", workflow)

    def test_version_is_current(self):
        self.assertEqual(oc_optimize.__version__, "0.2.0-alpha.1")


if __name__ == "__main__":
    unittest.main()
