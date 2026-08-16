#!/usr/bin/env python3
from __future__ import annotations

"""Terminal-conversation evidence collector for LIST.

Claude Code writes every terminal session to
``~/.claude/projects/<encoded>/<uuid>.jsonl``. That is where Luke's real work
originates, yet the journal never saw it: it only knew about saved captures,
git commits, redacted shell-command timing, and native window observation. This
collector reads those transcripts *read-only*, derives one work-evidence anchor
per (session, day), and records it as an immutable inferred activity fact so the
day narrative and judgment reflect terminal work — without fabricating observed
time (same honesty contract as :func:`record_inferred_markers`).

Privacy is controlled by the activity setting ``conversation_capture``:

    off        - collector disabled; nothing is read or recorded.
    counts     - project, time span, and message/tool counts only. No text.
    redacted   - counts plus one truncated intent line (first human prompt).
    summarized - counts plus a neutral one-line *local-model* summary (default).
                 Falls back to the redacted line whenever the model is
                 unavailable, so an anchor is never lost.
    full       - counts, the intent line, and the human prompt text (local only).

Only transcripts modified on/after the requested day are opened, so a journal
build never scans the full history. Anchors are idempotent per (session, day)
and upgrade in place when a later scan produces a real model summary.
"""

import hashlib
import json
import os
import plistlib
import sqlite3
import subprocess
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Optional

from file_memory_activity import _iso, _local_naive, _project_for_path, activity_settings
from file_memory_config import _resolve_base_dir, iso_now

TERMINAL_SOURCE = "list-terminal"
TERMINAL_EVENT_TYPE = "inferred_activity"
TERMINAL_APP = "Claude Code"
CAPTURE_MODES = ("off", "counts", "redacted", "summarized", "full")

# Bounds that keep a journal build cheap and a model summary fast.
MAX_SESSIONS_PER_DAY = 200
MAX_INTENTS = 6
INTENT_CHARS = 200
SUMMARY_CHARS = 160
SUMMARY_CONTEXT_CHARS = 2000

_CLAUDE_PROJECTS = Path.home() / ".claude" / "projects"
# Injected/system user turns that are not human intent: tool-harness plumbing,
# reminders, and pasted notification blobs must never be mistaken for a prompt.
_NON_HUMAN_PREFIXES = (
    "[system]", "[request interrupted", "<command-", "<local-command",
    "<task-notification", "<system-reminder", "[system notification",
    "this is an automated", "caveat: the messages below",
)


def claude_projects_dir() -> Path:
    # Env override keeps the journal path hermetic under test and lets an
    # alternate Claude Code home be pointed at explicitly.
    override = os.environ.get("FILE_MEMORY_CLAUDE_PROJECTS")
    return Path(override) if override else _CLAUDE_PROJECTS


def _summary_cache_path() -> Path:
    return _resolve_base_dir() / "terminal" / "summaries.json"


def _load_cache() -> dict:
    path = _summary_cache_path()
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_cache(cache: dict) -> None:
    path = _summary_cache_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(cache, ensure_ascii=False, sort_keys=True), encoding="utf-8")
    tmp.replace(path)


def _extract_human_text(record: dict) -> Optional[str]:
    """Return the human-typed text of a user turn, or None if it is not one.

    Tool results, sidechain sub-agent turns, and injected system prompts are
    never human intent and must not drive the journal narrative.
    """
    if record.get("type") != "user" or record.get("isSidechain"):
        return None
    message = record.get("message")
    if not isinstance(message, dict) or message.get("role") != "user":
        return None
    content = message.get("content")
    text: Optional[str] = None
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts = []
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_result":
                return None  # a tool result is not a prompt
            if block.get("type") == "text" and block.get("text"):
                parts.append(str(block["text"]))
        text = "\n".join(parts) if parts else None
    if not text:
        return None
    stripped = text.strip()
    lowered = stripped.lower()
    if not stripped or any(lowered.startswith(p) for p in _NON_HUMAN_PREFIXES):
        return None
    return stripped


def _count_tool_uses(record: dict) -> int:
    if record.get("type") != "assistant":
        return 0
    message = record.get("message")
    if not isinstance(message, dict):
        return 0
    content = message.get("content")
    if not isinstance(content, list):
        return 0
    return sum(1 for b in content if isinstance(b, dict) and b.get("type") == "tool_use")


