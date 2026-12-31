"""Tests for _server_runtime module."""

from __future__ import annotations

import pytest

from ego_mcp._server_runtime import (
    get_episodes,
    get_tool_metadata,
    reset_tool_metadata,
    update_tool_metadata,
)


class TestToolMetadata:
    def test_reset_and_update(self) -> None:
        reset_tool_metadata()
        update_tool_metadata(desire_levels={"curiosity": 0.5})
        result = get_tool_metadata()
        assert result["desire_levels"] == {"curiosity": 0.5}

    def test_none_values_skipped(self) -> None:
        reset_tool_metadata()
        update_tool_metadata(a=1, b=None)
        result = get_tool_metadata()
        assert "a" in result
        assert "b" not in result


class TestGetEpisodes:
    def test_raises_when_not_configured(self) -> None:
        with pytest.raises(RuntimeError, match="episodes is not configured"):
            get_episodes()


async def test_main_keeps_stdout_for_the_protocol(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    import ego_mcp.server as server_mod

    def stop() -> None:
        raise RuntimeError("stop before serving")

    monkeypatch.setattr(server_mod, "init_server", stop)
    with pytest.raises(RuntimeError, match="stop before serving"):
        await server_mod.main()

    assert capsys.readouterr().out == ""
