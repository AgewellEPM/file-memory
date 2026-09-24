#!/usr/bin/env python3
from __future__ import annotations

"""Scrub local-model output before it becomes durable video evidence.

Split from the former ``file_memory_video`` monolith without behavior change.
Every function here is a pure text transform applied to model prose and
recorder metadata before any transcript, database row, or graph edge is
written: likely credentials become ``[REDACTED SECRET]``, unsupported actor
attribution ("the user did X") is neutralized, app-name OCR slips collapse to
canonical labels, and confidences / string lists are coerced into bounded
shapes.  No I/O, no database, no model calls.
"""

import json
import re

from file_memory_video_schema import MAX_MODEL_STRING, _UNCONFIRMED_ACTOR_REASON


_EXPLICIT_SECRET = re.compile(
    r"(?i)\b(access\s*code|pass(?:word|code)?|api[ _-]?key|auth(?:entication|orization)?[ _-]?(?:code|token)?|"
    r"bearer|secret|private[ _-]?key|recovery[ _-]?(?:key|phrase)|session[ _-]?token)"
    r"(\s*(?:is|:|=)\s*)([^\s,;\]\[\)\(\}\{]{4,})"
)
_TOKEN_SECRET = re.compile(
    r"(?i)\b(?:sk|pk|ghp|github_pat|xox[baprs]|AKIA)[_-][A-Za-z0-9_\-]{12,}\b"
)
_JWT_SECRET = re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")
_RECOVERY_PHRASE_SECRET = re.compile(
    r"(?i)\b(recovery[ _-]?(?:phrase|seed)|seed[ _-]?phrase|mnemonic)"
    r"(\s*(?:is|:|=)\s*)"
    r"([a-z]+(?:\s+[a-z]+){7,23})"
)
_PRIVATE_KEY_BLOCK = re.compile(
    r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----.*?"
    r"-----END (?:RSA |EC |OPENSSH )?PRIVATE KEY-----",
    re.IGNORECASE | re.DOTALL,
)
_CREDENTIAL_CONTEXT = re.compile(
    r"(?i)\b(?:access\s*code|pass(?:word|code)?|pin|api[ _-]?key|auth(?:entication|orization)?"
    r"[ _-]?(?:code|token)?|bearer|credential|secret|private[ _-]?key|recovery[ _-]?"
    r"(?:key|phrase)|session[ _-]?token)\b"
)
_CONTEXTUAL_CODE = re.compile(
    r"(?:"
    r"[0-9]{4,16}|"                       # PINs and numeric access codes
    r"[A-Fa-f0-9]{4,64}|"                 # short hexadecimal access codes
    r"[A-Z]{4,12}|"                       # compact letter-only access codes
    r"(?=[A-Za-z0-9_.\-]{6,128}\Z)(?=.*[A-Za-z])(?=.*[0-9])[A-Za-z0-9_.\-]+"
    r")"
)
_NON_SECRET_PREDICATES = {
    "available", "blank", "blurred", "displayed", "hidden", "invalid", "masked",
    "missing", "needed", "obscured", "optional", "present", "required", "shown",
    "unknown", "visible",
}


def _looks_like_contextual_secret(value: object) -> bool:
    """Recognize a standalone value only when nearby evidence calls it a credential."""
    if not isinstance(value, str):
        return False
    candidate = value.strip().strip("'\"`()[]{}<>,;:")
    if not candidate or candidate == "[REDACTED SECRET]":
        return False
    return bool(_CONTEXTUAL_CODE.fullmatch(candidate))


def _dict_credential_context(value: dict) -> bool:
    """Check prose fields, not the raw visible-text candidates themselves."""
    context_fields = (
        "factual_description", "description", "detail", "minute_summary",
        "summary", "detailed_description", "visible_change", "action",
        "intent", "outcome", "evidence", "uncertainties",
    )
    pieces = []
    for key in context_fields:
        item = value.get(key)
        if isinstance(item, str):
            pieces.append(item)
        elif isinstance(item, list):
            pieces.extend(str(part) for part in item if isinstance(part, str))
    return bool(_CREDENTIAL_CONTEXT.search(" ".join(pieces)))


def _redact_explicit_secret(match: re.Match) -> str:
    candidate = match.group(3)
    # Avoid changing ordinary statements such as "the access code is visible".
    # Concrete values after the same label remain redacted.
    if candidate.casefold() in _NON_SECRET_PREDICATES:
        return match.group(0)
    return f"{match.group(1)}{match.group(2)}[REDACTED SECRET]"


