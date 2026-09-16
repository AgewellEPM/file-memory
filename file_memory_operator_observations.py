"""Read-only project tasks and explicitly enlisted terminal log metadata.

This module does not launch MCP servers, read terminal screens, invoke models,
inspect process arguments or replay log prose. Enlistment grants observation
only; a saved session is never evidence of a live or worker-owned process.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
from typing import Any, Optional
import uuid

from file_memory_autopilot import _date, _directory, _iso, _object, _rows, _text

MAX_SESSIONS = 8
MAX_TASKS = 24
MAX_EVENTS = 64
MAX_AGE_DAYS = 7
_RUN_ID = re.compile(r"^[A-Za-z0-9_-]{1,96}$")
_KINDS = frozenset({
    "turnStarted", "assistant", "reasoning", "actionStarted", "actionFinished",
    "replan", "awaitingApproval", "awaitingInput", "completed", "failed", "planReady",
    "routeSelected", "reviewAssessment", "verificationAssessment", "turnFinalized",
})


def _uuid(value: Any) -> bool:
    if not isinstance(value, str) or len(value) != 36:
        return False
    try:
        return str(uuid.UUID(value)) == value
    except ValueError:
        return False


def _time(raw: Any, now: datetime, *, legacy: bool = False) -> Optional[datetime]:
    value = _date(raw, local_legacy=legacy)
    return value if value and now - timedelta(days=MAX_AGE_DAYS) <= value <= now else None


def _source(identity: str, state: str, detail: str) -> dict:
    return {"id": identity, "state": state, "detail": detail}


def _task_rows(project: Path, now: datetime, limit: int) -> tuple[list, dict]:
    plan, health = _object(project / ".kist/plan.json")
    rows = plan.get("tasks") if plan else None
    if not isinstance(rows, list) or len(rows) > 1000:
        return [], _source("kist-plan", health if plan is None else "unavailable", "No readable project plan.")
    result = []
    seen = set()
    for row in rows[:64]:
        if not isinstance(row, dict):
            continue
        identity = row.get("id")
        if type(identity) is int and 0 <= identity <= 2_147_483_647:
            identity = str(identity)
        if not isinstance(identity, str) or not _RUN_ID.fullmatch(identity) or identity in seen:
            continue
        seen.add(identity)
        status = row.get("status")
        state = {"todo": "pending", "inProgress": "unconfirmed", "done": "recorded_done"}.get(status) if isinstance(status, str) else None
        title = _text(row.get("title"), 160)
        if state is None or not title:
            continue
        item = {"id": "kist-task:" + identity, "title": title, "state": state,
                "source": ".kist/plan.json", "authority": "advisory", "executable": False,
                "verified_completion": False}
        raw_at = row.get("updatedAt", row.get("startedAt"))
        if raw_at is not None:
            # Old plan rows remain visible with their actual age. Reading does not refresh them.
            at = _date(raw_at)
            if at is None or at > now:
                continue
            item["observed_at"] = _iso(at)
        result.append(item)
    omitted = len(rows) > 64 or len(result) > limit
    return result[:limit], _source("kist-plan", "bounded" if omitted else "available",
                                  "Saved plan rows; running work and completion receipts are not established.")


def _session_spec(raw: Any) -> tuple[str, str]:
    if not isinstance(raw, dict) or set(raw) != {"provider", "session_id"}:
        raise ValueError("Each observation enrollment requires only provider and session_id")
    provider, identity = raw.get("provider"), raw.get("session_id")
    if not isinstance(provider, str) or provider not in {"claude-code", "list-stop-hook", "kist-replay"}:
        raise ValueError("Unsupported observation enrollment provider")
    valid = isinstance(identity, str) and bool(_RUN_ID.fullmatch(identity)) if provider == "kist-replay" else _uuid(identity)
    if not valid:
        raise ValueError("Invalid enrolled session identifier")
    return provider, identity


def _session(project: Path, home: Path, provider: str, identity: str, now: datetime) -> dict:
    result = {"id": provider + ":" + identity, "provider": provider, "session_id": identity,
              "state": "unavailable", "authority": "advisory", "executable": False,
              "observation_enlisted": True, "worker_owned": False, "live": False,
              "verified_completion": False, "counts": {}, "events": [],
              "coverage": "At most the final 64 complete rows in a 64 KiB tail; omitted intervals are unknown.",
              "detail": "Saved metadata only; no terminal process or input channel is enrolled."}
    manifest_at = None
    if provider == "kist-replay":
        folder = project / ".kist/runs" / identity
        manifest, health = _object(folder / "manifest.json")
        if (manifest is None or manifest.get("runID") != identity
                or manifest.get("projectRoot") != str(project)
                or _date(manifest.get("createdAt")) is None
                or _date(manifest["createdAt"]) > now):
            result["state"] = health if manifest is None else "scope_mismatch"
            return result
        manifest_at = _date(manifest["createdAt"])
        path = folder / "events.jsonl"
    elif provider == "claude-code":
        # Claude's encoded directory is not proof of project identity: every row
        # must also carry the exact cwd and session UUID below.
        encoded = re.sub(r"[^A-Za-z0-9]", "-", str(project))
        path = home / ".claude/projects" / encoded / (identity + ".jsonl")
    else:
        path = home / ".list/autopilot/log" / (identity + ".jsonl")
    result["source"] = str(path)
    rows, health = _rows(path)
    result["state"] = health
    seen = set()
    events = []
    for row in rows:
        if provider == "kist-replay":
            sequence = row.get("sequence")
            turn_id = row.get("turnID")
            if type(sequence) is not int or not 1 <= sequence <= 2_147_483_647:
                continue
            if (not isinstance(turn_id, str) or not _uuid(turn_id.lower())
                    or not isinstance(row.get("kind"), str) or row["kind"] not in _KINDS):
                continue
            event_id = str(sequence)
            kind = row["kind"]
            at = _time(row.get("at"), now)
        elif provider == "claude-code":
            if (row.get("cwd") != str(project) or row.get("sessionId") != identity
                    or row.get("isSidechain") is not False or not isinstance(row.get("type"), str)
                    or row["type"] not in {"user", "assistant"}
                    or not _uuid(row.get("uuid"))):
                continue
            event_id = row["uuid"]
            kind = row["type"] + "_record"
            at = _time(row.get("timestamp"), now)
        else:
            if (row.get("cwd") != str(project) or row.get("session") != identity
                    or row.get("mode") != "suggest" or not isinstance(row.get("action"), str)
                    or row["action"] not in {"would-answer", "escalate"}):
                continue
            at = _time(row.get("ts"), now, legacy=True)
            kind = "suggestion_" + row["action"].replace("-", "_")
            event_id = _iso(at) + ":" + kind if at else ""
        if at is None or (manifest_at is not None and at < manifest_at) or event_id in seen:
            continue
        seen.add(event_id)
        events.append({"id": event_id, "kind": kind, "observed_at": _iso(at)})
    events.sort(key=lambda item: (item["observed_at"], item["id"]))
    result["events"] = events[-8:]
    for event in events:
        result["counts"][event["kind"]] = result["counts"].get(event["kind"], 0) + 1
    if events:
        result["observed_at"] = events[-1]["observed_at"]
        if health == "available":
            result["state"] = "bounded" if len(rows) >= MAX_EVENTS else "observed"
    elif health == "available":
        result["state"] = "no_recent_matching_events"
    return result


def _tool(name: str, properties: Optional[dict] = None, required: tuple = ()) -> dict:
    schema = {"type": "object", "properties": properties or {}, "additionalProperties": False}
    if required:
        schema["required"] = list(required)
    return {"name": name, "input_schema": schema}


def tinky_read_capabilities(home: Path) -> list:
    """Local static schema inventory joined to exact known configuration commands.

    Configured means only that the source entry matches. Server health,
    permissions, session ownership and current advertised schemas are unprobed.
    In particular no screenshot is taken or stream started by this function.
    """
    config, health = _object(home / ".mcp.json")
    servers = config.get("mcpServers") if config else None
    servers = servers if isinstance(servers, dict) else {}
    session = {"sessionId": {"type": "string"}}
    toolsets = [
        ("tinky-vision-control", "/opt/homebrew/bin/node", [str(home / "tinky-vision-mcp/src/server.mjs")], [
            _tool("os_ax_check"), _tool("os_list_apps"), _tool("os_focused_window"),
            _tool("os_find_window", {"query": {"type": "string"}}, ("query",)),
            _tool("os_screenshot", {"bundleId": {"type": "string"}, "outPath": {"type": "string"}}),
            _tool("vision_find_text", {"query": {"type": "string"}, "inPath": {"type": "string"}}),
            _tool("portal_state"), _tool("portal_snapshot", {"lane": {"type": "string", "enum": ["composed", "full"]}}),
            _tool("portal_remote_status"),
        ]),
        ("isolated-tester", str(home / ".kist/mcp/isolated-tester/bin/isolated-mcp"), [], [
            _tool("setup_status"), _tool("check_permissions"), _tool("list_sessions"), _tool("list_displays"),
            _tool("get_accessibility_tree", session, ("sessionId",)),
            _tool("get_interactive_elements", session, ("sessionId",)),
            _tool("find_element", dict(session, role={"type": "string"}, label={"type": "string"},
                                       identifier={"type": "string"}), ("sessionId",)),
            _tool("frame_history", dict(session, limit={"type": "number"}), ("sessionId",)),
            _tool("ocr_frame", dict(session, ordinal={"type": "number"}), ("sessionId",)),
        ]),
    ]
    result = []
    for name, command, arguments, tools in toolsets:
        entry = servers.get(name)
        matched = (isinstance(entry, dict) and entry.get("command") == command
                   and entry.get("args", []) == arguments and entry.get("disabled", False) is False)
        result.append({"server": name, "state": "configured_unprobed" if matched else
                       "config_mismatch" if entry is not None else health if health != "available" else "not_configured",
                       "tools": tools if matched else [], "schema_source": "installed source inventory; live schema unprobed",
                       "invoked": False, "capture_started": False, "execute": False,
                       "restrictions": ["Observation requires an enrolled scope and privacy filtering before capture.",
                                        "Session-bound reads require an owned session.",
                                        "Existing stream stays at most 1 FPS with its 300-frame recycler.",
                                        "No terminal keystrokes or protected-app actuation are authorized."]})
    return result


def operator_observations(project_root: Any, *, home: Optional[Any] = None,
                          sessions: Any = (), now: Optional[datetime] = None,
                          limit: int = MAX_TASKS) -> dict:
    """Observe exact project tasks and explicitly selected saved terminal sessions.

    ``sessions`` is a list/tuple of ``{provider, session_id}`` descriptors, at
    most eight. No path, PID, title or model prose can add an enrollment. The
    three supported providers are ``kist-replay``, ``claude-code`` and
    ``list-stop-hook``. This is an observation contract, never input authority.
    """
    if type(limit) is not int or not 1 <= limit <= MAX_TASKS:
        raise ValueError("limit must be an integer from 1 through 24")
    if not isinstance(sessions, (list, tuple)) or len(sessions) > MAX_SESSIONS:
        raise ValueError("At most eight explicit observation enrollments are allowed")
    specs = list(dict.fromkeys(_session_spec(raw) for raw in sessions))
    instant = now or datetime.now(timezone.utc)
    if not isinstance(instant, datetime) or instant.tzinfo is None:
        raise ValueError("now must carry a timezone")
    instant = instant.astimezone(timezone.utc)
    project = Path(project_root)
    base = Path(home) if home is not None else Path.home()
    result = {"schema_version": 1, "generated_at": _iso(instant), "project_root": str(project),
              "authority": "advisory", "executable": False, "state": "blocked", "tasks": [],
              "sessions": [], "sources": [], "tinky_read_capabilities": [], "terminal_producers": None,
              "terminal_activity": None,
              "coverage": {"session_limit": MAX_SESSIONS, "event_tail_bytes": 65536,
                           "event_row_limit": MAX_EVENTS, "recent_days": MAX_AGE_DAYS,
                           "terminal_discovery": "explicit observation enrollment only",
                           "unknown_coverage_is_inactivity": False}}
    if not _directory(project) or not _directory(base) or project in (Path("/"), base):
        result["sources"].append(_source("project", "blocked", "An existing exact project path without symlinks is required."))
        return result
    result["state"] = "observed"
    result["tasks"], source = _task_rows(project, instant, limit)
    result["sources"].append(source)
    result["sessions"] = [_session(project, base, provider, identity, instant) for provider, identity in specs]
    result["sources"].append(_source("terminal-logs", "enlisted" if specs else "not_enlisted",
                                      "{} saved sessions selected for metadata observation; no input channel owned.".format(len(specs))))
    from file_memory_terminal_observations import terminal_observation_status
    result["terminal_producers"] = terminal_observation_status(project, home=base, now=instant)
    result["sources"].append(_source("terminal-producers", result["terminal_producers"]["state"],
                                      result["terminal_producers"]["summary"]))
    from file_memory_terminal_activity import terminal_activity_status
    result["terminal_activity"] = terminal_activity_status(project, home=base, now=instant, limit=limit)
    result["sources"].append(_source("terminal-activity", result["terminal_activity"]["state"],
                                      result["terminal_activity"]["summary"]))
    result["tinky_read_capabilities"] = tinky_read_capabilities(base)
    return result
