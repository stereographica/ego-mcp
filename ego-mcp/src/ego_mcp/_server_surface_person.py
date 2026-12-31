"""Surface handlers for person-related recall features."""

from __future__ import annotations

from ego_mcp import timezone_utils
from ego_mcp._best_effort import best_effort
from ego_mcp.relationship import RelationshipStore
from ego_mcp.types import MemorySearchResult, RecalledPerson


def _collect_resonant_persons(
    base_results: list[MemorySearchResult],
    relationship_store: RelationshipStore,
    max_persons: int = 3,
) -> list[RecalledPerson]:
    """Collect persons that resonate with recalled memories.

    Scans ``involved_person_ids`` on all base results, ranks by frequency
    (desc) then most-recent timestamp (desc), and returns the top *max_persons*
    as ``RecalledPerson`` instances with ``surface_type="resonant"``.
    """
    # person_id -> (count, most_recent_ts, representative_memory_id)
    counter: dict[str, tuple[int, float, str]] = {}
    for result in base_results:
        for pid in result.memory.involved_person_ids:
            # Canonicalize to prevent alias fragmentation
            resolved = relationship_store.resolve_person(pid)
            pid = resolved if resolved is not None else pid
            prev = counter.get(pid)
            ts = timezone_utils.sort_key(result.memory.timestamp)
            if prev is None:
                counter[pid] = (1, ts, result.memory.id)
            else:
                count, prev_ts, prev_mid = prev
                new_ts = ts if ts > prev_ts else prev_ts
                new_mid = result.memory.id if ts > prev_ts else prev_mid
                counter[pid] = (count + 1, new_ts, new_mid)

    if not counter:
        return []

    # frequency desc, most_recent desc
    ranked = sorted(
        counter.items(),
        key=lambda kv: (kv[1][0], kv[1][1]),
        reverse=True,
    )

    persons: list[RecalledPerson] = []
    for pid, (_count, _ts, mid) in ranked:
        if len(persons) >= max_persons:
            break
        rel = relationship_store.get(pid)
        name = rel.name if rel.name else pid
        persons.append(
            RecalledPerson(
                person_id=pid,
                name=name,
                surface_type="resonant",
                trigger_memory_id=mid,
            )
        )
    return persons


def _get_active_person_ids(
    relationship_store: RelationshipStore,
    max_persons: int = 2,
) -> list[str]:
    """Return person_ids of most recently interacted persons, sorted descending."""
    active = [
        (person_id, raw["last_interaction"])
        for person_id, raw in relationship_store._data.items()
        if isinstance(raw, dict) and raw.get("last_interaction")
    ]
    active.sort(key=lambda item: timezone_utils.sort_key(item[1]), reverse=True)
    return [person_id for person_id, _ in active[:max_persons]]


def _format_active_persons(
    relationship_store: RelationshipStore,
    max_persons: int = 2,
) -> str:
    """Name the people currently in mind, or return ``""`` if there are none."""
    names = [
        str(relationship_store._data[person_id].get("name") or person_id)
        for person_id in _get_active_person_ids(relationship_store, max_persons)
    ]
    if not names:
        return ""
    listed = " and ".join(filter(None, (", ".join(names[:-1]), names[-1])))
    return f"\n{listed} surfaced on their own."


def _active_persons_section(
    relationship_store: RelationshipStore,
) -> tuple[str, list[str]]:
    """The people currently in mind: the line that names them, and their ids."""
    with best_effort("the active persons"):
        return (
            _format_active_persons(relationship_store),
            _get_active_person_ids(relationship_store),
        )
    return "", []
