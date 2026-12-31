"""Surface handlers for wake/introspection/consider tools."""

from __future__ import annotations

import json
import logging
import random
import sys
from collections.abc import Iterable
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from ego_mcp import timezone_utils
from ego_mcp._best_effort import best_effort
from ego_mcp._log_privacy import mark_memory_text, mark_private_text
from ego_mcp._server_anticipation import anticipation_surface_line
from ego_mcp._server_context import (
    _derive_desire_modulation,
    _derived_reader,
    _fading_important_questions,
    _find_related_forgotten_questions,
    _last_interaction_words,
    _relationship_snapshot,
    _relationship_store,
    _summarize_conversation_tendency,
)
from ego_mcp._server_emotion_formatting import (
    _format_month_emotion_layer,
    _format_recent_emotion_layer,
    _format_week_emotion_layer,
    _quote_memory,
    _tail_quote_for_introspection,
)
from ego_mcp._server_runtime import (
    get_episodes,
    get_impulse_manager,
    get_notion_store,
    get_workspace_sync,
    update_tool_metadata,
)
from ego_mcp._server_surface_person import (
    _active_persons_section,
)
from ego_mcp.absence import absence_band, approx_ago_words, approx_duration_words
from ego_mcp.config import EgoConfig
from ego_mcp.derived import stagnation as stagnation_lens
from ego_mcp.derived.affect import (
    DIRECTION_BRIGHTER,
    DIRECTION_DARKER,
    DIRECTION_LIVELIER,
    DIRECTION_QUIETER,
)
from ego_mcp.derived.affect import LENS_NAME as AFFECT_LENS
from ego_mcp.derived.chapters import LENS_NAME as CHAPTERS_LENS
from ego_mcp.derived.dream import DREAM_PRESENT_PROBABILITY
from ego_mcp.derived.dream import LENS_NAME as DREAM_LENS
from ego_mcp.derived.drift import LENS_NAME as DRIFT_LENS
from ego_mcp.derived.holes import HOLES_KIND_ORDER
from ego_mcp.derived.holes import LENS_NAME as HOLES_LENS
from ego_mcp.derived.recurrence import LENS_NAME as RECURRENCE_LENS
from ego_mcp.derived.recurrence import RECURRENCE_PRESENT_PROBABILITY
from ego_mcp.derived.words import count_words, span_words
from ego_mcp.desire import DesireEngine
from ego_mcp.desire_blend import blend_desires
from ego_mcp.desire_catalog import DesireConfigurationError
from ego_mcp.embers import generate_embers
from ego_mcp.memory import MemoryStore
from ego_mcp.notion import (
    analyze_notion_network,
    format_network_analysis,
    is_conviction,
    meta_suffix,
)
from ego_mcp.proust import find_proust_memory
from ego_mcp.relationship import RelationshipStore
from ego_mcp.relationship_wording import episode_words, history_words, trust_words
from ego_mcp.ripening import (
    build_ripened_question_block,
    format_shared_question_line,
    person_display_name,
    pick_ripened_question,
    shared_open_questions_for_person,
)
from ego_mcp.scaffolds import (
    SCAFFOLD_CONSIDER_THEM,
    SCAFFOLD_INTROSPECT,
    SCAFFOLD_INTROSPECT_NETWORK,
    SCAFFOLD_PAUSE,
    SCAFFOLD_WAKE_UP,
    compose_response,
    render_with_data,
)
from ego_mcp.self_model import QUESTION_ACTIVE_MIN_SALIENCE, SelfModelStore
from ego_mcp.types import Memory, Notion, RelationshipModel


def _pending_reunion_note(store: Any) -> tuple[str, dict[str, Any]] | None:
    candidates: list[tuple[datetime, str, dict[str, Any]]] = []
    raw_data = getattr(store, "_data", {})
    if not isinstance(raw_data, dict):
        return None
    for person_id, raw in raw_data.items():
        if not isinstance(person_id, str) or not isinstance(raw, dict):
            continue
        note = raw.get("reunion_note")
        if not isinstance(note, dict) or note.get("wake_up_shown") is True:
            continue
        noted_at = timezone_utils.parse_iso(note.get("noted_at"))
        if noted_at is None:
            continue
        candidates.append((noted_at, person_id, note))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    _, person_id, note = candidates[0]
    return person_id, note


def _reunion_gap_days(note: dict[str, Any]) -> float:
    try:
        return max(0.0, float(note.get("gap_days", 0.0) or 0.0))
    except TypeError, ValueError:
        return 0.0


def _merge_topic_hints(*topic_groups: list[str]) -> list[str]:
    merged: list[str] = []
    seen: set[str] = set()
    for topic_group in topic_groups:
        for topic in topic_group:
            if topic in seen:
                continue
            seen.add(topic)
            merged.append(topic)
    return merged


