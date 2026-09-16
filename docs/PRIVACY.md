# Privacy

file_memory reads your files. Here is exactly what that means — in plain
terms, because a tool like this deserves scrutiny.

## What is read

- **Indexing** (`index`, `watch`, `search`): file *paths, names, sizes, and
  timestamps* only. File contents are not read for indexing.
- **AI capture** (`watch --ai`, `organize` without `--no-ai`): for each file
  being captured, the first 8KB of text (binary files excluded) and, for
  images up to 4MB, the image content — sent to the AI backend below.

## Where it goes

- **By default: nowhere.** The default AI backend is local
  ([Ollama](https://ollama.com) on `localhost:11434`). File content never
  leaves your machine. With no Ollama installed, metadata falls back to
  filename heuristics — still fully offline.
- **Google Gemini is explicit opt-in** (`--ai-provider gemini`, or setting
  an explicit `--ai-model`): file content described above is sent directly
  from your machine to Google's API using **your own** `GEMINI_API_KEY`.
  There is no proxy, no relay, and no server of ours in the path — we don't
  have one.

## What is stored, and where

- Everything lives locally in `~/.file_memory/` (SQLite catalog + JSON
  sidecars). Delete that directory and the memory is gone.
- Captured files also get native **Finder tags** written to them (the same
  tags Finder itself uses), so Spotlight can find them. Opt out with
  `--no-finder-tags`.

## Activity evidence

When List's collector is enabled, it writes an append-only local ledger of
app activation, focused window/document (Accessibility permission), idle
duration, interaction *type* (click, key, scroll), sleep/wake, drive
mount/unmount, and filesystem change events. It never stores key contents or
mouse coordinates. Days separately reports engaged time, session span,
collector coverage, background command runtime, and unknown gaps.

Optional zsh integration records command start/end, exit status, terminal,
working directory, and Git root. The default **redacted** policy stores only
the executable name and a short command hash. Full command text is opt-in;
command collection can also be disabled.

ScreenCaptureKit transition snapshots require **Deep** privacy mode,
"Screens on Transitions," and Screen Recording permission. They are off by
default, stored locally, respect excluded apps, and follow the configured
retention period.

Pause or resume in Settings → Activity & Privacy, or with
`file_memory.py activity pause|resume`. Raw evidence defaults to 90-day
retention. Pausing does not rewrite or delete prior history.

## TinkyStream video memory

Finalized five-minute screen archives remain on the configured external
PRO-G40 drive. LIST reads those MP4s to build time-aligned visual descriptions
with a local Ollama vision model on `localhost`; the video processor is pinned
to the local provider and does not use the configured cloud fallback chain.

LIST stores the resulting `.transcript.md` and `.analysis.json` beside each
MP4, plus searchable observations, action-chain steps, and graph relationships
in `~/.file_memory/catalog.sqlite`. It samples the video every ten seconds; it
does not add microphone recording. Likely passwords, access/authentication
codes, API keys, tokens, private keys, and recovery phrases are replaced with
`[REDACTED SECRET]` before any transcript, analysis sidecar, database row, or
graph evidence is written. Pixel observations and inferred goals/intents are
kept as separate evidence classes.

Model-authored captions and summaries are also normalized so an apparent click,
keystroke, or navigation event is attributed only to an unconfirmed actor. A
screen recording alone is never treated as proof that Luke performed it.

An evidence-counted behavior profile is also stored on the external drive at
`TinkyStream Archive/List Memory/behavior-profile.json` and `.md`; the internal
catalog keeps only the searchable index and graph projection needed for List
recall. Profile files and per-video sidecars are owner-readable only. A routine
must recur in at least two independent completed videos at sufficient
confidence, and inert screen states are excluded. This profile is context for
answers and proposed plans only: it does not authorize UI control, typing,
moving or deleting files, or sending data. Executable automation continues to
require a named workflow, current-state validation, and explicit approval.
Repeated navigation evidence may be saved as a workflow candidate, but those
records contain no live UI address or authority token and are always emitted
with `executable: false`. A candidate cannot become an action merely because it
was observed frequently. Application focus events also retain unknown actor
attribution unless independent evidence establishes that they reflect the
user’s intent rather than automation or system behavior.
Material intervals not covered by a finalized full-stream manifest are recorded
as capture gaps with exact boundaries. LIST treats those intervals as absent
evidence and never fills them with inferred behavior.

The periodic analyzer is supervised by the always-running List login app so
macOS attributes removable-volume access to List rather than to a bare Python
LaunchAgent. It processes one archive at a time. Derived contact-sheet PNGs are
removed after their observations have been durably written; they can be
regenerated from the untouched MP4 if analysis needs to be repeated.
If the external drive or local Ollama service is unavailable before a job
starts, LIST pauses the job without sending evidence elsewhere or consuming a
content-analysis retry. The same fail-closed pause applies if Ollama stops
responding midway through a video; temporary contact sheets are removed and the
attempt remains available for a later local retry.

## Telemetry

None. No analytics, no crash reporting, no update pings, no phone-home of
any kind. In local mode the only network connection the tool ever makes is
to `localhost:11434` (Ollama). Verify with Little Snitch — we invite it.

## Permissions

The native collector has its own macOS permission identity. Accessibility is
needed for window/document context, Input Monitoring for passive interaction
types, Screen Recording only for opt-in transition captures, and Full Disk
Access for protected folders. List exposes the real grant state and unknown
coverage; it never attempts to work around a denial. Filesystem events prove a
change occurred, not that every file was read or opened.
