#!/usr/bin/env python3
from __future__ import annotations

"""Read-only project-tree evidence for LIST's future Captain surface.

The module deliberately exposes structure and Git metadata, never file
contents.  Every public entry point first proves that its target belongs to a
real Git worktree, keeps traversal inside that canonical root, and refuses to
walk through symlinks.  Git commands run with optional locks disabled so a
read cannot refresh or otherwise mutate the user's index.
"""

import os
import subprocess
from collections import Counter
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Dict, Iterable, List, Optional, Sequence, Tuple, Union


Pathish = Union[str, Path]

DEFAULT_TREE_LIMIT = 120
DEFAULT_STATUS_LIMIT = 120
MAX_TREE_LIMIT = 500
MAX_STATUS_LIMIT = 500
_MAX_STATUS_SCAN_RECORDS = 5000
_MAX_GIT_OUTPUT_BYTES = 4 * 1024 * 1024

# These directories are implementation/build products rather than useful
# project structure.  Git's own ignore rules are applied in addition to this
# fail-closed list.
_EXCLUDED_NAMES = {
    ".git",
    ".build",
    ".cache",
    ".gradle",
    ".idea",
    ".mypy_cache",
    ".next",
    ".parcel-cache",
    ".pytest_cache",
    ".ruff_cache",
    ".swiftpm",
    ".tox",
    ".venv",
    "__pycache__",
    "build",
    "coverage",
    "deriveddata",
    "dist",
    "node_modules",
    "target",
    "vendor",
}


class ProjectTreeError(ValueError):
    """The requested path cannot safely be treated as a project tree."""


def _bounded_limit(value: int, maximum: int, label: str) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        raise ProjectTreeError("%s must be an integer" % label)
    if parsed < 1:
        raise ProjectTreeError("%s must be at least 1" % label)
    return min(parsed, maximum)


def _git_environment() -> Dict[str, str]:
    env = dict(os.environ)
    # `git status` normally may refresh stat data in the index.  LIST's tree
    # inspection is evidence-only, so explicitly disable optional locks.
    env["GIT_OPTIONAL_LOCKS"] = "0"
    env["LC_ALL"] = "C"
    return env


