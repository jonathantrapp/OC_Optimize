"""Unit tests for hardware control, safety and recovery logic (no hardware)."""

import json
import tempfile
import unittest
from dataclasses import asdict, replace
from pathlib import Path
from subprocess import CompletedProcess, TimeoutExpired
from types import SimpleNamespace
from unittest.mock import patch

from oc_optimize.hardware import (
    EXPECTED_PCI,
    EXPECTED_SUBSYSTEM,
    PROTECTION_KEYS,
    Baseline,
    HardwareSession,
    TrialSpec,
    curve_target,
    operating_point,
    parse_entry,
    verify_target,
)
from oc_optimize.hwwatchdog import WatchdogCore
from oc_optimize.model import ScanError
from oc_optimize.nvoc import (
    INTERFACE,
    Authorization,
    Nvoc,
    VfPoint,
    hardware_check,
    parse_curve,
    parse_envelope,
    telemetry,
    voltage_lock_mv,
)
from oc_optimize.budget import validation_seconds
from oc_optimize.profiles import build_curve, validation_plan
from oc_optimize.safety import (
    CandidateFailure,
    ControlFailure,
    DriverReset,
    Envelope,
    Inconclusive,
    LimitStop,
    classify,
    raise_for_telemetry,
    telemetry_fault,
)
from oc_optimize.search import Bracket
from oc_optimize.vf import eligible_points, interpolate, select_bins
from oc_optimize.workloads import WORKLOADS, evaluate, fps_values, validate_verdict

GPU = "GPU-12345678-abcd-1234-abcd-1234567890ab"


def envelope(command, output, extra=()):
    return json.dumps({
        "function": command, "ok": True, "backend": "nvapi",
        "results": [{"ok": True, "backend": "nvapi", "output": output}, *extra],
    })


def sample(**changes):
    base = {"core_c": 60.0, "hotspot_c": 72.0, "power_draw_w": 180.0, "power_limit_w": 220.0,
            "voltage_mv": 900.0, "clock_mhz": 1800.0, "memory_clock_mhz": 7001.0}
    base.update(changes)
    return base


def verdict(duration=30):
    return {
        "stressor": "cli-stressor-cuda-rs", "result": "pass", "duration_s": duration, "classification": "none",
        "verify_config": {"enabled": True}, "self_test": {"passed": True},
        "precisions": [{
            "precision": "fp32", "supported": True, "first_error": None, "validation_failures": 0,
            "tflops": 5.2, "validations": 4, "compute_s": 30.0, "elements_produced": 3000,
            "detectors": {"total_errors": 0, "mismatches": 0, "nonfinite": 0, "elements_checked": 1500},
        }],
    }


class TelemetryValidationTests(unittest.TestCase):
    """The three independent audit findings, plus the rest of the envelope."""

    def test_missing_voltage_is_rejected(self):
        self.assertIn("voltage_mv", telemetry_fault(sample(voltage_mv=None)))
        with self.assertRaises(ControlFailure):
            raise_for_telemetry(sample(voltage_mv=None))

    def test_missing_actual_clock_is_rejected(self):
        self.assertIn("clock_mhz", telemetry_fault(sample(clock_mhz=None)))
        self.assertIn("implausible", telemetry_fault(sample(clock_mhz=0)))

    def test_synthetic_1200_mv_reading_is_rejected(self):
        fault = telemetry_fault(sample(voltage_mv=1200.0))
        self.assertIn("exceeds the 1100 mV ceiling", fault)
        with self.assertRaises(ControlFailure):
            raise_for_telemetry(sample(voltage_mv=1200.0))
        self.assertIn("ceiling", telemetry_fault(sample(voltage_mv=1050.0), Envelope(max_voltage_mv=1000)))

    def test_implausible_and_boolean_readings_are_rejected(self):
        self.assertIn("implausible", telemetry_fault(sample(voltage_mv=12.0)))
        self.assertIn("missing", telemetry_fault(sample(core_c=True)))
        self.assertIn("missing", telemetry_fault(sample(power_draw_w=float("nan"))))
        self.assertIn("memory_clock_mhz", telemetry_fault(sample(memory_clock_mhz=None), require_memory=True))

    def test_valid_telemetry_passes(self):
        self.assertIsNone(telemetry_fault(sample()))
        self.assertIsNone(telemetry_fault(sample(hotspot_c=None)))

    def test_factory_power_limit_must_not_change(self):
        self.assertIn("changed", telemetry_fault(sample(power_limit_w=200.0), factory_limit_w=220.0))
        self.assertIn("envelope", telemetry_fault(sample(power_limit_w=240.0)))
        with self.assertRaises(ControlFailure):
            raise_for_telemetry(sample(power_limit_w=240.0))

    def test_thermal_and_draw_breaches_are_limit_stops(self):
        for changes in ({"core_c": 78.0}, {"hotspot_c": 93.0}, {"power_draw_w": 221.0}):
            with self.subTest(changes=changes), self.assertRaises(LimitStop):
                raise_for_telemetry(sample(**changes))
        self.assertIn("start", telemetry_fault(sample(core_c=71.0), start=True))
        self.assertIn("disappeared", telemetry_fault(sample(hotspot_c=None), require_hotspot=True))

    def test_envelope_cannot_be_raised(self):
        for key, value in (("board_w", 221), ("core_c", 81), ("hotspot_c", 96), ("max_voltage_mv", 1101)):
            with self.subTest(key=key), self.assertRaises(ValueError):
                Envelope(**{key: value})

    def test_failure_classes(self):
        self.assertEqual(classify(CandidateFailure("x")), "unstable")
        self.assertEqual(classify(DriverReset("x")), "driver_reset")
        self.assertEqual(classify(Inconclusive("x")), "inconclusive")
        self.assertEqual(classify(LimitStop("x")), "limit")
        self.assertEqual(classify(ControlFailure("x")), "control_failure")
        self.assertEqual(classify(RuntimeError("x")), "control_failure")
        self.assertEqual(classify(KeyboardInterrupt()), "interrupted")


