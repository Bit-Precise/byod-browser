#!/usr/bin/env python3
"""Write or verify the integrity record for a Grips Chromium output."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path
import subprocess
import sys


SCHEMA = 1
REQUIRED_FILES = (
    "chrome.exe",
    "chrome.dll",
    "resources.pak",
    "icudtl.dat",
    "v8_context_snapshot.bin",
)

MAC_APP_NAME = "Chromium.app"


def mac_framework_version_dir(out: Path, recorded: dict | None = None) -> Path | None:
    if recorded:
        prefix = f"{MAC_APP_NAME}/Contents/Frameworks/Chromium Framework.framework/Versions/"
        for key in recorded:
            if key.startswith(prefix):
                rest = key[len(prefix):]
                version = rest.split("/", 1)[0]
                if version and version != "Current":
                    return out / prefix.rstrip("/") / version
    versions_dir = (
        out / MAC_APP_NAME / "Contents" / "Frameworks"
        / "Chromium Framework.framework" / "Versions"
    )
    if not versions_dir.is_dir():
        return None
    candidates = [
        p for p in sorted(versions_dir.iterdir())
        if p.is_dir() and not p.is_symlink() and p.name != "Current"
    ]
    if candidates:
        return candidates[-1]
    current = versions_dir / "Current"
    if current.is_dir():
        return current
    return None


def mac_required_files(out: Path, recorded: dict | None = None) -> tuple[str, ...]:
    fw_dir = mac_framework_version_dir(out, recorded)
    if fw_dir is None:
        raise RuntimeError(f"missing macOS framework version directory under {out / MAC_APP_NAME}")
    fw_rel = fw_dir.relative_to(out).as_posix()
    res_rel = f"{fw_rel}/Resources"
    v8_candidates = (
        f"{res_rel}/v8_context_snapshot.arm64.bin",
        f"{res_rel}/v8_context_snapshot.x86_64.bin",
        f"{res_rel}/v8_context_snapshot.bin",
    )
    selected_v8 = None
    for candidate in v8_candidates:
        if recorded and candidate in recorded:
            selected_v8 = candidate
            break
    if selected_v8 is None:
        for candidate in v8_candidates:
            if (out / candidate).is_file():
                selected_v8 = candidate
                break
    if selected_v8 is None:
        selected_v8 = v8_candidates[0]
    files = [
        f"{MAC_APP_NAME}/Contents/MacOS/Chromium",
        f"{fw_rel}/Chromium Framework",
        f"{fw_rel}/Helpers/chrome_crashpad_handler",
        f"{fw_rel}/Helpers/Chromium Helper (Renderer).app/Contents/MacOS/Chromium Helper (Renderer)",
        f"{res_rel}/resources.pak",
        f"{res_rel}/icudtl.dat",
        selected_v8,
    ]
    separate_renderer = f"{fw_rel}/Libraries/libchrome_renderer.dylib"
    if (recorded and separate_renderer in recorded) or (out / separate_renderer).is_file():
        files.append(separate_renderer)
    return tuple(files)


def is_macos_output(out: Path, recorded: dict | None = None) -> bool:
    if recorded:
        return any(name.startswith(f"{MAC_APP_NAME}/") for name in recorded)
    return (out / MAC_APP_NAME).is_dir() and not (out / "chrome.exe").is_file()


def required_files(out: Path, recorded: dict | None = None) -> tuple[str, ...]:
    if is_macos_output(out, recorded):
        return mac_required_files(out, recorded)
    # Chromium 160 splits the renderer into its own DLL on Windows. Older
    # monolithic builds have neither the file nor a manifest entry for it.
    renderer = "chrome_renderer.dll"
    if renderer in (recorded or {}) or (out / renderer).is_file():
        return (*REQUIRED_FILES, renderer)
    return REQUIRED_FILES


def digest(path: Path) -> str:
    value = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            value.update(chunk)
    return value.hexdigest()


def source_fingerprint(root: Path) -> str | None:
    """Hash tracked source changes, including staged and unstaged changes."""
    try:
        result = subprocess.run(
            [shutil.which("git") or "git", "-C", str(root), "diff", "--binary", "HEAD", "--"],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return hashlib.sha256(result.stdout).hexdigest()


def git_revision(root: Path) -> str | None:
    try:
        result = subprocess.run(
            [shutil.which("git") or "git", "-C", str(root), "rev-parse", "HEAD"],
            check=True,
            capture_output=True,
            text=True,
        )
    except (OSError, subprocess.CalledProcessError):
        return None
    return result.stdout.strip() or None


def collect(root: Path, out: Path) -> dict:
    files = {}
    missing = []
    mac_bundle = is_macos_output(out)
    for name in required_files(out):
        path = out / name
        if not path.is_file():
            missing.append(name)
            continue
        stat = path.stat()
        files[name] = {
            "sha256": digest(path),
            "size": stat.st_size,
            "mtime_ns": stat.st_mtime_ns,
        }
    args = out / "args.gn"
    if not args.is_file():
        missing.append("args.gn")
    if missing:
        raise RuntimeError("missing build inputs: " + ", ".join(missing))

    revision = git_revision(root)
    fingerprint = source_fingerprint(root)
    if not revision or not fingerprint:
        raise RuntimeError("cannot determine Chromium source revision and fingerprint")

    payload = {
        "schema": SCHEMA,
        "platform": "macos" if mac_bundle else "windows",
        "root": str(root.resolve()),
        "out": str(out.resolve()),
        "target": "chrome",
        "source_revision": revision,
        "source_fingerprint": fingerprint,
        "args_sha256": digest(args),
        "created_utc": datetime.now(timezone.utc).isoformat(),
        "files": files,
    }
    return payload


def write_manifest(root: Path, out: Path) -> None:
    manifest = out / "byod-build-manifest.json"
    payload = collect(root, out)
    content = json.dumps(payload, indent=2) + "\n"
    temporary = manifest.with_suffix(".json.tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(manifest)
    if is_macos_output(out, payload["files"]):
        fw_dir = mac_framework_version_dir(out, payload["files"])
        if fw_dir and (fw_dir / "Resources").is_dir():
            bundle_copy = fw_dir / "Resources" / "byod-build-manifest.json"
            bundle_tmp = bundle_copy.with_suffix(".json.tmp")
            bundle_tmp.write_text(content, encoding="utf-8")
            bundle_tmp.replace(bundle_copy)
    print(f"Wrote {manifest}")


def verify_manifest(root: Path, out: Path) -> None:
    manifest = out / "byod-build-manifest.json"
    if not manifest.is_file():
        raise RuntimeError(f"{manifest} is missing; run the canonical build first")
    try:
        payload = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"cannot read {manifest}: {exc}") from exc

    if payload.get("schema") != SCHEMA:
        raise RuntimeError("unsupported build manifest schema")
    if Path(payload.get("root", "")).resolve() != root.resolve():
        raise RuntimeError("manifest belongs to a different Chromium checkout")
    if Path(payload.get("out", "")).resolve() != out.resolve():
        raise RuntimeError("manifest belongs to a different output directory")

    expected_revision = payload.get("source_revision")
    if not expected_revision or git_revision(root) != expected_revision:
        raise RuntimeError("Chromium source revision does not match the build manifest")

    expected_source = payload.get("source_fingerprint")
    actual_source = source_fingerprint(root)
    if not expected_source or actual_source != expected_source:
        raise RuntimeError("Chromium source changes do not match the built artifacts")

    args = out / "args.gn"
    if not args.is_file() or digest(args) != payload.get("args_sha256"):
        raise RuntimeError("args.gn does not match the build manifest")

    failures = []
    recorded = payload.get("files", {})
    for name in required_files(out, recorded):
        path = out / name
        expected = recorded.get(name, {}).get("sha256")
        if not path.is_file():
            failures.append(f"{name}: missing")
        elif not expected:
            failures.append(f"{name}: absent from manifest")
        elif digest(path) != expected:
            failures.append(f"{name}: SHA-256 mismatch")
    if failures:
        raise RuntimeError("; ".join(failures))
    print(f"Verified Grips build manifest: {manifest}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("operation", choices=("write", "verify"))
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    args = parser.parse_args()
    try:
        if args.operation == "write":
            write_manifest(args.root, args.out)
        else:
            verify_manifest(args.root, args.out)
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
