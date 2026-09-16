import AppKit
import ApplicationServices
import CoreGraphics
import CoreServices
import Foundation
import ScreenCaptureKit

private let collectorVersion = "1"
private let sourceName = "list-native"
private let sampleInterval: TimeInterval = 5
private let listAppGroup = "group.com.agewellepm.list"
private let authorizedFolderBookmarksKey = "list.store.authorized-folders.v1"

private func iso8601(_ date: Date = Date()) -> String {
    let formatter = ISO8601DateFormatter()
    formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
    return formatter.string(from: date)
}

private struct ActivityMachineIdentity {
    let id: String
    let name: String
    let platform: String

    static func load(from url: URL) -> ActivityMachineIdentity {
        if let data = try? Data(contentsOf: url),
           let raw = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
           let id = raw["machine_id"] as? String, !id.isEmpty {
            return ActivityMachineIdentity(
                id: id,
                name: (raw["machine_name"] as? String) ?? ProcessInfo.processInfo.hostName,
                platform: (raw["platform"] as? String) ?? "macos"
            )
        }
        let host = ProcessInfo.processInfo.hostName.replacingOccurrences(
            of: ".local", with: "", options: [.anchored, .backwards]
        )
        let identity = ActivityMachineIdentity(
            id: "macos-\(UUID().uuidString.lowercased())",
            name: host.isEmpty ? "This Mac" : host,
            platform: "macos"
        )
        let object: [String: String] = [
            "machine_id": identity.id,
            "machine_name": identity.name,
            "platform": identity.platform,
        ]
        try? FileManager.default.createDirectory(
            at: url.deletingLastPathComponent(), withIntermediateDirectories: true
        )
        if let data = try? JSONSerialization.data(withJSONObject: object, options: [.sortedKeys]) {
            try? data.write(to: url, options: [.atomic])
        }
        return identity
    }
}

private struct ActivityPolicy {
    var enabled = true
    var paused = false
    var privacyMode = "balanced"
    var screenCapture = "off"
    var watchExternalVolumes = true
    var watchRoots = ["~/Desktop", "~/Documents", "~/Downloads"]
    var excludedApps = ["com.1password.1password", "com.apple.keychainaccess"]
    var excludedPathFragments = [
        "/.Trash/", "/Library/Keychains/", "/.file_memory/", "/.git/",
        "/.build/", "/build/", "/DerivedData/", "/node_modules/",
        "/__pycache__/", "/.venv/", "/dist/", ".app/Contents/",
    ]

    static func load(from url: URL) -> ActivityPolicy {
        var result = ActivityPolicy()
        guard let data = try? Data(contentsOf: url),
              let root = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
              let activity = root["activity"] as? [String: Any] else { return result }
        result.enabled = activity["enabled"] as? Bool ?? result.enabled
        result.paused = activity["paused"] as? Bool ?? result.paused
        result.privacyMode = activity["privacy_mode"] as? String ?? result.privacyMode
        result.screenCapture = activity["screen_capture"] as? String ?? result.screenCapture
        result.watchExternalVolumes = activity["watch_external_volumes"] as? Bool
            ?? result.watchExternalVolumes
        result.watchRoots = activity["watch_roots"] as? [String] ?? result.watchRoots
        result.excludedApps = activity["excluded_apps"] as? [String] ?? result.excludedApps
        let mandatoryExcludes = [
            "/.file_memory/", "/.git/", "/.build/", "/build/", "/DerivedData/",
            "/node_modules/", "/__pycache__/", "/.venv/", "/dist/",
            ".app/Contents/",
        ]
        let configured = activity["excluded_path_fragments"] as? [String]
            ?? result.excludedPathFragments
        result.excludedPathFragments = Array(Set(configured + mandatoryExcludes))
        return result
    }
}

private struct FrontmostSnapshot {
    let app: String?
    let bundleID: String?
    let pid: pid_t?
    let title: String?
    let document: String?
}

private final class FileEventMonitor {
    private weak var collector: ActivityCollector?
    private var stream: FSEventStreamRef?
    private let queue = DispatchQueue(label: "com.list.activity.fsevents", qos: .utility)

