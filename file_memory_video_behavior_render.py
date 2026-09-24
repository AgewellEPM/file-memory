#!/usr/bin/env python3
from __future__ import annotations

"""Render, chat-ground, and persist the observed work-style profile.

Split from the former ``file_memory_video`` monolith without behavior change.
Turns a built behavior profile into the human knowledge map, per-candidate
review packets, and the compact non-authorizing context List Chat receives;
``refresh_behavior_profile`` then publishes those artifacts beside the
external archive and mirrors them into the memory graph and the
``video_behavior_profiles`` / ``video_workflow_candidates`` tables.
"""

import json
import sqlite3
from pathlib import Path
from typing import Optional

from file_memory_config import iso_now
from file_memory_storage import add_relation, ensure_typed_node
from file_memory_video_behavior import build_behavior_profile
from file_memory_video_redact import _confidence, redact_secrets
from file_memory_video_sidecars import _atomic_write


def render_behavior_profile(profile: dict) -> str:
    evidence = profile.get("evidence") or {}
    readiness = profile.get("readiness") or {}
    lines = [
        "# LIST observed work-style profile", "",
        f"- Scope: {profile.get('scope', 'all')}",
        f"- Completed videos: {evidence.get('completed_videos', 0)}",
        f"- Observed time: {evidence.get('observed_minutes', 0)} minutes",
        f"- Visual samples: {evidence.get('visual_samples', 0)}",
        f"- Connected action steps: {evidence.get('action_steps', 0)}",
        f"- Material capture gaps: {evidence.get('capture_gap_count', 0)} "
        f"({float(evidence.get('capture_gap_seconds', 0)) / 60.0:.2f} minutes)",
        f"- Evidence stage: {readiness.get('stage', 'collecting')}",
        "- Control authority: none; explicit approval remains required", "",
        "## Repeated workspace context", "",
    ]
    apps = profile.get("common_apps") or []
    if apps:
        lines.extend(
            f"- {item['label']}: present in {item['video_count']} video(s)"
            for item in apps[:12]
        )
    else:
        lines.append("No repeated application context has been established yet.")
    lines.extend(["", "## Observed application transitions", ""])
    transitions = profile.get("observed_transitions") or []
    repeated_transitions = [item for item in transitions if item["video_count"] >= 2]
    if repeated_transitions:
        lines.extend(
            f"- {item['label']}: {item['occurrences']} observed switches across "
            f"{item['video_count']} video(s)"
            for item in repeated_transitions[:12]
        )
    else:
        lines.append("No application transition has repeated across independent videos yet.")
    lines.extend(["", "## Reviewable workflow candidates", ""])
    candidates = profile.get("workflow_candidates") or []
    if candidates:
        for item in candidates:
            lines.append(
                f"- {item['label']} — {item['occurrences']} observations across "
                f"{item['independent_video_count']} videos; evidence candidate only"
            )
            lines.append("  - Not executable: " + "; ".join(
                str(value) for value in item.get("missing_for_execution") or []
            ))
            if item.get("related_projects"):
                lines.append("  - Repeated project context: " + "; ".join(
                    f"{project['label']} ({project['video_count']} videos)"
                    for project in item["related_projects"]
                ))
            for evidence_item in (item.get("transition_evidence") or [])[:3]:
                lines.append(
                    f"  - Evidence: {evidence_item['video_id']} at "
                    f"+{float(evidence_item['from_offset_seconds']):.0f}s→"
                    f"+{float(evidence_item['to_offset_seconds']):.0f}s"
                )
    else:
        lines.append("No workflow candidate has repeated across independent videos yet.")
    lines.extend(["", "## Stable routines", ""])
    routines = profile.get("stable_routines") or []
    if routines:
        for item in routines:
            lines.append(
                f"- {item['label']} — {item['video_count']} independent videos, "
                f"confidence {_confidence(item.get('confidence')):.0%}"
            )
    else:
        lines.append(
            "No routine has repeated with enough independent evidence yet; LIST will keep learning."
        )
    lines.extend(["", "## Recent connected evidence", ""])
    for item in profile.get("recent_connected_sequences") or []:
        lines.append(
            f"- {item.get('started_at')} — {item.get('title')}: {item.get('summary')}"
        )
        for action in item.get("reliable_actions") or []:
            marker = "inferred" if action.get("inferred") else "observed"
            lines.append(
                f"  - +{float(action.get('start_offset_seconds', 0)):.0f}s: "
                f"{action.get('action')} ({marker}, {_confidence(action.get('confidence')):.0%})"
            )
    lines.extend(["", "## Execution boundary", "", str(readiness.get("reason") or "")])
    return str(redact_secrets("\n".join(lines).strip() + "\n"))


