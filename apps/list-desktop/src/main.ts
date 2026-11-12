import "./style.css";
import { invoke } from "@tauri-apps/api/core";
import { relaunch } from "@tauri-apps/plugin-process";
import { check, type Update } from "@tauri-apps/plugin-updater";

const CORE = "http://127.0.0.1:47321/v1";

type JobStatus = "queued" | "running" | "paused" | "cancelled" | "complete" | "complete-with-warnings" | "failed";

interface Job {
  id: string;
  question: string;
  status: JobStatus;
  currentStage: string;
  createdAt: string;
  updatedAt: string;
  sourcesConsulted: number;
  recordsExamined: number;
  evidenceIds: string[];
  warnings: string[];
  answer: string | null;
  systemIds: string[];
}

interface Evidence {
  id: string;
  title: string | null;
  summary: string | null;
  originalLocation: string | null;
  sourceKind: string;
  sourceSystem: string;
  observedAt: string;
  readOnlyStatus: string;
  writeOccurred: boolean;
  machineId: string;
  applicationId: string | null;
  extractionMethod: string;
  permissionsUsed: string[];
  confidence: number;
  contentHash: string | null;
  projectIds: string[];
  topicIds: string[];
  metadata: Record<string, unknown>;
}

interface SearchResponse {
  schemaVersion: string;
  query: string;
  evidence: Evidence[];
  recordsExamined: number;
  warnings: string[];
  sourceRecordsModified: number;
  searchedAt: string;
}

interface FilePreview {
  schemaVersion: string;
  location: string;
  status: "available" | "unsupported" | "unavailable" | "timed-out";
  excerpt: string | null;
  truncated: boolean;
  maxExcerptCharacters: number;
  permissionUsed: string;
  warnings: string[];
  sourceRecordsModified: number;
  loadedAt: string;
}

interface DayIndexItem {
  date: string;
  itemCount: number;
  eventCount: number;
  firstObservedAt: string | null;
  lastObservedAt: string | null;
}

interface DayIndex {
  schemaVersion: string;
  days: DayIndexItem[];
  sourceRecordsModified: number;
  generatedAt: string;
}

interface DayRankedMetric { name: string; seconds: number }

interface DayEntry {
  id: string;
  location: string;
  title: string;
  summary: string;
  why: string | null;
  tags: string[];
  project: string | null;
  savedAt: string;
  thumbnailLocation: string | null;
  sourceKind: string;
}

interface DayTimelineEvent {
  id: string;
  eventType: string;
  occurredAt: string;
  label: string;
  detail: string;
  app: string | null;
  location: string | null;
  project: string | null;
  inferred: boolean;
}

interface DayReceipt {
  mode: string;
  eventsExamined: number;
  observedSeconds: number;
  engagedSeconds: number;
  focusedSeconds: number;
  runtimeSeconds: number;
  sessionSeconds: number;
  unknownSeconds: number;
  coveragePercent: number;
  trackingSince: string | null;
  lastObservedAt: string | null;
  collectorStatus: string;
  collectorMessage: string;
  permissions: Record<string, boolean>;
  missingPermissions: string[];
  watchRoots: Record<string, string>;
  unavailableRoots: string[];
  sourceRecordsModified: number;
}

interface DaySummary {
  schemaVersion: string;
  date: string;
  generatedAt: string;
  narrative: string;
  itemsCaptured: number;
  screenshots: number;
  conversations: number;
  notes: number;
  projectsObserved: number;
  topTopics: string[];
  apps: DayRankedMetric[];
  projects: DayRankedMetric[];
  entries: DayEntry[];
  activityTimeline: DayTimelineEvent[];
  receipt: DayReceipt;
}

interface Claim {
  id: string;
  statement: string;
  claimType: "direct" | "calculated" | "inferred" | "unknown";
  evidenceIds: string[];
  confidence: number;
  calculation: string | null;
  limitations: string[];
}

interface BridgeSystem {
  id: string;
  networkId: string;
  machineId: string;
  displayName: string;
  operatingSystem: string | null;
  applications: string[];
  state: string;
  readOnlyStatus: string;
  capabilities: string[];
  blockers: string[];
  bridgeId: string | null;
  lastObservedAt: string;
}

interface Health {
  status: string;
  version: string;
  legacyCatalog: { available: boolean; mode: string; path: string | null };
  bridge: { configured: boolean; status: string; bridgeId: string | null; lastHeartbeatAt: string | null; systemsObserved: number; authenticated: boolean };
}

type UpdateState =
  | { status: "idle" | "checking" | "current" }
  | { status: "available"; version: string }
  | { status: "installing"; version: string }
  | { status: "ready"; version: string };

type View = "Overview" | "Days" | "Search" | "Chat" | "Files" | "Topics" | "People" | "Systems" | "Jobs" | "Evidence";

const state: {
  view: View;
  jobs: Job[];
  selectedJob: Job | null;
  evidence: Evidence[];
  claims: Claim[];
  selectedEvidenceId: string | null;
  systems: BridgeSystem[];
  health: Health | null;
  loading: boolean;
  error: string | null;
  connectingEstate: boolean;
  composingJob: boolean;
  preselectedSystemIds: string[];
  update: UpdateState;
  searchQuery: string;
  searchResponse: SearchResponse | null;
  selectedSearchEvidenceId: string | null;
  searching: boolean;
  filePreview: FilePreview | null;
  previewLoading: boolean;
  dayIndex: DayIndex | null;
  selectedDay: string | null;
  daySummary: DaySummary | null;
  dayLoading: boolean;
  dayError: string | null;
  dayInspector: boolean;
} = {
  view: "Overview",
  jobs: [],
  selectedJob: null,
  evidence: [],
  claims: [],
  selectedEvidenceId: null,
  systems: [],
  health: null,
  loading: false,
  error: null,
  connectingEstate: false,
  composingJob: false,
  preselectedSystemIds: [],
  update: { status: "idle" },
  searchQuery: "",
  searchResponse: null,
  selectedSearchEvidenceId: null,
  searching: false,
  filePreview: null,
  previewLoading: false,
  dayIndex: null,
  selectedDay: null,
  daySummary: null,
  dayLoading: false,
  dayError: null,
  dayInspector: false,
};

let pendingUpdate: Update | null = null;
let updateChecked = false;
const dayImages = new Map<string, string>();

const appElement = document.querySelector<HTMLDivElement>("#app");
if (!appElement) throw new Error("Missing #app");
const app: HTMLDivElement = appElement;

const icons: Record<View, string> = {
  Overview: "⌂", Days: "▦", Search: "⌕", Chat: "◌", Files: "▤",
  Topics: "◎", People: "♙", Systems: "▣", Jobs: "↻", Evidence: "◇",
};

