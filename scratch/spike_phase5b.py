"""Phase 5b offline check: exercise chat.py's _stream_and_finalize control
flow (throttled drafts + rich finalize) against a fake Bot transport, using
the real Claude CLI for stream_turn. No Telegram credentials needed.

Run: PYTHONPATH=. uv run python scratch/spike_phase5b.py
"""

import asyncio
import shutil
from pathlib import Path
from typing import cast

from aiogram import Bot
from aiogram.types import InputRichMessage

from bot.handlers.chat import _finalize, _stream_reply

SANDBOX = Path(__file__).parent.parent / "workdir_spike5b"


class FakeBot:
    def __init__(self) -> None:
        self.draft_calls: list[str] = []
        self.finalize_call: str | None = None

    async def send_rich_message_draft(
        self, *, chat_id: int, draft_id: int, rich_message: InputRichMessage
    ) -> bool:
        assert rich_message.markdown is not None
        self.draft_calls.append(rich_message.markdown)
        return True

    async def send_rich_message(self, *, chat_id: int, rich_message: InputRichMessage) -> None:
        assert rich_message.markdown is not None
        self.finalize_call = rich_message.markdown

    async def send_message(self, chat_id: int, text: str) -> None:
        raise AssertionError("plain-text fallback should not trigger when rich send succeeds")


async def main() -> None:
    SANDBOX.mkdir(parents=True, exist_ok=True)
    try:
        bot = FakeBot()
        result = await _stream_reply(
            bot=cast(Bot, bot),
            chat_id=42,
            draft_id=1,
            prompt="Count from 1 to 5, one number per line.",
            cwd=SANDBOX,
            resume=None,
            tools=["Read", "Write", "Edit"],
            edit_mode="auto",
            can_use_tool=None,
        )
        await _finalize(cast(Bot, bot), 42, result.text or "(empty response)", result.changed_files)

        print(f"draft_calls: {bot.draft_calls}")
        print(f"finalize_call: {bot.finalize_call!r}")
        print(f"result.text: {result.text!r}")

        assert bot.finalize_call == result.text
        assert bot.draft_calls, "expected at least the initial empty placeholder draft"
        print("PASS: _stream_and_finalize drives drafts + finalize correctly")
    finally:
        shutil.rmtree(SANDBOX, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
