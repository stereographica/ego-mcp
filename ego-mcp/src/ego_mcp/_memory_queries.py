"""Query-oriented operations used by MemoryStore."""

from __future__ import annotations

import logging
import random
from dataclasses import dataclass, fields
from datetime import datetime
from itertools import batched
from typing import TYPE_CHECKING, Any

from ego_mcp import timezone_utils
from ego_mcp._memory_scoring import (
    calculate_emotion_boost,
    calculate_final_score,
    calculate_importance_boost,
    calculate_time_decay,
)
from ego_mcp._memory_serialization import (
    access_log_to_json,
    is_private_metadata,
    links_to_json,
    memory_from_chromadb,
)
from ego_mcp.interoception import time_phase
from ego_mcp.preciousness import (
    PRECIOUS_DECAY_FLOOR,
    is_precious,
    is_unarrived_anticipation,
)
from ego_mcp.proust import PROUST_PERSON_PROBABILITY
from ego_mcp.relationship import RelationshipStore
from ego_mcp.types import Memory, MemorySearchResult, RecalledPerson

if TYPE_CHECKING:
    from ego_mcp._memory_store import MemoryStore

logger = logging.getLogger(__name__)
_SPREAD_WEIGHT = 0.3
_MAX_IDS_PER_QUERY = 10_000
_DORMANT_DECAY_THRESHOLD = 0.3
PROUST_PROBABILITY = 0.25
_RRF_K = 60
# D7: how many re-reading entries a memory keeps (FIFO, oldest dropped first).
ACCESS_LOG_MAX = 12


def _collect_involuntary_persons(
    dormant_candidates: list[MemorySearchResult],
    relationship_store: RelationshipStore,
    excluded_person_ids: set[str],
    max_persons: int = 1,
) -> list[RecalledPerson]:
    """Collect persons from dormant memories who haven't been recently contacted.

    Returns up to max_persons with surface_type="involuntary", ranked by
    last_interaction ascending (oldest first).
    """
    # Collect all person_ids from dormant candidates, canonicalizing via
    # resolve_person so that legacy alias pids match canonical exclusion set.
    dormant_persons: dict[str, MemorySearchResult] = {}
    for candidate in dormant_candidates:
        for pid in candidate.memory.involved_person_ids:
            resolved = relationship_store.resolve_person(pid)
            canon_id = resolved if resolved is not None else pid
            if canon_id not in dormant_persons:
                dormant_persons[canon_id] = candidate

    if not dormant_persons:
        return []

    # Filter out excluded and those with recent interaction
    candidates: list[tuple[str, str | None, MemorySearchResult]] = []
    for pid, candidate in dormant_persons.items():
        if pid in excluded_person_ids:
            continue
        rel = relationship_store.get(pid)
        last_interaction = rel.last_interaction if rel else None
        candidates.append((pid, last_interaction, candidate))

    # Sort by last_interaction ascending (oldest first, None = oldest)
    def _sort_key(item: tuple[str, str | None, MemorySearchResult]) -> tuple[int, str]:
        pid, last_int, _ = item
        if last_int is None:
            return (0, "")
        return (1, last_int)

    candidates.sort(key=_sort_key)

    persons: list[RecalledPerson] = []
    for pid, last_int, candidate in candidates:
        if len(persons) >= max_persons:
            break
        rel = relationship_store.get(pid)
        name = rel.name if rel and rel.name else pid
        persons.append(
            RecalledPerson(
                person_id=pid,
                name=name,
                surface_type="involuntary",
                trigger_memory_id=candidate.memory.id,
            )
        )
    return persons


def _max_link_confidence(memory: Memory) -> float:
    return max((link.confidence for link in memory.linked_ids), default=0.0)


