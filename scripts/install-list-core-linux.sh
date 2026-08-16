#!/usr/bin/env bash
set -euo pipefail

action="${1:-install}"
binary="${2:-}"
service_name="list-core.service"
install_root="/opt/list"
releases_dir="$install_root/releases"
current_link="$install_root/current"
previous_link="$install_root/previous"
environment_dir="/etc/list"
environment_file="$environment_dir/core.env"
data_dir="/var/lib/list"
log_dir="/var/log/list"
repo_dir="$(cd "$(dirname "$0")/.." && pwd)"

if [[ "$(id -u)" != 0 ]]; then
  echo "Run this installer as root" >&2
  exit 1
fi

health_check() {
  for _ in {1..30}; do
    if curl --fail --silent --max-time 1 http://127.0.0.1:47321/v1/health | grep -q '"status":"ok"'; then
      return 0
    fi
    sleep 0.5
  done
  return 1
}

activate() {
  systemctl daemon-reload
  systemctl enable "$service_name" >/dev/null
  systemctl restart "$service_name"
  health_check
}

if [[ "$action" == "rollback" ]]; then
  [[ -L "$previous_link" ]] || { echo "No previous LIST Core release is available" >&2; exit 1; }
  rollback_target="$(readlink "$previous_link")"
  current_target="$(readlink "$current_link" 2>/dev/null || true)"
  ln -sfn "$rollback_target" "$current_link.next"
  mv -Tf "$current_link.next" "$current_link"
  [[ -z "$current_target" ]] || ln -sfn "$current_target" "$previous_link"
  activate
  echo "Rolled back LIST Core to $rollback_target"
  exit 0
fi

if [[ "$action" != "install" || -z "$binary" ]]; then
  echo "Usage: $0 install /path/to/list-core | $0 rollback" >&2
  exit 2
fi
[[ -f "$binary" && -x "$binary" ]] || { echo "LIST Core binary is not executable: $binary" >&2; exit 1; }

if ! getent group list >/dev/null; then groupadd --system list; fi
if ! id list >/dev/null 2>&1; then
  useradd --system --gid list --home-dir "$data_dir" --shell /usr/sbin/nologin list
fi

version="${LIST_RELEASE_VERSION:-0.1.0-$(date -u +%Y%m%dT%H%M%SZ)}"
release_dir="$releases_dir/$version"
install -d -m 755 "$release_dir" "$releases_dir" "$install_root" "$environment_dir"
install -d -o list -g list -m 750 "$data_dir" "$log_dir"
install -m 755 "$binary" "$release_dir/list-core"
install -m 644 "$repo_dir/deploy/linux/list-core.service" "/etc/systemd/system/$service_name"
if [[ ! -f "$environment_file" ]]; then
  install -m 640 -o root -g list "$repo_dir/deploy/linux/core.env.example" "$environment_file"
fi

old_target="$(readlink "$current_link" 2>/dev/null || true)"
restore_failed_install() {
  local exit_code=$?
  rm -f "$current_link.next"
  if [[ -n "${old_target:-}" ]]; then
    ln -sfn "$old_target" "$current_link.next"
    mv -Tf "$current_link.next" "$current_link"
    systemctl restart "$service_name" || true
  fi
  exit "$exit_code"
}
trap restore_failed_install ERR

[[ -z "$old_target" ]] || ln -sfn "$old_target" "$previous_link"
ln -sfn "$release_dir" "$current_link.next"
mv -Tf "$current_link.next" "$current_link"
activate
trap - ERR
echo "LIST Core $version is healthy at http://127.0.0.1:47321"
echo "Rollback: $0 rollback"
