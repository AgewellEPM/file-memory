#!/usr/bin/env python3
from __future__ import annotations

"""Filesystem metadata helpers: preview cache, Finder tags, xattr, JSON sidecars.

Extracted from file_memory_storage.py. Leaf module: imports only stdlib +
file_memory_config; file_memory_storage re-exports these names."""

from pathlib import Path
import ctypes
import hashlib
import json
import os
import subprocess
import sys
from typing import Optional

from file_memory_config import _resolve_base_dir, _metadata_sidecar_path


PREVIEW_IMAGE_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".heic", ".webp", ".tiff", ".bmp", ".avif",
}


def preview_cache_path(path: Path) -> Path:
    """Stable, app-readable preview path for a captured image.

    Desktop/Documents TCC access is tied to the code signature on macOS. A
    development rebuild can therefore leave the GUI able to see a catalog row
    but unable to decode the original image. The capture process stores a
    derived thumbnail under List's own data directory so the journal remains
    visual across rebuilds. The digest intentionally includes the source path,
    size, and mtime so replacing an image cannot show a stale preview.
    """
    try:
        stat = path.stat()
        identity = f"{path.resolve()}\0{stat.st_size}\0{stat.st_mtime_ns}"
    except OSError:
        identity = str(path.expanduser())
    digest = hashlib.sha256(identity.encode("utf-8", errors="surrogateescape")).hexdigest()
    return _resolve_base_dir() / "previews" / f"{digest}.png"


def ensure_preview_cache(path: Path) -> Optional[Path]:
    """Create a bounded PNG preview without changing the original file."""
    if os.environ.get("LIST_APP_STORE") == "1":
        # Store builds render authorized image URLs directly. They must not
        # launch /usr/bin/sips from inside the sandbox.
        return None
    if path.suffix.lower() not in PREVIEW_IMAGE_EXTS or not path.is_file():
        return None
    target = preview_cache_path(path)
    if target.is_file() and target.stat().st_size > 0:
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix(".pending.png")
    try:
        result = subprocess.run(
            ["/usr/bin/sips", "-s", "format", "png", "-Z", "1200",
             str(path), "--out", str(temporary)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=20,
            check=False,
        )
        if result.returncode == 0 and temporary.is_file() and temporary.stat().st_size > 0:
            temporary.replace(target)
            return target
    except (OSError, subprocess.TimeoutExpired):
        pass
    try:
        temporary.unlink(missing_ok=True)
    except OSError:
        pass
    return None


FINDER_TAGS_XATTR = "com.apple.metadata:_kMDItemUserTags"


def _get_xattr(path: Path, attr: str) -> bytes:
    if hasattr(os, "getxattr"):
        return os.getxattr(path, attr)
    if sys.platform != "darwin":
        raise OSError("extended attributes are unavailable")

    libc = ctypes.CDLL(None, use_errno=True)
    getxattr = libc.getxattr
    getxattr.argtypes = [
        ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p,
        ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int,
    ]
    getxattr.restype = ctypes.c_ssize_t
    encoded_path = os.fsencode(path)
    encoded_attr = attr.encode("utf-8")
    size = getxattr(encoded_path, encoded_attr, None, 0, 0, 0)
    if size < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(path))
    if size == 0:
        return b""
    buffer = ctypes.create_string_buffer(size)
    actual = getxattr(encoded_path, encoded_attr, buffer, size, 0, 0)
    if actual < 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(path))
    return buffer.raw[:actual]


def _set_xattr(path: Path, attr: str, value: bytes) -> None:
    if hasattr(os, "setxattr"):
        os.setxattr(path, attr, value)
        return
    if sys.platform != "darwin":
        raise OSError("extended attributes are unavailable")

    libc = ctypes.CDLL(None, use_errno=True)
    setxattr = libc.setxattr
    setxattr.argtypes = [
        ctypes.c_char_p, ctypes.c_char_p, ctypes.c_void_p,
        ctypes.c_size_t, ctypes.c_uint32, ctypes.c_int,
    ]
    setxattr.restype = ctypes.c_int
    buffer = ctypes.create_string_buffer(value)
    result = setxattr(
        os.fsencode(path), attr.encode("utf-8"), buffer, len(value), 0, 0
    )
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(path))


