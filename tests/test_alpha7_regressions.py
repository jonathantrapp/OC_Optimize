"""Regressions from the attended RTX 3070 FE V/F readback probes (alpha.7).

The fixture holds full graphics V/F readbacks (numeric fields only) captured
on the physical card while single and combined point offsets, global P0 core
offsets and voltage locks were applied at idle and then restored.
"""
import json
import os
import unittest.mock
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from types import SimpleNamespace

from emulator_support import GPU, NVOC, PREFIX, Emulator
from oc_optimize import vfcurve
from oc_optimize.hardware import (
    PROTECTION_KEYS,
    Baseline,
    HardwareSession,
    TrialSpec,
    operating_point,
    verify_curve_rows,
)
from oc_optimize.nvoc import VfPoint
from oc_optimize.profiles import build_curve
from oc_optimize.safety import CandidateFailure, ControlFailure, Inconclusive, Unrepresentable

FIXTURE = json.loads((Path(__file__).parent / "fixtures/ga104-vf-normalization.json").read_text())
EXPERIMENTS = {e["name"]: e for e in FIXTURE["experiments"]}


def rows(table):
    return [VfPoint(**dict(zip(FIXTURE["columns"], values, strict=True))) for values in table]


def stock_cuda():
    fixture = json.loads((Path(__file__).parent / "fixtures/ga104-stock-cuda.json").read_text())
    return [[VfPoint(**dict(zip(fixture["columns"], values, strict=True))) for values in fixture[stage]]
            for stage in ("before", "after")]


