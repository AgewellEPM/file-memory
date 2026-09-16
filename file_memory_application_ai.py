"""List's typed client for FortuneWheel's application missions and Outreach MCP."""
import json
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
import sqlite3
import subprocess
import uuid

from file_memory_applications import _schema, _now


def fortune(action, payload):
    binary = Path.home() / "FortuneWheel/dist/FortuneWheel.app/Contents/MacOS/FortuneWheel"
    if not binary.is_file():
        raise ValueError("Build FortuneWheel with its Scripts/build-app.sh first")
    try:
        result = subprocess.run([str(binary), "--application-command", action], input=json.dumps(payload),
                                capture_output=True, text=True, timeout=20)
    except subprocess.TimeoutExpired as exc:
        raise ValueError("FortuneWheel did not respond; check its worker before retrying") from exc
    if result.returncode:
        raise ValueError(result.stderr.strip() or "FortuneWheel could not complete the request")
    return json.loads(result.stdout)


def businesses():
    from list_outreach_mcp import tool_result
    content = tool_result("business.list", {})
    try:
        records = json.loads(content)
        if not isinstance(records, list):
            raise ValueError("Expected a business list")
        seen = set()
        for business in records:
            if (not isinstance(business, dict) or not isinstance(business.get("id"), str)
                    or not isinstance(business.get("name"), str) or not business["name"].strip()
                    or not isinstance(business.get("goal"), str)):
                raise ValueError("Invalid business record")
            business["id"] = str(uuid.UUID(business["id"]))
            if business["id"] in seen:
                raise ValueError("Duplicate business ID")
            seen.add(business["id"])
    except (TypeError, ValueError) as exc:
        raise ValueError("Outreach returned an invalid business list. Reopen Outreach and try Link Business again") from exc
    return {"businesses": records}


def _application(conn, app_id):
    if not app_id:
        raise ValueError("Choose an application first")
    row = conn.execute("SELECT document FROM applications WHERE id=?", (app_id,)).fetchone()
    if row is None:
        raise ValueError("Application not found")
    return json.loads(row[0])


@contextmanager
def _transaction(conn):
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield
        conn.commit()
    except Exception:
        conn.rollback()
        raise


def _descriptor(value, fallback_time=""):
    if not isinstance(value, dict) or not isinstance(value.get("packet"), str) or not value["packet"]:
        raise ValueError("Saved application mission descriptor is invalid")
    result = dict(value)
    if any(not isinstance(value.get(key, ""), str) for key in ("mission_id", "mode", "saved_at")):
        raise ValueError("Saved application mission metadata is invalid")
    result["saved_at"] = value.get("saved_at") or fallback_time
    return result


def _history(app):
    saved = app.get("mission_history", [])
    if not isinstance(saved, list):
        raise ValueError("Saved application mission history is invalid")
    return [_descriptor(item) for item in saved]


def _archive_current(app):
    """Move a descriptor, never its immutable packet or any worker execution state."""
    saved = _history(app)
    if app.get("mission"):
        current = _descriptor(app["mission"], app.get("updated_at") or app.get("created_at") or _now())
        saved.insert(0, current)
    unique = {}
    for item in saved:
        existing = unique.setdefault(item["packet"], dict(item))
        # Retain additional descriptor metadata when deduplicating a legacy duplicate.
        for key, value in item.items():
            existing.setdefault(key, value)
    app["mission_history"] = list(unique.values())


def history(app):
    current = app.get("mission")
    candidates = [(_descriptor(current, app.get("updated_at") or app.get("created_at") or ""), True)] if current else []
    candidates += [(item, False) for item in _history(app)]
    unique = {}
    for item, is_current in candidates:
        unique.setdefault(item["packet"], dict(mission_id=item.get("mission_id", ""),
            packet=item["packet"], mode=item.get("mode", ""), saved_at=item["saved_at"], current=is_current))
    def timestamp(item):
        try:
            return datetime.fromisoformat(item["saved_at"].replace("Z", "+00:00")).timestamp()
        except (ValueError, AttributeError, OverflowError):
            return float("-inf")
    return {"missions": sorted(unique.values(), key=timestamp, reverse=True)}


def _require_archivable(app_id, mission):
    state = fortune("status", {"id": app_id, "packet": mission["packet"]})
    if state.get("can_archive") is not True or state.get("status") in {
            "queued", "running", "preflighting", "pausing", "stopping", "stop_requested"}:
        raise ValueError("This application still has a pending run or unverified outcome. Stop or review it before starting a new plan")


