# LIST App Store implementation progress

Objective: complete the readiness work from `APP_STORE_AUDIT_20261111.md`.
Luke explicitly selected a sandbox-compatible Days journal in the store
edition, alongside Library and Ask. Preserve the full separate desktop build.

Checkout: `/Users/lukekist/file_memory`, branch `swift/monolith-split`.
This is an implementation checkpoint, not an App Store readiness claim.

## Implemented at this checkpoint

- Store Days calendar, local notes with edit/delete/search, scan evidence,
  and a native Save panel export. New `journal.rs`, `days.ts`, and `dom.ts`
  are connected through the existing Tauri commands and frontend entrypoint.
- Scan evidence uses observation time, does not claim file creation time,
  avoids duplicate unchanged file captures, and infers missing files only
  from complete readable scans. Removing a folder also removes its evidence.
- Journal notes are excluded from the hosted AI catalog projection.
- Editable frontend controls retain their drafts, focus, and caret across
  rendering; stale library searches cannot overwrite newer results.
- Desktop journal failures show Retry/Details, preserve a valid saved
  digest, and never display unavailable counts as a successful empty day.
  The date-only LIVE badge is replaced with a manual snapshot timestamp.
- Native build defaults to an explicit macOS 13 target matching both app
  plists. Removable-drive copy is no longer tied to Luke's drive name.
- Plain `day-summary` reads recorded evidence without importing the collector
  spool, reconstructing markers, scanning terminal logs, or scanning Git.
  Explicit write/AI refresh paths retain collection behavior.
- Existing timestamp indexes narrow candidates before datetime normalization.
  The collector overlap reducer now uses an interval heap instead of repeated
  exhaustive searches, preserving priority and insertion-order ties.

## Observed evidence

- Focused Rust suite: 48 passed, one ignored Keychain test.
- Store TypeScript/Vite production frontend builds successfully.
- Full Python suite: 716 passed before the final interval-sweep change;
  17 focused activity tests pass after that change, including comparison
  with exhaustive overlap selection. Repeat the full suite before handoff.
- Native journal presentation harness passes for genuine empty days,
  backend failures, malformed counts, and wrong-date payloads.
- The actual November 7 summary previously exceeded 50 seconds. After the
  read-path, index, and reducer fixes, the actual CLI returned in 3.15 seconds:
  exit 0, zero captures, 20 timeline events, stored-snapshot evidence mode.
- Private diagnostic evidence:
  `/Users/lukekist/Verification/LISTAppStore-20261112/`. Payloads can contain
  personal work data; do not publish them or commit them.
- A separate native review app was built at
  `/Volumes/PRO-G40/LISTAppStore-20261112/LIST Desktop Review.app`. Its bundled
  Python brain predates the final reducer fix and must be refreshed/rebuilt
  and signed before launch. The normal native app was left running untouched.

## Open work and boundaries

- Finish explicit cloud consent and bundled privacy manifest/policy, compliant
  sign-in/account lifecycle, and the matching listing metadata.
- Build/install the actual sandboxed store application, verify persistence,
  folder grants after relaunch, notes, search, export, and native errors.
  Launch on the normal desktop and use Luke's screenshots for visual judgment.
- Public LIST routes still returned 404 at audit time. The existing backend
  implementation is on kist-site branch `feat/list-ai-endpoint` (`4bad692`).
  Its old worktree path is prunable. The main kist-site checkout is heavily
  dirty; do not merge or deploy it wholesale. Inspect current production and
  prepare an isolated backend checkout against the actual release source.
- Current www/perslis production is Vercel deployment
  `dpl_CaH1dsoRNA7TLBfbgsMR9LAHmviz` (Nov 5). Its function list has no LIST
  routes. Restore real routes/provider/auth configuration with focused checks.
- Apple application/installer distribution identities and matching store
  profile remain missing locally; App Store Connect record/portal unverified.
  Apple upload validation and real-provider authentication/AI remain open.
- Disk space is tight on both disks. A task-owned incomplete Rust cache copy
  on PRO-G40 was removed; the original `target/debug` is intact. Last check:
  internal about 2.0 GiB free, PRO-G40 about 2.3 GiB. Recheck before builds.
- Preserve the three pre-existing untracked paths:
  `apps/list-store/src-tauri/Info.plist`,
  `packaging/macos/store/submission.json`, `scripts/list_store_release/`.
  They are outside this checkpoint unless deliberately integrated later.
