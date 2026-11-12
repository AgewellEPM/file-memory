#!/usr/bin/env python3
"""CLI handlers for viewing, tagging, and path-reconciliation.

Leaf module: imports only from library modules, never from
``file_memory_cli``. ``build_parser`` in the base CLI imports the
``cmd_*`` handlers (and the shared ``_rows_to_dicts`` helper) from here.
"""

from __future__ import annotations

import argparse
from pathlib import Path

from file_memory_config import XATTR_META, iso_now, normalize_path
from file_memory_storage import (
    _load_metadata_sidecar,
    add_entry_relation,  # noqa: F401  (kept importable for symmetry)
    ensure_db,
    get_entry_relations,
    migrate_file_path,  # noqa: F401
    preview_cache_path,
    remember_file,
    xattr_get,
)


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


def _view_inferred(path: Path) -> "dict | None":
    """Heuristic facts for a file with no memory entries yet — honest
    auto-read (name/type/dates), never invented meaning."""
    from datetime import datetime

    from file_memory_ai import _fallback_category, _sanitize_category

    try:
        stat = path.stat()
    except OSError:
        return None
    birthtime = getattr(stat, "st_birthtime", None)
    return {
        "category": _sanitize_category(_fallback_category(path)),
        "kind": "folder" if path.is_dir() else (path.suffix.lstrip(".").lower() or "file"),
        "size": stat.st_size,
        "modified": datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds"),
        "created": (
            datetime.fromtimestamp(birthtime).isoformat(timespec="seconds")
            if birthtime
            else None
        ),
        "location": str(path.parent),
    }


def _view_project(path: Path) -> "dict | None":
    """Which project a file belongs to: enclosing git repo, position in
    it, branch, and the last commit that touched the file."""
    from file_memory_git import _git, canonical_git_root

    root = canonical_git_root(path)
    if root is None:
        return None
    try:
        relative = str(path.resolve().relative_to(root))
    except (OSError, ValueError):
        relative = path.name
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD").strip()
    last_commit = _git(
        root, "log", "-1", "--pretty=%h · %s · %cr", "--", relative
    ).strip()
    tracked = bool(_git(root, "ls-files", "--error-unmatch", relative).strip())
    return {
        "name": root.name,
        "root": str(root),
        "relative_path": relative,
        "branch": branch or None,
        "last_commit": last_commit or None,
        "tracked": tracked,
    }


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
        target_path = Path(target)
        print(_json.dumps({
            "file_path": target,
            "entries": _rows_to_dicts(entries),
            "indexed": {k: indexed_row[k] for k in indexed_row.keys()} if indexed_row else None,
            "relations": _view_relations(conn, target) if entries else [],
            "preview": preview,
            "inferred": _view_inferred(target_path) if not entries else None,
            "project": _view_project(target_path),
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
                import json
                parsed = json.loads(legacy_meta)
                print(f"Legacy xattr metadata: {json.dumps(parsed, indent=2)}")
            except json.JSONDecodeError:
                print(f"Legacy xattr metadata (raw): {legacy_meta}")
