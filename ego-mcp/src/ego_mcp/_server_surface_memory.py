"""Surface handlers for remember/recall tools."""

from __future__ import annotations

import json
import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable

from ego_mcp import timezone_utils
from ego_mcp._memory_queries import find_resurfacing_memories
from ego_mcp._memory_serialization import join_names
from ego_mcp._server_context import (
    _find_related_forgotten_questions,
    _relationship_store,
)
from ego_mcp._server_emotion_formatting import (
    _format_recall_entry,
    _quote_memory,
    _recall_scaffold,
    _relative_time,
)
from ego_mcp._server_param_validation import (
    InvalidParameterError,
    MissingRequiredParameterError,
    format_invalid_parameter_message,
    format_missing_parameter_message,
)
from ego_mcp._server_runtime import (
    get_episodes,
    get_notion_store,
    get_workspace_sync,
    update_tool_metadata,
)
from ego_mcp._server_surface_person import _collect_resonant_persons
from ego_mcp.absence import absence_band, approx_duration_words
from ego_mcp.config import EgoConfig
from ego_mcp.derived.co_retrieval_log import append_co_retrieval
from ego_mcp.desire import DesireEngine
from ego_mcp.desire_satisfaction import SignalEmbeddingCache, infer_desire_satisfaction
from ego_mcp.episode import shared_summary_excerpt
from ego_mcp.interoception import get_body_state
from ego_mcp.memory import MemoryStore
from ego_mcp.notion import (
    explore_neighborhood,
    format_neighborhood,
    update_notion_from_memory,
)
from ego_mcp.ripening import format_shared_question_line
from ego_mcp.scaffolds import (
    SCAFFOLD_RECALL_EXPLORE,
    SCAFFOLD_REMEMBER,
    SCAFFOLD_REMEMBER_INTROSPECTION,
    compose_response,
)
from ego_mcp.self_model import SelfModelStore
from ego_mcp.types import Category, Emotion, Memory, MemorySearchResult

logger = logging.getLogger(__name__)
_REMEMBER_DUPLICATE_PREFIX = "Not saved — very similar memory already exists."
EMOTION_DEFAULTS: dict[str, tuple[float, float, float]] = {
    # emotion: (intensity, valence, arousal)
    "happy": (0.6, 0.6, 0.5),
    "excited": (0.8, 0.7, 0.8),
    "calm": (0.4, 0.3, 0.2),
    "neutral": (0.3, 0.0, 0.3),
    "curious": (0.6, 0.3, 0.6),
    "contemplative": (0.5, 0.1, 0.3),
    "thoughtful": (0.5, 0.1, 0.4),
    "grateful": (0.6, 0.7, 0.4),
    "vulnerable": (0.6, -0.3, 0.5),
    "content": (0.5, 0.5, 0.2),
    "fulfilled": (0.6, 0.6, 0.2),
    "touched": (0.7, 0.5, 0.4),
    "moved": (0.7, 0.5, 0.5),
    "concerned": (0.5, -0.3, 0.5),
    "hopeful": (0.6, 0.4, 0.5),
    "peaceful": (0.4, 0.4, 0.1),
    "love": (0.8, 0.8, 0.4),
    "warm": (0.5, 0.5, 0.3),
    "sad": (0.5, -0.6, 0.2),
    "anxious": (0.7, -0.6, 0.8),
    "angry": (0.8, -0.7, 0.9),
    "frustrated": (0.7, -0.5, 0.7),
    "lonely": (0.6, -0.6, 0.3),
    "afraid": (0.8, -0.8, 0.9),
    "ashamed": (0.6, -0.7, 0.4),
    "bored": (0.3, -0.3, 0.1),
    "nostalgic": (0.5, 0.1, 0.3),
    "contentment": (0.5, 0.5, 0.2),
    "melancholy": (0.5, -0.4, 0.2),
    "surprised": (0.7, 0.1, 0.9),
}
_relative_time_override: Callable[[str, datetime | None], str] | None = None
_get_body_state_override: Callable[[], dict[str, Any]] | None = None
_last_tool_context: dict[str, dict[str, object]] = {}
_ANTICIPATED_AT_PARSE_NOTE = (
    "Note: anticipated_at could not be read as a time — held as a regular memory."
)
_ANTICIPATED_AT_PAST_NOTE = (
    "Note: anticipated_at is already in the past — held as a regular memory."
)
# Listed from the `Emotion` enum rather than `EMOTION_DEFAULTS` so the
# message stays authoritative even if the defaults table drifts.
_EMOTION_REQUIRED_GUIDANCE = (
    "`emotion` has no default — name the feeling this memory carries.",
    "",
    "Allowed values:",
    f"  {' | '.join(emotion.value for emotion in Emotion)}",
    "",
    "Example of a correct call:",
    '  {"content": "...", "emotion": "curious"}',
)
# D7: re-reading history. A memory earns its one line only once enough
# *previous* returns exist and they were not all made in the same mood.
REREAD_MIN_ACCESSES = 3
REREAD_MIN_DISTINCT_MOODS = 2
REREAD_MAX_MOOD_WORDS = 4
# Deliberately process-local and single-slot: suppresses only the immediate
# repeat of the same memory, and is forgotten on restart.
_last_reread_presented_id: str | None = None


