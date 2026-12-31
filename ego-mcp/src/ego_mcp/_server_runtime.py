"""The objects one server process works with, and per-call tool metadata."""

from __future__ import annotations

from contextvars import ContextVar
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ego_mcp.config import EgoConfig
    from ego_mcp.consolidation import ConsolidationEngine
    from ego_mcp.desire import DesireEngine
    from ego_mcp.desire_satisfaction import SignalEmbeddingCache
    from ego_mcp.episode import EpisodeStore
    from ego_mcp.impulse import ImpulseManager
    from ego_mcp.memory import MemoryStore
    from ego_mcp.notion import NotionStore
    from ego_mcp.workspace_sync import WorkspaceMemorySync


@dataclass
class ServerRuntime:
    """Filled by ``init_server``; a field is ``None`` until then.

    ``workspace_sync`` stays ``None`` when no workspace is configured.
    """

    config: EgoConfig | None = None
    memory: MemoryStore | None = None
    desire: DesireEngine | None = None
    episodes: EpisodeStore | None = None
    consolidation: ConsolidationEngine | None = None
    notions: NotionStore | None = None
    impulse: ImpulseManager | None = None
    signal_cache: SignalEmbeddingCache | None = None
    workspace_sync: WorkspaceMemorySync | None = None
    # The rereading recall showed last, so it is not shown twice in a row.
    last_reread_id: str | None = None


current = ServerRuntime()
_tool_metadata: ContextVar[dict[str, object]] = ContextVar("tool_metadata", default={})


def _initialized[T](value: T | None, name: str) -> T:
    if value is None:
        raise RuntimeError(f"Server not initialized: {name} is not configured")
    return value


def get_config() -> EgoConfig:
    return _initialized(current.config, "config")


def get_memory() -> MemoryStore:
    return _initialized(current.memory, "memory")


def get_desire() -> DesireEngine:
    return _initialized(current.desire, "desire")


def get_episodes() -> EpisodeStore:
    return _initialized(current.episodes, "episodes")


def get_consolidation() -> ConsolidationEngine:
    return _initialized(current.consolidation, "consolidation")


def get_notion_store() -> NotionStore:
    return _initialized(current.notions, "notions")


def get_impulse_manager() -> ImpulseManager:
    return _initialized(current.impulse, "impulse")


def get_workspace_sync() -> WorkspaceMemorySync | None:
    return current.workspace_sync


def reset_tool_metadata() -> None:
    _tool_metadata.set({})


def update_tool_metadata(**kwargs: object) -> None:
    added = {key: value for key, value in kwargs.items() if value is not None}
    _tool_metadata.set({**_tool_metadata.get(), **added})


def get_tool_metadata() -> dict[str, object]:
    return dict(_tool_metadata.get())
