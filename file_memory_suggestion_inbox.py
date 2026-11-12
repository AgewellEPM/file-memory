"""Read the installed, version-bound Build Roulette suggestion inbox.

The command is fixed and read-only. No status read enrolls projects, records a
review decision, opens a proposal path, or starts a mission/model/UI.
"""
import hashlib
import fcntl
import os
from pathlib import Path
import plistlib
import pwd
import re
import selectors
import signal
import stat
import subprocess
import time
from datetime import datetime, timedelta, timezone
from xml.parsers.expat import ExpatError

from file_memory_autopilot import _bytes, _date, _iso, _json, _text

MAX_REPLY = 2 * 1024 * 1024
MAX_EXECUTABLE = 64 * 1024 * 1024
COMMAND_SECONDS = 3.0
_SHA = re.compile(r"[0-9a-f]{64}\Z")
_PROPOSAL = re.compile(r"list-proposal:[0-9a-f]{64}\Z")
_SOURCE = re.compile(r"list://(?:activity|entries)/[A-Za-z0-9_-]{1,120}\Z")
_ISO = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})\Z")


def unavailable_inbox(detail="Suggestion inbox unavailable; saved review decisions are unconfirmed."):
    return {"schema_version": 1, "kind": "list-suggestion-inbox", "state": "unavailable",
            "authority": "advisory", "executable": False, "accepted": False, "summary": detail,
            "projects": [], "counts": None, "unavailable_projects": None, "retained_decisions": None}


def _string(value, maximum, *, empty=False):
    if not isinstance(value, str) or not empty and not value:
        return False
    try:
        return len(value.encode("utf-8")) <= maximum
    except UnicodeError:
        return False


def _absolute(value):
    return (_string(value, 4096) and value.startswith("/") and value != "/"
            and not any(ord(c) < 32 or ord(c) == 127 for c in value)
            and all(part not in {"", ".", ".."} for part in value.split("/")[1:]))


def _sha(value):
    return isinstance(value, str) and _SHA.fullmatch(value) is not None


def _wire_date(value):
    return _date(value) if isinstance(value, str) and _ISO.fullmatch(value) else None


