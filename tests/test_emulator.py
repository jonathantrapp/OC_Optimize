"""End-to-end hardware paths against the test-only GPU emulator.

The emulator replaces only the two native executables. Everything else is the
production code path: subprocess invocation, JSON envelopes, journaling,
readback verification, the spawned watchdog process, rollback and recovery.
The silicon model is synthetic; nothing here is a hardware measurement.
"""

import json
import os
import sqlite3
import time
import unittest
from contextlib import closing
from argparse import Namespace
from unittest.mock import patch

from emulator_support import GPU, MEMTEST, NVOC, PREFIX, STRESSOR, Emulator, FakeEvents, gpu

from oc_optimize import campaigns, hwreport, profiles
from oc_optimize.hardware import HardwareSession, TrialSpec, journal, recover
from oc_optimize.hwwatchdog import HardwareWatchdog
from oc_optimize.model import ScanError
from oc_optimize.nvoc import Authorization, Nvoc
from oc_optimize.profiles import build_curve
from oc_optimize.safety import ControlFailure, Envelope
from oc_optimize.store import Journal, connect

AUTH = Authorization(core_min_mhz=-60, core_max_mhz=250, memory_min_mhz=0, memory_max_mhz=1200,
                     point_min_mhz=-60, point_max_mhz=150, max_lock_mv=1000)


class EmulatorCase(unittest.TestCase):
    def setUp(self):
        self.emu = Emulator()
        self.addCleanup(self.emu.close)

    def session(self, references=("cuda",)):
        driver = Nvoc(NVOC, GPU, supervised=True, authorization=AUTH, prefix=PREFIX)
        context = journal(self.emu.db)
        db = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        session = HardwareSession(db, driver, STRESSOR, envelope=Envelope(), events=FakeEvents(self.emu.state),
                                  stressor_prefix=PREFIX, sleep=lambda _s: None, progress=lambda *_a: None)
        session.cooldown_s = 0
        session.establish(reference_workloads=references, seconds=10)
        return session

    def assert_stock(self):
        state = self.emu.read()
        self.assertEqual(state["offsets"], {"core": 0, "memory": 0})
        self.assertEqual(state["points"], {})
        self.assertIsNone(state["lock"])
        self.assertEqual(state["power_limit_w"], 220.0)
        self.assertEqual(state["boost"], 0)

    def states(self, session):
        return [row[0] for row in session.db.execute("SELECT state FROM hardware_trial ORDER BY rowid")]