def _scored_result(memory: Memory, distance: float) -> MemorySearchResult:
    now = timezone_utils.now()
    decay = calculate_time_decay(
        memory.timestamp,
        now=now,
        link_confidence_max=_max_link_confidence(memory),
        access_count=memory.access_count,
    )
    ranking_decay = decay
    if is_unarrived_anticipation(memory, now):
        decay = ranking_decay = 1.0
    elif is_precious(memory):
        ranking_decay = max(decay, PRECIOUS_DECAY_FLOOR)
    emotion_boost = calculate_emotion_boost(memory.emotional_trace.primary.value)
    importance_boost = calculate_importance_boost(memory.importance)
    score = calculate_final_score(
        distance, ranking_decay, emotion_boost, importance_boost
    )
    return MemorySearchResult(
        memory=memory,
        distance=distance,
        score=score,
        decay=decay,
    )


def _raw_semantic_result(memory: Memory, distance: float) -> MemorySearchResult:
    decay = calculate_time_decay(
        memory.timestamp,
        link_confidence_max=_max_link_confidence(memory),
        access_count=memory.access_count,
    )
    return MemorySearchResult(
        memory=memory,
        distance=distance,
        score=distance,
        decay=decay,
    )


async def _increment_access_metadata(
    store: MemoryStore,
    results: list[MemorySearchResult],
    *,
    access_mood: str = "",
    now: datetime | None = None,
) -> None:
    collection = store._ensure_connected()
    phase = time_phase(now)
    seen_ids: set[str] = set()
    for result in results:
        memory = result.memory
        if memory.id in seen_ids:
            continue
        seen_ids.add(memory.id)
        memory.access_count += 1
        memory.last_accessed = Memory.now_iso()
        # D7: keep only *when* and *in what mood* we came back — never a
        # re-reading of the content itself.
        memory.access_log = [
            *memory.access_log,
            {"at": memory.last_accessed, "mood": access_mood, "phase": phase},
        ][-ACCESS_LOG_MAX:]
        collection.update(
            ids=[memory.id],
            metadatas=[
                {
                    "access_count": memory.access_count,
                    "last_accessed": memory.last_accessed,
                    "access_log": access_log_to_json(memory.access_log),
                }
            ],
        )


@dataclass(frozen=True)
class RecallFilter:
    """Explicit conditions a memory has to meet to be returned."""

    emotion: str | None = None
    category: str | None = None
    date_from: str | None = None
    date_to: str | None = None
    valence_range: list[float] | None = None
    arousal_range: list[float] | None = None

    @property
    def is_active(self) -> bool:
        return any(getattr(self, item.name) for item in fields(self))

    def matches(self, memory: Memory) -> bool:
        trace = memory.emotional_trace
        if self.emotion and trace.primary.value != self.emotion:
            return False
        if self.category and memory.category.value != self.category:
            return False
        if self.date_from or self.date_to:
            timestamp = timezone_utils.parse_iso(memory.timestamp)
            if timestamp is None:
                return False
            if (
                self.date_from
                and timestamp < timezone_utils.period_bounds(self.date_from)[0]
            ):
                return False
            if (
                self.date_to
                and timestamp >= timezone_utils.period_bounds(self.date_to)[1]
            ):
                return False
        return _in_range(trace.valence, self.valence_range) and _in_range(
            trace.arousal, self.arousal_range
        )


def _in_range(value: float, bounds: list[float] | None) -> bool:
    if bounds is None or len(bounds) != 2:
        return True
    return min(bounds) <= value <= max(bounds)


def _matching_ids(store: MemoryStore, conditions: RecallFilter) -> list[str] | None:
    """Ids of all memories that meet ``conditions``; ``None`` means no condition.

    The filter runs before the similarity search. Filtering the nearest hits
    afterwards loses every match that ranks below unrelated newer memories.
    """
    if not conditions.is_active:
        return None
    stored = store._ensure_connected().get(include=["metadatas"])
    return [
        memory_id
        for memory_id, metadata in zip(stored["ids"], stored["metadatas"])
        if conditions.matches(memory_from_chromadb(memory_id, "", metadata))
    ]