class MeasuredNormalizationTests(unittest.TestCase):
    def test_every_physical_readback_is_explained(self):
        count = 0
        for experiment in FIXTURE["experiments"]:
            for stage in ("before", "after", "locked", "restored", "before_core_zero"):
                if stage in experiment:
                    with self.subTest(experiment=experiment["name"], stage=stage):
                        verify_curve_rows(rows(experiment[stage]))
                        count += 1
        self.assertGreaterEqual(count, 100)

    def test_original_825mv_failure_is_legitimate_flattening(self):
        # Rows from failed trial 1de033283d0a4c7ebdccc2609f208c2a.
        excerpt = [VfPoint(60, 825.0, 1680.0, 1650.0, 30.0), VfPoint(61, 831.25, 1680.0, 1665.0, 0.0),
                   VfPoint(62, 837.5, 1680.0, 1680.0, 0.0)]
        verify_curve_rows(excerpt)
        after = rows(EXPERIMENTS["repeat_825_+30"]["after"])
        verify_curve_rows(after)
        self.assertEqual(vfcurve.normalized_rows(after), [61])

    def test_positive_offset_beyond_step_lifts_lower_neighbour(self):
        after = rows(EXPERIMENTS["825_+90"]["after"])
        by_index = {p.index: p for p in after}
        self.assertEqual((by_index[59].frequency_mhz, by_index[59].delta_mhz), (1680.0, 0.0))  # 1740 - 60
        verify_curve_rows(after)

    def test_negative_offset_clamped_by_lower_neighbour(self):
        for name, index in (("850_-30", 64), ("825_-30", 60), ("837_-60_cross4", 62), ("950_-90", 80)):
            after = rows(EXPERIMENTS[name]["after"])
            point = next(p for p in after if p.index == index)
            self.assertGreater(point.frequency_mhz, point.default_mhz + point.delta_mhz, name)
            verify_curve_rows(after)

    def test_unexplained_neighbour_changes_are_rejected(self):
        after = rows(EXPERIMENTS["repeat_825_+30"]["after"])
        i61 = next(i for i, p in enumerate(after) if p.index == 61)
        i70 = next(i for i, p in enumerate(after) if p.index == 70)
        variants = {
            "neighbour raised further": replace(after[i61], frequency_mhz=1695.0),
            "neighbour not flattened": replace(after[i61], frequency_mhz=1665.0),
            "distant point moved with zero delta": replace(after[i70], frequency_mhz=after[i70].frequency_mhz + 15),
        }
        for label, row in variants.items():
            curve = list(after)
            curve[next(i for i, p in enumerate(curve) if p.index == row.index)] = row
            with self.subTest(label), self.assertRaisesRegex(ControlFailure, "Unexplained V/F curve modification"):
                verify_curve_rows(curve)
        lifted = rows(EXPERIMENTS["825_+90"]["after"])
        i59 = next(i for i, p in enumerate(lifted) if p.index == 59)
        lifted[i59] = replace(lifted[i59], frequency_mhz=1695.0)
        with self.assertRaisesRegex(ControlFailure, "Unexplained"):
            verify_curve_rows(lifted)

    def test_stock_frequencies_change_between_readbacks_with_zero_deltas(self):
        before, after = stock_cuda()
        verify_curve_rows(before)
        verify_curve_rows(after)
        self.assertGreater(sum(a.default_mhz != b.default_mhz for a, b in zip(before, after, strict=True)), 50)

    def test_decreasing_default_plane_is_rejected(self):
        before, _ = stock_cuda()
        broken = list(before)
        broken[80] = replace(broken[80], default_mhz=broken[79].default_mhz - 15,
                             frequency_mhz=broken[79].default_mhz - 15)
        with self.assertRaisesRegex(ControlFailure, "decreases"):
            verify_curve_rows(broken)

    def test_global_core_offset_fills_every_graphics_row(self):
        for name, value in (("global+30", 30.0), ("global-30", -30.0)):
            after = rows(EXPERIMENTS[name]["after"])
            self.assertEqual({p.delta_mhz for p in after}, {value})
            verify_curve_rows(after)

    def test_core_and_point_offsets_share_one_delta_table(self):
        # Core written after a point: the point offset is gone.
        self.assertEqual({p.delta_mhz for p in rows(EXPERIMENTS["pt60+30_then_core+30"]["after"])}, {30.0})
        # Point written after the core: its row is set, not added (30, not 60).
        self.assertEqual({p.delta_mhz for p in rows(EXPERIMENTS["global+30_pt60+30"]["after"])}, {30.0})
        # Zeroing the core afterwards clears every row, the point included.
        self.assertEqual({p.delta_mhz for p in rows(EXPERIMENTS["core+30_pt60+30_then_core0"]["after"])}, {0.0})
        with self.assertRaisesRegex(ValueError, "one delta table"):
            TrialSpec("vf", "vf", ("cuda",), 10, core_mhz=15, points={60: 15})

    def test_voltage_lock_does_not_change_the_reported_curve(self):
        experiment = EXPERIMENTS["lock60_pt60+30"]
        self.assertEqual(experiment["locked"], experiment["after"])
        self.assertEqual(experiment["lock_mv"], 825.0)

    def test_supporting_underclocks_make_a_negative_point_representable(self):
        for name, index, offset in (("850_-30", 64, -30), ("837_-60_cross4", 62, -60), ("950_-90", 80, -90)):
            before = rows(EXPERIMENTS[name]["before"])
            writes = vfcurve.supporting_writes(before, index, offset)
            self.assertTrue(all(value <= 0 for value in writes.values()))
            predicted = dict(zip((p.index for p in before), vfcurve.predict(before, writes), strict=True))
            point = next(p for p in before if p.index == index)
            self.assertEqual(predicted[index], point.default_mhz + offset, name)
        # A positive offset needs no supporting write.
        before = rows(EXPERIMENTS["825_+90"]["before"])
        self.assertEqual(vfcurve.supporting_writes(before, 60, 90), {60: 90})

    def test_model_predicts_every_probe_from_programmed_deltas(self):
        for experiment in FIXTURE["experiments"]:
            after = rows(experiment["after"])
            self.assertEqual(vfcurve.predict(after), [p.frequency_mhz for p in after], experiment["name"])


class VerifyAppliedTests(unittest.TestCase):
    """Programmed-plane checks with real readbacks."""

    def session(self, curve, offsets=None, lock=None):
        protection = dict.fromkeys(PROTECTION_KEYS, 0)
        driver = SimpleNamespace(curve=lambda: curve, offsets=lambda: offsets or {"core": 0, "memory": 0},
                                 lock_mv=lambda: lock, read=lambda _command: protection)
        session = HardwareSession(None, driver, "stressor")
        stock = rows(EXPERIMENTS["repeat_825_+30"]["before"])
        session.baseline = Baseline({}, protection, [asdict(p) for p in stock], {}, 220.0)
        return session

    def test_flattened_neighbour_is_accepted_with_exact_programmed_deltas(self):
        session = self.session(rows(EXPERIMENTS["lock60_pt60+30"]["locked"]), lock=825.0)
        readback = session.verify_applied(TrialSpec("vf", "vf-point", (), 10, points={60: 30}, lock_point=60))
        self.assertEqual(readback["lock_configured_mhz"], 1680.0)
        self.assertEqual(readback["normalized_points"], [61])

    def test_failed_and_partial_writes_are_control_failures(self):
        stock = rows(EXPERIMENTS["repeat_825_+30"]["before"])
        with self.assertRaisesRegex(ControlFailure, "readback is stock"):
            self.session(stock).verify_applied(TrialSpec("vf", "vf-point", (), 10, points={60: 30}), initial=True)
        block = rows(EXPERIMENTS["block_58..62_+30"]["after"])
        spec = TrialSpec("vf", "vf", (), 10, points={58: 30, 59: 30, 60: 30, 61: 30, 62: 30, 63: 30})
        with self.assertRaisesRegex(ControlFailure, "point 63: delta 0"):
            self.session(block).verify_applied(spec)
        wrong = [replace(p, delta_mhz=15.0, frequency_mhz=p.default_mhz + 15) if p.index == 60 else p
                 for p in rows(EXPERIMENTS["825_+15"]["before"])]
        with self.assertRaisesRegex(ControlFailure, "delta 15.0 MHz instead of 30"):
            self.session(wrong).verify_applied(TrialSpec("vf", "vf-point", (), 10, points={60: 30}))

    def test_clamped_lock_point_is_unrepresentable_not_unstable(self):
        session = self.session(rows(EXPERIMENTS["850_-30"]["after"]), lock=850.0)
        with self.assertRaises(Unrepresentable):
            session.verify_applied(TrialSpec("vf", "vf-point", (), 10, points={64: -30}, lock_point=64))
        self.assertTrue(issubclass(Unrepresentable, Inconclusive))

    def test_global_offset_readback(self):
        session = self.session(rows(EXPERIMENTS["global-30"]["after"]), offsets={"core": -30, "memory": 0})
        self.assertEqual(session.verify_applied(TrialSpec("gate", "gate", (), 5, core_mhz=-30))["curve_core_mhz"], -30)


