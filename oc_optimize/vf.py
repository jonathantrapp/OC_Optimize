"""Hardware-measured per-voltage-point V/F characterization.

For each selected driver V/F point the campaign locks the core to that point
(guarded NVAPI voltage-point lock), offsets only that point, runs the
screening workloads and requires the *measured* voltage and effective clock to
match the requested bin. The stable offset is bracketed adaptively; the best
passing offset is then confirmed with longer, multi-workload validation.

Voltage bins come from the installed GPU's own graphics V/F table. Bins whose
point cannot be held under load (power- or thermal-limited, or below the
idle floor) are reported as unreachable, not estimated.
"""

from dataclasses import asdict, dataclass, field

from .nvoc import CORE_STEP_MHZ
from .safety import ScanError
from .search import Bracket


@dataclass
class VfConfig:
    min_mv: float = 700
    max_mv: float = 1000
    voltage_points: int = 8
    voltages: tuple = ()
    offset_min_mhz: int = -150
    offset_max_mhz: int = 150
    step_mhz: int = CORE_STEP_MHZ
    screen_workloads: tuple = ("cuda",)
    screen_seconds: int = 30
    confirm_workloads: tuple = ("cuda", "mixed")
    confirm_seconds: int = 120
    max_trials: int = 200

    def __post_init__(self):
        # 700 and 700.0 are one setting, but not one JSON text: a campaign's
        # checksum must not depend on which of them was typed.
        self.min_mv, self.max_mv = float(self.min_mv), float(self.max_mv)
        if self.step_mhz % CORE_STEP_MHZ or self.step_mhz <= 0:
            raise ValueError(f"Offset step must be a positive multiple of {CORE_STEP_MHZ} MHz")
        if not self.min_mv < self.max_mv:
            raise ValueError("Minimum voltage must be below the maximum")
        if not 1 <= self.voltage_points <= 64:
            raise ValueError("Select 1–64 voltage points")
        if not 10 <= self.screen_seconds <= 600 or not self.screen_seconds <= self.confirm_seconds <= 3600:
            raise ValueError("Screening must be 10–600 s and confirmation at least as long, up to 3600 s")
        if not 1 <= self.max_trials <= 1000:
            raise ValueError("Use a V/F trial budget of 1–1000")
        Bracket(self.offset_min_mhz, self.offset_max_mhz, self.step_mhz)  # rejects an empty offset grid


def eligible_points(curve, min_mv, max_mv):
    """Distinct-voltage graphics points inside [min_mv, max_mv] (lowest index
    wins when the driver repeats a voltage)."""
    seen = {}
    for point in sorted(curve, key=lambda p: (p.voltage_mv, p.index)):
        if min_mv <= point.voltage_mv <= max_mv and point.voltage_mv not in seen:
            seen[point.voltage_mv] = point
    return list(seen.values())


def select_bins(points, count, voltages=()):
    """Pick driver points: nearest to each requested voltage, or ``count``
    points spread evenly by voltage including both ends."""
    if not points:
        raise ScanError("No driver V/F points inside the authorized voltage range")
    if voltages:
        chosen = {min(points, key=lambda p: (abs(p.voltage_mv - mv), p.index)).index: None for mv in voltages}
        return [p for p in points if p.index in chosen]
    if count >= len(points):
        return list(points)
    low, high = points[0].voltage_mv, points[-1].voltage_mv
    picks = []
    for i in range(count):
        target = low + (high - low) * i / max(1, count - 1)
        best = min((p for p in points if p not in picks), key=lambda p: abs(p.voltage_mv - target))
        picks.append(best)
    return sorted(picks, key=lambda p: p.voltage_mv)


@dataclass
class BinResult:
    index: int
    voltage_mv: float
    default_mhz: float
    passed: list = field(default_factory=list)
    failed: list = field(default_factory=list)
    inconclusive: list = field(default_factory=list)
    stable_offset_mhz: int | None = None
    first_failed_offset_mhz: int | None = None
    confirmed_offset_mhz: int | None = None
    coverage: str = "untested"
    trials: list = field(default_factory=list)

    @property
    def stable_mhz(self):
        offset = self.confirmed_offset_mhz
        return None if offset is None else self.default_mhz + offset

    def as_dict(self):
        return {**asdict(self), "stable_mhz": self.stable_mhz}


def point_spec(point, offset, workloads, seconds, campaign, phase):
    from .hardware import TrialSpec

    return TrialSpec(
        phase=phase, kind="vf-point", workloads=tuple(workloads), seconds=seconds,
        points={point.index: offset} if offset else {}, lock_point=point.index,
        expect={"voltage_mv": point.voltage_mv, "frequency_mhz": point.default_mhz + offset},
        campaign=campaign, note=f"{point.voltage_mv:g} mV bin, point {point.index}, {offset:+d} MHz",
    )


OUTCOME = {"passed": "pass", "unstable": "fail", "driver_reset": "fail", "inconclusive": "inconclusive",
           "limit": "inconclusive"}


def outcome_line(record):
    """One progress line per finished trial: the outcome and, unless it
    passed, why (an inconclusive point names its limit or fault)."""
    outcome, fault = record.get("outcome"), record.get("fault")
    return f"{'':10}-> {outcome}" + (f": {fault}" if fault and outcome != "passed" else "")


