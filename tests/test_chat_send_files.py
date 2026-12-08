"""_send_changed_files: uploads each successfully-changed file as a
document, skips paths that no longer exist, and doesn't let one failed
upload abort the rest."""

from pathlib import Path
from typing import cast

import pytest
from aiogram import Bot
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import TelegramMethod
from aiogram.types import FSInputFile, Message

import bot.handlers.chat as chat_module
from bot.handlers.chat import _send_changed_files


class FakeBot:
    def __init__(self, fail_on: set[str] | None = None) -> None:
        self.sent: list[str] = []
        self.messages: list[str] = []
        self._fail_on = fail_on or set()

    async def send_document(self, chat_id: int, document: FSInputFile) -> None:
        name = document.filename
        if name in self._fail_on:
            raise TelegramBadRequest(
                method=cast(TelegramMethod[Message], object()), message="too large"
            )
        self.sent.append(name or "")

    async def send_message(self, chat_id: int, text: str) -> None:
        self.messages.append(text)


async def test_sends_each_existing_file(tmp_path: Path) -> None:
    file_a = tmp_path / "a.txt"
    file_b = tmp_path / "b.txt"
    file_a.write_text("a")
    file_b.write_text("b")
    bot = FakeBot()

    await _send_changed_files(cast(Bot, bot), 42, (str(file_a), str(file_b)), tmp_path)

    assert bot.sent == ["a.txt", "b.txt"]


async def test_skips_file_that_no_longer_exists(tmp_path: Path) -> None:
    missing = tmp_path / "gone.txt"
    bot = FakeBot()

    await _send_changed_files(cast(Bot, bot), 42, (str(missing),), tmp_path)

    assert bot.sent == []


async def test_one_failed_upload_does_not_abort_the_rest(tmp_path: Path) -> None:
    file_a = tmp_path / "a.txt"
    file_b = tmp_path / "b.txt"
    file_a.write_text("a")
    file_b.write_text("b")
    bot = FakeBot(fail_on={"a.txt"})

    await _send_changed_files(cast(Bot, bot), 42, (str(file_a), str(file_b)), tmp_path)

    assert bot.sent == ["b.txt"]


async def test_resolves_relative_path_against_cwd_and_rejects_outside(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    other_cwd = tmp_path / "other"
    other_cwd.mkdir()
    (other_cwd / "rel.txt").write_text("wrong")
    (sandbox / "rel.txt").write_text("right")
    outside = tmp_path / "secret.txt"
    outside.write_text("secret")
    (sandbox / "link.txt").symlink_to(outside)

    monkeypatch.chdir(other_cwd)
    bot = FakeBot()

    await _send_changed_files(
        cast(Bot, bot),
        42,
        ("rel.txt", str(outside), "../secret.txt", "link.txt"),
        sandbox,
    )

    assert bot.sent == ["rel.txt"]


async def test_enforces_upload_count_and_size_caps(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(chat_module, "_MAX_UPLOAD_FILES", 2)
    monkeypatch.setattr(chat_module, "_MAX_UPLOAD_BYTES", 5)

    (tmp_path / "ok1.txt").write_text("123")
    (tmp_path / "big.txt").write_text("123456")
    (tmp_path / "ok2.txt").write_text("123")
    (tmp_path / "extra.txt").write_text("1")

    bot = FakeBot()
    await _send_changed_files(
        cast(Bot, bot),
        42,
        ("ok1.txt", "big.txt", "ok2.txt", "extra.txt"),
        tmp_path,
    )

    assert bot.sent == ["ok1.txt", "ok2.txt"]
    assert len(bot.messages) == 1
    assert "1 additional file(s) omitted" in bot.messages[0]
    assert "1 file(s) skipped" in bot.messages[0]
