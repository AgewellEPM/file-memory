#!/usr/bin/env bash
# Build List.app from the Swift sources (no Xcode project).
#
# Release knobs — every one optional; unset means today's development build:
#   LIST_MACOS_DEPLOYMENT_TARGET=13.0  compile for that macOS and advertise it as
#       LSMinimumSystemVersion. Bare swiftc otherwise targets the host OS, so a
#       build made on macOS 26 refuses to launch on anything older.
#   LIST_BUNDLE_BRAIN=1  copy the Python brain into Contents/Resources/brain so
#       an installed app no longer needs this checkout (Backend.swift prefers it).
#   LIST_SKIP_ADHOC_SIGN=1  leave the bundle unsigned; scripts/release-macos-dmg.sh
#       signs it with Developer ID + hardened runtime instead.
#   LIST_SIGNING_IDENTITY  an installed Developer ID identity; defaults to ad-hoc.
#   LIST_APP_OUTPUT  optional .app output path for a separate review build.
set -euo pipefail
cd "$(dirname "$0")"

APP="${LIST_APP_OUTPUT:-List.app}"
REPO_ROOT="$(cd .. && pwd)"
DEPLOYMENT_TARGET="${LIST_MACOS_DEPLOYMENT_TARGET:-13.0}"
MIN_SYSTEM_VERSION="$DEPLOYMENT_TARGET"
SIGNING_IDENTITY="${LIST_SIGNING_IDENTITY:--}"
SWIFT_TARGET_FLAGS=()
if [[ -n "$DEPLOYMENT_TARGET" ]]; then
    SWIFT_TARGET_FLAGS=(-target "$(uname -m)-apple-macos${DEPLOYMENT_TARGET}")
fi
LEGACY_APP="FileMemoryBar.app"
[[ "$APP" == *.app && "$APP" != "/.app" ]] || { echo "LIST_APP_OUTPUT must name an app bundle" >&2; exit 1; }
rm -rf "$APP"
if [[ "$APP" == "List.app" ]]; then rm -rf "$LEGACY_APP"; fi
mkdir -p "$APP/Contents/MacOS"
mkdir -p "$APP/Contents/Resources"
cp assets/applications/retro-memory.png "$APP/Contents/Resources/retro-memory.png"
mkdir -p "$APP/Contents/Library/LaunchAgents"
mkdir -p "$APP/Contents/Library/LoginItems/ListActivityCollector.app/Contents/MacOS"

# Unquoted heredoc on purpose: only ${MIN_SYSTEM_VERSION} expands (no other $ inside).
cat > "$APP/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleIdentifier</key><string>com.list.memory</string>
    <key>CFBundleName</key><string>List</string>
    <key>CFBundleDisplayName</key><string>List</string>
    <key>CFBundleExecutable</key><string>List</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleShortVersionString</key><string>0.6.1</string>
    <key>LSMinimumSystemVersion</key><string>${MIN_SYSTEM_VERSION}</string>
    <key>LSUIElement</key><true/>
    <key>NSAppTransportSecurity</key>
    <dict>
        <key>NSAllowsLocalNetworking</key><true/>
    </dict>
    <key>NSDesktopFolderUsageDescription</key>
    <string>List indexes files you choose to remember and connects them to your local work history.</string>
    <key>NSDocumentsFolderUsageDescription</key>
    <string>List indexes files you choose to remember and connects them to your local work history.</string>
    <key>NSDownloadsFolderUsageDescription</key>
    <string>List indexes files you choose to remember and connects them to your local work history.</string>
    <key>NSRemovableVolumesUsageDescription</key>
    <string>List reads the files and finalized screen archives you choose on removable drives to build your private work history.</string>
    <key>NSAppleEventsUsageDescription</key>
    <string>List asks System Events for the name of the front window so your activity timeline can say which app you were using.</string>
</dict>
</plist>
PLIST

cat > "$APP/Contents/Library/LoginItems/ListActivityCollector.app/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleIdentifier</key><string>com.list.memory.activitycollector</string>
    <key>CFBundleName</key><string>List Activity Collector</string>
    <key>CFBundleDisplayName</key><string>List Activity Collector</string>
    <key>CFBundleExecutable</key><string>ListActivityCollector</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleShortVersionString</key><string>1.1</string>
    <key>LSMinimumSystemVersion</key><string>${MIN_SYSTEM_VERSION}</string>
    <key>LSUIElement</key><true/>
</dict>
</plist>
PLIST

cat > "$APP/Contents/Library/LaunchAgents/com.list.activity-collector.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>Label</key><string>com.list.activity-collector</string>
    <key>BundleProgram</key><string>Contents/Library/LoginItems/ListActivityCollector.app/Contents/MacOS/ListActivityCollector</string>
    <key>RunAtLoad</key><true/>
    <key>KeepAlive</key><true/>
    <key>ProcessType</key><string>Interactive</string>
