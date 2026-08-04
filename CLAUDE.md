# file_memory — project rules

## Layout
- Library modules: `file_memory_config.py`, `file_memory_storage.py`,
  `file_memory_search.py`, `file_memory_ai.py`, `file_memory_ops.py`.
- Edges: `file_memory_cli.py` (CLI/REPL), `file_memory_mcp.py` (MCP stdio
  server), `file_memory_ui.py` (Tkinter). `file_memory.py` is a compat shim —
  never add logic there.
- `file_memory_storage.py` is ~1,300 lines (RED zone): split it before adding
  features (graph layer vs. entries/files CRUD is the natural seam).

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
