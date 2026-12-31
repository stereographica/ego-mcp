"""Memory consolidation engine."""

from __future__ import annotations

import logging
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from itertools import combinations, islice, pairwise
from typing import TYPE_CHECKING

from ego_mcp import timezone_utils
from ego_mcp._log_privacy import mark_memory_text
from ego_mcp._memory_links import bump_pair, link_pair
from ego_mcp._memory_serialization import links_to_json
from ego_mcp.preciousness import is_protected
from ego_mcp.types import LinkType, Memory

if TYPE_CHECKING:
    from ego_mcp.memory import MemoryStore

logger = logging.getLogger(__name__)
_MAX_CLUSTER_NODES = 64
_MERGE_NEIGHBORS = 2
_MAX_CLUSTER_ITERATIONS = 10_000


@dataclass(frozen=True)
class MergeCandidate:
    """A pair of memories that are near-duplicates."""

    memory_a_id: str
    memory_b_id: str
    distance: float
    snippet_a: str
    snippet_b: str


@dataclass(frozen=True)
class ConsolidationStats:
    """Summary of consolidation run."""

    replay_events: int
    coactivation_updates: int
    link_updates: int
    refreshed_memories: int
    pruned_links: int = 0
    emotion_links: int = 0
    theme_links: int = 0
    cross_category_links: int = 0
    detected_clusters: tuple[tuple[str, ...], ...] = ()
    merge_candidates: tuple[MergeCandidate, ...] = ()


def _detect_link_clusters(
    memories: Sequence["Memory"],
    min_cluster_size: int = 3,
    existing_clusters: set[frozenset[str]] | None = None,
    max_candidate_nodes: int = _MAX_CLUSTER_NODES,
    max_iterations: int = _MAX_CLUSTER_ITERATIONS,
) -> list[list[str]]:
    """Detect maximal fully connected memory clusters."""
    adjacency: dict[str, set[str]] = {memory.id: set() for memory in memories}
    for memory in memories:
        for link in memory.linked_ids:
            # Links are meant to be mutual; count a one-sided one as such.
            if link.target_id in adjacency and link.target_id != memory.id:
                adjacency[memory.id].add(link.target_id)
                adjacency[link.target_id].add(memory.id)
    candidate_ids = [
        memory_id
        for memory_id, neighbors in adjacency.items()
        if len(neighbors) >= max(0, min_cluster_size - 1)
    ]
    if len(candidate_ids) > max_candidate_nodes:
        candidate_ids = sorted(
            candidate_ids,
            key=lambda memory_id: (-len(adjacency[memory_id]), memory_id),
        )[:max_candidate_nodes]
        logger.warning(
            "Cluster detection limited to %s dense nodes out of %s candidates",
            max_candidate_nodes,
            len(adjacency),
        )
    candidate_set = set(candidate_ids)
    adjacency = {
        memory_id: adjacency[memory_id] & candidate_set for memory_id in candidate_ids
    }
    maximal: set[frozenset[str]] = set()
    iterations = 0
    exhausted = False

    def bron_kerbosch(r: set[str], p: set[str], x: set[str]) -> None:
        nonlocal iterations, exhausted
        if exhausted:
            return
        iterations += 1
        if iterations > max_iterations:
            exhausted = True
            return
        if not p and not x:
            if len(r) >= min_cluster_size:
                maximal.add(frozenset(r))
            return

        # Pivoting skips branches that can only repeat a clique already found;
        # without it a single group of n linked memories costs 2^n steps.
        pivot = max(p | x, key=lambda node: len(adjacency[node] & p))
        for vertex in list(p - adjacency[pivot]):
            neighbors = adjacency[vertex]
            bron_kerbosch(r | {vertex}, p & neighbors, x & neighbors)
            p.remove(vertex)
            x.add(vertex)

    bron_kerbosch(set(), set(adjacency), set())
    if exhausted:
        logger.warning(
            "Cluster detection stopped after reaching iteration limit (%s)",
            max_iterations,
        )
    excluded = existing_clusters or set()
    clusters = [
        sorted(cluster) for cluster in maximal if frozenset(cluster) not in excluded
    ]
    clusters.sort()
    return clusters


class _Linker:
    """Links memories in place and remembers which ones have to be written."""

    def __init__(self) -> None:
        self.changed: dict[str, Memory] = {}

    def link(self, left: Memory, right: Memory, link_type: LinkType) -> bool:
        return self._note(left, right, link_pair(left, right, link_type))

    def bump(self, left: Memory, right: Memory) -> bool:
        return self._note(left, right, bump_pair(left, right, delta=0.1))

    def _note(self, left: Memory, right: Memory, changed: bool) -> bool:
        if changed:
            self.changed.update({left.id: left, right.id: right})
        return changed


def _feel_alike(left: Memory, right: Memory) -> bool:
    ours, theirs = left.emotional_trace, right.emotional_trace
    return (
        ours.primary == theirs.primary and abs(ours.intensity - theirs.intensity) < 0.2
    )


def _share_theme(left: Memory, right: Memory) -> bool:
    return len(set(left.tags) & set(right.tags)) >= 2


def _merge_candidates(
    recent: Sequence[Memory],
    all_memories: Sequence[Memory],
    neighbors: Mapping[str, Mapping[str, float]],
    now: datetime,
    threshold: float,
) -> Iterator[MergeCandidate]:
    """Yield each near-duplicate pair of unprotected memories once."""
    memory_by_id = {memory.id: memory for memory in all_memories}
    seen: set[frozenset[str]] = set()
    for memory in recent:
        if is_protected(memory, now):
            continue
        nearest = list(neighbors.get(memory.id, {}).items())[:_MERGE_NEIGHBORS]
        for other_id, distance in nearest:
            other = memory_by_id.get(other_id)
            pair = frozenset({memory.id, other_id})
            if other is None or distance >= threshold or pair in seen:
                continue
            if is_protected(other, now):
                continue
            seen.add(pair)
            yield MergeCandidate(
                memory_a_id=memory.id,
                memory_b_id=other_id,
                distance=distance,
                snippet_a=mark_memory_text(memory, memory.content[:100]),
                snippet_b=mark_memory_text(other, other.content[:100]),
            )


