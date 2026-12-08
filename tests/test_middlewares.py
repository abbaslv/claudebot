from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

import aiosqlite
import pytest
from aiogram.types import CallbackQuery, Chat, Message, Update, User

from bot.middlewares import AccessMiddleware, _is_start_command
from core import db
from core.config import Config


class FakeChat:
    def __init__(self, chat_id: int, chat_type: str = "private") -> None:
        self.id = chat_id
        self.type = chat_type


class FakeMessage:
    def __init__(self, text: str | None, chat: FakeChat | None = None) -> None:
        self.text = text
        self.chat = chat or FakeChat(100, "private")
        self.answered: list[str] = []

    async def answer(self, text: str) -> None:
        self.answered.append(text)


class FakeCallbackQuery:
    def __init__(self, message: FakeMessage | None = None) -> None:
        self.message = message
        self.answers: list[tuple[str, bool]] = []

    async def answer(self, text: str = "", show_alert: bool = False) -> None:
        self.answers.append((text, show_alert))


class FakeUpdate:
    def __init__(
        self,
        *,
        message: FakeMessage | None = None,
        callback_query: FakeCallbackQuery | None = None,
    ) -> None:
        self.message = message
        self.callback_query = callback_query


@pytest.fixture
async def conn() -> AsyncIterator[aiosqlite.Connection]:
    async with aiosqlite.connect(":memory:") as conn:
        await db.init_db(conn)
        yield conn


def _config(tmp_path: Path, admin_ids: frozenset[int] = frozenset({999})) -> Config:
    return Config(
        bot_token="123:fake",
        admin_ids=admin_ids,
        workdir_root=tmp_path,
        db_path=tmp_path / "db.sqlite3",
    )


def _real_update(
    *,
    user_id: int | None = 111,
    username: str = "alice",
    chat_type: str = "private",
    text: str | None = "hello",
    is_callback: bool = False,
) -> tuple[Update, dict[str, Any]]:
    chat = Chat(id=100, type=chat_type)
    user = User(id=user_id, is_bot=False, first_name="A", username=username) if user_id else None
    data: dict[str, Any] = {"event_chat": chat}
    if user is not None:
        data["event_from_user"] = user
    if is_callback:
        msg = Message(message_id=1, date=datetime.now(UTC), chat=chat, from_user=user, text="btn")
        cb = CallbackQuery(
            id="cb1",
            from_user=user or User(id=111, is_bot=False, first_name="A"),
            chat_instance="ci",
            message=msg,
        )
        return Update(update_id=1, callback_query=cb), data
    msg = Message(message_id=1, date=datetime.now(UTC), chat=chat, from_user=user, text=text)
    return Update(update_id=1, message=msg), data


async def test_unknown_user_message_and_callback_rejected(
    conn: aiosqlite.Connection, tmp_path: Path
) -> None:
    mw = AccessMiddleware(conn, _config(tmp_path))
    called = False

    async def handler(event: object, data: dict[str, Any]) -> str:
        nonlocal called
        called = True
        return "ok"

    msg_answered: list[str] = []

    async def fake_answer(self: Message, text: str, **kwargs: Any) -> None:
        msg_answered.append(text)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(Message, "answer", fake_answer)
        update, data = _real_update(user_id=111, text="hi")
        res = await mw(handler, update, data)
        assert res is None
        assert not called
        assert any("/start" in t for t in msg_answered)

    cb_answers: list[tuple[str, bool]] = []

    async def fake_cb_answer(
        self: CallbackQuery, text: str = "", show_alert: bool = False, **kwargs: Any
    ) -> None:
        cb_answers.append((text, show_alert))

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(CallbackQuery, "answer", fake_cb_answer)
        update, data = _real_update(user_id=111, is_callback=True)
        res = await mw(handler, update, data)
        assert res is None
        assert cb_answers and cb_answers[0][1] is True


