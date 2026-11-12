import AppKit
import Darwin

private struct AutopilotStatus: Decodable {
    struct Source: Decodable {
        let id: String
        let label: String
        let state: String
        let detail: String
        let updated_at: String?
    }
    struct Work: Decodable {
        let id: String
        let title: String
        let detail: String
        let source: String
        let state: String
        let updated_at: String?
    }
    struct Capabilities: Decodable {
        let observe: Bool
        let propose: Bool
        let execute: Bool
        let desktop: Bool
    }
    struct Heartbeat: Decodable {
        let state: String
        let updated_at: String?
        let age_seconds: Double?
        let detail: String
    }
    let schema_version: Int
    let generated_at: String
    let project_root: String
    let mode: String
    let summary: String
    let sources: [Source]
    let current_work: [Work]
    let next_actions: [Work]
    let recent_activity: [Work]
    let blockers: [String]
    let capabilities: Capabilities
    let heartbeat: Heartbeat?
    let suggestion_drafts: OptionalSuggestionDraftPlans?
}

private struct SuggestionDraftPlans: Decodable {
    struct Draft: Decodable {
        let state, profile, detail: String
        let source_project_id, source_proposal_id, source_record_sha256: String
        let mission_id, packet, goal_digest, prepared_at: String?
        let accepted, executable: Bool
    }
    struct Item: Decodable {
        let project_id, proposal_id, record_sha256, title, review_state: String
        let changed: Bool
        let draft: Draft
        let draft_observation: OptionalDraftObservation?

        var valid: Bool {
            let root = NSHomeDirectory() + "/Library/Application Support/BuildRoulette/Missions/"
            guard SuggestionDraftPlans.digest(project_id), SuggestionDraftPlans.digest(record_sha256),
                  proposal_id.hasPrefix("list-proposal:"),
                  SuggestionDraftPlans.digest(String(proposal_id.dropFirst("list-proposal:".count))),
                  ["pending", "reviewed"].contains(review_state), !changed || review_state == "pending",
                  title.utf8.count <= 2048, draft.detail.utf8.count <= 2048,
                  draft.profile == "list-investigation-v1", ["prepared", "needs_review"].contains(draft.state),
                  !draft.accepted, !draft.executable,
                  draft.source_project_id == project_id, draft.source_proposal_id == proposal_id,
                  draft.source_record_sha256 == record_sha256,
                  let mission = draft.mission_id, mission.hasPrefix("APP-"),
                  let uuid = UUID(uuidString: String(mission.dropFirst(4))), mission == "APP-" + uuid.uuidString,
                  draft.packet == root + mission, let goal = draft.goal_digest, SuggestionDraftPlans.digest(goal) else { return false }
            return draft.state == "prepared" ? draft.prepared_at.flatMap(SuggestionDraftPlans.date) != nil : draft.prepared_at == nil
        }
    }
    let schema_version, displayed, omitted: Int
    let authority, observed_at, project_path: String
    let accepted, executable: Bool
    let items: [Item]

    func valid(projectRoot: String) -> Bool {
        guard let observed = Self.date(observed_at), observed <= Date() else { return false }
        return schema_version == 1 && authority == "advisory" && !accepted && !executable
            && project_path == projectRoot && items.count <= 6 && displayed == items.count
            && (0...18).contains(omitted) && (omitted == 0 || displayed == 6)
            && Self.date(observed_at) != nil && items.allSatisfy { $0.valid }
            && Set(items.map { $0.project_id }).count <= 1
            && Set(items.map { $0.proposal_id }).count == items.count
            && items.allSatisfy { $0.draft.prepared_at.flatMap(Self.date).map { $0 <= observed } ?? ($0.draft.state != "prepared") }
    }

    static func digest(_ text: String) -> Bool {
        text.utf8.count == 64 && text.utf8.allSatisfy { (48...57).contains($0) || (97...102).contains($0) }
    }

    static func date(_ text: String) -> Date? {
        guard text.utf8.count <= 64 else { return nil }
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let value = formatter.date(from: text) { return value }
        formatter.formatOptions = [.withInternetDateTime]
        return formatter.date(from: text)
    }
}

private struct DraftObservation: Decodable {
    struct Stage: Decodable {
        let id: Int
        let title, role, objective: String
        let required_reports: [String]
    }
    let schema_version: Int
    let state: String
    let accepted, executable: Bool
    let mission_id, goal_digest, packet, observed_at: String?
    let stages: [Stage]?
    let state_verified: Bool?
    let saved_status: String?
    let current_stage: Int?
    let completed_stage_ids: [Int]?
    let start_status, start_detail, execution_preflight: String?