def _notion_map() -> dict[str, Notion]:
    try:
        store = get_notion_store()
    except RuntimeError:
        return {}
    return {
        notion.id: notion
        for notion in store.list_all()
        if isinstance(notion, Notion) and notion.id
    }


def _list_notions_safe() -> list[Notion]:
    return list(_notion_map().values())


_logger = logging.getLogger(__name__)

_CONFIDENCE_DROP_THRESHOLD = 0.1


def _detect_weakened_notions(
    current_notions: list[Notion],
    snapshot_path: Path,
) -> list[Notion]:
    """Return notions whose confidence dropped >= threshold since last snapshot.

    Saves the current confidence values for next comparison.
    """
    previous: dict[str, float] = {}
    if snapshot_path.exists():
        try:
            previous = json.loads(snapshot_path.read_text(encoding="utf-8"))
        except json.JSONDecodeError, OSError:
            pass
    if not isinstance(previous, dict):
        previous = {}

    weakened: list[Notion] = []
    for n in current_notions:
        prev_conf = previous.get(n.id)
        if (
            prev_conf is not None
            and prev_conf - n.confidence >= _CONFIDENCE_DROP_THRESHOLD
        ):
            weakened.append(n)

    current_snapshot = {n.id: n.confidence for n in current_notions}
    try:
        snapshot_path.parent.mkdir(parents=True, exist_ok=True)
        snapshot_path.write_text(json.dumps(current_snapshot), encoding="utf-8")
    except OSError:
        _logger.debug("Failed to save notion confidence snapshot", exc_info=True)

    return weakened


def _format_associated_from_map(
    notion: Notion,
    notion_map: dict[str, Notion],
    *,
    limit: int,
) -> str:
    associated = [
        notion_map[related_id]
        for related_id in notion.related_notion_ids
        if related_id in notion_map
    ]
    associated.sort(key=lambda item: (-item.confidence, item.label, item.id))
    if not associated:
        return ""
    return " → " + ", ".join(f'"{item.label}"' for item in associated[:limit])


def _format_question_line(
    item: dict[str, Any],
    relationship_store: Any | None,
) -> str:
    person_id = item.get("person_id")
    if isinstance(person_id, str) and person_id and relationship_store is not None:
        name = person_display_name(relationship_store, person_id)
        return (
            f"- [{item['id']}] {item['question']} "
            f"(importance: {item['importance']}, with {name})"
        )
    return f"- [{item['id']}] {item['question']} (importance: {item['importance']})"


def _catalog_fixed_ids(desire: DesireEngine | None) -> set[str] | None:
    if desire is None:
        return None
    try:
        return set(desire.catalog.fixed_desires)
    except DesireConfigurationError:
        return None


def _filter_desire_scaffold(scaffold: str, desire: DesireEngine | None) -> str:
    fixed_ids = _catalog_fixed_ids(desire)
    if fixed_ids is None or "predictability" in fixed_ids:
        return scaffold

    lines = scaffold.splitlines()
    filtered_lines = [
        line
        for line in lines
        if "consider satisfying predictability" not in line
        and "sense of predictability is being confirmed" not in line
    ]
    return "\n".join(filtered_lines)


# --- derived layer presentation (D0 S8 calling convention) -------------------
#
# Every helper below owns its own ``try/except Exception``: a missing, stale or
# malformed derived file must leave the response exactly as it was.

#: D4 edge cases: with a daily batch the key changes daily, so the same notion
#: is not re-asked about for this many days after a replacement.
DRIFT_PRESENT_COOLDOWN_DAYS = 7.0
#: D4 S2: at most this many landscape lines are replaced per introspect call.
DRIFT_MAX_REPLACEMENTS = 2
#: D3 D2: the "Unconnected density" section is at most this many lines.
HOLES_MAX_LINES = 4
#: D6 D3 / S3: appended to the introspect scaffold while 6b is enabled.
STAGNATION_BRIDGE_LINE = (
    "Some of this might be worth bringing to {companion_name} "
    "rather than turning over alone."
)

_SECONDS_PER_DAY = 86400.0


async def _memory_by_id(memory: MemoryStore, memory_id: Any) -> Memory | None:
    """Fetch a memory referenced by a derived item, or ``None`` if it is gone."""
    if not isinstance(memory_id, str) or not memory_id:
        return None
    return await memory.get_by_id(memory_id)


def _elapsed_days(marked: datetime, now: datetime) -> float:
    """Days between two moments, both pulled into the app timezone."""
    return (
        timezone_utils.localize(now) - timezone_utils.localize(marked)
    ).total_seconds() / _SECONDS_PER_DAY


