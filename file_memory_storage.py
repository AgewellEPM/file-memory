#!/usr/bin/env python3
from __future__ import annotations

"""Entries and files CRUD plus the search layer, and the storage facade.

``file_memory_storage`` was split without behavior change into:

- ``file_memory_storage_schema``  DDL, migrations, ``ensure_db`` / ``open_readonly_db``
- ``file_memory_storage_graph``   memory-graph nodes and typed relations
- ``file_memory_storage``         (this file) entry/file records, search, the facade

Importers keep using ``file_memory_storage`` unchanged: every public name and
the private helpers the test-suite and sibling modules reach are re-exported
below.

Transaction discipline: the graph module never commits.  ``remember_file`` and
``migrate_file_path`` wrap the entry write and its graph writes in a single
try/commit/rollback so the two land together or not at all.
"""

from pathlib import Path
import hashlib
import json
import sqlite3
import subprocess
import sys
import math
from collections import defaultdict, deque
from datetime import datetime
from typing import Optional

from file_memory_config import (
    SearchFilters,
    _metadata_sidecar_path,
    _resolve_base_dir,
    iso_now,
)
from file_memory_search import tokenize
from file_memory_scoring import (
    DECAY_HALF_LIFE_DAYS, DEFAULT_TEMPERATURE, MAX_TEMPERATURE, MIN_TEMPERATURE,
    DECAYED_MIN_TEMPERATURE, NODE_RELATION_WEIGHTS, VALID_RELATIONS,
    _parse_iso, _coalesce_temp, _normalize_relation, _relation_weight,
    _decayed_temperature, _recency_bonus, _text_score, _clamp_confidence,
)
from file_memory_fs_meta import (
    PREVIEW_IMAGE_EXTS, FINDER_TAGS_XATTR, preview_cache_path, ensure_preview_cache,
    _read_finder_tags, publish_finder_tags, xattr_get,
    _load_metadata_sidecar, _write_metadata_sidecar,
)

# Deliberate re-exports (the facade contract); several are unused by this file.
from file_memory_storage_schema import (
    ensure_entries_schema,
    _ensure_node_columns,
    _ensure_relation_columns,
    _ensure_graph_indexes,
    ensure_db,
    open_readonly_db,
    ensure_graph_schema,
)
from file_memory_storage_graph import (
    _ensure_file_node,
    _ensure_claim_node,
    _ensure_context_node,
    ensure_typed_node,
    link_entry_semantics,
    _build_claim_detail,
    _build_claim_context,
    touch_node,
    _row_to_node_lookup,
    _claim_node_for_entry,
    resolve_entry_reference,
    add_relation,
    _set_node_status,
    add_entry_relation,
    get_entry_relations,
)

WALK_MAX_DEPTH = 2


def upsert_file_record(conn: sqlite3.Connection, path: Path, *, indexed_at: Optional[str] = None) -> None:
    stat = path.stat()
    now = indexed_at or iso_now()
    conn.execute(
        """
        INSERT INTO files(file_path, size, inode, mtime, indexed_at, last_seen_at)
        VALUES(?, ?, ?, ?, ?, ?)
        ON CONFLICT(file_path) DO UPDATE SET
            size=excluded.size,
            inode=excluded.inode,
            mtime=excluded.mtime,
            last_seen_at=excluded.last_seen_at
        """,
        (str(path), stat.st_size, stat.st_ino, stat.st_mtime, now, now),
    )


def _entry_matches_filters(row: sqlite3.Row, filters: SearchFilters) -> bool:
    if filters.start is not None:
        parsed = _parse_iso(row["saved_at"])
        if not parsed or parsed < filters.start:
            return False
    if filters.end is not None:
        parsed = _parse_iso(row["saved_at"])
        if not parsed or parsed >= filters.end:
            return False
    if filters.min_importance is not None and (row["importance"] or 0) < filters.min_importance:
        return False
    if filters.max_importance is not None and (row["importance"] or 0) > filters.max_importance:
        return False
    return True


