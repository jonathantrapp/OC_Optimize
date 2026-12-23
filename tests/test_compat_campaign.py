"""Compatibility and fault campaign on the GPU emulator (synthetic; not hardware evidence).

* Synthetic RTX 20/30/40/50 identities (tests/fixtures/synthetic-gpu-identities.json)
  are classified read-only, and the supervised gate refuses them before any write.
  A fixture is never authorization: these tests fail if any of them may write.
* Faults the other emulator tests do not cover: a failed native write, a hung
  stressor, a corrupted journal, a second controller, and repeated stop/recover
  cycles in one journal.
"""

import json
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from emulator_support import GPU, NVOC, PREFIX, STRESSOR, Emulator, FakeEvents, gpu
from test_stop_points import AUTH, SET, StopAt

from oc_optimize import campaigns, hardware
from oc_optimize.arbiter import GpuArbiter
from oc_optimize.devices import READ_ONLY, VALIDATED, classify
from oc_optimize.hardware import HardwareSession, TrialSpec, journal
from oc_optimize.hwwatchdog import HardwareWatchdog
from oc_optimize.model import ScanError
from oc_optimize.nvoc import Nvoc
from oc_optimize.safety import ControlFailure, Envelope

FIXTURES = json.loads((Path(__file__).parent / "fixtures" / "synthetic-gpu-identities.json").read_text())["cards"]


def identity(card):
    return {"name": card["name"], "codename": card["codename"], "arch": {"arch": {card["family"]: card["codename"]}},
            "ram_maker": card["ram_maker"], "physical_frame_buffer": card["mib"] * 1024,
            "bus": {"bus": {"PciExpress": {"ids": {"device_id": int(card["device_id"], 16),
                                                   "subsystem_id": int(card["subsystem_id"], 16)}}}}}


def stock_info():
    return {"name": "NVIDIA GeForce RTX 3070", "codename": "GA104", "arch": {"arch": {"GA100": "GA104"}},
            "ram_type": "GDDR6", "ram_maker": "Samsung", "physical_frame_buffer": 8388608, "driver_version": "617.42",
            "bus": {"bus": {"PciExpress": {"ids": {"device_id": 0x248410DE, "subsystem_id": 0x146B10DE}}}}}


class SyntheticFamilyTests(unittest.TestCase):
    def test_fixtures_cover_four_generations(self):
        self.assertEqual({c["architecture"] for c in FIXTURES}, {"Turing", "Ampere", "Ada Lovelace", "Blackwell"})

    def test_every_synthetic_card_is_read_only_with_a_reason(self):
        self.assertEqual(classify(stock_info()).level, VALIDATED)  # the fixture shape is the real one
        for card in FIXTURES:
            with self.subTest(card["label"]):
                cap = classify(stock_info() | identity(card), {"power_limit_w": 250.0})
                self.assertEqual(cap.level, READ_ONLY)
                self.assertFalse(cap.writes_allowed)
                self.assertEqual(cap.architecture, card["architecture"])
                self.assertTrue(cap.reasons)
                # Naming the driver never makes another board writable.
                self.assertFalse(classify(stock_info() | identity(card), driver_version="617.42").writes_allowed)


class EmulatorCase(unittest.TestCase):
    def setUp(self):
        self.emu = Emulator()
        self.addCleanup(self.emu.close)

    def session(self, references=()):
        driver = Nvoc(NVOC, GPU, supervised=True, authorization=AUTH, prefix=PREFIX)
        context = journal(self.emu.db)
        db = context.__enter__()
        self.addCleanup(context.__exit__, None, None, None)
        session = HardwareSession(db, driver, STRESSOR, envelope=Envelope(), events=FakeEvents(self.emu.state),
                                  stressor_prefix=PREFIX, sleep=lambda _s: None, progress=lambda *_a: None)
        session.cooldown_s = 0
        session.establish(reference_workloads=references, seconds=3)
        return session

    def writes(self):
        return [w[0] for w in self.emu.read().get("writes", [])]

    def assert_stock(self):
        state = self.emu.read()
        self.assertEqual(state["offsets"], {"core": 0, "memory": 0})
        self.assertEqual(state["points"], {})
        self.assertIsNone(state["lock"])
        self.assertEqual(state["power_limit_w"], 220.0)

    def assert_no_latch(self):
        self.assertFalse(list((self.emu.path / "locks").glob("*.estop")))

    def states(self, session):
        return [row[0] for row in session.db.execute("SELECT state FROM hardware_trial ORDER BY rowid")]


class UnsupportedHardwareTests(EmulatorCase):
    def test_gate_refuses_each_generation_before_any_write(self):
        picks = [c for c in FIXTURES if c["codename"] in ("TU104", "GA102", "AD104", "GB202") or "partner" in c["label"]
                 or "Ti" in c["label"]]
        self.assertEqual(len(picks), 6)
        for card in picks:
            with self.subTest(card["label"]):
                self.emu.update(identity=identity(card), writes=[])
                with self.assertRaisesRegex(ControlFailure, "did not match a validated target"):
                    campaigns.integration_test(self.emu.args(out=self.emu.path / "gate.json"))
                self.assertEqual(self.writes(), [])
                self.assert_stock()

    def test_validated_board_on_an_unnamed_driver_is_refused(self):
        self.emu.update(driver="621.01")
        with self.assertRaises(ControlFailure):
            campaigns.integration_test(self.emu.args(out=self.emu.path / "gate.json"))
        self.assertEqual(self.writes(), [])