    func valid(draft: SuggestionDraftPlans.Draft, snapshotAt: String) -> Bool {
        let titles = ["Inspect the suggested work", "Assess the evidence", "Propose the next action"]
        let roles = ["Planner", "Architect", "Planner"]
        let reports = [["PLAN.md", "HANDOFF.md"], ["REVIEW.md", "HANDOFF.md"], ["ACTION_PLAN.md", "HANDOFF.md"]]
        guard schema_version == 1, state == "reported", !accepted, !executable, draft.state == "prepared",
              mission_id == draft.mission_id, goal_digest == draft.goal_digest, packet == draft.packet,
              let wire = observed_at, let observed = SuggestionDraftPlans.date(wire),
              let snapshot = SuggestionDraftPlans.date(snapshotAt), observed <= snapshot, snapshot <= Date(),
              (0...60).contains(Date().timeIntervalSince(observed)),
              execution_preflight == "not_checked", let verified = state_verified,
              let start = start_status,
              ["unavailable", "needs_review", "worker_offline", "worker_busy", "queued", "running", "completed", "awaiting_start"].contains(start),
              let detail = start_detail, !detail.isEmpty, detail.utf8.count <= 512,
              let stages = stages, stages.count == 3, let completed = completed_stage_ids,
              completed.count <= 3, completed == Array(0..<completed.count) else { return false }
        for (index, stage) in stages.enumerated() {
            guard stage.id == index, stage.title == titles[index], stage.role == roles[index],
                  stage.required_reports == reports[index], !stage.objective.isEmpty,
                  stage.objective.utf8.count <= 2048 else { return false }
        }
        if verified {
            guard let current = current_stage, (0...3).contains(current), completed == Array(0..<current),
                  let status = saved_status,
                  ["idle", "preflighting", "running", "pausing", "paused", "stopping", "stopped", "completed", "failed"].contains(status),
                  (status == "completed") == (current == 3) else { return false }
        } else if saved_status != nil || current_stage != nil || !completed.isEmpty || start != "needs_review" {
            return false
        }
        if start == "completed" && saved_status != "completed" { return false }
        if start == "running" && !["preflighting", "running", "pausing", "stopping"].contains(saved_status ?? "") { return false }
        if ["queued", "awaiting_start"].contains(start) && !["idle", "paused", "stopped", "failed"].contains(saved_status ?? "") { return false }
        return true
    }
}

/// Optional plan/progress failures stay local; worker and project status survive.
private struct OptionalDraftObservation: Decodable {
    let value: DraftObservation?
    init(from decoder: Decoder) throws { value = try? DraftObservation(from: decoder) }
}

private struct OptionalSuggestionDraftPlans: Decodable {
    let value: SuggestionDraftPlans?
    init(from decoder: Decoder) throws { value = try? SuggestionDraftPlans(from: decoder) }
}

private struct WorkerRecoveryReview: Decodable {
    struct Action: Decodable {
        let action_id, claim_id, mission_id, scope, operation, state: String
        let original_record_sha256, action_policy_sha256, marker_state, explanation: String
        let receipt_verified: Bool
        let receipt_code, path, expected_sha256: String?
    }
    let schema_version: Int
    let kind, state, authority, summary: String
    let executable, accepted: Bool
    let observed_at: String?
    let unresolved_actions, omitted_actions: Int?
    let actions: [Action]
    let limitations, next_steps: [String]

    var valid: Bool {
        guard schema_version == 1, kind == "list-worker-recovery-review", authority == "advisory",
              !executable, !accepted, summary.utf8.count <= 1024,
              actions.count <= 16, limitations.count <= 8, next_steps.count <= 8,
              (limitations + next_steps).allSatisfy({ $0.utf8.count <= 2048 }) else { return false }
        if state == "unavailable" {
            return actions.isEmpty && unresolved_actions == nil && omitted_actions == nil
        }
        guard state == "runtime_reported", let count = unresolved_actions, (0...4096).contains(count),
              omitted_actions == max(0, count - 16), actions.count == min(count, 16), observed_at != nil else { return false }
        return actions.allSatisfy {
            UUID(uuidString: $0.action_id) != nil && UUID(uuidString: $0.claim_id) != nil
                && ["reserved", "dispatched", "unknown"].contains($0.state)
                && ["consumed", "revoked", "absent", "unverified"].contains($0.marker_state)
                && $0.explanation.utf8.count <= 2048 && ($0.path?.utf8.count ?? 0) <= 8192
        }
    }
}

/// Optional malformed review data must not hide the independent worker heartbeat.
private struct OptionalWorkerRecoveryReview: Decodable {
    let value: WorkerRecoveryReview?
    init(from decoder: Decoder) throws { value = try? WorkerRecoveryReview(from: decoder) }
}

