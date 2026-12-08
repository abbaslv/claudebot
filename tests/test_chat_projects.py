"""_resolve_project: personal sandbox by default, named project when
selected and still configured, fallback (with a heads-up) if it isn't."""

from collections.abc import AsyncIterator
from pathlib import Path
from typing import cast

import aiosqlite
import pytest
from aiogram.types import Message

from bot.handlers.chat import _resolve_project
from core import db
from core.config import Config


class FakeMessage:
    def __init__(self) -> None:
        self.answered: list[str] = []

    async def answer(self, text: str) -> None:
        self.answered.append(text)


@pytest.fixture
async def conn() -> AsyncIterator[aiosqlite.Connection]:
    async with aiosqlite.connect(":memory:") as conn:
        await db.init_db(conn)
        yield conn


async def test_defaults_to_personal_sandbox(conn: aiosqlite.Connection, tmp_path: Path) -> None:
    config = Config(
        bot_token="x", admin_ids=frozenset({1}), workdir_root=tmp_path, db_path=tmp_path
    )
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)

    cwd, project = await _resolve_project(conn, 111, config, cast(Message, FakeMessage()))

    assert project == db.PERSONAL_PROJECT
    assert cwd == tmp_path / "111"
    assert cwd.is_dir()


async def test_uses_selected_named_project(conn: aiosqlite.Connection, tmp_path: Path) -> None:
    project_dir = tmp_path / "work"
    project_dir.mkdir()
    config = Config(
        bot_token="x",
        admin_ids=frozenset({1}),
        workdir_root=tmp_path,
        db_path=tmp_path,
        projects={"work": project_dir},
    )
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)
    await db.set_current_project(conn, 111, "work")

    cwd, project = await _resolve_project(conn, 111, config, cast(Message, FakeMessage()))

    assert project == "work"
    assert cwd == project_dir


async def test_falls_back_to_personal_if_project_removed_from_config(
    conn: aiosqlite.Connection, tmp_path: Path
) -> None:
    config = Config(
        bot_token="x", admin_ids=frozenset({1}), workdir_root=tmp_path, db_path=tmp_path
    )
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)
    await db.set_current_project(conn, 111, "work")  # "work" is not in config.projects

    message = FakeMessage()
    cwd, project = await _resolve_project(conn, 111, config, cast(Message, message))

    assert project == db.PERSONAL_PROJECT
    assert cwd == tmp_path / "111"
    assert any("no longer configured" in text for text in message.answered)

    user = await db.get_user(conn, 111)
    assert user is not None and user.current_project == db.PERSONAL_PROJECT

    # Second call should not warn again once fallback is persisted.
    message2 = FakeMessage()
    await _resolve_project(conn, 111, config, cast(Message, message2))
    assert message2.answered == []