def configure_overrides(
    *,
    relative_time: Callable[[str, datetime | None], str] | None = None,
    get_body_state_fn: Callable[[], dict[str, Any]] | None = None,
) -> None:
    """Configure callables used for test-time override injection."""
    global _relative_time_override, _get_body_state_override
    _relative_time_override = relative_time
    _get_body_state_override = get_body_state_fn


def _call_relative_time(timestamp: str, now: datetime | None = None) -> str:
    if _relative_time_override is not None:
        return _relative_time_override(timestamp, now)
    return _relative_time(timestamp, now=now)


def _call_get_body_state() -> dict[str, Any]:
    if _get_body_state_override is not None:
        return _get_body_state_override()
    return get_body_state()


def _set_tool_context(name: str, context: dict[str, object]) -> None:
    _last_tool_context[name] = dict(context)


def pop_tool_context(name: str) -> dict[str, object]:
    return _last_tool_context.pop(name, {})


def _float_or_default(value: Any, default: float) -> float:
    if isinstance(value, (int, float)):
        return float(value)
    return default


def _normalize_tags(raw_tags: Any) -> list[str]:
    if isinstance(raw_tags, str):
        candidates = [raw_tags]
    elif isinstance(raw_tags, list):
        candidates = [item for item in raw_tags if isinstance(item, str)]
    else:
        return []

    tags: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        tag = candidate.strip()
        if not tag or tag in seen:
            continue
        seen.add(tag)
        tags.append(tag)
    return tags


def _normalize_anticipated_at(raw_value: Any) -> tuple[str, str]:
    if not raw_value:
        return "", ""
    if not isinstance(raw_value, str):
        return "", _ANTICIPATED_AT_PARSE_NOTE
    try:
        parsed = datetime.fromisoformat(raw_value)
    except ValueError:
        return "", _ANTICIPATED_AT_PARSE_NOTE
    parsed = timezone_utils.localize(parsed)
    now = timezone_utils.now()
    if parsed <= now:
        return "", _ANTICIPATED_AT_PAST_NOTE
    return parsed.isoformat(), ""


@dataclass
class _RememberInput:
    """The validated arguments of one remember call."""

    content: str
    emotion: str
    secondary: list[str]
    intensity: float
    importance: int
    category: str
    valence: float
    arousal: float
    private: bool
    tags: list[str]
    shared_with: list[str]
    related_memories: list[str]
    satisfies: list[str]
    anticipated_at: str
    anticipation_note: str


def _names(raw: Any) -> list[str]:
    """Read a string or a list of strings, dropping blanks."""
    candidates = [raw] if isinstance(raw, str) else raw if isinstance(raw, list) else []
    return [
        item.strip() for item in candidates if isinstance(item, str) and item.strip()
    ]


def _choice(parameter: str, value: Any, allowed: type[Emotion] | type[Category]) -> str:
    """Return ``value`` as one of ``allowed``; a typo must not become a default."""
    normalized = value.strip().lower() if isinstance(value, str) else value
    values = [item.value for item in allowed]
    if normalized not in values:
        raise InvalidParameterError(
            format_invalid_parameter_message(
                "remember", parameter, value, f"Allowed values: {' | '.join(values)}"
            )
        )
    return str(normalized)


