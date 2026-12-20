# BYOD Chromium macOS build & DMG packaging workflow

Target baseline: **Chromium 160.0.8195.45** (`c939902b6dafdbe4085a31c5703569f2efd56588`), Apple Silicon (`arm64`).

## 1. Host Prerequisites

1. **macOS arm64** with at least **130 GiB** free disk space (`df -h`).
2. **Full Xcode.app** (Command Line Tools alone are rejected by Chromium's `mac_sdk.gni`):
   ```bash
   sudo xcode-select -s /Applications/Xcode.app/Contents/Developer
   sudo xcodebuild -license accept
   xcodebuild -runFirstLaunch
   ```
3. **depot_tools** in `PATH`:
   ```bash
   DEPOT_TOOLS_DIR="$HOME/depot_tools" ./build/install-depot-tools.sh
   export PATH="$HOME/depot_tools:$PATH"
   export DEPOT_TOOLS_UPDATE=0
   ```

## 2. Source Checkout & Patch Replay

Assume this repository is cloned or synced at `byod-tools`, and `byod160` is a dedicated working directory:

```bash
mkdir -p ~/chromium-byod160 && cd ~/chromium-byod160

cat > .gclient <<'EOF'
solutions = [{
    "name": "src",
    "managed": False,
    "url": "https://chromium.googlesource.com/chromium/src.git",
    "custom_deps": {},
    "custom_vars": {},
}]
target_os = ["mac"]
EOF

git -c core.autocrlf=false clone --depth=1 --single-branch --branch 160.0.8195.45 \
  https://chromium.googlesource.com/chromium/src.git src
git -C src config core.autocrlf false
git -C src switch -c byod/160-macos

git -C src apply --check --index --whitespace=error-all \
  /Users/bytedance/projects/byod-browser/patches/chromium-160/1600-byod.patch
git -C src apply --index --whitespace=error-all \
  /Users/bytedance/projects/byod-browser/patches/chromium-160/1600-byod.patch

git -C src apply --check --index --whitespace=error-all \
  /Users/bytedance/projects/byod-browser/patches/chromium-160/1601-macos-port.patch
git -C src apply --index --whitespace=error-all \
  /Users/bytedance/projects/byod-browser/patches/chromium-160/1601-macos-port.patch

python3 /Users/bytedance/projects/byod-browser/build/verify-chromium-source.py \
  --root src --platform macos --replay
```

## 3. Sync Dependencies & Build `Chromium.app`

```bash
cd ~/chromium-byod160
gclient sync --nohooks --jobs=8 --no-history
gclient runhooks

# If Xcode 26+/27+ was installed without the optional standalone MetalToolchain
# download, apply 1602-angle-metal-runtime-shaders.patch inside third_party/angle
# so ANGLE compiles internal Metal shaders at runtime via MTLDevice:
git -C src/third_party/angle apply --check --whitespace=error-all \
  /Users/bytedance/projects/byod-browser/patches/chromium-160/1602-angle-metal-runtime-shaders.patch
git -C src/third_party/angle apply --whitespace=error-all \
  /Users/bytedance/projects/byod-browser/patches/chromium-160/1602-angle-metal-runtime-shaders.patch

# Dry-run verification (saves dry-run.log in src/out/Grips/byod-backup-*)
BYOD_NINJA_JOBS=16 /Users/bytedance/projects/byod-browser/build/build-chromium-160-macos.sh src prepare

# Full canonical build + manifest generation + isolated UA verification
BYOD_NINJA_JOBS=16 /Users/bytedance/projects/byod-browser/build/build-chromium-160-macos.sh src build
```

## 4. Package `BYOD Browser.app` into `.dmg`

```bash
python3 /Users/bytedance/projects/byod-browser/build/verify-chromium-source.py \
  --root ~/chromium-byod160/src --platform macos
python3 /Users/bytedance/projects/byod-browser/grips_build_manifest.py \
  verify --root ~/chromium-byod160/src --out ~/chromium-byod160/src/out/Grips

python3 /Users/bytedance/projects/byod-browser/make-byod-macos-dmg.py \
  --root ~/chromium-byod160/src \
  --out ~/chromium-byod160/src/out/Grips \
  --output /Users/bytedance/projects/byod-browser/dist/BYOD-Browser-160.0.8195.45-macos-arm64.dmg \
  --version 160.0.8195.45
```

- By default, `make-byod-macos-dmg.py` performs inside-out ad-hoc signing (`--codesign-identity -`) on the staged `BYOD Browser.app` without touching `src/out/Grips`, seals `byod-build-manifest.json` into `Contents/Frameworks/Chromium Framework.framework/Versions/160.0.8195.45/Resources/`, sets `CrProductDirName = BYOD Browser` (`~/Library/Application Support/BYOD Browser`), isolates Keychain storage (`BYOD Browser Safe Storage`), registers `grips://`, bundles `LICENSE.chromium.txt` and `LICENSE.ungoogled-chromium.txt`, and writes a `.dmg.sha256` file.
- For Developer ID distribution signing + Apple Notary notarization & stapling, upload the unsigned DMG to a GitHub Release on `Bit-Precise/byod-browser` and dispatch `.github/workflows/sign-macos.yml` (which runs `build/macos-installer/sign-macos-dmg.sh` inside the `release-signing` environment).

## 5. Incremental Builds

`src/out/Grips` is preserved untouched by `make-byod-macos-dmg.py`. Subsequent edits compile incrementally:

```bash
export PATH="$HOME/chromium-byod160/bin:/opt/homebrew/bin:$HOME/depot_tools:$PATH"
export DEPOT_TOOLS_UPDATE=0
autoninja -C ~/chromium-byod160/src/out/Grips chrome
python3 /Users/bytedance/projects/byod-browser/grips_build_manifest.py \
  write --root ~/chromium-byod160/src --out ~/chromium-byod160/src/out/Grips
```

## 6. Install & Launch Smoke Test

```bash
/Users/bytedance/projects/byod-browser/run-byod-browser.sh
# Or open Connect sign-in directly:
/Users/bytedance/projects/byod-browser/run-byod-browser.sh grips://login/
```

## 7. Verified Build Record (2026-12-20)

- **Source tree**: `5bd3e062a14641ae4e269ebc00319824ead7bedf` (`byod/160-macos`, 258 verified BYOD file hashes on top of `c939902b6dafdbe4085a31c5703569f2efd56588`)
- **Signed & Notarized DMG artifact**: `dist/BYOD-Browser-160.0.8195.45-macos-arm64.dmg`
  - Signer: `Developer ID Application: Bit Precise, LLC (G8Z6AQG2D6)` (`Notarized Developer ID`, stapled `.app` + `.dmg`)
  - SHA-256: `072e65781dfd0fc41d5d35d447f54d36f26a803099d2087593912e0f74fbfc55`
- **Verification**:
  - `net_unittests` (`NetUtilTest.ByodTunnelMarkerUsesAllowedProxyPort`, `NetUtilTest.RestrictedAbusePorts*`, `URLRequestTest.ByodGoogleService*`): 6/6 PASS
  - Isolated User-Agent check (navigation, `fetch`, `navigator.userAgent`): `BYODBrowser/160.0.8195.45` PASS
  - Google-free local UI + Connect navigation + NetLog guard audit (4/4 guarded background requests blocked before network with `net_error = -20`, 0 violations): PASS
  - Native VLESS v0 over XHTTP (`HTTP/1.1` & `HTTP/2.0`, 12 concurrent requests, 2,949,120 bytes echoed, untrusted inner TLS cert rejected, malformed audit rejected): PASS
  - Native page-level navigation audit (28 events across tunnel, direct, redirect, same-document, cache, failure, expiry, renderer crash, tab close, URL redaction) + diagnostics privacy & opt-out (`--byod-disable-diagnostics`, `--incognito` zero requests): PASS
  - macOS local Crashpad minidump (`<user-data-dir>/Crashpad`) & single-delivery `browser.startup.previous_crash` recovery: PASS
