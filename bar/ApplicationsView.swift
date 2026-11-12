import AppKit
import SwiftUI
import AVKit
import ImageIO
import UniformTypeIdentifiers

struct ReleaseStep: Decodable, Identifiable {
    let id: String
    let title: String
    let done: Bool
    let notes: String?
    let blocker: String?
    let reviewed_at: String?
    let evidence: [ApplicationReleaseEvidence]?
}

private struct ReleaseEvidenceSelection: Identifiable {
    let applicationID: String
    let step: ReleaseStep
    var id: String { applicationID + "/" + step.id }
}

private struct ProductMedia: Decodable, Identifiable {
    let id: String
    let kind: String
    let path: String
    let name: String
    let available: Bool
}

private struct ListProduct: Decodable, Identifiable {
    let id: String
    let name: String
    let project_path: String
    let platform: String
    let brief: String
    let focus: String
    let steps: [ReleaseStep]
    let media: [ProductMedia]
    let progress: Int
    let completed: Int
    let total: Int
    let xp: Int
    let xp_total: Int
    let stage: String
    let updated_at: String
    let outreach_name: String?

    var accent: Color {
        let palette: [Color] = [.cyan, .purple, .mint, .orange, .blue]
        return palette[name.utf8.reduce(0) { ($0 + Int($1)) % palette.count }]
    }
}

private struct ProductEnvelope: Decodable { let applications: [ListProduct] }
private struct ProductMutation: Decodable { let application: ListProduct }
private struct ReleaseBriefResponse: Decodable { let brief: String }

private final class ApplicationsModel: ObservableObject {
    @Published var products: [ListProduct] = []
    @Published var selection: String?
    @Published var query = ""
    @Published var busy = false
    @Published var error: String?
    @Published var showingEditor = false
    @Published var draft = ProductDraft()
    @Published var selectedMedia: ProductMedia?
    @Published var editingEvidence: ReleaseEvidenceSelection?
    @Published var copyNotice: String?
    let player = AVPlayer()
    private var generation = 0
    private var reloadPending = false

    init() {
        selection = UserDefaults.standard.string(forKey: "ListApplicationSelection")
    }

