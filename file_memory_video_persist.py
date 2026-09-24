#!/usr/bin/env python3
from __future__ import annotations

"""Durable database and memory-graph projection of one analyzed video archive.

Split from the former ``file_memory_video`` monolith without behavior change.
Writes the time-aligned observation / action-chain / pattern tables, keeps the
video's ordinary memory entry in sync, and replaces the claim node's generated
graph edges (apps, projects, topics, goals, open loops, chained actions,
patterns) so re-analysis never accumulates stale assertions.
"""

import json
import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import Optional

from file_memory_config import iso_now
from file_memory_storage import add_relation, ensure_typed_node, remember_file
from file_memory_video_redact import (
    _clean_text,
    _confidence,
    _string_list,
    redact_secrets,
)
from file_memory_video_schema import _parse_instant


def _occurred_at(archive: sqlite3.Row, offset: float) -> str:
    started = _parse_instant(archive["started_at"])
    return (started + timedelta(seconds=float(offset))).isoformat(timespec="milliseconds")


def _retire_old_action_nodes(conn: sqlite3.Connection, video_id: str) -> None:
    rows = conn.execute(
        "SELECT graph_node_id FROM video_action_chains WHERE video_id=? AND graph_node_id IS NOT NULL",
        (video_id,),
    ).fetchall()
    node_ids = [int(row["graph_node_id"]) for row in rows]
    now = iso_now()
    for node_id in node_ids:
        conn.execute(
            "UPDATE memory_nodes SET status='inactive', updated_at=? WHERE id=? AND node_type='action'",
            (now, node_id),
        )
        conn.execute(
            "UPDATE memory_relations SET status='inactive', updated_at=? WHERE from_node=? OR to_node=?",
            (now, node_id, node_id),
        )


def _persist_timeline(conn: sqlite3.Connection, archive: sqlite3.Row,
                      minutes: list[dict], activity: list[dict], analysis: dict) -> None:
    video_id = str(archive["id"])
    _retire_old_action_nodes(conn, video_id)
    conn.execute("DELETE FROM video_observations WHERE video_id=?", (video_id,))
    conn.execute("DELETE FROM video_action_chains WHERE video_id=?", (video_id,))
    conn.execute("DELETE FROM video_patterns WHERE video_id=?", (video_id,))
    vision_sequence = 0
    for minute in minutes:
        for observation in minute.get("observations", []):
            offset = float(observation.get("offset_seconds", 0))
            conn.execute(
                """
                INSERT INTO video_observations(
                    video_id, sequence, offset_seconds, occurred_at, source,
                    event_type, factual_description, visible_text, apps,
                    evidence, confidence, inferred
                ) VALUES(?,?,?,?,?,'visual_sample',?,?,?,?,?,?)
                """,
                (
                    video_id, vision_sequence, offset, _occurred_at(archive, offset), "vision",
                    _clean_text(observation.get("factual_description"), 1200),
                    json.dumps(_string_list(observation.get("visible_text"), 12), ensure_ascii=False),
                    json.dumps(_string_list(observation.get("apps"), 12), ensure_ascii=False),
                    f"video frame near +{offset:g}s",
                    _confidence(observation.get("confidence"), 0.4),
                    1 if observation.get("inferred") else 0,
                ),
            )
            vision_sequence += 1
    for sequence, event in enumerate(activity):
        offset = float(event.get("offset_seconds", 0))
        conn.execute(
            """
            INSERT INTO video_observations(
                video_id, sequence, offset_seconds, occurred_at, source,
                event_type, factual_description, visible_text, apps,
                evidence, confidence, inferred
            ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)
            """,
            (
                video_id, sequence, offset, _occurred_at(archive, offset), "activity",
                str(event.get("event_type") or "activity"),
                _clean_text(event.get("factual_description"), 1200), "[]",
                json.dumps(_string_list(event.get("apps"), 12), ensure_ascii=False),
                _clean_text(event.get("evidence"), 500),
                _confidence(event.get("confidence"), 0.7),
                1 if event.get("inferred") else 0,
            ),
        )
    for sequence, step in enumerate(analysis.get("action_chain", [])):
        conn.execute(
            """
            INSERT INTO video_action_chains(
                video_id, sequence, start_offset_seconds, end_offset_seconds,
                action, intent, outcome, evidence, confidence, inferred
            ) VALUES(?,?,?,?,?,?,?,?,?,?)
            """,
            (
                video_id, sequence, float(step.get("start_offset_seconds", 0)),
                float(step.get("end_offset_seconds", 0)), _clean_text(step.get("action"), 1200),
                _clean_text(step.get("intent"), 800) or None,
                _clean_text(step.get("outcome"), 800) or None,
                json.dumps(_string_list(step.get("evidence"), 24), ensure_ascii=False),
                _confidence(step.get("confidence"), 0.45),
                1 if step.get("inferred", True) else 0,
            ),
        )
    for sequence, pattern in enumerate(analysis.get("recurring_patterns", [])):
        conn.execute(
            """
            INSERT INTO video_patterns(
                video_id, sequence, pattern_type, label, detail, evidence, confidence
            ) VALUES(?,?,'behavior',?,?,?,?)
            """,
            (
                video_id, sequence, _clean_text(pattern.get("label"), 220),
                _clean_text(pattern.get("description"), 1200),
                json.dumps(_string_list(pattern.get("evidence"), 24), ensure_ascii=False),
                _confidence(pattern.get("confidence"), 0.4),
            ),
        )
    conn.commit()


