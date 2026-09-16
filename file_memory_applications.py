"""The local product shelf: briefs, release checklists, and owned media copies."""
from __future__ import annotations

import json
import hashlib
import os
import sqlite3
import stat
import uuid
from copy import deepcopy
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from file_memory_config import _resolve_base_dir

DEFAULT_STEPS = [
    "Core experience complete", "Real-world testing complete",
    "Release blockers resolved", "Privacy and permissions reviewed",
    "Installer and updates verified", "Documentation and support ready",
    "Product photos and demo ready", "Final release review complete",
]
MEDIA_EXTENSIONS = {
    "cover": {".png", ".jpg", ".jpeg", ".heic", ".tiff", ".webp"},
    "photo": {".png", ".jpg", ".jpeg", ".heic", ".tiff", ".webp"},
    "video": {".mp4", ".mov", ".m4v"},
}
MAX_EVIDENCE_BYTES = 20 * 1024**2
MAX_MEDIA_BYTES = 2 * 1024**3
MAX_STEP_EVIDENCE = 24
ACTION_FIELDS = {
    "add": {"project_path", "name", "brief", "focus", "platform"},
    "update": {"project_path", "name", "brief", "focus", "platform", "outreach_project_id", "outreach_name"},
    "archive": set(),
    "step-add": {"title"},
    "step-set": {"step_id", "done"},
    "step-remove": {"step_id"},
    "step-update": {"step_id", "title", "notes", "blocker"},
    "evidence-add": {"step_id", "path", "url", "label"},
    "evidence-remove": {"step_id", "evidence_id"},
    "media-add": {"kind", "path"},
    "media-remove": {"media_id"},
}


def _schema(conn):
    conn.execute("""CREATE TABLE IF NOT EXISTS applications (
        id TEXT PRIMARY KEY, project_path TEXT NOT NULL UNIQUE,
        document TEXT NOT NULL)""")
    conn.commit()


def _now():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _text(raw, name, required=False, maximum=8000):
    if not isinstance(raw, str):
        raise ValueError(f"{name} must be text")
    value = raw.strip()
    if required and not value:
        raise ValueError(f"{name} is required")
    if len(value) > maximum:
        raise ValueError(f"{name} must be at most {maximum} characters")
    return value


