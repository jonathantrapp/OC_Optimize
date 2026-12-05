"""Conservative V/F profiles from hardware characterization, and their tiers.

Tiers (each is stated in every exported profile):

* ``screening``        built from bins that passed short single-workload
                       screening only. Not for regular use.
* ``extended``         every measured bin used by the curve passed the longer
                       multi-workload confirmation at its locked voltage.
* ``daily-candidate``  the complete curve (and memory offset, if any) then
                       passed ``hardware-validate-profile``: unlocked operation
                       across CUDA, Vulkan, mixed, VRAM and load transitions
                       plus a heat soak. Still a *candidate*: games and
                       benchmarks you rely on need their own validation.

Profiles are data files. OC Optimize never applies a profile at startup and
has no persistent-apply command.
"""

import csv
import json
from pathlib import Path

from .hardware import TrialSpec
from .model import ScanError
from .nvoc import NATIVE_POINT_MHZ, Authorization, utc_now

DEFAULT_MARGIN_MHZ = 30


def build_curve(curve, recommendations, cap_mv, margin_mhz, reachable_mv=None):
    """Per-point offsets for a flattened, margin-reduced curve.

    ``recommendations`` are interpolate() rows (offset_mhz None = no data).
    Points without data keep the stock frequency. Frequencies are made
    non-decreasing (running a lower bin's frequency at a higher voltage is at
    least as stable), and every point above ``cap_mv`` is held at the cap
    frequency so the driver never needs a higher voltage. Points above
    ``reachable_mv`` (the measured stock loaded peak plus a margin; not
    reachable at factory voltage boost) are lowered as far as the guarded
    interface allows. A cap that would need more than that on a reachable
    point is infeasible.
    """
    by_index = {row["index"]: row for row in recommendations}
    rows = []
    running = None
    cap_target = None
    for point in sorted(curve, key=lambda p: (p.voltage_mv, p.index)):
        row = by_index.get(point.index)
        if point.voltage_mv <= cap_mv:
            if row and row["offset_mhz"] is not None:
                target = point.default_mhz + row["offset_mhz"] - margin_mhz
                source = row["source"]
            else:
                target = point.default_mhz
                source = "stock (no measurement)"
            target = min(target, point.default_mhz + NATIVE_POINT_MHZ[1])
            running = target if running is None else max(running, target)
            cap_target = running
            rows.append({"index": point.index, "voltage_mv": point.voltage_mv, "default_mhz": point.default_mhz,
                         "target_mhz": running, "source": source})
        else:
            if cap_target is None:
                raise ScanError("No curve point at or below the voltage cap")
            unreachable = reachable_mv is not None and point.voltage_mv > reachable_mv
            target = min(cap_target, point.default_mhz + NATIVE_POINT_MHZ[1])
            if unreachable:
                target = max(target, point.default_mhz + NATIVE_POINT_MHZ[0])
            rows.append({"index": point.index, "voltage_mv": point.voltage_mv, "default_mhz": point.default_mhz,
                         "target_mhz": target,
                         "source": "above stock peak, lowered" if unreachable else "flattened above cap"})
    for row in rows:
        offset = round(row["target_mhz"] - row["default_mhz"])
        if not NATIVE_POINT_MHZ[0] <= offset <= NATIVE_POINT_MHZ[1]:
            raise ScanError(f"Cap {cap_mv} mV is infeasible: point {row['index']} ({row['voltage_mv']} mV) would "
                            f"need {offset} MHz, outside the guarded range")
        row["offset_mhz"] = offset
        row["target_mhz"] = row["default_mhz"] + offset
    return rows


def candidate_profiles(curve, results, recommendations, records, uuid, campaign, margin_mhz=DEFAULT_MARGIN_MHZ,
                       memory=None, reachable_mv=None, skipped=None):
    """One profile per confirmed bin used as the voltage cap, scored with
    measured confirmation power and clocks; roles picked from those."""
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
            rows = build_curve(curve, recommendations, result.voltage_mv, margin_mhz, reachable_mv)
        except ScanError as exc:
            if skipped is not None:
                skipped.append({"cap_mv": result.voltage_mv, "reason": str(exc)})
            continue
        cap = next(row for row in rows if row["index"] == result.index)
        mean_w = sum(power) / len(power) if power else None
        memory_offset = (memory or {}).get("heat_soaked_mhz")
        profiles.append({
            "name": f"cap-{result.voltage_mv:g}mV", "tier": "extended", "uuid": uuid, "campaign": campaign,
            "created": utc_now(), "cap_mv": result.voltage_mv, "cap_mhz": cap["target_mhz"],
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


def write_profile(profile, out):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    stem = out / profile["name"]
    stem.with_suffix(".json").write_text(json.dumps(profile, indent=2) + "\n", encoding="utf-8")
    # NVOC curve CSV (voltage µV, frequency kHz, delta kHz, default kHz) for
    # inspection or manual use with stock NVOC. Never applied by OC Optimize.
    with stem.with_suffix(".nvoc.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["voltage", "frequency", "delta", "default_frequency"])
        for row in profile["points"]:
            writer.writerow([round(row["voltage_mv"] * 1000), round(row["target_mhz"] * 1000),
                             row["offset_mhz"] * 1000, round(row["default_mhz"] * 1000)])
    return stem.with_suffix(".json")


def validation_plan(profile, seconds, soak_minutes):
    plan = [f"cuda@{seconds}", f"vulkan@{seconds}", f"mixed@{seconds}"]
    plan += ["mixed@10", "idle@5"] * 6  # load transitions
    if profile.get("memory_offset_mhz"):
        plan.append(f"vram@{seconds}")
    plan.append(f"mixed@{soak_minutes * 60}")  # heat soak
    return tuple(plan)


def profile_authorization(profile):
    offsets = [row["offset_mhz"] for row in profile["points"]] + [0]
    return Authorization(point_min_mhz=min(offsets), point_max_mhz=max(offsets),
                         memory_max_mhz=max(0, profile.get("memory_offset_mhz", 0)))


def validate_profile(session, profile, seconds=180, soak_minutes=20):
    """Apply the whole curve without a lock and run the daily-use plan."""
    if profile["uuid"].casefold() != session.driver.gpu.casefold():
        raise ScanError("The profile was characterized on a different GPU")
    current = {p.index: p for p in session.driver.curve()}
    for row in profile["points"]:
        point = current.get(row["index"])
        if point is None or abs(point.default_mhz - row["default_mhz"]) > .5 or abs(point.voltage_mv - row["voltage_mv"]) > .1:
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
             "plan": list(spec.workloads)}
    profile["validation"].append(entry)
    if record["outcome"] == "passed":
        profile["tier"] = "daily-candidate"
    return profile, record
