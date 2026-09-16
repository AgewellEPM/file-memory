# Applications

Open **Applications**, directly under **Notes**, to browse your product shelf.
The shelf spans all dates and uses the calendar's space. Add a project folder,
edit its name, platforms, brief and current focus, then customize its release checklist.

Each checked requirement earns 100 XP. Percentage is completed requirements divided
by total requirements, rounded down. New apps start **Not assessed** at 0%; an empty
checklist is also 0%. A completed checklist says **Checklist complete** and still asks
for a final evidence review. It is a personal release plan, not automated certification.
The default eight requirements can be removed with their context menu; add specific
blockers using the field below the checklist.

Open **Notes & proof** beside a requirement to edit its title, review notes and
remaining blocker. Adding a blocker reopens the requirement and prevents checking
it off until that blocker is cleared. Checking a requirement records a review
timestamp; notes and evidence never add XP by themselves.

Attach a local report, test result or screenshot (up to 20 MiB), or save an HTTP(S)
link. Each requirement holds up to 24 attachments. Files are copied into private
`applications/evidence` folders inside the selected library, with a SHA-256 hash
of the imported bytes. Links are saved without fetching them. Removing a reference
retains the original and copied file. Attachments save immediately; requirement
edits save with **Save Requirement**. Unadded link drafts must be added or cleared
before saving, and closing with unsaved edits asks before discarding them.

**Copy Release Brief** copies the current product brief, focus, actual checklist
progress, every review note and blocker, and all stored evidence references. It
works without a FortuneWheel run. The export reads the catalog without changing
it or opening files, URLs or mission packets; stored hashes are metadata, not a
claim that the attached result passed. CLI: `applications release-brief --id ID`.

Use **Add Media** for product photos, screenshots, demo videos or replacement box art.
Videos play in the native player and pause when switching apps or leaving Applications.
Supported photos: PNG, JPEG, HEIC, TIFF, WebP. Videos: MP4, MOV, M4V, up to 2 GB.
Imported files are copied into the selected List library's `applications/media` folder.
Media imports create private files exclusively, enforce the size limit while copying,
and never overwrite an earlier copy if a destination collides or saving fails.
Removing media only removes its reference. Originals and local copies remain intact.
Archive hides an app; adding the same folder restores its saved brief, checklist and media.

Application documents live in the existing library SQLite database. The CLI is
`python3 file_memory.py applications`; `--base-dir` works as with other List commands.
Mutations accept a JSON `--payload` and, for existing products, `--id`.

Validation: `python3 -m unittest discover -s tests -p test_applications.py -v`.
The native feature is compiled by `bar/build-filememory-bar.sh`.

## FortuneWheel and Outreach

Each application has **Analyze Project**, **Build from Plan**, **Resume**, **Stop**,
and **AI Handoff** controls. FortuneWheel creates an immutable application mission
in its existing BuildRoulette mission directory. The analysis has six ordered roles:
business analyst, market/outreach strategist, designer, architect/programmer,
QA/release engineer, and lead producer. Each role saves a professional report and
passes an evidence gate before handing off. A report must actually exist before
the stage can pass. The final `ACTION_PLAN.md` and `HANDOFF.md` explain the next
exact action for an AI without relying on this conversation.

**Build from Plan** requires completed analysis for this same application and
source folder. The run implements a bounded release slice, verifies it, prepares
Outreach work and leaves remaining tasks in its handoff. The worker retains its
existing turn and time limits. Analysis or stage completion never checks List's
release requirements automatically and never constitutes production approval.

The native FortuneWheel CLI accepts `--application-command` with JSON on stdin;
List calls it through `application-ai`. `--prepare-only` prepares a packet without
dispatching AI. Runs consume the configured signed-in Claude account only after
the user's start action. Worker status and unresolved earlier-run evidence are
shown in List; those records are never reset to make a start succeed.
When execution is unavailable, **Prepare AI Handoff** saves the locked project
packet without starting a model. **Review Worker Blocker** shows the original
mission, action and evidence locations. Completed reports stay available even
when an unrelated worker action prevents a new run.

New mission packets also snapshot checklist notes, blockers, review timestamps
and attachment metadata. All blockers and user checkboxes remain visible; bounded
optional excerpts identify any omitted notes or attachment references. The full
supplied checklist metadata is hash-bound. Oversized mandatory content is rejected
instead of silently dropping blockers. Preparation does not open or verify evidence.

**Run History** keeps previous analysis and build packets when another plan
becomes current. Open any saved handoff to read/copy it or open its reports.
Historical copies identify themselves as reference material, so the next AI is
not instructed to replay earlier work automatically.
When a saved handoff is missing or cannot be safely read, the handoff sheet and
copied text show FortuneWheel's explanation. The copied instructions omit the
unavailable handoff file; clipboard failures are shown in the sheet.

**New Plan** puts an inactive current mission into history and returns to setup.
It does not delete files or clear worker claims. It is unavailable for that
mission's queued, active or unresolved work. An unrelated worker blocker can
still allow an inactive plan to be saved while keeping AI execution blocked.

**Use This Plan** restores a selected saved mission and its locked Outreach
business without starting AI. Build plans keep their associated prior analysis.
Any displaced inactive plan stays in history, and edited product briefs, focus,
release steps and media remain intact. Restoration cannot replace a current
mission that is running or needs its own recovery review.
Saved mission mode and identity are checked against FortuneWheel's immutable
packet; missing legacy mode is recovered from that packet. Conflicting metadata
is rejected. A fresh analysis does not inherit a build-only prior-report requirement.