async def _recurrence_surface_line(
    config: EgoConfig,
    memory: MemoryStore,
    now: datetime,
    rng: Any,
) -> str | None:
    """D1 S2: one calendar echo per day, right after the anticipation line."""
    try:
        reader = _derived_reader(config)
        today = now.date().isoformat()
        items = [
            item
            for item in reader.items(RECURRENCE_LENS, now=now)
            if item.get("on_date") == today
        ]
        if not items:
            return None
        # At most one per day: a second wake_up on the same day stays quiet even
        # when another candidate is still unsurfaced.
        if reader.has_surfaced_with_prefix(f"{RECURRENCE_LENS}:", suffix=f":{today}"):
            return None
        if rng.random() >= RECURRENCE_PRESENT_PROBABILITY:
            return None
        item = items[0]
        recalled = await _memory_by_id(memory, item.get("memory_id"))
        # The mark goes down either way: a deleted target ends the day quietly
        # rather than falling through to the next candidate.
        reader.mark_surfaced(str(item["key"]), now=now)
        if recalled is None:
            return None
        span = span_words(str(item.get("period", "year")), int(item.get("span", 1)))
        update_tool_metadata(
            derived_presented=item["key"],
            recurrence_presented=recalled.id,
            recurrence_period=item.get("period"),
        )
        return f'Around this time {span}: "{_quote_memory(recalled, 120)}"'
    except Exception:
        _logger.debug("Skipped recurrence line", exc_info=True)
        return None


async def _dream_surface_block(
    config: EgoConfig,
    memory: MemoryStore,
    now: datetime,
    rng: Any,
) -> str | None:
    """D2 S2: two distant memories held side by side, no thread named."""
    try:
        reader = _derived_reader(config)
        items = reader.items(DREAM_LENS, now=now)
        # Candidates first, dice second — the same order proust.py uses.
        if not items or rng.random() >= DREAM_PRESENT_PROBABILITY:
            return None
        item = items[0]
        memory_ids = item.get("memory_ids")
        if not isinstance(memory_ids, list) or len(memory_ids) < 2:
            return None
        first = await _memory_by_id(memory, memory_ids[0])
        second = await _memory_by_id(memory, memory_ids[1])
        # Marked even when one side is gone: the dream is spent either way.
        reader.mark_surfaced(str(item["key"]), now=now)
        if first is None or second is None:
            return None
        # Threads are tags the two share; a private memory's tags stay private.
        threads = None if first.is_private or second.is_private else item.get("threads")
        update_tool_metadata(
            derived_presented=item["key"],
            dream_presented=item["key"],
            dream_thread=(
                ",".join(str(thread) for thread in threads)
                if isinstance(threads, list)
                else ""
            ),
        )
        return (
            "A strange dream:\n"
            f'  "{_quote_memory(first, 80)}"\n'
            f'  "{_quote_memory(second, 80)}"\n'
            "They were side by side. Nothing says why."
        )
    except Exception:
        _logger.debug("Skipped dream block", exc_info=True)
        return None


async def _holes_line(
    config: EgoConfig,
    memory: MemoryStore,
    notion_store: Any,
    kind: str,
    item: dict[str, Any],
) -> str | None:
    """D3 D2: one line for one hole, or ``None`` when its target is gone."""
    if kind == "person_unlinked":
        person_id = item.get("person_id")
        if not isinstance(person_id, str) or not person_id:
            return None
        name = person_display_name(_relationship_store(config), person_id)
        return f"  {name} appears in many memories that never connected to anything."
    if kind == "worn_isolated":
        worn = await _memory_by_id(memory, item.get("memory_id"))
        if worn is None:
            return None
        return f'  "{_quote_memory(worn, 60)}" — returned to often, linked to nothing.'
    if kind == "tag_without_notion":
        tag = item.get("tag")
        if not isinstance(tag, str) or not tag:
            return None
        tagged = [m for m in await memory.list_recent(n=sys.maxsize) if tag in m.tags]
        if all(m.is_private for m in tagged):
            mark_private_text(tag)
        return f'  "{tag}" runs through many memories but no notion holds it.'
    if kind == "straddling":
        straddler = await _memory_by_id(memory, item.get("memory_id"))
        if straddler is None:
            return None
        notion_ids = item.get("notion_ids")
        if not isinstance(notion_ids, list) or len(notion_ids) < 2:
            return None
        left = notion_store.get_by_id(str(notion_ids[0]))
        right = notion_store.get_by_id(str(notion_ids[1]))
        if left is None or right is None:
            return None
        return (
            f'  "{_quote_memory(straddler, 60)}"'
            f' stands between "{left.label}" and "{right.label}".'
        )
    return None