def _claim_entry_ids_for_node(conn: sqlite3.Connection, node_id: int) -> set[int]:
    result: set[int] = set()

    node_row = conn.execute(
        """
        SELECT node_type, entry_id
        FROM memory_nodes
        WHERE id = ? AND status='active'
        """,
        (node_id,),
    ).fetchone()
    if node_row is None:
        return result
    if node_row["node_type"] == "claim" and node_row["entry_id"] is not None:
        result.add(int(node_row["entry_id"]))

    neighbors = conn.execute(
        """
        SELECT n.entry_id
        FROM memory_nodes n
        JOIN memory_relations r
            ON (
                (r.from_node = ? AND r.to_node = n.id) OR
                (r.to_node = ? AND r.from_node = n.id)
            )
        WHERE n.node_type = 'claim' AND n.entry_id IS NOT NULL AND n.status='active' AND r.status='active'
        """,
        (node_id, node_id),
    ).fetchall()
    for row in neighbors:
        result.add(int(row["entry_id"]))

    return result


def _search_nodes_for_terms(
    conn: sqlite3.Connection, terms: list[str], *, limit: int = 80, any_term: bool = False
) -> list[sqlite3.Row]:
    if not terms:
        return []

    clauses: list[str] = []
    args: list[object] = []
    for token in terms:
        like = f"%{token}%"
        clauses.append(
            "("
            "LOWER(COALESCE(label, '')) LIKE ? OR "
            "LOWER(COALESCE(detail, '')) LIKE ? OR "
            "LOWER(COALESCE(relation_context, '')) LIKE ? OR "
            "LOWER(COALESCE(file_path, '')) LIKE ?"
            ")"
        )
        args.extend([like, like, like, like])

    joiner = " OR " if any_term else " AND "
    args.append(limit)
    query = f"""
        SELECT *
        FROM memory_nodes
        WHERE status='active'
          AND ({joiner.join(clauses)})
        ORDER BY datetime(updated_at) DESC
        LIMIT ?
    """
    return conn.execute(query, args).fetchall()


def _adjacent_nodes(conn: sqlite3.Connection, node_id: int) -> list[sqlite3.Row]:
    return conn.execute(
        """
        SELECT
            CASE WHEN from_node = ? THEN to_node ELSE from_node END AS neighbor_id,
            relation,
            confidence
        FROM memory_relations
        WHERE status='active' AND (from_node = ? OR to_node = ?)
        """,
        (node_id, node_id, node_id),
    ).fetchall()


def _collect_graph_entry_scores(
    conn: sqlite3.Connection,
    seed_nodes: dict[int, float],
    *,
    max_depth: int = WALK_MAX_DEPTH,
) -> dict[int, float]:
    if not seed_nodes:
        return {}

    claim_scores: dict[int, float] = defaultdict(float)
    queue: deque[tuple[int, int, float]] = deque()
    visited: dict[int, float] = {}

    for node_id, score in seed_nodes.items():
        queue.append((node_id, 0, score))
        visited[node_id] = score

    while queue:
        node_id, depth, score = queue.popleft()
        if depth >= max_depth:
            continue

        for edge in _adjacent_nodes(conn, node_id):
            neighbor_id = int(edge["neighbor_id"])
            relation = _normalize_relation(edge["relation"] or "")
            relation_weight = _relation_weight(relation)
            if relation_weight == 0:
                continue

            confidence = _clamp_confidence(edge["confidence"] if edge["confidence"] is not None else 3.0)
            propagated = score * relation_weight * (confidence / 5.0) * (0.8 / (depth + 1))
            node = _row_to_node_lookup(conn, neighbor_id)
            if node is None or node["status"] != "active":
                continue

            warmness = 1.0 + _decayed_temperature(node["last_touched"], node["temperature"]) / MAX_TEMPERATURE
            final_score = propagated * warmness

            if node["node_type"] == "claim" and node["entry_id"] is not None:
                weight = 0.4 if relation == "contradicts" else 1.0
                claim_scores[int(node["entry_id"])] += final_score * weight

            if relation == "contradicts":
                final_score *= 0.4

            if neighbor_id not in visited or final_score > visited[neighbor_id]:
                visited[neighbor_id] = final_score
                queue.append((neighbor_id, depth + 1, final_score))
                touch_node(conn, neighbor_id, bump=0.05)

    return claim_scores


