"""Locate and verify the bundled native tools. Read-only; never touches a GPU."""

import hashlib
import json
import os
import platform
import re
import subprocess
import sys
from pathlib import Path

from .model import ScanError
from .nvoc import INTERFACE, UPSTREAM

NVOC_NAMES = ("nvoc-cli.exe", "nvoc-cli")
STRESSOR_NAMES = ("cli-stressor-cuda-rs.exe", "cli-stressor-cuda-rs")
SHA256 = re.compile(r"[0-9a-f]{64}")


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
    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        problems.append("manifest lists no files")
        files = {}
    names = set(files)
    if not names & set(NVOC_NAMES):
        problems.append("manifest does not cover the nvoc-cli executable")
    if not names & set(STRESSOR_NAMES):
        problems.append("manifest does not cover the stressor executable")
    for name, expected in files.items():
        relative = Path(str(name))
        if (not isinstance(name, str) or relative.is_absolute() or ".." in relative.parts
                or len(relative.parts) != 1 or "\\" in name or ":" in name):
            problems.append(f"manifest entry {name!r} is not a plain file name")
            continue
        if not isinstance(expected, str) or not SHA256.fullmatch(expected):
            problems.append(f"{name} has no valid SHA-256 in the manifest")
            continue
        path = Path(folder) / name
        if not path.is_file():
            problems.append(f"{name} is missing")
        elif sha256(path) != expected:
            problems.append(f"{name} failed SHA-256 verification")
    for name in (*NVOC_NAMES, *STRESSOR_NAMES):
        if (Path(folder) / name).is_file() and name not in names:
            problems.append(f"{name} is present but not covered by the manifest")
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


def doctor_summary():
    """The doctor's verdict without paths or problem text (for exports)."""
    folder, nvoc, _stressor = find_native()
    if not folder:
        return {"found": False, "manifest_ok": False, "interface_ok": False}
    check = verify_manifest(folder)
    try:
        from .nvoc import SUBPROCESS_FLAGS

        marker = subprocess.run([str(nvoc), "--oc-optimize-interface"], capture_output=True, text=True,
                                timeout=10, check=False, creationflags=SUBPROCESS_FLAGS).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        marker = ""
    return {"found": True, "manifest_ok": check["ok"], "problem_count": len(check["problems"]),
            "interface_ok": marker == INTERFACE}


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
            from .nvoc import SUBPROCESS_FLAGS

            marker = subprocess.run([str(nvoc), "--oc-optimize-interface"], capture_output=True, text=True,
                                    timeout=10, check=False, creationflags=SUBPROCESS_FLAGS).stdout.strip()
        except (OSError, subprocess.TimeoutExpired) as exc:
            marker = f"unavailable: {exc}"
        report["native"]["interface"] = marker
        report["native"]["interface_ok"] = marker == INTERFACE
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.json).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2))
    print("Doctor is read-only. Hardware experiments additionally require the supervised integration test.")
