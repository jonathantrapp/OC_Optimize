"""Regressions from the GA104 stock CUDA readbacks and gate review."""
import json
import unittest
from dataclasses import replace
from pathlib import Path

from emulator_support import Emulator
from oc_optimize import campaigns
from oc_optimize.gate import select_underclock_point
from oc_optimize.hardware import operating_point, verify_curve_rows
from oc_optimize.nvoc import VfPoint
from oc_optimize.safety import ControlFailure
from oc_optimize.store import connect


def captures():
    fixture = json.loads((Path(__file__).parent / "fixtures/ga104-stock-cuda.json").read_text())
    return [[VfPoint(**dict(zip(fixture["columns"], values, strict=True))) for values in fixture[stage]]
            for stage in ("before", "after")]


class StockReadbackTests(unittest.TestCase):
    def test_gate_selects_a_representable_underclock_on_both_measured_curves(self):
        before, after = captures()
        stock_rows = [vars(p) for p in before]
        point, lower = select_underclock_point(after, stock_rows, -30)
        self.assertNotEqual(point.index, 64)
        self.assertGreaterEqual(point.frequency_mhz - 30, lower.frequency_mhz)
        self.assertGreaterEqual(before[point.index].frequency_mhz - 30, before[lower.index].frequency_mhz)
        # Row captured from the failed attended 850 mV trial: the driver lifts
        # a lowered point to its lower neighbour (alpha.7 probes). That is
        # legitimate normalization, explained by the readback itself.
        actual = VfPoint(64, 850, 1680, 1695, -30)
        verify_curve_rows([after[63], actual, after[65]])
        with self.assertRaisesRegex(ControlFailure, "Unexplained"):
            verify_curve_rows([after[63], VfPoint(64, 850, 1695, 1695, -30), after[65]])

    def test_gate_refuses_a_gap_available_only_before_warmup(self):
        initial = [VfPoint(63, 843.75, 1680, 1680, 0), VfPoint(64, 850, 1710, 1710, 0)]
        warm = [initial[0], VfPoint(64, 850, 1695, 1695, 0)]
        with self.assertRaisesRegex(ControlFailure, "No stock V/F point"):
            select_underclock_point(warm, [vars(p) for p in initial], -30)
        with self.assertRaisesRegex(ControlFailure, "No stock V/F point"):
            select_underclock_point(initial, [vars(p) for p in warm], -30)
        self.assertEqual(select_underclock_point(warm, [vars(p) for p in initial], -15)[0].index, 64)

    def test_real_stock_transition_through_reference_trial(self):
        before, after = captures()
        self.assertEqual(len(before), 127)
        self.assertEqual(sum(a != b for a, b in zip(before, after, strict=True)), 81)
        self.assertTrue(all(a.delta_mhz == b.delta_mhz == 0 for a, b in zip(before, after, strict=True)))
        def table(points):
            return [[p.index, p.voltage_mv, p.default_mhz] for p in points]
        emu = Emulator(curve=table(before), post_load_curve=table(after))
        self.addCleanup(emu.close)
        campaigns.stock_test(emu.args(workloads=["cuda"], seconds=10))
        evidence = emu.output()
        self.assertTrue(evidence["passed"])
        trial, = evidence["trials"]
        self.assertEqual((trial["outcome"], trial["attempted"]), ("passed", []))
        self.assertTrue(trial["rollback_verified_at"])
        with connect(emu.db) as db:
            self.assertEqual(db.execute("select count(*) from hardware_gate").fetchone()[0], 0)
        self.assertEqual(emu.read()["curve"], table(after))

    def test_zero_delta_cannot_hide_a_configured_clock_change(self):
        _, points = captures()
        points[75] = replace(points[75], frequency_mhz=points[75].frequency_mhz + 15)
        with self.assertRaisesRegex(ControlFailure, "V/F point"):
            verify_curve_rows(points)

    def test_memory_calibration_accepts_idle_teardown_and_rejects_p2_and_internal_idle(self):
        def summary(states):
            samples = [dict(workload="vram", pstate=s, voltage_mv=900, clock_mhz=1800,
                            memory_clock_mhz={"P0": 7001, "P2": 6801, "P8": 405}[s]) for s in states]
            return operating_point(samples, None)[0]
        self.assertEqual(summary(["P0"] * 11 + ["P8"])["p0_memory_mhz"], 7001)
        for state in ("P2", "P8"):
            self.assertNotIn("p0_memory_mhz", summary(["P0"] * 8 + [state] + ["P0"] * 3))