def validate_inbox(value, *, now, mission_root=None):
    """All-or-unavailable validation; filesystem paths remain untrusted text."""
    failed = unavailable_inbox("Suggestion inbox response is unsupported, stale or inconsistent; decisions remain unconfirmed.")
    keys = {"schema_version", "kind", "authority", "executable", "accepted", "generated_at", "projects",
            "counts", "unavailable_projects", "retained_decisions"}
    if (not isinstance(value, dict) or set(value) != keys
            or type(value["schema_version"]) is not int or value["schema_version"] != 1
            or value["kind"] != "build-roulette-suggestion-inbox" or value["authority"] != "advisory"
            or value["executable"] is not False or value["accepted"] is not False
            or not isinstance(value["projects"], list) or len(value["projects"]) > 8
            or type(value["unavailable_projects"]) is not int
            or type(value["retained_decisions"]) is not int or not 0 <= value["retained_decisions"] <= 1536):
        return failed
    generated = _wire_date(value["generated_at"])
    if generated is None or not 0 <= (now - generated).total_seconds() <= 30:
        return failed
    counts = value["counts"]
    if (not isinstance(counts, dict) or set(counts) != {"pending", "reviewed", "dismissed"}
            or any(type(n) is not int or not 0 <= n <= 192 for n in counts.values())):
        return failed
    actual = {"pending": 0, "reviewed": 0, "dismissed": 0}
    projects, identities, paths, unavailable = [], set(), set(), 0
    for project in value["projects"]:
        if (not isinstance(project, dict) or set(project) != {"id", "path", "state", "detail", "items"}
                or not _sha(project["id"]) or project["id"] in identities
                or not _absolute(project["path"]) or project["path"] in paths
                or not isinstance(project["state"], str)
                or project["state"] not in {"available", "missing", "unavailable", "conflicted"}
                or not _string(project["detail"], 512, empty=True)
                or not isinstance(project["items"], list) or len(project["items"]) > 24):
            return failed
        if project["state"] != "available":
            unavailable += 1
            if project["items"]:
                return failed
        identities.add(project["id"])
        paths.add(project["path"])
        items, proposal_ids = [], set()
        for item in project["items"]:
            required = {"id", "record_sha256", "title", "summary", "source", "created_at", "updated_at", "review_state", "changed"}
            if (not isinstance(item, dict) or not required <= set(item) or set(item) - required - {"reviewed_at", "draft", "draft_observation"}
                    or not isinstance(item["id"], str) or not _PROPOSAL.fullmatch(item["id"])
                    or item["id"] in proposal_ids or not _sha(item["record_sha256"])
                    or not _string(item["title"], 512) or not _string(item["summary"], 2048, empty=True)
                    or not isinstance(item["source"], str) or not _SOURCE.fullmatch(item["source"])
                    or not isinstance(item["review_state"], str) or item["review_state"] not in actual
                    or type(item["changed"]) is not bool):
                return failed
            created, updated = _wire_date(item["created_at"]), _wire_date(item["updated_at"])
            reviewed = _wire_date(item.get("reviewed_at"))
            # Kist's source profile admits up to five minutes of source-clock skew;
            # decision time remains the host's original event time.
            if (created is None or updated is None or not created <= updated <= generated + timedelta(seconds=300)
                    or item["review_state"] == "pending" and "reviewed_at" in item
                    or item["review_state"] != "pending" and (reviewed is None or reviewed > generated)
                    or item["changed"] and item["review_state"] != "pending"):
                return failed
            proposal_ids.add(item["id"])
            actual[item["review_state"]] += 1
            normalized = dict(item, title=_text(item["title"], 512), summary=_text(item["summary"], 2048))
            if "draft" in item:
                from file_memory_suggestion_draft import normalize_draft
                root = mission_root or Path(pwd.getpwuid(os.getuid()).pw_dir) / "Library/Application Support/BuildRoulette/Missions"
                normalized["draft"] = normalize_draft(item["draft"], project_id=project["id"],
                    proposal_id=item["id"], record_sha256=item["record_sha256"], now=now, mission_root=root)
            if "draft_observation" in item:
                from file_memory_suggestion_draft_observation import normalize_observation
                normalized["draft_observation"] = normalize_observation(item["draft_observation"],
                    draft=normalized.get("draft"), generated_at=value["generated_at"], now=now)
            items.append(normalized)
        projects.append(dict(project, detail=_text(project["detail"], 512), items=items))
    if (counts != actual or unavailable != value["unavailable_projects"]
            or value["retained_decisions"] < counts["reviewed"] + counts["dismissed"]):
        return failed
    return {"schema_version": 1, "kind": "list-suggestion-inbox", "state": "available",
            "authority": "advisory", "executable": False, "accepted": False, "generated_at": value["generated_at"],
            "summary": "{} pending suggestions; {} reviewed; {} dismissed. {} project(s) unavailable.".format(
                counts["pending"], counts["reviewed"], counts["dismissed"], unavailable),
            "projects": projects, "counts": counts, "unavailable_projects": unavailable,
            "retained_decisions": value["retained_decisions"]}


def _fingerprint(info):
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns,
            info.st_mode, info.st_uid, info.st_nlink)


def _open_owned(path, maximum, *, executable=False, private=False):
    parent, descriptor = None, None
    try:
        parent = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        for component in path.parts[1:-1]:
            child = os.open(component, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent)
            os.close(parent)
            parent = child
        descriptor = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1
                or info.st_mode & 0o022 or not 0 <= info.st_size <= maximum
                or executable and (not info.st_mode & 0o111 or info.st_size == 0)
                or private and stat.S_IMODE(info.st_mode) != 0o600):
            raise ValueError("Installed file identity is unavailable")
        return parent, descriptor, info
    except BaseException:
        if descriptor is not None:
            os.close(descriptor)
        if parent is not None:
            os.close(parent)
        raise