function shell(): string {
  const nav = (Object.keys(icons) as View[]).map((view) => `
    <button class="nav-item ${state.view === view ? "active" : ""}" data-view="${view}">
      <span>${icons[view]}</span><span>${view}</span>
      ${view === "Jobs" && state.jobs.some(activeJob) ? '<i class="pulse"></i>' : ""}
    </button>`).join("");
  const projects = state.daySummary?.projects.slice(0, 7) ?? [];
  return `
    <div class="window">
      <header class="titlebar">
        <div class="brand"><span class="mark">▢</span><strong>LIST</strong></div>
        <form id="global-search" class="global-search">
          <span>⌕</span><input name="query" aria-label="Search LIST" value="${escapeHtml(state.view === "Search" || state.view === "Files" ? state.searchQuery : "")}" placeholder="Search files, projects, systems, and evidence…" autocomplete="off" />
          <kbd>⌘ K</kbd>
        </form>
        <div class="title-actions">${updateControl()}<div class="core-state ${state.health?.status === "ok" ? "live" : ""}"><i></i>${state.health?.status === "ok" ? "Core live" : "Connecting"}</div></div>
      </header>
      <aside class="sidebar">
        <p class="eyebrow">MEMORY</p>${nav}
        ${projects.length ? `<div class="sidebar-projects"><p class="eyebrow">ACTIVE PROJECTS</p>${projects.map((project, index) => `<button data-project="${escapeHtml(project.name)}"><i class="project-${index % 5}"></i><span>${escapeHtml(project.name.split("/").filter(Boolean).at(-1) ?? project.name)}</span><b>${project.seconds ? durationLabel(project.seconds) : "observed"}</b></button>`).join("")}</div>` : ""}
        <div class="sidebar-status">
          <p class="eyebrow">SYSTEM STATUS</p>
          <strong><i class="status-dot"></i>${state.health?.legacyCatalog.available ? "Evidence online" : "Catalog offline"}</strong>
          <span>${state.health?.legacyCatalog.mode ?? "checking"}</span>
          <span>${state.jobs.length} durable jobs</span>
        </div>
      </aside>
      <main>${content()}</main>
    </div>`;
}

function updateControl(): string {
  if (state.update.status === "available") return `<button id="install-update" class="update-control">Update to ${escapeHtml(state.update.version)}</button>`;
  if (state.update.status === "installing") return `<span class="update-control busy">Verifying ${escapeHtml(state.update.version)}…</span>`;
  if (state.update.status === "ready") return `<button id="restart-update" class="update-control ready">Restart to finish</button>`;
  return "";
}

function content(): string {
  if (state.error) return `<section class="empty"><div class="empty-icon">!</div><h1>LIST Core is unavailable</h1><p>${escapeHtml(state.error)}</p><button id="retry" class="primary">Retry connection</button></section>`;
  if (state.view === "Systems") return systemsView();
  if (state.view === "Evidence") return evidenceView();
  if (state.view === "Jobs") return jobsView();
  if (state.view === "Search" || state.view === "Files") return searchView();
  if (state.view === "Days" || state.view === "Overview") return dayView();
  return landingView();
}

function searchView(): string {
  const result = state.searchResponse;
  const selected = result?.evidence.find((item) => item.id === state.selectedSearchEvidenceId) ?? null;
  const heading = state.view === "Files" ? "Files" : state.searchQuery ? `Results for “${escapeHtml(state.searchQuery)}”` : "Search";
  return `<section class="page search-page">
    <div class="page-head"><div><p class="eyebrow">READ-ONLY RETRIEVAL</p><h1>${heading}</h1><p>${state.view === "Files" ? "Recent indexed memory and authorized source evidence." : "Search results stay separate from AI analysis until you choose Ask LIST."}</p></div>${result ? `<div class="search-receipt"><strong>${result.evidence.length}</strong><span>matches</span><strong>${result.recordsExamined.toLocaleString()}</strong><span>examined</span><strong>${result.sourceRecordsModified}</strong><span>writes</span></div>` : ""}</div>
    <form id="direct-search" class="direct-search"><span>⌕</span><input name="query" value="${escapeHtml(state.searchQuery)}" placeholder="Project, filename, topic, application, or remembered phrase…" autocomplete="off" autofocus /><button class="primary" type="submit" ${state.searching ? "disabled" : ""}>${state.searching ? "Searching…" : "Search"}</button></form>
    ${result?.warnings.length ? `<div class="search-warnings">${result.warnings.map((warning) => `<span>${escapeHtml(warning)}</span>`).join("")}</div>` : ""}
    <div class="search-layout">
      <div class="search-results">${state.searching ? `<div class="searching"><i></i><strong>Searching authorized sources</strong><span>LIST is reading the catalog, project registry, and permitted evidence.</span></div>` : result?.evidence.map((item) => searchRow(item, selected?.id === item.id)).join("") || `<div class="list-empty"><span>⌕</span><strong>${result ? "Nothing found" : "Search all LIST memory"}</strong><p>${result ? "Try a project, exact filename, system, or remembered phrase." : "Results include files, project activity, and authorized bridge evidence."}</p></div>`}</div>
      <aside class="search-preview">${selected ? searchPreview(selected) : `<div class="detail-empty"><span>▤</span><h2>Select a result</h2><p>Preview its content, location, permissions, and provenance here.</p></div>`}</aside>
    </div>
  </section>`;
}

function searchRow(item: Evidence, selected: boolean): string {
  return `<button class="search-row ${selected ? "selected" : ""}" data-search-evidence="${item.id}">
    <span class="search-glyph">${item.sourceKind === "screen" ? "▧" : item.sourceKind === "event" ? "◷" : "▤"}</span>
    <span><strong>${escapeHtml(item.title ?? "Untitled")}</strong><small>${escapeHtml(item.summary ?? "No source summary")}</small><code>${escapeHtml(item.originalLocation ?? item.sourceSystem)}</code></span>
    <span class="search-source"><b>${label(item.sourceKind)}</b><small>${formatDate(item.observedAt)}</small><em>${item.readOnlyStatus === "isolated-copy" ? "◈ Isolated" : "✓ Verified"}</em></span>
  </button>`;
}

function searchPreview(item: Evidence): string {
  const preview = state.filePreview?.location === item.originalLocation ? state.filePreview : null;
  const excerpt = preview?.excerpt ?? (typeof item.metadata.excerpt === "string" ? item.metadata.excerpt : null);
  const project = item.projectIds[0] ?? (typeof item.metadata.project === "string" ? item.metadata.project : null);
  return `<div class="preview-head"><span class="search-glyph large">${item.sourceKind === "screen" ? "▧" : "▤"}</span><div><p class="eyebrow">${label(item.sourceKind)} · ${label(item.readOnlyStatus)}</p><h2>${escapeHtml(item.title ?? "Untitled")}</h2><code>${escapeHtml(item.originalLocation ?? "No local path")}</code></div></div>
    <p class="preview-summary">${escapeHtml(item.summary ?? "No source summary")}</p>
    ${state.previewLoading ? `<div class="preview-empty preview-loading"><i></i>Loading a bounded read-only preview…</div>` : excerpt ? `<pre class="source-preview">${escapeHtml(excerpt)}</pre>${preview?.truncated ? `<small class="preview-note">Preview limited to ${preview.maxExcerptCharacters.toLocaleString()} characters.</small>` : ""}` : preview ? `<div class="preview-empty">${escapeHtml(preview.warnings[0] ?? `Preview is ${label(preview.status)}.`)}</div>` : `<div class="preview-empty">Select this item to request a bounded text preview.</div>`}
    <dl class="preview-proof"><div><dt>Project</dt><dd>${escapeHtml(project ?? "Unclassified")}</dd></div><div><dt>Source</dt><dd>${escapeHtml(item.sourceSystem)}</dd></div><div><dt>Extraction</dt><dd>${escapeHtml(item.extractionMethod)}</dd></div><div><dt>Permission</dt><dd>${escapeHtml(item.permissionsUsed.join(", ") || "None recorded")}</dd></div><div><dt>Write occurred</dt><dd>${item.writeOccurred ? "Yes" : "No"}</dd></div><div><dt>Confidence</dt><dd>${Math.round(item.confidence * 100)}%</dd></div></dl>
    <div class="preview-actions">${item.originalLocation ? `<button id="reveal-search-result" class="secondary">Reveal location</button>` : ""}<button id="ask-search-result" class="primary">Ask LIST about this</button></div>`;
}

