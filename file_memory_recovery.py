#!/usr/bin/env python3
from __future__ import annotations

"""Non-destructive, content-addressed project recovery checkpoints.

LIST recovery deliberately does *not* commit to, stage in, restore over, or
otherwise mutate a project's own Git repository.  Each registered project gets
an isolated bare repository beneath LIST's private recovery directory.  A
checkpoint enumerates the source repository's tracked files plus its
non-ignored untracked files, hashes their exact working-tree bytes with filters
disabled, builds a tree through an alternate index, and commits that tree only
inside the shadow repository.

The module is an API layer rather than a CLI edge.  Callers supply the shared
SQLite connection and can choose a recovery root explicitly (tests and future
portable clients do this) or through ``FILE_MEMORY_RECOVERY_ROOT``.
"""

import fcntl
import hashlib
import os
import shutil
import sqlite3
import stat
import subprocess
import uuid
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, Optional

from file_memory_config import _resolve_base_dir


RECOVERY_ROOT_ENV = "FILE_MEMORY_RECOVERY_ROOT"
CHECKPOINT_REF = "refs/list/checkpoints"
GIT = Path("/usr/bin/git") if Path("/usr/bin/git").is_file() else Path("git")
MAX_DIFF_BYTES = 2 * 1024 * 1024


class RecoveryError(RuntimeError):
    """A recovery operation could not be completed without weakening safety."""


def recovery_root(raw: Optional[Path | str] = None) -> Path:
    """Return the configured private recovery root without creating it."""
    if raw is not None:
        return Path(raw).expanduser().resolve()
    configured = os.environ.get(RECOVERY_ROOT_ENV)
    if configured:
        return Path(configured).expanduser().resolve()
    return (_resolve_base_dir() / "recovery").resolve()


