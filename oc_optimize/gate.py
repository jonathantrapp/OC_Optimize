"""Supervised integration test that unlocks experimental hardware writes.

Every write in this test lowers a frequency (or locks a low voltage bin at its
stock frequency), so nothing here runs above factory clocks. The test proves,
on the actual card, driver and binaries, that:

1. identity, stock state, protection planes and telemetry read back validly;
2. stock CUDA, Vulkan and VRAM workloads pass and report P-states and clocks;
3. a single V/F point offset, a voltage-point lock (verified against the
   *measured* core voltage and clock under load), a P0 core offset and a P0
   memory offset each apply, verify by readback and roll back to stock;
4. the NVAPI memory delta moves the measured memory clock (unit calibration);
5. the independent hardware watchdog rolls back by itself when the controller
   stops sending heartbeats;
6. ``hardware-recover`` restores stock from a deliberately pending journal.

A gate is bound to the GPU UUID, driver version, the SHA-256 of both native
executables, the application version, the safety envelope and the evidence
mode (hardware or emulator). Experimental commands require the *newest* gate
with that exact binding to have passed: a later failure revokes an earlier
pass.
"""

import json
import time
import uuid

from .hardware import TrialSpec, log_event, recover, verify_stock, write_record
from .model import ScanError
from .native import sha256
from .nvoc import INTERFACE, Authorization, utc_now
from .safety import ControlFailure, EmergencyStop
from .vf import eligible_points

GATE_AUTHORIZATION = Authorization(core_min_mhz=-30, memory_min_mhz=-200, point_min_mhz=-30, max_lock_mv=900)
GATE_MAX_AGE_DAYS = 30


def binding(driver, stressor, driver_version, envelope):
    import oc_optimize

    return {"gpu": driver.gpu.casefold(), "driver_version": driver_version, "interface": INTERFACE,
            "nvoc_sha256": sha256(driver.binary), "stressor_sha256": sha256(stressor),
            "app_version": oc_optimize.__version__, "safety": envelope.as_dict(),
            "mode": "EMULATED" if getattr(driver, "emulated", False) else "HARDWARE_MEASURED"}


def check_gate(db, driver, stressor, driver_version, envelope):
    current = binding(driver, stressor, driver_version, envelope)
    rows = db.execute("SELECT record FROM hardware_gate WHERE gpu=? ORDER BY rowid DESC",
                      (driver.gpu.casefold(),)).fetchall()
    if not rows:
        raise ScanError("Experimental hardware writes are disabled until hardware-integration-test passes")
    applicable = [gate for gate in (json.loads(row[0]) for row in rows) if gate.get("binding") == current]
    if not applicable:
        raise ScanError("No integration test matches this GPU, driver, native binaries, application version, "
                        "safety limits and evidence mode. Run hardware-integration-test again.")
    gate = applicable[0]
    if not gate.get("passed"):
        raise ScanError("The most recent integration test for this configuration failed. Experimental writes stay "
                        "disabled until it passes again.")
    age_days = (time.time() - gate["finished_epoch"]) / 86400
    if age_days > GATE_MAX_AGE_DAYS:
        raise ScanError(f"The integration test is {age_days:.0f} days old. Run it again.")
    return gate


def select_underclock_point(curve, baseline_rows, delta_mhz):
    """Pick a gate probe whose requested clock fits above its lower-voltage neighbor
    on both the session's stock curve and the current stock curve."""
    baseline = {row["index"]: row["frequency_mhz"] for row in baseline_rows}
    ordered = sorted(curve, key=lambda p: (p.voltage_mv, p.index))
    candidates = []
    for i, point in enumerate(ordered):
        if i == 0 or not 650 <= point.voltage_mv <= 900:
            continue
        lower = ordered[i - 1]
        if lower.voltage_mv == point.voltage_mv or (i + 1 < len(ordered) and ordered[i + 1].voltage_mv == point.voltage_mv):
            continue
        current_gap = point.frequency_mhz - lower.frequency_mhz
        initial_gap = baseline[point.index] - baseline[lower.index]
        if min(current_gap, initial_gap) >= -delta_mhz:
            candidates.append((point, lower))
    if not candidates:
        raise ControlFailure(f"No stock V/F point in 650–900 mV has room for the {delta_mhz} MHz gate probe")
    return min(candidates, key=lambda pair: abs(pair[0].voltage_mv - 850))


