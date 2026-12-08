from pathlib import Path
from typing import cast

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError
from aiogram.methods import SendMessage
from aiogram.types import InputRichMessage

import bot.handlers.chat as chat_module
from bot.handlers.chat import _finalize


class FakeBot:
    def __init__(self, *, reject_rich: bool = False) -> None:
        self.rich_calls: list[InputRichMessage] = []
        self.plain_calls: list[tuple[str, object]] = []
        self._reject_rich = reject_rich

    async def send_rich_message(self, *, chat_id: int, rich_message: InputRichMessage) -> None:
        if self._reject_rich:
            raise TelegramAPIError(method=SendMessage(chat_id=chat_id, text=""), message="nope")
        self.rich_calls.append(rich_message)

    async def send_message(self, chat_id: int, text: str, parse_mode: object = "unset") -> None:
        self.plain_calls.append((text, parse_mode))


async def test_finalize_with_no_changed_files() -> None:
    bot = FakeBot()

    await _finalize(cast(Bot, bot), 42, "Here's your answer.")

    assert bot.rich_calls[0].markdown == "Here's your answer."


async def test_finalize_appends_changed_files_line() -> None:
    bot = FakeBot()

    await _finalize(cast(Bot, bot), 42, "Done.", ("foo.py", "bar.py"))

    assert bot.rich_calls[0].markdown == "Done.\n\nChanged: `foo.py`, `bar.py`"


async def test_finalize_single_changed_file() -> None:
    bot = FakeBot()

    await _finalize(cast(Bot, bot), 42, "Done.", ("foo.py",))

    assert bot.rich_calls[0].markdown == "Done.\n\nChanged: `foo.py`"


async def test_finalize_renders_cwd_relative_paths_in_backticks(tmp_path: Path) -> None:
    bot = FakeBot()
    sub = tmp_path / "src"
    sub.mkdir()
    target = sub / "my_file.py"

    await _finalize(
        cast(Bot, bot),
        42,
        "Done.",
        (str(target), "/etc/passwd"),
        cwd=tmp_path,
    )

    assert bot.rich_calls[0].markdown == "Done.\n\nChanged: `src/my_file.py`, `passwd`"


async def test_finalize_fallback_disables_html_parsing() -> None:
    """Regression: bot-wide default parse_mode is HTML (bot/app.py). This
    fallback carries raw Claude markdown output — unescaped '<'/'&' from a
    code block would make Telegram reject the send as invalid HTML, taking
    down the one path meant to always deliver the reply."""
    bot = FakeBot(reject_rich=True)

    await _finalize(cast(Bot, bot), 42, "if a < b: print(a & b)")

    assert bot.plain_calls == [("if a < b: print(a & b)", None)]


async def test_finalize_caps_changed_files_display() -> None:
    bot = FakeBot()
    files = tuple(f"f{i}.py" for i in range(chat_module._MAX_CHANGED_DISPLAY + 3))

    await _finalize(cast(Bot, bot), 42, "Done.", files)

    sent = bot.rich_calls[0].markdown
    assert sent is not None
    assert "(+3 more)" in sent
    assert f"f{chat_module._MAX_CHANGED_DISPLAY - 1}.py" in sent
    assert f"f{chat_module._MAX_CHANGED_DISPLAY}.py" not in sent
