"""ego-mcp MCP server entrypoint and runtime wiring."""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any, cast

from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
)

from ego_mcp import __version__
from ego_mcp._log_privacy import (
    REDACTED_PRIVATE_MEMORY,
    begin_private_tracking,
    mark_private_text,
    redact_private_text,
)
from ego_mcp._server_backend_configure_desires import _handle_configure_desires
from ego_mcp._server_backend_consolidate import _handle_consolidate
from ego_mcp._server_backend_handlers import (
    _handle_create_episode,
    _handle_curate_notions,
    _handle_forget,
    _handle_get_episode,
    _handle_link_memories,
    _handle_update_relationship,
    _handle_update_self,
)
from ego_mcp._server_context import _relationship_store
from ego_mcp._server_emotion_formatting import _truncate_for_log
from ego_mcp._server_param_validation import (
    ToolParameterFormatError,
    find_schema_violation,
    validate_tool_arguments,
)
from ego_mcp._server_runtime import (
    current,
    get_config,
    get_consolidation,
    get_desire,
    get_episodes,
    get_impulse_manager,
    get_memory,
    get_notion_store,
    get_tool_metadata,
    reset_tool_metadata,
)
from ego_mcp._server_surface_attune import _handle_attune
from ego_mcp._server_surface_core import (
    _handle_consider_them,
    _handle_introspect,
    _handle_pause,
    _handle_wake_up,
)
from ego_mcp._server_surface_memory import (
    _REMEMBER_DUPLICATE_PREFIX,
    _handle_recall,
    _handle_remember,
)
from ego_mcp._server_tools import BACKEND_TOOLS, SURFACE_TOOLS
from ego_mcp.config import EgoConfig
from ego_mcp.consolidation import ConsolidationEngine
from ego_mcp.desire import DesireEngine
from ego_mcp.desire_catalog import (
    DesireConfigurationError,
    desire_catalog_settings_path,
)
from ego_mcp.desire_satisfaction import SignalEmbeddingCache
from ego_mcp.embedding import EgoEmbeddingFunction, create_embedding_provider
from ego_mcp.episode import EpisodeStore
from ego_mcp.impulse import ImpulseManager
from ego_mcp.interoception import get_body_state
from ego_mcp.memory import MemoryStore
from ego_mcp.migrations import run_migrations
from ego_mcp.notion import NotionStore, short_label
from ego_mcp.types import Memory
from ego_mcp.workspace_sync import WorkspaceMemorySync

logger = logging.getLogger(__name__)


async def list_tools() -> list[Tool]:
    """Return all available tools."""
    return SURFACE_TOOLS + BACKEND_TOOLS


def _sanitize_tool_args_for_logging(
    name: str, args: dict[str, Any] | None
) -> dict[str, Any]:
    """Mask sensitive values before writing tool arguments to logs."""
    if args is None:
        return {}

    safe_args = dict(args)
    if name == "remember" and bool(safe_args.get("private", False)):
        content = safe_args.get("content")
        if isinstance(content, str):
            safe_args["content_length"] = len(content)
        safe_args["content"] = REDACTED_PRIVATE_MEMORY
        for key in ("secondary", "body_state", "tags", "anticipated_at"):
            if key in safe_args:
                safe_args[key] = "[REDACTED_PRIVATE_FIELD]"
    return safe_args


def _mark_private_notion_labels(memory: MemoryStore, output: str) -> None:
    """Mark the labels in ``output`` that were built from private memories.

    A label can quote a source memory. Stored labels do not say which one, so
    any private source makes the label private for logging.
    """
    if current.notions is None:
        return
    for notion in current.notions.list_all():
        shown = {notion.label, short_label(notion.label)}
        if not any(text and text in output for text in shown):
            continue
        try:
            is_private = bool(memory.private_ids(notion.source_memory_ids))
        except Exception:
            logger.warning(
                "Could not check notion sources; label not logged", exc_info=True
            )
            is_private = True
        if is_private:
            for text in shown:
                mark_private_text(text)


def _tool_log_context() -> dict[str, str]:
    """Attach lightweight contextual fields used by dashboard log projection."""
    body_state = get_body_state()
    time_phase = body_state.get("time_phase")
    if isinstance(time_phase, str) and time_phase:
        return {"time_phase": time_phase}
    return {}


