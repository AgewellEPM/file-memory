#!/usr/bin/env bash
# Build List.app from the single Swift source (no Xcode project).
set -euo pipefail
cd "$(dirname "$0")"

APP="List.app"
LEGACY_APP="FileMemoryBar.app"
rm -rf "$APP" "$LEGACY_APP"
mkdir -p "$APP/Contents/MacOS"
mkdir -p "$APP/Contents/Resources"
cp assets/applications/retro-memory.png "$APP/Contents/Resources/retro-memory.png"
mkdir -p "$APP/Contents/Library/LaunchAgents"
mkdir -p "$APP/Contents/Library/LoginItems/ListActivityCollector.app/Contents/MacOS"

cat > "$APP/Contents/Info.plist" <<'PLIST'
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
    <key>LSMinimumSystemVersion</key><string>12.0</string>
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
    <string>List reads finalized TinkyStream archives and stores their private transcripts on your PRO-G40 drive.</string>
</dict>
</plist>
PLIST

cat > "$APP/Contents/Library/LoginItems/ListActivityCollector.app/Contents/Info.plist" <<'PLIST'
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
    <key>LSMinimumSystemVersion</key><string>12.0</string>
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

swiftc -O -o "$APP/Contents/Library/LoginItems/ListActivityCollector.app/Contents/MacOS/ListActivityCollector" ListActivityCollector.swift
swiftc -O -o "$APP/Contents/MacOS/List" BackendProcessOutput.swift DayDigestStore.swift ListCoreClient.swift NotesView.swift ApplicationsView.swift ApplicationEvidenceView.swift ApplicationControlView.swift AIHistoryView.swift VideoArchiveView.swift HoursView.swift ProjectWorkspaceView.swift DesktopCleanupButton.swift AutopilotButton.swift FileMemoryBar.swift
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
codesign -f -s - "$APP/Contents/Library/LoginItems/ListActivityCollector.app" >/dev/null 2>&1
codesign -f -s - "$APP" >/dev/null 2>&1
echo "Built $APP"
