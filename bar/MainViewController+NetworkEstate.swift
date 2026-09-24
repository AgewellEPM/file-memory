import AppKit
import AVFoundation
import Darwin
import Foundation
import ServiceManagement

extension MainViewController {
    func defaultPhysicalLabRegistry() -> PhysicalLabRegistry {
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

    func loadPhysicalLabRegistry() throws -> PhysicalLabRegistry {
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

    func loadEstateMachines(physical: PhysicalLabRegistry) -> [EstateMachineRow] {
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

    func networkButton(_ title: String, symbol: String, action: Selector,
                               primary: Bool = false) -> NSButton {
        let button = NSButton(title: title, target: self, action: action)
        button.bezelStyle = primary ? .texturedRounded : .rounded
        button.image = NSImage(systemSymbolName: symbol, accessibilityDescription: title)
        button.imagePosition = .imageLeading
        button.contentTintColor = primary ? Neon.cyan : Neon.dim
        return button
    }

    func networkSummaryCard(_ number: String, _ caption: String,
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

    func estateMachineCard(_ machine: EstateMachineRow,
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

    func loadNetworkEstate() {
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
}
