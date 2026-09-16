#!/usr/bin/env python3
from __future__ import annotations

"""Daily journal: what your computer saw today, written into the graph.

`journal` synthesizes the day's captured entries into a markdown journal in
<base_dir>/journal/, optionally narrated by the local model, then remembers
the journal itself and links every one of the day's entries to it
(evidence_for) — so the graph accumulates days, not just files, and ask/chat
can recall "what was I doing" at the day level.
"""

import argparse
import json
import os
import plistlib
import subprocess
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

from file_memory_config import _resolve_base_dir, parse_datetime

JOURNAL_AGENT_LABEL = "com.filememory.journal"
SCRIBE_AGENT_LABEL = "com.filememory.scribe"


def _journal_dir() -> Path:
    return _resolve_base_dir() / "journal"


def journal_path_for(day: date) -> Path:
    return _journal_dir() / f"{day.isoformat()}.md"


def collect_day_entries(conn, day: date) -> list:
    start = datetime.combine(day, datetime.min.time())
    end = start + timedelta(days=1)
    base = str(_resolve_base_dir())
    rows = conn.execute(
        """
        SELECT id, file_path, summary, why, linked_to, origin, importance, tags, saved_at
        FROM entries
        WHERE datetime(saved_at) >= datetime(?) AND datetime(saved_at) < datetime(?)
        ORDER BY datetime(saved_at) ASC
        """,
        (start.isoformat(), end.isoformat()),
    ).fetchall()
    # The capsule reports the user's files; the memory system's own
    # artifacts (previous journal versions, conversation logs) are meta.
    return [r for r in rows if not str(r["file_path"]).startswith(base)]


def _group_label(row) -> str:
    linked = (row["linked_to"] or "").strip()
    if linked:
        return linked
    tags = (row["tags"] or "").split(",")
    return tags[0].strip() if tags and tags[0].strip() else "misc"


IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".heic", ".webp", ".tiff", ".bmp"}


def _bar(share: float, width: int = 18) -> str:
    filled = max(1, round(share * width)) if share > 0 else 0
    return "\u2588" * filled + "\u2591" * (width - filled)


def _collect_learned(conn, day: date) -> list:
    rows = conn.execute(
        """
        SELECT label FROM memory_nodes
        WHERE node_type='context' AND status='active' AND date(created_at)=?
        ORDER BY datetime(created_at) ASC
        """,
        (day.isoformat(),),
    ).fetchall()
    return [r["label"] for r in rows]


def collect_terminal_sessions(conn, day: date) -> list:
    """Terminal (Claude Code) work anchors for the day — the signal the journal
    was blind to. Shared by the live day summary and the written journal so both
    the timeline and the judgment see the same evidence."""
    lower = datetime.combine(day, datetime.min.time()).isoformat()
    upper = (datetime.combine(day, datetime.min.time()) + timedelta(days=1)).isoformat()
    rows = conn.execute(
        """
        SELECT project_path, occurred_at, payload FROM activity_events
        WHERE source='list-terminal'
          AND datetime(occurred_at) >= datetime(?) AND datetime(occurred_at) < datetime(?)
        ORDER BY datetime(occurred_at) ASC
        """,
        (lower, upper),
    ).fetchall()
    sessions = []
    for event in rows:
        try:
            info = json.loads(event["payload"] or "{}")
        except ValueError:
            info = {}
        project = event["project_path"] or info.get("project") or ""
        sessions.append({
            "project": Path(project).name if project else "",
            "summary": (info.get("summary") or "").strip(),
            "time": (event["occurred_at"] or "")[11:16],
            "tool_uses": info.get("tool_uses") or 0,
            "human_messages": info.get("human_messages") or 0,
        })
    return sessions