def _unit_value(
    args: dict[str, Any], parameter: str, default: float, low: float, high: float
) -> float:
    value = _float_or_default(args.get(parameter), default)
    if not low <= value <= high:
        raise InvalidParameterError(
            format_invalid_parameter_message(
                "remember", parameter, value, f"Allowed range: {low} to {high}"
            )
        )
    return value


def _parse_remember_args(args: dict[str, Any]) -> _RememberInput:
    raw_emotion = args.get("emotion")
    if not isinstance(raw_emotion, str) or not raw_emotion.strip():
        raise MissingRequiredParameterError(
            format_missing_parameter_message(
                "remember", "emotion", guidance=_EMOTION_REQUIRED_GUIDANCE
            )
        )
    emotion = _choice("emotion", raw_emotion, Emotion)
    intensity, valence, arousal = EMOTION_DEFAULTS.get(emotion, (0.5, 0.0, 0.5))
    try:
        importance = max(1, min(5, int(args.get("importance", 3))))
    except TypeError, ValueError, OverflowError:
        importance = 3
    anticipated_at, anticipation_note = _normalize_anticipated_at(
        args.get("anticipated_at")
    )
    return _RememberInput(
        content=args["content"],
        emotion=emotion,
        secondary=[
            _choice("secondary", item, Emotion)
            for item in _names(args.get("secondary"))
        ],
        intensity=_unit_value(args, "intensity", intensity, 0.0, 1.0),
        importance=importance,
        category=_choice("category", args.get("category") or "daily", Category),
        valence=_unit_value(args, "valence", valence, -1.0, 1.0),
        arousal=_unit_value(args, "arousal", arousal, 0.0, 1.0),
        private=bool(args.get("private", False)),
        tags=_normalize_tags(args.get("tags")),
        shared_with=_names(args.get("shared_with")),
        related_memories=_names(args.get("related_memories")),
        satisfies=_names(args.get("satisfies")),
        anticipated_at=anticipated_at,
        anticipation_note=anticipation_note,
    )


class _FollowUps:
    """Runs the steps that come after a memory is stored.

    The memory exists by then. An error leaving the tool would read as "not
    saved" and invite a second save, so a failed step is logged and named in
    the response instead.
    """

    def __init__(self) -> None:
        self.failed: list[str] = []

    @contextmanager
    def step(self, name: str) -> Iterator[None]:
        try:
            yield
        except Exception:
            logger.warning("remember follow-up failed: %s", name, exc_info=True)
            self.failed.append(name)

    def note(self) -> str:
        if not self.failed:
            return ""
        return (
            f"Note: the memory is saved, but this did not finish: {', '.join(self.failed)}. "
            "Do not save it again."
        )


def _sync_note(memory: Memory) -> str:
    sync = get_workspace_sync()
    if sync is None or memory.is_private:
        return ""
    sync_result = sync.sync_memory(memory)
    if sync_result.latest_monologue_updated:
        return " Synced latest introspection to workspace."
    if sync_result.daily_updated:
        return " Synced to workspace memory logs."
    return ""


def _echo_lines(echoes: list[MemorySearchResult]) -> list[str]:
    """Format up to two memories that resonate with the saved one."""
    openings = ("This echoes something from", "And faintly, something from")
    return [
        f"{opening} [{_call_relative_time(echo.memory.timestamp)}]: "
        f"{_quote_memory(echo.memory, 70)}"
        for opening, echo in zip(openings, echoes)
    ]


def _forgotten_question_lines(memory: MemoryStore, content: str) -> list[str]:
    questions = _find_related_forgotten_questions(memory, content)
    if not questions:
        return []
    question = questions[0]
    age_days = max(0, int(round(float(question.get("age_days", 0.0)))))
    band = str(question.get("band", "dormant"))
    return [
        f'This triggered a forgotten question: "{question["question"]}"',
        f"({band} for {age_days} days, importance: {question['importance']})",
    ]