def ensure_recovery_schema(conn: sqlite3.Connection) -> None:
    """Create recovery metadata tables. Safe to call repeatedly."""
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS recovery_projects (
            project_id            TEXT PRIMARY KEY,
            project_path          TEXT NOT NULL UNIQUE,
            shadow_git_dir        TEXT NOT NULL UNIQUE,
            created_at            TEXT NOT NULL,
            updated_at            TEXT NOT NULL,
            latest_checkpoint_id  TEXT,
            latest_tree_oid       TEXT
        );

        CREATE TABLE IF NOT EXISTS recovery_checkpoints (
            checkpoint_id         TEXT PRIMARY KEY,
            project_id            TEXT NOT NULL,
            commit_oid            TEXT NOT NULL UNIQUE,
            tree_oid              TEXT NOT NULL,
            parent_checkpoint_id  TEXT,
            source_head_oid       TEXT,
            source_branch         TEXT,
            reason                TEXT NOT NULL,
            started_at            TEXT NOT NULL,
            completed_at          TEXT NOT NULL,
            file_count            INTEGER NOT NULL,
            byte_count            INTEGER NOT NULL,
            added_count           INTEGER NOT NULL DEFAULT 0,
            modified_count        INTEGER NOT NULL DEFAULT 0,
            deleted_count         INTEGER NOT NULL DEFAULT 0,
            FOREIGN KEY(project_id) REFERENCES recovery_projects(project_id),
            FOREIGN KEY(parent_checkpoint_id)
                REFERENCES recovery_checkpoints(checkpoint_id)
        );

        CREATE INDEX IF NOT EXISTS idx_recovery_checkpoints_project_time
            ON recovery_checkpoints(project_id, completed_at DESC);
        CREATE INDEX IF NOT EXISTS idx_recovery_checkpoints_tree
            ON recovery_checkpoints(project_id, tree_oid);

        CREATE TABLE IF NOT EXISTS recovery_checkpoint_files (
            checkpoint_id  TEXT NOT NULL,
            path           TEXT NOT NULL,
            old_path       TEXT NOT NULL DEFAULT '',
            status         TEXT NOT NULL,
            mode           TEXT,
            blob_oid       TEXT,
            size           INTEGER,
            PRIMARY KEY(checkpoint_id, path, old_path),
            FOREIGN KEY(checkpoint_id)
                REFERENCES recovery_checkpoints(checkpoint_id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_recovery_checkpoint_files_path
            ON recovery_checkpoint_files(path, checkpoint_id);
        """
    )
    conn.commit()


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="microseconds")


def _normalized_time(value: Optional[str | datetime]) -> str:
    if value is None:
        return _now()
    if isinstance(value, datetime):
        parsed = value
    else:
        try:
            parsed = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except ValueError as exc:
            raise RecoveryError(f"Invalid checkpoint time: {value}") from exc
    if parsed.tzinfo is None:
        parsed = parsed.astimezone()
    return parsed.isoformat(timespec="microseconds")


def _row_dict(cursor: sqlite3.Cursor, row: Any) -> Optional[dict]:
    if row is None:
        return None
    if isinstance(row, sqlite3.Row):
        return dict(row)
    names = [column[0] for column in cursor.description or []]
    return dict(zip(names, row))


def _fetchone(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> Optional[dict]:
    cursor = conn.execute(sql, params)
    return _row_dict(cursor, cursor.fetchone())


def _fetchall(conn: sqlite3.Connection, sql: str, params: tuple = ()) -> list[dict]:
    cursor = conn.execute(sql, params)
    rows = cursor.fetchall()
    if rows and isinstance(rows[0], sqlite3.Row):
        return [dict(row) for row in rows]
    names = [column[0] for column in cursor.description or []]
    return [dict(zip(names, row)) for row in rows]


def _source_env() -> dict[str, str]:
    # Git occasionally refreshes indexes as an optional optimization. Disabling
    # optional locks makes the read-only source boundary explicit and testable.
    env = os.environ.copy()
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["LC_ALL"] = "C"
    return env


def _shadow_env(git_dir: Path, *, index: Optional[Path] = None,
                when: Optional[str] = None) -> dict[str, str]:
    env = os.environ.copy()
    env.update({
        "GIT_DIR": str(git_dir),
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_ATTR_NOSYSTEM": "1",
        "GIT_OPTIONAL_LOCKS": "0",
        "LC_ALL": "C",
    })
    if index is not None:
        env["GIT_INDEX_FILE"] = str(index)
    if when is not None:
        env.update({
            "GIT_AUTHOR_NAME": "LIST Recovery",
            "GIT_AUTHOR_EMAIL": "recovery@list.local",
            "GIT_COMMITTER_NAME": "LIST Recovery",
            "GIT_COMMITTER_EMAIL": "recovery@list.local",
            "GIT_AUTHOR_DATE": when,
            "GIT_COMMITTER_DATE": when,
        })
    return env


def _git_run(arguments: list[str], *, env: dict[str, str], cwd: Optional[Path] = None,
             input_data: Optional[bytes] = None, check: bool = True,
             timeout: int = 120) -> subprocess.CompletedProcess:
    try:
        result = subprocess.run(
            [str(GIT), *arguments], cwd=str(cwd) if cwd else None, env=env,
            input=input_data, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            timeout=timeout,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise RecoveryError(f"Git recovery command failed: {exc}") from exc
    if check and result.returncode != 0:
        detail = result.stderr.decode("utf-8", errors="replace").strip()
        raise RecoveryError(
            f"Git recovery command failed ({' '.join(arguments[:3])}): "
            f"{detail or 'unknown Git error'}"
        )
    return result


def _source_git(project: Path, arguments: list[str], *, check: bool = True,
                timeout: int = 60) -> subprocess.CompletedProcess:
    # This is the only helper pointed at the source repository. Its callers are
    # restricted to rev-parse/symbolic-ref/ls-files: all read-only plumbing.
    allowed = {"rev-parse", "symbolic-ref", "ls-files"}
    if not arguments or arguments[0] not in allowed:
        raise RecoveryError(f"Refused non-read-only source Git command: {arguments!r}")
    return _git_run(
        ["-c", f"core.hooksPath={os.devnull}", "-c", "core.fsmonitor=false",
         "-C", str(project), *arguments],
        env=_source_env(), check=check, timeout=timeout,
    )


def _canonical_project(project: Path | str) -> Path:
    candidate = Path(project).expanduser().resolve()
    if not candidate.is_dir():
        raise RecoveryError(f"Project directory is unavailable: {candidate}")
    probe = _source_git(candidate, ["rev-parse", "--show-toplevel"], check=False)
    if probe.returncode != 0:
        raise RecoveryError(f"Project is not a Git working tree: {candidate}")
    raw = probe.stdout.decode("utf-8", errors="surrogateescape").strip()
    root = Path(raw).resolve()
    if not root.is_dir():
        raise RecoveryError(f"Git working tree root is unavailable: {root}")
    return root


def _path_is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def _prepare_private_root(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        root.chmod(0o700)
    except OSError as exc:
        raise RecoveryError(f"Cannot secure recovery root {root}: {exc}") from exc


def _secure_tree(root: Path) -> None:
    """Keep the local recovery object database owner-only."""
    if not root.exists():
        return
    for current, directories, files in os.walk(root, followlinks=False):
        current_path = Path(current)
        try:
            current_path.chmod(0o700)
        except OSError:
            pass
        for name in directories:
            try:
                (current_path / name).chmod(0o700)
            except OSError:
                pass
        for name in files:
            try:
                (current_path / name).chmod(0o600)
            except OSError:
                pass


def _project_id(project: Path) -> str:
    return hashlib.sha256(os.fsencode(str(project))).hexdigest()[:24]


def _init_shadow(git_dir: Path) -> None:
    git_dir.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    init_lock = git_dir.parent / "initialize.lock"
    init_lock.touch(mode=0o600, exist_ok=True)
    with open(init_lock, "a+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        if (git_dir / "objects").is_dir():
            return
        _git_run(
            ["init", "--bare", "--quiet", "--initial-branch=list-recovery",
             str(git_dir)],
            env=_shadow_env(git_dir), timeout=60,
        )
        # Defense in depth: recovery never runs porcelain that invokes hooks,
        # but an empty hooks path also prevents copied/global templates from
        # becoming live.
        _git_run(["config", "core.hooksPath", os.devnull], env=_shadow_env(git_dir))
        _git_run(["config", "core.autocrlf", "false"], env=_shadow_env(git_dir))
        _git_run(["config", "core.safecrlf", "false"], env=_shadow_env(git_dir))
    _secure_tree(git_dir.parent)


def register_project(conn: sqlite3.Connection, project: Path | str, *,
                     recovery_dir: Optional[Path | str] = None) -> dict:
    """Register a Git worktree without modifying it and initialize its shadow."""
    ensure_recovery_schema(conn)
    source = _canonical_project(project)
    root = recovery_root(recovery_dir)
    if _path_is_within(root, source) or _path_is_within(source, root):
        raise RecoveryError(
            "Recovery storage and the source project must not contain one another"
        )
    project_id = _project_id(source)
    existing = _fetchone(
        conn, "SELECT * FROM recovery_projects WHERE project_id=?", (project_id,)
    )
    if existing:
        existing_root = Path(existing["shadow_git_dir"]).resolve().parent.parent
        if recovery_dir is not None and existing_root != root:
            raise RecoveryError(
                f"Project is already registered under recovery root {existing_root}"
            )
        _prepare_private_root(existing_root)
        _init_shadow(Path(existing["shadow_git_dir"]))
        conn.execute(
            "UPDATE recovery_projects SET project_path=?, updated_at=? WHERE project_id=?",
            (str(source), _now(), project_id),
        )
        conn.commit()
        refreshed = _fetchone(
            conn, "SELECT * FROM recovery_projects WHERE project_id=?", (project_id,)
        )
        assert refreshed is not None
        return refreshed
    _prepare_private_root(root)
    storage = root / project_id
    git_dir = storage / "repo.git"
    _init_shadow(git_dir)
    now = _now()
    conn.execute(
        """
        INSERT INTO recovery_projects(
            project_id, project_path, shadow_git_dir, created_at, updated_at
        ) VALUES(?,?,?,?,?)
        ON CONFLICT(project_id) DO UPDATE SET
            project_path=excluded.project_path,
            updated_at=excluded.updated_at
        """,
        (project_id, str(source), str(git_dir), now, now),
    )
    conn.commit()
    row = _fetchone(conn, "SELECT * FROM recovery_projects WHERE project_id=?",
                    (project_id,))
    assert row is not None
    return row


def _tracked_modes(project: Path) -> dict[str, str]:
    raw = _source_git(project, ["ls-files", "--stage", "-z"]).stdout
    modes: dict[str, str] = {}
    for token in raw.split(b"\0"):
        if not token or b"\t" not in token:
            continue
        metadata, path_bytes = token.split(b"\t", 1)
        fields = metadata.split()
        if len(fields) < 3 or fields[2] != b"0":
            continue
        modes[os.fsdecode(path_bytes)] = fields[0].decode("ascii", errors="replace")
    return modes


def _recovery_paths(project: Path) -> list[str]:
    raw = _source_git(
        project, ["ls-files", "--cached", "--others", "--exclude-standard", "-z"]
    ).stdout
    paths = {os.fsdecode(token) for token in raw.split(b"\0") if token}
    return sorted(paths, key=os.fsencode)


def _valid_relative_path(raw: str) -> PurePosixPath:
    if not raw or "\x00" in raw:
        raise RecoveryError("Git returned an invalid empty/NUL path")
    path = PurePosixPath(raw)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise RecoveryError(f"Unsafe project-relative path: {raw!r}")
    if path.parts[0] == ".git":
        raise RecoveryError("Refused to capture source Git metadata")
    return path


def _hash_worktree_entry(git_dir: Path, project: Path, relative: str,
                         tracked_mode: Optional[str]) -> Optional[dict]:
    _valid_relative_path(relative)
    source = project / relative
    try:
        before = source.lstat()
    except FileNotFoundError:
        # A tracked path deleted from the worktree is intentionally absent from
        # the recovery tree. An ignored/untracked race is treated the same way.
        return None
    if tracked_mode == "160000" or stat.S_ISDIR(before.st_mode):
        raise RecoveryError(
            f"Submodule or nested repository requires independent recovery: {relative}"
        )
    if stat.S_ISLNK(before.st_mode):
        target = os.readlink(os.fsencode(source))
        result = _git_run(
            ["hash-object", "-w", "--no-filters", "--stdin"],
            env=_shadow_env(git_dir), input_data=target,
        )
        mode = "120000"
        size = len(target)
    elif stat.S_ISREG(before.st_mode):
        result = _git_run(
            ["hash-object", "-w", "--no-filters", "--", str(source)],
            env=_shadow_env(git_dir), timeout=300,
        )
        mode = "100755" if before.st_mode & stat.S_IXUSR else "100644"
        size = before.st_size
    else:
        raise RecoveryError(f"Unsupported special file in project: {relative}")
    try:
        after = source.lstat()
    except FileNotFoundError as exc:
        raise RecoveryError(f"File changed while checkpointing: {relative}") from exc
    stable = (
        before.st_dev == after.st_dev
        and before.st_ino == after.st_ino
        and before.st_mode == after.st_mode
        and before.st_size == after.st_size
        and before.st_mtime_ns == after.st_mtime_ns
    )
    if not stable:
        raise RecoveryError(f"File changed while checkpointing: {relative}")
    oid = result.stdout.decode("ascii", errors="strict").strip()
    if len(oid) < 40:
        raise RecoveryError(f"Git did not return a blob id for {relative}")
    return {"path": relative, "mode": mode, "blob_oid": oid, "size": int(size)}


def _build_tree(git_dir: Path, project: Path, index: Path) -> tuple[str, dict[str, dict]]:
    _git_run(["read-tree", "--empty"], env=_shadow_env(git_dir, index=index))
    tracked_modes = _tracked_modes(project)
    entries: dict[str, dict] = {}
    index_input = bytearray()
    for relative in _recovery_paths(project):
        entry = _hash_worktree_entry(git_dir, project, relative,
                                     tracked_modes.get(relative))
        if entry is None:
            continue
        entries[relative] = entry
        index_input.extend(entry["mode"].encode("ascii"))
        index_input.extend(b" ")
        index_input.extend(entry["blob_oid"].encode("ascii"))
        index_input.extend(b"\t")
        index_input.extend(os.fsencode(relative))
        index_input.extend(b"\0")
    if index_input:
        _git_run(
            ["update-index", "-z", "--index-info"],
            env=_shadow_env(git_dir, index=index), input_data=bytes(index_input),
            timeout=300,
        )
    tree = _git_run(["write-tree"], env=_shadow_env(git_dir, index=index)) \
        .stdout.decode("ascii").strip()
    return tree, entries


def _empty_tree(git_dir: Path) -> str:
    return _git_run(["mktree"], env=_shadow_env(git_dir), input_data=b"") \
        .stdout.decode("ascii").strip()


def _diff_file_entries(git_dir: Path, old_tree: str, new_tree: str) -> list[dict]:
    raw = _git_run(
        ["diff", "--name-status", "-z", "--find-renames", old_tree, new_tree],
        env=_shadow_env(git_dir), timeout=180,
    ).stdout
    tokens = raw.split(b"\0")
    result: list[dict] = []
    index = 0
    while index < len(tokens):
        if not tokens[index]:
            index += 1
            continue
        status_text = tokens[index].decode("ascii", errors="replace")
        index += 1
        if index >= len(tokens):
            raise RecoveryError("Malformed Git name-status output")
        first = os.fsdecode(tokens[index])
        index += 1
        old_path = ""
        path = first
        if status_text.startswith(("R", "C")):
            if index >= len(tokens):
                raise RecoveryError("Malformed Git rename output")
            old_path = first
            path = os.fsdecode(tokens[index])
            index += 1
        _valid_relative_path(path)
        if old_path:
            _valid_relative_path(old_path)
        result.append({"status": status_text, "path": path, "old_path": old_path})
    return result


def _find_project(conn: sqlite3.Connection, project: Path | str) -> dict:
    key = str(project)
    row = _fetchone(
        conn,
        "SELECT * FROM recovery_projects WHERE project_id=? OR project_path=? LIMIT 1",
        (key, key),
    )
    if row:
        return row
    candidate = Path(key).expanduser()
    if candidate.exists():
        canonical = str(_canonical_project(candidate))
        row = _fetchone(conn, "SELECT * FROM recovery_projects WHERE project_path=?",
                        (canonical,))
    if not row:
        raise RecoveryError(f"Recovery project is not registered: {project}")
    return row


def _checkpoint_row(conn: sqlite3.Connection, checkpoint_id: str) -> dict:
    row = _fetchone(
        conn,
        """
        SELECT c.*, p.project_path, p.shadow_git_dir
        FROM recovery_checkpoints c
        JOIN recovery_projects p ON p.project_id=c.project_id
        WHERE c.checkpoint_id=?
        """,
        (checkpoint_id,),
    )
    if not row:
        raise RecoveryError(f"Unknown recovery checkpoint: {checkpoint_id}")
    return row


def _source_head(project: Path) -> Optional[str]:
    result = _source_git(project, ["rev-parse", "--verify", "HEAD"], check=False)
    return result.stdout.decode("ascii", errors="ignore").strip() or None \
        if result.returncode == 0 else None


def _source_branch(project: Path) -> Optional[str]:
    result = _source_git(
        project, ["symbolic-ref", "--quiet", "--short", "HEAD"], check=False
    )
    return result.stdout.decode("utf-8", errors="surrogateescape").strip() or None \
        if result.returncode == 0 else None


def checkpoint_project(conn: sqlite3.Connection, project: Path | str, *,
                       recovery_dir: Optional[Path | str] = None,
                       reason: str = "automatic",
                       occurred_at: Optional[str | datetime] = None) -> dict:
    """Capture one exact worktree checkpoint in the project's shadow Git repo.

    Consecutive identical trees deduplicate to the prior checkpoint. The return
    value contains ``created`` so callers can distinguish a new recovery point
    from a no-op without inspecting SQLite.
    """
    registered = register_project(conn, project, recovery_dir=recovery_dir)
    source = Path(registered["project_path"])
    git_dir = Path(registered["shadow_git_dir"])
    project_storage = git_dir.parent
    lock_path = project_storage / "checkpoint.lock"
    lock_path.touch(mode=0o600, exist_ok=True)
    started_at = _normalized_time(occurred_at)
    checkpoint_reason = str(reason or "automatic")[:500]
    with open(lock_path, "a+b") as lock:
        fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        # Re-read after acquiring the process-wide project lock.
        latest = _fetchone(
            conn,
            """
            SELECT * FROM recovery_checkpoints
            WHERE project_id=? ORDER BY completed_at DESC, rowid DESC LIMIT 1
            """,
            (registered["project_id"],),
        )
        index = project_storage / f"checkpoint-{os.getpid()}-{uuid.uuid4().hex}.index"
        try:
            tree_oid, manifest = _build_tree(git_dir, source, index)
        finally:
            try:
                index.unlink()
            except FileNotFoundError:
                pass
        if latest and latest["tree_oid"] == tree_oid:
            result = dict(latest)
            result.update({
                "project_path": str(source), "shadow_git_dir": str(git_dir),
                "created": False,
            })
            _secure_tree(project_storage)
            return result

        parent_commit = latest["commit_oid"] if latest else None
        arguments = ["commit-tree", tree_oid]
        if parent_commit:
            arguments += ["-p", parent_commit]
        message = (
            f"LIST recovery checkpoint\n\nProject: {source}\n"
            f"Reason: {checkpoint_reason}\nCaptured: {started_at}\n"
        ).encode("utf-8", errors="surrogateescape")
        commit_oid = _git_run(
            arguments, env=_shadow_env(git_dir, when=started_at), input_data=message,
        ).stdout.decode("ascii").strip()
        update_arguments = ["update-ref", CHECKPOINT_REF, commit_oid]
        if parent_commit:
            update_arguments.append(parent_commit)
        _git_run(update_arguments, env=_shadow_env(git_dir))

        old_tree = latest["tree_oid"] if latest else _empty_tree(git_dir)
        changes = _diff_file_entries(git_dir, old_tree, tree_oid)
        checkpoint_id = uuid.uuid4().hex
        completed_at = _now()
        counts = {"added": 0, "modified": 0, "deleted": 0}
        for change in changes:
            code = change["status"][:1]
            if code == "A":
                counts["added"] += 1
            elif code == "D":
                counts["deleted"] += 1
            else:
                counts["modified"] += 1
        try:
            conn.execute(
                """
                INSERT INTO recovery_checkpoints(
                    checkpoint_id, project_id, commit_oid, tree_oid,
                    parent_checkpoint_id, source_head_oid, source_branch, reason,
                    started_at, completed_at, file_count, byte_count,
                    added_count, modified_count, deleted_count
                ) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    checkpoint_id, registered["project_id"], commit_oid, tree_oid,
                    latest["checkpoint_id"] if latest else None,
                    _source_head(source), _source_branch(source), checkpoint_reason,
                    started_at, completed_at, len(manifest),
                    sum(entry["size"] for entry in manifest.values()),
                    counts["added"], counts["modified"], counts["deleted"],
                ),
            )
            for change in changes:
                entry = manifest.get(change["path"])
                conn.execute(
                    """
                    INSERT INTO recovery_checkpoint_files(
                        checkpoint_id, path, old_path, status, mode, blob_oid, size
                    ) VALUES(?,?,?,?,?,?,?)
                    """,
                    (
                        checkpoint_id, change["path"], change["old_path"],
                        change["status"], entry.get("mode") if entry else None,
                        entry.get("blob_oid") if entry else None,
                        entry.get("size") if entry else None,
                    ),
                )
            conn.execute(
                """
                UPDATE recovery_projects
                SET updated_at=?, latest_checkpoint_id=?, latest_tree_oid=?
                WHERE project_id=?
                """,
                (completed_at, checkpoint_id, tree_oid, registered["project_id"]),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        _secure_tree(project_storage)
        result = _checkpoint_row(conn, checkpoint_id)
        result["created"] = True
        return result


def list_projects(conn: sqlite3.Connection) -> list[dict]:
    ensure_recovery_schema(conn)
    return _fetchall(
        conn,
        """
        SELECT p.*,
               COUNT(c.checkpoint_id) AS checkpoint_count,
               MAX(c.completed_at) AS last_checkpoint_at
        FROM recovery_projects p
        LEFT JOIN recovery_checkpoints c ON c.project_id=p.project_id
        GROUP BY p.project_id
        ORDER BY COALESCE(MAX(c.completed_at), p.updated_at) DESC
        """,
    )


def list_checkpoints(conn: sqlite3.Connection, project: Optional[Path | str] = None,
                     *, limit: int = 100) -> list[dict]:
    ensure_recovery_schema(conn)
    params: list[Any] = []
    where = ""
    if project is not None:
        row = _find_project(conn, project)
        where = "WHERE c.project_id=?"
        params.append(row["project_id"])
    params.append(max(1, min(10_000, int(limit))))
    return _fetchall(
        conn,
        f"""
        SELECT c.*, p.project_path, p.shadow_git_dir
        FROM recovery_checkpoints c
        JOIN recovery_projects p ON p.project_id=c.project_id
        {where}
        ORDER BY c.completed_at DESC, c.rowid DESC LIMIT ?
        """,
        tuple(params),
    )


def checkpoint_files(conn: sqlite3.Connection, checkpoint_id: str) -> list[dict]:
    ensure_recovery_schema(conn)
    _checkpoint_row(conn, checkpoint_id)
    return _fetchall(
        conn,
        """
        SELECT path, old_path, status, mode, blob_oid, size
        FROM recovery_checkpoint_files WHERE checkpoint_id=?
        ORDER BY path, old_path
        """,
        (checkpoint_id,),
    )


def diff_checkpoints(conn: sqlite3.Connection, checkpoint_id: str, *,
                     against_checkpoint_id: Optional[str] = None,
                     include_patch: bool = True,
                     max_patch_bytes: int = MAX_DIFF_BYTES) -> dict:
    """Return file statuses and an optional bounded binary-capable Git patch."""
    ensure_recovery_schema(conn)
    target = _checkpoint_row(conn, checkpoint_id)
    git_dir = Path(target["shadow_git_dir"])
    against = None
    if against_checkpoint_id:
        against = _checkpoint_row(conn, against_checkpoint_id)
        if against["project_id"] != target["project_id"]:
            raise RecoveryError("Cannot diff checkpoints from different projects")
    elif target["parent_checkpoint_id"]:
        against = _checkpoint_row(conn, target["parent_checkpoint_id"])
    old_tree = against["tree_oid"] if against else _empty_tree(git_dir)
    files = _diff_file_entries(git_dir, old_tree, target["tree_oid"])
    patch = ""
    truncated = False
    if include_patch:
        raw = _git_run(
            [
                "diff", "--binary", "--no-ext-diff", "--no-textconv",
                old_tree, target["tree_oid"],
            ],
            env=_shadow_env(git_dir), timeout=180,
        ).stdout
        cap = max(0, int(max_patch_bytes))
        truncated = len(raw) > cap
        patch = raw[:cap].decode("utf-8", errors="replace")
    return {
        "checkpoint_id": checkpoint_id,
        "against_checkpoint_id": against["checkpoint_id"] if against else None,
        "files": files,
        "patch": patch,
        "patch_truncated": truncated,
    }


def verify_checkpoint(conn: sqlite3.Connection, checkpoint_id: str) -> dict:
    """Verify commit/tree identity and the complete reachable object closure."""
    ensure_recovery_schema(conn)
    checkpoint = _checkpoint_row(conn, checkpoint_id)
    git_dir = Path(checkpoint["shadow_git_dir"])
    errors: list[str] = []
    for oid, kind in ((checkpoint["commit_oid"], "commit"),
                      (checkpoint["tree_oid"], "tree")):
        probe = _git_run(
            ["cat-file", "-e", f"{oid}^{{{kind}}}"],
            env=_shadow_env(git_dir), check=False,
        )
        if probe.returncode != 0:
            errors.append(f"Missing or invalid {kind} object: {oid}")
    if not errors:
        actual_tree = _git_run(
            ["show", "-s", "--format=%T", checkpoint["commit_oid"]],
            env=_shadow_env(git_dir),
        ).stdout.decode("ascii").strip()
        if actual_tree != checkpoint["tree_oid"]:
            errors.append(
                f"Commit tree mismatch: metadata={checkpoint['tree_oid']} actual={actual_tree}"
            )
        fsck = _git_run(
            ["fsck", "--full", "--no-dangling", checkpoint["commit_oid"]],
            env=_shadow_env(git_dir), check=False, timeout=300,
        )
        if fsck.returncode != 0:
            errors.append(
                fsck.stderr.decode("utf-8", errors="replace").strip()
                or "Git object verification failed"
            )
    return {"ok": not errors, "errors": errors, "checkpoint": checkpoint}


def _tree_entries(git_dir: Path, tree_oid: str) -> list[dict]:
    raw = _git_run(
        ["ls-tree", "-r", "-z", "--full-tree", tree_oid],
        env=_shadow_env(git_dir), timeout=180,
    ).stdout
    entries: list[dict] = []
    for token in raw.split(b"\0"):
        if not token:
            continue
        if b"\t" not in token:
            raise RecoveryError("Malformed Git tree output")
        metadata, path_bytes = token.split(b"\t", 1)
        fields = metadata.split()
        if len(fields) != 3:
            raise RecoveryError("Malformed Git tree entry")
        mode = fields[0].decode("ascii")
        kind = fields[1].decode("ascii")
        oid = fields[2].decode("ascii")
        path = os.fsdecode(path_bytes)
        _valid_relative_path(path)
        if kind != "blob" or mode not in {"100644", "100755", "120000"}:
            raise RecoveryError(f"Unsupported recovery tree entry: {mode} {kind} {path}")
        entries.append({"mode": mode, "kind": kind, "oid": oid, "path": path})
    return entries


def _ensure_safe_parent(destination: Path, relative: str) -> Path:
    target = destination.joinpath(*PurePosixPath(relative).parts)
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    cursor = destination
    for component in PurePosixPath(relative).parts[:-1]:
        cursor = cursor / component
        if cursor.is_symlink():
            raise RecoveryError(f"Refused to write through a snapshot symlink: {relative}")
    return target


def materialize_checkpoint(conn: sqlite3.Connection, checkpoint_id: str,
                           destination: Path | str) -> dict:
    """Materialize exact checkpoint bytes into a newly-created directory.

    Existing destinations are always refused—even empty ones. The destination
    must also be outside the source project and LIST recovery storage. No source
    file is ever overwritten or removed.
    """
    ensure_recovery_schema(conn)
    checkpoint = _checkpoint_row(conn, checkpoint_id)
    verification = verify_checkpoint(conn, checkpoint_id)
    if not verification["ok"]:
        raise RecoveryError("Checkpoint verification failed: "
                            + "; ".join(verification["errors"]))
    source = Path(checkpoint["project_path"]).resolve()
    git_dir = Path(checkpoint["shadow_git_dir"]).resolve()
    storage_root = git_dir.parent.parent.resolve()
    target = Path(destination).expanduser().resolve(strict=False)
    blocked = {Path("/").resolve(), Path.home().resolve(), source, storage_root}
    if target in blocked:
        raise RecoveryError(f"Refused unsafe materialization destination: {target}")
    if _path_is_within(target, source) or _path_is_within(target, storage_root):
        raise RecoveryError("Materialization destination must be outside source and recovery trees")
    if target.exists() or target.is_symlink():
        raise RecoveryError("Materialization destination must be new and not already exist")
    target.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        target.mkdir(mode=0o700)
    except FileExistsError as exc:
        raise RecoveryError("Materialization destination appeared concurrently") from exc
    written = 0
    try:
        for entry in _tree_entries(git_dir, checkpoint["tree_oid"]):
            output = _ensure_safe_parent(target, entry["path"])
            blob = _git_run(
                ["cat-file", "blob", entry["oid"]], env=_shadow_env(git_dir),
                timeout=300,
            ).stdout
            if entry["mode"] == "120000":
                os.symlink(os.fsdecode(blob), output)
            else:
                with open(output, "xb") as handle:
                    handle.write(blob)
                output.chmod(0o755 if entry["mode"] == "100755" else 0o644)
            written += 1
    except Exception:
        shutil.rmtree(target, ignore_errors=True)
        raise
    return {
        "ok": True,
        "checkpoint_id": checkpoint_id,
        "destination": str(target),
        "files_written": written,
    }


__all__ = [
    "RecoveryError",
    "checkpoint_files",
    "checkpoint_project",
    "diff_checkpoints",
    "ensure_recovery_schema",
    "list_checkpoints",
    "list_projects",
    "materialize_checkpoint",
    "recovery_root",
    "register_project",
    "verify_checkpoint",
]
