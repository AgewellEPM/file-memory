// ProjectWorkspaceView.swift — native project history, recovery, board, and tree.
//
// This pane is intentionally a thin AppKit client over LIST's JSON CLI. It has
// no direct database or Git access. Recovery is export-only: the only materialize
// action accepted here targets a brand-new folder outside the live project.

import AppKit
import Foundation

// MARK: - Project workspace DTOs

private struct PWProjectsResponse: Decodable {
    let date: String?
    let projects: [PWProjectSummary]
}

private struct PWProjectSummary: Decodable {
    let path: String
    let name: String
    let branch: String?
    let head: String?
    let dirty: Bool?
    let commits: Int?
    let files_changed: Int?
    let ai_edits: Int?
    let checkpoints: Int?
    let tasks: Int?
    let last_activity: String?
}

private struct PWProjectIdentity: Decodable {
    let path: String
    let name: String
    let branch: String?
    let head: String?
    let dirty: Bool?
}

private struct PWTimelineEvent: Decodable {
    let at: String
    let kind: String
    let title: String
    let detail: String?
    let file_path: String?
    let status: String?
    let oid: String?
}

private struct PWCheckpoint: Decodable {
    let id: String
    let createdAt: String
    let reason: String?
    let treeOid: String?
    let commitOid: String?
    let fileCount: Int?
    let byteCount: Int?
    let verified: Bool?

    private enum CodingKeys: String, CodingKey {
        case id, checkpoint_id, created_at, completed_at, started_at, reason
        case tree_oid, commit_oid, file_count, byte_count, verified
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        id = try values.decodeIfPresent(String.self, forKey: .id)
            ?? values.decode(String.self, forKey: .checkpoint_id)
        createdAt = try values.decodeIfPresent(String.self, forKey: .created_at)
            ?? values.decodeIfPresent(String.self, forKey: .completed_at)
            ?? values.decodeIfPresent(String.self, forKey: .started_at)
            ?? ""
        reason = try values.decodeIfPresent(String.self, forKey: .reason)
        treeOid = try values.decodeIfPresent(String.self, forKey: .tree_oid)
        commitOid = try values.decodeIfPresent(String.self, forKey: .commit_oid)
        fileCount = try values.decodeIfPresent(Int.self, forKey: .file_count)
        byteCount = try values.decodeIfPresent(Int.self, forKey: .byte_count)
        verified = try values.decodeIfPresent(Bool.self, forKey: .verified)
    }
}

private struct PWTask: Decodable {
    let id: String
    let title: String
    let description: String?
    let lane: String
    let position: Int
    let updated_at: String
}

private struct PWTreeGitState: Decodable {
    let state: String?
}

private struct PWTreeEntry: Decodable {
    let name: String
    let path: String
    let kind: String
    let status: String?
    let children: [PWTreeEntry]?

    private enum CodingKeys: String, CodingKey {
        case name, path, relative_path, kind, status, children, git
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        name = try values.decode(String.self, forKey: .name)
        path = try values.decodeIfPresent(String.self, forKey: .path)
            ?? values.decodeIfPresent(String.self, forKey: .relative_path)
            ?? name
        kind = try values.decodeIfPresent(String.self, forKey: .kind) ?? "file"
        if let plain = try? values.decodeIfPresent(String.self, forKey: .status) {
            status = plain
        } else {
            status = try values.decodeIfPresent(PWTreeGitState.self, forKey: .git)?.state
        }
        children = try values.decodeIfPresent([PWTreeEntry].self, forKey: .children)
    }
}

private struct PWProjectTree: Decodable {
    let projectPath: String?
    let entries: [PWTreeEntry]
    let truncated: Bool?

    private enum CodingKeys: String, CodingKey {
        case project_path, project_root, entries, truncated
    }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        projectPath = try values.decodeIfPresent(String.self, forKey: .project_path)
            ?? values.decodeIfPresent(String.self, forKey: .project_root)
        entries = try values.decodeIfPresent([PWTreeEntry].self, forKey: .entries) ?? []
        truncated = try values.decodeIfPresent(Bool.self, forKey: .truncated)
    }
}

private struct PWProjectTreeEnvelope: Decodable {
    let tree: PWProjectTree

    private enum CodingKeys: String, CodingKey { case tree }

    init(from decoder: Decoder) throws {
        let values = try decoder.container(keyedBy: CodingKeys.self)
        if let nested = try values.decodeIfPresent(PWProjectTree.self, forKey: .tree) {
            tree = nested
        } else {
            tree = try PWProjectTree(from: decoder)
        }
    }
}

private struct PWProjectHistoryResponse: Decodable {
    let date: String?
    let project: PWProjectIdentity
    let timeline: [PWTimelineEvent]
    let checkpoints: [PWCheckpoint]
    let tasks: [PWTask]
    let tree: PWProjectTree?
}

private struct PWMutationResponse: Decodable {
    let ok: Bool?
    let id: String?
    let message: String?
    let error: String?
    let checkpoint: PWCheckpoint?
    let task: PWTask?
}

// MARK: - Project workspace pane

final class ProjectWorkspacePane: NSView {
    private enum WorkspaceTab: Int, CaseIterable {
        case overview, timeline, recovery, board, files

        var title: String {
            switch self {
            case .overview: return "Overview"
            case .timeline: return "Timeline"
            case .recovery: return "Recovery"
            case .board: return "Board"
            case .files: return "Files"
            }
        }
    }

    private static let lanes: [(key: String, title: String, color: NSColor)] = [
        ("backlog", "Backlog", Neon.dim),
        ("todo", "To Do", Neon.cyan),
        ("in_progress", "In Progress", Neon.purple),
        ("blocked", "Blocked", Neon.red),
        ("done", "Done", Neon.green),
    ]

    private let projectPopup = NSPopUpButton()
    private let dateLabel = NSTextField(labelWithString: "All dates")
    private let tabControl = NSSegmentedControl()
    private let refreshButton = NSButton()
    private let spinner = NSProgressIndicator()
    private let statusLabel = NSTextField(labelWithString: "")
    private let contentStack = PWTopAlignedStackView()
    private let contentScroll = NSScrollView()

