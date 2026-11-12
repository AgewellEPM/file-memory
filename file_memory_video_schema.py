#!/usr/bin/env python3
from __future__ import annotations

"""Archive schema, constants, and instant/column helpers for LIST's video lane.

Split from the former ``file_memory_video`` monolith without behavior change.
This is the bottom of the video module stack: it owns the tunable constants,
the ``LocalVisionUnavailable`` signal, the SQLite projection DDL, archive root
resolution, and the small timestamp / JSON-column helpers every sibling
module shares.  It imports no other video module.
"""

import json
import os
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional


VIDEO_SCHEMA_VERSION = 8
BEHAVIOR_PROFILE_SCHEMA_VERSION = 3
SERVICE_LABEL = "com.list.memory.video-archive"
DEFAULT_ARCHIVE = Path("/Volumes/PRO-G40/TinkyStream Archive")
ARCHIVE_ENV = "TINKY_STREAM_ARCHIVE_DIR"
VISION_MODEL_ENV = "LIST_VIDEO_VISION_MODEL"
DEFAULT_VISION_MODEL = "qwen3-vl:4b-instruct"
PYTHON_BIN = "/usr/bin/python3"
PROJECT_DIR = Path(__file__).resolve().parent
MINUTE_SAMPLE_SECONDS = 10
MINUTE_SAMPLE_COUNT = 6
MAX_MODEL_STRING = 1200
CAPTURE_GAP_THRESHOLD_SECONDS = 5.0
_UNCONFIRMED_ACTOR_REASON = (
    "Screen and application-focus evidence cannot establish whether Luke, an automation, "
    "or the operating system caused an action."
)


class LocalVisionUnavailable(RuntimeError):
    """The private local model service is not ready; archive evidence is intact."""