async def _format_holes_section(
    config: EgoConfig,
    memory: MemoryStore,
    notion_store: Any,
    now: datetime,
) -> str:
    """D3 S2: the "Unconnected density" section, one line per kind."""
    try:
        items = _derived_reader(config).items(
            HOLES_LENS, now=now, exclude_surfaced=False
        )
        if not items:
            return ""
        lines: list[str] = []
        shown_kinds: list[str] = []
        for kind in HOLES_KIND_ORDER:
            if len(lines) >= HOLES_MAX_LINES:
                break
            item = next(
                (candidate for candidate in items if candidate.get("kind") == kind),
                None,
            )
            if item is None:
                continue
            # A deleted target skips the kind; it never falls through to the
            # second item of the same kind (D3 edge cases).
            line = await _holes_line(config, memory, notion_store, kind, item)
            if line is None:
                continue
            lines.append(line)
            shown_kinds.append(kind)
        if not lines:
            return ""
        update_tool_metadata(holes_presented=json.dumps(shown_kinds))
        return "\nUnconnected density:\n" + "\n".join(lines)
    except Exception:
        _logger.debug("Skipped unconnected density section", exc_info=True)
        return ""


def _drift_replacement_lines(
    config: EgoConfig,
    notions: list[Notion],
    now: datetime,
) -> dict[str, str]:
    """D4 S2: notion id -> the question line that replaces its landscape line."""
    try:
        reader = _derived_reader(config)
        by_notion: dict[str, dict[str, Any]] = {}
        for item in reader.items(DRIFT_LENS, now=now):
            notion_id = item.get("notion_id")
            if isinstance(notion_id, str) and notion_id and notion_id not in by_notion:
                by_notion[notion_id] = item
        if not by_notion:
            return {}

        chosen: list[tuple[Notion, dict[str, Any]]] = []
        # drift first, then stale_conviction; landscape order inside each kind.
        for kind in ("drift", "stale_conviction"):
            for notion in notions:
                if len(chosen) >= DRIFT_MAX_REPLACEMENTS:
                    break
                drift_item = by_notion.get(notion.id)
                if drift_item is None or drift_item.get("kind") != kind:
                    continue
                last = reader.last_surfaced_at(f"{DRIFT_LENS}:{notion.id}:")
                if (
                    last is not None
                    and _elapsed_days(last, now) < DRIFT_PRESENT_COOLDOWN_DAYS
                ):
                    continue
                chosen.append((notion, drift_item))
            if len(chosen) >= DRIFT_MAX_REPLACEMENTS:
                break
        if not chosen:
            return {}

        lines: dict[str, str] = {}
        for notion, item in chosen:
            tail = (
                "is this still true? Its recent ground has shifted."
                if item.get("kind") == "drift"
                else "unrevisited for a while. Still true?"
            )
            lines[notion.id] = (
                f'- "{notion.label}" confidence: {notion.confidence:.1f} — {tail}'
            )
            reader.mark_surfaced(str(item["key"]), now=now)
        update_tool_metadata(
            drift_presented=json.dumps([notion.id for notion, _ in chosen]),
            drift_kinds=json.dumps([str(item.get("kind")) for _, item in chosen]),
        )
        return lines
    except Exception:
        _logger.debug("Skipped drift replacements", exc_info=True)
        return {}


def _boundary_age_days(boundary_week: Any, now: datetime) -> float | None:
    """Days since a chapter boundary week, or ``None`` if it cannot be read."""
    if not isinstance(boundary_week, str) or not boundary_week:
        return None
    try:
        week_start = date.fromisoformat(boundary_week)
    except ValueError:
        return None
    return max(0.0, float((now.date() - week_start).days))


async def _chapter_lines(
    config: EgoConfig,
    memory: MemoryStore,
    now: datetime,
) -> list[str]:
    """D5 S2: a fresh boundary once, otherwise the one-line count."""
    try:
        reader = _derived_reader(config)
        all_items = reader.items(CHAPTERS_LENS, now=now, exclude_surfaced=False)
        if not all_items:
            return []
        fresh = [item for item in all_items if not reader.is_surfaced(str(item["key"]))]
        if fresh:
            # Items come newest first, so the head is the newest unsurfaced one.
            item = fresh[0]
            before = await _memory_by_id(memory, item.get("before_memory_id"))
            after = await _memory_by_id(memory, item.get("after_memory_id"))
            reader.mark_surfaced(str(item["key"]), now=now)
            if before is None or after is None:
                return []
            age_days = _boundary_age_days(item.get("boundary_week"), now)
            if age_days is None:
                return []
            update_tool_metadata(
                derived_presented=item["key"],
                chapter_presented=item["key"],
                chapter_count=len(all_items),
            )
            return [
                "Chapters (unnamed):",
                f"  A turn around {approx_ago_words(age_days)} — "
                f'from "{_quote_memory(before, 60)}"'
                f' toward "{_quote_memory(after, 60)}".',
                "  If it has a name, that's yours to give.",
            ]
        latest_age = _boundary_age_days(all_items[0].get("boundary_week"), now)
        if latest_age is None:
            return []
        update_tool_metadata(chapter_count=len(all_items))
        return [
            f"Chapters (unnamed): {count_words(len(all_items))} turns so far, "
            f"the last one {approx_ago_words(latest_age)}."
        ]
    except Exception:
        _logger.debug("Skipped chapter lines", exc_info=True)
        return []


