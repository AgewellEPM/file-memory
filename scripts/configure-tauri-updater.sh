#!/usr/bin/env bash
set -euo pipefail

output_path="${1:-}"
if [[ -z "$output_path" ]]; then
  echo "Usage: $0 /absolute/path/to/release-config.json" >&2
  exit 2
fi
if [[ -z "${LIST_UPDATER_PUBLIC_KEY:-}" ]]; then
  echo "Refusing release configuration: LIST_UPDATER_PUBLIC_KEY is not configured" >&2
  exit 1
fi
if [[ -z "${LIST_UPDATER_ENDPOINT:-}" ]]; then
  echo "Refusing release configuration: LIST_UPDATER_ENDPOINT is not configured" >&2
  exit 1
fi
if [[ ! "$LIST_UPDATER_ENDPOINT" =~ ^https://[^[:space:]]+$ ]]; then
  echo "Refusing release configuration: updater endpoint must be an HTTPS URL" >&2
  exit 1
fi
if [[ ${#LIST_UPDATER_PUBLIC_KEY} -lt 32 ]]; then
  echo "Refusing release configuration: updater public key is not plausible" >&2
  exit 1
fi
if [[ -n "${WINDOWS_CERTIFICATE_THUMBPRINT:-}" ]]; then
  if [[ ! "$WINDOWS_CERTIFICATE_THUMBPRINT" =~ ^[[:xdigit:]]{40,128}$ ]]; then
    echo "Refusing release configuration: Windows certificate thumbprint is invalid" >&2
    exit 1
  fi
  if [[ -z "${WINDOWS_TIMESTAMP_URL:-}" ]]; then
    echo "Refusing release configuration: WINDOWS_TIMESTAMP_URL is required for Windows signing" >&2
    exit 1
  fi
fi

mkdir -p "$(dirname "$output_path")"
jq -n \
  --arg public_key "$LIST_UPDATER_PUBLIC_KEY" \
  --arg endpoint "$LIST_UPDATER_ENDPOINT" \
  --arg windows_thumbprint "${WINDOWS_CERTIFICATE_THUMBPRINT:-}" \
  --arg windows_timestamp "${WINDOWS_TIMESTAMP_URL:-}" \
  '
    {
      bundle: {createUpdaterArtifacts: true},
      plugins: {
        updater: {
          pubkey: $public_key,
          endpoints: [$endpoint],
          dangerousInsecureTransportProtocol: false,
          windows: {installMode: "passive"}
        }
      }
    }
    | if $windows_thumbprint == "" then . else
        .bundle.windows = {
          certificateThumbprint: $windows_thumbprint,
          digestAlgorithm: "sha256",
          timestampUrl: $windows_timestamp
        }
      end
  ' > "$output_path"
chmod 600 "$output_path"

jq -e '
  .bundle.createUpdaterArtifacts == true and
  (.plugins.updater.pubkey | type == "string" and length >= 32) and
  (.plugins.updater.endpoints | length == 1) and
  (.plugins.updater.endpoints[0] | startswith("https://")) and
  .plugins.updater.dangerousInsecureTransportProtocol == false
' "$output_path" >/dev/null

echo "$output_path"