async def _query_semantic_results(
    store: MemoryStore,
    query: str,
    n_results: int,
    *,
    raw_distance_only: bool = False,
    conditions: RecallFilter = RecallFilter(),
) -> list[MemorySearchResult]:
    collection = store._ensure_connected()
    allowed_ids = _matching_ids(store, conditions)
    available = int(collection.count()) if allowed_ids is None else len(allowed_ids)
    if available == 0:
        return []

    # SQLite takes a limited number of ids per statement.
    batches = (
        [{}]
        if allowed_ids is None
        else [
            {"ids": list(batch)} for batch in batched(allowed_ids, _MAX_IDS_PER_QUERY)
        ]
    )
    results: list[MemorySearchResult] = []
    for batch in batches:
        raw = collection.query(
            query_texts=[query],
            n_results=min(n_results, len(batch["ids"]) if batch else available),
            include=["documents", "metadatas", "distances"],
            **batch,
        )
        for memory_id, doc, meta, distance in zip(
            raw["ids"][0], raw["documents"][0], raw["metadatas"][0], raw["distances"][0]
        ):
            memory = memory_from_chromadb(memory_id, doc, meta)
            distance_value = float(distance)
            if raw_distance_only:
                results.append(_raw_semantic_result(memory, distance_value))
            else:
                results.append(_scored_result(memory, distance_value))
    if len(batches) > 1:
        results = sorted(results, key=lambda item: item.distance)[:n_results]
    results.sort(key=lambda item: item.distance if raw_distance_only else item.score)
    return results


async def _sample_dormant_memories(
    store: MemoryStore,
    query: str,
    decay_threshold: float = _DORMANT_DECAY_THRESHOLD,
    max_candidates: int = 5,
    conditions: RecallFilter = RecallFilter(),
) -> list[MemorySearchResult]:
    candidates = await _query_semantic_results(
        store,
        query,
        n_results=30,
        raw_distance_only=True,
        conditions=conditions,
    )
    dormant = [result for result in candidates if result.decay < decay_threshold]
    return dormant[:max_candidates]


async def find_resurfacing_memories(
    store: MemoryStore,
    query: str,
    decay_threshold: float = _DORMANT_DECAY_THRESHOLD,
    similarity_threshold: float = 0.4,
    max_results: int = 2,
    exclude_ids: set[str] | None = None,
    access_mood: str = "",
) -> list[MemorySearchResult]:
    excluded = exclude_ids or set()
    candidates = await _query_semantic_results(store, query, n_results=20)
    resurfacing = [
        result
        for result in candidates
        if result.memory.id not in excluded
        and result.decay < decay_threshold
        and result.distance < similarity_threshold
    ][:max_results]
    if resurfacing:
        await _increment_access_metadata(store, resurfacing, access_mood=access_mood)
    return resurfacing


async def _apply_spreading_activation(
    store: MemoryStore,
    base_results: list[MemorySearchResult],
    n_results: int,
    conditions: RecallFilter = RecallFilter(),
) -> list[MemorySearchResult]:
    if not base_results:
        return []

    existing_ids = {result.memory.id for result in base_results}
    spread_candidates: dict[str, MemorySearchResult] = {}
    for source in base_results:
        for link in source.memory.linked_ids:
            if link.target_id in existing_ids:
                continue
            target = await get_by_id(store, link.target_id)
            if target is None or not conditions.matches(target):
                continue
            target_result = _scored_result(target, source.distance)
            target_result.score = max(
                0.0,
                target_result.score
                * (1.0 - max(0.0, min(1.0, link.confidence)) * _SPREAD_WEIGHT),
            )
            current = spread_candidates.get(target.id)
            if current is None or target_result.score < current.score:
                spread_candidates[target.id] = target_result

    expanded = [*base_results, *spread_candidates.values()]
    expanded.sort(key=lambda result: result.score)
    return expanded[:n_results]


