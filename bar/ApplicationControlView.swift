import AppKit
import SwiftUI

private struct ApplicationRunState: Decodable {
    let status: String
    let packet: String?
    let current_role: String?
    let completed_stages: Int?
    let total_stages: Int?
    let detail: String?
    let handoff: String?
    let handoff_available: Bool?
    let can_start: Bool?
    let can_archive: Bool?
    let review: String?
    let outreach_project_id: String?
    let outreach_name: String?
    var active: Bool { ["queued", "preflighting", "running", "pausing", "stopping", "stop_requested"].contains(status) }
    var resumable: Bool { packet != nil && status != "completed" }
    var canStart: Bool { can_start == true }
    var hasHandoff: Bool {
        handoff_available != false && !(handoff ?? "").trimmingCharacters(in: .whitespacesAndNewlines).isEmpty
    }
    var handoffText: String {
        if hasHandoff { return handoff! }
        let explanation = (detail ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
        return "Handoff unavailable.\n\n" + (explanation.isEmpty
            ? "Refresh the mission status for details before continuing this plan."
            : explanation)
    }
}
private struct OutreachBusinessList: Decodable { let businesses: [OutreachBusiness] }
private struct ApplicationMissionHistory: Decodable { let missions: [ApplicationSavedMission] }
private struct ApplicationSavedMission: Decodable, Identifiable {
    let mission_id: String
    let packet: String
    let mode: String
    let saved_at: String
    let current: Bool
    var id: String { packet }
    var title: String { mode == "build" ? "Build plan" : "Project analysis" }
    var savedDate: String {
        let parser = ISO8601DateFormatter()
        guard let date = parser.date(from: saved_at) else { return saved_at.isEmpty ? "Earlier saved mission" : saved_at }
        return date.formatted(date: .abbreviated, time: .shortened)
    }
}
private struct OutreachBusiness: Decodable, Identifiable {
    let id: String
    let name: String
    let goal: String
}

private final class ApplicationControlModel: ObservableObject {
    let applicationID: String
    @Published var state: ApplicationRunState?
    @Published var busy = false
    @Published var error: String?
    @Published var statusError: String?
    @Published var businesses: [OutreachBusiness] = []
    @Published var showingBusinesses = false
    @Published var showingHandoff = false
    @Published var showingReview = false
    @Published var showingHistory = false
    @Published var missions: [ApplicationSavedMission] = []
    @Published var historicHandoff: ApplicationRunState?
    var pollInFlight = false
    var visible = true
    private var generation = 0
    private var refreshPending = false

