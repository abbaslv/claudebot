import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import cast

import aiosqlite
import pytest
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message

import bot.handlers.settings as settings_module
from bot.locks import user_locks
from core import db
from core.config import Config


def _config(tmp_path: Path, projects: dict[str, Path] | None = None) -> Config:
    return Config(
        bot_token="x",
        admin_ids=frozenset({1}),
        workdir_root=tmp_path,
        db_path=tmp_path / "db.sqlite3",
        projects=projects or {},
    )


@pytest.fixture(autouse=True)
def _clear_locks() -> None:
    user_locks.clear()


class FakeUser:
    def __init__(self, telegram_id: int) -> None:
        self.id = telegram_id


class FakeMessage:
    def __init__(self, telegram_id: int) -> None:
        self.from_user = FakeUser(telegram_id)
        self.answered: list[tuple[str, object]] = []
        self.edited_markup: list[object] = []

    async def answer(self, text: str, reply_markup: object = None) -> None:
        self.answered.append((text, reply_markup))

    async def edit_reply_markup(self, reply_markup: object = None) -> None:
        self.edited_markup.append(reply_markup)


class FakeCallbackQuery:
    def __init__(self, telegram_id: int, message: FakeMessage) -> None:
        self.from_user = FakeUser(telegram_id)
        self.message = message
        self.answers: list[str] = []

    async def answer(self, text: str = "", show_alert: bool = False) -> None:
        self.answers.append(text)


class FakeCommand:
    def __init__(self, args: str | None) -> None:
        self.args = args


@pytest.fixture
async def conn() -> AsyncIterator[aiosqlite.Connection]:
    async with aiosqlite.connect(":memory:") as conn:
        await db.init_db(conn)
        yield conn


async def test_tools_defaults_to_all_enabled(conn: aiosqlite.Connection, tmp_path: Path) -> None:
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)

    await settings_module.handle_tools(cast(Message, FakeMessage(111)), conn, _config(tmp_path))

    session = await db.get_session(conn, 111, db.PERSONAL_PROJECT)
    assert session is not None
    assert session.tools == ("Read", "Write", "Edit")


async def test_toggle_removes_then_readds_tool(conn: aiosqlite.Connection, tmp_path: Path) -> None:
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)
    await db.ensure_session(conn, 111, db.PERSONAL_PROJECT)
    message = FakeMessage(111)
    query = FakeCallbackQuery(111, message)
    cfg = _config(tmp_path)

    await settings_module.handle_tool_toggle(
        cast(CallbackQuery, query),
        settings_module.ToolToggleCallback(project=db.PERSONAL_PROJECT, tool="Write"),
        conn,
        cfg,
    )
    session = await db.get_session(conn, 111, db.PERSONAL_PROJECT)
    assert session is not None
    assert session.tools == ("Read", "Edit")

    await settings_module.handle_tool_toggle(
        cast(CallbackQuery, query),
        settings_module.ToolToggleCallback(project=db.PERSONAL_PROJECT, tool="Write"),
        conn,
        cfg,
    )
    session = await db.get_session(conn, 111, db.PERSONAL_PROJECT)
    assert session is not None
    assert session.tools == ("Read", "Write", "Edit")


async def test_bash_defaults_off(conn: aiosqlite.Connection, tmp_path: Path) -> None:
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)

    await settings_module.handle_tools(cast(Message, FakeMessage(111)), conn, _config(tmp_path))

    session = await db.get_session(conn, 111, db.PERSONAL_PROJECT)
    assert session is not None
    assert "Bash" not in session.tools


async def test_bash_can_be_toggled_on(conn: aiosqlite.Connection, tmp_path: Path) -> None:
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)
    await db.ensure_session(conn, 111, db.PERSONAL_PROJECT)
    message = FakeMessage(111)
    query = FakeCallbackQuery(111, message)

    await settings_module.handle_tool_toggle(
        cast(CallbackQuery, query),
        settings_module.ToolToggleCallback(project=db.PERSONAL_PROJECT, tool="Bash"),
        conn,
        _config(tmp_path),
    )

    session = await db.get_session(conn, 111, db.PERSONAL_PROJECT)
    assert session is not None
    assert session.tools == ("Read", "Write", "Edit", "Bash")


async def test_tools_keyboard_has_four_buttons_in_two_rows() -> None:
    keyboard = settings_module._tools_keyboard(("Read", "Write", "Edit"))

    assert len(keyboard.inline_keyboard) == 2
    assert sum(len(row) for row in keyboard.inline_keyboard) == 4