def redact_secrets(value: object) -> object:
    """Recursively redact likely credentials while retaining useful context."""
    if isinstance(value, dict):
        cleaned = {str(key): redact_secrets(item) for key, item in value.items()}
        # Vision models sometimes correctly omit a credential from their prose
        # but copy a short value into a parallel visible_text array.  A generic
        # four-character scrub would destroy useful filenames and app labels,
        # so apply it only when the observation itself says a credential is on
        # screen.  App names remain available in the separate `apps` field.
        if _dict_credential_context(cleaned):
            visible = cleaned.get("visible_text")
            if isinstance(visible, list):
                cleaned["visible_text"] = [
                    "[REDACTED SECRET]" if _looks_like_contextual_secret(item) else item
                    for item in visible
                ]
            elif _looks_like_contextual_secret(visible):
                cleaned["visible_text"] = "[REDACTED SECRET]"
        return cleaned
    if isinstance(value, list):
        return [redact_secrets(item) for item in value]
    if not isinstance(value, str):
        return value
    text = _PRIVATE_KEY_BLOCK.sub("[REDACTED SECRET]", value)
    text = _RECOVERY_PHRASE_SECRET.sub(
        lambda match: f"{match.group(1)}{match.group(2)}[REDACTED SECRET]", text
    )
    text = _EXPLICIT_SECRET.sub(_redact_explicit_secret, text)
    text = _TOKEN_SECRET.sub("[REDACTED SECRET]", text)
    return _JWT_SECRET.sub("[REDACTED SECRET]", text)


def _confidence(raw: object, default: float = 0.5) -> float:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = default
    if value > 1.0 and value <= 5.0:
        value = value / 5.0
    return round(max(0.0, min(1.0, value)), 3)


def _clean_text(raw: object, limit: int = MAX_MODEL_STRING) -> str:
    if raw is None:
        return ""
    if isinstance(raw, (dict, list)):
        text = json.dumps(raw, ensure_ascii=False, sort_keys=True)
    else:
        text = str(raw)
    text = " ".join(text.strip().split())
    return str(redact_secrets(text))[:limit]


def _string_list(raw: object, limit: int = 24) -> list[str]:
    if isinstance(raw, str):
        values = [raw]
    elif isinstance(raw, list):
        values = raw
    else:
        values = []
    cleaned = []
    for value in values:
        item = _clean_text(value, 240)
        if item and item not in cleaned:
            cleaned.append(item)
    return cleaned[:limit]


def _normalize_app_label(value: object) -> str:
    """Collapse recorder/model aliases without guessing an unknown app."""
    label = _clean_text(value, 160)
    key = label.casefold()
    aliases = {
        "terminal": "Terminal",
        "terminal.app": "Terminal",
        "google chrome": "Google Chrome",
        "chrome": "Google Chrome",
        "finder": "Finder",
        "windows explorer": "Windows Explorer",
        "explorer": "Windows Explorer",
        "ms-dos prompt": "MS-DOS Prompt",
        "chatgpt": "ChatGPT",
        "list": "List",
        "list app": "List",
        "list.app": "List",
        # Qwen3-VL has occasionally read List's compact titlebar wordmark as
        # “Lisket”. Keep that OCR slip from becoming a distinct application.
        "lisket": "List",
    }
    return aliases.get(key, label)


def _normalize_app_list(value: object, limit: int = 24) -> list[str]:
    normalized = []
    for raw in _string_list(value, limit):
        label = _normalize_app_label(raw)
        if label and label not in normalized:
            normalized.append(label)
    return normalized[:limit]


def _normalize_app_mentions(value: object, limit: int = 160) -> str:
    """Repair only high-confidence app-name OCR aliases in display text."""
    text = _clean_text(value, limit)
    text = re.sub(r"(?i)\blisket\b", "List", text)
    text = re.sub(r"(?i)\blist[.]app\b", "List", text)
    return text


_USER_ACTIVITY_CLAIM = re.compile(
    r"(?i)\b(?P<negative>no\s+)?user\s+(?P<noun>"
    r"interactions?|actions?|activity|inputs?|typing|navigation|commands?|"
    r"acknowledgements?|behaviou?rs?|choices?|selections?|gestures?|keystrokes?|"
    r"operations?)\b"
)
_USER_POSSESSIVE_CLAIM = re.compile(r"(?i)\b(?:the\s+)?user['’]s\b")
_THE_USER_CLAIM = re.compile(
    r"(?i)\b(?:the\s+)?user\b(?!\s+(?:interface|accounts?|names?|directories|"
    r"guides?|manuals?|settings?|preferences?|profiles?|data|experience|"
    r"notifications?|folders?|libraries|agents?)\b)"
)
_NORMALIZED_ACTOR_INFERENCE = re.compile(
    r"(?i)\b(?:an\s+)?unconfirmed actor\b|\bunattributed\s+(?:interaction|action|"
    r"activity|input|typing|navigation|command|acknowledgement|behaviou?r|choice|"
    r"selection|gesture|keystroke|operation)s?\b"
)


def _description_requires_inference(value: object) -> bool:
    text = _clean_text(value, 1200)
    return bool(
        _THE_USER_CLAIM.search(text) or _NORMALIZED_ACTOR_INFERENCE.search(text)
    )


