#!/usr/bin/env python3
from __future__ import annotations

"""Activity-ledger evidence and five-minute synthesis for one video archive.

Split from the former ``file_memory_video`` monolith without behavior change.
This module joins the native activity ledger to the archive's time window,
reuses already-valid visual minutes on retry, asks the local model for one
evidence-bounded roll-up, and always keeps a deterministic fallback so
observation and inference stay separate even when the model's JSON is bad.
"""

import json
import sqlite3
from datetime import datetime
from pathlib import Path

from file_memory_ai import _call_ollama_generate, _extract_json
from file_memory_video_redact import (
    _THE_USER_CLAIM,
    _clean_text,
    _confidence,
    _neutralize_actor_claim,
    _neutralize_string_list,
    _normalize_app_label,
    _normalize_app_list,
    _normalize_app_mentions,
    _string_list,
    redact_secrets,
)
from file_memory_video_schema import (
    _UNCONFIRMED_ACTOR_REASON,
    _local_naive,
    _parse_instant,
)


def _prior_valid_minutes(archive: sqlite3.Row) -> dict[int, dict]:
    """Reuse completed visual minutes when retrying a partial archive."""
    candidates = []
    if archive["analysis_path"]:
        candidates.append(Path(str(archive["analysis_path"])))
    candidates.append(Path(str(archive["video_path"])).with_suffix(".analysis.json"))
    for path in candidates:
        if not path.is_file():
            continue
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(payload, dict) or payload.get("video_id") != archive["id"]:
            continue
        output = {}
        for item in payload.get("visual_minutes") or []:
            if not isinstance(item, dict):
                continue
            try:
                minute = int(item.get("minute"))
            except (TypeError, ValueError):
                continue
            observations = item.get("observations")
            if 1 <= minute <= 5 and isinstance(observations, list) and len(observations) >= 6:
                output[minute] = redact_secrets(item)
        return output
    return {}


def _event_description(row: sqlite3.Row) -> str:
    event_type = str(row["event_type"] or "event")
    app = _normalize_app_label(row["app"])
    window = _normalize_app_mentions(row["window_title"], 220)
    document = _clean_text(row["doc_path"], 500)
    project = _clean_text(row["project_path"], 500)
    if event_type == "snapshot":
        description = f"{app or 'An unknown application'} was frontmost"
        if window and window.lower() != app.lower():
            description += f" with window “{window}”"
        return description + "."
    if event_type == "app_activated":
        description = f"The activity collector recorded {app or 'an application'} becoming frontmost"
        if window and window.lower() != app.lower():
            description += f" in window “{window}”"
        return description + "."
    if event_type == "file_changed":
        return f"The filesystem collector recorded a change to {document or 'a file'}."
    if event_type.startswith("command"):
        return "The shell integration recorded a command boundary."
    pieces = [event_type.replace("_", " ")]
    if app:
        pieces.append(app)
    if document:
        pieces.append(document)
    if project:
        pieces.append(project)
    return " · ".join(pieces) + "."


