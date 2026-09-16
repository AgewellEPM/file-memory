#!/usr/bin/env bash
set -euo pipefail

app_contents="$TARGET_BUILD_DIR/$CONTENTS_FOLDER_PATH"
backend_source="$SRCROOT/bar/build/AppStoreBackend/ListBackend.app"
backend_destination="$app_contents/Helpers/ListBackend.app"
legacy_backend_destination="$app_contents/Helpers/ListBackend"
helper_source="$BUILT_PRODUCTS_DIR/ListActivityCollector.app"
helper_destination="$app_contents/Library/LoginItems/ListActivityCollector.app"
launch_agent_source="$SRCROOT/bar/LaunchAgents/com.agewellepm.list.activity-collector.plist"
launch_agent_destination="$app_contents/Library/LaunchAgents/com.agewellepm.list.activity-collector.plist"

if [[ ! -x "$backend_source/Contents/MacOS/ListBackend" ]]; then
  echo "Standalone backend is missing: $backend_source/Contents/MacOS/ListBackend" >&2
  exit 1
fi
if [[ ! -d "$helper_source" ]]; then
  echo "Collector target was not built: $helper_source" >&2
  exit 1
fi

mkdir -p "$app_contents/Helpers" "$app_contents/Library/LoginItems" \
  "$app_contents/Library/LaunchAgents"
rm -rf "$backend_destination" "$legacy_backend_destination" "$helper_destination"
ditto "$backend_source" "$backend_destination"
ditto "$helper_source" "$helper_destination"
cp "$launch_agent_source" "$launch_agent_destination"

if [[ "${CODE_SIGNING_ALLOWED:-NO}" != "YES" ]]; then
  exit 0
fi

identity="${EXPANDED_CODE_SIGN_IDENTITY:--}"
sign_flags=(--force --sign "$identity")
if [[ "$identity" != "-" ]]; then
  sign_flags+=(--options runtime)
fi

while IFS= read -r -d '' candidate; do
  if file "$candidate" | grep -q 'Mach-O'; then
    codesign "${sign_flags[@]}" "$candidate"
  fi
done < <(find "$backend_destination" -type f -print0)

while IFS= read -r -d '' framework; do
  codesign "${sign_flags[@]}" "$framework"
done < <(find "$backend_destination/Contents/Frameworks" -type d \
  -name '*.framework' -print0 | sort -zr)

codesign "${sign_flags[@]}" \
  --entitlements "$SRCROOT/bar/ListBackend.entitlements" \
  "$backend_destination"
codesign --verify --deep --strict "$backend_destination"
