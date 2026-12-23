"""Capability-based compatibility assessment of read-only diagnostic exports.

    oc-optimize compat-report diagnostics-1.json [diagnostics-2.json ...] [--json report.json]

``devices.classify`` answers "is this the exact validated board?". This
module answers the questions the validation program asks of *any* NVIDIA
card, one capability domain at a time, from the sanitized diagnostic export
(``diagnostic-export``):

* ``vf_topology``      the graphics V/F table: present, ordered, plausible
                       voltages, frequency steps on the architecture's grid;
* ``nvapi_controls``   the controls a campaign uses are readable and at stock
                       (P0 core/memory offsets, voltage boost) and the native
                       interface checked out;
* ``memory_domains``   memory type, vendor and size identified; memory clock
                       reported;
* ``effective_clock``  effective *and* target graphics clocks reported in
                       every sample, with a plausible ratio (OC Optimize judges
                       stability on the effective clock);
* ``sensors``          core temperature, board power, enforced limit and
                       voltage in every sample; hotspot noted when present;
* ``board_constraints`` an enforced power limit that is positive and steady,
                       draw below it at idle, and no tuning tool interfering.

Each check is ``pass``, ``fail`` or ``missing``; a domain takes its worst
check. ``candidate_ready`` (Stage R exit in docs/validation-program.md)
needs every domain to pass on at least two HARDWARE_READBACK exports of the
same identity from different boots.

THIS MODULE NEVER ENABLES WRITES. Its output carries ``writes_enabled:
False`` unconditionally, it does not touch ``devices.TARGETS``, and an
EMULATED (synthetic) export is assessed for diagnostics but never counts as
evidence: ``counts_as_evidence`` is False and it is excluded from Stage R.
Enabling writes for a target remains a reviewed code change backed by the
supervised stages S1-S3.
"""

import json
from pathlib import Path

from .devices import ARCHITECTURES

PASS, FAIL, MISSING = "pass", "fail", "missing"
RANK = {PASS: 0, MISSING: 1, FAIL: 2}
DOMAINS = ("vf_topology", "nvapi_controls", "memory_domains", "effective_clock", "sensors", "board_constraints")
HARDWARE = "HARDWARE_READBACK"
# Plausible span of a driver's graphics table. The validated RTX 3070 FE reports
# 450-1237.5 mV (127 points); 1100 mV is the lock/telemetry ceiling, not the table end.
TABLE_RANGE_MV = (300.0, 1300.0)
CEILING_MV = 1100.0


def _check(name, status, detail):
    return {"check": name, "status": status, "detail": detail}


def _samples(export):
    samples = ((export.get("telemetry") or {}).get("samples")) or []
    return [s for s in samples if isinstance(s, dict)]


def _present_in_all(samples, key):
    if not samples:
        return MISSING
    return PASS if all(isinstance(s.get(key), (int, float)) for s in samples) else MISSING


def vf_topology(export):
    curve = [p for p in export.get("vf_curve") or [] if isinstance(p, dict)]
    support = export.get("support") or {}
    step = support.get("core_step_mhz")
    out = []
    if len(curve) < 8:
        out.append(_check("table present", MISSING if not curve else FAIL, f"{len(curve)} points"))
        return out
    out.append(_check("table present", PASS, f"{len(curve)} points"))
    ordered = sorted(curve, key=lambda p: (p.get("voltage_mv", 0), p.get("index", 0)))
    volts = [p.get("voltage_mv") for p in ordered]
    freqs = [p.get("default_mhz", p.get("frequency_mhz")) for p in ordered]
    if not all(isinstance(v, (int, float)) for v in volts + freqs):
        out.append(_check("values numeric", FAIL, "non-numeric voltage or frequency"))
        return out
    low, high = TABLE_RANGE_MV
    out.append(_check("voltage range", PASS if low <= volts[0] and volts[-1] <= high else FAIL,
                      f"{volts[0]:g}-{volts[-1]:g} mV (plausible table span {low:g}-{high:g})"))
    usable = sum(1 for v in volts if v <= CEILING_MV)
    out.append(_check(f"points at or below the {CEILING_MV:g} mV ceiling", PASS if usable >= 8 else FAIL,
                      f"{usable} points"))
    rises = all(b >= a for a, b in zip(freqs, freqs[1:]))
    out.append(_check("frequency non-decreasing with voltage", PASS if rises else FAIL,
                      "monotone" if rises else "frequency falls as voltage rises"))
    if type(step) is int and step > 0:
        deltas = [round(b - a, 3) for a, b in zip(freqs, freqs[1:]) if b != a]
        off_grid = [d for d in deltas if abs(d / step - round(d / step)) > .02]
        out.append(_check("bin step on the architecture grid", PASS if not off_grid else FAIL,
                          f"{step} MHz grid; {len(off_grid)} of {len(deltas)} steps off-grid"))
    else:
        out.append(_check("bin step on the architecture grid", MISSING, "architecture step unknown"))
    if len(set(volts)) != len(volts):   # informational: campaigns use the lowest index per voltage
        out.append(_check("distinct voltages", PASS, "repeated voltages (lowest index is used)"))
    return out