def _capsule_ai(day: date, rows: list, learned: list, git_activity: list,
                terminal_sessions: Optional[list] = None) -> dict:
    """One model call -> {theme, mission, status, decisions[], next[], lessons[]}.
    Sections are skipped honestly when no provider answers.

    Terminal (Claude Code) sessions are first-class input here: they are usually
    the strongest signal of what the day was actually driving at, so the day's
    judgment must weigh them alongside captures and commits."""
    terminal_sessions = terminal_sessions or []
    from file_memory_providers import complete_text
    from file_memory_ai import _extract_json

    lines = [
        f"- {(r['saved_at'] or '')[11:16]} {Path(r['file_path']).name} "
        f"[{_group_label(r)}]: {r['summary'] or ''}"
        + (f" (why: {r['why']})" if r["why"] else "")
        for r in rows[:60]
    ]
    prompt = (
        f"You are compiling the user's private DAY CAPSULE for {day.isoformat()}. "
        "Below: every file captured today (time, project, what, why), the "
        "terminal (Claude Code) work sessions that usually carry the real intent, "
        "and facts learned from conversations. Return ONLY a JSON object with keys:\n"
        '  "theme": short punchy title for the day (max 6 words),\n'
        '  "mission": one sentence, what the day was driving at,\n'
        '  "status": one of "productive", "exploratory", "quiet", "grinding",\n'
        '  "decisions": array of short decision statements evident from the data (max 4, [] if none),\n'
        '  "next": array of up to 3 concrete next priorities implied by the data,\n'
        '  "lessons": array of up to 3 short lessons (may echo learned facts).\n'
        "Be direct and specific to the data. No markdown.\n\nCAPTURES:\n"
        + "\n".join(lines)
        + (
            "\n\nTERMINAL SESSIONS TODAY:\n" + "\n".join(
                f"- {s.get('time', '')} [{s.get('project', '')}] {s.get('summary', '')}"
                for s in terminal_sessions[:40] if s.get("summary")
            )
            if any(s.get("summary") for s in terminal_sessions) else ""
        )
        + ("\n\nLEARNED:\n" + "\n".join(f"- {l}" for l in learned) if learned else "")
        + (
            "\n\nGIT COMMITS TODAY:\n" + "\n".join(
                f"- {c['time']} [{repo['name']}] {c['subject']}"
                for repo in git_activity for c in repo["commits"][:20]
            )
            if git_activity else ""
        )
    )
    text, _used = complete_text(prompt)
    data = _extract_json(text) if text else None
    return data if isinstance(data, dict) else {}


