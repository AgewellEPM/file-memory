#!/usr/bin/env bash
# LIST Desktop Agent — macOS release pipeline.
#
#   preflight → build (brain bundled) → sign inside-out (Developer ID, hardened
#   runtime, secure timestamp) → notarize + staple the app → DMG → sign the DMG
#   → notarize + staple the DMG → Gatekeeper assessment → receipt
#
# The app is notarized and stapled BEFORE it goes into the DMG, and the DMG is
# notarized and stapled too: stapling only the DMG leaves the dragged-out app
# without a ticket, so an offline first launch would be refused.
#
# Writes only under LIST_DIST_DIR (default <repo>/dist). The only other path it
# touches is bar/List.app, which bar/build-filememory-bar.sh recreates on every
# run anyway. Nothing outside those two locations is ever deleted.
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BUILD_SCRIPT="$REPO_DIR/bar/build-filememory-bar.sh"
BUILT_APP="$REPO_DIR/bar/List.app"
ENTITLEMENTS_DIR="$REPO_DIR/packaging/macos/desktop-agent"
APP_ENTITLEMENTS="$ENTITLEMENTS_DIR/List.entitlements"
COLLECTOR_ENTITLEMENTS="$ENTITLEMENTS_DIR/ListActivityCollector.entitlements"
PYTHON="/usr/bin/python3"
VOLUME_NAME="LIST"
DEFAULT_NOTARY_PROFILE="list-notary"
DEFAULT_TEAM_ID="VN5845CUT7"
DEFAULT_DEPLOYMENT_TARGET="13.0"

SIGNING_IDENTITY="${LIST_SIGNING_IDENTITY:-}"
NOTARY_PROFILE="${LIST_NOTARY_PROFILE:-$DEFAULT_NOTARY_PROFILE}"
DEPLOYMENT_TARGET="${LIST_MACOS_DEPLOYMENT_TARGET:-$DEFAULT_DEPLOYMENT_TARGET}"
DIST_DIR="${LIST_DIST_DIR:-$REPO_DIR/dist}"
TEAM_ID="$DEFAULT_TEAM_ID"
SKIP_NOTARIZE=0
DRY_RUN=0

# Filled in as the pipeline runs (declared here so `set -u` stays honest).
VERSION=""
GIT_REV=""
ARTIFACT_STEM=""
DMG_NAME=""
DMG_PATH=""
SHA_PATH=""
RECEIPT_PATH=""
LOG_PATH=""
STAGING_DIR=""
APP=""
BRAIN_VERSION=""
BINARY_MINOS=""
BINARY_ARCH=""
NOTARY_SUBMISSION_ID=""
APP_SUBMISSION_ID=""
DMG_SUBMISSION_ID=""
DMG_SHA256=""
STARTED_AT=""
SIGNED_OBJECTS=()

usage() {
    cat <<EOF
Usage: scripts/release-macos-dmg.sh [--skip-notarize] [--dry-run] [--help]

Builds bar/List.app with the Python brain bundled (Contents/Resources/brain),
signs it inside-out with a Developer ID Application certificate (hardened
runtime + secure timestamp), notarizes and staples the app, packages a DMG,
signs, notarizes and staples the DMG, runs the Gatekeeper assessment, and
writes a receipt. Outputs land in dist/ only.

Flags:
  --skip-notarize   Build, sign and package only. The artifact is named
                    List-<version>-UNNOTARIZED.dmg and is NOT releasable.
  --dry-run         Run preflight and print the plan. Builds, signs and
                    writes nothing.
  --help            Show this help.

Environment:
  LIST_SIGNING_IDENTITY         codesign identity (certificate name or SHA-1).
                                Default: the single "Developer ID Application"
                                identity in the keychain; fails when there is
                                none or more than one.
  LIST_NOTARY_PROFILE           notarytool keychain profile name.
                                Default: $DEFAULT_NOTARY_PROFILE
  LIST_MACOS_DEPLOYMENT_TARGET  macOS version the app is compiled for and
                                advertises as LSMinimumSystemVersion.
                                Default: $DEFAULT_DEPLOYMENT_TARGET (the lowest the
                                Swift sources build for)
  LIST_DIST_DIR                 output directory. Default: <repo>/dist

Set for bar/build-filememory-bar.sh by this script:
  LIST_BUNDLE_BRAIN=1  LIST_SKIP_ADHOC_SIGN=1  LIST_MACOS_DEPLOYMENT_TARGET
Passed through untouched (optional Perslis helper tools, bundled when present):
  PERSLIS_VIEWER_BINARY  PERSLIS_DATA_EXCHANGE_BINARY  PERSLIS_ESTATE_BINARY
  PERSLIS_TERMINAL_BINARY

One-time owner step before the first notarized release (app-specific password
from appleid.apple.com; the Team ID is the one in the Developer ID certificate):
  xcrun notarytool store-credentials $DEFAULT_NOTARY_PROFILE --apple-id <apple-id> --team-id $DEFAULT_TEAM_ID --password <app-specific-password>
EOF
}

