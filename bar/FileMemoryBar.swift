// FileMemoryBar v3 — native window front-end for file_memory.
// Home (dashboard) · Files (Finder-grade toolbar) · Days (capsule reader
// with inline images) · Chat (grounded, source rail, permission-mode
// actions). Design: docs/UX_BAR_PLAN.md. Thin UI over the CLI's --json.

import AppKit
import AVFoundation
import Darwin
import Foundation
import ServiceManagement

weak var gAppDelegate: AppDelegate?

// MARK: - Palette — refined dark (List-style: deep navy, flat bordered
// cards, subtle blue accent, NO glow). The glow was the "neon knockoff"
// cheapness; it's gone.

enum Neon {
    static let bg = NSColor(srgbRed: 0.018, green: 0.035, blue: 0.059, alpha: 1)    // #05090f stage
    static let header = NSColor(srgbRed: 0.012, green: 0.027, blue: 0.047, alpha: 1) // #03070c
    static let sidebar = NSColor(srgbRed: 0.024, green: 0.047, blue: 0.078, alpha: 1) // #060c14
    static let panel = NSColor(srgbRed: 0.035, green: 0.059, blue: 0.094, alpha: 1) // #090f18 card
    static let elevated = NSColor(srgbRed: 0.047, green: 0.075, blue: 0.118, alpha: 1)
    static let border = NSColor(srgbRed: 0.110, green: 0.153, blue: 0.220, alpha: 1) // #1c2738
    static let cyan = NSColor(srgbRed: 0.110, green: 0.455, blue: 0.965, alpha: 1)  // #1c74f6 accent blue
    static let pink = NSColor(srgbRed: 0.659, green: 0.333, blue: 0.969, alpha: 1)  // #a855f7 (soft purple accent)
    static let purple = NSColor(srgbRed: 0.659, green: 0.333, blue: 0.969, alpha: 1)
    static let green = NSColor(srgbRed: 0.133, green: 0.773, blue: 0.369, alpha: 1)  // #22c55e
    static let orange = NSColor(srgbRed: 0.961, green: 0.620, blue: 0.043, alpha: 1) // #f59e0b
    static let red = NSColor(srgbRed: 0.937, green: 0.267, blue: 0.267, alpha: 1)    // #ef4444
    static let text = NSColor(srgbRed: 0.910, green: 0.918, blue: 0.941, alpha: 1)   // #e8eaf0
    static let dim = NSColor(srgbRed: 0.545, green: 0.576, blue: 0.655, alpha: 1)    // #8b93a7

    // Glow is intentionally a no-op now — flat, refined, no neon bloom.
    static func glow(_ view: NSView, _ color: NSColor, radius: CGFloat = 8, opacity: Float = 0.8) {}

    // Content surfaces use transparent interiors with a quiet outline. This
    // preserves the signed-off grouping without stacking opaque gray boxes.
    static func card(_ view: NSView, radius: CGFloat = 10) {
        view.wantsLayer = true
        view.layer?.backgroundColor = NSColor.clear.cgColor
        view.layer?.cornerRadius = radius
        view.layer?.borderWidth = 1
        view.layer?.borderColor = border.cgColor
        view.layer?.shadowOpacity = 0
    }

    static func unframed(_ view: NSView) {
        view.wantsLayer = true
        view.layer?.backgroundColor = NSColor.clear.cgColor
        view.layer?.borderWidth = 0
        view.layer?.shadowOpacity = 0
    }

    // Captured-item previews stay transparent with one quiet outline. Their
    // filled category badges carry the stronger color treatment.
    static func capturedCard(_ view: NSView, radius: CGFloat = 10) {
        view.wantsLayer = true
        view.layer?.backgroundColor = NSColor.clear.cgColor
        view.layer?.cornerRadius = radius
        view.layer?.borderWidth = 1
        view.layer?.borderColor = border.cgColor
        view.layer?.shadowOpacity = 0
    }
}

final class TopAlignedStackView: NSStackView {
    override var isFlipped: Bool { true }
}

// MARK: - Backend bridge

struct FMEntry: Decodable {
    let id: Int?
    let file_path: String
    let summary: String?
    let why: String?
    let linked_to: String?
    let origin: String?
    let tags: String?
    let importance: Int?
    let saved_at: String?
    let thumbnail_path: String?
}

struct FMIndexedFile: Decodable {
    let file_path: String
    let last_seen_at: String?
}

struct FMResponse: Decodable {
    let entries: [FMEntry]
    let files: [FMIndexedFile]?
}

struct FMChatSource: Decodable {
    let file_path: String
    let name: String
    let summary: String
}

struct FMChatResponse: Decodable {
    let reply: String?
    let grounded_on: [FMChatSource]
    let learned: [String]
    let error: String?
}

struct FMResearchSource: Decodable {
    let file_path: String
    let name: String
    let summary: String
    let project: String?
}

struct FMResearchResponse: Decodable {
    let query: String
    let date: String?
    let summary: String
    let provider: String?
    let project_paths: [String]?
    let sources: [FMResearchSource]
    let entries: [FMEntry]
    let error: String?
}

struct FMInfo: Decodable { let version: String; let base_dir: String }

// MARK: Perslis estate / physical legacy lab

private struct PerslisSystemRegistry: Decodable {
    let vm_dir: String?
    let systems: [String: PerslisRegisteredSystem]
}

private struct PerslisRegisteredSystem: Decodable {
    let kind: String?
    let backend: String?
    let image: String?
    let qmp: String?
    let name: String?
    let ready_hint: String?
    let notes: String?
    let vnc_display: Int?
    let profile: String?
    let memory_mb: Int?
    let smp: Int?
    let cpu: String?
}

private struct FMVMUsageMachine: Decodable {
    let system_id: String
    let sessions: Int
    let seconds: Int
    let first_seen: String
    let last_seen: String
    let frames: Int
}

private struct FMVMUsageResponse: Decodable {
    let date: String
    let total_sessions: Int
    let total_seconds: Int
    let machines: [FMVMUsageMachine]
}

// Everything needed to boot a registered QEMU system exactly as the
// registry describes it — no guessed profiles, no default flags.
private struct VMLaunchSpec {
    let systemID: String
    let imagePath: String
    let profile: String?
    let vncDisplay: Int?
    let qmpSocket: String?
    let memoryMB: Int?
    let smp: Int?
    let cpu: String?
}

private struct PhysicalLabNetworkPlane: Codable {
    var state: String
    var detail: String
}

private struct PhysicalLabMachine: Codable {
    var perslis_id: String
    var os: String
    var hostname: String
    var address: String
    var vnc_port: Int?
    var video: String
    var input: [String]
    var network: String
    var disk: String
    var known_apps: [String]
    var baseline_image: String
    var transports: [String]
    var automation_level: String
    var observed: Bool
    var connected: Bool
    var authorized_to_operate: Bool
}

private struct PhysicalLabRegistry: Codable {
    var schema: String
    var target_slots: Int
    var default_policy: String
    var network_planes: [String: PhysicalLabNetworkPlane]
    var machines: [PhysicalLabMachine]
}

private struct EstateMachineRow {
    let id: String
    let name: String
    let operatingSystem: String
    let transport: String
    let physical: Bool
    let observed: Bool
    let connected: Bool
    let authorization: String
    let evidence: String
    let detail: String
    let blocker: String?
    let vncHost: String?
    let vncPort: Int?
    var vm: VMLaunchSpec? = nil
}

struct FMDay: Decodable {
    let date: String
    let weekday: String
    let label: String
    let pretty: String
    let count: Int
    let has_journal: Bool
}
struct FMDays: Decodable { let days: [FMDay]; let today: String }

struct FMDayChangedFile: Decodable {
    let path: String
    let project: String?
    let occurred_at: String
    let change: String
}

struct FMDayCommit: Decodable {
    let time: String
    let subject: String
}

struct FMDayProjectChange: Decodable {
    let name: String
    let repo: String?
    let commits: [FMDayCommit]
    let files: [String]
    let created: Int
    let modified: Int
    let deleted: Int
}

struct FMDayDigest: Decodable {
    let date: String
    let generated_at: String
    let narrative: String
    let items_captured: Int
    let screenshots: Int
    let conversations: Int
    let notes: Int
    let active_seconds: Int
    let active_time: String
    let focus_level: String
    let engaged_seconds: Int?
    let engaged_time: String?
    let focused_seconds: Int?
    let focused_time: String?
    let runtime_seconds: Int?
    let runtime_time: String?
    let session_seconds: Int?
    let session_time: String?
    let observed_seconds: Int?
    let observed_time: String?
    let unknown_seconds: Int?
    let unknown_time: String?
    let coverage_percent: Double?
    let tracking_since: String?
    let last_observed_at: String?
    let collector_status: String?
    let collector_message: String?
    let permissions: [String: Bool]?
    let missing_permissions: [String]?
    let watch_roots: [String: String]?
    let unavailable_roots: [String]?
    let activity_event_count: Int?
    let projects_changed: Int?
    let activity_timeline: [FMActivityTimelineEvent]?
    let changed_files: [FMDayChangedFile]?
    let project_changes: [FMDayProjectChange]?
    let work_session_seconds: Int?
    let work_session_time: String?
    let work_session_started_at: String?
    let top_topics: [String]
    let commits: Int
    let working_changes: Int
    let entries: [FMEntry]
}

struct FMActivityTimelineEvent: Decodable {
    let id: Int
    let type: String
    let occurred_at: String
    let label: String
    let detail: String
    let app: String?
    let path: String?
    let project: String?
    let inferred: Bool
}

struct FMViewRelation: Decodable {
    let relation: String
    let from: String?
    let to: String?
}

struct FMViewInferred: Decodable {
    let category: String
    let kind: String
    let size: Int?
    let modified: String?
    let created: String?
    let location: String
}

struct FMViewProject: Decodable {
    let name: String
    let root: String
    let relative_path: String
    let branch: String?
    let last_commit: String?
    let tracked: Bool
}

struct FMViewResponse: Decodable {
    let file_path: String
    let entries: [FMEntry]
    let relations: [FMViewRelation]
    let preview: FMFilePreview?
    let inferred: FMViewInferred?
    let project: FMViewProject?
}

struct FMPreviewChild: Decodable {
    let name: String
    let file_path: String
    let is_directory: Bool
}

struct FMFilePreview: Decodable {
    let kind: String
    let text: String?
    let size: Int?
    let truncated: Bool
    let children: [FMPreviewChild]
}

struct FMPlan: Decodable {
    let total: Int
    let categories: [String: Int]
    let creates_folders: [String]
    let truncated: Int
}

struct FMTopic: Decodable { let label: String; let temperature: Double? }
struct FMProject: Decodable { let name: String; let count: Int; let path: String? }

private struct ProjectTimeSession: Codable {
    var startedAt: Date
    var endedAt: Date?
    var rateCentsPerHour: Int64
}

private struct ProjectTimeRecord: Codable {
    var projectName: String?
    var client: String?
    var projectPath: String?
    var seconds: TimeInterval
    var hourlyRate: Double
    var runningSince: Date?
    var sessions: [ProjectTimeSession]?
    var legacyRateCents: Int64?

    init(projectName: String? = nil, client: String? = nil, projectPath: String? = nil, seconds: TimeInterval = 0,
         hourlyRate: Double = 150, runningSince: Date? = nil) {
        self.projectName = projectName
        self.client = client
        self.projectPath = projectPath
        self.seconds = seconds
        self.hourlyRate = hourlyRate
        self.runningSince = runningSince
        self.sessions = nil
        self.legacyRateCents = nil
    }
}

private struct RAMProcess {
    let pid: Int32
    let residentBytes: UInt64
    let name: String
}

struct FMStats: Decodable {
    let tags: [FMProject]?
    let entries: Int
    let files_tracked: Int
    let nodes: Int
    let relations: Int
    let today_captures: Int
    let today_conversations: Int
    let today_learned: Int
    let today_active_seconds: Int?
    let today_session_seconds: Int?
    let today_observed_seconds: Int?
    let today_unknown_seconds: Int?
    let activity_coverage_percent: Double?
    let activity_status: String?
    let activity_message: String?
    let activity_tracking_since: String?
    let activity_permissions: [String: Bool]?
    let activity_missing_permissions: [String]?
    let activity_unavailable_roots: [String]?
    let storage_bytes: Int
    let base_dir: String
    let topics: [FMTopic]
    let projects: [FMProject]
    let active_projects: [FMProject]?
}

struct FMDriveStatus {
    let name: String
    let path: String
    let totalBytes: Int64
    let availableBytes: Int64
    let isInternal: Bool
    let isRemovable: Bool
}

struct FMSystemSnapshot {
    let power: String
    let thermal: String
    let memoryUsed: UInt64
    let memoryTotal: UInt64
    let drives: [FMDriveStatus]
}

struct FMGraphNode: Decodable {
    let id: Int
    let label: String
    let type: String
    let file_path: String?
    let temperature: Double?
}

struct FMGraphEdge: Decodable {
    let from: Int
    let to: Int
    let relation: String
    let confidence: Double?
}

struct FMGraph: Decodable {
    let nodes: [FMGraphNode]
    let edges: [FMGraphEdge]
}

struct FMFacet: Decodable {
    let id: Int
    let label: String
    let kind: String
    let count: Int
    let temperature: Double
    let last_seen: String?
    let paths: [String]
}

struct FMFacetsResponse: Decodable {
    let kind: String
    let title: String
    let facets: [FMFacet]
    let empty_message: String
}

struct FMExplainEvidence: Decodable {
    let kind: String
    let label: String
    let detail: String
    let date: String?
    let source: String
    let confidence: Double
    let path: String?
}

struct FMExplainRelated: Decodable {
    let path: String
    let label: String
    let relation: String
    let confidence: Double
    let evidence: String
}

struct FMExplainApp: Decodable {
    let name: String
    let events: Int
    let last_seen: String?
}

struct FMExplainResponse: Decodable {
    let file_path: String
    let exists: Bool
    let explanation: String
    let project: String?
    let project_path: String?
    let day: String?
    let first_seen: String?
    let last_seen: String?
    let apps: [FMExplainApp]
    let topics: [String]
    let people: [String]
    let related: [FMExplainRelated]
    let evidence: [FMExplainEvidence]
}

struct FMProvider: Decodable {
    let name: String
    let ready: Bool
    let vision: Bool
    let detail: String
    let note: String
}

struct FMModels: Decodable {
    let `default`: String?
    let default_model: String?
    let providers: [FMProvider]
}

struct FMActivitySettings: Decodable {
    let enabled: Bool
    let paused: Bool
    let privacy_mode: String
    let command_capture: String
    let screen_capture: String
    let watch_external_volumes: Bool
    let retention_days: Int
}

struct FMActivityToday: Decodable {
    let engaged_seconds: Int
    let session_seconds: Int
    let observed_seconds: Int
    let unknown_seconds: Int
    let coverage_percent: Double
    let collector_status: String
    let collector_message: String
    let tracking_since: String?
    let permissions: [String: Bool]
    let missing_permissions: [String]
}

struct FMActivityStatusResponse: Decodable {
    let settings: FMActivitySettings
    let today: FMActivityToday
}

enum Backend {
    private static let processLock = NSLock()
    private static var keyedProcesses: [String: Process] = [:]

    static var projectDir: URL {
        URL(fileURLWithPath: Bundle.main.bundlePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
    }

    static func cancel(_ key: String) {
        processLock.lock()
        let process = keyedProcesses.removeValue(forKey: key)
        processLock.unlock()
        if process?.isRunning == true { process?.terminate() }
    }

    static func runData(_ args: [String], key: String? = nil,
                        completion: @escaping (Data?, String?) -> Void) {
        DispatchQueue.global(qos: .userInitiated).async {
            let process = Process()
            process.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
            process.arguments = [projectDir.appendingPathComponent("file_memory.py").path] + args
            process.currentDirectoryURL = projectDir
            let out = Pipe(), err = Pipe()
            process.standardOutput = out
            process.standardError = err
            do { try process.run() } catch {
                DispatchQueue.main.async { completion(nil, error.localizedDescription) }
                return
            }
            if let key = key {
                processLock.lock()
                let previous = keyedProcesses.updateValue(process, forKey: key)
                processLock.unlock()
                if previous?.isRunning == true { previous?.terminate() }
            }
            let output = BackendProcessOutput.read(stdout: out.fileHandleForReading,
                                                   stderr: err.fileHandleForReading)
            let data = output.stdout
            let errData = output.stderr
            process.waitUntilExit()
            if let key = key {
                processLock.lock()
                if keyedProcesses[key] === process { keyedProcesses.removeValue(forKey: key) }
                processLock.unlock()
            }
            DispatchQueue.main.async {
                let diagnostic = String(data: errData, encoding: .utf8)?
                    .trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                let errText = process.terminationStatus == 0 ? nil
                    : (diagnostic.isEmpty ? "Backend command exited with status \(process.terminationStatus)." : diagnostic)
                completion(data.isEmpty ? nil : data, errText)
            }
        }
    }

    static func decode<T: Decodable>(_ args: [String], _ type: T.Type, key: String? = nil,
                                     completion: @escaping (T?, String?) -> Void) {
        runData(args, key: key) { data, err in
            if err == nil, let data = data,
               let value = try? JSONDecoder().decode(type, from: data) {
                completion(value, nil)
                return
            }
            let raw = data.flatMap { String(data: $0, encoding: .utf8) } ?? "(no output)"
            completion(nil, err ?? "unparseable: \(raw.prefix(200))")
        }
    }
}

// MARK: - Layout helpers

/// Couple a view's width to its container WITHOUT letting the view's size
/// demands chain up to the window. AppKit resizes windows at priority ~500,
/// so a required width coupling lets any default-priority (750) intrinsic
/// width inside silently block window shrinking — the app "won't condense".
/// At 499 the view still fills its container (beats default hugging, 250)
/// but yields and clips when content overflows instead of locking the
/// window. Use for every full-width or viewport-width coupling.
func coupleWidthToViewport(_ content: NSView, _ viewport: NSView) {
    let c = content.widthAnchor.constraint(equalTo: viewport.widthAnchor)
    c.priority = NSLayoutConstraint.Priority(rawValue: 499)
    c.isActive = true
}

/// Companion to coupleWidthToViewport for chrome rows that span the window
/// OUTSIDE any scroll view (toolbar, scope chips, status). Their children's
/// default 750 compression resistance out-ranks the ~500 window-resize
/// priority and sets a hidden floor on window width; at 499 they truncate
/// and squeeze instead. Applies recursively so every label/button yields.
func relaxHorizontalCompression(_ view: NSView) {
    view.setContentCompressionResistancePriority(.init(rawValue: 499),
                                                 for: .horizontal)
    view.subviews.forEach { relaxHorizontalCompression($0) }
}

// MARK: - File result row (selectable, Finder-style)

final class ResultRow: NSStackView {
    let path: String
    var entry: FMEntry?
    var onSelect: ((ResultRow) -> Void)?
    var onActivate: ((String) -> Void)?

    var isSelectedRow = false {
        didSet {
            wantsLayer = true
            layer?.cornerRadius = 6
            layer?.backgroundColor = isSelectedRow
                ? Neon.pink.withAlphaComponent(0.22).cgColor
                : NSColor.clear.cgColor
        }
    }

