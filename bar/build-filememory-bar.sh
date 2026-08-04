#!/usr/bin/env bash
# Build FileMemoryBar.app from the single Swift source (no Xcode project).
set -euo pipefail
cd "$(dirname "$0")"

APP="FileMemoryBar.app"
rm -rf "$APP"
mkdir -p "$APP/Contents/MacOS"

cat > "$APP/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
    <key>CFBundleIdentifier</key><string>com.filememory.bar</string>
    <key>CFBundleName</key><string>FileMemoryBar</string>
    <key>CFBundleExecutable</key><string>FileMemoryBar</string>
    <key>CFBundlePackageType</key><string>APPL</string>
    <key>CFBundleShortVersionString</key><string>0.1.0</string>
    <key>LSMinimumSystemVersion</key><string>12.0</string>
    <key>LSUIElement</key><true/>
</dict>
</plist>
PLIST

swiftc -O -o "$APP/Contents/MacOS/FileMemoryBar" FileMemoryBar.swift
codesign -f -s - "$APP" >/dev/null 2>&1
echo "Built $APP"
