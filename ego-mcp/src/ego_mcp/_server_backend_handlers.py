"""Backend tool handlers."""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path
from typing import Any

from ego_mcp._log_privacy import mark_private_text
from ego_mcp._server_context import _relationship_store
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
from ego_mcp.episode import EpisodeStore
from ego_mcp.memory import MemoryStore
from ego_mcp.notion import (
    NotionStore,
    meta_suffix,
)
from ego_mcp.preciousness import (
    PRECIOUS_ACCESS_MIN,
    PRECIOUS_IMPORTANCE_MAX,
    PRECIOUS_INTENSITY_MIN,
    is_precious,
)
from ego_mcp.relationship import RelationshipStore
from ego_mcp.scaffolds import (
    SCAFFOLD_CURATE_NOTIONS,
    compose_response,
)
from ego_mcp.self_model import SelfModelStore, _clamp_question_importance
from ego_mcp.types import LinkType, Memory, MetaField, Notion

logger = logging.getLogger(__name__)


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

    age = _relative_time(deleted.timestamp)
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


def _hold_new_question(config: EgoConfig, store: SelfModelStore, value: Any) -> str:
    """Hold a question, with whom it is shared and which one it replaces."""
    if not isinstance(value, dict) or not str(value.get("question", "")).strip():
        return 'new_question expects {"question": str, "importance": 1-5}.'
    raw_importance = value.get("importance", 3)
    importance = int(raw_importance) if isinstance(raw_importance, (int, float)) else 3
    notes: list[str] = []

    replaced_id = ""
    replaced: dict[str, Any] | None = None
    if isinstance(value.get("supersedes"), str):
        replaced_id = value["supersedes"].strip()
    if replaced_id:
        replaced = next(
            (entry for entry in store.get_question_log() if entry["id"] == replaced_id),
            None,
        )
    if replaced is not None:
        notes.append(f" It carries forward {replaced_id}.")

    person_id: str | None = None
    asked_with = value.get("with")
    if isinstance(asked_with, str) and asked_with.strip():
        relationships = _relationship_store(config)
        asked_with = asked_with.strip()
        person_id = relationships.resolve_person(asked_with) or asked_with
        rel = relationships.get(person_id)
        notes.append(f" Held with {rel.name if rel and rel.name else person_id}.")
    elif replaced is not None and isinstance(replaced.get("person_id"), str):
        person_id = replaced["person_id"] or None

    if replaced_id and replaced is None:
        notes.append(
            f" (supersedes {replaced_id} not found — held as a fresh question.)"
        )

    question_id = store.add_question(
        str(value["question"]).strip(),
        importance,
        person_id=person_id,
        lineage=[*replaced.get("lineage", []), replaced_id] if replaced else [],
    )
    if replaced is not None:
        store.resolve_question(replaced_id)
    clamped = _clamp_question_importance(importance)
    return f"Holding new question {question_id} (importance: {clamped})." + "".join(
        notes
    )


def _resolve_question(store: SelfModelStore, value: Any) -> str:
    if store.resolve_question(str(value)):
        return f"Resolved question {value}."
    return f"Question {value} not found or already resolved."


def _change_question_importance(store: SelfModelStore, value: Any) -> str:
    if not isinstance(value, dict):
        return "question_importance expects {id, importance}."
    question_id = str(value.get("id", ""))
    if not question_id:
        return "question_importance expects a non-empty id."
    if store.update_question_importance(question_id, int(value.get("importance", 3))):
        return f"Updated question importance for {question_id}."
    return f"Question {question_id} not found."


def _handle_update_self(config: EgoConfig, args: dict[str, Any]) -> str:
    """Update self model."""
    field_name = _SELF_FIELD_ALIASES.get(args["field"], args["field"])
    value = args["value"]
    store = SelfModelStore(config.data_dir / "self_model.json")

    if field_name == "new_question":
        return _hold_new_question(config, store, value)
    if field_name == "resolve_question":
        return _resolve_question(store, value)
    if field_name == "question_importance":
        return _change_question_importance(store, value)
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


def _list_notions(notion_store: NotionStore) -> str:
    notions = sorted(
        notion_store.list_all(),
        key=lambda notion: (
            -notion.confidence,
            -notion.reinforcement_count,
            notion.label,
            notion.id,
        ),
    )
    update_tool_metadata(curate_action="list")
    if not notions:
        return "No notions available."
    lines = ["Notions:"]
    for notion in notions[:15]:
        lines.append(
            f'- {notion.id}: "{notion.label}" '
            f"conf={notion.confidence:.2f} reinf={notion.reinforcement_count} "
            f"age={_relative_time(notion.created)} person={notion.person_id or '-'} "
            f"related={len(notion.related_notion_ids)}{meta_suffix(notion)}"
        )
    return "\n".join(lines)


def _delete_notion(
    notion_store: NotionStore, notion_id: str, _args: dict[str, Any]
) -> str:
    if not notion_store.delete(notion_id):
        return f"Notion not found: {notion_id}"
    update_tool_metadata(curate_action="delete", curate_notion_id=notion_id)
    return f"Deleted {notion_id}"