class ConsolidationEngine:
    """Replay recent memories and create links between co-occurring ones."""

    @staticmethod
    def _collect_replay_targets(
        memories: Sequence["Memory"], cutoff: datetime
    ) -> list["Memory"]:
        selected: list["Memory"] = []
        for memory in memories:
            if ConsolidationEngine._is_after(memory.timestamp, cutoff):
                selected.append(memory)
        return selected

    @staticmethod
    async def _prune_low_confidence_links(
        store: "MemoryStore",
        memories: Sequence["Memory"],
        threshold: float = 0.1,
    ) -> int:
        collection = store._ensure_connected()
        memory_map = {memory.id: memory for memory in memories}
        pair_keys: set[tuple[str, str]] = set()
        for memory in memories:
            for link in memory.linked_ids:
                if link.confidence < threshold:
                    if memory.id <= link.target_id:
                        pair_keys.add((memory.id, link.target_id))
                    else:
                        pair_keys.add((link.target_id, memory.id))

        pruned_links = 0
        for left_id, right_id in pair_keys:
            left = memory_map.get(left_id) or await store.get_by_id(left_id)
            right = memory_map.get(right_id) or await store.get_by_id(right_id)
            if left is None or right is None:
                continue

            left_before = len(left.linked_ids)
            right_before = len(right.linked_ids)
            left.linked_ids = [
                link for link in left.linked_ids if link.target_id != right_id
            ]
            right.linked_ids = [
                link for link in right.linked_ids if link.target_id != left_id
            ]
            removed = (left_before - len(left.linked_ids)) + (
                right_before - len(right.linked_ids)
            )
            if removed == 0:
                continue

            pruned_links += removed
            collection.update(
                ids=[left.id, right.id],
                metadatas=[
                    {"linked_ids": links_to_json(left.linked_ids)},
                    {"linked_ids": links_to_json(right.linked_ids)},
                ],
            )
            memory_map[left.id] = left
            memory_map[right.id] = right

        return pruned_links

    async def run(
        self,
        store: "MemoryStore",
        window: int | None = None,
        window_hours: int = 24,
        max_replay_events: int = 100,
        merge_threshold: float = 0.10,
        max_merge_candidates: int = 5,
        existing_clusters: set[frozenset[str]] | None = None,
    ) -> ConsolidationStats:
        """Run consolidation over recent memories.

        Replays temporally adjacent memories and expands links using
        emotional, thematic, and cross-category similarity.
        """
        now = timezone_utils.now()
        hours = window if window is not None else window_hours
        cutoff = now - timedelta(hours=max(1, hours))
        all_memories = await store.list_recent(
            n=max(store.collection_count(), max_replay_events * 2)
        )
        pruned_links = await self._prune_low_confidence_links(store, all_memories)
        recent = self._collect_replay_targets(all_memories, cutoff)
        if not recent:
            return ConsolidationStats(
                replay_events=0,
                coactivation_updates=0,
                link_updates=0,
                refreshed_memories=0,
                pruned_links=pruned_links,
            )

        # Links are changed on the loaded memories and written once at the end.
        linker = _Linker()
        replayed = list(pairwise(recent))[:max_replay_events]
        replay_links = coactivations = 0
        for left, right in replayed:
            replay_links += linker.link(left, right, LinkType.RELATED)
            coactivations += linker.bump(left, right)

        emotion_links = theme_links = 0
        for left, right in combinations(recent, 2):
            if _feel_alike(left, right):
                emotion_links += linker.link(left, right, LinkType.SIMILAR)
            if _share_theme(left, right):
                theme_links += linker.link(left, right, LinkType.RELATED)

        neighbors = store.neighbor_distances(
            [memory.id for memory in recent], k=max(_MERGE_NEIGHBORS, len(recent))
        )
        cross_category_links = 0
        for left, right in combinations(recent, 2):
            distance = neighbors.get(left.id, {}).get(right.id)
            if left.category == right.category or distance is None or distance >= 0.25:
                continue
            cross_category_links += linker.link(left, right, LinkType.RELATED)

        merge_candidates = tuple(
            islice(
                _merge_candidates(
                    recent, all_memories, neighbors, now, merge_threshold
                ),
                max_merge_candidates,
            )
        )
        store.save_links(list(linker.changed.values()))

        refreshed = {memory.id for pair in replayed for memory in pair}
        return ConsolidationStats(
            replay_events=len(replayed),
            coactivation_updates=coactivations,
            link_updates=(
                replay_links + emotion_links + theme_links + cross_category_links
            ),
            refreshed_memories=1 if len(recent) == 1 else len(refreshed),
            pruned_links=pruned_links,
            emotion_links=emotion_links,
            theme_links=theme_links,
            cross_category_links=cross_category_links,
            detected_clusters=tuple(
                tuple(cluster)
                for cluster in _detect_link_clusters(
                    all_memories, existing_clusters=existing_clusters
                )
            ),
            merge_candidates=merge_candidates,
        )

    @staticmethod
    def _is_after(timestamp: str, cutoff: datetime) -> bool:
        ts = timezone_utils.parse_iso(timestamp)
        return ts is not None and ts >= cutoff
