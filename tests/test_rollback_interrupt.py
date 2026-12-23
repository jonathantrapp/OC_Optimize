"""A stop request that lands during a rollback must not leave it unverified."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

from oc_optimize import hardware
from oc_optimize.safety import ControlFailure


class RollbackInterruptTests(unittest.TestCase):
    def session(self):
        latched = []
        fake = SimpleNamespace(driver=object(), baseline=None, envelope=None, db=None,
                               latch=lambda reason, trial: latched.append(reason))
        fake._rollback_failed = lambda record, spec, exc: hardware.HardwareSession._rollback_failed(
            fake, record, spec, exc)
        return fake, latched

    def run_rollback(self, verify_effects):
        fake, latched = self.session()
        record = {"id": "t1", "attempted": True, "outcome": "passed"}
        spec = SimpleNamespace(experimental=True, workloads=("cuda",))
        calls = {"restore": 0}

        def restore(_driver):
            calls["restore"] += 1
            return []

        with patch.object(hardware, "restore_all", restore), \
                patch.object(hardware, "verify_stock", side_effect=verify_effects), \
                patch.object(hardware, "log_event"), patch.object(hardware, "write_record"):
            try:
                hardware.HardwareSession.rollback(fake, record, spec, None)
                outcome = None
            except BaseException as exc:  # noqa: BLE001
                outcome = exc
        return outcome, record, latched, calls

    def test_one_stop_during_rollback_finishes_it_then_stops(self):
        outcome, record, latched, calls = self.run_rollback([KeyboardInterrupt(), None])
        self.assertIsInstance(outcome, KeyboardInterrupt)
        self.assertIn("rollback_verified_at", record)
        self.assertTrue(record["rollback_interrupted"])
        self.assertEqual(calls["restore"], 2)  # restored again from the start
        self.assertEqual(latched, [])

    def test_a_second_interrupt_still_latches(self):
        outcome, record, latched, _calls = self.run_rollback([KeyboardInterrupt(), KeyboardInterrupt()])
        self.assertIsInstance(outcome, ControlFailure)
        self.assertNotIn("rollback_verified_at", record)
        self.assertEqual(len(latched), 1)

    def test_any_other_rollback_fault_still_latches(self):
        outcome, record, latched, _calls = self.run_rollback([ControlFailure("readback mismatch")])
        self.assertIsInstance(outcome, ControlFailure)
        self.assertEqual(record["outcome"], "control_failure")
        self.assertEqual(len(latched), 1)


if __name__ == "__main__":
    unittest.main()
