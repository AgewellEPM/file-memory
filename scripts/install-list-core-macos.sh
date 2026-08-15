#!/usr/bin/env bash
set -euo pipefail

action="${1:-install}"
repo_dir="$(cd "$(dirname "$0")/.." && pwd)"
service_label="com.agewellepm.list.core"
support_root="$HOME/Library/Application Support/LIST"
legacy_support_root="$HOME/Library/Application Support/LIST Enterprise"
legacy_current_link="$legacy_support_root/Core/current"
install_root="$support_root/Core"
releases_dir="$install_root/releases"
current_link="$install_root/current"
previous_link="$install_root/previous"
data_dir="$support_root/Data"
log_dir="$HOME/Library/Logs/LIST"
secret_dir="$support_root/Secrets"
secret_file="$secret_dir/bridge-shared-secret"
launch_agents_dir="$HOME/Library/LaunchAgents"
plist_path="$launch_agents_dir/$service_label.plist"
plist_backup="$plist_path.pre-list-migration"
domain="gui/$(id -u)"

start_service() {
  launchctl bootout "$domain/$service_label" >/dev/null 2>&1 || true
  launchctl bootstrap "$domain" "$plist_path"
  launchctl enable "$domain/$service_label"
  launchctl kickstart -k "$domain/$service_label"
}

health_check() {
  for _ in {1..30}; do
    if /usr/bin/curl --fail --silent --max-time 1 http://127.0.0.1:47321/v1/health | /usr/bin/grep -q '"status":"ok"'; then
      return 0
    fi
    sleep 0.5
  done
  return 1
}

if [[ "$action" == "rollback" ]]; then
  if [[ ! -L "$previous_link" ]]; then
    echo "No previous LIST Core release is available" >&2
    exit 1
  fi
  rollback_target="$(readlink "$previous_link")"
  current_target="$(readlink "$current_link" 2>/dev/null || true)"
  ln -sfn "$rollback_target" "$current_link.next"
  mv -h -f "$current_link.next" "$current_link"
  if [[ -n "$current_target" ]]; then ln -sfn "$current_target" "$previous_link"; fi
  start_service
  health_check
  echo "Rolled back LIST Core to $rollback_target"
  exit 0
fi

if [[ "$action" != "install" ]]; then
  echo "Usage: $0 [install|rollback]" >&2
  exit 2
fi

cd "$repo_dir"
cargo test -p list-contracts -p list-core
cargo build --release -p list-core

version="${LIST_RELEASE_VERSION:-0.1.0-$(date -u +%Y%m%dT%H%M%SZ)}"
release_dir="$releases_dir/$version"
mkdir -p "$release_dir" "$data_dir" "$log_dir" "$launch_agents_dir" "$secret_dir"
chmod 700 "$secret_dir"
legacy_database="$legacy_support_root/Data/core.sqlite"
if [[ ! -f "$data_dir/core.sqlite" && -f "$legacy_database" ]]; then
  # SQLite's online backup produces a consistent copy even while the previous
  # Core release is live and using WAL mode. The old database is left intact.
  /usr/bin/sqlite3 "$legacy_database" ".backup '$data_dir/core.sqlite'"
fi
legacy_secret="$legacy_support_root/Secrets/bridge-shared-secret"
if [[ ! -f "$secret_file" && -f "$legacy_secret" ]]; then
  install -m 600 "$legacy_secret" "$secret_file"
fi
if [[ ! -f "$secret_file" ]]; then
  umask 077
  openssl rand -hex 32 > "$secret_file"
fi
chmod 600 "$secret_file"
install -m 755 "$repo_dir/target/release/list-core" "$release_dir/list-core"
codesign --force --sign "${LIST_CODESIGN_IDENTITY:--}" "$release_dir/list-core"

old_target="$(readlink "$current_link" 2>/dev/null || readlink "$legacy_current_link" 2>/dev/null || true)"
rollback_target="$old_target"
if [[ -n "$old_target" && "$old_target" != "$install_root/"* ]]; then
  legacy_rollback_dir="$releases_dir/pre-list-migration"
  mkdir -p "$legacy_rollback_dir"
  install -m 755 "$old_target/list-core" "$legacy_rollback_dir/list-core"
  rollback_target="$legacy_rollback_dir"
fi
if [[ -f "$plist_path" ]]; then
  cp -p "$plist_path" "$plist_backup"
fi
restore_failed_install() {
  local exit_code="${1:-$?}"
  rm -f "$current_link.next" "$plist_path.next"
  if [[ -n "${old_target:-}" ]]; then
    ln -sfn "$old_target" "$current_link.next"
    mv -h -f "$current_link.next" "$current_link"
  fi
  if [[ -f "$plist_backup" ]]; then
    mv -f "$plist_backup" "$plist_path"
    start_service || true
  fi
  exit "$exit_code"
}
trap restore_failed_install ERR

sed -e "s|__CORE_BINARY__|$current_link/list-core|g" \
    -e "s|__DATA_DIR__|$data_dir|g" \
    -e "s|__LEGACY_CATALOG__|$HOME/.file_memory/catalog.sqlite|g" \
    -e "s|__PERSLIS_REGISTRY__|$HOME/.perslis/legacy-registry.json|g" \
    -e "s|__SECRET_FILE__|$secret_file|g" \
    -e "s|__LOG_DIR__|$log_dir|g" \
    "$repo_dir/deploy/macos/com.agewellepm.list.core.plist.in" > "$plist_path.next"
plutil -lint "$plist_path.next" >/dev/null

if [[ -n "$rollback_target" ]]; then ln -sfn "$rollback_target" "$previous_link"; fi
ln -sfn "$release_dir" "$current_link.next"
mv -h -f "$current_link.next" "$current_link"
mv -f "$plist_path.next" "$plist_path"

if ! start_service || ! health_check; then
  echo "New LIST Core failed its health check; restoring the previous release" >&2
  restore_failed_install 1
fi

trap - ERR
rm -f "$plist_backup"

echo "LIST Core $version is healthy at http://127.0.0.1:47321"
echo "Rollback: $0 rollback"