def _affect_trajectory_line(
    config: EgoConfig,
    person_id: str,
    now: datetime,
) -> str | None:
    """P2 S2: one line for how the shared moments have moved, if they moved."""
    try:
        items = _derived_reader(config).items(
            AFFECT_LENS, now=now, exclude_surfaced=False
        )
        item = next(
            (
                candidate
                for candidate in items
                if candidate.get("person_id") == person_id
            ),
            None,
        )
        if item is None:
            return None
        valence = item.get("valence_direction")
        arousal = item.get("arousal_direction")
        if valence in (DIRECTION_BRIGHTER, DIRECTION_DARKER):
            line = (
                "The shared moments of the last while lean "
                f"{valence} than the ones before."
            )
        elif arousal in (DIRECTION_LIVELIER, DIRECTION_QUIETER):
            line = f"The shared moments of the last while run {arousal} than before."
        else:
            # Both steady: saying "unchanged" every time is the script (P2 D2).
            return None
        update_tool_metadata(
            affect_valence_direction=valence,
            affect_arousal_direction=arousal,
            affect_dv=item.get("dv"),
            affect_da=item.get("da"),
        )
        return line
    except Exception:
        _logger.debug("Skipped affect trajectory line", exc_info=True)
        return None


def _stagnation_bridge_line(config: EgoConfig, now: datetime) -> str | None:
    """D6 S3: point the introspect scaffold back at dialogue while 6b is on."""
    # Read through the module so flipping the flag in derived/stagnation.py is
    # the single line change D6 D3 describes.
    if not stagnation_lens.STAGNATION_MODULATION_ENABLED:
        return None
    try:
        items = _derived_reader(config).items(
            stagnation_lens.LENS_NAME, now=now, exclude_surfaced=False
        )
        if not items:
            return None
        if items[0].get("band") not in (
            stagnation_lens.STAGNATION_BAND_CIRCLING,
            stagnation_lens.STAGNATION_BAND_STUCK,
        ):
            return None
        update_tool_metadata(stagnation_bridge_shown=True)
        return STAGNATION_BRIDGE_LINE
    except Exception:
        _logger.debug("Skipped stagnation bridge line", exc_info=True)
        return None


def _strongest_first(notions: Iterable[Notion]) -> list[Notion]:
    return sorted(
        notions,
        key=lambda notion: (
            -notion.confidence,
            -notion.reinforcement_count,
            notion.label,
        ),
    )


async def _ripened_question_block(
    memory: MemoryStore,
    self_store: SelfModelStore,
    relationships: RelationshipStore,
    now: datetime,
) -> str:
    """The open question that has ripened, or ``""``."""
    ripened = pick_ripened_question(self_store.get_unresolved_questions_with_salience())
    if ripened is None:
        return ""
    with best_effort("the ripened question"):
        return (
            await build_ripened_question_block(
                self_store,
                memory,
                ripened,
                relationship_store=relationships,
                notion_store=get_notion_store(),
                now=now,
            )
            or ""
        )
    return ""


def _current_blend(desire: DesireEngine, levels: dict[str, float]) -> str:
    return blend_desires(
        levels,
        ema_levels=desire.ema_levels,
        catalog=desire.catalog,
        emergent_directions=desire.emergent_directions(),
    )


def _ember_parts(
    config: EgoConfig, desire: DesireEngine, recent: list[Memory]
) -> list[str]:
    """What still glows, and the notions that lost confidence since last time."""
    active_emergent = [
        name
        for name, state in desire._state.items()
        if isinstance(state, dict) and state.get("is_emergent", False)
    ]
    weakened = _detect_weakened_notions(
        _list_notions_safe(), config.data_dir / "notion_confidence_snapshot.json"
    )
    parts: list[str] = []
    embers = generate_embers(recent[:5], active_emergent, weakened)
    if embers:
        parts.append("Embers:\n" + "\n".join(f"  {ember}" for ember in embers))
    if weakened:
        lines = [
            f'  "{notion.label}" conf={notion.confidence:.2f}{meta_suffix(notion)}'
            for notion in weakened[:5]
        ]
        parts.append("Weakened notions:\n" + "\n".join(lines))
    return parts


async def _involuntary_part(
    config: EgoConfig, memory: MemoryStore, recent: list[Memory], now: datetime
) -> str:
    """One involuntary recall: a Proust memory, or else a dream.

    Never both, because two of them are too many for one wake_up.
    """
    recalled = await find_proust_memory(recent[0].content, memory) if recent else None
    if recalled is None:
        return await _dream_surface_block(config, memory, now, random) or ""
    with best_effort("the impulse of the involuntary recall"):
        get_impulse_manager().register_proust_event(recalled)
    return f'Involuntary recall:\n  "{_quote_memory(recalled, 120)}"'


