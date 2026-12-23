"""Conservative V/F profiles from hardware characterization, and their tiers.

Tiers (each is stated in every exported profile):

* ``screening``        built from bins that passed short single-workload
                       screening only. Not for regular use.
* ``extended``         every measured bin used by the curve passed the longer
                       multi-workload confirmation at its locked voltage.
* ``daily-candidate``  the complete curve (and memory offset, if any) then
                       passed ``hardware-validate-profile``: unlocked operation
                       across CUDA, Vulkan, mixed, VRAM and sudden load drops
                       to the top of the curve, plus a heat soak. Still a *candidate*: games and
                       benchmarks you rely on need their own validation.

Profiles are data files. OC Optimize never applies a profile at startup and
has no persistent-apply command.
"""

import csv
import json
import re
from pathlib import Path

from .budget import LOAD_DROP_CYCLE, LOAD_DROP_CYCLES
from .hardware import CLOCK_TOLERANCE_MHZ, TrialSpec
from .model import ScanError, finite_number
from .vfcurve import MAX_STEP_MHZ
from .nvoc import NATIVE_MAX_LOCK_MV, NATIVE_MEMORY_MHZ, NATIVE_POINT_MHZ, UUID, Authorization, utc_now

# Curves built with 30 and 45 MHz hung the driver in real use on the RTX 3070 FE
# (December 2026; the 45 MHz one after about 90 minutes of clean game play). 75 is two 15 MHz bins above the
# larger one: a more careful default, not a measured safe margin.
DEFAULT_MARGIN_MHZ = 75
MAX_MARGIN_MHZ = 300
TIERS = ("screening", "extended", "daily-candidate")
MODES = ("HARDWARE_MEASURED", "EMULATED")
SAFE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}")
# daily-candidate needs at least this much validation per workload and soak.
DAILY_MIN_SECONDS = 60
DAILY_MIN_SOAK_MINUTES = 10


def check_margin(margin_mhz):
    if type(margin_mhz) is not int or not 0 <= margin_mhz <= MAX_MARGIN_MHZ:
        raise ValueError(f"The V/F margin must be an integer from 0 to {MAX_MARGIN_MHZ} MHz")
    return margin_mhz


def point_upper_bound(point, row, margin_mhz):
    """(highest frequency the evidence allows at this point, evidence label)."""
    row = row or {}
    if row.get("offset_mhz") is not None:
        source = row.get("source") or "measured"
        if source.startswith("interpolated"):
            source = "interpolated"
        return point.default_mhz + row["offset_mhz"] - margin_mhz, source
    if row.get("source") == "tested-unconfirmed":
        return point.default_mhz + min(0, row.get("ceiling_offset_mhz") or 0), "tested-unconfirmed (at or below stock)"
    return point.default_mhz, "untested (stock)"


def build_curve(curve, recommendations, cap_mv, margin_mhz):
    """Per-point offsets for a flattened, margin-reduced curve.

    Every point first gets an upper bound from its own evidence (interpolate()
    rows): a measured or interpolated point its offset minus the margin, a
    tested-but-unconfirmed point stock (or less), an untested point stock.
    The curve must be non-decreasing in voltage and flat from the cap up, so
    the target of each point is the minimum of its own bound and every bound
    above it (a suffix minimum): lower points are *lowered* to satisfy the
    shape, and no point is ever raised above its own bound. Points above the
    cap are held at the cap frequency. A curve that would need an offset
    outside the guarded native range is infeasible and rejected; nothing is
    assumed about which voltages the card can reach.
    """
    check_margin(margin_mhz)
    by_index = {row["index"]: row for row in recommendations}
    rows = []
    for point in sorted(curve, key=lambda p: (p.voltage_mv, p.index)):
        upper, source = point_upper_bound(point, by_index.get(point.index), margin_mhz)
        upper = min(upper, point.default_mhz + NATIVE_POINT_MHZ[1])
        rows.append({"index": point.index, "voltage_mv": point.voltage_mv, "default_mhz": point.default_mhz,
                     "upper_mhz": upper, "source": source})
    capped = [i for i, row in enumerate(rows) if row["voltage_mv"] <= cap_mv]
    if not capped:
        raise ScanError("No curve point at or below the voltage cap")
    cap_index = capped[-1]
    cap_target = min(row["upper_mhz"] for row in rows[cap_index:])
    target = cap_target
    for i in range(len(rows) - 1, -1, -1):
        row = rows[i]
        if i > cap_index:
            row["target_mhz"], row["role"] = cap_target, "flattened above cap"
        else:
            target = min(target, row["upper_mhz"])
            row["target_mhz"], row["role"] = target, "cap" if i == cap_index else "curve"
    # The driver lifts any point more than MAX_STEP_MHZ below its upper
    # neighbour, which would push it past its own evidence. Lower the upper
    # point instead so the programmed curve is exactly what the driver runs.
    for previous, row in zip(rows, rows[1:], strict=False):
        if row["target_mhz"] > previous["target_mhz"] + MAX_STEP_MHZ:
            row["target_mhz"] = previous["target_mhz"] + MAX_STEP_MHZ
            row["role"] += f" (step-limited to +{MAX_STEP_MHZ} MHz)"
    for row in rows[cap_index + 1:]:
        row["target_mhz"] = rows[cap_index]["target_mhz"]
    for row in rows:
        offset = round(row["target_mhz"] - row["default_mhz"])
        if not NATIVE_POINT_MHZ[0] <= offset <= NATIVE_POINT_MHZ[1]:
            raise ScanError(f"Cap {cap_mv} mV is infeasible: point {row['index']} ({row['voltage_mv']} mV) would "
                            f"need {offset} MHz, outside the guarded range")
        row["offset_mhz"] = offset
        row["target_mhz"] = row["default_mhz"] + offset
        row["lowered"] = row["target_mhz"] < row["upper_mhz"] - .5
    return rows