def _present(app):
    app = deepcopy(app)
    app["steps"] = [_step_defaults(step) for step in app["steps"]]
    for step in app["steps"]:
        for evidence in step["evidence"]:
            evidence["available"] = _evidence_available(evidence)
    total = len(app["steps"])
    done = sum(step["done"] for step in app["steps"])
    app.update(completed=done, total=total, xp=done * 100, xp_total=total * 100,
               progress=(done * 100 // total if total else 0),
               blocked_count=sum(bool(step["blocker"]) for step in app["steps"]),
               evidence_count=sum(len(step["evidence"]) for step in app["steps"]),
               stage=("Checklist complete" if total and done == total else
                      "In development" if done else "Not assessed"))
    for item in app["media"]:
        item["available"] = Path(item["path"]).is_file()
    return app


def _step_defaults(step):
    value = deepcopy(step)
    for key in ("notes", "blocker", "reviewed_at"):
        value.setdefault(key, "")
    value.setdefault("evidence", [])
    return value


def _evidence_url(raw):
    if not isinstance(raw, str) or any(ord(character) < 32 or ord(character) == 127 for character in raw):
        raise ValueError("Evidence URLs cannot contain control characters")
    value = _text(raw, "Evidence URL", True, 300)
    try:
        parsed = urlsplit(value)
        valid = (parsed.scheme.lower() in {"http", "https"} and bool(parsed.hostname)
                 and parsed.username is None and parsed.password is None
                 and (parsed.port is None or 1 <= parsed.port <= 65535)
                 and not any(character.isspace() for character in value) and "\\" not in value)
    except ValueError as exc:
        raise ValueError("Choose an HTTP or HTTPS evidence URL without credentials") from exc
    if not valid:
        raise ValueError("Choose an HTTP or HTTPS evidence URL without credentials")
    return value


def _evidence_available(evidence):
    try:
        if evidence.get("kind") == "url":
            _evidence_url(evidence.get("target"))
            return True  # A valid stored link; its remote content has not been fetched.
        return evidence.get("kind") == "file" and stat.S_ISREG(Path(evidence["target"]).lstat().st_mode)
    except (OSError, ValueError, KeyError):
        return False


def _private_storage_folder(base, *parts):
    components = [base]
    for part in parts:
        components.append(components[-1] / part)
    for component in components:
        component.mkdir(parents=True, exist_ok=True, mode=0o700)
        info = component.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError("Application storage must use private directories owned by this account")
        component.chmod(0o700)
    return components[-1]


def _storage_root(kind, override):
    if override is not None:
        requested = Path(override).expanduser()
        return requested.parent.resolve() / requested.name
    # The selected library may itself be a deliberate link. Feature-owned descendants
    # must remain real private directories inside its canonical storage location.
    parent = _resolve_base_dir().expanduser().resolve() / "applications"
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    info = parent.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid():
        raise ValueError("Application storage cannot use a linked or foreign directory")
    parent.chmod(0o700)
    return parent / kind


def _evidence_root(override):
    return _storage_root("evidence", override)


def _private_evidence_folder(base, app_id, step_id):
    return _private_storage_folder(base, app_id, step_id)


def _remove_imported_evidence(imported):
    path, device, inode = imported
    try:
        info = path.lstat()
        if info.st_dev == device and info.st_ino == inode and stat.S_ISREG(info.st_mode):
            path.unlink()
    except FileNotFoundError:
        pass


def _copy_owned_file(source, folder, item_id, *, maximum, limit, label, suffix, hash_content):
    source_fd = os.open(source, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW | os.O_CLOEXEC)
    destination = folder / (item_id + suffix)
    imported = None
    try:
        info = os.fstat(source_fd)
        if not stat.S_ISREG(info.st_mode) or info.st_size > maximum:
            raise ValueError(f"Choose a regular {label.lower()} file no larger than {limit}")
        destination_fd = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        created = os.fstat(destination_fd)
        imported = (destination, created.st_dev, created.st_ino)
        digest = hashlib.sha256() if hash_content else None
        total = 0
        with os.fdopen(destination_fd, "wb") as output:
            os.fchmod(output.fileno(), 0o600)
            while True:
                chunk = os.read(source_fd, 1024 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > maximum:
                    raise ValueError(f"{label} file grew beyond the {limit} import limit")
                output.write(chunk)
                if digest is not None:
                    digest.update(chunk)
            latest = os.fstat(source_fd)
            if (latest.st_size != info.st_size or latest.st_mtime_ns != info.st_mtime_ns
                    or latest.st_ctime_ns != info.st_ctime_ns or total != info.st_size):
                raise ValueError(f"{label} file changed during import; save a stable copy and try again")
            output.flush()
            os.fsync(output.fileno())
        directory_fd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
        try:
            os.fsync(directory_fd)
        finally:
            os.close(directory_fd)
        return imported, digest.hexdigest() if digest is not None else None
    except Exception:
        if imported is not None:
            _remove_imported_evidence(imported)
        raise
    finally:
        os.close(source_fd)


def _copy_evidence(source, folder, evidence_id):
    return _copy_owned_file(source, folder, evidence_id, maximum=MAX_EVIDENCE_BYTES,
                            limit="20 MiB", label="Evidence", suffix=source.suffix[:20], hash_content=True)


def list_applications(conn):
    _schema(conn)
    apps = [json.loads(row[0]) for row in conn.execute("SELECT document FROM applications")]
    return {"applications": [_present(app) for app in sorted(
        apps, key=lambda a: (a["name"].casefold(), a["id"])) if not app.get("archived", False)]}


def release_brief(conn, app_id):
    """Export only existing stored metadata; never initialize schema or inspect targets."""
    from file_memory_release_brief import render_release_brief
    if not app_id:
        raise ValueError("Choose an application first")
    row = conn.execute("SELECT document FROM applications WHERE id=?", (app_id,)).fetchone()
    if row is None:
        raise ValueError("Application not found")
    return {"brief": render_release_brief(json.loads(row[0]))}


def mutate(conn, action, app_id=None, payload=None, media_root=None, evidence_root=None):
    payload = {} if payload is None else payload
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")
    if action not in ACTION_FIELDS:
        raise ValueError("Unknown application action")
    if set(payload) - ACTION_FIELDS[action]:
        raise ValueError(f"Unsupported fields for application action {action}")
    _schema(conn)
    imported = None
    imported_evidence = None
    try:
        conn.execute("BEGIN IMMEDIATE")
        if action == "add":
            project = str(Path(_text(payload.get("project_path", ""), "Project folder", True)).expanduser().resolve())
            if not Path(project).is_dir():
                raise ValueError("Choose an existing project folder")
            existing = conn.execute("SELECT document FROM applications WHERE project_path=?", (project,)).fetchone()
            if existing:
                app = json.loads(existing[0])
                app["archived"] = False
            else:
                app = dict(id=str(uuid.uuid4()), project_path=project,
                           name=_text(payload.get("name", Path(project).name), "Name", True, 100),
                           brief=_text(payload.get("brief", ""), "Brief"),
                           focus=_text(payload.get("focus", ""), "Working on"),
                           platform=_text(payload.get("platform", "macOS"), "Platform", maximum=100),
                           steps=[_step_defaults(dict(id=str(uuid.uuid4()), title=title, done=False)) for title in DEFAULT_STEPS],
                           media=[], created_at=_now(), archived=False)
        else:
            row = conn.execute("SELECT document FROM applications WHERE id=?", (app_id,)).fetchone()
            if row is None:
                raise ValueError("Application not found")
            app = json.loads(row[0])
            if action == "update":
                if "project_path" in payload:
                    project = str(Path(_text(payload["project_path"], "Project folder", True)).expanduser().resolve())
                    if project != app["project_path"]:
                        raise ValueError("An application's source folder cannot be changed; add the new project folder separately")
                if "outreach_name" in payload and "outreach_project_id" not in payload:
                    raise ValueError("An Outreach business name requires its exact business ID")
                if "outreach_project_id" in payload:
                    value = _text(payload["outreach_project_id"], "Outreach business")
                    app["outreach_project_id"] = str(uuid.UUID(value)) if value else ""
                    name = _text(payload.get("outreach_name", ""), "Outreach name", maximum=200)
                    app["outreach_name"] = name if value else ""
                for key in ("name", "brief", "focus", "platform"):
                    if key in payload:
                        app[key] = _text(payload[key], key, key == "name", 100 if key in ("name", "platform") else 8000)
            elif action == "step-add":
                title = _text(payload.get("title", ""), "Release step", True, 300)
                if len(app["steps"]) >= 100:
                    raise ValueError("A release checklist supports up to 100 steps")
                app["steps"].append(_step_defaults(dict(id=str(uuid.uuid4()), title=title, done=False)))
            elif action in ("step-set", "step-remove", "step-update", "evidence-add", "evidence-remove"):
                index = next((index for index, step in enumerate(app["steps"]) if step["id"] == payload.get("step_id")), None)
                if index is None:
                    raise ValueError("Release step not found")
                step = _step_defaults(app["steps"][index])
                app["steps"][index] = step
                if action == "step-remove":
                    app["steps"].remove(step)
                elif action == "step-set":
                    if set(payload) - {"step_id", "done"}:
                        raise ValueError("Review a step with only its ID and done state")
                    if type(payload.get("done")) is not bool:
                        raise ValueError("done must be true or false")
                    if payload["done"] and step["blocker"]:
                        raise ValueError("Resolve and clear this step's blocker before marking it complete")
                    step["done"] = payload["done"]
                    step["reviewed_at"] = _now() if payload["done"] else ""
                elif action == "step-update":
                    if set(payload) - {"step_id", "title", "notes", "blocker"}:
                        raise ValueError("Step updates accept only title, notes, and blocker")
                    for key, maximum in (("title", 300), ("notes", 4000), ("blocker", 2000)):
                        if key in payload:
                            step[key] = _text(payload[key], key, key == "title", maximum)
                    if step["blocker"]:
                        step["done"] = False
                        step["reviewed_at"] = ""
                elif action == "evidence-add":
                    if set(payload) - {"step_id", "path", "url", "label"} or ("path" in payload) == ("url" in payload):
                        raise ValueError("Evidence needs exactly one file path or HTTP(S) URL, with an optional label")
                    if len(step["evidence"]) >= MAX_STEP_EVIDENCE:
                        raise ValueError("A release step supports up to 24 evidence attachments; remove a reference before adding another")
                    evidence_id = str(uuid.uuid4())
                    if "url" in payload:
                        target = _evidence_url(payload["url"])
                        item = dict(id=evidence_id, kind="url", target=target,
                                    label=_text(payload.get("label", ""), "Evidence label", maximum=300) or urlsplit(target).hostname, added_at=_now())
                    else:
                        source = Path(_text(payload["path"], "Evidence file", True)).expanduser().resolve()
                        label = _text(payload.get("label", ""), "Evidence label", maximum=300) or source.name
                        folder = _private_evidence_folder(_evidence_root(evidence_root), app["id"], step["id"])
                        imported_evidence, digest = _copy_evidence(source, folder, evidence_id)
                        item = dict(id=evidence_id, kind="file", target=str(imported_evidence[0]), label=label,
                                    sha256=digest, added_at=_now())
                    step["evidence"].append(item)
                else:
                    if set(payload) - {"step_id", "evidence_id"}:
                        raise ValueError("Remove evidence with only its step and evidence IDs")
                    if not any(item["id"] == payload.get("evidence_id") for item in step["evidence"]):
                        raise ValueError("Evidence not found in this release step")
                    # Reference removal never removes source files or retained evidence copies.
                    step["evidence"] = [item for item in step["evidence"] if item["id"] != payload["evidence_id"]]
            elif action == "media-add":
                kind = payload.get("kind")
                if not isinstance(kind, str) or kind not in MEDIA_EXTENSIONS:
                    raise ValueError("Media must be a cover, photo, or video")
                source = Path(_text(payload.get("path", ""), "Media file", True)).expanduser().resolve()
                if source.suffix.lower() not in MEDIA_EXTENSIONS[kind]:
                    raise ValueError("Choose a supported image or video file")
                media_id = str(uuid.uuid4())
                folder = _private_storage_folder(_storage_root("media", media_root), app["id"])
                imported, _ = _copy_owned_file(source, folder, media_id, maximum=MAX_MEDIA_BYTES,
                    limit="2 GiB", label="Media", suffix=source.suffix.lower(), hash_content=False)
                if kind == "cover":
                    app["media"] = [m for m in app["media"] if m["kind"] != "cover"]
                app["media"].append(dict(id=media_id, kind=kind, path=str(imported[0]), name=source.name))
            elif action == "media-remove":
                if not any(m["id"] == payload.get("media_id") for m in app["media"]):
                    raise ValueError("Media not found")
                # Removing a reference never destroys the original or the local copy.
                app["media"] = [m for m in app["media"] if m["id"] != payload["media_id"]]
            elif action == "archive":
                app["archived"] = True
            else:
                raise ValueError("Unknown application action")
        app["updated_at"] = _now()
        conn.execute("""INSERT INTO applications(id, project_path, document) VALUES(?,?,?)
            ON CONFLICT(id) DO UPDATE SET document=excluded.document""",
                     (app["id"], app["project_path"], json.dumps(app, ensure_ascii=False)))
        conn.commit()
    except Exception:
        conn.rollback()
        if imported is not None:
            _remove_imported_evidence(imported)
        if imported_evidence is not None:
            _remove_imported_evidence(imported_evidence)
        raise
    return {"application": _present(app)}


def cmd_applications(args):
    from file_memory_storage import ensure_db
    conn = None
    try:
        if args.action == "release-brief":
            database = (_resolve_base_dir() / "catalog.sqlite").resolve()
            conn = sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)
            result = release_brief(conn, args.id)
        elif args.action == "list":
            conn = ensure_db()
            result = list_applications(conn)
        else:
            conn = ensure_db()
            try:
                payload = json.loads(args.payload)
            except json.JSONDecodeError as exc:
                raise ValueError("Invalid application payload") from exc
            if not isinstance(payload, dict):
                raise ValueError("payload must be an object")
            result = mutate(conn, args.action, args.id, payload)
        print(json.dumps(result, ensure_ascii=False))
    except (OSError, sqlite3.Error) as exc:
        operation = "read the release brief" if args.action == "release-brief" else "save applications"
        raise ValueError(f"Could not {operation}: {exc}") from exc
    finally:
        if conn is not None:
            conn.close()


def register_parser(subparsers):
    parser = subparsers.add_parser("applications", help="Product shelf, media, and release checklists")
    parser.add_argument("action", nargs="?", default="list", choices=[
        "list", "release-brief", "add", "update", "archive", "step-add", "step-set", "step-remove", "step-update",
        "evidence-add", "evidence-remove", "media-add", "media-remove"])
    parser.add_argument("--id")
    parser.add_argument("--payload", default="{}", help="JSON fields for this action")
    parser.set_defaults(func=cmd_applications)