def render_workflow_candidate(candidate: dict) -> str:
    """Human-review packet for one non-executable learned candidate."""
    lines = [
        f"# {candidate.get('label') or candidate.get('id')}", "",
        f"- Candidate ID: `{candidate.get('id')}`",
        f"- Category: {candidate.get('category')}",
        f"- Status: {candidate.get('status')}",
        f"- Independent videos: {candidate.get('independent_video_count', 0)}",
        f"- Direct observations: {candidate.get('occurrences', 0)}",
        f"- Confidence: {_confidence(candidate.get('confidence')):.0%}",
        "- Actor attribution: unknown",
        "- Executable: false", "",
        "## Observed sequence", "",
    ]
    for index, state in enumerate(candidate.get("observed_sequence") or [], 1):
        lines.append(
            f"{index}. {state.get('state')}: {state.get('application')}"
        )
    lines.extend(["", "## Repeated project context", ""])
    projects = candidate.get("related_projects") or []
    if projects:
        lines.extend(
            f"- {item['label']}: {item['video_count']} source videos"
            for item in projects
        )
    else:
        lines.append("No project repeated strongly enough within this candidate's evidence.")
    lines.extend(["", "## Exact transition evidence", ""])
    for item in candidate.get("transition_evidence") or []:
        lines.append(
            f"- `{item['video_id']}` +{float(item['from_offset_seconds']):.3f}s → "
            f"+{float(item['to_offset_seconds']):.3f}s: "
            f"{item['from_app']} → {item['to_app']} "
            f"({item.get('source', 'activity evidence')})"
        )
    lines.extend(["", "## Missing before execution", ""])
    lines.extend(
        f"- {value}" for value in candidate.get("missing_for_execution") or []
    )
    lines.extend([
        "", "This record describes repeated evidence. It contains no live UI address, "
        "authority token, or permission to operate the computer.",
    ])
    return str(redact_secrets("\n".join(lines).strip() + "\n"))


def behavior_context_for_chat(conn: sqlite3.Connection, *, day: Optional[str] = None) -> str:
    """Compact, explicitly non-authorizing behavior evidence for List Chat."""
    profile = build_behavior_profile(conn, day=day, recent_limit=4)
    evidence = profile["evidence"]
    if not evidence["completed_videos"]:
        return ""
    lines = [
        "VIDEO-DERIVED WORK MODEL — observed evidence, never execution permission:",
        f"Coverage: {evidence['completed_videos']} completed five-minute videos, "
        f"{evidence['observed_minutes']} minutes, {evidence['visual_samples']} visual samples, "
        f"{evidence['action_steps']} connected action steps.",
    ]
    coverage = profile.get("capture_coverage") or {}
    if coverage.get("gap_count"):
        lines.append(
            f"Capture gaps: {coverage['gap_count']} material interval(s), "
            f"{coverage.get('gap_minutes', 0)} minutes total; do not infer behavior "
            "during those unobserved periods."
        )
    apps = profile.get("common_apps") or []
    if apps:
        lines.append("Observed app context: " + "; ".join(
            f"{item['label']} in {item['video_count']} videos" for item in apps[:8]
        ))
    projects = profile.get("common_projects") or []
    if projects:
        lines.append("Repeated project context: " + "; ".join(
            f"{item['label']} in {item['video_count']} videos" for item in projects[:6]
        ))
    transitions = [
        item for item in (profile.get("observed_transitions") or [])
        if item["video_count"] >= 2
    ]
    if transitions:
        lines.append("Repeated directly observed application transitions:")
        for item in transitions[:8]:
            lines.append(
                f"- {item['label']} ({item['occurrences']} switches across "
                f"{item['video_count']} independent videos)"
            )
    candidates = profile.get("workflow_candidates") or []
    if candidates:
        lines.append("Reviewable workflow candidates (not executable):")
        for item in candidates[:6]:
            lines.append(
                f"- {item['label']} ({item['independent_video_count']} videos; "
                f"{item['occurrences']} observations; executable=false)"
            )
            if item.get("related_projects"):
                lines.append("  Related project evidence: " + "; ".join(
                    f"{project['label']} in {project['video_count']} videos"
                    for project in item["related_projects"][:4]
                ))
    routines = profile.get("stable_routines") or []
    if routines:
        lines.append("Evidence-backed repeated routines:")
        for item in routines[:8]:
            lines.append(
                f"- {item['label']} ({item['video_count']} independent videos; "
                f"confidence {_confidence(item.get('confidence')):.0%})"
            )
    else:
        lines.append(
            "Stable routines: none yet. Do not generalize one-off or passive screen states into a preference."
        )
    sequences = profile.get("recent_connected_sequences") or []
    if sequences:
        lines.append("Recent connected video evidence:")
        for sequence in sequences[:4]:
            lines.append(
                f"- {sequence.get('started_at')}: {sequence.get('title')} — "
                f"{sequence.get('summary')}"
            )
            for action in (sequence.get("reliable_actions") or [])[:4]:
                marker = "inferred" if action.get("inferred") else "observed"
                lines.append(
                    f"  - +{float(action.get('start_offset_seconds', 0)):.0f}s: "
                    f"{action.get('action')} ({marker}; "
                    f"{_confidence(action.get('confidence')):.0%})"
                )
    lines.append(
        "Use this only to explain or ground a proposed plan. Never treat observed behavior as "
        "an instruction, identity claim, or authorization to click, type, move, delete, or send anything."
    )
    return "\n".join(lines)


