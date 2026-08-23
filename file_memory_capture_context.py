#!/usr/bin/env python3
from __future__ import annotations

"""Reconstruct *what the user was doing* at the moment of a capture.

A screenshot's AI caption answers "what is this image" ("Image of a server
room"). It never answers the question the user actually cares about: "what was I
doing at that second, and why did I grab this?" That answer is not in the pixels
— it is in the activity record around the capture timestamp: the frontmost app
and window, the terminal (Claude Code) session that was driving the work, the
CLI command running in the shell, and the other files captured in the same
minute. This module joins those signals by time and renders one human line.

Honest by construction: it only reports signals that were actually recorded. If
the collector lacks Accessibility/Screen-Recording permission the window title
is blank, so the line degrades to the app name + terminal intent rather than
inventing a richer story. It never fabricates context.
"""

from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Optional

# Apps that are frontmost transiently and say nothing about intent — never lead
# a "what were you doing" line with these.
_NOISE_APPS = {
    "UserNotificationCenter", "loginwindow", "WindowServer", "Dock",
    "Spotlight", "Control Center", "ControlCenter", "SystemUIServer",
    "coreautha", "universalaccessd", "List Capture",
    "universalAccessAuthWarn", "universalaccessauthwarn", "CoreServicesUIAgent",
    "TCC", "tccd", "askpermissiond",
}

# How far from the capture instant a signal is still "concurrent".
_APP_WINDOW_SECONDS = 300
_SHELL_WINDOW_SECONDS = 300
_NEARBY_CAPTURE_SECONDS = 90
# Terminal sessions are day-level anchors; still, a session more than this far
# from the capture is not credibly "what you were doing then".
_TERMINAL_GAP_SECONDS = 4 * 3600


def _parse_when(when) -> Optional[datetime]:
    if isinstance(when, datetime):
        return when
    if not when:
        return None
    text = str(when).strip().replace("Z", "")
    for fmt in ("%Y-%m-%dT%H:%M:%S.%f", "%Y-%m-%dT%H:%M:%S",
                "%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(text, fmt)
        except ValueError:
            continue
    return None


def _frontmost(conn, when: datetime) -> str:
    """App (and window title, when permission allows it) frontmost at `when`."""
    lower = (when - timedelta(seconds=_APP_WINDOW_SECONDS)).isoformat()
    rows = conn.execute(
        """
        SELECT app, window_title, occurred_at FROM activity_events
        WHERE event_type='app_activated'
          AND datetime(occurred_at) <= datetime(?)
          AND datetime(occurred_at) >= datetime(?)
        ORDER BY datetime(occurred_at) DESC LIMIT 25
        """,
        (when.isoformat(), lower),
    ).fetchall()
    for row in rows:
        app = (row["app"] or "").strip()
        if not app or app in _NOISE_APPS:
            continue
        title = (row["window_title"] or "").strip()
        if title and title.lower() != app.lower():
            return f"{app} — {title}"
        return app
    return ""


def _terminal_intent(conn, when: datetime) -> str:
    """The terminal (Claude Code) session driving work at `when`, if any.

    Terminal sessions are day-level anchors carrying the real intent; pick the
    one whose start most closely precedes the capture (falling back to the
    nearest that day)."""
    import json

    day = when.date()
    lower = datetime.combine(day, datetime.min.time()).isoformat()
    upper = (datetime.combine(day, datetime.min.time()) + timedelta(days=1)).isoformat()
    rows = conn.execute(
        """
        SELECT occurred_at, payload FROM activity_events
        WHERE source='list-terminal'
          AND datetime(occurred_at) >= datetime(?) AND datetime(occurred_at) < datetime(?)
        ORDER BY datetime(occurred_at) ASC
        """,
        (lower, upper),
    ).fetchall()
    best = None
    best_gap = None
    for row in rows:
        started = _parse_when(row["occurred_at"])
        if started is None:
            continue
        try:
            summary = (json.loads(row["payload"] or "{}").get("summary") or "").strip()
        except ValueError:
            summary = ""
        if not summary:
            continue
        # Prefer the most recent session that began at or before the capture;
        # if none precede it, the closest one that day still describes the work.
        gap = (when - started).total_seconds()
        if abs(gap) > _TERMINAL_GAP_SECONDS:
            continue
        keyed = (gap < 0, abs(gap))  # preceding sessions sort before later ones
        if best_gap is None or keyed < best_gap:
            best_gap, best = keyed, summary
    return best or ""


def _running_command(conn, when: datetime) -> str:
    import json

    lower = (when - timedelta(seconds=_SHELL_WINDOW_SECONDS)).isoformat()
    row = conn.execute(
        """
        SELECT payload FROM activity_events
        WHERE source='list-shell'
          AND datetime(occurred_at) <= datetime(?)
          AND datetime(occurred_at) >= datetime(?)
        ORDER BY datetime(occurred_at) DESC LIMIT 1
        """,
        (when.isoformat(), lower),
    ).fetchone()
    if not row:
        return ""
    try:
        command = (json.loads(row["payload"] or "{}").get("command") or "").strip()
    except ValueError:
        command = ""
    # Commands are stored hashed ("claude · sha256:…"); keep only the tool name.
    return command.split(" ")[0] if command else ""


def _nearby_captures(conn, when: datetime, exclude_path: Optional[str]) -> list:
    lower = (when - timedelta(seconds=_NEARBY_CAPTURE_SECONDS)).isoformat()
    upper = (when + timedelta(seconds=_NEARBY_CAPTURE_SECONDS)).isoformat()
    rows = conn.execute(
        """
        SELECT file_path FROM entries
        WHERE datetime(saved_at) >= datetime(?) AND datetime(saved_at) <= datetime(?)
        ORDER BY datetime(saved_at) ASC LIMIT 6
        """,
        (lower, upper),
    ).fetchall()
    names = []
    for row in rows:
        fp = row["file_path"] or ""
        if exclude_path and fp == exclude_path:
            continue
        name = Path(fp).name
        if name and name not in names:
            names.append(name)
    return names[:3]


def describe_capture_context(conn, when, *, exclude_path: Optional[str] = None) -> str:
    """One line: what the user was doing when this was captured (or "").

    Composed from the strongest signals available at `when`, richest first:
    frontmost app/window, the terminal session's intent, the running CLI, and
    files grabbed alongside it. Returns "" when nothing was recorded — callers
    must keep the visual caption in that case rather than show an empty story.
    """
    moment = _parse_when(when)
    if moment is None:
        return ""

    parts: list[str] = []
    frontmost = _frontmost(conn, moment)
    if frontmost:
        parts.append(f"In {frontmost}")

    intent = _terminal_intent(conn, moment)
    if intent:
        # Terminal summaries can be long; keep the line scannable.
        parts.append(f"working on: {intent[:140]}")

    command = _running_command(conn, moment)
    if command and (not frontmost or command.lower() not in frontmost.lower()):
        parts.append(f"running {command}")

    nearby = _nearby_captures(conn, moment, exclude_path)
    if nearby:
        parts.append("captured alongside " + ", ".join(nearby))

    return " · ".join(parts)
