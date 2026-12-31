"""End-to-end smoke tests via MCP SDK client over stdio."""

from __future__ import annotations

import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import AsyncIterator

import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.types import InitializeResult, TextContent

EXPECTED_TOOL_NAMES = {
    "wake_up",
    "attune",
    "introspect",
    "consider_them",
    "remember",
    "recall",
    "pause",
    "configure_desires",
    "consolidate",
    "forget",
    "link_memories",
    "update_relationship",
    "update_self",
    "get_episode",
    "create_episode",
    "curate_notions",
}


@asynccontextmanager
async def _open_session(
    tmp_path: Path,
) -> AsyncIterator[tuple[ClientSession, InitializeResult]]:
    """Start ego-mcp as a subprocess and return initialized SDK session."""
    repo_root = Path(__file__).resolve().parents[1]
    env = {
        **os.environ,
        "GEMINI_API_KEY": "test-key",
        "EGO_MCP_DATA_DIR": str(tmp_path / "ego-data"),
        "UV_CACHE_DIR": os.environ.get("UV_CACHE_DIR", "/tmp/uv-cache"),
    }
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "ego_mcp"],
        cwd=str(repo_root),
        env=env,
    )

    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            init = await session.initialize()
            yield session, init


def _extract_texts(result: object) -> list[str]:
    contents = getattr(result, "content", [])
    return [item.text for item in contents if isinstance(item, TextContent)]


@pytest.mark.anyio
async def test_sdk_initialize_exposes_server_info(tmp_path: Path) -> None:
    async with _open_session(tmp_path) as (_session, init):
        assert init.server_info.name == "ego-mcp"


@pytest.mark.anyio
async def test_sdk_list_tools_matches_contract(tmp_path: Path) -> None:
    async with _open_session(tmp_path) as (session, _init):
        tools = await session.list_tools()
        assert {tool.name for tool in tools.tools} == EXPECTED_TOOL_NAMES


@pytest.mark.anyio
async def test_sdk_call_tool_returns_scaffolded_text(tmp_path: Path) -> None:
    async with _open_session(tmp_path) as (session, _init):
        result = await session.call_tool("pause", {})
        texts = _extract_texts(result)
        assert len(texts) == 1
        assert "Self-check triggered." in texts[0]
        assert "---" in texts[0]


@pytest.mark.anyio
async def test_sdk_wake_up_smoke(tmp_path: Path) -> None:
    async with _open_session(tmp_path) as (session, _init):
        result = await session.call_tool("wake_up", {})
        texts = _extract_texts(result)
        assert len(texts) == 1
        assert "No introspection yet." in texts[0]
        assert "Desire currents:" in texts[0]


@pytest.mark.anyio
async def test_sdk_returns_tool_error_for_invalid_desire_catalog(
    tmp_path: Path,
) -> None:
    data_dir = tmp_path / "ego-data"
    settings_path = data_dir / "settings" / "desires.json"
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(
        json.dumps(
            {"version": 1, "fixed_desires": {}, "implicit_rules": [], "emergent": {}}
        ),
        encoding="utf-8",
    )

    async with _open_session(tmp_path) as (session, _init):
        result = await session.call_tool("wake_up", {})
        assert result.is_error is True
        assert "Invalid desire catalog" in _extract_texts(result)[0]


@pytest.mark.anyio
async def test_sdk_rejects_remember_without_emotion(tmp_path: Path) -> None:
    # The server validates arguments against `input_schema` before dispatch,
    # so `emotion` being in `required` is what the client actually sees.
    async with _open_session(tmp_path) as (session, _init):
        result = await session.call_tool("remember", {"content": "an unnamed feeling"})

        assert result.is_error is True
        assert "emotion" in _extract_texts(result)[0]


@pytest.mark.anyio
async def test_sdk_rejects_argument_of_the_wrong_type(tmp_path: Path) -> None:
    # The low-level SDK server does not check arguments, so ego-mcp has to.
    async with _open_session(tmp_path) as (session, _init):
        result = await session.call_tool(
            "recall", {"context": "x", "n_results": "many"}
        )

        assert result.is_error is True
        text = _extract_texts(result)[0]
        assert text.startswith("Input validation error:")
        assert "'many'" in text
