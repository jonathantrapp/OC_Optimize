"""Sanitized, read-only diagnostic export for hardware validation reports.

    oc-optimize diagnostic-export --gpu GPU-... --out oc-optimize-diagnostics.json

It records what the validation program needs to judge another NVIDIA GPU
(docs/validation-program.md): identity class, support level and its reasons,
the stock graphics V/F table, current offsets and boost, a short idle
telemetry trace, the native bundle check and the app version.

Nothing is written to the GPU: the NVOC connection is read-only (the guarded
interface runs with OC_OPTIMIZE_GUARDED=read-only and the adapter refuses
writers before starting a process).

Sanitization is by allowlist: only the fields named below leave the machine.
The GPU UUID is replaced by a one-way pseudonym, and the export carries no
host name, user name, path, serial number or PCI bus location. As a final
check the serialized text is searched for the UUID, the user and host names
and the home folder; the export is refused if any appears.
"""

import getpass
import hashlib
import json
import os
import platform
import socket
import sys
import time
from pathlib import Path

from . import __version__
from .devices import classify, device_hex
from .model import ScanError
from .nvoc import INTERFACE, Nvoc, parse_curve, utc_now

SCHEMA = "oc-optimize-diagnostics/1"
INFO_FIELDS = ("name", "codename", "bios_version", "driver_version", "ram_type", "ram_maker",
               "physical_frame_buffer")
SAMPLE_FIELDS = ("core_c", "hotspot_c", "power_draw_w", "power_limit_w", "voltage_mv", "clock_mhz",
                 "memory_clock_mhz", "target_clock_mhz", "pstate", "performance_decrease")


def pseudonym(uuid):
    """A stable, one-way reference so several exports from one card can be
    grouped without revealing its UUID."""
    return "gpu-" + hashlib.sha256(("oc-optimize-diagnostics:" + uuid.lower()).encode()).hexdigest()[:16]


def boot_ref(ref, now=None):
    """A one-way reference to the current boot (so Stage R can require two
    boots) without revealing the boot time: hashed with the GPU pseudonym,
    from the boot time rounded to the minute."""
    now = time.time() if now is None else now
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.WinDLL("kernel32")
        kernel32.GetTickCount64.restype = ctypes.c_uint64
        booted = now - kernel32.GetTickCount64() / 1000
    else:
        booted = now - time.monotonic()
    return "boot-" + hashlib.sha256(f"oc-optimize-boot:{ref}:{round(booted / 60)}".encode()).hexdigest()[:12]


def _identity(info):
    out = {key: info.get(key) for key in INFO_FIELDS if isinstance(info, dict) and key in info}
    if isinstance(info, dict) and isinstance(info.get("arch"), dict):
        out["arch"] = info["arch"]
    return out


def _sample(sample):
    return {key: sample.get(key) for key in SAMPLE_FIELDS}


def _private_strings(uuid):
    """Values that must never appear in an export."""
    values = {uuid, uuid.lower(), uuid.upper(), uuid[4:]}
    for get in (getpass.getuser, socket.gethostname, lambda: os.environ.get("COMPUTERNAME", ""),
                lambda: str(Path.home())):
        try:
            value = get()
        except Exception:  # noqa: BLE001 - a missing name cannot leak
            continue
        if value and len(value) >= 3:
            values.add(value)
    return {v for v in values if v}


def leaks(text, uuid):
    """Private values found in ``text``, also in JSON-escaped form; names
    match as whole words so a short user name does not match inside a word."""
    import re

    found = []
    for value in _private_strings(uuid):
        forms = {value, json.dumps(value)[1:-1]}
        if any(re.search(r"(?<![A-Za-z0-9])" + re.escape(form) + r"(?![A-Za-z0-9])", text, re.IGNORECASE)
               for form in forms):
            found.append(value)
    return sorted(found)


def collect(driver, *, samples=10, interval_s=.5, driver_version=None, native=None, sleep=time.sleep):
    """Read-only collection through an NVOC adapter (``supervised=False``)."""
    if driver.supervised:
        raise ScanError("Diagnostic export needs a read-only NVOC connection")
    info = driver.identity()
    status = driver.status()
    capability = classify(info, status, driver_version=driver_version)
    curve = parse_curve(driver.read("get-public-vftable", "--domain", "gpc"))
    trace = [_sample(status)]
    for _ in range(max(0, samples - 1)):
        sleep(interval_s)
        trace.append(_sample(driver.status()))
    offsets = {}
    for key, read in (("p0_offsets_mhz", driver.offsets),
                      ("voltage_boost", lambda: driver.read("get-public-gpc-rail-volt-boost"))):
        try:
            offsets[key] = read()
        except ScanError as exc:
            offsets[key] = {"error": type(exc).__name__}
    latched = driver.arbiter.latched()
    capability_data = capability.as_dict()
    return {
        "schema": SCHEMA,
        "captured_at": utc_now(),
        "mode": "EMULATED" if driver.emulated else "HARDWARE_READBACK",
        "app": {"version": __version__, "frozen": bool(getattr(sys, "frozen", False)),
                "python": platform.python_version(), "native_interface": INTERFACE},
        "system": {"os": platform.system(), "release": platform.release(), "version": platform.version(),
                   "machine": platform.machine(), "boot_ref": boot_ref(pseudonym(driver.gpu))},
        "native": native or {},
        "gpu": {"ref": pseudonym(driver.gpu), "identity": _identity(info),
                "pci": {"device_id": device_hex(capability.device_id),
                        "subsystem_id": device_hex(capability.subsystem_id)}},
        "support": {key: capability_data[key] for key in (
            "level", "writes_allowed", "architecture", "generation", "chip", "target", "semantics",
            "core_step_mhz", "reasons", "warnings", "envelope", "vram_mib", "ram", "driver")},
        "vf_curve": [point.__dict__ for point in curve],
        "offsets": offsets,
        "telemetry": {"interval_s": interval_s, "samples": trace},
        "safety": {"emergency_stop_latched": latched is not None},
    }


def write(data, out, uuid):
    text = json.dumps(data, indent=2, sort_keys=True, default=str)
    found = leaks(text, uuid)
    if found:
        raise ScanError(f"Diagnostic export refused: it would contain {len(found)} private value(s)")
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text + "\n", encoding="utf-8")
    return out


def command(args):
    """CLI handler: ``diagnostic-export``."""
    from .native import doctor_summary, resolve_tools
    from .nvoc import require_windows

    if not 1 <= args.samples <= 600:
        raise ValueError("Use 1-600 samples")
    prefix = getattr(args, "_prefix", ())
    if not prefix:
        require_windows()
        args.nvoc = args.nvoc or resolve_tools()[0]
    driver = Nvoc(args.nvoc, args.gpu, prefix=prefix)
    data = collect(driver, samples=args.samples, driver_version=args.driver,
                   native=doctor_summary() if not prefix else {"emulated": True})
    path = write(data, args.out, driver.gpu)
    level = data["support"]["level"]
    print(f"{data['mode']} diagnostics for {data['gpu']['identity'].get('name', 'GPU')} ({level}) "
          f"written to {path.resolve().name}")
    print("Contains no GPU UUID, serial number, user name, host name or path. Review it before sharing.")
