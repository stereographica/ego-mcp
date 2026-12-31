"""Keep private memories out of the logs.

Text rendered from a private memory is registered at the point where it is
rendered. The server then replaces every registered fragment before a tool's
output is logged; the response to the client is never altered.
"""

from __future__ import annotations

import re
from contextvars import ContextVar

from ego_mcp.types import Memory

REDACTED_PRIVATE_MEMORY = "[REDACTED_PRIVATE_MEMORY]"

# None outside a tool call, so rendering helpers used elsewhere collect nothing.
_fragments: ContextVar[set[str] | None] = ContextVar(
    "private_log_fragments", default=None
)


def begin_private_tracking() -> None:
    """Start collecting private fragments for one tool call."""
    _fragments.set(set())


def mark_private_text(text: str) -> str:
    """Register ``text`` as private and return it unchanged."""
    fragments = _fragments.get()
    if fragments is not None and text.strip():
        fragments.add(text)
    return text


def mark_memory_text(memory: Memory, text: str) -> str:
    """Register text rendered from ``memory`` if that memory is private."""
    return mark_private_text(text) if memory.is_private else text


def mark_shortened(original: str, shortened: str) -> str:
    """Carry the private mark of ``original`` over to a shortened form."""
    if original in (_fragments.get() or ()):
        mark_private_text(shortened)
    return shortened


def redact_private_text(text: str) -> str:
    """Replace every registered fragment found in ``text``."""
    fragments = _fragments.get()
    if not fragments:
        return text
    # Longest first: a short fragment may be part of a longer one.
    ordered = sorted(fragments, key=len, reverse=True)
    pattern = "|".join(re.escape(fragment) for fragment in ordered)
    return re.sub(pattern, REDACTED_PRIVATE_MEMORY, text)
