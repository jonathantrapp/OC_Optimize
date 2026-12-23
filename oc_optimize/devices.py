"""GPU identity, architecture knowledge and support classification.

Nothing here talks to a device. ``classify`` turns an NVOC ``get-info``
readback (and optionally one ``get-status`` telemetry sample) into a
``Capability``: what the card is, what OC Optimize knows about its V/F
behaviour, and whether experimental writes may ever be authorized for it.

The rule is conservative by construction. Writes are only possible for a
*validated target*: an exact board identity whose driver V/F semantics were
measured and modelled (``vfcurve.py``) and whose safety envelope was
characterized. Every other NVIDIA GPU is classified for **read-only** use
(monitoring, curve viewing, history, diagnostics), however similar it looks.
Adding a target is a code change backed by measurements, never a setting.
"""

from dataclasses import asdict, dataclass, field

from .safety import FACTORY_BOARD_W, MAX_VOLTAGE_MV

NVIDIA_VENDOR = 0x10DE

# Support levels, most to least capable.
VALIDATED = "validated"      # exact measured target: supervised writes may be authorized
READ_ONLY = "read-only"      # recognised NVIDIA GPU: monitoring and analysis only
UNSUPPORTED = "unsupported"  # unreadable or non-NVIDIA identity: nothing but diagnostics
LEVELS = (VALIDATED, READ_ONLY, UNSUPPORTED)


@dataclass(frozen=True)
class Architecture:
    """What is publicly known about an NVIDIA architecture's V/F interface.

    ``core_step_mhz`` is the frequency granularity of the public V/F table;
    ``point_curve`` says whether NVAPI exposes a per-point graphics curve.
    ``semantics`` names the measured normalization model, or ``None`` when
    the driver's curve normalization on this architecture is unmeasured.
    """

    family: str
    name: str
    generation: int
    core_step_mhz: int
    point_curve: bool
    semantics: str | None = None
    notes: str = ""


ARCHITECTURES = {
    "GP": Architecture("GP", "Pascal", 10, 13, True, notes="V/F curve exposed; boost 3.0 bins ~12.5-13 MHz"),
    "GV": Architecture("GV", "Volta", 11, 15, True),
    "TU": Architecture("TU", "Turing", 12, 15, True),
    "GA": Architecture("GA", "Ampere", 13, 15, True, notes="GA104/617.42 normalization measured"),
    "AD": Architecture("AD", "Ada Lovelace", 14, 15, True),
    "GB": Architecture("GB", "Blackwell", 15, 15, True),
}

# Chip code -> marketing class, used only for display.
KNOWN_CHIPS = {
    "GP102": "Pascal high-end", "GP104": "Pascal upper mid-range", "GP106": "Pascal mid-range",
    "TU102": "Turing high-end", "TU104": "Turing upper mid-range", "TU106": "Turing mid-range",
    "TU116": "Turing GTX", "TU117": "Turing GTX entry",
    "GA102": "Ampere high-end", "GA103": "Ampere upper mid-range", "GA104": "Ampere upper mid-range",
    "GA106": "Ampere mid-range", "GA107": "Ampere entry",
    "AD102": "Ada high-end", "AD103": "Ada upper mid-range", "AD104": "Ada mid-range",
    "AD106": "Ada mid-range", "AD107": "Ada entry",
    "GB202": "Blackwell high-end", "GB203": "Blackwell upper mid-range", "GB205": "Blackwell mid-range",
    "GB206": "Blackwell mid-range", "GB207": "Blackwell entry",
}


@dataclass(frozen=True)
class ValidatedTarget:
    """An exact board identity with measured driver semantics and envelope."""

    key: str
    label: str
    chip: str
    device_id: int
    subsystem_id: int
    ram_type: str
    ram_maker: str
    frame_buffer_kib: tuple
    measured_driver: str
    semantics: str
    factory_board_w: int
    max_voltage_mv: int
    name_contains: str


RTX_3070_FE = ValidatedTarget(
    key="rtx3070-fe-ga104-samsung",
    label="GeForce RTX 3070 Founders Edition (GA104, Samsung GDDR6 8 GB)",
    chip="GA104",
    device_id=0x248410DE,
    subsystem_id=0x146B10DE,
    ram_type="GDDR6",
    ram_maker="Samsung",
    frame_buffer_kib=(8_000_000, 8_388_608),
    measured_driver="617.42",
    semantics="ga104-617.42",
    factory_board_w=FACTORY_BOARD_W,
    max_voltage_mv=MAX_VOLTAGE_MV,
    name_contains="RTX 3070",
)
TARGETS = (RTX_3070_FE,)


@dataclass(frozen=True)
class Capability:
    """Classification of one GPU. ``writes_allowed`` is the only switch the
    rest of the system may consult for experimental writes, and it is True
    only at ``VALIDATED``. The backend gate, authorization, watchdog and
    arbitration still apply on top of it."""

    name: str
    chip: str | None
    architecture: str | None
    generation: int | None
    device_id: int | None
    subsystem_id: int | None
    vram_mib: int | None
    ram: str | None
    driver: str | None
    level: str
    target: str | None
    semantics: str | None
    core_step_mhz: int | None
    reasons: tuple = ()
    warnings: tuple = ()
    envelope: dict = field(default_factory=dict)

    @property
    def writes_allowed(self):
        return self.level == VALIDATED

    def as_dict(self):
        data = asdict(self)
        data["writes_allowed"] = self.writes_allowed
        return data

    def summary(self):
        if self.level == VALIDATED:
            return f"{self.name}: validated target ({self.target}); supervised writes possible after the gate"
        why = "; ".join(self.reasons) or "not a validated target"
        return f"{self.name}: {self.level} ({why})"


