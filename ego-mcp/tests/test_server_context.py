"""Tests for _server_context module to improve coverage."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from ego_mcp import timezone_utils
from ego_mcp._server_context import (
    _derive_desire_modulation,
    _find_related_forgotten_questions,
    _infer_topics_from_memories,
    _relationship_snapshot,
    _summarize_conversation_tendency,
)
from ego_mcp.config import EgoConfig
from ego_mcp.relationship import RelationshipStore
from ego_mcp.types import Category, Emotion, EmotionalTrace, Memory


def _make_memory(
    *,
    content: str = "test",
    valence: float = 0.0,
    intensity: float = 0.5,
    primary: Emotion = Emotion.CALM,
    category: Category = Category.CONVERSATION,
    ts_offset_days: float = 0,
) -> Memory:
    ts = datetime.now(timezone.utc) - timedelta(days=ts_offset_days)
    return Memory(
        id="m1",
        content=content,
        timestamp=ts.isoformat(),
        category=category,
        emotional_trace=EmotionalTrace(
            primary=primary,
            valence=valence,
            arousal=0.5,
            intensity=intensity,
        ),
        tags=["test"],
        importance=3,
    )


def _make_conversation_at(content: str, timestamp: datetime) -> Memory:
    return Memory(
        id=f"m-{content}",
        content=content,
        timestamp=timestamp.isoformat(),
        category=Category.CONVERSATION,
        emotional_trace=EmotionalTrace(primary=Emotion.CALM),
        tags=["test"],
        importance=3,
    )


@pytest.fixture
def config(tmp_path: Path) -> EgoConfig:
    return EgoConfig(
        embedding_provider="gemini",
        embedding_model="gemini-embedding-001",
        api_key="test-key",
        data_dir=tmp_path,
        companion_name="TestUser",
        workspace_dir=None,
        timezone="UTC",
    )


class TestFindRelatedForgottenQuestions:
    def test_empty_candidates(self) -> None:
        mem = MagicMock()
        result = _find_related_forgotten_questions(mem, "test", candidates=[])
        assert result == []

    def test_embedding_error_returns_empty(self) -> None:
        mem = MagicMock()
        mem.embed.side_effect = RuntimeError("embed failed")
        candidates = [{"question": "what is X?", "salience": 0.2}]
        result = _find_related_forgotten_questions(mem, "test", candidates=candidates)
        assert result == []

    def test_high_similarity_returned(self) -> None:
        mem = MagicMock()
        mem.embed.return_value = [[1.0, 0.0], [0.95, 0.05]]
        candidates = [{"question": "what is X?", "salience": 0.2}]
        result = _find_related_forgotten_questions(
            mem, "test", candidates=candidates, threshold=0.5
        )
        assert len(result) == 1
        assert result[0]["question"] == "what is X?"
        assert "band" in result[0]


class TestDeriveDesireModulation:
    @pytest.mark.asyncio
    async def test_empty_recent_with_fading_questions(self) -> None:
        mem = AsyncMock()
        mem.list_recent = AsyncMock(return_value=[])
        fading = [{"question": "why?", "importance": 4, "salience": 0.2}]
        ctx, emo, pred = await _derive_desire_modulation(
            mem, recent_memories=[], fading_important_questions=fading
        )
        assert "cognitive_coherence" in ctx
        assert emo == {}
        assert pred == {}

    @pytest.mark.asyncio
    async def test_technical_memories_boost_pattern_seeking(self) -> None:
        mems = [_make_memory(category=Category.TECHNICAL) for _ in range(3)]
        mem = AsyncMock()
        ctx, emo, pred = await _derive_desire_modulation(
            mem, recent_memories=mems, fading_important_questions=[]
        )
        assert ctx.get("pattern_seeking", 0) > 0
        assert ctx.get("predictability", 0) > 0

    @pytest.mark.asyncio
    async def test_conversation_memories_boost_resonance(self) -> None:
        mems = [_make_memory(category=Category.CONVERSATION) for _ in range(3)]
        mem = AsyncMock()
        ctx, emo, pred = await _derive_desire_modulation(
            mem, recent_memories=mems, fading_important_questions=[]
        )
        assert ctx.get("resonance", 0) > 0

    @pytest.mark.asyncio
    async def test_introspection_memories_boost_coherence(self) -> None:
        mems = [_make_memory(category=Category.INTROSPECTION) for _ in range(2)]
        mem = AsyncMock()
        ctx, emo, pred = await _derive_desire_modulation(
            mem, recent_memories=mems, fading_important_questions=[]
        )
        assert ctx.get("cognitive_coherence", 0) > 0

    @pytest.mark.asyncio
    async def test_negative_valence_emotional_modulation(self) -> None:
        mems = [_make_memory(valence=-0.4) for _ in range(3)]
        mem = AsyncMock()
        ctx, emo, pred = await _derive_desire_modulation(
            mem, recent_memories=mems, fading_important_questions=[]
        )
        assert emo.get("social_thirst", 0) > 0
        assert emo.get("cognitive_coherence", 0) > 0

    @pytest.mark.asyncio
    async def test_positive_valence_emotional_modulation(self) -> None:
        mems = [_make_memory(valence=0.4) for _ in range(3)]
        mem = AsyncMock()
        ctx, emo, pred = await _derive_desire_modulation(
            mem, recent_memories=mems, fading_important_questions=[]
        )
        assert emo.get("curiosity", 0) > 0
        assert emo.get("expression", 0) > 0

    @pytest.mark.asyncio
    async def test_anxious_memories_emotional_modulation(self) -> None:
        mems = [_make_memory(primary=Emotion.ANXIOUS) for _ in range(3)]
        mem = AsyncMock()
        ctx, emo, pred = await _derive_desire_modulation(
            mem, recent_memories=mems, fading_important_questions=[]
        )
        assert emo.get("cognitive_coherence", 0) > 0
        assert emo.get("social_thirst", 0) > 0

    @pytest.mark.asyncio
    async def test_surprise_prediction_error(self) -> None:
        mems = [_make_memory(primary=Emotion.SURPRISED, intensity=0.8)]
        mem = AsyncMock()
        ctx, emo, pred = await _derive_desire_modulation(
            mem, recent_memories=mems, fading_important_questions=[]
        )
        assert pred.get("curiosity", 0) > 0

    @pytest.mark.asyncio
    async def test_fading_questions_with_recent(self) -> None:
        mems = [_make_memory()]
        fading = [{"question": "why?", "importance": 4, "salience": 0.2}]
        mem = AsyncMock()
        ctx, emo, pred = await _derive_desire_modulation(
            mem, recent_memories=mems, fading_important_questions=fading
        )
        assert ctx.get("cognitive_coherence", 0) > 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("memories", "fading", "expected"),
        [
            # Below each threshold nothing is modulated.
            ([_make_memory(category=Category.TECHNICAL)] * 2, 0, ({}, {}, {})),
            ([_make_memory(category=Category.CONVERSATION)] * 2, 0, ({}, {}, {})),
            ([_make_memory(category=Category.INTROSPECTION)], 0, ({}, {}, {})),
            ([_make_memory(valence=-0.19)], 0, ({}, {}, {})),
            ([_make_memory(valence=0.19)], 0, ({}, {}, {})),
            ([_make_memory(primary=Emotion.ANXIOUS)], 0, ({}, {}, {})),
            # At the threshold.
            (
                [_make_memory(category=Category.TECHNICAL)] * 3,
                0,
                ({"pattern_seeking": 0.08, "predictability": 0.06}, {}, {}),
            ),
            (
                [_make_memory(category=Category.CONVERSATION)] * 3,
                0,
                ({"resonance": 0.06, "social_thirst": -0.04}, {}, {}),
            ),
            (
                [_make_memory(category=Category.INTROSPECTION)] * 2,
                0,
                ({"cognitive_coherence": 0.07}, {}, {}),
            ),
            (
                [_make_memory(valence=-0.2)],
                0,
                ({}, {"social_thirst": 0.10, "cognitive_coherence": 0.07}, {}),
            ),
            (
                [_make_memory(valence=0.2)],
                0,
                ({}, {"curiosity": 0.06, "expression": 0.04}, {}),
            ),
            (
                [_make_memory(primary=Emotion.ANXIOUS)] * 2,
                0,
                ({}, {"cognitive_coherence": 0.06, "social_thirst": 0.04}, {}),
            ),
            # Anxiety adds to low valence, and both of its parts are capped.
            (
                [
                    _make_memory(
                        category=Category.DAILY, primary=Emotion.ANXIOUS, valence=-0.6
                    )
                ]
                * 5,
                0,
                ({}, {"social_thirst": 0.18, "cognitive_coherence": 0.17}, {}),
            ),
            # The strongest surprise counts, not their sum.
            (
                [
                    _make_memory(primary=Emotion.SURPRISED, intensity=0.5),
                    _make_memory(primary=Emotion.FRUSTRATED, intensity=0.2),
                ],
                0,
                ({}, {}, {"curiosity": 0.13}),
            ),
            (
                [_make_memory(primary=Emotion.EXCITED, intensity=1.0)],
                0,
                ({}, {}, {"curiosity": 0.20}),
            ),
            # Fading questions, alone and capped on top of introspection.
            ([], 2, ({"cognitive_coherence": 0.08}, {}, {})),
            ([], 4, ({"cognitive_coherence": 0.12}, {}, {})),
            (
                [_make_memory(category=Category.INTROSPECTION)] * 2,
                4,
                ({"cognitive_coherence": 0.19}, {}, {}),
            ),
        ],
    )
    async def test_strengths_and_thresholds(
        self,
        memories: list[Memory],
        fading: int,
        expected: tuple[dict[str, float], dict[str, float], dict[str, float]],
    ) -> None:
        result = await _derive_desire_modulation(
            AsyncMock(),
            recent_memories=memories,
            fading_important_questions=[{"question": "why?"}] * fading,
        )
        for actual, wanted in zip(result, expected, strict=True):
            assert actual == pytest.approx(wanted)


class TestInferTopicsFromMemories:
    def test_technical_memory(self) -> None:
        mems = [_make_memory(content="fix the code bug")]
        preferred, sensitive = _infer_topics_from_memories(mems)
        assert "technical" in preferred

    def test_sensitive_topic_detection(self) -> None:
        mems = [
            _make_memory(
                content="the code deployment failed",
                primary=Emotion.SAD,
                valence=-0.5,
            )
        ]
        preferred, sensitive = _infer_topics_from_memories(mems)
        assert "technical" in sensitive


class TestRelationshipSnapshot:
    @pytest.mark.asyncio
    async def test_basic_snapshot(self, config: EgoConfig) -> None:
        mem = AsyncMock()
        mem.list_recent = AsyncMock(return_value=[])
        result = await _relationship_snapshot(config, mem, "TestUser")
        assert "TestUser" in result
        assert "steady ground between you" in result
        assert "trust=" not in result

    @pytest.mark.asyncio
    async def test_snapshot_words_relationship_without_digits(
        self,
        config: EgoConfig,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        now = datetime(2026, 7, 2, 12, tzinfo=timezone.utc)
        monkeypatch.setattr(timezone_utils, "now", lambda: now)
        store = RelationshipStore(config.data_dir / "relationships" / "models.json")
        store.update(
            "TestUser",
            {
                "trust_level": 0.52,
                "first_interaction": "2026-06-01T12:00:00+00:00",
                "last_interaction": "2026-06-11T12:00:00+00:00",
                "total_interactions": 12,
                "shared_episode_ids": ["ep-alpha", "ep-beta", "ep-gamma"],
            },
        )
        mem = AsyncMock()
        mem.list_recent = AsyncMock(
            return_value=[
                _make_conversation_at(
                    "TestUser asked about code",
                    now - timedelta(days=1),
                )
            ]
        )

        result = await _relationship_snapshot(config, mem, "TestUser")

        assert result == (
            "TestUser: steady ground between you; "
            "a growing history, a few shared chapters; "
            "usually calm between you; "
            "last shared moment about three weeks ago; "
            "they've come up once or twice this week."
        )
        assert re.search(r"\d", result) is None
        assert "trust=" not in result
        assert "interactions=" not in result
        assert "shared_episodes=" not in result
        assert "last_interaction=" not in result
        assert "recent_frequency=" not in result
        assert "mentions in last 7d" not in result
        assert "conversations in last 7d" not in result

    @pytest.mark.asyncio
    async def test_snapshot_omits_empty_episode_and_last_interaction_clauses(
        self,
        config: EgoConfig,
    ) -> None:
        mem = AsyncMock()
        mem.list_recent = AsyncMock(return_value=[])

        result = await _relationship_snapshot(config, mem, "Stranger")

        assert result.startswith(
            "Stranger: steady ground between you; still new to each other"
        )
        assert "shared chapters" not in result
        assert "last shared moment" not in result


class TestSummarizeConversationTendencyFrequencyWords:
    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("count", "expected"),
        [
            (0, "quiet on that front lately"),
            (1, "they've come up once or twice this week"),
            (2, "they've come up once or twice this week"),
            (3, "they've been a steady presence this week"),
            (6, "they've been a steady presence this week"),
            (7, "they've been woven through the week"),
        ],
    )
    async def test_person_mention_frequency_words(
        self,
        count: int,
        expected: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        now = datetime(2026, 7, 2, 12, tzinfo=timezone.utc)
        monkeypatch.setattr(timezone_utils, "now", lambda: now)
        memories = [
            _make_conversation_at(
                "TestUser older note",
                now - timedelta(days=8),
            )
        ]
        memories.extend(
            _make_conversation_at(
                f"TestUser recent note {idx}",
                now - timedelta(days=1),
            )
            for idx in range(count)
        )
        mem = AsyncMock()
        mem.list_recent = AsyncMock(return_value=memories)

        frequency, _, _, _ = await _summarize_conversation_tendency(
            mem,
            "TestUser",
        )

        assert frequency == expected

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("count", "expected"),
        [
            (0, "a quiet week for conversation"),
            (1, "a few conversations this week"),
            (2, "a few conversations this week"),
            (3, "a steady week of conversation"),
            (6, "a steady week of conversation"),
            (7, "a talkative week"),
        ],
    )
    async def test_general_conversation_frequency_words(
        self,
        count: int,
        expected: str,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        now = datetime(2026, 7, 2, 12, tzinfo=timezone.utc)
        monkeypatch.setattr(timezone_utils, "now", lambda: now)
        memories = [_make_conversation_at("older chat", now - timedelta(days=8))]
        memories.extend(
            _make_conversation_at(
                f"recent chat {idx}",
                now - timedelta(days=1),
            )
            for idx in range(count)
        )
        mem = AsyncMock()
        mem.list_recent = AsyncMock(return_value=memories)

        frequency, _, _, _ = await _summarize_conversation_tendency(
            mem,
            "TestUser",
        )

        assert frequency == expected


def test_derived_reader_is_built_fresh_for_the_configured_data_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The nightly batch replaces derived files, so the reader is never cached."""
    from ego_mcp._server_context import _derived_reader

    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("EGO_MCP_DATA_DIR", str(tmp_path))
    config = EgoConfig.from_env()

    first = _derived_reader(config)
    second = _derived_reader(config)

    assert first is not second
    assert first.surfaced_path == tmp_path / "derived" / "surfaced.json"


@pytest.mark.parametrize(
    ("content", "topics"),
    [
        ("the latest contest", []),
        ("they explained the airplane", []),
        ("we tested the MCPサーバー", ["technical"]),
        ("レコードを聴いてコンテストに出た", []),
        ("コードのバグを直した", ["technical"]),
        ("来週の予定を立てた", ["planning"]),
        ("助けてくれて感謝している", ["relationship"]),
        ("ピアノを学び始めた", ["learning"]),
    ],
)
def test_topics_are_whole_words_in_both_languages(
    content: str, topics: list[str]
) -> None:
    preferred, _sensitive = _infer_topics_from_memories([_make_memory(content=content)])
    assert preferred == topics
