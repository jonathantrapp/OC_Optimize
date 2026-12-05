"""Staged scan. All backend access passes through a watchdog."""

from dataclasses import asdict
from statistics import mean, median, pstdev

from .model import (
    AMBIENTS,
    CORE_STEP,
    MEMORY_STEP,
    WORKLOADS,
    Limits,
    ScanError,
    Setting,
    check_readback,
    temperature_or_power_fault,
)
from .search import champions, joint_grid, next_boundary, pareto, propose
from .watchdog import Watchdog

SCAN_VERSION = 2
PHASES = ("reference", "core", "memory", "joint", "confirm")


def settings_of(row):
    return Setting(row["voltage_mv"], row["core_mhz"], row["memory_mhz"])


def summarize(samples, limits):
    scenarios = {}
    for workload in WORKLOADS:
        for ambient in AMBIENTS:
            group = [s for s in samples if s["workload"] == workload and s["ambient_c"] == ambient]
            key = f"{workload}/{ambient}"
            scores = [s["score"] for s in group]
            scenarios[key] = {
                "score": median(scores),
                "efficiency": sum(scores) / sum(s["board_w"] for s in group),
                "spread": pstdev(scores) / mean(scores),
            }
    thermal = observed_peaks(samples)
    maximum_core = thermal["peak_core_c"]
    maximum_hotspot = thermal["peak_hotspot_c"]
    margin = limits.core_c - maximum_core
    if maximum_hotspot is not None:
        margin = min(margin, limits.hotspot_c - maximum_hotspot)
    spread = max(s["spread"] for s in scenarios.values())
    return {
        "scenarios": scenarios,
        **thermal,
        "mean_board_w": mean(s["board_w"] for s in samples),
        "minimum_headroom_c": margin,
        "stability": max(.01, min(1.0, margin / 30)) / (1 + 8 * spread),
        "peak_relative_score_spread": spread,
    }


def observed_peaks(samples):
    return {
        "peak_core_c": max(s["core_c"] for s in samples),
        "peak_hotspot_c": max((s["hotspot_c"] for s in samples if s["hotspot_c"] is not None), default=None),
        "peak_board_w": max(s["board_w"] for s in samples),
        "sample_count": len(samples),
    }


def relative(metrics, baselines):
    for key in ("score", "efficiency"):
        values = [
            scenario[key] / baselines[name][key]
            for name, scenario in metrics["scenarios"].items()
        ]
        metrics["performance" if key == "score" else key] = mean(values)


def regression(metrics, comparison, threshold=.03):
    return next((
        key for key, scenario in metrics["scenarios"].items()
        if scenario["score"] < comparison[key]["score"] * (1 - threshold)
    ), None)


