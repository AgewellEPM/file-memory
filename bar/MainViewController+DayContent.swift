import AppKit
import AVFoundation
import Darwin
import Foundation
import ServiceManagement

extension MainViewController {
    // MARK: days mode

    // The sticky calendar sidebar — always visible (between nav + content),
    // slides in/out via the toolbar calendar toggle.
    func buildCalendarSidebar() -> NSView {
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

    func buildDaysView() {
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

    func longDate(_ iso: String) -> String {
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

    func pill(_ text: String, color: NSColor, filled: Bool = false) -> NSView {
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

    func rebuildDayContent(iso: String, raw: String, digest: FMDayDigest?,
                                   preserveScroll: Bool = false, loadIssue: String? = nil) {
        currentDayDigest = digest
        journalLoadIssue = loadIssue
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

        if let issue = loadIssue {
            let message = NSTextField(wrappingLabelWithString: digest == nil
                ? "This day's journal could not be loaded. Its counts and activity are unavailable."
                : "Showing the saved journal. The latest refresh failed; these figures may be out of date.")
            message.font = .systemFont(ofSize: 13)
            message.textColor = Neon.orange
            message.toolTip = issue
            let retry = dayActionButton("Retry", symbol: "arrow.clockwise", action: #selector(retrySelectedJournal))
            let details = dayActionButton("Details", symbol: "info.circle", action: #selector(showJournalLoadDetails))
            let actions = NSStackView(views: [retry, details])
            actions.orientation = .horizontal
            actions.spacing = 10
            let notice = NSStackView(views: [message, actions])
            notice.orientation = .vertical
            notice.alignment = .leading
            notice.spacing = 12
            notice.edgeInsets = NSEdgeInsets(top: 18, left: 16, bottom: 18, right: 16)
            Neon.card(notice, radius: 10)
            dayContentStack.addArrangedSubview(notice)
            coupleWidthToViewport(notice, dayContentStack)
            if digest == nil {
                if !raw.isEmpty {
                    let savedText = NSTextField(wrappingLabelWithString: journalNarrative(raw, entries: [], iso: iso))
                    savedText.font = .systemFont(ofSize: 13)
                    savedText.textColor = Neon.text
                    dayContentStack.addArrangedSubview(savedText)
                    coupleWidthToViewport(savedText, dayContentStack)
                }
                return
            }
        }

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
        let liveText = JournalPresentation.snapshotLabel(generatedAt: digest?.generated_at,
                                                         isToday: iso == loadedToday)
        let live = NSTextField(labelWithString: liveText)
        live.font = .systemFont(ofSize: 9, weight: .semibold)
        live.textColor = Neon.dim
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
}