async def test_mode_rejects_invalid_argument(conn: aiosqlite.Connection, tmp_path: Path) -> None:
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)
    message = FakeMessage(111)

    await settings_module.handle_mode(
        cast(Message, message), FakeCommand("sometimes"), conn, _config(tmp_path)
    )

    assert any("Usage:" in text for text, _ in message.answered)


async def test_mode_sets_manual(conn: aiosqlite.Connection, tmp_path: Path) -> None:
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)
    message = FakeMessage(111)

    await settings_module.handle_mode(
        cast(Message, message), FakeCommand("manual"), conn, _config(tmp_path)
    )

    session = await db.get_session(conn, 111, db.PERSONAL_PROJECT)
    assert session is not None
    assert session.edit_mode == "manual"


async def test_settings_are_per_project(conn: aiosqlite.Connection, tmp_path: Path) -> None:
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    cfg = _config(tmp_path, projects={"work": work_dir})
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)
    await db.set_current_project(conn, 111, "work")
    message = FakeMessage(111)

    await settings_module.handle_mode(cast(Message, message), FakeCommand("manual"), conn, cfg)

    work_session = await db.get_session(conn, 111, "work")
    personal_session = await db.get_session(conn, 111, db.PERSONAL_PROJECT)
    assert work_session is not None
    assert work_session.edit_mode == "manual"
    assert personal_session is None


async def test_stale_tools_keyboard_mutates_bound_project_not_current(
    conn: aiosqlite.Connection, tmp_path: Path
) -> None:
    work_dir = tmp_path / "work"
    work_dir.mkdir()
    cfg = _config(tmp_path, projects={"work": work_dir})
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)

    msg = FakeMessage(111)
    await settings_module.handle_tools(cast(Message, msg), conn, cfg)
    markup = cast(InlineKeyboardMarkup, msg.answered[0][1])
    bash_cb = markup.inline_keyboard[1][1].callback_data
    assert bash_cb is not None
    parsed = settings_module.ToolToggleCallback.unpack(bash_cb)
    assert parsed.project == db.PERSONAL_PROJECT

    # User switches to "work", then taps the older "personal" keyboard.
    await db.set_current_project(conn, 111, "work")
    query = FakeCallbackQuery(111, msg)
    await settings_module.handle_tool_toggle(cast(CallbackQuery, query), parsed, conn, cfg)

    personal = await db.get_session(conn, 111, db.PERSONAL_PROJECT)
    work = await db.get_session(conn, 111, "work")
    assert personal is not None and "Bash" in personal.tools
    assert work is None


async def test_toggle_for_removed_project_alerts_and_does_not_mutate(
    conn: aiosqlite.Connection, tmp_path: Path
) -> None:
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)
    query = FakeCallbackQuery(111, FakeMessage(111))

    await settings_module.handle_tool_toggle(
        cast(CallbackQuery, query),
        settings_module.ToolToggleCallback(project="deleted", tool="Bash"),
        conn,
        _config(tmp_path),
    )

    assert any("no longer configured" in a for a in query.answers)
    assert await db.get_session(conn, 111, "deleted") is None


async def test_removed_project_falls_back_in_tools_and_mode(
    conn: aiosqlite.Connection, tmp_path: Path
) -> None:
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)
    await db.set_current_project(conn, 111, "removed")
    cfg = _config(tmp_path)

    msg = FakeMessage(111)
    await settings_module.handle_mode(cast(Message, msg), FakeCommand("manual"), conn, cfg)

    user = await db.get_user(conn, 111)
    assert user is not None and user.current_project == db.PERSONAL_PROJECT
    assert await db.get_session(conn, 111, "removed") is None
    personal = await db.get_session(conn, 111, db.PERSONAL_PROJECT)
    assert personal is not None and personal.edit_mode == "manual"


async def test_concurrent_tool_toggles_do_not_drop_updates(
    conn: aiosqlite.Connection, tmp_path: Path
) -> None:
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)
    await db.ensure_session(conn, 111, db.PERSONAL_PROJECT)
    cfg = _config(tmp_path)
    q1 = FakeCallbackQuery(111, FakeMessage(111))
    q2 = FakeCallbackQuery(111, FakeMessage(111))

    await asyncio.gather(
        settings_module.handle_tool_toggle(
            cast(CallbackQuery, q1),
            settings_module.ToolToggleCallback(project=db.PERSONAL_PROJECT, tool="Write"),
            conn,
            cfg,
        ),
        settings_module.handle_tool_toggle(
            cast(CallbackQuery, q2),
            settings_module.ToolToggleCallback(project=db.PERSONAL_PROJECT, tool="Bash"),
            conn,
            cfg,
        ),
    )

    session = await db.get_session(conn, 111, db.PERSONAL_PROJECT)
    assert session is not None
    assert session.tools == ("Read", "Edit", "Bash")
