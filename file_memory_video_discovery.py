#!/usr/bin/env python3
from __future__ import annotations

"""Finalized-manifest discovery and archive listing for LIST's video lane.

Split from the former ``file_memory_video`` monolith without behavior change.
The recorder owns the MP4 + manifest pair on the external archive drive; this
module only notices finalized manifests directly inside ``YYYY-MM-DD`` folders,
registers them in ``video_archives``, and projects rows back out for the
``videos list`` / ``videos show`` surfaces.  Nothing here moves, rewrites, or
re-encodes archive media.
"""

import json
import re
import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Any, Iterator, Optional

from file_memory_config import iso_now
from file_memory_video_schema import (
    _decode_json_column,
    _local_aware,
    _parse_instant,
    ensure_video_schema,
)


def _manifest_candidates(root: Path) -> Iterator[Path]:
    """Only accept finalized manifests directly inside YYYY-MM-DD folders."""
    if not root.is_dir():
        return
    for day_dir in sorted(root.iterdir()):
        if not day_dir.is_dir() or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", day_dir.name):
            continue
        for manifest in sorted(day_dir.glob("*.json")):
            # LIST writes <stem>.analysis.json beside a recorder manifest.
            # Match the recorder's finalized filename contract rather than
            # treating every unrelated JSON sidecar as corrupt input.
            if re.fullmatch(
                r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_to_"
                r"\d{4}-\d{2}-\d{2}_\d{2}-\d{2}-\d{2}_full_[A-Za-z0-9]+\.json",
                manifest.name,
            ):
                yield manifest


def _collect_manifest_candidates(root: Path) -> list[Path]:
    """Retry a signal-interrupted volume enumeration without masking real I/O errors."""
    for attempt in range(3):
        try:
            return list(_manifest_candidates(root))
        except InterruptedError:
            if attempt == 2:
                raise
    return []


def _read_manifest(manifest_path: Path, root: Path) -> dict:
    try:
        payload = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise ValueError(f"invalid archive manifest {manifest_path}: {exc}") from exc
    if not isinstance(payload, dict):
        raise ValueError(f"invalid archive manifest object: {manifest_path}")
    if payload.get("kind") != "tinkystream-five-minute-archive":
        raise ValueError(f"unsupported archive manifest kind: {manifest_path}")
    if payload.get("stream") != "full":
        raise ValueError(f"only the finalized full stream is archived: {manifest_path}")
    filename = str(payload.get("videoFile") or "")
    if not filename or Path(filename).name != filename or not filename.endswith(".mp4"):
        raise ValueError(f"unsafe archive video filename in {manifest_path}")
    video_path = (manifest_path.parent / filename).resolve()
    root_real = root.resolve()
    try:
        video_path.relative_to(root_real)
    except ValueError as exc:
        raise ValueError(f"archive video escapes configured root: {video_path}") from exc
    if not video_path.is_file():
        raise FileNotFoundError(f"archive video is not finalized yet: {video_path}")
    started = _parse_instant(payload.get("startedAt"))
    duration = float(payload.get("nominalDurationSeconds") or 300)
    finalized = _parse_instant(payload.get("finalizedAt"))
    ended = started + timedelta(seconds=max(1.0, duration))
    if finalized < started:
        raise ValueError(f"archive finalized before it started: {manifest_path}")
    return {
        "id": video_path.stem,
        "video_path": str(video_path),
        "manifest_path": str(manifest_path.resolve()),
        "archive_root": str(root_real),
        "started_at": _local_aware(started).isoformat(timespec="seconds"),
        "ended_at": _local_aware(ended).isoformat(timespec="seconds"),
        "local_day": _local_aware(started).date().isoformat(),
        "duration_seconds": duration,
        "frame_count": int(payload.get("frameCount") or 0),
        "fps": float(payload.get("fps") or 1),
        "codec": str(payload.get("codec") or ""),
    }


def discover_archives(conn: sqlite3.Connection, root: Path) -> dict:
    ensure_video_schema(conn)
    if not root.is_dir():
        return {
            "ok": False,
            "archive_root": str(root),
            "available": False,
            "discovered": 0,
            "known": 0,
            "errors": [f"Archive drive is unavailable: {root}"],
        }
    now = iso_now()
    discovered = 0
    known = 0
    errors = []
    try:
        manifests = _collect_manifest_candidates(root)
    except OSError as exc:
        return {
            "ok": False, "archive_root": str(root), "available": False,
            "discovered": 0, "known": 0,
            "errors": [f"Archive drive cannot be read: {root}: {exc}"],
        }
    for manifest_path in manifests:
        try:
            item = _read_manifest(manifest_path, root)
        except (ValueError, FileNotFoundError) as exc:
            errors.append(str(exc))
            continue
        existing = conn.execute(
            "SELECT id FROM video_archives WHERE video_path=?", (item["video_path"],)
        ).fetchone()
        if existing:
            known += 1
            conn.execute(
                """
                UPDATE video_archives SET manifest_path=?, archive_root=?, frame_count=?,
                    fps=?, codec=?, updated_at=? WHERE id=?
                """,
                (
                    item["manifest_path"], item["archive_root"], item["frame_count"],
                    item["fps"], item["codec"], now, existing["id"],
                ),
            )
            continue
        conn.execute(
            """
            INSERT INTO video_archives(
                id, video_path, manifest_path, archive_root, started_at, ended_at,
                local_day, duration_seconds, frame_count, fps, codec, status,
                discovered_at, updated_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,'discovered',?,?)
            """,
            (
                item["id"], item["video_path"], item["manifest_path"],
                item["archive_root"], item["started_at"], item["ended_at"],
                item["local_day"], item["duration_seconds"], item["frame_count"],
                item["fps"], item["codec"], now, now,
            ),
        )
        discovered += 1
    conn.commit()
    return {
        "ok": not errors,
        "archive_root": str(root),
        "available": True,
        "discovered": discovered,
        "known": known,
        "errors": errors,
    }


