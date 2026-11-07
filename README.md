# LIST

> LIST is the product: a filesystem that remembers. The native `List.app` is
> the canonical macOS experience. A portable LIST Core supplies verified
> evidence, durable jobs, and legacy-system connections behind that interface;
> Windows and Linux clients use the same contracts without creating a second
> product or brand. See [docs/LIST_BUILD.md](docs/LIST_BUILD.md) for the current
> architecture, safety boundary, and honest platform status.

`file_memory` is a lightweight macOS-friendly script that does two things:

1) indexes files and keeps a local catalog, and
2) lets you attach and query memory metadata for files (`summary`, `why`, `linked_to`, `origin`, `importance`, `tags`, `notes`).

It uses:
- local SQLite database + metadata sidecars rooted at `~/.file_memory`:
  - `~/.file_memory/catalog.sqlite`
  - `~/.file_memory/metadata_sidecar/`

You can redirect all metadata output to a specific directory.  
When you run REPL mode, it will always ask for the metadata directory at startup (press Enter to accept the default). This controls both the DB and the sidecar files.

```bash
FILE_MEMORY_BASE_DIR=/path/to/metadata/root python3 file_memory.py ...
```

or per command:

```bash
python3 file_memory.py --base-dir /path/to/metadata/root status
```

The path is treated as a folder; if you pass a file path, its parent folder is used.
This keeps metadata in one place instead of writing per-file metadata attributes.

**Privacy:** 100% local by default — no telemetry, no servers, cloud AI only
by explicit opt-in with your own key. Details: [docs/PRIVACY.md](docs/PRIVACY.md).

**Bring any model.** The AI layer is universal — see what's detected, pick
one, done:

```bash
python3 file_memory.py models            # what's available on this machine
python3 file_memory.py models use claude # everything now uses it
python3 file_memory.py models test       # prove it answers
```

- `local` — Ollama on this machine (vision model auto-detected, e.g.
  `qwen3-vl`). **Privacy default: content never leaves the machine.**
- `claude` — your Claude Code subscription via the `claude` CLI, keyless.
- `openai` — your ChatGPT subscription via the `codex` CLI (keyless), or
  `OPENAI_API_KEY`.
- `gemini` / `grok` / `anthropic` — your own API keys.
- `deepseek` / `qwen` / `kimi` / `glm` — Chinese labs, your own keys
  (DeepSeek is text-only: chat/journal yes, image capture falls through).
- `custom` — **any** OpenAI-compatible endpoint (`FILE_MEMORY_CUSTOM_URL`
  + `_KEY` + `_MODEL`): OpenRouter, llama.cpp, vLLM, whatever ships next.

`--ai-provider` on `watch`/`organize` overrides per run; `auto` = your
saved default, else local-first. Vision is required for image capture, so
text-only providers are skipped automatically when a screenshot needs
describing.

`--ai-model` (and the model saved by `models use <provider> <model>`) binds
to **one** provider only — the one you chose, or the head of the auto
chain. Fallback providers always use their own defaults, so a bad model
name can never poison the whole chain.

## Install / run

