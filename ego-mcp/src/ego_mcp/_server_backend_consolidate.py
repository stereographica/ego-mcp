"""Backend handler for consolidate: links, notions, and what they turn up."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ego_mcp import timezone_utils
from ego_mcp._best_effort import best_effort
from ego_mcp._memory_serialization import join_names
from ego_mcp._server_context import _derived_reader
from ego_mcp._server_emotion_formatting import _quote_memory
from ego_mcp._server_runtime import get_notion_store, update_tool_metadata
from ego_mcp.config import EgoConfig
from ego_mcp.consolidation import (
    ConsolidationEngine,
    ConsolidationStats,
    MergeCandidate,
)
from ego_mcp.derived.co_retrieval import CO_RETRIEVAL_MAX_LINKED
from ego_mcp.derived.co_retrieval import LENS_NAME as CO_RETRIEVAL_LENS_NAME
from ego_mcp.memory import MemoryStore
from ego_mcp.notion import (
    DeadLink,
    NotionStore,
    find_dead_links,
    generate_notion_from_cluster,
    infer_person_id,
    is_ephemeral_cluster,
)
from ego_mcp.ripening import RipeningFeedStats, feed_ripening_questions
from ego_mcp.self_model import SelfModelStore
from ego_mcp.types import Memory, Notion

_MAX_BACKFILL_PER_RUN = 50

#: Unlinked co-retrieval pairs offered in one consolidate response (P1 D3).
CO_RETRIEVAL_PRESENT_MAX = 3


def _episode_memory_ids(metadata: Any) -> list[str]:
    raw = metadata.get("memory_ids") if isinstance(metadata, dict) else None
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError:
            return []
    if not isinstance(raw, list):
        return []
    return [memory_id for memory_id in raw if isinstance(memory_id, str) and memory_id]


def _load_person_memory_ids(memory: MemoryStore) -> dict[str, set[str]]:
    """Map each person to the memories in the episodes shared with them."""
    path = Path(memory.data_dir) / "relationships" / "models.json"
    try:
        people = json.loads(path.read_text(encoding="utf-8"))
    except OSError, ValueError:
        return {}
    if not isinstance(people, dict):
        return {}

    collection = memory.get_client().get_or_create_collection(name="ego_episodes")
    person_memory_ids: dict[str, set[str]] = {}
    for person, raw in people.items():
        shared = raw.get("shared_episode_ids") if isinstance(raw, dict) else None
        if not isinstance(shared, list):
            continue
        episode_ids = [episode_id for episode_id in shared if episode_id]
        if not episode_ids:
            continue
        with best_effort("the episodes shared with one person"):
            rows = collection.get(ids=episode_ids, include=["metadatas"])
            for metadata in rows["metadatas"]:
                person_memory_ids.setdefault(person, set()).update(
                    _episode_memory_ids(metadata)
                )
    return person_memory_ids


def _backfill_involved_persons(
    memory: MemoryStore, person_memory_ids: dict[str, set[str]]
) -> int:
    """Fill involved_person_ids of shared memories that lack it, a batch per run."""
    persons_by_memory: dict[str, set[str]] = {}
    for person_id, memory_ids in person_memory_ids.items():
        for memory_id in memory_ids:
            persons_by_memory.setdefault(memory_id, set()).add(person_id)
    if not persons_by_memory:
        return 0

    collection = memory._ensure_connected()
    stored = collection.get(ids=sorted(persons_by_memory), include=["metadatas"])
    # Skip the filled ones before cutting the batch, so every run makes progress.
    pending = [
        memory_id
        for memory_id, metadata in zip(stored["ids"], stored["metadatas"])
        if not metadata.get("involved_person_ids")
    ][:_MAX_BACKFILL_PER_RUN]
    if not pending:
        return 0
    collection.update(
        ids=pending,
        metadatas=[
            {"involved_person_ids": join_names(sorted(persons_by_memory[memory_id]))}
            for memory_id in pending
        ],
    )
    return len(pending)


@dataclass
class _NotionUpkeep:
    """What one consolidation did to the notions."""

    created: list[str] = field(default_factory=list)
    decayed: list[str] = field(default_factory=list)
    pruned: list[str] = field(default_factory=list)
    merged: list[str] = field(default_factory=list)
    confidences: dict[str, float] = field(default_factory=dict)
    links_created: int = 0


async def _create_notions(
    memory: MemoryStore,
    notion_store: NotionStore,
    clusters: tuple[tuple[str, ...], ...],
    person_memory_ids: dict[str, set[str]],
    upkeep: _NotionUpkeep,
) -> None:
    known = {
        tuple(sorted(notion.source_memory_ids)) for notion in notion_store.list_all()
    }
    for cluster in (tuple(sorted(cluster)) for cluster in clusters):
        if cluster in known or notion_store.was_deleted(cluster):
            continue
        loaded = [await memory.get_by_id(memory_id) for memory_id in cluster]
        memories = [found for found in loaded if found is not None]
        if len(memories) < 3 or is_ephemeral_cluster(memories):
            continue
        notion = generate_notion_from_cluster(memories)
        notion.person_id = infer_person_id(notion.source_memory_ids, person_memory_ids)
        notion_store.save(notion)
        upkeep.created.append(notion.id)
        upkeep.confidences[notion.id] = notion.confidence
        known.add(cluster)


def _decay_notions(notion_store: NotionStore, upkeep: _NotionUpkeep) -> None:
    for notion_id, outcome in notion_store.apply_time_decay():
        if outcome == "pruned":
            upkeep.pruned.append(notion_id)
        elif outcome == "decayed":
            upkeep.decayed.append(notion_id)
            notion = notion_store.get_by_id(notion_id)
            if notion is not None:
                upkeep.confidences[notion.id] = notion.confidence


def _merge_duplicate_notions(notion_store: NotionStore, upkeep: _NotionUpkeep) -> None:
    def strength(notion: Notion) -> tuple[float, int, str, str]:
        return (
            -notion.confidence,
            -notion.reinforcement_count,
            notion.created,
            notion.id,
        )

    for component in notion_store.find_duplicate_components():
        found = [notion_store.get_by_id(notion_id) for notion_id in component]
        duplicates = sorted((n for n in found if n is not None), key=strength)
        for absorbed in duplicates[1:]:
            merged = notion_store.merge_notions(duplicates[0].id, absorbed.id)
            if merged is not None:
                upkeep.merged.append(absorbed.id)
                upkeep.confidences[merged.id] = merged.confidence


def _coretrieval_pair(item: dict[str, Any]) -> tuple[str, str] | None:
    """Return the two memory ids of a co-retrieval item, or ``None`` if malformed."""
    if not isinstance(item.get("key"), str) or not item["key"]:
        return None
    memory_ids = item.get("memory_ids")
    if not isinstance(memory_ids, list) or len(memory_ids) != 2:
        return None
    first, second = memory_ids
    if not isinstance(first, str) or not isinstance(second, str):
        return None
    if not first or not second:
        return None
    return first, second


async def _coretrieval_still_linked(
    memory: MemoryStore, first: str, second: str
) -> bool:
    """Return whether the two memories are still linked *now*.

    The batch classified the pair as ``linked`` up to 48 hours ago, and
    ``consolidation.run()`` prunes links below 0.1 confidence earlier in this
    same handler. ``bump_link_confidence`` re-creates a missing link, so
    bumping without this check would silently resurrect a link that was just
    pruned — or one the persona unlinked by hand.
    """
    source = await memory.get_by_id(first)
    if source is None:
        return False
    return any(link.target_id == second for link in source.linked_ids)


@dataclass
class _CoRetrieval:
    """Pairs that keep arriving together: strengthened, skipped or offered."""

    bumped: int = 0
    skipped_unlinked: int = 0
    skipped_linked: int = 0
    presented: list[tuple[Memory, Memory, str]] = field(default_factory=list)


async def _review_coretrieval(
    config: EgoConfig, memory: MemoryStore, outcome: _CoRetrieval
) -> None:
    """Strengthen the linked pairs and collect the unlinked ones to offer (P1 D3).

    Whether to connect the unlinked ones stays with the persona. A pair whose
    link appeared or vanished since the batch ran is neither touched nor
    marked: the next batch reclassifies it.
    """
    now = timezone_utils.now()
    reader = _derived_reader(config)
    items = reader.items(CO_RETRIEVAL_LENS_NAME, now=now)
    linked = [item for item in items if item.get("kind") == "linked"]
    unlinked = [item for item in items if item.get("kind") == "unlinked"]

    for item in linked[:CO_RETRIEVAL_MAX_LINKED]:
        pair = _coretrieval_pair(item)
        if pair is None:
            continue
        if not await _coretrieval_still_linked(memory, *pair):
            outcome.skipped_unlinked += 1
            continue
        if await memory.bump_link_confidence(*pair, delta=0.1):
            outcome.bumped += 1
        reader.mark_surfaced(item["key"], now=now)

    for item in unlinked[:CO_RETRIEVAL_PRESENT_MAX]:
        pair = _coretrieval_pair(item)
        if pair is None:
            continue
        if await _coretrieval_still_linked(memory, *pair):
            outcome.skipped_linked += 1
            continue
        first = await memory.get_by_id(pair[0])
        second = await memory.get_by_id(pair[1])
        # Mark either way: a pair whose memory is gone was consumed too.
        reader.mark_surfaced(item["key"], now=now)
        if first is not None and second is not None:
            outcome.presented.append((first, second, item["key"]))


def _link_type_counts(stats: ConsolidationStats) -> str:
    replayed = (
        stats.link_updates
        - stats.emotion_links
        - stats.theme_links
        - stats.cross_category_links
    )
    return json.dumps(
        {
            "replay": max(0, replayed),
            "emotion": stats.emotion_links,
            "theme": stats.theme_links,
            "cross_category": stats.cross_category_links,
        },
        sort_keys=True,
    )


def _dead_link_lines(dead_links: list[DeadLink]) -> list[str]:
    if not dead_links:
        return []
    return [
        f"Dead links found ({len(dead_links)}):",
        *(
            f"  {dead.notion_id}.{dead.meta_key} ({dead.link_type}): "
            f"{', '.join(dead.dead_targets)}"
            for dead in dead_links
        ),
    ]


def _coretrieval_lines(presented: list[tuple[Memory, Memory, str]]) -> list[str]:
    if not presented:
        return []
    return [
        "Some memories keep surfacing together, unlinked:",
        *(
            f'- [{first.id}] "{_quote_memory(first, 60)}" <-> '
            f'[{second.id}] "{_quote_memory(second, 60)}"'
            for first, second, _key in presented
        ),
        "If they belong together, link_memories can say how."
        " If not, leaving them apart is fine.",
    ]


def _merge_candidate_lines(candidates: tuple[MergeCandidate, ...]) -> list[str]:
    if not candidates:
        return []
    lines = [f"Found {len(candidates)} near-duplicate pair(s):"]
    for candidate in candidates:
        similarity = max(0.0, min(1.0, 1.0 - candidate.distance))
        lines += [
            f"- {candidate.memory_a_id} <-> {candidate.memory_b_id} "
            f"(similarity: {similarity:.2f})",
            f"  A: {candidate.snippet_a}",
            f"  B: {candidate.snippet_b}",
        ]
    return [
        *lines,
        "",
        "Review each pair with recall. If one is redundant, use forget to remove it.",
        "If both have value, consider which perspective to keep.",
    ]


def _summary_line(
    stats: ConsolidationStats, notions: _NotionUpkeep, backfilled: int
) -> str:
    sentences = [
        "Consolidation complete.",
        f"Replayed {stats.replay_events} events, "
        f"updated {stats.coactivation_updates} co-activations, "
        f"created {stats.link_updates} links, "
        f"refreshed {stats.refreshed_memories} memories.",
    ]
    for count, sentence in (
        (len(notions.created), "Created {} notion(s)."),
        (len(notions.decayed), "Decayed {} notion(s)."),
        (len(notions.pruned), "Pruned {} notion(s)."),
        (len(notions.merged), "Merged {} duplicate(s)."),
        (notions.links_created, "Linked {} notion pair(s)."),
        (backfilled, "Backfilled involved_person_ids for {} memory(s)."),
    ):
        if count:
            sentences.append(sentence.format(count))
    return " ".join(sentences)


async def _handle_consolidate(
    memory: MemoryStore,
    consolidation: ConsolidationEngine,
    config: EgoConfig | None = None,
) -> str:
    """Run memory consolidation."""
    stats = await consolidation.run(memory)

    person_memory_ids: dict[str, set[str]] = {}
    with best_effort("the memories shared with each person"):
        person_memory_ids = _load_person_memory_ids(memory)

    notion_store: NotionStore | None
    try:
        notion_store = get_notion_store()
    except RuntimeError:
        notion_store = None
    notions = _NotionUpkeep()
    if notion_store is not None:
        await _create_notions(
            memory, notion_store, stats.detected_clusters, person_memory_ids, notions
        )
        _decay_notions(notion_store, notions)
        _merge_duplicate_notions(notion_store, notions)
        notions.links_created = notion_store.auto_link_notions()

    backfilled = 0
    with best_effort("the person backfill"):
        backfilled = _backfill_involved_persons(memory, person_memory_ids)

    dead_links: list[DeadLink] = []
    ripening = RipeningFeedStats()
    coretrieval = _CoRetrieval()
    if config is not None:
        if config.workspace_dir is not None and notion_store is not None:
            with best_effort("the dead link check"):
                dead_links = find_dead_links(notion_store, config.workspace_dir)
        ripening = await feed_ripening_questions(
            SelfModelStore(config.data_dir / "self_model.json"), memory, notion_store
        )
        with best_effort("the co-retrieval review"):
            await _review_coretrieval(config, memory, coretrieval)

    dead_link_types = [dead.link_type for dead in dead_links]
    update_tool_metadata(
        consolidation_replay_events=stats.replay_events,
        consolidation_new_links=stats.link_updates,
        consolidation_coactivation_updates=stats.coactivation_updates,
        consolidation_pruned_links=stats.pruned_links,
        consolidation_link_types=_link_type_counts(stats),
        notion_created=",".join(notions.created) or None,
        notion_confidence=max(notions.confidences.values(), default=None),
        notion_confidences=(
            json.dumps(notions.confidences, sort_keys=True)
            if notions.confidences
            else None
        ),
        notion_decayed=",".join(notions.decayed) or None,
        notion_pruned=",".join(notions.pruned) or None,
        notion_merged=",".join(notions.merged) or None,
        notion_links_created=notions.links_created or None,
        person_backfilled=backfilled or None,
        dead_links_file_path=dead_link_types.count("file_path") or None,
        dead_links_notion_ids=dead_link_types.count("notion_ids") or None,
        ripening_fed_questions=ripening.fed_questions,
        ripening_deposits=ripening.deposits,
        coretrieval_bumped=coretrieval.bumped,
        coretrieval_skipped_unlinked=coretrieval.skipped_unlinked or None,
        coretrieval_skipped_linked=coretrieval.skipped_linked or None,
        coretrieval_presented=(
            json.dumps([key for _first, _second, key in coretrieval.presented])
            if coretrieval.presented
            else None
        ),
    )

    # Co-retrieval comes before the merge block on purpose: merge asks "is this
    # the same thing", co-retrieval asks "is there a relation" (P1 D3).
    return "\n".join(
        [
            _summary_line(stats, notions, backfilled),
            *(
                ["A few resting questions gathered company."]
                if ripening.deposits
                else []
            ),
            *_dead_link_lines(dead_links),
            *_coretrieval_lines(coretrieval.presented),
            *_merge_candidate_lines(stats.merge_candidates),
        ]
    )
