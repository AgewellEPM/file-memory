import AppKit

private struct IsolatedTesterResetResult: Decodable {
    let ok: Bool
    let abandoned_connections: Int
    let stopped_processes: Int
    let remaining_pids: [Int]
    let skipped_pids: [Int]
    let errors: [String]
}

/// The explicit cleanup action for abandoned tester connections. Live clients
/// and the separately owned AI workspace stay available.
final class IsolatedTesterResetController: NSObject {
    var onStatus: ((String, Bool) -> Void)?
    private let button = NSButton()
    private var running = false

    override init() {
        super.init()
        button.title = "Reset IsolatedTester"
        button.image = NSImage(systemSymbolName: "arrow.counterclockwise",
                               accessibilityDescription: "Reset IsolatedTester")
        button.imagePosition = .imageLeading
        button.font = .systemFont(ofSize: 12, weight: .medium)
        button.alignment = .left
        button.bezelStyle = .regularSquare
        button.isBordered = false
        button.contentTintColor = Neon.text
        button.target = self
        button.action = #selector(pressed)
        button.identifier = NSUserInterfaceItemIdentifier("reset-isolated-tester")
        button.toolTip = "Free memory by stopping abandoned IsolatedTester connections. Active connections and the AI workspace stay running."
        button.translatesAutoresizingMaskIntoConstraints = false
        button.heightAnchor.constraint(equalToConstant: 28).isActive = true
        Neon.card(button, radius: 8)
    }

    func makeButton() -> NSButton { button }

    @objc private func pressed() {
        guard !running else { return }
        running = true
        button.isEnabled = false
        button.title = "Resetting…"
        onStatus?("clearing abandoned IsolatedTester connections…", true)
        Backend.decode(["reset-isolated-tester", "--json"], IsolatedTesterResetResult.self) {
            [weak self] result, error in
            guard let self else { return }
            self.running = false
            self.button.isEnabled = true
            self.button.title = "Reset IsolatedTester"
            let message: String
            if let result {
                if !result.ok {
                    message = "IsolatedTester: cleared \(result.stopped_processes) processes; \(result.remaining_pids.count) remain. "
                        + (result.errors.first ?? "Some process identities changed; run reset again.")
                } else if result.abandoned_connections == 0 {
                    message = "IsolatedTester is clean — no abandoned connections"
                } else {
                    message = "IsolatedTester reset ✓ cleared \(result.abandoned_connections) abandoned connections (\(result.stopped_processes) processes)"
                }
            } else {
                message = "IsolatedTester reset failed: \(error ?? "unknown error")"
            }
            self.button.toolTip = message
            self.onStatus?(message, false)
        }
    }
}