    init(applicationID: String) { self.applicationID = applicationID }
    func refresh() {
        guard visible else { return }
        guard !busy, !pollInFlight else { refreshPending = true; return }
        refreshPending = false
        pollInFlight = true
        let request = generation
        Backend.decode(["application-ai", "status", "--id", applicationID], ApplicationRunState.self) { [weak self] state, error in
            guard let self else { return }
            self.pollInFlight = false
            defer { if self.refreshPending { self.refresh() } }
            guard request == self.generation else { return }
            if let state { self.state = state; self.statusError = nil }
            else if let error { self.statusError = error }
        }
    }
    func run(_ action: String) {
        guard !busy else { return }
        generation += 1
        busy = true
        error = nil
        var arguments = ["application-ai", action == "prepare" ? "analyze" : action, "--id", applicationID]
        if let packet = state?.packet { arguments += ["--packet", packet] }
        else { arguments.append("--expect-no-packet") }
        if action == "prepare" { arguments.append("--prepare-only") }
        Backend.decode(arguments, ApplicationRunState.self) { [weak self] state, error in
            guard let self else { return }
            self.busy = false
            defer { self.refresh() }
            self.error = error
            if let state { self.state = state }
        }
    }
    func loadBusinesses() {
        guard !busy else { return }
        busy = true
        error = nil
        Backend.decode(["application-ai", "businesses"], OutreachBusinessList.self) { [weak self] response, error in
            guard let self else { return }
            self.busy = false
            defer { if self.refreshPending { self.refresh() } }
            self.error = error
            if let response { self.businesses = response.businesses; self.showingBusinesses = true }
        }
    }
    func loadHistory() {
        guard !busy else { return }
        busy = true
        error = nil
        historicHandoff = nil
        Backend.decode(["application-ai", "history", "--id", applicationID], ApplicationMissionHistory.self) { [weak self] response, error in
            guard let self else { return }
            self.busy = false
            defer { if self.refreshPending { self.refresh() } }
            self.error = error
            if let response { self.missions = response.missions; self.showingHistory = true }
        }
    }
    func viewHandoff(_ mission: ApplicationSavedMission) {
        guard !busy else { return }
        busy = true
        error = nil
        Backend.decode(["application-ai", "handoff", "--id", applicationID, "--packet", mission.packet], ApplicationRunState.self) { [weak self] state, error in
            guard let self else { return }
            self.busy = false
            defer { if self.refreshPending { self.refresh() } }
            self.error = error
            if let state { self.historicHandoff = state }
        }
    }
    func restorePlan(_ packet: String, completion: @escaping () -> Void) {
        guard !busy else { return }
        generation += 1
        busy = true
        error = nil
        Backend.decode(["application-ai", "restore-plan", "--id", applicationID, "--packet", packet], ApplicationRunState.self) { [weak self] state, error in
            guard let self else { return }
            self.busy = false
            defer { self.refresh() }
            self.error = error
            if let state {
                self.state = state
                self.historicHandoff = nil
                self.showingHistory = false
                completion()
            }
        }
    }
    func link(_ business: OutreachBusiness?, completion: @escaping () -> Void) {
        guard !busy else { return }
        generation += 1
        busy = true
        let payload = ["outreach_project_id": business?.id ?? "", "outreach_name": business?.name ?? ""]
        guard let data = try? JSONSerialization.data(withJSONObject: payload), let json = String(data: data, encoding: .utf8) else { busy = false; return }
        Backend.runData(["applications", "update", "--id", applicationID, "--payload", json]) { [weak self] _, error in
            guard let self else { return }
            self.busy = false
            defer { self.refresh() }
            self.error = error
            if error == nil { self.showingBusinesses = false; completion() }
        }
    }
}

struct ApplicationControlView: View {
    @StateObject private var model: ApplicationControlModel
    let outreachName: String
    let onChanged: () -> Void
    private let timer = Timer.publish(every: 5, on: .main, in: .common).autoconnect()
    private var businessName: String {
        guard let state = model.state, state.resumable else { return outreachName }
        if let name = state.outreach_name, !name.isEmpty { return name }
        return state.outreach_project_id ?? ""
    }

    init(applicationID: String, outreachName: String, onChanged: @escaping () -> Void) {
        _model = StateObject(wrappedValue: ApplicationControlModel(applicationID: applicationID))
        self.outreachName = outreachName
        self.onChanged = onChanged
    }

