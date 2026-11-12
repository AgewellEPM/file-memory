"""First-class notes for List: a real notes table with semantic search.

Notes are their own objects (create / edit / delete / list), not chat entries
with a tag. Each note carries a locally-computed embedding (ollama
``nomic-embed-text``) so "related notes" and note-aware search rank by meaning,
not just shared words.

Design constraints (see file_memory/CLAUDE.md):
  * Target interpreter is /usr/bin/python3 (3.9) with NO third-party deps —
    embeddings talk to ollama over stdlib urllib and cosine similarity is pure
    Python. No numpy.
  * Library functions raise ValueError / FileNotFoundError; the CLI edge
    (``cmd_notes``) converts them to JSON. Nothing here raises SystemExit.
  * Writes are two-phase: the (network) embedding call happens BEFORE any write
    transaction opens, so we never hold the SQLite WAL writer across an ollama
    round-trip and starve the live List.app.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sqlite3
import struct
import time
import urllib.error
import urllib.request
import uuid
from typing import Any, Dict, List, Optional, Tuple

from file_memory_storage import ensure_db

# ---------------------------------------------------------------------------
# Embedding backend (local, ollama)
# ---------------------------------------------------------------------------

EMBED_MODEL = "nomic-embed-text"
EMBED_ENDPOINT = "http://127.0.0.1:11434/api/embeddings"
EMBED_TIMEOUT = 30.0


def embed_text(text: str, *, timeout: float = EMBED_TIMEOUT) -> Optional[List[float]]:
    """Return a local embedding for ``text``, or None if ollama is unreachable.

    A None return is a degraded (not fatal) state: the note is still stored, it
    just won't participate in semantic ranking until re-embedded.
    """
    text = (text or "").strip()
    if not text:
        return None
    payload = json.dumps({"model": EMBED_MODEL, "prompt": text}).encode("utf-8")
    req = urllib.request.Request(
        EMBED_ENDPOINT, data=payload, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, ValueError, OSError):
        return None
    vec = data.get("embedding")
    if not isinstance(vec, list) or not vec:
        return None
    try:
        return [float(x) for x in vec]
    except (TypeError, ValueError):
        return None


def _pack_vec(vec: List[float]) -> bytes:
    return struct.pack("<%df" % len(vec), *vec)


def _unpack_vec(blob: bytes, dim: int) -> List[float]:
    return list(struct.unpack("<%df" % dim, blob))


def _cosine(a: List[float], b: List[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = 0.0
    na = 0.0
    nb = 0.0
    for x, y in zip(a, b):
        dot += x * y
        na += x * x
        nb += y * y
    if na <= 0.0 or nb <= 0.0:
        return 0.0
    return dot / math.sqrt(na * nb)


def _embeddable_text(title: str, body: str) -> str:
    return "\n".join(p for p in ((title or "").strip(), (body or "").strip()) if p)


def _source_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# Schema
# ---------------------------------------------------------------------------


def ensure_notes_schema(conn: sqlite3.Connection) -> None:
    """Create the notes + note_embeddings tables if they don't yet exist."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS notes (
            id         TEXT PRIMARY KEY,
            title      TEXT NOT NULL DEFAULT '',
            body       TEXT NOT NULL DEFAULT '',
            tags       TEXT NOT NULL DEFAULT '',
            pinned     INTEGER NOT NULL DEFAULT 0,
            archived   INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS note_embeddings (
            note_id     TEXT PRIMARY KEY REFERENCES notes(id) ON DELETE CASCADE,
            model       TEXT NOT NULL,
            dim         INTEGER NOT NULL,
            vec         BLOB NOT NULL,
            source_hash TEXT NOT NULL,
            updated_at  TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_notes_updated ON notes(updated_at DESC);
        CREATE INDEX IF NOT EXISTS idx_notes_archived ON notes(archived);
        """
    )
    conn.commit()


# ---------------------------------------------------------------------------
# Row helpers
# ---------------------------------------------------------------------------


def _note_to_dict(row: sqlite3.Row, *, score: Optional[float] = None) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "id": row["id"],
        "title": row["title"],
        "body": row["body"],
        "tags": row["tags"],
        "pinned": bool(row["pinned"]),
        "archived": bool(row["archived"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
    }
    if score is not None:
        out["score"] = round(float(score), 6)
    return out


def _now() -> str:
    # Local time, ISO-ish, seconds resolution — matches the rest of the store.
    return time.strftime("%Y-%m-%dT%H:%M:%S")


# ---------------------------------------------------------------------------
# Embedding persistence (writer phase only — call AFTER embed_text)
# ---------------------------------------------------------------------------


def _store_embedding(
    conn: sqlite3.Connection, note_id: str, vec: List[float], source_hash: str
) -> None:
    conn.execute(
        """
        INSERT INTO note_embeddings(note_id, model, dim, vec, source_hash, updated_at)
        VALUES(?,?,?,?,?,?)
        ON CONFLICT(note_id) DO UPDATE SET
            model=excluded.model, dim=excluded.dim, vec=excluded.vec,
            source_hash=excluded.source_hash, updated_at=excluded.updated_at
        """,
        (note_id, EMBED_MODEL, len(vec), _pack_vec(vec), source_hash, _now()),
    )


def _existing_source_hash(conn: sqlite3.Connection, note_id: str) -> Optional[str]:
    row = conn.execute(
        "SELECT source_hash FROM note_embeddings WHERE note_id=?", (note_id,)
    ).fetchone()
    return row["source_hash"] if row else None


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------


def create_note(
    conn: sqlite3.Connection,
    title: str,
    body: str,
    tags: str = "",
    *,
    pinned: bool = False,
) -> Dict[str, Any]:
    title = (title or "").strip()
    body = (body or "").strip()
    if not title and not body:
        raise ValueError("a note needs a title or a body")
    note_id = uuid.uuid4().hex

    # Phase 1: embed (network) BEFORE opening a write transaction.
    embed_src = _embeddable_text(title, body)
    vec = embed_text(embed_src)

    # Phase 2: write.
    now = _now()
    conn.execute(
        "INSERT INTO notes(id, title, body, tags, pinned, archived, created_at, updated_at)"
        " VALUES(?,?,?,?,?,0,?,?)",
        (note_id, title, body, tags.strip(), 1 if pinned else 0, now, now),
    )
    if vec is not None:
        _store_embedding(conn, note_id, vec, _source_hash(embed_src))
    conn.commit()
    result = get_note(conn, note_id)
    result["embedded"] = vec is not None
    return result


def get_note(conn: sqlite3.Connection, note_id: str) -> Dict[str, Any]:
    row = conn.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone()
    if row is None:
        raise FileNotFoundError("no note with id %s" % note_id)
    return _note_to_dict(row)


def list_notes(
    conn: sqlite3.Connection,
    *,
    limit: int = 200,
    include_archived: bool = False,
    day: Optional[str] = None,
) -> List[Dict[str, Any]]:
    clauses: List[str] = []
    params: List[Any] = []
    if not include_archived:
        clauses.append("archived=0")
    if day:
        clauses.append("(substr(created_at,1,10)=? OR substr(updated_at,1,10)=?)")
        params.extend([day, day])
    sql = "SELECT * FROM notes"
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    # Pinned first, then most-recently-updated.
    sql += " ORDER BY pinned DESC, updated_at DESC LIMIT ?"
    params.append(max(1, int(limit)))
    rows = conn.execute(sql, params).fetchall()
    return [_note_to_dict(r) for r in rows]


def update_note(
    conn: sqlite3.Connection,
    note_id: str,
    *,
    title: Optional[str] = None,
    body: Optional[str] = None,
    tags: Optional[str] = None,
    pinned: Optional[bool] = None,
    archived: Optional[bool] = None,
) -> Dict[str, Any]:
    current = conn.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone()
    if current is None:
        raise FileNotFoundError("no note with id %s" % note_id)

    new_title = current["title"] if title is None else title.strip()
    new_body = current["body"] if body is None else body.strip()
    if not new_title and not new_body:
        raise ValueError("a note needs a title or a body")
    new_tags = current["tags"] if tags is None else tags.strip()
    new_pinned = current["pinned"] if pinned is None else (1 if pinned else 0)
    new_archived = current["archived"] if archived is None else (1 if archived else 0)

    # Phase 1: re-embed only if the embeddable text actually changed.
    embed_src = _embeddable_text(new_title, new_body)
    new_hash = _source_hash(embed_src)
    text_changed = new_hash != _existing_source_hash(conn, note_id)
    vec = embed_text(embed_src) if text_changed else None

    # Phase 2: write.
    conn.execute(
        "UPDATE notes SET title=?, body=?, tags=?, pinned=?, archived=?, updated_at=?"
        " WHERE id=?",
        (new_title, new_body, new_tags, new_pinned, new_archived, _now(), note_id),
    )
    if vec is not None:
        _store_embedding(conn, note_id, vec, new_hash)
    elif text_changed:
        # The text changed but re-embedding failed (ollama down). Drop the stale
        # vector so search can't rank this note by its old, now-wrong text; the
        # note falls back to keyword matching until reembed_missing() runs.
        conn.execute("DELETE FROM note_embeddings WHERE note_id=?", (note_id,))
    conn.commit()
    return get_note(conn, note_id)


def delete_note(conn: sqlite3.Connection, note_id: str) -> None:
    cur = conn.execute("DELETE FROM notes WHERE id=?", (note_id,))
    # FK cascade removes the embedding row.
    conn.execute("DELETE FROM note_embeddings WHERE note_id=?", (note_id,))
    conn.commit()
    if cur.rowcount == 0:
        raise FileNotFoundError("no note with id %s" % note_id)


# ---------------------------------------------------------------------------
# Semantic search
# ---------------------------------------------------------------------------


def _load_embeddings(
    conn: sqlite3.Connection, *, include_archived: bool = False,
    day: Optional[str] = None,
) -> List[Tuple[str, List[float]]]:
    sql = (
        "SELECT e.note_id AS note_id, e.dim AS dim, e.vec AS vec "
        "FROM note_embeddings e JOIN notes n ON n.id = e.note_id"
    )
    clauses: List[str] = []
    params: List[Any] = []
    if not include_archived:
        clauses.append("n.archived = 0")
    if day:
        clauses.append("(substr(n.created_at,1,10)=? OR substr(n.updated_at,1,10)=?)")
        params.extend([day, day])
    if clauses:
        sql += " WHERE " + " AND ".join(clauses)
    out: List[Tuple[str, List[float]]] = []
    for row in conn.execute(sql, params).fetchall():
        dim = row["dim"]
        blob = row["vec"]
        # A corrupt/truncated blob must degrade gracefully, not crash search.
        if not isinstance(blob, (bytes, bytearray)) or not isinstance(dim, int) \
                or dim <= 0 or len(blob) != dim * 4:
            continue
        out.append((row["note_id"], _unpack_vec(blob, dim)))
    return out


def _rank(
    conn: sqlite3.Connection,
    query_vec: List[float],
    *,
    k: int,
    include_archived: bool,
    exclude_id: Optional[str] = None,
    day: Optional[str] = None,
) -> List[Dict[str, Any]]:
    scored: List[Tuple[float, str]] = []
    for note_id, vec in _load_embeddings(
        conn, include_archived=include_archived, day=day
    ):
        if exclude_id is not None and note_id == exclude_id:
            continue
        scored.append((_cosine(query_vec, vec), note_id))
    scored.sort(key=lambda t: t[0], reverse=True)
    results: List[Dict[str, Any]] = []
    for score, note_id in scored[: max(1, int(k))]:
        row = conn.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone()
        if row is not None:
            results.append(_note_to_dict(row, score=score))
    return results


def related_notes(
    conn: sqlite3.Connection, note_id: str, *, k: int = 6,
    day: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Notes most similar in meaning to ``note_id`` (excludes the note itself)."""
    row = conn.execute(
        "SELECT dim, vec FROM note_embeddings WHERE note_id=?", (note_id,)
    ).fetchone()
    if row is None:
        # No embedding for this note (ollama was down at write time) — fall back
        # to a text search over its own body so the panel is never empty-by-bug.
        note = conn.execute("SELECT * FROM notes WHERE id=?", (note_id,)).fetchone()
        if note is None:
            raise FileNotFoundError("no note with id %s" % note_id)
        return _text_search(conn, note["title"] + " " + note["body"], k=k,
                            include_archived=False, exclude_id=note_id, day=day)
    query_vec = _unpack_vec(row["vec"], row["dim"])
    return _rank(
        conn, query_vec, k=k, include_archived=False,
        exclude_id=note_id, day=day,
    )


def semantic_search(
    conn: sqlite3.Connection,
    query: str,
    *,
    k: int = 12,
    include_archived: bool = False,
    day: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Rank notes by meaning against a free-text query.

    Falls back to keyword search if ollama is unreachable, so search always
    returns something usable offline.
    """
    query = (query or "").strip()
    if not query:
        return list_notes(
            conn, limit=k, include_archived=include_archived, day=day
        )
    query_vec = embed_text(query)
    if query_vec is None:
        return _text_search(
            conn, query, k=k, include_archived=include_archived, day=day
        )
    ranked = _rank(
        conn, query_vec, k=k, include_archived=include_archived, day=day
    )
    # Notes with no embedding row (created while ollama was down) are invisible
    # to _rank. Fold in keyword matches for those so they are never lost.
    ranked = _merge_unembedded(
        conn, ranked, query, k=k, include_archived=include_archived, day=day
    )
    if ranked:
        return ranked[:k]
    # Nothing embedded and nothing keyword-matched — degrade to text.
    return _text_search(
        conn, query, k=k, include_archived=include_archived, day=day
    )


def _valid_embedding_ids(
    conn: sqlite3.Connection, *, include_archived: bool,
    day: Optional[str] = None,
) -> set:
    """Ids of notes with a USABLE embedding (corrupt blobs don't count)."""
    return {
        note_id for note_id, _ in _load_embeddings(
            conn, include_archived=include_archived, day=day
        )
    }


def _merge_unembedded(
    conn: sqlite3.Connection,
    ranked: List[Dict[str, Any]],
    query: str,
    *,
    k: int,
    include_archived: bool,
    day: Optional[str] = None,
) -> List[Dict[str, Any]]:
    """Append keyword matches for notes that have no usable embedding.

    "Usable" excludes corrupt/truncated vectors, so a note whose embedding blob
    is malformed is still reachable by keyword even when other notes rank.
    """
    have = _valid_embedding_ids(
        conn, include_archived=include_archived, day=day
    )
    ranked_ids = {n["id"] for n in ranked}
    extras = [
        n
        for n in _text_search(
            conn, query, k=k, include_archived=include_archived, day=day
        )
        if n["id"] not in have and n["id"] not in ranked_ids
    ]
    return ranked + extras


def _text_search(
    conn: sqlite3.Connection,
    query: str,
    *,
    k: int,
    include_archived: bool,
    exclude_id: Optional[str] = None,
    day: Optional[str] = None,
) -> List[Dict[str, Any]]:
    tokens = [t for t in query.lower().split() if t]
    if not tokens:
        return []
    clauses = []
    params: List[Any] = []
    for tok in tokens:
        clauses.append("(LOWER(title) LIKE ? OR LOWER(body) LIKE ? OR LOWER(tags) LIKE ?)")
        like = "%" + tok + "%"
        params.extend([like, like, like])
    sql = "SELECT * FROM notes WHERE (" + " OR ".join(clauses) + ")"
    if not include_archived:
        sql += " AND archived=0"
    if day:
        sql += " AND (substr(created_at,1,10)=? OR substr(updated_at,1,10)=?)"
        params.extend([day, day])
    if exclude_id is not None:
        sql += " AND id != ?"
        params.append(exclude_id)
    sql += " ORDER BY pinned DESC, updated_at DESC LIMIT ?"
    params.append(max(1, int(k)))
    rows = conn.execute(sql, params).fetchall()
    return [_note_to_dict(r) for r in rows]


def reembed_missing(conn: sqlite3.Connection) -> int:
    """Backfill embeddings for notes that lack a current one. Returns count done."""
    done = 0
    rows = conn.execute("SELECT id, title, body FROM notes WHERE archived=0").fetchall()
    for row in rows:
        embed_src = _embeddable_text(row["title"], row["body"])
        new_hash = _source_hash(embed_src)
        if new_hash == _existing_source_hash(conn, row["id"]):
            continue
        vec = embed_text(embed_src)
        if vec is None:
            continue
        _store_embedding(conn, row["id"], vec, new_hash)
        conn.commit()
        done += 1
    return done


# ---------------------------------------------------------------------------
# Chat context (global chat, notes as context)
# ---------------------------------------------------------------------------


# Minimum cosine similarity for a note to be worth injecting into chat. Below
# this, semantic search is just returning the least-irrelevant of a small set;
# injecting it is noise. Keyword-fallback hits (no score) are already relevant.
# Calibrated for nomic-embed-text, whose unrelated-text baseline sits ~0.35-0.43
# while genuine topical matches land ~0.6+.
NOTES_CONTEXT_MIN_SCORE = 0.55


def notes_context_for(
    conn: sqlite3.Connection, message: str, *, limit: int = 4,
    day: Optional[str] = None,
) -> str:
    """A compact context block of notes relevant to ``message`` for chat.

    Returns "" when there are no notes or nothing relevant, so callers can skip
    injection cleanly.
    """
    try:
        ensure_notes_schema(conn)
        hits = semantic_search(
            conn, message, k=limit, include_archived=False, day=day
        )
    except sqlite3.Error:
        return ""
    # Drop weakly-related semantic hits; keep keyword-fallback hits (no score).
    hits = [h for h in hits
            if "score" not in h or h["score"] >= NOTES_CONTEXT_MIN_SCORE]
    if not hits:
        return ""
    lines: List[str] = []
    for note in hits:
        # Flatten + cap BOTH title and body so a note can't break the bullet
        # structure or bloat the prompt with newlines / control tokens.
        title = note["title"].replace("\n", " ").strip() or "(untitled)"
        if len(title) > 120:
            title = title[:117] + "…"
        body = note["body"].replace("\n", " ").strip()
        if len(body) > 280:
            body = body[:277] + "…"
        lines.append("- %s: %s" % (title, body) if body else "- %s" % title)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI edge — JSON only, never raises SystemExit
# ---------------------------------------------------------------------------


def _emit(obj: Any) -> None:
    print(json.dumps(obj, ensure_ascii=False))


def cmd_notes(args: argparse.Namespace) -> None:
    action = args.action
    conn = None
    try:
        conn = ensure_db()
        ensure_notes_schema(conn)
        if action == "create":
            _emit(create_note(conn, args.title or "", args.body or "",
                             tags=args.tags or "", pinned=bool(args.pinned)))
        elif action == "list":
            _emit(list_notes(conn, limit=(args.limit or 200),
                            include_archived=bool(args.archived),
                            day=(getattr(args, "date", None) or None)))
        elif action == "get":
            _emit(get_note(conn, args.id))
        elif action == "update":
            _emit(update_note(
                conn, args.id,
                title=args.title, body=args.body, tags=args.tags,
                pinned=(None if args.pinned is None else bool(args.pinned)),
                archived=(None if args.archived_set is None else bool(args.archived_set)),
            ))
        elif action == "delete":
            delete_note(conn, args.id)
            _emit({"ok": True, "deleted": args.id})
        elif action == "related":
            _emit(related_notes(
                conn, args.id, k=(args.limit or 6),
                day=(getattr(args, "date", None) or None),
            ))
        elif action == "search":
            _emit(semantic_search(conn, args.query or "", k=(args.limit or 12),
                                 include_archived=bool(args.archived),
                                 day=(getattr(args, "date", None) or None)))
        elif action == "reembed":
            _emit({"ok": True, "reembedded": reembed_missing(conn)})
        else:
            _emit({"error": "unknown notes action: %s" % action})
    except FileNotFoundError as exc:
        _rollback(conn)
        _emit({"error": str(exc), "not_found": True})
    except ValueError as exc:
        _rollback(conn)
        _emit({"error": str(exc)})
    except sqlite3.Error as exc:
        _rollback(conn)
        _emit({"error": "database error: %s" % exc})
    finally:
        if conn is not None:
            conn.close()


def _rollback(conn: Optional[sqlite3.Connection]) -> None:
    if conn is None:
        return
    try:
        conn.rollback()
    except sqlite3.Error:
        pass
