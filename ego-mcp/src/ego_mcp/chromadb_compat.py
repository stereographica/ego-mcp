"""Load ChromaDB, which every memory is stored in."""

from __future__ import annotations

from types import ModuleType


def load_chromadb() -> ModuleType:
    """Load ChromaDB, or fail: without it nothing remembered would be kept."""
    try:
        import chromadb
    except Exception as exc:
        raise RuntimeError(
            f"ChromaDB could not be loaded ({type(exc).__name__}: {exc}). "
            "ego-mcp stores memories in it and cannot run without it. "
            "Reinstall the dependencies with `uv sync`."
        ) from exc
    return chromadb