class TrialFaultTests(EmulatorCase):
    def test_stable_candidate_passes_and_rolls_back(self):
        session = self.session()
        record = session.trial(TrialSpec("trial", "pstate", ("cuda",), 10, core_mhz=30))
        self.assertEqual(record["outcome"], "passed")
        self.assertEqual(record["readback"]["offsets"], {"core": 30, "memory": 0})
        self.assertIn("rollback_verified_at", record)
        self.assertTrue(all(s["voltage_mv"] and s["clock_mhz"] for s in record["samples"]))
        self.assert_stock()

    def test_coupled_core_offset_is_read_back_and_rolled_back(self):
        session = self.session(references=())
        record = session.trial(TrialSpec("trial", "core", ("idle@3",), 3, core_mhz=-30))
        self.assertEqual(record["outcome"], "passed")
        self.assertEqual(record["readback"]["offsets"], {"core": -30, "memory": 0})
        self.assertEqual(record["readback"]["curve_core_mhz"], -30)
        self.assertEqual(set(record["readback"]["points"].values()), {-30})
        self.assertIn("rollback_verified_at", record)
        self.assert_stock()
        point = session.baseline.curve[0]["index"]
        with self.assertRaisesRegex(ValueError, "one delta table"):
            TrialSpec("trial", "combined", ("idle@3",), 3, core_mhz=-30, points={point: 15})

    def test_driver_reset_during_an_idle_hold_stops_it_at_once(self):
        # 2026-12-07: a game TDR during a 30-minute benchmark hold left the
        # candidate applied; the reset must end the hold within one check.
        session = self.session(references=())
        sleeps = []

        def sleep(_seconds):
            sleeps.append(_seconds)
            if len(sleeps) == 1:
                with gpu.State(self.emu.state) as data:
                    data["events"] += 1

        session.sleep = sleep
        with patch("oc_optimize.hardware.DRIVER_EVENT_INTERVAL_S", 0):
            started = time.monotonic()
            record = session.trial(TrialSpec("trial", "core", ("idle@30",), 30, core_mhz=-30))
        self.assertEqual(record["outcome"], "driver_reset")
        self.assertIn("display-driver reset", record["fault"])
        self.assertLess(time.monotonic() - started, 15)
        self.assertLessEqual(len([s for s in record["samples"] if s.get("workload") == "idle"]), 3)
        self.assert_stock()

    def test_unstable_candidate_is_rejected_then_clean_baseline_is_verified(self):
        session = self.session()
        record = session.trial(TrialSpec("trial", "pstate", ("cuda",), 10, core_mhz=150))
        self.assertEqual((record["outcome"], self.states(session)[-1]), ("unstable", "rejected"))
        self.assertGreaterEqual(record["baseline_after"]["ratio"], .97)
        self.assert_stock()
        self.assertEqual(session.trial(TrialSpec("trial", "pstate", ("cuda",), 10, core_mhz=15))["outcome"], "passed")

    def test_driver_reset_is_recoverable_only_after_a_clean_baseline(self):
        session = self.session()
        self.emu.update(faults={"reset_on_unstable": True})
        record = session.trial(TrialSpec("trial", "pstate", ("cuda",), 10, core_mhz=150))
        self.assertEqual(record["outcome"], "driver_reset")
        self.assertIn("baseline_after", record)
        self.assertEqual(self.emu.read()["events"], 1)
        self.assert_stock()
        self.assertEqual(session.trial(TrialSpec("trial", "pstate", ("cuda",), 10, core_mhz=15))["outcome"], "passed")

    def test_thermal_limit_is_inconclusive_and_rolled_back(self):
        session = self.session()
        self.emu.update(faults={"overheat": True})
        record = session.trial(TrialSpec("trial", "pstate", ("cuda",), 10, core_mhz=30))
        self.assertEqual((record["outcome"], self.states(session)[-1]), ("limit", "inconclusive"))
        self.assertIn("78", record["fault"])
        self.assert_stock()

    def test_power_limit_change_under_load_stops_the_campaign(self):
        session = self.session()
        self.emu.update(faults={"load_power_limit_w": 240.0})
        with self.assertRaisesRegex(ControlFailure, "power limit 240.0 W"):
            session.trial(TrialSpec("trial", "pstate", ("cuda",), 10, core_mhz=30))
        self.assertEqual(self.states(session)[-1], "aborted")
        self.assert_stock()

    def test_invalid_telemetry_under_load_stops_the_campaign(self):
        cases = (({"missing_voltage": "load"}, "voltage_mv is missing"),
                 ({"load_voltage_mv": 1200}, "1100 mV ceiling"),
                 ({"missing_clock": "load"}, "clock_mhz is missing"))
        session = self.session()
        for faults, message in cases:
            with self.subTest(faults=faults):
                self.emu.update(faults=faults)
                with self.assertRaisesRegex(ControlFailure, message):
                    session.trial(TrialSpec("trial", "pstate", ("cuda",), 10, core_mhz=30))
                record = json.loads(session.db.execute(
                    "SELECT record FROM hardware_trial ORDER BY rowid DESC").fetchone()[0])
                self.assertEqual((record["state"], record["outcome"]), ("aborted", "control_failure"))
                self.assertIn("rollback_verified_at", record)
                self.assert_stock()
                self.emu.update(faults={key: None for key in faults})

    def test_invalid_idle_telemetry_refuses_to_start(self):
        session = self.session()
        for faults in ({"missing_voltage": True}, {"voltage_mv": 1200}, {"missing_clock": True}):
            with self.subTest(faults=faults):
                self.emu.update(faults=faults)
                calls = len(self.states(session))
                with self.assertRaisesRegex(ControlFailure, "Invalid telemetry"):
                    session.trial(TrialSpec("trial", "pstate", ("cuda",), 10, core_mhz=30))
                self.assertEqual(len(self.states(session)), calls)  # nothing was written
                self.assert_stock()
                self.emu.update(faults={key: None for key in faults})

    def test_acknowledged_write_that_does_not_apply_is_a_control_failure(self):
        session = self.session()
        self.emu.update(faults={"ignore_writes": True})
        with self.assertRaisesRegex(ControlFailure, "readback is stock"):
            session.trial(TrialSpec("trial", "pstate", ("cuda",), 10, core_mhz=30))
        self.assertEqual(self.states(session)[-1], "aborted")

    def test_curve_that_does_not_reset_leaves_a_pending_trial(self):
        session = self.session()
        point = next(p for p in session.driver.curve() if p.voltage_mv == 800.0).index
        self.emu.update(faults={"stuck_curve": True})
        with self.assertRaisesRegex(ControlFailure, "hardware-recover"):
            session.trial(TrialSpec("vf", "vf", ("cuda",), 10, points={point: 30}, lock_point=point))
        self.assertTrue(session.pending())
        self.assertEqual(self.emu.read()["points"], {str(point): 30})
        with self.assertRaises(ControlFailure):
            recover(session.db, session.driver)
        self.emu.update(faults={"stuck_curve": False})
        recover(session.db, session.driver)
        self.assert_stock()

    def test_locked_voltage_bin_is_measured(self):
        session = self.session()
        point = next(p for p in session.driver.curve() if p.voltage_mv == 900.0)
        record = session.trial(TrialSpec(
            "vf-screen", "vf", ("vulkan",), 10, points={point.index: 60}, lock_point=point.index,
            expect={"voltage_mv": point.voltage_mv, "frequency_mhz": point.default_mhz + 60}))
        self.assertEqual(record["outcome"], "passed")
        summary = record["operating"]["vulkan"]
        self.assertEqual(summary["median_voltage_mv"], 900.0)
        self.assertEqual(record["readback"]["lock_mv"], 900.0)
        self.assert_stock()

    def test_lock_above_authorization_is_refused_before_any_write(self):
        session = self.session()
        point = next(p for p in session.driver.curve() if p.voltage_mv == 1050.0).index
        calls = self.emu.read()["calls"]
        with self.assertRaisesRegex(ControlFailure, "exceeds"):
            session.trial(TrialSpec("vf", "vf", ("cuda",), 10, lock_point=point))
        self.assertEqual(self.states(session)[-1], "aborted")
        self.assertGreater(self.emu.read()["calls"], calls)
        self.assert_stock()

    def test_wedged_nvapi_call_is_a_control_failure(self):
        session = self.session()
        self.emu.update(faults={"hang_command": "get-uuid"})
        with patch("oc_optimize.nvoc.COMMAND_TIMEOUT_S", 1), self.assertRaisesRegex(ControlFailure, "timed out|timeout"):
            session.driver.read("get-uuid")


