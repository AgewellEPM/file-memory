// AIHistoryView.swift — "Time Machine meets GitHub" for AI-driven edits.
//
// Browse every change an AI (Claude Code, kist, Perslis) made, per project and
// per file, as a GitHub-style diff timeline you can scrub through. Kept in its
// own file so this feature never grows the FileMemoryBar.swift monolith; the
// controller only wires a Mode.aiHistory case that shows this pane + reload().
//
// All data comes through the shared `Backend` bridge (subprocess RPC to
// file_memory.py `ai-history …`). This view holds no direct database handle.

import AppKit

// MARK: - Backend DTOs (match file_memory_ai_history JSON)

struct AIHProject: Decodable {
    let project: String?
    let project_name: String?
    let edits: Int?
    let files: Int?
    let sessions: Int?
    let sources: String?
    let last_edit: String?

    var key: String { (project?.isEmpty == false ? project : project_name) ?? "" }
    var display: String {
        (project_name?.isEmpty == false ? project_name : project) ?? "(unknown)"
    }
}

struct AIHFile: Decodable {
    let file_path: String
    let changes: Int?
    let added: Int?
    let removed: Int?
    let sources: String?
    let last_edit: String?
    var name: String { (file_path as NSString).lastPathComponent }
}

struct AIHChange: Decodable {
    let source: String?
    let coverage: String?
    let agent: String?
    let tool: String?
    let change_kind: String?
    let occurred_at: String?
    let added: Int?
    let removed: Int?
    let summary: String?
    let diff_text: String?
    let file_path: String?
}

struct AIHReconstruct: Decodable {
    let content: String?
    let at: String?
    let base_at: String?
    let applied: Int?
    let skipped: Int?
    let confidence: String?
    let matches_current_disk: Bool?
    let line_count: Int?
    let warnings: [String]?
    let written: Written?
    struct Written: Decodable { let ok: Bool?; let backup: String? }
}

struct AIHBucket: Decodable {
    let bucket: String?          // "YYYY-MM-DDTHH"
    let edits: Int?
    let files: Int?
    let added: Int?
    let removed: Int?

    // "Aug 22 · 15:00" style label from the hour prefix.
    var label: String {
        let b = bucket ?? ""
        guard b.count >= 13 else { return b }
        let hh = String(b.suffix(2))
        let md = String(b.prefix(10))              // YYYY-MM-DD
        let day = String(md.suffix(5))             // MM-DD
        return "\(day) · \(hh):00"
    }
}

// MARK: - Pane

final class AIHistoryPane: NSView {
    private let projectsStack = NSStackView()
    private let filesStack = NSStackView()
    private let hoursStack = NSStackView()
    private let diffView = NSTextView()
    private let filesHeader = NSTextField(labelWithString: "Files")
    private let diffHeader = NSTextField(labelWithString: "Changes")
    private let hoursHeader = NSTextField(labelWithString: "By hour")
    private let statusLabel = NSTextField(labelWithString: "")

    // Point-in-time "Time Machine" restore controls (shown when a file is picked).
    private let restoreBar = NSStackView()
    private let atField = NSTextField()

