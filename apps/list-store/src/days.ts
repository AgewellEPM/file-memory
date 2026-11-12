import { api, type DayIndex, type JournalDay, type JournalNote } from "./api";
import { el, button } from "./dom";

type Run = (label: string, work: () => Promise<void>) => void;
interface Draft { id: string | null; title: string; body: string }

export function localDate(date = new Date()): string {
  return `${date.getFullYear()}-${String(date.getMonth() + 1).padStart(2, "0")}-${String(date.getDate()).padStart(2, "0")}`;
}

const state = {
  date: localDate(), month: localDate().slice(0, 7), query: "", days: [] as DayIndex[],
  detail: null as JournalDay | null, error: null as string | null,
  drafts: new Map<string, Draft>(), generation: 0,
};

export async function loadDays() {
  const generation = ++state.generation;
  try {
    const [days, detail] = await Promise.all([api.journalDays(state.query), api.journalDay(state.date)]);
    if (generation !== state.generation) return;
    state.days = days;
    state.detail = detail;
    state.error = null;
  } catch (error) {
    if (generation === state.generation) {
      state.error = "The journal could not be loaded. Your saved notes and evidence have not been erased.";
    }
    throw error;
  }
}

function dateLabel(date: string) {
  return new Date(`${date}T12:00:00`).toLocaleDateString(undefined, { year: "numeric", month: "long", day: "numeric" });
}

function calendar(run: Run): HTMLElement {
  const month = new Date(`${state.month}-01T12:00:00`);
  const card = el("div", { class: "calendar" });
  const move = (offset: number) => {
    month.setMonth(month.getMonth() + offset);
    state.month = localDate(month).slice(0, 7);
    run("Loading month", loadDays);
  };
  card.append(el("div", { class: "calendar-heading" },
    button("‹", () => move(-1)),
    el("strong", { text: month.toLocaleDateString(undefined, { month: "long", year: "numeric" }) }),
    button("›", () => move(1))));
  const grid = el("div", { class: "calendar-grid" });
  for (const label of ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]) {
    grid.append(el("span", { class: "weekday", text: label }));
  }
  const start = new Date(month);
  start.setDate(1 - month.getDay());
  for (let i = 0; i < 42; i++) {
    const date = new Date(start);
    date.setDate(start.getDate() + i);
    const iso = localDate(date);
    const count = state.days.find(day => day.date === iso)?.count ?? 0;
    const cell = button(String(date.getDate()), () => {
      state.date = iso;
      state.month = iso.slice(0, 7);
      run("Loading day", loadDays);
    }, { class: `calendar-day${iso === state.date ? " selected" : ""}${count ? " has-evidence" : ""}${date.getMonth() !== month.getMonth() ? " outside" : ""}` });
    cell.setAttribute("aria-label", `${dateLabel(iso)}, ${count} recorded items`);
    if (iso === localDate()) cell.setAttribute("aria-current", "date");
    grid.append(cell);
  }
  card.append(grid);
  return card;
}

function editNote(note: JournalNote, run: Run) {
  state.drafts.set(state.date, { id: note.id, title: note.title, body: note.body });
  run("Editing note", async () => {});
}

function noteEditor(run: Run, busy: boolean): HTMLElement {
  let draft = state.drafts.get(state.date);
  if (!draft) { draft = { id: null, title: "", body: "" }; state.drafts.set(state.date, draft); }
  const current = draft;
  const form = el("form", { class: "note-editor card" });
  form.append(el("h2", { text: current.id ? "Edit note" : "Add a journal note" }));
  const titleLabel = el("label", { text: "Title (optional)" });
  titleLabel.htmlFor = "journal-note-title";
  const title = el("input", { class: "text" });
  title.id = "journal-note-title";
  title.maxLength = 140;
  title.value = current.title;
  title.addEventListener("input", () => { current.title = title.value; });
  const bodyLabel = el("label", { text: "What happened, what mattered, or what comes next?" });
  bodyLabel.htmlFor = "journal-note-body";
  const body = el("textarea", { class: "ask-input" });
  body.id = "journal-note-body";
  body.rows = 5;
  body.maxLength = 20_000;
  body.required = true;
  body.value = current.body;
  body.addEventListener("input", () => { current.body = body.value; });
  const save = button("Save note", () => {}, { class: "btn primary", disabled: busy });
  save.type = "submit";
  form.addEventListener("submit", event => {
    event.preventDefault();
    const day = state.date;
    run("Saving note", async () => {
      await api.saveJournalNote(current.id, day, current.title, current.body);
      state.drafts.delete(day);
      await loadDays();
    });
  });
  form.append(titleLabel, title, bodyLabel, body,
    el("div", { class: "row" }, save, button("Clear draft", () => {
      if (!current.body || window.confirm("Discard this unsaved draft?")) {
        state.drafts.delete(state.date);
        run("Clearing draft", async () => {});
      }
    }, { disabled: busy })),
    el("p", { class: "muted", text: "Saved on this Mac. Notes are not sent with catalog questions. Save before closing LIST." }));
  return form;
}