class WatchdogProcessTests(EmulatorCase):
    def test_watchdog_rolls_back_when_the_controller_stops_heartbeating(self):
        driver = Nvoc(NVOC, GPU, supervised=True, authorization=AUTH, prefix=PREFIX)
        dog = HardwareWatchdog(driver, self.emu.db, Envelope(), 220.0, interval_s=.2, heartbeat_timeout_s=1.5)
        self.addCleanup(dog.close)
        with journal(self.emu.db):
            pass
        driver.set_offset("core", 45)
        dog.arm("t-heartbeat", None, time.monotonic() + 60)
        deadline = time.monotonic() + 20
        while self.emu.read()["offsets"]["core"] and time.monotonic() < deadline:
            time.sleep(.2)
        self.assert_stock()
        while dog.poll() is None and time.monotonic() < deadline:
            time.sleep(.1)
        self.assertTrue(dog.poll()["verified"])
        self.assertIn("heartbeat", dog.poll()["reason"])
        with closing(sqlite3.connect(self.emu.db)) as db:
            events = db.execute("SELECT source, detail FROM hardware_event").fetchall()
        self.assertTrue(any(source == "watchdog" and "heartbeat" in detail for source, detail in events))

    def test_watchdog_rolls_back_when_the_controller_dies(self):
        driver = Nvoc(NVOC, GPU, supervised=True, authorization=AUTH, prefix=PREFIX)
        dog = HardwareWatchdog(driver, self.emu.db, Envelope(), 220.0, interval_s=.2, heartbeat_timeout_s=60)
        with journal(self.emu.db):
            pass
        driver.set_offset("memory", 200)
        dog.arm("t-lost", None, time.monotonic() + 60)
        dog.pipe.close()  # what the watchdog sees when the controller process is killed
        dog.process.join(20)
        self.assertFalse(dog.process.is_alive())
        self.assert_stock()

    def test_watchdog_trips_on_invalid_telemetry(self):
        driver = Nvoc(NVOC, GPU, supervised=True, authorization=AUTH, prefix=PREFIX)
        dog = HardwareWatchdog(driver, self.emu.db, Envelope(), 220.0, interval_s=.2)
        self.addCleanup(dog.close)
        with journal(self.emu.db):
            pass
        driver.set_offset("core", 30)
        dog.arm("t-telemetry", None, time.monotonic() + 60)
        self.emu.update(faults={"voltage_mv": 1200})
        deadline = time.monotonic() + 20
        while dog.poll() is None and time.monotonic() < deadline:
            dog.heartbeat()
            time.sleep(.1)
        self.assertEqual(dog.poll()["kind"], "control")
        self.assertIn("1100 mV", dog.poll()["reason"])
        self.assertEqual(self.emu.read()["offsets"]["core"], 0)