def activity_evidence(conn: sqlite3.Connection, archive: sqlite3.Row) -> list[dict]:
    start_aware = _parse_instant(archive["started_at"])
    end_aware = _parse_instant(archive["ended_at"])
    start = _local_naive(start_aware)
    end = _local_naive(end_aware)
    rows = conn.execute(
        """
        SELECT id, event_type, occurred_at, app, window_title, doc_path,
               project_path, source, confidence, inferred, payload
        FROM activity_events
        WHERE datetime(occurred_at) >= datetime(?)
          AND datetime(occurred_at) < datetime(?)
        ORDER BY datetime(occurred_at), id
        """,
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    output = []
    prior_snapshot = None
    archive_path = str(Path(archive["archive_root"]).resolve())
    for row in rows:
        event_type = str(row["event_type"] or "")
        signature = (row["app"], row["window_title"], row["doc_path"], row["project_path"])
        if event_type == "snapshot":
            if signature == prior_snapshot:
                continue
            prior_snapshot = signature
        if event_type == "file_changed":
            raw_path = str(row["doc_path"] or "")
            try:
                resolved_event_path = str(Path(raw_path).expanduser().resolve()) if raw_path else ""
            except (OSError, RuntimeError, ValueError):
                resolved_event_path = raw_path
            if (not raw_path or resolved_event_path.startswith(archive_path)
                    or "/.file_memory/" in raw_path):
                continue
        if event_type not in {
            "snapshot", "app_activated", "file_changed", "command_start",
            "command_end", "session_start", "session_end", "screen_capture",
        }:
            continue
        occurred = datetime.fromisoformat(str(row["occurred_at"]).replace("Z", "+00:00"))
        if occurred.tzinfo is not None:
            occurred = occurred.astimezone().replace(tzinfo=None)
        offset = max(0.0, min(float(archive["duration_seconds"]), (occurred - start).total_seconds()))
        output.append(redact_secrets({
            "offset_seconds": round(offset, 3),
            "occurred_at": occurred.isoformat(timespec="milliseconds"),
            "source": str(row["source"] or "activity"),
            "event_type": event_type,
            "factual_description": _event_description(row),
            "apps": _string_list([row["app"]], 2),
            "files": _string_list([row["doc_path"]], 2),
            "projects": _string_list([row["project_path"]], 2),
            "evidence": f"activity_events:{row['id']}",
            "confidence": _confidence(row["confidence"], 0.8),
            "inferred": bool(row["inferred"]),
        }))
    return output[:240]


def _compact_for_synthesis(minutes: list[dict], activity: list[dict]) -> dict:
    minute_rows = []
    for minute in minutes:
        minute_rows.append({
            "minute": minute.get("minute"),
            "summary": _clean_text(minute.get("minute_summary"), 700),
            "possible_intent": _clean_text(minute.get("possible_intent"), 300) or None,
            "transitions": minute.get("transitions", [])[:8],
            "observations": [
                {
                    "offset_seconds": item.get("offset_seconds"),
                "description": _clean_text(item.get("factual_description"), 360),
                    "apps": _normalize_app_list(item.get("apps"), 5),
                    "confidence": _confidence(item.get("confidence"), 0.4),
                    "inferred": bool(item.get("inferred", False)),
                }
                for item in minute.get("observations", [])
            ],
            "uncertainties": minute.get("uncertainties", [])[:6],
        })
    return redact_secrets({
        "visual_minutes": minute_rows,
        "activity_events": activity[:80],
    })


def _synthesis_prompt(evidence: dict, archive: sqlite3.Row) -> str:
    return """You are LIST's local evidence synthesizer. Build a rich, searchable account of one five-minute screen archive.
Separate direct observation from inference. The visual sampling is every 10 seconds; activity_events are independent local collector facts.
Never invent clicks, keystrokes, identity, thoughts, goals, success, or causality. Never name “the user” as an actor; when an action is genuinely
supported but its actor is not, say “an unconfirmed actor.” A likely intent or overall goal is allowed only when multiple
pieces of evidence support it; mark it inferred and lower confidence. If evidence conflicts, preserve the conflict. Redact all credentials as
[REDACTED SECRET]. Return strict JSON only with this schema:
{
 "title":"specific short title",
 "summary":"2-4 sentence factual overview",
 "detailed_description":"thorough chronological narrative with evidence boundaries",
 "overall_goal":{"value":null,"inferred":true,"evidence":[],"confidence":0.0},
 "action_chain":[{"start_offset_seconds":0,"end_offset_seconds":60,"action":"observed or cautiously inferred step","intent":null,"outcome":null,"evidence":[],"confidence":0.0,"inferred":true}],
 "apps":[], "projects":[], "files":[], "topics":[],
 "recurring_patterns":[{"label":"behavioral pattern visible within this segment","description":"specific pattern","evidence":[],"confidence":0.0}],
 "open_loops":[], "uncertainties":[]
}
Every action-chain step must cite visible offsets or activity event IDs in evidence. Use null rather than unsupported intent/outcome.
The action chain should connect consecutive states but must say "screen remained" when no supported action occurred.
This MP4 has no microphone transcript; describe screen activity only.

ARCHIVE FACTS:
""" + json.dumps({
        "id": archive["id"],
        "started_at": archive["started_at"],
        "ended_at": archive["ended_at"],
        "duration_seconds": archive["duration_seconds"],
        "frame_count": archive["frame_count"],
    }, ensure_ascii=False) + "\n\nEVIDENCE:\n" + json.dumps(evidence, ensure_ascii=False)


def _fallback_analysis(minutes: list[dict], activity: list[dict], archive: sqlite3.Row) -> dict:
    apps = []
    for minute in minutes:
        for observation in minute.get("observations", []):
            for app in _normalize_app_list(observation.get("apps"), 8):
                if app not in apps:
                    apps.append(app)
    for event in activity:
        for app in _normalize_app_list(event.get("apps"), 4):
            if app not in apps:
                apps.append(app)
    summaries = [
        _neutralize_actor_claim(minute.get("minute_summary"), 600)
        for minute in minutes if _neutralize_actor_claim(minute.get("minute_summary"), 600)
    ]
    actions = []
    for index, minute in enumerate(minutes):
        summary = _neutralize_actor_claim(minute.get("minute_summary"), 700)
        if not summary:
            continue
        actions.append({
            "start_offset_seconds": float(index * 60),
            "end_offset_seconds": float(min((index + 1) * 60, archive["duration_seconds"])),
            "action": summary,
            "intent": _neutralize_actor_claim(
                minute.get("possible_intent"), 300
            ) or None,
            "outcome": None,
            "evidence": [f"visual samples {index * 60}s–{index * 60 + 50}s"],
            "confidence": 0.45,
            "inferred": bool(minute.get("possible_intent")),
        })
    return {
        "title": f"Screen archive at {_parse_instant(archive['started_at']).strftime('%-I:%M %p')}",
        "summary": " ".join(summaries[:2]) or "Five-minute screen archive; detailed synthesis was unavailable.",
        "detailed_description": "\n\n".join(summaries)
            or "The archive was preserved, but the local model did not return a reliable narrative.",
        "overall_goal": {"value": None, "inferred": True, "evidence": [], "confidence": 0.0},
        "action_chain": actions,
        "apps": apps,
        "projects": list(dict.fromkeys(
            project for event in activity for project in _string_list(event.get("projects"), 4)
        )),
        "files": list(dict.fromkeys(
            path for event in activity for path in _string_list(event.get("files"), 4)
        )),
        "topics": ["TinkyStream archive"],
        "recurring_patterns": [],
        "open_loops": [],
        "uncertainties": ["The final local synthesis response was unavailable or invalid."],
        "actor_attribution": {
            "value": "unknown",
            "user_action_supported": False,
            "reason": _UNCONFIRMED_ACTOR_REASON,
        },
    }


def _normalize_analysis(raw: dict, fallback: dict, duration: float) -> dict:
    unsupported_actor_claim = bool(
        _THE_USER_CLAIM.search(json.dumps(raw, ensure_ascii=False))
    )
    goal_raw = raw.get("overall_goal") if isinstance(raw.get("overall_goal"), dict) else {}
    goal_value = _clean_text(goal_raw.get("value"), 800) or None
    actions = []
    raw_actions = raw.get("action_chain")
    if isinstance(raw_actions, list):
        for item in raw_actions[:40]:
            if not isinstance(item, dict):
                continue
            action = _neutralize_actor_claim(item.get("action"), 900)
            if not action:
                continue
            try:
                start = float(item.get("start_offset_seconds", 0))
                end = float(item.get("end_offset_seconds", start))
            except (TypeError, ValueError):
                start, end = 0.0, 0.0
            start = max(0.0, min(duration, start))
            end = max(start, min(duration, end))
            actions.append({
                "start_offset_seconds": round(start, 3),
                "end_offset_seconds": round(end, 3),
                "action": action,
                "intent": _neutralize_actor_claim(item.get("intent"), 600) or None,
                "outcome": _neutralize_actor_claim(item.get("outcome"), 600) or None,
                "evidence": _string_list(item.get("evidence"), 16),
                "confidence": _confidence(item.get("confidence"), 0.45),
                "inferred": bool(item.get("inferred", True)),
            })
    patterns = []
    raw_patterns = raw.get("recurring_patterns")
    if isinstance(raw_patterns, list):
        for item in raw_patterns[:24]:
            if not isinstance(item, dict):
                continue
            label = _neutralize_actor_claim(item.get("label"), 180)
            if not label:
                continue
            patterns.append({
                "label": label,
                "description": _neutralize_actor_claim(item.get("description"), 800),
                "evidence": _string_list(item.get("evidence"), 16),
                "confidence": _confidence(item.get("confidence"), 0.4),
            })
    result = {
        "title": _normalize_app_mentions(
            _neutralize_actor_claim(raw.get("title"), 160) or fallback["title"]
        ),
        "summary": _neutralize_actor_claim(raw.get("summary"), 1600) or fallback["summary"],
        "detailed_description": _neutralize_actor_claim(raw.get("detailed_description"), 8000)
            or fallback["detailed_description"],
        "overall_goal": {
            "value": _neutralize_actor_claim(goal_value, 800) or None,
            "inferred": bool(goal_raw.get("inferred", True)),
            "evidence": _string_list(goal_raw.get("evidence"), 20),
            "confidence": _confidence(goal_raw.get("confidence"), 0.0 if not goal_value else 0.4),
        },
        "action_chain": actions or fallback["action_chain"],
        "apps": _normalize_app_list(raw.get("apps"), 24) or fallback["apps"],
        "projects": _string_list(raw.get("projects"), 24) or fallback["projects"],
        "files": _string_list(raw.get("files"), 48) or fallback["files"],
        "topics": _string_list(raw.get("topics"), 32) or fallback["topics"],
        "recurring_patterns": patterns,
        "open_loops": _neutralize_string_list(raw.get("open_loops"), 24),
        "uncertainties": _neutralize_string_list(raw.get("uncertainties"), 24),
        "actor_attribution": {
            "value": "unknown",
            "user_action_supported": False,
            "reason": _UNCONFIRMED_ACTOR_REASON,
        },
    }
    if unsupported_actor_claim and _UNCONFIRMED_ACTOR_REASON not in result["uncertainties"]:
        result["uncertainties"].append(_UNCONFIRMED_ACTOR_REASON)
    return redact_secrets(result)


def synthesize_analysis(minutes: list[dict], activity: list[dict],
                        archive: sqlite3.Row, model: str) -> tuple[dict, bool]:
    fallback = _fallback_analysis(minutes, activity, archive)
    evidence = _compact_for_synthesis(minutes, activity)
    response = _call_ollama_generate(
        model, _synthesis_prompt(evidence, archive), [], num_predict=2000, temperature=0.1
    )
    parsed = _extract_json(response or "")
    if not isinstance(parsed, dict):
        return redact_secrets(fallback), False
    return _normalize_analysis(parsed, fallback, float(archive["duration_seconds"])), True
