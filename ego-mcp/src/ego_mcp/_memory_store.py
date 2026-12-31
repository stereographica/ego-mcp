"""Chroma-backed MemoryStore implementation."""

from __future__ import annotations

import logging
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

from ego_mcp import _memory_queries
from ego_mcp._lexical_index import LexicalIndex
from ego_mcp._memory_serialization import links_to_json, memory_to_chromadb
from ego_mcp.chromadb_compat import load_chromadb
from ego_mcp.config import EgoConfig
from ego_mcp.embedding import EgoEmbeddingFunction
from ego_mcp.hopfield import ModernHopfieldNetwork
from ego_mcp.types import (
    BodyState,
    Category,
    Emotion,
    EmotionalTrace,
    LinkType,
    Memory,
    MemoryLink,
    MemorySearchResult,
)

logger = logging.getLogger(__name__)
chromadb = load_chromadb()


def _timestamp_at_least(candidate: str, current: str) -> bool:
    """Whether ``candidate`` is no older than ``current`` (ISO 8601 strings)."""
    try:
        return datetime.fromisoformat(candidate) >= datetime.fromisoformat(current)
    except ValueError:
        # Unparsable timestamps still compare lexicographically well enough to
        # keep the newest write; never raise here, the cache is optional.
        return candidate >= current