def ensure_video_schema(conn: sqlite3.Connection) -> None:
    """Create the archive-specific projection without growing storage.py."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS video_archives (
            id TEXT PRIMARY KEY,
            video_path TEXT NOT NULL UNIQUE,
            manifest_path TEXT NOT NULL,
            transcript_path TEXT,
            analysis_path TEXT,
            archive_root TEXT NOT NULL,
            started_at TEXT NOT NULL,
            ended_at TEXT NOT NULL,
            local_day TEXT NOT NULL,
            duration_seconds REAL NOT NULL DEFAULT 300,
            frame_count INTEGER NOT NULL DEFAULT 0,
            fps REAL NOT NULL DEFAULT 1,
            codec TEXT,
            status TEXT NOT NULL DEFAULT 'discovered',
            title TEXT,
            summary TEXT,
            detailed_description TEXT,
            overall_goal TEXT,
            provider TEXT,
            vision_model TEXT,
            text_model TEXT,
            privacy_version INTEGER NOT NULL DEFAULT 0,
            entry_id INTEGER,
            claim_node_id INTEGER,
            sha256 TEXT,
            error TEXT,
            attempt_count INTEGER NOT NULL DEFAULT 0,
            discovered_at TEXT NOT NULL,
            processing_started_at TEXT,
            processed_at TEXT,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(entry_id) REFERENCES entries(id) ON DELETE SET NULL,
            FOREIGN KEY(claim_node_id) REFERENCES memory_nodes(id) ON DELETE SET NULL
        );

        CREATE INDEX IF NOT EXISTS idx_video_archives_day
            ON video_archives(local_day, started_at);
        CREATE INDEX IF NOT EXISTS idx_video_archives_status
            ON video_archives(status, started_at);

        CREATE TABLE IF NOT EXISTS video_observations (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            video_id TEXT NOT NULL,
            sequence INTEGER NOT NULL,
            offset_seconds REAL NOT NULL,
            occurred_at TEXT NOT NULL,
            source TEXT NOT NULL,
            event_type TEXT NOT NULL DEFAULT 'observation',
            factual_description TEXT NOT NULL,
            visible_text TEXT NOT NULL DEFAULT '[]',
            apps TEXT NOT NULL DEFAULT '[]',
            evidence TEXT,
            confidence REAL NOT NULL DEFAULT 0.5,
            inferred INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY(video_id) REFERENCES video_archives(id) ON DELETE CASCADE,
            UNIQUE(video_id, source, sequence)
        );
        CREATE INDEX IF NOT EXISTS idx_video_observations_time
            ON video_observations(video_id, offset_seconds, sequence);

        CREATE TABLE IF NOT EXISTS video_action_chains (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            video_id TEXT NOT NULL,
            sequence INTEGER NOT NULL,
            start_offset_seconds REAL NOT NULL,
            end_offset_seconds REAL NOT NULL,
            action TEXT NOT NULL,
            intent TEXT,
            outcome TEXT,
            evidence TEXT,
            confidence REAL NOT NULL DEFAULT 0.5,
            inferred INTEGER NOT NULL DEFAULT 1,
            graph_node_id INTEGER,
            FOREIGN KEY(video_id) REFERENCES video_archives(id) ON DELETE CASCADE,
            FOREIGN KEY(graph_node_id) REFERENCES memory_nodes(id) ON DELETE SET NULL,
            UNIQUE(video_id, sequence)
        );

        CREATE TABLE IF NOT EXISTS video_patterns (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            video_id TEXT NOT NULL,
            sequence INTEGER NOT NULL,
            pattern_type TEXT NOT NULL DEFAULT 'behavior',
            label TEXT NOT NULL,
            detail TEXT,
            evidence TEXT,
            confidence REAL NOT NULL DEFAULT 0.5,
            graph_node_id INTEGER,
            FOREIGN KEY(video_id) REFERENCES video_archives(id) ON DELETE CASCADE,
            FOREIGN KEY(graph_node_id) REFERENCES memory_nodes(id) ON DELETE SET NULL,
            UNIQUE(video_id, sequence)
        );

        CREATE TABLE IF NOT EXISTS video_behavior_profiles (
            scope TEXT PRIMARY KEY,
            profile_json TEXT NOT NULL,
            json_path TEXT,
            markdown_path TEXT,
            source_video_count INTEGER NOT NULL DEFAULT 0,
            graph_node_id INTEGER,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(graph_node_id) REFERENCES memory_nodes(id) ON DELETE SET NULL
        );

        CREATE TABLE IF NOT EXISTS video_workflow_candidates (
            id TEXT PRIMARY KEY,
            label TEXT NOT NULL,
            category TEXT NOT NULL,
            candidate_json TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'evidence_candidate',
            source_video_count INTEGER NOT NULL DEFAULT 0,
            graph_node_id INTEGER,
            first_seen TEXT NOT NULL,
            last_seen TEXT NOT NULL,
            updated_at TEXT NOT NULL,
            FOREIGN KEY(graph_node_id) REFERENCES memory_nodes(id) ON DELETE SET NULL
        );
        CREATE INDEX IF NOT EXISTS idx_video_workflow_candidates_status
            ON video_workflow_candidates(status, source_video_count, updated_at);
        """
    )
    columns = {str(row["name"]) for row in conn.execute("PRAGMA table_info(video_archives)")}
    if "privacy_version" not in columns:
        conn.execute(
            "ALTER TABLE video_archives ADD COLUMN privacy_version INTEGER NOT NULL DEFAULT 0"
        )
    conn.commit()


def archive_root(explicit: Optional[str] = None) -> Path:
    raw = explicit or os.environ.get(ARCHIVE_ENV)
    if raw:
        return Path(raw).expanduser().resolve()
    if DEFAULT_ARCHIVE.exists():
        return DEFAULT_ARCHIVE.resolve()
    return (Path.home() / "Movies" / "TinkyStream Archive").resolve()


def _parse_instant(raw: object) -> datetime:
    value = str(raw or "").strip()
    if not value:
        raise ValueError("archive manifest is missing a timestamp")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _local_aware(value: datetime) -> datetime:
    return value.astimezone()


def _local_naive(value: datetime) -> datetime:
    return _local_aware(value).replace(tzinfo=None)


def _decode_json_column(value: object, fallback: object) -> object:
    try:
        return json.loads(str(value or ""))
    except (TypeError, ValueError):
        return fallback
