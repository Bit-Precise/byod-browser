"""Offline tests: signing must never mutate the canonical build inputs."""

import argparse
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
from xml.etree import ElementTree
import zipfile


spec = importlib.util.spec_from_file_location(
    "installer", Path(__file__).resolve().parents[1] / "make-byod-installer.py")
installer = importlib.util.module_from_spec(spec)
with patch.object(sys, "path", [str(Path(__file__).resolve().parents[1]), *sys.path]):
    spec.loader.exec_module(installer)


class SigningTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory(prefix="byod-signing-test-")
        self.addCleanup(self.work.cleanup)
        self.root = Path(self.work.name)
        self.out = self.root / "original"
        self.stage = self.root / "stage"
        self.out.mkdir()
        for name in installer.REQUIRED_FILES:
            (self.out / name).write_bytes(name.encode())
        (self.out / "extra.dll").write_bytes(b"extra")
        self.manifest = {
            "out": str(self.out), "source_revision": "test-revision",
            "files": {name: {"sha256": installer.sha256(self.out / name)}
                      for name in installer.REQUIRED_FILES},
        }
        (self.out / "byod-build-manifest.json").write_text(json.dumps(self.manifest))
        installer.copy_runtime(self.out, self.stage)
        metadata = self.root / "metadata.json"
        metadata.write_text(json.dumps({
            "Endpoint": "https://wus2.codesigning.azure.net",
            "CodeSigningAccountName": "test-account", "CertificateProfileName": "test-profile",
        }))
        self.args = argparse.Namespace(signing_metadata=metadata, signing_publisher="Test Publisher")

    def test_signing_only_changes_staging_and_records_provenance(self):
        original_hash = installer.sha256(self.out / "byod-build-manifest.json")
        def fake_sign(stage, args):
            self.assertEqual(stage, self.stage)
            for name in ("chrome.exe", "chrome.dll", "extra.dll"):
                (stage / name).write_bytes((stage / name).read_bytes() + b"-signed")
        with patch.object(installer, "sign_path", side_effect=fake_sign):
            installer.sign_staged_runtime(self.stage, self.manifest, self.args)
        packaged = json.loads((self.stage / "byod-build-manifest.json").read_text())
        self.assertEqual(packaged["build_files"], self.manifest["files"])
        self.assertEqual(packaged["signing"]["source_manifest_sha256"], original_hash)
        self.assertEqual(packaged["source_revision"], "test-revision")
        for name, info in packaged["files"].items():
            self.assertEqual(info["sha256"], installer.sha256(self.stage / name))
        self.assertIn("extra.dll", packaged["files"])
        self.assertEqual(installer.verify_build(self.out), self.manifest)
        self.assertEqual(installer.sha256(self.out / "byod-build-manifest.json"), original_hash)

    def test_source_license_is_required_and_copied(self):
        with self.assertRaisesRegex(RuntimeError, "missing Chromium license"):
            installer.copy_license_notices(self.root, self.stage)
        (self.root / "LICENSE").write_text("Chromium test license")
        installer.copy_license_notices(self.root, self.stage)
        self.assertEqual((self.stage / "LICENSE.chromium.txt").read_text(),
                         "Chromium test license")

    def test_runtime_dependencies_exclude_stale_outputs(self):
        stale = self.out / "MEIPreload"
        stale.mkdir()
        (stale / "old.pb").write_bytes(b"old component")
        for tile in ("chrome.VisualElementsManifest.xml", "Logo.png", "SmallLogo.png"):
            (self.out / tile).write_bytes(tile.encode())
        locale = self.out / "locales/en-US.pak"
        locale.parent.mkdir()
        locale.write_bytes(b"new locale")
        (locale.parent / "old-locale.pak").write_bytes(b"stale locale")
        deps = self.root / "runtime.txt"
        deps.write_text("\n".join([
            *installer.REQUIRED_FILES,
            "locales/en-US.pak",
        ]) + "\n")
        stage = self.root / "filtered-stage"
        installer.copy_runtime(self.out, stage, deps)
        self.assertTrue((stage / "chrome.exe").is_file())
        self.assertTrue((stage / "chrome.VisualElementsManifest.xml").is_file())
        self.assertTrue((stage / "Logo.png").is_file())
        self.assertTrue((stage / "SmallLogo.png").is_file())
        self.assertEqual((stage / "locales/en-US.pak").read_bytes(), b"new locale")
        self.assertFalse((stage / "extra.dll").exists())
        self.assertFalse((stage / "MEIPreload").exists())
        self.assertFalse((stage / "locales/old-locale.pak").exists())

    def test_runtime_dependencies_require_all_core_files(self):
        deps = self.root / "runtime.txt"
        deps.write_text("chrome.exe\n")
        with self.assertRaisesRegex(RuntimeError, "omit required"):
            installer.declared_runtime_files(self.out, deps)

    def test_separate_renderer_must_match_manifest_and_runtime_deps(self):
        renderer = self.out / "chrome_renderer.dll"
        renderer.write_bytes(b"renderer")
        with self.assertRaisesRegex(RuntimeError, "no SHA-256 for chrome_renderer.dll"):
            installer.verify_build(self.out)
        self.manifest["files"][renderer.name] = {"sha256": installer.sha256(renderer)}
        (self.out / "byod-build-manifest.json").write_text(json.dumps(self.manifest))
        installer.verify_build(self.out)
        deps = self.root / "runtime.txt"
        deps.write_text("\n".join(installer.REQUIRED_FILES))
        with self.assertRaisesRegex(RuntimeError, "omit required files: chrome_renderer.dll"):
            installer.declared_runtime_files(self.out, deps)
        renderer.write_bytes(b"other build")
        with self.assertRaisesRegex(RuntimeError, "manifest mismatch for chrome_renderer.dll"):
            installer.verify_build(self.out)

    def test_runtime_dependencies_reject_path_escape(self):
        deps = self.root / "runtime.txt"
        for unsafe in ("../chrome.dll", "C:/other/chrome.dll", "/chrome.dll"):
            deps.write_text("\n".join(installer.REQUIRED_FILES) + "\n" + unsafe)
            with self.assertRaisesRegex(RuntimeError, "unsafe runtime"):
                installer.declared_runtime_files(self.out, deps)

    def test_runtime_dependencies_missing_file_fails_closed(self):
        deps = self.root / "runtime.txt"
        deps.write_text("\n".join(installer.REQUIRED_FILES) + "\nmissing.dll\n")
        with self.assertRaisesRegex(RuntimeError, "missing declared"):
            installer.declared_runtime_files(self.out, deps)

    def test_service_patch_license_is_shipped(self):
        (self.root / "LICENSE").write_text("Chromium test license")
        marker = self.root / "net/traffic_annotation/byod_google_services.h"
        marker.parent.mkdir(parents=True)
        marker.write_text("// service guard")
        installer.copy_license_notices(self.root, self.stage)
        self.assertIn("BSD 3-Clause", (self.stage / "LICENSE.ungoogled-chromium.txt").read_text())

    def test_modified_staging_is_rejected_before_signing(self):
        (self.stage / "chrome.dll").write_bytes(b"wrong build")
        with patch.object(installer, "sign_path") as sign:
            with self.assertRaisesRegex(RuntimeError, "changed before signing"):
                installer.sign_staged_runtime(self.stage, self.manifest, self.args)
            sign.assert_not_called()

    def test_signing_failure_does_not_rewrite_manifest(self):
        before = (self.stage / "byod-build-manifest.json").read_bytes()
        with patch.object(installer, "sign_path", side_effect=subprocess.CalledProcessError(1, "sign")):
            with self.assertRaises(subprocess.CalledProcessError):
                installer.sign_staged_runtime(self.stage, self.manifest, self.args)
        self.assertEqual((self.stage / "byod-build-manifest.json").read_bytes(), before)
        installer.verify_build(self.out)

    def test_partial_signing_options_are_rejected(self):
        with patch("sys.argv", ["installer", "--signing-metadata", "metadata.json"]):
            with self.assertRaises(SystemExit) as error:
                installer.parse_args()
            self.assertEqual(error.exception.code, 2)

    def test_unsigned_packaging_remains_default(self):
        with patch("sys.argv", ["installer"]):
            self.assertIsNone(installer.parse_args().signing_metadata)

    def test_wizard_and_uninstaller_elevation(self):
        def compile_level(name, total):
            with patch.object(installer, "compiler", return_value=self.root / "csc.exe"), \
                    patch.object(installer.subprocess, "run") as run:
                installer.compile_exe(self.root / name, self.root, "160.0.8195.45", {}, total)
            args = run.call_args.args[0]
            self.assertIn("/platform:x64", args)
            manifest, = [arg.removeprefix("/win32manifest:") for arg in args
                         if arg.startswith("/win32manifest:")]
            level = ElementTree.parse(manifest).find(".//{*}requestedExecutionLevel")
            self.assertEqual(level.get("uiAccess"), "false")
            return level.get("level")

        self.assertEqual(compile_level("Uninstall.exe", 0), "requireAdministrator")
        self.assertEqual(compile_level("Setup.exe", 100), "asInvoker")

    def test_wizard_packages_hashed_runtime_and_scoped_uninstaller(self):
        version = "160.0.8195.45"
        output = self.root / "setup.exe"
        with patch.object(installer, "compile_exe") as compile_exe:
            installer.add_uninstaller(self.stage, self.root, version)
            inventory = (self.root / "InstalledFiles.txt").read_text().splitlines()
            self.assertIn("chrome.exe", inventory)
            self.assertIn("byod-browser.version", inventory)
            self.assertNotIn("Uninstall.exe", inventory)
            (self.stage / "Uninstall.exe").write_bytes(b"uninstaller")
            installer.build_wizard(self.stage, self.root, output, version, False)
        _, _, _, resources, size, launch = compile_exe.call_args.args
        self.assertFalse(launch)
        self.assertTrue(resources["Wizard.xaml"].is_file())
        self.assertTrue(resources["Byod.ico"].is_file())
        hashes = {line[66:]: line[:64] for line in
                  resources["Files.sha256"].read_text().splitlines()}
        with zipfile.ZipFile(resources["ByodPayload.zip"]) as payload:
            self.assertCountEqual(payload.namelist(), inventory + ["Uninstall.exe"])
            self.assertCountEqual(hashes, payload.namelist())
            self.assertEqual(size, sum(p.file_size for p in payload.infolist()))
            for name in payload.namelist():
                self.assertEqual(hashes[name], installer.sha256(self.stage / name))
                self.assertEqual(payload.read(name), (self.stage / name).read_bytes())

    def test_wizard_rejects_user_profile_in_staging(self):
        profile = self.stage / "User Data"
        profile.mkdir()
        (profile / "Local State").write_text("private")
        with self.assertRaisesRegex(RuntimeError, "Unexpected installer file"):
            installer.staged_files(self.stage)

    def test_version_from_chromium_and_metadata_validation(self):
        (self.root / "chrome").mkdir()
        (self.root / "chrome/VERSION").write_text("MAJOR=160\nMINOR=0\nBUILD=8195\nPATCH=45\n")
        self.assertEqual(installer.build_version(self.root, {}, None), "160.0.8195.45")
        for invalid in ("160.0.0.1x", "160.0.90000.1", '160.0.1.0"'):
            with self.assertRaisesRegex(RuntimeError, "four-part"):
                installer.build_version(self.root, {}, invalid)


if __name__ == "__main__":
    unittest.main()
