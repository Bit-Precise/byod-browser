#!/usr/bin/env bash
# Re-signs, notarizes, staples, and Gatekeeper-verifies a macOS BYOD Browser DMG
# using Bit-Precise's Developer ID Application certificate and App Store Connect
# Notary API key (modeled on Bit-Precise/agentd/scripts/release/sign-macos.sh).
#
# Usage:
#   build/macos-installer/sign-macos-dmg.sh <input-dmg> <output-dmg> <version>
#
# Environment (Bit-Precise org variables and secrets):
#   APPLE_APPLICATION_IDENTITY APPLE_TEAM_ID APPLE_NOTARY_KEY_ID APPLE_NOTARY_ISSUER_ID
#   APPLE_APPLICATION_P12_BASE64 APPLE_APPLICATION_P12_PASSWORD APPLE_NOTARY_KEY_P8_BASE64
# SKIP_NOTARIZE=1 signs and verifies Hardened Runtime + entitlements only (for dry-run tests).
set -euo pipefail

in_dmg=${1:?usage: sign-macos-dmg.sh <input-dmg> <output-dmg> <version>}
out_dmg=${2:?usage: sign-macos-dmg.sh <input-dmg> <output-dmg> <version>}
version=${3:?usage: sign-macos-dmg.sh <input-dmg> <output-dmg> <version>}
dry=${SKIP_NOTARIZE:-}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
in_dmg="$(cd "$(dirname "$in_dmg")" && pwd)/$(basename "$in_dmg")"
mkdir -p "$(dirname "$out_dmg")"
out_dmg="$(cd "$(dirname "$out_dmg")" && pwd)/$(basename "$out_dmg")"

required="APPLE_APPLICATION_IDENTITY APPLE_TEAM_ID APPLE_APPLICATION_P12_BASE64 APPLE_APPLICATION_P12_PASSWORD"
[ "$dry" = 1 ] || required="$required APPLE_NOTARY_KEY_ID APPLE_NOTARY_ISSUER_ID APPLE_NOTARY_KEY_P8_BASE64"
for v in $required; do
  [ -n "${!v:-}" ] || { echo "missing signing configuration: $v" >&2; exit 1; }
done

work=$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/byod-sign.XXXXXX")
mount_dir="$work/mnt"
dmg_root="$work/dmg-root"
keychain="$work/signing.keychain-db"
kcpass=$(/usr/bin/openssl rand -hex 24)
old_keychains=$(security list-keychains -d user | sed 's/"//g')

cleanup() {
  hdiutil detach "$mount_dir" -quiet >/dev/null 2>&1 || true
  security list-keychains -d user -s $old_keychains >/dev/null 2>&1 || true
  security delete-keychain "$keychain" >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT

# 1. Temporary signing keychain (ephemeral for this run only).
printf '%s' "$APPLE_APPLICATION_P12_BASE64" | base64 --decode > "$work/app.p12"
security create-keychain -p "$kcpass" "$keychain"
security set-keychain-settings -lut 21600 "$keychain"
security unlock-keychain -p "$kcpass" "$keychain"
security import "$work/app.p12" -k "$keychain" -P "$APPLE_APPLICATION_P12_PASSWORD" -T /usr/bin/codesign >/dev/null
security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$kcpass" "$keychain" >/dev/null
security list-keychains -d user -s "$keychain" $old_keychains
if ! security find-identity -p codesigning "$keychain" | grep -qF "\"$APPLE_APPLICATION_IDENTITY\""; then
  echo "identity not found in imported certificate: $APPLE_APPLICATION_IDENTITY" >&2
  security find-identity -p codesigning "$keychain" >&2
  exit 1
fi
if [ "$dry" != 1 ]; then
  printf '%s' "$APPLE_NOTARY_KEY_P8_BASE64" | base64 --decode > "$work/notary.p8"
fi

notary() {
  xcrun notarytool "$@" \
    --key "$work/notary.p8" \
    --key-id "$APPLE_NOTARY_KEY_ID" \
    --issuer "$APPLE_NOTARY_ISSUER_ID"
}

field() {
  python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get(sys.argv[2], ""))' "$1" "$2" 2>/dev/null || true
}

staple_with_retry() {
  local target="$1"
  local attempt=1
  until xcrun stapler staple --verbose "$target"; do
    if [ "$attempt" -ge 5 ]; then
      echo "failed to staple $target after $attempt attempts" >&2
      exit 1
    fi
    attempt=$((attempt + 1))
    sleep 10
  done
  xcrun stapler validate --verbose "$target"
}

ts_flag="--timestamp"
[ "$dry" = 1 ] && ts_flag="--timestamp=none"

