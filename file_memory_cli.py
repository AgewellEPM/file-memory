#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from file_memory_agent import cmd_agent, cmd_bar, cmd_launcher
from file_memory_chat import cmd_chat
from file_memory_config import FILE_MEMORY_VERSION
from file_memory_doctor import cmd_doctor
from file_memory_journal import cmd_day_summary, cmd_journal, cmd_scribe
from file_memory_providers import PROVIDER_ORDER, cmd_models
from file_memory_research import cmd_research
from file_memory_tracker import cmd_hours, cmd_track
from file_memory_activity import (
    activity_status,
    command_event,
    ingest_spool,
    install_shell_integration,
    install_bundled_collector,
    prune_activity,
    record_session_boundary,
    save_activity_settings,
    uninstall_shell_integration,
    uninstall_bundled_collector,
)
from file_memory_ai import _sanitize_category, format_tags, infer_file_metadata
from file_memory_config import (
    DEFAULT_INDEX_ROOTS,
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
    iso_now,
)
from file_memory_ops import (
    _default_watch_origin,
    _resolve_organize_roots,
    _resolve_watch_roots,
    _safe_destination_path,
    _walk_sort_paths,
    collect_capture_input,
    discover_new_files,
    index_paths,
    warn_unreadable_roots,
)
from file_memory_search import (
    _gemini_ask_summary,
    _ollama_summarize,
    ask_entries,
    display_rows,
)
from file_memory_storage import (
    _load_metadata_sidecar,
    ensure_db,
    add_entry_relation,
    get_entry_relations,
    migrate_file_path,
    preview_cache_path,
    remember_file,
    search_entries,
    search_files,
    xattr_get,
)
from file_memory_config import XATTR_META


def cmd_index(args: argparse.Namespace) -> None:
    conn = ensure_db()
    roots = args.root or ([str(Path("~").expanduser())] if args.all else DEFAULT_INDEX_ROOTS)
    count = index_paths(
        conn,
        roots=roots,
        include_hidden=args.hidden,
        max_depth=args.depth,
        dry_run=args.dry_run,
    )
    if args.dry_run:
        print(f"[dry-run] Would index ~ {count} files")
    else:
        print(f"Indexed {count} files.")