def _archive_dict(row: sqlite3.Row) -> dict:
    video_path = Path(str(row["video_path"]))
    return {
        "id": row["id"],
        "title": row["title"] or video_path.stem,
        "summary": row["summary"] or "Awaiting local analysis.",
        "detailed_description": row["detailed_description"] or "",
        "overall_goal": _decode_json_column(row["overall_goal"], {}),
        "video_path": str(video_path),
        "video_available": video_path.is_file(),
        "manifest_path": row["manifest_path"],
        "transcript_path": row["transcript_path"],
        "analysis_path": row["analysis_path"],
        "started_at": row["started_at"],
        "ended_at": row["ended_at"],
        "local_day": row["local_day"],
        "duration_seconds": row["duration_seconds"],
        "frame_count": row["frame_count"],
        "fps": row["fps"],
        "status": row["status"],
        "provider": row["provider"],
        "vision_model": row["vision_model"],
        "error": row["error"],
        "attempt_count": row["attempt_count"],
        "processed_at": row["processed_at"],
    }


def list_archives(conn: sqlite3.Connection, *, day: Optional[str] = None,
                  limit: int = 200) -> list[dict]:
    ensure_video_schema(conn)
    clauses = []
    params: list[Any] = []
    if day:
        clauses.append("local_day=?")
        params.append(day)
    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    params.append(max(1, min(1000, int(limit))))
    rows = conn.execute(
        f"SELECT * FROM video_archives {where} ORDER BY datetime(started_at) DESC LIMIT ?",
        params,
    ).fetchall()
    return [_archive_dict(row) for row in rows]


def show_archive(conn: sqlite3.Connection, video_id: str) -> dict:
    ensure_video_schema(conn)
    row = conn.execute("SELECT * FROM video_archives WHERE id=?", (video_id,)).fetchone()
    if not row:
        raise ValueError(f"Unknown archived video: {video_id}")
    result = _archive_dict(row)
    observations = conn.execute(
        """
        SELECT * FROM video_observations WHERE video_id=?
        ORDER BY offset_seconds, CASE source WHEN 'vision' THEN 0 ELSE 1 END, sequence
        """,
        (video_id,),
    ).fetchall()
    actions = conn.execute(
        "SELECT * FROM video_action_chains WHERE video_id=? ORDER BY sequence", (video_id,)
    ).fetchall()
    patterns = conn.execute(
        "SELECT * FROM video_patterns WHERE video_id=? ORDER BY sequence", (video_id,)
    ).fetchall()
    result["observations"] = [{
        "offset_seconds": item["offset_seconds"],
        "occurred_at": item["occurred_at"],
        "source": item["source"],
        "event_type": item["event_type"],
        "factual_description": item["factual_description"],
        "visible_text": _decode_json_column(item["visible_text"], []),
        "apps": _decode_json_column(item["apps"], []),
        "evidence": item["evidence"],
        "confidence": item["confidence"],
        "inferred": bool(item["inferred"]),
    } for item in observations]
    result["action_chain"] = [{
        "start_offset_seconds": item["start_offset_seconds"],
        "end_offset_seconds": item["end_offset_seconds"],
        "action": item["action"],
        "intent": item["intent"],
        "outcome": item["outcome"],
        "evidence": _decode_json_column(item["evidence"], []),
        "confidence": item["confidence"],
        "inferred": bool(item["inferred"]),
        "graph_node_id": item["graph_node_id"],
    } for item in actions]
    result["patterns"] = [{
        "label": item["label"], "detail": item["detail"],
        "evidence": _decode_json_column(item["evidence"], []),
        "confidence": item["confidence"], "graph_node_id": item["graph_node_id"],
    } for item in patterns]
    transcript_path = Path(str(row["transcript_path"] or ""))
    if transcript_path.is_file():
        try:
            result["transcript"] = transcript_path.read_text(encoding="utf-8")
        except OSError:
            result["transcript"] = ""
    else:
        result["transcript"] = ""
    return result