def _version_bound_command(home, runner):
    dist = home / "FortuneWheel/dist"
    binary = dist / "FortuneWheel.app/Contents/MacOS/FortuneWheel"
    info_path = dist / "FortuneWheel.app/Contents/Info.plist"
    marker_path = dist / "FortuneWheel.suggestion-inbox-v1.json"
    info_bytes, _ = _bytes(info_path, maximum_bytes=65536)
    marker_bytes, _ = _bytes(marker_path, maximum_bytes=4096)
    if info_bytes is None or marker_bytes is None:
        raise ValueError("Installed inbox command is unavailable")
    info = plistlib.loads(info_bytes)
    marker = _json(marker_bytes)
    marker_info = marker_path.lstat()
    if (not isinstance(info, dict) or type(info.get("BuildRouletteSuggestionInboxProtocol")) is not int
            or info["BuildRouletteSuggestionInboxProtocol"] != 1
            or not isinstance(marker, dict) or set(marker) != {"schema_version", "executable_sha256"}
            or type(marker["schema_version"]) is not int or marker["schema_version"] != 1
            or not _sha(marker["executable_sha256"]) or stat.S_IMODE(marker_info.st_mode) != 0o600):
        raise ValueError("Installed inbox command is unsupported")
    parent, descriptor, before = _open_owned(binary, MAX_EXECUTABLE, executable=True)
    try:
        digest, remaining = hashlib.sha256(), before.st_size
        while remaining:
            chunk = os.read(descriptor, min(remaining, 1024 * 1024))
            if not chunk:
                raise ValueError("Installed executable changed")
            digest.update(chunk)
            remaining -= len(chunk)
        def unchanged():
            # Rewalk the named path as well as the original descriptor. App
            # directory replacement must not leave us validating an old parent.
            current_parent, current_fd, current = _open_owned(binary, MAX_EXECUTABLE, executable=True)
            try:
                return (_fingerprint(os.fstat(descriptor)) == _fingerprint(before)
                        == _fingerprint(current)
                        == _fingerprint(os.stat(binary.name, dir_fd=parent, follow_symlinks=False))
                        and _bytes(info_path, maximum_bytes=65536)[0] == info_bytes
                        and _bytes(marker_path, maximum_bytes=4096)[0] == marker_bytes)
            finally:
                os.close(current_fd)
                os.close(current_parent)
        if digest.hexdigest() != marker["executable_sha256"] or not unchanged():
            raise ValueError("Installed executable version mismatch")
        output = runner(binary)
        if not unchanged():
            raise ValueError("Installed executable changed during status")
        return output
    finally:
        os.close(descriptor)
        os.close(parent)


def _run_status(binary):
    """One owned metadata process; bounded pipe, monotonic deadline and reaping."""
    process = subprocess.Popen([str(binary), "--suggestion-inbox", "status"], stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True,
        env={"PATH": "/usr/bin:/bin:/usr/sbin:/sbin", "LANG": "en_US.UTF-8",
             "HOME": pwd.getpwuid(os.getuid()).pw_dir})
    selector = selectors.DefaultSelector()
    deadline = time.monotonic() + COMMAND_SECONDS
    output = bytearray()
    try:
        os.set_blocking(process.stdout.fileno(), False)
        selector.register(process.stdout, selectors.EVENT_READ)
        while selector.get_map():
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise ValueError("Suggestion inbox timed out")
            for key, _ in selector.select(remaining):
                chunk = os.read(key.fd, min(16384, MAX_REPLY - len(output) + 1))
                if not chunk:
                    selector.unregister(key.fileobj)
                else:
                    output.extend(chunk)
                    if len(output) > MAX_REPLY:
                        raise ValueError("Suggestion inbox response exceeded its bound")
        if process.wait(timeout=max(0.001, deadline - time.monotonic())) != 0:
            raise ValueError("Suggestion inbox command refused status")
        return bytes(output)
    finally:
        selector.close()
        if process.returncode is None:
            # Do not reap the leader before checking its group: retaining our child
            # identity prevents accidentally addressing a reused process number.
            try:
                if os.getpgid(process.pid) == process.pid:
                    os.killpg(process.pid, signal.SIGKILL)
                else:
                    process.kill()
            except ProcessLookupError:
                pass
            process.wait(timeout=1)
        process.stdout.close()


