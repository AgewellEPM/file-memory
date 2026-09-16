// NotesView.swift — the Notes surface for List.
//
// A first-class notes area: create / edit / delete notes, and a semantic
// "Related" panel powered by local embeddings (backend `notes` subcommand →
// ollama nomic-embed-text). Kept as its own file so the Notes feature never
// grows the FileMemoryBar.swift monolith; the main controller only wires a
// Mode.notes case that shows this pane and calls `reload()`.
//
// All data access goes through the shared `Backend` bridge (subprocess RPC to
// file_memory.py), identical to every other surface. This view holds no direct
// database handle.

import AppKit

// MARK: - Backend DTOs

struct NoteDTO: Decodable {
    let id: String
    let title: String
    let body: String
    let tags: String
    let pinned: Bool
    let archived: Bool
    let created_at: String
    let updated_at: String
    let score: Double?

    var displayTitle: String {
        let t = title.trimmingCharacters(in: .whitespacesAndNewlines)
        if !t.isEmpty { return t }
        let firstLine = body.split(separator: "\n").first.map(String.init) ?? ""
        return firstLine.isEmpty ? "Untitled note" : firstLine
    }

    var snippet: String {
        let flat = body.replacingOccurrences(of: "\n", with: " ")
            .trimmingCharacters(in: .whitespaces)
        return flat.count > 120 ? String(flat.prefix(117)) + "…" : flat
    }
}

private struct NoteDeleteResponse: Decodable { let ok: Bool?; let deleted: String? }

// MARK: - Clickable list row

private final class NoteRow: NSView {
    let note: NoteDTO
    private let onClick: (NoteDTO) -> Void
    private var trackingArea: NSTrackingArea?
    private var selected = false

    init(note: NoteDTO, selected: Bool, onClick: @escaping (NoteDTO) -> Void) {
        self.note = note
        self.onClick = onClick
        self.selected = selected
        super.init(frame: .zero)
        wantsLayer = true
        layer?.cornerRadius = 8
        translatesAutoresizingMaskIntoConstraints = false

        let title = NSTextField(labelWithString: note.displayTitle)
        title.font = .systemFont(ofSize: 13, weight: .semibold)
        title.textColor = Neon.text
        title.lineBreakMode = .byTruncatingTail
        title.setContentCompressionResistancePriority(.defaultLow, for: .horizontal)

        let dot = NSTextField(labelWithString: note.pinned ? "📌" : "")
        dot.font = .systemFont(ofSize: 10)

        let header = NSStackView(views: [title, NSView(), dot])
        header.orientation = .horizontal
        header.spacing = 4

        let sub = NSTextField(labelWithString: note.snippet)
        sub.font = .systemFont(ofSize: 11)
        sub.textColor = Neon.dim
        sub.lineBreakMode = .byTruncatingTail

        let scoreLabel = NSTextField(labelWithString: "")
        if let s = note.score {
            scoreLabel.stringValue = String(format: "match %.0f%%", max(0, min(1, s)) * 100)
            scoreLabel.font = .systemFont(ofSize: 9, weight: .medium)
            scoreLabel.textColor = Neon.cyan
        }

        let col = NSStackView(views: [header, sub, scoreLabel])
        col.orientation = .vertical
        col.alignment = .leading
        col.spacing = 2
        col.translatesAutoresizingMaskIntoConstraints = false
        addSubview(col)
        NSLayoutConstraint.activate([
            col.topAnchor.constraint(equalTo: topAnchor, constant: 7),
            col.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -7),
            col.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 10),
            col.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -10),
        ])
        applySelection()
    }

    required init?(coder: NSCoder) { fatalError() }

    func setSelected(_ value: Bool) {
        selected = value
        applySelection()
    }

    private func applySelection() {
        layer?.backgroundColor = selected
            ? Neon.cyan.withAlphaComponent(0.16).cgColor
            : NSColor.clear.cgColor
        layer?.borderWidth = selected ? 1 : 0
        layer?.borderColor = Neon.cyan.withAlphaComponent(0.5).cgColor
    }

    override func updateTrackingAreas() {
        super.updateTrackingAreas()
        if let t = trackingArea { removeTrackingArea(t) }
        let t = NSTrackingArea(rect: bounds,
                               options: [.mouseEnteredAndExited, .activeInActiveApp],
                               owner: self, userInfo: nil)
        addTrackingArea(t)
        trackingArea = t
    }

    override func mouseEntered(with event: NSEvent) {
        if !selected { layer?.backgroundColor = Neon.panel.withAlphaComponent(0.6).cgColor }
    }

    override func mouseExited(with event: NSEvent) {
        if !selected { layer?.backgroundColor = NSColor.clear.cgColor }
    }

    override func mouseDown(with event: NSEvent) { onClick(note) }
}

