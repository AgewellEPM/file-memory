#!/usr/bin/env python3
from __future__ import annotations

"""Shared semantic graph views for Topics, People, and file explanations."""

import json
from collections import Counter
from pathlib import Path
from typing import Optional

from file_memory_config import iso_now
from file_memory_storage import (
    add_relation,
    ensure_typed_node,
    link_entry_semantics,
)


_TOPIC_NOISE = {
    "file", "files", "image", "images", "png", "jpg", "jpeg", "gif", "heic",
    "screenshot", "screenshots", "screen capture", "desktop screenshot",
    "note", "notes", "conversation", "conversations", "journal", "daily",
    "desktop", "documents", "downloads", "misc", "command", "commands",
    "ai-fallback", "file_memory", "file memory", "memory", "capture", "captured",
    "screen recording", "desktop capture", "quicktime", "video", "pdf", "document",
    "orange", "welcome screen", "photo", "photograph", "picture", "monitor",
}

_GENERIC_BUCKETS = {
    "desktop", "documents", "downloads", "misc", "journal", "screenshots",
    "screen capture", "file_memory", "file memory",
}


def sync_semantic_graph(conn) -> dict:
    """Idempotently project existing entries and activity into one graph."""
    linked_entries = 0
    for row in conn.execute(
        """
        SELECT e.id, e.file_path, e.linked_to, e.tags, e.saved_at, n.id AS claim_node
        FROM entries e
        JOIN memory_nodes n ON n.entry_id=e.id AND n.node_type='claim'
        WHERE n.status='active'
        """
    ).fetchall():
        link_entry_semantics(
            conn,
            claim_node_id=int(row["claim_node"]),
            path=Path(row["file_path"]),
            linked_to=row["linked_to"] or "",
            tags=row["tags"] or "",
            saved_at=row["saved_at"] or iso_now(),
        )
        linked_entries += 1

    app_links = 0
    activity_rows = conn.execute(
        """
        SELECT doc_path, app, COUNT(*) AS uses, MIN(occurred_at) AS first_seen,
               MAX(occurred_at) AS last_seen
        FROM activity_events
        WHERE doc_path IS NOT NULL AND doc_path != '' AND app IS NOT NULL AND app != ''
        GROUP BY doc_path, app
        ORDER BY MAX(datetime(occurred_at)) DESC
        LIMIT 1200
        """
    ).fetchall()
    for row in activity_rows:
        file_node = conn.execute(
            """
            SELECT id FROM memory_nodes
            WHERE status='active' AND node_type='file' AND file_path=? LIMIT 1
            """,
            (row["doc_path"],),
        ).fetchone()
        if file_node is None:
            continue
        app_node = ensure_typed_node(
            conn, "application", row["app"],
            detail=json.dumps({
                "uses": row["uses"], "first_seen": row["first_seen"],
                "last_seen": row["last_seen"],
            }, ensure_ascii=False),
        )
        if app_node:
            add_relation(
                conn, int(file_node["id"]), app_node, "opened_with",
                confidence=4.0,
                evidence=f"activity collector: {row['first_seen']} → {row['last_seen']}",
            )
            app_links += 1
    change_links = 0
    for row in conn.execute(
        """
        SELECT doc_path, substr(occurred_at,1,10) AS day, COUNT(*) AS events
        FROM activity_events
        WHERE event_type='file_changed' AND doc_path IS NOT NULL AND doc_path != ''
          AND occurred_at IS NOT NULL AND occurred_at != ''
        GROUP BY doc_path, substr(occurred_at,1,10)
        ORDER BY MAX(datetime(occurred_at)) DESC LIMIT 1600
        """
    ).fetchall():
        file_node = conn.execute(
            """
            SELECT id FROM memory_nodes
            WHERE status='active' AND node_type='file' AND file_path=? LIMIT 1
            """,
            (row["doc_path"],),
        ).fetchone()
        if file_node is None or not row["day"]:
            continue
        day_node = ensure_typed_node(
            conn, "day", row["day"], detail=f"day:{row['day']}"
        )
        if day_node:
            add_relation(
                conn, int(file_node["id"]), day_node, "modified_during",
                confidence=4.3,
                evidence=f"activity collector: {row['events']} file change event(s)",
            )
            change_links += 1
    conn.commit()
    return {
        "entries": linked_entries,
        "application_links": app_links,
        "change_links": change_links,
    }


