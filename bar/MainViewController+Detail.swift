import AppKit
import AVFoundation
import Darwin
import Foundation
import ServiceManagement

extension MainViewController {
    // MARK: detail drill-down

    func showDetail(_ path: String) {
        if detailPath == nil { detailReturnMode = mode }
        detailPath = path
        latestExplanation = nil
        pushState("detail:\(path)")
        titleLabel.stringValue = (path as NSString).lastPathComponent
        scopeRow.isHidden = true
        for sub in contentContainer.subviews { sub.isHidden = true }
        detailView.isHidden = false
        setStatus("loading details…", busy: true)
        detailText.string = ""
        Backend.decode(["view", path, "--json"], FMViewResponse.self) { [weak self] response, error in
            guard let self = self else { return }
            guard let response = response else {
                let out = NSMutableAttributedString()
                out.append(self.attr("Couldn't load details\n\n", Neon.pink, size: 15, bold: true))
                out.append(self.attr("\(path)\n\n", Neon.dim, size: 11))
                out.append(self.attr(error ?? "unknown error", Neon.text, size: 12))
                self.detailText.textStorage?.setAttributedString(out)
                self.setStatus("details failed", busy: false)
                return
            }
            self.detailText.textStorage?.setAttributedString(self.renderDetail(response))
            self.setStatus("details · ← Back returns", busy: false)
        }
    }

    func showWhy(path: String) {
        if detailPath == nil { detailReturnMode = mode }
        detailPath = path
        pushState("detail:\(path)")
        titleLabel.stringValue = "Why · " + (path as NSString).lastPathComponent
        scopeRow.isHidden = true
        for sub in contentContainer.subviews { sub.isHidden = true }
        detailView.isHidden = false
        detailText.string = ""
        setStatus("following local evidence…", busy: true)
        Backend.decode(["explain", path, "--json"], FMExplainResponse.self) {
            [weak self] response, error in
            guard let self = self else { return }
            guard let response = response else {
                let out = NSMutableAttributedString()
                out.append(self.attr("Why is this here?\n\n", Neon.cyan, size: 18, bold: true))
                out.append(self.attr(error ?? "No local evidence was available.", Neon.orange))
                self.detailText.textStorage?.setAttributedString(out)
                self.setStatus("explanation unavailable", busy: false)
                return
            }
            self.latestExplanation = response
            self.detailText.textStorage?.setAttributedString(self.renderExplanation(response))
            self.setStatus("explained from \(response.evidence.count) local evidence source(s)", busy: false)
        }
    }

