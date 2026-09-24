#!/usr/bin/env python3
from __future__ import annotations

"""Archive processing pipeline and single-flight processor loop.

Split from the former ``file_memory_video`` monolith without behavior change.
``process_archive`` drives one finalized archive through minute vision,
activity evidence, synthesis, redaction, persistence, and sidecar writing; the
repair entry points upgrade durable artifacts without re-running the vision
model; ``run_processor`` scans, repairs, and processes under an exclusive
lock, pausing (never failing) an archive when the local model is unavailable.
"""

import contextlib
import fcntl
import json
import os
import sqlite3
from pathlib import Path
from typing import Iterator, Optional

from file_memory_activity import ingest_spool
from file_memory_config import _resolve_base_dir, iso_now
from file_memory_video_behavior_render import refresh_behavior_profile
from file_memory_video_discovery import discover_archives
from file_memory_video_persist import _persist_timeline, _remember_and_graph
from file_memory_video_redact import (
    _clean_text,
    _normalize_durable_app_evidence,
    redact_secrets,
)
from file_memory_video_schema import (
    DEFAULT_VISION_MODEL,
    VIDEO_SCHEMA_VERSION,
    LocalVisionUnavailable,
    ensure_video_schema,
)
from file_memory_video_service import _write_heartbeat
from file_memory_video_sidecars import _cleanup_contact_sheets, _write_sidecars
from file_memory_video_synthesis import (
    _prior_valid_minutes,
    activity_evidence,
    synthesize_analysis,
)
from file_memory_video_vision import _sha256, _vision_model, analyze_minute


@contextlib.contextmanager
def processor_lock() -> Iterator[bool]:
    path = _resolve_base_dir() / "video-processor.lock"
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    handle = open(path, "a+", encoding="utf-8")
    try:
        os.chmod(path, 0o600)
        try:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            yield False
            return
        yield True
    finally:
        handle.close()


