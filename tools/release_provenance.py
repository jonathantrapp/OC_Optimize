"""Release candidate provenance: record it, verify it, never replace a release.

A candidate is one zip with a recorded source commit, version and SHA-256. The
same bytes go from "built" to "verified" to "published"; nothing rebuilds in
between, and a version that already has a release is never published again.

  make <dir> --commit SHA [--version V] [--run-id ID]
      Write <dir>/provenance.json for <dir>/oc-optimize-windows-x64.zip.
  verify <dir> [--commit SHA] [--version V] [--sha256 HEX]
      Check SHA256SUMS, provenance.json and the zip agree, and match the
      expectations given. Exit 1 with the reasons otherwise.
  check-unreleased --version V [--releases-json FILE]
      Refuse when a release or tag for this version already exists (with or
      without the "v" prefix). FILE is `gh release list --json tagName` output
      plus any existing tags as {"tagName": ...} entries; "-" reads stdin.

Standard library only (runs on CI runners and in a plain Python).
"""

import argparse
import hashlib
import json
import re
import sys
from pathlib import Path

ZIP = "oc-optimize-windows-x64.zip"
SCHEMA = "oc-optimize-provenance/1"
HEX40 = re.compile(r"^[0-9a-f]{40}$")
HEX64 = re.compile(r"^[0-9a-f]{64}$")


def sha256(path):
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def source_version(root):
    text = (Path(root) / "oc_optimize" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'__version__\s*=\s*"([^"]+)"', text)
    if not match:
        raise SystemExit("oc_optimize/__init__.py has no __version__")
    return match.group(1)


def read_sums(path):
    sums = {}
    for line in Path(path).read_text(encoding="ascii").splitlines():
        if not line.strip():
            continue
        match = re.match(r"^([0-9a-f]{64}) [ *](.+)$", line)
        if not match:
            raise ValueError(f"SHA256SUMS line not in sha256sum format: {line!r}")
        sums[match.group(2)] = match.group(1)
    return sums


def make(folder, commit, version, run_id=None):
    folder = Path(folder)
    if not HEX40.match(commit or ""):
        raise SystemExit(f"--commit must be a full 40-character commit id, got {commit!r}")
    zip_path = folder / ZIP
    record = {
        "schema": SCHEMA,
        "version": version,
        "commit": commit,
        "artifact": {"name": ZIP, "sha256": sha256(zip_path), "size": zip_path.stat().st_size},
    }
    if run_id:
        record["ci_run_id"] = str(run_id)
    (folder / "provenance.json").write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8", newline="\n")
    return record


def verify(folder, commit=None, version=None, expected_sha256=None):
    """Return a list of problems (empty when the candidate is consistent)."""
    folder = Path(folder)
    problems = []
    zip_path = folder / ZIP
    if not zip_path.is_file():
        return [f"{ZIP} is missing"]
    actual = sha256(zip_path)
    try:
        sums = read_sums(folder / "SHA256SUMS")
    except (OSError, ValueError) as exc:
        sums = {}
        problems.append(f"SHA256SUMS unreadable: {exc}")
    if sums and sums.get(ZIP) != actual:
        problems.append(f"SHA256SUMS lists {sums.get(ZIP)} for {ZIP}; the file is {actual}")
    try:
        record = json.loads((folder / "provenance.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return problems + [f"provenance.json unreadable: {exc}"]
    if record.get("schema") != SCHEMA:
        problems.append(f"provenance schema {record.get('schema')!r}, expected {SCHEMA!r}")
    artifact = record.get("artifact") or {}
    if artifact.get("sha256") != actual:
        problems.append(f"provenance records {artifact.get('sha256')} for {ZIP}; the file is {actual}")
    if artifact.get("size") != zip_path.stat().st_size:
        problems.append("provenance size does not match the zip")
    if not HEX40.match(str(record.get("commit", ""))):
        problems.append(f"provenance commit {record.get('commit')!r} is not a full commit id")
    if commit and record.get("commit") != commit:
        problems.append(f"built from {record.get('commit')}, expected {commit}")
    if version and record.get("version") != version:
        problems.append(f"version {record.get('version')!r}, expected {version!r}")
    if expected_sha256:
        if not HEX64.match(expected_sha256):
            problems.append(f"expected SHA-256 {expected_sha256!r} is not 64 lowercase hex digits")
        elif actual != expected_sha256:
            problems.append(f"zip is {actual}, the approved candidate is {expected_sha256}")
    return problems


def existing_release(version, entries):
    """The tag (with or without "v") that already exists for ``version``, or None."""
    names = {str(entry.get("tagName", "")) for entry in entries}
    for tag in (version, f"v{version}"):
        if tag in names:
            return tag
    return None


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    m = sub.add_parser("make")
    m.add_argument("folder")
    m.add_argument("--commit", required=True)
    m.add_argument("--version")
    m.add_argument("--source", default=str(Path(__file__).resolve().parents[1]))
    m.add_argument("--run-id")
    v = sub.add_parser("verify")
    v.add_argument("folder")
    v.add_argument("--commit")
    v.add_argument("--version")
    v.add_argument("--sha256")
    c = sub.add_parser("check-unreleased")
    c.add_argument("--version", required=True)
    c.add_argument("--releases-json", default="-")
    args = parser.parse_args(argv)
    if args.command == "make":
        record = make(args.folder, args.commit, args.version or source_version(args.source), args.run_id)
        print(json.dumps(record, indent=2))
        return 0
    if args.command == "verify":
        problems = verify(args.folder, args.commit, args.version, args.sha256)
        for problem in problems:
            print(f"provenance: {problem}", file=sys.stderr)
        if not problems:
            print("provenance: candidate consistent")
        return 1 if problems else 0
    text = sys.stdin.read() if args.releases_json == "-" else Path(args.releases_json).read_text(encoding="utf-8")
    tag = existing_release(args.version, json.loads(text or "[]"))
    if tag:
        print(f"provenance: {args.version} is already released or tagged as {tag}; a published version is "
              "never replaced. Use a new version.", file=sys.stderr)
        return 1
    print(f"provenance: no release or tag for {args.version}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