class OperatingPointTests(unittest.TestCase):
    def samples(self, clock, target, bits=8, power=83.0, n=28):
        return [{"voltage_mv": 700.0, "clock_mhz": clock, "target_clock_mhz": target, "power_draw_w": power,
                 "power_limit_w": 220.0, "performance_decrease": {"bits": bits}, "memory_clock_mhz": 6994.0,
                 "pstate": "P0", "workload": "cuda"} for _ in range(n)]

    def test_lock_reason_bit_and_effective_deficit_are_not_limits(self):
        # Trial in campaign 0fbf8f77: 700 mV +15 MHz, 1303.8 of 1320 MHz, bits 8.
        expect = {"voltage_mv": 700.0, "frequency_mhz": 1320.0}
        summary, problem = operating_point(self.samples(1303.817, 1320.0), expect, (1320.0, 1320.0), 220.0)
        self.assertIsNone(problem)
        self.assertAlmostEqual(summary["effective_ratio"], .9877, places=3)

    def test_stretching_and_power_limits(self):
        expect = {"voltage_mv": 700.0, "frequency_mhz": 1320.0}
        _, problem = operating_point(self.samples(1250.0, 1320.0), expect, (1320.0, 1320.0), 220.0)
        self.assertIs(problem[0], CandidateFailure)
        _, problem = operating_point(self.samples(1250.0, 1320.0, power=216.0), expect, (1320.0, 1320.0), 220.0)
        self.assertIs(problem[0], Inconclusive)
        _, problem = operating_point(self.samples(1250.0, 1260.0, bits=2), expect, (1320.0, 1320.0), 220.0)
        self.assertIs(problem[0], Inconclusive)
        self.assertIn("Unreachable", problem[1])

    def test_driver_target_drift_under_load_is_followed_within_bound(self):
        # Campaign 6129d6b4, 875 mV +15: the driver target stepped 1755 -> 1785
        # MHz mid-run at an unchanged voltage; clocks peaked at 1779.2 MHz.
        expect = {"voltage_mv": 700.0, "frequency_mhz": 1755.0}
        drifted = self.samples(1749.9, 1755.0, n=20) + self.samples(1779.156, 1785.0, n=17)
        summary, problem = operating_point(drifted, expect, (1755.0, 1755.0), 220.0)
        self.assertIsNone(problem)
        self.assertEqual(summary["peak_drift_target_mhz"], 1785.0)
        # Clocks above the driver's own target still fail.
        _, problem = operating_point(self.samples(1749.9, 1755.0, n=20) + self.samples(1810.0, 1785.0, n=17),
                                     expect, (1755.0, 1755.0), 220.0)
        self.assertIs(problem[0], ControlFailure)
        # A reported target beyond the measured drift bound still fails.
        _, problem = operating_point(self.samples(1749.9, 1755.0, n=20) + self.samples(1870.0, 1875.0, n=17),
                                     expect, (1755.0, 1755.0), 220.0)
        self.assertIs(problem[0], ControlFailure)

    def test_temperature_drift_of_the_configured_point_is_not_a_failure(self):
        # The default plane fell 15 MHz under load; the driver target followed it.
        expect = {"voltage_mv": 700.0, "frequency_mhz": 1320.0}
        _, problem = operating_point(self.samples(1295.0, 1305.0), expect, (1305.0, 1320.0), 220.0)
        self.assertIsNone(problem)