function landingView(): string {
  return `<section class="page">
    <div class="page-head"><div><p class="eyebrow">${state.view.toUpperCase()}</p><h1>${state.view}</h1></div></div>
    <div class="hero">
      <span class="hero-icon">${icons[state.view]}</span>
      <h2>One evidence graph, every way you remember.</h2>
      <p>This Windows/Linux client is connected to portable LIST Core and follows the native Mac LIST information architecture.</p>
      <button class="primary" data-view="Jobs">Ask LIST with evidence</button>
    </div>
  </section>`;
}

function dayView(): string {
  const summary = state.daySummary;
  const dates = state.dayIndex?.days ?? [];
  if (state.dayLoading && !summary) return `<section class="page day-page"><div class="searching day-loading"><i></i><strong>Building the evidence-backed day</strong><span>LIST is reducing immutable collector events without treating missing coverage as idle.</span></div></section>`;
  if (!summary) return `<section class="page day-page"><div class="list-empty wide"><span>▦</span><strong>${state.dayError ? "Day evidence is unavailable" : "No observed days yet"}</strong><p>${escapeHtml(state.dayError ?? "LIST will build the journal when collector events or captured items appear.")}</p></div></section>`;
  const receipt = summary.receipt;
  const warning = receipt.missingPermissions.length || receipt.unavailableRoots.length || receipt.unknownSeconds > 0;
  return `<section class="page day-page ${state.view === "Overview" ? "overview-day" : ""}">
    <div class="day-layout">
      <aside class="day-rail">
        <div class="calendar-head"><strong>${monthLabel(summary.date)}</strong><span>${dates.length} observed days</span></div>
        ${calendar(summary.date, dates)}
        <p class="eyebrow">SELECT DAY</p>
        <div class="day-list">${dates.slice(0, 16).map((day) => dayRailItem(day, day.date === summary.date)).join("")}</div>
      </aside>
      <div class="day-content">
        <header class="day-head"><div><p class="eyebrow">${state.view === "Overview" ? "TODAY AT A GLANCE" : "TEMPORAL FILESYSTEM"}</p><h1>Journal — ${longDate(summary.date)}</h1></div><div class="day-actions"><button id="day-inspector" class="secondary">${state.dayInspector ? "Close inspector" : "Activity & privacy"}</button><button id="ask-day" class="primary">Ask about this day</button></div></header>
        <div class="day-metrics">
          ${dayMetric(summary.itemsCaptured.toLocaleString(), "Items Captured", "blue")}
          ${dayMetric(durationLabel(receipt.engagedSeconds), "Engaged", "purple")}
          ${dayMetric(durationLabel(receipt.observedSeconds), "Observed", "green")}
          ${dayMetric(summary.projectsObserved.toLocaleString(), "Projects", "orange")}
          ${dayMetric(summary.conversations.toLocaleString(), "Conversations", "red")}
        </div>
        <div class="day-truth ${warning ? "warning" : "good"}"><span><i></i>${escapeHtml(receipt.collectorMessage)}</span><span>${Math.round(receipt.coveragePercent)}% evidence coverage</span><span>${durationLabel(receipt.unknownSeconds)} unknown</span><span>${receipt.sourceRecordsModified} writes</span></div>
        ${state.dayInspector ? dayInspector(summary) : ""}
        <section class="day-summary">
          <div><div class="section-title day-section-title"><p class="eyebrow">✦ DAY SUMMARY</p><span>${sameLocalDay(summary.date) ? `● LIVE · ${timeOnly(summary.generatedAt)}` : "DAILY RECORD"}</span></div><div class="day-narrative">${escapeHtml(summary.narrative).replaceAll("\n", "<br>")}</div></div>
          <aside><p class="eyebrow">TOP TOPICS</p><div class="topic-pills">${summary.topTopics.map((topic, index) => `<span class="tone-${index % 5}"><i></i>${escapeHtml(topic)}</span>`).join("") || "<small>No topics classified.</small>"}</div><p class="eyebrow apps-title">TOP APPS</p><div class="day-apps">${summary.apps.slice(0, 4).map((app) => `<span><strong>${escapeHtml(app.name)}</strong><small>${durationLabel(app.seconds)}</small></span>`).join("") || "<small>No focused app evidence.</small>"}</div></aside>
        </section>
        <section class="captured-section"><div class="section-title"><p class="eyebrow">CAPTURED ITEMS (${summary.entries.length})</p><button id="view-day-files" class="ghost">View all in Files →</button></div>
          <div class="capture-grid">${summary.entries.slice(0, 4).map((entry, index) => dayCapture(entry, index)).join("") || `<div class="list-empty"><span>▧</span><strong>No captures on this day</strong></div>`}</div>
        </section>
        <section class="timeline-section"><div class="section-title"><p class="eyebrow">◉ ACTIVITY TIMELINE</p><span>Direct and inferred events are labeled separately.</span></div><div class="day-timeline">${summary.activityTimeline.slice(0, 7).map((event, index) => dayTimeline(event, index)).join("") || `<span class="timeline-empty">No meaningful activity transitions were captured.</span>`}</div></section>
      </div>
    </div>
  </section>`;
}

function dayMetric(value: string, caption: string, tone: string): string {
  return `<div class="day-metric ${tone}"><strong>${escapeHtml(value)}</strong><span>${caption}</span></div>`;
}

function dayRailItem(day: DayIndexItem, selected: boolean): string {
  const today = sameLocalDay(day.date);
  return `<button class="day-rail-item ${selected ? "selected" : ""}" data-day="${day.date}"><span><strong>${today ? "Today" : weekday(day.date)}</strong><small>${shortDate(day.date)}</small></span><b>${day.itemCount} item${day.itemCount === 1 ? "" : "s"}</b></button>`;
}

