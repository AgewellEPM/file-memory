#!/usr/bin/env python3
from __future__ import annotations

"""Memory-graph nodes and typed relations over the file_memory database.

Split from the former ``file_memory_storage`` monolith without behavior
change.  This module creates and touches nodes (file / claim / context /
typed), resolves entry references, and writes typed relations between nodes
and between entries.

Transaction discipline: nothing in this module commits or rolls back.  The
caller owns the transaction so that an entry write and its graph writes land
together -- see ``remember_file`` and ``migrate_file_path`` in
``file_memory_storage``.
"""

import sqlite3
from pathlib import Path
from typing import Optional

from file_memory_config import iso_now
from file_memory_scoring import (
    DEFAULT_TEMPERATURE, MAX_TEMPERATURE, MIN_TEMPERATURE,
    VALID_RELATIONS,
    _coalesce_temp, _normalize_relation, _clamp_confidence,
)


def _ensure_file_node(conn: sqlite3.Connection, path: Path, now: str) -> int:
    row = conn.execute(
        """
        SELECT id
        FROM memory_nodes
        WHERE status='active' AND node_type='file' AND file_path=?
        LIMIT 1
        """,
        (str(path),),
    ).fetchone()
    if row is not None:
        touch_node(conn, int(row["id"]), bump=0.15)
        return int(row["id"])

    parent = str(path.parent)
    normalized_label = path.name or path.stem or str(path)
    conn.execute(
        """
        INSERT INTO memory_nodes(
            node_type, label, detail, file_path, confidence, temperature, touch_count,
            last_touched, created_at, updated_at, status
        )
        VALUES('file', ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')
        """,
        (
            normalized_label,
            f"file:{parent}",
            str(path),
            _coalesce_temp(DEFAULT_TEMPERATURE),
            3.0,
            1,
            now,
            now,
            now,
        ),
    )
    return int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def _ensure_claim_node(
    conn: sqlite3.Connection,
    entry_id: int,
    path: Path,
    summary: str,
    why: str,
    linked_to: str,
    origin: str,
    tags: str,
    notes: str,
    importance: int,
    now: str,
) -> int:
    existing = conn.execute(
        """
        SELECT id
        FROM memory_nodes
        WHERE node_type='claim' AND entry_id=?
        LIMIT 1
        """,
        (entry_id,),
    ).fetchone()
    if existing is not None:
        conn.execute(
            """
            UPDATE memory_nodes
            SET
                label=?,
                detail=?,
                file_path=?,
                relation_context=?,
                confidence=?,
                status='active',
                updated_at=?
            WHERE id=?
            """,
            (
                summary,
                _build_claim_detail(summary, why, linked_to, origin, tags, notes),
                str(path),
                _build_claim_context(linked_to, origin),
                _coalesce_temp(float(importance)),
                now,
                existing["id"],
            ),
        )
        touch_node(conn, int(existing["id"]), bump=0.2)
        return int(existing["id"])

    conn.execute(
        """
        INSERT INTO memory_nodes(
            entry_id, node_type, label, detail, file_path, relation_context, confidence,
            temperature, touch_count, last_touched, created_at, updated_at, status
        )
        VALUES(?, 'claim', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'active')
        """,
        (
            entry_id,
            summary or str(path),
            _build_claim_detail(summary, why, linked_to, origin, tags, notes),
            str(path),
            _build_claim_context(linked_to, origin),
            _coalesce_temp(float(importance)),
            _coalesce_temp(float(importance)),
            1,
            now,
            now,
            now,
        ),
    )
    return int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def _ensure_context_node(conn: sqlite3.Connection, label: str, now: str) -> Optional[int]:
    clean = (label or "").strip()
    if not clean:
        return None
    row = conn.execute(
        """
        SELECT id
        FROM memory_nodes
        WHERE status='active' AND node_type='context' AND lower(label)=lower(?)
        LIMIT 1
        """,
        (clean,),
    ).fetchone()
    if row is not None:
        touch_node(conn, int(row["id"]), bump=0.08)
        return int(row["id"])

    conn.execute(
        """
        INSERT INTO memory_nodes(
            node_type, label, detail, confidence, temperature, touch_count, last_touched,
            created_at, updated_at, status
        )
        VALUES('context', ?, ?, ?, ?, ?, ?, ?, ?, 'active')
        """,
        (
            clean,
            f"context:{clean}",
            3.0,
            3.0,
            1,
            now,
            now,
            now,
        ),
    )
    return int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def ensure_typed_node(
    conn: sqlite3.Connection,
    node_type: str,
    label: str,
    *,
    detail: str = "",
    now: Optional[str] = None,
) -> Optional[int]:
    """Return one canonical semantic node for a human-facing facet."""
    clean = " ".join((label or "").strip().split())
    if not clean:
        return None
    timestamp = now or iso_now()
    row = conn.execute(
        """
        SELECT id, detail FROM memory_nodes
        WHERE status='active' AND node_type=? AND lower(label)=lower(?)
        LIMIT 1
        """,
        (node_type, clean),
    ).fetchone()
    if row is not None:
        # Synchronizing read models must be idempotent: opening Topics or
        # asking for an explanation is not itself evidence that a topic grew
        # warmer. Only update when richer descriptive metadata actually
        # arrived.
        if detail and detail != (row["detail"] or ""):
            conn.execute(
                "UPDATE memory_nodes SET updated_at=?, detail=? WHERE id=?",
                (timestamp, detail, row["id"]),
            )
        return int(row["id"])
    conn.execute(
        """
        INSERT INTO memory_nodes(
            node_type, label, detail, confidence, temperature, touch_count,
            last_touched, created_at, updated_at, status
        ) VALUES(?, ?, ?, 3.0, 3.0, 1, ?, ?, ?, 'active')
        """,
        (node_type, clean, detail or f"{node_type}:{clean}", timestamp, timestamp, timestamp),
    )
    return int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def link_entry_semantics(
    conn: sqlite3.Connection,
    *,
    claim_node_id: int,
    path: Path,
    linked_to: str,
    tags: str,
    saved_at: str,
) -> None:
    """Project/day/topic/person/conversation all become graph relationships."""
    day_label = (saved_at or "")[:10]
    day_node = ensure_typed_node(conn, "day", day_label, detail=f"day:{day_label}")
    if day_node:
        add_relation(conn, claim_node_id, day_node, "captured_on", evidence="entry timestamp")

    project = (linked_to or "").strip()
    if project:
        project_node = ensure_typed_node(
            conn, "project", project, detail=f"project:{project}"
        )
        if project_node:
            add_relation(
                conn, claim_node_id, project_node, "belongs_to",
                evidence="entry linked_to metadata",
            )

    raw_tags = [part.strip() for part in (tags or "").split(",") if part.strip()]
    for raw in raw_tags:
        lower = raw.lower()
        if lower.startswith(("person:", "people:")):
            person = raw.split(":", 1)[1].strip()
            person_node = ensure_typed_node(conn, "person", person, detail=f"person:{person}")
            if person_node:
                add_relation(
                    conn, claim_node_id, person_node, "involves",
                    evidence=f"explicit tag: {raw}",
                )
            continue
        if lower in {"png", "jpg", "jpeg", "image", "file", "screenshot", "note", "conversation"}:
            continue
        topic_node = ensure_typed_node(conn, "topic", raw, detail=f"topic:{raw}")
        if topic_node:
            add_relation(
                conn, claim_node_id, topic_node, "has_topic",
                evidence=f"entry tag: {raw}",
            )

    if any(tag.lower() == "conversation" for tag in raw_tags):
        conversation_node = ensure_typed_node(
            conn, "conversation", path.stem,
            detail=f"conversation:{path}",
        )
        if conversation_node:
            add_relation(
                conn, claim_node_id, conversation_node, "discussed_in",
                evidence="conversation capture",
            )


