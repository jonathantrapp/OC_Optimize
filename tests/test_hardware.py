import json
import tempfile
import unittest
from pathlib import Path
from subprocess import CompletedProcess
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from oc_optimize.hardware import (
    EXPECTED_PCI,
    EXPECTED_SUBSYSTEM,
    hardware_scan,
    journal,
    measure_trial,
    restore,
    validate_verdict,
    verify_target,
)
from oc_optimize.model import ScanError
from oc_optimize.nvoc import (
    INTERFACE,
    Nvoc,
    hardware_check,
    parse_envelope,
    telemetry,
    telemetry_fault,
)
from oc_optimize.store import Journal

GPU = "GPU-12345678-abcd-1234-abcd-1234567890ab"


def envelope(command, output, extra=()):
    return json.dumps({
        "function": command, "ok": True, "backend": "nvapi",
        "results": [{"ok": True, "backend": "nvapi", "output": output}, *extra],
    })


def verdict():
    return {
        "stressor": "cli-stressor-cuda-rs", "result": "pass", "duration_s": 30,
        "verify_config": {"enabled": True}, "self_test": {"passed": True},
        "precisions": [{
            "precision": "fp32", "supported": True, "first_error": None, "validation_failures": 0,
            "tflops": 5.2, "validations": 4,
            "detectors": {"total_errors": 0, "mismatches": 0, "nonfinite": 0, "elements_checked": 1500},
        }],
    }


class NvocTests(unittest.TestCase):
    def test_envelope_requires_exactly_one_target_and_correct_command(self):
        self.assertEqual(parse_envelope(envelope("get-uuid", GPU), "get-uuid"), GPU)
        with self.assertRaises(ScanError):
            parse_envelope(envelope("get-uuid", GPU, [{}]), "get-uuid")
        with self.assertRaises(ScanError):
            parse_envelope(envelope("get-uuid", GPU), "get-status")

    def test_guarded_adapter_rejects_unpatched_binary_and_unsafe_write(self):
        with tempfile.TemporaryDirectory() as folder, patch("oc_optimize.nvoc.subprocess.run") as run:
            path = Path(folder) / "nvoc-cli.exe"
            path.touch()
            run.return_value = CompletedProcess([], 0, "plain NVOC", "")
            with self.assertRaisesRegex(ScanError, "interface patch"):
                Nvoc(path, GPU)
            run.return_value = CompletedProcess([], 0, INTERFACE + "\n", "")
            nvoc = Nvoc(path, GPU)
            with self.assertRaises(ScanError):
                nvoc.set_offset("core", 15)
            with self.assertRaises(ValueError):
                nvoc.read("set-public-tgp-percent", "109")
            self.assertEqual(run.call_args.kwargs["env"]["OC_OPTIMIZE_GUARDED"], "read-only")

    def test_offset_uses_nvapi_exact_p0_and_command_echo(self):
        with tempfile.TemporaryDirectory() as folder, patch("oc_optimize.nvoc.subprocess.run") as run:
            path = Path(folder) / "nvoc-cli.exe"
            path.touch()
            run.side_effect = [
                CompletedProcess([], 0, INTERFACE, ""),
                CompletedProcess([], 0, envelope("set-pstate-global-freq-offset", {"applied": True, "offset_mhz": 15}), ""),
            ]
            nvoc = Nvoc(path, GPU, supervised=True)
            with self.assertRaises(ScanError):
                nvoc.set_offset("core", 45)
            nvoc.set_offset("core", 15)
            self.assertEqual(run.call_args.args[0][1:], [
                "--nvapi", "--gpu", GPU, "--output", "json", "--no-color", "set-pstate-global-freq-offset",
                "--domain", "core", "--pstate", "P0", "15",
            ])

    def test_readback_uses_khz_and_does_not_trust_a_set_ack(self):
        with tempfile.TemporaryDirectory() as folder, patch("oc_optimize.nvoc.subprocess.run") as run:
            path = Path(folder) / "nvoc-cli.exe"
            path.touch()
            run.side_effect = [
                CompletedProcess([], 0, INTERFACE, ""),
                CompletedProcess([], 0, envelope("get-pstate-global-freq-offset", {"pstate": "P0", "offset_khz": 0}), ""),
            ]
            with self.assertRaisesRegex(ScanError, "expected 15000"):
                Nvoc(path, GPU, supervised=True).verify_offsets(15, 0)

    def test_telemetry_prefers_classified_sensor_and_stops_at_limit(self):
        status = {"sensors": [[{"target": "Gpu"}, 62], [{"channel_type": 0}, 72.0],
                              [{"channel_type": 1, "target": "Gpu"}, 95.0]],
                  "clocks": {"Graphics": 1920000, "Memory": 7000000},
                  "power_limit_w": 220, "power_draw_w": 208.5}
        sample = telemetry(status)
        self.assertEqual(sample["core_c"], 72)
        self.assertEqual(sample["hotspot_c"], 95)
        self.assertIn("Hotspot", telemetry_fault(sample))
        self.assertIn("disappeared", telemetry_fault({**sample, "hotspot_c": None}, require_hotspot=True))
        self.assertIn("Board power", telemetry_fault({**sample, "power_limit_w": 240}))

    def test_hardware_check_rejects_non_windows_before_starting_a_binary(self):
        with patch("oc_optimize.nvoc.platform.system", return_value="Linux"), patch("oc_optimize.nvoc.Nvoc") as nvoc:
            with self.assertRaisesRegex(ScanError, "Windows x64"):
                hardware_check(SimpleNamespace())
            nvoc.assert_not_called()