    private var selectedProject: String?
    private var selectedFile: String?
    private var selectedHour: String?
    private var selectedDayISO: String?
    private var requestedInitialScan = false

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        build()
    }
    required init?(coder: NSCoder) { fatalError("init(coder:) unused") }

    // MARK: layout

    private func build() {
        translatesAutoresizingMaskIntoConstraints = false

        let title = NSTextField(labelWithString: "AI BUILD HISTORY")
        title.font = .boldSystemFont(ofSize: 11)
        title.textColor = Neon.dim
        let subtitle = NSTextField(labelWithString: "Time Machine + GitHub for what the AI edited")
        subtitle.font = .systemFont(ofSize: 10)
        subtitle.textColor = Neon.dim

        let rescan = NSButton(title: "↻ Rescan", target: self, action: #selector(rescan))
        rescan.bezelStyle = .rounded
        rescan.font = .systemFont(ofSize: 11, weight: .semibold)

        let titleCol = NSStackView(views: [title, subtitle])
        titleCol.orientation = .vertical
        titleCol.alignment = .leading
        titleCol.spacing = 1
        let headerRow = NSStackView(views: [titleCol, NSView(), rescan])
        headerRow.orientation = .horizontal
        headerRow.alignment = .centerY

        // Three columns: projects · files · diff.
        let projectsCol = column(header: "Projects", stack: projectsStack)
        let filesCol = column(headerView: filesHeader, stack: filesStack)

        diffView.isEditable = false
        diffView.isSelectable = true
        diffView.drawsBackground = false
        diffView.textContainerInset = NSSize(width: 8, height: 8)
        diffView.font = .monospacedSystemFont(ofSize: 11, weight: .regular)
        let diffScroll = NSScrollView()
        diffScroll.documentView = diffView
        diffScroll.hasVerticalScroller = true
        diffScroll.drawsBackground = false
        diffScroll.translatesAutoresizingMaskIntoConstraints = false
        diffHeader.font = .boldSystemFont(ofSize: 10)
        diffHeader.textColor = Neon.dim

        // Time Machine restore bar: type/keep an instant, view the file as it was,
        // or restore it to disk (backing up the current version first).
        let tmLabel = NSTextField(labelWithString: "🕰 As of")
        tmLabel.font = .systemFont(ofSize: 11)
        tmLabel.textColor = Neon.dim
        atField.placeholderString = "latest (ISO, e.g. 2026-08-22T15:00)"
        atField.font = .monospacedSystemFont(ofSize: 10, weight: .regular)
        atField.translatesAutoresizingMaskIntoConstraints = false
        atField.widthAnchor.constraint(greaterThanOrEqualToConstant: 150).isActive = true
        let viewBtn = NSButton(title: "View", target: self, action: #selector(viewAtTime))
        viewBtn.font = .systemFont(ofSize: 11, weight: .semibold)
        let restoreBtn = NSButton(title: "Restore to disk…", target: self, action: #selector(restoreToDisk))
        restoreBtn.font = .systemFont(ofSize: 11)
        restoreBar.orientation = .horizontal
        restoreBar.alignment = .centerY
        restoreBar.spacing = 6
        restoreBar.setViews([tmLabel, atField, viewBtn, restoreBtn], in: .leading)
        restoreBar.isHidden = true

        let diffCol = NSStackView(views: [diffHeader, restoreBar, diffScroll])
        diffCol.orientation = .vertical
        diffCol.alignment = .leading
        diffCol.spacing = 6

        let columns = NSStackView(views: [projectsCol, filesCol, diffCol])
        columns.orientation = .horizontal
        columns.distribution = .fillProportionally
        columns.spacing = 12
        columns.translatesAutoresizingMaskIntoConstraints = false
        projectsCol.widthAnchor.constraint(equalTo: columns.widthAnchor, multiplier: 0.24).isActive = true
        filesCol.widthAnchor.constraint(equalTo: columns.widthAnchor, multiplier: 0.30).isActive = true

        // Time-of-day drill: a horizontal strip of hour buckets for the selected
        // project. Click one to filter the timeline to that exact hour.
        hoursHeader.font = .boldSystemFont(ofSize: 10)
        hoursHeader.textColor = Neon.dim
        hoursStack.orientation = .horizontal
        hoursStack.alignment = .centerY
        hoursStack.spacing = 6
        hoursStack.translatesAutoresizingMaskIntoConstraints = false
        let hoursScroll = NSScrollView()
        hoursScroll.documentView = hoursStack
        hoursScroll.hasHorizontalScroller = true
        hoursScroll.hasVerticalScroller = false
        hoursScroll.drawsBackground = false
        hoursScroll.translatesAutoresizingMaskIntoConstraints = false
        hoursScroll.heightAnchor.constraint(equalToConstant: 46).isActive = true
        hoursStack.heightAnchor.constraint(equalTo: hoursScroll.heightAnchor, constant: -8).isActive = true
        let hoursCol = NSStackView(views: [hoursHeader, hoursScroll])
        hoursCol.orientation = .vertical
        hoursCol.alignment = .leading
        hoursCol.spacing = 4
        hoursCol.translatesAutoresizingMaskIntoConstraints = false

        statusLabel.font = .systemFont(ofSize: 10)
        statusLabel.textColor = Neon.dim

        let root = NSStackView(views: [headerRow, hoursCol, columns, statusLabel])
        root.orientation = .vertical
        root.alignment = .leading
        root.spacing = 8
        root.translatesAutoresizingMaskIntoConstraints = false
        addSubview(root)
        NSLayoutConstraint.activate([
            root.topAnchor.constraint(equalTo: topAnchor, constant: 10),
            root.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 12),
            root.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -12),
            root.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -10),
            columns.widthAnchor.constraint(equalTo: root.widthAnchor),
            hoursCol.widthAnchor.constraint(equalTo: root.widthAnchor),
            hoursScroll.widthAnchor.constraint(equalTo: hoursCol.widthAnchor),
            columns.bottomAnchor.constraint(equalTo: root.bottomAnchor, constant: -20),
        ])
    }

    private func column(header: String, stack: NSStackView) -> NSView {
        let h = NSTextField(labelWithString: header)
        h.font = .boldSystemFont(ofSize: 10)
        h.textColor = Neon.dim
        return column(headerView: h, stack: stack)
    }

    private func column(headerView: NSView, stack: NSStackView) -> NSView {
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 4
        stack.translatesAutoresizingMaskIntoConstraints = false
        let scroll = NSScrollView()
        scroll.documentView = stack
        scroll.hasVerticalScroller = true
        scroll.drawsBackground = false
        scroll.translatesAutoresizingMaskIntoConstraints = false
        stack.widthAnchor.constraint(equalTo: scroll.widthAnchor, constant: -4).isActive = true
        let col = NSStackView(views: [headerView, scroll])
        col.orientation = .vertical
        col.alignment = .leading
        col.spacing = 6
        return col
    }

    // MARK: data

    func reload(day: String? = nil) {
        selectedDayISO = day
        selectedProject = nil
        selectedFile = nil
        selectedHour = nil
        restoreBar.isHidden = true
        atField.stringValue = ""
        // Show the existing index instantly, then freshen in the background so
        // opening the tab always reflects the latest AI edits (scan is
        // idempotent + incremental, so this is cheap after the first run).
        loadProjects()
        guard !requestedInitialScan else { return }
        requestedInitialScan = true
        Backend.decode(["ai-history", "scan", "--json"], ScanResult.self,
                       key: "ai-history-scan") { [weak self] res, _ in
            guard let self = self else { return }
            if (res?.total ?? 0) >= 0 { self.loadProjects() }
        }
    }

    @objc private func rescan() {
        statusLabel.stringValue = "Scanning AI edits…"
        Backend.decode(["ai-history", "scan", "--json"], ScanResult.self) { [weak self] res, _ in
            let total = res?.total ?? 0
            self?.statusLabel.stringValue = "Indexed \(total) AI edits."
            self?.loadProjects()
        }
    }

    private struct ScanResult: Decodable { let total: Int? }

    private func dated(_ args: [String]) -> [String] {
        guard let day = selectedDayISO, !day.isEmpty else { return args }
        return args + ["--date", day]
    }

    private func loadProjects() {
        let requestedDay = selectedDayISO
        Backend.decode(dated(["ai-history", "projects", "--json"]), [AIHProject].self,
                       key: "ai-history-projects") { [weak self] projs, err in
            guard let self = self else { return }
            guard self.selectedDayISO == requestedDay else { return }
            self.clear(self.projectsStack)
            let projects = projs ?? []
            if projects.isEmpty {
                self.projectsStack.addArrangedSubview(self.hint(
                    err == nil ? "No AI edits indexed yet — press Rescan." : "Error: \(err ?? "")"))
                return
            }
            for p in projects {
                self.projectsStack.addArrangedSubview(self.projectRow(p))
            }
            // Auto-open the most-recently-active project.
            if self.selectedProject == nil, let first = projects.first {
                self.selectProject(first.key)
            }
        }
    }

    private func selectProject(_ key: String) {
        selectedProject = key
        selectedFile = nil
        selectedHour = nil
        restoreBar.isHidden = true
        filesHeader.stringValue = "Files · \((key as NSString).lastPathComponent)"
        diffView.string = ""
        diffHeader.stringValue = "Changes"
        let requestedDay = selectedDayISO
        Backend.decode(dated(["ai-history", "files", key, "--json"]), [AIHFile].self,
                       key: "ai-history-files") { [weak self] files, _ in
            guard let self = self else { return }
            guard self.selectedDayISO == requestedDay, self.selectedProject == key else { return }
            self.clear(self.filesStack)
            let list = files ?? []
            if list.isEmpty {
                self.filesStack.addArrangedSubview(self.hint("No files recorded."))
                return
            }
            for f in list { self.filesStack.addArrangedSubview(self.fileRow(f)) }
        }
        loadBuckets(key)
    }

    private func loadBuckets(_ project: String) {
        let requestedDay = selectedDayISO
        Backend.decode(dated(["ai-history", "buckets", project, "--granularity", "hour", "--json"]),
                       [AIHBucket].self, key: "ai-history-buckets") { [weak self] buckets, _ in
            guard let self = self else { return }
            guard self.selectedDayISO == requestedDay, self.selectedProject == project else { return }
            self.clear(self.hoursStack)
            let list = buckets ?? []
            self.hoursHeader.stringValue = "By hour · \(list.count) active hours (click to drill in)"
            if list.isEmpty {
                self.hoursStack.addArrangedSubview(self.hint("—"))
                return
            }
            for b in list { self.hoursStack.addArrangedSubview(self.hourChip(b, project: project)) }
        }
    }

    private func selectHour(_ project: String, _ bucket: String) {
        selectedHour = bucket
        selectedFile = nil
        restoreBar.isHidden = true
        diffHeader.stringValue = "Changes · \(bucket.replacingOccurrences(of: "T", with: " "))h"
        let requestedDay = selectedDayISO
        Backend.decode(dated(["ai-history", "timeline", project, "--hour", bucket, "--json"]),
                       [AIHChange].self, key: "ai-history-timeline") { [weak self] changes, _ in
            guard let self = self, self.selectedDayISO == requestedDay,
                  self.selectedProject == project, self.selectedHour == bucket else { return }
            self.renderDiffs(changes ?? [], path: bucket, showFile: true)
        }
    }

    private func selectFile(_ path: String) {
        selectedFile = path
        restoreBar.isHidden = false
        if atField.stringValue.isEmpty, let day = selectedDayISO {
            atField.stringValue = day + "T23:59:59"
        }
        diffHeader.stringValue = "Changes · \((path as NSString).lastPathComponent)"
        let requestedDay = selectedDayISO
        Backend.decode(dated(["ai-history", "file", path, "--json"]), [AIHChange].self,
                       key: "ai-history-file") { [weak self] changes, _ in
            guard let self = self, self.selectedDayISO == requestedDay,
                  self.selectedFile == path else { return }
            self.renderDiffs(changes ?? [], path: path, showFile: false)
        }
    }

    @objc private func viewAtTime() {
        guard let file = selectedFile else { return }
        let at = atField.stringValue.trimmingCharacters(in: .whitespaces)
        var args = ["ai-history", "restore", file, "--json"]
        if !at.isEmpty { args += ["--at", at] }
        statusLabel.stringValue = "Reconstructing…"
        Backend.decode(args, AIHReconstruct.self) { [weak self] r, err in
            guard let self = self else { return }
            guard let r = r else { self.statusLabel.stringValue = "Reconstruct failed: \(err ?? "")"; return }
            self.renderReconstruction(r, file: file)
        }
    }

    @objc private func restoreToDisk() {
        guard let file = selectedFile else { return }
        let at = atField.stringValue.trimmingCharacters(in: .whitespaces)
        let alert = NSAlert()
        alert.messageText = "Restore this file to disk?"
        alert.informativeText = "\((file as NSString).lastPathComponent) will be overwritten with its "
            + (at.isEmpty ? "latest reconstructed" : "reconstructed \(at)")
            + " AI-history state. The current version is backed up to a .list-bak file first."
        alert.addButton(withTitle: "Restore")
        alert.addButton(withTitle: "Cancel")
        alert.alertStyle = .warning
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        var args = ["ai-history", "restore", file, "--write", "--json"]
        if !at.isEmpty { args += ["--at", at] }
        statusLabel.stringValue = "Restoring…"
        Backend.decode(args, AIHReconstruct.self) { [weak self] r, err in
            guard let self = self else { return }
            if let w = r?.written, w.ok == true {
                self.statusLabel.stringValue = "Restored \((file as NSString).lastPathComponent) · backup: \((w.backup as NSString?)?.lastPathComponent ?? "?")"
            } else {
                self.statusLabel.stringValue = "Restore failed: \(err ?? "unavailable")"
            }
            if let r = r { self.renderReconstruction(r, file: file) }
        }
    }

    private func renderReconstruction(_ r: AIHReconstruct, file: String) {
        diffHeader.stringValue = "File as of \(String((r.at ?? "").prefix(19)).replacingOccurrences(of: "T", with: " ")) · \((file as NSString).lastPathComponent)"
        let out = NSMutableAttributedString()
        let conf = r.confidence ?? "?"
        let confColor: NSColor = conf == "exact" ? Neon.green : (conf == "approximate" ? Neon.orange : Neon.red)
        out.append(attr("● \(conf.uppercased())", confColor, weight: .bold))
        out.append(attr("  ·  base \(String((r.base_at ?? "").prefix(19)))  ·  \(r.applied ?? 0) edits applied, \(r.skipped ?? 0) skipped  ·  \(r.line_count ?? 0) lines\n", Neon.dim))
        if let m = r.matches_current_disk {
            out.append(attr(m ? "✓ matches the current file on disk\n" : "≠ differs from current disk (changes made outside captured AI history)\n",
                            m ? Neon.green : Neon.orange))
        }
        for w in r.warnings ?? [] { out.append(attr("! \(w)\n", Neon.orange)) }
        out.append(attr("────────────────────────\n", Neon.dim))
        out.append(attr(r.content ?? "(could not reconstruct — no full snapshot to anchor on)\n", Neon.text))
        diffView.textStorage?.setAttributedString(out)
        diffView.scrollToBeginningOfDocument(nil)
        statusLabel.stringValue = ""
    }

    // MARK: rows

    private func projectRow(_ p: AIHProject) -> NSView {
        let name = NSTextField(labelWithString: p.display)
        name.font = .systemFont(ofSize: 12, weight: .semibold)
        name.textColor = Neon.text
        name.lineBreakMode = .byTruncatingMiddle
        let meta = NSTextField(labelWithString:
            "\(p.edits ?? 0) edits · \(p.files ?? 0) files · \(sourceBadges(p.sources))")
        meta.font = .systemFont(ofSize: 10)
        meta.textColor = Neon.dim
        let col = NSStackView(views: [name, meta])
        col.orientation = .vertical
        col.alignment = .leading
        col.spacing = 1
        return ClickableRow(view: col) { [weak self] in self?.selectProject(p.key) }
    }

    private func fileRow(_ f: AIHFile) -> NSView {
        let name = NSTextField(labelWithString: f.name)
        name.font = .systemFont(ofSize: 12, weight: .medium)
        name.textColor = Neon.text
        name.lineBreakMode = .byTruncatingMiddle
        let meta = NSTextField(labelWithString:
            "\(f.changes ?? 0) changes · +\(f.added ?? 0)/−\(f.removed ?? 0) · \(sourceBadges(f.sources))")
        meta.font = .systemFont(ofSize: 10)
        meta.textColor = Neon.dim
        let col = NSStackView(views: [name, meta])
        col.orientation = .vertical
        col.alignment = .leading
        col.spacing = 1
        return ClickableRow(view: col) { [weak self] in self?.selectFile(f.file_path) }
    }

    private func hourChip(_ b: AIHBucket, project: String) -> NSView {
        let title = NSTextField(labelWithString: b.label)
        title.font = .monospacedSystemFont(ofSize: 10, weight: .semibold)
        title.textColor = Neon.text
        let meta = NSTextField(labelWithString: "\(b.edits ?? 0)✎ \(b.files ?? 0)⁘")
        meta.font = .systemFont(ofSize: 9)
        meta.textColor = Neon.dim
        let col = NSStackView(views: [title, meta])
        col.orientation = .vertical
        col.alignment = .centerX
        col.spacing = 0
        let chip = ClickableRow(view: col) { [weak self] in self?.selectHour(project, b.bucket ?? "") }
        chip.wantsLayer = true
        chip.layer?.borderWidth = 1
        chip.layer?.borderColor = Neon.dim.withAlphaComponent(0.4).cgColor
        chip.layer?.cornerRadius = 6
        return chip
    }

    // MARK: diff rendering (the GitHub view)

    private func renderDiffs(_ changes: [AIHChange], path: String, showFile: Bool) {
        let out = NSMutableAttributedString()
        if changes.isEmpty {
            diffView.string = "No recorded changes."
            return
        }
        for (i, c) in changes.enumerated() {
            let when = String((c.occurred_at ?? "").prefix(19)).replacingOccurrences(of: "T", with: " ")
            let fileTag = showFile ? "  " + (c.file_path.map { ($0 as NSString).lastPathComponent } ?? "") : ""
            let head = "▸ \(when)  [\(c.source ?? "?")·\(c.coverage ?? "")]  \(c.tool ?? "")  +\(c.added ?? 0)/−\(c.removed ?? 0)\(fileTag)\n"
            out.append(attr(head, Neon.cyan, weight: .semibold))
            if let s = c.summary, !s.isEmpty {
                out.append(attr("  \(s)\n", Neon.dim))
            }
            for line in (c.diff_text ?? "").split(separator: "\n", omittingEmptySubsequences: false) {
                let str = String(line) + "\n"
                if str.hasPrefix("+++") || str.hasPrefix("---") {
                    out.append(attr(str, Neon.dim))
                } else if str.hasPrefix("@@") {
                    out.append(attr(str, Neon.purple))
                } else if str.hasPrefix("+") {
                    out.append(attr(str, Neon.green))
                } else if str.hasPrefix("-") {
                    out.append(attr(str, Neon.red))
                } else {
                    out.append(attr(str, Neon.text))
                }
            }
            if i < changes.count - 1 { out.append(attr("\n", Neon.text)) }
        }
        diffView.textStorage?.setAttributedString(out)
        diffView.scrollToBeginningOfDocument(nil)
    }

    // MARK: helpers

    private func sourceBadges(_ sources: String?) -> String {
        (sources ?? "").split(separator: ",").map { String($0) }.joined(separator: "+")
    }

    private func attr(_ s: String, _ color: NSColor, weight: NSFont.Weight = .regular) -> NSAttributedString {
        NSAttributedString(string: s, attributes: [
            .foregroundColor: color,
            .font: NSFont.monospacedSystemFont(ofSize: 11, weight: weight),
        ])
    }

    private func hint(_ text: String) -> NSView {
        let l = NSTextField(labelWithString: text)
        l.font = .systemFont(ofSize: 11)
        l.textColor = Neon.dim
        l.lineBreakMode = .byWordWrapping
        l.preferredMaxLayoutWidth = 200
        return l
    }

    private func clear(_ stack: NSStackView) {
        for v in stack.arrangedSubviews { v.removeFromSuperview() }
    }
}

