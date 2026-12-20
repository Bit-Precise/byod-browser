#!/usr/bin/env python3
"""Build a machine-wide BYOD Browser installer for Windows.

The Chromium mini-installer is useful for a normal Chrome installation, but it
does not create a BYOD-specific launcher or profile. This script packages the
runtime from one *single* Chromium output directory, verifies it against the
build manifest, and builds a native Windows WPF setup wizard.

Typical usage on the Windows build host::

    py -3 make-byod-installer.py \
        --root C:\\src\\chromium\\src \
        --out C:\\src\\chromium\\src\\out\\Grips \
        --output C:\\Users\\mryao\\Downloads\\BYOD-Browser-Setup.exe

The default paths retain the layout used by the project's remote Windows
build host. The wizard requests elevation at the install step and installs to
%ProgramFiles%\\BYOD Browser. Profiles stay in the user's local app data.
"""

from __future__ import annotations

import argparse
import copy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path, PurePosixPath
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

from grips_build_manifest import REQUIRED_FILES, required_files


DEFAULT_ROOT = Path(r"C:\src\chromium\src")
DEFAULT_OUT = DEFAULT_ROOT / "out" / "Grips"
DEFAULT_OUTPUT = Path(r"C:\Users\mryao\Downloads\BYOD-Browser-Setup.exe")

# These are the directories shipped by Chromium when they exist in the output
# directory. We deliberately do not copy arbitrary directories: an output
# tree also contains obj/, test data, symbols, and other non-runtime files.
RUNTIME_DIRECTORIES = (
    "angledata",
    "locales",
    "resources",
    "swiftshader",
    "MEIPreload",
    "hyphen-data",
    "extensions",
    "IwaKeyDistribution",
    "PrivacySandboxAttestationsPreloaded",
    "WidevineCdm",
    "FileTypePolicies",
)

# Top-level files needed by a Chromium distribution. DLL/PAK/BIN/DAT files
# are runtime inputs; the explicit names cover the few files with other
# extensions. Symbols, import libraries, test executables, and *.info files
# are intentionally excluded.
RUNTIME_SUFFIXES = {".dll", ".pak", ".bin", ".dat", ".manifest"}
VISUAL_ELEMENTS_FILES = (
    "chrome.VisualElementsManifest.xml",
    "Logo.png",
    "SmallLogo.png",
)
RUNTIME_FILES = {
    "chrome.exe",
    *VISUAL_ELEMENTS_FILES,
    "byod-build-manifest.json",
    "snapshot_blob.bin",
    "v8_build_config.json",
    "v8_features.json",
    "vk_swiftshader_icd.json",
}


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT,
                        help="Chromium checkout (used for diagnostics)")
    parser.add_argument("--out", type=Path, default=None,
                        help="Chromium output directory (default: ROOT/out/Grips)")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT,
                        help="Windows setup wizard executable")
    parser.add_argument("--work-dir", type=Path, default=None,
                        help="temporary packaging directory (default: beside output)")
    parser.add_argument("--version", default=None,
                        help="version shown in installer metadata (default: manifest/source version)")
    parser.add_argument("--runtime-deps", type=Path,
                        help="current GN chrome runtime_deps list; excludes stale outputs")
    parser.add_argument("--keep-work", action="store_true",
                        help="keep the staging directory for inspection")
    parser.add_argument("--no-launch", action="store_true",
                        help="omit the launch checkbox on the final wizard page")
    parser.add_argument("--signing-metadata", type=Path,
                        help="Azure Artifact Signing metadata JSON (enables signing)")
    parser.add_argument("--signtool", type=Path, help="x64 Windows SDK signtool.exe")
    parser.add_argument("--signing-dlib", type=Path, help="x64 Azure.CodeSigning.Dlib.dll")
    parser.add_argument("--signing-publisher", help="expected certificate publisher name")
    args = parser.parse_args()
    signing_options = (args.signing_metadata, args.signtool,
                       args.signing_dlib, args.signing_publisher)
    if any(signing_options) and not all(signing_options):
        parser.error("signing requires --signing-metadata, --signtool, "
                     "--signing-dlib and --signing-publisher together")
    if args.out is None:
        args.out = args.root / "out" / "Grips"
    return args


