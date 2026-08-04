# FileMemoryBar v2 — UX plan (NN/g-grounded)

Author role: product UX for a menu-bar memory companion. Reference:
Nielsen's 10 usability heuristics; macOS HIG for menu bar extras.
Sketch from Luke: `[Dates - Conversations][Search Bar]`.

## 1. Information architecture

Three modes, one persistent scoped search — the mental model is
"three views of one memory," not three apps:

```
┌────────────────────────────────────────────────┐
│ [ Files │ Days │ Chat ]   🔍 Search ______  ⚙ │  ← mode + scoped search + menu
├────────────────────────────────────────────────┤
│                                                │
│   FILES  visual result rows (thumbnail, name,  │
│          summary/why, Finder reveal)           │
│                                                │
│   DAYS   date rail (newest first) → journal    │
│          reader for the selected day           │
│                                                │
│   CHAT   conversation thread + composer at     │
│          bottom; date picker for past sessions │
│                                                │
├────────────────────────────────────────────────┤
│ status: “14 results · local model ready”       │  ← always-on system status
└────────────────────────────────────────────────┘
```

- **Files** — what you have (today's default landing view).
- **Days** — what happened (the auto-journal timeline).
- **Chat** — talk to it (ask + conversation are ONE thing; the old separate
  "Ask" field violated recognition-over-recall by making users decide
  which box a question belongs in).

## 2. Heuristic-by-heuristic decisions

1. **Visibility of system status** — persistent status line (result count,
   model readiness, "thinking…" during chat); spinner replaces the stale
   "Searching…" label bug from v1; Days shows "journal not written yet"
   with an action rather than emptiness.
2. **Match the real world** — modes are nouns users say ("files", "days",
   "chat"); journal reads as prose with dates, not database rows; relative
   dates ("Today", "Yesterday") in the rail.
3. **User control & freedom** — Esc closes the popover; every mode
   reachable in one click and ⌘1/⌘2/⌘3; chat is stateless-safe (a bad
   question costs nothing); Quit demoted into the ⚙ menu so it can't be
   hit accidentally (v1 had it as a naked bottom button).
4. **Consistency & standards** — SF Symbols, system fonts, native
   segmented control; search field top-right like Finder/Spotlight;
   double-click opens, ⌘-click reveals — Finder's own grammar.
5. **Error prevention** — no destructive actions in the surface at all;
   organize/move stays CLI-only; composer disabled with explanation when
   the local model is down (instead of failing after typing).
6. **Recognition over recall** — thumbnails not paths; each chat answer
   lists the memory rows it was grounded on (chips under the reply), so
   users see *why* the answer exists instead of trusting a black box.
7. **Flexibility & efficiency** — ⌘1/2/3 mode switch, Enter-to-search,
   composer history (↑ recalls last message); power path stays CLI.
8. **Aesthetic & minimalist** — one accent color, two text weights;
   "watch existing" origin noise from v1 rows is gone (summary or why is
   the subtitle, never internal bookkeeping strings).
9. **Error recovery** — every failure states the fix in the sentence:
   "Local model isn't running — start Ollama, then retry" with a Retry
   button; doctor is one click away in ⚙.
10. **Help & documentation** — first-run empty states teach by example:
    Files shows "Ask me: 'banking screenshots last week'"; ⚙ links
    Privacy and the README.

## 3. Key flows

- **Search (Files)**: type → Enter → rows; status shows count; Reveal-all
  pulls the set into Finder selection.
- **Browse a day (Days)**: pick date → journal prose renders → the day's
  captures listed under it as clickable file rows (journal → files in two
  clicks, zero recall).
- **Converse (Chat)**: type in composer → grounded reply appears with
  source chips → transcript autosaves; "learned about you" facts surface
  as a distinct line when a session teaches something; past days
  selectable from a popup.
- **Recover**: any backend error → inline sentence + Retry + doctor link.

## 4. Scope

- **v2 (this build)**: segmented modes, scoped search, Days rail+reader
  with day-capture list, Chat thread+composer via `chat --json` (grounded,
  learning surfaced), status line, ⚙ menu (doctor, reveal data folder,
  privacy, quit), Esc/⌘1-3 keys, empty/error states as specified.
- **v2.1 (next)**: arrow-key row selection + Space Quick Look, streaming
  chat tokens, global hotkey (⌥Space), source chips clickable to reveal,
  journal markdown rich rendering, conversation full-text search.

## 5. Non-goals

No accounts, no cloud sync, no notifications center spam, no onboarding
wizard longer than one empty-state sentence. The bar stays a thin view
over the CLI brain — every feature must exist in the CLI first.
