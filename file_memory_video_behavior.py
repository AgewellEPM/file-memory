#!/usr/bin/env python3
from __future__ import annotations

"""Evidence-counted work-style profile built from completed video archives.

Split from the former ``file_memory_video`` monolith without behavior change.
``build_behavior_profile`` rolls independent five-minute archives up into
repeated app context, directly observed application transitions, stable
routines, non-executable workflow candidates, and capture-coverage gaps.  It
deliberately never infers execution permission: observed behavior is memory
evidence, not authority to control the computer.
"""

import hashlib
import re
import sqlite3
from collections import Counter, defaultdict
from itertools import combinations
from pathlib import Path
from typing import Optional

from file_memory_config import iso_now
from file_memory_video_redact import (
    _clean_text,
    _confidence,
    _normalize_app_label,
    redact_secrets,
)
from file_memory_video_schema import (
    BEHAVIOR_PROFILE_SCHEMA_VERSION,
    CAPTURE_GAP_THRESHOLD_SECONDS,
    _decode_json_column,
    _parse_instant,
    ensure_video_schema,
)


_INERT_ACTION = re.compile(
    r"(?i)^(?:screen (?:remained|unchanged)|no (?:visible )?(?:activity|change|interaction)|"
    r"(?:the )?(?:screen|window|display).*(?:remained static|was unchanged)|"
    r"(?:terminal|prompt|window).*(?:remained|idle|unchanged)$)"
)


def _behavior_key(value: object) -> str:
    text = _clean_text(value, 900)
    text = re.sub(r"(?i)^(?:observed|inferred)\s*:\s*", "", text).strip()
    if not text or _INERT_ACTION.search(text):
        return ""
    return " ".join(re.findall(r"[a-z0-9]+", text.casefold()))


def _preferred_label(labels: Counter) -> str:
    if not labels:
        return ""
    return str(labels.most_common(1)[0][0])


