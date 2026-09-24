import AppKit
import AVFoundation
import Darwin
import Foundation
import ServiceManagement

extension MainViewController {
    @objc func quickCapture() {
        // Interactive screen selection → lands in a watched folder, agent captures it.
        let dest = NSHomeDirectory() + "/Desktop"
        let task = Process()
        task.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
        task.arguments = ["-i", "\(dest)/fm-capture.png"]
        try? task.run()
        setStatus("screenshot → Desktop; the agent will remember it", busy: false)
    }

    @objc func quickNote() {
        // Open the first-class Notes surface in compose mode. Notes are real,
        // editable objects with semantic search — not chat entries.
        showMode(.notes)
        notesPane.beginNewNote()
    }

    @objc func quickAsk() {
        showMode(.chat)
        view.window?.makeFirstResponder(composer)
    }

    func highlightSidebar() {
        for (buttonMode, button) in modeButtons {
            let selected = buttonMode == mode
            // Remove any previous gradient before re-applying.
            button.layer?.sublayers?.filter { $0 is CAGradientLayer }.forEach { $0.removeFromSuperlayer() }
            if selected {
                // Filled blue gradient pill (List's selected state).
                let gradient = CAGradientLayer()
                gradient.frame = button.bounds
                gradient.cornerRadius = 7
                gradient.colors = [
                    NSColor(srgbRed: 0.12, green: 0.24, blue: 0.46, alpha: 1).cgColor,
                    NSColor(srgbRed: 0.16, green: 0.34, blue: 0.62, alpha: 1).cgColor,
                ]
                gradient.startPoint = CGPoint(x: 0, y: 0.5)
                gradient.endPoint = CGPoint(x: 1, y: 0.5)
                gradient.autoresizingMask = [.layerWidthSizable, .layerHeightSizable]
                button.layer?.insertSublayer(gradient, at: 0)
                button.layer?.borderWidth = 1
                button.layer?.borderColor = Neon.cyan.withAlphaComponent(0.65).cgColor
            } else {
                button.layer?.backgroundColor = NSColor.clear.cgColor
                button.layer?.borderWidth = 0
            }
            button.contentTintColor = selected
                ? NSColor(srgbRed: 0.55, green: 0.75, blue: 1.0, alpha: 1) : Neon.dim
            let color = selected
                ? NSColor(srgbRed: 0.82, green: 0.90, blue: 1.0, alpha: 1) : Neon.text
            button.attributedTitle = NSAttributedString(
                string: button.title,
                attributes: [.foregroundColor: color,
                             .font: NSFont.systemFont(ofSize: 13, weight: selected ? .semibold : .medium)])
        }
        for (buttonMode, button) in topModeButtons {
            let selected = buttonMode == mode
            button.layer?.backgroundColor = selected ? Neon.cyan.cgColor : NSColor.clear.cgColor
            button.layer?.borderWidth = selected ? 1 : 0
            button.layer?.borderColor = selected
                ? Neon.cyan.blended(withFraction: 0.18, of: .white)?.cgColor : NSColor.clear.cgColor
            button.attributedTitle = NSAttributedString(
                string: button.title,
                attributes: [
                    .foregroundColor: selected ? NSColor.white : Neon.text,
                    .font: NSFont.systemFont(ofSize: 13,
                                             weight: selected ? .semibold : .medium),
                ])
        }
    }

    @objc func sidebarModePicked(_ sender: NSButton) {
        guard let id = sender.identifier?.rawValue.split(separator: ":").last,
              let raw = Int(id), let target = Mode(rawValue: raw) else { return }
        showMode(target)
    }

    @objc private func sidebarRecents() {
        searchField.stringValue = ""
        activeScope = "All Memory"
        refreshScopeChips()
        showMode(.files)
        runSearch()
    }

    @objc private func sidebarQueryPicked(_ sender: NSButton) {
        guard let id = sender.identifier?.rawValue else { return }
        searchField.stringValue = String(id.dropFirst("query:".count))
        showMode(.files)
        runSearch()
    }

