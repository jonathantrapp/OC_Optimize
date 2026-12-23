"""A safety check that did not pass says which step stopped, why, and what to try."""

import json
import os
import sqlite3
import tempfile
import unittest
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from oc_optimize_gui.gate_hint import DEFAULT_ADVICE, INTERRUPTED, gate_failure_note  # noqa: E402
from oc_optimize_gui.services.journal import JournalReader  # noqa: E402


def gate(*steps):
    return {"passed": False, "steps": list(steps)}


class GateFailureNoteTests(unittest.TestCase):
    def test_hotspot_stop_at_stock_suggests_cooling(self):
        note = gate_failure_note(gate(
            {"name": "stock baseline and references", "ok": True},
            {"name": "voltage-point lock under load", "ok": False,
             "error": "Gate trial ended limit: Hotspot reached the 93 °C stop threshold"}))
        self.assertTrue(note.startswith("Failed at “voltage-point lock under load”: "
                                        "Hotspot reached the 93 °C stop threshold. "))
        self.assertIn("fans to 100 %", note)
        self.assertNotIn("Gate trial ended", note)

    def test_warm_start_suggests_cooling_down_first(self):
        note = gate_failure_note(gate({"name": "stock baseline and references", "ok": False,
                                       "error": "Hotspot reached the 85 °C start threshold"}))
        self.assertIn("already too warm to start", note)

    def test_power_limit_change_points_at_other_tools(self):
        note = gate_failure_note(gate({"name": "P0 core offset round trip", "ok": False,
                                       "error": "Enforced board power limit changed from the factory 220 W to 240 W"}))
        self.assertIn("back to default", note)

    def test_invalid_telemetry(self):
        note = gate_failure_note(gate({"name": "x", "ok": False,
                                       "error": "Invalid telemetry: hotspot sensor disappeared during the trial"}))
        self.assertIn("Close other monitoring or tuning tools", note)

    def test_force_p2_names_the_driver_setting(self):
        from oc_optimize.hardware import force_p2_message

        note = gate_failure_note(gate({"name": "stock baseline and references", "ok": False,
                                       "error": force_p2_message("vram", ["P2"])}))
        self.assertIn("CUDA - Force P2 State", note)
        self.assertIn("NVIDIA Profile Inspector", note)

    def test_only_a_driver_reset_is_called_one(self):
        note = gate_failure_note(gate({"name": "x", "ok": False, "error": "The driver V/F table changed"}))
        self.assertNotIn("driver reset during", note)
        note = gate_failure_note(gate({"name": "x", "ok": False, "error": "New Windows display-driver reset event"}))
        self.assertIn("driver reset during", note)

    def test_unknown_reason_falls_back_to_history(self):
        note = gate_failure_note(gate({"name": "journal recovery", "ok": False, "error": "something odd"}))
        self.assertEqual(note, f"Failed at “journal recovery”: something odd. {DEFAULT_ADVICE}")

    def test_no_failed_step_recorded(self):
        self.assertEqual(gate_failure_note(gate()), "Failed. " + DEFAULT_ADVICE)
        self.assertEqual(gate_failure_note(None), "Failed. " + DEFAULT_ADVICE)

    def test_interrupted_run_is_not_called_a_failure(self):
        self.assertEqual(gate_failure_note(gate(), interrupted=True), INTERRUPTED)
        self.assertNotIn("Failed", INTERRUPTED)

    def test_long_reason_is_trimmed(self):
        note = gate_failure_note(gate({"name": "n", "ok": False, "error": "x" * 500}))
        self.assertLess(len(note), 300)
        self.assertIn("…", note)


class JournalReaderGateStepsTests(unittest.TestCase):
    def test_reader_exposes_step_names_and_errors(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "j.sqlite3"
            con = sqlite3.connect(path)
            con.execute("CREATE TABLE hardware_gate (gpu TEXT, created TEXT, passed INTEGER, record TEXT)")
            record = {"id": "g1", "mode": "EMULATED", "finished": "2026-12-08T10:00:00",
                      "steps": [{"name": "a", "ok": True, "detail": {"big": 1}, "seconds": 1.0},
                                {"name": "b", "ok": False, "error": "Core reached the 78 °C stop threshold",
                                 "seconds": 2.0}]}
            con.execute("INSERT INTO hardware_gate VALUES (?,?,?,?)", ("gpu-x", "2026-12-08", 0, json.dumps(record)))
            con.commit()
            con.close()
            gates = JournalReader(path).gates()
        self.assertEqual(gates[0]["steps"], [{"name": "a", "ok": True, "error": None},
                                             {"name": "b", "ok": False,
                                              "error": "Core reached the 78 °C stop threshold"}])
        self.assertIn("too hot at stock", gate_failure_note(gates[0]))


if __name__ == "__main__":
    unittest.main()
