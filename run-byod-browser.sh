#!/usr/bin/env bash
# Install (if needed from a local .dmg) and launch BYOD Browser on macOS.
# Optional first argument: URL to open. Default is grips://exam.cs.ac.cn/.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
URL="${1:-grips://exam.cs.ac.cn/}"
PROFILE="${BYOD_USER_DATA_DIR:-$HOME/Library/Application Support/BYOD Browser}"

if [[ -d "/Applications/BYOD Browser.app" ]]; then
  APP="/Applications/BYOD Browser.app"
elif [[ -d "$HOME/Applications/BYOD Browser.app" ]]; then
  APP="$HOME/Applications/BYOD Browser.app"
else
  APP=""
fi

find_dmg() {
  if [[ -n "${BYOD_DMG:-}" && -f "$BYOD_DMG" ]]; then
    echo "$BYOD_DMG"
    return 0
  fi
  local candidate
  for dir in "$SCRIPT_DIR" "$SCRIPT_DIR/dist"; do
    candidate="$(ls -1t "$dir"/BYOD-Browser-*.dmg 2>/dev/null | head -n 1 || true)"
    if [[ -n "$candidate" && -f "$candidate" ]]; then
      echo "$candidate"
      return 0
    fi
  done
  return 1
}

install_from_dmg() {
  local dmg="$1"
  local mount_dir
  mount_dir="$(mktemp -d -t byod-dmg-mount)"
  cleanup_mount() {
    hdiutil detach "$mount_dir" -quiet >/dev/null 2>&1 || true
    rmdir "$mount_dir" 2>/dev/null || true
  }
  trap cleanup_mount RETURN

  echo "Mounting $dmg ..."
  hdiutil attach "$dmg" -nobrowse -readonly -mountpoint "$mount_dir" -quiet
  if [[ ! -d "$mount_dir/BYOD Browser.app" ]]; then
    echo "ERROR: BYOD Browser.app not found inside $dmg" >&2
    return 1
  fi

  local target_dir="/Applications"
  if [[ ! -w "/Applications" ]]; then
    target_dir="$HOME/Applications"
    mkdir -p "$target_dir"
  fi
  APP="$target_dir/BYOD Browser.app"
  echo "Installing BYOD Browser to $APP ..."
  rm -rf "$APP"
  ditto "$mount_dir/BYOD Browser.app" "$APP"
  # Clear Gatekeeper quarantine attribute on unsigned local test builds if present.
  xattr -dr com.apple.quarantine "$APP" 2>/dev/null || true
}

if [[ -z "$APP" ]]; then
  if DMG_PATH="$(find_dmg)"; then
    install_from_dmg "$DMG_PATH"
  elif [[ -d "$SCRIPT_DIR/out/Grips/Chromium.app" ]]; then
    APP="$SCRIPT_DIR/out/Grips/Chromium.app"
  else
    echo "ERROR: BYOD Browser.app is not installed and no BYOD-Browser-*.dmg was found." >&2
    echo "Place BYOD-Browser-*.dmg in $SCRIPT_DIR (or dist/) or set BYOD_DMG=/path/to/dmg." >&2
    exit 1
  fi
fi

CHROME_BIN="$APP/Contents/MacOS/Chromium"
if [[ ! -x "$CHROME_BIN" ]]; then
  echo "ERROR: Browser executable not found or not executable: $CHROME_BIN" >&2
  exit 1
fi

mkdir -p "$PROFILE"
echo "Starting BYOD Browser..."
echo "App:     $APP"
echo "Profile: $PROFILE"
echo "URL:     $URL"

"$CHROME_BIN" \
  --user-data-dir="$PROFILE" \
  --no-first-run \
  --no-default-browser-check \
  "$URL" >/dev/null 2>&1 &
disown