function calendar(selected: string, dates: DayIndexItem[]): string {
  const [year, month, selectedDay] = selected.split("-").map(Number);
  const first = new Date(year, month - 1, 1);
  const days = new Date(year, month, 0).getDate();
  const offset = first.getDay();
  const observed = new Set(dates.filter((item) => item.date.startsWith(`${year}-${String(month).padStart(2, "0")}`)).map((item) => Number(item.date.slice(-2))));
  const cells = Array.from({ length: offset }, () => `<span></span>`).concat(Array.from({ length: days }, (_, index) => { const day = index + 1; const iso = `${year}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`; return `<button class="calendar-day ${day === selectedDay ? "selected" : ""} ${observed.has(day) ? "observed" : ""}" data-day="${iso}">${day}</button>`; }));
  return `<div class="calendar-week"><span>Sun</span><span>Mon</span><span>Tue</span><span>Wed</span><span>Thu</span><span>Fri</span><span>Sat</span></div><div class="calendar-grid">${cells.join("")}</div>`;
}

function dayCapture(entry: DayEntry, index: number): string {
  const image = dayImages.get(entry.id);
  return `<button class="capture-card" data-day-entry="${entry.id}"><div class="capture-kind tone-${index % 5}"><span><i></i>${label(entry.sourceKind)}</span><b>•••</b></div><div class="capture-visual ${image ? "has-image" : ""}">${image ? `<img src="${image}" alt="${escapeHtml(entry.title)}" />` : `<span>${entry.sourceKind === "image" ? "▧" : entry.sourceKind === "conversation" ? "◌" : "▤"}</span>`}</div><small>${timeOnly(entry.savedAt)}</small><strong>${escapeHtml(entry.title)}</strong><p>${escapeHtml(entry.why ?? entry.summary)}</p><em class="tone-${index % 5}">● ${escapeHtml(entry.project ?? entry.tags[0] ?? "Memory")}</em></button>`;
}

function dayTimeline(event: DayTimelineEvent, index: number): string {
  return `<button class="timeline-event" data-timeline-location="${escapeHtml(event.location ?? "")}"><span class="timeline-icon tone-${index % 5}">${event.eventType.includes("command") ? "›_" : event.eventType.includes("file") ? "▤" : event.eventType.includes("volume") ? "◫" : "◉"}</span><span><small>${timeOnly(event.occurredAt)}${event.inferred ? " · inferred" : ""}</small><strong>${escapeHtml(event.label)}</strong><em>${escapeHtml(event.detail)}</em></span></button>`;
}

function dayInspector(summary: DaySummary): string {
  const receipt = summary.receipt;
  const permissions = Object.entries(receipt.permissions).map(([name, granted]) => `<span class="${granted ? "granted" : "missing"}">${granted ? "✓" : "!"} ${escapeHtml(label(name))}</span>`).join("");
  const roots = Object.entries(receipt.watchRoots);
  return `<section class="day-inspector"><div class="inspector-head"><div><p class="eyebrow">EVIDENCE INSPECTOR</p><h2>How LIST knows this</h2></div><strong class="zero-write">✓ ${receipt.sourceRecordsModified} source writes</strong></div><div class="inspector-metrics"><span><small>Session span</small><strong>${durationLabel(receipt.sessionSeconds)}</strong></span><span><small>Observed</small><strong>${durationLabel(receipt.observedSeconds)}</strong></span><span><small>Engaged</small><strong>${durationLabel(receipt.engagedSeconds)}</strong></span><span><small>Unknown</small><strong>${durationLabel(receipt.unknownSeconds)}</strong></span><span><small>Raw events</small><strong>${receipt.eventsExamined.toLocaleString()}</strong></span><span><small>Coverage</small><strong>${receipt.coveragePercent.toFixed(1)}%</strong></span></div><div class="inspector-detail"><div><p class="eyebrow">PERMISSIONS</p><div class="permission-list">${permissions || "<small>No permission receipt.</small>"}</div>${receipt.missingPermissions.length ? `<p class="inspector-warning">Needed: ${escapeHtml(receipt.missingPermissions.map(label).join(", "))}</p>` : ""}</div><div><p class="eyebrow">WATCH ROOTS</p><strong>${roots.filter(([, status]) => status === "watching").length} watching · ${receipt.unavailableRoots.length} unavailable</strong><small>${escapeHtml(receipt.unavailableRoots.slice(0, 3).join(" · ") || "All reported roots are available")}</small></div><div><p class="eyebrow">PROVENANCE</p><strong>${escapeHtml(label(receipt.mode))} reducer</strong><small>${escapeHtml(receipt.trackingSince ?? "No first event")} → ${escapeHtml(receipt.lastObservedAt ?? "No last event")}</small></div></div><p class="inspector-note">Observed is direct collector coverage. Engaged requires a focused app and an idle reading below 150 seconds. Session is first-to-last evidence. Unknown is the uncovered portion of that span—never silently called idle.</p></section>`;
}

function systemsView(): string {
  return `<section class="page">
    <div class="page-head"><div><p class="eyebrow">AUTHORIZED ESTATE</p><h1>Systems</h1><p>Every source has an explicit state and read-only guarantee.</p></div><button id="connect-estate" class="secondary">${state.connectingEstate ? "Close" : "Connect Estate"}</button></div>
    ${bridgeBanner()}
    ${state.connectingEstate ? estateForm() : ""}
    <div class="system-grid">${state.systems.map((system) => `
      <article class="system-row">
        <div class="system-icon">${system.operatingSystem?.toLowerCase().includes("windows") ? "⊞" : "▣"}</div>
        <div class="system-identity"><strong>${escapeHtml(system.displayName)}</strong><span>${escapeHtml(system.operatingSystem ?? "Operating system not identified")} · ${escapeHtml(system.machineId)}</span><small>${escapeHtml(system.networkId)}${system.applications.length ? ` · ${escapeHtml(system.applications.join(", "))}` : ""}</small></div>
        <div class="system-state ${system.state}"><i></i><span>${label(system.state)}</span><small>${system.blockers.length ? escapeHtml(system.blockers.map(label).join(" · ")) : `${system.capabilities.map(label).join(" · ") || "No capabilities granted"}`}</small></div>
        <div class="readonly ${system.readOnlyStatus}">${system.readOnlyStatus === "verified" ? "✓" : system.readOnlyStatus === "isolated-copy" ? "◈" : "○"} ${label(system.readOnlyStatus)}<small>${system.bridgeId ? escapeHtml(system.bridgeId) : "No bridge receipt"}</small>${systemAction(system)}</div>
      </article>`).join("") || "<p>No authorized systems yet.</p>"}</div>
    <aside class="receipt"><strong>Observe mode is enforced by policy</strong><span>Unknown operations are denied. Source mutations are unavailable to the v1 runtime.</span></aside>
  </section>`;
}

function bridgeBanner(): string {
  const bridge = state.health?.bridge;
  if (!bridge) return "";
  return `<aside class="bridge-banner ${bridge.status}"><div><i></i><strong>Perslis Bridge · ${label(bridge.status)}</strong><span>${bridge.authenticated ? "HMAC authenticated" : "Authentication unavailable"}</span></div><div><strong>${bridge.systemsObserved}</strong><span>systems observed</span></div><div><strong>${bridge.lastHeartbeatAt ? relative(bridge.lastHeartbeatAt) : "Never"}</strong><span>last heartbeat</span></div><div><strong>${escapeHtml(bridge.bridgeId ?? "Not enrolled")}</strong><span>bridge identity</span></div></aside>`;
}

