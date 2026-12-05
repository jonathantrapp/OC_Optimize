"""NVOC CLI interface pinned to the audited tag. No NVIDIA ABI is defined here."""

import json
import os
import platform
import re
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

from .model import ScanError, finite_number

UPSTREAM = "4c05f97576511f59c519953c9205bf9959ffb96b"
INTERFACE = f"oc-optimize-nvoc/2 {UPSTREAM}"
UUID = re.compile(r"GPU-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
READERS = {
    "get-info", "get-uuid", "get-status", "get-settings", "get-public-vftable",
    "get-public-gpc-rail-volt-boost", "get-pstate-global-freq-offset",
}
OFFSETS = {"core": (0, 15, 30), "memory": (0, 100, 200)}


def utc_now():
    return datetime.now(UTC).isoformat()


def require_windows():
    if platform.system() != "Windows" or platform.machine().upper() not in ("AMD64", "X86_64"):
        raise ScanError("Hardware commands require Windows x64")


def utc_file(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".writing")
    with temp.open("w", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2, allow_nan=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    temp.replace(path)


def parse_envelope(raw, command):
    try:
        response = json.loads(raw)
        rows = response["results"]
        if (response["function"] != command or response["backend"] != "nvapi"
                or response["ok"] is not True or len(rows) != 1
                or rows[0]["ok"] is not True or rows[0]["backend"] != "nvapi"):
            raise ValueError("unexpected function, backend, selection, or reported driver error")
        return rows[0]["output"]
    except (AttributeError, KeyError, TypeError, ValueError, IndexError) as exc:
        raise ScanError(f"Invalid NVOC result for {command}: {exc}") from exc


def telemetry(status):
    thermal = {}
    for sensor, value in status.get("sensors", []):
        key = sensor.get("channel_type")
        if key in (0, 1) and finite_number(value):
            thermal[key] = value
        elif key is None and sensor.get("target") == "Gpu" and finite_number(value):
            thermal.setdefault(0, value)
    return {
        "at": utc_now(),
        "core_c": thermal.get(0),
        "hotspot_c": thermal.get(1),
        "power_draw_w": status.get("power_draw_w"),
        "power_limit_w": status.get("power_limit_w"),
        "voltage_uv": status.get("voltage"),
        "clock_khz": status.get("clocks", {}).get("Graphics"),
        "memory_clock_khz": status.get("clocks", {}).get("Memory"),
        "pstate": status.get("pstate"),
    }


def telemetry_fault(sample, require_hotspot=False, board_w=220, core_c=80, hotspot_c=95):
    for key in ("core_c", "power_limit_w", "power_draw_w"):
        if not finite_number(sample.get(key)):
            return f"Required telemetry missing: {key}"
    hotspot = sample.get("hotspot_c")
    if hotspot is None and require_hotspot:
        return "Hotspot sensor disappeared during the trial"
    if not 0 < sample["power_limit_w"] <= board_w or not 0 <= sample["power_draw_w"] <= board_w:
        return f"Board power limit or draw outside {board_w} W envelope"
    if not 0 < sample["core_c"] < core_c:
        return f"Core reached the {core_c} °C stop threshold"
    if hotspot is not None and (not finite_number(hotspot) or not 0 < hotspot < hotspot_c):
        return f"Hotspot reached the {hotspot_c} °C stop threshold"
    return None


class Nvoc:
    def __init__(self, binary, gpu, *, supervised=False):
        if not UUID.fullmatch(gpu):
            raise ValueError("Supply one exact GPU UUID, including the GPU- prefix")
        self.binary = Path(binary).resolve(strict=True)
        self.gpu = "GPU-" + gpu[4:].lower()
        self.supervised = supervised
        self.env = {key: value for key, value in os.environ.items()
                    if key.upper() not in {"NVOC_NVAPI_PATH", "NVOC_NVML_PATH"}}
        self.env["OC_OPTIMIZE_GUARDED"] = "supervised" if supervised else "read-only"
        if self._run("--oc-optimize-interface").strip() != INTERFACE:
            raise ScanError("The NVOC executable lacks the pinned OC Optimize interface patch")

    def _run(self, *args):
        try:
            result = subprocess.run(
                [str(self.binary), *args], capture_output=True, encoding="utf-8", errors="replace",
                timeout=5, check=False, env=self.env,
            )
        except subprocess.TimeoutExpired as exc:
            raise ScanError(f"NVOC watchdog timeout for {args[-1]}") from exc
        if result.returncode:
            raise ScanError(f"NVOC command failed ({result.returncode}): {result.stderr.strip()[:350]}")
        return result.stdout

    def _invoke(self, command, *args):
        output = self._run("--nvapi", "--gpu", self.gpu, "--output", "json", "--no-color", command, *args)
        return parse_envelope(output, command)

    def read(self, command, *args):
        if command not in READERS:
            raise ValueError(f"Unsupported readback operation {command}")
        return self._invoke(command, *args)

    def identity(self):
        uuid = self.read("get-uuid")
        info = self.read("get-info")
        if not isinstance(uuid, str) or uuid.casefold() != self.gpu.casefold():
            raise ScanError("NVOC readback UUID differs from the selected GPU")
        return info

    def verify_offsets(self, core, memory):
        offsets = {}
        for domain, expected in (("core", core), ("memory", memory)):
            values = self.read("get-pstate-global-freq-offset", "--domain", domain, "--pstate", "P0")
            returned = values.get("offset_khz")
            if values.get("pstate") != "P0" or type(returned) is not int or returned != expected * 1000:
                raise ScanError(f"NVAPI P0 {domain} offset readback was {returned} kHz, expected {expected * 1000}")
            offsets[domain] = returned
        return offsets

    def set_offset(self, domain, value):
        if not self.supervised or domain not in OFFSETS or type(value) is not int or value not in OFFSETS[domain]:
            raise ScanError("Offset is outside the supervised hardware trial envelope")
        result = self._invoke("set-pstate-global-freq-offset", "--domain", domain, "--pstate", "P0", str(value))
        if result.get("applied") is not True or result.get("offset_mhz") != value:
            raise ScanError(f"NVOC did not acknowledge the {domain} offset write")


def hardware_check(args):
    require_windows()
    if not 1 <= args.samples <= 3600 or not finite_number(args.interval_s) or not .25 <= args.interval_s <= 60:
        raise ValueError("Use 1–3600 samples and a 0.25–60 second interval")
    driver = Nvoc(args.nvoc, args.gpu)
    evidence = {
        "mode": "HARDWARE_READBACK", "captured_at": utc_now(), "upstream_commit": UPSTREAM,
        "uuid": args.gpu, "info": driver.identity(), "settings": driver.read("get-settings"),
        "curve": driver.read("get-public-vftable"), "samples": [],
        "voltage_boost": driver.read("get-public-gpc-rail-volt-boost"),
    }
    fault = None
    try:
        evidence["pstate_offsets_khz"] = driver.verify_offsets(args.expect_core_mhz, args.expect_memory_mhz)
        if evidence["voltage_boost"].get("voltage_boost_percent") != 0:
            raise ScanError("Zero voltage boost could not be verified")
        if not evidence["curve"].get("points"):
            raise ScanError("NVOC returned no public voltage-frequency points")
        for index in range(args.samples):
            raw = driver.read("get-status")
            sample = telemetry(raw)
            evidence["samples"].append(sample)
            fault = telemetry_fault(sample, any(r.get("hotspot_c") is not None for r in evidence["samples"]))
            if fault:
                raise ScanError(fault)
            if index + 1 < args.samples:
                time.sleep(args.interval_s)
        driver.verify_offsets(args.expect_core_mhz, args.expect_memory_mhz)
    except (ScanError, KeyboardInterrupt) as exc:
        fault = str(exc) or "Interrupted"
        raise
    finally:
        evidence["fault"] = fault
        utc_file(args.out, evidence)
    print(f"HARDWARE_READBACK evidence saved to {args.out.resolve()}")
