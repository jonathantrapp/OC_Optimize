"""Helpers that wire the test-only GPU emulator into real hardware paths."""

import json
import os
import sys
import tempfile
from argparse import Namespace
from pathlib import Path

HERE = Path(__file__).resolve().parent / "emulator"
sys.path.insert(0, str(HERE))
import gpu  # noqa: E402

PREFIX = (sys.executable, "-I", "-S")
NVOC = HERE / "fake_nvoc.py"
STRESSOR = HERE / "fake_stressor.py"
MEMTEST = HERE / "fake_memtest.py"
GPU = gpu.GPU


class FakeEvents:
    def __init__(self, state_path):
        self.state_path = state_path

    def cursor(self):
        return gpu.read(self.state_path)["events"]


class Emulator:
    """Temporary directory with an emulator state file and journal."""

    def __init__(self, time_scale=".05", **state):
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name)
        self.state = self.path / "gpu.json"
        gpu.write(self.state, gpu.initial_state(**state))
        self.db = self.path / "hardware.sqlite3"
        self.saved = {key: os.environ.get(key) for key in ("FAKE_GPU_STATE", "FAKE_TIME_SCALE", "OC_OPTIMIZE_LOCK_DIR")}
        os.environ["FAKE_GPU_STATE"] = str(self.state)
        os.environ["FAKE_TIME_SCALE"] = time_scale
        # Per-test GPU lock and emergency-stop directory (inherited by the
        # spawned watchdog process).
        os.environ["OC_OPTIMIZE_LOCK_DIR"] = str(self.path / "locks")

    def close(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        self.folder.cleanup()

    def read(self):
        return gpu.read(self.state)

    def update(self, **changes):
        with gpu.State(self.state) as data:
            for key, value in changes.items():
                if key == "faults":
                    data["faults"].update(value)
                else:
                    data[key] = value

    def args(self, **values):
        base = dict(
            db=self.db, nvoc=NVOC, stressor=STRESSOR, gpu=GPU, supervised=True, driver="617.42",
            out=self.path / "out.json", board_w=220, core_c=78, hotspot_c=93, max_voltage_mv=1100,
            _prefix=PREFIX, _events=FakeEvents(self.state), _platform_ok=True, _sleep=lambda _s: None,
        )
        base.update(values)
        return Namespace(**base)

    def output(self):
        return json.loads((self.path / "out.json").read_text())
