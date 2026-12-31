"""Regression tests for loading ChromaDB on Python 3.14."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

import ego_mcp._server_runtime as runtime_mod
import ego_mcp.server as server_mod
from ego_mcp.chromadb_compat import load_chromadb
from ego_mcp.config import EgoConfig


def test_load_chromadb_prefers_real_module() -> None:
    """The installed chromadb imports without any patching."""
    chromadb = load_chromadb()
    assert chromadb.__name__ == "chromadb"


def test_init_server_uses_real_chromadb_client(tmp_path: Path) -> None:
    """Server initialization should construct a real chromadb client."""
    config = EgoConfig(
        embedding_provider="gemini",
        embedding_model="gemini-embedding-001",
        api_key="test-key",
        data_dir=tmp_path / "ego-data",
        companion_name="Master",
        workspace_dir=None,
        timezone="UTC",
    )

    server_mod.init_server(config)
    assert runtime_mod.current.memory is not None
    client = runtime_mod.current.memory.get_client()
    assert client.__class__.__module__.startswith("chromadb.")


def test_load_chromadb_fails_instead_of_storing_in_memory(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stand-in store would lose every memory when the process ends."""
    monkeypatch.setitem(sys.modules, "chromadb", None)
    with pytest.raises(RuntimeError, match="ChromaDB could not be loaded"):
        load_chromadb()
