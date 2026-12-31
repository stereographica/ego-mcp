"""Workspace Markdown synchronization for OpenClaw memory files."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from ego_mcp import timezone_utils
from ego_mcp.types import Category, Memory


@dataclass(frozen=True)
class SyncResult:
    """Summary of workspace sync updates."""

    daily_updated: bool
    latest_monologue_updated: bool


class WorkspaceMemorySync:
    """Sync introspection and memory entries to OpenClaw workspace files."""

    def __init__(self, workspace_dir: Path) -> None:
        self._workspace_dir = workspace_dir
        self._memory_dir = workspace_dir / "memory"
        self._latest_monologue = self._memory_dir / "inner-monologue-latest.md"

    @property
    def workspace_dir(self) -> Path:
        return self._workspace_dir

    @staticmethod
    def from_optional_path(workspace_dir: Path | None) -> WorkspaceMemorySync | None:
        """Build sync helper only when a workspace directory is provided."""
        if workspace_dir is None:
            return None
        return WorkspaceMemorySync(workspace_dir)

    def read_latest_monologue(self) -> tuple[str | None, str | None]:
        """Read latest monologue text and optional updated timestamp."""
        if not self._latest_monologue.exists():
            return None, None

        text = self._latest_monologue.read_text(encoding="utf-8").strip()
        if not text:
            return None, None

        updated: str | None = None
        content = text
        lines = text.splitlines()
        if len(lines) >= 4 and lines[0].startswith("# "):
            if lines[2].startswith("Updated: "):
                updated = lines[2][len("Updated: ") :].strip()
            content = "\n".join(lines[4:]).strip()
            if not content:
                content = text
        return content, updated

    def sync_memory(self, memory: Memory) -> SyncResult:
        """Append memory to daily log and update related workspace artifacts."""
        self._memory_dir.mkdir(parents=True, exist_ok=True)

        daily_updated = self._append_daily_log(memory)
        latest_updated = False
        if memory.category == Category.INTROSPECTION:
            self.write_latest_monologue(memory.content, memory.timestamp)
            latest_updated = True

        return SyncResult(
            daily_updated=daily_updated,
            latest_monologue_updated=latest_updated,
        )

    def remove_memory(self, memory_id: str, content: str) -> bool:
        """Remove everything synced for a memory from the workspace files."""
        marker = f"[id:{memory_id}]"
        modified = False

        for daily_file in self._memory_dir.glob("????-??-??.md"):
            if self._remove_lines_with_marker(daily_file, marker):
                modified = True

        latest, _updated = self.read_latest_monologue()
        if latest is not None and latest == content.strip():
            self._latest_monologue.unlink()
            modified = True

        return modified

    def write_latest_monologue(self, content: str, timestamp: str) -> None:
        """Write the latest introspection text for session resume."""
        self._memory_dir.mkdir(parents=True, exist_ok=True)
        normalized = content.strip()
        if not normalized:
            return

        payload = f"# Latest Inner Monologue\n\nUpdated: {timestamp}\n\n{normalized}\n"
        self._latest_monologue.write_text(payload, encoding="utf-8")

    def _append_daily_log(self, memory: Memory) -> bool:
        date_str, time_str = _timestamp_parts(memory.timestamp)
        daily_file = self._memory_dir / f"{date_str}.md"

        if daily_file.exists():
            current = daily_file.read_text(encoding="utf-8")
        else:
            current = f"# Memory Log {date_str}\n\n"

        marker = f"[id:{memory.id}]"
        if marker in current:
            return False

        content = memory.content.replace("\n", " ").strip()
        entry = (
            f"- {time_str} [{memory.category.value}] {content} "
            f"(emotion: {memory.emotional_trace.primary.value}, "
            f"intensity: {memory.emotional_trace.intensity:.2f}) {marker}\n"
        )
        daily_file.write_text(current + entry, encoding="utf-8")
        return True

    def _remove_lines_with_marker(self, path: Path, marker: str) -> bool:
        """Remove lines containing a marker from a file."""
        if not path.exists():
            return False

        content = path.read_text(encoding="utf-8")
        if marker not in content:
            return False

        lines = content.splitlines(keepends=True)
        cleaned_lines = [line for line in lines if marker not in line]
        path.write_text("".join(cleaned_lines), encoding="utf-8")
        return True


def _timestamp_parts(timestamp: str) -> tuple[str, str]:
    """Extract date/time strings in UTC-ish format for Markdown logs."""
    try:
        parsed = datetime.fromisoformat(timestamp)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone_utils.app_timezone())
    except ValueError:
        parsed = timezone_utils.now()
    return parsed.strftime("%Y-%m-%d"), parsed.strftime("%H:%M")