def candidate_profiles(curve, results, recommendations, records, uuid, campaign, margin_mhz=DEFAULT_MARGIN_MHZ,
                       memory=None, skipped=None, mode="HARDWARE_MEASURED"):
    """One profile per confirmed bin used as the voltage cap, scored with
    measured confirmation power and clocks; roles picked from those."""
    check_margin(margin_mhz)
    confirmed = [r for r in results if r.confirmed_offset_mhz is not None]
    by_id = {record["id"]: record for record in records}
    profiles = []
    for result in confirmed:
        power = []
        for trial_id in result.trials:
            record = by_id.get(trial_id)
            if record and record["phase"] == "vf-confirm" and record["outcome"] == "passed":
                power += [s["power_draw_w"] for s in record["samples"] if s.get("workload") != "idle"]
        try:
            rows = build_curve(curve, recommendations, result.voltage_mv, margin_mhz)
        except ScanError as exc:
            if skipped is not None:
                skipped.append({"cap_mv": result.voltage_mv, "reason": str(exc)})
            continue
        cap = next(row for row in rows if row["index"] == result.index)
        mean_w = sum(power) / len(power) if power else None
        memory_offset = (memory or {}).get("heat_soaked_mhz")
        profiles.append({
            "name": f"cap-{result.voltage_mv:g}mV", "tier": "extended", "uuid": uuid, "campaign": campaign,
            "mode": mode, "created": utc_now(), "cap_mv": result.voltage_mv, "cap_mhz": cap["target_mhz"],
            "margin_mhz": margin_mhz, "memory_offset_mhz": memory_offset or 0,
            "memory_units": "NVAPI P0 delta MHz",
            "measured": {"confirm_mean_board_w": mean_w, "locked_stable_mhz": result.stable_mhz},
            "points": rows, "applicable_at_startup": False, "validation": [],
        })
    roles = {}
    if profiles:
        roles["performance"] = max(profiles, key=lambda p: p["cap_mhz"])
        scored = [p for p in profiles if p["measured"]["confirm_mean_board_w"]]
        if scored:
            roles["efficiency"] = max(scored, key=lambda p: p["cap_mhz"] / p["measured"]["confirm_mean_board_w"])
            roles["balanced"] = max(scored, key=lambda p: p["cap_mhz"] ** .6 / p["measured"]["confirm_mean_board_w"] ** .4)
    for role, profile in roles.items():
        profile.setdefault("roles", []).append(role)
    return profiles


def safe_name(name):
    if not isinstance(name, str) or not SAFE_NAME.fullmatch(name) or ".." in name:
        raise ScanError(f"Unsafe profile name {name!r}")
    return name


def write_profile(profile, out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    # Names such as cap-862.5mV contain a dot: append suffixes, never replace.
    name = safe_name(profile["name"])
    json_path, csv_path = out / f"{name}.json", out / f"{name}.nvoc.csv"
    json_path.write_text(json.dumps(profile, indent=2) + "\n", encoding="utf-8")
    # NVOC curve CSV (voltage µV, frequency kHz, delta kHz, default kHz) for
    # inspection or manual use with stock NVOC. Never applied by OC Optimize.
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["voltage", "frequency", "delta", "default_frequency"])
        for row in profile["points"]:
            writer.writerow([round(row["voltage_mv"] * 1000), round(row["target_mhz"] * 1000),
                             row["offset_mhz"] * 1000, round(row["default_mhz"] * 1000)])
    return json_path


