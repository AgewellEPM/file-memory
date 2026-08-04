#!/usr/bin/env python3
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Iterable, Optional

from file_memory_ai import format_tags
from file_memory_config import (
    DEFAULT_EXCLUDES,
    DEFAULT_INDEX_ROOTS,
    input_int,
    input_required_text,
    input_text,
    normalize_path,
)


def collect_capture_input(
    path: Path,
    args,
    *,
    interactive: bool,
) -> tuple[str, str, Optional[str], Optional[str], int, str, Optional[str]]:
    if interactive:
        summary = input_required_text("Summary", default=args.summary or path.name)
        why = input_text("Why did you save this?", default=args.why or "", allow_empty=True)
        linked_to = input_text("Linked to (project, task, person, etc.)", default=args.linked_to or "", allow_empty=True)
        origin = input_text("Origin (download source / URL / ref)", default=args.origin or "", allow_empty=True)
        # watch leaves --importance unset (None); pressing Enter must yield a
        # real default, not None.
        importance = input_int(
            "Importance (1-5)",
            default=args.importance if args.importance is not None else 3,
        )
        tags = format_tags(input_text("Tags (comma-separated)", default=args.tags or "", allow_empty=True))
        notes = input_text("Notes", default=args.notes or "", allow_empty=True)
    else:
        summary = args.summary or path.name
        why = args.why or ""
        linked_to = args.linked_to or None
        origin = args.origin or None
        importance = args.importance if args.importance is not None else 3
        tags = format_tags(args.tags)
        notes = args.notes
    return (
        summary,
        why,
        linked_to,
        origin,
        importance,
        tags,
        notes,
    )


_warned_unreadable: set[str] = set()


def _walk_error(err: OSError) -> None:
    """os.walk swallows errors by default — on macOS that silently hides
    TCC denials (launchd-spawned python has no Desktop/Downloads grant),
    leaving a watcher that reads nothing and says nothing. Warn once per
    path so the logs tell the truth without spamming every poll."""
    target = getattr(err, "filename", None) or "?"
    if target in _warned_unreadable:
        return
    _warned_unreadable.add(target)
    print(f"[file_memory] cannot read {target}: {err}", file=sys.stderr)


def warn_unreadable_roots(roots: Iterable[str]) -> list[str]:
    """Probe each root for readability; returns the unreadable ones and
    prints remediation for the macOS TCC case."""
    unreadable: list[str] = []
    for raw_root in roots:
        try:
            with os.scandir(str(raw_root)) as it:
                next(it, None)
        except PermissionError as err:
            unreadable.append(str(raw_root))
            print(
                f"[file_memory] ERROR: macOS denied access to {raw_root} ({err}). "
                "Nothing in this folder can be watched or indexed.",
                file=sys.stderr,
            )
            print(
                "  Fix: System Settings > Privacy & Security > Full Disk Access "
                "-> add /usr/bin/python3, then restart the agent: "
                "launchctl kickstart -k gui/$UID/com.filememory.watch",
                file=sys.stderr,
            )
        except OSError:
            pass
    return unreadable


def index_paths(conn, roots: Iterable[str], include_hidden: bool, max_depth: Optional[int], dry_run: bool) -> int:
    from file_memory_storage import upsert_file_record

    count = 0
    from file_memory_config import iso_now
    now = iso_now()

    for raw_root in roots:
        root = normalize_path(raw_root)
        if not root.exists() or not root.is_dir():
            # stderr: this runs inside the MCP server, whose stdout is a
            # protocol stream — any bare print there corrupts framing.
            print(f"Skipping missing/non-dir root: {root}", file=sys.stderr)
            continue

        for current_root, dirs, files in os.walk(root, followlinks=False, onerror=_walk_error):
            depth = len(Path(current_root).relative_to(root).parts)
            if max_depth is not None and depth > max_depth:
                dirs[:] = []
                continue

            dirs[:] = [
                d
                for d in dirs
                if not (
                    (not include_hidden and d.startswith("."))
                    or d in DEFAULT_EXCLUDES
                )
            ]

            for name in files:
                if not include_hidden and name.startswith("."):
                    continue
                full = Path(current_root) / name
                try:
                    if full.is_dir():
                        continue
                    if not dry_run:
                        upsert_file_record(conn, full, indexed_at=now)
                    count += 1
                except PermissionError:
                    print(f"Permission denied while indexing: {full}", file=sys.stderr)
                except OSError:
                    print(f"Skipping inaccessible: {full}", file=sys.stderr)

    if not dry_run:
        conn.commit()
    return count


