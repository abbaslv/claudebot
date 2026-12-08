from collections.abc import AsyncIterator
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import aiosqlite
import pytest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

import bot.handlers.wipe as wipe_module
from bot.locks import user_locks
from core import db
from core.config import Config


class FakeUser:
    def __init__(self, telegram_id: int) -> None:
        self.id = telegram_id


class FakeMessage:
    def __init__(self, telegram_id: int) -> None:
        self.from_user = FakeUser(telegram_id)
        self.answered: list[tuple[str, object]] = []

    async def answer(self, text: str, reply_markup: object = None) -> None:
        self.answered.append((text, reply_markup))


@pytest.fixture(autouse=True)
def _clear_locks() -> None:
    user_locks.clear()


@pytest.fixture
async def conn() -> AsyncIterator[aiosqlite.Connection]:
    async with aiosqlite.connect(":memory:") as conn:
        await db.init_db(conn)
        yield conn


async def test_wipe_command_sends_confirmation_keyboard() -> None:
    msg = FakeMessage(111)
    await wipe_module.handle_wipe(cast(Message, msg))

    assert len(msg.answered) == 1
    text, markup = msg.answered[0]
    assert "permanently delete" in text
    assert isinstance(markup, InlineKeyboardMarkup)
    assert len(markup.inline_keyboard[0]) == 2


async def test_wipe_cancel_leaves_data_intact(conn: aiosqlite.Connection, tmp_path: Path) -> None:
    config = Config(
        bot_token="x", admin_ids=frozenset({1}), workdir_root=tmp_path, db_path=tmp_path
    )
    await db.upsert_pending_user(conn, 111, "alice", is_admin=False)
    await db.ensure_session(conn, 111, db.PERSONAL_PROJECT)
    await db.add_message(conn, 111, "user", "keep")
    sandbox = tmp_path / "111"
    sandbox.mkdir()
    (sandbox / "file.txt").write_text("keep")

    cb_msg = MagicMock(spec=Message)
    cb_msg.edit_text = AsyncMock()
    query = MagicMock(spec=CallbackQuery)
    query.from_user = FakeUser(111)
    query.message = cb_msg
    query.answer = AsyncMock()

    await wipe_module.handle_wipe_confirm(
        query,
        wipe_module.WipeConfirmCallback(action="cancel", owner_id=111),
        conn,
        config,
    )

    assert (sandbox / "file.txt").exists()
    assert await db.get_session(conn, 111, db.PERSONAL_PROJECT) is not None
    cb_msg.edit_text.assert_awaited_once_with("Wipe cancelled.")


async def test_wipe_rejects_other_user(conn: aiosqlite.Connection, tmp_path: Path) -> None:
    config = Config(
        bot_token="x", admin_ids=frozenset({1}), workdir_root=tmp_path, db_path=tmp_path
    )
    await db.upsert_pending_user(conn, 111, "alice", is_admin=False)
    await db.ensure_session(conn, 111, db.PERSONAL_PROJECT)

    query = MagicMock(spec=CallbackQuery)
    query.from_user = FakeUser(999)
    query.answer = AsyncMock()

    await wipe_module.handle_wipe_confirm(
        query,
        wipe_module.WipeConfirmCallback(action="confirm", owner_id=111),
        conn,
        config,
    )

    query.answer.assert_awaited_once()
    assert query.answer.call_args.kwargs.get("show_alert") is True
    assert await db.get_session(conn, 111, db.PERSONAL_PROJECT) is not None


async def test_wipe_confirm_deletes_db_rows_and_personal_sandbox_only(
    conn: aiosqlite.Connection, tmp_path: Path
) -> None:
    named_project = tmp_path / "shared_proj"
    named_project.mkdir()
    (named_project / "keep.txt").write_text("shared")
    workdir_root = tmp_path / "workdir"
    workdir_root.mkdir()
    config = Config(
        bot_token="x",
        admin_ids=frozenset({1}),
        workdir_root=workdir_root,
        db_path=tmp_path / "db.sqlite3",
        projects={"shared": named_project},
    )

    await db.upsert_pending_user(conn, 111, "alice", is_admin=False)
    await db.set_user_status(conn, 111, "allowed")
    await db.ensure_session(conn, 111, db.PERSONAL_PROJECT)
    await db.add_message(conn, 111, "user", "secret")
    alice_sandbox = workdir_root / "111"
    alice_sandbox.mkdir()
    (alice_sandbox / "secret.txt").write_text("bye")

    await db.upsert_pending_user(conn, 222, "bob", is_admin=False)
    await db.ensure_session(conn, 222, db.PERSONAL_PROJECT)
    bob_sandbox = workdir_root / "222"
    bob_sandbox.mkdir()
    (bob_sandbox / "keep.txt").write_text("keep")

    cb_msg = MagicMock(spec=Message)
    cb_msg.edit_text = AsyncMock()
    query = MagicMock(spec=CallbackQuery)
    query.from_user = FakeUser(111)
    query.message = cb_msg
    query.answer = AsyncMock()

    await wipe_module.handle_wipe_confirm(
        query,
        wipe_module.WipeConfirmCallback(action="confirm", owner_id=111),
        conn,
        config,
    )

    assert not alice_sandbox.exists()
    assert (bob_sandbox / "keep.txt").exists()
    assert (named_project / "keep.txt").exists()
    assert await db.get_session(conn, 111, db.PERSONAL_PROJECT) is None
    assert await db.get_session(conn, 222, db.PERSONAL_PROJECT) is not None
    cb_msg.edit_text.assert_awaited_once()