    private var selectedDayISO: String?
    private var projects: [PWProjectSummary] = []
    private var selectedProjectPath: String?
    private var history: PWProjectHistoryResponse?
    private var captainTree: PWProjectTree?
    private var generation = 0
    private var historyGeneration = 0

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        translatesAutoresizingMaskIntoConstraints = false
        wantsLayer = true
        layer?.backgroundColor = NSColor.clear.cgColor
        buildUI()
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) unused") }

    /// Reload projects and the selected workspace for the calendar day.
    /// Passing nil clears the day filter. A preferred path is honored when it
    /// is present in the returned project inventory.
    func reload(day: String?, preferredProject: String? = nil) {
        let cleanDay = day?.trimmingCharacters(in: .whitespacesAndNewlines)
        selectedDayISO = cleanDay?.isEmpty == false ? cleanDay : nil
        dateLabel.stringValue = selectedDayISO.map { "Calendar · \($0)" } ?? "All dates"
        dateLabel.setAccessibilityLabel(
            selectedDayISO.map { "Project history filtered to \($0)" }
                ?? "Project history across all dates"
        )
        generation += 1
        // A previous history/tree request may still be completing while the
        // new day inventory loads. Invalidate it immediately so old evidence
        // can never render beneath the newly selected calendar label.
        historyGeneration += 1
        history = nil
        captainTree = nil
        let request = generation
        setLoading("Loading projects…")
        renderEmpty(
            "Loading projects",
            detail: selectedDayISO.map { "Reading project evidence for \($0)." }
                ?? "Reading project evidence across all dates."
        )
        var args = ["projects"]
        if let selectedDayISO { args += ["--date", selectedDayISO] }
        Backend.decode(args, PWProjectsResponse.self, key: "project-workspace-projects") {
            [weak self] response, error in
            guard let self, request == self.generation else { return }
            guard let response else {
                self.projects = []
                self.selectedProjectPath = nil
                self.history = nil
                self.captainTree = nil
                self.populateProjectChooser(preferred: nil)
                self.renderFailure(
                    "Projects are unavailable",
                    detail: error ?? "The project inventory did not return JSON."
                )
                self.setStatus("project inventory unavailable", busy: false)
                return
            }
            self.projects = response.projects
            let retained = preferredProject ?? self.selectedProjectPath
            self.populateProjectChooser(preferred: retained)
            guard self.selectedProjectPath != nil else {
                self.history = nil
                self.captainTree = nil
                self.renderEmpty(
                    "No projects for this date",
                    detail: self.selectedDayISO.map {
                        "LIST has no Git, AI, checkpoint, or task evidence for \($0)."
                    } ?? "Add or work in a Git project and refresh."
                )
                self.setStatus("0 projects", busy: false)
                return
            }
            self.loadSelectedProject()
        }
    }

    // MARK: UI construction

    private func buildUI() {
        setAccessibilityIdentifier("project-workspace")
        setAccessibilityLabel("Project workspace")

        let title = NSTextField(labelWithString: "Projects")
        title.font = .boldSystemFont(ofSize: 25)
        title.textColor = Neon.text
        let subtitle = NSTextField(wrappingLabelWithString:
            "Git history, timestamped recovery points, tasks, and Captain's read-only file-tree context.")
        subtitle.font = .systemFont(ofSize: 11)
        subtitle.textColor = Neon.dim
        subtitle.maximumNumberOfLines = 2
        let titleColumn = NSStackView(views: [title, subtitle])
        titleColumn.orientation = .vertical
        titleColumn.alignment = .leading
        titleColumn.spacing = 3

        dateLabel.font = .monospacedSystemFont(ofSize: 10, weight: .semibold)
        dateLabel.textColor = Neon.cyan
        dateLabel.identifier = NSUserInterfaceItemIdentifier("project-workspace-date")
        dateLabel.setAccessibilityIdentifier("project-workspace-date")

        projectPopup.target = self
        projectPopup.action = #selector(projectPicked)
        projectPopup.bezelStyle = .rounded
        projectPopup.controlSize = .regular
        projectPopup.identifier = NSUserInterfaceItemIdentifier("project-workspace-project-chooser")
        projectPopup.setAccessibilityIdentifier("project-workspace-project-chooser")
        projectPopup.setAccessibilityLabel("Choose project")
        projectPopup.translatesAutoresizingMaskIntoConstraints = false
        projectPopup.widthAnchor.constraint(greaterThanOrEqualToConstant: 230).isActive = true

        configureButton(refreshButton, title: "Refresh", symbol: "arrow.clockwise",
                        action: #selector(refreshTapped), primary: true,
                        identifier: "project-workspace-refresh")
        let header = NSStackView(views: [titleColumn, NSView(), dateLabel, projectPopup, refreshButton])
        header.orientation = .horizontal
        header.alignment = .centerY
        header.spacing = 10

        tabControl.segmentCount = WorkspaceTab.allCases.count
        tabControl.trackingMode = .selectOne
        tabControl.segmentStyle = .rounded
        for tab in WorkspaceTab.allCases {
            tabControl.setLabel(tab.title, forSegment: tab.rawValue)
            tabControl.setWidth(112, forSegment: tab.rawValue)
        }
        tabControl.selectedSegment = WorkspaceTab.overview.rawValue
        tabControl.target = self
        tabControl.action = #selector(tabChanged)
        tabControl.identifier = NSUserInterfaceItemIdentifier("project-workspace-tabs")
        tabControl.setAccessibilityIdentifier("project-workspace-tabs")
        tabControl.setAccessibilityLabel("Project workspace sections")

        spinner.style = .spinning
        spinner.controlSize = .small
        spinner.isDisplayedWhenStopped = false
        statusLabel.font = .systemFont(ofSize: 10)
        statusLabel.textColor = Neon.dim
        statusLabel.lineBreakMode = .byTruncatingTail
        statusLabel.identifier = NSUserInterfaceItemIdentifier("project-workspace-status")
        statusLabel.setAccessibilityIdentifier("project-workspace-status")
        let tabsRow = NSStackView(views: [tabControl, NSView(), spinner, statusLabel])
        tabsRow.orientation = .horizontal
        tabsRow.alignment = .centerY
        tabsRow.spacing = 8

        contentStack.orientation = .vertical
        contentStack.alignment = .leading
        contentStack.spacing = 12
        contentStack.edgeInsets = NSEdgeInsets(top: 8, left: 4, bottom: 24, right: 12)
        contentStack.translatesAutoresizingMaskIntoConstraints = false
        contentScroll.documentView = contentStack
        contentScroll.hasVerticalScroller = true
        contentScroll.autohidesScrollers = true
        contentScroll.drawsBackground = false
        contentScroll.borderType = .noBorder
        contentStack.widthAnchor.constraint(equalTo: contentScroll.contentView.widthAnchor).isActive = true

        let root = NSStackView(views: [header, tabsRow, contentScroll])
        root.orientation = .vertical
        root.alignment = .leading
        root.spacing = 10
        root.translatesAutoresizingMaskIntoConstraints = false
        addSubview(root)
        NSLayoutConstraint.activate([
            root.topAnchor.constraint(equalTo: topAnchor, constant: 8),
            root.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 8),
            root.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -8),
            root.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -8),
            header.widthAnchor.constraint(equalTo: root.widthAnchor),
            tabsRow.widthAnchor.constraint(equalTo: root.widthAnchor),
            contentScroll.widthAnchor.constraint(equalTo: root.widthAnchor),
        ])
        renderEmpty("Loading projects", detail: "LIST is reading local project evidence.")
    }

    private func configureButton(_ button: NSButton, title: String, symbol: String,
                                 action: Selector, primary: Bool = false,
                                 identifier: String) {
        button.title = title
        button.image = NSImage(systemSymbolName: symbol, accessibilityDescription: title)
        button.imagePosition = .imageLeading
        button.bezelStyle = .rounded
        button.controlSize = .small
        button.contentTintColor = primary ? Neon.cyan : Neon.text
        button.target = self
        button.action = action
        button.identifier = NSUserInterfaceItemIdentifier(identifier)
        button.setAccessibilityIdentifier(identifier)
        button.setAccessibilityLabel(title)
    }

    private func actionButton(_ title: String, symbol: String, action: Selector,
                              identifier: String, primary: Bool = false) -> NSButton {
        let button = NSButton()
        configureButton(button, title: title, symbol: symbol, action: action,
                        primary: primary, identifier: identifier)
        return button
    }

    // MARK: Data loading

    private func populateProjectChooser(preferred: String?) {
        projectPopup.removeAllItems()
        for project in projects {
            projectPopup.addItem(withTitle: project.name)
            projectPopup.lastItem?.representedObject = project.path
            projectPopup.lastItem?.toolTip = project.path
        }
        let selected = projects.first(where: { $0.path == preferred }) ?? projects.first
        selectedProjectPath = selected?.path
        if let selected,
           let index = projects.firstIndex(where: { $0.path == selected.path }) {
            projectPopup.selectItem(at: index)
        }
        projectPopup.isEnabled = !projects.isEmpty
    }

    @objc private func projectPicked() {
        guard let path = projectPopup.selectedItem?.representedObject as? String else { return }
        selectedProjectPath = path
        history = nil
        captainTree = nil
        loadSelectedProject()
    }

    @objc private func refreshTapped() {
        reload(day: selectedDayISO, preferredProject: selectedProjectPath)
    }

    private func loadSelectedProject() {
        guard let path = selectedProjectPath else { return }
        let requestedDay = selectedDayISO
        historyGeneration += 1
        let request = historyGeneration
        setLoading("Loading \((path as NSString).lastPathComponent)…")
        var args = ["project-history", "--project", path]
        if let requestedDay { args += ["--date", requestedDay] }
        Backend.decode(args, PWProjectHistoryResponse.self, key: "project-workspace-history") {
            [weak self] response, error in
            guard let self, request == self.historyGeneration,
                  self.selectedProjectPath == path,
                  self.selectedDayISO == requestedDay else { return }
            guard let response else {
                self.history = nil
                self.renderFailure("Project history is unavailable",
                                   detail: error ?? "No project-history JSON was returned.")
                self.setStatus("project history unavailable", busy: false)
                return
            }
            self.history = response
            if let tree = response.tree { self.captainTree = tree }
            self.renderActiveTab()
            self.setStatus(self.statusSummary(response), busy: false)
            self.loadCaptainTree(projectPath: path, request: request)
        }
    }

    private func loadCaptainTree(projectPath: String, request: Int) {
        Backend.decode(
            ["project-tree", "--project", projectPath],
            PWProjectTreeEnvelope.self,
            key: "project-workspace-tree"
        ) { [weak self] response, _ in
            guard let self, request == self.historyGeneration,
                  self.selectedProjectPath == projectPath else { return }
            if let response { self.captainTree = response.tree }
            let selected = WorkspaceTab(rawValue: self.tabControl.selectedSegment) ?? .overview
            if selected == .overview || selected == .files { self.renderActiveTab() }
        }
    }

    private func statusSummary(_ response: PWProjectHistoryResponse) -> String {
        let date = selectedDayISO.map { " · \($0)" } ?? ""
        return "\(response.timeline.count) events · \(response.checkpoints.count) checkpoints · \(response.tasks.count) tasks\(date)"
    }

    // MARK: Tab rendering

    @objc private func tabChanged() { renderActiveTab() }

    private func renderActiveTab() {
        clearContent()
        guard let history else {
            renderEmpty("Choose a project", detail: "Project history will appear here.")
            return
        }
        switch WorkspaceTab(rawValue: tabControl.selectedSegment) ?? .overview {
        case .overview: renderOverview(history)
        case .timeline: renderTimeline(history)
        case .recovery: renderRecovery(history)
        case .board: renderBoard(history)
        case .files: renderFiles(history)
        }
        DispatchQueue.main.async { [weak self] in
            guard let self else { return }
            self.contentScroll.contentView.scroll(to: .zero)
            self.contentScroll.reflectScrolledClipView(self.contentScroll.contentView)
        }
    }

    private func renderOverview(_ response: PWProjectHistoryResponse) {
        let identity = response.project
        let heading = sectionHeading(identity.name, subtitle: identity.path,
                                     symbol: "folder.fill", color: Neon.cyan)
        addFullWidth(heading)

        let summary = projects.first(where: { $0.path == identity.path })
        let metrics = NSStackView(views: [
            metricCard("\(summary?.commits ?? response.timeline.filter { $0.kind == "git" }.count)",
                       caption: "COMMITS", color: Neon.green),
            metricCard("\(summary?.files_changed ?? response.timeline.compactMap(\.file_path).count)",
                       caption: "FILES CHANGED", color: Neon.cyan),
            metricCard("\(summary?.ai_edits ?? response.timeline.filter { $0.kind.contains("ai") }.count)",
                       caption: "AI EDITS", color: Neon.purple),
            metricCard("\(response.checkpoints.count)", caption: "RECOVERY POINTS", color: Neon.orange),
            metricCard("\(response.tasks.count)", caption: "OPEN TASKS", color: Neon.red),
        ])
        metrics.orientation = .horizontal
        metrics.distribution = .fillEqually
        metrics.spacing = 8
        addFullWidth(metrics)

        let stateTitle = label("CURRENT GIT STATE", size: 10, weight: .semibold, color: Neon.dim)
        let branch = valueLine("Branch", identity.branch ?? "Detached or unborn")
        let head = valueLine("HEAD", identity.head ?? "No commit yet", mono: true)
        let dirty = valueLine("Working tree", identity.dirty == true ? "Uncommitted changes" : "Clean",
                              color: identity.dirty == true ? Neon.orange : Neon.green)
        let activity = valueLine("Last activity", summary?.last_activity ?? "No timestamp reported")
        let stateCard = verticalCard([stateTitle, branch, head, dirty, activity])
        addFullWidth(stateCard)

        addFullWidth(captainContextCard(response))

        let recentTitle = headerRow("RECENT PROJECT EVENTS", trailing: nil)
        addFullWidth(recentTitle)
        if response.timeline.isEmpty {
            addFullWidth(emptyCard("No Git, AI, task, or recovery events were recorded for this selection."))
        } else {
            for event in response.timeline.suffix(6).reversed() {
                addFullWidth(timelineCard(event, compact: true))
            }
        }
    }

    private func captainContextCard(_ response: PWProjectHistoryResponse) -> NSView {
        let title = label("CAPTAIN · READ-ONLY PROJECT CONTEXT", size: 11,
                          weight: .semibold, color: Neon.cyan)
        let badge = label("NO WRITES", size: 9, weight: .bold, color: Neon.green)
        badge.setAccessibilityLabel("Captain context is read only")
        let header = NSStackView(views: [title, NSView(), badge])
        header.orientation = .horizontal
        header.alignment = .centerY
        let explanation = wrapping(
            "Captain can inspect bounded file names, structure, and Git status here. File contents are not loaded and tree inspection cannot modify the project.",
            size: 11, color: Neon.dim
        )
        let tree = captainTree ?? response.tree
        let entries = tree?.entries ?? []
        let treeSummary = label(
            entries.isEmpty ? "No safe tree entries returned."
                : "\(entries.count) root entries" + ((tree?.truncated == true) ? " · bounded result" : ""),
            size: 10, weight: .medium, color: entries.isEmpty ? Neon.orange : Neon.text
        )
        let preview = NSStackView()
        preview.orientation = .vertical
        preview.alignment = .leading
        preview.spacing = 3
        for entry in entries.prefix(12) {
            let icon = entry.kind == "directory" ? "folder.fill" :
                (entry.kind == "symlink" ? "link" : "doc")
            preview.addArrangedSubview(iconLine(icon, text: entry.name,
                                                detail: entry.status, depth: 0))
        }
        let refresh = actionButton("Refresh Tree", symbol: "arrow.clockwise",
                                   action: #selector(refreshCaptainTree),
                                   identifier: "project-workspace-captain-refresh")
        let footer = NSStackView(views: [treeSummary, NSView(), refresh])
        footer.orientation = .horizontal
        footer.alignment = .centerY
        let stack = NSStackView(views: [header, explanation, footer, preview])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 8
        stack.edgeInsets = NSEdgeInsets(top: 13, left: 14, bottom: 13, right: 14)
        for view in [header, explanation, footer, preview] {
            view.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -28).isActive = true
        }
        stack.identifier = NSUserInterfaceItemIdentifier("project-workspace-captain-context")
        stack.setAccessibilityIdentifier("project-workspace-captain-context")
        Neon.card(stack, radius: 10)
        return stack
    }

    @objc private func refreshCaptainTree() {
        guard let path = selectedProjectPath else { return }
        historyGeneration += 1
        let request = historyGeneration
        setLoading("Refreshing Captain tree…")
        Backend.decode(
            ["project-tree", "--project", path], PWProjectTreeEnvelope.self,
            key: "project-workspace-tree"
        ) { [weak self] response, error in
            guard let self, request == self.historyGeneration,
                  self.selectedProjectPath == path else { return }
            if let response {
                self.captainTree = response.tree
                self.renderActiveTab()
                self.setStatus("Captain tree refreshed · read only", busy: false)
            } else {
                self.setStatus(error ?? "Captain tree unavailable", busy: false)
            }
        }
    }

    private func renderTimeline(_ response: PWProjectHistoryResponse) {
        addFullWidth(headerRow(
            selectedDayISO.map { "TIMELINE · \($0)" } ?? "FULL PROJECT TIMELINE",
            trailing: "\(response.timeline.count) events"
        ))
        if response.timeline.isEmpty {
            addFullWidth(emptyCard("No timeline events match this calendar selection."))
            return
        }
        for event in response.timeline.reversed() { addFullWidth(timelineCard(event)) }
    }

    private func timelineCard(_ event: PWTimelineEvent, compact: Bool = false) -> NSView {
        let appearance = eventAppearance(event.kind)
        let icon = NSImageView(image: NSImage(
            systemSymbolName: appearance.symbol, accessibilityDescription: event.kind
        ) ?? NSImage())
        icon.contentTintColor = appearance.color
        icon.translatesAutoresizingMaskIntoConstraints = false
        icon.widthAnchor.constraint(equalToConstant: 22).isActive = true
        icon.heightAnchor.constraint(equalToConstant: 22).isActive = true
        let title = label(event.title, size: 12, weight: .semibold, color: Neon.text)
        title.lineBreakMode = .byTruncatingTail
        let when = label(readableInstant(event.at), size: 9, weight: .regular, color: Neon.dim, mono: true)
        let top = NSStackView(views: [icon, title, NSView(), when])
        top.orientation = .horizontal
        top.alignment = .centerY
        top.spacing = 8
        var rows: [NSView] = [top]
        if !compact, let detail = event.detail, !detail.isEmpty {
            rows.append(wrapping(detail, size: 11, color: Neon.dim))
        }
        if let path = event.file_path, !path.isEmpty {
            rows.append(label(path, size: 9, weight: .regular, color: Neon.cyan, mono: true))
        }
        let metadata = [event.status, event.oid.map { "OID \($0.prefix(12))" }]
            .compactMap { $0 }.filter { !$0.isEmpty }
        if !metadata.isEmpty {
            rows.append(label(metadata.joined(separator: " · "), size: 9,
                              weight: .medium, color: appearance.color, mono: true))
        }
        let stack = verticalCard(rows)
        stack.identifier = NSUserInterfaceItemIdentifier("project-workspace-event-\(safeIdentifier(event.at + event.title))")
        return stack
    }

    private func renderRecovery(_ response: PWProjectHistoryResponse) {
        let create = actionButton("Create Checkpoint", symbol: "camera.on.rectangle",
                                  action: #selector(createCheckpoint),
                                  identifier: "project-workspace-create-checkpoint", primary: true)
        addFullWidth(headerRow("RECOVERY POINTS", trailingView: create))
        let safety = wrapping(
            "Checkpoints are timestamped copies in LIST's private recovery store. Materialize always creates a new folder; this screen never restores over the live project.",
            size: 11, color: Neon.green
        )
        addFullWidth(safety)
        if response.checkpoints.isEmpty {
            addFullWidth(emptyCard("No recovery points yet. Create one before a risky change or Captain action."))
            return
        }
        for checkpoint in response.checkpoints {
            addFullWidth(checkpointCard(checkpoint))
        }
    }

    private func checkpointCard(_ checkpoint: PWCheckpoint) -> NSView {
        let title = label(readableInstant(checkpoint.createdAt), size: 13,
                          weight: .semibold, color: Neon.text)
        let verified = label(checkpoint.verified == true ? "✓ VERIFIED" : "NOT VERIFIED",
                             size: 9, weight: .bold,
                             color: checkpoint.verified == true ? Neon.green : Neon.orange)
        let top = NSStackView(views: [title, NSView(), verified])
        top.orientation = .horizontal
        top.alignment = .centerY
        let identifier = label("ID \(checkpoint.id)", size: 9, weight: .regular,
                               color: Neon.cyan, mono: true)
        let reason = wrapping(checkpoint.reason?.isEmpty == false
            ? checkpoint.reason! : "Checkpoint", size: 11, color: Neon.dim)
        var facts: [String] = []
        if let files = checkpoint.fileCount { facts.append("\(files) files") }
        if let bytes = checkpoint.byteCount { facts.append(formatBytes(bytes)) }
        if let oid = checkpoint.treeOid ?? checkpoint.commitOid {
            facts.append("tree \(oid.prefix(12))")
        }
        let meta = label(facts.joined(separator: " · "), size: 9,
                         weight: .medium, color: Neon.dim, mono: true)
        let verify = actionButton("Verify", symbol: "checkmark.shield",
                                  action: #selector(verifyCheckpoint(_:)),
                                  identifier: "checkpoint-verify:\(checkpoint.id)")
        let materialize = actionButton("Materialize New Folder…", symbol: "folder.badge.plus",
                                       action: #selector(materializeCheckpoint(_:)),
                                       identifier: "checkpoint-materialize:\(checkpoint.id)",
                                       primary: true)
        let actions = NSStackView(views: [verify, materialize, NSView()])
        actions.orientation = .horizontal
        actions.spacing = 7
        let card = verticalCard([top, identifier, reason, meta, actions])
        card.identifier = NSUserInterfaceItemIdentifier("project-workspace-checkpoint-\(safeIdentifier(checkpoint.id))")
        card.setAccessibilityLabel("Recovery checkpoint \(checkpoint.id)")
        return card
    }

    private func renderBoard(_ response: PWProjectHistoryResponse) {
        let add = actionButton("New Task", symbol: "plus",
                               action: #selector(createTask),
                               identifier: "project-workspace-create-task", primary: true)
        addFullWidth(headerRow("PROJECT BOARD", trailingView: add))
        let laneRow = NSStackView()
        laneRow.orientation = .horizontal
        laneRow.alignment = .top
        laneRow.spacing = 10
        laneRow.translatesAutoresizingMaskIntoConstraints = false
        for lane in Self.lanes {
            let tasks = response.tasks.filter { normalizedLane($0.lane) == lane.key }
                .sorted { ($0.position, $0.updated_at) < ($1.position, $1.updated_at) }
            laneRow.addArrangedSubview(boardLane(lane, tasks: tasks))
        }
        let scroll = NSScrollView()
        scroll.documentView = laneRow
        scroll.hasHorizontalScroller = true
        scroll.hasVerticalScroller = false
        scroll.autohidesScrollers = true
        scroll.drawsBackground = false
        scroll.borderType = .noBorder
        scroll.translatesAutoresizingMaskIntoConstraints = false
        laneRow.heightAnchor.constraint(equalTo: scroll.contentView.heightAnchor, constant: -12).isActive = true
        scroll.heightAnchor.constraint(greaterThanOrEqualToConstant: 500).isActive = true
        addFullWidth(scroll)
    }

    private func boardLane(_ lane: (key: String, title: String, color: NSColor),
                           tasks: [PWTask]) -> NSView {
        let name = label(lane.title.uppercased(), size: 10, weight: .bold, color: lane.color)
        let count = label("\(tasks.count)", size: 10, weight: .semibold, color: Neon.dim)
        let header = NSStackView(views: [name, NSView(), count])
        header.orientation = .horizontal
        header.alignment = .centerY
        let stack = PWTopAlignedStackView()
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 7
        stack.edgeInsets = NSEdgeInsets(top: 10, left: 10, bottom: 10, right: 10)
        stack.addArrangedSubview(header)
        header.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -20).isActive = true
        if tasks.isEmpty {
            let empty = label("No tasks", size: 10, weight: .regular, color: Neon.dim)
            stack.addArrangedSubview(empty)
        } else {
            for task in tasks {
                let card = taskCard(task)
                stack.addArrangedSubview(card)
                card.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -20).isActive = true
            }
        }
        stack.translatesAutoresizingMaskIntoConstraints = false
        stack.widthAnchor.constraint(equalToConstant: 220).isActive = true
        stack.heightAnchor.constraint(greaterThanOrEqualToConstant: 470).isActive = true
        stack.identifier = NSUserInterfaceItemIdentifier("project-workspace-lane-\(lane.key)")
        stack.setAccessibilityIdentifier("project-workspace-lane-\(lane.key)")
        Neon.card(stack, radius: 10)
        return stack
    }

    private func taskCard(_ task: PWTask) -> NSView {
        let title = wrapping(task.title, size: 11, color: Neon.text, weight: .semibold)
        var rows: [NSView] = [title]
        if let detail = task.description, !detail.isEmpty {
            rows.append(wrapping(detail, size: 10, color: Neon.dim))
        }
        let popup = NSPopUpButton()
        for lane in Self.lanes {
            popup.addItem(withTitle: lane.title)
            popup.lastItem?.representedObject = lane.key
        }
        let current = normalizedLane(task.lane)
        if let index = Self.lanes.firstIndex(where: { $0.key == current }) {
            popup.selectItem(at: index)
        }
        popup.target = self
        popup.action = #selector(taskLaneChanged(_:))
        popup.controlSize = .small
        popup.identifier = NSUserInterfaceItemIdentifier("task-lane:\(task.id)")
        popup.setAccessibilityIdentifier("project-workspace-task-lane-\(safeIdentifier(task.id))")
        popup.setAccessibilityLabel("Move \(task.title)")
        let archive = actionButton("Archive", symbol: "archivebox",
                                   action: #selector(archiveTask(_:)),
                                   identifier: "task-archive:\(task.id)")
        archive.contentTintColor = Neon.dim
        let actions = NSStackView(views: [popup, NSView(), archive])
        actions.orientation = .horizontal
        actions.alignment = .centerY
        rows.append(actions)
        let card = verticalCard(rows, inset: 9, radius: 8)
        card.identifier = NSUserInterfaceItemIdentifier("project-workspace-task-\(safeIdentifier(task.id))")
        card.setAccessibilityLabel("Task \(task.title)")
        return card
    }

    private func renderFiles(_ response: PWProjectHistoryResponse) {
        let refresh = actionButton("Refresh Tree", symbol: "arrow.clockwise",
                                   action: #selector(refreshCaptainTree),
                                   identifier: "project-workspace-files-refresh", primary: true)
        addFullWidth(headerRow("PROJECT FILE TREE · READ ONLY", trailingView: refresh))
        let tree = captainTree ?? response.tree
        guard let tree, !tree.entries.isEmpty else {
            addFullWidth(emptyCard("No safe project-tree entries were returned."))
            return
        }
        let card = NSStackView()
        card.orientation = .vertical
        card.alignment = .leading
        card.spacing = 3
        card.edgeInsets = NSEdgeInsets(top: 11, left: 12, bottom: 11, right: 12)
        var rendered = 0
        for entry in tree.entries {
            appendTree(entry, depth: 0, to: card, rendered: &rendered, maximum: 300)
            if rendered >= 300 { break }
        }
        if tree.truncated == true || rendered >= 300 {
            card.addArrangedSubview(label("…bounded tree result", size: 10,
                                          weight: .medium, color: Neon.orange))
        }
        card.identifier = NSUserInterfaceItemIdentifier("project-workspace-file-tree")
        card.setAccessibilityIdentifier("project-workspace-file-tree")
        Neon.card(card, radius: 10)
        addFullWidth(card)
    }

    private func appendTree(_ entry: PWTreeEntry, depth: Int, to stack: NSStackView,
                            rendered: inout Int, maximum: Int) {
        guard rendered < maximum else { return }
        rendered += 1
        let symbol = entry.kind == "directory" ? "folder.fill" :
            (entry.kind == "symlink" ? "link" : "doc")
        stack.addArrangedSubview(iconLine(symbol, text: entry.name,
                                          detail: entry.status, depth: depth))
        guard depth < 4 else { return }
        for child in entry.children ?? [] {
            appendTree(child, depth: depth + 1, to: stack,
                       rendered: &rendered, maximum: maximum)
            if rendered >= maximum { break }
        }
    }

    // MARK: Recovery actions

    @objc private func createCheckpoint() {
        guard let project = selectedProjectPath else { return }
        let field = NSTextField(string: "Manual checkpoint from LIST")
        field.frame = NSRect(x: 0, y: 0, width: 320, height: 24)
        let alert = NSAlert()
        alert.messageText = "Create Project Checkpoint"
        alert.informativeText = "LIST will save the current project into its private recovery store without staging or committing on your branch."
        alert.accessoryView = field
        alert.addButton(withTitle: "Create Checkpoint")
        alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        let reason = field.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !reason.isEmpty else { setStatus("checkpoint reason is required", busy: false); return }
        runMutation(
            ["recovery", "create", "--project", project, "--reason", reason],
            key: "project-workspace-recovery",
            progress: "Creating checkpoint…",
            success: "Checkpoint created"
        )
    }

    @objc private func verifyCheckpoint(_ sender: NSButton) {
        guard let project = selectedProjectPath,
              let id = identifierSuffix(sender, prefix: "checkpoint-verify:") else { return }
        runMutation(
            ["recovery", "verify", "--project", project, "--checkpoint", id],
            key: "project-workspace-recovery",
            progress: "Verifying checkpoint…",
            success: "Checkpoint verified"
        )
    }

    @objc private func materializeCheckpoint(_ sender: NSButton) {
        guard let project = selectedProjectPath,
              let id = identifierSuffix(sender, prefix: "checkpoint-materialize:") else { return }
        let panel = NSSavePanel()
        panel.title = "Materialize Recovery into a New Folder"
        panel.prompt = "Create Recovered Folder"
        panel.nameFieldStringValue = "\((project as NSString).lastPathComponent)-recovered-\(id.prefix(8))"
        panel.canCreateDirectories = true
        panel.showsTagField = false
        guard panel.runModal() == .OK, let chosen = panel.url else { return }
        let destination = chosen.standardizedFileURL
        let liveProject = URL(fileURLWithPath: project).standardizedFileURL
        let destinationPath = destination.path
        let livePath = liveProject.path
        guard destinationPath != livePath,
              !destinationPath.hasPrefix(livePath + "/") else {
            setStatus("recovery destination must be outside the live project", busy: false)
            return
        }
        guard !FileManager.default.fileExists(atPath: destinationPath) else {
            setStatus("recovery destination must be a new, nonexistent folder", busy: false)
            return
        }
        var parentIsDirectory: ObjCBool = false
        let parent = destination.deletingLastPathComponent().path
        guard FileManager.default.fileExists(atPath: parent, isDirectory: &parentIsDirectory),
              parentIsDirectory.boolValue else {
            setStatus("recovery destination parent is unavailable", busy: false)
            return
        }
        runMutation(
            ["recovery", "materialize", "--project", project,
             "--checkpoint", id, "--destination", destinationPath],
            key: "project-workspace-recovery",
            progress: "Materializing recovered copy…",
            success: "Recovered copy created at \(destination.lastPathComponent)"
        )
    }

    // MARK: Task actions

    @objc private func createTask() {
        guard let project = selectedProjectPath else { return }
        let field = NSTextField()
        field.placeholderString = "What needs to be done?"
        field.frame = NSRect(x: 0, y: 0, width: 340, height: 24)
        let alert = NSAlert()
        alert.messageText = "New Project Task"
        alert.informativeText = "The task will be added to Backlog."
        alert.accessoryView = field
        alert.addButton(withTitle: "Add Task")
        alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        let title = field.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !title.isEmpty else { setStatus("task title is required", busy: false); return }
        runMutation(
            ["tasks", "create", "--project", project, "--title", title],
            key: "project-workspace-tasks",
            progress: "Creating task…",
            success: "Task created"
        )
    }

    @objc private func taskLaneChanged(_ sender: NSPopUpButton) {
        guard let project = selectedProjectPath,
              let taskID = identifierSuffix(sender, prefix: "task-lane:"),
              let lane = sender.selectedItem?.representedObject as? String else { return }
        runMutation(
            ["tasks", "move", "--project", project, "--task", taskID, "--lane", lane],
            key: "project-workspace-tasks",
            progress: "Moving task…",
            success: "Task moved to \(laneTitle(lane))"
        )
    }

    @objc private func archiveTask(_ sender: NSButton) {
        guard let project = selectedProjectPath,
              let taskID = identifierSuffix(sender, prefix: "task-archive:") else { return }
        let taskName = history?.tasks.first(where: { $0.id == taskID })?.title ?? "this task"
        let alert = NSAlert()
        alert.messageText = "Archive Task?"
        alert.informativeText = "\(taskName) will leave the active board, while its project history remains available."
        alert.alertStyle = .warning
        alert.addButton(withTitle: "Archive")
        alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        runMutation(
            ["tasks", "archive", "--project", project, "--task", taskID],
            key: "project-workspace-tasks",
            progress: "Archiving task…",
            success: "Task archived"
        )
    }

    private func runMutation(_ args: [String], key: String,
                             progress: String, success: String) {
        guard let project = selectedProjectPath else { return }
        setLoading(progress)
        Backend.decode(args, PWMutationResponse.self, key: key) { [weak self] response, error in
            guard let self, self.selectedProjectPath == project else { return }
            let backendError = error ?? response?.error
            guard backendError == nil, response?.ok != false else {
                self.setStatus(backendError ?? response?.message ?? "operation failed", busy: false)
                return
            }
            self.setStatus(response?.message ?? success, busy: false)
            self.loadSelectedProject()
        }
    }

    // MARK: View helpers

    private func clearContent() {
        contentStack.arrangedSubviews.forEach { $0.removeFromSuperview() }
    }

    private func addFullWidth(_ view: NSView) {
        view.translatesAutoresizingMaskIntoConstraints = false
        contentStack.addArrangedSubview(view)
        view.leadingAnchor.constraint(equalTo: contentStack.leadingAnchor, constant: 4).isActive = true
        view.trailingAnchor.constraint(equalTo: contentStack.trailingAnchor, constant: -12).isActive = true
    }

    private func renderEmpty(_ title: String, detail: String) {
        clearContent()
        let icon = NSImageView(image: NSImage(
            systemSymbolName: "folder.badge.questionmark", accessibilityDescription: title
        ) ?? NSImage())
        icon.contentTintColor = Neon.cyan
        icon.translatesAutoresizingMaskIntoConstraints = false
        icon.widthAnchor.constraint(equalToConstant: 34).isActive = true
        icon.heightAnchor.constraint(equalToConstant: 34).isActive = true
        let titleLabel = label(title, size: 15, weight: .semibold, color: Neon.text)
        let detailLabel = wrapping(detail, size: 11, color: Neon.dim)
        addFullWidth(verticalCard([icon, titleLabel, detailLabel], inset: 18))
    }

    private func renderFailure(_ title: String, detail: String) {
        clearContent()
        let titleLabel = label(title, size: 15, weight: .semibold, color: Neon.red)
        let detailLabel = wrapping(detail, size: 11, color: Neon.orange)
        let retry = actionButton("Retry", symbol: "arrow.clockwise",
                                 action: #selector(refreshTapped),
                                 identifier: "project-workspace-retry", primary: true)
        addFullWidth(verticalCard([titleLabel, detailLabel, retry], inset: 18))
    }

    private func setLoading(_ text: String) { setStatus(text, busy: true) }

    private func setStatus(_ text: String, busy: Bool) {
        statusLabel.stringValue = text
        statusLabel.setAccessibilityLabel(text)
        if busy { spinner.startAnimation(nil) } else { spinner.stopAnimation(nil) }
    }

    private func sectionHeading(_ title: String, subtitle: String,
                                symbol: String, color: NSColor) -> NSView {
        let image = NSImageView(image: NSImage(systemSymbolName: symbol,
                                               accessibilityDescription: title) ?? NSImage())
        image.contentTintColor = color
        image.translatesAutoresizingMaskIntoConstraints = false
        image.widthAnchor.constraint(equalToConstant: 26).isActive = true
        image.heightAnchor.constraint(equalToConstant: 26).isActive = true
        let heading = label(title, size: 20, weight: .bold, color: Neon.text)
        let sub = label(subtitle, size: 9, weight: .regular, color: Neon.dim, mono: true)
        sub.lineBreakMode = .byTruncatingMiddle
        sub.toolTip = subtitle
        let words = NSStackView(views: [heading, sub])
        words.orientation = .vertical
        words.alignment = .leading
        words.spacing = 2
        let row = NSStackView(views: [image, words, NSView()])
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 10
        return row
    }

    private func metricCard(_ value: String, caption: String, color: NSColor) -> NSView {
        let number = label(value, size: 20, weight: .bold, color: color, mono: true)
        let title = label(caption, size: 8, weight: .bold, color: Neon.dim)
        let stack = NSStackView(views: [number, title])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 3
        stack.edgeInsets = NSEdgeInsets(top: 11, left: 12, bottom: 10, right: 12)
        Neon.card(stack, radius: 9)
        return stack
    }

    private func verticalCard(_ views: [NSView], inset: CGFloat = 12,
                              radius: CGFloat = 10) -> NSStackView {
        let stack = NSStackView(views: views)
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 6
        stack.edgeInsets = NSEdgeInsets(top: inset, left: inset, bottom: inset, right: inset)
        for view in views {
            view.widthAnchor.constraint(lessThanOrEqualTo: stack.widthAnchor,
                                        constant: -(inset * 2)).isActive = true
        }
        Neon.card(stack, radius: radius)
        return stack
    }

    private func emptyCard(_ text: String) -> NSView {
        verticalCard([wrapping(text, size: 11, color: Neon.dim)], inset: 16)
    }

    private func headerRow(_ title: String, trailing: String?) -> NSView {
        let trailingLabel = trailing.map {
            label($0, size: 10, weight: .medium, color: Neon.dim)
        }
        return headerRow(title, trailingView: trailingLabel)
    }

    private func headerRow(_ title: String, trailingView: NSView?) -> NSView {
        let heading = label(title, size: 10, weight: .bold, color: Neon.dim)
        var views: [NSView] = [heading, NSView()]
        if let trailingView { views.append(trailingView) }
        let row = NSStackView(views: views)
        row.orientation = .horizontal
        row.alignment = .centerY
        return row
    }

    private func valueLine(_ name: String, _ value: String, mono: Bool = false,
                           color: NSColor = Neon.text) -> NSView {
        let key = label(name.uppercased(), size: 9, weight: .semibold, color: Neon.dim)
        key.translatesAutoresizingMaskIntoConstraints = false
        key.widthAnchor.constraint(equalToConstant: 105).isActive = true
        let valueLabel = label(value, size: 11, weight: .medium, color: color, mono: mono)
        valueLabel.lineBreakMode = .byTruncatingMiddle
        let row = NSStackView(views: [key, valueLabel, NSView()])
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 8
        return row
    }

    private func iconLine(_ symbol: String, text: String, detail: String?, depth: Int) -> NSView {
        let indent = NSView()
        indent.translatesAutoresizingMaskIntoConstraints = false
        indent.widthAnchor.constraint(equalToConstant: CGFloat(depth * 18)).isActive = true
        let icon = NSImageView(image: NSImage(systemSymbolName: symbol,
                                              accessibilityDescription: text) ?? NSImage())
        icon.contentTintColor = symbol.contains("folder") ? Neon.cyan : Neon.dim
        icon.translatesAutoresizingMaskIntoConstraints = false
        icon.widthAnchor.constraint(equalToConstant: 14).isActive = true
        icon.heightAnchor.constraint(equalToConstant: 14).isActive = true
        let name = label(text, size: 10, weight: .medium, color: Neon.text, mono: true)
        name.lineBreakMode = .byTruncatingMiddle
        var views: [NSView] = [indent, icon, name, NSView()]
        if let detail, !detail.isEmpty, detail != "clean" {
            views.append(label(detail.uppercased(), size: 8, weight: .bold,
                               color: statusColor(detail)))
        }
        let row = NSStackView(views: views)
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 6
        row.setAccessibilityLabel("\(text)\(detail.map { ", \($0)" } ?? "")")
        return row
    }

    private func label(_ text: String, size: CGFloat, weight: NSFont.Weight,
                       color: NSColor, mono: Bool = false) -> NSTextField {
        let field = NSTextField(labelWithString: text)
        field.font = mono ? .monospacedSystemFont(ofSize: size, weight: weight)
            : .systemFont(ofSize: size, weight: weight)
        field.textColor = color
        return field
    }

    private func wrapping(_ text: String, size: CGFloat, color: NSColor,
                          weight: NSFont.Weight = .regular) -> NSTextField {
        let field = NSTextField(wrappingLabelWithString: text)
        field.font = .systemFont(ofSize: size, weight: weight)
        field.textColor = color
        field.maximumNumberOfLines = 0
        return field
    }

    private func eventAppearance(_ kind: String) -> (symbol: String, color: NSColor) {
        let low = kind.lowercased()
        if low.contains("checkpoint") || low.contains("recovery") {
            return ("camera.on.rectangle", Neon.orange)
        }
        if low.contains("task") { return ("rectangle.3.group", Neon.purple) }
        if low.contains("ai") { return ("sparkles", Neon.pink) }
        if low.contains("build") { return ("hammer", Neon.orange) }
        if low.contains("file") { return ("doc", Neon.cyan) }
        return ("point.topleft.down.curvedto.point.bottomright.up", Neon.green)
    }

    private func statusColor(_ status: String) -> NSColor {
        let low = status.lowercased()
        if low.contains("conflict") || low.contains("block") { return Neon.red }
        if low.contains("untracked") || low.contains("dirty") || low.contains("modif") {
            return Neon.orange
        }
        if low.contains("add") || low.contains("done") || low.contains("verified") {
            return Neon.green
        }
        return Neon.dim
    }

    private func readableInstant(_ raw: String) -> String {
        guard !raw.isEmpty else { return "Unknown time" }
        return String(raw.prefix(19)).replacingOccurrences(of: "T", with: " ")
    }

    private func formatBytes(_ count: Int) -> String {
        ByteCountFormatter.string(fromByteCount: Int64(count), countStyle: .file)
    }

    private func normalizedLane(_ lane: String) -> String {
        lane == "doing" ? "in_progress" : lane
    }

    private func laneTitle(_ lane: String) -> String {
        Self.lanes.first(where: { $0.key == normalizedLane(lane) })?.title ?? lane
    }

    private func identifierSuffix(_ view: NSView, prefix: String) -> String? {
        guard let raw = view.identifier?.rawValue, raw.hasPrefix(prefix) else { return nil }
        return String(raw.dropFirst(prefix.count))
    }

    private func safeIdentifier(_ raw: String) -> String {
        raw.map { $0.isLetter || $0.isNumber ? String($0) : "-" }.joined()
    }
}

private final class PWTopAlignedStackView: NSStackView {
    override var isFlipped: Bool { true }
}
