#!/usr/bin/env python3
"""CLI handlers for cataloging files: index, remember, capture, watch.

Leaf module: imports only from library modules, never from
``file_memory_cli``.
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from file_memory_ai import format_tags, infer_file_metadata
from file_memory_config import DEFAULT_INDEX_ROOTS, normalize_path
from file_memory_ops import (
    _default_watch_origin,
    _resolve_watch_roots,
    collect_capture_input,
    discover_new_files,
    index_paths,
    warn_unreadable_roots,
)
from file_memory_storage import ensure_db, remember_file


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
