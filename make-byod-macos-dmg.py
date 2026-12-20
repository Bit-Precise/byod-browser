#!/usr/bin/env python3
"""Build a macOS disk image (.dmg) and BYOD Browser.app for Apple Silicon (arm64).

This script packages a canonical macOS Grips Chromium output directory, verifies
every core runtime artifact against out/Grips/byod-build-manifest.json before
staging, customizes the outer bundle metadata (BYOD Browser.app, separate
Application Support directory, grips:// URL scheme, BYOD icon, and bundled
licenses), applies ad-hoc or Developer ID inside-out code signing on the staged
copy only, and creates a compressed UDZO .dmg + .sha256 checksum.

Typical usage on macOS::

    python3 byod-tools/make-byod-macos-dmg.py \
        --root src \
        --out src/out/Grips \
        --output dist/BYOD-Browser-160.0.8195.45-macos-arm64.dmg \
        --version 160.0.8195.45
"""

from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import plistlib
import re
import shutil
import subprocess
import sys
import tempfile

from grips_build_manifest import (
    MAC_APP_NAME,
    mac_framework_version_dir,
    required_files,
)


APP_BUNDLE_NAME = "BYOD Browser.app"
BUNDLE_IDENTIFIER = "cn.ac.cs.byod-browser"
PRODUCT_DIR_NAME = "BYOD Browser"
VOLUME_NAME_PREFIX = "BYOD Browser"
MACOS_INSTALLER_DIR = Path(__file__).resolve().parent / "build" / "macos-installer"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True,
                        help="Chromium src checkout directory")
    parser.add_argument("--out", type=Path, default=None,
                        help="Chromium output directory (default: ROOT/out/Grips)")
    parser.add_argument("--output", type=Path, required=True,
                        help="Destination .dmg path")
    parser.add_argument("--work-dir", type=Path, default=None,
                        help="Temporary packaging directory (default: beside output)")
    parser.add_argument("--version", default=None,
                        help="Four-part Chromium version (default: manifest/source version)")
    parser.add_argument("--keep-work", action="store_true",
                        help="Keep the staging directory for inspection")
    parser.add_argument("--no-launcher", action="store_true",
                        help="Omit Open BYOD Exam.command helper from the DMG")
    parser.add_argument("--codesign-identity", default="-",
                        help="codesign identity ('-' for ad-hoc, or Developer ID Application; empty to skip)")
    parser.add_argument("--keychain", type=Path, default=None,
                        help="Optional keychain path passed to codesign --keychain")
    parser.add_argument("--entitlements", type=Path, default=None,
                        help="Optional entitlements plist override for outer BYOD Browser.app")
    args = parser.parse_args()
    if args.entitlements and (not args.codesign_identity or args.codesign_identity == "-"):
        parser.error("--entitlements requires a non-ad-hoc --codesign-identity")
    if args.out is None:
        args.out = args.root / "out" / "Grips"
    return args


