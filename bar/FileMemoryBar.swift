// FileMemoryBar v2 — menu bar front-end for file_memory.
// Three views of one memory: Files (what you have), Days (what happened),
// Chat (talk to it). Design rationale: docs/UX_BAR_PLAN.md (NN/g-grounded).
// Thin UI: all logic lives behind the python CLI's --json contracts.

import AppKit
import Foundation

weak var gAppDelegate: AppDelegate?

// MARK: - Synthwave palette

enum Neon {
    static let bg = NSColor(srgbRed: 0.030, green: 0.030, blue: 0.070, alpha: 1)       // near-black
    static let panel = NSColor(srgbRed: 0.060, green: 0.055, blue: 0.110, alpha: 1)
    static let cyan = NSColor(srgbRed: 0.00, green: 0.78, blue: 1.00, alpha: 1)
    static let pink = NSColor(srgbRed: 1.00, green: 0.18, blue: 0.63, alpha: 1)
    static let purple = NSColor(srgbRed: 0.71, green: 0.35, blue: 1.00, alpha: 1)
    static let text = NSColor(srgbRed: 0.92, green: 0.92, blue: 0.98, alpha: 1)
    static let dim = NSColor(srgbRed: 0.60, green: 0.62, blue: 0.75, alpha: 1)

    static func glow(_ view: NSView, _ color: NSColor, radius: CGFloat = 8, opacity: Float = 0.8) {
        view.wantsLayer = true
        view.layer?.shadowColor = color.cgColor
        view.layer?.shadowRadius = radius
        view.layer?.shadowOpacity = opacity
        view.layer?.shadowOffset = .zero
        view.layer?.masksToBounds = false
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
    let mode: String?
    let window: [String?]?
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

struct FMInfo: Decodable {
    let version: String
    let base_dir: String
}

struct FMViewRelation: Decodable {
    let relation: String
    let from: String?
    let to: String?
    let from_file: String?
    let to_file: String?
}

struct FMViewResponse: Decodable {
    let file_path: String
    let entries: [FMEntry]
    let relations: [FMViewRelation]
}

enum Backend {
    // <project>/bar/FileMemoryBar.app -> <project>
    static var projectDir: URL {
        URL(fileURLWithPath: Bundle.main.bundlePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
    }

    static func runData(_ args: [String], timeout: TimeInterval = 240,
                        completion: @escaping (Data?, String?) -> Void) {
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
                // stdout passes through even on nonzero exit: doctor exits 1
                // when it finds failures, and that report IS the output the
                // user needs.
                let errText = process.terminationStatus == 0 ? nil
                    : (String(data: errData, encoding: .utf8) ?? "backend error")
                completion(data.isEmpty ? nil : data, errText)
            }
        }
    }

    static func search(_ query: String, completion: @escaping (FMResponse?, String?) -> Void) {
        runData(["search", query, "--json", "--limit", "40"]) { data, err in
            guard err == nil, let data = data,
                  let response = try? JSONDecoder().decode(FMResponse.self, from: data) else {
                completion(nil, err ?? "could not parse results")
                return
            }
            completion(response, nil)
        }
    }

    static func chat(_ message: String, completion: @escaping (FMChatResponse?, String?) -> Void) {
        runData(["chat", "--json", message]) { data, err in
            guard err == nil, let data = data,
                  let response = try? JSONDecoder().decode(FMChatResponse.self, from: data) else {
                completion(nil, err ?? "could not parse reply")
                return
            }
            completion(response, nil)
        }
    }

    static func info(completion: @escaping (FMInfo?) -> Void) {
        runData(["info"]) { data, _ in
            guard let data = data else { completion(nil); return }
            completion(try? JSONDecoder().decode(FMInfo.self, from: data))
        }
    }

    static func view(_ path: String, completion: @escaping (FMViewResponse?, String?) -> Void) {
        runData(["view", path, "--json"]) { data, err in
            if err == nil, let data = data,
               let response = try? JSONDecoder().decode(FMViewResponse.self, from: data) {
                completion(response, nil)
                return
            }
            // Diagnosable failure: surface what the backend actually said.
            let raw = data.flatMap { String(data: $0, encoding: .utf8) } ?? "(no output)"
            completion(nil, err ?? "unparseable details: \(raw.prefix(200))")
        }
    }
}

// MARK: - File result row

final class ResultRow: NSStackView {
    let path: String
    var onSelect: ((String) -> Void)?

