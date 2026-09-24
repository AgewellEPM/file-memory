import AppKit
import AVFoundation
import Darwin
import Foundation
import ServiceManagement

extension MainViewController {
    @objc func runSearch() {
        let query = searchField.stringValue
        let naturalQuestion = looksLikeQuestion(query)
        let dayFormatter = DateFormatter()
        dayFormatter.dateFormat = "yyyy-MM-dd"
        if naturalQuestion {
            var retrievalQuery = query
            if activeScope == "Today" { retrievalQuery += " today" }
            if activeScope == "This Week" { retrievalQuery += " this week" }
            runResearch(retrievalQuery)
            return
        }
        researchGeneration += 1
        filesSearchGeneration += 1
        let generation = filesSearchGeneration
        Backend.cancel("research")
        Backend.cancel("research-scan")
        researchPanel.isHidden = true
        researchComposerRow.isHidden = true
        researchScopePath = nil
        var args = ["search", query, "--json", "--limit", "40"]
        if activeScope == "Selected Day", let day = selectedDayISO {
            args += ["--since", day, "--until", day]
        } else if activeScope == "Today" {
            args += ["--since", dayFormatter.string(from: Date())]
        } else if activeScope == "This Week" {
            let monday = Calendar.current.date(
                from: Calendar.current.dateComponents([.yearForWeekOfYear, .weekOfYear], from: Date())
            ) ?? Date()
            args += ["--since", dayFormatter.string(from: monday)]
        }
        setStatus(query.isEmpty ? "loading…" : "searching files and memory…", busy: true)
        Backend.decode(args, FMResponse.self) { [weak self] response, error in
            guard let self = self else { return }
            guard generation == self.filesSearchGeneration else { return }
            var filtered = response
            if self.activeScope == "Images", let full = response {
                let imageExts: Set<String> = ["png", "jpg", "jpeg", "gif", "heic", "webp", "tiff", "bmp"]
                filtered = FMResponse(
                    entries: full.entries.filter {
                        imageExts.contains(($0.file_path as NSString).pathExtension.lowercased())
                    },
                    files: full.files?.filter {
                        imageExts.contains(($0.file_path as NSString).pathExtension.lowercased())
                    }
                )
            }
            guard self.activeScope == "Selected Day", let day = self.selectedDayISO else {
                self.renderFiles(response: filtered, error: error)
                return
            }
            Backend.decode(["day-summary", "--date", day, "--json"],
                           FMDayDigest.self, key: "files-day-evidence") {
                [weak self] digest, dayError in
                guard let self = self, generation == self.filesSearchGeneration,
                      self.selectedDayISO == day else { return }
                self.renderFiles(
                    response: self.mergeDayFileEvidence(filtered, digest: digest),
                    error: error ?? dayError
                )
            }
        }
    }

    private func mergeDayFileEvidence(_ response: FMResponse?,
                                      digest: FMDayDigest?) -> FMResponse? {
        guard response != nil || digest != nil else { return nil }
        let entries = response?.entries ?? []
        var seen = Set(entries.map(\.file_path))
        var files = response?.files ?? []
        for file in files { seen.insert(file.file_path) }
        for change in digest?.changed_files ?? [] where seen.insert(change.path).inserted {
            files.append(FMIndexedFile(file_path: change.path,
                                       last_seen_at: change.occurred_at))
        }
        for project in digest?.project_changes ?? [] {
            for raw in project.files {
                let path: String
                if raw.hasPrefix("/") {
                    path = raw
                } else if let repo = project.repo, !repo.isEmpty {
                    path = URL(fileURLWithPath: repo).appendingPathComponent(raw).path
                } else {
                    continue
                }
                if seen.insert(path).inserted {
                    let time = project.commits.last?.time
                    files.append(FMIndexedFile(file_path: path, last_seen_at: time))
                }
            }
        }
        return FMResponse(entries: entries, files: files)
    }

