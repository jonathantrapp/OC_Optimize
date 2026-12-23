"""Test-only emulation of cli-stressor-cuda-rs (verdict JSON and Vulkan FPS lines)."""

import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gpu  # noqa: E402


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--gpu-uuid")
    parser.add_argument("--duration", type=float)
    parser.add_argument("--json-out")
    parser.add_argument("--vulkan-only", action="store_true")
    parser.add_argument("--vulkan", action="store_true")
    parser.add_argument("--verify-slab", action="store_true")
    parser.add_argument("--kernel-types")
    parser.add_argument("--kernel-mixture", default="")
    parser.add_argument("--profile")
    args, _ = parser.parse_known_args()
    # Native rule: a mixture (the low-vram profile's is gemm/memcpy/memset unless
    # --kernel-mixture overrides it) may only name kernels in --kernel-types.
    mixture = args.kernel_mixture or ("gemm:0.4,memcpy:0.2,memset:0.4" if args.profile == "low-vram" else "")
    enabled = (args.kernel_types or "gemm,memcpy,memset").split(",")
    for kind in (item.split(":")[0] for item in mixture.split(",") if item.strip() and not args.vulkan_only):
        if kind not in enabled:
            print(f"Invalid kernel mixture argument: kernel type {kind} is not included in --kernel-types",
                  file=sys.stderr)
            sys.exit(2)
    path = os.environ["FAKE_GPU_STATE"]
    scale = float(os.environ.get("FAKE_TIME_SCALE", ".05"))
    light = args.kernel_types and args.vulkan and not args.verify_slab
    kind = "light" if light else "vulkan" if args.vulkan_only else "vram" if args.kernel_types else "mixed" if args.vulkan else "cuda"
    run_s = max(.6, args.duration * scale)
    with gpu.State(path) as state:
        state["load"] = {"kind": kind, "until": time.time() + run_s + 1, "pid": os.getpid()}
        faults = dict(state["faults"])
    if faults.get("hang_stressor"):
        time.sleep(3600)
    end = time.time() + run_s
    failure = None
    frames = 0
    while time.time() < end:
        time.sleep(min(.1, max(0, end - time.time())))
        frames += 1
        with gpu.State(path) as state:
            failure = failure or gpu.unstable(state)
            if failure and faults.get("reset_on_unstable"):
                # A driver reset (TDR): settings revert, an event is logged.
                state.update(offsets={"core": 0, "memory": 0}, points={}, lock=None, load=None)
                state["events"] += 1
                print("CUDA_ERROR_LAUNCH_FAILED: unspecified launch failure")
                sys.exit(1)
        if args.vulkan or args.vulkan_only:
            print(f"[VKGFX-H] {frames * .1:6.1f}s | {250.0 - (25 if failure else 0):6.1f} fps (4.00 ms/frame) | msaa=1x")
    with gpu.State(path) as state:
        memory = state["offsets"]["memory"]
        edc_start = state["memory_max"] - state["memory_edc_window"]
        state["load"] = None
        if "post_load_curve" in state:
            state["curve"] = state["post_load_curve"]
    if args.vulkan_only:
        sys.exit(1 if failure else 0)
    base = 5.0e9 * (1 + memory * .0001)
    if kind in ("vram", "mixed") and memory > edc_start:
        base *= 1 - (memory - edc_start) * .0004  # error-correction replay cost
    errors = 1 if failure else 0
    verdict = {
        "stressor": "cli-stressor-cuda-rs", "result": "fail" if errors else "pass",
        "classification": "detector_error" if errors else "none", "device": "Emulated GPU",
        "duration_s": args.duration, "self_test": {"passed": True, "checks": []},
        "precisions": [{
            "precision": "fp32", "supported": True, "iterations": 10, "total_flops": 1, "elapsed_s": args.duration,
            "compute_s": args.duration, "tflops": 12.5, "validations": 4, "validation_failures": 0,
            "max_abs_error": 0.0, "max_rel_error": 0.0, "first_error": None, "first_error_at_s": None,
            "detectors": {"total_errors": errors, "mismatches": errors, "nonfinite": 0, "elements_checked": 4096},
            "elements_produced": int(base * args.duration),
        }],
        "coverage": .5, "confidence_pct": 50, "verify_config": {"enabled": True},
    }
    with open(args.json_out, "w", encoding="utf-8") as handle:
        json.dump(verdict, handle)
    print("VERDICT_JSON:" + json.dumps({"result": verdict["result"]}))
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