    var selected: ListProduct? { products.first { $0.id == selection } }
    var filtered: [ListProduct] {
        guard !query.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return products }
        return products.filter { [$0.name, $0.brief, $0.focus, $0.platform].joined(separator: " ").localizedCaseInsensitiveContains(query) }
    }

    func reload() {
        guard !busy else { reloadPending = true; return }
        reloadPending = false
        generation += 1
        let request = generation
        busy = true
        Backend.decode(["applications"], ProductEnvelope.self, key: "applications-load") { [weak self] response, error in
            guard let self, self.generation == request else { return }
            self.busy = false
            defer { self.drainReload() }
            self.error = error
            guard let response else { return }
            self.products = response.applications
            if !self.products.contains(where: { $0.id == self.selection }) {
                self.select(self.products.first?.id)
            }
        }
    }

    private func drainReload() {
        if reloadPending && !busy { reload() }
    }

    func select(_ id: String?) {
        player.pause()
        player.replaceCurrentItem(with: nil)
        selectedMedia = nil
        copyNotice = nil
        selection = id
        if let id { UserDefaults.standard.set(id, forKey: "ListApplicationSelection") }
        else { UserDefaults.standard.removeObject(forKey: "ListApplicationSelection") }
    }

    func mutate(_ action: String, id: String? = nil, payload: [String: Any] = [:], completion: (() -> Void)? = nil) {
        guard !busy else { return }
        do {
            let data = try JSONSerialization.data(withJSONObject: payload)
            guard let json = String(data: data, encoding: .utf8) else { return }
            var args = ["applications", action, "--payload", json]
            if let id = id ?? selection { args += ["--id", id] }
            busy = true
            error = nil
            Backend.decode(args, ProductMutation.self) { [weak self] response, error in
                guard let self else { return }
                self.busy = false
                defer { self.drainReload() }
                self.error = error
                guard let response else { return }
                let product = response.application
                self.products.removeAll { $0.id == product.id }
                if action != "archive" { self.products.append(product) }
                self.products.sort { $0.name.localizedCaseInsensitiveCompare($1.name) == .orderedAscending }
                if action == "archive" { self.select(self.products.first?.id) }
                else if action == "add" { self.query = ""; self.select(product.id) }
                completion?()
            }
        } catch { self.error = error.localizedDescription }
    }

    func add() {
        let panel = NSOpenPanel()
        panel.title = "Choose the application’s project folder"
        panel.prompt = "Add Application"
        panel.canChooseFiles = false
        panel.canChooseDirectories = true
        guard panel.runModal() == .OK, let url = panel.url else { return }
        draft = ProductDraft(name: url.lastPathComponent, path: url.path)
        showingEditor = true
    }

    func edit(_ product: ListProduct) {
        draft = ProductDraft(id: product.id, name: product.name, path: product.project_path,
                             platform: product.platform, brief: product.brief, focus: product.focus)
        showingEditor = true
    }

    func saveDraft() {
        let payload: [String: Any] = ["name": draft.name, "project_path": draft.path,
            "platform": draft.platform, "brief": draft.brief, "focus": draft.focus]
        mutate(draft.id == nil ? "add" : "update", id: draft.id, payload: payload) { [weak self] in
            self?.showingEditor = false
        }
    }

    func copyReleaseBrief(_ product: ListProduct) {
        guard !busy else { return }
        busy = true
        error = nil
        copyNotice = nil
        Backend.decode(["applications", "release-brief", "--id", product.id], ReleaseBriefResponse.self) { [weak self] response, error in
            guard let self else { return }
            self.busy = false
            defer { self.drainReload() }
            self.error = error
            guard let response else { return }
            NSPasteboard.general.clearContents()
            if NSPasteboard.general.setString(response.brief, forType: .string) {
                self.copyNotice = "Copied \(product.name)’s release brief."
            } else { self.error = "The release brief could not be copied. Try again." }
        }
    }

    func importMedia(_ kind: String) {
        let panel = NSOpenPanel()
        panel.title = kind == "cover" ? "Choose box art" : kind == "photo" ? "Add a product photo" : "Add a demo video"
        panel.allowedContentTypes = (kind == "video" ? ["mp4", "mov", "m4v"] : ["png", "jpg", "jpeg", "heic", "tiff", "webp"])
            .compactMap { UTType(filenameExtension: $0) }
        panel.canChooseDirectories = false
        guard panel.runModal() == .OK, let url = panel.url else { return }
        mutate("media-add", payload: ["kind": kind, "path": url.path])
    }

    func viewMedia(_ item: ProductMedia) {
        player.pause()
        selectedMedia = item
        player.replaceCurrentItem(with: item.kind == "video" && item.available
            ? AVPlayerItem(url: URL(fileURLWithPath: item.path)) : nil)
        if item.kind == "video" { player.play() }
    }
}

private struct ProductDraft {
    var id: String? = nil
    var name = ""
    var path = ""
    var platform = "macOS"
    var brief = ""
    var focus = ""
}

// Thumbnails are decoded once and bounded, including large imported screenshots.
private enum ProductImages {
    static let cache = NSCache<NSString, NSImage>()
    static let defaultPath = Bundle.main.url(forResource: "retro-memory", withExtension: "png")?.path
        ?? Backend.projectDir.appendingPathComponent("bar/assets/applications/retro-memory.png").path
    static func image(_ path: String) -> NSImage? {
        if let image = cache.object(forKey: path as NSString) { return image }
        guard let source = CGImageSourceCreateWithURL(URL(fileURLWithPath: path) as CFURL, nil),
              let thumb = CGImageSourceCreateThumbnailAtIndex(source, 0, [
                kCGImageSourceCreateThumbnailFromImageAlways: true,
                kCGImageSourceCreateThumbnailWithTransform: true,
                kCGImageSourceThumbnailMaxPixelSize: 1200,
              ] as CFDictionary) else { return nil }
        let image = NSImage(cgImage: thumb, size: .zero)
        cache.countLimit = 60
        cache.setObject(image, forKey: path as NSString)
        return image
    }
}

