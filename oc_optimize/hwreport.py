"""Hardware characterization reports built only from the hardware journal.

Every value here comes from a supervised trial record, the integration-test
gate, or a saved characterization result. Nothing is estimated or simulated;
missing data is reported as missing. Records produced against the test-only
GPU emulator carry mode EMULATED and are labelled as such everywhere; they
are never presented as hardware measurements.
"""

import csv
import json
from pathlib import Path

from .store import connect

PHASES = {
    "reference": "stock reference", "baseline-check": "stock baseline", "gate": "integration test",
    "vf-screen": "screening", "vf-confirm": "extended confirmation", "vram-screen": "screening",
    "vram-soak": "extended confirmation", "profile-validate": "daily-use validation", "trial": "single trial",
}


def _table(db, name):
    return db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _peak(samples, key):
    values = [s[key] for s in samples if isinstance(s.get(key), int | float)]
    return max(values, default=None)


def trial_summary(record, state=None):
    samples = record.get("samples") or []
    loaded = [s for s in samples if s.get("workload") not in (None, "idle")]
    knobs = record.get("knobs") or {}
    points = knobs.get("points") or {}
    return {
        "id": record["id"], "mode": record.get("mode"), "at": record.get("created"),
        "campaign": record.get("campaign"), "phase": record.get("phase"),
        "tier": PHASES.get(record.get("phase"), record.get("phase")), "kind": record.get("kind"),
        "state": state or record.get("state"), "outcome": record.get("outcome"),
        "core_offset_mhz": knobs.get("core_mhz", 0), "memory_offset_mhz": knobs.get("memory_mhz", 0),
        "points": points, "lock_point": knobs.get("lock_point"), "workloads": record.get("workloads"),
        "note": record.get("note"),
        "peak_core_c": _peak(loaded or samples, "core_c"), "peak_hotspot_c": _peak(loaded or samples, "hotspot_c"),
        "peak_board_w": _peak(loaded or samples, "power_draw_w"), "peak_voltage_mv": _peak(loaded, "voltage_mv"),
        "median_clock_mhz": _median([s["clock_mhz"] for s in loaded if isinstance(s.get("clock_mhz"), int | float)]),
        "sample_count": len(samples),
        "fault": record.get("rollback_fault") or record.get("fault"),
        "original_fault": record.get("fault"), "pre_rollback_outcome": record.get("pre_rollback_outcome"),
        "rollback_fault": record.get("rollback_fault"), "rollback_warnings": record.get("rollback_warnings"),
        "attempted": record.get("attempted"), "readback": record.get("readback"),
        "native_failure": record.get("native_failure"),
        "rollback_verified_at": record.get("rollback_verified_at"), "recovered_at": record.get("recovered_at"),
        "rollback_verified": bool(record.get("rollback_verified_at")),
        "baseline_after": record.get("baseline_after"),
    }


