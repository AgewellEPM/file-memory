// VideoArchiveView.swift — browse, watch, and inspect TinkyStream memory.
//
// The MP4 source of truth remains on the external PRO-G40.  This pane is a
// thin native view over `file_memory.py videos … --json`: it never opens the
// SQLite catalog directly and never copies or mutates the recording.

import AppKit
import AVFoundation
import AVKit


// MARK: - Backend DTOs

struct ListVideoGoal: Decodable {
    let value: String?
    let inferred: Bool?
    let evidence: [String]?
    let confidence: Double?
}

struct ListVideoAction: Decodable {
    let start_offset_seconds: Double
    let end_offset_seconds: Double
    let action: String
    let intent: String?
    let outcome: String?
    let evidence: [String]?
    let confidence: Double
    let inferred: Bool
    let graph_node_id: Int?
}

struct ListVideoPattern: Decodable {
    let label: String
    let detail: String?
    let evidence: [String]?
    let confidence: Double
    let graph_node_id: Int?
}

struct ListVideoRecord: Decodable {
    let id: String
    let title: String
    let summary: String
    let detailed_description: String?
    let overall_goal: ListVideoGoal?
    let video_path: String
    let video_available: Bool
    let manifest_path: String
    let transcript_path: String?
    let analysis_path: String?
    let started_at: String
    let ended_at: String
    let local_day: String
    let duration_seconds: Double
    let frame_count: Int
    let fps: Double
    let status: String
    let provider: String?
    let vision_model: String?
    let error: String?
    let attempt_count: Int
    let processed_at: String?
    let transcript: String?
    let action_chain: [ListVideoAction]?
    let patterns: [ListVideoPattern]?
}

struct ListVideoProfileEvidence: Decodable {
    let completed_videos: Int
    let observed_minutes: Double
    let visual_samples: Int
    let action_steps: Int
    let capture_gap_count: Int?
    let capture_gap_seconds: Double?
}

struct ListVideoProfileReadiness: Decodable {
    let stage: String
    let stable_routine_count: Int
    let recurring_transition_count: Int
    let workflow_candidate_count: Int
    let identity_model_ready: Bool
    let control_ready: Bool
    let approval_required: Bool
    let reason: String
}

struct ListVideoWorkflowCandidate: Decodable {
    let id: String
    let label: String
    let status: String
    let independent_video_count: Int
    let occurrences: Int
    let confidence: Double
    let executable: Bool
    let missing_for_execution: [String]
}

struct ListVideoBehaviorProfile: Decodable {
    let scope: String
    let evidence: ListVideoProfileEvidence
    let readiness: ListVideoProfileReadiness
    let workflow_candidates: [ListVideoWorkflowCandidate]
}

struct ListVideoListResponse: Decodable {
    let ok: Bool
    let archive_root: String
    let archive_available: Bool
    let profile: ListVideoBehaviorProfile?
    let knowledge_map: String?
    let videos: [ListVideoRecord]
}

struct ListVideoShowResponse: Decodable {
    let ok: Bool
    let video: ListVideoRecord
}

struct ListVideoProcessItem: Decodable {
    let ok: Bool?
    let id: String
    let status: String
    let title: String?
    let error: String?
}

struct ListVideoProcessResponse: Decodable {
    let ok: Bool
    let busy: Bool
    let processed: [ListVideoProcessItem]
}


// MARK: - Pane

final class VideoArchivePane: NSView {
    private let archiveLabel = NSTextField(labelWithString: "PRO-G40 · checking archive…")
    private let countLabel = NSTextField(labelWithString: "")
    private let profileLabel = NSTextField(wrappingLabelWithString: "LEARNING PROFILE · collecting evidence…")
    private let candidatesLabel = NSTextField(wrappingLabelWithString: "REVIEWABLE WORKFLOWS · collecting repeated evidence…")
    private let listStack = NSStackView()
    private let playerView = AVPlayerView()
    private let detailTitle = NSTextField(labelWithString: "Choose a five-minute recording")
    private let detailMeta = NSTextField(labelWithString: "")
    private let memoryHeader = NSTextField(labelWithString: "TRANSCRIPT · DESCRIPTION · ACTION CHAIN · GRAPH PATTERNS")
    private let memoryMode = NSSegmentedControl()
    private let transcriptView = NSTextView()
    private let statusLabel = NSTextField(labelWithString: "")
    private let refreshButton = NSButton()
    private let processButton = NSButton()

