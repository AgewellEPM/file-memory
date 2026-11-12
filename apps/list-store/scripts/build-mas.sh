#!/usr/bin/env bash
# Build, sign, and package the sandboxed LIST store app for Mac App Store
# submission. Fails fast on every missing prerequisite and never touches
# anything outside apps/list-store/dist-mas/.
#
# One-time owner prerequisites (App Store Connect + Keychain Access):
#   1. "3rd Party Mac Developer Application: <Team>" certificate installed.
#   2. "3rd Party Mac Developer Installer: <Team>" certificate installed.
#   3. A Mac App Store provisioning profile for com.list.memory.store saved
#      locally; pass its path as LIST_MAS_PROFILE.
#   4. An App Store Connect app record for com.list.memory.store.
#
# Usage:
#   LIST_MAS_PROFILE=~/Downloads/LIST_MAS.provisionprofile \
#   apps/list-store/scripts/build-mas.sh [--skip-build]
#
# Env:
#   LIST_MAS_APP_IDENTITY        override the application signing identity
#   LIST_MAS_INSTALLER_IDENTITY  override the installer signing identity
#   LIST_MAS_PROFILE             path to the .provisionprofile (required)
set -euo pipefail

app_dir="$(cd "$(dirname "$0")/.." && pwd)"
repo_dir="$(cd "$app_dir/../.." && pwd)"
entitlements="$repo_dir/packaging/macos/store/List.mas.entitlements"
out_dir="$app_dir/dist-mas"
skip_build=0
for argument in "$@"; do
  case "$argument" in
    --skip-build) skip_build=1 ;;
    --help|-h) sed -n '2,24p' "$0"; exit 0 ;;
    *) echo "unknown argument: $argument" >&2; exit 2 ;;
  esac
done

fail() { echo "✗ $*" >&2; exit 1; }

[[ -f "$entitlements" ]] || fail "missing entitlements file: $entitlements"
[[ -n "${LIST_MAS_PROFILE:-}" ]] || fail "LIST_MAS_PROFILE is not set (path to the Mac App Store provisioning profile)"
[[ -f "$LIST_MAS_PROFILE" ]] || fail "provisioning profile not found: $LIST_MAS_PROFILE"

identities="$(security find-identity -v -p codesigning 2>/dev/null || true)"
app_identity="${LIST_MAS_APP_IDENTITY:-$(printf '%s\n' "$identities" | sed -n 's/.*"\(3rd Party Mac Developer Application: [^"]*\)".*/\1/p' | head -1)}"
[[ -n "$app_identity" ]] || fail "no '3rd Party Mac Developer Application' identity in the keychain. Create it in App Store Connect → Certificates, install it, then rerun."
installer_identity="${LIST_MAS_INSTALLER_IDENTITY:-$(security find-identity -v 2>/dev/null | sed -n 's/.*"\(3rd Party Mac Developer Installer: [^"]*\)".*/\1/p' | head -1)}"
[[ -n "$installer_identity" ]] || fail "no '3rd Party Mac Developer Installer' identity in the keychain. Create it in App Store Connect → Certificates, install it, then rerun."

if [[ "$skip_build" -eq 0 ]]; then
  echo "▸ Building the sandboxed app bundle"
  (cd "$app_dir" && npm ci && npm run build && npm run tauri build -- --bundles app)
fi

bundle="$(find "$repo_dir/target/release/bundle/macos" -maxdepth 1 -name 'LIST.app' -print -quit 2>/dev/null || true)"
[[ -n "$bundle" ]] || fail "LIST.app was not produced under target/release/bundle/macos"

rm -rf "$out_dir"
mkdir -p "$out_dir"
cp -R "$bundle" "$out_dir/LIST.app"
cp "$LIST_MAS_PROFILE" "$out_dir/LIST.app/Contents/embedded.provisionprofile"

echo "▸ Signing with: $app_identity"
find "$out_dir/LIST.app/Contents" -type f -perm -u+x -not -path '*/Contents/MacOS/LIST' -print0 \
  | while IFS= read -r -d '' nested; do
      if file "$nested" | grep -q 'Mach-O'; then
        codesign --force --sign "$app_identity" --timestamp --entitlements "$entitlements" "$nested"
      fi
    done
codesign --force --sign "$app_identity" --timestamp --entitlements "$entitlements" "$out_dir/LIST.app"
codesign --verify --deep --strict --verbose=2 "$out_dir/LIST.app"
codesign -d --entitlements :- "$out_dir/LIST.app" | grep -q 'com.apple.security.app-sandbox' \
  || fail "signed bundle does not carry the App Sandbox entitlement"

echo "▸ Building the installer package with: $installer_identity"
productbuild --component "$out_dir/LIST.app" /Applications --sign "$installer_identity" "$out_dir/LIST.pkg"
shasum -a 256 "$out_dir/LIST.pkg" > "$out_dir/LIST.pkg.sha256"

cat <<EOF
✓ $out_dir/LIST.pkg is signed for the Mac App Store.
  Upload with Transporter or: xcrun altool --upload-package … (App Store Connect API key required).
  This script does not submit anything; review, screenshots, and privacy labels are done in App Store Connect.
EOF
