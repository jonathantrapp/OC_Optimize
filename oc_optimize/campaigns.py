"""Command handlers for supervised hardware campaigns."""

import hashlib
import json
import time
import uuid
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

from .budget import estimate
from .gate import GATE_AUTHORIZATION, check_gate, run_gate
from .hardware import EXPECTED_DRIVER, HardwareSession, TrialSpec, final_rollback, journal, recover, verify_stock
from .hwwatchdog import HardwareWatchdog
from .model import ScanError
from .native import resolve_tools
from .nvoc import NATIVE_MAX_LOCK_MV, Authorization, Nvoc, require_windows, utc_file, utc_now
from .privilege import require_write_privilege
from .profiles import (
    candidate_profiles,
    check_margin,
    check_profile,
    profile_authorization,
    validate_profile,
    write_profile,
)
from .safety import ControlFailure, EmergencyStop, Envelope
from .vf import VfConfig, characterize, eligible_points, interpolate, select_bins
from .memtest import sha256 as memtest_sha256
from .vram import VramConfig, afterburner_mapping, characterize_memory, screen_workloads, soak_workloads

RESULTS = """CREATE TABLE IF NOT EXISTS hardware_result (
    id INTEGER PRIMARY KEY, campaign TEXT NOT NULL, kind TEXT NOT NULL, created TEXT NOT NULL, payload TEXT NOT NULL
)"""


def envelope_from(args):
    return Envelope(board_w=args.board_w, core_c=args.core_c, hotspot_c=args.hotspot_c,
                    max_voltage_mv=args.max_voltage_mv)


def save_result(db, campaign, kind, payload, provenance=None):
    """Store a result. ``provenance`` (GPU, driver, mode, calibration,
    campaign) is embedded so later lookups can be scoped to it."""
    if provenance is not None:
        payload["provenance"] = provenance
    with db:
        db.execute(RESULTS)
        db.execute("INSERT INTO hardware_result (campaign, kind, created, payload) VALUES (?,?,?,?)",
                   (campaign, kind, utc_now(), json.dumps(payload, allow_nan=False)))


def latest_result(db, kind, **scope):
    """Newest result of ``kind`` whose provenance matches every ``scope``
    item. Results without provenance (or from another GPU, driver,
    calibration or evidence mode) are never used."""
    with db:
        db.execute(RESULTS)
    for (text,) in db.execute("SELECT payload FROM hardware_result WHERE kind=? ORDER BY id DESC", (kind,)):
        payload = json.loads(text)
        provenance = payload.get("provenance") or {}
        if all(provenance.get(key) == value for key, value in scope.items()):
            return payload
    return None


def config_sha(config):
    return hashlib.sha256(json.dumps(config, sort_keys=True, allow_nan=False).encode()).hexdigest()


def register_campaign(db, campaign, config, resume):
    """Persist a campaign's configuration once (immutable) or, on resume,
    require the stored configuration to match exactly. Returns its SHA-256."""
    sha = config_sha(config)
    row = db.execute("SELECT config FROM hardware_campaign WHERE id=?", (campaign,)).fetchone()
    if resume:
        if row is None:
            raise ScanError(f"Unknown campaign {campaign}: no stored configuration to resume (it may predate "
                            "0.1.0-alpha.2). Start a new campaign.")
        stored = json.loads(row[0])
        if stored.get("sha256") != sha:
            old = stored.get("config") or {}
            config = json.loads(json.dumps(config))  # tuples become lists, as stored
            keys = sorted(key for key in {*old, *config} if old.get(key) != config.get(key))
            inner = sorted(key for key in {*(old.get("config") or {}), *(config.get("config") or {})}
                           if (old.get("config") or {}).get(key) != (config.get("config") or {}).get(key))
            raise ScanError(f"Campaign {campaign} was started with a different configuration (differs in "
                            f"{', '.join(keys + inner)}). Resume with the original settings or start a new campaign.")
        return sha
    if row is not None:
        raise ScanError(f"Campaign {campaign} already exists")
    with db:
        db.execute("INSERT INTO hardware_campaign (id, config) VALUES (?,?)",
                   (campaign, json.dumps({"sha256": sha, "created": utc_now(), "config": config}, allow_nan=False)))
    return sha


