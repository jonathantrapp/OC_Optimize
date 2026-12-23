"""Regression tests for the first RTX 3070 hardware run of 0.1.0-alpha.2.

The stock VRAM reference exited 2 without a verdict: the low-vram profile's
kernel_mixture names gemm, which the VRAM workload's --kernel-types excludes,
and the native stressor rejects that. The emulator now applies the same rule.
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from oc_optimize.safety import CandidateFailure
from oc_optimize.workloads import VRAM_KERNELS, WORKLOADS, evaluate

FAKE = Path(__file__).resolve().parents[1] / "oc_optimize" / "emulator" / "fake_stressor.py"
ERROR = "Invalid kernel mixture argument: kernel type GEMM is not included in --kernel-types"


def option(args, name):
    return args[args.index(name) + 1]


def run_fake(args):
    with tempfile.TemporaryDirectory() as folder:
        env = {**os.environ, "FAKE_GPU_STATE": str(Path(folder) / "missing.json")}
        return subprocess.run([sys.executable, str(FAKE), *args], capture_output=True, text=True, env=env,
                              timeout=30)


class VramKernelMixture(unittest.TestCase):
    def test_mixture_names_exactly_the_selected_kernel_types(self):
        args = WORKLOADS["vram"].arguments
        kinds = option(args, "--kernel-types").split(",")
        mixture = dict(item.split(":") for item in option(args, "--kernel-mixture").split(","))
        self.assertEqual(kinds, list(VRAM_KERNELS))
        self.assertEqual(list(mixture), kinds)
        self.assertTrue(all(float(weight) > 0 for weight in mixture.values()))

    def test_emulator_rejects_the_alpha2_arguments_like_the_native_stressor(self):
        old = [item for item in WORKLOADS["vram"].arguments]
        at = old.index("--kernel-mixture")
        del old[at:at + 2]
        result = run_fake(["--gpu-uuid", "x", "--duration", "1", *old])
        self.assertEqual(result.returncode, 2)
        self.assertIn("is not included in --kernel-types", result.stderr)


class NoVerdictKeepsStressorOutput(unittest.TestCase):
    def test_no_verdict_failure_carries_the_native_error(self):
        text = "\x1b[31mStarting\x1b[0m\n\x1b[31m" + ERROR + "\x1b[0m\n"
        for name in ("cuda", "vram", "mixed"):
            with self.assertRaises(CandidateFailure) as caught:
                evaluate(WORKLOADS[name], None, text, 2, 30)
            self.assertIn("no verdict (exit 2)", str(caught.exception))
            self.assertIn(ERROR, str(caught.exception))
            self.assertNotIn("\x1b", str(caught.exception))

    def test_vulkan_only_failure_carries_the_native_error(self):
        with self.assertRaisesRegex(CandidateFailure, "no frames.*\n.*\nInvalid Vulkan GPU selection"):
            evaluate(WORKLOADS["vulkan"], None, "Invalid Vulkan GPU selection: no match", 2, 30)

    def test_empty_output_is_reported_as_such(self):
        with self.assertRaisesRegex(CandidateFailure, "no stressor output"):
            evaluate(WORKLOADS["cuda"], None, "", 1, 30)


if __name__ == "__main__":
    unittest.main()
