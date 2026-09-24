# file_memory — project rules

## Layout
- Library modules: `file_memory_config.py`, `file_memory_storage.py`,
  `file_memory_search.py`, `file_memory_ai.py`, `file_memory_ops.py`.
- Edges: `file_memory_cli.py` (CLI/REPL), `file_memory_mcp.py` (MCP stdio
  server), `file_memory_ui.py` (Tkinter). `file_memory.py` is a compat shim —
  never add logic there.
- Five former RED-zone modules are now split into leaf modules behind a
  facade of the original name (mechanical, no behavior change). Add new code
  to the right leaf, never back into a facade; `tests/test_python_module_sizes.py`
  pins the layout, the ≤1,000-line budget, and the re-export identity map.
  - `file_memory_storage.py` → `_schema` (DDL, `ensure_db`, `open_readonly_db`),
    `_graph` (nodes + typed relations), facade (entries/files CRUD + search).
    The graph leaf never commits; `remember_file`/`migrate_file_path` own the
    transaction.
  - `file_memory_cli.py` → `_commands` (organize/search/ask/ui/mcp/autopilot/
    terminal-observation), `_parser` (`build_parser` + REPL), facade (`main`
    only, ≤250 lines).
  - `file_memory_journal.py` → `_compose` (paths, collectors, composers),
    `_summary` (`build_day_summary` + AI narrative), facade (writers + CLI).
  - `file_memory_ai_history.py` → `_sources` (constants, normalization,
    adapters), `_reconstruct` (point-in-time restore), facade (schema,
    ingest/scan, queries, CLI).
  - `file_memory_activity.py` → `_events` (constants, settings, evidence
    writes), `_rollup` (reducers), facade (shell/launchd integration edge).

## Hard invariants (pinned by tests — do not break)
- Library modules never `raise SystemExit`; they raise
  ValueError/FileNotFoundError and the CLI edge converts.
- `file_memory_mcp.py` never writes non-JSON to stdout (protocol stream).
  Diagnostics go to stderr. MCP framing is newline-delimited JSON.
- Every `until` bound routes through `parse_datetime_end` (bare date =
  through end of that day).
- `remember_file` is atomic: entry + graph writes commit together.
- After any file move (`organize`), memory must follow via
  `migrate_file_path`.
- The watch loop never dies from a per-file failure (`_watch_capture_one`).

## Testing
- `python3 -m unittest discover -s tests` must be green before "done".
- Tests always use a temp base dir (`set_base_dir` in setUp) — never touch
  `~/.file_memory`.
- Multi-site fixes get per-site assertions naming each file/site.

## Privacy
- `--ai` sends file content (including full images) to Google Gemini. AI
  capture must remain opt-in; never make it a default.

## Runtime
- Target interpreter: `/usr/bin/python3` (macOS CLT, 3.9) — no third-party
  deps, no 3.10+ syntax.
- Metadata root: `~/.file_memory` or `FILE_MEMORY_BASE_DIR` / `--base-dir`.
