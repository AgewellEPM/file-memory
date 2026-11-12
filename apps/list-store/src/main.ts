// LIST (Mac App Store build) — folder catalog + Perslis-hosted AI.
//
// Rendering rules: every piece of user or model text goes through
// textContent (never innerHTML), so the CSP stays strict and nothing the
// model says can become markup. State lives in one object; each view
// re-renders from it.
import "./style.css";
import { button, el, preserveEditingFocus } from "./dom";
import { loadDays, renderDays } from "./days";
import { listen } from "@tauri-apps/api/event";
import {
  EVENT_SESSION,
  EVENT_SESSION_ERROR,
  api,
  describeError,
  isCommandError,
  type AskResult,
  type CommandError,
  type DesktopAgentStatus,
  type FolderRecord,
  type ItemRecord,
  type LibraryView,
  type SessionStatus,
  type Turn,
} from "./api";

type View = "days" | "library" | "ask" | "agent" | "settings";

interface ChatEntry {
  role: "user" | "assistant";
  text: string;
  model?: string;
  references?: { folder: string; path: string }[];
  error?: boolean;
}

interface AppModel {
  view: View;
  library: LibraryView | null;
  selectedFolder: string | null;
  query: string;
  items: ItemRecord[];
  itemTotal: number;
  session: SessionStatus | null;
  agent: DesktopAgentStatus | null;
  chat: ChatEntry[];
  busy: string | null;
  notice: { text: string; error: boolean } | null;
  askDraft: string;
  accessCodeDraft: string;
  endpointDraft: string | null;
}

const model: AppModel = {
  view: "days",
  library: null,
  selectedFolder: null,
  query: "",
  items: [],
  itemTotal: 0,
  session: null,
  agent: null,
  chat: [],
  busy: null,
  notice: null,
  askDraft: "",
  accessCodeDraft: "",
  endpointDraft: null,
};

const root = document.querySelector<HTMLDivElement>("#app");
if (!root) throw new Error("LIST could not find its root element");