def _ids(info):
    ids = ((info.get("bus") or {}).get("bus") or {}).get("PciExpress", {}).get("ids", {}) if isinstance(info, dict) else {}
    device, subsystem = ids.get("device_id"), ids.get("subsystem_id")
    return (device if type(device) is int else None, subsystem if type(subsystem) is int else None)


def chip_code(info, arch_only=False):
    """The chip code (for example ``GA104``) from NVOC's arch readback
    (``{"arch": {"GA100": "GA104"}}``: architecture enum -> chip) or, unless
    ``arch_only``, the codename field."""
    arch = (info.get("arch") or {}).get("arch") if isinstance(info, dict) else None
    if isinstance(arch, dict) and len(arch) == 1:
        value = next(iter(arch.values()))
        if isinstance(value, str) and value:
            return value.upper()
    if arch_only:
        return None
    codename = info.get("codename") if isinstance(info, dict) else None
    return codename.upper() if isinstance(codename, str) and codename else None


def architecture_of(chip):
    if not chip:
        return None
    return ARCHITECTURES.get(chip[:2])


def _matches(target, info, chip, device, subsystem):
    buffer = info.get("physical_frame_buffer") or 0
    low, high = target.frame_buffer_kib
    mismatches = []
    if target.name_contains not in (info.get("name") or ""):
        mismatches.append("name")
    if chip != target.chip:
        mismatches.append("chip")
    if device != target.device_id:
        mismatches.append("PCI device")
    if subsystem != target.subsystem_id:
        mismatches.append("board subsystem")
    if info.get("ram_type") != target.ram_type or info.get("ram_maker") != target.ram_maker:
        mismatches.append("memory type/vendor")
    if not (type(buffer) is int and low <= buffer <= high):
        mismatches.append("memory size")
    return mismatches


def classify(info, status=None, *, driver_version=None):
    """Classify a GPU from its ``get-info`` readback.

    ``driver_version`` is the driver the operator requires (the CLI's
    ``--driver``). A validated target on a driver other than the one its
    semantics were measured on stays writable only when the operator named
    that driver explicitly; the driver difference is always reported.
    """
    if not isinstance(info, dict):
        return Capability("Unknown device", None, None, None, None, None, None, None, None,
                          UNSUPPORTED, None, None, None, ("no identity readback",))
    name = info.get("name") or "Unknown NVIDIA GPU"
    chip = chip_code(info)
    arch = architecture_of(chip)
    device, subsystem = _ids(info)
    buffer = info.get("physical_frame_buffer")
    vram = buffer // 1024 if type(buffer) is int and buffer > 0 else None
    ram = " ".join(x for x in (info.get("ram_maker"), info.get("ram_type")) if x) or None
    driver = info.get("driver_version")
    common = dict(name=name, chip=chip, architecture=arch.name if arch else None,
                  generation=arch.generation if arch else None, device_id=device, subsystem_id=subsystem,
                  vram_mib=vram, ram=ram, driver=driver, core_step_mhz=arch.core_step_mhz if arch else None)

    if device is not None and device & 0xFFFF != NVIDIA_VENDOR:
        return Capability(**common, level=UNSUPPORTED, target=None, semantics=None,
                          reasons=("not an NVIDIA device",))
    if arch is None:
        return Capability(**common, level=UNSUPPORTED, target=None, semantics=None,
                          reasons=(f"unknown architecture for chip {chip or '?'}",))

    warnings = []
    factory_w = (status or {}).get("power_limit_w") if isinstance(status, dict) else None
    for target in TARGETS:
        # Target matching uses the NVAPI architecture readback only.
        mismatches = _matches(target, info, chip_code(info, arch_only=True), device, subsystem)
        if mismatches:
            continue
        required = driver_version or target.measured_driver
        if driver != required:
            return Capability(**common, level=READ_ONLY, target=target.key, semantics=None,
                              reasons=(f"driver {driver} is not the required {required}",))
        if driver != target.measured_driver:
            warnings.append(f"V/F semantics were measured on driver {target.measured_driver}, not {driver}: "
                            "the integration gate re-checks them")
        envelope = {"board_w": target.factory_board_w, "core_c": 78, "hotspot_c": 93,
                    "max_voltage_mv": target.max_voltage_mv}
        return Capability(**common, level=VALIDATED, target=target.key, semantics=target.semantics,
                          warnings=tuple(warnings), envelope=envelope)

    reasons = []
    if not arch.point_curve:
        reasons.append(f"{arch.name} exposes no per-point V/F curve")
    reasons.append(f"{chip} board {device_hex(device)}/{device_hex(subsystem)} is not a validated target")
    if arch.semantics is None:
        reasons.append(f"{arch.name} driver curve normalization is unmeasured")
    envelope = {}
    if isinstance(factory_w, (int, float)) and factory_w > 0:
        # Informational only: read-only GPUs are monitored against their own
        # enforced limit, never written.
        envelope = {"board_w": float(factory_w)}
    return Capability(**common, level=READ_ONLY, target=None, semantics=None,
                      reasons=tuple(reasons), envelope=envelope)


def device_hex(value):
    return f"{value:08X}" if type(value) is int else "?"


__all__ = ["ARCHITECTURES", "Architecture", "Capability", "KNOWN_CHIPS", "LEVELS", "READ_ONLY", "RTX_3070_FE",
           "TARGETS", "UNSUPPORTED", "VALIDATED", "ValidatedTarget", "architecture_of", "chip_code", "classify"]
