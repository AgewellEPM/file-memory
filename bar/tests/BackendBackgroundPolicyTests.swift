import Foundation

@main
struct BackendBackgroundPolicyTests {
    static func main() throws {
        precondition(Backend.isLocalSnapshot(["stats", "--json"]))
        precondition(Backend.isLocalSnapshot(["recovery", "automatic", "--supervisor", "app_timer", "--json"]))
        precondition(!Backend.isLocalSnapshot(["recovery", "automatic", "--supervisor", "manual"]))
        precondition(!Backend.isLocalSnapshot(["videos", "list", "--json"]))
        precondition(!Backend.isLocalSnapshot(["reset-isolated-tester", "--json"]))

        // Prove kernel denial, including symlinks, using disposable local files.
        // No real removable volume, permission dialog or user data is accessed.
        let root = URL(fileURLWithPath: "/private/tmp", isDirectory: true)
            .appendingPathComponent("LIST-policy-" + UUID().uuidString, isDirectory: true)
        try FileManager.default.createDirectory(at: root, withIntermediateDirectories: true)
        defer { try? FileManager.default.removeItem(at: root) }
        let blocked = root.appendingPathComponent("external")
        try FileManager.default.createDirectory(at: blocked, withIntermediateDirectories: true)
        try Data("fixture".utf8).write(to: blocked.appendingPathComponent("item"))
        let linked = root.appendingPathComponent("link")
        try FileManager.default.createSymbolicLink(at: linked, withDestinationURL: blocked)
        let profile = Backend.localSnapshotProfile.replacingOccurrences(of: "/Volumes", with: blocked.path)
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/sandbox-exec")
        process.arguments = ["-p", profile, "/usr/bin/python3", "-c",
            "import pathlib; p=pathlib.Path(\"\(linked.appendingPathComponent("item").path)\");\ntry: p.read_text()\nexcept PermissionError: print('denied')\nelse: raise SystemExit('unexpected access')"]
        let output = Pipe(), errors = Pipe()
        process.standardOutput = output
        process.standardError = errors
        try process.run()
        let result = BackendProcessOutput.read(stdout: output.fileHandleForReading, stderr: errors.fileHandleForReading)
        process.waitUntilExit()
        guard process.terminationStatus == 0, String(decoding: result.stdout, as: UTF8.self) == "denied\n" else {
            throw NSError(domain: profile + "\n" + String(decoding: result.stderr, as: UTF8.self), code: 1)
        }
        print("Background policy checks passed, including live kernel denial through a symlink.")
    }
}
