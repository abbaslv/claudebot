import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import cast

import aiosqlite
import pytest
from aiogram.types import Message

import bot.handlers.session as session_module
from bot.locks import user_locks
from core import db
from core.config import Config


class FakeMessage:
    def __init__(self, telegram_id: int) -> None:
        self.from_user = type("U", (), {"id": telegram_id})()
        self.answered: list[str] = []

    async def answer(self, text: str) -> None:
        self.answered.append(text)


@pytest.fixture(autouse=True)
def _clear_locks() -> None:
    user_locks.clear()


@pytest.fixture
async def conn() -> AsyncIterator[aiosqlite.Connection]:
    async with aiosqlite.connect(":memory:") as conn:
        await db.init_db(conn)
        yield conn


def _config(tmp_path: Path, projects: dict[str, Path] | None = None) -> Config:
    return Config(
        bot_token="x",
        admin_ids=frozenset({1}),
        workdir_root=tmp_path,
        db_path=tmp_path / "db.sqlite3",
        projects=projects or {},
    )


async def test_new_clears_claude_session_id(conn: aiosqlite.Connection, tmp_path: Path) -> None:
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)
    await db.ensure_session(conn, 111, db.PERSONAL_PROJECT)
    await db.set_claude_session_id(conn, 111, db.PERSONAL_PROJECT, "sess-123")

    msg = FakeMessage(111)
    await session_module.handle_new(cast(Message, msg), conn, _config(tmp_path))

    session = await db.get_session(conn, 111, db.PERSONAL_PROJECT)
    assert session is not None and session.claude_session_id is None
    assert any("Started a new session" in t for t in msg.answered)


async def test_new_falls_back_when_project_removed(
    conn: aiosqlite.Connection, tmp_path: Path
) -> None:
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)
    await db.set_current_project(conn, 111, "gone")
    await db.ensure_session(conn, 111, db.PERSONAL_PROJECT)
    await db.set_claude_session_id(conn, 111, db.PERSONAL_PROJECT, "sess-personal")

    msg = FakeMessage(111)
    await session_module.handle_new(cast(Message, msg), conn, _config(tmp_path))

    user = await db.get_user(conn, 111)
    assert user is not None and user.current_project == db.PERSONAL_PROJECT
    session = await db.get_session(conn, 111, db.PERSONAL_PROJECT)
    assert session is not None and session.claude_session_id is None


async def test_new_waits_for_in_flight_turn_lock(
    conn: aiosqlite.Connection, tmp_path: Path
) -> None:
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)
    await db.ensure_session(conn, 111, db.PERSONAL_PROJECT)
    cfg = _config(tmp_path)

    async def active_turn() -> None:
        async with user_locks[111]:
            await asyncio.sleep(0.03)
            await db.set_claude_session_id(conn, 111, db.PERSONAL_PROJECT, "sess-inflight")

    turn_task = asyncio.create_task(active_turn())
    await asyncio.sleep(0.01)
    new_task = asyncio.create_task(
        session_module.handle_new(cast(Message, FakeMessage(111)), conn, cfg)
    )
    await asyncio.gather(turn_task, new_task)

    session = await db.get_session(conn, 111, db.PERSONAL_PROJECT)
    assert session is not None and session.claude_session_id is None