    init(path: String, title: String, subtitle: String, exists: Bool) {
        self.path = path
        super.init(frame: .zero)
        orientation = .horizontal
        alignment = .centerY
        spacing = 8
        edgeInsets = NSEdgeInsets(top: 4, left: 8, bottom: 4, right: 8)

        let thumb = NSImageView()
        thumb.translatesAutoresizingMaskIntoConstraints = false
        thumb.widthAnchor.constraint(equalToConstant: 44).isActive = true
        thumb.heightAnchor.constraint(equalToConstant: 44).isActive = true
        thumb.imageScaling = .scaleProportionallyUpOrDown
        let ext = (path as NSString).pathExtension.lowercased()
        let imageExts: Set<String> = ["png", "jpg", "jpeg", "gif", "heic", "webp", "tiff", "bmp"]
        if exists, imageExts.contains(ext), let img = NSImage(contentsOfFile: path) {
            thumb.image = img
        } else {
            thumb.image = NSWorkspace.shared.icon(forFile: path)
        }
        addArrangedSubview(thumb)

        let text = NSStackView()
        text.orientation = .vertical
        text.alignment = .leading
        text.spacing = 1
        Neon.glow(thumb, Neon.pink, radius: 6, opacity: 0.55)
        let name = NSTextField(labelWithString: title)
        name.font = .systemFont(ofSize: 13, weight: .semibold)
        name.textColor = exists ? Neon.text : Neon.dim.withAlphaComponent(0.5)
        name.lineBreakMode = .byTruncatingMiddle
        let sub = NSTextField(labelWithString: subtitle)
        sub.font = .systemFont(ofSize: 11)
        sub.textColor = Neon.dim
        sub.lineBreakMode = .byTruncatingTail
        text.addArrangedSubview(name)
        text.addArrangedSubview(sub)
        addArrangedSubview(text)

        let spacer = NSView()
        spacer.setContentHuggingPriority(.defaultLow, for: .horizontal)
        addArrangedSubview(spacer)

        let reveal = NSButton(title: "Finder", target: self, action: #selector(revealInFinder))
        reveal.bezelStyle = .rounded
        reveal.controlSize = .small
        reveal.contentTintColor = Neon.cyan
        addArrangedSubview(reveal)

        // Click-to-drill-down on the content area only (buttons keep their
        // own clicks). Open moves into the detail pane per the UX plan.
        for target in [thumb, text] {
            let click = NSClickGestureRecognizer(target: self, action: #selector(rowSelected))
            click.numberOfClicksRequired = 1
            target.addGestureRecognizer(click)
        }
    }

    required init?(coder: NSCoder) { fatalError("unused") }

    @objc func rowSelected() { onSelect?(path) }
    @objc func openFile() { NSWorkspace.shared.open(URL(fileURLWithPath: path)) }
    @objc func revealInFinder() {
        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
    }
}

// MARK: - Main view controller

final class MainViewController: NSViewController {
    enum Mode: Int { case files = 0, days = 1, chat = 2 }

    private var mode: Mode = .files
    private var baseDir: URL?

    private let segmented = NSSegmentedControl(
        labels: ["Files", "Days", "Chat"], trackingMode: .selectOne,
        target: nil, action: nil
    )
    private let searchField = NSSearchField()
    private let gearButton = NSButton()
    private let statusLabel = NSTextField(labelWithString: "")
    private let spinner = NSProgressIndicator()
    private let contentContainer = NSView()

    // Files mode
    private let filesStack = NSStackView()
    private var filesScroll = NSScrollView()
    private var currentPaths: [String] = []
    private let revealAllButton = NSButton()

    // Days mode
    private let daysListStack = NSStackView()
    private var daysView = NSView()
    private var journalText = NSTextView()
    private let writeTodayButton = NSButton()

    // Detail drill-down
    private var detailView = NSView()
    private var detailText = NSTextView()
    private var detailPath: String?

    // Chat mode
    private var chatView = NSView()
    private var transcript = NSTextView()
    private let composer = NSTextField()
    private let sendButton = NSButton()
    private let sessionPopup = NSPopUpButton()
    private var lastComposerText = ""
    // Right rail (Gemini-style): the files this conversation is about.
    private let railStack = NSStackView()
    private var railPaths: [String] = []

    private var keyMonitor: Any?

    // MARK: layout

    override func loadView() {
        let root = NSStackView()
        root.orientation = .vertical
        root.alignment = .leading
        root.spacing = 8
        root.edgeInsets = NSEdgeInsets(top: 12, left: 12, bottom: 8, right: 12)
        root.translatesAutoresizingMaskIntoConstraints = false

        // Top row: modes + scoped search + gear
        segmented.target = self
        segmented.action = #selector(modeChanged)
        segmented.selectedSegment = 0

        searchField.placeholderString = "Search files…"
        searchField.target = self
        searchField.action = #selector(searchSubmitted)
        searchField.setContentHuggingPriority(.defaultLow, for: .horizontal)

        gearButton.image = NSImage(systemSymbolName: "gearshape", accessibilityDescription: "Menu")
        gearButton.bezelStyle = .texturedRounded
        gearButton.target = self
        gearButton.action = #selector(showGearMenu)

        let topRow = NSStackView(views: [segmented, searchField, gearButton])
        topRow.orientation = .horizontal
        topRow.spacing = 8

        contentContainer.translatesAutoresizingMaskIntoConstraints = false
        buildFilesView()
        buildDaysView()
        buildChatView()
        buildDetailView()

        // Status row (NN/g #1: always-on system status)
        spinner.style = .spinning
        spinner.controlSize = .small
        spinner.isDisplayedWhenStopped = false
        statusLabel.font = .systemFont(ofSize: 11)
        statusLabel.textColor = .secondaryLabelColor
        statusLabel.lineBreakMode = .byTruncatingTail
        let statusRow = NSStackView(views: [spinner, statusLabel])
        statusRow.orientation = .horizontal
        statusRow.spacing = 6

        root.addArrangedSubview(topRow)
        root.addArrangedSubview(contentContainer)
        root.addArrangedSubview(statusRow)
        for sub in [topRow, contentContainer, statusRow] {
            sub.widthAnchor.constraint(equalTo: root.widthAnchor, constant: -24).isActive = true
        }
        contentContainer.heightAnchor.constraint(equalToConstant: 470).isActive = true

        let container = NSView()
        container.addSubview(root)
        NSLayoutConstraint.activate([
            root.topAnchor.constraint(equalTo: container.topAnchor),
            root.bottomAnchor.constraint(equalTo: container.bottomAnchor),
            root.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            root.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            container.widthAnchor.constraint(equalToConstant: 640),
        ])

        // Synthwave: black stage, neon accents, glow on the signal elements.
        container.wantsLayer = true
        container.layer?.backgroundColor = Neon.bg.cgColor
        segmented.selectedSegmentBezelColor = Neon.pink
        statusLabel.textColor = Neon.cyan
        Neon.glow(statusLabel, Neon.cyan, radius: 6, opacity: 0.7)
        Neon.glow(searchField, Neon.cyan, radius: 7, opacity: 0.35)
        Neon.glow(composer, Neon.pink, radius: 7, opacity: 0.35)
        sendButton.bezelColor = Neon.pink
        revealAllButton.contentTintColor = Neon.purple
        writeTodayButton.contentTintColor = Neon.pink
        gearButton.contentTintColor = Neon.pink
        journalText.backgroundColor = Neon.panel
        journalText.textColor = Neon.text
        journalText.insertionPointColor = Neon.pink
        transcript.backgroundColor = Neon.panel
        transcript.textColor = Neon.text

        view = container

        showMode(.files)
        Backend.info { [weak self] info in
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

    private func buildFilesView() {
        filesStack.orientation = .vertical
        filesStack.alignment = .leading
        filesStack.spacing = 2
        filesStack.translatesAutoresizingMaskIntoConstraints = false
        filesScroll = NSScrollView()
        filesScroll.hasVerticalScroller = true
        filesScroll.drawsBackground = false
        filesScroll.documentView = filesStack
        filesStack.widthAnchor.constraint(equalTo: filesScroll.widthAnchor).isActive = true

        revealAllButton.title = "Reveal all in Finder"
        revealAllButton.bezelStyle = .rounded
        revealAllButton.controlSize = .small
        revealAllButton.target = self
        revealAllButton.action = #selector(revealAll)

        let wrapper = NSStackView(views: [revealAllButton, filesScroll])
        wrapper.orientation = .vertical
        wrapper.alignment = .leading
        wrapper.spacing = 6
        filesScroll.widthAnchor.constraint(equalTo: wrapper.widthAnchor).isActive = true
        pinToContainer(wrapper)
        wrapper.identifier = NSUserInterfaceItemIdentifier("files")
    }

    private func buildDaysView() {
        daysListStack.orientation = .vertical
        daysListStack.alignment = .leading
        daysListStack.spacing = 2
        daysListStack.translatesAutoresizingMaskIntoConstraints = false
        let listScroll = NSScrollView()
        listScroll.hasVerticalScroller = true
        listScroll.drawsBackground = false
        listScroll.documentView = daysListStack
        listScroll.translatesAutoresizingMaskIntoConstraints = false
        listScroll.widthAnchor.constraint(equalToConstant: 140).isActive = true
        daysListStack.widthAnchor.constraint(equalTo: listScroll.widthAnchor).isActive = true

        let readerScroll = NSTextView.scrollableTextView()
        journalText = readerScroll.documentView as! NSTextView
        journalText.isEditable = false
        journalText.font = .systemFont(ofSize: 13)
        journalText.textContainerInset = NSSize(width: 8, height: 8)

        writeTodayButton.title = "Write today's journal now"
        writeTodayButton.bezelStyle = .rounded
        writeTodayButton.target = self
        writeTodayButton.action = #selector(writeTodayJournal)

        let right = NSStackView(views: [writeTodayButton, readerScroll])
        right.orientation = .vertical
        right.alignment = .leading
        right.spacing = 6
        readerScroll.widthAnchor.constraint(equalTo: right.widthAnchor).isActive = true

        let split = NSStackView(views: [listScroll, right])
        split.orientation = .horizontal
        split.alignment = .top
        split.spacing = 10
        daysView = split
        pinToContainer(split)
    }

    private func buildChatView() {
        let transcriptScroll = NSTextView.scrollableTextView()
        transcript = transcriptScroll.documentView as! NSTextView
        transcript.isEditable = false
        transcript.font = .systemFont(ofSize: 13)
        transcript.textContainerInset = NSSize(width: 8, height: 8)

        sessionPopup.target = self
        sessionPopup.action = #selector(sessionChanged)

        composer.placeholderString = "Ask or tell me anything — I remember…"
        composer.target = self
        composer.action = #selector(sendMessage)
        composer.setContentHuggingPriority(.defaultLow, for: .horizontal)

        sendButton.title = "Send"
        sendButton.bezelStyle = .rounded
        sendButton.keyEquivalent = ""
        sendButton.target = self
        sendButton.action = #selector(sendMessage)

        let composerRow = NSStackView(views: [composer, sendButton])
        composerRow.orientation = .horizontal
        composerRow.spacing = 6

        let column = NSStackView(views: [sessionPopup, transcriptScroll, composerRow])
        column.orientation = .vertical
        column.alignment = .leading
        column.spacing = 6
        transcriptScroll.widthAnchor.constraint(equalTo: column.widthAnchor).isActive = true
        composerRow.widthAnchor.constraint(equalTo: column.widthAnchor).isActive = true

        // Right rail: source cards for the files under discussion, updated
        // as each grounded reply arrives (Gemini-style sources panel).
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
        column.setContentHuggingPriority(.defaultLow, for: .horizontal)
        chatView = split
        pinToContainer(split)
    }

    private func upsertRailCard(path: String, name: String, summary: String) {
        if railPaths.contains(path) { return }
        railPaths.insert(path, at: 0)
        let card = ResultRow(path: path, title: name, subtitle: summary,
                             exists: FileManager.default.fileExists(atPath: path))
        card.onSelect = { [weak self] selected in self?.showDetail(selected) }
        railStack.insertArrangedSubview(card, at: 0)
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
        column.spacing = 6
        buttonRow.widthAnchor.constraint(equalTo: column.widthAnchor).isActive = true
        scroll.widthAnchor.constraint(equalTo: column.widthAnchor).isActive = true
        detailView = column
        pinToContainer(column)
    }

    // MARK: mode switching

    @objc private func modeChanged() {
        showMode(Mode(rawValue: segmented.selectedSegment) ?? .files)
    }

    func showMode(_ newMode: Mode) {
        mode = newMode
        segmented.selectedSegment = newMode.rawValue
        for sub in contentContainer.subviews { sub.isHidden = true }
        switch newMode {
        case .files:
            contentContainer.subviews.first?.isHidden = false
            searchField.placeholderString = "Search files…"
            if currentPaths.isEmpty { runSearch() }
            view.window?.makeFirstResponder(searchField)
        case .days:
            daysView.isHidden = false
            searchField.placeholderString = "Filter days…"
            reloadDays(filter: searchField.stringValue)
        case .chat:
            chatView.isHidden = false
            searchField.placeholderString = "Search files…  (chat lives below)"
            reloadSessions()
            view.window?.makeFirstResponder(composer)
        }
    }

    @objc private func searchSubmitted() {
        switch mode {
        case .files: runSearch()
        case .days: reloadDays(filter: searchField.stringValue)
        case .chat: runSearch(switchToFiles: true)
        }
    }

    // MARK: status

    private func setStatus(_ text: String, busy: Bool = false) {
        statusLabel.stringValue = text
        if busy { spinner.startAnimation(nil) } else { spinner.stopAnimation(nil) }
    }

    // MARK: files mode

    @objc func runSearch(switchToFiles: Bool = false) {
        if switchToFiles { showMode(.files) }
        let query = searchField.stringValue
        setStatus(query.isEmpty ? "loading recent…" : "searching…", busy: true)
        Backend.search(query) { [weak self] response, error in
            self?.renderFiles(response: response, error: error)
        }
    }

    private func renderFiles(response: FMResponse?, error: String?) {
        filesStack.arrangedSubviews.forEach { $0.removeFromSuperview() }
        currentPaths = []
        guard let response = response else {
            setStatus("search failed — \(error?.prefix(80) ?? "unknown"); ⚙ → Doctor", busy: false)
            return
        }
        let fm = FileManager.default
        for entry in response.entries {
            let exists = fm.fileExists(atPath: entry.file_path)
            let subtitle = [entry.summary, entry.why, (entry.saved_at ?? "").isEmpty ? nil : String(entry.saved_at!.prefix(10))]
                .compactMap { $0 }.first { !$0.isEmpty } ?? ""
            let row = ResultRow(
                path: entry.file_path,
                title: (entry.file_path as NSString).lastPathComponent,
                subtitle: subtitle, exists: exists
            )
            row.onSelect = { [weak self] path in self?.showDetail(path) }
            filesStack.addArrangedSubview(row)
            if exists { currentPaths.append(entry.file_path) }
        }
        for file in response.files ?? [] {
            let exists = fm.fileExists(atPath: file.file_path)
            let row = ResultRow(
                path: file.file_path,
                title: (file.file_path as NSString).lastPathComponent,
                subtitle: "indexed — not yet remembered", exists: exists
            )
            row.onSelect = { [weak self] path in self?.showDetail(path) }
            filesStack.addArrangedSubview(row)
            if exists { currentPaths.append(file.file_path) }
        }
        let total = response.entries.count + (response.files?.count ?? 0)
        if total == 0 {
            setStatus("nothing found — try Chat: “banking screenshots last week”", busy: false)
        } else {
            setStatus("\(total) result(s) · double-click opens · Finder reveals", busy: false)
        }
    }

    @objc func revealAll() {
        let urls = currentPaths.prefix(25).map { URL(fileURLWithPath: $0) }
        guard !urls.isEmpty else { return }
        NSWorkspace.shared.activateFileViewerSelecting(Array(urls))
    }

    // MARK: detail drill-down (NN/g: recognition — when, what, why, and how
    // it maps to the bigger project/goal, all one click deep)

    func showDetail(_ path: String) {
        detailPath = path
        for sub in contentContainer.subviews { sub.isHidden = true }
        detailView.isHidden = false
        setStatus("loading details…", busy: true)
        detailText.string = ""
        Backend.view(path) { [weak self] response, error in
            guard let self = self else { return }
            guard let response = response else {
                // NN/g error recovery: the pane itself explains and offers retry.
                let out = NSMutableAttributedString()
                out.append(self.attr("Couldn't load details\n\n", Neon.pink, size: 15, bold: true))
                out.append(self.attr("\(path)\n\n", Neon.dim, size: 11))
                out.append(self.attr(error ?? "unknown error", Neon.text, size: 12))
                out.append(self.attr("\n\nClick the row again to retry, or run Doctor from ⚙.",
                                     Neon.dim, size: 12))
                self.detailText.textStorage?.setAttributedString(out)
                self.setStatus("details failed", busy: false)
                return
            }
            self.detailText.textStorage?.setAttributedString(self.renderDetail(response))
            self.setStatus("details · ← Back returns to results", busy: false)
        }
    }

    private func attr(_ text: String, _ color: NSColor, size: CGFloat = 13,
                      bold: Bool = false) -> NSAttributedString {
        NSAttributedString(string: text, attributes: [
            .foregroundColor: color,
            .font: bold ? NSFont.boldSystemFont(ofSize: size) : NSFont.systemFont(ofSize: size),
        ])
    }

    private func renderDetail(_ response: FMViewResponse) -> NSAttributedString {
        let out = NSMutableAttributedString()
        let name = (response.file_path as NSString).lastPathComponent
        out.append(attr("\(name)\n", Neon.cyan, size: 18, bold: true))
        out.append(attr("\(response.file_path)\n\n", Neon.dim, size: 11))

        // Large preview when the file is an image.
        let ext = (response.file_path as NSString).pathExtension.lowercased()
        if ["png", "jpg", "jpeg", "gif", "heic", "webp", "tiff", "bmp"].contains(ext),
           let img = NSImage(contentsOfFile: response.file_path) {
            let attachment = NSTextAttachment()
            attachment.image = img
            let maxW: CGFloat = 460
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
            let project = (latest.linked_to?.isEmpty == false) ? latest.linked_to! : projectLabel(latest)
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
                let from = relation.from ?? "?"
                let to = relation.to ?? "?"
                out.append(attr("⌁ ", Neon.pink, size: 12))
                out.append(attr("\(from) ", Neon.text, size: 12))
                out.append(attr("—\(relation.relation)→ ", Neon.purple, size: 12))
                out.append(attr("\(to)\n", Neon.text, size: 12))
            }
        }
        return out
    }

    private func projectLabel(_ entry: FMEntry) -> String {
        if let tags = entry.tags, let first = tags.split(separator: ",").first, !first.isEmpty {
            return String(first)
        }
        return "misc"
    }

    @objc private func detailBack() {
        detailPath = nil
        showMode(.files)
    }

    @objc private func detailOpen() {
        guard let path = detailPath else { return }
        NSWorkspace.shared.open(URL(fileURLWithPath: path))
    }

    @objc private func detailReveal() {
        guard let path = detailPath else { return }
        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
    }

    // MARK: days mode

    private func journalFiles() -> [URL] {
        guard let base = baseDir else { return [] }
        let dir = base.appendingPathComponent("journal")
        let urls = (try? FileManager.default.contentsOfDirectory(
            at: dir, includingPropertiesForKeys: nil)) ?? []
        return urls.filter { $0.pathExtension == "md" }
            .sorted { $0.lastPathComponent > $1.lastPathComponent }
    }

    private func reloadDays(filter: String) {
        daysListStack.arrangedSubviews.forEach { $0.removeFromSuperview() }
        let files = journalFiles()
        let needle = filter.lowercased()
        var shown = 0
        let today = ISO8601DateFormatter.string(
            from: Date(), timeZone: .current,
            formatOptions: [.withFullDate, .withDashSeparatorInDate]
        )
        writeTodayButton.isHidden = files.contains { $0.lastPathComponent == "\(today).md" }
        for url in files {
            let day = url.deletingPathExtension().lastPathComponent
            if !needle.isEmpty {
                let content = (try? String(contentsOf: url, encoding: .utf8)) ?? ""
                if !day.contains(needle) && !content.lowercased().contains(needle) { continue }
            }
            shown += 1
            let title = day == today ? "Today" : day
            let button = NSButton(title: title, target: self, action: #selector(dayPicked(_:)))
            button.bezelStyle = .inline
            button.contentTintColor = day == today ? Neon.pink : Neon.cyan
            button.identifier = NSUserInterfaceItemIdentifier(url.path)
            daysListStack.addArrangedSubview(button)
        }
        if files.isEmpty {
            journalText.string = "No journals yet.\n\nThe journal writes itself every " +
                "evening from what your computer saw — or write today's now with the button above."
            writeTodayButton.isHidden = false
            setStatus("journal not written yet", busy: false)
        } else {
            if let first = files.first { showJournal(url: first) }
            setStatus("\(shown) day(s)", busy: false)
        }
    }

    @objc private func dayPicked(_ sender: NSButton) {
        guard let path = sender.identifier?.rawValue else { return }
        showJournal(url: URL(fileURLWithPath: path))
    }

    private func showJournal(url: URL) {
        let raw = (try? String(contentsOf: url, encoding: .utf8))
            ?? "Could not read \(url.lastPathComponent)"
        journalText.textStorage?.setAttributedString(renderJournal(raw))
        journalText.scrollToBeginningOfDocument(nil)
    }

    /// Capsule renderer: neon-styled headings, and ![capture](path) markers
    /// become real inline images so the journal SHOWS what it's talking
    /// about while it talks about it.
    private func renderJournal(_ raw: String) -> NSAttributedString {
        let out = NSMutableAttributedString()
        for line in raw.components(separatedBy: "\n") {
            if line.hasPrefix("![capture](") && line.hasSuffix(")") {
                let path = String(line.dropFirst("![capture](".count).dropLast(1))
                if let img = NSImage(contentsOfFile: path) {
                    let attachment = NSTextAttachment()
                    attachment.image = img
                    let maxW: CGFloat = 440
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
            if let error = error {
                self.setStatus("journal failed — \(error.prefix(70))", busy: false)
            } else {
                self.setStatus("journal written", busy: false)
                self.reloadDays(filter: "")
            }
        }
    }

    // MARK: chat mode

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
            transcript.string = "Ask me what you did, what a file was for, or just talk.\n" +
                "I remember your files, your days, and what you tell me.\n\n" +
                "Try: “what did I work on today?”"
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

    @objc private func sendMessage() {
        let message = composer.stringValue.trimmingCharacters(in: .whitespaces)
        guard !message.isEmpty else { return }
        lastComposerText = message
        composer.stringValue = ""
        composer.isEnabled = false
        sendButton.isEnabled = false
        appendChat("you: ", color: Neon.pink)
        appendChat("\(message)\n")
        setStatus("thinking…", busy: true)
        Backend.chat(message) { [weak self] response, error in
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

    private func appendChat(_ text: String, color: NSColor = Neon.text) {
        transcript.textStorage?.append(NSAttributedString(
            string: text,
            attributes: [.font: NSFont.systemFont(ofSize: 13),
                         .foregroundColor: color]
        ))
        transcript.scrollToEndOfDocument(nil)
    }

    // MARK: gear menu

    @objc private func showGearMenu() {
        let menu = NSMenu()
        menu.addItem(withTitle: "Run Doctor", action: #selector(runDoctor), keyEquivalent: "")
        menu.addItem(withTitle: "Reveal Memory Folder", action: #selector(revealBaseDir), keyEquivalent: "")
        menu.addItem(withTitle: "Privacy Statement", action: #selector(openPrivacy), keyEquivalent: "")
        menu.addItem(NSMenuItem.separator())
        menu.addItem(withTitle: "Quit FileMemoryBar", action: #selector(NSApplication.terminate(_:)), keyEquivalent: "q")
        for item in menu.items where item.action != #selector(NSApplication.terminate(_:)) {
            item.target = self
        }
        menu.popUp(positioning: nil, at: NSPoint(x: 0, y: gearButton.bounds.height), in: gearButton)
    }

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
        let local = Backend.projectDir.appendingPathComponent("docs/PRIVACY.md")
        NSWorkspace.shared.open(local)
    }

    // MARK: keyboard (NN/g #7: efficiency)

    override func viewDidAppear() {
        super.viewDidAppear()
        if mode == .files { view.window?.makeFirstResponder(searchField) }
        keyMonitor = NSEvent.addLocalMonitorForEvents(matching: .keyDown) { [weak self] event in
            guard let self = self else { return event }
            if event.modifierFlags.contains(.command),
               let number = Int(event.charactersIgnoringModifiers ?? ""),
               (1...3).contains(number) {
                self.showMode(Mode(rawValue: number - 1) ?? .files)
                return nil
            }
            if event.keyCode == 53 {  // Esc closes the window (user freedom)
                gAppDelegate?.closeMain()
                return nil
            }
            // ↑ in an empty composer recalls the last message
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
}

// MARK: - App delegate

final class AppDelegate: NSObject, NSApplicationDelegate {
    private var statusItem: NSStatusItem!
    private var window: NSWindow?

    func applicationDidFinishLaunching(_ notification: Notification) {
        gAppDelegate = self
        NSApp.setActivationPolicy(.accessory)
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        if let button = statusItem.button {
            // Brand icon (neon magnifier, alpha-processed); SF symbol fallback.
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
        if window == nil {
            // Native, movable window — not a corner-anchored popover.
            let w = NSWindow(contentViewController: MainViewController())
            w.title = "File Memory"
            w.styleMask = [.titled, .closable, .miniaturizable, .fullSizeContentView]
            w.titleVisibility = .hidden
            w.titlebarAppearsTransparent = true
            w.isMovableByWindowBackground = true
            w.backgroundColor = Neon.bg
            w.isReleasedWhenClosed = false
            w.appearance = NSAppearance(named: .darkAqua)
            window = w
        }
        // Opens dead-center every time, then moves like any native window.
        window!.center()
        NSApp.activate(ignoringOtherApps: true)
        window!.makeKeyAndOrderFront(nil)
    }

    func closeMain() { window?.orderOut(nil) }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.run()
