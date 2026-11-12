#!/usr/bin/env python3
from __future__ import annotations

"""Local TinkyStream archive ingestion, visual transcription, and graphing.

The recorder owns the MP4 + manifest pair on the external archive drive.  LIST
never moves or recompresses those files.  This lane notices finalized
manifests, builds an evidence-preserving visual transcript with the local
Ollama vision model, joins the native activity ledger for the same five-minute
window, and publishes both adjacent sidecars and searchable graph records.

Observation and inference stay separate throughout.  Visible credentials are
redacted before any durable transcript, database row, or graph edge is written.
No cloud provider is consulted by this lane.

This file is the compatibility facade over the split modules:

- ``file_memory_video_schema``           constants, DDL, archive root, time helpers
- ``file_memory_video_redact``           credential redaction + model-output scrubbing
- ``file_memory_video_discovery``        manifest discovery + archive listing
- ``file_memory_video_vision``           per-minute contact-sheet vision analysis
- ``file_memory_video_synthesis``        activity evidence + five-minute synthesis
- ``file_memory_video_persist``          database timeline + memory-graph projection
- ``file_memory_video_sidecars``         transcript rendering + atomic sidecar writes
- ``file_memory_video_behavior``         evidence-counted behavior profile build
- ``file_memory_video_behavior_render``  profile rendering, chat context, refresh
- ``file_memory_video_service``          launchd agent, heartbeat, status
- ``file_memory_video_processor``        process / repair pipeline + processor loop

Importers keep using ``file_memory_video`` unchanged: every public name and the
private helpers the test-suite reaches are re-exported below.  Only the CLI
edge (``cmd_videos``) is defined here -- never add library logic to this file.
"""

import argparse
import json
import sqlite3

# Deliberate re-exports (the facade contract); many are unused by cmd_videos.
from file_memory_activity import ingest_spool
from file_memory_ai import _call_ollama_generate, _ollama_list_models
from file_memory_storage import ensure_db
from file_memory_video_schema import (
    ARCHIVE_ENV,
    BEHAVIOR_PROFILE_SCHEMA_VERSION,
    CAPTURE_GAP_THRESHOLD_SECONDS,
    DEFAULT_ARCHIVE,
    DEFAULT_VISION_MODEL,
    MAX_MODEL_STRING,
    MINUTE_SAMPLE_COUNT,
    MINUTE_SAMPLE_SECONDS,
    PROJECT_DIR,
    PYTHON_BIN,
    SERVICE_LABEL,
    VIDEO_SCHEMA_VERSION,
    VISION_MODEL_ENV,
    LocalVisionUnavailable,
    archive_root,
    ensure_video_schema,
)
from file_memory_video_redact import (
    _clean_text,
    _neutralize_actor_claim,
    _normalize_app_label,
    _normalize_app_list,
    _normalize_app_mentions,
    redact_secrets,
)
from file_memory_video_discovery import (
    _manifest_candidates,
    discover_archives,
    list_archives,
    show_archive,
)
from file_memory_video_vision import (
    _extract_minute_sheet,
    _vision_model,
    analyze_minute,
)
from file_memory_video_synthesis import (
    _fallback_analysis,
    activity_evidence,
    synthesize_analysis,
)
from file_memory_video_sidecars import render_transcript
from file_memory_video_behavior import build_behavior_profile
from file_memory_video_behavior_render import (
    behavior_context_for_chat,
    refresh_behavior_profile,
    render_behavior_profile,
    render_workflow_candidate,
)
from file_memory_video_service import (
    _service_plist,
    install_service,
    service_status,
    uninstall_service,
)
from file_memory_video_processor import (
    finalize_durable_synthesis_fallbacks,
    process_archive,
    processor_lock,
    repair_privacy_artifacts,
    run_processor,
)


