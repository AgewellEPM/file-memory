import Foundation
import Darwin

// MARK: - Python brain launcher
//
// Extracted verbatim from FileMemoryBar.swift so the brain's location can be
// resolved for an *installed* app. Historically `projectDir` was
// `Bundle.main.bundlePath/../..`, which only points at the checkout when
// List.app sits at `<repo>/bar/List.app`; an app dragged to /Applications from
// a DMG would silently run a missing brain. Release builds
// (`LIST_BUNDLE_BRAIN=1` in bar/build-filememory-bar.sh) copy the brain into
// `Contents/Resources/brain/` and this file prefers that copy.

enum Backend {
    private static let processLock = NSLock()
    private static var keyedProcesses: [String: Process] = [:]
    private static var runningProcesses: [Int32: Process] = [:]
    private static var shuttingDown = false

    // Unattended dashboard/recovery reads must not raise a removable-volume
    // consent dialog. Kernel denial also covers symlinks and Git worktree links.
    static let localSnapshotProfile = "(version 1) (allow default) (deny file-read* (subpath \"/Volumes\")) (deny file-read* (subpath \"/System/Volumes/Data/Volumes\"))"

    static func isLocalSnapshot(_ args: [String]) -> Bool {
        args.first == "stats" || (args.first == "recovery"
            && args.contains("automatic") && args.contains("app_timer"))
    }

    static func shutdown() {
        processLock.lock()
        shuttingDown = true
        let owned = Array(runningProcesses.values)
        keyedProcesses.removeAll()
        processLock.unlock()
        for process in owned where process.isRunning { process.terminate() }
        let deadline = Date().addingTimeInterval(0.3)
        while owned.contains(where: { $0.isRunning }) && Date() < deadline {
            Thread.sleep(forTimeInterval: 0.01)
        }
        for process in owned where process.isRunning { kill(process.processIdentifier, SIGKILL) }
    }

    /// A bundled brain is identified by `<Resources>/brain/file_memory.py`.
    static let bundledBrainDirectoryName = "brain"
    static let brainEntrypointName = "file_memory.py"

    /// Where the brain was found and whether it is the copy inside the app.
    struct BrainLocation: Equatable {
        /// Directory holding `file_memory.py` plus the repo-relative files the
        /// app opens through `projectDir` (`bar/assets/…`, `docs/PRIVACY.md`).
        let directory: URL
        /// True when `directory` is `Contents/Resources/brain` inside the app.
        let isBundled: Bool
    }

    /// Pure resolver — no Bundle or FileManager access — so the rule is
    /// testable without a running app (bar/tests/BackendBrainPathTests.swift):
    ///
    /// 1. `<resourceURL>/brain/file_memory.py` exists → the bundled brain
    ///    (release builds, apps installed from the DMG).
    /// 2. Otherwise → `<bundlePath>/../..`, the development checkout layout
    ///    (`<repo>/bar/List.app`). Unchanged legacy behaviour.
    static func resolveBrainLocation(bundlePath: String, resourceURL: URL?,
                                     fileExists: (URL) -> Bool) -> BrainLocation {
        if let resources = resourceURL {
            let brain = resources.appendingPathComponent(bundledBrainDirectoryName, isDirectory: true)
            if fileExists(brain.appendingPathComponent(brainEntrypointName, isDirectory: false)) {
                return BrainLocation(directory: brain, isBundled: true)
            }
        }
        let checkout = URL(fileURLWithPath: bundlePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
        return BrainLocation(directory: checkout, isBundled: false)
    }

    static var brainLocation: BrainLocation {
        resolveBrainLocation(bundlePath: Bundle.main.bundlePath,
                             resourceURL: Bundle.main.resourceURL,
                             fileExists: { FileManager.default.fileExists(atPath: $0.path) })
    }

    /// Directory that holds `file_memory.py`. Same name and type as before the
    /// extraction, so no call site changed.
    static var projectDir: URL { brainLocation.directory }

    static func cancel(_ key: String) {
        processLock.lock()
        let process = keyedProcesses.removeValue(forKey: key)
        processLock.unlock()
        if process?.isRunning == true { process?.terminate() }
    }

    static func runData(_ args: [String], key: String? = nil,
                        completion: @escaping (Data?, String?) -> Void) {
        DispatchQueue.global(qos: .userInitiated).async {
            let brain = brainLocation
            let process = Process()
            process.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
            process.arguments = [brain.directory.appendingPathComponent(brainEntrypointName).path] + args
            if isLocalSnapshot(args) {
                process.executableURL = URL(fileURLWithPath: "/usr/bin/sandbox-exec")
                process.arguments = ["-p", localSnapshotProfile, "/usr/bin/python3"] + (process.arguments ?? [])
            }
            process.currentDirectoryURL = brain.directory
            if brain.isBundled {
                // The bundled brain lives inside a code-signed bundle. Python
                // writing `__pycache__/` next to its sources would alter sealed
                // resources and invalidate the signature (Gatekeeper then
                // refuses the app). Children the brain spawns inherit this.
                var environment = ProcessInfo.processInfo.environment
                environment["PYTHONDONTWRITEBYTECODE"] = "1"
                process.environment = environment
            }
            let out = Pipe(), err = Pipe()
            process.standardOutput = out
            process.standardError = err
            processLock.lock()
            guard !shuttingDown else {
                processLock.unlock()
                DispatchQueue.main.async { completion(nil, "LIST is closing.") }
                return
            }
            do {
                try process.run()
                runningProcesses[process.processIdentifier] = process
                processLock.unlock()
            } catch {
                processLock.unlock()
                DispatchQueue.main.async { completion(nil, error.localizedDescription) }
                return
            }
            if let key = key {
                processLock.lock()
                let previous = keyedProcesses.updateValue(process, forKey: key)
                processLock.unlock()
                if previous?.isRunning == true { previous?.terminate() }
            }
            let output = BackendProcessOutput.read(stdout: out.fileHandleForReading,
                                                   stderr: err.fileHandleForReading)
            let data = output.stdout
            let errData = output.stderr
            process.waitUntilExit()
            processLock.lock()
            runningProcesses.removeValue(forKey: process.processIdentifier)
            processLock.unlock()
            if let key = key {
                processLock.lock()
                if keyedProcesses[key] === process { keyedProcesses.removeValue(forKey: key) }
                processLock.unlock()
            }
            DispatchQueue.main.async {
                let diagnostic = String(data: errData, encoding: .utf8)?
                    .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                let errText = process.terminationStatus == 0 ? nil
                    : (diagnostic.isEmpty ? "Backend command exited with status \(process.terminationStatus)." : diagnostic)
                completion(data.isEmpty ? nil : data, errText)
            }
        }
    }

    static func decode<T: Decodable>(_ args: [String], _ type: T.Type, key: String? = nil,
                                     completion: @escaping (T?, String?) -> Void) {
        runData(args, key: key) { data, err in
            if err == nil, let data = data,
               let value = try? JSONDecoder().decode(type, from: data) {
                completion(value, nil)
                return
            }
            let raw = data.flatMap { String(data: $0, encoding: .utf8) } ?? "(no output)"
            completion(nil, err ?? "unparseable: \(raw.prefix(200))")
        }
    }
}
