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
or Vulkan error, or a throughput regression: the memory work rate falling
more than ``regression`` below the best lower passing offset (GDDR6 error
detection and replay can cost bandwidth before any error is visible).
"""

from dataclasses import dataclass

from .hardware import TrialSpec
from .model import ScanError
from .nvoc import utc_now
from .search import Bracket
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

    def __post_init__(self):
        if not 0 <= self.min_mhz < self.max_mhz or self.step_mhz < 10 or self.margin_mhz < 0:
            raise ValueError("Use 0 <= min < max memory offsets, a step of at least 10 MHz and a non-negative margin")
        if not 0 < self.regression < .2 or not 20 <= self.screen_seconds <= 900 or not 5 <= self.soak_minutes <= 60:
            raise ValueError("Use a 0–20 % regression threshold, 20–900 s screens and a 5–60 minute soak")


def expected_clock(stock_mhz, offset, ratio):
    return stock_mhz + offset * ratio


def memory_spec(offset, workloads, seconds, campaign, phase, expect_mhz):
    return TrialSpec(phase=phase, kind="memory", workloads=tuple(workloads), seconds=seconds, memory_mhz=offset,
                     expect={"memory_mhz": expect_mhz}, campaign=campaign,
                     note=f"memory {offset:+d} NVAPI MHz")


def characterize_memory(session, config, campaign, calibration, completed=None, progress=print):
    reference = session.baseline.reference.get("vram")
    stock = session.baseline.stock_memory_mhz
    if reference is None or stock is None:
        raise ScanError("A stock VRAM reference with a measured memory clock is required")
    ratio = calibration.get("clock_ratio")
    if ratio is None or not .2 <= ratio <= 5:
        raise ScanError("Run hardware-integration-test first: the memory clock ratio is not calibrated")
    completed = completed or {}
    rates = {0: primary_rate(reference)}
    bracket = Bracket(config.min_mhz, config.max_mhz, config.step_mhz, config.min_mhz or config.step_mhz)
    bracket.record(0, "pass")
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
                offset, workloads, seconds, campaign, phase, expected_clock(stock, offset, ratio)))
        return completed[key]

    while (offset := bracket.next()) is not None:
        record = run(offset, "vram-screen", ("vram",), config.screen_seconds)
        entry = {"offset_mhz": offset, "trial": record["id"], "outcome": record["outcome"], "fault": record["fault"]}
        if record["outcome"] == "passed":
            rate = primary_rate(record["results"]["vram"])
            best_lower = max(value for key, value in rates.items() if key < offset)
            entry["work_rate_ratio"] = rate / rates[0]
            if rate < best_lower * (1 - config.regression):
                entry["outcome"] = "throughput_regression"
                bracket.record(offset, "fail")
            else:
                rates[offset] = rate
                bracket.record(offset, "pass")
        elif record["outcome"] in ("unstable", "driver_reset"):
            bracket.record(offset, "fail")
        else:
            bracket.record(offset, "inconclusive")
        log.append(entry)

    screened = bracket.stable
    candidate = None if screened is None else max(0, screened - config.margin_mhz) // config.step_mhz * config.step_mhz
    soak = None
    while candidate:
        record = run(candidate, "vram-soak", (f"vram@{config.soak_minutes * 60}", "mixed@120"), config.screen_seconds)
        soak = {"offset_mhz": candidate, "trial": record["id"], "outcome": record["outcome"], "fault": record["fault"]}
        if record["outcome"] == "passed":
            break
        if record["outcome"] not in ("unstable", "driver_reset"):
            candidate = None
            break
        candidate = max(0, candidate - config.margin_mhz)
    return {
        "at": utc_now(), "campaign": campaign, "units": "NVAPI P0 memory delta MHz",
        "clock_ratio": ratio, "stock_memory_mhz": stock, "authorized": [config.min_mhz, config.max_mhz],
        "probes": log, "screened_stable_mhz": screened, "first_failed_mhz": bracket.ceiling,
        "coverage": bracket.status, "heat_soaked_mhz": candidate if soak and soak["outcome"] == "passed" else None,
        "soak": soak, "margin_mhz": config.margin_mhz,
    }


def afterburner_mapping(nvapi_delta_mhz, afterburner_mhz):
    if afterburner_mhz == 0 or nvapi_delta_mhz == 0:
        raise ValueError("Set a non-zero Afterburner memory offset before measuring")
    return nvapi_delta_mhz / afterburner_mhz