async def _last_introspection_part(memory: MemoryStore) -> str:
    sync = get_workspace_sync()
    if sync is not None:
        text, since = sync.read_latest_monologue()
        if text:
            return (
                f"Last introspection ({since or 'workspace-sync'}):\n"
                f'"{_tail_quote_for_introspection(text)}"'
            )
    latest = await memory.list_recent(n=1, category_filter="introspection")
    if not latest:
        return "No introspection yet."
    quote = mark_memory_text(
        latest[0], _tail_quote_for_introspection(latest[0].content)
    )
    return f'Last introspection ({latest[0].timestamp[:16]}):\n"{quote}"'


def _most_salient_question(self_store: SelfModelStore) -> str:
    active = [
        question
        for question in self_store.get_unresolved_questions_with_salience()
        if float(question.get("salience", 0.0)) > QUESTION_ACTIVE_MIN_SALIENCE
    ]
    if not active:
        return ""
    top = max(active, key=lambda question: float(question.get("salience", 0.0)))
    return f"  [{top['id']}] {top['question']} (importance: {top['importance']})"


def _reunion_parts(
    relationships: RelationshipStore, self_store: SelfModelStore
) -> list[str]:
    """Mention, once, that someone came back after a long gap."""
    pending = _pending_reunion_note(relationships)
    if pending is None:
        return []
    person_id, note = pending
    rel = relationships.get(person_id)
    name = rel.name if rel and rel.name else person_id
    gap_words = approx_duration_words(_reunion_gap_days(note))
    parts = [
        f"Reunited with {name} recently — the first shared moment in {gap_words}.",
        format_shared_question_line(self_store, person_id) or "",
    ]
    relationships.mark_reunion_wake_up_shown(person_id)
    return parts


async def _handle_wake_up(
    config: EgoConfig, memory: MemoryStore, desire: DesireEngine
) -> str:
    """Session start: what lingers, what is open, what pulls, and who is near."""
    now = timezone_utils.now()
    # The emotion layers cover a span of days, however many memories it holds.
    history = await memory.list_recent(n=sys.maxsize)
    recent = history[:30]
    desire.expire_emergent_desires()
    self_store = SelfModelStore(config.data_dir / "self_model.json")
    relationships = _relationship_store(config)

    parts = [_format_recent_emotion_layer(history, now) if recent else ""]
    parts += _ember_parts(config, desire, recent)
    parts.append(await _involuntary_part(config, memory, recent, now))
    parts.append(await _last_introspection_part(memory))
    open_edges = await _ripened_question_block(
        memory, self_store, relationships, now
    ) or _most_salient_question(self_store)
    if open_edges:
        parts.append(f"Open edges:\n{open_edges}")

    # The time channel: the future line and the calendar echo side by side.
    parts.append(await anticipation_surface_line(memory, now))
    parts.append(await _recurrence_surface_line(config, memory, now, random) or "")

    levels = desire.compute_levels_with_modulation()
    parts.append(f"Desire currents: {_current_blend(desire, levels)}")
    parts.append(await _relationship_snapshot(config, memory, config.companion_name))
    with best_effort("the reunion note"):
        parts += _reunion_parts(relationships, self_store)

    active_persons, active_person_ids = _active_persons_section(relationships)
    parts.append(active_persons)
    if active_person_ids:
        update_tool_metadata(active_person_ids=json.dumps(active_person_ids))
    return render_with_data(
        "\n\n".join(part for part in parts if part),
        SCAFFOLD_WAKE_UP,
        config.companion_name,
    )


async def _handle_introspect_network(config: EgoConfig, memory: MemoryStore) -> str:
    """Notion graph topology summary, plus where the memory graph has no form."""
    notion_store = get_notion_store()
    analysis = analyze_notion_network(notion_store)
    data = format_network_analysis(analysis, notion_store)
    holes = await _format_holes_section(
        config, memory, notion_store, timezone_utils.now()
    )
    if holes:
        data += "\n" + holes
    return compose_response(data, SCAFFOLD_INTROSPECT_NETWORK)


def _landscape_lines(config: EgoConfig, now: datetime) -> list[str]:
    """The strongest notions; one whose ground moved is asked, not asserted."""
    notion_map = _notion_map()
    strongest = _strongest_first(
        notion for notion in notion_map.values() if notion.confidence >= 0.7
    )[:5]
    if not strongest:
        return []
    questions = _drift_replacement_lines(config, strongest, now)
    lines = ["Notion landscape:"]
    for notion in strongest:
        # The question stands alone: associations and meta would bury it.
        lines.append(
            questions.get(notion.id)
            or f'- "{notion.label}" confidence: {notion.confidence:.1f}'
            f"{_format_associated_from_map(notion, notion_map, limit=2)}"
            f"{meta_suffix(notion)}"
        )
    return lines


