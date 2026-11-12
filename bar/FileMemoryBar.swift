// FileMemoryBar v3 — native window front-end for file_memory.
// Home (dashboard) · Files (Finder-grade toolbar) · Days (capsule reader
// with inline images) · Chat (grounded, source rail, permission-mode
// actions). Design: docs/UX_BAR_PLAN.md. Thin UI over the CLI's --json.

import AppKit
import AVFoundation
import Darwin
import Foundation
import ServiceManagement

weak var gAppDelegate: AppDelegate?

// MARK: - App delegate

final class AppDelegate: NSObject, NSApplicationDelegate {
    private var statusItem: NSStatusItem!
    private var window: NSWindow?
    // Retained manually: the window no longer owns the controller via
    // contentViewController (see showMainWindow for why).
    private var mainViewController: MainViewController?
    private var settingsWindow: NSWindow?
    private var embeddedCollector: Process?
    private var isTerminating = false
    private var recoveryTimer: Timer?
    private var recoveryCheckpointRunning = false
    private var videoArchiveTimer: Timer?
    private var videoArchiveProcessing = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        gAppDelegate = self
        NSApp.setActivationPolicy(.accessory)
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        if let button = statusItem.button {
            let iconURL = Backend.projectDir.appendingPathComponent("bar/assets/menubar-icon.png")
            if let icon = NSImage(contentsOf: iconURL) {
                icon.size = NSSize(width: 20, height: 20)
                icon.isTemplate = false
                button.image = icon
            } else {
                button.image = NSImage(
                    systemSymbolName: "doc.text.magnifyingglass",
                    accessibilityDescription: "List"
                )
            }
            button.action = #selector(toggleWindow)
            button.target = self
        }
        armEmbeddedCollector()
        armAutomaticRecovery()
        // External archive access starts only after a successful, user-opened
        // Videos pane. Startup must never queue removable-volume prompts.
        // A direct launch is an explicit request to see List; open the
        // journal immediately. The menu-bar button still hides/reopens it.
        // Retain the delegate through the deferred first presentation. A weak
        // launch block can be dropped by optimized accessory builds before it
        // ever creates the window, leaving only a seemingly dead menu item.
        DispatchQueue.main.async { self.showMainWindow() }
    }

    /// Prefer the supported bundled LaunchAgent. Ad-hoc development builds
    /// can be denied registration by macOS, so LIST also keeps the exact same
    /// signed helper alive as a child while the menu-bar app is running. This
    /// makes tracking self-starting without changing any source repository.
    private func armEmbeddedCollector() {
        if #available(macOS 13.0, *) {
            let service = SMAppService.agent(plistName: "com.list.activity-collector.plist")
            if service.status != .enabled {
                do { try service.register() }
                catch { NSLog("LIST collector service registration: \(error)") }
            }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) { [weak self] in
            self?.ensureEmbeddedCollectorRunning()
        }
    }

    private func ensureEmbeddedCollectorRunning() {
        guard !isTerminating else { return }
        let bundleID = "com.list.memory.activitycollector"
        if !NSRunningApplication.runningApplications(withBundleIdentifier: bundleID).isEmpty {
            return
        }
        if embeddedCollector?.isRunning == true { return }
        let executable = Bundle.main.bundleURL
            .appendingPathComponent("Contents/Library/LoginItems/ListActivityCollector.app")
            .appendingPathComponent("Contents/MacOS/ListActivityCollector")
        guard FileManager.default.isExecutableFile(atPath: executable.path) else {
            NSLog("LIST collector executable is missing: \(executable.path)")
            return
        }
        let process = Process()
        process.executableURL = executable
        var environment = ProcessInfo.processInfo.environment
        if environment["FILE_MEMORY_BASE_DIR"] == nil {
            environment["FILE_MEMORY_BASE_DIR"] = NSString(string: "~/.file_memory")
                .expandingTildeInPath
        }
        process.environment = environment
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        process.terminationHandler = { [weak self, weak process] _ in
            DispatchQueue.main.async {
                guard let self else { return }
                if self.embeddedCollector === process { self.embeddedCollector = nil }
                guard !self.isTerminating else { return }
                DispatchQueue.main.asyncAfter(deadline: .now() + 15) { [weak self] in
                    self?.ensureEmbeddedCollectorRunning()
                }
            }
        }
        do {
            try process.run()
            embeddedCollector = process
        } catch {
            NSLog("LIST collector direct start: \(error)")
        }
    }

    private func armAutomaticRecovery() {
        recoveryTimer?.invalidate()
        recoveryTimer = Timer.scheduledTimer(withTimeInterval: 300, repeats: true) {
            [weak self] _ in self?.runAutomaticRecoveryCheckpoint()
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 8) { [weak self] in
            self?.runAutomaticRecoveryCheckpoint()
        }
    }

    private func runAutomaticRecoveryCheckpoint() {
        guard !isTerminating, !recoveryCheckpointRunning else { return }
        recoveryCheckpointRunning = true
        Backend.runData(["recovery", "automatic", "--supervisor", "app_timer", "--json"]) { [weak self] _, error in
            guard let self else { return }
            self.recoveryCheckpointRunning = false
            if let error { NSLog("LIST automatic recovery: \(error)") }
        }
    }

    /// Analyze at most one finalized TinkyStream archive at a time. Running
    /// under List's native app identity lets macOS apply the user's removable-
    /// volume permission to the responsible application instead of denying a
    /// bare /usr/bin/python3 LaunchAgent. The Python layer also holds a
    /// process-wide nonblocking lock, so a manual Videos-pane run cannot race.
    func armAutomaticVideoArchive() {
        guard videoArchiveTimer == nil, !isTerminating else { return }
        videoArchiveTimer = Timer.scheduledTimer(withTimeInterval: 60, repeats: true) {
            [weak self] _ in self?.runAutomaticVideoArchive()
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 12) { [weak self] in
            self?.runAutomaticVideoArchive()
        }
    }

    private func runAutomaticVideoArchive() {
        guard !isTerminating, !videoArchiveProcessing else { return }
        videoArchiveProcessing = true
        Backend.runData(["videos", "run", "--limit", "1", "--supervisor", "app_timer", "--json"],
                        key: "automatic-video-archive") {
            [weak self] data, error in
            guard let self else { return }
            self.videoArchiveProcessing = false
            let result = data.flatMap { try? JSONSerialization.jsonObject(with: $0) as? [String: Any] }
            let available = (result?["scan"] as? [String: Any])?["available"] as? Bool
            if error != nil || available == false {
                self.videoArchiveTimer?.invalidate()
                self.videoArchiveTimer = nil
                NSLog("LIST video archive paused; reopen Videos to retry: \(error ?? "drive unavailable")")
            }
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        isTerminating = true
        Backend.shutdown()
        recoveryTimer?.invalidate()
        recoveryTimer = nil
        videoArchiveTimer?.invalidate()
        videoArchiveTimer = nil
        if embeddedCollector?.isRunning == true { embeddedCollector?.terminate() }
        embeddedCollector = nil
    }

    @objc func toggleWindow() {
        if let existing = window, existing.isVisible {
            existing.orderOut(nil)
            return
        }
        showMainWindow()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showMainWindow()
        return true
    }

    func applicationShouldTerminateAfterLastWindowClosed(_ sender: NSApplication) -> Bool {
        false // Keep the menu-bar item and automatic tester monitor alive.
    }

    private func showMainWindow() {
        // Virtual test displays and disconnected monitors can remain in
        // NSScreen.screens briefly after a session ends. Always ground a
        // direct LIST launch on the user's real main display (origin 0,0),
        // rather than whichever transient screen AppKit currently calls main.
        let launchScreen = NSScreen.screens.first {
            abs($0.frame.origin.x) < 1 && abs($0.frame.origin.y) < 1
        } ?? NSScreen.main
        if window == nil {
            // Deliberately NOT NSWindow(contentViewController:). That path
            // makes AppKit derive the window's min/max/ideal size from the
            // content's Auto Layout fitting size and re-derive it on every
            // layout pass — the window then snaps to content and refuses
            // user resizing ("won't condense", auto-grows past the screen).
            // A plain frame-driven contentView leaves the window fully
            // user-resizable; the content follows via its own constraints.
            let vc = MainViewController()
            let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1400, height: 820),
                             styleMask: [.titled, .closable, .miniaturizable,
                                         .resizable, .fullSizeContentView],
                             backing: .buffered, defer: false)
            vc.view.autoresizingMask = [.width, .height]
            w.contentView = vc.view
            mainViewController = vc
            w.title = "List"
            w.styleMask = [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView]
            w.titleVisibility = .hidden
            w.titlebarAppearsTransparent = true
            w.isMovableByWindowBackground = true
            w.backgroundColor = Neon.bg
            w.isReleasedWhenClosed = false
            w.appearance = NSAppearance(named: .darkAqua)
            w.minSize = NSSize(width: 1050, height: 620)
            // Explicit content min/max stop AppKit from deriving window
            // resize limits from the content's fitting size. Without these,
            // wide day content (screenshots, long rows) silently raises the
            // window's minimum until it can't condense — or even auto-grows
            // it past the screen edge.
            w.contentMinSize = NSSize(width: 1050, height: 600)
            w.contentMaxSize = NSSize(width: CGFloat.greatestFiniteMagnitude,
                                      height: CGFloat.greatestFiniteMagnitude)
            w.collectionBehavior = [.moveToActiveSpace, .fullScreenPrimary]

            // Start the redesigned shell at a useful dashboard size, while
            // still respecting smaller displays and remembering later moves.
            let frameName = "ListJournalFirstShellWindowV1"
            let restored = w.setFrameUsingName(frameName)
            if !restored {
                let visible = launchScreen?.visibleFrame
                    ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
                w.setContentSize(NSSize(width: min(1400, visible.width - 40),
                                        height: min(820, visible.height - 40)))
                var frame = w.frame
                frame.origin = NSPoint(
                    x: visible.midX - frame.width / 2,
                    y: visible.midY - frame.height / 2
                )
                w.setFrame(frame, display: false)
            } else if let screen = launchScreen {
                // A remembered frame may belong to a disconnected monitor.
                // Constrain it to the current display so LIST never appears
                // to launch invisibly on another Space or stale screen.
                w.setFrame(w.constrainFrameRect(w.frame, to: screen), display: false)
            }
            w.setFrameAutosaveName(frameName)
            window = w
        }
        window!.orderFrontRegardless()
        window!.makeKeyAndOrderFront(nil)
        if #available(macOS 14, *) {
            NSRunningApplication.current.activate(options: [.activateAllWindows])
        } else {
            NSRunningApplication.current.activate(options: [.activateAllWindows,
                                                             .activateIgnoringOtherApps])
        }
    }

    func showSettings() {
        if settingsWindow == nil {
            let w = NSWindow(contentViewController: SettingsViewController())
            w.title = "List Settings"
            w.styleMask = [.titled, .closable]
            w.isReleasedWhenClosed = false
            settingsWindow = w
        }
        settingsWindow!.center()
        NSApp.activate(ignoringOtherApps: true)
        settingsWindow!.makeKeyAndOrderFront(nil)
    }

    func closeMain() { window?.orderOut(nil) }
}

@main
struct ListApplicationMain {
    static func main() {
        let app = NSApplication.shared
        let delegate = AppDelegate()
        app.delegate = delegate
        // NSApplication does not retain its delegate. Keep it alive across the
        // event loop even when an optimized build ends the local's lifetime early.
        withExtendedLifetime(delegate) { app.run() }
    }
}