def _lexical_hits(
    store: MemoryStore, query: str, n_results: int, allowed_ids: list[str] | None
) -> list[str]:
    """Return the ids BM25 finds for ``query``, best first; ``[]`` without an index."""
    lexical = getattr(store, "lexical", None)
    if lexical is None:
        return []
    limit = n_results
    if allowed_ids is not None:
        limit = int(store._ensure_connected().count())
    try:
        hits = lexical.search(query, limit=limit)
    except Exception as exc:
        logger.warning(
            "Lexical search failed, continuing with semantic-only results: %s", exc
        )
        return []
    if allowed_ids is not None:
        allowed = set(allowed_ids)
        hits = [memory_id for memory_id in hits if memory_id in allowed]
    return list(hits[:n_results])


def _fuse_rankings(
    semantic: dict[str, tuple[Memory, float]],
    lexical_only: dict[str, Memory],
    lexical_ids: list[str],
) -> list[MemorySearchResult]:
    """Blend the semantic and lexical rankings with Reciprocal Rank Fusion.

    ``semantic`` maps each id to its memory and distance, nearest first.
    """
    semantic_rank = {memory_id: rank for rank, memory_id in enumerate(semantic)}
    lexical_rank = {memory_id: rank for rank, memory_id in enumerate(lexical_ids)}
    scale = 2.0 / (_RRF_K + 1)

    def fused_distance(memory_id: str) -> float:
        ranks = (semantic_rank.get(memory_id), lexical_rank.get(memory_id))
        rrf = sum(1.0 / (_RRF_K + rank + 1) for rank in ranks if rank is not None)
        return 1.0 - rrf / scale

    fused: list[MemorySearchResult] = []
    for memory_id, (memory, distance) in semantic.items():
        # Fusion may only pull a semantic candidate closer, never push it away:
        # rank-only scores floor at 0.5 for a hit on a single list, so with a
        # small n_results (1 for the duplicate check of save_with_auto_link) an
        # unrelated lexical hit could otherwise evict a true near-duplicate.
        result = _scored_result(memory, min(fused_distance(memory_id), distance))
        result.distance = distance
        fused.append(result)
    for memory_id, memory in lexical_only.items():
        fused.append(_scored_result(memory, fused_distance(memory_id)))
    return fused


async def search(
    store: MemoryStore,
    query: str,
    n_results: int = 5,
    emotion_filter: str | None = None,
    category_filter: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    valence_range: list[float] | None = None,
    arousal_range: list[float] | None = None,
) -> list[MemorySearchResult]:
    """Search memories by semantic similarity with optional filters.

    Blends in a BM25 lexical search (via Reciprocal Rank Fusion) whenever
    ``store.lexical`` is available and yields at least one hit for ``query``;
    otherwise this is identical to semantic-only search.
    """
    collection = store._ensure_connected()

    if collection.count() == 0:
        return []

    conditions = RecallFilter(
        emotion=emotion_filter,
        category=category_filter,
        date_from=date_from,
        date_to=date_to,
        valence_range=valence_range,
        arousal_range=arousal_range,
    )
    allowed_ids = _matching_ids(store, conditions)
    available = int(collection.count()) if allowed_ids is None else len(allowed_ids)
    if available == 0:
        return []

    raw = collection.query(
        query_texts=[query],
        n_results=min(n_results, available),
        include=["documents", "metadatas", "distances"],
        **({} if allowed_ids is None else {"ids": allowed_ids}),
    )
    semantic = {
        memory_id: (memory_from_chromadb(memory_id, document, metadata), float(dist))
        for memory_id, document, metadata, dist in zip(
            raw["ids"][0],
            raw["documents"][0],
            raw["metadatas"][0],
            raw["distances"][0],
        )
    }

    lexical_ids = _lexical_hits(store, query, n_results, allowed_ids)
    if lexical_ids:
        missing = [memory_id for memory_id in lexical_ids if memory_id not in semantic]
        found: dict[str, Memory] = {}
        if missing:
            rows = collection.get(ids=missing, include=["documents", "metadatas"])
            found = {
                memory_id: memory_from_chromadb(memory_id, document, metadata)
                for memory_id, document, metadata in zip(
                    rows["ids"], rows["documents"], rows["metadatas"]
                )
            }
        # get() answers in storage order; the tie-break is the lexical rank.
        lexical_only = {mid: found[mid] for mid in missing if mid in found}
        results = _fuse_rankings(semantic, lexical_only, lexical_ids)
    else:
        results = [_scored_result(memory, dist) for memory, dist in semantic.values()]
    results.sort(key=lambda result: result.score)
    return results[:n_results]