@contextmanager
def supervised_session(args, authorization, *, gate_required=True, references=("cuda",), stock_only=False):
    # ``_prefix``/``_events``/``_platform_ok`` exist only for the emulator test
    # harness; argparse never sets them.
    prefix, events = getattr(args, "_prefix", ()), getattr(args, "_events", None)
    if not getattr(args, "_platform_ok", False):
        require_windows()
    if not stock_only and not args.supervised:
        raise ValueError("Confirm physical supervision with --supervised")
    # Before any workload: a physical write session without administrator
    # rights cannot write, and its watchdog could not restore stock.
    require_write_privilege(args, writes=not stock_only)
    nvoc_path, stressor_path = resolve_tools(args.nvoc, args.stressor)
    if stressor_path is None:
        raise ScanError("The CUDA stressor was not found")
    driver = Nvoc(nvoc_path, args.gpu, supervised=not stock_only, authorization=authorization, prefix=prefix)
    driver.arbiter.database = str(Path(args.db).resolve())
    envelope = envelope_from(args)
    memtest_program = None
    if getattr(args, "memtest_vulkan", None):
        path = Path(args.memtest_vulkan).resolve()
        if not path.is_file():
            raise ScanError(f"memtest_vulkan not found: {path}")
        memtest_program = (getattr(args, "_memtest_prefix", ()), path, memtest_sha256(path))
    # One controller per GPU across every database, held for the whole command.
    with driver.arbiter.session(), journal(args.db) as db:
        if latch := driver.arbiter.latched():
            raise EmergencyStop(f"Emergency stop is latched ({latch.get('reason')}). Run hardware-recover first.")
        gate = check_gate(db, driver, stressor_path, args.driver, envelope) if gate_required else None
        dog = None
        try:
            session = HardwareSession(db, driver, stressor_path, envelope=envelope, events=events,
                                      driver_version=args.driver, stressor_prefix=prefix,
                                      sleep=getattr(args, "_sleep", time.sleep), memtest_program=memtest_program)
            session.time_scale = float(getattr(args, "_time_scale", 1.0))
            if not getattr(args, "_no_watchdog", False):
                idle = driver.status()
                dog = HardwareWatchdog(driver, args.db, envelope, idle["power_limit_w"],
                                       require_hotspot=True)
                session.watchdog = dog
            if references:
                session.establish(reference_workloads=references, seconds=20)
            yield session, gate, stressor_path
        finally:
            try:
                if dog is not None:
                    dog.close()
            finally:
                if stock_only:
                    verify_stock(driver, session.baseline, envelope)
                    problem = None
                else:
                    problem = final_rollback(db, driver, envelope)
                import sys
                if problem:
                    original = sys.exc_info()[1]
                    raise ControlFailure(f"{problem}. Earlier failure: {original}. "
                                         "Emergency stop latched: run hardware-recover.") from original
                # A watchdog trip during the last trial latches the emergency
                # stop with no later write or guard to notice it. Stock is
                # verified above, but the command did not succeed.
                if sys.exc_info()[1] is None and (latch := driver.arbiter.latched()):
                    raise EmergencyStop(f"Emergency stop latched during this command ({latch.get('reason')}). "
                                        "Stock was verified; run hardware-recover before the next command.")


