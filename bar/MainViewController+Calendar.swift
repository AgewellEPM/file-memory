import AppKit
import AVFoundation
import Darwin
import Foundation
import ServiceManagement

extension MainViewController {
    func loadDayContent(_ iso: String, preserveScroll: Bool = false) {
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

        // Past days are immutable: paint the saved digest and stop — no
        // backend respawn. Today paints the saved copy instantly too, then
        // refreshes quietly underneath.
        var savedDigest: FMDayDigest?
        if let savedData = DayDigestStore.shared.data(for: iso),
           let saved = try? JSONDecoder().decode(FMDayDigest.self, from: savedData) {
            savedDigest = saved
            rebuildDayContent(iso: iso, raw: raw, digest: saved, preserveScroll: false)
            if iso != todayISO && !preserveScroll {
                setStatus("Journal snapshot · \(longDate(iso))", busy: false)
                return
            }
            setStatus("refreshing today…", busy: true)
        } else {
            setStatus("loading \(longDate(iso))…", busy: true)
        }

        Backend.runData(["day-summary", "--date", iso, "--json"]) { [weak self] data, error in
            guard let self = self, self.selectedDayISO == iso else { return }
            let digest: FMDayDigest
            switch JournalPresentation.decode(data, backendError: error, expectedDate: iso) {
            case .success(let loaded):
                digest = loaded
                if let data = data { DayDigestStore.shared.store(data, for: iso) }
            case .failure(let failure):
                self.rebuildDayContent(iso: iso, raw: raw, digest: savedDigest,
                                       preserveScroll: preserveScroll || savedDigest != nil,
                                       loadIssue: failure.message)
                self.setStatus(savedDigest == nil ? "Journal unavailable · Retry to load this day"
                               : "Saved journal · refresh failed", busy: false)
                return
            }
            self.rebuildDayContent(iso: iso, raw: raw, digest: digest,
                                   preserveScroll: preserveScroll || savedDigest != nil)
            self.setStatus("Journal snapshot · loaded \(longDate(iso))", busy: false)
            // The native journal remains the presentation and compatibility
            // source. Portable Core contributes only its read-only evidence
            // receipt and filtered timeline; a missing Core never breaks Days.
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

    @objc func retrySelectedJournal() {
        guard let iso = selectedDayISO else { return }
        loadDayContent(iso, preserveScroll: true)
    }

    @objc func showJournalLoadDetails() {
        let alert = NSAlert()
        alert.messageText = "Journal could not be refreshed"
        alert.informativeText = journalLoadIssue ?? "Retry loading this day."
        alert.alertStyle = .warning
        alert.addButton(withTitle: "Done")
        alert.runModal()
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

    @objc func viewAllDayCaptures() {
        searchField.stringValue = ""
        activeScope = "Selected Day"
        refreshScopeChips()
        showMode(.files)
        runSearch()
    }

    @objc func showActivityInspector() {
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

    @objc func exportSelectedDay() {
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

    @objc func shareSelectedDay(_ sender: NSButton) {
        guard let iso = selectedDayISO, let base = baseDir else { return }
        let url = base.appendingPathComponent("journal/\(iso).md")
        guard FileManager.default.fileExists(atPath: url.path) else {
            setStatus("write the journal before sharing", busy: false); return
        }
        NSSharingServicePicker(items: [url]).show(relativeTo: sender.bounds, of: sender,
                                                  preferredEdge: .minY)
    }

    @objc func showDayMenu(_ sender: NSButton) {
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
        let badge = NSTextField(labelWithString: "\(day.count) evidence")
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

    func reloadDays(filter: String) {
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

    @objc func writeTodayJournal() {
        setStatus("writing today's journal…", busy: true)
        writeTodayButton.isEnabled = false
        Backend.runData(["journal"]) { [weak self] _, error in
            guard let self = self else { return }
            self.writeTodayButton.isEnabled = true
            self.setStatus(error == nil ? "journal written" : "journal failed", busy: false)
            self.reloadDays(filter: "")
        }
    }
}