def compose_markdown(day: date, rows: list, capsule: dict, learned: list,
                     conversations: int, git_activity: list,
                     terminal_sessions: Optional[list] = None) -> str:
    terminal_sessions = terminal_sessions or []
    status_icon = {"productive": "\U0001F7E2", "exploratory": "\U0001F50E",
                   "quiet": "\U0001F319", "grinding": "\U0001F9F1"}
    parts = [
        f"# \U0001F4C5 DAY CAPSULE \u2014 {day.isoformat()} ({day.strftime('%A')})",
        "",
    ]
    if capsule.get("theme"):
        parts.append(f"**Theme:** {capsule['theme']}")
    if capsule.get("mission"):
        parts.append(f"**Mission:** {capsule['mission']}")
    if capsule.get("status"):
        icon = status_icon.get(str(capsule["status"]).lower(), "")
        parts.append(f"**Status:** {icon} {str(capsule['status']).title()}")
    parts.append("")

    groups: dict = defaultdict(list)
    for row in rows:
        groups[_group_label(row)].append(row)
    total = max(1, len(rows))

    if not rows and not git_activity and not terminal_sessions:
        parts.append("No files were created or captured on this day, and no commits landed.")
        parts.append("")
        return "\n".join(parts)

    if rows:
        parts.append("## \U0001F4C2 PROJECTS")
        for label in sorted(groups, key=lambda k: -len(groups[k])):
            share = len(groups[label]) / total
            parts.append(f"### {label}  {_bar(share)}  {len(groups[label])} item(s)")
            for row in groups[label]:
                time_part = (row["saved_at"] or "")[11:16]
                parts.append(f"- {time_part} \u2014 **{Path(row['file_path']).name}**: {row['summary'] or ''}")
                if row["why"]:
                    parts.append(f"  - why: {row['why']}")
            parts.append("")

    captured = [r for r in rows if Path(r["file_path"]).suffix.lower() in IMAGE_EXTS]
    if captured:
        parts.append("## \U0001F4F8 CAPTURED")
        for row in captured:
            time_part = (row["saved_at"] or "")[11:16]
            parts.append(f"- {time_part} \u2014 **{Path(row['file_path']).name}**: {row['summary'] or ''}")
            if row["why"]:
                parts.append(f"  - why: {row['why']}")
            parts.append(f"![capture]({row['file_path']})")
        parts.append("")

    time_rollup = capsule.get("_time") or {}
    if time_rollup.get("total_seconds"):
        from file_memory_tracker import _fmt_hours

        parts.append("## \u23F1 TIME (tracked)")
        parts.append(f"Active: {_fmt_hours(time_rollup['total_seconds'])}")
        for project, secs in time_rollup.get("projects", [])[:6]:
            parts.append(f"- {_fmt_hours(secs)} \u2014 {project}")
        for file_path, secs in time_rollup.get("files", [])[:6]:
            parts.append(f"- {_fmt_hours(secs)} \u2014 {Path(file_path).name}")
        parts.append("")

    if git_activity:
        parts.append("## \U0001F528 BUILT (git)")
        for repo in git_activity:
            parts.append(
                f"### {repo['name']}  \u00b7  {len(repo['commits'])} commit(s)  \u00b7  "
                f"{repo['modified']} modified / {repo['created']} created / {repo['deleted']} deleted"
            )
            for commit in repo["commits"]:
                parts.append(f"- {commit['time']} \u2014 {commit['subject']}")
            parts.append("")

    described_terminal = [s for s in terminal_sessions if s.get("summary")]
    if described_terminal:
        total_tools = sum(int(s.get("tool_uses") or 0) for s in terminal_sessions)
        parts.append(
            f"## \U0001F5A5 TERMINAL ({len(terminal_sessions)} session"
            f"{'s' if len(terminal_sessions) != 1 else ''}"
            f"{f', {total_tools} tool actions' if total_tools else ''})"
        )
        for session in described_terminal:
            project = session.get("project") or ""
            tag = f" [{project}]" if project else ""
            parts.append(f"- {session.get('time', '')}{tag} \u2014 {session['summary']}")
        parts.append("")

    if capsule.get("decisions"):
        parts.append("## \U0001F9E0 DECISIONS")
        for item in capsule["decisions"][:4]:
            parts.append(f"- \u2713 {item}")
        parts.append("")

    lessons = capsule.get("lessons") or []
    if learned or lessons:
        parts.append("## \U0001F9E0 LEARNED TODAY")
        for fact in learned:
            parts.append(f"- {fact}")
        for lesson in lessons[:3]:
            if lesson not in learned:
                parts.append(f"- {lesson}")
        parts.append("")

    parts.append("## \U0001F552 TIMELINE")
    events = [
        ((row["saved_at"] or "")[11:16], f"{Path(row['file_path']).name}  [{_group_label(row)}]")
        for row in rows
    ]
    for repo in git_activity:
        for commit in repo["commits"]:
            events.append((commit["time"], f"\u2325 commit: {commit['subject']}  [{repo['name']}]"))
    for time_part, label in sorted(events, key=lambda e: e[0]):
        parts.append(f"- {time_part}  {label}")
    parts.append("")

    parts.append("## \U0001F4CA OUTPUT")
    total_commits = sum(len(r["commits"]) for r in git_activity)
    total_modified = sum(r["modified"] for r in git_activity)
    total_created = sum(r["created"] for r in git_activity)
    total_deleted = sum(r["deleted"] for r in git_activity)
    parts.append(
        f"Captures: {len(rows)} \u00b7 Projects: {len(groups)} \u00b7 "
        f"Screenshots: {len(captured)} \u00b7 Conversations: {conversations} \u00b7 "
        f"Learned: {len(learned)}"
    )
    if total_commits:
        parts.append(
            f"Commits: {total_commits} \u00b7 Files modified: {total_modified} \u00b7 "
            f"Created: {total_created} \u00b7 Deleted: {total_deleted}"
        )
    parts.append("")

    if capsule.get("next"):
        parts.append("## \U0001F3AF NEXT")
        for idx, item in enumerate(capsule["next"][:3], 1):
            parts.append(f"{idx}. {item}")
        parts.append("")

    return "\n".join(parts)