function systemAction(system: BridgeSystem): string {
  if (system.state === "identified") return `<button class="authorize-system" data-request-authorization="${system.id}">Request authorization</button>`;
  if (system.state === "awaiting-authorization") return `<button class="authorize-system" data-authorize-system="${system.id}">Authorize Observe</button>`;
  if (system.state === "authorized") return `<small>Waiting for a Perslis Bridge read-only receipt</small>`;
  if (system.state === "available-for-extraction") return `<button class="ask-system" data-ask-system="${system.id}">Ask LIST with this system</button>`;
  return "";
}

function estateForm(): string {
  return `<form id="estate-form" class="estate-form">
    <div><p class="eyebrow">CONNECT ESTATE</p><h2>Register an authorized machine</h2><p>Discovery stores identity only. No credential or source access is accepted here.</p></div>
    <label>Display name<input name="displayName" required placeholder="e.g. KistMart POS98" /></label>
    <label>Network<input name="networkId" placeholder="e.g. warehouse" /></label>
    <label>Machine ID<input name="machineId" placeholder="e.g. pos-01" /></label>
    <label>Operating system<input name="operatingSystem" placeholder="e.g. Windows 98" /></label>
    <label>Applications<input name="applications" placeholder="Comma-separated applications" /></label>
    <label>Bridge ID<input name="bridgeId" placeholder="e.g. bridge-warehouse-01" /></label>
    <div class="estate-policy"><strong>Discovery only</strong><span>Perslis Bridge must identify the machine and request authorization before LIST can observe it.</span></div>
    <button class="primary" type="submit">Register discovered system</button>
  </form>`;
}

function jobsView(): string {
  const selected = state.selectedJob;
  return `<section class="page jobs-page">
    <div class="page-head"><div><p class="eyebrow">DURABLE WORK</p><h1>Jobs</h1><p>Questions keep running when the window closes.</p></div><button id="new-question" class="primary">${state.composingJob ? "Close" : "New question"}</button></div>
    ${state.composingJob ? analystComposer() : ""}
    <div class="jobs-layout">
      <div class="job-list">${state.jobs.map((job) => `
        <button class="job-row ${selected?.id === job.id ? "selected" : ""}" data-job="${job.id}">
          <span class="job-status ${job.status}">${statusIcon(job.status)}</span>
          <span><strong>${escapeHtml(job.question)}</strong><small>${label(job.currentStage)} · ${relative(job.updatedAt)}</small></span>
          <b>${job.evidenceIds.length}</b>
        </button>`).join("") || `<div class="list-empty"><span>↻</span><strong>No questions queued</strong><p>Ask LIST to search authorized information and attach its proof.</p></div>`}</div>
      <article class="job-detail">${selected ? jobDetail(selected) : `<div class="detail-empty"><span>◇</span><h2>Select a job</h2><p>See its stages, grounded answer, warnings, and read-only receipt.</p></div>`}</article>
    </div>
  </section>`;
}

function analystComposer(): string {
  const systems = state.systems.filter((system) => system.state === "available-for-extraction");
  return `<form id="analyst-composer" class="analyst-composer">
    <div class="composer-copy"><p class="eyebrow">BUSINESS ANALYST</p><h2>Ask across modern and legacy evidence</h2><p>Modern LIST memory is searched automatically. Select only the authorized systems this question should include.</p></div>
    <textarea name="question" required autofocus placeholder="What evidence connects this project to the legacy inventory system?"></textarea>
    <fieldset><legend>Authorized systems</legend>
      ${systems.map((system) => `<label class="system-choice"><input type="checkbox" name="systemIds" value="${escapeHtml(system.id)}" ${state.preselectedSystemIds.includes(system.id) ? "checked" : ""} /><span><strong>${escapeHtml(system.displayName)}</strong><small>${escapeHtml(system.operatingSystem ?? system.machineId)} · ${label(system.readOnlyStatus)}</small></span><b>${system.readOnlyStatus === "isolated-copy" ? "◈" : "✓"}</b></label>`).join("") || `<p class="no-systems">No external system is extraction-enabled yet. The question will use modern LIST memory only.</p>`}
    </fieldset>
    <div class="composer-policy"><strong>Observe only</strong><span>Unknown operations denied · read-only receipt required · source writes unavailable</span></div>
    <button type="submit" class="primary" ${state.loading ? "disabled" : ""}>${state.loading ? "Queueing…" : "Queue evidence job"}</button>
  </form>`;
}

function jobDetail(job: Job): string {
  return `<div class="detail-head"><div><span class="job-status ${job.status}">${statusIcon(job.status)}</span><p class="eyebrow">${label(job.status)}</p><h2>${escapeHtml(job.question)}</h2></div>${controls(job)}</div>
    ${job.systemIds.length ? `<div class="job-scope"><span>Selected systems</span>${job.systemIds.map((id) => `<strong>${escapeHtml(systemName(id))}</strong>`).join("")}</div>` : `<div class="job-scope"><span>Scope</span><strong>Modern LIST memory</strong></div>`}
    <div class="metrics"><div><strong>${job.recordsExamined.toLocaleString()}</strong><span>Records examined</span></div><div><strong>${job.sourcesConsulted}</strong><span>Systems consulted</span></div><div><strong>${job.evidenceIds.length}</strong><span>Evidence items</span></div><div><strong>0</strong><span>Source writes</span></div></div>
    <div class="answer">${job.answer ? markdown(job.answer) : `<div class="working"><i></i><strong>${label(job.currentStage)}</strong><span>LIST Core is working from authorized local evidence.</span></div>`}</div>
    ${job.warnings.length ? `<div class="warnings"><strong>Warnings</strong>${job.warnings.map((warning) => `<p>${escapeHtml(warning)}</p>`).join("")}</div>` : ""}
    <button class="evidence-link" data-view="Evidence">◇ Open ${job.evidenceIds.length} evidence items <span>→</span></button>`;
}

function evidenceView(): string {
  const job = state.selectedJob;
  return `<section class="page">
    <div class="page-head"><div><p class="eyebrow">VERIFIED EVIDENCE</p><h1>Evidence</h1><p>${job ? escapeHtml(job.question) : "Select a completed job to inspect its proof."}</p></div>${evidenceStatusBadge()}</div>
    ${claimsView()}
    <div class="evidence-grid">${state.evidence.map((item, index) => `
      <article id="${item.id}" class="evidence-card ${state.selectedEvidenceId === item.id ? "selected" : ""}" data-evidence-card="${item.id}">
        <div class="evidence-order">${String(index + 1).padStart(2, "0")}</div>
        <div class="file-glyph">${item.sourceKind === "screen" ? "▧" : "▤"}</div>
        <div><p class="eyebrow">${label(item.sourceKind)} · ${formatDate(item.observedAt)}</p><h3>${escapeHtml(item.title ?? "Untitled")}</h3><p>${escapeHtml(item.summary ?? "No source summary")}</p><code>${escapeHtml(item.originalLocation ?? "No local path")}</code>${state.selectedEvidenceId === item.id ? evidenceInspector(item) : ""}</div>
        <div class="evidence-proof"><span>Source</span><strong>${escapeHtml(item.sourceSystem)}</strong><span>Confidence</span><strong>${Math.round(item.confidence * 100)}%</strong><span>Write occurred</span><strong>${item.writeOccurred ? "Yes" : "No"}</strong></div>
      </article>`).join("") || `<div class="list-empty wide"><span>◇</span><strong>No evidence loaded</strong><p>Complete or select a job, then return here.</p></div>`}</div>
  </section>`;
}

