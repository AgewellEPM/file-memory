import AppKit
import AVFoundation
import Darwin
import Foundation
import ServiceManagement

extension MainViewController {
    // MARK: mode switching

    func showMode(_ newMode: Mode) {
        mode = newMode
        pushState("mode:\(newMode.rawValue)")
        highlightSidebar()
        scopeRow.isHidden = newMode != .files
        contentToolbar.isHidden = newMode == .days || newMode == .home
            || newMode == .graph || newMode == .people || newMode == .network
            || newMode == .virtualMachines || newMode == .notes || newMode == .aiHistory
            || newMode == .billing || newMode == .projects || newMode == .videos
            || newMode == .hours || newMode == .applications
        // The day rail is a persistent part of the shell: it keeps temporal
        // context visible while browsing files, topics, or conversations.
        // Chat is the exception — it takes over the rail's space so the
        // conversation fills the column where the calendar normally sits.
        calendarWidth.constant = (newMode == .network || newMode == .billing || newMode == .chat || newMode == .applications)
            ? 0 : (calendarVisible ? 272 : 0)
        switch newMode {
        case .home: titleLabel.stringValue = "Overview"
        case .files: titleLabel.stringValue = "Files"
        case .days: titleLabel.stringValue = "Days"
        case .chat: titleLabel.stringValue = "Chat"
        case .graph: titleLabel.stringValue = "Topics"
        case .people: titleLabel.stringValue = "People"
        case .network: titleLabel.stringValue = "Network"
        case .virtualMachines: titleLabel.stringValue = "Virtual Machines"
        case .notes: titleLabel.stringValue = "Notes"
        case .aiHistory: titleLabel.stringValue = "AI History"
        case .billing: titleLabel.stringValue = "Client Hours"
        case .projects: titleLabel.stringValue = "Projects"
        case .videos: titleLabel.stringValue = "Video Memory"
        case .hours: titleLabel.stringValue = "Hours"
        case .applications: titleLabel.stringValue = "Applications"
        }
        if newMode != .videos { videoArchivePane.pause() }
        if newMode != .applications { applicationsPane.pause() }
        for sub in contentContainer.subviews { sub.isHidden = true }
        switch newMode {
        case .home:
            homeView.isHidden = false
            searchField.placeholderString = "Search files, images, projects, and memory…"
            loadDashboard()
        case .files:
            filesView.isHidden = false
            searchField.placeholderString = "Search files, projects, and memory…"
            if selectedDayISO != nil {
                activeScope = "Selected Day"
                refreshScopeChips()
            }
            runSearch()
            view.window?.makeFirstResponder(searchField)
        case .days:
            daysView.isHidden = false
            searchField.placeholderString = "Search files, images, projects, and memory…"
            reloadDays(filter: "")
        case .chat:
            chatView.isHidden = false
            searchField.placeholderString = "Search files, images, projects, and memory…"
            reloadSessions(day: selectedDayISO)
            view.window?.makeFirstResponder(composer)
        case .graph:
            graphWrapper.isHidden = false
            searchField.placeholderString = "Search topics and connections…"
            loadFacets("topics", into: topicStack)
        case .people:
            peopleView.isHidden = false
            searchField.placeholderString = "Search people, files, and conversations…"
            loadFacets("people", into: peopleStack)
        case .network:
            networkView.isHidden = false
            searchField.placeholderString = "Search files, images, projects, and memory…"
            loadNetworkEstate()
        case .virtualMachines:
            vmView.isHidden = false
            searchField.placeholderString = "Search files, images, projects, and memory…"
            loadVirtualMachines()
        case .notes:
            notesPane.isHidden = false
            notesPane.reload(day: selectedDayISO)
        case .applications:
            applicationsPane.isHidden = false
            searchField.placeholderString = "Search files, images, projects, and memory…"
            applicationsPane.reload()
        case .aiHistory:
            aiHistoryPane.isHidden = false
            aiHistoryPane.reload(day: selectedDayISO)
        case .billing:
            billingView.isHidden = false
            searchField.placeholderString = "Search files, projects, and memory…"
            loadBillingDashboard()
        case .projects:
            projectWorkspacePane.isHidden = false
            searchField.placeholderString = "Search projects, history, and files…"
            let preferred = preferredProjectWorkspacePath
            preferredProjectWorkspacePath = nil
            projectWorkspacePane.reload(day: selectedDayISO, preferredProject: preferred)
        case .videos:
            videoArchivePane.isHidden = false
            searchField.placeholderString = "Search files, images, projects, and memory…"
            videoArchivePane.reload(day: selectedDayISO)
        case .hours:
            hoursPane.isHidden = false
            searchField.placeholderString = "Search files, images, projects, and memory…"
            hoursPane.reload(day: selectedDayISO)
        }
    }