def stock_test(args):
    if not 10 <= args.seconds <= 300 or not 1 <= len(args.workloads) <= 4:
        raise ValueError("Use 1–4 stock workloads of 10–300 seconds each")
    evidence = {"started": utc_now(), "passed": False, "database": str(Path(args.db).resolve()),
                "gpu": args.gpu, "workloads": list(args.workloads), "trials": []}
    try:
        with supervised_session(args, Authorization(), gate_required=False, references=(), stock_only=True) as (session, _, _):
            session.establish(reference_workloads=())
            if session.baseline.factory_limit_w != 220 or session.baseline.idle.get("hotspot_c") is None:
                raise ControlFailure("Stock testing requires the 220 W factory limit and hotspot telemetry")
            for name in args.workloads:
                trial = session.trial(TrialSpec("reference", "reference", (name,), args.seconds))
                evidence["trials"].append(trial)
                if trial["outcome"] != "passed":
                    raise ControlFailure(f"Stock {name} failed: {trial['fault']}")
                if name == "vram" and not trial["operating"][name].get("p0_memory_mhz"):
                    raise ControlFailure("Stock VRAM reference lacks loaded P0 memory clock evidence")
        evidence["passed"] = True
    except BaseException as exc:
        evidence["fault"] = str(exc) or type(exc).__name__
        raise
    finally:
        evidence["finished"] = utc_now()
        utc_file(args.out, evidence)
    print(f"Stock references passed. Evidence in {Path(args.out).resolve()}")


def integration_test(args):
    def factory(**kwargs):
        driver = session.driver
        idle = driver.status()
        return HardwareWatchdog(driver, args.db, session.envelope, idle["power_limit_w"], **kwargs)

    with supervised_session(args, GATE_AUTHORIZATION, gate_required=False, references=()) as (session, _, stressor):
        gate = run_gate(session, stressor, args.driver, factory, out=args.out)
    print(f"Integration test {'PASSED' if gate['passed'] else 'FAILED'}; evidence in {Path(args.out).resolve()}")


def vf_scan(args):
    check_margin(args.margin_mhz)
    probe = Authorization(point_min_mhz=args.offset_min_mhz, point_max_mhz=args.offset_max_mhz,
                          max_lock_mv=NATIVE_MAX_LOCK_MV)
    with supervised_session(args, probe) as (session, gate, _):
        stock_peak = gate.get("stock_peak_voltage_mv")
        if stock_peak is None and args.max_mv_scan is None:
            raise ScanError("Pass --max-mv: no stock loaded voltage was recorded by the integration test")
        # Never lock above what the card reached by itself at stock under load.
        ceiling = min(args.max_voltage_mv, stock_peak or args.max_voltage_mv)
        max_mv = ceiling if args.max_mv_scan is None else args.max_mv_scan
        if max_mv > ceiling:
            raise ScanError(f"--max-mv {max_mv} exceeds the measured stock loaded peak {stock_peak} mV")
        config = VfConfig(
            min_mv=args.min_mv, max_mv=max_mv, voltage_points=args.voltage_points,
            voltages=tuple(args.voltages or ()), offset_min_mhz=args.offset_min_mhz,
            offset_max_mhz=args.offset_max_mhz, screen_seconds=args.screen_seconds,
            confirm_seconds=args.confirm_seconds, max_trials=args.max_trials,
        )
        session.driver.authorization = Authorization(
            point_min_mhz=args.offset_min_mhz, point_max_mhz=args.offset_max_mhz, max_lock_mv=int(config.max_mv))
        curve = session.driver.curve()
        points = eligible_points(curve, config.min_mv, config.max_mv)
        bins = select_bins(points, config.voltage_points, config.voltages)
        campaign = args.resume or uuid.uuid4().hex
        authorization = session.driver.authorization
        sha = register_campaign(session.db, campaign, {
            "kind": "vf", "gpu": session.driver.gpu.casefold(), "driver_version": args.driver, "mode": session.mode,
            "binding": gate["binding"], "authorization": asdict(authorization), "margin_mhz": args.margin_mhz,
            "bins": [p.index for p in bins], "config": config.__dict__ | {"voltages": list(config.voltages)},
        }, resume=bool(args.resume))
        session.campaign_sha = sha
        completed = replay(session.db, campaign, ("vf-screen", "vf-confirm"),
                           lambda r: (r["phase"], r["knobs"]["lock_point"], next(iter(
                               [int(v) for v in r["knobs"]["points"].values()] or [0]))),
                           gpu=session.driver.gpu, sha=sha, check=vf_replay_check(config, bins, authorization))
        print(f"{session.mode} V/F campaign {campaign}: {len(bins)} of {len(points)} driver points between "
              f"{config.min_mv} and {config.max_mv} mV", flush=True)
        results = characterize(session, bins, config, campaign, completed)
        recommendations = interpolate(points, results)
        records = campaign_records(session.db, campaign)
        skipped = []
        provenance = {"gpu": session.driver.gpu.casefold(), "driver_version": args.driver, "mode": session.mode,
                      "campaign": campaign, "campaign_sha": sha}
        memory = latest_result(session.db, "vram", gpu=provenance["gpu"], driver_version=args.driver,
                               mode=session.mode, calibration=gate.get("memory_calibration"))
        profiles = candidate_profiles(curve, results, recommendations, records, session.driver.gpu, campaign,
                                      margin_mhz=args.margin_mhz, memory=memory, skipped=skipped, mode=session.mode)
        payload = {
            "mode": session.mode, "campaign": campaign, "created": utc_now(),
            "config": config.__dict__ | {"voltages": list(config.voltages)},
            "driver_curve": [p.__dict__ for p in curve], "eligible_points": len(points),
            "bins": [r.as_dict() for r in results], "recommendations": recommendations,
            "profiles": profiles, "skipped_caps": skipped, "stock_peak_voltage_mv": stock_peak,
            "margin_mhz": args.margin_mhz,
            "memory_source": (memory or {}).get("provenance"),
        }
        save_result(session.db, campaign, "vf", payload, provenance)
    for profile in profiles:
        write_profile(profile, Path(args.out).parent / "profiles")
    utc_file(args.out, payload)
    print(f"V/F characterization saved to {Path(args.out).resolve()}")