def _build_claim_detail(
    summary: str,
    why: str,
    linked_to: str,
    origin: str,
    tags: str,
    notes: str,
) -> str:
    parts = [
        f"summary: {summary}",
        f"why: {why}",
        f"linked_to: {linked_to}",
        f"origin: {origin}",
        f"tags: {tags}",
    ]
    if notes:
        parts.append(f"notes: {notes}")
    return " | ".join(part for part in parts if part)


def _build_claim_context(linked_to: str, origin: str) -> str:
    linked = linked_to.strip() if linked_to else ""
    origin_value = origin.strip() if origin else ""
    if linked and origin_value:
        return f"{linked} -> {origin_value}"
    if linked:
        return linked
    return origin_value


def touch_node(conn: sqlite3.Connection, node_id: int, bump: float = 0.2) -> None:
    row = conn.execute(
        """
        SELECT id, temperature, touch_count
        FROM memory_nodes
        WHERE id = ? AND status='active'
        """,
        (node_id,),
    ).fetchone()
    if not row:
        return

    now = iso_now()
    touches = int(row["touch_count"] or 0) + 1
    temperature = _coalesce_temp(row["temperature"]) + bump + 0.05 * min(0.8, touches / 40.0)
    temperature = min(MAX_TEMPERATURE, max(MIN_TEMPERATURE, temperature))
    conn.execute(
        """
        UPDATE memory_nodes
        SET temperature=?, touch_count=?, last_touched=?, updated_at=?
        WHERE id=?
        """,
        (temperature, touches, now, now, node_id),
    )


