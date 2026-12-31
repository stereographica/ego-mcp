"""Surface handler for the attune tool."""

from __future__ import annotations

import json
import random
import sys
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from ego_mcp import timezone_utils
from ego_mcp._best_effort import best_effort
from ego_mcp._log_privacy import mark_private_text
from ego_mcp._server_anticipation import anticipation_surface_line
from ego_mcp._server_context import (
    _derive_desire_modulation,
    _derived_reader,
    _fading_important_questions,
    _relationship_store,
)
from ego_mcp._server_emotion_formatting import (
    _format_recent_emotion_layer,
)
from ego_mcp._server_runtime import (
    get_impulse_manager,
    get_notion_store,
    update_tool_metadata,
)
from ego_mcp._server_surface_person import (
    _active_persons_section,
)
from ego_mcp.absence import (
    ABSENCE_SOCIAL_THIRST_BOOST,
    absence_band,
    approx_duration_words,
)
from ego_mcp.config import EgoConfig
from ego_mcp.current_interest import derive_current_interests
from ego_mcp.derived import stagnation as stagnation_lens
from ego_mcp.desire import (
    CURIOSITY_TONUS_BOOST,
    DesireEngine,
    detect_curious_tonus,
    generate_emergent_from_recent_memories,
)
from ego_mcp.desire_blend import blend_desires
from ego_mcp.interoception import get_body_state
from ego_mcp.memory import MemoryStore
from ego_mcp.relationship import RelationshipStore
from ego_mcp.relationship_wording import history_words, trust_words
from ego_mcp.ripening import should_show_ripening_presence
from ego_mcp.scaffolds import SCAFFOLD_ATTUNE, compose_response, render
from ego_mcp.self_model import SelfModelStore
from ego_mcp.types import Memory, Notion


def _list_notions_safe() -> list[Notion]:
    try:
        store = get_notion_store()
    except RuntimeError:
        return []
    return [
        notion
        for notion in store.list_all()
        if isinstance(notion, Notion) and notion.id
    ]