def _aggregate_session(path: Path, lower: datetime, upper: datetime) -> Optional[dict]:
    """Fold one transcript file into a per-day work aggregate, or None.

    ``lower``/``upper`` are local-naive day bounds. Only records whose local
    timestamp falls inside the day contribute; a long-lived session that spans
    several days yields a separate aggregate for each.
    """
    agg: Optional[dict] = None
    try:
        handle = path.open("r", encoding="utf-8")
    except OSError:
        return None
    with handle:
        for line in handle:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if not isinstance(record, dict):
                continue
            raw_ts = record.get("timestamp")
            if not raw_ts:
                continue
            try:
                when = _local_naive(raw_ts)
            except (ValueError, TypeError):
                continue
            if when < lower or when >= upper:
                continue
            rtype = record.get("type")
            if rtype not in ("user", "assistant"):
                continue
            if agg is None:
                agg = {
                    "session_id": record.get("sessionId") or path.stem,
                    "project_path": None,
                    "git_branch": None,
                    "first_ts": when,
                    "last_ts": when,
                    "messages": 0,
                    "human_messages": 0,
                    "assistant_messages": 0,
                    "tool_uses": 0,
                    "intents": [],
                }
            agg["messages"] += 1
            if when < agg["first_ts"]:
                agg["first_ts"] = when
            if when > agg["last_ts"]:
                agg["last_ts"] = when
            cwd = record.get("cwd")
            if cwd and not agg["project_path"]:
                agg["project_path"] = cwd
            branch = record.get("gitBranch")
            if branch and not agg["git_branch"]:
                agg["git_branch"] = branch
            if rtype == "assistant":
                agg["assistant_messages"] += 1
                agg["tool_uses"] += _count_tool_uses(record)
            else:
                human = _extract_human_text(record)
                if human is not None:
                    agg["human_messages"] += 1
                    if len(agg["intents"]) < MAX_INTENTS:
                        agg["intents"].append(human[:INTENT_CHARS])
    if agg is None:
        return None
    # A real interactive session always has at least one human prompt. Anything
    # else (headless sub-agent calls, LIST's own researcher turns) is noise.
    if agg["human_messages"] == 0:
        return None
    agg["first_ts"] = agg["first_ts"].isoformat(timespec="milliseconds")
    agg["last_ts"] = agg["last_ts"].isoformat(timespec="milliseconds")
    agg["content_hash"] = hashlib.sha256(
        f"{agg['last_ts']}|{agg['messages']}|{agg['tool_uses']}".encode("utf-8")
    ).hexdigest()[:16]
    return agg


def collect_day_sessions(day: date, *, projects_dir: Optional[Path] = None) -> list:
    """Return per-session work aggregates for ``day`` (most recent first)."""
    root = projects_dir or claude_projects_dir()
    if not root.is_dir():
        return []
    lower = datetime.combine(day, datetime.min.time())
    upper = lower + timedelta(days=1)
    lower_ts = lower.timestamp()
    candidates = []
    for path in root.glob("**/*.jsonl"):
        try:
            mtime = path.stat().st_mtime
        except OSError:
            continue
        # A file last modified before the day started has no events on the day.
        if mtime < lower_ts:
            continue
        candidates.append((mtime, path))
    candidates.sort(reverse=True)
    sessions = []
    for _mtime, path in candidates:
        if len(sessions) >= MAX_SESSIONS_PER_DAY:
            break
        agg = _aggregate_session(path, lower, upper)
        if agg is not None:
            sessions.append(agg)
    return sessions


def _redacted_line(agg: dict) -> str:
    intents = agg.get("intents") or []
    if not intents:
        return ""
    line = " ".join(intents[0].split())
    return line[:SUMMARY_CHARS]


def _model_summary(agg: dict) -> Optional[str]:
    """One neutral factual sentence from the local model, or None on failure."""
    intents = agg.get("intents") or []
    if not intents:
        return None
    project = Path(agg["project_path"]).name if agg.get("project_path") else "an unknown project"
    context = f"Project: {project}\nDeveloper prompts:\n" + "\n".join(
        f"- {i}" for i in intents
    )
    context = context[:SUMMARY_CONTEXT_CHARS]
    prompt = (
        "In ONE neutral factual sentence of at most 18 words, say what the "
        "developer worked on in this terminal session. No preamble, no quotes.\n\n"
        + context
    )
    try:
        from file_memory_providers import chat_complete

        reply, _provider = chat_complete(
            [{"role": "user", "content": prompt}], provider="local"
        )
    except Exception:
        return None
    if not reply:
        return None
    summary = " ".join(str(reply).strip().split())
    return summary[:SUMMARY_CHARS] if summary else None