def _entry_score(row: sqlite3.Row, terms: list[str]) -> float:
    if not terms:
        return 1.0
    score = 0.0
    score += _text_score(row["summary"] or "", terms, 3.0)
    score += _text_score(row["why"] or "", terms, 2.0)
    score += _text_score(row["linked_to"] or "", terms, 1.6)
    score += _text_score(row["origin"] or "", terms, 1.5)
    score += _text_score(row["tags"] or "", terms, 0.8)
    score += _text_score(row["notes"] or "", terms, 0.8)
    score += _text_score(row["file_path"] or "", terms, 1.0)
    score += _recency_bonus(row["saved_at"])
    return score


def _node_term_score(conn: sqlite3.Connection, node: sqlite3.Row, terms: list[str]) -> float:
    if not terms:
        return 0.0
    score = _text_score(node["label"] or "", terms, 1.6)
    score += _text_score(node["detail"] or "", terms, 1.0)
    score += _text_score(node["relation_context"] or "", terms, 1.2)
    score += _text_score(node["file_path"] or "", terms, 0.6)
    score += _decayed_temperature(node["last_touched"], node["temperature"]) * 0.4
    return score


def _fetch_entries_by_ids(conn: sqlite3.Connection, entry_ids: list[int]) -> list[sqlite3.Row]:
    if not entry_ids:
        return []
    placeholders = ",".join(["?"] * len(entry_ids))
    rows = conn.execute(
        f"""
        SELECT id, file_path, summary, why, linked_to, origin, importance, tags, notes, saved_at
        FROM entries
        WHERE id IN ({placeholders})
        """,
        entry_ids,
    ).fetchall()
    return list(rows)


def _search_entries_sql(conn: sqlite3.Connection, filters: SearchFilters, *, limit: int) -> list[sqlite3.Row]:
    terms = tokenize(filters.query or "", stem=filters.stem_terms)
    clauses = ["1=1"]
    args: list[object] = []

    if terms:
        sub = []
        for token in terms:
            like = f"%{token}%"
            sub.append(
                "("
                "summary LIKE ? OR why LIKE ? OR COALESCE(linked_to, '') LIKE ? OR COALESCE(origin, '') LIKE ? "
                "OR COALESCE(tags, '') LIKE ? OR COALESCE(notes, '') LIKE ? OR file_path LIKE ?"
                ")"
            )
            args.extend([like, like, like, like, like, like, like])
        joiner = " OR " if filters.any_term else " AND "
        clauses.append("(" + joiner.join(sub) + ")")

    if filters.start:
        clauses.append("datetime(saved_at) >= datetime(?)")
        args.append(filters.start.isoformat())
    if filters.end:
        clauses.append("datetime(saved_at) < datetime(?)")
        args.append(filters.end.isoformat())
    if filters.min_importance is not None:
        clauses.append("importance >= ?")
        args.append(filters.min_importance)
    if filters.max_importance is not None:
        clauses.append("importance <= ?")
        args.append(filters.max_importance)

    args.append(limit)
    query = f"""
        SELECT id, file_path, summary, why, linked_to, origin, importance, tags, notes, saved_at
        FROM entries
        WHERE {' AND '.join(clauses)}
        ORDER BY datetime(saved_at) DESC
        LIMIT ?
    """
    return conn.execute(query, args).fetchall()