// MARK: - Notes pane

final class NotesPane: NSView, NSTextViewDelegate, NSSearchFieldDelegate {

    /// The controller wires this so "Discuss in Chat" can switch tabs. Optional
    /// — chat already auto-injects relevant notes, so this is a convenience.
    var onDiscussInChat: (() -> Void)?

    private var notes: [NoteDTO] = []
    private var selectedID: String?
    private var editingID: String?          // nil = composing a brand-new note
    private var composingNew = false        // true while the editor holds an unsaved new note
    private var dirty = false
    private var searchDebounce: Timer?
    private var selectedDayISO: String?

    // Left column
    private let searchField = NSSearchField()
    private let listStack = TopAlignedStackView()
    private let listScroll = NSScrollView()
    private var rows: [NoteRow] = []
    private let emptyLabel = NSTextField(labelWithString: "No notes yet.\nHit “New note” to start.")

    // Editor
    private let titleField = NSTextField()
    private let tagsField = NSTextField()
    private let bodyView = NSTextView()
    private let bodyScroll = NSScrollView()
    private let pinButton = NSButton()
    private let saveButton = NSButton()
    private let deleteButton = NSButton()
    private let statusField = NSTextField(labelWithString: "")
    private let relatedStack = TopAlignedStackView()

    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        wantsLayer = true
        layer?.backgroundColor = NSColor.clear.cgColor
        translatesAutoresizingMaskIntoConstraints = false
        buildUI()
        showEditor(false)
    }

    required init?(coder: NSCoder) { fatalError() }

    // MARK: Public API used by the controller

    /// Reload the full list from the backend (called when the tab is shown).
    func reload(day: String? = nil) {
        if dirty { persist(silent: true) }
        selectedDayISO = day
        searchField.stringValue = ""
        composingNew = false
        selectedID = nil
        editingID = nil
        dirty = false
        showEditor(false)
        emptyLabel.stringValue = day.map { "No notes created or updated on \($0)." }
            ?? "No notes yet.\nHit “New note” to start."
        fetchList(query: nil)
    }

    /// Clear the editor into "compose a new note" mode and focus the title.
    func beginNewNote(prefillBody: String? = nil) {
        editingID = nil
        selectedID = nil
        composingNew = true
        dirty = false
        titleField.stringValue = ""
        tagsField.stringValue = ""
        bodyView.string = prefillBody ?? ""
        pinButton.state = .off
        deleteButton.isHidden = true
        statusField.stringValue = "New note"
        clearRelated()
        highlightSelection()
        showEditor(true)
        window?.makeFirstResponder(titleField)
    }

    // MARK: UI construction

    private func buildUI() {
        // ---- Left column: search + new + list -------------------------------
        searchField.placeholderString = "Search your notes…"
        searchField.delegate = self
        searchField.target = self
        searchField.action = #selector(searchSubmitted)

        let newButton = NSButton(title: "  New note", target: self, action: #selector(newTapped))
        newButton.image = NSImage(systemSymbolName: "square.and.pencil", accessibilityDescription: nil)
        newButton.imagePosition = .imageLeading
        newButton.bezelStyle = .rounded
        newButton.controlSize = .large
        newButton.keyEquivalent = "n"
        newButton.keyEquivalentModifierMask = .command

        let topRow = NSStackView(views: [searchField, newButton])
        topRow.orientation = .horizontal
        topRow.spacing = 8
        searchField.setContentHuggingPriority(.defaultLow, for: .horizontal)

        listStack.orientation = .vertical
        listStack.alignment = .leading
        listStack.spacing = 4
        listStack.edgeInsets = NSEdgeInsets(top: 4, left: 2, bottom: 12, right: 6)
        listStack.translatesAutoresizingMaskIntoConstraints = false
        listScroll.hasVerticalScroller = true
        listScroll.autohidesScrollers = true
        listScroll.drawsBackground = false
        listScroll.documentView = listStack
        listStack.widthAnchor.constraint(equalTo: listScroll.widthAnchor).isActive = true

        emptyLabel.font = .systemFont(ofSize: 12)
        emptyLabel.textColor = Neon.dim
        emptyLabel.alignment = .center
        emptyLabel.maximumNumberOfLines = 3
        emptyLabel.isHidden = true

        let listContainer = NSView()
        listContainer.translatesAutoresizingMaskIntoConstraints = false
        listScroll.translatesAutoresizingMaskIntoConstraints = false
        emptyLabel.translatesAutoresizingMaskIntoConstraints = false
        listContainer.addSubview(listScroll)
        listContainer.addSubview(emptyLabel)
        NSLayoutConstraint.activate([
            listScroll.topAnchor.constraint(equalTo: listContainer.topAnchor),
            listScroll.bottomAnchor.constraint(equalTo: listContainer.bottomAnchor),
            listScroll.leadingAnchor.constraint(equalTo: listContainer.leadingAnchor),
            listScroll.trailingAnchor.constraint(equalTo: listContainer.trailingAnchor),
            emptyLabel.centerXAnchor.constraint(equalTo: listContainer.centerXAnchor),
            emptyLabel.topAnchor.constraint(equalTo: listContainer.topAnchor, constant: 40),
        ])

        let leftColumn = NSStackView(views: [topRow, listContainer])
        leftColumn.orientation = .vertical
        leftColumn.alignment = .leading
        leftColumn.spacing = 10
        topRow.translatesAutoresizingMaskIntoConstraints = false
        topRow.leadingAnchor.constraint(equalTo: leftColumn.leadingAnchor).isActive = true
        topRow.trailingAnchor.constraint(equalTo: leftColumn.trailingAnchor).isActive = true
        listContainer.leadingAnchor.constraint(equalTo: leftColumn.leadingAnchor).isActive = true
        listContainer.trailingAnchor.constraint(equalTo: leftColumn.trailingAnchor).isActive = true
        leftColumn.translatesAutoresizingMaskIntoConstraints = false
        leftColumn.widthAnchor.constraint(equalToConstant: 300).isActive = true

        // ---- Right column: editor + related --------------------------------
        let editor = buildEditor()

        let split = NSStackView(views: [leftColumn, editor])
        split.orientation = .horizontal
        split.alignment = .top
        split.spacing = 18
        split.translatesAutoresizingMaskIntoConstraints = false
        addSubview(split)
        NSLayoutConstraint.activate([
            split.topAnchor.constraint(equalTo: topAnchor, constant: 6),
            split.bottomAnchor.constraint(equalTo: bottomAnchor, constant: -6),
            split.leadingAnchor.constraint(equalTo: leadingAnchor, constant: 6),
            split.trailingAnchor.constraint(equalTo: trailingAnchor, constant: -6),
            leftColumn.topAnchor.constraint(equalTo: split.topAnchor),
            leftColumn.bottomAnchor.constraint(equalTo: split.bottomAnchor),
        ])
    }

    private func buildEditor() -> NSView {
        titleField.placeholderString = "Title"
        titleField.font = .systemFont(ofSize: 18, weight: .semibold)
        titleField.textColor = Neon.text
        titleField.isBezeled = false
        titleField.drawsBackground = false
        titleField.focusRingType = .none
        titleField.delegate = self
        titleField.target = self
        titleField.action = #selector(fieldEdited)

        tagsField.placeholderString = "tags, comma, separated"
        tagsField.font = .systemFont(ofSize: 12)
        tagsField.textColor = Neon.dim
        tagsField.isBezeled = false
        tagsField.drawsBackground = false
        tagsField.focusRingType = .none
        tagsField.delegate = self
        tagsField.target = self
        tagsField.action = #selector(fieldEdited)

        bodyView.delegate = self
        bodyView.font = .systemFont(ofSize: 14)
        bodyView.textColor = Neon.text
        bodyView.backgroundColor = NSColor.clear
        bodyView.drawsBackground = false
        bodyView.isRichText = false
        bodyView.isVerticallyResizable = true
        bodyView.isHorizontallyResizable = false
        bodyView.textContainerInset = NSSize(width: 2, height: 6)
        bodyView.autoresizingMask = [.width]
        bodyScroll.documentView = bodyView
        bodyScroll.hasVerticalScroller = true
        bodyScroll.drawsBackground = false
        bodyScroll.borderType = .noBorder
        bodyScroll.translatesAutoresizingMaskIntoConstraints = false
        Neon.card(bodyScroll)

        configureToolbarButton(pinButton, symbol: "pin", title: " Pin", action: #selector(togglePin))
        // Pin is a stateful toggle, not a momentary action: make its .state
        // persist across clicks so togglePin() (which reads/sets .on/.off) and
        // the compose/create path stay in sync with what the user sees.
        pinButton.setButtonType(.pushOnPushOff)
        configureToolbarButton(saveButton, symbol: "checkmark.circle.fill", title: " Save", action: #selector(saveTapped))
        saveButton.keyEquivalent = "s"
        saveButton.keyEquivalentModifierMask = .command
        configureToolbarButton(deleteButton, symbol: "trash", title: " Delete", action: #selector(deleteTapped))
        deleteButton.contentTintColor = Neon.red

        statusField.font = .systemFont(ofSize: 11)
        statusField.textColor = Neon.dim

        let toolbar = NSStackView(views: [pinButton, saveButton, deleteButton, NSView(), statusField])
        toolbar.orientation = .horizontal
        toolbar.spacing = 8

        // Related section
        let relatedHeader = NSTextField(labelWithString: "RELATED (by meaning)")
        relatedHeader.font = .boldSystemFont(ofSize: 10)
        relatedHeader.textColor = Neon.dim
        relatedStack.orientation = .vertical
        relatedStack.alignment = .leading
        relatedStack.spacing = 4
        relatedStack.translatesAutoresizingMaskIntoConstraints = false

        let column = NSStackView(views: [
            titleField, tagsField, bodyScroll, toolbar, relatedHeader, relatedStack,
        ])
        column.orientation = .vertical
        column.alignment = .leading
        column.spacing = 10
        column.translatesAutoresizingMaskIntoConstraints = false
        for v in [titleField, tagsField, bodyScroll, toolbar, relatedHeader, relatedStack] {
            v.leadingAnchor.constraint(equalTo: column.leadingAnchor).isActive = true
            v.trailingAnchor.constraint(equalTo: column.trailingAnchor).isActive = true
        }
        bodyScroll.heightAnchor.constraint(greaterThanOrEqualToConstant: 220).isActive = true
        return column
    }

    private func configureToolbarButton(_ b: NSButton, symbol: String, title: String, action: Selector) {
        b.image = NSImage(systemSymbolName: symbol, accessibilityDescription: nil)
        b.title = title
        b.imagePosition = .imageLeading
        b.bezelStyle = .rounded
        b.target = self
        b.action = action
    }

    private func showEditor(_ visible: Bool) {
        titleField.superview?.isHidden = !visible
    }

    // MARK: Backend — list & search

    private func fetchList(query: String?) {
        let requestedDay = selectedDayISO
        var args: [String]
        if let q = query, !q.trimmingCharacters(in: .whitespaces).isEmpty {
            args = ["notes", "search", "--query", q, "--limit", "40"]
        } else {
            args = ["notes", "list", "--limit", "200"]
        }
        if let day = requestedDay, !day.isEmpty {
            args += ["--date", day]
        }
        Backend.decode(args, [NoteDTO].self, key: "notes-list") { [weak self] result, _ in
            guard let self = self else { return }
            guard self.selectedDayISO == requestedDay else { return }
            self.notes = result ?? []
            self.rebuildList()
            // Keep a sensible selection — but never clobber an in-progress new
            // note the user is composing (async list return could otherwise
            // auto-select the first existing note over the compose editor).
            if self.composingNew {
                self.highlightSelection()
            } else if self.editingID == nil {
                if let first = self.notes.first {
                    self.select(first)
                } else {
                    self.showEditor(false)
                }
            } else {
                self.highlightSelection()
            }
        }
    }

    private func rebuildList() {
        listStack.arrangedSubviews.forEach { $0.removeFromSuperview() }
        rows.removeAll()
        emptyLabel.isHidden = !notes.isEmpty
        for note in notes {
            let row = NoteRow(note: note, selected: note.id == selectedID) { [weak self] n in
                self?.select(n)
            }
            row.widthAnchor.constraint(equalTo: listStack.widthAnchor, constant: -8).isActive = true
            listStack.addArrangedSubview(row)
            rows.append(row)
        }
    }

    private func highlightSelection() {
        for row in rows { row.setSelected(row.note.id == selectedID) }
    }

    // MARK: Selection & editing

    private func select(_ note: NoteDTO) {
        if dirty { /* auto-save the in-progress edit before switching away */ persist(silent: true) }
        composingNew = false
        selectedID = note.id
        editingID = note.id
        dirty = false
        titleField.stringValue = note.title
        tagsField.stringValue = note.tags
        bodyView.string = note.body
        pinButton.state = note.pinned ? .on : .off
        pinButton.contentTintColor = note.pinned ? Neon.cyan : Neon.dim
        deleteButton.isHidden = false
        statusField.stringValue = "Edited " + note.updated_at.replacingOccurrences(of: "T", with: " ")
        showEditor(true)
        highlightSelection()
        fetchRelated(for: note.id)
    }

    @objc private func fieldEdited() { dirty = true }
    func textDidChange(_ notification: Notification) { dirty = true }

    // MARK: Backend — related

    private func fetchRelated(for id: String) {
        clearRelated()
        let requestedDay = selectedDayISO
        var args = ["notes", "related", "--id", id, "--limit", "6"]
        if let day = requestedDay, !day.isEmpty { args += ["--date", day] }
        Backend.decode(args, [NoteDTO].self,
                       key: "notes-related") { [weak self] result, _ in
            guard let self = self else { return }
            // Ignore a stale response for a note the user already navigated away
            // from, so the related panel always matches the open note.
            guard self.editingID == id,
                  self.selectedDayISO == requestedDay else { return }
            let related = (result ?? []).filter { $0.id != id }
            if related.isEmpty {
                let none = NSTextField(labelWithString: "No related notes yet.")
                none.font = .systemFont(ofSize: 11)
                none.textColor = Neon.dim
                self.relatedStack.addArrangedSubview(none)
                return
            }
            for note in related {
                let chip = NoteRow(note: note, selected: false) { [weak self] n in
                    self?.select(n)
                }
                chip.widthAnchor.constraint(equalTo: self.relatedStack.widthAnchor).isActive = true
                self.relatedStack.addArrangedSubview(chip)
            }
        }
    }

    private func clearRelated() {
        relatedStack.arrangedSubviews.forEach { $0.removeFromSuperview() }
    }

    // MARK: Backend — persist / delete / pin

    private func persist(silent: Bool) {
        let title = titleField.stringValue.trimmingCharacters(in: .whitespacesAndNewlines)
        let body = bodyView.string.trimmingCharacters(in: .whitespacesAndNewlines)
        let tags = tagsField.stringValue.trimmingCharacters(in: .whitespaces)
        guard !title.isEmpty || !body.isEmpty else {
            if !silent { statusField.stringValue = "Add a title or body first." }
            return
        }
        var args = editingID == nil
            ? ["notes", "create"]
            : ["notes", "update", "--id", editingID!]
        args += ["--title", title, "--body", body, "--tags", tags]
        // On create, carry the compose pin button's state through to the
        // backend — otherwise clicking Pin before the first save is silently
        // discarded (the backend defaults pinned=False). Update already
        // persists pin via togglePin(), so only the create path needs this.
        if editingID == nil {
            let isPinned = pinButton.state == .on
            args += ["--pinned", isPinned ? "1" : "0"]
        }
        if !silent { statusField.stringValue = "Saving…" }
        // No cancellable key on writes: a later save/selection-change must never
        // terminate an in-flight write and silently drop the user's edit.
        Backend.decode(args, NoteDTO.self) { [weak self] note, err in
            guard let self = self else { return }
            guard let note = note else {
                if !silent { self.statusField.stringValue = "Save failed: \(err ?? "unknown")" }
                return
            }
            if silent {
                // Background auto-save (the user has navigated to another note).
                // Persist quietly and refresh the list text WITHOUT stealing the
                // selection or editor the user has since moved to.
                self.fetchList(query: nil)
                return
            }
            self.editingID = note.id
            self.selectedID = note.id
            self.dirty = false
            self.statusField.stringValue = "Saved"
            // Refresh the list (server re-embedded) and the related panel.
            self.fetchList(query: nil)
            self.fetchRelated(for: note.id)
        }
    }

    @objc private func saveTapped() { persist(silent: false) }

    @objc private func newTapped() { beginNewNote() }

    @objc private func togglePin() {
        // The .pushOnPushOff button type already flipped .state before this
        // action fired, so we only READ it here — never flip it again (a manual
        // flip would double-toggle and cancel the visible change).
        guard let id = editingID else {
            // Composing a new note: persist nothing yet. The state now carries
            // through to the create command in persist(silent:).
            pinButton.contentTintColor = pinButton.state == .on ? Neon.cyan : Neon.dim
            return
        }
        let newPinned = pinButton.state == .on
        Backend.decode(["notes", "update", "--id", id, "--pinned", newPinned ? "1" : "0"],
                       NoteDTO.self, key: "notes-pin") { [weak self] note, _ in
            guard let self = self, let note = note else { return }
            self.pinButton.contentTintColor = note.pinned ? Neon.cyan : Neon.dim
            self.fetchList(query: nil)
        }
    }

    @objc private func deleteTapped() {
        guard let id = editingID else { beginNewNote(); return }
        let alert = NSAlert()
        alert.messageText = "Delete this note?"
        alert.informativeText = "This can't be undone."
        alert.addButton(withTitle: "Delete")
        alert.addButton(withTitle: "Cancel")
        guard alert.runModal() == .alertFirstButtonReturn else { return }
        Backend.decode(["notes", "delete", "--id", id], NoteDeleteResponse.self) { [weak self] resp, err in
            guard let self = self else { return }
            // An error payload ({"error":…,"not_found":true}) also decodes into
            // NoteDeleteResponse (all-optional), so confirm the delete actually
            // happened before wiping the editor.
            guard let resp = resp, resp.deleted == id else {
                self.statusField.stringValue = "Delete failed: \(err ?? "unknown")"
                return
            }
            self.editingID = nil
            self.selectedID = nil
            self.reload(day: self.selectedDayISO)
        }
    }

    // MARK: Search field

    @objc private func searchSubmitted() {
        fetchList(query: searchField.stringValue)
    }

    func controlTextDidChange(_ obj: Notification) {
        let control = obj.object as? NSControl
        if control == titleField || control == tagsField {
            // Per-keystroke edits must mark the note dirty, or switching away
            // without pressing Return silently discards title/tag changes.
            dirty = true
            return
        }
        guard control == searchField else { return }
        // Debounce: each search spawns a subprocess that runs a local embedding,
        // so we wait for a typing pause instead of firing on every keystroke.
        let query = searchField.stringValue
        searchDebounce?.invalidate()
        searchDebounce = Timer.scheduledTimer(withTimeInterval: 0.35, repeats: false) { [weak self] _ in
            self?.fetchList(query: query)
        }
    }
}
