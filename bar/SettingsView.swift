import AppKit
import AVFoundation
import Darwin
import Foundation
import ServiceManagement

// MARK: - Settings (native preferences window)

final class SettingsViewController: NSViewController {
    private let providerStack = NSStackView()
    private let modelField = NSTextField()
    private let resultLabel = NSTextField(labelWithString: "")
    private let trackingStatusLabel = NSTextField(labelWithString: "Loading collector…")
    private let privacyPopup = NSPopUpButton()
    private let commandPopup = NSPopUpButton()
    private let screenPopup = NSPopUpButton()
    private let pauseButton = NSButton()
    private var currentDefault: String?
    private var trackingPaused = false

    override func loadView() {
        let trackingTitle = NSTextField(labelWithString: "Activity & Privacy")
        trackingTitle.font = .boldSystemFont(ofSize: 15)
        trackingStatusLabel.font = .systemFont(ofSize: 11)
        trackingStatusLabel.textColor = .secondaryLabelColor
        trackingStatusLabel.maximumNumberOfLines = 3

        privacyPopup.addItems(withTitles: ["Basic", "Balanced", "Deep"])
        commandPopup.addItems(withTitles: ["Commands Off", "Commands Redacted", "Commands Full"])
        screenPopup.addItems(withTitles: ["Screens Off", "Screens Manual", "Screens on Transitions"])
        for popup in [privacyPopup, commandPopup, screenPopup] {
            popup.target = self
            popup.action = #selector(saveActivitySettings)
        }
        let policyRow = NSStackView(views: [privacyPopup, commandPopup, screenPopup])
        policyRow.orientation = .horizontal
        policyRow.spacing = 8

        pauseButton.title = "Pause Tracking"
        pauseButton.target = self
        pauseButton.action = #selector(toggleTracking)
        pauseButton.bezelStyle = .rounded
        let shellButton = NSButton(title: "Install Terminal Tracking", target: self,
                                   action: #selector(installTerminalTracking))
        shellButton.bezelStyle = .rounded
        let permissionsButton = NSButton(title: "Open macOS Permissions", target: self,
                                         action: #selector(openTrackingPermissions))
        permissionsButton.bezelStyle = .rounded
        let trackingActions = NSStackView(views: [pauseButton, shellButton, permissionsButton])
        trackingActions.orientation = .horizontal
        trackingActions.spacing = 8

        let separator = NSBox()
        separator.boxType = .separator

        let title = NSTextField(labelWithString: "AI Models")
        title.font = .boldSystemFont(ofSize: 15)
        let subtitle = NSTextField(wrappingLabelWithString:
            "Every provider answers the same calls — capture, journal, chat, and the " +
            "menu bar all use whichever you pick. Local never leaves this Mac.")
        subtitle.font = .systemFont(ofSize: 11)
        subtitle.textColor = .secondaryLabelColor

        providerStack.orientation = .vertical
        providerStack.alignment = .leading
        providerStack.spacing = 6
        providerStack.translatesAutoresizingMaskIntoConstraints = false
        let scroll = NSScrollView()
        scroll.hasVerticalScroller = true
        scroll.drawsBackground = false
        scroll.documentView = providerStack
        scroll.translatesAutoresizingMaskIntoConstraints = false
        coupleWidthToViewport(providerStack, scroll)
        scroll.heightAnchor.constraint(equalToConstant: 300).isActive = true

        modelField.placeholderString = "optional model override (e.g. grok-4, qwen-vl-max)"
        let testButton = NSButton(title: "Test Default", target: self, action: #selector(testDefault))
        testButton.bezelStyle = .rounded
        let modelRow = NSStackView(views: [modelField, testButton])
        modelRow.orientation = .horizontal
        modelRow.spacing = 8
        modelField.setContentHuggingPriority(.defaultLow, for: .horizontal)

        resultLabel.font = .systemFont(ofSize: 11)
        resultLabel.textColor = .secondaryLabelColor
        resultLabel.lineBreakMode = .byTruncatingTail

        let root = NSStackView(views: [
            trackingTitle, trackingStatusLabel, policyRow, trackingActions,
            separator, title, subtitle, scroll, modelRow, resultLabel,
        ])
        root.orientation = .vertical
        root.alignment = .leading
        root.spacing = 10
        root.edgeInsets = NSEdgeInsets(top: 18, left: 20, bottom: 16, right: 20)
        root.translatesAutoresizingMaskIntoConstraints = false
        for sub in [trackingStatusLabel, policyRow, trackingActions, separator,
                    subtitle, scroll, modelRow] as [NSView] {
            sub.widthAnchor.constraint(equalTo: root.widthAnchor, constant: -40).isActive = true
        }

        let container = NSView()
        container.addSubview(root)
        NSLayoutConstraint.activate([
            root.topAnchor.constraint(equalTo: container.topAnchor),
            root.bottomAnchor.constraint(equalTo: container.bottomAnchor),
            root.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            root.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            container.widthAnchor.constraint(equalToConstant: 560),
        ])
        view = container
        reload()
        reloadActivity()
    }

    private func reloadActivity() {
        Backend.decode(["activity", "status", "--json"], FMActivityStatusResponse.self) {
            [weak self] response, error in
            guard let self else { return }
            guard let response else {
                self.trackingStatusLabel.stringValue = "Collector unavailable: \(error ?? "unknown error")"
                return
            }
            let today = response.today
            let missing = today.missing_permissions
                .map { $0.replacingOccurrences(of: "_", with: " ") }
            var status = "\(today.collector_message) · \(Int(today.coverage_percent))% coverage"
            if today.unknown_seconds > 0 { status += " · \(today.unknown_seconds / 60)m unknown" }
            if !missing.isEmpty { status += " · needs \(missing.joined(separator: ", "))" }
            self.trackingStatusLabel.stringValue = status
            self.trackingStatusLabel.textColor = today.collector_status == "healthy"
                ? .systemGreen : .systemOrange
            self.trackingPaused = response.settings.paused
            self.pauseButton.title = response.settings.paused ? "Resume Tracking" : "Pause Tracking"
            self.privacyPopup.selectItem(withTitle: response.settings.privacy_mode.capitalized)
            let commandTitle = "Commands " + response.settings.command_capture.capitalized
            self.commandPopup.selectItem(withTitle: commandTitle)
            let screenTitle: String
            switch response.settings.screen_capture {
            case "transitions": screenTitle = "Screens on Transitions"
            case "manual": screenTitle = "Screens Manual"
            default: screenTitle = "Screens Off"
            }
            self.screenPopup.selectItem(withTitle: screenTitle)
        }
    }

    @objc private func saveActivitySettings() {
        let privacy = privacyPopup.titleOfSelectedItem?.lowercased() ?? "balanced"
        let command = commandPopup.titleOfSelectedItem?
            .replacingOccurrences(of: "Commands ", with: "").lowercased() ?? "redacted"
        let screenRaw = screenPopup.titleOfSelectedItem ?? "Screens Off"
        let screen = screenRaw.contains("Transitions") ? "transitions"
            : (screenRaw.contains("Manual") ? "manual" : "off")
        Backend.runData(["activity", "settings", "--privacy-mode", privacy,
                         "--command-capture", command, "--screen-capture", screen]) {
            [weak self] _, error in
            self?.trackingStatusLabel.stringValue = error ?? "Activity privacy settings saved."
            DispatchQueue.main.asyncAfter(deadline: .now() + 1) { self?.reloadActivity() }
        }
    }

    @objc private func toggleTracking() {
        Backend.runData(["activity", trackingPaused ? "resume" : "pause"]) {
            [weak self] _, error in
            self?.trackingStatusLabel.stringValue = error ?? "Collector policy updated."
            DispatchQueue.main.asyncAfter(deadline: .now() + 1) { self?.reloadActivity() }
        }
    }

    @objc private func installTerminalTracking() {
        Backend.runData(["activity", "install-shell"]) { [weak self] _, error in
            self?.trackingStatusLabel.stringValue = error
                ?? "Terminal tracking installed. Open a new terminal tab."
        }
    }

    @objc private func openTrackingPermissions() {
        let alert = NSAlert()
        alert.messageText = "List collector permissions"
        alert.informativeText = "Choose the macOS privacy pane to open. List will immediately report the real grant state after the collector restarts."
        for title in ["Accessibility", "Input Monitoring", "Full Disk Access",
                      "Screen Recording", "Cancel"] {
            alert.addButton(withTitle: title)
        }
        let response = alert.runModal().rawValue - NSApplication.ModalResponse.alertFirstButtonReturn.rawValue
        let anchors = ["Privacy_Accessibility", "Privacy_ListenEvent",
                       "Privacy_AllFiles", "Privacy_ScreenCapture"]
        guard response >= 0, response < anchors.count,
              let url = URL(string:
                "x-apple.systempreferences:com.apple.preference.security?\(anchors[response])") else {
            return
        }
        NSWorkspace.shared.open(url)
    }

    private func reload() {
        Backend.decode(["models", "status", "--json"], FMModels.self) { [weak self] models, error in
            guard let self = self else { return }
            self.providerStack.arrangedSubviews.forEach { $0.removeFromSuperview() }
            guard let models = models else {
                self.resultLabel.stringValue = "could not load providers: \(error ?? "")"
                return
            }
            self.currentDefault = models.default
            if let model = models.default_model { self.modelField.stringValue = model }
            for provider in models.providers {
                let dot = NSTextField(labelWithString: provider.ready ? "●" : "○")
                dot.textColor = provider.ready ? .systemGreen : .tertiaryLabelColor
                let name = NSTextField(labelWithString: provider.name)
                name.font = .boldSystemFont(ofSize: 12)
                let detail = NSTextField(labelWithString:
                    provider.detail + (provider.vision ? "" : "  (no vision)"))
                detail.font = .systemFont(ofSize: 11)
                detail.textColor = .secondaryLabelColor
                detail.lineBreakMode = .byTruncatingTail
                let use = NSButton(
                    title: provider.name == models.default ? "Default ✓" : "Use",
                    target: self, action: #selector(self.usePicked(_:))
                )
                use.bezelStyle = .rounded
                use.controlSize = .small
                use.isEnabled = provider.ready && provider.name != models.default
                use.identifier = NSUserInterfaceItemIdentifier(provider.name)
                let row = NSStackView(views: [dot, name, detail, NSView(), use])
                row.orientation = .horizontal
                row.spacing = 8
                self.providerStack.addArrangedSubview(row)
                row.widthAnchor.constraint(equalTo: self.providerStack.widthAnchor).isActive = true
            }
        }
    }

    @objc private func usePicked(_ sender: NSButton) {
        guard let name = sender.identifier?.rawValue else { return }
        var args = ["models", "use", name]
        let model = modelField.stringValue.trimmingCharacters(in: .whitespaces)
        if !model.isEmpty { args.append(model) }
        resultLabel.stringValue = "setting default…"
        Backend.runData(args) { [weak self] data, error in
            self?.resultLabel.stringValue = error
                ?? data.flatMap { String(data: $0, encoding: .utf8) }?
                    .split(separator: "\n").first.map(String.init)
                ?? "saved"
            self?.reload()
        }
    }

    @objc private func testDefault() {
        resultLabel.stringValue = "testing…"
        Backend.runData(["models", "test"]) { [weak self] data, error in
            self?.resultLabel.stringValue = error?.split(separator: "\n").last.map(String.init)
                ?? data.flatMap { String(data: $0, encoding: .utf8) }?
                    .split(separator: "\n").last.map(String.init)
                ?? "no response"
        }
    }
}
