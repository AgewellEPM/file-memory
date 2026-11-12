import Foundation

// Per-case regression harness for Backend.resolveBrainLocation — the rule that
// decides whether List.app runs the brain bundled in Contents/Resources/brain
// (release / installed from DMG) or the development checkout (<repo>/bar/List.app).
//
// Same convention as BackendProcessOutputTests.swift (docs/APPLICATIONS.md):
// compile with the unit under test and run the executable —
//   swiftc -o /tmp/brainpath bar/Backend.swift bar/BackendProcessOutput.swift \
//       bar/tests/BackendBrainPathTests.swift && /tmp/brainpath
// tests/test_release_macos_dmg.py does exactly that when swiftc is available.
@main
struct BackendBrainPathTests {
    static var failures = 0
    static var passes = 0

    static func check(_ name: String, _ condition: Bool, _ detail: @autoclosure () -> String = "") {
        if condition {
            passes += 1
            print("PASS \(name)")
        } else {
            failures += 1
            print("FAIL \(name) \(detail())")
        }
    }

    static func main() {
        let installedBundle = "/Applications/List.app"
        let installedResources = URL(fileURLWithPath: "/Applications/List.app/Contents/Resources", isDirectory: true)
        let bundledMarker = "/Applications/List.app/Contents/Resources/brain/file_memory.py"

        // 1. Installed app with a bundled brain → Contents/Resources/brain wins.
        var asked: [String] = []
        let bundled = Backend.resolveBrainLocation(bundlePath: installedBundle,
                                                   resourceURL: installedResources) { url in
            asked.append(url.path)
            return url.path == bundledMarker
        }
        check("bundled brain wins when Resources/brain/file_memory.py exists",
              bundled.directory.path == "/Applications/List.app/Contents/Resources/brain" && bundled.isBundled,
              "got \(bundled)")
        check("resolver probes exactly the brain entrypoint marker",
              asked == [bundledMarker], "probed \(asked)")
        check("bundled brain entrypoint is <brain>/file_memory.py",
              bundled.directory.appendingPathComponent(Backend.brainEntrypointName).path == bundledMarker)

        // 2. Installed app WITHOUT a bundled brain → legacy fallback (bundle/../..).
        //    This is the pre-fix defect made explicit: an unbundled app in
        //    /Applications resolves to "/" and would run a missing brain.
        let missing = Backend.resolveBrainLocation(bundlePath: installedBundle,
                                                   resourceURL: installedResources) { _ in false }
        check("no bundled brain falls back to <bundle>/../..",
              missing.directory.path == "/" && !missing.isBundled, "got \(missing)")

        // 3. Development checkout: <repo>/bar/List.app → <repo>, not bundled.
        let checkout = Backend.resolveBrainLocation(bundlePath: "/Users/dev/file_memory/bar/List.app",
                                                    resourceURL: URL(fileURLWithPath: "/Users/dev/file_memory/bar/List.app/Contents/Resources", isDirectory: true)) { _ in false }
        check("development checkout resolves to the repo root",
              checkout.directory.path == "/Users/dev/file_memory" && !checkout.isBundled, "got \(checkout)")

        // 4. A checkout that ALSO carries a bundled brain (LIST_BUNDLE_BRAIN=1 build
        //    left in place) prefers the bundle — release builds must never
        //    depend on the checkout being present.
        let both = Backend.resolveBrainLocation(bundlePath: "/Users/dev/file_memory/bar/List.app",
                                                resourceURL: URL(fileURLWithPath: "/Users/dev/file_memory/bar/List.app/Contents/Resources", isDirectory: true)) { _ in true }
        check("bundled brain is preferred even inside a checkout",
              both.directory.path == "/Users/dev/file_memory/bar/List.app/Contents/Resources/brain" && both.isBundled,
              "got \(both)")

        // 5. No resource URL at all (bare executable, no bundle) → fallback, no probe.
        var probed = false
        let bare = Backend.resolveBrainLocation(bundlePath: "/opt/list/bar/List", resourceURL: nil) { _ in
            probed = true
            return true
        }
        check("nil resourceURL never probes and falls back",
              !probed && bare.directory.path == "/opt/list" && !bare.isBundled, "got \(bare) probed=\(probed)")

        if failures == 0 {
            print("\(passes) brain-path resolution checks passed.")
            exit(0)
        }
        FileHandle.standardError.write(Data("\(failures) brain-path resolution case(s) FAILED\n".utf8))
        exit(1)
    }
}