    @objc private func sidebarFavoritePicked(_ sender: NSButton) {
        guard let id = sender.identifier?.rawValue else { return }
        searchField.stringValue = String(id.dropFirst("fav:".count))
        showMode(.files)
        runSearch()
    }

    private func brandMark() -> NSView {
        let outer = NSView()
        outer.translatesAutoresizingMaskIntoConstraints = false
        outer.wantsLayer = true
        outer.layer?.cornerRadius = 7
        outer.layer?.borderWidth = 2
        outer.layer?.borderColor = Neon.cyan.cgColor
        outer.widthAnchor.constraint(equalToConstant: 24).isActive = true
        outer.heightAnchor.constraint(equalToConstant: 24).isActive = true

        let inner = NSView()
        inner.translatesAutoresizingMaskIntoConstraints = false
        inner.wantsLayer = true
        inner.layer?.cornerRadius = 4
        inner.layer?.borderWidth = 1.5
        inner.layer?.borderColor = Neon.cyan.withAlphaComponent(0.75).cgColor
        outer.addSubview(inner)
        NSLayoutConstraint.activate([
            inner.widthAnchor.constraint(equalToConstant: 11),
            inner.heightAnchor.constraint(equalToConstant: 11),
            inner.centerXAnchor.constraint(equalTo: outer.centerXAnchor),
            inner.centerYAnchor.constraint(equalTo: outer.centerYAnchor),
        ])
        return outer
    }