def vram_scan(args):
    config = VramConfig(max_mhz=args.memory_max_mhz, min_mhz=args.memory_min_mhz, step_mhz=args.memory_step_mhz,
                        screen_seconds=args.screen_seconds, soak_minutes=args.soak_minutes,
                        regression=args.regression_pct / 100, margin_mhz=args.margin_mhz, max_trials=args.max_trials,
                        memtest=bool(getattr(args, "memtest_vulkan", None)))
    authorization = Authorization(memory_min_mhz=0, memory_max_mhz=config.max_mhz,
                                  max_lock_mv=config.memtest_lock_mv if config.memtest else 0)
    references = ("cuda", "vram")
    if not config.memtest:
        print("No --memtest-vulkan: the VRAM scan checks integrity only, without a bandwidth regression check")
    with supervised_session(args, authorization, references=references) as (session, gate, _):
        campaign = args.resume or uuid.uuid4().hex
        calibration = gate["memory_calibration"]
        sha = register_campaign(session.db, campaign, {
            "kind": "vram", "gpu": session.driver.gpu.casefold(), "driver_version": args.driver, "mode": session.mode,
            "binding": gate["binding"], "calibration": calibration, "authorization": asdict(authorization),
            "config": asdict(config), "memtest_sha256": session.memtest[2] if session.memtest else None,
        }, resume=bool(args.resume))
        session.campaign_sha = sha
        completed = replay(session.db, campaign, ("vram-bandwidth", "vram-screen", "vram-soak"),
                           lambda r: (r["phase"], r["knobs"]["memory_mhz"]), gpu=session.driver.gpu, sha=sha,
                           check=vram_replay_check(config, authorization))
        result = characterize_memory(session, config, campaign, calibration, completed)
        result["mode"] = session.mode
        result["afterburner"] = latest_result(session.db, "memory-units", gpu=session.driver.gpu.casefold(),
                                              mode=session.mode)
        save_result(session.db, campaign, "vram", result, {
            "gpu": session.driver.gpu.casefold(), "driver_version": args.driver, "mode": session.mode,
            "calibration": calibration, "campaign": campaign, "campaign_sha": sha})
    utc_file(args.out, result)
    print(f"VRAM characterization saved to {Path(args.out).resolve()}")