log()  { printf '==> %s\n' "$*"; }
warn() { printf 'WARNING: %s\n' "$*" >&2; }
die()  { printf 'ERROR: %s\n' "$*" >&2; exit 1; }
utc_now() { date -u +%Y-%m-%dT%H:%M:%SZ; }

on_exit() {
    local status=$?
    if [[ $status -ne 0 && -n "$STAGING_DIR" && -d "$STAGING_DIR" ]]; then
        printf 'Release FAILED (exit %s). Staging kept for inspection: %s\n' "$status" "$STAGING_DIR" >&2
    fi
}
trap on_exit EXIT

# ---------------------------------------------------------------- preflight

require_tool() {
    command -v "$1" >/dev/null 2>&1 || die "required tool missing: $1"
}

preflight_tools() {
    local tool plist
    for tool in codesign security hdiutil xcrun spctl plutil shasum ditto xattr od otool lipo; do
        require_tool "$tool"
    done
    [[ -x "$PYTHON" ]] || die "$PYTHON is missing (install the Xcode Command Line Tools: xcode-select --install)"
    [[ -f "$BUILD_SCRIPT" ]] || die "build script missing: $BUILD_SCRIPT"
    for plist in "$APP_ENTITLEMENTS" "$COLLECTOR_ENTITLEMENTS"; do
        [[ -f "$plist" ]] || die "entitlements file missing: $plist"
        plutil -lint -s "$plist" >/dev/null || die "entitlements file is not a valid plist: $plist"
    done
    DIST_DIR="$("$PYTHON" -c 'import os, sys; print(os.path.abspath(sys.argv[1]))' "$DIST_DIR")"
}