def check_profile(profile):
    """Reject a profile whose schema, curve, bounds, provenance or validation
    history is not exactly what OC Optimize writes. Returns the profile."""
    if not isinstance(profile, dict):
        raise ScanError("Invalid profile: not a JSON object")
    problems = []

    def need(condition, message):
        if not condition:
            problems.append(message)

    name = profile.get("name")
    need(isinstance(name, str) and SAFE_NAME.fullmatch(name) and ".." not in name, "unsafe or missing name")
    need(isinstance(profile.get("uuid"), str) and UUID.fullmatch(profile["uuid"]), "missing or malformed GPU UUID")
    need(profile.get("tier") in TIERS, f"tier must be one of {TIERS}")
    need(profile.get("mode") in MODES, "missing evidence mode (provenance)")
    need(isinstance(profile.get("campaign"), str) and profile["campaign"], "missing campaign (provenance)")
    need(profile.get("applicable_at_startup") is False, "applicable_at_startup must be false")
    margin = profile.get("margin_mhz")
    need(type(margin) is int and 0 <= margin <= MAX_MARGIN_MHZ, f"margin must be an integer 0–{MAX_MARGIN_MHZ} MHz")
    memory = profile.get("memory_offset_mhz", 0)
    need(type(memory) is int and 0 <= memory <= NATIVE_MEMORY_MHZ[1],
         f"memory offset must be an integer 0–{NATIVE_MEMORY_MHZ[1]} MHz")
    cap_mv, cap_mhz = profile.get("cap_mv"), profile.get("cap_mhz")
    need(finite_number(cap_mv) and 0 < cap_mv <= NATIVE_MAX_LOCK_MV, "cap voltage missing or out of range")
    need(finite_number(cap_mhz) and cap_mhz > 0, "cap frequency missing")
    points = profile.get("points")
    if not isinstance(points, list) or not points:
        problems.append("no curve points")
        points = []
    rows = []
    for row in points:
        fields = isinstance(row, dict) and type(row.get("index")) is int and all(
            finite_number(row.get(key)) for key in ("voltage_mv", "default_mhz", "target_mhz"))
        if not fields or type(row.get("offset_mhz")) is not int:
            problems.append(f"malformed point {row!r:.80}")
            continue
        if not NATIVE_POINT_MHZ[0] <= row["offset_mhz"] <= NATIVE_POINT_MHZ[1]:
            problems.append(f"point {row['index']} offset {row['offset_mhz']} MHz is outside the guarded range")
        if abs(row["target_mhz"] - (row["default_mhz"] + row["offset_mhz"])) > .5:
            problems.append(f"point {row['index']} target is not its stock frequency plus its offset")
        rows.append(row)
    need(len({row["index"] for row in rows}) == len(rows), "duplicate point indices")
    rows.sort(key=lambda row: (row["voltage_mv"], row["index"]))
    need(all(a["target_mhz"] <= b["target_mhz"] + .5 for a, b in zip(rows, rows[1:], strict=False)),
         "curve is not non-decreasing in voltage")
    need(all(b["target_mhz"] - a["target_mhz"] <= MAX_STEP_MHZ + .5 for a, b in zip(rows, rows[1:], strict=False)),
         f"curve rises more than {MAX_STEP_MHZ} MHz between adjacent points (the driver would lift the lower point)")
    if rows and finite_number(cap_mv) and finite_number(cap_mhz):
        need(all(row["target_mhz"] <= cap_mhz + .5 for row in rows), "a point exceeds the cap frequency")
        at_cap = [row for row in rows if row["voltage_mv"] <= cap_mv]
        need(bool(at_cap) and abs(at_cap[-1]["target_mhz"] - cap_mhz) <= .5, "cap point does not match cap_mhz")
    validation = profile.get("validation")
    if not isinstance(validation, list) or not all(isinstance(entry, dict) for entry in validation):
        problems.append("validation history must be a list of records")
        validation = []
    if profile.get("tier") == "daily-candidate":
        last = validation[-1] if validation else {}
        need(last.get("outcome") == "passed", "daily-candidate without a passing validation")
        need(type(last.get("seconds")) is int and last["seconds"] >= DAILY_MIN_SECONDS
             and type(last.get("soak_minutes")) is int and last["soak_minutes"] >= DAILY_MIN_SOAK_MINUTES,
             f"daily-candidate validation shorter than {DAILY_MIN_SECONDS} s per workload and a "
             f"{DAILY_MIN_SOAK_MINUTES} minute soak")
    if problems:
        raise ScanError("Invalid profile: " + "; ".join(problems))
    return profile


