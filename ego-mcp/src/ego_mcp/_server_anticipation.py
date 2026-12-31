"""The one anticipated event that wake_up and attune bring up."""

from __future__ import annotations

import logging
import random
from datetime import datetime
from inspect import isawaitable

from ego_mcp._server_emotion_formatting import _truncate_for_quote
from ego_mcp._server_runtime import update_tool_metadata
from ego_mcp.anticipation import (
    format_approaching_anticipation,
    format_arrived_anticipation,
    pick_anticipation,
    pick_arrived_anticipation,
)
from ego_mcp.memory import MemoryStore
from ego_mcp.types import Memory

logger = logging.getLogger(__name__)


async def _list_anticipations_safe(memory: MemoryStore) -> list[Memory]:
    method = getattr(memory, "list_anticipations", None)
    if not callable(method):
        return []
    try:
        result = method()
        if isawaitable(result):
            result = await result
    except Exception:
        logger.debug("Skipped anticipation scan", exc_info=True)
        return []
    return result if isinstance(result, list) else []


async def _mark_anticipation_surfaced_safe(
    memory: MemoryStore,
    memory_id: str,
) -> None:
    method = getattr(memory, "mark_anticipation_surfaced", None)
    if not callable(method):
        return
    try:
        result = method(memory_id)
        if isawaitable(result):
            await result
    except Exception:
        logger.debug("Skipped anticipation surfaced update", exc_info=True)


async def anticipation_surface_line(
    memory: MemoryStore,
    now: datetime,
) -> str:
    anticipations = await _list_anticipations_safe(memory)
    if not anticipations:
        return ""

    arrived = pick_arrived_anticipation(anticipations, now)
    if arrived is not None:
        await _mark_anticipation_surfaced_safe(memory, arrived.id)
        if not arrived.is_private:
            update_tool_metadata(anticipation_arrived=arrived.id)
        return format_arrived_anticipation(arrived, _truncate_for_quote)

    approaching = pick_anticipation(anticipations, now, random)
    if approaching is None:
        return ""
    if not approaching.is_private:
        update_tool_metadata(anticipation_presented=approaching.id)
    return format_approaching_anticipation(approaching, now, _truncate_for_quote)