resolve_signing_identity() {
    local listing candidates count parsed
    listing="$(security find-identity -v -p codesigning 2>/dev/null || true)"
    if [[ -n "$SIGNING_IDENTITY" ]]; then
        if ! grep -Fq -- "$SIGNING_IDENTITY" <<<"$listing"; then
            die "LIST_SIGNING_IDENTITY \"$SIGNING_IDENTITY\" is not a codesigning identity in the keychain (security find-identity -v -p codesigning)."
        fi
    else
        candidates="$(grep -o '"Developer ID Application: [^"]*"' <<<"$listing" | tr -d '"' | sort -u || true)"
        count=0
        if [[ -n "$candidates" ]]; then
            count="$(printf '%s\n' "$candidates" | wc -l | tr -d ' ')"
        fi
        if [[ "$count" -eq 0 ]]; then
            die "no \"Developer ID Application\" signing identity found in the keychain.
Install the Developer ID Application certificate (Apple Developer > Certificates) or set LIST_SIGNING_IDENTITY.
Identities present:
$listing"
        elif [[ "$count" -gt 1 ]]; then
            die "several Developer ID Application identities found; set LIST_SIGNING_IDENTITY to one of:
$candidates"
        fi
        SIGNING_IDENTITY="$candidates"
    fi
    parsed="$(sed -n 's/.*(\([A-Z0-9]\{10\}\))$/\1/p' <<<"$SIGNING_IDENTITY")"
    if [[ -n "$parsed" ]]; then
        TEAM_ID="$parsed"
    fi
}

check_notary_profile() {
    local output
    if output="$(xcrun notarytool history --keychain-profile "$NOTARY_PROFILE" 2>&1)"; then
        return 0
    fi
    if grep -q "No Keychain password item found" <<<"$output"; then
        die "notarytool keychain profile \"$NOTARY_PROFILE\" not found. Store it once with:
  xcrun notarytool store-credentials $NOTARY_PROFILE --apple-id <apple-id> --team-id $TEAM_ID --password <app-specific-password>"
    fi
    die "notarytool could not use keychain profile \"$NOTARY_PROFILE\":
$output"
}

read_version_from_build_script() {
    # The build script's inline Info.plist is the single source of the app
    # version; the built bundle is cross-checked against it after the build.
    sed -n 's|.*<key>CFBundleShortVersionString</key><string>\([^<]*\)</string>.*|\1|p' "$BUILD_SCRIPT" | head -n 1
}

git_revision() {
    git -C "$REPO_DIR" describe --always --dirty 2>/dev/null || echo unknown
}

print_plan() {
    local notarize_desc
    if [[ $SKIP_NOTARIZE -eq 1 ]]; then
        notarize_desc="SKIPPED (--skip-notarize) — the artifact will be NOT releasable"
    else
        notarize_desc="keychain profile $NOTARY_PROFILE (app zip first, then the DMG; both stapled)"
    fi
    cat <<EOF
LIST Desktop Agent — macOS release plan
  repo:               $REPO_DIR
  version:            $VERSION (CFBundleShortVersionString in bar/build-filememory-bar.sh)
  git revision:       $GIT_REV
  signing identity:   $SIGNING_IDENTITY
  team id:            $TEAM_ID
  notarization:       $notarize_desc
  deployment target:  macOS $DEPLOYMENT_TARGET (LIST_MACOS_DEPLOYMENT_TARGET)
  entitlements:       $APP_ENTITLEMENTS
                      $COLLECTOR_ENTITLEMENTS
  build:              LIST_BUNDLE_BRAIN=1 LIST_SKIP_ADHOC_SIGN=1 LIST_MACOS_DEPLOYMENT_TARGET=$DEPLOYMENT_TARGET bash bar/build-filememory-bar.sh
  brain smoke:        PYTHONDONTWRITEBYTECODE=1 $PYTHON Contents/Resources/brain/file_memory.py --version (no __pycache__ may appear)
  sign order:         1) every Mach-O under Contents/MacOS except each bundle's main executable
                      2) Contents/Library/LoginItems/ListActivityCollector.app
                      3) List.app
                      each: codesign --force --options runtime --timestamp --sign <identity> [--entitlements …]
  verify:             codesign --verify --deep --strict --verbose=2; codesign -dv --entitlements -; hardened-runtime flag + team id + secure timestamp on every signed object
  dmg:                hdiutil create -volname $VOLUME_NAME -srcfolder <List.app + Applications symlink> -ov -fs HFS+ -format UDZO; codesign --timestamp; hdiutil verify
  outputs:            $DMG_PATH
                      $SHA_PATH
                      $RECEIPT_PATH
                      $LOG_PATH
  staging:            $STAGING_DIR (removed on success, kept on failure)
EOF
}

# -------------------------------------------------------------------- build

macho_minos() {
    otool -l "$1" 2>/dev/null | awk '/LC_BUILD_VERSION/ {inside=1} inside && /minos/ {print $2; exit}'
}

build_app() {
    local built_version built_min main_exe
    log "Building List.app: brain bundled, no ad-hoc signature, macOS $DEPLOYMENT_TARGET+"
    (
        cd "$REPO_DIR"
        LIST_BUNDLE_BRAIN=1 LIST_SKIP_ADHOC_SIGN=1 LIST_MACOS_DEPLOYMENT_TARGET="$DEPLOYMENT_TARGET" \
            bash "$BUILD_SCRIPT"
    )
    main_exe="$BUILT_APP/Contents/MacOS/List"
    [[ -x "$main_exe" ]] || die "build produced no main executable at $main_exe"
    built_version="$(plutil -extract CFBundleShortVersionString raw -o - "$BUILT_APP/Contents/Info.plist")"
    [[ "$built_version" == "$VERSION" ]] || die "version mismatch: build script says $VERSION, built Info.plist says $built_version"
    built_min="$(plutil -extract LSMinimumSystemVersion raw -o - "$BUILT_APP/Contents/Info.plist")"
    [[ "$built_min" == "$DEPLOYMENT_TARGET" ]] || die "LSMinimumSystemVersion is $built_min, expected $DEPLOYMENT_TARGET"
    BINARY_MINOS="$(macho_minos "$main_exe")"
    [[ "$BINARY_MINOS" == "$DEPLOYMENT_TARGET" ]] || die "main executable minos is '$BINARY_MINOS', expected $DEPLOYMENT_TARGET (build script ignored LIST_MACOS_DEPLOYMENT_TARGET?)"
    BINARY_ARCH="$(lipo -archs "$main_exe")"
    log "built version $VERSION, minos $BINARY_MINOS, arch $BINARY_ARCH"
}