def remember_file(
    conn: sqlite3.Connection,
    path: Path,
    summary: str,
    why: str,
    linked_to,
    origin,
    importance: int,
    tags: str,
    notes,
    *,
    supersedes: Optional[str] = None,
    contradicts: Optional[str] = None,
    finder_tags: bool = True,
) -> int:
    if not path.exists():
        raise FileNotFoundError(f"Path does not exist: {path}")

    # Interactive callers can hand us None when the user accepts an absent
    # default; a NULL importance would crash the graph layer downstream.
    if importance is None:
        importance = 3

    now = iso_now()
    # Entry + graph writes are one transaction: a failure mid-way (bad
    # supersedes reference, crash in the graph layer) must not leave a
    # committed entry row with no claim node behind.
    try:
        upsert_file_record(conn, path, indexed_at=now)
        cur = conn.execute(
            """
            INSERT INTO entries(file_path, summary, why, linked_to, origin, importance, tags, notes, saved_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (str(path), summary, why, linked_to or "", origin or "", importance, tags, notes or "", now),
        )

        entry_id = int(cur.lastrowid)

        file_node_id = _ensure_file_node(conn, path, now)
        claim_node_id = _ensure_claim_node(
            conn=conn,
            entry_id=entry_id,
            path=path,
            summary=summary,
            why=why,
            linked_to=linked_to or "",
            origin=origin or "",
            tags=tags,
            notes=notes or "",
            importance=importance,
            now=now,
        )

        add_relation(
            conn,
            claim_node_id,
            file_node_id,
            "about",
            confidence=_coalesce_temp(float(importance)),
            evidence="self-link",
        )

        link_node = _ensure_context_node(conn, linked_to or "", now)
        if link_node is not None:
            add_relation(
                conn,
                claim_node_id,
                link_node,
                "supports",
                confidence=3.0,
                evidence="linked_to-context",
            )

        origin_node = _ensure_context_node(conn, origin or "", now)
        if origin_node is not None:
            add_relation(
                conn,
                claim_node_id,
                origin_node,
                "related_to",
                confidence=2.6,
                evidence="origin-context",
            )

        link_entry_semantics(
            conn,
            claim_node_id=claim_node_id,
            path=path,
            linked_to=linked_to or "",
            tags=tags,
            saved_at=now,
        )

        if supersedes:
            add_entry_relation(
                conn,
                str(entry_id),
                supersedes,
                "supersedes",
                confidence=4.2,
                evidence="superseded_by_new_claim",
            )

        if contradicts:
            add_entry_relation(
                conn,
                str(entry_id),
                contradicts,
                "contradicts",
                confidence=4.0,
                evidence="contradiction_claimed",
            )

        touch_node(conn, claim_node_id, bump=0.4)
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    _write_metadata_sidecar(
        path,
        entry_id=entry_id,
        summary=summary,
        why=why,
        linked_to=linked_to or "",
        origin=origin or "",
        importance=importance,
        tags=tags,
        notes=notes or "",
        saved_at=now,
    )
    if finder_tags:
        publish_finder_tags(path, tags)
    # Best effort only: metadata capture must still succeed if an uncommon
    # image codec cannot be rendered by the local macOS image stack.
    ensure_preview_cache(path)
    return entry_id


def migrate_file_path(conn: sqlite3.Connection, old_path: Path, new_path: Path) -> None:
    """Repoint all stored memory at a file's new location after a move.

    Without this, organize orphans every existing entry, files row, graph
    node, and sidecar the moment it relocates a file — the exact history
    this tool exists to keep.
    """
    old_str, new_str = str(old_path), str(new_path)
    if old_str == new_str:
        return

    try:
        # entries.file_path has a FK to files(file_path): the new parent row
        # must exist before children can point at it, and the old parent row
        # can only go once no child references it.
        if new_path.exists():
            upsert_file_record(conn, new_path)
        else:
            conn.execute(
                """
                INSERT INTO files(file_path, size, inode, mtime, indexed_at, last_seen_at)
                SELECT ?, size, inode, mtime, indexed_at, last_seen_at
                FROM files WHERE file_path=?
                ON CONFLICT(file_path) DO NOTHING
                """,
                (new_str, old_str),
            )
        conn.execute("UPDATE entries SET file_path=? WHERE file_path=?", (new_str, old_str))
        now = iso_now()
        # Claim/context nodes carry file_path but are not uniqueness-
        # constrained on it — blanket repoint is safe for them.
        conn.execute(
            "UPDATE memory_nodes SET file_path=?, updated_at=? WHERE file_path=? AND node_type != 'file'",
            (new_str, now, old_str),
        )
        # File nodes ARE unique on (node_type, file_path). If the destination
        # already has one (moving onto a previously tracked path), merge into
        # it instead of violating the index and aborting the migration.
        old_node = conn.execute(
            "SELECT id FROM memory_nodes WHERE node_type='file' AND file_path=? LIMIT 1",
            (old_str,),
        ).fetchone()
        if old_node is not None:
            existing = conn.execute(
                "SELECT id FROM memory_nodes WHERE node_type='file' AND file_path=? AND id != ? LIMIT 1",
                (new_str, old_node["id"]),
            ).fetchone()
            if existing is None:
                conn.execute(
                    "UPDATE memory_nodes SET file_path=?, detail=?, updated_at=? WHERE id=?",
                    (new_str, f"file:{new_path.parent}", now, old_node["id"]),
                )
            else:
                conn.execute(
                    "UPDATE memory_relations SET from_node=?, updated_at=? WHERE from_node=?",
                    (existing["id"], now, old_node["id"]),
                )
                conn.execute(
                    "UPDATE memory_relations SET to_node=?, updated_at=? WHERE to_node=?",
                    (existing["id"], now, old_node["id"]),
                )
                # Repointing can produce degenerate self-relations; drop them.
                conn.execute("DELETE FROM memory_relations WHERE from_node = to_node")
                conn.execute(
                    "UPDATE memory_nodes SET status='superseded', updated_at=? WHERE id=?",
                    (now, old_node["id"]),
                )
                touch_node(conn, int(existing["id"]), bump=0.2)
        conn.execute("DELETE FROM files WHERE file_path=?", (old_str,))
        conn.commit()
    except Exception:
        conn.rollback()
        raise

    # The sidecar is keyed by a hash of the path, so it must be rewritten
    # under the new key. Best effort, loud on failure — DB already migrated.
    old_sidecar = _metadata_sidecar_path(old_path)
    if old_sidecar.exists():
        try:
            with open(old_sidecar, "r", encoding="utf-8") as handle:
                payload = json.load(handle)
            payload["file_path"] = new_str
            new_sidecar = _metadata_sidecar_path(new_path)
            new_sidecar.parent.mkdir(parents=True, exist_ok=True)
            with open(new_sidecar, "w", encoding="utf-8") as handle:
                json.dump(payload, handle, ensure_ascii=False, indent=2)
            old_sidecar.unlink()
        except (OSError, json.JSONDecodeError) as exc:
            print(
                f"[file_memory] WARNING: could not migrate sidecar {old_path} -> {new_path}: {exc}",
                file=sys.stderr,
            )


def migrate_path_tree(conn: sqlite3.Connection, old_path: Path, new_path: Path) -> None:
    """Migrate catalog paths for one file or every remembered child of a folder."""
    # Preserve the spelling already stored in the catalog. In particular,
    # macOS exposes /var through /private/var; resolving one side here would
    # make a legitimate directory move invisible to the SQL prefix query.
    old_path = old_path.expanduser().absolute()
    new_path = new_path.expanduser().absolute()
    prefix = str(old_path).rstrip("/") + "/"
    rows = conn.execute(
        """
        SELECT file_path FROM files
        WHERE file_path=? OR file_path LIKE ? ESCAPE '\\'
        ORDER BY length(file_path) DESC
        """,
        (str(old_path), prefix.replace("%", "\\%").replace("_", "\\_") + "%"),
    ).fetchall()
    mappings: list[tuple[Path, Path]] = []
    for row in rows:
        source = Path(row["file_path"])
        target = new_path if source == old_path else new_path / source.relative_to(old_path)
        mappings.append((source, target))
    for source, target in mappings:
        migrate_file_path(conn, source, target)


def search_entries(conn: sqlite3.Connection, filters: SearchFilters) -> list[sqlite3.Row]:
    terms = tokenize(filters.query or "", stem=filters.stem_terms)
    if not terms:
        return _search_entries_sql(conn, filters, limit=filters.limit)

    initial_limit = max(filters.limit * 6, 40)
    direct_rows = _search_entries_sql(conn, filters, limit=initial_limit)

    scores: dict[int, float] = defaultdict(float)
    seed_nodes: dict[int, float] = {}

    for row in direct_rows:
        # Register the row as a candidate; its _entry_score is added exactly
        # once in the final ranking pass below (previously added twice for
        # direct rows, skewing ranking against graph-derived hits).
        entry_key = int(row["id"])
        scores[entry_key] += 0.0
        claim_node = _claim_node_for_entry(conn, entry_key)
        if claim_node is not None:
            node_score = _node_term_score(conn, claim_node, terms)
            scores[entry_key] += node_score
            touch_node(conn, int(claim_node["id"]), bump=0.1)
            seed_nodes[int(claim_node["id"])] = max(seed_nodes.get(int(claim_node["id"]), 0.0), node_score)

    # Seed with nodes that match query terms directly; this allows recall by context.
    for node in _search_nodes_for_terms(conn, terms, any_term=filters.any_term):
        node_score = _node_term_score(conn, node, terms)
        if node_score <= 0:
            continue
        touch_node(conn, int(node["id"]), bump=0.05)
        for entry_id in _claim_entry_ids_for_node(conn, int(node["id"])):
            scores[int(entry_id)] += node_score
            if node["node_type"] == "claim":
                seed_nodes[int(node["id"])] = max(seed_nodes.get(int(node["id"]), 0.0), node_score)

    related_scores = _collect_graph_entry_scores(conn, seed_nodes)
    for entry_id, bonus in related_scores.items():
        scores[int(entry_id)] += bonus

    # keep only ids that still pass filters (some graph-derived hits may not)
    candidate_ids = sorted(set(scores), key=lambda entry_id: scores[entry_id], reverse=True)
    rows = _fetch_entries_by_ids(conn, candidate_ids)

    row_by_id = {int(r["id"]): r for r in rows}
    final = []
    for entry_id in candidate_ids:
        row = row_by_id.get(entry_id)
        if not row or not _entry_matches_filters(row, filters):
            continue
        final.append((row, scores[entry_id] + _entry_score(row, terms)))

    final.sort(key=lambda pair: (pair[1], pair[0]["saved_at"] or ""), reverse=True)
    ranked_rows = [row for row, _ in final[: filters.limit]]

    for row in ranked_rows:
        claim_node = _claim_node_for_entry(conn, int(row["id"]))
        if claim_node is not None:
            touch_node(conn, int(claim_node["id"]), bump=0.02)

    conn.commit()
    return ranked_rows


def search_files(conn: sqlite3.Connection, filters: SearchFilters) -> list[sqlite3.Row]:
    terms = tokenize(filters.query or "")
    clauses = []
    args: list[object] = []
    if terms:
        sub = []
        for token in terms:
            like = f"%{token}%"
            sub.append("file_path LIKE ?")
            args.append(like)
        clauses.append("(" + " AND ".join(sub) + ")")
    else:
        clauses.append("1=1")

    if filters.start:
        clauses.append("datetime(last_seen_at) >= datetime(?)")
        args.append(filters.start.isoformat())
    if filters.end:
        clauses.append("datetime(last_seen_at) < datetime(?)")
        args.append(filters.end.isoformat())

    query = f"""
        SELECT file_path, last_seen_at, size, indexed_at
        FROM files
        WHERE {' AND '.join(clauses)}
        ORDER BY datetime(last_seen_at) DESC
        LIMIT ?
    """
    args.append(filters.limit)
    return conn.execute(query, args).fetchall()
