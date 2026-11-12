import AppKit
import AVFoundation
import Darwin
import Foundation
import ServiceManagement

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

    var mode: Mode = .home
    var baseDir: URL?

    // Finder-anatomy shell
    let sidebarStack = TopAlignedStackView()
    private let sidebarScroll = NSScrollView()
    private let isolatedTesterReset = IsolatedTesterResetController()
    var modeButtons: [Mode: NSButton] = [:]
    let titleLabel = NSTextField(labelWithString: "Home")
    let backButton = NSButton()
    let forwardButton = NSButton()
    var history: [String] = []      // "mode:N" or "detail:<path>"
    var historyIndex = -1
    var navigating = false
    var scopeButtons: [NSButton] = []
    var topModeButtons: [Mode: NSButton] = [:]
    var activeScope = "All Memory"
    var scopeRow = NSStackView()
    var contentToolbar = NSView()
    let searchField = NSSearchField()
    let gearButton = NSButton()
    let statusLabel = NSTextField(labelWithString: "")
    let spinner = NSProgressIndicator()
    let contentContainer = NSView()
    weak var liveStatusCard: NSView?
    var latestStats: FMStats?
    let journalFetchButton = NSButton()
    let journalFetchLabel = NSTextField(labelWithString: "Manual only")
    var journalFetchInProgress = false
    let listCore = ListCoreClient()
    var listCoreHealth: ListCoreHealth?
    var storageExpanded = false
    var ramExpanded = false
    var projectTimes: [String: ProjectTimeRecord] = [:]
    var projectPaths: [String: String] = [:]
    var projectDisplayNames: [String: String] = [:]
    var billingView = NSView()
    let billingStack = TopAlignedStackView()
    private var billingTimer: Timer?
    var billingElapsedLabels: [String: NSTextField] = [:]
    var billingAmountLabels: [String: NSTextField] = [:]
    var billingClientHoursLabels: [String: NSTextField] = [:]
    var billingClientAmountLabels: [String: NSTextField] = [:]
    let billingTotalHoursLabel = NSTextField(labelWithString: "0m")
    let billingTotalAmountLabel = NSTextField(labelWithString: "$0.00")
    let billingRunningLabel = NSTextField(labelWithString: "0")
    let billingCurrencyFormatter: NumberFormatter = {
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
    var daysReloadGeneration = 0

    // Home
    var homeView = NSView()
    let homeStack = NSStackView()

    // Network is Perslis's estate control plane. It unifies the existing VM
    // registry with an explicitly inventoried physical lab; it never treats a
    // registered address as authorization to operate that machine.
    var networkView = NSView()
    let networkStack = TopAlignedStackView()

    // Virtual Machines is the focused view of the Perslis VM registry —
    // the virtual half of the estate without the physical-lab planes.
    var vmView = NSView()
    let vmStack = TopAlignedStackView()

    // Notes — a first-class notes surface (create/edit/delete + semantic
    // "related"). Lives in NotesView.swift; the controller only shows it.
    let notesPane = NotesPane()
    let applicationsPane = ApplicationsPane()
    // AI build history ("Time Machine + GitHub" for AI edits). Lives in
    // AIHistoryView.swift; the controller only shows it and calls reload().
    let aiHistoryPane = AIHistoryPane()
    // Finalized five-minute TinkyStream archive browser + embedded player.
    // Lives in VideoArchiveView.swift; source MP4s remain on the PRO-G40.
    let videoArchivePane = VideoArchivePane()
    // Hour-by-hour rollup of the day's five-minute recordings. Lives in
    // HoursView.swift; regroups existing analysis, never generates new text.
    let hoursPane = HoursPane()
    // Unified project workspaces: Git/file history, recovery, Kanban, and the
    // bounded read-only tree LIST Captain uses for project context.
    let projectWorkspacePane = ProjectWorkspacePane()
    var preferredProjectWorkspacePath: String?

    // Files (native NSTableView — real selection, keyboard nav, reliable clicks)
    struct FileRow {
        let path: String
        let title: String
        let subtitle: String
        let entry: FMEntry?
        let exists: Bool
        let isHeader: Bool
    }
    var filesView = NSView()
    let filesTable = NSTableView()
    let researchPanel = NSStackView()
    var researchText = NSTextView()
    let researchSpinner = NSProgressIndicator()
    let researchComposer = NSTextField()
    let researchAskButton = NSButton()
    let researchComposerRow = NSStackView()
    var researchScopePath: String?
    var researchGeneration = 0
    var filesSearchGeneration = 0
    var filesData: [FileRow] = []
    var lastResponse: FMResponse?
    var selectedPath: String?
    var selectedEntry: FMEntry?
    var grouping: Grouping = .none
    var compactRows = false
    var toolbarButtons: [NSButton] = []

    // Persistent calendar sidebar (always visible, slides in/out)
    let daysListStack = TopAlignedStackView()   // holds calendar + day cards
    var calendarSidebar = NSView()
    var calendarWidth: NSLayoutConstraint!
    var calendarVisible = true
    let calendarToggle = NSButton()

    // Days (journal reader content)
    var daysView = NSView()
    private var journalText = NSTextView()
    let writeTodayButton = NSButton()
    let dayContentStack = TopAlignedStackView()
    let dayContentScroll = NSScrollView()
    var selectedDayISO: String?
    var currentDayDigest: FMDayDigest?
    var journalLoadIssue: String?
    var loadedDays: [FMDay] = []
    var loadedToday = ""
    var calendarMonthOffset = 0

    // Topics and People are calm projections of the shared evidence graph.
    // The raw graph canvas remains available to the implementation, but the
    // primary UI speaks in human concepts instead of database nodes.
    var graphWrapper = NSView()
    private let graphCanvas = GraphCanvas()
    private let graphLegend = NSTextField(labelWithString: "")
    let topicStack = TopAlignedStackView()
    var peopleView = NSView()
    let peopleStack = TopAlignedStackView()

    // Native physical viewers are separate, narrowly scoped Perslis processes.
    // Retaining them here keeps their authenticated bridge sessions alive.
    var physicalViewerProcesses: [String: Process] = [:]
    var vmLaunchSpecs: [String: VMLaunchSpec] = [:]
    var vmProcesses: [String: Process] = [:]
    var vmViewerProcesses: [String: Process] = [:]

    // Detail
    var detailView = NSView()
    var detailText = NSTextView()
    let detailComposer = NSTextField()
    var detailPath: String?
    var detailReturnMode: Mode = .files
    var latestExplanation: FMExplainResponse?
    var undoFileAction: (() -> Void)?

    // Chat
    var chatView = NSView()
    var transcript = NSTextView()
    let composer = NSTextField()
    let sendButton = NSButton()
    let speechButton = NSButton()
    let speechSynthesizer = AVSpeechSynthesizer()
    var latestChatReply = ""
    let sessionPopup = NSPopUpButton()
    var lastComposerText = ""
    let railStack = NSStackView()
    var railPaths: [String] = []
    let approveRow = NSStackView()
    let approveLabel = NSTextField(labelWithString: "")
    var pendingPlanPath: String?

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

    func pinToContainer(_ subview: NSView) {
        subview.translatesAutoresizingMaskIntoConstraints = false
        contentContainer.addSubview(subview)
        NSLayoutConstraint.activate([
            subview.topAnchor.constraint(equalTo: contentContainer.topAnchor),
            subview.bottomAnchor.constraint(equalTo: contentContainer.bottomAnchor),
            subview.leadingAnchor.constraint(equalTo: contentContainer.leadingAnchor),
            subview.trailingAnchor.constraint(equalTo: contentContainer.trailingAnchor),
        ])
    }

    func attr(_ text: String, _ color: NSColor, size: CGFloat = 13,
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

    func rebuildSidebar(stats: FMStats?) {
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
        isolatedTesterReset.onStatus = { [weak self] text, busy in
            self?.setStatus(text, busy: busy)
        }
        fullWidth(isolatedTesterReset.makeButton())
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

    @objc func runDoctor() {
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
