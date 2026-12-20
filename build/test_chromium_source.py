"""Regression checks for the Chromium source pin and isolated patch replay."""

import hashlib
import importlib.util
import os
from pathlib import Path
import subprocess
import tempfile
import unittest


spec = importlib.util.spec_from_file_location(
    "verify_source", Path(__file__).with_name("verify-chromium-source.py"))
verify = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verify)


def patch_files(patch_text: str) -> list[str]:
    files = []
    for line in patch_text.splitlines():
        if line.startswith("diff --git a/"):
            # "diff --git a/<path> b/<path>" works for both text and GIT binary patches.
            rest = line[len("diff --git a/"):]
            mid = (len(rest) - 3) // 2
            if rest[mid:mid + 3] == " b/" and rest[:mid] == rest[mid + 3:]:
                files.append(rest[:mid])
    return files


class SourceInputsTests(unittest.TestCase):
    def test_netlog_default_matches_pinned_service_manifest(self):
        module = importlib.util.spec_from_file_location(
            "netlog", Path(__file__).with_name("verify-google-service-netlog.py"))
        netlog = importlib.util.module_from_spec(module)
        module.loader.exec_module(netlog)
        snapshot = verify.verify_inputs()
        self.assertEqual(netlog.DEFAULT_MANIFEST, verify.TOOLS / snapshot["service_manifest"])

    def test_pinned_patch_covers_the_snapshot(self):
        snapshot = verify.verify_inputs()
        patch = (verify.TOOLS / snapshot["patch"]).read_text(encoding="utf-8")
        files = patch_files(patch)
        self.assertCountEqual(files, snapshot["affected_files_sha256"])

    def test_macos_pinned_patches_cover_the_macos_snapshot(self):
        snapshot = verify.verify_inputs("macos")
        files = set()
        for rel in snapshot["patches"]:
            patch = (verify.TOOLS / rel).read_text(encoding="utf-8")
            files.update(patch_files(patch))
        self.assertEqual(files, set(snapshot["affected_files_sha256"]))


class ReplayTests(unittest.TestCase):
    def git(self, *args):
        return subprocess.check_output(
            ["git.exe" if os.name == "nt" else "git", *args], cwd=self.root)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.git("init", "-q")
        self.git("config", "core.autocrlf", "false")
        (self.root / "chrome").mkdir()
        (self.root / "chrome/VERSION").write_bytes(
            b"MAJOR=1\nMINOR=2\nBUILD=3\nPATCH=4\n")
        self.git("add", "chrome/VERSION")
        base = self.git("write-tree").decode().strip()
        (self.root / "change").write_bytes(b"BYOD\n")
        self.git("add", "change")
        patch = self.root / "local.patch"
        patch.write_bytes(self.git("diff", "--cached", "--binary", base))
        self.snapshot = {
            "version": "1.2.3.4", "upstream_commit": base, "patch": str(patch),
            "source_tree": self.git("write-tree").decode().strip(),
            "affected_files_sha256": {"change": hashlib.sha256(b"BYOD\n").hexdigest()},
        }

    def test_replay_preserves_staged_changes(self):
        before = self.git("diff", "--cached")
        verify.verify_source(self.root, self.snapshot, replay=True)
        self.assertEqual(before, self.git("diff", "--cached"))

    def test_incomplete_manifest_is_rejected(self):
        self.snapshot["affected_files_sha256"] = {}
        with self.assertRaisesRegex(ValueError, "file list"):
            verify.verify_source(self.root, self.snapshot, replay=True)

    def test_wrong_tree_is_rejected(self):
        self.snapshot["source_tree"] = self.snapshot["upstream_commit"]
        with self.assertRaisesRegex(ValueError, "Replayed source tree"):
            verify.verify_source(self.root, self.snapshot, replay=True)

    def test_unstaged_change_is_rejected_and_preserved(self):
        file = self.root / "change"
        file.write_bytes(b"local edit\n")
        with self.assertRaises(subprocess.CalledProcessError):
            verify.verify_source(self.root, self.snapshot, replay=True)
        self.assertEqual(file.read_bytes(), b"local edit\n")

    def test_wrong_hash_is_rejected(self):
        self.snapshot["affected_files_sha256"]["change"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            verify.verify_source(self.root, self.snapshot)


if __name__ == "__main__":
    unittest.main()