def run_gate(session, stressor, driver_version, watchdog_factory, progress=print, out=None):
    driver = session.driver
    gate = {"id": uuid.uuid4().hex, "started": utc_now(), "mode": session.mode,
            "binding": binding(driver, stressor, driver_version, session.envelope), "steps": []}
    passed = False
    gate["passed"] = False
    # A killed process cannot run finally. Revoke a previous pass before the first trial.
    with session.db:
        gate_row = session.db.execute("INSERT INTO hardware_gate (gpu, created, passed, record) VALUES (?,?,0,?)",
                                      (driver.gpu.casefold(), gate["started"], json.dumps(gate))).lastrowid

    def step(name, function):
        progress(f"[gate] {name}")
        started = time.monotonic()
        try:
            detail = function()
        except BaseException as exc:
            gate["steps"].append({"name": name, "ok": False, "error": str(exc) or type(exc).__name__,
                                  "seconds": round(time.monotonic() - started, 1)})
            raise
        gate["steps"].append({"name": name, "ok": True, "detail": detail,
                              "seconds": round(time.monotonic() - started, 1)})
        return detail

    def probe_index(name, delta):
        _, current, _ = verify_stock(driver, session.baseline, session.envelope)
        point, lower = select_underclock_point(current, session.baseline.curve, delta)
        gate.setdefault("point_probes", {})[name] = {
            "index": point.index, "voltage_mv": point.voltage_mv, "stock_mhz": point.frequency_mhz,
            "requested_mhz": point.frequency_mhz + delta, "delta_mhz": delta,
            "lower_index": lower.index, "lower_mhz": lower.frequency_mhz,
        }
        return point.index

    try:
        baseline = step("stock baseline and references", lambda: _references(session))
        curve = [p for p in driver.curve()]
        points = eligible_points(curve, 650, 900)
        if not points:
            raise ControlFailure("No driver V/F point between 650 and 900 mV for the lock test")
        lock_point = min(points, key=lambda p: abs(p.voltage_mv - 800))

        step("V/F point offset round trip", lambda: _expect_pass(session.trial(TrialSpec(
            "gate", "gate", ("idle@5",), 5, points={probe_index("round_trip", -30): -30}))))
        step("voltage-point lock under load", lambda: _expect_pass(session.trial(TrialSpec(
            "gate", "gate", ("vulkan@20",), 20, lock_point=lock_point.index,
            expect={"voltage_mv": lock_point.voltage_mv, "frequency_mhz": lock_point.default_mhz}))))
        step("P0 core offset round trip", lambda: _expect_pass(session.trial(TrialSpec(
            "gate", "gate", ("idle@5",), 5, core_mhz=-30))))
        calibration = step("memory unit calibration", lambda: _memory_units(session, baseline))
        step("independent watchdog rollback", lambda: _watchdog(session, watchdog_factory, probe_index("watchdog", -30)))
        step("journal recovery", lambda: _recovery(session, probe_index("recovery", -15)))
        step("final verified stock readback", lambda: bool(verify_stock(driver, session.baseline, session.envelope)))
        stock_peak = max((s["voltage_mv"] for s in baseline["samples"]), default=None)
        gate.update({
            "memory_calibration": calibration, "stock_peak_voltage_mv": stock_peak,
            "reference": session.baseline.reference, "stock_memory_mhz": session.baseline.stock_memory_mhz,
            "pstates": baseline["pstates"], "factory_limit_w": session.baseline.factory_limit_w,
        })
        passed = True
    finally:
        gate["finished"] = utc_now()
        gate["finished_epoch"] = time.time()
        gate["passed"] = passed
        with session.db:
            session.db.execute("UPDATE hardware_gate SET created=?, passed=?, record=? WHERE rowid=?",
                               (gate["finished"], int(passed), json.dumps(gate), gate_row))
        if out is not None:
            from .nvoc import utc_file
            utc_file(out, gate)
    return gate


def _expect_pass(record):
    if record["outcome"] != "passed":
        raise ControlFailure(f"Gate trial ended {record['outcome']}: {record['fault']}")
    return {"trial": record["id"], "readback": record.get("readback"), "operating": record["operating"]}


def _references(session):
    session.establish(reference_workloads=("cuda", "vulkan", "vram"), seconds=20)
    rows = session.db.execute(
        "SELECT record FROM hardware_trial WHERE gpu=? AND state='completed' ORDER BY rowid DESC LIMIT 4",
        (session.driver.gpu.casefold(),)).fetchall()
    records = [json.loads(row["record"]) for row in rows]
    samples = [s for record in records for s in record["samples"] if s.get("workload") in ("cuda", "cuda-check")]
    pstates = {name: summary.get("pstates") for record in records for name, summary in record["operating"].items()}
    if session.baseline.stock_memory_mhz is None:
        raise ControlFailure(f"The VRAM workload did not run in P0 ({pstates.get('vram')}); P0 memory offsets "
                             "would not apply to it")
    return {"samples": samples, "pstates": pstates}