class MemoryStore:
    """ChromaDB-backed memory storage with semantic search, Hopfield recall, and auto-linking."""

    def __init__(self, config: EgoConfig, embedding_fn: EgoEmbeddingFunction) -> None:
        self._config = config
        self._embedding_fn = embedding_fn
        self._client: Any = None
        self._collection: Any = None
        self._hopfield = ModernHopfieldNetwork(beta=4.0, n_iters=3)
        self._last_recall_metadata: dict[str, object] = {}
        # D7: the primary emotion of the newest memory saved in this process.
        # Empty until something is saved — an unknown mood is acceptable and is
        # excluded from the distinct-mood count, so no startup scan warms it.
        self._latest_emotion: str = ""
        self._latest_emotion_at: str = ""
        self._lexical: LexicalIndex | None = None
        if config.lexical_search_enabled:
            self._lexical = LexicalIndex(config.data_dir / "fts" / "memories.db")

    def connect(self) -> None:
        """Initialize ChromaDB connection."""
        chroma_dir = self._config.data_dir / "chroma"
        chroma_dir.mkdir(parents=True, exist_ok=True)
        db_path = str(chroma_dir)
        self._client = chromadb.PersistentClient(path=db_path)
        self._collection = self._client.get_or_create_collection(
            name="ego_memories",
            embedding_function=self._embedding_fn,
        )
        if self._lexical is not None:
            self._lexical.connect()
            if self._lexical.available and self._lexical.count() != int(
                self._collection.count()
            ):
                # Bootstrap/self-heal: rebuild the lexical index from
                # whatever ChromaDB currently holds. Covers both a fresh
                # install (lexical empty, collection populated) and an
                # index that has drifted out of sync.
                total = int(self._collection.count())
                if total > 0:
                    existing = self._collection.get(
                        limit=total, include=["documents"]
                    )
                    ids = existing.get("ids", [])
                    docs = existing.get("documents", [])
                    self._lexical.rebuild(zip(ids, docs))
                else:
                    self._lexical.rebuild([])

    def close(self) -> None:
        """Best-effort shutdown for ChromaDB client resources."""
        if self._lexical is not None:
            self._lexical.close()
        if self._client is None:
            return
        server = getattr(self._client, "_server", None)
        if server is not None and hasattr(server, "stop"):
            try:
                server.stop()
            except Exception:
                pass
        self._client = None
        self._collection = None

    @property
    def lexical(self) -> LexicalIndex | None:
        """Return the lexical (BM25) index, or None if disabled/unavailable."""
        return self._lexical

    def _ensure_connected(self) -> Any:
        if self._collection is None:
            self.connect()
        assert self._collection is not None
        return self._collection

    def get_client(self) -> Any:
        """Return active vector-store client (connect lazily if needed)."""
        if self._client is None:
            self.connect()
        assert self._client is not None
        return self._client

    @property
    def data_dir(self) -> Path:
        """Return configured data directory path."""
        return self._config.data_dir

    def embed(self, texts: list[str]) -> list[list[float]]:
        """Embed texts using the configured embedding function."""
        return self._embedding_fn(texts)

    @property
    def last_recall_metadata(self) -> dict[str, object]:
        return dict(self._last_recall_metadata)

    def collection_count(self) -> int:
        """Return number of stored memories."""
        return int(self._ensure_connected().count())

    def latest_emotion(self) -> str:
        """Primary emotion of the newest memory saved in this process.

        A cheap in-memory read: recall asks for the current mood on every call,
        and a full listing would deserialize and sort the whole collection each
        time. ``""`` until the first save — an unknown mood is allowed (D7
        excludes it from the distinct-mood count) and is not worth a scan.
        """
        return self._latest_emotion

    def _remember_latest_emotion(self, memory: Memory) -> None:
        """Keep the cached mood pointing at the newest memory we have saved."""
        timestamp = str(memory.timestamp or "")
        if self._latest_emotion_at and not _timestamp_at_least(
            timestamp, self._latest_emotion_at
        ):
            return
        self._latest_emotion = str(memory.emotional_trace.primary.value)
        self._latest_emotion_at = timestamp

    async def save(
        self,
        content: str,
        emotion: str = "neutral",
        secondary: list[str] | None = None,
        intensity: float = 0.5,
        importance: int = 3,
        category: str = "daily",
        valence: float = 0.0,
        arousal: float = 0.5,
        body_state: dict[str, Any] | None = None,
        tags: list[str] | None = None,
        private: bool = False,
        anticipated_at: str = "",
        anticipation_surfaced: bool = False,
    ) -> Memory:
        """Save a single memory."""
        collection = self._ensure_connected()
        memory_id = f"mem_{uuid.uuid4().hex[:12]}"
        timestamp = Memory.now_iso()

        try:
            primary_emotion = Emotion(emotion)
        except ValueError:
            primary_emotion = Emotion.NEUTRAL

        try:
            cat = Category(category)
        except ValueError:
            cat = Category.DAILY

        secondary_emotions: list[Emotion] = []
        if secondary:
            for token in secondary:
                try:
                    secondary_emotions.append(Emotion(token))
                except ValueError:
                    continue

        state_obj: BodyState | None = None
        if body_state:
            try:
                state_obj = BodyState(
                    time_phase=str(body_state.get("time_phase", "unknown")),
                )
            except (TypeError, ValueError):
                state_obj = None

        memory = Memory(
            id=memory_id,
            content=content,
            timestamp=timestamp,
            emotional_trace=EmotionalTrace(
                primary=primary_emotion,
                secondary=secondary_emotions,
                intensity=float(intensity),
                valence=valence,
                arousal=arousal,
                body_state=state_obj,
            ),
            importance=importance,
            category=cat,
            tags=tags or [],
            is_private=bool(private),
            access_count=0,
            last_accessed="",
            anticipated_at=anticipated_at,
            anticipation_surfaced=bool(anticipation_surfaced),
        )
        collection.add(
            ids=[memory_id],
            documents=[content],
            metadatas=[memory_to_chromadb(memory)],
        )
        if self._lexical is not None:
            self._lexical.add(memory_id, content)
        self._remember_latest_emotion(memory)
        return memory

    async def save_with_auto_link(
        self,
        content: str,
        emotion: str = "neutral",
        secondary: list[str] | None = None,
        intensity: float = 0.5,
        importance: int = 3,
        category: str = "daily",
        valence: float = 0.0,
        arousal: float = 0.5,
        body_state: dict[str, Any] | None = None,
        tags: list[str] | None = None,
        private: bool = False,
        link_threshold: float = 0.3,
        max_links: int = 5,
        dedup_threshold: float = 0.05,
        anticipated_at: str = "",
        anticipation_surfaced: bool = False,
    ) -> tuple[Memory | None, int, list[MemorySearchResult], MemorySearchResult | None]:
        """Save memory and auto-link bidirectionally to similar existing memories.

        Returns:
            (saved_memory_or_none, num_links_created, linked_results, duplicate_of)
        """
        collection = self._ensure_connected()

        if int(collection.count()) > 0:
            dedup_candidates = await self.search(content, n_results=1)
            if dedup_candidates and dedup_candidates[0].distance < dedup_threshold:
                return None, 0, [], dedup_candidates[0]

        memory = await self.save(
            content=content,
            emotion=emotion,
            secondary=secondary,
            intensity=intensity,
            importance=importance,
            category=category,
            valence=valence,
            arousal=arousal,
            body_state=body_state,
            tags=tags,
            private=private,
            anticipated_at=anticipated_at,
            anticipation_surfaced=anticipation_surfaced,
        )

        num_links = 0
        linked_results: list[MemorySearchResult] = []
        try:
            similar = await self.search(content, n_results=max_links + 1)
            for result in similar:
                if result.memory.id == memory.id:
                    continue
                if result.distance < link_threshold:
                    linked_results.append(result)
                    confidence = 1.0 - result.distance
                    memory.linked_ids.append(
                        MemoryLink(
                            target_id=result.memory.id,
                            link_type=LinkType.SIMILAR,
                            confidence=confidence,
                        )
                    )
                    existing_links = list(result.memory.linked_ids)
                    existing_links.append(
                        MemoryLink(
                            target_id=memory.id,
                            link_type=LinkType.SIMILAR,
                            confidence=confidence,
                        )
                    )
                    collection.update(
                        ids=[result.memory.id],
                        metadatas=[{"linked_ids": links_to_json(existing_links)}],
                    )

                    num_links += 1
                    if num_links >= max_links:
                        break

            if num_links > 0:
                collection.update(
                    ids=[memory.id],
                    metadatas=[{"linked_ids": links_to_json(memory.linked_ids)}],
                )
        except (ValueError, KeyError) as e:
            logger.warning("Auto-link failed: %s", e)

        return memory, num_links, linked_results, None

    async def link_memories(
        self, source_id: str, target_id: str, link_type: str = "related"
    ) -> bool:
        """Create a bidirectional link between two memories.

        Returns True if a new link was created, False if already linked.
        """
        collection = self._ensure_connected()
        try:
            lt = LinkType(link_type)
        except ValueError:
            lt = LinkType.RELATED

        source = await self.get_by_id(source_id)
        target = await self.get_by_id(target_id)
        if source is None or target is None:
            logger.warning("Cannot link: one or both memories not found")
            return False

        if any(
            link.target_id == target_id and link.link_type == lt
            for link in source.linked_ids
        ):
            return False

        source.linked_ids.append(MemoryLink(target_id=target_id, link_type=lt))
        collection.update(
            ids=[source_id],
            metadatas=[{"linked_ids": links_to_json(source.linked_ids)}],
        )

        target.linked_ids.append(MemoryLink(target_id=source_id, link_type=lt))
        collection.update(
            ids=[target_id],
            metadatas=[{"linked_ids": links_to_json(target.linked_ids)}],
        )

        return True

    async def bump_link_confidence(
        self,
        source_id: str,
        target_id: str,
        delta: float = 0.1,
    ) -> bool:
        """Increase bidirectional link confidence and persist metadata.

        If the link does not exist, create a related link with baseline confidence.
        """
        collection = self._ensure_connected()
        source = await self.get_by_id(source_id)
        target = await self.get_by_id(target_id)
        if source is None or target is None:
            return False

        clamped_delta = max(0.0, min(1.0, delta))

        def _bump(memory: Memory, other_id: str) -> bool:
            for link in memory.linked_ids:
                if link.target_id == other_id:
                    before = link.confidence
                    link.confidence = min(1.0, max(0.0, before + clamped_delta))
                    return link.confidence != before
            memory.linked_ids.append(
                MemoryLink(
                    target_id=other_id,
                    link_type=LinkType.RELATED,
                    confidence=min(1.0, 0.5 + clamped_delta),
                )
            )
            return True

        changed_source = _bump(source, target_id)
        changed_target = _bump(target, source_id)

        if changed_source:
            collection.update(
                ids=[source_id],
                metadatas=[{"linked_ids": links_to_json(source.linked_ids)}],
            )
        if changed_target:
            collection.update(
                ids=[target_id],
                metadatas=[{"linked_ids": links_to_json(target.linked_ids)}],
            )
        return changed_source or changed_target

    async def search(
        self,
        query: str,
        n_results: int = 5,
        emotion_filter: str | None = None,
        category_filter: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        valence_range: list[float] | None = None,
        arousal_range: list[float] | None = None,
    ) -> list[MemorySearchResult]:
        """Search memories by semantic similarity with optional filters."""
        return await _memory_queries.search(
            self,
            query=query,
            n_results=n_results,
            emotion_filter=emotion_filter,
            category_filter=category_filter,
            date_from=date_from,
            date_to=date_to,
            valence_range=valence_range,
            arousal_range=arousal_range,
        )

    async def recall(
        self,
        context: str,
        n_results: int = 3,
        emotion_filter: str | None = None,
        category_filter: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        valence_range: list[float] | None = None,
        arousal_range: list[float] | None = None,
        proust_probability: float = _memory_queries.PROUST_PROBABILITY,
        relationship_store: Any = None,
        access_mood: str = "",
    ) -> list[MemorySearchResult]:
        """Recall memories using semantic search + Hopfield hybrid."""
        return await _memory_queries.recall(
            self,
            context=context,
            n_results=n_results,
            emotion_filter=emotion_filter,
            category_filter=category_filter,
            date_from=date_from,
            date_to=date_to,
            valence_range=valence_range,
            arousal_range=arousal_range,
            proust_probability=proust_probability,
            relationship_store=relationship_store,
            access_mood=access_mood,
        )

    async def list_recent(
        self, n: int = 10, category_filter: str | None = None
    ) -> list[Memory]:
        """List recent memories sorted by timestamp descending."""
        return await _memory_queries.list_recent(
            self, n=n, category_filter=category_filter
        )

    def list_anticipations(self, include_surfaced: bool = False) -> list[Memory]:
        """List memories that carry an anticipated_at target."""
        return _memory_queries.list_anticipations(
            self, include_surfaced=include_surfaced
        )

    def mark_anticipation_surfaced(self, memory_id: str) -> None:
        """Mark an anticipated memory's arrived prompt as already surfaced."""
        _memory_queries.mark_anticipation_surfaced(self, memory_id)

    async def get_by_id(self, memory_id: str) -> Memory | None:
        """Retrieve a specific memory by ID."""
        return await _memory_queries.get_by_id(self, memory_id)

    def private_ids(self, memory_ids: list[str]) -> set[str]:
        """Return which of ``memory_ids`` belong to private memories."""
        return _memory_queries.private_ids(self, memory_ids)

    async def delete(self, memory_id: str) -> Memory | None:
        """Delete a memory and clean reverse links from linked targets."""
        return await _memory_queries.delete(self, memory_id)
