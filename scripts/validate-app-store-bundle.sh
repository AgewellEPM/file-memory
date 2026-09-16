#!/usr/bin/env bash
set -euo pipefail

repo_dir="$(cd "$(dirname "$0")/.." && pwd)"
app="${1:-$repo_dir/bar/build/DerivedData/Build/Products/Release/List.app}"
require_signing="${LIST_REQUIRE_STORE_SIGNING:-0}"

fail() {
  echo "App Store validation failed: $*" >&2
  exit 1
}

require_file() {
  [[ -f "$1" ]] || fail "missing $1"
}

plist_value() {
  /usr/libexec/PlistBuddy -c "Print :$2" "$1" 2>/dev/null
}

[[ -d "$app" ]] || fail "app bundle not found: $app"
contents="$app/Contents"
info="$contents/Info.plist"
main="$contents/MacOS/List"
backend_app="$contents/Helpers/ListBackend.app"
backend="$backend_app/Contents/MacOS/ListBackend"
backend_info="$backend_app/Contents/Info.plist"
helper="$contents/Library/LoginItems/ListActivityCollector.app"
helper_info="$helper/Contents/Info.plist"
helper_main="$helper/Contents/MacOS/ListActivityCollector"
privacy="$contents/Resources/PrivacyInfo.xcprivacy"
launch_agent="$contents/Library/LaunchAgents/com.agewellepm.list.activity-collector.plist"

for required in "$info" "$main" "$backend_info" "$backend" "$helper_info" "$helper_main" \
  "$privacy" "$launch_agent" "$contents/Resources/AppIcon.icns" \
  "$contents/Resources/app-store-privacy.html"; do
  require_file "$required"
done

plutil -lint "$info" "$backend_info" "$helper_info" "$privacy" "$launch_agent" >/dev/null
[[ "$(plist_value "$info" CFBundleIdentifier)" == "com.agewellepm.list" ]] \
  || fail "unexpected main bundle identifier"
[[ "$(plist_value "$helper_info" CFBundleIdentifier)" == \
  "com.agewellepm.list.activitycollector" ]] || fail "unexpected helper bundle identifier"
[[ "$(plist_value "$backend_info" CFBundleIdentifier)" == \
  "com.agewellepm.list.backend" ]] || fail "unexpected backend bundle identifier"
[[ "$(plist_value "$backend_info" LSBackgroundOnly)" == "true" ]] \
  || fail "backend helper must be background-only"
[[ "$(plist_value "$info" LISTAppStoreBuild)" == "true" ]] \
  || fail "LISTAppStoreBuild is not enabled"
[[ "$(plist_value "$info" LSUIElement)" == "true" ]] \
  || fail "menu bar app must set LSUIElement"
[[ "$(plist_value "$info" ITSAppUsesNonExemptEncryption)" == "false" ]] \
  || fail "export compliance declaration is missing"
[[ "$(plist_value "$info" LSMinimumSystemVersion)" == "13.0" ]] \
  || fail "deployment target must be macOS 13.0"

version="$(plist_value "$info" CFBundleShortVersionString)"
build="$(plist_value "$info" CFBundleVersion)"
[[ "$version" =~ ^[0-9]+([.][0-9]+){1,2}$ ]] || fail "invalid marketing version: $version"
[[ "$build" =~ ^[0-9]+([.][0-9]+){0,2}$ ]] || fail "invalid build number: $build"

[[ "$(plist_value "$privacy" NSPrivacyTracking)" == "false" ]] \
  || fail "privacy manifest unexpectedly enables tracking"
privacy_json="$(plutil -convert json -o - "$privacy")"
[[ "$privacy_json" == *'"NSPrivacyCollectedDataTypes":[]'* ]] \
  || fail "privacy manifest must declare no off-device data collection"
for category in FileTimestamp SystemBootTime DiskSpace UserDefaults; do
  [[ "$privacy_json" == *"NSPrivacyAccessedAPICategory$category"* ]] \
    || fail "privacy manifest is missing $category API use"
done

bundle_program="$(plist_value "$launch_agent" BundleProgram)"
[[ "$bundle_program" == \
  "Contents/Library/LoginItems/ListActivityCollector.app/Contents/MacOS/ListActivityCollector" ]] \
  || fail "launch agent does not reference the embedded helper"

if find "$contents" -type f -name '*.py' -print -quit | grep -q .; then
  fail "raw Python source was embedded in the app"
fi

mach_o_count=0
bundle_arch=""
while IFS= read -r -d '' candidate; do
  if file -b "$candidate" | grep -q 'Mach-O'; then
    mach_o_count=$((mach_o_count + 1))
    archs="$(lipo -archs "$candidate")"
    [[ "$archs" == "arm64" || "$archs" == "x86_64" ]] \
      || fail "bundle must use one supported architecture ($archs): $candidate"
    if [[ -z "$bundle_arch" ]]; then
      bundle_arch="$archs"
    else
      [[ "$archs" == "$bundle_arch" ]] \
        || fail "mixed architectures ($bundle_arch and $archs): $candidate"
    fi
    dependencies="$(otool -L "$candidate")"
    if [[ "$dependencies" == *'/opt/homebrew/'* \
          || "$dependencies" == *'/usr/local/'* \
          || "$dependencies" == *'/Users/'* ]]; then
      fail "non-system absolute dependency in $candidate"
    fi
  fi
done < <(find "$contents" -type f -perm -111 -print0)
((mach_o_count > 2)) || fail "embedded runtime components were not found"

vtool -show-build "$main" | grep -Eq 'minos[[:space:]]+13[.]0' \
  || fail "main executable does not target macOS 13.0"
vtool -show-build "$helper_main" | grep -Eq 'minos[[:space:]]+13[.]0' \
  || fail "activity helper does not target macOS 13.0"

