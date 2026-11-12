#!/usr/bin/env python3
from __future__ import annotations

"""Per-minute visual transcription of archived MP4s with the local vision model.

Split from the former ``file_memory_video`` monolith without behavior change.
ffmpeg samples one 3x2 contact sheet per minute, the private Ollama vision
model describes it, and the reply is normalized into six time-aligned factual
observations plus visible transitions.  No cloud provider is consulted; when
the local service is unavailable ``LocalVisionUnavailable`` is raised so the
archive stays retryable instead of failing.
"""

import base64
import hashlib
import os
import shutil
import subprocess
from pathlib import Path

from file_memory_ai import (
    _call_ollama_generate,
    _extract_json,
    _model_is_vision,
    _ollama_list_models,
)
from file_memory_video_redact import (
    _confidence,
    _description_requires_inference,
    _neutralize_actor_claim,
    _neutralize_string_list,
    _normalize_app_list,
    _string_list,
    redact_secrets,
)
from file_memory_video_schema import (
    DEFAULT_VISION_MODEL,
    MINUTE_SAMPLE_COUNT,
    MINUTE_SAMPLE_SECONDS,
    VISION_MODEL_ENV,
    LocalVisionUnavailable,
)


def _vision_model() -> str:
    requested = os.environ.get(VISION_MODEL_ENV, DEFAULT_VISION_MODEL).strip()
    models = _ollama_list_models()
    names = [str(item.get("name") or "") for item in models]
    if requested in names:
        return requested
    requested_base = requested.split(":", 1)[0]
    for item in models:
        name = str(item.get("name") or "")
        if name.split(":", 1)[0] == requested_base and _model_is_vision(item):
            return name
    for item in models:
        if _model_is_vision(item):
            return str(item.get("name") or "")
    raise LocalVisionUnavailable(
        "No local Ollama vision model is ready; LIST video analysis stays local and will not fall back to cloud"
    )


def _ffmpeg_path() -> str:
    for candidate in ("/opt/homebrew/bin/ffmpeg", "/usr/local/bin/ffmpeg"):
        if Path(candidate).is_file() and os.access(candidate, os.X_OK):
            return candidate
    found = shutil.which("ffmpeg")
    if found:
        return found
    raise ValueError("ffmpeg is required to sample archived MP4s and is not available")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _extract_minute_sheet(video: Path, work_dir: Path, minute: int) -> Path:
    output = work_dir / f"minute-{minute:02d}.png"
    command = [
        _ffmpeg_path(), "-nostdin", "-y", "-v", "error",
        "-ss", str(minute * 60), "-t", "60", "-i", str(video),
        "-vf",
        f"fps=1/{MINUTE_SAMPLE_SECONDS},scale=800:-2,"
        f"tile=3x2:padding=4:margin=4:color=black",
        "-frames:v", "1", str(output),
    ]
    result = subprocess.run(
        command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, timeout=90, check=False,
    )
    if result.returncode != 0 or not output.is_file():
        raise RuntimeError(
            f"ffmpeg could not sample minute {minute + 1}: "
            f"{result.stderr.strip()[:300] or 'no output image'}"
        )
    try:
        output.chmod(0o600)
    except OSError:
        pass
    return output


def _minute_prompt(minute: int) -> str:
    first = minute * 60
    offsets = [first + index * MINUTE_SAMPLE_SECONDS for index in range(MINUTE_SAMPLE_COUNT)]
    return f"""Factual visual transcript. This is one 3x2 contact sheet containing six
chronological macOS screenshots, row-major, at exact full-video offsets
{','.join(str(value) for value in offsets)} seconds.

Return ONLY compact JSON in this exact short-key schema:
{{"f":[{{"t":{offsets[0]},"d":"visible state <=24 words","x":["visible text <=3 items"],"a":["app"],"c":0.0}}],
 "g":[{{"f":{offsets[0]},"t":{offsets[1]},"d":"visible before/after change","i":null,"e":"pixel evidence","c":0.0}}],
 "s":"factual summary <=2 sentences","i":null,"u":[]}}

`f` MUST contain exactly six objects in the listed offset order. Facts only.
Do not claim clicks, keys, file operations, success, failure, identity, thought,
or intent just because text/control is visible. Never name “the user” as the
actor; actor identity is unconfirmed. Put only genuinely visible
changes in `g`; use [] if unchanged. Replace any password, passcode, access or
authentication code, API key, token, private key, recovery phrase, or likely
credential with [REDACTED SECRET]. Complete compact JSON matters most."""


def _minute_retry_prompt(minute: int) -> str:
    first = minute * 60
    offsets = [first + index * MINUTE_SAMPLE_SECONDS for index in range(MINUTE_SAMPLE_COUNT)]
    return f"""Read the six frames in this 3x2 grid row-major at offsets
{','.join(str(value) for value in offsets)}. Return ONLY:
{{"f":[{{"t":{offsets[0]},"d":"visible state <=18 words","x":[],"a":[],"c":0.0}}]}}
The `f` array must have exactly six objects, one for every listed offset. Facts
only; never invent an action or name “the user” as actor. Redact credentials
as [REDACTED SECRET]."""