def _latest_dedicated_entry(conn: sqlite3.Connection, video_path: str) -> Optional[int]:
    row = conn.execute(
        """
        SELECT id FROM entries WHERE file_path=? AND COALESCE(tags,'') LIKE '%tinkystream-video%'
        ORDER BY datetime(saved_at) DESC LIMIT 1
        """,
        (video_path,),
    ).fetchone()
    return int(row["id"]) if row else None


def _entry_notes(analysis: dict) -> str:
    """Search/Chat projection of the rich video tables onto an ordinary entry."""
    parts = [_clean_text(analysis.get("detailed_description"), 8000)]
    goal = analysis.get("overall_goal") if isinstance(analysis.get("overall_goal"), dict) else {}
    if goal.get("value"):
        parts.extend(["Possible overall goal (inferred):", _clean_text(goal.get("value"), 1000)])
    actions = analysis.get("action_chain") if isinstance(analysis.get("action_chain"), list) else []
    if actions:
        parts.append("Connected action chain:")
        for index, step in enumerate(actions[:40], 1):
            if not isinstance(step, dict):
                continue
            line = (
                f"{index}. +{float(step.get('start_offset_seconds', 0)):.0f}s–"
                f"+{float(step.get('end_offset_seconds', 0)):.0f}s: "
                f"{_clean_text(step.get('action'), 700)}"
            )
            if step.get("intent"):
                line += f" Possible intent: {_clean_text(step.get('intent'), 400)}"
            if step.get("outcome"):
                line += f" Outcome: {_clean_text(step.get('outcome'), 400)}"
            parts.append(line)
    patterns = analysis.get("recurring_patterns") \
        if isinstance(analysis.get("recurring_patterns"), list) else []
    if patterns:
        parts.append("Behavioral patterns:")
        for item in patterns[:24]:
            if isinstance(item, dict):
                parts.append(
                    f"- {_clean_text(item.get('label'), 220)}: "
                    f"{_clean_text(item.get('description'), 700)}"
                )
    open_loops = _string_list(analysis.get("open_loops"), 24)
    if open_loops:
        parts.append("Open loops:")
        parts.extend(f"- {item}" for item in open_loops)
    return str(redact_secrets("\n".join(part for part in parts if part)))[:24000]