smoke_bundled_brain() {
    local app="$1" brain from_inside from_outside count
    brain="$app/Contents/Resources/brain"
    [[ -f "$brain/file_memory.py" ]] || die "build did not bundle the brain: $brain/file_memory.py is missing"
    # Same invocation shape as Backend.runData (cwd = brain dir, bytecode
    # writing off) plus a run from an unrelated cwd to prove path independence.
    from_inside="$(cd "$brain" && PYTHONDONTWRITEBYTECODE=1 "$PYTHON" file_memory.py --version)"
    from_outside="$(cd / && PYTHONDONTWRITEBYTECODE=1 "$PYTHON" "$brain/file_memory.py" --version)"
    [[ "$from_inside" == "file_memory "* ]] || die "bundled brain did not answer --version: '$from_inside'"
    [[ "$from_inside" == "$from_outside" ]] || die "bundled brain answers differently from another cwd: '$from_inside' vs '$from_outside'"
    BRAIN_VERSION="${from_inside#file_memory }"
    if find "$app" -name __pycache__ -print -quit | grep -q .; then
        die "__pycache__ appeared inside the bundle after the smoke run; Python bytecode must never be written into the signed app"
    fi
    if [[ "$BRAIN_VERSION" != "$VERSION" ]]; then
        warn "app version $VERSION differs from the brain's FILE_MEMORY_VERSION $BRAIN_VERSION (file_memory_config.py); both are recorded in the receipt"
    fi
    count="$(find "$brain" -name '*.py' | wc -l | tr -d ' ')"
    log "bundled brain OK: file_memory $BRAIN_VERSION ($count python files)"
}

# --------------------------------------------------------------------- sign

stage_app() {
    rm -rf "$STAGING_DIR"
    mkdir -p "$STAGING_DIR/dmgroot"
    ditto "$BUILT_APP" "$STAGING_DIR/dmgroot/List.app"
    # Finder info / resource forks on copied assets break codesign ("detritus").
    xattr -cr "$STAGING_DIR/dmgroot/List.app"
    ln -s /Applications "$STAGING_DIR/dmgroot/Applications"
    APP="$STAGING_DIR/dmgroot/List.app"
}

is_macho() {
    local magic
    magic="$(od -An -tx1 -N4 "$1" 2>/dev/null | tr -d ' \n')"
    case "$magic" in
        cafebabe|bebafeca|feedface|feedfacf|cefaedfe|cffaedfe) return 0 ;;
    esac
    return 1
}

sign_code() {
    local target="$1" entitlements="${2:-}"
    local -a cmd=(codesign --force --options runtime --timestamp --sign "$SIGNING_IDENTITY")
    if [[ -n "$entitlements" ]]; then
        cmd+=(--entitlements "$entitlements")
    fi
    log "codesign: ${target#"$STAGING_DIR/"}${entitlements:+  (entitlements: $(basename "$entitlements"))}"
    "${cmd[@]}" "$target"
    SIGNED_OBJECTS+=("$target")
}

# Sign every Mach-O under <bundle>/Contents/MacOS except the bundle's own main
# executable, which codesign signs when the bundle itself is signed.
sign_loose_machos() {
    local bundle="$1" main_exe="$2" file
    while IFS= read -r -d '' file; do
        if [[ "$file" == "$main_exe" ]]; then
            continue
        fi
        if is_macho "$file"; then
            sign_code "$file"
        fi
    done < <(find "$bundle/Contents/MacOS" -type f -print0 | sort -z)
}

sign_app() {
    local collector="$APP/Contents/Library/LoginItems/ListActivityCollector.app"
    [[ -d "$collector" ]] || die "login item missing: $collector"
    SIGNED_OBJECTS=()
    sign_loose_machos "$collector" "$collector/Contents/MacOS/ListActivityCollector"
    sign_loose_machos "$APP" "$APP/Contents/MacOS/List"
    sign_code "$collector" "$COLLECTOR_ENTITLEMENTS"
    sign_code "$APP" "$APP_ENTITLEMENTS"
}

