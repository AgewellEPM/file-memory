#!/usr/bin/env bash
set -euo pipefail

repo_dir="$(cd "$(dirname "$0")/.." && pwd)"
label="com.agewellepm.perslis.bridge"
support_root="$HOME/Library/Application Support/LIST"
legacy_current_link="$HOME/Library/Application Support/LIST Enterprise/Perslis Bridge/current"
install_root="$support_root/Perslis Bridge"
release_dir="$install_root/releases/${LIST_RELEASE_VERSION:-0.1.0-$(date -u +%Y%m%dT%H%M%SZ)}"
current_link="$install_root/current"
previous_link="$install_root/previous"
secret_file="$support_root/Secrets/bridge-shared-secret"
log_dir="$HOME/Library/Logs/LIST"
plist="$HOME/Library/LaunchAgents/$label.plist"
plist_backup="$plist.pre-list-migration"
domain="gui/$(id -u)"

[[ -f "$secret_file" ]] || { echo "Install LIST Core first so its bridge secret exists" >&2; exit 1; }
[[ "$(stat -f '%Lp' "$secret_file")" == "600" ]] || { echo "Bridge secret must have mode 600" >&2; exit 1; }

cd "$repo_dir"
cargo test -p list-contracts -p list-core
cargo build --release -p perslis-bridge
mkdir -p "$release_dir" "$log_dir" "$(dirname "$plist")"
install -m 755 target/release/perslis-bridge "$release_dir/perslis-bridge"
codesign --force --sign "${LIST_CODESIGN_IDENTITY:--}" "$release_dir/perslis-bridge"
old_target="$(readlink "$current_link" 2>/dev/null || readlink "$legacy_current_link" 2>/dev/null || true)"
rollback_target="$old_target"
if [[ -n "$old_target" && "$old_target" != "$install_root/"* ]]; then
  legacy_rollback_dir="$install_root/releases/pre-list-migration"
  mkdir -p "$legacy_rollback_dir"
  install -m 755 "$old_target/perslis-bridge" "$legacy_rollback_dir/perslis-bridge"
  rollback_target="$legacy_rollback_dir"
fi
if [[ -f "$plist" ]]; then
  cp -p "$plist" "$plist_backup"
fi
restore_failed_install() {
  local exit_code="${1:-$?}"
  rm -f "$current_link.next" "$plist.next"
  if [[ -n "${old_target:-}" ]]; then
    ln -sfn "$old_target" "$current_link.next"
    mv -h -f "$current_link.next" "$current_link"
  fi
  if [[ -f "$plist_backup" ]]; then
    mv -f "$plist_backup" "$plist"
    launchctl bootout "$domain/$label" >/dev/null 2>&1 || true
    launchctl bootstrap "$domain" "$plist" || true
    launchctl kickstart -k "$domain/$label" || true
  fi
  exit "$exit_code"
}
trap restore_failed_install ERR
if [[ -n "$rollback_target" ]]; then ln -sfn "$rollback_target" "$previous_link"; fi
ln -sfn "$release_dir" "$current_link.next"
mv -h -f "$current_link.next" "$current_link"

sed -e "s|__BRIDGE_BINARY__|$current_link/perslis-bridge|g" \
    -e "s|__SECRET_FILE__|$secret_file|g" \
    -e "s|__PERSLIS_REGISTRY__|$HOME/.perslis/legacy-registry.json|g" \
    -e "s|__LOG_DIR__|$log_dir|g" \
    deploy/macos/com.agewellepm.perslis.bridge.plist.in > "$plist.next"
plutil -lint "$plist.next" >/dev/null
mv -f "$plist.next" "$plist"
launchctl bootout "$domain/$label" >/dev/null 2>&1 || true
launchctl bootstrap "$domain" "$plist"
launchctl enable "$domain/$label"
launchctl kickstart -k "$domain/$label"

for _ in {1..30}; do
  if curl --fail --silent 'http://127.0.0.1:47321/v1/audit?limit=50' \
      | grep -q '"action":"bridge.heartbeat"'; then
    trap - ERR
    rm -f "$plist_backup"
    echo "Perslis Bridge is authenticated and reporting to LIST Core"
    exit 0
  fi
  sleep 0.5
done
echo "Perslis Bridge did not produce an authenticated heartbeat" >&2
restore_failed_install 1