class HealthReferenceTests(unittest.TestCase):
    """2026-12-07: a stock check after a failed candidate read 68.1 % of the
    session reference. Three identical stock runs of the random-mix ``cuda``
    workload gave 0.258 / 0.236 / 0.107 TFLOPS; GEMM-only runs 2.404 / 2.428 /
    2.416 TFLOPS. The health check uses the deterministic reference per MHz."""

    @staticmethod
    def check(tflops, clock):
        return {"workload": "cuda-check", "throughput_tflops": {"FP32": tflops}, "median_clock_mhz": clock}

    def test_measured_stock_repeats_pass(self):
        from oc_optimize.hardware import health_ratio
        # healthcheck-1..3 (OC Optimize stock runs, 2026-12-07).
        runs = [self.check(2.4259, 1939.96), self.check(2.4715, 1915.60), self.check(2.4668, 1921.03)]
        for stock in runs:
            for reference in runs:
                self.assertGreaterEqual(health_ratio(stock, reference), .97)

    def test_heat_is_credited_but_a_stuck_clock_is_not(self):
        from oc_optimize.hardware import health_ratio
        reference = self.check(2.47, 1950.0)
        self.assertGreaterEqual(health_ratio(self.check(2.40, 1895.0), reference), .97)  # 3 % hotter boost
        self.assertLess(health_ratio(self.check(2.10, 1950.0), reference), .97)  # slower at the same clock
        self.assertLess(health_ratio(self.check(1.90, 1500.0), reference), .97)  # clock stuck low
        # The random-mix workload keeps its raw rate (and is no longer the health reference).
        cuda = {"workload": "cuda", "throughput_tflops": {"FP32": .25}, "median_clock_mhz": 1}
        self.assertEqual(health_ratio(cuda, cuda), 1.0)

    def test_cuda_check_runs_fixed_gemm_work(self):
        from oc_optimize.workloads import WORKLOADS
        args = WORKLOADS["cuda-check"].arguments
        self.assertEqual(args[args.index("--kernel-types") + 1], "gemm")
        self.assertEqual(args[args.index("--kernel-mixture") + 1], "gemm:1")


class SensorLimitTests(unittest.TestCase):
    # Real readbacks, campaign 25-vfdiag: 875 mV point 68 at +105 MHz.
    @staticmethod
    def limits(y, value=90, x=23040, remove=False):
        return [{"curve": {"points": [{"x": x, "y": y}, {"x": x, "y": y}, {"x": x, "y": 1500000}]},
                 "remove_tdp_limit": remove, "value": value}]

    def test_curve_derived_clock_may_follow_the_trial_offset(self):
        from oc_optimize.hardware import sensor_limits_match
        base = self.limits(1725000)
        self.assertTrue(sensor_limits_match(base, self.limits(1785000), 105))
        self.assertTrue(sensor_limits_match(base, self.limits(1725000), 0))
        # More than the trial's own offset, or any protection field, still fails.
        self.assertFalse(sensor_limits_match(base, self.limits(1785000), 45))
        self.assertFalse(sensor_limits_match(base, self.limits(1785000, value=83), 105))
        self.assertFalse(sensor_limits_match(base, self.limits(1785000, x=21248), 105))
        self.assertFalse(sensor_limits_match(base, self.limits(1785000, remove=True), 105))
        self.assertFalse(sensor_limits_match(base, base + base, 105))


class ProfileStepTests(unittest.TestCase):
    def test_profile_never_needs_the_driver_to_lift_a_point(self):
        curve = rows(EXPERIMENTS["repeat_825_+30"]["before"])
        recommendations = [{"index": p.index, "offset_mhz": 150 if p.index == 70 else 0, "source": "measured"}
                           for p in curve]
        built = build_curve(curve, recommendations, 1000, 0)
        targets = [row["target_mhz"] for row in built]
        self.assertTrue(all(b - a <= vfcurve.MAX_STEP_MHZ for a, b in zip(targets, targets[1:], strict=False)))
        self.assertEqual(vfcurve.effective([row["default_mhz"] + row["offset_mhz"] for row in built]), targets)


