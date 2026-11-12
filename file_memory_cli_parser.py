#!/usr/bin/env python3
"""The argument parser and the interactive REPL.

Split from the former ``file_memory_cli`` monolith without behavior change.
``build_parser`` and ``run_repl`` reference each other (the REPL re-parses
lines through the parser, and ``repl`` is itself a subcommand), so they stay
together in one module.

Every handler this module wires lives in a leaf that never imports back:
``file_memory_cli_commands`` owns the handlers that used to sit beside
``build_parser``; the other command groups live in
``file_memory_cli_catalog`` / ``_graph`` / ``_activity`` / ``_view``.
"""

from __future__ import annotations

import argparse
import os
import shlex
import sys

from file_memory_agent import cmd_agent, cmd_bar, cmd_launcher
from file_memory_chat import cmd_chat
from file_memory_notes import cmd_notes
from file_memory_config import FILE_MEMORY_VERSION
from file_memory_doctor import cmd_doctor
from file_memory_isolated_reset import cmd_reset_isolated_tester
from file_memory_isolated_status import cmd_isolated_tester_status
from file_memory_journal import cmd_day_summary, cmd_journal, cmd_scribe
from file_memory_peel import cmd_peel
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
from file_memory_config import (
    _configure_base_dir_if_missing,
    _resolve_base_dir,
    pick_base_dir_interactively,
    set_base_dir,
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
)


def _print_repl_help() -> None:
    print(
        """
File Memory REPL

Commands:
  base [path]          Show current base directory or set it for this REPL session.
  set-base [path]       Set metadata storage directory and switch database location.
  remember <path> ...   Same as `remember` command.
  capture <path>        Same as `capture` command.
  relate --from <path|id> --to <path|id> --relation <type>   Create graph relation.
  relations <path|id>  Show claim-level relations for an entry.
  search [query]        Same as `search` command.
  ask <query>           Same as `ask` command.
  view <path|id>        Same as `view` command.
  status [--verbose]    Same as `status` command.
  watch ...             Same as `watch` command.
  organize ...          Same as `organize` command.
  ui                    Open the GUI.
  help / ?              Show this help.
  exit / quit           Leave REPL.
        """.strip()
    )


def run_repl(args: argparse.Namespace) -> None:
    _configure_base_dir_if_missing(
        args.base_dir,
        prompt_if_tty=sys.stdin.isatty(),
    )
    parser = build_parser(include_repl=False)

    print("Entering file_memory REPL. Type help or ? for command list.")
    print(f"Metadata base: {_resolve_base_dir()}")
    print("Tip: use `base` to see and change save location.")
    while True:
        try:
            raw = input("file_memory> ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\nbye")
            break

        if not raw:
            continue

        lower = raw.lower()
        if lower in {"exit", "quit", "q"}:
            print("bye")
            break
        if lower in {"help", "?"}:
            _print_repl_help()
            continue

        try:
            tokens = shlex.split(raw)
        except ValueError as err:
            print(f"Cannot parse command: {err}")
            continue
        if not tokens:
            continue

        if tokens[0] in {"base", "set-base"}:
            path = tokens[1] if len(tokens) > 1 else ""
            if not path:
                path = pick_base_dir_interactively(str(_resolve_base_dir()))
            set_base_dir(path)
            print(f"Metadata base set to: {_resolve_base_dir()}")
            continue

        if tokens[0] == "clear":
            os.system("clear")
            continue

        try:
            command_args = parser.parse_args(tokens)
        except (SystemExit, argparse.ArgumentError):
            continue

        if not hasattr(command_args, "func"):
            _print_repl_help()
            continue

        if command_args.base_dir is not None:
            set_base_dir(command_args.base_dir)

        _configure_base_dir_if_missing(
            command_args.base_dir,
            prompt_if_tty=False,
        )

        if command_args.command in {"ui"}:
            cmd_ui(command_args)
            continue

        try:
            command_args.func(command_args)
        except (ValueError, FileNotFoundError) as err:
            print(f"Error: {err}")
        except SystemExit as err:
            # A command failing must not end the REPL session.
            if str(err) not in {"", "0", "None"}:
                print(f"Error: {err}")


