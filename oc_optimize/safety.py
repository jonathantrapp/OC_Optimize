"""Hardware safety envelope, telemetry validation and failure classification.

Nothing here talks to a device. The hardware controller and the independent
hardware watchdog both use these checks so their verdicts cannot diverge.
"""

from dataclasses import asdict, dataclass

from .model import ScanError, finite_number

# Factory envelope for the supervised RTX 3070 FE target. The values can be
# tightened on the command line but never raised.
FACTORY_BOARD_W = 220
MAX_CORE_C = 80
MAX_HOTSPOT_C = 95
# The guarded native interface refuses voltage-point locks above 1,100 mV.
# A telemetry reading above the configured ceiling is either a protection
# failure or corrupt telemetry; both stop the experiment.
MAX_VOLTAGE_MV = 1100
# A loaded or idle Ampere core never reports below this; zero or a tiny value
# means the reading is missing or corrupt rather than a real voltage.
MIN_PLAUSIBLE_MV = 400
MAX_PLAUSIBLE_CLOCK_MHZ = 3000
MAX_PLAUSIBLE_MEMORY_MHZ = 12000


class Inconclusive(ScanError):
    """The trial did not exercise the requested operating point (for example
    power- or thermal-limited below a locked voltage bin). Not a pass and not
    a stability failure."""


class Unrepresentable(Inconclusive):
    """The driver's curve normalization would not run the requested point at
    the requested frequency. Neither a pass nor a stability failure."""


class CandidateFailure(ScanError):
    """Ordinary candidate instability: a detector, validation, application or
    throughput failure while the control plane still behaved. Recoverable
    after verified stock rollback and a clean stock baseline."""

    kind = "unstable"


class DriverReset(CandidateFailure):
    """A new Windows display-driver reset event during a candidate. The driver
    recovered, but recovery is only accepted after stock state and a stock
    workload are verified again."""

    kind = "driver_reset"


class LimitStop(ScanError):
    """Temperature or power reached a stop threshold. Recoverable by
    cooldown; the trial is inconclusive rather than unstable."""


class ControlFailure(ScanError):
    """Unrecoverable control-plane failure: invalid telemetry, readback
    mismatch, protection-plane change, NVOC timeout, or failed rollback.
    The campaign stops completely."""


class EmergencyStop(ControlFailure):
    """The per-GPU emergency stop is latched (the hardware watchdog tripped,
    or the controller lost its watchdog). No experimental write may execute
    until ``hardware-recover`` verifies stock and clears the latch."""


@dataclass(frozen=True)
class Envelope:
    board_w: int = FACTORY_BOARD_W
    core_c: int = 78
    hotspot_c: int = 93
    start_core_c: int = 70
    start_hotspot_c: int = 85
    max_voltage_mv: int = MAX_VOLTAGE_MV

    def __post_init__(self):
        bounds = {
            "board_w": (100, FACTORY_BOARD_W), "core_c": (50, MAX_CORE_C),
            "hotspot_c": (60, MAX_HOTSPOT_C), "start_core_c": (30, MAX_CORE_C),
            "start_hotspot_c": (40, MAX_HOTSPOT_C), "max_voltage_mv": (600, MAX_VOLTAGE_MV),
        }
        for key, (low, high) in bounds.items():
            value = getattr(self, key)
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{key} must be an integer in [{low}, {high}]")
        if self.start_core_c >= self.core_c or self.start_hotspot_c >= self.hotspot_c:
            raise ValueError("Start temperatures must be below the stop thresholds")

    def as_dict(self):
        return asdict(self)


def telemetry_fault(sample, envelope=None, *, require_hotspot=False, factory_limit_w=None,
                    require_memory=False, start=False):
    """Return None for valid telemetry inside the envelope, else a message.

    Missing or implausible required readings are reported with the prefix
    ``Invalid telemetry`` (a control failure). Envelope breaches are reported
    without it (a limit stop).
    """
    envelope = envelope or Envelope()
    required = ["core_c", "power_limit_w", "power_draw_w", "voltage_mv", "clock_mhz"]
    if require_memory:
        required.append("memory_clock_mhz")
    for key in required:
        value = sample.get(key)
        if not finite_number(value) or isinstance(value, bool):
            return f"Invalid telemetry: required reading {key} is missing"
    hotspot = sample.get("hotspot_c")
    if hotspot is None and require_hotspot:
        return "Invalid telemetry: hotspot sensor disappeared during the trial"
    if hotspot is not None and (not finite_number(hotspot) or hotspot <= 0):
        return "Invalid telemetry: hotspot reading is not a positive temperature"
    if sample["core_c"] <= 0:
        return "Invalid telemetry: core temperature is not positive"
    if not MIN_PLAUSIBLE_MV <= sample["voltage_mv"]:
        return f"Invalid telemetry: core voltage {sample['voltage_mv']} mV is implausible"
    if sample["voltage_mv"] > envelope.max_voltage_mv:
        return (f"Invalid telemetry: core voltage {sample['voltage_mv']} mV exceeds the "
                f"{envelope.max_voltage_mv} mV ceiling")
    if not 0 < sample["clock_mhz"] <= MAX_PLAUSIBLE_CLOCK_MHZ:
        return f"Invalid telemetry: graphics clock {sample['clock_mhz']} MHz is implausible"
    memory = sample.get("memory_clock_mhz")
    if memory is not None and (not finite_number(memory) or not 0 < memory <= MAX_PLAUSIBLE_MEMORY_MHZ):
        return f"Invalid telemetry: memory clock {memory} MHz is implausible"
    if sample["power_draw_w"] < 0:
        return "Invalid telemetry: negative board power"
    if not 0 < sample["power_limit_w"] <= envelope.board_w:
        return f"Enforced board power limit {sample['power_limit_w']} W is outside the {envelope.board_w} W envelope"
    if factory_limit_w is not None and abs(sample["power_limit_w"] - factory_limit_w) > .5:
        return (f"Enforced board power limit changed from the factory {factory_limit_w} W "
                f"to {sample['power_limit_w']} W")
    if sample["power_draw_w"] > envelope.board_w:
        return f"Board power draw {sample['power_draw_w']} W exceeded the {envelope.board_w} W envelope"
    core_limit = envelope.start_core_c if start else envelope.core_c
    hotspot_limit = envelope.start_hotspot_c if start else envelope.hotspot_c
    if sample["core_c"] >= core_limit:
        return f"Core reached the {core_limit} °C {'start' if start else 'stop'} threshold"
    if hotspot is not None and hotspot >= hotspot_limit:
        return f"Hotspot reached the {hotspot_limit} °C {'start' if start else 'stop'} threshold"
    return None


def raise_for_telemetry(sample, envelope=None, **kwargs):
    fault = telemetry_fault(sample, envelope, **kwargs)
    if fault is None:
        return
    if fault.startswith("Invalid telemetry") or "power limit" in fault:
        raise ControlFailure(fault)
    raise LimitStop(fault)


def classify(exc):
    """Map an exception to an outcome class for the trial journal."""
    if isinstance(exc, DriverReset):
        return "driver_reset"
    if isinstance(exc, CandidateFailure):
        return "unstable"
    if isinstance(exc, Inconclusive):
        return "inconclusive"
    if isinstance(exc, LimitStop):
        return "limit"
    if isinstance(exc, KeyboardInterrupt):
        return "interrupted"
    return "control_failure"


RECOVERABLE = {"unstable", "driver_reset", "inconclusive", "limit"}
