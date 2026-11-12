import AppKit

/// One-press "Clean Up" for the Desktop, kept off the FileMemoryBar monolith.
///
/// Runs the existing `organize` backend against ~/Desktop with
/// `--no-ai --no-recursive`: filename heuristics only (nothing leaves the
/// machine), top-level files only, nothing deleted — files move into
/// Desktop/Organized/<Category> and every move is remembered + Finder-tagged
/// so memory follows the file.
final class DesktopCleanupController: NSObject {
    static let shared = DesktopCleanupController()

    /// Wired by the header to the main view's status line.
    var onStatus: ((String, Bool) -> Void)?

    private let button = NSButton()
    private var running = false

    private var desktopPath: String {
        FileManager.default.urls(for: .desktopDirectory, in: .userDomainMask).first?.path
            ?? NSHomeDirectory() + "/Desktop"
    }

    func makeButton() -> NSButton {
        button.title = "Clean Up"
        button.image = NSImage(systemSymbolName: "sparkles",
                               accessibilityDescription: "Clean up Desktop")
        button.imagePosition = .imageLeading
        button.bezelStyle = .rounded
        button.controlSize = .regular
        button.target = self
        button.action = #selector(pressed)
        button.toolTip = "Sort loose Desktop files into Desktop/Organized "
            + "by category. Heuristics only — nothing deleted, nothing sent "
            + "anywhere, every move is remembered."
        button.contentTintColor = Neon.cyan
        button.translatesAutoresizingMaskIntoConstraints = false
        button.heightAnchor.constraint(equalToConstant: 30).isActive = true
        return button
    }

    @objc private func pressed() {
        guard !running else { return }
        running = true
        button.isEnabled = false
        status("cleaning up desktop…", busy: true)
        let path = desktopPath
        // Plan first (deterministic, no writes) so the summary can say
        // exactly what moved; executing with --no-ai reproduces the plan.
        Backend.decode(["organize", "--path", path, "--plan", "--no-recursive"],
                       FMPlan.self, key: "desktop-cleanup") { [weak self] plan, error in
            guard let self = self else { return }
            guard let plan = plan else {
                self.finish("desktop clean-up failed: \((error ?? "unknown").prefix(80))")
                return
            }
            guard plan.total > 0 else {
                self.finish("desktop is already clean ✓")
                return
            }
            Backend.runData(["organize", "--path", path, "--no-ai", "--no-recursive"],
                            key: "desktop-cleanup") { [weak self] _, error in
                guard let self = self else { return }
                if let error = error {
                    self.finish("desktop clean-up failed: \(error.prefix(80))")
                    return
                }
                let cats = plan.categories.sorted { $0.value > $1.value }
                    .map { "\($0.key) \($0.value)" }
                    .joined(separator: " · ")
                self.finish("desktop clean ✓ \(plan.total) file(s) → Organized (\(cats))")
            }
        }
    }

    private func finish(_ text: String) {
        running = false
        button.isEnabled = true
        status(text, busy: false)
    }

    private func status(_ text: String, busy: Bool) {
        onStatus?(text, busy)
    }
}