def _summary_for(agg: dict, mode: str, cache: dict, *, summarize_now: bool) -> dict:
    """Resolve (summary, source) for one aggregate under the capture policy."""
    if mode == "counts":
        return {"summary": "", "source": "counts", "pending": False}
    redacted = _redacted_line(agg)
    if mode in ("redacted", "full"):
        return {"summary": redacted, "source": "redacted", "pending": False}
    # mode == "summarized"
    session_id = agg["session_id"]
    cached = cache.get(session_id)
    if (
        isinstance(cached, dict)
        and cached.get("content_hash") == agg["content_hash"]
        and cached.get("summary")
    ):
        return {"summary": cached["summary"][:SUMMARY_CHARS],
                "source": cached.get("source", "gemma"), "pending": False}
    if summarize_now:
        summary = _model_summary(agg)
        if summary:
            cache[session_id] = {
                "content_hash": agg["content_hash"],
                "summary": summary,
                "source": "local-model",
                "updated": iso_now(),
            }
            return {"summary": summary, "source": "local-model", "pending": False}
    # Model unavailable or deferred to a scan pass: keep the anchor, mark it.
    return {"summary": redacted, "source": "redacted-fallback", "pending": True}


def prune_summary_cache(*, retention_days: int = 90) -> int:
    """Drop cached summaries older than retention so the file can't grow forever."""
    cache = _load_cache()
    if not cache:
        return 0
    cutoff = (datetime.now() - timedelta(days=max(1, retention_days))).isoformat()
    kept = {sid: entry for sid, entry in cache.items()
            if isinstance(entry, dict) and str(entry.get("updated", "")) >= cutoff}
    removed = len(cache) - len(kept)
    if removed:
        _save_cache(kept)
    return removed


def _event_uuid(session_id: str, day: date) -> str:
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"list:terminal:{session_id}:{day.isoformat()}"))


def _upsert_terminal_event(conn, *, event_uuid: str, occurred_at: str, project_path: str,
                           window_title: str, payload: dict, confidence: float) -> bool:
    """Insert or update a terminal anchor. Updating lets a scan pass upgrade a
    redacted fallback to a real model summary in place."""
    cur = conn.execute(
        """
        INSERT INTO activity_events(
            event_uuid, source, event_type, occurred_at, app, window_title,
            project_path, confidence, inferred, payload, created_at
        ) VALUES(?,?,?,?,?,?,?,?,?,?,?)
        ON CONFLICT(event_uuid) DO UPDATE SET
            occurred_at=excluded.occurred_at,
            window_title=excluded.window_title,
            project_path=excluded.project_path,
            confidence=excluded.confidence,
            payload=excluded.payload
        """,
        (
            event_uuid, TERMINAL_SOURCE, TERMINAL_EVENT_TYPE, occurred_at,
            TERMINAL_APP, window_title, project_path,
            max(0.0, min(1.0, float(confidence))), 1,
            json.dumps(payload, ensure_ascii=False, sort_keys=True), iso_now(),
        ),
    )
    return cur.rowcount > 0


def record_terminal_markers(conn, day: date, *, summarize: bool = False,
                            settings: Optional[dict] = None,
                            projects_dir: Optional[Path] = None) -> dict:
    """Record one work-evidence anchor per terminal session active on ``day``.

    ``summarize=False`` (the journal path) never calls the model: it uses a
    cached summary or the redacted fallback so a build stays instant. The
    ``terminal-scan`` CLI passes ``summarize=True`` to fill the cache from the
    local model. Returns a small report dict.
    """
    settings = settings or activity_settings()
    mode = settings.get("conversation_capture", "summarized")
    if mode not in CAPTURE_MODES:
        mode = "summarized"
    if mode == "off":
        return {"mode": "off", "sessions": 0, "recorded": 0, "pending": 0}
    sessions = collect_day_sessions(day, projects_dir=projects_dir)
    cache = _load_cache() if mode == "summarized" else {}
    pending = 0
    # Phase 1 — resolve every summary WITHOUT touching the database. Model
    # calls can take seconds each; holding a WAL write lock across them would
    # starve the live List.app writer (and blow past busy_timeout). No lock is
    # held here.
    prepared = []
    for agg in sessions:
        resolved = _summary_for(agg, mode, cache, summarize_now=summarize)
        if resolved["pending"]:
            pending += 1
        project = agg.get("project_path") or ""
        name = Path(project).name if project else agg["session_id"][:8]
        branch = agg.get("git_branch")
        window_title = f"{name} ({branch})" if branch else name
        payload = {
            "basis": "terminal session",
            "session_id": agg["session_id"],
            "summary": resolved["summary"],
            "summary_source": resolved["source"],
            "project": project,
            "branch": branch,
            "messages": agg["messages"],
            "human_messages": agg["human_messages"],
            "assistant_messages": agg["assistant_messages"],
            "tool_uses": agg["tool_uses"],
            "first_ts": agg["first_ts"],
            "last_ts": agg["last_ts"],
        }
        if mode == "full":
            payload["intents"] = agg.get("intents") or []
        prepared.append({
            "event_uuid": _event_uuid(agg["session_id"], day),
            "occurred_at": _iso(agg["first_ts"]),
            "project_path": project,
            "window_title": window_title,
            "payload": payload,
        })
    if mode == "summarized" and summarize:
        _save_cache(cache)
    # Phase 2 — one short write burst, retried on lock. The always-on List.app
    # holds the single WAL writer intermittently; a periodic background job must
    # ride that out (busy_timeout) and, if it still loses the race, retry with
    # backoff rather than abandon the anchors.
    recorded = _write_prepared(conn, prepared)
    return {"mode": mode, "sessions": len(sessions), "recorded": recorded,
            "pending": pending, "summarized": summarize}