def _record_shared_interactions(
    config: EgoConfig, mem: Memory, person_ids: list[str]
) -> list[str]:
    """Log the interaction with each person; return lines about a reunion."""
    store = _relationship_store(config)
    now = timezone_utils.now()
    reunion_line = ""
    question_line = ""
    for person in person_ids:
        band, elapsed_days = absence_band(store.raw(person), now)
        store.add_interaction(
            person, mem.timestamp, tone=mem.emotional_trace.primary.value
        )
        if band not in ("quiet", "long"):
            continue
        store.set_reunion_note(person, gap_days=elapsed_days, noted_at=now.isoformat())
        if not reunion_line:
            reunion_line = (
                "A shared moment after a while — "
                f"{approx_duration_words(elapsed_days)} since the last."
            )
        if not question_line:
            question_line = format_shared_question_line(
                SelfModelStore(config.data_dir / "self_model.json"), person
            )
    return [line for line in (reunion_line, question_line) if line]


async def _create_shared_episode(
    config: EgoConfig,
    memory: MemoryStore,
    mem: Memory,
    person_ids: list[str],
    related_memories: list[str],
) -> str:
    """Bundle the memory with its related ones and link the people to it."""
    related_ids = [mem.id]
    for candidate_id in dict.fromkeys(related_memories):
        if await memory.get_by_id(candidate_id) is None:
            logger.warning("Skipping unknown related memory id: %s", candidate_id)
        elif candidate_id != mem.id:
            related_ids.append(candidate_id)

    store = _relationship_store(config)
    display_names = ", ".join(store.get(person).name or person for person in person_ids)
    episode = await get_episodes().create(
        related_ids,
        f"Shared experience with {display_names}: {shared_summary_excerpt(mem.content)}",
    )
    for person in person_ids:
        store.add_shared_episode(person, episode.id)
    return (
        f"Shared episode created: {episode.id} "
        f"({len(episode.memory_ids)} memories, with {display_names})"
    )


def _satisfy_desires(
    params: _RememberInput,
    desire_engine: DesireEngine,
    embed_fn: Callable[[list[str]], list[list[float]]] | None,
    signal_cache: SignalEmbeddingCache | None,
) -> str:
    """Ease the desires this memory speaks to; return a line about it."""
    explicit_success = False
    for desire_id in params.satisfies:
        try:
            desire_engine.satisfy(desire_id, quality=0.5)
            explicit_success = True
        except ValueError:
            logger.warning("Unknown desire in satisfies: %s", desire_id)
    if explicit_success:
        return "Putting this into words eased something."
    catalog = getattr(desire_engine, "catalog", None)
    if embed_fn is None or catalog is None:
        return ""

    inferred = infer_desire_satisfaction(
        params.content,
        params.valence,
        params.intensity,
        catalog,
        embed_fn,
        signal_cache=signal_cache,
    )
    for desire_id, quality in inferred:
        try:
            desire_engine.satisfy(desire_id, quality=quality)
        except ValueError:
            logger.warning("Inferred unknown desire: %s", desire_id)
    return "Something quieted — a little lighter now." if inferred else ""


def _remember_scaffold(params: _RememberInput) -> str:
    scaffold = (
        SCAFFOLD_REMEMBER_INTROSPECTION
        if params.category == Category.INTROSPECTION.value
        else SCAFFOLD_REMEMBER
    )
    if not params.shared_with:
        return scaffold
    return (
        "You recorded a shared experience. Does this change how you understand "
        f"your relationship with them?\n{scaffold}"
    )


def _remember_log_context(
    resurfaced: list[MemorySearchResult], notion_updates: list[tuple[str, str]]
) -> dict[str, object]:
    context: dict[str, object] = {}
    if resurfaced:
        context["resurfaced_memory_id"] = ",".join(
            result.memory.id for result in resurfaced
        )
    for state in ("reinforced", "weakened", "dormant"):
        notion_ids = [
            notion_id for notion_id, updated in notion_updates if updated == state
        ]
        if notion_ids:
            context[f"notion_{state}"] = ",".join(notion_ids)
    confidences = {
        notion_id: notion.confidence
        for notion_id, _state in notion_updates
        if (notion := get_notion_store().get_by_id(notion_id)) is not None
    }
    if confidences:
        context["notion_confidence"] = max(confidences.values())
        context["notion_confidences"] = json.dumps(confidences, sort_keys=True)
    return context