function evidenceStatusBadge(): string {
  if (!state.evidence.length) return `<div class="verified">RECEIPTS PENDING</div>`;
  const isolated = state.evidence.filter((item) => item.readOnlyStatus === "isolated-copy").length;
  const unverified = state.evidence.filter((item) => item.readOnlyStatus === "unverified").length;
  if (unverified) return `<div class="verified warning">! ${unverified} UNVERIFIED</div>`;
  if (isolated) return `<div class="verified isolated">◈ VERIFIED + ${isolated} ISOLATED</div>`;
  return `<div class="verified">✓ READ-ONLY VERIFIED</div>`;
}

function claimsView(): string {
  if (!state.claims.length) return "";
  return `<section class="claims"><div class="section-title"><p class="eyebrow">MATERIAL CLAIMS</p><span>Direct proof, calculations, inference, and unknowns stay distinct.</span></div>${state.claims.map((claim) => `
    <article class="claim ${claim.claimType}">
      <span class="claim-type">${claimIcon(claim.claimType)} ${label(claim.claimType)}</span>
      <div><strong>${escapeHtml(claim.statement)}</strong>${claim.calculation ? `<code>${escapeHtml(claim.calculation)}</code>` : ""}${claim.limitations.map((item) => `<small>${escapeHtml(item)}</small>`).join("")}</div>
      <div class="claim-proof"><b>${Math.round(claim.confidence * 100)}%</b><span>confidence</span>${claim.evidenceIds.map((id, index) => `<button data-evidence="${id}">Evidence ${index + 1}</button>`).join("")}</div>
    </article>`).join("")}</section>`;
}

function evidenceInspector(item: Evidence): string {
  return `<div class="evidence-inspector"><span>Machine<strong>${escapeHtml(item.machineId)}</strong></span><span>Application<strong>${escapeHtml(item.applicationId ?? "Unspecified")}</strong></span><span>Extraction<strong>${escapeHtml(item.extractionMethod)}</strong></span><span>Permissions<strong>${escapeHtml(item.permissionsUsed.join(", ") || "None recorded")}</strong></span><span>Content hash<strong>${escapeHtml(item.contentHash ?? "Not supplied")}</strong></span></div>`;
}

function controls(job: Job): string {
  if (job.status === "running" || job.status === "queued") return `<div><button class="secondary control" data-action="pause" data-id="${job.id}">Pause</button><button class="ghost control" data-action="cancel" data-id="${job.id}">Cancel</button></div>`;
  if (job.status === "paused") return `<div><button class="secondary control" data-action="resume" data-id="${job.id}">Resume</button><button class="ghost control" data-action="cancel" data-id="${job.id}">Cancel</button></div>`;
  return "";
}

function render(): void {
  app.innerHTML = shell();
  bind();
}

function bind(): void {
  document.querySelectorAll<HTMLElement>("[data-view]").forEach((element) => element.addEventListener("click", () => switchView(element.dataset.view as View)));
  document.querySelectorAll<HTMLElement>("[data-job]").forEach((element) => element.addEventListener("click", () => selectJob(element.dataset.job ?? "")));
  document.querySelectorAll<HTMLElement>(".control").forEach((element) => element.addEventListener("click", () => controlJob(element.dataset.id ?? "", element.dataset.action ?? "")));
  document.querySelector("#global-search")?.addEventListener("submit", (event) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget as HTMLFormElement);
    void performSearch(String(form.get("query") ?? "").trim(), "Search");
  });
  document.querySelector("#direct-search")?.addEventListener("submit", (event) => {
    event.preventDefault();
    const form = new FormData(event.currentTarget as HTMLFormElement);
    void performSearch(String(form.get("query") ?? "").trim(), state.view === "Files" ? "Files" : "Search");
  });
  document.querySelector("#new-question")?.addEventListener("click", () => { state.composingJob = !state.composingJob; state.preselectedSystemIds = []; render(); });
  document.querySelector("#analyst-composer")?.addEventListener("submit", (event) => void submitAnalystJob(event));
  document.querySelector("#retry")?.addEventListener("click", () => void refresh());
  document.querySelector("#install-update")?.addEventListener("click", () => void installUpdate());
  document.querySelector("#restart-update")?.addEventListener("click", () => void relaunch());
  document.querySelector("#connect-estate")?.addEventListener("click", () => { state.connectingEstate = !state.connectingEstate; render(); });
  document.querySelector("#estate-form")?.addEventListener("submit", (event) => void discoverSystem(event));
  document.querySelectorAll<HTMLElement>("[data-authorize-system]").forEach((element) => element.addEventListener("click", () => void authorizeSystem(element.dataset.authorizeSystem ?? "")));
  document.querySelectorAll<HTMLElement>("[data-request-authorization]").forEach((element) => element.addEventListener("click", () => void requestSystemAuthorization(element.dataset.requestAuthorization ?? "")));
  document.querySelectorAll<HTMLElement>("[data-ask-system]").forEach((element) => element.addEventListener("click", () => openAnalystForSystem(element.dataset.askSystem ?? "")));
  document.querySelectorAll<HTMLElement>("[data-evidence]").forEach((element) => element.addEventListener("click", () => selectEvidence(element.dataset.evidence ?? "")));
  document.querySelectorAll<HTMLElement>("[data-evidence-card]").forEach((element) => element.addEventListener("click", () => selectEvidence(element.dataset.evidenceCard ?? "")));
  document.querySelectorAll<HTMLElement>("[data-search-evidence]").forEach((element) => element.addEventListener("click", () => selectSearchEvidence(element.dataset.searchEvidence ?? "")));
  document.querySelector("#ask-search-result")?.addEventListener("click", () => void askAboutSearchResult());
  document.querySelector("#reveal-search-result")?.addEventListener("click", () => void revealSearchResult());
  document.querySelectorAll<HTMLElement>("[data-day]").forEach((element) => element.addEventListener("click", () => void loadDay(element.dataset.day ?? "")));
  document.querySelector("#day-inspector")?.addEventListener("click", () => { state.dayInspector = !state.dayInspector; render(); });
  document.querySelector("#ask-day")?.addEventListener("click", () => void askAboutDay());
  document.querySelector("#view-day-files")?.addEventListener("click", () => void performSearch(state.selectedDay ?? "", "Files"));
  document.querySelectorAll<HTMLElement>("[data-day-entry]").forEach((element) => element.addEventListener("click", () => openDayEntry(element.dataset.dayEntry ?? "")));
  document.querySelectorAll<HTMLElement>("[data-timeline-location]").forEach((element) => element.addEventListener("click", () => void revealDayLocation(element.dataset.timelineLocation ?? "")));
  document.querySelectorAll<HTMLElement>("[data-project]").forEach((element) => element.addEventListener("click", () => void performSearch(element.dataset.project ?? "", "Search")));
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(`${CORE}${path}`, { ...init, headers: { "Content-Type": "application/json", ...(init?.headers ?? {}) } });
  if (!response.ok) throw new Error(`${response.status} ${await response.text()}`);
  return response.json() as Promise<T>;
}