def _normalize_minute(raw: dict, minute: int) -> dict:
    first = minute * 60
    expected = [first + index * MINUTE_SAMPLE_SECONDS for index in range(MINUTE_SAMPLE_COUNT)]
    observations = []
    raw_observations = raw.get("f") if isinstance(raw.get("f"), list) else raw.get("observations")
    if isinstance(raw_observations, list):
        for index, item in enumerate(raw_observations[:MINUTE_SAMPLE_COUNT]):
            if not isinstance(item, dict):
                continue
            offset = item.get("t", item.get("offset_seconds", expected[index]))
            raw_description = item.get("d", item.get("factual_description"))
            try:
                offset_value = float(offset)
            except (TypeError, ValueError):
                offset_value = float(expected[index])
            observations.append({
                "offset_seconds": max(float(first), min(float(first + 59), offset_value)),
                "factual_description": _neutralize_actor_claim(
                    raw_description, 800
                )
                    or "The sampled frame was available, but the local model supplied no reliable description.",
                "visible_text": _string_list(item.get("x", item.get("visible_text")), 6),
                "apps": _normalize_app_list(item.get("a", item.get("apps")), 8),
                "confidence": _confidence(item.get("c", item.get("confidence")), 0.45),
                "inferred": bool(item.get("inferred", False))
                    or _description_requires_inference(raw_description),
            })
    # Some small local models return parallel arrays despite the requested
    # schema.  Recover those without treating their action prose as fact.
    if not observations and isinstance(raw.get("factual_description"), list):
        descriptions = raw.get("factual_description") or []
        confidences = raw.get("confidence") if isinstance(raw.get("confidence"), list) else []
        apps = _string_list(raw.get("apps"), 8)
        visible = _string_list(raw.get("visible_text"), 12)
        for index, offset in enumerate(expected):
            description = descriptions[index] if index < len(descriptions) else ""
            observations.append({
                "offset_seconds": float(offset),
                "factual_description": _neutralize_actor_claim(description, 800)
                    or "No reliable visual description was returned for this frame.",
                "visible_text": visible,
                "apps": apps,
                "confidence": _confidence(confidences[index] if index < len(confidences) else 0.35),
                "inferred": _description_requires_inference(description),
            })
    by_offset = {int(round(item["offset_seconds"])): item for item in observations}
    normalized = []
    for offset in expected:
        normalized.append(by_offset.get(offset, {
            "offset_seconds": float(offset),
            "factual_description": "No reliable visual description was returned for this sampled frame.",
            "visible_text": [], "apps": [], "confidence": 0.2, "inferred": False,
        }))
    transitions = []
    raw_transitions = raw.get("g") if isinstance(raw.get("g"), list) else raw.get("transitions")
    if isinstance(raw_transitions, list):
        for item in raw_transitions[:12]:
            if not isinstance(item, dict):
                continue
            change = _neutralize_actor_claim(
                item.get("d") or item.get("visible_change") or item.get("change"), 600
            )
            if not change:
                continue
            try:
                start = float(item.get("f", item.get("from_offset_seconds", first)))
                end = float(item.get("t", item.get("to_offset_seconds", start + MINUTE_SAMPLE_SECONDS)))
            except (TypeError, ValueError):
                continue
            transitions.append({
                "from_offset_seconds": max(float(first), min(float(first + 59), start)),
                "to_offset_seconds": max(float(first), min(float(first + 59), end)),
                "visible_change": change,
                "inferred_action": _neutralize_actor_claim(
                    item.get("i", item.get("inferred_action")), 500
                ) or None,
                "evidence": _neutralize_actor_claim(
                    item.get("e", item.get("evidence")), 600
                ) or change,
                "confidence": _confidence(item.get("c", item.get("confidence")), 0.5),
            })
    summary = _neutralize_actor_claim(
        raw.get("s", raw.get("minute_summary")), 1200
    )
    if not summary and normalized:
        summary = (
            f"At +{expected[0]}s, {normalized[0]['factual_description']} "
            f"At +{expected[-1]}s, {normalized[-1]['factual_description']}"
        )
    return redact_secrets({
        "minute": minute + 1,
        "observations": normalized,
        "transitions": transitions,
        "minute_summary": summary or "No reliable minute-level summary was returned.",
        "possible_intent": _neutralize_actor_claim(
            raw.get("i", raw.get("possible_intent")), 500
        ) or None,
        "uncertainties": _neutralize_string_list(
            raw.get("u", raw.get("uncertainties")), 12
        ),
    })


def analyze_minute(video: Path, work_dir: Path, minute: int, model: str) -> dict:
    sheet = _extract_minute_sheet(video, work_dir, minute)
    encoded = base64.b64encode(sheet.read_bytes()).decode("ascii")
    response = _call_ollama_generate(
        model, _minute_prompt(minute), [encoded], num_predict=700, temperature=0.1
    )
    if response is None and not _ollama_list_models():
        raise LocalVisionUnavailable(
            "The local Ollama service stopped responding during video analysis; "
            "the archived MP4 is intact and this minute will be retried"
        )
    parsed = _extract_json(response or "")
    has_observations = isinstance(parsed, dict) and (
        isinstance(parsed.get("f"), list)
        or isinstance(parsed.get("observations"), list)
        or isinstance(parsed.get("factual_description"), list)
    )
    if not has_observations:
        retry = _call_ollama_generate(
            model, _minute_retry_prompt(minute), [encoded],
            num_predict=520, temperature=0.0,
        )
        if retry is None and not _ollama_list_models():
            raise LocalVisionUnavailable(
                "The local Ollama service stopped responding during video analysis; "
                "the archived MP4 is intact and this minute will be retried"
            )
        parsed = _extract_json(retry or "")
        has_observations = isinstance(parsed, dict) and (
            isinstance(parsed.get("f"), list)
            or isinstance(parsed.get("observations"), list)
            or isinstance(parsed.get("factual_description"), list)
        )
    if not has_observations:
        raise RuntimeError(f"local vision model returned invalid JSON for minute {minute + 1}")
    result = _normalize_minute(parsed, minute)
    result["contact_sheet"] = str(sheet)
    return result
