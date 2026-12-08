"""Test-only emulation of the patched nvoc-cli v3 interface (JSON envelopes).

Mirrors the guarded argument shapes so the Python adapter is exercised with
the exact invocations it sends to the real executable.
"""

import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gpu  # noqa: E402

INTERFACE = "oc-optimize-nvoc/3 4c05f97576511f59c519953c9205bf9959ffb96b"
READERS = {"get-info", "get-uuid", "get-status", "get-settings", "get-public-vftable",
           "get-pstate-global-freq-offset", "get-public-gpc-rail-volt-boost", "get-lock-status", "get-boost-locks"}
WRITERS = {"set-pstate-global-freq-offset", "set-public-vftable-point-offset", "reset-public-vftable-offset",
           "set-gpc-volt-lock", "reset-public-vftable-gpc-lock"}


def fail(message, code=2):
    print(message, file=sys.stderr)
    sys.exit(code)


def envelope(command, output):
    print(json.dumps({"function": command, "ok": True, "backend": "nvapi",
                      "results": [{"ok": True, "backend": "nvapi", "output": output}]}))


def locks(state):
    if state["lock"] is None:
        return {}
    mv = gpu.point(state, state["lock"])[1]
    return {"Voltage": {"limit": "Voltage", "mode": "ManualVoltage", "lock_value": {"Voltage": int(mv * 1000)},
                        "select_pstate": None, "clock": "Graphics"}}


def status(state):
    faults = state["faults"]
    mv, freq, memory, pstate = gpu.operating(state)
    load = gpu.loaded(state)
    core_c = 66.0 if load else 41.0
    draw = (40 + 160 * (mv / 1000) ** 2 * freq / 1900) if load else 24.0
    if gpu.fault(state, "overheat") and load:
        core_c = 85.0
    forced = faults.get("voltage_mv") or (faults.get("load_voltage_mv") if load else None)
    voltage = None if gpu.fault(state, "missing_voltage") else int((forced or mv) * 1000)
    clocks = {"Graphics": int(freq * 1000), "Memory": int(memory * 1000)}
    return {
        "pstate": pstate, "clocks": dict(clocks),
        # Measured: the loaded effective clock runs ~0.8% under the target.
        "effective_clocks": None if gpu.fault(state, "missing_clock") else
        {**clocks, "Graphics": int(freq * (gpu.EFFECTIVE_RATIO if load else 1) * 1000)},
        "voltage": voltage, "sensors": [[{"channel_type": 0, "target": "Gpu"}, core_c],
                                        [{"channel_type": 1, "target": "Gpu"}, core_c + 12]],
        "power_draw_w": round(min(draw, 219.0), 2),
        "power_limit_w": faults.get("load_power_limit_w", state["power_limit_w"]) if load else state["power_limit_w"],
        # Bit 8 (API triggered) accompanies every voltage lock on the real card.
        "performance_decrease": {"bits": 8 if state["lock"] is not None else 0}, "vfp_locks": locks(state),
    }


def settings(state):
    full = {name: {"limit": name, "mode": "None", "lock_value": None, "select_pstate": None, "clock": "Graphics"}
            for name in ("Gpu", "GpuLowerbound", "Memory", "MemoryLowerbound", "PstateUpper", "PstateLower")}
    full["Voltage"] = locks(state).get("Voltage") or {"limit": "Voltage", "mode": "None", "lock_value": None,
                                                      "select_pstate": None, "clock": "Graphics"}
    return {
        "pstate_deltas": {"P0": {"Graphics": state["offsets"]["core"] * 1000, "Memory": state["offsets"]["memory"] * 1000}},
        "overvolt": [], "voltage_boost": state["boost"], "sensor_limits": [{"limit_c": 83}],
        "power_limits": [{"percent": 100}], "vfp_locks": full,
    }


def graphics_vftable(state):
    plane = gpu.deltas(state)
    configured = {i: f for i, _, f in gpu.applied(state)}
    points = []
    for index, mv, stock in state["curve"]:
        points.append({"domain": "gpc", "index": index, "voltage_uv": int(mv * 1000),
                       "frequency_khz": int(configured[index] * 1000), "default_frequency_khz": int(stock * 1000),
                       "delta_khz": plane[index] * 1000})
    return {"domain": "gpc", "points": points}