async def _completion_log_context(
    name: str,
    memory: MemoryStore,
    config: EgoConfig,
    desire: DesireEngine | None = None,
) -> dict[str, object]:
    """Attach periodic telemetry snapshots for dashboard projection."""
    extra: dict[str, object] = {}
    tool_metadata = get_tool_metadata()
    extra.update(tool_metadata)
    desire_levels = tool_metadata.get("desire_levels")
    if name == "attune" and isinstance(desire_levels, dict):
        for key, value in desire_levels.items():
            if isinstance(key, str) and isinstance(value, (int, float)):
                extra[key] = float(value)

    try:
        recent = await memory.list_recent(n=1)
    except Exception:
        logger.debug("Skipped completion telemetry snapshot", exc_info=True)
        return extra

    if not recent:
        return extra

    latest: Memory = recent[0]
    trace = latest.emotional_trace
    extra.update(
        {
            "emotion_primary": trace.primary.value,
            "emotion_intensity": float(trace.intensity),
            "valence": float(trace.valence),
            "arousal": float(trace.arousal),
        }
    )
    if trace.body_state and trace.body_state.time_phase:
        extra["time_phase"] = trace.body_state.time_phase
    if name == "wake_up":
        try:
            relationship_store = _relationship_store(config)
            person_id = (
                relationship_store.resolve_person(config.companion_name)
                or config.companion_name
            )
            relationship = relationship_store.get(person_id)
            extra["trust_level"] = float(relationship.trust_level)
            extra["total_interactions"] = relationship.total_interactions
            extra["shared_episodes_count"] = len(relationship.shared_episode_ids)
            extra["person_id"] = person_id
        except Exception:
            logger.debug("Skipped relationship telemetry snapshot", exc_info=True)
    if name == "attune" and desire is not None and "desire_levels" not in tool_metadata:
        for key, value in desire.compute_levels().items():
            extra[key] = float(value)
    return extra


async def call_tool(name: str, arguments: dict[str, Any]) -> list[TextContent]:
    """Dispatch tool calls."""
    reset_tool_metadata()
    begin_private_tracking()
    safe_args = _sanitize_tool_args_for_logging(name, arguments)
    log_context = _tool_log_context()
    logger.info(
        "Tool invocation",
        extra={"tool_name": name, "tool_args": safe_args, **log_context},
    )

    config = get_config()
    memory = get_memory()
    desire = get_desire()
    episodes = get_episodes()
    consolidation = get_consolidation()

    try:
        text = await _dispatch(
            name, arguments, config, memory, desire, episodes, consolidation
        )
    except Exception:
        logger.exception(
            "Tool execution failed",
            extra={"tool_name": name, "tool_args": safe_args, **log_context},
        )
        raise

    _mark_private_notion_labels(memory, text)
    output_excerpt, output_truncated = _truncate_for_log(redact_private_text(text))
    tool_metadata = get_tool_metadata()
    if name == "recall" and bool(tool_metadata.get("proust_triggered")):
        memory_id = tool_metadata.get("proust_memory_id")
        if isinstance(memory_id, str) and memory_id:
            proust_memory = await memory.get_by_id(memory_id)
            if proust_memory is not None:
                get_impulse_manager().register_proust_event(proust_memory)
    completion_context = await _completion_log_context(name, memory, config, desire)
    logger.info(
        "Tool execution completed",
        extra={
            "tool_name": name,
            "tool_output": output_excerpt,
            "tool_output_chars": len(text),
            "tool_output_truncated": output_truncated,
            **log_context,
            **completion_context,
        },
    )
    return [TextContent(type="text", text=text)]


# Tools whose use eases desires, and the catalog entry each one counts as.
_IMPLICITLY_SATISFYING = {
    "wake_up": "wake_up",
    "attune": "attune",
    "introspect": "introspect",
    "consider_them": "consider_them",
    "remember": "remember",
    "recall": "recall",
    "consolidate": "consolidate",
    "curate_notions": "consolidate",
    "update_relationship": "update_relationship",
    "update_self": "update_self",
}


def _satisfy_implicitly(
    desire: DesireEngine, tool_name: str, category: str | None
) -> None:
    """Ease the desires a tool speaks to; the tool itself is already done."""
    try:
        desire.satisfy_implicit(tool_name, category=category)
    except DesireConfigurationError:
        logger.warning(
            "Skipped implicit desire satisfaction due to invalid desire catalog",
            extra={
                "tool_name": tool_name,
                "tool_args": {"category": category} if category is not None else {},
            },
            exc_info=True,
        )


