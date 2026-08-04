// FileMemoryBar — menu bar front-end for file_memory.
// Single-file AppKit app compiled with swiftc (no Xcode project).
// Thin UI: all search/ask logic lives in the python CLI's --json interface.

import AppKit
import Foundation

// MARK: - Backend bridge

struct FMEntry: Decodable {
    let id: Int?
    let file_path: String
    let summary: String?
    let why: String?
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

enum Backend {
    // <project>/bar/FileMemoryBar.app -> <project>
    static var projectDir: URL {
        URL(fileURLWithPath: Bundle.main.bundlePath)
            .deletingLastPathComponent()
            .deletingLastPathComponent()
    }

    static func run(_ command: String, query: String, completion: @escaping (FMResponse?, String?) -> Void) {
        DispatchQueue.global(qos: .userInitiated).async {
            let process = Process()
            process.executableURL = URL(fileURLWithPath: "/usr/bin/python3")
            process.arguments = [
                projectDir.appendingPathComponent("file_memory.py").path,
                command, query, "--json", "--limit", "40",
            ]
            process.currentDirectoryURL = projectDir
            let out = Pipe(), err = Pipe()
            process.standardOutput = out
            process.standardError = err
            do {
                try process.run()
            } catch {
                DispatchQueue.main.async { completion(nil, "launch failed: \(error.localizedDescription)") }
                return
            }
            let data = out.fileHandleForReading.readDataToEndOfFile()
            let errData = err.fileHandleForReading.readDataToEndOfFile()
            process.waitUntilExit()
            let response = try? JSONDecoder().decode(FMResponse.self, from: data)
            let errText = response == nil
                ? String(data: errData.isEmpty ? data : errData, encoding: .utf8)
                : nil
            DispatchQueue.main.async { completion(response, errText) }
        }
    }
}

// MARK: - Result row

final class ResultRow: NSStackView {
    let path: String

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
        let name = NSTextField(labelWithString: title)
        name.font = .systemFont(ofSize: 13, weight: .semibold)
        name.textColor = exists ? .labelColor : .tertiaryLabelColor
        name.lineBreakMode = .byTruncatingMiddle
        let sub = NSTextField(labelWithString: subtitle)
        sub.font = .systemFont(ofSize: 11)
        sub.textColor = .secondaryLabelColor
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
        addArrangedSubview(reveal)

        let click = NSClickGestureRecognizer(target: self, action: #selector(openFile))
        click.numberOfClicksRequired = 2
        addGestureRecognizer(click)
    }

    required init?(coder: NSCoder) { fatalError("unused") }

    @objc func openFile() {
        NSWorkspace.shared.open(URL(fileURLWithPath: path))
    }

    @objc func revealInFinder() {
        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
    }
}

// MARK: - Main view controller

final class SearchViewController: NSViewController, NSSearchFieldDelegate {
    private let searchField = NSSearchField()
    private let askField = NSTextField()
    private let resultsStack = NSStackView()
    private let statusLabel = NSTextField(labelWithString: "")
    private let transcript = NSTextView()
    private var currentPaths: [String] = []