export function renderDays(run: Run, busy: boolean, refreshFolders: () => Promise<void>): HTMLElement {
  const pane = el("section", { class: "pane" });
  const header = el("header", { class: "pane-header" }, el("h1", { text: "Days" }),
    el("div", { class: "row" }, button("Today", () => {
      state.date = localDate(); state.month = state.date.slice(0, 7);
      run("Loading today", loadDays);
    }, { disabled: busy }), button("Update journal", () => {
      run("Updating selected folders", async () => { await refreshFolders(); await loadDays(); });
    }, { class: "btn primary", disabled: busy })));
  pane.append(header, el("p", { class: "muted", text: "Your work, remembered on your Mac. Update journal scans only folders you chose; it does not monitor your screen or other apps." }));
  const layout = el("div", { class: "days-layout" });
  const rail = el("aside", { class: "days-rail", title: "Choose a journal day" });
  rail.append(calendar(run));
  const search = el("input", { class: "search" });
  search.id = "journal-search";
  search.type = "search";
  search.placeholder = "Search notes and evidence";
  search.setAttribute("aria-label", "Search journal notes and file evidence");
  search.value = state.query;
  search.addEventListener("input", () => { state.query = search.value; run("Searching journal", loadDays); });
  rail.append(search);
  for (const day of state.days) {
    rail.append(button(`${dateLabel(day.date)} · ${day.count}`, () => {
      state.date = day.date; state.month = day.date.slice(0, 7);
      run("Loading day", loadDays);
    }, { class: `day-row${state.date === day.date ? " selected" : ""}` }));
  }
  if (state.query && state.days.length === 0) rail.append(el("p", { class: "muted", text: "No journal matches." }));
  layout.append(rail);
  const content = el("article", { class: "day-content" });
  content.append(el("header", { class: "pane-header" }, el("h2", { text: `Journal — ${dateLabel(state.date)}` }),
    button("Export…", () => { run("Exporting journal", async () => { await api.exportJournalDay(state.date); }); }, { disabled: busy })));
  const detail = state.detail?.date === state.date ? state.detail : null;
  if (state.error) {
    content.append(el("div", { class: "notice error", text: state.error }),
      button("Retry loading journal", () => run("Loading journal", loadDays), { disabled: busy }));
  } else if (detail) {
    const metrics = el("div", { class: "day-metrics" });
    for (const [number, label] of [[detail.recordedItems, "Files recorded"], [detail.filesChanged, "Metadata changes"],
      [detail.notes.length, "Notes"], [detail.foldersScanned, "Folders scanned"]]) {
      metrics.append(el("div", { class: "day-metric" }, el("strong", { text: String(number) }), el("span", { text: String(label) })));
    }
    content.append(metrics, el("p", { class: "muted", text: "Manual updates · Scan times show when LIST checked metadata, not when you worked on a file." }));
    if (!detail.eventTotal && !detail.notes.length) {
      content.append(el("div", { class: "empty" }, el("h2", { text: "Start this day's journal" }),
        el("p", { text: "Write a note below, or add a folder in Library and choose Update journal to record file evidence for today." })));
    }
    for (const note of detail.notes) {
      content.append(el("section", { class: "card" }, el("h2", { text: note.title || "Note" }),
        el("p", { class: "note-body", text: note.body }), el("div", { class: "row" },
          button("Edit", () => editNote(note, run), { disabled: busy }),
          button("Delete note", () => {
            if (window.confirm("Delete this saved journal note? This cannot be undone.")) {
              run("Deleting note", async () => {
                await api.deleteJournalNote(note.id);
                if (state.drafts.get(state.date)?.id === note.id) state.drafts.delete(state.date);
                await loadDays();
              });
            }
          }, { class: "btn danger", disabled: busy }))));
    }
    if (detail.eventTotal) {
      content.append(el("h2", { text: "File evidence" }));
      const timeline = el("ol", { class: "journal-timeline" });
      const labels: Record<string, string> = { cataloged: "Cataloged", discovered: "Newly observed", changed: "Metadata changed", "not-found": "Not found", scanned: "Folder scanned" };
      for (const event of detail.events) {
        timeline.append(el("li", {}, el("span", { class: "muted", text: new Date(event.occurredAt).toLocaleTimeString(), title: event.occurredAt }),
          el("strong", { text: `${labels[event.action] ?? event.action} · ${event.folderName}` }),
          event.path ? el("span", { class: "evidence-path", text: event.path }) : null,
          el("span", { class: "muted", text: event.detail })));
      }
      content.append(timeline);
      if (detail.events.length < detail.eventTotal) {
        content.append(button(`Load more (${detail.events.length} of ${detail.eventTotal})`, () => {
          const date = state.date;
          run("Loading more evidence", async () => {
            const page = await api.journalDay(date, detail.events.length);
            if (state.date === date && state.detail === detail) detail.events.push(...page.events);
          });
        }, { disabled: busy }));
      }
    }
  } else content.append(el("p", { class: "muted", text: "Loading this day's journal…" }));
  content.append(noteEditor(run, busy));
  layout.append(content);
  pane.append(layout);
  return pane;
}