private struct ProductBox: View {
    let product: ListProduct
    let selected: Bool
    var body: some View {
        VStack(alignment: .leading, spacing: 10) {
            ZStack(alignment: .topLeading) {
                GeometryReader { geometry in
                    if let art = ProductImages.image(product.media.first { $0.kind == "cover" && $0.available }?.path ?? ProductImages.defaultPath) {
                        Image(nsImage: art).resizable().scaledToFill()
                            .frame(width: geometry.size.width, height: geometry.size.height).clipped()
                    } else { product.accent.opacity(0.15) }
                }
                LinearGradient(colors: [.black.opacity(0.65), .clear, .black.opacity(0.45)], startPoint: .top, endPoint: .bottom)
                HStack(spacing: 0) {
                    Rectangle().fill(product.accent.opacity(0.65)).frame(width: 7)
                    VStack(alignment: .leading, spacing: 7) {
                        Text("L U K E ’ S   L A B").font(.system(size: 7, weight: .bold)).foregroundColor(.white.opacity(0.75))
                        Text(product.name).font(.system(size: 23, weight: .heavy, design: .rounded))
                            .lineLimit(2).minimumScaleFactor(0.6).foregroundColor(.white)
                        Text(product.platform.uppercased()).font(.system(size: 8, weight: .bold, design: .monospaced)).foregroundColor(product.accent)
                        Spacer()
                        HStack {
                            Text("DEVELOPER EDITION").font(.system(size: 7, weight: .bold, design: .monospaced))
                            Spacer(minLength: 0)
                            Image(systemName: "opticaldisc").font(.system(size: 17))
                        }.foregroundColor(.white.opacity(0.85))
                    }.padding(13)
                }
            }
            .frame(width: 157, height: 208)
            .clipShape(RoundedRectangle(cornerRadius: 5))
            .overlay(RoundedRectangle(cornerRadius: 5).stroke(selected ? product.accent : .white.opacity(0.14), lineWidth: selected ? 2 : 1))
            .shadow(color: .black.opacity(0.35), radius: 6, x: 4, y: 5)
            HStack {
                Text(product.stage).font(.system(size: 10, weight: .medium)).lineLimit(1)
                Spacer(minLength: 2)
                Text("\(product.progress)%").font(.system(size: 11, weight: .bold, design: .monospaced))
            }.foregroundColor(selected ? product.accent : Color(Neon.dim))
            XPTrack(progress: product.progress, color: product.accent).frame(height: 4)
        }.frame(width: 157).padding(4)
    }
}

private struct XPTrack: View {
    let progress: Int
    let color: Color
    var body: some View {
        GeometryReader { geometry in
            ZStack(alignment: .leading) {
                Capsule().fill(Color.white.opacity(0.09))
                Capsule().fill(LinearGradient(colors: [color.opacity(0.6), color], startPoint: .leading, endPoint: .trailing))
                    .frame(width: geometry.size.width * CGFloat(max(0, min(100, progress))) / 100)
            }
        }.accessibilityLabel("Release checklist \(progress) percent complete")
    }
}

private struct ApplicationsScreen: View {
    @ObservedObject var model: ApplicationsModel
    @State private var newStep = ""
    @State private var archivePrompt = false

    var body: some View {
        ScrollView {
            VStack(alignment: .leading, spacing: 24) {
                header
                if let error = model.error {
                    HStack { Image(systemName: "exclamationmark.circle"); Text(error).textSelection(.enabled); Spacer(); Button("Retry") { model.reload() } }
                        .font(.system(size: 12)).foregroundColor(Color(Neon.orange)).padding(12)
                        .background(Color(Neon.panel)).cornerRadius(8)
                }
                if model.products.isEmpty && !model.busy {
                    VStack(spacing: 14) {
                        Image(systemName: "shippingbox").font(.system(size: 44)).foregroundColor(.cyan)
                        Text("Your next release starts here.").font(.system(size: 24, weight: .semibold))
                        Text("Give every app a box, a brief, and a path to release.").foregroundColor(Color(Neon.dim))
                        Button("Add your first application") { model.add() }.buttonStyle(.borderedProminent)
                    }.frame(maxWidth: .infinity).padding(.vertical, 90)
                } else {
                    shelf
                    if let product = model.selected, model.filtered.contains(where: { $0.id == product.id }) {
                        detail(product)
                    } else if model.filtered.isEmpty {
                        Text("No applications match your search.").foregroundColor(Color(Neon.dim)).padding(.vertical, 30)
                    } else {
                        Text("Select an application to see its brief and release checklist.").foregroundColor(Color(Neon.dim))
                    }
                }
            }.padding(28).frame(maxWidth: .infinity, alignment: .topLeading)
        }
        .background(Color(Neon.bg)).foregroundColor(Color(Neon.text))
        .preferredColorScheme(.dark)
        .sheet(isPresented: $model.showingEditor) { ProductEditor(model: model) }
        .sheet(item: $model.editingEvidence) { selected in
            ApplicationEvidenceView(applicationID: selected.applicationID, step: selected.step,
                                    onChanged: { model.reload() }, onClose: { model.editingEvidence = nil })
        }
        .alert("Archive this application?", isPresented: $archivePrompt) {
            Button("Cancel", role: .cancel) {}
            Button("Archive") { model.mutate("archive") }
        } message: { Text("Its brief, checklist, and media stay saved. Add the same project folder to bring it back.") }
        .onChange(of: model.selection) { _ in newStep = "" }
        .onDisappear { model.player.pause() }
    }

