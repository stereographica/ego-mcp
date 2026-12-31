"""Tests for notion generation and reinforcement."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from ego_mcp.notion import (
    GraphEdge,
    GraphNeighborhood,
    GraphNode,
    NetworkAnalysis,
    NotionCluster,
    NotionStore,
    _build_notion_adjacency,
    _find_articulation_points,
    _find_connected_components,
    analyze_notion_network,
    apply_time_decay,
    auto_link_notions,
    explore_neighborhood,
    find_duplicate_components,
    find_duplicates,
    format_neighborhood,
    format_network_analysis,
    generate_notion_from_cluster,
    get_associated,
    infer_person_id,
    is_conviction,
    is_ephemeral_cluster,
    merge_notions,
    update_notion_from_memory,
)
from ego_mcp.types import (
    Category,
    Emotion,
    EmotionalTrace,
    LinkType,
    Memory,
    MemoryLink,
    Notion,
)


def _memory(
    *,
    memory_id: str,
    content: str,
    emotion: Emotion,
    valence: float,
    tags: list[str],
) -> Memory:
    return Memory(
        id=memory_id,
        content=content,
        category=Category.INTROSPECTION,
        emotional_trace=EmotionalTrace(primary=emotion, valence=valence),
        tags=tags,
    )


def _saved_notion(
    notion_id: str,
    *,
    label: str = "pattern (curious)",
    emotion: Emotion = Emotion.CURIOUS,
    confidence: float = 0.6,
    source_memory_ids: list[str] | None = None,
    tags: list[str] | None = None,
    created: str = "2026-02-26T00:00:00+00:00",
    last_reinforced: str = "2026-02-26T00:00:00+00:00",
    related_notion_ids: list[str] | None = None,
    reinforcement_count: int = 0,
    person_id: str = "",
) -> Notion:
    return Notion(
        id=notion_id,
        label=label,
        emotion_tone=emotion,
        confidence=confidence,
        source_memory_ids=source_memory_ids or [],
        tags=tags or [],
        created=created,
        last_reinforced=last_reinforced,
        related_notion_ids=related_notion_ids or [],
        reinforcement_count=reinforcement_count,
        person_id=person_id,
    )


def test_generate_notion_from_cluster_uses_shared_tags_and_emotion() -> None:
    memories = [
        _memory(
            memory_id="mem_a",
            content="alpha signal",
            emotion=Emotion.CURIOUS,
            valence=0.4,
            tags=["pattern", "signal"],
        ),
        _memory(
            memory_id="mem_b",
            content="beta signal",
            emotion=Emotion.CURIOUS,
            valence=0.2,
            tags=["signal", "pattern"],
        ),
    ]

    notion = generate_notion_from_cluster(memories)

    assert notion.label == "pattern & signal (curious)"
    assert notion.emotion_tone == Emotion.CURIOUS
    assert notion.confidence == 0.5
    assert notion.source_memory_ids == ["mem_a", "mem_b"]
    assert notion.tags == ["pattern", "signal"]


def test_generate_notion_from_cluster_falls_back_to_content_when_tags_missing() -> None:
    memories = [
        _memory(
            memory_id="mem_a",
            content="A recurring thought about continuity. emotion traces might carry weight.",
            emotion=Emotion.CURIOUS,
            valence=0.4,
            tags=[],
        ),
        _memory(
            memory_id="mem_b",
            content="A recurring thought about continuity.\nMore detail follows here.",
            emotion=Emotion.CURIOUS,
            valence=0.2,
            tags=[],
        ),
    ]

    notion = generate_notion_from_cluster(memories)

    assert notion.label == "A recurring thought about continuity (curious)"
    assert notion.tags == []


def test_notion_store_reinforces_and_weakens_by_tag_overlap(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    reinforcing = Notion(
        id="notion_1",
        label="pattern & signal (curious)",
        emotion_tone=Emotion.CURIOUS,
        valence=0.5,
        confidence=0.4,
        source_memory_ids=["mem_a"],
        tags=["pattern", "signal"],
        created="2026-02-26T00:00:00+00:00",
        last_reinforced="2026-02-26T00:00:00+00:00",
    )
    weakening = Notion(
        id="notion_2",
        label="tension & friction (sad)",
        emotion_tone=Emotion.SAD,
        valence=-0.6,
        confidence=0.25,
        source_memory_ids=["mem_b"],
        tags=["friction", "tension"],
        created="2026-02-26T00:00:00+00:00",
        last_reinforced="2026-02-26T00:00:00+00:00",
    )
    store.save(reinforcing)
    store.save(weakening)

    memory = _memory(
        memory_id="mem_new",
        content="new signal",
        emotion=Emotion.CURIOUS,
        valence=0.4,
        tags=["signal", "pattern", "friction"],
    )

    updates = update_notion_from_memory(store, memory)

    updated = store.get_by_id("notion_1")
    assert updated is not None
    assert updated.confidence == 0.5
    assert updated.source_memory_ids == ["mem_a", "mem_new"]
    assert updated.last_reinforced != ""
    assert updated.reinforcement_count == 1

    assert store.get_by_id("notion_2") is None
    assert {item for item in updates} == {
        ("notion_1", "reinforced"),
        ("notion_2", "dormant"),
    }


def test_notion_store_search_by_tags_ranks_overlap_and_confidence(
    tmp_path: Path,
) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(
        Notion(
            id="notion_a",
            label="signal",
            emotion_tone=Emotion.CURIOUS,
            confidence=0.9,
            tags=["pattern", "signal"],
            created="2026-02-26T00:00:00+00:00",
            last_reinforced="2026-02-26T00:00:00+00:00",
        )
    )
    store.save(
        Notion(
            id="notion_b",
            label="pattern",
            emotion_tone=Emotion.CURIOUS,
            confidence=0.4,
            tags=["pattern"],
            created="2026-02-26T00:00:00+00:00",
            last_reinforced="2026-02-26T00:00:00+00:00",
        )
    )

    matches = store.search_by_tags(["pattern", "signal"], min_match=1)

    assert [item.id for item in matches] == ["notion_a", "notion_b"]


def test_notion_store_search_related_prefers_source_memory_overlap(
    tmp_path: Path,
) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(
        Notion(
            id="notion_a",
            label="from-source",
            emotion_tone=Emotion.CURIOUS,
            confidence=0.4,
            source_memory_ids=["mem_shared"],
            tags=[],
            created="2026-02-26T00:00:00+00:00",
            last_reinforced="2026-02-26T00:00:00+00:00",
        )
    )
    store.save(
        Notion(
            id="notion_b",
            label="from-tags",
            emotion_tone=Emotion.CURIOUS,
            confidence=0.9,
            source_memory_ids=["mem_other"],
            tags=["pattern", "signal"],
            created="2026-02-26T00:00:00+00:00",
            last_reinforced="2026-02-26T00:00:00+00:00",
        )
    )

    matches = store.search_related(
        source_memory_ids=["mem_shared"],
        tags=["pattern"],
        min_tag_match=1,
    )

    assert [item.id for item in matches] == ["notion_a", "notion_b"]


def test_notion_store_weakening_keeps_last_reinforced_timestamp(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(
        Notion(
            id="notion_1",
            label="pattern & signal (curious)",
            emotion_tone=Emotion.CURIOUS,
            valence=0.5,
            confidence=0.4,
            source_memory_ids=["mem_a"],
            tags=["pattern", "signal"],
            created="2026-02-26T00:00:00+00:00",
            last_reinforced="2026-02-26T00:00:00+00:00",
            reinforcement_count=2,
        )
    )

    memory = _memory(
        memory_id="mem_new",
        content="counter signal",
        emotion=Emotion.SAD,
        valence=-0.6,
        tags=["signal"],
    )

    updates = update_notion_from_memory(store, memory)

    updated = store.get_by_id("notion_1")
    assert updated is not None
    assert updates == [("notion_1", "weakened")]
    assert updated.confidence == pytest.approx(0.25)
    assert updated.last_reinforced == "2026-02-26T00:00:00+00:00"
    assert updated.reinforcement_count == 2


def test_notion_store_roundtrips_extended_fields(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(
        _saved_notion(
            "notion_a",
            source_memory_ids=["mem_1", "mem_2"],
            tags=["pattern", "signal"],
            related_notion_ids=["notion_b"],
            reinforcement_count=3,
            person_id="Master",
        )
    )

    notion = store.get_by_id("notion_a")
    raw = json.loads((tmp_path / "notions.json").read_text(encoding="utf-8"))

    assert notion is not None
    assert notion.related_notion_ids == ["notion_b"]
    assert notion.reinforcement_count == 3
    assert notion.person_id == "Master"
    assert raw["notion_a"]["related_notion_ids"] == ["notion_b"]
    assert raw["notion_a"]["reinforcement_count"] == 3
    assert raw["notion_a"]["person_id"] == "Master"


def test_is_conviction_requires_reinforcements_and_confidence() -> None:
    assert (
        is_conviction(_saved_notion("n1", confidence=0.7, reinforcement_count=5))
        is True
    )
    assert (
        is_conviction(_saved_notion("n2", confidence=0.69, reinforcement_count=5))
        is False
    )
    assert (
        is_conviction(_saved_notion("n3", confidence=0.9, reinforcement_count=4))
        is False
    )


@pytest.mark.parametrize(
    ("memories", "expected"),
    [
        (
            [
                Memory(content="【セッション終了】2026-03-12 04:00 JST", importance=4),
                Memory(content="session end", importance=4),
                Memory(content="goodbye", importance=4),
            ],
            True,
        ),
        (
            [
                Memory(content="short note", importance=1),
                Memory(content="another short note", importance=1),
                Memory(content="still low importance", importance=3),
            ],
            True,
        ),
        (
            [
                Memory(content="pattern forming", importance=4),
                Memory(content="there is a recurring theme", importance=4),
                Memory(content="signal is getting clearer", importance=4),
            ],
            False,
        ),
    ],
)
def test_is_ephemeral_cluster_detects_noise(
    memories: list[Memory], expected: bool
) -> None:
    assert is_ephemeral_cluster(memories) is expected


def test_apply_time_decay_decays_and_prunes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "ego_mcp.notion._now_iso",
        lambda: "2026-03-29T00:00:00+00:00",
    )
    store = NotionStore(tmp_path / "notions.json")
    store.save(
        _saved_notion(
            "notion_decay",
            confidence=0.8,
            created="2026-02-01T00:00:00+00:00",
            last_reinforced="2026-02-01T00:00:00+00:00",
        )
    )
    store.save(
        _saved_notion(
            "notion_prune",
            confidence=0.16,
            created="2026-01-01T00:00:00+00:00",
            last_reinforced="2026-01-01T00:00:00+00:00",
        )
    )

    results = apply_time_decay(store)

    decayed = store.get_by_id("notion_decay")
    pruned = store.get_by_id("notion_prune")

    assert decayed is not None
    assert decayed.confidence < 0.8
    assert pruned is None
    assert results == [("notion_decay", "decayed"), ("notion_prune", "pruned")]


def test_apply_time_decay_skips_recent_and_convictions_decay_more_slowly(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "ego_mcp.notion._now_iso",
        lambda: "2026-03-29T00:00:00+00:00",
    )
    store = NotionStore(tmp_path / "notions.json")
    store.save(
        _saved_notion(
            "recent",
            confidence=0.7,
            created="2026-03-28T12:00:00+00:00",
            last_reinforced="2026-03-28T12:00:00+00:00",
        )
    )
    store.save(
        _saved_notion(
            "conviction",
            confidence=0.8,
            created="2026-02-01T00:00:00+00:00",
            last_reinforced="2026-02-01T00:00:00+00:00",
            reinforcement_count=5,
        )
    )
    store.save(
        _saved_notion(
            "ordinary",
            confidence=0.8,
            created="2026-02-01T00:00:00+00:00",
            last_reinforced="2026-02-01T00:00:00+00:00",
            reinforcement_count=1,
        )
    )

    apply_time_decay(store)

    recent = store.get_by_id("recent")
    conviction = store.get_by_id("conviction")
    ordinary = store.get_by_id("ordinary")

    assert recent is not None
    assert conviction is not None
    assert ordinary is not None
    assert recent.confidence == 0.7
    assert conviction.confidence > ordinary.confidence


def test_find_duplicate_components_groups_connected_notions(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(_saved_notion("a", source_memory_ids=["m1", "m2", "m3"]))
    store.save(_saved_notion("b", source_memory_ids=["m1", "m2", "m4"]))
    store.save(_saved_notion("c", source_memory_ids=["m2", "m4", "m5"]))
    store.save(_saved_notion("d", source_memory_ids=["z1", "z2", "z3"]))

    components = find_duplicate_components(store, jaccard_threshold=0.5)

    assert components == [["a", "b", "c"]]


def test_find_duplicates_returns_jaccard_pairs(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(_saved_notion("a", source_memory_ids=["m1", "m2", "m3"]))
    store.save(_saved_notion("b", source_memory_ids=["m1", "m2", "m4"]))
    store.save(_saved_notion("c", source_memory_ids=["m2", "m4", "m5"]))
    store.save(_saved_notion("d", source_memory_ids=["z1", "z2", "z3"]))

    pairs = find_duplicates(store, jaccard_threshold=0.5)

    assert pairs == [("a", "b"), ("b", "c")]


def test_notion_store_exposes_design_method_api(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(
        _saved_notion(
            "keep",
            source_memory_ids=["m1", "m2", "m3"],
            related_notion_ids=["linked"],
        )
    )
    store.save(_saved_notion("absorb", source_memory_ids=["m1", "m2", "m4"]))
    store.save(
        _saved_notion(
            "linked",
            source_memory_ids=["z1"],
            related_notion_ids=["keep"],
        )
    )
    store.save(_saved_notion("auto", source_memory_ids=["m2", "m3", "m5"]))

    assert store.find_duplicates(jaccard_threshold=0.5) == [
        ("keep", "absorb"),
        ("keep", "auto"),
    ]
    assert [notion.id for notion in store.get_associated("keep", depth=1)] == ["linked"]

    merged = store.merge_notions("keep", "absorb")
    assert merged is not None

    created = store.auto_link_notions(overlap_threshold=2)
    associated = store.get_associated("keep", depth=1)

    assert created == 1
    assert [notion.id for notion in associated] == ["auto", "linked"]


def test_merge_notions_rewrites_related_links(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(
        _saved_notion(
            "keep",
            source_memory_ids=["m1", "m2"],
            tags=["alpha"],
            related_notion_ids=["absorb", "other"],
            reinforcement_count=2,
            person_id="Master",
        )
    )
    store.save(
        _saved_notion(
            "absorb",
            source_memory_ids=["m2", "m3"],
            tags=["beta"],
            related_notion_ids=["keep"],
            reinforcement_count=4,
        )
    )
    store.save(
        _saved_notion(
            "other",
            source_memory_ids=["m8"],
            related_notion_ids=["absorb"],
        )
    )

    merged = merge_notions(store, "keep", "absorb")

    other = store.get_by_id("other")

    assert merged is not None
    assert merged.id == "keep"
    assert merged.source_memory_ids == ["m1", "m2", "m3"]
    assert merged.tags == ["alpha", "beta"]
    assert merged.related_notion_ids == ["other"]
    assert merged.reinforcement_count == 6
    assert merged.person_id == "Master"
    assert store.get_by_id("absorb") is None
    assert other is not None
    assert other.related_notion_ids == ["keep"]


def test_auto_link_notions_adds_bidirectional_edges(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(_saved_notion("a", source_memory_ids=["m1", "m2", "m3"]))
    store.save(_saved_notion("b", source_memory_ids=["m2", "m3", "m4"]))
    store.save(_saved_notion("c", source_memory_ids=["m8"]))

    created = auto_link_notions(store, overlap_threshold=2)

    a = store.get_by_id("a")
    b = store.get_by_id("b")
    c = store.get_by_id("c")

    assert created == 1
    assert a is not None and a.related_notion_ids == ["b"]
    assert b is not None and b.related_notion_ids == ["a"]
    assert c is not None and c.related_notion_ids == []


def test_auto_link_notions_preserves_existing_manual_links(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(
        _saved_notion(
            "a",
            source_memory_ids=["m1", "m2", "m3"],
            related_notion_ids=["c"],
        )
    )
    store.save(_saved_notion("b", source_memory_ids=["m2", "m3", "m4"]))
    store.save(
        _saved_notion(
            "c",
            source_memory_ids=["z1"],
            related_notion_ids=["a"],
        )
    )

    created = auto_link_notions(store, overlap_threshold=2)

    a = store.get_by_id("a")
    b = store.get_by_id("b")
    c = store.get_by_id("c")

    assert created == 1
    assert a is not None and a.related_notion_ids == ["b", "c"]
    assert b is not None and b.related_notion_ids == ["a"]
    assert c is not None and c.related_notion_ids == ["a"]


def test_auto_link_notions_skips_when_notion_count_exceeds_guard(
    tmp_path: Path,
) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(
        _saved_notion(
            "n0",
            source_memory_ids=["m0", "m1", "m2"],
            related_notion_ids=["n1"],
        )
    )
    store.save(
        _saved_notion(
            "n1",
            source_memory_ids=["m1", "m2", "m3"],
            related_notion_ids=["n0"],
        )
    )
    for index in range(2, 201):
        store.save(
            _saved_notion(
                f"n{index}",
                source_memory_ids=[f"m{index}", f"m{index + 1}", f"m{index + 2}"],
            )
        )

    created = auto_link_notions(store, overlap_threshold=2, max_notions=200)

    first = store.get_by_id("n0")
    second = store.get_by_id("n1")
    assert created == 0
    assert first is not None and first.related_notion_ids == ["n1"]
    assert second is not None and second.related_notion_ids == ["n0"]


def test_apply_time_decay_uses_exponential_half_life(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(
        _saved_notion(
            "half_life",
            confidence=0.8,
            created="2026-01-01T00:00:00+00:00",
            last_reinforced="2026-01-31T00:00:00+00:00",
        )
    )
    monkeypatch.setattr(
        "ego_mcp.notion.timezone_utils.now",
        lambda: datetime.fromisoformat("2026-03-02T00:00:00+00:00"),
    )

    outcomes = apply_time_decay(store)

    updated = store.get_by_id("half_life")
    assert outcomes == [("half_life", "decayed")]
    assert updated is not None
    assert updated.confidence == pytest.approx(0.4)


def test_get_associated_walks_breadth_first_by_depth(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(_saved_notion("a", related_notion_ids=["b", "c"], confidence=0.9))
    store.save(_saved_notion("b", related_notion_ids=["a", "d"], confidence=0.7))
    store.save(_saved_notion("c", related_notion_ids=["a"], confidence=0.8))
    store.save(_saved_notion("d", related_notion_ids=["b"], confidence=0.6))

    depth_1 = get_associated(store, "a", depth=1)
    depth_2 = get_associated(store, "a", depth=2)

    assert [notion.id for notion in depth_1] == ["c", "b"]
    assert [notion.id for notion in depth_2] == ["c", "b", "d"]


def test_infer_person_id_requires_majority_overlap() -> None:
    assert (
        infer_person_id(
            ["m1", "m2", "m3"],
            {
                "Master": {"m1", "m2", "m9"},
                "Friend": {"m3"},
            },
        )
        == "Master"
    )
    assert (
        infer_person_id(
            ["m1", "m2", "m3", "m4"],
            {
                "Master": {"m1", "m2"},
                "Friend": {"m3", "m4"},
            },
        )
        == ""
    )


def test_merge_notions_rewrites_meta_fields_notion_ids(
    tmp_path: Path,
) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(
        Notion(
            id="keep",
            label="Keep notion",
            confidence=0.8,
            reinforcement_count=2,
            meta_fields={
                "ref": {"type": "notion_ids", "notion_ids": ["absorb"]},
            },
        )
    )
    store.save(
        Notion(
            id="absorb",
            label="Absorb notion",
            confidence=0.7,
            reinforcement_count=1,
            meta_fields={
                "self_ref": {"type": "notion_ids", "notion_ids": ["absorb"]},
            },
        )
    )
    store.save(
        Notion(
            id="other",
            label="Other notion",
            confidence=0.6,
            reinforcement_count=1,
            meta_fields={
                "points_to_absorb": {
                    "type": "notion_ids",
                    "notion_ids": ["absorb", "keep"],
                },
            },
        )
    )

    merged = merge_notions(store, "keep", "absorb")

    assert merged is not None
    assert merged.meta_fields["ref"] == {"type": "notion_ids", "notion_ids": []}
    assert merged.meta_fields["self_ref"] == {"type": "notion_ids", "notion_ids": []}
    other = store.get_by_id("other")
    assert other is not None
    assert other.meta_fields["points_to_absorb"] == {
        "type": "notion_ids",
        "notion_ids": ["keep"],
    }


def test_merge_notions_does_not_rewrite_unrelated_meta_fields(
    tmp_path: Path,
) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(
        Notion(
            id="keep",
            label="Keep notion",
            confidence=0.8,
            reinforcement_count=2,
            meta_fields={
                "note": {"type": "text", "value": "hello"},
                "path_ref": {"type": "file_path", "path": "data.txt"},
                "ids_ref": {"type": "notion_ids", "notion_ids": ["keep"]},
            },
        )
    )
    store.save(
        Notion(
            id="absorb",
            label="Absorb notion",
            confidence=0.7,
            reinforcement_count=1,
            meta_fields={
                "ids_ref": {"type": "notion_ids", "notion_ids": ["absorb"]},
            },
        )
    )

    merged = merge_notions(store, "keep", "absorb")

    assert merged is not None
    assert merged.meta_fields["note"] == {"type": "text", "value": "hello"}
    assert merged.meta_fields["path_ref"] == {"type": "file_path", "path": "data.txt"}
    assert merged.meta_fields["ids_ref"] == {"type": "notion_ids", "notion_ids": []}


def test_find_dead_links_reports_missing_file_path(tmp_path: Path) -> None:
    from ego_mcp.notion import find_dead_links

    store = NotionStore(tmp_path / "notions.json")
    store.save(
        Notion(
            id="n1",
            label="notion with dead file",
            confidence=0.5,
            created="2026-01-01T00:00:00+00:00",
            meta_fields={
                "bad_file": {"type": "file_path", "path": "nonexistent.txt"},
            },
        )
    )

    dead = find_dead_links(store, tmp_path)

    assert len(dead) == 1
    assert dead[0].notion_id == "n1"
    assert dead[0].meta_key == "bad_file"
    assert dead[0].link_type == "file_path"
    assert dead[0].dead_targets == ["nonexistent.txt"]


def test_find_dead_links_reports_directory_as_dead_file_path(tmp_path: Path) -> None:
    from ego_mcp.notion import find_dead_links

    store = NotionStore(tmp_path / "notions.json")
    sub_dir = tmp_path / "some_dir"
    sub_dir.mkdir()
    store.save(
        Notion(
            id="n1",
            label="notion with dir reference",
            confidence=0.5,
            created="2026-01-01T00:00:00+00:00",
            meta_fields={
                "dir_ref": {"type": "file_path", "path": "some_dir"},
            },
        )
    )

    dead = find_dead_links(store, tmp_path)

    assert len(dead) == 1
    assert dead[0].notion_id == "n1"
    assert dead[0].meta_key == "dir_ref"
    assert dead[0].link_type == "file_path"


def test_find_dead_links_reports_missing_notion_ids(tmp_path: Path) -> None:
    from ego_mcp.notion import find_dead_links

    store = NotionStore(tmp_path / "notions.json")
    store.save(
        Notion(
            id="n1",
            label="notion with dead notion_ids",
            confidence=0.5,
            created="2026-01-01T00:00:00+00:00",
            meta_fields={
                "bad_ids": {"type": "notion_ids", "notion_ids": ["ghost_notion"]},
            },
        )
    )

    dead = find_dead_links(store, tmp_path)

    assert len(dead) == 1
    assert dead[0].notion_id == "n1"
    assert dead[0].meta_key == "bad_ids"
    assert dead[0].link_type == "notion_ids"
    assert dead[0].dead_targets == ["ghost_notion"]


def test_find_dead_links_healthy_meta_fields_not_reported(tmp_path: Path) -> None:
    from ego_mcp.notion import find_dead_links

    store = NotionStore(tmp_path / "notions.json")
    store.save(
        Notion(
            id="n1",
            label="healthy notion",
            confidence=0.5,
            created="2026-01-01T00:00:00+00:00",
            meta_fields={
                "good_file": {"type": "file_path", "path": "exists.txt"},
                "good_ids": {"type": "notion_ids", "notion_ids": ["n1"]},
            },
        )
    )
    (tmp_path / "exists.txt").write_text("hello")

    dead = find_dead_links(store, tmp_path)

    assert len(dead) == 0


# ---------------------------------------------------------------------------
# Graph exploration tests (recall mode=explore)
# ---------------------------------------------------------------------------


class _FakeMemoryStore:
    """Minimal async memory store for testing explore_neighborhood."""

    def __init__(self, memories: dict[str, Memory] | None = None) -> None:
        self._memories = memories or {}

    async def get_by_id(self, memory_id: str) -> Memory | None:
        return self._memories.get(memory_id)


@pytest.mark.asyncio
async def test_explore_neighborhood_from_notion(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(_saved_notion("notion_a", label="A", related_notion_ids=["notion_b"]))
    store.save(
        _saved_notion(
            "notion_b", label="B", related_notion_ids=["notion_a", "notion_c"]
        )
    )
    store.save(_saved_notion("notion_c", label="C", related_notion_ids=["notion_b"]))

    result = await explore_neighborhood("notion_a", 2, store, _FakeMemoryStore())
    assert result is not None
    assert result.seed_id == "notion_a"
    assert result.seed_type == "notion"
    node_ids = {n.id for n in result.nodes}
    assert "notion_a" in node_ids
    assert "notion_b" in node_ids
    assert "notion_c" in node_ids
    assert any(e.edge_type == "related_notion" for e in result.edges)


@pytest.mark.asyncio
async def test_explore_neighborhood_from_memory(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(_saved_notion("notion_x", label="X", source_memory_ids=["mem_1"]))
    mem1 = Memory(
        id="mem_1",
        content="first memory",
        linked_ids=[MemoryLink(target_id="mem_2", link_type=LinkType.RELATED)],
    )
    mem2 = Memory(id="mem_2", content="second memory")
    mem_store = _FakeMemoryStore({"mem_1": mem1, "mem_2": mem2})

    result = await explore_neighborhood("mem_1", 1, store, mem_store)
    assert result is not None
    assert result.seed_type == "memory"
    node_ids = {n.id for n in result.nodes}
    assert "mem_1" in node_ids
    assert "mem_2" in node_ids
    assert "notion_x" in node_ids


@pytest.mark.asyncio
async def test_explore_neighborhood_unknown_seed(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    result = await explore_neighborhood("notion_missing", 1, store, _FakeMemoryStore())
    assert result is None


@pytest.mark.asyncio
async def test_explore_neighborhood_invalid_prefix(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    result = await explore_neighborhood(
        "unknown_prefix_id", 1, store, _FakeMemoryStore()
    )
    assert result is None


@pytest.mark.asyncio
async def test_explore_neighborhood_depth_limit(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(_saved_notion("notion_a", label="A", related_notion_ids=["notion_b"]))
    store.save(
        _saved_notion(
            "notion_b", label="B", related_notion_ids=["notion_a", "notion_c"]
        )
    )
    store.save(_saved_notion("notion_c", label="C", related_notion_ids=["notion_b"]))

    result = await explore_neighborhood("notion_a", 1, store, _FakeMemoryStore())
    assert result is not None
    node_ids = {n.id for n in result.nodes}
    assert "notion_a" in node_ids
    assert "notion_b" in node_ids
    assert "notion_c" not in node_ids


@pytest.mark.asyncio
async def test_explore_neighborhood_meta_link(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    n_a = _saved_notion("notion_a", label="A")
    n_a.meta_fields = {"influences": {"type": "notion_ids", "notion_ids": ["notion_d"]}}
    store.save(n_a)
    store.save(_saved_notion("notion_d", label="D"))

    result = await explore_neighborhood("notion_a", 1, store, _FakeMemoryStore())
    assert result is not None
    node_ids = {n.id for n in result.nodes}
    assert "notion_d" in node_ids
    assert any(
        e.edge_type == "meta_link" and e.label == "influences" for e in result.edges
    )


@pytest.mark.asyncio
async def test_explore_neighborhood_max_nodes(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    ids = [f"notion_{i:03d}" for i in range(40)]
    for nid in ids:
        related = [rid for rid in ids if rid != nid]
        store.save(_saved_notion(nid, label=f"N{nid[-3:]}", related_notion_ids=related))

    result = await explore_neighborhood(ids[0], 4, store, _FakeMemoryStore())
    assert result is not None
    assert len(result.nodes) <= 30


def test_format_neighborhood() -> None:
    neighborhood = GraphNeighborhood(
        seed_id="notion_a",
        seed_type="notion",
        seed_label="Alpha",
        nodes=[
            GraphNode(
                "notion_a",
                "notion",
                "Alpha",
                0,
                confidence=0.8,
                emotion="curious",
                tags=["tag1"],
            ),
            GraphNode("notion_b", "notion", "Beta", 1, confidence=0.7, emotion="calm"),
        ],
        edges=[GraphEdge("notion_a", "notion_b", "related_notion")],
    )
    text = format_neighborhood(neighborhood)
    assert 'Exploring from "Alpha"' in text
    assert "[seed]" in text
    assert '"Beta"' in text
    assert "2 nodes, 1 edges" in text


# ---------------------------------------------------------------------------
# Network analysis tests (introspect focus=network)
# ---------------------------------------------------------------------------


def test_analyze_network_basic(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(_saved_notion("notion_a", label="A", related_notion_ids=["notion_b"]))
    store.save(
        _saved_notion(
            "notion_b", label="B", related_notion_ids=["notion_a", "notion_c"]
        )
    )
    store.save(_saved_notion("notion_c", label="C", related_notion_ids=["notion_b"]))
    store.save(_saved_notion("notion_d", label="D"))

    analysis = analyze_notion_network(store)
    assert analysis.total_notions == 4
    assert analysis.total_edges == 2
    assert len(analysis.clusters) == 1
    assert analysis.clusters[0].size == 3
    assert len(analysis.isolated_ids) == 1
    assert "notion_d" in analysis.isolated_ids


def test_analyze_network_bridges(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(_saved_notion("notion_a", label="A", related_notion_ids=["notion_b"]))
    store.save(
        _saved_notion(
            "notion_b", label="B", related_notion_ids=["notion_a", "notion_c"]
        )
    )
    store.save(_saved_notion("notion_c", label="C", related_notion_ids=["notion_b"]))

    analysis = analyze_notion_network(store)
    assert "notion_b" in analysis.bridge_ids


def test_analyze_network_empty(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    analysis = analyze_notion_network(store)
    assert analysis.total_notions == 0
    assert analysis.total_edges == 0
    assert analysis.clusters == []
    assert analysis.bridge_ids == []
    assert analysis.isolated_ids == []


def test_analyze_network_all_isolated(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(_saved_notion("notion_a", label="A"))
    store.save(_saved_notion("notion_b", label="B"))
    store.save(_saved_notion("notion_c", label="C"))

    analysis = analyze_notion_network(store)
    assert len(analysis.clusters) == 0
    assert len(analysis.isolated_ids) == 3


def test_analyze_network_meta_edges(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    n_a = _saved_notion("notion_a", label="A")
    n_a.meta_fields = {"related": {"type": "notion_ids", "notion_ids": ["notion_b"]}}
    store.save(n_a)
    store.save(_saved_notion("notion_b", label="B"))

    analysis = analyze_notion_network(store)
    assert analysis.total_edges == 1
    assert len(analysis.clusters) == 1


def test_analyze_network_convictions(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(
        _saved_notion(
            "notion_conv",
            label="Conviction",
            confidence=0.8,
            reinforcement_count=6,
        )
    )
    store.save(_saved_notion("notion_weak", label="Weak", confidence=0.3))

    analysis = analyze_notion_network(store)
    assert "notion_conv" in analysis.conviction_ids
    assert "notion_weak" not in analysis.conviction_ids


def test_format_network_analysis(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(
        _saved_notion("notion_a", label="Hub", confidence=0.9, reinforcement_count=7)
    )
    store.save(_saved_notion("notion_b", label="Isolated"))

    analysis = NetworkAnalysis(
        total_notions=5,
        total_edges=3,
        avg_degree=1.2,
        clusters=[
            NotionCluster(
                notion_ids=["notion_a"],
                labels=["Hub"],
                hub_id="notion_a",
                hub_label="Hub",
                size=3,
            )
        ],
        bridge_ids=["notion_a"],
        isolated_ids=["notion_b"],
        conviction_ids=["notion_a"],
    )
    text = format_network_analysis(analysis, store)
    assert "5 notions" in text
    assert "3 edges" in text
    assert "Clusters" in text
    assert "Bridges" in text
    assert "Isolated" in text
    assert "Convictions" in text


def test_articulation_points_chain() -> None:
    adjacency = {
        "a": {"b"},
        "b": {"a", "c"},
        "c": {"b"},
    }
    aps = _find_articulation_points(adjacency)
    assert "b" in aps


def test_articulation_points_cycle() -> None:
    adjacency = {
        "a": {"b", "c"},
        "b": {"a", "c"},
        "c": {"a", "b"},
    }
    aps = _find_articulation_points(adjacency)
    assert aps == []


def test_connected_components_basic() -> None:
    adjacency: dict[str, set[str]] = {
        "a": {"b"},
        "b": {"a"},
        "c": set(),
    }
    components = _find_connected_components(adjacency)
    assert len(components) == 2
    sizes = sorted(len(c) for c in components)
    assert sizes == [1, 2]


# ---------------------------------------------------------------------------
# Dead-link / self-reference hygiene in network analysis
# ---------------------------------------------------------------------------


def test_build_adjacency_drops_dead_links_and_self_refs(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    # notion_a points at a non-existent notion (dead link) and at itself.
    store.save(
        _saved_notion(
            "notion_a",
            label="A",
            related_notion_ids=["notion_ghost", "notion_a"],
        )
    )
    adjacency = _build_notion_adjacency(store)
    # No phantom key for the ghost, no self-edge, only the real notion remains.
    assert set(adjacency) == {"notion_a"}
    assert adjacency["notion_a"] == set()


def test_analyze_network_ignores_dead_links(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(
        _saved_notion("notion_a", label="A", related_notion_ids=["notion_ghost"])
    )

    analysis = analyze_notion_network(store)
    # The dangling target must not be counted as a node, edge, or cluster member.
    assert analysis.total_notions == 1
    assert analysis.total_edges == 0
    assert analysis.avg_degree == 0.0
    assert analysis.clusters == []
    assert analysis.bridge_ids == []
    assert analysis.isolated_ids == ["notion_a"]


def test_analyze_network_dead_link_not_reported_as_bridge(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    # Two real notions both reference the same missing notion. The shared dead
    # link must not become a phantom hub/bridge connecting them.
    store.save(
        _saved_notion("notion_r1", label="R1", related_notion_ids=["notion_ghost"])
    )
    store.save(
        _saved_notion("notion_r2", label="R2", related_notion_ids=["notion_ghost"])
    )

    analysis = analyze_notion_network(store)
    assert "notion_ghost" not in analysis.bridge_ids
    assert analysis.bridge_ids == []
    assert analysis.clusters == []
    assert analysis.isolated_ids == ["notion_r1", "notion_r2"]


def test_analyze_network_self_loop_is_isolated(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(_saved_notion("notion_d", label="D", related_notion_ids=["notion_d"]))

    analysis = analyze_notion_network(store)
    assert analysis.isolated_ids == ["notion_d"]
    assert analysis.clusters == []
    assert analysis.total_edges == 0


def test_analyze_network_dead_meta_link_ignored(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    n_a = _saved_notion("notion_a", label="A")
    n_a.meta_fields = {
        "influences": {"type": "notion_ids", "notion_ids": ["notion_gone"]}
    }
    store.save(n_a)

    analysis = analyze_notion_network(store)
    assert analysis.total_notions == 1
    assert analysis.total_edges == 0
    assert analysis.isolated_ids == ["notion_a"]


# ---------------------------------------------------------------------------
# explore_neighborhood: back-edges, dedup, truncation, depth header
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_explore_neighborhood_records_back_edges(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    # Mutual link: 1 -> 9 and 9 -> 1. Both directed edges should survive even
    # though notion_1 is already visited when notion_9 is processed.
    store.save(_saved_notion("notion_1", label="One", related_notion_ids=["notion_9"]))
    store.save(_saved_notion("notion_9", label="Nine", related_notion_ids=["notion_1"]))

    result = await explore_neighborhood("notion_1", 3, store, _FakeMemoryStore())
    assert result is not None
    pairs = {(e.source_id, e.target_id) for e in result.edges}
    assert ("notion_1", "notion_9") in pairs
    assert ("notion_9", "notion_1") in pairs


@pytest.mark.asyncio
async def test_explore_neighborhood_dedupes_edges(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    # The same neighbour listed twice must not produce two identical edges.
    store.save(
        _saved_notion(
            "notion_a",
            label="A",
            related_notion_ids=["notion_b", "notion_b"],
        )
    )
    store.save(_saved_notion("notion_b", label="B"))

    result = await explore_neighborhood("notion_a", 1, store, _FakeMemoryStore())
    assert result is not None
    ab_edges = [
        e
        for e in result.edges
        if (e.source_id, e.target_id, e.edge_type)
        == ("notion_a", "notion_b", "related_notion")
    ]
    assert len(ab_edges) == 1


@pytest.mark.asyncio
async def test_explore_neighborhood_no_self_edges(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(_saved_notion("notion_a", label="A", related_notion_ids=["notion_a"]))

    result = await explore_neighborhood("notion_a", 2, store, _FakeMemoryStore())
    assert result is not None
    assert all(e.source_id != e.target_id for e in result.edges)


@pytest.mark.asyncio
async def test_explore_neighborhood_truncation_flag(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    ids = [f"notion_{i:03d}" for i in range(40)]
    for nid in ids:
        related = [rid for rid in ids if rid != nid]
        store.save(_saved_notion(nid, label=f"N{nid[-3:]}", related_notion_ids=related))

    result = await explore_neighborhood(ids[0], 4, store, _FakeMemoryStore())
    assert result is not None
    assert len(result.nodes) <= 30
    assert result.truncated is True
    assert "truncated" in format_neighborhood(result)


@pytest.mark.asyncio
async def test_explore_neighborhood_not_truncated_when_complete(tmp_path: Path) -> None:
    store = NotionStore(tmp_path / "notions.json")
    store.save(_saved_notion("notion_a", label="A", related_notion_ids=["notion_b"]))
    store.save(_saved_notion("notion_b", label="B", related_notion_ids=["notion_a"]))

    result = await explore_neighborhood("notion_a", 2, store, _FakeMemoryStore())
    assert result is not None
    assert result.truncated is False
    assert "truncated" not in format_neighborhood(result)


def test_format_neighborhood_header_shows_requested_depth() -> None:
    # Sparse graph reached only depth 1, but the header should report the
    # requested depth (3), not the max depth actually reached.
    neighborhood = GraphNeighborhood(
        seed_id="notion_a",
        seed_type="notion",
        seed_label="Alpha",
        nodes=[
            GraphNode("notion_a", "notion", "Alpha", 0, confidence=0.8),
            GraphNode("notion_b", "notion", "Beta", 1, confidence=0.7),
        ],
        edges=[GraphEdge("notion_a", "notion_b", "related_notion")],
        requested_depth=3,
    )
    text = format_neighborhood(neighborhood)
    assert "depth=3" in text


def test_repeated_decay_only_counts_the_time_since_the_last_decay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 3, 11, 12, 0, tzinfo=timezone.utc)
    store = NotionStore(tmp_path / "notions.json")
    reinforced = (now - timedelta(days=10)).isoformat()
    store.save(
        Notion(
            id="n",
            label="n",
            confidence=0.9,
            created=reinforced,
            last_reinforced=reinforced,
        )
    )

    for _ in range(8):
        monkeypatch.setattr("ego_mcp.notion.timezone_utils.now", lambda: now)
        apply_time_decay(store)
    after_ten_days = store.get_by_id("n")
    assert after_ten_days is not None
    assert after_ten_days.confidence == pytest.approx(0.9 * 0.5 ** (10 / 30))

    later = now + timedelta(days=5)
    monkeypatch.setattr("ego_mcp.notion.timezone_utils.now", lambda: later)
    apply_time_decay(NotionStore(tmp_path / "notions.json"))
    reloaded = NotionStore(tmp_path / "notions.json").get_by_id("n")
    assert reloaded is not None
    assert reloaded.confidence == pytest.approx(0.9 * 0.5 ** (15 / 30))


def test_decay_does_not_recount_the_past_of_notions_saved_by_older_versions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 3, 11, 12, 0, tzinfo=timezone.utc)
    monkeypatch.setattr("ego_mcp.notion.timezone_utils.now", lambda: now)
    path = tmp_path / "notions.json"
    old = (now - timedelta(days=60)).isoformat()
    path.write_text(
        json.dumps(
            {
                "n": {
                    "id": "n",
                    "confidence": 0.4,
                    "created": old,
                    "last_reinforced": old,
                }
            }
        ),
        encoding="utf-8",
    )

    store = NotionStore(path)
    apply_time_decay(store)

    kept = store.get_by_id("n")
    assert kept is not None
    assert kept.confidence == pytest.approx(0.4)
