"""Regression test for the /start notify cooldown in bot/handlers/start.py:
a still-pending user resending /start must not re-notify admins every time."""

import time
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

import aiosqlite
import pytest
from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.methods import SendMessage
from aiogram.types import Message

import bot.handlers.start as start_module
from core import db
from core.config import Config

_CONFIG = Config(
    bot_token="123:fake",
    admin_ids=frozenset({999}),
    workdir_root=Path("/tmp/workdir"),
    db_path=Path("/tmp/db.sqlite3"),
)

_ADMIN_CONFIG = Config(
    bot_token="123:fake",
    admin_ids=frozenset({111}),
    workdir_root=Path("/tmp/workdir"),
    db_path=Path("/tmp/db.sqlite3"),
)


class FakeUser:
    def __init__(self, telegram_id: int, username: str = "alice") -> None:
        self.id = telegram_id
        self.username = username


class FakeMessage:
    def __init__(self, telegram_id: int) -> None:
        self.from_user = FakeUser(telegram_id)
        self.answered: list[str] = []

    async def answer(self, text: str) -> None:
        self.answered.append(text)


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


@pytest.fixture(autouse=True)
def _reset_cooldown_state() -> None:
    start_module._last_notified_at.clear()


async def test_resending_start_while_pending_does_not_renotify_admins(
    conn: aiosqlite.Connection,
) -> None:
    bot = FakeBot()

    await start_module.handle_start(FakeMessage(111), conn=conn, config=_CONFIG, bot=bot)
    await start_module.handle_start(FakeMessage(111), conn=conn, config=_CONFIG, bot=bot)
    await start_module.handle_start(FakeMessage(111), conn=conn, config=_CONFIG, bot=bot)

    assert len(bot.sent) == 1


async def test_different_pending_users_each_get_notified(conn: aiosqlite.Connection) -> None:
    bot = FakeBot()

    await start_module.handle_start(FakeMessage(111), conn=conn, config=_CONFIG, bot=bot)
    await start_module.handle_start(FakeMessage(222), conn=conn, config=_CONFIG, bot=bot)

    assert len(bot.sent) == 2


async def test_allowed_user_start_shows_default_settings_summary(
    conn: aiosqlite.Connection,
) -> None:
    """First-ever /start for an admin (auto-allowed) — no session row exists
    yet, so the summary must show defaults without creating one."""
    message = FakeMessage(111)

    await start_module.handle_start(message, conn=conn, config=_ADMIN_CONFIG, bot=FakeBot())

    assert message.answered
    text = message.answered[0]
    assert "Project: personal" in text
    assert "Tools: Read, Write, Edit" in text
    assert "Bash" not in text
    assert "Mode: auto" in text
    assert await db.get_session(conn, 111, db.PERSONAL_PROJECT) is None


async def test_allowed_user_start_shows_actual_session_settings(
    conn: aiosqlite.Connection,
) -> None:
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)
    await db.ensure_session(conn, 111, db.PERSONAL_PROJECT)
    await db.set_session_tools(conn, 111, db.PERSONAL_PROJECT, ["Read"])
    await db.set_session_edit_mode(conn, 111, db.PERSONAL_PROJECT, "manual")
    message = FakeMessage(111)

    await start_module.handle_start(message, conn=conn, config=_ADMIN_CONFIG, bot=FakeBot())

    text = message.answered[0]
    assert "Tools: Read" in text
    assert "Mode: manual" in text


async def test_allowed_user_start_shows_current_named_project(
    conn: aiosqlite.Connection, tmp_path: Path
) -> None:
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    cfg = Config(
        bot_token="123:fake",
        admin_ids=frozenset({111}),
        workdir_root=tmp_path,
        db_path=tmp_path / "db.sqlite3",
        projects={"work": work_dir},
    )
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)
    await db.set_current_project(conn, 111, "work")
    message = FakeMessage(111)

    await start_module.handle_start(message, conn=conn, config=cfg, bot=FakeBot())

    assert "Project: work" in message.answered[0]


async def test_allowed_user_start_falls_back_when_project_removed(
    conn: aiosqlite.Connection,
) -> None:
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)
    await db.set_current_project(conn, 111, "deleted_proj")
    message = FakeMessage(111)

    await start_module.handle_start(message, conn=conn, config=_ADMIN_CONFIG, bot=FakeBot())

    assert "Project: personal" in message.answered[0]


async def test_start_includes_anthropic_privacy_disclosure_and_handles_denied(
    conn: aiosqlite.Connection,
) -> None:
    allowed_msg = FakeMessage(111)
    await start_module.handle_start(
        cast(Message, allowed_msg), conn=conn, config=_ADMIN_CONFIG, bot=cast(Bot, FakeBot())
    )
    assert "Anthropic" in allowed_msg.answered[0]

    pending_msg = FakeMessage(222)
    await start_module.handle_start(
        cast(Message, pending_msg), conn=conn, config=_CONFIG, bot=cast(Bot, FakeBot())
    )
    assert "Anthropic" in pending_msg.answered[0]

    await db.set_user_status(conn, 222, "denied")
    denied_msg = FakeMessage(222)
    await start_module.handle_start(
        cast(Message, denied_msg), conn=conn, config=_CONFIG, bot=cast(Bot, FakeBot())
    )
    assert "denied" in denied_msg.answered[0].lower()


async def test_notify_not_dropped_on_low_host_uptime(
    conn: aiosqlite.Connection, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(time, "monotonic", lambda: 10.0)
    bot = FakeBot()

    await start_module.handle_start(
        cast(Message, FakeMessage(111)), conn=conn, config=_CONFIG, bot=cast(Bot, bot)
    )

    assert len(bot.sent) == 1


async def test_notify_admins_continues_on_unreachable_admin_and_tracks_cooldown(
    conn: aiosqlite.Connection, tmp_path: Path
) -> None:
    cfg = Config(
        bot_token="123:fake",
        admin_ids=frozenset({10, 20}),
        workdir_root=tmp_path,
        db_path=tmp_path / "db.sqlite3",
    )

    class PartialFailBot:
        def __init__(self, fail_ids: set[int]) -> None:
            self.fail_ids = fail_ids
            self.sent: list[int] = []

        async def send_message(self, chat_id: int, text: str, **kwargs: Any) -> None:
            if chat_id in self.fail_ids:
                raise TelegramAPIError(
                    method=SendMessage(chat_id=chat_id, text=text), message="err"
                )
            self.sent.append(chat_id)

    # All admins fail -> cooldown must NOT be set, so retry still notifies.
    all_fail = PartialFailBot({10, 20})
    await start_module.handle_start(
        cast(Message, FakeMessage(111)), conn=conn, config=cfg, bot=cast(Bot, all_fail)
    )
    assert 111 not in start_module._last_notified_at

    # One admin fails -> the other still gets notified, and cooldown IS set.
    one_fail = PartialFailBot({10})
    await start_module.handle_start(
        cast(Message, FakeMessage(111)), conn=conn, config=cfg, bot=cast(Bot, one_fail)
    )
    assert one_fail.sent == [20]
    assert 111 in start_module._last_notified_at


async def test_help_lists_user_and_admin_commands() -> None:
    user_msg = FakeMessage(222)
    await start_module.handle_help(cast(Message, user_msg), _CONFIG)
    assert "/wipe" in user_msg.answered[0]
    assert "/restart" not in user_msg.answered[0]

    admin_msg = FakeMessage(111)
    await start_module.handle_help(cast(Message, admin_msg), _ADMIN_CONFIG)
    assert "/wipe" in admin_msg.answered[0]
    assert "/restart" in admin_msg.answered[0]
