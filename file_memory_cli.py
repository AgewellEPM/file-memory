#!/usr/bin/env python3
"""file_memory CLI edge — the compatibility facade over the split modules.

``file_memory_cli`` was split without behavior change into:

- ``file_memory_cli_commands``  — cmd_organize, cmd_search, cmd_ask, cmd_ui,
                                  cmd_mcp, cmd_autopilot,
                                  cmd_terminal_observation (+ the stdin
                                  reader and _active_base_dir)
- ``file_memory_cli_parser``    — build_parser, run_repl, _print_repl_help

The remaining command groups already live in leaf modules that import only
from the library layer (never from this module):

- ``file_memory_cli_catalog``   — index, remember, capture, watch
- ``file_memory_cli_graph``     — stats, graph, facets, explain, relate,
                                  relations, status
- ``file_memory_cli_activity``  — activity, days, info
- ``file_memory_cli_view``      — view, tag, path-changed (+ _rows_to_dicts)

Only ``main`` is defined here -- never add library logic to this file.  The
re-export block below keeps every historical ``from file_memory_cli import X``
working, including the private helpers the test-suite reaches.
"""

from __future__ import annotations

import sys

from file_memory_agent import cmd_agent, cmd_bar, cmd_launcher
from file_memory_chat import cmd_chat
from file_memory_notes import cmd_notes
from file_memory_config import FILE_MEMORY_VERSION
from file_memory_doctor import cmd_doctor
from file_memory_journal import cmd_day_summary, cmd_journal, cmd_scribe
from file_memory_git import cmd_git_history
from file_memory_project_cli import (
    cmd_project_history,
    cmd_project_tree,
    cmd_projects,
    cmd_recovery,
    cmd_tasks,
)
from file_memory_providers import PROVIDER_ORDER, cmd_models
from file_memory_research import cmd_research
from file_memory_tracker import cmd_hours, cmd_track
from file_memory_vm_usage import cmd_vm_usage
from file_memory_video import cmd_videos
from file_memory_ai import _sanitize_category, format_tags, infer_file_metadata
from file_memory_config import (
    DEFAULT_ORGANIZE_DEST,
    FILE_MEMORY_BASE_DIR_ENV,
    SearchFilters,
    _configure_base_dir_if_missing,
    _resolve_base_dir,
    pick_base_dir_interactively,
    parse_datetime,
    parse_datetime_end,
    set_base_dir,
    normalize_path,
)
from file_memory_ops import (
    _resolve_organize_roots,
    _safe_destination_path,
    _walk_sort_paths,
)
from file_memory_search import (
    _gemini_ask_summary,
    _ollama_summarize,
    ask_entries,
    display_rows,
)
from file_memory_storage import (
    ensure_db,
    migrate_file_path,
    remember_file,
    search_entries,
    search_files,
)

# Command-group leaf modules (leaves import only from the library layer,
# never from this module — so importing them here is import-cycle-safe).
from file_memory_cli_catalog import (
    cmd_capture,
    cmd_index,
    cmd_recontext,
    cmd_remember,
    cmd_watch,
    _watch_capture_one,
)
from file_memory_cli_graph import (
    cmd_explain,
    cmd_facets,
    cmd_graph,
    cmd_relate,
    cmd_relations,
    cmd_show_db,
    cmd_stats,
)
from file_memory_cli_activity import cmd_activity, cmd_days, cmd_info
from file_memory_cli_view import (
    cmd_path_changed,
    cmd_tag,
    cmd_view,
    _rows_to_dicts,
    _view_relations,
)
from file_memory_cli_commands import (
    cmd_organize,
    cmd_search,
    cmd_ask,
    cmd_ui,
    cmd_mcp,
    cmd_autopilot,
    cmd_terminal_observation,
    _read_terminal_publication,
    _active_base_dir,
)
from file_memory_cli_parser import (
    build_parser,
    run_repl,
    _print_repl_help,
)


def main() -> None:
    parser = build_parser(include_repl=True)
    args = parser.parse_args()

    if not args.command:
        args.command = "repl"
        args.func = run_repl

    if args.command not in {"autopilot", "terminal-observation", "reset-isolated-tester", "isolated-tester-status"}:
        _configure_base_dir_if_missing(
            getattr(args, "base_dir", None),
            prompt_if_tty=(args.command == "repl" and sys.stdin.isatty()),
        )
    try:
        args.func(args)
    except (ValueError, FileNotFoundError) as err:
        # Library errors become clean CLI exits only here, at the edge.
        raise SystemExit(str(err))


if __name__ == "__main__":
    main()