def _memory_units(session, baseline):
    delta = GATE_AUTHORIZATION.memory_min_mhz
    record = session.trial(TrialSpec("gate", "memory-units", ("vram@20",), 20, memory_mhz=delta))
    if record["outcome"] != "passed":
        raise ControlFailure(f"Memory calibration trial ended {record['outcome']}: {record['fault']}")
    summary = record["operating"]["vram"]
    if not summary.get("p0_memory_mhz") or not session.baseline.stock_memory_mhz:
        raise ControlFailure(f"Memory calibration requires a measured P0 reference and P0 readback: {summary}")
    measured = summary["p0_memory_mhz"]
    stock = session.baseline.stock_memory_mhz
    ratio = (measured - stock) / delta
    if not .2 <= ratio <= 5:
        raise ControlFailure(f"Measured memory clock moved {measured - stock:+.0f} MHz for a {delta} MHz NVAPI delta")
    return {"nvapi_delta_mhz": delta, "stock_mhz": stock, "measured_mhz": measured, "clock_ratio": ratio,
            "trial": record["id"]}


def _watchdog(session, watchdog_factory, point):
    """Apply a benign underclock, arm a fresh watchdog and stop heartbeats."""
    driver = session.driver
    record = {"id": uuid.uuid4().hex, "mode": session.mode, "created": utc_now(), "uuid": driver.gpu,
              "fingerprint": session.baseline.fingerprint, "phase": "gate", "kind": "watchdog-test",
              "knobs": {"points": {str(point): -30}}, "attempted": [f"point:{point}"], "samples": [],
              "factory_limit_w": session.baseline.factory_limit_w}
    write_record(session.db, record, "pending")
    watchdog = watchdog_factory(heartbeat_timeout_s=3.0)
    try:
        watchdog.arm(record["id"], None, time.monotonic() + 120)
        driver.set_point_offset(point, -30)
        record["readback"] = session.verify_applied(TrialSpec("gate", "watchdog-test", (), 0, points={point: -30}), initial=True)
        write_record(session.db, record, "pending")
        watchdog.heartbeat()
        deadline = time.monotonic() + 30
        while (trip := watchdog.poll()) is None and time.monotonic() < deadline:
            time.sleep(.5)
    finally:
        watchdog.close()
    if not trip or not trip.get("verified"):
        raise ControlFailure(f"Watchdog did not verify a rollback: {trip}")
    verify_stock(driver, session.baseline, session.envelope)
    # The trip must have latched the emergency stop for this drill's trial.
    latch = driver.arbiter.latched()
    if latch is None or latch.get("trial") != record["id"]:
        raise ControlFailure(f"The watchdog trip did not latch the emergency stop for the drill: {latch}")
    try:
        driver.set_point_offset(point, -30)
    except EmergencyStop:
        pass
    else:
        raise ControlFailure("An experimental write was accepted after the watchdog tripped")
    verify_stock(driver, session.baseline, session.envelope)
    driver.arbiter.clear("integration-test watchdog drill: stock verified by readback")
    log_event(session.db, record["id"], "gate", "watchdog drill: latched write refused; stock verified; latch cleared")
    record["watchdog"] = trip
    write_record(session.db, record, "recovered")
    return trip


def _recovery(session, point):
    driver = session.driver
    record = {"id": uuid.uuid4().hex, "mode": session.mode, "created": utc_now(), "uuid": driver.gpu,
              "fingerprint": session.baseline.fingerprint, "phase": "gate", "kind": "recovery-test",
              "knobs": {"points": {str(point): -15}}, "attempted": [f"point:{point}"], "samples": [],
              "factory_limit_w": session.baseline.factory_limit_w}
    write_record(session.db, record, "pending")
    session.watchdog.arm(record["id"], None, time.monotonic() + 120)
    session.guard(record["id"])
    driver.set_point_offset(point, -15)
    record["readback"] = session.verify_applied(TrialSpec("gate", "recovery-test", (), 0, points={point: -15}), initial=True)
    write_record(session.db, record, "pending")
    recovered = recover(session.db, driver, session.driver_version, session.envelope)
    session.watchdog.disarm()
    return {"trial": recovered["id"], "recovered_at": recovered["recovered_at"]}