class FaultCampaignTests(EmulatorCase):
    def test_failed_native_write_is_a_control_failure_and_stock_is_verified(self):
        session = self.session()
        self.emu.update(faults={"fail_command": "set-pstate-global-freq-offset"})
        with self.assertRaisesRegex(ControlFailure, "NVOC command failed"):
            session.trial(TrialSpec("trial", "pstate", ("cuda@3",), 3, core_mhz=30))
        self.assert_stock()
        self.assert_no_latch()
        self.assertNotIn("pending", self.states(session))

    def test_hung_stressor_is_killed_and_the_card_left_at_stock(self):
        session = self.session()
        self.emu.update(faults={"hang_stressor": True})
        with patch.object(hardware, "WORKLOAD_GRACE_S", 2), \
                self.assertRaisesRegex(ControlFailure, "hung past its deadline"):
            session.trial(TrialSpec("trial", "pstate", ("cuda@3",), 3, core_mhz=30))
        self.assert_stock()
        self.assertNotIn("pending", self.states(session))
        load = self.emu.read()["load"]
        self.assertFalse(load and gpu.alive(load["pid"]), "hung stressor left running")

    def test_a_locked_workload_log_never_replaces_the_hang_outcome(self):
        # If the workload's temp folder cannot be deleted (a log still locked),
        # the trial must still end as hung, at verified stock; the cleanup
        # problem is secondary and is recorded, not raised.
        session = self.session()
        self.emu.update(faults={"hang_stressor": True})
        real_unlink = os.unlink

        def unlink(path, *args, **kwargs):
            if os.path.basename(str(path)) == "stderr.log":
                raise PermissionError(32, "The process cannot access the file", str(path))
            return real_unlink(path, *args, **kwargs)

        with patch.object(hardware, "WORKLOAD_GRACE_S", 2), patch("os.unlink", unlink), \
                self.assertRaisesRegex(ControlFailure, "hung past its deadline"):
            session.trial(TrialSpec("trial", "pstate", ("cuda@3",), 3, core_mhz=30))
        self.assert_stock()
        self.assertNotIn("pending", self.states(session))

    def test_corrupted_journal_is_refused_unchanged_and_nothing_is_written(self):
        garbage = b"SQLite format 3\x00" + bytes(range(256)) * 16
        self.emu.db.write_bytes(garbage)
        with self.assertRaises(Exception) as caught:
            campaigns.integration_test(self.emu.args(out=self.emu.path / "gate.json"))
        self.assertIn("not a database", str(caught.exception))
        self.assertEqual(self.emu.db.read_bytes(), garbage)  # kept for diagnosis and recovery
        self.assertEqual(self.writes(), [])

    def test_second_controller_is_refused_while_one_holds_the_gpu(self):
        with GpuArbiter(GPU).session():
            with self.assertRaisesRegex(ScanError, "Another OC Optimize process controls this GPU"):
                campaigns.integration_test(self.emu.args(out=self.emu.path / "gate.json"))
        self.assertEqual(self.writes(), [])

    def test_a_latch_set_during_a_command_fails_the_command(self):
        # Found 2026-12-08 with the frozen host: a thermal trip by the watchdog
        # during a V/F campaign's last trial latched the e-stop, every trial
        # was journaled, stock was verified, and the job still exited 0 with
        # no message. A latched command must not report success.
        real = HardwareWatchdog.close

        def tripped_in_the_last_trial(dog):
            GpuArbiter(GPU).latch("limit: Core reached the 78 °C stop threshold", None, source="watchdog")
            return real(dog)

        with patch.object(HardwareWatchdog, "close", tripped_in_the_last_trial), \
                self.assertRaisesRegex(ScanError, "(?s)latched during this command.*78 °C.*hardware-recover"):
            campaigns.stock_test(self.emu.args(workloads=["cuda"], seconds=10))
        self.assert_stock()
        self.assertTrue(list((self.emu.path / "locks").glob("*.estop")))  # the latch stays for hardware-recover

    def test_repeated_stops_in_one_journal_each_leave_stock_and_a_later_trial_passes(self):
        session = self.session()
        points = [StopAt((SET,), when="before"), StopAt((SET,), when="after"), StopAt(("get-status",), nth=2),
                  StopAt(("reset-public-vftable-offset",), phase="rollback"), StopAt((SET,), when="after")]
        for number, stopper in enumerate(points, 1):
            with self.subTest(cycle=number):
                stopper.install(self)
                with self.assertRaises(KeyboardInterrupt):
                    session.trial(TrialSpec("trial", "pstate", ("cuda@3",), 3, core_mhz=30))
                self.assertEqual(stopper.fired, 1)
                self.assert_stock()
                self.assertIsNone(session.latched())
                self.assertNotIn("pending", self.states(session))
        record = session.trial(TrialSpec("trial", "pstate", ("cuda@3",), 3, core_mhz=30))
        self.assertEqual(record["outcome"], "passed")
        self.assert_stock()
        self.assert_no_latch()


if __name__ == "__main__":
    unittest.main()