def _write_prepared(conn, prepared: list, *, attempts: int = 5) -> int:
    """Commit all prepared anchors in one transaction, retrying on a locked DB."""
    if not prepared:
        return 0
    conn.execute("PRAGMA busy_timeout=60000")
    delay = 1.0
    for attempt in range(attempts):
        try:
            for item in prepared:
                _upsert_terminal_event(conn, confidence=0.9, **item)
            conn.commit()
            return len(prepared)
        except sqlite3.OperationalError as exc:
            conn.rollback()
            if "locked" not in str(exc).lower() or attempt == attempts - 1:
                raise
            time.sleep(delay)
            delay = min(delay * 2, 8.0)
    return 0


# ---------------------------------------------------------------------------
# Scheduled backfill — a LaunchAgent keeps summaries current without the user
# thinking about it. StartInterval (not KeepAlive): run, exit, run again. The
# summary cache makes each repeat run cheap — only new/grown sessions call the
# model.

TERMINAL_AGENT_LABEL = "com.list.terminal-scan"
TERMINAL_SCAN_INTERVAL = 3600  # seconds (hourly)
TERMINAL_SCAN_DAYS = 2  # rolling window each run; older days are already cached


def _terminal_agent_plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{TERMINAL_AGENT_LABEL}.plist"


def _terminal_agent_plist(*, interval: int, days: int) -> dict:
    project_dir = Path(__file__).resolve().parent
    log_dir = _resolve_base_dir() / "logs"
    return {
        "Label": TERMINAL_AGENT_LABEL,
        "ProgramArguments": [
            "/usr/bin/python3", str(project_dir / "file_memory.py"),
            "activity", "terminal-scan", "--days", str(days),
        ],
        "RunAtLoad": True,
        "StartInterval": int(interval),
        "ProcessType": "Background",
        "EnvironmentVariables": {"PYTHONUNBUFFERED": "1"},
        "StandardOutPath": str(log_dir / "terminal-scan.out.log"),
        "StandardErrorPath": str(log_dir / "terminal-scan.err.log"),
    }


def install_terminal_scan_agent(*, interval: int = TERMINAL_SCAN_INTERVAL,
                                days: int = TERMINAL_SCAN_DAYS) -> Path:
    (_resolve_base_dir() / "logs").mkdir(parents=True, exist_ok=True)
    path = _terminal_agent_plist_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as handle:
        plistlib.dump(_terminal_agent_plist(interval=interval, days=days), handle)
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{domain}/{TERMINAL_AGENT_LABEL}"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
    result = subprocess.run(["launchctl", "bootstrap", domain, str(path)],
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, timeout=15)
    if result.returncode != 0:
        raise ValueError(f"launchctl bootstrap failed: {result.stdout.strip()}")
    return path


def uninstall_terminal_scan_agent() -> bool:
    domain = f"gui/{os.getuid()}"
    subprocess.run(["launchctl", "bootout", f"{domain}/{TERMINAL_AGENT_LABEL}"],
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
    path = _terminal_agent_plist_path()
    if path.exists():
        path.unlink()
        return True
    return False


def scan_recent(conn, *, days: int = 1, summarize: bool = True) -> dict:
    """Backfill terminal anchors for the last ``days`` days (inclusive of today)."""
    today = date.today()
    totals = {"days": 0, "sessions": 0, "recorded": 0, "pending": 0}
    for offset in range(max(1, days)):
        report = record_terminal_markers(conn, today - timedelta(days=offset),
                                         summarize=summarize)
        if report["mode"] == "off":
            return {"mode": "off", **totals}
        totals["days"] += 1
        totals["sessions"] += report["sessions"]
        totals["recorded"] += report["recorded"]
        totals["pending"] += report["pending"]
    totals["mode"] = "summarized" if summarize else "fast"
    return totals