    @objc func searchSubmitted() {
        // The product-header field is search only. Chat is entered explicitly
        // through its tab/composer, never inferred from wording in this field.
        if mode == .files {
            runSearch()
            return
        }
        let filesAlreadyLoaded = lastResponse != nil
        showMode(.files)
        // showMode loads the first result set when none exists; otherwise the
        // newly submitted query needs an explicit refresh.
        if filesAlreadyLoaded { runSearch() }
    }

    func looksLikeQuestion(_ raw: String) -> Bool {
        let query = raw.lowercased().trimmingCharacters(in: .whitespacesAndNewlines)
        guard !query.isEmpty else { return false }
        if query.hasSuffix("?") { return true }
        let openings = [
            "what ", "why ", "how ", "when ", "where ", "which ", "who ",
            "tell me", "show me", "give me", "summarize", "explain", "explore",
            "walk me", "go through", "can you", "could you", "did we", "do we",
        ]
        if openings.contains(where: { query.hasPrefix($0) }) { return true }

        // Memory queries are conversational and often typed quickly. Do not
        // require the opening word to be perfect: "afind me the kist-loop
        // projects whats important" is clearly research, not a filename.
        let tokens = query.split { !$0.isLetter && !$0.isNumber }
            .map(String.init)
        let inquiryWords: Set<String> = [
            "what", "whats", "why", "how", "when", "where", "which", "who",
            "find", "show", "tell", "give", "summarize", "explain", "explore",
            "research", "describe", "important", "worked", "working",
        ]
        let subjectWords: Set<String> = [
            "project", "projects", "repo", "repos", "repository", "system",
            "files", "folders", "work", "history",
        ]
        let hasInquiry = tokens.contains { token in
            inquiryWords.contains(token)
                || (token.count <= 6 && token.hasSuffix("find"))
                || token == "whta" || token == "waht" || token == "wat"
        }
        let hasSubject = !subjectWords.isDisjoint(with: Set(tokens))
        if tokens.count >= 4 && hasInquiry { return true }
        if tokens.count >= 3 && hasInquiry && hasSubject { return true }

        // Long prose is almost never an exact filename. Paths and obvious
        // extensions stay in deterministic file search.
        let looksLikePath = query.contains("/") || query.contains("\\")
            || query.range(of: #"\.[a-z0-9]{1,8}$"#, options: .regularExpression) != nil
        return tokens.count >= 8 && !looksLikePath
    }

    // The calendar is shared temporal context, not a navigation shortcut. A
    // click keeps the current surface open and reloads that surface for the
    // selected day; Days itself still loads the full journal.
    func openDay(_ iso: String) {
        selectedDayISO = iso
        if mode == .files {
            activeScope = "Selected Day"
            refreshScopeChips()
        }
        reloadDays(filter: "")
        refreshSelectedDaySurface()
    }

    private func refreshSelectedDaySurface() {
        switch mode {
        case .files:
            runSearch()
        case .days:
            if let day = selectedDayISO { loadDayContent(day) }
        case .chat:
            reloadSessions(day: selectedDayISO)
        case .graph:
            loadFacets("topics", into: topicStack)
        case .people:
            loadFacets("people", into: peopleStack)
        case .virtualMachines:
            loadVirtualMachines()
        case .notes:
            notesPane.reload(day: selectedDayISO)
        case .aiHistory:
            aiHistoryPane.reload(day: selectedDayISO)
        case .projects:
            projectWorkspacePane.reload(day: selectedDayISO)
        case .videos:
            videoArchivePane.reload(day: selectedDayISO)
        case .hours:
            hoursPane.reload(day: selectedDayISO)
        case .home, .network, .billing, .applications:
            break
        }
    }

    func setStatus(_ text: String, busy: Bool = false) {
        statusLabel.stringValue = text
        if busy { spinner.startAnimation(nil) } else { spinner.stopAnimation(nil) }
    }
}
