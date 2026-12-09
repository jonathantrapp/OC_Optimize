"""Process-tree containment for workloads (no GPU involved)."""

import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from oc_optimize import hardware, proctree
from oc_optimize.emulator.gpu import alive

# Starts a grandchild that inherits stdout and sleeps; prints both PIDs.
PARENT = ("import os,subprocess,sys,time;"
          "c=subprocess.Popen([sys.executable,'-I','-S','-c','import time;time.sleep(600)']);"
          "print(os.getpid(),c.pid,flush=True);time.sleep(600)")
# Exits at once but leaves a grandchild running with the inherited log handles.
ORPHANING = ("import subprocess,sys;"
             "c=subprocess.Popen([sys.executable,'-I','-S','-c','import time;time.sleep(1.5)']);"
             "print(c.pid,flush=True)")


class ProcessTreeTests(unittest.TestCase):
    def test_end_kills_and_confirms_every_descendant(self):
        tree = proctree.ProcessTree.start([sys.executable, "-I", "-S", "-c", PARENT], stdout=subprocess.PIPE,
                                          text=True)
        self.addCleanup(tree.close)
        pids = [int(p) for p in tree.process.stdout.readline().split()]
        self.assertTrue(all(alive(p) for p in pids))
        self.assertTrue(tree.end(timeout=10))
        tree.process.stdout.close()
        self.assertEqual(tree.active(), 0)
        self.assertFalse(any(alive(p) for p in pids), "a descendant outlived end()")

    def test_inherited_log_is_deletable_once_the_tree_is_confirmed_gone(self):
        with tempfile.TemporaryDirectory() as folder:
            log_path = Path(folder) / "stderr.log"
            with log_path.open("wb") as log:
                tree = proctree.ProcessTree.start([sys.executable, "-I", "-S", "-c", PARENT], stdout=log,
                                                  stderr=log)
                time.sleep(.5)
                self.assertTrue(tree.end(timeout=10))
                tree.close()
            os.unlink(log_path)  # no WinError 32: nothing holds it any more

    def test_wait_exited_waits_for_descendants_of_a_leader_that_already_exited(self):
        tree = proctree.ProcessTree.start([sys.executable, "-I", "-S", "-c", ORPHANING], stdout=subprocess.PIPE,
                                          text=True)
        self.addCleanup(tree.close)
        grandchild = int(tree.process.stdout.readline())
        tree.process.wait(timeout=10)
        tree.process.stdout.close()
        self.assertTrue(tree.wait_exited(timeout=10))
        self.assertFalse(alive(grandchild))

    def test_an_unconfirmed_tree_is_reported(self):
        tree = proctree.ProcessTree.start([sys.executable, "-I", "-S", "-c", PARENT], stdout=subprocess.PIPE,
                                          text=True)
        self.addCleanup(tree.close)
        tree.process.stdout.readline()
        with patch.object(proctree.ProcessTree, "active", return_value=1):
            self.assertFalse(tree.end(timeout=.3))
        self.assertTrue(tree.end(timeout=10))
        tree.process.stdout.close()


class RemoveTreeTests(unittest.TestCase):
    def test_bounded_retries_then_a_reported_error_never_an_exception(self):
        folder = tempfile.mkdtemp()
        (Path(folder) / "f").write_text("x")
        with patch("shutil.rmtree", side_effect=PermissionError(32, "in use")) as rmtree:
            problem = proctree.remove_tree(folder, attempts=3, delay=0)
        self.assertEqual(rmtree.call_count, 3)
        self.assertIn("PermissionError", problem)
        self.assertIsNone(proctree.remove_tree(folder))
        self.assertIsNone(proctree.remove_tree(folder))  # already gone is fine

    def test_workload_folder_records_a_cleanup_failure_on_the_trial(self):
        record = {}
        with patch.object(proctree, "remove_tree", return_value="PermissionError: in use"):
            with hardware._workload_folder(record) as folder:
                self.assertTrue(os.path.isdir(folder))
        proctree.remove_tree(folder)
        self.assertEqual(record["cleanup_failures"], ["PermissionError: in use"])


if __name__ == "__main__":
    unittest.main()