def _as_number(value: Any) -> float | None:
    """Return a telemetry-safe number, or ``None`` for anything else.

    ``None`` components are dropped by ``update_tool_metadata``, which is how a
    missing stagnation component stays out of the log entirely (D6 D2).
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value)


def _shift(levels: dict[str, float], name: str, amount: float) -> bool:
    """Move one desire level within 0..1; False when the desire is not in use."""
    if name not in levels:
        return False
    levels[name] = round(min(1.0, max(0.0, levels[name] + amount)), 3)
    return True


@dataclass
class _Stagnation:
    """The stagnation lens reading, for telemetry and desire modulation."""

    band: str | None = None
    score: float | None = None
    components: dict[str, Any] = field(default_factory=dict)


def _read_stagnation(config: EgoConfig, now: datetime) -> _Stagnation:
    items = _derived_reader(config).items(
        stagnation_lens.LENS_NAME, now=now, exclude_surfaced=False
    )
    if not items:
        return _Stagnation()
    band = items[0].get("band")
    components = items[0].get("components")
    return _Stagnation(
        band=band if isinstance(band, str) else None,
        score=_as_number(items[0].get("score")),
        components=components if isinstance(components, dict) else {},
    )


async def _desire_levels(
    config: EgoConfig,
    memory: MemoryStore,
    desire: DesireEngine,
    self_store: SelfModelStore,
    recent: list[Memory],
) -> dict[str, float]:
    """Compute the desire levels, moved by questions, memories and impulses."""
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
    get_impulse_manager().consume_event()
    for name, amount in get_impulse_manager().consume_boosts().items():
        _shift(levels, name, amount)
    return levels


def _apply_time_of_day(levels: dict[str, float], phase: object) -> None:
    if phase == "late_night":
        _shift(levels, "cognitive_coherence", 0.1)
        _shift(levels, "social_thirst", -0.1)
    elif phase == "morning":
        _shift(levels, "curiosity", 0.05)


def _absence_line(relationships: RelationshipStore, person: str, days: float) -> str:
    rel = relationships.get(person)
    name = rel.name if rel and rel.name else person
    return f"It's been quieter than usual with {name} — {approx_duration_words(days)}."


def _person_line(relationships: RelationshipStore, person: str, now: datetime) -> str:
    rel = relationships.get(person)
    if not rel or not rel.name:
        return ""
    return (
        f"Regarding {rel.name}: {trust_words(rel.trust_level)}; "
        f"{history_words(rel.first_interaction, rel.total_interactions, now)}."
    )


def _interests_line(interests: list[dict[str, str]], recent: list[Memory]) -> str:
    topics = [item["topic"] for item in interests[:3]]
    public_tags = {t.strip() for m in recent if not m.is_private for t in m.tags}
    private_tags = {t.strip() for m in recent if m.is_private for t in m.tags}
    for topic in topics:
        if topic in private_tags - public_tags:
            mark_private_text(topic)
    return "Current interests: " + ", ".join(topics)


async def _handle_attune(
    config: EgoConfig, memory: MemoryStore, args: dict[str, Any], desire: DesireEngine
) -> str:
    """Unified emotional awareness: texture + desires + interests + body sense."""
    now = timezone_utils.now()
    relationships = _relationship_store(config)
    asked_for = args.get("person", config.companion_name)
    person = relationships.resolve_person(asked_for) or asked_for

    # The emotion layer covers a span of days, however many memories it holds.
    history = await memory.list_recent(n=sys.maxsize)
    recent = history[:30]

    # Desires that recent memories and notions give rise to
    expired_emergent = desire.expire_emergent_desires()
    from_memories = generate_emergent_from_recent_memories(desire, recent)
    created_emergent = [from_memories] if from_memories is not None else []
    notions = _list_notions_safe()
    created_emergent.extend(desire.generate_emergent_desires(notions))

    self_store = SelfModelStore(config.data_dir / "self_model.json")
    ripening = should_show_ripening_presence(
        self_store.get_unresolved_questions_with_salience(), random
    )

    # Desire levels, then everything that moves them
    levels = await _desire_levels(config, memory, desire, self_store, recent)
    phase = get_body_state().get("time_phase", "unknown")
    _apply_time_of_day(levels, phase)
    curiosity_boosted = detect_curious_tonus(recent) and _shift(
        levels, "curiosity", CURIOSITY_TONUS_BOOST
    )

    absence_line = ""
    absence: str | None = None
    absence_boosted = False
    with best_effort("the absence line"):
        absence, days = absence_band(relationships.raw(person), now)
        if absence in ("quiet", "long"):
            absence_line = _absence_line(relationships, person, days)
        absence_boosted = absence == "long" and _shift(
            levels, "social_thirst", ABSENCE_SOCIAL_THIRST_BOOST
        )

    # The response never names the stagnation band; it is telemetry, and it
    # moves desires once the modulation is enabled.
    stagnation = _Stagnation()
    stagnation_boosted = False
    with best_effort("the stagnation reading"):
        stagnation = _read_stagnation(config, now)
        if (
            stagnation_lens.STAGNATION_MODULATION_ENABLED
            and stagnation.band == stagnation_lens.STAGNATION_BAND_STUCK
        ):
            stagnation_boosted = _shift(
                levels, "social_thirst", stagnation_lens.STAGNATION_SOCIAL_THIRST_BOOST
            )
            _shift(levels, "expression", stagnation_lens.STAGNATION_EXPRESSION_BOOST)

    desire_text = blend_desires(
        levels,
        ema_levels=desire.ema_levels,
        catalog=desire.catalog,
        emergent_directions=desire.emergent_directions(),
    )
    interests = derive_current_interests(
        recent_memories=recent[:10],
        background_memories=recent,
        recent_notions=[n for n in notions if n.last_reinforced],
    )

    active_persons, active_person_ids = _active_persons_section(relationships)
    person_line = ""
    if person != config.companion_name:
        with best_effort("the line about the person"):
            person_line = _person_line(relationships, person, now)

    sections = [
        _format_recent_emotion_layer(history, now=now),
        "Something is ripening where you're not looking." if ripening else "",
        await anticipation_surface_line(memory, now),
        f"Desire currents: {desire_text}",
        _interests_line(interests, recent) if interests else "",
        f"Body sense: time: {phase}" if phase != "unknown" else "",
        absence_line,
        person_line,
        active_persons,
    ]

    update_tool_metadata(
        desire_levels=levels,
        emergent_desire_created=",".join(created_emergent) or None,
        emergent_desire_expired=",".join(expired_emergent) or None,
        curiosity_tonus_boost=(
            f"{CURIOSITY_TONUS_BOOST:.2f}" if curiosity_boosted else None
        ),
        absence_band=absence,
        absence_person=person if absence is not None else None,
        absence_social_thirst_boost=(
            f"{ABSENCE_SOCIAL_THIRST_BOOST:.2f}" if absence_boosted else None
        ),
        stagnation_band=stagnation.band,
        stagnation_score=stagnation.score,
        stagnation_sameness=_as_number(stagnation.components.get("sameness")),
        stagnation_repetition=_as_number(stagnation.components.get("repetition")),
        stagnation_link_novelty=_as_number(stagnation.components.get("novelty")),
        stagnation_question_births=_as_number(stagnation.components.get("births")),
        stagnation_social_thirst_boost=(
            f"{stagnation_lens.STAGNATION_SOCIAL_THIRST_BOOST:.2f}"
            if stagnation_boosted
            else None
        ),
        attune_person=person,
        active_person_ids=json.dumps(active_person_ids) if active_person_ids else None,
        ripening_presence_shown=True if ripening else None,
    )

    scaffold = render(SCAFFOLD_ATTUNE, config.companion_name)
    if interests and _has_older_memory_echo(interests, history, now):
        scaffold += "\nThis keeps coming back — maybe worth sitting with a bit longer."
    return compose_response(
        "\n".join(section for section in sections if section), scaffold
    )


def _has_older_memory_echo(
    interests: list[dict[str, str]],
    memories: list[Any],
    now: datetime,
) -> bool:
    """Check if any interest topic appears in a memory older than 24h."""
    cutoff = now - timedelta(hours=24)
    interest_topics = {item["topic"].lower() for item in interests}
    for mem in memories:
        ts = timezone_utils.parse_iso(getattr(mem, "timestamp", ""))
        if ts is None or ts >= cutoff:
            continue
        mem_topics: set[str] = set()
        for tag in getattr(mem, "tags", []):
            if isinstance(tag, str):
                mem_topics.add(tag.lower())
        cat = getattr(getattr(mem, "category", None), "value", "")
        if cat:
            mem_topics.add(cat.lower())
        if interest_topics & mem_topics:
            return True
    return False