def _median(values):
    values = sorted(values)
    return values[len(values) // 2] if values else None


def trials(db, limit=None):
    if not _table(db, "hardware_trial"):
        return []
    query = "SELECT state, record FROM hardware_trial ORDER BY rowid DESC" + (" LIMIT ?" if limit else "")
    rows = db.execute(query, (limit,) if limit else ())
    return [trial_summary(json.loads(row["record"]), row["state"]) for row in rows]


def results(db, kind):
    if not _table(db, "hardware_result"):
        return []
    return [json.loads(row["payload"]) for row in
            db.execute("SELECT payload FROM hardware_result WHERE kind=? ORDER BY id", (kind,))]


def gates(db):
    if not _table(db, "hardware_gate"):
        return []
    out = []
    for row in db.execute("SELECT gpu, created, passed, record FROM hardware_gate ORDER BY rowid"):
        record = json.loads(row["record"])
        out.append({"gpu": row["gpu"], "created": row["created"], "passed": bool(row["passed"]),
                    "steps": [{k: s.get(k) for k in ("name", "ok", "error", "seconds")} for s in record.get("steps", [])],
                    "memory_calibration": record.get("memory_calibration"),
                    "stock_peak_voltage_mv": record.get("stock_peak_voltage_mv"),
                    "factory_limit_w": record.get("factory_limit_w"),
                    "mode": record.get("mode") or (record.get("binding") or {}).get("mode"),
                    "binding": record.get("binding")})
    return out


def events(db, limit=200):
    if not _table(db, "hardware_event"):
        return []
    columns = [c[1] for c in db.execute("PRAGMA table_info(hardware_event)")]
    rows = db.execute(f"SELECT * FROM hardware_event ORDER BY rowid DESC LIMIT {int(limit)}")
    return [dict(zip(columns, tuple(row), strict=True)) for row in rows]


def vf_curve(result):
    """Stock vs measured V/F rows for one saved V/F characterization."""
    bins = {b["index"]: b for b in result.get("bins", [])}
    rows = []
    for row in result.get("recommendations", []):
        measured = bins.get(row["index"])
        rows.append({
            "index": row["index"], "voltage_mv": row["voltage_mv"], "stock_mhz": row["default_mhz"],
            "screened_offset_mhz": measured["stable_offset_mhz"] if measured else None,
            "first_failed_offset_mhz": measured["first_failed_offset_mhz"] if measured else None,
            "confirmed_offset_mhz": measured["confirmed_offset_mhz"] if measured else None,
            "coverage": measured["coverage"] if measured else None,
            "recommended_offset_mhz": row["offset_mhz"], "source": row["source"],
        })
    return rows


def evidence_mode(trial_list, gate_list):
    """EMULATED, HARDWARE_MEASURED, MIXED (both present) or NO DATA."""
    modes = {t.get("mode") for t in trial_list} | {g.get("mode") for g in gate_list}
    modes = {mode if mode in ("EMULATED", "HARDWARE_MEASURED") else "UNLABELLED" for mode in modes if mode}
    if not modes:
        return "NO DATA"
    if len(modes) == 1:
        return modes.pop()
    return "MIXED (" + ", ".join(sorted(modes)) + ")"


def summary(db):
    vf = results(db, "vf")
    vram = results(db, "vram")
    validations = results(db, "profile-validation")
    latest_vf = vf[-1] if vf else None
    profiles = {}
    for profile in (latest_vf or {}).get("profiles", []):
        profiles[profile["name"]] = profile
    for entry in validations:
        profile = entry["profile"]
        if latest_vf is None or profile.get("campaign") in (None, latest_vf.get("campaign")):
            profiles[profile["name"]] = profile
    gate_list = gates(db)
    return {
        "mode": evidence_mode(trials(db), gate_list),
        "gate": gate_list[-1] if gate_list else None,
        "trials": trials(db, 60),
        "vf": None if latest_vf is None else {
            "campaign": latest_vf["campaign"], "created": latest_vf["created"], "mode": latest_vf.get("mode"),
            "stock_peak_voltage_mv": latest_vf.get("stock_peak_voltage_mv"),
            "curve": vf_curve(latest_vf), "skipped_caps": latest_vf.get("skipped_caps", []),
        },
        "vram": vram[-1] if vram else None,
        "profiles": [{k: p.get(k) for k in ("name", "tier", "mode", "roles", "cap_mv", "cap_mhz", "margin_mhz",
                                             "memory_offset_mhz", "measured", "validation", "revoked")}
                     for p in profiles.values()],
        "events": events(db, 50),
    }


# ----- export ------------------------------------------------------------------------------
def write_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as handle:
        if not rows:
            handle.write("")
            return
        writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
        writer.writeheader()
        for row in rows:
            writer.writerow({k: json.dumps(v) if isinstance(v, dict | list) else v for k, v in row.items()})


def vf_svg(curve, profiles):
    """Stock curve, measured stable bins and profile curves as a standalone SVG."""
    if not curve:
        return None
    width, height, pad = 760, 420, 56
    voltages = [r["voltage_mv"] for r in curve]
    stable = [(r["voltage_mv"], r["stock_mhz"] + r["confirmed_offset_mhz"]) for r in curve
              if r["confirmed_offset_mhz"] is not None]
    freqs = [r["stock_mhz"] for r in curve] + [f for _, f in stable]
    for p in profiles:
        freqs += [row["target_mhz"] for row in p.get("points", []) if row["voltage_mv"] <= max(voltages)]
    x0, x1, y0, y1 = min(voltages), max(voltages), min(freqs) - 30, max(freqs) + 30

    def xy(v, f):
        return (pad + (v - x0) / max(1, x1 - x0) * (width - 2 * pad),
                height - pad - (f - y0) / max(1, y1 - y0) * (height - 2 * pad))

    def path(points):
        return " ".join(f"{'M' if i == 0 else 'L'}{x:.1f},{y:.1f}" for i, (x, y) in enumerate(xy(*p) for p in points))

    parts = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" '
             f'font-family="sans-serif" font-size="12">',
             f'<rect width="{width}" height="{height}" fill="white"/>',
             f'<text x="{pad}" y="24" font-size="15">Hardware-measured V/F characterization</text>']
    for i in range(6):
        f = y0 + (y1 - y0) * i / 5
        _, y = xy(x0, f)
        parts.append(f'<line x1="{pad}" x2="{width - pad}" y1="{y:.1f}" y2="{y:.1f}" stroke="#e5e5e5"/>'
                     f'<text x="{pad - 6}" y="{y + 4:.1f}" text-anchor="end">{f:.0f}</text>')
    for i in range(6):
        v = x0 + (x1 - x0) * i / 5
        x, _ = xy(v, y0)
        parts.append(f'<text x="{x:.1f}" y="{height - pad + 18}" text-anchor="middle">{v:.0f}</text>')
    parts.append(f'<text x="{width / 2}" y="{height - 12}" text-anchor="middle">Voltage (mV)</text>'
                 f'<text x="16" y="{height / 2}" transform="rotate(-90 16 {height / 2})" '
                 f'text-anchor="middle">Frequency (MHz)</text>')
    parts.append(f'<path d="{path([(r["voltage_mv"], r["stock_mhz"]) for r in curve])}" fill="none" '
                 f'stroke="#6b7280" stroke-width="2"/>')
    palette = ("#2563eb", "#16a34a", "#d97706", "#9333ea")
    for i, profile in enumerate(profiles[:4]):
        points = [(row["voltage_mv"], row["target_mhz"]) for row in profile.get("points", [])
                  if row["voltage_mv"] <= max(voltages)]
        parts.append(f'<path d="{path(points)}" fill="none" stroke="{palette[i]}" stroke-width="1.5" '
                     f'stroke-dasharray="5 3"/>')
        parts.append(f'<text x="{width - pad}" y="{48 + 16 * i}" text-anchor="end" fill="{palette[i]}">'
                     f'{profile["name"]} ({profile["tier"]})</text>')
    for v, f in stable:
        x, y = xy(v, f)
        parts.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="4.5" fill="#dc2626"/>')
    parts.append(f'<text x="{pad + 8}" y="48" fill="#6b7280">stock driver curve</text>'
                 f'<text x="{pad + 8}" y="64" fill="#dc2626">● confirmed stable bin (locked)</text>')
    parts.append("</svg>")
    return "\n".join(parts)