def _remember_and_graph(conn: sqlite3.Connection, archive: sqlite3.Row, analysis: dict) -> tuple[int, int]:
    video = Path(str(archive["video_path"]))
    entry_id = archive["entry_id"] or _latest_dedicated_entry(conn, str(video))
    tags = ["tinkystream-video", "screen-recording", "five-minute-archive", archive["local_day"]]
    tags.extend(_string_list(analysis.get("topics"), 12))
    tags_text = ",".join(dict.fromkeys(tag for tag in tags if tag))
    notes = _entry_notes(analysis)
    if entry_id is None:
        entry_id = remember_file(
            conn, video,
            summary=str(analysis.get("summary") or analysis.get("title") or video.name),
            why="Automatic local transcript of a finalized five-minute TinkyStream archive.",
            linked_to=(analysis.get("projects") or ["TinkyStream Archive"])[0],
            origin="TinkyStream full physical stream on PRO-G40",
            importance=3,
            tags=tags_text,
            notes=notes,
            finder_tags=False,
        )
    else:
        conn.execute(
            """
            UPDATE entries SET summary=?, why=?, linked_to=?, origin=?, tags=?, notes=?
            WHERE id=?
            """,
            (
                str(analysis.get("summary") or analysis.get("title") or video.name),
                "Automatic local transcript of a finalized five-minute TinkyStream archive.",
                (analysis.get("projects") or ["TinkyStream Archive"])[0],
                "TinkyStream full physical stream on PRO-G40", tags_text, notes, entry_id,
            ),
        )
        conn.commit()
    claim = conn.execute(
        "SELECT id FROM memory_nodes WHERE entry_id=? AND node_type='claim' LIMIT 1", (entry_id,)
    ).fetchone()
    if not claim:
        raise RuntimeError("video memory entry has no graph claim node")
    claim_id = int(claim["id"])
    now = iso_now()
    # This claim is a generated projection of one durable sidecar. Re-analysis
    # must replace its prior generated edges instead of accumulating stale app,
    # project, topic, goal, file-reference, action, or chronology assertions.
    # Incoming links from other memories are deliberately left untouched.
    conn.execute(
        """
        UPDATE memory_relations
        SET status='inactive', updated_at=?
        WHERE from_node=? AND status='active'
          AND to_node IN (
              SELECT id FROM memory_nodes
              WHERE node_type IN (
                  'app','project','topic','file_reference','goal','open_loop',
                  'behavior_pattern','action','claim'
              )
          )
          AND relation IN (
              'opened_with','belongs_to','has_topic','related_to','supports','evidence_for'
          )
        """,
        (now, claim_id),
    )
    for app in _string_list(analysis.get("apps"), 24):
        node = ensure_typed_node(conn, "app", app, detail=f"application observed in TinkyStream: {app}")
        if node:
            add_relation(conn, claim_id, node, "opened_with", confidence=3.4,
                         evidence=f"video transcript {archive['id']}")
    for project in _string_list(analysis.get("projects"), 24):
        node = ensure_typed_node(conn, "project", project, detail=f"project:{project}")
        if node:
            add_relation(conn, claim_id, node, "belongs_to", confidence=3.2,
                         evidence=f"video transcript {archive['id']}")
    for topic in _string_list(analysis.get("topics"), 32):
        node = ensure_typed_node(conn, "topic", topic, detail=f"topic:{topic}")
        if node:
            add_relation(conn, claim_id, node, "has_topic", confidence=3.0,
                         evidence=f"video transcript {archive['id']}")
    for file_reference in _string_list(analysis.get("files"), 48):
        existing_file = conn.execute(
            """
            SELECT id FROM memory_nodes
            WHERE status='active' AND node_type='file'
              AND (file_path=? OR lower(label)=lower(?))
            LIMIT 1
            """,
            (file_reference, file_reference),
        ).fetchone()
        node = int(existing_file["id"]) if existing_file else ensure_typed_node(
            conn, "file_reference", file_reference,
            detail=f"file or document visibly referenced by TinkyStream: {file_reference}",
        )
        if node:
            add_relation(
                conn, claim_id, node, "related_to", confidence=2.8,
                evidence=f"file reference extracted from video transcript {archive['id']}",
            )
    goal = analysis.get("overall_goal") if isinstance(analysis.get("overall_goal"), dict) else {}
    if goal.get("value"):
        node = ensure_typed_node(
            conn, "goal", _clean_text(goal.get("value"), 800),
            detail="inferred goal from time-aligned video and activity evidence",
        )
        if node:
            add_relation(
                conn, claim_id, node, "supports",
                confidence=1.0 + 4.0 * _confidence(goal.get("confidence"), 0.35),
                evidence=("inferred from video; " + "; ".join(
                    _string_list(goal.get("evidence"), 12)
                )).rstrip("; "),
            )
    for open_loop in _string_list(analysis.get("open_loops"), 24):
        node = ensure_typed_node(
            conn, "open_loop", open_loop,
            detail=f"unfinished thread identified in TinkyStream: {open_loop}",
        )
        if node:
            add_relation(
                conn, claim_id, node, "supports", confidence=2.6,
                evidence=f"open-loop synthesis from video {archive['id']}",
            )
    previous_action = conn.execute(
        """
        SELECT a.graph_node_id, v.id AS video_id
        FROM video_archives v
        JOIN video_action_chains a ON a.video_id=v.id
        JOIN memory_nodes n ON n.id=a.graph_node_id
        WHERE datetime(v.started_at) < datetime(?)
          AND v.status IN ('complete','partial')
          AND a.graph_node_id IS NOT NULL AND n.status='active'
        ORDER BY datetime(v.started_at) DESC, a.sequence DESC LIMIT 1
        """,
        (archive["started_at"],),
    ).fetchone()
    prior_action = int(previous_action["graph_node_id"]) if previous_action else None
    actions = conn.execute(
        "SELECT * FROM video_action_chains WHERE video_id=? ORDER BY sequence", (archive["id"],)
    ).fetchall()
    for row in actions:
        label = str(row["action"] or "Observed activity")[:180]
        detail = json.dumps({
            "video_id": archive["id"], "start": row["start_offset_seconds"],
            "end": row["end_offset_seconds"], "intent": row["intent"],
            "outcome": row["outcome"], "evidence": json.loads(row["evidence"] or "[]"),
            "inferred": bool(row["inferred"]),
        }, ensure_ascii=False, sort_keys=True)
        cur = conn.execute(
            """
            INSERT INTO memory_nodes(
                node_type, label, detail, confidence, temperature, touch_count,
                last_touched, created_at, updated_at, status
            ) VALUES('action',?,?,?,?,1,?,?,?,'active')
            """,
            (
                label, detail, 1.0 + 4.0 * _confidence(row["confidence"]), 3.0,
                now, now, now,
            ),
        )
        action_node = int(cur.lastrowid)
        conn.execute(
            "UPDATE video_action_chains SET graph_node_id=? WHERE id=?", (action_node, row["id"])
        )
        add_relation(
            conn, claim_id, action_node, "evidence_for",
            confidence=1.0 + 4.0 * _confidence(row["confidence"]),
            evidence=f"five-minute transcript offsets {row['start_offset_seconds']}-{row['end_offset_seconds']}",
        )
        if prior_action is not None:
            if previous_action is not None and int(row["sequence"]) == 0:
                chain_evidence = (
                    f"chronological continuation after the final action in video "
                    f"{previous_action['video_id']}"
                )
            else:
                chain_evidence = f"chronological action chain in video {archive['id']}"
            add_relation(
                conn, action_node, prior_action, "depends_on",
                confidence=2.8,
                evidence=chain_evidence,
            )
        prior_action = action_node
        previous_action = None
    patterns = conn.execute(
        "SELECT * FROM video_patterns WHERE video_id=? ORDER BY sequence", (archive["id"],)
    ).fetchall()
    for row in patterns:
        node = ensure_typed_node(
            conn, "behavior_pattern", row["label"],
            detail=str(row["detail"] or f"pattern:{row['label']}"),
        )
        if node:
            conn.execute("UPDATE video_patterns SET graph_node_id=? WHERE id=?", (node, row["id"]))
            add_relation(
                conn, claim_id, node, "supports",
                confidence=1.0 + 4.0 * _confidence(row["confidence"]),
                evidence=f"behavioral evidence from video {archive['id']}: {row['evidence']}",
            )
    previous = conn.execute(
        """
        SELECT claim_node_id, id, ended_at FROM video_archives
        WHERE datetime(started_at) < datetime(?) AND claim_node_id IS NOT NULL
          AND status IN ('complete','partial')
        ORDER BY datetime(started_at) DESC LIMIT 1
        """,
        (archive["started_at"],),
    ).fetchone()
    if previous and previous["claim_node_id"]:
        add_relation(
            conn, claim_id, int(previous["claim_node_id"]), "related_to", confidence=3.7,
            evidence=f"chronological continuation after TinkyStream archive {previous['id']}",
        )
    conn.commit()
    return int(entry_id), claim_id
