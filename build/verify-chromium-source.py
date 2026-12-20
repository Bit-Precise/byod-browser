"""Verify the pinned BYOD Chromium source tree without changing the checkout."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile


TOOLS = Path(__file__).resolve().parents[1]


def patch_list(snapshot: dict) -> list[str]:
    if "patches" in snapshot:
        return list(snapshot["patches"])
    return [snapshot["patch"]]


def verify_inputs(platform: str = "windows") -> dict:
    pin = dict(re.findall(r'^export CHROMIUM_(\w+)="([^"]+)"',
                          (TOOLS / "build/chromium-version.env").read_text(), re.M))
    if platform == "macos":
        name = f"chromium-{pin['MILESTONE']}-macos-source-snapshot.json"
    elif platform == "windows":
        name = f"chromium-{pin['MILESTONE']}-source-snapshot.json"
    else:
        raise ValueError(f"Unsupported platform: {platform}")
    snapshot = json.loads((TOOLS / "build" / name).read_text(encoding="utf-8"))
    if (snapshot["version"] != pin["TAG"] or snapshot["upstream_commit"] != pin["COMMIT"]
            or pin["TAG"].split(".")[0] != pin["MILESTONE"]):
        raise ValueError("Chromium version pin and source snapshot disagree")
    if "patches" in snapshot:
        patches = snapshot["patches"]
        digests = snapshot.get("patches_sha256", [])
        if not patches or len(patches) != len(digests):
            raise ValueError("Patch list and patches_sha256 disagree")
        for rel, expected in zip(patches, digests):
            path = TOOLS / rel
            if hashlib.sha256(path.read_bytes()).hexdigest() != expected:
                raise ValueError(f"SHA-256 mismatch for {path}")
    else:
        path = TOOLS / snapshot["patch"]
        if hashlib.sha256(path.read_bytes()).hexdigest() != snapshot["patch_sha256"]:
            raise ValueError(f"SHA-256 mismatch for {path}")
    for key in ("args", "service_manifest"):
        path = TOOLS / snapshot[key]
        if hashlib.sha256(path.read_bytes()).hexdigest() != snapshot[key + "_sha256"]:
            raise ValueError(f"SHA-256 mismatch for {path}")
    service = json.loads((TOOLS / snapshot["service_manifest"]).read_text(encoding="utf-8"))
    if service["source_revision"] != pin["COMMIT"]:
        raise ValueError("Service annotations were extracted from a different revision")
    return snapshot


def verify_source(root, snapshot, replay=False):
    def git(*args, env=None):
        return subprocess.check_output(
            ["git.exe" if os.name == "nt" else "git", *args],
            cwd=root, env=env, text=True, encoding="utf-8").strip()

    if git("rev-parse", "--show-prefix"):
        raise ValueError("Pass the Chromium src directory as --root")
    version = dict(line.split("=", 1) for line in
                   (root / "chrome/VERSION").read_text().splitlines() if "=" in line)
    if ".".join(version[k] for k in ("MAJOR", "MINOR", "BUILD", "PATCH")) != snapshot["version"]:
        raise ValueError("Unexpected chrome/VERSION")

    expected = snapshot.get("source_tree")
    base_tree = snapshot.get("base_source_tree")
    patches = patch_list(snapshot)
    replayed_tree = None
    if replay:
        # Replay directly into a disposable index. This works even with a
        # staged patch and never overwrites the user's worktree or index.
        with tempfile.TemporaryDirectory(prefix="byod-chromium-") as tmp:
            env = dict(os.environ, GIT_INDEX_FILE=str(Path(tmp) / "index"))
            git("read-tree", snapshot["upstream_commit"], env=env)
            for index, rel in enumerate(patches):
                patch_path = Path(rel) if Path(rel).is_absolute() else TOOLS / rel
                git("apply", "--cached", "--whitespace=error-all",
                    str(patch_path), env=env)
                if index == 0 and base_tree and git("write-tree", env=env) != base_tree:
                    raise ValueError("Base patch tree differs from base_source_tree")
            replayed_tree = git("write-tree", env=env)
            if expected and replayed_tree != expected:
                raise ValueError("Replayed source tree differs from the snapshot")
            affected = set(git("diff", "--cached", "--name-only",
                               snapshot["upstream_commit"], env=env).splitlines())
            if affected != set(snapshot["affected_files_sha256"]):
                raise ValueError("Snapshot file list differs from the replayed patch")

    actual_tree = git("write-tree")
    target_tree = expected or replayed_tree
    if target_tree and actual_tree != target_tree:
        raise ValueError("Checkout index does not match the BYOD source tree")
    if not target_tree:
        affected = set(git("diff", "--cached", "--name-only",
                           snapshot["upstream_commit"]).splitlines())
        if affected != set(snapshot["affected_files_sha256"]):
            raise ValueError("Checkout staged/committed file list differs from snapshot")
    git("diff", "--quiet", "--ignore-submodules=all", "--")
    for name, digest in snapshot["affected_files_sha256"].items():
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != digest:
            raise ValueError(f"SHA-256 mismatch for {name}")
    return actual_tree


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, required=True)
    parser.add_argument("--platform", choices=("windows", "macos"), default="windows",
                        help="Target platform snapshot to verify (default: windows)")
    parser.add_argument("--replay", action="store_true",
                        help="Also rebuild the source tree from the upstream Git object")
    args = parser.parse_args()
    snapshot = verify_inputs(args.platform)
    tree = verify_source(args.root.resolve(strict=True), snapshot, args.replay)
    print(f"Verified Chromium {snapshot['version']} ({args.platform}) tree {tree} "
          f"and {len(snapshot['affected_files_sha256'])} BYOD file hashes")


if __name__ == "__main__":
    main()
