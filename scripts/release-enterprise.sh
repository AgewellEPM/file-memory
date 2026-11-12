#!/usr/bin/env bash
set -euo pipefail

repo_dir="$(cd "$(dirname "$0")/.." && pwd)"
if [[ -z "${TAURI_SIGNING_PRIVATE_KEY:-}" ]]; then
  echo "Refusing release: TAURI_SIGNING_PRIVATE_KEY is not configured" >&2
  exit 1
fi

release_tmp="$(mktemp -d)"
trap 'rm -rf "$release_tmp"' EXIT
release_config="$release_tmp/list-release.json"
"$repo_dir/scripts/configure-tauri-updater.sh" "$release_config" >/dev/null

cd "$repo_dir"
cargo test --workspace
"$repo_dir/scripts/prepare-sidecar.sh"
cd "$repo_dir/apps/list-desktop"
npm ci
npm run build
npm run tauri build -- --config "$release_config" --features production-updater
"$repo_dir/scripts/verify-updater-artifacts.sh"

echo "Signed updater artifacts built. Publish only after OS code-signing, platform smoke tests, and notarization succeed."