def _row_to_node_lookup(conn: sqlite3.Connection, node_id: int) -> Optional[sqlite3.Row]:
    return conn.execute(
        """
        SELECT * FROM memory_nodes WHERE id = ?
        """,
        (node_id,),
    ).fetchone()


def _claim_node_for_entry(conn: sqlite3.Connection, entry_id: int, *, include_inactive: bool = False) -> Optional[sqlite3.Row]:
    status_filter = "" if include_inactive else "AND status='active'"
    return conn.execute(
        f"""
        SELECT *
        FROM memory_nodes
        WHERE node_type='claim' AND entry_id=?
        {status_filter}
        LIMIT 1
        """,
        (entry_id,),
    ).fetchone()


def resolve_entry_reference(conn: sqlite3.Connection, reference: str) -> int:
    candidate = (reference or "").strip()
    if not candidate:
        raise ValueError("empty reference")

    try:
        entry_id = int(candidate)
    except ValueError:
        entry_id = None

    if entry_id is not None:
        found = conn.execute("SELECT id FROM entries WHERE id = ?", (entry_id,)).fetchone()
        if found:
            return int(found["id"])

    path = str(Path(candidate).expanduser().resolve())
    found = conn.execute(
        """
        SELECT id
        FROM entries
        WHERE file_path = ?
        ORDER BY datetime(saved_at) DESC
        LIMIT 1
        """,
        (path,),
    ).fetchone()
    if found is not None:
        return int(found["id"])

    raise ValueError(f"No entry found for reference: {reference}")


