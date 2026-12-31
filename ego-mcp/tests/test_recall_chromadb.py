"""Recall against the real ChromaDB, whose return types the fakes do not share."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from ego_mcp.config import EgoConfig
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
