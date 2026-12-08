"""Administrator preflight: physical writes need elevation, nothing else does,
and nothing runs before the check."""
import os
import tempfile
import unittest
from pathlib import Path
from argparse import Namespace
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from oc_optimize import campaigns, privilege  # noqa: E402
from oc_optimize.emulator.support import Emulator  # noqa: E402


SCRATCH = tempfile.TemporaryDirectory(prefix="oc-privilege-")


def tearDownModule():
    SCRATCH.cleanup()


def physical_args(**values):
    # Refused commands may still write their evidence file: keep it out of the working folder.
    base = dict(db=str(Path(SCRATCH.name) / "unused.sqlite3"), nvoc=None, stressor=None, gpu="GPU-00000000-0000-0000-0000-000000000000",
                supervised=True, driver="617.42", out=str(Path(SCRATCH.name) / "unused.json"), board_w=220, core_c=78, hotspot_c=93,
                max_voltage_mv=1100, _platform_ok=True)
    base.update(values)
    return Namespace(**base)


try:
    import PySide6  # noqa: F401
    HAVE_QT = True
except ImportError:
    HAVE_QT = False


class Reached(Exception):
    """Raised by a patched step to prove the command got past the preflight."""


class PreflightTests(unittest.TestCase):
    def test_modes(self):
        self.assertEqual(privilege.access_mode(Namespace(_prefix=("python",)), True), "emulated")
        self.assertEqual(privilege.access_mode(Namespace(), True), "physical-write")
        self.assertEqual(privilege.access_mode(Namespace(), False), "read-only")

    def test_unauthorized_physical_write_is_refused_with_the_reason(self):
        with mock.patch.object(privilege, "is_elevated", return_value=False):
            with self.assertRaises(privilege.PrivilegeError) as caught:
                privilege.require_write_privilege(Namespace())
        self.assertIn("Administrator rights are required", str(caught.exception))
        self.assertIn("never elevates itself", str(caught.exception))
        self.assertIsInstance(caught.exception, ValueError)  # the CLI prints it and exits non-zero

    def test_authorized_physical_write_passes(self):
        with mock.patch.object(privilege, "is_elevated", return_value=True):
            self.assertEqual(privilege.require_write_privilege(Namespace()), "physical-write")

    def test_emulated_and_read_only_never_need_elevation(self):
        with mock.patch.object(privilege, "is_elevated", side_effect=AssertionError("must not be asked")):
            self.assertEqual(privilege.require_write_privilege(Namespace(_prefix=("py",))), "emulated")
            self.assertEqual(privilege.require_write_privilege(Namespace(), writes=False), "read-only")

    def test_nvapi_privilege_failures_are_explained(self):
        self.assertIn("Administrator rights", privilege.explain_nvoc_failure(
            '{"error":"NVAPI error: ...: NVAPI_INVALID_USER_PRIVILEGE (-137)"}'))
        self.assertEqual(privilege.explain_nvoc_failure("NVAPI_ERROR"), "")


