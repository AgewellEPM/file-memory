import AppKit
import AVFoundation
import Darwin
import Foundation
import ServiceManagement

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
    let thumbnail_path: String?
}

struct FMIndexedFile: Decodable {
    let file_path: String
    let last_seen_at: String?
}

struct FMResponse: Decodable {
    let entries: [FMEntry]
    let files: [FMIndexedFile]?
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

struct FMResearchSource: Decodable {
    let file_path: String
    let name: String
    let summary: String
    let project: String?
}

struct FMResearchResponse: Decodable {
    let query: String
    let date: String?
    let summary: String
    let provider: String?
    let project_paths: [String]?
    let sources: [FMResearchSource]
    let entries: [FMEntry]
    let error: String?
}

struct FMInfo: Decodable { let version: String; let base_dir: String }

// MARK: Perslis estate / physical legacy lab

struct PerslisSystemRegistry: Decodable {
    let vm_dir: String?
    let systems: [String: PerslisRegisteredSystem]
}

struct PerslisRegisteredSystem: Decodable {
    let kind: String?
    let backend: String?
    let image: String?
    let qmp: String?
    let name: String?
    let ready_hint: String?
    let notes: String?
    let vnc_display: Int?
    let profile: String?
    let memory_mb: Int?
    let smp: Int?
    let cpu: String?
}

struct FMVMUsageMachine: Decodable {
    let system_id: String
    let sessions: Int
    let seconds: Int
    let first_seen: String
    let last_seen: String
    let frames: Int
}

struct FMVMUsageResponse: Decodable {
    let date: String
    let total_sessions: Int
    let total_seconds: Int
    let machines: [FMVMUsageMachine]
}

// Everything needed to boot a registered QEMU system exactly as the
// registry describes it — no guessed profiles, no default flags.
struct VMLaunchSpec {
    let systemID: String
    let imagePath: String
    let profile: String?
    let vncDisplay: Int?
    let qmpSocket: String?
    let memoryMB: Int?
    let smp: Int?
    let cpu: String?
}

struct PhysicalLabNetworkPlane: Codable {
    var state: String
    var detail: String
}

struct PhysicalLabMachine: Codable {
    var perslis_id: String
    var os: String
    var hostname: String
    var address: String
    var vnc_port: Int?
    var video: String
    var input: [String]
    var network: String
    var disk: String
    var known_apps: [String]
    var baseline_image: String
    var transports: [String]
    var automation_level: String
    var observed: Bool
    var connected: Bool
    var authorized_to_operate: Bool
}

struct PhysicalLabRegistry: Codable {
    var schema: String
    var target_slots: Int
    var default_policy: String
    var network_planes: [String: PhysicalLabNetworkPlane]
    var machines: [PhysicalLabMachine]
}

struct EstateMachineRow {
    let id: String
    let name: String
    let operatingSystem: String
    let transport: String
    let physical: Bool
    let observed: Bool
    let connected: Bool
    let authorization: String
    let evidence: String
    let detail: String
    let blocker: String?
    let vncHost: String?
    let vncPort: Int?
    var vm: VMLaunchSpec? = nil
}

struct FMDay: Decodable {
    let date: String
    let weekday: String
    let label: String
    let pretty: String
    let count: Int
    let has_journal: Bool
}
struct FMDays: Decodable { let days: [FMDay]; let today: String }

struct FMDayChangedFile: Decodable {
    let path: String
    let project: String?
    let occurred_at: String
    let change: String
}

struct FMDayCommit: Decodable {
    let time: String
    let subject: String
}

struct FMDayProjectChange: Decodable {
    let name: String
    let repo: String?
    let commits: [FMDayCommit]
    let files: [String]
    let created: Int
    let modified: Int
    let deleted: Int
}

struct FMDayDigest: Decodable {
    let date: String
    let generated_at: String
    let narrative: String
    let items_captured: Int
    let screenshots: Int
    let conversations: Int
    let notes: Int
    let active_seconds: Int
    let active_time: String
    let focus_level: String
    let engaged_seconds: Int?
    let engaged_time: String?
    let focused_seconds: Int?
    let focused_time: String?
    let runtime_seconds: Int?
    let runtime_time: String?
    let session_seconds: Int?
    let session_time: String?
    let observed_seconds: Int?
    let observed_time: String?
    let unknown_seconds: Int?
    let unknown_time: String?
    let coverage_percent: Double?
    let tracking_since: String?
    let last_observed_at: String?
    let collector_status: String?
    let collector_message: String?
    let permissions: [String: Bool]?
    let missing_permissions: [String]?
    let watch_roots: [String: String]?
    let unavailable_roots: [String]?
    let activity_event_count: Int?
    let projects_changed: Int?
    let activity_timeline: [FMActivityTimelineEvent]?
    let changed_files: [FMDayChangedFile]?
    let project_changes: [FMDayProjectChange]?
    let work_session_seconds: Int?
    let work_session_time: String?
    let work_session_started_at: String?
    let top_topics: [String]
    let commits: Int
    let working_changes: Int
    let entries: [FMEntry]
}

struct FMActivityTimelineEvent: Decodable {
    let id: Int
    let type: String
    let occurred_at: String
    let label: String
    let detail: String
    let app: String?
    let path: String?
    let project: String?
    let inferred: Bool
}

struct FMViewRelation: Decodable {
    let relation: String
    let from: String?
    let to: String?
}

struct FMViewInferred: Decodable {
    let category: String
    let kind: String
    let size: Int?
    let modified: String?
    let created: String?
    let location: String
}

struct FMViewProject: Decodable {
    let name: String
    let root: String
    let relative_path: String
    let branch: String?
    let last_commit: String?
    let tracked: Bool
}

struct FMViewResponse: Decodable {
    let file_path: String
    let entries: [FMEntry]
    let relations: [FMViewRelation]
    let preview: FMFilePreview?
    let inferred: FMViewInferred?
    let project: FMViewProject?
}

struct FMPreviewChild: Decodable {
    let name: String
    let file_path: String
    let is_directory: Bool
}

struct FMFilePreview: Decodable {
    let kind: String
    let text: String?
    let size: Int?
    let truncated: Bool
    let children: [FMPreviewChild]
}

struct FMPlan: Decodable {
    let total: Int
    let categories: [String: Int]
    let creates_folders: [String]
    let truncated: Int
}

struct FMTopic: Decodable { let label: String; let temperature: Double? }
struct FMProject: Decodable { let name: String; let count: Int; let path: String? }

struct ProjectTimeSession: Codable {
    var startedAt: Date
    var endedAt: Date?
    var rateCentsPerHour: Int64
}

struct ProjectTimeRecord: Codable {
    var projectName: String?
    var client: String?
    var projectPath: String?
    var seconds: TimeInterval
    var hourlyRate: Double
    var runningSince: Date?
    var sessions: [ProjectTimeSession]?
    var legacyRateCents: Int64?