    func buildDetailView() {
        let back = NSButton(title: "← Back", target: self, action: #selector(detailBack))
        back.bezelStyle = .rounded
        back.contentTintColor = Neon.cyan
        let research = NSButton(
            title: "Ask AI About This", target: self, action: #selector(detailResearch)
        )
        research.bezelStyle = .rounded
        research.contentTintColor = Neon.cyan
        let why = NSButton(title: "Why Is This Here?", target: self,
                           action: #selector(detailExplain))
        why.bezelStyle = .rounded
        why.contentTintColor = Neon.purple
        let quickLook = NSButton(title: "Quick Look", target: self,
                                 action: #selector(detailQuickLook))
        quickLook.bezelStyle = .rounded
        quickLook.contentTintColor = Neon.text
        let open = NSButton(title: "Open", target: self, action: #selector(detailOpen))
        open.bezelStyle = .rounded
        open.bezelColor = Neon.pink
        let reveal = NSButton(title: "Reveal in Finder", target: self, action: #selector(detailReveal))
        reveal.bezelStyle = .rounded
        reveal.contentTintColor = Neon.purple
        let buttonRow = NSStackView(views: [back, why, research, NSView(), quickLook, open, reveal])
        buttonRow.orientation = .horizontal
        buttonRow.spacing = 8
        let openProject = NSButton(title: "Open Project", target: self,
                                   action: #selector(detailOpenProject))
        let showDay = NSButton(title: "Show Day", target: self,
                               action: #selector(detailShowDay))
        let related = NSButton(title: "Related Files", target: self,
                               action: #selector(detailRelatedFiles))
        for button in [openProject, showDay, related] {
            button.bezelStyle = .rounded
            button.contentTintColor = Neon.dim
        }
        let exploreLabel = NSTextField(labelWithString: "EXPLORE")
        exploreLabel.font = .systemFont(ofSize: 9, weight: .semibold)
        exploreLabel.textColor = Neon.dim
        let exploreRow = NSStackView(views: [exploreLabel, openProject, showDay, related, NSView()])
        exploreRow.orientation = .horizontal
        exploreRow.alignment = .centerY
        exploreRow.spacing = 8

        let scroll = NSTextView.scrollableTextView()
        detailText = scroll.documentView as! NSTextView
        detailText.isEditable = false
        detailText.textContainerInset = NSSize(width: 10, height: 10)
        detailText.backgroundColor = .clear
        detailText.textColor = Neon.text

        let promptGlyph = NSTextField(labelWithString: "›")
        promptGlyph.font = .monospacedSystemFont(ofSize: 20, weight: .bold)
        promptGlyph.textColor = Neon.cyan
        detailComposer.placeholderString = "Ask about this file, code, screenshot, or project…"
        detailComposer.font = .systemFont(ofSize: 12)
        detailComposer.textColor = Neon.text
        detailComposer.backgroundColor = Neon.panel.withAlphaComponent(0.35)
        detailComposer.focusRingType = .none
        detailComposer.bezelStyle = .roundedBezel
        detailComposer.target = self
        detailComposer.action = #selector(detailQuestionSubmitted)
        let ask = NSButton(title: "Ask", target: self, action: #selector(detailQuestionSubmitted))
        ask.bezelStyle = .rounded
        ask.contentTintColor = Neon.cyan
        let askRow = NSStackView(views: [promptGlyph, detailComposer, ask])
        askRow.orientation = .horizontal
        askRow.alignment = .centerY
        askRow.spacing = 7
        detailComposer.setContentHuggingPriority(.defaultLow, for: .horizontal)

        let column = NSStackView(views: [buttonRow, exploreRow, scroll, askRow])
        column.orientation = .vertical
        column.alignment = .leading
        column.spacing = 8
        coupleWidthToViewport(buttonRow, column)
        coupleWidthToViewport(exploreRow, column)
        coupleWidthToViewport(scroll, column)
        coupleWidthToViewport(askRow, column)
        detailView = column
        pinToContainer(column)
    }

    private func renderExplanation(_ response: FMExplainResponse) -> NSAttributedString {
        let out = NSMutableAttributedString()
        let name = (response.file_path as NSString).lastPathComponent
        out.append(attr("WHY IS THIS HERE?\n", Neon.purple, size: 11, bold: true))
        out.append(attr("\(name)\n", Neon.text, size: 22, bold: true))
        out.append(attr("\(response.file_path)\n\n", Neon.dim, size: 11))
        out.append(attr(response.explanation + "\n\n", Neon.text, size: 14))

        func field(_ label: String, _ value: String?) {
            guard let value = value, !value.isEmpty else { return }
            out.append(attr(label.uppercased() + "  ", Neon.cyan, size: 10, bold: true))
            out.append(attr(value + "\n", Neon.text, size: 12))
        }
        field("Project", response.project)
        field("Day", response.day)
        field("First seen", response.first_seen)
        field("Last seen", response.last_seen)
        field("Applications", response.apps.map(\.name).joined(separator: ", "))
        field("Topics", response.topics.joined(separator: ", "))
        field("People", response.people.joined(separator: ", "))

        out.append(attr("\nEVIDENCE\n", Neon.purple, size: 11, bold: true))
        if response.evidence.isEmpty {
            out.append(attr("No captured evidence yet. The file remains an ordinary Mac file.\n", Neon.dim))
        }
        for evidence in response.evidence {
            out.append(attr("●  \(evidence.label)\n", Neon.green, size: 12, bold: true))
            out.append(attr("    \(evidence.detail)\n", Neon.text, size: 11))
            let confidence = String(format: "%.0f%%", min(100, evidence.confidence * 20))
            out.append(attr("    \(evidence.source) · \(confidence) confidence", Neon.dim, size: 10))
            if let date = evidence.date { out.append(attr(" · \(date)", Neon.dim, size: 10)) }
            out.append(attr("\n\n", Neon.text))
        }

        if !response.related.isEmpty {
            out.append(attr("RELATED FILES\n", Neon.purple, size: 11, bold: true))
            for item in response.related {
                let line = NSMutableAttributedString(attributedString:
                    attr("↗  \(item.label)", Neon.cyan, size: 12, bold: true))
                if let range = line.string.range(of: item.label) {
                    line.addAttribute(.link, value: URL(fileURLWithPath: item.path),
                                      range: NSRange(range, in: line.string))
                }
                out.append(line)
                out.append(attr("  ·  \(item.relation)\n", Neon.dim, size: 10))
                out.append(attr("    \(item.path)\n", Neon.dim, size: 10))
            }
            out.append(attr("\n", Neon.text))
        }
        out.append(attr(
            "The evidence graph augments this file; it never changes where the original lives. " +
            "Ask a follow-up below to investigate its contents or project context.",
            Neon.dim, size: 11
        ))
        return out
    }

    private func renderDetail(_ response: FMViewResponse) -> NSAttributedString {
        let out = NSMutableAttributedString()
        let name = (response.file_path as NSString).lastPathComponent
        out.append(attr("\(name)\n", Neon.cyan, size: 18, bold: true))
        out.append(attr("\(response.file_path)\n\n", Neon.dim, size: 11))

        let ext = (response.file_path as NSString).pathExtension.lowercased()
        if ["png", "jpg", "jpeg", "gif", "heic", "webp", "tiff", "bmp"].contains(ext),
           let img = NSImage(contentsOfFile: response.file_path) {
            let attachment = NSTextAttachment()
            attachment.image = img
            let maxW: CGFloat = 500
            let ratio = min(1, maxW / max(img.size.width, 1))
            attachment.bounds = CGRect(x: 0, y: 0, width: img.size.width * ratio,
                                       height: img.size.height * ratio)
            out.append(NSAttributedString(attachment: attachment))
            out.append(attr("\n\n", Neon.text))
        }

        if let preview = response.preview {
            if preview.kind == "markdown", let text = preview.text, !text.isEmpty {
                out.append(attr("DOCUMENT PREVIEW\n", Neon.purple, size: 11, bold: true))
                out.append(researchMarkdown(text))
                if preview.truncated {
                    out.append(attr("\nPreview capped for speed — Open shows the complete document.\n", Neon.orange, size: 10))
                }
                out.append(attr("\n", Neon.text))
            } else if preview.kind == "source", let text = preview.text, !text.isEmpty {
                out.append(attr("SOURCE PREVIEW\n", Neon.purple, size: 11, bold: true))
                out.append(renderSourcePreview(text))
                if preview.truncated {
                    out.append(attr("\nPreview capped for speed — Open shows the complete source file.\n", Neon.orange, size: 10))
                }
                out.append(attr("\n", Neon.text))
            } else if preview.kind == "directory" {
                out.append(attr("FOLDER CONTENTS  ·  \(preview.children.count) shown\n", Neon.purple, size: 11, bold: true))
                for child in preview.children {
                    let icon = child.is_directory ? "📁" : "📄"
                    let line = NSMutableAttributedString(attributedString: attr(
                        "\(icon)  \(child.name)\n", child.is_directory ? Neon.cyan : Neon.text,
                        size: 11
                    ))
                    if let range = line.string.range(of: child.name) {
                        line.addAttribute(.link, value: URL(fileURLWithPath: child.file_path),
                                          range: NSRange(range, in: line.string))
                    }
                    out.append(line)
                }
                if preview.truncated {
                    out.append(attr("…more items are available in Finder.\n", Neon.dim, size: 10))
                }
                out.append(attr("\n", Neon.text))
            } else if preview.kind == "binary" {
                out.append(attr("Binary file · use Open or Reveal in Finder for its native preview.\n\n", Neon.dim, size: 11))
            }
        }

        if let latest = response.entries.first {
            out.append(attr("WHAT  ", Neon.pink, size: 11, bold: true))
            out.append(attr("\(latest.summary ?? "—")\n", Neon.text))
            if let why = latest.why, !why.isEmpty {
                out.append(attr("WHY   ", Neon.pink, size: 11, bold: true))
                out.append(attr("\(why)\n", Neon.text))
            }
            out.append(attr("WHEN  ", Neon.pink, size: 11, bold: true))
            out.append(attr("\(latest.saved_at ?? "—")\n", Neon.text))
            out.append(attr("PROJECT  ", Neon.pink, size: 11, bold: true))
            let project = (latest.linked_to?.isEmpty == false)
                ? latest.linked_to!
                : (latest.tags?.split(separator: ",").first.map(String.init) ?? "misc")
            out.append(attr(project, Neon.cyan))
            out.append(attr("   importance \(latest.importance ?? 3)", Neon.dim, size: 11))
            if let tags = latest.tags, !tags.isEmpty {
                out.append(attr("   tags: \(tags)", Neon.dim, size: 11))
            }
            out.append(attr("\n\n", Neon.text))
        } else if let inferred = response.inferred {
            out.append(attr("AUTO-READ — indexed, not yet remembered\n", Neon.purple, size: 11, bold: true))
            out.append(attr("WHAT  ", Neon.pink, size: 11, bold: true))
            out.append(attr("\(inferred.category) · \(inferred.kind)", Neon.text))
            if let size = inferred.size {
                let human = ByteCountFormatter.string(fromByteCount: Int64(size), countStyle: .file)
                out.append(attr("  ·  \(human)", Neon.dim, size: 11))
            }
            out.append(attr("\n", Neon.text))
            out.append(attr("WHERE ", Neon.pink, size: 11, bold: true))
            out.append(attr("\(inferred.location)\n", Neon.text))
            if let modified = inferred.modified {
                out.append(attr("WHEN  ", Neon.pink, size: 11, bold: true))
                out.append(attr("modified \(modified.replacingOccurrences(of: "T", with: " "))", Neon.text))
                if let created = inferred.created {
                    out.append(attr("  ·  created \(created.replacingOccurrences(of: "T", with: " "))", Neon.dim, size: 11))
                }
                out.append(attr("\n", Neon.text))
            }
            out.append(attr("Ask Why (above) for the full story; remember it to add your own.\n\n", Neon.dim, size: 10))
        } else {
            out.append(attr("Indexed only — not yet remembered.\n\n", Neon.dim))
        }

        if let project = response.project {
            out.append(attr("PROJECT — how this fits your work\n", Neon.cyan, bold: true))
            out.append(attr("⌁ ", Neon.pink, size: 12))
            out.append(attr("part of ", Neon.text, size: 12))
            out.append(attr(project.name, Neon.cyan, size: 12, bold: true))
            if let branch = project.branch {
                out.append(attr("  ·  branch \(branch)", Neon.dim, size: 11))
            }
            out.append(attr("\n⌁ lives at \(project.relative_path)\n", Neon.text, size: 12))
            if let last = project.last_commit {
                out.append(attr("⌁ last touched: \(last)\n", Neon.text, size: 12))
            } else if !project.tracked {
                out.append(attr("⌁ not committed yet — exists only on this machine\n", Neon.orange, size: 12))
            }
            out.append(attr("\n", Neon.text))
        }

        if response.entries.count > 1 {
            out.append(attr("TIMELINE (every version remembered)\n", Neon.cyan, bold: true))
            for entry in response.entries {
                out.append(attr("• \(entry.saved_at ?? "?")  ", Neon.purple, size: 12))
                out.append(attr("\(entry.summary ?? "")\n", Neon.text, size: 12))
            }
            out.append(attr("\n", Neon.text))
        }

        if !response.relations.isEmpty {
            out.append(attr("GRAPH — how this maps to the bigger picture\n", Neon.cyan, bold: true))
            for relation in response.relations.prefix(12) {
                out.append(attr("⌁ ", Neon.pink, size: 12))
                out.append(attr("\(relation.from ?? "?") ", Neon.text, size: 12))
                out.append(attr("—\(relation.relation)→ ", Neon.purple, size: 12))
                out.append(attr("\(relation.to ?? "?")\n", Neon.text, size: 12))
            }
        }
        return out
    }

    private func renderSourcePreview(_ raw: String) -> NSAttributedString {
        let out = NSMutableAttributedString()
        let lines = raw.components(separatedBy: .newlines)
        for (index, sourceLine) in lines.prefix(1200).enumerated() {
            let number = String(format: "%4d  ", index + 1)
            out.append(attr(number, Neon.dim.withAlphaComponent(0.65), size: 10, mono: true))
            let trimmed = sourceLine.trimmingCharacters(in: .whitespaces)
            let color: NSColor
            if ["//", "#", "/*", "*"].contains(where: { trimmed.hasPrefix($0) }) {
                color = Neon.green.withAlphaComponent(0.8)
            } else if ["import ", "from ", "class ", "struct ", "enum ", "func ", "def ", "extension "].contains(where: {
                trimmed.hasPrefix($0)
            }) {
                color = Neon.purple
            } else {
                color = Neon.text
            }
            out.append(attr(sourceLine + "\n", color, size: 10, mono: true))
        }
        return out
    }

    @objc private func detailBack() { detailPath = nil; showMode(detailReturnMode) }
    @objc private func detailExplain() {
        guard let path = detailPath else { return }
        showWhy(path: path)
    }
    @objc private func detailQuickLook() {
        guard let path = detailPath else { return }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/qlmanage")
        process.arguments = ["-p", path]
        process.standardOutput = Pipe()
        process.standardError = Pipe()
        try? process.run()
    }
    @objc private func detailOpenProject() {
        guard let explanation = latestExplanation else {
            detailExplain(); return
        }
        if let path = explanation.project_path {
            NSWorkspace.shared.open(URL(fileURLWithPath: path))
        } else if let project = explanation.project {
            searchField.stringValue = project
            showMode(.files)
            runSearch()
        } else {
            setStatus("no evidence-backed project assigned", busy: false)
        }
    }
    @objc private func detailShowDay() {
        guard let day = latestExplanation?.day else {
            setStatus("run Why Is This Here to find its day", busy: false); return
        }
        detailPath = nil
        openDay(day)
    }
    @objc private func detailRelatedFiles() {
        guard let explanation = latestExplanation else {
            detailExplain(); return
        }
        let query = explanation.project ?? explanation.topics.first
        guard let query = query, !query.isEmpty else {
            setStatus("no evidence-backed related files yet", busy: false); return
        }
        detailPath = nil
        searchField.stringValue = query
        showMode(.files)
        runSearch()
    }
    @objc private func detailResearch() {
        detailComposer.stringValue = "Explain this file, its role, and how it connects to the project."
        view.window?.makeFirstResponder(detailComposer)
    }
    @objc private func detailQuestionSubmitted() {
        guard let path = detailPath else { return }
        let question = detailComposer.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !question.isEmpty else { return }
        detailComposer.stringValue = ""
        detailPath = nil
        showMode(.files)
        runResearch(question, path: path)
    }
    @objc private func detailOpen() {
        guard let path = detailPath else { return }
        NSWorkspace.shared.open(URL(fileURLWithPath: path))
    }
    @objc private func detailReveal() {
        guard let path = detailPath else { return }
        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
    }
}