    func runResearch(_ query: String, path: String? = nil) {
        researchGeneration += 1
        let generation = researchGeneration
        let requestedDay = activeScope == "Selected Day" ? selectedDayISO : nil
        Backend.cancel("research")
        Backend.cancel("research-scan")
        researchPanel.isHidden = false
        researchComposerRow.isHidden = false
        if let path = path, !path.isEmpty { researchScopePath = path }
        researchSpinner.startAnimation(nil)
        researchText.textStorage?.setAttributedString(researchProgress(
            sources: [], summary: nil, complete: false, locating: true
        ))
        filesData = []
        filesTable.reloadData()
        var args = ["research", query, "--json", "--limit", "40"]
        if let requestedDay, !requestedDay.isEmpty { args += ["--date", requestedDay] }
        if let path = path, !path.isEmpty { args += ["--path", path] }
        if path == nil { researchScopePath = nil }
        setStatus("researching local and connected drives…", busy: true)
        Backend.decode(args + ["--scan-only"], FMResearchResponse.self,
                       key: "research-scan") { [weak self] response, error in
            guard let self = self, generation == self.researchGeneration,
                  self.selectedDayISO == requestedDay || requestedDay == nil else { return }
            guard let response = response else {
                let failure = NSMutableAttributedString()
                failure.append(self.researchLine(
                    "⚠  Grounding scan was interrupted — retrying through the full research path…",
                    color: Neon.orange, size: 13, bold: true
                ))
                if let error = error {
                    failure.append(self.researchLine(error, color: Neon.dim, size: 11))
                }
                self.researchText.textStorage?.setAttributedString(failure)
                self.finishResearch(
                    args, generation: generation, requestedDay: requestedDay
                )
                return
            }
            guard response.date == requestedDay else {
                self.setStatus("research date did not match calendar selection", busy: false)
                return
            }
            if self.researchScopePath == nil {
                self.researchScopePath = response.project_paths?.first
            }
            self.researchText.textStorage?.setAttributedString(self.researchProgress(
                sources: response.sources,
                summary: response.summary,
                complete: false,
                locating: false
            ))
            self.renderFiles(
                response: FMResponse(entries: response.entries, files: nil),
                error: response.error
            )
            self.setStatus("grounded \(response.sources.count) files · synthesizing full answer…", busy: true)
            self.finishResearch(
                args, generation: generation, requestedDay: requestedDay
            )
        }
    }

    @objc func researchFollowupSubmitted() {
        let question = researchComposer.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !question.isEmpty else { return }
        researchComposer.stringValue = ""
        runResearch(question, path: researchScopePath)
    }

    private func finishResearch(_ args: [String], generation: Int,
                                requestedDay: String?) {
        Backend.decode(args, FMResearchResponse.self, key: "research") { [weak self] response, error in
            guard let self = self, generation == self.researchGeneration,
                  self.selectedDayISO == requestedDay || requestedDay == nil else { return }
            guard let response = response else {
                let current = NSMutableAttributedString(
                    attributedString: self.researchText.attributedString()
                )
                current.append(self.researchLine(
                    "\n⚠  Deep synthesis unavailable — the grounded project files above are still ready.",
                    color: Neon.orange, size: 12, bold: true
                ))
                if let error = error {
                    current.append(self.researchLine(error, color: Neon.dim, size: 10))
                }
                self.researchText.textStorage?.setAttributedString(current)
                self.researchSpinner.stopAnimation(nil)
                self.setStatus("grounded files loaded · synthesis unavailable", busy: false)
                return
            }
            guard response.date == requestedDay else {
                self.setStatus("research date did not match calendar selection", busy: false)
                return
            }
            self.researchSpinner.stopAnimation(nil)
            self.researchText.textStorage?.setAttributedString(self.researchProgress(
                sources: response.sources,
                summary: response.summary,
                complete: true,
                locating: false
            ))
            self.renderFiles(
                response: FMResponse(entries: response.entries, files: nil),
                error: response.error
            )
            let sourceCount = response.sources.count
            self.setStatus(
                "research grounded in \(sourceCount) local source\(sourceCount == 1 ? "" : "s") · double-click a file for details",
                busy: false
            )
        }
    }

    private func researchLine(_ string: String, color: NSColor, size: CGFloat = 12,
                              bold: Bool = false, mono: Bool = false) -> NSAttributedString {
        let style = NSMutableParagraphStyle()
        style.lineSpacing = 2
        style.paragraphSpacing = 4
        let font: NSFont
        if mono {
            font = .monospacedSystemFont(ofSize: size, weight: bold ? .semibold : .regular)
        } else {
            font = .systemFont(ofSize: size, weight: bold ? .semibold : .regular)
        }
        return NSAttributedString(
            string: string.hasSuffix("\n") ? string : string + "\n",
            attributes: [.foregroundColor: color, .font: font, .paragraphStyle: style]
        )
    }

