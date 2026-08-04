#!/usr/bin/env python3
from __future__ import annotations

"""
Core configuration and shared lightweight primitives for File Memory.

This module intentionally contains small, single-purpose helpers used throughout
the refactored codebase.
"""

import hashlib
import os
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional


FILE_MEMORY_VERSION = "0.5.0"

DEFAULT_BASE_DIR = Path.home() / ".file_memory"
FILE_MEMORY_BASE_DIR_ENV = "FILE_MEMORY_BASE_DIR"

XATTR_PREFIX = "com.filememory"
XATTR_META = f"{XATTR_PREFIX}.meta"

DEFAULT_INDEX_ROOTS = [
    "~/Desktop",
    "~/Documents",
    "~/Downloads",
    "~/Pictures",
    "~/Movies",
    "~/Music",
]
DEFAULT_EXCLUDES = {
    ".git",
    "node_modules",
    ".venv",
    "__pycache__",
    ".idea",
    ".cache",
}
DEFAULT_OLLAMA_MODEL = "llama3.2:1b"
DEFAULT_GEMINI_MODEL = "gemini-2.5-flash"
DEFAULT_ORGANIZE_CATEGORY = "Miscellaneous"
DEFAULT_ORGANIZE_DEST = "Organized"
GEMINI_IMAGE_MAX_BYTES = 4 * 1024 * 1024


STOP_WORDS = {
    "a",
    "an",
    "and",
    "are",
    "as",
    "at",
    "be",
    "for",
    "from",
    "how",
    "i",
    "in",
    "is",
    "it",
    "last",
    "on",
    "of",
    "that",
    "the",
    "this",
    "to",
    "was",
    "what",
    "when",
    "where",
    "who",
    "will",
    "you",
    "your",
}


_OVERRIDE_BASE_DIR: Optional[Path] = None


def _normalize_base_dir(raw: Optional[str]) -> Optional[Path]:
    if not raw:
        return None
    candidate = Path(raw).expanduser()
    if candidate.exists() and candidate.is_file():
        return candidate.parent
    if not candidate.exists() and candidate.suffix:
        return candidate.parent
    return candidate


def _resolve_base_dir(raw: Optional[str] = None) -> Path:
    if raw is not None:
        normalized = _normalize_base_dir(raw)
        if normalized is None:
            return DEFAULT_BASE_DIR
        return normalized
    if _OVERRIDE_BASE_DIR is not None:
        return _OVERRIDE_BASE_DIR
    env_value = os.environ.get(FILE_MEMORY_BASE_DIR_ENV)
    normalized = _normalize_base_dir(env_value)
    if normalized is not None:
        return normalized
    return DEFAULT_BASE_DIR


def set_base_dir(raw: Optional[str]) -> None:
    global _OVERRIDE_BASE_DIR
    _OVERRIDE_BASE_DIR = _normalize_base_dir(raw)


def _configure_base_dir_if_missing(args_base_dir: Optional[str], *, prompt_if_tty: bool = False) -> None:
    if args_base_dir is not None:
        set_base_dir(args_base_dir)
        return
    if _OVERRIDE_BASE_DIR is not None:
        return
    if not prompt_if_tty or not sys.stdin.isatty():
        return
    picked = pick_base_dir_interactively(str(_resolve_base_dir()))
    if picked:
        set_base_dir(picked)


def _metadata_sidecar_dir(raw_base_dir: Optional[str] = None) -> Path:
    return _resolve_base_dir(raw_base_dir) / "metadata_sidecar"


def _hash_path(path: Path) -> str:
    return hashlib.sha256(str(path.resolve()).encode("utf-8")).hexdigest()


def _metadata_sidecar_path(path: Path, *, raw_base_dir: Optional[str] = None) -> Path:
    digest = _hash_path(path)
    sidecar_dir = _metadata_sidecar_dir(raw_base_dir)
    return sidecar_dir / digest[:2] / digest[2:4] / f"{digest}.json"


def _config_path() -> Path:
    return _resolve_base_dir() / "config.json"


def load_config() -> dict:
    try:
        import json

        with open(_config_path(), "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config_value(key: str, value) -> None:
    import json

    config = load_config()
    config[key] = value
    path = _config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(config, handle, indent=2)


def iso_now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def parse_datetime(raw: Optional[str]) -> Optional[datetime]:
    if not raw:
        return None
    raw = raw.strip()
    if not raw:
        return None
    try:
        return datetime.fromisoformat(raw)
    except ValueError:
        try:
            return datetime.strptime(raw, "%Y-%m-%d")
        except ValueError:
            # Library code must never raise SystemExit: long-running callers
            # (MCP server, watch loop, REPL) convert or report this instead.
            raise ValueError(
                "Invalid datetime '{raw}'. Use ISO format e.g. 2026-08-01 or 2026-08-01T15:30:00".format(
                    raw=raw
                )
            )


_BARE_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_datetime_end(raw: Optional[str]) -> Optional[datetime]:
    """Parse an UPPER-bound datetime.

    A bare date means "through the end of that day": filters compare with
    saved_at < end, so '--until 2026-08-03' must yield Aug 4 00:00, not
    Aug 3 00:00 (which would exclude the entire named day).
    """
    parsed = parse_datetime(raw)
    if parsed is None:
        return None
    if raw is not None and _BARE_DATE_RE.match(raw.strip()):
        return parsed + timedelta(days=1)
    return parsed


def input_text(prompt: str, *, default: str = "", allow_empty: bool = True) -> str:
    label = f"{prompt}"
    if default:
        label += f" [{default}]"
    label += ": "
    value = input(label).strip()
    if value:
        return value
    return "" if allow_empty else default


def input_required_text(prompt: str, *, default: str = "") -> str:
    value = input_text(prompt, default=default, allow_empty=False)
    while not value:
        print("  value is required.")
        value = input_text(prompt, default=default, allow_empty=False)
    return value


def input_int(prompt: str, *, default: int = 3, minimum: int = 1, maximum: int = 5) -> int:
    while True:
        raw = input_text(prompt, default=str(default), allow_empty=True)
        if not raw:
            return default
        try:
            value = int(raw)
        except ValueError:
            print(f"  please enter an integer between {minimum} and {maximum}")
            continue
        if minimum <= value <= maximum:
            return value
        print(f"  please enter a value between {minimum} and {maximum}")


def pick_base_dir_interactively(raw_default: Optional[str] = None) -> str:
    current = _resolve_base_dir(raw_default)
    default_text = str(current)
    chosen = input_text(
        "Metadata store directory (enter an absolute path)",
        default=default_text,
        allow_empty=True,
    )
    return chosen or default_text


def normalize_path(raw: str) -> Path:
    p = Path(raw).expanduser()
    if not p.is_absolute():
        p = (Path.cwd() / p).resolve()
    else:
        p = p.resolve()
    return p


@dataclass
class SearchFilters:
    query: Optional[str] = None
    start: Optional[datetime] = None
    end: Optional[datetime] = None
    min_importance: Optional[int] = None
    max_importance: Optional[int] = None
    limit: int = 25
    # When True, query terms match with OR semantics instead of requiring
    # every term (recall-first mode used by ask's relaxed retry).
    any_term: bool = False
    # When True, terms are plural-stemmed before matching. Only ask's
    # relaxation stages set this — exact matching always runs first.
    stem_terms: bool = False


@dataclass
class AutoMetadata:
    summary: str
    why: str
    linked_to: str
    origin: str
    importance: int
    tags: str
    category: str
    notes: str = ""
