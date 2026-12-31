"""Link operations on in-memory pairs; persisting them is up to the caller."""

from __future__ import annotations

from ego_mcp.types import LinkType, Memory, MemoryLink

# A causal link reads the other way round from its far end.
_INVERSE = {
    LinkType.CAUSED_BY: LinkType.LEADS_TO,
    LinkType.LEADS_TO: LinkType.CAUSED_BY,
}


def _add_one_way(source: Memory, target_id: str, link_type: LinkType) -> bool:
    if any(
        link.target_id == target_id and link.link_type == link_type
        for link in source.linked_ids
    ):
        return False
    source.linked_ids.append(MemoryLink(target_id=target_id, link_type=link_type))
    return True


def link_pair(source: Memory, target: Memory, link_type: LinkType) -> bool:
    """Link two memories in both directions; return whether anything was added."""
    if source.id == target.id:
        return False
    forward = _add_one_way(source, target.id, link_type)
    backward = _add_one_way(target, source.id, _INVERSE.get(link_type, link_type))
    return forward or backward


def _bump_one_way(memory: Memory, other_id: str, delta: float) -> bool:
    for link in memory.linked_ids:
        if link.target_id == other_id:
            before = link.confidence
            link.confidence = min(1.0, max(0.0, before + delta))
            return link.confidence != before
    memory.linked_ids.append(
        MemoryLink(
            target_id=other_id,
            link_type=LinkType.RELATED,
            confidence=min(1.0, 0.5 + delta),
        )
    )
    return True


def bump_pair(source: Memory, target: Memory, delta: float) -> bool:
    """Raise the link confidence on both sides, creating a missing link."""
    if source.id == target.id:
        return False
    clamped = max(0.0, min(1.0, delta))
    forward = _bump_one_way(source, target.id, clamped)
    backward = _bump_one_way(target, source.id, clamped)
    return forward or backward
