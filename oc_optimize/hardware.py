"""Supervised Windows hardware session with a durable rollback journal.

Every experimental write follows the same sequence:

1. verify identity, stock state, protection planes and start temperature;
2. journal the pending trial and the attempted write scope *before* writing;
3. arm the independent hardware watchdog (separate process);
4. apply, then verify every knob by readback. Every native write holds the
   per-GPU write lock and re-checks the emergency-stop latch (``arbiter.py``);
   the controller heartbeats and checks the watchdog before and after each
   write and between readbacks;
5. run workloads with live telemetry, driver-event and operating-point checks;
6. restore stock and verify it by readback, whatever happened;
7. after a recoverable candidate failure, require a clean stock workload
   before any further experiment. Unverifiable recovery stops everything.
"""

import contextlib
import json
import os
import re
import sqlite3
import subprocess
import tempfile
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from statistics import median

from . import __version__, memtest, proctree, vfcurve, voltpeak
from .devices import RTX_3070_FE
from .devices import classify as classify_gpu
from .model import ScanError
from .nvoc import UPSTREAM, curve_deltas, utc_now
from .safety import (
    RECOVERABLE,
    CandidateFailure,
    ControlFailure,
    DriverReset,
    EmergencyStop,
    Envelope,
    Inconclusive,
    LimitStop,
    Unrepresentable,
    classify,
    raise_for_telemetry,
)
from .store import connect, encode
from .watchdog import exclusive_writer
from .workloads import WORKLOADS, evaluate, primary_rate

TABLES = """
CREATE TABLE IF NOT EXISTS hardware_trial (
    id TEXT PRIMARY KEY,
    gpu TEXT NOT NULL,
    state TEXT NOT NULL,
    record TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS hardware_campaign (id TEXT PRIMARY KEY, config TEXT);
CREATE TRIGGER IF NOT EXISTS hardware_campaign_immutable BEFORE UPDATE ON hardware_campaign
BEGIN SELECT RAISE(ABORT, 'campaign configurations are immutable'); END;
CREATE TABLE IF NOT EXISTS hardware_gate (
    gpu TEXT NOT NULL,
    created TEXT NOT NULL,
    passed INTEGER NOT NULL,
    record TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS hardware_event (
    id INTEGER PRIMARY KEY,
    at TEXT NOT NULL,
    trial_id TEXT,
    source TEXT NOT NULL,
    detail TEXT NOT NULL
);
"""
EVENT_FILTER = (
    "*[System[(Provider[@Name='Display'] and EventID=4101) or "
    "(Provider[@Name='nvlddmkm'] and (EventID=13 or EventID=14 or EventID=153))]]"
)
EXPECTED_PCI = RTX_3070_FE.device_id
EXPECTED_SUBSYSTEM = RTX_3070_FE.subsystem_id
EXPECTED_DRIVER = "617.42"
# A workload that has not exited this long after its duration is hung.
WORKLOAD_GRACE_S = 45
# The stock re-check after a failed candidate is diagnostic and runs at stock:
# a hung stressor should not cost a second full grace period there.
STOCK_RECHECK_GRACE_S = 15

# Operating-point tolerances. Ampere V/F bins are 15 MHz apart; the voltage
# readback is reported on a 6.25/12.5 mV grid.
VOLTAGE_TOLERANCE_MV = 12.5
CLOCK_TOLERANCE_MHZ = 15
HEALTH_REFERENCE = "cuda-check"


HEALTH_CLOCK_CREDIT = .95  # at most a 5 % lower stock clock (heat left by a failed candidate) is credited


def health_ratio(stock, reference):
    """Stock throughput after a failed candidate relative to the session
    reference. For the deterministic GEMM reference (raw TFLOPS repeat within
    ~2 %; per-MHz normalization spread 3.2 % on GA104, so it is not used), a
    lower stock clock is credited down to HEALTH_CLOCK_CREDIT: a hotter card
    boosts lower, but a clock stuck further down is itself a degraded state."""
    ratio = primary_rate(stock) / primary_rate(reference)
    clock, ref_clock = stock.get("median_clock_mhz"), reference.get("median_clock_mhz")
    if stock.get("workload") == HEALTH_REFERENCE and clock and ref_clock:
        ratio /= max(min(1.0, clock / ref_clock), HEALTH_CLOCK_CREDIT)
    return ratio

LOAD_DRIFT_MHZ = 90  # measured GA104 default-plane drift under load (HANDOFF semantics 4)
# NVAPI performance-decrease reasons that mean a power or thermal limit:
# thermal (1), power control (2), insufficient power (16). Bit 8 is
# "API triggered" and is set by our own voltage lock in every locked trial.
LIMIT_REASON_BITS = 1 | 2 | 16
# Board draw at or above this fraction of the enforced limit counts as power
# limited (the reason bits stayed 0 at 218 W of 220 W on the RTX 3070 FE).
POWER_LIMITED_FRACTION = .95
# Ampere's measured effective clock runs below the driver target even when
# stable (0.988-0.999 of target at 700-825 mV locks). Below this ratio the
# clock is stretched.
STRETCH_RATIO = .975
MEMORY_TOLERANCE_MHZ = 20
IN_TARGET_FRACTION = .8
WARMUP_FRACTION = .25
SAMPLE_INTERVAL_S = .5
DRIVER_EVENT_INTERVAL_S = 5  # System-log reset query cadence inside idle/hold segments


