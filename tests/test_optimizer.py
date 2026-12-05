import sqlite3
import tempfile
import unittest
from dataclasses import asdict
from pathlib import Path

from oc_optimize.engine import SCAN_VERSION, Scan, regression
from oc_optimize.history import FIELDS, import_csv
from oc_optimize.model import (
    Limits,
    ScanError,
    Setting,
    check_readback,
    temperature_or_power_fault,
)
from oc_optimize.report import export_report, snapshot
from oc_optimize.search import next_boundary, pareto, propose
from oc_optimize.sim import STOCK_CURVE, Simulator
from oc_optimize.store import Journal, connect
from oc_optimize.watchdog import exclusive_writer


class EnvelopeTests(unittest.TestCase):
    def test_ceiling_cannot_be_raised(self):
        for key, value in (
            ("board_w", 221), ("core_c", 81), ("hotspot_c", 96), ("voltage_mv", 1075),
            ("max_core_mhz", 151), ("max_memory_mhz", 1201),
        ):
            with self.subTest(key=key), self.assertRaises(ValueError):
                Limits(**{key: value})

    def test_apply_rejects_voltage_and_bad_offsets(self):
        limits = Limits(voltage_mv=925)
        backend = Simulator(asdict(limits), 3070)
        for setting in (Setting(950, 0, 0), Setting(925, -15, 0), Setting(925, 1, 0), Setting(925, 0, 1201)):
            with self.subTest(setting=setting), self.assertRaises(ScanError):
                backend.dispatch("apply", setting)
        check_readback(backend.read(), limits.stock, limits)

    def test_readback_detects_stale_fields(self):
        limits = Limits()
        read = Simulator(asdict(limits), 3070).read()
        read["voltage_boost_pct"] = 1
        with self.assertRaisesRegex(ScanError, "readback mismatch"):
            check_readback(read, limits.stock, limits)

    def test_telemetry_checks_hotspot_and_board_draw(self):
        limits = Limits()
        sample = Simulator(asdict(limits), 3070).sample("mixed", 22, 0, 0, 5)
        self.assertIsNone(temperature_or_power_fault(sample, limits))
        self.assertIsNone(temperature_or_power_fault({**sample, "hotspot_c": None}, limits))
        self.assertEqual(temperature_or_power_fault({**sample, "hotspot_c": 95}, limits), "limit_breach")
        self.assertEqual(temperature_or_power_fault({**sample, "board_w": 221}, limits), "limit_breach")
        self.assertEqual(temperature_or_power_fault({**sample, "core_c": float("nan")}, limits), "invalid_telemetry")

    def test_regression_compares_same_scenario(self):
        reference = {"graphics/30": {"score": 100}, "memory/22": {"score": 100}}
        metrics = {"scenarios": {"graphics/30": {"score": 94}, "memory/22": {"score": 130}}}
        self.assertEqual(regression(metrics, reference), "graphics/30")


class SearchTests(unittest.TestCase):
    def test_bracket_expands_and_bisects_until_one_step(self):
        self.assertEqual(next_boundary([0, 15], [], 15, 150), 30)
        self.assertEqual(next_boundary([0, 30], [60], 15, 150), 45)
        self.assertIsNone(next_boundary([0, 30, 45], [60], 15, 150))

    def test_gp_is_deterministic_with_duplicates_and_rejections(self):
        points = [Setting(800, 0, 0), Setting(925, 15, 100), Setting(900, 0, 200)]
        scores = {"performance": 1.01, "efficiency": 1.1, "stability": .8}
        measurements = [(points[1], scores), (points[1], scores), (points[2], None)]
        self.assertEqual(propose(points, measurements), propose(points, measurements))
        self.assertIn(propose(points, measurements), points)
        self.assertIsNone(propose([], measurements))

    def test_pareto_preserves_tradeoffs(self):
        results = [
            (700, {"performance": .9, "efficiency": 1.3, "stability": .9}),
            (925, {"performance": 1.2, "efficiency": 1.05, "stability": .7}),
            (900, {"performance": .8, "efficiency": 1.05, "stability": .7}),
        ]
        self.assertEqual([key for key, _ in pareto(results)], [700, 925])


class ExperimentTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "test.sqlite3"
        self.limits = Limits(voltage_mv=750, max_core_mhz=30, max_memory_mhz=200)
        self.config = {"limits": asdict(self.limits), "joint_trials": 4, "seed": 3070,
                       "scan_version": SCAN_VERSION}

    def new_scan(self, db, run_id, **options):
        return Scan(Journal(db), run_id, self.config, progress=lambda _: None, **options)

    def test_complete_pipeline_reports_all_bins_and_extended_trials(self):
        with connect(self.path) as db:
            journal = Journal(db)
            run_id = journal.create(self.config)
            self.new_scan(db, run_id).run()
            data = snapshot(journal, run_id)
            self.assertEqual(data["experiment"]["state"], "completed")
            self.assertEqual(len(data["curve"]), len(STOCK_CURVE))
            self.assertEqual(data["curve"][-1]["coverage"], "outside configured envelope")
            phases = [row["phase"] for row in data["trials"]]
            self.assertLess(phases.index("core"), phases.index("joint"))
            self.assertLess(phases.index("memory"), phases.index("joint"))
            self.assertTrue(any(not profile["applicable_to_hardware"] for profile in data["profiles"]))
            self.assertTrue(all(profile["metrics"]["sample_count"] == 288 for profile in data["profiles"]))
            out = self.path.parent / "out"
            export_report(journal, out, run_id)
            self.assertEqual(len(list(out.iterdir())), 5)
            self.assertIn("SIMULATED", (out / "voltage-frequency.csv").read_text())

    def test_interrupted_checkpoint_is_preserved_and_retested(self):
        with connect(self.path) as db:
            journal = Journal(db)
            run_id = journal.create(self.config)
            pending = journal.begin(run_id, "reference", self.limits.stock, self.limits.stock)
            with self.assertRaises(sqlite3.IntegrityError):
                journal.begin(run_id, "reference", self.limits.stock, self.limits.stock)
        with connect(self.path) as db:
            journal = Journal(db)
            self.new_scan(db, run_id).run()
            rows = journal.trials(run_id)
            self.assertEqual(rows[0]["id"], pending)
            self.assertEqual(rows[0]["state"], "aborted")
            self.assertEqual(rows[1]["state"], "passed")
            self.assertEqual(journal.experiment(run_id)["state"], "completed")

    def test_watchdog_timeout_rolls_back_and_can_resume(self):
        with connect(self.path) as db:
            journal = Journal(db)
            run_id = journal.create(self.config)
            with self.assertRaisesRegex(ScanError, "Watchdog timeout"):
                self.new_scan(db, run_id, fault="hang", timeout_s=1).run()
            self.assertEqual(journal.experiment(run_id)["state"], "paused")
            self.assertEqual(journal.trials(run_id)[0]["state"], "aborted")
            self.new_scan(db, run_id).run()
            self.assertEqual(journal.experiment(run_id)["state"], "completed")

    def test_independent_error_and_reset_detection(self):
        for fault, expected, status in (
            ("compute", "compute_error", "rejected"),
            ("memory", "memory_error", "rejected"),
            ("thermal", "limit_breach", "rejected"),
            ("reset", "Driver reset", "aborted"),
            ("write", "Settings readback mismatch", "aborted"),
        ):
            with self.subTest(fault=fault), connect(self.path) as db:
                journal = Journal(db)
                run_id = journal.create(self.config)
                with self.assertRaisesRegex(ScanError, expected):
                    self.new_scan(db, run_id, fault=fault).run()
                rows = journal.trials(run_id)
                self.assertEqual(rows[-1]["state"], status)
                self.assertIn(expected, rows[-1]["reason"])
                self.assertEqual(journal.experiment(run_id)["state"], "paused")

    def test_second_optimizer_is_rejected(self):
        with (
            exclusive_writer(self.path),
            self.assertRaisesRegex(ScanError, "Another optimizer"),
            exclusive_writer(self.path),
        ):
            self.fail("competing optimizer acquired lock")

    def test_import_is_deduplicated_and_rejects_simulation(self):
        source = self.path.parent / "benchmark.csv"
        header = ",".join(FIELDS) + "\n"
        row = "2026-11-01,Steel Nomad,DX12,617.42,stock,3101,220,74,92,historical-reported,example\n"
        source.write_text(header + row)
        with connect(self.path) as db:
            self.assertEqual(import_csv(db, source), 1)
            self.assertEqual(import_csv(db, source), 0)
            source.write_text(header + row.replace("historical-reported", "SIMULATED"))
            with self.assertRaises(ValueError):
                import_csv(db, source)
            self.assertEqual(len(Journal(db).historical()), 1)


if __name__ == "__main__":
    unittest.main()