    private func researchProgress(sources: [FMResearchSource], summary: String?,
                                  complete: Bool, locating: Bool) -> NSAttributedString {
        let out = NSMutableAttributedString()
        out.append(researchLine(
            "RESEARCH  →  GROUND  →  READ  →  SYNTHESIZE",
            color: Neon.purple, size: 10, bold: true, mono: true
        ))
        if locating {
            out.append(researchLine("◌  🔎  Locate", color: Neon.cyan, size: 13, bold: true))
            out.append(researchLine(
                "    Searching this Mac, saved memory, Git repositories, and mounted drives…",
                color: Neon.text, size: 12
            ))
            out.append(researchLine("○  📁  Ground", color: Neon.dim, size: 12))
            out.append(researchLine("○  📚  Read", color: Neon.dim, size: 12))
            out.append(researchLine("○  ✨  Synthesize", color: Neon.dim, size: 12))
            return out
        }

        out.append(researchLine("✓  🔎  Locate", color: Neon.green, size: 12, bold: true))
        out.append(researchLine(
            "✓  📁  Ground     \(sources.count) exact local source file\(sources.count == 1 ? "" : "s")",
            color: Neon.green, size: 12, bold: true
        ))
        out.append(researchLine("✓  📚  Read       repository documentation + structure", color: Neon.green, size: 12, bold: true))
        out.append(researchLine(
            complete ? "✓  ✨  Synthesize  evidence-backed answer complete"
                     : "◌  ✨  Synthesize  building the full explanation…",
            color: complete ? Neon.green : Neon.orange, size: 12, bold: true
        ))

        if !sources.isEmpty {
            out.append(researchLine("\n📚  FILES READ", color: Neon.cyan, size: 11, bold: true))
            for source in sources.prefix(14) {
                let line = researchLine("↳  \(source.file_path)", color: Neon.cyan, size: 10, mono: true)
                let mutable = NSMutableAttributedString(attributedString: line)
                if let range = line.string.range(of: source.file_path) {
                    let nsRange = NSRange(range, in: line.string)
                    mutable.addAttribute(.link, value: URL(fileURLWithPath: source.file_path), range: nsRange)
                }
                out.append(mutable)
            }
        }
        if let summary = summary, !summary.isEmpty {
            out.append(researchLine(
                complete ? "\n✦  RESEARCH RESULT" : "\n◈  GROUNDING PREVIEW",
                color: complete ? Neon.pink : Neon.purple, size: 12, bold: true
            ))
            out.append(researchMarkdown(summary))
        }
        return out
    }

    func researchMarkdown(_ raw: String) -> NSAttributedString {
        let out = NSMutableAttributedString()
        for rawLine in raw.components(separatedBy: .newlines) {
            var line = rawLine.trimmingCharacters(in: .whitespaces)
            if line.isEmpty {
                out.append(NSAttributedString(string: "\n"))
                continue
            }
            if line.allSatisfy({ $0 == "-" }) { continue }
            line = line.replacingOccurrences(of: "**", with: "")
                .replacingOccurrences(of: "`", with: "")
            if line.hasPrefix("### ") {
                out.append(researchLine("◈  " + String(line.dropFirst(4)), color: Neon.purple, size: 13, bold: true))
            } else if line.hasPrefix("## ") {
                out.append(researchLine("📁  " + String(line.dropFirst(3)), color: Neon.cyan, size: 16, bold: true))
            } else if line.hasPrefix("# ") {
                out.append(researchLine("✦  " + String(line.dropFirst(2)), color: Neon.pink, size: 18, bold: true))
            } else if line.hasPrefix("Found ") {
                out.append(researchLine("✓  " + line, color: Neon.green, size: 13, bold: true))
            } else if line == "Evidence files:" {
                out.append(researchLine("🔗  EVIDENCE FILES", color: Neon.cyan, size: 11, bold: true))
            } else if line.hasPrefix("Open any evidence") {
                out.append(researchLine("💡  " + line, color: Neon.orange, size: 11, bold: true))
            } else if line.hasPrefix("- /") {
                let pathLine = String(line.dropFirst(2))
                let attributed = NSMutableAttributedString(
                    attributedString: researchLine("↳  " + pathLine, color: Neon.cyan, size: 10, mono: true)
                )
                let path = pathLine.components(separatedBy: " — ").first ?? pathLine
                if let range = attributed.string.range(of: path) {
                    attributed.addAttribute(.link, value: URL(fileURLWithPath: path),
                                            range: NSRange(range, in: attributed.string))
                }
                out.append(attributed)
            } else if line.hasPrefix("- ") {
                out.append(researchLine("•  " + String(line.dropFirst(2)), color: Neon.text, size: 12))
            } else if line.hasPrefix("|") && line.hasSuffix("|") {
                let cells = line.split(separator: "|").map {
                    $0.trimmingCharacters(in: .whitespaces)
                }.filter { !$0.isEmpty && !$0.allSatisfy({ $0 == "-" || $0 == ":" }) }
                if !cells.isEmpty {
                    out.append(researchLine("•  " + cells.joined(separator: "  —  "), color: Neon.text, size: 11))
                }
            } else if ["Location:", "Branch / state:", "Tracked files:", "Top-level"].contains(where: {
                line.hasPrefix($0)
            }) {
                out.append(researchLine(line, color: Neon.cyan, size: 11, bold: true, mono: line.hasPrefix("Location:")))
            } else {
                out.append(researchLine(line, color: Neon.text, size: 12))
            }
        }
        return out
    }

