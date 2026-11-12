#!/usr/bin/env bash
set -euo pipefail

repo_dir="$(cd "$(dirname "$0")/.." && pwd)"
bundle_dir="${1:-$repo_dir/target/release/bundle}"
if [[ ! -d "$bundle_dir" ]]; then
  echo "Updater artifact verification failed: bundle directory does not exist: $bundle_dir" >&2
  exit 1
fi

signature_count=0
while IFS= read -r -d '' signature; do
  artifact="${signature%.sig}"
  if [[ ! -s "$signature" ]]; then
    echo "Updater artifact verification failed: empty signature: $signature" >&2
    exit 1
  fi
  if [[ ! -s "$artifact" ]]; then
    echo "Updater artifact verification failed: signature has no artifact: $signature" >&2
    exit 1
  fi
  signature_count=$((signature_count + 1))
done < <(find "$bundle_dir" -type f -name '*.sig' -print0)

if [[ "$signature_count" -eq 0 ]]; then
  echo "Updater artifact verification failed: no updater signatures were generated" >&2
  exit 1
fi

echo "Verified $signature_count signed updater artifact(s) in $bundle_dir"