def nvapi_controls(export):
    offsets = export.get("offsets") or {}
    native = export.get("native") or {}
    out = []
    p0 = offsets.get("p0_offsets_mhz")
    if not isinstance(p0, dict) or "error" in p0:
        out.append(_check("P0 offsets readable", MISSING, "not read" if p0 is None else "read failed"))
    else:
        at_stock = all(not v for v in p0.values() if isinstance(v, (int, float)))
        out.append(_check("P0 offsets readable", PASS, "read"))
        out.append(_check("P0 offsets at stock", PASS if at_stock else FAIL,
                          "core and memory 0" if at_stock else "an offset is applied (reset other tools)"))
    boost = offsets.get("voltage_boost")
    if boost is None or (isinstance(boost, dict) and "error" in boost):
        out.append(_check("voltage boost readable", MISSING, "not read"))
    else:
        value = (boost.get("voltage_boost_percent", boost.get("percent", boost.get("value")))
                 if isinstance(boost, dict) else boost)
        out.append(_check("voltage boost readable", PASS, "read"))
        if isinstance(value, (int, float)):
            out.append(_check("voltage boost at stock", PASS if value == 0 else FAIL, f"{value}"))
    if native.get("emulated"):
        out.append(_check("native interface", MISSING, "emulated export: no native check"))
    else:
        ok = native.get("manifest_ok") is True and native.get("interface_ok") is True
        out.append(_check("native interface", PASS if ok else (MISSING if not native else FAIL),
                          "manifest and interface verified" if ok else "doctor did not verify the bundle"))
    return out


def memory_domains(export):
    identity = (export.get("gpu") or {}).get("identity") or {}
    samples = _samples(export)
    size = identity.get("physical_frame_buffer")
    return [
        _check("memory type and vendor", PASS if identity.get("ram_type") and identity.get("ram_maker") else MISSING,
               f"{identity.get('ram_maker') or '?'} {identity.get('ram_type') or '?'}"),
        _check("memory size", PASS if type(size) is int and size > 0 else MISSING,
               f"{size // 1024} MiB" if type(size) is int and size > 0 else "unknown"),
        _check("memory clock reported", _present_in_all(samples, "memory_clock_mhz"), "every sample"),
    ]


def effective_clock(export):
    samples = _samples(export)
    out = [_check("effective clock reported", _present_in_all(samples, "clock_mhz"), "every sample"),
           _check("target clock reported", _present_in_all(samples, "target_clock_mhz"), "every sample")]
    pairs = [(s["clock_mhz"], s["target_clock_mhz"]) for s in samples
             if isinstance(s.get("clock_mhz"), (int, float)) and isinstance(s.get("target_clock_mhz"), (int, float))
             and s["target_clock_mhz"] > 0]
    if pairs:
        worst = max(c / t for c, t in pairs)
        out.append(_check("effective <= target", PASS if worst <= 1.05 else FAIL,
                          f"max effective/target {worst:.3f}"))
    return out


def sensors(export):
    samples = _samples(export)
    out = []
    for key, label, low, high in (("core_c", "core temperature", 5, 110), ("power_draw_w", "board power", 0, 1000),
                                  ("power_limit_w", "enforced power limit", 1, 1000), ("voltage_mv", "core voltage", 0, 1300)):
        present = _present_in_all(samples, key)
        if present != PASS:
            out.append(_check(label, MISSING, "absent from some samples"))
            continue
        values = [s[key] for s in samples]
        plausible = all(low <= v <= high for v in values)
        out.append(_check(label, PASS if plausible else FAIL, f"{min(values):g}-{max(values):g}"))
    hotspot = _present_in_all(samples, "hotspot_c")
    out.append(_check("hotspot temperature", PASS, "reported" if hotspot == PASS
                      else "not reported (noted; the hotspot stop cannot be enforced on this card)"))
    if len(samples) < 10:
        out.append(_check("sample count", MISSING, f"{len(samples)} samples (10 needed)"))
    return out


def board_constraints(export):
    samples = _samples(export)
    limits = [s.get("power_limit_w") for s in samples if isinstance(s.get("power_limit_w"), (int, float))]
    draws = [s.get("power_draw_w") for s in samples if isinstance(s.get("power_draw_w"), (int, float))]
    out = []
    if not limits:
        out.append(_check("enforced power limit", MISSING, "not reported"))
    else:
        steady = max(limits) - min(limits) <= .5
        out.append(_check("enforced power limit", PASS if min(limits) > 0 and steady else FAIL,
                          f"{min(limits):g}-{max(limits):g} W"))
        if draws:
            out.append(_check("idle draw below the limit", PASS if max(draws) < min(limits) else FAIL,
                              f"max {max(draws):g} W"))
    latched = (export.get("safety") or {}).get("emergency_stop_latched")
    out.append(_check("no emergency stop latched", PASS if latched is False else (FAIL if latched else MISSING),
                      "clear" if latched is False else "latched or unknown"))
    return out