    init(collector: ActivityCollector) {
        self.collector = collector
    }

    @discardableResult
    func restart(paths: [String]) -> Bool {
        stop()
        let existing = Array(Set(paths)).filter {
            var isDirectory: ObjCBool = false
            return FileManager.default.fileExists(atPath: $0, isDirectory: &isDirectory)
                && isDirectory.boolValue
        }
        guard !existing.isEmpty else { return false }
        var context = FSEventStreamContext(
            version: 0,
            info: Unmanaged.passUnretained(self).toOpaque(),
            retain: nil,
            release: nil,
            copyDescription: nil
        )
        let callback: FSEventStreamCallback = { _, info, count, eventPaths, flags, ids in
            guard let info else { return }
            let monitor = Unmanaged<FileEventMonitor>.fromOpaque(info).takeUnretainedValue()
            let paths = unsafeBitCast(eventPaths, to: NSArray.self) as? [String] ?? []
            for index in 0..<min(Int(count), paths.count) {
                monitor.collector?.fileChanged(
                    path: paths[index], flags: UInt32(flags[index]), eventID: UInt64(ids[index])
                )
            }
        }
        let createFlags = FSEventStreamCreateFlags(
            kFSEventStreamCreateFlagUseCFTypes
                | kFSEventStreamCreateFlagFileEvents
                | kFSEventStreamCreateFlagWatchRoot
        )
        stream = FSEventStreamCreate(
            kCFAllocatorDefault, callback, &context, existing as CFArray,
            FSEventStreamEventId(kFSEventStreamEventIdSinceNow), 1.0, createFlags
        )
        guard let stream else { return false }
        FSEventStreamSetDispatchQueue(stream, queue)
        return FSEventStreamStart(stream)
    }

    func stop() {
        guard let stream else { return }
        FSEventStreamStop(stream)
        FSEventStreamInvalidate(stream)
        FSEventStreamRelease(stream)
        self.stream = nil
    }

    deinit { stop() }
}

final class ActivityCollector {
    private let fileManager = FileManager.default
    private let instanceID = UUID().uuidString
    private let startedAt = Date()
    private let baseURL: URL
    private let activityURL: URL
    private let spoolURL: URL
    private let heartbeatURL: URL
    private let configURL: URL
    private let machine: ActivityMachineIdentity
    private var policy: ActivityPolicy
    private var timer: Timer?
    private var inputMonitor: Any?
    private var scopedFolderURLs: [URL] = []
    private var fileMonitors: [FileEventMonitor] = []
    private let fileMonitorLock = NSLock()
    private var droppedEvents = 0
    private var lastInputEvent = Date.distantPast
    private var lastContextSignature = ""
    private var recentFileEvents: [String: Date] = [:]
    private var watchRootStates: [String: String] = [:]
    private var lastPolicyLoad = Date.distantPast
    private let writeQueue = DispatchQueue(label: "com.list.activity.writer", qos: .utility)
    private let monitorControlQueue = DispatchQueue(
        label: "com.list.activity.monitor-control", qos: .utility
    )

    init() {
        let explicit = ProcessInfo.processInfo.environment["FILE_MEMORY_BASE_DIR"]
        let appStoreBuild = (Bundle.main.object(
            forInfoDictionaryKey: "LISTAppStoreBuild"
        ) as? Bool) == true
        let groupedBase = FileManager.default.containerURL(
            forSecurityApplicationGroupIdentifier: listAppGroup
        )?.appendingPathComponent("Library/Application Support/List", isDirectory: true)
        let basePath = explicit?.isEmpty == false
            ? explicit!
            : (appStoreBuild ? groupedBase?.path : nil)
                ?? NSString(string: "~/.file_memory").expandingTildeInPath
        baseURL = URL(fileURLWithPath: basePath, isDirectory: true)
        activityURL = baseURL.appendingPathComponent("activity", isDirectory: true)
        spoolURL = activityURL.appendingPathComponent("activity-events.jsonl")
        heartbeatURL = activityURL.appendingPathComponent("collector-heartbeat.json")
        configURL = baseURL.appendingPathComponent("config.json")
        machine = ActivityMachineIdentity.load(
            from: activityURL.appendingPathComponent("machine-identity.json")
        )
        policy = ActivityPolicy.load(from: configURL)
    }

