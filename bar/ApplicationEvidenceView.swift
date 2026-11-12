import AppKit
import SwiftUI

struct ApplicationReleaseEvidence: Decodable, Identifiable {
    let id: String
    let kind: String
    let target: String
    let label: String
    let added_at: String?
    let available: Bool?
    let sha256: String?
}

private struct EvidenceMutation: Decodable {
    struct Application: Decodable { let steps: [ReleaseStep] }
    let application: Application
}

private final class ApplicationEvidenceModel: ObservableObject {
    let applicationID: String
    let onChanged: () -> Void
    @Published var step: ReleaseStep
    @Published var title: String
    @Published var notes: String
    @Published var blocker: String
    @Published var link = ""
    @Published var linkLabel = ""
    @Published var busy = false
    @Published var error: String?

    init(applicationID: String, step: ReleaseStep, onChanged: @escaping () -> Void) {
        self.applicationID = applicationID
        self.step = step
        self.title = step.title
        self.notes = step.notes ?? ""
        self.blocker = step.blocker ?? ""
        self.onChanged = onChanged
    }

    var canSave: Bool {
        !busy && !title.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty &&
        title.count <= 300 && notes.count <= 4000 && blocker.count <= 2000
    }
    var detailsChanged: Bool { title != step.title || notes != (step.notes ?? "") || blocker != (step.blocker ?? "") }
    var hasLinkDraft: Bool { !link.isEmpty || !linkLabel.isEmpty }

    private func mutate(_ action: String, payload: [String: Any], completion: (() -> Void)? = nil) {
        guard !busy else { return }
        do {
            var fields = payload
            fields["step_id"] = step.id
            let data = try JSONSerialization.data(withJSONObject: fields)
            guard let json = String(data: data, encoding: .utf8) else { return }
            busy = true
            error = nil
            Backend.decode(["applications", action, "--id", applicationID, "--payload", json], EvidenceMutation.self) { [weak self] response, error in
                guard let self else { return }
                self.busy = false
                self.error = error
                guard let updated = response?.application.steps.first(where: { $0.id == self.step.id }) else {
                    if error == nil { self.error = "This requirement is no longer in the application. Close this sheet and refresh the project." }
                    return
                }
                self.step = updated
                // Attaching a file must not discard notes that are still being edited.
                if action == "step-update" {
                    self.title = updated.title
                    self.notes = updated.notes ?? ""
                    self.blocker = updated.blocker ?? ""
                }
                self.onChanged()
                completion?()
            }
        } catch { self.error = error.localizedDescription }
    }

    func save(completion: @escaping () -> Void) {
        guard canSave else { return }
        mutate("step-update", payload: ["title": title, "notes": notes, "blocker": blocker], completion: completion)
    }

    func addFile() {
        guard !busy else { return }
        let panel = NSOpenPanel()
        panel.title = "Attach release evidence"
        panel.message = "Choose a test result, report, screenshot, or other evidence file up to 20 MB. List keeps a private copy."
        panel.prompt = "Attach Evidence"
        panel.canChooseDirectories = false
        panel.canChooseFiles = true
        panel.allowsMultipleSelection = false
        guard panel.runModal() == .OK, let url = panel.url else { return }
        mutate("evidence-add", payload: ["path": url.path])
    }

    func addLink() {
        let value = link.trimmingCharacters(in: .whitespacesAndNewlines)
        guard !value.isEmpty else { return }
        mutate("evidence-add", payload: ["url": value, "label": linkLabel]) { [weak self] in
            self?.link = ""
            self?.linkLabel = ""
        }
    }

    func remove(_ evidence: ApplicationReleaseEvidence) {
        mutate("evidence-remove", payload: ["evidence_id": evidence.id])
    }
}

struct ApplicationEvidenceView: View {
    @StateObject private var model: ApplicationEvidenceModel
    @State private var confirmDiscard = false
    let onClose: () -> Void