def add_relation(
    conn: sqlite3.Connection,
    from_node: int,
    to_node: int,
    relation: str,
    *,
    confidence: float = 3.0,
    evidence: str = "",
) -> int:
    now = iso_now()
    relation = _normalize_relation(relation)
    if relation not in VALID_RELATIONS:
        raise ValueError(f"Unsupported relation '{relation}'")
    if from_node == to_node:
        raise ValueError("Cannot relate a node to itself")

    if not _row_to_node_lookup(conn, from_node) or not _row_to_node_lookup(conn, to_node):
        raise ValueError("Invalid node reference for relation")

    existing = conn.execute(
        """
        SELECT id, confidence, evidence
        FROM memory_relations
        WHERE from_node = ? AND to_node = ? AND relation = ? AND status='active'
        LIMIT 1
        """,
        (from_node, to_node, relation),
    ).fetchone()

    confidence = _clamp_confidence(confidence)

    if existing is not None:
        prior = _clamp_confidence(existing["confidence"])
        merged = round((prior + confidence) / 2.0, 3)
        merged_evidence = str(existing["evidence"] or "")
        if evidence:
            evidence_lines = {line.strip() for line in merged_evidence.splitlines() if line.strip()}
            if evidence.strip() in evidence_lines:
                pass
            elif merged_evidence:
                merged_evidence = f"{merged_evidence}\n{evidence}"
            else:
                merged_evidence = evidence
        if abs(merged - prior) < 0.0001 and merged_evidence == str(existing["evidence"] or ""):
            return int(existing["id"])
        conn.execute(
            """
            UPDATE memory_relations
            SET confidence=?, evidence=?, updated_at=?
            WHERE id=?
            """,
            (merged, merged_evidence, now, existing["id"]),
        )
        return int(existing["id"])

    conn.execute(
        """
        INSERT INTO memory_relations(from_node, to_node, relation, confidence, evidence, created_at, updated_at, status)
        VALUES(?, ?, ?, ?, ?, ?, ?, 'active')
        """,
        (from_node, to_node, relation, confidence, evidence, now, now),
    )
    return int(conn.execute("SELECT last_insert_rowid()").fetchone()[0])


def _set_node_status(conn: sqlite3.Connection, node_id: int, status: str) -> None:
    conn.execute(
        """
        UPDATE memory_nodes
        SET status=?, updated_at=?
        WHERE id=?
        """,
        (status, iso_now(), node_id),
    )


def add_entry_relation(
    conn: sqlite3.Connection,
    from_reference: str,
    to_reference: str,
    relation: str,
    *,
    confidence: float = 3.0,
    evidence: str = "",
) -> int:
    from_entry = resolve_entry_reference(conn, from_reference)
    to_entry = resolve_entry_reference(conn, to_reference)
    if from_entry == to_entry:
        raise ValueError("source and target reference are the same")

    # Allow relationships to historical/inactive claims so a complete memory graph
    # can be maintained across revisions and contradictions.
    from_node = _claim_node_for_entry(conn, from_entry, include_inactive=True)
    to_node = _claim_node_for_entry(conn, to_entry, include_inactive=True)
    if not from_node or not to_node:
        raise ValueError("Could not resolve active claim nodes for one or more references")

    normalized = _normalize_relation(relation)
    relation_id = add_relation(
        conn,
        int(from_node["id"]),
        int(to_node["id"]),
        normalized,
        confidence=confidence,
        evidence=evidence,
    )

    if normalized == "supersedes":
        _set_node_status(conn, int(to_node["id"]), "superseded")
    if normalized == "contradicts":
        _set_node_status(conn, int(to_node["id"]), "questioned")

    touch_node(conn, int(from_node["id"]), bump=0.2)
    touch_node(conn, int(to_node["id"]), bump=0.2)
    return relation_id


def get_entry_relations(conn: sqlite3.Connection, reference: str) -> list[sqlite3.Row]:
    entry_id = resolve_entry_reference(conn, reference)
    claim_node = _claim_node_for_entry(conn, entry_id, include_inactive=True)
    if not claim_node:
        raise ValueError(f"No active claim node for entry {entry_id}")

    rows = conn.execute(
        """
        SELECT
            r.id,
            r.from_node,
            r.to_node,
            r.relation,
            r.confidence,
            r.evidence,
            r.created_at,
            r.updated_at,
            fn.label AS from_label,
            fn.file_path AS from_file,
            fn.status AS from_status,
            tn.label AS to_label,
            tn.file_path AS to_file,
            tn.status AS to_status
        FROM memory_relations r
        JOIN memory_nodes fn ON fn.id = r.from_node
        JOIN memory_nodes tn ON tn.id = r.to_node
        WHERE r.status='active'
            AND (r.from_node = ? OR r.to_node = ?)
        ORDER BY datetime(r.updated_at) DESC
        """,
        (claim_node["id"], claim_node["id"]),
    ).fetchall()
    return list(rows)
