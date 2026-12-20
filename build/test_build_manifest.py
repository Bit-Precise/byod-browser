"""Build provenance must not accept another checkout or an unreadable source."""

import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "manifest", Path(__file__).resolve().parents[1] / "grips_build_manifest.py")
manifest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(manifest)


class ManifestTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory(prefix="byod-manifest-test-")
        self.addCleanup(self.work.cleanup)
        self.root = Path(self.work.name)
        self.out = self.root / "out"
        self.out.mkdir()
        for name in (*manifest.REQUIRED_FILES, "args.gn"):
            (self.out / name).write_text(name)

    def write(self):
        with patch.object(manifest, "git_revision", return_value="revision-a"), \
             patch.object(manifest, "source_fingerprint", return_value="fingerprint-a"):
            manifest.write_manifest(self.root, self.out)

    def test_source_revision_is_checked(self):
        self.write()
        with patch.object(manifest, "git_revision", return_value="revision-b"), \
             self.assertRaisesRegex(RuntimeError, "source revision"):
            manifest.verify_manifest(self.root, self.out)

    def test_missing_git_metadata_is_rejected(self):
        with patch.object(manifest, "git_revision", return_value=None), \
             patch.object(manifest, "source_fingerprint", return_value=None), \
             self.assertRaisesRegex(RuntimeError, "cannot determine"):
            manifest.write_manifest(self.root, self.out)

    def test_missing_fingerprint_is_rejected(self):
        self.write()
        path = self.out / "byod-build-manifest.json"
        data = json.loads(path.read_text())
        data["source_fingerprint"] = None
        path.write_text(json.dumps(data))
        with patch.object(manifest, "git_revision", return_value="revision-a"), \
             self.assertRaisesRegex(RuntimeError, "source changes"):
            manifest.verify_manifest(self.root, self.out)

    def test_matching_source_and_binaries_are_accepted(self):
        self.write()
        with patch.object(manifest, "git_revision", return_value="revision-a"), \
             patch.object(manifest, "source_fingerprint", return_value="fingerprint-a"):
            manifest.verify_manifest(self.root, self.out)

    def test_separate_renderer_is_recorded_and_verified(self):
        renderer = self.out / "chrome_renderer.dll"
        renderer.write_bytes(b"renderer")
        self.write()
        with patch.object(manifest, "git_revision", return_value="revision-a"), \
             patch.object(manifest, "source_fingerprint", return_value="fingerprint-a"):
            manifest.verify_manifest(self.root, self.out)
            renderer.write_bytes(b"old renderer")
            with self.assertRaisesRegex(RuntimeError, "chrome_renderer.dll: SHA-256 mismatch"):
                manifest.verify_manifest(self.root, self.out)
            renderer.unlink()
            with self.assertRaisesRegex(RuntimeError, "chrome_renderer.dll: missing"):
                manifest.verify_manifest(self.root, self.out)

    def test_macos_app_bundle_manifest_write_and_verify(self):
        mac_out = self.root / "out_mac"
        fw_ver = (
            mac_out / "Chromium.app" / "Contents" / "Frameworks"
            / "Chromium Framework.framework" / "Versions" / "160.0.8195.45"
        )
        (mac_out / "Chromium.app" / "Contents" / "MacOS").mkdir(parents=True)
        (fw_ver / "Helpers" / "Chromium Helper (Renderer).app" / "Contents" / "MacOS").mkdir(parents=True)
        (fw_ver / "Resources").mkdir(parents=True)
        (mac_out / "args.gn").write_text("target_cpu = \"arm64\"\n")
        for rel in (
            "Chromium.app/Contents/MacOS/Chromium",
            "Chromium.app/Contents/Frameworks/Chromium Framework.framework/Versions/160.0.8195.45/Chromium Framework",
            "Chromium.app/Contents/Frameworks/Chromium Framework.framework/Versions/160.0.8195.45/Helpers/chrome_crashpad_handler",
            "Chromium.app/Contents/Frameworks/Chromium Framework.framework/Versions/160.0.8195.45/Helpers/Chromium Helper (Renderer).app/Contents/MacOS/Chromium Helper (Renderer)",
            "Chromium.app/Contents/Frameworks/Chromium Framework.framework/Versions/160.0.8195.45/Resources/resources.pak",
            "Chromium.app/Contents/Frameworks/Chromium Framework.framework/Versions/160.0.8195.45/Resources/icudtl.dat",
            "Chromium.app/Contents/Frameworks/Chromium Framework.framework/Versions/160.0.8195.45/Resources/v8_context_snapshot.arm64.bin",
        ):
            (mac_out / rel).write_bytes(rel.encode())
        with patch.object(manifest, "git_revision", return_value="revision-mac"), \
             patch.object(manifest, "source_fingerprint", return_value="fingerprint-mac"):
            manifest.write_manifest(self.root, mac_out)
            manifest.verify_manifest(self.root, mac_out)
            bundle_manifest = fw_ver / "Resources" / "byod-build-manifest.json"
            self.assertTrue(bundle_manifest.is_file())
            data = json.loads(bundle_manifest.read_text())
            self.assertEqual(data["platform"], "macos")
            (fw_ver / "Resources" / "resources.pak").write_bytes(b"tampered")
            with self.assertRaisesRegex(RuntimeError, "resources.pak: SHA-256 mismatch"):
                manifest.verify_manifest(self.root, mac_out)


if __name__ == "__main__":
    unittest.main()