@pytest.mark.parametrize("status,expected", [("pending", "pending"), ("denied", "denied")])
async def test_pending_and_denied_users_rejected(
    conn: aiosqlite.Connection, tmp_path: Path, status: db.UserStatus, expected: str
) -> None:
    await db.upsert_pending_user(conn, 111, "alice", is_admin=False)
    await db.set_user_status(conn, 111, status)
    mw = AccessMiddleware(conn, _config(tmp_path))
    called = False

    async def handler(event: object, data: dict[str, Any]) -> str:
        nonlocal called
        called = True
        return "ok"

    msg_answered: list[str] = []

    async def fake_answer(self: Message, text: str, **kwargs: Any) -> None:
        msg_answered.append(text)

    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(Message, "answer", fake_answer)
        update, data = _real_update(user_id=111, text="hi")
        await mw(handler, update, data)

    assert not called
    assert any(expected in t for t in msg_answered)


async def test_allowed_user_passes_through(conn: aiosqlite.Connection, tmp_path: Path) -> None:
    await db.upsert_pending_user(conn, 111, "alice", is_admin=False)
    await db.set_user_status(conn, 111, "allowed")
    mw = AccessMiddleware(conn, _config(tmp_path))

    async def handler(event: object, data: dict[str, Any]) -> str:
        return "passed"

    update, data = _real_update(user_id=111, text="hi")
    assert await mw(handler, update, data) == "passed"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("/start", True),
        ("/start@my_bot", True),
        ("/start payload", True),
        ("   ", False),
        ("", False),
        (None, False),
        ("/help", False),
    ],
)
def test_is_start_command_edge_cases(text: str | None, expected: bool) -> None:
    msg = cast(Message, FakeMessage(text))
    assert _is_start_command(msg) is expected


async def test_start_command_bypasses_auth_for_unknown_user(
    conn: aiosqlite.Connection, tmp_path: Path
) -> None:
    mw = AccessMiddleware(conn, _config(tmp_path))

    async def handler(event: object, data: dict[str, Any]) -> str:
        return "started"

    update, data = _real_update(user_id=111, text="/start@testbot")
    assert await mw(handler, update, data) == "started"


async def test_unbootstrapped_and_previously_denied_admin_allowed(
    conn: aiosqlite.Connection, tmp_path: Path
) -> None:
    await db.upsert_pending_user(conn, 999, "root", is_admin=False)
    await db.set_user_status(conn, 999, "denied")
    mw = AccessMiddleware(conn, _config(tmp_path, admin_ids=frozenset({999, 888})))

    async def handler(event: object, data: dict[str, Any]) -> str:
        return "admin-ok"

    update1, data1 = _real_update(user_id=888, username="newadmin", text="/users")
    assert await mw(handler, update1, data1) == "admin-ok"
    user888 = await db.get_user(conn, 888)
    assert user888 is not None and user888.status == "allowed" and user888.is_admin is True

    update2, data2 = _real_update(user_id=999, username="root", text="/users")
    assert await mw(handler, update2, data2) == "admin-ok"
    user999 = await db.get_user(conn, 999)
    assert user999 is not None and user999.status == "allowed" and user999.is_admin is True


@pytest.mark.parametrize("chat_type", ["group", "supergroup", "channel"])
async def test_non_private_chats_dropped_silently(
    conn: aiosqlite.Connection, tmp_path: Path, chat_type: str
) -> None:
    await db.upsert_pending_user(conn, 999, "root", is_admin=True)
    mw = AccessMiddleware(conn, _config(tmp_path, admin_ids=frozenset({999})))
    called = False

    async def handler(event: object, data: dict[str, Any]) -> str:
        nonlocal called
        called = True
        return "ok"

    update, data = _real_update(user_id=999, chat_type=chat_type, text="/start")
    assert await mw(handler, update, data) is None
    assert not called


async def test_missing_from_user_dropped_silently(
    conn: aiosqlite.Connection, tmp_path: Path
) -> None:
    mw = AccessMiddleware(conn, _config(tmp_path))
    called = False

    async def handler(event: object, data: dict[str, Any]) -> str:
        nonlocal called
        called = True
        return "ok"

    update, data = _real_update(user_id=None, chat_type="private", text="hi")
    assert await mw(handler, update, data) is None
    assert not called