    init(applicationID: String, step: ReleaseStep, onChanged: @escaping () -> Void, onClose: @escaping () -> Void) {
        _model = StateObject(wrappedValue: ApplicationEvidenceModel(applicationID: applicationID, step: step, onChanged: onChanged))
        self.onClose = onClose
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 16) {
            HStack {
                VStack(alignment: .leading, spacing: 5) {
                    Text("Review this requirement").font(.system(size: 23, weight: .bold))
                    Text(reviewDescription).font(.system(size: 11)).foregroundColor(.secondary)
                }
                Spacer()
                if model.busy { ProgressView().controlSize(.small) }
            }
            ScrollView {
                VStack(alignment: .leading, spacing: 13) {
                    TextField("Requirement", text: $model.title).textFieldStyle(.roundedBorder)
                        .accessibilityLabel("Release requirement title").disabled(model.busy)
                    Text("Review notes").font(.system(size: 12, weight: .semibold))
                    Text("What did you test, on which version or device, and what happened?")
                        .font(.system(size: 11)).foregroundColor(.secondary)
                    TextEditor(text: $model.notes).font(.system(size: 12)).frame(height: 80)
                        .border(Color.gray.opacity(0.3)).accessibilityLabel("Release review notes").disabled(model.busy)
                    Text("Still blocked by").font(.system(size: 12, weight: .semibold))
                    TextEditor(text: $model.blocker).font(.system(size: 12)).frame(height: 48)
                        .border(Color.gray.opacity(0.3)).accessibilityLabel("Release blocker").disabled(model.busy)
                    Text("Saving a blocker reopens this requirement. Notes and attachments do not mark it complete.")
                        .font(.system(size: 10)).foregroundColor(.secondary)
                    Divider()
                    HStack {
                        Text("Evidence").font(.system(size: 13, weight: .semibold))
                        Spacer()
                        Button { model.addFile() } label: { Label("Attach File", systemImage: "paperclip") }.disabled(model.busy)
                    }
                    let attachments = model.step.evidence ?? []
                    if attachments.isEmpty {
                        Text("Attach a result, report or screenshot, or save a link below.")
                            .font(.system(size: 12)).foregroundColor(.secondary).padding(.vertical, 5)
                    }
                    ForEach(attachments) { evidence in evidenceRow(evidence) }
                    VStack(alignment: .leading, spacing: 8) {
                        TextField("https://…", text: $model.link).textFieldStyle(.roundedBorder)
                            .accessibilityLabel("Evidence URL").disabled(model.busy)
                        HStack {
                            TextField("Link label (optional)", text: $model.linkLabel).textFieldStyle(.roundedBorder).disabled(model.busy)
                            Button("Add Link") { model.addLink() }
                                .disabled(model.busy || model.link.trimmingCharacters(in: .whitespacesAndNewlines).isEmpty)
                        }
                        Text("Links are saved without fetching them. Files and links are attached immediately; save your notes separately.")
                            .font(.system(size: 10)).foregroundColor(.secondary)
                    }.padding(11).background(Color.white.opacity(0.035)).cornerRadius(8)
                }.padding(.trailing, 8)
            }.frame(maxHeight: .infinity)
            if model.title.count > 300 || model.notes.count > 4000 || model.blocker.count > 2000 {
                Text("Use up to 300 characters for the requirement, 4,000 for notes, and 2,000 for the blocker.")
                    .font(.system(size: 11)).foregroundColor(.orange)
            }
            if let error = model.error { Text(error).font(.system(size: 11)).foregroundColor(.orange).textSelection(.enabled) }
            HStack {
                Text("Completion stays a separate checklist action.").font(.system(size: 10)).foregroundColor(.secondary)
                Spacer()
                Button("Close") {
                    if model.detailsChanged || model.hasLinkDraft { confirmDiscard = true } else { onClose() }
                }.keyboardShortcut(.cancelAction).disabled(model.busy)
                Button("Save Requirement") { model.save(completion: onClose) }
                    .buttonStyle(.borderedProminent).keyboardShortcut(.defaultAction).disabled(!model.canSave || model.hasLinkDraft)
            }
            if model.hasLinkDraft {
                Text("Add the link or clear its fields before saving this requirement.")
                    .font(.system(size: 11)).foregroundColor(.orange)
            }
        }.padding(24).frame(width: 590, height: 650).preferredColorScheme(.dark)
            .alert("Discard unsaved edits?", isPresented: $confirmDiscard) {
                Button("Keep Editing", role: .cancel) {}
                Button("Discard Edits", role: .destructive, action: onClose)
            } message: { Text("Attached evidence is already saved. The unsaved title, notes, blocker and unadded link will be discarded.") }
    }

    private var reviewDescription: String {
        if !model.step.done { return "Not complete · review the evidence before checking it off" }
        guard let raw = model.step.reviewed_at, let date = ISO8601DateFormatter().date(from: raw) else {
            return "Marked complete · no review date recorded"
        }
        return "Marked complete " + date.formatted(date: .abbreviated, time: .shortened)
    }

    private func evidenceRow(_ evidence: ApplicationReleaseEvidence) -> some View {
        HStack(alignment: .top, spacing: 10) {
            Image(systemName: evidence.kind == "url" ? "link" : "doc.text").foregroundColor(.cyan)
            VStack(alignment: .leading, spacing: 4) {
                Text(evidence.label).font(.system(size: 12, weight: .medium)).lineLimit(2)
                Text(evidence.kind == "url" ? evidence.target : evidence.available == false ? "Local copy unavailable" : "Copied into List")
                    .font(.system(size: 10)).foregroundColor(evidence.available == false ? .orange : .secondary).lineLimit(2)
            }
            Spacer(minLength: 4)
            if evidence.kind == "file" {
                Button("Reveal") { NSWorkspace.shared.activateFileViewerSelecting([URL(fileURLWithPath: evidence.target)]) }
                    .disabled(evidence.available == false)
            } else {
                Button("Open Link") {
                    if let url = URL(string: evidence.target), ["http", "https"].contains(url.scheme?.lowercased() ?? ""),
                       url.host != nil, url.user == nil, url.password == nil { NSWorkspace.shared.open(url) }
                }
            }
            Button { model.remove(evidence) } label: { Image(systemName: "minus.circle") }
                .buttonStyle(.plain).help("Remove this reference; keep the original and copied file").disabled(model.busy)
        }.padding(10).background(Color.white.opacity(0.035)).cornerRadius(7)
    }
}
