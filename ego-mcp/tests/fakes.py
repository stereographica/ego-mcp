"""Fakes shared by several test modules."""

from __future__ import annotations

import hashlib


class FakeEmbeddingProvider:
    """Deterministic embeddings that are the same in every process.

    The built-in ``hash()`` is salted per process, so vectors made from it (and
    anything ranked by them) would change from one run to the next.
    """

    async def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        for text in texts:
            seed = int.from_bytes(hashlib.sha256(text.encode()).digest()[:4])
            vec = [((seed + i) % 100) / 100.0 for i in range(64)]
            norm = sum(x * x for x in vec) ** 0.5
            vectors.append([x / norm for x in vec])
        return vectors
