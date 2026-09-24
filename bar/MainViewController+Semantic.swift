import AppKit
import AVFoundation
import Darwin
import Foundation
import ServiceManagement

extension MainViewController {
    // MARK: Topics + People — human projections of the evidence graph

    func semanticScroll(stack: TopAlignedStackView) -> NSScrollView {
        stack.orientation = .vertical
        stack.alignment = .leading
        stack.spacing = 0
        stack.edgeInsets = NSEdgeInsets(top: 2, left: 4, bottom: 24, right: 12)
        stack.translatesAutoresizingMaskIntoConstraints = false
        let scroll = NSScrollView()
        scroll.hasVerticalScroller = true
        scroll.autohidesScrollers = true
        scroll.drawsBackground = false
        scroll.documentView = stack
        coupleWidthToViewport(stack, scroll)
        return scroll
    }

    func buildGraphView() {
        let scroll = semanticScroll(stack: topicStack)
        graphWrapper = scroll
        pinToContainer(scroll)
    }

    func buildPeopleView() {
        let scroll = semanticScroll(stack: peopleStack)
        peopleView = scroll
        pinToContainer(scroll)
    }

   private func semanticHeader(_ title: String, subtitle: String,
                                symbol: String, color: NSColor) -> NSView {
        let icon = NSImageView()
        icon.image = NSImage(systemSymbolName: symbol, accessibilityDescription: title)
        icon.contentTintColor = color
        icon.translatesAutoresizingMaskIntoConstraints = false
        icon.widthAnchor.constraint(equalToConstant: 28).isActive = true
        icon.heightAnchor.constraint(equalToConstant: 28).isActive = true
        let heading = NSTextField(labelWithString: title)
        heading.font = .systemFont(ofSize: 24, weight: .bold)
        heading.textColor = Neon.text
        let detail = NSTextField(wrappingLabelWithString: subtitle)
        detail.font = .systemFont(ofSize: 12)
        detail.textColor = Neon.dim
        detail.maximumNumberOfLines = 2
        let words = NSStackView(views: [heading, detail])
        words.orientation = .vertical
        words.alignment = .leading
        words.spacing = 3
        let row = NSStackView(views: [icon, words])
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 12
        row.edgeInsets = NSEdgeInsets(top: 8, left: 6, bottom: 22, right: 6)
        return row
    }

