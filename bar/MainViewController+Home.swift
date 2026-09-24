import AppKit
import AVFoundation
import Darwin
import Foundation
import ServiceManagement

extension MainViewController {
    // MARK: Home dashboard

    func buildHomeView() {
        homeStack.orientation = .vertical
        homeStack.alignment = .leading
        homeStack.spacing = 12
        homeStack.translatesAutoresizingMaskIntoConstraints = false
        let scroll = NSScrollView()
        scroll.hasVerticalScroller = true
        scroll.drawsBackground = false
        scroll.documentView = homeStack
        coupleWidthToViewport(homeStack, scroll)
        homeView = scroll
        pinToContainer(scroll)
    }

    private func statCard(number: String, caption: String, color: NSColor) -> NSView {
        let num = NSTextField(labelWithString: number)
        num.font = .boldSystemFont(ofSize: 26)
        num.textColor = color
        let cap = NSTextField(labelWithString: caption)
        cap.font = .systemFont(ofSize: 10, weight: .medium)
        cap.textColor = Neon.dim
        let stack = NSStackView(views: [num, cap])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 4
        stack.edgeInsets = NSEdgeInsets(top: 16, left: 16, bottom: 14, right: 16)
        Neon.card(stack, radius: 12)   // flat subtle card, List style
        stack.widthAnchor.constraint(greaterThanOrEqualToConstant: 120).isActive = true
        return stack
    }

    func homeHeader(_ text: String) -> NSTextField {
        let label = NSTextField(labelWithString: text)
        label.font = .boldSystemFont(ofSize: 11)
        label.textColor = Neon.dim
        return label
    }

    // Pull the human prose out of a Day Capsule (theme/mission + narrative
    // paragraphs), skipping the markdown scaffolding.
    func extractSummary(_ raw: String) -> String {
        var parts: [String] = []
        for line in raw.components(separatedBy: "\n") {
            let t = line.trimmingCharacters(in: .whitespaces)
            if t.hasPrefix("**Theme:**") || t.hasPrefix("**Mission:**") {
                parts.append(t.replacingOccurrences(of: "**", with: ""))
            } else if !t.isEmpty && !t.hasPrefix("#") && !t.hasPrefix("-")
                        && !t.hasPrefix("![") && !t.hasPrefix("**")
                        && !t.hasPrefix("Captures:") && !t.hasPrefix("Commits:") {
                parts.append(t)
            }
            if parts.joined(separator: " ").count > 600 { break }
        }
        return parts.prefix(6).joined(separator: "\n\n")
    }