verify_signed_app() {
    local object details short
    log "codesign --verify --deep --strict --verbose=2 List.app"
    codesign --verify --deep --strict --verbose=2 "$APP"
    for object in "${SIGNED_OBJECTS[@]}"; do
        short="${object#"$STAGING_DIR/"}"
        details="$(codesign -dvv "$object" 2>&1)"
        log "signature: $short"
        printf '%s\n' "$details" | grep -E '^(Identifier|Authority|TeamIdentifier|Timestamp|CodeDirectory)' | sed 's|^|    |'
        grep -qE '^CodeDirectory .*flags=.*runtime' <<<"$details" || die "hardened runtime flag missing on $short"
        grep -qE "^TeamIdentifier=$TEAM_ID\$" <<<"$details" || die "TeamIdentifier on $short is not $TEAM_ID"
        grep -qE '^Timestamp=' <<<"$details" || die "secure timestamp missing on $short"
    done
    log "codesign -dv --entitlements - List.app"
    codesign -dv --entitlements - "$APP" 2>&1 | sed 's|^|    |'
    codesign -d --entitlements - "$APP" 2>/dev/null | grep -q 'com.apple.security.automation.apple-events' \
        || die "com.apple.security.automation.apple-events did not land on List.app"
}

# ---------------------------------------------------------------- notarize

json_field() {
    "$PYTHON" -c 'import json, sys
try:
    value = json.load(sys.stdin).get(sys.argv[1], "")
except ValueError:
    value = ""
print("" if value is None else value)' "$2" <<<"$1"
}

# Submits $1, waits, and leaves the submission id in NOTARY_SUBMISSION_ID.
# Anything but Accepted fetches Apple's log and fails the release.
notarize_path() {
    local path="$1" label="$2" output status logfile
    log "notarytool submit ($label): $(basename "$path") — waiting for Apple"
    output="$(xcrun notarytool submit "$path" --keychain-profile "$NOTARY_PROFILE" --wait --output-format json 2>&1)" \
        || die "notarytool submit failed for the $label:
$output"
    NOTARY_SUBMISSION_ID="$(json_field "$output" id)"
    status="$(json_field "$output" status)"
    log "notarization ($label): id=${NOTARY_SUBMISSION_ID:-?} status=${status:-?}"
    if [[ "$status" != "Accepted" ]]; then
        logfile="$DIST_DIR/$ARTIFACT_STEM.notarytool-$label.log"
        if [[ -n "$NOTARY_SUBMISSION_ID" ]]; then
            xcrun notarytool log "$NOTARY_SUBMISSION_ID" --keychain-profile "$NOTARY_PROFILE" "$logfile" || true
            if [[ -f "$logfile" ]]; then
                cat "$logfile"
            fi
        fi
        die "notarization of the $label was not Accepted (status: ${status:-unknown}). Apple's log: $logfile"
    fi
}

notarize_app() {
    local zip="$STAGING_DIR/$ARTIFACT_STEM.zip"
    ditto -c -k --keepParent "$APP" "$zip"
    notarize_path "$zip" "app"
    APP_SUBMISSION_ID="$NOTARY_SUBMISSION_ID"
    xcrun stapler staple "$APP"
    xcrun stapler validate "$APP"
    # The ticket lives outside the seal; prove the signature survived stapling.
    codesign --verify --deep --strict "$APP"
}

# ---------------------------------------------------------------------- dmg

# `hdiutil create -srcfolder` intermittently fails with "Resource busy" right
# after heavy writes to the source folder (codesign/ditto have just touched
# every file; Spotlight and XProtect race the temporary image). It succeeds on
# a retry, so this is bounded and logged, never silent.
HDIUTIL_CREATE_ATTEMPTS=5
HDIUTIL_RETRY_SECONDS=3

hdiutil_create_with_retry() {
    local attempt
    for attempt in $(seq 1 "$HDIUTIL_CREATE_ATTEMPTS"); do
        if hdiutil create -volname "$VOLUME_NAME" -srcfolder "$STAGING_DIR/dmgroot" -ov -fs "HFS+" -format UDZO "$DMG_PATH"; then
            return 0
        fi
        if [[ "$attempt" -lt "$HDIUTIL_CREATE_ATTEMPTS" ]]; then
            warn "hdiutil create failed (attempt $attempt/$HDIUTIL_CREATE_ATTEMPTS); retrying in ${HDIUTIL_RETRY_SECONDS}s"
            sleep "$HDIUTIL_RETRY_SECONDS"
        fi
    done
    die "hdiutil create failed $HDIUTIL_CREATE_ATTEMPTS times for $DMG_NAME"
}