    func start() {
        NSApplication.shared.setActivationPolicy(.prohibited)
        try? fileManager.createDirectory(at: activityURL, withIntermediateDirectories: true)
        activateStoreFolderGrants()
        requestNeededPermissions()
        installWorkspaceObservers()
        installInputMonitor()
        appendEvent(type: "collector_started", payload: [
            "collector_version": collectorVersion,
            "sample_interval": sampleInterval,
        ])
        sample()
        // Some protected or disconnected roots can block while FSEvents opens
        // them. File monitoring must never delay heartbeats or app/input time.
        restartFileMonitor()
        timer = Timer.scheduledTimer(withTimeInterval: sampleInterval, repeats: true) {
            [weak self] _ in self?.sample()
        }
        RunLoop.main.run()
    }

    private func activateStoreFolderGrants() {
        guard (Bundle.main.object(forInfoDictionaryKey: "LISTAppStoreBuild") as? Bool) == true,
              let defaults = UserDefaults(suiteName: listAppGroup) else { return }
        policy.watchExternalVolumes = false
        policy.watchRoots = []
        let bookmarks = defaults.array(forKey: authorizedFolderBookmarksKey) as? [Data] ?? []
        for bookmark in bookmarks {
            var stale = false
            guard let url = try? URL(
                resolvingBookmarkData: bookmark,
                options: [.withSecurityScope],
                relativeTo: nil,
                bookmarkDataIsStale: &stale
            ), url.startAccessingSecurityScopedResource() else { continue }
            scopedFolderURLs.append(url)
            policy.watchRoots.append(url.path)
        }
    }