private struct WorkerObservation: Decodable {
    struct Heartbeat: Decodable {
        let state: String
        let updated_at: String?
        let detail: String?
    }
    let schema_version: Int
    let kind: String
    let generated_at: String
    let authority: String
    let executable: Bool
    let accepted: Bool
    let project_scope: String?
    let state: String
    let attention_required: Bool
    let summary: String
    let heartbeat: Heartbeat
    let sources: [AutopilotStatus.Source]
    let blockers: [String]
    let current_work: [AutopilotStatus.Work]
    let next_actions: [AutopilotStatus.Work]
    let recent_activity: [AutopilotStatus.Work]
    let recovery_review: OptionalWorkerRecoveryReview?

    var valid: Bool {
        schema_version == 1 && kind == "list-worker-observation" && authority == "advisory"
            && !executable && !accepted && project_scope == nil
            && ["idle", "working", "stopping", "unknown", "unavailable"].contains(state)
            && sources.count <= 32 && blockers.count <= 32
            && current_work.count <= 12 && next_actions.count <= 12 && recent_activity.count <= 12
    }

    var fresh: Bool {
        guard heartbeat.state == "fresh", let text = heartbeat.updated_at else { return false }
        let formatter = ISO8601DateFormatter()
        formatter.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        var date = formatter.date(from: text)
        if date == nil {
            formatter.formatOptions = [.withInternetDateTime]
            date = formatter.date(from: text)
        }
        guard let date = date else { return false }
        return (0...20).contains(Date().timeIntervalSince(date))
    }
}

private final class AutopilotDocumentView: NSView {
    override var isFlipped: Bool { true }
}

/// The header opens a read-only view of host-reported work and suggestions.
/// Configured suggestion mode never stands in for an execution heartbeat.
final class AutopilotController: NSObject, NSPopoverDelegate {
    static let shared = AutopilotController()
    var onStatus: ((String, Bool) -> Void)?
    /// Set only to the known installed application; opening the panel never launches it.
    var buildRouletteURL: URL? = URL(fileURLWithPath:
        NSHomeDirectory() + "/FortuneWheel/dist/FortuneWheel.app", isDirectory: true)

    private let projectRoot = "/Volumes/PRO-G40/kist-loops"
    private let requestKey = "list-autopilot-status"
    private let workerRequestKey = "list-autopilot-worker-status"
    private let button = NSButton()
    private let popover = NSPopover()
    private let content = NSStackView()
    private let scroll = NSScrollView()
    private let summaryLabel = NSTextField(wrappingLabelWithString: "Loading Kist status…")
    private let suggestionButton = NSButton()
    private let rouletteButton = NSButton()
    private var pollTimer: Timer?
    private var requestTimeout: DispatchWorkItem?
    private var requestID = 0
    private var refreshing = false
    private var toggling = false
    private var didBuild = false
    private var snapshot: AutopilotStatus?
    private var lastError: String?
    private var workerSnapshot: WorkerObservation?
    private var workerError: String?
    private var workerRequestID = 0
    private var workerRefreshing = false
    private var workerTimeout: DispatchWorkItem?
    private var panelWidth: NSLayoutConstraint?
    private var panelHeight: NSLayoutConstraint?
    private var viewportMinimum: NSLayoutConstraint?
    private var showingRecoveryReview = false
    private var showingDraftPlans = false

    private var cliPath: String { NSHomeDirectory() + "/bin/list-autopilot" }
    private var configPath: String { NSHomeDirectory() + "/.list/autopilot/config.json" }

    private var suggestionsEnabled: Bool {
        guard let info = try? FileManager.default.attributesOfItem(atPath: configPath),
              ((info[.size] as? NSNumber)?.intValue ?? Int.max) <= 65_536,
              let data = FileManager.default.contents(atPath: configPath),
              let obj = try? JSONSerialization.jsonObject(with: data) as? [String: Any]
        else { return false }
        return (obj["mode"] as? String) == "suggest"
    }

    func makeButton() -> NSButton {
        if !didBuild {
            didBuild = true
            button.imagePosition = .imageLeading
            button.bezelStyle = .rounded
            button.controlSize = .regular
            button.target = self
            button.action = #selector(pressed)
            button.translatesAutoresizingMaskIntoConstraints = false
            button.heightAnchor.constraint(equalToConstant: 30).isActive = true
            buildPopover()
        }
        applyAppearance()
        return button
    }

    private func applyAppearance() {
        let mode = snapshot?.mode
        // The entry point names the feature, not an unverified running worker.
        button.title = workerSnapshot?.attention_required == true ? "Autopilot · Needs review" : "Autopilot"
        button.image = NSImage(systemSymbolName: "waveform.path.ecg",
                               accessibilityDescription: "Kist heartbeat and work")
        button.contentTintColor = lastError != nil || workerError != nil || mode == "blocked"
            || workerSnapshot?.attention_required == true ? Neon.orange : Neon.cyan
        button.toolTip = "Open Kist's heartbeat, current work, plans, and suggestions. Opening this panel does not start work."
        suggestionButton.title = suggestionsEnabled ? "Pause suggestions" : "Resume suggestions"
        suggestionButton.isEnabled = !toggling && FileManager.default.isExecutableFile(atPath: cliPath)
        suggestionButton.toolTip = "Controls the suggestion-only terminal hook. It does not send commands or enable autonomous execution."
        rouletteButton.isEnabled = installedBuildRoulette != nil
    }

