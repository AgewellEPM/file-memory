import AppKit
import AVFoundation
import Darwin
import Foundation
import ServiceManagement

extension MainViewController {
    // MARK: chat mode (grounded + permission-mode actions)

    func buildChatView() {
        let transcriptScroll = NSTextView.scrollableTextView()
        transcript = transcriptScroll.documentView as! NSTextView
        transcript.isEditable = false
        transcript.textContainerInset = NSSize(width: 12, height: 12)
        transcript.drawsBackground = false
        transcript.backgroundColor = .clear
        transcript.textColor = Neon.text
        transcript.font = .systemFont(ofSize: 13)
        transcriptScroll.drawsBackground = false
        transcriptScroll.translatesAutoresizingMaskIntoConstraints = false
        // Floor only — the transcript stretches to fill whatever height the
        // pane has (a fixed height left dead space under the composer).
        transcriptScroll.heightAnchor.constraint(greaterThanOrEqualToConstant: 240).isActive = true
        transcriptScroll.setContentHuggingPriority(.init(rawValue: 1), for: .vertical)

        sessionPopup.target = self
        sessionPopup.action = #selector(sessionChanged)

        approveLabel.font = .boldSystemFont(ofSize: 12)
        approveLabel.textColor = Neon.pink
        let approveButton = NSButton(title: "Approve", target: self, action: #selector(approvePlan))
        approveButton.bezelStyle = .rounded
        approveButton.bezelColor = Neon.pink
        let cancelButton = NSButton(title: "Cancel", target: self, action: #selector(cancelPlan))
        cancelButton.bezelStyle = .rounded
        approveRow.setViews([approveLabel, NSView(), approveButton, cancelButton], in: .leading)
        approveRow.orientation = .horizontal
        approveRow.spacing = 8
        approveRow.isHidden = true

        composer.placeholderString = "Ask, or say: clean up my desktop…"
        composer.target = self
        composer.action = #selector(sendMessage)
        composer.setContentHuggingPriority(.defaultLow, for: .horizontal)
        Neon.glow(composer, Neon.pink, radius: 7, opacity: 0.35)

        sendButton.title = "Send"
        sendButton.bezelStyle = .rounded
        sendButton.bezelColor = Neon.pink
        sendButton.target = self
        sendButton.action = #selector(sendMessage)

        speechButton.image = NSImage(systemSymbolName: "speaker.wave.2.fill",
                                     accessibilityDescription: "Read latest answer aloud")
        speechButton.toolTip = "Read latest answer aloud; click again to stop"
        speechButton.isBordered = false
        speechButton.contentTintColor = Neon.cyan
        speechButton.target = self
        speechButton.action = #selector(toggleSpeech)
        speechButton.translatesAutoresizingMaskIntoConstraints = false
        speechButton.widthAnchor.constraint(equalToConstant: 34).isActive = true
        speechButton.heightAnchor.constraint(equalToConstant: 30).isActive = true
        speechSynthesizer.delegate = self

        let composerRow = NSStackView(views: [composer, speechButton, sendButton])
        composerRow.orientation = .horizontal
        composerRow.spacing = 6

        let column = NSStackView(views: [sessionPopup, transcriptScroll, approveRow, composerRow])
        column.orientation = .vertical
        column.alignment = .leading
        column.spacing = 6
        // .fill hands all vertical slack to the transcript (lowest hugging);
        // the composer stays pinned to the bottom of the pane.
        column.distribution = .fill
        for sub in [transcriptScroll, approveRow, composerRow] as [NSView] {
            coupleWidthToViewport(sub, column)
        }

        let railHeader = NSTextField(labelWithString: "FILES IN THIS CHAT")
        railHeader.font = .boldSystemFont(ofSize: 10)
        railHeader.textColor = Neon.purple
        railStack.orientation = .vertical
        railStack.alignment = .leading
        railStack.spacing = 4
        railStack.translatesAutoresizingMaskIntoConstraints = false
        let railScroll = NSScrollView()
        railScroll.hasVerticalScroller = true
        railScroll.drawsBackground = false
        railScroll.documentView = railStack
        railScroll.translatesAutoresizingMaskIntoConstraints = false
        coupleWidthToViewport(railStack, railScroll)

        let rail = NSStackView(views: [railHeader, railScroll])
        rail.orientation = .vertical
        rail.alignment = .leading
        rail.spacing = 6
        rail.distribution = .fill
        railScroll.setContentHuggingPriority(.init(rawValue: 1), for: .vertical)
        rail.translatesAutoresizingMaskIntoConstraints = false
        rail.widthAnchor.constraint(equalToConstant: 185).isActive = true
        coupleWidthToViewport(railScroll, rail)

        let split = NSStackView(views: [column, rail])
        split.orientation = .horizontal
        split.alignment = .top
        split.spacing = 10
        split.translatesAutoresizingMaskIntoConstraints = false
        // The transcript column must FILL the space the rail doesn't — without
        // this it collapsed to intrinsic width (the sliver in the screenshot).
        column.translatesAutoresizingMaskIntoConstraints = false
        column.widthAnchor.constraint(equalTo: split.widthAnchor, constant: -195).isActive = true
        // Both columns must also FILL the pane's height — split is top-aligned,
        // so without these the chat hugged the top and left dead space below.
        column.heightAnchor.constraint(equalTo: split.heightAnchor).isActive = true
        rail.heightAnchor.constraint(equalTo: split.heightAnchor).isActive = true
        chatView = split
        pinToContainer(split)
    }

    private func upsertRailCard(path: String, name: String, summary: String) {
        if railPaths.contains(path) { return }
        railPaths.insert(path, at: 0)
        let card = ResultRow(path: path, title: name, subtitle: summary,
                             exists: FileManager.default.fileExists(atPath: path), compact: false)
        card.onSelect = { [weak self] row in self?.showDetail(row.path) }
        railStack.insertArrangedSubview(card, at: 0)
    }

    private func conversationFiles() -> [URL] {
        guard let base = baseDir else { return [] }
        let dir = base.appendingPathComponent("conversations")
        let urls = (try? FileManager.default.contentsOfDirectory(
            at: dir, includingPropertiesForKeys: nil)) ?? []
        return urls.filter { $0.pathExtension == "md" }
            .sorted { $0.lastPathComponent > $1.lastPathComponent }
    }

    // The blank default entry. Opening List always starts here — a fresh,
    // Claude-style conversation — instead of auto-dumping the most recent day's
    // whole accumulated transcript into the window. Past days stay browsable in
    // the dropdown; picking one loads it on demand.
    private static let newConversationTitle = "New conversation"

    private func startNewConversation() {
        transcript.string = "Ask about your files and days — or give an order:\n" +
            "“clean up my desktop” shows a plan and asks permission first.\n"
        latestChatReply = ""
    }

    func reloadSessions(day: String? = nil) {
        sessionPopup.removeAllItems()
        // Always offer (and default to) a blank new conversation, then list past
        // days beneath it. Fresh each open; nothing carries over unless asked for.
        sessionPopup.addItem(withTitle: Self.newConversationTitle)
        for url in conversationFiles() {
            sessionPopup.addItem(withTitle: url.deletingPathExtension().lastPathComponent)
        }
        if let day = day, sessionPopup.itemTitles.contains(day) {
            sessionPopup.selectItem(withTitle: day)
            sessionChanged()
        } else if let day = day {
            sessionPopup.selectItem(at: 0)
            transcript.string = "No conversation was captured on \(day).\n\n" +
                "Ask a new question here; the answer will use the selected day as context.\n"
            latestChatReply = ""
        } else {
            sessionPopup.selectItem(at: 0)
            startNewConversation()
        }
    }

    @objc private func sessionChanged() {
        guard let title = sessionPopup.titleOfSelectedItem, let base = baseDir else { return }
        speechSynthesizer.stopSpeaking(at: .immediate)
        updateSpeechButton(speaking: false)
        if title == Self.newConversationTitle {
            startNewConversation()
            return
        }
        let url = base.appendingPathComponent("conversations/\(title).md")
        transcript.string = (try? String(contentsOf: url, encoding: .utf8)) ?? ""
        latestChatReply = latestMemoryReply(in: transcript.string)
        transcript.scrollToEndOfDocument(nil)
    }

    private func latestMemoryReply(in text: String) -> String {
        guard let marker = text.range(of: "**memory ", options: .backwards) else { return "" }
        let tail = text[marker.lowerBound...]
        guard let headerEnd = tail.range(of: ":**") else { return "" }
        var reply = String(tail[headerEnd.upperBound...])
        if let nextUser = reply.range(of: "\n\n**you ") {
            reply = String(reply[..<nextUser.lowerBound])
        }
        return reply.trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private func speechReadyText(_ raw: String) -> String {
        raw.replacingOccurrences(of: "\\[([^\\]]+)\\]\\([^)]+\\)", with: "$1",
                                 options: .regularExpression)
            .replacingOccurrences(of: "[#*_`>]+", with: "",
                                  options: .regularExpression)
            .replacingOccurrences(of: "---", with: " ")
            .replacingOccurrences(of: "\\s+", with: " ",
                                  options: .regularExpression)
            .trimmingCharacters(in: .whitespacesAndNewlines)
    }

    private func updateSpeechButton(speaking: Bool) {
        speechButton.image = NSImage(
            systemSymbolName: speaking ? "stop.fill" : "speaker.wave.2.fill",
            accessibilityDescription: speaking ? "Stop reading" : "Read latest answer aloud"
        )
        speechButton.contentTintColor = speaking ? Neon.red : Neon.cyan
    }

    @objc private func toggleSpeech() {
        if speechSynthesizer.isSpeaking {
            speechSynthesizer.stopSpeaking(at: .immediate)
            updateSpeechButton(speaking: false)
            setStatus("stopped reading", busy: false)
            return
        }
        let spoken = speechReadyText(latestChatReply)
        guard !spoken.isEmpty else {
            setStatus("no completed answer to read yet", busy: false)
            return
        }
        let utterance = AVSpeechUtterance(string: spoken)
        utterance.rate = AVSpeechUtteranceDefaultSpeechRate
        speechSynthesizer.speak(utterance)
        updateSpeechButton(speaking: true)
        setStatus("reading latest answer aloud…", busy: false)
    }

    func speechSynthesizer(_ synthesizer: AVSpeechSynthesizer,
                           didFinish utterance: AVSpeechUtterance) {
        updateSpeechButton(speaking: false)
        setStatus("finished reading", busy: false)
    }

    private func appendChat(_ text: String, color: NSColor = Neon.text) {
        transcript.textStorage?.append(attr(text, color))
        transcript.scrollToEndOfDocument(nil)
    }

    // Permission-mode: action intents produce a PLAN and wait for approval.
    private func actionTarget(in message: String) -> (path: String, label: String)? {
        let lower = message.lowercased()
        guard lower.range(of: "(clean|organi[sz]e|tidy|sort)", options: .regularExpression) != nil
        else { return nil }
        let home = NSHomeDirectory()
        if lower.contains("desktop") { return ("\(home)/Desktop", "Desktop") }
        if lower.contains("downloads") { return ("\(home)/Downloads", "Downloads") }
        if lower.contains("documents") { return ("\(home)/Documents", "Documents") }
        return nil
    }

    @objc private func sendMessage() {
        let message = composer.stringValue.trimmingCharacters(in: .whitespaces)
        guard !message.isEmpty else { return }
        if speechSynthesizer.isSpeaking {
            speechSynthesizer.stopSpeaking(at: .immediate)
            updateSpeechButton(speaking: false)
        }
        lastComposerText = message
        composer.stringValue = ""
        appendChat("you: ", color: Neon.pink)
        appendChat("\(message)\n")

        if let target = actionTarget(in: message) {
            requestPlan(for: target.path, label: target.label)
            return
        }

        composer.isEnabled = false
        sendButton.isEnabled = false
        appendChat("memory: searching saved activity, project folders, and files…\n\n",
                   color: Neon.dim)
        setStatus("thinking…", busy: true)
        let requestedDay = selectedDayISO
        var chatArgs = ["chat", "--json"]
        if let day = requestedDay, !day.isEmpty { chatArgs += ["--date", day] }
        chatArgs.append(message)
        Backend.decode(chatArgs, FMChatResponse.self) { [weak self] response, error in
            guard let self = self else { return }
            self.composer.isEnabled = true
            self.sendButton.isEnabled = true
            self.view.window?.makeFirstResponder(self.composer)
            // A calendar click is allowed while a response is in flight. Do
            // not append an answer grounded on the prior day to the newly
            // selected day's conversation surface.
            guard self.selectedDayISO == requestedDay else {
                self.setStatus("calendar day changed — previous answer discarded", busy: false)
                return
            }
            guard let response = response, let reply = response.reply else {
                let detail = response?.error ?? error ?? "unknown"
                self.appendChat("⚠ \(detail) — check ⚙ → Doctor, then retry.\n\n", color: Neon.pink)
                self.setStatus("model unavailable — ⚙ → Doctor", busy: false)
                return
            }
            self.latestChatReply = reply
            self.appendChat("memory: ", color: Neon.cyan)
            self.appendChat("\(reply)\n")
            if !response.grounded_on.isEmpty {
                let names = response.grounded_on.prefix(4).map { $0.name }.joined(separator: ", ")
                self.appendChat("  ⌁ grounded on: \(names)\n", color: Neon.purple)
                for source in response.grounded_on {
                    self.upsertRailCard(path: source.file_path, name: source.name,
                                        summary: source.summary)
                }
            }
            if !response.learned.isEmpty {
                self.appendChat("  ✦ learned: \(response.learned.joined(separator: " · "))\n",
                                color: Neon.purple)
            }
            self.appendChat("\n")
            self.setStatus("remembered", busy: false)
        }
    }

    private func requestPlan(for path: String, label: String) {
        setStatus("mapping strategy for \(label)…", busy: true)
        Backend.decode(["organize", "--path", path, "--plan", "--no-recursive"], FMPlan.self) { [weak self] plan, error in
            guard let self = self else { return }
            guard let plan = plan else {
                self.appendChat("⚠ couldn't plan: \(error ?? "unknown")\n\n", color: Neon.pink)
                self.setStatus("plan failed", busy: false)
                return
            }
            self.appendChat("memory: ", color: Neon.cyan)
            self.appendChat("Here's my strategy for \(label) — nothing moves until you approve.\n")
            let cats = plan.categories.sorted { $0.value > $1.value }
                .map { "\($0.key) (\($0.value))" }.joined(separator: ", ")
            self.appendChat("  ▸ \(plan.total) file(s) → folders: \(cats)\n", color: Neon.purple)
            self.appendChat("  ▸ creates: \(plan.creates_folders.joined(separator: ", "))\n",
                            color: Neon.purple)
            self.appendChat("  ▸ every move is remembered + Finder-tagged; nothing is deleted\n\n",
                            color: Neon.dim)
            self.pendingPlanPath = path
            self.approveLabel.stringValue = "PERMISSION: organize \(plan.total) file(s) in \(label)?"
            self.approveRow.isHidden = false
            self.setStatus("waiting for your approval", busy: false)
        }
    }

    @objc private func approvePlan() {
        guard let path = pendingPlanPath else { return }
        approveRow.isHidden = true
        pendingPlanPath = nil
        appendChat("you: ", color: Neon.pink)
        appendChat("approved ✓\n")
        setStatus("organizing — this can take a while…", busy: true)
        composer.isEnabled = false
        Backend.runData(["organize", "--path", path, "--no-ai", "--no-recursive"]) { [weak self] data, error in
            guard let self = self else { return }
            self.composer.isEnabled = true
            if let error = error {
                self.appendChat("⚠ organize failed: \(error.prefix(120))\n\n", color: Neon.pink)
                self.setStatus("organize failed", busy: false)
                return
            }
            let output = data.flatMap { String(data: $0, encoding: .utf8) } ?? ""
            let tail = output.split(separator: "\n").suffix(4).joined(separator: "\n  ")
            self.appendChat("memory: ", color: Neon.cyan)
            self.appendChat("done.\n  \(tail)\n\n")
            self.setStatus("organized · memories follow moved files", busy: false)
            self.lastResponse = nil
        }
    }

    @objc private func cancelPlan() {
        approveRow.isHidden = true
        pendingPlanPath = nil
        appendChat("you: ", color: Neon.pink)
        appendChat("cancelled — nothing touched.\n\n")
        setStatus("plan cancelled", busy: false)
    }
}