async def _dispatch(
    name: str,
    args: dict[str, Any],
    config: EgoConfig,
    memory: MemoryStore,
    desire: DesireEngine,
    episodes: EpisodeStore,
    consolidation: ConsolidationEngine,
) -> str:
    """Route tool call to handler."""
    safe_args = _sanitize_tool_args_for_logging(name, args)
    logger.debug("Routing tool call", extra={"tool_name": name, "tool_args": safe_args})

    try:
        validate_tool_arguments(name, args)
    except ToolParameterFormatError as exc:
        logger.warning(
            "Rejected tool call with XML-formatted parameters",
            extra={
                "tool_name": name,
                "tool_args": safe_args,
                **_tool_log_context(),
            },
        )
        return str(exc)

    if name in {"wake_up", "attune", "introspect"}:
        desire.require_valid_catalog()

    handlers: dict[str, Callable[[], str | Awaitable[str]]] = {
        "wake_up": lambda: _handle_wake_up(config, memory, desire),
        "attune": lambda: _handle_attune(config, memory, args, desire),
        "introspect": lambda: _handle_introspect(config, memory, desire, args),
        "consider_them": lambda: _handle_consider_them(config, memory, args, desire),
        "remember": lambda: _handle_remember(
            config,
            memory,
            args,
            desire_engine=desire,
            embed_fn=getattr(memory, "_embedding_fn", None),
            signal_cache=current.signal_cache,
        ),
        "recall": lambda: _handle_recall(config, memory, args),
        "pause": _handle_pause,
        "consolidate": lambda: _handle_consolidate(memory, consolidation, config),
        "forget": lambda: _handle_forget(memory, args),
        "link_memories": lambda: _handle_link_memories(memory, args),
        "update_relationship": lambda: _handle_update_relationship(config, args),
        "update_self": lambda: _handle_update_self(config, args),
        "configure_desires": lambda: _handle_configure_desires(
            str(desire_catalog_settings_path(config.data_dir)), args
        ),
        "get_episode": lambda: _handle_get_episode(episodes, memory, args),
        "create_episode": lambda: _handle_create_episode(episodes, args),
        "curate_notions": lambda: _handle_curate_notions(
            args, get_notion_store(), config
        ),
    }
    handler = handlers.get(name)
    if handler is None:
        return f"Unknown tool: {name}"
    result = handler()
    text = result if isinstance(result, str) else await result

    satisfied_by = _IMPLICITLY_SATISFYING.get(name)
    if satisfied_by and not text.startswith(_REMEMBER_DUPLICATE_PREFIX):
        category = args.get("category") if name == "remember" else None
        _satisfy_implicitly(desire, satisfied_by, category)
    return text


def init_server(config: EgoConfig | None = None) -> None:
    """Initialize all dependencies. Called from main() or tests."""
    if config is None:
        config = EgoConfig.from_env()
    if current.memory is not None:
        current.memory.close()

    config.data_dir.mkdir(parents=True, exist_ok=True)
    run_migrations(config.data_dir)

    embedding_fn = EgoEmbeddingFunction(create_embedding_provider(config))
    memory = MemoryStore(config, embedding_fn)
    memory.connect()
    episodes_collection = memory.get_client().get_or_create_collection(
        name="ego_episodes",
        embedding_function=cast(Any, embedding_fn),
    )

    current.config = config
    current.memory = memory
    current.desire = DesireEngine.from_data_dir(config.data_dir)
    current.signal_cache = SignalEmbeddingCache(
        config.data_dir / "cache" / "signal_embeddings.json",
        model=f"{config.embedding_provider}:{config.embedding_model}",
    )
    current.episodes = EpisodeStore(memory, episodes_collection)
    current.consolidation = ConsolidationEngine()
    current.workspace_sync = WorkspaceMemorySync.from_optional_path(
        config.workspace_dir
    )
    current.notions = NotionStore(config.data_dir / "notions.json")
    current.impulse = ImpulseManager()


async def _on_list_tools(
    _ctx: ServerRequestContext[Any], _params: PaginatedRequestParams | None
) -> ListToolsResult:
    return ListToolsResult(tools=await list_tools())


async def _on_call_tool(
    _ctx: ServerRequestContext[Any], params: CallToolRequestParams
) -> CallToolResult:
    """Answer ``tools/call``, reporting failures as tool errors.

    The SDK neither checks arguments against the schema nor turns exceptions
    into tool errors. An exception left to it becomes a protocol error, which
    clients may not show to the model.
    """
    arguments = params.arguments or {}
    violation = find_schema_violation(params.name, arguments)
    if violation is not None:
        return _tool_error(f"Input validation error: {violation}")
    try:
        content = await call_tool(params.name, arguments)
    except Exception as exc:
        return _tool_error(str(exc))
    return CallToolResult(content=[*content])


def _tool_error(message: str) -> CallToolResult:
    return CallToolResult(
        content=[TextContent(type="text", text=message)], is_error=True
    )


server = Server(
    "ego-mcp",
    version=__version__,
    on_list_tools=_on_list_tools,
    on_call_tool=_on_call_tool,
)


async def main() -> None:
    """Start the ego-mcp server."""
    # stdout carries the JSON-RPC stream, so nothing else may be written to it.
    logger.info("Starting ego-mcp server")
    init_server()
    async with stdio_server() as (read_stream, write_stream):
        initialization_options = server.create_initialization_options()
        await server.run(read_stream, write_stream, initialization_options)
