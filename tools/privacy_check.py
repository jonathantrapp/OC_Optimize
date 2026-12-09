"""Privacy and secret-shape checks for commits, staged changes and release archives.

Complements Gitleaks (which owns credential detection). This script looks for the
personal data a public hardware-tuning repository tends to leak:

* commit identities that are not GitHub no-reply addresses
* home-folder paths that reveal a Windows or Unix account name
* real (non-synthetic) NVIDIA GPU UUIDs, MAC addresses, Windows SIDs
* personal webmail or school addresses in file content
* private-key headers and common token prefixes
* local data files (databases, journals, dumps, logs, env files, keys)
* images carrying EXIF/XMP/text metadata

Findings are printed masked; values never appear in full. Known-harmless values
are allowlisted by SHA-256 prefix in ``.privacy-allowlist`` (never the value).

Usage:
  python tools/privacy_check.py --staged             # pre-commit hook
  python tools/privacy_check.py --range REV_RANGE    # CI (e.g. HEAD, or A..B)
  python tools/privacy_check.py --archive FILE.zip   # release gate
  python tools/privacy_check.py --hash VALUE         # print an allowlist entry
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import io
import os
import re
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ALLOWLIST = ROOT / ".privacy-allowlist"

NOREPLY = re.compile(
    r"(?i)^([0-9]+\+)?[a-z0-9-]+@users\.noreply\.github\.com$|^noreply@(github|anthropic)\.com$"
)
GENERIC_HOME = {
    "runneradmin", "runner", "public", "default", "default user", "all users", "user", "username",
    "<user>", "<username>", "%username%", "$env:username", "you", "me", "name", "someone", "example",
    "admin", "administrator", "vagrant", "docker", "root", "home", "...",
}
TEXT_RX = {
    "home_path": re.compile(
        r"(?i)(?:[A-Z]:[\\/]{1,2}(?:Users|Documents and Settings)[\\/]{1,2}|/(?:home|Users)/)"
        r"([^\\/\s\"'<>|*?:]{1,40})(?=[\\/])"
    ),
    "gpu_uuid": re.compile(r"GPU-[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"),
    # A shortened UUID ("GPU-1234abcd…") still identifies the card to anyone holding the full one.
    "gpu_uuid_fragment": re.compile(r"GPU-[0-9a-fA-F]{8}(?![0-9a-fA-F]|-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-)"),
    "mac_address": re.compile(r"(?<![0-9A-Fa-f:-])(?:[0-9A-Fa-f]{2}([:-]))(?:[0-9A-Fa-f]{2}\1){4}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:-])"),
    "windows_sid": re.compile(r"S-1-5-21-\d{6,10}-\d{6,10}-\d{6,10}(?:-\d+)?"),
    "personal_email": re.compile(
        r"(?i)\b[a-z0-9._%+-]+@(?:gmail|googlemail|outlook|hotmail|live|yahoo|icloud|me|aol|proton|protonmail|gmx|mail)\.[a-z.]{2,6}\b"
        r"|\b[a-z0-9._%+-]+@(?:[a-z0-9-]+\.)*[a-z0-9-]+\.edu\b"
    ),
    "private_key": re.compile(r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED |PGP )?PRIVATE KEY(?: BLOCK)?-----"),
    "token": re.compile(
        r"\b(?:gh[pousr]_[A-Za-z0-9]{36,}|github_pat_[A-Za-z0-9_]{40,}|sk-ant-[A-Za-z0-9_-]{20,}"
        r"|AKIA[0-9A-Z]{16}|xox[abprs]-[A-Za-z0-9-]{10,}|AIza[0-9A-Za-z_-]{35})"
    ),
}
# Checks that are too noisy inside compiled binaries; there only identity-revealing ones run.
BINARY_KINDS = ("home_path", "gpu_uuid", "windows_sid", "personal_email", "private_key", "token")
BINARY_EXT = (".exe", ".dll", ".pyd", ".so", ".pyc", ".bin", ".pyz")
FORBIDDEN_FILES = (
    "*.db", "*.sqlite", "*.sqlite3", "*.sqlite3-*", "*.db-journal", "*.db-wal", "*.db-shm",
    "*.dmp", "*.mdmp", "*.hdmp", "*.log", ".env", ".env.*", "*.pem", "*.key", "*.pfx", "*.p12",
    "id_rsa", "id_ed25519", "*.kdbx", "*.har", "settings.local.json", "*.jsonl",
)
IMAGE_EXT = (".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".heic", ".gif")
IMAGE_META = (b"Exif\x00", b"tEXt", b"iTXt", b"zTXt", b"eXIf", b"<x:xmpmeta", b"http://ns.adobe.com/xap/")


@dataclass(frozen=True)
class Finding:
    kind: str
    where: str
    value: str = ""

    def masked(self) -> str:
        if not self.value:
            return f"{self.kind:16} {self.where}"
        v = self.value
        return f"{self.kind:16} {self.where}  [{v[:3]}…, {len(v)} chars, id {digest(v)}]"


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "replace")).hexdigest()[:16]


def load_allowlist(path: Path = ALLOWLIST) -> tuple[set[str], list[str]]:
    """Return (value digests, path globs). Lines: 'sha256:<16 hex>' or 'path:<glob>'."""
    ids, globs = set(), []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.split("#", 1)[0].strip()
            if line.startswith("sha256:"):
                ids.add(line[7:23].lower())
            elif line.startswith("path:"):
                globs.append(line[5:].strip())
    return ids, globs


def synthetic_uuid(uuid: str) -> bool:
    """Placeholder UUIDs are made of runs (1234, abcd, 8765, 0000) rather than random hex."""
    hexes = uuid[4:].replace("-", "").lower()
    if len(set(hexes)) <= 4:
        return True
    steps = sum(1 for a, b in zip(hexes, hexes[1:]) if (int(b, 16) - int(a, 16)) % 16 in (0, 1, 15))
    return steps >= 0.6 * (len(hexes) - 1)


def scan_text(text: str, where: str, kinds=tuple(TEXT_RX)) -> list[Finding]:
    found = []
    for kind in kinds:
        for m in TEXT_RX[kind].finditer(text):
            value = m.group(0)
            if kind == "home_path":
                name = m.group(1).strip().lower()
                if name in GENERIC_HOME or name.startswith(("%", "$", "<", "{")):
                    continue
            elif kind in ("gpu_uuid", "gpu_uuid_fragment") and synthetic_uuid(value):
                continue
            elif kind == "mac_address":
                octets = re.split(r"[:-]", value.lower())
                if len(set(octets)) <= 2 or value.lower().startswith(("00:00:5e", "00-00-5e")):
                    continue
            elif kind == "personal_email" and value.lower().endswith(("@example.edu",)):
                continue
            found.append(Finding(kind, where, value))
    return found


def scan_blob(data: bytes, where: str) -> list[Finding]:
    name = where.rsplit("!", 1)[-1].rsplit(":", 1)[-1]
    base = os.path.basename(name).lower()
    found = []
    if any(fnmatch.fnmatch(base, pat) for pat in FORBIDDEN_FILES):
        found.append(Finding("local_data_file", where))
    if base.endswith(IMAGE_EXT) and any(marker in data for marker in IMAGE_META):
        found.append(Finding("image_metadata", where))
    if base.endswith(".zip"):
        return found  # archives are scanned member by member (scan_zip recurses into them)
    if base.endswith(BINARY_EXT) or b"\x00" in data[:8192]:
        text = data.decode("latin-1")
        found += scan_text(text, where, BINARY_KINDS)
        found += scan_text(data.replace(b"\x00", b"").decode("latin-1"), where + " (utf16)", BINARY_KINDS)
    elif not base.endswith(IMAGE_EXT):
        found += scan_text(data.decode("utf-8", "replace"), where)
    return found


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True, text=True,
                          encoding="utf-8", errors="replace").stdout


def git_bytes(*args: str) -> bytes:
    return subprocess.run(["git", *args], cwd=ROOT, check=True, capture_output=True).stdout


def check_identity(email: str, where: str) -> list[Finding]:
    email = email.strip().strip("<>")
    return [] if NOREPLY.match(email) else [Finding("commit_identity", where, email)]


def scan_staged() -> list[Finding]:
    found = []
    for var in ("GIT_AUTHOR_IDENT", "GIT_COMMITTER_IDENT"):
        try:
            ident = git("var", var)
        except subprocess.CalledProcessError:
            ident = ""  # no user.email configured: reported below as an empty identity
        m = re.search(r"<([^>]*)>", ident)
        found += check_identity(m.group(1) if m else "", f"{var.lower()} (git config user.email)")
    for path in git("diff", "--cached", "--name-only", "--diff-filter=ACMR", "-z").split("\0"):
        if path:
            data = git_bytes("show", f":{path}")
            found += scan_blob(data, path)
            if path.lower().endswith(".zip"):
                found += scan_zip(data, path)
    return found


def scan_range(rev_range: str) -> list[Finding]:
    found = []
    for line in git("log", "--format=%h%x00%ae%x00%ce", rev_range).splitlines():
        sha, author, committer = line.split("\0")
        found += check_identity(author, f"commit {sha} author")
        found += check_identity(committer, f"commit {sha} committer")
    for line in git("for-each-ref", "refs/tags", "--format=%(refname:short)%00%(taggeremail)").splitlines():
        tag, email = line.split("\0")
        if email:
            found += check_identity(email, f"tag {tag} tagger")
    seen = set()
    for line in git("log", "--format=%h", rev_range).splitlines():
        for entry in git("ls-tree", "-r", "-z", line).split("\0"):
            if not entry:
                continue
            meta, path = entry.split("\t", 1)
            blob = meta.split()[2]
            if blob in seen:
                continue
            seen.add(blob)
            data = git_bytes("cat-file", "blob", blob)
            found += scan_blob(data, f"{path} (blob {blob[:8]})")
            if path.lower().endswith(".zip"):
                found += scan_zip(data, f"{path} (blob {blob[:8]})")
    for line in git("log", "--format=%h%x00%B%x1e", rev_range).split("\x1e"):
        if "\0" in line:
            sha, body = line.strip().split("\0", 1)
            found += scan_text(body, f"commit {sha} message")
    return found


def scan_zip(data: bytes | str, label: str, depth: int = 0) -> list[Finding]:
    found = []
    with zipfile.ZipFile(io.BytesIO(data) if isinstance(data, bytes) else data) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            content = archive.read(info)
            where = f"{label}!{info.filename}"
            found += scan_blob(content, where)
            lower = info.filename.lower()
            if lower.endswith(".zip") and depth < 3:
                found += scan_zip(content, where, depth + 1)
            elif lower.endswith(".exe") and b"MEI\x0c\x0b\x0a\x0b\x0e" in content:
                found += scan_pyinstaller(content, where)
    return found


SCANNED = {"pyinstaller_entries": 0, "pyz_modules": 0}


def scan_pyinstaller(content: bytes, where: str) -> list[Finding]:
    """Scan every entry of a PyInstaller executable, including each PYZ module.
    Anything that cannot be read is reported as ``unscanned``, never passed."""
    try:
        from PyInstaller.archive.readers import CArchiveReader, ZlibArchiveReader
    except ImportError:
        return [Finding("unscanned", where + " (install pyinstaller to read the PYZ)")]
    found = []
    with tempfile.TemporaryDirectory() as tmp:
        exe = Path(tmp, "app.exe")
        exe.write_bytes(content)
        try:
            carchive = CArchiveReader(str(exe))
        except Exception as exc:  # noqa: BLE001 - any failure is a finding
            return [Finding("unscanned", f"{where} (archive unreadable: {type(exc).__name__})")]
        for name in carchive.toc:
            try:
                entry = carchive.extract(name)
            except Exception as exc:  # noqa: BLE001
                found.append(Finding("unscanned", f"{where}!{name} ({type(exc).__name__})"))
                continue
            if entry is None:
                found.append(Finding("unscanned", f"{where}!{name} (no data)"))
                continue
            SCANNED["pyinstaller_entries"] += 1
            found += scan_blob(entry, f"{where}!{name}")
            if name.startswith("PYZ"):
                pyz = Path(tmp, "app.pyz")
                pyz.write_bytes(entry)
                try:
                    reader = ZlibArchiveReader(str(pyz))
                except Exception as exc:  # noqa: BLE001
                    found.append(Finding("unscanned", f"{where}!{name} (PYZ unreadable: {type(exc).__name__})"))
                    continue
                for module in reader.toc:
                    try:
                        try:
                            code = reader.extract(module, raw=True)
                        except TypeError:
                            code = reader.extract(module)
                    except Exception as exc:  # noqa: BLE001
                        found.append(Finding("unscanned", f"{where}!PYZ:{module} ({type(exc).__name__})"))
                        continue
                    if isinstance(code, tuple):
                        code = code[1]
                    if not isinstance(code, bytes):
                        found.append(Finding("unscanned", f"{where}!PYZ:{module} (not bytes)"))
                        continue
                    SCANNED["pyz_modules"] += 1
                    found += scan_blob(code, f"{where}!PYZ:{module}.pyc")
    return found


def filter_allowed(findings: list[Finding], allowlist=None) -> list[Finding]:
    ids, globs = allowlist if allowlist is not None else load_allowlist()
    kept = []
    for f in findings:
        path = f.where.split(" (blob")[0].split("!")[-1]
        if f.value and digest(f.value) in ids:
            continue
        if any(fnmatch.fnmatch(path, g) for g in globs):
            continue
        kept.append(f)
    return list(dict.fromkeys(kept))


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--staged", action="store_true")
    mode.add_argument("--range", metavar="REVS")
    mode.add_argument("--archive", nargs="+", metavar="ZIP")
    mode.add_argument("--hash", metavar="VALUE", help="print the allowlist line for a known-harmless value")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    if args.hash:
        print(f"sha256:{digest(args.hash)}")
        return 0
    if args.staged:
        findings = scan_staged()
    elif args.range:
        findings = scan_range(args.range)
    else:
        findings = [f for path in args.archive for f in scan_zip(path, os.path.basename(path))]
        if SCANNED["pyinstaller_entries"]:
            print(f"privacy_check: read {SCANNED['pyinstaller_entries']} PyInstaller archive entries and "
                  f"{SCANNED['pyz_modules']} PYZ modules")
    findings = filter_allowed(findings)
    for f in findings:
        print(f.masked())
    if findings:
        print(f"\nprivacy_check: {len(findings)} finding(s). Remove the data, or allowlist a harmless value "
              "with: python tools/privacy_check.py --hash '<value>' >> .privacy-allowlist", file=sys.stderr)
        return 1
    print("privacy_check: clean")
    return 0


if __name__ == "__main__":
    sys.exit(main())