async def _question_lines(
    memory: MemoryStore,
    self_store: SelfModelStore,
    relationships: RelationshipStore,
    recent: list[Memory],
    *,
    coherence: float,
    now: datetime,
) -> list[str]:
    active, resurfacing = self_store.get_visible_questions()
    if active:
        lines = ["Unresolved questions:"]
        lines += [_format_question_line(item, relationships) for item in active]
    else:
        lines = ["No unresolved questions yet."]

    ripened = await _ripened_question_block(memory, self_store, relationships, now)
    # A dormant question returns when coherence is wanted or the latest memory
    # touches it.
    related = bool(recent and resurfacing) and bool(
        _find_related_forgotten_questions(
            memory, recent[0].content, candidates=resurfacing
        )
    )
    if ripened:
        lines += ["", ripened]
    elif resurfacing and (coherence >= 0.6 or related):
        lines += ["", "Resurfacing (you'd almost forgotten):"]
        for item in resurfacing:
            dormant_days = max(0, int(round(float(item.get("age_days", 0.0)))))
            lines.append(
                f"- [{item['id']}] {item['question']} "
                f"(importance: {item['importance']}, dormant {dormant_days} days)"
            )

    if active or resurfacing:
        lines += [
            "",
            "To resolve a question: "
            'update_self(field="resolve_question", value="<question_id>")',
        ]
    lines.append(
        'To hold a new question: update_self(field="new_question", '
        'value={"question": ..., "importance": 1-5})'
    )
    return lines


async def _recent_episode_lines(memory: MemoryStore, now: datetime) -> list[str]:
    cutoff = now - timedelta(days=14)
    lines: list[str] = []
    for episode in await get_episodes().list_episodes(limit=10):
        started = timezone_utils.parse_iso(episode.start_time)
        if started is None or started < cutoff:
            continue
        summary = episode.summary[:80]
        if memory.private_ids(episode.memory_ids):
            mark_private_text(summary)
        lines.append(f"- [{episode.id}] {summary} ({len(episode.memory_ids)} memories)")
    return ["Recent episodes:", *lines[:3]] if lines else []


def _self_model_line(self_store: SelfModelStore) -> str:
    model = self_store.get()
    goals = ", ".join(model.current_goals[:2]) or "none"
    line = f"Self model: confidence={model.confidence_calibration:.2f}, goals={goals}"
    if model.last_updated:
        line += f", last_updated={model.last_updated[:10]}"
    return line


def _desire_trend_lines(
    levels: dict[str, float], baseline: dict[str, float]
) -> list[str]:
    """The one or two desires furthest from their moving average."""
    if not levels:
        return []
    deltas = [
        (name, float(levels.get(name, 0.0)) - average)
        for name, average in baseline.items()
    ]
    deltas.sort(key=lambda item: abs(item[1]), reverse=True)
    lines = [
        f"- {name}: {'rising' if delta > 0 else 'settling'} "
        f"({delta:+.2f} from baseline)"
        for name, delta in deltas[:2]
        if abs(delta) > 0.1
    ]
    return ["Desire trend:", *lines] if lines else []


async def _handle_introspect(
    config: EgoConfig,
    memory: MemoryStore,
    desire: DesireEngine,
    args: dict[str, Any] | None = None,
) -> str:
    """Introspection materials: week/month layers, notions, questions, episodes."""
    if (args or {}).get("focus", "default") == "network":
        return await _handle_introspect_network(config, memory)
    now = timezone_utils.now()
    # The emotion layers cover a span of days, however many memories it holds.
    history = await memory.list_recent(n=sys.maxsize)
    recent = history[:30]
    self_store = SelfModelStore(config.data_dir / "self_model.json")
    relationships = _relationship_store(config)

    (
        context_boosts,
        emotional_modulation,
        prediction_error,
    ) = await _derive_desire_modulation(
        memory,
        fading_important_questions=_fading_important_questions(
            memory, store=self_store
        ),
        recent_memories=recent,
    )
    levels = desire.compute_levels_with_modulation(
        context_boosts=context_boosts,
        emotional_modulation=emotional_modulation,
        prediction_error=prediction_error,
    )
    desire_summary = _current_blend(desire, levels)

    # Week and month only; attune covers the last three days.
    lines = [
        _format_week_emotion_layer(history, now),
        _format_month_emotion_layer(history, now),
        *_landscape_lines(config, now),
        *await _question_lines(
            memory,
            self_store,
            relationships,
            recent,
            coherence=float(levels.get("cognitive_coherence", 0.0)),
            now=now,
        ),
    ]
    with best_effort("the recent episodes"):
        lines += await _recent_episode_lines(memory, now)
    lines += await _chapter_lines(config, memory, now)
    lines.append(_self_model_line(self_store))
    lines += _desire_trend_lines(levels, desire.ema_levels)
    lines.append(f"\nDesire currents: {desire_summary}")
    lines.append(await _relationship_snapshot(config, memory, config.companion_name))

    active_persons, active_person_ids = _active_persons_section(relationships)
    if active_persons:
        lines.append(active_persons)
    if active_person_ids:
        update_tool_metadata(active_person_ids=json.dumps(active_person_ids))

    scaffold = _filter_desire_scaffold(SCAFFOLD_INTROSPECT, desire)
    bridge_line = _stagnation_bridge_line(config, now)
    if bridge_line:
        scaffold = f"{scaffold}\n{bridge_line}"
    return render_with_data("\n".join(lines), scaffold, config.companion_name)


