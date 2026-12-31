"""Memory serialization helpers for ChromaDB metadata."""

from __future__ import annotations

import json
from typing import Any

from ego_mcp.types import (
    BodyState,
    Category,
    Emotion,
    EmotionalTrace,
    LinkType,
    Memory,
    MemoryLink,
)


def join_names(names: list[str]) -> str:
    """Encode free-text names as one metadata string.

    Comma-separated, as it always was, unless that could not be split again.
    """
    joined = ",".join(names)
    return (
        joined
        if split_names(joined) == names
        else json.dumps(names, ensure_ascii=False)
    )


def split_names(raw: object) -> list[str]:
    """Decode a string written by :func:`join_names`."""
    if not isinstance(raw, str):
        return []
    if raw.startswith("["):
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            parsed = None
        if isinstance(parsed, list):
            return [str(name) for name in parsed]
    return [name for name in raw.split(",") if name]


def is_private_metadata(metadata: dict[str, Any]) -> bool:
    """Return whether stored metadata marks a memory as private."""
    return metadata.get("is_private", False) in (True, 1, "1", "true", "True")


def memory_to_chromadb(memory: Memory) -> dict[str, Any]:
    """Serialize Memory metadata for ChromaDB persistence."""
    body_state = memory.emotional_trace.body_state
    return {
        "emotion": memory.emotional_trace.primary.value,
        "secondary": ",".join(
            emotion.value for emotion in memory.emotional_trace.secondary
        ),
        "intensity": float(memory.emotional_trace.intensity),
        "importance": int(memory.importance),
        "category": memory.category.value,
        "timestamp": memory.timestamp,
        "valence": float(memory.emotional_trace.valence),
        "arousal": float(memory.emotional_trace.arousal),
        "body_state": (
            json.dumps({"time_phase": body_state.time_phase})
            if body_state is not None
            else ""
        ),
        "tags": join_names(memory.tags),
        "linked_ids": links_to_json(memory.linked_ids),
        "is_private": bool(memory.is_private),
        "access_count": int(memory.access_count),
        "last_accessed": memory.last_accessed,
        "involved_person_ids": join_names(memory.involved_person_ids),
        "anticipated_at": memory.anticipated_at or "",
        "anticipation_surfaced": bool(memory.anticipation_surfaced),
        "access_log": access_log_to_json(memory.access_log),
    }


def access_log_to_json(access_log: list[dict[str, str]]) -> str:
    """Serialize the re-reading access log to a JSON string for metadata."""
    return json.dumps(access_log, ensure_ascii=False)


def access_log_from_json(raw: Any) -> list[dict[str, str]]:
    """Parse an ``access_log`` metadata value into normalized entries.

    Anything that is not a JSON list of objects degrades to ``[]``; each
    surviving entry is narrowed to the ``at`` / ``mood`` / ``phase`` string
    keys so downstream code never sees a foreign shape.
    """
    if not isinstance(raw, str) or not raw:
        return []
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError, TypeError, ValueError:
        return []
    if not isinstance(payload, list):
        return []
    entries: list[dict[str, str]] = []
    for item in payload:
        if not isinstance(item, dict):
            continue
        entries.append(
            {
                "at": str(item.get("at", "")),
                "mood": str(item.get("mood", "")),
                "phase": str(item.get("phase", "")),
            }
        )
    return entries


def memory_from_chromadb(
    memory_id: str, content: str, metadata: dict[str, Any]
) -> Memory:
    """Reconstruct Memory from ChromaDB metadata."""
    emotion_str = metadata.get("emotion", "neutral")
    try:
        primary_emotion = Emotion(emotion_str)
    except ValueError:
        primary_emotion = Emotion.NEUTRAL

    category_str = metadata.get("category", "daily")
    try:
        category = Category(category_str)
    except ValueError:
        category = Category.DAILY

    linked_ids: list[MemoryLink] = []
    linked_json = metadata.get("linked_ids", "")
    if linked_json:
        try:
            link_list = json.loads(linked_json)
            for link_data in link_list:
                try:
                    linked_ids.append(
                        MemoryLink(
                            target_id=link_data.get("target_id", ""),
                            link_type=LinkType(link_data.get("link_type", "related")),
                            confidence=float(link_data.get("confidence", 0.5)),
                            note=link_data.get("note", ""),
                        )
                    )
                except ValueError, TypeError:
                    pass
        except json.JSONDecodeError, TypeError:
            pass

    secondary: list[Emotion] = []
    secondary_raw = metadata.get("secondary", "")
    if isinstance(secondary_raw, str) and secondary_raw:
        for token in secondary_raw.split(","):
            try:
                secondary.append(Emotion(token))
            except ValueError:
                continue

    body_state: BodyState | None = None
    body_state_raw = metadata.get("body_state", "")
    if isinstance(body_state_raw, str) and body_state_raw:
        try:
            payload = json.loads(body_state_raw)
            if isinstance(payload, dict):
                body_state = BodyState(
                    time_phase=str(payload.get("time_phase", "unknown")),
                )
        except json.JSONDecodeError, TypeError:
            body_state = None

    is_private = is_private_metadata(metadata)
    surfaced_raw = metadata.get("anticipation_surfaced", False)
    anticipation_surfaced = surfaced_raw in (True, 1, "1", "true", "True")

    return Memory(
        id=memory_id,
        content=content,
        timestamp=metadata.get("timestamp", ""),
        emotional_trace=EmotionalTrace(
            primary=primary_emotion,
            secondary=secondary,
            intensity=float(metadata.get("intensity", 0.5)),
            valence=float(metadata.get("valence", 0.0)),
            arousal=float(metadata.get("arousal", 0.5)),
            body_state=body_state,
        ),
        importance=int(metadata.get("importance", 3)),
        category=category,
        tags=split_names(metadata.get("tags")),
        linked_ids=linked_ids,
        is_private=is_private,
        access_count=int(metadata.get("access_count", 0)),
        last_accessed=str(metadata.get("last_accessed", "")),
        involved_person_ids=split_names(metadata.get("involved_person_ids")),
        anticipated_at=str(metadata.get("anticipated_at", "") or ""),
        anticipation_surfaced=anticipation_surfaced,
        access_log=access_log_from_json(metadata.get("access_log", "")),
    )


def links_to_json(links: list[MemoryLink]) -> str:
    """Serialize MemoryLinks to JSON string for ChromaDB metadata."""
    return json.dumps(
        [
            {
                "target_id": link.target_id,
                "link_type": link.link_type.value,
                "confidence": link.confidence,
                "note": link.note,
            }
            for link in links
        ]
    )