    init(path: String, title: String, subtitle: String, exists: Bool, compact: Bool) {
        self.path = path
        super.init(frame: .zero)
        orientation = .horizontal
        alignment = .centerY
        spacing = 10
        edgeInsets = NSEdgeInsets(top: compact ? 3 : 6, left: 10, bottom: compact ? 3 : 6, right: 10)

        if !compact {
            let thumb = NSImageView()
            thumb.translatesAutoresizingMaskIntoConstraints = false
            thumb.widthAnchor.constraint(equalToConstant: 40).isActive = true
            thumb.heightAnchor.constraint(equalToConstant: 40).isActive = true
            thumb.imageScaling = .scaleProportionallyUpOrDown
            let ext = (path as NSString).pathExtension.lowercased()
            let imageExts: Set<String> = ["png", "jpg", "jpeg", "gif", "heic", "webp", "tiff", "bmp"]
            if exists, imageExts.contains(ext), let img = NSImage(contentsOfFile: path) {
                thumb.image = img
            } else {
                thumb.image = NSWorkspace.shared.icon(forFile: path)
            }
            Neon.glow(thumb, Neon.pink, radius: 5, opacity: 0.45)
            addArrangedSubview(thumb)
        }

        let text = NSStackView()
        text.orientation = .vertical
        text.alignment = .leading
        text.spacing = 1
        let name = NSTextField(labelWithString: title)
        name.font = .systemFont(ofSize: 13, weight: .semibold)
        name.textColor = exists ? Neon.text : Neon.dim.withAlphaComponent(0.5)
        name.lineBreakMode = .byTruncatingMiddle
        text.addArrangedSubview(name)
        if !subtitle.isEmpty {
            let sub = NSTextField(labelWithString: subtitle)
            sub.font = .systemFont(ofSize: 11)
            sub.textColor = Neon.dim
            sub.lineBreakMode = .byTruncatingTail
            text.addArrangedSubview(sub)
        }
        addArrangedSubview(text)

        let spacer = NSView()
        spacer.setContentHuggingPriority(.defaultLow, for: .horizontal)
        addArrangedSubview(spacer)

        let single = NSClickGestureRecognizer(target: self, action: #selector(clicked))
        single.numberOfClicksRequired = 1
        addGestureRecognizer(single)
        let double = NSClickGestureRecognizer(target: self, action: #selector(activated))
        double.numberOfClicksRequired = 2
        addGestureRecognizer(double)
    }

    required init?(coder: NSCoder) { fatalError("unused") }

    @objc private func clicked() { onSelect?(self) }
    @objc private func activated() { onActivate?(path) }
}

// MARK: - Graph canvas (force-directed memory map)

final class GraphCanvas: NSView {
    struct Node {
        let id: Int
        let label: String
        let type: String
        let filePath: String?
        let heat: Double
        var x: CGFloat
        var y: CGFloat
    }

    private var nodes: [Node] = []
    private var edges: [FMGraphEdge] = []
    private var indexById: [Int: Int] = [:]
    var onNodeSelected: ((Node) -> Void)?

    override var isFlipped: Bool { true }

    func setGraph(_ graph: FMGraph) {
        let count = max(1, graph.nodes.count)
        let width = max(bounds.width, 600), height = max(bounds.height, 420)
        nodes = graph.nodes.enumerated().map { index, node in
            // Start on a circle, then let forces settle it.
            let angle = 2 * CGFloat.pi * CGFloat(index) / CGFloat(count)
            return Node(
                id: node.id, label: node.label, type: node.type,
                filePath: node.file_path, heat: node.temperature ?? 3.0,
                x: width / 2 + cos(angle) * width / 3.2,
                y: height / 2 + sin(angle) * height / 3.2
            )
        }
        edges = graph.edges
        indexById = Dictionary(uniqueKeysWithValues: nodes.enumerated().map { ($1.id, $0) })
        relax(iterations: 220, width: width, height: height)
        needsDisplay = true
    }

    private func relax(iterations: Int, width: CGFloat, height: CGFloat) {
        guard nodes.count > 1 else { return }
        let repulsion: CGFloat = 5200
        let springLength: CGFloat = 95
        let springK: CGFloat = 0.045
        for _ in 0..<iterations {
            var fx = [CGFloat](repeating: 0, count: nodes.count)
            var fy = [CGFloat](repeating: 0, count: nodes.count)
            for i in 0..<nodes.count {
                for j in (i + 1)..<nodes.count {
                    let dx = nodes[i].x - nodes[j].x
                    let dy = nodes[i].y - nodes[j].y
                    let d2 = max(64, dx * dx + dy * dy)
                    let force = repulsion / d2
                    let d = sqrt(d2)
                    fx[i] += force * dx / d; fy[i] += force * dy / d
                    fx[j] -= force * dx / d; fy[j] -= force * dy / d
                }
            }
            for edge in edges {
                guard let a = indexById[edge.from], let b = indexById[edge.to] else { continue }
                let dx = nodes[b].x - nodes[a].x
                let dy = nodes[b].y - nodes[a].y
                let d = max(8, sqrt(dx * dx + dy * dy))
                let force = springK * (d - springLength)
                fx[a] += force * dx / d; fy[a] += force * dy / d
                fx[b] -= force * dx / d; fy[b] -= force * dy / d
            }
            for i in 0..<nodes.count {
                // Gentle gravity to the center keeps islands on canvas.
                fx[i] += (width / 2 - nodes[i].x) * 0.004
                fy[i] += (height / 2 - nodes[i].y) * 0.004
                nodes[i].x = min(width - 20, max(20, nodes[i].x + max(-14, min(14, fx[i]))))
                nodes[i].y = min(height - 20, max(20, nodes[i].y + max(-14, min(14, fy[i]))))
            }
        }
    }

    private func color(for type: String) -> NSColor {
        switch type {
        case "file": return Neon.cyan
        case "claim": return Neon.pink
        default: return Neon.purple
        }
    }

    override func draw(_ dirtyRect: NSRect) {
        Neon.bg.setFill()
        bounds.fill()
        guard let context = NSGraphicsContext.current?.cgContext else { return }

        for edge in edges {
            guard let a = indexById[edge.from], let b = indexById[edge.to] else { continue }
            let alpha = 0.15 + CGFloat(min(5, edge.confidence ?? 3)) / 5.0 * 0.35
            context.setStrokeColor(Neon.purple.withAlphaComponent(alpha).cgColor)
            context.setLineWidth(edge.relation == "supersedes" ? 1.6 : 0.9)
            context.move(to: CGPoint(x: nodes[a].x, y: nodes[a].y))
            context.addLine(to: CGPoint(x: nodes[b].x, y: nodes[b].y))
            context.strokePath()
        }

        let labelHeatFloor = nodes.map(\.heat).sorted(by: >).dropFirst(24).first ?? 0
        for node in nodes {
            let radius = 3.5 + CGFloat(min(5, node.heat)) * 1.6
            let nodeColor = color(for: node.type)
            context.setShadow(offset: .zero, blur: radius * 2.2,
                              color: nodeColor.withAlphaComponent(0.9).cgColor)
            context.setFillColor(nodeColor.cgColor)
            context.fillEllipse(in: CGRect(x: node.x - radius, y: node.y - radius,
                                           width: radius * 2, height: radius * 2))
            context.setShadow(offset: .zero, blur: 0, color: nil)
            if node.heat >= labelHeatFloor {
                let label = node.label.count > 22
                    ? String(node.label.prefix(21)) + "…" : node.label
                (label as NSString).draw(
                    at: CGPoint(x: node.x + radius + 3, y: node.y - 6),
                    withAttributes: [
                        .font: NSFont.systemFont(ofSize: 9),
                        .foregroundColor: Neon.text.withAlphaComponent(0.85),
                    ]
                )
            }
        }
    }

    override func mouseDown(with event: NSEvent) {
        let point = convert(event.locationInWindow, from: nil)
        var best: (Node, CGFloat)?
        for node in nodes {
            let dx = node.x - point.x, dy = node.y - point.y
            let d = sqrt(dx * dx + dy * dy)
            if d < 16, d < (best?.1 ?? .infinity) { best = (node, d) }
        }
        if let (node, _) = best { onNodeSelected?(node) }
    }
}

// MARK: - Main view controller

final class MainViewController: NSViewController, NSSearchFieldDelegate, AVSpeechSynthesizerDelegate,
                               NSTableViewDataSource, NSTableViewDelegate {
    enum Mode: Int {
        case home = 0, files = 1, days = 2, chat = 3, graph = 4, people = 5
        case network = 6
        case virtualMachines = 7
        case notes = 8
        case aiHistory = 9
        case billing = 10
        case projects = 11
        case videos = 12
        case hours = 13
        case applications = 14
    }
    enum Grouping: String { case none = "None", project = "Project", kind = "Kind", date = "Date" }

    private var mode: Mode = .home
    private var baseDir: URL?

    // Finder-anatomy shell
    private let sidebarStack = TopAlignedStackView()
    private let sidebarScroll = NSScrollView()
    private var modeButtons: [Mode: NSButton] = [:]
    private let titleLabel = NSTextField(labelWithString: "Home")
    private let backButton = NSButton()
    private let forwardButton = NSButton()
    private var history: [String] = []      // "mode:N" or "detail:<path>"
    private var historyIndex = -1
    private var navigating = false
    private var scopeButtons: [NSButton] = []
    private var topModeButtons: [Mode: NSButton] = [:]
    private var activeScope = "All Memory"
    private var scopeRow = NSStackView()
    private var contentToolbar = NSView()
    private let searchField = NSSearchField()
    private let gearButton = NSButton()
    private let statusLabel = NSTextField(labelWithString: "")
    private let spinner = NSProgressIndicator()
    private let contentContainer = NSView()
    private weak var liveStatusCard: NSView?
    private var latestStats: FMStats?
    private let journalFetchButton = NSButton()
    private let journalFetchLabel = NSTextField(labelWithString: "Manual only")
    private var journalFetchInProgress = false
    private let listCore = ListCoreClient()
    private var listCoreHealth: ListCoreHealth?
    private var storageExpanded = false
    private var ramExpanded = false
    private var projectTimes: [String: ProjectTimeRecord] = [:]
    private var projectPaths: [String: String] = [:]
    private var projectDisplayNames: [String: String] = [:]
    private var billingView = NSView()
    private let billingStack = TopAlignedStackView()
    private var billingTimer: Timer?
    private var billingElapsedLabels: [String: NSTextField] = [:]
    private var billingAmountLabels: [String: NSTextField] = [:]
    private var billingClientHoursLabels: [String: NSTextField] = [:]
    private var billingClientAmountLabels: [String: NSTextField] = [:]
    private let billingTotalHoursLabel = NSTextField(labelWithString: "0m")
    private let billingTotalAmountLabel = NSTextField(labelWithString: "$0.00")
    private let billingRunningLabel = NSTextField(labelWithString: "0")
    private let billingCurrencyFormatter: NumberFormatter = {
        let formatter = NumberFormatter()
        formatter.numberStyle = .currency
        if #available(macOS 13, *) {
            formatter.currencyCode = Locale.current.currency?.identifier ?? "USD"
        } else {
            formatter.currencyCode = Locale.current.currencyCode ?? "USD"
        }
        formatter.maximumFractionDigits = 2
        return formatter
    }()
    private var daysReloadGeneration = 0

    // Home
    private var homeView = NSView()
    private let homeStack = NSStackView()

    // Network is Perslis's estate control plane. It unifies the existing VM
    // registry with an explicitly inventoried physical lab; it never treats a
    // registered address as authorization to operate that machine.
    private var networkView = NSView()
    private let networkStack = TopAlignedStackView()

    // Virtual Machines is the focused view of the Perslis VM registry —
    // the virtual half of the estate without the physical-lab planes.
    private var vmView = NSView()
    private let vmStack = TopAlignedStackView()

    // Notes — a first-class notes surface (create/edit/delete + semantic
    // "related"). Lives in NotesView.swift; the controller only shows it.
    private let notesPane = NotesPane()
    private let applicationsPane = ApplicationsPane()
    // AI build history ("Time Machine + GitHub" for AI edits). Lives in
    // AIHistoryView.swift; the controller only shows it and calls reload().
    private let aiHistoryPane = AIHistoryPane()
    // Finalized five-minute TinkyStream archive browser + embedded player.
    // Lives in VideoArchiveView.swift; source MP4s remain on the PRO-G40.
    private let videoArchivePane = VideoArchivePane()
    // Hour-by-hour rollup of the day's five-minute recordings. Lives in
    // HoursView.swift; regroups existing analysis, never generates new text.
    private let hoursPane = HoursPane()
    // Unified project workspaces: Git/file history, recovery, Kanban, and the
    // bounded read-only tree LIST Captain uses for project context.
    private let projectWorkspacePane = ProjectWorkspacePane()
    private var preferredProjectWorkspacePath: String?

    // Files (native NSTableView — real selection, keyboard nav, reliable clicks)
    struct FileRow {
        let path: String
        let title: String
        let subtitle: String
        let entry: FMEntry?
        let exists: Bool
        let isHeader: Bool
    }
    private var filesView = NSView()
    private let filesTable = NSTableView()
    private let researchPanel = NSStackView()
    private var researchText = NSTextView()
    private let researchSpinner = NSProgressIndicator()
    private let researchComposer = NSTextField()
    private let researchAskButton = NSButton()
    private let researchComposerRow = NSStackView()
    private var researchScopePath: String?
    private var researchGeneration = 0
    private var filesSearchGeneration = 0
    private var filesData: [FileRow] = []
    private var lastResponse: FMResponse?
    private var selectedPath: String?
    private var selectedEntry: FMEntry?
    private var grouping: Grouping = .none
    private var compactRows = false
    private var toolbarButtons: [NSButton] = []

    // Persistent calendar sidebar (always visible, slides in/out)
    private let daysListStack = TopAlignedStackView()   // holds calendar + day cards
    private var calendarSidebar = NSView()
    private var calendarWidth: NSLayoutConstraint!
    private var calendarVisible = true
    private let calendarToggle = NSButton()

    // Days (journal reader content)
    private var daysView = NSView()
    private var journalText = NSTextView()
    private let writeTodayButton = NSButton()
    private let dayContentStack = TopAlignedStackView()
    private let dayContentScroll = NSScrollView()
    private var selectedDayISO: String?
    private var currentDayDigest: FMDayDigest?
    private var loadedDays: [FMDay] = []
    private var loadedToday = ""
    private var calendarMonthOffset = 0

    // Topics and People are calm projections of the shared evidence graph.
    // The raw graph canvas remains available to the implementation, but the
    // primary UI speaks in human concepts instead of database nodes.
    private var graphWrapper = NSView()
    private let graphCanvas = GraphCanvas()
    private let graphLegend = NSTextField(labelWithString: "")
    private let topicStack = TopAlignedStackView()
    private var peopleView = NSView()
    private let peopleStack = TopAlignedStackView()

    // Native physical viewers are separate, narrowly scoped Perslis processes.
    // Retaining them here keeps their authenticated bridge sessions alive.
    private var physicalViewerProcesses: [String: Process] = [:]
    private var vmLaunchSpecs: [String: VMLaunchSpec] = [:]
    private var vmProcesses: [String: Process] = [:]
    private var vmViewerProcesses: [String: Process] = [:]

    // Detail
    private var detailView = NSView()
    private var detailText = NSTextView()
    private let detailComposer = NSTextField()
    private var detailPath: String?
    private var detailReturnMode: Mode = .files
    private var latestExplanation: FMExplainResponse?
    private var undoFileAction: (() -> Void)?

    // Chat
    private var chatView = NSView()
    private var transcript = NSTextView()
    private let composer = NSTextField()
    private let sendButton = NSButton()
    private let speechButton = NSButton()
    private let speechSynthesizer = AVSpeechSynthesizer()
    private var latestChatReply = ""
    private let sessionPopup = NSPopUpButton()
    private var lastComposerText = ""
    private let railStack = NSStackView()
    private var railPaths: [String] = []
    private let approveRow = NSStackView()
    private let approveLabel = NSTextField(labelWithString: "")
    private var pendingPlanPath: String?

    private var keyMonitor: Any?

    // MARK: layout

    override func loadView() {
        loadProjectTimes()
        searchField.placeholderString = "Search files, images, projects, and memory…"
        searchField.delegate = self
        searchField.target = self
        searchField.action = #selector(searchSubmitted)
        searchField.translatesAutoresizingMaskIntoConstraints = false
        // Prefer 480pt but yield when the window condenses. Must sit BELOW
        // AppKit's window-resize priority (~500) or dragging the window
        // edge inward silently refuses at the header's fitting width.
        let searchWidth = searchField.widthAnchor.constraint(equalToConstant: 480)
        searchWidth.priority = .init(rawValue: 499)
        searchWidth.isActive = true
        searchField.widthAnchor.constraint(greaterThanOrEqualToConstant: 160).isActive = true
        searchField.setContentCompressionResistancePriority(.init(rawValue: 200), for: .horizontal)
        searchField.controlSize = .large

        gearButton.image = NSImage(systemSymbolName: "gearshape", accessibilityDescription: "Menu")
        gearButton.bezelStyle = .texturedRounded
        gearButton.target = self
        gearButton.action = #selector(showGearMenu)
        gearButton.contentTintColor = Neon.pink

        contentContainer.translatesAutoresizingMaskIntoConstraints = false
        buildHomeView()
        buildFilesView()
        buildDaysView()
        buildChatView()
        buildDetailView()
        buildGraphView()
        buildPeopleView()
        buildNetworkView()
        buildVirtualMachinesView()
        buildBillingView()
        pinToContainer(notesPane)
        pinToContainer(applicationsPane)
        pinToContainer(aiHistoryPane)
        pinToContainer(videoArchivePane)
        pinToContainer(hoursPane)
        pinToContainer(projectWorkspacePane)

        spinner.style = .spinning
        spinner.controlSize = .small
        spinner.isDisplayedWhenStopped = false
        statusLabel.font = .systemFont(ofSize: 11)
        statusLabel.textColor = Neon.cyan
        statusLabel.lineBreakMode = .byTruncatingTail
        Neon.glow(statusLabel, Neon.cyan, radius: 6, opacity: 0.7)
        let statusRow = NSStackView(views: [spinner, statusLabel])
        statusRow.orientation = .horizontal
        statusRow.spacing = 6

        let appHeader = buildAppHeader()
        contentToolbar = buildToolbar()
        scopeRow = buildScopeRow()
        // Everything that spans the window outside a scroller must yield
        // below the ~500 window-resize priority or the WINDOW stops
        // shrinking. contentContainer keeps EVERY pane installed (hidden
        // panes still constrain!), so relax the whole tree uniformly —
        // relative priorities inside panes stay identical, only the window
        // now out-ranks them. Views added later inside scroll views are
        // isolated by the 499 viewport couplings and need no treatment.
        [appHeader, contentToolbar, scopeRow, statusRow, contentContainer]
            .forEach(relaxHorizontalCompression)

        let mainColumn = NSStackView(views: [contentToolbar, scopeRow, contentContainer, statusRow])
        mainColumn.orientation = .vertical
        mainColumn.alignment = .leading
        mainColumn.distribution = .fill
        mainColumn.spacing = 12
        mainColumn.edgeInsets = NSEdgeInsets(top: 22, left: 22, bottom: 12, right: 22)
        for sub in [contentToolbar, scopeRow, contentContainer, statusRow] {
            sub.widthAnchor.constraint(equalTo: mainColumn.widthAnchor, constant: -44).isActive = true
        }
        // Non-required floor so the pane condenses with the window instead
        // of deadlocking against the window-driven content height.
        let contentFloor = contentContainer.heightAnchor.constraint(greaterThanOrEqualToConstant: 440)
        contentFloor.priority = .defaultHigh
        contentFloor.isActive = true
        contentContainer.setContentHuggingPriority(.init(rawValue: 1), for: .vertical)

        let sidebar = buildSidebar()
        let calendar = buildCalendarSidebar()

        let body = NSStackView(views: [sidebar, calendar, mainColumn])
        body.orientation = .horizontal
        body.alignment = .top
        body.spacing = 0
        // .fill pins first/last children to the stack edges; the default
        // .gravityAreas clusters children and leaves dead space at the
        // trailing edge when the window is larger than the fitting size.
        body.distribution = .fill
        body.translatesAutoresizingMaskIntoConstraints = false
        mainColumn.setContentHuggingPriority(.defaultLow, for: .horizontal)
        mainColumn.setContentHuggingPriority(.init(rawValue: 1), for: .vertical)

        let shell = NSStackView(views: [appHeader, body])
        shell.orientation = .vertical
        shell.alignment = .leading
        shell.spacing = 0
        shell.distribution = .fill
        appHeader.setContentHuggingPriority(.required, for: .vertical)
        shell.translatesAutoresizingMaskIntoConstraints = false
        coupleWidthToViewport(appHeader, shell)
        coupleWidthToViewport(body, shell)
        body.setContentHuggingPriority(.init(rawValue: 1), for: .vertical)

        let container = NSView()
        container.wantsLayer = true
        container.layer?.backgroundColor = Neon.bg.cgColor
        container.addSubview(shell)
        NSLayoutConstraint.activate([
            shell.topAnchor.constraint(equalTo: container.topAnchor),
            shell.bottomAnchor.constraint(equalTo: container.bottomAnchor),
            shell.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            shell.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            // No size constraints on the container: as the window's content
            // view its frame is window-driven, and any required internal
            // minimum that disagrees with window.minSize makes Auto Layout
            // break constraints unpredictably instead of condensing.
            sidebar.heightAnchor.constraint(equalTo: body.heightAnchor),
            calendar.heightAnchor.constraint(equalTo: body.heightAnchor),
            mainColumn.heightAnchor.constraint(equalTo: body.heightAnchor),
        ])

        // Only the main column carries the black stage; the sidebar's
        // vibrant material frosts against the desktop for the native look.
        mainColumn.wantsLayer = true
        mainColumn.layer?.backgroundColor = Neon.bg.cgColor
        let atmosphere = CAGradientLayer()
        atmosphere.colors = [
            NSColor(srgbRed: 0.025, green: 0.075, blue: 0.110, alpha: 1).cgColor,
            Neon.bg.cgColor,
            NSColor(srgbRed: 0.050, green: 0.065, blue: 0.090, alpha: 1).cgColor,
        ]
        atmosphere.locations = [0, 0.56, 1]
        atmosphere.startPoint = CGPoint(x: 0, y: 1)
        atmosphere.endPoint = CGPoint(x: 1, y: 0)
        atmosphere.frame = mainColumn.bounds
        atmosphere.autoresizingMask = [.layerWidthSizable, .layerHeightSizable]
        mainColumn.layer?.insertSublayer(atmosphere, at: 0)

        view = container

        // The signed-off experience is journal-first: opening List should
        // immediately answer "what did I do?" instead of showing utilities.
        showMode(.days)
        Backend.decode(["info"], FMInfo.self) { [weak self] info, _ in
            guard let self = self else { return }
            if let info = info {
                self.baseDir = URL(fileURLWithPath: info.base_dir)
                self.setStatus("memory v\(info.version) ready")
            } else {
                self.setStatus("backend unavailable — run doctor from ⚙")
            }
        }
        // Days is the launch view, so Home may never run its stats request.
        // Populate the shared sidebar immediately so real active projects and
        // memory totals are present no matter which screen opens first.
        Backend.decode(["stats", "--json"], FMStats.self) { [weak self] stats, _ in
            guard let self = self, let stats = stats else { return }
            self.rebuildSidebar(stats: stats)
        }
    }

    private func pinToContainer(_ subview: NSView) {
        subview.translatesAutoresizingMaskIntoConstraints = false
        contentContainer.addSubview(subview)
        NSLayoutConstraint.activate([
            subview.topAnchor.constraint(equalTo: contentContainer.topAnchor),
            subview.bottomAnchor.constraint(equalTo: contentContainer.bottomAnchor),
            subview.leadingAnchor.constraint(equalTo: contentContainer.leadingAnchor),
            subview.trailingAnchor.constraint(equalTo: contentContainer.trailingAnchor),
        ])
    }

    private func attr(_ text: String, _ color: NSColor, size: CGFloat = 13,
                      bold: Bool = false, mono: Bool = false) -> NSAttributedString {
        let font = mono
            ? NSFont.monospacedSystemFont(ofSize: size, weight: bold ? .semibold : .regular)
            : (bold ? NSFont.boldSystemFont(ofSize: size) : NSFont.systemFont(ofSize: size))
        return NSAttributedString(string: text, attributes: [
            .foregroundColor: color,
            .font: font,
        ])
    }

    // MARK: Finder-anatomy shell — sidebar, toolbar, scope bar, history

    private func sidebarHeader(_ text: String) -> NSTextField {
        let label = NSTextField(labelWithString: text)
        label.font = .boldSystemFont(ofSize: 10)
        label.textColor = Neon.dim
        return label
    }

    private func sidebarButton(_ title: String, symbol: String?, action: Selector,
                               id: String) -> NSButton {
        let button = NSButton(title: title, target: self, action: action)
        button.bezelStyle = .regularSquare
        button.isBordered = false
        button.alignment = .left
        button.contentTintColor = Neon.dim
        button.font = .systemFont(ofSize: 13, weight: .medium)
        if let symbol = symbol {
            button.image = NSImage(systemSymbolName: symbol, accessibilityDescription: title)
            button.imagePosition = .imageLeading
        }
        button.identifier = NSUserInterfaceItemIdentifier(id)
        button.translatesAutoresizingMaskIntoConstraints = false
        button.heightAnchor.constraint(equalToConstant: 34).isActive = true
        return button
    }

    private func buildSidebar() -> NSView {
        sidebarStack.orientation = .vertical
        sidebarStack.alignment = .leading
        sidebarStack.spacing = 3
        sidebarStack.edgeInsets = NSEdgeInsets(top: 20, left: 14, bottom: 14, right: 12)
        sidebarStack.translatesAutoresizingMaskIntoConstraints = false

        sidebarScroll.hasVerticalScroller = true
        sidebarScroll.autohidesScrollers = true
        sidebarScroll.drawsBackground = false
        sidebarScroll.documentView = sidebarStack
        sidebarScroll.translatesAutoresizingMaskIntoConstraints = false
        coupleWidthToViewport(sidebarStack, sidebarScroll)

        // List sidebar: a quiet, solid navigation plane under the app header.
        let container = NSView()
        container.wantsLayer = true
        container.layer?.backgroundColor = Neon.sidebar.cgColor
        container.layer?.borderWidth = 0
        container.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(sidebarScroll)
        NSLayoutConstraint.activate([
            sidebarScroll.topAnchor.constraint(equalTo: container.topAnchor),
            sidebarScroll.bottomAnchor.constraint(equalTo: container.bottomAnchor),
            sidebarScroll.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            sidebarScroll.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            container.widthAnchor.constraint(equalToConstant: 240),
        ])
        rebuildSidebar(stats: nil)
        return container
    }

    private func fullWidth(_ view: NSView) {
        view.translatesAutoresizingMaskIntoConstraints = false
        sidebarStack.addArrangedSubview(view)
        // Arranged views with explicit width constraints bypass NSStackView's
        // edgeInsets, so apply the sidebar gutter here as well. This keeps nav
        // icons, actions, projects, and status cards off both window edges.
        view.leadingAnchor.constraint(equalTo: sidebarStack.leadingAnchor,
                                      constant: 14).isActive = true
        view.trailingAnchor.constraint(equalTo: sidebarStack.trailingAnchor,
                                       constant: -14).isActive = true
    }

    private func navItem(_ title: String, symbol: String, target: Mode) -> NSButton {
        let button = NSButton(title: "  " + title, target: self,
                              action: #selector(sidebarModePicked(_:)))
        button.bezelStyle = .regularSquare
        button.isBordered = false
        button.alignment = .left
        button.image = NSImage(systemSymbolName: symbol, accessibilityDescription: title)
        button.imagePosition = .imageLeading
        button.font = .systemFont(ofSize: 13, weight: .medium)
        button.identifier = NSUserInterfaceItemIdentifier("mode:\(target.rawValue)")
        button.wantsLayer = true
        button.layer?.cornerRadius = 7
        button.heightAnchor.constraint(equalToConstant: 34).isActive = true
        modeButtons[target] = button
        return button
    }

    private func rebuildSidebar(stats: FMStats?) {
        if let stats = stats { latestStats = stats }
        sidebarStack.arrangedSubviews.forEach { $0.removeFromSuperview() }
        modeButtons.removeAll()

        // Overview (Home)
        fullWidth(navItem("Overview", symbol: "house", target: .home))
        fullWidth(navItem("Network", symbol: "network", target: .network))
        sidebarStack.setCustomSpacing(14, after: sidebarStack.arrangedSubviews.last!)

        // MEMORY section — List order.
        sidebarStack.addArrangedSubview(sidebarHeader("MEMORY"))
        fullWidth(navItem("Days", symbol: "calendar", target: .days))
        fullWidth(navItem("Hours", symbol: "clock", target: .hours))
        fullWidth(navItem("Videos", symbol: "play.rectangle.on.rectangle", target: .videos))
        fullWidth(navItem("Chat", symbol: "bubble.left.and.bubble.right", target: .chat))
        fullWidth(navItem("Notes", symbol: "note.text", target: .notes))
        fullWidth(navItem("Applications", symbol: "shippingbox", target: .applications))
        fullWidth(navItem("AI History", symbol: "clock.arrow.circlepath", target: .aiHistory))
        fullWidth(navItem("Files", symbol: "doc.text", target: .files))
        fullWidth(navItem("Topics", symbol: "globe", target: .graph))
        fullWidth(navItem("People", symbol: "person.2", target: .people))
        fullWidth(navItem("Virtual Machines", symbol: "desktopcomputer", target: .virtualMachines))

        sidebarStack.setCustomSpacing(10, after: sidebarStack.arrangedSubviews.last!)
        sidebarStack.addArrangedSubview(sidebarHeader("WORK"))
        fullWidth(navItem("Projects", symbol: "hammer", target: .projects))
        fullWidth(navItem("Client Hours", symbol: "dollarsign.circle", target: .billing))

        // ACTIVE PROJECTS — REAL git repos with recent commits (what you're
        // actually building), not the capture tool's internal buckets.
        let dotColors: [NSColor] = [Neon.orange, Neon.green, Neon.cyan, Neon.purple, Neon.red]
        let projects = stats?.active_projects ?? []
        projectPaths.removeAll()
        projectDisplayNames.removeAll()
        for project in projects {
            let key = project.path ?? project.name
            if key != project.name, projectTimes[key] == nil,
               var legacy = projectTimes.removeValue(forKey: project.name) {
                legacy.projectName = project.name
                legacy.projectPath = project.path
                projectTimes[key] = legacy
                saveProjectTimes()
            }
            projectDisplayNames[key] = project.name
            if let path = project.path { projectPaths[key] = path }
        }
        for (key, record) in projectTimes {
            projectDisplayNames[key] = record.projectName ?? projectDisplayNames[key] ?? URL(fileURLWithPath: key).lastPathComponent
            if let path = record.projectPath, !path.isEmpty { projectPaths[key] = path }
        }
        if !projects.isEmpty {
            sidebarStack.setCustomSpacing(10, after: sidebarStack.arrangedSubviews.last!)
            sidebarStack.addArrangedSubview(sidebarHeader("ACTIVE PROJECTS"))
            for (index, project) in projects.prefix(6).enumerated() {
                fullWidth(projectRow(project.name, key: project.path ?? project.name, count: project.count,
                                     color: dotColors[index % dotColors.count]))
            }
        }

        // QUICK ACTIONS — bordered pill buttons.
        sidebarStack.setCustomSpacing(10, after: sidebarStack.arrangedSubviews.last!)
        sidebarStack.addArrangedSubview(sidebarHeader("QUICK ACTIONS"))
        fullWidth(quickAction("Capture Screenshot", symbol: "camera", shortcut: "⌘S",
                              action: #selector(quickCapture)))
        fullWidth(quickAction("New Note", symbol: "square.and.pencil", shortcut: "⌘N",
                              action: #selector(quickNote)))
        fullWidth(quickAction("Ask List", symbol: "sparkle.magnifyingglass", shortcut: "⌘J",
                              action: #selector(quickAsk)))

        // SYSTEM STATUS card.
        sidebarStack.setCustomSpacing(10, after: sidebarStack.arrangedSubviews.last!)
        let liveCard = statusCard(stats ?? latestStats)
        fullWidth(liveCard)
        liveStatusCard = liveCard

        highlightSidebar()
        DispatchQueue.main.async { [weak self] in
            guard let self = self else { return }
            self.sidebarScroll.contentView.scroll(to: .zero)
            self.sidebarScroll.reflectScrolledClipView(self.sidebarScroll.contentView)
        }
    }

    private func projectRow(_ name: String, key: String, count: Int, color: NSColor) -> NSView {
        let dot = NSTextField(labelWithString: "●")
        dot.textColor = color
        dot.font = .systemFont(ofSize: 11)
        let label = NSTextField(labelWithString: name)
        label.font = .systemFont(ofSize: 13, weight: .medium)
        label.textColor = Neon.text
        label.lineBreakMode = .byTruncatingTail
        let record = projectTimes[key] ?? projectTimes[name]
        let elapsed = elapsedSeconds(record)
        let detail = !isRunning(record)
            ? (elapsed > 0 ? compactDuration(Int(elapsed)) : "\(count)")
            : "● \(compactDuration(Int(elapsed)))"
        let time = NSTextField(labelWithString: detail)
        time.font = .systemFont(ofSize: 11, weight: isRunning(record) ? .semibold : .regular)
        time.textColor = isRunning(record) ? Neon.green : Neon.dim
        time.toolTip = elapsed > 0 ? billingSummary(key) : "\(count) recent commits"
        let row = NSStackView(views: [dot, label, NSView(), time])
        row.orientation = .horizontal
        row.spacing = 9
        row.edgeInsets = NSEdgeInsets(top: 2, left: 4, bottom: 2, right: 2)
        let click = NSClickGestureRecognizer(target: self, action: #selector(projectClicked(_:)))
        row.addGestureRecognizer(click)
        row.identifier = NSUserInterfaceItemIdentifier("project:\(key)")
        return row
    }

    @objc private func projectClicked(_ g: NSClickGestureRecognizer) {
        guard let id = g.view?.identifier?.rawValue else { return }
        let key = String(id.dropFirst("project:".count))
        preferredProjectWorkspacePath = projectPaths[key] ?? key
        showMode(.projects)
    }

    private func elapsedSeconds(_ record: ProjectTimeRecord?) -> TimeInterval {
        guard let record = record else { return 0 }
        let now = Date()
        let sessionSeconds = (record.sessions ?? []).reduce(0.0) { total, session in
            total + max(0, (session.endedAt ?? now).timeIntervalSince(session.startedAt))
        }
        return record.seconds + sessionSeconds
            + (record.runningSince.map { max(0, now.timeIntervalSince($0)) } ?? 0)
    }

    private func isRunning(_ record: ProjectTimeRecord?) -> Bool {
        guard let record else { return false }
        return record.runningSince != nil || record.sessions?.last?.endedAt == nil && !(record.sessions?.isEmpty ?? true)
    }

    private func billableAmount(_ record: ProjectTimeRecord?) -> Double {
        guard let record else { return 0 }
        let now = Date()
        let legacyRate = Double(record.legacyRateCents ?? Int64((record.hourlyRate * 100).rounded())) / 100
        var amount = record.seconds / 3600 * legacyRate
        if let started = record.runningSince {
            amount += max(0, now.timeIntervalSince(started)) / 3600 * legacyRate
        }
        for session in record.sessions ?? [] {
            let seconds = max(0, (session.endedAt ?? now).timeIntervalSince(session.startedAt))
            amount += seconds / 3600 * (Double(session.rateCentsPerHour) / 100)
        }
        return amount
    }

    private func billingSummary(_ key: String) -> String {
        guard let record = projectTimes[key] else { return "Not tracked yet" }
        let seconds = elapsedSeconds(record)
        return "\(compactDuration(Int(seconds))) · \(money(billableAmount(record))) billable at \(money(record.hourlyRate))/hr"
    }

    private func loadProjectTimes() {
        guard let data = UserDefaults.standard.data(forKey: "projectTimeRecords.v1"),
              let records = try? JSONDecoder().decode([String: ProjectTimeRecord].self, from: data) else { return }
        projectTimes = records
        var migrated = false
        for key in projectTimes.keys {
            guard var record = projectTimes[key] else { continue }
            if record.legacyRateCents == nil {
                record.legacyRateCents = Int64((record.hourlyRate * 100).rounded())
                migrated = true
            }
            if let started = record.runningSince {
                var sessions = record.sessions ?? []
                sessions.append(ProjectTimeSession(
                    startedAt: started, endedAt: nil,
                    rateCentsPerHour: Int64((record.hourlyRate * 100).rounded())
                ))
                record.sessions = sessions
                record.runningSince = nil
                migrated = true
            } else if record.sessions == nil {
                record.sessions = []
                migrated = true
            }
            projectTimes[key] = record
        }
        if migrated { saveProjectTimes() }
    }

    private func saveProjectTimes() {
        guard let data = try? JSONEncoder().encode(projectTimes) else { return }
        UserDefaults.standard.set(data, forKey: "projectTimeRecords.v1")
    }

    private func startTracking(_ key: String) {
        for otherKey in projectTimes.keys where otherKey != key {
            guard var other = projectTimes[otherKey], isRunning(other) else { continue }
            if other.runningSince != nil {
                other.seconds += max(0, Date().timeIntervalSince(other.runningSince!))
                other.runningSince = nil
            }
            if var sessions = other.sessions, let index = sessions.indices.last,
               sessions[index].endedAt == nil {
                sessions[index].endedAt = Date()
                other.sessions = sessions
            }
            projectTimes[otherKey] = other
        }
        var record = projectTimes[key] ?? ProjectTimeRecord(projectName: projectDisplayNames[key],
                                                            projectPath: projectPaths[key],
                                                            seconds: 0, hourlyRate: 150,
                                                            runningSince: nil)
        record.projectName = record.projectName ?? projectDisplayNames[key]
        record.projectPath = record.projectPath ?? projectPaths[key]
        if !isRunning(record) {
            var sessions = record.sessions ?? []
            sessions.append(ProjectTimeSession(
                startedAt: Date(), endedAt: nil,
                rateCentsPerHour: Int64((record.hourlyRate * 100).rounded())
            ))
            record.sessions = sessions
        }
        projectTimes[key] = record
        saveProjectTimes()
        rebuildSidebar(stats: latestStats)
    }

    private func stopTracking(_ key: String) {
        guard var record = projectTimes[key], isRunning(record) else { return }
        if let started = record.runningSince {
            record.seconds += max(0, Date().timeIntervalSince(started))
            record.runningSince = nil
        }
        if var sessions = record.sessions, let index = sessions.indices.last,
           sessions[index].endedAt == nil {
            sessions[index].endedAt = Date()
            record.sessions = sessions
        }
        projectTimes[key] = record
        saveProjectTimes()
        rebuildSidebar(stats: latestStats)
    }

    private func openProjectTerminal(_ key: String) {
        let name = projectDisplayNames[key] ?? projectTimes[key]?.projectName ?? URL(fileURLWithPath: key).lastPathComponent
        guard let path = projectPaths[key] ?? projectTimes[key]?.projectPath,
              FileManager.default.fileExists(atPath: path) else {
            setStatus("project folder is unavailable", busy: false)
            return
        }
        startTracking(key)
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/open")
        process.arguments = ["-a", "Terminal", path]
        do { try process.run(); setStatus("tracking \(name) · terminal opened") }
        catch { stopTracking(key); setStatus("could not open Terminal: \(error.localizedDescription)", busy: false) }
    }

    private func showProjectTimer(_ key: String) {
        let name = projectDisplayNames[key] ?? projectTimes[key]?.projectName ?? URL(fileURLWithPath: key).lastPathComponent
        let running = isRunning(projectTimes[key])
        let alert = NSAlert()
        alert.messageText = name
        alert.informativeText = "\(billingSummary(key))\n\(projectPaths[key] ?? projectTimes[key]?.projectPath ?? "Project folder unavailable")"
        alert.addButton(withTitle: running ? "Stop tracking" : "Open Terminal & Track")
        alert.addButton(withTitle: "Set hourly rate")
        alert.addButton(withTitle: "View project files")
        switch alert.runModal() {
        case .alertFirstButtonReturn:
            if running { stopTracking(key) } else { openProjectTerminal(key) }
        case .alertSecondButtonReturn: setProjectRate(key)
        case .alertThirdButtonReturn:
            searchField.stringValue = name; showMode(.files); runSearch()
        default: break
        }
    }

    private func setProjectRate(_ key: String) {
        let name = projectDisplayNames[key] ?? projectTimes[key]?.projectName ?? URL(fileURLWithPath: key).lastPathComponent
        let field = NSTextField(string: String(format: "%.2f", projectTimes[key]?.hourlyRate ?? 150))
        field.frame = NSRect(x: 0, y: 0, width: 220, height: 24)
        let alert = NSAlert()
        alert.messageText = "Hourly billing rate for \(name)"
        alert.informativeText = "Enter the amount billed per tracked hour."
        alert.accessoryView = field
        alert.addButton(withTitle: "Save rate"); alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn, let rate = Double(field.stringValue),
              rate.isFinite, rate >= 0 else { return }
        var record = projectTimes[key] ?? ProjectTimeRecord(projectName: name,
                                                            projectPath: projectPaths[key],
                                                            seconds: 0, hourlyRate: rate,
                                                            runningSince: nil)
        record.hourlyRate = rate; projectTimes[key] = record; saveProjectTimes(); rebuildSidebar(stats: latestStats)
    }

    // MARK: Client hours and financials

    private func buildBillingView() {
        let scroll = semanticScroll(stack: billingStack)
        billingStack.spacing = 12
        billingView = scroll
        pinToContainer(scroll)
    }

    private func money(_ value: Double) -> String {
        billingCurrencyFormatter.string(from: NSNumber(value: value)) ?? String(format: "$%.2f", value)
    }

    private func billingMetricCard(_ label: NSTextField, caption: String,
                                   detail: String, color: NSColor) -> NSView {
        label.font = .monospacedDigitSystemFont(ofSize: 25, weight: .bold)
        label.textColor = color
        let captionLabel = NSTextField(labelWithString: caption.uppercased())
        captionLabel.font = .systemFont(ofSize: 10, weight: .semibold)
        captionLabel.textColor = Neon.dim
        let detailLabel = NSTextField(labelWithString: detail)
        detailLabel.font = .systemFont(ofSize: 9)
        detailLabel.textColor = Neon.dim
        let stack = NSStackView(views: [label, captionLabel, detailLabel])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 3
        stack.edgeInsets = NSEdgeInsets(top: 14, left: 15, bottom: 13, right: 15)
        Neon.card(stack, radius: 11)
        return stack
    }

    private func billingButton(_ title: String, symbol: String, action: Selector,
                               key: String? = nil, primary: Bool = false) -> NSButton {
        let button = NSButton(title: title, target: self, action: action)
        button.image = NSImage(systemSymbolName: symbol, accessibilityDescription: title)
        button.imagePosition = .imageLeading
        button.bezelStyle = .rounded
        button.controlSize = .small
        button.contentTintColor = primary ? Neon.cyan : Neon.text
        if let key { button.identifier = NSUserInterfaceItemIdentifier("billing:\(key)") }
        return button
    }

    private func billingKey(_ sender: NSButton) -> String? {
        guard let raw = sender.identifier?.rawValue, raw.hasPrefix("billing:") else { return nil }
        return String(raw.dropFirst("billing:".count))
    }

    private func loadBillingDashboard() {
        billingStack.arrangedSubviews.forEach { $0.removeFromSuperview() }
        billingElapsedLabels.removeAll()
        billingAmountLabels.removeAll()
        billingClientHoursLabels.removeAll()
        billingClientAmountLabels.removeAll()

        let title = NSTextField(labelWithString: "Client Hours & Financials")
        title.font = .boldSystemFont(ofSize: 25)
        title.textColor = Neon.text
        let subtitle = NSTextField(wrappingLabelWithString:
            "Run a project in its assigned Terminal, track one billable clock at a time, and see earned revenue update live.")
        subtitle.font = .systemFont(ofSize: 12)
        subtitle.textColor = Neon.dim
        subtitle.maximumNumberOfLines = 2
        let words = NSStackView(views: [title, subtitle])
        words.orientation = .vertical; words.alignment = .leading; words.spacing = 4
        let add = billingButton("Add Client Project", symbol: "plus", action: #selector(addBillingProject), primary: true)
        let export = billingButton("Export CSV", symbol: "square.and.arrow.up", action: #selector(exportBillingCSV))
        let actions = NSStackView(views: [add, export]); actions.orientation = .horizontal; actions.spacing = 7
        let header = NSStackView(views: [words, NSView(), actions])
        header.orientation = .horizontal; header.alignment = .centerY; header.spacing = 12
        billingStack.addArrangedSubview(header)
        header.widthAnchor.constraint(equalTo: billingStack.widthAnchor, constant: -16).isActive = true

        let clientCountLabel = NSTextField(labelWithString: "0")
        let metrics = NSStackView(views: [
            billingMetricCard(billingTotalHoursLabel, caption: "Billable time", detail: "all tracked projects", color: Neon.purple),
            billingMetricCard(billingTotalAmountLabel, caption: "Earned", detail: "hours × saved rates", color: Neon.green),
            billingMetricCard(billingRunningLabel, caption: "Running now", detail: "one timer maximum", color: Neon.orange),
            billingMetricCard(clientCountLabel, caption: "Clients", detail: "assigned accounts", color: Neon.cyan),
        ])
        metrics.orientation = .horizontal; metrics.distribution = .fillEqually; metrics.spacing = 9
        billingStack.addArrangedSubview(metrics)
        metrics.widthAnchor.constraint(equalTo: billingStack.widthAnchor, constant: -16).isActive = true
        let clients = Set(projectTimes.values.compactMap { record -> String? in
            guard let client = record.client?.trimmingCharacters(in: .whitespacesAndNewlines), !client.isEmpty else { return nil }
            return client
        })
        clientCountLabel.stringValue = "\(clients.count)"

        billingStack.addArrangedSubview(homeHeader("CLIENT PROJECTS"))
        let keys = Set(projectDisplayNames.keys).union(projectTimes.keys).sorted { left, right in
            let leftRunning = isRunning(projectTimes[left])
            let rightRunning = isRunning(projectTimes[right])
            if leftRunning != rightRunning { return leftRunning }
            let leftName = projectDisplayNames[left] ?? projectTimes[left]?.projectName ?? left
            let rightName = projectDisplayNames[right] ?? projectTimes[right]?.projectName ?? right
            return leftName.localizedCaseInsensitiveCompare(rightName) == .orderedAscending
        }
        if keys.isEmpty {
            let empty = NSTextField(wrappingLabelWithString:
                "No client projects yet. Add a project folder, client, and hourly rate to begin tracking.")
            empty.font = .systemFont(ofSize: 12); empty.textColor = Neon.dim
            let card = NSStackView(views: [empty]); card.edgeInsets = NSEdgeInsets(top: 20, left: 18, bottom: 20, right: 18)
            Neon.card(card, radius: 11); billingStack.addArrangedSubview(card)
            card.widthAnchor.constraint(equalTo: billingStack.widthAnchor, constant: -16).isActive = true
        } else {
            let grouped = Dictionary(grouping: keys) { key -> String in
                let client = projectTimes[key]?.client?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
                return client.isEmpty ? "Unassigned" : client
            }
            let clientsInOrder = grouped.keys.sorted {
                if $0 == "Unassigned" { return false }
                if $1 == "Unassigned" { return true }
                return $0.localizedCaseInsensitiveCompare($1) == .orderedAscending
            }
            for client in clientsInOrder {
                let clientName = NSTextField(labelWithString: client)
                clientName.font = .systemFont(ofSize: 13, weight: .semibold)
                clientName.textColor = client == "Unassigned" ? Neon.orange : Neon.cyan
                let hours = NSTextField(labelWithString: "0m")
                hours.font = .monospacedDigitSystemFont(ofSize: 11, weight: .semibold); hours.textColor = Neon.text
                let amount = NSTextField(labelWithString: "$0.00")
                amount.font = .monospacedDigitSystemFont(ofSize: 11, weight: .semibold); amount.textColor = Neon.green
                billingClientHoursLabels[client] = hours; billingClientAmountLabels[client] = amount
                let clientHeader = NSStackView(views: [clientName, NSView(), hours, amount])
                clientHeader.orientation = .horizontal; clientHeader.alignment = .centerY; clientHeader.spacing = 14
                billingStack.addArrangedSubview(clientHeader)
                clientHeader.widthAnchor.constraint(equalTo: billingStack.widthAnchor, constant: -24).isActive = true
                for key in grouped[client] ?? [] {
                    let card = billingProjectCard(key)
                    billingStack.addArrangedSubview(card)
                    card.widthAnchor.constraint(equalTo: billingStack.widthAnchor, constant: -16).isActive = true
                }
            }
        }
        updateBillingLabels()
    }

    private func billingProjectCard(_ key: String) -> NSView {
        let record = projectTimes[key]
        let name = projectDisplayNames[key] ?? record?.projectName ?? URL(fileURLWithPath: key).lastPathComponent
        let running = isRunning(record)
        let dot = NSTextField(labelWithString: running ? "● LIVE" : "○ STOPPED")
        dot.font = .systemFont(ofSize: 9, weight: .bold)
        dot.textColor = running ? Neon.green : Neon.dim
        let nameLabel = NSTextField(labelWithString: name)
        nameLabel.font = .systemFont(ofSize: 15, weight: .semibold); nameLabel.textColor = Neon.text
        let client = NSTextField(labelWithString: record?.client?.isEmpty == false ? record!.client! : "Unassigned client")
        client.font = .systemFont(ofSize: 11); client.textColor = record?.client?.isEmpty == false ? Neon.cyan : Neon.orange
        let identity = NSStackView(views: [nameLabel, client]); identity.orientation = .vertical; identity.alignment = .leading; identity.spacing = 2
        let path = projectPaths[key] ?? record?.projectPath
        let location = NSTextField(labelWithString: path ?? "No terminal folder assigned")
        location.font = .monospacedSystemFont(ofSize: 9, weight: .regular); location.textColor = Neon.dim
        location.lineBreakMode = .byTruncatingMiddle; location.toolTip = path
        let heading = NSStackView(views: [dot, identity, NSView(), location])
        heading.orientation = .horizontal; heading.alignment = .centerY; heading.spacing = 10

        let elapsed = NSTextField(labelWithString: "0m")
        let amount = NSTextField(labelWithString: "$0.00")
        billingElapsedLabels[key] = elapsed; billingAmountLabels[key] = amount
        let rate = NSTextField(labelWithString: money(record?.hourlyRate ?? 150) + "/hr")
        let timeMetric = billingInlineMetric(elapsed, caption: "TRACKED")
        let rateMetric = billingInlineMetric(rate, caption: "RATE")
        let amountMetric = billingInlineMetric(amount, caption: "EARNED")
        let inline = NSStackView(views: [timeMetric, rateMetric, amountMetric, NSView()])
        inline.orientation = .horizontal; inline.spacing = 22

        let terminal = billingButton("Open Terminal & Track", symbol: "terminal", action: #selector(openBillingTerminal(_:)), key: key, primary: true)
        terminal.isEnabled = path != nil
        let toggle = billingButton(running ? "Stop Timer" : "Start Timer", symbol: running ? "stop.fill" : "play.fill", action: #selector(toggleBillingTimer(_:)), key: key)
        let edit = billingButton("Client & Rate", symbol: "slider.horizontal.3", action: #selector(editBillingProject(_:)), key: key)
        let buttons = NSStackView(views: [terminal, toggle, edit, NSView()]); buttons.orientation = .horizontal; buttons.spacing = 7

        let stack = NSStackView(views: [heading, divider(), inline, buttons])
        stack.orientation = .vertical; stack.alignment = .leading; stack.spacing = 9
        stack.edgeInsets = NSEdgeInsets(top: 13, left: 15, bottom: 13, right: 15)
        heading.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -30).isActive = true
        buttons.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -30).isActive = true
        Neon.card(stack, radius: 11)
        return stack
    }

    private func billingInlineMetric(_ value: NSTextField, caption: String) -> NSView {
        value.font = .monospacedDigitSystemFont(ofSize: 15, weight: .semibold); value.textColor = Neon.text
        let label = NSTextField(labelWithString: caption); label.font = .systemFont(ofSize: 8, weight: .bold); label.textColor = Neon.dim
        let stack = NSStackView(views: [value, label]); stack.orientation = .vertical; stack.alignment = .leading; stack.spacing = 1
        stack.widthAnchor.constraint(greaterThanOrEqualToConstant: 100).isActive = true
        return stack
    }

    private func updateBillingLabels() {
        var totalSeconds: TimeInterval = 0
        var totalAmount = 0.0
        var running = 0
        var clientSeconds: [String: TimeInterval] = [:]
        var clientAmounts: [String: Double] = [:]
        for (key, record) in projectTimes {
            let seconds = elapsedSeconds(record)
            let amount = billableAmount(record)
            totalSeconds += seconds; totalAmount += amount
            if isRunning(record) { running += 1 }
            let client = record.client?.trimmingCharacters(in: .whitespacesAndNewlines)
            let clientKey = client?.isEmpty == false ? client! : "Unassigned"
            clientSeconds[clientKey, default: 0] += seconds
            clientAmounts[clientKey, default: 0] += amount
            billingElapsedLabels[key]?.stringValue = compactDuration(Int(seconds))
            billingAmountLabels[key]?.stringValue = money(amount)
        }
        for (client, label) in billingClientHoursLabels {
            label.stringValue = compactDuration(Int(clientSeconds[client] ?? 0))
        }
        for (client, label) in billingClientAmountLabels {
            label.stringValue = money(clientAmounts[client] ?? 0)
        }
        billingTotalHoursLabel.stringValue = compactDuration(Int(totalSeconds))
        billingTotalAmountLabel.stringValue = money(totalAmount)
        billingRunningLabel.stringValue = "\(running)"
    }

    @objc private func toggleBillingTimer(_ sender: NSButton) {
        guard let key = billingKey(sender) else { return }
        if isRunning(projectTimes[key]) { stopTracking(key) } else { startTracking(key) }
        loadBillingDashboard()
    }

    @objc private func openBillingTerminal(_ sender: NSButton) {
        guard let key = billingKey(sender) else { return }
        openProjectTerminal(key)
        loadBillingDashboard()
    }

    @objc private func addBillingProject() {
        let panel = NSOpenPanel()
        panel.title = "Choose the client project folder"
        panel.prompt = "Use Project"
        panel.canChooseFiles = false; panel.canChooseDirectories = true; panel.allowsMultipleSelection = false
        guard panel.runModal() == .OK, let url = panel.url else { return }
        configureBillingProject(key: url.standardizedFileURL.path,
                                suggestedName: url.lastPathComponent,
                                projectPath: url.path)
    }

    @objc private func editBillingProject(_ sender: NSButton) {
        guard let key = billingKey(sender) else { return }
        configureBillingProject(key: key,
                                suggestedName: projectDisplayNames[key] ?? projectTimes[key]?.projectName ?? "Project",
                                projectPath: projectPaths[key] ?? projectTimes[key]?.projectPath)
    }

    private func configureBillingProject(key: String, suggestedName: String, projectPath: String?) {
        let existing = projectTimes[key]
        let projectField = NSTextField(string: existing?.projectName ?? suggestedName)
        let clientField = NSTextField(string: existing?.client ?? "")
        let rateField = NSTextField(string: String(format: "%.2f", existing?.hourlyRate ?? 150))
        let form = NSStackView(); form.orientation = .vertical; form.alignment = .leading; form.spacing = 7
        for (caption, field) in [("Project", projectField), ("Client", clientField), ("Hourly rate", rateField)] {
            let label = NSTextField(labelWithString: caption); label.font = .systemFont(ofSize: 10, weight: .semibold); label.textColor = Neon.dim
            field.widthAnchor.constraint(equalToConstant: 300).isActive = true
            form.addArrangedSubview(label); form.addArrangedSubview(field)
        }
        let alert = NSAlert(); alert.messageText = existing == nil ? "Add Client Project" : "Edit Client & Rate"
        alert.informativeText = projectPath ?? "No project folder assigned"
        alert.accessoryView = form; alert.addButton(withTitle: "Save"); alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn,
              let rate = Double(rateField.stringValue), rate.isFinite, rate >= 0,
              !projectField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
        var record = existing ?? ProjectTimeRecord()
        record.projectName = projectField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        record.client = clientField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        record.projectPath = projectPath
        record.hourlyRate = rate
        projectTimes[key] = record; projectDisplayNames[key] = record.projectName
        if let projectPath { projectPaths[key] = projectPath }
        saveProjectTimes(); rebuildSidebar(stats: latestStats); loadBillingDashboard()
    }

    @objc private func exportBillingCSV() {
        let panel = NSSavePanel(); panel.title = "Export Client Hours"; panel.nameFieldStringValue = "LIST-client-hours.csv"
        guard panel.runModal() == .OK, let url = panel.url else { return }
        func csv(_ value: String) -> String { "\"" + value.replacingOccurrences(of: "\"", with: "\"\"") + "\"" }
        var rows = ["Client,Project,Folder,Hours,Hourly Rate,Earned,Timer"]
        for (key, record) in projectTimes.sorted(by: { $0.key < $1.key }) {
            let seconds = elapsedSeconds(record)
            rows.append([record.client ?? "", record.projectName ?? projectDisplayNames[key] ?? key,
                         record.projectPath ?? projectPaths[key] ?? "", String(format: "%.4f", seconds / 3600),
                         String(format: "%.2f", record.hourlyRate), String(format: "%.2f", billableAmount(record)),
                         isRunning(record) ? "running" : "stopped"].map(csv).joined(separator: ","))
        }
        do { try (rows.joined(separator: "\n") + "\n").write(to: url, atomically: true, encoding: .utf8); setStatus("client hours exported") }
        catch { setStatus("could not export hours: \(error.localizedDescription)", busy: false) }
    }

    private func quickAction(_ title: String, symbol: String, shortcut: String,
                             action: Selector) -> NSView {
        let icon = NSImageView()
        icon.image = NSImage(systemSymbolName: symbol, accessibilityDescription: title)
        icon.contentTintColor = Neon.dim
        let label = NSTextField(labelWithString: title)
        label.font = .systemFont(ofSize: 12, weight: .medium)
        label.textColor = Neon.text
        let key = NSTextField(labelWithString: shortcut)
        key.font = .systemFont(ofSize: 11)
        key.textColor = Neon.dim
        let row = NSStackView(views: [icon, label, NSView(), key])
        row.orientation = .horizontal
        row.spacing = 9
        row.edgeInsets = NSEdgeInsets(top: 5, left: 10, bottom: 5, right: 10)
        Neon.card(row, radius: 8)
        let click = NSClickGestureRecognizer(target: self, action: action)
        row.addGestureRecognizer(click)
        return row
    }

    private func statusRow(_ label: String, _ value: String) -> NSView {
        let l = NSTextField(labelWithString: label)
        l.font = .systemFont(ofSize: 11)
        l.textColor = Neon.dim
        let v = NSTextField(labelWithString: value)
        v.font = .systemFont(ofSize: 11, weight: .semibold)
        v.textColor = Neon.text
        v.alignment = .right
        v.lineBreakMode = .byTruncatingTail
        v.toolTip = value
        let row = NSStackView(views: [l, NSView(), v])
        row.orientation = .horizontal
        row.spacing = 6
        return row
    }

    private func compactDuration(_ seconds: Int) -> String {
        guard seconds > 0 else { return "0m" }
        let hours = seconds / 3600
        let minutes = (seconds % 3600) / 60
        return hours > 0 ? "\(hours)h \(minutes)m" : "\(max(1, minutes))m"
    }

    private func statusCard(_ stats: FMStats?) -> NSView {
        let system = liveSystemSnapshot()
        let header = NSTextField(labelWithString: "SYSTEM STATUS")
        header.font = .boldSystemFont(ofSize: 10)
        header.textColor = Neon.dim
        let live = NSTextField(labelWithString: "MANUAL")
        live.font = .systemFont(ofSize: 9, weight: .semibold)
        live.textColor = Neon.cyan
        let headerRow = NSStackView(views: [header, NSView(), live])
        headerRow.orientation = .horizontal
        let active = NSTextField(labelWithString: "● " + system.power)
        active.font = .systemFont(ofSize: 13, weight: .semibold)
        active.textColor = Neon.green
        let sub = NSTextField(labelWithString: "Thermals: \(system.thermal) · on-demand snapshot")
        sub.font = .systemFont(ofSize: 11)
        sub.textColor = Neon.dim

        let stack = NSStackView(views: [headerRow, active, sub])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 2
        stack.setCustomSpacing(9, after: sub)
        headerRow.translatesAutoresizingMaskIntoConstraints = false

        // Normal mode stays calm and personal. Collector provenance,
        // coverage, unknown time, root access, and permissions live in the
        // Activity & Privacy inspector on Days instead of competing here.
        live.toolTip = "Journal collection runs only when you choose Fetch Journal."
        stack.addArrangedSubview(divider())
        let coreValue: String
        if let core = listCoreHealth, core.status == "ok" {
            coreValue = "Live · v\(core.version)"
        } else {
            coreValue = "Connecting"
        }
        stack.addArrangedSubview(statusRow("LIST Core", coreValue))
        let memoryLabel = system.memoryUsed > 0
            ? "\(byteText(system.memoryUsed)) / \(byteText(system.memoryTotal))"
            : byteText(system.memoryTotal)
        let ramToggle = NSButton(title: "RAM", target: self, action: #selector(toggleRAMDetails))
        ramToggle.isBordered = false
        ramToggle.font = .systemFont(ofSize: 11)
        ramToggle.contentTintColor = Neon.dim
        let ramValue = NSButton(title: "\(memoryLabel)  \(ramExpanded ? "⌃" : "⌄")",
                                target: self, action: #selector(toggleRAMDetails))
        ramValue.isBordered = false
        ramValue.font = .systemFont(ofSize: 11, weight: .semibold)
        ramValue.contentTintColor = Neon.text
        ramValue.toolTip = ramExpanded ? "Hide memory consumers" : "Show memory consumers"
        let ramRow = NSStackView(views: [ramToggle, NSView(), ramValue])
        ramRow.orientation = .horizontal
        stack.addArrangedSubview(ramRow)
        let memoryFraction = system.memoryTotal > 0
            ? CGFloat(Double(system.memoryUsed) / Double(system.memoryTotal)) : 0
        stack.addArrangedSubview(progressBar(memoryFraction, color: Neon.purple))
        if ramExpanded {
            let processes = memoryProcesses().prefix(6)
            if processes.isEmpty {
                let unavailable = NSTextField(labelWithString: "Process details unavailable")
                unavailable.font = .systemFont(ofSize: 9); unavailable.textColor = Neon.dim
                stack.addArrangedSubview(unavailable)
            } else {
                for process in processes { stack.addArrangedSubview(ramProcessRow(process)) }
            }
        }

        let storageHeader = NSTextField(labelWithString: "CONNECTED STORAGE")
        storageHeader.font = .boldSystemFont(ofSize: 9)
        storageHeader.textColor = Neon.dim
        let storageToggle = NSButton(title: "\(system.drives.count)  \(storageExpanded ? "⌃" : "⌄")",
                                     target: self, action: #selector(toggleStorageDetails))
        storageToggle.isBordered = false
        storageToggle.font = .systemFont(ofSize: 9, weight: .semibold)
        storageToggle.contentTintColor = Neon.cyan
        let storageHeaderRow = NSStackView(views: [storageHeader, NSView(), storageToggle])
        storageHeaderRow.orientation = .horizontal
        storageHeaderRow.alignment = .centerY
        stack.setCustomSpacing(10, after: stack.arrangedSubviews.last!)
        stack.addArrangedSubview(storageHeaderRow)
        coupleWidthToViewport(storageHeaderRow, stack)
        if system.drives.isEmpty {
            let none = NSTextField(labelWithString: "No mounted drives reported")
            none.font = .systemFont(ofSize: 10)
            none.textColor = Neon.dim
            stack.addArrangedSubview(none)
        } else if storageExpanded {
            for drive in system.drives {
                stack.addArrangedSubview(driveStatusView(drive))
            }
        } else {
            stack.addArrangedSubview(compactDriveSummary(system.drives))
        }
        let card = NSView()
        stack.translatesAutoresizingMaskIntoConstraints = false
        card.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.topAnchor.constraint(equalTo: card.topAnchor, constant: 10),
            stack.bottomAnchor.constraint(equalTo: card.bottomAnchor, constant: -10),
            stack.leadingAnchor.constraint(equalTo: card.leadingAnchor, constant: 10),
            stack.trailingAnchor.constraint(equalTo: card.trailingAnchor, constant: -10),
        ])
        Neon.card(card, radius: 10)
        return card
    }

    private func compactDriveSummary(_ drives: [FMDriveStatus]) -> NSView {
        let names = drives.map { $0.name }.joined(separator: " · ")
        let title = NSTextField(labelWithString: names)
        title.font = .systemFont(ofSize: 10, weight: .medium)
        title.textColor = Neon.text
        title.lineBreakMode = .byTruncatingTail
        let total = drives.reduce(Int64(0)) { $0 + $1.totalBytes }
        let available = drives.reduce(Int64(0)) { $0 + $1.availableBytes }
        let detail = NSTextField(labelWithString:
            "\(byteText(available)) free of \(byteText(total))")
        detail.font = .systemFont(ofSize: 9)
        detail.textColor = Neon.dim
        let used = max(0, total - available)
        let fraction = total > 0 ? CGFloat(Double(used) / Double(total)) : 0
        let stack = NSStackView(views: [title, detail, progressBar(fraction, color: Neon.cyan)])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 3
        coupleWidthToViewport(title, stack)
        return stack
    }

    @objc private func toggleStorageDetails() {
        storageExpanded.toggle()
        guard let old = liveStatusCard,
              let index = sidebarStack.arrangedSubviews.firstIndex(of: old) else { return }
        let replacement = statusCard(latestStats)
        old.removeFromSuperview()
        replacement.translatesAutoresizingMaskIntoConstraints = false
        sidebarStack.insertArrangedSubview(replacement, at: index)
        replacement.leadingAnchor.constraint(equalTo: sidebarStack.leadingAnchor).isActive = true
        replacement.trailingAnchor.constraint(equalTo: sidebarStack.trailingAnchor,
                                                constant: -6).isActive = true
        liveStatusCard = replacement
    }

    @objc private func toggleRAMDetails() {
        ramExpanded.toggle()
        replaceLiveStatusCard()
    }

    private func memoryProcesses() -> [RAMProcess] {
        let output = systemCommand("/bin/ps", ["-axo", "pid=,rss=,comm="])
        return output.split(separator: "\n").compactMap { line in
            let fields = line.split(maxSplits: 2, whereSeparator: { $0.isWhitespace })
            guard fields.count == 3, let pid = Int32(fields[0]), let rss = UInt64(fields[1]) else { return nil }
            return RAMProcess(pid: pid, residentBytes: rss * 1024, name: String(fields[2]))
        }.sorted { $0.residentBytes > $1.residentBytes }
    }

    private func ramProcessRow(_ process: RAMProcess) -> NSView {
        let name = URL(fileURLWithPath: process.name).lastPathComponent
        let label = NSTextField(labelWithString: name)
        label.font = .systemFont(ofSize: 9, weight: .medium); label.textColor = Neon.text
        label.lineBreakMode = .byTruncatingMiddle; label.toolTip = "PID \(process.pid) · \(process.name)"
        let usage = NSTextField(labelWithString: byteText(process.residentBytes))
        usage.font = .monospacedDigitSystemFont(ofSize: 9, weight: .regular); usage.textColor = Neon.dim
        let stop = NSButton(title: "Stop", target: self, action: #selector(stopRAMProcess(_:)))
        stop.isBordered = false; stop.font = .systemFont(ofSize: 9, weight: .semibold); stop.contentTintColor = Neon.red
        stop.identifier = NSUserInterfaceItemIdentifier("pid:\(process.pid)")
        let row = NSStackView(views: [label, NSView(), usage, stop]); row.orientation = .horizontal; row.spacing = 5
        return row
    }

    @objc private func stopRAMProcess(_ sender: NSButton) {
        guard let raw = sender.identifier?.rawValue, let pid = Int32(raw.dropFirst("pid:".count)),
              pid > 1, pid != ProcessInfo.processInfo.processIdentifier,
              let process = memoryProcesses().first(where: { $0.pid == pid }) else { return }
        let name = URL(fileURLWithPath: process.name).lastPathComponent
        let alert = NSAlert(); alert.alertStyle = .warning; alert.messageText = "Stop \(name)?"
        alert.informativeText = "LIST will send a normal quit request (SIGTERM) to PID \(pid). Unsaved work in that app could be lost."
        alert.addButton(withTitle: "Stop process"); alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        if Darwin.kill(pid, SIGTERM) == 0 { setStatus("asked \(name) to stop") }
        else { setStatus("could not stop \(name): \(String(cString: strerror(errno)))", busy: false) }
        replaceLiveStatusCard()
    }

    private func systemCommand(_ executable: String, _ arguments: [String]) -> String {
        let process = Process()
        process.executableURL = URL(fileURLWithPath: executable)
        process.arguments = arguments
        let pipe = Pipe()
        process.standardOutput = pipe
        process.standardError = Pipe()
        do { try process.run() } catch { return "" }
        let data = pipe.fileHandleForReading.readDataToEndOfFile()
        process.waitUntilExit()
        return String(data: data, encoding: .utf8) ?? ""
    }

    private func liveSystemSnapshot() -> FMSystemSnapshot {
        let battery = systemCommand("/usr/bin/pmset", ["-g", "batt"])
        let source = battery.contains("AC Power") ? "AC Power" : "Battery"
        let percentage = battery.split(whereSeparator: { $0.isWhitespace })
            .first(where: { $0.contains("%") })
            .map { String($0).trimmingCharacters(in: CharacterSet(charactersIn: ";")) }
        let power = percentage.map { "\(source) · \($0)" } ?? source

        let thermal: String
        switch ProcessInfo.processInfo.thermalState {
        case .nominal: thermal = "Nominal"
        case .fair: thermal = "Warm"
        case .serious: thermal = "High"
        case .critical: thermal = "Critical"
        @unknown default: thermal = "Unknown"
        }

        let totalMemory = ProcessInfo.processInfo.physicalMemory
        let vm = systemCommand("/usr/bin/vm_stat", [])
        var pageSize: UInt64 = 4096
        var pages: [String: UInt64] = [:]
        for line in vm.components(separatedBy: "\n") {
            if line.contains("page size of") {
                let values = line.split(whereSeparator: { !$0.isNumber })
                    .compactMap { UInt64($0) }
                if let size = values.last { pageSize = size }
                continue
            }
            let halves = line.split(separator: ":", maxSplits: 1)
            guard halves.count == 2 else { continue }
            let number = halves[1].trimmingCharacters(in: .whitespaces)
                .replacingOccurrences(of: ".", with: "")
            pages[String(halves[0])] = UInt64(number) ?? 0
        }
        let usedPages = (pages["Pages active"] ?? 0)
            + (pages["Pages wired down"] ?? 0)
            + (pages["Pages occupied by compressor"] ?? 0)
        let usedMemory = min(totalMemory, usedPages * pageSize)

        let keys: Set<URLResourceKey> = [
            .volumeNameKey, .volumeTotalCapacityKey, .volumeAvailableCapacityKey,
            .volumeIsInternalKey, .volumeIsRemovableKey,
        ]
        let mounted = FileManager.default.mountedVolumeURLs(
            includingResourceValuesForKeys: Array(keys), options: [.skipHiddenVolumes]) ?? []
        var seen: Set<String> = []
        var drives: [FMDriveStatus] = []
        for url in mounted {
            let path = url.path
            guard path == "/" || path.hasPrefix("/Volumes/") else { continue }
            guard !seen.contains(path), let values = try? url.resourceValues(forKeys: keys),
                  let total = values.volumeTotalCapacity, total > 0 else { continue }
            seen.insert(path)
            let available = values.volumeAvailableCapacity ?? 0
            drives.append(FMDriveStatus(
                name: values.volumeName ?? (path == "/" ? "Macintosh HD" : url.lastPathComponent),
                path: path,
                totalBytes: Int64(total),
                availableBytes: Int64(max(0, available)),
                isInternal: values.volumeIsInternal ?? (path == "/"),
                isRemovable: values.volumeIsRemovable ?? false
            ))
        }
        drives.sort {
            if $0.path == "/" { return true }
            if $1.path == "/" { return false }
            return $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending
        }
        return FMSystemSnapshot(power: power, thermal: thermal,
                                memoryUsed: usedMemory, memoryTotal: totalMemory,
                                drives: drives)
    }

    private func byteText(_ bytes: UInt64) -> String {
        let formatter = ByteCountFormatter()
        formatter.countStyle = .memory
        formatter.allowedUnits = bytes >= 1_000_000_000 ? [.useGB] : [.useMB]
        formatter.includesUnit = true
        return formatter.string(fromByteCount: Int64(min(bytes, UInt64(Int64.max))))
    }

    private func byteText(_ bytes: Int64) -> String {
        byteText(UInt64(max(0, bytes)))
    }

    private func driveStatusView(_ drive: FMDriveStatus) -> NSView {
        let name = NSTextField(labelWithString: drive.name)
        name.font = .systemFont(ofSize: 11, weight: .semibold)
        name.textColor = Neon.text
        name.lineBreakMode = .byTruncatingTail
        let kindText = drive.isInternal ? "INTERNAL" : (drive.isRemovable ? "USB" : "EXTERNAL")
        let kind = NSTextField(labelWithString: kindText)
        kind.font = .systemFont(ofSize: 8, weight: .semibold)
        kind.textColor = drive.isInternal ? Neon.cyan : Neon.orange
        let title = NSStackView(views: [name, NSView(), kind])
        title.orientation = .horizontal
        title.alignment = .centerY

        let available = NSTextField(labelWithString:
            "\(byteText(drive.availableBytes)) free of \(byteText(drive.totalBytes))")
        available.font = .systemFont(ofSize: 9)
        available.textColor = Neon.dim
        let used = max(0, drive.totalBytes - drive.availableBytes)
        let fraction = drive.totalBytes > 0 ? CGFloat(Double(used) / Double(drive.totalBytes)) : 0
        let stack = NSStackView(views: [title, available,
                                        progressBar(fraction,
                                                    color: drive.isInternal ? Neon.cyan : Neon.orange)])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 3
        coupleWidthToViewport(title, stack)
        return stack
    }

    private func refreshLiveStatusCard() {
        listCore.health { [weak self] result in
            guard let self = self else { return }
            if case let .success(health) = result { self.listCoreHealth = health }
            self.replaceLiveStatusCard()
        }
        Backend.decode(["stats", "--json"], FMStats.self) { [weak self] stats, _ in
            guard let self = self else { return }
            if let stats = stats { self.latestStats = stats }
            self.replaceLiveStatusCard()
        }
    }

    private func replaceLiveStatusCard() {
        guard let old = liveStatusCard,
              let index = sidebarStack.arrangedSubviews.firstIndex(of: old) else { return }
        let replacement = statusCard(latestStats)
        old.removeFromSuperview()
        replacement.translatesAutoresizingMaskIntoConstraints = false
        sidebarStack.insertArrangedSubview(replacement, at: index)
        replacement.leadingAnchor.constraint(equalTo: sidebarStack.leadingAnchor).isActive = true
        replacement.trailingAnchor.constraint(equalTo: sidebarStack.trailingAnchor,
                                                constant: -6).isActive = true
        liveStatusCard = replacement
    }

    private func divider() -> NSView {
        let line = NSView()
        line.wantsLayer = true
        line.layer?.backgroundColor = Neon.border.cgColor
        line.translatesAutoresizingMaskIntoConstraints = false
        line.heightAnchor.constraint(equalToConstant: 1).isActive = true
        line.widthAnchor.constraint(equalToConstant: 180).isActive = true
        return line
    }

    private func progressBar(_ fraction: CGFloat, color: NSColor = Neon.cyan) -> NSView {
        let track = NSView()
        track.wantsLayer = true
        track.layer?.backgroundColor = Neon.border.cgColor
        track.layer?.cornerRadius = 3
        track.translatesAutoresizingMaskIntoConstraints = false
        track.heightAnchor.constraint(equalToConstant: 6).isActive = true
        track.widthAnchor.constraint(equalToConstant: 180).isActive = true

        let fill = NSView()
        fill.wantsLayer = true
        fill.layer?.backgroundColor = color.cgColor
        fill.layer?.cornerRadius = 3
        fill.translatesAutoresizingMaskIntoConstraints = false
        track.addSubview(fill)
        NSLayoutConstraint.activate([
            fill.leadingAnchor.constraint(equalTo: track.leadingAnchor),
            fill.topAnchor.constraint(equalTo: track.topAnchor),
            fill.bottomAnchor.constraint(equalTo: track.bottomAnchor),
            fill.widthAnchor.constraint(equalTo: track.widthAnchor, multiplier: max(0.03, fraction)),
        ])
        return track
    }

    @objc private func quickCapture() {
        // Interactive screen selection → lands in a watched folder, agent captures it.
        let dest = NSHomeDirectory() + "/Desktop"
        let task = Process()
        task.executableURL = URL(fileURLWithPath: "/usr/sbin/screencapture")
        task.arguments = ["-i", "\(dest)/fm-capture.png"]
        try? task.run()
        setStatus("screenshot → Desktop; the agent will remember it", busy: false)
    }

    @objc private func quickNote() {
        // Open the first-class Notes surface in compose mode. Notes are real,
        // editable objects with semantic search — not chat entries.
        showMode(.notes)
        notesPane.beginNewNote()
    }

    @objc private func quickAsk() {
        showMode(.chat)
        view.window?.makeFirstResponder(composer)
    }

    private func highlightSidebar() {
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

    @objc private func sidebarModePicked(_ sender: NSButton) {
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

    private func buildAppHeader() -> NSView {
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

    private func buildToolbar() -> NSView {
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

    private func buildScopeRow() -> NSStackView {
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

    private func refreshScopeChips() {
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
    private func pushState(_ state: String) {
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

    // MARK: Home dashboard

    private func buildHomeView() {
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

    private func homeHeader(_ text: String) -> NSTextField {
        let label = NSTextField(labelWithString: text)
        label.font = .boldSystemFont(ofSize: 11)
        label.textColor = Neon.dim
        return label
    }

    // Pull the human prose out of a Day Capsule (theme/mission + narrative
    // paragraphs), skipping the markdown scaffolding.
    private func extractSummary(_ raw: String) -> String {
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

    @objc private func captureCardClicked(_ g: NSClickGestureRecognizer) {
        guard let path = g.view?.identifier?.rawValue else { return }
        showDetail(path)
    }

    private func loadDashboard() {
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

    // MARK: Files mode + Finder-grade toolbar

    private func toolbarButton(symbol: String, tip: String, action: Selector) -> NSButton {
        let button = NSButton()
        button.image = NSImage(systemSymbolName: symbol, accessibilityDescription: tip)
        button.bezelStyle = .texturedRounded
        button.toolTip = tip
        button.target = self
        button.action = action
        button.contentTintColor = Neon.dim
        return button
    }

    private func buildFilesView() {
        // Native NSTableView — Finder's own list control. Real selection,
        // keyboard nav, reliable clicks, smooth scrolling.
        let column = NSTableColumn(identifier: NSUserInterfaceItemIdentifier("main"))
        column.resizingMask = .autoresizingMask
        filesTable.addTableColumn(column)
        filesTable.headerView = nil
        filesTable.backgroundColor = .clear
        filesTable.rowHeight = 56
        filesTable.intercellSpacing = NSSize(width: 0, height: 2)
        filesTable.selectionHighlightStyle = .regular
        filesTable.style = .inset
        filesTable.dataSource = self
        filesTable.delegate = self
        filesTable.target = self
        filesTable.doubleAction = #selector(tableDoubleClicked)
        filesTable.usesAutomaticRowHeights = false

        // Right-click menu carries the actions that used to be toolbar buttons.
        let menu = NSMenu()
        func add(_ title: String, _ selector: Selector) {
            let item = NSMenuItem(title: title, action: selector, keyEquivalent: "")
            item.target = self
            menu.addItem(item)
        }
        add("Why Is This Here?", #selector(ctxExplain))
        add("Show Details", #selector(ctxDetails))
        add("Quick Look", #selector(ctxQuickLook))
        add("Open", #selector(ctxOpen))
        add("Reveal in Finder", #selector(ctxReveal))
        menu.addItem(.separator())
        add("Rename…", #selector(ctxRename))
        add("Move To…", #selector(ctxMove))
        add("Duplicate", #selector(ctxDuplicate))
        add("New Folder…", #selector(ctxNewFolder))
        add("Move to Trash…", #selector(ctxTrash))
        add("Undo Last File Action", #selector(undoLastFileAction))
        menu.addItem(.separator())
        add("Edit Tags…", #selector(ctxEditTags))
        add("Share…", #selector(ctxShare))
        add("Copy Path", #selector(ctxCopyPath))
        filesTable.menu = menu

        let tableScroll = NSScrollView()
        tableScroll.hasVerticalScroller = true
        tableScroll.drawsBackground = false
        tableScroll.documentView = filesTable
        tableScroll.translatesAutoresizingMaskIntoConstraints = false

        let answerTitle = NSTextField(labelWithString: "🧠  CAPTAIN RESEARCH")
        answerTitle.font = .boldSystemFont(ofSize: 11)
        answerTitle.textColor = Neon.cyan
        researchSpinner.style = .spinning
        researchSpinner.controlSize = .small
        researchSpinner.isDisplayedWhenStopped = false
        researchSpinner.contentFilters = []
        let answerHint = NSTextField(labelWithString: "Grounded in the clickable local files below")
        answerHint.font = .systemFont(ofSize: 10)
        answerHint.textColor = Neon.dim
        let answerHeader = NSStackView(views: [answerTitle, researchSpinner, NSView(), answerHint])
        answerHeader.orientation = .horizontal
        answerHeader.alignment = .centerY

        let answerScroll = NSTextView.scrollableTextView()
        researchText = answerScroll.documentView as! NSTextView
        researchText.isEditable = false
        researchText.isSelectable = true
        researchText.backgroundColor = .clear
        researchText.textColor = Neon.text
        researchText.font = .systemFont(ofSize: 13)
        researchText.textContainerInset = NSSize(width: 8, height: 8)
        researchText.linkTextAttributes = [
            .foregroundColor: Neon.cyan,
            .underlineStyle: NSUnderlineStyle.single.rawValue,
        ]
        answerScroll.drawsBackground = false
        answerScroll.hasVerticalScroller = true
        answerScroll.borderType = .noBorder
        answerScroll.heightAnchor.constraint(equalToConstant: 245).isActive = true

        researchPanel.orientation = .vertical
        researchPanel.alignment = .leading
        researchPanel.spacing = 4
        researchPanel.addArrangedSubview(answerHeader)
        researchPanel.addArrangedSubview(answerScroll)
        coupleWidthToViewport(answerHeader, researchPanel)
        coupleWidthToViewport(answerScroll, researchPanel)
        researchPanel.isHidden = true

        let promptGlyph = NSTextField(labelWithString: "›")
        promptGlyph.font = .monospacedSystemFont(ofSize: 20, weight: .bold)
        promptGlyph.textColor = Neon.cyan
        researchComposer.placeholderString = "Ask a follow-up about these grounded files…"
        researchComposer.font = .systemFont(ofSize: 12)
        researchComposer.textColor = Neon.text
        researchComposer.backgroundColor = Neon.panel.withAlphaComponent(0.35)
        researchComposer.focusRingType = .none
        researchComposer.bezelStyle = .roundedBezel
        researchComposer.target = self
        researchComposer.action = #selector(researchFollowupSubmitted)
        researchAskButton.title = "Ask"
        researchAskButton.bezelStyle = .rounded
        researchAskButton.contentTintColor = Neon.cyan
        researchAskButton.target = self
        researchAskButton.action = #selector(researchFollowupSubmitted)
        researchComposerRow.orientation = .horizontal
        researchComposerRow.alignment = .centerY
        researchComposerRow.spacing = 7
        researchComposerRow.addArrangedSubview(promptGlyph)
        researchComposerRow.addArrangedSubview(researchComposer)
        researchComposerRow.addArrangedSubview(researchAskButton)
        researchComposer.setContentHuggingPriority(.defaultLow, for: .horizontal)
        researchComposerRow.isHidden = true

        let filesColumn = NSStackView(views: [researchPanel, tableScroll, researchComposerRow])
        filesColumn.orientation = .vertical
        filesColumn.alignment = .leading
        filesColumn.spacing = 10
        coupleWidthToViewport(researchPanel, filesColumn)
        coupleWidthToViewport(tableScroll, filesColumn)
        coupleWidthToViewport(researchComposerRow, filesColumn)
        tableScroll.setContentHuggingPriority(.defaultLow, for: .vertical)
        filesView = filesColumn
        pinToContainer(filesColumn)
    }

    // MARK: NSTableView data source / delegate

    func numberOfRows(in tableView: NSTableView) -> Int { filesData.count }

    func tableView(_ tableView: NSTableView, isGroupRow row: Int) -> Bool {
        filesData[row].isHeader
    }

    func tableView(_ tableView: NSTableView, heightOfRow row: Int) -> CGFloat {
        if filesData[row].isHeader { return 26 }
        return compactRows ? 34 : 56
    }

    func tableView(_ tableView: NSTableView, viewFor tableColumn: NSTableColumn?,
                   row: Int) -> NSView? {
        let item = filesData[row]
        if item.isHeader {
            let label = NSTextField(labelWithString: item.title.uppercased())
            label.font = .boldSystemFont(ofSize: 10)
            label.textColor = Neon.purple
            let wrap = NSView()
            wrap.addSubview(label)
            label.translatesAutoresizingMaskIntoConstraints = false
            NSLayoutConstraint.activate([
                label.leadingAnchor.constraint(equalTo: wrap.leadingAnchor, constant: 8),
                label.bottomAnchor.constraint(equalTo: wrap.bottomAnchor, constant: -4),
            ])
            return wrap
        }
        return fileCell(item)
    }

    private func fileCell(_ item: FileRow) -> NSView {
        let thumb = NSImageView()
        thumb.translatesAutoresizingMaskIntoConstraints = false
        let size: CGFloat = compactRows ? 22 : 40
        thumb.widthAnchor.constraint(equalToConstant: size).isActive = true
        thumb.heightAnchor.constraint(equalToConstant: size).isActive = true
        thumb.imageScaling = .scaleProportionallyUpOrDown
        thumb.wantsLayer = true
        thumb.layer?.cornerRadius = 5
        thumb.layer?.masksToBounds = true
        let ext = (item.path as NSString).pathExtension.lowercased()
        let imageExts: Set<String> = ["png", "jpg", "jpeg", "gif", "heic", "webp", "tiff", "bmp"]
        let displayPath = item.entry?.thumbnail_path ?? item.path
        if item.exists, imageExts.contains(ext), let img = NSImage(contentsOfFile: displayPath) {
            thumb.image = img
        } else {
            thumb.image = NSWorkspace.shared.icon(forFile: item.path)
        }

        let name = NSTextField(labelWithString: item.title)
        name.font = .systemFont(ofSize: 13, weight: .semibold)
        name.textColor = item.exists ? Neon.text : Neon.dim.withAlphaComponent(0.55)
        name.lineBreakMode = .byTruncatingMiddle
        let sub = NSTextField(labelWithString: item.subtitle)
        sub.font = .systemFont(ofSize: 11)
        sub.textColor = Neon.dim
        sub.lineBreakMode = .byTruncatingTail
        let text = NSStackView(views: compactRows ? [name] : [name, sub])
        text.orientation = .vertical
        text.alignment = .leading
        text.spacing = 1

        let row = NSStackView(views: [thumb, text])
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 10
        row.edgeInsets = NSEdgeInsets(top: 0, left: 8, bottom: 0, right: 8)
        return row
    }

    func tableViewSelectionDidChange(_ notification: Notification) {
        let index = filesTable.selectedRow
        if index >= 0, index < filesData.count, !filesData[index].isHeader {
            selectedPath = filesData[index].path
            selectedEntry = filesData[index].entry
        } else {
            selectedPath = nil
            selectedEntry = nil
        }
        let enabled = selectedPath != nil
        for button in toolbarButtons.dropFirst(2) {
            button.isEnabled = enabled
            button.contentTintColor = enabled ? Neon.cyan : Neon.dim
        }
        if let path = selectedPath, mode == .files {
            // Files is an inspector: one click opens a readable preview;
            // double-click remains supported for familiar Finder behavior.
            DispatchQueue.main.async { [weak self] in
                guard let self = self, self.selectedPath == path, self.mode == .files else { return }
                self.showDetail(path)
            }
        }
    }

    @objc private func tableDoubleClicked() {
        let index = filesTable.clickedRow
        guard index >= 0, index < filesData.count, !filesData[index].isHeader else { return }
        showDetail(filesData[index].path)
    }

    // Right-click menu actions operate on the clicked (or selected) row.
    private func contextPath() -> (String, FMEntry?)? {
        let index = filesTable.clickedRow >= 0 ? filesTable.clickedRow : filesTable.selectedRow
        guard index >= 0, index < filesData.count, !filesData[index].isHeader else { return nil }
        return (filesData[index].path, filesData[index].entry)
    }
    @objc private func ctxExplain() { if let (p, _) = contextPath() { showWhy(path: p) } }
    @objc private func ctxDetails() { if let (p, _) = contextPath() { showDetail(p) } }
    @objc private func ctxQuickLook() {
        guard let (path, _) = contextPath() else { return }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/qlmanage")
        process.arguments = ["-p", path]
        process.standardOutput = Pipe()
        process.standardError = Pipe()
        try? process.run()
    }
    @objc private func ctxOpen() { if let (p, _) = contextPath() { NSWorkspace.shared.open(URL(fileURLWithPath: p)) } }
    @objc private func ctxReveal() {
        if let (p, _) = contextPath() {
            NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: p)])
        }
    }
    @objc private func ctxCopyPath() {
        if let (p, _) = contextPath() {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(p, forType: .string)
            setStatus("path copied", busy: false)
        }
    }
    @objc private func ctxShare() {
        guard let (p, _) = contextPath() else { return }
        let picker = NSSharingServicePicker(items: [URL(fileURLWithPath: p)])
        if let cell = filesTable.rowView(atRow: filesTable.clickedRow, makeIfNecessary: false) {
            picker.show(relativeTo: cell.bounds, of: cell, preferredEdge: .minY)
        }
    }
    @objc private func ctxEditTags() {
        guard let (p, entry) = contextPath() else { return }
        let alert = NSAlert()
        alert.messageText = "Edit Tags"
        alert.informativeText = (p as NSString).lastPathComponent
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 260, height: 24))
        field.stringValue = entry?.tags ?? ""
        field.placeholderString = "comma,separated,tags"
        alert.accessoryView = field
        alert.addButton(withTitle: "Save")
        alert.addButton(withTitle: "Cancel")
        if alert.runModal() == .alertFirstButtonReturn {
            setStatus("saving tags…", busy: true)
            Backend.runData(["tag", p, "--tags", field.stringValue]) { [weak self] _, error in
                self?.setStatus(error == nil ? "tags saved (Finder too)" : "tag failed", busy: false)
                self?.runSearch()
            }
        }
    }

    private func reconcilePathChange(_ action: String, _ source: URL, _ destination: URL) {
        Backend.runData(["path-changed", action, source.path, destination.path, "--json"]) {
            [weak self] _, error in
            self?.lastResponse = nil
            self?.runSearch()
            self?.setStatus(error == nil ? "file index updated" : "file moved; index will rescan", busy: false)
        }
    }

    private func installUndo(_ description: String, action: @escaping () -> Void) {
        undoFileAction = action
        setStatus("\(description) · Undo available from the file menu", busy: false)
    }

    @objc private func undoLastFileAction() {
        guard let action = undoFileAction else {
            setStatus("nothing to undo", busy: false)
            return
        }
        undoFileAction = nil
        action()
    }

    private func moveFile(_ source: URL, to destination: URL, offerUndo: Bool = true) {
        guard !FileManager.default.fileExists(atPath: destination.path) else {
            setStatus("destination already exists", busy: false)
            return
        }
        do {
            try FileManager.default.moveItem(at: source, to: destination)
            reconcilePathChange("moved", source, destination)
            if offerUndo {
                installUndo("Moved \(source.lastPathComponent)") { [weak self] in
                    self?.moveFile(destination, to: source, offerUndo: false)
                }
            }
        } catch {
            setStatus("move failed — \(error.localizedDescription)", busy: false)
        }
    }

    @objc private func ctxRename() {
        guard let (path, _) = contextPath() else { return }
        let source = URL(fileURLWithPath: path)
        let alert = NSAlert()
        alert.messageText = "Rename \(source.lastPathComponent)"
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 300, height: 24))
        field.stringValue = source.lastPathComponent
        alert.accessoryView = field
        alert.addButton(withTitle: "Rename")
        alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        let name = field.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty, !name.contains("/") else {
            setStatus("name cannot be empty or contain /", busy: false); return
        }
        moveFile(source, to: source.deletingLastPathComponent().appendingPathComponent(name))
    }

    @objc private func ctxMove() {
        guard let (path, _) = contextPath() else { return }
        let source = URL(fileURLWithPath: path)
        let panel = NSOpenPanel()
        panel.title = "Move \(source.lastPathComponent) To"
        panel.prompt = "Move Here"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = false
        guard panel.runModal() == .OK, let folder = panel.url else { return }
        moveFile(source, to: folder.appendingPathComponent(source.lastPathComponent))
    }

    private func uniqueCopyURL(for source: URL) -> URL {
        let parent = source.deletingLastPathComponent()
        let ext = source.pathExtension
        let stem = source.deletingPathExtension().lastPathComponent
        for number in 1...999 {
            let suffix = number == 1 ? " copy" : " copy \(number)"
            var candidate = parent.appendingPathComponent(stem + suffix)
            if !ext.isEmpty { candidate.appendPathExtension(ext) }
            if !FileManager.default.fileExists(atPath: candidate.path) { return candidate }
        }
        return parent.appendingPathComponent(UUID().uuidString + (ext.isEmpty ? "" : ".\(ext)"))
    }

    @objc private func ctxDuplicate() {
        guard let (path, _) = contextPath() else { return }
        let source = URL(fileURLWithPath: path)
        let destination = uniqueCopyURL(for: source)
        do {
            try FileManager.default.copyItem(at: source, to: destination)
            reconcilePathChange("copied", source, destination)
            installUndo("Duplicated \(source.lastPathComponent)") { [weak self] in
                guard let self = self else { return }
                var trashed: NSURL?
                do {
                    try FileManager.default.trashItem(at: destination, resultingItemURL: &trashed)
                    if let trashURL = trashed as URL? {
                        self.reconcilePathChange("moved", destination, trashURL)
                    }
                } catch {
                    self.setStatus("undo failed — \(error.localizedDescription)", busy: false)
                }
            }
        } catch {
            setStatus("duplicate failed — \(error.localizedDescription)", busy: false)
        }
    }

    @objc private func ctxNewFolder() {
        guard let (path, _) = contextPath() else { return }
        let selected = URL(fileURLWithPath: path)
        var isDirectory: ObjCBool = false
        FileManager.default.fileExists(atPath: path, isDirectory: &isDirectory)
        let parent = isDirectory.boolValue ? selected : selected.deletingLastPathComponent()
        let alert = NSAlert()
        alert.messageText = "New Folder"
        alert.informativeText = parent.path
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 300, height: 24))
        field.stringValue = "New Folder"
        alert.accessoryView = field
        alert.addButton(withTitle: "Create")
        alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        let name = field.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty, !name.contains("/") else { return }
        let folder = parent.appendingPathComponent(name, isDirectory: true)
        do {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: false)
            installUndo("Created \(name)") { [weak self] in
                do {
                    let contents = try FileManager.default.contentsOfDirectory(atPath: folder.path)
                    guard contents.isEmpty else {
                        self?.setStatus("folder is no longer empty; undo cancelled", busy: false); return
                    }
                    var ignored: NSURL?
                    try FileManager.default.trashItem(at: folder, resultingItemURL: &ignored)
                    self?.runSearch()
                } catch {
                    self?.setStatus("undo failed — \(error.localizedDescription)", busy: false)
                }
            }
            runSearch()
        } catch {
            setStatus("folder creation failed — \(error.localizedDescription)", busy: false)
        }
    }

    @objc private func ctxTrash() {
        guard let (path, _) = contextPath() else { return }
        let source = URL(fileURLWithPath: path)
        let alert = NSAlert()
        alert.alertStyle = .warning
        alert.messageText = "Move \(source.lastPathComponent) to Trash?"
        alert.informativeText = "You can undo this file action from LIST while the original location remains free."
        alert.addButton(withTitle: "Move to Trash")
        alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        var trashed: NSURL?
        do {
            try FileManager.default.trashItem(at: source, resultingItemURL: &trashed)
            guard let destination = trashed as URL? else {
                setStatus("moved to Trash", busy: false); runSearch(); return
            }
            reconcilePathChange("moved", source, destination)
            installUndo("Moved \(source.lastPathComponent) to Trash") { [weak self] in
                self?.moveFile(destination, to: source, offerUndo: false)
            }
        } catch {
            setStatus("trash failed — \(error.localizedDescription)", busy: false)
        }
    }

    @objc private func toggleViewDensity() {
        compactRows.toggle()
        if let last = lastResponse { renderFiles(response: last, error: nil) }
    }

    @objc private func showGroupMenu(_ sender: NSButton) {
        let menu = NSMenu()
        for option in [Grouping.none, .project, .kind, .date] {
            let item = NSMenuItem(title: option.rawValue, action: #selector(groupPicked(_:)), keyEquivalent: "")
            item.target = self
            item.state = option == grouping ? .on : .off
            item.representedObject = option.rawValue
            menu.addItem(item)
        }
        menu.popUp(positioning: nil, at: NSPoint(x: 0, y: sender.bounds.height), in: sender)
    }

    @objc private func groupPicked(_ sender: NSMenuItem) {
        grouping = Grouping(rawValue: sender.representedObject as? String ?? "None") ?? .none
        if let last = lastResponse { renderFiles(response: last, error: nil) }
    }

    @objc private func shareSelection(_ sender: NSButton) {
        guard let path = selectedPath else { return }
        let picker = NSSharingServicePicker(items: [URL(fileURLWithPath: path)])
        picker.show(relativeTo: sender.bounds, of: sender, preferredEdge: .minY)
    }

    @objc private func editTags(_ sender: NSButton) {
        guard let path = selectedPath else { return }
        let alert = NSAlert()
        alert.messageText = "Edit Tags"
        alert.informativeText = (path as NSString).lastPathComponent
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 260, height: 24))
        field.stringValue = selectedEntry?.tags ?? ""
        field.placeholderString = "comma,separated,tags"
        alert.accessoryView = field
        alert.addButton(withTitle: "Save")
        alert.addButton(withTitle: "Cancel")
        if alert.runModal() == .alertFirstButtonReturn {
            setStatus("saving tags…", busy: true)
            Backend.runData(["tag", path, "--tags", field.stringValue]) { [weak self] _, error in
                self?.setStatus(error == nil ? "tags saved (Finder too)" : "tag failed: \(error!.prefix(60))",
                                busy: false)
                self?.runSearch()
            }
        }
    }

    @objc private func showActionMenu(_ sender: NSButton) {
        guard selectedPath != nil else { return }
        let menu = NSMenu()
        for (title, selector) in [
            ("Open", #selector(actionOpen)),
            ("Show Details", #selector(actionDetails)),
            ("Reveal in Finder", #selector(actionReveal)),
            ("Copy Path", #selector(actionCopyPath)),
        ] {
            let item = NSMenuItem(title: title, action: selector, keyEquivalent: "")
            item.target = self
            menu.addItem(item)
        }
        menu.popUp(positioning: nil, at: NSPoint(x: 0, y: sender.bounds.height), in: sender)
    }

    @objc private func actionOpen() {
        guard let path = selectedPath else { return }
        NSWorkspace.shared.open(URL(fileURLWithPath: path))
    }

    @objc private func actionDetails() {
        guard let path = selectedPath else { return }
        showDetail(path)
    }

    @objc private func actionReveal() {
        guard let path = selectedPath else { return }
        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
    }

    @objc private func actionCopyPath() {
        guard let path = selectedPath else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(path, forType: .string)
        setStatus("path copied", busy: false)
    }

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

    private func runResearch(_ query: String, path: String? = nil) {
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

    @objc private func researchFollowupSubmitted() {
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

    private func researchMarkdown(_ raw: String) -> NSAttributedString {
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

    private func renderFiles(response: FMResponse?, error: String?) {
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

    // MARK: Topics + People — human projections of the evidence graph

    private func semanticScroll(stack: TopAlignedStackView) -> NSScrollView {
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 0
        stack.edgeInsets = NSEdgeInsets(top: 2, left: 4, bottom: 24, right: 12)
        stack.translatesAutoresizingMaskIntoConstraints = false
        let scroll = NSScrollView()
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.drawsBackground = false
        scroll.documentView = stack
        coupleWidthToViewport(stack, scroll)
        return scroll
    }

    private func buildGraphView() {
        let scroll = semanticScroll(stack: topicStack)
        graphWrapper = scroll
        pinToContainer(scroll)
    }

    private func buildPeopleView() {
        let scroll = semanticScroll(stack: peopleStack)
        peopleView = scroll
        pinToContainer(scroll)
    }

    // MARK: Perslis Network / Physical Legacy Lab

    private var physicalLabRegistryURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".perslis/physical-lab/machines.json")
    }

    private func buildNetworkView() {
        networkStack.orientation = .vertical
        networkStack.alignment = .leading
        networkStack.spacing = 12
        networkStack.edgeInsets = NSEdgeInsets(top: 2, left: 4, bottom: 28, right: 12)
        networkStack.translatesAutoresizingMaskIntoConstraints = false

        let scroll = NSScrollView()
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.drawsBackground = false
        scroll.documentView = networkStack
        coupleWidthToViewport(networkStack, scroll)
        networkView = scroll
        pinToContainer(scroll)
    }

    private func buildVirtualMachinesView() {
        vmStack.orientation = .vertical
        vmStack.alignment = .leading
        vmStack.spacing = 12
        vmStack.edgeInsets = NSEdgeInsets(top: 2, left: 4, bottom: 28, right: 12)
        vmStack.translatesAutoresizingMaskIntoConstraints = false

        let scroll = NSScrollView()
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.drawsBackground = false
        scroll.documentView = vmStack
        coupleWidthToViewport(vmStack, scroll)
        vmView = scroll
        pinToContainer(scroll)
    }

    private func loadVirtualMachines() {
        guard let day = selectedDayISO, !day.isEmpty else {
            renderVirtualMachines(usage: nil)
            return
        }
        Backend.decode(["vm-usage", "--date", day, "--json"],
                       FMVMUsageResponse.self, key: "vm-usage") { [weak self] usage, _ in
            guard let self = self, self.selectedDayISO == day else { return }
            self.renderVirtualMachines(usage: usage)
        }
    }

    private func renderVirtualMachines(usage: FMVMUsageResponse?) {
        vmStack.arrangedSubviews.forEach { $0.removeFromSuperview() }
        // The physical-lab registry is only needed here because
        // loadEstateMachines takes the whole estate; virtual rows come from
        // ~/.perslis/legacy-registry.json regardless of physical-lab state.
        let physical = (try? loadPhysicalLabRegistry()) ?? defaultPhysicalLabRegistry()
        let machines = loadEstateMachines(physical: physical).filter { !$0.physical }
        let readyCount = machines.filter { $0.blocker == nil }.count

        let heading = NSTextField(labelWithString: "Virtual Machines")
        heading.font = .boldSystemFont(ofSize: 25)
        heading.textColor = Neon.text
        let subtitle = NSTextField(wrappingLabelWithString:
            "Registered Perslis systems and signed session-seal usage for \(usage?.date ?? selectedDayISO ?? "all dates"). Open reuses the identity-gated native runtime; View Screen / Control attach over loopback VNC.")
        subtitle.font = .systemFont(ofSize: 12)
        subtitle.textColor = Neon.dim
        subtitle.maximumNumberOfLines = 2
        let headingText = NSStackView(views: [heading, subtitle])
        headingText.orientation = .vertical
        headingText.alignment = .leading
        headingText.spacing = 4
        headingText.setContentHuggingPriority(.defaultLow, for: .horizontal)
        let refresh = networkButton("Refresh", symbol: "arrow.clockwise",
                                    action: #selector(refreshVirtualMachines), primary: true)
        let open = networkButton("Open VM Registry", symbol: "doc.text.magnifyingglass",
                                 action: #selector(openVMRegistry))
        let actions = NSStackView(views: [refresh, open])
        actions.orientation = .horizontal
        actions.alignment = .centerY
        actions.spacing = 7
        let header = NSStackView(views: [headingText, NSView(), actions])
        header.orientation = .horizontal
        header.alignment = .centerY
        header.spacing = 12
        vmStack.addArrangedSubview(header)
        header.widthAnchor.constraint(equalTo: vmStack.widthAnchor, constant: -16).isActive = true

        let summary = NSStackView(views: [
            networkSummaryCard("\(machines.count)", "REGISTERED", "Perslis VM registry", Neon.cyan),
            networkSummaryCard("\(readyCount)", "MEDIA READY", "runtime image present", Neon.green),
            networkSummaryCard("\(machines.count - readyCount)", "BLOCKED", "media or runtime missing", Neon.orange),
            networkSummaryCard(compactDuration(usage?.total_seconds ?? 0), "USED", "\(usage?.total_sessions ?? 0) sealed sessions", Neon.purple),
        ])
        summary.orientation = .horizontal
        summary.distribution = .fillEqually
        summary.spacing = 9
        vmStack.addArrangedSubview(summary)
        summary.widthAnchor.constraint(equalTo: vmStack.widthAnchor, constant: -16).isActive = true

        vmStack.addArrangedSubview(homeHeader("REGISTERED VIRTUAL MACHINES"))
        if machines.isEmpty {
            let empty = NSTextField(wrappingLabelWithString:
                "No virtual machines are registered. Systems appear here from ~/.perslis/legacy-registry.json — register one with perslis, then Refresh.")
            empty.font = .systemFont(ofSize: 11)
            empty.textColor = Neon.orange
            let emptyCard = NSStackView(views: [empty])
            emptyCard.edgeInsets = NSEdgeInsets(top: 12, left: 14, bottom: 12, right: 14)
            Neon.card(emptyCard, radius: 10)
            vmStack.addArrangedSubview(emptyCard)
            emptyCard.widthAnchor.constraint(equalTo: vmStack.widthAnchor, constant: -16).isActive = true
        }
        for machine in machines {
            let usageRow = usage?.machines.first {
                $0.system_id.lowercased() == (machine.vm?.systemID ?? machine.id).lowercased()
            }
            let card = estateMachineCard(machine, usage: usageRow)
            vmStack.addArrangedSubview(card)
            card.widthAnchor.constraint(equalTo: vmStack.widthAnchor, constant: -16).isActive = true
        }
        setStatus("\(machines.count) virtual machines · \(usage?.total_sessions ?? 0) sessions on \(usage?.date ?? selectedDayISO ?? "selected day")", busy: false)
    }

    @objc private func refreshVirtualMachines() {
        loadVirtualMachines()
    }

    private func perslisLauncherURL() -> URL? {
        let home = FileManager.default.homeDirectoryForCurrentUser
        let candidate = home.appendingPathComponent("bin/perslis")
        return FileManager.default.isExecutableFile(atPath: candidate.path)
            ? candidate : nil
    }

    // Open a registered system through `perslis hw legacy open` — the same
    // identity-gated single-target service behind the legacy_launch MCP tool.
    // It owns the golden image, per-target lock, and QMP identity, reuses a
    // running guest, and presents the native Legacy Runtime window (viewer +
    // keyboard/mouse control built in). Fail-closed with named reasons.
    @objc private func launchVirtualMachine(_ sender: NSButton) {
        let route = sender.identifier?.rawValue.split(separator: "|").map(String.init) ?? []
        guard route.count == 2, route[0] == "vm-launch",
              let spec = vmLaunchSpecs[route[1]] else {
            setStatus("VM open route is incomplete", busy: false)
            return
        }
        if let running = vmProcesses[spec.systemID], running.isRunning {
            setStatus("\(spec.systemID) open is already in progress", busy: false)
            return
        }
        guard let launcher = perslisLauncherURL() else {
            setStatus("~/bin/perslis launcher is not installed", busy: false)
            return
        }
        let process = Process()
        process.executableURL = launcher
        process.arguments = ["hw", "legacy", "open", spec.systemID, "--json"]
        let output = Pipe()
        process.standardOutput = output
        process.standardError = output
        // Drain continuously — an un-drained pipe wedged perslis launches for
        // hours once; never give a child a pipe nobody reads.
        var collected = Data()
        let collectQueue = DispatchQueue(label: "vm-open-drain")
        output.fileHandleForReading.readabilityHandler = { handle in
            let chunk = handle.availableData
            if !chunk.isEmpty { collectQueue.sync { collected.append(chunk) } }
        }
        process.terminationHandler = { [weak self] finished in
            output.fileHandleForReading.readabilityHandler = nil
            let text = collectQueue.sync {
                String(data: collected, encoding: .utf8) ?? ""
            }
            DispatchQueue.main.async {
                self?.vmProcesses.removeValue(forKey: spec.systemID)
                if finished.terminationStatus == 0 {
                    self?.setStatus("\(spec.systemID) · runtime window open", busy: false)
                } else {
                    // Surface perslis's named fail-closed reason, not a shrug.
                    let reason = text.split(separator: "\n")
                        .first { $0.contains("error") || $0.contains("reason") }
                        .map(String.init) ?? "open failed (exit \(finished.terminationStatus))"
                    self?.setStatus("\(spec.systemID) · \(reason.prefix(160))", busy: false)
                }
                if self?.mode == .virtualMachines { self?.loadVirtualMachines() }
            }
        }
        do {
            try process.run()
            vmProcesses[spec.systemID] = process
            setStatus("\(spec.systemID) · opening identity-gated runtime window…", busy: true)
        } catch {
            setStatus("could not open \(spec.systemID): \(error.localizedDescription)", busy: false)
        }
    }

    private func openVMViewer(systemID: String, port: Int, allowInput: Bool) {
        let key = "\(systemID):\(allowInput ? "control" : "view")"
        if let running = vmViewerProcesses[key], running.isRunning {
            setStatus("\(systemID) viewer is already open", busy: false)
            return
        }
        let bundled = Bundle.main.bundleURL
            .appendingPathComponent("Contents/MacOS/PerslisBridgeViewer")
        let home = FileManager.default.homeDirectoryForCurrentUser
        let candidates = [
            bundled,
            home.appendingPathComponent("bin/perslis-bridge-viewer"),
            home.appendingPathComponent(
                "perslis-vanilla-wt/.build/release/perslis-bridge-viewer")
        ]
        guard let executable = candidates.first(where: {
            FileManager.default.isExecutableFile(atPath: $0.path)
        }) else {
            setStatus("Perslis Bridge Viewer is not built or installed", busy: false)
            return
        }
        var arguments = ["--machine-id", systemID,
                         "--host", "127.0.0.1", "--port", "\(port)"]
        if allowInput { arguments.append("--allow-input") }
        let process = Process()
        process.executableURL = executable
        process.arguments = arguments
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        process.terminationHandler = { [weak self] finished in
            DispatchQueue.main.async {
                self?.vmViewerProcesses.removeValue(forKey: key)
                self?.setStatus(
                    finished.terminationStatus == 0
                        ? "\(systemID) viewer closed"
                        : "\(systemID) viewer stopped — is the VM running?",
                    busy: false
                )
            }
        }
        do {
            try process.run()
            vmViewerProcesses[key] = process
            setStatus(allowInput
                ? "\(systemID) · opening viewer with keyboard/mouse control…"
                : "\(systemID) · opening observe-only viewer…", busy: true)
        } catch {
            setStatus("could not open \(systemID) viewer: \(error.localizedDescription)", busy: false)
        }
    }

    @objc private func viewVirtualMachineScreen(_ sender: NSButton) {
        let route = sender.identifier?.rawValue.split(separator: "|").map(String.init) ?? []
        guard route.count == 3, route[0] == "vm-view", let port = Int(route[2]),
              (1...65_535).contains(port) else {
            setStatus("VM view route is incomplete", busy: false)
            return
        }
        openVMViewer(systemID: route[1], port: port, allowInput: false)
    }

    @objc private func controlVirtualMachine(_ sender: NSButton) {
        let route = sender.identifier?.rawValue.split(separator: "|").map(String.init) ?? []
        guard route.count == 3, route[0] == "vm-control", let port = Int(route[2]),
              (1...65_535).contains(port) else {
            setStatus("VM control route is incomplete", busy: false)
            return
        }
        openVMViewer(systemID: route[1], port: port, allowInput: true)
    }

    @objc private func openVMRegistry() {
        let url = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".perslis/legacy-registry.json")
        NSWorkspace.shared.open(url)
    }

    private func defaultPhysicalLabRegistry() -> PhysicalLabRegistry {
        PhysicalLabRegistry(
            schema: "perslis.physical-lab.v1",
            target_slots: 8,
            default_policy: "L0-observe",
            network_planes: [
                "control": PhysicalLabNetworkPlane(
                    state: "ready",
                    detail: "This Mac is the modern Perslis control host."
                ),
                "broker": PhysicalLabNetworkPlane(
                    state: "not-configured",
                    detail: "No disposable legacy protocol broker is registered."
                ),
                "legacyLAN": PhysicalLabNetworkPlane(
                    state: "not-configured",
                    detail: "No isolated, default-deny legacy LAN is registered."
                ),
                "hardwareManagement": PhysicalLabNetworkPlane(
                    state: "not-configured",
                    detail: "No hardware KVM management lane is registered."
                ),
            ],
            machines: []
        )
    }

    private func loadPhysicalLabRegistry() throws -> PhysicalLabRegistry {
        let url = physicalLabRegistryURL
        if !FileManager.default.fileExists(atPath: url.path) {
            try FileManager.default.createDirectory(
                at: url.deletingLastPathComponent(),
                withIntermediateDirectories: true
            )
            try savePhysicalLabRegistry(defaultPhysicalLabRegistry())
        }
        let data = try Data(contentsOf: url)
        return try JSONDecoder().decode(PhysicalLabRegistry.self, from: data)
    }

    private func savePhysicalLabRegistry(_ registry: PhysicalLabRegistry) throws {
        let encoder = JSONEncoder()
        encoder.outputFormatting = [.prettyPrinted, .sortedKeys]
        let data = try encoder.encode(registry)
        try FileManager.default.createDirectory(
            at: physicalLabRegistryURL.deletingLastPathComponent(),
            withIntermediateDirectories: true
        )
        try data.write(to: physicalLabRegistryURL, options: .atomic)
    }

    private func readJSONDictionary(_ url: URL) -> [String: Any] {
        guard let data = try? Data(contentsOf: url),
              let value = try? JSONSerialization.jsonObject(with: data),
              let dictionary = value as? [String: Any] else { return [:] }
        return dictionary
    }

    private func loadEstateMachines(physical: PhysicalLabRegistry) -> [EstateMachineRow] {
        let home = FileManager.default.homeDirectoryForCurrentUser
        let registryURL = home.appendingPathComponent(".perslis/legacy-registry.json")
        var rows: [EstateMachineRow] = []

        if let data = try? Data(contentsOf: registryURL),
           let registry = try? JSONDecoder().decode(PerslisSystemRegistry.self, from: data) {
            let vmRoot = ((registry.vm_dir ?? "") as NSString).expandingTildeInPath
            let labels: [String: String] = [
                "win31": "Windows 3.1", "win95": "Windows 95", "win98": "Windows 98 SE",
                "winnt4": "Windows NT 4", "win2000": "Windows 2000", "winxp": "Windows XP",
                "win7": "Windows 7", "win8": "Windows 8", "win10": "Windows 10",
                "win11": "Windows 11", "dos": "FreeDOS", "ps1": "PlayStation 1",
                "cobol": "COBOL / Win95",
            ]
            for id in registry.systems.keys.sorted() {
                guard let system = registry.systems[id] else { continue }
                let imageText = system.image ?? ""
                let expanded = (imageText as NSString).expandingTildeInPath
                let imagePath: String
                if expanded.isEmpty || expanded.hasPrefix("/") {
                    imagePath = expanded
                } else {
                    imagePath = URL(fileURLWithPath: vmRoot)
                        .appendingPathComponent(expanded).path
                }
                let requiresImage = system.kind == "vm" || system.kind == "pending-direct-build"
                let ready = !requiresImage || (!imagePath.isEmpty &&
                    FileManager.default.fileExists(atPath: imagePath))
                // Registration is not a health proof. A separate transport
                // session must establish Connected state.
                let connected = false
                let transport = system.backend == "qemu" ? "QMP + framebuffer" :
                    (system.kind == "dos-run" ? "Local runtime" :
                    (system.kind == "emulator" ? "Local emulator" : "Perslis adapter"))
                let blocker = ready ? nil : (system.ready_hint ?? "Required runtime media is unavailable.")
                // Every registry system is openable through the identity-gated
                // `perslis hw legacy open` service; it fail-closes with a named
                // reason when media or identity is missing.
                let launchSpec = VMLaunchSpec(
                    systemID: id,
                    imagePath: imagePath,
                    profile: system.profile,
                    vncDisplay: system.vnc_display,
                    qmpSocket: system.qmp,
                    memoryMB: system.memory_mb,
                    smp: system.smp,
                    cpu: system.cpu
                )
                rows.append(EstateMachineRow(
                    id: id.uppercased(),
                    name: system.name ?? labels[id] ?? id,
                    operatingSystem: labels[id] ?? id,
                    transport: transport,
                    physical: false,
                    observed: true,
                    connected: connected,
                    authorization: "Not active",
                    evidence: "Registry evidence",
                    detail: system.notes ?? system.ready_hint ?? "Registered Perslis system.",
                    blocker: blocker,
                    vncHost: nil,
                    vncPort: nil,
                    vm: launchSpec
                ))
            }
        }

        for machine in physical.machines.sorted(by: { $0.perslis_id < $1.perslis_id }) {
            let transport = machine.transports.isEmpty
                ? "No transport" : machine.transports.joined(separator: " + ")
            var blockers: [String] = []
            if machine.baseline_image.trimmingCharacters(in: .whitespaces).isEmpty {
                blockers.append("baseline drive image required before modification")
            }
            if !machine.connected { blockers.append("no live transport health proof") }
            if !machine.authorized_to_operate { blockers.append("operation authorization not granted") }
            rows.append(EstateMachineRow(
                id: machine.perslis_id,
                name: machine.hostname.isEmpty ? machine.perslis_id : machine.hostname,
                operatingSystem: machine.os,
                transport: transport,
                physical: true,
                observed: machine.observed,
                connected: machine.connected,
                authorization: machine.authorized_to_operate
                    ? machine.automation_level : "Observe only",
                evidence: machine.baseline_image.isEmpty
                    ? "Baseline missing" : (machine.baseline_image as NSString).lastPathComponent,
                detail: [machine.video, machine.input.joined(separator: "/"), machine.network, machine.disk]
                    .filter { !$0.isEmpty }.joined(separator: " · "),
                blocker: blockers.isEmpty ? nil : blockers.joined(separator: " · "),
                vncHost: machine.address.isEmpty ? nil : machine.address,
                vncPort: machine.vnc_port
            ))
        }
        return rows
    }

    private func networkButton(_ title: String, symbol: String, action: Selector,
                               primary: Bool = false) -> NSButton {
        let button = NSButton(title: title, target: self, action: action)
        button.bezelStyle = primary ? .texturedRounded : .rounded
        button.image = NSImage(systemSymbolName: symbol, accessibilityDescription: title)
        button.imagePosition = .imageLeading
        button.contentTintColor = primary ? Neon.cyan : Neon.dim
        return button
    }

    private func networkSummaryCard(_ number: String, _ caption: String,
                                    _ detail: String, _ color: NSColor) -> NSView {
        let numberLabel = NSTextField(labelWithString: number)
        numberLabel.font = .boldSystemFont(ofSize: 24)
        numberLabel.textColor = color
        let captionLabel = NSTextField(labelWithString: caption)
        captionLabel.font = .systemFont(ofSize: 10, weight: .semibold)
        captionLabel.textColor = Neon.text
        let detailLabel = NSTextField(labelWithString: detail)
        detailLabel.font = .systemFont(ofSize: 10)
        detailLabel.textColor = Neon.dim
        detailLabel.lineBreakMode = .byTruncatingTail
        let stack = NSStackView(views: [numberLabel, captionLabel, detailLabel])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 3
        stack.edgeInsets = NSEdgeInsets(top: 12, left: 13, bottom: 11, right: 13)
        stack.widthAnchor.constraint(greaterThanOrEqualToConstant: 140).isActive = true
        Neon.card(stack, radius: 10)
        return stack
    }

    private func networkPlaneCard(_ title: String, plane: PhysicalLabNetworkPlane,
                                  symbol: String) -> NSView {
        let icon = NSImageView(image: NSImage(systemSymbolName: symbol,
                                             accessibilityDescription: title) ?? NSImage())
        icon.contentTintColor = plane.state == "ready" ? Neon.green : Neon.orange
        icon.translatesAutoresizingMaskIntoConstraints = false
        icon.widthAnchor.constraint(equalToConstant: 20).isActive = true
        let titleLabel = NSTextField(labelWithString: title)
        titleLabel.font = .systemFont(ofSize: 12, weight: .semibold)
        titleLabel.textColor = Neon.text
        let status = NSTextField(labelWithString: plane.state.uppercased())
        status.font = .monospacedSystemFont(ofSize: 9, weight: .semibold)
        status.textColor = plane.state == "ready" ? Neon.green : Neon.orange
        let detail = NSTextField(wrappingLabelWithString: plane.detail)
        detail.font = .systemFont(ofSize: 10)
        detail.textColor = Neon.dim
        detail.maximumNumberOfLines = 2
        let text = NSStackView(views: [titleLabel, status, detail])
        text.orientation = .vertical
        text.alignment = .leading
        text.spacing = 2
        let row = NSStackView(views: [icon, text])
        row.orientation = .horizontal
        row.alignment = .top
        row.spacing = 9
        row.edgeInsets = NSEdgeInsets(top: 11, left: 12, bottom: 11, right: 12)
        row.widthAnchor.constraint(greaterThanOrEqualToConstant: 200).isActive = true
        Neon.card(row, radius: 10)
        return row
    }

    private func estateMachineCard(_ machine: EstateMachineRow,
                                   usage: FMVMUsageMachine? = nil) -> NSView {
        let symbol = machine.physical ? "server.rack" : "desktopcomputer"
        let icon = NSImageView(image: NSImage(systemSymbolName: symbol,
                                             accessibilityDescription: machine.id) ?? NSImage())
        icon.contentTintColor = machine.connected ? Neon.green : (machine.physical ? Neon.orange : Neon.cyan)
        icon.translatesAutoresizingMaskIntoConstraints = false
        icon.widthAnchor.constraint(equalToConstant: 30).isActive = true
        icon.heightAnchor.constraint(equalToConstant: 30).isActive = true

        let title = NSTextField(labelWithString: "\(machine.id)   \(machine.operatingSystem)")
        title.font = .systemFont(ofSize: 13, weight: .semibold)
        title.textColor = Neon.text
        let route = NSTextField(labelWithString: "\(machine.transport)  ·  \(machine.evidence)")
        route.font = .monospacedSystemFont(ofSize: 10, weight: .regular)
        route.textColor = Neon.cyan
        route.lineBreakMode = .byTruncatingTail
        let detail = NSTextField(wrappingLabelWithString: machine.detail)
        detail.font = .systemFont(ofSize: 10)
        detail.textColor = Neon.dim
        detail.maximumNumberOfLines = 2
        let text = NSStackView(views: [title, route, detail])
        text.orientation = .vertical
        text.alignment = .leading
        text.spacing = 3
        text.setContentHuggingPriority(.defaultLow, for: .horizontal)

        let observed = pill(machine.observed ? "Observed" : "Not observed",
                            color: machine.observed ? Neon.green : Neon.dim)
        let connected = pill(machine.connected ? "Connected" : "Disconnected",
                             color: machine.connected ? Neon.green : Neon.orange)
        let authorized = pill(machine.authorization,
                              color: machine.authorization == "Observe only" ? Neon.orange : Neon.cyan)
        let states = NSStackView(views: [observed, connected, authorized])
        states.orientation = .horizontal
        states.alignment = .centerY
        states.spacing = 6

        let top = NSStackView(views: [icon, text, NSView(), states])
        top.orientation = .horizontal
        top.alignment = .centerY
        top.spacing = 10
        let content = NSStackView(views: [top])
        content.orientation = .vertical
        content.alignment = .leading
        content.spacing = 7
        if let usage = usage {
            let daily = NSTextField(labelWithString:
                "SELECTED DAY  ·  \(usage.sessions) session\(usage.sessions == 1 ? "" : "s")  ·  \(compactDuration(usage.seconds))  ·  \(usage.frames) sealed frames")
            daily.font = .monospacedSystemFont(ofSize: 10, weight: .semibold)
            daily.textColor = Neon.purple
            content.addArrangedSubview(daily)
        }
        if let blocker = machine.blocker, !blocker.isEmpty {
            let blocked = NSTextField(wrappingLabelWithString: "BLOCKED  ·  \(blocker)")
            blocked.font = .systemFont(ofSize: 10, weight: .semibold)
            blocked.textColor = Neon.orange
            blocked.maximumNumberOfLines = 2
            content.addArrangedSubview(blocked)
        }
        if machine.physical, let host = machine.vncHost, !host.isEmpty {
            let viewScreen = networkButton(
                "View Screen", symbol: "rectangle.inset.filled",
                action: #selector(openPhysicalMachineScreen(_:)), primary: true
            )
            viewScreen.identifier = NSUserInterfaceItemIdentifier(
                "physical-vnc|\(machine.id)|\(host)|\(machine.vncPort ?? 5900)"
            )
            let check = networkButton(
                "Check Link", symbol: "wave.3.right",
                action: #selector(probePhysicalMachine(_:))
            )
            check.identifier = NSUserInterfaceItemIdentifier("physical-probe|\(machine.id)")
            let note = NSTextField(labelWithString:
                "Authenticated bridge · observe-only · signed evidence")
            note.font = .monospacedSystemFont(ofSize: 9, weight: .medium)
            note.textColor = Neon.green
            let controls = NSStackView(views: [viewScreen, check, note, NSView()])
            controls.orientation = .horizontal
            controls.alignment = .centerY
            controls.spacing = 8
            content.addArrangedSubview(controls)
        }
        if !machine.physical, let vm = machine.vm {
            vmLaunchSpecs[vm.systemID] = vm
            var buttons: [NSView] = []
            let qmpLive = vm.qmpSocket.map {
                FileManager.default.fileExists(atPath: $0)
            } ?? false
            let launch = networkButton(
                "Open", symbol: "play.rectangle",
                action: #selector(launchVirtualMachine(_:)), primary: true
            )
            launch.identifier = NSUserInterfaceItemIdentifier("vm-launch|\(vm.systemID)")
            launch.toolTip = "Open \(vm.systemID) in its native Perslis Legacy Runtime window (viewer + control built in). Reuses a running guest."
            buttons.append(launch)
            if let display = vm.vncDisplay {
                let port = 5900 + display
                let viewScreen = networkButton(
                    "View Screen", symbol: "rectangle.inset.filled",
                    action: #selector(viewVirtualMachineScreen(_:)), primary: qmpLive
                )
                viewScreen.identifier = NSUserInterfaceItemIdentifier(
                    "vm-view|\(vm.systemID)|\(port)")
                let control = networkButton(
                    "Control", symbol: "keyboard",
                    action: #selector(controlVirtualMachine(_:))
                )
                control.identifier = NSUserInterfaceItemIdentifier(
                    "vm-control|\(vm.systemID)|\(port)")
                buttons.append(viewScreen)
                buttons.append(control)
            }
            let note = NSTextField(labelWithString: qmpLive
                ? "QMP socket present · loopback VNC :\(vm.vncDisplay ?? 0)"
                : "Identity-gated open · native runtime window")
            note.font = .monospacedSystemFont(ofSize: 9, weight: .medium)
            note.textColor = qmpLive ? Neon.green : Neon.dim
            buttons.append(note)
            buttons.append(NSView())
            let controls = NSStackView(views: buttons)
            controls.orientation = .horizontal
            controls.alignment = .centerY
            controls.spacing = 8
            content.addArrangedSubview(controls)
        }
        content.edgeInsets = NSEdgeInsets(top: 10, left: 12, bottom: 10, right: 12)
        Neon.card(content, radius: 10)
        return content
    }

    private func loadNetworkEstate() {
        networkStack.arrangedSubviews.forEach { $0.removeFromSuperview() }
        let physical: PhysicalLabRegistry
        do {
            physical = try loadPhysicalLabRegistry()
        } catch {
            let message = NSTextField(wrappingLabelWithString:
                "Physical lab registry could not be loaded: \(error.localizedDescription)")
            message.textColor = Neon.red
            networkStack.addArrangedSubview(message)
            setStatus("network registry unavailable", busy: false)
            return
        }
        let machines = loadEstateMachines(physical: physical)
        let physicalCount = physical.machines.count
        let connectedCount = machines.filter(\.connected).count
        let authorizedCount = physical.machines.filter(\.authorized_to_operate).count
        let sealURL = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".perslis/session-seals")
        let sealCount = (try? FileManager.default.contentsOfDirectory(
            at: sealURL, includingPropertiesForKeys: nil).count) ?? 0

        let heading = NSTextField(labelWithString: "Perslis Physical Legacy Lab")
        heading.font = .boldSystemFont(ofSize: 25)
        heading.textColor = Neon.text
        let subtitle = NSTextField(wrappingLabelWithString:
            "Authorized estate discovery and connection. Machine identity, policy, transport health, and evidence stay separate; registration never grants operation authority.")
        subtitle.font = .systemFont(ofSize: 12)
        subtitle.textColor = Neon.dim
        subtitle.maximumNumberOfLines = 2
        let headingText = NSStackView(views: [heading, subtitle])
        headingText.orientation = .vertical
        headingText.alignment = .leading
        headingText.spacing = 4
        headingText.setContentHuggingPriority(.defaultLow, for: .horizontal)
        let refresh = networkButton("Refresh", symbol: "arrow.clockwise",
                                    action: #selector(refreshNetworkEstate), primary: true)
        let add = networkButton("Add Machine", symbol: "plus.rectangle.on.rectangle",
                                action: #selector(addPhysicalMachine))
        let open = networkButton("Open Registry", symbol: "doc.text.magnifyingglass",
                                 action: #selector(openPhysicalLabRegistry))
        let guide = networkButton("Bridge Guide", symbol: "cable.connector",
                                  action: #selector(openPhysicalBridgeGuide))
        let exports = networkButton("Data Exports", symbol: "tablecells",
                                    action: #selector(openLegacyDataExports))
        let terminal = networkButton("COBOL Terminal", symbol: "terminal",
                                     action: #selector(openCOBOLTerminalConfig))
        let actions = NSStackView(views: [refresh, add, open, exports, terminal, guide])
        actions.orientation = .horizontal
        actions.alignment = .centerY
        actions.spacing = 7
        let header = NSStackView(views: [headingText, NSView(), actions])
        header.orientation = .horizontal
        header.alignment = .centerY
        header.spacing = 12
        networkStack.addArrangedSubview(header)
        header.widthAnchor.constraint(equalTo: networkStack.widthAnchor, constant: -16).isActive = true

        let safety = NSTextField(wrappingLabelWithString:
            "OBSERVE-ONLY DEFAULT  ·  No network traffic occurs until Check Link or View Screen is explicitly chosen. There is no subnet scan and no machine write. Physical operation requires an image, exclusive lease, explicit policy grant, and verified read-back.")
        safety.font = .systemFont(ofSize: 11, weight: .semibold)
        safety.textColor = Neon.orange
        safety.wantsLayer = true
        safety.layer?.backgroundColor = Neon.orange.withAlphaComponent(0.08).cgColor
        safety.layer?.cornerRadius = 8
        networkStack.addArrangedSubview(safety)
        safety.widthAnchor.constraint(equalTo: networkStack.widthAnchor, constant: -16).isActive = true

        let summary = NSStackView(views: [
            networkSummaryCard("\(machines.count)", "REGISTERED", "virtual + physical", Neon.cyan),
            networkSummaryCard("\(physicalCount)/\(physical.target_slots)", "PHYSICAL INVENTORY", "preserve before control", Neon.purple),
            networkSummaryCard("\(connectedCount)", "CONNECTED", "health-proven now", Neon.green),
            networkSummaryCard("\(authorizedCount)", "AUTHORIZED", "physical operation grants", Neon.orange),
            networkSummaryCard("\(sealCount)", "EVIDENCE SEALS", "durable receipts", Neon.cyan),
        ])
        summary.orientation = .horizontal
        summary.distribution = .fillEqually
        summary.spacing = 9
        networkStack.addArrangedSubview(summary)
        summary.widthAnchor.constraint(equalTo: networkStack.widthAnchor, constant: -16).isActive = true

        networkStack.addArrangedSubview(homeHeader("NETWORK PLANES"))
        let planeOrder: [(String, String, String)] = [
            ("control", "Modern Control", "shield.lefthalf.filled"),
            ("broker", "Protocol Broker", "arrow.left.arrow.right"),
            ("legacyLAN", "Isolated Legacy LAN", "network"),
            ("hardwareManagement", "KVM Management", "rectangle.connected.to.line.below"),
        ]
        let planes = NSStackView()
        planes.orientation = .horizontal
        planes.distribution = .fillEqually
        planes.spacing = 9
        for (key, label, symbol) in planeOrder {
            let value = physical.network_planes[key] ?? PhysicalLabNetworkPlane(
                state: "not-configured", detail: "No configuration recorded.")
            planes.addArrangedSubview(networkPlaneCard(label, plane: value, symbol: symbol))
        }
        networkStack.addArrangedSubview(planes)
        planes.widthAnchor.constraint(equalTo: networkStack.widthAnchor, constant: -16).isActive = true

        networkStack.addArrangedSubview(homeHeader("CONTROL PLANE"))
        let mapText = NSTextField(wrappingLabelWithString:
            "Machine Registry  →  Policy Gate  →  Evidence Log  →  System Map\n" +
            "                              ↓ Transport Router\n" +
            "Probe / Files  →  QMP / Wine  →  RDP / VNC  →  Hardware KVM  →  Vision fallback")
        mapText.font = .monospacedSystemFont(ofSize: 11, weight: .medium)
        mapText.textColor = Neon.cyan
        mapText.maximumNumberOfLines = 4
        let mapCard = NSStackView(views: [mapText])
        mapCard.edgeInsets = NSEdgeInsets(top: 12, left: 14, bottom: 12, right: 14)
        Neon.card(mapCard, radius: 10)
        networkStack.addArrangedSubview(mapCard)
        mapCard.widthAnchor.constraint(equalTo: networkStack.widthAnchor, constant: -16).isActive = true

        networkStack.addArrangedSubview(homeHeader("MACHINE REGISTRY"))
        if physicalCount == 0 {
            let empty = NSTextField(wrappingLabelWithString:
                "No physical machine has been claimed as discovered. Add PLS-M01 only after recording its OS, ports, disk type, and network identity. Preserve and hash its drive image before enabling any control transport.")
            empty.font = .systemFont(ofSize: 11)
            empty.textColor = Neon.orange
            let emptyCard = NSStackView(views: [empty])
            emptyCard.edgeInsets = NSEdgeInsets(top: 12, left: 14, bottom: 12, right: 14)
            Neon.card(emptyCard, radius: 10)
            networkStack.addArrangedSubview(emptyCard)
            emptyCard.widthAnchor.constraint(equalTo: networkStack.widthAnchor, constant: -16).isActive = true
        }
        for machine in machines {
            let card = estateMachineCard(machine)
            networkStack.addArrangedSubview(card)
            card.widthAnchor.constraint(equalTo: networkStack.widthAnchor, constant: -16).isActive = true
        }

        networkStack.addArrangedSubview(homeHeader("DATA EXCHANGE & ROUTING"))
        let exportDirectory = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".perslis/physical-lab/exports")
        let supported = Set(["json", "csv", "sql", "xml", "graphml"])
        let exportFiles = ((try? FileManager.default.contentsOfDirectory(
            at: exportDirectory,
            includingPropertiesForKeys: [.contentModificationDateKey],
            options: [.skipsHiddenFiles]
        )) ?? []).filter { supported.contains($0.pathExtension.lowercased()) }
            .sorted { left, right in
                let leftDate = (try? left.resourceValues(
                    forKeys: [.contentModificationDateKey]).contentModificationDate) ?? .distantPast
                let rightDate = (try? right.resourceValues(
                    forKeys: [.contentModificationDateKey]).contentModificationDate) ?? .distantPast
                return leftDate > rightDate
            }
        let tableLines = exportFiles.prefix(6).map(\.lastPathComponent)
        let tablePanel = networkDataPanel(
            title: "TABLES & SHEETS",
            symbol: "tablecells",
            body: tableLines.isEmpty
                ? "No structured exports yet. Authorized transports can route observed rows here without changing the legacy application."
                : tableLines.joined(separator: "\n"),
            footer: "JSON  ·  CSV  ·  SQL  ·  Excel XML"
        )
        let routePanel = networkDataPanel(
            title: "GRAPH & ROUTES",
            symbol: "point.3.connected.trianglepath.dotted",
            body: "Machine → Application → Table → Workflow\nExplicit destination only\nSource machine and evidence retained",
            footer: "GraphML  ·  SQL scripts  ·  file exchange"
        )
        let dataGrid = NSStackView(views: [tablePanel, routePanel])
        dataGrid.orientation = .horizontal
        dataGrid.distribution = .fillEqually
        dataGrid.alignment = .top
        dataGrid.spacing = 10
        networkStack.addArrangedSubview(dataGrid)
        dataGrid.widthAnchor.constraint(equalTo: networkStack.widthAnchor, constant: -16).isActive = true
        setStatus("network · \(machines.count) registered · \(connectedCount) connected · observe-only default",
                  busy: false)
    }

    private func networkDataPanel(
        title: String, symbol: String, body: String, footer: String
    ) -> NSView {
        let icon = NSImageView(image: NSImage(
            systemSymbolName: symbol, accessibilityDescription: title
        ) ?? NSImage())
        icon.contentTintColor = Neon.cyan
        icon.translatesAutoresizingMaskIntoConstraints = false
        icon.widthAnchor.constraint(equalToConstant: 22).isActive = true
        let heading = NSTextField(labelWithString: title)
        heading.font = .systemFont(ofSize: 12, weight: .semibold)
        heading.textColor = Neon.text
        let top = NSStackView(views: [icon, heading, NSView()])
        top.orientation = .horizontal
        top.alignment = .centerY
        top.spacing = 8
        let content = NSTextField(wrappingLabelWithString: body)
        content.font = .monospacedSystemFont(ofSize: 10, weight: .regular)
        content.textColor = Neon.dim
        content.maximumNumberOfLines = 7
        let formats = NSTextField(labelWithString: footer)
        formats.font = .systemFont(ofSize: 10, weight: .semibold)
        formats.textColor = Neon.green
        let panel = NSStackView(views: [top, content, formats])
        panel.orientation = .vertical
        panel.alignment = .leading
        panel.spacing = 8
        panel.edgeInsets = NSEdgeInsets(top: 12, left: 13, bottom: 12, right: 13)
        Neon.card(panel, radius: 10)
        return panel
    }

    @objc private func refreshNetworkEstate() {
        loadNetworkEstate()
    }

    @objc private func openPhysicalLabRegistry() {
        do {
            _ = try loadPhysicalLabRegistry()
            NSWorkspace.shared.open(physicalLabRegistryURL)
        } catch {
            setStatus("could not open physical lab registry", busy: false)
        }
    }

    @objc private func openPhysicalBridgeGuide() {
        let guide = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent("perslis-vanilla-wt/docs/PHYSICAL_LEGACY_LAN.md")
        if FileManager.default.fileExists(atPath: guide.path) {
            NSWorkspace.shared.open(guide)
        } else {
            setStatus("physical bridge guide is not installed", busy: false)
        }
    }

    @objc private func openLegacyDataExports() {
        let directory = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".perslis/physical-lab/exports")
        do {
            try FileManager.default.createDirectory(
                at: directory, withIntermediateDirectories: true,
                attributes: [.posixPermissions: 0o700]
            )
            NSWorkspace.shared.open(directory)
        } catch {
            setStatus("could not open legacy data exports", busy: false)
        }
    }

    @objc private func openCOBOLTerminalConfig() {
        let example = FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(
                "perslis-vanilla-wt/docs/examples/tn3270-terminal.json")
        if FileManager.default.fileExists(atPath: example.path) {
            NSWorkspace.shared.open(example)
            setStatus("configure the approved TN3270 host, fields, and workflow lease", busy: false)
        } else {
            setStatus("TN3270 configuration template is not installed", busy: false)
        }
    }

    @objc private func openPhysicalMachineScreen(_ sender: NSButton) {
        let route = sender.identifier?.rawValue.split(
            separator: "|", omittingEmptySubsequences: false
        ).map(String.init) ?? []
        guard route.count == 4, route[0] == "physical-vnc",
              !route[1].isEmpty, !route[2].isEmpty,
              let port = Int(route[3]),
              (1...65_535).contains(port) else {
            setStatus("physical screen route is incomplete", busy: false)
            return
        }
        let machineID = route[1]
        let host = route[2]
        if let running = physicalViewerProcesses[machineID], running.isRunning {
            setStatus("\(machineID) viewer is already running", busy: false)
            return
        }

        let bundled = Bundle.main.bundleURL
            .appendingPathComponent("Contents/MacOS/PerslisBridgeViewer")
        let home = FileManager.default.homeDirectoryForCurrentUser
        let candidates = [
            bundled,
            home.appendingPathComponent("bin/perslis-bridge-viewer"),
            home.appendingPathComponent(
                "perslis-vanilla-wt/.build/release/perslis-bridge-viewer")
        ]
        guard let executable = candidates.first(where: {
            FileManager.default.isExecutableFile(atPath: $0.path)
        }) else {
            setStatus("Perslis Bridge Viewer is not built or installed", busy: false)
            return
        }

        let process = Process()
        process.executableURL = executable
        process.arguments = [
            "--machine-id", machineID,
            "--host", host,
            "--port", "\(port)"
        ]
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        process.terminationHandler = { [weak self] finished in
            DispatchQueue.main.async {
                self?.physicalViewerProcesses.removeValue(forKey: machineID)
                self?.setStatus(
                    finished.terminationStatus == 0
                        ? "\(machineID) viewer closed"
                        : "\(machineID) viewer stopped with an error",
                    busy: false
                )
            }
        }
        do {
            try process.run()
            physicalViewerProcesses[machineID] = process
            setStatus("\(machineID) · opening authenticated observe-only bridge…", busy: true)
        } catch {
            setStatus("could not open \(machineID): \(error.localizedDescription)", busy: false)
        }
    }

    @objc private func probePhysicalMachine(_ sender: NSButton) {
        let route = sender.identifier?.rawValue.split(
            separator: "|", omittingEmptySubsequences: false
        ).map(String.init) ?? []
        guard route.count == 2, route[0] == "physical-probe", !route[1].isEmpty else {
            setStatus("physical link route is incomplete", busy: false)
            return
        }
        let machineID = route[1]
        let bundled = Bundle.main.bundleURL.appendingPathComponent(
            "Contents/MacOS/PerslisEstate")
        let home = FileManager.default.homeDirectoryForCurrentUser
        let candidates = [
            bundled,
            home.appendingPathComponent("bin/perslis-estate"),
            home.appendingPathComponent("perslis-vanilla-wt/.build/release/perslis-estate")
        ]
        guard let executable = candidates.first(where: {
            FileManager.default.isExecutableFile(atPath: $0.path)
        }) else {
            setStatus("Perslis estate probe is not built or installed", busy: false)
            return
        }
        sender.isEnabled = false
        setStatus("\(machineID) · checking only the approved endpoint…", busy: true)
        DispatchQueue.global(qos: .userInitiated).async { [weak self, weak sender] in
            let process = Process()
            let output = Pipe()
            process.executableURL = executable
            process.arguments = [
                "probe", "--machine", machineID,
                "--registry", self?.physicalLabRegistryURL.path ?? "",
                "--timeout", "2"
            ]
            process.standardOutput = output
            process.standardError = output
            do {
                try process.run()
                process.waitUntilExit()
                let data = output.fileHandleForReading.readDataToEndOfFile()
                let object = (try? JSONSerialization.jsonObject(with: data)) as? [String: Any]
                let reachable = object?["reachable"] as? Bool ?? false
                let message = object?["message"] as? String ?? "no probe result"
                DispatchQueue.main.async {
                    sender?.isEnabled = true
                    self?.setStatus(
                        reachable
                            ? "\(machineID) reachable · still observe-only"
                            : "\(machineID) unavailable · \(message.prefix(90))",
                        busy: false
                    )
                }
            } catch {
                DispatchQueue.main.async {
                    sender?.isEnabled = true
                    self?.setStatus("\(machineID) link check failed", busy: false)
                }
            }
        }
    }

    @objc private func addPhysicalMachine() {
        var registry: PhysicalLabRegistry
        do { registry = try loadPhysicalLabRegistry() }
        catch {
            setStatus("physical lab registry unavailable", busy: false)
            return
        }
        let claimed = Set(registry.machines.map(\.perslis_id))
        let suggested = (1...max(8, registry.target_slots))
            .map { String(format: "PLS-M%02d", $0) }
            .first { !claimed.contains($0) } ?? "PLS-M\(registry.machines.count + 1)"

        let id = NSTextField(string: suggested)
        let os = NSTextField(string: "")
        let host = NSTextField(string: "")
        let address = NSTextField(string: "")
        let vncPort = NSTextField(string: "5900")
        let video = NSTextField(string: "VGA")
        let input = NSTextField(string: "PS/2 keyboard, PS/2 mouse")
        let network = NSTextField(string: "10/100 Ethernet")
        let disk = NSTextField(string: "IDE")
        let fields: [(String, NSTextField)] = [
            ("Perslis ID", id), ("Operating system", os), ("Hostname", host),
            ("Approved address", address), ("VNC port", vncPort),
            ("Video", video), ("Input", input),
            ("Network", network), ("Disk", disk),
        ]
        let form = NSStackView()
        form.orientation = .vertical
        form.alignment = .leading
        form.spacing = 7
        form.translatesAutoresizingMaskIntoConstraints = false
        for (name, field) in fields {
            let label = NSTextField(labelWithString: name)
            label.font = .systemFont(ofSize: 11, weight: .medium)
            label.textColor = Neon.dim
            label.translatesAutoresizingMaskIntoConstraints = false
            label.widthAnchor.constraint(equalToConstant: 125).isActive = true
            field.translatesAutoresizingMaskIntoConstraints = false
            field.widthAnchor.constraint(equalToConstant: 300).isActive = true
            let row = NSStackView(views: [label, field])
            row.orientation = .horizontal
            row.alignment = .centerY
            row.spacing = 8
            form.addArrangedSubview(row)
        }
        let note = NSTextField(wrappingLabelWithString:
            "The machine is added as observed inventory only. Connected and Authorized remain false until independent health and policy proofs exist.")
        note.font = .systemFont(ofSize: 10)
        note.textColor = Neon.orange
        note.maximumNumberOfLines = 3
        note.widthAnchor.constraint(equalToConstant: 433).isActive = true
        form.addArrangedSubview(note)

        let alert = NSAlert()
        alert.messageText = "Add Physical Legacy Machine"
        alert.informativeText = "Record facts only; this does not probe or connect to the address."
        alert.addButton(withTitle: "Add Observe-Only")
        alert.addButton(withTitle: "Cancel")
        alert.accessoryView = form
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        let machineID = id.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let system = os.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let approvedAddress = address.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let approvedVNCPort = Int(vncPort.stringValue)
        guard !machineID.isEmpty, !system.isEmpty, !claimed.contains(machineID) else {
            setStatus("machine needs a unique Perslis ID and operating system", busy: false)
            return
        }
        if !approvedAddress.isEmpty,
           (approvedVNCPort == nil || !(1...65_535).contains(approvedVNCPort!)) {
            setStatus("VNC port must be between 1 and 65535", busy: false)
            return
        }
        registry.machines.append(PhysicalLabMachine(
            perslis_id: machineID,
            os: system,
            hostname: host.stringValue.trimmingCharacters(in: .whitespacesAndNewlines),
            address: approvedAddress,
            vnc_port: approvedAddress.isEmpty ? nil : approvedVNCPort,
            video: video.stringValue.trimmingCharacters(in: .whitespacesAndNewlines),
            input: input.stringValue.split(separator: ",").map {
                $0.trimmingCharacters(in: .whitespacesAndNewlines)
            }.filter { !$0.isEmpty },
            network: network.stringValue.trimmingCharacters(in: .whitespacesAndNewlines),
            disk: disk.stringValue.trimmingCharacters(in: .whitespacesAndNewlines),
            known_apps: [],
            baseline_image: "",
            transports: approvedAddress.isEmpty ? [] : ["Perslis Bridge / VNC"],
            automation_level: "L0-observe",
            observed: true,
            connected: false,
            authorized_to_operate: false
        ))
        do {
            try savePhysicalLabRegistry(registry)
            loadNetworkEstate()
            setStatus("\(machineID) inventoried · observe only · baseline image required", busy: false)
        } catch {
            setStatus("could not save \(machineID): \(error.localizedDescription)", busy: false)
        }
    }

    // Physical operation surfaces are launched from Network through the native,
    // authenticated Perslis Bridge viewer. LIST contains no agent web console.

   private func semanticHeader(_ title: String, subtitle: String,
                                symbol: String, color: NSColor) -> NSView {
        let icon = NSImageView()
        icon.image = NSImage(systemSymbolName: symbol, accessibilityDescription: title)
        icon.contentTintColor = color
        icon.translatesAutoresizingMaskIntoConstraints = false
        icon.widthAnchor.constraint(equalToConstant: 28).isActive = true
        icon.heightAnchor.constraint(equalToConstant: 28).isActive = true
        let heading = NSTextField(labelWithString: title)
        heading.font = .systemFont(ofSize: 24, weight: .bold)
        heading.textColor = Neon.text
        let detail = NSTextField(wrappingLabelWithString: subtitle)
        detail.font = .systemFont(ofSize: 12)
        detail.textColor = Neon.dim
        detail.maximumNumberOfLines = 2
        let words = NSStackView(views: [heading, detail])
        words.orientation = .vertical
        words.alignment = .leading
        words.spacing = 3
        let row = NSStackView(views: [icon, words])
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 12
        row.edgeInsets = NSEdgeInsets(top: 8, left: 6, bottom: 22, right: 6)
        return row
    }

    private func facetRow(_ facet: FMFacet, index: Int) -> NSView {
        let colors = [Neon.cyan, Neon.purple, Neon.green, Neon.orange, Neon.red]
        let color = colors[index % colors.count]
        let symbol = NSImageView()
        symbol.image = NSImage(systemSymbolName: facet.kind == "person" ? "person.fill" : "number",
                               accessibilityDescription: facet.label)
        symbol.contentTintColor = color
        symbol.translatesAutoresizingMaskIntoConstraints = false
        symbol.widthAnchor.constraint(equalToConstant: 26).isActive = true
        symbol.heightAnchor.constraint(equalToConstant: 26).isActive = true
        let name = NSTextField(labelWithString: facet.label)
        name.font = .systemFont(ofSize: 15, weight: .semibold)
        name.textColor = Neon.text
        let pathNames = facet.paths.prefix(3).map { ($0 as NSString).lastPathComponent }
        let context = pathNames.isEmpty
            ? "No linked files yet"
            : pathNames.joined(separator: "  ·  ")
        let detail = NSTextField(labelWithString: context)
        detail.font = .systemFont(ofSize: 11)
        detail.textColor = Neon.dim
        detail.lineBreakMode = .byTruncatingMiddle
        let words = NSStackView(views: [name, detail])
        words.orientation = .vertical
        words.alignment = .leading
        words.spacing = 3
        let count = NSTextField(labelWithString: "\(facet.count) item\(facet.count == 1 ? "" : "s")")
        count.font = .systemFont(ofSize: 11, weight: .medium)
        count.textColor = color
        let chevron = NSImageView()
        chevron.image = NSImage(systemSymbolName: "chevron.right", accessibilityDescription: "Explore")
        chevron.contentTintColor = Neon.dim
        let row = NSStackView(views: [symbol, words, NSView(), count, chevron])
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 12
        row.edgeInsets = NSEdgeInsets(top: 13, left: 8, bottom: 13, right: 12)
        row.identifier = NSUserInterfaceItemIdentifier("facet:\(facet.label)")
        row.addGestureRecognizer(NSClickGestureRecognizer(target: self,
                                                           action: #selector(facetClicked(_:))))
        let separator = NSBox()
        separator.boxType = .separator
        let wrap = NSStackView(views: [row, separator])
        wrap.orientation = .vertical
        wrap.alignment = .leading
        wrap.spacing = 0
        coupleWidthToViewport(row, wrap)
        coupleWidthToViewport(separator, wrap)
        return wrap
    }

    private func loadFacets(_ kind: String, into stack: TopAlignedStackView) {
        setStatus("organizing \(kind)…", busy: true)
        let requestedDay = selectedDayISO
        var args = ["facets", kind, "--json"]
        if let day = requestedDay, !day.isEmpty { args += ["--date", day] }
        Backend.decode(args, FMFacetsResponse.self) { [weak self, weak stack] result, error in
            guard let self = self, let stack = stack else { return }
            guard self.selectedDayISO == requestedDay else { return }
            stack.arrangedSubviews.forEach { $0.removeFromSuperview() }
            let isPeople = kind == "people"
            stack.addArrangedSubview(self.semanticHeader(
                isPeople ? "People" : "Topics",
                subtitle: isPeople
                    ? "Files, conversations, and projects connected to people on \(self.selectedDayISO ?? "all dates")."
                    : "The ideas and projects observed on \(self.selectedDayISO ?? "all dates").",
                symbol: isPeople ? "person.2.fill" : "point.3.connected.trianglepath.dotted",
                color: isPeople ? Neon.green : Neon.purple
            ))
            guard let result = result else {
                let failed = NSTextField(wrappingLabelWithString: "Couldn’t load \(kind). \(error ?? "")")
                failed.textColor = Neon.orange
                stack.addArrangedSubview(failed)
                self.setStatus("\(kind) unavailable", busy: false)
                return
            }
            if result.facets.isEmpty {
                let emptyIcon = NSImageView()
                emptyIcon.image = NSImage(
                    systemSymbolName: isPeople ? "person.crop.circle.badge.plus" : "sparkles",
                    accessibilityDescription: "No \(kind) yet"
                )
                emptyIcon.contentTintColor = isPeople ? Neon.green : Neon.purple
                emptyIcon.translatesAutoresizingMaskIntoConstraints = false
                emptyIcon.widthAnchor.constraint(equalToConstant: 42).isActive = true
                emptyIcon.heightAnchor.constraint(equalToConstant: 42).isActive = true
                let emptyTitle = NSTextField(labelWithString:
                    isPeople ? "No people linked yet" : "No topics linked yet")
                emptyTitle.font = .systemFont(ofSize: 16, weight: .semibold)
                emptyTitle.textColor = Neon.text
                let empty = NSTextField(wrappingLabelWithString: result.empty_message)
                empty.font = .systemFont(ofSize: 13)
                empty.textColor = Neon.dim
                empty.maximumNumberOfLines = 0
                let hint = NSTextField(wrappingLabelWithString: isPeople
                    ? "Add a tag like person:Ada to a file or conversation. LIST will connect it here automatically."
                    : "Meaningful project and file tags will appear here automatically.")
                hint.font = .systemFont(ofSize: 11)
                hint.textColor = Neon.cyan
                hint.maximumNumberOfLines = 0
                let emptyState = NSStackView(views: [emptyIcon, emptyTitle, empty, hint])
                emptyState.orientation = .vertical
                emptyState.alignment = .leading
                emptyState.spacing = 9
                emptyState.edgeInsets = NSEdgeInsets(top: 26, left: 10, bottom: 10, right: 10)
                stack.addArrangedSubview(emptyState)
                emptyState.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -24).isActive = true
            } else {
                for (index, facet) in result.facets.enumerated() {
                    let row = self.facetRow(facet, index: index)
                    stack.addArrangedSubview(row)
                    row.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -16).isActive = true
                }
            }
            self.setStatus("\(result.facets.count) \(kind) · click to explore related files", busy: false)
        }
    }

    @objc private func facetClicked(_ gesture: NSClickGestureRecognizer) {
        guard let raw = gesture.view?.identifier?.rawValue, raw.hasPrefix("facet:") else { return }
        searchField.stringValue = String(raw.dropFirst("facet:".count))
        showMode(.files)
        runSearch()
    }

    // MARK: mode switching

    func showMode(_ newMode: Mode) {
        mode = newMode
        pushState("mode:\(newMode.rawValue)")
        highlightSidebar()
        scopeRow.isHidden = newMode != .files
        contentToolbar.isHidden = newMode == .days || newMode == .home
            || newMode == .graph || newMode == .people || newMode == .network
            || newMode == .virtualMachines || newMode == .notes || newMode == .aiHistory
            || newMode == .billing || newMode == .projects || newMode == .videos
            || newMode == .hours || newMode == .applications
        // The day rail is a persistent part of the shell: it keeps temporal
        // context visible while browsing files, topics, or conversations.
        // Chat is the exception — it takes over the rail's space so the
        // conversation fills the column where the calendar normally sits.
        calendarWidth.constant = (newMode == .network || newMode == .billing || newMode == .chat || newMode == .applications)
            ? 0 : (calendarVisible ? 272 : 0)
        switch newMode {
        case .home: titleLabel.stringValue = "Overview"
        case .files: titleLabel.stringValue = "Files"
        case .days: titleLabel.stringValue = "Days"
        case .chat: titleLabel.stringValue = "Chat"
        case .graph: titleLabel.stringValue = "Topics"
        case .people: titleLabel.stringValue = "People"
        case .network: titleLabel.stringValue = "Network"
        case .virtualMachines: titleLabel.stringValue = "Virtual Machines"
        case .notes: titleLabel.stringValue = "Notes"
        case .aiHistory: titleLabel.stringValue = "AI History"
        case .billing: titleLabel.stringValue = "Client Hours"
        case .projects: titleLabel.stringValue = "Projects"
        case .videos: titleLabel.stringValue = "Video Memory"
        case .hours: titleLabel.stringValue = "Hours"
        case .applications: titleLabel.stringValue = "Applications"
        }
        if newMode != .videos { videoArchivePane.pause() }
        if newMode != .applications { applicationsPane.pause() }
        for sub in contentContainer.subviews { sub.isHidden = true }
        switch newMode {
        case .home:
            homeView.isHidden = false
            searchField.placeholderString = "Search files, images, projects, and memory…"
            loadDashboard()
        case .files:
            filesView.isHidden = false
            searchField.placeholderString = "Search files, projects, and memory…"
            if selectedDayISO != nil {
                activeScope = "Selected Day"
                refreshScopeChips()
            }
            runSearch()
            view.window?.makeFirstResponder(searchField)
        case .days:
            daysView.isHidden = false
            searchField.placeholderString = "Search files, images, projects, and memory…"
            reloadDays(filter: "")
        case .chat:
            chatView.isHidden = false
            searchField.placeholderString = "Search files, images, projects, and memory…"
            reloadSessions(day: selectedDayISO)
            view.window?.makeFirstResponder(composer)
        case .graph:
            graphWrapper.isHidden = false
            searchField.placeholderString = "Search topics and connections…"
            loadFacets("topics", into: topicStack)
        case .people:
            peopleView.isHidden = false
            searchField.placeholderString = "Search people, files, and conversations…"
            loadFacets("people", into: peopleStack)
        case .network:
            networkView.isHidden = false
            searchField.placeholderString = "Search files, images, projects, and memory…"
            loadNetworkEstate()
        case .virtualMachines:
            vmView.isHidden = false
            searchField.placeholderString = "Search files, images, projects, and memory…"
            loadVirtualMachines()
        case .notes:
            notesPane.isHidden = false
            notesPane.reload(day: selectedDayISO)
        case .applications:
            applicationsPane.isHidden = false
            searchField.placeholderString = "Search files, images, projects, and memory…"
            applicationsPane.reload()
        case .aiHistory:
            aiHistoryPane.isHidden = false
            aiHistoryPane.reload(day: selectedDayISO)
        case .billing:
            billingView.isHidden = false
            searchField.placeholderString = "Search files, projects, and memory…"
            loadBillingDashboard()
        case .projects:
            projectWorkspacePane.isHidden = false
            searchField.placeholderString = "Search projects, history, and files…"
            let preferred = preferredProjectWorkspacePath
            preferredProjectWorkspacePath = nil
            projectWorkspacePane.reload(day: selectedDayISO, preferredProject: preferred)
        case .videos:
            videoArchivePane.isHidden = false
            searchField.placeholderString = "Search files, images, projects, and memory…"
            videoArchivePane.reload(day: selectedDayISO)
        case .hours:
            hoursPane.isHidden = false
            searchField.placeholderString = "Search files, images, projects, and memory…"
            hoursPane.reload(day: selectedDayISO)
        }
    }

    @objc private func searchSubmitted() {
        // The product-header field is search only. Chat is entered explicitly
        // through its tab/composer, never inferred from wording in this field.
        if mode == .files {
            runSearch()
            return
        }
        let filesAlreadyLoaded = lastResponse != nil
        showMode(.files)
        // showMode loads the first result set when none exists; otherwise the
        // newly submitted query needs an explicit refresh.
        if filesAlreadyLoaded { runSearch() }
    }

    private func looksLikeQuestion(_ raw: String) -> Bool {
        let query = raw.lowercased().trimmingCharacters(in: .whitespacesAndNewlines)
        guard !query.isEmpty else { return false }
        if query.hasSuffix("?") { return true }
        let openings = [
            "what ", "why ", "how ", "when ", "where ", "which ", "who ",
            "tell me", "show me", "give me", "summarize", "explain", "explore",
            "walk me", "go through", "can you", "could you", "did we", "do we",
        ]
        if openings.contains(where: { query.hasPrefix($0) }) { return true }

        // Memory queries are conversational and often typed quickly. Do not
        // require the opening word to be perfect: "afind me the kist-loop
        // projects whats important" is clearly research, not a filename.
        let tokens = query.split { !$0.isLetter && !$0.isNumber }
            .map(String.init)
        let inquiryWords: Set<String> = [
            "what", "whats", "why", "how", "when", "where", "which", "who",
            "find", "show", "tell", "give", "summarize", "explain", "explore",
            "research", "describe", "important", "worked", "working",
        ]
        let subjectWords: Set<String> = [
            "project", "projects", "repo", "repos", "repository", "system",
            "files", "folders", "work", "history",
        ]
        let hasInquiry = tokens.contains { token in
            inquiryWords.contains(token)
                || (token.count <= 6 && token.hasSuffix("find"))
                || token == "whta" || token == "waht" || token == "wat"
        }
        let hasSubject = !subjectWords.isDisjoint(with: Set(tokens))
        if tokens.count >= 4 && hasInquiry { return true }
        if tokens.count >= 3 && hasInquiry && hasSubject { return true }

        // Long prose is almost never an exact filename. Paths and obvious
        // extensions stay in deterministic file search.
        let looksLikePath = query.contains("/") || query.contains("\\")
            || query.range(of: #"\.[a-z0-9]{1,8}$"#, options: .regularExpression) != nil
        return tokens.count >= 8 && !looksLikePath
    }

    // The calendar is shared temporal context, not a navigation shortcut. A
    // click keeps the current surface open and reloads that surface for the
    // selected day; Days itself still loads the full journal.
    private func openDay(_ iso: String) {
        selectedDayISO = iso
        if mode == .files {
            activeScope = "Selected Day"
            refreshScopeChips()
        }
        reloadDays(filter: "")
        refreshSelectedDaySurface()
    }

    private func refreshSelectedDaySurface() {
        switch mode {
        case .files:
            runSearch()
        case .days:
            if let day = selectedDayISO { loadDayContent(day) }
        case .chat:
            reloadSessions(day: selectedDayISO)
        case .graph:
            loadFacets("topics", into: topicStack)
        case .people:
            loadFacets("people", into: peopleStack)
        case .virtualMachines:
            loadVirtualMachines()
        case .notes:
            notesPane.reload(day: selectedDayISO)
        case .aiHistory:
            aiHistoryPane.reload(day: selectedDayISO)
        case .projects:
            projectWorkspacePane.reload(day: selectedDayISO)
        case .videos:
            videoArchivePane.reload(day: selectedDayISO)
        case .hours:
            hoursPane.reload(day: selectedDayISO)
        case .home, .network, .billing, .applications:
            break
        }
    }

    private func setStatus(_ text: String, busy: Bool = false) {
        statusLabel.stringValue = text
        if busy { spinner.startAnimation(nil) } else { spinner.stopAnimation(nil) }
    }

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

    private func showWhy(path: String) {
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

    private func buildDetailView() {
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

    // MARK: days mode

    // The sticky calendar sidebar — always visible (between nav + content),
    // slides in/out via the toolbar calendar toggle.
    private func buildCalendarSidebar() -> NSView {
        daysListStack.orientation = .vertical
        daysListStack.alignment = .leading
        daysListStack.spacing = 8
        daysListStack.edgeInsets = NSEdgeInsets(top: 22, left: 14, bottom: 14, right: 12)
        daysListStack.translatesAutoresizingMaskIntoConstraints = false
        let listScroll = NSScrollView()
        listScroll.hasVerticalScroller = true
        listScroll.drawsBackground = false
        listScroll.documentView = daysListStack
        listScroll.translatesAutoresizingMaskIntoConstraints = false
        coupleWidthToViewport(daysListStack, listScroll)

        let column = NSView()
        column.wantsLayer = true
        column.layer?.backgroundColor = Neon.header.cgColor
        column.layer?.borderWidth = 0
        column.translatesAutoresizingMaskIntoConstraints = false
        column.addSubview(listScroll)
        NSLayoutConstraint.activate([
            listScroll.topAnchor.constraint(equalTo: column.topAnchor),
            listScroll.bottomAnchor.constraint(equalTo: column.bottomAnchor),
            listScroll.leadingAnchor.constraint(equalTo: column.leadingAnchor),
            listScroll.trailingAnchor.constraint(equalTo: column.trailingAnchor),
        ])
        calendarWidth = column.widthAnchor.constraint(equalToConstant: 272)
        calendarWidth.isActive = true
        column.clipsToBounds = true
        calendarSidebar = column
        reloadDays(filter: "")
        return column
    }

    @objc private func toggleCalendar() {
        calendarVisible.toggle()
        NSAnimationContext.runAnimationGroup { ctx in
            ctx.duration = 0.22
            calendarWidth.animator().constant = calendarVisible ? 272 : 0
        }
        calendarToggle.contentTintColor = calendarVisible ? Neon.cyan : Neon.dim
    }

    private func buildDaysView() {
        writeTodayButton.title = "Write today's journal now"
        writeTodayButton.bezelStyle = .rounded
        writeTodayButton.contentTintColor = Neon.cyan
        writeTodayButton.target = self
        writeTodayButton.action = #selector(writeTodayJournal)

        dayContentStack.orientation = .vertical
        dayContentStack.alignment = .leading
        dayContentStack.spacing = 18
        dayContentStack.edgeInsets = NSEdgeInsets(top: 0, left: 0, bottom: 18, right: 10)
        dayContentStack.translatesAutoresizingMaskIntoConstraints = false

        dayContentScroll.hasVerticalScroller = true
        dayContentScroll.autohidesScrollers = true
        dayContentScroll.drawsBackground = false
        dayContentScroll.documentView = dayContentStack
        coupleWidthToViewport(dayContentStack, dayContentScroll)
        daysView = dayContentScroll
        pinToContainer(dayContentScroll)
    }

    private func longDate(_ iso: String) -> String {
        let source = DateFormatter(); source.dateFormat = "yyyy-MM-dd"
        let output = DateFormatter(); output.dateFormat = "MMMM d, yyyy"
        guard let date = source.date(from: iso) else { return iso }
        return output.string(from: date)
    }

    private func dayActionButton(_ title: String, symbol: String,
                                 action: Selector) -> NSButton {
        let button = NSButton(title: title, target: self, action: action)
        button.image = NSImage(systemSymbolName: symbol, accessibilityDescription: title)
        button.imagePosition = .imageLeading
        button.isBordered = false
        button.font = .systemFont(ofSize: 12, weight: .medium)
        button.contentTintColor = Neon.text
        button.wantsLayer = true
        button.layer?.backgroundColor = NSColor.clear.cgColor
        button.layer?.borderColor = Neon.border.cgColor
        button.layer?.borderWidth = 1
        button.layer?.cornerRadius = 8
        button.translatesAutoresizingMaskIntoConstraints = false
        button.heightAnchor.constraint(equalToConstant: 36).isActive = true
        button.widthAnchor.constraint(greaterThanOrEqualToConstant: title.isEmpty ? 40 : 88).isActive = true
        return button
    }

    private func dayMetricCard(value: String, caption: String, color: NSColor,
                               tooltip: String? = nil) -> NSView {
        let number = NSTextField(labelWithString: value)
        number.font = .systemFont(ofSize: 20, weight: .semibold)
        number.textColor = color
        let label = NSTextField(labelWithString: caption)
        label.font = .systemFont(ofSize: 11, weight: .medium)
        label.textColor = Neon.dim
        let stack = NSStackView(views: [number, label])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 4
        stack.edgeInsets = NSEdgeInsets(top: 13, left: 16, bottom: 12, right: 12)
        Neon.unframed(stack)
        stack.toolTip = tooltip
        stack.heightAnchor.constraint(equalToConstant: 72).isActive = true
        return stack
    }

    private func journalNarrative(_ raw: String, entries: [FMEntry], iso: String) -> String {
        var theme = ""
        var mission = ""
        var learned: [String] = []
        var inLearned = false
        for line in raw.components(separatedBy: "\n") {
            let clean = line.trimmingCharacters(in: .whitespaces)
            if clean.hasPrefix("**Theme:**") {
                theme = clean.replacingOccurrences(of: "**Theme:**", with: "")
                    .trimmingCharacters(in: .whitespaces)
            } else if clean.hasPrefix("**Mission:**") {
                mission = clean.replacingOccurrences(of: "**Mission:**", with: "")
                    .trimmingCharacters(in: .whitespaces)
            } else if clean.hasPrefix("## ") {
                inLearned = clean.contains("LEARNED")
            } else if inLearned && clean.hasPrefix("- ") {
                learned.append(String(clean.dropFirst(2)))
            }
        }

        if raw.isEmpty {
            if entries.isEmpty {
                return "No activity has been captured for this day yet. List will build the journal as files, notes, and conversations arrive."
            }
            let subjects = entries.prefix(3).compactMap { $0.summary }.joined(separator: " ")
            return "List captured \(entries.count) item\(entries.count == 1 ? "" : "s") on \(longDate(iso)). " + subjects
        }

        var paragraphs: [String] = []
        if !theme.isEmpty {
            paragraphs.append("The day centered on \(theme.lowercased()). " +
                              (mission.isEmpty ? "" : mission))
        } else if !mission.isEmpty {
            paragraphs.append(mission)
        }
        if !learned.isEmpty {
            paragraphs.append("What stood out: " + learned.prefix(3).joined(separator: "; ") + ".")
        }
        return paragraphs.isEmpty ? extractSummary(raw) : paragraphs.joined(separator: "\n\n")
    }

    private func topicNames(from entries: [FMEntry]) -> [String] {
        var counts: [String: Int] = [:]
        for entry in entries {
            for raw in (entry.tags ?? "").split(separator: ",") {
                let name = raw.trimmingCharacters(in: .whitespacesAndNewlines)
                guard !name.isEmpty, name.lowercased() != "journal" else { continue }
                counts[name, default: 0] += 1
            }
        }
        return counts.sorted { lhs, rhs in
            lhs.value == rhs.value ? lhs.key < rhs.key : lhs.value > rhs.value
        }.prefix(5).map { $0.key }
    }

    private func pill(_ text: String, color: NSColor, filled: Bool = false) -> NSView {
        let dot = NSTextField(labelWithString: "●")
        dot.font = .systemFont(ofSize: 8)
        dot.textColor = filled ? .white : color
        let label = NSTextField(labelWithString: text)
        label.font = .systemFont(ofSize: 10, weight: .medium)
        label.textColor = filled ? .white : Neon.text
        let row = NSStackView(views: [dot, label])
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 5
        row.edgeInsets = NSEdgeInsets(top: 5, left: 8, bottom: 5, right: 8)
        row.wantsLayer = true
        row.layer?.cornerRadius = 11
        row.layer?.backgroundColor = filled ? color.cgColor : NSColor.clear.cgColor
        row.layer?.borderWidth = filled ? 0 : 1
        row.layer?.borderColor = color.withAlphaComponent(0.32).cgColor
        row.setContentHuggingPriority(.required, for: .horizontal)
        row.setContentCompressionResistancePriority(.required, for: .horizontal)
        return row
    }

    private func dayCaptureCard(_ entry: FMEntry, color: NSColor) -> NSView {
        let thumb = NSImageView()
        thumb.imageScaling = .scaleProportionallyUpOrDown
        thumb.wantsLayer = true
        thumb.layer?.cornerRadius = 7
        thumb.layer?.masksToBounds = true
        thumb.layer?.backgroundColor = Neon.elevated.cgColor
        thumb.translatesAutoresizingMaskIntoConstraints = false
        thumb.heightAnchor.constraint(equalToConstant: 168).isActive = true
        // Full-resolution screenshots land here when no thumbnail exists.
        // Without this, the image's intrinsic width inflates the card, the
        // fillEqually row, and ultimately the WINDOW's minimum size — the
        // app literally could not be shrunk. The card's edge pins define
        // the width; the image must never vote.
        thumb.setContentCompressionResistancePriority(.init(rawValue: 1), for: .horizontal)
        thumb.setContentHuggingPriority(.init(rawValue: 1), for: .horizontal)
        let path = entry.file_path
        let displayPath = entry.thumbnail_path ?? path
        if FileManager.default.fileExists(atPath: displayPath),
           let image = NSImage(contentsOfFile: displayPath) {
            thumb.image = image
        } else {
            thumb.image = NSWorkspace.shared.icon(forFile: path)
        }

        let ext = (path as NSString).pathExtension.lowercased()
        let tags = (entry.tags ?? "").lowercased()
        let kind = tags.contains("conversation") ? "Conversation" : (
            tags.contains("note") ? "Note" : (
                ["png", "jpg", "jpeg", "gif", "heic", "webp", "tiff", "bmp", "avif"]
                    .contains(ext) ? "Screenshot" : (ext == "md" ? "Note" : "File")
            )
        )
        if kind == "Conversation" {
            thumb.image = NSImage(systemSymbolName: "bubble.left.and.bubble.right.fill",
                                  accessibilityDescription: kind)
            thumb.contentTintColor = Neon.green
        } else if kind == "Note" && thumb.image == nil {
            thumb.image = NSImage(systemSymbolName: "note.text", accessibilityDescription: kind)
            thumb.contentTintColor = Neon.orange
        }
        let overflow = NSTextField(labelWithString: "•••")
        overflow.font = .systemFont(ofSize: 10, weight: .bold)
        overflow.textColor = Neon.dim
        let cardHeader = NSStackView(views: [pill(kind, color: color, filled: true), NSView(), overflow])
        cardHeader.orientation = .horizontal
        cardHeader.alignment = .centerY
        let name = NSTextField(labelWithString: (path as NSString).lastPathComponent)
        name.font = .systemFont(ofSize: 13, weight: .semibold)
        name.textColor = Neon.text
        name.lineBreakMode = .byTruncatingMiddle
        var time = "—"
        if let saved = entry.saved_at, saved.count >= 16 {
            time = String(saved.dropFirst(11).prefix(5))
        }
        let when = NSTextField(labelWithString: time)
        when.font = .systemFont(ofSize: 11)
        when.textColor = Neon.dim
        let why = NSTextField(wrappingLabelWithString: "why: " + (entry.why ?? entry.summary ?? "Captured for memory"))
        why.font = .systemFont(ofSize: 11)
        why.textColor = Neon.dim
        why.maximumNumberOfLines = 3
        let tagName = entry.linked_to?.isEmpty == false ? entry.linked_to! : kind
        let tagRow = NSStackView(views: [pill(tagName, color: color), NSView()])
        tagRow.orientation = .horizontal
        tagRow.alignment = .centerY
        let stack = NSStackView(views: [cardHeader, thumb, when, name, why, tagRow])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 8
        stack.edgeInsets = NSEdgeInsets(top: 11, left: 11, bottom: 12, right: 11)
        stack.heightAnchor.constraint(greaterThanOrEqualToConstant: 330).isActive = true
        cardHeader.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -22).isActive = true
        thumb.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -20).isActive = true
        name.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -20).isActive = true
        why.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -20).isActive = true
        tagRow.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -20).isActive = true
        Neon.capturedCard(stack, radius: 10)
        stack.identifier = NSUserInterfaceItemIdentifier(path)
        stack.addGestureRecognizer(NSClickGestureRecognizer(target: self,
                                                             action: #selector(captureCardClicked(_:))))
        return stack
    }

    private func timelineEvent(_ entry: FMEntry, color: NSColor) -> NSView {
        let icon = NSImageView()
        icon.image = NSImage(systemSymbolName: "camera.fill", accessibilityDescription: nil)
        icon.contentTintColor = .white
        icon.wantsLayer = true
        icon.layer?.backgroundColor = color.cgColor
        icon.layer?.cornerRadius = 18
        icon.translatesAutoresizingMaskIntoConstraints = false
        icon.widthAnchor.constraint(equalToConstant: 36).isActive = true
        icon.heightAnchor.constraint(equalToConstant: 36).isActive = true

        var time = "—"
        if let saved = entry.saved_at, saved.count >= 16 {
            time = String(saved.dropFirst(11).prefix(5))
        }
        let when = NSTextField(labelWithString: time)
        when.font = .systemFont(ofSize: 10)
        when.textColor = Neon.dim
        let name = NSTextField(labelWithString: (entry.file_path as NSString).lastPathComponent)
        name.font = .systemFont(ofSize: 11, weight: .semibold)
        name.textColor = Neon.text
        name.lineBreakMode = .byTruncatingTail
        let text = NSStackView(views: [when, name])
        text.orientation = .vertical
        text.alignment = .leading
        text.spacing = 2
        let row = NSStackView(views: [icon, text])
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 9
        row.widthAnchor.constraint(greaterThanOrEqualToConstant: 150).isActive = true
        return row
    }

    private func activityTimelineEvent(_ event: FMActivityTimelineEvent,
                                       color: NSColor) -> NSView {
        let symbols: [String: String] = [
            "app_activated": "macwindow", "input": "cursorarrow.click",
            "command_start": "terminal", "command_end": "checkmark.circle",
            "file_changed": "doc.badge.ellipsis", "volume_mounted": "externaldrive.badge.plus",
            "volume_unmounted": "externaldrive.badge.minus", "system_sleep": "moon.fill",
            "system_wake": "sun.max.fill", "session_inactive": "lock.fill",
            "session_active": "lock.open.fill", "screen_capture": "camera.fill",
            "collector_started": "record.circle",
            "session_start": "play.circle.fill", "session_end": "stop.circle.fill",
        ]
        let icon = NSImageView()
        icon.image = NSImage(systemSymbolName: symbols[event.type] ?? "circle.fill",
                             accessibilityDescription: event.label)
        icon.contentTintColor = .white
        icon.wantsLayer = true
        icon.layer?.backgroundColor = color.cgColor
        icon.layer?.cornerRadius = 18
        icon.translatesAutoresizingMaskIntoConstraints = false
        icon.widthAnchor.constraint(equalToConstant: 36).isActive = true
        icon.heightAnchor.constraint(equalToConstant: 36).isActive = true

        let time = event.occurred_at.count >= 16
            ? String(event.occurred_at.dropFirst(11).prefix(5)) : "—"
        let when = NSTextField(labelWithString: time + (event.inferred ? " · inferred" : ""))
        when.font = .systemFont(ofSize: 10)
        when.textColor = event.inferred ? Neon.orange : Neon.dim
        let label = NSTextField(labelWithString: event.label)
        label.font = .systemFont(ofSize: 11, weight: .semibold)
        label.textColor = Neon.text
        label.lineBreakMode = .byTruncatingTail
        let detail = NSTextField(labelWithString: event.detail)
        detail.font = .systemFont(ofSize: 9)
        detail.textColor = Neon.dim
        detail.lineBreakMode = .byTruncatingMiddle
        let text = NSStackView(views: [when, label, detail])
        text.orientation = .vertical
        text.alignment = .leading
        text.spacing = 1
        let row = NSStackView(views: [icon, text])
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 9
        row.widthAnchor.constraint(greaterThanOrEqualToConstant: 150).isActive = true
        if let path = event.path, FileManager.default.fileExists(atPath: path) {
            row.identifier = NSUserInterfaceItemIdentifier(path)
            row.addGestureRecognizer(NSClickGestureRecognizer(
                target: self, action: #selector(captureCardClicked(_:))
            ))
        }
        return row
    }

    private func dayChangedFileRow(_ file: FMDayChangedFile) -> NSView {
        let url = URL(fileURLWithPath: file.path)
        let icon = NSImageView()
        icon.image = NSWorkspace.shared.icon(forFile: file.path)
        icon.imageScaling = .scaleProportionallyUpOrDown
        icon.translatesAutoresizingMaskIntoConstraints = false
        icon.widthAnchor.constraint(equalToConstant: 26).isActive = true
        icon.heightAnchor.constraint(equalToConstant: 26).isActive = true
        let name = NSTextField(labelWithString: url.lastPathComponent)
        name.font = .systemFont(ofSize: 11, weight: .semibold); name.textColor = Neon.text
        name.lineBreakMode = .byTruncatingMiddle
        let location = NSTextField(labelWithString: file.path)
        location.font = .monospacedSystemFont(ofSize: 9, weight: .regular); location.textColor = Neon.dim
        location.lineBreakMode = .byTruncatingMiddle
        let words = NSStackView(views: [name, location]); words.orientation = .vertical; words.alignment = .leading; words.spacing = 1
        words.setContentHuggingPriority(.defaultLow, for: .horizontal)
        let projectName = file.project.map { URL(fileURLWithPath: $0).lastPathComponent } ?? "File activity"
        let project = NSTextField(labelWithString: projectName)
        project.font = .systemFont(ofSize: 9, weight: .medium); project.textColor = Neon.cyan
        let when = NSTextField(labelWithString: file.occurred_at.count >= 16 ? String(file.occurred_at.dropFirst(11).prefix(5)) : "")
        when.font = .monospacedDigitSystemFont(ofSize: 9, weight: .regular); when.textColor = Neon.dim
        let row = NSStackView(views: [icon, words, NSView(), project, when])
        row.orientation = .horizontal; row.alignment = .centerY; row.spacing = 9
        row.edgeInsets = NSEdgeInsets(top: 6, left: 8, bottom: 6, right: 8)
        if FileManager.default.fileExists(atPath: file.path) {
            row.identifier = NSUserInterfaceItemIdentifier(file.path)
            row.addGestureRecognizer(NSClickGestureRecognizer(target: self,
                                                               action: #selector(captureCardClicked(_:))))
        }
        return row
    }

    private func dayProjectChangeCard(_ change: FMDayProjectChange) -> NSView {
        let title = NSTextField(labelWithString: change.name)
        title.font = .systemFont(ofSize: 13, weight: .semibold); title.textColor = Neon.text
        let counts = NSTextField(labelWithString:
            "\(change.commits.count) commits · \(change.created) created · \(change.modified) modified · \(change.deleted) deleted")
        counts.font = .systemFont(ofSize: 9, weight: .medium); counts.textColor = Neon.orange
        let heading = NSStackView(views: [title, NSView(), counts]); heading.orientation = .horizontal; heading.alignment = .centerY
        let details = NSStackView(); details.orientation = .vertical; details.alignment = .leading; details.spacing = 3
        for commit in change.commits.prefix(3) {
            let line = NSTextField(labelWithString: "✓  \(commit.time)  \(commit.subject)")
            line.font = .systemFont(ofSize: 10); line.textColor = Neon.green; line.lineBreakMode = .byTruncatingTail
            details.addArrangedSubview(line)
        }
        for file in change.files.prefix(8) {
            let status = change.created > 0 ? "+" : "•"
            let line = NSTextField(labelWithString: "\(status)  \(file)")
            line.font = .monospacedSystemFont(ofSize: 9, weight: .regular); line.textColor = Neon.dim
            line.lineBreakMode = .byTruncatingMiddle
            if let repo = change.repo {
                let path = URL(fileURLWithPath: repo).appendingPathComponent(file).path
                if FileManager.default.fileExists(atPath: path) {
                    line.identifier = NSUserInterfaceItemIdentifier(path)
                    line.addGestureRecognizer(NSClickGestureRecognizer(target: self,
                                                                        action: #selector(captureCardClicked(_:))))
                }
            }
            details.addArrangedSubview(line)
        }
        let card = NSStackView(views: [heading, details])
        card.orientation = .vertical; card.alignment = .leading; card.spacing = 7
        card.edgeInsets = NSEdgeInsets(top: 10, left: 12, bottom: 10, right: 12)
        heading.widthAnchor.constraint(equalTo: card.widthAnchor, constant: -24).isActive = true
        Neon.card(card, radius: 9)
        return card
    }

    private func rebuildDayContent(iso: String, raw: String, digest: FMDayDigest?,
                                   preserveScroll: Bool = false) {
        currentDayDigest = digest
        let previousScroll = dayContentScroll.contentView.bounds.origin
        dayContentStack.arrangedSubviews.forEach { $0.removeFromSuperview() }
        let entries = digest?.entries ?? []

        let title = NSTextField(labelWithString: "Journal — \(longDate(iso))")
        title.font = .systemFont(ofSize: 24, weight: .bold)
        title.textColor = Neon.text
        let export = dayActionButton("Export", symbol: "square.and.arrow.down",
                                     action: #selector(exportSelectedDay))
        let share = dayActionButton("Share", symbol: "square.and.arrow.up",
                                    action: #selector(shareSelectedDay))
        let inspector = dayActionButton("", symbol: "info.circle",
                                        action: #selector(showActivityInspector))
        inspector.toolTip = "Activity & Privacy Inspector"
        let more = dayActionButton("", symbol: "ellipsis", action: #selector(showDayMenu(_:)))
        let titleRow = NSStackView(views: [title, NSView(), inspector, export, share, more])
        titleRow.orientation = .horizontal
        titleRow.alignment = .centerY
        titleRow.spacing = 10
        dayContentStack.addArrangedSubview(titleRow)
        titleRow.widthAnchor.constraint(equalTo: dayContentStack.widthAnchor, constant: -10).isActive = true

        let visualEntries = entries.filter {
            !$0.file_path.contains("/.file_memory/journal/")
        }
        let engagedTime = digest?.engaged_time ?? digest?.active_time ?? "—"
        let observedTime = digest?.observed_time
            ?? digest?.observed_seconds.map(compactDuration) ?? "—"
        let cards = NSStackView(views: [
            dayMetricCard(value: "\(digest?.items_captured ?? visualEntries.count)", caption: "Items Captured", color: Neon.cyan),
            dayMetricCard(value: engagedTime, caption: "Engaged", color: Neon.purple),
            dayMetricCard(value: observedTime, caption: "Observed", color: Neon.green,
                          tooltip: "Time backed by direct local activity evidence"),
            dayMetricCard(value: "\(digest?.projects_changed ?? 0)",
                          caption: "Projects Changed", color: Neon.orange),
            dayMetricCard(value: "\(digest?.conversations ?? 0)",
                          caption: "Conversations", color: Neon.red),
        ])
        cards.orientation = .horizontal
        cards.distribution = .fillEqually
        cards.spacing = 12
        dayContentStack.addArrangedSubview(cards)
        cards.widthAnchor.constraint(equalTo: dayContentStack.widthAnchor, constant: -10).isActive = true

        let summaryTitle = NSTextField(labelWithString: "✦  DAY SUMMARY")
        summaryTitle.font = .systemFont(ofSize: 11, weight: .semibold)
        summaryTitle.textColor = NSColor(srgbRed: 0.52, green: 0.72, blue: 1.0, alpha: 1)
        var refreshed = ""
        if let generated = digest?.generated_at, generated.count >= 16 {
            refreshed = String(generated.dropFirst(11).prefix(5))
        }
        let liveText = iso == loadedToday
            ? "● LIVE" + (refreshed.isEmpty ? "" : " · \(refreshed)") : "DAILY RECORD"
        let live = NSTextField(labelWithString: liveText)
        live.font = .systemFont(ofSize: 9, weight: .semibold)
        live.textColor = iso == loadedToday ? Neon.green : Neon.dim
        let summaryHeader = NSStackView(views: [summaryTitle, NSView(), live])
        summaryHeader.orientation = .horizontal
        summaryHeader.alignment = .centerY
        let narrativeText = digest?.narrative.isEmpty == false
            ? digest!.narrative : journalNarrative(raw, entries: visualEntries, iso: iso)
        let narrative = NSTextField(wrappingLabelWithString: narrativeText)
        narrative.font = .systemFont(ofSize: 13)
        narrative.textColor = Neon.text
        narrative.maximumNumberOfLines = 0
        let prose = NSStackView(views: [summaryHeader, narrative])
        prose.orientation = .vertical
        prose.alignment = .leading
        prose.spacing = 12
        coupleWidthToViewport(summaryHeader, prose)

        let topicTitle = NSTextField(labelWithString: "TOP TOPICS")
        topicTitle.font = .systemFont(ofSize: 10, weight: .semibold)
        topicTitle.textColor = Neon.dim
        let topics = NSStackView(views: [topicTitle])
        topics.orientation = .vertical
        topics.alignment = .leading
        topics.spacing = 7
        let colors = [Neon.cyan, Neon.purple, Neon.orange, Neon.green, Neon.red]
        let dayTopics = digest?.top_topics.isEmpty == false
            ? digest!.top_topics : topicNames(from: visualEntries)
        for (index, topic) in dayTopics.enumerated() {
            topics.addArrangedSubview(pill(topic, color: colors[index % colors.count]))
        }
        topics.edgeInsets = NSEdgeInsets(top: 14, left: 14, bottom: 14, right: 14)
        Neon.unframed(topics)
        let summaryRow = NSStackView(views: [prose, topics])
        summaryRow.orientation = .horizontal
        summaryRow.alignment = .top
        summaryRow.spacing = 22
        summaryRow.edgeInsets = NSEdgeInsets(top: 20, left: 20, bottom: 20, right: 18)
        prose.setContentHuggingPriority(.defaultLow, for: .horizontal)
        topics.widthAnchor.constraint(equalToConstant: 190).isActive = true
        Neon.unframed(summaryRow)
        dayContentStack.addArrangedSubview(summaryRow)
        summaryRow.widthAnchor.constraint(equalTo: dayContentStack.widthAnchor, constant: -10).isActive = true

        // Files and builds are day evidence in their own right. They must not
        // disappear merely because the user did not make a screenshot or a
        // manual capture while coding.
        let changedFiles = digest?.changed_files ?? []
        let projectChanges = digest?.project_changes ?? []
        var dayFilePaths = Set(changedFiles.map {
            URL(fileURLWithPath: $0.path).standardizedFileURL.path
        })
        for change in projectChanges {
            for file in change.files {
                let resolved: String
                if file.hasPrefix("/") {
                    resolved = file
                } else if let repo = change.repo, !repo.isEmpty {
                    resolved = URL(fileURLWithPath: repo)
                        .appendingPathComponent(file).path
                } else {
                    resolved = "\(change.name)/\(file)"
                }
                dayFilePaths.insert(URL(fileURLWithPath: resolved).standardizedFileURL.path)
            }
        }
        let fileNoun = dayFilePaths.count == 1 ? "FILE" : "FILES"
        let projectNoun = projectChanges.count == 1 ? "PROJECT" : "PROJECTS"
        let workTitle = NSTextField(labelWithString:
            "FILES & BUILDS (\(dayFilePaths.count) \(fileNoun) · \(projectChanges.count) \(projectNoun))")
        workTitle.font = .systemFont(ofSize: 11, weight: .semibold)
        workTitle.textColor = NSColor(srgbRed: 0.55, green: 0.75, blue: 1.0, alpha: 1)
        dayContentStack.addArrangedSubview(workTitle)
        let workStack = NSStackView()
        workStack.orientation = .vertical; workStack.alignment = .leading; workStack.spacing = 5
        for change in projectChanges.prefix(6) {
            let card = dayProjectChangeCard(change)
            workStack.addArrangedSubview(card)
            coupleWidthToViewport(card, workStack)
        }
        for file in changedFiles.prefix(16) {
            let row = dayChangedFileRow(file)
            workStack.addArrangedSubview(row)
            coupleWidthToViewport(row, workStack)
        }
        if changedFiles.isEmpty && projectChanges.isEmpty {
            let empty = NSTextField(wrappingLabelWithString:
                "No file-change or Git build evidence was recorded for this day.")
            empty.font = .systemFont(ofSize: 11); empty.textColor = Neon.dim
            workStack.addArrangedSubview(empty)
        }
        workStack.edgeInsets = NSEdgeInsets(top: 8, left: 8, bottom: 8, right: 8)
        Neon.card(workStack, radius: 10)
        dayContentStack.addArrangedSubview(workStack)
        workStack.widthAnchor.constraint(equalTo: dayContentStack.widthAnchor, constant: -10).isActive = true

        let capturedTitle = NSTextField(labelWithString: "CAPTURED ITEMS (\(visualEntries.count))")
        capturedTitle.font = .systemFont(ofSize: 11, weight: .semibold)
        capturedTitle.textColor = NSColor(srgbRed: 0.55, green: 0.75, blue: 1.0, alpha: 1)
        let viewAll = NSButton(title: "View All", target: self,
                               action: #selector(viewAllDayCaptures))
        viewAll.isBordered = false
        viewAll.font = .systemFont(ofSize: 11, weight: .medium)
        viewAll.contentTintColor = Neon.text
        viewAll.wantsLayer = true
        viewAll.layer?.backgroundColor = NSColor.clear.cgColor
        viewAll.layer?.borderColor = Neon.border.cgColor
        viewAll.layer?.borderWidth = 1
        viewAll.layer?.cornerRadius = 8
        viewAll.translatesAutoresizingMaskIntoConstraints = false
        viewAll.widthAnchor.constraint(equalToConstant: 72).isActive = true
        viewAll.heightAnchor.constraint(equalToConstant: 30).isActive = true
        let capturedHeader = NSStackView(views: [capturedTitle, NSView(), viewAll])
        capturedHeader.orientation = .horizontal
        capturedHeader.alignment = .centerY
        dayContentStack.addArrangedSubview(capturedHeader)
        capturedHeader.widthAnchor.constraint(equalTo: dayContentStack.widthAnchor,
                                               constant: -10).isActive = true

        if visualEntries.isEmpty {
            let empty = NSTextField(wrappingLabelWithString:
                "Nothing has been captured for this day yet. Add a note or capture a screenshot to begin the journal.")
            empty.textColor = Neon.dim
            empty.font = .systemFont(ofSize: 12)
            dayContentStack.addArrangedSubview(empty)
        } else {
            let captures = NSStackView()
            captures.orientation = .horizontal
            captures.alignment = .top
            captures.distribution = .fillEqually
            captures.spacing = 12
            for (index, entry) in visualEntries.prefix(4).enumerated() {
                captures.addArrangedSubview(dayCaptureCard(entry, color: colors[index % colors.count]))
            }
            dayContentStack.addArrangedSubview(captures)
            captures.widthAnchor.constraint(equalTo: dayContentStack.widthAnchor, constant: -10).isActive = true
        }

        let timelineTitle = NSTextField(labelWithString: "◉  ACTIVITY TIMELINE")
        timelineTitle.font = .systemFont(ofSize: 11, weight: .semibold)
        timelineTitle.textColor = NSColor(srgbRed: 0.55, green: 0.75, blue: 1.0, alpha: 1)
        dayContentStack.addArrangedSubview(timelineTitle)
        let timeline = NSStackView()
        timeline.orientation = .horizontal
        timeline.alignment = .centerY
        timeline.distribution = .fillEqually
        timeline.spacing = 12
        timeline.edgeInsets = NSEdgeInsets(top: 13, left: 16, bottom: 13, right: 16)
        if let events = digest?.activity_timeline, !events.isEmpty {
            for (index, event) in events.prefix(5).enumerated() {
                timeline.addArrangedSubview(activityTimelineEvent(
                    event, color: colors[index % colors.count]
                ))
            }
        } else {
            for (index, entry) in entries.prefix(5).reversed().enumerated() {
                timeline.addArrangedSubview(timelineEvent(entry, color: colors[index % colors.count]))
            }
        }
        Neon.unframed(timeline)
        dayContentStack.addArrangedSubview(timeline)
        timeline.widthAnchor.constraint(equalTo: dayContentStack.widthAnchor, constant: -10).isActive = true

        if iso == loadedToday && raw.isEmpty {
            dayContentStack.addArrangedSubview(writeTodayButton)
        }
        DispatchQueue.main.async { [weak self] in
            guard let self = self else { return }
            self.dayContentScroll.contentView.scroll(to: preserveScroll ? previousScroll : .zero)
            self.dayContentScroll.reflectScrolledClipView(self.dayContentScroll.contentView)
        }
    }

    private func loadDayContent(_ iso: String, preserveScroll: Bool = false) {
        selectedDayISO = iso
        let raw: String
        if let base = baseDir {
            raw = (try? String(contentsOf: base.appendingPathComponent("journal/\(iso).md"),
                               encoding: .utf8)) ?? ""
        } else {
            raw = ""
        }

        let todayFmt = DateFormatter()
        todayFmt.dateFormat = "yyyy-MM-dd"
        let todayISO = todayFmt.string(from: Date())

        // A mutation path (preserveScroll) must never trust the saved copy.
        if preserveScroll { DayDigestStore.shared.invalidate(iso) }

        // Past days are immutable: paint the saved digest and stop — no
        // backend respawn. Today paints the saved copy instantly too, then
        // refreshes quietly underneath.
        var showedSaved = false
        if !preserveScroll,
           let savedData = DayDigestStore.shared.data(for: iso),
           let saved = try? JSONDecoder().decode(FMDayDigest.self, from: savedData) {
            rebuildDayContent(iso: iso, raw: raw, digest: saved, preserveScroll: false)
            showedSaved = true
            if iso != todayISO {
                setStatus("Journal snapshot · \(longDate(iso))", busy: false)
                return
            }
            setStatus("refreshing today…", busy: true)
        } else {
            setStatus("loading \(longDate(iso))…", busy: true)
        }

        Backend.runData(["day-summary", "--date", iso, "--json"]) { [weak self] data, error in
            guard let self = self, self.selectedDayISO == iso else { return }
            let digest = data.flatMap { try? JSONDecoder().decode(FMDayDigest.self, from: $0) }
            if let data = data, digest != nil {
                DayDigestStore.shared.store(data, for: iso)
            }
            if digest == nil, showedSaved {
                // Keep the saved view rather than blanking on a backend hiccup.
                self.setStatus("Journal snapshot · saved copy (refresh failed)", busy: false)
                return
            }
            self.rebuildDayContent(iso: iso, raw: raw, digest: digest,
                                   preserveScroll: preserveScroll || showedSaved)
            self.setStatus(error == nil && digest != nil
                           ? "Journal snapshot · loaded \(longDate(iso))"
                           : "Journal loaded with limited metadata",
                           busy: false)
            // The native journal remains the presentation and compatibility
            // source. Portable Core contributes only its read-only evidence
            // receipt and filtered timeline; a missing Core never breaks Days.
            guard let digest = digest else { return }
            self.listCore.daySummary(date: iso) { [weak self] result in
                guard let self = self, self.selectedDayISO == iso,
                      case let .success(core) = result,
                      core.receipt.sourceRecordsModified == 0 else { return }
                let merged = self.mergingNativeDay(digest, with: core)
                self.rebuildDayContent(iso: iso, raw: raw, digest: merged,
                                       preserveScroll: true)
                self.setStatus("Journal snapshot · Core evidence verified · 0 source writes",
                               busy: false)
            }
        }
    }

    private func mergingNativeDay(_ native: FMDayDigest,
                                  with core: ListCoreDaySummary) -> FMDayDigest {
        let receipt = core.receipt
        let timeline = core.activityTimeline.enumerated().map { index, event in
            FMActivityTimelineEvent(
                id: Int(event.id.split(separator: "-").last ?? "") ?? index,
                type: event.eventType,
                occurred_at: event.occurredAt,
                label: event.label,
                detail: event.detail,
                app: event.app,
                path: event.location,
                project: event.project,
                inferred: event.inferred
            )
        }
        let engagedTime = compactDuration(receipt.engagedSeconds)
        let focusedTime = compactDuration(receipt.focusedSeconds)
        let runtimeTime = compactDuration(receipt.runtimeSeconds)
        let sessionTime = compactDuration(receipt.sessionSeconds)
        let observedTime = compactDuration(receipt.observedSeconds)
        let unknownTime = compactDuration(receipt.unknownSeconds)
        return FMDayDigest(
            date: native.date,
            generated_at: core.generatedAt,
            narrative: native.narrative,
            items_captured: native.items_captured,
            screenshots: native.screenshots,
            conversations: native.conversations,
            notes: native.notes,
            active_seconds: receipt.engagedSeconds,
            active_time: engagedTime,
            focus_level: receipt.collectorStatus == "healthy" ? "Live" : native.focus_level,
            engaged_seconds: receipt.engagedSeconds,
            engaged_time: engagedTime,
            focused_seconds: receipt.focusedSeconds,
            focused_time: focusedTime,
            runtime_seconds: receipt.runtimeSeconds,
            runtime_time: runtimeTime,
            session_seconds: receipt.sessionSeconds,
            session_time: sessionTime,
            observed_seconds: receipt.observedSeconds,
            observed_time: observedTime,
            unknown_seconds: receipt.unknownSeconds,
            unknown_time: unknownTime,
            coverage_percent: receipt.coveragePercent,
            tracking_since: receipt.trackingSince,
            last_observed_at: receipt.lastObservedAt,
            collector_status: receipt.collectorStatus,
            collector_message: receipt.collectorMessage,
            permissions: receipt.permissions,
            missing_permissions: receipt.missingPermissions,
            watch_roots: receipt.watchRoots,
            unavailable_roots: receipt.unavailableRoots,
            activity_event_count: receipt.eventsExamined,
            // "Observed" and "changed" are different claims. Keep the
            // native Git-backed change count until Core publishes an exact
            // projects-changed field with provenance.
            projects_changed: native.projects_changed,
            activity_timeline: timeline.isEmpty ? native.activity_timeline : timeline,
            changed_files: native.changed_files,
            project_changes: native.project_changes,
            work_session_seconds: native.work_session_seconds,
            work_session_time: native.work_session_time,
            work_session_started_at: native.work_session_started_at,
            top_topics: native.top_topics.isEmpty ? core.topTopics : native.top_topics,
            commits: native.commits,
            working_changes: native.working_changes,
            entries: native.entries
        )
    }

    @objc private func viewAllDayCaptures() {
        searchField.stringValue = ""
        activeScope = "Selected Day"
        refreshScopeChips()
        showMode(.files)
        runSearch()
    }

    @objc private func showActivityInspector() {
        guard let digest = currentDayDigest else {
            setStatus("activity evidence is still loading", busy: false)
            return
        }
        let coverage = digest.coverage_percent.map { String(format: "%.0f%%", $0) } ?? "—"
        let observed = digest.observed_time
            ?? digest.observed_seconds.map(compactDuration) ?? "—"
        let unknown = digest.unknown_time ?? "0m"
        let trackingSince = digest.tracking_since ?? "Not reported"
        let lastSeen = digest.last_observed_at ?? "Not reported"
        let missing = (digest.missing_permissions ?? []).map {
            $0.replacingOccurrences(of: "_", with: " ").capitalized
        }
        let unavailable = digest.unavailable_roots ?? []
        var lines = [
            "Status: \((digest.collector_status ?? "unobserved").capitalized)",
            "Observed: \(observed)",
            "Coverage: \(coverage)",
            "Unknown: \(unknown)",
            "Tracking since: \(trackingSince)",
            "Last evidence: \(lastSeen)",
            "Raw events: \(digest.activity_event_count ?? 0)",
        ]
        if !missing.isEmpty { lines.append("Permissions needed: " + missing.joined(separator: ", ")) }
        if !unavailable.isEmpty { lines.append("Unavailable roots: \(unavailable.count)") }
        if let message = digest.collector_message, !message.isEmpty {
            lines.append("\n" + message)
        }
        let alert = NSAlert()
        alert.messageText = "Activity & Privacy Inspector"
        alert.informativeText = lines.joined(separator: "\n")
        alert.alertStyle = missing.isEmpty && unavailable.isEmpty ? .informational : .warning
        alert.addButton(withTitle: "Activity & Privacy…")
        alert.addButton(withTitle: "Done")
        if alert.runModal() == .alertFirstButtonReturn {
            gAppDelegate?.showSettings()
        }
    }

    @objc private func exportSelectedDay() {
        guard let iso = selectedDayISO, let base = baseDir else { return }
        let source = base.appendingPathComponent("journal/\(iso).md")
        guard FileManager.default.fileExists(atPath: source.path) else {
            setStatus("write the journal before exporting", busy: false); return
        }
        let panel = NSSavePanel()
        panel.nameFieldStringValue = "List Journal — \(iso).md"
        guard panel.runModal() == .OK, let destination = panel.url else { return }
        do {
            try FileManager.default.copyItem(at: source, to: destination)
            setStatus("journal exported", busy: false)
        } catch {
            setStatus("export failed — \(error.localizedDescription)", busy: false)
        }
    }

    @objc private func shareSelectedDay(_ sender: NSButton) {
        guard let iso = selectedDayISO, let base = baseDir else { return }
        let url = base.appendingPathComponent("journal/\(iso).md")
        guard FileManager.default.fileExists(atPath: url.path) else {
            setStatus("write the journal before sharing", busy: false); return
        }
        NSSharingServicePicker(items: [url]).show(relativeTo: sender.bounds, of: sender,
                                                  preferredEdge: .minY)
    }

    @objc private func showDayMenu(_ sender: NSButton) {
        let menu = NSMenu()
        let write = NSMenuItem(title: "Rewrite journal", action: #selector(writeTodayJournal),
                               keyEquivalent: "")
        write.target = self
        menu.addItem(write)
        menu.popUp(positioning: nil, at: NSPoint(x: 0, y: sender.bounds.height), in: sender)
    }

    // Month calendar: weekday headers + day cells; today = filled blue
    // circle, days with captures = subtle blue tint. Click a day → journal.
    private func buildCalendar(days: [FMDay], today: String) -> NSView {
        let cal = Calendar.current
        let fmt = DateFormatter(); fmt.dateFormat = "yyyy-MM-dd"
        let todayDate = fmt.date(from: today) ?? Date()
        let now = cal.date(byAdding: .month, value: calendarMonthOffset, to: todayDate) ?? todayDate
        let comps = cal.dateComponents([.year, .month], from: now)
        let monthStart = cal.date(from: comps)!
        let monthName = DateFormatter(); monthName.dateFormat = "MMMM yyyy"
        let counts = Dictionary(uniqueKeysWithValues: days.map { ($0.date, $0.count) })

        let header = NSTextField(labelWithString: monthName.string(from: monthStart))
        header.font = .systemFont(ofSize: 14, weight: .semibold)
        header.textColor = Neon.text
        let previous = NSButton()
        previous.image = NSImage(systemSymbolName: "chevron.left", accessibilityDescription: "Previous month")
        previous.isBordered = false
        previous.contentTintColor = Neon.dim
        previous.target = self
        previous.action = #selector(previousCalendarMonth)
        let next = NSButton()
        next.image = NSImage(systemSymbolName: "chevron.right", accessibilityDescription: "Next month")
        next.isBordered = false
        next.contentTintColor = calendarMonthOffset < 0 ? Neon.dim : Neon.dim.withAlphaComponent(0.35)
        next.target = self
        next.action = #selector(nextCalendarMonth)
        next.isEnabled = calendarMonthOffset < 0
        let headerRow = NSStackView(views: [previous, header, NSView(), next])
        headerRow.orientation = .horizontal
        headerRow.alignment = .centerY
        headerRow.spacing = 7
        headerRow.widthAnchor.constraint(equalToConstant: 230).isActive = true

        func weekdayHeader(_ text: String) -> NSView {
            let l = NSTextField(labelWithString: text)
            l.font = .systemFont(ofSize: 10); l.textColor = Neon.dim; l.alignment = .center
            l.translatesAutoresizingMaskIntoConstraints = false
            l.widthAnchor.constraint(equalToConstant: 30).isActive = true
            return l
        }

        // Manual 7-column rows (reliable across macOS versions, unlike NSGridView).
        var cells: [NSView] = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].map(weekdayHeader)
        let firstWeekday = cal.component(.weekday, from: monthStart) - 1  // 0=Sun
        let visibleMonth = cal.component(.month, from: monthStart)
        // Always render a complete six-week calendar. The signed-off design
        // shows the neighboring month dates instead of empty holes, and every
        // displayed date remains a real, clickable day.
        for gridIndex in 0..<42 {
            let dayOffset = gridIndex - firstWeekday
            let d = cal.date(byAdding: .day, value: dayOffset, to: monthStart)!
            let iso = fmt.string(from: d)
            cells.append(calendarCell(dayNum: cal.component(.day, from: d), iso: iso,
                                      isToday: iso == today, isSelected: iso == selectedDayISO,
                                      isInMonth: cal.component(.month, from: d) == visibleMonth,
                                      count: counts[iso] ?? 0))
        }

        let rows = NSStackView()
        rows.orientation = .vertical
        rows.alignment = .leading
        rows.spacing = 5
        for weekStart in stride(from: 0, to: cells.count, by: 7) {
            let week = NSStackView(views: Array(cells[weekStart..<min(weekStart + 7, cells.count)]))
            week.orientation = .horizontal
            week.spacing = 4
            rows.addArrangedSubview(week)
        }
        let card = NSStackView(views: [headerRow, rows])
        card.orientation = .vertical
        card.alignment = .leading
        card.spacing = 10
        return card
    }

    @objc private func previousCalendarMonth() {
        calendarMonthOffset -= 1
        reloadDays(filter: "")
    }

    @objc private func nextCalendarMonth() {
        guard calendarMonthOffset < 0 else { return }
        calendarMonthOffset += 1
        reloadDays(filter: "")
    }

    private func calendarCell(dayNum: Int, iso: String, isToday: Bool,
                              isSelected: Bool, isInMonth: Bool, count: Int) -> NSView {
        let label = NSTextField(labelWithString: "\(dayNum)")
        label.font = .systemFont(ofSize: 12, weight: isSelected || isToday ? .bold : .regular)
        label.textColor = isSelected ? .white
            : (isToday ? Neon.cyan
               : (!isInMonth ? Neon.dim.withAlphaComponent(0.52)
                  : (count > 0 ? Neon.text : Neon.dim)))
        label.alignment = .center
        label.translatesAutoresizingMaskIntoConstraints = false
        let cell = NSView()
        cell.translatesAutoresizingMaskIntoConstraints = false
        cell.widthAnchor.constraint(equalToConstant: 28).isActive = true
        cell.heightAnchor.constraint(equalToConstant: 28).isActive = true
        cell.addSubview(label)
        NSLayoutConstraint.activate([
            label.centerXAnchor.constraint(equalTo: cell.centerXAnchor),
            label.centerYAnchor.constraint(equalTo: cell.centerYAnchor),
        ])
        if isSelected {
            cell.wantsLayer = true
            cell.layer?.backgroundColor = Neon.cyan.cgColor
            cell.layer?.cornerRadius = 14
        }
        let click = NSClickGestureRecognizer(target: self, action: #selector(calendarDayClicked(_:)))
        cell.addGestureRecognizer(click)
        cell.identifier = NSUserInterfaceItemIdentifier(iso)
        return cell
    }

    @objc private func calendarDayClicked(_ g: NSClickGestureRecognizer) {
        guard let iso = g.view?.identifier?.rawValue else { return }
        openDay(iso)
    }

    // Bordered day card: label + pretty date + count badge; Today = blue border.
    private func dayCard(_ day: FMDay, isSelected: Bool) -> NSView {
        let label = NSTextField(labelWithString: day.label)
        label.font = .systemFont(ofSize: 14, weight: .semibold)
        label.textColor = isSelected ? Neon.cyan : Neon.text
        let date = NSTextField(labelWithString: day.pretty)
        date.font = .systemFont(ofSize: 12)
        date.textColor = Neon.dim
        let left = NSStackView(views: [label, date])
        left.orientation = .vertical
        left.alignment = .leading
        left.spacing = 2
        let badge = NSTextField(labelWithString: "\(day.count) items")
        badge.font = .systemFont(ofSize: 11)
        badge.textColor = Neon.dim
        let row = NSStackView(views: [left, NSView(), badge])
        row.orientation = .horizontal
        row.alignment = .centerY
        row.edgeInsets = NSEdgeInsets(top: 12, left: 14, bottom: 12, right: 14)

        let card = NSView()
        row.translatesAutoresizingMaskIntoConstraints = false
        card.addSubview(row)
        NSLayoutConstraint.activate([
            row.topAnchor.constraint(equalTo: card.topAnchor),
            row.bottomAnchor.constraint(equalTo: card.bottomAnchor),
            row.leadingAnchor.constraint(equalTo: card.leadingAnchor),
            row.trailingAnchor.constraint(equalTo: card.trailingAnchor),
        ])
        card.wantsLayer = true
        card.layer?.backgroundColor = NSColor.clear.cgColor
        card.layer?.cornerRadius = 10
        card.layer?.borderWidth = isSelected ? 1 : 0
        card.layer?.borderColor = Neon.cyan.cgColor
        card.identifier = NSUserInterfaceItemIdentifier("day:\(day.date)")
        let click = NSClickGestureRecognizer(target: self, action: #selector(dayCardClicked(_:)))
        card.addGestureRecognizer(click)
        return card
    }

    @objc private func dayCardClicked(_ g: NSClickGestureRecognizer) {
        guard let id = g.view?.identifier?.rawValue else { return }
        openDay(String(id.dropFirst("day:".count)))
    }

    private func journalFiles() -> [URL] {
        guard let base = baseDir else { return [] }
        let dir = base.appendingPathComponent("journal")
        let urls = (try? FileManager.default.contentsOfDirectory(
            at: dir, includingPropertiesForKeys: nil)) ?? []
        return urls.filter { $0.pathExtension == "md" }
            .sorted { $0.lastPathComponent > $1.lastPathComponent }
    }

    private func reloadDays(filter: String) {
        daysReloadGeneration += 1
        let generation = daysReloadGeneration

        // Paint the saved day list immediately — the rail we showed last
        // time is still correct for every past day, so never blank it or
        // block on the backend just to draw what we already know.
        var paintedSaved = false
        if !loadedDays.isEmpty {
            renderDays(days: loadedDays, today: loadedToday, filter: filter,
                       loadContent: true)
            paintedSaved = true
        } else if let saved = DayDigestStore.shared.indexData(),
                  let decoded = try? JSONDecoder().decode(FMDays.self, from: saved) {
            loadedDays = decoded.days
            loadedToday = decoded.today
            renderDays(days: decoded.days, today: decoded.today, filter: filter,
                       loadContent: true)
            paintedSaved = true
        }

        Backend.runData(["days"]) { [weak self] data, _ in
            guard let self = self, generation == self.daysReloadGeneration else { return }
            guard let data = data,
                  let decoded = try? JSONDecoder().decode(FMDays.self, from: data) else {
                // Backend hiccup: keep the saved rail on screen; only show
                // the empty state when there is truly nothing to show.
                if !paintedSaved {
                    self.renderDays(days: [], today: "", filter: filter, loadContent: true)
                }
                return
            }
            let changed = DayDigestStore.shared.storeIndex(data)
            if paintedSaved && !changed { return }
            self.loadedDays = decoded.days
            self.loadedToday = decoded.today
            // The saved paint already kicked off content loading; a fresh
            // repaint only needs to reload content if nothing painted yet.
            self.renderDays(days: decoded.days, today: decoded.today, filter: filter,
                            loadContent: !paintedSaved)
        }
    }

    private func renderDays(days: [FMDay], today: String, filter: String,
                            loadContent: Bool) {
        daysListStack.arrangedSubviews.forEach { $0.removeFromSuperview() }
        let needle = filter.lowercased()
        if selectedDayISO == nil {
            selectedDayISO = days.first(where: { $0.date == today })?.date ?? days.first?.date
        }

            self.writeTodayButton.isHidden = days.contains { $0.date == today && $0.has_journal }

            // Calendar month grid.
            self.daysListStack.addArrangedSubview(self.buildCalendar(days: days, today: today))

            let header = NSTextField(labelWithString: "SELECT DAY")
            header.font = .boldSystemFont(ofSize: 10)
            header.textColor = Neon.dim
            self.daysListStack.setCustomSpacing(14, after: self.daysListStack.arrangedSubviews.last!)
            self.daysListStack.addArrangedSubview(header)

            var shown = 0
            for day in days {
                if !needle.isEmpty && !day.date.contains(needle)
                    && !day.label.lowercased().contains(needle) { continue }
                shown += 1
                let card = self.dayCard(day, isSelected: day.date == self.selectedDayISO)
                card.translatesAutoresizingMaskIntoConstraints = false
                self.daysListStack.addArrangedSubview(card)
                card.leadingAnchor.constraint(equalTo: self.daysListStack.leadingAnchor).isActive = true
                card.trailingAnchor.constraint(equalTo: self.daysListStack.trailingAnchor,
                                               constant: -6).isActive = true
            }

            if !days.isEmpty {
                let more = NSButton(title: "View More Days ⌄", target: self,
                                    action: #selector(self.writeTodayJournal))
                more.bezelStyle = .rounded
                more.contentTintColor = self.mode == .days ? Neon.dim : Neon.dim
                more.isEnabled = false
                more.translatesAutoresizingMaskIntoConstraints = false
                self.daysListStack.setCustomSpacing(8, after: self.daysListStack.arrangedSubviews.last!)
                self.daysListStack.addArrangedSubview(more)
                more.leadingAnchor.constraint(equalTo: self.daysListStack.leadingAnchor).isActive = true
                more.trailingAnchor.constraint(equalTo: self.daysListStack.trailingAnchor,
                                               constant: -6).isActive = true
            }

            if days.isEmpty {
                self.dayContentStack.arrangedSubviews.forEach { $0.removeFromSuperview() }
                let empty = NSTextField(wrappingLabelWithString:
                    "No activity yet. Capture a screenshot or add a note and List will start building your daily journal.")
                empty.font = .systemFont(ofSize: 14)
                empty.textColor = Neon.dim
                self.dayContentStack.addArrangedSubview(empty)
                self.setStatus("no journal yet", busy: false)
            } else if loadContent, self.mode == .days, let selected = self.selectedDayISO {
                self.loadDayContent(selected)
            }
    }

    private func showJournal(url: URL) {
        loadDayContent(url.deletingPathExtension().lastPathComponent)
    }

    private func renderJournal(_ raw: String) -> NSAttributedString {
        let out = NSMutableAttributedString()
        for line in raw.components(separatedBy: "\n") {
            if line.hasPrefix("![capture](") && line.hasSuffix(")") {
                let path = String(line.dropFirst("![capture](".count).dropLast(1))
                if let img = NSImage(contentsOfFile: path) {
                    let attachment = NSTextAttachment()
                    attachment.image = img
                    let maxW: CGFloat = 460
                    let ratio = min(1, maxW / max(img.size.width, 1))
                    attachment.bounds = CGRect(x: 0, y: 0, width: img.size.width * ratio,
                                               height: img.size.height * ratio)
                    out.append(NSAttributedString(attachment: attachment))
                    out.append(attr("\n", Neon.text))
                }
                continue
            }
            var color = Neon.text
            var size: CGFloat = 13
            var bold = false
            var text = line
            if line.hasPrefix("# ") {
                color = Neon.cyan; size = 17; bold = true; text = String(line.dropFirst(2))
            } else if line.hasPrefix("## ") {
                color = Neon.pink; size = 15; bold = true; text = String(line.dropFirst(3))
            } else if line.hasPrefix("### ") {
                color = Neon.purple; size = 13; bold = true; text = String(line.dropFirst(4))
            } else if line.hasPrefix("**") {
                color = Neon.cyan
            }
            out.append(attr(text + "\n", color, size: size, bold: bold))
        }
        return out
    }

    @objc private func writeTodayJournal() {
        setStatus("writing today's journal…", busy: true)
        writeTodayButton.isEnabled = false
        Backend.runData(["journal"]) { [weak self] _, error in
            guard let self = self else { return }
            self.writeTodayButton.isEnabled = true
            self.setStatus(error == nil ? "journal written" : "journal failed", busy: false)
            self.reloadDays(filter: "")
        }
    }

    // MARK: chat mode (grounded + permission-mode actions)

    private func buildChatView() {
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

    private func reloadSessions(day: String? = nil) {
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

    // MARK: gear menu

    @objc private func showGearMenu() {
        let menu = NSMenu()
        let settings = NSMenuItem(title: "Settings…", action: #selector(openSettings), keyEquivalent: ",")
        settings.target = self
        menu.addItem(settings)
        menu.addItem(NSMenuItem.separator())
        for (title, selector) in [
            ("Run Doctor", #selector(runDoctor)),
            ("Reveal Memory Folder", #selector(revealBaseDir)),
            ("Privacy Statement", #selector(openPrivacy)),
        ] {
            let item = NSMenuItem(title: title, action: selector, keyEquivalent: "")
            item.target = self
            menu.addItem(item)
        }
        menu.addItem(NSMenuItem.separator())
        menu.addItem(withTitle: "Quit List",
                     action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        menu.popUp(positioning: nil, at: NSPoint(x: 0, y: gearButton.bounds.height), in: gearButton)
    }

    @objc private func openSettings() { gAppDelegate?.showSettings() }

    @objc private func runDoctor() {
        setStatus("running doctor…", busy: true)
        Backend.runData(["doctor"]) { [weak self] data, error in
            self?.setStatus("doctor finished", busy: false)
            let alert = NSAlert()
            alert.messageText = "List system doctor"
            alert.informativeText = data.flatMap { String(data: $0, encoding: .utf8) }
                ?? error ?? "no output"
            alert.runModal()
        }
    }

    @objc private func revealBaseDir() {
        guard let base = baseDir else { return }
        NSWorkspace.shared.activateFileViewerSelecting([base])
    }

    @objc private func openPrivacy() {
        NSWorkspace.shared.open(Backend.projectDir.appendingPathComponent("docs/PRIVACY.md"))
    }

    // MARK: keyboard

    override func viewDidAppear() {
        super.viewDidAppear()
        // Opening List performs one status read. Journal capture and generation
        // are manual-only through Fetch Journal; there is no background poll.
        refreshLiveStatusCard()
        billingTimer?.invalidate()
        billingTimer = Timer.scheduledTimer(withTimeInterval: 1, repeats: true) {
            [weak self] _ in
            guard let self, self.mode == .billing else { return }
            self.updateBillingLabels()
        }
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            guard let self = self else { return event }
            if event.modifierFlags.contains(.command) {
                if let number = Int(event.charactersIgnoringModifiers ?? ""),
                   (1...7).contains(number) {
                    self.showMode(Mode(rawValue: number - 1) ?? .home)
                    return nil
                }
                if event.charactersIgnoringModifiers == "," {
                    gAppDelegate?.showSettings()
                    return nil
                }
                // ⌘K — jump to universal search from anywhere.
                if event.charactersIgnoringModifiers?.lowercased() == "k" {
                    self.view.window?.makeFirstResponder(self.searchField)
                    return nil
                }
            }
            if event.keyCode == 53 {
                gAppDelegate?.closeMain()
                return nil
            }
            if event.keyCode == 126, self.mode == .chat,
               self.composer.stringValue.isEmpty, !self.lastComposerText.isEmpty,
               self.view.window?.firstResponder === self.composer.currentEditor() {
                self.composer.stringValue = self.lastComposerText
                return nil
            }
            return event
        }
    }

    override func viewDidDisappear() {
        super.viewDidDisappear()
        billingTimer?.invalidate()
        billingTimer = nil
        NSWorkspace.shared.notificationCenter.removeObserver(self)
        if let monitor = keyMonitor { NSEvent.removeMonitor(monitor); keyMonitor = nil }
    }

    func controlTextDidChange(_ obj: Notification) {}

    func controlTextDidEndEditing(_ obj: Notification) {}
}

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

// MARK: - App delegate

final class AppDelegate: NSObject, NSApplicationDelegate {
    private var statusItem: NSStatusItem!
    private var window: NSWindow?
    // Retained manually: the window no longer owns the controller via
    // contentViewController (see showMainWindow for why).
    private var mainViewController: MainViewController?
    private var settingsWindow: NSWindow?
    private var embeddedCollector: Process?
    private var isTerminating = false
    private var recoveryTimer: Timer?
    private var recoveryCheckpointRunning = false
    private var videoArchiveTimer: Timer?
    private var videoArchiveProcessing = false

    func applicationDidFinishLaunching(_ notification: Notification) {
        gAppDelegate = self
        NSApp.setActivationPolicy(.accessory)
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        if let button = statusItem.button {
            let iconURL = Backend.projectDir.appendingPathComponent("bar/assets/menubar-icon.png")
            if let icon = NSImage(contentsOf: iconURL) {
                icon.size = NSSize(width: 20, height: 20)
                icon.isTemplate = false
                button.image = icon
            } else {
                button.image = NSImage(
                    systemSymbolName: "doc.text.magnifyingglass",
                    accessibilityDescription: "List"
                )
            }
            button.action = #selector(toggleWindow)
            button.target = self
        }
        armEmbeddedCollector()
        armAutomaticRecovery()
        armAutomaticVideoArchive()
        // A direct launch is an explicit request to see List; open the
        // journal immediately. The menu-bar button still hides/reopens it.
        // Retain the delegate through the deferred first presentation. A weak
        // launch block can be dropped by optimized accessory builds before it
        // ever creates the window, leaving only a seemingly dead menu item.
        DispatchQueue.main.async { self.showMainWindow() }
    }

    /// Prefer the supported bundled LaunchAgent. Ad-hoc development builds
    /// can be denied registration by macOS, so LIST also keeps the exact same
    /// signed helper alive as a child while the menu-bar app is running. This
    /// makes tracking self-starting without changing any source repository.
    private func armEmbeddedCollector() {
        if #available(macOS 13.0, *) {
            let service = SMAppService.agent(plistName: "com.list.activity-collector.plist")
            if service.status != .enabled {
                do { try service.register() }
                catch { NSLog("LIST collector service registration: \(error)") }
            }
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 1.5) { [weak self] in
            self?.ensureEmbeddedCollectorRunning()
        }
    }

    private func ensureEmbeddedCollectorRunning() {
        guard !isTerminating else { return }
        let bundleID = "com.list.memory.activitycollector"
        if !NSRunningApplication.runningApplications(withBundleIdentifier: bundleID).isEmpty {
            return
        }
        if embeddedCollector?.isRunning == true { return }
        let executable = Bundle.main.bundleURL
            .appendingPathComponent("Contents/Library/LoginItems/ListActivityCollector.app")
            .appendingPathComponent("Contents/MacOS/ListActivityCollector")
        guard FileManager.default.isExecutableFile(atPath: executable.path) else {
            NSLog("LIST collector executable is missing: \(executable.path)")
            return
        }
        let process = Process()
        process.executableURL = executable
        var environment = ProcessInfo.processInfo.environment
        if environment["FILE_MEMORY_BASE_DIR"] == nil {
            environment["FILE_MEMORY_BASE_DIR"] = NSString(string: "~/.file_memory")
                .expandingTildeInPath
        }
        process.environment = environment
        process.standardOutput = FileHandle.nullDevice
        process.standardError = FileHandle.nullDevice
        process.terminationHandler = { [weak self, weak process] _ in
            DispatchQueue.main.async {
                guard let self else { return }
                if self.embeddedCollector === process { self.embeddedCollector = nil }
                guard !self.isTerminating else { return }
                DispatchQueue.main.asyncAfter(deadline: .now() + 15) { [weak self] in
                    self?.ensureEmbeddedCollectorRunning()
                }
            }
        }
        do {
            try process.run()
            embeddedCollector = process
        } catch {
            NSLog("LIST collector direct start: \(error)")
        }
    }

    private func armAutomaticRecovery() {
        recoveryTimer?.invalidate()
        recoveryTimer = Timer.scheduledTimer(withTimeInterval: 300, repeats: true) {
            [weak self] _ in self?.runAutomaticRecoveryCheckpoint()
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 8) { [weak self] in
            self?.runAutomaticRecoveryCheckpoint()
        }
    }

    private func runAutomaticRecoveryCheckpoint() {
        guard !isTerminating, !recoveryCheckpointRunning else { return }
        recoveryCheckpointRunning = true
        Backend.runData(["recovery", "automatic", "--supervisor", "app_timer", "--json"]) { [weak self] _, error in
            guard let self else { return }
            self.recoveryCheckpointRunning = false
            if let error { NSLog("LIST automatic recovery: \(error)") }
        }
    }

    /// Analyze at most one finalized TinkyStream archive at a time. Running
    /// under List's native app identity lets macOS apply the user's removable-
    /// volume permission to the responsible application instead of denying a
    /// bare /usr/bin/python3 LaunchAgent. The Python layer also holds a
    /// process-wide nonblocking lock, so a manual Videos-pane run cannot race.
    private func armAutomaticVideoArchive() {
        videoArchiveTimer?.invalidate()
        videoArchiveTimer = Timer.scheduledTimer(withTimeInterval: 60, repeats: true) {
            [weak self] _ in self?.runAutomaticVideoArchive()
        }
        DispatchQueue.main.asyncAfter(deadline: .now() + 12) { [weak self] in
            self?.runAutomaticVideoArchive()
        }
    }

    private func runAutomaticVideoArchive() {
        guard !isTerminating, !videoArchiveProcessing else { return }
        videoArchiveProcessing = true
        Backend.runData(["videos", "run", "--limit", "1", "--supervisor", "app_timer", "--json"]) {
            [weak self] _, error in
            guard let self else { return }
            self.videoArchiveProcessing = false
            if let error { NSLog("LIST automatic video archive: \(error)") }
        }
    }

    func applicationWillTerminate(_ notification: Notification) {
        isTerminating = true
        recoveryTimer?.invalidate()
        recoveryTimer = nil
        videoArchiveTimer?.invalidate()
        videoArchiveTimer = nil
        if embeddedCollector?.isRunning == true { embeddedCollector?.terminate() }
        embeddedCollector = nil
    }

    @objc func toggleWindow() {
        if let existing = window, existing.isVisible {
            existing.orderOut(nil)
            return
        }
        showMainWindow()
    }

    func applicationShouldHandleReopen(_ sender: NSApplication, hasVisibleWindows flag: Bool) -> Bool {
        showMainWindow()
        return true
    }

    private func showMainWindow() {
        // Virtual test displays and disconnected monitors can remain in
        // NSScreen.screens briefly after a session ends. Always ground a
        // direct LIST launch on the user's real main display (origin 0,0),
        // rather than whichever transient screen AppKit currently calls main.
        let launchScreen = NSScreen.screens.first {
            abs($0.frame.origin.x) < 1 && abs($0.frame.origin.y) < 1
        } ?? NSScreen.main
        if window == nil {
            // Deliberately NOT NSWindow(contentViewController:). That path
            // makes AppKit derive the window's min/max/ideal size from the
            // content's Auto Layout fitting size and re-derive it on every
            // layout pass — the window then snaps to content and refuses
            // user resizing ("won't condense", auto-grows past the screen).
            // A plain frame-driven contentView leaves the window fully
            // user-resizable; the content follows via its own constraints.
            let vc = MainViewController()
            let w = NSWindow(contentRect: NSRect(x: 0, y: 0, width: 1400, height: 820),
                             styleMask: [.titled, .closable, .miniaturizable,
                                         .resizable, .fullSizeContentView],
                             backing: .buffered, defer: false)
            vc.view.autoresizingMask = [.width, .height]
            w.contentView = vc.view
            mainViewController = vc
            w.title = "List"
            w.styleMask = [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView]
            w.titleVisibility = .hidden
            w.titlebarAppearsTransparent = true
            w.isMovableByWindowBackground = true
            w.backgroundColor = Neon.bg
            w.isReleasedWhenClosed = false
            w.appearance = NSAppearance(named: .darkAqua)
            w.minSize = NSSize(width: 1050, height: 620)
            // Explicit content min/max stop AppKit from deriving window
            // resize limits from the content's fitting size. Without these,
            // wide day content (screenshots, long rows) silently raises the
            // window's minimum until it can't condense — or even auto-grows
            // it past the screen edge.
            w.contentMinSize = NSSize(width: 1050, height: 600)
            w.contentMaxSize = NSSize(width: CGFloat.greatestFiniteMagnitude,
                                      height: CGFloat.greatestFiniteMagnitude)
            w.collectionBehavior = [.moveToActiveSpace, .fullScreenPrimary]

            // Start the redesigned shell at a useful dashboard size, while
            // still respecting smaller displays and remembering later moves.
            let frameName = "ListJournalFirstShellWindowV1"
            let restored = w.setFrameUsingName(frameName)
            if !restored {
                let visible = launchScreen?.visibleFrame
                    ?? NSRect(x: 0, y: 0, width: 1440, height: 900)
                w.setContentSize(NSSize(width: min(1400, visible.width - 40),
                                        height: min(820, visible.height - 40)))
                var frame = w.frame
                frame.origin = NSPoint(
                    x: visible.midX - frame.width / 2,
                    y: visible.midY - frame.height / 2
                )
                w.setFrame(frame, display: false)
            } else if let screen = launchScreen {
                // A remembered frame may belong to a disconnected monitor.
                // Constrain it to the current display so LIST never appears
                // to launch invisibly on another Space or stale screen.
                w.setFrame(w.constrainFrameRect(w.frame, to: screen), display: false)
            }
            w.setFrameAutosaveName(frameName)
            window = w
        }
        window!.orderFrontRegardless()
        window!.makeKeyAndOrderFront(nil)
        if #available(macOS 14, *) {
            NSRunningApplication.current.activate(options: [.activateAllWindows])
        } else {
            NSRunningApplication.current.activate(options: [.activateAllWindows,
                                                             .activateIgnoringOtherApps])
        }
    }

    func showSettings() {
        if settingsWindow == nil {
            let w = NSWindow(contentViewController: SettingsViewController())
            w.title = "List Settings"
            w.styleMask = [.titled, .closable]
            w.isReleasedWhenClosed = false
            settingsWindow = w
        }
        settingsWindow!.center()
        NSApp.activate(ignoringOtherApps: true)
        settingsWindow!.makeKeyAndOrderFront(nil)
    }

    func closeMain() { window?.orderOut(nil) }
}

@main
struct ListApplicationMain {
    static func main() {
        let app = NSApplication.shared
        let delegate = AppDelegate()
        app.delegate = delegate
        // NSApplication does not retain its delegate. Keep it alive across the
        // event loop even when an optimized build ends the local's lifetime early.
        withExtendedLifetime(delegate) { app.run() }
    }
}
