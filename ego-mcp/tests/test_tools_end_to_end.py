"""Tool calls through the server with real stores; only embeddings are faked."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

import ego_mcp.server as server_mod
from ego_mcp import timezone_utils
from ego_mcp._server_param_validation import InvalidParameterError
from ego_mcp.config import EgoConfig
from ego_mcp.desire_catalog import desire_catalog_settings_path
from ego_mcp.memory import MemoryStore
from ego_mcp.notion import NotionStore
from ego_mcp.types import LinkType, Notion

GLOBALS = (
    "_config",
    "_memory",
    "_desire",
    "_episodes",
    "_consolidation",
    "_workspace_sync",
    "_notions",
    "_impulse",
    "_signal_cache",
)


class HashProvider:
    """Unrelated vectors for different texts, equal in every process."""

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [
            [byte - 127.5 for byte in hashlib.sha256(text.encode()).digest()]
            for text in texts
        ]


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    return tmp_path / "workspace"


@pytest.fixture
def config(
    tmp_path: Path, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[EgoConfig]:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("EGO_MCP_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("EGO_MCP_WORKSPACE_DIR", str(workspace))
    for name in GLOBALS:
        monkeypatch.setattr(server_mod, name, None)
    monkeypatch.setattr(
        server_mod, "create_embedding_provider", lambda _config: HashProvider()
    )
    loaded = EgoConfig.from_env()
    server_mod.init_server(loaded)
    yield loaded
    server_mod._get_memory().close()


@pytest.fixture
def memory(config: EgoConfig) -> MemoryStore:
    del config
    return server_mod._get_memory()


async def call(tool: str, **args: Any) -> str:
    (content,) = await server_mod.call_tool(tool, args)
    return str(content.text)


def saved_id(response: str) -> str:
    return response.split("Saved (", 1)[1].split(")", 1)[0]


async def remember(content: str, emotion: str = "calm", **args: Any) -> str:
    return saved_id(await call("remember", content=content, emotion=emotion, **args))


# -- remember ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("argument", "value"),
    [
        ("emotion", "bittersweet"),
        ("secondary", ["happy", "bittersweet"]),
        ("category", "diary"),
        ("intensity", 1.5),
        ("valence", -1.2),
        ("arousal", -0.1),
        ("intensity", float("nan")),
    ],
)
async def test_remember_rejects_values_it_cannot_store(
    memory: MemoryStore, argument: str, value: object
) -> None:
    args = {"content": "text", "emotion": "calm", argument: value}
    with pytest.raises(InvalidParameterError, match=argument):
        await server_mod.call_tool("remember", args)
    assert memory.collection_count() == 0


@pytest.mark.parametrize(
    ("target", "step"),
    [
        ("update_notion_from_memory", "updating notions"),
        ("find_resurfacing_memories", "looking for resurfacing memories"),
        ("_find_related_forgotten_questions", "checking forgotten questions"),
        ("absence_band", "updating the relationship"),
        ("infer_desire_satisfaction", "settling desires"),
    ],
)
async def test_remember_reports_saved_when_a_later_step_fails(
    memory: MemoryStore, monkeypatch: pytest.MonkeyPatch, target: str, step: str
) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(f"ego_mcp._server_surface_memory.{target}", fail)

    response = await call(
        "remember", content="text", emotion="happy", shared_with="Alice"
    )

    assert await memory.get_by_id(saved_id(response)) is not None
    assert step in response
    assert "Do not save it again" in response


async def test_remember_with_a_broken_desire_catalog_still_reports_saved(
    config: EgoConfig, memory: MemoryStore
) -> None:
    desire_catalog_settings_path(config.data_dir).write_text("{broken")

    response = await call(
        "remember", content="text", emotion="happy", satisfies=["curiosity"]
    )

    assert memory.collection_count() == 1
    assert "Saved (" in response
    assert "settling desires" in response


async def test_remember_survives_a_failure_while_linking(
    memory: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fail(*_args: object, **_kwargs: object) -> None:
        raise ConnectionError("embedding service is down")

    monkeypatch.setattr(memory, "search", fail)
    assert "Saved (" in await call("remember", content="text", emotion="calm")


@pytest.mark.parametrize(
    "tags", [["plain", "two"], ["Kyoto, Japan", "trip"], ["[draft]"], ['say "hi", ok']]
)
async def test_tags_come_back_as_they_were_saved(
    memory: MemoryStore, tags: list[str]
) -> None:
    saved = await memory.get_by_id(await remember("text", tags=tags))
    assert saved is not None
    assert saved.tags == tags


async def test_plain_tags_keep_the_format_of_existing_data(memory: MemoryStore) -> None:
    memory_id = await remember("text", tags=["a", "b"])
    stored = memory._ensure_connected().get(ids=[memory_id], include=["metadatas"])
    assert stored["metadatas"][0]["tags"] == "a,b"


# -- forget ------------------------------------------------------------------


async def test_forget_removes_every_copy_of_the_text(
    config: EgoConfig, workspace: Path
) -> None:
    secret = "a thought that should be gone"
    memory_id = await remember(secret, category="introspection", shared_with="Alice")
    files = [path for path in workspace.rglob("*") if path.is_file()]
    assert any(secret in path.read_text() for path in files)

    await call("forget", memory_id=memory_id)

    files = [path for path in workspace.rglob("*") if path.is_file()]
    assert not any(secret in path.read_text() for path in files)
    episodes = await server_mod._get_episodes().list_episodes()
    assert len(episodes) == 1
    assert secret not in episodes[0].summary
    assert "Alice" in episodes[0].summary


async def test_forget_keeps_a_newer_monologue(config: EgoConfig) -> None:
    older = await remember("older introspection", category="introspection")
    await remember("newer introspection", category="introspection")

    await call("forget", memory_id=older)

    sync = server_mod._get_workspace_sync()
    assert sync is not None
    latest, _updated = sync.read_latest_monologue()
    assert latest == "newer introspection"


async def test_forget_leaves_no_reference_to_the_memory(memory: MemoryStore) -> None:
    forgotten = await remember("to forget")
    kept = await remember("to keep")
    # One-sided on purpose: such links exist in data of earlier versions.
    memory._ensure_connected().update(
        ids=[kept],
        metadatas=[
            {
                "linked_ids": json.dumps(
                    [{"target_id": forgotten, "link_type": "related"}]
                )
            }
        ],
    )
    notions = server_mod._get_notion_store()
    notions.save(Notion(id="n1", label="note", source_memory_ids=[forgotten, kept]))

    await call("forget", memory_id=forgotten)

    remaining = await memory.get_by_id(kept)
    assert remaining is not None
    assert remaining.linked_ids == []
    notion = notions.get_by_id("n1")
    assert notion is not None
    assert notion.source_memory_ids == [kept]


# -- links -------------------------------------------------------------------


async def test_causal_link_is_inverted_on_the_other_side(memory: MemoryStore) -> None:
    effect = await remember("the effect")
    cause = await remember("the cause")

    await call(
        "link_memories", source_id=effect, target_id=cause, link_type="caused_by"
    )

    left, right = await memory.get_by_id(effect), await memory.get_by_id(cause)
    assert left is not None and right is not None
    assert [link.link_type for link in left.linked_ids] == [LinkType.CAUSED_BY]
    assert [link.link_type for link in right.linked_ids] == [LinkType.LEADS_TO]


async def test_link_rejects_itself_and_unknown_types(memory: MemoryStore) -> None:
    left, right = await remember("one"), await remember("two")

    itself = await call("link_memories", source_id=left, target_id=left)
    unknown = await call(
        "link_memories", source_id=left, target_id=right, link_type="cousin"
    )

    assert "to itself" in itself
    assert "Unknown link type: cousin" in unknown
    stored = await memory.get_by_id(left)
    assert stored is not None
    assert stored.linked_ids == []


# -- notions -----------------------------------------------------------------


async def _linked_cluster(memory: MemoryStore, size: int = 3) -> list[str]:
    ids = [
        await remember(f"cluster text {index}", emotion="curious", tags=["cluster"])
        for index in range(size)
    ]
    for index, left in enumerate(ids):
        for right in ids[index + 1 :]:
            await memory.link_memories(left, right)
            await memory.bump_link_confidence(left, right, 0.5)
    return ids


async def test_deleted_notion_does_not_come_back(
    config: EgoConfig, memory: MemoryStore
) -> None:
    await _linked_cluster(memory)
    await call("consolidate")
    notions = server_mod._get_notion_store()
    (notion,) = notions.list_all()

    await call("curate_notions", action="delete", notion_id=notion.id)
    await call("consolidate")
    assert notions.list_all() == []

    # Neither after a restart, nor when the cluster changed a little.
    reopened = NotionStore(config.data_dir / "notions.json")
    sources = notion.source_memory_ids
    assert reopened.was_deleted(sources)
    assert reopened.was_deleted([*sources, "mem_new"])
    assert not reopened.was_deleted([sources[0], "mem_x", "mem_y"])


async def test_merge_explains_why_nothing_was_merged(config: EgoConfig) -> None:
    del config
    notions = server_mod._get_notion_store()
    notions.save(Notion(id="n1", label="one"))

    missing = await call(
        "curate_notions", action="merge", notion_id="n1", merge_into="nope"
    )
    itself = await call(
        "curate_notions", action="merge", notion_id="n1", merge_into="n1"
    )

    assert "Notion not found: nope" in missing
    assert "into itself" in itself
    assert notions.get_by_id("n1") is not None


# -- consolidate -------------------------------------------------------------


async def test_person_backfill_reaches_every_memory(
    config: EgoConfig, memory: MemoryStore
) -> None:
    collection = memory._ensure_connected()
    ids = [f"mem_{index:03d}" for index in range(120)]
    old = (timezone_utils.now() - timedelta(days=90)).isoformat()
    collection.add(
        ids=ids,
        documents=[f"text {index}" for index in range(120)],
        metadatas=[{"timestamp": old, "emotion": "calm"} for _ in ids],
    )
    episode = await server_mod._get_episodes().create(ids, "shared")
    server_mod._relationship_store(config).add_shared_episode("alice", episode.id)

    reports = [await call("consolidate") for _ in range(3)]

    assert "for 50 memory" in reports[0]
    assert "for 50 memory" in reports[1]
    assert "for 20 memory" in reports[2]
    stored = collection.get(ids=ids, include=["metadatas"])["metadatas"]
    assert all(metadata["involved_person_ids"] == "alice" for metadata in stored)


# -- configuration -----------------------------------------------------------


@pytest.mark.parametrize("content", [b"{broken", b"\xff\xfe{}", b"[]"])
async def test_configure_desires_explains_an_unreadable_file(
    config: EgoConfig, content: bytes
) -> None:
    path = desire_catalog_settings_path(config.data_dir)
    path.write_bytes(content)

    response = await call("configure_desires", action="check")

    assert "Invalid desire catalog" in response
    assert "left as it is" in response
    assert path.read_bytes() == content


def test_server_reports_its_own_version() -> None:
    from ego_mcp import __version__

    options = server_mod.server.create_initialization_options()
    assert options.server_version == __version__


# -- time windows ------------------------------------------------------------


async def test_emotion_layers_cover_their_whole_period(memory: MemoryStore) -> None:
    now = timezone_utils.now()
    rows = [("sad", now - timedelta(days=6), 1.0)] * 40
    rows += [("happy", now - timedelta(hours=1), 0.2)] * 31
    memory._ensure_connected().add(
        ids=[f"mem_{index}" for index in range(len(rows))],
        documents=[f"text {index}" for index in range(len(rows))],
        metadatas=[
            {
                "emotion": emotion,
                "timestamp": at.isoformat(),
                "intensity": intensity,
                "valence": 0.0,
                "arousal": 0.5,
            }
            for emotion, at, intensity in rows
        ],
    )

    response = await call("introspect")

    # 31 newer memories used to push the 40 sad ones out of the week.
    assert "mostly sad and happy" in response
    assert "The week started sad and settled into happy" in response


async def test_wake_up_resolves_the_companion_alias(config: EgoConfig) -> None:
    store = server_mod._relationship_store(config)
    store.update("alice", {"name": "Alice", "aliases": [config.companion_name]})
    store.add_interaction("alice", timezone_utils.now().isoformat(), tone="calm")

    response = await call("wake_up")

    assert "last shared moment earlier today;" in response
    assert "earlier today ago" not in response


async def test_introspect_passes_emergent_directions(
    config: EgoConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    del config
    received: dict[str, Any] = {}

    def record(_levels: dict[str, float], **kwargs: Any) -> str:
        received.update(kwargs)
        return "currents"

    monkeypatch.setattr("ego_mcp._server_surface_core.blend_desires", record)
    monkeypatch.setattr(
        server_mod._get_desire(), "emergent_directions", lambda: {"x": "rising"}
    )
    await call("introspect")
    assert received["emergent_directions"] == {"x": "rising"}