def _saved_mission(app, packet):
    if isinstance(packet, str) and packet:
        candidates = ([app["mission"]] if app.get("mission") else []) + _history(app)
        for candidate in candidates:
            descriptor = _descriptor(candidate, app.get("updated_at") or app.get("created_at") or "")
            if descriptor["packet"] == packet:
                return descriptor
    raise ValueError("Choose a saved mission from this application's run history")


def _synchronize_descriptor(selected, state):
    """Bind restored shelf metadata to the immutable packet Fortune just read."""
    if not isinstance(state, dict):
        raise ValueError("FortuneWheel returned invalid saved mission metadata")
    if "packet" in state and state["packet"] != selected["packet"]:
        raise ValueError("The saved packet reference does not match its immutable mission")
    for key in ("mode", "mission_id"):
        saved = selected.get(key, "")
        verified = state.get(key, "")
        if not isinstance(saved, str) or not isinstance(verified, str):
            raise ValueError("FortuneWheel returned invalid saved mission metadata")
        if key == "mode" and ((saved and saved not in {"analyze", "build"})
                              or ("mode" in state and verified not in {"analyze", "build"})):
            raise ValueError("The saved mode does not match a valid immutable mission")
        if saved and verified and saved != verified:
            raise ValueError("The saved " + key + " does not match its immutable mission")
        value = verified or saved
        if not value:
            raise ValueError("FortuneWheel did not provide this saved mission's " + key + ". Refresh its connection before restoring the plan")
        selected[key] = value


def _restore_context(app, selected, state):
    if selected.get("mode") == "analyze":
        app["analysis_packet"] = selected["packet"]
    elif selected.get("mode") == "build":
        saved = selected.get("analysis_packet", "")
        verified = state.get("analysis_packet", "")
        if not isinstance(saved, str) or not isinstance(verified, str) or (saved and verified and saved != verified):
            raise ValueError("The saved build's analysis reference does not match its immutable mission")
        if "mode" in state and not verified:
            raise ValueError("FortuneWheel did not provide this saved build's original analysis. Refresh its connection before restoring the plan")
        reference = saved or verified
        if not reference:
            raise ValueError("FortuneWheel did not provide this saved build's original analysis. Refresh its connection before restoring the plan")
        app["analysis_packet"] = reference
        selected["analysis_packet"] = reference
    business = state.get("outreach_project_id", "")
    name = state.get("outreach_name", "")
    if not isinstance(business, str) or not isinstance(name, str):
        raise ValueError("FortuneWheel returned invalid saved Outreach context")
    app["outreach_project_id"] = str(uuid.UUID(business)) if business else ""
    app["outreach_name"] = name if business else ""


def _save(conn, app_id, app):
    app["updated_at"] = _now()
    conn.execute("UPDATE applications SET document=? WHERE id=?", (json.dumps(app, ensure_ascii=False), app_id))


def _dispatch_current(conn, app_id, action, expected_packet=None, expect_no_packet=False):
    # Hold the same lock used by shelf mutations until Fortune accepts/refuses dispatch.
    # The saved packet is already committed, so an interrupted start remains resumable.
    with _transaction(conn):
        mission = _application(conn, app_id).get("mission")
        _expect_current_packet(mission, expected_packet, expect_no_packet)
        if not mission:
            raise ValueError("Analyze this application first")
        mission = _descriptor(mission)
        return fortune(action, {"id": app_id, "packet": mission["packet"]})


def _expect_current_packet(mission, expected_packet, expect_no_packet=False):
    if ((expect_no_packet and mission is not None)
            or (expected_packet is not None and (not mission or _descriptor(mission)["packet"] != expected_packet))):
        raise ValueError("The application's current plan changed before dispatch. Open its saved run history before continuing")


def _validate_expectation(action, packet, expect_no_packet):
    guarded_actions = {"analyze", "build", "resume", "stop", "new-plan"}
    if type(expect_no_packet) is not bool:
        raise ValueError("The no-current-plan expectation must be true or false")
    if expect_no_packet and packet is not None:
        raise ValueError("Choose either an expected packet or no current packet, not both")
    if expect_no_packet and action not in guarded_actions:
        raise ValueError("A no-current-plan expectation is valid only when changing or dispatching a plan")
    if packet is not None and action not in guarded_actions | {"handoff", "restore-plan"}:
        raise ValueError("A saved packet may be selected only for a handoff, restoring a plan, or checking the current plan")


