import AppKit
import AVFoundation
import Darwin
import Foundation
import ServiceManagement

extension MainViewController {
    // MARK: Perslis Network / Physical Legacy Lab

    var physicalLabRegistryURL: URL {
        FileManager.default.homeDirectoryForCurrentUser
            .appendingPathComponent(".perslis/physical-lab/machines.json")
    }

    func buildNetworkView() {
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

    func buildVirtualMachinesView() {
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

    func loadVirtualMachines() {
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
    @objc func launchVirtualMachine(_ sender: NSButton) {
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

    @objc func viewVirtualMachineScreen(_ sender: NSButton) {
        let route = sender.identifier?.rawValue.split(separator: "|").map(String.init) ?? []
        guard route.count == 3, route[0] == "vm-view", let port = Int(route[2]),
              (1...65_535).contains(port) else {
            setStatus("VM view route is incomplete", busy: false)
            return
        }
        openVMViewer(systemID: route[1], port: port, allowInput: false)
    }

    @objc func controlVirtualMachine(_ sender: NSButton) {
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
}
