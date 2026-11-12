#!/usr/bin/env python3
from __future__ import annotations

"""The day summary and the AI narrative built on top of it.

Split from the former ``file_memory_journal`` monolith without behavior
change.  ``build_day_summary`` joins the day's entries, git activity, tracked
time, terminal sessions and inferred markers into one payload; the AI
narrative block (``ai_narrative_path``, ``_day_fingerprint``,
``load_ai_narrative``, ``_ai_narrative_prompt``, ``_clean_ai_narrative``,
``write_ai_narrative``) caches a local-model retelling of that same payload
and travels with it because the summary reads the cache back.
"""

import json
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

from file_memory_config import _resolve_base_dir
from file_memory_journal_compose import (
    IMAGE_EXTS,
    _collect_learned,
    collect_day_entries,
    collect_terminal_sessions,
    compose_live_narrative,
)


def build_day_summary(conn, day: date, *, refresh_evidence: bool = True) -> dict:
    """Structured live-day contract consumed by the native Days UI."""
    from file_memory_git import collect_git_activity, collect_worktree_activity
    from file_memory_tracker import _fmt_hours, collect_time

    rows = collect_day_entries(conn, day)
    base = str(_resolve_base_dir())
    candidate_lower = (day - timedelta(days=1)).isoformat()
    candidate_upper = (day + timedelta(days=2)).isoformat()
    internal_rows = conn.execute(
        """
        SELECT id, file_path, summary, why, linked_to, origin, importance, tags, saved_at
        FROM entries
        WHERE saved_at >= ? AND saved_at < ? AND date(saved_at)=? AND file_path LIKE ?
          AND COALESCE(tags,'') NOT LIKE '%journal%'
          AND (COALESCE(tags,'') LIKE '%conversation%'
               OR COALESCE(tags,'') LIKE '%note%')
        ORDER BY datetime(saved_at) ASC
        """,
        (candidate_lower, candidate_upper, day.isoformat(), f"{base}%"),
    ).fetchall()
    display_rows = sorted(rows + list(internal_rows), key=lambda row: row["saved_at"] or "")
    from file_memory_activity import record_inferred_markers

    if refresh_evidence:
        record_inferred_markers(conn, day, entries=display_rows)
        if day == date.today():
            record_inferred_markers(conn, day - timedelta(days=1))
    # Terminal sessions (Claude Code) are where the real work originates but
    # were invisible to the journal. Fast path: no model call, cached/redacted
    # summary only — the `terminal-scan` CLI fills real summaries out of band.
    from file_memory_terminal import record_terminal_markers

    try:
        if refresh_evidence:
            record_terminal_markers(conn, day, summarize=False)
            if day == date.today():
                record_terminal_markers(conn, day - timedelta(days=1), summarize=False)
    except Exception:
        # A transcript read must never break the day summary.
        pass
    learned = _collect_learned(conn, day)
    if refresh_evidence:
        git_activity = collect_git_activity(day)
        worktrees = collect_worktree_activity() if day == date.today() else []
    else:
        from file_memory_journal_evidence import recorded_git_activity
        git_activity = recorded_git_activity(conn, day)
        worktrees = []
    time_rollup = collect_time(conn, day, ingest=refresh_evidence)
    timeline_start = datetime.combine(day, datetime.min.time()).isoformat()
    timeline_end = (datetime.combine(day, datetime.min.time())
                    + timedelta(days=1)).isoformat()
    activity_rows = conn.execute(
        """
        SELECT id, event_type, occurred_at, app, window_title, doc_path,
               project_path, volume_path, inferred, payload, source
        FROM activity_events
        WHERE occurred_at >= ? AND occurred_at < ?
          AND datetime(occurred_at) >= datetime(?) AND datetime(occurred_at) < datetime(?)
          AND event_type IN (
            'app_activated','input','command_start','command_end','file_changed',
            'volume_mounted','volume_unmounted','system_sleep','system_wake',
            'session_inactive','session_active','screen_capture','collector_started',
            'inferred_activity','session_start','session_end'
          )
        ORDER BY datetime(occurred_at) DESC LIMIT 160
        """,
        (candidate_lower, candidate_upper, timeline_start, timeline_end),
    ).fetchall()
    # File/build evidence is a first-class day surface, not merely a few
    # opportunistic items in the general activity timeline. Query it
    # separately so a busy day of app/terminal events cannot push all file
    # changes outside the timeline LIMIT before the UI sees them.
    changed_rows = conn.execute(
        """
        SELECT doc_path, project_path, occurred_at
        FROM activity_events
        WHERE occurred_at >= ? AND occurred_at < ?
          AND datetime(occurred_at) >= datetime(?) AND datetime(occurred_at) < datetime(?)
          AND event_type='file_changed' AND doc_path IS NOT NULL AND doc_path != ''
        ORDER BY datetime(occurred_at) DESC LIMIT 600
        """,
        (candidate_lower, candidate_upper, timeline_start, timeline_end),
    ).fetchall()
    changed_candidates = []
    seen_changed_paths = set()
    captured_paths = {str(row["file_path"]) for row in display_rows}
    noisy_fragments = (
        "/.file_memory/", "/.git/", "/Library/Caches/", "/node_modules/",
        "/.DocumentRevisions-V100/", "/ollama/cache/",
    )
    noisy_suffixes = {".tmp", ".lock", ".wal", ".shm", ".qcow2", ".log", ".crdownload"}
    useful_suffixes = {
        ".swift", ".py", ".rs", ".c", ".h", ".m", ".mm", ".js", ".ts",
        ".tsx", ".jsx", ".sh", ".md", ".txt", ".json", ".yaml", ".yml",
        ".plist", ".xcodeproj", ".app", ".pkg", ".dmg", ".exe", ".dll",
        ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".png", ".jpg", ".jpeg",
    }
    for event in changed_rows:
        path = str(event["doc_path"])
        name = Path(path).name
        # Browser partials and hidden scratch files are transport noise, not
        # useful answers to “what did I create or build?”
        if (not name or name.startswith(".com.") or Path(path).suffix.lower() in noisy_suffixes
                or any(fragment in path for fragment in noisy_fragments)
                or path in captured_paths or path in seen_changed_paths
                or Path(path).is_dir()):
            continue
        seen_changed_paths.add(path)
        score = 0
        if path.startswith(str(Path.home()) + "/"): score += 4
        if Path(path).suffix.lower() in useful_suffixes: score += 4
        if event["project_path"]: score += 2
        changed_candidates.append((score, event["occurred_at"] or "", {
            "path": path,
            "project": event["project_path"],
            "occurred_at": event["occurred_at"],
            "change": "observed",
        }))
    changed_candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    changed_files = [item[2] for item in changed_candidates[:60]]
    activity_timeline = []
    seen_timeline = set()
    timeline_type_counts: Counter = Counter()
    labels = {
        "app_activated": "App opened",
        "input": "Interaction",
        "command_start": "Terminal task started",
        "command_end": "Terminal task finished",
        "file_changed": "File changed",
        "volume_mounted": "Drive connected",
        "volume_unmounted": "Drive disconnected",
        "system_sleep": "Mac slept",
        "system_wake": "Mac woke",
        "session_inactive": "Session locked",
        "session_active": "Session resumed",
        "screen_capture": "Context captured",
        "collector_started": "Tracking started",
        "inferred_activity": "Earlier work evidence",
        "session_start": "Work session started",
        "session_end": "Work session ended",
    }
    for event in activity_rows:
        try:
            details = json.loads(event["payload"] or "{}")
        except ValueError:
            details = {}
        raw_path = event["doc_path"] or event["volume_path"]
        command = details.get("command") if isinstance(details, dict) else None
        inferred_detail = details.get("subject") or details.get("summary") \
            if isinstance(details, dict) else None
        detail = command or inferred_detail or event["window_title"] or event["project_path"] \
            or (Path(raw_path).name if raw_path else "") or event["app"] or ""
        label = labels.get(event["event_type"], event["event_type"].replace("_", " ").title())
        if event["source"] == "list-terminal":
            label = "Terminal session"
            detail = details.get("summary") or details.get("project") or detail
        if event["event_type"] == "app_activated" and event["app"]:
            label = event["app"]
        elif event["event_type"] == "file_changed" and raw_path:
            label = f"Changed {Path(raw_path).name or raw_path}"
        elif event["event_type"].startswith("volume_") and raw_path:
            detail = raw_path
        minute = (event["occurred_at"] or "")[:16]
        dedupe = (event["event_type"], event["app"], raw_path, minute)
        if dedupe in seen_timeline:
            continue
        if event["event_type"] == "file_changed" and timeline_type_counts["file_changed"] >= 5:
            continue
        if event["event_type"] == "input" and timeline_type_counts["input"] >= 2:
            continue
        seen_timeline.add(dedupe)
        timeline_type_counts[event["event_type"]] += 1
        activity_timeline.append({
            "id": event["id"], "type": event["event_type"],
            "occurred_at": event["occurred_at"], "label": label,
            "detail": str(detail)[:180], "app": event["app"],
            "path": raw_path, "project": event["project_path"],
            "inferred": bool(event["inferred"]),
        })
        if len(activity_timeline) >= 20:
            break
    conversations = conn.execute(
        """
        SELECT COUNT(DISTINCT file_path) AS c FROM entries
        WHERE saved_at >= ? AND saved_at < ? AND date(saved_at)=?
          AND COALESCE(tags,'') LIKE '%conversation%'
        """,
        (candidate_lower, candidate_upper, day.isoformat()),
    ).fetchone()["c"]
    terminal_sessions = collect_terminal_sessions(conn, day)

    topic_counts: Counter = Counter()
    topic_labels = {}
    for row in rows:
        candidates = list((row["tags"] or "").split(","))
        if row["linked_to"]:
            candidates.append(row["linked_to"])
        for raw in candidates:
            label = raw.strip()
            if not label or label.lower() in {"png", "jpg", "jpeg", "image"}:
                continue
            key = label.lower()
            topic_counts[key] += 1
            topic_labels.setdefault(key, label)

    screenshots = sum(
        1 for row in rows if Path(row["file_path"]).suffix.lower() in IMAGE_EXTS
    )
    notes = sum(
        1 for row in display_rows
        if "note" in (row["tags"] or "").lower()
        or (Path(row["file_path"]).suffix.lower() in {".md", ".txt"}
            and "conversation" not in (row["tags"] or "").lower())
    )
    commits = sum(len(repo["commits"]) for repo in git_activity)
    working_changes = sum(repo["changes"] for repo in worktrees)
    projects_changed = len({repo.get("repo") or repo.get("name", "")
                            for repo in git_activity + worktrees if repo})
    active_seconds = int(time_rollup.get("engaged_seconds")
                         or time_rollup.get("total_seconds") or 0)
    signal = (len(rows) + conversations * 2 + commits * 2 + min(working_changes, 5)
              + len(terminal_sessions) * 2)
    collector_status = time_rollup.get("collector_status") or "unobserved"
    activity_signal = "Live" if collector_status == "healthy" else (
        "Gaps" if collector_status in {"stale", "legacy"} else collector_status.title()
    )

    payload = {
        "date": day.isoformat(),
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "evidence_refresh": "live-refresh" if refresh_evidence else "stored-snapshot",
        "narrative": compose_live_narrative(
            day, rows, time_rollup, git_activity, worktrees, learned, conversations,
            activity_timeline, terminal_sessions=terminal_sessions,
        ),
        "items_captured": len(display_rows),
        "screenshots": screenshots,
        "conversations": conversations,
        "terminal_sessions": terminal_sessions,
        "terminal_session_count": len(terminal_sessions),
        "notes": notes,
        "active_seconds": active_seconds,
        "active_time": _fmt_hours(active_seconds) if active_seconds else "—",
        # Kept for older clients; this is collector truth, never a claim about
        # the user's cognitive focus.
        "focus_level": activity_signal,
        "engaged_seconds": active_seconds,
        "engaged_time": _fmt_hours(active_seconds) if active_seconds else "—",
        "focused_seconds": int(time_rollup.get("focused_seconds") or 0),
        "focused_time": _fmt_hours(int(time_rollup.get("focused_seconds") or 0))
            if time_rollup.get("focused_seconds") else "—",
        "runtime_seconds": int(time_rollup.get("runtime_seconds") or 0),
        "runtime_time": _fmt_hours(int(time_rollup.get("runtime_seconds") or 0))
            if time_rollup.get("runtime_seconds") else "—",
        "session_seconds": int(time_rollup.get("session_seconds") or 0),
        "session_time": _fmt_hours(int(time_rollup.get("session_seconds") or 0))
            if time_rollup.get("session_seconds") else "—",
        "observed_seconds": int(time_rollup.get("observed_seconds") or 0),
        "observed_time": _fmt_hours(int(time_rollup.get("observed_seconds") or 0))
            if time_rollup.get("observed_seconds") else "—",
        "unknown_seconds": int(time_rollup.get("unknown_seconds") or 0),
        "unknown_time": _fmt_hours(int(time_rollup.get("unknown_seconds") or 0))
            if time_rollup.get("unknown_seconds") else "0m",
        "coverage_percent": float(time_rollup.get("coverage_percent") or 0),
        "tracking_since": time_rollup.get("tracking_since"),
        "last_observed_at": time_rollup.get("last_observed_at"),
        "collector_status": collector_status,
        "collector_message": time_rollup.get("collector_message") or "No collector evidence",
        "permissions": time_rollup.get("permissions") or {},
        "missing_permissions": time_rollup.get("missing_permissions") or [],
        "watch_roots": time_rollup.get("watch_roots") or {},
        "unavailable_roots": time_rollup.get("unavailable_roots") or [],
        "activity_event_count": int(time_rollup.get("event_count") or 0),
        "projects_changed": projects_changed,
        "work_session_seconds": int(time_rollup.get("work_session_seconds") or 0),
        "work_session_time": _fmt_hours(int(time_rollup.get("work_session_seconds") or 0))
            if time_rollup.get("work_session_seconds") else "—",
        "work_session_started_at": time_rollup.get("work_session_started_at"),
        "activity_timeline": activity_timeline,
        "changed_files": changed_files,
        "project_changes": [
            {
                "name": repo.get("name") or Path(repo.get("repo") or "").name,
                "repo": repo.get("repo"),
                "commits": repo.get("commits", []),
                "files": repo.get("files", []),
                "created": int(repo.get("created") or 0),
                "modified": int(repo.get("modified") or 0),
                "deleted": int(repo.get("deleted") or 0),
            }
            for repo in git_activity + worktrees
        ],
        "top_topics": [topic_labels[key] for key, _count in topic_counts.most_common(5)],
        "commits": commits,
        "working_changes": working_changes,
        "apps": [{"name": name, "seconds": seconds}
                 for name, seconds in time_rollup.get("apps", [])[:8]],
        "projects": [{"name": name, "seconds": seconds}
                     for name, seconds in time_rollup.get("projects", [])[:8]],
        "entries": [],
    }
    from file_memory_storage import ensure_preview_cache, preview_cache_path

    for row in display_rows:
        entry = dict(row)
        source = Path(entry["file_path"])
        preview = preview_cache_path(source)
        # Existing captures get repaired lazily when this process can read the
        # source; future captures are cached immediately by remember_file().
        if refresh_evidence and not preview.is_file():
            preview = ensure_preview_cache(source) or preview
        entry["thumbnail_path"] = str(preview) if preview.is_file() else None
        payload["entries"].append(entry)

    # Model-authored narrative overlay. Past days keep their written story
    # unconditionally (the data is settled). Today's data changes by the
    # minute (engaged time, captures), so a fingerprint mismatch alone must
    # not reject a story written moments ago — it goes stale only once it is
    # BOTH out of fingerprint and older than 30 minutes.
    payload["narrative_source"] = "live-template"
    ai_record = load_ai_narrative(day)
    if ai_record:
        recent = False
        try:
            written = datetime.fromisoformat(str(ai_record.get("generated_at")))
            recent = (datetime.now() - written) < timedelta(minutes=30)
        except (TypeError, ValueError):
            pass
        stale_today = (day == date.today() and not recent
                       and ai_record.get("fingerprint") != _day_fingerprint(payload))
        if stale_today:
            payload["narrative_ai_stale"] = True
        else:
            payload["narrative"] = str(ai_record["narrative"]).strip()
            payload["narrative_source"] = f"ai:{ai_record.get('provider') or 'unknown'}"
            payload["narrative_generated_at"] = ai_record.get("generated_at")
    return payload


