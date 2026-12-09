import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from emulator_support import GPU, NVOC, PREFIX, Emulator

from oc_optimize import diagnostics
from oc_optimize.model import ScanError
from oc_optimize.nvoc import Nvoc


class DiagnosticExportTests(unittest.TestCase):
    def setUp(self):
        self.emu = Emulator()
        self.addCleanup(self.emu.close)
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.out = Path(self.folder.name) / "diag.json"

    def export(self, **kwargs):
        driver = Nvoc(NVOC, GPU, prefix=PREFIX)
        data = diagnostics.collect(driver, samples=3, sleep=lambda _s: None, **kwargs)
        return driver, data

    def test_export_is_read_only_classified_and_carries_no_uuid(self):
        before = self.emu.read()
        driver, data = self.export()
        diagnostics.write(data, self.out, driver.gpu)
        text = self.out.read_text()
        self.assertNotIn(GPU[4:].lower(), text.lower())
        self.assertEqual(data["gpu"]["ref"], diagnostics.pseudonym(GPU))
        self.assertEqual(data["mode"], "EMULATED")
        self.assertEqual(data["support"]["level"], "validated")
        self.assertEqual(len(data["telemetry"]["samples"]), 3)
        self.assertTrue(data["vf_curve"])
        self.assertFalse(data["safety"]["emergency_stop_latched"])
        after = self.emu.read()
        for key in ("offsets", "points", "lock", "boost", "power_limit_w"):
            self.assertEqual(before[key], after[key], key)
        json.loads(text)

    def test_identity_is_an_allowlist(self):
        info = {"name": "NVIDIA GeForce RTX 4070", "serial_number": "1234567890", "board_number": "x",
                "bus": {"location": "0000:01:00.0"}, "driver_version": "617.42"}
        identity = diagnostics._identity(info)
        self.assertEqual(set(identity), {"name", "driver_version"})

    def test_a_private_value_refuses_the_export(self):
        driver, data = self.export()
        data["note"] = f"probe {GPU}"
        with self.assertRaisesRegex(ScanError, "refused"):
            diagnostics.write(data, self.out, driver.gpu)
        self.assertFalse(self.out.exists())
        data["note"] = str(Path.home() / "x")  # JSON-escaped path form
        with self.assertRaisesRegex(ScanError, "refused"):
            diagnostics.write(data, self.out, driver.gpu)

    def test_short_user_names_match_whole_words_only(self):
        with patch.object(diagnostics, "_private_strings", return_value={"dev"}):
            self.assertEqual(diagnostics.leaks('{"text": "device"}', GPU), [])
            self.assertEqual(diagnostics.leaks('{"user": "dev"}', GPU), ["dev"])

    def test_a_supervised_connection_is_refused(self):
        driver = Nvoc(NVOC, GPU, prefix=PREFIX, supervised=True)
        with self.assertRaisesRegex(ScanError, "read-only"):
            diagnostics.collect(driver, samples=1, sleep=lambda _s: None)

    def test_other_boards_export_as_read_only_with_reasons(self):
        info = {"name": "NVIDIA GeForce RTX 4070", "codename": "AD104", "arch": {"arch": {"AD100": "AD104"}},
                "driver_version": "617.42",
                "bus": {"bus": {"PciExpress": {"ids": {"device_id": 0x278610DE, "subsystem_id": 0x00000000}}}}}
        driver = Nvoc(NVOC, GPU, prefix=PREFIX)
        with patch.object(Nvoc, "identity", return_value=info):
            data = diagnostics.collect(driver, samples=1, sleep=lambda _s: None)
        self.assertEqual(data["support"]["level"], "read-only")
        self.assertFalse(data["support"]["writes_allowed"])
        self.assertTrue(data["support"]["reasons"])


if __name__ == "__main__":
    unittest.main()