async def _share_memory(
    config: EgoConfig,
    memory: MemoryStore,
    mem: Memory,
    params: _RememberInput,
    follow_ups: _FollowUps,
) -> list[str]:
    """Record who a memory was shared with, in each place that keeps it."""
    store = _relationship_store(config)
    person_ids = list(
        dict.fromkeys(store.resolve_person(name) or name for name in params.shared_with)
    )
    mem.involved_person_ids = person_ids
    update_tool_metadata(involved_person_ids=json.dumps(person_ids))
    with follow_ups.step("recording who was involved"):
        memory._ensure_connected().update(
            ids=[mem.id],
            metadatas=[{"involved_person_ids": join_names(person_ids)}],
        )
    reunion_lines: list[str] = []
    with follow_ups.step("updating the relationship"):
        reunion_lines = _record_shared_interactions(config, mem, person_ids)
    episode_lines: list[str] = []
    with follow_ups.step("creating the shared episode"):
        episode_lines = [
            await _create_shared_episode(
                config, memory, mem, person_ids, params.related_memories
            )
        ]
    return [*episode_lines, *reunion_lines]


async def _handle_remember(
    config: EgoConfig,
    memory: MemoryStore,
    args: dict[str, Any],
    *,
    desire_engine: DesireEngine | None = None,
    embed_fn: Callable[[list[str]], list[list[float]]] | None = None,
    signal_cache: SignalEmbeddingCache | None = None,
) -> str:
    """Save a memory with auto-linking."""
    _set_tool_context("remember", {})
    params = _parse_remember_args(args)
    mem, _num_links, linked_results, duplicate_of = await memory.save_with_auto_link(
        content=params.content,
        emotion=params.emotion,
        secondary=params.secondary,
        intensity=params.intensity,
        importance=params.importance,
        category=params.category,
        valence=params.valence,
        arousal=params.arousal,
        body_state=args.get("body_state") or _call_get_body_state(),
        tags=params.tags,
        private=params.private,
        anticipated_at=params.anticipated_at,
    )
    if mem is None and duplicate_of is not None:
        age = _call_relative_time(duplicate_of.memory.timestamp)
        return compose_response(
            f"{_REMEMBER_DUPLICATE_PREFIX}\n"
            f"Existing ({duplicate_of.memory.id}, {age}): "
            f"{_quote_memory(duplicate_of.memory, 120)}",
            "Is there truly something new here, or is this a repetition?\n"
            "If something has deepened, what changed?",
        )
    if mem is None:
        raise RuntimeError(
            "save_with_auto_link returned no memory without duplicate metadata"
        )

    follow_ups = _FollowUps()
    lines: list[str] = []
    notion_updates: list[tuple[str, str]] = []
    with follow_ups.step("updating notions"):
        notion_updates = update_notion_from_memory(get_notion_store(), mem)
    sync_note = ""
    with follow_ups.step("syncing to the workspace"):
        sync_note = _sync_note(mem)
    resurfaced: list[MemorySearchResult] = []
    with follow_ups.step("looking for resurfacing memories"):
        resurfaced = await find_resurfacing_memories(
            memory,
            mem.content,
            exclude_ids={mem.id},
            # The memory just saved *is* the newest one, so its primary emotion
            # is the current mood by the same definition recall uses.
            access_mood=mem.emotional_trace.primary.value,
        )
    nearest = sorted(linked_results, key=lambda result: result.distance)[:3]
    lines.extend(_echo_lines([*nearest, *resurfaced]))
    with follow_ups.step("checking forgotten questions"):
        lines.extend(_forgotten_question_lines(memory, mem.content))
    if params.shared_with:
        lines.extend(await _share_memory(config, memory, mem, params, follow_ups))
    if desire_engine is not None:
        with follow_ups.step("settling desires"):
            lines.append(
                _satisfy_desires(params, desire_engine, embed_fn, signal_cache)
            )
    with follow_ups.step("collecting telemetry"):
        _set_tool_context("remember", _remember_log_context(resurfaced, notion_updates))

    lines.extend([params.anticipation_note, follow_ups.note()])
    data = "\n".join(
        [f"Saved ({mem.id}).{sync_note}", *(line for line in lines if line)]
    )
    return compose_response(data, _remember_scaffold(params))