// ---------- tiny DOM helpers (no innerHTML anywhere) ----------

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const units = ["KB", "MB", "GB", "TB"];
  let value = bytes / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value.toFixed(value >= 10 ? 0 : 1)} ${units[unit]}`;
}

function formatDate(iso: string): string {
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString();
}

function setNotice(text: string, error = false) {
  model.notice = { text, error };
  render();
}

let pendingOperations = 0;
async function run<T>(label: string, work: () => Promise<T>): Promise<T | undefined> {
  pendingOperations++;
  model.busy = label;
  model.notice = null;
  render();
  try {
    return await work();
  } catch (error) {
    model.notice = { text: describeError(error), error: true };
    return undefined;
  } finally {
    pendingOperations--;
    if (pendingOperations === 0) model.busy = null;
    render();
  }
}

// ---------- data loading ----------

async function loadLibrary() {
  model.library = await api.library();
  if (model.selectedFolder && !model.library.folders.some((folder) => folder.id === model.selectedFolder)) {
    model.selectedFolder = null;
  }
  await loadItems();
}

let itemLoadGeneration = 0;
async function loadItems() {
  const generation = ++itemLoadGeneration;
  const page = await api.items(model.selectedFolder, model.query, 200, 0);
  if (generation !== itemLoadGeneration) return;
  model.items = page.items;
  model.itemTotal = page.total;
}

async function loadSession() {
  model.session = await api.perslisStatus();
}

async function loadAgent() {
  model.agent = await api.desktopAgentStatus();
}

// ---------- views ----------

function renderSidebar(): HTMLElement {
  const nav = el("nav", { class: "sidebar" });
  nav.append(el("div", { class: "brand", text: "LIST" }));
  const entries: [View, string][] = [
    ["days", "Days"],
    ["library", "Library"],
    ["ask", "Ask"],
    ["agent", "LIST Desktop"],
    ["settings", "Settings"],
  ];
  for (const [view, label] of entries) {
    const item = button(label, () => {
      model.view = view;
      if (view === "days") void run("Loading journal", loadDays);
      else if (view === "agent") void run("Checking LIST Desktop", loadAgent);
      else if (view === "settings" || view === "ask") void run("Checking Perslis", loadSession);
      else render();
    }, { class: `nav-item${model.view === view ? " active" : ""}`, disabled: model.busy !== null });
    nav.append(item);
  }
  const status = el("div", { class: "sidebar-status" });
  const session = model.session;
  status.append(el("span", {
    class: `dot ${session?.connected ? "on" : "off"}`,
    title: session?.connected ? "Connected to Perslis" : "Not connected to Perslis",
  }));
  status.append(el("span", {
    text: session?.connected ? `Perslis · ${session.accountEmail ?? session.model ?? ""}` : "Perslis: not connected",
  }));
  nav.append(status);
  return nav;
}

function renderLibrary(): HTMLElement {
  const pane = el("section", { class: "pane" });
  const header = el("header", { class: "pane-header" });
  header.append(el("h1", { text: "Library" }));
  header.append(button("Add Folder…", () => {
    void run("Choosing a folder", async () => {
      const added = await api.addFolder();
      if (added) {
        model.selectedFolder = added.id;
        await loadLibrary();
        model.notice = {
          text: added.truncated
            ? `Cataloged ${added.itemCount} of ${added.totalSeen} files in ${added.name} (bounded scan).`
            : `Cataloged ${added.itemCount} files in ${added.name}.`,
          error: false,
        };
      }
    });
  }, { class: "btn primary" }));
  pane.append(header);

  const library = model.library;
  if (!library || library.folders.length === 0) {
    const empty = el("div", { class: "empty" });
    empty.append(el("h2", { text: "No folders yet" }));
    empty.append(el("p", { text: "Add a folder and LIST catalogs its file names, kinds, sizes, and dates. File contents are never read." }));
    empty.append(el("p", { text: "The catalog lives inside this app's own container. macOS grants access only to folders you choose." }));
    pane.append(empty);
    return pane;
  }

  const layout = el("div", { class: "library-layout" });
  const folderList = el("ul", { class: "folder-list" });
  const allRow = el("li", { class: `folder-row${model.selectedFolder === null ? " selected" : ""}` });
  allRow.append(button(`All folders (${library.itemTotal})`, () => {
    model.selectedFolder = null;
    void run("Loading", loadItems);
  }, { class: "link" }));
  folderList.append(allRow);
  for (const folder of library.folders) {
    folderList.append(renderFolderRow(folder));
  }
  layout.append(folderList);

  const itemsPane = el("div", { class: "items-pane" });
  const search = el("input", { class: "search" });
  search.type = "search";
  search.id = "library-search";
  search.setAttribute("aria-label", "Search library by file name or path");
  search.placeholder = "Filter by name or path";
  search.value = model.query;
  search.addEventListener("input", () => {
    model.query = search.value;
    void run("Searching", loadItems);
  });
  itemsPane.append(search);
  itemsPane.append(el("p", { class: "muted", text: `${model.items.length} of ${model.itemTotal} shown` }));
  const table = el("table", { class: "items" });
  const head = el("tr");
  for (const label of ["Path", "Kind", "Size", "Modified"]) head.append(el("th", { text: label }));
  table.append(el("thead", {}, head));
  const body = el("tbody");
  for (const item of model.items) {
    const row = el("tr");
    row.append(el("td", { class: "path", text: item.path, title: item.path }));
    row.append(el("td", {}, el("span", { class: `kind kind-${item.kind}`, text: item.kind })));
    row.append(el("td", { class: "num", text: formatBytes(item.sizeBytes) }));
    row.append(el("td", { class: "num", text: formatDate(item.modifiedAt) }));
    body.append(row);
  }
  table.append(body);
  itemsPane.append(table);
  layout.append(itemsPane);
  pane.append(layout);
  return pane;
}

function renderFolderRow(folder: FolderRecord): HTMLElement {
  const row = el("li", { class: `folder-row${model.selectedFolder === folder.id ? " selected" : ""}` });
  row.append(button(`${folder.name} (${folder.itemCount})`, () => {
    model.selectedFolder = folder.id;
    void run("Loading", loadItems);
  }, { class: "link" }));
  const meta = el("div", { class: "folder-meta" });
  meta.append(el("span", { class: "muted", text: folder.path, title: folder.path }));
  if (folder.truncated) meta.append(el("span", { class: "warn", text: `bounded: ${folder.totalSeen} files seen` }));
  meta.append(el("span", {
    class: folder.hasBookmark ? "muted" : "warn",
    text: folder.hasBookmark ? "access kept across launches" : "re-add after relaunch to rescan",
  }));
  const actions = el("div", { class: "folder-actions" });
  actions.append(button("Rescan", () => {
    void run("Rescanning", async () => {
      await api.rescanFolder(folder.id);
      await loadLibrary();
    });
  }, { class: "btn small" }));
  actions.append(button("Remove", () => {
    if (!window.confirm(`Remove ${folder.name} and its recorded file evidence from LIST? Original files are kept.`)) return;
    void run("Removing", async () => {
      await api.removeFolder(folder.id);
      await loadLibrary();
    });
  }, { class: "btn small danger" }));
  row.append(meta, actions);
  return row;
}

function renderAsk(): HTMLElement {
  const pane = el("section", { class: "pane" });
  const header = el("header", { class: "pane-header" });
  header.append(el("h1", { text: "Ask" }));
  header.append(button("New conversation", () => {
    model.chat = [];
    render();
  }, { disabled: model.chat.length === 0 || model.busy !== null }));
  pane.append(header);

  const session = model.session;
  const policy = el("div", { class: "policy" });
  if (session?.connected && session.dataPolicy) {
    policy.append(el("strong", { text: "What leaves this Mac when you ask: " }));
    policy.append(el("span", {
      text: `your question, this conversation, and a bounded catalog (file names, kinds, sizes, dates — never contents; at most ${session.limits?.maxCatalogItems ?? 400} items). `
        + `Answered by ${session.model ?? "Perslis"} via ${session.dataPolicy.provider}. `
        + `Perslis stores it: ${session.dataPolicy.storedByPerslis ? "yes" : "no"}. Used for training: ${session.dataPolicy.usedForTraining ? "yes" : "no"}. `
        + `Provider retention: ${session.dataPolicy.providerRetentionDays} days.`,
    }));
  } else {
    policy.append(el("span", { text: "Connect to Perslis in Settings with your access code to ask questions about your library." }));
  }
  pane.append(policy);

  const log = el("div", { class: "chat" });
  if (model.chat.length === 0) {
    log.append(el("p", { class: "muted", text: "Try: “Which of these look like tax documents?” or “What did I add most recently?”" }));
  }
  for (const entry of model.chat) {
    const bubble = el("div", { class: `bubble ${entry.role}${entry.error ? " error" : ""}` });
    bubble.append(el("div", { class: "bubble-text", text: entry.text }));
    if (entry.role === "assistant" && !entry.error) {
      const meta = el("div", { class: "bubble-meta" });
      if (entry.model) meta.append(el("span", { text: entry.model }));
      if (entry.references && entry.references.length > 0) {
        meta.append(el("span", { text: ` · ${entry.references.length} file${entry.references.length === 1 ? "" : "s"} referenced` }));
        const refs = el("ul", { class: "refs" });
        for (const reference of entry.references) refs.append(el("li", { text: reference.path }));
        bubble.append(refs);
      }
      bubble.append(meta);
    }
    log.append(bubble);
  }
  pane.append(log);

  const form = el("form", { class: "ask-form" });
  const input = el("textarea", { class: "ask-input" });
  input.rows = 3;
  input.id = "ask-question";
  input.setAttribute("aria-label", "Question about your file catalog");
  input.value = model.askDraft;
  input.addEventListener("input", () => { model.askDraft = input.value; });
  input.placeholder = "Ask about the files in your library";
  input.maxLength = session?.limits?.maxQuestionCharacters ?? 2000;
  input.disabled = !session?.connected || model.busy !== null;
  const submit = button(model.busy === "Asking Perslis" ? "Asking…" : "Ask", () => form.requestSubmit(), {
    class: "btn primary",
    disabled: !session?.connected || model.busy !== null,
  });
  submit.type = "submit";
  form.addEventListener("submit", (event) => {
    event.preventDefault();
    const question = input.value.trim();
    if (!question) return;
    void askQuestion(question);
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) {
      event.preventDefault();
      form.requestSubmit();
    }
  });
  form.append(input, submit);
  pane.append(form);
  return pane;
}

async function askQuestion(question: string) {
  const history: Turn[] = model.chat
    .filter((entry) => !entry.error)
    .map((entry) => ({ role: entry.role, text: entry.text }));
  model.chat.push({ role: "user", text: question });
  const result: AskResult | undefined = await run("Asking Perslis", () => api.ask(question, history));
  if (result) {
    model.askDraft = "";
    model.chat.push({
      role: "assistant",
      text: result.answer,
      model: result.model,
      references: result.references,
    });
    for (const warning of result.warnings) model.chat.push({ role: "assistant", text: warning, error: true });
  } else if (model.notice) {
    model.chat.push({ role: "assistant", text: model.notice.text, error: true });
  }
  render();
}

function renderAgent(): HTMLElement {
  const pane = el("section", { class: "pane" });
  const header = el("header", { class: "pane-header" });
  header.append(el("h1", { text: "LIST Desktop" }));
  pane.append(header);
  const agent = model.agent;
  const card = el("div", { class: "card" });
  card.append(el("h2", { text: "The full LIST" }));
  card.append(el("p", { text: "This App Store build catalogs folders you choose and answers questions through Perslis. LIST Desktop is the full product, a separate free download from perslis.com:" }));
  const list = el("ul", { class: "features" });
  for (const feature of [
    "Always-on memory of what you were doing, on your Mac, with your permission",
    "Days: an honest, evidence-backed timeline of your work",
    "Video memory of finalized screen archives, analyzed locally",
    "Projects and AI-edit history across your repositories",
    "Legacy systems: observe-only bridges to lab machines",
  ]) list.append(el("li", { text: feature }));
  card.append(list);
  const statusLine = el("p", { class: agent?.reachable ? "ok" : "muted" });
  statusLine.textContent = agent ? agent.detail : "Checking whether LIST Desktop is running on this Mac…";
  card.append(statusLine);
  const actions = el("div", { class: "row" });
  actions.append(button("Get LIST Desktop", () => {
    void run("Opening perslis.com", api.openDesktopAgentPage);
  }, { class: "btn primary" }));
  actions.append(button("Check again", () => { void run("Checking LIST Desktop", loadAgent); }));
  card.append(actions);
  card.append(el("p", { class: "muted", text: `Opens ${agent?.downloadUrl ?? "https://perslis.com/list/desktop"} in your browser. Nothing is downloaded or installed by this app.` }));
  pane.append(card);
  return pane;
}

function renderSettings(): HTMLElement {
  const pane = el("section", { class: "pane" });
  const header = el("header", { class: "pane-header" });
  header.append(el("h1", { text: "Settings" }));
  pane.append(header);
  const session = model.session;

  const card = el("div", { class: "card" });
  card.append(el("h2", { text: "Perslis AI" }));
  card.append(el("p", { class: "muted", text: `Endpoint: ${session?.endpoint ?? "…"} · Installation ${session?.installationId ?? "…"}` }));
  if (session?.connected) {
    const who = session.accountProvider === "google"
      ? `Signed in with Google as ${session.accountEmail ?? "?"}.`
      : "Connected with a beta access code.";
    card.append(el("p", { class: "ok", text: `${who} Model ${session.model ?? "?"} · ${session.signedIn ? "stays signed in" : "session renews while the code is active"}; current session expires ${session.expiresAt ? formatDate(session.expiresAt) : "?"}.` }));
    card.append(button(session.signedIn ? "Sign out" : "Disconnect and forget access code", () => {
      void run("Signing out", async () => {
        model.session = await api.disconnect();
        model.chat = [];
      });
    }, { class: "btn danger" }));
  } else {
    const google = el("div", { class: "row" });
    google.append(button("Sign in with Google", () => {
      void run("Opening your browser", async () => {
        await api.beginGoogleLogin();
        model.notice = {
          text: "Finish signing in with Google in your browser. LIST connects by itself when you come back.",
          error: false,
        };
      });
    }, { class: "btn primary", disabled: model.busy !== null }));
    card.append(google);
    card.append(el("p", { class: "muted", text: "Google confirms who you are; LIST keeps a sign-in token in your Keychain and never sees your Google password." }));

    const codeSection = el("details");
    codeSection.append(el("summary", { text: "Have a beta access code instead?" }));
    const form = el("form", { class: "row" });
    const input = el("input", { class: "text" });
    input.type = "password";
    input.id = "perslis-access-code";
    input.value = model.accessCodeDraft;
    input.addEventListener("input", () => { model.accessCodeDraft = input.value; });
    input.placeholder = "Perslis access code";
    input.autocomplete = "off";
    const submit = button("Connect", () => form.requestSubmit(), { class: "btn", disabled: model.busy !== null });
    submit.type = "submit";
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      void run("Connecting to Perslis", async () => {
        model.session = await api.connect(input.value);
        model.accessCodeDraft = "";
        model.notice = { text: "Connected to Perslis.", error: false };
      });
    });
    form.append(input, submit);
    codeSection.append(form);
    codeSection.append(el("p", { class: "muted", text: "Beta access codes come from perslis.com. The code is kept in your Keychain." }));
    card.append(codeSection);
  }
  pane.append(card);

  const privacy = el("div", { class: "card" });
  privacy.append(el("h2", { text: "Privacy" }));
  for (const line of [
    "Cataloging reads file names, kinds, sizes, and dates. It never opens file contents.",
    "Your journal notes and folder evidence stay on this Mac. Signing in contacts Perslis and your login provider. Asking sends your question, this conversation, and a bounded catalog projection (relative paths only) to Perslis and its AI provider over HTTPS.",
    "This app runs in the macOS App Sandbox: it cannot see folders you did not choose, run background processes, or control other apps.",
    `Local data directory: ${model.library?.dataDir ?? "…"}`,
  ]) privacy.append(el("p", { text: line }));
  pane.append(privacy);

  const endpointCard = el("div", { class: "card" });
  endpointCard.append(el("h2", { text: "Developer" }));
  endpointCard.append(el("p", { class: "muted", text: "Point LIST at a loopback endpoint for an end-to-end run against a local Perslis. Only perslis.com and 127.0.0.1/localhost are accepted." }));
  const endpointForm = el("form", { class: "row" });
  const endpointInput = el("input", { class: "text" });
  endpointInput.type = "url";
  endpointInput.id = "perslis-endpoint";
  endpointInput.placeholder = "https://perslis.com";
  endpointInput.value = model.endpointDraft ?? session?.endpoint ?? "";
  endpointInput.addEventListener("input", () => { model.endpointDraft = endpointInput.value; });
  const endpointSubmit = button("Use endpoint", () => endpointForm.requestSubmit());
  endpointSubmit.type = "submit";
  endpointForm.addEventListener("submit", (event) => {
    event.preventDefault();
    void run("Switching endpoint", async () => {
      model.session = await api.setEndpoint(endpointInput.value);
      model.endpointDraft = null;
      model.chat = [];
    });
  });
  endpointForm.append(endpointInput, endpointSubmit);
  endpointCard.append(endpointForm);
  pane.append(endpointCard);
  return pane;
}

// ---------- render loop ----------

function render() {
  if (!root) return;
  preserveEditingFocus(() => renderContent());
}

function renderContent() {
  if (!root) return;
  root.replaceChildren();
  const shell = el("div", { class: "shell" });
  shell.append(renderSidebar());
  const main = el("main", { class: "main" });
  if (model.notice) {
    const bar = el("div", { class: `notice${model.notice.error ? " error" : ""}` });
    bar.append(el("span", { text: model.notice.text }));
    bar.append(button("Dismiss", () => { model.notice = null; render(); }, { class: "btn small" }));
    main.append(bar);
  }
  if (model.busy) main.append(el("div", { class: "busy", text: `${model.busy}…` }));
  switch (model.view) {
    case "days": main.append(renderDays((label, work) => { void run(label, work); }, model.busy !== null, async () => {
      const folders = (await api.library()).folders;
      const failures: string[] = [];
      for (const folder of folders) {
        try { await api.rescanFolder(folder.id); }
        catch (error) { failures.push(`${folder.name}: ${describeError(error)}`); }
      }
      await loadLibrary();
      await loadDays();
      if (!folders.length) model.notice = { text: "Add a folder in Library to record file evidence. You can write a journal note now.", error: false };
      if (failures.length) throw new Error(`Some folders could not be updated. ${failures.join("; ")}`);
    })); break;
    case "library": main.append(renderLibrary()); break;
    case "ask": main.append(renderAsk()); break;
    case "agent": main.append(renderAgent()); break;
    case "settings": main.append(renderSettings()); break;
  }
  shell.append(main);
  root.append(shell);
}

async function boot() {
  render();
  // A browser sign-in finishes out of band: the Rust side exchanges the grant
  // that came back through the URL scheme and tells the window.
  await listen<SessionStatus>(EVENT_SESSION, (event) => {
    model.session = event.payload;
    model.busy = null;
    model.notice = { text: `Signed in as ${event.payload.accountEmail ?? "your Google account"}.`, error: false };
    render();
  });
  await listen<CommandError>(EVENT_SESSION_ERROR, (event) => {
    model.busy = null;
    model.notice = { text: event.payload.message, error: true };
    render();
  });
  await run("Loading library", async () => {
    await loadLibrary();
    await loadSession();
    await loadDays();
  });
}

void boot().catch((error) => {
  const message = isCommandError(error) ? error.message : describeError(error);
  setNotice(`LIST could not start: ${message}`, true);
});
