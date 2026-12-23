"""Stress workloads built on the pinned upstream stressor, and their verdicts.

Coverage and what each verdict can and cannot detect:

* ``cuda``   CUDA GEMM/int/reduction mix with CPU-reference validation and
             ride-on-load detectors. Throughput: TFLOPS per precision.
* ``vram``   CUDA memory kernels (memcpy/memset/transpose/elementwise) with the
             address-walk VRAM slab enlarged to 60 % of the verify pool and
             1 s resident-pattern checks, while a light Vulkan render keeps a
             graphics context active. Throughput: stressor work rate
             (elements per compute-second), a bandwidth *proxy*.
* ``vulkan`` Headless Vulkan render load (FurMark-style). Detects device loss
             and engine errors and reports FPS. It has no pixel-correctness
             check, so it cannot detect silent rendering artifacts.
* ``light``  One CUDA memory kernel with a small Vulkan render: low power, so the
             card runs at the top of the V/F curve instead of the power limit.
* ``mixed``  CUDA validation and the Vulkan render load concurrently.
* ``cuda-check`` GEMM-only CUDA with validation: a fixed amount of work per
             run, so its TFLOPS (per MHz of effective clock) is the stock
             health reference after a failed candidate. ``cuda`` TFLOPS is not:
             its random kernel mix makes the GEMM share of a run vary.
* ``memtest`` Optional operator-supplied memtest_vulkan (see ``memtest.py``):
             Vulkan VRAM pattern test in P0. Throughput: median written +
             checked GB/s per 30 s interval, repeatable within 0.3 %; the
             only workload whose throughput is fit for VRAM regression checks.
"""

import re
from dataclasses import dataclass, field
from statistics import median

from . import memtest
from .model import finite_number
from .safety import CandidateFailure, ControlFailure

# Reference validations the stressor logs per precision, including the minor
# precisions (FP16/BF16/TF32) its kernel mixture picks, which the verdict's
# per-precision rows do not count: "[FP16] validate | abs=... | rel=... | OK".
VALIDATION = re.compile(r"^\[(\w+)\] validate \|.*\|\s*(\S+)\s*$", re.MULTILINE)
FPS = re.compile(r"\[VKGFX-H\]\s+[\d.]+s\s+\|\s+([\d.]+)\s+fps")
ANSI = re.compile(r"\x1b\[[0-9;]*m")


@dataclass(frozen=True)
class Workload:
    name: str
    arguments: tuple
    env: dict = field(default_factory=dict)
    verdict: bool = True
    graphics: bool = False
    description: str = ""
    program: str = "stressor"
    min_seconds: int = 3
    max_seconds: int = 3600

    def command(self, gpu, seconds, verdict_path):
        args = ["--gpu-uuid", gpu[4:], "--duration", str(seconds), *self.arguments]
        if self.verdict:
            args += ["--json-out", str(verdict_path)]
        return args


CUDA_BASE = ("--profile", "low-vram", "--precisions", "fp32", "--validate-interval", "3", "--verify-slab")
# The low-vram profile's own kernel_mixture weights gemm, which the stressor
# rejects once --kernel-types excludes it, so the mixture is always passed
# explicitly and derived from the same kernel list.
VRAM_KERNELS = ("memcpy", "memset", "transpose", "elementwise")
WORKLOADS = {
    "cuda": Workload("cuda", CUDA_BASE, description="CUDA compute with reference validation"),
    "vram": Workload(
        "vram",
        ("--profile", "low-vram", "--precisions", "fp32", "--kernel-types", ",".join(VRAM_KERNELS),
         "--kernel-mixture", ",".join(f"{kind}:1" for kind in VRAM_KERNELS),
         "--verify-slab", "--verify-resident-interval", "1", "--validate-interval", "3",
         "--vulkan", "--vulkan-width", "640", "--vulkan-height", "360", "--vulkan-iters", "16",
         "--vulkan-shells", "2", "--vulkan-particles", "0"),
        env={"NVOC_VERIFY_SLAB_PCT": "60"}, graphics=True,
        description="VRAM integrity: address-walk slab and resident patterns",
    ),
    # Stock-health reference: GEMM only, so every run executes the same work
    # (1470 iterations in 20 s on GA104) and TFLOPS repeats within ~1 %. The
    # ``cuda`` mix picks kernels at random and counts only GEMM FLOPs, so its
    # TFLOPS swung 0.107-0.259 between identical stock runs (2026-12-07).
    "cuda-check": Workload("cuda-check", ("--profile", "low-vram", "--precisions", "fp32", "--validate-interval", "3",
                                          "--kernel-types", "gemm", "--kernel-mixture", "gemm:1"),
                           min_seconds=20, description="Deterministic GEMM-only stock throughput reference"),
    "vulkan": Workload("vulkan", ("--vulkan-only", "--vulkan"), verdict=False, graphics=True,
                       description="Vulkan graphics render load"),
    # Top clock at low power, as in a game when load drops. Measured on GA104 /
    # 617.42 (2026-12-23) on a curve capped at 1935 MHz: 1930 MHz at about 115 W.
    # A small Vulkan render alone drops to P3 (780 MHz); the CUDA kernel holds
    # the clocks up.
    "light": Workload("light", ("--profile", "low-vram", "--precisions", "fp32", "--kernel-types", "memset",
                                "--kernel-mixture", "memset:1", "--validate-interval", "3", "--vulkan",
                                "--vulkan-width", "640", "--vulkan-height", "360", "--vulkan-iters", "16",
                                "--vulkan-shells", "2", "--vulkan-particles", "0"),
                      graphics=True, description="Low-power load at the top of the curve"),
    "mixed": Workload("mixed", (*CUDA_BASE, "--vulkan"), graphics=True,
                      description="CUDA validation with concurrent Vulkan rendering"),
    "memtest": Workload("memtest", (), verdict=False, program="memtest", min_seconds=memtest.MIN_SECONDS,
                        max_seconds=memtest.MAX_SECONDS,
                        description="memtest_vulkan VRAM pattern test with P0 bandwidth"),
}


