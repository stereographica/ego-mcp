"""Memory scoring utilities."""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import datetime

from ego_mcp import timezone_utils
from ego_mcp.types import Memory

EMOTION_BOOST_MAP: dict[str, float] = {
    "excited": 0.4,
    "surprised": 0.35,
    "moved": 0.3,
    "frustrated": 0.28,
    "sad": 0.25,
    "anxious": 0.22,
    "happy": 0.2,
    "melancholy": 0.18,
    "nostalgic": 0.15,
    "curious": 0.1,
    "contentment": 0.08,
    "love": 0.35,
    "angry": 0.35,
    "afraid": 0.35,
    "touched": 0.3,
    "grateful": 0.25,
    "lonely": 0.25,
    "ashamed": 0.25,
    "vulnerable": 0.22,
    "hopeful": 0.2,
    "fulfilled": 0.2,
    "concerned": 0.18,
    "warm": 0.15,
    "contemplative": 0.1,
    "thoughtful": 0.1,
    "content": 0.08,
    "calm": 0.05,
    "peaceful": 0.05,
    "bored": 0.02,
    "neutral": 0.0,
}


def cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Cosine similarity; 0.0 for empty, zero or differently sized vectors."""
    if len(a) != len(b):
        return 0.0
    norm = math.hypot(*a) * math.hypot(*b)
    return math.sumprod(a, b) / norm if norm else 0.0


def calculate_time_decay(
    timestamp: str,
    now: datetime | None = None,
    half_life_days: float = 30.0,
    link_confidence_max: float = 0.0,
    access_count: int = 0,
) -> float:
    """Exponential time decay. Returns 0.0 (forgotten) to 1.0 (fresh)."""
    if now is None:
        now = timezone_utils.now()

    memory_time = timezone_utils.parse_iso(timestamp)
    if memory_time is None:
        return 1.0

    age_seconds = (now - memory_time).total_seconds()
    if age_seconds < 0:
        return 1.0

    age_days = age_seconds / 86400
    access_bonus = min(max(access_count, 0) * 5, 60)
    effective_half_life = (half_life_days + access_bonus) * (
        1.0 + max(0.0, min(1.0, link_confidence_max)) * 0.5
    )
    decay = math.pow(2, -age_days / max(effective_half_life, 1e-6))
    return max(0.0, min(1.0, decay))


def calculate_emotion_boost(emotion: str) -> float:
    """Emotion-based boost value."""
    return EMOTION_BOOST_MAP.get(emotion, 0.0)


def calculate_importance_boost(importance: int) -> float:
    """Importance-based boost. 1→0.0, 5→0.4."""
    clamped = max(1, min(5, importance))
    return (clamped - 1) / 10


def calculate_final_score(
    semantic_distance: float,
    time_decay: float,
    emotion_boost: float,
    importance_boost: float,
    semantic_weight: float = 1.0,
    decay_weight: float = 0.3,
    emotion_weight: float = 0.2,
    importance_weight: float = 0.2,
) -> float:
    """Combined score. Lower = more relevant."""
    decay_penalty = (1.0 - time_decay) * decay_weight
    total_boost = emotion_boost * emotion_weight + importance_boost * importance_weight
    final = semantic_distance * semantic_weight + decay_penalty - total_boost
    return max(0.0, final)


def count_emotions_weighted(memories: list[Memory]) -> dict[str, float]:
    """Count primary emotions (1.0) and secondary emotions (0.4)."""
    counts: dict[str, float] = {}
    for memory in memories:
        primary = memory.emotional_trace.primary.value
        counts[primary] = counts.get(primary, 0.0) + 1.0
        for secondary in memory.emotional_trace.secondary:
            counts[secondary.value] = counts.get(secondary.value, 0.0) + 0.4
    return counts