def process_archive(conn: sqlite3.Connection, video_id: str,
                    model: Optional[str] = None) -> dict:
    ensure_video_schema(conn)
    archive = conn.execute("SELECT * FROM video_archives WHERE id=?", (video_id,)).fetchone()
    if not archive:
        raise ValueError(f"Unknown archived video: {video_id}")
    video = Path(str(archive["video_path"]))
    manifest = Path(str(archive["manifest_path"]))
    if not video.is_file() or not manifest.is_file():
        raise FileNotFoundError(f"Archive drive or video is unavailable: {video}")
    selected_model = model or _vision_model()
    now = iso_now()
    conn.execute(
        """
        UPDATE video_archives SET status='processing', processing_started_at=?,
            attempt_count=attempt_count+1, error=NULL, updated_at=? WHERE id=?
        """,
        (now, now, video_id),
    )
    conn.commit()
    work_dir = _resolve_base_dir() / "video_work" / video_id
    work_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        work_dir.chmod(0o700)
    except OSError:
        pass
    minute_results = []
    errors = []
    warnings = []
    prior_minutes = _prior_valid_minutes(archive)
    expected_minutes = max(1, int(round(float(archive["duration_seconds"]) / 60.0)))
    for minute in range(min(5, expected_minutes)):
        if minute + 1 in prior_minutes:
            minute_results.append(prior_minutes[minute + 1])
            continue
        try:
            minute_results.append(analyze_minute(video, work_dir, minute, selected_model))
        except LocalVisionUnavailable:
            _cleanup_contact_sheets(work_dir)
            raise
        except Exception as exc:
            errors.append(f"minute {minute + 1}: {exc}")
            minute_results.append({
                "minute": minute + 1,
                "observations": [], "transitions": [],
                "minute_summary": "Visual analysis for this minute failed; the MP4 remains available for review.",
                "possible_intent": None,
                "uncertainties": [str(exc)],
                "contact_sheet": None,
            })
    ingest_spool(conn)
    archive = conn.execute("SELECT * FROM video_archives WHERE id=?", (video_id,)).fetchone()
    activity = activity_evidence(conn, archive)
    analysis, synthesis_ok = synthesize_analysis(
        minute_results, activity, archive, selected_model
    )
    if not synthesis_ok:
        # Five independently analyzed minute blocks plus activity evidence form
        # a complete, reviewable transcript even when the optional roll-up
        # model emits malformed JSON. Preserve that provenance as an explicit
        # uncertainty, but do not burn retries or label the durable archive
        # partial solely because a deterministic synthesis was used.
        warnings.append(
            "final local synthesis returned invalid JSON; deterministic transcript fallback used"
        )
    analysis = redact_secrets(analysis)
    normalized_evidence = _normalize_durable_app_evidence({
        "visual_minutes": minute_results,
        "activity_evidence": activity,
        "analysis": analysis,
    })
    minute_results = normalized_evidence["visual_minutes"]
    activity = normalized_evidence["activity_evidence"]
    analysis = normalized_evidence["analysis"]
    digest = _sha256(video)
    _persist_timeline(conn, archive, minute_results, activity, analysis)
    entry_id, claim_node_id = _remember_and_graph(conn, archive, analysis)
    transcript_path, analysis_path = _write_sidecars(
        archive, minute_results, activity, analysis, selected_model, digest
    )
    status = "complete" if not errors else "partial"
    finished = iso_now()
    conn.execute(
        """
        UPDATE video_archives SET transcript_path=?, analysis_path=?, status=?,
            title=?, summary=?, detailed_description=?, overall_goal=?, provider='local',
            vision_model=?, text_model=?, privacy_version=?, entry_id=?, claim_node_id=?, sha256=?,
            error=?, processed_at=?, updated_at=? WHERE id=?
        """,
        (
            str(transcript_path), str(analysis_path), status,
            analysis.get("title"), analysis.get("summary"), analysis.get("detailed_description"),
            json.dumps(analysis.get("overall_goal") or {}, ensure_ascii=False),
            selected_model, selected_model, VIDEO_SCHEMA_VERSION, entry_id, claim_node_id, digest,
            "\n".join(errors) if errors else None, finished, finished, video_id,
        ),
    )
    conn.commit()
    _cleanup_contact_sheets(work_dir)
    try:
        profile_result = refresh_behavior_profile(
            conn, Path(str(archive["archive_root"]))
        )
    except (OSError, ValueError, sqlite3.Error) as exc:
        # The immutable MP4, transcript, and graph projection are the primary
        # result. This roll-up is regenerable, so a drive disconnect here must
        # never downgrade an otherwise completed archive.
        profile_result = {
            "ok": False,
            "error": _clean_text(exc, 800),
            "regenerable": True,
        }
    return {
        "ok": status == "complete",
        "id": video_id,
        "status": status,
        "title": analysis.get("title"),
        "video_path": str(video),
        "transcript_path": str(transcript_path),
        "analysis_path": str(analysis_path),
        "observations": sum(len(item.get("observations", [])) for item in minute_results) + len(activity),
        "actions": len(analysis.get("action_chain", [])),
        "patterns": len(analysis.get("recurring_patterns", [])),
        "behavior_profile": profile_result,
        "warnings": warnings,
        "errors": errors,
    }


