import AppKit

private struct IsolatedTesterResetResult: Decodable {
    let ok: Bool
    let abandoned_connections: Int
    let stopped_processes: Int
    let remaining_pids: [Int]
    let skipped_pids: [Int]
    let errors: [String]
    let automatic_skipped: Bool?
}

private struct IsolatedTesterMemoryStatus: Decodable {
    let ok: Bool
    let total_memory_bytes: Int64
    let abandoned_memory_bytes: Int64
    let reset_limit_bytes: Int64
    let fill_fraction: Double
    let reset_recommended: Bool
    let errors: [String]
}

/// Manual and automatic cleanup for abandoned tester connections. Live clients
/// and the separately owned AI workspace stay available.
final class IsolatedTesterResetController: NSObject {
    var onStatus: ((String, Bool) -> Void)?
    private let button = NSButton()
    private let meter = NSLevelIndicator()
    private let row = NSStackView()
    private var running = false
    private var checking = false
    private var timer: Timer?
    private var nextAutomaticReset = Date.distantPast

    override init() {
        super.init()
        button.title = "Reset IsolatedTester"
        button.image = NSImage(systemSymbolName: "arrow.counterclockwise",
                               accessibilityDescription: "Reset IsolatedTester")
        button.imagePosition = .imageLeading
        button.font = .systemFont(ofSize: 11.5, weight: .medium)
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
        button.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        meter.levelIndicatorStyle = .continuousCapacity
        meter.isEditable = false
        meter.minValue = 0
        meter.maxValue = 1
        meter.warningValue = 0.65
        meter.criticalValue = 0.90
        meter.fillColor = Neon.green
        meter.warningFillColor = Neon.orange
        meter.criticalFillColor = Neon.red
        meter.drawsTieredCapacityLevels = false
        meter.identifier = NSUserInterfaceItemIdentifier("isolated-tester-memory")
        meter.setAccessibilityLabel("Abandoned tester RAM; automatic reset at 1 GB")
        meter.translatesAutoresizingMaskIntoConstraints = false
        meter.widthAnchor.constraint(equalToConstant: 46).isActive = true
        meter.heightAnchor.constraint(equalToConstant: 9).isActive = true
        let label = NSTextField(labelWithString: "RAM · auto")
        label.font = .systemFont(ofSize: 8, weight: .medium)
        label.textColor = Neon.dim
        let memory = NSStackView(views: [label, meter])
        memory.orientation = .vertical
        memory.alignment = .centerX
        memory.spacing = 1
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 5
        row.edgeInsets = NSEdgeInsets(top: 1, left: 4, bottom: 1, right: 8)
        row.addArrangedSubview(button)
        row.addArrangedSubview(memory)
        Neon.card(row, radius: 8)
    }

    deinit { timer?.invalidate() }

    func makeButton() -> NSView {
        if timer == nil {
            timer = Timer.scheduledTimer(withTimeInterval: 15, repeats: true) { [weak self] _ in
                self?.refreshMemory()
            }
            DispatchQueue.main.async { [weak self] in self?.refreshMemory() }
        }
        return row
    }

    private func refreshMemory() {
        guard !running, !checking else { return }
        checking = true
        Backend.decode(["isolated-tester-status", "--json"], IsolatedTesterMemoryStatus.self,
                       key: "isolated-tester-memory") { [weak self] result, error in
            guard let self else { return }
            self.checking = false
            guard let result, result.ok else {
                self.meter.fillColor = Neon.dim
                self.meter.warningFillColor = Neon.dim
                self.meter.criticalFillColor = Neon.dim
                self.meter.toolTip = "Tester memory unavailable: \(error ?? result?.errors.first ?? "unknown")"
                return
            }
            self.meter.fillColor = Neon.green
            self.meter.warningFillColor = Neon.orange
            self.meter.criticalFillColor = Neon.red
            self.meter.doubleValue = min(1, max(0, result.fill_fraction))
            let text = "Abandoned tester RAM: \(self.bytes(result.abandoned_memory_bytes)) / \(self.bytes(result.reset_limit_bytes)). "
                + "Total tester RAM: \(self.bytes(result.total_memory_bytes)). Automatically clears abandoned connections at the limit; active work stays running."
            self.meter.toolTip = text
            self.row.toolTip = text
            if result.reset_recommended && Date() >= self.nextAutomaticReset {
                self.reset(automatic: true)
            }
        }
    }

    private func bytes(_ value: Int64) -> String {
        ByteCountFormatter.string(fromByteCount: value, countStyle: .memory)
    }

    @objc private func pressed() { reset(automatic: false) }

    private func reset(automatic: Bool) {
        guard !running else { return }
        running = true
        // Failed cleanup cannot turn a full meter into a tight retry loop.
        nextAutomaticReset = Date().addingTimeInterval(60)
        button.isEnabled = false
        button.title = "Resetting…"
        onStatus?("clearing abandoned IsolatedTester connections…", true)
        let args = ["reset-isolated-tester", "--json"] + (automatic ? ["--automatic"] : [])
        Backend.decode(args, IsolatedTesterResetResult.self) {
            [weak self] result, error in
            guard let self else { return }
            self.running = false
            self.button.isEnabled = true
            self.button.title = "Reset IsolatedTester"
            let message: String
            if let result {
                if result.automatic_skipped == true {
                    message = "IsolatedTester memory is below the automatic reset limit"
                } else if !result.ok {
                    message = "IsolatedTester: cleared \(result.stopped_processes) processes; \(result.remaining_pids.count) remain. "
                        + (result.errors.first ?? "Some process identities changed; run reset again.")
                } else if result.abandoned_connections == 0 {
                    message = "IsolatedTester is clean — no abandoned connections"
                } else {
                    message = "\(automatic ? "Automatic tester reset" : "IsolatedTester reset") ✓ cleared \(result.abandoned_connections) abandoned connections (\(result.stopped_processes) processes)"
                }
            } else {
                message = "IsolatedTester reset failed: \(error ?? "unknown error")"
            }
            self.button.toolTip = message
            self.onStatus?(message, false)
            self.refreshMemory()
        }
    }
}