def _merge_notion(
    notion_store: NotionStore, notion_id: str, args: dict[str, Any]
) -> str:
    merge_into = str(args.get("merge_into", "")).strip()
    if not merge_into:
        return "merge_into is required for merge."
    if merge_into == notion_id:
        return f"Cannot merge {notion_id} into itself."
    for required_id in (notion_id, merge_into):
        if notion_store.get_by_id(required_id) is None:
            return f"Notion not found: {required_id}"
    person = args.get("person")
    merged = notion_store.merge_notions(
        merge_into,
        notion_id,
        person_id=person.strip() if isinstance(person, str) else None,
    )
    if merged is None:
        return "Merge failed."
    update_tool_metadata(curate_action="merge", curate_notion_id=notion_id)
    return f"Merged {notion_id} into {merge_into}"


def _relabel_notion(
    notion_store: NotionStore, notion_id: str, args: dict[str, Any]
) -> str:
    new_label = str(args.get("new_label", "")).strip()
    if not new_label:
        return "new_label is required for relabel."
    updates: dict[str, Any] = {"label": new_label}
    if isinstance(args.get("person"), str):
        updates["person_id"] = args["person"].strip()
    if notion_store.update(notion_id, **updates) is None:
        return f"Notion not found: {notion_id}"
    update_tool_metadata(curate_action="relabel", curate_notion_id=notion_id)
    return f"Renamed {notion_id} to {new_label}"


_NOTION_ACTIONS: dict[str, Callable[[NotionStore, str, dict[str, Any]], str]] = {
    "delete": _delete_notion,
    "merge": _merge_notion,
    "relabel": _relabel_notion,
}


def _curate_notions(
    args: dict[str, Any], notion_store: NotionStore, config: EgoConfig | None
) -> str:
    action = str(args.get("action", "")).strip()
    if action in ("add_meta", "update_meta", "remove_meta"):
        return _curate_notion_meta(action, args, notion_store, config)
    if action == "list":
        return _list_notions(notion_store)
    notion_id = str(args.get("notion_id", "")).strip()
    if not notion_id:
        return "notion_id is required."
    handler = _NOTION_ACTIONS.get(action)
    if handler is None:
        return f"Unknown action: {action}"
    return handler(notion_store, notion_id, args)


def _handle_curate_notions(
    args: dict[str, Any],
    notion_store: NotionStore,
    config: EgoConfig | None = None,
) -> str:
    """List, merge, relabel or delete notions, or edit their meta fields."""
    return compose_response(
        _curate_notions(args, notion_store, config), SCAFFOLD_CURATE_NOTIONS
    )


def _curate_notion_meta(
    action: str,
    args: dict[str, Any],
    notion_store: NotionStore,
    config: EgoConfig | None,
) -> str:
    """Add, update or remove one meta field of a notion."""
    notion_id = str(args.get("notion_id", "")).strip()
    meta_key = str(args.get("meta_key", "")).strip()
    if not notion_id:
        return "Error: notion_id is required."
    if not meta_key:
        return "Error: meta_key is required."
    notion = notion_store.get_by_id(notion_id)
    if notion is None:
        return f"Error: notion {notion_id} not found."

    if action == "remove_meta":
        if meta_key not in notion.meta_fields:
            return f"Error: meta_field '{meta_key}' does not exist."
        del notion.meta_fields[meta_key]
        done = f"Removed meta_field '{meta_key}' from notion {notion_id}."
    else:
        meta_field = _requested_meta_field(action, args, notion, notion_store, config)
        if isinstance(meta_field, str):
            return meta_field
        notion.meta_fields[meta_key] = meta_field
        done = (
            f"Added meta_field '{meta_key}' to notion {notion_id}."
            if action == "add_meta"
            else f"Updated meta_field '{meta_key}' on notion {notion_id}."
        )

    notion_store.update(notion_id, meta_fields=notion.meta_fields)
    update_tool_metadata(curate_action=action, curate_notion_id=notion_id)
    return done


def _requested_meta_field(
    action: str,
    args: dict[str, Any],
    notion: Notion,
    notion_store: NotionStore,
    config: EgoConfig | None,
) -> MetaField | str:
    """Build the field that add_meta or update_meta asks for, or say what is wrong."""
    meta_key = str(args["meta_key"]).strip()
    meta_type = str(args.get("meta_type", "")).strip()
    if action == "add_meta" and not meta_type:
        return "Error: meta_type is required for add_meta."
    if args.get("meta_value") is None:
        return f"Error: meta_value is required for {action}."
    existing = notion.meta_fields.get(meta_key)
    if action == "add_meta" and existing is not None:
        return (
            f"Error: meta_field '{meta_key}' already exists. Use update_meta to modify."
        )
    if action == "update_meta":
        if existing is None:
            return f"Error: meta_field '{meta_key}' does not exist. Use add_meta to create."
        meta_type = existing["type"]
    return _validate_and_build_meta_field(
        meta_type,
        args["meta_value"],
        notion_store,
        config,
        owner_notion_id=notion.id,
    )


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
