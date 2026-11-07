import AppKit
import AVFoundation
import Darwin
import Foundation
import ServiceManagement

extension MainViewController {
    func quickAction(_ title: String, symbol: String, shortcut: String,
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

    func compactDuration(_ seconds: Int) -> String {
        guard seconds > 0 else { return "0m" }
        let hours = seconds / 3600
        let minutes = (seconds % 3600) / 60
        return hours > 0 ? "\(hours)h \(minutes)m" : "\(max(1, minutes))m"
    }

    func statusCard(_ stats: FMStats?) -> NSView {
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

        // Read the kernel mount table without opening a protected drive.
        // URL.resourceValues on /Volumes can block the main thread on TCC.
        var mountTable: UnsafeMutablePointer<statfs>?
        let mountCount = getmntinfo(&mountTable, MNT_NOWAIT)
        var seen: Set<String> = []
        var drives: [FMDriveStatus] = []
        for index in 0..<Int(max(0, mountCount)) {
            guard let mountTable else { break }
            var mount = mountTable[index]
            let path = withUnsafeBytes(of: &mount.f_mntonname) {
                String(cString: $0.baseAddress!.assumingMemoryBound(to: CChar.self))
            }
            guard path == "/" || path.hasPrefix("/Volumes/") else { continue }
            let total = Int64(clamping: mount.f_blocks) * Int64(mount.f_bsize)
            guard !seen.contains(path), total > 0 else { continue }
            seen.insert(path)
            let available = Int64(clamping: mount.f_bavail) * Int64(mount.f_bsize)
            drives.append(FMDriveStatus(
                name: path == "/" ? "Macintosh HD" : URL(fileURLWithPath: path, isDirectory: true).lastPathComponent,
                path: path,
                totalBytes: Int64(total),
                availableBytes: Int64(max(0, available)),
                isInternal: path == "/",
                isRemovable: (mount.f_flags & UInt32(MNT_REMOVABLE)) != 0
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

    func refreshLiveStatusCard() {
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

    func divider() -> NSView {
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
}
