import AppKit
import AVFoundation
import Darwin
import Foundation
import ServiceManagement

extension MainViewController {
    func elapsedSeconds(_ record: ProjectTimeRecord?) -> TimeInterval {
        guard let record = record else { return 0 }
        let now = Date()
        let sessionSeconds = (record.sessions ?? []).reduce(0.0) { total, session in
            total + max(0, (session.endedAt ?? now).timeIntervalSince(session.startedAt))
        }
        return record.seconds + sessionSeconds
            + (record.runningSince.map { max(0, now.timeIntervalSince($0)) } ?? 0)
    }

    func isRunning(_ record: ProjectTimeRecord?) -> Bool {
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

    func billingSummary(_ key: String) -> String {
        guard let record = projectTimes[key] else { return "Not tracked yet" }
        let seconds = elapsedSeconds(record)
        return "\(compactDuration(Int(seconds))) · \(money(billableAmount(record))) billable at \(money(record.hourlyRate))/hr"
    }

    func loadProjectTimes() {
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

    func saveProjectTimes() {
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

    func buildBillingView() {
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

    func loadBillingDashboard() {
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

    func updateBillingLabels() {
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
}
