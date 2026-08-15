#!/usr/bin/env bash
set -euo pipefail

repo_dir="$(cd "$(dirname "$0")/.." && pwd)"
host_triple="$(rustc -vV | awk '/host:/ {print $2}')"
target_triple="${LIST_TARGET_TRIPLE:-$host_triple}"
profile="${LIST_BUILD_PROFILE:-release}"
cargo_args=(build -p list-core)
if [[ "$profile" == "release" ]]; then cargo_args+=(--release); fi
if [[ "$target_triple" != "$host_triple" ]]; then cargo_args+=(--target "$target_triple"); fi

cd "$repo_dir"
cargo "${cargo_args[@]}"
if [[ "$target_triple" == "$host_triple" ]]; then
  source_binary="$repo_dir/target/$profile/list-core"
else
  source_binary="$repo_dir/target/$target_triple/$profile/list-core"
fi
suffix=""
if [[ "$target_triple" == *windows* ]]; then suffix=".exe"; fi
target_binary="$repo_dir/apps/list-desktop/src-tauri/binaries/list-core-$target_triple$suffix"
if [[ ! -x "$source_binary$suffix" ]]; then
  echo "Expected sidecar was not produced for $target_triple: $source_binary$suffix" >&2
  exit 1
fi
install -m 755 "$source_binary$suffix" "$target_binary"
if command -v codesign >/dev/null 2>&1 && [[ "$(uname -s)" == "Darwin" ]]; then
  codesign --force --sign "${LIST_CODESIGN_IDENTITY:--}" "$target_binary"
fi
echo "$target_binary"
