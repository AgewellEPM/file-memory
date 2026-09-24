#!/usr/bin/env python3
"""CLI command handlers that must not live next to ``build_parser``.

Split from the former ``file_memory_cli`` monolith without behavior change.
``file_memory_cli_parser`` imports these handlers to wire the subcommands, so
this module must never import ``file_memory_cli`` or
``file_memory_cli_parser`` -- it imports only from the library layer and from
the other command-group leaves.

Handlers here: ``cmd_organize``, ``cmd_search``, ``cmd_ask``, ``cmd_ui``,
``cmd_mcp``, ``cmd_autopilot``, ``cmd_terminal_observation``, plus the
``_read_terminal_publication`` stdin reader and the ``_active_base_dir``
helper ``cmd_ui`` calls.

``cmd_ui`` and ``cmd_mcp`` locate their sibling scripts through ``__file__``;
this module sits in the same directory as the old monolith, so those paths
are unchanged.
"""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys

from file_memory_ai import _sanitize_category, format_tags, infer_file_metadata
from file_memory_config import (
    DEFAULT_ORGANIZE_DEST,
    FILE_MEMORY_BASE_DIR_ENV,
    SearchFilters,
    normalize_path,
    parse_datetime,
    parse_datetime_end,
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
from file_memory_cli_view import _rows_to_dicts


def cmd_organize(args: argparse.Namespace) -> None:
    conn = ensure_db()
    roots = _resolve_organize_roots(args)
    if not roots:
        raise SystemExit("No valid organize paths configured.")

    destination_root = normalize_path(args.target_root) if args.target_root else None
    skip_names = {DEFAULT_ORGANIZE_DEST}
    if destination_root is not None:
        skip_names.add(destination_root.name)

    file_rows = _walk_sort_paths(
        roots,
        recursive=args.recursive,
        include_hidden=args.include_hidden,
        max_depth=args.depth,
        skip_names=skip_names,
    )

    if getattr(args, "plan", False):
        # Permission-mode contract: a fast, deterministic plan (heuristic
        # categories, no AI, no writes) that chat shows the user BEFORE
        # anything moves. Executing with --no-ai reproduces it exactly.
        import json as _json

        # NOTE: import only _fallback_category here. Adding _sanitize_category
        # to this function-local import would shadow the module-level import
        # for the WHOLE function scope, making the execute path below crash
        # with UnboundLocalError (regression pinned in test_cli_output).
        from file_memory_ai import _fallback_category

        moves = []
        categories: dict = {}
        for source_path, source_root in file_rows:
            if source_path.parent.name == DEFAULT_ORGANIZE_DEST:
                continue
            category = _sanitize_category(_fallback_category(source_path))
            base = destination_root or (source_root / DEFAULT_ORGANIZE_DEST)
            moves.append({
                "source": str(source_path),
                "target": str(base / category / source_path.name),
                "category": category,
            })
            categories[category] = categories.get(category, 0) + 1
        print(_json.dumps({
            "roots": roots,
            "total": len(moves),
            "categories": categories,
            "creates_folders": sorted(categories),
            "moves": moves[:400],
            "truncated": max(0, len(moves) - 400),
        }, ensure_ascii=False))
        return

    if not file_rows:
        print("No files found to organize.")
        return

    print("Organizing paths:")
    for root in roots:
        print(f"  - {root}")
    print(f"Files to process: {len(file_rows)} | dry_run: {'yes' if args.dry_run else 'no'}")
    if args.no_ai:
        print("Auto metadata: filename heuristics only")
    else:
        print("Auto metadata: Gemini vision + text analysis")

    planned = 0
    moved = 0
    remembered = 0

    for source_path, source_root in file_rows:
        if source_path.parent.name == DEFAULT_ORGANIZE_DEST:
            continue

        origin_hint = args.origin.strip() or str(source_path.parent)
        metadata = infer_file_metadata(
            source_path,
            origin_hint=origin_hint,
            model=args.ai_model,
            use_gemini=not args.no_ai,
            provider=getattr(args, "ai_provider", "auto"),
        )

        summary = args.summary.strip() or metadata.summary
        why = args.why.strip() or metadata.why
        linked_to = args.linked_to.strip() or metadata.linked_to
        origin = args.origin.strip() or metadata.origin
        importance = args.importance if args.importance is not None else metadata.importance
        tags = format_tags(args.tags) or metadata.tags
        notes = args.notes.strip() if args.notes else metadata.notes
        category = _sanitize_category(metadata.category)

        base = destination_root or (source_root / DEFAULT_ORGANIZE_DEST)
        target_dir = base / category
        target_dir.mkdir(parents=True, exist_ok=True)
        target_path = _safe_destination_path(target_dir / source_path.name)

        print(f"\n[{source_path.name}]")
        print(f"  category: {category}")
        print(f"  summary: {summary}")
        print(f"  why: {why}")
        print(f"  linked_to: {linked_to}")
        print(f"  origin: {origin}")
        print(f"  importance: {importance}")
        print(f"  tags: {tags}")
        print(f"  target: {target_path}")

        planned += 1
        final_path = source_path
        if args.dry_run:
            print("  [dry-run] no changes")
            continue

        try:
            if args.move:
                final_path = target_path
                if source_path != target_path:
                    shutil.move(str(source_path), str(target_path))
                    try:
                        migrate_file_path(conn, source_path, target_path)
                    except Exception as exc:
                        print(f"  memory migration failed: {exc}", file=sys.stderr)
                moved += 1
        except (OSError, shutil.Error) as exc:
            print(f"  move failed: {exc}")
            continue

        if args.remember:
            try:
                remember_file(
                    conn=conn,
                    path=final_path,
                    summary=summary,
                    why=why,
                    linked_to=linked_to,
                    origin=origin,
                    importance=importance,
                    tags=tags,
                    notes=notes,
                    supersedes=args.supersedes,
                    contradicts=args.contradicts,
                    finder_tags=getattr(args, "finder_tags", True),
                )
                remembered += 1
            except Exception as exc:
                print(f"  failed to save memory entry: {exc}")

    print("\nOrganize complete:")
    print(f"  planned: {planned}")
    print(f"  moved: {moved if not args.dry_run else 0}")
    print(f"  remembered: {remembered if args.remember and not args.dry_run else 0}")


def cmd_search(args: argparse.Namespace) -> None:
    conn = ensure_db()
    start = parse_datetime(args.since)
    end = parse_datetime_end(args.until)

    filters = SearchFilters(
        query=args.query,
        start=start,
        end=end,
        min_importance=args.min_importance,
        max_importance=args.max_importance,
        limit=args.limit,
    )

    file_rows = search_files(conn, filters)
    entry_rows = search_entries(conn, filters)

    # remove file duplicates that already have an entry
    entry_paths = {r["file_path"] for r in entry_rows}
    file_rows = [r for r in file_rows if r["file_path"] not in entry_paths]

    if getattr(args, "json", False):
        import json as _json

        print(_json.dumps({
            "query": args.query,
            "entries": _rows_to_dicts(entry_rows[: filters.limit]),
            "files": _rows_to_dicts(file_rows[: max(filters.limit - len(entry_rows), 0)]),
        }, ensure_ascii=False, default=str))
        return

    display_rows("Files with metadata/history", entry_rows[: filters.limit], include_importance=True)
    display_rows("Indexed files (name/path only)", file_rows[: max(filters.limit - len(entry_rows), 0)])

    if not entry_rows and not file_rows:
        print("No matches found.")


def cmd_ask(args: argparse.Namespace) -> None:
    conn = ensure_db()
    q = args.query.strip()

    if getattr(args, "json", False):
        import json as _json

        entry_rows, filters, mode = ask_entries(conn, q, limit=args.limit)
        print(_json.dumps({
            "query": q,
            "mode": mode,
            "window": [
                filters.start.isoformat() if filters.start else None,
                filters.end.isoformat() if filters.end else None,
            ],
            "min_importance": filters.min_importance,
            "max_importance": filters.max_importance,
            "entries": _rows_to_dicts(entry_rows),
        }, ensure_ascii=False, default=str))
        return

    print(f"Query: {q}")
    entry_rows, filters, mode = ask_entries(conn, q, limit=args.limit)
    if filters.start and filters.end:
        print(f"Window: {filters.start.isoformat()} -> {filters.end.isoformat()}")
    if filters.min_importance is not None or filters.max_importance is not None:
        print(f"Importance filter: {filters.min_importance or 1}..{filters.max_importance or 5}")
    if mode == "filter-only" and entry_rows:
        print("(no text match; showing everything in the window/importance range)")

    if not entry_rows:
        print("No saved memory entries matched that question.")
        return

    if args.ai:
        ai_response = _gemini_ask_summary(q, entry_rows, model=args.ai_model)
        if ai_response is None:
            ai_response = _ollama_summarize(q, entry_rows, model=args.ai_model)
        if ai_response:
            print("\nAI summary:\n")
            print(ai_response)
            return
        print("\nAI summarization unavailable. Falling back to direct match list.")

    print(f"\nI think you were working on {len(entry_rows)} saved items:\n")
    for row in entry_rows:
        print(f"- {row['file_path']} ({row['saved_at']})")
        if row["summary"]:
            print(f"  summary: {row['summary']}")
        if row["why"]:
            print(f"  why: {row['why']}")
        if row["linked_to"]:
            print(f"  linked_to: {row['linked_to']}")
        if row["origin"]:
            print(f"  origin: {row['origin']}")
        print(f"  importance: {row['importance']}  tags: {row['tags'] or 'none'}")


def cmd_ui(args: argparse.Namespace) -> None:
    from pathlib import Path as _Path
    script = _Path(__file__).with_name("file_memory_ui.py")
    if not script.exists():
        raise SystemExit("GUI script missing: file_memory_ui.py")
    env = os.environ.copy()
    active_base = os.environ.get(FILE_MEMORY_BASE_DIR_ENV)
    if _active_base_dir() is not None:
        active_base = str(_active_base_dir())
    if active_base:
        env[FILE_MEMORY_BASE_DIR_ENV] = active_base
    subprocess.run([sys.executable, str(script)], check=False, env=env)


def cmd_mcp(args: argparse.Namespace) -> None:
    from pathlib import Path as _Path
    from file_memory_config import _OVERRIDE_BASE_DIR

    script = _Path(__file__).with_name("file_memory_mcp.py")
    if not script.exists():
        raise SystemExit("MCP server script missing: file_memory_mcp.py")
    env = os.environ.copy()
    active_base = os.environ.get(FILE_MEMORY_BASE_DIR_ENV)
    if _OVERRIDE_BASE_DIR is not None:
        active_base = str(_OVERRIDE_BASE_DIR)
    if args.base_dir is not None:
        active_base = args.base_dir

    cmd = [sys.executable, str(script)]
    if active_base:
        cmd.extend(["--base-dir", active_base])
        env[FILE_MEMORY_BASE_DIR_ENV] = active_base
    subprocess.run(cmd, check=False, env=env)


def _active_base_dir():
    from file_memory_config import _resolve_base_dir

    return _resolve_base_dir()


def cmd_autopilot(args: argparse.Namespace) -> None:
    """Read-only worker or project status; never initializes storage or runs a model."""
    import json
    if args.action == "worker-status":
        from file_memory_worker_observation import worker_observation_status
        snapshot = worker_observation_status()
    else:
        from file_memory_autopilot import autopilot_status
        snapshot = autopilot_status(args.project)
    if args.json:
        print(json.dumps(snapshot, ensure_ascii=True, separators=(",", ":")))
        return
    print(snapshot["summary"])
    if "project_root" in snapshot:
        print("Project: " + snapshot["project_root"])
    for source in snapshot["sources"]:
        print(f"{source['label']}: {source['state']} · {source['detail']}")
    for label, key in (("Current work", "current_work"), ("Next actions", "next_actions")):
        print(label + ":")
        rows = snapshot[key]
        if not rows:
            print("  No live work" if key == "current_work" else "  No pending actions")
        for row in rows:
            print(f"  {row['title']} · {row['state']} · {row['detail']}")
    for blocker in snapshot.get("blockers", []):
        print("Needs attention: " + blocker)


def _read_terminal_publication():
    """One bounded UTF-8 JSON object from stdin, with a finite read deadline."""
    import json
    import os
    import select
    import time

    limit = 32768
    data = bytearray()
    deadline = time.monotonic() + 5
    descriptor = sys.stdin.fileno()
    while len(data) <= limit:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([descriptor], [], [], remaining)[0]:
            raise ValueError("Producer publication stdin must close within five seconds")
        chunk = os.read(descriptor, min(4096, limit + 1 - len(data)))
        if not chunk:
            break
        data.extend(chunk)
    if len(data) > limit:
        raise ValueError("Producer publication exceeds 32768 UTF-8 bytes")

    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate producer publication field")
            result[key] = value
        return result

    def reject_constant(_):
        raise ValueError("Non-finite producer publication value")

    try:
        event = json.loads(bytes(data).decode("utf-8", errors="strict"),
                           object_pairs_hook=unique_object, parse_constant=reject_constant)
    except (ValueError, UnicodeError, RecursionError):
        # Do not echo rejected input: it can contain unredacted output.
        raise ValueError("Producer publication must be one bounded UTF-8 JSON object")
    if not isinstance(event, dict):
        raise ValueError("Producer publication must be one bounded UTF-8 JSON object")
    return event


def cmd_terminal_observation(args: argparse.Namespace) -> None:
    """Explicit enrollment and publication from the CLI's verified direct parent."""
    import json
    from file_memory_terminal_observations import (
        register_terminal, heartbeat_terminal, revoke_terminal, terminal_observation_status,
    )

    lifetime = {}
    if args.action in {"register", "run"}:
        if getattr(args, "until_exit", False):
            if args.privacy != "redacted-output":
                raise ValueError("--until-exit requires explicit --privacy redacted-output")
            lifetime = {"until_exit": True, "ttl_seconds": None}
        else:
            lifetime = {"ttl_seconds": args.ttl_seconds}

    if args.action == "run":
        from file_memory_terminal_runner import run_terminal
        if len(args.child_command) < 2 or args.child_command[0] != "--":
            raise ValueError("Use -- followed by the terminal command and its arguments")
        result = run_terminal(args.child_command[1:], project_root=args.project,
                              provider=args.provider, session_id=args.session_id,
                              privacy=args.privacy, **lifetime)
        print("LIST terminal observation: " + result.reason, file=sys.stderr)
        raise SystemExit(result.exit_code)
    if args.action == "register":
        snapshot = register_terminal(args.project, provider=args.provider, session_id=args.session_id,
                                     privacy=args.privacy, producer="parent", **lifetime)
    elif args.action == "heartbeat":
        snapshot = heartbeat_terminal(args.enrollment_id, producer="parent")
    elif args.action == "revoke":
        snapshot = revoke_terminal(args.enrollment_id)
    elif args.action == "publish":
        from file_memory_terminal_activity import publish_terminal_activity
        snapshot = publish_terminal_activity(args.enrollment_id, _read_terminal_publication(), producer="parent")
    else:
        snapshot = terminal_observation_status(args.project)
    if args.json:
        print(json.dumps(snapshot, ensure_ascii=True, separators=(",", ":")))
    else:
        print(snapshot.get("summary") or "Terminal observation: " + str(snapshot.get("state", "unknown")))
