"""Adapter for the patched NVOC CLI (interface v3). No NVIDIA ABI is defined here.

Every invocation uses the exact argument shape the guarded native interface
accepts. Bounds checked here are the campaign's authorization; the native
executable independently enforces its own outer bounds.
"""

import json
import os
import platform
import re
import subprocess
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from .arbiter import GpuArbiter
from .model import ScanError, finite_number
from .privilege import explain_nvoc_failure
from .safety import ControlFailure, Envelope, telemetry_fault

UPSTREAM = "4c05f97576511f59c519953c9205bf9959ffb96b"
INTERFACE = f"oc-optimize-nvoc/3 {UPSTREAM}"
UUID = re.compile(r"GPU-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.IGNORECASE)
READERS = {
    "get-info", "get-uuid", "get-status", "get-settings", "get-public-vftable",
    "get-public-gpc-rail-volt-boost", "get-pstate-global-freq-offset", "get-lock-status",
    "get-boost-locks",
}
# Outer bounds of the native interface (MHz). Python authorizations must lie inside.
NATIVE_CORE_MHZ = (-300, 250)
NATIVE_MEMORY_MHZ = (-1000, 1500)
NATIVE_POINT_MHZ = (-600, 250)
NATIVE_MAX_LOCK_MV = 1100
CORE_STEP_MHZ = 15
COMMAND_TIMEOUT_S = 8
# Process-creation flags for NVOC calls. 0 (inherit the caller's console) for
# the CLI and the job host; the windowed GUI sets CREATE_NO_WINDOW so its
# 2 Hz read-only telemetry calls do not flash a console window each time.
SUBPROCESS_FLAGS = 0


def utc_now():
    return datetime.now(UTC).isoformat()


def require_windows():
    if platform.system() != "Windows" or platform.machine().upper() not in ("AMD64", "X86_64"):
        raise ScanError("Hardware commands require Windows x64")


def utc_file(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(path.suffix + ".writing")
    with temp.open("w", encoding="utf-8") as handle:
        json.dump(value, handle, indent=2, allow_nan=False)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    temp.replace(path)


@dataclass(frozen=True)
class Authorization:
    """Explicit, per-campaign bounds for hardware writes (MHz, NVAPI units)."""

    core_min_mhz: int = 0
    core_max_mhz: int = 0
    memory_min_mhz: int = 0
    memory_max_mhz: int = 0
    point_min_mhz: int = 0
    point_max_mhz: int = 0
    max_lock_mv: float = 0  # exact: driver points sit on 6.25 mV steps

    def __post_init__(self):
        for prefix, (low, high) in (("core", NATIVE_CORE_MHZ), ("memory", NATIVE_MEMORY_MHZ),
                                    ("point", NATIVE_POINT_MHZ)):
            minimum, maximum = getattr(self, prefix + "_min_mhz"), getattr(self, prefix + "_max_mhz")
            if type(minimum) is not int or type(maximum) is not int or not low <= minimum <= 0 <= maximum <= high:
                raise ValueError(f"{prefix} offsets must satisfy {low} <= min <= 0 <= max <= {high} MHz")
        if type(self.max_lock_mv) not in (int, float) or not 0 <= self.max_lock_mv <= NATIVE_MAX_LOCK_MV:
            raise ValueError(f"Voltage-lock ceiling must be between 0 and {NATIVE_MAX_LOCK_MV} mV")

    def allows(self, kind, value):
        low, high = {"core": (self.core_min_mhz, self.core_max_mhz),
                     "memory": (self.memory_min_mhz, self.memory_max_mhz),
                     "point": (self.point_min_mhz, self.point_max_mhz)}[kind]
        return type(value) is int and low <= value <= high


READ_ONLY = Authorization()


@dataclass(frozen=True)
class VfPoint:
    index: int
    voltage_mv: float
    frequency_mhz: float
    default_mhz: float
    delta_mhz: float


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
        raise ControlFailure(f"Invalid NVOC result for {command}: {exc}") from exc


def _output_detail(stdout, stderr):
    def excerpt(stream):
        if isinstance(stream, bytes):
            stream = stream.decode("utf-8", errors="replace")
        return (stream or "").rstrip() or "(empty)"

    return f"stdout: {excerpt(stdout)}\nstderr: {excerpt(stderr)}"


def parse_curve(output):
    """Graphics-domain V/F points exactly as the driver reports them."""
    points = []
    for row in output.get("points", []):
        if row.get("domain") not in (None, "gpc", "Graphics", "graphics"):
            continue
        values = [row.get(key) for key in ("index", "voltage_uv", "frequency_khz", "default_frequency_khz", "delta_khz")]
        if type(values[0]) is not int or not all(type(value) is int for value in values[1:]):
            raise ControlFailure(f"Malformed V/F point {row}")
        index, voltage, frequency, default, delta = values
        points.append(VfPoint(index, voltage / 1000, frequency / 1000, default / 1000, delta / 1000))
    if not points:
        raise ControlFailure("NVOC returned no graphics V/F points")
    if len({point.index for point in points}) != len(points):
        raise ControlFailure("Duplicate V/F point indices")
    return sorted(points, key=lambda point: point.index)


def _khz_to_mhz(value):
    return value / 1000 if finite_number(value) and value > 0 else None


def voltage_lock_mv(locks):
    """Return the active voltage-lock target in mV, None when unlocked.

    ``locks`` is the get-status ``vfp_locks`` map of active entries.
    """
    if not isinstance(locks, dict):
        raise ControlFailure("Lock table is unreadable")
    found = None
    for key, entry in locks.items():
        value = entry.get("lock_value") if isinstance(entry, dict) else None
        if isinstance(value, dict) and "Voltage" in value:
            if found is not None or type(value["Voltage"]) is not int:
                raise ControlFailure("Ambiguous voltage lock table")
            found = value["Voltage"] / 1000
        elif "Voltage" in str(key):
            raise ControlFailure("Voltage lock entry without a voltage value")
    return found


def telemetry(status):
    thermal = {}
    for sensor, value in status.get("sensors", []):
        key = sensor.get("channel_type")
        if key in (0, 1) and finite_number(value):
            thermal[key] = value
        elif key is None and sensor.get("target") == "Gpu" and finite_number(value):
            thermal.setdefault(0, value)
    clocks = status.get("clocks") or {}
    effective = status.get("effective_clocks") or {}
    voltage = status.get("voltage")
    locks = status.get("vfp_locks")
    return {
        "at": utc_now(),
        "core_c": thermal.get(0),
        "hotspot_c": thermal.get(1),
        "power_draw_w": status.get("power_draw_w"),
        "power_limit_w": status.get("power_limit_w"),
        "voltage_mv": voltage / 1000 if type(voltage) is int and voltage > 0 else None,
        # The effective (actually running) clock only: the target clock in
        # ``clocks`` is what the driver asks for, not what the silicon runs.
        "clock_mhz": _khz_to_mhz(effective.get("Graphics")),
        "memory_clock_mhz": _khz_to_mhz(effective.get("Memory")) or _khz_to_mhz(clocks.get("Memory")),
        "target_clock_mhz": _khz_to_mhz(clocks.get("Graphics")),
        "pstate": status.get("pstate"),
        "performance_decrease": status.get("performance_decrease"),
        "locks": locks if isinstance(locks, dict) else None,
    }


class Nvoc:
    def __init__(self, binary, gpu, *, supervised=False, authorization=READ_ONLY, prefix=()):
        # ``prefix`` lets test harnesses run an emulated CLI through an
        # interpreter. It is not reachable from the command line.
        if not UUID.fullmatch(gpu):
            raise ValueError("Supply one exact GPU UUID, including the GPU- prefix")
        self.binary = Path(binary).resolve(strict=True)
        self.gpu = "GPU-" + gpu[4:].lower()
        self.prefix = tuple(prefix)
        self.supervised = supervised
        self.authorization = authorization if supervised else READ_ONLY
        self.env = {key: value for key, value in os.environ.items()
                    if key.upper() not in {"NVOC_NVAPI_PATH", "NVOC_NVML_PATH"}}
        self.env["OC_OPTIMIZE_GUARDED"] = "supervised" if supervised else "read-only"
        # Evidence from an interpreter-run stand-in (the test emulator) is
        # labelled EMULATED everywhere, never HARDWARE_MEASURED.
        self.emulated = bool(self.prefix)
        self._arbiter = None
        if self._run("--oc-optimize-interface").stdout.strip() != INTERFACE:
            raise ScanError("The NVOC executable lacks the pinned OC Optimize v3 interface patch")

    def _run(self, *args):
        command = [*self.prefix, str(self.binary), *args]
        display = subprocess.list2cmdline(command)
        try:
            process = subprocess.Popen(
                command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8", errors="replace",
                env=self.env, creationflags=SUBPROCESS_FLAGS,
            )
        except OSError as exc:
            raise ControlFailure(f"NVOC could not be started: {display}\n{exc}") from exc
        # A stop request arrives as KeyboardInterrupt. subprocess.run would
        # answer it by terminating NVOC, possibly in the middle of a driver
        # write (and, under the emulator, while it holds the state lock). Let
        # the command finish - still bounded by the watchdog timeout - and
        # deliver the stop afterwards.
        stop = None
        deadline = time.monotonic() + COMMAND_TIMEOUT_S
        while True:
            try:
                stdout, stderr = process.communicate(timeout=max(0.0, deadline - time.monotonic()))
                break
            except KeyboardInterrupt as exc:
                stop = exc
            except subprocess.TimeoutExpired:
                process.kill()
                stdout, stderr = process.communicate()
                raise ControlFailure(f"NVOC watchdog timeout: {display}\n{_output_detail(stdout, stderr)}") from None
        if stop is not None:
            raise stop
        result = subprocess.CompletedProcess(command, process.returncode, stdout, stderr)
        if result.returncode:
            detail = _output_detail(result.stdout, result.stderr)
            raise ControlFailure(f"NVOC command failed ({result.returncode}): {display}\n{detail}")
        return result

    def _invoke(self, command, *args):
        result = self._run("--nvapi", "--gpu", self.gpu, "--output", "json", "--no-color", command, *args)
        try:
            return parse_envelope(result.stdout, command)
        except ControlFailure as exc:
            raise ControlFailure(f"{exc}\n{_output_detail(result.stdout, result.stderr)}") from exc

    @property
    def arbiter(self):
        """Per-GPU write lock and emergency-stop latch, shared by every
        process (controller and watchdog) that writes to this GPU."""
        if self._arbiter is None:
            self._arbiter = GpuArbiter(self.gpu)
        return self._arbiter

    @arbiter.setter
    def arbiter(self, value):
        self._arbiter = value

    def _write(self, command, *args, experimental):
        if not self.supervised:
            raise ControlFailure("Hardware writes require a supervised session")
        # The latch is checked while holding the write lock, so a watchdog
        # rollback can never be followed by an experimental write.
        with self.arbiter.writing(experimental):
            return self._invoke(command, *args)

    def read(self, command, *args):
        if command not in READERS:
            raise ValueError(f"Unsupported readback operation {command}")
        return self._invoke(command, *args)

    def identity(self):
        uuid = self.read("get-uuid")
        info = self.read("get-info")
        if not isinstance(uuid, str) or uuid.casefold() != self.gpu.casefold():
            raise ControlFailure("NVOC readback UUID differs from the selected GPU")
        if isinstance(info, dict) and info.get("emulated") is True:
            self.emulated = True
        return info

    def status(self):
        return telemetry(self.read("get-status"))

    def curve(self):
        return parse_curve(self.read("get-public-vftable", "--domain", "gpc"))

    def memory_deltas(self):
        """Programmed deltas of the memory-domain V/F table (index -> MHz).
        OC Optimize never writes this table; MSI Afterburner programs its
        memory offset here (measured: +100 -> points 130 and 131 +100 MHz)."""
        output = self.read("get-public-vftable", "--domain", "memory")
        result = {}
        for row in output.get("points", []):
            index, delta = row.get("index"), row.get("delta_khz")
            if type(index) is not int or type(delta) is not int:
                raise ControlFailure(f"Malformed memory V/F point {row}")
            result[index] = delta / 1000
        if not result:
            raise ControlFailure("NVOC returned no memory-domain V/F points")
        return result

    def offsets(self):
        result = {}
        for domain in ("core", "memory"):
            values = self.read("get-pstate-global-freq-offset", "--domain", domain, "--pstate", "P0")
            returned = values.get("offset_khz")
            if values.get("pstate") != "P0" or type(returned) is not int or returned % 1000:
                raise ControlFailure(f"Unreadable NVAPI P0 {domain} offset: {values}")
            result[domain] = returned // 1000
        return result

    def verify_offsets(self, core, memory):
        actual = self.offsets()
        if actual != {"core": core, "memory": memory}:
            raise ControlFailure(f"NVAPI P0 offset readback {actual} differs from core {core}, memory {memory}")
        return {key: value * 1000 for key, value in actual.items()}

    def set_offset(self, domain, value):
        if domain not in ("core", "memory") or not (value == 0 or self.authorization.allows(domain, value)):
            raise ControlFailure(f"{domain} offset {value} MHz is outside the authorized envelope")
        result = self._write("set-pstate-global-freq-offset", "--domain", domain, "--pstate", "P0", str(value),
                             experimental=value != 0)
        if result.get("applied") is not True or result.get("offset_mhz") != value:
            raise ControlFailure(f"NVOC did not acknowledge the {domain} offset write")

    def set_point_offset(self, point, mhz, curve=None):
        curve = curve or self.curve()
        if type(point) is not int or point not in {p.index for p in curve}:
            raise ControlFailure(f"V/F point {point} is not in the graphics segment")
        if not (mhz == 0 or self.authorization.allows("point", mhz)):
            raise ControlFailure(f"V/F point offset {mhz} MHz is outside the authorized envelope")
        result = self._write("set-public-vftable-point-offset", str(point), str(mhz), experimental=mhz != 0)
        if result.get("applied") is not True or result.get("point") != point or result.get("delta_mhz") != mhz:
            raise ControlFailure("NVOC did not acknowledge the V/F point write")

    def reset_curve(self):
        if self._write("reset-public-vftable-offset", experimental=False).get("applied") is not True:
            raise ControlFailure("NVOC did not acknowledge the V/F reset")

    def lock_point(self, point, curve=None):
        curve = curve or self.curve()
        match = next((p for p in curve if p.index == point), None)
        if match is None:
            raise ControlFailure(f"V/F point {point} is not in the graphics segment")
        if not 0 < match.voltage_mv <= self.authorization.max_lock_mv:
            raise ControlFailure(f"Locking {match.voltage_mv} mV exceeds the authorized {self.authorization.max_lock_mv} mV")
        if self._write("set-gpc-volt-lock", str(point), experimental=True).get("applied") is not True:
            raise ControlFailure("NVOC did not acknowledge the voltage-point lock")

    def unlock(self):
        if self._write("reset-public-vftable-gpc-lock", experimental=False).get("applied") is not True:
            raise ControlFailure("NVOC did not acknowledge the voltage-lock reset")

    def lock_mv(self):
        return voltage_lock_mv(self.read("get-status").get("vfp_locks"))


def curve_deltas(curve):
    return {point.index: point.delta_mhz for point in curve if point.delta_mhz}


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
    envelope = Envelope()
    try:
        evidence["pstate_offsets_khz"] = driver.verify_offsets(args.expect_core_mhz, args.expect_memory_mhz)
        if evidence["voltage_boost"].get("voltage_boost_percent") != 0:
            raise ControlFailure("Zero voltage boost could not be verified")
        evidence["gpc_points"] = [point.__dict__ for point in parse_curve(evidence["curve"])]
        for index in range(args.samples):
            sample = driver.status()
            evidence["samples"].append(sample)
            hotspot_seen = any(r.get("hotspot_c") is not None for r in evidence["samples"])
            if fault := telemetry_fault(sample, envelope, require_hotspot=hotspot_seen):
                raise ControlFailure(fault)
            if index + 1 < args.samples:
                time.sleep(args.interval_s)
        driver.verify_offsets(args.expect_core_mhz, args.expect_memory_mhz)
    except (ScanError, KeyboardInterrupt) as exc:
        fault = str(exc) or "Interrupted"
        raise
    finally:
        evidence["fault"] = fault
        utc_file(args.out, evidence)
    print(f"HARDWARE_READBACK evidence saved to {Path(args.out).resolve()}")
