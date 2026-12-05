"""Reproducible reports assembled only from completed trial records."""

from collections import Counter
import csv
import json
from pathlib import Path

from .engine import PHASES, settings_of
from .model import Limits, MODE
from .search import champions, pareto
from .sim import STOCK_CURVE


def curve_and_memory(trials, limits):
    curve = []
    for mv, stock_mhz in STOCK_CURVE.items():
        core = [r for r in trials if r["voltage_mv"] == mv and r["phase"] == "core"]
        baseline = next((r for r in trials if r["voltage_mv"] == mv and r["phase"] == "reference"
                         and r["state"] in ("passed", "rejected")), None)
        tested = [r for r in core if r["state"] in ("passed", "rejected")]
        failures = [r for r in tested if r["state"] == "rejected"]
        ceiling = min((r["core_mhz"] for r in failures), default=None)
        safe = max((r["core_mhz"] for r in tested if r["state"] == "passed"), default=0)
        passing = baseline is not None and baseline["state"] == "passed"
        if mv > limits.voltage_mv:
            coverage = "outside configured envelope"
        elif passing:
            coverage = "bracketed" if failures else "passed within tested range"
        elif baseline:
            coverage = "reference rejected"
        else:
            coverage = "unobserved"
        curve.append({
            "voltage_mv": mv, "stock_mhz": stock_mhz, "stable_offset_mhz": safe if passing else None,
            "stable_core_mhz": stock_mhz + safe if passing else None,
            "first_rejected_offset_mhz": ceiling, "trials": len(tested), "coverage": coverage,
        })
    memory = [
        {"offset_mhz": r["memory_mhz"], "state": r["state"], "reason": r["reason"]}
        for r in trials if r["phase"] == "memory" and r["state"] in ("passed", "rejected")
    ]
    return curve, sorted(memory, key=lambda r: r["offset_mhz"])


def snapshot(journal, run_id=None, trial_id=None):
    experiment = journal.experiment(run_id)
    if not experiment:
        return {"experiment": None, "history": journal.historical()}
    trials = journal.trials(experiment["id"])
    limits = Limits(**experiment["config"]["limits"])
    curve, memory = curve_and_memory(trials, limits)
    finished = [r for r in trials if r["state"] in ("passed", "rejected")]
    confirmed = [
        (settings_of(r), r["metrics"]) for r in finished
        if r["phase"] == "confirm" and r["state"] == "passed"
    ]
    front = pareto(confirmed)
    profiles = [
        {"name": name, "setting": setting._asdict(), "metrics": metrics, "mode": MODE,
         "applicable_to_hardware": False}
        for name, (setting, metrics) in champions(front).items()
    ]
    selected = next((r for r in trials if r["id"] == trial_id), None)
    # Keep the most recent scored sample available during optimizer pauses.
    if selected is None and trials:
        selected = trials[-1]
    samples = journal.samples(selected["id"]) if selected is not None else []
    return {
        "experiment": experiment, "curve": curve, "memory": memory, "profiles": profiles,
        "pareto": [{"setting": setting._asdict(), "metrics": metrics} for setting, metrics in front],
        "trials": trials, "sample_trial": selected, "samples": samples,
        "history": journal.historical(),
        "phase_counts": {phase: dict(Counter(r["state"] for r in trials if r["phase"] == phase))
                         for phase in PHASES},
        "rejections": dict(Counter(r["reason"].split("/")[0] for r in finished if r["reason"])),
    }


def _json(path, data):
    path.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def export_report(journal, out, run_id=None):
    data = snapshot(journal, run_id)
    if data["experiment"] is None:
        raise ValueError("There is no experiment to report")
    out = Path(out)
    out.mkdir(exist_ok=True, parents=True)
    _json(out / "experiment.json", data)
    _json(out / "profiles.json", {"mode": MODE, "applicable_to_hardware": False, "profiles": data["profiles"]})
    _json(out / "telemetry.json", {
        "mode": MODE,
        "trials": [{"id": row["id"], "samples": journal.samples(row["id"])} for row in data["trials"]],
    })
    with (out / "voltage-frequency.csv").open("w", encoding="utf-8", newline="") as handle:
        fields = ["mode", *data["curve"][0]]
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows({"mode": MODE, **row} for row in data["curve"])
    experiment = data["experiment"]
    lines = [
        "# Simulated silicon characterization", "",
        f"Experiment `{experiment['id']}` · {experiment['state']}", "",
        "All results in this report come from the simulator. Profile scores and stability margins describe the model.",
        "",
        "## Profiles confirmed in simulation", "",
        "| Profile | Voltage (mV) | Core offset (MHz) | Memory offset (MHz) | Relative performance | Relative efficiency | Thermal headroom (°C) |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for profile in data["profiles"]:
        setting, metrics = profile["setting"], profile["metrics"]
        lines.append(
            f"| {profile['name']} | {setting['voltage_mv']} | {setting['core_mhz']} | {setting['memory_mhz']} | "
            f"{metrics['performance']:.3f} | {metrics['efficiency']:.3f} | {metrics['minimum_headroom_c']:.1f} |"
        )
    if not data["profiles"]:
        lines += ["", "No settings have passed extended confirmation."]
    lines += ["", "## Independent core voltage-frequency boundary", "",
              "| Voltage (mV) | Stock (MHz) | Passing (MHz) | First rejected offset (MHz) | Coverage |",
              "| ---: | ---: | ---: | ---: | --- |"]
    for row in data["curve"]:
        passing, rejected = row["stable_core_mhz"], row["first_rejected_offset_mhz"]
        lines.append(
            f"| {row['voltage_mv']} | {row['stock_mhz']} | {passing if passing is not None else '—'} | "
            f"{rejected if rejected is not None else '—'} | {row['coverage']} |"
        )
    lines += ["", "## Independent memory checks", "", "| Offset (MHz) | Outcome | Detail |", "| ---: | --- | --- |"]
    for row in data["memory"]:
        lines.append(f"| {row['offset_mhz']} | {row['state']} | {row['reason'] or '—'} |")
    if data["rejections"]:
        lines += ["", "## Rejection counts", ""]
        lines += [f"- {reason.replace('_', ' ').capitalize()} · {count}"
                  for reason, count in sorted(data["rejections"].items())]
    (out / "characterization.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