class CommandPreflightTests(unittest.TestCase):
    """The check runs before tools are resolved, i.e. before any workload."""

    def test_gate_trial_and_recover_stop_before_doing_anything(self):
        with mock.patch.object(privilege, "is_elevated", return_value=False), \
                mock.patch.object(campaigns, "resolve_tools", side_effect=AssertionError("ran past the preflight")):
            for command in (campaigns.integration_test, campaigns.single_trial, campaigns.recover_command):
                with self.subTest(command=command.__name__), self.assertRaises(privilege.PrivilegeError):
                    command(physical_args(domain="core", offset_mhz=-30, seconds=10, workloads=["cuda"]))

    def test_elevated_gate_gets_past_the_preflight(self):
        with mock.patch.object(privilege, "is_elevated", return_value=True), \
                mock.patch.object(campaigns, "resolve_tools", side_effect=Reached):
            with self.assertRaises(Reached):
                campaigns.integration_test(physical_args())

    def test_read_only_stock_test_does_not_need_elevation(self):
        with mock.patch.object(privilege, "is_elevated", return_value=False), \
                mock.patch.object(campaigns, "resolve_tools", side_effect=Reached):
            with self.assertRaises(Reached):
                campaigns.stock_test(physical_args(seconds=20, workloads=["cuda"]))

    def test_emulated_gate_passes_without_elevation(self):
        emu = Emulator()
        self.addCleanup(emu.close)
        with mock.patch.object(privilege, "is_elevated", return_value=False):
            campaigns.integration_test(emu.args(out=emu.path / "gate.json"))
        self.assertTrue(emu.read()["offsets"] == {"core": 0, "memory": 0})


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class GuiPreflightTests(unittest.TestCase):
    def setUp(self):
        from PySide6.QtWidgets import QApplication
        self.app = QApplication.instance() or QApplication([])

    def spec(self, command):
        from oc_optimize_gui.provenance import Provenance
        from oc_optimize_gui.services.jobs import JobSpec
        return JobSpec("t", command, [], Provenance.MEASURED)

    def session(self, simulated):
        runner = SimpleNamespace(running=False, start=mock.Mock())
        return SimpleNamespace(runner=runner, writes_allowed=True, simulated=simulated)

    def test_physical_write_without_elevation_is_explained_and_not_started(self):
        from oc_optimize_gui.widgets import jobs
        session = self.session(simulated=False)
        with mock.patch.object(privilege, "is_elevated", return_value=False), \
                mock.patch("PySide6.QtWidgets.QMessageBox.warning") as warning, \
                mock.patch.object(jobs, "ConfirmJob", side_effect=AssertionError("dialog must not open")):
            for command in ("hardware-integration-test", "hardware-recover"):
                self.assertFalse(jobs.confirm_and_run(None, session, self.spec(command)))
        self.assertIn("Administrator rights are required", warning.call_args.args[2])
        session.runner.start.assert_not_called()

    def test_simulated_session_does_not_ask_for_elevation(self):
        from oc_optimize_gui.widgets import jobs
        session = self.session(simulated=True)
        dialog = mock.Mock()
        dialog.return_value.exec.return_value = 0  # cancelled at the confirmation
        with mock.patch.object(privilege, "is_elevated", side_effect=AssertionError("must not be asked")), \
                mock.patch.object(jobs, "ConfirmJob", dialog):
            self.assertFalse(jobs.confirm_and_run(None, session, self.spec("hardware-integration-test")))
        dialog.assert_called_once()


if __name__ == "__main__":
    unittest.main()


class ForceP2Tests(unittest.TestCase):
    """A gate whose VRAM workload is held in P2 stops at the first reference,
    explains the driver setting, and changes nothing."""

    def test_gate_stops_at_the_first_reference_with_the_driver_setting_named(self):
        from oc_optimize.safety import ControlFailure
        emu = Emulator(cuda_force_p2=True)
        self.addCleanup(emu.close)
        with self.assertRaises(ControlFailure) as caught:
            campaigns.integration_test(emu.args(out=emu.path / "gate.json"))
        message = str(caught.exception)
        self.assertIn("CUDA - Force P2 State", message)
        self.assertIn("does not change driver settings", message)
        self.assertIn("Nothing was changed on the GPU", message)
        import json
        import sqlite3
        from contextlib import closing
        with closing(sqlite3.connect(emu.db)) as db:
            records = [json.loads(r[0]) for r in db.execute("SELECT record FROM hardware_trial ORDER BY rowid")]
        self.assertEqual([r.get("workloads") or r.get("phase") for r in records if r.get("phase") == "reference"],
                         [["vram"]])  # vram ran first; cuda, vulkan, cuda-check never started
        state = emu.read()
        self.assertEqual(state["offsets"], {"core": 0, "memory": 0})
        self.assertFalse([w for w in state.get("writes", []) if not w[0].startswith("reset") and w[-1] not in ("0",)])
        self.assertIsNone(state["lock"])

    def test_p0_is_still_required_for_the_gate(self):
        """Running the VRAM reference first must not relax the requirement."""
        from oc_optimize.hardware import force_p2_message
        self.assertIn("not P0", force_p2_message("vram", ["P2", "P3"]))
