#!/usr/bin/env python3
from __future__ import annotations

"""Pure scoring / relation math for the memory graph (no DB, no I/O).

Extracted from file_memory_storage.py to keep each module under the size cap.
Leaf module: imports only stdlib; file_memory_storage re-exports these names."""

import math
from datetime import datetime
from typing import Optional


DECAY_HALF_LIFE_DAYS = 14.0


DEFAULT_TEMPERATURE = 3.0


MAX_TEMPERATURE = 5.0


MIN_TEMPERATURE = 1.0


DECAYED_MIN_TEMPERATURE = 0.6


NODE_RELATION_WEIGHTS = {
    "supports": 1.25,
    "refines": 1.45,
    "depends_on": 1.05,
    "supersedes": 1.75,
    "about": 0.35,
    "related_to": 0.9,
    "relates_to": 0.7,
    "evidence_for": 1.1,
    "contradicts": -2.75,
    "belongs_to": 1.2,
    # A day is a useful facet but a terrible relevance bridge: otherwise one
    # matching file makes every unrelated file captured that day a search
    # result. Date recall is handled by explicit filters instead.
    "captured_on": 0.0,
    "has_topic": 1.0,
    "involves": 1.15,
    "discussed_in": 1.1,
    "opened_with": 0.75,
    "created_during": 1.0,
    "modified_during": 1.0,
    "derived_from": 1.25,
}


VALID_RELATIONS = set(NODE_RELATION_WEIGHTS.keys())


def _parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _coalesce_temp(value: Optional[float]) -> float:
    if value is None:
        return DEFAULT_TEMPERATURE
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return DEFAULT_TEMPERATURE
    return max(MIN_TEMPERATURE, min(MAX_TEMPERATURE, parsed))


def _normalize_relation(raw: str) -> str:
    return raw.strip().lower().replace("-", "_")


def _relation_weight(raw: str) -> float:
    return NODE_RELATION_WEIGHTS.get(_normalize_relation(raw), 0.35)


def _decayed_temperature(last_touched: Optional[str], temperature: Optional[float]) -> float:
    base = _coalesce_temp(temperature)
    last = _parse_iso(last_touched)
    if last is None:
        return base

    age_days = (datetime.now() - last).total_seconds() / 86400.0
    if age_days <= 0:
        return base

    half_life_factor = math.exp(-age_days / DECAY_HALF_LIFE_DAYS * math.log(2.0))
    return max(DECAYED_MIN_TEMPERATURE, round(base * half_life_factor, 4))


def _recency_bonus(saved_at: Optional[str]) -> float:
    parsed = _parse_iso(saved_at)
    if parsed is None:
        return 0.0
    age_days = (datetime.now() - parsed).total_seconds() / 86400.0
    if age_days <= 0:
        return 1.0
    return max(0.0, 1.0 - age_days / 180.0)


def _text_score(text: str, terms: list[str], weight: float = 1.0) -> float:
    if not text or not terms:
        return 0.0
    lowered = text.lower()
    score = 0.0
    for token in terms:
        if token and token in lowered:
            score += weight
    return score


def _clamp_confidence(raw: Optional[float]) -> float:
    if raw is None:
        return 3.0
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return 3.0
    return max(1.0, min(5.0, value))