    // A List-style captured-item card: thumbnail + name + why + category tag.
    private func captureCard(_ entry: FMEntry) -> NSView {
        let thumb = NSImageView()
        thumb.translatesAutoresizingMaskIntoConstraints = false
        thumb.widthAnchor.constraint(equalToConstant: 46).isActive = true
        thumb.heightAnchor.constraint(equalToConstant: 46).isActive = true
        thumb.imageScaling = .scaleProportionallyUpOrDown
        thumb.wantsLayer = true
        thumb.layer?.cornerRadius = 6
        thumb.layer?.masksToBounds = true
        let ext = (entry.file_path as NSString).pathExtension.lowercased()
        let imageExts: Set<String> = ["png", "jpg", "jpeg", "gif", "heic", "webp", "tiff", "bmp"]
        let displayPath = entry.thumbnail_path ?? entry.file_path
        if ["png","jpg","jpeg","gif","heic","webp","tiff","bmp"].contains(ext),
           FileManager.default.fileExists(atPath: displayPath),
           let img = NSImage(contentsOfFile: displayPath) {
            thumb.image = img
        } else {
            thumb.image = NSWorkspace.shared.icon(forFile: entry.file_path)
        }

        let name = NSTextField(labelWithString: (entry.file_path as NSString).lastPathComponent)
        name.font = .systemFont(ofSize: 13, weight: .semibold)
        name.textColor = Neon.text
        name.lineBreakMode = .byTruncatingMiddle
        let why = NSTextField(labelWithString: "why: " + (entry.why ?? entry.summary ?? ""))
        why.font = .systemFont(ofSize: 11)
        why.textColor = Neon.dim
        why.lineBreakMode = .byTruncatingTail
        let project = (entry.linked_to?.isEmpty == false)
            ? entry.linked_to! : (entry.tags?.split(separator: ",").first.map(String.init) ?? "")
        let tag = NSTextField(labelWithString: project.isEmpty ? "" : "● " + project)
        tag.font = .systemFont(ofSize: 11)
        tag.textColor = Neon.cyan
        let text = NSStackView(views: [name, why, tag])
        text.orientation = .vertical
        text.alignment = .leading
        text.spacing = 2

        let row = NSStackView(views: [thumb, text])
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 12
        row.edgeInsets = NSEdgeInsets(top: 10, left: 12, bottom: 10, right: 12)

        let card = NSView()
        row.translatesAutoresizingMaskIntoConstraints = false
        card.addSubview(row)
        NSLayoutConstraint.activate([
            row.topAnchor.constraint(equalTo: card.topAnchor),
            row.bottomAnchor.constraint(equalTo: card.bottomAnchor),
            row.leadingAnchor.constraint(equalTo: card.leadingAnchor),
            row.trailingAnchor.constraint(equalTo: card.trailingAnchor),
        ])
        Neon.capturedCard(card, radius: 10)
        card.identifier = NSUserInterfaceItemIdentifier(entry.file_path)
        let click = NSClickGestureRecognizer(target: self, action: #selector(captureCardClicked(_:)))
        card.addGestureRecognizer(click)
        _ = imageExts
        return card
    }

    @objc func captureCardClicked(_ g: NSClickGestureRecognizer) {
        guard let path = g.view?.identifier?.rawValue else { return }
        showDetail(path)
    }

    func loadDashboard() {
        setStatus("loading dashboard…", busy: true)
        Backend.decode(["stats", "--json"], FMStats.self) { [weak self] stats, error in
            guard let self = self else { return }
            self.homeStack.arrangedSubviews.forEach { $0.removeFromSuperview() }
            guard let stats = stats else {
                self.setStatus("dashboard failed — \(error?.prefix(60) ?? "")", busy: false)
                return
            }
            // First-run teaching state: an empty catalog gets a welcome, not
            // a wall of zeros.
            if stats.entries == 0 {
                let title = NSTextField(labelWithString: "Your Mac is about to start remembering.")
                title.font = .boldSystemFont(ofSize: 18)
                title.textColor = Neon.cyan
                Neon.glow(title, Neon.cyan, radius: 8, opacity: 0.6)
                let body = NSTextField(wrappingLabelWithString:
                    "Nothing captured yet. Drop a file on your Desktop or Downloads and " +
                    "the agent describes it — locally — and remembers why it mattered.\n\n" +
                    "Then ask it anything in Chat, browse your day in Logs, or watch the " +
                    "memory graph fill in.")
                body.font = .systemFont(ofSize: 13)
                body.textColor = Neon.text
                let cta = NSTextField(labelWithString: "Tip: ⌘K searches from anywhere · ⌘1–5 switch views")
                cta.font = .systemFont(ofSize: 12)
                cta.textColor = Neon.dim
                for view in [title, body, cta] { self.homeStack.addArrangedSubview(view) }
                self.setStatus("ready — drop a file to begin", busy: false)
                self.rebuildSidebar(stats: stats)
                return
            }
            // Overview title.
            let heading = NSTextField(labelWithString: "Overview")
            heading.font = .boldSystemFont(ofSize: 26)
            heading.textColor = Neon.text
            self.homeStack.addArrangedSubview(heading)
            self.homeStack.setCustomSpacing(16, after: heading)

            // List stat-card row (flat cards, colored numbers).
            let activeSecs = stats.today_active_seconds ?? 0
            let activeLabel = activeSecs > 0
                ? "\(activeSecs / 3600)h \(String(format: "%02dm", (activeSecs % 3600) / 60))" : "—"
            let sessionSecs = stats.today_session_seconds ?? 0
            let sessionLabel = sessionSecs > 0
                ? "\(sessionSecs / 3600)h \(String(format: "%02dm", (sessionSecs % 3600) / 60))" : "—"
            let coverageLabel = stats.activity_coverage_percent
                .map { String(format: "%.0f%%", $0) } ?? "—"
            let cards = NSStackView(views: [
                self.statCard(number: "\(stats.today_captures)", caption: "ITEMS CAPTURED", color: Neon.cyan),
                self.statCard(number: activeLabel, caption: "ENGAGED", color: Neon.purple),
                self.statCard(number: sessionLabel, caption: "SESSION", color: Neon.green),
                self.statCard(number: coverageLabel, caption: "OBSERVED COVERAGE", color: Neon.orange),
                self.statCard(number: "\(stats.entries)", caption: "MEMORY ITEMS", color: Neon.cyan),
            ])
            cards.orientation = .horizontal
            cards.distribution = .fillEqually
            cards.spacing = 12
            self.homeStack.addArrangedSubview(cards)
            cards.leadingAnchor.constraint(equalTo: self.homeStack.leadingAnchor).isActive = true
            cards.trailingAnchor.constraint(equalTo: self.homeStack.trailingAnchor, constant: -8).isActive = true
            self.homeStack.setCustomSpacing(20, after: cards)

            // DAY SUMMARY — today's journal narrative in a card.
            if let base = self.baseDir {
                let today = ISO8601DateFormatter.string(from: Date(), timeZone: .current,
                    formatOptions: [.withFullDate, .withDashSeparatorInDate])
                let url = base.appendingPathComponent("journal/\(today).md")
                if let raw = try? String(contentsOf: url, encoding: .utf8) {
                    let summary = self.extractSummary(raw)
                    if !summary.isEmpty {
                        self.homeStack.addArrangedSubview(self.homeHeader("DAY SUMMARY"))
                        let body = NSTextField(wrappingLabelWithString: summary)
                        body.font = .systemFont(ofSize: 13)
                        body.textColor = Neon.text
                        let card = NSView()
                        body.translatesAutoresizingMaskIntoConstraints = false
                        card.addSubview(body)
                        NSLayoutConstraint.activate([
                            body.topAnchor.constraint(equalTo: card.topAnchor, constant: 14),
                            body.bottomAnchor.constraint(equalTo: card.bottomAnchor, constant: -14),
                            body.leadingAnchor.constraint(equalTo: card.leadingAnchor, constant: 16),
                            body.trailingAnchor.constraint(equalTo: card.trailingAnchor, constant: -16),
                        ])
                        Neon.card(card, radius: 12)
                        self.homeStack.addArrangedSubview(card)
                        card.leadingAnchor.constraint(equalTo: self.homeStack.leadingAnchor).isActive = true
                        card.trailingAnchor.constraint(equalTo: self.homeStack.trailingAnchor, constant: -8).isActive = true
                        self.homeStack.setCustomSpacing(20, after: card)
                    }
                }
            }

            // TOP TOPICS as chips inside a card.
            if !stats.topics.isEmpty {
                self.homeStack.addArrangedSubview(self.homeHeader("TOP TOPICS"))
                let flow = NSStackView()
                flow.orientation = .horizontal
                flow.spacing = 8
                flow.alignment = .centerY
                let chipColors = [Neon.cyan, Neon.purple, Neon.orange, Neon.green, Neon.red]
                for (i, topic) in stats.topics.prefix(6).enumerated() {
                    let name = topic.label.count > 26 ? String(topic.label.prefix(25)) + "…" : topic.label
                    let combined = NSMutableAttributedString(
                        string: "●  ", attributes: [.foregroundColor: chipColors[i % chipColors.count],
                                                    .font: NSFont.systemFont(ofSize: 12)])
                    combined.append(NSAttributedString(
                        string: name, attributes: [.foregroundColor: Neon.text,
                                                   .font: NSFont.systemFont(ofSize: 12)]))
                    let chip = NSTextField(labelWithString: "")
                    chip.attributedStringValue = combined
                    let wrap = NSView()
                    chip.translatesAutoresizingMaskIntoConstraints = false
                    wrap.addSubview(chip)
                    NSLayoutConstraint.activate([
                        chip.topAnchor.constraint(equalTo: wrap.topAnchor, constant: 6),
                        chip.bottomAnchor.constraint(equalTo: wrap.bottomAnchor, constant: -6),
                        chip.leadingAnchor.constraint(equalTo: wrap.leadingAnchor, constant: 10),
                        chip.trailingAnchor.constraint(equalTo: wrap.trailingAnchor, constant: -10),
                    ])
                    Neon.card(wrap, radius: 12)
                    flow.addArrangedSubview(wrap)
                }
                self.homeStack.addArrangedSubview(flow)
                self.homeStack.setCustomSpacing(20, after: flow)
            }

            // Recent captures preview (real files).
            self.homeStack.addArrangedSubview(self.homeHeader("RECENT CAPTURES"))
            Backend.decode(["search", "", "--json", "--limit", "6"], FMResponse.self) { [weak self] resp, _ in
                guard let self = self, let entries = resp?.entries else { return }
                for entry in entries.prefix(6) {
                    let card = self.captureCard(entry)
                    self.homeStack.addArrangedSubview(card)
                    card.leadingAnchor.constraint(equalTo: self.homeStack.leadingAnchor).isActive = true
                    card.trailingAnchor.constraint(equalTo: self.homeStack.trailingAnchor,
                                                   constant: -8).isActive = true
                }
            }
            self.setStatus("overview · \(stats.entries) memories · \(stats.nodes) graph nodes", busy: false)
            self.rebuildSidebar(stats: stats)
        }
    }
}
