"""Tests for optional steps that must not fail a response."""

from __future__ import annotations

import logging

import pytest

from ego_mcp._best_effort import best_effort


def test_failure_is_logged_with_its_cause_and_execution_continues(
    caplog: pytest.LogCaptureFixture,
) -> None:
    lines = ["before"]
    with caplog.at_level(logging.WARNING, logger="ego_mcp._best_effort"):
        with best_effort("the dream line"):
            raise ValueError("bad file")
    lines.append("after")

    assert lines == ["before", "after"]
    [record] = caplog.records
    assert record.getMessage() == "Skipped the dream line"
    assert record.exc_info is not None
    assert isinstance(record.exc_info[1], ValueError)


def test_success_logs_nothing(caplog: pytest.LogCaptureFixture) -> None:
    with best_effort("anything"):
        pass
    assert not caplog.records


def test_interrupts_are_not_swallowed() -> None:
    with pytest.raises(KeyboardInterrupt):
        with best_effort("anything"):
            raise KeyboardInterrupt