def validation_plan(profile, seconds, soak_minutes):
    plan = [f"cuda@{seconds}", f"vulkan@{seconds}", f"mixed@{seconds}"]
    plan += [f"{name}@{length}" for name, length in LOAD_DROP_CYCLE] * LOAD_DROP_CYCLES
    if profile.get("memory_offset_mhz"):
        plan.append(f"vram@{seconds}")
    plan.append(f"mixed@{soak_minutes * 60}")  # heat soak
    return tuple(plan)


def curve_top_reached(profile, record):
    """Whether a light load ran at the highest clock of the curve. If not, the
    load drops never tested the top of the curve. The driver's default plane
    moves with temperature, so the live curve top counts when it is lower."""
    top = max(row["target_mhz"] for row in profile["points"])
    if live := (record.get("readback") or {}).get("configured_curve"):
        top = min(top, max(mhz for _, mhz in live))
    return any(s.get("workload") == "light" and (s.get("clock_mhz") or 0) >= top - 2 * CLOCK_TOLERANCE_MHZ
               for s in record.get("samples") or ())


def profile_authorization(profile):
    offsets = [row["offset_mhz"] for row in profile["points"]] + [0]
    return Authorization(point_min_mhz=min(offsets), point_max_mhz=max(offsets),
                         memory_max_mhz=max(0, profile.get("memory_offset_mhz", 0)))


def validate_profile(session, profile, seconds=180, soak_minutes=20):
    """Apply the whole curve without a lock and run the daily-use plan. A pass
    of the full-length plan grants daily-candidate; any other outcome revokes
    it."""
    check_profile(profile)
    if type(seconds) is not int or not 10 <= seconds <= 3600:
        raise ValueError("Validation workloads must last 10–3600 seconds")
    if type(soak_minutes) is not int or not 1 <= soak_minutes <= 120:
        raise ValueError("The validation heat soak must last 1–120 minutes")
    mode = getattr(session, "mode", "HARDWARE_MEASURED")
    if profile["mode"] != mode:
        raise ScanError(f"A {profile['mode']} profile cannot be validated with {mode} evidence")
    if profile["uuid"].casefold() != session.driver.gpu.casefold():
        raise ScanError("The profile was characterized on a different GPU")
    # Offsets are applied to the driver's temperature-dependent default
    # curve, which moves between readbacks (observed -45/+90 MHz). Require the
    # same point topology; the live configured curve is verified on apply.
    current = {p.index: p for p in session.driver.curve()}
    for row in profile["points"]:
        point = current.get(row["index"])
        if point is None or abs(point.voltage_mv - row["voltage_mv"]) > .1:
            raise ScanError("The driver V/F table differs from the one the profile was built on")
    spec = TrialSpec(
        phase="profile-validate", kind="profile", workloads=validation_plan(profile, seconds, soak_minutes),
        seconds=seconds, memory_mhz=profile.get("memory_offset_mhz", 0),
        points={row["index"]: row["offset_mhz"] for row in profile["points"] if row["offset_mhz"]},
        expect={"max_voltage_mv": profile["cap_mv"],
                "curve": [(row["voltage_mv"], row["target_mhz"]) for row in profile["points"]]},
        campaign=profile.get("campaign"), note=f"profile {profile['name']}",
    )
    record = session.trial(spec)
    entry = {"at": utc_now(), "trial": record["id"], "outcome": record["outcome"], "fault": record["fault"],
             "mode": mode, "seconds": seconds, "soak_minutes": soak_minutes, "plan": list(spec.workloads),
             "curve_top_reached": curve_top_reached(profile, record)}
    profile["validation"].append(entry)
    full_length = seconds >= DAILY_MIN_SECONDS and soak_minutes >= DAILY_MIN_SOAK_MINUTES
    if record["outcome"] == "passed" and full_length and not entry["curve_top_reached"]:
        entry["note"] = ("the light load never reached the top of the curve, so the load drops did not test it: "
                         "not a daily-candidate")
        if profile["tier"] == "daily-candidate":
            profile["tier"] = "extended"
            profile.setdefault("revoked", []).append({"at": utc_now(), "trial": record["id"], "outcome": "passed",
                                                      "fault": entry["note"], "from": "daily-candidate"})
    elif record["outcome"] == "passed" and full_length:
        profile["tier"] = "daily-candidate"
    elif record["outcome"] == "passed":
        entry["note"] = (f"shortened plan: daily-candidate needs >= {DAILY_MIN_SECONDS} s per workload and a "
                         f">= {DAILY_MIN_SOAK_MINUTES} minute soak")
    elif profile["tier"] == "daily-candidate":
        profile["tier"] = "extended"
        profile.setdefault("revoked", []).append({"at": utc_now(), "trial": record["id"], "outcome": record["outcome"],
                                                  "fault": record["fault"], "from": "daily-candidate"})
    return profile, record
