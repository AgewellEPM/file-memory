#!/usr/bin/env python3
from __future__ import annotations

"""SQLite schema ownership for the file_memory metadata database.

Split from the former ``file_memory_storage`` monolith without behavior
change.  This module owns every DDL statement and the two connection
factories: ``ensure_db`` (read/write, runs the idempotent migrations) and
``open_readonly_db`` (a URI-mode read-only handle for viewers).  Nothing here
knows about entries, graph nodes, or search -- it only guarantees that the
tables, columns, and indexes those layers expect are present.
"""

import sqlite3

from file_memory_config import _resolve_base_dir, iso_now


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


def open_readonly_db() -> sqlite3.Connection:
    """Open the existing catalog without taking a schema/write transaction.

    Read-only UI commands can run in parallel with the collector and with one
    another.  ``ensure_db`` remains the right entry point for writers and for
    first-run initialization, but it necessarily performs schema migrations.
    """
    metadata_db = _resolve_base_dir() / "catalog.sqlite"
    needs_initialization = not metadata_db.exists()
    if not needs_initialization:
        probe = sqlite3.connect(f"{metadata_db.as_uri()}?mode=ro", uri=True)
        try:
            required = {
                "entries": {"file_path", "saved_at"},
                "memory_nodes": {
                    "id", "entry_id", "node_type", "label", "file_path",
                    "temperature", "updated_at", "status",
                },
                "memory_relations": {"from_node", "to_node", "status"},
                "activity_events": {"doc_path", "occurred_at"},
            }
            for table, columns in required.items():
                present = {
                    row[1] for row in probe.execute(f"PRAGMA table_info({table})")
                }
                if not columns.issubset(present):
                    needs_initialization = True
                    break
        finally:
            probe.close()
    if needs_initialization:
        initializer = ensure_db()
        initializer.close()
    conn = sqlite3.connect(f"{metadata_db.as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    conn.execute("PRAGMA busy_timeout=5000")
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
