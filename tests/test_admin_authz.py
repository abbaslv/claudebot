"""Regression test: non-admins invoking /revoke, /deny, /users, /allow get
an explicit reply instead of silent failure."""

from collections.abc import AsyncIterator
from pathlib import Path

import aiosqlite
import pytest

import bot.handlers.admin as admin_module
from core import db
from core.config import Config

_CONFIG = Config(
    bot_token="123:fake",
    admin_ids=frozenset({999}),  # caller (111) below is deliberately not in this set
    workdir_root=Path("/tmp/workdir"),
    db_path=Path("/tmp/db.sqlite3"),
)


class FakeUser:
    def __init__(self, telegram_id: int) -> None:
        self.id = telegram_id


class FakeMessage:
    def __init__(self, telegram_id: int) -> None:
        self.from_user = FakeUser(telegram_id)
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


@pytest.mark.parametrize(
    "handler_name",
    ["handle_revoke", "handle_deny", "handle_allow"],
)
async def test_non_admin_gets_a_reply_not_silence(
    conn: aiosqlite.Connection, handler_name: str
) -> None:
    handler = getattr(admin_module, handler_name)
    message = FakeMessage(111)

    await handler(message, FakeCommand("222"), conn=conn, config=_CONFIG, bot=object())

    assert message.answered == ["Admins only."]


async def test_non_admin_users_command_gets_a_reply(conn: aiosqlite.Connection) -> None:
    message = FakeMessage(111)

    await admin_module.handle_list_users(message, FakeCommand(None), conn=conn, config=_CONFIG)

    assert message.answered == ["Admins only."]
