"""Tests for timezone_utils helpers."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from ego_mcp import timezone_utils


class TestAppTimezone:
    def test_invalid_timezone_raises_value_error(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EGO_MCP_TIMEZONE", "Not/A/Valid/Timezone")
        with pytest.raises(ValueError, match="Invalid timezone"):
            timezone_utils.app_timezone()


class TestLocalize:
    def test_naive_datetime_gets_configured_tz(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EGO_MCP_TIMEZONE", "UTC")
        naive = datetime(2026, 6, 15, 12, 0, 0)
        result = timezone_utils.localize(naive)
        assert result.tzinfo is not None
        assert result.hour == 12

    def test_aware_datetime_converted_to_configured_tz(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EGO_MCP_TIMEZONE", "Asia/Tokyo")
        utc_dt = datetime(2026, 6, 15, 3, 0, 0, tzinfo=timezone.utc)
        result = timezone_utils.localize(utc_dt)
        # UTC 03:00 -> JST 12:00
        assert result.hour == 12


class TestParsing:
    @pytest.mark.parametrize("value", ["", "  ", "not-a-date", None, 5])
    def test_unreadable_values_are_none(self, value: object) -> None:
        reference = datetime(2026, 1, 1, tzinfo=timezone.utc)
        assert timezone_utils.parse_iso(value) is None
        assert timezone_utils.parse_local(value) is None
        assert timezone_utils.parse_like(value, reference) is None

    def test_naive_values_are_read_in_the_app_timezone(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EGO_MCP_TIMEZONE", "Asia/Tokyo")
        parsed = timezone_utils.parse_iso(" 2026-01-02T03:00:00 ")
        assert parsed == datetime(2026, 1, 1, 18, tzinfo=timezone.utc)

    def test_parse_local_gives_the_local_date(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("EGO_MCP_TIMEZONE", "Asia/Tokyo")
        parsed = timezone_utils.parse_local("2026-01-01T18:00:00+00:00")
        assert parsed is not None
        assert parsed.isoformat() == "2026-01-02T03:00:00+09:00"

    def test_parse_like_matches_the_reference(self) -> None:
        tokyo = timezone(timedelta(hours=9))
        aware = datetime(2026, 1, 1, tzinfo=tokyo)
        naive = datetime(2026, 1, 1)
        assert timezone_utils.parse_like("2026-01-01T00:00:00", aware) == aware
        assert timezone_utils.parse_like("2026-01-01T00:00:00+09:00", naive) == naive
        assert timezone_utils.parse_like("2025-12-31T15:00:00+00:00", aware) == aware