Analyze, Build, Resume, Stop and New Plan carry the displayed current packet to
the backend. If another window or command changes it before dispatch, the action
is refused and status refreshes. CLI callers can use `--packet PATH` or
`--expect-no-packet` to request this check; omitting both keeps existing CLI behavior.
Visible controls poll status even after an error or worker blocker, so recovery
does not require restarting List.

Open the installed Outreach app, then use **Link Business** to select a real
workspace returned by its MCP server. A mission pins that business ID. The live
FortuneWheel worker routes typed Outreach actions through a dedicated host adapter
and the same durable action ledger used for project work. The AI has no direct
execution tools. Analysis can read only the linked business's local records. The
build outreach specialist can save local launch notes and draft copy composed
within the existing Claude run. It cannot send, approve a strategy, create a
campaign or mutate cloud tasks.

Outreach's `outreach.draft` tool invokes its configured tenant AI service; it is
not part of the FortuneWheel Claude subscription meter. That operation remains
unavailable under the worker's zero-paid-API policy. Draft text can still be saved
as a local note for review. Interrupted or uncertain note writes remain recorded
and are never replayed automatically. Endpoint credentials remain host-private
and never enter the mission prompt or action evidence.
An unfinished mission keeps its original business binding; New Plan preserves it
in history before allowing different setup. The screen displays the saved
mission's name or UUID. A running Outreach app with no saved business
workspaces shows a setup message in the business picker.

Validation also includes `tests/test_application_ai.py` and FortuneWheel's
application mission, command, action policy, broker and native transport tests.
The live worker uses its existing bounded file/check operations. Native desktop
inspection and unsupported project test commands must be reported as dependencies;
the worker cannot substitute a browser or invent UI verification.

## Cover artwork

Built-in imagegen generated `bar/assets/applications/retro-memory.png`, which is also
copied into List.app's resources at build time. The application draws product titles,
platforms, colored spines and developer-edition labels over this shared cover artwork.
Users can replace each cover independently. This is illustrated packaging, not a product screenshot.

Generation prompt:

Use case: product-mockup. Create one portrait 2:3 illustration used as the front-cover background of a vintage 1993 premium software box inside a modern dark macOS app. No actual box geometry, no typography, no logos, no lettering, no border. Full bleed airbrushed late-80s/early-90s computer-magazine cover artwork: one luminous pale icy blue translucent monolith of stacked glass memory tiles standing over a midnight navy perspective grid, delicate orbital rings circling the central glass form, cyan and muted lavender spectral reflections, tiny distant stars. Elegant, tangible print texture, beautifully lit 3D raytraced retro-futurist software packaging aesthetic, rich midnight navy shadows. Central object sits in middle and lower half, top quarter nearly empty midnight blue for application title to be drawn by code. Understated mint glints. Absolutely no text.

## Validation notes

The latest bug-fix update passes all 61 List application/storage/dispatch/Outreach
tests, 45 FortuneWheel application/prior-report/Outreach tests, and two native
backend pipe regressions. The old sequential pipe reader reproduced a deadlock;
the installed reader drains both streams concurrently and reports quiet failures.
The current full FortuneWheel suite passed 250 tests across 27 suites with no failures.
Both updated builds are installed and signed,
and FortuneWheel's idle worker is restored and verified. A real installed CLI check
verified two retained plans, restoration, earlier handoff access, refusal of an unowned
packet and preservation of an edited brief. Worker journals were unchanged and no AI
run started. The evidence update was also checked through the installed CLI:
private file copies and import hashes matched, blank labels gained useful defaults,
blockers prevented completion and reopened completed requirements, reference
removal retained files, and a prepare-only FortuneWheel packet preserved the evidence
metadata. The copied release brief left the catalog unchanged. Proof:
`/private/tmp/List-evidence-validation-20260910.json`. The installed
bug-fix CLI check also rejected six stale actions, restored a legacy saved mode
from its immutable packet, rejected contradictory metadata, and verified private
media copies. Proof: `/private/tmp/List-application-bugfix-validation-20260910.json`.
The live
installed Outreach MCP responds successfully and currently returns an empty
business list. FortuneWheel's earlier fixture action consumed its one-use permit
while attempting a create-only write to an existing HANDOFF.md. Its generic
unknown-outcome receipt cannot establish complete recovery, so the history and
admission block remain intact. New status diagnostics identify the exact action
and evidence, and packet-baseline checks prevent that known trigger on new runs.

The updated List build is installed and signed. TinkyVision captured its visible
window and verified the Applications sidebar entry under Notes on the preceding
build. After the evidence update, List relaunched, but the latest TinkyVision
capture reported no visible List window and Terminal remained frontmost. The new
editor and clipboard control still need interaction verification. No
isolated UI session was started because a guest remained running at the final
host check. No guest was changed. See [the continuation handoff](APPLICATIONS_HANDOFF.md)
for exact source locations, validation and remaining work.

The backend pipe regression harness uses Foundation command-line children only:
compile `bar/BackendProcessOutput.swift` with
`bar/tests/BackendProcessOutputTests.swift`, then run the resulting executable.
It creates no native UI test session or browser process.