    private func facetRow(_ facet: FMFacet, index: Int) -> NSView {
        let colors = [Neon.cyan, Neon.purple, Neon.green, Neon.orange, Neon.red]
        let color = colors[index % colors.count]
        let symbol = NSImageView()
        symbol.image = NSImage(systemSymbolName: facet.kind == "person" ? "person.fill" : "number",
                               accessibilityDescription: facet.label)
        symbol.contentTintColor = color
        symbol.translatesAutoresizingMaskIntoConstraints = false
        symbol.widthAnchor.constraint(equalToConstant: 26).isActive = true
        symbol.heightAnchor.constraint(equalToConstant: 26).isActive = true
        let name = NSTextField(labelWithString: facet.label)
        name.font = .systemFont(ofSize: 15, weight: .semibold)
        name.textColor = Neon.text
        let pathNames = facet.paths.prefix(3).map { ($0 as NSString).lastPathComponent }
        let context = pathNames.isEmpty
            ? "No linked files yet"
            : pathNames.joined(separator: "  ·  ")
        let detail = NSTextField(labelWithString: context)
        detail.font = .systemFont(ofSize: 11)
        detail.textColor = Neon.dim
        detail.lineBreakMode = .byTruncatingMiddle
        let words = NSStackView(views: [name, detail])
        words.orientation = .vertical
        words.alignment = .leading
        words.spacing = 3
        let count = NSTextField(labelWithString: "\(facet.count) item\(facet.count == 1 ? "" : "s")")
        count.font = .systemFont(ofSize: 11, weight: .medium)
        count.textColor = color
        let chevron = NSImageView()
        chevron.image = NSImage(systemSymbolName: "chevron.right", accessibilityDescription: "Explore")
        chevron.contentTintColor = Neon.dim
        let row = NSStackView(views: [symbol, words, NSView(), count, chevron])
        row.orientation = .horizontal
        row.alignment = .centerY
        row.spacing = 12
        row.edgeInsets = NSEdgeInsets(top: 13, left: 8, bottom: 13, right: 12)
        row.identifier = NSUserInterfaceItemIdentifier("facet:\(facet.label)")
        row.addGestureRecognizer(NSClickGestureRecognizer(target: self,
                                                           action: #selector(facetClicked(_:))))
        let separator = NSBox()
        separator.boxType = .separator
        let wrap = NSStackView(views: [row, separator])
        wrap.orientation = .vertical
        wrap.alignment = .leading
        wrap.spacing = 0
        coupleWidthToViewport(row, wrap)
        coupleWidthToViewport(separator, wrap)
        return wrap
    }

    func loadFacets(_ kind: String, into stack: TopAlignedStackView) {
        setStatus("organizing \(kind)…", busy: true)
        let requestedDay = selectedDayISO
        var args = ["facets", kind, "--json"]
        if let day = requestedDay, !day.isEmpty { args += ["--date", day] }
        Backend.decode(args, FMFacetsResponse.self) { [weak self, weak stack] result, error in
            guard let self = self, let stack = stack else { return }
            guard self.selectedDayISO == requestedDay else { return }
            stack.arrangedSubviews.forEach { $0.removeFromSuperview() }
            let isPeople = kind == "people"
            stack.addArrangedSubview(self.semanticHeader(
                isPeople ? "People" : "Topics",
                subtitle: isPeople
                    ? "Files, conversations, and projects connected to people on \(self.selectedDayISO ?? "all dates")."
                    : "The ideas and projects observed on \(self.selectedDayISO ?? "all dates").",
                symbol: isPeople ? "person.2.fill" : "point.3.connected.trianglepath.dotted",
                color: isPeople ? Neon.green : Neon.purple
            ))
            guard let result = result else {
                let failed = NSTextField(wrappingLabelWithString: "Couldn’t load \(kind). \(error ?? "")")
                failed.textColor = Neon.orange
                stack.addArrangedSubview(failed)
                self.setStatus("\(kind) unavailable", busy: false)
                return
            }
            if result.facets.isEmpty {
                let emptyIcon = NSImageView()
                emptyIcon.image = NSImage(
                    systemSymbolName: isPeople ? "person.crop.circle.badge.plus" : "sparkles",
                    accessibilityDescription: "No \(kind) yet"
                )
                emptyIcon.contentTintColor = isPeople ? Neon.green : Neon.purple
                emptyIcon.translatesAutoresizingMaskIntoConstraints = false
                emptyIcon.widthAnchor.constraint(equalToConstant: 42).isActive = true
                emptyIcon.heightAnchor.constraint(equalToConstant: 42).isActive = true
                let emptyTitle = NSTextField(labelWithString:
                    isPeople ? "No people linked yet" : "No topics linked yet")
                emptyTitle.font = .systemFont(ofSize: 16, weight: .semibold)
                emptyTitle.textColor = Neon.text
                let empty = NSTextField(wrappingLabelWithString: result.empty_message)
                empty.font = .systemFont(ofSize: 13)
                empty.textColor = Neon.dim
                empty.maximumNumberOfLines = 0
                let hint = NSTextField(wrappingLabelWithString: isPeople
                    ? "Add a tag like person:Ada to a file or conversation. LIST will connect it here automatically."
                    : "Meaningful project and file tags will appear here automatically.")
                hint.font = .systemFont(ofSize: 11)
                hint.textColor = Neon.cyan
                hint.maximumNumberOfLines = 0
                let emptyState = NSStackView(views: [emptyIcon, emptyTitle, empty, hint])
                emptyState.orientation = .vertical
                emptyState.alignment = .leading
                emptyState.spacing = 9
                emptyState.edgeInsets = NSEdgeInsets(top: 26, left: 10, bottom: 10, right: 10)
                stack.addArrangedSubview(emptyState)
                emptyState.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -24).isActive = true
            } else {
                for (index, facet) in result.facets.enumerated() {
                    let row = self.facetRow(facet, index: index)
                    stack.addArrangedSubview(row)
                    row.widthAnchor.constraint(equalTo: stack.widthAnchor, constant: -16).isActive = true
                }
            }
            self.setStatus("\(result.facets.count) \(kind) · click to explore related files", busy: false)
        }
    }

    @objc private func facetClicked(_ gesture: NSClickGestureRecognizer) {
        guard let raw = gesture.view?.identifier?.rawValue, raw.hasPrefix("facet:") else { return }
        searchField.stringValue = String(raw.dropFirst("facet:".count))
        showMode(.files)
        runSearch()
    }
}
