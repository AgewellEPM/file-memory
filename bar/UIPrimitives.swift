import AppKit
import AVFoundation
import Darwin
import Foundation
import ServiceManagement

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