class WindowsDriverEvents:
    """Cursor over Windows System-log display-driver reset events."""

    def cursor(self):
        exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "wevtutil.exe"
        try:
            result = subprocess.run(
                [str(exe), "qe", "System", "/q:" + EVENT_FILTER, "/rd:true", "/c:1", "/f:xml", "/uni:true"],
                capture_output=True, timeout=6, check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ControlFailure("Windows driver-event query failed") from exc
        if result.returncode:
            raise ControlFailure("Windows driver-event query failed")
        text = result.stdout.decode("utf-16-le").strip("\ufeff \t\r\n")
        if not text:
            return 0
        match = re.search(r"<EventRecordID>(\d+)</EventRecordID>", text)
        if match is None:
            raise ControlFailure("Unrecognized Windows Event Log output")
        return int(match.group(1))


def verify_target(info, driver_version=EXPECTED_DRIVER):
    """Experimental writes require a validated target (``devices.classify``):
    an exact board identity whose driver V/F semantics were measured. Any
    other GPU, however similar, is read-only."""
    capability = classify_gpu(info, driver_version=driver_version)
    if not capability.writes_allowed:
        raise ControlFailure(f"Readback did not match a validated target on driver {driver_version} "
                             f"({capability.summary()})")
    return {key: info.get(key) for key in ("name", "codename", "bios_version", "driver_version", "bus")}


PROTECTION_KEYS = ("voltage_boost", "sensor_limits", "power_limits", "overvolt", "vfp_locks")


def protection_plane(settings):
    missing = [key for key in PROTECTION_KEYS if key not in settings]
    if missing:
        raise ControlFailure(f"NVAPI settings lack protection fields {missing}")
    return {key: settings[key] for key in PROTECTION_KEYS}


@dataclass
class Baseline:
    fingerprint: dict
    protection: dict
    curve: list
    idle: dict
    factory_limit_w: float
    stock_memory_mhz: float | None = None
    reference: dict = field(default_factory=dict)


def verify_curve_rows(curve, baseline=None):
    """Check one readback of the graphics V/F table.

    The programmed deltas are checked by the caller. Here: the original
    index/voltage topology, plausible values, a non-decreasing default plane
    (it moves with temperature between readbacks, so it is not compared with
    the baseline), and a configured plane that the measured driver
    normalization (``vfcurve``) explains exactly from the same readback's
    default and delta planes. Legitimate flattening of neighbouring points is
    accepted; any other configured frequency is an unexplained modification.
    """
    if baseline is not None:
        expected = [(row["index"], row["voltage_mv"]) for row in baseline.curve]
        observed = [(p.index, p.voltage_mv) for p in curve]
        if expected != observed:
            raise ControlFailure(f"V/F point index/voltage topology changed: {observed} (expected {expected})")
    for i, p in enumerate(curve):
        if min(p.frequency_mhz, p.default_mhz, p.voltage_mv) <= 0:
            neighbors = [asdict(row) for row in curve[max(0, i - 1):i + 2] if row.index != p.index]
            raise ControlFailure(f"Inconsistent V/F point readback: {asdict(p)}; adjacent rows: {neighbors}")
    try:
        vfcurve.check_planes(curve)
    except ControlFailure as exc:
        raise ControlFailure(f"Inconsistent V/F point readback: {exc}") from None


def verify_memory_table(driver, memory_mhz=0):
    """Memory-domain V/F table consistent with the requested P0 memory offset.

    Measured on GA104/617.42: OC Optimize's P0 memory write fills the table's
    upper (P2 and P0) points with the same delta, like the core offset fills
    the graphics table. MSI Afterburner programs only this table and leaves
    the P0 P-state delta at 0. So at stock every row must be 0, and with an
    offset every non-zero row and the P0 (highest) row must equal it.
    """
    reader = getattr(driver, "memory_deltas", None)
    if reader is None:
        return
    table = reader()
    changed = {index: mhz for index, mhz in table.items() if mhz}
    if not memory_mhz:
        if changed:
            raise ControlFailure(f"Memory-domain V/F table has offsets {changed} without a P0 memory offset "
                                 "(another tool such as MSI Afterburner?). Reset it to 0 and retry.")
        return
    if table.get(max(table)) != memory_mhz or any(value != memory_mhz for value in changed.values()):
        raise ControlFailure(f"Memory-domain V/F table {changed} does not match the requested P0 memory "
                             f"offset {memory_mhz} MHz")


def verify_stock(driver, baseline=None, envelope=None):
    """Verify zero offsets, an unmodified curve, no locks, zero voltage boost,
    intact protection planes and valid telemetry. Returns (settings, curve,
    sample)."""
    settings = driver.read("get-settings")
    deltas = settings.get("pstate_deltas", {})
    if not isinstance(deltas, dict) or any(value != 0 for entry in deltas.values() for value in entry.values()):
        raise ControlFailure(f"P-State offsets are not at stock: {deltas}")
    if any(value != 0 for value in settings.get("overvolt", [])):
        raise ControlFailure("Overvolt table is not at stock")
    if driver.read("get-public-gpc-rail-volt-boost").get("voltage_boost_percent") != 0:
        raise ControlFailure("Zero voltage boost could not be verified")
    curve = driver.curve()
    if changed := curve_deltas(curve):
        raise ControlFailure(f"V/F curve has non-stock point offsets: {changed}")
    verify_curve_rows(curve, baseline)
    verify_memory_table(driver)
    if driver.lock_mv() is not None:
        raise ControlFailure("A voltage lock is active")
    driver.verify_offsets(0, 0)
    sample = driver.status()
    if sample.get("locks"):
        raise ControlFailure(f"Active clock or voltage locks: {sample['locks']}")
    plane = protection_plane(settings)
    if baseline is not None and plane != baseline.protection:
        raise ControlFailure("NVAPI protection plane differs from the factory baseline")
    try:
        raise_for_telemetry(sample, envelope, factory_limit_w=baseline.factory_limit_w if baseline else None)
    except LimitStop:
        # Still hot or drawing power right after a stopped load: the control
        # state is what rollback verifies; cool_down() gates the next trial.
        pass
    return settings, curve, sample


@dataclass
class TrialSpec:
    phase: str
    kind: str
    workloads: tuple
    seconds: int
    core_mhz: int = 0
    memory_mhz: int = 0
    points: dict = field(default_factory=dict)
    lock_point: int | None = None
    expect: dict | None = None
    campaign: str | None = None
    note: str | None = None

    def __post_init__(self):
        # Measured on GA104/617.42: the P0 core offset and the point offsets
        # share one programmed-delta table. A core write overwrites every
        # point and a point write sets its row absolutely, so a combined
        # request cannot be represented or verified. Refuse it up front.
        if self.core_mhz and any(self.points.values()):
            raise ValueError("A P0 core offset cannot be combined with V/F point offsets: the driver keeps one "
                             "delta table and the core write replaces every point offset")

    @property
    def experimental(self):
        return bool(self.core_mhz or self.memory_mhz or any(self.points.values()) or self.lock_point is not None)


def parse_entry(entry, default_seconds):
    name, _, seconds = entry.partition("@")
    if name not in WORKLOADS and name != "idle":
        raise ValueError(f"Unknown workload {name}")
    seconds = int(seconds) if seconds else default_seconds
    if not 3 <= seconds <= 3600:
        raise ValueError("Workload segments must last 3–3600 seconds")
    if name != "idle" and seconds < WORKLOADS[name].min_seconds:
        raise ValueError(f"The {name} workload needs at least {WORKLOADS[name].min_seconds} seconds")
    if name != "idle" and seconds > WORKLOADS[name].max_seconds:
        raise ValueError(f"The {name} workload runs at most {WORKLOADS[name].max_seconds} seconds per segment")
    return name, seconds


def curve_target(curve, voltage):
    """Applied-curve frequency at a measured voltage (highest point at or below it)."""
    eligible = [target for mv, target in curve if mv <= voltage + VOLTAGE_TOLERANCE_MV / 2]
    return max(eligible) if eligible else None


def limited(sample, limit_w=None):
    """Power or thermal limiting reported by the driver or seen in telemetry."""
    reasons = sample.get("performance_decrease")
    bits = reasons.get("bits") if isinstance(reasons, dict) else None
    if isinstance(bits, int) and bits & LIMIT_REASON_BITS:
        return True
    if isinstance(reasons, str) and reasons.upper() in ("POWER", "THERMAL", "POWER_CONTROL", "THERMAL_PROTECTION"):
        return True
    limit = limit_w or sample.get("power_limit_w")
    return bool(limit) and (sample.get("power_draw_w") or 0) >= POWER_LIMITED_FRACTION * limit


def sensor_limits_match(baseline, current, shift_mhz):
    """Thermal sensor limits are unchanged except for driver-derived clocks.

    GA104/617.42 reports a clock (kHz) beside each thermal-limit temperature
    point and recomputes it from the V/F curve: raising 875 mV by +105 moved
    1725000 to 1785000 while the 90 C limit stayed put. Temperatures, limit
    values and flags must match exactly; each clock may move by at most the
    trial's own largest programmed offset.
    """
    if not isinstance(baseline, list) or not isinstance(current, list) or len(baseline) != len(current):
        return False
    for old, new in zip(baseline, current):
        if not isinstance(old, dict) or not isinstance(new, dict) or old.keys() != new.keys():
            return False
        if any(old[k] != new[k] for k in old if k != "curve"):
            return False
        old_points = (old.get("curve") or {}).get("points")
        new_points = (new.get("curve") or {}).get("points")
        if (old.get("curve") or {}).keys() != (new.get("curve") or {}).keys():
            return False
        if not isinstance(old_points, list) or not isinstance(new_points, list) or len(old_points) != len(new_points):
            return old_points == new_points and old.get("curve") == new.get("curve")
        for a, b in zip(old_points, new_points):
            if a.keys() != b.keys() or any(a[k] != b[k] for k in a if k != "y"):
                return False
            if abs((b.get("y") or 0) - (a.get("y") or 0)) > shift_mhz * 1000:
                return False
    return True


def window_voltage(samples, i):
    """Highest voltage over the interval sample ``i``'s clock describes.

    The reported clock is an average since the previous refresh; the voltage is
    an instantaneous reading. Under bursty load the card crosses several curve
    points within one interval, so an averaged clock pairs with whichever
    voltage was momentarily read (trial 229: 2092 MHz "at" 906 mV on a curve
    that tops out at 2085 MHz from 1037.5 mV). The interval reaches back to the
    previous sample, and further over readings whose clock did not refresh
    (identical value). A clock above the curve at the window's highest voltage
    still fails. ``voltage_peak_mv``, where it was measured, is the highest
    voltage read between the previous sample and this one (``voltpeak``)."""
    def highest(sample):
        return max(sample["voltage_mv"], sample.get("voltage_peak_mv") or 0)

    voltage, j = highest(samples[i]), i
    while j > 0 and samples[j]["clock_mhz"] == samples[j - 1]["clock_mhz"]:
        j -= 1
        voltage = max(voltage, highest(samples[j]))
    if j > 0:
        voltage = max(voltage, samples[j - 1]["voltage_mv"])
    return voltage


def operating_point(samples, expect, configured=None, limit_w=None, previous=None):
    """Summarize loaded samples after warm-up and test them against ``expect``.

    ``configured`` is the (lowest, highest) configured frequency of the locked
    point read back from the driver around the workload. The default plane
    moves with temperature, so this live value, not the baseline default plus
    offset, is what the driver is asked to run.

    ``previous`` is the trial's last sample before this workload: the first
    clock reading here is an average that reaches back to it.

    Returns (summary, verdict) where verdict is None (in target), or a tuple
    (exception class, message).
    """
    if not samples:
        return {}, (CandidateFailure, "No telemetry while the workload ran")
    loaded = samples[int(len(samples) * WARMUP_FRACTION):] or samples
    summary = {
        "samples": len(loaded),
        "median_voltage_mv": median(s["voltage_mv"] for s in loaded),
        "median_clock_mhz": median(s["clock_mhz"] for s in loaded),
        "median_memory_mhz": median(s["memory_clock_mhz"] for s in loaded if s.get("memory_clock_mhz"))
        if any(s.get("memory_clock_mhz") for s in loaded) else None,
        "peak_voltage_mv": max(s["voltage_mv"] for s in loaded),
        "pstates": sorted({str(s.get("pstate")) for s in loaded}),
        "median_power_w": median(s["power_draw_w"] for s in loaded if s.get("power_draw_w") is not None)
        if any(s.get("power_draw_w") is not None for s in loaded) else None,
        "limited_fraction": sum(limited(s, limit_w) for s in loaded) / len(loaded),
    }
    if any(s.get("target_clock_mhz") for s in loaded):
        summary["median_target_mhz"] = median(s["target_clock_mhz"] for s in loaded if s.get("target_clock_mhz"))
    # The native process may spend its last sample(s) in idle P8 while writing
    # the verdict. Require a contiguous P0 window and the same coverage used
    # for operating points. Never accept P2 or a transition inside that window.
    if samples[0].get("workload") in ("vram", "memtest"):
        p0 = [i for i, s in enumerate(loaded) if s.get("pstate") == "P0"]
        summary["p0_fraction"] = len(p0) / len(loaded)
        if (p0 and summary["p0_fraction"] >= IN_TARGET_FRACTION and p0[-1] - p0[0] + 1 == len(p0)
                and all(s.get("pstate") == "P0" or (s.get("pstate") == "P8" and
                        0 < (s.get("memory_clock_mhz") or 0) < 1000) for s in loaded)
                and all(loaded[i].get("memory_clock_mhz") for i in p0)):
            summary["p0_memory_mhz"] = median(loaded[i]["memory_clock_mhz"] for i in p0)
    if not expect:
        return summary, None
    low, high = configured or (expect.get("frequency_mhz"),) * 2
    if configured:
        summary["configured_mhz"] = [low, high]
    # Over-limit readings fail on any single sample, warm-up included: a
    # median or an in-target fraction must never hide excessive clocks.
    if "frequency_mhz" in expect:
        ceiling = max(expect["frequency_mhz"], high)
        # Under load the driver may raise the locked point's target within
        # the measured default-plane drift (GA104: up to +90 MHz at an
        # unchanged voltage). Follow its own reported target, bounded by
        # that drift; anything beyond it still fails.
        def allowed(s):
            target = s.get("target_clock_mhz")
            drifted = min(target, ceiling + LOAD_DRIFT_MHZ) if target else ceiling
            return max(ceiling, drifted) + CLOCK_TOLERANCE_MHZ
        over = [s["clock_mhz"] for s in samples if s["clock_mhz"] > allowed(s)]
        drift = [s["target_clock_mhz"] for s in samples if (s.get("target_clock_mhz") or 0) > ceiling]
        if drift:
            summary["peak_drift_target_mhz"] = max(drift)
        if over:
            return summary, (ControlFailure, f"{len(over)} of {len(samples)} samples ran above the requested "
                                             f"{ceiling} MHz (peak {max(over)} MHz)")
    if "curve" in expect:
        history = [previous] if previous else []
        over = [s for i, s in enumerate(samples, len(history))
                if (target := curve_target(expect["curve"], window_voltage(history + samples, i))) is not None
                and s["clock_mhz"] > target + CLOCK_TOLERANCE_MHZ]
        if over:
            return summary, (ControlFailure, f"{len(over)} of {len(samples)} samples ran above the applied V/F curve")
    checks = []
    if "voltage_mv" in expect:
        peak = max(s["voltage_mv"] for s in samples)
        if peak > expect["voltage_mv"] + 2 * VOLTAGE_TOLERANCE_MV:
            return summary, (ControlFailure, f"Measured {peak} mV exceeds the locked "
                                             f"{expect['voltage_mv']} mV bin; the lock was not honored")
        checks.append(lambda s: abs(s["voltage_mv"] - expect["voltage_mv"]) <= VOLTAGE_TOLERANCE_MV)
    if "max_voltage_mv" in expect and summary["peak_voltage_mv"] > expect["max_voltage_mv"] + VOLTAGE_TOLERANCE_MV:
        return summary, (Inconclusive, f"Operating voltage {summary['peak_voltage_mv']} mV exceeded the "
                                       f"profile cap {expect['max_voltage_mv']} mV")
    if "memory_mhz" in expect:
        checks.append(lambda s: s.get("memory_clock_mhz") is not None
                      and abs(s["memory_clock_mhz"] - expect["memory_mhz"]) <= MEMORY_TOLERANCE_MHZ)
    in_target = [s for s in loaded if all(check(s) for check in checks)]
    summary["in_target_fraction"] = len(in_target) / len(loaded)
    if summary["in_target_fraction"] < IN_TARGET_FRACTION:
        if summary["limited_fraction"] >= .5:
            return summary, (Inconclusive, f"Unreachable: power/thermal limited ({summary['limited_fraction']:.0%} "
                                           f"of samples) before reaching {expect} (measured {summary})")
        return summary, (Inconclusive, f"Only {summary['in_target_fraction']:.0%} of loaded samples ran at the "
                                       f"requested operating point {expect} (measured {summary})")
    if "frequency_mhz" in expect:
        clock = median(s["clock_mhz"] for s in in_target)
        summary["in_target_clock_mhz"] = clock
        held = [s for s in in_target if limited(s, limit_w)]
        targets = [s["target_clock_mhz"] for s in in_target if s.get("target_clock_mhz")]
        target = median(targets) if targets else low
        summary["in_target_target_mhz"] = target
        if target < low - CLOCK_TOLERANCE_MHZ:
            if len(held) >= len(in_target) / 2:
                return summary, (Inconclusive, f"Unreachable: driver target {target} MHz held below the configured "
                                               f"{low} MHz by a power/thermal limit")
            return summary, (Inconclusive, f"Driver target {target} MHz ran below the configured {low} MHz "
                                           "without a reported limit; not evidence of stability or instability")
        ratio = median(s["clock_mhz"] / s["target_clock_mhz"] for s in in_target if s.get("target_clock_mhz")) \
            if targets else clock / low
        summary["effective_ratio"] = round(ratio, 4)
        if ratio < STRETCH_RATIO:
            if len(held) >= len(in_target) / 2:
                return summary, (Inconclusive, f"Effective clock {clock} MHz ({ratio:.1%} of target) under a "
                                               "power/thermal limit")
            return summary, (CandidateFailure, f"Effective clock {clock} MHz stretched to {ratio:.1%} of the "
                                               f"{target} MHz target at the locked voltage")
    return summary, None


@contextmanager
def journal(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with contextlib.ExitStack() as stack:
        stack.enter_context(exclusive_writer(path))
        try:
            # Only opening and preparing the journal is covered here; database
            # errors raised later by the command keep their own message.
            db = stack.enter_context(connect(path))
            with db:
                db.executescript(TABLES)
        except sqlite3.DatabaseError as exc:
            raise ScanError(
                f"The journal {path} cannot be read ({exc}). It was left unchanged and nothing was written to "
                "the GPU. Keep the file for diagnosis (move it aside rather than deleting it), then run the command "
                "again with a new --db; if a trial may have been interrupted, run hardware-recover first.") from exc
        yield db


def write_record(db, record, state):
    record["state"] = state
    with db:
        db.execute(
            """INSERT INTO hardware_trial (id,gpu,state,record) VALUES (?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET state=excluded.state, record=excluded.record""",
            (record["id"], record["uuid"].casefold(), state, encode(record)),
        )


def log_event(db, trial_id, source, detail):
    with db:
        db.execute("INSERT INTO hardware_event (at, trial_id, source, detail) VALUES (?,?,?,?)",
                   (utc_now(), trial_id, source, detail))


def force_p2_message(workload, pstates):
    """Why a memory workflow cannot run while a stock workload stays out of P0."""
    return (f"The stock {workload} workload ran in {', '.join(pstates or ['an unknown P-state'])}, not P0. Memory "
            "offsets are P0 settings, so OC Optimize cannot test or validate memory changes unless the workload "
            "runs in P0. The usual cause is the NVIDIA driver setting 'CUDA - Force P2 State' (On by default on "
            "GeForce drivers), which holds CUDA programs in P2; measured on the RTX 3070 FE with driver 617.42 "
            "(P2 with the setting On, P0 with it Off). OC Optimize does not change driver settings. To continue, "
            "set 'CUDA - Force P2 State' to Off in NVIDIA Profile Inspector (global profile), apply, and run this "
            "command again; you can set it back afterwards. Nothing was changed on the GPU.")


def restore_all(driver):
    """Return every knob this tool can write to stock. Each write is attempted
    even if an earlier one fails; verification decides the result."""
    errors = []
    for action in (driver.unlock, driver.reset_curve, lambda: driver.set_offset("memory", 0),
                   lambda: driver.set_offset("core", 0)):
        try:
            action()
        except ScanError as exc:
            errors.append(str(exc))
    return errors


def native_output(folder, command, returncode):
    return {"command": command, "returncode": returncode, **{
        stream: (folder / f"{stream}.log").read_text(encoding="utf-8", errors="replace")
        for stream in ("stdout", "stderr")
    }}


class NullWatchdog:
    tripped = None

    def arm(self, *_args):
        pass

    def heartbeat(self):
        pass

    def disarm(self):
        pass

    def poll(self):
        return None

    def close(self):
        pass


@contextmanager
def _workload_folder(record):
    """A workload's temporary folder. Deleting it is retried briefly; if it
    still fails, the failure is recorded on the trial as a secondary problem
    and never replaces the workload's own outcome."""
    folder = tempfile.mkdtemp(prefix="oc-optimize-")
    try:
        yield folder
    finally:
        problem = proctree.remove_tree(folder)
        if problem:
            record.setdefault("cleanup_failures", []).append(problem)


class HardwareSession:
    """One supervised controller bound to one GPU UUID and one journal."""

    def __init__(self, db, driver, stressor, *, envelope=None, events=None, watchdog=None,
                 driver_version=EXPECTED_DRIVER, progress=print, sleep=time.sleep, stressor_prefix=(),
                 memtest_program=None):
        self.db = db
        self.driver = driver
        self.stressor = [*stressor_prefix, str(stressor)]
        # Operator-supplied memtest_vulkan: (command prefix, path, sha256).
        self.memtest = memtest_program
        self.envelope = envelope or Envelope()
        self.events = events or WindowsDriverEvents()
        self.watchdog = watchdog or NullWatchdog()
        self.driver_version = driver_version
        self.progress = progress
        self.sleep = sleep
        self.baseline = None
        self.cooldown_s = 240
        self.campaign_sha = None
        self.time_scale = 1.0  # emulator tests only: memtest runs until stopped

    @property
    def mode(self):
        """Evidence label for every record this session writes."""
        return "EMULATED" if getattr(self.driver, "emulated", False) else "HARDWARE_MEASURED"

    # ----- emergency stop -------------------------------------------------------------------
    def latched(self):
        arbiter = getattr(self.driver, "arbiter", None)
        return arbiter.latched() if arbiter is not None else None

    def latch(self, reason, trial_id=None):
        arbiter = getattr(self.driver, "arbiter", None)
        if arbiter is not None:
            arbiter.latch(reason, trial_id, source="controller")
        log_event(self.db, trial_id, "controller", f"emergency stop latched: {reason}")

    def guard(self, trial_id=None):
        """Heartbeat, then stop at once if the watchdog tripped, died, or the
        emergency stop is latched. Called before and after every write and
        between readbacks; the write lock and latch check inside every native
        write are the hard guarantee, this makes the controller stop early."""
        self.watchdog.heartbeat()
        if trip := self.watchdog.poll():
            reason = f"hardware watchdog: {trip.get('reason')}"
            self.latch(reason, trial_id)
            raise EmergencyStop(f"Hardware watchdog tripped ({trip.get('reason')}); emergency stop latched")
        if latch := self.latched():
            raise EmergencyStop(f"Emergency stop is latched ({latch.get('reason')}); run hardware-recover")

    # ----- baseline -------------------------------------------------------------------------
    def pending(self):
        return self.db.execute("SELECT 1 FROM hardware_trial WHERE state='pending' AND gpu=?",
                               (self.driver.gpu.casefold(),)).fetchone() is not None

    def establish(self, reference_workloads=("cuda",), seconds=20, require_p0_memory=False):
        """Identity, stock state, and a stock reference for each workload,
        plus the deterministic ``cuda-check`` health reference that
        ``clean_baseline`` compares against after a failed candidate."""
        if HEALTH_REFERENCE not in reference_workloads:
            reference_workloads = (*reference_workloads, HEALTH_REFERENCE)
        if self.pending():
            raise ControlFailure("Recover the pending hardware trial before starting another")
        fingerprint = verify_target(self.driver.identity(), self.driver_version)
        settings, curve, idle = verify_stock(self.driver, envelope=self.envelope)
        if idle["power_limit_w"] > self.envelope.board_w:
            raise ControlFailure("Enforced power limit exceeds the 220 W factory envelope")
        self.baseline = Baseline(
            fingerprint=fingerprint, protection=protection_plane(settings),
            curve=[asdict(point) for point in curve], idle=idle, factory_limit_w=idle["power_limit_w"],
        )
        # ``require_p0_memory``: the caller needs the VRAM workload in P0 (P0
        # memory offsets do not apply in P2). Run that reference first and
        # stop there, instead of after every reference.
        needs_p0 = require_p0_memory and "vram" in reference_workloads
        if needs_p0:
            reference_workloads = ("vram", *(n for n in reference_workloads if n != "vram"))
        for name in reference_workloads:
            record = self.trial(TrialSpec("reference", "reference", (name,),
                                          max(seconds, WORKLOADS[name].min_seconds + 5)))
            if record["outcome"] != "passed":
                raise ControlFailure(f"Stock {name} reference did not pass: {record['fault']}")
            self.baseline.reference[name] = record["results"][name]
            summary = record["operating"].get(name, {})
            if name == "vram":
                self.baseline.stock_memory_mhz = summary.get("p0_memory_mhz")
                if needs_p0 and self.baseline.stock_memory_mhz is None:
                    raise ControlFailure(force_p2_message(name, summary.get("pstates")))
        return self.baseline

    # ----- trial ----------------------------------------------------------------------------
    def trial(self, spec):
        if self.baseline is None:
            raise ControlFailure("Establish the stock baseline first")
        if latch := self.latched():
            raise EmergencyStop(f"Emergency stop is latched ({latch.get('reason')}); run hardware-recover")
        if self.pending():
            raise ControlFailure("Recover the pending hardware trial before starting another")
        if verify_target(self.driver.identity(), self.driver_version) != self.baseline.fingerprint:
            raise ControlFailure("Hardware fingerprint changed during the session")
        verify_stock(self.driver, self.baseline, self.envelope)
        self.cool_down()
        record = {
            "id": uuid.uuid4().hex, "mode": self.mode, "created": utc_now(), "app_version": __version__,
            "upstream_commit": UPSTREAM, "uuid": self.driver.gpu, "fingerprint": self.baseline.fingerprint,
            "campaign": spec.campaign, "campaign_sha": self.campaign_sha, "phase": spec.phase, "kind": spec.kind,
            "authorization": asdict(self.driver.authorization) if hasattr(self.driver, "authorization") else None,
            "knobs": {"core_mhz": spec.core_mhz, "memory_mhz": spec.memory_mhz,
                      "points": {str(k): v for k, v in spec.points.items()}, "lock_point": spec.lock_point},
            "expect": spec.expect, "workloads": list(spec.workloads), "duration_s": spec.seconds,
            "attempted": [], "samples": [], "results": {}, "operating": {}, "note": spec.note,
            "envelope": self.envelope.as_dict(), "factory_limit_w": self.baseline.factory_limit_w,
            "stock_curve": self.baseline.curve, "stock_protection": self.baseline.protection,
        }
        write_record(self.db, record, "pending")
        failure = None
        cursor = None
        try:
            cursor = self.events.cursor()
            budget = sum(parse_entry(entry, spec.seconds)[1] + 60 for entry in spec.workloads)
            self.watchdog.arm(record["id"], None, time.monotonic() + 120 + budget)
            self.guard(record["id"])
            if spec.experimental:
                self.apply(record, spec)
            for position, entry in enumerate(spec.workloads):
                name, seconds = parse_entry(entry, spec.seconds)
                self.progress(f"  {spec.phase}: {name} {seconds}s")
                if name == "idle":
                    self.idle(record, seconds, spec, cursor)
                    continue
                key = name if name not in record["results"] else f"{name}#{position}"
                record["results"][key] = self.run_workload(record, WORKLOADS[name], spec, cursor, seconds=seconds)
            if self.events.cursor() != cursor:
                raise DriverReset("New Windows display-driver reset event")
            record["outcome"] = "passed"
        except BaseException as exc:
            failure = exc
            record["outcome"] = classify(exc)
            record["fault"] = str(exc) or type(exc).__name__
            if not isinstance(exc, ScanError):
                record["fault"] = f"{type(exc).__name__}: {exc}"
        finally:
            record.setdefault("fault", None)
            stop = None
            try:
                self.rollback(record, spec, cursor)
            except KeyboardInterrupt as exc:
                # rollback() re-raises a stop only after it completed and
                # verified stock. The trial's own result stands; finish the
                # bookkeeping (disarm, terminal journal state) before stopping,
                # or the armed watchdog would latch on the controller's exit
                # and the trial would stay pending.
                stop = exc
                record["stopped_during_rollback"] = True
        self.watchdog.disarm()
        if stop is not None:
            state = {"passed": "completed", "unstable": "rejected", "driver_reset": "rejected",
                     "inconclusive": "inconclusive", "limit": "inconclusive"}.get(record["outcome"], "aborted")
            write_record(self.db, record, state)
            raise stop
        if spec.experimental and record["outcome"] in ("unstable", "driver_reset"):
            try:
                self.clean_baseline(record)
            except BaseException as exc:
                record["baseline_after_fault"] = str(exc) or type(exc).__name__
                write_record(self.db, record, "aborted")
                log_event(self.db, record["id"], "controller", "clean stock baseline not verified; stopping")
                raise
        state = {"passed": "completed", "unstable": "rejected", "driver_reset": "rejected",
                 "inconclusive": "inconclusive", "limit": "inconclusive"}.get(record["outcome"], "aborted")
        write_record(self.db, record, state)
        if failure is not None and record["outcome"] not in RECOVERABLE:
            raise failure
        return record

    def cool_down(self):
        deadline = time.monotonic() + self.cooldown_s
        while True:
            sample = self.driver.status()
            try:
                raise_for_telemetry(sample, self.envelope, factory_limit_w=self.baseline.factory_limit_w, start=True)
                return sample
            except LimitStop:
                if time.monotonic() >= deadline:
                    raise
                self.sleep(2)

    def apply(self, record, spec):
        curve = self.driver.curve()
        if spec.lock_point is not None and spec.points.get(spec.lock_point, 0) < 0:
            # A lowered point is lifted to any lower-voltage point still above
            # it. Lower those (never raise) so the locked point is representable.
            support = vfcurve.supporting_writes(curve, spec.lock_point, spec.points[spec.lock_point])
            if extra := {k: v for k, v in support.items() if k not in spec.points}:
                # ``knobs.points`` stays the request (campaign replay keys on
                # it); the supporting underclocks are journaled separately.
                spec.points = {**spec.points, **extra}
                record["knobs"]["support_points"] = {str(k): v for k, v in extra.items()}
        writes = [(f"point:{point}", lambda point=point, mhz=mhz: self.driver.set_point_offset(point, mhz, curve))
                  for point, mhz in sorted(spec.points.items()) if mhz]
        writes += [(domain, lambda domain=domain, value=value: self.driver.set_offset(domain, value))
                   for domain, value in (("core", spec.core_mhz), ("memory", spec.memory_mhz)) if value]
        if spec.lock_point is not None:
            writes.append((f"lock:{spec.lock_point}", lambda: self.driver.lock_point(spec.lock_point, curve)))
        for scope, write in writes:
            self.guard(record["id"])
            record["attempted"].append(scope)
            write_record(self.db, record, "pending")
            write()
        self.guard(record["id"])
        record["readback"] = self.verify_applied(spec, initial=True)
        write_record(self.db, record, "pending")

    def verify_applied(self, spec, initial=False, *, curve_core_mhz=None):
        """Every knob must read back exactly; anything else is a control failure,
        except a silent revert to stock after load has run, which is how a
        recovered driver reset presents itself. Immediately after the writes
        (``initial``) a stock readback means the write itself did not take."""
        curve = self.driver.curve()
        self.watchdog.heartbeat()
        deltas = curve_deltas(curve)
        offsets = self.driver.offsets()
        self.watchdog.heartbeat()
        lock = self.driver.lock_mv()
        self.watchdog.heartbeat()
        stock = {point["index"]: point for point in self.baseline.curve}
        verify_curve_rows(curve, self.baseline)
        if any(mhz and index not in stock for index, mhz in spec.points.items()):
            raise ControlFailure("Requested V/F offset refers to a point outside the stock curve")
        if not deltas and offsets == {"core": 0, "memory": 0} and lock is None and spec.experimental:
            if initial:
                raise ControlFailure("NVOC acknowledged the writes but the readback is stock")
            raise DriverReset("Candidate settings reverted to stock without a request (driver reset)")
        if offsets != {"core": spec.core_mhz, "memory": spec.memory_mhz}:
            raise ControlFailure(f"P0 offset readback {offsets} differs from the request")
        # Programmed plane. Measured on GA104/617.42: one delta table; a P0
        # core write fills every graphics row and a point write sets its row.
        # Other drivers may keep the core offset out of the table, so accept
        # either interpretation once and then hold it for the whole trial.
        candidates = (0, spec.core_mhz) if curve_core_mhz is None else (curve_core_mhz,)
        mismatch = None
        for core_mhz in candidates:
            mismatch = next(((point, core_mhz + spec.points.get(point.index, 0)) for point in curve
                             if point.delta_mhz != core_mhz + spec.points.get(point.index, 0)), None)
            if mismatch is None:
                curve_core_mhz = core_mhz
                break
        else:
            point, expected = mismatch
            raise ControlFailure(f"V/F point readback does not match the requested programmed deltas (point {point.index}: "
                                 f"delta {point.delta_mhz} MHz instead of {expected} MHz)")
        # Configured plane: exactly the driver's normalization of this readback.
        verify_curve_rows(curve, self.baseline)
        configured = None
        if spec.lock_point is not None:
            locked = next(p for p in curve if p.index == spec.lock_point)
            configured = locked.frequency_mhz
            if configured != locked.default_mhz + locked.delta_mhz:
                raise Unrepresentable(f"Point {locked.index} ({locked.voltage_mv} mV) is normalized to {configured} MHz, "
                                      f"not its requested {locked.default_mhz + locked.delta_mhz} MHz; the request is "
                                      "not representable on the current curve")
        expected_lock = stock[spec.lock_point]["voltage_mv"] if spec.lock_point is not None else None
        if (lock is None) != (expected_lock is None) or (lock is not None and abs(lock - expected_lock) > .5):
            raise ControlFailure(f"Voltage lock readback {lock} mV differs from {expected_lock} mV")
        verify_memory_table(self.driver, spec.memory_mhz)
        settings = self.driver.read("get-settings")
        self.guard()
        plane = protection_plane(settings)
        shift = max([abs(v or 0) for v in deltas.values()] + [abs(curve_core_mhz or 0)])
        for key in ("voltage_boost", "sensor_limits", "power_limits", "overvolt"):
            if key == "sensor_limits" and sensor_limits_match(self.baseline.protection[key], plane[key], shift):
                continue
            if plane[key] != self.baseline.protection[key]:
                raise ControlFailure(f"NVAPI protection plane changed during the trial: {key} "
                                     f"(baseline {self.baseline.protection[key]}, now {plane[key]})")
        return {"points": {str(k): v for k, v in deltas.items()}, "offsets": offsets, "lock_mv": lock,
                "curve_core_mhz": curve_core_mhz, "lock_configured_mhz": configured,
                "normalized_points": vfcurve.normalized_rows(curve),
                "configured_curve": [[p.voltage_mv, p.frequency_mhz] for p in curve]}

    def idle(self, record, seconds, spec, cursor):
        """Load-transition gap: settings must survive and telemetry stay valid.

        Idle segments also carry external load (benchmark and game holds), so
        a recovered driver reset is looked for during the segment, not only
        after it: on 2026-12-07 a TDR in a game left a 30-minute hold running
        with the candidate still applied (telemetry never dropped and the
        settings survived the reset)."""
        end = time.monotonic() + seconds
        next_event_check = time.monotonic() + DRIVER_EVENT_INTERVAL_S
        while time.monotonic() < end:
            sample = self.sample(cursor)
            sample["workload"] = "idle"
            record["samples"].append(sample)
            raise_for_telemetry(sample, self.envelope, factory_limit_w=self.baseline.factory_limit_w)
            self.guard(record["id"])
            if time.monotonic() >= next_event_check:
                if self.events.cursor() != cursor:
                    raise DriverReset("New Windows display-driver reset event")
                next_event_check = time.monotonic() + DRIVER_EVENT_INTERVAL_S
            self.sleep(SAMPLE_INTERVAL_S)
        if spec.experimental:
            self.verify_applied(spec, curve_core_mhz=record["readback"]["curve_core_mhz"])

    def run_workload(self, record, workload, spec, cursor, persist=True, seconds=None, grace=None):
        seconds = seconds or spec.seconds
        previous = record["samples"][-1] if record["samples"] else None
        grace = WORKLOAD_GRACE_S if grace is None else grace
        samples = []
        with _workload_folder(record) as folder:
            temp = Path(folder)
            verdict_path = temp / "verdict.json"
            external = workload.program == "memtest"
            if external:
                if self.memtest is None:
                    raise ControlFailure("The memtest workload needs --memtest-vulkan PATH")
                prefix, path, digest = self.memtest
                if memtest.sha256(path) != digest:
                    raise ControlFailure("memtest_vulkan changed during the session")
                command = [*prefix, str(path)]
                record.setdefault("memtest_sha256", digest)
            else:
                command = [*self.stressor, *workload.command(self.driver.gpu, seconds, verdict_path)]
            deadline = time.monotonic() + seconds + grace
            started = time.monotonic()
            stopping = False
            reader = None if getattr(self.driver, "emulated", True) else voltpeak.open_reader()
            with ((temp / "stdout.log").open("wb") as log, (temp / "stderr.log").open("wb") as err,
                  voltpeak.VoltagePeak(reader) as peak):
                self.guard(record["id"])
                if external:
                    process = memtest.start(command, temp, log, err)
                else:
                    process = proctree.ProcessTree.start(command, stdout=log, stderr=err, cwd=temp,
                                                         env={**os.environ, **workload.env})
                primary = None
                try:
                    # Arm with the pid, then re-check: a trip between process
                    # creation and arming must still stop this stressor.
                    self.watchdog.arm(record["id"], process.pid, deadline + 30)
                    self.guard(record["id"])
                    while process.poll() is None:
                        if time.monotonic() >= deadline:
                            raise CandidateFailure("Workload hung past its deadline")
                        if external and not stopping and time.monotonic() - started >= seconds * self.time_scale:
                            memtest.stop(process)
                            stopping = True
                        self.guard(record["id"])
                        sample = self.sample(cursor)
                        sample["workload"] = workload.name
                        sample["voltage_peak_mv"] = peak.take()
                        sample["t"] = round(time.monotonic() - started, 2)
                        samples.append(sample)
                        record["samples"].append(sample)
                        if persist and len(record["samples"]) % 10 == 0:
                            write_record(self.db, record, "pending")
                        raise_for_telemetry(sample, self.envelope, factory_limit_w=self.baseline.factory_limit_w,
                                            require_hotspot=self.baseline.idle.get("hotspot_c") is not None,
                                            require_memory=bool(spec.memory_mhz))
                        self.sleep(SAMPLE_INTERVAL_S)
                except BaseException as exc:
                    primary = exc
                    record["native_failure"] = {"command": command, "returncode": process.poll()}
                    raise
                finally:
                    # End the whole process tree and confirm it is gone: a
                    # descendant can outlive the direct child and keep running
                    # (and keep its inherited log handles open).
                    try:
                        ended = process.end() if process.poll() is None else process.wait_exited()
                    except OSError as exc:
                        ended = False
                        record["process_tree_error"] = f"{type(exc).__name__}: {exc}"
                    finally:
                        memtest.release(process) if external else process.close()
                    if not ended:
                        record["process_tree_unconfirmed"] = True
                        message = "The workload's process tree was not confirmed to have exited"
                        if primary is None:
                            raise ControlFailure(message)
                        primary.add_note(message)
                    if "native_failure" in record:
                        record["native_failure"].update(native_output(temp, command, process.returncode))
            try:
                if self.events.cursor() != cursor:
                    raise DriverReset("New Windows display-driver reset event")
                output = native_output(temp, command, process.returncode)
                verdict = json.loads(verdict_path.read_text(encoding="utf-8")) if verdict_path.is_file() else None
                metrics = evaluate(workload, verdict, output["stdout"] + "\n" + output["stderr"], process.returncode,
                                   seconds, gpu_name=self.baseline.fingerprint.get("name") if external else None)
            except BaseException:
                record["native_failure"] = native_output(temp, command, process.returncode)
                raise
        configured = None
        expect = spec.expect
        if spec.experimental and "readback" in record:
            readback = self.verify_applied(spec, curve_core_mhz=record["readback"]["curve_core_mhz"])
            record.setdefault("readbacks", []).append({k: readback[k] for k in ("lock_configured_mhz",
                                                                                 "normalized_points")})
            values = [r for r in (record["readback"].get("lock_configured_mhz"), readback["lock_configured_mhz"])
                      if r is not None]
            configured = (min(values), max(values)) if values else None
            if expect and "curve" in expect:
                # The default plane drifts with temperature: allow the higher
                # of the planned and either live configured curve per point.
                live = [record["readback"].get("configured_curve"), readback["configured_curve"]]
                expect = {**expect, "curve": [(mv, max([mhz] + [c[i][1] for c in live if c and len(c) > i
                                                                and c[i][0] == mv]))
                                              for i, (mv, mhz) in enumerate(expect["curve"])]}
        summary, problem = operating_point(samples, expect, configured, self.baseline.factory_limit_w, previous)
        record["operating"][workload.name] = summary
        if workload.name in ("vram", "memtest") and spec.memory_mhz and summary.get("p0_memory_mhz") is None:
            raise ControlFailure(f"VRAM offset verification requires P0 throughout loaded samples: {summary}")
        if problem:
            raise problem[0](problem[1])
        metrics["samples"] = len(samples)
        if summary.get("median_clock_mhz"):
            metrics["median_clock_mhz"] = summary["median_clock_mhz"]
        return metrics

    def sample(self, cursor):
        """Telemetry read that tells a recovered driver reset from a dead
        control plane."""
        try:
            return self.driver.status()
        except ControlFailure:
            for _ in range(10):
                self.watchdog.heartbeat()  # the controller is alive and handling it
                self.sleep(1.5)
                try:
                    self.driver.status()
                except ControlFailure:
                    continue
                if self.events.cursor() != cursor:
                    raise DriverReset("Telemetry dropped during a display-driver reset") from None
                break
            raise

    # ----- recovery -------------------------------------------------------------------------
    def rollback(self, record, spec, cursor):
        # A stop request (KeyboardInterrupt) that lands while a rollback is
        # running would otherwise leave it unverified. Finish the rollback
        # (restore and verify again from the start) and then honour the stop.
        # A second interrupt, or any other fault, is handled as before:
        # latch, leave the trial pending, require hardware-recover.
        stop = None
        while True:
            try:
                if record["attempted"] or spec.experimental or stop is not None:
                    warnings = restore_all(self.driver)
                    if warnings:
                        record["rollback_warnings"] = warnings
                verify_stock(self.driver, self.baseline, self.envelope)
                record["rollback_verified_at"] = utc_now()
                break
            except KeyboardInterrupt as exc:
                if stop is not None:
                    self._rollback_failed(record, spec, exc)
                stop = exc
                record["rollback_interrupted"] = True
                log_event(self.db, record["id"], "controller", "stop requested during rollback; finishing the rollback")
            except BaseException as exc:
                self._rollback_failed(record, spec, exc)
        if stop is not None:
            raise stop

    def _rollback_failed(self, record, spec, exc):
        """Latch, journal the trial as pending and stop the campaign."""
        record["rollback_fault"] = str(exc) or type(exc).__name__
        record["pre_rollback_outcome"] = record.get("outcome")
        record["outcome"] = "control_failure"
        self.latch(f"rollback unverified: {record['rollback_fault']}", record["id"])
        write_record(self.db, record, "pending")
        log_event(self.db, record["id"], "controller", f"rollback unverified: {record['rollback_fault']}")
        raise ControlFailure(f"Hardware rollback is unverified for trial {record['id']} "
                             f"({record.get('phase')}, {spec.workloads}). "
                             f"Original outcome: {record['pre_rollback_outcome']}; fault: {record.get('fault')}. "
                             f"Rollback: {record['rollback_fault']}. Stop workloads and run hardware-recover "
                             "using the same database.") from exc

    def clean_baseline(self, record):
        """After a recoverable failure: verified stock readback plus a stock
        workload whose throughput matches the session reference.

        The comparison uses the deterministic ``cuda-check`` reference (see
        ``health_ratio``); the random-mix ``cuda`` TFLOPS varied 0.107-0.259
        between identical stock runs and is not fit for this check."""
        name = HEALTH_REFERENCE if HEALTH_REFERENCE in self.baseline.reference else next(
            iter(self.baseline.reference), None)
        if name is None:
            return
        reference = self.baseline.reference[name]
        stock = self.trial_stock(name)
        ratio = health_ratio(stock, reference)
        record["baseline_after"] = {"workload": name, "ratio": ratio, "at": utc_now(),
                                    "reference": {k: reference.get(k) for k in ("throughput_tflops", "median_clock_mhz")},
                                    "stock": {k: stock.get(k) for k in ("throughput_tflops", "median_clock_mhz")}}
        if ratio < .97:
            raise ControlFailure(f"Stock {name} throughput fell to {ratio:.1%} of the session reference after "
                                 "a failed candidate. Stop and diagnose at stock.")

    def trial_stock(self, name):
        spec = TrialSpec("baseline-check", "reference", (name,), 20)
        verify_stock(self.driver, self.baseline, self.envelope)
        holder = {"id": "baseline", "samples": [], "operating": {}, "uuid": self.driver.gpu}
        cursor = self.events.cursor()
        try:
            return self.run_workload(holder, WORKLOADS[name], spec, cursor, persist=False,
                                     grace=min(WORKLOAD_GRACE_S, STOCK_RECHECK_GRACE_S))
        except (CandidateFailure, Inconclusive, LimitStop) as exc:
            raise ControlFailure(f"Stock baseline failed after a candidate failure: {exc}") from exc


def final_rollback(db, driver, envelope=None):
    """End of every supervised command: verify stock; if anything is left,
    zero it and verify again. Returns None, or the reason stock could not be
    verified (the emergency stop is then latched).

    A stop request (KeyboardInterrupt) during the final rollback does not
    abandon it: the rollback is restarted and completed, then the stop is
    re-raised. A second stop latches the emergency stop before propagating,
    so an interrupted final rollback never ends with stock unverified and
    nothing latched."""
    stop = None
    while True:
        try:
            reason = _final_rollback_once(db, driver, envelope, force=stop is not None)
            break
        except KeyboardInterrupt as exc:
            if stop is not None:
                reason = "final rollback unverified: interrupted twice"
                arbiter = getattr(driver, "arbiter", None)
                if arbiter is not None:
                    arbiter.latch(reason, None, source="controller")
                log_event(db, None, "controller", reason)
                raise
            stop = exc
            log_event(db, None, "controller", "stop requested during final rollback; finishing the rollback")
    if stop is not None:
        raise stop
    return reason


def _final_rollback_once(db, driver, envelope, force=False):
    try:
        if force:
            raise ScanError("restarted after a stop request")
        verify_stock(driver, envelope=envelope)
        return None
    except ScanError as first:
        warnings = restore_all(driver)
        try:
            verify_stock(driver, envelope=envelope)
        except ScanError as exc:
            reason = f"final rollback unverified: {exc}"
            arbiter = getattr(driver, "arbiter", None)
            if arbiter is not None:
                arbiter.latch(reason, None, source="controller")
            log_event(db, None, "controller", reason + (f" ({'; '.join(warnings)})" if warnings else ""))
            return reason
        log_event(db, None, "controller", f"final rollback restored stock: {first}")
        return None


def recover(db, driver, driver_version=EXPECTED_DRIVER, envelope=None):
    """Zero every writable knob, verify stock by readback, then mark the
    newest pending trial recovered and clear a latched emergency stop."""
    row = db.execute(
        "SELECT record FROM hardware_trial WHERE state='pending' AND gpu=? ORDER BY rowid DESC LIMIT 1",
        (driver.gpu.casefold(),),
    ).fetchone()
    arbiter = getattr(driver, "arbiter", None)
    latch = arbiter.latched() if arbiter is not None else None
    database = db.execute("PRAGMA database_list").fetchone()[2]
    if latch and latch.get("database") and Path(latch["database"]) != Path(database):
        raise ControlFailure(f"Emergency stop belongs to {latch['database']}. Run hardware-recover with that database.")
    if not row and latch is None:
        previous = db.execute("SELECT id, state FROM hardware_trial WHERE gpu=? ORDER BY rowid DESC LIMIT 1",
                              (driver.gpu.casefold(),)).fetchone()
        detail = f" Last trial {previous[0]} is {previous[1]}." if previous else " No trials for this GPU."
        raise ScanError(f"No pending hardware trial or emergency stop for this UUID and database ({database}).{detail}")
    record = json.loads(row["record"]) if row else None
    fingerprint = verify_target(driver.identity(), driver_version)
    if record is not None and fingerprint != record["fingerprint"]:
        raise ControlFailure("Hardware fingerprint differs from the pending trial")
    if arbiter is not None and latch is None:
        arbiter.latch("pending trial recovery in progress", record["id"], source="recover")
        latch = arbiter.latched()
    baseline = None
    if record and "stock_curve" in record and "stock_protection" in record:
        baseline = Baseline(fingerprint, record["stock_protection"], record["stock_curve"], {}, record["factory_limit_w"])
    try:
        warnings = restore_all(driver)
        _, _, sample = verify_stock(driver, baseline, envelope)
        if (record is not None and record.get("factory_limit_w") is not None
                and abs(sample["power_limit_w"] - record["factory_limit_w"]) > .5):
            raise ControlFailure("Enforced power limit differs from the factory value recorded for the trial")
    except Exception as exc:
        log_event(db, record["id"] if record else None, "recover", f"stock verification failed: {exc}")
        raise
    if record is not None:
        record["recovered_at"] = utc_now()
        record["recovery_warnings"] = warnings
        write_record(db, record, "recovered")
        log_event(db, record["id"], "recover", "stock verified by readback")
    if latch is not None:
        arbiter.clear("hardware-recover verified stock")
        log_event(db, latch.get("trial"), "recover",
                  f"emergency stop cleared after verified stock (latched: {latch.get('reason')})")
    return record or {"id": None, "recovered_at": utc_now(), "recovery_warnings": warnings, "estop": latch}
