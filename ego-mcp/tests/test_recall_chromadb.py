"""Recall against the real ChromaDB, whose return types the fakes do not share."""

from __future__ import annotations

import json
import time
from collections.abc import Iterator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from ego_mcp import timezone_utils
from ego_mcp.config import EgoConfig
from ego_mcp.consolidation import ConsolidationEngine
from ego_mcp.embedding import EgoEmbeddingFunction
from ego_mcp.memory import MemoryStore

VECTORS = {
    "query": [1.0, 0.0, 0.0, 0.0],
    "far": [0.1, 1.0, 0.0, 0.0],
    "middle": [0.6, 0.0, 1.0, 0.0],
    "near": [1.0, 0.0, 0.0, 0.2],
}


class VectorProvider:
    """Looks vectors up by text, so distances are chosen by the test."""

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [VECTORS[text] for text in texts]


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[MemoryStore]:
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("EGO_MCP_DATA_DIR", str(tmp_path / "data"))
    memory = MemoryStore(EgoConfig.from_env(), EgoEmbeddingFunction(VectorProvider()))
    memory.connect()
    yield memory
    memory.close()


async def test_hopfield_scores_reach_the_ranking(
    store: MemoryStore, caplog: pytest.LogCaptureFixture
) -> None:
    # Saved farthest first: storage order must not be mistaken for rank order.
    for text in ("far", "middle", "near"):
        await store.save(content=text, emotion="neutral")
    semantic = {r.memory.content: r for r in await store.search("query", n_results=3)}

    results = await store.recall("query", n_results=3, proust_probability=0.0)

    assert "Hopfield recall fallback" not in caplog.text
    assert store._hopfield.n_memories == 3
    assert [r.memory.content for r in results] == ["near", "middle", "far"]
    _, similarities = store._hopfield.retrieve(VECTORS["query"])
    hopfield = {
        r.content: r.hopfield_score
        for r in store._hopfield.recall_results(similarities, k=3)
    }
    assert max(hopfield, key=lambda text: hopfield[text]) == "near"
    for result in results:
        text = result.memory.content
        expected = semantic[text].score * 0.6 + (1.0 - hopfield[text]) * 0.4
        assert result.score == pytest.approx(expected, abs=1e-3)


# -- filters -----------------------------------------------------------------


def add_rows(
    store: MemoryStore, rows: dict[str, tuple[str, dict[str, object]]]
) -> None:
    """Add memories with given metadata; each value is (vector name, metadata)."""
    store._ensure_connected().add(
        ids=list(rows),
        documents=[f"text of {memory_id}" for memory_id in rows],
        embeddings=[VECTORS[vector] for vector, _metadata in rows.values()],
        metadatas=[metadata for _vector, metadata in rows.values()],
    )


@pytest.mark.parametrize(
    "conditions",
    [
        {"date_to": "2024-12-31"},
        {"valence_range": [-1.0, -0.5]},
        {"arousal_range": [0.8, 1.0]},
    ],
)
async def test_filters_find_a_match_behind_many_closer_memories(
    store: MemoryStore, conditions: dict[str, Any]
) -> None:
    recent = {"timestamp": "2026-05-01T00:00:00+00:00", "valence": 0.5, "arousal": 0.2}
    old = {"timestamp": "2024-05-01T00:00:00+00:00", "valence": -0.9, "arousal": 0.9}
    # Distinct vectors: ChromaDB's index cannot route past a crowd of equal ones.
    crowd = {f"near_{i}": (f"near_{i}", recent) for i in range(60)}
    for index, name in enumerate(crowd):
        VECTORS[name] = [1.0, 0.0, index / 100, 0.2]
    add_rows(store, {**crowd, "match": ("far", old)})

    found = await store.search("query", n_results=3, **conditions)
    recalled = await store.recall(
        "query", n_results=3, proust_probability=0.0, **conditions
    )

    assert [result.memory.id for result in found] == ["match"]
    assert [result.memory.id for result in recalled] == ["match"]


async def test_filter_with_more_matches_than_fit_one_statement(
    store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("ego_mcp._memory_queries._MAX_IDS_PER_QUERY", 1)
    add_rows(
        store,
        {name: (name, {"valence": 0.8}) for name in ("far", "middle", "near")},
    )
    found = await store.search("query", n_results=2, valence_range=[0.5, 1.0])
    assert [result.memory.id for result in found] == ["near", "middle"]


async def test_linked_memories_must_match_the_filter_too(store: MemoryStore) -> None:
    links = json.dumps(
        [{"target_id": "linked", "link_type": "related", "confidence": 1.0}]
    )
    add_rows(
        store,
        {
            "match": ("near", {"valence": 0.8, "linked_ids": links}),
            "linked": ("middle", {"valence": -0.8}),
        },
    )
    results = await store.recall(
        "query", n_results=5, valence_range=[0.5, 1.0], proust_probability=0.0
    )
    assert [result.memory.id for result in results] == ["match"]


async def test_dates_are_compared_as_moments(
    store: MemoryStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EGO_MCP_TIMEZONE", "Asia/Tokyo")
    add_rows(
        store,
        {
            # 2026-05-02 03:00 in Tokyo, although the string says May 1st.
            "utc": ("near", {"timestamp": "2026-05-01T18:00:00+00:00"}),
            "tokyo": ("near", {"timestamp": "2026-05-02T01:00:00+09:00"}),
        },
    )
    found = await store.search("query", date_from="2026-05-02", date_to="2026-05-02")
    assert {result.memory.id for result in found} == {"utc", "tokyo"}
    assert [memory.id for memory in await store.list_recent()] == ["utc", "tokyo"]


# -- consolidation -----------------------------------------------------------


class CountingProvider:
    def __init__(self) -> None:
        self.calls = 0

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        return [[1.0, 0.0] for _ in texts]


async def test_consolidation_of_a_busy_day(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every memory linked to every other used to take minutes and stop early."""
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setenv("EGO_MCP_DATA_DIR", str(tmp_path / "data"))
    provider = CountingProvider()
    store = MemoryStore(EgoConfig.from_env(), EgoEmbeddingFunction(provider))
    store.connect()
    try:
        now = timezone_utils.now()
        store._ensure_connected().add(
            ids=[f"mem_{index}" for index in range(60)],
            documents=[f"text {index}" for index in range(60)],
            embeddings=[[1.0, index / 1000] for index in range(60)],
            metadatas=[
                {
                    "timestamp": (now - timedelta(minutes=index)).isoformat(),
                    "emotion": "curious",
                    "intensity": 0.5,
                }
                for index in range(60)
            ],
        )
        provider.calls = 0
        started = time.monotonic()
        stats = await ConsolidationEngine().run(store)
        elapsed = time.monotonic() - started

        assert provider.calls == 0
        assert elapsed < 10
        assert [len(cluster) for cluster in stats.detected_clusters] == [60]
        first = await store.get_by_id("mem_0")
        assert first is not None
        assert len({link.target_id for link in first.linked_ids}) == 59
    finally:
        store.close()