def characterize(session, bins, config, campaign, completed=None, progress=print):
    """Bracket and confirm each bin. ``completed`` maps (phase, point, offset)
    to finished trial records for deterministic resume."""
    completed = completed or {}
    results = []
    hint = 0
    trials = 0

    def run(point, offset, phase, workloads, seconds):
        nonlocal trials
        key = (phase, point.index, offset)
        if key not in completed:
            if trials >= config.max_trials:
                raise BudgetExhausted
            trials += 1
            progress(f"{phase:9} {point.voltage_mv:7.2f} mV  point {point.index:3}  {offset:+4d} MHz")
            completed[key] = session.trial(point_spec(point, offset, workloads, seconds, campaign, phase))
            progress(outcome_line(completed[key]))
        return completed[key]

    try:
        for point in bins:
            result = BinResult(point.index, point.voltage_mv, point.default_mhz)
            results.append(result)
            bracket = Bracket(config.offset_min_mhz, config.offset_max_mhz, config.step_mhz, hint)
            while (offset := bracket.next()) is not None:
                record = run(point, offset, "vf-screen", config.screen_workloads, config.screen_seconds)
                bracket.record(offset, OUTCOME.get(record["outcome"], "inconclusive"))
                result.trials.append(record["id"])
            # Extended confirmation of the best screening pass; step down on failure.
            candidate = bracket.stable
            while candidate is not None:
                record = run(point, candidate, "vf-confirm", config.confirm_workloads, config.confirm_seconds)
                result.trials.append(record["id"])
                outcome = OUTCOME.get(record["outcome"], "inconclusive")
                if outcome == "pass":
                    result.confirmed_offset_mhz = candidate
                    break
                bracket.record(candidate, outcome)
                if outcome == "inconclusive":
                    break
                candidate = bracket.stable
            result.passed = sorted(bracket.passed)
            result.failed = sorted(bracket.failed)
            result.inconclusive = sorted(bracket.inconclusive)
            result.stable_offset_mhz = bracket.stable
            result.first_failed_offset_mhz = bracket.ceiling
            result.coverage = bracket.status
            confirmed = result.confirmed_offset_mhz
            progress(f"bin {point.voltage_mv:7.2f} mV  point {point.index:3}: {result.coverage}; "
                     + (f"confirmed {confirmed:+d} MHz" if confirmed is not None else "no confirmed offset")
                     + (f"; inconclusive at {', '.join(f'{o:+d}' for o in result.inconclusive)} MHz"
                        if result.inconclusive else ""))
            if result.confirmed_offset_mhz is not None:
                # Neighbouring bins start one step below this bin's result.
                hint = result.confirmed_offset_mhz - config.step_mhz
    except BudgetExhausted:
        results[-1].coverage = "trial budget exhausted"
    return results


class BudgetExhausted(Exception):
    pass


def interpolate(curve_points, results, step_mhz=CORE_STEP_MHZ):
    """Per-point evidence for every eligible point, never crossing a bin that
    was tested without confirmation.

    ``results`` holds every bin that was characterized, confirmed or not.
    Each row has ``offset_mhz`` (the stable offset evidence supports, or None)
    and a ``source``:

    * ``measured``            the bin itself passed extended confirmation;
    * ``interpolated``        between two tested bins that *both* confirmed:
                              the smaller of their offsets;
    * ``tested-unconfirmed``  the bin was tested but not confirmed (failed,
                              inconclusive, unreachable, budget-limited). No
                              offset; ``ceiling_offset_mhz`` is 0 (stock), or
                              lower when it failed at or below stock;
    * ``untested``            outside the tested span, or next to a tested
                              bin that did not confirm. Keeps stock.
    """
    tested = sorted(results, key=lambda r: r.voltage_mv)

    def confirmed(result):
        return result.confirmed_offset_mhz is not None

    rows = []
    for point in curve_points:
        row = {"index": point.index, "voltage_mv": point.voltage_mv, "default_mhz": point.default_mhz}
        exact = next((r for r in tested if r.index == point.index), None)
        if exact is not None:
            if confirmed(exact):
                rows.append(row | {"offset_mhz": exact.confirmed_offset_mhz, "source": "measured"})
            else:
                failed = getattr(exact, "first_failed_offset_mhz", None)
                ceiling = failed - step_mhz if failed is not None and failed <= 0 else 0
                rows.append(row | {"offset_mhz": None, "source": "tested-unconfirmed", "ceiling_offset_mhz": ceiling,
                                   "coverage": getattr(exact, "coverage", None)})
            continue
        below = [r for r in tested if r.voltage_mv < point.voltage_mv]
        above = [r for r in tested if r.voltage_mv > point.voltage_mv]
        if below and above and confirmed(below[-1]) and confirmed(above[0]):
            offset = min(below[-1].confirmed_offset_mhz, above[0].confirmed_offset_mhz)
            rows.append(row | {"offset_mhz": offset, "source": "interpolated"})
        else:
            rows.append(row | {"offset_mhz": None, "source": "untested"})
    return rows