    init(projectName: String? = nil, client: String? = nil, projectPath: String? = nil, seconds: TimeInterval = 0,
         hourlyRate: Double = 150, runningSince: Date? = nil) {
        self.projectName = projectName
        self.client = client
        self.projectPath = projectPath
        self.seconds = seconds
        self.hourlyRate = hourlyRate
        self.runningSince = runningSince
        self.sessions = nil
        self.legacyRateCents = nil
    }
}

struct RAMProcess {
    let pid: Int32
    let residentBytes: UInt64
    let name: String
}

struct FMStats: Decodable {
    let tags: [FMProject]?
    let entries: Int
    let files_tracked: Int
    let nodes: Int
    let relations: Int
    let today_captures: Int
    let today_conversations: Int
    let today_learned: Int
    let today_active_seconds: Int?
    let today_session_seconds: Int?
    let today_observed_seconds: Int?
    let today_unknown_seconds: Int?
    let activity_coverage_percent: Double?
    let activity_status: String?
    let activity_message: String?
    let activity_tracking_since: String?
    let activity_permissions: [String: Bool]?
    let activity_missing_permissions: [String]?
    let activity_unavailable_roots: [String]?
    let storage_bytes: Int
    let base_dir: String
    let topics: [FMTopic]
    let projects: [FMProject]
    let active_projects: [FMProject]?
}

struct FMDriveStatus {
    let name: String
    let path: String
    let totalBytes: Int64
    let availableBytes: Int64
    let isInternal: Bool
    let isRemovable: Bool
}

struct FMSystemSnapshot {
    let power: String
    let thermal: String
    let memoryUsed: UInt64
    let memoryTotal: UInt64
    let drives: [FMDriveStatus]
}

struct FMGraphNode: Decodable {
    let id: Int
    let label: String
    let type: String
    let file_path: String?
    let temperature: Double?
}

struct FMGraphEdge: Decodable {
    let from: Int
    let to: Int
    let relation: String
    let confidence: Double?
}

struct FMGraph: Decodable {
    let nodes: [FMGraphNode]
    let edges: [FMGraphEdge]
}

struct FMFacet: Decodable {
    let id: Int
    let label: String
    let kind: String
    let count: Int
    let temperature: Double
    let last_seen: String?
    let paths: [String]
}

struct FMFacetsResponse: Decodable {
    let kind: String
    let title: String
    let facets: [FMFacet]
    let empty_message: String
}

struct FMExplainEvidence: Decodable {
    let kind: String
    let label: String
    let detail: String
    let date: String?
    let source: String
    let confidence: Double
    let path: String?
}

struct FMExplainRelated: Decodable {
    let path: String
    let label: String
    let relation: String
    let confidence: Double
    let evidence: String
}

struct FMExplainApp: Decodable {
    let name: String
    let events: Int
    let last_seen: String?
}

struct FMExplainResponse: Decodable {
    let file_path: String
    let exists: Bool
    let explanation: String
    let project: String?
    let project_path: String?
    let day: String?
    let first_seen: String?
    let last_seen: String?
    let apps: [FMExplainApp]
    let topics: [String]
    let people: [String]
    let related: [FMExplainRelated]
    let evidence: [FMExplainEvidence]
}

struct FMProvider: Decodable {
    let name: String
    let ready: Bool
    let vision: Bool
    let detail: String
    let note: String
}

struct FMModels: Decodable {
    let `default`: String?
    let default_model: String?
    let providers: [FMProvider]
}

struct FMActivitySettings: Decodable {
    let enabled: Bool
    let paused: Bool
    let privacy_mode: String
    let command_capture: String
    let screen_capture: String
    let watch_external_volumes: Bool
    let retention_days: Int
}

struct FMActivityToday: Decodable {
    let engaged_seconds: Int
    let session_seconds: Int
    let observed_seconds: Int
    let unknown_seconds: Int
    let coverage_percent: Double
    let collector_status: String
    let collector_message: String
    let tracking_since: String?
    let permissions: [String: Bool]
    let missing_permissions: [String]
}

struct FMActivityStatusResponse: Decodable {
    let settings: FMActivitySettings
    let today: FMActivityToday
}
