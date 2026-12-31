"""Tests for surface tools and backend tools via MCP client boundary."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from mcp.types import TextContent

import ego_mcp._server_context as context_mod
import ego_mcp._server_emotion_formatting as emotion_formatting_mod
import ego_mcp._server_runtime as runtime_mod
import ego_mcp._server_surface_attune as attune_mod
import ego_mcp._server_surface_core as core_surface_mod
import ego_mcp._server_surface_memory as memory_surface_mod
import ego_mcp.server as server_mod
from ego_mcp._server_param_validation import InvalidParameterError
from ego_mcp.chromadb_compat import load_chromadb
from ego_mcp.config import EgoConfig
from ego_mcp.consolidation import (
    ConsolidationEngine,
    ConsolidationStats,
    MergeCandidate,
)
from ego_mcp.desire import DesireEngine
from ego_mcp.embedding import EgoEmbeddingFunction, EmbeddingProvider
from ego_mcp.episode import EpisodeStore
from ego_mcp.impulse import ImpulseManager
from ego_mcp.memory import MemoryStore
from ego_mcp.notion import NotionStore, generate_notion_from_cluster
from ego_mcp.self_model import SelfModelStore
from ego_mcp.types import Memory, MemorySearchResult, Notion
from ego_mcp.workspace_sync import WorkspaceMemorySync

chromadb = load_chromadb()


# --- Fake embedding provider ---


class FakeEmbeddingProvider:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        results = []
        for text in texts:
            h = hash(text) % 10000
            vec = [(h + i) % 100 / 100.0 for i in range(64)]
            norm = sum(x * x for x in vec) ** 0.5
            vec = [x / norm for x in vec]
            results.append(vec)
        return results


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> EgoConfig:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("EGO_MCP_DATA_DIR", str(tmp_path / "ego-data"))
    monkeypatch.setenv("EGO_MCP_COMPANION_NAME", "Master")
    return EgoConfig.from_env()


@pytest.fixture
def embedding_fn() -> EgoEmbeddingFunction:
    provider: EmbeddingProvider = FakeEmbeddingProvider()
    return EgoEmbeddingFunction(provider)


@pytest.fixture
def memory(
    config: EgoConfig, embedding_fn: EgoEmbeddingFunction
) -> Iterator[MemoryStore]:
    s = MemoryStore(config, embedding_fn)
    s.connect()
    yield s
    s.close()


@pytest.fixture
def desire(config: EgoConfig) -> DesireEngine:
    return DesireEngine.from_data_dir(config.data_dir)


@pytest.fixture
def episodes(
    config: EgoConfig, memory: MemoryStore, embedding_fn: EgoEmbeddingFunction
) -> EpisodeStore:
    client = chromadb.PersistentClient(path=str(config.data_dir / "chroma"))
    col = client.get_or_create_collection(
        name="ego_episodes",
        embedding_function=embedding_fn,
    )
    return EpisodeStore(memory, col)


@pytest.fixture
def consolidation() -> ConsolidationEngine:
    return ConsolidationEngine()


@pytest.fixture(autouse=True)
def bind_server_state(
    config: EgoConfig,
    memory: MemoryStore,
    desire: DesireEngine,
    episodes: EpisodeStore,
    consolidation: ConsolidationEngine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runtime_mod.current, "config", config)
    monkeypatch.setattr(runtime_mod.current, "memory", memory)
    monkeypatch.setattr(runtime_mod.current, "desire", desire)
    monkeypatch.setattr(runtime_mod.current, "episodes", episodes)
    monkeypatch.setattr(runtime_mod.current, "consolidation", consolidation)
    monkeypatch.setattr(
        runtime_mod.current, "notions", NotionStore(config.data_dir / "notions.json")
    )
    monkeypatch.setattr(runtime_mod.current, "impulse", ImpulseManager())
    monkeypatch.setattr(
        runtime_mod.current,
        "workspace_sync",
        WorkspaceMemorySync.from_optional_path(config.workspace_dir),
    )


async def _call(
    name: str,
    args: dict[str, Any],
    config: EgoConfig,
    memory: MemoryStore,
    desire: DesireEngine,
    episodes: EpisodeStore,
    consolidation: ConsolidationEngine,
) -> str:
    del config, memory, desire, episodes, consolidation
    contents = await server_mod.call_tool(name, args)
    assert len(contents) == 1
    content = contents[0]
    assert isinstance(content, TextContent)
    assert content.type == "text"
    return content.text


EXPECTED_TOOL_NAMES = {
    "wake_up",
    "attune",
    "introspect",
    "consider_them",
    "remember",
    "recall",
    "pause",
    "consolidate",
    "forget",
    "link_memories",
    "update_relationship",
    "update_self",
    "configure_desires",
    "get_episode",
    "create_episode",
    "curate_notions",
}


class TestMcpBoundary:
    @pytest.mark.asyncio
    async def test_list_tools_exposes_all_names(self) -> None:
        tools = await server_mod.list_tools()
        assert {tool.name for tool in tools} == EXPECTED_TOOL_NAMES

    @pytest.mark.asyncio
    async def test_recall_schema_includes_date_filters(self) -> None:
        tools = await server_mod.list_tools()
        recall_tool = next(tool for tool in tools if tool.name == "recall")
        props = recall_tool.inputSchema["properties"]
        assert "date_from" in props
        assert "date_to" in props

    @pytest.mark.asyncio
    async def test_recall_schema_preserves_context_and_date_descriptions(self) -> None:
        tools = await server_mod.list_tools()
        recall_tool = next(tool for tool in tools if tool.name == "recall")
        props = recall_tool.inputSchema["properties"]

        assert "search context" in str(props["context"].get("description", "")).lower()
        assert "iso" in str(props["date_from"].get("description", "")).lower()
        assert "iso" in str(props["date_to"].get("description", "")).lower()

    @pytest.mark.asyncio
    async def test_surface_and_backend_schema_preserve_parameter_descriptions(
        self,
    ) -> None:
        tools = await server_mod.list_tools()
        consider_tool = next(tool for tool in tools if tool.name == "consider_them")
        forget_tool = next(tool for tool in tools if tool.name == "forget")
        curate_tool = next(tool for tool in tools if tool.name == "curate_notions")

        consider_props = consider_tool.inputSchema["properties"]
        forget_props = forget_tool.inputSchema["properties"]
        curate_props = curate_tool.inputSchema["properties"]

        assert "person" in str(consider_props["person"].get("description", "")).lower()
        assert (
            "memory id" in str(forget_props["memory_id"].get("description", "")).lower()
        )
        assert (
            "target notion id"
            in str(curate_props["merge_into"].get("description", "")).lower()
        )
        assert (
            "new label" in str(curate_props["new_label"].get("description", "")).lower()
        )
        assert "associate" in str(curate_props["person"].get("description", "")).lower()

    @pytest.mark.asyncio
    async def test_update_relationship_schema_lists_updatable_fields(self) -> None:
        tools = await server_mod.list_tools()
        update_tool = next(tool for tool in tools if tool.name == "update_relationship")
        props = update_tool.inputSchema["properties"]
        field_prop = props["field"]
        assert "enum" in field_prop
        assert "trust_level" in field_prop["enum"]
        assert "intensity" in str(field_prop.get("description", ""))

    @pytest.mark.asyncio
    async def test_remember_schema_includes_shared_episode_fields(self) -> None:
        tools = await server_mod.list_tools()
        remember_tool = next(tool for tool in tools if tool.name == "remember")
        props = remember_tool.inputSchema["properties"]
        assert "tags" in props
        assert "shared_with" in props
        assert "related_memories" in props

    @pytest.mark.asyncio
    async def test_call_tool_logs_output(
        self,
        caplog: pytest.LogCaptureFixture,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        caplog.set_level(logging.INFO, logger=server_mod.logger.name)

        result = await _call(
            "pause",
            {},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )

        assert "Self-check triggered." in result
        completion_logs = [
            record
            for record in caplog.records
            if record.getMessage() == "Tool execution completed"
        ]
        assert completion_logs
        completion = completion_logs[-1]
        tool_name = getattr(completion, "tool_name", None)
        tool_output = getattr(completion, "tool_output", None)
        tool_output_chars = getattr(completion, "tool_output_chars", None)
        tool_output_truncated = getattr(completion, "tool_output_truncated", None)

        assert tool_name == "pause"
        assert isinstance(tool_output, str)
        assert "Self-check triggered." in tool_output
        assert tool_output_chars == len(result)
        assert tool_output_truncated is False
        assert isinstance(getattr(completion, "time_phase", None), str)
        assert getattr(completion, "time_phase")


# === Surface Tools ===


class TestWakeUp:
    @pytest.mark.asyncio
    async def test_returns_scaffold(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "wake_up", {}, config, memory, desire, episodes, consolidation
        )
        assert "---" in result

    @pytest.mark.asyncio
    async def test_no_introspection(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "wake_up", {}, config, memory, desire, episodes, consolidation
        )
        assert "No introspection yet" in result
        assert "[high]" not in result
        assert "[mid]" not in result
        assert "[low]" not in result

    @pytest.mark.asyncio
    async def test_reflects_relationship_summary(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        await _call(
            "update_relationship",
            {"person": "Master", "field": "trust_level", "value": 0.82},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        result = await _call(
            "wake_up", {}, config, memory, desire, episodes, consolidation
        )
        assert "deep trust" in result

    @pytest.mark.asyncio
    async def test_prefers_workspace_latest_introspection(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        sync = WorkspaceMemorySync(tmp_path / "workspace")
        sync.write_latest_monologue(
            "Workspace latest introspection text", "2026-02-20T09:00:00+00:00"
        )
        monkeypatch.setattr(runtime_mod.current, "workspace_sync", sync)

        result = await _call(
            "wake_up", {}, config, memory, desire, episodes, consolidation
        )
        assert "Workspace latest introspection text" in result

    @pytest.mark.asyncio
    async def test_mentions_private_memory_option(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "wake_up", {}, config, memory, desire, episodes, consolidation
        )
        # wake_up scaffold no longer mentions remember(private=true);
        # just verify the scaffold separator is present.
        assert "---" in result


class TestAttune:
    @pytest.mark.asyncio
    async def test_returns_levels(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "attune", {}, config, memory, desire, episodes, consolidation
        )
        assert "---" in result
        assert "Desire currents:" in result

    @pytest.mark.asyncio
    async def test_applies_interoception_adjustments(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        monkeypatch.setattr(
            desire,
            "compute_levels_with_modulation",
            lambda **_kwargs: {
                "curiosity": 1.0,
                "social_thirst": 0.5,
                "cognitive_coherence": 0.5,
            },
        )
        monkeypatch.setattr(
            attune_mod,
            "get_body_state",
            lambda: {"time_phase": "late_night"},
        )
        result = await _call(
            "attune", {}, config, memory, desire, episodes, consolidation
        )
        assert "---" in result


class TestDesireModulationQuestionForgetting:
    @pytest.mark.asyncio
    async def test_fading_important_question_boosts_cognitive_coherence(
        self,
        config: EgoConfig,
        memory: MemoryStore,
    ) -> None:
        store = SelfModelStore(config.data_dir / "self_model.json")
        qid = store.add_question(
            "How should I structure heartbeat cadence?", importance=5
        )
        for item in store._data.get("question_log", []):
            if isinstance(item, dict) and item.get("id") == qid:
                item["created_at"] = (
                    datetime.now(timezone.utc) - timedelta(days=125)
                ).isoformat()
        store._save()

        (
            context_boosts,
            _emotional_modulation,
            _prediction_error,
        ) = await context_mod._derive_desire_modulation(memory)
        assert context_boosts.get("cognitive_coherence", 0.0) > 0.0


class TestIntrospect:
    @pytest.mark.asyncio
    async def test_returns_scaffold(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "introspect", {}, config, memory, desire, episodes, consolidation
        )
        assert "---" in result

    @pytest.mark.asyncio
    async def test_with_memories(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        await memory.save(content="Test memory", emotion="happy")
        result = await _call(
            "introspect", {}, config, memory, desire, episodes, consolidation
        )
        assert "Test memory" in result

    @pytest.mark.asyncio
    async def test_includes_unresolved_question_and_trend(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        self_store = SelfModelStore(config.data_dir / "self_model.json")
        self_store.add_question("What is my next focus?")
        await memory.save(
            content="Thinking about architecture",
            category="technical",
            emotion="curious",
        )
        result = await _call(
            "introspect", {}, config, memory, desire, episodes, consolidation
        )
        assert "Unresolved questions" in result
        assert "What is my next focus?" in result
        assert "This week:" in result

    @pytest.mark.asyncio
    async def test_includes_question_ids_importance_and_resolve_hint(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        self_store = SelfModelStore(config.data_dir / "self_model.json")
        qid = self_store.add_question(
            "How should I express concern clearly?", importance=5
        )
        result = await _call(
            "introspect", {}, config, memory, desire, episodes, consolidation
        )
        assert f"[{qid}]" in result
        assert "importance: 5" in result
        assert 'update_self(field="resolve_question", value="' in result

    @pytest.mark.asyncio
    async def test_hides_resurfacing_when_coherence_is_low(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        store = SelfModelStore(config.data_dir / "self_model.json")
        qid = store.add_question("What is the right heartbeat interval?", importance=4)
        for item in store._data.get("question_log", []):
            if isinstance(item, dict) and item.get("id") == qid:
                item["created_at"] = (
                    datetime.now(timezone.utc) - timedelta(days=85)
                ).isoformat()
        store._save()

        async def fake_modulation(
            _memory: MemoryStore, *_args: Any, **_kwargs: Any
        ) -> tuple[dict[str, float], dict[str, float], dict[str, float]]:
            return {}, {}, {}

        monkeypatch.setattr(
            core_surface_mod, "_derive_desire_modulation", fake_modulation
        )
        monkeypatch.setattr(
            desire,
            "compute_levels_with_modulation",
            lambda **_kwargs: {
                "cognitive_coherence": 0.2,
                "curiosity": 0.2,
                "social_thirst": 0.2,
            },
        )
        result = await _call(
            "introspect", {}, config, memory, desire, episodes, consolidation
        )
        assert "Resurfacing (you'd almost forgotten):" not in result

    @pytest.mark.asyncio
    async def test_shows_resurfacing_when_coherence_is_high(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        store = SelfModelStore(config.data_dir / "self_model.json")
        qid = store.add_question("What is the right heartbeat interval?", importance=4)
        for item in store._data.get("question_log", []):
            if isinstance(item, dict) and item.get("id") == qid:
                item["created_at"] = (
                    datetime.now(timezone.utc) - timedelta(days=85)
                ).isoformat()
        store._save()

        async def fake_modulation(
            _memory: MemoryStore, *_args: Any, **_kwargs: Any
        ) -> tuple[dict[str, float], dict[str, float], dict[str, float]]:
            return {}, {}, {}

        monkeypatch.setattr(
            core_surface_mod, "_derive_desire_modulation", fake_modulation
        )
        monkeypatch.setattr(
            desire,
            "compute_levels_with_modulation",
            lambda **_kwargs: {
                "cognitive_coherence": 0.8,
                "curiosity": 0.2,
                "social_thirst": 0.2,
            },
        )
        result = await _call(
            "introspect", {}, config, memory, desire, episodes, consolidation
        )
        assert "Resurfacing (you'd almost forgotten):" in result

    @pytest.mark.asyncio
    async def test_includes_self_and_relationship_summary(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        await _call(
            "update_self",
            {"field": "current_goals", "value": ["ship the patch"]},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        result = await _call(
            "introspect", {}, config, memory, desire, episodes, consolidation
        )
        assert "Self model:" in result
        assert "Master: steady ground between you" in result
        assert "[high]" not in result
        assert "[mid]" not in result
        assert "[low]" not in result


class TestConsiderThem:
    @pytest.mark.asyncio
    async def test_default_person(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "consider_them", {}, config, memory, desire, episodes, consolidation
        )
        assert "Master" in result
        assert "---" in result

    @pytest.mark.asyncio
    async def test_reflects_relationship_data(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        await _call(
            "update_relationship",
            {"person": "Master", "field": "trust_level", "value": 0.91},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        await memory.save(
            content="Master asked a technical question",
            category="conversation",
            emotion="curious",
        )
        result = await _call(
            "consider_them", {}, config, memory, desire, episodes, consolidation
        )
        assert "the kind of trust you don't need to name" in result
        assert "Recent dialog tendency" in result

    @pytest.mark.asyncio
    async def test_surfaces_inferred_topics_without_mutating_relationship(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        await memory.save(
            content="Master asked for code review and test planning",
            category="conversation",
            emotion="curious",
        )
        result = await _call(
            "consider_them", {}, config, memory, desire, episodes, consolidation
        )

        store = context_mod._relationship_store(config)
        rel = store.get("Master")
        assert rel.total_interactions == 0
        assert rel.preferred_topics == []
        assert rel.sensitive_topics == []
        assert (
            "preferred_topics=technical" in result
            or "preferred_topics=planning" in result
        )

    @pytest.mark.asyncio
    async def test_includes_baseline_tone_and_preserves_emotional_baseline(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        await _call(
            "update_relationship",
            {"person": "Master", "field": "dominant_tone", "value": "warm"},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        await memory.save(
            content="Master sounded focused while discussing tests",
            category="conversation",
            emotion="curious",
        )

        result = await _call(
            "consider_them",
            {"person": "Master"},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )

        store = context_mod._relationship_store(config)
        rel = store.get("Master")
        assert rel.emotional_baseline == {"warm": 1.0}
        assert "baseline_tone=warm" in result
        assert "observed_tone=" in result


class TestRemember:
    @pytest.mark.asyncio
    async def test_save_returns_id(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "remember",
            {"content": "A great day", "emotion": "happy"},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "Saved (" in result
        assert "---" in result

    @pytest.mark.asyncio
    async def test_auto_body_state_when_missing(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "remember",
            {"content": "Body state should be auto captured", "emotion": "neutral"},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        prefix = "Saved ("
        assert prefix in result
        memory_id = result.split(prefix, 1)[1].split(").", 1)[0]
        saved = await memory.get_by_id(memory_id)
        assert saved is not None
        assert saved.emotional_trace.body_state is not None

    @pytest.mark.asyncio
    async def test_remember_uses_excited_defaults_when_numeric_args_are_omitted(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "remember",
            {"content": "Excited memory for default mapping", "emotion": "excited"},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        memory_id = result.split("Saved (", 1)[1].split(").", 1)[0]
        saved = await memory.get_by_id(memory_id)
        assert saved is not None
        assert saved.emotional_trace.intensity == pytest.approx(0.8)
        assert saved.emotional_trace.valence == pytest.approx(0.7)
        assert saved.emotional_trace.arousal == pytest.approx(0.8)

    @pytest.mark.asyncio
    async def test_remember_uses_neutral_defaults_when_numeric_args_are_omitted(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "remember",
            {"content": "Neutral memory for default mapping", "emotion": "neutral"},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        memory_id = result.split("Saved (", 1)[1].split(").", 1)[0]
        saved = await memory.get_by_id(memory_id)
        assert saved is not None
        assert saved.emotional_trace.intensity == pytest.approx(0.3)
        assert saved.emotional_trace.valence == pytest.approx(0.0)
        assert saved.emotional_trace.arousal == pytest.approx(0.3)

    @pytest.mark.asyncio
    async def test_remember_persists_explicit_tags(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "remember",
            {
                "content": "Tagged memory for notion reinforcement",
                "emotion": "neutral",
                "tags": ["pattern", "signal", "signal"],
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )

        memory_id = result.split("Saved (", 1)[1].split(").", 1)[0]
        saved = await memory.get_by_id(memory_id)
        assert saved is not None
        assert saved.tags == ["pattern", "signal"]

    @pytest.mark.asyncio
    async def test_remember_explicit_intensity_overrides_label_defaults(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "remember",
            {
                "content": "Excited memory with explicit intensity",
                "emotion": "excited",
                "intensity": 0.9,
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        memory_id = result.split("Saved (", 1)[1].split(").", 1)[0]
        saved = await memory.get_by_id(memory_id)
        assert saved is not None
        assert saved.emotional_trace.intensity == pytest.approx(0.9)
        assert saved.emotional_trace.valence == pytest.approx(0.7)
        assert saved.emotional_trace.arousal == pytest.approx(0.8)

    @pytest.mark.asyncio
    async def test_remember_explicit_valence_and_arousal_override_label_defaults(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "remember",
            {
                "content": "Excited memory with explicit valence and arousal",
                "emotion": "excited",
                "valence": -0.2,
                "arousal": 0.1,
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        memory_id = result.split("Saved (", 1)[1].split(").", 1)[0]
        saved = await memory.get_by_id(memory_id)
        assert saved is not None
        assert saved.emotional_trace.intensity == pytest.approx(0.8)
        assert saved.emotional_trace.valence == pytest.approx(-0.2)
        assert saved.emotional_trace.arousal == pytest.approx(0.1)

    @pytest.mark.asyncio
    async def test_remember_rejects_an_unknown_emotion_label(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        with pytest.raises(InvalidParameterError, match="bittersweet"):
            await _call(
                "remember",
                {"content": "Unknown emotion label", "emotion": "bittersweet"},
                config,
                memory,
                desire,
                episodes,
                consolidation,
            )
        assert memory.collection_count() == 0

    def test_emotion_defaults_include_common_negative_labels(self) -> None:
        from ego_mcp._server_surface_memory import EMOTION_DEFAULTS

        expected = {
            "sad",
            "anxious",
            "angry",
            "frustrated",
            "lonely",
            "afraid",
            "ashamed",
            "bored",
            "nostalgic",
            "surprised",
        }
        missing = expected - set(EMOTION_DEFAULTS)
        assert not missing
        assert EMOTION_DEFAULTS["grateful"] != EMOTION_DEFAULTS["fulfilled"]

    @pytest.mark.asyncio
    async def test_syncs_workspace_files_for_introspection(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        sync = WorkspaceMemorySync(tmp_path / "workspace")
        monkeypatch.setattr(runtime_mod.current, "workspace_sync", sync)

        await _call(
            "remember",
            {
                "content": "I should preserve this introspection.",
                "emotion": "neutral",
                "category": "introspection",
                "importance": 5,
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )

        memory_dir = sync.workspace_dir / "memory"
        assert (memory_dir / "inner-monologue-latest.md").exists()
        assert list(memory_dir.glob("????-??-??.md"))
        assert not (sync.workspace_dir / "MEMORY.md").exists()

    @pytest.mark.asyncio
    async def test_private_memory_skips_workspace_sync_and_persists_flag(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        sync = WorkspaceMemorySync(tmp_path / "workspace")
        monkeypatch.setattr(runtime_mod.current, "workspace_sync", sync)

        result = await _call(
            "remember",
            {
                "content": "Private introspection should stay internal.",
                "emotion": "neutral",
                "category": "introspection",
                "importance": 5,
                "private": True,
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "Synced" not in result

        prefix = "Saved ("
        assert prefix in result
        memory_id = result.split(prefix, 1)[1].split(").", 1)[0]
        saved = await memory.get_by_id(memory_id)
        assert saved is not None
        assert saved.is_private is True

        assert not (
            sync.workspace_dir / "memory" / "inner-monologue-latest.md"
        ).exists()
        assert not (sync.workspace_dir / "MEMORY.md").exists()

    @pytest.mark.asyncio
    async def test_reports_positive_links_when_related_memories_exist(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        sync = WorkspaceMemorySync(tmp_path / "workspace")
        monkeypatch.setattr(runtime_mod.current, "workspace_sync", sync)

        anchor_content = "I solved a compiler warning by narrowing the generic type."
        anchor = await memory.save(content=anchor_content, category="technical")

        async def fake_save_with_auto_link(
            **kwargs: Any,
        ) -> tuple[
            Memory | None,
            int,
            list[MemorySearchResult],
            MemorySearchResult | None,
        ]:
            mem = await memory.save(
                content=str(kwargs["content"]),
                category=str(kwargs.get("category", "daily")),
                private=bool(kwargs.get("private", False)),
            )
            linked = MemorySearchResult(memory=anchor, distance=0.08, score=0.08)
            return mem, 1, [linked], None

        monkeypatch.setattr(memory, "save_with_auto_link", fake_save_with_auto_link)
        result = await _call(
            "remember",
            {
                "content": "I resolved another compiler warning by tightening a generic bound.",
                "emotion": "neutral",
                "category": "technical",
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )

        assert "This echoes something from" in result

    @pytest.mark.asyncio
    async def test_remember_blocks_near_duplicate_and_reports_existing_memory(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        first = await _call(
            "remember",
            {
                "content": "duplicate-response-token exact same memory",
                "emotion": "neutral",
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        first_id = first.split("Saved (", 1)[1].split(").", 1)[0]
        assert memory.collection_count() == 1

        second = await _call(
            "remember",
            {
                "content": "duplicate-response-token exact same memory",
                "emotion": "neutral",
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "Not saved" in second
        assert "very similar memory already exists" in second
        assert f"Existing ({first_id}," in second
        assert "Is there truly something new here" in second
        assert memory.collection_count() == 1

    @pytest.mark.asyncio
    async def test_remember_surfaces_related_forgotten_question(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        store = SelfModelStore(config.data_dir / "self_model.json")
        qid = store.add_question("What's the optimal heartbeat interval?", importance=4)
        for item in store._data.get("question_log", []):
            if isinstance(item, dict) and item.get("id") == qid:
                item["created_at"] = (
                    datetime.now(timezone.utc) - timedelta(days=120)
                ).isoformat()
        store._save()

        monkeypatch.setattr(
            memory_surface_mod,
            "_find_related_forgotten_questions",
            lambda *_args, **_kwargs: [
                {
                    "id": qid,
                    "question": "What's the optimal heartbeat interval?",
                    "importance": 4,
                    "age_days": 120.0,
                    "band": "dormant",
                    "trigger_similarity": 0.82,
                }
            ],
        )

        result = await _call(
            "remember",
            {
                "content": "I should revisit the heartbeat interval configuration.",
                "emotion": "neutral",
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "triggered a forgotten question" in result.lower()
        assert "optimal heartbeat interval" in result

    @pytest.mark.asyncio
    async def test_remember_does_not_surface_forgotten_question_when_none(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "remember",
            {
                "content": "A standalone memory with no matching dormant question.",
                "emotion": "neutral",
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "triggered a forgotten question" not in result.lower()

    @pytest.mark.asyncio
    async def test_remember_shared_with_creates_episode_and_links_relationship(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "remember",
            {
                "content": "We solved the release issue together.",
                "emotion": "neutral",
                "shared_with": "Master",
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "Shared episode created:" in result

        created = await episodes.list_episodes()
        assert len(created) == 1
        ep = created[0]

        rel = context_mod._relationship_store(config).get("Master")
        assert rel.shared_episode_ids == [ep.id]

    @pytest.mark.asyncio
    async def test_remember_shared_with_related_memories_bundles_new_and_existing(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        original_save_with_auto_link = memory.save_with_auto_link

        async def save_without_dedup(
            **kwargs: Any,
        ) -> tuple[
            Memory | None,
            int,
            list[MemorySearchResult],
            MemorySearchResult | None,
        ]:
            kwargs["dedup_threshold"] = -1.0
            return await original_save_with_auto_link(**kwargs)

        monkeypatch.setattr(memory, "save_with_auto_link", save_without_dedup)

        related_a = await memory.save(content="Alpha anchor memory 111111.")
        related_b = await memory.save(content="Beta anchor memory 222222.")
        result = await _call(
            "remember",
            {
                "content": "Gamma shared moment 333333 with a distinct narrative.",
                "emotion": "neutral",
                "shared_with": "Master",
                "related_memories": [related_a.id, related_b.id],
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )

        assert "Saved (" in result
        new_memory_id = result.split("Saved (", 1)[1].split(").", 1)[0]
        created = await episodes.list_episodes()
        assert len(created) == 1
        memory_ids = set(created[0].memory_ids)
        assert memory_ids == {new_memory_id, related_a.id, related_b.id}

    @pytest.mark.asyncio
    async def test_remember_shared_with_skips_unknown_related_memory_ids(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "remember",
            {
                "content": "Master and I shared a short check-in.",
                "emotion": "neutral",
                "shared_with": "Master",
                "related_memories": ["mem_missing"],
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )

        new_memory_id = result.split("Saved (", 1)[1].split(").", 1)[0]
        created = await episodes.list_episodes()
        assert len(created) == 1
        assert created[0].memory_ids == [new_memory_id]

    @pytest.mark.asyncio
    async def test_remember_with_empty_shared_with_does_not_create_episode(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "remember",
            {
                "content": "This is private context.",
                "emotion": "neutral",
                "shared_with": "",
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "Saved (" in result
        assert "Shared episode created:" not in result

        created = await episodes.list_episodes()
        assert created == []

    @pytest.mark.asyncio
    async def test_remember_related_memories_without_shared_with_skips_episode(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        original_save_with_auto_link = memory.save_with_auto_link

        async def save_without_dedup(
            **kwargs: Any,
        ) -> tuple[
            Memory | None,
            int,
            list[MemorySearchResult],
            MemorySearchResult | None,
        ]:
            kwargs["dedup_threshold"] = -1.0
            return await original_save_with_auto_link(**kwargs)

        monkeypatch.setattr(memory, "save_with_auto_link", save_without_dedup)

        existing = await memory.save(content="Stable anchor content 1234567890.")
        result = await _call(
            "remember",
            {
                "content": "Distinct standalone content XYZ-987654321 with clear separation.",
                "emotion": "neutral",
                "related_memories": [existing.id],
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "Saved (" in result
        assert "Shared episode created:" not in result

        created = await episodes.list_episodes()
        assert created == []


class TestRelativeTimeFormatting:
    def test_relative_time_buckets(self) -> None:
        now = datetime(2026, 2, 22, 12, 0, 0, tzinfo=timezone.utc)
        assert (
            emotion_formatting_mod._relative_time("2026-02-22T11:30:00+00:00", now=now)
            == "30m ago"
        )
        assert (
            emotion_formatting_mod._relative_time("2026-02-22T10:00:00+00:00", now=now)
            == "2h ago"
        )
        assert (
            emotion_formatting_mod._relative_time("2026-02-20T12:00:00+00:00", now=now)
            == "2d ago"
        )
        assert (
            emotion_formatting_mod._relative_time("2026-02-12T12:00:00+00:00", now=now)
            == "1w ago"
        )
        assert (
            emotion_formatting_mod._relative_time("2025-11-22T12:00:00+00:00", now=now)
            == "3mo ago"
        )
        assert (
            emotion_formatting_mod._relative_time("2025-02-22T12:00:00+00:00", now=now)
            == "1y ago"
        )


class TestRecallScaffold:
    def test_recall_scaffold_without_filters(self) -> None:
        text = emotion_formatting_mod._recall_scaffold(3, 50, [])
        assert "Showing 3 of ~50" in text
        assert "Narrow by:" in text
        assert "Need narrative detail? Use get_episode." in text
        assert "If you found a new relation, use link_memories." in text

    def test_recall_scaffold_with_filters_shows_remaining(self) -> None:
        text = emotion_formatting_mod._recall_scaffold(
            3, 12, ["emotion_filter", "date_from"]
        )
        assert "Also available:" in text
        assert "emotion_filter" not in text.split("Also available:", 1)[1]
        assert "date_from" not in text.split("Also available:", 1)[1]


class TestRecall:
    @pytest.mark.asyncio
    async def test_recall_empty(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "recall",
            {"context": "anything"},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "No related memories" in result

    @pytest.mark.asyncio
    async def test_recall_after_save(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        await _call(
            "remember",
            {"content": "Sunset was beautiful", "emotion": "neutral"},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        result = await _call(
            "recall",
            {"context": "sunset"},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "---" in result

    @pytest.mark.asyncio
    async def test_recall_with_emotional_ranges(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        await _call(
            "remember",
            {
                "content": "Felt drained by the delay",
                "emotion": "sad",
                "valence": -0.8,
                "arousal": 0.7,
                "secondary": ["curious"],
                "intensity": 0.9,
                "body_state": {
                    "time_phase": "night",
                },
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        await _call(
            "remember",
            {
                "content": "Calmly solved the issue",
                "emotion": "happy",
                "valence": 0.6,
                "arousal": 0.2,
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        result = await _call(
            "recall",
            {
                "context": "issue",
                "valence_range": [-1.0, -0.4],
                "arousal_range": [0.5, 1.0],
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "drained" in result.lower()

    @pytest.mark.asyncio
    async def test_recall_after_save_with_expanded_emotion(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        await _call(
            "remember",
            {
                "content": "I felt a diffuse worry before the deploy",
                "emotion": "anxious",
                "secondary": ["curious"],
                "intensity": 0.8,
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )

        result = await _call(
            "recall",
            {"context": "deploy worry", "emotion_filter": "anxious"},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        lowered = result.lower()
        assert "anxious" in lowered
        assert "deploy" in lowered

    @pytest.mark.asyncio
    async def test_recall_includes_private_flag(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        await _call(
            "remember",
            {
                "content": "shared token private memory sample",
                "emotion": "neutral",
                "private": True,
                "category": "introspection",
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        await _call(
            "remember",
            {
                "content": "shared token public memory sample",
                "emotion": "neutral",
                "private": False,
                "category": "daily",
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )

        result = await _call(
            "recall",
            {"context": "shared token", "n_results": 5},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        lowered = result.lower()
        assert "private" in lowered
        assert "private: false" not in lowered

    @pytest.mark.asyncio
    async def test_recall_accepts_date_from_and_date_to(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        captured: dict[str, Any] = {}

        async def fake_recall(context: str, **kwargs: Any) -> list[Any]:
            captured["query"] = context
            captured.update(kwargs)
            return []

        async def fake_search(query: str, **kwargs: Any) -> list[Any]:
            captured["query"] = query
            captured.update(kwargs)
            return []

        monkeypatch.setattr(memory, "recall", fake_recall)
        monkeypatch.setattr(memory, "search", fake_search)
        result = await _call(
            "recall",
            {
                "context": "heartbeat",
                "date_from": "2026-02-01",
                "date_to": "2026-02-20",
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "No related memories" in result
        assert captured["query"] == "heartbeat"
        assert captured["date_from"] == "2026-02-01"
        assert captured["date_to"] == "2026-02-20"

    @pytest.mark.asyncio
    async def test_recall_caps_n_results_at_ten(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        captured: dict[str, Any] = {}

        async def fake_recall(context: str, **kwargs: Any) -> list[Any]:
            captured["context"] = context
            captured.update(kwargs)
            return []

        monkeypatch.setattr(memory, "recall", fake_recall)
        await _call(
            "recall",
            {"context": "anything", "n_results": 99},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert captured["n_results"] == 10

    @pytest.mark.asyncio
    async def test_recall_result_format_includes_relative_time_and_undercurrent(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        token = "recall-format-token"
        await _call(
            "remember",
            {
                "content": f"{token} deeply emotional memory",
                "emotion": "moved",
                "secondary": ["anxious"],
                "intensity": 0.9,
                "importance": 4,
                "private": True,
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        monkeypatch.setattr(
            emotion_formatting_mod, "_relative_time", lambda *_args, **_kwargs: "2d ago"
        )
        result = await _call(
            "recall",
            {"context": token, "emotion_filter": "moved", "n_results": 3},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        lowered = result.lower()
        assert " of ~" in result
        assert "[2d ago]" in result
        assert "emotion: moved" in lowered
        assert "category: daily" in lowered
        assert "importance: 4" in lowered
        assert "score:" in lowered
        assert "private" in lowered


class TestToolLoggingPrivacy:
    @pytest.mark.asyncio
    async def test_no_tool_logs_private_text(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        # Every line, the tag and both ends carry the marker, so any excerpt,
        # tail quote or keyword list taken from the memory contains it.
        secret = "zqxsecret"
        content = "\n".join(f"{secret} line {i} {secret}" for i in range(12))
        monkeypatch.setattr("random.random", lambda: 0.0)
        monkeypatch.setattr(server_mod, "_truncate_for_log", lambda text: (text, False))
        caplog.set_level(1)

        async def call(name: str, **args: Any) -> str:
            result = await server_mod.call_tool(name, args)
            assert isinstance(result[0], TextContent)
            return result[0].text

        private: dict[str, Any] = {
            "content": content,
            "emotion": "excited",
            "intensity": 0.9,
            "category": "introspection",
            "tags": [f"{secret}tag"],
            "private": True,
        }
        await call("remember", **private, shared_with="Master")
        memory_id = (await memory.list_recent(n=1))[0].id
        duplicate = await call("remember", **private)
        assert duplicate.startswith("Not saved")
        await call("remember", content="public note", emotion="happy")
        soon = (datetime.now(timezone.utc) + timedelta(hours=5)).isoformat()
        await call(
            "remember",
            content=f"{secret} plan",
            emotion="hopeful",
            private=True,
            anticipated_at=soon,
        )

        notions = runtime_mod.get_notion_store()
        notion = generate_notion_from_cluster([Memory(id=memory_id, content=content)])
        assert secret in notion.label
        notion.confidence = 0.95
        notion.reinforcement_count = 9
        notion.related_notion_ids = ["notion_other"]
        notions.save(notion)
        notions.save(
            Notion(
                id="notion_other",
                label="public",
                confidence=0.9,
                source_memory_ids=[memory_id],
                related_notion_ids=[notion.id],
            )
        )
        episode_id = (await runtime_mod.get_episodes().list_episodes())[0].id

        responses = {
            "wake_up": await call("wake_up"),
            "attune": await call("attune"),
            "introspect": await call("introspect"),
            "network": await call("introspect", focus="network"),
            "recall": await call("recall", context="line", n_results=5),
            "explore_memory": await call("recall", mode="explore", seed=memory_id),
            "explore_notion": await call("recall", mode="explore", seed="notion_other"),
            "pause": await call("pause"),
            "curate": await call("curate_notions", action="list"),
            "episode": await call("get_episode", episode_id=episode_id),
            "consolidate": await call("consolidate"),
            "consider": await call("consider_them"),
            "forget": await call("forget", memory_id=memory_id),
        }

        # The client still gets the text; only the log is redacted.
        for name in responses.keys() - {"consolidate", "consider"}:
            assert secret in responses[name], name
        logged = "\n".join(str(record.__dict__) for record in caplog.records)
        assert "public note" in logged
        assert secret not in logged

    @pytest.mark.asyncio
    async def test_failed_lexical_search_does_not_log_the_query(
        self, memory: MemoryStore, caplog: pytest.LogCaptureFixture
    ) -> None:
        assert memory.lexical is not None and memory.lexical._conn is not None
        memory.lexical._conn.execute("DROP TABLE memory_fts")

        assert memory.lexical.search("zqxsecret text", limit=3) == []

        assert "Lexical search failed" in caplog.text
        assert "zqxsecret" not in caplog.text

    @pytest.mark.asyncio
    async def test_private_remember_masks_content_in_logs(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        secret = "super secret private payload"
        anticipated_at = "2999-01-01T00:00:00+00:00"
        with caplog.at_level(logging.INFO, logger="ego_mcp.server"):
            await _call(
                "remember",
                {
                    "content": secret,
                    "emotion": "neutral",
                    "private": True,
                    "anticipated_at": anticipated_at,
                },
                config,
                memory,
                desire,
                episodes,
                consolidation,
            )

        invocation_records = [
            record
            for record in caplog.records
            if record.name == "ego_mcp.server"
            and record.getMessage() == "Tool invocation"
            and getattr(record, "tool_name", "") == "remember"
        ]
        assert invocation_records
        assert all(
            getattr(record, "tool_args", {}).get("content")
            == "[REDACTED_PRIVATE_MEMORY]"
            for record in invocation_records
        )
        assert all(
            secret not in str(getattr(record, "tool_args", {}))
            for record in invocation_records
        )
        assert all(
            getattr(record, "tool_args", {}).get("anticipated_at")
            == "[REDACTED_PRIVATE_FIELD]"
            for record in invocation_records
        )
        assert all(
            anticipated_at not in str(getattr(record, "tool_args", {}))
            for record in invocation_records
        )

    @pytest.mark.asyncio
    async def test_recall_masks_private_content_in_logs(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        secret = "super secret private recall payload"
        await _call(
            "remember",
            {"content": secret, "emotion": "neutral", "private": True},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )

        with caplog.at_level(logging.INFO, logger="ego_mcp.server"):
            await _call(
                "recall",
                {"context": "super secret private recall payload", "n_results": 5},
                config,
                memory,
                desire,
                episodes,
                consolidation,
            )

        completion_records = [
            record
            for record in caplog.records
            if record.name == "ego_mcp.server"
            and record.getMessage() == "Tool execution completed"
            and getattr(record, "tool_name", "") == "recall"
        ]
        assert completion_records
        logged_output = str(getattr(completion_records[-1], "tool_output", ""))
        assert "[REDACTED_PRIVATE_MEMORY]" in logged_output
        assert secret not in logged_output


class TestPause:
    @pytest.mark.asyncio
    async def test_returns_data_and_scaffold(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "pause",
            {},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        # Must have data + --- + scaffold format
        assert "---" in result
        assert "Self-check triggered" in result
        assert "really what I want to say" in result


# === Backend Tools ===


class TestConsolidate:
    @pytest.mark.asyncio
    async def test_consolidate_runs(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        """consolidate actually runs and returns stats."""
        result = await _call(
            "consolidate",
            {},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "Consolidation complete" in result
        assert "Replayed" in result
        assert "co-activations" in result

    @pytest.mark.asyncio
    async def test_consolidate_with_memories(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        """consolidate with memories creates links."""
        await memory.save(content="Memory A")
        await memory.save(content="Memory B")
        result = await _call(
            "consolidate",
            {},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "Consolidation complete" in result

    @pytest.mark.asyncio
    async def test_consolidate_surfaces_merge_candidates(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        async def fake_run(*_args: Any, **_kwargs: Any) -> ConsolidationStats:
            return ConsolidationStats(
                replay_events=2,
                coactivation_updates=1,
                link_updates=1,
                refreshed_memories=3,
                merge_candidates=(
                    MergeCandidate(
                        memory_a_id="mem_a",
                        memory_b_id="mem_b",
                        distance=0.07,
                        snippet_a="alpha snippet",
                        snippet_b="beta snippet",
                    ),
                ),
            )

        monkeypatch.setattr(consolidation, "run", fake_run)

        result = await _call(
            "consolidate",
            {},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "Found 1 near-duplicate pair(s):" in result
        assert "mem_a <-> mem_b (similarity: 0.93)" in result
        assert "A: alpha snippet" in result
        assert "B: beta snippet" in result
        assert "Review each pair with recall" in result


class TestLinkMemories:
    @pytest.mark.asyncio
    async def test_link_creates_bidirectional(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        """link_memories creates bidirectional links."""
        m1 = await memory.save(content="Memory Alpha")
        m2 = await memory.save(content="Memory Beta")
        result = await _call(
            "link_memories",
            {"source_id": m1.id, "target_id": m2.id, "link_type": "related"},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "Linked" in result
        assert "↔" in result

        # Verify bidirectional
        src = await memory.get_by_id(m1.id)
        tgt = await memory.get_by_id(m2.id)
        assert src is not None and tgt is not None
        assert any(link.target_id == m2.id for link in src.linked_ids)
        assert any(link.target_id == m1.id for link in tgt.linked_ids)

    @pytest.mark.asyncio
    async def test_link_nonexistent(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "link_memories",
            {"source_id": "fake_a", "target_id": "fake_b"},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "not found" in result or "already exists" in result


class TestUpdateRelationship:
    @pytest.mark.asyncio
    async def test_alias_field_updates_trust_level_and_roundtrips(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "update_relationship",
            {"person": "Master", "field": "trust", "value": 0.9},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "Updated Master.trust_level" in result

        consider = await _call(
            "consider_them",
            {"person": "Master"},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "the kind of trust you don't need to name" in consider

    @pytest.mark.asyncio
    async def test_invalid_field_returns_error(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "update_relationship",
            {"person": "Master", "field": "nonexistent", "value": 0.9},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "don't have a sense of" in result
        assert "nonexistent" in result

    @pytest.mark.asyncio
    async def test_dominant_tone_alias_updates_emotional_baseline(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "update_relationship",
            {"person": "Master", "field": "dominant_tone", "value": "warm"},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "Updated Master.emotional_baseline" in result

        store = context_mod._relationship_store(config)
        rel = store.get("Master")
        assert rel.emotional_baseline == {"warm": 1.0}

    @pytest.mark.asyncio
    async def test_rejects_string_for_communication_style(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "update_relationship",
            {
                "person": "Master",
                "field": "communication_style",
                "value": "calm and warm",
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "doesn't quite fit" in result
        assert "communication_style" in result

    @pytest.mark.asyncio
    async def test_rejects_string_for_list_field(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "update_relationship",
            {
                "person": "Master",
                "field": "known_facts",
                "value": "likes coffee",
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "doesn't quite fit" in result
        assert "known_facts" in result

    @pytest.mark.asyncio
    async def test_rejects_string_for_trust_level(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "update_relationship",
            {"person": "Master", "field": "trust_level", "value": "high"},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "doesn't quite fit" in result
        assert "trust_level" in result


class TestUpdateSelf:
    @pytest.mark.asyncio
    async def test_update(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "update_self",
            {"field": "confidence", "value": 0.8},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "Updated self.confidence_calibration" in result

    @pytest.mark.asyncio
    async def test_resolve_question_via_update_self(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        store = SelfModelStore(config.data_dir / "self_model.json")
        qid = store.add_question("What should be resolved?")

        result = await _call(
            "update_self",
            {"field": "resolve_question", "value": qid},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert f"Resolved question {qid}" in result

    @pytest.mark.asyncio
    async def test_update_question_importance_via_update_self(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        store = SelfModelStore(config.data_dir / "self_model.json")
        qid = store.add_question("What deserves attention?", importance=2)

        result = await _call(
            "update_self",
            {"field": "question_importance", "value": {"id": qid, "importance": 5}},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert f"Updated question importance for {qid}" in result

    @pytest.mark.asyncio
    async def test_new_question_via_update_self(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "update_self",
            {
                "field": "new_question",
                "value": {"question": "What is still unfinished?", "importance": 99},
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        store = SelfModelStore(config.data_dir / "self_model.json")
        entry = store.get_question_log()[0]

        assert result == f"Holding new question {entry['id']} (importance: 5)."
        assert entry["question"] == "What is still unfinished?"
        assert entry["importance"] == 5
        assert store.get().unresolved_questions == ["What is still unfinished?"]

    @pytest.mark.asyncio
    async def test_new_question_non_numeric_importance_defaults_to_three(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "update_self",
            {
                "field": "new_question",
                "value": {"question": "What should be held?", "importance": "5"},
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        entry = SelfModelStore(config.data_dir / "self_model.json").get_question_log()[
            0
        ]

        assert result == f"Holding new question {entry['id']} (importance: 3)."
        assert entry["importance"] == 3

    @pytest.mark.asyncio
    async def test_new_question_rejects_non_dict_value(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "update_self",
            {"field": "new_question", "value": "What is still unfinished?"},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        store = SelfModelStore(config.data_dir / "self_model.json")

        assert result == 'new_question expects {"question": str, "importance": 1-5}.'
        assert store.get_question_log() == []

    @pytest.mark.asyncio
    async def test_unresolved_questions_list_shim_tracks_and_resolves(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        store = SelfModelStore(config.data_dir / "self_model.json")
        keep_id = store.add_question("Keep this edge", importance=4)
        removed_id = store.add_question("Resolve by omission", importance=5)

        result = await _call(
            "update_self",
            {
                "field": "unresolved_questions",
                "value": [
                    "A raw question from the old path",
                    keep_id,
                    "Keep this edge",
                ],
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        updated = SelfModelStore(config.data_dir / "self_model.json")
        log = updated.get_question_log()
        log_by_id = {entry["id"]: entry for entry in log}

        assert result == (
            "Updated self.unresolved_questions (1 converted to tracked questions, "
            "1 resolved)."
        )
        assert log_by_id[keep_id]["resolved"] is False
        assert log_by_id[removed_id]["resolved"] is True
        assert updated.get().unresolved_questions == [
            "A raw question from the old path",
            "Keep this edge",
        ]
        assert sum(1 for entry in log if entry["question"] == "Keep this edge") == 1

    @pytest.mark.asyncio
    async def test_rejects_invalid_field(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "update_self",
            {"field": "nonexistent_field", "value": "anything"},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "don't have a sense of" in result

    @pytest.mark.asyncio
    async def test_rejects_string_for_dict_field(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "update_self",
            {"field": "preferences", "value": "likes quiet work"},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "doesn't quite fit" in result
        assert "preferences" in result

    @pytest.mark.asyncio
    async def test_rejects_string_for_list_field(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "update_self",
            {"field": "current_goals", "value": "ship the patch"},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "doesn't quite fit" in result
        assert "current_goals" in result


class TestGetEpisode:
    @pytest.mark.asyncio
    async def test_get_nonexistent(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        result = await _call(
            "get_episode",
            {"episode_id": "ep_nonexistent"},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "not found" in result

    @pytest.mark.asyncio
    async def test_get_episode_after_create(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        """get_episode returns details after creation."""
        m1 = await memory.save(content="First thing")
        m2 = await memory.save(content="Second thing")
        create_result = await _call(
            "create_episode",
            {"memory_ids": [m1.id, m2.id], "summary": "Two things happened"},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "Created episode" in create_result
        # Extract episode ID
        ep_id = create_result.split("Created episode ")[1].split(" ")[0]

        get_result = await _call(
            "get_episode",
            {"episode_id": ep_id},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "Two things happened" in get_result
        assert "Memories: 2" in get_result


class TestCreateEpisode:
    @pytest.mark.asyncio
    async def test_create(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        m1 = await memory.save(content="Morning walk")
        result = await _call(
            "create_episode",
            {"memory_ids": [m1.id], "summary": "Morning routine"},
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "Created episode" in result
        assert "1 memories" in result


# === Integration: Flow tests ===


class TestSessionFlow:
    @pytest.mark.asyncio
    async def test_full_session(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        wake = await _call(
            "wake_up", {}, config, memory, desire, episodes, consolidation
        )
        assert "---" in wake

        intro = await _call(
            "introspect", {}, config, memory, desire, episodes, consolidation
        )
        assert "---" in intro

        rem = await _call(
            "remember",
            {
                "content": "I feel curious.",
                "category": "introspection",
                "emotion": "curious",
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "Saved" in rem


class TestHeartbeatFlow:
    @pytest.mark.asyncio
    async def test_full_heartbeat(
        self,
        config: EgoConfig,
        memory: MemoryStore,
        desire: DesireEngine,
        episodes: EpisodeStore,
        consolidation: ConsolidationEngine,
    ) -> None:
        """Heartbeat flow: attune → introspect → remember."""
        feel = await _call(
            "attune", {}, config, memory, desire, episodes, consolidation
        )
        assert "---" in feel

        intro = await _call(
            "introspect", {}, config, memory, desire, episodes, consolidation
        )
        assert "---" in intro

        rem = await _call(
            "remember",
            {
                "content": "Heartbeat reflection: feeling restless.",
                "category": "introspection",
                "emotion": "curious",
            },
            config,
            memory,
            desire,
            episodes,
            consolidation,
        )
        assert "Saved" in rem


class TestToolDefinitionSize:
    @pytest.mark.asyncio
    async def test_list_tools_response_size(self) -> None:
        import json

        tools = await server_mod.list_tools()
        total_text = json.dumps([t.model_dump() for t in tools], ensure_ascii=False)
        total_chars = len(total_text)
        assert len(tools) == 16
        # Target: 9,000 chars or less. Current definitions are ~8,530 chars and
        # reviewed as necessary-and-sufficient; the ceiling leaves room for small
        # future params while still catching runaway bloat (a ~470-char margin,
        # not the 32-char tripwire it briefly was).
        assert total_chars <= 9000, (
            f"Tool definitions too large: {total_chars} chars (target: ≤9,000)"
        )
