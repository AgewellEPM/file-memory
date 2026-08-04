// FileMemoryBar v3 — native window front-end for file_memory.
// Home (dashboard) · Files (Finder-grade toolbar) · Days (capsule reader
// with inline images) · Chat (grounded, source rail, permission-mode
// actions). Design: docs/UX_BAR_PLAN.md. Thin UI over the CLI's --json.

import AppKit
import Foundation

weak var gAppDelegate: AppDelegate?

// MARK: - Palette — refined dark (KIST-style: deep navy, flat bordered
// cards, subtle blue accent, NO glow). The glow was the "neon knockoff"
// cheapness; it's gone.

enum Neon {
    static let bg = NSColor(srgbRed: 0.039, green: 0.055, blue: 0.090, alpha: 1)    // #0a0e17 deep navy
    static let panel = NSColor(srgbRed: 0.078, green: 0.102, blue: 0.157, alpha: 1) // #141a28 card
    static let border = NSColor(srgbRed: 0.140, green: 0.176, blue: 0.267, alpha: 1) // #242d44
    static let cyan = NSColor(srgbRed: 0.231, green: 0.510, blue: 0.965, alpha: 1)  // #3b82f6 accent blue
    static let pink = NSColor(srgbRed: 0.659, green: 0.333, blue: 0.969, alpha: 1)  // #a855f7 (soft purple accent)
    static let purple = NSColor(srgbRed: 0.659, green: 0.333, blue: 0.969, alpha: 1)
    static let green = NSColor(srgbRed: 0.133, green: 0.773, blue: 0.369, alpha: 1)  // #22c55e
    static let orange = NSColor(srgbRed: 0.961, green: 0.620, blue: 0.043, alpha: 1) // #f59e0b
    static let red = NSColor(srgbRed: 0.937, green: 0.267, blue: 0.267, alpha: 1)    // #ef4444
    static let text = NSColor(srgbRed: 0.910, green: 0.918, blue: 0.941, alpha: 1)   // #e8eaf0
    static let dim = NSColor(srgbRed: 0.545, green: 0.576, blue: 0.655, alpha: 1)    // #8b93a7

    // Glow is intentionally a no-op now — flat, refined, no neon bloom.
    static func glow(_ view: NSView, _ color: NSColor, radius: CGFloat = 8, opacity: Float = 0.8) {}

    // Card styling: the KIST look — subtle panel fill + thin border.
    static func card(_ view: NSView, radius: CGFloat = 10) {
        view.wantsLayer = true
        view.layer?.backgroundColor = panel.cgColor
        view.layer?.cornerRadius = radius
        view.layer?.borderWidth = 1
        view.layer?.borderColor = border.cgColor
    }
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

struct FMInfo: Decodable { let version: String; let base_dir: String }

struct FMDay: Decodable {
    let date: String
    let weekday: String
    let label: String
    let pretty: String
    let count: Int
    let has_journal: Bool
}
struct FMDays: Decodable { let days: [FMDay]; let today: String }

struct FMViewRelation: Decodable {
    let relation: String
    let from: String?
    let to: String?
}

struct FMViewResponse: Decodable {
    let file_path: String
    let entries: [FMEntry]
    let relations: [FMViewRelation]
}

struct FMPlan: Decodable {
    let total: Int
    let categories: [String: Int]
    let creates_folders: [String]
    let truncated: Int
}

struct FMTopic: Decodable { let label: String; let temperature: Double? }
struct FMProject: Decodable { let name: String; let count: Int }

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
    let storage_bytes: Int
    let base_dir: String
    let topics: [FMTopic]
    let projects: [FMProject]
    let active_projects: [FMProject]?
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

enum Backend {
    static var projectDir: URL {
        URL(fileURLWithPath: Bundle.main.bundlePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
    }

    static func runData(_ args: [String], completion: @escaping (Data?, String?) -> Void) {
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
            let data = out.fileHandleForReading.readDataToEndOfFile()
            let errData = err.fileHandleForReading.readDataToEndOfFile()
            process.waitUntilExit()
            DispatchQueue.main.async {
                let errText = process.terminationStatus == 0 ? nil
                    : (String(data: errData, encoding: .utf8) ?? "backend error")
                completion(data.isEmpty ? nil : data, errText)
            }
        }
    }