    var body: some View {
        VStack(alignment: .leading, spacing: 13) {
            HStack {
                Image(systemName: "circle.hexagongrid.fill").foregroundColor(.cyan).font(.system(size: 24))
                VStack(alignment: .leading, spacing: 4) {
                    Text("FortuneWheel · Your project team").font(.system(size: 15, weight: .semibold))
                    Text("Business analyst · Designer · Architect · Programmer · QA · Outreach")
                        .font(.system(size: 10)).foregroundColor(Color(Neon.dim))
                }
                Spacer()
                if model.busy { ProgressView().controlSize(.small) }
                Button("Run History") { model.loadHistory() }.disabled(model.busy)
                Button { model.refresh() } label: { Image(systemName: "arrow.clockwise") }.help("Refresh FortuneWheel status")
            }
            Text("Analyze the real project, then build from the saved plan. Every role leaves reports, evidence, and an exact handoff for the next AI.")
                .font(.system(size: 12)).foregroundColor(Color(Neon.dim)).fixedSize(horizontal: false, vertical: true)
            HStack(spacing: 10) {
                Button { model.run("analyze") } label: { Label("Analyze Project", systemImage: "sparkle.magnifyingglass") }
                    .buttonStyle(.borderedProminent).disabled(model.busy || model.statusError != nil || model.state?.canStart != true || model.state?.resumable == true)
                    .help("Start FortuneWheel's professional assessment using your signed-in Claude account")
                Button("Build from Plan") { model.run("build") }
                    .disabled(model.busy || model.statusError != nil || model.state?.canStart != true || model.state?.status != "completed")
                    .help("Implement the analyzed release work in this application's project folder")
                if let state = model.state, state.status != "not_started" {
                    if state.active {
                        Button("Stop") { model.run("stop") }.disabled(model.busy)
                    } else if state.resumable {
                        Button("Resume") { model.run("resume") }.disabled(model.busy || !state.canStart || model.statusError != nil)
                    }
                    if state.packet != nil {
                        Button("AI Handoff") { model.showingHandoff = true }
                    } else if !state.canStart {
                        Button("Prepare AI Handoff") { model.run("prepare") }.disabled(model.busy)
                    }
                }
                Spacer(minLength: 0)
            }
            if let state = model.state, state.status != "not_started" {
                HStack(spacing: 8) {
                    Circle().fill(state.active ? Color.green : Color(Neon.dim)).frame(width: 6, height: 6)
                    Text(state.status.replacingOccurrences(of: "_", with: " ").capitalized)
                        .font(.system(size: 11, weight: .semibold))
                    if let role = state.current_role { Text("· " + role).font(.system(size: 11)) }
                    Spacer()
                    if let done = state.completed_stages, let total = state.total_stages {
                        Text("\(done)/\(total) stages").font(.system(size: 10, design: .monospaced))
                    }
                }.foregroundColor(Color(Neon.dim))
                if let detail = state.detail, !state.active {
                    Text(detail).font(.system(size: 10)).foregroundColor(Color(Neon.dim)).textSelection(.enabled)
                }
                if state.review?.isEmpty == false {
                    Button("Review Worker Blocker") { model.showingReview = true }.font(.system(size: 11))
                }
                if state.resumable && state.can_archive == true {
                    HStack(spacing: 10) {
                        Button("New Plan") { model.run("new-plan") }.disabled(model.busy || model.statusError != nil)
                            .help("Keep this mission in Run History and return to setup. No AI starts and no reports are deleted.")
                        Text("Keep these reports and return to project setup.")
                            .font(.system(size: 10)).foregroundColor(Color(Neon.dim))
                    }
                }
            }
            HStack {
                Label(businessName.isEmpty ? "Outreach · No business linked" : "Outreach · " + businessName, systemImage: "megaphone")
                    .font(.system(size: 11)).foregroundColor(Color(Neon.dim)).lineLimit(1)
                Spacer()
                Button(outreachName.isEmpty ? "Link Business" : "Change Business") { model.loadBusinesses() }
                    .disabled(model.busy || model.state == nil || model.statusError != nil || model.state?.resumable == true)
                Button("Open Outreach") { NSWorkspace.shared.open(FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("Applications/Outreach.app")) }
            }
            if model.state?.resumable == true {
                Text(model.state?.can_archive == true
                     ? "This mission keeps its original Outreach business. New Plan saves it to history so you can change the setup."
                     : "This mission keeps its original Outreach business while running or awaiting review.")
                    .font(.system(size: 10)).foregroundColor(Color(Neon.dim))
            }
            if let error = model.error ?? model.statusError {
                Text(error).font(.system(size: 11)).foregroundColor(.orange).textSelection(.enabled).fixedSize(horizontal: false, vertical: true)
            }
            Text("Runs use your FortuneWheel worker and Claude account. Outreach prepares drafts for review; release progress stays tied to your checklist.")
                .font(.system(size: 9)).foregroundColor(Color(Neon.dim))
        }.padding(17).background(Color.cyan.opacity(0.035)).cornerRadius(10)
            .overlay(RoundedRectangle(cornerRadius: 10).stroke(Color.cyan.opacity(0.19)))
            .onAppear { model.refresh() }
            .onReceive(timer) { _ in model.refresh() }
            .onReceive(NotificationCenter.default.publisher(for: .init("ListApplicationsVisibility"))) { notification in
                model.visible = notification.object as? Bool ?? true
                if model.visible { model.refresh() }
            }
            .sheet(isPresented: $model.showingBusinesses) { businessPicker }
            .sheet(isPresented: $model.showingHandoff) { handoff }
            .sheet(isPresented: $model.showingReview) { workerReview }
            .sheet(isPresented: $model.showingHistory) { runHistory }
    }