def build_parser(include_repl: bool = True) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="file_memory — lightweight local file search + file-context memory",
        exit_on_error=False,
    )
    parser.add_argument(
        "--base-dir",
        default=None,
        help="Store catalog + sidecar metadata in this directory (default ~/.file_memory). Also supports FILE_MEMORY_BASE_DIR.",
    )
    parser.add_argument(
        "--version", action="version", version=f"file_memory {FILE_MEMORY_VERSION}"
    )
    subparsers = parser.add_subparsers(dest="command")
    from file_memory_applications import register_parser as register_applications_parser
    register_applications_parser(subparsers)
    from file_memory_application_ai import register_parser as register_application_ai_parser
    register_application_ai_parser(subparsers)

    p_autopilot = subparsers.add_parser(
        "autopilot", help="Read LIST, Kist, and Build Roulette activity without starting work.")
    autopilot_actions = p_autopilot.add_subparsers(dest="action", required=True)
    p_autopilot_status = autopilot_actions.add_parser("status", help="Read one exact project's status.")
    p_autopilot_status.add_argument("--project", required=True, help="Exact project directory to inspect.")
    p_autopilot_status.add_argument("--json", action="store_true", help="Emit a read-only status snapshot.")
    p_worker_status = autopilot_actions.add_parser("worker-status", help="Read the global worker independently of project storage.")
    p_worker_status.add_argument("--json", action="store_true", help="Emit a read-only worker snapshot.")
    p_autopilot.set_defaults(func=cmd_autopilot)

    p_terminal = subparsers.add_parser(
        "terminal-observation", help="Enroll terminal metadata or explicitly publish redacted activity to LIST.")
    terminal_actions = p_terminal.add_subparsers(dest="action", required=True)
    p_terminal_register = terminal_actions.add_parser("register", help="Enroll this CLI's verified direct parent process.")
    p_terminal_register.add_argument("--project", required=True, help="Exact project directory to bind.")
    p_terminal_register.add_argument("--provider", required=True, choices=["shell", "claude-code", "kist"])
    p_terminal_register.add_argument("--session-id", required=True, help="Provider session identifier; metadata only.")
    p_terminal_register.add_argument("--privacy", required=True, choices=["metadata", "redacted-output"],
                                     help="Output publication requires a separate redacted-output enrollment.")
    terminal_register_lifetime = p_terminal_register.add_mutually_exclusive_group()
    terminal_register_lifetime.add_argument("--ttl-seconds", type=int, default=900,
                                           help="Fixed enrollment lifetime, 1–3600 seconds (default 900).")
    terminal_register_lifetime.add_argument("--until-exit", action="store_true",
        help="Keep explicit redacted-output enrollment for this verified producer's lifetime; requires fresh heartbeats.")
    p_terminal_heartbeat = terminal_actions.add_parser("heartbeat", help="Refresh an enrollment from the same verified parent process.")
    p_terminal_heartbeat.add_argument("--enrollment-id", required=True)
    p_terminal_status = terminal_actions.add_parser("status", help="Read project terminal metadata; no running-task claim.")
    p_terminal_status.add_argument("--project", required=True)
    p_terminal_revoke = terminal_actions.add_parser("revoke", help="Revoke a terminal metadata enrollment.")
    p_terminal_revoke.add_argument("--enrollment-id", required=True)
    p_terminal_publish = terminal_actions.add_parser(
        "publish", help="Publish one complete redacted-output event from the enrolled parent; bounded JSON stdin only.")
    p_terminal_publish.add_argument("--enrollment-id", required=True)
    for terminal_command in (p_terminal_register, p_terminal_heartbeat, p_terminal_status, p_terminal_revoke,
                             p_terminal_publish):
        terminal_command.add_argument("--json", action="store_true", help="Emit the observation result as JSON.")
        terminal_command.set_defaults(func=cmd_terminal_observation)
    p_terminal_run = terminal_actions.add_parser(
        "run", help="Start an interactive terminal with a bounded, explicitly opted-in output capture session.",
        description="Run a command in a PTY and publish redacted child output to LIST. Child output may echo input; "
                    "the input stream itself is never recorded. Choose a fixed lifetime (default 900 seconds, "
                    "at most one hour) or explicitly --until-exit for this producer session. Revocation and "
                    "identity checks remain in force. Provider and session names are labels.")
    p_terminal_run.add_argument("--project", required=True, help="Exact project directory to bind.")
    p_terminal_run.add_argument("--provider", required=True, choices=["shell", "claude-code", "kist"])
    p_terminal_run.add_argument("--session-id", required=True, help="Caller-declared session label.")
    p_terminal_run.add_argument("--privacy", required=True, choices=["redacted-output"])
    terminal_run_lifetime = p_terminal_run.add_mutually_exclusive_group()
    terminal_run_lifetime.add_argument("--ttl-seconds", type=int, default=900,
                                       help="Fixed capture lifetime, 1–3600 seconds (default 900); never renewed automatically.")
    terminal_run_lifetime.add_argument("--until-exit", action="store_true",
        help="Observe this exact producer session until it exits, is revoked, or loses its verified identity.")
    p_terminal_run.add_argument("child_command", nargs=argparse.REMAINDER, metavar="-- COMMAND [ARG ...]")
    p_terminal_run.set_defaults(func=cmd_terminal_observation)

    p_index = subparsers.add_parser("index", help="Index directories and mark files with lightweight metadata")
    p_index.add_argument("--root", action="append", help="Directory to index (repeatable).")
    p_index.add_argument("--all", action="store_true", help="Index entire home directory. Use with caution.")
    p_index.add_argument("--hidden", action="store_true", help="Include dotfiles and hidden folders.")
    p_index.add_argument("--depth", type=int, default=None, help="Max recursion depth from each root.")
    p_index.add_argument("--dry-run", action="store_true", help="Scan but do not write catalog or central metadata sidecar.")
    p_index.set_defaults(func=cmd_index)

    p_rem = subparsers.add_parser("remember", help="Attach metadata to a file and store a memory note.")
    p_rem.add_argument("path", help="File path to remember.")
    p_rem.add_argument("--summary", default="", help="What the item is / short summary.")
    p_rem.add_argument("--why", default="", help="Why you saved this.")
    p_rem.add_argument("--linked-to", default="", help="Project/task/context this is linked to.")
    p_rem.add_argument("--origin", default="", help="Source/origin of the file.")
    p_rem.add_argument("--importance", type=int, default=3, choices=range(1, 6), help="Importance 1-5.")
    p_rem.add_argument("--tags", default="", help="Comma-separated tags.")
    p_rem.add_argument("--notes", default="", help="Longer notes.")
    p_rem.add_argument("--supersedes", default="", help="Entry ID or path that this memory supersedes.")
    p_rem.add_argument("--contradicts", default="", help="Entry ID or path that this memory contradicts.")
    p_rem.add_argument("--no-finder-tags", action="store_false", dest="finder_tags", help="Skip writing native Finder tags (Spotlight) on capture.")
    p_rem.set_defaults(func=cmd_remember)

    p_capture = subparsers.add_parser("capture", help="Interactive prompt to capture why/linkage metadata for a file.")
    p_capture.add_argument("path", help="File path to capture metadata for.")
    p_capture.add_argument("--summary", default="", help="What the item is / short summary.")
    p_capture.add_argument("--why", default="", help="Why you saved this.")
    p_capture.add_argument("--linked-to", default="", help="Project/task/context this is linked to.")
    p_capture.add_argument("--origin", default="", help="Source/origin of the file.")
    p_capture.add_argument("--importance", type=int, default=3, choices=range(1, 6), help="Importance 1-5.")
    p_capture.add_argument("--tags", default="", help="Comma-separated tags.")
    p_capture.add_argument("--notes", default="", help="Longer notes.")
    p_capture.add_argument("--supersedes", default="", help="Entry ID or path that this memory supersedes.")
    p_capture.add_argument("--contradicts", default="", help="Entry ID or path that this memory contradicts.")
    p_capture.add_argument("--no-finder-tags", action="store_false", dest="finder_tags", help="Skip writing native Finder tags (Spotlight) on capture.")
    p_capture.set_defaults(func=cmd_capture)

    p_recontext = subparsers.add_parser(
        "recontext",
        help="Backfill 'what I was doing' context onto captured screenshots (rewrites why).",
    )
    p_recontext.add_argument("--limit", type=int, default=0, help="Max screenshots to update (0 = all).")
    p_recontext.add_argument("--force", action="store_true", help="Rewrite even non-generic why values.")
    p_recontext.set_defaults(func=cmd_recontext)

    from file_memory_ai_history import cmd_ai_history
    p_aih = subparsers.add_parser(
        "ai-history",
        help="AI build history (Time Machine + GitHub for AI edits): scan/projects/files/file/timeline.",
    )
    p_aih.add_argument("action",
                       choices=["scan", "projects", "files", "file", "timeline", "buckets", "restore"],
                       help="What to do.")
    p_aih.add_argument("target", nargs="?", default="",
                       help="Project (files/timeline/buckets) or file path (file/restore).")
    p_aih.add_argument("--at", default="",
                       help="restore: reconstruct the file as of this ISO instant (default latest).")
    p_aih.add_argument("--write", action="store_true",
                       help="restore: write reconstructed content to disk (backs up current first).")
    p_aih.add_argument("--force", action="store_true",
                       help="restore --write: allow overwriting even when the base snapshot may be truncated.")
    p_aih.add_argument("--json", action="store_true", help="Emit compact JSON (for the UI).")
    p_aih.add_argument("--limit", type=int, default=0, help="Max rows (0 = sensible default).")
    p_aih.add_argument("--rebuild", action="store_true", help="scan: wipe and re-ingest from scratch.")
    p_aih.add_argument("--hour", default="",
                       help="timeline: drill into one hour (YYYY-MM-DDTHH prefix).")
    p_aih.add_argument("--date", default="",
                       help="Filter projects/files/timeline/buckets to YYYY-MM-DD.")
    p_aih.add_argument("--granularity", choices=["hour", "day"], default="hour",
                       help="buckets: bin by hour (default) or day.")
    p_aih.set_defaults(func=cmd_ai_history)

    p_relate = subparsers.add_parser("relate", help="Create a typed relation between two existing entries.")
    p_relate.add_argument("--from", dest="source", required=True, help="Source entry ID or file path.")
    p_relate.add_argument("--to", dest="target", required=True, help="Target entry ID or file path.")
    p_relate.add_argument(
        "--relation",
        default="supports",
        choices=sorted(["supports", "refines", "depends_on", "supersedes", "about", "related_to", "relates_to", "evidence_for", "contradicts"]),
        help="Relation type.",
    )
    p_relate.add_argument("--confidence", type=float, default=3.0, help="Relation confidence (1-5).")
    p_relate.add_argument("--evidence", default="", help="Optional evidence notes.")
    p_relate.set_defaults(func=cmd_relate)

    p_relations = subparsers.add_parser("relations", help="Show relations around an entry.")
    p_relations.add_argument("target", help="Entry ID or file path.")
    p_relations.set_defaults(func=cmd_relations)

    p_search = subparsers.add_parser("search", help="Search indexed files and memory entries.")
    p_search.add_argument("query", nargs="?", default="", help="Free text query.")
    p_search.add_argument("--since", default=None, help="Filter from ISO date/time (YYYY-MM-DD or ISO8601).")
    p_search.add_argument("--until", default=None, help="Filter until ISO date/time (YYYY-MM-DD or ISO8601).")
    p_search.add_argument("--min-importance", type=int, default=None, choices=range(1, 6))
    p_search.add_argument("--max-importance", type=int, default=None, choices=range(1, 6))
    p_search.add_argument("--limit", type=int, default=25)
    p_search.add_argument("--json", action="store_true", help="Machine-readable JSON output (for UIs).")
    p_search.set_defaults(func=cmd_search)

    p_ask = subparsers.add_parser("ask", help="Natural language query, e.g. 'what was i working on last week'")
    p_ask.add_argument("query")
    p_ask.add_argument("--ai", action="store_true", help="Summarize matches using Gemini when available; fallback to Ollama.")
    p_ask.add_argument("--ai-model", default=None, help="Optional Gemini model name (Gemini default: gemini-2.5-flash).")
    p_ask.add_argument("--limit", type=int, default=30)
    p_ask.add_argument("--json", action="store_true", help="Machine-readable JSON output (for UIs).")
    p_ask.set_defaults(func=cmd_ask)

    p_research = subparsers.add_parser(
        "research",
        help="Read-only, evidence-backed research across local projects and files.",
    )
    p_research.add_argument("query", help="Question or project to research.")
    p_research.add_argument("--path", default=None, help="Optional file path for a focused follow-up.")
    p_research.add_argument(
        "--date", default=None,
        help="Restrict project, file, and memory evidence to YYYY-MM-DD.",
    )
    p_research.add_argument("--limit", type=int, default=40)
    p_research.add_argument(
        "--scan-only", action="store_true",
        help="Return project grounding immediately without model synthesis.",
    )
    p_research.add_argument("--json", action="store_true", help="Machine-readable JSON output (for UIs).")
    p_research.set_defaults(func=cmd_research)

    p_view = subparsers.add_parser("view", help="View memory timeline for a file path or entry ID.")
    p_view.add_argument("path")
    p_view.add_argument("--json", action="store_true", help="Machine-readable output (for UIs).")
    p_view.set_defaults(func=cmd_view)

    p_show = subparsers.add_parser("status", help="Show database stats.")
    p_show.add_argument("--verbose", action="store_true")
    p_show.set_defaults(func=cmd_show_db)

    p_ui = subparsers.add_parser("ui", help="Open the simple GUI search app.")
    p_ui.set_defaults(func=cmd_ui)

    p_agent = subparsers.add_parser(
        "agent", help="Manage the always-on capture LaunchAgent (install/uninstall/status)."
    )
    p_agent.add_argument("action", choices=["install", "uninstall", "status"])
    p_agent.add_argument(
        "--path",
        action="append",
        help="Directory to watch (repeatable; default: ~/Desktop and ~/Downloads).",
    )
    p_agent.add_argument(
        "--ai",
        action="store_true",
        help="OPT-IN: auto-fill metadata with Gemini (sends file content to Google).",
    )
    p_agent.add_argument(
        "--ai-provider",
        choices=["auto"] + PROVIDER_ORDER,
        default="local",
        help="AI backend for the agent (default local: content never leaves the machine).",
    )
    p_agent.add_argument("--interval", type=float, default=15.0, help="Poll interval seconds.")
    p_agent.add_argument("--min-age", type=float, default=10.0, help="Min file age before capture.")
    p_agent.set_defaults(func=cmd_agent)

    p_doctor = subparsers.add_parser("doctor", help="Run health checks (paste output into bug reports).")
    p_doctor.set_defaults(func=cmd_doctor)

    p_reset = subparsers.add_parser(
        "reset-isolated-tester", help="Stop abandoned IsolatedTester connections; preserve active clients and the workspace.")
    p_reset.add_argument("--dry-run", action="store_true", help="Inspect eligible processes without stopping anything.")
    p_reset.add_argument("--json", action="store_true", help="Return the cleanup result as JSON.")
    p_reset.add_argument("--automatic", action="store_true", help="Reset only if fresh abandoned-memory measurements reach the 1 GiB limit.")
    p_reset.set_defaults(func=cmd_reset_isolated_tester)
    p_tester_status = subparsers.add_parser("isolated-tester-status", help="Measure abandoned and active tester memory locally.")
    p_tester_status.add_argument("--json", action="store_true")
    p_tester_status.set_defaults(func=cmd_isolated_tester_status)

    p_journal = subparsers.add_parser(
        "journal", help="Write today's auto-journal from captures into the memory graph."
    )
    p_journal.add_argument("--date", default=None, help="Day to journal (YYYY-MM-DD, default today).")
    p_journal.add_argument("--no-ai", action="store_true", help="Skip the local-AI narrative paragraphs.")
    p_journal.add_argument("--install-daily", action="store_true", help="Arm a daily LaunchAgent that writes the journal.")
    p_journal.add_argument("--uninstall-daily", action="store_true", help="Remove the daily journal LaunchAgent.")
    p_journal.add_argument("--at-hour", type=int, default=21, help="Daily run hour (default 21).")
    p_journal.add_argument("--at-minute", type=int, default=30, help="Daily run minute (default 30).")
    p_journal.add_argument("--add-repo", default=None, help="Register a git repo whose commits feed the Day Capsule.")
    p_journal.add_argument("--remove-repo", default=None, help="Unregister a git repo.")
    p_journal.add_argument("--list-repos", action="store_true", help="List registered git repos.")
    p_journal.set_defaults(func=cmd_journal)

    p_day_summary = subparsers.add_parser(
        "day-summary", help="Build the live structured summary for a day."
    )
    p_day_summary.add_argument("--date", default=None, help="Day (YYYY-MM-DD, default today).")
    p_day_summary.add_argument("--json", action="store_true", help="Machine-readable UI payload.")
    p_day_summary.add_argument("--write", action="store_true", help="Persist the live draft cache.")
    p_day_summary.add_argument(
        "--ai", action="store_true",
        help="Refresh the model-authored day narrative first "
             "(honors `models use <provider> <model>`).")
    p_day_summary.set_defaults(func=cmd_day_summary)

    p_peel = subparsers.add_parser(
        "peel", help="Peel journal bridge: push what LIST saw you do to your perslis.com account (read-only on LIST's stores)."
    )
    peel_actions = p_peel.add_subparsers(dest="action", required=True)
    p_peel_connect = peel_actions.add_parser("connect", help="Store the device token from perslis.com/peel/account and verify it.")
    p_peel_connect.add_argument("token", help="peel_dt_… token shown once on the account page")
    p_peel_connect.add_argument("--base-url", default=None, help="Peel site (default https://www.perslis.com).")
    p_peel_sync = peel_actions.add_parser("sync", help="Derive closed 15-minute observations since the cursor and push them.")
    p_peel_sync.add_argument("--since", default=None, help="Re-derive from this ISO time instead of the saved cursor.")
    p_peel_sync.add_argument("--dry-run", action="store_true", help="Print what would be pushed as JSON; push nothing.")
    p_peel_sync.add_argument("--verbose", action="store_true", help="Print server-side rejections.")
    peel_actions.add_parser("status", help="Token present, last sync, cursor.")
    peel_actions.add_parser("disconnect", help="Forget the device token on this Mac (revoke it on the account page too).")
    p_peel_agent = peel_actions.add_parser("agent", help="Install / uninstall / inspect the every-15-minutes launchd sync.")
    p_peel_agent.add_argument("agent_action", choices=["install", "uninstall", "status"])
    p_peel_agent.add_argument("--interval", type=int, default=900, help="Seconds between syncs (min 300).")
    p_peel.set_defaults(func=cmd_peel)

    p_scribe = subparsers.add_parser(
        "scribe", help="Manage the always-on local daily-summary scribe."
    )
    p_scribe.add_argument("action", choices=["install", "uninstall", "status"])
    p_scribe.add_argument("--interval", type=int, default=300,
                          help="Refresh interval in seconds (minimum 60; default 300).")
    p_scribe.set_defaults(func=cmd_scribe)

    p_chat = subparsers.add_parser(
        "chat", help="Talk to your local memory companion (remembers the conversation)."
    )
    p_chat.add_argument("message", nargs="*", help="One-shot message; omit for interactive chat.")
    p_chat.add_argument("--date", default="",
                        help="Ground the answer in one selected calendar day (YYYY-MM-DD).")
    p_chat.add_argument("--json", action="store_true", help="Machine-readable one-shot output (for UIs).")
    p_chat.set_defaults(func=cmd_chat)

    p_notes = subparsers.add_parser(
        "notes", help="First-class notes with local semantic search (for UIs)."
    )
    p_notes.add_argument(
        "action",
        choices=["create", "list", "get", "update", "delete", "related", "search", "reembed"],
    )
    p_notes.add_argument("--id", default=None, help="Note id (get/update/delete/related).")
    p_notes.add_argument("--title", default=None, help="Note title (create/update).")
    p_notes.add_argument("--body", default=None, help="Note body (create/update).")
    p_notes.add_argument("--tags", default=None, help="Comma-separated tags (create/update).")
    p_notes.add_argument("--query", default=None, help="Free-text query (search).")
    p_notes.add_argument("--limit", type=int, default=None, help="Max results.")
    p_notes.add_argument("--date", default=None,
                         help="List/search notes created or updated on YYYY-MM-DD.")
    # --pinned is tri-state: absent = leave unchanged (update) / not pinned (create).
    p_notes.add_argument("--pinned", type=int, choices=[0, 1], default=None,
                         help="Set pinned (create/update).")
    # For list/search: include archived. For update: set archived via --archived-set.
    p_notes.add_argument("--archived", action="store_true",
                         help="Include archived notes in list/search.")
    p_notes.add_argument("--archived-set", dest="archived_set", type=int, choices=[0, 1],
                         default=None, help="Set archived on a note (update).")
    p_notes.set_defaults(func=cmd_notes)

    p_videos = subparsers.add_parser(
        "videos", help="Browse and locally transcribe finalized TinkyStream five-minute archives."
    )
    p_videos.add_argument(
        "action", nargs="?", default="list",
        choices=[
            "list", "show", "scan", "process", "run", "profile", "workflows",
            "repair",
            "install", "uninstall", "status",
        ],
    )
    p_videos.add_argument("--id", default=None, help="Exact archive id for show/process.")
    p_videos.add_argument("--date", default=None, help="List one local calendar day (YYYY-MM-DD).")
    p_videos.add_argument(
        "--archive-root", default=None,
        help="TinkyStream archive root (default: external PRO-G40 archive).",
    )
    p_videos.add_argument("--limit", type=int, default=None,
                          help="Maximum rows or archives to process.")
    p_videos.add_argument("--interval", type=int, default=60,
                          help="LaunchAgent scan interval in seconds (minimum 60).")
    p_videos.add_argument("--model", default=None,
                          help="Explicit installed local Ollama vision model.")
    p_videos.add_argument(
        "--supervisor", choices=["manual", "app_timer", "launch_agent"],
        default="manual", help=argparse.SUPPRESS,
    )
    p_videos.add_argument("--json", action="store_true", help="Machine-readable output for List.app.")
    p_videos.set_defaults(func=cmd_videos)

    p_info = subparsers.add_parser("info", help="Machine-readable install info (for UIs).")
    p_info.set_defaults(func=cmd_info)

    p_days = subparsers.add_parser("days", help="Per-day capture counts (for the Logs calendar).")
    p_days.set_defaults(func=cmd_days)

    p_vm_usage = subparsers.add_parser(
        "vm-usage", help="Read-only Perslis VM sessions for one calendar day."
    )
    p_vm_usage.add_argument("--date", default=None, help="Day (YYYY-MM-DD, default today).")
    p_vm_usage.add_argument("--json", action="store_true")
    p_vm_usage.set_defaults(func=cmd_vm_usage)

    p_git_history = subparsers.add_parser(
        "git-history", help="Complete commit and file history for one project."
    )
    p_git_history.add_argument("--project", required=True, help="Project Git worktree path.")
    p_git_history.add_argument("--file", default=None,
                               help="Optional project-relative or absolute file path.")
    p_git_history.add_argument("--date", default=None, help="Optional day (YYYY-MM-DD).")
    p_git_history.add_argument("--limit", type=int, default=200)
    p_git_history.add_argument("--json", action="store_true")
    p_git_history.set_defaults(func=cmd_git_history)

    p_projects = subparsers.add_parser(
        "projects", help="Project workspaces active on the selected calendar day."
    )
    p_projects.add_argument("--date", default=None, help="Optional day (YYYY-MM-DD).")
    p_projects.add_argument("--limit", type=int, default=128)
    p_projects.add_argument("--json", action="store_true")
    p_projects.set_defaults(func=cmd_projects)

    p_project_history = subparsers.add_parser(
        "project-history", help="Unified Git, file, task, AI, and recovery history."
    )
    p_project_history.add_argument("--project", required=True)
    p_project_history.add_argument("--date", default=None, help="Optional day (YYYY-MM-DD).")
    p_project_history.add_argument("--limit", type=int, default=300)
    p_project_history.add_argument("--json", action="store_true")
    p_project_history.set_defaults(func=cmd_project_history)

    p_project_tree = subparsers.add_parser(
        "project-tree", help="Safe, content-free project structure for LIST Captain."
    )
    p_project_tree.add_argument("--project", required=True)
    p_project_tree.add_argument("--relative", default="")
    p_project_tree.add_argument("--limit", type=int, default=120)
    p_project_tree.add_argument("--status-limit", type=int, default=120)
    p_project_tree.add_argument("--captain", action="store_true")
    p_project_tree.add_argument("--json", action="store_true")
    p_project_tree.set_defaults(func=cmd_project_tree)

    p_tasks = subparsers.add_parser(
        "tasks", help="Project-scoped Kanban board with immutable history."
    )
    p_tasks.add_argument("action", choices=["list", "create", "update", "move", "archive", "events"])
    p_tasks.add_argument("--project", required=True)
    p_tasks.add_argument("--task", default=None)
    p_tasks.add_argument("--title", default=None)
    p_tasks.add_argument("--description", default=None)
    p_tasks.add_argument("--lane", default=None)
    p_tasks.add_argument("--position", type=int, default=None)
    p_tasks.add_argument("--labels", default=None)
    p_tasks.add_argument("--due", default=None)
    p_tasks.add_argument("--date", default=None)
    p_tasks.add_argument("--include-archived", action="store_true")
    p_tasks.add_argument("--limit", type=int, default=500)
    p_tasks.add_argument("--json", action="store_true")
    p_tasks.set_defaults(func=cmd_tasks)

    p_recovery = subparsers.add_parser(
        "recovery", help="Private non-destructive project recovery checkpoints."
    )
    p_recovery.add_argument(
        "action", choices=["projects", "register", "list", "create", "files", "diff",
                           "verify", "materialize", "automatic", "install", "uninstall", "status"]
    )
    p_recovery.add_argument("--project", default=None)
    p_recovery.add_argument("--checkpoint", default=None)
    p_recovery.add_argument("--against", default=None)
    p_recovery.add_argument("--destination", default=None)
    p_recovery.add_argument("--reason", default=None)
    p_recovery.add_argument("--limit", type=int, default=100)
    p_recovery.add_argument("--interval", type=int, default=300)
    p_recovery.add_argument(
        "--supervisor", choices=["manual", "app_timer", "launch_agent"],
        default="manual", help=argparse.SUPPRESS,
    )
    p_recovery.add_argument("--no-patch", action="store_true")
    p_recovery.add_argument("--json", action="store_true")
    p_recovery.set_defaults(func=cmd_recovery)

    p_models = subparsers.add_parser(
        "models", help="See, pick, and test AI providers (Claude/OpenAI subscriptions, Grok, DeepSeek, Qwen, any endpoint)."
    )
    p_models.add_argument("action", nargs="?", choices=["status", "use", "test"], default="status")
    p_models.add_argument("provider", nargs="?", default=None)
    p_models.add_argument("model", nargs="?", default=None)
    p_models.add_argument("--json", action="store_true", help="Machine-readable status (for UIs).")
    p_models.set_defaults(func=cmd_models)

    p_tag = subparsers.add_parser("tag", help="Replace tags on the latest entry for a path.")
    p_tag.add_argument("path")
    p_tag.add_argument("--tags", default="", help="Comma-separated tags (empty clears).")
    p_tag.add_argument("--no-finder-tags", action="store_false", dest="finder_tags")
    p_tag.set_defaults(func=cmd_tag)

    p_path_changed = subparsers.add_parser(
        "path-changed", help="Reconcile metadata after a List file move or copy."
    )
    p_path_changed.add_argument("action", choices=["moved", "copied"])
    p_path_changed.add_argument("source")
    p_path_changed.add_argument("destination")
    p_path_changed.add_argument("--json", action="store_true")
    p_path_changed.set_defaults(func=cmd_path_changed)

    p_stats = subparsers.add_parser("stats", help="Memory-system dashboard numbers.")
    p_stats.add_argument("--json", action="store_true")
    p_stats.set_defaults(func=cmd_stats)

    p_graph = subparsers.add_parser("graph", help="Memory graph nodes+edges (for the visual canvas).")
    p_graph.add_argument("--json", action="store_true")
    p_graph.set_defaults(func=cmd_graph)

    p_facets = subparsers.add_parser(
        "facets", help="Browse semantic topics or explicitly tagged people."
    )
    p_facets.add_argument("kind", choices=["topics", "people"], nargs="?", default="topics")
    p_facets.add_argument("--limit", type=int, default=80)
    p_facets.add_argument("--date", default=None,
                          help="Filter facets to evidence observed on YYYY-MM-DD.")
    p_facets.add_argument("--json", action="store_true")
    p_facets.set_defaults(func=cmd_facets)

    p_explain = subparsers.add_parser(
        "explain", help="Explain why a file is here using local evidence."
    )
    p_explain.add_argument("path")
    p_explain.add_argument("--json", action="store_true")
    p_explain.set_defaults(func=cmd_explain)

    p_track = subparsers.add_parser(
        "track", help="Silent activity tracker (apps, documents, hours — all local)."
    )
    p_track.add_argument("--install", action="store_true", help="Arm the always-on tracker LaunchAgent.")
    p_track.add_argument("--uninstall", action="store_true", help="Disarm and remove the tracker.")
    p_track.set_defaults(func=cmd_track)

    p_activity = subparsers.add_parser(
        "activity", help="Evidence collector status, privacy, shell integration, and ingestion."
    )
    p_activity.add_argument(
        "action", choices=["status", "install", "uninstall", "pause", "resume",
                          "session-start", "session-end", "settings", "ingest", "prune",
                          "install-shell", "uninstall-shell", "command-start", "command-end",
                          "terminal-scan", "terminal-install", "terminal-uninstall"]
    )
    p_activity.add_argument("--json", action="store_true")
    p_activity.add_argument("--privacy-mode", choices=["basic", "balanced", "deep"])
    p_activity.add_argument("--command-capture", choices=["off", "redacted", "full"])
    p_activity.add_argument("--conversation-capture",
                            choices=["off", "counts", "redacted", "summarized", "full"])
    p_activity.add_argument("--screen-capture", choices=["off", "manual", "transitions"])
    p_activity.add_argument("--retention-days", type=int)
    p_activity.add_argument("--days", type=int, default=None,
                            help="terminal-scan: how many days back to backfill (default 1).")
    p_activity.add_argument("--no-summarize", action="store_true",
                            help="terminal-scan: skip the local-model summary pass.")
    p_activity.add_argument("--at", default=None, help="ISO time for a work-session boundary.")
    p_activity.add_argument("--id", default="")
    p_activity.add_argument("--cwd", default="")
    p_activity.add_argument("--command", dest="command_text", default="")
    p_activity.add_argument("--status", type=int)
    p_activity.add_argument("--pid", type=int)
    p_activity.add_argument("--tty", default="")
    p_activity.set_defaults(func=cmd_activity)

    p_hours = subparsers.add_parser("hours", help="Tracked time rollups: per project, app, file.")
    p_hours.add_argument("--date", default=None, help="Day (YYYY-MM-DD, default today).")
    p_hours.add_argument("--json", action="store_true")
    p_hours.set_defaults(func=cmd_hours)

    p_bar = subparsers.add_parser(
        "bar", help="Build (if needed) and launch the List menu bar app."
    )
    p_bar.add_argument("--rebuild", action="store_true", help="Force a rebuild.")
    p_bar.set_defaults(func=cmd_bar)

    p_launcher = subparsers.add_parser(
        "launcher", help="Generate double-click .command launchers with this checkout's path baked in."
    )
    p_launcher.add_argument(
        "kind", nargs="*",
        help="Which launchers to generate: mcp, repl, ui (default: all).",
    )
    p_launcher.add_argument("--dest", default="~/Desktop", help="Destination directory (default ~/Desktop).")
    p_launcher.set_defaults(func=cmd_launcher)

    p_mcp = subparsers.add_parser("mcp", help="Run File Memory as an MCP stdio server.")
    # README documents `file_memory.py mcp --base-dir <path>` (flag AFTER the
    # subcommand); argparse only honors that if the subparser defines it too.
    p_mcp.add_argument(
        "--base-dir",
        default=argparse.SUPPRESS,
        help="Store catalog + sidecar metadata in this directory.",
    )
    p_mcp.set_defaults(func=cmd_mcp)

    p_watch = subparsers.add_parser("watch", help="Watch file directories and capture new files as they appear.")
    p_watch.add_argument("--path", action="append", help="Directory to watch (repeatable).")
    p_watch.add_argument("--all", action="store_true", help="Watch entire home directory recursively. Use with caution.")
    p_watch.add_argument("--recursive", action="store_true", default=True, help="Scan watched directories recursively.")
    p_watch.add_argument("--no-recursive", action="store_false", dest="recursive", help="Disable recursive walk (top-level only).")
    p_watch.add_argument("--depth", type=int, default=None, help="Optional max recursion depth from each root.")
    p_watch.add_argument("--include-hidden", action="store_true", help="Include dotfiles and hidden directories.")
    p_watch.add_argument("--interval", type=float, default=8.0, help="Polling interval in seconds.")
    p_watch.add_argument(
        "--min-age",
        type=float,
        default=8.0,
        help="Minimum file age before prompting capture.",
    )
    p_watch.add_argument(
        "--include-existing",
        action="store_true",
        help="Include files already present at startup.",
    )
    p_watch.add_argument(
        "--auto-capture",
        action="store_true",
        help="Capture new files automatically without interactive prompts.",
    )
    p_watch.add_argument(
        "--ai",
        action="store_true",
        help="Use Gemini to auto-fill metadata when --auto-capture is enabled.",
    )
    p_watch.add_argument("--ai-model", default=None, help="Explicit model name (Gemini, or Ollama with --ai-provider local).")
    p_watch.add_argument(
        "--ai-provider",
        choices=["auto"] + PROVIDER_ORDER,
        default="auto",
        help="AI backend (see `models` for what's available); auto = saved default, else local first.",
    )
    p_watch.add_argument("--once", action="store_true", help="Run one poll cycle then exit.")
    p_watch.add_argument("--summary", default="", help="Default summary for --auto-capture.")
    p_watch.add_argument("--why", default="", help="Default 'why' for --auto-capture.")
    p_watch.add_argument("--linked-to", default="", help="Default linked_to for --auto-capture.")
    p_watch.add_argument("--origin", default="", help="Default origin for --auto-capture.")
    p_watch.add_argument("--importance", type=int, default=None, choices=range(1, 6), help="Default importance for --auto-capture.")
    p_watch.add_argument("--tags", default="", help="Default tags for --auto-capture.")
    p_watch.add_argument("--notes", default="", help="Default notes for --auto-capture.")
    p_watch.add_argument("--no-finder-tags", action="store_false", dest="finder_tags", help="Skip writing native Finder tags (Spotlight) on capture.")
    p_watch.set_defaults(func=cmd_watch)

    p_organize = subparsers.add_parser("organize", help="Auto-tag and sort files into category folders.")
    p_organize.add_argument("--path", action="append", help="Directory to organize (repeatable).")
    p_organize.add_argument("--all", action="store_true", help="Sort common default folders: Desktop, Documents, Downloads, Pictures, Movies, Music.")
    p_organize.add_argument("--recursive", action="store_true", default=True, help="Scan directories recursively.")
    p_organize.add_argument("--no-recursive", action="store_false", dest="recursive", help="Disable recursive scan.")
    p_organize.add_argument("--depth", type=int, default=None, help="Optional max recursion depth from each root.")
    p_organize.add_argument("--include-hidden", action="store_true", help="Include dotfiles and hidden directories.")
    p_organize.add_argument("--dry-run", action="store_true", help="Print planned moves only; do not move or write memory.")
    p_organize.add_argument("--target-root", default="", help="Destination root for sorted folders (defaults per source to <source>/Organized).")
    p_organize.add_argument("--no-ai", action="store_true", help="Use filename heuristics only and skip Gemini metadata inference.")
    p_organize.add_argument("--no-move", action="store_false", dest="move", help="Only propose folder names; do not move files.")
    p_organize.add_argument("--no-remember", action="store_false", dest="remember", help="Skip memory entry creation.")
    p_organize.add_argument("--ai-model", default=None, help="Explicit model name (Gemini, or Ollama with --ai-provider local).")
    p_organize.add_argument(
        "--ai-provider",
        choices=["auto"] + PROVIDER_ORDER,
        default="auto",
        help="AI backend (see `models` for what's available); auto = saved default, else local first.",
    )
    p_organize.add_argument("--summary", default="", help="Optional summary override.")
    p_organize.add_argument("--why", default="", help="Optional 'why' override.")
    p_organize.add_argument("--linked-to", default="", help="Optional linked_to override.")
    p_organize.add_argument("--origin", default="", help="Optional source/origin override.")
    p_organize.add_argument("--importance", type=int, choices=range(1, 6), default=None, help="Optional importance override (1-5).")
    p_organize.add_argument("--tags", default="", help="Optional tag override (comma-separated).")
    p_organize.add_argument("--notes", default="", help="Optional notes.")
    p_organize.add_argument("--supersedes", default="", help="Apply same supersedes relation to each remembered item.")
    p_organize.add_argument("--contradicts", default="", help="Apply same contradicts relation to each remembered item.")
    p_organize.add_argument("--no-finder-tags", action="store_false", dest="finder_tags", help="Skip writing native Finder tags (Spotlight) on capture.")
    p_organize.add_argument("--plan", action="store_true", help="Print a JSON move plan (no AI, no writes) for approval flows.")
    p_organize.set_defaults(func=cmd_organize, move=True, remember=True)

    if include_repl:
        p_repl = subparsers.add_parser("repl", help="Start interactive REPL in this terminal.")
        p_repl.set_defaults(func=run_repl)

    return parser