def validate(args):
    try:
        profile = json.loads(Path(args.profile).read_text(encoding="utf-8"))
    except ValueError as exc:
        raise ScanError(f"Not an OC Optimize profile: {exc}") from exc
    check_profile(profile)
    with supervised_session(args, profile_authorization(profile), references=("cuda",)) as (session, _, _):
        profile, record = validate_profile(session, profile, args.seconds, args.soak_minutes)
        save_result(session.db, profile["campaign"], "profile-validation",
                    {"profile": profile, "trial": record["id"], "outcome": record["outcome"], "mode": session.mode},
                    {"gpu": session.driver.gpu.casefold(), "driver_version": args.driver, "mode": session.mode,
                     "campaign": profile["campaign"]})
    write_profile(profile, Path(args.profile).parent)
    print(f"Profile {profile['name']}: {record['outcome']} -> tier {profile['tier']}")


def single_trial(args):
    knob = {"core": "core_mhz", "memory": "memory_mhz"}[args.domain]
    low, high = (min(0, args.offset_mhz), max(0, args.offset_mhz))
    authorization = Authorization(**({"core_min_mhz": low, "core_max_mhz": high} if args.domain == "core"
                                     else {"memory_min_mhz": low, "memory_max_mhz": high}))
    with supervised_session(args, authorization) as (session, _, _):
        record = session.trial(TrialSpec("trial", "pstate", tuple(args.workloads), args.seconds,
                                         **{knob: args.offset_mhz}))
    utc_file(args.out, record)
    print(f"{record['mode']} trial {record['outcome']}: {record['fault'] or 'no fault'}")


def _platform(args):
    if not getattr(args, "_platform_ok", False):
        require_windows()


def recover_command(args):
    _platform(args)
    if not args.supervised:
        raise ValueError("Confirm physical supervision with --supervised")
    require_write_privilege(args)  # recovery writes stock values
    nvoc_path, _ = resolve_tools(args.nvoc, args.stressor or args.nvoc)
    # Recovery may only write zeros; the authorization stays read-only.
    driver = Nvoc(nvoc_path, args.gpu, supervised=True, prefix=getattr(args, "_prefix", ()))
    driver.arbiter.database = str(Path(args.db).resolve())
    with driver.arbiter.session(), journal(args.db) as db:
        record = recover(db, driver, args.driver)
    utc_file(args.out, record)
    print("Stock state verified. " + ("The interrupted candidate was discarded. " if record.get("id") else "")
          + ("The emergency stop was cleared." if record.get("estop") or not record.get("id") else ""))


def memory_units(args):
    """Read-only Afterburner unit check: the operator applies a known memory
    offset in Afterburner, then this reads the NVAPI P0 delta it produced."""
    _platform(args)
    nvoc_path, _ = resolve_tools(args.nvoc, args.stressor or args.nvoc)
    driver = Nvoc(nvoc_path, args.gpu)
    delta = driver.offsets()["memory"]
    table = driver.memory_deltas()
    # Measured on 617.42: Afterburner leaves the P0 P-state delta at 0 and
    # programs the memory-domain V/F table (P0 point = highest index).
    source = "P0 P-state delta"
    if delta == 0 and table:
        delta, source = table[max(table)], "memory-domain V/F table, P0 point"
    ratio = afterburner_mapping(delta, args.afterburner_offset)
    payload = {"at": utc_now(), "afterburner_offset_mhz": args.afterburner_offset, "nvapi_p0_delta_mhz": delta,
               "nvapi_per_afterburner": ratio, "source": source, "memory_table_deltas": table}
    mode = "EMULATED" if driver.emulated else "HARDWARE_MEASURED"
    with journal(args.db) as db:
        save_result(db, "units", "memory-units", payload, {"gpu": driver.gpu.casefold(), "mode": mode})
    print(json.dumps(payload, indent=2))
    print("Now reset the Afterburner offset to 0 and close Afterburner before any OC Optimize trial.")