def _hopfield_scores(
    store: MemoryStore, context: str, pool: list[MemorySearchResult]
) -> dict[str, float]:
    """Let the candidates settle on ``context``; the score of each, best first."""
    contents = {result.memory.id: result.memory.content for result in pool}
    rows = store._ensure_connected().get(ids=list(contents), include=["embeddings"])
    embeddings = rows.get("embeddings")
    # ChromaDB returns a numpy array, whose truth value is an error.
    if embeddings is None or len(embeddings) == 0:
        return {}
    # get() answers in storage order, not in the order of the ids asked for.
    ids = list(rows["ids"])
    store._hopfield.store(embeddings, ids, [contents[memory_id] for memory_id in ids])
    query_embeddings = store._embedding_fn([context])
    if query_embeddings is None or len(query_embeddings) == 0:
        return {}
    _, similarities = store._hopfield.retrieve(query_embeddings[0])
    if not similarities:
        return {}
    return {
        recalled.memory_id: recalled.hopfield_score
        for recalled in store._hopfield.recall_results(similarities, k=len(ids))
    }


def _blend_hopfield(
    pool: list[MemorySearchResult], scores: dict[str, float]
) -> list[MemorySearchResult]:
    by_id = {result.memory.id: result for result in pool}
    blended = [
        MemorySearchResult(
            memory=by_id[memory_id].memory,
            distance=by_id[memory_id].distance,
            score=by_id[memory_id].score * 0.6 + (1.0 - score) * 0.4,
            decay=by_id[memory_id].decay,
        )
        for memory_id, score in scores.items()
        if memory_id in by_id
    ]
    blended.sort(key=lambda result: result.score)
    return blended


def _pick_proust(
    dormant: list[MemorySearchResult],
    results: list[MemorySearchResult],
    scores: dict[str, float],
) -> MemorySearchResult | None:
    """The dormant memory closest to the context that is not shown already."""
    shown = {result.memory.id for result in results}
    unseen = [result for result in dormant if result.memory.id not in shown]
    if not unseen:
        return None
    closest = max(unseen, key=lambda result: scores.get(result.memory.id, 0.0))
    return MemorySearchResult(
        memory=closest.memory,
        distance=closest.distance,
        score=closest.score,
        decay=closest.decay,
        is_proust=True,
    )


def _resonant_person_ids(
    results: list[MemorySearchResult], relationships: RelationshipStore
) -> set[str]:
    """Canonical ids of the people in the voluntary results."""
    return {
        relationships.resolve_person(person_id) or person_id
        for result in results
        if not result.is_proust
        for person_id in result.memory.involved_person_ids
    }