def build_behavior_profile(
    conn: sqlite3.Connection, *, day: Optional[str] = None, recent_limit: int = 6
) -> dict:
    """Build an evidence-counted work model from completed video archives.

    This intentionally does not infer execution permission. A behavior becomes
    a stable routine only after it appears in at least two independent videos
    with adequate confidence; passive/static screen states are excluded.
    """
    ensure_video_schema(conn)
    clauses = ["v.status='complete'"]
    params: list[object] = []
    if day:
        clauses.append("v.local_day=?")
        params.append(day)
    where = " AND ".join(clauses)
    videos = conn.execute(
        f"""
        SELECT v.* FROM video_archives v
        WHERE {where} ORDER BY datetime(v.started_at), v.id
        """,
        params,
    ).fetchall()
    coverage_clauses = []
    coverage_params: list[object] = []
    if day:
        coverage_clauses.append("local_day=?")
        coverage_params.append(day)
    coverage_where = (
        "WHERE " + " AND ".join(coverage_clauses) if coverage_clauses else ""
    )
    coverage_rows = conn.execute(
        f"""
        SELECT id, started_at, ended_at, duration_seconds, status
        FROM video_archives {coverage_where}
        ORDER BY datetime(started_at), id
        """,
        coverage_params,
    ).fetchall()
    app_labels: dict[str, Counter] = defaultdict(Counter)
    app_videos: dict[str, set[str]] = defaultdict(set)
    per_video_apps: dict[str, set[str]] = defaultdict(set)
    activations_by_video: dict[str, list[tuple[float, str]]] = defaultdict(list)
    visual_samples = 0
    activity_observations = 0
    if videos:
        observation_rows = conn.execute(
            f"""
            SELECT o.video_id, o.source, o.event_type, o.offset_seconds, o.sequence, o.apps
            FROM video_observations o
            JOIN video_archives v ON v.id=o.video_id
            WHERE {where}
            ORDER BY datetime(v.started_at), o.offset_seconds, o.sequence
            """,
            params,
        ).fetchall()
        for row in observation_rows:
            video_id = str(row["video_id"])
            if row["source"] == "vision":
                visual_samples += 1
            else:
                activity_observations += 1
            normalized_apps = []
            for raw in _decode_json_column(row["apps"], []):
                label = _normalize_app_label(raw)
                if not label:
                    continue
                normalized_apps.append(label)
                key = label.casefold()
                app_labels[key][label] += 1
                app_videos[key].add(video_id)
                per_video_apps[video_id].add(key)
            if (
                row["source"] == "activity"
                and row["event_type"] == "app_activated"
                and normalized_apps
            ):
                activations_by_video[video_id].append(
                    (float(row["offset_seconds"] or 0), normalized_apps[0])
                )

    common_apps = []
    for key, ids in app_videos.items():
        common_apps.append({
            "label": _preferred_label(app_labels[key]),
            "video_count": len(ids),
            "share": round(len(ids) / max(1, len(videos)), 3),
            "evidence_video_ids": sorted(ids),
        })
    common_apps.sort(key=lambda item: (-item["video_count"], item["label"].casefold()))

    workspace_pairs: Counter = Counter()
    pair_videos: dict[tuple[str, str], set[str]] = defaultdict(set)
    for video_id, app_keys in per_video_apps.items():
        for left, right in combinations(sorted(app_keys)[:16], 2):
            workspace_pairs[(left, right)] += 1
            pair_videos[(left, right)].add(video_id)
    common_workspaces = []
    for pair, count in workspace_pairs.items():
        if count < 2:
            continue
        common_workspaces.append({
            "apps": [_preferred_label(app_labels[pair[0]]), _preferred_label(app_labels[pair[1]])],
            "video_count": count,
            "evidence_video_ids": sorted(pair_videos[pair]),
        })
    common_workspaces.sort(key=lambda item: (-item["video_count"], item["apps"]))

    transition_groups: dict[tuple[str, str], dict] = {}
    for video_id, activations in activations_by_video.items():
        previous_app = ""
        previous_offset = 0.0
        for offset, app in activations:
            if previous_app and previous_app != app:
                key = (previous_app, app)
                group = transition_groups.setdefault(
                    key, {"video_ids": set(), "occurrences": 0, "evidence": []}
                )
                group["video_ids"].add(video_id)
                group["occurrences"] += 1
                group["evidence"].append({
                    "video_id": video_id,
                    "from_offset_seconds": round(previous_offset, 3),
                    "to_offset_seconds": round(offset, 3),
                    "from_app": previous_app,
                    "to_app": app,
                    "source": "activity_events:app_activated",
                })
            previous_app = app
            previous_offset = offset
    observed_transitions = [{
        "from_app": pair[0],
        "to_app": pair[1],
        "label": f"{pair[0]} → {pair[1]}",
        "video_count": len(group["video_ids"]),
        "occurrences": group["occurrences"],
        "evidence_video_ids": sorted(group["video_ids"]),
        "transition_evidence": sorted(
            group["evidence"],
            key=lambda item: (item["video_id"], item["to_offset_seconds"]),
        )[:120],
        "directly_observed": True,
    } for pair, group in transition_groups.items()]
    observed_transitions.sort(
        key=lambda item: (
            -item["video_count"], -item["occurrences"], item["label"].casefold()
        )
    )

    action_groups: dict[str, dict] = {}
    actions_by_video: dict[str, list[dict]] = defaultdict(list)
    action_steps = 0
    reliable_action_steps = 0
    if videos:
        action_rows = conn.execute(
            f"""
            SELECT a.*, v.started_at
            FROM video_action_chains a
            JOIN video_archives v ON v.id=a.video_id
            WHERE {where}
            ORDER BY datetime(v.started_at), a.sequence
            """,
            params,
        ).fetchall()
        for row in action_rows:
            action_steps += 1
            label = re.sub(
                r"(?i)^(?:observed|inferred)\s*:\s*", "", str(row["action"] or "")
            ).strip()
            key = _behavior_key(label)
            confidence = _confidence(row["confidence"], 0.0)
            if key and confidence >= 0.55:
                reliable_action_steps += 1
                group = action_groups.setdefault(key, {
                    "labels": Counter(), "video_ids": set(), "confidences": [],
                    "observed": 0, "inferred": 0,
                })
                group["labels"][label] += 1
                group["video_ids"].add(str(row["video_id"]))
                group["confidences"].append(confidence)
                if bool(row["inferred"]):
                    group["inferred"] += 1
                else:
                    group["observed"] += 1
            if key and confidence >= 0.55:
                actions_by_video[str(row["video_id"])].append({
                    "start_offset_seconds": row["start_offset_seconds"],
                    "end_offset_seconds": row["end_offset_seconds"],
                    "action": label,
                    "confidence": confidence,
                    "inferred": bool(row["inferred"]),
                })

    stable_actions = []
    for group in action_groups.values():
        video_count = len(group["video_ids"])
        average = sum(group["confidences"]) / max(1, len(group["confidences"]))
        if video_count < 2 or average < 0.6:
            continue
        stable_actions.append({
            "kind": "repeated_action",
            "label": _preferred_label(group["labels"]),
            "video_count": video_count,
            "occurrences": len(group["confidences"]),
            "observed_occurrences": group["observed"],
            "inferred_occurrences": group["inferred"],
            "confidence": round(average, 3),
            "evidence_video_ids": sorted(group["video_ids"]),
        })

    pattern_groups: dict[str, dict] = {}
    pattern_claims = 0
    if videos:
        pattern_rows = conn.execute(
            f"""
            SELECT p.*, v.started_at
            FROM video_patterns p
            JOIN video_archives v ON v.id=p.video_id
            WHERE {where}
            ORDER BY datetime(v.started_at), p.sequence
            """,
            params,
        ).fetchall()
        for row in pattern_rows:
            pattern_claims += 1
            label = _clean_text(row["label"], 260)
            key = " ".join(re.findall(r"[a-z0-9]+", label.casefold()))
            if not key:
                continue
            group = pattern_groups.setdefault(key, {
                "labels": Counter(), "details": Counter(), "video_ids": set(),
                "confidences": [],
            })
            group["labels"][label] += 1
            detail = _clean_text(row["detail"], 900)
            if detail:
                group["details"][detail] += 1
            group["video_ids"].add(str(row["video_id"]))
            group["confidences"].append(_confidence(row["confidence"], 0.0))

    stable_patterns = []
    for group in pattern_groups.values():
        video_count = len(group["video_ids"])
        average = sum(group["confidences"]) / max(1, len(group["confidences"]))
        if video_count < 2 or average < 0.6:
            continue
        stable_patterns.append({
            "kind": "repeated_pattern",
            "label": _preferred_label(group["labels"]),
            "description": _preferred_label(group["details"]),
            "video_count": video_count,
            "occurrences": len(group["confidences"]),
            "confidence": round(average, 3),
            "evidence_video_ids": sorted(group["video_ids"]),
        })

    stable_routines = stable_actions + stable_patterns
    stable_routines.sort(
        key=lambda item: (-item["video_count"], -item["confidence"], item["label"].casefold())
    )

    project_rows = []
    if videos:
        project_rows = conn.execute(
            f"""
            SELECT v.id AS video_id, n.label
            FROM video_archives v
            JOIN memory_relations r ON r.from_node=v.claim_node_id AND r.status='active'
            JOIN memory_nodes n ON n.id=r.to_node AND n.status='active'
            WHERE {where} AND r.relation='belongs_to' AND n.node_type='project'
            """,
            params,
        ).fetchall()
    project_labels: dict[str, Counter] = defaultdict(Counter)
    project_videos: dict[str, set[str]] = defaultdict(set)
    for row in project_rows:
        label = _clean_text(row["label"], 500)
        if label:
            key = label.casefold()
            project_labels[key][label] += 1
            project_videos[key].add(str(row["video_id"]))
    common_projects = [{
        "label": _preferred_label(project_labels[key]),
        "video_count": len(ids),
        "evidence_video_ids": sorted(ids),
    } for key, ids in project_videos.items()]
    common_projects.sort(key=lambda item: (-item["video_count"], item["label"].casefold()))

    # Convert repeated, independently observed app transitions into durable
    # *candidates*, never commands. Opposite directions collapse into one
    # navigation pattern so Terminal→browser and browser→Terminal describe a
    # single connected context rather than two pretend automations.
    navigation_groups: dict[tuple[str, str], dict] = {}
    for transition in observed_transitions:
        if int(transition["video_count"]) < 2:
            continue
        pair = tuple(sorted(
            (str(transition["from_app"]), str(transition["to_app"])),
            key=str.casefold,
        ))
        group = navigation_groups.setdefault(pair, {
            "directions": [], "video_ids": set(), "occurrences": 0, "evidence": [],
        })
        group["directions"].append({
            "from_app": transition["from_app"],
            "to_app": transition["to_app"],
            "video_count": transition["video_count"],
            "occurrences": transition["occurrences"],
        })
        group["video_ids"].update(transition["evidence_video_ids"])
        group["occurrences"] += int(transition["occurrences"])
        group["evidence"].extend(transition.get("transition_evidence") or [])

    workflow_candidates = []
    video_times = {
        str(row["id"]): (str(row["started_at"]), str(row["ended_at"]))
        for row in videos
    }
    for apps, group in navigation_groups.items():
        bidirectional = len(group["directions"]) > 1
        independent_count = len(group["video_ids"])
        related_projects = []
        for project_key, project_ids in project_videos.items():
            shared_ids = set(group["video_ids"]) & project_ids
            if len(shared_ids) < 2:
                continue
            related_projects.append({
                "label": _preferred_label(project_labels[project_key]),
                "video_count": len(shared_ids),
                "evidence_video_ids": sorted(shared_ids),
            })
        related_projects.sort(
            key=lambda item: (-item["video_count"], item["label"].casefold())
        )
        if bidirectional:
            label = f"Alternate between {apps[0]} and {apps[1]}"
            observed_sequence = [apps[0], apps[1], apps[0]]
        else:
            direction = group["directions"][0]
            label = f"Switch from {direction['from_app']} to {direction['to_app']}"
            observed_sequence = [direction["from_app"], direction["to_app"]]
        candidate_id = "navigation-" + hashlib.sha256(
            "\0".join(apps).casefold().encode("utf-8")
        ).hexdigest()[:16]
        confidence = min(
            0.95,
            0.52 + min(0.25, 0.04 * independent_count)
            + (0.08 if bidirectional else 0.0),
        )
        workflow_candidates.append({
            "schema_version": 1,
            "id": candidate_id,
            "label": label,
            "category": "application_navigation",
            "status": "evidence_candidate",
            "observed_sequence": [{
                "state": "application_foreground", "application": app,
            } for app in observed_sequence],
            "directions": sorted(
                group["directions"],
                key=lambda item: (item["from_app"].casefold(), item["to_app"].casefold()),
            ),
            "independent_video_count": independent_count,
            "occurrences": group["occurrences"],
            "confidence": round(confidence, 3),
            "evidence_video_ids": sorted(group["video_ids"]),
            "transition_evidence": sorted(
                group["evidence"],
                key=lambda item: (item["video_id"], item["to_offset_seconds"]),
            )[:160],
            "related_projects": related_projects[:12],
            "first_seen": min(
                video_times[video_id][0] for video_id in group["video_ids"]
                if video_id in video_times
            ),
            "last_seen": max(
                video_times[video_id][1] for video_id in group["video_ids"]
                if video_id in video_times
            ),
            "directly_observed": True,
            "actor_attribution": {
                "value": "unknown",
                "user_intent_supported": False,
                "reason": (
                    "Application focus changes do not prove whether the user, "
                    "an automation, or the operating system caused them."
                ),
            },
            "executable": False,
            "missing_for_execution": [
                "evidence that this reflects the user's intent rather than automation or system focus",
                "a user-named purpose and desired outcome",
                "a current-state dry run with fresh semantic targets",
                "explicit approval for one signed governed workflow",
            ],
        })
    workflow_candidates.sort(key=lambda item: (
        -item["independent_video_count"], -item["occurrences"], item["label"].casefold()
    ))

    recent_sequences = []
    for row in reversed(videos[-max(1, min(20, int(recent_limit))):]):
        actions = actions_by_video.get(str(row["id"]), [])
        recent_sequences.append({
            "video_id": row["id"],
            "started_at": row["started_at"],
            "ended_at": row["ended_at"],
            "title": row["title"] or Path(str(row["video_path"])).stem,
            "summary": row["summary"] or "",
            "video_path": row["video_path"],
            "reliable_actions": actions[:8],
        })

    capture_gaps = []
    archived_seconds = sum(float(row["duration_seconds"] or 0) for row in coverage_rows)
    coverage_span_seconds = 0.0
    if coverage_rows:
        first_started = _parse_instant(coverage_rows[0]["started_at"])
        previous_end = _parse_instant(coverage_rows[0]["ended_at"])
        previous_id = str(coverage_rows[0]["id"])
        for row in coverage_rows[1:]:
            current_start = _parse_instant(row["started_at"])
            current_end = _parse_instant(row["ended_at"])
            gap_seconds = (current_start - previous_end).total_seconds()
            if gap_seconds > CAPTURE_GAP_THRESHOLD_SECONDS:
                capture_gaps.append({
                    "after_video_id": previous_id,
                    "before_video_id": str(row["id"]),
                    "started_at": previous_end.isoformat(timespec="milliseconds"),
                    "ended_at": current_start.isoformat(timespec="milliseconds"),
                    "duration_seconds": round(gap_seconds, 3),
                    "reason": "No finalized full-stream archive covers this interval.",
                })
            if current_end > previous_end:
                previous_end = current_end
                previous_id = str(row["id"])
        coverage_span_seconds = max(0.0, (previous_end - first_started).total_seconds())
    capture_gap_seconds = round(
        sum(float(item["duration_seconds"]) for item in capture_gaps), 3
    )
    # `archived_seconds` is useful as the total media duration stored, but two
    # adjacent recorder generations can overlap by a few seconds during a safe
    # handoff. Coverage must measure the union of finalized intervals rather
    # than double-counting that overlap.
    covered_seconds = max(0.0, coverage_span_seconds - capture_gap_seconds)
    capture_coverage = {
        "finalized_videos": len(coverage_rows),
        "archived_minutes": round(archived_seconds / 60.0, 1),
        "covered_minutes": round(covered_seconds / 60.0, 1),
        "span_minutes": round(coverage_span_seconds / 60.0, 1),
        "gap_count": len(capture_gaps),
        "gap_minutes": round(capture_gap_seconds / 60.0, 2),
        "coverage_ratio": round(
            min(1.0, covered_seconds / coverage_span_seconds), 4
        ) if coverage_span_seconds else 0.0,
        "gaps": capture_gaps[:100],
    }

    completed = len(videos)
    observed_minutes = round(
        sum(float(row["duration_seconds"] or 0) for row in videos) / 60.0, 1
    )
    stage = "collecting" if completed < 3 else (
        "grounded_context" if not stable_routines else "routine_candidates"
    )
    scope = day or "all"
    readiness_reason = (
        "Observed video behavior is memory evidence, not permission to control the computer. "
        "Any executable routine still requires a named workflow, a current-state dry run, "
        "and explicit user approval."
    )
    profile = {
        "schema_version": BEHAVIOR_PROFILE_SCHEMA_VERSION,
        "kind": "list-video-behavior-profile",
        "scope": scope,
        "generated_at": iso_now(),
        "evidence": {
            "completed_videos": completed,
            "observed_minutes": observed_minutes,
            "visual_samples": visual_samples,
            "activity_observations": activity_observations,
            "action_steps": action_steps,
            "reliable_action_steps": reliable_action_steps,
            "pattern_claims": pattern_claims,
            "capture_gap_count": len(capture_gaps),
            "capture_gap_seconds": capture_gap_seconds,
            "first_seen": videos[0]["started_at"] if videos else None,
            "last_seen": videos[-1]["ended_at"] if videos else None,
        },
        "capture_coverage": capture_coverage,
        "common_apps": common_apps[:16],
        "common_workspaces": common_workspaces[:12],
        "common_projects": common_projects[:12],
        "observed_transitions": observed_transitions[:24],
        "stable_routines": stable_routines[:24],
        "workflow_candidates": workflow_candidates[:16],
        "recent_connected_sequences": recent_sequences,
        "readiness": {
            "stage": stage,
            "cross_video_context_ready": completed >= 2,
            "stable_routine_count": len(stable_routines),
            "recurring_transition_count": sum(
                1 for item in observed_transitions if item["video_count"] >= 2
            ),
            "workflow_candidate_count": len(workflow_candidates),
            "identity_model_ready": False,
            "control_ready": False,
            "approval_required": True,
            "reason": readiness_reason,
        },
    }
    return redact_secrets(profile)
