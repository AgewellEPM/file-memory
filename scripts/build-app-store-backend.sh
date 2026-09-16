#!/usr/bin/env bash
set -euo pipefail

if [[ -n "${SRCROOT:-}" ]]; then
  repo_dir="$SRCROOT"
else
  repo_dir="$(cd "$(dirname "$0")/.." && pwd)"
fi
tool="${LIST_PYINSTALLER:-$repo_dir/.build-tools/app-store/bin/pyinstaller}"
output_root="$repo_dir/bar/build/AppStoreBackend"
product="$output_root/ListBackend.app"
fingerprint_file="$output_root/.fingerprint"

if [[ ! -x "$tool" ]]; then
  echo "PyInstaller is missing: $tool" >&2
  echo "Bootstrap once with:" >&2
  echo "  /opt/homebrew/bin/python3.13 -m venv .build-tools/app-store" >&2
  echo "  .build-tools/app-store/bin/python -m pip install -r requirements-app-store-build.txt" >&2
  exit 1
fi

fingerprint="$({
  find "$repo_dir" -maxdepth 1 -type f -name 'file_memory*.py' -print0 \
    | sort -z | xargs -0 shasum -a 256
  shasum -a 256 "$repo_dir/requirements-app-store-build.txt"
  shasum -a 256 "$repo_dir/scripts/build-app-store-backend.sh"
  "$tool" --version
} | shasum -a 256 | awk '{print $1}')"

if [[ -x "$product/Contents/MacOS/ListBackend" && -f "$fingerprint_file" \
      && "$(<"$fingerprint_file")" == "$fingerprint" ]]; then
  echo "App Store backend is current."
  exit 0
fi

mkdir -p "$output_root"
build_dir="$(mktemp -d "${TMPDIR:-/tmp}/list-backend.XXXXXX")"
trap 'rm -rf "$build_dir"' EXIT

"$tool" \
  --noconfirm \
  --clean \
  --onedir \
  --windowed \
  --noupx \
  --name ListBackend \
  --osx-bundle-identifier com.agewellepm.list.backend \
  --distpath "$build_dir/dist" \
  --workpath "$build_dir/work" \
  --specpath "$build_dir/spec" \
  --paths "$repo_dir" \
  --exclude-module tkinter \
  --exclude-module _tkinter \
  "$repo_dir/file_memory.py"

staged="$output_root/ListBackend.staged.app"
rm -rf "$staged"
ditto "$build_dir/dist/ListBackend.app" "$staged"
/usr/libexec/PlistBuddy -c "Set :CFBundleShortVersionString 0.6.0" \
  "$staged/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Add :CFBundleVersion string 1" \
  "$staged/Contents/Info.plist"
/usr/libexec/PlistBuddy -c "Add :LSBackgroundOnly bool true" \
  "$staged/Contents/Info.plist"
codesign --force --sign - "$staged"
codesign --verify --deep --strict "$staged"
rm -rf "$product"
mv "$staged" "$product"
printf '%s' "$fingerprint" > "$fingerprint_file"
echo "Built standalone backend: $product"