async def recall(
    store: MemoryStore,
    context: str,
    n_results: int = 3,
    emotion_filter: str | None = None,
    category_filter: str | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    valence_range: list[float] | None = None,
    arousal_range: list[float] | None = None,
    proust_probability: float = PROUST_PROBABILITY,
    relationship_store: RelationshipStore | None = None,
    access_mood: str = "",
) -> list[MemorySearchResult]:
    """Recall memories using semantic search + Hopfield hybrid.

    Naming an emotion, a category or a date is a precise question: it gets a
    plain search, with nothing involuntary mixed in.
    """
    store._last_recall_metadata = {}
    if store._ensure_connected().count() == 0:
        return []

    explicit_filters = bool(emotion_filter or category_filter or date_from or date_to)
    if explicit_filters:
        results = await search(
            store,
            context,
            n_results=n_results,
            emotion_filter=emotion_filter,
            category_filter=category_filter,
            date_from=date_from,
            date_to=date_to,
            valence_range=valence_range,
            arousal_range=arousal_range,
        )
        if results:
            await _increment_access_metadata(store, results, access_mood=access_mood)
        store._last_recall_metadata = _recall_metadata(results, [])
        return results

    conditions = RecallFilter(valence_range=valence_range, arousal_range=arousal_range)
    candidates = await search(
        store,
        context,
        n_results=max(n_results * 3, 10),
        valence_range=valence_range,
        arousal_range=arousal_range,
    )
    if not candidates:
        return []
    dormant = await _sample_dormant_memories(store, context, conditions=conditions)

    pool = list({r.memory.id: r for r in [*dormant, *candidates]}.values())
    scores: dict[str, float] = {}
    try:
        scores = _hopfield_scores(store, context, pool)
    except Exception as exc:
        logger.warning("Hopfield recall fallback to semantic-only: %s", exc)
    results = (_blend_hopfield(pool, scores) or candidates)[:n_results]
    results = await _apply_spreading_activation(store, results, n_results, conditions)

    if dormant and random.random() < proust_probability:
        proust = _pick_proust(dormant, results, scores)
        if proust is not None:
            results = [*results, proust]

    # §3.1 Involuntary person surface — Proust companion. Drawn after the results
    # are final, so nobody who is already in them is named a second time.
    companions: list[RecalledPerson] = []
    if (
        dormant
        and relationship_store is not None
        and random.random() < PROUST_PERSON_PROBABILITY
    ):
        companions = _collect_involuntary_persons(
            dormant,
            relationship_store,
            excluded_person_ids=_resonant_person_ids(results, relationship_store),
            max_persons=1,
        )

    if results:
        await _increment_access_metadata(store, results, access_mood=access_mood)
    store._last_recall_metadata = _recall_metadata(results, companions)
    return results


def _recall_metadata(
    results: list[MemorySearchResult], companions: list[RecalledPerson]
) -> dict[str, object]:
    proust = next((result for result in results if result.is_proust), None)
    return {
        "fuzzy_recall_count": sum(1 for result in results if result.decay < 0.5),
        "proust_triggered": proust is not None,
        "proust_memory_id": proust.memory.id if proust is not None else None,
        "proust_memory_decay": proust.decay if proust is not None else None,
        "involuntary_person_count": len(companions),
        "involuntary_person_ids": [person.person_id for person in companions],
    }


async def list_recent(
    store: MemoryStore,
    n: int = 10,
    category_filter: str | None = None,
) -> list[Memory]:
    """List recent memories sorted by timestamp descending."""
    collection = store._ensure_connected()
    total = int(collection.count())
    if total == 0:
        return []

    get_kwargs: dict[str, Any] = {
        "limit": total,
        "include": ["documents", "metadatas"],
    }
    if category_filter:
        get_kwargs["where"] = {"category": category_filter}

    results = collection.get(**get_kwargs)

    memories: list[Memory] = []
    ids = results.get("ids", [])
    docs = results.get("documents", [])
    metas = results.get("metadatas", [])

    for mid, doc, meta in zip(ids, docs, metas):
        memories.append(memory_from_chromadb(mid, doc, meta))

    memories.sort(
        key=lambda memory: timezone_utils.sort_key(memory.timestamp), reverse=True
    )
    return memories[:n]