class EmulatedDriverTests(unittest.TestCase):
    def setUp(self):
        before = rows(EXPERIMENTS["repeat_825_+30"]["before"])
        self.emu = Emulator(curve=[[p.index, p.voltage_mv, p.default_mhz] for p in before])
        self.addCleanup(self.emu.close)

    def test_emulator_reproduces_the_physical_readbacks(self):
        from oc_optimize.nvoc import Authorization, Nvoc

        driver = Nvoc(NVOC, GPU, supervised=True, prefix=PREFIX,
                      authorization=Authorization(core_min_mhz=-30, core_max_mhz=30, point_min_mhz=-90,
                                                  point_max_mhz=90, max_lock_mv=900))
        for name in ("repeat_825_+30", "825_+90", "850_-30", "adj_60+30_61-15", "block_58..62_+30"):
            for point, mhz in EXPERIMENTS[name]["points"].items():
                driver.set_point_offset(int(point), mhz)
            self.assertEqual([[p.index, p.voltage_mv, p.default_mhz, p.frequency_mhz, p.delta_mhz]
                              for p in driver.curve()], EXPERIMENTS[name]["after"], name)
            driver.reset_curve()
        driver.set_point_offset(60, 30)
        driver.set_offset("core", 30)
        self.assertEqual({p.delta_mhz for p in driver.curve()}, {30.0})
        driver.set_offset("core", 0)
        self.assertEqual({p.delta_mhz for p in driver.curve()}, {0.0})


if __name__ == "__main__":
    unittest.main()


class EmulatedCampaignTrialTests(unittest.TestCase):
    """The production trial path on the measured GA104 curve (emulated card)."""

    def setUp(self):
        from emulator_support import STRESSOR, FakeEvents
        from oc_optimize.hardware import journal
        from oc_optimize.nvoc import Authorization, Nvoc
        from oc_optimize.safety import Envelope

        before = rows(EXPERIMENTS["repeat_825_+30"]["before"])
        self.emu = Emulator(curve=[[p.index, p.voltage_mv, p.default_mhz] for p in before])
        self.addCleanup(self.emu.close)
        driver = Nvoc(NVOC, GPU, supervised=True, prefix=PREFIX,
                      authorization=Authorization(point_min_mhz=-60, point_max_mhz=150, max_lock_mv=1000))
        context = journal(self.emu.db)
        db = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        self.session = HardwareSession(db, driver, STRESSOR, envelope=Envelope(), events=FakeEvents(self.emu.state),
                                       stressor_prefix=PREFIX, sleep=lambda _s: None, progress=lambda *_a: None)
        self.session.cooldown_s = 0
        self.session.establish(reference_workloads=("cuda",), seconds=10)

    def vf(self, index, offset):
        from oc_optimize.vf import point_spec

        point = next(p for p in self.session.driver.curve() if p.index == index)
        return self.session.trial(point_spec(point, offset, ("cuda",), 10, None, "vf-screen"))

    def test_positive_offset_that_flattens_neighbours_completes(self):
        for offset in (30, 90):
            record = self.vf(60, offset)
            self.assertEqual(record["outcome"], "passed", record["fault"])
            self.assertIn(61, record["readback"]["normalized_points"])
            self.assertTrue(record["rollback_verified_at"])
        self.assertIn(59, record["readback"]["normalized_points"])  # +90 lifts the lower neighbour too

    def test_negative_offset_uses_supporting_underclocks(self):
        record = self.vf(64, -30)
        self.assertEqual(record["outcome"], "passed", record["fault"])
        self.assertEqual(record["knobs"]["points"], {"64": -30})
        self.assertTrue(record["knobs"]["support_points"])
        self.assertTrue(all(v < 0 for v in record["knobs"]["support_points"].values()))
        self.assertEqual(self.emu.read()["points"], {})


class ClockVoltageSkewTests(unittest.TestCase):
    """Trial 229: the averaged clock and the instantaneous voltage of one sample
    describe different moments under bursty load. 15 of 217 samples read above
    the curve at their own voltage; none does at the highest voltage of the
    clock's averaging window."""

    def setUp(self):
        self.capture = json.loads((Path(__file__).parent /
                                   "fixtures/ga104-profile-clock-voltage-skew.json").read_text())
        self.expect = {"curve": [tuple(p) for p in self.capture["curve"]],
                       "max_voltage_mv": self.capture["max_voltage_mv"]}

    def test_measured_skew_is_not_an_over_curve_failure(self):
        _, problem = operating_point(self.capture["samples"], self.expect, None, 220.0)
        self.assertIsNone(problem)

    def test_clock_above_the_curve_across_the_whole_window_still_fails(self):
        samples = [dict(s) for s in self.capture["samples"]]
        for s in samples[100:104]:
            s["clock_mhz"] = 2200.0 + samples.index(s)  # refreshed, above the 2085 MHz top at any voltage
        _, problem = operating_point(samples, self.expect, None, 220.0)
        self.assertIsNotNone(problem)
        self.assertIn("above the applied V/F curve", problem[1])

    def test_stale_clock_reaches_back_only_over_identical_readings(self):
        from oc_optimize.hardware import window_voltage
        s = [{"clock_mhz": 2000.0, "voltage_mv": 1050.0}, {"clock_mhz": 2075.0, "voltage_mv": 950.0},
             {"clock_mhz": 2075.0, "voltage_mv": 987.5}, {"clock_mhz": 1900.0, "voltage_mv": 900.0}]
        self.assertEqual(window_voltage(s, 2), 1050.0)  # stale: back over sample 1 to its predecessor
        self.assertEqual(window_voltage(s, 3), 987.5)   # refreshed: previous sample only
        self.assertEqual(window_voltage(s, 0), 1050.0)


