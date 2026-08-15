#!/usr/bin/env python3
from __future__ import annotations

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

DECAY_HALF_LIFE_DAYS = 14.0
DEFAULT_TEMPERATURE = 3.0
MAX_TEMPERATURE = 5.0
MIN_TEMPERATURE = 1.0
DECAYED_MIN_TEMPERATURE = 0.6
WALK_MAX_DEPTH = 2

PREVIEW_IMAGE_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".heic", ".webp", ".tiff", ".bmp", ".avif",
}


def preview_cache_path(path: Path) -> Path:
    """Stable, app-readable preview path for a captured image.

    Desktop/Documents TCC access is tied to the code signature on macOS. A
    development rebuild can therefore leave the GUI able to see a catalog row
    but unable to decode the original image. The capture process stores a
    derived thumbnail under List's own data directory so the journal remains
    visual across rebuilds. The digest intentionally includes the source path,
    size, and mtime so replacing an image cannot show a stale preview.
    """
    try:
        stat = path.stat()
        identity = f"{path.resolve()}\0{stat.st_size}\0{stat.st_mtime_ns}"
    except OSError:
        identity = str(path.expanduser())
    digest = hashlib.sha256(identity.encode("utf-8", errors="surrogateescape")).hexdigest()
    return _resolve_base_dir() / "previews" / f"{digest}.png"


