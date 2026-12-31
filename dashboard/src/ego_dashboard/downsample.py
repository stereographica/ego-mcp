"""Keep chart responses bounded, whatever time range is requested."""

from __future__ import annotations

from collections.abc import Callable, Hashable, Iterable
from datetime import UTC, datetime, timedelta

# Roughly one point per 2 px on a full-width chart.
MAX_CHART_POINTS = 720

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)
_DAY = timedelta(days=1)
_BUCKETS = {
    "1m": timedelta(minutes=1),
    "5m": timedelta(minutes=5),
    "15m": timedelta(minutes=15),
    "1h": timedelta(hours=1),
    "6h": timedelta(hours=6),
    "1d": _DAY,
}


def resolve_bucket(bucket: str, start: datetime, end: datetime) -> timedelta:
    """Return the requested width, widened until the range fits MAX_CHART_POINTS."""
    requested = _BUCKETS.get(bucket, _BUCKETS["1m"])
    span = end - start
    for width in _BUCKETS.values():
        if width >= requested and span <= width * MAX_CHART_POINTS:
            return width
    days = -(-span // (_DAY * MAX_CHART_POINTS))
    return _DAY * days


def bucket_floor(value: datetime, width: timedelta) -> datetime:
    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return EPOCH + (aware - EPOCH) // width * width


def thin_to_latest[T](
    points: Iterable[T],
    start: datetime,
    end: datetime,
    *,
    ts: Callable[[T], datetime],
    series: Callable[[T], Hashable] = lambda _point: None,
) -> list[T]:
    """Keep the latest point per bucket and series once there are too many points.

    ``points`` must be in time order. Short lists are returned unchanged.
    """
    items = list(points)
    if len(items) <= MAX_CHART_POINTS:
        return items
    width = resolve_bucket("1m", start, end)
    latest = {(bucket_floor(ts(item), width), series(item)): item for item in items}
    return sorted(latest.values(), key=ts)