def run(conn, action, app_id, prepare_only=False, packet=None, expect_no_packet=False):
    _validate_expectation(action, packet, expect_no_packet)
    _schema(conn)
    if action in {"status", "history", "handoff"}:
        app = _application(conn, app_id)
        if action == "history":
            return history(app)
        if action == "handoff":
            return fortune("status", {"id": app_id, "packet": _saved_mission(app, packet)["packet"]})
        mission = app.get("mission")
        return fortune("status", {"id": app_id, "packet": _descriptor(mission)["packet"]}) if mission else fortune("service", {})
    if action in {"resume", "stop"}:
        return _dispatch_current(conn, app_id, "start" if action == "resume" else "stop",
                                 expected_packet=packet, expect_no_packet=expect_no_packet)
    if action not in {"analyze", "build", "new-plan", "restore-plan"}:
        raise ValueError("Unknown application AI action")
    with _transaction(conn):
        app = _application(conn, app_id)
        mission = app.get("mission")
        if action == "restore-plan":
            selected = _saved_mission(app, packet)
            if mission and mission["packet"] != selected["packet"]:
                _require_archivable(app_id, _descriptor(mission))
            state = fortune("status", {"id": app_id, "packet": selected["packet"]})
            _synchronize_descriptor(selected, state)
            original = json.dumps(app, sort_keys=True)
            if not mission or mission["packet"] != selected["packet"]:
                _archive_current(app)
            _restore_context(app, selected, state)
            app["mission"] = selected
            if json.dumps(app, sort_keys=True) != original:
                _save(conn, app_id, app)
            return state
        _expect_current_packet(mission, packet, expect_no_packet)
        if mission:
            _require_archivable(app_id, _descriptor(mission))
        if action == "new-plan":
            if mission:
                _archive_current(app)
                del app["mission"]
                _save(conn, app_id, app)
            return {"status": "not_started", "detail": "Previous plan saved in run history." if mission else "No current plan is selected.",
                    "can_archive": False, "can_start": False}
        payload = dict(app, action=action,
                       outreach_bridge=str(Path(__file__).with_name("list_outreach_mcp.py")),
                       previous_packet=app.get("analysis_packet", ""))
        # History is durable shelf data, not new mission input; it can grow without
        # making the bounded FortuneWheel command payload grow with every old run.
        payload.pop("mission_history", None)
        payload.pop("mission", None)
        result = fortune("prepare", payload)
        descriptor = _descriptor(dict(result, mode=action, saved_at=_now()))
        if action == "build":
            descriptor["analysis_packet"] = payload["previous_packet"]
        _archive_current(app)
        app["mission"] = descriptor
        if action == "analyze":
            app["analysis_packet"] = descriptor["packet"]
        _save(conn, app_id, app)
    if prepare_only:
        return result
    return _dispatch_current(conn, app_id, "start", expected_packet=descriptor["packet"])


def cmd_application_ai(args):
    from file_memory_storage import ensure_db
    try:
        _validate_expectation(args.action, getattr(args, "packet", None), getattr(args, "expect_no_packet", False))
        if args.action == "businesses":
            result = businesses()
        else:
            conn = ensure_db()
            try:
                result = run(conn, args.action, args.id, args.prepare_only, getattr(args, "packet", None),
                             getattr(args, "expect_no_packet", False))
            finally:
                conn.close()
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, KeyError, json.JSONDecodeError) as exc:
        raise ValueError(f"Application connection unavailable: {exc}") from exc
    except sqlite3.OperationalError as exc:
        raise ValueError("The application shelf is busy or unavailable. Wait for the current operation, then retry") from exc


def register_parser(subparsers):
    parser = subparsers.add_parser("application-ai", help="Analyze and build an application through FortuneWheel")
    parser.add_argument("action", choices=["analyze", "build", "status", "resume", "stop", "businesses", "history", "handoff", "new-plan", "restore-plan"])
    parser.add_argument("--id")
    parser.add_argument("--prepare-only", action="store_true", help="Prepare a durable mission without starting AI")
    expectations = parser.add_mutually_exclusive_group()
    expectations.add_argument("--packet", help="Read or restore a saved mission, or require this exact current plan before analyze, build, resume, stop, or new-plan")
    expectations.add_argument("--expect-no-packet", action="store_true", help="Require that no current plan exists before changing or dispatching a plan")
    parser.set_defaults(func=cmd_application_ai)