class VoltageDipTests(unittest.TestCase):
    """Profile trial of 2026-12-24 20:52 UTC: telemetry landed in two ~50 ms load
    pauses, so a 1999 MHz average was judged at 956 mV instead of 1018.75 mV."""

    CURVE = [(956.25, 1965.0), (975.0, 1995.0), (1018.75, 2025.0)]

    def samples(self, **dip):
        steady = {"clock_mhz": 2021.0, "voltage_mv": 1018.75, "power_draw_w": 150.0, "pstate": "P0"}
        return ([dict(steady, clock_mhz=2020.0 + i % 3) for i in range(20)]
                + [dict(steady, voltage_mv=931.25), {**steady, "clock_mhz": 1999.0, "voltage_mv": 956.25, **dip}]
                + [dict(steady, clock_mhz=2010.0 + i % 3) for i in range(20)])

    def judge(self, samples):
        return operating_point(samples, {"curve": self.CURVE}, None, 220.0)[1]

    def test_the_peak_voltage_of_the_interval_is_the_one_the_clock_is_judged_at(self):
        self.assertIsNone(self.judge(self.samples(voltage_peak_mv=1018.75)))

    def test_without_a_measured_peak_the_reading_still_fails(self):
        for dip in ({}, {"voltage_peak_mv": None}, {"voltage_peak_mv": 956.25}):
            self.assertIn("above the applied V/F curve", self.judge(self.samples(**dip))[1])

    def test_a_clock_above_the_curve_at_the_peak_voltage_still_fails(self):
        self.assertIsNotNone(self.judge(self.samples(voltage_peak_mv=1018.75, clock_mhz=2041.0)))

    def test_peak_is_per_interval_and_a_bad_reading_ends_it(self):
        import time
        from oc_optimize.voltpeak import VoltagePeak
        level = [1018.75]
        with VoltagePeak(lambda: level[0], .001) as peak:
            time.sleep(.1)
            self.assertEqual(peak.take(), 1018.75)
            level[0] = 900.0
            time.sleep(.1)
            peak.take()  # may still hold a reading from before the change
            time.sleep(.1)
            self.assertEqual(peak.take(), 900.0)
            level[0] = None
            time.sleep(.1)
            self.assertIsNone(peak.take())
            level[0] = 1000.0
            time.sleep(.1)
            self.assertIsNone(peak.take())
        with VoltagePeak(None) as peak:
            self.assertIsNone(peak.take())


class MemtestDurationTests(unittest.TestCase):
    """memtest_vulkan v0.5.0 ends its standard test ~280 s after launch and idles
    at its prompt; a 300 s window sampled that tail and failed P0 verification
    (trial 186, 2026-12-07). Longer segments are refused before any write."""

    def test_memtest_segment_longer_than_its_standard_test_is_refused(self):
        from oc_optimize.hardware import parse_entry
        self.assertEqual(parse_entry("memtest@240", 30), ("memtest", 240))
        with self.assertRaisesRegex(ValueError, "at most 270"):
            parse_entry("memtest@300", 30)
        self.assertEqual(parse_entry("mixed@1800", 30), ("mixed", 1800))