def replay(db, campaign, phases, key, *, gpu, sha, check=None):
    """Finished trials of a resumed campaign, keyed for replay. Every trial
    carrying the campaign id must come from this GPU and this exact stored
    configuration, and pass ``check`` (settings, workloads, durations,
    authorization); otherwise the resume is refused."""
    completed = {}
    for record in campaign_records(db, campaign):
        if str(record.get("uuid", "")).casefold() != gpu.casefold():
            raise ScanError(f"Campaign {campaign} contains trials from another GPU ({record.get('uuid')}); "
                            "refusing to resume it")
        if record.get("campaign_sha") != sha:
            raise ScanError(f"Trial {record['id']} of campaign {campaign} was recorded under a different "
                            "configuration; refusing to resume it")
        if record["phase"] not in phases or record["state"] not in ("completed", "rejected", "inconclusive"):
            continue
        if check is not None and (problem := check(record)):
            raise ScanError(f"Trial {record['id']} of campaign {campaign} cannot be replayed: {problem}")
        completed[key(record)] = record
    return completed


def _common_check(record, authorization):
    if record.get("authorization") != asdict(authorization):
        return "it ran under a different write authorization"
    return None


def vf_replay_check(config, bins, authorization):
    indices = {p.index for p in bins}
    plans = {"vf-screen": (list(config.screen_workloads), config.screen_seconds),
             "vf-confirm": (list(config.confirm_workloads), config.confirm_seconds)}

    def check(record):
        workloads, seconds = plans[record["phase"]]
        if record.get("workloads") != workloads or record.get("duration_s") != seconds:
            return "its workloads or duration differ from the campaign configuration"
        knobs = record.get("knobs") or {}
        point = knobs.get("lock_point")
        offsets = knobs.get("points") or {}
        if knobs.get("core_mhz") or knobs.get("memory_mhz"):
            return "it changed P0 offsets"
        if point not in indices or set(offsets) - {str(point)}:
            return "its settings are not a single locked campaign bin"
        if not authorization.allows("point", int(offsets.get(str(point), 0))):
            return "its offset lies outside the authorization"
        return _common_check(record, authorization)

    return check


def vram_replay_check(config, authorization):
    plans = {"vram-bandwidth": ([f"memtest@{config.screen_seconds}"], config.screen_seconds),
             "vram-screen": (screen_workloads(config), config.screen_seconds),
             "vram-soak": (soak_workloads(config), config.screen_seconds)}
    locked = ("vram-bandwidth", "vram-screen") if config.memtest else ()

    def check(record):
        workloads, seconds = plans[record["phase"]]
        if record.get("workloads") != workloads or record.get("duration_s") != seconds:
            return "its workloads or duration differ from the campaign configuration"
        knobs = record.get("knobs") or {}
        memory = knobs.get("memory_mhz")
        if knobs.get("core_mhz") or knobs.get("points"):
            return "it changed knobs other than the memory offset"
        if (knobs.get("lock_point") is not None) != (record["phase"] in locked):
            return "its core lock differs from the campaign configuration"
        low = 0 if record["phase"] == "vram-bandwidth" else config.floor_mhz
        if type(memory) is not int or not low <= memory <= config.max_mhz:
            return "its memory offset lies outside the campaign bounds"
        return _common_check(record, authorization)

    return check


def campaign_records(db, campaign):
    return [json.loads(row["record"]) for row in db.execute(
        "SELECT record FROM hardware_trial ORDER BY rowid") if json.loads(row["record"]).get("campaign") == campaign]


def estimate_command(args):
    result = estimate(voltage_points=args.voltage_points, offset_min_mhz=args.offset_min_mhz,
                      offset_max_mhz=args.offset_max_mhz, screen_seconds=args.screen_seconds,
                      confirm_seconds=args.confirm_seconds, memory_max_mhz=args.memory_max_mhz,
                      soak_minutes=args.soak_minutes)
    print(json.dumps(result, indent=2))


__all__ = ["EXPECTED_DRIVER", "estimate_command", "integration_test", "memory_units", "recover_command",
           "single_trial", "validate", "vf_scan", "vram_scan"]