class FakeProcess:
    """Popen stand-in fed by a CompletedProcess or TimeoutExpired."""

    def __init__(self, result):
        self.result, self.returncode, self.killed = result, None, False

    def communicate(self, timeout=None):
        result = self.result
        if isinstance(result, TimeoutExpired):
            if not self.killed:
                raise TimeoutExpired(result.cmd, result.timeout)
            self.returncode = 1
            decode = lambda b: b.decode() if isinstance(b, bytes) else (b or "")  # noqa: E731
            return decode(result.output), decode(result.stderr)
        self.returncode = result.returncode
        return result.stdout, result.stderr

    def kill(self):
        self.killed = True


def patch_nvoc_run(case):
    """Nvoc._run uses Popen; tests script it through a ``run``-shaped mock whose
    call_args, side_effect and return_value behave like subprocess.run's."""
    from unittest.mock import MagicMock

    run = MagicMock()

    def popen(*args, **kwargs):
        try:
            return FakeProcess(run(*args, **kwargs))
        except TimeoutExpired as exc:
            return FakeProcess(exc)

    patcher = patch("oc_optimize.nvoc.subprocess.Popen", side_effect=popen)
    patcher.start()
    case.addCleanup(patcher.stop)
    return run


class NvocAdapterTests(unittest.TestCase):
    def nvoc(self, folder, responses, **kwargs):
        path = Path(folder) / "nvoc-cli.exe"
        path.touch()
        mock = patch_nvoc_run(self)
        mock.side_effect = [CompletedProcess([], 0, INTERFACE, ""),
                            *[CompletedProcess([], 0, r, "") for r in responses]]
        return Nvoc(path, GPU, **kwargs), mock

    def test_envelope_requires_one_target_and_command(self):
        self.assertEqual(parse_envelope(envelope("get-uuid", GPU), "get-uuid"), GPU)
        with self.assertRaises(ScanError):
            parse_envelope(envelope("get-uuid", GPU, [{}]), "get-uuid")
        with self.assertRaises(ScanError):
            parse_envelope(envelope("get-uuid", GPU), "get-status")

    def test_failed_invocation_keeps_stdout_and_stderr(self):
        cases = (
            CompletedProcess([], 1, "NVAPI access denied", "stderr explanation"),
            CompletedProcess([], 0, '{"ok": false, "error": "NVAPI access denied"}', "stderr explanation"),
            TimeoutExpired([], 8, output=b"NVAPI access denied", stderr=b"stderr explanation"),
        )
        for result in cases:
            with self.subTest(result=result), tempfile.TemporaryDirectory() as folder:
                nvoc, run = self.nvoc(folder, [])
                run.side_effect = [result]
                with self.assertRaises(ControlFailure) as caught:
                    nvoc.read("get-status")
                self.assertIn("stdout:", str(caught.exception))
                self.assertIn("NVAPI access denied", str(caught.exception))
                self.assertIn("stderr: stderr explanation", str(caught.exception))

    def test_previous_interface_is_rejected(self):
        with tempfile.TemporaryDirectory() as folder:
            run = patch_nvoc_run(self)
            path = Path(folder) / "nvoc-cli.exe"
            path.touch()
            run.return_value = CompletedProcess([], 0, "oc-optimize-nvoc/2 " + INTERFACE.split()[1], "")
            with self.assertRaisesRegex(ScanError, "v3 interface"):
                Nvoc(path, GPU)

    def test_read_only_session_cannot_write(self):
        with tempfile.TemporaryDirectory() as folder:
            nvoc, run = self.nvoc(folder, [])
            with self.assertRaises(ControlFailure):
                nvoc.set_offset("core", 15)
            with self.assertRaises(ControlFailure):
                nvoc.unlock()
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.kwargs["env"]["OC_OPTIMIZE_GUARDED"], "read-only")

    def test_writes_are_bounded_by_the_campaign_authorization(self):
        auth = Authorization(core_min_mhz=-30, core_max_mhz=45)
        with tempfile.TemporaryDirectory() as folder:
            nvoc, run = self.nvoc(folder, [envelope("set-pstate-global-freq-offset", {"applied": True, "offset_mhz": 45})],
                                  supervised=True, authorization=auth)
            with self.assertRaises(ControlFailure):
                nvoc.set_offset("core", 60)
            with self.assertRaises(ControlFailure):
                nvoc.set_offset("memory", 100)
            nvoc.set_offset("core", 45)
            self.assertEqual(run.call_args.args[0][1:], [
                "--nvapi", "--gpu", GPU, "--output", "json", "--no-color", "set-pstate-global-freq-offset",
                "--domain", "core", "--pstate", "P0", "45"])

    def test_authorization_stays_inside_native_bounds(self):
        for kwargs in ({"core_max_mhz": 251}, {"memory_max_mhz": 1501}, {"point_min_mhz": -601},
                       {"core_min_mhz": 15}, {"max_lock_mv": 1101}, {"max_lock_mv": 1100.25},
                       {"max_lock_mv": float("nan")}, {"max_lock_mv": True}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                Authorization(**kwargs)

    def test_a_fractional_lock_ceiling_is_exact(self):
        curve = [VfPoint(101, 1081.25, 1980.0, 1980.0, 0.0), VfPoint(102, 1087.5, 1980.0, 1980.0, 0.0)]
        with tempfile.TemporaryDirectory() as folder:
            nvoc, run = self.nvoc(folder, [envelope("set-gpc-volt-lock", {"applied": True, "target": "101"})],
                                  supervised=True, authorization=Authorization(max_lock_mv=1081.25))
            with self.assertRaisesRegex(ControlFailure, "exceeds the authorized 1081.25 mV"):
                nvoc.lock_point(102, curve)
            self.assertEqual(run.call_count, 1)  # only the interface check: no write was sent
            nvoc.lock_point(101, curve)
            self.assertEqual(run.call_count, 2)

    def test_point_writes_and_locks_check_the_driver_curve(self):
        curve = [VfPoint(40, 850.0, 1700.0, 1700.0, 0.0), VfPoint(70, 1150.0, 2000.0, 2000.0, 0.0)]
        auth = Authorization(point_min_mhz=-60, point_max_mhz=60, max_lock_mv=1000)
        with tempfile.TemporaryDirectory() as folder:
            nvoc, run = self.nvoc(folder, [
                envelope("set-public-vftable-point-offset", {"applied": True, "point": 40, "delta_mhz": 30}),
                envelope("set-gpc-volt-lock", {"applied": True, "target": "40"}),
            ], supervised=True, authorization=auth)
            with self.assertRaisesRegex(ControlFailure, "not in the graphics segment"):
                nvoc.set_point_offset(41, 15, curve)
            with self.assertRaisesRegex(ControlFailure, "exceeds the authorized"):
                nvoc.lock_point(70, curve)
            nvoc.set_point_offset(40, 30, curve)
            nvoc.lock_point(40, curve)
            self.assertEqual(run.call_args.args[0][-2:], ["set-gpc-volt-lock", "40"])

    def test_readback_does_not_trust_acknowledgements(self):
        with tempfile.TemporaryDirectory() as folder:
            nvoc, _ = self.nvoc(folder, [
                envelope("get-pstate-global-freq-offset", {"pstate": "P0", "offset_khz": 0}),
                envelope("get-pstate-global-freq-offset", {"pstate": "P0", "offset_khz": 0}),
            ], supervised=True)
            with self.assertRaisesRegex(ControlFailure, "differs"):
                nvoc.verify_offsets(15, 0)

    def test_nvoc_timeout_is_a_control_failure(self):
        import subprocess

        with tempfile.TemporaryDirectory() as folder:
            run = patch_nvoc_run(self)
            path = Path(folder) / "nvoc-cli.exe"
            path.touch()
            run.side_effect = [CompletedProcess([], 0, INTERFACE, ""), subprocess.TimeoutExpired("x", 8)]
            nvoc = Nvoc(path, GPU)
            with self.assertRaisesRegex(ControlFailure, "timeout"):
                nvoc.read("get-status")

    def test_curve_and_lock_parsing(self):
        output = {"points": [
            {"domain": "gpc", "index": 2, "voltage_uv": 712500, "frequency_khz": 1215000,
             "default_frequency_khz": 1200000, "delta_khz": 15000},
            {"domain": "memory", "index": 127, "voltage_uv": 0, "frequency_khz": 7001000,
             "default_frequency_khz": 7001000, "delta_khz": 0},
        ]}
        self.assertEqual(parse_curve(output), [VfPoint(2, 712.5, 1215.0, 1200.0, 15.0)])
        with self.assertRaises(ControlFailure):
            parse_curve({"points": []})
        self.assertIsNone(voltage_lock_mv({}))
        self.assertEqual(voltage_lock_mv({"Voltage": {"lock_value": {"Voltage": 850000}}}), 850.0)
        with self.assertRaises(ControlFailure):
            voltage_lock_mv({"Voltage": {"lock_value": None}})

    def test_telemetry_prefers_effective_clocks_and_reports_voltage(self):
        status = {
            "sensors": [[{"target": "Gpu"}, 62], [{"channel_type": 0}, 72.0], [{"channel_type": 1}, 85.0]],
            "clocks": {"Graphics": 1950000, "Memory": 7001000},
            "effective_clocks": {"Graphics": 1932000, "Memory": 7001000},
            "voltage": 1043750, "power_limit_w": 220, "power_draw_w": 208.5, "pstate": "P0", "vfp_locks": {},
        }
        reading = telemetry(status)
        self.assertEqual((reading["core_c"], reading["hotspot_c"]), (72.0, 85.0))
        self.assertEqual(reading["clock_mhz"], 1932.0)
        self.assertEqual(reading["target_clock_mhz"], 1950.0)
        self.assertEqual(reading["voltage_mv"], 1043.75)
        self.assertIsNone(telemetry({**status, "voltage": None})["voltage_mv"])
        # The requested (target) clock is never accepted in place of the actual clock.
        self.assertIsNone(telemetry({**status, "effective_clocks": None})["clock_mhz"])

    def test_hardware_check_rejects_non_windows_before_starting_a_binary(self):
        with patch("oc_optimize.nvoc.platform.system", return_value="Linux"), patch("oc_optimize.nvoc.Nvoc") as nvoc:
            with self.assertRaisesRegex(ScanError, "Windows x64"):
                hardware_check(SimpleNamespace())
            nvoc.assert_not_called()


class TargetAndWorkloadTests(unittest.TestCase):
    def test_identity_requires_pinned_driver_and_founders_board(self):
        info = {
            "arch": {"arch": {"GA100": "GA104"}}, "name": "NVIDIA GeForce RTX 3070",
            "ram_type": "GDDR6", "ram_maker": "Samsung", "physical_frame_buffer": 8388608,
            "bus": {"bus": {"PciExpress": {"ids": {"device_id": EXPECTED_PCI, "subsystem_id": EXPECTED_SUBSYSTEM}}}},
            "driver_version": "617.42",
        }
        self.assertEqual(verify_target(info)["driver_version"], "617.42")
        with self.assertRaises(ScanError):
            verify_target({**info, "driver_version": "621.01"})
        self.assertEqual(verify_target({**info, "driver_version": "621.01"}, "621.01")["driver_version"], "621.01")

    def test_cuda_verdict_requires_validation_and_clean_detectors(self):
        self.assertEqual(validate_verdict(verdict(), 30)["throughput_tflops"], {"fp32": 5.2})
        self.assertEqual(validate_verdict(verdict(), 30)["work_rate"], {"fp32": 100.0})
        for field, value in (("validations", 0), ("validation_failures", 1), ("first_error", "driver lost")):
            report = verdict()
            report["precisions"][0][field] = value
            with self.subTest(field=field), self.assertRaises(CandidateFailure):
                validate_verdict(report, 30)
        report = verdict()
        report["precisions"][0]["detectors"]["mismatches"] = 1
        with self.assertRaisesRegex(CandidateFailure, "detector"):
            validate_verdict(report, 30)
        report = verdict()
        report["verify_config"]["enabled"] = False
        with self.assertRaises(ControlFailure):
            validate_verdict(report, 30)

    def test_graphics_workloads_need_frames_and_no_engine_error(self):
        lines = "[VKGFX-H]    3.0s |  240.5 fps (4.16 ms/frame) | msaa=1x\n\x1b[0m[VKGFX-H]    6.0s |  250.5 fps"
        self.assertEqual(fps_values(lines), [240.5, 250.5])
        self.assertEqual(evaluate(WORKLOADS["vulkan"], None, lines, 0, 30)["fps"], 245.5)
        with self.assertRaisesRegex(CandidateFailure, "no frames"):
            evaluate(WORKLOADS["vulkan"], None, "", 0, 30)
        with self.assertRaisesRegex(CandidateFailure, "device or render"):
            evaluate(WORKLOADS["vulkan"], None, lines + "\n[FATAL] Vulkan engine reported an error", 1, 30)
        with self.assertRaisesRegex(CandidateFailure, "no verdict"):
            evaluate(WORKLOADS["mixed"], None, lines, 1, 30)
        mixed = evaluate(WORKLOADS["mixed"], verdict(), lines, 0, 30)
        self.assertEqual((mixed["fps"], mixed["throughput_tflops"]["fp32"]), (245.5, 5.2))

    def test_workload_entries_and_transitions(self):
        self.assertEqual(parse_entry("mixed@10", 30), ("mixed", 10))
        self.assertEqual(parse_entry("cuda", 30), ("cuda", 30))
        with self.assertRaises(ValueError):
            parse_entry("furmark@10", 30)
        with self.assertRaises(ValueError):
            parse_entry("idle@1", 30)
        plan = validation_plan({"memory_offset_mhz": 100}, 120, 20)
        self.assertGreaterEqual(plan.count("light@20"), 20)
        for i, entry in enumerate(plan):  # every light segment follows a sudden drop from heavy load
            if entry.startswith("light"):
                self.assertTrue(plan[i - 1].startswith("mixed"), plan[i - 1:i + 1])
        self.assertIn("idle@5", plan)
        self.assertEqual(validation_seconds(120, 20, memory=True), sum(parse_entry(e, 120)[1] for e in plan))
        self.assertIn("vram@120", plan)
        self.assertEqual(plan[-1], "mixed@1200")


class OperatingPointTests(unittest.TestCase):
    def samples(self, n=20, **changes):
        return [sample(**changes) for _ in range(n)]

    def test_locked_bin_in_target_passes(self):
        summary, problem = operating_point(self.samples(voltage_mv=900.0, clock_mhz=1800.0),
                                           {"voltage_mv": 900.0, "frequency_mhz": 1800.0})
        self.assertIsNone(problem)
        self.assertEqual(summary["in_target_fraction"], 1)

    def test_first_sample_after_a_load_change_is_paired_with_the_previous_voltage(self):
        # Measured 2026-12-23: right after a load ended, the next one's first sample read an averaged
        # 1589 MHz with the idle voltage, 668.75 mV.
        curve = {"curve": [(650.0, 1170.0), (900.0, 1920.0), (1050.0, 2115.0)]}
        samples = [sample(voltage_mv=668.75, clock_mhz=1589.0), *self.samples(voltage_mv=1050.0, clock_mhz=2100.0)]
        before = sample(voltage_mv=1050.0, clock_mhz=2080.0)
        self.assertIsNone(operating_point(samples, curve, previous=before)[1])
        self.assertIs(operating_point(samples, curve)[1][0], ControlFailure)
        # Above the curve at the higher voltage too, or a second sample still over it: a failure.
        samples[0]["clock_mhz"] = 2160.0
        self.assertIs(operating_point(samples, curve, previous=before)[1][0], ControlFailure)
        samples[:1] = [sample(voltage_mv=668.75, clock_mhz=1589.0), sample(voltage_mv=668.75, clock_mhz=1580.0)]
        self.assertIs(operating_point(samples, curve, previous=before)[1][0], ControlFailure)

    def test_unreached_bin_is_inconclusive_not_a_pass(self):
        _, problem = operating_point(self.samples(voltage_mv=875.0, clock_mhz=1750.0),
                                     {"voltage_mv": 900.0, "frequency_mhz": 1800.0})
        self.assertIs(problem[0], Inconclusive)

    def test_voltage_above_lock_is_a_control_failure(self):
        _, problem = operating_point(self.samples(voltage_mv=950.0), {"voltage_mv": 900.0, "frequency_mhz": 1800.0})
        self.assertIs(problem[0], ControlFailure)

    def test_clock_above_request_is_a_control_failure(self):
        _, problem = operating_point(self.samples(clock_mhz=1845.0), {"voltage_mv": 900.0, "frequency_mhz": 1800.0})
        self.assertIs(problem[0], ControlFailure)

    def test_clock_stretching_is_instability_unless_limited(self):
        # A 1.7% effective-clock deficit is normal on Ampere (alpha.7); 5% is stretching.
        _, problem = operating_point(self.samples(clock_mhz=1770.0), {"voltage_mv": 900.0, "frequency_mhz": 1800.0})
        self.assertIsNone(problem)
        _, problem = operating_point(self.samples(clock_mhz=1710.0), {"voltage_mv": 900.0, "frequency_mhz": 1800.0})
        self.assertIs(problem[0], CandidateFailure)
        _, problem = operating_point(self.samples(clock_mhz=1710.0, performance_decrease="POWER"),
                                     {"voltage_mv": 900.0, "frequency_mhz": 1800.0})
        self.assertIs(problem[0], Inconclusive)

    def test_memory_clock_must_reach_the_requested_offset(self):
        _, problem = operating_point(self.samples(memory_clock_mhz=6801.0), {"memory_mhz": 7201.0})
        self.assertIs(problem[0], Inconclusive)
        _, problem = operating_point(self.samples(memory_clock_mhz=7201.0), {"memory_mhz": 7201.0})
        self.assertIsNone(problem)

    def test_profile_curve_and_cap(self):
        curve = [(800.0, 1600.0), (900.0, 1700.0)]
        self.assertEqual(curve_target(curve, 905.0), 1700.0)
        self.assertIsNone(curve_target(curve, 700.0))
        _, problem = operating_point(self.samples(voltage_mv=900.0, clock_mhz=1760.0), {"curve": curve})
        self.assertIs(problem[0], ControlFailure)
        _, problem = operating_point(self.samples(voltage_mv=950.0, clock_mhz=1700.0), {"max_voltage_mv": 900.0})
        self.assertIs(problem[0], Inconclusive)


class SearchAndProfileTests(unittest.TestCase):
    def converge(self, limit, low, high, step, hint):
        bracket = Bracket(low, high, step, hint)
        while (value := bracket.next()) is not None:
            bracket.record(value, "pass" if value <= limit else "fail")
        return bracket

    def test_bracket_converges_to_the_grid_boundary(self):
        for limit, low, high, hint in ((100, 0, 150, 0), (40, -150, 150, 60), (-70, -300, 250, 0)):
            with self.subTest(limit=limit, hint=hint):
                bracket = self.converge(limit, low, high, 15, hint)
                self.assertEqual(bracket.stable, limit // 15 * 15)
                self.assertEqual(bracket.status, "bracketed")
        self.assertEqual(self.converge(999, 0, 150, 15, 0).status, "passed to authorized maximum")
        self.assertEqual(self.converge(-999, -60, 60, 15, 0).status, "failed at lower bound")

    def test_inconclusive_probe_ends_the_bin(self):
        bracket = Bracket(0, 150, 15)
        bracket.record(bracket.next(), "inconclusive")
        self.assertIsNone(bracket.next())
        self.assertEqual(bracket.status, "unreachable")

    def test_bins_come_from_the_driver_table(self):
        curve = [VfPoint(i, 650 + i * 6.25, 1200 + i * 9, 1200 + i * 9, 0) for i in range(80)]
        curve.append(VfPoint(200, 700.0, 1300, 1300, 0))  # duplicate voltage, higher index
        points = eligible_points(curve, 700, 1000)
        self.assertTrue(all(700 <= p.voltage_mv <= 1000 for p in points))
        self.assertEqual(len({p.voltage_mv for p in points}), len(points))
        self.assertNotIn(200, {p.index for p in points})
        chosen = select_bins(points, 5)
        self.assertEqual(len(chosen), 5)
        self.assertEqual((chosen[0].voltage_mv, chosen[-1].voltage_mv), (points[0].voltage_mv, points[-1].voltage_mv))
        self.assertTrue({p.index for p in chosen} <= {p.index for p in curve})
        explicit = select_bins(points, 1, (803.0,))
        self.assertEqual(explicit[0].voltage_mv, 800.0)

    def test_interpolation_is_conservative_and_never_extrapolates(self):
        points = [VfPoint(i, 700 + i * 50, 1500 + i * 50, 1500 + i * 50, 0) for i in range(5)]
        results = [SimpleNamespace(index=1, voltage_mv=750, confirmed_offset_mhz=90),
                   SimpleNamespace(index=3, voltage_mv=850, confirmed_offset_mhz=60)]
        rows = {row["index"]: row for row in interpolate(points, results)}
        self.assertEqual(rows[2]["offset_mhz"], 60)
        self.assertIsNone(rows[0]["offset_mhz"])
        self.assertIsNone(rows[4]["offset_mhz"])

    def test_profile_curve_is_monotonic_margined_and_capped(self):
        points = [VfPoint(i, 700 + i * 50, 1500 + i * 60, 1500 + i * 60, 0) for i in range(6)]
        recommendations = [{"index": p.index, "voltage_mv": p.voltage_mv, "default_mhz": p.default_mhz,
                            "offset_mhz": 90 if p.index <= 3 else None, "source": "measured"} for p in points]
        rows = build_curve(points, recommendations, 800.0, 30)
        targets = [row["target_mhz"] for row in rows]
        self.assertEqual(targets, sorted(targets))
        self.assertEqual(rows[2]["target_mhz"], 1500 + 120 + 90 - 30)
        self.assertTrue(all(row["target_mhz"] == rows[2]["target_mhz"] for row in rows[3:]))
        with self.assertRaisesRegex(ScanError, "infeasible"):
            build_curve([*points, VfPoint(9, 1200, 2500, 2500, 0)], recommendations, 700.0, 30)
        # alpha.2: high-voltage points are never assumed unreachable; an
        # infeasible flattening is rejected rather than clamped.
        with self.assertRaisesRegex(ScanError, "infeasible"):
            build_curve([*points, VfPoint(9, 1200, 2500, 2500, 0)], recommendations, 700.0, 30)


class CurveReadbackTests(unittest.TestCase):
    def setUp(self):
        self.stock = [VfPoint(i, 700 + i * 6.25, 1200 + i * 7.5, 1200 + i * 7.5, 0) for i in range(127)]
        self.shifted = [replace(point, frequency_mhz=point.frequency_mhz - 30, delta_mhz=-30)
                        for point in self.stock]
        protection = dict.fromkeys(PROTECTION_KEYS, 0)
        self.driver = SimpleNamespace(curve=lambda: self.shifted, offsets=lambda: {"core": -30, "memory": 0},
                                      lock_mv=lambda: None, read=lambda _command: protection)
        self.session = HardwareSession(None, self.driver, "stressor")
        self.session.baseline = Baseline({}, protection, [asdict(point) for point in self.stock], {}, 220.0)
        self.spec = TrialSpec("gate", "gate", (), 5, core_mhz=-30)

    def test_full_coupled_curve_and_p0_offset_match(self):
        self.assertEqual(self.session.verify_applied(self.spec, initial=True)["curve_core_mhz"], -30)

    def test_mismatched_p0_fails_even_with_correct_curve(self):
        self.driver.offsets = lambda: {"core": 0, "memory": 0}
        with self.assertRaisesRegex(ControlFailure, "P0 offset readback"):
            self.session.verify_applied(self.spec)

    def test_partial_shift_wrong_frequency_and_missing_point_fail(self):
        variants = (
            self.shifted[:-1] + self.stock[-1:],
            self.shifted[:-1] + [replace(self.shifted[-1], frequency_mhz=self.stock[-1].frequency_mhz)],
            self.shifted[:-1],
        )
        for curve in variants:
            with self.subTest(last_point=curve[-1]), patch.object(self.driver, "curve", return_value=curve):
                with self.assertRaisesRegex(ControlFailure, "V/F point"):
                    self.session.verify_applied(self.spec)

    def test_coupled_curve_cannot_revert_to_independent_readback_mid_trial(self):
        self.driver.curve = lambda: self.stock
        with self.assertRaisesRegex(ControlFailure, "V/F point readback"):
            self.session.verify_applied(self.spec, curve_core_mhz=-30)


class WatchdogCoreTests(unittest.TestCase):
    class Driver:
        def __init__(self, reading=None, fail=False):
            self.reading = reading or sample()
            self.fail = fail
            self.calls = []

        def status(self):
            if self.fail:
                raise ControlFailure("nvoc timeout")
            return self.reading

        def unlock(self):
            self.calls.append("unlock")

        def reset_curve(self):
            self.calls.append("reset")

        def set_offset(self, domain, value):
            self.calls.append((domain, value))

        def offsets(self):
            return {"core": 0, "memory": 0}

        def curve(self):
            return [VfPoint(1, 800, 1500, 1500, 0)]

        def lock_mv(self):
            return None

    def core(self, driver, now):
        return WatchdogCore(driver, Envelope(), 220.0, 5.0, False, clock=lambda: now[0])

    def test_idle_watchdog_does_nothing(self):
        now = [0.0]
        self.assertIsNone(self.core(self.Driver(), now).check())

    def test_heartbeat_loss_and_deadline_trip_and_roll_back(self):
        now = [0.0]
        driver = self.Driver()
        core = self.core(driver, now)
        core.arm("t", None, 100.0)
        now[0] = 4.0
        self.assertIsNone(core.check())
        now[0] = 10.0
        kind, reason = core.check()
        self.assertEqual((kind, reason), ("control", "controller heartbeat lost"))
        result = core.trip(kind, reason)
        self.assertTrue(result["verified"])
        self.assertEqual(driver.calls, ["unlock", "reset", ("memory", 0), ("core", 0)])
        core.arm("t", None, 5.0)
        now[0] = 12.0
        core.beat()
        self.assertEqual(core.check(), ("control", "trial exceeded its deadline"))

    def test_envelope_breaches_are_classified(self):
        now = [0.0]
        core = self.core(self.Driver(sample(core_c=79.0)), now)
        core.arm("t", None, 100.0)
        self.assertEqual(core.check()[0], "limit")
        core = self.core(self.Driver(sample(voltage_mv=1200.0)), now)
        core.arm("t", None, 100.0)
        self.assertEqual(core.check()[0], "control")

    def test_repeated_telemetry_loss_trips(self):
        now = [0.0]
        core = self.core(self.Driver(fail=True), now)
        core.arm("t", None, 100.0)
        self.assertIsNone(core.check())
        self.assertIsNone(core.check())
        self.assertIn("telemetry unavailable", core.check()[1])

    def test_unverified_rollback_is_reported_as_control_failure(self):
        now = [0.0]
        driver = self.Driver()
        driver.offsets = lambda: {"core": 15, "memory": 0}
        core = self.core(driver, now)
        core.arm("t", None, 100.0)
        result = core.trip("limit", "Core reached the 78 °C stop threshold")
        self.assertFalse(result["verified"])
        self.assertEqual(result["kind"], "control")


class ThreeDMarkImportTests(unittest.TestCase):
    XML = ("<?xml version='1.0'?><result><SteelNomadScore>3021</SteelNomadScore>"
           "<SteelNomadGraphicsScore>3021.5</SteelNomadGraphicsScore><name>x</name></result>")

    def test_import_is_hardware_measured_and_idempotent(self):
        from oc_optimize.history import import_3dmark
        from oc_optimize.store import Journal, connect

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "r.xml"
            path.write_text(self.XML)
            with connect(Path(folder) / "db.sqlite3") as db:
                count, row = import_3dmark(db, path, "Steel Nomad", "cap-900mV")
                self.assertEqual((count, row["score"], row["provenance"]), (1, 3021.0, "hardware-measured"))
                self.assertEqual(import_3dmark(db, path, "Steel Nomad", "cap-900mV")[0], 0)
                self.assertEqual(Journal(db).historical()[0]["configuration"], "cap-900mV")

    def test_ambiguous_or_hostile_exports_are_refused(self):
        from oc_optimize.history import scores_from_3dmark

        self.assertEqual(scores_from_3dmark(self.XML), {"SteelNomadScore": 3021.0, "SteelNomadGraphicsScore": 3021.5})
        with self.assertRaises(ValueError):
            scores_from_3dmark("<!DOCTYPE x [<!ENTITY a 'b'>]><r><Score>&a;</Score></r>")
        from oc_optimize.history import import_3dmark
        from oc_optimize.store import connect

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "r.xml"
            path.write_text("<r><AScore>1</AScore><BScore>2</BScore></r>")
            with connect(Path(folder) / "db.sqlite3") as db, self.assertRaisesRegex(ValueError, "--score-tag"):
                import_3dmark(db, path, "Steel Nomad", "x")


class ConsoleTests(unittest.TestCase):
    def test_cli_survives_a_legacy_windows_console_code_page(self):
        import io

        from oc_optimize.__main__ import main

        buffer = io.BytesIO()
        stream = io.TextIOWrapper(buffer, encoding="cp1252", errors="strict")
        with patch("sys.stdout", stream):
            self.assertEqual(main(["estimate", "--voltage-points", "2"]), 0)
            print("Profile cap-900mV: passed \u2192 tier daily-candidate")
            stream.flush()
        self.assertIn(b"passed ? tier", buffer.getvalue())


if __name__ == "__main__":
    unittest.main()