    private func requestNeededPermissions() {
        guard policy.enabled, policy.privacyMode != "basic" else { return }
        let options = [kAXTrustedCheckOptionPrompt.takeUnretainedValue() as String: true]
            as CFDictionary
        _ = AXIsProcessTrustedWithOptions(options)
        if #available(macOS 10.15, *), !CGPreflightListenEventAccess() {
            _ = CGRequestListenEventAccess()
        }
        if policy.privacyMode == "deep", policy.screenCapture == "transitions",
           #available(macOS 10.15, *), !CGPreflightScreenCaptureAccess() {
            _ = CGRequestScreenCaptureAccess()
        }
    }

    private func installWorkspaceObservers() {
        let center = NSWorkspace.shared.notificationCenter
        center.addObserver(forName: NSWorkspace.didActivateApplicationNotification,
                           object: nil, queue: .main) { [weak self] note in
            guard let self else { return }
            let app = note.userInfo?[NSWorkspace.applicationUserInfoKey]
                as? NSRunningApplication
            self.captureContext(type: "app_activated", explicitApp: app)
            self.captureTransitionScreenIfAllowed()
        }
        center.addObserver(forName: NSWorkspace.willSleepNotification,
                           object: nil, queue: .main) { [weak self] _ in
            self?.appendEvent(type: "system_sleep")
        }
        center.addObserver(forName: NSWorkspace.didWakeNotification,
                           object: nil, queue: .main) { [weak self] _ in
            self?.appendEvent(type: "system_wake")
            self?.sample()
        }
        center.addObserver(forName: NSWorkspace.sessionDidResignActiveNotification,
                           object: nil, queue: .main) { [weak self] _ in
            self?.appendEvent(type: "session_inactive")
        }
        center.addObserver(forName: NSWorkspace.sessionDidBecomeActiveNotification,
                           object: nil, queue: .main) { [weak self] _ in
            self?.appendEvent(type: "session_active")
            self?.sample()
        }
        center.addObserver(forName: NSWorkspace.didMountNotification,
                           object: nil, queue: .main) { [weak self] note in
            self?.recordVolume(note, type: "volume_mounted")
            self?.restartFileMonitor()
        }
        center.addObserver(forName: NSWorkspace.didUnmountNotification,
                           object: nil, queue: .main) { [weak self] note in
            self?.recordVolume(note, type: "volume_unmounted")
            self?.restartFileMonitor()
        }
    }

    private func installInputMonitor() {
        inputMonitor = NSEvent.addGlobalMonitorForEvents(
            matching: [.leftMouseDown, .rightMouseDown, .otherMouseDown, .keyDown, .scrollWheel]
        ) { [weak self] event in
            guard let self, self.policy.enabled, !self.policy.paused else { return }
            // Preserve interaction bursts without logging keys, coordinates,
            // characters, or UI contents.
            guard Date().timeIntervalSince(self.lastInputEvent) >= 1 else { return }
            self.lastInputEvent = Date()
            let kind: String
            switch event.type {
            case .keyDown: kind = "keyboard"
            case .scrollWheel: kind = "scroll"
            default: kind = "click"
            }
            self.captureContext(type: "input", payload: ["input_type": kind])
        }
    }

    private func reloadPolicyIfNeeded() {
        guard Date().timeIntervalSince(lastPolicyLoad) >= 10 else { return }
        lastPolicyLoad = Date()
        let priorRoots = policy.watchRoots
        let priorExternal = policy.watchExternalVolumes
        policy = ActivityPolicy.load(from: configURL)
        if priorRoots != policy.watchRoots || priorExternal != policy.watchExternalVolumes {
            restartFileMonitor()
        }
    }

    private func sample() {
        reloadPolicyIfNeeded()
        let status = !policy.enabled ? "disabled" : (policy.paused ? "paused" : "running")
        writeHeartbeat(status: status)
        guard policy.enabled, !policy.paused else { return }
        captureContext(type: "snapshot")
    }

    private func frontmost(explicitApp: NSRunningApplication? = nil) -> FrontmostSnapshot {
        guard let running = explicitApp ?? NSWorkspace.shared.frontmostApplication else {
            return FrontmostSnapshot(app: nil, bundleID: nil, pid: nil,
                                     title: nil, document: nil)
        }
        let bundle = running.bundleIdentifier
        let excluded = bundle.map { policy.excludedApps.contains($0) } ?? false
        guard AXIsProcessTrusted(), !excluded, policy.privacyMode != "basic" else {
            return FrontmostSnapshot(app: running.localizedName, bundleID: bundle,
                                     pid: running.processIdentifier, title: nil, document: nil)
        }
        let appElement = AXUIElementCreateApplication(running.processIdentifier)
        var windowValue: CFTypeRef?
        let windowResult = AXUIElementCopyAttributeValue(
            appElement, kAXFocusedWindowAttribute as CFString, &windowValue
        )
        guard windowResult == .success, let windowValue else {
            return FrontmostSnapshot(app: running.localizedName, bundleID: bundle,
                                     pid: running.processIdentifier, title: nil, document: nil)
        }
        let window = unsafeBitCast(windowValue, to: AXUIElement.self)
        var titleValue: CFTypeRef?
        var documentValue: CFTypeRef?
        AXUIElementCopyAttributeValue(window, kAXTitleAttribute as CFString, &titleValue)
        AXUIElementCopyAttributeValue(window, kAXDocumentAttribute as CFString, &documentValue)
        let title = titleValue as? String
        var document = documentValue as? String
        if let raw = document, raw.hasPrefix("file://"), let url = URL(string: raw) {
            document = url.path
        }
        if let path = document,
           policy.excludedPathFragments.contains(where: { path.contains($0) }) {
            document = nil
        }
        return FrontmostSnapshot(app: running.localizedName, bundleID: bundle,
                                 pid: running.processIdentifier, title: title,
                                 document: document)
    }

    private func idleSeconds() -> Double {
        guard let anyInput = CGEventType(rawValue: UInt32.max) else { return 0 }
        return CGEventSource.secondsSinceLastEventType(
            .combinedSessionState, eventType: anyInput
        )
    }

    private func captureContext(type: String, explicitApp: NSRunningApplication? = nil,
                                payload: [String: Any] = [:]) {
        let snapshot = frontmost(explicitApp: explicitApp)
        let signature = [snapshot.bundleID, snapshot.title, snapshot.document]
            .map { $0 ?? "" }.joined(separator: "|")
        var details = payload
        details["context_changed"] = signature != lastContextSignature
        lastContextSignature = signature
        appendEvent(type: type, app: snapshot.app, bundleID: snapshot.bundleID,
                    pid: snapshot.pid, title: snapshot.title, document: snapshot.document,
                    idle: idleSeconds(), payload: details)
    }

    private func permissions() -> [String: Any] {
        var screen = false
        var input = false
        if #available(macOS 10.15, *) {
            screen = CGPreflightScreenCaptureAccess()
            input = CGPreflightListenEventAccess()
        }
        return [
            "accessibility": AXIsProcessTrusted(),
            "input_monitoring": input,
            "screen_recording": screen,
        ]
    }

    private func writeHeartbeat(status: String) {
        fileMonitorLock.lock()
        let rootStates = watchRootStates
        fileMonitorLock.unlock()
        let object: [String: Any] = [
            "source": sourceName,
            "machine_id": machine.id,
            "machine_name": machine.name,
            "platform": machine.platform,
            "instance_id": instanceID,
            "collector_version": collectorVersion,
            "started_at": iso8601(startedAt),
            "observed_at": iso8601(),
            "monotonic_seconds": ProcessInfo.processInfo.systemUptime,
            "status": status,
            "permissions": permissions(),
            "details": ["sample_interval": sampleInterval,
                        "privacy_mode": policy.privacyMode,
                        "watch_roots": effectiveWatchRoots(),
                        "watch_root_status": rootStates],
            "dropped_events": droppedEvents,
        ]
        writeQueue.async { [heartbeatURL] in
            guard let data = try? JSONSerialization.data(withJSONObject: object) else { return }
            let temporary = heartbeatURL.appendingPathExtension("tmp")
            do {
                try data.write(to: temporary, options: .atomic)
                _ = try FileManager.default.replaceItemAt(heartbeatURL, withItemAt: temporary)
            } catch {
                try? data.write(to: heartbeatURL, options: .atomic)
            }
        }
    }

    private func appendEvent(type: String, app: String? = nil, bundleID: String? = nil,
                             pid: pid_t? = nil, title: String? = nil,
                             document: String? = nil, volume: String? = nil,
                             idle: Double? = nil, payload: [String: Any] = [:]) {
        var object: [String: Any] = [
            "event_uuid": UUID().uuidString,
            "source": sourceName,
            "machine_id": machine.id,
            "machine_name": machine.name,
            "platform": machine.platform,
            "instance_id": instanceID,
            "event_type": type,
            "occurred_at": iso8601(),
            "monotonic_seconds": ProcessInfo.processInfo.systemUptime,
            "confidence": AXIsProcessTrusted() ? 1.0 : 0.7,
            "payload": payload,
        ]
        if let app { object["app"] = app }
        if let bundleID { object["bundle_id"] = bundleID }
        if let pid { object["process_id"] = Int(pid) }
        if let title { object["window_title"] = title }
        if let document { object["doc_path"] = document }
        if let volume { object["volume_path"] = volume }
        if let idle, idle.isFinite { object["idle_seconds"] = idle }
        writeQueue.async { [weak self] in
            guard let self,
                  let data = try? JSONSerialization.data(withJSONObject: object),
                  var line = String(data: data, encoding: .utf8) else {
                self?.droppedEvents += 1
                return
            }
            line.append("\n")
            guard let encoded = line.data(using: .utf8) else { return }
            do {
                if !self.fileManager.fileExists(atPath: self.spoolURL.path) {
                    self.fileManager.createFile(atPath: self.spoolURL.path, contents: nil)
                }
                let handle = try FileHandle(forWritingTo: self.spoolURL)
                try handle.seekToEnd()
                try handle.write(contentsOf: encoded)
                try handle.close()
            } catch {
                self.droppedEvents += 1
            }
        }
    }

    private func effectiveWatchRoots() -> [String] {
        var roots = policy.watchRoots.map {
            NSString(string: $0).expandingTildeInPath
        }
        if policy.watchExternalVolumes,
           let volumes = fileManager.mountedVolumeURLs(
               includingResourceValuesForKeys: [.volumeIsInternalKey, .volumeIsLocalKey],
               options: [.skipHiddenVolumes]
           ) {
            for url in volumes {
                let values = try? url.resourceValues(forKeys: [.volumeIsInternalKey,
                                                                .volumeIsLocalKey])
                if values?.volumeIsInternal == false { roots.append(url.path) }
            }
        }
        return Array(Set(roots)).sorted()
    }

    private func restartFileMonitor() {
        let enabled = policy.enabled
        let roots = effectiveWatchRoots()
        monitorControlQueue.async { [weak self] in
            guard let self else { return }
            self.fileMonitorLock.lock()
            let prior = self.fileMonitors
            self.fileMonitors = []
            self.watchRootStates = Dictionary(
                uniqueKeysWithValues: roots.map { ($0, enabled ? "starting" : "paused") }
            )
            self.fileMonitorLock.unlock()
            prior.forEach { $0.stop() }
            guard enabled else { return }
            // One protected, offline, or slow volume must not prevent every
            // other project root from producing filesystem evidence.
            for root in roots.prefix(64) {
                DispatchQueue.global(qos: .utility).async { [weak self] in
                    guard let self else { return }
                    let monitor = FileEventMonitor(collector: self)
                    let started = monitor.restart(paths: [root])
                    self.fileMonitorLock.lock()
                    if started { self.fileMonitors.append(monitor) }
                    self.watchRootStates[root] = started ? "watching" : "unavailable"
                    self.fileMonitorLock.unlock()
                }
            }
        }
    }

    fileprivate func fileChanged(path: String, flags: UInt32, eventID: UInt64) {
        guard policy.enabled, !policy.paused,
              !policy.excludedPathFragments.contains(where: { path.contains($0) }) else { return }
        let now = Date()
        if let prior = recentFileEvents[path], now.timeIntervalSince(prior) < 2 { return }
        recentFileEvents[path] = now
        if recentFileEvents.count > 2_000 {
            recentFileEvents = recentFileEvents.filter { now.timeIntervalSince($0.value) < 60 }
        }
        appendEvent(type: "file_changed", document: path,
                    payload: ["flags": flags, "event_id": eventID])
    }

    private func recordVolume(_ notification: Notification, type: String) {
        let url = notification.userInfo?[NSWorkspace.volumeURLUserInfoKey] as? URL
        appendEvent(type: type, volume: url?.path,
                    payload: ["name": url?.lastPathComponent ?? "Unknown volume"])
    }

    private func captureTransitionScreenIfAllowed() {
        guard policy.screenCapture == "transitions", policy.privacyMode == "deep",
              CGPreflightScreenCaptureAccess() else { return }
        let context = frontmost()
        if let bundle = context.bundleID, policy.excludedApps.contains(bundle) { return }
        guard #available(macOS 14.0, *) else { return }
        Task { [weak self] in
            guard let self else { return }
            do {
                let content = try await SCShareableContent.excludingDesktopWindows(
                    false, onScreenWindowsOnly: true
                )
                guard let display = content.displays.first else { return }
                let filter = SCContentFilter(display: display, excludingWindows: [])
                let configuration = SCStreamConfiguration()
                configuration.width = display.width
                configuration.height = display.height
                configuration.showsCursor = false
                let image = try await SCScreenshotManager.captureImage(
                    contentFilter: filter, configuration: configuration
                )
                let captures = self.activityURL.appendingPathComponent(
                    "screens", isDirectory: true
                )
                try self.fileManager.createDirectory(
                    at: captures, withIntermediateDirectories: true
                )
                let file = captures.appendingPathComponent(
                    "transition-\(UUID().uuidString).png"
                )
                let bitmap = NSBitmapImageRep(cgImage: image)
                guard let data = bitmap.representation(using: .png, properties: [:]) else {
                    return
                }
                try data.write(to: file, options: .atomic)
                self.appendEvent(type: "screen_capture", app: context.app,
                                 bundleID: context.bundleID, pid: context.pid,
                                 title: context.title, document: file.path,
                                 payload: ["trigger": "app_transition",
                                           "api": "ScreenCaptureKit"])
            } catch {
                self.droppedEvents += 1
            }
        }
    }
}

@main
struct ListActivityCollectorMain {
    static func main() {
        ActivityCollector().start()
    }
}