Requirements: macOS with Xcode Command Line Tools (`xcode-select --install`)
for `/usr/bin/python3` (3.9+, no third-party packages) and, only if you want
the menu bar app, `swiftc`. [Ollama](https://ollama.com) with a vision model
(e.g. `ollama pull qwen3-vl`) enables fully local AI metadata.

From this folder:

```bash
python3 file_memory.py --help
python3 file_memory.py doctor   # health check — paste this into bug reports
```

Make it executable if you want:

```bash
chmod +x file_memory.py
./file_memory.py --help
```

The native app's **Quick Actions → Reset IsolatedTester** stops abandoned local
tester connections and reports the result. Active client connections and the
persistent AI workspace remain running. The same local operation is available as
`python3 file_memory.py reset-isolated-tester --json`; add `--dry-run` to inspect
eligible connections without stopping them. It does not modify the memory catalog.
The adjacent RAM meter measures memory held by abandoned connections, turns red
as it fills, and automatically clears them at 1 GiB. It checks every 15 seconds;
active connections never count toward this reset limit.

Dashboard snapshots and unattended recovery cannot read removable volumes.
Video processing starts after you open Videos and successfully access its archive;
an unavailable drive pauses automatic retries. Local builds can set
`LIST_SIGNING_IDENTITY` to a Developer ID identity to keep the app's permission
identity stable across rebuilds.

## Common workflow

### 1) Index directories

```bash
python3 file_memory.py index --root ~/Documents --root ~/Desktop --depth 3
```

Use `--all` to scan your full home directory (careful), or add `--dry-run` first.

### 2) Save context for a file

```bash
python3 file_memory.py remember ~/Documents/notes/project.txt \
  --summary "architecture notes" \
  --why "I was building the local memory system" \
  --linked-to "file_memory project" \
  --origin "local notes repo" \
  --importance 4 \
  --tags "planning,work" \
  --notes "Used these notes for the memory feature design."
```

You can also connect it to existing entries:

```bash
python3 file_memory.py remember ~/Downloads/report-v2.pdf \
  --summary "report draft v2" \
  --why "Replacing older draft" \
  --supersedes ~/Downloads/report-v1.pdf \
  --contradicts "/tmp/old-report.txt"
```

### 2b) Quick capture flow (for downloaded files)

`capture` is interactive and prompts for why you saved it, linkage, and source.

```bash
python3 file_memory.py capture ~/Downloads/report.pdf
```

Example prompts:

- Summary: what this file is
- Why: why you downloaded/saved it
- Linked to: project/task/person it belongs to
- Origin: where it came from (browser, email, etc.)
- Importance / tags / notes

You can create explicit typed links between memories at any time:

```bash
python3 file_memory.py relate --from ~/Downloads/report-v2.pdf --to ~/Downloads/report-v1.pdf --relation supersedes --evidence "latest draft"
python3 file_memory.py relations ~/Downloads/report-v2.pdf
```

Supported relation types include: `supports`, `refines`, `depends_on`, `supersedes`,
`about`, `related_to`, `relates_to`, `evidence_for`, `contradicts`, `belongs_to`,
`captured_on`, `has_topic`, `involves`, `discussed_in`, `opened_with`,
`created_during`, `modified_during`, and `derived_from`.

If you want this to happen automatically as files land in a folder, run:

```bash
python3 file_memory.py watch --path ~/Downloads --once --interval 8 --min-age 8 --auto-capture
```

Without `--auto-capture`, it prompts for each new file and asks if you want to capture now.

To auto-fill summary/tags/category using Gemini while watching, add:

```bash
python3 file_memory.py watch --path ~/Downloads --auto-capture --ai
```

`watch` can run on all files under multiple paths:

```bash
python3 file_memory.py watch --path ~/Desktop --path ~/Documents --path ~/Projects --interval 10 --min-age 10
```

To scan your whole home directory, use `--all` (large + slower, use with care):

```bash
python3 file_memory.py watch --all --auto-capture
```

You can also disable recursion (`--no-recursive`) if you only want top-level changes.

### 2c) Auto-sort and clean folders (desktop + every selected folder)

Use `organize` to infer tags/category and move files into folder buckets:

```bash
python3 file_memory.py organize --path ~/Desktop --dry-run
python3 file_memory.py organize --path ~/Desktop --target-root ~/Desktop/Sorted
python3 file_memory.py organize --all --dry-run --no-ai
```

You can also run against multiple paths:

```bash
python3 file_memory.py organize --path ~/Desktop --path ~/Downloads --path ~/Documents --target-root ~/Desktop/Sorted
```

`organize` can run with or without Gemini:

- default: Gemini metadata (for category/summary/tags/why/origin)
- `--no-ai`: use filename-based fallback metadata

If Gemini was requested but unavailable (rate limit, network, missing key),
the failure reason is printed to stderr and the fallback-labeled entry is
tagged `ai-fallback`, so you can find and re-enrich those files later:

```bash
python3 file_memory.py search ai-fallback
```

Memory entry creation is enabled by default.

- `--no-remember` disables memory writes if you only want physical sorting.

### 3) Search later

```bash
python3 file_memory.py search planning --since 2026-07-01 --until 2026-08-03
python3 file_memory.py search --min-importance 4
python3 file_memory.py search
```

A bare-date `--until` is inclusive: `--until 2026-08-03` includes everything
saved on Aug 3.

Note: `ask` and `search` operate on remembered entries (files you captured with
`remember`, `capture`, or `watch --auto-capture`). Unremembered files are still visible via `search`, but they won’t be included in `ask` answers unless remembered.

### 4) Ask natural-language-style questions

```bash
python3 file_memory.py ask "what was i working on last week"
python3 file_memory.py ask "what was i doing yesterday"
python3 file_memory.py ask "important files this week"
python3 file_memory.py ask "what was i working on this week" --ai
```

`ask --ai` uses Gemini first. If Gemini is not configured/available, it falls back to local Ollama.

### MCP (Model Context Protocol) tool server

You can run File Memory as an MCP server so another model can call it as a tool (for search/ask/remember/view/status/index workflows):

```bash
python3 /path/to/file_memory/file_memory_mcp.py
```

You can also launch MCP via the existing CLI entrypoint:

```bash
python3 file_memory.py mcp --base-dir /path/to/metadata/root
```

Quick one-click launcher (generated with this checkout's path baked in):

```bash
python3 file_memory.py launcher mcp --dest ~/Desktop
```

For an MCP host config, add a server entry similar to:

```json
{
  "mcpServers": {
    "file-memory": {
      "command": "/usr/bin/python3",
      "args": ["/path/to/file_memory/file_memory.py", "mcp"]
    }
  }
}
```

Optional: keep metadata in a fixed location for all model calls:

```json
{
  "mcpServers": {
    "file-memory": {
      "command": "/usr/bin/python3",
      "args": ["/path/to/file_memory/file_memory.py", "mcp"],
      "env": {
        "FILE_MEMORY_BASE_DIR": "/path/to/metadata/root"
      }
    }
  }
}
```

Or pass `--base-dir` directly:

```json
{
  "mcpServers": {
    "file-memory": {
      "command": "/usr/bin/python3",
      "args": ["/path/to/file_memory/file_memory.py", "mcp", "--base-dir", "/path/to/metadata/root"]
    }
  }
}
```

Available MCP tools:

- `search`: semantic/keyword lookup over entries + indexed files
- `ask`: natural-language query and optional AI summary
- `remember`: save metadata for a path
- `relate`: create a typed relation between memories
- `relations`: inspect all relations touching an entry
- `view`: inspect path or entry ID timeline
- `status`: show db counts and recent items
- `index`: one-pass index command for given paths
- `set_base_dir`: switch metadata root for the session
- `index_screenshot_folder`: index macOS screenshot output path

### Track macOS screenshots (including temporary capture locations)

If you need to track the folder where macOS is writing screenshots, first check the configured location:

```bash
defaults read com.apple.screencapture location
```

Then index that location:

```bash
python3 file_memory.py index --root /var/folders/.../NSIRD_screencaptureui_.../
```

You can also track it continuously while you work:

```bash
python3 file_memory.py watch --path "/var/folders/.../NSIRD_screencaptureui_.../" --auto-capture --min-age 2 --once
```

Or use MCP tool `index_screenshot_folder` (it will resolve the macOS configured path when available and index that folder by default).

### 5) Inspect one item

```bash
python3 file_memory.py view 1
python3 file_memory.py view ~/Documents/notes/project.txt
```

### 6) Check health

```bash
python3 file_memory.py status --verbose
```

### 7) Run as a terminal REPL (recommended)

```bash
python3 file_memory.py repl
```

In REPL mode, it asks where metadata should be stored, then keeps you inside one terminal session with commands:

  - `base` or `set-base <path>` (change where metadata is saved for the current REPL session)
- `search`, `ask`, `remember`, `capture`, `relate`, `relations`, `view`, `status`, `watch`, `organize`, `ui`
- `help` (command help), `exit`

Tip: if you want a double-click launcher (generated, path baked in):

```bash
python3 file_memory.py launcher repl --dest ~/Desktop
```

### Always-on capture (LaunchAgent)

To make capture survive reboots and closed terminals ("install it once, it
just runs"):

```bash
python3 file_memory.py agent install                      # watches ~/Desktop + ~/Downloads, local-only
python3 file_memory.py agent install --path ~/Desktop --path ~/Documents
python3 file_memory.py agent install --ai                 # OPT-IN: Gemini metadata (sends content to Google)
python3 file_memory.py agent status
python3 file_memory.py agent uninstall
```

The agent runs `watch --auto-capture` under launchd with KeepAlive (auto
restart), logging to `~/.file_memory/logs/`. AI metadata stays off unless you
pass `--ai` — an agent watching Desktop would otherwise ship every
screenshot, bank statements included, to Google.

### Watch command options

- `--interval` poll interval seconds (default `8`)
- `--min-age` file must be at least this old before capture prompts (seconds, default `8`)
- `--include-existing` include files already present at startup
- `--path` one or more paths to watch (defaults to common user folders)
- `--all` watch the entire home directory recursively
- `--recursive` / `--no-recursive` control recursive traversal (recursive is default)
- `--include-hidden` include dotfiles/hidden folders while watching
- `--once` run one pass and exit
- `--auto-capture` capture without interactive prompts using default flags
- `--ai` auto-fill metadata with Gemini when `--auto-capture` is active

## LIST — a filesystem that remembers

The native macOS app keeps ordinary Mac files underneath one shared evidence
graph:

- **Files** answers what exists and provides readable previews plus grounded research.
- **Days** answers what happened using observed local activity and a live daily summary.
- **Videos** plays finalized five-minute TinkyStream archives from the external
  PRO-G40 and shows their local visual transcript, in-depth description,
  connected action chain, and graph patterns.
- **Chat** answers what it means and keeps every cited file attached to the conversation.
- **Topics** groups meaningful concepts across files, projects, days, and conversations.
- **People** shows explicit `person:Name` relationships without guessing identities.
- Global search retrieves the same evidence from every view.

Right-click any result for **Why Is This Here?**, Quick Look, rename, move,
duplicate, new folder, Trash, or undo. Moves keep entries, graph nodes, and
sidecars attached to the file. The files themselves remain ordinary Mac files.

The evidence views are also available from the CLI:

```bash
python3 file_memory.py facets topics --json
python3 file_memory.py facets people --json
python3 file_memory.py explain ~/Documents/example.pdf --json
```

```bash
python3 file_memory.py bar            # builds if needed (swiftc), then launches
python3 file_memory.py bar --rebuild  # force rebuild after editing bar/*.swift
```

The app is a thin shell: every query goes through `ask`/`search --json`, so
CLI, MCP, and the bar always agree.

### Five-minute TinkyStream video memory

TinkyStream keeps its 300-frame, 1 FPS live recycler unchanged. Whenever that
ring completes, the recorder finalizes a separate H.264 MP4 and manifest under
`/Volumes/PRO-G40/TinkyStream Archive/YYYY-MM-DD/`. LIST watches only those
finalized manifest/MP4 pairs; it ignores hidden in-progress files, interrupted
fragments, and migration backups.

Each archive is analyzed by an installed local Ollama vision model in
minute-sized contact sheets. LIST joins those visual observations with its
independent activity ledger, writes `.transcript.md` and `.analysis.json`
beside the MP4 on the PRO-G40, remembers the video as a searchable file, and
adds applications, projects, topics, action steps, repeated patterns, and
chronological continuation links to the memory graph. Visible passwords,
access codes, API keys, tokens, private keys, and recovery phrases are replaced
with `[REDACTED SECRET]` before durable storage. Observed facts and inferred
intent remain explicitly distinguished.

```bash
python3 file_memory.py videos list --json
python3 file_memory.py videos show --id <archive-id> --json
python3 file_memory.py videos process --limit 1 --json
python3 file_memory.py videos profile --json
python3 file_memory.py videos workflows --json
python3 file_memory.py videos status --json
```

After each completed analysis, LIST also rebuilds an evidence-counted work-style
profile at `PRO-G40/TinkyStream Archive/List Memory/behavior-profile.json` and
`.md`. The profile counts independent videos, observed minutes, application
context, connected actions, and every material gap between finalized manifests;
it only promotes a routine after it repeats in at least two videos with adequate
confidence. List Chat receives that profile plus the detailed matching video
action chains and is explicitly told not to infer behavior during capture gaps,
so later questions and proposed workflows stay grounded in what the archive
actually showed.

Screen pixels and focus changes cannot identify who caused an action. Every
model-authored frame caption, transition, minute summary, narrative, and action
step therefore uses unconfirmed-actor wording when needed and records that
attribution as unknown; the archived MP4 remains the reviewable source evidence.

Repeated, directly observed application transitions also become durable
`evidence_candidate` workflow records in the local catalog and external
profile. Opposite transitions are folded into one connected navigation
candidate, every candidate cites the independent source videos, and
`executable` remains `false`. `videos workflows --json` exposes these
reviewable candidates without performing any UI action. Focus changes alone
cannot identify their actor, so candidates retain `actor_attribution: unknown`
until separate evidence distinguishes Luke's intent from an agent, automation,
notification, or operating-system focus change.

This learned profile is descriptive, not an authority grant. One-off actions
and passive/static screens are not treated as habits, observed actions remain
distinct from inferred intent, and computer control stays disabled. Turning a
learned sequence into an executable workflow still requires a named workflow,
a current-state dry run, and explicit approval.

The List login app supervises the periodic worker under its own macOS privacy
identity. It is single-instance, runs at most one video at a time, and never
falls through to a cloud AI provider. `videos install` remains available for
machines where a standalone Python LaunchAgent has been explicitly granted
removable-volume access; the native List supervisor is preferred. If the
external drive is absent, processing pauses without consuming a retry, while
the catalog and graph remain visible until the PRO-G40 is reconnected. A local
Ollama outage before analysis begins likewise pauses rather than spending a
content-analysis attempt; the worker resumes after the private model service
is ready.

### Live daily scribe

List keeps the Days summary current from an append-only local evidence ledger.
The signed collector records app/window transitions, input-idle state,
sleep/wake, mounted drives, and file changes; optional shell hooks add terminal
task runtime and Git working-directory context. Missing collector coverage is
shown as **unknown**, never silently converted into idle time.

```bash
python3 file_memory.py bar                    # builds, installs, and launches the collector
python3 file_memory.py activity status        # health, permissions, coverage, unknown time
python3 file_memory.py activity install-shell # zsh task/project evidence
python3 file_memory.py activity pause         # pause without deleting history
python3 file_memory.py activity resume
python3 file_memory.py scribe install --interval 180
python3 file_memory.py day-summary --json
```

The scribe refreshes `~/.file_memory/live/YYYY-MM-DD.json` without an AI call;
the native Days view also refreshes the selected current day every two minutes.
Settings → Activity & Privacy controls basic/balanced/deep collection,
redacted/full/off command storage, transition screenshots, pause/resume, and
the macOS permission pane. The default command policy stores the executable
name plus a short hash—not full command text. Transition screenshots are off
by default. `track --install` remains a Python fallback for older deployments.

## Quick open your search UI (one click / one command)

There is a simple GUI launcher with a top header and a **"Search Everything"** button:

```bash
python3 file_memory.py ui
```

- Click **Search Everything** in the header to scan all indexed files.
- Type text and click **Search** to filter.
- Double-click any row to open that file in Finder.

If you want it clickable from Finder/Dock (generated, path baked in):

```bash
python3 file_memory.py launcher ui --dest ~/Desktop
```

Drag `FileMemory-Search.command` to your Dock or keep it on Desktop for one-click launch.

## Notes

- Indexing writes visibility metadata in the central database.
- `remember` saves `"why this matters"` in the central DB and metadata sidecar.
- `organize` and `watch --ai` are optional AI-driven flows; without `--ai` flags the core tool remains local.