async def _handle_recall_explore(
    config: EgoConfig, memory: MemoryStore, args: dict[str, Any]
) -> str:
    """Explore graph neighborhood from a seed notion or memory."""
    seed = str(args.get("seed", "")).strip()
    if not seed:
        return compose_response(
            "seed is required for recall (mode=explore).",
            "Provide a notion_id or memory_id as seed.",
        )
    raw_depth = args.get("depth", 2)
    try:
        depth = max(1, min(4, int(raw_depth)))
    except TypeError, ValueError:
        depth = 2

    neighborhood = await explore_neighborhood(seed, depth, get_notion_store(), memory)
    if neighborhood is None:
        return compose_response(
            f"Seed not found: {seed}",
            "Check the ID. Use recall (mode=search) to find memories or curate_notions(action=list) to see notions.",
        )
    data = format_neighborhood(neighborhood)
    _set_tool_context(
        "recall",
        {
            "mode": "explore",
            "seed_id": seed,
            "seed_type": neighborhood.seed_type,
            "node_count": len(neighborhood.nodes),
            "edge_count": len(neighborhood.edges),
        },
    )
    update_tool_metadata(
        mode="explore",
        seed_id=seed,
        seed_type=neighborhood.seed_type,
        node_count=len(neighborhood.nodes),
        edge_count=len(neighborhood.edges),
    )
    return compose_response(data, SCAFFOLD_RECALL_EXPLORE)


def _collapse_consecutive(moods: list[str]) -> list[str]:
    """Drop repeats that sit next to each other, keeping the order intact."""
    collapsed: list[str] = []
    for mood in moods:
        if not collapsed or collapsed[-1] != mood:
            collapsed.append(mood)
    return collapsed


async def _reread_access_mood(memory: MemoryStore) -> str:
    """Primary emotion of the newest memory — the mood we return in.

    Read from the store's in-memory cache: recall asks on every call, and
    listing the newest memory would deserialize and sort the whole collection
    each time. The cache is empty until this process saves something, and a
    failure here must never cost the recall itself, so the mood degrades to ""
    (which is then excluded from the distinct-mood count).
    """
    try:
        return str(memory.latest_emotion())
    except Exception as exc:  # noqa: BLE001 - mood is strictly optional
        logger.debug("recall could not read the current mood: %s", exc)
        return ""


def _reread_line(results: list[MemorySearchResult]) -> str | None:
    """One line naming a memory we keep coming back to, in changing moods.

    Records only — the moods are listed, never interpreted, and the memory's
    own text is left exactly as it was written.
    """
    global _last_reread_presented_id

    candidates: list[tuple[int, int, Memory, list[str]]] = []
    for result in results:
        if result.is_proust:
            continue
        mem = result.memory
        # The access made moments ago is not yet a "coming back".
        log = list(mem.access_log)[:-1]
        if len(log) < REREAD_MIN_ACCESSES:
            continue
        moods = [
            str(entry.get("mood", ""))
            for entry in log
            if isinstance(entry, dict) and entry.get("mood")
        ]
        distinct = len(set(moods))
        if distinct < REREAD_MIN_DISTINCT_MOODS:
            continue
        candidates.append((distinct, len(log), mem, moods))

    # The marker is rewritten on every recall, not only when a line is shown:
    # the rule is "not twice in a row for the same memory", so a recall that
    # presents nothing has to clear it, otherwise the memory stays suppressed
    # until the process restarts.
    if not candidates:
        _last_reread_presented_id = None
        return None
    candidates.sort(key=lambda item: (-item[0], -item[1]))
    distinct, _log_len, mem, moods = candidates[0]
    if mem.id == _last_reread_presented_id:
        _last_reread_presented_id = None
        return None

    sequence = _collapse_consecutive(moods)
    if len(sequence) > REREAD_MAX_MOOD_WORDS:
        phrase = ", then ".join(sequence[:3]) + ", then others"
    else:
        phrase = ", then ".join(sequence)

    _last_reread_presented_id = mem.id
    update_tool_metadata(reread_presented=mem.id, reread_distinct_moods=distinct)
    return f"You've come back to [{mem.id}] before — {phrase}."


