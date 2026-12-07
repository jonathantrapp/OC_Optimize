"""Application session: which device, journal, profile folders and job
runner the GUI is bound to, and the safety state shown in the device bar."""

import os
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from oc_optimize import __version__
from oc_optimize.arbiter import GpuArbiter, default_lock_dir
from oc_optimize.devices import READ_ONLY, UNSUPPORTED, VALIDATED

from .provenance import Provenance
from .services.device import SimulatedDevice
from .services.jobs import JobRunner
from .services.journal import JournalReader
from .services.telemetry import TelemetryBuffer, TelemetryPoller

INSTALLED = Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Programs" / "OC_Optimize"
EMULATED_GPU = "GPU-12345678-abcd-1234-abcd-1234567890ab"  # the emulator's fixed UUID


def data_dir():
    base = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / ".local" / "state"))) / "OC_Optimize" / "gui"
    base.mkdir(parents=True, exist_ok=True)
    return base


@dataclass
class SafetyState:
    latched: dict | None = None
    gate: dict | None = None
    pending: list = field(default_factory=list)
    error: str | None = None


class Session:
    def __init__(self, device, *, work=None, journals=None, profile_dirs=None, emulated_dir=None, parent=None):
        self.device = device
        self.work = Path(work or data_dir())
        self.work.mkdir(parents=True, exist_ok=True)
        self.emulated_dir = Path(emulated_dir) if emulated_dir else None
        self.buffer = TelemetryBuffer()
        self.poller = TelemetryPoller(device, self.buffer)
        self.runner = JobRunner(cwd=self.work)
        self.journals = dict(journals or {})
        self.profile_dirs = list(profile_dirs or [])
        self.version = __version__

    # ---- identity
    @property
    def provenance(self):
        return self.device.provenance

    @property
    def capability(self):
        return self.device.capability

    @property
    def simulated(self):
        return self.device.provenance is Provenance.SIMULATED

    @property
    def job_provenance(self):
        """What a backend job started from this session produces."""
        return Provenance.EMULATED if self.simulated else Provenance.MEASURED

    @property
    def job_gpu(self):
        return EMULATED_GPU if self.simulated else self.device.uuid

    @property
    def writes_allowed(self):
        cap = self.capability
        return bool(cap and cap.writes_allowed)

    def write_block_reason(self):
        cap = self.capability
        if cap is None:
            return "Writes are disabled: the GPU identity could not be read."
        if cap.level == VALIDATED:
            return None
        if cap.level == READ_ONLY:
            return f"Writes are disabled: {cap.name} is supported read-only ({'; '.join(cap.reasons)})."
        if cap.level == UNSUPPORTED:
            return f"Writes are disabled: {'; '.join(cap.reasons) or 'unsupported device'}."
        return "Writes are disabled."

    # ---- journal and safety
    def job_journal(self):
        """The journal that backend jobs of this session write to."""
        if self.simulated:
            return self.emulated_dir / "emulated.sqlite3"
        return INSTALLED / "local" / "windows.sqlite3"

    def lock_dir(self):
        return self.emulated_dir / "locks" if self.simulated else default_lock_dir()

    def safety(self):
        state = SafetyState()
        try:
            state.latched = GpuArbiter(self.job_gpu, self.lock_dir()).latched()
        except Exception as exc:  # unreadable latch is itself a fault
            state.error = f"Emergency-stop latch unreadable: {exc}"
        path = self.job_journal()
        if path.is_file():
            try:
                reader = JournalReader(path)
                gates = [g for g in reader.gates() if g["gpu"].casefold() == self.job_gpu.casefold()]
                state.gate = gates[0] if gates else None
                state.pending = reader.pending()
            except Exception as exc:
                state.error = f"Journal unreadable: {exc}"
        return state

    def reader(self, name=None):
        if name is None:
            path = self.job_journal()
        else:
            path = self.journals.get(name)
        return JournalReader(path) if path and Path(path).is_file() else None

    def close(self):
        self.poller.shutdown()
        if self.runner.running:
            self.runner.request_stop()
        self.device.close()


def simulated_session(preset="rtx3070-fe", work=None):
    work = Path(work or data_dir())
    emulated = work / "emulated"
    emulated.mkdir(parents=True, exist_ok=True)
    device = SimulatedDevice(uuid=EMULATED_GPU, preset=preset)
    journals = {"Emulated session journal": emulated / "emulated.sqlite3"}
    installed = INSTALLED / "local" / "windows.sqlite3"
    if installed.is_file():
        journals["Installed app journal (read-only)"] = installed
    profiles = [emulated / "profiles"]
    if (INSTALLED / "local").is_dir():
        profiles += sorted(p for p in (INSTALLED / "local").glob("profiles*") if p.is_dir())
    return Session(device, work=work, journals=journals, profile_dirs=profiles, emulated_dir=emulated)


def reset_emulator(session):
    """Discard the emulated GPU state, journal and latch (simulated sessions only)."""
    if not session.simulated or session.runner.running:
        raise RuntimeError("Only an idle simulated session can be reset")
    shutil.rmtree(session.emulated_dir, ignore_errors=True)
    session.emulated_dir.mkdir(parents=True, exist_ok=True)