def repair_privacy_artifacts(conn: sqlite3.Connection, *, limit: int = 25) -> dict:
    """Upgrade durable transcripts/index rows without rerunning the vision model."""
    ensure_video_schema(conn)
    rows = conn.execute(
        """
        SELECT * FROM video_archives
        WHERE status IN ('complete','partial')
          AND COALESCE(privacy_version, 0) < ?
        ORDER BY datetime(started_at), id LIMIT ?
        """,
        (VIDEO_SCHEMA_VERSION, max(1, int(limit))),
    ).fetchall()
    repaired = []
    errors = []
    for archive in rows:
        video_id = str(archive["id"])
        try:
            video = Path(str(archive["video_path"]))
            analysis_path = Path(str(archive["analysis_path"] or video.with_suffix(".analysis.json")))
            if not video.is_file() or not analysis_path.is_file():
                raise FileNotFoundError("video or analysis sidecar is unavailable")
            payload = json.loads(analysis_path.read_text(encoding="utf-8"))
            if not isinstance(payload, dict) or payload.get("video_id") != video_id:
                raise ValueError("analysis sidecar does not match its video")
            payload = _normalize_durable_app_evidence(redact_secrets(payload))
            if not isinstance(payload, dict):
                raise ValueError("analysis sidecar has an invalid root value")
            minutes = payload.get("visual_minutes")
            activity = payload.get("activity_evidence")
            analysis = payload.get("analysis")
            if not isinstance(minutes, list) or not isinstance(activity, list) \
                    or not isinstance(analysis, dict):
                raise ValueError("analysis sidecar is missing durable evidence fields")
            model = str(payload.get("vision_model") or archive["vision_model"] or DEFAULT_VISION_MODEL)
            digest = str(payload.get("sha256") or archive["sha256"] or _sha256(video))

            # Rebuild every searchable projection from the newly scrubbed
            # structured evidence, then atomically replace both external
            # sidecars.  The source MP4 is never modified.
            _persist_timeline(conn, archive, minutes, activity, analysis)
            entry_id, claim_node_id = _remember_and_graph(conn, archive, analysis)
            transcript_path, rewritten_analysis_path = _write_sidecars(
                archive, minutes, activity, analysis, model, digest
            )
            now = iso_now()
            conn.execute(
                """
                UPDATE video_archives SET transcript_path=?, analysis_path=?, title=?,
                    summary=?, detailed_description=?, overall_goal=?, privacy_version=?,
                    entry_id=?, claim_node_id=?, updated_at=? WHERE id=?
                """,
                (
                    str(transcript_path), str(rewritten_analysis_path), analysis.get("title"),
                    analysis.get("summary"), analysis.get("detailed_description"),
                    json.dumps(analysis.get("overall_goal") or {}, ensure_ascii=False),
                    VIDEO_SCHEMA_VERSION, entry_id, claim_node_id, now, video_id,
                ),
            )
            conn.commit()
            repaired.append(video_id)
        except (OSError, ValueError, sqlite3.Error) as exc:
            conn.rollback()
            errors.append(f"{video_id}: {_clean_text(exc, 600)}")
    profile_result = None
    if repaired:
        try:
            refreshed = conn.execute(
                "SELECT archive_root FROM video_archives WHERE id=?", (repaired[-1],)
            ).fetchone()
            if refreshed:
                profile_result = refresh_behavior_profile(
                    conn, Path(str(refreshed["archive_root"]))
                )
        except (OSError, ValueError, sqlite3.Error) as exc:
            profile_result = {
                "ok": False,
                "error": _clean_text(exc, 800),
                "regenerable": True,
            }
    return {
        "ok": not errors,
        "repaired": repaired,
        "errors": errors,
        "behavior_profile": profile_result,
    }


def finalize_durable_synthesis_fallbacks(
    conn: sqlite3.Connection, *, limit: int = 25
) -> dict:
    """Promote complete five-minute evidence that was partial only for roll-up JSON.

    Older workers treated malformed optional synthesis output as a content
    failure even though all minute observations and the deterministic action
    chain were already durable. This migration is deliberately fail-closed:
    it accepts only the exact historical warning and a matching, structurally
    complete external sidecar.
    """
    ensure_video_schema(conn)
    warning = (
        "final local synthesis returned invalid JSON; deterministic transcript fallback used"
    )
    rows = conn.execute(
        """
        SELECT * FROM video_archives
        WHERE status='partial' AND error=?
        ORDER BY datetime(started_at), id LIMIT ?
        """,
        (warning, max(1, int(limit))),
    ).fetchall()
    finalized = []
    errors = []
    for archive in rows:
        video_id = str(archive["id"])
        try:
            analysis_path = Path(str(archive["analysis_path"] or ""))
            transcript_path = Path(str(archive["transcript_path"] or ""))
            if not analysis_path.is_file() or not transcript_path.is_file():
                raise FileNotFoundError("durable transcript or analysis sidecar is unavailable")
            payload = json.loads(analysis_path.read_text(encoding="utf-8"))
            minutes = payload.get("visual_minutes") if isinstance(payload, dict) else None
            analysis = payload.get("analysis") if isinstance(payload, dict) else None
            expected = max(
                1, min(5, int(round(float(archive["duration_seconds"] or 300) / 60.0)))
            )
            if payload.get("video_id") != video_id or not isinstance(minutes, list):
                raise ValueError("analysis sidecar does not match its archive")
            if len(minutes) != expected or any(
                not isinstance(item, dict)
                or not isinstance(item.get("observations"), list)
                or not item.get("observations")
                for item in minutes
            ):
                raise ValueError("minute evidence is incomplete")
            if not isinstance(analysis, dict) \
                    or not _clean_text(analysis.get("detailed_description"), 8000) \
                    or not isinstance(analysis.get("action_chain"), list) \
                    or not analysis.get("action_chain"):
                raise ValueError("deterministic synthesis is incomplete")
            now = iso_now()
            conn.execute(
                """
                UPDATE video_archives SET status='complete', error=NULL, updated_at=?
                WHERE id=? AND status='partial' AND error=?
                """,
                (now, video_id, warning),
            )
            conn.commit()
            finalized.append(video_id)
        except (OSError, ValueError, TypeError, sqlite3.Error) as exc:
            conn.rollback()
            errors.append(f"{video_id}: {_clean_text(exc, 600)}")
    return {"ok": not errors, "finalized": finalized, "errors": errors}