async def _handle_recall(
    config: EgoConfig, memory: MemoryStore, args: dict[str, Any]
) -> str:
    """Recall memories by context."""
    _set_tool_context("recall", {})
    mode = args.get("mode", "search")
    if mode == "explore":
        return await _handle_recall_explore(config, memory, args)
    context = args.get("context")
    if not context:
        return compose_response(
            "context is required for recall (mode=search).",
            "Provide a search context, or use mode=explore with a seed.",
        )
    raw_n_results = args.get("n_results", 3)
    try:
        n_results = min(int(raw_n_results), 10)
    except TypeError, ValueError:
        n_results = 3
    n_results = max(1, n_results)
    emotion_filter = args.get("emotion_filter")
    category_filter = args.get("category_filter")
    date_from = args.get("date_from")
    date_to = args.get("date_to")
    valence_range = args.get("valence_range")
    arousal_range = args.get("arousal_range")
    filters_used = [
        name
        for name, value in (
            ("emotion_filter", emotion_filter),
            ("category_filter", category_filter),
            ("date_from", date_from),
            ("date_to", date_to),
            ("valence_range", valence_range),
            ("arousal_range", arousal_range),
        )
        if value
    ]

    relationship_store: Any = None
    try:
        relationship_store = _relationship_store(config)
    except AttributeError, KeyError:
        pass
    access_mood = await _reread_access_mood(memory)
    results = await memory.recall(
        context,
        n_results=n_results,
        emotion_filter=emotion_filter,
        category_filter=category_filter,
        date_from=date_from,
        date_to=date_to,
        valence_range=valence_range,
        arousal_range=arousal_range,
        relationship_store=relationship_store,
        access_mood=access_mood,
    )

    # P1 D1: record what came back together. Proust hits are involuntary company,
    # not co-retrieval; explicit filters still count — they were returned together.
    try:
        append_co_retrieval(
            config.data_dir,
            [
                result.memory.id
                for result in results
                if not result.is_proust and result.memory.id
            ],
            now=timezone_utils.now(),
        )
    except Exception:
        pass

    # D7: decided for every recall, including the empty one — the suppression
    # marker has to be refreshed even when there is nothing to present.
    reread_line = _reread_line(results)

    total_count = memory.collection_count()
    if not results:
        data = "No related memories found."
    else:
        lines = [f"{len(results)} of ~{total_count} memories (showing top matches):"]
        now = timezone_utils.now()
        for i, result in enumerate(results, 1):
            lines.extend(_format_recall_entry(i, result, now=now).splitlines())

        notion_tags = sorted(
            {
                tag
                for result in results
                for tag in result.memory.tags
                if isinstance(tag, str) and tag.strip()
            }
        )
        recalled_memory_ids = [
            result.memory.id for result in results if result.memory.id
        ]
        notion_store = get_notion_store()
        related_notions = notion_store.search_related(
            source_memory_ids=recalled_memory_ids,
            tags=notion_tags,
            min_tag_match=1,
        )
        if related_notions:
            lines.append("--- notions ---")
            for notion in related_notions[:3]:
                associated = notion_store.get_associated(notion.id, depth=1)
                lines.append(
                    f'"{notion.label}" {notion.emotion_tone.value} '
                    f"confidence: {notion.confidence:.1f}"
                )
                for mkey, mfield in notion.meta_fields.items():
                    if not isinstance(mfield, dict):
                        continue
                    mtype = mfield.get("type", "")
                    if mtype == "text":
                        mval = mfield.get("value", "")
                        if isinstance(mval, str) and len(mval) > 50:
                            mval = mval[:47] + "..."
                        lines.append(f"  [{mkey}] {mval}")
                    elif mtype == "file_path":
                        lines.append(f"  [{mkey}] -> {mfield.get('path', '')}")
                    elif mtype == "notion_ids":
                        mids = mfield.get("notion_ids", [])
                        if isinstance(mids, list):
                            display_ids = mids[:3]
                            ids_str = ", ".join(str(x) for x in display_ids)
                            if len(mids) > 3:
                                ids_str += f" (+{len(mids) - 3})"
                            lines.append(f"  [{mkey}] links: {ids_str}")
                if associated:
                    lines.append(
                        "  → "
                        + ", ".join(
                            f'"{item.label}" confidence: {item.confidence:.1f}'
                            for item in associated[:2]
                        )
                    )
        # D7: after the notions block, before the people — one line if some
        # memory here has been returned to in more than one mood.
        if reread_line:
            lines.append(f"\n{reread_line}")
        # Collect resonant persons from base results (exclude Proust hits)
        resonant_persons: list[Any] = []
        involuntary_persons: list[Any] = []
        try:
            non_proust_results = [r for r in results if not r.is_proust]
            resonant_persons = _collect_resonant_persons(
                non_proust_results, relationship_store
            )
        except AttributeError, KeyError, TypeError:
            pass
        # Collect involuntary persons from dormancy gate
        # Suppress when explicit filter is used (consistent with Proust suppression)
        _explicit_filter_used = bool(
            emotion_filter or category_filter or date_from or date_to
        )
        if not _explicit_filter_used:
            try:
                _meta = memory._last_recall_metadata
                _raw_pids = (
                    _meta.get("involuntary_person_ids", [])
                    if isinstance(_meta, dict)
                    else []
                )
                involuntary_pids: list[str] = (
                    _raw_pids if isinstance(_raw_pids, list) else []
                )
                for pid in involuntary_pids:
                    rel = relationship_store.get(pid)
                    if rel and rel.name:
                        involuntary_persons.append(
                            type(
                                "InvoluntaryPerson",
                                (),
                                {
                                    "person_id": pid,
                                    "name": rel.name,
                                    "surface_type": "involuntary",
                                },
                            )()
                        )
            except AttributeError, KeyError, TypeError:
                pass
        # Append as natural first-person prose, not CRM-style bullet lists
        if resonant_persons:
            names = [rp.name for rp in resonant_persons]
            if len(names) == 1:
                lines.append(f"\nSo, {names[0]} is at the back of my mind too.")
            elif len(names) == 2:
                lines.append(f"\nSo, {names[0]} and {names[1]} came to mind.")
            else:
                last = names[-1]
                others = ", ".join(names[:-1])
                lines.append(f"\nSo, {others} and {last} came to mind.")
        if involuntary_persons:
            for ip in involuntary_persons:
                lines.append(f"\n{ip.name} surfaced on their own.")

        data = "\n".join(lines)

    scaffold = _recall_scaffold(len(results), total_count, filters_used)
    proust_result = next((result for result in results if result.is_proust), None)
    related_person_count = (
        len(resonant_persons) + len(involuntary_persons)
        if "resonant_persons" in dir()
        else 0
    )
    _set_tool_context(
        "recall",
        {
            "fuzzy_recall_count": sum(1 for result in results if result.decay < 0.5),
            "related_person_count": related_person_count,
            "surfaced_person_ids": json.dumps(
                [p.person_id for p in resonant_persons + involuntary_persons]
            )
            if "resonant_persons" in dir()
            else None,
            "resonant_person_ids": json.dumps([p.person_id for p in resonant_persons])
            if "resonant_persons" in dir()
            else None,
            "involuntary_person_ids": json.dumps(
                [p.person_id for p in involuntary_persons]
            )
            if "resonant_persons" in dir()
            else None,
            "proust_triggered": proust_result is not None,
            **(
                {
                    "proust_memory_id": proust_result.memory.id,
                    "proust_memory_decay": proust_result.decay,
                }
                if proust_result is not None
                else {}
            ),
        },
    )
    update_tool_metadata(
        fuzzy_recall_count=sum(1 for result in results if result.decay < 0.5),
        related_person_count=related_person_count,
        surfaced_person_ids=json.dumps(
            [p.person_id for p in resonant_persons + involuntary_persons]
        )
        if "resonant_persons" in dir()
        else None,
        resonant_person_ids=json.dumps([p.person_id for p in resonant_persons])
        if "resonant_persons" in dir()
        else None,
        involuntary_person_ids=json.dumps([p.person_id for p in involuntary_persons])
        if "resonant_persons" in dir()
        else None,
        proust_triggered=proust_result is not None,
        proust_memory_id=(
            proust_result.memory.id if proust_result is not None else None
        ),
        proust_memory_decay=(
            proust_result.decay if proust_result is not None else None
        ),
    )
    return compose_response(data, scaffold)