async function refresh(): Promise<void> {
  try {
    const [health, jobs, systems] = await Promise.all([
      request<Health>("/health"), request<Job[]>("/jobs?limit=100"), request<BridgeSystem[]>("/systems"),
    ]);
    state.health = health; state.jobs = jobs; state.systems = systems; state.error = null;
    if (state.selectedJob) state.selectedJob = jobs.find((job) => job.id === state.selectedJob?.id) ?? null;
    if (!state.selectedJob && jobs.length) state.selectedJob = jobs[0];
    if (state.view === "Evidence" && state.selectedJob) await loadEvidenceChain(state.selectedJob.id);
    if ((state.view === "Days" || state.view === "Overview") && !state.dayIndex) await loadDayIndex();
  } catch (error) {
    state.error = error instanceof Error ? error.message : String(error);
  }
  render();
}

async function performSearch(query: string, view: "Search" | "Files" = "Search"): Promise<void> {
  state.view = view;
  state.searchQuery = query;
  state.searching = true;
  state.selectedSearchEvidenceId = null;
  state.filePreview = null;
  state.previewLoading = false;
  render();
  try {
    const params = new URLSearchParams({ query, limit: "100" });
    state.searchResponse = await request<SearchResponse>(`/search?${params.toString()}`);
    state.selectedSearchEvidenceId = state.searchResponse.evidence[0]?.id ?? null;
  } catch (error) {
    state.error = error instanceof Error ? error.message : String(error);
  } finally {
    state.searching = false;
  }
  render();
  if (state.selectedSearchEvidenceId) void loadSearchPreview(state.selectedSearchEvidenceId);
}

function selectSearchEvidence(id: string): void {
  state.selectedSearchEvidenceId = id;
  state.filePreview = null;
  render();
  void loadSearchPreview(id);
}

async function loadSearchPreview(id: string): Promise<void> {
  const item = state.searchResponse?.evidence.find((candidate) => candidate.id === id);
  if (!item?.originalLocation) return;
  const location = item.originalLocation;
  state.previewLoading = true;
  render();
  try {
    const preview = await request<FilePreview>("/files/preview", {
      method: "POST",
      body: JSON.stringify({ location }),
    });
    if (state.selectedSearchEvidenceId === id && preview.location === location) state.filePreview = preview;
  } catch (error) {
    if (state.selectedSearchEvidenceId === id) {
      state.filePreview = {
        schemaVersion: "list.file-preview.v1", location, status: "unavailable", excerpt: null,
        truncated: false, maxExcerptCharacters: 6500, permissionUsed: "indexed-file-read",
        warnings: [error instanceof Error ? error.message : String(error)], sourceRecordsModified: 0,
        loadedAt: new Date().toISOString(),
      };
    }
  } finally {
    if (state.selectedSearchEvidenceId === id) state.previewLoading = false;
  }
  render();
}

async function askAboutSearchResult(): Promise<void> {
  const item = state.searchResponse?.evidence.find((candidate) => candidate.id === state.selectedSearchEvidenceId);
  if (!item) return;
  const location = item.originalLocation ? ` at ${item.originalLocation}` : "";
  const systemIds = state.systems.some((system) => system.id === item.sourceSystem) ? [item.sourceSystem] : [];
  await createJob(`Explain ${item.title ?? "this item"}${location}. What is important about it and how does it relate to my work?`, systemIds);
}

async function revealSearchResult(): Promise<void> {
  const item = state.searchResponse?.evidence.find((candidate) => candidate.id === state.selectedSearchEvidenceId);
  if (!item?.originalLocation) return;
  try {
    await invoke("reveal_location", { path: item.originalLocation });
  } catch (error) {
    state.error = error instanceof Error ? error.message : String(error);
    render();
  }
}

async function checkForUpdates(): Promise<void> {
  if (updateChecked || !("__TAURI_INTERNALS__" in window)) return;
  updateChecked = true;
  state.update = { status: "checking" };
  try {
    pendingUpdate = await check({ timeout: 15_000 });
    state.update = pendingUpdate
      ? { status: "available", version: pendingUpdate.version }
      : { status: "current" };
  } catch {
    // Development builds intentionally have no updater endpoint. Production
    // release configuration is injected only after TLS and key validation.
    state.update = { status: "idle" };
  }
  render();
}

async function installUpdate(): Promise<void> {
  if (!pendingUpdate) return;
  const version = pendingUpdate.version;
  state.update = { status: "installing", version };
  render();
  try {
    await pendingUpdate.downloadAndInstall();
    state.update = { status: "ready", version };
  } catch {
    state.update = { status: "available", version };
  }
  render();
}

async function discoverSystem(event: Event): Promise<void> {
  event.preventDefault();
  const form = new FormData(event.currentTarget as HTMLFormElement);
  const value = (name: string): string => String(form.get(name) ?? "").trim();
  const applications = value("applications").split(",").map((item) => item.trim()).filter(Boolean);
  await request<BridgeSystem>("/systems/discover", {
    method: "POST",
    body: JSON.stringify({
      displayName: value("displayName"),
      networkId: value("networkId") || null,
      machineId: value("machineId") || null,
      operatingSystem: value("operatingSystem") || null,
      applications,
      bridgeId: value("bridgeId") || null,
    }),
  });
  state.connectingEstate = false;
  await refresh();
}

async function authorizeSystem(id: string): Promise<void> {
  await request<BridgeSystem>(`/systems/${id}/authorize`, {
    method: "POST",
    body: JSON.stringify({ observeOnly: true }),
  });
  await refresh();
}

async function requestSystemAuthorization(id: string): Promise<void> {
  await request<BridgeSystem>(`/systems/${id}/request-authorization`, {
    method: "POST",
    body: JSON.stringify({}),
  });
  await refresh();
}

async function createJob(question: string, systemIds: string[]): Promise<void> {
  state.view = "Jobs"; state.loading = true; render();
  try {
    const job = await request<Job>("/jobs", { method: "POST", body: JSON.stringify({ question, systemIds }) });
    state.selectedJob = job;
    state.composingJob = false;
    state.preselectedSystemIds = [];
    await refresh();
  } finally { state.loading = false; }
}

async function submitAnalystJob(event: Event): Promise<void> {
  event.preventDefault();
  const form = new FormData(event.currentTarget as HTMLFormElement);
  const question = String(form.get("question") ?? "").trim();
  const systemIds = form.getAll("systemIds").map(String);
  if (question) await createJob(question, systemIds);
}

function openAnalystForSystem(id: string): void {
  state.view = "Jobs";
  state.composingJob = true;
  state.preselectedSystemIds = [id];
  render();
}

function systemName(id: string): string {
  return state.systems.find((system) => system.id === id)?.displayName ?? id;
}

async function selectJob(id: string): Promise<void> {
  state.selectedJob = state.jobs.find((job) => job.id === id) ?? null;
  if (state.selectedJob) await loadEvidenceChain(id);
  else { state.evidence = []; state.claims = []; }
  render();
}

