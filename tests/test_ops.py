"""Regression coverage for /restart and /set. os.execv is stubbed everywhere
here — the real one replaces the process image and would kill the test run."""

import asyncio
import os
from pathlib import Path
from typing import Any, cast

import aiosqlite
import pytest
from aiogram import Bot, Dispatcher
from aiogram.types import Update

import bot.app as app_module
import bot.handlers.ops as ops_module
from core import db
from core.config import Config

_CONFIG = Config(
    bot_token="123:fake",
    admin_ids=frozenset({999}),  # caller (111) below is deliberately not in this set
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


class FakeSession:
    def __init__(self) -> None:
        self.closed = False

    async def close(self) -> None:
        self.closed = True


class FakeBot:
    def __init__(self) -> None:
        self.session = FakeSession()


@pytest.fixture(autouse=True)
def _stub_execv(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, list[str]]]:
    calls: list[tuple[str, list[str]]] = []
    monkeypatch.setattr(os, "execv", lambda path, args: calls.append((path, args)))
    return calls


async def test_restart_non_admin_gets_reply_not_restart(
    _stub_execv: list[tuple[str, list[str]]],
) -> None:
    message = FakeMessage(111)
    bot = FakeBot()

    await ops_module.handle_restart(message, _CONFIG, bot)

    assert message.answered == ["Admins only."]
    assert _stub_execv == []
    assert bot.session.closed is False


async def test_restart_admin_closes_session_and_execs(
    _stub_execv: list[tuple[str, list[str]]],
) -> None:
    message = FakeMessage(111)
    bot = FakeBot()

    await ops_module.handle_restart(message, _ADMIN_CONFIG, bot)

    assert bot.session.closed is True
    assert len(_stub_execv) == 1


async def test_set_rejects_non_whitelisted_key(
    _stub_execv: list[tuple[str, list[str]]],
) -> None:
    message = FakeMessage(111)
    bot = FakeBot()

    await ops_module.handle_set(message, FakeCommand("BOT_TOKEN newtoken"), _ADMIN_CONFIG, bot)

    assert any("isn't remotely settable" in text for text in message.answered)
    assert _stub_execv == []


async def test_set_rejects_malformed_projects_value(
    _stub_execv: list[tuple[str, list[str]]],
) -> None:
    message = FakeMessage(111)
    bot = FakeBot()

    await ops_module.handle_set(
        message, FakeCommand("PROJECTS not-a-valid-entry"), _ADMIN_CONFIG, bot
    )

    assert any("Rejected" in text for text in message.answered)
    assert _stub_execv == []