sign_item() {
  local target="$1"
  shift
  codesign --force "$ts_flag" --sign "$APPLE_APPLICATION_IDENTITY" --keychain "$keychain" "$@" "$target"
}

# 2. Extract BYOD Browser.app from input DMG.
mkdir -p "$mount_dir" "$dmg_root"
hdiutil attach "$in_dmg" -nobrowse -readonly -mountpoint "$mount_dir" -quiet
if [ ! -d "$mount_dir/BYOD Browser.app" ]; then
  echo "BYOD Browser.app not found in $in_dmg" >&2
  exit 1
fi
ditto "$mount_dir/BYOD Browser.app" "$dmg_root/BYOD Browser.app"
hdiutil detach "$mount_dir" -quiet
xattr -cr "$dmg_root/BYOD Browser.app" 2>/dev/null || true

app="$dmg_root/BYOD Browser.app"
fw="$app/Contents/Frameworks/Chromium Framework.framework"
fw_ver="$(python3 -c '
from pathlib import Path, sys
versions = Path(sys.argv[1]) / "Versions"
dirs = [p for p in sorted(versions.iterdir()) if p.is_dir() and not p.is_symlink() and p.name != "Current"]
assert dirs, f"no framework version dir in {versions}"
print(dirs[-1])
' "$fw")"

# Ensure AlertNotificationService helper bundle ID matches outer bundle ID.
alert_plist="$fw_ver/Helpers/Chromium Helper (Alerts).app/Contents/Info.plist"
if [ -f "$alert_plist" ]; then
  python3 - "$alert_plist" <<'PY'
import plistlib, sys
from pathlib import Path
p = Path(sys.argv[1])
info = plistlib.loads(p.read_bytes())
info["CFBundleIdentifier"] = "cn.ac.cs.byod-browser.framework.AlertNotificationService"
info["CFBundleDisplayName"] = "BYOD Browser Helper (Alerts)"
p.write_bytes(plistlib.dumps(info, fmt=plistlib.FMT_XML))
PY
fi

# 3. Inside-out Developer ID Hardened Runtime signing (matching Chromium mac signing parts.py).
full_opts="kill,library,restrict,runtime"
jit_opts="kill,restrict,runtime"