    private func topNavButton(_ title: String, mode target: Mode) -> NSButton {
        let button = NSButton(title: title, target: self, action: #selector(topModePicked(_:)))
        button.identifier = NSUserInterfaceItemIdentifier("top-mode:\(target.rawValue)")
        button.isBordered = false
        button.font = .systemFont(ofSize: 13, weight: .medium)
        button.wantsLayer = true
        button.layer?.cornerRadius = 7
        button.contentTintColor = Neon.text
        button.translatesAutoresizingMaskIntoConstraints = false
        button.heightAnchor.constraint(equalToConstant: 32).isActive = true
        button.widthAnchor.constraint(greaterThanOrEqualToConstant: 58).isActive = true
        topModeButtons[target] = button
        return button
    }

    private func headerIconButton(_ symbol: String, description: String,
                                  action: Selector) -> NSButton {
        let button = NSButton()
        button.image = NSImage(systemSymbolName: symbol, accessibilityDescription: description)
        button.toolTip = description
        button.target = self
        button.action = action
        button.isBordered = false
        button.contentTintColor = Neon.text
        button.wantsLayer = true
        button.layer?.cornerRadius = 18
        button.layer?.borderWidth = 1
        button.layer?.borderColor = Neon.border.cgColor
        button.layer?.backgroundColor = NSColor.clear.cgColor
        button.translatesAutoresizingMaskIntoConstraints = false
        button.widthAnchor.constraint(equalToConstant: 36).isActive = true
        button.heightAnchor.constraint(equalToConstant: 36).isActive = true
        return button
    }

    func buildAppHeader() -> NSView {
        let wordmark = NSTextField(labelWithString: "LIST")
        wordmark.font = .systemFont(ofSize: 20, weight: .bold)
        wordmark.textColor = NSColor(srgbRed: 0.68, green: 0.80, blue: 1.0, alpha: 1)
        let brand = NSStackView(views: [brandMark(), wordmark])
        brand.orientation = .horizontal
        brand.alignment = .centerY
        brand.spacing = 10

        let days = topNavButton("Days", mode: .days)
        let chat = topNavButton("Chat", mode: .chat)
        let search = NSButton(title: "Search  ›", target: self, action: #selector(topSearchPicked))
        search.isBordered = false
        search.font = .systemFont(ofSize: 13, weight: .medium)
        search.contentTintColor = Neon.text

        let cleanUp = DesktopCleanupController.shared.makeButton()
        DesktopCleanupController.shared.onStatus = { [weak self] text, busy in
            self?.setStatus(text, busy: busy)
        }
        let takeOver = AutopilotController.shared.makeButton()
        AutopilotController.shared.onStatus = { [weak self] text, busy in
            self?.setStatus(text, busy: busy)
        }

        searchField.wantsLayer = true
        searchField.layer?.cornerRadius = 9
        searchField.layer?.borderWidth = 1
        searchField.layer?.borderColor = Neon.border.cgColor
        searchField.backgroundColor = Neon.panel
        searchField.textColor = Neon.text

        journalFetchButton.title = "Fetch Journal"
        journalFetchButton.image = NSImage(systemSymbolName: "arrow.clockwise",
                                           accessibilityDescription: "Fetch Journal")
        journalFetchButton.imagePosition = .imageLeading
        journalFetchButton.bezelStyle = .rounded
        journalFetchButton.controlSize = .regular
        journalFetchButton.target = self
        journalFetchButton.action = #selector(fetchJournalNow)
        journalFetchButton.toolTip = "Import today's terminal work and rebuild the journal once. No AI model is loaded."
        journalFetchButton.contentTintColor = Neon.cyan
        journalFetchButton.translatesAutoresizingMaskIntoConstraints = false
        journalFetchButton.heightAnchor.constraint(equalToConstant: 30).isActive = true

        journalFetchLabel.font = .systemFont(ofSize: 9, weight: .medium)
        journalFetchLabel.textColor = Neon.dim
        journalFetchLabel.alignment = .center
        let journalFetchControl = NSStackView(views: [journalFetchButton, journalFetchLabel])
        journalFetchControl.orientation = .vertical
        journalFetchControl.alignment = .centerX
        journalFetchControl.spacing = 1

        let health = headerIconButton("bolt.fill", description: "System status",
                                      action: #selector(runDoctor))
        health.contentTintColor = Neon.cyan
        gearButton.isBordered = false
        gearButton.bezelStyle = .regularSquare
        gearButton.wantsLayer = true
        gearButton.layer?.cornerRadius = 18
        gearButton.layer?.borderWidth = 1
        gearButton.layer?.borderColor = Neon.border.cgColor
        gearButton.layer?.backgroundColor = Neon.panel.cgColor
        gearButton.translatesAutoresizingMaskIntoConstraints = false
        gearButton.widthAnchor.constraint(equalToConstant: 36).isActive = true
        gearButton.heightAnchor.constraint(equalToConstant: 36).isActive = true
        gearButton.contentTintColor = Neon.text

        let row = NSStackView(views: [brand, days, chat, search, cleanUp, takeOver, NSView(),
                                      journalFetchControl, searchField, gearButton, health])
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 12
        row.translatesAutoresizingMaskIntoConstraints = false

        let header = NSView()
        header.wantsLayer = true
        header.layer?.backgroundColor = Neon.header.cgColor
        header.translatesAutoresizingMaskIntoConstraints = false
        header.heightAnchor.constraint(equalToConstant: 68).isActive = true
        header.addSubview(row)
        let separator = NSView()
        separator.wantsLayer = true
        separator.layer?.backgroundColor = Neon.border.cgColor
        separator.translatesAutoresizingMaskIntoConstraints = false
        header.addSubview(separator)
        NSLayoutConstraint.activate([
            row.leadingAnchor.constraint(equalTo: header.leadingAnchor, constant: 30),
            row.trailingAnchor.constraint(equalTo: header.trailingAnchor, constant: -18),
            row.bottomAnchor.constraint(equalTo: header.bottomAnchor, constant: -10),
            separator.leadingAnchor.constraint(equalTo: header.leadingAnchor, constant: 12),
            separator.trailingAnchor.constraint(equalTo: header.trailingAnchor, constant: -12),
            separator.bottomAnchor.constraint(equalTo: header.bottomAnchor),
            separator.heightAnchor.constraint(equalToConstant: 1),
        ])
        return header
    }

    @objc private func topModePicked(_ sender: NSButton) {
        guard let id = sender.identifier?.rawValue.split(separator: ":").last,
              let raw = Int(id), let target = Mode(rawValue: raw) else { return }
        showMode(target)
    }

    @objc private func topSearchPicked() {
        showMode(.files)
        view.window?.makeFirstResponder(searchField)
    }

    @objc private func fetchJournalNow() {
        guard !journalFetchInProgress else { return }
        journalFetchInProgress = true
        journalFetchButton.isEnabled = false
        journalFetchButton.title = "Fetching…"
        journalFetchLabel.stringValue = "Terminal history"
        setStatus("ingesting pending journal events…", busy: true)

        Backend.runData(["activity", "ingest"], key: "manual-journal-ingest") {
            [weak self] _, ingestError in
            guard let self else { return }
            guard ingestError == nil else {
                self.finishJournalFetch(error: ingestError)
                return
            }
            self.setStatus("fetching today's terminal work…", busy: true)
            Backend.runData(
                ["activity", "terminal-scan", "--days", "1", "--no-summarize"],
                key: "manual-journal-terminal"
            ) { [weak self] _, terminalError in
                guard let self else { return }
                guard terminalError == nil else {
                    self.finishJournalFetch(error: terminalError)
                    return
                }
                self.journalFetchLabel.stringValue = "Writing journal"
                self.setStatus("writing today's journal without AI…", busy: true)
                Backend.runData(["journal", "--no-ai"], key: "manual-journal-write") {
                    [weak self] _, journalError in
                    guard let self else { return }
                    guard journalError == nil else {
                        self.finishJournalFetch(error: journalError)
                        return
                    }
                    // Final step: the model-authored day narrative, through
                    // the user's chosen provider (`models use …`). The
                    // returned payload IS today's fresh digest — store and
                    // repaint it so the summary visibly changes.
                    self.journalFetchLabel.stringValue = "AI day summary"
                    self.setStatus("writing the day summary with your chosen model…",
                                   busy: true)
                    let fmt = DateFormatter(); fmt.dateFormat = "yyyy-MM-dd"
                    let todayISO = fmt.string(from: Date())
                    Backend.runData(["day-summary", "--date", todayISO, "--ai", "--json"],
                                    key: "manual-journal-ai") { [weak self] data, aiError in
                        guard let self else { return }
                        // Fetch Journal only writes TODAY's data, so only
                        // today (and yesterday, for the midnight boundary)
                        // get refreshed. Past days' digests and summaries
                        // stay exactly as saved — never re-fetched, never
                        // rewritten. Constant past-day regeneration is what
                        // made Days unusable in the first place.
                        DayDigestStore.shared.invalidate(todayISO)
                        if let yesterday = Calendar.current.date(byAdding: .day, value: -1,
                                                                 to: Date()) {
                            DayDigestStore.shared.invalidate(fmt.string(from: yesterday))
                        }
                        if let data = data,
                           (try? JSONDecoder().decode(FMDayDigest.self, from: data)) != nil {
                            DayDigestStore.shared.store(data, for: todayISO)
                        }
                        self.finishJournalFetch(error: aiError)
                        self.refreshLiveStatusCard()
                        self.reloadDays(filter: "")
                    }
                }
            }
        }
    }

    private func finishJournalFetch(error: String?) {
        journalFetchInProgress = false
        journalFetchButton.isEnabled = true
        journalFetchButton.title = "Fetch Journal"
        if let error {
            journalFetchLabel.stringValue = "Fetch failed"
            setStatus("journal fetch failed — \(error.prefix(80))", busy: false)
            return
        }
        let formatter = DateFormatter()
        formatter.dateFormat = "h:mm a"
        journalFetchLabel.stringValue = "Updated \(formatter.string(from: Date()))"
        setStatus("journal fetched manually", busy: false)
    }

    func buildToolbar() -> NSView {
        for (button, symbol) in [(backButton, "chevron.left"), (forwardButton, "chevron.right")] {
            button.image = NSImage(systemSymbolName: symbol, accessibilityDescription: nil)
            button.bezelStyle = .texturedRounded
            button.target = self
            button.contentTintColor = Neon.dim
        }
        backButton.action = #selector(goBack)
        forwardButton.action = #selector(goForward)

        titleLabel.font = .boldSystemFont(ofSize: 15)
        titleLabel.textColor = Neon.text

        // Page-level navigation lives below the persistent product header.
        toolbarButtons = []
        let row = NSStackView(views: [backButton, forwardButton, titleLabel, NSView()])
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 12
        return row
    }

    private func captionedTool(symbol: String, caption: String, action: Selector) -> NSStackView {
        let button = NSButton()
        button.image = NSImage(systemSymbolName: symbol, accessibilityDescription: caption)
        button.bezelStyle = .texturedRounded
        button.toolTip = caption
        button.target = self
        button.action = action
        button.contentTintColor = Neon.dim
        let label = NSTextField(labelWithString: caption)
        label.font = .systemFont(ofSize: 9)
        label.textColor = Neon.dim
        let stack = NSStackView(views: [button, label])
        stack.orientation = .vertical
        stack.alignment = .centerX
        stack.spacing = 1
        return stack
    }

    func buildScopeRow() -> NSStackView {
        let label = NSTextField(labelWithString: "Search:")
        label.font = .systemFont(ofSize: 11)
        label.textColor = Neon.dim
        var views: [NSView] = [label]
        for scope in ["All Memory", "Selected Day", "Today", "This Week", "Images"] {
            let title = scope == "Selected Day" ? "Day" : scope
            let chip = NSButton(title: title, target: self, action: #selector(scopePicked(_:)))
            chip.bezelStyle = .recessed
            chip.setButtonType(.pushOnPushOff)
            chip.identifier = NSUserInterfaceItemIdentifier(scope)
            scopeButtons.append(chip)
            views.append(chip)
        }
        let save = NSButton(title: "Save", target: self, action: #selector(saveFavorite))
        save.bezelStyle = .rounded
        save.controlSize = .small
        views.append(NSView())
        views.append(save)
        let row = NSStackView(views: views)
        row.orientation = .horizontal
        row.spacing = 8
        refreshScopeChips()
        return row
    }

    func refreshScopeChips() {
        for chip in scopeButtons {
            let isActive = chip.identifier?.rawValue == activeScope
            chip.state = isActive ? .on : .off
            chip.contentTintColor = isActive ? Neon.pink : Neon.dim
        }
    }

    @objc private func scopePicked(_ sender: NSButton) {
        activeScope = sender.identifier?.rawValue ?? "All Memory"
        refreshScopeChips()
        runSearch()
    }

    @objc private func saveFavorite() {
        let query = searchField.stringValue.trimmingCharacters(in: .whitespaces)
        guard !query.isEmpty else { setStatus("type a search to save it", busy: false); return }
        var favorites = UserDefaults.standard.stringArray(forKey: "favorites") ?? []
        if !favorites.contains(query) {
            favorites.insert(query, at: 0)
            UserDefaults.standard.set(Array(favorites.prefix(6)), forKey: "favorites")
        }
        setStatus("saved to sidebar favorites", busy: false)
        Backend.decode(["stats", "--json"], FMStats.self) { [weak self] stats, _ in
            self?.rebuildSidebar(stats: stats)
        }
    }

    // Navigation history (Finder back/forward)
    func pushState(_ state: String) {
        guard !navigating else { return }
        if historyIndex < history.count - 1 {
            history.removeSubrange((historyIndex + 1)...)
        }
        history.append(state)
        historyIndex = history.count - 1
        updateNavButtons()
    }

    private func applyState(_ state: String) {
        navigating = true
        defer { navigating = false; updateNavButtons() }
        if state.hasPrefix("detail:") {
            showDetail(String(state.dropFirst("detail:".count)))
        } else if let raw = Int(state.dropFirst("mode:".count)),
                  let target = Mode(rawValue: raw) {
            showMode(target)
        }
    }

    private func updateNavButtons() {
        backButton.isEnabled = historyIndex > 0
        forwardButton.isEnabled = historyIndex < history.count - 1
        backButton.contentTintColor = backButton.isEnabled ? Neon.cyan : Neon.dim
        forwardButton.contentTintColor = forwardButton.isEnabled ? Neon.cyan : Neon.dim
    }

    @objc private func goBack() {
        guard historyIndex > 0 else { return }
        historyIndex -= 1
        applyState(history[historyIndex])
    }

    @objc private func goForward() {
        guard historyIndex < history.count - 1 else { return }
        historyIndex += 1
        applyState(history[historyIndex])
    }
}
