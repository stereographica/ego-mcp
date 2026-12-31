"""Data files must survive corruption and interrupted writes."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from pathlib import Path

import pytest

from ego_mcp._json_files import atomic_write_text
from ego_mcp.desire import DesireEngine
from ego_mcp.notion import NotionStore
from ego_mcp.relationship import RelationshipStore
from ego_mcp.self_model import SelfModelStore
from ego_mcp.types import Notion


def _save_notion(path: Path) -> None:
    NotionStore(path).save(Notion(id="new", label="new"))


def _save_relationship(path: Path) -> None:
    RelationshipStore(path).update("Master", {"trust_level": 0.9})


def _save_self_model(path: Path) -> None:
    SelfModelStore(path).add_question("why?")


def _save_desire(path: Path) -> None:
    DesireEngine(path).save_state()


SAVERS = pytest.mark.parametrize(
    "save", [_save_notion, _save_relationship, _save_self_model, _save_desire]
)


@SAVERS
@pytest.mark.parametrize(
    "broken", [b'{"old": {"label": "prec', b"\xff\xfe\x00broken", b'["not an object"]']
)
def test_unreadable_file_is_kept_aside_with_a_warning(
    save: Callable[[Path], None],
    broken: bytes,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    path = tmp_path / "store.json"
    path.write_bytes(broken)

    save(path)

    backups = list(tmp_path.glob("store.json.corrupt-*"))
    assert [backup.read_bytes() for backup in backups] == [broken]
    assert json.loads(path.read_text(encoding="utf-8"))
    assert str(backups[0]) in caplog.text


@SAVERS
def test_interrupted_save_leaves_the_previous_file(
    save: Callable[[Path], None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "store.json"
    save(path)
    before = path.read_bytes()

    def interrupted(_fd: int) -> None:
        raise KeyboardInterrupt

    monkeypatch.setattr(os, "fsync", interrupted)
    with pytest.raises(KeyboardInterrupt):
        save(path)

    assert path.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir() if p.suffix == ".tmp"] == []


@SAVERS
def test_read_error_is_raised_instead_of_starting_empty(
    save: Callable[[Path], None], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "store.json"
    save(path)
    before = path.read_bytes()

    def unreadable(_self: Path) -> bytes:
        raise PermissionError("denied")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_bytes", unreadable)
        with pytest.raises(PermissionError):
            save(path)

    assert path.read_bytes() == before


def test_atomic_write_keeps_permissions_and_symlinks(tmp_path: Path) -> None:
    real = tmp_path / "real.json"
    real.write_text("old", encoding="utf-8")
    real.chmod(0o640)
    link = tmp_path / "link.json"
    link.symlink_to(real)

    atomic_write_text(link, "new")

    assert link.is_symlink()
    assert real.read_text(encoding="utf-8") == "new"
    assert real.stat().st_mode & 0o777 == 0o640
