"""Locate and verify the bundled native tools. Read-only; never touches a GPU."""

import hashlib
import json
import os
import platform
import subprocess
import sys
from pathlib import Path

from .model import ScanError
from .nvoc import INTERFACE, UPSTREAM

NVOC_NAMES = ("nvoc-cli.exe", "nvoc-cli")
STRESSOR_NAMES = ("cli-stressor-cuda-rs.exe", "cli-stressor-cuda-rs")


def candidate_dirs():
    if env := os.environ.get("OC_OPTIMIZE_NATIVE"):
        yield Path(env)
    if getattr(sys, "frozen", False):
        yield Path(sys.executable).resolve().parent.parent / "native"
    root = Path(__file__).resolve().parent.parent
    yield root / "dist" / "bundle" / "native"
    yield root / "dist" / "oc-optimize-native"
    if local := os.environ.get("LOCALAPPDATA"):
        yield Path(local) / "Programs" / "OC_Optimize" / "native"


def find_native():
    for folder in candidate_dirs():
        nvoc = next((folder / name for name in NVOC_NAMES if (folder / name).is_file()), None)
        stressor = next((folder / name for name in STRESSOR_NAMES if (folder / name).is_file()), None)
        if nvoc:
            return folder, nvoc, stressor
    return None, None, None


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def verify_manifest(folder):
    manifest_path = Path(folder) / "manifest.json"
    if not manifest_path.is_file():
        return {"present": False, "ok": False, "problems": ["manifest.json is missing"]}
    manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
    problems = []
    if manifest.get("interface") != INTERFACE:
        problems.append(f"manifest interface {manifest.get('interface')!r} differs from {INTERFACE!r}")
    if manifest.get("upstream_commit") != UPSTREAM:
        problems.append("manifest upstream commit differs from the pinned commit")
    for name, expected in (manifest.get("files") or {}).items():
        path = Path(folder) / name
        if not path.is_file():
            problems.append(f"{name} is missing")
        elif sha256(path) != expected:
            problems.append(f"{name} failed SHA-256 verification")
    return {"present": True, "ok": not problems, "problems": problems, "manifest": manifest}


def resolve_tools(nvoc=None, stressor=None):
    """Explicit paths win; otherwise use a verified installed bundle."""
    if nvoc is not None and (stressor is not None):
        return Path(nvoc), Path(stressor)
    folder, found_nvoc, found_stressor = find_native()
    if folder is None:
        raise ScanError("Native tools not found. Install the bundle (scripts/install.ps1) or pass --nvoc/--stressor.")
    check = verify_manifest(folder)
    if not check["ok"]:
        raise ScanError("Installed native bundle failed verification: " + "; ".join(check["problems"]))
    return Path(nvoc or found_nvoc), Path(stressor or found_stressor) if (stressor or found_stressor) else None


def doctor(args):
    folder, nvoc, stressor = find_native()
    report = {
        "platform": {"system": platform.system(), "machine": platform.machine(), "python": sys.version.split()[0],
                     "frozen": bool(getattr(sys, "frozen", False))},
        "hardware_capable": platform.system() == "Windows" and platform.machine().upper() in ("AMD64", "X86_64"),
        "native": {"folder": str(folder) if folder else None, "nvoc": str(nvoc) if nvoc else None,
                   "stressor": str(stressor) if stressor else None, "interface_ok": False},
    }
    if folder:
        check = verify_manifest(folder)
        report["native"]["manifest_ok"] = check["ok"]
        report["native"]["problems"] = check["problems"]
        try:
            marker = subprocess.run([str(nvoc), "--oc-optimize-interface"], capture_output=True, text=True,
                                    timeout=10, check=False).stdout.strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            marker = f"unavailable: {exc}"
        report["native"]["interface"] = marker
        report["native"]["interface_ok"] = marker == INTERFACE
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    print("Doctor is read-only. Hardware experiments additionally require the supervised integration test.")