make_dmg() {
    log "hdiutil create $DMG_NAME"
    rm -f "$DMG_PATH"
    hdiutil_create_with_retry
    codesign --force --timestamp --sign "$SIGNING_IDENTITY" "$DMG_PATH"
    codesign --verify --verbose=2 "$DMG_PATH"
    hdiutil verify "$DMG_PATH"
}

notarize_dmg() {
    notarize_path "$DMG_PATH" "dmg"
    DMG_SUBMISSION_ID="$NOTARY_SUBMISSION_ID"
    xcrun stapler staple "$DMG_PATH"
    xcrun stapler validate "$DMG_PATH"
}

assess_gatekeeper() {
    local app_result dmg_result
    if [[ $SKIP_NOTARIZE -eq 1 ]]; then
        log "Gatekeeper assessment (informational: an unnotarized build is expected to be rejected)"
        spctl -a -t exec -vv "$APP" 2>&1 | sed 's|^|    |' || true
        spctl -a -t open --context context:primary-signature -v "$DMG_PATH" 2>&1 | sed 's|^|    |' || true
        return 0
    fi
    log "Gatekeeper assessment"
    app_result="$(spctl -a -t exec -vv "$APP" 2>&1)" || die "Gatekeeper rejected the stapled app:
$app_result"
    printf '%s\n' "$app_result" | sed 's|^|    |'
    grep -q "source=Notarized Developer ID" <<<"$app_result" || die "the app is not assessed as Notarized Developer ID:
$app_result"
    dmg_result="$(spctl -a -t open --context context:primary-signature -v "$DMG_PATH" 2>&1)" || die "Gatekeeper rejected the stapled DMG:
$dmg_result"
    printf '%s\n' "$dmg_result" | sed 's|^|    |'
}

# ------------------------------------------------------------------ receipt

