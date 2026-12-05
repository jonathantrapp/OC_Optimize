"""Explicitly supervised Windows bring-up with a durable rollback record."""

import json
import os
import re
import subprocess
import tempfile
import time
import uuid
from contextlib import contextmanager
from pathlib import Path
from statistics import mean

from .model import ScanError, Setting, finite_number
from .nvoc import (
    OFFSETS,
    UPSTREAM,
    Nvoc,
    require_windows,
    telemetry,
    telemetry_fault,
    utc_file,
    utc_now,
)
from .search import champions, pareto, propose
from .store import connect, encode
from .watchdog import exclusive_writer

TABLE = """CREATE TABLE IF NOT EXISTS hardware_trial (
    id TEXT PRIMARY KEY,
    gpu TEXT NOT NULL,
    state TEXT NOT NULL,
    record TEXT NOT NULL
)"""
EVENT_FILTER = (
    "*[System[(Provider[@Name='Display'] and EventID=4101) or "
    "(Provider[@Name='nvlddmkm'] and (EventID=13 or EventID=14 or EventID=153))]]"
)
EXPECTED_PCI = 0x248410DE
EXPECTED_SUBSYSTEM = 0x146B10DE


def driver_event_cursor():
    exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "wevtutil.exe"
    try:
        result = subprocess.run(
            [str(exe), "qe", "System", "/q:" + EVENT_FILTER, "/rd:true", "/c:1", "/f:xml", "/uni:true"],
            capture_output=True, timeout=4, check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise ScanError("Windows driver-event query timed out") from exc
    if result.returncode:
        raise ScanError("Windows driver-event query failed")
    text = result.stdout.decode("utf-16-le").strip("\ufeff \t\r\n")
    if not text:
        return 0
    match = re.search(r"<EventRecordID>(\d+)</EventRecordID>", text)
    if match is None:
        raise ScanError("Unrecognized Windows Event Log output")
    return int(match.group(1))


def verify_driver_cursor(cursor):
    if driver_event_cursor() != cursor:
        raise ScanError("New Windows display-driver fault or reset event")


def verify_target(info):
    arch = info.get("arch", {}).get("arch")
    ids = info.get("bus", {}).get("bus", {}).get("PciExpress", {}).get("ids", {})
    if (
        "RTX 3070" not in info.get("name", "") or arch != {"GA100": "GA104"}
        or info.get("ram_type") != "GDDR6" or info.get("ram_maker") != "Samsung"
        or not 8_000_000 <= (info.get("physical_frame_buffer") or 0) <= 8_388_608
        or ids.get("device_id") != EXPECTED_PCI or ids.get("subsystem_id") != EXPECTED_SUBSYSTEM
        or info.get("driver_version") != "617.42"
    ):
        raise ScanError("Readback did not match the RTX 3070 FE GA104 Samsung target on driver 617.42")
    return {key: info.get(key) for key in ("name", "codename", "bios_version", "driver_version", "bus")}


def verify_baseline(driver):
    settings = driver.read("get-settings")
    p0 = settings.get("pstate_deltas", {}).get("P0", {})
    points = driver.read("get-public-vftable", "--domain", "gpc").get("points")
    raw = driver.read("get-status")
    if (
        not {"Graphics", "Memory"}.issubset(p0)
        or any(value != 0 for entry in settings.get("pstate_deltas", {}).values() for value in entry.values())
        or any(value != 0 for value in settings.get("overvolt", []))
        or raw.get("vfp_locks") != {}
        or not points or any(type(p.get("delta_khz")) is not int or p["delta_khz"] != 0 for p in points)
        or driver.read("get-public-gpc-rail-volt-boost").get("voltage_boost_percent") != 0
    ):
        raise ScanError("Stock clock, V/F and voltage state could not be verified")
    driver.verify_offsets(0, 0)
    sample = telemetry(raw)
    if fault := telemetry_fault(sample):
        raise ScanError(fault)
    return settings, sample


def verify_live_offsets(driver, core, memory):
    all_offsets = driver.read("get-settings").get("pstate_deltas", {})
    p0 = all_offsets.get("P0", {})
    if p0.get("Graphics") != core * 1000 or p0.get("Memory") != memory * 1000:
        raise ScanError("P0 settings table did not verify both clock offsets")
    return driver.verify_offsets(core, memory)


def check_guard_plane(driver, baseline):
    settings = driver.read("get-settings")
    for key in ("voltage_boost", "sensor_limits", "power_limits", "overvolt", "vfp_locks"):
        if key not in settings or settings[key] != baseline[key]:
            raise ScanError(f"NVAPI safety plane changed during hardware trial: {key}")


def validate_verdict(report, expected_duration):
    try:
        if (
            report["stressor"] != "cli-stressor-cuda-rs"
            or report["result"] != "pass" or report["duration_s"] != expected_duration
            or report["verify_config"]["enabled"] is not True
            or report["self_test"]["passed"] is not True
        ):
            raise ValueError("stressor verdict or verification gate failed")
        results = [row for row in report["precisions"] if row["supported"] is True]
        if not results:
            raise ValueError("no supported precision produced a result")
        for row in results:
            if row["first_error"] is not None or row["validation_failures"] != 0:
                raise ValueError("computational validation or driver runtime failure")
            detector = row["detectors"]
            if any(detector[key] != 0 for key in ("total_errors", "mismatches", "nonfinite")):
                raise ValueError("CUDA error detector reported memory or computation errors")
            if not finite_number(row["tflops"]) or row["tflops"] <= 0:
                raise ValueError("throughput unavailable")
        if sum(row["validations"] for row in results) == 0:
            raise ValueError("no reference computation checks ran")
        if sum(row["detectors"]["elements_checked"] for row in results) == 0:
            raise ValueError("no detector coverage")
        return {row["precision"]: row["tflops"] for row in results}
    except (KeyError, TypeError, ValueError) as exc:
        raise ScanError(f"Inconclusive or failed CUDA workload: {exc}") from exc


@contextmanager
def journal(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with exclusive_writer(path), connect(path) as db:
        with db:
            db.execute(TABLE)
        yield db


def write_record(db, record, state):
    record["state"] = state
    with db:
        db.execute(
            """INSERT INTO hardware_trial (id,gpu,state,record) VALUES (?,?,?,?)
               ON CONFLICT(id) DO UPDATE SET state=excluded.state, record=excluded.record""",
            (record["id"], record["uuid"].casefold(), state, encode(record)),
        )


def restore(driver, record):
    attempted = record.get("attempted_domains")
    if attempted is None:
        attempted = [record["domain"]] if record.get("offset_mhz") else []
    errors = []
    for domain in reversed(attempted):
        try:
            driver.set_offset(domain, 0)
        except ScanError as exc:
            errors.append(str(exc))
    verify_live_offsets(driver, 0, 0)
    if errors:
        record["rollback_set_warnings"] = errors
    check_guard_plane(driver, record["baseline_settings"])


def workload(driver, stressor, seconds, sample_callback, initial_sample, mode, initial_cursor):
    samples = []
    with tempfile.TemporaryDirectory(prefix="oc-optimize-") as folder:
        temp = Path(folder)
        verdict = temp / "verdict.json"
        cmd = [
            str(stressor), "--gpu-uuid", driver.gpu[4:], "--profile", "low-vram",
            "--precisions", "fp32", "--duration", str(seconds), "--validate-interval", "3",
            "--verify-slab", "--json-out", str(verdict),
        ]
        verify_driver_cursor(initial_cursor)
        deadline = time.monotonic() + seconds + 35
        with (temp / "stdout.log").open("wb") as log:
            process = subprocess.Popen(cmd, stdout=log, stderr=subprocess.STDOUT, cwd=temp)
            try:
                while process.poll() is None:
                    if time.monotonic() >= deadline:
                        raise ScanError("CUDA workload watchdog timeout")
                    sample = telemetry(driver.read("get-status"))
                    samples.append(sample)
                    sample_callback(sample)
                    if fault := telemetry_fault(sample, initial_sample["hotspot_c"] is not None, 220, 78, 93):
                        raise ScanError(fault)
                    verify_driver_cursor(initial_cursor)
                    time.sleep(.5)
            finally:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
        verify_driver_cursor(initial_cursor)
        if not verdict.is_file() or not samples:
            raise ScanError(f"CUDA workload produced no verdict or telemetry (exit {process.returncode})")
        result = json.loads(verdict.read_text(encoding="utf-8"))
        rates = validate_verdict(result, seconds)
        if process.returncode != 0:
            raise ScanError(f"CUDA workload exited with status {process.returncode}")
        return {
            "mode": mode, "throughput_tflops": rates, "verdict": result,
            "mean_board_w": mean(row["power_draw_w"] for row in samples),
        }


def hardware_trial(args):
    require_windows()
    if not args.supervised:
        raise ValueError("Confirm physical supervision with --supervised")
    if args.offset_mhz not in OFFSETS[args.domain] or not 20 <= args.seconds <= 120:
        raise ValueError("Use a bounded trial offset and a 20–120 second workload")
    driver = Nvoc(args.nvoc, args.gpu, supervised=True)
    stressor = args.stressor.resolve(strict=True)
    with journal(args.db) as db:
        core = args.offset_mhz if args.domain == "core" else 0
        memory = args.offset_mhz if args.domain == "memory" else 0
        measure_trial(db, driver, stressor, args.seconds, core, memory, args.out)
    print(f"HARDWARE_MEASURED result saved to {args.out.resolve()}")


def measure_trial(db, driver, stressor, seconds, core, memory, out=None, campaign=None, phase=None):
    if core not in OFFSETS["core"] or memory not in OFFSETS["memory"]:
        raise ScanError("Invalid supervised clock settings")
    if db.execute("SELECT 1 FROM hardware_trial WHERE state='pending'").fetchone():
        raise ScanError("Recover the pending hardware trial before starting another")
    fingerprint = verify_target(driver.identity())
    baseline, initial = verify_baseline(driver)
    if fault := telemetry_fault(initial, False, 220, 70, 85):
        raise ScanError(f"Start the trial after cooldown: {fault}")
    record = {
        "id": uuid.uuid4().hex, "mode": "HARDWARE_MEASURED", "created": utc_now(),
        "upstream_commit": UPSTREAM, "uuid": driver.gpu, "fingerprint": fingerprint,
        "baseline_settings": baseline, "offsets_mhz": {"core": core, "memory": memory},
        "duration_s": seconds, "stock_samples": [], "candidate_samples": [],
        "attempted_domains": [], "campaign": campaign, "phase": phase,
    }
    write_record(db, record, "pending")
    failure = None
    try:
        def capture(mode, sample):
            record[mode + "_samples"].append(sample)
            write_record(db, record, "pending")

        event_cursor = driver_event_cursor()
        record["stock"] = workload(
            driver, stressor, seconds, lambda s: capture("stock", s), initial, "stock", event_cursor,
        )
        if core or memory:
            cooled = False
            for _ in range(60):
                sample = telemetry(driver.read("get-status"))
                if sample["core_c"] is not None and sample["core_c"] <= initial["core_c"] + 3:
                    cooled = True
                    break
                time.sleep(1)
            if not cooled:
                raise ScanError("Cooldown to the matched stock starting condition timed out")
            check_guard_plane(driver, baseline)
            if fault := telemetry_fault(sample, initial["hotspot_c"] is not None, 220, 70, 85):
                raise ScanError(fault)
            verify_live_offsets(driver, 0, 0)
            verify_driver_cursor(event_cursor)
            for domain, offset in record["offsets_mhz"].items():
                if offset:
                    record["attempted_domains"].append(domain)
                    write_record(db, record, "pending")
                    driver.set_offset(domain, offset)
            record["settings_readback_khz"] = verify_live_offsets(driver, core, memory)
            check_guard_plane(driver, baseline)
            record["candidate"] = workload(
                driver, stressor, seconds, lambda s: capture("candidate", s), initial, "candidate", event_cursor,
            )
            verify_live_offsets(driver, core, memory)
            verify_driver_cursor(event_cursor)
            check_guard_plane(driver, baseline)
            stock = record["stock"]["throughput_tflops"]
            tuned = record["candidate"]["throughput_tflops"]
            if set(stock) != set(tuned) or any(tuned[key] < .97 * value for key, value in stock.items()):
                raise ScanError("Throughput regression exceeded 3% against the matched stock run")
    except BaseException as exc:
        failure = str(exc) or type(exc).__name__
        raise
    finally:
        record["fault"] = failure
        try:
            if record["attempted_domains"]:
                restore(driver, record)
            else:
                verify_live_offsets(driver, 0, 0)
                check_guard_plane(driver, baseline)
        except BaseException as exc:
            record["rollback_fault"] = str(exc) or type(exc).__name__
            write_record(db, record, "pending")
            if out is not None:
                utc_file(out, record)
            raise ScanError("Hardware rollback is unverified. Stop workloads and run hardware-recover.") from exc
        write_record(db, record, "rejected" if failure else "completed")
        if out is not None:
            utc_file(out, record)
    return record


def hardware_recover(args):
    require_windows()
    if not args.supervised:
        raise ValueError("Confirm physical supervision with --supervised")
    driver = Nvoc(args.nvoc, args.gpu, supervised=True)
    with journal(args.db) as db:
        row = db.execute(
            "SELECT record FROM hardware_trial WHERE state='pending' AND gpu=? ORDER BY rowid DESC LIMIT 1",
            (driver.gpu.casefold(),),
        ).fetchone()
        if not row:
            raise ScanError("No pending hardware trial for this UUID and database")
        record = json.loads(row["record"])
        if verify_target(driver.identity()) != record["fingerprint"]:
            raise ScanError("Hardware fingerprint differs from the pending trial")
        if record.get("attempted_domains") or record.get("write_attempted"):
            restore(driver, record)
        else:
            verify_live_offsets(driver, 0, 0)
            check_guard_plane(driver, record["baseline_settings"])
        record["recovered_at"] = utc_now()
        write_record(db, record, "recovered")
        utc_file(args.out, record)
    print("Stock offsets verified. The interrupted candidate was discarded.")


def hardware_metrics(record):
    stock = record["stock"]
    candidate = record.get("candidate", stock)
    samples = record["candidate_samples"] or record["stock_samples"]
    rates = [rate / stock["throughput_tflops"][name] for name, rate in candidate["throughput_tflops"].items()]
    core_margin = 80 - max(row["core_c"] for row in samples)
    hotspots = [row["hotspot_c"] for row in samples if row["hotspot_c"] is not None]
    headroom = min(core_margin, 95 - max(hotspots)) if hotspots else core_margin
    draw = candidate["mean_board_w"]
    if draw <= 0 or stock["mean_board_w"] <= 0:
        raise ScanError("Valid loaded board power is required to compare energy efficiency")
    return {
        "performance": mean(rates),
        "efficiency": mean(rates) * stock["mean_board_w"] / draw,
        "stability": min(1.0, headroom / 25),
        "minimum_headroom_c": headroom,
        "mean_board_w": draw,
    }


def hardware_scan(args):
    require_windows()
    if not args.supervised:
        raise ValueError("Confirm physical supervision with --supervised")
    if not 20 <= args.seconds <= 60 or not 1 <= args.joint_trials <= 4:
        raise ValueError("Use 20–60 seconds per screen and one to four joint trials")
    driver = Nvoc(args.nvoc, args.gpu, supervised=True)
    stressor = args.stressor.resolve(strict=True)
    campaign = args.resume or uuid.uuid4().hex
    print(f"HARDWARE_MEASURED campaign {campaign}", flush=True)
    with journal(args.db) as db:
        if db.execute("SELECT 1 FROM hardware_trial WHERE state='pending'").fetchone():
            raise ScanError("Recover the pending hardware trial before starting or resuming a campaign")
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS hardware_campaign (id TEXT PRIMARY KEY, config TEXT)")
        fingerprint = verify_target(driver.identity())
        settings, _ = verify_baseline(driver)
        reduced_settings = {k: settings[k] for k in ("power_limits", "sensor_limits", "voltage_boost")}
        config = {
            "uuid": args.gpu.casefold(), "fingerprint": fingerprint, "seconds": args.seconds,
            "joint_trials": args.joint_trials, "stressor": str(stressor), "settings": reduced_settings,
        }
        if args.resume:
            saved = db.execute("SELECT config FROM hardware_campaign WHERE id=?", (campaign,)).fetchone()
            if saved is None or json.loads(saved["config"]) != config:
                raise ScanError("Resume requires the original card, settings, stressor, duration and trial budget")
        else:
            with db:
                db.execute("INSERT INTO hardware_campaign VALUES (?,?)", (campaign, encode(config)))

        records = [json.loads(row[0]) for row in db.execute(
            "SELECT record FROM hardware_trial WHERE gpu=? ORDER BY rowid", (config["uuid"],)
        )]
        records = [record for record in records if record.get("campaign") == campaign]
        if any(record["state"] in ("rejected", "recovered") for record in records):
            raise ScanError("This campaign ended on a failed or interrupted trial. Diagnose at stock before starting a new one.")
        completed = {
            (row["phase"], row["offsets_mhz"]["core"], row["offsets_mhz"]["memory"]): row
            for row in records if row["state"] == "completed"
        }

        def measure(phase, core, memory, duration):
            key = (phase, core, memory)
            if key not in completed:
                print(f"{phase} +{core} MHz core  +{memory} MHz memory", flush=True)
                completed[key] = measure_trial(db, driver, stressor, duration, core, memory,
                                               campaign=campaign, phase=phase)
            return hardware_metrics(completed[key])

        measured = [(Setting(925, 0, 0), measure("reference", 0, 0, args.seconds))]
        for core in OFFSETS["core"][1:]:
            measured.append((Setting(925, core, 0), measure("core", core, 0, args.seconds)))
        for memory in OFFSETS["memory"][1:]:
            measured.append((Setting(925, 0, memory), measure("memory", 0, memory, args.seconds)))
        pool = [Setting(925, core, memory) for core in OFFSETS["core"][1:] for memory in OFFSETS["memory"][1:]]
        # Replay completed joint trials in SQLite order before asking the GP.
        for (phase, core, memory), row in completed.items():
            if phase == "joint":
                candidate = Setting(925, core, memory)
                pool.remove(candidate)
                measured.append((candidate, hardware_metrics(row)))
        tested_joint = sum(phase == "joint" for phase, _, _ in completed)
        for _ in range(tested_joint, args.joint_trials):
            candidate = propose(pool, measured)
            if candidate is None:
                break
            pool.remove(candidate)
            measured.append((candidate, measure("joint", candidate.core_mhz, candidate.memory_mhz, args.seconds)))

        finalists = {(0, 0)}
        for candidate, _ in champions(pareto(measured)).values():
            finalists.add((candidate.core_mhz, candidate.memory_mhz))
        confirmed = [
            (Setting(925, core, memory), measure("confirm", core, memory, args.seconds * 2))
            for core, memory in sorted(finalists)
        ]
        results = {
            "mode": "HARDWARE_MEASURED", "id": campaign, "target": fingerprint, "uuid": args.gpu,
            "validation_scope": "Supervised CUDA screening and independent longer CUDA confirmation",
            "driver_curve": driver.read("get-public-vftable"),
            "profiles": [
                {"name": name, "p0_core_mhz": setting.core_mhz, "p0_memory_mhz": setting.memory_mhz, "metrics": metrics}
                for name, (setting, metrics) in champions(pareto(confirmed)).items()
            ],
            "trials": list(completed.values()),
        }
        utc_file(args.out, results)
    print(f"HARDWARE_MEASURED campaign saved to {args.out.resolve()}")