def _relationship_words(
    person: str,
    rel: RelationshipModel,
    preferred_topics: list[str],
    sensitive_topics: list[str],
    now: datetime,
) -> str:
    words = [
        f"{person}: {trust_words(rel.trust_level)}; "
        f"{history_words(rel.first_interaction, rel.total_interactions, now)}"
    ]
    if rel.shared_episode_ids:
        words.append(episode_words(len(rel.shared_episode_ids)))
    if preferred_topics:
        words.append(f"preferred_topics={','.join(preferred_topics[:2])}")
    if sensitive_topics:
        words.append(f"sensitive_topics={','.join(sensitive_topics[:2])}")
    last_shared = _last_interaction_words(rel.last_interaction, now)
    if last_shared:
        words.append(f"last shared moment {last_shared}")
    if rel.emotional_baseline:
        tone = max(rel.emotional_baseline.items(), key=lambda item: item[1])[0]
        words.append(f"baseline_tone={tone}")
    return ", ".join(words)


def _impression_lines(person: str) -> list[str]:
    impressions = _strongest_first(
        notion for notion in _list_notions_safe() if notion.person_id == person
    )[:3]
    if not impressions:
        return []
    return [
        f"Impressions of {person}:",
        *(
            f'  - "{notion.label}" confidence: {notion.confidence:.1f}'
            f"{meta_suffix(notion)}"
            for notion in impressions
        ),
    ]


async def _handle_consider_them(
    config: EgoConfig,
    memory: MemoryStore,
    args: dict[str, Any],
    desire: DesireEngine | None = None,
) -> str:
    """ToM: relationship summary + scaffold."""
    store = _relationship_store(config)
    asked_for = args.get("person", config.companion_name)
    person = store.resolve_person(asked_for) or asked_for
    rel = store.get(person)
    name = rel.name if rel and rel.name else person
    now = timezone_utils.now()
    (
        frequency,
        dominant_tone,
        inferred_preferred,
        inferred_sensitive,
    ) = await _summarize_conversation_tendency(memory, person)

    lines = [
        _relationship_words(
            person,
            rel,
            _merge_topic_hints(rel.preferred_topics, inferred_preferred),
            _merge_topic_hints(rel.sensitive_topics, inferred_sensitive),
            now,
        ),
        f"Recent dialog tendency: {frequency}, observed_tone={dominant_tone}",
    ]
    recent_moods = rel.recent_mood_trajectory[-3:]
    if recent_moods:
        moods = " > ".join(
            str(item.get("mood", "unknown"))
            for item in recent_moods
            if isinstance(item, dict)
        )
        lines.append(f"Recent mood trajectory: {moods}")
    band, elapsed_days = absence_band(store.raw(person), now)
    if band in ("quiet", "long"):
        lines.append(
            f"It's been {approx_duration_words(elapsed_days)} "
            f"since you last shared something with {name}.\n"
            "They may have changed in that time. What would you want to ask first?"
        )
    affect_line = _affect_trajectory_line(config, person, now)
    if affect_line:
        lines.append(affect_line)
    held_questions = shared_open_questions_for_person(
        SelfModelStore(config.data_dir / "self_model.json"), person, limit=2
    )
    if held_questions:
        lines.append(f"Held together with {name}:")
        lines += [f"- [{held['id']}] {held['question']}" for held in held_questions]
    lines += _impression_lines(person)

    update_tool_metadata(
        person_id=person,
        trust_level=rel.trust_level,
        total_interactions=rel.total_interactions,
        shared_episodes_count=len(rel.shared_episode_ids),
    )
    return render_with_data(
        "\n".join(lines),
        _filter_desire_scaffold(SCAFFOLD_CONSIDER_THEM, desire),
        config.companion_name,
    )


def _handle_pause() -> str:
    """Authenticity check with consistent data+scaffold format."""
    lines = ["Self-check triggered."]
    convictions = _strongest_first(filter(is_conviction, _list_notions_safe()))
    if convictions:
        lines.append("Your convictions:")
        lines += [
            f'- "{notion.label}"{meta_suffix(notion)}' for notion in convictions[:5]
        ]
    return compose_response("\n".join(lines), SCAFFOLD_PAUSE)
