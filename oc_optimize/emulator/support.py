"""Wiring for the test-only GPU emulator.

The emulator stands in for the patched nvoc-cli, the CUDA stressor and
memtest_vulkan so the real backend paths (subprocess calls, journaling, the
watchdog process, rollback, recovery) run end to end without a GPU. The
backend labels everything produced this way ``EMULATED`` (``Nvoc.emulated``
is set whenever an interpreter prefix is used); it is never hardware
evidence and an emulated gate can never unlock a physical GPU (the gate
binding includes the evidence mode and binary hashes).

Used by the unit tests (temporary emulators) and by the GUI's simulated
session (a persistent emulator in the GUI data folder).
"""

import json
import os
import sys
import tempfile
import time
from argparse import Namespace
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import gpu  # noqa: E402  (the same module the emulator scripts import)

# In the frozen Windows app there is no Python interpreter: the app's console
# host runs the emulator scripts itself (``--emulator-tool SCRIPT``; the scripts
# ship as plain files next to this module).
PREFIX = (sys.executable, "--emulator-tool") if getattr(sys, "frozen", False) else (sys.executable, "-I", "-S")
NVOC = HERE / "fake_nvoc.py"
STRESSOR = HERE / "fake_stressor.py"
MEMTEST = HERE / "fake_memtest.py"
GPU = gpu.GPU
# GUI demo runs: emulated workloads take 1/10 of their nominal duration.
DEMO_TIME_SCALE = ".1"
ENV_KEYS = ("FAKE_GPU_STATE", "FAKE_TIME_SCALE", "OC_OPTIMIZE_LOCK_DIR")


class FakeEvents:
    """Driver-reset event cursor backed by the emulator state."""

    def __init__(self, state_path):
        self.state_path = state_path

    def cursor(self):
        return gpu.read(self.state_path)["events"]


class Emulator:
    """An emulator state file, journal and lock directory.

    The default is a temporary directory (tests). ``persistent`` keeps the
    state in a given folder so successive commands see the same emulated GPU.
    """

    def __init__(self, time_scale=".05", folder=None, **state):
        if folder is None:
            self.folder = tempfile.TemporaryDirectory()
            self.path = Path(self.folder.name)
        else:
            self.folder = None
            self.path = Path(folder)
            self.path.mkdir(parents=True, exist_ok=True)
        self.state = self.path / "gpu.json"
        if folder is None or not self.state.is_file():
            gpu.write(self.state, gpu.initial_state(**state))
        self.db = self.path / ("hardware.sqlite3" if folder is None else "emulated.sqlite3")
        self.time_scale = float(time_scale)
        self.saved = {key: os.environ.get(key) for key in ENV_KEYS}
        os.environ["FAKE_GPU_STATE"] = str(self.state)
        os.environ["FAKE_TIME_SCALE"] = str(time_scale)
        # Per-emulator GPU lock and emergency-stop directory (inherited by the
        # spawned watchdog process).
        os.environ["OC_OPTIMIZE_LOCK_DIR"] = str(self.path / "locks")

    @classmethod
    def persistent(cls, folder, time_scale=DEMO_TIME_SCALE, **state):
        return cls(time_scale=time_scale, folder=folder, **state)

    def close(self):
        for key, value in self.saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        if self.folder is not None:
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

    def hooks(self, real_sleep=True):
        """Emulator-only attributes the backend reads from ``args``. argparse
        never sets them, so no command line can reach them."""
        scale = self.time_scale
        sleep = (lambda seconds: time.sleep(max(0.0, seconds) * scale)) if real_sleep else (lambda _s: None)
        return {"_prefix": PREFIX, "_events": FakeEvents(self.state), "_platform_ok": True, "_sleep": sleep,
                "_memtest_prefix": PREFIX, "_time_scale": scale, "gpu": GPU, "db": self.db, "driver": "617.42"}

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
