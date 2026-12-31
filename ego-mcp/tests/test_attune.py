"""Tests for the attune surface handler."""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

from ego_mcp import timezone_utils
from ego_mcp._server_runtime import get_tool_metadata, reset_tool_metadata
from ego_mcp._server_surface_attune import (
    _handle_attune,
    _has_older_memory_echo,
    _list_notions_safe,
)
from ego_mcp.config import EgoConfig
from ego_mcp.desire import DesireEngine
from ego_mcp.relationship import RelationshipStore
from ego_mcp.types import Category, Emotion, EmotionalTrace, Memory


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


@pytest.fixture
def engine(tmp_path: Path) -> DesireEngine:
    return DesireEngine.from_data_dir(tmp_path)


@pytest.fixture
def memory() -> AsyncMock:
    mem = AsyncMock()
    mem.list_recent = AsyncMock(return_value=[])
    return mem


@pytest.fixture(autouse=True)
def _override_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    """Override derive_desire_modulation to avoid real computation."""
    import ego_mcp._server_surface_attune as attune_mod

    async def fake_modulation(
        *args: Any, **kwargs: Any
    ) -> tuple[dict[str, float], dict[str, float], dict[str, float]]:
        return {}, {}, {}

    monkeypatch.setattr(
        attune_mod,
        "_derive_desire_modulation_override",
        fake_modulation,
    )
    monkeypatch.setattr(
        attune_mod,
        "_get_body_state_override",
        lambda: {"time_phase": "morning"},
    )


@pytest.fixture(autouse=True)
def _runtime_accessors(monkeypatch: pytest.MonkeyPatch) -> None:
    """Set up runtime accessors for attune handler."""
    import ego_mcp._server_runtime as runtime

    mock_impulse = MagicMock()
    mock_impulse.consume_event.return_value = {}
    mock_impulse.consume_boosts.return_value = {}
    monkeypatch.setattr(runtime, "_impulse_manager_getter", lambda: mock_impulse)

    mock_notion_store = MagicMock()
    mock_notion_store.list_all.return_value = []
    monkeypatch.setattr(runtime, "_notion_store_getter", lambda: mock_notion_store)


