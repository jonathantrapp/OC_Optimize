"""Follow-ups from the RC#5 review: per-trial outcome lines, a shorter grace
for the stock re-check after a hang, the corrupted-journal message, and a
running job no longer hiding a trial that was already left pending."""

import os
import sqlite3
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from oc_optimize import hardware  # noqa: E402
from oc_optimize.model import ScanError  # noqa: E402
from oc_optimize.vf import outcome_line  # noqa: E402


try:
    import PySide6  # noqa: F401
    HAVE_QT = True
except ImportError:
    HAVE_QT = False


class OutcomeLineTests(unittest.TestCase):
    def test_inconclusive_trial_names_its_reason(self):
        line = outcome_line({"outcome": "limit", "fault": "Hotspot reached the 93 °C stop threshold"})
        self.assertIn("-> limit: Hotspot reached the 93 °C stop threshold", line)

    def test_passed_trial_has_no_reason(self):
        self.assertTrue(outcome_line({"outcome": "passed", "fault": None}).endswith("-> passed"))


class StockRecheckGraceTests(unittest.TestCase):
    def test_stock_recheck_uses_the_short_grace(self):
        seen = {}

        def fake_run(self, holder, workload, spec, cursor, persist=True, seconds=None, grace=None):
            seen["grace"] = grace
            return {}

        session = SimpleNamespace(driver=SimpleNamespace(gpu="GPU-test"), baseline=None, envelope=None,
                                  events=SimpleNamespace(cursor=lambda: 0))
        session.run_workload = fake_run.__get__(session)
        with mock.patch.object(hardware, "verify_stock"):
            hardware.HardwareSession.trial_stock(session, "cuda-check")
        self.assertEqual(seen["grace"], hardware.STOCK_RECHECK_GRACE_S)
        self.assertLess(hardware.STOCK_RECHECK_GRACE_S, hardware.WORKLOAD_GRACE_S)


class CorruptedJournalTests(unittest.TestCase):
    def test_message_says_what_happened_and_what_to_do(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "journal.sqlite3"
            garbage = b"SQLite format 3\x00" + bytes(range(256)) * 16
            path.write_bytes(garbage)
            with self.assertRaises(ScanError) as caught:
                with hardware.journal(path):
                    pass
            text = str(caught.exception)
            for part in ("cannot be read", "not a database", "left unchanged", "nothing was written",
                         "new --db", "hardware-recover"):
                self.assertIn(part, text)
            self.assertIsInstance(caught.exception.__cause__, sqlite3.DatabaseError)
            self.assertEqual(path.read_bytes(), garbage)


@unittest.skipUnless(HAVE_QT, "PySide6 not installed")
class PendingBannerTests(unittest.TestCase):
    def window(self, running):
        from oc_optimize_gui.main_window import MainWindow

        stub = SimpleNamespace(session=SimpleNamespace(runner=SimpleNamespace(running=running)),
                               pending_before_job=set())
        stub._left_pending = MainWindow._left_pending.__get__(stub)
        stub._job_changed_start = lambda state: setattr(stub, "pending_before_job", set(state.pending))
        return stub

    def test_trial_pending_before_the_job_stays_visible_while_it_runs(self):
        window = self.window(running=True)
        window._job_changed_start(SimpleNamespace(pending=["old"]))
        self.assertEqual(window._left_pending(SimpleNamespace(pending=["old", "in-flight"])), ["old"])

    def test_the_jobs_own_in_flight_trial_is_not_shown(self):
        window = self.window(running=True)
        window._job_changed_start(SimpleNamespace(pending=[]))
        self.assertEqual(window._left_pending(SimpleNamespace(pending=["in-flight"])), [])

    def test_everything_pending_is_shown_when_no_job_runs(self):
        window = self.window(running=False)
        self.assertEqual(window._left_pending(SimpleNamespace(pending=["a", "b"])), ["a", "b"])

    def test_job_start_records_the_pending_trials(self):
        from oc_optimize_gui.main_window import MainWindow

        stub = SimpleNamespace(safety_state=SimpleNamespace(pending=["old"]), refresh_safety=lambda: None,
                               status_job=mock.Mock())
        MainWindow._job_changed(stub, SimpleNamespace(title="Gate"), None)
        self.assertEqual(stub.pending_before_job, {"old"})


if __name__ == "__main__":
    unittest.main()