def _human_join(items: list[str]) -> str:
    items = [item for item in items if item]
    if not items:
        return ""
    if len(items) == 1:
        return items[0]
    if len(items) == 2:
        return f"{items[0]} and {items[1]}"
    return ", ".join(items[:-1]) + f", and {items[-1]}"


def _clean_fragment(value: str) -> str:
    text = " ".join((value or "").strip().split()).rstrip(". ")
    replacements = (
        ("Screenshot of a computer desktop", "the evolving computer desktop"),
        ("Screenshot of desktop", "the evolving computer desktop"),
        ("File: ", ""),
    )
    for old, new in replacements:
        if text.lower() == old.lower() or text.startswith(old):
            text = text.replace(old, new, 1)
    if text.startswith("Captured for "):
        text = text[len("Captured for "):]
    if text.startswith("Captured to "):
        text = text[len("Captured to "):]
    if text.startswith("Visual content shows "):
        text = "a visual reference showing " + text[len("Visual content shows "):]
    if text.startswith("To "):
        text = text[3:4].lower() + text[4:]
    if text.lower().startswith("screenshot ") and Path(text).suffix.lower() in IMAGE_EXTS:
        return ""
    return text


def compose_live_narrative(day: date, rows: list, time_rollup: dict,
                           git_activity: list, worktrees: list,
                           learned: list, conversations: int,
                           activity_timeline: Optional[list] = None,
                           terminal_sessions: Optional[list] = None) -> str:
    """Write a factual, readable in-progress account with no model call.

    This runs every few minutes, so it deliberately stays deterministic and
    local. The formal evening capsule can still add model-authored theme and
    decisions, but the UI never has to fall back to a metadata dump.
    """
    terminal_sessions = terminal_sessions or []
    if (not rows and not time_rollup.get("total_seconds") and not git_activity
            and not worktrees and not terminal_sessions):
        return (
            "The day is still quiet. List is watching for meaningful work—files, "
            "focused app sessions, conversations, and code changes—and will build "
            "this summary as the day takes shape."
        )

    project_counts = Counter(_group_label(row) for row in rows)
    # Concrete repository evidence leads the summary. Broad capture buckets
    # such as Desktop can add context, but must not outrank the project where
    # files actually changed.
    projects = []
    for repo in git_activity + worktrees:
        if repo["name"] not in projects:
            projects.append(repo["name"])
    for name, _count in project_counts.most_common():
        if name not in projects:
            projects.append(name)
        if len(projects) >= 3:
            break

    total_seconds = int(time_rollup.get("engaged_seconds")
                        or time_rollup.get("total_seconds") or 0)
    apps = [name for name, _seconds in time_rollup.get("apps", [])[:3]]
    screenshots = sum(
        1 for row in rows if Path(row["file_path"]).suffix.lower() in IMAGE_EXTS
    )
    first_parts = []
    if projects:
        first_parts.append(f"Work centered on {_human_join(projects)}.")
    if total_seconds:
        from file_memory_tracker import _fmt_hours

        engaged = f"List measured {_fmt_hours(total_seconds)} of engaged input"
        engaged += f" across {_human_join(apps)}" if apps else ""
        first_parts.append(engaged + ".")
    if time_rollup.get("mode") == "evidence":
        from file_memory_tracker import _fmt_hours

        observed = int(time_rollup.get("observed_seconds") or 0)
        if observed:
            first_parts.append(
                f"List has {_fmt_hours(observed)} of direct activity context for the day."
            )
    if rows:
        kinds = []
        if screenshots:
            kinds.append(f"{screenshots} visual capture{'s' if screenshots != 1 else ''}")
        non_images = len(rows) - screenshots
        if non_images:
            kinds.append(f"{non_images} file{'s' if non_images != 1 else ''}")
        first_parts.append(
            f"The record contains {_human_join(kinds)}."
            if kinds else
            f"The record contains {len(rows)} captured item{'s' if len(rows) != 1 else ''}."
        )

    second_parts = []

    commit_count = sum(len(repo["commits"]) for repo in git_activity)
    if commit_count:
        subjects = [commit["subject"] for repo in git_activity for commit in repo["commits"]]
        second_parts.append(
            f"Behind the scenes, {commit_count} commit{'s' if commit_count != 1 else ''} "
            f"landed, including {_human_join(subjects[:3])}."
        )
    if worktrees:
        work_bits = []
        for repo in worktrees[:3]:
            names = [Path(path).name for path in repo.get("files", [])[:3]]
            detail = f" in {_human_join(names)}" if names else ""
            work_bits.append(
                f"{repo['name']} has {repo['changes']} working-tree change"
                f"{'s' if repo['changes'] != 1 else ''}{detail}"
            )
        second_parts.append("Work still in motion: " + "; ".join(work_bits) + ".")
    commands = []
    for event in activity_timeline or []:
        if event.get("type") not in {"command_start", "command_end"}:
            continue
        detail = str(event.get("detail") or "").strip()
        if detail and detail not in commands:
            commands.append(detail)
    if commands:
        second_parts.append("Recent terminal work includes " + _human_join(commands[:2]) + ".")
    if conversations:
        second_parts.append(
            f"{conversations} conversation{'s' if conversations != 1 else ''} also "
            "fed context back into the day’s memory."
        )
    if terminal_sessions:
        count = len(terminal_sessions)
        described = []
        for session in terminal_sessions:
            summary = str(session.get("summary") or "").strip()
            project = str(session.get("project") or "").strip()
            if summary and project:
                described.append(f"{summary} ({project})")
            elif summary:
                described.append(summary)
            elif project:
                described.append(project)
            if len(described) >= 3:
                break
        lead = (f"{count} terminal session{'s' if count != 1 else ''} drove the "
                "day's work")
        if described:
            lead += ": " + _human_join(described)
        second_parts.append(lead + ".")

    first = " ".join(first_parts)
    return first + ("\n\n" + " ".join(second_parts) if second_parts else "")


