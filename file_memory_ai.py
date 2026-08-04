#!/usr/bin/env python3
from __future__ import annotations

import base64
import json
import mimetypes
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

from file_memory_config import (
    DEFAULT_GEMINI_MODEL,
    DEFAULT_ORGANIZE_CATEGORY,
    AutoMetadata,
)


def _read_file_text_preview(path: Path, limit: int = 8192) -> str:
    try:
        with open(path, "rb") as handle:
            data = handle.read(limit)
    except OSError:
        return ""
    # Binary files (images, archives, executables) must not leak decoded
    # garbage into the prompt — it wastes context (and overflowed the local
    # model's window: PNG bytes cost ~5KB of noise per file).
    if b"\x00" in data:
        return ""
    return data.decode("utf-8", errors="ignore").strip().replace("\n", " ")


def format_tags(raw_tags: Optional[str]) -> str:
    if not raw_tags:
        return ""
    parts = [chunk.strip() for chunk in raw_tags.split(",")]
    parts = [p for p in parts if p]
    return ",".join(dict.fromkeys(parts))


def _fallback_category(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix in {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic", ".tif", ".tiff"}:
        return "Images"
    if suffix in {".mov", ".mp4", ".m4v", ".avi", ".mkv", ".webm", ".mpg", ".mpeg"}:
        return "Videos"
    if suffix in {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".opus"}:
        return "Audio"
    if suffix in {".zip", ".gz", ".tar", ".bz2", ".xz", ".7z", ".rar"}:
        return "Archives"
    if suffix in {".pdf"}:
        return "PDFs"
    if suffix in {
        ".doc",
        ".docx",
        ".txt",
        ".md",
        ".rtf",
        ".odt",
        ".ppt",
        ".pptx",
        ".xls",
        ".xlsx",
        ".csv",
    }:
        return "Documents"
    if suffix in {".app"}:
        return "Apps"
    if suffix in {".py", ".js", ".ts", ".tsx", ".jsx", ".swift", ".go", ".rb", ".c", ".cpp", ".h", ".java", ".kt", ".rs", ".php"}:
        return "Code"
    return DEFAULT_ORGANIZE_CATEGORY


def _sanitize_category(raw_category: str) -> str:
    if not raw_category:
        return DEFAULT_ORGANIZE_CATEGORY
    value = raw_category.strip()
    value = re.sub(r"[\\/]+", "-", value)
    value = re.sub(r"[^A-Za-z0-9 _-]", "", value)
    value = re.sub(r"\s+", " ", value).strip()
    if not value:
        return DEFAULT_ORGANIZE_CATEGORY
    return value.title()


def _normalize_importance(raw: Optional[str | int]) -> int:
    if raw is None:
        return 3
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return 3
    if value < 1:
        return 1
    if value > 5:
        return 5
    return value


def _clean_str(value: object) -> str:
    """Coerce an arbitrary JSON value from the LLM to a clean string.

    The model is asked for strings but may return numbers, lists, or null;
    none of those may crash metadata inference, and None must become ""
    (not the literal string "None") so `or fallback` still applies.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value.strip()
    return str(value).strip()


def _parse_json_tags(raw_tags: object) -> str:
    if isinstance(raw_tags, list):
        values = [str(t).strip() for t in raw_tags if str(t).strip()]
        return format_tags(",".join(values))
    if isinstance(raw_tags, str):
        return format_tags(raw_tags)
    return ""


def _get_gemini_api_key() -> Optional[str]:
    import os
    return os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")


def _normalize_gemini_model(requested: Optional[str]) -> str:
    if requested:
        return requested.strip()
    return DEFAULT_GEMINI_MODEL


def _pick_first_json_object(raw: str) -> Optional[str]:
    first = raw.find("{")
    if first < 0:
        return None

    depth = 0
    in_string = False
    escape = False
    for idx in range(first, len(raw)):
        char = raw[idx]
        if escape:
            escape = False
            continue
        if char == "\\" and in_string:
            escape = True
            continue
        if char == '"':
            in_string = not in_string
            continue
        if in_string:
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return raw[first : idx + 1]
    return None


def _extract_json(raw: str) -> Optional[dict]:
    if not raw:
        return None
    text = raw.strip()

    match = re.search(r"```json(.*?)```", text, re.IGNORECASE | re.DOTALL)
    if match:
        text = match.group(1).strip()

    if not text.startswith("{"):
        text = _pick_first_json_object(text) or ""
    if not text:
        return None

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        return None


_warned_no_key = False


def _call_gemini(parts: list[dict], model: Optional[str]) -> Optional[str]:
    global _warned_no_key
    api_key = _get_gemini_api_key()
    if not api_key:
        if not _warned_no_key:
            print(
                "[file_memory] GEMINI_API_KEY/GOOGLE_API_KEY not set — AI metadata disabled",
                file=sys.stderr,
            )
            _warned_no_key = True
        return None

    model_name = _normalize_gemini_model(model)
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model_name}:generateContent?key={api_key}"
    payload = {
        "contents": [
            {
                "role": "user",
                "parts": parts,
            }
        ],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
        },
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=20.0) as response:
            body = response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        print(f"[file_memory] Gemini request failed: HTTP {exc.code} {exc.reason}", file=sys.stderr)
        return None
    except (urllib.error.URLError, TimeoutError) as exc:
        print(f"[file_memory] Gemini unreachable: {exc}", file=sys.stderr)
        return None

    try:
        data = json.loads(body)
    except json.JSONDecodeError:
        print("[file_memory] Gemini returned unparseable JSON body", file=sys.stderr)
        return None

    candidates = data.get("candidates", [])
    if not candidates:
        return None
    response_parts = candidates[0].get("content", {}).get("parts", [])
    for part in response_parts:
        text = part.get("text")
        if isinstance(text, str) and text.strip():
            return text.strip()
    return None


def _build_metadata_prompt(path: Path, mime: str, size: int, preview: str, origin_hint: str) -> str:
    prompt = (
        "You are helping organize a local computer by generating memory metadata for files.\n"
        "Read the file information and return a JSON object with:\n"
        '  "summary", "why", "linked_to", "origin", "category", "tags", "importance"\n'
        'Use short plain strings. "tags" must be array of strings. "importance" is 1-5.\n'
        "If you are unsure, use fallback defaults.\n"
        f'file_name: "{path.name}"\n'
        f'parent_folder: "{path.parent.name}"\n'
        f'extension: "{path.suffix or "none"}"\n'
        f'mime_type: "{mime}"\n'
        f"file_size_bytes: {size}\n"
        f"origin_hint: {origin_hint}\n"
        "For image files, rely on visual content. For non-image files, use filename + context.\n"
        "Only return JSON, no markdown."
    )
    if preview:
        prompt += f'\nText preview: "{preview}"'
    return prompt


def _image_b64_or_none(path: Path, mime: str, size: int) -> Optional[str]:
    from file_memory_config import GEMINI_IMAGE_MAX_BYTES

    if not mime.startswith("image/") or size > GEMINI_IMAGE_MAX_BYTES:
        return None
    try:
        with open(path, "rb") as handle:
            return base64.b64encode(handle.read()).decode("ascii")
    except OSError:
        return None


def _metadata_from_json(data: dict, path: Path, origin_hint: str) -> AutoMetadata:
    summary = _clean_str(data.get("summary")) or f"File: {path.name}"
    why = _clean_str(data.get("why")) or "Organized automatically."
    linked_to = _clean_str(data.get("linked_to")) or path.parent.name
    origin = _clean_str(data.get("origin")) or origin_hint
    category = _sanitize_category(_clean_str(data.get("category")))
    importance = _normalize_importance(data.get("importance"))
    tags = _parse_json_tags(data.get("tags"))

    if not tags:
        tags = format_tags(
            ",".join(
                filter(
                    None,
                    [
                        path.suffix.lstrip("."),
                        category,
                        path.parent.name,
                    ],
                )
            )
        )

    return AutoMetadata(
        summary=summary,
        why=why,
        linked_to=linked_to,
        origin=origin,
        importance=importance,
        tags=tags,
        category=category,
        notes="",
    )


def _file_facts(path: Path) -> Optional[tuple[str, int, str]]:
    mime = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
    try:
        size = path.stat().st_size
    except OSError:
        return None
    return mime, size, _read_file_text_preview(path)


def _infer_file_metadata_with_ai(
    path: Path,
    *,
    origin_hint: str,
    model: Optional[str],
) -> Optional[AutoMetadata]:
    facts = _file_facts(path)
    if facts is None:
        return None
    mime, size, preview = facts

    parts: list[dict] = [{"text": _build_metadata_prompt(path, mime, size, preview, origin_hint)}]
    image_b64 = _image_b64_or_none(path, mime, size)
    if image_b64:
        parts.append({"inlineData": {"mimeType": mime, "data": image_b64}})

    response_text = _call_gemini(parts, model=model)
    if not response_text:
        return None

    data = _extract_json(response_text)
    if not isinstance(data, dict):
        return None
    return _metadata_from_json(data, path, origin_hint)


OLLAMA_URL = "http://localhost:11434"
_LOCAL_VISION_HINTS = ("vl", "llava", "vision", "moondream", "bakllava", "minicpm-v", "gemma3")
_announced_local_model: Optional[str] = None


def _ollama_list_models() -> list[dict]:
    req = urllib.request.Request(f"{OLLAMA_URL}/api/tags", method="GET")
    try:
        with urllib.request.urlopen(req, timeout=2.0) as response:
            data = json.loads(response.read().decode("utf-8", errors="replace"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        return []
    models = data.get("models", [])
    return models if isinstance(models, list) else []


def _model_is_vision(model: dict) -> bool:
    name = str(model.get("name", "")).lower()
    families = [str(f).lower() for f in (model.get("details", {}) or {}).get("families", []) or []]
    if any("vl" in fam or fam in {"clip", "mllama"} for fam in families):
        return True
    return any(hint in name for hint in _LOCAL_VISION_HINTS)


def _pick_local_metadata_model(models: list[dict], *, needs_vision: bool) -> Optional[str]:
    if needs_vision:
        for model in models:
            if _model_is_vision(model):
                return str(model.get("name"))
        return None
    # Text metadata: prefer an instruct-tuned general model, else anything.
    for model in models:
        if "instruct" in str(model.get("name", "")).lower():
            return str(model.get("name"))
    return str(models[0].get("name")) if models else None


def _call_ollama_generate(model: str, prompt: str, images_b64: list[str]) -> Optional[str]:
    payload: dict = {
        "model": model,
        "prompt": prompt,
        "stream": False,
        "format": "json",
        # Default ctx is 4096, which image tokens alone can overflow (400
        # exceed_context_size_error observed with a 1.3MB screenshot).
        "options": {"num_ctx": 8192},
    }
    if images_b64:
        payload["images"] = images_b64
    req = urllib.request.Request(
        f"{OLLAMA_URL}/api/generate",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        # Generous timeout: a cold local model loads weights on first call.
        with urllib.request.urlopen(req, timeout=120.0) as response:
            data = json.loads(response.read().decode("utf-8", errors="replace"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        print(f"[file_memory] local Ollama call failed: {exc}", file=sys.stderr)
        return None
    text = data.get("response")
    return text.strip() if isinstance(text, str) and text.strip() else None


def _ollama_chat(
    messages: list[dict],
    *,
    model: Optional[str] = None,
    timeout: float = 180.0,
) -> Optional[str]:
    """Free-form local chat turn (journal narrative, conversation).

    Unlike _call_ollama_generate this does NOT force JSON output.
    Returns None when no local model/server is available — callers must
    degrade gracefully.
    """
    model_name = model
    if not model_name:
        model_name = _pick_local_metadata_model(_ollama_list_models(), needs_vision=False)
    if not model_name:
        return None

    payload = {"model": model_name, "messages": messages, "stream": False,
               "options": {"num_ctx": 8192}}
    req = urllib.request.Request(
        f"{OLLAMA_URL}/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            data = json.loads(response.read().decode("utf-8", errors="replace"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        print(f"[file_memory] local chat failed: {exc}", file=sys.stderr)
        return None
    content = (data.get("message") or {}).get("content")
    return content.strip() if isinstance(content, str) and content.strip() else None


def _infer_file_metadata_with_local(
    path: Path,
    *,
    origin_hint: str,
    model: Optional[str] = None,
) -> Optional[AutoMetadata]:
    """Metadata inference that never leaves the machine (Ollama)."""
    global _announced_local_model
    facts = _file_facts(path)
    if facts is None:
        return None
    mime, size, preview = facts
    image_b64 = _image_b64_or_none(path, mime, size)

    model_name = model
    if not model_name:
        models = _ollama_list_models()
        model_name = _pick_local_metadata_model(models, needs_vision=image_b64 is not None)
    if not model_name:
        return None

    if model_name != _announced_local_model:
        print(f"[file_memory] local AI metadata via Ollama model {model_name}", file=sys.stderr)
        _announced_local_model = model_name

    prompt = _build_metadata_prompt(path, mime, size, preview, origin_hint)
    response_text = _call_ollama_generate(model_name, prompt, [image_b64] if image_b64 else [])
    if not response_text:
        return None
    data = _extract_json(response_text)
    if not isinstance(data, dict):
        return None
    return _metadata_from_json(data, path, origin_hint)


def _infer_file_metadata_fallback(path: Path, *, origin_hint: str) -> AutoMetadata:
    category = _sanitize_category(_fallback_category(path))
    return AutoMetadata(
        summary=f"{category} file: {path.name}",
        why=f"Auto-organized from {path.parent.name}",
        linked_to=path.parent.name,
        origin=origin_hint or str(path.parent),
        importance=3,
        tags=format_tags(
            ",".join(
                filter(
                    None,
                    [category, path.suffix.lstrip("."), path.parent.name],
                )
            )
        ),
        category=category,
        notes="",
    )


def infer_file_metadata(
    path: Path,
    *,
    origin_hint: str,
    model: Optional[str] = None,
    use_gemini: bool = True,
    provider: str = "auto",
) -> AutoMetadata:
    """Infer metadata via the chosen AI provider, else marked fallback.

    provider:
      - "local":  Ollama only — content never leaves the machine.
      - "gemini": Google Gemini only.
      - "auto":   local first (privacy default) when no explicit --ai-model
                  is given; an explicit model name means Gemini-first to
                  preserve the historical --ai-model contract.
    """
    if not use_gemini:
        return _infer_file_metadata_fallback(path, origin_hint=origin_hint)

    # Universal provider chain (local / claude / openai / gemini / grok /
    # deepseek / qwen / kimi / glm / anthropic / custom). Late import:
    # providers builds on this module's primitives.
    from file_memory_providers import complete_text

    meta: Optional[AutoMetadata] = None
    facts = _file_facts(path)
    if facts is not None:
        mime, size, preview = facts
        image_b64 = _image_b64_or_none(path, mime, size)
        text, _used = complete_text(
            _build_metadata_prompt(path, mime, size, preview, origin_hint),
            image_b64=image_b64,
            image_path=str(path) if image_b64 else None,
            image_mime=mime,
            provider=provider,
            model=model,
        )
        if text:
            data = _extract_json(text)
            if isinstance(data, dict):
                meta = _metadata_from_json(data, path, origin_hint)
    if meta is not None:
        return meta

    # AI was requested but unavailable: degrade LOUDLY and mark the entry
    # so junk-labeled files are identifiable and re-enrichable.
    print(
        f"[file_memory] AI metadata unavailable for {path.name}; using filename fallback",
        file=sys.stderr,
    )
    meta = _infer_file_metadata_fallback(path, origin_hint=origin_hint)
    meta.tags = format_tags(f"{meta.tags},ai-fallback")
    return meta
