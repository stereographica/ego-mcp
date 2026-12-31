"""Crash-safe reads and writes for the JSON files that hold user data."""

from __future__ import annotations

import json
import logging
import os
import stat
import uuid
from pathlib import Path
from typing import Any

from ego_mcp import timezone_utils

logger = logging.getLogger(__name__)


def atomic_write_text(path: Path, text: str) -> None:
    """Replace ``path`` with ``text`` so readers never see a partial file.

    The text is flushed to a sibling temp file first, then renamed over the
    target. Symlinks are followed and an existing file keeps its permissions,
    as they would with a plain in-place write.
    """
    target = path.resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    # Unique per write: several server processes can share one data directory.
    tmp_path = target.parent / f".{target.name}.{os.getpid()}-{uuid.uuid4().hex}.tmp"
    try:
        with open(tmp_path, "x", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            os.chmod(tmp_path, stat.S_IMODE(target.stat().st_mode))
        except FileNotFoundError:
            pass
        os.replace(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise


def atomic_write_json(path: Path, payload: Any) -> None:
    """Serialize ``payload`` and write it with :func:`atomic_write_text`."""
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=2))


def load_json_object(path: Path) -> dict[str, Any] | None:
    """Load a JSON object, or return ``None`` when there is nothing to load.

    A file that is not a valid JSON object is moved aside before ``None`` is
    returned, so the caller's next save cannot overwrite what was in it. An
    ``OSError`` propagates for the same reason: the data may be intact, and
    carrying on with an empty store would replace it.
    """
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return None
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except ValueError as exc:  # covers JSONDecodeError and UnicodeDecodeError
        _quarantine(path, type(exc).__name__)
        return None
    if not isinstance(parsed, dict):
        _quarantine(path, f"expected an object, got {type(parsed).__name__}")
        return None
    return parsed


def _quarantine(path: Path, reason: str) -> None:
    target = path.resolve()
    stamp = timezone_utils.now().strftime("%Y%m%dT%H%M%S")
    backup = target.with_name(f"{target.name}.corrupt-{stamp}-{uuid.uuid4().hex[:6]}")
    os.replace(target, backup)
    logger.warning(
        "Unreadable data file %s (%s) was moved to %s; starting empty",
        path,
        reason,
        backup,
    )