    private var header: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack(alignment: .top) {
                VStack(alignment: .leading, spacing: 6) {
                    Text("THE SOFTWARE SHELF").font(.system(size: 10, weight: .bold, design: .monospaced)).tracking(2).foregroundColor(.cyan)
                    Text("Applications").font(.system(size: 32, weight: .bold))
                    Text("What you’re building. What’s next. What’s ready for the world.")
                        .font(.system(size: 12)).foregroundColor(Color(Neon.dim))
                }
                Spacer()
                if model.busy { ProgressView().controlSize(.small).padding(6) }
                Button { model.add() } label: { Label("Add Application", systemImage: "plus") }
                    .buttonStyle(.borderedProminent).disabled(model.busy)
                    .accessibilityIdentifier("applications-add")
            }
            HStack {
                Text("\(model.products.count) APPS IN YOUR LAB").font(.system(size: 10, weight: .semibold, design: .monospaced)).foregroundColor(Color(Neon.dim))
                Spacer()
                HStack {
                    Image(systemName: "magnifyingglass").foregroundColor(Color(Neon.dim))
                    TextField("Find an application…", text: $model.query).textFieldStyle(.plain)
                        .accessibilityIdentifier("applications-search")
                }.padding(8).frame(width: 220).background(Color(Neon.elevated)).cornerRadius(7)
                Button { model.reload() } label: { Image(systemName: "arrow.clockwise") }.help("Refresh applications").disabled(model.busy)
            }
        }
    }

    private var shelf: some View {
        ScrollView(.horizontal, showsIndicators: true) {
            HStack(alignment: .top, spacing: 22) {
                ForEach(model.filtered) { product in
                    Button { model.select(product.id) } label: { ProductBox(product: product, selected: model.selection == product.id) }
                        .buttonStyle(.plain).accessibilityLabel("\(product.name), \(product.progress) percent, \(product.stage)")
                        .accessibilityIdentifier("application-\(product.id)")
                }
            }.padding(.vertical, 8)
        }
    }

    private func detail(_ product: ListProduct) -> some View {
        VStack(alignment: .leading, spacing: 20) {
            Divider().overlay(Color(Neon.border))
            HStack {
                VStack(alignment: .leading, spacing: 4) {
                    Text(product.name).font(.system(size: 26, weight: .bold))
                    Text(product.platform + "  ·  " + product.stage).font(.system(size: 11)).foregroundColor(product.accent)
                }
                Spacer()
                Button("Copy Release Brief") { model.copyReleaseBrief(product) }.disabled(model.busy)
                    .help("Copy the current brief, release checklist, blockers and evidence for the next AI")
                Button("Open Project") { NSWorkspace.shared.open(URL(fileURLWithPath: product.project_path)) }
                    .help(product.project_path)
                Button("Edit Brief") { model.edit(product) }.disabled(model.busy)
                    .accessibilityIdentifier("applications-edit")
                Menu {
                    Button("Change box art…") { model.importMedia("cover") }
                    Button("Archive application…") { archivePrompt = true }
                } label: { Image(systemName: "ellipsis") }.menuStyle(.borderlessButton).frame(width: 24).disabled(model.busy)
            }
            if let notice = model.copyNotice {
                Text(notice).font(.system(size: 11)).foregroundColor(product.accent)
            }
            ApplicationControlView(applicationID: product.id, outreachName: product.outreach_name ?? "", onChanged: { model.reload() })
                .id(product.id)
            HStack(alignment: .top, spacing: 26) {
                VStack(alignment: .leading, spacing: 20) {
                    VStack(alignment: .leading, spacing: 9) {
                        caption("THE BRIEF")
                        Text(product.brief.isEmpty ? "Add a short description of what this app does and who it’s for." : product.brief)
                            .font(.system(size: 13)).lineSpacing(4).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                    }
                    VStack(alignment: .leading, spacing: 8) {
                        Label("WORKING ON", systemImage: "hammer").font(.system(size: 10, weight: .bold, design: .monospaced)).foregroundColor(product.accent)
                        Text(product.focus.isEmpty ? "Set your current focus in Edit Brief so you know where to pick up." : product.focus)
                            .font(.system(size: 13)).lineSpacing(3).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
                    }.padding(14).frame(maxWidth: .infinity, alignment: .leading)
                        .background(product.accent.opacity(0.07)).cornerRadius(9)
                        .overlay(RoundedRectangle(cornerRadius: 9).stroke(product.accent.opacity(0.2)))
                    mediaGallery(product)
                }.frame(maxWidth: .infinity, alignment: .leading)
                checklist(product).frame(width: 290)
            }
        }
    }

    private func checklist(_ product: ListProduct) -> some View {
        VStack(alignment: .leading, spacing: 14) {
            HStack {
                caption("ROAD TO RELEASE")
                Spacer()
                Text("\(product.progress)%").font(.system(size: 26, weight: .bold, design: .rounded)).foregroundColor(product.accent)
            }
            XPTrack(progress: product.progress, color: product.accent).frame(height: 9)
            HStack {
                Text("\(product.xp) / \(product.xp_total) XP").font(.system(size: 11, weight: .bold, design: .monospaced)).foregroundColor(product.accent)
                Spacer()
                Text("\(product.completed) of \(product.total) complete").font(.system(size: 10)).foregroundColor(Color(Neon.dim))
            }
            Text(product.total == 0 ? "Add release steps to begin assessing readiness." : product.completed == product.total
                 ? "Checklist complete. Review the evidence before releasing." : "STILL NEEDED · \(product.total - product.completed)")
                .font(.system(size: 10, weight: .semibold)).foregroundColor(Color(Neon.dim))
            let blocked = product.steps.filter { !($0.blocker ?? "").isEmpty }.count
            if blocked > 0 {
                Label("\(blocked) \(blocked == 1 ? "blocker" : "blockers") to resolve", systemImage: "exclamationmark.circle")
                    .font(.system(size: 11, weight: .medium)).foregroundColor(.orange)
            }
            ForEach(product.steps) { step in
                VStack(alignment: .leading, spacing: 6) {
                Button {
                    model.mutate("step-set", payload: ["step_id": step.id, "done": !step.done])
                } label: {
                    HStack(alignment: .top, spacing: 9) {
                        Image(systemName: step.done ? "checkmark.circle.fill" : "circle")
                            .foregroundColor(step.done ? product.accent : Color(Neon.dim)).font(.system(size: 15))
                        Text(step.title).font(.system(size: 12)).multilineTextAlignment(.leading)
                            .strikethrough(step.done).foregroundColor(step.done ? Color(Neon.dim) : Color(Neon.text))
                            .fixedSize(horizontal: false, vertical: true)
                        Spacer(minLength: 0)
                    }.contentShape(Rectangle())
                }.buttonStyle(.plain).disabled(model.busy || (!step.done && !(step.blocker ?? "").isEmpty))
                    .accessibilityLabel("\(step.title), \(step.done ? "complete" : "incomplete")")
                    .contextMenu {
                        Button("Review notes & evidence…") { model.editingEvidence = ReleaseEvidenceSelection(applicationID: product.id, step: step) }
                        Button("Remove step") { model.mutate("step-remove", payload: ["step_id": step.id]) }
                    }
                HStack(spacing: 7) {
                    if let blocker = step.blocker, !blocker.isEmpty {
                        Text(blocker).font(.system(size: 10)).foregroundColor(.orange).lineLimit(2)
                    } else if let notes = step.notes, !notes.isEmpty {
                        Text(notes).font(.system(size: 10)).foregroundColor(Color(Neon.dim)).lineLimit(1)
                    }
                    Spacer(minLength: 0)
                    Button {
                        model.editingEvidence = ReleaseEvidenceSelection(applicationID: product.id, step: step)
                    } label: {
                        Label((step.evidence?.isEmpty == false) ? "Notes · \(step.evidence?.count ?? 0)" : "Notes & proof", systemImage: "doc.text.magnifyingglass")
                    }.buttonStyle(.plain).font(.system(size: 10)).foregroundColor(product.accent).fixedSize().disabled(model.busy)
                        .help("Review this requirement's notes, blocker, and evidence")
                }.padding(.leading, 24)
                }
            }
            HStack {
                TextField("Add a release requirement…", text: $newStep).textFieldStyle(.plain).font(.system(size: 11))
                    .onSubmit { addStep() }.accessibilityIdentifier("applications-new-step")
                Button { addStep() } label: { Image(systemName: "plus.circle.fill") }
                    .buttonStyle(.plain).disabled(model.busy || newStep.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                    .accessibilityLabel("Add release requirement")
            }.padding(9).background(Color(Neon.bg)).cornerRadius(6)
            Text("100 XP per completed requirement. Notes and proof do not mark work complete; resolve blockers before checking it off.")
                .font(.system(size: 10)).foregroundColor(Color(Neon.dim)).fixedSize(horizontal: false, vertical: true)
        }.padding(16).background(Color(Neon.panel)).cornerRadius(10)
            .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color(Neon.border)))
    }

    private func addStep() {
        guard !newStep.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty else { return }
        model.mutate("step-add", payload: ["title": newStep]) { newStep = "" }
    }

    private func mediaGallery(_ product: ListProduct) -> some View {
        VStack(alignment: .leading, spacing: 12) {
            HStack {
                caption("PRODUCT PHOTOS & DEMO")
                Spacer()
                Menu {
                    Button("Product photo…") { model.importMedia("photo") }
                    Button("Demo video…") { model.importMedia("video") }
                    Button("Box art…") { model.importMedia("cover") }
                } label: { Label("Add Media", systemImage: "plus") }.fixedSize().disabled(model.busy)
            }
            if let media = model.selectedMedia {
                if !media.available {
                    Text("This media file is unavailable. Import it again to restore the preview.").foregroundColor(Color(Neon.orange))
                } else if media.kind == "video" {
                    ProductVideo(player: model.player).frame(height: 230).cornerRadius(8)
                } else if let photo = ProductImages.image(media.path) {
                    Image(nsImage: photo).resizable().scaledToFit().frame(maxWidth: .infinity, maxHeight: 260).cornerRadius(8)
                } else { Text("This image could not be decoded. Try a PNG or JPEG.").foregroundColor(Color(Neon.orange)) }
            }
            let media = product.media.filter { $0.kind != "cover" }
            if media.isEmpty {
                HStack(spacing: 14) {
                    Image(systemName: "photo.on.rectangle.angled").font(.system(size: 30)).foregroundColor(product.accent.opacity(0.7))
                    VStack(alignment: .leading, spacing: 5) {
                        Text("Show what you’re making.").font(.system(size: 13, weight: .medium))
                        Text("Add screenshots, product photos, and a demo video.").font(.system(size: 11)).foregroundColor(Color(Neon.dim))
                    }
                }.frame(maxWidth: .infinity, alignment: .leading).padding(22)
                    .background(Color(Neon.panel)).cornerRadius(9)
            } else {
                ScrollView(.horizontal) {
                    HStack(spacing: 10) {
                        ForEach(media) { item in
                            Button { model.viewMedia(item) } label: {
                                VStack(alignment: .leading, spacing: 6) {
                                    ZStack {
                                        RoundedRectangle(cornerRadius: 7).fill(Color(Neon.elevated))
                                        if item.kind == "photo", item.available, let image = ProductImages.image(item.path) {
                                            Image(nsImage: image).resizable().scaledToFill().frame(width: 130, height: 78).clipped().cornerRadius(7)
                                        } else { Image(systemName: item.available ? "play.circle.fill" : "exclamationmark.triangle").font(.system(size: 28)).foregroundColor(product.accent) }
                                    }.frame(width: 130, height: 78)
                                    Text(item.name).font(.system(size: 10)).lineLimit(1).frame(width: 130, alignment: .leading)
                                }
                            }.buttonStyle(.plain).help(item.name)
                                .contextMenu {
                                    Button("Remove from application") {
                                        model.mutate("media-remove", payload: ["media_id": item.id]) {
                                            if model.selectedMedia?.id == item.id { model.player.pause(); model.selectedMedia = nil }
                                        }
                                    }
                                }
                        }
                    }.padding(.bottom, 5)
                }
            }
        }
    }

    private func caption(_ text: String) -> some View {
        Text(text).font(.system(size: 10, weight: .bold, design: .monospaced)).tracking(0.8).foregroundColor(Color(Neon.dim))
    }
}

