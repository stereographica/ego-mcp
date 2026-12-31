from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from ego_dashboard.downsample import (
    MAX_CHART_POINTS,
    bucket_floor,
    resolve_bucket,
    thin_to_latest,
)
from ego_dashboard.models import DashboardEvent
from ego_dashboard.store import TelemetryStore

START = datetime(2026, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    ("requested", "span", "expected"),
    [
        ("1m", timedelta(hours=1), timedelta(minutes=1)),
        ("5m", timedelta(hours=1), timedelta(minutes=5)),
        ("5m", timedelta(days=1), timedelta(minutes=5)),
        ("5m", timedelta(days=7), timedelta(minutes=15)),
        ("5m", timedelta(days=30), timedelta(hours=1)),
        ("5m", timedelta(days=90), timedelta(hours=6)),
        ("5m", timedelta(days=365), timedelta(days=1)),
        ("unknown", timedelta(minutes=5), timedelta(minutes=1)),
        ("5m", timedelta(days=-1), timedelta(minutes=5)),
    ],
)
def test_resolve_bucket_widens_with_the_range(
    requested: str, span: timedelta, expected: timedelta
) -> None:
    assert resolve_bucket(requested, START, START + span) == expected


def test_resolve_bucket_bounds_a_half_typed_year() -> None:
    start = datetime(2, 1, 1, tzinfo=UTC)

    assert (START - start) / resolve_bucket("1m", start, START) <= MAX_CHART_POINTS


def test_bucket_floor_is_aligned_to_the_epoch() -> None:
    value = datetime(2026, 1, 1, 7, 44, 59, tzinfo=UTC)

    assert bucket_floor(value, timedelta(minutes=15)) == datetime(2026, 1, 1, 7, 30, tzinfo=UTC)
    assert bucket_floor(value, timedelta(hours=6)) == datetime(2026, 1, 1, 6, tzinfo=UTC)


def test_thin_to_latest_keeps_the_last_point_of_each_series() -> None:
    points = [(START + timedelta(minutes=i), i % 2) for i in range(1440)]

    thinned = thin_to_latest(
        points, START, START + timedelta(days=1), ts=lambda p: p[0], series=lambda p: p[1]
    )

    assert len(thinned) == 2 * 288
    assert thinned[-2:] == points[-2:]
    assert thin_to_latest(points[:720], START, START, ts=lambda p: p[0]) == points[:720]


def test_in_memory_store_bounds_long_ranges_without_losing_events() -> None:
    store = TelemetryStore()
    end = START + timedelta(days=90)
    for index in range(999):
        store.ingest(
            DashboardEvent(
                ts=START + timedelta(hours=2 * index, minutes=index % 60),
                tool_name="remember",
                numeric_metrics={"intensity": 0.5},
                string_metrics={"emotion_primary": "sad" if index % 3 == 0 else "calm"},
            )
        )

    usage = store.tool_usage(START, end, "5m")
    timeline = store.string_timeline("emotion_primary", START, end)

    assert len(usage) == 361
    assert sum(int(str(row["remember"])) for row in usage) == 999
    assert len(store.metric_history("intensity", START, end, "5m")) <= 361
    assert len(timeline) <= 361
    assert {point["value"] for point in timeline} == {"calm"}