def build_day_summary(conn, day: date) -> dict:
    """Structured live-day contract consumed by the native Days UI."""
    from file_memory_git import collect_git_activity, collect_worktree_activity
    from file_memory_tracker import _fmt_hours, collect_time

    rows = collect_day_entries(conn, day)
    base = str(_resolve_base_dir())
    internal_rows = conn.execute(
        """
        SELECT id, file_path, summary, why, linked_to, origin, importance, tags, saved_at
        FROM entries
        WHERE date(saved_at)=? AND file_path LIKE ?
          AND COALESCE(tags,'') NOT LIKE '%journal%'
          AND (COALESCE(tags,'') LIKE '%conversation%'
               OR COALESCE(tags,'') LIKE '%note%')
        ORDER BY datetime(saved_at) ASC
        """,
        (day.isoformat(), f"{base}%"),
    ).fetchall()
    display_rows = sorted(rows + list(internal_rows), key=lambda row: row["saved_at"] or "")
    from file_memory_activity import record_inferred_markers

    record_inferred_markers(conn, day, entries=display_rows)
    if day == date.today():
        record_inferred_markers(conn, day - timedelta(days=1))
    # Terminal sessions (Claude Code) are where the real work originates but
    # were invisible to the journal. Fast path: no model call, cached/redacted
    # summary only — the `terminal-scan` CLI fills real summaries out of band.
    from file_memory_terminal import record_terminal_markers

    try:
        record_terminal_markers(conn, day, summarize=False)
        if day == date.today():
            record_terminal_markers(conn, day - timedelta(days=1), summarize=False)
    except Exception:
        # A transcript read must never break the day summary.
        pass
    learned = _collect_learned(conn, day)
    git_activity = collect_git_activity(day)
    worktrees = collect_worktree_activity() if day == date.today() else []
    time_rollup = collect_time(conn, day)
    timeline_start = datetime.combine(day, datetime.min.time()).isoformat()
    timeline_end = (datetime.combine(day, datetime.min.time())
                    + timedelta(days=1)).isoformat()
    activity_rows = conn.execute(
        """
        SELECT id, event_type, occurred_at, app, window_title, doc_path,
               project_path, volume_path, inferred, payload, source
        FROM activity_events
        WHERE datetime(occurred_at) >= datetime(?) AND datetime(occurred_at) < datetime(?)
          AND event_type IN (
            'app_activated','input','command_start','command_end','file_changed',
            'volume_mounted','volume_unmounted','system_sleep','system_wake',
            'session_inactive','session_active','screen_capture','collector_started',
            'inferred_activity','session_start','session_end'
          )
        ORDER BY datetime(occurred_at) DESC LIMIT 160
        """,
        (timeline_start, timeline_end),
    ).fetchall()
    # File/build evidence is a first-class day surface, not merely a few
    # opportunistic items in the general activity timeline. Query it
    # separately so a busy day of app/terminal events cannot push all file
    # changes outside the timeline LIMIT before the UI sees them.
    changed_rows = conn.execute(
        """
        SELECT doc_path, project_path, occurred_at
        FROM activity_events
        WHERE datetime(occurred_at) >= datetime(?) AND datetime(occurred_at) < datetime(?)
          AND event_type='file_changed' AND doc_path IS NOT NULL AND doc_path != ''
        ORDER BY datetime(occurred_at) DESC LIMIT 600
        """,
        (timeline_start, timeline_end),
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
        WHERE date(saved_at)=? AND COALESCE(tags,'') LIKE '%conversation%'
        """,
        (day.isoformat(),),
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
        if not preview.is_file():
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


def live_summary_path(day: date) -> Path:
    return _resolve_base_dir() / "live" / f"{day.isoformat()}.json"


def write_live_summary(conn, day: date) -> tuple[Path, dict]:
    payload = build_day_summary(conn, day)
    path = live_summary_path(day)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)
    return path, payload


def write_journal(conn, day: date, *, use_ai: bool = True) -> tuple[Path, Optional[int]]:
    """Generate + store the journal; returns (path, entry_id or None)."""
    from file_memory_storage import add_entry_relation, remember_file

    from file_memory_git import collect_git_activity

    rows = collect_day_entries(conn, day)
    learned = _collect_learned(conn, day)
    git_activity = collect_git_activity(day)
    from file_memory_tracker import collect_time

    time_rollup = collect_time(conn, day)
    conversations = conn.execute(
        """
        SELECT COUNT(DISTINCT file_path) AS c FROM entries
        WHERE date(saved_at)=? AND COALESCE(tags,'') LIKE '%conversation%'
        """,
        (day.isoformat(),),
    ).fetchone()["c"]
    # Terminal work must be recorded before we read it, and must feed both the
    # judgment and the written page — otherwise a day spent entirely in the
    # terminal reads as empty.
    try:
        from file_memory_terminal import record_terminal_markers

        record_terminal_markers(conn, day, summarize=False)
    except Exception:
        pass
    terminal_sessions = collect_terminal_sessions(conn, day)
    capsule = (_capsule_ai(day, rows, learned, git_activity, terminal_sessions)
               if (use_ai and (rows or git_activity or terminal_sessions)) else {})
    capsule["_time"] = time_rollup

    path = journal_path_for(day)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        compose_markdown(day, rows, capsule, learned, conversations, git_activity,
                         terminal_sessions),
        encoding="utf-8",
    )

    if not rows:
        return path, None

    # A re-run of the same day supersedes the earlier journal version in the
    # graph instead of accumulating siblings.
    previous = conn.execute(
        "SELECT id FROM entries WHERE file_path=? ORDER BY datetime(saved_at) DESC LIMIT 1",
        (str(path),),
    ).fetchone()

    entry_id = remember_file(
        conn,
        path,
        f"Daily journal {day.isoformat()}: {len(rows)} captures",
        "Auto-generated daily journal of computer activity",
        "journal",
        "file_memory",
        3,
        "journal,daily",
        "",
        supersedes=str(previous["id"]) if previous else None,
        finder_tags=False,
    )
    # Every capture of the day becomes graph evidence for the journal claim,
    # excluding the journal entry itself (it is saved today too).
    for row in rows[:60]:
        if int(row["id"]) == entry_id:
            continue
        try:
            add_entry_relation(
                conn, str(row["id"]), str(entry_id), "evidence_for",
                confidence=3.0, evidence="captured this day",
            )
        except ValueError:
            continue
    conn.commit()
    return path, entry_id


def _journal_plist(hour: int, minute: int) -> dict:
    project_dir = Path(__file__).resolve().parent
    log_dir = _resolve_base_dir() / "logs"
    return {
        "Label": JOURNAL_AGENT_LABEL,
        "ProgramArguments": [
            "/usr/bin/python3", str(project_dir / "file_memory.py"), "journal",
        ],
        "StartCalendarInterval": {"Hour": hour, "Minute": minute},
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"},
        "StandardOutPath": str(log_dir / "journal.out.log"),
        "StandardErrorPath": str(log_dir / "journal.err.log"),
    }


def _scribe_plist(interval: int = 300) -> dict:
    project_dir = Path(__file__).resolve().parent
    log_dir = _resolve_base_dir() / "logs"
    return {
        "Label": SCRIBE_AGENT_LABEL,
        "ProgramArguments": [
            "/usr/bin/python3", str(project_dir / "file_memory.py"),
            "day-summary", "--write",
        ],
        "RunAtLoad": True,
        "StartInterval": max(60, int(interval)),
        "ProcessType": "Background",
        "LowPriorityIO": True,
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"},
        "StandardOutPath": str(log_dir / "scribe.out.log"),
        "StandardErrorPath": str(log_dir / "scribe.err.log"),
    }


def cmd_day_summary(args: argparse.Namespace) -> None:
    from file_memory_storage import ensure_db

    target = date.today()
    if getattr(args, "date", None):
        parsed = parse_datetime(args.date)
        target = parsed.date() if parsed else target
    conn = ensure_db()
    ai_error = None
    if getattr(args, "ai", False):
        try:
            write_ai_narrative(conn, target)
        except ValueError as exc:
            # Emit the payload regardless — the UI must keep working — but
            # carry the failure honestly instead of pretending a refresh.
            ai_error = str(exc)
    if getattr(args, "write", False):
        path, payload = write_live_summary(conn, target)
    else:
        path = live_summary_path(target)
        payload = build_day_summary(conn, target)
    if ai_error:
        payload["narrative_ai_error"] = ai_error
    if getattr(args, "json", False):
        print(json.dumps(payload, ensure_ascii=False, default=str))
    else:
        print(f"Live day summary refreshed: {path}")
        print(payload["narrative"])


def cmd_scribe(args: argparse.Namespace) -> None:
    action = getattr(args, "action", "status")
    domain = f"gui/{os.getuid()}"
    plist_path = Path.home() / "Library" / "LaunchAgents" / f"{SCRIBE_AGENT_LABEL}.plist"
    if action == "install":
        (_resolve_base_dir() / "logs").mkdir(parents=True, exist_ok=True)
        plist_path.parent.mkdir(parents=True, exist_ok=True)
        with open(plist_path, "wb") as handle:
            plistlib.dump(_scribe_plist(getattr(args, "interval", 300)), handle)
        subprocess.run(
            ["launchctl", "bootout", f"{domain}/{SCRIBE_AGENT_LABEL}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
        )
        result = subprocess.run(
            ["launchctl", "bootstrap", domain, str(plist_path)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=15,
        )
        if result.returncode != 0:
            raise ValueError(f"launchctl bootstrap failed: {result.stdout.strip()}")
        print(f"Live scribe armed: refreshes every {max(60, int(args.interval))} seconds")
        print(f"Draft: {_resolve_base_dir() / 'live' / 'YYYY-MM-DD.json'}")
        return
    if action == "uninstall":
        subprocess.run(
            ["launchctl", "bootout", f"{domain}/{SCRIBE_AGENT_LABEL}"],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15,
        )
        if plist_path.exists():
            plist_path.unlink()
        print("Live scribe disarmed.")
        return

    result = subprocess.run(
        ["launchctl", "print", f"{domain}/{SCRIBE_AGENT_LABEL}"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, timeout=15,
    )
    if not plist_path.exists():
        print("Live scribe is not installed. Run: file_memory.py scribe install")
    elif result.returncode == 0:
        state = "running" if "state = running" in result.stdout else "waiting between refreshes"
        print(f"Live scribe installed: {state}")
        print(f"Plist: {plist_path}")
    else:
        print("Live scribe is installed but not loaded. Re-run: file_memory.py scribe install")


def cmd_journal(args: argparse.Namespace) -> None:
    import os

    from file_memory_git import add_repo, registered_repos, remove_repo

    if getattr(args, "add_repo", None):
        repo = add_repo(args.add_repo)
        print(f"Registered git repo for daily capsules: {repo}")
        return
    if getattr(args, "remove_repo", None):
        remove_repo(args.remove_repo)
        print("Removed.")
        return
    if getattr(args, "list_repos", False):
        repos = registered_repos()
        if not repos:
            print("No git repos registered. Add one: journal --add-repo <path>")
        for repo in repos:
            print(f"  {repo}")
        return

    if getattr(args, "install_daily", False):
        plist_path = Path.home() / "Library" / "LaunchAgents" / f"{JOURNAL_AGENT_LABEL}.plist"
        plist_path.parent.mkdir(parents=True, exist_ok=True)
        (_resolve_base_dir() / "logs").mkdir(parents=True, exist_ok=True)
        with open(plist_path, "wb") as handle:
            plistlib.dump(_journal_plist(args.at_hour, args.at_minute), handle)
        domain = f"gui/{os.getuid()}"
        subprocess.run(["launchctl", "bootout", f"{domain}/{JOURNAL_AGENT_LABEL}"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        result = subprocess.run(["launchctl", "bootstrap", domain, str(plist_path)],
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, timeout=15)
        if result.returncode != 0:
            raise ValueError(f"launchctl bootstrap failed: {result.stdout.strip()}")
        print(f"Daily journal armed: writes every day at "
              f"{args.at_hour:02d}:{args.at_minute:02d} ({plist_path})")
        return

    if getattr(args, "uninstall_daily", False):
        plist_path = Path.home() / "Library" / "LaunchAgents" / f"{JOURNAL_AGENT_LABEL}.plist"
        subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{JOURNAL_AGENT_LABEL}"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        if plist_path.exists():
            plist_path.unlink()
        print("Daily journal disarmed.")
        return

    from file_memory_storage import ensure_db

    day = date.today()
    if getattr(args, "date", None):
        parsed = parse_datetime(args.date)
        day = parsed.date() if parsed else day

    conn = ensure_db()
    use_ai = not getattr(args, "no_ai", False)
    path, entry_id = write_journal(conn, day, use_ai=use_ai)
    if entry_id is None:
        print(f"No captures on {day.isoformat()} — wrote empty journal {path}")
    else:
        print(f"Journal written and remembered (entry {entry_id}): {path}")
        print(path.read_text()[:600])
    if use_ai and entry_id is not None:
        # Close the day with its model-authored narrative so the Days UI
        # never shows the boilerplate template for a finished day.
        try:
            record = write_ai_narrative(conn, day)
            print(f"Day narrative written by {record['provider']}.")
        except ValueError as exc:
            print(f"Day narrative not refreshed: {exc}")