def cmd_videos(args: argparse.Namespace) -> None:
    action = getattr(args, "action", None) or "list"
    root = archive_root(getattr(args, "archive_root", None))
    conn = ensure_db()
    ensure_video_schema(conn)
    try:
        if action == "scan":
            result = discover_archives(conn, root)
        elif action in {"process", "run"}:
            result = run_processor(
                conn, root, limit=getattr(args, "limit", None) or 1,
                video_id=getattr(args, "id", None), model=getattr(args, "model", None),
                supervisor=getattr(args, "supervisor", "manual"),
            )
        elif action == "list":
            # Listing performs a cheap manifest scan so the native pane sees a
            # just-finalized video even before the next service interval.
            scan = discover_archives(conn, root)
            selected_profile = build_behavior_profile(
                conn, day=getattr(args, "date", None)
            )
            result = {
                "ok": True, "archive_root": str(root),
                "archive_available": root.is_dir(), "scan": scan,
                "profile": selected_profile,
                "knowledge_map": render_behavior_profile(selected_profile),
                "videos": list_archives(
                    conn, day=getattr(args, "date", None), limit=getattr(args, "limit", None) or 200
                ),
            }
        elif action == "profile":
            selected_day = getattr(args, "date", None)
            if selected_day:
                result = {
                    "ok": True,
                    "profile": build_behavior_profile(conn, day=selected_day),
                    "persisted": False,
                }
            else:
                result = refresh_behavior_profile(conn, root)
                result["persisted"] = True
        elif action == "workflows":
            candidate_profile = build_behavior_profile(
                conn, day=getattr(args, "date", None)
            )
            result = {
                "ok": True,
                "scope": candidate_profile["scope"],
                "workflow_candidates": candidate_profile["workflow_candidates"],
                "control_ready": False,
                "approval_required": True,
                "execution_boundary": candidate_profile["readiness"]["reason"],
            }
        elif action == "repair":
            privacy = repair_privacy_artifacts(conn)
            synthesis = finalize_durable_synthesis_fallbacks(conn)
            profile = None
            if root.is_dir():
                try:
                    profile = refresh_behavior_profile(conn, root)
                except (OSError, ValueError, sqlite3.Error) as exc:
                    profile = {
                        "ok": False,
                        "error": _clean_text(exc, 800),
                        "regenerable": True,
                    }
            result = {
                "ok": privacy.get("ok", False) and synthesis.get("ok", False),
                "privacy": privacy,
                "synthesis": synthesis,
                "behavior_profile": profile,
            }
        elif action == "show":
            if not getattr(args, "id", None):
                raise ValueError("videos show requires --id")
            result = show_archive(conn, args.id)
            result = {"ok": True, "video": result}
        elif action == "install":
            discover_archives(conn, root)
            result = install_service(root, getattr(args, "interval", 60))
        elif action == "uninstall":
            result = uninstall_service()
        elif action == "status":
            discover_archives(conn, root)
            result = service_status(conn, root)
        else:
            raise ValueError(f"Unknown videos action: {action}")
        if getattr(args, "json", False):
            print(json.dumps(redact_secrets(result), ensure_ascii=False))
        else:
            if action == "list":
                for item in result["videos"]:
                    print(f"{item['started_at']}  {item['status']:<10}  {item['title']}  {item['id']}")
            else:
                print(json.dumps(redact_secrets(result), ensure_ascii=False, indent=2))
    finally:
        conn.close()


__all__ = [
    "VIDEO_SCHEMA_VERSION", "BEHAVIOR_PROFILE_SCHEMA_VERSION", "SERVICE_LABEL",
    "archive_root", "ensure_video_schema",
    "discover_archives", "redact_secrets", "activity_evidence", "analyze_minute",
    "synthesize_analysis", "process_archive", "run_processor", "list_archives",
    "show_archive", "build_behavior_profile", "render_behavior_profile",
    "render_workflow_candidate",
    "behavior_context_for_chat", "refresh_behavior_profile",
    "repair_privacy_artifacts", "finalize_durable_synthesis_fallbacks",
    "install_service", "uninstall_service", "service_status", "cmd_videos",
]
