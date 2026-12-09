"""Child process for test_emulator_lock: hammers the emulator state lock.

usage: emulator_lock_worker.py <emulator-dir> <state-path> <increments> [hold-forever]
Each increment is a read-modify-write of state["n"] with a pause inside the
critical section, so a broken lock loses updates."""
import sys
import time

sys.path.insert(0, sys.argv[1])
import gpu  # noqa: E402

path, count = sys.argv[2], int(sys.argv[3])
if len(sys.argv) > 4:
    with gpu.State(path) as data:
        data["holder"] = "killed"
        print("locked", flush=True)
        time.sleep(3600)
for _ in range(count):
    with gpu.State(path) as data:
        n = data["n"]
        time.sleep(.001)
        data["n"] = n + 1
