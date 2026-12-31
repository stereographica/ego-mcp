"""Reading environment variables; a blank value counts as unset."""

from __future__ import annotations

import os
from pathlib import Path


def env_text(name: str, default: str = "") -> str:
    """Return a variable without surrounding blanks, or ``default`` if empty."""
    return os.environ.get(name, "").strip() or default


def env_path(name: str) -> Path | None:
    """Return a variable as a path, with ``~`` expanded."""
    raw = env_text(name)
    return Path(raw).expanduser() if raw else None


def env_data_dir() -> Path:
    """Return the data directory."""
    return env_path("EGO_MCP_DATA_DIR") or Path.home() / ".ego-mcp" / "data"
