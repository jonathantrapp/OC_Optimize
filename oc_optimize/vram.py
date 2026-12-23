"""VRAM characterization within explicitly authorized NVAPI bounds.

Units. OC Optimize writes the NVAPI P0 memory-domain frequency delta in MHz
("NVAPI MHz"). The relation to (a) the memory clock NVAPI/NVML report and
(b) the MSI Afterburner memory slider is *measured*, not assumed:

* ``clock_ratio`` = change in the measured loaded memory clock per NVAPI MHz
  written, from the supervised integration test (a -200 MHz underclock).
* ``afterburner_ratio`` = NVAPI P0 delta per Afterburner slider MHz, from
  ``hardware-memory-units``: the operator sets a known offset in Afterburner,
  then OC Optimize reads the resulting NVAPI P0 delta (read-only).

Until both are recorded, reports print NVAPI MHz only and mark any
Afterburner equivalent as unverified.

Detection. A probe fails on any CUDA validation/detector error, a stressor
or Vulkan error, or a throughput regression: memtest_vulkan bandwidth falling
more than ``regression`` below the best lower passing offset (GDDR6 error
detection and replay can cost bandwidth before any error is visible).

The regression check needs ``memtest`` (operator-supplied memtest_vulkan,
whose P0 bandwidth repeats within 0.3 %). Without it the scan checks integrity
only and says so: the stressor's ``vram`` work rate varies by +-5 % between
identical stock runs and by up to 3x between runs of different length, so it
must not decide regressions (alpha.7: it rejected a clean +50 MHz at 0.31x).

Thermals. memtest_vulkan is power-bound: at stock it drew 217 W and took the
GA104 core from 50 to 78 °C (the envelope stop) in 41 s. Its bandwidth is
memory-bound, so bandwidth trials (the stock ``vram-bandwidth`` reference and
every screen) lock the core at a low voltage bin (``memtest_lock_mv``, below
stock): measured 800 mV lock, 143 W, 68 °C core, 745.6 vs 747.4 GB/s on two
stock runs (0.25 %), the same bandwidth as unlocked. The heat soak stays
unlocked (``vram`` + ``mixed``), because memory failures appear hot.
"""

from dataclasses import dataclass

from .hardware import TrialSpec
from .memtest import MIN_SECONDS as MEMTEST_MIN_SECONDS
from .model import ScanError
from .nvoc import utc_now
from .search import Bracket
from .vf import outcome_line
from .workloads import primary_rate


@dataclass
class VramConfig:
    max_mhz: int
    min_mhz: int = 0
    step_mhz: int = 50
    screen_seconds: int = 60
    regression: float = .015
    soak_minutes: int = 20
    margin_mhz: int = 50
    max_trials: int = 40
    memtest: bool = False
    memtest_lock_mv: int = 800

    def __post_init__(self):
        ints = (self.max_mhz, self.min_mhz, self.step_mhz, self.margin_mhz, self.max_trials)
        if any(type(value) is not int for value in ints):
            raise ValueError("Memory offsets, step, margin and trial budget must be integers")
        if not 0 <= self.min_mhz < self.max_mhz or self.step_mhz < 10 or not 0 <= self.margin_mhz <= 1000:
            raise ValueError("Use 0 <= min < max memory offsets, a step of at least 10 MHz and a 0–1000 MHz margin")
        if not 0 < self.regression < .2 or not 20 <= self.screen_seconds <= 900 or not 5 <= self.soak_minutes <= 60:
            raise ValueError("Use a 0–20 % regression threshold, 20–900 s screens and a 5–60 minute soak")
        if not 1 <= self.max_trials <= 500:
            raise ValueError("Use a memory trial budget of 1–500")
        if type(self.memtest_lock_mv) is not int or not 600 <= self.memtest_lock_mv <= 1000:
            raise ValueError("Use a 600–1000 mV core lock for memtest bandwidth trials")
        if self.memtest and self.screen_seconds < MEMTEST_MIN_SECONDS:
            raise ValueError(f"memtest_vulkan bandwidth screens need at least {MEMTEST_MIN_SECONDS} s")
        Bracket(self.floor_mhz, self.max_mhz, self.step_mhz)  # rejects an empty probe grid

    @property
    def floor_mhz(self):
        """Lowest offset ever probed. Offset 0 is the stock reference workload
        (reported as ``baseline``), never a probe."""
        return max(self.min_mhz, self.step_mhz)


def screen_workloads(config):
    return ["vram", f"memtest@{config.screen_seconds}"] if config.memtest else ["vram"]


def soak_workloads(config):
    return [f"vram@{config.soak_minutes * 60}", "mixed@120"]


def lock_bin(curve, lock_mv):
    """Driver bin for the memtest core lock: the highest at or below it."""
    eligible = [point for point in curve if point["voltage_mv"] <= lock_mv]
    if not eligible:
        raise ScanError(f"No V/F bin at or below {lock_mv} mV for the memtest core lock")
    return max(eligible, key=lambda point: point["voltage_mv"])


def expected_clock(stock_mhz, offset, ratio):
    return stock_mhz + offset * ratio