def _run_git(cwd: Path, args: Sequence[str], *, input_data: Optional[bytes] = None,
             timeout: float = 10.0) -> subprocess.CompletedProcess:
    command = [
        "git",
        "-c", "core.fsmonitor=false",
        "-c", "core.untrackedCache=false",
        "-C", str(cwd),
    ] + list(args)
    try:
        return subprocess.run(
            command,
            input=input_data,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=_git_environment(),
            timeout=timeout,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as exc:
        raise ProjectTreeError("Git inspection failed: %s" % exc)


def _git_text(cwd: Path, *args: str) -> str:
    result = _run_git(cwd, args)
    if result.returncode != 0:
        return ""
    return os.fsdecode(result.stdout).strip()


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.relative_to(root)
        return True
    except ValueError:
        return False


def canonical_git_root(project_path: Pathish) -> Path:
    """Return the canonical root for a proven Git worktree.

    A repository subdirectory is accepted and resolves to its worktree root.
    Files, non-repositories, filesystem root, the user's home directory, and a
    path whose final component is itself a symlink are rejected.
    """
    if project_path is None or not str(project_path).strip():
        raise ProjectTreeError("A project path is required")
    lexical = Path(os.path.abspath(os.path.expanduser(str(project_path))))
    if lexical.is_symlink():
        raise ProjectTreeError("A project root may not be a symlink")
    try:
        candidate = lexical.resolve(strict=True)
    except (OSError, RuntimeError):
        raise ProjectTreeError("Project path does not exist")
    if not candidate.is_dir():
        raise ProjectTreeError("Project path must be a directory")

    forbidden = {Path("/").resolve(), Path.home().resolve()}
    if candidate in forbidden:
        raise ProjectTreeError("Filesystem root and the home directory are not projects")

    result = _run_git(candidate, ["rev-parse", "--show-toplevel"])
    if result.returncode != 0:
        raise ProjectTreeError("Path is not inside a Git worktree")
    raw_root = os.fsdecode(result.stdout).strip()
    if not raw_root:
        raise ProjectTreeError("Git did not report a worktree root")
    try:
        root = Path(raw_root).resolve(strict=True)
    except (OSError, RuntimeError):
        raise ProjectTreeError("Git worktree root is unavailable")
    if not root.is_dir() or root in forbidden:
        raise ProjectTreeError("Unsafe Git worktree root")
    if not _is_within(candidate, root):
        raise ProjectTreeError("Project path escaped its Git worktree")
    return root


def _relative_parts(relative_path: str) -> Tuple[str, ...]:
    raw = (relative_path or "").strip()
    if not raw:
        return ()
    if "\x00" in raw or "\\" in raw or raw.startswith("/"):
        raise ProjectTreeError("Tree paths must be safe project-relative paths")
    raw_parts = raw.split("/")
    if any(part in {"", ".", ".."} for part in raw_parts):
        raise ProjectTreeError("Tree paths may not contain empty, dot, or parent segments")
    parsed = PurePosixPath(raw)
    if parsed.is_absolute() or any(part in {".", ".."} for part in parsed.parts):
        raise ProjectTreeError("Tree path escaped the project")
    return tuple(parsed.parts)


def _is_excluded_relative(relative_path: str) -> bool:
    return any(part.lower() in _EXCLUDED_NAMES for part in PurePosixPath(relative_path).parts)


def _git_ignored(root: Path, paths: Iterable[str]) -> set:
    candidates = [path for path in paths if path]
    if not candidates:
        return set()
    # Prefix with ./ so a legal filename beginning with ':' cannot be parsed as
    # Git pathspec magic. `check-ignore --stdin` echoes the same safe prefix.
    payload = b"\0".join(os.fsencode("./" + path) for path in candidates) + b"\0"
    result = _run_git(root, ["check-ignore", "--stdin", "-z"], input_data=payload)
    if result.returncode not in (0, 1):
        # An ignore check that cannot be proven safe excludes the candidates.
        return set(candidates)
    ignored = set()
    for item in result.stdout.split(b"\0"):
        if not item:
            continue
        decoded = os.fsdecode(item)
        ignored.add(decoded[2:] if decoded.startswith("./") else decoded)
    return ignored


def _safe_directory(root: Path, relative_path: str) -> Tuple[Path, str]:
    parts = _relative_parts(relative_path)
    canonical_relative = "/".join(parts)
    if canonical_relative and _is_excluded_relative(canonical_relative):
        raise ProjectTreeError("Excluded build or repository metadata path")
    current = root
    for part in parts:
        current = current / part
        try:
            if current.is_symlink():
                target = current.resolve(strict=True)
                if not _is_within(target, root):
                    raise ProjectTreeError("External symlink traversal is not allowed")
                raise ProjectTreeError("Symlink directory traversal is not allowed")
        except OSError:
            raise ProjectTreeError("Tree path is unavailable")
    try:
        resolved = current.resolve(strict=True)
    except (OSError, RuntimeError):
        raise ProjectTreeError("Tree path does not exist")
    if not _is_within(resolved, root) or not resolved.is_dir():
        raise ProjectTreeError("Tree path must be a directory inside the project")
    if canonical_relative and canonical_relative in _git_ignored(root, [canonical_relative]):
        raise ProjectTreeError("Ignored directories are not available to Captain")
    return resolved, canonical_relative


def _safe_git_path(path: str) -> Optional[str]:
    try:
        parts = _relative_parts(path)
    except ProjectTreeError:
        return None
    relative = "/".join(parts)
    if not relative or _is_excluded_relative(relative):
        return None
    return relative


def _external_or_broken_symlink(root: Path, relative: str) -> Tuple[bool, bool]:
    path = root.joinpath(*PurePosixPath(relative).parts)
    if not path.is_symlink():
        return False, False
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError):
        return False, True
    return not _is_within(resolved, root), False


def _status_label(code: str) -> str:
    if code == "??":
        return "untracked"
    if code == "!!":
        return "ignored"
    if "U" in code or code in {"AA", "DD"}:
        return "conflicted"
    if "R" in code:
        return "renamed"
    if "C" in code:
        return "copied"
    if "A" in code:
        return "added"
    if "D" in code:
        return "deleted"
    if "M" in code or "T" in code:
        return "modified"
    return "changed"


def _git_status_records(root: Path) -> Tuple[List[dict], bool, int]:
    result = _run_git(
        root,
        ["status", "--porcelain=v1", "-z", "--untracked-files=all", "--ignore-submodules=none"],
        timeout=20.0,
    )
    if result.returncode != 0:
        raise ProjectTreeError("Could not inspect current Git status")
    output = result.stdout
    byte_truncated = len(output) > _MAX_GIT_OUTPUT_BYTES
    if byte_truncated:
        output = output[:_MAX_GIT_OUTPUT_BYTES]
        output = output[:output.rfind(b"\0") + 1] if b"\0" in output else b""
    tokens = output.split(b"\0")
    records: List[dict] = []
    blocked_symlinks = 0
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if not token or len(token) < 4:
            continue
        code = os.fsdecode(token[:2])
        relative = _safe_git_path(os.fsdecode(token[3:]))
        original = None
        if code[:1] in {"R", "C"} or code[1:2] in {"R", "C"}:
            if index < len(tokens) and tokens[index]:
                original = _safe_git_path(os.fsdecode(tokens[index]))
            index += 1
        if relative is None:
            continue
        external, broken = _external_or_broken_symlink(root, relative)
        if external or broken:
            blocked_symlinks += 1
            continue
        record = {
            "path": relative,
            "code": code,
            "state": _status_label(code),
        }
        if original:
            record["original_path"] = original
        records.append(record)
        if len(records) >= _MAX_STATUS_SCAN_RECORDS:
            return records, True, blocked_symlinks
    return records, byte_truncated, blocked_symlinks