write_checksum_and_receipt() {
    local notarized=0 entitlement_keys finished_at dmg_size
    if [[ $SKIP_NOTARIZE -eq 0 ]]; then
        notarized=1
    fi
    (cd "$DIST_DIR" && shasum -a 256 "$DMG_NAME" > "$SHA_PATH")
    DMG_SHA256="$(cut -d' ' -f1 "$SHA_PATH")"
    dmg_size="$(stat -f%z "$DMG_PATH")"
    entitlement_keys="$(plutil -p "$APP_ENTITLEMENTS" | grep -o '"com\.apple\.[^"]*"' | tr -d '"' | tr '\n' ' ' || true)"
    finished_at="$(utc_now)"
    RCPT_ARTIFACT="$DMG_NAME" RCPT_SHA256="$DMG_SHA256" RCPT_SIZE="$dmg_size" \
    RCPT_IDENTITY="$SIGNING_IDENTITY" RCPT_TEAM_ID="$TEAM_ID" RCPT_VERSION="$VERSION" \
    RCPT_BRAIN_VERSION="$BRAIN_VERSION" RCPT_GIT_REV="$GIT_REV" RCPT_TARGET="$DEPLOYMENT_TARGET" \
    RCPT_MINOS="$BINARY_MINOS" RCPT_ARCH="$BINARY_ARCH" RCPT_NOTARIZED="$notarized" \
    RCPT_APP_SUBMISSION="$APP_SUBMISSION_ID" RCPT_DMG_SUBMISSION="$DMG_SUBMISSION_ID" \
    RCPT_NOTARY_PROFILE="$NOTARY_PROFILE" RCPT_STARTED="$STARTED_AT" RCPT_FINISHED="$finished_at" \
    RCPT_ENTITLEMENTS="$entitlement_keys" \
    RCPT_MACOS="$(sw_vers -productVersion 2>/dev/null || echo unknown)" \
    RCPT_XCODE="$(xcodebuild -version 2>/dev/null | head -n 1 || echo unknown)" \
    "$PYTHON" - "$RECEIPT_PATH" <<'PY'
import json
import os
import sys

e = os.environ
notarized = e["RCPT_NOTARIZED"] == "1"
receipt = {
    "product": "LIST Desktop Agent (List.app)",
    "bundle_id": "com.list.memory",
    "artifact": e["RCPT_ARTIFACT"],
    "sha256": e["RCPT_SHA256"],
    "size_bytes": int(e["RCPT_SIZE"]),
    "version": e["RCPT_VERSION"],
    "brain_version": e["RCPT_BRAIN_VERSION"],
    "git_revision": e["RCPT_GIT_REV"],
    "signing_identity": e["RCPT_IDENTITY"],
    "team_id": e["RCPT_TEAM_ID"],
    "hardened_runtime": True,
    "app_entitlements": [key for key in e["RCPT_ENTITLEMENTS"].split() if key],
    "deployment_target": e["RCPT_TARGET"],
    "binary_min_macos": e["RCPT_MINOS"],
    "architectures": e["RCPT_ARCH"].split(),
    "notarized": notarized,
    "stapled": notarized,
    "releasable": notarized,
    "notary_profile": e["RCPT_NOTARY_PROFILE"] if notarized else None,
    "app_submission_id": e["RCPT_APP_SUBMISSION"] or None,
    "dmg_submission_id": e["RCPT_DMG_SUBMISSION"] or None,
    "started_at": e["RCPT_STARTED"],
    "finished_at": e["RCPT_FINISHED"],
    "built_on": {"macos": e["RCPT_MACOS"], "xcode": e["RCPT_XCODE"]},
}
with open(sys.argv[1], "w", encoding="utf-8") as fh:
    json.dump(receipt, fh, indent=2, sort_keys=True)
    fh.write("\n")
PY
}

# --------------------------------------------------------------------- main

main() {
    local arg
    for arg in "$@"; do
        case "$arg" in
            --help|-h) usage; exit 0 ;;
            --skip-notarize) SKIP_NOTARIZE=1 ;;
            --dry-run) DRY_RUN=1 ;;
            *) usage >&2; die "unknown argument: $arg" ;;
        esac
    done

    preflight_tools
    resolve_signing_identity
    if [[ $SKIP_NOTARIZE -eq 0 ]]; then
        check_notary_profile
    fi
    VERSION="$(read_version_from_build_script)"
    [[ -n "$VERSION" ]] || die "could not read CFBundleShortVersionString from $BUILD_SCRIPT"
    GIT_REV="$(git_revision)"

    ARTIFACT_STEM="List-$VERSION"
    if [[ $SKIP_NOTARIZE -eq 1 ]]; then
        ARTIFACT_STEM="$ARTIFACT_STEM-UNNOTARIZED"
    fi
    DMG_NAME="$ARTIFACT_STEM.dmg"
    DMG_PATH="$DIST_DIR/$DMG_NAME"
    SHA_PATH="$DMG_PATH.sha256"
    RECEIPT_PATH="$DIST_DIR/$ARTIFACT_STEM.release.json"
    LOG_PATH="$DIST_DIR/$ARTIFACT_STEM.release.log"
    STAGING_DIR="$DIST_DIR/.staging-$ARTIFACT_STEM"

    print_plan
    if [[ $DRY_RUN -eq 1 ]]; then
        log "DRY RUN: nothing was built, signed or written."
        STAGING_DIR=""
        exit 0
    fi

    mkdir -p "$DIST_DIR"
    exec > >(tee "$LOG_PATH") 2>&1
    STARTED_AT="$(utc_now)"
    log "release started $STARTED_AT (log: $LOG_PATH)"

    build_app
    smoke_bundled_brain "$BUILT_APP"
    stage_app
    sign_app
    verify_signed_app
    if [[ $SKIP_NOTARIZE -eq 0 ]]; then
        notarize_app
    fi
    make_dmg
    if [[ $SKIP_NOTARIZE -eq 0 ]]; then
        notarize_dmg
    fi
    assess_gatekeeper
    write_checksum_and_receipt
    rm -rf "$STAGING_DIR"
    STAGING_DIR=""

    log "Artifacts:"
    printf '    %s\n' "$DMG_PATH" "$SHA_PATH" "$RECEIPT_PATH" "$LOG_PATH"
    if [[ $SKIP_NOTARIZE -eq 1 ]]; then
        printf '%s\n' "NOT RELEASABLE: $DMG_NAME is Developer ID signed but NOT notarized (--skip-notarize); Gatekeeper will refuse it on other Macs. Store the notarytool profile and run without --skip-notarize to produce a releasable DMG."
    else
        log "Notarized and stapled. Releasable: $DMG_NAME (sha256 $DMG_SHA256)"
    fi
}

main "$@"