def _mark_failed(conn: sqlite3.Connection, video_id: str, exc: Exception) -> None:
    now = iso_now()
    conn.execute(
        """
        UPDATE video_archives SET status='failed', error=?, updated_at=?,
            attempt_count=CASE WHEN status='processing' THEN attempt_count ELSE attempt_count+1 END
        WHERE id=?
        """,
        (_clean_text(exc, 1800), now, video_id),
    )
    conn.commit()


def _pause_for_local_model(conn: sqlite3.Connection, video_id: str, exc: Exception) -> None:
    """Leave the archive retryable without charging a content-analysis attempt."""
    now = iso_now()
    conn.execute(
        """
        UPDATE video_archives SET status='discovered', error=?,
            attempt_count=CASE
                WHEN status='processing' AND attempt_count > 0 THEN attempt_count - 1
                ELSE attempt_count
            END,
            updated_at=?
        WHERE id=?
        """,
        (_clean_text(exc, 1800), now, video_id),
    )
    conn.commit()


def _next_pending(conn: sqlite3.Connection, explicit_id: Optional[str] = None) -> Optional[str]:
    if explicit_id:
        row = conn.execute("SELECT id FROM video_archives WHERE id=?", (explicit_id,)).fetchone()
        if not row:
            raise ValueError(f"Unknown archived video: {explicit_id}")
        return str(row["id"])
    row = conn.execute(
        """
        SELECT id FROM video_archives
        WHERE status='discovered'
           OR (status IN ('failed','partial') AND attempt_count < 3)
        ORDER BY datetime(started_at), id LIMIT 1
        """
    ).fetchone()
    return str(row["id"]) if row else None


def run_processor(conn: sqlite3.Connection, root: Path, *, limit: int = 1,
                  video_id: Optional[str] = None, model: Optional[str] = None,
                  supervisor: str = "manual") -> dict:
    ensure_video_schema(conn)
    scan = discover_archives(conn, root)
    processed = []
    if not scan.get("available", False):
        result = {
            "ok": False, "busy": False, "scan": scan, "processed": [],
            "supervisor": supervisor, "completed_at": iso_now(),
        }
        _write_heartbeat(result)
        return result
    with processor_lock() as acquired:
        if not acquired:
            return {"ok": False, "busy": True, "scan": scan, "processed": []}
        privacy = repair_privacy_artifacts(conn)
        synthesis_repairs = finalize_durable_synthesis_fallbacks(conn)
        repaired_profile = None
        if synthesis_repairs.get("finalized"):
            try:
                repaired_profile = refresh_behavior_profile(conn, root)
            except (OSError, ValueError, sqlite3.Error) as exc:
                repaired_profile = {
                    "ok": False, "error": _clean_text(exc, 800), "regenerable": True,
                }
        for _index in range(max(1, int(limit))):
            pending = _next_pending(conn, video_id if not processed else None)
            if pending is None:
                break
            try:
                processed.append(process_archive(conn, pending, model=model))
            except LocalVisionUnavailable as exc:
                _pause_for_local_model(conn, pending, exc)
                processed.append({
                    "ok": False, "id": pending, "status": "paused",
                    "error": str(exc),
                })
                break
            except Exception as exc:
                _mark_failed(conn, pending, exc)
                processed.append({"ok": False, "id": pending, "status": "failed", "error": str(exc)})
            if video_id:
                break
    result = {
        "ok": scan.get("available", False) and privacy.get("ok", False)
            and synthesis_repairs.get("ok", False)
            and all(item.get("ok", False) for item in processed),
        "busy": False,
        "scan": scan,
        "privacy": privacy,
        "synthesis_repairs": synthesis_repairs,
        "repaired_behavior_profile": repaired_profile,
        "processed": processed,
        "supervisor": supervisor,
        "completed_at": iso_now(),
    }
    _write_heartbeat(result)
    return result
