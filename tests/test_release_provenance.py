"""Release provenance and the publication workflow's guarantees.

A published version is never rebuilt or replaced; the bytes that were verified
are the bytes that are published."""

import hashlib
import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import release_provenance as rp  # noqa: E402

WORKFLOWS = ROOT / ".github" / "workflows"
COMMIT = "0123456789abcdef0123456789abcdef01234567"


class CandidateCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)
        self.zip = self.dir / rp.ZIP
        self.zip.write_bytes(b"PK\x05\x06" + bytes(18))
        digest = hashlib.sha256(self.zip.read_bytes()).hexdigest()
        (self.dir / "SHA256SUMS").write_text(f"{digest}  {rp.ZIP}\n", encoding="ascii")
        self.digest = digest
        rp.make(self.dir, COMMIT, "0.2.0-alpha.2", run_id=42)


class ProvenanceTests(CandidateCase):
    def test_a_consistent_candidate_verifies(self):
        self.assertEqual(rp.verify(self.dir, COMMIT, "0.2.0-alpha.2", self.digest), [])
        record = json.loads((self.dir / "provenance.json").read_text())
        self.assertEqual(record["artifact"]["sha256"], self.digest)
        self.assertEqual(record["ci_run_id"], "42")

    def test_rebuilt_or_altered_bytes_are_refused(self):
        self.zip.write_bytes(self.zip.read_bytes() + b"x")
        problems = rp.verify(self.dir, COMMIT, "0.2.0-alpha.2", self.digest)
        self.assertTrue(any("SHA256SUMS" in p for p in problems))
        self.assertTrue(any("provenance records" in p for p in problems))
        self.assertTrue(any("approved candidate" in p for p in problems))

    def test_wrong_commit_version_or_hash_is_refused(self):
        self.assertTrue(rp.verify(self.dir, commit="f" * 40))
        self.assertTrue(rp.verify(self.dir, version="0.2.0-alpha.1"))
        self.assertTrue(rp.verify(self.dir, expected_sha256="0" * 64))
        self.assertTrue(rp.verify(self.dir, expected_sha256="not-a-hash"))

    def test_missing_or_corrupt_records_are_refused(self):
        (self.dir / "provenance.json").write_text("{")
        self.assertTrue(rp.verify(self.dir))
        rp.make(self.dir, COMMIT, "0.2.0-alpha.2")
        (self.dir / "SHA256SUMS").write_text("garbage\n")
        self.assertTrue(rp.verify(self.dir))
        self.zip.unlink()
        self.assertEqual(rp.verify(self.dir), [f"{rp.ZIP} is missing"])

    def test_make_needs_a_full_commit_id(self):
        with self.assertRaises(SystemExit):
            rp.make(self.dir, "abc123", "0.2.0-alpha.2")

    def test_command_line_exit_codes(self):
        tool = str(ROOT / "tools" / "release_provenance.py")
        ok = subprocess.run([sys.executable, tool, "verify", str(self.dir), "--sha256", self.digest],
                            capture_output=True, text=True)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        bad = subprocess.run([sys.executable, tool, "verify", str(self.dir), "--sha256", "0" * 64],
                             capture_output=True, text=True)
        self.assertEqual(bad.returncode, 1)


class NeverReplaceTests(unittest.TestCase):
    def test_existing_release_or_tag_with_or_without_v_is_refused(self):
        published = [{"tagName": "0.2.0-alpha.1"}, {"tagName": "v0.1.0-alpha.6"}]
        self.assertEqual(rp.existing_release("0.2.0-alpha.1", published), "0.2.0-alpha.1")
        self.assertEqual(rp.existing_release("0.1.0-alpha.6", published), "v0.1.0-alpha.6")
        self.assertIsNone(rp.existing_release("0.2.0-alpha.2", published))

    def test_check_unreleased_command(self):
        tool = str(ROOT / "tools" / "release_provenance.py")
        listing = json.dumps([{"tagName": "0.2.0-alpha.1"}])
        refused = subprocess.run([sys.executable, tool, "check-unreleased", "--version", "0.2.0-alpha.1"],
                                 input=listing, capture_output=True, text=True)
        self.assertEqual(refused.returncode, 1)
        self.assertIn("never replaced", refused.stderr)
        allowed = subprocess.run([sys.executable, tool, "check-unreleased", "--version", "0.2.0-alpha.2"],
                                 input=listing, capture_output=True, text=True)
        self.assertEqual(allowed.returncode, 0, allowed.stderr)


def _on_block(text):
    match = re.search(r"^on:\n((?:[ #].*\n|\n)*)", text, re.M)
    return match.group(1) if match else ""


class WorkflowGuaranteeTests(unittest.TestCase):
    def setUp(self):
        self.ci = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
        self.release = (WORKFLOWS / "release.yml").read_text(encoding="utf-8")

    def test_no_workflow_replaces_release_assets(self):
        for path in WORKFLOWS.glob("*.yml"):
            self.assertNotIn("--clobber", path.read_text(encoding="utf-8"), path.name)

    def test_verification_never_publishes_and_tags_do_not_rebuild(self):
        triggers = _on_block(self.ci)
        self.assertNotRegex(triggers, r"\btags:")
        self.assertNotRegex(triggers, r"^\s*release:", "a release event must not start a build")
        self.assertNotIn("gh release", self.ci)
        self.assertNotIn("contents: write", self.ci)

    def test_publication_is_manual_and_never_builds(self):
        triggers = [line.strip() for line in _on_block(self.release).splitlines()
                    if re.match(r"^  \S", line)]
        self.assertEqual(triggers, ["workflow_dispatch:"])
        for builder in ("build-windows.ps1", "PyInstaller --", "oc-optimize.spec", "build-native"):
            self.assertNotIn(builder, self.release)
        self.assertIn("release_provenance.py verify candidate", self.release)
        self.assertIn("check-unreleased", self.release)
        self.assertIn("--draft", self.release)
        self.assertIn("run-id: ${{ inputs.run_id }}", self.release)

    def test_inputs_reach_shell_only_through_environment_variables(self):
        for line in self.release.splitlines():
            if "${{ inputs." in line:
                self.assertRegex(line.strip(), r"^(ref|run-id|[A-Z0-9_]+):",
                                 f"input interpolated into a script: {line.strip()}")

    def test_every_action_is_pinned_to_a_commit(self):
        for path in WORKFLOWS.glob("*.yml"):
            for line in path.read_text(encoding="utf-8").splitlines():
                match = re.search(r"uses:\s*([^\s#]+)", line)
                if match:
                    self.assertRegex(match.group(1), r"@[0-9a-f]{40}$", f"{path.name}: {line.strip()}")

    def test_candidate_artifact_carries_provenance(self):
        self.assertIn("dist/provenance.json", self.ci)
        self.assertIn("-Commit $env:GITHUB_SHA", self.ci)
        self.assertIn("retention-days:", self.ci)


if __name__ == "__main__":
    unittest.main()
