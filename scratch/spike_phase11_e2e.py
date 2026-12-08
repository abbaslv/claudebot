"""Phase 11-13 end-to-end check: real Claude CLI, real bot/approval.py
bridge, real core/db.py session (tools + edit_mode), auto-answering a
FakeBot standing in for Telegram. Proves the full v3 wiring, not just its
pieces in isolation.

Run: PYTHONPATH=. uv run python scratch/spike_phase11_e2e.py
"""

import asyncio
import shutil
from pathlib import Path
from typing import cast

import aiosqlite
from aiogram import Bot

import bot.approval as approval_module
from core import db
from core.assistant import run_turn

TELEGRAM_ID = 888
SANDBOX = Path(__file__).parent.parent / "workdir_spike11"


class FakeBot:
    def __init__(self) -> None:
        self.prompts: list[str] = []

    async def send_message(self, chat_id: int, text: str, reply_markup: object = None) -> None:
        self.prompts.append(text)
        # simulate the user tapping "Allow" shortly after seeing the prompt
        request_id = next(iter(approval_module._pending))
        await asyncio.sleep(0.01)
        approval_module._pending[request_id].future.set_result(True)


async def main() -> None:
    SANDBOX.mkdir(parents=True, exist_ok=True)
    try:
        async with aiosqlite.connect(":memory:") as conn:
            await db.init_db(conn)
            await db.upsert_pending_user(conn, TELEGRAM_ID, "spiketester", is_admin=True)
            await db.ensure_session(conn, TELEGRAM_ID, db.PERSONAL_PROJECT)
            await db.set_session_edit_mode(conn, TELEGRAM_ID, db.PERSONAL_PROJECT, "manual")
            session = await db.get_session(conn, TELEGRAM_ID, db.PERSONAL_PROJECT)
            assert session is not None
            print(f"session before turn: tools={session.tools} edit_mode={session.edit_mode}")

            bot = FakeBot()
            can_use_tool = approval_module.make_can_use_tool(cast(Bot, bot), chat_id=TELEGRAM_ID)

            result = await run_turn(
                "Create a file named hello.txt in the current directory containing OK, "
                "using your Write tool.",
                cwd=SANDBOX,
                resume=session.claude_session_id,
                tools=session.tools,
                edit_mode=session.edit_mode,
                can_use_tool=can_use_tool,
            )

            print(f"approval prompts sent: {bot.prompts}")
            print(f"reply: {result.text!r}")
            print(f"changed_files: {result.changed_files}")

            assert bot.prompts, "manual mode should have triggered at least one approval prompt"
            assert (SANDBOX / "hello.txt").exists(), "file should exist — we auto-approved it"
            assert result.changed_files, "TurnResult should report the changed file"
            print("\nPASS: tools + manual-mode approval + file-changes wiring works end-to-end")
    finally:
        shutil.rmtree(SANDBOX, ignore_errors=True)
        approval_module._pending.clear()


if __name__ == "__main__":
    asyncio.run(main())
