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

## Activity tracking (opt-in via `track --install`)

The tracker records which app was frontmost, the window title (only if you
grant Accessibility), the matched document, and durations — locally, in
the same SQLite catalog. This powers hours-per-project and the Day
Capsule's TIME section. It never transmits anything; disarm any time with
`track --uninstall`.

## Telemetry

None. No analytics, no crash reporting, no update pings, no phone-home of
any kind. In local mode the only network connection the tool ever makes is
to `localhost:11434` (Ollama). Verify with Little Snitch — we invite it.

## Permissions

Watching Desktop/Downloads under launchd requires macOS Full Disk Access
for `/usr/bin/python3` (macOS TCC). The tool tells you loudly when access
is missing (`file_memory.py doctor`); it never attempts to work around a
denial.