def markdown(data, profiles):
    mode = data["mode"]
    lines = ["# Hardware characterization report", "", f"**Evidence: {mode}.**", ""]
    if mode == "HARDWARE_MEASURED":
        lines.append("All values below were measured by supervised trials on the GPU recorded in this database.")
    elif mode == "EMULATED":
        lines.append("All values below come from the test-only GPU emulator. They are NOT hardware measurements "
                     "and say nothing about any physical GPU.")
    elif mode.startswith("MIXED"):
        lines.append("This database mixes emulator and hardware records. Check the mode column of every trial; "
                     "only HARDWARE_MEASURED rows are measurements.")
    lines += ["Profiles are data files; OC Optimize never applies them at startup.", ""]
    gate = data["gate"]
    lines += ["## Integration test", ""]
    if gate is None:
        lines.append("No integration test recorded. Experimental writes remain disabled.")
    else:
        lines.append(f"{'PASSED' if gate['passed'] else 'FAILED'} ({gate.get('mode')}) at {gate['created']} on {gate['gpu']}; "
                     f"stock loaded peak {gate['stock_peak_voltage_mv']} mV; factory limit {gate['factory_limit_w']} W.")
        lines += ["", "| step | ok | seconds | error |", "|---|---|---|---|"]
        lines += [f"| {s['name']} | {s['ok']} | {s['seconds']} | {s['error'] or ''} |" for s in gate["steps"]]
    lines += ["", "## V/F characterization", ""]
    if data["vf"] is None:
        lines.append("No V/F characterization recorded.")
    else:
        measured = [r for r in data["vf"]["curve"] if r["coverage"]]
        lines += [f"Campaign {data['vf']['campaign']} ({data['vf']['created']}, {data['vf'].get('mode')}).", "",
                  "| point | voltage mV | stock MHz | screened | first fail | confirmed | coverage |",
                  "|---|---|---|---|---|---|---|"]
        lines += [f"| {r['index']} | {r['voltage_mv']:g} | {r['stock_mhz']:g} | {r['screened_offset_mhz']} | "
                  f"{r['first_failed_offset_mhz']} | {r['confirmed_offset_mhz']} | {r['coverage']} |" for r in measured]
        for skip in data["vf"]["skipped_caps"]:
            lines.append(f"\nSkipped cap {skip['cap_mv']} mV: {skip['reason']}")
    lines += ["", "## VRAM", ""]
    vram = data["vram"]
    if vram is None:
        lines.append("No VRAM characterization recorded.")
    else:
        lines += [f"Units: {vram['units']} (clock ratio {vram['clock_ratio']}). Screened stable "
                  f"{vram['screened_stable_mhz']}, first failure {vram['first_failed_mhz']}, coverage "
                  f"{vram['coverage']}, heat-soaked {vram['heat_soaked_mhz']}.", "",
                  "| offset | outcome | work-rate ratio | fault |", "|---|---|---|---|"]
        lines += [f"| {p['offset_mhz']} | {p['outcome']} | {p.get('work_rate_ratio', '')} | {p['fault'] or ''} |"
                  for p in vram["probes"]]
        if vram.get("afterburner"):
            lines.append(f"\nAfterburner mapping (operator-measured): {vram['afterburner']}")
    lines += ["", "## Profiles", "",
              "| profile | tier | mode | roles | cap mV | cap MHz | margin | memory | validations |",
              "|---|---|---|---|---|---|---|---|---|"]
    lines += [f"| {p['name']} | {p['tier']}{' (revoked daily-candidate)' if p.get('revoked') else ''} | "
              f"{p.get('mode')} | {', '.join(p.get('roles') or [])} | {p['cap_mv']} | {p['cap_mhz']} | "
              f"{p['margin_mhz']} | {p['memory_offset_mhz']} | "
              f"{'; '.join(v['outcome'] for v in p.get('validation') or []) or 'none'} |" for p in profiles]
    lines += ["", "Tiers: screening = short single-workload pass; extended = locked-bin multi-workload "
              "confirmation; daily-candidate = whole curve passed CUDA, Vulkan, mixed, transitions, VRAM and "
              "a heat soak. A daily candidate still needs your own game/benchmark validation.", ""]
    return "\n".join(lines)


def command(args):
    out = Path(args.out)
    with connect(args.db, readonly=True) as db:
        data = summary(db)
        all_trials = trials(db)
        vf = results(db, "vf")
        validations = results(db, "profile-validation")
    profiles = {p["name"]: p for p in (vf[-1]["profiles"] if vf else [])}
    for entry in validations:
        profiles[entry["profile"]["name"]] = entry["profile"]
    profiles = list(profiles.values())
    out.mkdir(parents=True, exist_ok=True)
    (out / "hardware-summary.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    write_csv(out / "trials.csv", all_trials)
    write_csv(out / "events.csv", data["events"])
    if data["vf"]:
        write_csv(out / "vf-curve.csv", data["vf"]["curve"])
        svg = vf_svg(data["vf"]["curve"], profiles)
        (out / "vf-curve.svg").write_text(svg, encoding="utf-8")
    if data["vram"]:
        write_csv(out / "vram-probes.csv", data["vram"]["probes"])
    (out / "characterization.md").write_text(markdown(data, profiles), encoding="utf-8")
    print(f"Hardware report written to {out.resolve()} ({len(all_trials)} trials)")
    return data
