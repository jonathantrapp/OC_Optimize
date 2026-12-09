"""Application session: which device, journal, profile folders and job
runner the GUI is bound to, and the safety state shown in the device bar."""

import os
import shutil
import sys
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

# The bundle root: the frozen app lives in <root>\oc-optimize\ next to
# <root>\native\ and <root>\local\ (portable: wherever it was unpacked). From
# source, the default install location.
INSTALLED = (Path(sys.executable).resolve().parent.parent if getattr(sys, "frozen", False)
             else Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "Programs" / "OC_Optimize")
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

    def gpu_name(self):
        cap = self.capability
        return (cap.name if cap and cap.name else None) or (getattr(self.device, "info", None) or {}).get("name") or "GPU"

    def scales(self):
        """Chart ranges for *this* GPU: from its stock V/F table, power limit
        and safety envelope rather than numbers of one particular card.
        Cached; the device's limits do not change during a session."""
        cached = getattr(self, "_scales", None)
        if cached:
            return cached
        cap = self.capability
        env = (cap.envelope if cap else {}) or {}
        try:
            curve = self.device.curve()
        except Exception:  # DeviceError: fall back to the envelope alone
            curve = []
        max_mv = float(env.get("max_voltage_mv") or max((p.voltage_mv for p in curve), default=1100.0))
        top = [p.frequency_mhz for p in curve if p.voltage_mv <= max_mv]
        clock = max(top, default=0.0)
        try:
            limit = float(self.device.sample().power_limit_w or 0)
        except Exception:
            limit = 0.0
        power = float(env.get("board_w") or limit or 0.0)

        def ceil(value, step):
            return float(-(-value // step) * step)

        self._scales = {
            "clock_mhz": ceil(clock * 1.08, 100) if clock else 2000.0,
            "power_w": ceil(max(power, limit) * 1.1, 10) if power or limit else 250.0,
            "max_mv": max_mv,
            "min_mv": float(min((p.voltage_mv for p in curve if p.voltage_mv >= max_mv - 500), default=600.0)),
            # Game-session yardsticks: the GA104 figures are the project's
            # measured daily-profile target; other chips scale from their own
            # stock peak and power limit rather than inheriting a 3070's.
            "target_mhz": 2000.0 if cap and cap.chip == "GA104" else float(int(clock * 0.92 / 50) * 50 or 1500),
            "load_w": 120.0 if cap and cap.chip == "GA104" else float(round((limit or power or 200) * 0.55 / 10) * 10),
        }
        return self._scales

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


def simulated_session(preset="rtx3070-fe", work=None, installed_data=True):
    """``installed_data=False`` keeps the session to ``work`` alone: no journal or
    profiles of the installed app (used for documentation renders, which must
    never show the user's own hardware history)."""
    work = Path(work or data_dir())
    emulated = work / "emulated"
    emulated.mkdir(parents=True, exist_ok=True)
    device = SimulatedDevice(uuid=EMULATED_GPU, preset=preset)
    journals = {"Emulated session journal": emulated / "emulated.sqlite3"}
    installed = INSTALLED / "local" / "windows.sqlite3"
    if installed_data and installed.is_file():
        journals["Installed app journal (read-only)"] = installed
    profiles = [emulated / "profiles"]
    if installed_data and (INSTALLED / "local").is_dir():
        profiles += sorted(p for p in (INSTALLED / "local").glob("profiles*") if p.is_dir())
    return Session(device, work=work, journals=journals, profile_dirs=profiles, emulated_dir=emulated)


def reset_emulator(session):
    """Discard the emulated GPU state, journal and latch (simulated sessions only)."""
    if not session.simulated or session.runner.running:
        raise RuntimeError("Only an idle simulated session can be reset")
    shutil.rmtree(session.emulated_dir, ignore_errors=True)
    session.emulated_dir.mkdir(parents=True, exist_ok=True)