async def test_set_accepts_valid_workdir_root_and_restarts(
    _stub_execv: list[tuple[str, list[str]]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    written: list[tuple[str, str]] = []
    monkeypatch.setattr(
        ops_module,
        "set_key",
        lambda path, key, value: written.append((key, value)),
    )
    message = FakeMessage(111)
    bot = FakeBot()

    await ops_module.handle_set(
        message, FakeCommand(f"WORKDIR_ROOT {tmp_path}"), _ADMIN_CONFIG, bot
    )

    assert written == [("WORKDIR_ROOT", str(tmp_path))]
    assert len(_stub_execv) == 1


async def test_set_non_admin_gets_reply(_stub_execv: list[tuple[str, list[str]]]) -> None:
    message = FakeMessage(111)
    bot = FakeBot()

    await ops_module.handle_set(message, FakeCommand("WORKDIR_ROOT /tmp"), _CONFIG, bot)

    assert message.answered == ["Admins only."]
    assert _stub_execv == []


async def test_restart_with_dispatcher_stops_polling_instead_of_immediate_exec(
    _stub_execv: list[tuple[str, list[str]]],
) -> None:
    stopped = False

    class FakeDispatcher:
        async def stop_polling(self) -> None:
            nonlocal stopped
            stopped = True

    state = ops_module.RestartState()
    update = Update(update_id=777)
    message = FakeMessage(111)
    bot = FakeBot()

    await ops_module.handle_restart(
        message,
        _ADMIN_CONFIG,
        cast(Bot, bot),
        dispatcher=cast(Dispatcher, FakeDispatcher()),
        restart_state=state,
        event_update=update,
    )
    await asyncio.sleep(0)

    assert state.requested is True
    assert state.last_update_id == 777
    assert stopped is True
    assert _stub_execv == []
    assert bot.session.closed is False


async def test_set_rejects_invalid_workdir_root(
    _stub_execv: list[tuple[str, list[str]]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    written: list[tuple[str, str]] = []
    monkeypatch.setattr(ops_module, "set_key", lambda p, k, v: written.append((k, v)))
    bad_file = tmp_path / "not_a_dir"
    bad_file.write_text("file")

    for bad_val in ("", "   ", str(bad_file)):
        message = FakeMessage(111)
        await ops_module.handle_set(
            message, FakeCommand(f"WORKDIR_ROOT {bad_val}"), _ADMIN_CONFIG, FakeBot()
        )
        assert any("Rejected" in text or "Usage:" in text for text in message.answered)

    assert written == []
    assert _stub_execv == []


async def test_set_allows_clearing_projects_to_empty(
    _stub_execv: list[tuple[str, list[str]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    written: list[tuple[str, str]] = []
    monkeypatch.setattr(ops_module, "set_key", lambda p, k, v: written.append((k, v)))
    message = FakeMessage(111)
    bot = FakeBot()

    await ops_module.handle_set(message, FakeCommand("PROJECTS"), _ADMIN_CONFIG, bot)

    assert written == [("PROJECTS", "")]
    assert len(_stub_execv) == 1


async def test_app_run_acks_offset_closes_session_and_db_before_execv(
    _stub_execv: list[tuple[str, list[str]]], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    events: list[str] = []
    db_file = tmp_path / "bot.sqlite3"
    cfg = Config(
        bot_token="123:fake",
        admin_ids=frozenset({111}),
        workdir_root=tmp_path,
        db_path=db_file,
    )

    class FakeAppSession:
        async def close(self) -> None:
            events.append("session_close")

    class FakeAppBot:
        def __init__(self) -> None:
            self.session = FakeAppSession()

        async def set_my_commands(self, commands: object) -> None:
            events.append("set_commands")

        async def get_updates(self, offset: int, timeout: int) -> list[object]:
            events.append(f"ack:{offset}:{timeout}")
            return []

    class FakeAppDispatcher:
        def __init__(self) -> None:
            self.update = type("U", (), {"outer_middleware": lambda *a, **kw: None})()

        def include_router(self, router: object) -> None:
            pass

        async def start_polling(self, bot: object, **kwargs: Any) -> None:
            state = kwargs["restart_state"]
            state.requested = True
            state.last_update_id = 500
            events.append("polling_done")

    class FakeConnCtx:
        async def __aenter__(self) -> object:
            return object()

        async def __aexit__(self, *args: object) -> None:
            events.append("db_close")

    async def fake_init_db(conn: object) -> None:
        events.append("db_init")

    monkeypatch.setattr(app_module, "load_config", lambda: cfg)
    monkeypatch.setattr(app_module, "validate_claude_cli", lambda: None)
    monkeypatch.setattr(app_module, "create_bot", lambda c: FakeAppBot())
    monkeypatch.setattr(app_module, "Dispatcher", FakeAppDispatcher)
    monkeypatch.setattr(aiosqlite, "connect", lambda path: FakeConnCtx())
    monkeypatch.setattr(db, "init_db", fake_init_db)
    monkeypatch.setattr(os, "execv", lambda path, args: events.append(f"execv:{path}"))

    await app_module.run()

    assert events[:6] == [
        "db_init",
        "set_commands",
        "polling_done",
        "ack:501:0",
        "session_close",
        "db_close",
    ]
    assert events[6].startswith("execv:")