class Scan:
    def __init__(self, journal, run_id, config, *, timeout_s=2.0, fault=None, progress=print):
        self.journal = journal
        self.run_id = run_id
        self.config = config
        self.limits = Limits(**config["limits"])
        self.timeout_s = timeout_s
        self.fault = fault
        self.progress = progress
        self.backend = None
        self.rows = {
            (row["phase"], settings_of(row)): row
            for row in journal.trials(run_id) if row["state"] in ("passed", "rejected")
        }
        self.references = {}

    def start_backend(self, fault=None):
        return Watchdog(asdict(self.limits), self.config["seed"], self.timeout_s, fault)

    def _restore(self):
        try:
            self.backend.request("restore")
            check_readback(self.backend.request("read"), self.limits.stock, self.limits)
        except ScanError:
            self.backend.close()
            self.backend = self.start_backend()
            self.backend.request("restore")
            check_readback(self.backend.request("read"), self.limits.stock, self.limits)

    def run(self):
        self.backend = self.start_backend(self.fault)
        try:
            self._restore()
            for row in self.journal.trials(self.run_id):
                if row["state"] == "pending":
                    self.journal.recover(row["id"], "interrupted; baseline readback verified")
            self.journal.state(self.run_id, "running")
            self._run_phases()
            self.journal.state(self.run_id, "completed")
        except BaseException as exc:
            self.journal.state(self.run_id, "paused", str(exc) or type(exc).__name__)
            raise
        finally:
            self.backend.close()

    def _run_phases(self):
        reference = self.trial("reference", self.limits.stock)
        if reference["state"] != "passed":
            raise ScanError(f"Reference rejected: {reference['reason']}")
        self.references[self.limits.reference] = reference["metrics"]["scenarios"]
        for mv in self.limits.voltages:
            result = self.trial("reference", Setting(mv, 0, 0))
            if result["state"] == "passed":
                self.references[mv] = result["metrics"]["scenarios"]

        core_bounds = {}
        for mv in sorted(self.references):
            core_bounds[mv] = self.axis("core", mv, CORE_STEP, self.limits.max_core_mhz)
        memory_bound = self.axis("memory", self.limits.reference, MEMORY_STEP, self.limits.max_memory_mhz)

        candidates = list(joint_grid(core_bounds, memory_bound))
        # Trials are replayed in insertion order, so a resumed posterior uses
        # exactly the same observations as the original process.
        observations = [
            (setting, row["metrics"] if row["state"] == "passed" else None)
            for (phase, setting), row in self.rows.items() if phase == "joint"
        ]
        seen = {setting for setting, _ in observations}
        for _ in range(len(observations), self.config["joint_trials"]):
            candidate = propose([s for s in candidates if s not in seen], observations)
            if candidate is None:
                break
            row = self.trial("joint", candidate)
            observations.append((candidate, row["metrics"] if row["state"] == "passed" else None))
            seen.add(candidate)

        feasible = [(candidate, result) for candidate, result in observations if result]
        finalists = {self.limits.stock}
        # Keep the bounded confirmation budget across resumes.
        for pick in champions(feasible).values():
            finalists.add(pick[0])
        front = pareto(feasible)
        for metric in ("performance", "efficiency", "stability"):
            # Keep alternate finalists when the screening leader loses its
            # thermal margin during longer, independent confirmation.
            for pick, _ in sorted(front, key=lambda item: item[1][metric], reverse=True)[:4]:
                finalists.add(pick)
        for pick, _ in sorted(feasible, key=lambda item: item[1]["performance"], reverse=True)[:5]:
            finalists.add(pick)
        for candidate in sorted(finalists):
            self.trial("confirm", candidate)

    def axis(self, phase, voltage, step, ceiling):
        passed = [0]
        failed = []
        while (offset := next_boundary(passed, failed, step, ceiling)) is not None:
            setting = Setting(voltage, offset, 0) if phase == "core" else Setting(voltage, 0, offset)
            row = self.trial(phase, setting)
            (passed if row["state"] == "passed" else failed).append(offset)
        return max(passed)

    def trial(self, phase, candidate):
        key = (phase, candidate)
        if key in self.rows:
            return self.rows[key]
        self.limits.check(candidate)
        self.progress(f"{phase:9} {candidate.voltage_mv:4} mV  {candidate.core_mhz:+4} core  {candidate.memory_mhz:+5} memory")
        trial_id = self.journal.begin(self.run_id, phase, candidate, self.limits.stock)
        try:
            failure, metrics = self._measure(trial_id, phase, candidate)
        except BaseException as exc:
            # Keep the journal pending if rollback cannot be verified.
            self._restore()
            self.journal.recover(trial_id, str(exc) or type(exc).__name__)
            raise
        self._restore()
        status = "rejected" if failure else "passed"
        self.journal.finish(trial_id, status, failure, metrics)
        row = {"id": trial_id, "state": status, "reason": failure, "metrics": metrics}
        self.rows[key] = row
        return row

    def _measure(self, trial_id, phase, candidate):
        generation = self.backend.request("read")["generation"]
        self.backend.request("apply", candidate)
        check_readback(self.backend.request("read"), candidate, self.limits)
        samples = []
        soak = phase == "confirm"
        steps = 12 if soak else 5
        for repeat in range(3 if soak else 1):
            for ambient in AMBIENTS:
                for name in WORKLOADS:
                    for step in range(steps):
                        sample = self.backend.request("work", (name, ambient, repeat + int(soak), step, steps))
                        failure = temperature_or_power_fault(sample, self.limits)
                        if failure == "invalid_telemetry":
                            raise ScanError(f"Required telemetry unavailable in {name}")
                        self.journal.sample(trial_id, len(samples), sample)
                        samples.append(sample)
                        if sample["generation"] != generation:
                            raise ScanError(f"Driver reset detected in {name}")
                        if failure:
                            return f"{failure}/{name}/{ambient}", observed_peaks(samples)
                        if sample["compute_errors"] or sample["memory_errors"]:
                            error = "compute_error" if sample["compute_errors"] else "memory_error"
                            return f"{error}/{name}/{ambient}", observed_peaks(samples)
                readback = self.backend.request("read")
                if readback["generation"] != generation:
                    raise ScanError("Driver reset detected during verification")
                check_readback(readback, candidate, self.limits)
        metrics = summarize(samples, self.limits)
        local_reference = self.references.get(candidate.voltage_mv, metrics["scenarios"])
        global_reference = self.references.get(self.limits.reference, metrics["scenarios"])
        relative(metrics, global_reference)
        if phase != "reference":
            comparison = regression(metrics, local_reference)
            if comparison:
                return f"performance_regression/{comparison}", metrics
            if phase in ("core", "memory"):
                prior = self.nearest_lower(phase, candidate)
                if prior and (comparison := regression(metrics, prior, threshold=.025)):
                    return f"offset_regression/{comparison}", metrics
        return None, metrics

    def nearest_lower(self, phase, candidate):
        axis = 1 if phase == "core" else 2
        lower = [
            (setting[axis], row["metrics"]["scenarios"])
            for (stage, setting), row in self.rows.items()
            if stage == phase and setting.voltage_mv == candidate.voltage_mv
            and setting[axis] < candidate[axis] and row["state"] == "passed"
        ]
        return max(lower, key=lambda item: item[0])[1] if lower else None
