import tempfile
import unittest
from argparse import Namespace

from oc_optimize import benchmark
from oc_optimize.benchmark import POOL, Bench, hypervolume, make_chip, physics, run_benchmark, truth


class BenchmarkTests(unittest.TestCase):
    def test_every_strategy_respects_the_budget_and_never_repeats(self):
        chip = make_chip("mid-peak", 0)
        for name, runner in benchmark.RUNNERS.items():
            with self.subTest(strategy=name):
                bench = Bench(chip, .005, 18, 0)
                runner(bench)
                settings = [s for s, *_ in bench.history]
                self.assertEqual(len(settings), 18)
                self.assertEqual(len(set(settings)), 18)
                self.assertTrue(set(settings) <= set(POOL))

    def test_chips_are_deterministic_and_have_a_stable_optimum(self):
        self.assertEqual(make_chip("flat", 3), make_chip("flat", 3))
        for family in benchmark.FAMILIES:
            known = truth(make_chip(family, 1))
            self.assertGreaterEqual(known["performance"], physics(benchmark.STOCK)[0])

    def test_hypervolume(self):
        self.assertEqual(hypervolume([(2, 1), (1, 2)], (0, 0)), 3)
        self.assertEqual(hypervolume([(2, 1), (1, 1)], (0, 0)), 2)
        self.assertEqual(hypervolume([(-1, 5)], (0, 0)), 0)

    def test_metrics_are_measured_not_assumed(self):
        runs = run_benchmark(seeds=1, budget=12, families=("flat",), noises=(0.0,))
        self.assertEqual({r["strategy"] for r in runs}, set(benchmark.STRATEGIES))
        for run in runs:
            self.assertTrue(0 <= run["performance_regret_pct"] <= 100)
            self.assertTrue(0 <= run["unstable_fraction"] <= 1)
        overall = benchmark.summarize(runs)
        lines = benchmark.conclusions(overall, benchmark.summarize(runs, ("noise", "strategy")))
        self.assertTrue(any("GP" in line for line in lines))

    def test_command_writes_reports(self):
        with tempfile.TemporaryDirectory() as folder:
            payload = benchmark.command(Namespace(seeds=1, budget=10, quick=True, out=folder))
            self.assertEqual(payload["mode"], "SIMULATED")


if __name__ == "__main__":
    unittest.main()
