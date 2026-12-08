from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest
from aiogram import Bot
from aiogram.types import CallbackQuery, Message

import bot.handlers.admin as admin_module
from bot.handlers.admin import _parse_target_id
from bot.keyboards import AdminDecisionCallback
from core import db
from core.config import Config

_ADMIN_CONFIG = Config(
    bot_token="123:fake",
    admin_ids=frozenset({999}),
    workdir_root=Path("/tmp/workdir"),
    db_path=Path("/tmp/db.sqlite3"),
)


class FakeUser:
    def __init__(self, telegram_id: int, username: str | None = "admin") -> None:
        self.id = telegram_id
        self.username = username


class FakeMessage:
    def __init__(self, telegram_id: int) -> None:
        self.from_user = FakeUser(telegram_id)
        self.answered: list[str] = []

    async def answer(self, text: str) -> None:
        self.answered.append(text)


class FakeCommand:
    def __init__(self, args: str | None) -> None:
        self.args = args


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[tuple[int, str]] = []

    async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> None:
        self.sent.append((chat_id, text))


@pytest.fixture
async def conn() -> AsyncIterator[aiosqlite.Connection]:
    async with aiosqlite.connect(":memory:") as conn:
        await db.init_db(conn)
        yield conn


def test_parses_plain_integer() -> None:
    assert _parse_target_id("123") == 123


def test_parses_with_surrounding_whitespace() -> None:
    assert _parse_target_id("  123  ") == 123


def test_none_args_returns_none() -> None:
    assert _parse_target_id(None) is None


def test_empty_args_returns_none() -> None:
    assert _parse_target_id("") is None


def test_non_numeric_args_returns_none() -> None:
    assert _parse_target_id("abc") is None


@pytest.mark.parametrize("raw", ["-5", "0", "--5", "²", "+5-1"])
def test_non_positive_or_malformed_ids_return_none(raw: str) -> None:
    assert _parse_target_id(raw) is None


async def test_allow_revoke_deny_missing_user_reports_error_without_dm(
    conn: aiosqlite.Connection,
) -> None:
    for handler in (
        admin_module.handle_allow,
        admin_module.handle_revoke,
        admin_module.handle_deny,
    ):
        msg = FakeMessage(999)
        bot = FakeBot()
        await handler(
            cast(Message, msg),
            FakeCommand("404"),
            conn,
            _ADMIN_CONFIG,
            cast(Bot, bot),
        )
        assert msg.answered == ["No user found with id 404."]
        assert bot.sent == []


async def test_allow_revoke_deny_happy_path(conn: aiosqlite.Connection) -> None:
    await db.upsert_pending_user(conn, 111, "alice", is_admin=False)
    bot = FakeBot()

    msg1 = FakeMessage(999)
    await admin_module.handle_allow(
        cast(Message, msg1), FakeCommand("111"), conn, _ADMIN_CONFIG, cast(Bot, bot)
    )
    user = await db.get_user(conn, 111)
    assert user is not None and user.status == "allowed"
    assert msg1.answered == ["Allowed access for 111."]
    assert bot.sent[-1][0] == 111

    msg2 = FakeMessage(999)
    await admin_module.handle_revoke(
        cast(Message, msg2), FakeCommand("111"), conn, _ADMIN_CONFIG, cast(Bot, bot)
    )
    user = await db.get_user(conn, 111)
    assert user is not None and user.status == "denied"
    assert msg2.answered == ["Revoked access for 111."]


async def test_handle_admin_decision_rejects_non_admin_and_allows_admin(
    conn: aiosqlite.Connection,
) -> None:
    await db.upsert_pending_user(conn, 111, "alice", is_admin=False)
    bot = FakeBot()

    bad_query = MagicMock(spec=CallbackQuery)
    bad_query.from_user = FakeUser(111, "alice")
    bad_query.answer = AsyncMock()
    await admin_module.handle_admin_decision(
        bad_query,
        AdminDecisionCallback(action="allow", telegram_id=111),
        conn,
        _ADMIN_CONFIG,
        cast(Bot, bot),
    )
    bad_query.answer.assert_awaited_once_with("Admins only.", show_alert=True)
    user = await db.get_user(conn, 111)
    assert user is not None and user.status == "pending"

    cb_msg = MagicMock(spec=Message)
    cb_msg.text = "Access request from @alice (id 111)."
    cb_msg.edit_text = AsyncMock()
    good_query = MagicMock(spec=CallbackQuery)
    good_query.from_user = FakeUser(999, "root")
    good_query.message = cb_msg
    good_query.answer = AsyncMock()
    await admin_module.handle_admin_decision(
        good_query,
        AdminDecisionCallback(action="allow", telegram_id=111),
        conn,
        _ADMIN_CONFIG,
        cast(Bot, bot),
    )
    user = await db.get_user(conn, 111)
    assert user is not None and user.status == "allowed"
    cb_msg.edit_text.assert_awaited_once()
    assert bot.sent[-1][0] == 111


async def test_handle_list_users_filters_and_handles_empty(conn: aiosqlite.Connection) -> None:
    empty_msg = FakeMessage(999)
    await admin_module.handle_list_users(
        cast(Message, empty_msg), FakeCommand(None), conn, _ADMIN_CONFIG
    )
    assert empty_msg.answered == ["No users."]

    await db.upsert_pending_user(conn, 1, "a", is_admin=False)
    await db.upsert_pending_user(conn, 2, "b", is_admin=False)
    await db.set_user_status(conn, 2, "allowed")

    msg = FakeMessage(999)
    await admin_module.handle_list_users(
        cast(Message, msg), FakeCommand("allowed"), conn, _ADMIN_CONFIG
    )
    assert len(msg.answered) == 1
    assert "2 @b" in msg.answered[0]
    assert "1 @a" not in msg.answered[0]


async def test_handle_admin_decision_does_not_overwrite_already_decided_user(
    conn: aiosqlite.Connection,
) -> None:
    await db.upsert_pending_user(conn, 111, "alice", is_admin=False)
    await db.set_user_status(conn, 111, "allowed")
    bot = FakeBot()

    cb_msg = MagicMock(spec=Message)
    cb_msg.text = "Access request from @alice (id 111)."
    cb_msg.edit_text = AsyncMock()
    query = MagicMock(spec=CallbackQuery)
    query.from_user = FakeUser(999, "admin2")
    query.message = cb_msg
    query.answer = AsyncMock()

    await admin_module.handle_admin_decision(
        query,
        AdminDecisionCallback(action="deny", telegram_id=111),
        conn,
        _ADMIN_CONFIG,
        cast(Bot, bot),
    )

    user = await db.get_user(conn, 111)
    assert user is not None and user.status == "allowed"
    query.answer.assert_awaited_once()
    assert query.answer.call_args.kwargs.get("show_alert") is True
    cb_msg.edit_text.assert_awaited_once()
    assert bot.sent == []


async def test_handle_list_users_chunks_large_output(conn: aiosqlite.Connection) -> None:
    for i in range(1, 250):
        await db.upsert_pending_user(conn, 10_000 + i, f"user_{i}_longname", is_admin=False)

    msg = FakeMessage(999)
    await admin_module.handle_list_users(cast(Message, msg), FakeCommand(None), conn, _ADMIN_CONFIG)

    assert len(msg.answered) > 1
    assert all(len(chunk) <= 4096 for chunk in msg.answered)