# ---------------------------------------------------------------------------
# AI day narrative — model-authored, cached per day.
#
# The live template (compose_live_narrative) is deterministic on purpose, but
# that means every day opens with the same boilerplate. This layer lets the
# user's chosen model (`models use <provider> <model>`) write the day's actual
# story once, caches it beside the live draft, and build_day_summary overlays
# it whenever it is current. Past days keep their story forever.

def ai_narrative_path(day: date) -> Path:
    return _resolve_base_dir() / "live" / f"{day.isoformat()}-ai.json"


def _day_fingerprint(payload: dict) -> str:
    """Stable digest of the inputs that should change the day's story."""
    import hashlib

    basis = "|".join(str(payload.get(key) or "") for key in (
        "items_captured", "commits", "working_changes",
        "terminal_session_count", "conversations", "engaged_seconds",
    ))
    return hashlib.sha256(basis.encode("utf-8")).hexdigest()[:16]


def load_ai_narrative(day: date) -> Optional[dict]:
    try:
        data = json.loads(ai_narrative_path(day).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and str(data.get("narrative") or "").strip():
        return data
    return None


def _ai_narrative_prompt(day: date, payload: dict) -> str:
    lines = []
    for entry in payload.get("entries", [])[:40]:
        name = Path(str(entry.get("file_path") or "")).name
        summary = str(entry.get("summary") or "").strip()
        lines.append(f"- {name}: {summary}" if summary else f"- {name}")
    commits = [
        f"- [{change.get('name')}] {commit.get('subject')}"
        for change in payload.get("project_changes", [])
        for commit in change.get("commits", [])[:6]
    ]
    sessions = [
        f"- [{s.get('project')}] {s.get('summary')}"
        for s in payload.get("terminal_sessions", [])[:20]
        if str(s.get("summary") or "").strip()
    ]
    return (
        f"Write the private day journal narrative for {day.isoformat()} "
        f"({day.strftime('%A')}). Two short paragraphs of plain prose, "
        "specific to THIS day's evidence below. Name the real projects and "
        "what actually moved. Return ONLY the prose — no JSON, no lists, no "
        "headers, no markdown — and do not open with generic phrasing like "
        "'Work centered on'.\n\n"
        f"Engaged time: {payload.get('engaged_time')}. "
        f"Items captured: {payload.get('items_captured')}. "
        f"Commits: {payload.get('commits')}.\n"
        + ("\nCAPTURES:\n" + "\n".join(lines) if lines else "")
        + ("\n\nCOMMITS:\n" + "\n".join(commits) if commits else "")
        + ("\n\nTERMINAL SESSIONS:\n" + "\n".join(sessions) if sessions else "")
    )


def _clean_ai_narrative(text: str) -> str:
    """Models routinely ignore "plain prose" and return fenced or
    JSON-wrapped output. Unwrap it; return "" when no real prose is left."""
    text = text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip().startswith("```"):
            lines = lines[:-1]
        text = "\n".join(lines).strip()
    try:
        data = json.loads(text)
    except ValueError:
        return text

    def strings_in(node):
        if isinstance(node, str):
            return [node]
        if isinstance(node, dict):
            return [s for value in node.values() for s in strings_in(value)]
        if isinstance(node, list):
            return [s for value in node for s in strings_in(value)]
        return []

    # Models nest the prose arbitrarily deep ({"2026-09-07": {"summary":
    # ...}}); the longest string anywhere in the structure is the story.
    strings = strings_in(data)
    return max(strings, key=len).strip() if strings else ""


def write_ai_narrative(conn, day: date, provider: Optional[str] = None,
                       model: Optional[str] = None) -> dict:
    """Ask the user's chosen model for the day's story and cache it.

    Provider/model resolution goes through complete_text, so the saved
    `models use` choice applies. Raises ValueError when no provider answers
    or answers without real prose — callers must never pretend a narrative
    was refreshed.
    """
    from file_memory_providers import complete_text

    payload = build_day_summary(conn, day)
    text, used = complete_text(_ai_narrative_prompt(day, payload),
                               provider=provider, model=model)
    text = _clean_ai_narrative(text or "")
    if len(text) < 40:
        raise ValueError(
            "no AI provider produced a usable narrative; "
            "the day narrative was not refreshed"
        )
    record = {
        "date": day.isoformat(),
        "narrative": text,
        "provider": used,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "fingerprint": _day_fingerprint(payload),
    }
    path = ai_narrative_path(day)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(record, ensure_ascii=False, indent=2),
                         encoding="utf-8")
    temporary.replace(path)
    return record
