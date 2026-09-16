import Cocoa

// MARK: - Hours pane
//
// "What did I do this hour?" — a temporal re-view of the day's finalized
// five-minute TinkyStream recordings (the same evidence VideoArchiveView
// browses). Segments are grouped into hour buckets; each hour rolls up its
// segments' honest, model-written titles, and drilling into a segment reveals
// its exact per-second description and action chain.
//
// No analysis happens here. This pane never invents a narrative — it only
// regroups summaries that on-device vision already produced, so the caveats
// that ship with each segment ("actor unconfirmed", redactions) travel with
// it unchanged. Data source: `file_memory.py videos list --json [--date]`,
// decoded into the ListVideoRecord model defined in VideoArchiveView.swift.

/// A view that reports taps through a closure — used for the disclosure rows so
/// each hour/segment header can carry rich multi-line content and still toggle.
private final class HoursTapView: NSView {
    var onTap: (() -> Void)?
    override func mouseDown(with event: NSEvent) { onTap?() }
    override func resetCursorRects() {
        addCursorRect(bounds, cursor: .pointingHand)
    }
}

private struct HourBucket {
    let hour: Int                       // 0…23, local time
    let records: [ListVideoRecord]      // newest first
    var analyzed: Int { records.filter { $0.status == "complete" }.count }
    var minutes: Int {
        Int((records.reduce(0) { $0 + $1.duration_seconds } / 60).rounded())
    }
}

final class HoursPane: NSView {
    private let titleLabel = NSTextField(labelWithString: "HOURS")
    private let subtitleLabel = NSTextField(labelWithString:
        "Your day, hour by hour — rolled up from five-minute recordings.")
    private let summaryLabel = NSTextField(wrappingLabelWithString: "")
    private let statusLabel = NSTextField(labelWithString: "")
    private let stack = NSStackView()
    private let scroll = NSScrollView()

    private var selectedDay: String?
    private var buckets: [HourBucket] = []
    private var expandedHours: Set<Int> = []
    private var expandedSegments: Set<String> = []