if [ -d "$fw_ver/Libraries" ]; then
  for dylib in "$fw_ver/Libraries"/*.dylib; do
    [ -e "$dylib" ] || continue
    [ -L "$dylib" ] && continue
    sign_item "$dylib"
  done
fi

if [ -d "$fw_ver/Helpers" ]; then
  for item in "$fw_ver/Helpers"/*; do
    [ -e "$item" ] || continue
    [ -L "$item" ] && continue
    if [ -f "$item" ] && [ -x "$item" ]; then
      if [ "$(basename "$item")" = "web_app_shortcut_copier" ]; then
        sign_item "$item" --identifier "org.chromium.Chromium.web_app_shortcut_copier" --options "$full_opts"
      else
        sign_item "$item" --options "$full_opts"
      fi
    fi
  done

  for helper in "$fw_ver/Helpers"/*.app; do
    [ -d "$helper" ] || continue
    [ -L "$helper" ] && continue
    case "$(basename "$helper")" in
      *"(Renderer).app")
        sign_item "$helper" --options "$jit_opts" --entitlements "$SCRIPT_DIR/helper-renderer-entitlements.plist"
        ;;
      *"(GPU).app")
        sign_item "$helper" --options "$jit_opts" --entitlements "$SCRIPT_DIR/helper-gpu-entitlements.plist"
        ;;
      *)
        sign_item "$helper" --options "$full_opts"
        ;;
    esac
  done
fi

# Update sealed inner manifest hashes + signing provenance before sealing Chromium Framework.
python3 - "$app" "$fw_ver" "$APPLE_APPLICATION_IDENTITY" <<'PY'
import hashlib, json, sys
from datetime import datetime, timezone
from pathlib import Path

app = Path(sys.argv[1])
fw_ver = Path(sys.argv[2])
identity = sys.argv[3]
manifest_path = fw_ver / "Resources" / "byod-build-manifest.json"
if manifest_path.is_file():
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    prefix = "Chromium.app/"
    files = {}
    for name, meta in data.get("files", {}).items():
        rel = name[len(prefix):] if name.startswith(prefix) else name
        p = app / rel
        if p.is_file():
            h = hashlib.sha256(p.read_bytes()).hexdigest()
            st = p.stat()
            files[name] = {"sha256": h, "size": st.st_size, "mtime_ns": st.st_mtime_ns}
        else:
            files[name] = meta
    data["files"] = files
    data["packaged_utc"] = datetime.now(timezone.utc).isoformat()
    data["signing"] = {
        "provider": "Apple Developer ID",
        "identity": identity,
    }
    manifest_path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
PY

sign_item "$fw_ver"
sign_item "$fw"
sign_item "$app" --options "$full_opts" --entitlements "$SCRIPT_DIR/app-entitlements.plist"

codesign --verify --deep --strict --verbose=2 "$app"
info=$(codesign -dv --verbose=2 "$app" 2>&1)
grep -q 'runtime' <<<"$info" || { echo "outer app missing hardened runtime flag" >&2; echo "$info" >&2; exit 1; }
if [ "$dry" != 1 ]; then
  grep -q '^Authority=Developer ID Application: ' <<<"$info" || { echo "missing Developer ID authority" >&2; echo "$info" >&2; exit 1; }
  grep -qx "TeamIdentifier=$APPLE_TEAM_ID" <<<"$info" || { echo "TeamIdentifier mismatch" >&2; echo "$info" >&2; exit 1; }
  grep -q '^Timestamp=' <<<"$info" || { echo "missing secure timestamp" >&2; echo "$info" >&2; exit 1; }
fi

# 4. Notarize & staple the .app bundle first (Chromium pipeline.py pattern).
if [ "$dry" != 1 ]; then
  app_zip="$work/BYODBrowser-${version}-app.zip"
  (cd "$dmg_root" && ditto -c -k --sequesterRsrc --keepParent "BYOD Browser.app" "$app_zip")
  app_notary_json="$work/notary-app.json"
  notary submit "$app_zip" --wait --timeout 45m --output-format json > "$app_notary_json" || true
  status=$(field "$app_notary_json" status)
  id=$(field "$app_notary_json" id)
  echo "app notarization: ${status:-unknown} (${id:-no id})"
  if [ "$status" != "Accepted" ]; then
    cat "$app_notary_json" >&2 || true
    [ -n "$id" ] && notary log "$id" >&2 || true
    exit 1
  fi
  for helper in "$fw_ver/Helpers"/*.app; do
    [ -d "$helper" ] || continue
    [ -L "$helper" ] && continue
    staple_with_retry "$helper"
  done
  staple_with_retry "$app"
  spctl_app=$(spctl --assess --type execute -vv "$app" 2>&1)
  echo "$spctl_app"
  grep -q 'Notarized Developer ID' <<<"$spctl_app"
fi

create_dmg_with_retry() {
  local src="$1"
  local dst="$2"
  local vol="$3"
  local attempt=1
  while true; do
    rm -f "$dst"
    if hdiutil create -volname "$vol" -srcfolder "$src" -ov -format UDZO "$dst"; then
      return 0
    fi
    if [ "$attempt" -ge 4 ]; then
      echo "hdiutil create failed after $attempt attempts" >&2
      return 1
    fi
    attempt=$((attempt + 1))
    sleep 3
  done
}

# 5. Assemble clean drag-and-drop DMG (BYOD Browser.app + /Applications symlink), sign, notarize, and staple DMG.
ln -s /Applications "$dmg_root/Applications"
candidate_dmg="$work/$(basename "$out_dmg")"
create_dmg_with_retry "$dmg_root" "$candidate_dmg" "BYOD Browser ${version}"
sign_item "$candidate_dmg" --identifier "BYODBrowser-${version}"
codesign --verify --verbose=2 "$candidate_dmg"

if [ "$dry" != 1 ]; then
  dmg_notary_json="$work/notary-dmg.json"
  notary submit "$candidate_dmg" --wait --timeout 45m --output-format json > "$dmg_notary_json" || true
  status=$(field "$dmg_notary_json" status)
  id=$(field "$dmg_notary_json" id)
  echo "dmg notarization: ${status:-unknown} (${id:-no id})"
  if [ "$status" != "Accepted" ]; then
    cat "$dmg_notary_json" >&2 || true
    [ -n "$id" ] && notary log "$id" >&2 || true
    exit 1
  fi
  staple_with_retry "$candidate_dmg"
  spctl_dmg=$(spctl --assess --type open --context context:primary-signature -vv "$candidate_dmg" 2>&1)
  echo "$spctl_dmg"
  grep -q 'Notarized Developer ID' <<<"$spctl_dmg"
fi

mv -f "$candidate_dmg" "$out_dmg"
(cd "$(dirname "$out_dmg")" && shasum -a 256 "$(basename "$out_dmg")" > "$(basename "$out_dmg").sha256")
cat "${out_dmg}.sha256"
