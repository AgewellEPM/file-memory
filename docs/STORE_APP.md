# LIST for the Mac App Store (`apps/list-store`)

**Label: PROTOTYPE → PILOT-READY once the end-to-end run in "Verification"
passes against a deployed Perslis endpoint.** Not submitted; Apple-side
prerequisites are listed at the bottom.

## Why a second build exists

The full LIST (`bar/List.app`, the "LIST Desktop") is exactly what the Mac
App Store sandbox forbids: a background service, an activity collector, VM
control over loopback sockets, and desktop observation. Apple does not let a
store binary "unlock" those with an in-app purchase either (guideline 2.5.2;
the sandbox has no entitlement for them). So the product ships as two builds:

| Build | Channel | Contains |
|---|---|---|
| **Store app** (this) | Mac App Store, sandboxed | Folder catalog viewer + Perslis-hosted AI + "Get LIST Desktop" |
| **LIST Desktop** | Notarized DMG from perslis.com (free) | Everything: daemon, collector, Days, video memory, projects, bridges |

The store app is useful on its own (catalog + questions) and shows the full
feature set with a link to the free download. It never downloads or executes
anything itself.

## What the store app does

- **Library.** The user picks a folder in the system open panel (the only way a
  sandboxed app gains access). LIST walks it within hard bounds (20,000 files,
  depth 12; hidden entries, symlinks, `node_modules`/`target`/`Library`
  skipped) and records **names, kinds, sizes, and dates only**. Contents are
  never opened. The catalog lives in the app container
  (`~/Library/Containers/com.list.memory.store`). Absolute paths stay local.
- **Ask.** Questions go to the Perslis AI lane (`contracts/perslis-ai/v1`):
  the question, up to 12 prior turns, and a bounded projection of the catalog
  (≤400 items, relative paths). The session response carries the model and a
  data policy the UI shows before the first question; a policy claiming
  storage or training use fails validation and is never shown as safe.
- **LIST Desktop.** Feature list, a read-only loopback probe of
  `127.0.0.1:47321/v1/health` to say whether LIST Desktop is installed, and a
  button that opens `https://perslis.com/list/desktop` in the browser.
- **Settings.** Sign in with Google (opens perslis.com in the browser; the
  grant comes back through the app's URL scheme `com.list.memory.store://`
  and is exchanged for a session plus a refresh token, so signing in happens
  once), a beta access code as the fallback, the privacy statement, and a
  developer endpoint override restricted to `https://perslis.com` or loopback.
  The flow is described in `docs/PERSLIS_AI.md`.

Deliberately absent: the `list-core` sidecar, `tauri-plugin-shell`, the
updater (App Store apps must not self-update), arbitrary `open` of paths,
and any capability beyond `core:default`. The webview CSP is
`default-src 'self'`; all HTTP happens in Rust.

## Entitlements

`packaging/macos/store/List.entitlements` (local verification) and
`List.mas.entitlements` (submission, adds the team/application identifiers):
`app-sandbox`, `network.client`, `files.user-selected.read-only`, and
`files.bookmarks.app-scope`. Nothing else.

Folder access across launches: when a folder is picked, the app mints a
security-scoped bookmark (`src-tauri/src/bookmarks.rs`) and stores it with the
folder; Rescan resolves it on a blocking thread, opens scoped access for the
scan, closes it afterwards, and re-mints a stale bookmark. If minting fails
the folder still works for the current launch and the Library row says
"re-add after relaunch to rescan".

Secrets: the beta access code and the Perslis session live in the user's
Keychain under the service `com.list.memory.store`
(`src-tauri/src/secrets.rs`); the catalog database never holds them, and a
pre-Keychain database is migrated once on startup. Ad-hoc dev builds change
identity on every rebuild, so macOS may prompt to allow the new build to read
an item the previous build created; the team-signed store build does not.

Known limitations (tracked, not hidden):

- Chat history is kept in memory and rebuilt on every render; "New
  conversation" clears it. Replayed turns are cut to the contract's 4,000
  characters so a long answer never blocks the next question.
- Bookmark persistence was verified with unit tests outside the sandbox
  (bookmark round-trip) and with the ad-hoc signed bundle's entitlement; the
  relaunch-and-rescan path inside the sandbox still needs a GUI run.

## Verification

Hermetic (no network, no certificates):

```bash
cargo test -p list-contracts -p list-store      # contract + catalog + store + fake-Perslis client tests
cd apps/list-store && npm ci && npm run build   # TypeScript strict build
```

Sandbox proof (ad-hoc signature carrying the sandbox entitlement; macOS must
create the container on launch):

```bash
apps/list-store/scripts/verify-sandbox.sh
```

End to end against a local Perslis (`~/kist-site` worktree, see
`docs/PERSLIS_AI.md`): run the endpoint on loopback, set the endpoint in
Settings → Developer, connect with a beta access code, add a folder, ask.

Run on 2026-09-24 (isolated test display, ad-hoc signature with the sandbox
entitlements, loopback lane with the fake upstream): macOS created the app
container and the catalog database inside it; Settings → Developer accepted
`http://127.0.0.1:8799` and rejected other hosts; Connect returned a session
showing the model and the data policy; Add Folder opened the system panel and
a folder chosen through it was cataloged (4 visible files; `.hidden/` and
`node_modules/` skipped); Ask rendered the question, the answer, the model
label, and two referenced paths, with the conversation replayed on the second
question. The review fixes after that run (chat replay window, folder
truncation, request cap) are covered by unit tests; the GUI run was not
repeated on the rebuilt bundle.

## Apple-side prerequisites (owner)

1. App Store Connect app record for `com.list.memory.store` (name, category
   Productivity, age rating, privacy nutrition labels: "Data not collected"
   except the question text sent to Perslis when the user asks).
2. Certificates: *3rd Party Mac Developer Application* and *Installer*.
3. Mac App Store provisioning profile for the bundle id, saved locally.
4. `LIST_MAS_PROFILE=… apps/list-store/scripts/build-mas.sh` → `dist-mas/LIST.pkg`.
5. Upload with Transporter, add screenshots, submit. First review is typically
   1–3 days; provide a beta access code as the review demo credential.