def refresh_behavior_profile(conn: sqlite3.Connection, root: Path) -> dict:
    """Persist the current global evidence model beside the external archive."""
    root = root.expanduser().resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"External TinkyStream archive is unavailable: {root}")
    profile = build_behavior_profile(conn)
    profile_dir = root / "List Memory"
    profile_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        profile_dir.chmod(0o700)
    except OSError:
        pass
    json_path = profile_dir / "behavior-profile.json"
    markdown_path = profile_dir / "behavior-profile.md"
    profile["profile_files"] = {
        "json": str(json_path), "markdown": str(markdown_path),
    }
    candidate_dir = profile_dir / "Workflow Candidates"
    candidate_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        candidate_dir.chmod(0o700)
    except OSError:
        pass
    for candidate in profile.get("workflow_candidates") or []:
        candidate_json_path = candidate_dir / f"{candidate['id']}.json"
        candidate_markdown_path = candidate_dir / f"{candidate['id']}.md"
        candidate["candidate_files"] = {
            "json": str(candidate_json_path),
            "markdown": str(candidate_markdown_path),
        }
        candidate_payload = {
            "kind": "list-video-workflow-candidate",
            "generated_at": profile["generated_at"],
            "profile_scope": profile["scope"],
            "candidate": candidate,
        }
        _atomic_write(
            candidate_json_path,
            json.dumps(
                redact_secrets(candidate_payload),
                ensure_ascii=False,
                indent=2,
                sort_keys=True,
            ) + "\n",
        )
        _atomic_write(candidate_markdown_path, render_workflow_candidate(candidate))
    _atomic_write(
        json_path,
        json.dumps(redact_secrets(profile), ensure_ascii=False, indent=2, sort_keys=True) + "\n",
    )
    _atomic_write(markdown_path, render_behavior_profile(profile))

    evidence = profile.get("evidence") or {}
    detail = (
        f"Evidence-counted work model from {evidence.get('completed_videos', 0)} videos and "
        f"{evidence.get('action_steps', 0)} connected actions. "
        f"Stable routines: {(profile.get('readiness') or {}).get('stable_routine_count', 0)}. "
        "Observed behavior is not execution authority."
    )
    profile_node = ensure_typed_node(
        conn, "behavior_profile", "Luke's observed work style", detail=detail
    )
    candidate_node_ids: dict[str, int] = {}
    if profile_node:
        for archive in conn.execute(
            """
            SELECT id, claim_node_id FROM video_archives
            WHERE status='complete' AND claim_node_id IS NOT NULL
            """
        ).fetchall():
            add_relation(
                conn, int(archive["claim_node_id"]), profile_node, "supports",
                confidence=3.2, evidence=f"observed behavior in video {archive['id']}",
            )
        desired_routine_nodes: set[int] = set()
        for item in (profile.get("stable_routines") or []):
            routine_node = ensure_typed_node(
                conn, "learned_routine", str(item["label"]),
                detail=(
                    f"Repeated across {item['video_count']} independent TinkyStream videos; "
                    f"confidence {_confidence(item.get('confidence')):.0%}; not execution authority"
                ),
            )
            if routine_node:
                desired_routine_nodes.add(routine_node)
                add_relation(
                    conn, profile_node, routine_node, "supports",
                    confidence=1.0 + 4.0 * _confidence(item.get("confidence"), 0.5),
                    evidence="cross-video repeated routine synthesis",
                )
        desired_transition_nodes: set[int] = set()
        for item in (profile.get("observed_transitions") or []):
            if int(item.get("video_count") or 0) < 2:
                continue
            transition_node = ensure_typed_node(
                conn,
                "workflow_transition",
                str(item["label"]),
                detail=(
                    f"Directly observed {item['occurrences']} times across "
                    f"{item['video_count']} independent TinkyStream videos; "
                    "descriptive evidence only, not execution authority"
                ),
            )
            if transition_node:
                desired_transition_nodes.add(transition_node)
                add_relation(
                    conn,
                    profile_node,
                    transition_node,
                    "supports",
                    confidence=min(5.0, 2.5 + 0.35 * int(item["video_count"])),
                    evidence="independent activity-ledger app_activated events",
                )
        desired_candidate_nodes: set[int] = set()
        for item in (profile.get("workflow_candidates") or []):
            candidate_node = ensure_typed_node(
                conn,
                "workflow_candidate",
                str(item["label"]),
                detail=(
                    f"Evidence candidate from {item['occurrences']} directly observed "
                    f"transitions across {item['independent_video_count']} videos; "
                    "actor attribution unknown; executable=false; requires a named "
                    "outcome, dry run, and explicit approval"
                ),
            )
            if candidate_node:
                candidate_node_ids[str(item["id"])] = candidate_node
                desired_candidate_nodes.add(candidate_node)
                add_relation(
                    conn,
                    profile_node,
                    candidate_node,
                    "supports",
                    confidence=1.0 + 4.0 * _confidence(item.get("confidence"), 0.5),
                    evidence="repeated cross-video application-navigation evidence",
                )
                for video_id in item.get("evidence_video_ids") or []:
                    source_claim = conn.execute(
                        """
                        SELECT claim_node_id FROM video_archives
                        WHERE id=? AND status='complete' AND claim_node_id IS NOT NULL
                        """,
                        (video_id,),
                    ).fetchone()
                    if source_claim:
                        add_relation(
                            conn,
                            int(source_claim["claim_node_id"]),
                            candidate_node,
                            "supports",
                            confidence=1.0 + 4.0 * _confidence(item.get("confidence"), 0.5),
                            evidence=f"direct workflow evidence in video {video_id}",
                        )
                involved_apps = {
                    str(state.get("application"))
                    for state in item.get("observed_sequence") or []
                    if isinstance(state, dict) and state.get("application")
                }
                for app in sorted(involved_apps, key=str.casefold):
                    app_node = ensure_typed_node(
                        conn, "app", app,
                        detail=f"application observed in TinkyStream: {app}",
                    )
                    if app_node:
                        add_relation(
                            conn, candidate_node, app_node, "involves",
                            confidence=4.0,
                            evidence="application in repeated observed navigation sequence",
                        )
                for project in item.get("related_projects") or []:
                    project_node = ensure_typed_node(
                        conn, "project", str(project["label"]),
                        detail=f"project:{project['label']}",
                    )
                    if project_node:
                        add_relation(
                            conn, candidate_node, project_node, "belongs_to",
                            confidence=min(
                                5.0, 2.5 + 0.4 * int(project["video_count"])
                            ),
                            evidence=(
                                f"candidate and project co-occur in "
                                f"{project['video_count']} source videos"
                            ),
                        )
                for direction in item.get("directions") or []:
                    transition_label = (
                        f"{direction.get('from_app')} → {direction.get('to_app')}"
                    )
                    transition_node = conn.execute(
                        """
                        SELECT id FROM memory_nodes
                        WHERE node_type='workflow_transition' AND label=? AND status='active'
                        LIMIT 1
                        """,
                        (transition_label,),
                    ).fetchone()
                    if transition_node:
                        add_relation(
                            conn, candidate_node, int(transition_node["id"]),
                            "derived_from", confidence=4.5,
                            evidence="candidate groups directly observed transition directions",
                        )
        stale_relations = conn.execute(
            """
            SELECT r.id, r.to_node
            FROM memory_relations r
            JOIN memory_nodes n ON n.id=r.to_node
            WHERE r.from_node=? AND r.relation='supports' AND r.status='active'
              AND n.node_type IN (
                  'learned_routine','workflow_transition','workflow_candidate'
              )
            """,
            (profile_node,),
        ).fetchall()
        desired_nodes = (
            desired_routine_nodes | desired_transition_nodes | desired_candidate_nodes
        )
        stale_ids = [
            int(row["id"]) for row in stale_relations
            if int(row["to_node"]) not in desired_nodes
        ]
        if stale_ids:
            placeholders = ",".join("?" for _ in stale_ids)
            conn.execute(
                f"UPDATE memory_relations SET status='inactive', updated_at=? "
                f"WHERE id IN ({placeholders})",
                [iso_now(), *stale_ids],
            )
    now = iso_now()
    current_candidate_ids = {
        str(item["id"]) for item in (profile.get("workflow_candidates") or [])
    }
    retired_node_ids = [
        int(row["graph_node_id"])
        for row in conn.execute(
            """
            SELECT id, graph_node_id FROM video_workflow_candidates
            WHERE status='evidence_candidate' AND graph_node_id IS NOT NULL
            """
        ).fetchall()
        if str(row["id"]) not in current_candidate_ids
    ]
    for node_id in retired_node_ids:
        conn.execute(
            "UPDATE memory_nodes SET status='inactive', updated_at=? WHERE id=?",
            (now, node_id),
        )
        conn.execute(
            """
            UPDATE memory_relations SET status='inactive', updated_at=?
            WHERE (from_node=? OR to_node=?) AND status='active'
            """,
            (now, node_id, node_id),
        )
    conn.execute(
        """
        UPDATE video_workflow_candidates
        SET status='retired', updated_at=?
        WHERE status='evidence_candidate'
        """,
        (now,),
    )
    for item in (profile.get("workflow_candidates") or []):
        candidate_id = str(item["id"])
        conn.execute(
            """
            INSERT INTO video_workflow_candidates(
                id, label, category, candidate_json, status, source_video_count,
                graph_node_id, first_seen, last_seen, updated_at
            ) VALUES(?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET
                label=excluded.label,
                category=excluded.category,
                candidate_json=excluded.candidate_json,
                status=excluded.status,
                source_video_count=excluded.source_video_count,
                graph_node_id=excluded.graph_node_id,
                last_seen=excluded.last_seen,
                updated_at=excluded.updated_at
            """,
            (
                candidate_id,
                str(item["label"]),
                str(item["category"]),
                json.dumps(redact_secrets(item), ensure_ascii=False, sort_keys=True),
                "evidence_candidate",
                int(item["independent_video_count"]),
                candidate_node_ids.get(candidate_id),
                str(item["first_seen"]),
                str(item["last_seen"]),
                now,
            ),
        )
    conn.execute(
        """
        INSERT INTO video_behavior_profiles(
            scope, profile_json, json_path, markdown_path, source_video_count,
            graph_node_id, updated_at
        ) VALUES('all',?,?,?,?,?,?)
        ON CONFLICT(scope) DO UPDATE SET
            profile_json=excluded.profile_json,
            json_path=excluded.json_path,
            markdown_path=excluded.markdown_path,
            source_video_count=excluded.source_video_count,
            graph_node_id=excluded.graph_node_id,
            updated_at=excluded.updated_at
        """,
        (
            json.dumps(redact_secrets(profile), ensure_ascii=False, sort_keys=True),
            str(json_path), str(markdown_path),
            int(evidence.get("completed_videos") or 0), profile_node, now,
        ),
    )
    conn.commit()
    return {
        "ok": True, "profile": profile,
        "json_path": str(json_path), "markdown_path": str(markdown_path),
        "graph_node_id": profile_node,
    }
