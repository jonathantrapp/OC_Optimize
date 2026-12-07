"""Device services: the only way the GUI obtains telemetry and curves.

A ``DeviceService`` is read-only by construction. It has no method that
changes GPU state. Experimental writes only happen inside backend commands
(``JobRunner``), which carry the backend's gate, authorization, arbitration,
watchdog and rollback.

``SimulatedDevice`` is an in-process model (``Provenance.SIMULATED``). Its
stock V/F table is a real GA104 readback, but every sample is synthetic.
``NvocDevice`` reads a physical GPU through the backend NVOC adapter with the
read-only authorization (``Provenance.MEASURED``).
"""

import json
import math
import random
import time
from dataclasses import dataclass, field
from pathlib import Path

from oc_optimize.devices import Capability, classify
from oc_optimize.nvoc import VfPoint

from ..provenance import Provenance

DATA = Path(__file__).resolve().parent.parent / "data"


@dataclass(frozen=True)
class Sample:
    t: float
    clock_mhz: float | None
    target_mhz: float | None
    voltage_mv: float | None
    power_w: float | None
    power_limit_w: float | None
    core_c: float | None
    hotspot_c: float | None
    memory_mhz: float | None
    load_pct: float | None = None
    pstate: str | None = None
    limits: tuple = ()

    def get(self, key):
        return getattr(self, key)


TELEMETRY_KEYS = ("clock_mhz", "voltage_mv", "power_w", "core_c", "hotspot_c", "memory_mhz")


class DeviceError(Exception):
    """A device read failed. ``detail`` holds the backend's own message."""

    def __init__(self, message, detail=""):
        super().__init__(message)
        self.detail = detail


@dataclass
class DeviceService:
    uuid: str
    provenance: Provenance
    info: dict = field(default_factory=dict)
    capability: Capability | None = None

    def sample(self) -> Sample:  # pragma: no cover - interface
        raise NotImplementedError

    def curve(self) -> list:  # pragma: no cover - interface
        raise NotImplementedError

    def close(self):
        pass


def load_stock_curve():
    data = json.loads((DATA / "ga104_stock_curve.json").read_text(encoding="utf-8"))
    return [VfPoint(int(i), float(mv), float(mhz), float(mhz), 0.0) for i, mv, mhz in data["points"]]


SIM_INFO = {
    "name": "NVIDIA GeForce RTX 3070", "codename": "GA104", "bios_version": "SIMULATED",
    "driver_version": "617.42", "arch": {"arch": {"GA100": "GA104"}}, "ram_type": "GDDR6",
    "ram_maker": "Samsung", "physical_frame_buffer": 8388608,
    "bus": {"bus": {"PciExpress": {"ids": {"device_id": 0x248410DE, "subsystem_id": 0x146B10DE}}}},
}

def _info(name, chip, device, subsystem, ram_maker, ram_type, mib, family="GA100"):
    return {
        "name": name, "codename": chip, "bios_version": "SIMULATED", "driver_version": "617.42",
        "arch": {"arch": {family: chip}}, "ram_type": ram_type, "ram_maker": ram_maker,
        "physical_frame_buffer": mib * 1024,
        "bus": {"bus": {"PciExpress": {"ids": {"device_id": device, "subsystem_id": subsystem}}}},
    }


# Simulated boards: (label, info, factory power limit W, curve frequency scale).
# Only the first matches a validated target; the others demonstrate the
# read-only classification of other NVIDIA cards.
PRESETS = {
    "rtx3070-fe": ("RTX 3070 FE (validated target)", SIM_INFO, 220.0, 1.0),
    "rtx3070-partner": ("RTX 3070 partner board (GA104, other subsystem)",
                        _info("NVIDIA GeForce RTX 3070", "GA104", 0x248410DE, 0x39071462, "Samsung", "GDDR6", 8192),
                        240.0, 1.0),
    "rtx3080-fe": ("RTX 3080 FE (GA102)",
                   _info("NVIDIA GeForce RTX 3080", "GA102", 0x220610DE, 0x146610DE, "Micron", "GDDR6X", 10240),
                   320.0, 0.97),
    "rtx4070": ("RTX 4070 (AD104)",
                _info("NVIDIA GeForce RTX 4070", "AD104", 0x278610DE, 0x18BD10DE, "Micron", "GDDR6X", 12282, "AD100"),
                200.0, 1.3),
}

# Simulated load scenarios: (name, description, load(t) -> 0..1).
SCENARIOS = {
    "idle": ("Idle desktop", lambda t: 0.02 + 0.02 * max(0.0, math.sin(t / 7.0))),
    "game": ("Game (variable load)", lambda t: 0.62 + 0.1 * math.sin(t / 9.0) + 0.06 * math.sin(t / 2.3)
             - (0.45 if (t % 47) < 3 else 0.0)),
    "benchmark": ("Power-limited benchmark", lambda t: 1.0 + 0.03 * math.sin(t / 3.0)),
}


def limit_reasons(value):
    """Decode NVOC's performance-decrease field. The CLI reports either a bare
    bitmask or ``{"bits": n, ...}``; anything else decodes to no reasons."""
    if isinstance(value, dict):
        value = value.get("bits")
    if not isinstance(value, int) or isinstance(value, bool):
        return ()
    return tuple(name for bit, name in ((1, "thermal"), (2, "power"), (16, "power-supply")) if value & bit)