def cmd_remember(args: argparse.Namespace) -> None:
    conn = ensure_db()
    path = normalize_path(args.path)
    if not path.exists():
        raise SystemExit(f"Path not found: {path}")

    summary, why, linked_to, origin, importance, tags, notes = collect_capture_input(
        path,
        args,
        interactive=False,
    )

    entry_id = remember_file(
        conn=conn,
        path=path,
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
    print(f"Saved memory entry {entry_id} for {path}")
    print(f"  summary: {summary}")
    print(f"  why: {why}")
    if linked_to:
        print(f"  linked_to: {linked_to}")
    if origin:
        print(f"  origin: {origin}")
    if tags:
        print(f"  tags: {tags}")
    print(f"  importance: {importance}")


def cmd_capture(args: argparse.Namespace) -> None:
    conn = ensure_db()
    path = normalize_path(args.path)
    if not path.exists():
        raise SystemExit(f"Path not found: {path}")

    summary, why, linked_to, origin, importance, tags, notes = collect_capture_input(
        path,
        args,
        interactive=True,
    )

    if not summary:
        raise SystemExit("Capture requires a summary.")

    entry_id = remember_file(
        conn=conn,
        path=path,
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
    print(f"Captured memory entry {entry_id} for {path}")


def cmd_watch(args: argparse.Namespace) -> None:
    conn = ensure_db()
    roots = _resolve_watch_roots(args)
    if not roots:
        raise SystemExit("No valid watch roots configured.")

    print("Watching paths:")
    for raw_root in roots:
        print(f"  - {raw_root}")
    unreadable = warn_unreadable_roots(roots)
    if unreadable and len(unreadable) == len(roots):
        print(
            "[file_memory] WARNING: NO watched root is readable — watching will "
            "capture nothing until access is granted.",
            file=sys.stderr,
        )
    print(
        f"Recursive: {'yes' if args.recursive else 'no'} | include_hidden: {'yes' if args.include_hidden else 'no'} | "
        f"min_age: {args.min_age}"
    )
    print("Press Ctrl+C to stop.")

    seen_paths: set[str] = set()
    if not args.include_existing:
        discover_new_files(
            roots,
            min_age_seconds=None,
            seen_paths=seen_paths,
            recursive=args.recursive,
            include_hidden=args.include_hidden,
            max_depth=args.depth,
        )

    try:
        while True:
            new_files = discover_new_files(
                roots,
                min_age_seconds=args.min_age,
                seen_paths=seen_paths,
                recursive=args.recursive,
                include_hidden=args.include_hidden,
                max_depth=args.depth,
            )

            for path in new_files:
                _watch_capture_one(conn, path, args, roots)

            if args.once:
                return
            time.sleep(args.interval)
    except KeyboardInterrupt:
        print("\nStopped.")


def _watch_capture_one(conn, path: Path, args: argparse.Namespace, roots: list) -> None:
    """Capture one discovered file. Never raises: a vanished file or a bad
    AI response must skip this file, not kill a watcher that has been
    running for weeks. (KeyboardInterrupt still propagates.)"""
    try:
        print(f"\nDetected new file: {path.name}")
        has_entry = conn.execute(
            "SELECT 1 FROM entries WHERE file_path = ? LIMIT 1",
            (str(path),),
        ).fetchone()
        if has_entry is not None:
            print("  already remembered; skipping")
            return

        if args.auto_capture:
            if args.ai:
                metadata = infer_file_metadata(
                    path,
                    origin_hint=_default_watch_origin(path, roots) or str(path.parent),
                    model=args.ai_model,
                    use_gemini=True,
                    provider=getattr(args, "ai_provider", "auto"),
                )
                summary = args.summary.strip() or metadata.summary
                why = args.why.strip() or metadata.why
                linked_to = args.linked_to.strip() or metadata.linked_to
                origin = args.origin.strip() or metadata.origin
                importance = metadata.importance if args.importance is None else args.importance
                tags = format_tags(args.tags) or metadata.tags
                notes = args.notes
            else:
                interactive = False
        else:
            if not sys.stdin.isatty():
                print("  non-interactive mode: pass --auto-capture to capture with current flags")
                return
            confirm = input(f"Capture metadata for {path.name}? [y/N]: ").strip().lower()
            if confirm not in {"y", "yes"}:
                return
            interactive = True

        if not args.auto_capture or not args.ai:
            summary, why, linked_to, origin, importance, tags, notes = collect_capture_input(
                path,
                args,
                interactive=interactive,
            )
        if not origin:
            origin = _default_watch_origin(path, roots) or str(path.parent)

        remember_file(
            conn=conn,
            path=path,
            summary=summary,
            why=why,
            linked_to=linked_to,
            origin=origin,
            importance=importance,
            tags=tags,
            notes=notes,
            supersedes=None,
            contradicts=None,
            finder_tags=getattr(args, "finder_tags", True),
        )
        print(f"Captured memory entry for {path}")
    except Exception as err:
        print(f"  skipped {path.name}: {type(err).__name__}: {err}", file=sys.stderr)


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

        from file_memory_ai import _fallback_category, _sanitize_category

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


def _rows_to_dicts(rows) -> list:
    output = []
    for row in rows:
        item = {key: row[key] for key in row.keys()}
        raw_path = item.get("file_path")
        if raw_path:
            preview = preview_cache_path(Path(raw_path))
            item["thumbnail_path"] = str(preview) if preview.is_file() else None
        output.append(item)
    return output


def cmd_tag(args: argparse.Namespace) -> None:
    """Retag the latest entry for a path (backs the toolbar tag editor)."""
    from file_memory_ai import format_tags
    from file_memory_storage import link_entry_semantics, publish_finder_tags

    conn = ensure_db()
    lexical_target = str(Path(args.path).expanduser().absolute())
    target = str(normalize_path(args.path))
    tags = format_tags(args.tags)
    row = conn.execute(
        """
        SELECT id,file_path,linked_to,saved_at FROM entries
        WHERE file_path IN (?,?) ORDER BY datetime(saved_at) DESC LIMIT 1
        """,
        (target, lexical_target),
    ).fetchone()
    if row is None:
        raise ValueError(f"No memory entry for {target} — remember it first.")
    target = row["file_path"]
    conn.execute("UPDATE entries SET tags=? WHERE id=?", (tags, row["id"]))
    claim = conn.execute(
        "SELECT id FROM memory_nodes WHERE entry_id=? AND node_type='claim' LIMIT 1",
        (row["id"],),
    ).fetchone()
    if claim:
        # Tags are editable metadata. Remove only tag-owned graph edges before
        # rebuilding them so deleting person:Name or a topic really removes
        # that association; project/day/history edges remain untouched.
        conn.execute(
            """
            DELETE FROM memory_relations
            WHERE from_node=? AND relation IN ('has_topic','involves')
            """,
            (claim["id"],),
        )
        link_entry_semantics(
            conn, claim_node_id=int(claim["id"]), path=Path(target),
            linked_to=row["linked_to"] or "", tags=tags,
            saved_at=row["saved_at"] or iso_now(),
        )
    conn.commit()
    if getattr(args, "finder_tags", True):
        publish_finder_tags(Path(target), tags)
    print(f"Tags for {target}: {tags or '(cleared)'}")


def cmd_path_changed(args: argparse.Namespace) -> None:
    """Keep the intelligent index attached to ordinary Finder-style moves/copies."""
    import json as _json
    from file_memory_activity import record_event
    from file_memory_storage import migrate_path_tree, upsert_file_record

    conn = ensure_db()
    source = Path(args.source).expanduser().absolute()
    destination = Path(args.destination).expanduser().absolute()
    if args.action == "moved":
        migrate_path_tree(conn, source, destination)
        record_event(
            conn, "file_moved", source="list-ui", doc_path=str(destination),
            payload={"from": str(source), "to": str(destination)},
        )
    else:
        if not destination.exists():
            raise FileNotFoundError(f"Copied path does not exist: {destination}")
        if destination.is_file():
            upsert_file_record(conn, destination)
        latest = conn.execute(
            """
            SELECT summary,why,linked_to,origin,importance,tags,notes
            FROM entries WHERE file_path=? ORDER BY datetime(saved_at) DESC LIMIT 1
            """,
            (str(source),),
        ).fetchone()
        if latest and destination.is_file():
            remember_file(
                conn, destination,
                f"Copy of {latest['summary'] or source.name}",
                latest["why"] or "Duplicated in List",
                latest["linked_to"], latest["origin"], latest["importance"],
                latest["tags"] or "", latest["notes"] or "",
            )
        record_event(
            conn, "file_copied", source="list-ui", doc_path=str(destination),
            payload={"from": str(source), "to": str(destination)},
        )
    conn.commit()
    if args.json:
        print(_json.dumps({"action": args.action, "source": str(source),
                           "destination": str(destination)}))
    else:
        print(f"{args.action}: {source} -> {destination}")


def cmd_stats(args: argparse.Namespace) -> None:
    """Memory-system dashboard numbers (backs the bar's Home view)."""
    import json as _json
    from datetime import date as _date

    conn = ensure_db()
    today = _date.today().isoformat()

    def one(sql: str, *params) -> int:
        return conn.execute(sql, params).fetchone()[0]

    base = _resolve_base_dir()
    storage_bytes = sum(
        f.stat().st_size for f in base.rglob("*") if f.is_file()
    )
    topics = conn.execute(
        """
        SELECT label, temperature, touch_count FROM memory_nodes
        WHERE node_type='context' AND status='active'
        ORDER BY temperature DESC, touch_count DESC LIMIT 10
        """
    ).fetchall()
    projects = conn.execute(
        """
        SELECT linked_to AS name, COUNT(*) AS count FROM entries
        WHERE COALESCE(linked_to,'') != ''
        GROUP BY linked_to ORDER BY count DESC LIMIT 10
        """
    ).fetchall()
    from file_memory_activity import activity_rollup

    activity = activity_rollup(conn, _date.today())
    payload = {
        "entries": one("SELECT COUNT(*) FROM entries"),
        "files_tracked": one("SELECT COUNT(*) FROM files"),
        "nodes": one("SELECT COUNT(*) FROM memory_nodes WHERE status='active'"),
        "relations": one("SELECT COUNT(*) FROM memory_relations WHERE status='active'"),
        "today_captures": one("SELECT COUNT(*) FROM entries WHERE date(saved_at)=?", today),
        "today_conversations": one(
            "SELECT COUNT(DISTINCT file_path) FROM entries WHERE date(saved_at)=? AND COALESCE(tags,'') LIKE '%conversation%'",
            today,
        ),
        "today_learned": one(
            "SELECT COUNT(*) FROM memory_nodes WHERE node_type='context' AND date(created_at)=?",
            today,
        ),
        "today_active_seconds": activity["engaged_seconds"],
        "today_session_seconds": activity.get("work_session_seconds")
            or activity["session_seconds"],
        "today_observed_seconds": activity["observed_seconds"],
        "today_unknown_seconds": activity["unknown_seconds"],
        "activity_coverage_percent": activity["coverage_percent"],
        "activity_status": activity["collector_status"],
        "activity_message": activity["collector_message"],
        "activity_tracking_since": activity["tracking_since"],
        "activity_permissions": activity["permissions"],
        "activity_missing_permissions": activity.get("missing_permissions", []),
        "activity_unavailable_roots": activity.get("unavailable_roots", []),
        "storage_bytes": storage_bytes,
        "base_dir": str(base),
        "topics": [{"label": t["label"], "temperature": t["temperature"]} for t in topics],
        "projects": [{"name": p["name"], "count": p["count"]} for p in projects],
    }
    from collections import Counter

    tag_counter: Counter = Counter()
    for row in conn.execute("SELECT tags FROM entries WHERE COALESCE(tags,'') != ''").fetchall():
        for tag in (row["tags"] or "").split(","):
            tag = tag.strip().lower()
            if tag:
                tag_counter[tag] += 1
    payload["tags"] = [
        {"name": name, "count": count} for name, count in tag_counter.most_common(8)
    ]
    # ACTIVE PROJECTS = git repos with recent commits (real work), not the
    # capture tool's internal linked_to buckets.
    from file_memory_git import discover_active_projects

    payload["active_projects"] = [
        {"name": p["name"], "count": p["commits"]} for p in discover_active_projects()
    ]
    if getattr(args, "json", False):
        print(_json.dumps(payload, ensure_ascii=False, default=str))
        return
    print(f"Memory items: {payload['entries']} · Files tracked: {payload['files_tracked']}")
    print(f"Graph: {payload['nodes']} nodes, {payload['relations']} relations")
    print(f"Today: {payload['today_captures']} captures, {payload['today_learned']} learned")
    print(f"Storage: {payload['storage_bytes'] / 1e6:.1f} MB at {payload['base_dir']}")


def cmd_graph(args: argparse.Namespace) -> None:
    """The memory graph itself, for the visual canvas: warmest nodes and
    every active relation among them."""
    import json as _json

    conn = ensure_db()
    nodes = conn.execute(
        """
        SELECT id, label, node_type, file_path, temperature
        FROM memory_nodes WHERE status='active'
        ORDER BY temperature DESC, touch_count DESC LIMIT 120
        """
    ).fetchall()
    ids = {n["id"] for n in nodes}
    edges = [
        r for r in conn.execute(
            "SELECT from_node, to_node, relation, confidence FROM memory_relations WHERE status='active'"
        ).fetchall()
        if r["from_node"] in ids and r["to_node"] in ids
    ]
    payload = {
        "nodes": [
            {"id": n["id"], "label": n["label"], "type": n["node_type"],
             "file_path": n["file_path"], "temperature": n["temperature"]}
            for n in nodes
        ],
        "edges": [
            {"from": e["from_node"], "to": e["to_node"],
             "relation": e["relation"], "confidence": e["confidence"]}
            for e in edges
        ],
    }
    if getattr(args, "json", False):
        print(_json.dumps(payload, ensure_ascii=False, default=str))
        return
    print(f"{len(payload['nodes'])} nodes, {len(payload['edges'])} edges (warmest 120)")


def cmd_facets(args: argparse.Namespace) -> None:
    import json as _json
    from file_memory_semantic import semantic_facets

    payload = semantic_facets(ensure_db(), args.kind, limit=args.limit)
    if args.json:
        print(_json.dumps(payload, ensure_ascii=False, default=str))
        return
    print(payload["title"])
    for facet in payload["facets"]:
        print(f"- {facet['label']} ({facet['count']})")


def cmd_explain(args: argparse.Namespace) -> None:
    import json as _json
    from file_memory_semantic import explain_file

    payload = explain_file(ensure_db(), args.path)
    if args.json:
        print(_json.dumps(payload, ensure_ascii=False, default=str))
        return
    print(payload["explanation"])
    for evidence in payload["evidence"]:
        print(f"- {evidence['source']}: {evidence['label']}")


def cmd_activity(args: argparse.Namespace) -> None:
    """Manage the evidence collector, privacy policy, and shell bridge."""
    import json as _json

    conn = ensure_db()
    action = args.action
    if action == "status":
        payload = activity_status(conn)
        if args.json:
            print(_json.dumps(payload, ensure_ascii=False, default=str))
        else:
            today = payload["today"]
            print(f"Collector: {today['collector_status']} — {today['collector_message']}")
            print(f"Engaged: {today['engaged_seconds']}s · Session: {today['session_seconds']}s · "
                  f"Coverage: {today['coverage_percent']}% · Unknown: {today['unknown_seconds']}s")
            print(f"Tracking since: {today['tracking_since'] or 'not observed'}")
        return
    if action in {"pause", "resume"}:
        settings = save_activity_settings({"paused": action == "pause"})
        print("Tracking paused." if settings["paused"] else "Tracking resumed.")
        return
    if action in {"session-start", "session-end"}:
        record_session_boundary(
            conn, "start" if action == "session-start" else "end", at=args.at
        )
        print("Work session boundary recorded.")
        return
    if action == "settings":
        updates = {}
        for arg_name, key in (
            ("privacy_mode", "privacy_mode"),
            ("command_capture", "command_capture"),
            ("conversation_capture", "conversation_capture"),
            ("screen_capture", "screen_capture"),
        ):
            value = getattr(args, arg_name, None)
            if value:
                updates[key] = value
        if args.retention_days is not None:
            updates["retention_days"] = args.retention_days
        payload = save_activity_settings(updates) if updates else activity_status(conn)["settings"]
        print(_json.dumps(payload, ensure_ascii=False, indent=2))
        return
    if action == "ingest":
        print(_json.dumps(ingest_spool(conn), ensure_ascii=False))
        return
    if action == "terminal-scan":
        from file_memory_terminal import scan_recent

        report = scan_recent(conn, days=args.days or 1, summarize=not args.no_summarize)
        print(_json.dumps(report, ensure_ascii=False))
        return
    if action == "terminal-install":
        from file_memory_terminal import install_terminal_scan_agent

        path = install_terminal_scan_agent()
        print(f"Terminal-scan scheduled (hourly, local-only): {path}")
        return
    if action == "terminal-uninstall":
        from file_memory_terminal import uninstall_terminal_scan_agent

        removed = uninstall_terminal_scan_agent()
        print("Terminal-scan schedule removed." if removed
              else "Terminal-scan schedule was not installed.")
        return
    if action == "prune":
        print(f"Pruned {prune_activity(conn, retention_days=args.retention_days)} activity events.")
        return
    if action == "install-shell":
        print(f"Shell activity integration installed: {install_shell_integration()}")
        print("Open a new terminal tab to activate it.")
        return
    if action == "install":
        print(f"Native collector installed: {install_bundled_collector()}")
        return
    if action == "uninstall":
        print("Native collector removed." if uninstall_bundled_collector()
              else "Native collector was not installed.")
        return
    if action == "uninstall-shell":
        removed = uninstall_shell_integration()
        print("Shell activity integration removed." if removed else "Shell integration was not installed.")
        return
    if action in {"command-start", "command-end"}:
        command_event(
            conn, "command_start" if action == "command-start" else "command_end",
            command_id=args.id, cwd=args.cwd, command=args.command_text or "",
            exit_status=args.status, pid=args.pid, tty=args.tty or "",
        )
        return
    raise ValueError(f"Unknown activity action: {action}")


def cmd_days(args: argparse.Namespace) -> None:
    """Per-day capture counts for the Logs calendar + day-card list."""
    import json as _json
    from datetime import date as _date, timedelta as _td

    conn = ensure_db()
    rows = conn.execute(
        """
        SELECT date(saved_at) AS day, COUNT(*) AS count
        FROM entries
        WHERE saved_at >= date('now', '-60 days')
        GROUP BY date(saved_at)
        """
    ).fetchall()
    counts = {r["day"]: r["count"] for r in rows}
    journal_dir = _resolve_base_dir() / "journal"
    have_journal = set()
    if journal_dir.is_dir():
        have_journal = {p.stem for p in journal_dir.glob("*.md")}

    today = _date.today()
    days = []
    for offset in range(0, 45):
        d = today - _td(days=offset)
        iso = d.isoformat()
        count = counts.get(iso, 0)
        if count == 0 and iso not in have_journal and offset > 0:
            continue  # only surface days that actually have activity
        days.append({
            "date": iso,
            "weekday": d.strftime("%A"),
            "label": "Today" if offset == 0 else ("Yesterday" if offset == 1 else d.strftime("%A")),
            "pretty": d.strftime("%b %-d, %Y"),
            "count": count,
            "has_journal": iso in have_journal,
        })
    print(_json.dumps({"days": days, "today": today.isoformat()}, ensure_ascii=False))


def cmd_info(args: argparse.Namespace) -> None:
    import json as _json

    print(_json.dumps({
        "version": FILE_MEMORY_VERSION,
        "base_dir": str(_resolve_base_dir()),
    }))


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


def _view_relations(conn, target: str) -> list:
    """Friendly relation list for a path: how this file maps to journals,
    projects, and goals in the graph."""
    try:
        rows = get_entry_relations(conn, target)
    except ValueError:
        return []
    relations = []
    for row in rows:
        # Superseded counterparts (old journal versions, replaced claims)
        # are history, not the current picture — keep the pane signal-only.
        if row["from_status"] != "active" or row["to_status"] != "active":
            continue
        relations.append({
            "relation": row["relation"],
            "from": row["from_label"],
            "to": row["to_label"],
            "from_file": row["from_file"],
            "to_file": row["to_file"],
            "confidence": row["confidence"],
        })
    return relations


_VIEW_TEXT_SUFFIXES = {
    "", ".c", ".cc", ".cfg", ".conf", ".cpp", ".css", ".go", ".h", ".hpp",
    ".html", ".ini", ".java", ".js", ".json", ".kt", ".md", ".mjs", ".mm",
    ".plist", ".py", ".rb", ".rs", ".sh", ".sql", ".swift", ".toml", ".ts",
    ".tsx", ".txt", ".xml", ".yaml", ".yml",
}


def _view_preview(path: Path) -> dict:
    """A bounded, read-only preview for the native Files inspector."""
    try:
        stat = path.stat()
    except OSError:
        return {"kind": "unavailable", "text": None, "size": None,
                "truncated": False, "children": []}
    if path.is_dir():
        children = []
        try:
            ordered = sorted(path.iterdir(), key=lambda item: (not item.is_dir(), item.name.lower()))
        except OSError:
            ordered = []
        for child in ordered[:250]:
            children.append({
                "name": child.name,
                "file_path": str(child),
                "is_directory": child.is_dir(),
            })
        return {
            "kind": "directory", "text": None, "size": stat.st_size,
            "truncated": len(ordered) > len(children), "children": children,
        }
    suffix = path.suffix.lower()
    if suffix in {".png", ".jpg", ".jpeg", ".gif", ".heic", ".webp", ".tiff", ".bmp"}:
        return {"kind": "image", "text": None, "size": stat.st_size,
                "truncated": False, "children": []}
    if suffix not in _VIEW_TEXT_SUFFIXES:
        return {"kind": "binary", "text": None, "size": stat.st_size,
                "truncated": False, "children": []}
    limit = 90_000
    try:
        raw = path.read_bytes()[:limit + 1]
    except OSError:
        return {"kind": "unavailable", "text": None, "size": stat.st_size,
                "truncated": False, "children": []}
    if b"\x00" in raw[:4096]:
        return {"kind": "binary", "text": None, "size": stat.st_size,
                "truncated": False, "children": []}
    text = raw[:limit].decode("utf-8", errors="replace")
    kind = "markdown" if suffix in {".md", ".markdown"} else "source"
    return {
        "kind": kind, "text": text, "size": stat.st_size,
        "truncated": len(raw) > limit, "children": [],
    }


def cmd_view(args: argparse.Namespace) -> None:
    conn = ensure_db()
    path_arg = args.path
    target = ""

    candidate_path = Path(path_arg).expanduser()
    try:
        entry_id = int(path_arg)
    except ValueError:
        entry_id = None

    if entry_id is not None and not candidate_path.exists():
        # Treat input as an entry ID when path doesn't already exist on disk.
        row = conn.execute(
            """
            SELECT file_path FROM entries WHERE id = ?
            """,
            (entry_id,),
        ).fetchone()
        if not row:
            raise SystemExit(f"No entry found with id {path_arg}")
        target = row["file_path"]

    if not target:
        try:
            target = str(normalize_path(path_arg))
        except SystemExit:
            raise SystemExit(f"Could not resolve '{path_arg}'")

    if not target:
        raise SystemExit(f"Could not resolve '{path_arg}'")

    entries = conn.execute(
        """
        SELECT id, summary, why, linked_to, origin, importance, tags, notes, saved_at
        FROM entries
        WHERE file_path = ?
        ORDER BY datetime(saved_at) DESC
        """,
        (target,),
    ).fetchall()

    if getattr(args, "json", False):
        import json as _json

        indexed_row = conn.execute(
            "SELECT indexed_at, last_seen_at, size, inode FROM files WHERE file_path = ?",
            (target,),
        ).fetchone()
        preview = _view_preview(Path(target))
        print(_json.dumps({
            "file_path": target,
            "entries": _rows_to_dicts(entries),
            "indexed": {k: indexed_row[k] for k in indexed_row.keys()} if indexed_row else None,
            "relations": _view_relations(conn, target) if entries else [],
            "preview": preview,
        }, ensure_ascii=False, default=str))
        return

    if not entries:
        print(f"No saved memory entries for {target}")
    else:
        print(f"\nEntries for: {target}\n")
        for row in entries:
            print(f"[{row['id']}] {row['saved_at']} | importance {row['importance']}")
            if row["summary"]:
                print(f"  summary: {row['summary']}")
            if row["why"]:
                print(f"  why: {row['why']}")
            if row["linked_to"]:
                print(f"  linked_to: {row['linked_to']}")
            if row["origin"]:
                print(f"  origin: {row['origin']}")
            if row["tags"]:
                print(f"  tags: {row['tags']}")
            if row["notes"]:
                print(f"  notes: {row['notes']}")

    indexed = conn.execute(
        "SELECT indexed_at, last_seen_at, size, inode FROM files WHERE file_path = ?",
        (target,),
    ).fetchone()
    if indexed:
        print(f"Index metadata: indexed={indexed['indexed_at']}, last_seen={indexed['last_seen_at']}, size={indexed['size']}, inode={indexed['inode']}")

    sidecar = _load_metadata_sidecar(Path(target))
    if sidecar is not None:
        import json

        print(f"Metadata sidecar: {json.dumps(sidecar, indent=2)}")
    else:
        legacy_meta = xattr_get(Path(target), XATTR_META)
        if legacy_meta:
            try:
                parsed = json.loads(legacy_meta)
                print(f"Legacy xattr metadata: {json.dumps(parsed, indent=2)}")
            except json.JSONDecodeError:
                print(f"Legacy xattr metadata (raw): {legacy_meta}")


def cmd_relate(args: argparse.Namespace) -> None:
    conn = ensure_db()
    relation_id = add_entry_relation(
        conn=conn,
        from_reference=args.source,
        to_reference=args.target,
        relation=args.relation,
        confidence=args.confidence,
        evidence=args.evidence,
    )
    conn.commit()
    print(f"Created relation {relation_id}: {args.source} --[{args.relation}]--> {args.target}")


def cmd_relations(args: argparse.Namespace) -> None:
    conn = ensure_db()
    rows = get_entry_relations(conn, args.target)
    if not rows:
        print(f"No relations found for {args.target}")
        return

    print(f"Relations for {args.target}:")
    for row in rows:
        print(
            f'- {row["relation"]} | from {row["from_node"]} ({row["from_label"]}) -> '
            f'to {row["to_node"]} ({row["to_label"]}) | confidence={row["confidence"]}'
        )
        if row["evidence"]:
            print(f'  evidence: {row["evidence"]}')


def cmd_show_db(args: argparse.Namespace) -> None:
    conn = ensure_db()
    total_files = conn.execute("SELECT COUNT(*) AS c FROM files").fetchone()["c"]
    total_entries = conn.execute("SELECT COUNT(*) AS c FROM entries").fetchone()["c"]
    print(f"Indexed files: {total_files}")
    print(f"Memory entries: {total_entries}")
    if args.verbose:
        recent = conn.execute(
            """
            SELECT file_path, saved_at, summary, linked_to, origin, importance
            FROM entries
            ORDER BY datetime(saved_at) DESC
            LIMIT 10
            """
        ).fetchall()
        display_rows("Recent memory entries", recent)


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
    p_day_summary.set_defaults(func=cmd_day_summary)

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
    p_chat.add_argument("--json", action="store_true", help="Machine-readable one-shot output (for UIs).")
    p_chat.set_defaults(func=cmd_chat)

    p_info = subparsers.add_parser("info", help="Machine-readable install info (for UIs).")
    p_info.set_defaults(func=cmd_info)

    p_days = subparsers.add_parser("days", help="Per-day capture counts (for the Logs calendar).")
    p_days.set_defaults(func=cmd_days)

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


def main() -> None:
    parser = build_parser(include_repl=True)
    args = parser.parse_args()

    if not args.command:
        args.command = "repl"
        args.func = run_repl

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
