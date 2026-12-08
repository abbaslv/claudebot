"""Regression test for the per-user lock in bot/handlers/chat.py: two
messages from the SAME user must not run _stream_and_finalize concurrently,
but two different users must not block each other."""

import asyncio
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import aiosqlite
import pytest

import bot.handlers.chat as chat_module
from core import db
from core.assistant import TurnResult
from core.config import Config


class FakeUser:
    def __init__(self, telegram_id: int) -> None:
        self.id = telegram_id


class FakeMessage:
    def __init__(self, telegram_id: int, message_id: int, text: str) -> None:
        self.message_id = message_id
        self.text = text
        self.from_user = FakeUser(telegram_id)
        self.chat = type("Chat", (), {"id": telegram_id})()
        self.answered: list[str] = []

    async def answer(self, text: str) -> None:
        self.answered.append(text)


@pytest.fixture(autouse=True)
def _clear_user_locks() -> None:
    chat_module._user_locks.clear()


@pytest.fixture
async def conn() -> AsyncIterator[aiosqlite.Connection]:
    async with aiosqlite.connect(":memory:") as conn:
        await db.init_db(conn)
        yield conn


class FakeBot:
    async def send_rich_message(self, **kwargs: Any) -> None:
        pass

    async def send_message(self, *args: Any, **kwargs: Any) -> None:
        pass


def _patch_stream_and_finalize(
    monkeypatch: pytest.MonkeyPatch,
) -> Callable[[], int]:
    active = 0
    max_concurrent = 0

    async def fake_stream_and_finalize(**kwargs: Any) -> TurnResult:
        nonlocal active, max_concurrent
        active += 1
        max_concurrent = max(max_concurrent, active)
        await asyncio.sleep(0.05)
        active -= 1
        return TurnResult(text="ok", session_id="sess-1", is_error=False, changed_files=())

    monkeypatch.setattr(chat_module, "_stream_reply", fake_stream_and_finalize)
    return lambda: max_concurrent


async def test_same_user_turns_are_serialized(
    conn: aiosqlite.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = Config(
        bot_token="123:fake",
        admin_ids=frozenset({1}),
        workdir_root=tmp_path,
        db_path=tmp_path / "db.sqlite3",
    )
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)
    get_max_concurrent = _patch_stream_and_finalize(monkeypatch)

    async def one_turn(message_id: int) -> None:
        message = FakeMessage(111, message_id, f"message {message_id}")
        await chat_module.handle_chat_message(message, conn=conn, config=config, bot=FakeBot())

    await asyncio.gather(one_turn(1), one_turn(2), one_turn(3))

    assert get_max_concurrent() == 1


async def test_different_users_run_concurrently(
    conn: aiosqlite.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = Config(
        bot_token="123:fake",
        admin_ids=frozenset({1}),
        workdir_root=tmp_path,
        db_path=tmp_path / "db.sqlite3",
    )
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)
    await db.upsert_pending_user(conn, 222, "bob", is_admin=True)
    get_max_concurrent = _patch_stream_and_finalize(monkeypatch)

    async def one_turn(telegram_id: int) -> None:
        message = FakeMessage(telegram_id, 1, "hi")
        await chat_module.handle_chat_message(message, conn=conn, config=config, bot=FakeBot())

    await asyncio.gather(one_turn(111), one_turn(222))

    assert get_max_concurrent() == 2


async def test_revoked_user_queued_message_does_not_run(
    conn: aiosqlite.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = Config(
        bot_token="123:fake",
        admin_ids=frozenset({1}),
        workdir_root=tmp_path,
        db_path=tmp_path / "db.sqlite3",
    )
    await db.upsert_pending_user(conn, 111, "alice", is_admin=False)
    await db.set_user_status(conn, 111, "allowed")

    runs = 0
    started = asyncio.Event()
    release = asyncio.Event()

    async def fake_stream(**kwargs: Any) -> TurnResult:
        nonlocal runs
        runs += 1
        started.set()
        await release.wait()
        return TurnResult(text="ok", session_id="sess-1", is_error=False, changed_files=())

    monkeypatch.setattr(chat_module, "_stream_reply", fake_stream)

    msg1 = FakeMessage(111, 1, "first")
    msg2 = FakeMessage(111, 2, "second")

    t1 = asyncio.create_task(
        chat_module.handle_chat_message(msg1, conn=conn, config=config, bot=FakeBot())
    )
    await started.wait()
    t2 = asyncio.create_task(
        chat_module.handle_chat_message(msg2, conn=conn, config=config, bot=FakeBot())
    )
    await asyncio.sleep(0.02)

    await db.set_user_status(conn, 111, "denied")
    release.set()
    await asyncio.gather(t1, t2)

    assert runs == 1
    assert any("revoked" in text for text in msg2.answered)
