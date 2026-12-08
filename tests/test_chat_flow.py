import asyncio
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, cast

import aiosqlite
import pytest
from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.methods import SendMessage
from aiogram.types import InputRichMessage, Message

import bot.handlers.chat as chat_module
from bot.locks import user_locks
from core import db
from core.assistant import TurnResult
from core.config import Config


class FakeUser:
    def __init__(self, telegram_id: int) -> None:
        self.id = telegram_id


class FakeMessage:
    def __init__(self, telegram_id: int, text: str | None = "hello") -> None:
        self.message_id = 10
        self.text = text
        self.from_user = FakeUser(telegram_id)
        self.chat = type("Chat", (), {"id": telegram_id})()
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


async def test_persists_session_and_uploads_files_even_when_finalize_fails(
    conn: aiosqlite.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = Config(
        bot_token="123:fake",
        admin_ids=frozenset({1}),
        workdir_root=tmp_path,
        db_path=tmp_path / "db.sqlite3",
    )
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)
    sandbox = tmp_path / "111"
    sandbox.mkdir()
    created_file = sandbox / "out.txt"
    created_file.write_text("hi")

    async def fake_stream_reply(**kwargs: Any) -> TurnResult:
        return TurnResult(
            text="assistant answer",
            session_id="sess-persisted",
            is_error=False,
            changed_files=(str(created_file),),
        )

    async def failing_finalize(*args: Any, **kwargs: Any) -> None:
        raise TelegramAPIError(method=SendMessage(chat_id=111, text="x"), message="boom")

    uploaded: list[tuple[int, tuple[str, ...], Path]] = []

    async def fake_send_files(
        bot: Bot, chat_id: int, changed_files: tuple[str, ...], cwd: Path
    ) -> None:
        uploaded.append((chat_id, changed_files, cwd))

    monkeypatch.setattr(chat_module, "_stream_reply", fake_stream_reply)
    monkeypatch.setattr(chat_module, "_finalize", failing_finalize)
    monkeypatch.setattr(chat_module, "_send_changed_files", fake_send_files)

    msg = FakeMessage(111, "create out.txt")
    await chat_module.handle_chat_message(
        cast(Message, msg), conn=conn, config=config, bot=cast(Bot, object())
    )

    session = await db.get_session(conn, 111, db.PERSONAL_PROJECT)
    assert session is not None
    assert session.claude_session_id == "sess-persisted"

    async with conn.execute(
        "SELECT role, text FROM messages WHERE telegram_id = ? ORDER BY id", (111,)
    ) as cur:
        rows = [tuple(row) for row in await cur.fetchall()]
    assert rows == [("user", "create out.txt"), ("assistant", "assistant answer")]

    assert uploaded == [(111, (str(created_file),), sandbox)]
    assert not any("Something went wrong" in text for text in msg.answered)


async def test_stream_reply_uses_non_empty_placeholder_truncates_and_keeps_alive(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat_module, "_DRAFT_KEEPALIVE_SECONDS", 0.02)
    monkeypatch.setattr(chat_module, "_DRAFT_MIN_INTERVAL_SECONDS", 0.0)
    drafts: list[str] = []

    class FakeDraftBot:
        async def send_rich_message_draft(
            self, *, chat_id: int, draft_id: int, rich_message: InputRichMessage
        ) -> bool:
            assert rich_message.markdown is not None
            drafts.append(rich_message.markdown)
            return True

    async def fake_stream_turn(*args: Any, **kwargs: Any) -> AsyncIterator[str | TurnResult]:
        await asyncio.sleep(0.05)  # triggers keepalive while silent
        yield "x" * 5000
        yield TurnResult(text="done", session_id="s1", is_error=False, changed_files=())

    monkeypatch.setattr(chat_module, "stream_turn", fake_stream_turn)

    result = await chat_module._stream_reply(
        bot=cast(Bot, FakeDraftBot()),
        chat_id=42,
        draft_id=1,
        prompt="hi",
        cwd=tmp_path,
        resume=None,
        tools=["Read"],
        edit_mode="auto",
        can_use_tool=None,
    )

    assert result.text == "done"
    assert drafts[0] == chat_module._DRAFT_PLACEHOLDER
    assert any(d == chat_module._DRAFT_PLACEHOLDER for d in drafts[1:])
    assert any(len(d) == 4096 and d.endswith(chat_module._DRAFT_TRUNCATION_SUFFIX) for d in drafts)


async def test_unknown_command_and_non_text_rejected_without_calling_claude(
    conn: aiosqlite.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = Config(
        bot_token="123:fake",
        admin_ids=frozenset({1}),
        workdir_root=tmp_path,
        db_path=tmp_path / "db.sqlite3",
    )
    called = False

    async def fail_if_called(**kwargs: Any) -> TurnResult:
        nonlocal called
        called = True
        raise AssertionError("should not run Claude")

    monkeypatch.setattr(chat_module, "_stream_reply", fail_if_called)

    unknown_cmd = FakeMessage(111, "/typo_cmd arg")
    await chat_module.handle_chat_message(
        cast(Message, unknown_cmd), conn=conn, config=config, bot=cast(Bot, object())
    )
    assert any("Unknown command /typo_cmd" in t and "/help" in t for t in unknown_cmd.answered)

    non_text = FakeMessage(111, None)
    await chat_module.handle_chat_message(
        cast(Message, non_text), conn=conn, config=config, bot=cast(Bot, object())
    )
    assert any("plain text" in t for t in non_text.answered)
    assert not called


async def test_turn_failure_suggests_new_session(
    conn: aiosqlite.Connection, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = Config(
        bot_token="123:fake",
        admin_ids=frozenset({1}),
        workdir_root=tmp_path,
        db_path=tmp_path / "db.sqlite3",
    )
    await db.upsert_pending_user(conn, 111, "alice", is_admin=True)

    async def boom(**kwargs: Any) -> TurnResult:
        raise RuntimeError("invalid session")

    monkeypatch.setattr(chat_module, "_stream_reply", boom)

    msg = FakeMessage(111, "hi")
    await chat_module.handle_chat_message(
        cast(Message, msg), conn=conn, config=config, bot=cast(Bot, object())
    )
    assert any("/new" in t for t in msg.answered)