// MARK: - Clickable row wrapper

private final class ClickableRow: NSView {
    private let onClick: () -> Void
    init(view: NSView, onClick: @escaping () -> Void) {
        self.onClick = onClick
        super.init(frame: .zero)
        wantsLayer = true
        layer?.cornerRadius = 6
        translatesAutoresizingMaskIntoConstraints = false
        view.translatesAutoresizingMaskIntoConstraints = false
        addSubview(view)
        NSLayoutConstraint.activate([
            view.topAnchor.constraint(equalTo: topAnchor, constant: 5),
            view.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -5),
            view.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 8),
            view.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -8),
        ])
    }
    required init?(coder: NSCoder) { fatalError() }

    override func mouseDown(with event: NSEvent) { onClick() }
    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        trackingAreas.forEach(removeTrackingArea)
        addTrackingArea(NSTrackingArea(rect: bounds,
            options: [.mouseEnteredAndExited, .activeInKeyWindow, .inVisibleRect],
            owner: self, userInfo: nil))
    }
    override func mouseEntered(with event: NSEvent) {
        layer?.backgroundColor = Neon.pink.withAlphaComponent(0.18).cgColor
    }
    override func mouseExited(with event: NSEvent) {
        layer?.backgroundColor = NSColor.clear.cgColor
    }
}
