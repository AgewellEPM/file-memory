import AppKit
import AVFoundation
import Darwin
import Foundation
import ServiceManagement

extension MainViewController {
    // MARK: Files mode + Finder-grade toolbar

    private func toolbarButton(symbol: String, tip: String, action: Selector) -> NSButton {
        let button = NSButton()
        button.image = NSImage(systemSymbolName: symbol, accessibilityDescription: tip)
        button.bezelStyle = .texturedRounded
        button.toolTip = tip
        button.target = self
        button.action = action
        button.contentTintColor = Neon.dim
        return button
    }

    func buildFilesView() {
        // Native NSTableView — Finder's own list control. Real selection,
        // keyboard nav, reliable clicks, smooth scrolling.
        let column = NSTableColumn(identifier: NSUserInterfaceItemIdentifier("main"))
        column.resizingMask = .autoresizingMask
        filesTable.addTableColumn(column)
        filesTable.headerView = nil
        filesTable.backgroundColor = .clear
        filesTable.rowHeight = 56
        filesTable.intercellSpacing = NSSize(width: 0, height: 2)
        filesTable.selectionHighlightStyle = .regular
        filesTable.style = .inset
        filesTable.dataSource = self
        filesTable.delegate = self
        filesTable.target = self
        filesTable.doubleAction = #selector(tableDoubleClicked)
        filesTable.usesAutomaticRowHeights = false

        // Right-click menu carries the actions that used to be toolbar buttons.
        let menu = NSMenu()
        func add(_ title: String, _ selector: Selector) {
            let item = NSMenuItem(title: title, action: selector, keyEquivalent: "")
            item.target = self
            menu.addItem(item)
        }
        add("Why Is This Here?", #selector(ctxExplain))
        add("Show Details", #selector(ctxDetails))
        add("Quick Look", #selector(ctxQuickLook))
        add("Open", #selector(ctxOpen))
        add("Reveal in Finder", #selector(ctxReveal))
        menu.addItem(.separator())
        add("Rename…", #selector(ctxRename))
        add("Move To…", #selector(ctxMove))
        add("Duplicate", #selector(ctxDuplicate))
        add("New Folder…", #selector(ctxNewFolder))
        add("Move to Trash…", #selector(ctxTrash))
        add("Undo Last File Action", #selector(undoLastFileAction))
        menu.addItem(.separator())
        add("Edit Tags…", #selector(ctxEditTags))
        add("Share…", #selector(ctxShare))
        add("Copy Path", #selector(ctxCopyPath))
        filesTable.menu = menu

        let tableScroll = NSScrollView()
        tableScroll.hasVerticalScroller = true
        tableScroll.drawsBackground = false
        tableScroll.documentView = filesTable
        tableScroll.translatesAutoresizingMaskIntoConstraints = false

        let answerTitle = NSTextField(labelWithString: "🧠  CAPTAIN RESEARCH")
        answerTitle.font = .boldSystemFont(ofSize: 11)
        answerTitle.textColor = Neon.cyan
        researchSpinner.style = .spinning
        researchSpinner.controlSize = .small
        researchSpinner.isDisplayedWhenStopped = false
        researchSpinner.contentFilters = []
        let answerHint = NSTextField(labelWithString: "Grounded in the clickable local files below")
        answerHint.font = .systemFont(ofSize: 10)
        answerHint.textColor = Neon.dim
        let answerHeader = NSStackView(views: [answerTitle, researchSpinner, NSView(), answerHint])
        answerHeader.orientation = .horizontal
        answerHeader.alignment = .centerY

        let answerScroll = NSTextView.scrollableTextView()
        researchText = answerScroll.documentView as! NSTextView
        researchText.isEditable = false
        researchText.isSelectable = true
        researchText.backgroundColor = .clear
        researchText.textColor = Neon.text
        researchText.font = .systemFont(ofSize: 13)
        researchText.textContainerInset = NSSize(width: 8, height: 8)
        researchText.linkTextAttributes = [
            .foregroundColor: Neon.cyan,
            .underlineStyle: NSUnderlineStyle.single.rawValue,
        ]
        answerScroll.drawsBackground = false
        answerScroll.hasVerticalScroller = true
        answerScroll.borderType = .noBorder
        answerScroll.heightAnchor.constraint(equalToConstant: 245).isActive = true

        researchPanel.orientation = .vertical
        researchPanel.alignment = .leading
        researchPanel.spacing = 4
        researchPanel.addArrangedSubview(answerHeader)
        researchPanel.addArrangedSubview(answerScroll)
        coupleWidthToViewport(answerHeader, researchPanel)
        coupleWidthToViewport(answerScroll, researchPanel)
        researchPanel.isHidden = true

        let promptGlyph = NSTextField(labelWithString: "›")
        promptGlyph.font = .monospacedSystemFont(ofSize: 20, weight: .bold)
        promptGlyph.textColor = Neon.cyan
        researchComposer.placeholderString = "Ask a follow-up about these grounded files…"
        researchComposer.font = .systemFont(ofSize: 12)
        researchComposer.textColor = Neon.text
        researchComposer.backgroundColor = Neon.panel.withAlphaComponent(0.35)
        researchComposer.focusRingType = .none
        researchComposer.bezelStyle = .roundedBezel
        researchComposer.target = self
        researchComposer.action = #selector(researchFollowupSubmitted)
        researchAskButton.title = "Ask"
        researchAskButton.bezelStyle = .rounded
        researchAskButton.contentTintColor = Neon.cyan
        researchAskButton.target = self
        researchAskButton.action = #selector(researchFollowupSubmitted)
        researchComposerRow.orientation = .horizontal
        researchComposerRow.alignment = .centerY
        researchComposerRow.spacing = 7
        researchComposerRow.addArrangedSubview(promptGlyph)
        researchComposerRow.addArrangedSubview(researchComposer)
        researchComposerRow.addArrangedSubview(researchAskButton)
        researchComposer.setContentHuggingPriority(.defaultLow, for: .horizontal)
        researchComposerRow.isHidden = true

        let filesColumn = NSStackView(views: [researchPanel, tableScroll, researchComposerRow])
        filesColumn.orientation = .vertical
        filesColumn.alignment = .leading
        filesColumn.spacing = 10
        coupleWidthToViewport(researchPanel, filesColumn)
        coupleWidthToViewport(tableScroll, filesColumn)
        coupleWidthToViewport(researchComposerRow, filesColumn)
        tableScroll.setContentHuggingPriority(.defaultLow, for: .vertical)
        filesView = filesColumn
        pinToContainer(filesColumn)
    }

    // MARK: NSTableView data source / delegate

    func numberOfRows(in tableView: NSTableView) -> Int { filesData.count }

    func tableView(_ tableView: NSTableView, isGroupRow row: Int) -> Bool {
        filesData[row].isHeader
    }

    func tableView(_ tableView: NSTableView, heightOfRow row: Int) -> CGFloat {
        if filesData[row].isHeader { return 26 }
        return compactRows ? 34 : 56
    }

    func tableView(_ tableView: NSTableView, viewFor tableColumn: NSTableColumn?,
                   row: Int) -> NSView? {
        let item = filesData[row]
        if item.isHeader {
            let label = NSTextField(labelWithString: item.title.uppercased())
            label.font = .boldSystemFont(ofSize: 10)
            label.textColor = Neon.purple
            let wrap = NSView()
            wrap.addSubview(label)
            label.translatesAutoresizingMaskIntoConstraints = false
            NSLayoutConstraint.activate([
                label.leadingAnchor.constraint(equalTo: wrap.leadingAnchor, constant: 8),
                label.bottomAnchor.constraint(equalTo: wrap.bottomAnchor, constant: -4),
            ])
            return wrap
        }
        return fileCell(item)
    }

    private func fileCell(_ item: FileRow) -> NSView {
        let thumb = NSImageView()
        thumb.translatesAutoresizingMaskIntoConstraints = false
        let size: CGFloat = compactRows ? 22 : 40
        thumb.widthAnchor.constraint(equalToConstant: size).isActive = true
        thumb.heightAnchor.constraint(equalToConstant: size).isActive = true
        thumb.imageScaling = .scaleProportionallyUpOrDown
        thumb.wantsLayer = true
        thumb.layer?.cornerRadius = 5
        thumb.layer?.masksToBounds = true
        let ext = (item.path as NSString).pathExtension.lowercased()
        let imageExts: Set<String> = ["png", "jpg", "jpeg", "gif", "heic", "webp", "tiff", "bmp"]
        let displayPath = item.entry?.thumbnail_path ?? item.path
        if item.exists, imageExts.contains(ext), let img = NSImage(contentsOfFile: displayPath) {
            thumb.image = img
        } else {
            thumb.image = NSWorkspace.shared.icon(forFile: item.path)
        }

        let name = NSTextField(labelWithString: item.title)
        name.font = .systemFont(ofSize: 13, weight: .semibold)
        name.textColor = item.exists ? Neon.text : Neon.dim.withAlphaComponent(0.55)
        name.lineBreakMode = .byTruncatingMiddle
        let sub = NSTextField(labelWithString: item.subtitle)
        sub.font = .systemFont(ofSize: 11)
        sub.textColor = Neon.dim
        sub.lineBreakMode = .byTruncatingTail
        let text = NSStackView(views: compactRows ? [name] : [name, sub])
        text.orientation = .vertical
        text.alignment = .leading
        text.spacing = 1

        let row = NSStackView(views: [thumb, text])
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 10
        row.edgeInsets = NSEdgeInsets(top: 0, left: 8, bottom: 0, right: 8)
        return row
    }

    func tableViewSelectionDidChange(_ notification: Notification) {
        let index = filesTable.selectedRow
        if index >= 0, index < filesData.count, !filesData[index].isHeader {
            selectedPath = filesData[index].path
            selectedEntry = filesData[index].entry
        } else {
            selectedPath = nil
            selectedEntry = nil
        }
        let enabled = selectedPath != nil
        for button in toolbarButtons.dropFirst(2) {
            button.isEnabled = enabled
            button.contentTintColor = enabled ? Neon.cyan : Neon.dim
        }
        if let path = selectedPath, mode == .files {
            // Files is an inspector: one click opens a readable preview;
            // double-click remains supported for familiar Finder behavior.
            DispatchQueue.main.async { [weak self] in
                guard let self = self, self.selectedPath == path, self.mode == .files else { return }
                self.showDetail(path)
            }
        }
    }

    @objc private func tableDoubleClicked() {
        let index = filesTable.clickedRow
        guard index >= 0, index < filesData.count, !filesData[index].isHeader else { return }
        showDetail(filesData[index].path)
    }

    // Right-click menu actions operate on the clicked (or selected) row.
    private func contextPath() -> (String, FMEntry?)? {
        let index = filesTable.clickedRow >= 0 ? filesTable.clickedRow : filesTable.selectedRow
        guard index >= 0, index < filesData.count, !filesData[index].isHeader else { return nil }
        return (filesData[index].path, filesData[index].entry)
    }
    @objc private func ctxExplain() { if let (p, _) = contextPath() { showWhy(path: p) } }
    @objc private func ctxDetails() { if let (p, _) = contextPath() { showDetail(p) } }
    @objc private func ctxQuickLook() {
        guard let (path, _) = contextPath() else { return }
        let process = Process()
        process.executableURL = URL(fileURLWithPath: "/usr/bin/qlmanage")
        process.arguments = ["-p", path]
        process.standardOutput = Pipe()
        process.standardError = Pipe()
        try? process.run()
    }
    @objc private func ctxOpen() { if let (p, _) = contextPath() { NSWorkspace.shared.open(URL(fileURLWithPath: p)) } }
    @objc private func ctxReveal() {
        if let (p, _) = contextPath() {
            NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: p)])
        }
    }
    @objc private func ctxCopyPath() {
        if let (p, _) = contextPath() {
            NSPasteboard.general.clearContents()
            NSPasteboard.general.setString(p, forType: .string)
            setStatus("path copied", busy: false)
        }
    }
    @objc private func ctxShare() {
        guard let (p, _) = contextPath() else { return }
        let picker = NSSharingServicePicker(items: [URL(fileURLWithPath: p)])
        if let cell = filesTable.rowView(atRow: filesTable.clickedRow, makeIfNecessary: false) {
            picker.show(relativeTo: cell.bounds, of: cell, preferredEdge: .minY)
        }
    }
    @objc private func ctxEditTags() {
        guard let (p, entry) = contextPath() else { return }
        let alert = NSAlert()
        alert.messageText = "Edit Tags"
        alert.informativeText = (p as NSString).lastPathComponent
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 260, height: 24))
        field.stringValue = entry?.tags ?? ""
        field.placeholderString = "comma,separated,tags"
        alert.accessoryView = field
        alert.addButton(withTitle: "Save")
        alert.addButton(withTitle: "Cancel")
        if alert.runModal() == .alertFirstButtonReturn {
            setStatus("saving tags…", busy: true)
            Backend.runData(["tag", p, "--tags", field.stringValue]) { [weak self] _, error in
                self?.setStatus(error == nil ? "tags saved (Finder too)" : "tag failed", busy: false)
                self?.runSearch()
            }
        }
    }

    private func reconcilePathChange(_ action: String, _ source: URL, _ destination: URL) {
        Backend.runData(["path-changed", action, source.path, destination.path, "--json"]) {
            [weak self] _, error in
            self?.lastResponse = nil
            self?.runSearch()
            self?.setStatus(error == nil ? "file index updated" : "file moved; index will rescan", busy: false)
        }
    }

    private func installUndo(_ description: String, action: @escaping () -> Void) {
        undoFileAction = action
        setStatus("\(description) · Undo available from the file menu", busy: false)
    }

    @objc private func undoLastFileAction() {
        guard let action = undoFileAction else {
            setStatus("nothing to undo", busy: false)
            return
        }
        undoFileAction = nil
        action()
    }

    private func moveFile(_ source: URL, to destination: URL, offerUndo: Bool = true) {
        guard !FileManager.default.fileExists(atPath: destination.path) else {
            setStatus("destination already exists", busy: false)
            return
        }
        do {
            try FileManager.default.moveItem(at: source, to: destination)
            reconcilePathChange("moved", source, destination)
            if offerUndo {
                installUndo("Moved \(source.lastPathComponent)") { [weak self] in
                    self?.moveFile(destination, to: source, offerUndo: false)
                }
            }
        } catch {
            setStatus("move failed — \(error.localizedDescription)", busy: false)
        }
    }

    @objc private func ctxRename() {
        guard let (path, _) = contextPath() else { return }
        let source = URL(fileURLWithPath: path)
        let alert = NSAlert()
        alert.messageText = "Rename \(source.lastPathComponent)"
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 300, height: 24))
        field.stringValue = source.lastPathComponent
        alert.accessoryView = field
        alert.addButton(withTitle: "Rename")
        alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        let name = field.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty, !name.contains("/") else {
            setStatus("name cannot be empty or contain /", busy: false); return
        }
        moveFile(source, to: source.deletingLastPathComponent().appendingPathComponent(name))
    }

    @objc private func ctxMove() {
        guard let (path, _) = contextPath() else { return }
        let source = URL(fileURLWithPath: path)
        let panel = NSOpenPanel()
        panel.title = "Move \(source.lastPathComponent) To"
        panel.prompt = "Move Here"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        panel.allowsMultipleSelection = false
        guard panel.runModal() == .OK, let folder = panel.url else { return }
        moveFile(source, to: folder.appendingPathComponent(source.lastPathComponent))
    }

    private func uniqueCopyURL(for source: URL) -> URL {
        let parent = source.deletingLastPathComponent()
        let ext = source.pathExtension
        let stem = source.deletingPathExtension().lastPathComponent
        for number in 1...999 {
            let suffix = number == 1 ? " copy" : " copy \(number)"
            var candidate = parent.appendingPathComponent(stem + suffix)
            if !ext.isEmpty { candidate.appendPathExtension(ext) }
            if !FileManager.default.fileExists(atPath: candidate.path) { return candidate }
        }
        return parent.appendingPathComponent(UUID().uuidString + (ext.isEmpty ? "" : ".\(ext)"))
    }

    @objc private func ctxDuplicate() {
        guard let (path, _) = contextPath() else { return }
        let source = URL(fileURLWithPath: path)
        let destination = uniqueCopyURL(for: source)
        do {
            try FileManager.default.copyItem(at: source, to: destination)
            reconcilePathChange("copied", source, destination)
            installUndo("Duplicated \(source.lastPathComponent)") { [weak self] in
                guard let self = self else { return }
                var trashed: NSURL?
                do {
                    try FileManager.default.trashItem(at: destination, resultingItemURL: &trashed)
                    if let trashURL = trashed as URL? {
                        self.reconcilePathChange("moved", destination, trashURL)
                    }
                } catch {
                    self.setStatus("undo failed — \(error.localizedDescription)", busy: false)
                }
            }
        } catch {
            setStatus("duplicate failed — \(error.localizedDescription)", busy: false)
        }
    }

    @objc private func ctxNewFolder() {
        guard let (path, _) = contextPath() else { return }
        let selected = URL(fileURLWithPath: path)
        var isDirectory: ObjCBool = false
        FileManager.default.fileExists(atPath: path, isDirectory: &isDirectory)
        let parent = isDirectory.boolValue ? selected : selected.deletingLastPathComponent()
        let alert = NSAlert()
        alert.messageText = "New Folder"
        alert.informativeText = parent.path
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 300, height: 24))
        field.stringValue = "New Folder"
        alert.accessoryView = field
        alert.addButton(withTitle: "Create")
        alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        let name = field.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !name.isEmpty, !name.contains("/") else { return }
        let folder = parent.appendingPathComponent(name, isDirectory: true)
        do {
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: false)
            installUndo("Created \(name)") { [weak self] in
                do {
                    let contents = try FileManager.default.contentsOfDirectory(atPath: folder.path)
                    guard contents.isEmpty else {
                        self?.setStatus("folder is no longer empty; undo cancelled", busy: false); return
                    }
                    var ignored: NSURL?
                    try FileManager.default.trashItem(at: folder, resultingItemURL: &ignored)
                    self?.runSearch()
                } catch {
                    self?.setStatus("undo failed — \(error.localizedDescription)", busy: false)
                }
            }
            runSearch()
        } catch {
            setStatus("folder creation failed — \(error.localizedDescription)", busy: false)
        }
    }

    @objc private func ctxTrash() {
        guard let (path, _) = contextPath() else { return }
        let source = URL(fileURLWithPath: path)
        let alert = NSAlert()
        alert.alertStyle = .warning
        alert.messageText = "Move \(source.lastPathComponent) to Trash?"
        alert.informativeText = "You can undo this file action from LIST while the original location remains free."
        alert.addButton(withTitle: "Move to Trash")
        alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        var trashed: NSURL?
        do {
            try FileManager.default.trashItem(at: source, resultingItemURL: &trashed)
            guard let destination = trashed as URL? else {
                setStatus("moved to Trash", busy: false); runSearch(); return
            }
            reconcilePathChange("moved", source, destination)
            installUndo("Moved \(source.lastPathComponent) to Trash") { [weak self] in
                self?.moveFile(destination, to: source, offerUndo: false)
            }
        } catch {
            setStatus("trash failed — \(error.localizedDescription)", busy: false)
        }
    }

    @objc private func toggleViewDensity() {
        compactRows.toggle()
        if let last = lastResponse { renderFiles(response: last, error: nil) }
    }

    @objc private func showGroupMenu(_ sender: NSButton) {
        let menu = NSMenu()
        for option in [Grouping.none, .project, .kind, .date] {
            let item = NSMenuItem(title: option.rawValue, action: #selector(groupPicked(_:)), keyEquivalent: "")
            item.target = self
            item.state = option == grouping ? .on : .off
            item.representedObject = option.rawValue
            menu.addItem(item)
        }
        menu.popUp(positioning: nil, at: NSPoint(x: 0, y: sender.bounds.height), in: sender)
    }

    @objc private func groupPicked(_ sender: NSMenuItem) {
        grouping = Grouping(rawValue: sender.representedObject as? String ?? "None") ?? .none
        if let last = lastResponse { renderFiles(response: last, error: nil) }
    }

    @objc private func shareSelection(_ sender: NSButton) {
        guard let path = selectedPath else { return }
        let picker = NSSharingServicePicker(items: [URL(fileURLWithPath: path)])
        picker.show(relativeTo: sender.bounds, of: sender, preferredEdge: .minY)
    }

    @objc private func editTags(_ sender: NSButton) {
        guard let path = selectedPath else { return }
        let alert = NSAlert()
        alert.messageText = "Edit Tags"
        alert.informativeText = (path as NSString).lastPathComponent
        let field = NSTextField(frame: NSRect(x: 0, y: 0, width: 260, height: 24))
        field.stringValue = selectedEntry?.tags ?? ""
        field.placeholderString = "comma,separated,tags"
        alert.accessoryView = field
        alert.addButton(withTitle: "Save")
        alert.addButton(withTitle: "Cancel")
        if alert.runModal() == .alertFirstButtonReturn {
            setStatus("saving tags…", busy: true)
            Backend.runData(["tag", path, "--tags", field.stringValue]) { [weak self] _, error in
                self?.setStatus(error == nil ? "tags saved (Finder too)" : "tag failed: \(error!.prefix(60))",
                                busy: false)
                self?.runSearch()
            }
        }
    }

    @objc private func showActionMenu(_ sender: NSButton) {
        guard selectedPath != nil else { return }
        let menu = NSMenu()
        for (title, selector) in [
            ("Open", #selector(actionOpen)),
            ("Show Details", #selector(actionDetails)),
            ("Reveal in Finder", #selector(actionReveal)),
            ("Copy Path", #selector(actionCopyPath)),
        ] {
            let item = NSMenuItem(title: title, action: selector, keyEquivalent: "")
            item.target = self
            menu.addItem(item)
        }
        menu.popUp(positioning: nil, at: NSPoint(x: 0, y: sender.bounds.height), in: sender)
    }

    @objc private func actionOpen() {
        guard let path = selectedPath else { return }
        NSWorkspace.shared.open(URL(fileURLWithPath: path))
    }

    @objc private func actionDetails() {
        guard let path = selectedPath else { return }
        showDetail(path)
    }

    @objc private func actionReveal() {
        guard let path = selectedPath else { return }
        NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: path)])
    }

    @objc private func actionCopyPath() {
        guard let path = selectedPath else { return }
        NSPasteboard.general.clearContents()
        NSPasteboard.general.setString(path, forType: .string)
        setStatus("path copied", busy: false)
    }
}