    // Reused date parsers (ISO8601 with and without fractional seconds).
    private static let isoPlain: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter(); f.formatOptions = [.withInternetDateTime]; return f
    }()
    private static let isoFractional: ISO8601DateFormatter = {
        let f = ISO8601DateFormatter()
        f.formatOptions = [.withInternetDateTime, .withFractionalSeconds]; return f
    }()
    private static let clockFormatter: DateFormatter = {
        let f = DateFormatter(); f.dateFormat = "h:mm"; return f
    }()

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        build()
    }
    required init?(coder: NSCoder) { fatalError("init(coder:) unused") }

    // MARK: layout

    private func build() {
        translatesAutoresizingMaskIntoConstraints = false

        titleLabel.font = .boldSystemFont(ofSize: 11)
        titleLabel.textColor = Neon.dim
        subtitleLabel.font = .systemFont(ofSize: 10)
        subtitleLabel.textColor = Neon.dim
        let titleColumn = NSStackView(views: [titleLabel, subtitleLabel])
        titleColumn.orientation = .vertical
        titleColumn.alignment = .leading
        titleColumn.spacing = 1

        summaryLabel.font = .monospacedSystemFont(ofSize: 10, weight: .medium)
        summaryLabel.textColor = Neon.cyan
        summaryLabel.maximumNumberOfLines = 2

        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 8
        stack.translatesAutoresizingMaskIntoConstraints = false

        scroll.documentView = stack
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.drawsBackground = false
        scroll.translatesAutoresizingMaskIntoConstraints = false
        stack.widthAnchor.constraint(equalTo: scroll.widthAnchor, constant: -6).isActive = true

        statusLabel.font = .systemFont(ofSize: 10)
        statusLabel.textColor = Neon.dim
        statusLabel.lineBreakMode = .byTruncatingTail

        let root = NSStackView(views: [titleColumn, summaryLabel, scroll, statusLabel])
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
            titleColumn.widthAnchor.constraint(equalTo: root.widthAnchor),
            summaryLabel.widthAnchor.constraint(equalTo: root.widthAnchor),
            scroll.widthAnchor.constraint(equalTo: root.widthAnchor),
        ])
    }

    // MARK: data

    func reload(day: String? = nil) {
        selectedDay = day
        statusLabel.stringValue = "Grouping five-minute recordings by hour…"
        var args = ["videos", "list", "--json"]
        if let day = day, !day.isEmpty { args += ["--date", day] }
        Backend.decode(args, ListVideoListResponse.self, key: "hours-list") { [weak self] response, error in
            guard let self = self else { return }
            guard let response = response else {
                self.buckets = []
                self.summaryLabel.stringValue = "The recording archive could not be read."
                self.statusLabel.stringValue = error ?? "Video archive unavailable."
                self.render()
                return
            }
            self.buckets = self.group(response.videos)
            self.statusLabel.stringValue = response.archive_available
                ? "Originals stored externally · analysis is on-device"
                : "Connect the archive drive to watch originals"
            let totalRecordings = response.videos.count
            let totalMinutes = self.buckets.reduce(0) { $0 + $1.minutes }
            let awaiting = response.videos.filter { $0.status != "complete" }.count
            if totalRecordings == 0 {
                self.summaryLabel.stringValue =
                    "No five-minute recordings analyzed for this day yet."
            } else {
                var line = "\(self.buckets.count) active hour\(self.buckets.count == 1 ? "" : "s") · "
                    + "\(totalRecordings) recording\(totalRecordings == 1 ? "" : "s") · \(totalMinutes) min analyzed"
                if awaiting > 0 { line += " · \(awaiting) awaiting analysis" }
                self.summaryLabel.stringValue = line
            }
            self.render()
        }
    }

    /// Bucket records by their local start hour, newest hour first, newest
    /// segment first within each hour.
    private func group(_ records: [ListVideoRecord]) -> [HourBucket] {
        var byHour: [Int: [ListVideoRecord]] = [:]
        for record in records {
            guard let date = Self.parse(record.started_at) else { continue }
            let hour = Calendar.current.component(.hour, from: date)
            byHour[hour, default: []].append(record)
        }
        return byHour.keys.sorted(by: >).map { hour in
            let sorted = byHour[hour]!.sorted { lhs, rhs in
                (Self.parse(lhs.started_at) ?? .distantPast) > (Self.parse(rhs.started_at) ?? .distantPast)
            }
            return HourBucket(hour: hour, records: sorted)
        }
    }

    // MARK: rendering

    private func render() {
        for view in stack.arrangedSubviews { view.removeFromSuperview() }
        guard !buckets.isEmpty else {
            let empty = NSTextField(wrappingLabelWithString:
                "Nothing to show for this day. Pick another day on the calendar, or let the "
                + "on-device analyzer finish the five-minute recordings.")
            empty.font = .systemFont(ofSize: 12)
            empty.textColor = Neon.dim
            stack.addArrangedSubview(empty)
            empty.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
            return
        }
        for bucket in buckets {
            let card = hourCard(bucket)
            stack.addArrangedSubview(card)
            card.widthAnchor.constraint(equalTo: stack.widthAnchor).isActive = true
        }
    }

    private func hourCard(_ bucket: HourBucket) -> NSView {
        let isOpen = expandedHours.contains(bucket.hour)

        let time = NSTextField(labelWithString: Self.hourRange(bucket.hour))
        time.font = .systemFont(ofSize: 15, weight: .bold)
        time.textColor = Neon.text

        let chevron = NSTextField(labelWithString: isOpen ? "▾" : "▸")
        chevron.font = .systemFont(ofSize: 12)
        chevron.textColor = Neon.dim

        let titleRow = NSStackView(views: [time, NSView(), chevron])
        titleRow.orientation = .horizontal
        titleRow.alignment = .centerY

        var metaText = "\(bucket.records.count) recording\(bucket.records.count == 1 ? "" : "s") · \(bucket.minutes) min"
        if bucket.analyzed < bucket.records.count {
            metaText += " · \(bucket.records.count - bucket.analyzed) awaiting"
        }
        let meta = NSTextField(labelWithString: metaText)
        meta.font = .monospacedSystemFont(ofSize: 10, weight: .regular)
        meta.textColor = Neon.dim

        let headline = NSTextField(wrappingLabelWithString: Self.headline(bucket.records))
        headline.font = .systemFont(ofSize: 12)
        headline.textColor = Neon.text
        headline.maximumNumberOfLines = 3

        let headerContent = NSStackView(views: [titleRow, meta, headline])
        headerContent.orientation = .vertical
        headerContent.alignment = .leading
        headerContent.spacing = 3
        headerContent.translatesAutoresizingMaskIntoConstraints = false
        headerContent.edgeInsets = NSEdgeInsets(top: 10, left: 12, bottom: 10, right: 12)

        let header = HoursTapView()
        header.translatesAutoresizingMaskIntoConstraints = false
        header.onTap = { [weak self] in self?.toggleHour(bucket.hour) }
        header.addSubview(headerContent)
        NSLayoutConstraint.activate([
            headerContent.topAnchor.constraint(equalTo: header.topAnchor),
            headerContent.bottomAnchor.constraint(equalTo: header.bottomAnchor),
            headerContent.leadingAnchor.constraint(equalTo: header.leadingAnchor),
            headerContent.trailingAnchor.constraint(equalTo: header.trailingAnchor),
        ])
        titleRow.widthAnchor.constraint(equalTo: headerContent.widthAnchor, constant: -24).isActive = true
        headline.widthAnchor.constraint(equalTo: headerContent.widthAnchor, constant: -24).isActive = true

        let card = NSStackView(views: [header])
        card.orientation = .vertical
        card.alignment = .leading
        card.spacing = 0
        card.wantsLayer = true
        card.layer?.backgroundColor = Neon.panel.cgColor
        card.layer?.cornerRadius = 10
        card.layer?.borderWidth = 1
        card.layer?.borderColor = (isOpen ? Neon.cyan : Neon.border).cgColor
        header.widthAnchor.constraint(equalTo: card.widthAnchor).isActive = true

        if isOpen {
            for record in bucket.records {
                let row = segmentRow(record)
                card.addArrangedSubview(row)
                row.widthAnchor.constraint(equalTo: card.widthAnchor, constant: -20).isActive = true
            }
        }
        return card
    }

    private func segmentRow(_ record: ListVideoRecord) -> NSView {
        let isOpen = expandedSegments.contains(record.id)
        let complete = record.status == "complete"

        let clock = NSTextField(labelWithString: Self.segmentClock(record))
        clock.font = .monospacedSystemFont(ofSize: 11, weight: .medium)
        clock.textColor = Neon.cyan
        clock.setContentHuggingPriority(.required, for: .horizontal)

        let title = NSTextField(labelWithString: record.title)
        title.font = .systemFont(ofSize: 13, weight: .medium)
        title.textColor = Neon.text
        title.lineBreakMode = .byTruncatingTail

        let chevron = NSTextField(labelWithString: complete ? (isOpen ? "▾" : "▸") : "·")
        chevron.font = .systemFont(ofSize: 12)
        chevron.textColor = Neon.dim

        let head = NSStackView(views: [clock, title, NSView(), chevron])
        head.orientation = .horizontal
        head.alignment = .firstBaseline
        head.spacing = 8

        let column = NSStackView(views: [head])
        column.orientation = .vertical
        column.alignment = .leading
        column.spacing = 4
        column.translatesAutoresizingMaskIntoConstraints = false
        column.edgeInsets = NSEdgeInsets(top: 7, left: 12, bottom: 7, right: 12)

        // The short model summary is always visible — the quick "what".
        if !record.summary.isEmpty {
            let summary = NSTextField(wrappingLabelWithString: record.summary)
            summary.font = .systemFont(ofSize: 11)
            summary.textColor = Neon.dim
            summary.maximumNumberOfLines = isOpen ? 0 : 2
            column.addArrangedSubview(summary)
            summary.widthAnchor.constraint(equalTo: column.widthAnchor, constant: -24).isActive = true
        }

        if isOpen && complete {
            if let goal = record.overall_goal?.value, !goal.isEmpty {
                let goalLabel = NSTextField(wrappingLabelWithString: "Inferred goal: \(goal)")
                goalLabel.font = .systemFont(ofSize: 11, weight: .medium)
                goalLabel.textColor = Neon.purple
                column.addArrangedSubview(goalLabel)
                goalLabel.widthAnchor.constraint(equalTo: column.widthAnchor, constant: -24).isActive = true
            }
            if let detail = record.detailed_description, !detail.isEmpty {
                let body = NSTextField(wrappingLabelWithString: detail)
                body.font = .systemFont(ofSize: 12)
                body.textColor = Neon.text
                column.addArrangedSubview(body)
                body.widthAnchor.constraint(equalTo: column.widthAnchor, constant: -24).isActive = true
            }
            if let actions = record.action_chain, !actions.isEmpty {
                let chain = NSTextField(wrappingLabelWithString: Self.actionChainText(actions))
                chain.font = .monospacedSystemFont(ofSize: 10, weight: .regular)
                chain.textColor = Neon.cyan
                column.addArrangedSubview(chain)
                chain.widthAnchor.constraint(equalTo: column.widthAnchor, constant: -24).isActive = true
            }
        } else if isOpen && !complete {
            let waiting = NSTextField(labelWithString: "Awaiting on-device analysis (\(record.status)).")
            waiting.font = .systemFont(ofSize: 11)
            waiting.textColor = Neon.orange
            column.addArrangedSubview(waiting)
        }

        let row = HoursTapView()
        row.translatesAutoresizingMaskIntoConstraints = false
        row.onTap = { [weak self] in if complete { self?.toggleSegment(record.id) } }
        row.wantsLayer = true
        row.layer?.backgroundColor = NSColor.black.withAlphaComponent(0.18).cgColor
        row.layer?.cornerRadius = 7
        row.addSubview(column)
        NSLayoutConstraint.activate([
            column.topAnchor.constraint(equalTo: row.topAnchor),
            column.bottomAnchor.constraint(equalTo: row.bottomAnchor),
            column.leadingAnchor.constraint(equalTo: row.leadingAnchor),
            column.trailingAnchor.constraint(equalTo: row.trailingAnchor),
        ])
        head.widthAnchor.constraint(equalTo: column.widthAnchor, constant: -24).isActive = true
        return row
    }

    // MARK: toggles

    private func toggleHour(_ hour: Int) {
        if expandedHours.contains(hour) { expandedHours.remove(hour) } else { expandedHours.insert(hour) }
        render()
    }

    private func toggleSegment(_ id: String) {
        if expandedSegments.contains(id) { expandedSegments.remove(id) } else { expandedSegments.insert(id) }
        render()
    }

    // MARK: helpers

    private static func parse(_ iso: String) -> Date? {
        isoPlain.date(from: iso) ?? isoFractional.date(from: iso)
    }

    /// "3–4 AM", "11 AM–12 PM", "12–1 AM" — a readable local-hour range.
    private static func hourRange(_ hour: Int) -> String {
        func label(_ h: Int) -> (Int, String) {
            let period = h < 12 ? "AM" : "PM"
            let twelve = h % 12 == 0 ? 12 : h % 12
            return (twelve, period)
        }
        let start = label(hour)
        let end = label((hour + 1) % 24)
        return start.1 == end.1
            ? "\(start.0)–\(end.0) \(start.1)"
            : "\(start.0) \(start.1)–\(end.0) \(end.1)"
    }

    private static func segmentClock(_ record: ListVideoRecord) -> String {
        guard let start = parse(record.started_at) else { return "" }
        let startText = clockFormatter.string(from: start)
        if let end = parse(record.ended_at) {
            return "\(startText)–\(clockFormatter.string(from: end))"
        }
        return startText
    }

    /// The hour's headline is a deduped join of the segments' own model-written
    /// titles — never a fresh sentence. It reads like "what I did this hour"
    /// precisely because each piece is an honest per-segment summary.
    private static func headline(_ records: [ListVideoRecord]) -> String {
        var seen = Set<String>()
        var unique: [String] = []
        for record in records where record.status == "complete" {
            let key = record.title.lowercased()
            if !record.title.isEmpty && !seen.contains(key) {
                seen.insert(key); unique.append(record.title)
            }
        }
        guard !unique.isEmpty else { return "Recordings captured; analysis pending." }
        let shown = unique.prefix(3).joined(separator: "  ·  ")
        return unique.count > 3 ? "\(shown)  ·  +\(unique.count - 3) more" : shown
    }

    /// Compact, timed view of the first few actions in a segment.
    private static func actionChainText(_ actions: [ListVideoAction]) -> String {
        actions.prefix(6).map { action in
            let start = offset(action.start_offset_seconds)
            let mark = action.inferred ? "~" : ""
            return "\(start) \(mark)\(action.action)"
        }.joined(separator: "\n")
    }

    private static func offset(_ seconds: Double) -> String {
        let total = Int(seconds.rounded())
        return String(format: "%d:%02d", total / 60, total % 60)
    }
}
