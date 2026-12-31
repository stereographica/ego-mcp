"""Timezone helpers driven by environment configuration."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from ego_mcp._env import env_text

_TIMEZONE_ENV = "EGO_MCP_TIMEZONE"
_DEFAULT_TIMEZONE = "UTC"


def timezone_name() -> str:
    """Return configured timezone ID."""
    return env_text(_TIMEZONE_ENV, _DEFAULT_TIMEZONE)


def checked_timezone_name() -> str:
    """Return the configured timezone ID, raising ValueError if it is invalid."""
    app_timezone()
    return timezone_name()


def app_timezone() -> tzinfo:
    """Return configured IANA timezone.

    Raises:
        ValueError: if the configured timezone ID is invalid.
    """
    name = timezone_name()
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError) as exc:
        raise ValueError(
            f"Invalid timezone '{name}' in {_TIMEZONE_ENV}. Use an IANA timezone ID (e.g. 'UTC', 'Asia/Tokyo')."
        ) from exc


def now() -> datetime:
    """Return current time in configured timezone."""
    return datetime.now(tz=app_timezone())


def parse_iso(value: object) -> datetime | None:
    """Parse an ISO 8601 string, reading a naive one in the app timezone.

    Returns ``None`` for anything that is not a readable timestamp.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=app_timezone())
    return parsed


def parse_local(value: object) -> datetime | None:
    """Like :func:`parse_iso`, converted to the app timezone for its date."""
    parsed = parse_iso(value)
    return localize(parsed) if parsed is not None else None


def parse_like(value: object, reference: datetime) -> datetime | None:
    """Parse an ISO 8601 string so that it can be compared with ``reference``.

    A naive timestamp takes the timezone of ``reference``, and an aware one
    loses its timezone when ``reference`` is naive.
    """
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    if parsed.tzinfo is None or reference.tzinfo is None:
        return parsed.replace(tzinfo=reference.tzinfo)
    return parsed


def sort_key(value: object) -> float:
    """Order timestamps by the moment they name; unreadable ones come first."""
    parsed = parse_iso(value)
    return parsed.timestamp() if parsed is not None else float("-inf")


_MONTH = re.compile(r"\d{4}-\d{2}")
_PRECISION_STEPS = {
    10: timedelta(days=1),
    13: timedelta(hours=1),
    16: timedelta(minutes=1),
    19: timedelta(seconds=1),
}


def period_bounds(value: str) -> tuple[datetime, datetime]:
    """Return the first moment of ``value`` and the first moment after it.

    ``value`` may stop at any precision: ``2026-02`` spans that month and
    ``2026-02-01`` that day.

    Raises:
        ValueError: if ``value`` is not an ISO 8601 date or time.
    """
    text = value.strip()
    is_month = _MONTH.fullmatch(text) is not None
    start = parse_iso(f"{text}-01" if is_month else text)
    if start is None:
        raise ValueError(f"'{value}' is not an ISO 8601 date (e.g. 2026-02-01).")
    if is_month:
        return start, (start + timedelta(days=32)).replace(day=1)
    step = _PRECISION_STEPS.get(len(text), timedelta(microseconds=1))
    return start, start + step


def localize(dt: datetime) -> datetime:
    """Ensure datetime is timezone-aware in configured timezone."""
    tz = app_timezone()
    if dt.tzinfo is None:
        return dt.replace(tzinfo=tz)
    return dt.astimezone(tz)
