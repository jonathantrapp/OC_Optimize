"""Desktop GUI: services, safety wiring and an offscreen smoke test.

Skipped when PySide6 is not installed (the backend suite stays
standard-library only). The job tests run the real backend through the GUI's
job host against the emulator: they check that the GUI cannot start a write
without supervision, that a read-only GPU blocks writes, and that a GUI stop
request ends a scan with verified stock and no pending trial.
"""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path

try:
    import PySide6  # noqa: F401
    HAVE_QT = True
except ImportError:
    HAVE_QT = False

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
ROOT = Path(__file__).resolve().parents[1]
SCALE_ENV = "OC_OPTIMIZE_EMULATOR_TIME_SCALE"


def _app():
    from PySide6.QtWidgets import QApplication

    from oc_optimize_gui import theme

    app = QApplication.instance() or QApplication([])
    theme.apply(app)
    return app

    def test_an_unfinished_gate_is_not_reported_as_failed(self):
        from oc_optimize.hardware import journal
        from oc_optimize_gui.services.journal import JournalReader

        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "j.sqlite3"
            with journal(db) as connection:
                for created, passed, record in (
                        ("2026-12-07T10:00:00+00:00", 0, {"id": "running", "mode": "EMULATED"}),
                        ("2026-12-06T10:00:00+00:00", 0, {"id": "failed", "finished": "2026-12-06T10:01:00+00:00"}),
                        ("2026-12-05T10:00:00+00:00", 1, {"id": "passed", "finished": "2026-12-05T10:01:00+00:00"})):
                    connection.execute("INSERT INTO hardware_gate (gpu, created, passed, record) VALUES (?,?,?,?)",
                                       ("gpu-x", created, passed, json.dumps(record)))
                connection.commit()
            gates = {g["id"]: (g["passed"], g["finished"]) for g in JournalReader(db).gates()}
        self.assertEqual(gates, {"running": (False, False), "failed": (False, True), "passed": (True, True)})


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class ProvenanceAndDeviceTests(unittest.TestCase):
    def test_repeated_workload_cycles_are_collapsed(self):
        from oc_optimize_gui.widgets.delegates import workload_text

        self.assertEqual(workload_text(["cuda@180", *["mixed@10", "light@20", "idle@5"] * 20, "mixed@1200"]),
                         "cuda 3 min, 20 × (mixed 10 s, light 20 s, Idle 5 s), mixed 20 min")
        self.assertEqual(workload_text(["cuda@60", "mixed@60"]), "cuda 60 s, mixed 60 s")

    def test_provenance_never_upgrades_unknown_modes(self):
        from oc_optimize_gui.provenance import Provenance, from_mode, from_record

        self.assertIs(from_mode("HARDWARE_MEASURED"), Provenance.MEASURED)
        self.assertIs(from_mode("EMULATED"), Provenance.EMULATED)
        self.assertIs(from_mode("whatever"), Provenance.SIMULATED)
        self.assertIs(from_record("HARDWARE_MEASURED", passed=True), Provenance.VALIDATED)
        self.assertIs(from_record("EMULATED", passed=True), Provenance.EMULATED)
        self.assertIs(from_record("HARDWARE_MEASURED", passed="yes"), Provenance.MEASURED)

    def test_simulated_device_stays_inside_its_power_limit_and_curve(self):
        from oc_optimize_gui.services.device import SimulatedDevice

        t = [0.0]
        device = SimulatedDevice(scenario="benchmark", clock=lambda: t[0])
        top = max(p.frequency_mhz for p in device.curve() if p.voltage_mv <= 1075)
        for _ in range(400):
            t[0] += .5
            s = device.sample()
            self.assertLessEqual(s.power_w, 220.4)
            self.assertLessEqual(s.target_mhz, top)
            self.assertLessEqual(s.voltage_mv, 1075)
        self.assertIn("power", s.limits)
        self.assertGreater(s.core_c, 60)
        device.set_scenario("idle")
        t[0] += .5
        self.assertEqual(device.sample().pstate, "P8")
        with self.assertRaises(ValueError):
            device.set_scenario("nope")

    def test_limit_reasons_accept_the_cli_dict_and_bare_bits(self):
        from oc_optimize_gui.services.device import limit_reasons, sample_from_status

        self.assertEqual(limit_reasons({"bits": 3}), ("thermal", "power"))
        self.assertEqual(limit_reasons(16), ("power-supply",))
        for junk in (None, {}, {"bits": "8"}, True, "2"):
            self.assertEqual(limit_reasons(junk), ())
        s = sample_from_status({"clock_mhz": 1900.0, "power_draw_w": 210.0, "performance_decrease": {"bits": 2}}, 3.0)
        self.assertEqual((s.t, s.clock_mhz, s.power_w, s.limits), (3.0, 1900.0, 210.0, ("power",)))

    def test_profiles_match_only_the_stock_table_they_were_made_on(self):
        from pathlib import Path as P

        from oc_optimize_gui.services.device import load_stock_curve
        from oc_optimize_gui.services.profiles import ProfileEntry, fits_curve

        stock = [(p.voltage_mv, p.frequency_mhz) for p in load_stock_curve()]

        def entry(shift_low, shift_all=0):
            return ProfileEntry(P("x.json"), {"points": [
                {"voltage_mv": mv, "default_mhz": f + shift_all + (shift_low if mv < 600 else 0), "target_mhz": f}
                for mv, f in stock]})

        self.assertTrue(fits_curve(entry(0), stock))
        self.assertTrue(fits_curve(entry(-75), stock))  # hot capture: low bins drop, median unchanged
        self.assertFalse(fits_curve(entry(0, shift_all=-300), stock))  # another board
        self.assertFalse(fits_curve(entry(0), [(mv + 3, f) for mv, f in stock]))  # different voltage grid
        self.assertFalse(fits_curve(ProfileEntry(P("y.json"), {}), stock))

    def test_presets_classify_other_boards_read_only(self):
        from oc_optimize_gui.services.device import PRESETS, SimulatedDevice

        levels = {key: SimulatedDevice(preset=key).capability.level for key in PRESETS}
        self.assertEqual(levels.pop("rtx3070-fe"), "validated")
        self.assertEqual(set(levels.values()), {"read-only"})

    @unittest.skipUnless(os.name == "nt", "Windows memory counters")
    def test_resource_meter_does_not_grow_memory(self):
        # 2026-12-08 soak: private memory grew ~10 MB/hour. _rss_mb defined a
        # new ctypes Structure and POINTER type on every status-bar update, and
        # ctypes caches pointer types forever.
        import ctypes

        from oc_optimize_gui.main_window import _rss_mb

        self.assertGreater(_rss_mb(), 1)
        before = len(ctypes._pointer_type_cache)
        for _ in range(200):
            _rss_mb()
        self.assertEqual(len(ctypes._pointer_type_cache), before)


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class JournalReaderTests(unittest.TestCase):
    def test_documentation_renders_never_load_the_installed_apps_data(self):
        from unittest.mock import patch

        from oc_optimize_gui import __main__ as gui_main
        from oc_optimize_gui import session as session_module

        with tempfile.TemporaryDirectory() as folder:
            installed = Path(folder) / "installed"
            (installed / "local" / "profiles").mkdir(parents=True)
            (installed / "local" / "windows.sqlite3").write_bytes(b"")
            work = Path(folder) / "work"
            with patch.object(session_module, "INSTALLED", installed), \
                    patch.object(session_module, "Session", lambda device, **kw: kw):
                normal = gui_main.build_session(gui_main.parse(["--work", str(work)])[0])
                render = gui_main.build_session(gui_main.parse(["--work", str(work), "--render", folder])[0])
        self.assertIn("Installed app journal (read-only)", normal["journals"])
        self.assertEqual(list(render["journals"]), ["Emulated session journal"])
        self.assertTrue(all(str(p).startswith(str(work)) for p in render["profile_dirs"]))

    def test_reader_summarizes_without_parsing_samples_and_is_read_only(self):
        from oc_optimize.hardware import journal
        from oc_optimize_gui.provenance import Provenance
        from oc_optimize_gui.services.journal import JournalReader

        with tempfile.TemporaryDirectory() as folder:
            db = Path(folder) / "j.sqlite3"
            record = {"id": "t1", "created": "2026-12-07T10:00:00+00:00", "kind": "vf-point", "phase": "vf-screen",
                      "outcome": "passed", "mode": "HARDWARE_MEASURED", "duration_s": 30, "note": "875 mV bin",
                      "knobs": {"core_mhz": 0, "lock_point": 68, "memory_mhz": 0, "points": {"68": 15}},
                      "workloads": ["cuda"], "samples": [{"t": 0.5, "clock_mhz": 1700.0}]}
            with journal(db) as connection:
                connection.execute("INSERT INTO hardware_trial (id, gpu, state, record) VALUES (?,?,?,?)",
                                   ("t1", "gpu-x", "completed", json.dumps(record)))
                connection.commit()
            reader = JournalReader(db)
            rows = reader.trials()
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].knob_text(), "lock pt 68, 1 pts +15")
            self.assertIs(rows[0].provenance, Provenance.MEASURED)
            self.assertEqual(reader.trial("t1")["samples"][0]["clock_mhz"], 1700.0)
            self.assertEqual(reader.pending(), [])
            with self.assertRaises(sqlite3.OperationalError):
                with reader._connect() as c:
                    c.execute("DELETE FROM hardware_trial")


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class SafetyWiringTests(unittest.TestCase):
    def setUp(self):
        self.app = _app()
        self.folder = tempfile.TemporaryDirectory()
        self.work = Path(self.folder.name)

    def tearDown(self):
        self.folder.cleanup()

    def session(self, preset="rtx3070-fe"):
        from oc_optimize_gui.session import simulated_session

        s = simulated_session(preset, work=self.work)
        self.addCleanup(s.close)
        return s

    def test_write_specs_need_supervision_and_hardware_specs_cannot_use_the_emulator(self):
        from oc_optimize_gui.provenance import Provenance
        from oc_optimize_gui.services.commands import Commands, VfParams
        from oc_optimize_gui.services.jobs import JobSpec

        s = self.session()
        spec = Commands(s).vf_scan(VfParams())
        self.assertEqual(spec.argv[:3], ["--db", str(s.job_journal()), "hardware-vf-scan"])
        self.assertIs(spec.provenance, Provenance.EMULATED)
        with self.assertRaisesRegex(ValueError, "supervision"):
            spec.validate()
        spec.supervise()
        spec.validate()
        bad = JobSpec("x", "hardware-trial", ["--supervised"], Provenance.MEASURED, emulated_dir=self.work)
        with self.assertRaisesRegex(ValueError, "cannot use the emulator"):
            bad.validate()

    def test_read_only_gpu_blocks_every_write_before_any_dialog(self):
        from unittest import mock

        from oc_optimize_gui.services.commands import Commands
        from oc_optimize_gui.widgets import jobs

        s = self.session("rtx4070")
        self.assertFalse(s.writes_allowed)
        self.assertIn("read-only", s.write_block_reason())
        with mock.patch("PySide6.QtWidgets.QMessageBox.warning") as warning, \
                mock.patch.object(jobs, "ConfirmJob") as dialog:
            self.assertFalse(jobs.confirm_and_run(None, s, Commands(s).gate()))
            warning.assert_called_once()
            dialog.assert_not_called()
        self.assertFalse(s.runner.running)

    def test_main_window_renders_every_page_offscreen(self):
        from oc_optimize_gui.main_window import PAGES, MainWindow

        for preset in ("rtx3070-fe", "rtx4070"):
            s = self.session(preset)
            t = [0.0]
            s.device.clock = lambda: t[0]
            for _ in range(60):
                t[0] += .5
                s.buffer.append(s.device.sample())
            window = MainWindow(s)
            window.resize(1280, 760)
            window.show()
            for index in range(len(PAGES)):
                window.select_page(index)
                self.app.processEvents()
                self.assertFalse(window.grab().isNull())
            optimize = window.pages["Optimize"]
            enabled = optimize.step_buttons["gate"].isEnabled()
            self.assertEqual(enabled, preset == "rtx3070-fe")
            window.close()

    def test_diagnostics_reads_the_real_doctor_and_self_test_results(self):
        from oc_optimize_gui.pages.diagnostics import result_ok

        self.assertTrue(result_ok("selftest", {"ok": True, "latched": True}))  # self-test's own JSON
        self.assertFalse(result_ok("selftest", {"ok": False}))
        self.assertFalse(result_ok("selftest", {}))
        self.assertTrue(result_ok("doctor", {"native": {"manifest_ok": True, "interface_ok": True}}))
        self.assertFalse(result_ok("doctor", {"native": {"manifest_ok": True, "interface_ok": False}}))
        self.assertFalse(result_ok("doctor", {"native": {"interface_ok": False}}))

    def test_window_size_page_and_optimize_mode_persist_across_sessions(self):
        from oc_optimize_gui.main_window import MainWindow

        s = self.session("rtx3070-fe")
        window = MainWindow(s)
        window.restore_window()
        window.resize(1111, 777)
        window.show()
        window.select_page(5)
        optimize = window.pages["Optimize"]
        optimize._set_mode(1)
        window.close()
        self.app.processEvents()

        again = MainWindow(self.session("rtx3070-fe"))  # same GUI data folder
        again.restore_window()
        self.assertEqual(again.stack.currentIndex(), 5)
        # Offscreen Qt adjusts restored geometry by a few pixels.
        self.assertAlmostEqual(again.width(), 1111, delta=24)
        self.assertAlmostEqual(again.height(), 777, delta=24)
        self.assertEqual(again.pages["Optimize"].stack.currentIndex(), 1)
        again.close()

    def test_guided_mode_mirrors_the_controller_and_locks_read_only_gpus(self):
        from oc_optimize_gui.pages.optimize import OptimizePage
        from oc_optimize_gui.pages.optimize_guided import BLOCKED, CURRENT, LATER

        for preset, writable in (("rtx3070-fe", True), ("rtx4070", False)):
            s = self.session(preset)
            page = OptimizePage(s)
            self.addCleanup(page.deleteLater)
            g = page.guided
            self.assertEqual(page.stack.currentIndex(), 0, "Guided is the default view")
            primaries = [k for k, b in g.actions.items() if b is not None and b.objectName() == "Primary"]
            for key in ("gate", "vf", "validate"):
                self.assertEqual(g.actions[key].isEnabled(), page.step_buttons[key].isEnabled(), (preset, key))
            if writable:
                self.assertEqual(g.current, "gate")
                self.assertEqual(primaries, ["gate"])
                self.assertEqual(g.numbers["gate"].state, CURRENT)
                self.assertTrue(g.actions["gate"].isEnabled())
            else:
                self.assertIsNone(g.current)
                self.assertEqual(primaries, [])
                self.assertEqual(g.numbers["check"].state, BLOCKED)
                self.assertEqual(g.numbers["gate"].state, LATER)
                self.assertFalse(any(g.actions[k].isEnabled() for k in ("gate", "vf", "validate")))
                self.assertFalse(g.goal.isEnabled())
                self.assertIn("read-only", g.notes["check"].text())
            # The view choice persists in the GUI data folder, not the registry.
            page._set_mode(1)
            self.assertEqual(OptimizePage(s).stack.currentIndex(), 1)
            page._set_mode(0)

    def test_benchmark_comparison_excludes_holds_that_did_not_pass(self):
        from oc_optimize.hardware import journal
        from oc_optimize_gui.pages.benchmarks import BenchmarksPage

        db = self.work / "b.sqlite3"
        loaded = [{"clock_mhz": 1900.0, "power_draw_w": 200.0}] * 5
        with journal(db) as connection:
            for i, (outcome, note, clock) in enumerate((("passed", "benchmark hold: stock", 1800.0),
                                                        ("passed", "benchmark hold: fast", 1950.0),
                                                        ("driver_reset", "benchmark hold: crashy", 2100.0),
                                                        ("passed", "benchmark hold: flaky", 2050.0),
                                                        ("control_failure", "benchmark hold: flaky", 2040.0))):
                record = {"id": str(i), "created": f"2026-12-07T1{i}:00:00+00:00", "kind": "profile",
                          "phase": "benchmark-hold", "outcome": outcome, "mode": "HARDWARE_MEASURED", "note": note,
                          "samples": [dict(s, clock_mhz=clock) for s in loaded]}
                if outcome == "control_failure":
                    record["fault"] = "Emergency stop is latched (operator: driver TDR (LiveKernelEvent 141))"
                connection.execute("INSERT INTO hardware_trial (id, gpu, state, record) VALUES (?,?,?,?)",
                                   (str(i), "gpu-x", "completed", json.dumps(record)))
            connection.commit()
        s = self.session()
        s.journals = {"test": db}
        page = BenchmarksPage(s)
        page.set_active(True)
        self.assertEqual(page.model.rowCount(), 5)
        # crashy has no passing run; flaky passed once but also had a TDR, so
        # it is flagged and ranked below the stable configurations.
        self.assertEqual([(r[0], r[6]) for r in page.bars.rows], [("fast", ""), ("stock", ""), ("flaky", "unstable")])
        self.assertIn("2 run(s) in this scope did not pass", page.caveat.text())
        self.assertIn("workload", page.caveat.text())
        # Labelling holds moves them into their own comparison group.
        page.labels.set(["1", "0"], "Steel Nomad")
        page.reload()
        self.assertIn("Hold: Steel Nomad", [page.bench.itemText(i) for i in range(page.bench.count())])
        page.bench.setCurrentText("Hold: Steel Nomad")
        self.assertEqual(sorted(r[0] for r in page.bars.rows), ["fast", "stock"])

    def test_console_collapses_when_idle_and_opens_itself_on_failure(self):
        from types import SimpleNamespace

        from oc_optimize_gui.widgets.jobs import JobConsole

        s = self.session()
        console = JobConsole(s, collapsible=True, collapsed=True)
        seen = []
        console.expandedChanged.connect(seen.append)
        self.assertFalse(console.expanded)
        self.assertTrue(console.log.isHidden())
        spec = SimpleNamespace(command="gate", title="Integration gate", estimate_s=120)
        console._started(spec)
        console._line("[gate] P0 core offset round trip", "out")
        self.assertIn("P0 core offset", console.activity.text())
        self.assertFalse(console.expanded, "a running job must not force the output open")
        console._finished(spec, 0, 30.0)
        self.assertFalse(console.expanded, "a passing job leaves the output collapsed")
        console._started(spec)
        console._finished(spec, 2, 31.0)
        self.assertTrue(console.expanded, "a failed job opens the output so the reason is visible")
        self.assertFalse(console.log.isHidden())
        self.assertEqual(seen, [True])
        self.assertIn("lines", console.toggle.text())

    def test_unstable_and_revoked_profiles_never_rank_as_daily(self):
        from types import SimpleNamespace

        from oc_optimize_gui.services.profiles import (DAILY, REFERENCE, REVOKED, UNSTABLE, UNTESTED,
                                                       ProfileEntry, standing)

        passed = [{"outcome": "passed", "at": "2026-12-01T10:00:00"}]
        daily = ProfileEntry(Path("a.json"), {"tier": "daily-candidate", "validation": passed})
        self.assertEqual(standing(daily)[0], DAILY)
        crash = SimpleNamespace(verdict="unstable", summary=lambda: "Driver reset in 1 of 3 holds")
        rank, kind, label, reason = standing(daily, crash)
        self.assertEqual((rank, kind), (UNSTABLE, "fail"))
        self.assertIn("Driver reset", reason)
        failed = ProfileEntry(Path("b.json"), {"tier": "daily-candidate", "validation": passed + [
            {"outcome": "driver_reset", "at": "2026-12-02T10:00:00", "fault": "TDR"}]})
        self.assertEqual(standing(failed)[0], REVOKED)
        revoked = ProfileEntry(Path("c.json"), {"tier": "validated", "validation": passed,
                                                "revoked": [{"at": "2026-12-03", "outcome": "limit"}]})
        self.assertEqual(standing(revoked)[0], REVOKED)
        self.assertEqual(standing(daily, applies=False)[0], REFERENCE, "another card's curve is reference only")
        self.assertEqual(standing(ProfileEntry(Path("d.json"), {"tier": "screened"}))[0], UNTESTED)
        self.assertLess(DAILY, UNTESTED)
        self.assertLess(REVOKED, UNSTABLE)

    def test_a_validation_that_hit_a_limit_is_not_called_a_failure(self):
        from oc_optimize_gui.services.profiles import REVOKED, UNTESTED, ProfileEntry, standing

        def entry(*outcomes):
            return ProfileEntry(Path("a.json"), {"tier": "extended", "validation": [
                {"outcome": o, "at": "2026-12-02T10:00:00", "fault": f"why {o}"} for o in outcomes]})

        for outcome in ("limit", "inconclusive", "control_failure"):
            rank, kind, label, reason = standing(entry(outcome))
            self.assertEqual((rank, kind, label), (UNTESTED, "warn", "Stopped early"))
            self.assertIn(f"why {outcome}", reason)
        # A crash stays on record until a later run passes.
        for history in (("driver_reset",), ("unstable",), ("driver_reset", "limit")):
            self.assertEqual(standing(entry(*history))[:2], (REVOKED, "fail"), history)

    def test_the_optimize_page_opens_after_the_first_safety_check(self):
        # The backend creates the results table with the first result, so after a
        # first gate the journal exists without it.
        from oc_optimize.hardware import journal
        from oc_optimize_gui.pages.optimize import OptimizePage

        s = self.session()
        with journal(s.job_journal()):
            pass
        self.assertEqual(s.reader().results(), [])
        page = OptimizePage(s)
        self.addCleanup(page.deleteLater)
        self.assertEqual(page.step_state["vf"].kind, "pending")

    def test_the_stability_step_is_done_only_when_a_profile_passed(self):
        from oc_optimize_gui.services.profiles import validation_state

        def result(name, outcome, tier="extended", fault=None):
            return {"payload": {"outcome": outcome, "profile": {
                "name": name, "tier": tier, "validation": [{"outcome": outcome, "fault": fault}]}},
                "created": "2026-12-02T10:00:00"}

        self.assertEqual(validation_state([])[0], "pending")
        for outcome in ("driver_reset", "unstable"):
            self.assertEqual(validation_state([result("a", outcome)])[0], "fail", outcome)
        kind, text = validation_state([result("a", "limit", fault="Hotspot reached the 93 °C stop threshold")])
        self.assertEqual(kind, "warn")
        self.assertIn("Hotspot reached", text)
        self.assertEqual(validation_state([result("a", "passed")])[0], "warn", "a shortened pass is not the full plan")
        done = result("a", "passed", "daily-candidate")
        self.assertEqual(validation_state([done])[0], "pass")
        self.assertEqual(validation_state([result("a", "driver_reset"), done])[0], "fail", "newest first")
        self.assertEqual(validation_state([result("b", "driver_reset"), done])[0], "pass", "another profile passed")

    def test_default_margins_exceed_the_margin_that_hung_in_games(self):
        from oc_optimize.__main__ import parser
        from oc_optimize.profiles import DEFAULT_MARGIN_MHZ
        from oc_optimize_gui.pages.optimize import GOALS
        from oc_optimize_gui.services.commands import VfParams

        self.assertGreater(DEFAULT_MARGIN_MHZ, 45)
        gpu = "GPU-12345678-abcd-1234-abcd-1234567890ab"
        cli = parser().parse_args(["hardware-vf-scan", "--gpu", gpu]).margin_mhz
        self.assertEqual({cli, VfParams().margin_mhz, *(p.margin_mhz for _t, _d, p in GOALS.values())},
                         {DEFAULT_MARGIN_MHZ})

    def test_an_interrupted_scan_can_be_resumed_with_its_own_settings(self):
        from oc_optimize_gui.services.commands import Commands
        from oc_optimize_gui.services.journal import resumable_scan

        gpu, binding = "GPU-1", {"app_version": "x"}
        config = {"kind": "vf", "gpu": "gpu-1", "binding": binding, "margin_mhz": 30, "config": {
            "min_mv": 700, "max_mv": 1062.5, "voltage_points": 8, "voltages": [], "offset_min_mhz": -150,
            "offset_max_mhz": 150, "screen_seconds": 30, "confirm_seconds": 120, "max_trials": 200}}
        gate = {"passed": True, "binding": binding}
        campaigns = [{"id": "c1", "created": "2026-12-02T10:00:00", "kind": "vf", "gpu": "gpu-1", "config": config}]
        found = resumable_scan(campaigns, [], gate, gpu)
        self.assertEqual(found["id"], "c1")
        self.assertIsNone(resumable_scan(campaigns, [{"campaign": "c1", "kind": "vf"}], gate, gpu), "it finished")
        self.assertIsNone(resumable_scan(campaigns, [], {**gate, "passed": False}, gpu))
        self.assertIsNone(resumable_scan(campaigns, [], {**gate, "binding": {"app_version": "y"}}, gpu),
                          "the backend refuses another configuration")
        self.assertIsNone(resumable_scan(campaigns, [], gate, "GPU-2"))
        newer = {**campaigns[0], "id": "c2", "created": "2026-12-03T10:00:00"}
        self.assertIsNone(resumable_scan([newer, *campaigns], [{"campaign": "c2", "kind": "vf"}], gate, gpu),
                          "a finished newer scan supersedes it")
        args = Commands(self.session()).resume_vf(found).args
        for flag, value in (("--resume", "c1"), ("--margin-mhz", "30"), ("--max-mv", "1062.5"),
                            ("--offset-min-mhz", "-150")):
            self.assertEqual(args[args.index(flag) + 1], value)

    def test_equal_settings_resume_and_a_refusal_names_what_differs(self):
        from oc_optimize.campaigns import config_sha, register_campaign
        from oc_optimize.hardware import journal
        from oc_optimize.model import ScanError
        from oc_optimize.vf import VfConfig

        def config(**changes):
            return {"kind": "vf", "config": VfConfig(**changes).__dict__}

        self.assertEqual(config_sha(config(min_mv=700, max_mv=1000)), config_sha(config(min_mv=700.0, max_mv=1000.0)))
        with journal(self.work / "c.sqlite3") as db:
            register_campaign(db, "c1", config(), resume=False)
            register_campaign(db, "c1", config(min_mv=700.0), resume=True)
            with self.assertRaisesRegex(ScanError, r"differs in config, screen_seconds\)"):
                register_campaign(db, "c1", config(screen_seconds=40), resume=True)

    def test_a_failed_job_shows_the_backends_reason(self):
        from types import SimpleNamespace

        from oc_optimize_gui.widgets.jobs import JobConsole

        console = JobConsole(self.session(), collapsible=True, collapsed=True)
        self.addCleanup(console.deleteLater)
        spec = SimpleNamespace(title="Gate", command="x", estimate_s=None)
        console._started(spec)
        console._line("OC Optimize: Stock check failed: curve offsets are set", "out")
        console._finished(spec, 1, 3)
        self.assertIn("Stock check failed: curve offsets are set", console.activity.text())

    def test_benchmark_scope_drops_rows_that_did_not_record_the_field(self):
        from oc_optimize_gui.pages.benchmarks import compatible, normalize_score

        rows = [
            {"date": "2026-12-01", "gpu": "gpu-a", "power_limit_w": 220.0},
            {"date": "2026-12-01", "gpu": "gpu-a", "power_limit_w": 240.0},
            {"date": "2026-12-02", "gpu": "gpu-b", "power_limit_w": 220.0},
            normalize_score({"date": "2026-12-01", "board_w": ""}),
        ]
        self.assertEqual(len(compatible(rows)), 4)
        self.assertEqual(len(compatible(rows, gpu="gpu-a")), 2)
        self.assertEqual(len(compatible(rows, limit=220.0)), 2, "a row with no recorded limit cannot match one")
        self.assertEqual(len(compatible(rows, gpu="gpu-a", limit=220.0, session="2026-12-01")), 1)
        self.assertEqual(normalize_score({"board_w": "230"})["power_limit_w"], 230.0)
        self.assertEqual(normalize_score({"board_w": "x"})["metric"], "score")

    def test_chart_png_carries_a_footer_naming_its_source(self):
        from oc_optimize_gui.widgets.common import chart_image

        s = self.session()
        from oc_optimize_gui.widgets.chart import Series, TraceChart

        chart = TraceChart(s.buffer, [Series("clock_mhz", "Clock", "MHz", "trace_clock", "left", 0, 2500)])
        chart.resize(400, 200)
        image = chart_image(chart, "Clock · SIMULATED")
        self.assertGreater(image.height(), 200)
        self.assertEqual(image.width(), 400)

    def test_evidence_marks_driver_resets_unstable_and_envelope_stops_not(self):
        from oc_optimize_gui.services.evidence import CRASH, ENVELOPE, INCONCLUSIVE, PASS, classify_hold

        self.assertEqual(classify_hold("passed"), PASS)
        self.assertEqual(classify_hold("driver_reset"), CRASH)
        self.assertEqual(classify_hold("control_failure", "Emergency stop is latched (operator: driver TDR "
                                       "(LiveKernelEvent 141))"), CRASH)
        self.assertEqual(classify_hold("limit", "Board power draw 220.06 W exceeded the 220 W envelope"), ENVELOPE)
        self.assertEqual(classify_hold("control_failure", "NVOC command failed (1)"), INCONCLUSIVE)

    def test_history_page_shows_a_trial_and_its_telemetry(self):
        from oc_optimize.hardware import journal
        from oc_optimize_gui.pages.history import HistoryPage

        db = self.work / "h.sqlite3"
        timed = {"id": "a", "created": "2026-12-07T10:00:00+00:00", "kind": "vf-point", "phase": "vf-screen",
                 "outcome": "rejected", "fault": "clock dropped", "mode": "HARDWARE_MEASURED", "duration_s": 20,
                 "knobs": {"points": {"68": 30}}, "workloads": ["cuda"],
                 "samples": [{"t": 0.5 * i, "clock_mhz": 1800.0 + i, "power_draw_w": 200.0,
                              "performance_decrease": {"bits": 2}} for i in range(40)]}
        untimed = dict(timed, id="b", outcome="passed", fault=None, mode="EMULATED",
                       samples=[{"clock_mhz": 1700.0}, "not a sample", {"clock_mhz": 1710.0}])
        with journal(db) as connection:
            for r in (timed, untimed):
                connection.execute("INSERT INTO hardware_trial (id, gpu, state, record) VALUES (?,?,?,?)",
                                   (r["id"], "gpu-x", "completed", json.dumps(r)))
            connection.commit()
        s = self.session()
        s.journals = {"test": db}
        page = HistoryPage(s)
        page.set_active(True)
        self.assertEqual(page.model.rowCount(), 2)
        page.mode.setCurrentIndex(page.mode.findData("EMU"))
        self.assertEqual(page.proxy.rowCount(), 1)
        page.mode.setCurrentIndex(0)
        page.search.setText("clock dropped")
        self.assertEqual(page.proxy.rowCount(), 1)
        page.table.selectRow(0)
        self.assertEqual(page.sheet.values["outcome"].text(), "rejected")
        self.assertEqual(len(page.trace.data), 40)
        self.assertEqual(page.trace.data[-1].limits, ("power",))
        page.search.setText("")
        row = next(r for r in range(page.proxy.rowCount())
                   if page.proxy.index(r, 0).data(256).id == "b")
        page.table.selectRow(row)
        self.assertEqual([x.t for x in page.trace.data], [0.0, 0.5])  # junk entry skipped, order-based time
        self.assertIn('"id": "b"', page.raw.toPlainText())
        self.assertFalse(page.grab().isNull())


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class EmulatedJobTests(unittest.TestCase):
    """The real backend through the GUI job host and the emulator."""

    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.dir = Path(self.folder.name)
        # A frozen bundle starts each emulator tool in ~0.2 s instead of
        # ~0.05 s; at .02 the shortest scaled reference (0.6 s) would get too
        # few P0 samples, so the frozen run uses the GUI's own demo scale.
        scale = ".1" if os.environ.get("OC_OPTIMIZE_FROZEN_HOST") else ".02"
        self.env = dict(os.environ, PYTHONPATH=str(ROOT), **{SCALE_ENV: scale})

    def tearDown(self):
        self.folder.cleanup()

    def host(self, *argv):
        # OC_OPTIMIZE_FROZEN_HOST=...\oc-optimize-host.exe runs the same jobs
        # through a built Windows bundle (packaging/build-windows.ps1).
        frozen = os.environ.get("OC_OPTIMIZE_FROZEN_HOST")
        base = [frozen, "--jobhost"] if frozen else [sys.executable, "-m", "oc_optimize_gui.jobhost"]
        command = [*base, "--emulated", str(self.dir), "--", "--db", str(self.dir / "emulated.sqlite3"), *argv]
        process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                   text=True, encoding="utf-8", errors="replace", env=self.env, cwd=str(ROOT))
        self.addCleanup(self._reap, process)
        return process

    @staticmethod
    def _reap(process):
        """Never leave a job host running or its pipes open after a test."""
        if process.poll() is None:
            process.kill()
        process.wait(timeout=60)
        for stream in (process.stdin, process.stdout):
            if stream is not None:
                try:
                    stream.close()
                except OSError:
                    pass

    def gpu_state(self):
        return json.loads((self.dir / "gpu.json").read_text())

    def test_gate_then_stop_request_restores_stock(self):
        from oc_optimize.emulator.support import GPU

        gate = self.host("hardware-integration-test", "--gpu", GPU, "--supervised", "--out", str(self.dir / "g.json"))
        # Read to the end without closing stdin: end of file on the host's
        # stdin means the GUI went away, which stops the job.
        out = gate.stdout.read()
        gate.wait(timeout=600)
        self.assertEqual(gate.returncode, 0, out[-2000:])
        self.assertIn("Integration test PASSED", out)

        # 1) An explicit stop line; 2) the GUI disappearing (pipe closed, no
        # stop line), e.g. a crash. Both must stop the scan and restore stock.
        for how in ("stop line", "GUI lost"):
            scan = self.host("hardware-vf-scan", "--gpu", GPU, "--supervised", "--voltage-points", "3",
                             "--offset-min-mhz", "-30", "--offset-max-mhz", "60", "--screen-seconds", "20",
                             "--out", str(self.dir / "vf.json"))
            self.wait_for_screening(scan)
            if how == "stop line":
                scan.stdin.write("stop\n")
                scan.stdin.flush()
            scan.stdin.close()
            out = scan.stdout.read()
            scan.wait(timeout=300)
            self.assertEqual(scan.returncode, 130, f"{how}: {out[-1500:]}")
            self.assertIn("restores stock", out)
            self.assert_stock()

        # 3) The thermal stop: the emulated board overheats under load; the
        # trial stops at the 78 °C threshold and the board is left at stock.
        from oc_optimize.emulator.support import Emulator

        emulator = Emulator.persistent(self.dir)
        try:
            emulator.update(faults={"overheat": True})
        finally:
            emulator.close()  # restores the environment variables it set
        trial = self.host("hardware-trial", "--gpu", GPU, "--supervised", "--domain", "core", "--offset-mhz", "30",
                          "--seconds", "10", "--out", str(self.dir / "trial.json"))
        out = trial.stdout.read()  # stdin stays open: closing it means the GUI went away
        trial.wait(timeout=600)
        trial.stdin.close()
        # The stock reference already overheats, so nothing is ever offset.
        self.assertIn("78 °C stop threshold", out)  # also: UTF-8 end to end
        self.assertNotEqual(trial.returncode, 0)
        self.assert_stock()

    def test_the_app_resumes_an_interrupted_scan_without_repeating_probes(self):
        from oc_optimize.emulator.support import GPU
        from oc_optimize_gui.services.commands import Commands
        from oc_optimize_gui.services.journal import JournalReader, resumable_scan
        from oc_optimize_gui.session import simulated_session

        code, out = self.run_job("hardware-integration-test", "--gpu", GPU, "--supervised",
                                 "--out", str(self.dir / "g.json"))
        self.assertEqual(code, 0, out[-1500:])
        scan = self.host("hardware-vf-scan", "--gpu", GPU, "--supervised", "--voltage-points", "2",
                         "--offset-min-mhz", "-30", "--offset-max-mhz", "30", "--screen-seconds", "20",
                         "--confirm-seconds", "20", "--out", str(self.dir / "vf.json"))
        self.wait_for_screening(scan)
        self.wait_for_screening(scan)  # the second probe starts: the first is finished
        scan.stdin.write("stop\n")
        scan.stdin.flush()
        scan.stdin.close()
        scan.stdout.read()
        scan.wait(timeout=300)

        reader = JournalReader(self.dir / "emulated.sqlite3")
        gate = reader.gates()[0]
        found = resumable_scan(reader.campaigns(), reader.results(), gate, GPU)
        self.assertIsNotNone(found)
        before = {t.id for t in reader.trials() if t.campaign == found["id"] and t.state != "pending"}
        self.assertGreaterEqual(reader.finished_probes(found["id"]), 1)
        with tempfile.TemporaryDirectory() as other:
            session = simulated_session(work=other)
            try:
                args = Commands(session).resume_vf(found).args
            finally:
                session.close()
        args[args.index("--out") + 1] = str(self.dir / "vf.json")
        code, out = self.run_job("hardware-vf-scan", *args, "--supervised")
        self.assertEqual(code, 0, out[-2000:])
        self.assertIn(found["id"], out)
        self.assertTrue(before <= {t.id for t in reader.trials()})
        self.assertIsNone(resumable_scan(reader.campaigns(), reader.results(), gate, GPU), "finished now")
        self.assert_stock()

    def test_diagnostic_export_through_the_host_is_read_only_and_sanitized(self):
        from oc_optimize.emulator.support import GPU

        out = self.dir / "diag.json"
        job = self.host("diagnostic-export", "--gpu", GPU, "--samples", "2", "--out", str(out))
        text = job.stdout.read()
        job.wait(timeout=300)
        job.stdin.close()
        self.assertEqual(job.returncode, 0, text[-1500:])
        data = json.loads(out.read_text(encoding="utf-8"))
        self.assertEqual((data["mode"], data["support"]["level"]), ("EMULATED", "validated"))
        self.assertNotIn(GPU[4:].lower(), out.read_text(encoding="utf-8").lower())
        state = self.gpu_state()
        self.assertEqual((state["offsets"], state["points"], state["lock"]), ({"core": 0, "memory": 0}, {}, None))
        self.assertFalse((self.dir / "emulated.sqlite3").exists())  # nothing journaled: no session

    def run_job(self, *argv, timeout=600):
        job = self.host(*argv)
        out = job.stdout.read()  # stdin stays open: closing it means the GUI went away
        job.wait(timeout=timeout)
        return job.returncode, out

    def writes(self):
        return len(self.gpu_state().get("writes", []))

    def test_an_interrupted_gate_cannot_authorize_a_later_campaign(self):
        from oc_optimize.emulator.support import GPU

        scan = ("hardware-vf-scan", "--gpu", GPU, "--supervised", "--voltage-points", "3", "--offset-min-mhz",
                "-30", "--offset-max-mhz", "60", "--screen-seconds", "20", "--out", str(self.dir / "vf.json"))
        code, out = self.run_job("hardware-integration-test", "--gpu", GPU, "--supervised",
                                 "--out", str(self.dir / "g1.json"))
        self.assertEqual(code, 0, out[-1500:])

        for how in ("stop", "kill"):
            gate = self.host("hardware-integration-test", "--gpu", GPU, "--supervised",
                             "--out", str(self.dir / "g2.json"))
            for line in gate.stdout:  # interrupt once the gate is writing
                if "[gate] V/F point offset round trip" in line:
                    break
            if how == "stop":
                gate.stdin.write("stop\n")
                gate.stdin.flush()
                gate.stdout.read()
                gate.wait(timeout=300)
                self.assertEqual(gate.returncode, 130)
            else:
                gate.kill()  # no finally blocks run; the watchdog process rolls back
                gate.wait(timeout=60)
                deadline = time.monotonic() + 120
                while time.monotonic() < deadline and (self.gpu_state()["offsets"]["core"] or self.gpu_state()["points"]):
                    time.sleep(.5)
                # Clear a latch or pending trial if the kill left one, so the
                # gate alone decides below.
                code, out = self.run_job("hardware-recover", "--gpu", GPU, "--supervised")
                self.assertTrue(code == 0 or "No pending hardware trial or emergency stop" in out, out[-1500:])

            before = self.writes()
            code, out = self.run_job(*scan)
            self.assertNotEqual(code, 0, f"{how}: an interrupted gate authorized a campaign")
            self.assertIn("integration test", out)
            self.assertIn("failed", out.split("integration test", 1)[1][:200])
            self.assertEqual(self.writes(), before, f"{how}: the refused campaign wrote to the GPU")
            self.assert_stock()

    def wait_for_screening(self, scan):
        deadline = time.monotonic() + 300
        seen = []
        for line in scan.stdout:
            seen.append(line)
            if "vf-screen" in line and "MHz" in line:
                return
            self.assertLess(time.monotonic(), deadline, "scan never started screening")
        scan.wait(timeout=60)
        self.fail(f"scan exited ({scan.returncode}) before screening:\n" + "".join(seen)[-2000:])

    def assert_stock(self):
        state = self.gpu_state()
        self.assertEqual(state["offsets"], {"core": 0, "memory": 0})
        self.assertFalse(state["points"])
        self.assertIsNone(state["lock"])
        with closing(sqlite3.connect(self.dir / "emulated.sqlite3")) as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM hardware_trial WHERE state='pending'").fetchone()[0], 0)
            modes = {r[0] for r in c.execute("SELECT json_extract(record, '$.mode') FROM hardware_trial")}
        self.assertEqual(modes, {"EMULATED"})


if __name__ == "__main__":
    unittest.main()