smoke_dir="$(mktemp -d "${TMPDIR:-/tmp}/list-store-validate.XXXXXX")"
entitlements_dir="$(mktemp -d "${TMPDIR:-/tmp}/list-entitlements.XXXXXX")"
cleanup() {
  rm -rf "$smoke_dir" "$entitlements_dir"
}
trap cleanup EXIT

store_env=(env LIST_APP_STORE=1 FILE_MEMORY_BASE_DIR="$smoke_dir")
smoke_backend="$backend"
backend_entitlements="$(codesign -d --entitlements :- "$backend_app" 2>/dev/null || true)"
if [[ "$backend_entitlements" == *"com.apple.security.inherit"* ]]; then
  smoke_backend_app="$smoke_dir/ListBackend.app"
  ditto "$backend_app" "$smoke_backend_app"
  while IFS= read -r -d '' candidate; do
    if file -b "$candidate" | grep -q 'Mach-O'; then
      codesign --force --sign - "$candidate" >/dev/null 2>&1
    fi
  done < <(find "$smoke_backend_app" -type f -print0)
  while IFS= read -r -d '' framework; do
    codesign --force --sign - "$framework" >/dev/null 2>&1
  done < <(find "$smoke_backend_app/Contents/Frameworks" -type d \
    -name '*.framework' -print0 | sort -zr)
  codesign --force --sign - "$smoke_backend_app" >/dev/null 2>&1
  smoke_backend="$smoke_backend_app/Contents/MacOS/ListBackend"
fi

doctor_output="$("${store_env[@]}" "$smoke_backend" doctor)"
[[ "$doctor_output" == *"App Store sandbox active"* ]] \
  || fail "backend doctor is not using Store policy"
if [[ "$doctor_output" == *"swiftc"* || "$doctor_output" == *"capture agent"* \
      || "$doctor_output" == *"Desktop readable"* ]]; then
  fail "backend doctor leaked developer-only probes"
fi

models_output="$("${store_env[@]}" "$smoke_backend" models status --json)"
[[ "$models_output" == *'"name": "local"'* ]] || fail "local model provider is missing"
for cloud in claude openai gemini grok anthropic; do
  [[ "$models_output" != *"\"name\": \"$cloud\""* ]] \
    || fail "cloud provider exposed in Store backend: $cloud"
done
if "${store_env[@]}" "$smoke_backend" models use grok >/dev/null 2>&1; then
  fail "Store backend accepted a cloud AI default"
fi
if "${store_env[@]}" "$smoke_backend" agent status >/dev/null 2>&1; then
  fail "Store backend accepted developer LaunchAgent management"
fi
"${store_env[@]}" "$smoke_backend" activity status --json >/dev/null

if [[ -f "$contents/_CodeSignature/CodeResources" ]]; then
  codesign --verify --deep --strict "$app"
  codesign -d --entitlements :- "$app" >"$entitlements_dir/main.plist" 2>/dev/null
  codesign -d --entitlements :- "$helper" >"$entitlements_dir/helper.plist" 2>/dev/null
  codesign -d --entitlements :- "$backend_app" >"$entitlements_dir/backend.plist" 2>/dev/null
  for signed_plist in "$entitlements_dir/main.plist" "$entitlements_dir/helper.plist" \
    "$entitlements_dir/backend.plist"; do
    [[ "$(plist_value "$signed_plist" com.apple.security.app-sandbox)" == "true" ]] \
      || fail "sandbox entitlement missing from signed component"
  done
  [[ "$(plist_value "$entitlements_dir/backend.plist" com.apple.security.inherit)" == "true" ]] \
    || fail "backend is missing the sandbox inheritance entitlement"
  grep -q 'group.com.agewellepm.list' "$entitlements_dir/main.plist" \
    || fail "main app is missing its App Group"
  grep -q 'group.com.agewellepm.list' "$entitlements_dir/helper.plist" \
    || fail "activity helper is missing its App Group"
  [[ "$(plist_value "$entitlements_dir/main.plist" \
    com.apple.security.files.user-selected.read-write)" == "true" ]] \
    || fail "main app is missing user-selected folder access"
  if [[ "$require_signing" == "1" ]]; then
    signing_details="$(codesign -dvv "$app" 2>&1)"
    [[ "$signing_details" == *"runtime"* ]] || fail "hardened runtime is missing"
    helper_signing_details="$(codesign -dvv "$helper" 2>&1)"
    backend_signing_details="$(codesign -dvv "$backend_app" 2>&1)"
    [[ "$helper_signing_details" == *"runtime"* \
      && "$backend_signing_details" == *"runtime"* ]] \
      || fail "nested code is missing hardened runtime"
    team="$(sed -n 's/^TeamIdentifier=//p' <<<"$signing_details")"
    helper_team="$(sed -n 's/^TeamIdentifier=//p' <<<"$helper_signing_details")"
    backend_team="$(sed -n 's/^TeamIdentifier=//p' <<<"$backend_signing_details")"
    [[ -n "$team" && "$team" == "$helper_team" && "$team" == "$backend_team" ]] \
      || fail "nested code is not signed by the main app team"
    require_file "$contents/embedded.provisionprofile"
    require_file "$helper/Contents/embedded.provisionprofile"
    [[ "$(plist_value "$entitlements_dir/main.plist" com.apple.security.get-task-allow || true)" \
      != "true" ]] || fail "release app contains get-task-allow"
  fi
elif [[ "$require_signing" == "1" ]]; then
  fail "a distribution signature is required"
else
  echo "Note: bundle is unsigned; distribution signature checks were skipped."
fi

echo "App Store bundle validation passed: List $version ($build), $mach_o_count $bundle_arch executables"
