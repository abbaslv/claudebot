from collections.abc import AsyncIterator
from pathlib import Path
from typing import cast

import aiosqlite
import pytest
from aiogram.types import Message

import bot.handlers.projects as projects_module
from core import db
from core.config import Config


class FakeMessage:
    def __init__(self, telegram_id: int) -> None:
        self.from_user = type("U", (), {"id": telegram_id})()
        self.answered: list[str] = []

    async def answer(self, text: str) -> None:
        self.answered.append(text)


class FakeCommand:
    def __init__(self, args: str | None) -> None:
        self.args = args


@pytest.fixture
async def conn() -> AsyncIterator[aiosqlite.Connection]:
    async with aiosqlite.connect(":memory:") as conn:
        await db.init_db(conn)
        yield conn


async def test_use_valid_named_project(conn: aiosqlite.Connection, tmp_path: Path) -> None:
    config = Config(
        bot_token="x",
        admin_ids=frozenset({1}),
        workdir_root=tmp_path,
        db_path=tmp_path,
        projects={"work": tmp_path},
    )
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)

    await projects_module.handle_use(FakeMessage(111), FakeCommand("work"), conn, config)

    user = await db.get_user(conn, 111)
    assert user is not None
    assert user.current_project == "work"


async def test_use_personal_is_always_valid(conn: aiosqlite.Connection, tmp_path: Path) -> None:
    config = Config(
        bot_token="x", admin_ids=frozenset({1}), workdir_root=tmp_path, db_path=tmp_path
    )
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)

    await projects_module.handle_use(FakeMessage(111), FakeCommand("personal"), conn, config)

    user = await db.get_user(conn, 111)
    assert user is not None
    assert user.current_project == "personal"


async def test_use_unknown_project_rejected(conn: aiosqlite.Connection, tmp_path: Path) -> None:
    config = Config(
        bot_token="x", admin_ids=frozenset({1}), workdir_root=tmp_path, db_path=tmp_path
    )
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)

    message = FakeMessage(111)
    await projects_module.handle_use(message, FakeCommand("nonexistent"), conn, config)

    user = await db.get_user(conn, 111)
    assert user is not None
    assert user.current_project is None
    assert any("Usage:" in text for text in message.answered)


async def test_projects_lists_personal_and_named_sorted(
    conn: aiosqlite.Connection, tmp_path: Path
) -> None:
    config = Config(
        bot_token="x",
        admin_ids=frozenset({1}),
        workdir_root=tmp_path,
        db_path=tmp_path,
        projects={"zeta": tmp_path, "alpha": tmp_path},
    )
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)
    await db.set_current_project(conn, 111, "alpha")

    msg = FakeMessage(111)
    await projects_module.handle_projects(cast(Message, msg), conn, config)

    assert len(msg.answered) == 1
    text = msg.answered[0]
    assert "* alpha" in text
    assert "  personal" in text
    assert "  zeta" in text
    assert text.index("personal") < text.index("alpha") < text.index("zeta")
    assert "Switch with /use <name>." in text