CHECKS = {"vf_topology": vf_topology, "nvapi_controls": nvapi_controls, "memory_domains": memory_domains,
          "effective_clock": effective_clock, "sensors": sensors, "board_constraints": board_constraints}


def identity_key(export):
    gpu = export.get("gpu") or {}
    identity = gpu.get("identity") or {}
    pci = gpu.get("pci") or {}
    return (str(gpu.get("ref")), identity.get("name"), json.dumps(identity.get("arch"), sort_keys=True),
            pci.get("device_id"), pci.get("subsystem_id"), identity.get("ram_maker"), identity.get("ram_type"),
            identity.get("physical_frame_buffer"), identity.get("driver_version"), identity.get("bios_version"))


def assess(export):
    """Assessment of one export. Never enables writes."""
    if not isinstance(export, dict) or export.get("schema") != "oc-optimize-diagnostics/1":
        raise ValueError("not an OC Optimize diagnostic export (schema oc-optimize-diagnostics/1)")
    domains = {}
    for name in DOMAINS:
        checks = CHECKS[name](export)
        status = max((c["status"] for c in checks), key=RANK.get, default=MISSING)
        domains[name] = {"status": status, "checks": checks}
    support = export.get("support") or {}
    hardware = export.get("mode") == HARDWARE
    chip = support.get("chip")
    arch = ARCHITECTURES.get((chip or "")[:2])
    return {
        "schema": "oc-optimize-compat/1",
        "gpu_ref": (export.get("gpu") or {}).get("ref"),
        "name": ((export.get("gpu") or {}).get("identity") or {}).get("name"),
        "chip": chip,
        "architecture": support.get("architecture") or (arch.name if arch else None),
        "driver": ((export.get("gpu") or {}).get("identity") or {}).get("driver_version"),
        "support_level": support.get("level"),
        "mode": export.get("mode"),
        "boot_ref": (export.get("system") or {}).get("boot_ref"),
        "captured_at": export.get("captured_at"),
        "counts_as_evidence": hardware,
        "evidence_note": None if hardware else "EMULATED/synthetic export: assessed for diagnostics only; "
                                               "never counts toward a target",
        "domains": domains,
        "all_domains_pass": all(d["status"] == PASS for d in domains.values()),
        "writes_enabled": False,
    }


def stage_r(reports):
    """Group assessments by exact identity; a group is a Stage R candidate
    when at least two hardware exports from different boots pass every
    domain. Synthetic exports are listed but never counted."""
    groups = {}
    for report, key in reports:
        groups.setdefault(key, []).append(report)
    out = []
    for key, members in groups.items():
        counted = [r for r in members if r["counts_as_evidence"] and r["all_domains_pass"]]
        boots = {r["boot_ref"] for r in counted if r["boot_ref"]}
        blockers = []
        if len(counted) < 2:
            blockers.append(f"{len(counted)} passing hardware export(s); 2 needed")
        if len(boots) < 2:
            blockers.append(f"{len(boots)} distinct boot(s) among passing hardware exports; 2 needed")
        failing = sorted({d for r in members if r["counts_as_evidence"] for d, v in r["domains"].items()
                          if v["status"] != PASS})
        if failing:
            blockers.append("domains not passing in some export: " + ", ".join(failing))
        out.append({"name": members[0]["name"], "chip": members[0]["chip"], "driver": members[0]["driver"],
                    "exports": len(members), "hardware_exports": sum(r["counts_as_evidence"] for r in members),
                    "synthetic_exports_ignored": sum(not r["counts_as_evidence"] for r in members),
                    "candidate_ready": not blockers, "blockers": blockers, "writes_enabled": False})
    return out


def render(reports, groups):
    lines = []
    for report in reports:
        lines.append(f"{report['name']} ({report['chip']}, driver {report['driver']}) - {report['mode']}"
                     + ("" if report["counts_as_evidence"] else "  [SYNTHETIC: not evidence]"))
        for name, domain in report["domains"].items():
            lines.append(f"  {name:18} {domain['status'].upper():8}")
            for check in domain["checks"]:
                if check["status"] != PASS:
                    lines.append(f"      {check['status']:7} {check['check']}: {check['detail']}")
    lines.append("")
    for group in groups:
        state = "candidate for supervised stage S1" if group["candidate_ready"] else "not yet a candidate"
        lines.append(f"Stage R: {group['name']} driver {group['driver']}: {state}")
        lines.extend(f"  - {b}" for b in group["blockers"])
    lines.append("Writes stay disabled: only a reviewed validated target (stages S1-S3) can enable them.")
    return "\n".join(lines)


def command(args):
    """CLI handler: ``compat-report``."""
    pairs = []
    for path in args.exports:
        export = json.loads(Path(path).read_text(encoding="utf-8"))
        pairs.append((assess(export), identity_key(export)))
    reports = [r for r, _ in pairs]
    groups = stage_r(pairs)
    print(render(reports, groups))
    if args.json:
        Path(args.json).write_text(json.dumps({"exports": reports, "stage_r": groups}, indent=2) + "\n",
                                   encoding="utf-8")


__all__ = ["DOMAINS", "assess", "command", "identity_key", "render", "stage_r"]