def suggestion_inbox_status(*, home=None, now=None, command_runner=None):
    """One version-gated read. Injection is only for isolated library fixtures."""
    started = time.monotonic()
    try:
        base = Path(home) if home is not None else Path.home()
        if not base.is_absolute() or ".." in base.parts:
            return unavailable_inbox()
        lock_path = base / "FortuneWheel/dist/.suggestion-inbox-deployment.lock"
        parent, lock, before = _open_owned(lock_path, 128, private=True)
        try:
            # The installer creates this stable lock. A status read never creates
            # or changes deployment files, and cannot wait behind a deployment.
            fcntl.flock(lock, fcntl.LOCK_SH | fcntl.LOCK_NB)
            if _fingerprint(before) != _fingerprint(os.stat(lock_path.name, dir_fd=parent, follow_symlinks=False)):
                raise ValueError("Deployment lock identity changed")
            raw = _version_bound_command(base, command_runner or _run_status)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)
            os.close(lock)
            os.close(parent)
        if not isinstance(raw, bytes) or len(raw) > MAX_REPLY:
            return unavailable_inbox()
        # The child creates its snapshot after the caller's starting timestamp.
        # Validate at receipt time while retaining all producer timestamps.
        received = (now + timedelta(seconds=max(0, time.monotonic() - started))
                    if now is not None else datetime.now(timezone.utc))
        return validate_inbox(_json(raw), now=received,
                              mission_root=base / "Library/Application Support/BuildRoulette/Missions")
    except (OSError, ValueError, TypeError, KeyError, OverflowError, RecursionError,
            subprocess.SubprocessError, plistlib.InvalidFileException, ExpatError):
        return unavailable_inbox()


def add_project_suggestions(project, now, result, *, home=None):
    """Project view uses only the decision-aware inbox, never raw shelf fallback."""
    from file_memory_autopilot import _item, _source
    # Earlier project inspection may be slow; its starting timestamp is not this
    # command's clock. The reader validates against its actual reception time.
    inbox = suggestion_inbox_status(home=home)
    selected = next((row for row in inbox["projects"] if row["path"] == str(project)), None)
    if inbox["state"] != "available" or selected is None or selected["state"] != "available":
        detail = ("Project is not enrolled in the suggestion inbox; review state is unavailable."
                  if inbox["state"] == "available" and selected is None else
                  "Suggestion inbox is unavailable for this project; saved review decisions are unconfirmed.")
        result["sources"].append(_source("list-proposals", "Suggestion inbox", "unavailable", detail))
        return
    from file_memory_suggestion_draft_observation import project_drafts, observation_note
    result["suggestion_drafts"] = project_drafts(selected, observed_at=inbox["generated_at"])
    counts = {state: sum(item["review_state"] == state for item in selected["items"])
              for state in ("pending", "reviewed", "dismissed")}
    drafts = {state: sum((item.get("draft") or {}).get("state") == state for item in selected["items"])
              for state in ("prepared", "needs_review", "unavailable")}
    draft_detail = (" Reported drafts: {} prepared draft(s); {} draft(s) need review; {} draft status(es) unavailable.".format(
        drafts["prepared"], drafts["needs_review"], drafts["unavailable"]) if any(drafts.values()) else "")
    result["sources"].append(_source("list-proposals", "Suggestion inbox", "available",
        "{} pending; {} reviewed; {} dismissed. Open Build Roulette to review suggestions; none authorize execution.".format(
            counts["pending"], counts["reviewed"], counts["dismissed"]) + draft_detail, _date(inbox["generated_at"])))
    for item in selected["items"]:
        if item["review_state"] != "pending":
            continue
        draft_state = (item.get("draft") or {}).get("state")
        draft_note = {"prepared": "Draft prepared — open Build Roulette. ",
                      "needs_review": "Draft needs review — open Build Roulette. Preparation is unconfirmed. ",
                      "unavailable": "Draft status unavailable. "}.get(draft_state, "")
        if draft_state == "prepared":
            draft_note += observation_note(item.get("draft_observation"))
        detail = draft_note + ("Changed since its last review. " if item["changed"] else "") + "Review only. " + item["summary"]
        result["next_actions"].append(_item("proposal:" + selected["id"] + ":" + item["id"],
            item["title"], detail, "list", "proposed", _date(item["updated_at"])))
