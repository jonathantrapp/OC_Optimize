"""Capability-based compatibility assessment: every domain, Stage R grouping,
and that nothing here can enable writes or count synthetic evidence."""

import copy
import inspect
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from emulator_support import GPU, NVOC, PREFIX, Emulator

from oc_optimize import compat, diagnostics
from oc_optimize.devices import READ_ONLY, classify
from oc_optimize.nvoc import Nvoc


class CompatCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        emu = Emulator()
        try:
            cls.emulated = diagnostics.collect(Nvoc(NVOC, GPU, prefix=PREFIX), samples=10, sleep=lambda _s: None,
                                               native={"emulated": True})
        finally:
            emu.close()

    def hardware(self, boot="boot-a", **changes):
        """A copy labelled as a hardware readback (test data for the rules)."""
        export = copy.deepcopy(self.emulated)
        export["mode"] = "HARDWARE_READBACK"
        export["native"] = {"manifest_ok": True, "interface_ok": True}
        export["system"]["boot_ref"] = boot
        for key, value in changes.items():
            export[key] = value
        return export

    def domain(self, export, name):
        return compat.assess(export)["domains"][name]


class DomainTests(CompatCase):
    def test_a_clean_hardware_export_passes_every_domain(self):
        report = compat.assess(self.hardware())
        self.assertEqual({k: v["status"] for k, v in report["domains"].items()},
                         dict.fromkeys(compat.DOMAINS, "pass"))
        self.assertTrue(report["counts_as_evidence"])
        self.assertFalse(report["writes_enabled"])

    def test_vf_topology(self):
        export = self.hardware()
        export["vf_curve"][5]["default_mhz"] = 10.0
        self.assertEqual(self.domain(export, "vf_topology")["status"], "fail")   # falls with voltage
        export = self.hardware()
        export["vf_curve"][-1]["default_mhz"] += 7   # off the 15 MHz grid
        self.assertEqual(self.domain(export, "vf_topology")["status"], "fail")
        export = self.hardware(vf_curve=self.emulated["vf_curve"][:3])
        self.assertEqual(self.domain(export, "vf_topology")["status"], "fail")
        self.assertEqual(self.domain(self.hardware(vf_curve=[]), "vf_topology")["status"], "missing")

    def test_a_table_beyond_the_lock_ceiling_is_normal(self):
        # The validated RTX 3070 FE reports 450-1237.5 mV; the emulator mirrors that span.
        volts = [p["voltage_mv"] for p in self.emulated["vf_curve"]]
        self.assertGreater(max(volts), 1100)
        self.assertEqual(self.domain(self.hardware(), "vf_topology")["status"], "pass")

    def test_nvapi_controls(self):
        offsets = {"p0_offsets_mhz": {"core": 60, "memory": 0}, "voltage_boost": {"voltage_boost_percent": 0}}
        self.assertEqual(self.domain(self.hardware(offsets=offsets), "nvapi_controls")["status"], "fail")
        offsets = {"p0_offsets_mhz": {"core": 0, "memory": 0}, "voltage_boost": {"voltage_boost_percent": 50}}
        self.assertEqual(self.domain(self.hardware(offsets=offsets), "nvapi_controls")["status"], "fail")
        offsets = {"p0_offsets_mhz": {"error": "ControlFailure"}, "voltage_boost": {"voltage_boost_percent": 0}}
        self.assertEqual(self.domain(self.hardware(offsets=offsets), "nvapi_controls")["status"], "missing")
        export = self.hardware(native={"manifest_ok": False, "interface_ok": True})
        self.assertEqual(self.domain(export, "nvapi_controls")["status"], "fail")

    def drop_sample_key(self, key):
        export = self.hardware()
        for sample in export["telemetry"]["samples"]:
            sample.pop(key)
        return export

    def test_memory_domains(self):
        self.assertEqual(self.domain(self.drop_sample_key("memory_clock_mhz"), "memory_domains")["status"], "missing")
        export = self.hardware()
        export["gpu"]["identity"].pop("ram_maker")
        self.assertEqual(self.domain(export, "memory_domains")["status"], "missing")

    def test_effective_clock(self):
        self.assertEqual(self.domain(self.drop_sample_key("target_clock_mhz"), "effective_clock")["status"], "missing")
        export = self.hardware()
        export["telemetry"]["samples"][0]["clock_mhz"] = 400.0   # 1.9 x the 210 MHz target
        self.assertEqual(self.domain(export, "effective_clock")["status"], "fail")

    def test_sensors(self):
        self.assertEqual(self.domain(self.drop_sample_key("power_draw_w"), "sensors")["status"], "missing")
        export = self.hardware()
        export["telemetry"]["samples"][0]["core_c"] = 150.0
        self.assertEqual(self.domain(export, "sensors")["status"], "fail")
        no_hotspot = self.domain(self.drop_sample_key("hotspot_c"), "sensors")
        self.assertEqual(no_hotspot["status"], "pass")   # noted, not required
        self.assertIn("cannot be enforced", next(c for c in no_hotspot["checks"] if "hotspot" in c["check"])["detail"])
        export = self.hardware()
        export["telemetry"]["samples"] = export["telemetry"]["samples"][:4]
        self.assertEqual(self.domain(export, "sensors")["status"], "missing")

    def test_board_constraints(self):
        export = self.hardware()
        export["telemetry"]["samples"][3]["power_limit_w"] = 150.0
        self.assertEqual(self.domain(export, "board_constraints")["status"], "fail")
        export = self.hardware(safety={"emergency_stop_latched": True})
        self.assertEqual(self.domain(export, "board_constraints")["status"], "fail")

    def test_not_an_export_is_rejected(self):
        with self.assertRaises(ValueError):
            compat.assess({"schema": "something-else"})


