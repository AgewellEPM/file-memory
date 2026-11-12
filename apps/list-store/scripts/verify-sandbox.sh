#!/usr/bin/env bash
# Local proof that the store build really runs inside the macOS App Sandbox.
# Builds the .app, signs it ad hoc WITH the sandbox entitlements, launches it,
# and checks that macOS created the app container. No Apple certificates are
# needed; this is a developer verification, not a release artifact.
set -euo pipefail

app_dir="$(cd "$(dirname "$0")/.." && pwd)"
repo_dir="$(cd "$app_dir/../.." && pwd)"
entitlements="$repo_dir/packaging/macos/store/List.entitlements"
bundle_id="com.list.memory.store"
container="$HOME/Library/Containers/$bundle_id"
skip_build=0
launch=1
for argument in "$@"; do
  case "$argument" in
    --skip-build) skip_build=1 ;;
    --no-launch) launch=0 ;;   # sign + print entitlements only; launch elsewhere (e.g. an isolated test display)
    *) echo "unknown argument: $argument" >&2; exit 2 ;;
  esac
done

if [[ "$skip_build" -eq 0 ]]; then
  echo "▸ Building"
  (cd "$app_dir" && npm run build && npm run tauri build -- --bundles app)
fi
bundle="$repo_dir/target/release/bundle/macos/LIST.app"
[[ -d "$bundle" ]] || { echo "✗ $bundle missing" >&2; exit 1; }

echo "▸ Ad-hoc signing with sandbox entitlements"
codesign --force --sign - --entitlements "$entitlements" "$bundle"
codesign -d --entitlements :- "$bundle" 2>/dev/null | grep -q 'com.apple.security.app-sandbox' \
  || { echo "✗ sandbox entitlement missing after signing" >&2; exit 1; }

codesign -d --entitlements :- "$bundle" 2>/dev/null | grep -E 'com\.apple\.security' | sed 's/^/    /'
if [[ "$launch" -eq 0 ]]; then
  echo "✓ signed with sandbox entitlements; not launching (--no-launch). Container will be $container"
  exit 0
fi

echo "▸ Launching"
rm -rf "$container"
open -n "$bundle"
for _ in $(seq 1 20); do
  [[ -d "$container/Data" ]] && break
  sleep 0.5
done
if [[ -d "$container/Data" ]]; then
  echo "✓ macOS created $container — the app is sandboxed."
else
  echo "✗ no container appeared at $container — the app did NOT run sandboxed" >&2
  exit 1
fi
echo "  Leave it running to inspect, or: osascript -e 'quit app id \"$bundle_id\"'"
