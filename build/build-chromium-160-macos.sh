#!/usr/bin/env bash
# Canonical BYOD Chromium 160 macOS build script (arm64).
# Run after DEPS sync and hooks, with an independent Chromium 160 checkout.
set -euo pipefail

usage() {
  echo "Usage: $(basename "$0") <Chromium src directory> prepare|build" >&2
  exit 1
}

if [[ $# -ne 2 ]] || [[ "$2" != "prepare" && "$2" != "build" ]]; then
  usage
fi

SRC_DIR="$1"
MODE="$2"
TOOLS_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$TOOLS_DIR/.." && pwd)"

export DEPOT_TOOLS_UPDATE=0
OUT="out/Grips"
BYOD_NINJA_JOBS="${BYOD_NINJA_JOBS:-$(sysctl -n hw.ncpu 2>/dev/null || echo 8)}"

if ! [[ "$BYOD_NINJA_JOBS" =~ ^[1-9][0-9]*$ ]]; then
  echo "ERROR: BYOD_NINJA_JOBS must be a positive integer (got: $BYOD_NINJA_JOBS)." >&2
  exit 2
fi

if [[ "$(uname -s)" != "Darwin" ]]; then
  echo "ERROR: build-chromium-160-macos.sh must run on macOS." >&2
  exit 2
fi

# Prefer Homebrew / non-xcrun Python if /usr/bin/python3 would block on an
# unaccepted Xcode license prompt when Xcode.app was freshly installed.
if [[ -x "/opt/homebrew/bin/python3.14" ]] && ! command -v python3.14 >/dev/null 2>&1; then
  export PATH="/opt/homebrew/bin:$PATH"
fi

cd "$SRC_DIR"

# Ensure build/mac_files/xcode_binaries points to Xcode.app when using
# use_system_xcode = false on a local macOS host.
if grep -q '^[[:space:]]*use_system_xcode[[:space:]]*=[[:space:]]*false' "$TOOLS_DIR/chromium-160-macos-args.gn" 2>/dev/null; then
  if [[ ! -e "build/mac_files/xcode_binaries/Contents/version.plist" ]]; then
    if [[ -d "/Applications/Xcode.app/Contents/Developer" ]]; then
      mkdir -p build/mac_files
      ln -sfn /Applications/Xcode.app build/mac_files/xcode_binaries
    else
      echo "ERROR: /Applications/Xcode.app not found and build/mac_files/xcode_binaries is missing." >&2
      exit 2
    fi
  fi
  # Keep git/xcrun wrappers pointing at CommandLineTools so non-interactive
  # shells never hang on an unaccepted Xcode.app license dialog.
  if [[ -d "/Library/Developer/CommandLineTools" ]]; then
    export DEVELOPER_DIR="/Library/Developer/CommandLineTools"
  fi
else
  XCODE_DEV_DIR="$(xcode-select -p 2>/dev/null || true)"
  if [[ -z "$XCODE_DEV_DIR" || "$XCODE_DEV_DIR" == "/Library/Developer/CommandLineTools"* ]]; then
    echo "ERROR: Full Xcode.app is required to build Chromium on macOS." >&2
    exit 2
  fi
fi

# shellcheck source=chromium-version.env
source "$TOOLS_DIR/chromium-version.env"

python3 "$TOOLS_DIR/verify-chromium-source.py" --root . --platform macos --replay || exit 3

NINJA_BIN=""
if [[ -x "third_party/ninja/ninja" ]]; then
  NINJA_BIN="third_party/ninja/ninja"
elif command -v ninja >/dev/null 2>&1; then
  NINJA_BIN="$(command -v ninja)"
else
  echo "ERROR: ninja not found. Ensure depot_tools is in PATH and run 'gclient sync' + 'gclient runhooks' first." >&2
  exit 4
fi

if ! command -v gn >/dev/null 2>&1; then
  echo "ERROR: gn not found in PATH. Add depot_tools to PATH first." >&2
  exit 4
fi

mkdir -p "$OUT" || exit 5
ARGS_TEMPLATE="$TOOLS_DIR/chromium-160-macos-args.gn"
if [[ -f "$OUT/args.gn" ]]; then
  if ! cmp -s "$OUT/args.gn" "$ARGS_TEMPLATE"; then
    echo "ERROR: Existing $OUT/args.gn differs from $ARGS_TEMPLATE. Use a separate output directory or checkout." >&2
    exit 6
  fi
else
  if [[ -f "$OUT/build.ninja" ]]; then
    echo "ERROR: $OUT/build.ninja exists without args.gn." >&2
    exit 6
  fi
  cp "$ARGS_TEMPLATE" "$OUT/args.gn" || exit 6
fi

BACKUP="$OUT/byod-backup-$(date +%Y%m%d-%H%M%S)-$$"
mkdir -p "$BACKUP" || exit 7
for f in args.gn .ninja_log .ninja_deps byod-build-manifest.json; do
  if [[ -f "$OUT/$f" ]]; then
    cp -p "$OUT/$f" "$BACKUP/$f" || exit 7
  fi
done

gn gen "$OUT" --fail-on-unused-args || exit 8
# Resolve any stale generator stamp before the dry run so it sees the full graph.
"$NINJA_BIN" -C "$OUT" build.ninja || exit 8
if ! "$NINJA_BIN" -C "$OUT" -n chrome >"$BACKUP/dry-run.log" 2>&1; then
  cat "$BACKUP/dry-run.log" >&2
  exit 9
fi
echo "Ninja dry run saved in $BACKUP/dry-run.log"
tail -n 1 "$BACKUP/dry-run.log"

if [[ "$MODE" == "prepare" ]]; then
  exit 0
fi

if [[ -f "$OUT/byod-build-manifest.json" ]]; then
  mv "$OUT/byod-build-manifest.json" "$BACKUP/before-build.json" || exit 10
fi

if command -v autoninja >/dev/null 2>&1; then
  autoninja -C "$OUT" -j "$BYOD_NINJA_JOBS" chrome || exit 11
else
  "$NINJA_BIN" -C "$OUT" -j "$BYOD_NINJA_JOBS" -k 10 chrome || exit 11
fi

if [[ ! -d "$OUT/Chromium.app" ]]; then
  echo "ERROR: Expected $OUT/Chromium.app was not produced." >&2
  exit 11
fi

python3 "$TOOLS_DIR/verify-chromium-source.py" --root . --platform macos || exit 12
python3 "$REPO_DIR/grips_build_manifest.py" write --root . --out "$OUT" || exit 13
python3 "$REPO_DIR/grips_build_manifest.py" verify --root . --out "$OUT" || exit 14
python3 "$TOOLS_DIR/verify-byod-user-agent.py" \
  --chrome "$OUT/Chromium.app" \
  --version "$CHROMIUM_TAG" \
  --headless