def _status_for_entry(relative: str, is_directory: bool,
                      records: Sequence[dict]) -> dict:
    prefix = relative.rstrip("/") + "/"
    relevant = [
        record for record in records
        if record["path"] == relative
        or (is_directory and record["path"].startswith(prefix))
    ]
    if not relevant:
        return {"state": "clean", "codes": [], "changed_count": 0}
    states = sorted({record["state"] for record in relevant})
    return {
        "state": states[0] if len(states) == 1 else "mixed",
        "codes": sorted({record["code"] for record in relevant}),
        "changed_count": len(relevant),
    }


def _entry_record(root: Path, child: Path, relative: str,
                  status_records: Sequence[dict]) -> dict:
    is_link = child.is_symlink()
    is_directory = child.is_dir() and not is_link
    try:
        stat = child.lstat()
        size = int(stat.st_size)
        modified_at = datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds")
    except OSError:
        size = None
        modified_at = None
    kind = "symlink" if is_link else ("directory" if is_directory else "file")
    return {
        "name": child.name,
        "relative_path": relative,
        "kind": kind,
        "is_directory": is_directory,
        "is_symlink": is_link,
        "expandable": is_directory,
        "size": size,
        "modified_at": modified_at,
        "git": _status_for_entry(relative, is_directory, status_records),
    }


def list_project_tree(project_path: Pathish, relative_path: str = "",
                      limit: int = DEFAULT_TREE_LIMIT) -> dict:
    """List exactly one safe directory level within a canonical Git project."""
    limit = _bounded_limit(limit, MAX_TREE_LIMIT, "tree limit")
    root = canonical_git_root(project_path)
    directory, canonical_relative = _safe_directory(root, relative_path)
    status_records, status_truncated, status_blocked = _git_status_records(root)

    try:
        children = list(directory.iterdir())
    except OSError as exc:
        raise ProjectTreeError("Could not list project directory: %s" % exc)

    candidates: List[Tuple[Path, str]] = []
    hard_excluded = 0
    blocked_external = 0
    blocked_broken = 0
    for child in children:
        relative = child.relative_to(root).as_posix()
        if _is_excluded_relative(relative):
            hard_excluded += 1
            continue
        external, broken = _external_or_broken_symlink(root, relative)
        if external:
            blocked_external += 1
            continue
        if broken:
            blocked_broken += 1
            continue
        candidates.append((child, relative))

    ignored = _git_ignored(root, [relative for _child, relative in candidates])
    visible = [(child, relative) for child, relative in candidates if relative not in ignored]
    visible.sort(key=lambda item: (
        0 if item[0].is_dir() and not item[0].is_symlink() else 1,
        item[0].name.casefold(),
    ))
    returned = visible[:limit]
    entries = [
        _entry_record(root, child, relative, status_records)
        for child, relative in returned
    ]
    counts = Counter(entry["kind"] for entry in (
        _entry_record(root, child, relative, status_records)
        for child, relative in visible
    ))
    return {
        "project_name": root.name,
        "project_root": str(root),
        "relative_path": canonical_relative,
        "entries": entries,
        "counts": {
            "directories": counts.get("directory", 0),
            "files": counts.get("file", 0),
            "symlinks": counts.get("symlink", 0),
        },
        "visible_entries": len(visible),
        "returned_entries": len(entries),
        "truncated": len(visible) > len(entries),
        "git_status_truncated": status_truncated,
        "excluded": {
            "hard_excluded": hard_excluded,
            "git_ignored": len(ignored),
            "external_symlinks": blocked_external,
            "broken_symlinks": blocked_broken,
            "status_symlinks": status_blocked,
        },
    }


def captain_context(project_path: Pathish, *, tree_limit: int = DEFAULT_TREE_LIMIT,
                    status_limit: int = DEFAULT_STATUS_LIMIT) -> dict:
    """Return a bounded, content-free project overview for a Captain agent."""
    tree_limit = _bounded_limit(tree_limit, MAX_TREE_LIMIT, "tree limit")
    status_limit = _bounded_limit(status_limit, MAX_STATUS_LIMIT, "status limit")
    root = canonical_git_root(project_path)
    tree = list_project_tree(root, limit=tree_limit)
    records, scan_truncated, blocked_symlinks = _git_status_records(root)
    states = Counter(record["state"] for record in records)
    branch = _git_text(root, "symbolic-ref", "--quiet", "--short", "HEAD")[:200]
    head = _git_text(root, "rev-parse", "--verify", "--short=12", "HEAD")[:40]
    subject = _git_text(root, "log", "-1", "--format=%s")[:300] if head else ""
    changes = records[:status_limit]
    return {
        "schema": "list.captain-context.v1",
        "read_only": True,
        "project": {
            "name": root.name,
            "root": str(root),
        },
        "tree": tree,
        "git": {
            "branch": branch or None,
            "head": head or None,
            "head_subject": subject or None,
            "dirty": bool(records),
            "status_counts": dict(sorted(states.items())),
            "total_changes": len(records),
            "changes": changes,
            "truncated": scan_truncated or len(records) > len(changes),
            "blocked_symlinks": blocked_symlinks,
        },
    }
