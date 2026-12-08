"""Tests for tools/privacy_check.py (no git or network access needed)."""
import importlib.util
import io
import sys
import unittest
import uuid
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
_spec = importlib.util.spec_from_file_location("privacy_check", ROOT / "tools" / "privacy_check.py")
pc = importlib.util.module_from_spec(_spec)
sys.modules["privacy_check"] = pc
_spec.loader.exec_module(pc)


def kinds(findings):
    return sorted({f.kind for f in findings})


class SyntheticUuidTests(unittest.TestCase):
    def test_placeholders_are_synthetic(self):
        for value in ("GPU-12345678-abcd-1234-abcd-1234567890ab", "GPU-87654321-abcd-1234-abcd-1234567890ab",
                      "GPU-00000000-0000-0000-0000-000000000000", "GPU-ffffffff-ffff-ffff-ffff-ffffffffffff"):
            self.assertTrue(pc.synthetic_uuid(value), value)

    def test_random_uuid_is_flagged(self):
        value = f"GPU-{uuid.UUID(int=0x3F2A9C1B7E4D4A0F8B6C2D9E1F0A7B35)}"
        self.assertFalse(pc.synthetic_uuid(value))
        self.assertEqual(kinds(pc.scan_text(f"uuid = '{value}'", "x.py")), ["gpu_uuid"])

    def test_shortened_uuid_is_flagged_once(self):
        self.assertEqual(kinds(pc.scan_text(f'Source GPU: GPU-{0x3F2A9C1B:08x}…', 'a.md')), ['gpu_uuid_fragment'])
        self.assertEqual(kinds(pc.scan_text(f'GPU-{0x3F2A9C1B:08x} ', 'a.md')), ['gpu_uuid_fragment'])
        full = f"GPU-{uuid.UUID(int=0x3F2A9C1B7E4D4A0F8B6C2D9E1F0A7B35)}"
        self.assertEqual(kinds(pc.scan_text(full, 'a.md')), ['gpu_uuid'])
        for harmless in ('GPU-00000000', 'GPU-12345678…', 'GPU-xxxxxxxx…'):
            self.assertEqual(pc.scan_text(harmless, 'a.md'), [], harmless)


class TextTests(unittest.TestCase):
    def test_home_paths(self):
        self.assertEqual(kinds(pc.scan_text(r"see C:\Users\alice\Downloads\tool.exe", "a.md")), ["home_path"])
        self.assertEqual(kinds(pc.scan_text("/home/bob/.config/x", "a.md")), ["home_path"])
        for harmless in (r"C:\Users\runneradmin\work", r"%USERPROFILE%\Downloads", r"C:\Users\<user>\x",
                         r"C:\Users\Public\Desktop", "splitroot('C:/Users/Barney')"):
            self.assertEqual(pc.scan_text(harmless, "a.md"), [], harmless)

    def test_personal_and_school_email(self):
        self.assertEqual(kinds(pc.scan_text("contact jane.doe@gmail.com", "a.md")), ["personal_email"])
        self.assertEqual(kinds(pc.scan_text("student@cs.someschool.edu", "a.md")), ["personal_email"])
        self.assertEqual(pc.scan_text("123+me@users.noreply.github.com, team@company.com", "a.md"), [])

    def test_mac_sid_key_token(self):
        self.assertEqual(kinds(pc.scan_text("mac 3c:7c:3f:1a:2b:9e", "a")), ["mac_address"])
        self.assertEqual(pc.scan_text("mac 00:00:00:00:00:00", "a"), [])
        self.assertEqual(kinds(pc.scan_text("S-1-5-21-1234567890-2345678901-3456789012-1001", "a")),
                         ["windows_sid"])
        self.assertEqual(kinds(pc.scan_text("-----BEGIN OPENSSH PRIVATE KEY-----", "a")), ["private_key"])
        self.assertEqual(kinds(pc.scan_text("ghp_" + "A" * 36, "a")), ["token"])


class IdentityTests(unittest.TestCase):
    def test_identities(self):
        self.assertEqual(pc.check_identity("12345+someone@users.noreply.github.com", "c"), [])
        self.assertEqual(pc.check_identity("someone@users.noreply.github.com", "c"), [])
        self.assertEqual(pc.check_identity("noreply@anthropic.com", "c"), [])
        self.assertEqual(kinds(pc.check_identity("someone@gmail.com", "c")), ["commit_identity"])
        self.assertEqual(kinds(pc.check_identity("", "c")), ["commit_identity"])


class BlobTests(unittest.TestCase):
    def test_local_data_files(self):
        for name in ("journal.sqlite3", "x.db", "crash.dmp", "run.log", ".env", "id.pem", "settings.local.json"):
            self.assertIn("local_data_file", kinds(pc.scan_blob(b"", name)), name)
        self.assertEqual(pc.scan_blob(b"print('hi')\n", "src/app.py"), [])

    def test_image_metadata(self):
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 8 + b"tEXtAuthor\x00someone"
        self.assertEqual(kinds(pc.scan_blob(png, "shot.png")), ["image_metadata"])
        self.assertEqual(pc.scan_blob(b"\x89PNG\r\n\x1a\n" + b"\x00" * 32, "icon.png"), [])

    def test_binary_utf16_path(self):
        data = b"MZ\x00\x00" + "C:\\Users\\alice\\build\\x.pdb".encode("utf-16-le")
        self.assertIn("home_path", kinds(pc.scan_blob(data, "tool.exe")))

    def test_nested_zip(self):
        inner = io.BytesIO()
        with zipfile.ZipFile(inner, "w") as z:
            z.writestr("notes.md", r"path C:\Users\alice\Desktop\a")
        outer = io.BytesIO()
        with zipfile.ZipFile(outer, "w") as z:
            z.writestr("bundle/inner.zip", inner.getvalue())
            z.writestr("bundle/readme.md", "clean")
        found = pc.scan_zip(outer.getvalue(), "release.zip")
        self.assertEqual([f.where for f in found], ["release.zip!bundle/inner.zip!notes.md"])


    def test_unreadable_pyinstaller_archive_is_reported_not_passed(self):
        # The PyInstaller cookie with garbage after it: the archive cannot be read.
        fake = b"MZ" + bytes(64) + b"MEI" + bytes([12, 11, 10, 11, 14]) + b"garbage" * 4
        outer = io.BytesIO()
        with zipfile.ZipFile(outer, "w") as z:
            z.writestr("oc-optimize/app.exe", fake)
        found = pc.scan_zip(outer.getvalue(), "release.zip")
        self.assertIn("unscanned", kinds(found))


class AllowlistTests(unittest.TestCase):
    def test_digest_and_path_allowlist(self):
        findings = pc.scan_text("a jane.doe@gmail.com", "docs/credits.md")
        self.assertEqual(pc.filter_allowed(findings, ({pc.digest("jane.doe@gmail.com")}, [])), [])
        self.assertEqual(pc.filter_allowed(findings, (set(), ["docs/*.md"])), [])
        self.assertEqual(len(pc.filter_allowed(findings, (set(), []))), 1)

    def test_repo_allowlist_parses(self):
        ids, globs = pc.load_allowlist()
        self.assertTrue(all(len(i) == 16 for i in ids))


if __name__ == "__main__":
    unittest.main()