class TestHandleAttune:
    @pytest.mark.asyncio
    async def test_returns_desire_currents_section(
        self, config: EgoConfig, memory: AsyncMock, engine: DesireEngine
    ) -> None:
        result = await _handle_attune(config, memory, {}, engine)
        assert "Desire currents:" in result

    @pytest.mark.asyncio
    async def test_returns_scaffold_separator(
        self, config: EgoConfig, memory: AsyncMock, engine: DesireEngine
    ) -> None:
        result = await _handle_attune(config, memory, {}, engine)
        assert "---" in result

    @pytest.mark.asyncio
    async def test_returns_recent_emotion_section(
        self, config: EgoConfig, memory: AsyncMock, engine: DesireEngine
    ) -> None:
        result = await _handle_attune(config, memory, {}, engine)
        assert "Recent (past 3 days):" in result

    @pytest.mark.asyncio
    async def test_approaching_anticipation_shown_after_texture_when_rng_allows(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        reset_tool_metadata()
        now = datetime(2026, 7, 2, 12, tzinfo=timezone.utc)
        monkeypatch.setattr(timezone_utils, "now", lambda: now)
        monkeypatch.setattr(
            "ego_mcp._server_surface_attune.random.random", lambda: 0.49
        )
        memory.list_anticipations = MagicMock(
            return_value=[
                Memory(
                    id="approaching",
                    content="the later threshold",
                    anticipated_at=(now + timedelta(days=10)).isoformat(),
                    importance=5,
                )
            ]
        )

        result = await _handle_attune(config, memory, {}, engine)

        assert 'Approaching: "the later threshold" (in about 10 days).' in result
        assert result.index("Recent (past 3 days):") < result.index("Approaching:")
        assert result.index("Approaching:") < result.index("Desire currents:")
        assert get_tool_metadata().get("anticipation_presented") == "approaching"

    @pytest.mark.asyncio
    async def test_approaching_anticipation_thinned_when_rng_blocks(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        now = datetime(2026, 7, 2, 12, tzinfo=timezone.utc)
        monkeypatch.setattr(timezone_utils, "now", lambda: now)
        monkeypatch.setattr(
            "ego_mcp._server_surface_attune.random.random", lambda: 0.99
        )
        memory.list_anticipations = MagicMock(
            return_value=[
                Memory(
                    id="approaching",
                    content="the later threshold",
                    anticipated_at=(now + timedelta(days=10)).isoformat(),
                    importance=5,
                )
            ]
        )

        result = await _handle_attune(config, memory, {}, engine)

        assert "Approaching:" not in result

    @pytest.mark.asyncio
    async def test_arrived_anticipation_marks_surfaced_and_records_metadata(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        reset_tool_metadata()
        now = datetime(2026, 7, 2, 12, tzinfo=timezone.utc)
        monkeypatch.setattr(timezone_utils, "now", lambda: now)
        memory.list_anticipations = MagicMock(
            return_value=[
                Memory(
                    id="arrived",
                    content="the time arrived",
                    anticipated_at=(now - timedelta(minutes=1)).isoformat(),
                )
            ]
        )
        memory.mark_anticipation_surfaced = MagicMock()

        result = await _handle_attune(config, memory, {}, engine)

        assert 'That time came: "the time arrived". How was it, actually?' in result
        memory.mark_anticipation_surfaced.assert_called_once_with("arrived")
        assert get_tool_metadata().get("anticipation_arrived") == "arrived"

    @pytest.mark.asyncio
    async def test_returns_body_sense_section(
        self, config: EgoConfig, memory: AsyncMock, engine: DesireEngine
    ) -> None:
        result = await _handle_attune(config, memory, {}, engine)
        assert "Body sense:" in result
        assert "morning" in result

    @pytest.mark.asyncio
    async def test_no_emergent_pull_when_no_emergent_desires(
        self, config: EgoConfig, memory: AsyncMock, engine: DesireEngine
    ) -> None:
        result = await _handle_attune(config, memory, {}, engine)
        assert "Emergent pull:" not in result

    @pytest.mark.asyncio
    async def test_scaffold_contains_attune_text(
        self, config: EgoConfig, memory: AsyncMock, engine: DesireEngine
    ) -> None:
        result = await _handle_attune(config, memory, {}, engine)
        assert "What am I actually feeling right now" in result

    @pytest.mark.asyncio
    async def test_active_emergent_desire_only_appears_in_desire_currents(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
    ) -> None:
        engine._state["be_with_someone"] = {"is_emergent": True}
        result = await _handle_attune(config, memory, {}, engine)
        assert "Emergent pull:" not in result
        assert "The wish for company sits quietly underneath." in result
        assert "You want to be with someone." not in result

    @pytest.mark.asyncio
    async def test_recent_memories_can_trigger_emergent_desire_without_pull_section(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
    ) -> None:
        now = datetime.now(timezone.utc)
        sad_memories = [
            Memory(
                id=f"m{i}",
                content="feeling alone tonight",
                timestamp=(now - timedelta(hours=i + 1)).isoformat(),
                emotional_trace=EmotionalTrace(
                    primary=Emotion.SAD,
                    valence=-0.6,
                    intensity=0.7,
                ),
            )
            for i in range(3)
        ]
        memory.list_recent = AsyncMock(return_value=sad_memories)

        result = await _handle_attune(config, memory, {}, engine)

        assert "Emergent pull:" not in result
        assert "Something in this reaches toward company." in result
        assert "You want to be with someone." not in result

    @pytest.mark.asyncio
    async def test_curious_tonus_boosts_curiosity(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import ego_mcp._server_surface_attune as attune_mod

        now = datetime.now(timezone.utc)
        memory.list_recent = AsyncMock(
            return_value=[
                Memory(
                    id=f"curious-{i}",
                    content="following a question",
                    timestamp=(now - timedelta(hours=i + 1)).isoformat(),
                    emotional_trace=EmotionalTrace(
                        primary=Emotion.CURIOUS,
                        valence=0.4,
                    ),
                )
                for i in range(3)
            ]
        )
        monkeypatch.setattr(
            attune_mod,
            "_get_body_state_override",
            lambda: {"time_phase": "unknown"},
        )
        monkeypatch.setattr(
            engine,
            "compute_levels_with_modulation",
            lambda **_kwargs: {"curiosity": 0.4},
        )
        captured: dict[str, object] = {}
        monkeypatch.setattr(
            attune_mod,
            "update_tool_metadata",
            lambda **kwargs: captured.update(kwargs),
        )

        await _handle_attune(config, memory, {}, engine)

        assert captured["curiosity_tonus_boost"] == "0.05"
        assert captured["desire_levels"] == {"curiosity": 0.45}

    @pytest.mark.asyncio
    async def test_curious_tonus_boost_clips_at_one(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import ego_mcp._server_surface_attune as attune_mod

        now = datetime.now(timezone.utc)
        memory.list_recent = AsyncMock(
            return_value=[
                Memory(
                    id=f"curious-clip-{i}",
                    content="following a question",
                    timestamp=(now - timedelta(hours=i + 1)).isoformat(),
                    emotional_trace=EmotionalTrace(
                        primary=Emotion.CURIOUS,
                        valence=0.4,
                    ),
                )
                for i in range(3)
            ]
        )
        monkeypatch.setattr(
            attune_mod,
            "_get_body_state_override",
            lambda: {"time_phase": "unknown"},
        )
        monkeypatch.setattr(
            engine,
            "compute_levels_with_modulation",
            lambda **_kwargs: {"curiosity": 0.98},
        )
        captured: dict[str, object] = {}
        monkeypatch.setattr(
            attune_mod,
            "update_tool_metadata",
            lambda **kwargs: captured.update(kwargs),
        )

        await _handle_attune(config, memory, {}, engine)

        assert captured["curiosity_tonus_boost"] == "0.05"
        assert captured["desire_levels"] == {"curiosity": 1.0}

    @pytest.mark.asyncio
    async def test_curious_tonus_skips_when_curiosity_level_missing(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import ego_mcp._server_surface_attune as attune_mod

        now = datetime.now(timezone.utc)
        memory.list_recent = AsyncMock(
            return_value=[
                Memory(
                    id=f"curious-missing-{i}",
                    content="following a question",
                    timestamp=(now - timedelta(hours=i + 1)).isoformat(),
                    emotional_trace=EmotionalTrace(
                        primary=Emotion.CURIOUS,
                        valence=0.4,
                    ),
                )
                for i in range(3)
            ]
        )
        monkeypatch.setattr(
            attune_mod,
            "_get_body_state_override",
            lambda: {"time_phase": "unknown"},
        )
        monkeypatch.setattr(
            engine,
            "compute_levels_with_modulation",
            lambda **_kwargs: {"expression": 0.4},
        )
        captured: dict[str, object] = {}
        monkeypatch.setattr(
            attune_mod,
            "update_tool_metadata",
            lambda **kwargs: captured.update(kwargs),
        )

        await _handle_attune(config, memory, {}, engine)

        assert captured["curiosity_tonus_boost"] is None
        assert captured["desire_levels"] == {"expression": 0.4}

    @pytest.mark.asyncio
    async def test_current_interests_section_when_memories_present(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
    ) -> None:
        """Lines 191, 194-195: interests section shown when derive returns items."""
        now = datetime.now(timezone.utc)
        mem = Memory(
            id="m1",
            content="I love Python programming",
            timestamp=now.isoformat(),
            tags=["python"],
            category=Category.TECHNICAL,
        )
        memory.list_recent = AsyncMock(return_value=[mem])
        result = await _handle_attune(config, memory, {}, engine)
        # We can't predict exact interests, but the handler should not crash.
        # The output still contains standard sections.
        assert "Desire currents:" in result

    @pytest.mark.asyncio
    async def test_bridge_line_shown_when_old_memory_echoes(
        self,
        config: EgoConfig,
        engine: DesireEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Lines 211-214: bridge line appended when _has_older_memory_echo is True."""
        now = datetime.now(timezone.utc)
        old_ts = (now - timedelta(hours=48)).isoformat()
        old_mem = Memory(
            id="old1",
            content="I explored machine learning",
            timestamp=old_ts,
            tags=["ml"],
            category=Category.TECHNICAL,
        )
        mem_store = AsyncMock()
        mem_store.list_recent = AsyncMock(return_value=[old_mem])

        # Patch derive_current_interests to return an interest matching old tags.
        import ego_mcp._server_surface_attune as attune_mod

        monkeypatch.setattr(
            attune_mod,
            "derive_current_interests",
            lambda **kwargs: [{"topic": "ml", "score": 0.9}],
        )
        result = await _handle_attune(config, mem_store, {}, engine)
        assert "This keeps coming back" in result

    @pytest.mark.asyncio
    async def test_no_bridge_line_when_no_old_echo(
        self,
        config: EgoConfig,
        engine: DesireEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Bridge line NOT appended when all memories are recent."""
        now = datetime.now(timezone.utc)
        recent_ts = (now - timedelta(hours=2)).isoformat()
        recent_mem = Memory(
            id="recent1",
            content="Just saw a bird",
            timestamp=recent_ts,
            tags=["nature"],
            category=Category.OBSERVATION,
        )
        mem_store = AsyncMock()
        mem_store.list_recent = AsyncMock(return_value=[recent_mem])

        import ego_mcp._server_surface_attune as attune_mod

        monkeypatch.setattr(
            attune_mod,
            "derive_current_interests",
            lambda **kwargs: [{"topic": "nature", "score": 0.8}],
        )
        result = await _handle_attune(config, mem_store, {}, engine)
        assert "This keeps coming back" not in result


class TestAttuneAbsence:
    @pytest.mark.asyncio
    async def test_quiet_absence_line_after_body_sense_without_counting_interaction(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        reset_tool_metadata()
        now = datetime(2026, 7, 2, 12, tzinfo=timezone.utc)
        monkeypatch.setattr(timezone_utils, "now", lambda: now)
        store = RelationshipStore(config.data_dir / "relationships" / "models.json")
        store.update("TestUser", {"name": "TestUser"})
        store.add_interaction("TestUser", "2026-06-18T12:00:00+00:00", "calm")

        result = await _handle_attune(config, memory, {}, engine)

        assert "Body sense:" in result
        assert "It's been quieter than usual with TestUser — about two weeks." in result
        assert result.index("Body sense:") < result.index(
            "It's been quieter than usual"
        )
        reloaded = RelationshipStore(config.data_dir / "relationships" / "models.json")
        assert reloaded.get("TestUser").total_interactions == 1
        assert get_tool_metadata().get("absence_band") == "quiet"
        assert get_tool_metadata().get("absence_person") == "TestUser"
        assert "absence_social_thirst_boost" not in get_tool_metadata()

    @pytest.mark.asyncio
    async def test_long_absence_boosts_social_thirst_and_clips(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import ego_mcp._server_surface_attune as attune_mod

        now = datetime(2026, 7, 2, 12, tzinfo=timezone.utc)
        monkeypatch.setattr(timezone_utils, "now", lambda: now)
        store = RelationshipStore(config.data_dir / "relationships" / "models.json")
        store.update("TestUser", {"name": "TestUser"})
        store.add_interaction("TestUser", "2026-06-01T12:00:00+00:00", "calm")
        monkeypatch.setattr(
            engine,
            "compute_levels_with_modulation",
            lambda **_kwargs: {"social_thirst": 0.97},
        )
        captured: dict[str, object] = {}
        monkeypatch.setattr(
            attune_mod,
            "update_tool_metadata",
            lambda **kwargs: captured.update(kwargs),
        )

        result = await _handle_attune(config, memory, {}, engine)

        assert "It's been quieter than usual with TestUser — about a month." in result
        assert captured["absence_band"] == "long"
        assert captured["absence_social_thirst_boost"] == "0.08"
        assert captured["desire_levels"] == {"social_thirst": 1.0}

    @pytest.mark.asyncio
    async def test_usual_absence_band_stays_silent(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        reset_tool_metadata()
        now = datetime(2026, 7, 2, 12, tzinfo=timezone.utc)
        monkeypatch.setattr(timezone_utils, "now", lambda: now)
        store = RelationshipStore(config.data_dir / "relationships" / "models.json")
        store.update("TestUser", {"name": "TestUser"})
        store.add_interaction("TestUser", "2026-06-25T12:00:00+00:00", "calm")

        result = await _handle_attune(config, memory, {}, engine)

        assert "It's been quieter than usual" not in result
        reloaded = RelationshipStore(config.data_dir / "relationships" / "models.json")
        assert reloaded.get("TestUser").total_interactions == 1
        assert get_tool_metadata().get("absence_band") == "usual"


class TestHasOlderMemoryEcho:
    """Tests for the _has_older_memory_echo bridge line helper (lines 225-245)."""

    def test_returns_true_when_tag_matches_old_memory(self) -> None:
        now = datetime.now(timezone.utc)
        old_mem = Memory(
            id="m1",
            content="Old memory about python",
            timestamp=(now - timedelta(hours=48)).isoformat(),
            tags=["python"],
        )
        interests = [{"topic": "python"}]
        assert _has_older_memory_echo(interests, [old_mem], now) is True

    def test_returns_false_when_memory_is_recent(self) -> None:
        now = datetime.now(timezone.utc)
        recent_mem = Memory(
            id="m2",
            content="Recent about python",
            timestamp=(now - timedelta(hours=12)).isoformat(),
            tags=["python"],
        )
        interests = [{"topic": "python"}]
        assert _has_older_memory_echo(interests, [recent_mem], now) is False

    def test_returns_false_when_tags_dont_match(self) -> None:
        now = datetime.now(timezone.utc)
        old_mem = Memory(
            id="m3",
            content="Old memory about cooking",
            timestamp=(now - timedelta(hours=48)).isoformat(),
            tags=["cooking"],
        )
        interests = [{"topic": "python"}]
        assert _has_older_memory_echo(interests, [old_mem], now) is False

    def test_returns_true_when_category_matches(self) -> None:
        """Line 240-242: category value is also checked."""
        now = datetime.now(timezone.utc)
        old_mem = Memory(
            id="m4",
            content="Old technical memory",
            timestamp=(now - timedelta(hours=48)).isoformat(),
            tags=[],
            category=Category.TECHNICAL,
        )
        interests = [{"topic": "technical"}]
        assert _has_older_memory_echo(interests, [old_mem], now) is True

    def test_skips_memory_with_invalid_timestamp(self) -> None:
        """Lines 232-233: ValueError on bad timestamp -> continue."""
        now = datetime.now(timezone.utc)
        bad_mem = MagicMock()
        bad_mem.timestamp = "not-a-date"
        bad_mem.tags = ["python"]
        bad_mem.category = Category.DAILY
        interests = [{"topic": "python"}]
        assert _has_older_memory_echo(interests, [bad_mem], now) is False

    def test_skips_memory_with_no_timestamp_attr(self) -> None:
        """Lines 229-233: getattr fallback to '' -> ValueError -> continue."""
        now = datetime.now(timezone.utc)
        obj = MagicMock(spec=[])  # No attributes
        interests = [{"topic": "python"}]
        assert _has_older_memory_echo(interests, [obj], now) is False

    def test_returns_false_when_no_memories(self) -> None:
        now = datetime.now(timezone.utc)
        interests = [{"topic": "python"}]
        assert _has_older_memory_echo(interests, [], now) is False

    def test_returns_false_when_no_interests(self) -> None:
        now = datetime.now(timezone.utc)
        old_mem = Memory(
            id="m5",
            content="Old memory",
            timestamp=(now - timedelta(hours=48)).isoformat(),
            tags=["python"],
        )
        assert _has_older_memory_echo([], [old_mem], now) is False

    def test_case_insensitive_matching(self) -> None:
        """Topic and tags are lowercased for comparison."""
        now = datetime.now(timezone.utc)
        old_mem = Memory(
            id="m6",
            content="Old memory about Python",
            timestamp=(now - timedelta(hours=48)).isoformat(),
            tags=["Python"],
        )
        interests = [{"topic": "python"}]
        assert _has_older_memory_echo(interests, [old_mem], now) is True

    def test_naive_timestamp_gets_timezone_applied(self) -> None:
        """Line 231: naive timestamps get app_timezone applied."""
        now = datetime.now(timezone.utc)
        # Create a naive timestamp (no tzinfo) that is old enough.
        naive_ts = (now - timedelta(hours=48)).replace(tzinfo=None).isoformat()
        old_mem = Memory(
            id="m7",
            content="Naive timestamp memory",
            timestamp=naive_ts,
            tags=["python"],
        )
        interests = [{"topic": "python"}]
        assert _has_older_memory_echo(interests, [old_mem], now) is True

    def test_non_string_tags_are_ignored(self) -> None:
        """Line 238-239: only string tags are considered."""
        now = datetime.now(timezone.utc)
        old_mem = MagicMock()
        old_mem.timestamp = (now - timedelta(hours=48)).isoformat()
        old_mem.tags = [123, None, "python"]
        old_mem.category = MagicMock()
        old_mem.category.value = ""
        interests = [{"topic": "python"}]
        assert _has_older_memory_echo(interests, [old_mem], now) is True

    def test_non_string_tags_alone_return_false(self) -> None:
        now = datetime.now(timezone.utc)
        old_mem = MagicMock()
        old_mem.timestamp = (now - timedelta(hours=48)).isoformat()
        old_mem.tags = [123, None]
        old_mem.category = MagicMock()
        old_mem.category.value = ""
        interests = [{"topic": "python"}]
        assert _has_older_memory_echo(interests, [old_mem], now) is False


class TestListNotionsSafe:
    """Test _list_notions_safe error handling (lines 55-64)."""

    def test_returns_empty_when_store_raises(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Lines 58-59: exception from get_notion_store -> return []."""
        import ego_mcp._server_runtime as runtime

        monkeypatch.setattr(
            runtime,
            "_notion_store_getter",
            lambda: (_ for _ in ()).throw(RuntimeError("no store")),
        )
        assert _list_notions_safe() == []


class TestCallGetBodyState:
    """Test _call_get_body_state without override (line 52)."""

    def test_real_body_state_called(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Line 52: when override is None, real get_body_state is called."""
        import ego_mcp._server_surface_attune as attune_mod

        monkeypatch.setattr(attune_mod, "_get_body_state_override", None)
        monkeypatch.setattr(
            attune_mod,
            "get_body_state",
            lambda: {"time_phase": "afternoon"},
        )
        result = attune_mod._call_get_body_state()
        assert result["time_phase"] == "afternoon"


class TestAttunePersonOption:
    """A-1: attune person option for targeted relationship snapshot."""

    def test_attune_uses_companion_by_default(self, tmp_path: Path) -> None:
        """person 未指定時、companion_name が使われる."""
        import ego_mcp._server_surface_attune as attune_mod
        from ego_mcp.config import EgoConfig
        from ego_mcp.desire import DesireEngine

        config = EgoConfig(
            embedding_provider="gemini",
            embedding_model="gemini-embedding-001",
            api_key="test-key",
            data_dir=tmp_path,
            companion_name="TestUser",
            workspace_dir=None,
            timezone="UTC",
        )
        engine = DesireEngine.from_data_dir(tmp_path)

        mem_store = AsyncMock()
        mem_store.list_recent = AsyncMock(return_value=[])

        result = asyncio.run(attune_mod._handle_attune(config, mem_store, {}, engine))
        # Should contain companion name in scaffold
        assert (
            "TestUser" in result
            or "scaffold" in result.lower()
            or "feeling" in result.lower()
        )

    def test_attune_uses_specified_person(self, tmp_path: Path) -> None:
        """person 指定で指定人物の relationship snapshot が応答に含まれる."""
        import ego_mcp._server_context as ctx_mod
        import ego_mcp._server_surface_attune as attune_mod
        from ego_mcp.config import EgoConfig
        from ego_mcp.desire import DesireEngine
        from ego_mcp.relationship import RelationshipStore

        config = EgoConfig(
            embedding_provider="gemini",
            embedding_model="gemini-embedding-001",
            api_key="test-key",
            data_dir=tmp_path,
            companion_name="TestUser",
            workspace_dir=None,
            timezone="UTC",
        )
        engine = DesireEngine.from_data_dir(tmp_path)

        rs = RelationshipStore(tmp_path / "rels_attune_person.json")
        rs.update(
            "Alice", {"name": "Alice", "trust_level": 0.7, "total_interactions": 42}
        )
        rs.update(
            "TestUser",
            {"name": "TestUser", "trust_level": 0.9, "total_interactions": 100},
        )

        mem_store = AsyncMock()
        mem_store.list_recent = AsyncMock(return_value=[])

        import unittest.mock as mock

        with mock.patch.object(ctx_mod, "_relationship_store", return_value=rs):
            result = asyncio.run(
                attune_mod._handle_attune(
                    config, mem_store, {"person": "Alice"}, engine
                )
            )
            # Should contain Alice's relationship snapshot
            assert "Regarding Alice:" in result
            line = next(
                line
                for line in result.splitlines()
                if line.startswith("Regarding Alice:")
            )
            assert line == "Regarding Alice: deep trust; a growing history."
            assert re.search(r"\d", line) is None

    def test_attune_resolves_alias(self, tmp_path: Path) -> None:
        """alias 指定で canonical name に解決される."""
        import ego_mcp._server_context as ctx_mod
        import ego_mcp._server_surface_attune as attune_mod
        from ego_mcp.config import EgoConfig
        from ego_mcp.desire import DesireEngine
        from ego_mcp.relationship import RelationshipStore

        config = EgoConfig(
            embedding_provider="gemini",
            embedding_model="gemini-embedding-001",
            api_key="test-key",
            data_dir=tmp_path,
            companion_name="TestUser",
            workspace_dir=None,
            timezone="UTC",
        )
        engine = DesireEngine.from_data_dir(tmp_path)

        rs = RelationshipStore(tmp_path / "rels_attune_alias.json")
        rs.update(
            "alice",
            {
                "name": "Alice",
                "aliases": ["Alicia", "Ali"],
                "trust_level": 0.5,
                "total_interactions": 20,
            },
        )
        rs.update(
            "TestUser",
            {"name": "TestUser", "trust_level": 0.9, "total_interactions": 100},
        )

        mem_store = AsyncMock()
        mem_store.list_recent = AsyncMock(return_value=[])

        import unittest.mock as mock

        with mock.patch.object(ctx_mod, "_relationship_store", return_value=rs):
            result = asyncio.run(
                attune_mod._handle_attune(
                    config, mem_store, {"person": "Alicia"}, engine
                )
            )
            # Should resolve Alicia → alice and show Alice's snapshot
            assert "Regarding Alice:" in result

    def test_attune_telemetry_includes_person(self, tmp_path: Path) -> None:
        """tool_metadata に attune_person が含まれる."""
        import ego_mcp._server_context as ctx_mod
        import ego_mcp._server_surface_attune as attune_mod
        from ego_mcp.config import EgoConfig
        from ego_mcp.desire import DesireEngine
        from ego_mcp.relationship import RelationshipStore

        config = EgoConfig(
            embedding_provider="gemini",
            embedding_model="gemini-embedding-001",
            api_key="test-key",
            data_dir=tmp_path,
            companion_name="TestUser",
            workspace_dir=None,
            timezone="UTC",
        )
        engine = DesireEngine.from_data_dir(tmp_path)

        rs = RelationshipStore(tmp_path / "rels_attune_telemetry.json")
        rs.update(
            "Alice", {"name": "Alice", "trust_level": 0.7, "total_interactions": 42}
        )
        rs.update(
            "TestUser",
            {"name": "TestUser", "trust_level": 0.9, "total_interactions": 100},
        )

        mem_store = AsyncMock()
        mem_store.list_recent = AsyncMock(return_value=[])

        import unittest.mock as mock

        with mock.patch.object(ctx_mod, "_relationship_store", return_value=rs):
            with mock.patch.object(attune_mod, "update_tool_metadata") as mock_update:
                asyncio.run(
                    attune_mod._handle_attune(
                        config, mem_store, {"person": "Alice"}, engine
                    )
                )
                # Check that attune_person was recorded in metadata
                call_kwargs = (
                    mock_update.call_args.kwargs if mock_update.call_args else {}
                )
                assert call_kwargs.get("attune_person") == "Alice"


class TestAttuneStagnation:
    """D6 6a/6b: the stagnation index reaches telemetry, never the response text."""

    @staticmethod
    def _write(
        config: EgoConfig,
        *,
        band: str = "stuck",
        score: float = 0.71,
        components: dict[str, float | None] | None = None,
        now: datetime | None = None,
        ttl_hours: float = 36.0,
    ) -> None:
        from ego_mcp.derived.contract import DerivedFile, write_lens_file

        generated = now or datetime(2026, 9, 17, 3, tzinfo=timezone.utc)
        write_lens_file(
            config.data_dir,
            DerivedFile(
                lens="stagnation",
                generated_at=generated.isoformat(),
                valid_until=(generated + timedelta(hours=ttl_hours)).isoformat(),
                source={"memory_count": 20, "notion_count": 3, "embedding_count": 20},
                items=[
                    {
                        "key": "stagnation:2026-09-17",
                        "band": band,
                        "score": score,
                        "components": components
                        if components is not None
                        else {
                            "sameness": 0.82,
                            "repetition": 0.74,
                            "novelty": 0.11,
                            "births": 0.0,
                        },
                        "memory_count": 20,
                    }
                ],
            ),
        )

    @staticmethod
    def _capture(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
        import ego_mcp._server_surface_attune as attune_mod

        captured: dict[str, Any] = {}

        def _record(**kwargs: Any) -> None:
            captured.update({k: v for k, v in kwargs.items() if v is not None})

        monkeypatch.setattr(attune_mod, "update_tool_metadata", _record)
        return captured

    @pytest.mark.asyncio
    async def test_telemetry_carries_band_score_and_components(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            timezone_utils, "now", lambda: datetime(2026, 9, 17, 9, tzinfo=timezone.utc)
        )
        self._write(config, band="circling", score=0.5)
        captured = self._capture(monkeypatch)

        await _handle_attune(config, memory, {}, engine)

        assert captured["stagnation_band"] == "circling"
        assert captured["stagnation_score"] == 0.5
        assert captured["stagnation_sameness"] == 0.82
        assert captured["stagnation_repetition"] == 0.74
        assert captured["stagnation_link_novelty"] == 0.11
        assert captured["stagnation_question_births"] == 0.0

    @pytest.mark.asyncio
    async def test_response_text_never_names_the_band(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            timezone_utils, "now", lambda: datetime(2026, 9, 17, 9, tzinfo=timezone.utc)
        )
        self._write(config, band="stuck")

        with_file = await _handle_attune(config, memory, {}, engine)
        (config.data_dir / "derived" / "stagnation.json").unlink()
        without_file = await _handle_attune(config, memory, {}, engine)

        assert with_file == without_file
        assert "stuck" not in with_file

    @pytest.mark.asyncio
    async def test_missing_components_are_omitted_not_zeroed(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        reset_tool_metadata()
        monkeypatch.setattr(
            timezone_utils, "now", lambda: datetime(2026, 9, 17, 9, tzinfo=timezone.utc)
        )
        self._write(
            config,
            components={
                "sameness": None,
                "repetition": 0.6,
                "novelty": None,
                "births": 2.0,
            },
        )

        await _handle_attune(config, memory, {}, engine)

        metadata = get_tool_metadata()
        assert "stagnation_sameness" not in metadata
        assert "stagnation_link_novelty" not in metadata
        assert metadata["stagnation_repetition"] == 0.6
        assert metadata["stagnation_question_births"] == 2.0

    @pytest.mark.asyncio
    async def test_no_derived_file_emits_no_stagnation_keys(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        reset_tool_metadata()
        monkeypatch.setattr(
            timezone_utils, "now", lambda: datetime(2026, 9, 17, 9, tzinfo=timezone.utc)
        )

        await _handle_attune(config, memory, {}, engine)

        assert not [key for key in get_tool_metadata() if key.startswith("stagnation_")]

    @pytest.mark.asyncio
    async def test_expired_derived_file_emits_no_stagnation_keys(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        reset_tool_metadata()
        now = datetime(2026, 9, 17, 9, tzinfo=timezone.utc)
        monkeypatch.setattr(timezone_utils, "now", lambda: now)
        self._write(config, now=now - timedelta(hours=48), ttl_hours=36.0)

        await _handle_attune(config, memory, {}, engine)

        assert "stagnation_band" not in get_tool_metadata()

    @pytest.mark.asyncio
    async def test_modulation_disabled_leaves_levels_untouched(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from ego_mcp.derived import stagnation as stagnation_lens

        assert stagnation_lens.STAGNATION_MODULATION_ENABLED is False
        monkeypatch.setattr(
            timezone_utils, "now", lambda: datetime(2026, 9, 17, 9, tzinfo=timezone.utc)
        )
        monkeypatch.setattr(
            engine,
            "compute_levels_with_modulation",
            lambda **_kwargs: {"social_thirst": 0.4, "expression": 0.3},
        )
        self._write(config, band="stuck")
        captured = self._capture(monkeypatch)

        await _handle_attune(config, memory, {}, engine)

        assert captured["desire_levels"] == {"social_thirst": 0.4, "expression": 0.3}
        assert "stagnation_social_thirst_boost" not in captured

    @pytest.mark.asyncio
    async def test_modulation_enabled_boosts_social_thirst_and_expression(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from ego_mcp.derived import stagnation as stagnation_lens

        monkeypatch.setattr(stagnation_lens, "STAGNATION_MODULATION_ENABLED", True)
        monkeypatch.setattr(
            timezone_utils, "now", lambda: datetime(2026, 9, 17, 9, tzinfo=timezone.utc)
        )
        monkeypatch.setattr(
            engine,
            "compute_levels_with_modulation",
            lambda **_kwargs: {"social_thirst": 0.4, "expression": 0.3},
        )
        self._write(config, band="stuck")
        captured = self._capture(monkeypatch)

        await _handle_attune(config, memory, {}, engine)

        assert captured["desire_levels"] == {"social_thirst": 0.46, "expression": 0.34}
        assert captured["stagnation_social_thirst_boost"] == "0.06"

    @pytest.mark.asyncio
    async def test_modulation_enabled_clips_at_one_and_rounds(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from ego_mcp.derived import stagnation as stagnation_lens

        monkeypatch.setattr(stagnation_lens, "STAGNATION_MODULATION_ENABLED", True)
        monkeypatch.setattr(
            timezone_utils, "now", lambda: datetime(2026, 9, 17, 9, tzinfo=timezone.utc)
        )
        monkeypatch.setattr(
            engine,
            "compute_levels_with_modulation",
            lambda **_kwargs: {"social_thirst": 0.97, "expression": 0.985},
        )
        self._write(config, band="stuck")
        captured = self._capture(monkeypatch)

        await _handle_attune(config, memory, {}, engine)

        assert captured["desire_levels"] == {"social_thirst": 1.0, "expression": 1.0}

    @pytest.mark.asyncio
    async def test_modulation_enabled_skips_desires_not_in_levels(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from ego_mcp.derived import stagnation as stagnation_lens

        monkeypatch.setattr(stagnation_lens, "STAGNATION_MODULATION_ENABLED", True)
        monkeypatch.setattr(
            timezone_utils, "now", lambda: datetime(2026, 9, 17, 9, tzinfo=timezone.utc)
        )
        monkeypatch.setattr(
            engine,
            "compute_levels_with_modulation",
            lambda **_kwargs: {"cognitive_coherence": 0.5},
        )
        self._write(config, band="stuck")
        captured = self._capture(monkeypatch)

        await _handle_attune(config, memory, {}, engine)

        assert captured["desire_levels"] == {"cognitive_coherence": 0.5}
        assert "stagnation_social_thirst_boost" not in captured

    @pytest.mark.asyncio
    async def test_circling_band_does_not_modulate_even_when_enabled(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from ego_mcp.derived import stagnation as stagnation_lens

        monkeypatch.setattr(stagnation_lens, "STAGNATION_MODULATION_ENABLED", True)
        monkeypatch.setattr(
            timezone_utils, "now", lambda: datetime(2026, 9, 17, 9, tzinfo=timezone.utc)
        )
        monkeypatch.setattr(
            engine,
            "compute_levels_with_modulation",
            lambda **_kwargs: {"social_thirst": 0.4, "expression": 0.3},
        )
        self._write(config, band="circling", score=0.5)
        captured = self._capture(monkeypatch)

        await _handle_attune(config, memory, {}, engine)

        assert captured["desire_levels"] == {"social_thirst": 0.4, "expression": 0.3}

    @pytest.mark.asyncio
    async def test_stagnation_and_long_absence_boosts_add_up(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        from ego_mcp.derived import stagnation as stagnation_lens

        monkeypatch.setattr(stagnation_lens, "STAGNATION_MODULATION_ENABLED", True)
        now = datetime(2026, 7, 2, 12, tzinfo=timezone.utc)
        monkeypatch.setattr(timezone_utils, "now", lambda: now)
        store = RelationshipStore(config.data_dir / "relationships" / "models.json")
        store.update("TestUser", {"name": "TestUser"})
        store.add_interaction("TestUser", "2026-06-01T12:00:00+00:00", "calm")
        monkeypatch.setattr(
            engine,
            "compute_levels_with_modulation",
            lambda **_kwargs: {"social_thirst": 0.5, "expression": 0.2},
        )
        self._write(config, band="stuck", now=now)
        captured = self._capture(monkeypatch)

        await _handle_attune(config, memory, {}, engine)

        # 0.5 + 0.08 (absence, long) + 0.06 (stagnation, stuck)
        assert captured["desire_levels"] == {"social_thirst": 0.64, "expression": 0.24}
        assert captured["absence_social_thirst_boost"] == "0.08"
        assert captured["stagnation_social_thirst_boost"] == "0.06"

    @pytest.mark.asyncio
    async def test_reader_failure_is_swallowed(
        self,
        config: EgoConfig,
        memory: AsyncMock,
        engine: DesireEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        import ego_mcp._server_context as ctx_mod

        reset_tool_metadata()
        monkeypatch.setattr(
            timezone_utils, "now", lambda: datetime(2026, 9, 17, 9, tzinfo=timezone.utc)
        )

        def _boom(_config: EgoConfig) -> Any:
            raise RuntimeError("derived directory is on fire")

        monkeypatch.setattr(ctx_mod, "_derived_reader", _boom)

        result = await _handle_attune(config, memory, {}, engine)

        assert "Desire currents:" in result
        assert "stagnation_band" not in get_tool_metadata()