    private var businessPicker: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text("Link an Outreach business").font(.system(size: 22, weight: .bold))
            Text("FortuneWheel will use this exact business for the application’s outreach work.").font(.system(size: 12)).foregroundColor(.secondary)
            if model.businesses.isEmpty { Text("Create a business goal in Outreach, then return here to link it.").padding(.vertical) }
            ScrollView {
                VStack(alignment: .leading, spacing: 12) {
                    ForEach(model.businesses) { business in
                        Button { model.link(business, completion: onChanged) } label: {
                            VStack(alignment: .leading, spacing: 4) {
                                Text(business.name).font(.system(size: 14, weight: .semibold))
                                Text(business.goal).font(.system(size: 11)).foregroundColor(.secondary).lineLimit(2)
                            }.frame(maxWidth: .infinity, alignment: .leading).padding(10)
                        }.buttonStyle(.bordered).disabled(model.busy)
                    }
                }
            }.frame(maxHeight: 300)
            if let error = model.error { Text(error).foregroundColor(.orange).font(.system(size: 11)) }
            HStack {
                Button("Unlink") { model.link(nil, completion: onChanged) }.disabled(model.busy)
                Spacer()
                Button("Done") { model.showingBusinesses = false }.keyboardShortcut(.cancelAction)
            }
        }.padding(24).frame(width: 510).preferredColorScheme(.dark)
    }

    private var handoff: some View {
        handoffPanel(model.state, title: "AI handoff") { model.showingHandoff = false }
    }

    private func handoffPanel(_ state: ApplicationRunState?, title: String, historical: Bool = false,
                             restore: (() -> Void)? = nil, close: @escaping () -> Void) -> some View {
        VStack(alignment: .leading, spacing: 16) {
            Text(title).font(.system(size: 22, weight: .bold))
            if historical {
                Text("Saved for reference. Check the current plan before continuing any work.")
                    .font(.system(size: 12)).foregroundColor(.secondary)
                Label(state?.outreach_name ?? state?.outreach_project_id ?? "No Outreach business linked to this plan", systemImage: "megaphone")
                    .font(.system(size: 11)).foregroundColor(.secondary)
            }
            ScrollView {
                Text(state?.handoffText ?? "Handoff not loaded. Refresh the mission status before continuing.")
                    .font(.system(size: 12, design: .monospaced)).textSelection(.enabled).frame(maxWidth: .infinity, alignment: .leading)
            }.frame(height: 360)
            if let error = model.error {
                Text(error).font(.system(size: 11)).foregroundColor(.orange).textSelection(.enabled)
            }
            if let restore {
                HStack(spacing: 10) {
                    Button("Use This Plan", action: restore)
                        .disabled(model.busy || (model.state?.packet != nil && model.state?.can_archive != true))
                    Text("Restore this plan and its Outreach link without starting AI work.")
                        .font(.system(size: 10)).foregroundColor(.secondary)
                }
            }
            HStack {
                Button("Copy Handoff") {
                    let packet = state?.packet ?? ""
                    let context = historical
                        ? "This is a saved mission for reference. Check the current application plan and worker state; do not automatically resume or replay this history entry.\n"
                        : "Check the current mission and worker state before continuing; preserve evidence and unfinished work.\n"
                    let files = "MISSION_LOCK.md, DIRECTOR_STATE.json, STAGE_STATE.json and ACTION_PLAN.md"
                        + (state?.hasHandoff == true ? ", plus HANDOFF.md" : "")
                    let text = context + "Mission folder: \(packet)\nRead \(files).\n\n"
                        + (state?.handoffText ?? "Handoff not loaded. Refresh the mission status before continuing.")
                    model.error = nil
                    NSPasteboard.general.clearContents()
                    if !NSPasteboard.general.setString(text, forType: .string) {
                        model.error = "The handoff could not be copied. Try again."
                    }
                }.disabled(state?.packet == nil)
                Button("Open Reports") { if let path = state?.packet { NSWorkspace.shared.open(URL(fileURLWithPath: path)) } }
                Spacer()
                Button("Done", action: close).keyboardShortcut(.cancelAction)
            }
        }.padding(24).frame(width: 650).preferredColorScheme(.dark)
    }

    @ViewBuilder private var runHistory: some View {
        if let saved = model.historicHandoff {
            handoffPanel(saved, title: "Saved AI handoff", historical: true,
                         restore: restoreAction(for: saved)) { model.historicHandoff = nil }
        } else {
            VStack(alignment: .leading, spacing: 16) {
                HStack {
                    Text("Project run history").font(.system(size: 22, weight: .bold))
                    Spacer()
                    if model.busy { ProgressView().controlSize(.small) }
                }
                Text("Earlier plans, reports and handoffs stay here when you begin new work.")
                    .font(.system(size: 12)).foregroundColor(.secondary)
                ScrollView {
                    VStack(alignment: .leading, spacing: 10) {
                        if model.missions.isEmpty {
                            Text("No saved runs yet. Analyze the project or prepare an AI handoff to begin.")
                                .font(.system(size: 13)).foregroundColor(.secondary).padding(.vertical, 36)
                        }
                        ForEach(model.missions) { mission in
                            Button { model.viewHandoff(mission) } label: {
                                HStack {
                                    VStack(alignment: .leading, spacing: 5) {
                                        Text(mission.title).font(.system(size: 14, weight: .semibold))
                                        Text(mission.savedDate).font(.system(size: 11)).foregroundColor(.secondary)
                                    }
                                    Spacer()
                                    if mission.current { Text("CURRENT").font(.system(size: 9, weight: .bold)).foregroundColor(.cyan) }
                                    Image(systemName: "chevron.right").font(.system(size: 11)).foregroundColor(.secondary)
                                }.frame(maxWidth: .infinity, alignment: .leading).padding(11)
                            }.buttonStyle(.bordered).disabled(model.busy)
                        }
                    }.frame(maxWidth: .infinity, alignment: .leading)
                }.frame(height: 320)
                if let error = model.error { Text(error).font(.system(size: 11)).foregroundColor(.orange).textSelection(.enabled) }
                HStack {
                    Text("Opening a handoff does not start a run.").font(.system(size: 10)).foregroundColor(.secondary)
                    Spacer()
                    Button("Done") { model.showingHistory = false }.keyboardShortcut(.cancelAction)
                }
            }.padding(24).frame(width: 600).preferredColorScheme(.dark)
        }
    }

    private func restoreAction(for saved: ApplicationRunState) -> (() -> Void)? {
        guard let packet = saved.packet, packet != model.state?.packet else { return nil }
        return { model.restorePlan(packet, completion: onChanged) }
    }

    private var workerReview: some View {
        VStack(alignment: .leading, spacing: 16) {
            Text("FortuneWheel needs review").font(.system(size: 22, weight: .bold))
            ScrollView {
                Text(model.state?.review ?? model.state?.detail ?? "Refresh the worker status for details.")
                    .font(.system(size: 12, design: .monospaced)).textSelection(.enabled)
                    .frame(maxWidth: .infinity, alignment: .leading)
            }.frame(height: 330)
            HStack {
                Button("Open FortuneWheel") {
                    NSWorkspace.shared.open(FileManager.default.homeDirectoryForCurrentUser.appendingPathComponent("FortuneWheel/dist/FortuneWheel.app"))
                }
                Spacer()
                Button("Done") { model.showingReview = false }.keyboardShortcut(.cancelAction)
            }
        }.padding(24).frame(width: 650).preferredColorScheme(.dark)
    }
}