def fps_values(text):
    return [float(value) for value in FPS.findall(ANSI.sub("", text))]


def logged_validations(clean):
    """(passed, failed) reference validations in the stressor log."""
    results = [status for _, status in VALIDATION.findall(clean)]
    return sum(status == "OK" for status in results), [status for status in results if status != "OK"]


def validate_verdict(report, expected_duration, logged_ok=0):
    """CUDA verdict to throughput metrics; raises CandidateFailure on errors."""
    try:
        if report["stressor"] != "cli-stressor-cuda-rs":
            raise ControlFailure("Unexpected stressor verdict producer")
        if report.get("self_test") is None or report["self_test"]["passed"] is not True:
            raise CandidateFailure(f"CUDA detector self-test failed ({report.get('classification')})")
        if report["verify_config"]["enabled"] is not True:
            raise ControlFailure("CUDA verification was disabled")
        if report["duration_s"] != expected_duration:
            raise ControlFailure("CUDA verdict duration differs from the request")
        results = [row for row in report["precisions"] if row["supported"] is True]
        if not results:
            raise CandidateFailure("No supported precision produced a result")
        for row in results:
            if row["first_error"] is not None or row["validation_failures"] != 0:
                raise CandidateFailure(f"Computational validation or runtime failure: {row['first_error']}")
            detector = row["detectors"]
            if any(detector[key] != 0 for key in ("total_errors", "mismatches", "nonfinite")):
                raise CandidateFailure("CUDA error detector reported memory or computation errors")
            if not finite_number(row["tflops"]) or row["tflops"] <= 0:
                raise CandidateFailure("Throughput unavailable")
        if report["result"] != "pass":
            raise CandidateFailure(f"Stressor verdict {report['result']} ({report.get('classification')})")
        # A short VRAM run can validate only the mixture's minor precisions;
        # those logged checks count. Zero checks of any kind is not a pass.
        if sum(row["validations"] for row in results) + logged_ok == 0:
            raise CandidateFailure("No reference computation checks ran")
        if sum(row["detectors"]["elements_checked"] for row in results) == 0:
            raise CandidateFailure("No detector coverage")
        return {
            "throughput_tflops": {row["precision"]: row["tflops"] for row in results},
            "work_rate": {
                row["precision"]: row.get("elements_produced", 0) / row["compute_s"]
                for row in results if finite_number(row.get("compute_s")) and row["compute_s"] > 0
            },
            "coverage": report.get("coverage"),
            "elements_checked": sum(row["detectors"]["elements_checked"] for row in results),
        }
    except (KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
        raise CandidateFailure(f"Inconclusive or malformed CUDA verdict: {exc}") from exc


def output_tail(clean, lines=12, limit=1500):
    """The stressor's last output lines, for failures without a verdict."""
    tail = "\n".join([line.rstrip() for line in clean.splitlines() if line.strip()][-lines:])
    return f"\n--- stressor output (last lines) ---\n{tail[-limit:]}" if tail else " (no stressor output)"


def evaluate(workload, verdict, text, returncode, seconds, gpu_name=None):
    """Return workload metrics or raise CandidateFailure/ControlFailure."""
    metrics = {"workload": workload.name}
    clean = ANSI.sub("", text)
    if workload.program == "memtest":
        # Its exit status after Ctrl+Break is not documented: the printed
        # verdict and per-interval checks decide.
        return {**metrics, **memtest.metrics(clean, gpu_name)}
    if "[FATAL] Vulkan" in clean or "[VulkanGfx] Thread crashed" in clean:
        raise CandidateFailure("Vulkan engine reported a device or render error")
    if workload.verdict:
        if verdict is None:
            raise CandidateFailure(f"Stressor produced no verdict (exit {returncode}){output_tail(clean)}")
        passed, failed = logged_validations(clean)
        if failed:
            raise CandidateFailure(f"Stressor reference validation failed ({len(failed)}: {failed[:3]})")
        metrics.update(validate_verdict(verdict, seconds, passed))
        metrics["logged_validations"] = passed
    if workload.graphics:
        values = fps_values(clean)
        if not values:
            detail = output_tail(clean) if verdict is None else ""
            raise CandidateFailure(f"Vulkan render load reported no frames{detail}")
        metrics["fps"] = median(values)
        metrics["fps_samples"] = len(values)
    if returncode != 0:
        detail = output_tail(clean) if verdict is None else ""
        raise CandidateFailure(f"Stressor exited with status {returncode}{detail}")
    return metrics


def primary_rate(metrics):
    """A single comparable throughput number for regressions: memtest_vulkan
    bandwidth, the memory work rate for VRAM workloads (a noisy proxy, not
    used for VRAM regression checks), TFLOPS for compute, FPS for graphics."""
    if metrics.get("workload") == "memtest":
        return metrics["bandwidth_gbps"]
    if metrics.get("workload") == "vram" and metrics.get("work_rate"):
        return sum(metrics["work_rate"].values())
    if metrics.get("throughput_tflops"):
        return sum(metrics["throughput_tflops"].values())
    return metrics.get("fps")