class SupervisedTests(unittest.TestCase):
    def test_identity_requires_the_pinned_driver_and_founders_board(self):
        info = {
            "arch": {"arch": {"GA100": "GA104"}}, "name": "NVIDIA GeForce RTX 3070",
            "ram_type": "GDDR6", "ram_maker": "Samsung", "physical_frame_buffer": 8388608,
            "bus": {"bus": {"PciExpress": {"ids": {"device_id": EXPECTED_PCI, "subsystem_id": EXPECTED_SUBSYSTEM}}}},
            "driver_version": "617.42",
        }
        self.assertEqual(verify_target(info)["driver_version"], "617.42")
        with self.assertRaises(ScanError):
            verify_target({**info, "driver_version": "621.01"})

    def test_workload_requires_validation_and_clean_detector_counters(self):
        self.assertEqual(validate_verdict(verdict(), 30), {"fp32": 5.2})
        for field, value in (("validations", 0), ("validation_failures", 1), ("first_error", "driver lost")):
            report = verdict()
            report["precisions"][0][field] = value
            with self.assertRaises(ScanError):
                validate_verdict(report, 30)
        report = verdict()
        report["precisions"][0]["detectors"]["mismatches"] = 1
        with self.assertRaisesRegex(ScanError, "detector"):
            validate_verdict(report, 30)

    def test_rollback_only_writes_original_domain_then_reads_both(self):
        driver = Mock()
        baseline = {key: None for key in ("voltage_boost", "sensor_limits", "power_limits", "overvolt", "vfp_locks")}
        baseline["pstate_deltas"] = {"P0": {"Graphics": 0, "Memory": 0}}
        driver.read.return_value = baseline
        restore(driver, {"domain": "memory", "offset_mhz": 100, "baseline_settings": baseline})
        driver.set_offset.assert_called_once_with("memory", 0)
        driver.verify_offsets.assert_called_once_with(0, 0)

    def test_partial_joint_write_rolls_back_each_attempted_domain(self):
        baseline = {
            "voltage_boost": 0, "sensor_limits": [], "power_limits": [], "overvolt": [], "vfp_locks": {},
            "pstate_deltas": {"P0": {"Graphics": 0, "Memory": 0}},
        }
        raw = {"sensors": [[{"target": "Gpu"}, 40]], "power_limit_w": 220, "power_draw_w": 22}
        driver = Mock(gpu=GPU)
        driver.read.side_effect = lambda command: raw if command == "get-status" else baseline
        def set_offset(domain, value):
            if domain == "memory" and value:
                raise ScanError("write failed")

        driver.set_offset.side_effect = set_offset

        with tempfile.TemporaryDirectory() as folder, journal(Path(folder) / "windows.sqlite3") as db:
            with (
                patch("oc_optimize.hardware.verify_target", return_value={}),
                patch("oc_optimize.hardware.verify_baseline", return_value=(baseline, telemetry(raw))),
                patch("oc_optimize.hardware.driver_event_cursor", return_value=100),
                patch("oc_optimize.hardware.workload", return_value={"throughput_tflops": {"fp32": 5.0}}),
                self.assertRaisesRegex(ScanError, "write failed"),
            ):
                measure_trial(db, driver, Path(folder) / "mock.exe", 30, 15, 100)
            self.assertEqual(driver.set_offset.call_args_list, [
                call("core", 15), call("memory", 100), call("memory", 0), call("core", 0),
            ])
            self.assertEqual(Journal(db).hardware_trials()[0]["state"], "rejected")

    def test_campaign_orders_independent_domains_before_joint_and_confirmation(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)
            stressor = path / "mock.exe"
            stressor.touch()
            args = SimpleNamespace(
                supervised=True, seconds=20, joint_trials=2, nvoc=stressor, gpu=GPU, stressor=stressor,
                db=path / "windows.sqlite3", out=path / "result.json", resume=None,
            )
            settings = {"power_limits": [], "sensor_limits": [], "voltage_boost": 0}
            sample = {"core_c": 65, "hotspot_c": 82}
            phases = []

            def measure(_db, _driver, _stressor, seconds, core, memory, **kwargs):
                phases.append((kwargs["phase"], seconds))
                stock = {"mean_board_w": 185, "throughput_tflops": {"fp32": 5.0}}
                candidate = {
                    "mean_board_w": 185 + core / 30,
                    "throughput_tflops": {"fp32": 5.0 + core / 100 + memory / 1000},
                }
                return {"stock": stock, "candidate": candidate, "candidate_samples": [sample]}

            with (
                patch("oc_optimize.hardware.require_windows"),
                patch("oc_optimize.hardware.Nvoc") as nvoc,
                patch("oc_optimize.hardware.verify_target", return_value={}),
                patch("oc_optimize.hardware.verify_baseline", return_value=(settings, sample)),
                patch("oc_optimize.hardware.measure_trial", side_effect=measure),
                patch("builtins.print"),
            ):
                nvoc.return_value.read.return_value = {"points": []}
                hardware_scan(args)
            self.assertEqual(phases[:7], [
                ("reference", 20), ("core", 20), ("core", 20), ("memory", 20), ("memory", 20),
                ("joint", 20), ("joint", 20),
            ])
            self.assertTrue(all(pair == ("confirm", 40) for pair in phases[7:]))
            self.assertEqual(json.loads(args.out.read_text())["mode"], "HARDWARE_MEASURED")


if __name__ == "__main__":
    unittest.main()