def verify_build(out: Path) -> dict:
    """Verify that all packaged files came from the same canonical build."""
    manifest_path = out / "byod-build-manifest.json"
    if not manifest_path.is_file():
        raise RuntimeError(f"missing build manifest: {manifest_path}")
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"cannot read build manifest {manifest_path}: {exc}") from exc

    recorded_files = manifest.get("files", {})
    for name in required_files(out, recorded_files):
        path = out / name
        if not path.is_file():
            raise RuntimeError(f"missing runtime file: {path}")
        expected = recorded_files.get(name, {}).get("sha256")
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


def runtime_files(out: Path) -> list[Path]:
    files: list[Path] = []
    for path in sorted(out.iterdir(), key=lambda item: item.name.lower()):
        if not path.is_file():
            continue
        if path.name in RUNTIME_FILES or path.suffix.lower() in RUNTIME_SUFFIXES:
            files.append(path)
    for name in REQUIRED_FILES:
        path = out / name
        if path not in files:
            files.append(path)
    return sorted(set(files), key=lambda item: item.name.lower())


def declared_runtime_files(out: Path, dependencies: Path) -> list[Path]:
    """Select distribution files from the current target, not leftover outputs.

    GN also lists build-time DevTools sources and PDBs. Retain the distribution
    layout supported below; never copy gen/, obj/, or files outside out/.
    """
    names = {"byod-build-manifest.json"}
    for name in VISUAL_ELEMENTS_FILES:
        if (out / name).is_file():
            names.add(name)
    for line in dependencies.read_text(encoding="utf-8-sig").splitlines():
        if not line.strip():
            continue
        path = PurePosixPath(line.strip().replace("\\", "/"))
        if path.is_absolute() or ".." in path.parts or ":" in str(path):
            raise RuntimeError(f"unsafe runtime dependency: {line}")
        if (len(path.parts) == 1 and
                (path.name in RUNTIME_FILES or
                 path.suffix.lower() in RUNTIME_SUFFIXES | {".exe"})):
            names.add(path.as_posix())
        elif len(path.parts) > 1 and path.parts[0] in RUNTIME_DIRECTORIES:
            names.add(path.as_posix())
    missing = set(required_files(out)) - names
    if missing:
        raise RuntimeError("GN runtime dependencies omit required files: " +
                           ", ".join(sorted(missing)))
    files = []
    for name in sorted(names):
        source = out / name
        if not source.resolve().is_relative_to(out.resolve()):
            raise RuntimeError(f"runtime dependency leaves output directory: {name}")
        if not source.is_file():
            raise RuntimeError(f"missing declared runtime file: {name}")
        files.append(source)
    return files


def copy_runtime(out: Path, stage: Path, dependencies: Path | None = None) -> None:
    stage.mkdir(parents=True, exist_ok=True)
    if dependencies:
        for source in declared_runtime_files(out, dependencies):
            target = stage / source.relative_to(out)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
        return
    for path in runtime_files(out):
        shutil.copy2(path, stage / path.name)
    for name in RUNTIME_DIRECTORIES:
        source = out / name
        if source.is_dir():
            shutil.copytree(source, stage / name)


def copy_license_notices(root: Path, stage: Path) -> None:
    """Ship source and reused patch licenses inside the signed payload."""
    chromium_license = root / "LICENSE"
    if not chromium_license.is_file():
        raise RuntimeError(f"missing Chromium license: {chromium_license}")
    shutil.copy2(chromium_license, stage / "LICENSE.chromium.txt")
    if (root / "net/traffic_annotation/byod_google_services.h").is_file():
        patch_license = (Path(__file__).resolve().parent / "patches" /
                         "google-services" / "LICENSE.ungoogled-chromium")
        if not patch_license.is_file():
            raise RuntimeError(f"missing service-removal patch license: {patch_license}")
        shutil.copy2(patch_license, stage / "LICENSE.ungoogled-chromium.txt")


