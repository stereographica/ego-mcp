"""Backend tool handlers."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

from ego_mcp import timezone_utils
from ego_mcp._log_privacy import mark_private_text
from ego_mcp._memory_serialization import join_names
from ego_mcp._server_context import _derived_reader, _relationship_store
from ego_mcp._server_emotion_formatting import (
    _quote_memory,
    _relative_time,
)
from ego_mcp._server_runtime import (
    get_episodes,
    get_notion_store,
    get_workspace_sync,
    update_tool_metadata,
)
from ego_mcp._server_tools import _FIELD_ALIASES
from ego_mcp.config import EgoConfig
from ego_mcp.consolidation import ConsolidationEngine
from ego_mcp.derived.co_retrieval import (
    CO_RETRIEVAL_MAX_LINKED,
)
from ego_mcp.derived.co_retrieval import LENS_NAME as CO_RETRIEVAL_LENS_NAME
from ego_mcp.episode import EpisodeStore
from ego_mcp.memory import MemoryStore
from ego_mcp.notion import (
    DeadLink,
    NotionStore,
    find_dead_links,
    generate_notion_from_cluster,
    infer_person_id,
    is_ephemeral_cluster,
)
from ego_mcp.preciousness import (
    PRECIOUS_ACCESS_MIN,
    PRECIOUS_IMPORTANCE_MAX,
    PRECIOUS_INTENSITY_MIN,
    is_precious,
)
from ego_mcp.relationship import RelationshipStore
from ego_mcp.ripening import feed_ripening_questions
from ego_mcp.scaffolds import (
    SCAFFOLD_CURATE_NOTIONS,
    compose_response,
)
from ego_mcp.self_model import SelfModelStore, _clamp_question_importance
from ego_mcp.types import LinkType, Memory, MetaField

logger = logging.getLogger(__name__)
_MAX_BACKFILL_PER_RUN = 50

#: Unlinked co-retrieval pairs offered in one consolidate response (P1 D3).
CO_RETRIEVAL_PRESENT_MAX = 3

_relative_time_override: Callable[[str, datetime | None], str] | None = None
_last_tool_context: dict[str, dict[str, object]] = {}


def configure_overrides(
    *,
    relative_time: Callable[[str, datetime | None], str] | None = None,
) -> None:
    """Configure callables used for test-time override injection."""
    global _relative_time_override
    _relative_time_override = relative_time


def _call_relative_time(timestamp: str, now: datetime | None = None) -> str:
    if _relative_time_override is not None:
        return _relative_time_override(timestamp, now)
    return _relative_time(timestamp, now=now)


def _set_tool_context(name: str, context: dict[str, object]) -> None:
    _last_tool_context[name] = dict(context)


def pop_tool_context(name: str) -> dict[str, object]:
    return _last_tool_context.pop(name, {})


def _preciousness_signature(memory: Memory) -> str | None:
    if not is_precious(memory):
        return None
    shared = (
        bool(memory.involved_person_ids)
        and memory.emotional_trace.intensity >= PRECIOUS_INTENSITY_MIN
    )
    repeated = (
        memory.access_count >= PRECIOUS_ACCESS_MIN
        and memory.importance <= PRECIOUS_IMPORTANCE_MAX
    )
    if shared and repeated:
        return "AB"
    if shared:
        return "A"
    if repeated:
        return "B"
    return None


def _relationship_store_for_memory(memory: MemoryStore) -> RelationshipStore | None:
    data_dir = getattr(memory, "data_dir", None)
    if data_dir is None:
        return None
    try:
        return RelationshipStore(Path(data_dir) / "relationships" / "models.json")
    except TypeError:
        return None


def _involved_person_names(memory: MemoryStore, person_ids: list[str]) -> str:
    relationship_store = _relationship_store_for_memory(memory)
    names: list[str] = []
    for pid in person_ids:
        name = pid
        if relationship_store is not None:
            rel = relationship_store.get(pid)
            name = rel.name or pid
        names.append(name)
    return " and ".join(names)


def _forget_scaffold_for_memory(memory_store: MemoryStore, deleted: Memory) -> str:
    signature = _preciousness_signature(deleted)
    if signature is None:
        return (
            "This memory is gone. Was there anything worth preserving in a new form?\n"
            "If this was part of a merge, save the consolidated version with remember."
        )

    update_tool_metadata(
        precious_forgotten=deleted.id,
        preciousness_signature=signature,
    )
    if signature == "A":
        names = _involved_person_names(memory_store, deleted.involved_person_ids)
        return (
            f"This one was shared with {names}.\n"
            "What made you let it go?\n"
            "If the letting-go itself means something, remember can hold that."
        )
    if signature == "B":
        return (
            "Something kept drawing you back to this — "
            f"{deleted.access_count} times, though it never seemed important.\n"
            "Do you know what that was?\n"
            "If the letting-go itself means something, remember can hold that."
        )

    names = _involved_person_names(memory_store, deleted.involved_person_ids)
    return (
        f"This one was shared with {names} — and something kept drawing you back "
        f"to it, {deleted.access_count} times.\n"
        "What made you let it go? Do you know what kept pulling?\n"
        "If the letting-go itself means something, remember can hold that."
    )


def _load_person_memory_ids(memory: MemoryStore) -> dict[str, set[str]]:
    person_memory_ids: dict[str, set[str]] = {}
    if not hasattr(memory, "data_dir") or not hasattr(memory, "get_client"):
        return person_memory_ids
    relationships_path = Path(memory.data_dir) / "relationships" / "models.json"
    try:
        raw_payload = json.loads(relationships_path.read_text(encoding="utf-8"))
    except OSError, json.JSONDecodeError:
        raw_payload = {}
    if not isinstance(raw_payload, dict):
        raw_payload = {}

    try:
        collection = memory.get_client().get_or_create_collection(name="ego_episodes")
    except Exception:
        collection = None

    for person, raw in raw_payload.items():
        if not isinstance(person, str) or not isinstance(raw, dict):
            continue
        episode_ids = raw.get("shared_episode_ids", [])
        if not isinstance(episode_ids, list) or not episode_ids:
            continue
        if collection is None:
            continue
        try:
            rows = collection.get(ids=episode_ids, include=["metadatas"])
        except Exception:
            continue
        metadatas = rows.get("metadatas", [])
        if not isinstance(metadatas, list):
            continue
        for metadata in metadatas:
            if not isinstance(metadata, dict):
                continue
            raw_memory_ids = metadata.get("memory_ids", [])
            if isinstance(raw_memory_ids, str):
                try:
                    memory_ids = json.loads(raw_memory_ids)
                except json.JSONDecodeError:
                    memory_ids = []
            else:
                memory_ids = raw_memory_ids
            if not isinstance(memory_ids, list):
                continue
            person_memory_ids.setdefault(person, set()).update(
                memory_id
                for memory_id in memory_ids
                if isinstance(memory_id, str) and memory_id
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


async def _handle_consolidate(
    memory: MemoryStore,
    consolidation: ConsolidationEngine,
    config: EgoConfig | None = None,
) -> str:
    """Run memory consolidation."""
    stats = await consolidation.run(memory)
    created_notion_ids: list[str] = []
    created_notion_confidences: dict[str, float] = {}
    decayed_notion_ids: list[str] = []
    pruned_notion_ids: list[str] = []
    merged_notion_ids: list[str] = []
    notion_links_created = 0
    try:
        notion_store = get_notion_store()
    except Exception:
        notion_store = None
    if notion_store is not None:
        person_memory_ids = _load_person_memory_ids(memory)
        existing_clusters = {
            tuple(sorted(notion.source_memory_ids))
            for notion in notion_store.list_all()
        }
        for cluster in stats.detected_clusters:
            normalized_cluster = tuple(sorted(cluster))
            if normalized_cluster in existing_clusters:
                continue
            if notion_store.was_deleted(normalized_cluster):
                continue
            cluster_memories = [
                loaded
                for memory_id in normalized_cluster
                for loaded in [await memory.get_by_id(memory_id)]
                if loaded is not None
            ]
            if len(cluster_memories) < 3:
                continue
            if is_ephemeral_cluster(cluster_memories):
                continue
            notion = generate_notion_from_cluster(cluster_memories)
            notion.person_id = infer_person_id(
                notion.source_memory_ids, person_memory_ids
            )
            notion_store.save(notion)
            created_notion_ids.append(notion.id)
            created_notion_confidences[notion.id] = notion.confidence
            existing_clusters.add(normalized_cluster)
        for notion_id, outcome in notion_store.apply_time_decay():
            if outcome == "decayed":
                decayed_notion_ids.append(notion_id)
                loaded_notion = notion_store.get_by_id(notion_id)
                if loaded_notion is not None:
                    created_notion_confidences[loaded_notion.id] = (
                        loaded_notion.confidence
                    )
            elif outcome == "pruned":
                pruned_notion_ids.append(notion_id)
        for component in notion_store.find_duplicate_components():
            notions = [
                notion
                for notion_id in component
                for notion in [notion_store.get_by_id(notion_id)]
                if notion is not None
            ]
            if len(notions) < 2:
                continue
            ordered = sorted(
                notions,
                key=lambda notion: (
                    -notion.confidence,
                    -notion.reinforcement_count,
                    notion.created,
                    notion.id,
                ),
            )
            keep = ordered[0]
            for absorb in ordered[1:]:
                merged = notion_store.merge_notions(keep.id, absorb.id)
                if merged is not None:
                    keep = merged
                    merged_notion_ids.append(absorb.id)
                    created_notion_confidences[keep.id] = keep.confidence
        notion_links_created = notion_store.auto_link_notions()
    # Person backfill: fill involved_person_ids for memories linked via shared_episode_ids
    try:
        _backfilled_count = _backfill_involved_persons(
            memory, _load_person_memory_ids(memory)
        )
    except Exception:
        logger.warning("Person backfill failed", exc_info=True)
        _backfilled_count = 0

    # Dead link detection (skip if workspace_dir is not configured)
    dead_links: list[DeadLink] = []
    if (
        config is not None
        and config.workspace_dir is not None
        and notion_store is not None
    ):
        try:
            dead_links = find_dead_links(notion_store, config.workspace_dir)
        except Exception:
            pass

    dead_links_file_path = sum(1 for dl in dead_links if dl.link_type == "file_path")
    dead_links_notion_ids = sum(1 for dl in dead_links if dl.link_type == "notion_ids")
    ripening_fed_questions = 0
    ripening_deposits = 0
    if config is not None:
        ripening_stats = await feed_ripening_questions(
            SelfModelStore(config.data_dir / "self_model.json"),
            memory,
            notion_store,
        )
        ripening_fed_questions = ripening_stats.fed_questions
        ripening_deposits = ripening_stats.deposits

    # P1 D3: strengthen the pairs that keep arriving together and already have a
    # link; offer the unlinked ones. Whether to connect them stays with the persona.
    coretrieval_bumped = 0
    coretrieval_skipped_unlinked = 0
    coretrieval_skipped_linked = 0
    coretrieval_presented: list[tuple[Memory, Memory, str]] = []
    if config is not None:
        try:
            now = timezone_utils.now()
            reader = _derived_reader(config)
            coretrieval_items = reader.items(CO_RETRIEVAL_LENS_NAME, now=now)
            linked_items = [
                item for item in coretrieval_items if item.get("kind") == "linked"
            ][:CO_RETRIEVAL_MAX_LINKED]
            for item in linked_items:
                pair = _coretrieval_pair(item)
                if pair is None:
                    continue
                if not await _coretrieval_still_linked(memory, pair[0], pair[1]):
                    # The link is gone since the batch ran (pruned here, or
                    # unlinked by hand). Do not bump, and do not mark either:
                    # the next batch reclassifies the pair as unlinked and it
                    # can then be offered rather than silently re-linked.
                    coretrieval_skipped_unlinked += 1
                    continue
                if await memory.bump_link_confidence(pair[0], pair[1], delta=0.1):
                    coretrieval_bumped += 1
                reader.mark_surfaced(str(item["key"]), now=now)
            unlinked_items = [
                item for item in coretrieval_items if item.get("kind") == "unlinked"
            ][:CO_RETRIEVAL_PRESENT_MAX]
            for item in unlinked_items:
                pair = _coretrieval_pair(item)
                if pair is None:
                    continue
                if await _coretrieval_still_linked(memory, pair[0], pair[1]):
                    # The batch saw no link up to 48 hours ago, but there is
                    # one now — linked by hand, or by ``consolidation.run()``
                    # earlier in this very handler. Offering a connection that
                    # already exists is noise, so neither present nor mark:
                    # the next batch reclassifies the pair as linked.
                    coretrieval_skipped_linked += 1
                    continue
                key = str(item["key"])
                first = await memory.get_by_id(pair[0])
                second = await memory.get_by_id(pair[1])
                # Mark either way: a pair whose memory is gone was consumed too.
                reader.mark_surfaced(key, now=now)
                if first is not None and second is not None:
                    coretrieval_presented.append((first, second, key))
        except Exception:
            pass

    update_tool_metadata(
        consolidation_replay_events=stats.replay_events,
        consolidation_new_links=stats.link_updates,
        consolidation_coactivation_updates=stats.coactivation_updates,
        consolidation_pruned_links=stats.pruned_links,
        consolidation_link_types=json.dumps(
            {
                "replay": max(
                    0,
                    stats.link_updates
                    - stats.emotion_links
                    - stats.theme_links
                    - stats.cross_category_links,
                ),
                "emotion": stats.emotion_links,
                "theme": stats.theme_links,
                "cross_category": stats.cross_category_links,
            },
            sort_keys=True,
        ),
        notion_created=",".join(created_notion_ids) if created_notion_ids else None,
        notion_confidence=max(created_notion_confidences.values())
        if created_notion_confidences
        else None,
        notion_confidences=json.dumps(created_notion_confidences, sort_keys=True)
        if created_notion_confidences
        else None,
        notion_decayed=",".join(decayed_notion_ids) if decayed_notion_ids else None,
        notion_pruned=",".join(pruned_notion_ids) if pruned_notion_ids else None,
        notion_merged=",".join(merged_notion_ids) if merged_notion_ids else None,
        notion_links_created=notion_links_created or None,
        person_backfilled=_backfilled_count or None,
        dead_links_file_path=dead_links_file_path or None,
        dead_links_notion_ids=dead_links_notion_ids or None,
        ripening_fed_questions=ripening_fed_questions,
        ripening_deposits=ripening_deposits,
        coretrieval_bumped=coretrieval_bumped,
        coretrieval_skipped_unlinked=coretrieval_skipped_unlinked or None,
        coretrieval_skipped_linked=coretrieval_skipped_linked or None,
        coretrieval_presented=(
            json.dumps([key for _first, _second, key in coretrieval_presented])
            if coretrieval_presented
            else None
        ),
    )
    base = (
        f"Consolidation complete. "
        f"Replayed {stats.replay_events} events, "
        f"updated {stats.coactivation_updates} co-activations, "
        f"created {stats.link_updates} links, "
        f"refreshed {stats.refreshed_memories} memories."
    )
    if created_notion_ids:
        base += f" Created {len(created_notion_ids)} notion(s)."
    if decayed_notion_ids:
        base += f" Decayed {len(decayed_notion_ids)} notion(s)."
    if pruned_notion_ids:
        base += f" Pruned {len(pruned_notion_ids)} notion(s)."
    if merged_notion_ids:
        base += f" Merged {len(merged_notion_ids)} duplicate(s)."
    if notion_links_created:
        base += f" Linked {notion_links_created} notion pair(s)."
    if _backfilled_count:
        base += f" Backfilled involved_person_ids for {_backfilled_count} memory(s)."
    if ripening_deposits:
        base += "\nA few resting questions gathered company."
    if dead_links:
        dead_link_lines = []
        for dl in dead_links:
            targets = ", ".join(dl.dead_targets)
            dead_link_lines.append(
                f"  {dl.notion_id}.{dl.meta_key} ({dl.link_type}): {targets}"
            )
        base += f"\nDead links found ({len(dead_links)}):\n" + "\n".join(
            dead_link_lines
        )
    if coretrieval_presented:
        # Before the merge block on purpose: merge asks "is this the same thing",
        # co-retrieval asks "is there a relation" — two different questions (P1 D3).
        coretrieval_lines = [
            f'- [{first.id}] "{_quote_memory(first, 60)}" <-> '
            f'[{second.id}] "{_quote_memory(second, 60)}"'
            for first, second, _key in coretrieval_presented
        ]
        base += (
            "\nSome memories keep surfacing together, unlinked:\n"
            + "\n".join(coretrieval_lines)
            + "\nIf they belong together, link_memories can say how."
            " If not, leaving them apart is fine."
        )
    if not stats.merge_candidates:
        return base

    lines = [base, f"Found {len(stats.merge_candidates)} near-duplicate pair(s):"]
    for candidate in stats.merge_candidates:
        similarity = max(0.0, min(1.0, 1.0 - candidate.distance))
        lines.append(
            f"- {candidate.memory_a_id} <-> {candidate.memory_b_id} "
            f"(similarity: {similarity:.2f})"
        )
        lines.append(f"  A: {candidate.snippet_a}")
        lines.append(f"  B: {candidate.snippet_b}")
    lines.append("")
    lines.append(
        "Review each pair with recall. If one is redundant, use forget to remove it."
    )
    lines.append("If both have value, consider which perspective to keep.")
    return "\n".join(lines)


async def _drop_references(deleted: Memory) -> None:
    """Remove what notions and episodes still hold of a forgotten memory."""
    try:
        get_notion_store().remove_source(deleted.id)
    except Exception:
        logger.warning("Notion cleanup after forget failed", exc_info=True)
    try:
        await get_episodes().forget_text(deleted)
    except Exception:
        logger.warning("Episode cleanup after forget failed", exc_info=True)


async def _handle_forget(memory: MemoryStore, args: dict[str, Any]) -> str:
    """Delete a memory by ID and report a short summary for confirmation."""
    memory_id = args["memory_id"]
    deleted = await memory.delete(memory_id)
    if deleted is None:
        data = f"Memory not found: {memory_id}"
        scaffold = "Double-check the ID. Use recall to search for the memory you're looking for."
        return compose_response(data, scaffold)

    sync = get_workspace_sync()
    sync_note = ""
    if sync is not None and not deleted.is_private:
        try:
            removed = sync.remove_memory(memory_id, deleted.content)
            if removed:
                sync_note = (
                    "\nWorkspace sync: removed matching entries from memory logs."
                )
        except OSError as exc:
            logger.warning("Workspace memory removal failed: %s", exc)

    await _drop_references(deleted)

    age = _call_relative_time(deleted.timestamp)
    snippet = _quote_memory(deleted, 120)
    data = (
        f"Forgot {deleted.id} [{age}]\n"
        f"{snippet}\n"
        f"emotion: {deleted.emotional_trace.primary.value} | "
        f"importance: {deleted.importance}{sync_note}"
    )
    scaffold = _forget_scaffold_for_memory(memory, deleted)
    return compose_response(data, scaffold)


async def _handle_link_memories(memory: MemoryStore, args: dict[str, Any]) -> str:
    """Create bidirectional link between memories."""
    source_id = args["source_id"]
    target_id = args["target_id"]
    link_type = args.get("link_type", "related")
    valid_types = [item.value for item in LinkType]
    if link_type not in valid_types:
        return f"Unknown link type: {link_type}. Use one of: {', '.join(valid_types)}."
    if source_id == target_id:
        return f"Cannot link {source_id} to itself."
    created = await memory.link_memories(source_id, target_id, link_type)
    if created:
        return f"Linked {source_id} ↔ {target_id} (type: {link_type})"
    else:
        return f"Link already exists or memories not found: {source_id} ↔ {target_id}"


def _handle_update_relationship(config: EgoConfig, args: dict[str, Any]) -> str:
    """Update relationship model."""
    person = args["person"]
    original_field = str(args["field"])
    field_name = _FIELD_ALIASES.get(original_field, original_field)
    value = args["value"]
    if original_field == "dominant_tone" and isinstance(value, str):
        value = {value: 1.0}
    relationship_store = _relationship_store(config)
    resolved = relationship_store.resolve_person(person)
    if resolved is not None:
        person = resolved
    try:
        relationship_store.update(person, {field_name: value})
    except ValueError as exc:
        msg = str(exc)
        if "Invalid" in msg and "field" in msg:
            return (
                f"I don't have a sense of '{original_field}' for relationships. "
                f"What I can reflect on: {', '.join(sorted(_FIELD_ALIASES.values()))}."
            )
        return msg
    except TypeError:
        return f"The value for '{original_field}' doesn't quite fit — it may need a different type."
    return f"Updated {person}.{field_name}"


_SELF_FIELD_ALIASES: dict[str, str] = {
    "confidence": "confidence_calibration",
    "goals": "current_goals",
    "values": "discovered_values",
    "narratives": "identity_narratives",
}


def _dedupe_preserving_order(items: list[str]) -> list[str]:
    deduped: list[str] = []
    seen: set[str] = set()
    for item in items:
        if item in seen:
            continue
        seen.add(item)
        deduped.append(item)
    return deduped


def _update_unresolved_questions_from_list(
    store: SelfModelStore,
    value: list[Any],
) -> str:
    log = store.get_question_log()
    known_ids = {str(entry["id"]) for entry in log}
    text_to_id = {
        str(entry["question"]): str(entry["id"])
        for entry in log
        if not bool(entry.get("resolved", False))
    }
    new_ids: list[str] = []
    converted = 0
    for item in value:
        s = str(item)
        if s in known_ids:
            new_ids.append(s)
        elif s in text_to_id:
            new_ids.append(text_to_id[s])
        else:
            new_ids.append(store.add_question(s, importance=3))
            converted += 1

    deduped_ids = _dedupe_preserving_order(new_ids)
    deduped_set = set(deduped_ids)
    old_unresolved = store._data.get("unresolved_questions", [])
    old_ids: list[str] = []
    if isinstance(old_unresolved, list):
        old_ids = [str(qid) for qid in old_unresolved if str(qid) in known_ids]
    removed = [qid for qid in old_ids if qid not in deduped_set]
    for question_id in removed:
        store.resolve_question(question_id)
    store.update({"unresolved_questions": deduped_ids})
    return (
        f"Updated self.unresolved_questions ({converted} converted to tracked "
        f"questions, {len(removed)} resolved)."
    )


def _handle_update_self(config: EgoConfig, args: dict[str, Any]) -> str:
    """Update self model."""
    field_name = _SELF_FIELD_ALIASES.get(args["field"], args["field"])
    value = args["value"]
    store = SelfModelStore(config.data_dir / "self_model.json")

    if field_name == "new_question":
        if not isinstance(value, dict) or not str(value.get("question", "")).strip():
            return 'new_question expects {"question": str, "importance": 1-5}.'
        question = str(value["question"]).strip()
        raw_importance = value.get("importance", 3)
        importance = (
            int(raw_importance) if isinstance(raw_importance, (int, float)) else 3
        )
        person_id: str | None = None
        display_name: str | None = None
        raw_with = value.get("with")
        if isinstance(raw_with, str) and raw_with.strip():
            requested_person = raw_with.strip()
            relationship_store = _relationship_store(config)
            resolved = relationship_store.resolve_person(requested_person)
            person_id = resolved if resolved is not None else requested_person
            rel = relationship_store.get(person_id)
            display_name = rel.name if rel and rel.name else person_id

        lineage: list[str] = []
        supersedes_not_found = ""
        carries_forward = ""
        supersedes = value.get("supersedes")
        if isinstance(supersedes, str) and supersedes.strip():
            old_id = supersedes.strip()
            old_entry = next(
                (entry for entry in store.get_question_log() if entry["id"] == old_id),
                None,
            )
            if old_entry is None:
                supersedes_not_found = (
                    f" (supersedes {old_id} not found — held as a fresh question.)"
                )
            else:
                lineage = list(old_entry.get("lineage", [])) + [old_id]
                if person_id is None:
                    inherited_person = old_entry.get("person_id")
                    if isinstance(inherited_person, str) and inherited_person:
                        person_id = inherited_person
                carries_forward = f" It carries forward {old_id}."

        question_id = store.add_question(
            question,
            importance,
            person_id=person_id,
            lineage=lineage,
        )
        if carries_forward:
            store.resolve_question(str(supersedes).strip())
        clamped = _clamp_question_importance(importance)
        response = f"Holding new question {question_id} (importance: {clamped})."
        response += carries_forward
        if display_name is not None:
            response += f" Held with {display_name}."
        response += supersedes_not_found
        return response

    if field_name == "resolve_question":
        question_id = str(value)
        if store.resolve_question(question_id):
            return f"Resolved question {question_id}."
        return f"Question {question_id} not found or already resolved."

    if field_name == "question_importance":
        if not isinstance(value, dict):
            return "question_importance expects {id, importance}."
        question_id = str(value.get("id", ""))
        if not question_id:
            return "question_importance expects a non-empty id."
        importance = value.get("importance", 3)
        if store.update_question_importance(question_id, int(importance)):
            return f"Updated question importance for {question_id}."
        return f"Question {question_id} not found."

    if field_name == "unresolved_questions" and isinstance(value, list):
        return _update_unresolved_questions_from_list(store, value)

    try:
        store.update({field_name: value})
    except ValueError as exc:
        msg = str(exc)
        if "Invalid" in msg and "field" in msg:
            return (
                f"I don't have a sense of '{field_name}' in my self-model. "
                f"What I can reflect on: {', '.join(sorted(_SELF_FIELD_ALIASES.values()))}."
            )
        return msg
    except TypeError:
        return f"The value for '{field_name}' doesn't quite fit — it may need a different type."
    return f"Updated self.{field_name}"


def _handle_curate_notions(
    args: dict[str, Any],
    notion_store: NotionStore,
    config: EgoConfig | None = None,
) -> str:
    def _compose(data: str) -> str:
        return compose_response(data, SCAFFOLD_CURATE_NOTIONS)

    action = str(args.get("action", "")).strip()

    if action in ("add_meta", "update_meta", "remove_meta"):
        return _handle_curate_notions_meta(action, args, notion_store, config)

    if action == "list":
        notions = sorted(
            notion_store.list_all(),
            key=lambda notion: (
                -notion.confidence,
                -notion.reinforcement_count,
                notion.label,
                notion.id,
            ),
        )
        update_tool_metadata(curate_action=action)
        if not notions:
            return _compose("No notions available.")
        lines = ["Notions:"]
        for notion in notions[:15]:
            person_label = notion.person_id or "-"
            age = _call_relative_time(notion.created)
            meta_parts = ", ".join(
                f"{k}:{v['type']}" for k, v in notion.meta_fields.items()
            )
            meta_str = f" meta=[{meta_parts}]" if meta_parts else ""
            lines.append(
                f'- {notion.id}: "{notion.label}" '
                f"conf={notion.confidence:.2f} reinf={notion.reinforcement_count} "
                f"age={age} person={person_label} related={len(notion.related_notion_ids)}"
                f"{meta_str}"
            )
        return _compose("\n".join(lines))

    notion_id = str(args.get("notion_id", "")).strip()
    if not notion_id:
        return _compose("notion_id is required.")

    if action == "delete":
        if notion_store.delete(notion_id):
            update_tool_metadata(curate_action=action, curate_notion_id=notion_id)
            return _compose(f"Deleted {notion_id}")
        return _compose(f"Notion not found: {notion_id}")

    if action == "merge":
        merge_into = str(args.get("merge_into", "")).strip()
        if not merge_into:
            return _compose("merge_into is required for merge.")
        if merge_into == notion_id:
            return _compose(f"Cannot merge {notion_id} into itself.")
        for required_id in (notion_id, merge_into):
            if notion_store.get_by_id(required_id) is None:
                return _compose(f"Notion not found: {required_id}")
        person_value = args.get("person")
        person: str | None = None
        if isinstance(person_value, str):
            person = person_value.strip()
        merged = notion_store.merge_notions(merge_into, notion_id, person_id=person)
        if merged is None:
            return _compose("Merge failed.")
        update_tool_metadata(curate_action=action, curate_notion_id=notion_id)
        return _compose(f"Merged {notion_id} into {merge_into}")

    if action == "relabel":
        new_label = str(args.get("new_label", "")).strip()
        if not new_label:
            return _compose("new_label is required for relabel.")
        updates: dict[str, Any] = {"label": new_label}
        person_value = args.get("person")
        if isinstance(person_value, str):
            updates["person_id"] = person_value.strip()
        updated_notion = notion_store.update(notion_id, **updates)
        if updated_notion is None:
            return _compose(f"Notion not found: {notion_id}")
        update_tool_metadata(curate_action=action, curate_notion_id=notion_id)
        return _compose(f"Renamed {notion_id} to {new_label}")

    return _compose(f"Unknown action: {action}")


def _handle_curate_notions_meta(
    action: str,
    args: dict[str, Any],
    notion_store: NotionStore,
    config: EgoConfig | None,
) -> str:
    """Handle add_meta, update_meta, remove_meta actions."""

    def _compose(data: str) -> str:
        return compose_response(data, SCAFFOLD_CURATE_NOTIONS)

    notion_id = str(args.get("notion_id", "")).strip()
    meta_key = str(args.get("meta_key", "")).strip()

    if not notion_id:
        return _compose("Error: notion_id is required.")
    if not meta_key:
        return _compose("Error: meta_key is required.")

    notion = notion_store.get_by_id(notion_id)
    if notion is None:
        return _compose(f"Error: notion {notion_id} not found.")

    if action == "add_meta":
        meta_type = str(args.get("meta_type", "")).strip()
        meta_value = args.get("meta_value")
        if not meta_type:
            return _compose("Error: meta_type is required for add_meta.")
        if meta_value is None:
            return _compose("Error: meta_value is required for add_meta.")

        if meta_key in notion.meta_fields:
            return _compose(
                f"Error: meta_field '{meta_key}' already exists. Use update_meta to modify."
            )

        meta_field = _validate_and_build_meta_field(
            meta_type, meta_value, notion_store, config, owner_notion_id=notion_id
        )
        if isinstance(meta_field, str):
            return _compose(meta_field)

        notion.meta_fields[meta_key] = meta_field
        notion_store.update(notion_id, meta_fields=notion.meta_fields)
        update_tool_metadata(curate_action=action, curate_notion_id=notion_id)
        return _compose(f"Added meta_field '{meta_key}' to notion {notion_id}.")

    if action == "update_meta":
        meta_value = args.get("meta_value")
        if meta_value is None:
            return _compose("Error: meta_value is required for update_meta.")

        if meta_key not in notion.meta_fields:
            return _compose(
                f"Error: meta_field '{meta_key}' does not exist. Use add_meta to create."
            )

        existing = notion.meta_fields[meta_key]
        meta_type = existing["type"]
        meta_field = _validate_and_build_meta_field(
            meta_type, meta_value, notion_store, config, owner_notion_id=notion_id
        )
        if isinstance(meta_field, str):
            return _compose(meta_field)

        notion.meta_fields[meta_key] = meta_field
        notion_store.update(notion_id, meta_fields=notion.meta_fields)
        update_tool_metadata(curate_action=action, curate_notion_id=notion_id)
        return _compose(f"Updated meta_field '{meta_key}' on notion {notion_id}.")

    if action == "remove_meta":
        if meta_key not in notion.meta_fields:
            return _compose(f"Error: meta_field '{meta_key}' does not exist.")

        del notion.meta_fields[meta_key]
        notion_store.update(notion_id, meta_fields=notion.meta_fields)
        update_tool_metadata(curate_action=action, curate_notion_id=notion_id)
        return _compose(f"Removed meta_field '{meta_key}' from notion {notion_id}.")

    return _compose(f"Error: unknown action: {action}")


def _resolve_workspace_path(
    workspace_dir: Path,
    meta_value: str,
) -> tuple[Path, str | None]:
    """Resolve a file_path meta_value to a workspace-absolute path.

    Returns (resolved_path, error_string).
    On success error_string is None.
    Rejects absolute paths and parent-traversal outside the workspace.
    """
    candidate = workspace_dir / meta_value
    resolved = candidate.resolve()
    workspace_resolved = workspace_dir.resolve()
    try:
        resolved.relative_to(workspace_resolved)
    except ValueError:
        return resolved, (
            f"Error: file_path '{meta_value}' resolves outside the workspace. "
            "Absolute paths and '..' escapes are not allowed."
        )
    return resolved, None


def _validate_and_build_meta_field(
    meta_type: str,
    meta_value: Any,
    notion_store: NotionStore,
    config: EgoConfig | None,
    *,
    owner_notion_id: str = "",
) -> MetaField | str:
    """Validate meta_value based on type and build a MetaField dict.

    Returns the MetaField on success, or an error string on failure.
    """
    if meta_type == "text":
        if not isinstance(meta_value, str):
            return "Error: meta_value must be a string for text type."
        return {"type": "text", "value": meta_value}

    if meta_type == "file_path":
        if not isinstance(meta_value, str):
            return "Error: meta_value must be a string (path) for file_path type."
        if config is None or config.workspace_dir is None:
            return (
                "Error: EGO_MCP_WORKSPACE_DIR is not configured. "
                "file_path meta_fields require a workspace directory."
            )
        resolved, err = _resolve_workspace_path(config.workspace_dir, meta_value)
        if err is not None:
            return err
        if not meta_value or not resolved.is_file():
            return f"Error: file not found: {meta_value}"
        return {"type": "file_path", "path": meta_value}

    if meta_type == "notion_ids":
        if not isinstance(meta_value, list):
            return (
                "Error: meta_value must be an array of notion_ids for notion_ids type."
            )
        validated_ids: list[str] = []
        for item in meta_value:
            if not isinstance(item, str) or not item.strip():
                return (
                    f"Error: each notion_ids entry must be a non-empty string, "
                    f"got: {item!r}"
                )
            validated_ids.append(item.strip())
        unique_ids = list(dict.fromkeys(validated_ids))
        if owner_notion_id and owner_notion_id in unique_ids:
            return "Error: notion_ids must not reference the owning notion."
        missing = [nid for nid in unique_ids if notion_store.get_by_id(nid) is None]
        if missing:
            return f"Error: notion(s) not found: {', '.join(missing)}"
        return {"type": "notion_ids", "notion_ids": unique_ids}

    return f"Error: unknown meta_type: {meta_type}"


async def _handle_get_episode(
    episodes: EpisodeStore,
    memory: MemoryStore,
    args: dict[str, Any],
) -> str:
    """Get episode details."""
    episode_id = args["episode_id"]
    ep = await episodes.get_by_id(episode_id)
    if ep is None:
        return f"Episode not found: {episode_id}"

    valid_memory_ids: list[str] = []
    missing_count = 0
    for memory_id in ep.memory_ids:
        if await memory.get_by_id(memory_id) is None:
            missing_count += 1
            continue
        valid_memory_ids.append(memory_id)

    if memory.private_ids(ep.memory_ids):
        # A shared episode's summary opens with the text of its memory.
        mark_private_text(ep.summary)
    lines = [
        f"Episode: {ep.id}",
        f"Summary: {ep.summary}",
        f"Memories: {len(valid_memory_ids)}",
        f"Period: {ep.start_time} → {ep.end_time}",
        f"Importance: {ep.importance}",
    ]
    if missing_count:
        lines.append(f"Note: {missing_count} memory(ies) no longer exist.")
    return "\n".join(lines)


async def _handle_create_episode(episodes: EpisodeStore, args: dict[str, Any]) -> str:
    """Create episode from memories."""
    memory_ids = args["memory_ids"]
    summary = args["summary"]
    ep = await episodes.create(memory_ids=memory_ids, summary=summary)
    return f"Created episode {ep.id} with {len(ep.memory_ids)} memories."