class VramVerdictTests(unittest.TestCase):
    """Stock VRAM reference of the first alpha.7 gate (trial 4ba5ef93...)."""

    def setUp(self):
        self.capture = json.loads((Path(__file__).parent /
                                   "fixtures/ga104-vram-reference-minor-validations.json").read_text())

    def test_minor_precision_validations_count_as_reference_checks(self):
        from oc_optimize.workloads import WORKLOADS, evaluate

        self.assertEqual(self.capture["verdict"]["precisions"][0]["validations"], 0)
        metrics = evaluate(WORKLOADS["vram"], self.capture["verdict"], "\n".join(self.capture["log"]), 0, 20)
        self.assertGreater(metrics["logged_validations"], 0)
        self.assertGreater(metrics["elements_checked"], 0)

    def test_a_failed_minor_precision_validation_fails_the_workload(self):
        from oc_optimize.workloads import WORKLOADS, evaluate

        log = self.capture["log"] + ["[BF16] validate | abs=9.9e0 | rel=9.9e3 | FAIL"]
        with self.assertRaisesRegex(CandidateFailure, "reference validation failed"):
            evaluate(WORKLOADS["vram"], self.capture["verdict"], "\n".join(log), 0, 20)

    def test_no_checks_at_all_still_fails(self):
        from oc_optimize.workloads import WORKLOADS, evaluate

        log = [line for line in self.capture["log"] if "validate" not in line]
        with self.assertRaisesRegex(CandidateFailure, "No reference computation checks ran"):
            evaluate(WORKLOADS["vram"], self.capture["verdict"], "\n".join(log), 0, 20)


class AfterburnerMemoryTableTests(unittest.TestCase):
    """MSI Afterburner +100 memory programs the memory-domain V/F table, not
    the P0 P-state delta OC Optimize writes (attended capture, 2026-12-06)."""

    def setUp(self):
        capture = json.loads((Path(__file__).parent / "fixtures/ga104-afterburner-memory-100.json").read_text())
        self.table = {row["index"]: row["delta_khz"] / 1000 for row in capture["points"]}
        self.emu = Emulator(memory_table={str(k): v for k, v in self.table.items()})
        self.addCleanup(self.emu.close)

    def test_capture(self):
        self.assertEqual(self.table, {127: 0, 128: 0, 129: 0, 130: 100, 131: 100})

    def test_stock_verification_detects_the_foreign_memory_offset(self):
        from oc_optimize.hardware import verify_stock
        from oc_optimize.nvoc import Nvoc

        driver = Nvoc(NVOC, GPU, prefix=PREFIX)
        with self.assertRaisesRegex(ControlFailure, "Memory-domain V/F table has offsets"):
            verify_stock(driver)
        self.emu.update(memory_table={})
        verify_stock(driver)

    def test_own_memory_offset_fills_the_table_and_is_accepted(self):
        from oc_optimize.hardware import verify_memory_table
        from oc_optimize.nvoc import Nvoc

        # Readback from trial at 17:20:55 UTC: P0 memory +50 -> rows 130/131 +50.
        self.emu.update(memory_table={"130": 50, "131": 50})
        driver = Nvoc(NVOC, GPU, prefix=PREFIX)
        verify_memory_table(driver, 50)
        with self.assertRaisesRegex(ControlFailure, "without a P0 memory offset"):
            verify_memory_table(driver, 0)
        with self.assertRaisesRegex(ControlFailure, "does not match"):
            verify_memory_table(driver, 100)

    def test_memory_units_reads_the_table(self):
        from argparse import Namespace

        from oc_optimize import campaigns

        args = Namespace(db=self.emu.db, nvoc=NVOC, stressor=NVOC, gpu=GPU, afterburner_offset=100,
                         _prefix=PREFIX, _platform_ok=True)
        with unittest.mock.patch.object(campaigns, "Nvoc", lambda path, gpu: __import__(
                "oc_optimize.nvoc", fromlist=["Nvoc"]).Nvoc(path, gpu, prefix=PREFIX)):
            campaigns.memory_units(args)
        from oc_optimize.store import connect
        with connect(self.emu.db) as db:
            payload = json.loads(db.execute("select payload from hardware_result where kind='memory-units'").fetchone()[0])
        self.assertEqual((payload["nvapi_per_afterburner"], payload["source"]),
                         (1.0, "memory-domain V/F table, P0 point"))