def semantic_facets(conn, kind: str = "topics", limit: int = 80) -> dict:
    sync_semantic_graph(conn)
    node_type = {"topics": "topic", "people": "person"}.get(kind)
    if node_type is None:
        raise ValueError("kind must be topics or people")
    rows = conn.execute(
        """
        SELECT n.id, n.label, n.detail, n.temperature, n.updated_at,
               COUNT(DISTINCT CASE
                   WHEN other.node_type IN ('claim','file') THEN other.id END) AS item_count,
               MAX(CASE WHEN other.node_type='claim' THEN e.saved_at END) AS last_seen
        FROM memory_nodes n
        LEFT JOIN memory_relations r ON r.status='active'
             AND (r.from_node=n.id OR r.to_node=n.id)
        LEFT JOIN memory_nodes other ON other.id=CASE
             WHEN r.from_node=n.id THEN r.to_node ELSE r.from_node END
        LEFT JOIN entries e ON e.id=other.entry_id
        WHERE n.status='active' AND n.node_type=?
        GROUP BY n.id
        HAVING item_count > 0
        ORDER BY item_count DESC, datetime(COALESCE(last_seen,n.updated_at)) DESC,
                 lower(n.label)
        LIMIT ?
        """,
        (node_type, max(limit * 5, 200)),
    ).fetchall()
    facets = []
    for row in rows:
        label = " ".join((row["label"] or "").split())
        if not label or (node_type == "topic" and label.lower() in _TOPIC_NOISE):
            continue
        paths = [
            value["file_path"] for value in conn.execute(
                """
                SELECT DISTINCT other.file_path
                FROM memory_relations r
                JOIN memory_nodes other ON other.id=CASE
                    WHEN r.from_node=? THEN r.to_node ELSE r.from_node END
                WHERE r.status='active' AND (r.from_node=? OR r.to_node=?)
                  AND other.file_path IS NOT NULL
                LIMIT 6
                """,
                (row["id"], row["id"], row["id"]),
            ).fetchall()
        ]
        facets.append({
            "id": row["id"], "label": label, "kind": node_type,
            "count": int(row["item_count"] or 0),
            "temperature": float(row["temperature"] or 3.0),
            "last_seen": row["last_seen"] or row["updated_at"],
            "paths": paths,
        })
        if len(facets) >= limit:
            break
    return {
        "kind": kind,
        "title": "Topics" if kind == "topics" else "People",
        "facets": facets,
        "empty_message": (
            "Topics appear automatically from projects and meaningful tags."
            if kind == "topics" else
            "People appear when a file or conversation has a person:Name tag."
        ),
    }


def _project_root_for(path: Path) -> Optional[Path]:
    current = path if path.is_dir() else path.parent
    for candidate in [current, *current.parents]:
        if (candidate / ".git").exists():
            return candidate
    return None


