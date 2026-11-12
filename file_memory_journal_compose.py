#!/usr/bin/env python3
from __future__ import annotations

"""Journal paths, day collectors, and the markdown / narrative composers.

Split from the former ``file_memory_journal`` monolith without behavior
change.  This module answers "where does the journal live" and "what did the
day contain", then renders those facts: ``collect_day_entries``,
``_collect_learned`` and ``collect_terminal_sessions`` read the day out of the
database, and ``compose_markdown`` / ``compose_live_narrative`` /
``_capsule_ai`` turn it into prose.  No journal file is written here -- the
writers and the CLI edge stay in ``file_memory_journal``.
"""

import json
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

from file_memory_config import _resolve_base_dir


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
        WHERE saved_at >= ? AND saved_at < ?
          AND datetime(saved_at) >= datetime(?) AND datetime(saved_at) < datetime(?)
        ORDER BY datetime(saved_at) ASC
        """,
        ((start - timedelta(days=1)).date().isoformat(),
         (end + timedelta(days=1)).date().isoformat(), start.isoformat(), end.isoformat()),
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
          AND occurred_at >= ? AND occurred_at < ?
          AND datetime(occurred_at) >= datetime(?) AND datetime(occurred_at) < datetime(?)
        ORDER BY datetime(occurred_at) ASC
        """,
        ((day - timedelta(days=1)).isoformat(), (day + timedelta(days=2)).isoformat(), lower, upper),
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