def sample_from_status(s, t):
    """One backend status record (live or from a journal) as a ``Sample``."""
    return Sample(
        t=t, clock_mhz=s.get("clock_mhz"), target_mhz=s.get("target_clock_mhz"),
        voltage_mv=s.get("voltage_mv"), power_w=s.get("power_draw_w"), power_limit_w=s.get("power_limit_w"),
        core_c=s.get("core_c"), hotspot_c=s.get("hotspot_c"), memory_mhz=s.get("memory_clock_mhz"),
        pstate=s.get("pstate"), limits=limit_reasons(s.get("performance_decrease")),
    )


class SimulatedDevice(DeviceService):
    """Synthetic GA104-like card at stock. Power model calibrated to the
    measured stock operating points (Steel Nomad ~1813 MHz at ~0.9 V and
    220 W; a lighter game ~1929 MHz at 1.05 V and ~201 W)."""

    IDLE_W, COEFF, AMBIENT_C = 25.0, 133.7, 30.0
    STOCK_PEAK_MV = 1075.0

    def __init__(self, uuid="GPU-00000000-0000-4000-8000-000000000000", seed=7, scenario="game",
                 preset="rtx3070-fe", clock=time.monotonic):
        _label, info, power_limit_w, scale = PRESETS[preset]
        super().__init__(uuid=uuid, provenance=Provenance.SIMULATED, info=dict(info))
        self.preset = preset
        self.capability = classify(self.info, {"power_limit_w": power_limit_w})
        self.random = random.Random(seed)
        self.scenario = scenario
        self.power_limit_w = power_limit_w
        self.clock = clock
        self.start = clock()
        self.core_c = self.hotspot_c = 34.0
        self.last = None
        self._curve = [VfPoint(p.index, p.voltage_mv, round(p.frequency_mhz * scale / 15) * 15,
                               round(p.default_mhz * scale / 15) * 15, 0.0) for p in load_stock_curve()]
        self.COEFF = self.COEFF * power_limit_w / 220.0 / scale
        self._points = [(p.voltage_mv, p.frequency_mhz) for p in self._curve if 700 <= p.voltage_mv <= self.STOCK_PEAK_MV]

    def set_scenario(self, name):
        if name not in SCENARIOS:
            raise ValueError(f"Unknown scenario {name}")
        self.scenario = name

    def curve(self):
        return list(self._curve)

    def _power(self, load, mv, mhz):
        return self.IDLE_W + load * self.COEFF * (mhz / 1000) * (mv / 1000) ** 2

    def sample(self):
        now = self.clock()
        t = now - self.start
        dt = 0.5 if self.last is None else max(0.05, min(5.0, now - self.last))
        self.last = now
        load = max(0.0, min(1.05, SCENARIOS[self.scenario][1](t)))
        limits = []
        if load < 0.08:
            mv, mhz, memory, pstate = 700.0 - 100 * (load < 0.05), 210.0 + 1000 * load, 405.0, "P8"
            power = 18.0 + 40 * load
        else:
            mv, mhz = self._points[-1]
            for v, f in reversed(self._points):
                mv, mhz = v, f
                if self._power(load, v, f) <= self.power_limit_w * 0.995:
                    break
            if (mv, mhz) != self._points[-1]:
                limits.append("power")
            power = self._power(load, mv, mhz)
            memory, pstate = 7001.0, "P0"
        heat = 0.2 * power
        alpha = 1 - math.exp(-dt / 25.0)
        self.core_c += (self.AMBIENT_C + heat - self.core_c) * alpha
        self.hotspot_c = self.core_c + 0.06 * power
        jitter = self.random.uniform
        effective = mhz * 0.994 + jitter(-4, 4) if pstate == "P0" else mhz
        return Sample(
            t=now, clock_mhz=round(effective, 1), target_mhz=mhz, voltage_mv=mv,
            power_w=round(min(power + jitter(-1.5, 1.5), self.power_limit_w + 0.4), 1), power_limit_w=self.power_limit_w,
            core_c=round(self.core_c + jitter(-0.2, 0.2), 1), hotspot_c=round(self.hotspot_c + jitter(-0.3, 0.3), 1),
            memory_mhz=memory, load_pct=round(100 * min(load, 1.0), 1), pstate=pstate, limits=tuple(limits),
        )


class NvocDevice(DeviceService):
    """Physical GPU through the backend NVOC adapter, read-only authorization.

    The backend ``Nvoc`` constructor verifies the pinned interface; every
    call is a reader command. Nothing here can write: ``Nvoc`` is created
    unsupervised, which forces ``READ_ONLY`` authorization in the backend.
    """

    def __init__(self, binary, uuid, *, driver_version=None, prefix=()):
        from oc_optimize.nvoc import Nvoc

        try:
            self.nvoc = Nvoc(binary, uuid, supervised=False, prefix=prefix)
            info = self.nvoc.identity()
            status = self.nvoc.status()
        except Exception as exc:  # backend raises ScanError/ControlFailure/OSError
            raise DeviceError("Could not read the GPU through NVOC", str(exc)) from exc
        provenance = Provenance.EMULATED if self.nvoc.emulated else Provenance.MEASURED
        super().__init__(uuid=uuid, provenance=provenance, info=info,
                         capability=classify(info, status, driver_version=driver_version))

    def sample(self):
        try:
            s = self.nvoc.status()
        except Exception as exc:
            raise DeviceError("Telemetry read failed", str(exc)) from exc
        return sample_from_status(s, time.monotonic())

    def curve(self):
        try:
            return self.nvoc.curve()
        except Exception as exc:
            raise DeviceError("V/F table read failed", str(exc)) from exc