    static func decode<T: Decodable>(_ args: [String], _ type: T.Type,
                                     completion: @escaping (T?, String?) -> Void) {
        runData(args) { data, err in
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

final class MainViewController: NSViewController, NSSearchFieldDelegate,
                               NSTableViewDataSource, NSTableViewDelegate {
    enum Mode: Int { case home = 0, files = 1, days = 2, chat = 3, graph = 4 }
    enum Grouping: String { case none = "None", project = "Project", kind = "Kind", date = "Date" }

    private var mode: Mode = .home
    private var baseDir: URL?

    // Finder-anatomy shell
    private let sidebarStack = NSStackView()
    private var modeButtons: [Mode: NSButton] = [:]
    private let titleLabel = NSTextField(labelWithString: "Home")
    private let backButton = NSButton()
    private let forwardButton = NSButton()
    private var history: [String] = []      // "mode:N" or "detail:<path>"
    private var historyIndex = -1
    private var navigating = false
    private var scopeButtons: [NSButton] = []
    private var activeScope = "All Memory"
    private var scopeRow = NSStackView()
    private let searchField = NSSearchField()
    private let gearButton = NSButton()
    private let statusLabel = NSTextField(labelWithString: "")
    private let spinner = NSProgressIndicator()
    private let contentContainer = NSView()

    // Home
    private var homeView = NSView()
    private let homeStack = NSStackView()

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
    private var filesData: [FileRow] = []
    private var lastResponse: FMResponse?
    private var selectedPath: String?
    private var selectedEntry: FMEntry?
    private var grouping: Grouping = .none
    private var compactRows = false
    private var toolbarButtons: [NSButton] = []

    // Persistent calendar sidebar (always visible, slides in/out)
    private let daysListStack = NSStackView()   // holds calendar + day cards
    private var calendarSidebar = NSView()
    private var calendarWidth: NSLayoutConstraint!
    private var calendarVisible = true
    private let calendarToggle = NSButton()

    // Days (journal reader content)
    private var daysView = NSView()
    private var journalText = NSTextView()
    private let writeTodayButton = NSButton()

    // Graph
    private var graphWrapper = NSView()
    private let graphCanvas = GraphCanvas()
    private let graphLegend = NSTextField(labelWithString: "")

    // Detail
    private var detailView = NSView()
    private var detailText = NSTextView()
    private var detailPath: String?
    private var detailReturnMode: Mode = .files

    // Chat
    private var chatView = NSView()
    private var transcript = NSTextView()
    private let composer = NSTextField()
    private let sendButton = NSButton()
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
        searchField.placeholderString = "Search files, days, topics…  ⌘K"
        searchField.delegate = self
        searchField.target = self
        searchField.action = #selector(searchSubmitted)
        searchField.translatesAutoresizingMaskIntoConstraints = false
        searchField.widthAnchor.constraint(equalToConstant: 210).isActive = true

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

        let toolbar = buildToolbar()
        scopeRow = buildScopeRow()

        let mainColumn = NSStackView(views: [toolbar, scopeRow, contentContainer, statusRow])
        mainColumn.orientation = .vertical
        mainColumn.alignment = .leading
        mainColumn.spacing = 8
        mainColumn.edgeInsets = NSEdgeInsets(top: 30, left: 14, bottom: 10, right: 16)
        for sub in [toolbar, scopeRow, contentContainer, statusRow] {
            sub.widthAnchor.constraint(equalTo: mainColumn.widthAnchor, constant: -26).isActive = true
        }
        contentContainer.heightAnchor.constraint(equalToConstant: 540).isActive = true

        let sidebar = buildSidebar()
        let calendar = buildCalendarSidebar()

        let split = NSStackView(views: [sidebar, calendar, mainColumn])
        split.orientation = .horizontal
        split.alignment = .top
        split.spacing = 0
        split.translatesAutoresizingMaskIntoConstraints = false
        mainColumn.setContentHuggingPriority(.defaultLow, for: .horizontal)

        let container = NSView()
        container.addSubview(split)
        NSLayoutConstraint.activate([
            split.topAnchor.constraint(equalTo: container.topAnchor),
            split.bottomAnchor.constraint(equalTo: container.bottomAnchor),
            split.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            split.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            container.widthAnchor.constraint(equalToConstant: 1180),
            sidebar.heightAnchor.constraint(equalTo: split.heightAnchor),
            calendar.heightAnchor.constraint(equalTo: split.heightAnchor),
        ])

        // Only the main column carries the black stage; the sidebar's
        // vibrant material frosts against the desktop for the native look.
        mainColumn.wantsLayer = true
        mainColumn.layer?.backgroundColor = Neon.bg.cgColor
        Neon.glow(searchField, Neon.cyan, radius: 7, opacity: 0.35)

        view = container

        showMode(.home)
        Backend.decode(["info"], FMInfo.self) { [weak self] info, _ in
            guard let self = self else { return }
            if let info = info {
                self.baseDir = URL(fileURLWithPath: info.base_dir)
                self.setStatus("memory v\(info.version) ready")
            } else {
                self.setStatus("backend unavailable — run doctor from ⚙")
            }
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
                      bold: Bool = false) -> NSAttributedString {
        NSAttributedString(string: text, attributes: [
            .foregroundColor: color,
            .font: bold ? NSFont.boldSystemFont(ofSize: size) : NSFont.systemFont(ofSize: size),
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
        button.bezelStyle = .inline
        button.alignment = .left
        button.contentTintColor = Neon.text
        if let symbol = symbol {
            button.image = NSImage(systemSymbolName: symbol, accessibilityDescription: title)
            button.imagePosition = .imageLeading
        }
        button.identifier = NSUserInterfaceItemIdentifier(id)
        return button
    }

    private func buildSidebar() -> NSView {
        sidebarStack.orientation = .vertical
        sidebarStack.alignment = .leading
        sidebarStack.spacing = 3
        sidebarStack.edgeInsets = NSEdgeInsets(top: 30, left: 14, bottom: 14, right: 12)
        sidebarStack.translatesAutoresizingMaskIntoConstraints = false

        let scroll = NSScrollView()
        scroll.hasVerticalScroller = true
        scroll.drawsBackground = false
        scroll.documentView = sidebarStack
        scroll.translatesAutoresizingMaskIntoConstraints = false
        sidebarStack.widthAnchor.constraint(equalTo: scroll.widthAnchor).isActive = true

        // KIST sidebar: a solid dark panel (not vibrant frost), 230pt.
        let container = NSView()
        container.wantsLayer = true
        container.layer?.backgroundColor = Neon.bg.blended(withFraction: 0.5, of: .black)?.cgColor
        container.translatesAutoresizingMaskIntoConstraints = false
        container.addSubview(scroll)
        NSLayoutConstraint.activate([
            scroll.topAnchor.constraint(equalTo: container.topAnchor),
            scroll.bottomAnchor.constraint(equalTo: container.bottomAnchor),
            scroll.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            scroll.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            container.widthAnchor.constraint(equalToConstant: 230),
        ])
        rebuildSidebar(stats: nil)
        return container
    }

    private func fullWidth(_ view: NSView) {
        view.translatesAutoresizingMaskIntoConstraints = false
        sidebarStack.addArrangedSubview(view)
        view.leadingAnchor.constraint(equalTo: sidebarStack.leadingAnchor).isActive = true
        view.trailingAnchor.constraint(equalTo: sidebarStack.trailingAnchor,
                                       constant: -6).isActive = true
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
        sidebarStack.arrangedSubviews.forEach { $0.removeFromSuperview() }
        modeButtons.removeAll()

        // Brand lockup: icon + wordmark.
        let logo = NSImageView()
        let iconURL = Backend.projectDir.appendingPathComponent("bar/assets/menubar-icon.png")
        logo.image = NSImage(contentsOf: iconURL)
        logo.translatesAutoresizingMaskIntoConstraints = false
        logo.widthAnchor.constraint(equalToConstant: 22).isActive = true
        logo.heightAnchor.constraint(equalToConstant: 22).isActive = true
        let word = NSTextField(labelWithString: "file_memory")
        word.font = .systemFont(ofSize: 16, weight: .bold)
        word.textColor = Neon.text
        let brand = NSStackView(views: [logo, word])
        brand.orientation = .horizontal
        brand.spacing = 8
        sidebarStack.addArrangedSubview(brand)
        sidebarStack.setCustomSpacing(18, after: brand)

        // Overview (Home)
        fullWidth(navItem("Overview", symbol: "house", target: .home))
        sidebarStack.setCustomSpacing(14, after: sidebarStack.arrangedSubviews.last!)

        // MEMORY section — KIST order.
        sidebarStack.addArrangedSubview(sidebarHeader("MEMORY"))
        fullWidth(navItem("Logs", symbol: "calendar", target: .days))
        fullWidth(navItem("Chat", symbol: "bubble.left.and.bubble.right", target: .chat))
        fullWidth(navItem("Files", symbol: "doc.text", target: .files))
        fullWidth(navItem("Graph", symbol: "point.3.connected.trianglepath.dotted", target: .graph))

        // ACTIVE PROJECTS — REAL git repos with recent commits (what you're
        // actually building), not the capture tool's internal buckets.
        let dotColors: [NSColor] = [Neon.orange, Neon.green, Neon.cyan, Neon.purple, Neon.red]
        let projects = stats?.active_projects ?? []
        if !projects.isEmpty {
            sidebarStack.setCustomSpacing(16, after: sidebarStack.arrangedSubviews.last!)
            sidebarStack.addArrangedSubview(sidebarHeader("ACTIVE PROJECTS"))
            for (index, project) in projects.prefix(6).enumerated() {
                fullWidth(projectRow(project.name, count: project.count,
                                     color: dotColors[index % dotColors.count]))
            }
        }

        // QUICK ACTIONS — bordered pill buttons.
        sidebarStack.setCustomSpacing(16, after: sidebarStack.arrangedSubviews.last!)
        sidebarStack.addArrangedSubview(sidebarHeader("QUICK ACTIONS"))
        fullWidth(quickAction("Capture Screenshot", symbol: "camera", shortcut: "⌘S",
                              action: #selector(quickCapture)))
        fullWidth(quickAction("New Note", symbol: "square.and.pencil", shortcut: "⌘N",
                              action: #selector(quickNote)))
        fullWidth(quickAction("Ask", symbol: "sparkle.magnifyingglass", shortcut: "⌘J",
                              action: #selector(quickAsk)))

        // SYSTEM STATUS card.
        sidebarStack.setCustomSpacing(16, after: sidebarStack.arrangedSubviews.last!)
        fullWidth(statusCard(stats))

        highlightSidebar()
    }

    private func projectRow(_ name: String, count: Int, color: NSColor) -> NSView {
        let dot = NSTextField(labelWithString: "●")
        dot.textColor = color
        dot.font = .systemFont(ofSize: 11)
        let label = NSTextField(labelWithString: name)
        label.font = .systemFont(ofSize: 13, weight: .medium)
        label.textColor = Neon.text
        label.lineBreakMode = .byTruncatingTail
        let count = NSTextField(labelWithString: "\(count)")
        count.font = .systemFont(ofSize: 11)
        count.textColor = Neon.dim
        let row = NSStackView(views: [dot, label, NSView(), count])
        row.orientation = .horizontal
        row.spacing = 9
        row.edgeInsets = NSEdgeInsets(top: 5, left: 4, bottom: 5, right: 2)
        let click = NSClickGestureRecognizer(target: self, action: #selector(projectClicked(_:)))
        row.addGestureRecognizer(click)
        row.identifier = NSUserInterfaceItemIdentifier("query:\(name)")
        return row
    }

    @objc private func projectClicked(_ g: NSClickGestureRecognizer) {
        guard let id = g.view?.identifier?.rawValue else { return }
        searchField.stringValue = String(id.dropFirst("query:".count))
        showMode(.files); runSearch()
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
        row.edgeInsets = NSEdgeInsets(top: 8, left: 10, bottom: 8, right: 10)
        Neon.card(row, radius: 8)
        let click = NSClickGestureRecognizer(target: self, action: action)
        row.addGestureRecognizer(click)
        return row
    }

    private func statusRow(_ label: String, _ value: String) -> NSView {
        let l = NSTextField(labelWithString: label)
        l.font = .systemFont(ofSize: 12)
        l.textColor = Neon.dim
        let v = NSTextField(labelWithString: value)
        v.font = .systemFont(ofSize: 12, weight: .semibold)
        v.textColor = Neon.text
        let row = NSStackView(views: [l, NSView(), v])
        row.orientation = .horizontal
        return row
    }

    private func statusCard(_ stats: FMStats?) -> NSView {
        let header = NSTextField(labelWithString: "SYSTEM STATUS")
        header.font = .boldSystemFont(ofSize: 10)
        header.textColor = Neon.dim
        let dismiss = NSTextField(labelWithString: "✕")
        dismiss.font = .systemFont(ofSize: 11)
        dismiss.textColor = Neon.dim
        let headerRow = NSStackView(views: [header, NSView(), dismiss])
        headerRow.orientation = .horizontal
        let active = NSTextField(labelWithString: "● Active")
        active.font = .systemFont(ofSize: 13, weight: .semibold)
        active.textColor = Neon.green
        let sub = NSTextField(labelWithString: "Local-first · all systems go")
        sub.font = .systemFont(ofSize: 11)
        sub.textColor = Neon.dim

        let stack = NSStackView(views: [headerRow, active, sub])
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 3
        stack.setCustomSpacing(9, after: sub)
        headerRow.translatesAutoresizingMaskIntoConstraints = false

        if let stats = stats {
            stack.addArrangedSubview(divider())
            stack.addArrangedSubview(statusRow("Memory Items", "\(stats.entries)"))
            stack.addArrangedSubview(statusRow("Files Tracked", "\(stats.files_tracked)"))
            stack.addArrangedSubview(statusRow("Graph Nodes", "\(stats.nodes)"))
            stack.addArrangedSubview(statusRow("Today Captured", "\(stats.today_captures)"))
            stack.addArrangedSubview(divider())
            let mb = Double(stats.storage_bytes) / 1_000_000.0
            stack.addArrangedSubview(statusRow("Storage", String(format: "%.0f MB used", mb)))
            // Storage progress bar (fraction of ~500MB soft budget, capped).
            let fraction = min(1.0, mb / 500.0)
            stack.addArrangedSubview(progressBar(fraction))
        }
        let card = NSView()
        stack.translatesAutoresizingMaskIntoConstraints = false
        card.addSubview(stack)
        NSLayoutConstraint.activate([
            stack.topAnchor.constraint(equalTo: card.topAnchor, constant: 12),
            stack.bottomAnchor.constraint(equalTo: card.bottomAnchor, constant: -12),
            stack.leadingAnchor.constraint(equalTo: card.leadingAnchor, constant: 12),
            stack.trailingAnchor.constraint(equalTo: card.trailingAnchor, constant: -12),
        ])
        Neon.card(card, radius: 10)
        return card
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

    private func progressBar(_ fraction: CGFloat) -> NSView {
        let track = NSView()
        track.wantsLayer = true
        track.layer?.backgroundColor = Neon.border.cgColor
        track.layer?.cornerRadius = 3
        track.translatesAutoresizingMaskIntoConstraints = false
        track.heightAnchor.constraint(equalToConstant: 6).isActive = true
        track.widthAnchor.constraint(equalToConstant: 182).isActive = true

        let fill = NSView()
        fill.wantsLayer = true
        fill.layer?.backgroundColor = Neon.cyan.cgColor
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
        let alert = NSAlert()
        alert.messageText = "New Note"
        alert.informativeText = "Saved to your memory and searchable."
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 320, height: 60))
        field.placeholderString = "what's on your mind…"
        alert.accessoryView = field
        alert.addButton(withTitle: "Save")
        alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        let text = field.stringValue.trimmingCharacters(in: .whitespaces)
        guard !text.isEmpty else { return }
        setStatus("saving note…", busy: true)
        Backend.runData(["chat", "--json", "Remember this note: \(text)"]) { [weak self] _, _ in
            self?.setStatus("note saved to memory", busy: false)
        }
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
                // Filled blue gradient pill (KIST's selected state).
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

        // Calendar slide-in/out toggle.
        calendarToggle.image = NSImage(systemSymbolName: "calendar", accessibilityDescription: "Calendar")
        calendarToggle.bezelStyle = .texturedRounded
        calendarToggle.target = self
        calendarToggle.action = #selector(toggleCalendar)
        calendarToggle.contentTintColor = Neon.cyan

        // Toolbar is just: calendar-toggle · back/forward · title · search · gear.
        toolbarButtons = []
        let row = NSStackView(views: [calendarToggle, backButton, forwardButton, titleLabel, NSView(),
                                      searchField, gearButton])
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
        for scope in ["All Memory", "Today", "This Week", "Images"] {
            let chip = NSButton(title: scope, target: self, action: #selector(scopePicked(_:)))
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
        homeStack.widthAnchor.constraint(equalTo: scroll.widthAnchor).isActive = true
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
        Neon.card(stack, radius: 12)   // flat subtle card, KIST style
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

    // A KIST-style captured-item card: thumbnail + name + why + category tag.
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
        if ["png","jpg","jpeg","gif","heic","webp","tiff","bmp"].contains(ext),
           FileManager.default.fileExists(atPath: entry.file_path),
           let img = NSImage(contentsOfFile: entry.file_path) {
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
        Neon.card(card, radius: 10)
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

            // KIST stat-card row (flat cards, colored numbers).
            let activeSecs = stats.today_active_seconds ?? 0
            let activeLabel = activeSecs > 0
                ? "\(activeSecs / 3600)h \(String(format: "%02dm", (activeSecs % 3600) / 60))" : "—"
            let cards = NSStackView(views: [
                self.statCard(number: "\(stats.today_captures)", caption: "ITEMS CAPTURED", color: Neon.cyan),
                self.statCard(number: activeLabel, caption: "ACTIVE TIME", color: Neon.orange),
                self.statCard(number: "\(stats.today_learned)", caption: "LEARNED", color: Neon.purple),
                self.statCard(number: "\(stats.nodes)", caption: "GRAPH NODES", color: Neon.green),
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
                    self.homeStack.addArrangedSubview(self.captureCard(entry))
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
        for (title, sel) in [
            ("Show Details", #selector(ctxDetails)),
            ("Open", #selector(ctxOpen)),
            ("Reveal in Finder", #selector(ctxReveal)),
            ("Edit Tags…", #selector(ctxEditTags)),
            ("Share…", #selector(ctxShare)),
            ("Copy Path", #selector(ctxCopyPath)),
        ] {
            let item = NSMenuItem(title: title, action: sel, keyEquivalent: "")
            item.target = self
            menu.addItem(item)
            if title == "Reveal in Finder" || title == "Share…" { menu.addItem(.separator()) }
        }
        filesTable.menu = menu

        let scroll = NSScrollView()
        scroll.hasVerticalScroller = true
        scroll.drawsBackground = false
        scroll.documentView = filesTable
        scroll.translatesAutoresizingMaskIntoConstraints = false
        filesView = scroll
        pinToContainer(scroll)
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
        if item.exists, imageExts.contains(ext), let img = NSImage(contentsOfFile: item.path) {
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
    @objc private func ctxDetails() { if let (p, _) = contextPath() { showDetail(p) } }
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
        var args = ["search", query, "--json", "--limit", "40"]
        let dayFormatter = DateFormatter()
        dayFormatter.dateFormat = "yyyy-MM-dd"
        if activeScope == "Today" {
            args += ["--since", dayFormatter.string(from: Date())]
        } else if activeScope == "This Week" {
            let monday = Calendar.current.date(
                from: Calendar.current.dateComponents([.yearForWeekOfYear, .weekOfYear], from: Date())
            ) ?? Date()
            args += ["--since", dayFormatter.string(from: monday)]
        }
        setStatus(query.isEmpty ? "loading…" : "searching…", busy: true)
        Backend.decode(args, FMResponse.self) { [weak self] response, error in
            guard let self = self else { return }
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
            self.renderFiles(response: filtered, error: error)
        }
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
                  ? "nothing found — try Chat: “banking screenshots last week”"
                  : "\(total) result(s) · click selects · double-click for details", busy: false)
    }

    // MARK: graph mode

    private func buildGraphView() {
        graphCanvas.translatesAutoresizingMaskIntoConstraints = false
        graphCanvas.onNodeSelected = { [weak self] node in
            guard let self = self else { return }
            if let path = node.filePath, !path.isEmpty {
                self.showDetail(path)
            } else {
                self.searchField.stringValue = node.label
                self.showMode(.files)
                self.runSearch()
            }
        }
        graphLegend.font = .systemFont(ofSize: 10)
        graphLegend.textColor = Neon.dim
        graphLegend.stringValue =
            "● files (cyan)   ● claims/memories (pink)   ● contexts/topics (purple) — " +
            "size+glow = warmth · click a node"
        let column = NSStackView(views: [graphLegend, graphCanvas])
        column.orientation = .vertical
        column.alignment = .leading
        column.spacing = 6
        graphCanvas.widthAnchor.constraint(equalTo: column.widthAnchor).isActive = true
        graphLegend.widthAnchor.constraint(equalTo: column.widthAnchor).isActive = true
        graphWrapper = column
        pinToContainer(column)
    }

    private func loadGraph() {
        setStatus("mapping the memory graph…", busy: true)
        Backend.decode(["graph", "--json"], FMGraph.self) { [weak self] graph, error in
            guard let self = self else { return }
            guard let graph = graph else {
                self.setStatus("graph failed — \(error?.prefix(60) ?? "")", busy: false)
                return
            }
            self.graphCanvas.setGraph(graph)
            self.setStatus("graph · \(graph.nodes.count) nodes · \(graph.edges.count) relations · click to drill in", busy: false)
        }
    }

    // MARK: mode switching

    func showMode(_ newMode: Mode) {
        mode = newMode
        pushState("mode:\(newMode.rawValue)")
        highlightSidebar()
        scopeRow.isHidden = newMode != .files
        titleLabel.stringValue = ["Home", "Searching \u{201C}Memory\u{201D}", "Logs", "Chat", "Memory Graph"][newMode.rawValue]
        for sub in contentContainer.subviews { sub.isHidden = true }
        switch newMode {
        case .home:
            homeView.isHidden = false
            searchField.placeholderString = "Search files…"
            loadDashboard()
        case .files:
            filesView.isHidden = false
            searchField.placeholderString = "Search files…"
            if lastResponse == nil { runSearch() }
            view.window?.makeFirstResponder(searchField)
        case .days:
            daysView.isHidden = false
            searchField.placeholderString = "Filter days…"
            // Calendar is the sticky sidebar; content is the journal reader.
            // Default to today's journal unless a specific day is being shown.
            if let base = baseDir {
                let today = ISO8601DateFormatter.string(from: Date(), timeZone: .current,
                    formatOptions: [.withFullDate, .withDashSeparatorInDate])
                showJournal(url: base.appendingPathComponent("journal/\(today).md"))
            }
        case .chat:
            chatView.isHidden = false
            searchField.placeholderString = "Search files…  (chat lives below)"
            reloadSessions()
            view.window?.makeFirstResponder(composer)
        case .graph:
            graphWrapper.isHidden = false
            searchField.placeholderString = "Search files…"
            loadGraph()
        }
    }

    @objc private func searchSubmitted() {
        switch mode {
        case .days: reloadDays(filter: searchField.stringValue)   // filters the sticky calendar
        case .chat, .home, .graph: showMode(.files); runSearch()
        case .files: runSearch()
        }
    }

    // Open a specific day's journal in the content (from the sticky calendar),
    // switching to Logs mode if needed.
    private func openDay(_ iso: String) {
        guard let base = baseDir else { return }
        if mode != .days {
            mode = .days
            highlightSidebar()
            scopeRow.isHidden = true
            titleLabel.stringValue = "Logs"
            for sub in contentContainer.subviews { sub.isHidden = true }
            daysView.isHidden = false
        }
        showJournal(url: base.appendingPathComponent("journal/\(iso).md"))
    }

    private func setStatus(_ text: String, busy: Bool = false) {
        statusLabel.stringValue = text
        if busy { spinner.startAnimation(nil) } else { spinner.stopAnimation(nil) }
    }

    // MARK: detail drill-down

    func showDetail(_ path: String) {
        if detailPath == nil { detailReturnMode = mode }
        detailPath = path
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

    private func buildDetailView() {
        let back = NSButton(title: "← Back", target: self, action: #selector(detailBack))
        back.bezelStyle = .rounded
        back.contentTintColor = Neon.cyan
        let open = NSButton(title: "Open", target: self, action: #selector(detailOpen))
        open.bezelStyle = .rounded
        open.bezelColor = Neon.pink
        let reveal = NSButton(title: "Reveal in Finder", target: self, action: #selector(detailReveal))
        reveal.bezelStyle = .rounded
        reveal.contentTintColor = Neon.purple
        let buttonRow = NSStackView(views: [back, NSView(), open, reveal])
        buttonRow.orientation = .horizontal
        buttonRow.spacing = 8

        let scroll = NSTextView.scrollableTextView()
        detailText = scroll.documentView as! NSTextView
        detailText.isEditable = false
        detailText.textContainerInset = NSSize(width: 10, height: 10)
        detailText.backgroundColor = Neon.panel
        detailText.textColor = Neon.text

        let column = NSStackView(views: [buttonRow, scroll])
        column.orientation = .vertical
        column.alignment = .leading
        column.spacing = 8
        buttonRow.widthAnchor.constraint(equalTo: column.widthAnchor).isActive = true
        scroll.widthAnchor.constraint(equalTo: column.widthAnchor).isActive = true
        detailView = column
        pinToContainer(column)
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
        } else {
            out.append(attr("Indexed only — not yet remembered.\n\n", Neon.dim))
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

    @objc private func detailBack() { detailPath = nil; showMode(detailReturnMode) }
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
        daysListStack.edgeInsets = NSEdgeInsets(top: 30, left: 14, bottom: 10, right: 12)
        daysListStack.translatesAutoresizingMaskIntoConstraints = false
        let listScroll = NSScrollView()
        listScroll.hasVerticalScroller = true
        listScroll.drawsBackground = false
        listScroll.documentView = daysListStack
        listScroll.translatesAutoresizingMaskIntoConstraints = false
        daysListStack.widthAnchor.constraint(equalTo: listScroll.widthAnchor).isActive = true

        let column = NSView()
        column.wantsLayer = true
        column.layer?.backgroundColor = Neon.bg.blended(withFraction: 0.35, of: .black)?.cgColor
        column.translatesAutoresizingMaskIntoConstraints = false
        column.addSubview(listScroll)
        NSLayoutConstraint.activate([
            listScroll.topAnchor.constraint(equalTo: column.topAnchor),
            listScroll.bottomAnchor.constraint(equalTo: column.bottomAnchor),
            listScroll.leadingAnchor.constraint(equalTo: column.leadingAnchor),
            listScroll.trailingAnchor.constraint(equalTo: column.trailingAnchor),
        ])
        calendarWidth = column.widthAnchor.constraint(equalToConstant: 260)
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
            calendarWidth.animator().constant = calendarVisible ? 260 : 0
        }
        calendarToggle.contentTintColor = calendarVisible ? Neon.cyan : Neon.dim
    }

    private func buildDaysView() {
        // Logs content is now just the journal reader (the calendar lives in
        // the sticky sidebar). 'Write today' button on top.
        let readerScroll = NSTextView.scrollableTextView()
        journalText = readerScroll.documentView as! NSTextView
        journalText.isEditable = false
        journalText.textContainerInset = NSSize(width: 16, height: 16)
        journalText.backgroundColor = Neon.panel
        journalText.textColor = Neon.text
        let readerCard = NSView()
        readerScroll.translatesAutoresizingMaskIntoConstraints = false
        readerCard.addSubview(readerScroll)
        NSLayoutConstraint.activate([
            readerScroll.topAnchor.constraint(equalTo: readerCard.topAnchor),
            readerScroll.bottomAnchor.constraint(equalTo: readerCard.bottomAnchor),
            readerScroll.leadingAnchor.constraint(equalTo: readerCard.leadingAnchor),
            readerScroll.trailingAnchor.constraint(equalTo: readerCard.trailingAnchor),
        ])

        writeTodayButton.title = "Write today's journal now"
        writeTodayButton.bezelStyle = .rounded
        writeTodayButton.contentTintColor = Neon.cyan
        writeTodayButton.target = self
        writeTodayButton.action = #selector(writeTodayJournal)

        let column = NSStackView(views: [writeTodayButton, readerCard])
        column.orientation = .vertical
        column.alignment = .leading
        column.spacing = 8
        readerCard.widthAnchor.constraint(equalTo: column.widthAnchor).isActive = true
        daysView = column
        pinToContainer(column)
    }

    // Month calendar: weekday headers + day cells; today = filled blue
    // circle, days with captures = subtle blue tint. Click a day → journal.
    private func buildCalendar(days: [FMDay], today: String) -> NSView {
        let cal = Calendar.current
        let fmt = DateFormatter(); fmt.dateFormat = "yyyy-MM-dd"
        let now = fmt.date(from: today) ?? Date()
        let comps = cal.dateComponents([.year, .month], from: now)
        let monthStart = cal.date(from: comps)!
        let monthName = DateFormatter(); monthName.dateFormat = "MMMM yyyy"
        let counts = Dictionary(uniqueKeysWithValues: days.map { ($0.date, $0.count) })

        let header = NSTextField(labelWithString: monthName.string(from: monthStart))
        header.font = .systemFont(ofSize: 14, weight: .semibold)
        header.textColor = Neon.text

        func blank() -> NSView {
            let v = NSView()
            v.translatesAutoresizingMaskIntoConstraints = false
            v.widthAnchor.constraint(equalToConstant: 30).isActive = true
            v.heightAnchor.constraint(equalToConstant: 28).isActive = true
            return v
        }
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
        let daysInMonth = cal.range(of: .day, in: .month, for: monthStart)!.count
        for _ in 0..<firstWeekday { cells.append(blank()) }
        for dayNum in 1...daysInMonth {
            let d = cal.date(byAdding: .day, value: dayNum - 1, to: monthStart)!
            let iso = fmt.string(from: d)
            cells.append(calendarCell(dayNum: dayNum, iso: iso,
                                      isToday: iso == today, count: counts[iso] ?? 0))
        }
        while cells.count % 7 != 0 { cells.append(blank()) }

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
        let card = NSStackView(views: [header, rows])
        card.orientation = .vertical
        card.alignment = .leading
        card.spacing = 10
        return card
    }

    private func calendarCell(dayNum: Int, iso: String, isToday: Bool, count: Int) -> NSView {
        let label = NSTextField(labelWithString: "\(dayNum)")
        label.font = .systemFont(ofSize: 12, weight: isToday ? .bold : .regular)
        label.textColor = isToday ? .white : (count > 0 ? Neon.cyan : Neon.text)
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
        if isToday {
            cell.wantsLayer = true
            cell.layer?.backgroundColor = Neon.cyan.cgColor
            cell.layer?.cornerRadius = 14
        } else if count > 0 {
            cell.wantsLayer = true
            cell.layer?.backgroundColor = Neon.cyan.withAlphaComponent(0.14).cgColor
            cell.layer?.cornerRadius = 14
        }
        if count > 0 || isToday {
            let click = NSClickGestureRecognizer(target: self, action: #selector(calendarDayClicked(_:)))
            cell.addGestureRecognizer(click)
            cell.identifier = NSUserInterfaceItemIdentifier(iso)
        }
        return cell
    }

    @objc private func calendarDayClicked(_ g: NSClickGestureRecognizer) {
        guard let iso = g.view?.identifier?.rawValue else { return }
        openDay(iso)
    }

    // Bordered day card: label + pretty date + count badge; Today = blue border.
    private func dayCard(_ day: FMDay, isToday: Bool) -> NSView {
        let label = NSTextField(labelWithString: day.label)
        label.font = .systemFont(ofSize: 14, weight: .semibold)
        label.textColor = Neon.text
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
        card.layer?.backgroundColor = Neon.panel.cgColor
        card.layer?.cornerRadius = 10
        card.layer?.borderWidth = 1
        card.layer?.borderColor = isToday ? Neon.cyan.cgColor : Neon.border.cgColor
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
        Backend.decode(["days"], FMDays.self) { [weak self] data, _ in
            guard let self = self else { return }
            self.daysListStack.arrangedSubviews.forEach { $0.removeFromSuperview() }
            let days = data?.days ?? []
            let today = data?.today ?? ""
            let needle = filter.lowercased()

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
                let card = self.dayCard(day, isToday: day.date == today)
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
                self.journalText.string = "No days with activity yet.\n\nThe journal writes " +
                    "itself every evening — or write today's now with the button above."
                self.setStatus("no journal yet", busy: false)
            } else {
                let todayURL = self.baseDir?.appendingPathComponent("journal/\(today).md")
                if let url = todayURL, FileManager.default.fileExists(atPath: url.path) {
                    self.showJournal(url: url)
                } else if let first = days.first(where: { $0.has_journal }),
                          let base = self.baseDir {
                    self.showJournal(url: base.appendingPathComponent("journal/\(first.date).md"))
                }
                self.setStatus("\(shown) day(s) with activity", busy: false)
            }
        }
    }

    private func showJournal(url: URL) {
        let raw = (try? String(contentsOf: url, encoding: .utf8))
            ?? "Could not read \(url.lastPathComponent)"
        journalText.textStorage?.setAttributedString(renderJournal(raw))
        journalText.scrollToBeginningOfDocument(nil)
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
        transcript.backgroundColor = Neon.panel
        transcript.textColor = Neon.text
        transcript.font = .systemFont(ofSize: 13)
        transcriptScroll.translatesAutoresizingMaskIntoConstraints = false
        transcriptScroll.heightAnchor.constraint(equalToConstant: 360).isActive = true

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

        let composerRow = NSStackView(views: [composer, sendButton])
        composerRow.orientation = .horizontal
        composerRow.spacing = 6

        let column = NSStackView(views: [sessionPopup, transcriptScroll, approveRow, composerRow])
        column.orientation = .vertical
        column.alignment = .leading
        column.spacing = 6
        for sub in [transcriptScroll, approveRow, composerRow] as [NSView] {
            sub.widthAnchor.constraint(equalTo: column.widthAnchor).isActive = true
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
        railStack.widthAnchor.constraint(equalTo: railScroll.widthAnchor).isActive = true

        let rail = NSStackView(views: [railHeader, railScroll])
        rail.orientation = .vertical
        rail.alignment = .leading
        rail.spacing = 6
        rail.translatesAutoresizingMaskIntoConstraints = false
        rail.widthAnchor.constraint(equalToConstant: 185).isActive = true
        railScroll.widthAnchor.constraint(equalTo: rail.widthAnchor).isActive = true

        let split = NSStackView(views: [column, rail])
        split.orientation = .horizontal
        split.alignment = .top
        split.spacing = 10
        split.translatesAutoresizingMaskIntoConstraints = false
        // The transcript column must FILL the space the rail doesn't — without
        // this it collapsed to intrinsic width (the sliver in the screenshot).
        column.translatesAutoresizingMaskIntoConstraints = false
        column.widthAnchor.constraint(equalTo: split.widthAnchor, constant: -195).isActive = true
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

    private func reloadSessions() {
        sessionPopup.removeAllItems()
        let files = conversationFiles()
        if files.isEmpty {
            sessionPopup.addItem(withTitle: "New conversation")
            transcript.string = "Ask about your files and days — or give an order:\n" +
                "“clean up my desktop” shows a plan and asks permission first.\n"
            return
        }
        for url in files { sessionPopup.addItem(withTitle: url.deletingPathExtension().lastPathComponent) }
        sessionChanged()
    }

    @objc private func sessionChanged() {
        guard let title = sessionPopup.titleOfSelectedItem, let base = baseDir else { return }
        let url = base.appendingPathComponent("conversations/\(title).md")
        transcript.string = (try? String(contentsOf: url, encoding: .utf8)) ?? ""
        transcript.scrollToEndOfDocument(nil)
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
        setStatus("thinking…", busy: true)
        Backend.decode(["chat", "--json", message], FMChatResponse.self) { [weak self] response, error in
            guard let self = self else { return }
            self.composer.isEnabled = true
            self.sendButton.isEnabled = true
            self.view.window?.makeFirstResponder(self.composer)
            guard let response = response, let reply = response.reply else {
                let detail = response?.error ?? error ?? "unknown"
                self.appendChat("⚠ \(detail) — check ⚙ → Doctor, then retry.\n\n", color: Neon.pink)
                self.setStatus("model unavailable — ⚙ → Doctor", busy: false)
                return
            }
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
        menu.addItem(withTitle: "Quit FileMemoryBar",
                     action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        menu.popUp(positioning: nil, at: NSPoint(x: 0, y: gearButton.bounds.height), in: gearButton)
    }

    @objc private func openSettings() { gAppDelegate?.showSettings() }

    @objc private func runDoctor() {
        setStatus("running doctor…", busy: true)
        Backend.runData(["doctor"]) { [weak self] data, error in
            self?.setStatus("doctor finished", busy: false)
            let alert = NSAlert()
            alert.messageText = "file_memory doctor"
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
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            guard let self = self else { return event }
            if event.modifierFlags.contains(.command) {
                if let number = Int(event.charactersIgnoringModifiers ?? ""),
                   (1...5).contains(number) {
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
        if let monitor = keyMonitor { NSEvent.removeMonitor(monitor); keyMonitor = nil }
    }

    func controlTextDidEndEditing(_ obj: Notification) {}
}

// MARK: - Settings (native preferences window)

final class SettingsViewController: NSViewController {
    private let providerStack = NSStackView()
    private let modelField = NSTextField()
    private let resultLabel = NSTextField(labelWithString: "")
    private var currentDefault: String?

    override func loadView() {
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
        providerStack.widthAnchor.constraint(equalTo: scroll.widthAnchor).isActive = true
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

        let root = NSStackView(views: [title, subtitle, scroll, modelRow, resultLabel])
        root.orientation = .vertical
        root.alignment = .leading
        root.spacing = 10
        root.edgeInsets = NSEdgeInsets(top: 18, left: 20, bottom: 16, right: 20)
        root.translatesAutoresizingMaskIntoConstraints = false
        for sub in [subtitle, scroll, modelRow] as [NSView] {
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
    private var settingsWindow: NSWindow?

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
                    accessibilityDescription: "File Memory"
                )
            }
            button.action = #selector(toggleWindow)
            button.target = self
        }
    }

    @objc func toggleWindow() {
        if let existing = window, existing.isVisible {
            existing.orderOut(nil)
            return
        }
        var firstOpen = false
        if window == nil {
            firstOpen = true
            let w = NSWindow(contentViewController: MainViewController())
            w.title = "File Memory"
            w.styleMask = [.titled, .closable, .miniaturizable, .resizable, .fullSizeContentView]
            w.titleVisibility = .hidden
            w.titlebarAppearsTransparent = true
            w.isMovableByWindowBackground = true
            w.backgroundColor = Neon.bg
            w.isReleasedWhenClosed = false
            w.appearance = NSAppearance(named: .darkAqua)
            w.minSize = NSSize(width: 820, height: 560)
            // Native window memory: reopens where the user left it.
            w.setFrameAutosaveName("FileMemoryMainWindow")
            window = w
        }
        // Center only the first ever open; afterward honor the saved frame.
        if firstOpen && window!.frameAutosaveName.isEmpty {
            window!.center()
        } else if firstOpen && window!.frame.origin == .zero {
            window!.center()
        }
        NSApp.activate(ignoringOtherApps: true)
        window!.makeKeyAndOrderFront(nil)
    }

    func showSettings() {
        if settingsWindow == nil {
            let w = NSWindow(contentViewController: SettingsViewController())
            w.title = "File Memory Settings"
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

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.run()
