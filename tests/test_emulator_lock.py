"""The emulator's state lock must give mutual exclusion across processes.

The emulator stands in for the GPU in most hardware-path tests; if two of its
processes could update the state at once, those tests would prove nothing.
Synthetic: no GPU is involved."""

import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from oc_optimize.emulator import gpu

WORKER = Path(__file__).with_name("emulator_lock_worker.py")
EMULATOR = Path(gpu.__file__).parent


def spawn(state, increments, hold=False):
    args = [sys.executable, "-I", "-S", str(WORKER), str(EMULATOR), str(state), str(increments)]
    return subprocess.Popen(args + (["hold"] if hold else []), stdout=subprocess.PIPE, text=True)


class EmulatorLockTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name) / "gpu.json"
        self.state.write_text(json.dumps({"n": 0}))

    def test_concurrent_processes_never_lose_an_update(self):
        workers, increments = 8, 40
        procs = [spawn(self.state, increments) for _ in range(workers)]
        for proc in procs:
            self.assertEqual(proc.wait(timeout=180), 0)
            proc.stdout.close()
        self.assertEqual(json.loads(self.state.read_text())["n"], workers * increments)

    def test_a_killed_holder_releases_the_lock_and_leaves_the_last_complete_state(self):
        holder = spawn(self.state, 0, hold=True)
        self.addCleanup(holder.stdout.close)
        self.assertEqual(holder.stdout.readline().strip(), "locked")
        with self.assertRaises(TimeoutError):
            with gpu.State(self.state, timeout=.3):
                pass
        holder.kill()
        holder.wait(timeout=10)
        started = time.monotonic()
        with gpu.State(self.state) as data:
            # The holder's change never reached the file: the last complete state stands.
            self.assertEqual(data, {"n": 0})
            data["n"] = 1
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual(json.loads(self.state.read_text())["n"], 1)

    def test_the_lock_file_is_never_deleted(self):
        with gpu.State(self.state) as data:
            data["n"] = 5
        self.assertTrue(self.state.with_suffix(".lock").exists())
        with gpu.State(self.state) as data:
            self.assertEqual(data["n"], 5)

    def test_an_exception_inside_still_releases_the_lock(self):
        with self.assertRaises(RuntimeError):
            with gpu.State(self.state):
                raise RuntimeError("boom")
        with gpu.State(self.state, timeout=1) as data:
            self.assertEqual(data["n"], 0)


if __name__ == "__main__":
    unittest.main()