    private func buildPopover() {
        let controller = NSViewController()
        let root = NSView(frame: NSRect(x: 0, y: 0, width: 620, height: 720))
        root.wantsLayer = true
        root.layer?.backgroundColor = Neon.panel.cgColor
        controller.view = root
        let title = label("Kist in LIST", size: 21, weight: .semibold)
        summaryLabel.font = .systemFont(ofSize: 12)
        summaryLabel.textColor = Neon.dim
        summaryLabel.maximumNumberOfLines = 4
        let project = label(projectRoot, size: 10, color: Neon.dim)
        project.lineBreakMode = .byTruncatingMiddle
        let boundary = label("Kist observes and proposes · automatic Kist execution off", size: 11, color: Neon.orange)
        suggestionButton.target = self
        suggestionButton.action = #selector(toggleSuggestions)
        suggestionButton.bezelStyle = .rounded
        rouletteButton.title = "Open Build Roulette"
        rouletteButton.target = self
        rouletteButton.action = #selector(openBuildRoulette)
        rouletteButton.bezelStyle = .rounded
        rouletteButton.toolTip = "Open the existing Build Roulette app. Its own controls start a run."
        let refreshButton = NSButton(title: "Refresh", target: self, action: #selector(refreshPressed))
        refreshButton.bezelStyle = .rounded
        let actions = NSStackView(views: [suggestionButton, rouletteButton, refreshButton])
        actions.orientation = .horizontal
        actions.spacing = 8

        scroll.hasVerticalScroller = true
        scroll.drawsBackground = false
        scroll.borderType = .noBorder
        let document = AutopilotDocumentView()
        content.orientation = .vertical
        content.alignment = .leading
        content.spacing = 10
        content.translatesAutoresizingMaskIntoConstraints = false
        document.addSubview(content)
        scroll.documentView = document

        let header = NSStackView(views: [title, summaryLabel, project, boundary, actions])
        header.orientation = .vertical
        header.alignment = .leading
        header.spacing = 8
        header.translatesAutoresizingMaskIntoConstraints = false
        scroll.translatesAutoresizingMaskIntoConstraints = false
        document.translatesAutoresizingMaskIntoConstraints = false
        root.addSubview(header)
        root.addSubview(scroll)
        // NSPopover uses the controller view's fitting size. A scroll view has
        // no intrinsic height, so contentSize alone let this entire viewport
        // collapse beneath the header. Bind the actual view and its viewport.
        panelWidth = root.widthAnchor.constraint(equalToConstant: 620)
        panelHeight = root.heightAnchor.constraint(equalToConstant: 720)
        viewportMinimum = scroll.heightAnchor.constraint(greaterThanOrEqualToConstant: 280)
        viewportMinimum?.priority = .defaultHigh
        panelWidth?.isActive = true
        panelHeight?.isActive = true
        viewportMinimum?.isActive = true
        NSLayoutConstraint.activate([
            header.topAnchor.constraint(equalTo: root.topAnchor, constant: 18),
            header.leadingAnchor.constraint(equalTo: root.leadingAnchor, constant: 18),
            header.trailingAnchor.constraint(equalTo: root.trailingAnchor, constant: -18),
            summaryLabel.widthAnchor.constraint(equalTo: header.widthAnchor),
            project.widthAnchor.constraint(equalTo: header.widthAnchor),
            scroll.topAnchor.constraint(equalTo: header.bottomAnchor, constant: 16),
            scroll.leadingAnchor.constraint(equalTo: root.leadingAnchor, constant: 18),
            scroll.trailingAnchor.constraint(equalTo: root.trailingAnchor, constant: -12),
            scroll.bottomAnchor.constraint(equalTo: root.bottomAnchor, constant: -14),
            document.widthAnchor.constraint(equalTo: scroll.contentView.widthAnchor),
            content.topAnchor.constraint(equalTo: document.topAnchor),
            content.leadingAnchor.constraint(equalTo: document.leadingAnchor),
            content.trailingAnchor.constraint(equalTo: document.trailingAnchor, constant: -8),
            content.bottomAnchor.constraint(equalTo: document.bottomAnchor, constant: -10),
        ])
        popover.contentViewController = controller
        controller.preferredContentSize = NSSize(width: 620, height: 720)
        popover.contentSize = NSSize(width: 620, height: 720)
        popover.behavior = .transient
        popover.delegate = self
    }

    @objc private func pressed() {
        if popover.isShown {
            popover.performClose(nil)
            return
        }
        sizePanelForScreen()
        popover.show(relativeTo: button.bounds, of: button, preferredEdge: .maxY)
        render()
        refresh()
        pollTimer?.invalidate()
        pollTimer = Timer.scheduledTimer(withTimeInterval: 5, repeats: true) { [weak self] _ in
            self?.refresh()
        }
    }

    private func sizePanelForScreen() {
        let screen = button.window?.screen ?? NSScreen.main
        let available = screen?.visibleFrame.size ?? NSSize(width: 900, height: 900)
        let size = NSSize(width: min(620, max(320, available.width - 60)),
                          height: min(720, max(360, available.height - 140)))
        panelWidth?.constant = size.width
        panelHeight?.constant = size.height
        viewportMinimum?.constant = min(280, max(120, size.height - 300))
        popover.contentViewController?.preferredContentSize = size
        popover.contentViewController?.view.setFrameSize(size)
        popover.contentSize = size
        popover.contentViewController?.view.layoutSubtreeIfNeeded()
    }

    func popoverDidClose(_ notification: Notification) {
        showingRecoveryReview = false
        pollTimer?.invalidate()
        pollTimer = nil
        requestTimeout?.cancel()
        requestTimeout = nil
        requestID += 1
        refreshing = false
        Backend.cancel(requestKey)
        workerTimeout?.cancel()
        workerTimeout = nil
        workerRequestID += 1
        workerRefreshing = false
        Backend.cancel(workerRequestKey)
        workerSnapshot = nil
        workerError = nil
        snapshot = nil
        lastError = nil
        applyAppearance()
    }

    @objc private func refreshPressed() { refresh() }

    private func refresh() {
        guard popover.isShown else { return }
        // Separate processes and request keys keep project storage failures from
        // hiding the worker. Re-render also expires an old heartbeat while waiting.
        render()
        refreshWorker()
        refreshProject()
    }

    private func refreshWorker() {
        guard popover.isShown, !workerRefreshing else { return }
        workerRefreshing = true
        workerRequestID += 1
        let request = workerRequestID
        let timeout = DispatchWorkItem { [weak self] in
            guard let self = self, self.workerRequestID == request, self.workerRefreshing else { return }
            self.workerRequestID += 1
            self.workerRefreshing = false
            Backend.cancel(self.workerRequestKey)
            self.workerSnapshot = nil
            self.workerError = "Worker status timed out. Current work is unknown."
            self.render()
        }
        workerTimeout = timeout
        DispatchQueue.main.asyncAfter(deadline: .now() + 12, execute: timeout)
        Backend.decode(["autopilot", "worker-status", "--json"], WorkerObservation.self,
                       key: workerRequestKey) { [weak self] result, error in
            guard let self = self, self.workerRequestID == request, self.popover.isShown else { return }
            self.workerTimeout?.cancel()
            self.workerTimeout = nil
            self.workerRefreshing = false
            if let value = result, value.valid {
                self.workerSnapshot = value
                self.workerError = nil
            } else {
                self.workerSnapshot = nil
                self.workerError = "Worker status unavailable. " + String((error ?? "The response was not recognized.").prefix(180))
            }
            self.render()
        }
    }

    private func refreshProject() {
        guard popover.isShown, !refreshing else { return }
        refreshing = true
        requestID += 1
        let request = requestID
        let timeout = DispatchWorkItem { [weak self] in
            guard let self = self, self.requestID == request, self.refreshing else { return }
            self.requestID += 1
            self.refreshing = false
            Backend.cancel(self.requestKey)
            self.lastError = "Project status timed out. Worker status is checked independently."
            self.render()
        }
        requestTimeout = timeout
        DispatchQueue.main.asyncAfter(deadline: .now() + 12, execute: timeout)
        Backend.decode(["autopilot", "status", "--project", projectRoot, "--json"],
                       AutopilotStatus.self, key: requestKey) { [weak self] result, error in
            guard let self = self, self.requestID == request, self.popover.isShown else { return }
            self.requestTimeout?.cancel()
            self.requestTimeout = nil
            self.refreshing = false
            if let value = result, value.schema_version == 1,
               value.project_root == self.projectRoot,
               ["off", "observe", "blocked"].contains(value.mode),
               !value.capabilities.execute, !value.capabilities.desktop {
                self.snapshot = value
                self.lastError = nil
            } else {
                self.lastError = "Kist status unavailable. " + String((error ?? "The status response was not recognized.").prefix(180))
            }
            self.render()
        }
    }

    private func render() {
        applyAppearance()
        let offset = scroll.contentView.bounds.origin
        for view in content.arrangedSubviews {
            content.removeArrangedSubview(view)
            view.removeFromSuperview()
        }
        let global = workerSnapshot
        let project = lastError == nil ? snapshot : nil
        if let global = global {
            summaryLabel.stringValue = global.fresh ? global.summary :
                (global.attention_required ? "Recovery review required. Worker liveness is unverified." :
                    "Worker liveness is unverified. Current work is unknown.")
            addSection(global.fresh ? "Worker heartbeat · fresh" : "Worker heartbeat · unverified",
                       text: (global.fresh ? global.heartbeat.detail : nil) ??
                        "No fresh, matching worker heartbeat is available.")
            if let action = global.sources.first(where: { $0.id == "worker-current-action" }) {
                addSection(action.state == "review_required" || !global.fresh ? "Action requiring review" : "Reported host action",
                           text: action.detail + timeSuffix(action.updated_at))
            }
        } else {
            summaryLabel.stringValue = workerError ?? "Reading independent worker status…"
            addSection("Worker status unavailable", text: workerError ?? "No current work has been verified yet.")
        }
        var work = global?.fresh == true ? (global?.current_work ?? []) : []
        work += (project?.current_work ?? []).filter { $0.source != "Build Roulette worker" }
        addWork("Current work", uniqueWork(work), empty: global?.fresh == true && global?.state == "idle" ?
                    "Worker is idle; no active mission is reported." : "No active work has been verified.")
        addWork("Next actions", uniqueWork((global?.next_actions ?? []) + (project?.next_actions ?? [])),
                empty: "No next action is reported. Saved plans do not authorize execution.")
        addDraftPlans(project, global: global)
        if global != nil { addRecoveryReview(global) }
        var seenBlockers = Set<String>()
        let blockers = ((global?.blockers ?? []) + (project?.blockers ?? []).filter { !$0.hasPrefix("Worker ") })
            .filter { seenBlockers.insert($0).inserted }
        if !blockers.isEmpty {
            addSection("Needs attention", text: blockers.prefix(12).map { "• " + String($0.prefix(400)) }.joined(separator: "\n"))
        }
        if let error = lastError {
            addSection("Project status unavailable", text: error + " Global worker information above remains independent.")
        } else if let project = project {
            addSection("Project status", text: project.summary)
        } else {
            addSection("Project status", text: "Reading the selected project's saved plan and observations…")
        }
        var seenSources = Set<String>()
        let sources = ((global?.sources ?? []) + (project?.sources ?? []).filter { !$0.id.hasPrefix("worker-") })
            .filter { seenSources.insert($0.id).inserted }
        addHeading("Source status")
        for source in sources.prefix(24) {
            addRow(title: source.label + " · " + displayState(source.state),
                   detail: source.detail, footnote: source.updated_at.map { "Updated " + $0 })
        }
        if sources.count > 24 { addText("\(sources.count - 24) additional source reports omitted from this panel.", color: Neon.dim) }
        if sources.isEmpty { addText("No source status is available. Coverage is unknown.", color: Neon.dim) }
        addWork("Recent activity", uniqueWork((global?.recent_activity ?? []) + (project?.recent_activity ?? [])),
                empty: "No recent outcome is recorded.")
        if let checked = global?.generated_at {
            addText("Worker checked \(checked) · worker and project refresh separately every 5 seconds while open",
                    color: Neon.dim, size: 10)
        }
        popover.contentViewController?.view.layoutSubtreeIfNeeded()
        scroll.contentView.scroll(to: NSPoint(x: 0, y: min(offset.y, max(0, content.bounds.height - scroll.contentView.bounds.height))))
        scroll.reflectScrolledClipView(scroll.contentView)
    }

    private func uniqueWork(_ items: [AutopilotStatus.Work]) -> [AutopilotStatus.Work] {
        var seen = Set<String>()
        return items.filter { seen.insert($0.id).inserted }
    }

    @objc private func toggleRecoveryReview() {
        showingRecoveryReview.toggle()
        render()
    }

    @objc private func toggleDraftPlans() {
        showingDraftPlans.toggle()
        render()
    }

    private func addDraftPlans(_ project: AutopilotStatus?, global: WorkerObservation?) {
        guard let optional = project?.suggestion_drafts else { return }
        let disclosure = NSButton(title: showingDraftPlans ? "Hide investigation plans" : "Prepared investigation plan",
                                  target: self, action: #selector(toggleDraftPlans))
        disclosure.bezelStyle = .rounded
        disclosure.toolTip = "Read the observed plan and waiting reason. Opening this disclosure never starts work."
        content.addArrangedSubview(disclosure)
        guard showingDraftPlans else { return }
        addHeading("Prepared investigation plans")
        guard let plans = optional.value, plans.valid(projectRoot: projectRoot) else {
            addText("Draft plan details are unavailable. Worker status and saved review decisions remain separate.", color: Neon.orange)
            return
        }
        addText("Planned stages and reported progress. Open Build Roulette to review a mission; Start performs its own checks.", color: Neon.dim)
        if let global = global, global.attention_required {
            addText(global.fresh ? "Worker recovery review is required. Draft preparation does not clear it." :
                        "Recovery review remains unresolved; current worker liveness is unknown.", color: Neon.orange)
        } else if global?.fresh != true {
            addText("Worker liveness is unknown. No Start eligibility is inferred.", color: Neon.dim)
        }
        if plans.items.isEmpty { addText("No non-dismissed draft references are reported for this project.", color: Neon.dim) }
        for item in plans.items {
            addRow(title: item.title, detail: item.draft.detail,
                   footnote: "Suggestion " + displayState(item.review_state) + (item.changed ? " · changed revision" : ""))
            addText("Mission \(item.draft.mission_id ?? "unknown") · observed \(plans.observed_at)", color: Neon.dim, size: 10)
            guard let observation = item.draft_observation?.value,
                  observation.valid(draft: item.draft, snapshotAt: plans.observed_at), let stages = observation.stages else {
                addText("Plan observation unavailable. The draft reference remains available; saved progress and Start status are unknown.", color: Neon.orange)
                continue
            }
            addText("Observed status: \(observation.start_detail ?? "unknown")", color: Neon.dim)
            if observation.state_verified == true {
                if observation.current_stage == 3 {
                    addText("Saved progress reports all three stages. Completion is not independently verified.", color: Neon.dim)
                } else if let current = observation.current_stage {
                    addText("Saved stage \(current + 1) of 3 · reported \(displayState(observation.saved_status ?? "unknown"))", color: Neon.dim)
                }
            } else {
                addText("Saved progress is unknown; no current stage is inferred.", color: Neon.dim)
            }
            for stage in stages {
                let progress = observation.completed_stage_ids?.contains(stage.id) == true ? " · saved as completed" :
                    observation.current_stage == stage.id ? " · saved current stage" : " · planned"
                addRow(title: "\(stage.id + 1). \(stage.title) · \(stage.role)", detail: stage.objective,
                       footnote: "Required reports: " + stage.required_reports.joined(separator: ", ") + progress)
            }
            addText("Execution preflight has not been checked. Reported status is not permission or acceptance.", color: Neon.dim, size: 10)
        }
        if plans.omitted > 0 {
            addText("\(plans.omitted) additional draft references are omitted. Open Build Roulette to inspect them.", color: Neon.dim)
        }
    }

    private func addRecoveryReview(_ global: WorkerObservation?) {
        let disclosure = NSButton(title: showingRecoveryReview ? "Hide evidence" : "Review evidence",
                                  target: self, action: #selector(toggleRecoveryReview))
        disclosure.bezelStyle = .rounded
        disclosure.toolTip = "Inspect current receipt and permit observations. This does not change task status."
        content.addArrangedSubview(disclosure)
        guard showingRecoveryReview else { return }
        addHeading("Observed action evidence")
        addText("Read-only observations. Reviewing evidence does not change task status.", color: Neon.dim)
        guard let global = global, global.fresh, let review = global.recovery_review?.value, review.valid else {
            addText("No fresh, matching action review is available. Existing blockers remain.", color: Neon.orange)
            return
        }
        if review.state == "runtime_reported", review.observed_at != global.heartbeat.updated_at {
            addText("No fresh, matching action review is available. Existing blockers remain.", color: Neon.orange)
            return
        }
        addText(review.summary, color: Neon.dim)
        guard review.state == "runtime_reported" else { return }
        for row in review.actions {
            var details = "Action \(row.action_id)\nClaim \(row.claim_id) · Mission \(row.mission_id)\n"
            details += row.receipt_verified ? "Receipt matches the retained action record. " : "No matching receipt is reported. "
            if let code = row.receipt_code { details += "Code: \(code). " }
            if let path = row.path { details += "Reported path: \(path). " }
            addRow(title: "\(row.operation) · \(row.scope) · \(displayState(row.state))",
                   detail: details, footnote: nil)
            addText("Permit: \(displayState(row.marker_state)). \(row.explanation)", color: Neon.dim, size: 11)
            addText("Retained record SHA-256: \(row.original_record_sha256)", color: Neon.dim, size: 10)
        }
        if let omitted = review.omitted_actions, omitted > 0 {
            addText("\(omitted) earlier unresolved actions are omitted. Their outcomes remain unverified.", color: Neon.orange)
        }
        addSection("Limits of this evidence", text: review.limitations.map { "• " + $0 }.joined(separator: "\n"))
        addSection("Review steps for unresolved outcomes", text: review.next_steps.map { "• " + $0 }.joined(separator: "\n"))
    }

    private func addWork(_ title: String, _ items: [AutopilotStatus.Work], empty: String) {
        addHeading(title)
        if items.isEmpty { addText(empty, color: Neon.dim); return }
        for item in items.prefix(6) {
            addRow(title: item.title, detail: item.detail,
                   footnote: item.source + " · " + displayState(item.state) + timeSuffix(item.updated_at))
        }
        if items.count > 6 { addText("\(items.count - 6) more items in the project plan.", color: Neon.dim, size: 10) }
    }

    private func addHeading(_ text: String) {
        let divider = NSBox()
        divider.boxType = .separator
        content.addArrangedSubview(divider)
        divider.widthAnchor.constraint(equalTo: content.widthAnchor).isActive = true
        addText(text, color: Neon.text, size: 13, weight: .semibold)
    }

    private func addSection(_ title: String, text: String) {
        addHeading(title)
        addText(String(text.prefix(1800)), color: Neon.dim)
    }

    private func addRow(title: String, detail: String, footnote: String?) {
        addText(String(title.prefix(240)), color: Neon.text, size: 12, weight: .medium)
        if !detail.isEmpty { addText(String(detail.prefix(700)), color: Neon.dim, size: 11) }
        if let note = footnote { addText(String(note.prefix(250)), color: Neon.dim, size: 10) }
    }

    private func addText(_ text: String, color: NSColor, size: CGFloat = 12,
                         weight: NSFont.Weight = .regular) {
        let field = label(text, size: size, weight: weight, color: color)
        content.addArrangedSubview(field)
        field.widthAnchor.constraint(equalTo: content.widthAnchor).isActive = true
    }

    private func label(_ text: String, size: CGFloat, weight: NSFont.Weight = .regular,
                       color: NSColor = Neon.text) -> NSTextField {
        let field = NSTextField(wrappingLabelWithString: text)
        field.font = .systemFont(ofSize: size, weight: weight)
        field.textColor = color
        field.isSelectable = true
        field.translatesAutoresizingMaskIntoConstraints = false
        return field
    }

    private func displayState(_ state: String) -> String {
        state.replacingOccurrences(of: "_", with: " ")
    }

    private func timeSuffix(_ value: String?) -> String {
        value.map { " · " + $0 } ?? ""
    }

    @objc private func toggleSuggestions() {
        guard !toggling else { return }
        toggling = true
        let enabling = !suggestionsEnabled
        applyAppearance()
        onStatus?(enabling ? "Resuming terminal suggestions…" : "Pausing terminal suggestions…", true)
        runToggle(enabling ? "on" : "off") { [weak self] ok in
            guard let self = self else { return }
            self.toggling = false
            self.applyAppearance()
            self.onStatus?(ok ? (enabling ? "Terminal suggestions resumed. No commands are sent." : "Terminal suggestions paused.") :
                           "Could not change terminal suggestions. Their previous setting may remain active.", false)
            self.refresh()
        }
    }

    private func runToggle(_ argument: String, completion: @escaping (Bool) -> Void) {
        let path = cliPath
        DispatchQueue.global(qos: .userInitiated).async {
            let process = Process()
            let ended = DispatchSemaphore(value: 0)
            process.executableURL = URL(fileURLWithPath: path)
            process.arguments = [argument]
            process.standardInput = FileHandle.nullDevice
            process.standardOutput = FileHandle.nullDevice
            process.standardError = FileHandle.nullDevice
            process.terminationHandler = { _ in ended.signal() }
            do { try process.run() } catch {
                DispatchQueue.main.async { completion(false) }
                return
            }
            let expired = ended.wait(timeout: .now() + 12) == .timedOut
            if expired && process.isRunning {
                process.terminate()
                if ended.wait(timeout: .now() + 2) == .timedOut && process.isRunning {
                    kill(process.processIdentifier, SIGKILL)
                }
            }
            process.waitUntilExit()
            let ok = !expired && process.terminationStatus == 0
            DispatchQueue.main.async { completion(ok) }
        }
    }

    @objc private func openBuildRoulette() {
        guard let url = installedBuildRoulette else { return }
        let configuration = NSWorkspace.OpenConfiguration()
        NSWorkspace.shared.openApplication(at: url, configuration: configuration) { [weak self] _, error in
            if error != nil {
                DispatchQueue.main.async { self?.onStatus?("Build Roulette could not be opened.", false) }
            }
        }
    }

    private var installedBuildRoulette: URL? {
        guard let url = buildRouletteURL else { return nil }
        var directory: ObjCBool = false
        guard FileManager.default.fileExists(atPath: url.path, isDirectory: &directory),
              directory.boolValue, let executable = Bundle(url: url)?.executableURL,
              FileManager.default.isExecutableFile(atPath: executable.path) else { return nil }
        return url
    }
}
