from dataclasses import dataclass
from math import isfinite
from typing import NamedTuple


class ScanError(Exception):
    """A scan cannot safely continue."""


MODE = "SIMULATED"
VOLTAGES = tuple(range(700, 1051, 25))
REFERENCE_MV = 925
WORKLOADS = ("compute", "memory", "graphics", "mixed")
AMBIENTS = (22, 30)
CORE_STEP = 15
MEMORY_STEP = 100


@dataclass(frozen=True)
class Limits:
    board_w: int = 220
    core_c: int = 80
    hotspot_c: int = 95
    voltage_mv: int = 1050
    max_core_mhz: int = 150
    max_memory_mhz: int = 1200

    def __post_init__(self):
        ranges = {
            "board_w": (100, 220),
            "core_c": (50, 80),
            "hotspot_c": (60, 95),
            "voltage_mv": (700, 1050),
            "max_core_mhz": (0, 150),
            "max_memory_mhz": (0, 1200),
        }
        for key, (low, high) in ranges.items():
            value = getattr(self, key)
            if type(value) is not int or not low <= value <= high:
                raise ValueError(f"{key} must be an integer in [{low}, {high}]")
        if self.hotspot_c < self.core_c:
            raise ValueError("Hotspot ceiling must be at least the core ceiling")

    @property
    def voltages(self):
        return tuple(mv for mv in VOLTAGES if mv <= self.voltage_mv)

    @property
    def reference(self):
        return min(self.voltages[-1], REFERENCE_MV)

    @property
    def stock(self):
        return Setting(self.reference, 0, 0)

    def check(self, setting):
        if (
            type(setting.voltage_mv) is not int
            or type(setting.core_mhz) is not int
            or type(setting.memory_mhz) is not int
            or setting.voltage_mv not in self.voltages
            or not 0 <= setting.core_mhz <= self.max_core_mhz
            or not 0 <= setting.memory_mhz <= self.max_memory_mhz
            or setting.core_mhz % CORE_STEP
            or setting.memory_mhz % MEMORY_STEP
        ):
            raise ScanError(f"Setting outside the scan envelope: {setting}")


class Setting(NamedTuple):
    voltage_mv: int
    core_mhz: int
    memory_mhz: int


def check_readback(readback, expected, limits):
    # Verify the limit plane as well as request-plane offsets after every write.
    wanted = {
        "voltage_mv": expected.voltage_mv,
        "core_mhz": expected.core_mhz,
        "memory_mhz": expected.memory_mhz,
        "voltage_boost_pct": 0,
        "board_limit_w": limits.board_w,
        "core_limit_c": limits.core_c,
        "hotspot_limit_c": limits.hotspot_c,
    }
    if any(type(readback.get(key)) is not int or readback[key] != value
           for key, value in wanted.items()):
        raise ScanError(f"Settings readback mismatch (expected {wanted}, got {readback})")


def temperature_or_power_fault(sample, limits):
    required = ("core_c", "board_w", "voltage_mv", "clock_mhz", "score")
    if (
        any(not finite_number(sample.get(key)) or sample[key] <= 0 for key in required)
        or any(type(sample.get(key)) is not int or sample[key] < 0
               for key in ("compute_errors", "memory_errors", "generation"))
    ):
        return "invalid_telemetry"
    hotspot = sample.get("hotspot_c")
    if hotspot is not None and not finite_number(hotspot):
        return "invalid_telemetry"
    if (
        not 0 < sample["board_w"] <= limits.board_w
        or not 0 < sample["voltage_mv"] <= limits.voltage_mv
        or sample["core_c"] >= limits.core_c
        or (hotspot is not None and hotspot >= limits.hotspot_c)
    ):
        return "limit_breach"
    return None


def finite_number(value):
    return type(value) in (int, float) and isfinite(value)