class StageRTests(CompatCase):
    def groups(self, *exports):
        return compat.stage_r([(compat.assess(e), compat.identity_key(e)) for e in exports])

    def test_two_passing_hardware_exports_from_two_boots_make_a_candidate(self):
        [group] = self.groups(self.hardware("boot-a"), self.hardware("boot-b"))
        self.assertTrue(group["candidate_ready"], group["blockers"])
        self.assertFalse(group["writes_enabled"])

    def test_one_boot_or_one_export_is_not_enough(self):
        [group] = self.groups(self.hardware("boot-a"), self.hardware("boot-a"))
        self.assertFalse(group["candidate_ready"])
        [group] = self.groups(self.hardware("boot-a"))
        self.assertFalse(group["candidate_ready"])

    def test_synthetic_exports_never_count(self):
        emulated = [copy.deepcopy(self.emulated) for _ in range(3)]
        for i, export in enumerate(emulated):
            export["system"]["boot_ref"] = f"boot-{i}"
            export["native"] = {"manifest_ok": True, "interface_ok": True}
        report = compat.assess(emulated[0])
        self.assertFalse(report["counts_as_evidence"])
        self.assertIn("never counts", report["evidence_note"])
        [group] = self.groups(*emulated)
        self.assertFalse(group["candidate_ready"])
        self.assertEqual(group["synthetic_exports_ignored"], 3)
        [group] = self.groups(self.hardware("boot-a"), *emulated)
        self.assertFalse(group["candidate_ready"], "one real boot plus synthetic exports is still one boot")

    def test_a_failing_domain_in_any_hardware_export_blocks(self):
        bad = self.hardware("boot-c", offsets={"p0_offsets_mhz": {"core": 30, "memory": 0},
                                               "voltage_boost": {"voltage_boost_percent": 0}})
        [group] = self.groups(self.hardware("boot-a"), self.hardware("boot-b"), bad)
        self.assertFalse(group["candidate_ready"])
        self.assertTrue(any("nvapi_controls" in b for b in group["blockers"]))

    def test_a_different_driver_is_a_different_identity(self):
        other = self.hardware("boot-b")
        other["gpu"]["identity"]["driver_version"] = "999.99"
        self.assertEqual(len(self.groups(self.hardware("boot-a"), other)), 2)


class NeverWritesTests(CompatCase):
    def test_the_assessment_has_no_write_path(self):
        import ast

        tree = ast.parse(inspect.getsource(compat))
        imported = {(node.module, alias.name) for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)
                    for alias in node.names}
        imported |= {(alias.name, None) for node in ast.walk(tree) if isinstance(node, ast.Import)
                     for alias in node.names}
        self.assertEqual(imported, {("json", None), ("pathlib", "Path"), ("devices", "ARCHITECTURES")})
        names = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}
        names |= {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
        for forbidden in ("Nvoc", "supervised", "TARGETS", "set_offset", "apply", "write_record", "authorization"):
            self.assertNotIn(forbidden, names)

    def test_a_perfect_report_does_not_change_classification(self):
        info = {"name": "NVIDIA GeForce RTX 4070", "arch": {"arch": {"AD100": "AD104"}}, "driver_version": "617.42",
                "bus": {"bus": {"PciExpress": {"ids": {"device_id": 0x278610DE, "subsystem_id": 0x12345678}}}}}
        before = classify(info)
        [group] = compat.stage_r([(compat.assess(self.hardware(b)), "same") for b in ("boot-a", "boot-b")])
        self.assertTrue(group["candidate_ready"])
        self.assertEqual(classify(info), before)
        self.assertEqual(before.level, READ_ONLY)
        self.assertFalse(before.writes_allowed)


class CommandTests(CompatCase):
    def test_command_line_report(self):
        with tempfile.TemporaryDirectory() as folder:
            paths = []
            for boot in ("boot-a", "boot-b"):
                path = Path(folder) / f"{boot}.json"
                path.write_text(json.dumps(self.hardware(boot)))
                paths.append(path)
            out = Path(folder) / "report.json"
            compat.command(SimpleNamespace(exports=paths, json=out))
            data = json.loads(out.read_text())
            self.assertTrue(data["stage_r"][0]["candidate_ready"])
            self.assertTrue(all(r["writes_enabled"] is False for r in data["exports"]))


class BootRefTests(unittest.TestCase):
    def test_same_boot_same_ref_and_no_raw_time(self):
        a = diagnostics.boot_ref("gpu-x", now=1_000_000.0)
        b = diagnostics.boot_ref("gpu-x", now=1_000_000.0 + 0.2)
        self.assertEqual(a, b)
        self.assertRegex(a, r"^boot-[0-9a-f]{12}$")
        self.assertNotEqual(a, diagnostics.boot_ref("gpu-y", now=1_000_000.0))


if __name__ == "__main__":
    unittest.main()