class MemtestVulkanTests(unittest.TestCase):
    """memtest_vulkan replaces the stressor work rate for VRAM regressions.
    Fixture: v0.5.0 output captured at stock on the GA104 (100 s, Ctrl+Break)."""

    def setUp(self):
        self.text = (Path(__file__).parent / "fixtures/memtest-vulkan-ga104-stock.txt").read_text()

    def test_stock_output_gives_repeatable_p0_bandwidth(self):
        from oc_optimize import memtest
        result = memtest.metrics(self.text, "NVIDIA GeForce RTX 3070")
        self.assertEqual(result["intervals"], 3)  # the 1 s and 5 s warm-up reports are excluded
        self.assertAlmostEqual(result["bandwidth_gbps"], 360.1 + 382.3, places=3)
        self.assertLess(result["bandwidth_spread"], .003)

    def test_errors_wrong_device_and_short_runs_are_refused(self):
        from oc_optimize import memtest
        bad = self.text.replace("no any errors, testing PASSed.", "memory/gpu ERRORS FOUND, testing finished.")
        with self.assertRaises(CandidateFailure):
            memtest.metrics(bad)
        killed = self.text.replace("memtest_vulkan: no any errors, testing PASSed.",
                                   "memtest_vulkan: early exit during init: Exit code of test process can't be "
                                   "interpreted")
        with self.assertRaises(CandidateFailure):
            memtest.metrics(killed)
        with self.assertRaisesRegex(ControlFailure, "only NVIDIA GPU"):
            memtest.metrics(self.text.replace("Intel(R) UHD Graphics 770", "NVIDIA GeForce RTX 3060"))
        with self.assertRaisesRegex(ControlFailure, "not the target"):
            memtest.metrics(self.text, "NVIDIA GeForce RTX 4090")
        short = "\n".join(line for line in self.text.splitlines() if "30.0" not in line)
        with self.assertRaisesRegex(ControlFailure, "too briefly"):
            memtest.metrics(short)

    def test_stressor_work_rate_never_decides_a_vram_regression(self):
        # Alpha.7 scan 2: +50 passed every integrity check but was rejected at
        # 0.31x the stock work rate (a 60 s randomized mixture against a 20 s
        # reference). Without memtest the scan checks integrity only.
        from oc_optimize import vram
        reference = {"workload": "vram", "work_rate": {"FP32": 1.0e9}}
        probe = {"workload": "vram", "work_rate": {"FP32": 0.31e9}}
        baseline = SimpleNamespace(reference={"vram": reference}, stock_memory_mhz=7001)
        trials = []

        def trial(spec):
            trials.append(spec)
            return {"id": f"t{len(trials)}", "outcome": "passed", "fault": None, "results": {"vram": probe}}

        session = SimpleNamespace(baseline=baseline, trial=trial)
        config = vram.VramConfig(max_mhz=100, step_mhz=50, soak_minutes=5)
        result = vram.characterize_memory(session, config, "c", {"clock_ratio": 1.0}, progress=lambda _m: None)
        self.assertEqual(result["screened_stable_mhz"], 100)
        self.assertNotIn("throughput_regression", [p["outcome"] for p in result["probes"]])
        self.assertTrue(result["throughput_check"].startswith("none"))
        self.assertEqual(trials[0].workloads, ("vram",))
        with self.assertRaises(ValueError):
            vram.VramConfig(max_mhz=100, screen_seconds=30, memtest=True)

    @unittest.skipUnless(os.name == "nt", "process groups and job objects are Windows-only")
    def test_emulated_memtest_trial_stops_on_ctrl_break_and_measures(self):
        from emulator_support import MEMTEST, STRESSOR, FakeEvents
        from oc_optimize import memtest
        from oc_optimize.hardware import TrialSpec, journal
        from oc_optimize.nvoc import Authorization, Nvoc
        from oc_optimize.safety import Envelope
        emu = Emulator()
        self.addCleanup(emu.close)
        driver = Nvoc(NVOC, GPU, supervised=True, prefix=PREFIX,
                      authorization=Authorization(memory_min_mhz=0, memory_max_mhz=200))
        context = journal(emu.db)
        db = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        session = HardwareSession(db, driver, STRESSOR, envelope=Envelope(), events=FakeEvents(emu.state),
                                  stressor_prefix=PREFIX, sleep=lambda _s: None, progress=lambda *_a: None,
                                  memtest_program=(PREFIX, MEMTEST, memtest.sha256(MEMTEST)))
        session.cooldown_s = 0
        # The P0 verification needs >= 80 % contiguous P0 among post-warm-up
        # samples. At .01 a 40 s trial lasted 0.4 s: ~4 samples under CPU load,
        # so the one taken before the emulated memtest reached P0 failed it
        # (deterministically when the machine was busy). .05 gives ~2 s and a
        # realistic sample count; the backend check itself is unchanged.
        session.time_scale = .05
        session.establish(reference_workloads=("vram", "memtest"), seconds=10)
        stock = session.baseline.reference["memtest"]["bandwidth_gbps"]
        record = session.trial(TrialSpec("t", "memory", ("memtest",), 40, memory_mhz=140,
                                         expect={"memory_mhz": 7141}))
        self.assertEqual(record["outcome"], "passed", record["fault"])
        self.assertAlmostEqual(record["results"]["memtest"]["bandwidth_gbps"] / stock, 1.02, places=3)
        self.assertEqual(record["memtest_sha256"], memtest.sha256(MEMTEST))
        self.assertIsNone(emu.read()["load"])
        with self.assertRaisesRegex(ValueError, "at least 40"):
            session.trial(TrialSpec("t", "memory", ("memtest",), 20, memory_mhz=50))