def _read_finder_tags(path: Path) -> list[str]:
    try:
        import plistlib

        data = _get_xattr(path, FINDER_TAGS_XATTR)
        tags = plistlib.loads(data)
        return [str(t) for t in tags] if isinstance(tags, list) else []
    except (OSError, ValueError, plistlib.InvalidFileException):
        return []


def publish_finder_tags(path: Path, tags_csv: str) -> bool:
    """Merge our tags into the file's native Finder tags.

    This is the bridge to macOS-native search: Spotlight indexes
    _kMDItemUserTags, so AI-generated tags become findable from Cmd+Space /
    Finder and visible in Get Info. Existing user tags (which may carry
    "Name\\ncolor" suffixes) are preserved; comparison is on the name part,
    case-insensitively. Never raises — capture must not fail over cosmetics.
    """
    new_tags = [t.strip() for t in (tags_csv or "").split(",") if t.strip()]
    if not new_tags:
        return False
    try:
        existing = _read_finder_tags(path)
        seen = {tag.split("\n", 1)[0].lower() for tag in existing}
        merged = existing + [t for t in new_tags if t.lower() not in seen]
        if merged == existing:
            return True

        import plistlib

        blob = plistlib.dumps(merged, fmt=plistlib.FMT_BINARY)
        _set_xattr(path, FINDER_TAGS_XATTR, blob)
        return True
    except OSError as exc:
        print(f"[file_memory] WARNING: could not write Finder tags on {path}: {exc}", file=sys.stderr)
        return False


def xattr_get(path: Path, attr: str) -> Optional[str]:
    try:
        out = _get_xattr(path, attr).decode("utf-8", errors="replace").strip()
        return out if out else None
    except OSError:
        return None


def _load_metadata_sidecar(path: Path) -> Optional[dict]:
    sidecar = _metadata_sidecar_path(path)
    try:
        with open(sidecar, "r", encoding="utf-8") as handle:
            data = json.load(handle)
        return data if isinstance(data, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def _write_metadata_sidecar(
    path: Path,
    *,
    entry_id: Optional[int],
    summary: str,
    why: str,
    linked_to: str,
    origin: str,
    importance: int,
    tags: str,
    notes: str,
    saved_at: str,
) -> None:
    sidecar = _metadata_sidecar_path(path)
    payload: dict[str, object] = {
        "file_path": str(path),
        "history": [],
        "updated_at": saved_at,
    }
    if existing := _load_metadata_sidecar(path):
        if isinstance(existing, dict) and existing.get("file_path") == str(path):
            payload = existing
            payload.setdefault("history", [])
            if not isinstance(payload["history"], list):
                payload["history"] = []
        else:
            payload = {
                "file_path": str(path),
                "history": [],
                "updated_at": saved_at,
            }

    history = payload["history"]
    if not isinstance(history, list):
        history = []

    new_entry = {
        "entry_id": entry_id,
        "summary": summary,
        "why": why,
        "linked_to": linked_to,
        "origin": origin,
        "importance": importance,
        "tags": tags,
        "notes": notes,
        "saved_at": saved_at,
    }
    history = [entry for entry in history if isinstance(entry, dict)]
    history.insert(0, new_entry)
    payload["history"] = history[:30]
    payload["updated_at"] = saved_at

    try:
        sidecar.parent.mkdir(parents=True, exist_ok=True)
        with open(sidecar, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, indent=2)
    except OSError as exc:
        # The sidecar is the DB-independent recovery copy — losing it must
        # be visible, not silent. The DB entry itself already committed.
        print(
            f"[file_memory] WARNING: could not write metadata sidecar for {path}: {exc}",
            file=sys.stderr,
        )
