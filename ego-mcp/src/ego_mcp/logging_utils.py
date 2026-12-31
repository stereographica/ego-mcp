"""Logging utilities for ego-mcp runtime."""

from __future__ import annotations

import json
import logging
import os
import re
import sys
import threading
from datetime import UTC, datetime
from logging.handlers import BaseRotatingHandler
from pathlib import Path
from typing import Any

from ego_mcp import timezone_utils

TRACE_LEVEL_NUM = 5
logging.addLevelName(TRACE_LEVEL_NUM, "TRACE")

DEFAULT_LOG_BACKUP_COUNT = 30
_LOG_FILE_RE = re.compile(r"ego-mcp-\d{4}-\d{2}-\d{2}\.log")
_PACKAGE_DIR = Path(__file__).resolve().parent


class JsonLineFormatter(logging.Formatter):
    """Format log records as JSON Lines."""

    _reserved = {
        "name",
        "msg",
        "args",
        "levelname",
        "levelno",
        "pathname",
        "filename",
        "module",
        "exc_info",
        "exc_text",
        "stack_info",
        "lineno",
        "funcName",
        "created",
        "msecs",
        "relativeCreated",
        "thread",
        "threadName",
        "processName",
        "process",
        "message",
        "asctime",
    }

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": (
                datetime.fromtimestamp(record.created, tz=UTC)
                .isoformat()
                .replace("+00:00", "Z")
            ),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }

        for key, value in record.__dict__.items():
            if key in self._reserved or key.startswith("_"):
                continue
            payload[key] = value

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        if record.stack_info:
            payload["stack"] = record.stack_info

        return json.dumps(payload, ensure_ascii=False, default=str)


def _parse_log_level(value: str | None) -> int:
    if not value:
        return logging.INFO

    normalized = value.strip().upper()
    if normalized == "TRACE":
        return TRACE_LEVEL_NUM

    level = logging.getLevelName(normalized)
    if isinstance(level, int):
        return level
    return logging.INFO


def _default_log_dir(package_dir: Path = _PACKAGE_DIR) -> Path:
    """Return ``<repo>/logs`` for a source checkout, else ``~/.ego-mcp/logs``.

    An installed wheel has no repository around it, so it logs next to the
    default data directory instead of somewhere inside ``site-packages``.
    """
    project_dir = package_dir.parent.parent
    if package_dir.parent.name == "src" and (project_dir / "pyproject.toml").is_file():
        return project_dir.parent / "logs"
    return Path.home() / ".ego-mcp" / "logs"


def _parse_backup_count(value: str | None) -> int:
    """Parse the number of past log files to keep (0 keeps everything)."""
    try:
        count = int(value) if value else DEFAULT_LOG_BACKUP_COUNT
    except ValueError:
        return DEFAULT_LOG_BACKUP_COUNT
    return count if count >= 0 else DEFAULT_LOG_BACKUP_COUNT


def get_log_path() -> Path:
    explicit_dir = os.getenv("EGO_MCP_LOG_DIR")
    log_dir = Path(explicit_dir).expanduser() if explicit_dir else _default_log_dir()
    date_stamp = timezone_utils.now().strftime("%Y-%m-%d")
    return log_dir / f"ego-mcp-{date_stamp}.log"


class DailyLogFileHandler(BaseRotatingHandler):
    """Switch to a new dated file when the day changes and prune old ones.

    ``TimedRotatingFileHandler`` renames the live file, which is unsafe when
    several processes (servers, the derived batch) share a log. Each day having
    its own name avoids the rename and keeps ``ego-mcp-*.log`` globs working.
    """

    def __init__(self, path: Path, backup_count: int) -> None:
        super().__init__(path, mode="a", encoding="utf-8")
        self.backup_count = backup_count
        self._prune()

    def shouldRollover(self, record: logging.LogRecord) -> bool:
        return os.path.abspath(get_log_path()) != self.baseFilename

    def doRollover(self) -> None:
        if self.stream:
            self.stream.close()
            self.stream = None  # type: ignore[assignment]
        path = get_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        self.baseFilename = os.path.abspath(path)
        self.stream = self._open()
        self._prune()

    def _prune(self) -> None:
        if self.backup_count == 0:
            return
        current = Path(self.baseFilename)
        try:
            backups = sorted(
                path
                for path in current.parent.iterdir()
                if path != current and _LOG_FILE_RE.fullmatch(path.name)
            )
            for path in backups[: -self.backup_count]:
                path.unlink(missing_ok=True)
        except OSError:
            # Failing to clean up must never stop the server from logging.
            return


def configure_logging() -> Path:
    """Configure root logger to output JSONL logs to a configurable directory."""
    log_level = _parse_log_level(os.getenv("LOG_LEVEL", "INFO"))
    log_path = get_log_path()
    log_path.parent.mkdir(parents=True, exist_ok=True)

    root = logging.getLogger()
    root.setLevel(log_level)

    for handler in list(root.handlers):
        root.removeHandler(handler)

    file_handler = DailyLogFileHandler(
        log_path, _parse_backup_count(os.getenv("EGO_MCP_LOG_BACKUP_COUNT"))
    )
    file_handler.setLevel(log_level)
    file_handler.setFormatter(JsonLineFormatter())
    root.addHandler(file_handler)

    logging.captureWarnings(True)
    return log_path


def install_global_exception_hooks() -> None:
    """Capture uncaught exceptions into logs."""

    def _sys_hook(exc_type: type[BaseException], exc: BaseException, tb: Any) -> None:
        logging.getLogger("ego_mcp.unhandled").error(
            "Unhandled exception",
            exc_info=(exc_type, exc, tb),
        )
        sys.__excepthook__(exc_type, exc, tb)

    def _thread_hook(args: threading.ExceptHookArgs) -> None:
        if args.exc_value is not None:
            exc_info: (
                tuple[type[BaseException], BaseException, Any]
                | tuple[None, None, None]
            ) = (args.exc_type, args.exc_value, args.exc_traceback)
        else:
            exc_info = (None, None, None)

        logging.getLogger("ego_mcp.unhandled").error(
            "Unhandled thread exception",
            exc_info=exc_info,
        )
        threading.__excepthook__(args)

    sys.excepthook = _sys_hook
    threading.excepthook = _thread_hook