def discover_new_files(
    roots: Iterable[str],
    *,
    min_age_seconds: Optional[float],
    seen_paths: Optional[set[str]] = None,
    recursive: bool = True,
    include_hidden: bool = False,
    max_depth: Optional[int] = None,
) -> list[Path]:
    if seen_paths is None:
        seen_paths = set()
    new: list[Path] = []
    import time
    now = time.time()

    for raw_root in roots:
        directory = normalize_path(raw_root)
        if not directory.is_dir():
            continue

        if recursive:
            for current_root, dirs, files in os.walk(directory, followlinks=False, onerror=_walk_error):
                root_path = Path(current_root)
                try:
                    depth = len(root_path.relative_to(directory).parts)
                except ValueError:
                    depth = 0
                if max_depth is not None and depth > max_depth:
                    dirs[:] = []
                    continue

                dirs[:] = [
                    d
                    for d in dirs
                    if not (
                        (not include_hidden and d.startswith("."))
                        or d in DEFAULT_EXCLUDES
                    )
                ]
                for name in files:
                    if not include_hidden and name.startswith("."):
                        continue
                    full = root_path / name
                    if not full.is_file():
                        continue
                    key = str(full.resolve())
                    if key in seen_paths:
                        continue
                    if min_age_seconds is not None:
                        try:
                            age = now - full.stat().st_mtime
                        except OSError:
                            continue
                        if age < min_age_seconds:
                            continue
                    new.append(full)
                    seen_paths.add(key)
        else:
            for full in directory.iterdir():
                if not full.is_file():
                    continue
                if not include_hidden and full.name.startswith("."):
                    continue
                key = str(full.resolve())
                if key in seen_paths:
                    continue
                if min_age_seconds is not None:
                    try:
                        age = now - full.stat().st_mtime
                    except OSError:
                        continue
                    if age < min_age_seconds:
                        continue
                new.append(full)
                seen_paths.add(key)

    return new


def _safe_destination_path(destination: Path) -> Path:
    if not destination.exists():
        return destination

    stem = destination.stem
    suffix = destination.suffix
    parent = destination.parent
    counter = 1
    while True:
        candidate = parent / f"{stem}_{counter}{suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def _walk_sort_paths(
    roots: Iterable[str],
    *,
    recursive: bool,
    include_hidden: bool,
    max_depth: Optional[int],
    skip_names: Optional[set[str]] = None,
) -> list[tuple[Path, Path]]:
    skip_names = skip_names or set()
    results: list[tuple[Path, Path]] = []

    for raw_root in roots:
        root = normalize_path(raw_root)
        if not root.is_dir():
            continue

        if recursive:
            for current_root, dirs, files in os.walk(root, followlinks=False, onerror=_walk_error):
                root_path = Path(current_root)
                try:
                    depth = len(root_path.relative_to(root).parts)
                except ValueError:
                    depth = 0
                if max_depth is not None and depth > max_depth:
                    dirs[:] = []
                    continue

                dirs[:] = [
                    d
                    for d in dirs
                    if not (
                        (not include_hidden and d.startswith("."))
                        or d in DEFAULT_EXCLUDES
                        or d in skip_names
                    )
                ]
                for name in files:
                    if not include_hidden and name.startswith("."):
                        continue
                    full = root_path / name
                    if not full.is_file() or full.name == ".DS_Store":
                        continue
                    results.append((full, root))
        else:
            for full in root.iterdir():
                if not full.is_file() or full.name == ".DS_Store":
                    continue
                if not include_hidden and full.name.startswith("."):
                    continue
                results.append((full, root))

    return results


def _resolve_watch_roots(args) -> list[str]:
    if args.path:
        roots = [normalize_path(raw_root) for raw_root in args.path]
        valid_roots = [str(root) for root in roots if root.is_dir()]
        if args.path and not valid_roots:
            raise ValueError(f"No valid watch paths found: {', '.join(str(r) for r in roots)}")
        return valid_roots
    if args.all:
        return [str(Path.home())]
    return [str(Path(root).expanduser().resolve()) for root in DEFAULT_INDEX_ROOTS if Path(root).expanduser().resolve().is_dir()]


def _resolve_organize_roots(args) -> list[str]:
    if args.path:
        roots = [normalize_path(raw_root) for raw_root in args.path]
        valid_roots = [str(root) for root in roots if root.is_dir()]
        if args.path and not valid_roots:
            raise ValueError(f"No valid organize paths found: {', '.join(str(r) for r in roots)}")
        return valid_roots
    if args.all:
        return [str(Path(root).expanduser().resolve()) for root in DEFAULT_INDEX_ROOTS if Path(root).expanduser().resolve().is_dir()]
    return [str((Path.home() / "Desktop").expanduser().resolve())]


def _default_watch_origin(path: Path, roots: Iterable[str]) -> str:
    normalized = path.resolve()
    for raw_root in roots:
        root = Path(raw_root).resolve()
        try:
            normalized.relative_to(root)
            return str(root)
        except ValueError:
            pass
    return ""
