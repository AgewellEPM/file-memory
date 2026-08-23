#!/usr/bin/env python3
"""CLI handlers for cataloging files: index, remember, capture, watch.

Leaf module: imports only from library modules, never from
``file_memory_cli``.
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import datetime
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

_IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".heic", ".tiff", ".bmp", ".webp"}


def _is_image(path: Path) -> bool:
    return path.suffix.lower() in _IMAGE_EXTS


def _contextualize_why(context: str, current_why: str) -> str:
    """Lead `why` with what the user was doing, keeping any visual caption after.

    Additive and idempotent: the reconstructed context goes first (that's the
    "why did I grab this" the user actually wants); the existing visual caption
    is preserved as trailing detail. Re-running is a no-op — a why already led
    by this context is returned unchanged."""
    context = (context or "").strip()
    base = (current_why or "").strip()
    if not context:
        return current_why
    if base.startswith(context):
        return current_why  # already contextualized
    return f"{context} — {base}" if base else context


# Auto-generated / generic visual captions we may freely overwrite without
# --force. These are the machine-written "what the image IS" placeholders the
# AI and organize paths emit — never a human's authored "why did I grab this".
# Matching is prefix-based (case-insensitive) so "Image of a rock", "Photo of a
# dog", etc. all count as generic. A why already led by "In " is one WE wrote on
# a prior recontext pass, so re-enriching it is also safe (idempotent).
_GENERIC_WHY_PREFIXES = (
    "image of",
    "screenshot of",
    "visual record",
    "documenting",
    "photo of",
    "capture screen content",
    "organized automatically.",
    "auto-organized from",
    "in ",  # already-contextualized rows we authored on a prior pass
)


def _is_generic_why(why: str) -> bool:
    """True when `why` is empty or a machine-written generic/visual caption.

    Human-authored reasons return False, so ``cmd_recontext`` leaves them alone
    unless ``--force`` is given. This is the gate that protects a manually
    authored 'why' from being clobbered by backfill."""
    base = (why or "").strip().lower()
    if not base:
        return True
    return any(base.startswith(prefix) for prefix in _GENERIC_WHY_PREFIXES)


def _file_captured_at(file_path: str) -> str:
    """ISO timestamp of when the image was actually created on disk.

    Context reconstruction must use the CAPTURE instant, not "now" — AI metadata
    inference/polling can take many seconds, and reconstructing the frontmost
    app from a later moment attaches the wrong story. Prefer creation time
    (``st_birthtime``, macOS) and fall back to modification time. Returns "" if
    the file has vanished so callers degrade gracefully (never raises)."""
    try:
        stat = os.stat(file_path)
    except OSError:
        return ""
    when = getattr(stat, "st_birthtime", None) or stat.st_mtime
    return datetime.fromtimestamp(when).isoformat(timespec="seconds")


def _capture_context(conn, file_path: str, when: str = None) -> str:
    """What the user was doing at capture time. Never raises: enrichment is a
    bonus, and must never break a capture or a backfill."""
    try:
        from file_memory_capture_context import describe_capture_context
        from file_memory_config import iso_now

        return describe_capture_context(
            conn, when or iso_now(), exclude_path=file_path
        )
    except Exception:
        return ""


def cmd_recontext(args: argparse.Namespace) -> None:
    """Backfill 'what I was doing' context onto already-captured screenshots.

    The AI caption stays as the summary; `why` is rewritten to the concurrent
    activity context so existing screenshots gain the same intent the live
    capture path now records. Only touches image entries; by default only those
    whose `why` is still a generic visual caption (``--force`` rewrites all)."""
    conn = ensure_db()
    like = " OR ".join("lower(file_path) LIKE ?" for _ in _IMAGE_EXTS)
    rows = conn.execute(
        f"SELECT id, file_path, saved_at, why FROM entries WHERE {like} "
        "ORDER BY datetime(saved_at) DESC",
        tuple(f"%{ext}" for ext in _IMAGE_EXTS),
    ).fetchall()
    limit = getattr(args, "limit", 0) or 0
    force = getattr(args, "force", False)
    updated = skipped = 0
    for row in rows:
        # Contract: manually authored reasons are preserved. Without --force,
        # only rows whose `why` is empty or a generic auto-caption get enriched;
        # a human-authored `why` is skipped so backfill never clobbers intent.
        if not force and not _is_generic_why(row["why"]):
            skipped += 1
            continue
        context = _capture_context(conn, row["file_path"], when=row["saved_at"])
        if not context:
            skipped += 1
            continue
        new_why = context if force else _contextualize_why(context, row["why"])
        if new_why == (row["why"] or ""):
            skipped += 1  # nothing to change (already contextualized)
            continue
        conn.execute("UPDATE entries SET why=? WHERE id=?", (new_why, row["id"]))
        updated += 1
        if limit and updated >= limit:
            break
    conn.commit()
    print(f"Re-contextualized {updated} screenshot(s); skipped {skipped}.")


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

        # For screenshots/images the caption only says what the image IS. What
        # the user actually wants is what they were DOING when they grabbed it —
        # reconstructed from the concurrent activity record. Lead `why` with that
        # context (the visual caption stays in `summary`), for both the AI and
        # non-AI capture paths, unless the user gave an explicit why.
        #
        # Reconstruct from the image's OWN timestamp (when it hit disk), not
        # "now": AI metadata inference above can take many seconds, so a
        # now-based lookup would attach a later moment's frontmost app/window.
        if _is_image(path) and not (getattr(args, "why", "") or "").strip():
            captured_when = _file_captured_at(str(path)) or None
            why = _contextualize_why(
                _capture_context(conn, str(path), when=captured_when), why
            )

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