def _neutralize_actor_claim(value: object, limit: int = MAX_MODEL_STRING) -> str:
    """Normalize model prose and prevent unsupported attribution to Luke."""
    text = _normalize_app_mentions(value, limit)

    def activity_replacement(match: re.Match) -> str:
        noun = match.group("noun")
        replacement = (
            f"no attributable {noun}"
            if match.group("negative")
            else f"unattributed {noun}"
        )
        return replacement[0].upper() + replacement[1:] \
            if match.group(0)[0].isupper() else replacement

    text = _USER_ACTIVITY_CLAIM.sub(activity_replacement, text)

    def possessive_replacement(match: re.Match) -> str:
        replacement = "an unconfirmed actor's"
        return replacement[0].upper() + replacement[1:] \
            if match.group(0)[0].isupper() else replacement

    text = _USER_POSSESSIVE_CLAIM.sub(possessive_replacement, text)

    def replacement(match: re.Match) -> str:
        return "An unconfirmed actor" if match.group(0)[0].isupper() else "an unconfirmed actor"

    return _THE_USER_CLAIM.sub(replacement, text)


def _neutralize_string_list(value: object, limit: int = 24) -> list[str]:
    normalized = []
    for raw in _string_list(value, limit):
        item = _neutralize_actor_claim(raw, 500)
        if item and item not in normalized:
            normalized.append(item)
    return normalized[:limit]


def _normalize_durable_app_evidence(payload: object) -> object:
    """Normalize aliases and remove unsupported actor attribution from sidecars."""
    if not isinstance(payload, dict):
        return payload
    unsupported_actor_claim = bool(
        _THE_USER_CLAIM.search(json.dumps(payload, ensure_ascii=False))
    )
    for minute in payload.get("visual_minutes") or []:
        if not isinstance(minute, dict):
            continue
        minute["minute_summary"] = _neutralize_actor_claim(
            minute.get("minute_summary"), 1200
        )
        if minute.get("possible_intent") is not None:
            minute["possible_intent"] = _neutralize_actor_claim(
                minute.get("possible_intent"), 500
            ) or None
        minute["uncertainties"] = _neutralize_string_list(
            minute.get("uncertainties"), 12
        )
        for observation in minute.get("observations") or []:
            if isinstance(observation, dict):
                observation["apps"] = _normalize_app_list(observation.get("apps"), 8)
                raw_description = observation.get("factual_description")
                observation["inferred"] = bool(observation.get("inferred", False)) \
                    or _description_requires_inference(raw_description)
                observation["factual_description"] = _neutralize_actor_claim(
                    raw_description, 800
                )
                if observation.get("evidence") is not None:
                    observation["evidence"] = _neutralize_actor_claim(
                        observation.get("evidence"), 600
                    )
        for transition in minute.get("transitions") or []:
            if not isinstance(transition, dict):
                continue
            for field, limit in (
                ("visible_change", 600), ("inferred_action", 500), ("evidence", 600)
            ):
                if transition.get(field) is not None:
                    transition[field] = _neutralize_actor_claim(
                        transition.get(field), limit
                    ) or None
    for event in payload.get("activity_evidence") or []:
        if isinstance(event, dict):
            event["apps"] = _normalize_app_list(event.get("apps"), 8)
            event["factual_description"] = _neutralize_actor_claim(
                event.get("factual_description"), 1200
            )
    analysis = payload.get("analysis")
    if isinstance(analysis, dict):
        analysis["apps"] = _normalize_app_list(analysis.get("apps"), 24)
        analysis["title"] = _normalize_app_mentions(
            _neutralize_actor_claim(analysis.get("title"), 160)
        )
        for field, limit in (("summary", 1600), ("detailed_description", 8000)):
            analysis[field] = _neutralize_actor_claim(analysis.get(field), limit)
        goal = analysis.get("overall_goal")
        if isinstance(goal, dict):
            goal["value"] = _neutralize_actor_claim(goal.get("value"), 800) or None
        for action in analysis.get("action_chain") or []:
            if not isinstance(action, dict):
                continue
            for field, limit in (("action", 900), ("intent", 600), ("outcome", 600)):
                if action.get(field) is not None:
                    action[field] = _neutralize_actor_claim(action.get(field), limit) or None
        for pattern in analysis.get("recurring_patterns") or []:
            if not isinstance(pattern, dict):
                continue
            pattern["label"] = _neutralize_actor_claim(pattern.get("label"), 180)
            pattern["description"] = _neutralize_actor_claim(
                pattern.get("description"), 800
            )
        analysis["open_loops"] = _neutralize_string_list(analysis.get("open_loops"), 24)
        analysis["uncertainties"] = _neutralize_string_list(
            analysis.get("uncertainties"), 24
        )
        if unsupported_actor_claim \
                and _UNCONFIRMED_ACTOR_REASON not in analysis["uncertainties"]:
            analysis["uncertainties"].append(_UNCONFIRMED_ACTOR_REASON)
        analysis["actor_attribution"] = {
            "value": "unknown",
            "user_action_supported": False,
            "reason": _UNCONFIRMED_ACTOR_REASON,
        }
    return payload