private struct ProductEditor: View {
    @ObservedObject var model: ApplicationsModel
    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text(model.draft.id == nil ? "Add Application" : "Edit Application").font(.system(size: 24, weight: .bold))
            Text(model.draft.path).font(.system(size: 11)).foregroundColor(.secondary).lineLimit(2)
            TextField("Application name", text: $model.draft.name).textFieldStyle(.roundedBorder)
                .accessibilityLabel("Application name")
            TextField("Platform · macOS, iOS, Windows, Web…", text: $model.draft.platform).textFieldStyle(.roundedBorder)
            Text("The brief").font(.system(size: 12, weight: .semibold))
            TextEditor(text: $model.draft.brief).font(.system(size: 13)).frame(height: 95).border(Color.gray.opacity(0.3)).accessibilityLabel("Application brief")
            Text("What are you working on next?").font(.system(size: 12, weight: .semibold))
            TextEditor(text: $model.draft.focus).font(.system(size: 13)).frame(height: 70).border(Color.gray.opacity(0.3)).accessibilityLabel("Current work")
            if let error = model.error { Text(error).font(.system(size: 11)).foregroundColor(.orange) }
            HStack {
                Spacer()
                Button("Cancel") { model.showingEditor = false }.keyboardShortcut(.cancelAction).disabled(model.busy)
                Button(model.busy ? "Saving…" : "Save Application") { model.saveDraft() }
                    .buttonStyle(.borderedProminent).keyboardShortcut(.defaultAction)
                    .disabled(model.busy || model.draft.name.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
            }
        }.padding(28).frame(width: 510).preferredColorScheme(.dark)
    }
}