def verify_build(out: Path) -> dict:
    """Verify that the macOS .app bundle came from a single canonical build."""
    manifest_path = out / "byod-build-manifest.json"
    if not manifest_path.is_file():
        raise RuntimeError(f"missing build manifest: {manifest_path}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"cannot read build manifest {manifest_path}: {exc}") from exc

    recorded = manifest.get("files", {})
    names = required_files(out, recorded)
    if not any(name.startswith(f"{MAC_APP_NAME}/") for name in names):
        raise RuntimeError(f"{out} does not contain a macOS {MAC_APP_NAME} build")

    for name in names:
        path = out / name
        if not path.is_file():
            raise RuntimeError(f"missing runtime file: {path}")
        expected = recorded.get(name, {}).get("sha256")
        if not expected:
            raise RuntimeError(f"manifest has no SHA-256 for {name}")
        actual = sha256(path)
        if actual != expected:
            raise RuntimeError(
                f"manifest mismatch for {name}: expected {expected}, got {actual}"
            )

    manifest_out = manifest.get("out")
    if manifest_out and Path(manifest_out).resolve() != out.resolve():
        raise RuntimeError(
            f"manifest belongs to {manifest_out}, not the requested output {out}"
        )
    return manifest


def build_version(root: Path, manifest: dict, requested: str | None) -> str:
    source = root / "chrome" / "VERSION"
    version = requested or manifest.get("version") or manifest.get("chrome_version")
    if not version and source.is_file():
        parts = dict(line.split("=", 1) for line in source.read_text().splitlines() if "=" in line)
        version = ".".join(parts.get(k, "") for k in ("MAJOR", "MINOR", "BUILD", "PATCH"))
    if not version:
        return "development"
    version = str(version)
    if (not re.fullmatch(r"[0-9]{1,5}(?:\.[0-9]{1,5}){3}", version)
            or any(int(n) >= 65535 for n in version.split("."))):
        raise RuntimeError("Expected a four-part Chromium version")
    return version


def stage_app_bundle(out: Path, stage_root: Path) -> Path:
    """Copy Chromium.app preserving internal framework symlinks."""
    source_app = out / MAC_APP_NAME
    if not source_app.is_dir():
        raise RuntimeError(f"missing app bundle: {source_app}")
    stage_root.mkdir(parents=True, exist_ok=True)
    staged_app = stage_root / APP_BUNDLE_NAME
    shutil.copytree(source_app, staged_app, symlinks=True)
    return staged_app


def reject_unexpected_staged_files(staged_app: Path) -> None:
    for path in staged_app.rglob("*"):
        rel = path.relative_to(staged_app)
        if any(part.casefold() in {"user data", "profile", "crashpad"} for part in rel.parts):
            raise RuntimeError(f"Unexpected user state inside app bundle: {rel}")


def framework_version_dir_in_app(app: Path) -> Path:
    versions_dir = (
        app / "Contents" / "Frameworks"
        / "Chromium Framework.framework" / "Versions"
    )
    if not versions_dir.is_dir():
        raise RuntimeError(f"missing framework Versions directory in {app}")
    candidates = [
        p for p in sorted(versions_dir.iterdir())
        if p.is_dir() and not p.is_symlink() and p.name != "Current"
    ]
    if not candidates:
        raise RuntimeError(f"no concrete framework version directory in {versions_dir}")
    return candidates[-1]


def customize_app_bundle(staged_app: Path, version: str) -> None:
    """Apply BYOD branding, isolated Application Support dir, and grips:// scheme."""
    plist_path = staged_app / "Contents" / "Info.plist"
    if not plist_path.is_file():
        raise RuntimeError(f"missing outer Info.plist: {plist_path}")
    with plist_path.open("rb") as fp:
        info = plistlib.load(fp)

    # Keep CFBundleExecutable='Chromium' and inner framework paths untouched so
    # @executable_path and helper bundle lookups match the compiled binaries.
    info["CFBundleName"] = "BYOD Browser"
    info["CFBundleDisplayName"] = "BYOD Browser"
    info["CFBundleIdentifier"] = BUNDLE_IDENTIFIER
    info["CrProductDirName"] = PRODUCT_DIR_NAME
    if version != "development":
        info["CFBundleShortVersionString"] = version

    # Remove Google Cast Bonjour discovery declaration if present.
    info.pop("NSBonjourServices", None)

    # Register grips:// URL scheme on macOS alongside existing schemes.
    url_types = list(info.get("CFBundleURLTypes", []))
    if not any("grips" in entry.get("CFBundleURLSchemes", []) for entry in url_types):
        url_types.append({
            "CFBundleURLName": "BYOD Exam URL",
            "CFBundleTypeRole": "Viewer",
            "CFBundleURLSchemes": ["grips"],
        })
    info["CFBundleURLTypes"] = url_types

    icon_src = MACOS_INSTALLER_DIR / "Byod.icns"
    resources_dir = staged_app / "Contents" / "Resources"
    if icon_src.is_file() and resources_dir.is_dir():
        shutil.copy2(icon_src, resources_dir / "app.icns")
        info["CFBundleIconFile"] = "app.icns"
        info.pop("CFBundleIconName", None)

    # Update localized InfoPlist.strings display names so Finder shows BYOD Browser.
    if resources_dir.is_dir():
        for strings_file in resources_dir.glob("*.lproj/InfoPlist.strings"):
            if strings_file.is_symlink():
                continue
            try:
                with strings_file.open("rb") as sfp:
                    strings_data = plistlib.load(sfp)
                if isinstance(strings_data, dict):
                    strings_data["CFBundleName"] = "BYOD Browser"
                    strings_data["CFBundleDisplayName"] = "BYOD Browser"
                    with strings_file.open("wb") as sfp:
                        plistlib.dump(strings_data, sfp, fmt=plistlib.FMT_BINARY)
            except Exception:
                # Non-plist .strings files are left untouched or not required.
                pass

    # Update AlertNotificationService helper bundle ID & display name so macOS
    # notification routing matches the outer BYOD Browser bundle ID.
    fw_ver = framework_version_dir_in_app(staged_app)
    alert_helper = fw_ver / "Helpers" / "Chromium Helper (Alerts).app"
    alert_plist_path = alert_helper / "Contents" / "Info.plist"
    if alert_plist_path.is_file():
        with alert_plist_path.open("rb") as afp:
            alert_info = plistlib.load(afp)
        alert_info["CFBundleIdentifier"] = f"{BUNDLE_IDENTIFIER}.framework.AlertNotificationService"
        alert_info["CFBundleDisplayName"] = "BYOD Browser Helper (Alerts)"
        with alert_plist_path.open("wb") as afp:
            plistlib.dump(alert_info, afp, fmt=plistlib.FMT_XML)
    if icon_src.is_file() and (alert_helper / "Contents" / "Resources").is_dir():
        shutil.copy2(icon_src, alert_helper / "Contents" / "Resources" / "app.icns")

    with plist_path.open("wb") as fp:
        plistlib.dump(info, fp, fmt=plistlib.FMT_XML)


def copy_license_notices(root: Path, staged_app: Path) -> None:
    """Ship Chromium and service-guard licenses inside the app bundle."""
    chromium_license = root / "LICENSE"
    if not chromium_license.is_file():
        raise RuntimeError(f"missing Chromium license: {chromium_license}")
    dest_dir = staged_app / "Contents" / "Resources"
    dest_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(chromium_license, dest_dir / "LICENSE.chromium.txt")
    if (root / "net/traffic_annotation/byod_google_services.h").is_file():
        patch_license = (
            Path(__file__).resolve().parent / "patches"
            / "google-services" / "LICENSE.ungoogled-chromium"
        )
        if not patch_license.is_file():
            raise RuntimeError(f"missing service-removal patch license: {patch_license}")
        shutil.copy2(patch_license, dest_dir / "LICENSE.ungoogled-chromium.txt")


def write_packaged_manifest(staged_app: Path, out: Path, manifest: dict,
                            version: str, signing_identity: str | None = None) -> Path:
    """Write byod-build-manifest.json into Framework/Resources before outer signing."""
    fw_dir = framework_version_dir_in_app(staged_app)
    dest = fw_dir / "Resources" / "byod-build-manifest.json"
    packaged = copy.deepcopy(manifest)
    packaged["version"] = version
    packaged["build_files"] = copy.deepcopy(manifest["files"])
    packaged["packaged_app"] = APP_BUNDLE_NAME
    packaged["packaged_utc"] = datetime.now(timezone.utc).isoformat()

    updated_files = {}
    prefix = f"{MAC_APP_NAME}/"
    for name, meta in manifest["files"].items():
        rel_in_app = name[len(prefix):] if name.startswith(prefix) else name
        candidate = staged_app / rel_in_app
        if candidate.is_file():
            stat = candidate.stat()
            updated_files[name] = {
                "sha256": sha256(candidate),
                "size": stat.st_size,
                "mtime_ns": stat.st_mtime_ns,
            }
        else:
            updated_files[name] = meta
    packaged["files"] = updated_files
    if signing_identity:
        packaged["signing"] = {
            "provider": "macOS codesign",
            "identity": "ad-hoc" if signing_identity == "-" else signing_identity,
            "source_manifest_sha256": sha256(out / "byod-build-manifest.json"),
        }
    dest.write_text(json.dumps(packaged, indent=2) + "\n", encoding="utf-8")
    (staged_app / "Contents" / "Resources" / "byod-browser.version").write_text(
        version + "\n", encoding="ascii"
    )
    return dest


FULL_RUNTIME_OPTIONS = "kill,library,restrict,runtime"
JIT_RUNTIME_OPTIONS = "kill,restrict,runtime"


def run_codesign(target: Path, identity: str, entitlements: Path | None = None,
                 options: str | None = None, identifier: str | None = None,
                 keychain: Path | None = None, timestamp: bool | None = None) -> None:
    cmd = ["codesign", "--force", "--sign", identity]
    if keychain:
        cmd.extend(["--keychain", str(keychain.resolve())])
    if identity == "-":
        cmd.append("--timestamp=none")
    else:
        use_ts = identity.startswith("Developer ID ") if timestamp is None else timestamp
        cmd.append("--timestamp" if use_ts else "--timestamp=none")
        if identifier:
            cmd.extend(["--identifier", identifier])
        if options:
            cmd.extend(["--options", options])
        if entitlements:
            cmd.extend(["--entitlements", str(entitlements.resolve())])
    cmd.append(str(target))
    subprocess.run(cmd, check=True)


def codesign_app_inside_out(staged_app: Path, out: Path, manifest: dict,
                            version: str, identity: str,
                            entitlements: Path | None = None,
                            keychain: Path | None = None) -> None:
    """Sign nested dylibs, helpers, framework, and outer bundle inside-out."""
    # Verify staged inputs match canonical build manifest before mutating signatures.
    prefix = f"{MAC_APP_NAME}/"
    for name, info in manifest["files"].items():
        rel = name[len(prefix):] if name.startswith(prefix) else name
        staged_file = staged_app / rel
        if sha256(staged_file) != info["sha256"]:
            raise RuntimeError(f"staged runtime changed before signing: {name}")

    app_entitlements = entitlements or (MACOS_INSTALLER_DIR / "app-entitlements.plist")
    renderer_entitlements = MACOS_INSTALLER_DIR / "helper-renderer-entitlements.plist"
    gpu_entitlements = MACOS_INSTALLER_DIR / "helper-gpu-entitlements.plist"

    fw_ver = framework_version_dir_in_app(staged_app)
    libraries_dir = fw_ver / "Libraries"
    if libraries_dir.is_dir():
        for dylib in sorted(libraries_dir.glob("*.dylib")):
            if not dylib.is_symlink():
                # Mach-O dylibs do not take --options runtime or entitlements.
                run_codesign(dylib, identity, keychain=keychain)

    helpers_dir = fw_ver / "Helpers"
    if helpers_dir.is_dir():
        for item in sorted(helpers_dir.iterdir()):
            if item.is_symlink():
                continue
            if item.is_file() and item.stat().st_mode & 0o111:
                ident = (
                    "org.chromium.Chromium.web_app_shortcut_copier"
                    if item.name == "web_app_shortcut_copier" else None
                )
                run_codesign(
                    item, identity, options=FULL_RUNTIME_OPTIONS,
                    identifier=ident, keychain=keychain,
                )
        for helper_app in sorted(helpers_dir.glob("*.app")):
            if helper_app.is_symlink():
                continue
            if "(Renderer)" in helper_app.name:
                run_codesign(
                    helper_app, identity,
                    entitlements=renderer_entitlements if renderer_entitlements.is_file() else None,
                    options=JIT_RUNTIME_OPTIONS, keychain=keychain,
                )
            elif "(GPU)" in helper_app.name:
                run_codesign(
                    helper_app, identity,
                    entitlements=gpu_entitlements if gpu_entitlements.is_file() else None,
                    options=JIT_RUNTIME_OPTIONS, keychain=keychain,
                )
            else:
                run_codesign(
                    helper_app, identity, options=FULL_RUNTIME_OPTIONS, keychain=keychain,
                )

    # Refresh packaged manifest after inner binaries are signed so the sealed
    # framework Resources/byod-build-manifest.json records final inner hashes.
    write_packaged_manifest(staged_app, out, manifest, version, identity)

    framework_bundle = staged_app / "Contents" / "Frameworks" / "Chromium Framework.framework"
    run_codesign(fw_ver, identity, keychain=keychain)
    run_codesign(framework_bundle, identity, keychain=keychain)
    run_codesign(
        staged_app, identity,
        entitlements=app_entitlements if app_entitlements.is_file() else None,
        options=FULL_RUNTIME_OPTIONS, keychain=keychain,
    )
    subprocess.run(["codesign", "--verify", "--deep", "--strict", str(staged_app)], check=True)


def add_dmg_extras(dmg_root: Path, include_launcher: bool = False) -> None:
    apps_link = dmg_root / "Applications"
    if not apps_link.exists() and not apps_link.is_symlink():
        apps_link.symlink_to("/Applications")
    if include_launcher:
        launcher = dmg_root / "Open BYOD Exam.command"
        launcher.write_text(
            '#!/usr/bin/env bash\n'
            'set -euo pipefail\n'
            'APP="/Applications/BYOD Browser.app"\n'
            'SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"\n'
            'if [[ ! -d "$APP" && -d "$SCRIPT_DIR/BYOD Browser.app" ]]; then\n'
            '  APP="$SCRIPT_DIR/BYOD Browser.app"\n'
            'fi\n'
            'PROFILE="${HOME}/Library/Application Support/BYOD Browser"\n'
            'mkdir -p "$PROFILE"\n'
            'exec "$APP/Contents/MacOS/Chromium" \\\n'
            '  --user-data-dir="$PROFILE" \\\n'
            '  --no-first-run \\\n'
            '  --no-default-browser-check \\\n'
            '  "grips://exam.cs.ac.cn/"\n',
            encoding="utf-8",
        )
        launcher.chmod(0o755)


def create_dmg(dmg_root: Path, output: Path, version: str) -> None:
    volname = f"{VOLUME_NAME_PREFIX} {version}" if version != "development" else VOLUME_NAME_PREFIX
    for attempt in range(4):
        output.unlink(missing_ok=True)
        res = subprocess.run([
            "hdiutil", "create",
            "-volname", volname,
            "-srcfolder", str(dmg_root),
            "-ov",
            "-format", "UDZO",
            str(output),
        ])
        if res.returncode == 0:
            return
        if attempt == 3:
            res.check_returncode()
        import time
        time.sleep(2)


def main() -> int:
    args = parse_args()
    root = args.root.resolve()
    out = args.out.resolve()
    output = args.output.resolve()
    work = (args.work_dir or output.parent / "byod-macos-dmg-work").resolve()
    dmg_root = work / "dmg-root"
    created = False
    try:
        manifest = verify_build(out)
        version = build_version(root, manifest, args.version)
        work.mkdir(parents=True, exist_ok=False)
        created = True

        staged_app = stage_app_bundle(out, dmg_root)
        reject_unexpected_staged_files(staged_app)
        customize_app_bundle(staged_app, version)
        copy_license_notices(root, staged_app)

        if args.codesign_identity:
            codesign_app_inside_out(
                staged_app, out, manifest, version,
                args.codesign_identity, args.entitlements, args.keychain,
            )
        else:
            write_packaged_manifest(staged_app, out, manifest, version)

        include_launcher = (not args.no_launcher) and (args.codesign_identity in ("", "-"))
        add_dmg_extras(dmg_root, include_launcher=include_launcher)

        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="byod-dmg-", dir=output.parent) as temp:
            candidate = Path(temp) / output.name
            create_dmg(dmg_root, candidate, version)
            if not candidate.is_file() or not candidate.stat().st_size:
                raise RuntimeError("hdiutil did not produce a macOS disk image")
            if args.codesign_identity and args.codesign_identity != "-":
                run_codesign(
                    candidate, args.codesign_identity,
                    identifier=f"BYODBrowser-{version}", keychain=args.keychain,
                )
            checksum = sha256(candidate)
            candidate.replace(output)

        Path(str(output) + ".sha256").write_text(
            f"{checksum}  {output.name}\n", encoding="utf-8"
        )
        print(f"DMG={output}")
        print(f"SIZE={output.stat().st_size}")
        print(f"SHA256={checksum}")
        return 0
    except (OSError, subprocess.CalledProcessError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    finally:
        if created and not args.keep_work:
            shutil.rmtree(work, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
