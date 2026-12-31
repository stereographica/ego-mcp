"""Tests for how the server builds its parts and hands them to the handlers."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import fields, replace
from pathlib import Path
from typing import Any

import pytest

import ego_mcp._server_runtime as runtime_mod
import ego_mcp.server as server_mod
from ego_mcp._server_surface_memory import _REMEMBER_DUPLICATE_PREFIX, EMOTION_DEFAULTS
from ego_mcp._server_tools import BACKEND_TOOLS, SURFACE_TOOLS
from ego_mcp.config import EgoConfig
from tests.fakes import FakeEmbeddingProvider

TOOL_NAMES = [tool.name for tool in SURFACE_TOOLS + BACKEND_TOOLS]
VALID_ARGS: dict[str, dict[str, Any]] = {
    "remember": {"content": "note", "emotion": "calm", "category": "technical"},
}


class _RecordingDesire:
    def __init__(self) -> None:
        self.satisfied: list[tuple[str, str | None]] = []

    def require_valid_catalog(self) -> None:
        pass

    def satisfy_implicit(self, tool_name: str, category: str | None = None) -> None:
        self.satisfied.append((tool_name, category))


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> EgoConfig:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("EGO_MCP_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EGO_MCP_WORKSPACE_DIR", str(tmp_path / "workspace"))
    for field in fields(runtime_mod.current):
        monkeypatch.setattr(runtime_mod.current, field.name, None)
    monkeypatch.setattr(
        server_mod, "create_embedding_provider", lambda _config: FakeEmbeddingProvider()
    )
    return EgoConfig.from_env()


@pytest.fixture
def started(config: EgoConfig) -> Iterator[EgoConfig]:
    server_mod.init_server(config)
    yield config
    runtime_mod.get_memory().close()


async def _dispatch_recorded(
    name: str, config: EgoConfig, monkeypatch: pytest.MonkeyPatch, reply: str = "done"
) -> tuple[tuple[Any, ...], dict[str, Any], dict[str, Any], _RecordingDesire]:
    """Dispatch ``name`` to a recorder and return what the handler was given."""
    calls: list[tuple[tuple[Any, ...], dict[str, Any]]] = []

    def record(*args: Any, **kwargs: Any) -> str:
        calls.append((args, kwargs))
        return reply

    monkeypatch.setattr(server_mod, f"_handle_{name}", record)
    monkeypatch.setattr(runtime_mod.current, "notions", "notions")
    monkeypatch.setattr(runtime_mod.current, "signal_cache", "cache")
    desire = _RecordingDesire()
    tool_args = dict(VALID_ARGS.get(name, {}))
    text = await server_mod._dispatch(
        name,
        tool_args,
        config,
        "memory",  # type: ignore[arg-type]
        desire,  # type: ignore[arg-type]
        "episodes",  # type: ignore[arg-type]
        "consolidation",  # type: ignore[arg-type]
    )
    assert text == reply
    [(args, kwargs)] = calls
    return args, kwargs, tool_args, desire


@pytest.mark.parametrize("name", TOOL_NAMES)
async def test_each_tool_reaches_its_handler_with_its_own_parts(
    name: str, config: EgoConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    args, kwargs, tool_args, desire = await _dispatch_recorded(
        name, config, monkeypatch
    )

    expected: dict[str, tuple[Any, ...]] = {
        "wake_up": (config, "memory", desire),
        "attune": (config, "memory", tool_args, desire),
        "introspect": (config, "memory", desire, tool_args),
        "consider_them": (config, "memory", tool_args, desire),
        "remember": (config, "memory", tool_args),
        "recall": (config, "memory", tool_args),
        "pause": (),
        "consolidate": ("memory", "consolidation", config),
        "forget": ("memory", tool_args),
        "link_memories": ("memory", tool_args),
        "update_relationship": (config, tool_args),
        "update_self": (config, tool_args),
        "configure_desires": (
            str(config.data_dir / "settings" / "desires.json"),
            tool_args,
        ),
        "get_episode": ("episodes", "memory", tool_args),
        "create_episode": ("episodes", tool_args),
        "curate_notions": (tool_args, "notions", config),
    }
    assert args == expected[name]
    if name == "remember":
        assert kwargs == {
            "desire_engine": desire,
            "embed_fn": None,
            "signal_cache": "cache",
        }
    else:
        assert kwargs == {}


@pytest.mark.parametrize("name", TOOL_NAMES)
async def test_only_tools_that_speak_to_a_desire_satisfy_it(
    name: str, config: EgoConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, _, desire = await _dispatch_recorded(name, config, monkeypatch)

    silent = {"pause", "forget", "link_memories", "configure_desires"}
    silent |= {"get_episode", "create_episode"}
    counts_as = {"curate_notions": "consolidate"}.get(name, name)
    category = "technical" if name == "remember" else None
    assert desire.satisfied == ([] if name in silent else [(counts_as, category)])


async def test_a_refused_duplicate_satisfies_nothing(
    config: EgoConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    reply = f"{_REMEMBER_DUPLICATE_PREFIX}\nExisting: ..."
    _, _, _, desire = await _dispatch_recorded("remember", config, monkeypatch, reply)
    assert desire.satisfied == []


async def test_an_unknown_tool_is_named(config: EgoConfig) -> None:
    text = await server_mod._dispatch(
        "no_such_tool",
        {},
        config,
        None,  # type: ignore[arg-type]
        _RecordingDesire(),  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
    )
    assert text == "Unknown tool: no_such_tool"


async def test_init_server_keeps_every_store_in_the_configured_directory(
    started: EgoConfig,
) -> None:
    current = runtime_mod.current
    unset = {f.name for f in fields(current) if getattr(current, f.name) is None}
    assert unset <= {"last_reread_id"}
    assert current.config is started

    for content in ("first note", "second note", "third note"):
        await server_mod.call_tool("remember", {"content": content, "emotion": "calm"})
    memories = await runtime_mod.get_memory().list_recent(n=3)
    episode = await runtime_mod.get_episodes().create(
        [memory.id for memory in memories], "a day"
    )
    assert await runtime_mod.get_episodes().get_by_id(episode.id) is not None

    data_dir = started.data_dir
    assert (data_dir / "chroma").is_dir()
    assert (data_dir / "desire_state.json").is_file()
    assert (data_dir / "cache" / "signal_embeddings.json").is_file()
    assert started.workspace_dir is not None
    assert list(started.workspace_dir.rglob("*.md"))


async def test_init_server_closes_the_store_it_replaces(started: EgoConfig) -> None:
    first = runtime_mod.get_memory()
    closed: list[bool] = []
    close = first.close

    def record_close() -> None:
        closed.append(True)
        close()

    first.close = record_close  # type: ignore[method-assign]
    server_mod.init_server(replace(started, data_dir=started.data_dir / "other"))

    assert closed == [True]
    assert runtime_mod.get_memory() is not first


@pytest.mark.parametrize("emotion", ["excited", "sad", "neutral"])
async def test_remember_fills_in_the_feeling_from_the_emotion(
    emotion: str, started: EgoConfig
) -> None:
    del started
    await server_mod.call_tool("remember", {"content": "a note", "emotion": emotion})
    [memory] = await runtime_mod.get_memory().list_recent(n=1)
    trace = memory.emotional_trace
    assert (trace.intensity, trace.valence, trace.arousal) == EMOTION_DEFAULTS[emotion]