WIZARD = Path(__file__).resolve().parent / "build" / "windows-installer"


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


def compiler() -> Path:
    framework = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Microsoft.NET"
    for arch in ("Framework64", "Framework"):
        csc = framework / arch / "v4.0.30319" / "csc.exe"
        if csc.is_file() and (csc.parent / "WPF/PresentationFramework.dll").is_file():
            return csc
    raise RuntimeError("Windows .NET Framework 4.8 with WPF is required for the setup wizard")


def compile_exe(output: Path, work: Path, version: str, resources: dict[str, Path],
                total: int = 0, launch: bool = False) -> None:
    csc = compiler()
    wizard = total > 0
    title = "BYOD Browser Setup" if wizard else "Uninstall BYOD Browser"
    metadata = work / ("SetupInfo.cs" if wizard else "UninstallInfo.cs")
    file_version = "0.0.0.0" if version == "development" else version
    metadata.write_text(f'''using System.Reflection;
[assembly: AssemblyTitle("{title}")]
[assembly: AssemblyProduct("BYOD Browser")]
[assembly: AssemblyCompany("Bit Precise, LLC")]
[assembly: AssemblyFileVersion("{file_version}")]
[assembly: AssemblyInformationalVersion("{version}")]
internal static class Build {{
    internal const string Version = "{version}";
    internal const long TotalBytes = {total}L;
    internal static readonly bool Launch = {str(launch).lower()};
}}
''', encoding="utf-8")
    app_manifest = WIZARD / "app.manifest"
    if not wizard:
        # Only the standalone uninstaller requires elevation at startup.
        elevated = work / "Uninstall.manifest"
        elevated.write_text(app_manifest.read_text(encoding="utf-8").replace(
            'level="asInvoker"', 'level="requireAdministrator"'), encoding="utf-8")
        app_manifest = elevated
    flags = [
        str(csc), "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
        "/codepage:65001", f"/out:{output}", f"/win32icon:{WIZARD / 'Byod.ico'}",
        f"/win32manifest:{app_manifest}",
        *(f"/resource:{path},{name}" for name, path in resources.items()),
    ]
    if wizard:
        flags.extend(f"/reference:{csc.parent / 'WPF' / lib}" for lib in (
            "WindowsBase.dll", "PresentationCore.dll", "PresentationFramework.dll"))
        flags.extend(["/reference:System.Xaml.dll", "/reference:System.IO.Compression.dll"])
        sources = [WIZARD / name for name in (
            "Wizard.cs", "Install.cs", "MachineInstall.cs", "LegacyInstall.cs", "SetupDiagnostics.cs")]
    else:
        flags.append("/reference:System.Windows.Forms.dll")
        sources = [WIZARD / "Uninstall.cs"]
    subprocess.run([*flags, str(metadata), str(WIZARD / "Shared.cs"), *map(str, sources)], check=True)


def staged_files(stage: Path) -> list[Path]:
    files = sorted(p for p in stage.rglob("*") if p.is_file())
    for path in files:
        relative = path.relative_to(stage)
        if relative.parts[0].casefold() == "user data" or any(
                c in relative.as_posix() for c in "\r\n"):
            raise RuntimeError(f"Unexpected installer file: {relative}")
    return files


def add_uninstaller(stage: Path, work: Path, version: str) -> None:
    (stage / "byod-browser.version").write_text(version + "\n", encoding="ascii")
    inventory = work / "InstalledFiles.txt"
    inventory.write_text("".join(p.relative_to(stage).as_posix() + "\n"
                                 for p in staged_files(stage)), encoding="utf-8")
    compile_exe(stage / "Uninstall.exe", work, version, {"InstalledFiles.txt": inventory})