    private var records: [ListVideoRecord] = []
    private var selectedID: String?
    private var selectedDay: String?
    private var currentRecord: ListVideoRecord?
    private var currentProfile: ListVideoBehaviorProfile?
    private var knowledgeMap = ""
    private var loadingDetail = false

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        build()
    }

    required init?(coder: NSCoder) { fatalError("init(coder:) unused") }

    private func build() {
        translatesAutoresizingMaskIntoConstraints = false

        let title = NSTextField(labelWithString: "VIDEO MEMORY")
        title.font = .boldSystemFont(ofSize: 11)
        title.textColor = Neon.dim
        let subtitle = NSTextField(labelWithString: "Five-minute TinkyStream archives · local transcripts · connected action graph")
        subtitle.font = .systemFont(ofSize: 10)
        subtitle.textColor = Neon.dim
        let titleColumn = NSStackView(views: [title, subtitle])
        titleColumn.orientation = .vertical
        titleColumn.alignment = .leading
        titleColumn.spacing = 1

        archiveLabel.font = .systemFont(ofSize: 10, weight: .medium)
        archiveLabel.textColor = Neon.cyan
        archiveLabel.lineBreakMode = .byTruncatingMiddle
        archiveLabel.toolTip = "The original MP4 files remain on the external archive drive."

        refreshButton.title = "↻ Refresh"
        refreshButton.target = self
        refreshButton.action = #selector(refreshPressed)
        refreshButton.bezelStyle = .rounded
        refreshButton.font = .systemFont(ofSize: 11, weight: .semibold)

        processButton.title = "Analyze next"
        processButton.target = self
        processButton.action = #selector(processPressed)
        processButton.bezelStyle = .rounded
        processButton.font = .systemFont(ofSize: 11, weight: .semibold)
        processButton.toolTip = "Run the private on-device vision analysis for the oldest waiting archive."

        let header = NSStackView(views: [titleColumn, NSView(), archiveLabel, refreshButton, processButton])
        header.orientation = .horizontal
        header.alignment = .centerY
        header.spacing = 8

        countLabel.font = .systemFont(ofSize: 10)
        countLabel.textColor = Neon.dim

        profileLabel.font = .monospacedSystemFont(ofSize: 10, weight: .medium)
        profileLabel.textColor = Neon.cyan
        profileLabel.maximumNumberOfLines = 2
        profileLabel.toolTip = "LIST learns only from repeated evidence. Observation never grants control permission."

        candidatesLabel.font = .systemFont(ofSize: 10, weight: .medium)
        candidatesLabel.textColor = Neon.dim
        candidatesLabel.maximumNumberOfLines = 2
        candidatesLabel.toolTip = "Evidence candidates are descriptions for review, never live commands."

        listStack.orientation = .vertical
        listStack.alignment = .leading
        listStack.spacing = 4
        listStack.translatesAutoresizingMaskIntoConstraints = false
        let listScroll = NSScrollView()
        listScroll.documentView = listStack
        listScroll.hasVerticalScroller = true
        listScroll.autohidesScrollers = true
        listScroll.drawsBackground = false
        listScroll.translatesAutoresizingMaskIntoConstraints = false
        listStack.widthAnchor.constraint(equalTo: listScroll.widthAnchor, constant: -6).isActive = true

        let recordingsHeader = NSTextField(labelWithString: "RECORDINGS")
        recordingsHeader.font = .boldSystemFont(ofSize: 10)
        recordingsHeader.textColor = Neon.dim
        let left = NSStackView(views: [recordingsHeader, countLabel, listScroll])
        left.orientation = .vertical
        left.alignment = .leading
        left.spacing = 6
        left.translatesAutoresizingMaskIntoConstraints = false
        left.widthAnchor.constraint(greaterThanOrEqualToConstant: 245).isActive = true
        left.widthAnchor.constraint(lessThanOrEqualToConstant: 330).isActive = true

        playerView.translatesAutoresizingMaskIntoConstraints = false
        playerView.controlsStyle = .inline
        playerView.videoGravity = .resizeAspect
        playerView.wantsLayer = true
        playerView.layer?.backgroundColor = NSColor.black.cgColor
        playerView.layer?.cornerRadius = 8
        playerView.layer?.masksToBounds = true
        playerView.heightAnchor.constraint(greaterThanOrEqualToConstant: 230).isActive = true
        playerView.heightAnchor.constraint(lessThanOrEqualToConstant: 390).isActive = true

        detailTitle.font = .systemFont(ofSize: 18, weight: .bold)
        detailTitle.textColor = Neon.text
        detailTitle.lineBreakMode = .byTruncatingTail
        detailMeta.font = .monospacedSystemFont(ofSize: 10, weight: .regular)
        detailMeta.textColor = Neon.dim
        detailMeta.lineBreakMode = .byTruncatingMiddle

        transcriptView.isEditable = false
        transcriptView.isSelectable = true
        transcriptView.drawsBackground = false
        transcriptView.textContainerInset = NSSize(width: 10, height: 10)
        transcriptView.font = .systemFont(ofSize: 12)
        transcriptView.textColor = Neon.text
        transcriptView.textContainer?.widthTracksTextView = true
        transcriptView.isHorizontallyResizable = false
        transcriptView.isVerticallyResizable = true
        let transcriptScroll = NSScrollView()
        transcriptScroll.documentView = transcriptView
        transcriptScroll.hasVerticalScroller = true
        transcriptScroll.autohidesScrollers = true
        transcriptScroll.drawsBackground = false
        transcriptScroll.translatesAutoresizingMaskIntoConstraints = false

        memoryHeader.font = .boldSystemFont(ofSize: 10)
        memoryHeader.textColor = Neon.dim

        memoryMode.segmentCount = 2
        memoryMode.setLabel("Video transcript", forSegment: 0)
        memoryMode.setLabel("Knowledge map", forSegment: 1)
        memoryMode.selectedSegment = 0
        memoryMode.target = self
        memoryMode.action = #selector(memoryModeChanged(_:))
        memoryMode.controlSize = .small
        memoryMode.toolTip = "Switch between this recording and LIST's cross-video evidence map."
        memoryMode.setWidth(104, forSegment: 0)
        memoryMode.setWidth(104, forSegment: 1)

        let memoryBar = NSStackView(views: [memoryHeader, NSView(), memoryMode])
        memoryBar.orientation = .horizontal
        memoryBar.alignment = .centerY
        memoryBar.spacing = 8
        memoryBar.translatesAutoresizingMaskIntoConstraints = false

        let right = NSStackView(views: [playerView, detailTitle, detailMeta, memoryBar, transcriptScroll])
        right.orientation = .vertical
        right.alignment = .leading
        right.spacing = 7
        right.translatesAutoresizingMaskIntoConstraints = false
        transcriptScroll.widthAnchor.constraint(equalTo: right.widthAnchor).isActive = true
        playerView.widthAnchor.constraint(equalTo: right.widthAnchor).isActive = true
        memoryBar.widthAnchor.constraint(equalTo: right.widthAnchor).isActive = true

        let columns = NSStackView(views: [left, right])
        columns.orientation = .horizontal
        columns.alignment = .top
        columns.spacing = 12
        columns.distribution = .fill
        columns.translatesAutoresizingMaskIntoConstraints = false
        right.setContentHuggingPriority(.defaultLow, for: .horizontal)
        right.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        statusLabel.font = .systemFont(ofSize: 10)
        statusLabel.textColor = Neon.dim
        statusLabel.lineBreakMode = .byTruncatingTail

        let root = NSStackView(views: [header, profileLabel, candidatesLabel, columns, statusLabel])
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
            header.widthAnchor.constraint(equalTo: root.widthAnchor),
            profileLabel.widthAnchor.constraint(equalTo: root.widthAnchor),
            candidatesLabel.widthAnchor.constraint(equalTo: root.widthAnchor),
            columns.widthAnchor.constraint(equalTo: root.widthAnchor),
            columns.bottomAnchor.constraint(equalTo: root.bottomAnchor, constant: -20),
        ])
    }

    // MARK: data

    func reload(day: String? = nil) {
        selectedDay = day
        setBusy(true, "Scanning finalized videos on PRO-G40…")
        var args = ["videos", "list", "--json"]
        if let day = day, !day.isEmpty { args += ["--date", day] }
        Backend.decode(args, ListVideoListResponse.self, key: "video-list") { [weak self] response, error in
            guard let self = self else { return }
            self.setBusy(false, error ?? "")
            guard let response = response else {
                self.archiveLabel.stringValue = "PRO-G40 · archive unavailable"
                self.archiveLabel.textColor = Neon.red
                self.renderEmpty(error ?? "The video archive could not be read.")
                return
            }
            self.archiveLabel.stringValue = response.archive_available
                ? "PRO-G40 · originals stored externally"
                : "PRO-G40 · connect drive to watch"
            self.archiveLabel.textColor = response.archive_available ? Neon.green : Neon.orange
            if response.archive_available { gAppDelegate?.armAutomaticVideoArchive() }
            self.records = response.videos
            self.currentProfile = response.profile
            self.knowledgeMap = response.knowledge_map ?? ""
            self.renderProfile(response.profile)
            self.renderList()
            let waiting = response.videos.filter { ["discovered", "failed", "partial"].contains($0.status) }.count
            self.countLabel.stringValue = "\(response.videos.count) saved" + (waiting > 0 ? " · \(waiting) awaiting/redo analysis" : " · all analyzed")
            if let selected = self.selectedID,
               response.videos.contains(where: { $0.id == selected }) {
                self.loadDetail(selected)
            } else if let first = response.videos.first {
                self.selectedID = first.id
                self.renderList()
                self.loadDetail(first.id)
            } else {
                self.playerView.player = nil
                if self.memoryMode.selectedSegment == 1 {
                    self.renderKnowledgeMap()
                } else {
                    self.detailTitle.stringValue = day == nil ? "No finalized recordings yet" : "No recordings on this day"
                    self.detailMeta.stringValue = "TinkyStream will add one after each completed five-minute interval."
                    self.transcriptView.string = ""
                }
            }
        }
    }

    func pause() {
        playerView.player?.pause()
    }

    private func renderList() {
        listStack.arrangedSubviews.forEach { $0.removeFromSuperview() }
        if records.isEmpty {
            renderEmpty("No finalized five-minute archives match this day.")
            return
        }
        for record in records {
            let button = NSButton(title: "", target: self, action: #selector(recordPressed(_:)))
            button.identifier = NSUserInterfaceItemIdentifier("video:\(record.id)")
            button.bezelStyle = .regularSquare
            button.isBordered = false
            button.alignment = .left
            button.wantsLayer = true
            button.layer?.cornerRadius = 7
            button.layer?.backgroundColor = record.id == selectedID
                ? Neon.cyan.withAlphaComponent(0.16).cgColor : NSColor.clear.cgColor
            button.translatesAutoresizingMaskIntoConstraints = false
            button.heightAnchor.constraint(greaterThanOrEqualToConstant: 54).isActive = true

            let dot = statusDot(record.status)
            let clock = formatTime(record.started_at)
            let status = record.status.replacingOccurrences(of: "_", with: " ")
            let headline = record.title == record.id ? "Five-minute screen archive" : record.title
            let text = "\(dot)  \(clock)–\(formatTime(record.ended_at))  ·  \(status.uppercased())\n     \(headline)"
            button.attributedTitle = NSAttributedString(
                string: text,
                attributes: [
                    .font: NSFont.systemFont(ofSize: 11, weight: record.id == selectedID ? .semibold : .regular),
                    .foregroundColor: record.video_available ? Neon.text : Neon.dim,
                ]
            )
            button.toolTip = record.summary
            listStack.addArrangedSubview(button)
            button.widthAnchor.constraint(equalTo: listStack.widthAnchor, constant: -4).isActive = true
        }
    }

    private func renderProfile(_ profile: ListVideoBehaviorProfile?) {
        guard let profile = profile else {
            profileLabel.stringValue = "LEARNING PROFILE · unavailable"
            return
        }
        let evidence = profile.evidence
        let readiness = profile.readiness
        let minutes = evidence.observed_minutes.rounded() == evidence.observed_minutes
            ? String(Int(evidence.observed_minutes))
            : String(format: "%.1f", evidence.observed_minutes)
        profileLabel.stringValue =
            "LEARNING PROFILE · \(evidence.completed_videos) videos / \(minutes) min · " +
            "\(evidence.visual_samples) samples · \(readiness.recurring_transition_count) recurring transitions · " +
            "\(readiness.workflow_candidate_count) workflow candidates · " +
            "\(readiness.stable_routine_count) stable routines · " +
            "\(evidence.capture_gap_count ?? 0) capture gaps · approval required"
        profileLabel.textColor = readiness.control_ready ? Neon.green : Neon.cyan
        profileLabel.toolTip = readiness.reason
        if profile.workflow_candidates.isEmpty {
            candidatesLabel.stringValue =
                "REVIEWABLE WORKFLOWS · no sequence has repeated across enough independent videos yet"
            candidatesLabel.toolTip = readiness.reason
        } else {
            candidatesLabel.stringValue = "REVIEWABLE WORKFLOWS · " +
                profile.workflow_candidates.prefix(2).map {
                    "\($0.label) — \($0.occurrences) observations / " +
                    "\($0.independent_video_count) videos · actor unconfirmed · not executable"
                }.joined(separator: "   |   ")
            candidatesLabel.toolTip = profile.workflow_candidates.prefix(2).map {
                "\($0.label): \($0.missing_for_execution.joined(separator: "; "))"
            }.joined(separator: "\n")
        }
    }

    private func renderEmpty(_ message: String) {
        listStack.arrangedSubviews.forEach { $0.removeFromSuperview() }
        let label = NSTextField(wrappingLabelWithString: message)
        label.font = .systemFont(ofSize: 11)
        label.textColor = Neon.dim
        label.maximumNumberOfLines = 0
        listStack.addArrangedSubview(label)
        label.widthAnchor.constraint(equalTo: listStack.widthAnchor, constant: -12).isActive = true
    }

    private func loadDetail(_ id: String) {
        guard !loadingDetail else { return }
        loadingDetail = true
        setBusy(true, "Loading transcript and graph chain…")
        Backend.decode(["videos", "show", "--id", id, "--json"],
                       ListVideoShowResponse.self, key: "video-detail") { [weak self] response, error in
            guard let self = self else { return }
            self.loadingDetail = false
            self.setBusy(false, error ?? "")
            guard let record = response?.video else {
                self.transcriptView.string = error ?? "Unable to load this archive."
                return
            }
            guard self.selectedID == record.id else { return }
            self.show(record)
        }
    }

    private func show(_ record: ListVideoRecord) {
        currentRecord = record
        if memoryMode.selectedSegment == 1 {
            renderKnowledgeMap()
            return
        }
        playerView.isHidden = false
        memoryHeader.stringValue = "TRANSCRIPT · DESCRIPTION · ACTION CHAIN · GRAPH PATTERNS"
        detailTitle.stringValue = record.title == record.id ? "Five-minute screen archive" : record.title
        let availability = record.video_available ? "PRO-G40 connected" : "PRO-G40 disconnected"
        detailMeta.stringValue = "\(formatDate(record.started_at)) · \(Int(record.duration_seconds)) sec · \(record.frame_count) frames · \(record.status) · \(availability)"
        detailMeta.toolTip = record.video_path

        if record.video_available {
            let url = URL(fileURLWithPath: record.video_path)
            if (playerView.player?.currentItem?.asset as? AVURLAsset)?.url != url {
                playerView.player?.pause()
                playerView.player = AVPlayer(url: url)
            }
        } else {
            playerView.player?.pause()
            playerView.player = nil
        }

        if let transcript = record.transcript, !transcript.isEmpty {
            transcriptView.string = transcript
        } else {
            transcriptView.string = waitingText(record)
        }
        transcriptView.scrollToBeginningOfDocument(nil)
    }

    private func renderKnowledgeMap() {
        playerView.player?.pause()
        playerView.isHidden = true
        memoryHeader.stringValue = "CROSS-VIDEO CONNECTIONS · WORKFLOW EVIDENCE · KNOWLEDGE GRAPH"
        detailTitle.stringValue = "Cross-video knowledge map"
        if let profile = currentProfile {
            let evidence = profile.evidence
            detailMeta.stringValue =
                "\(evidence.completed_videos) videos · \(String(format: "%.1f", evidence.observed_minutes)) min · " +
                "\(evidence.action_steps) connected steps · \(profile.readiness.workflow_candidate_count) workflow candidates"
            detailMeta.toolTip = profile.readiness.reason
        } else {
            detailMeta.stringValue = "Repeated evidence and connected action sequences"
            detailMeta.toolTip = nil
        }
        transcriptView.string = knowledgeMap.isEmpty
            ? "LIST has not generated a cross-video knowledge map for this date yet."
            : knowledgeMap
        transcriptView.scrollToBeginningOfDocument(nil)
    }

    private func waitingText(_ record: ListVideoRecord) -> String {
        var lines = ["# \(record.title)", "", record.summary, ""]
        switch record.status {
        case "processing":
            lines.append("Local visual transcription is currently running. The MP4 is already safe and watchable above.")
        case "failed", "partial":
            lines.append("The original MP4 is safe. LIST will retry local analysis up to three times.")
            if let error = record.error, !error.isEmpty { lines += ["", "Analysis note: \(error)"] }
        default:
            lines.append("Waiting for the private local vision processor. The original MP4 is already safe on the PRO-G40.")
        }
        return lines.joined(separator: "\n")
    }

    private func setBusy(_ busy: Bool, _ message: String) {
        refreshButton.isEnabled = !busy
        processButton.isEnabled = !busy
        if !message.isEmpty { statusLabel.stringValue = message }
        if !busy && message.isEmpty { statusLabel.stringValue = "Local only · no cloud upload · likely credentials are redacted" }
    }

    // MARK: actions

    @objc private func recordPressed(_ sender: NSButton) {
        guard let raw = sender.identifier?.rawValue, raw.hasPrefix("video:") else { return }
        memoryMode.selectedSegment = 0
        selectedID = String(raw.dropFirst("video:".count))
        renderList()
        loadDetail(selectedID!)
    }

    @objc private func memoryModeChanged(_ sender: NSSegmentedControl) {
        if sender.selectedSegment == 1 {
            renderKnowledgeMap()
        } else if let record = currentRecord {
            show(record)
        } else if let selectedID = selectedID {
            loadDetail(selectedID)
        }
    }

    @objc private func refreshPressed() {
        reload(day: selectedDay)
    }

    @objc private func processPressed() {
        setBusy(true, "Analyzing the next archive locally; this can take several minutes…")
        Backend.decode(["videos", "process", "--limit", "1", "--json"],
                       ListVideoProcessResponse.self, key: "video-process") { [weak self] response, error in
            guard let self = self else { return }
            if response?.busy == true {
                self.setBusy(false, "The background processor is already analyzing an archive.")
                return
            }
            if let item = response?.processed.first {
                self.selectedID = item.id
                self.setBusy(false, item.status == "complete"
                    ? "Analysis complete · transcript and graph saved"
                    : "Archive saved; analysis finished with \(item.status) status")
            } else {
                self.setBusy(false, error ?? "No archive is waiting for analysis.")
            }
            self.reload(day: self.selectedDay)
        }
    }

    // MARK: formatting

    private func statusDot(_ status: String) -> String {
        switch status {
        case "complete": return "●"
        case "processing": return "◉"
        case "partial": return "◐"
        case "failed": return "!"
        default: return "○"
        }
    }

    private func parseDate(_ raw: String) -> Date? {
        let withFraction = ISO8601DateFormatter()
        withFraction.formatOptions = [.withInternetDateTime, .withFractionalSeconds]
        if let date = withFraction.date(from: raw) { return date }
        let basic = ISO8601DateFormatter()
        basic.formatOptions = [.withInternetDateTime]
        return basic.date(from: raw)
    }

    private func formatTime(_ raw: String) -> String {
        guard let date = parseDate(raw) else { return raw }
        let formatter = DateFormatter()
        formatter.dateFormat = "h:mm a"
        return formatter.string(from: date)
    }

    private func formatDate(_ raw: String) -> String {
        guard let date = parseDate(raw) else { return raw }
        let formatter = DateFormatter()
        formatter.dateStyle = .medium
        formatter.timeStyle = .short
        return formatter.string(from: date)
    }
}