def explain_file(conn, raw_path: str) -> dict:
    """Explain a file using only local metadata, graph edges, and activity."""
    sync_semantic_graph(conn)
    # Match the catalog's lexical absolute path. Resolving macOS aliases such
    # as /var -> /private/var would miss entries remembered under the original
    # spelling.
    path = Path(raw_path).expanduser().absolute()
    target = str(path)
    entries = conn.execute(
        """
        SELECT * FROM entries WHERE file_path=?
        ORDER BY datetime(saved_at) DESC
        """,
        (target,),
    ).fetchall()
    latest = entries[0] if entries else None
    indexed = conn.execute(
        "SELECT indexed_at,last_seen_at,size FROM files WHERE file_path=?",
        (target,),
    ).fetchone()
    activity = conn.execute(
        """
        SELECT MIN(occurred_at) AS first_seen, MAX(occurred_at) AS last_seen,
               COUNT(*) AS event_count
        FROM activity_events
        WHERE doc_path=?
        """,
        (target,),
    ).fetchone()
    apps = [
        {"name": row["app"], "events": int(row["events"]), "last_seen": row["last_seen"]}
        for row in conn.execute(
            """
            SELECT app,COUNT(*) AS events,MAX(occurred_at) AS last_seen
            FROM activity_events WHERE doc_path=? AND app IS NOT NULL AND app != ''
            GROUP BY app ORDER BY events DESC,last_seen DESC LIMIT 6
            """,
            (target,),
        ).fetchall()
    ]
    relation_rows = []
    if latest:
        claim = conn.execute(
            "SELECT id FROM memory_nodes WHERE entry_id=? AND node_type='claim' LIMIT 1",
            (latest["id"],),
        ).fetchone()
        if claim:
            relation_rows = conn.execute(
                """
                SELECT r.relation,r.confidence,r.evidence,other.label,other.node_type,
                       other.file_path
                FROM memory_relations r
                JOIN memory_nodes other ON other.id=CASE
                    WHEN r.from_node=? THEN r.to_node ELSE r.from_node END
                WHERE r.status='active' AND (r.from_node=? OR r.to_node=?)
                  AND other.status='active'
                ORDER BY r.confidence DESC,datetime(r.updated_at) DESC
                LIMIT 30
                """,
                (claim["id"], claim["id"], claim["id"]),
            ).fetchall()

    linked_bucket = (latest["linked_to"] or "").strip() if latest else ""
    project = "" if linked_bucket.lower() in _GENERIC_BUCKETS else linked_bucket
    project_root = _project_root_for(path)
    related = []
    seen = {target}
    for row in relation_rows:
        candidate = row["file_path"]
        if candidate and candidate not in seen:
            seen.add(candidate)
            related.append({
                "path": candidate, "label": Path(candidate).name,
                "relation": row["relation"], "confidence": row["confidence"],
                "evidence": row["evidence"] or "memory graph",
            })
    if project:
        for row in conn.execute(
            """
            SELECT file_path,summary,saved_at FROM entries
            WHERE lower(COALESCE(linked_to,''))=lower(?) AND file_path != ?
            ORDER BY datetime(saved_at) DESC LIMIT 12
            """,
            (project, target),
        ).fetchall():
            if row["file_path"] in seen:
                continue
            seen.add(row["file_path"])
            related.append({
                "path": row["file_path"], "label": Path(row["file_path"]).name,
                "relation": "same project", "confidence": 4.0,
                "evidence": f"linked_to={project}",
            })
            if len(related) >= 12:
                break

    evidence = []
    if latest:
        evidence.append({
            "kind": "memory", "label": latest["summary"] or path.name,
            "detail": latest["why"] or "Saved memory metadata",
            "date": latest["saved_at"], "source": "entry metadata", "confidence": 5.0,
            "path": target,
        })
    if indexed:
        evidence.append({
            "kind": "index", "label": "Indexed on this Mac",
            "detail": f"Last confirmed at {indexed['last_seen_at']}",
            "date": indexed["indexed_at"], "source": "filesystem catalog", "confidence": 5.0,
            "path": target,
        })
    if activity and activity["event_count"]:
        evidence.append({
            "kind": "activity", "label": f"{activity['event_count']} observed activity events",
            "detail": "Used with " + ", ".join(item["name"] for item in apps[:3]),
            "date": activity["last_seen"], "source": "activity collector", "confidence": 4.5,
            "path": target,
        })

    sentences = []
    if project:
        sentences.append(f"This appears to be part of {project}.")
    elif project_root:
        sentences.append(f"This lives inside the {project_root.name} project.")
    elif linked_bucket:
        sentences.append(f"This was captured from {linked_bucket}.")
    else:
        sentences.append("LIST knows this as an ordinary Mac file; no project has been assigned yet.")
    if latest:
        when = (latest["saved_at"] or "")[:10]
        why = (latest["why"] or "").strip()
        if why.lower().startswith("captured for "):
            why = why[len("captured for "):]
            sentences.append(f"It was captured on {when} for {why.rstrip('.')}.")
        elif why.lower().startswith("to "):
            sentences.append(f"It was captured on {when} {why.rstrip('.').lower()}.")
        else:
            sentences.append(
                f"It was captured on {when}" + (f" because {why.rstrip('.')}" if why else "") + "."
            )
    if activity and activity["event_count"]:
        sentences.append(
            f"The computer last observed it on {(activity['last_seen'] or '')[:10]}"
            + (f" in {', '.join(item['name'] for item in apps[:3])}" if apps else "") + "."
        )
    if related:
        sentences.append(f"It has {len(related)} evidence-backed related file{'s' if len(related) != 1 else ''}.")

    return {
        "file_path": target,
        "exists": path.exists(),
        "explanation": " ".join(sentences),
        "project": project or (project_root.name if project_root else None),
        "project_path": str(project_root) if project_root else None,
        "day": (latest["saved_at"] or "")[:10] if latest else None,
        "first_seen": (
            activity["first_seen"] if activity and activity["first_seen"]
            else (indexed["indexed_at"] if indexed else None)
        ),
        "last_seen": (
            activity["last_seen"] if activity and activity["last_seen"]
            else (indexed["last_seen_at"] if indexed else None)
        ),
        "apps": apps,
        "topics": [
            row["label"] for row in relation_rows if row["node_type"] == "topic"
        ],
        "people": [
            row["label"] for row in relation_rows if row["node_type"] == "person"
        ],
        "related": related[:12],
        "evidence": evidence,
    }