def memory_spec(offset, workloads, seconds, campaign, phase, expect_mhz, lock=None):
    expect = {"memory_mhz": expect_mhz}
    if lock is not None:
        expect.update(voltage_mv=lock["voltage_mv"], frequency_mhz=lock["default_mhz"])
    return TrialSpec(phase=phase, kind="memory", workloads=tuple(workloads), seconds=seconds, memory_mhz=offset,
                     lock_point=None if lock is None else lock["index"], expect=expect, campaign=campaign,
                     note=f"memory {offset:+d} NVAPI MHz" + (f", core locked at {lock['voltage_mv']:g} mV"
                                                             if lock is not None else ""))


def characterize_memory(session, config, campaign, calibration, completed=None, progress=print):
    reference = session.baseline.reference.get("vram")
    stock = session.baseline.stock_memory_mhz
    if reference is None or stock is None:
        raise ScanError("A stock VRAM reference with a measured memory clock is required")
    ratio = calibration.get("clock_ratio")
    if ratio is None or not .2 <= ratio <= 5:
        raise ScanError("Run hardware-integration-test first: the memory clock ratio is not calibrated")
    completed = completed or {}
    lock = lock_bin(session.baseline.curve, config.memtest_lock_mv) if config.memtest else None
    floor = config.floor_mhz
    bracket = Bracket(floor, config.max_mhz, config.step_mhz, floor)
    log = []
    trials = 0

    def run(offset, phase, workloads, seconds):
        nonlocal trials
        key = (phase, offset)
        if key not in completed:
            if trials >= config.max_trials:
                raise ScanError("Memory trial budget exhausted")
            trials += 1
            progress(f"{phase:12} memory {offset:+5d} NVAPI MHz")
            completed[key] = session.trial(memory_spec(
                offset, workloads, seconds, campaign, phase, expected_clock(stock, offset, ratio),
                lock if phase in ("vram-bandwidth", "vram-screen") else None))
            progress(outcome_line(completed[key]))
        return completed[key]

    def bandwidth(record):
        return primary_rate(record["results"]["memtest"]) if config.memtest else None

    # The locked stock memtest trial is the bandwidth baseline for regression
    # checks; it is not a probe, so probing starts at the minimum. Without
    # memtest there is no sound throughput check.
    rates = None
    if config.memtest:
        record = run(0, "vram-bandwidth", (f"memtest@{config.screen_seconds}",), config.screen_seconds)
        if record["outcome"] != "passed":
            raise ScanError(f"Stock memtest_vulkan bandwidth reference did not pass: {record['fault']}")
        rates = {0: bandwidth(record)}

    while (offset := bracket.next()) is not None:
        record = run(offset, "vram-screen", tuple(screen_workloads(config)), config.screen_seconds)
        entry = {"offset_mhz": offset, "trial": record["id"], "outcome": record["outcome"], "fault": record["fault"]}
        if record["outcome"] == "passed" and rates is not None:
            rate = bandwidth(record)
            best_lower = max(value for key, value in rates.items() if key < offset)
            entry["bandwidth_gbps"] = rate
            entry["bandwidth_ratio"] = rate / rates[0]
            if rate < best_lower * (1 - config.regression):
                entry["outcome"] = "throughput_regression"
                bracket.record(offset, "fail")
            else:
                rates[offset] = rate
                bracket.record(offset, "pass")
        elif record["outcome"] == "passed":
            bracket.record(offset, "pass")
        elif record["outcome"] in ("unstable", "driver_reset"):
            bracket.record(offset, "fail")
        else:
            bracket.record(offset, "inconclusive")
        log.append(entry)

    screened = bracket.stable

    def on_grid(value):
        value = value // config.step_mhz * config.step_mhz
        return value if value >= floor else None

    # Heat soak: start one margin below the screened result and step down by
    # at least one grid step after each failure, so every iteration either
    # tests a new, strictly lower offset or ends. Never below the minimum.
    candidate = None if screened is None else on_grid(screened - config.margin_mhz)
    decrement = max(config.margin_mhz, config.step_mhz)
    soak = soaked = None
    while candidate is not None:
        record = run(candidate, "vram-soak", tuple(soak_workloads(config)), config.screen_seconds)
        soak = {"offset_mhz": candidate, "trial": record["id"], "outcome": record["outcome"], "fault": record["fault"]}
        if soak["outcome"] == "passed":
            soaked = candidate
            break
        if soak["outcome"] not in ("unstable", "driver_reset"):
            break
        candidate = on_grid(candidate - decrement)
    return {
        "at": utc_now(), "campaign": campaign, "units": "NVAPI P0 memory delta MHz",
        "clock_ratio": ratio, "stock_memory_mhz": stock, "authorized": [config.min_mhz, config.max_mhz],
        "probes": log, "screened_stable_mhz": screened, "first_failed_mhz": bracket.ceiling,
        "coverage": bracket.status, "heat_soaked_mhz": soaked, "soak": soak, "margin_mhz": config.margin_mhz,
        "baseline": {"offset_mhz": 0, "source": "stock reference workload (not a probe)",
                     "bandwidth_gbps": rates[0] if rates else None},
        "memtest_lock": lock,
        "throughput_check": "memtest_vulkan bandwidth (core-locked)" if rates else "none (integrity only: no memtest_vulkan)",
    }


def afterburner_mapping(nvapi_delta_mhz, afterburner_mhz):
    if afterburner_mhz == 0 or nvapi_delta_mhz == 0:
        raise ValueError("Set a non-zero Afterburner memory offset before measuring")
    return nvapi_delta_mhz / afterburner_mhz