def ensure_preview_cache(path: Path) -> Optional[Path]:
    """Create a bounded PNG preview without changing the original file."""
    if path.suffix.lower() not in PREVIEW_IMAGE_EXTS or not path.is_file():
        return None
    target = preview_cache_path(path)
    if target.is_file() and target.stat().st_size > 0:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".pending.png")
    try:
        result = subprocess.run(
            ["/usr/bin/sips", "-s", "format", "png", "-Z", "1200",
             str(path), "--out", str(temporary)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
            check=False,
        )
        if result.returncode == 0 and temporary.is_file() and temporary.stat().st_size > 0:
            temporary.replace(target)
            return target
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        temporary.unlink(missing_ok=True)
    except OSError:
        pass
    return None

NODE_RELATION_WEIGHTS = {
    "supports": 1.25,
    "refines": 1.45,
    "depends_on": 1.05,
    "supersedes": 1.75,
    "about": 0.35,
    "related_to": 0.9,
    "relates_to": 0.7,
    "evidence_for": 1.1,
    "contradicts": -2.75,
    "belongs_to": 1.2,
    # A day is a useful facet but a terrible relevance bridge: otherwise one
    # matching file makes every unrelated file captured that day a search
    # result. Date recall is handled by explicit filters instead.
    "captured_on": 0.0,
    "has_topic": 1.0,
    "involves": 1.15,
    "discussed_in": 1.1,
    "opened_with": 0.75,
    "created_during": 1.0,
    "modified_during": 1.0,
    "derived_from": 1.25,
}

VALID_RELATIONS = set(NODE_RELATION_WEIGHTS.keys())


def _parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _coalesce_temp(value: Optional[float]) -> float:
    if value is None:
        return DEFAULT_TEMPERATURE
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return DEFAULT_TEMPERATURE
    return max(MIN_TEMPERATURE, min(MAX_TEMPERATURE, parsed))


def _normalize_relation(raw: str) -> str:
    return raw.strip().lower().replace("-", "_")


def _relation_weight(raw: str) -> float:
    return NODE_RELATION_WEIGHTS.get(_normalize_relation(raw), 0.35)


def _decayed_temperature(last_touched: Optional[str], temperature: Optional[float]) -> float:
    base = _coalesce_temp(temperature)
    last = _parse_iso(last_touched)
    if last is None:
        return base

    age_days = (datetime.now() - last).total_seconds() / 86400.0
    if age_days <= 0:
        return base

    half_life_factor = math.exp(-age_days / DECAY_HALF_LIFE_DAYS * math.log(2.0))
    return max(DECAYED_MIN_TEMPERATURE, round(base * half_life_factor, 4))


def _recency_bonus(saved_at: Optional[str]) -> float:
    parsed = _parse_iso(saved_at)
    if parsed is None:
        return 0.0
    age_days = (datetime.now() - parsed).total_seconds() / 86400.0
    if age_days <= 0:
        return 1.0
    return max(0.0, 1.0 - age_days / 180.0)


def _text_score(text: str, terms: list[str], weight: float = 1.0) -> float:
    if not text or not terms:
        return 0.0
    lowered = text.lower()
    score = 0.0
    for token in terms:
        if token and token in lowered:
            score += weight
    return score


def ensure_entries_schema(conn: sqlite3.Connection) -> None:
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(entries)").fetchall()}
    if "linked_to" not in existing:
        conn.execute("ALTER TABLE entries ADD COLUMN linked_to TEXT")
    if "origin" not in existing:
        conn.execute("ALTER TABLE entries ADD COLUMN origin TEXT")


def _ensure_node_columns(conn: sqlite3.Connection) -> None:
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(memory_nodes)").fetchall()}
    if not existing:
        return

    migrations = {
        "node_type": "ALTER TABLE memory_nodes ADD COLUMN node_type TEXT NOT NULL DEFAULT 'claim'",
        "label": "ALTER TABLE memory_nodes ADD COLUMN label TEXT",
        "detail": "ALTER TABLE memory_nodes ADD COLUMN detail TEXT",
        "file_path": "ALTER TABLE memory_nodes ADD COLUMN file_path TEXT",
        "relation_context": "ALTER TABLE memory_nodes ADD COLUMN relation_context TEXT",
        "confidence": "ALTER TABLE memory_nodes ADD COLUMN confidence REAL DEFAULT 3.0",
        "temperature": "ALTER TABLE memory_nodes ADD COLUMN temperature REAL DEFAULT 3.0",
        "touch_count": "ALTER TABLE memory_nodes ADD COLUMN touch_count INTEGER DEFAULT 0",
        "last_touched": "ALTER TABLE memory_nodes ADD COLUMN last_touched TEXT",
        "created_at": "ALTER TABLE memory_nodes ADD COLUMN created_at TEXT",
        "updated_at": "ALTER TABLE memory_nodes ADD COLUMN updated_at TEXT",
        "status": "ALTER TABLE memory_nodes ADD COLUMN status TEXT NOT NULL DEFAULT 'active'",
    }

    for column, alter_statement in migrations.items():
        if column not in existing:
            conn.execute(alter_statement)


def _ensure_relation_columns(conn: sqlite3.Connection) -> None:
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(memory_relations)").fetchall()}
    if not existing:
        return

    # Keep relation history resilient across old installs.
    migrations = {
        "confidence": "ALTER TABLE memory_relations ADD COLUMN confidence REAL DEFAULT 3.0",
        "evidence": "ALTER TABLE memory_relations ADD COLUMN evidence TEXT",
        "created_at": "ALTER TABLE memory_relations ADD COLUMN created_at TEXT",
        "updated_at": "ALTER TABLE memory_relations ADD COLUMN updated_at TEXT",
        "status": "ALTER TABLE memory_relations ADD COLUMN status TEXT NOT NULL DEFAULT 'active'",
    }

    for column, alter_statement in migrations.items():
        if column not in existing:
            conn.execute(alter_statement)


def _ensure_graph_indexes(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE INDEX IF NOT EXISTS idx_memory_nodes_entry ON memory_nodes(entry_id);
        CREATE INDEX IF NOT EXISTS idx_memory_nodes_type ON memory_nodes(node_type);
        CREATE INDEX IF NOT EXISTS idx_memory_nodes_file ON memory_nodes(file_path);
        CREATE INDEX IF NOT EXISTS idx_memory_nodes_last_touched ON memory_nodes(last_touched);
        CREATE INDEX IF NOT EXISTS idx_memory_nodes_status ON memory_nodes(status);
        CREATE INDEX IF NOT EXISTS idx_memory_nodes_updated_at ON memory_nodes(updated_at);
        CREATE INDEX IF NOT EXISTS idx_memory_relations_from ON memory_relations(from_node);
        CREATE INDEX IF NOT EXISTS idx_memory_relations_to ON memory_relations(to_node);
        CREATE INDEX IF NOT EXISTS idx_memory_relations_relation ON memory_relations(relation);
        CREATE INDEX IF NOT EXISTS idx_memory_relations_status ON memory_relations(status);
        CREATE UNIQUE INDEX IF NOT EXISTS ux_memory_node_file
            ON memory_nodes(node_type, file_path)
            WHERE node_type = 'file' AND file_path IS NOT NULL;
        CREATE UNIQUE INDEX IF NOT EXISTS ux_memory_node_claim
            ON memory_nodes(entry_id)
            WHERE node_type = 'claim' AND entry_id IS NOT NULL;
        """
    )


def ensure_db() -> sqlite3.Connection:
    base_dir = _resolve_base_dir()
    metadata_db = base_dir / "catalog.sqlite"
    sidecar_dir = base_dir / "metadata_sidecar"
    base_dir.mkdir(parents=True, exist_ok=True)
    sidecar_dir.mkdir(parents=True, exist_ok=True)

    conn = sqlite3.connect(metadata_db)
    conn.row_factory = sqlite3.Row
    # UI, watch, and MCP server run concurrently against this DB — and search
    # paths write (touch_node warmness). WAL lets readers and one writer
    # coexist; busy_timeout rides out short lock contention.
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA busy_timeout=5000")
    conn.executescript(
        """
        PRAGMA foreign_keys = ON;

        CREATE TABLE IF NOT EXISTS files (
            file_path TEXT PRIMARY KEY,
            size INTEGER,
            inode INTEGER,
            mtime REAL,
            indexed_at TEXT NOT NULL,
            last_seen_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS entries (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            file_path TEXT NOT NULL,
            summary TEXT NOT NULL,
            why TEXT,
            linked_to TEXT,
            origin TEXT,
            importance INTEGER DEFAULT 3,
            tags TEXT,
            notes TEXT,
            saved_at TEXT NOT NULL,
            FOREIGN KEY(file_path) REFERENCES files(file_path)
        );

        CREATE INDEX IF NOT EXISTS idx_entries_file_path ON entries(file_path);
        CREATE INDEX IF NOT EXISTS idx_entries_saved_at ON entries(saved_at);
        CREATE INDEX IF NOT EXISTS idx_files_last_seen ON files(last_seen_at);

        CREATE TABLE IF NOT EXISTS memory_nodes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            entry_id INTEGER,
            node_type TEXT NOT NULL DEFAULT 'claim',
            label TEXT NOT NULL,
            detail TEXT,
            file_path TEXT,
            relation_context TEXT,
            confidence REAL DEFAULT 3.0,
            temperature REAL DEFAULT 3.0,
            touch_count INTEGER DEFAULT 0,
            last_touched TEXT NOT NULL,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            FOREIGN KEY(entry_id) REFERENCES entries(id) ON DELETE CASCADE
        );

        CREATE TABLE IF NOT EXISTS activity_sessions (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            app TEXT NOT NULL,
            window_title TEXT,
            doc_path TEXT,
            started_at TEXT NOT NULL,
            ended_at TEXT NOT NULL,
            seconds INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_activity_started ON activity_sessions(started_at);
        CREATE INDEX IF NOT EXISTS idx_activity_doc ON activity_sessions(doc_path);

        CREATE TABLE IF NOT EXISTS activity_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_uuid TEXT NOT NULL UNIQUE,
            source TEXT NOT NULL,
            instance_id TEXT,
            event_type TEXT NOT NULL,
            occurred_at TEXT NOT NULL,
            monotonic_seconds REAL,
            app TEXT,
            bundle_id TEXT,
            process_id INTEGER,
            window_title TEXT,
            doc_path TEXT,
            project_path TEXT,
            volume_path TEXT,
            idle_seconds REAL,
            confidence REAL NOT NULL DEFAULT 1.0,
            inferred INTEGER NOT NULL DEFAULT 0,
            payload TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_activity_events_time
            ON activity_events(occurred_at);
        CREATE INDEX IF NOT EXISTS idx_activity_events_type_time
            ON activity_events(event_type, occurred_at);
        CREATE INDEX IF NOT EXISTS idx_activity_events_project_time
            ON activity_events(project_path, occurred_at);
        CREATE INDEX IF NOT EXISTS idx_activity_events_source_time
            ON activity_events(source, occurred_at);

        CREATE TABLE IF NOT EXISTS activity_heartbeats (
            source TEXT PRIMARY KEY,
            instance_id TEXT,
            collector_version TEXT,
            started_at TEXT NOT NULL,
            observed_at TEXT NOT NULL,
            monotonic_seconds REAL,
            status TEXT NOT NULL,
            permissions TEXT,
            details TEXT,
            dropped_events INTEGER NOT NULL DEFAULT 0
        );

        CREATE TABLE IF NOT EXISTS activity_ingest_state (
            stream_path TEXT PRIMARY KEY,
            byte_offset INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS activity_settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL,
            updated_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS memory_relations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            from_node INTEGER NOT NULL,
            to_node INTEGER NOT NULL,
            relation TEXT NOT NULL,
            confidence REAL DEFAULT 3.0,
            evidence TEXT,
            created_at TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'active',
            FOREIGN KEY(from_node) REFERENCES memory_nodes(id) ON DELETE CASCADE,
            FOREIGN KEY(to_node) REFERENCES memory_nodes(id) ON DELETE CASCADE
        );
        """
    )
    ensure_entries_schema(conn)
    ensure_graph_schema(conn)
    conn.commit()
    return conn


def ensure_graph_schema(conn: sqlite3.Connection) -> None:
    _ensure_node_columns(conn)
    _ensure_relation_columns(conn)

    _ensure_graph_indexes(conn)

    # Ensure there is always a label for existing rows. We can't enforce non-null at
    # this stage when mutating an existing DB, so we normalize null labels in-place.
    conn.execute("UPDATE memory_nodes SET label=COALESCE(label, file_path, 'unnamed-node') WHERE label IS NULL OR label = ''")
    now = iso_now()
    conn.execute("UPDATE memory_nodes SET last_touched=COALESCE(last_touched, ?) WHERE last_touched IS NULL OR last_touched = ''", (now,))
    conn.execute("UPDATE memory_nodes SET created_at=COALESCE(created_at, ?) WHERE created_at IS NULL OR created_at = ''", (now,))
    conn.execute("UPDATE memory_nodes SET updated_at=COALESCE(updated_at, last_touched) WHERE updated_at IS NULL OR updated_at = ''")
    conn.execute("UPDATE memory_nodes SET status=COALESCE(status, 'active') WHERE status IS NULL OR status = ''")
    conn.execute("UPDATE memory_nodes SET temperature=COALESCE(temperature, 3.0) WHERE temperature IS NULL")
    conn.execute("UPDATE memory_nodes SET touch_count=COALESCE(touch_count, 0) WHERE touch_count IS NULL")


FINDER_TAGS_XATTR = "com.apple.metadata:_kMDItemUserTags"


def _read_finder_tags(path: Path) -> list[str]:
    try:
        out = subprocess.run(
            ["xattr", "-px", FINDER_TAGS_XATTR, str(path)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
        ).stdout
        import plistlib

        data = bytes.fromhex("".join(out.split()))
        tags = plistlib.loads(data)
        return [str(t) for t in tags] if isinstance(tags, list) else []
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError, ValueError):
        return []


def publish_finder_tags(path: Path, tags_csv: str) -> bool:
    """Merge our tags into the file's native Finder tags.

    This is the bridge to macOS-native search: Spotlight indexes
    _kMDItemUserTags, so AI-generated tags become findable from Cmd+Space /
    Finder and visible in Get Info. Existing user tags (which may carry
    "Name\\ncolor" suffixes) are preserved; comparison is on the name part,
    case-insensitively. Never raises — capture must not fail over cosmetics.
    """
    new_tags = [t.strip() for t in (tags_csv or "").split(",") if t.strip()]
    if not new_tags:
        return False
    try:
        existing = _read_finder_tags(path)
        seen = {tag.split("\n", 1)[0].lower() for tag in existing}
        merged = existing + [t for t in new_tags if t.lower() not in seen]
        if merged == existing:
            return True

        import plistlib

        blob = plistlib.dumps(merged, fmt=plistlib.FMT_BINARY)
        subprocess.run(
            ["xattr", "-wx", FINDER_TAGS_XATTR, blob.hex(), str(path)],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=5,
        )
        return True
    except (subprocess.CalledProcessError, subprocess.TimeoutExpired, FileNotFoundError, OSError) as exc:
        print(f"[file_memory] WARNING: could not write Finder tags on {path}: {exc}", file=sys.stderr)
        return False


def xattr_get(path: Path, attr: str) -> Optional[str]:
    try:
        out = subprocess.run(
            ["xattr", "-p", attr, str(path)],
            check=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        ).stdout.strip()
        return out if out else None
    except (subprocess.CalledProcessError, FileNotFoundError):
        return None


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


def _load_metadata_sidecar(path: Path) -> Optional[dict]:
    sidecar = _metadata_sidecar_path(path)
    try:
        with open(sidecar, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _write_metadata_sidecar(
    path: Path,
    *,
    entry_id: Optional[int],
    summary: str,
    why: str,
    linked_to: str,
    origin: str,
    importance: int,
    tags: str,
    notes: str,
    saved_at: str,
) -> None:
    sidecar = _metadata_sidecar_path(path)
    payload: dict[str, object] = {
        "file_path": str(path),
        "history": [],
        "updated_at": saved_at,
    }
    if existing := _load_metadata_sidecar(path):
        if isinstance(existing, dict) and existing.get("file_path") == str(path):
            payload = existing
            payload.setdefault("history", [])
            if not isinstance(payload["history"], list):
                payload["history"] = []
        else:
            payload = {
                "file_path": str(path),
                "history": [],
                "updated_at": saved_at,
            }

    history = payload["history"]
    if not isinstance(history, list):
        history = []

    new_entry = {
        "entry_id": entry_id,
        "summary": summary,
        "why": why,
        "linked_to": linked_to,
        "origin": origin,
        "importance": importance,
        "tags": tags,
        "notes": notes,
        "saved_at": saved_at,
    }
    history = [entry for entry in history if isinstance(entry, dict)]
    history.insert(0, new_entry)
    payload["history"] = history[:30]
    payload["updated_at"] = saved_at

    try:
        sidecar.parent.mkdir(parents=True, exist_ok=True)
        with open(sidecar, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
    except OSError as exc:
        # The sidecar is the DB-independent recovery copy — losing it must
        # be visible, not silent. The DB entry itself already committed.
        print(
            f"[file_memory] WARNING: could not write metadata sidecar for {path}: {exc}",
            file=sys.stderr,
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


def _clamp_confidence(raw: Optional[float]) -> float:
    if raw is None:
        return 3.0
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return 3.0
    return max(1.0, min(5.0, value))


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
