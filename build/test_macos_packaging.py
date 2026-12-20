"""Offline and local-DMG tests for the macOS BYOD Browser packager."""

import importlib.util
import json
from pathlib import Path
import plistlib
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch


spec = importlib.util.spec_from_file_location(
    "macos_dmg", Path(__file__).resolve().parents[1] / "make-byod-macos-dmg.py"
)
macos_dmg = importlib.util.module_from_spec(spec)
with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    spec.loader.exec_module(macos_dmg)


class MacOSPackagingTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory(prefix="byod-macos-pkg-test-")
        self.addCleanup(self.work.cleanup)
        self.root = Path(self.work.name) / "src"
        self.out = self.root / "out" / "Grips"
        (self.root / "chrome").mkdir(parents=True)
        (self.root / "chrome" / "VERSION").write_text(
            "MAJOR=160\nMINOR=0\nBUILD=8195\nPATCH=45\n", encoding="utf-8"
        )
        (self.root / "LICENSE").write_text("Chromium BSD license\n", encoding="utf-8")
        guard = self.root / "net" / "traffic_annotation" / "byod_google_services.h"
        guard.parent.mkdir(parents=True)
        guard.write_text("// service guard\n", encoding="utf-8")

        app = self.out / "Chromium.app"
        fw_ver = (
            app / "Contents" / "Frameworks"
            / "Chromium Framework.framework" / "Versions" / "160.0.8195.45"
        )
        (app / "Contents" / "MacOS").mkdir(parents=True)
        (app / "Contents" / "Resources" / "en.lproj").mkdir(parents=True)
        (fw_ver / "Helpers" / "Chromium Helper (Renderer).app" / "Contents" / "MacOS").mkdir(parents=True)
        (fw_ver / "Libraries").mkdir(parents=True)
        (fw_ver / "Resources").mkdir(parents=True)
        (fw_ver.parent / "Current").symlink_to("160.0.8195.45")

        info = {
            "CFBundleName": "Chromium",
            "CFBundleDisplayName": "Chromium",
            "CFBundleExecutable": "Chromium",
            "CFBundleIdentifier": "org.chromium.Chromium",
            "CFBundleShortVersionString": "160.0.8195.45",
            "NSBonjourServices": ["_googlecast._tcp"],
            "CFBundleURLTypes": [
                {"CFBundleURLName": "Web site URL", "CFBundleURLSchemes": ["http", "https"]}
            ],
        }
        with (app / "Contents" / "Info.plist").open("wb") as fp:
            plistlib.dump(info, fp)
        with (app / "Contents" / "Resources" / "en.lproj" / "InfoPlist.strings").open("wb") as fp:
            plistlib.dump({"CFBundleName": "Chromium", "CFBundleDisplayName": "Chromium"}, fp, fmt=plistlib.FMT_BINARY)

        self.core_files = (
            "Chromium.app/Contents/MacOS/Chromium",
            "Chromium.app/Contents/Frameworks/Chromium Framework.framework/Versions/160.0.8195.45/Chromium Framework",
            "Chromium.app/Contents/Frameworks/Chromium Framework.framework/Versions/160.0.8195.45/Helpers/chrome_crashpad_handler",
            "Chromium.app/Contents/Frameworks/Chromium Framework.framework/Versions/160.0.8195.45/Helpers/Chromium Helper (Renderer).app/Contents/MacOS/Chromium Helper (Renderer)",
            "Chromium.app/Contents/Frameworks/Chromium Framework.framework/Versions/160.0.8195.45/Resources/resources.pak",
            "Chromium.app/Contents/Frameworks/Chromium Framework.framework/Versions/160.0.8195.45/Resources/icudtl.dat",
            "Chromium.app/Contents/Frameworks/Chromium Framework.framework/Versions/160.0.8195.45/Resources/v8_context_snapshot.arm64.bin",
        )
        for rel in self.core_files:
            p = self.out / rel
            p.write_bytes(f"binary:{rel}".encode())
            p.chmod(0o755)
        (fw_ver / "Libraries" / "libEGL.dylib").write_bytes(b"angle-egl")

        self.manifest = {
            "schema": 1,
            "platform": "macos",
            "root": str(self.root.resolve()),
            "out": str(self.out.resolve()),
            "source_revision": "c939902b6dafdbe4085a31c5703569f2efd56588",
            "source_fingerprint": "a" * 64,
            "files": {
                rel: {"sha256": macos_dmg.sha256(self.out / rel)}
                for rel in self.core_files
            },
        }
        (self.out / "byod-build-manifest.json").write_text(
            json.dumps(self.manifest), encoding="utf-8"
        )

    def test_customize_bundle_and_licenses(self):
        verified = macos_dmg.verify_build(self.out)
        self.assertEqual(verified["platform"], "macos")
        stage_root = Path(self.work.name) / "stage"
        staged = macos_dmg.stage_app_bundle(self.out, stage_root)
        macos_dmg.customize_app_bundle(staged, "160.0.8195.45")
        macos_dmg.copy_license_notices(self.root, staged)
        manifest_path = macos_dmg.write_packaged_manifest(staged, self.out, verified, "160.0.8195.45")

        with (staged / "Contents" / "Info.plist").open("rb") as fp:
            plist = plistlib.load(fp)
        self.assertEqual(plist["CFBundleName"], "BYOD Browser")
        self.assertEqual(plist["CFBundleDisplayName"], "BYOD Browser")
        self.assertEqual(plist["CFBundleExecutable"], "Chromium")
        self.assertEqual(plist["CFBundleIdentifier"], "cn.ac.cs.byod-browser")
        self.assertEqual(plist["CrProductDirName"], "BYOD Browser")
        self.assertNotIn("NSBonjourServices", plist)
        schemes = [s for u in plist["CFBundleURLTypes"] for s in u.get("CFBundleURLSchemes", [])]
        self.assertIn("grips", schemes)
        self.assertTrue((staged / "Contents" / "Resources" / "app.icns").is_file())
        self.assertTrue((staged / "Contents" / "Resources" / "LICENSE.chromium.txt").is_file())
        self.assertTrue((staged / "Contents" / "Resources" / "LICENSE.ungoogled-chromium.txt").is_file())
        self.assertTrue(manifest_path.is_file())

    def test_inside_out_signing_updates_staging_without_touching_out(self):
        original_manifest_bytes = (self.out / "byod-build-manifest.json").read_bytes()
        stage_root = Path(self.work.name) / "stage-sign"
        staged = macos_dmg.stage_app_bundle(self.out, stage_root)
        macos_dmg.customize_app_bundle(staged, "160.0.8195.45")

        signed_targets = []

        def fake_codesign(target: Path, identity: str, entitlements=None, **kwargs):
            signed_targets.append((target.name, kwargs.get("options"), entitlements.name if entitlements else None))
            if target.is_file():
                target.write_bytes(target.read_bytes() + b"-signed")

        with patch.object(macos_dmg, "run_codesign", side_effect=fake_codesign), \
             patch.object(macos_dmg.subprocess, "run"):
            macos_dmg.codesign_app_inside_out(
                staged, self.out, self.manifest, "160.0.8195.45",
                "Developer ID Application: Example"
            )

        self.assertEqual(signed_targets[0], ("libEGL.dylib", None, None))
        self.assertIn(
            ("Chromium Helper (Renderer).app", "kill,restrict,runtime", "helper-renderer-entitlements.plist"),
            signed_targets,
        )
        self.assertEqual(
            signed_targets[-1],
            ("BYOD Browser.app", "kill,library,restrict,runtime", "app-entitlements.plist"),
        )
        self.assertEqual((self.out / "byod-build-manifest.json").read_bytes(), original_manifest_bytes)
        macos_dmg.verify_build(self.out)

        fw_manifest = json.loads((
            staged / "Contents" / "Frameworks" / "Chromium Framework.framework"
            / "Versions" / "160.0.8195.45" / "Resources" / "byod-build-manifest.json"
        ).read_text())
        self.assertEqual(fw_manifest["build_files"], self.manifest["files"])
        self.assertEqual(fw_manifest["signing"]["identity"], "Developer ID Application: Example")

    def test_rejects_user_profile_state_inside_bundle(self):
        stage_root = Path(self.work.name) / "stage-dirty"
        staged = macos_dmg.stage_app_bundle(self.out, stage_root)
        (staged / "Contents" / "User Data").mkdir()
        with self.assertRaisesRegex(RuntimeError, "Unexpected user state"):
            macos_dmg.reject_unexpected_staged_files(staged)

    @unittest.skipUnless(sys.platform == "darwin" and shutil.which("hdiutil"), "macOS hdiutil required")
    def test_end_to_end_dmg_creation_on_macos(self):
        dmg_path = Path(self.work.name) / "dist" / "BYOD-Browser-160.0.8195.45-macos-arm64.dmg"
        with patch("sys.argv", [
            "make-byod-macos-dmg.py",
            "--root", str(self.root),
            "--out", str(self.out),
            "--output", str(dmg_path),
            "--version", "160.0.8195.45",
            "--codesign-identity", "",
        ]):
            rc = macos_dmg.main()
        self.assertEqual(rc, 0)
        self.assertTrue(dmg_path.is_file())
        sha_file = Path(str(dmg_path) + ".sha256")
        self.assertTrue(sha_file.is_file())
        self.assertEqual(
            sha_file.read_text().strip(),
            f"{macos_dmg.sha256(dmg_path)}  {dmg_path.name}",
        )


if __name__ == "__main__":
    unittest.main()