def main(args):
    if args == ["--oc-optimize-interface"]:
        print(INTERFACE)
        return
    guarded = os.environ.get("OC_OPTIMIZE_GUARDED")
    if (guarded is None or len(args) < 7 or args[:2] != ["--nvapi", "--gpu"] or not args[2].startswith("GPU-")
            or args[3:6] != ["--output", "json", "--no-color"]):
        fail("OC Optimize guarded mode rejected this command: unexpected invocation prefix.")
    command, rest = args[6], args[7:]
    if command in WRITERS and guarded != "supervised":
        fail("OC Optimize guarded mode rejected this command: writes need supervised mode.")
    if command not in READERS | WRITERS:
        fail("OC Optimize guarded mode rejected this command: command or value is outside the guarded envelope.")
    path = os.environ["FAKE_GPU_STATE"]
    faults = gpu.read(path)["faults"]
    if faults.get("hang_command") == command:
        time.sleep(30)  # outside the state lock, like a wedged NVAPI call
    if faults.get("delay_command") == command:
        # A slow but successful native call: the write lands after the delay.
        time.sleep(float(faults.get("delay_seconds", 2)))
    with gpu.State(path) as state:
        state["calls"] += 1
        if command in WRITERS:
            state.setdefault("writes", []).append([command, *rest])
        faults = state["faults"]
        if faults.get("fail_command") == command:
            fail(f"Error: NVAPI error in {command}", 1)
        if args[2].lower() != state["uuid"].lower():
            fail("Error: guarded GPU UUID has no unique NVML match", 1)
        if command == "get-uuid":
            envelope(command, state["uuid"])
        elif command == "get-info":
            # ``identity`` (tests only) presents another synthetic card to the
            # classification and target checks.
            envelope(command, {
                "name": "NVIDIA GeForce RTX 3070", "codename": "GA104", "bios_version": "94.04.25.00.6F",
                "driver_version": state["driver"], "arch": {"arch": {"GA100": "GA104"}}, "ram_type": "GDDR6",
                "ram_maker": "Samsung", "physical_frame_buffer": 8388608, "emulated": True,
                "bus": {"bus": {"PciExpress": {"ids": {"device_id": 0x248410DE, "subsystem_id": 0x146B10DE}}}},
            } | state.get("identity", {}))
        elif command == "get-status":
            envelope(command, status(state))
        elif command == "get-settings":
            envelope(command, settings(state))
        elif command == "get-public-gpc-rail-volt-boost":
            envelope(command, {"voltage_boost_percent": state["boost"]})
        elif command == "get-public-vftable" and rest[-1:] == ["memory"]:
            table = state.get("memory_table", {})
            envelope(command, {"domain": "memory", "points": [
                {"domain": "memory", "index": index, "default_frequency_khz": int(mhz * 1000),
                 "delta_khz": int(table.get(str(index), 0) * 1000),
                 "frequency_khz": int((mhz + table.get(str(index), 0)) * 1000)}
                for index, mhz in ((127, 405), (128, 810), (129, 5001), (130, 6801), (131, 7001))]})
        elif command == "get-public-vftable":
            envelope(command, graphics_vftable(state))
        elif command == "get-pstate-global-freq-offset":
            domain = rest[1]
            envelope(command, {"pstate": "P0", "offset_khz": state["offsets"][domain] * 1000})
        elif command == "set-pstate-global-freq-offset":
            domain, value = rest[1], int(rest[4])
            if not faults.get("ignore_writes"):
                state["offsets"][domain] = value
                if domain == "memory":
                    # Measured: the P0 memory write fills the P2 and P0 points.
                    state["memory_table"] = {"130": value, "131": value} if value else {}
                if domain == "core" and not faults.get("stuck_curve"):
                    # The core write refills the shared delta table (a stuck
                    # table ignores it like every other table write).
                    state["core_fill"], state["points"] = value, {}
            envelope(command, {"applied": True, "offset_mhz": value})
        elif command == "set-public-vftable-point-offset":
            point, delta = int(rest[0]), int(rest[1])
            if not faults.get("ignore_writes"):
                if delta or state.get("core_fill"):
                    state["points"][str(point)] = delta
                else:
                    state["points"].pop(str(point), None)
            envelope(command, {"applied": True, "point": point, "delta_mhz": delta})
        elif command == "reset-public-vftable-offset":
            if not faults.get("stuck_curve"):
                state["points"] = {}
                state["memory_table"] = {}
            envelope(command, {"applied": True, "domain": "all"})
        elif command == "set-gpc-volt-lock":
            state["lock"] = int(rest[0])
            envelope(command, {"applied": True, "target": rest[0]})
        elif command == "reset-public-vftable-gpc-lock":
            state["lock"] = None
            envelope(command, {"applied": True})
        else:
            envelope(command, {})


if __name__ == "__main__":
    main(sys.argv[1:])
