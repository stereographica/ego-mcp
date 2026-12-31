"""Shared test fixtures for ego-mcp."""

from __future__ import annotations

from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def _isolated_log_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory
) -> None:
    """Keep test logs out of the repository's own log directory."""
    monkeypatch.setenv("EGO_MCP_LOG_DIR", str(tmp_path_factory.mktemp("logs")))


@pytest.fixture(autouse=True)
def _cleanup_chromadb_systems() -> Iterator[None]:
    """Ensure ChromaDB systems are stopped between tests to avoid FD leaks."""
    yield
    try:
        from chromadb.api.shared_system_client import SharedSystemClient
    except Exception:
        return

    systems = list(SharedSystemClient._identifier_to_system.values())
    for system in systems:
        try:
            system.stop()
        except Exception:
            pass
    SharedSystemClient.clear_system_cache()