    override func loadView() {
        let root = NSStackView()
        root.orientation = .vertical
        root.alignment = .leading
        root.spacing = 8
        root.edgeInsets = NSEdgeInsets(top: 12, left: 12, bottom: 10, right: 12)
        root.translatesAutoresizingMaskIntoConstraints = false

        searchField.placeholderString = "Search files…  (Enter)"
        searchField.delegate = self
        searchField.target = self
        searchField.action = #selector(runSearch)
        searchField.translatesAutoresizingMaskIntoConstraints = false

        askField.placeholderString = "Ask: what did I do today…"
        askField.target = self
        askField.action = #selector(runAsk)
        let askButton = NSButton(title: "Ask", target: self, action: #selector(runAsk))
        askButton.bezelStyle = .rounded
        let askRow = NSStackView(views: [askField, askButton])
        askRow.orientation = .horizontal
        askRow.spacing = 6
        askField.setContentHuggingPriority(.defaultLow, for: .horizontal)

        statusLabel.font = .systemFont(ofSize: 11)
        statusLabel.textColor = .secondaryLabelColor

        let revealAll = NSButton(title: "Reveal all in Finder", target: self, action: #selector(revealAll))
        revealAll.bezelStyle = .rounded
        revealAll.controlSize = .small
        let statusRow = NSStackView(views: [statusLabel, NSView(), revealAll])
        statusRow.orientation = .horizontal

        resultsStack.orientation = .vertical
        resultsStack.alignment = .leading
        resultsStack.spacing = 2
        resultsStack.translatesAutoresizingMaskIntoConstraints = false
        let resultsScroll = NSScrollView()
        resultsScroll.hasVerticalScroller = true
        resultsScroll.drawsBackground = false
        resultsScroll.documentView = resultsStack
        resultsScroll.translatesAutoresizingMaskIntoConstraints = false
        resultsStack.widthAnchor.constraint(equalTo: resultsScroll.widthAnchor).isActive = true

        transcript.isEditable = false
        transcript.font = .monospacedSystemFont(ofSize: 11, weight: .regular)
        transcript.drawsBackground = false
        let transcriptScroll = NSScrollView()
        transcriptScroll.hasVerticalScroller = true
        transcriptScroll.drawsBackground = false
        transcriptScroll.documentView = transcript
        transcriptScroll.translatesAutoresizingMaskIntoConstraints = false
        transcript.autoresizingMask = [.width]

        let quit = NSButton(title: "Quit", target: NSApp, action: #selector(NSApplication.terminate(_:)))
        quit.bezelStyle = .inline
        quit.controlSize = .small

        [searchField, askRow, statusRow, resultsScroll, transcriptScroll, quit].forEach {
            root.addArrangedSubview($0)
        }
        for sub in [searchField, askRow, statusRow, resultsScroll, transcriptScroll] {
            sub.widthAnchor.constraint(equalTo: root.widthAnchor, constant: -24).isActive = true
        }
        resultsScroll.heightAnchor.constraint(equalToConstant: 360).isActive = true
        transcriptScroll.heightAnchor.constraint(equalToConstant: 130).isActive = true

        let container = NSView()
        container.addSubview(root)
        NSLayoutConstraint.activate([
            root.topAnchor.constraint(equalTo: container.topAnchor),
            root.bottomAnchor.constraint(equalTo: container.bottomAnchor),
            root.leadingAnchor.constraint(equalTo: container.leadingAnchor),
            root.trailingAnchor.constraint(equalTo: container.trailingAnchor),
            container.widthAnchor.constraint(equalToConstant: 620),
        ])
        view = container
    }

    override func viewDidAppear() {
        super.viewDidAppear()
        view.window?.makeFirstResponder(searchField)
        if currentPaths.isEmpty { runSearch() }
    }

    @objc func runSearch() {
        let query = searchField.stringValue
        statusLabel.stringValue = "Searching…"
        Backend.run("search", query: query) { [weak self] response, error in
            self?.render(response: response, error: error, query: query, fromAsk: false)
        }
    }

    @objc func runAsk() {
        let query = askField.stringValue.trimmingCharacters(in: .whitespaces)
        guard !query.isEmpty else { return }
        statusLabel.stringValue = "Asking…"
        appendTranscript("you: \(query)\n")
        Backend.run("ask", query: query) { [weak self] response, error in
            self?.render(response: response, error: error, query: query, fromAsk: true)
        }
    }

    @objc func revealAll() {
        let urls = currentPaths.prefix(25).map { URL(fileURLWithPath: $0) }
        guard !urls.isEmpty else { return }
        NSWorkspace.shared.activateFileViewerSelecting(Array(urls))
    }

    private func render(response: FMResponse?, error: String?, query: String, fromAsk: Bool) {
        resultsStack.arrangedSubviews.forEach { $0.removeFromSuperview() }
        currentPaths = []
        guard let response = response else {
            statusLabel.stringValue = "backend error"
            appendTranscript("error: \(error ?? "unknown")\n")
            return
        }

        let fm = FileManager.default
        for entry in response.entries {
            let exists = fm.fileExists(atPath: entry.file_path)
            let name = (entry.file_path as NSString).lastPathComponent
            let subtitle = entry.summary ?? ""
            resultsStack.addArrangedSubview(
                ResultRow(path: entry.file_path, title: name, subtitle: subtitle, exists: exists)
            )
            if exists { currentPaths.append(entry.file_path) }
        }
        for file in response.files ?? [] {
            let exists = fm.fileExists(atPath: file.file_path)
            let name = (file.file_path as NSString).lastPathComponent
            resultsStack.addArrangedSubview(
                ResultRow(path: file.file_path, title: name, subtitle: "(not remembered)", exists: exists)
            )
            if exists { currentPaths.append(file.file_path) }
        }

        let total = response.entries.count + (response.files?.count ?? 0)
        statusLabel.stringValue = "\(total) result(s)"
        if fromAsk {
            var answer = "memory: \(response.entries.count) item(s)"
            if let window = response.window, let start = window.first ?? nil {
                answer += "  [window \(String(start.prefix(10)))…]"
            }
            answer += "\n"
            for entry in response.entries.prefix(6) {
                let name = (entry.file_path as NSString).lastPathComponent
                answer += "  • \(name) — \(entry.summary ?? "")\n"
                if let why = entry.why, !why.isEmpty {
                    answer += "    why: \(why)\n"
                }
            }
            if response.entries.isEmpty { answer += "  (nothing matched)\n" }
            appendTranscript(answer)
        }
    }

    private func appendTranscript(_ text: String) {
        transcript.textStorage?.append(
            NSAttributedString(
                string: text,
                attributes: [
                    .font: NSFont.monospacedSystemFont(ofSize: 11, weight: .regular),
                    .foregroundColor: NSColor.labelColor,
                ]
            )
        )
        transcript.scrollToEndOfDocument(nil)
    }

    func controlTextDidEndEditing(_ obj: Notification) {}
}

// MARK: - App delegate

final class AppDelegate: NSObject, NSApplicationDelegate {
    private var statusItem: NSStatusItem!
    private let popover = NSPopover()

    func applicationDidFinishLaunching(_ notification: Notification) {
        NSApp.setActivationPolicy(.accessory)
        statusItem = NSStatusBar.system.statusItem(withLength: NSStatusItem.squareLength)
        if let button = statusItem.button {
            button.image = NSImage(
                systemSymbolName: "doc.text.magnifyingglass",
                accessibilityDescription: "File Memory"
            )
            button.action = #selector(togglePopover)
            button.target = self
        }
        popover.contentViewController = SearchViewController()
        popover.behavior = .transient
    }

    @objc func togglePopover() {
        guard let button = statusItem.button else { return }
        if popover.isShown {
            popover.performClose(nil)
        } else {
            popover.show(relativeTo: button.bounds, of: button, preferredEdge: .minY)
            popover.contentViewController?.view.window?.makeKey()
            NSApp.activate(ignoringOtherApps: true)
        }
    }
}

let app = NSApplication.shared
let delegate = AppDelegate()
app.delegate = delegate
app.run()