class CampaignTests(EmulatorCase):
    def vf_args(self, **values):
        base = dict(min_mv=700, max_mv_scan=None, voltage_points=2, voltages=[800, 900], offset_min_mhz=-60,
                    offset_max_mhz=150, screen_seconds=10, confirm_seconds=10, max_trials=60, resume=None,
                    margin_mhz=30, out=self.emu.path / "vf.json", _no_watchdog=True)
        base.update(values)
        return self.emu.args(**base)

    def test_experimental_writes_are_disabled_until_the_gate_passes(self):
        with self.assertRaisesRegex(ScanError, "disabled until hardware-integration-test passes"):
            campaigns.vf_scan(self.vf_args())
        self.assertEqual(self.emu.read()["offsets"], {"core": 0, "memory": 0})

    def test_supervision_and_windows_are_required(self):
        with self.assertRaisesRegex(ValueError, "--supervised"):
            campaigns.vf_scan(self.vf_args(supervised=False))
        args = self.vf_args()
        del args._platform_ok
        with patch("oc_optimize.nvoc.platform.system", return_value="Linux"), self.assertRaises(ScanError):
            campaigns.vf_scan(args)

    def test_the_top_bin_can_sit_on_a_fractional_voltage(self):
        """Regression: the RTX 3070's stock peak is 1081.25 mV. The ceiling was cut
        to 1081 mV, so the scan refused its own last bin and never wrote a result."""
        curve = [[i, 806.25 if mv == 810 else mv, mhz] for i, mv, mhz in self.emu.read()["curve"]]
        self.emu.update(curve=curve)
        campaigns.integration_test(self.emu.args(out=self.emu.path / "gate.json"))
        campaigns.vf_scan(self.vf_args(max_mv_scan=806.25, voltages=[806.25], offset_min_mhz=0, offset_max_mhz=15))
        vf = json.loads((self.emu.path / "vf.json").read_text())
        self.assertEqual([b["voltage_mv"] for b in vf["bins"]], [806.25])
        self.assertEqual(vf["bins"][0]["confirmed_offset_mhz"], 15)
        self.assert_stock()

    def test_gate_vf_vram_and_profile_validation(self):
        """The whole supervised pipeline, in order, on synthetic silicon."""
        self.emu.update(coupled_core_curve=True)
        campaigns.integration_test(self.emu.args(out=self.emu.path / "gate.json"))
        gate = json.loads((self.emu.path / "gate.json").read_text())
        self.assertTrue(gate["passed"], gate["steps"])
        self.assertEqual({s["name"] for s in gate["steps"] if not s["ok"]}, set())
        core_step = next(s for s in gate["steps"] if s["name"] == "P0 core offset round trip")
        self.assertEqual(core_step["detail"]["readback"]["curve_core_mhz"], -30)
        self.assertAlmostEqual(gate["memory_calibration"]["clock_ratio"], 1.0, places=2)
        self.assert_stock()

        with self.assertRaisesRegex(ScanError, "exceeds the measured stock loaded peak"):
            campaigns.vf_scan(self.vf_args(max_mv_scan=1100))
        campaigns.vf_scan(self.vf_args())
        vf = json.loads((self.emu.path / "vf.json").read_text())
        bins = {b["voltage_mv"]: b for b in vf["bins"]}
        # Synthetic truth: 105 MHz at 800 mV, 120 MHz at 900 mV, on a 15 MHz grid.
        self.assertEqual(bins[800.0]["confirmed_offset_mhz"], 105)
        self.assertEqual(bins[900.0]["confirmed_offset_mhz"], 120)
        self.assertTrue(all(b["coverage"] == "bracketed" for b in bins.values()))
        self.assertTrue(vf["profiles"])
        self.assertTrue(all(p["tier"] == "extended" and p["applicable_at_startup"] is False for p in vf["profiles"]))
        self.assert_stock()

        campaigns.vram_scan(self.emu.args(
            memory_max_mhz=1200, memory_min_mhz=0, memory_step_mhz=50, screen_seconds=40, soak_minutes=5,
            regression_pct=1.5, margin_mhz=50, max_trials=40, resume=None, out=self.emu.path / "vram.json",
            # .03: a 40 s screen must span several 0.5 s telemetry samples. At .01 (0.4 s) a screen
            # yields ~4 samples, so the one trailing P8 sample memtest_vulkan leaves while it writes its
            # verdict drops P0 coverage to 75 %, under the 80 % the backend requires.
            memtest_vulkan=MEMTEST, _memtest_prefix=PREFIX, _time_scale=.03, _no_watchdog=True))
        vram = json.loads((self.emu.path / "vram.json").read_text())
        # Synthetic truth: errors above 900, error-correction slowdown above 750.
        self.assertLessEqual(vram["screened_stable_mhz"], 900)
        self.assertGreaterEqual(vram["screened_stable_mhz"], 750)
        self.assertTrue(any(p["outcome"] == "throughput_regression" for p in vram["probes"]))
        self.assertIsNotNone(vram["heat_soaked_mhz"])
        self.assert_stock()

        profile = self.emu.path / "profiles" / (vf["profiles"][0]["name"] + ".json")
        self.assertTrue(profile.with_suffix(".nvoc.csv").is_file())
        os.environ["FAKE_TIME_SCALE"] = ".01"
        # daily-candidate needs the full-length plan (>= 60 s per workload, >= 10 min soak).
        # Two load-drop cycles: test_hardware checks the full count, and each launches real processes here.
        with patch.object(profiles, "LOAD_DROP_CYCLES", 2):
            campaigns.validate(self.emu.args(profile=profile, seconds=60, soak_minutes=10, _no_watchdog=True))
        validated = json.loads(profile.read_text())
        self.assertEqual(validated["tier"], "daily-candidate")
        self.assertEqual(validated["validation"][-1]["outcome"], "passed")
        self.assert_stock()

        report = self.emu.path / "report"
        data = hwreport.command(Namespace(db=self.emu.db, out=report))
        self.assertTrue(data["gate"]["passed"])
        self.assertEqual({r["voltage_mv"] for r in data["vf"]["curve"] if r["coverage"]}, {800.0, 900.0})
        self.assertIn("daily-candidate", {p["tier"] for p in data["profiles"]})
        # Emulator evidence is labelled EMULATED, never HARDWARE_MEASURED.
        self.assertTrue(all(t["mode"] == "EMULATED" for t in data["trials"]))
        for name in ("characterization.md", "vf-curve.csv", "vf-curve.svg", "vram-probes.csv", "trials.csv"):
            self.assertTrue((report / name).is_file(), name)
        with connect(self.emu.db, readonly=True) as db:
            self.assertEqual(len(Journal(db).hardware_trials()), 30)

    def test_profile_that_exceeds_the_silicon_stays_extended(self):
        campaigns.integration_test(self.emu.args(out=self.emu.path / "gate.json"))
        curve = Nvoc(NVOC, GPU, prefix=PREFIX).curve()
        recommendations = [{"index": p.index, "voltage_mv": p.voltage_mv, "default_mhz": p.default_mhz,
                            "offset_mhz": 150, "source": "test"} for p in curve]
        # Flattened at 900 mV, but 150 MHz above the 120 MHz synthetic headroom.
        rows = build_curve(curve, recommendations, 900.0, 0)
        cap_mhz = max(row["target_mhz"] for row in rows)
        profile = {"name": "too-fast", "tier": "extended", "uuid": GPU, "campaign": "test", "mode": "EMULATED",
                   "cap_mv": 900.0, "cap_mhz": cap_mhz, "margin_mhz": 0, "memory_offset_mhz": 0, "points": rows,
                   "applicable_at_startup": False, "validation": []}
        path = self.emu.path / "too-fast.json"
        path.write_text(json.dumps(profile))
        campaigns.validate(self.emu.args(profile=path, seconds=10, soak_minutes=1, _no_watchdog=True))
        result = json.loads(path.read_text())
        self.assertEqual(result["tier"], "extended", result["validation"])
        self.assertIn(result["validation"][-1]["outcome"], ("unstable", "driver_reset"), result["validation"])
        self.assert_stock()

    def curve_top_profile(self, name):
        """A flat 900 mV curve at +90 MHz, written as an ``extended`` profile."""
        curve = Nvoc(NVOC, GPU, prefix=PREFIX).curve()
        rows = build_curve(curve, [{"index": p.index, "voltage_mv": p.voltage_mv, "default_mhz": p.default_mhz,
                                    "offset_mhz": 90, "source": "test"} for p in curve], 900.0, 0)
        path = self.emu.path / f"{name}.json"
        path.write_text(json.dumps({
            "name": name, "tier": "extended", "uuid": GPU, "campaign": "test", "mode": "EMULATED",
            "cap_mv": 900.0, "cap_mhz": max(row["target_mhz"] for row in rows), "margin_mhz": 0,
            "memory_offset_mhz": 0, "points": rows, "applicable_at_startup": False, "validation": []}))
        return path

    def test_curve_unstable_only_at_its_top_fails_when_the_load_drops(self):
        # Observed on a real card (2026-12-07): heavy load is power limited to a low voltage and passes; the
        # hang comes when the load drops and the clock jumps to the top of the curve.
        campaigns.integration_test(self.emu.args(out=self.emu.path / "gate.json"))
        path = self.curve_top_profile("weak-top")
        self.emu.update(headroom=[[700, 200], [850, 200], [900, 60], [1100, 60]], heavy_load_mv=800.0,
                        faults={"reset_on_unstable": True})
        campaigns.validate(self.emu.args(profile=path, seconds=10, soak_minutes=1, _no_watchdog=True))
        entry = json.loads(path.read_text())["validation"][-1]
        self.assertEqual(entry["outcome"], "driver_reset", entry)
        with connect(self.emu.db, readonly=True) as db:
            row = db.execute("SELECT record FROM hardware_trial WHERE id=?", (entry["trial"],)).fetchone()
        samples = json.loads(row["record"])["samples"]
        self.assertEqual(samples[-1]["workload"], "light")
        self.assert_stock()

    def test_supervised_single_trial_runs_with_the_watchdog_process(self):
        campaigns.integration_test(self.emu.args(out=self.emu.path / "gate.json"))
        campaigns.single_trial(self.emu.args(domain="core", offset_mhz=30, seconds=10, workloads=["cuda", "mixed@10"],
                                             out=self.emu.path / "trial.json"))
        record = json.loads((self.emu.path / "trial.json").read_text())
        self.assertEqual(record["outcome"], "passed")
        self.assertEqual(set(record["results"]), {"cuda", "mixed"})
        self.assert_stock()


if __name__ == "__main__":
    unittest.main()
