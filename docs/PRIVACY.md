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