</dict>
</plist>
PLIST

swiftc -O ${SWIFT_TARGET_FLAGS[@]+"${SWIFT_TARGET_FLAGS[@]}"} -o "$APP/Contents/Library/LoginItems/ListActivityCollector.app/Contents/MacOS/ListActivityCollector" ListActivityCollector.swift
swiftc -O ${SWIFT_TARGET_FLAGS[@]+"${SWIFT_TARGET_FLAGS[@]}"} -o "$APP/Contents/MacOS/List" BackendProcessOutput.swift Backend.swift BackendModels.swift JournalPresentation.swift UIPrimitives.swift DayDigestStore.swift ListCoreClient.swift NotesView.swift ApplicationsView.swift ApplicationEvidenceView.swift ApplicationControlView.swift AIHistoryView.swift VideoArchiveView.swift HoursView.swift ProjectWorkspaceView.swift DesktopCleanupButton.swift AutopilotButton.swift IsolatedTesterResetButton.swift MainViewController.swift MainViewController+Billing.swift MainViewController+Calendar.swift MainViewController+Chat.swift MainViewController+DayContent.swift MainViewController+Detail.swift MainViewController+Files.swift MainViewController+Home.swift MainViewController+Navigation.swift MainViewController+NetworkEstate.swift MainViewController+Search.swift MainViewController+Semantic.swift MainViewController+Shell.swift MainViewController+SystemStatus.swift MainViewController+VirtualMachines.swift SettingsView.swift FileMemoryBar.swift
PERSLIS_VIEWER="${PERSLIS_VIEWER_BINARY:-$HOME/perslis-vanilla-wt/.build/release/perslis-bridge-viewer}"
if [[ -x "$PERSLIS_VIEWER" ]]; then
    cp "$PERSLIS_VIEWER" "$APP/Contents/MacOS/PerslisBridgeViewer"
fi
PERSLIS_EXCHANGE="${PERSLIS_DATA_EXCHANGE_BINARY:-$HOME/perslis-vanilla-wt/.build/release/perslis-data-exchange}"
if [[ -x "$PERSLIS_EXCHANGE" ]]; then
    cp "$PERSLIS_EXCHANGE" "$APP/Contents/MacOS/PerslisDataExchange"
fi
PERSLIS_ESTATE="${PERSLIS_ESTATE_BINARY:-$HOME/perslis-vanilla-wt/.build/release/perslis-estate}"
if [[ -x "$PERSLIS_ESTATE" ]]; then
    cp "$PERSLIS_ESTATE" "$APP/Contents/MacOS/PerslisEstate"
fi
PERSLIS_TERMINAL="${PERSLIS_TERMINAL_BINARY:-$HOME/perslis-vanilla-wt/.build/release/perslis-terminal}"
if [[ -x "$PERSLIS_TERMINAL" ]]; then
    cp "$PERSLIS_TERMINAL" "$APP/Contents/MacOS/PerslisTerminal"
fi
if [[ "${LIST_BUNDLE_BRAIN:-0}" == "1" ]]; then
    # Ship the Python brain inside the bundle. The family is file_memory.py +
    # every top-level file_memory_*.py (they import each other lazily) + the
    # two MCP bridges the CLI spawns by sibling path. tests/, docs/ (except the
    # privacy statement the app opens), apps/, services/ and __pycache__ never
    # ship. A missing file fails the build instead of shipping a hollow brain.
    BRAIN_DIR="$APP/Contents/Resources/brain"
    mkdir -p "$BRAIN_DIR/docs" "$BRAIN_DIR/bar/assets"
    cp "$REPO_ROOT/file_memory.py" "$BRAIN_DIR/"
    cp "$REPO_ROOT"/file_memory_*.py "$BRAIN_DIR/"
    cp "$REPO_ROOT/list_kist_mcp.py" "$REPO_ROOT/list_outreach_mcp.py" "$BRAIN_DIR/"
    # Repo-relative files the app resolves through Backend.projectDir.
    cp "$REPO_ROOT/docs/PRIVACY.md" "$BRAIN_DIR/docs/PRIVACY.md"
    cp assets/menubar-icon.png "$BRAIN_DIR/bar/assets/menubar-icon.png"
    echo "Bundled brain: $(find "$BRAIN_DIR" -name '*.py' | wc -l | tr -d ' ') python files in $BRAIN_DIR"
fi

if [[ "${LIST_SKIP_ADHOC_SIGN:-0}" == "1" ]]; then
    echo "Skipped ad-hoc codesign (LIST_SKIP_ADHOC_SIGN=1); scripts/release-macos-dmg.sh signs the bundle."
else
    codesign -f -s "$SIGNING_IDENTITY" "$APP/Contents/Library/LoginItems/ListActivityCollector.app"
    codesign -f -s "$SIGNING_IDENTITY" "$APP"
fi
echo "Built $APP"