def list_anticipations(
    store: MemoryStore,
    include_surfaced: bool = False,
) -> list[Memory]:
    """List memories with anticipated_at metadata."""
    collection = store._ensure_connected()
    total = int(collection.count())
    if total == 0:
        return []

    try:
        results = collection.get(
            where={"anticipated_at": {"$ne": ""}},
            include=["documents", "metadatas"],
        )
    except KeyError, TypeError, ValueError:
        results = collection.get(
            limit=total,
            include=["documents", "metadatas"],
        )

    memories: list[Memory] = []
    ids = results.get("ids", [])
    docs = results.get("documents", [])
    metas = results.get("metadatas", [])
    for mid, doc, meta in zip(ids, docs, metas):
        memory = memory_from_chromadb(mid, doc, meta)
        if not memory.anticipated_at:
            continue
        if not include_surfaced and memory.anticipation_surfaced:
            continue
        memories.append(memory)
    return memories


def mark_anticipation_surfaced(store: MemoryStore, memory_id: str) -> None:
    """Persist that an anticipated memory has already surfaced after arrival."""
    collection = store._ensure_connected()
    collection.update(
        ids=[memory_id],
        metadatas=[{"anticipation_surfaced": True}],
    )


async def get_by_id(store: MemoryStore, memory_id: str) -> Memory | None:
    """Retrieve a specific memory by ID."""
    collection = store._ensure_connected()
    try:
        results = collection.get(
            ids=[memory_id],
            include=["documents", "metadatas"],
        )
        if not results["ids"]:
            return None
        return memory_from_chromadb(
            results["ids"][0],
            results["documents"][0],
            results["metadatas"][0],
        )
    except (KeyError, ValueError, IndexError) as exc:
        logger.warning("Failed to get memory %s: %s", memory_id, exc)
        return None


def neighbor_distances(
    store: MemoryStore, memory_ids: list[str], k: int
) -> dict[str, dict[str, float]]:
    """Return the ``k`` nearest memories of each id, closest first.

    Uses the stored embeddings, so no embedding request is made, and asks
    ChromaDB for all neighbours in one query.
    """
    collection = store._ensure_connected()
    stored = collection.get(ids=memory_ids, include=["embeddings"])
    if len(stored["ids"]) == 0:
        return {}
    found = collection.query(
        query_embeddings=stored["embeddings"],
        n_results=min(k + 1, int(collection.count())),
        include=["distances"],
    )
    result: dict[str, dict[str, float]] = {}
    for memory_id, ids, distances in zip(
        stored["ids"], found["ids"], found["distances"]
    ):
        others = [pair for pair in zip(ids, distances) if pair[0] != memory_id]
        result[memory_id] = {other: float(dist) for other, dist in others[:k]}
    return result


def private_ids(store: MemoryStore, memory_ids: list[str]) -> set[str]:
    """Return which of ``memory_ids`` belong to private memories."""
    if not memory_ids:
        return set()
    found = store._ensure_connected().get(ids=memory_ids, include=["metadatas"])
    return {
        memory_id
        for memory_id, metadata in zip(found["ids"], found["metadatas"])
        if is_private_metadata(metadata)
    }


async def delete(store: MemoryStore, memory_id: str) -> Memory | None:
    """Delete a memory and every link that points to it."""
    collection = store._ensure_connected()
    memory = await get_by_id(store, memory_id)
    if memory is None:
        return None

    # Scan rather than follow memory.linked_ids: links can be one-sided.
    stored = collection.get(include=["metadatas"])
    referring: list[Memory] = []
    for other_id, metadata in zip(stored["ids"], stored["metadatas"]):
        if memory_id not in str(metadata.get("linked_ids", "")):
            continue
        other = memory_from_chromadb(other_id, "", metadata)
        kept = [link for link in other.linked_ids if link.target_id != memory_id]
        if len(kept) != len(other.linked_ids):
            other.linked_ids = kept
            referring.append(other)
    if referring:
        collection.update(
            ids=[other.id for other in referring],
            metadatas=[
                {"linked_ids": links_to_json(other.linked_ids)} for other in referring
            ],
        )

    collection.delete(ids=[memory_id])
    lexical = getattr(store, "lexical", None)
    if lexical is not None:
        lexical.remove(memory_id)
    return memory