private struct ProductVideo: NSViewRepresentable {
    let player: AVPlayer
    func makeNSView(context: Context) -> AVPlayerView {
        let view = AVPlayerView()
        view.controlsStyle = .inline
        view.player = player
        return view
    }
    func updateNSView(_ view: AVPlayerView, context: Context) { view.player = player }
    static func dismantleNSView(_ view: AVPlayerView, coordinator: ()) { view.player?.pause(); view.player = nil }
}

final class ApplicationsPane: NSView {
    private let model = ApplicationsModel()
    override init(frame frameRect: NSRect) {
        super.init(frame: frameRect)
        let host = NSHostingView(rootView: ApplicationsScreen(model: model))
        // Default sizingOptions publish SwiftUI's min size as REQUIRED
        // constraints; because every pane stays installed in the content
        // container, that minimum becomes a hard floor on the WINDOW's
        // width even when this pane is hidden. The pane is edge-pinned —
        // AppKit dictates the size, SwiftUI adapts.
        if #available(macOS 13.0, *) { host.sizingOptions = [] }
        host.translatesAutoresizingMaskIntoConstraints = false
        addSubview(host)
        NSLayoutConstraint.activate([
            host.leadingAnchor.constraint(equalTo: leadingAnchor), host.trailingAnchor.constraint(equalTo: trailingAnchor),
            host.topAnchor.constraint(equalTo: topAnchor), host.bottomAnchor.constraint(equalTo: bottomAnchor),
        ])
    }
    required init?(coder: NSCoder) { fatalError("init(coder:) unused") }
    func reload() {
        model.reload()
        NotificationCenter.default.post(name: .init("ListApplicationsVisibility"), object: true)
    }
    func pause() {
        model.player.pause()
        NotificationCenter.default.post(name: .init("ListApplicationsVisibility"), object: false)
    }
}
