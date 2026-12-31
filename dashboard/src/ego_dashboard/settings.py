from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

# ego-mcp writes to <repo>/logs unless EGO_MCP_LOG_DIR is set.
DEFAULT_LOG_DIR = Path(__file__).resolve().parents[3] / "logs"


@dataclass(frozen=True)
class DashboardSettings:
    database_url: str | None = None
    redis_url: str | None = None
    cors_allowed_origins: tuple[str, ...] = (
        "http://localhost:4173",
        "http://127.0.0.1:4173",
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    )
    # File path or glob pattern. Default matches ego-mcp's dated JSONL logs.
    log_path: str = str(DEFAULT_LOG_DIR / "ego-mcp-*.log")
    ingest_poll_seconds: float = 1.0
    ego_mcp_data_dir: str | None = None

    @property
    def use_external_store(self) -> bool:
        return bool(self.database_url and self.redis_url)


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    if value <= 0:
        return default
    return value


def _default_log_path() -> str:
    explicit_dir = os.getenv("EGO_MCP_LOG_DIR")
    if explicit_dir:
        return os.path.join(explicit_dir, "ego-mcp-*.log")
    return str(DEFAULT_LOG_DIR / "ego-mcp-*.log")


def _env_origins(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.getenv(name)
    if raw is None:
        return default
    origins = tuple(item.strip() for item in raw.split(",") if item.strip())
    return origins


def load_settings() -> DashboardSettings:
    return DashboardSettings(
        database_url=os.getenv("DASHBOARD_DATABASE_URL"),
        redis_url=os.getenv("DASHBOARD_REDIS_URL"),
        cors_allowed_origins=_env_origins(
            "DASHBOARD_CORS_ALLOWED_ORIGINS",
            DashboardSettings().cors_allowed_origins,
        ),
        log_path=os.getenv("DASHBOARD_LOG_PATH", _default_log_path()),
        ingest_poll_seconds=_env_float("DASHBOARD_INGEST_POLL_SECONDS", 1.0),
        ego_mcp_data_dir=os.getenv("DASHBOARD_EGO_MCP_DATA_DIR") or os.getenv("EGO_MCP_DATA_DIR"),
    )