    private func groupKey(_ entry: FMEntry) -> String {
        switch grouping {
        case .none: return ""
        case .project:
            if let linked = entry.linked_to, !linked.isEmpty { return linked }
            return entry.tags?.split(separator: ",").first.map(String.init) ?? "misc"
        case .kind:
            let ext = (entry.file_path as NSString).pathExtension.lowercased()
            return ext.isEmpty ? "no extension" : ".\(ext)"
        case .date:
            return String((entry.saved_at ?? "unknown").prefix(10))
        }
    }

    // Old auto-metadata leaves generic filler ("watch existing",
    // "Auto-organized from …", "Images file: X"). Never show it as the
    // subtitle — fall back to the file's kind and date instead.
    private func cleanSubtitle(_ entry: FMEntry) -> String {
        let junk = ["watch existing", "auto-organized", "file:", "indexed"]
        let summary = (entry.summary ?? "").trimmingCharacters(in: .whitespaces)
        let low = summary.lowercased()
        if !summary.isEmpty && !junk.contains(where: { low.hasPrefix($0) }) {
            return summary
        }
        let why = (entry.why ?? "").trimmingCharacters(in: .whitespaces)
        if !why.isEmpty && !junk.contains(where: { why.lowercased().hasPrefix($0) }) {
            return why
        }
        let ext = (entry.file_path as NSString).pathExtension.uppercased()
        let kind = ext.isEmpty ? "File" : "\(ext) file"
        let when = String((entry.saved_at ?? "").prefix(10))
        return when.isEmpty ? kind : "\(kind) · \(when)"
    }

    func renderFiles(response: FMResponse?, error: String?) {
        filesData = []
        guard let response = response else {
            filesTable.reloadData()
            setStatus("search failed — \(error?.prefix(70) ?? "unknown"); ⚙ → Doctor", busy: false)
            return
        }
        lastResponse = response
        let fm = FileManager.default

        func makeRow(_ entry: FMEntry) -> FileRow {
            FileRow(path: entry.file_path,
                    title: (entry.file_path as NSString).lastPathComponent,
                    subtitle: cleanSubtitle(entry), entry: entry,
                    exists: fm.fileExists(atPath: entry.file_path), isHeader: false)
        }

        if grouping == .none {
            filesData = response.entries.map(makeRow)
        } else {
            let grouped = Dictionary(grouping: response.entries, by: groupKey)
            for key in grouped.keys.sorted(by: { grouped[$0]!.count > grouped[$1]!.count }) {
                filesData.append(FileRow(path: "", title: "\(key) · \(grouped[key]!.count)",
                                         subtitle: "", entry: nil, exists: false, isHeader: true))
                filesData.append(contentsOf: grouped[key]!.map(makeRow))
            }
        }
        for file in response.files ?? [] {
            filesData.append(FileRow(
                path: file.file_path,
                title: (file.file_path as NSString).lastPathComponent,
                subtitle: "indexed — not yet remembered", entry: nil,
                exists: fm.fileExists(atPath: file.file_path), isHeader: false))
        }
        filesTable.reloadData()
        selectedPath = nil
        selectedEntry = nil
        tableViewSelectionDidChange(Notification(name: NSTableView.selectionDidChangeNotification))
        let total = response.entries.count + (response.files?.count ?? 0)
        setStatus(total == 0
                  ? "nothing found — try an exact project, folder, or file name"
                  : "\(total) result(s) · click selects · double-click for details", busy: false)
    }
}