def build_wizard(stage: Path, work: Path, output: Path, version: str, launch: bool) -> None:
    files = staged_files(stage)
    total = sum(p.stat().st_size for p in files)
    checksums = work / "Files.sha256"
    payload = work / "BYOD-Browser-payload.zip"
    with zipfile.ZipFile(payload, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as archive, \
            checksums.open("w", encoding="utf-8") as hashes:
        for path in files:
            name = path.relative_to(stage).as_posix()
            hashes.write(f"{sha256(path)}  {name}\n")
            archive.write(path, name)
    compile_exe(output, work, version, {
        "ByodPayload.zip": payload, "Files.sha256": checksums,
        "Wizard.xaml": WIZARD / "Wizard.xaml", "Byod.ico": WIZARD / "Byod.ico",
    }, total, launch)


def sign_path(path: Path, args: argparse.Namespace) -> None:
    helper = Path(__file__).resolve().parent / "build" / "sign-windows-artifacts.ps1"
    for required in (helper, args.signing_metadata, args.signtool, args.signing_dlib):
        if not required.is_file():
            raise RuntimeError(f"missing signing input: {required}")
    subprocess.run([
        "powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
        "-File", str(helper), "-Path", str(path),
        "-Metadata", str(args.signing_metadata.resolve()),
        "-SignTool", str(args.signtool.resolve()),
        "-Dlib", str(args.signing_dlib.resolve()),
        "-Publisher", args.signing_publisher,
    ], check=True)


def sign_staged_runtime(stage: Path, manifest: dict, args: argparse.Namespace) -> None:
    # Validate the copies before changing them; never sign the canonical out/ tree.
    for name in required_files(stage, manifest["files"]):
        if sha256(stage / name) != manifest["files"][name]["sha256"]:
            raise RuntimeError(f"staged runtime changed before signing: {name}")
    original_manifest_hash = sha256(stage / "byod-build-manifest.json")
    sign_path(stage, args)
    packaged = copy.deepcopy(manifest)
    packaged["build_files"] = copy.deepcopy(manifest["files"])
    for path in sorted(stage.rglob("*")):
        if not path.is_file():
            continue
        name = path.relative_to(stage).as_posix()
        if name in packaged["files"] or path.suffix.lower() in {".exe", ".dll"}:
            stat = path.stat()
            packaged["files"][name] = {
                "sha256": sha256(path), "size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
            }
    metadata = json.loads(args.signing_metadata.read_text(encoding="utf-8-sig"))
    packaged["signing"] = {
        "provider": "Azure Artifact Signing",
        "endpoint": metadata["Endpoint"],
        "account": metadata["CodeSigningAccountName"],
        "certificate_profile": metadata["CertificateProfileName"],
        "publisher": args.signing_publisher,
        "packaged_utc": datetime.now(timezone.utc).isoformat(),
        "source_manifest_sha256": original_manifest_hash,
    }
    (stage / "byod-build-manifest.json").write_text(
        json.dumps(packaged, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    args = parse_args()
    out = args.out.resolve()
    output = args.output.resolve()
    work = (args.work_dir or output.parent / "byod-installer-work").resolve()
    stage = work / "stage"
    created = False
    try:
        manifest = verify_build(out)
        version = build_version(args.root, manifest, args.version)
        compiler()
        work.mkdir(parents=True, exist_ok=False)
        created = True
        copy_runtime(out, stage, args.runtime_deps)
        copy_license_notices(args.root.resolve(), stage)
        add_uninstaller(stage, work, version)
        if args.signing_metadata:
            sign_staged_runtime(stage, manifest, args)

        output.parent.mkdir(parents=True, exist_ok=True)
        # Only replace a prior artifact after compilation and optional signing succeed.
        with tempfile.TemporaryDirectory(prefix="byod-setup-", dir=output.parent) as temp:
            candidate = Path(temp) / output.name
            build_wizard(stage, work, candidate, version, not args.no_launch)
            if not candidate.is_file() or not candidate.stat().st_size:
                raise RuntimeError("The compiler did not produce a Windows installer")
            if args.signing_metadata:
                sign_path(candidate, args)
            checksum = sha256(candidate)
            candidate.replace(output)
        Path(str(output) + ".sha256").write_text(
            f"{checksum}  {output.name}\n", encoding="utf-8", newline="\n")
        print(f"SETUP={output}")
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