async function controlJob(id: string, action: string): Promise<void> {
  await request<Job>(`/jobs/${id}/${action}`, { method: "POST" });
  await refresh();
}

async function switchView(view: View): Promise<void> {
  state.view = view;
  if (view === "Evidence" && state.selectedJob) await loadEvidenceChain(state.selectedJob.id);
  if (view === "Files" && !state.searchResponse) return void performSearch("", "Files");
  if ((view === "Days" || view === "Overview") && !state.dayIndex) return void loadDayIndex();
  render();
}

async function loadDayIndex(): Promise<void> {
  state.dayLoading = true;
  state.dayError = null;
  render();
  try {
    state.dayIndex = await request<DayIndex>("/days?limit=120");
    const preferred = state.selectedDay ?? state.dayIndex.days[0]?.date ?? localIsoDate(new Date());
    await loadDay(preferred, false);
  } catch (error) {
    state.dayError = error instanceof Error ? error.message : String(error);
  } finally {
    state.dayLoading = false;
  }
  render();
}

async function loadDay(date: string, rerender = true): Promise<void> {
  if (!date) return;
  state.selectedDay = date;
  state.dayLoading = true;
  state.dayError = null;
  state.dayInspector = false;
  if (rerender) render();
  try {
    state.daySummary = await request<DaySummary>(`/days/${date}`);
  } catch (error) {
    state.daySummary = null;
    state.dayError = error instanceof Error ? error.message : String(error);
  } finally {
    state.dayLoading = false;
  }
  render();
  if (state.daySummary) void hydrateDayImages(state.daySummary);
}

async function hydrateDayImages(summary: DaySummary): Promise<void> {
  const images = summary.entries.filter((entry) => entry.sourceKind === "image" && !dayImages.has(entry.id)).slice(0, 4);
  await Promise.all(images.map(async (entry) => {
    try {
      const dataUrl = await invoke<string>("load_indexed_image", { path: entry.location });
      dayImages.set(entry.id, dataUrl);
    } catch {
      // The card remains an explicit placeholder when permission or decoding fails.
    }
  }));
  if (state.daySummary?.date === summary.date) render();
}

async function askAboutDay(): Promise<void> {
  const summary = state.daySummary;
  if (!summary) return;
  await createJob(`Explain my work on ${longDate(summary.date)}. Ground the answer in the captured files, projects, applications, and activity evidence for that date, and keep observed, engaged, and unknown time distinct.`, []);
}

function openDayEntry(id: string): void {
  const entry = state.daySummary?.entries.find((candidate) => candidate.id === id);
  if (!entry) return;
  state.searchQuery = entry.title;
  void performSearch(entry.title, "Files");
}

async function revealDayLocation(location: string): Promise<void> {
  if (!location) return;
  try { await invoke("reveal_location", { path: location }); }
  catch (error) { state.dayError = error instanceof Error ? error.message : String(error); render(); }
}

async function loadEvidenceChain(jobId: string): Promise<void> {
  [state.evidence, state.claims] = await Promise.all([
    request<Evidence[]>(`/jobs/${jobId}/evidence`),
    request<Claim[]>(`/jobs/${jobId}/claims`),
  ]);
  if (state.selectedEvidenceId && !state.evidence.some((item) => item.id === state.selectedEvidenceId)) state.selectedEvidenceId = null;
}

function selectEvidence(id: string): void {
  state.selectedEvidenceId = state.selectedEvidenceId === id ? null : id;
  render();
  if (state.selectedEvidenceId) document.getElementById(id)?.scrollIntoView({ behavior: "smooth", block: "center" });
}

function activeJob(job: Job): boolean { return job.status === "queued" || job.status === "running"; }
function statusIcon(status: JobStatus): string { return status === "complete" || status === "complete-with-warnings" ? "✓" : status === "failed" ? "!" : status === "paused" ? "Ⅱ" : status === "cancelled" ? "×" : "↻"; }
function claimIcon(type: Claim["claimType"]): string { return type === "direct" ? "●" : type === "calculated" ? "∑" : type === "inferred" ? "◇" : "?"; }
function label(value: string): string { return value.replaceAll("-", " ").replace(/\b\w/g, (letter) => letter.toUpperCase()); }
function relative(value: string): string { const minutes = Math.max(0, Math.round((Date.now() - new Date(value).getTime()) / 60000)); return minutes < 1 ? "now" : minutes < 60 ? `${minutes}m ago` : `${Math.floor(minutes / 60)}h ago`; }
function formatDate(value: string): string { return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(new Date(value)); }
function isoDate(value: string): Date { const [year, month, day] = value.split("-").map(Number); return new Date(year, month - 1, day, 12); }
function localIsoDate(value: Date): string { return `${value.getFullYear()}-${String(value.getMonth() + 1).padStart(2, "0")}-${String(value.getDate()).padStart(2, "0")}`; }
function sameLocalDay(value: string): boolean { return value === localIsoDate(new Date()); }
function longDate(value: string): string { return new Intl.DateTimeFormat(undefined, { weekday: "long", month: "long", day: "numeric", year: "numeric" }).format(isoDate(value)); }
function shortDate(value: string): string { return new Intl.DateTimeFormat(undefined, { month: "short", day: "numeric", year: "numeric" }).format(isoDate(value)); }
function weekday(value: string): string { return new Intl.DateTimeFormat(undefined, { weekday: "long" }).format(isoDate(value)); }
function monthLabel(value: string): string { return new Intl.DateTimeFormat(undefined, { month: "long", year: "numeric" }).format(isoDate(value)); }
function timeOnly(value: string): string { const parsed = new Date(value); if (Number.isNaN(parsed.getTime())) { const match = value.match(/T(\d{2}:\d{2})/); return match?.[1] ?? ""; } return new Intl.DateTimeFormat(undefined, { hour: "numeric", minute: "2-digit" }).format(parsed); }
function durationLabel(seconds: number): string { const value = Math.max(0, Math.round(seconds)); const hours = Math.floor(value / 3600); const minutes = Math.floor((value % 3600) / 60); if (hours) return `${hours}h ${String(minutes).padStart(2, "0")}m`; if (minutes) return `${minutes}m`; return `${value}s`; }
function escapeHtml(value: string): string { return value.replace(/[&<>'"]/g, (character) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", "'": "&#39;", '"': "&quot;" })[character] ?? character); }
function markdown(value: string): string { return escapeHtml(value).replace(/^### (.+)$/gm, "<h3>$1</h3>").replace(/^## (.+)$/gm, "<h2>$1</h2>").replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>").replace(/`(.+?)`/g, "<code>$1</code>").replace(/^- (.+)$/gm, "<p class=\"bullet\">• $1</p>").replace(/\n\n/g, "</p><p>"); }

render();
void refresh();
void checkForUpdates();
document.addEventListener("keydown", (event) => {
  if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
    event.preventDefault();
    const input = document.querySelector<HTMLInputElement>("#global-search input[name='query']");
    input?.focus();
    input?.select();
  }
});
window.setInterval(() => { if (state.jobs.some(activeJob)) void refresh(); }, 1500);
