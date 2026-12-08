"""End-to-end check of the v4 pipeline through the real handle_chat_message
entry point: Bash enabled via session.tools, auto mode, a file gets
created, and _send_changed_files gets called with it. Fake Telegram
transport, real Claude CLI.

Run: PYTHONPATH=. uv run python scratch/spike_phase14_e2e.py
"""

import asyncio
import shutil
from pathlib import Path

import aiosqlite

import bot.handlers.chat as chat_module
from core import db

SANDBOX_ROOT = Path(__file__).parent.parent / "workdir_spike14"
TELEGRAM_ID = 909


class FakeUser:
    def __init__(self, telegram_id: int) -> None:
        self.id = telegram_id


class FakeChat:
    def __init__(self, chat_id: int) -> None:
        self.id = chat_id


class FakeMessage:
    def __init__(self, telegram_id: int, message_id: int, text: str) -> None:
        self.message_id = message_id
        self.text = text
        self.from_user = FakeUser(telegram_id)
        self.chat = FakeChat(telegram_id)
        self.answered: list[str] = []

    async def answer(self, text: str) -> None:
        self.answered.append(text)


class FakeConfig:
    def __init__(self, workdir_root: Path) -> None:
        self.workdir_root = workdir_root


class FakeBot:
    def __init__(self) -> None:
        self.documents_sent: list[str] = []
        self.rich_messages: list[str] = []

    async def send_rich_message_draft(self, **kwargs: object) -> None:
        pass

    async def send_rich_message(self, *, chat_id: int, rich_message: object) -> None:
        self.rich_messages.append(rich_message.markdown)  # type: ignore[attr-defined]

    async def send_document(self, chat_id: int, document: object) -> None:
        self.documents_sent.append(document.filename)  # type: ignore[attr-defined]


async def main() -> None:
    SANDBOX_ROOT.mkdir(parents=True, exist_ok=True)
    try:
        async with aiosqlite.connect(":memory:") as conn:
            await db.init_db(conn)
            await db.upsert_pending_user(conn, TELEGRAM_ID, "spiketester", is_admin=True)
            session = await db.ensure_session(conn, TELEGRAM_ID, db.PERSONAL_PROJECT)
            await db.set_session_tools(
                conn, TELEGRAM_ID, db.PERSONAL_PROJECT, list(session.tools) + ["Bash"]
            )

            bot = FakeBot()
            config = FakeConfig(workdir_root=SANDBOX_ROOT)
            message = FakeMessage(
                TELEGRAM_ID,
                1,
                "Use Bash to run `echo hello > greeting.txt`, then confirm the file exists.",
            )

            await chat_module.handle_chat_message(message, conn=conn, config=config, bot=bot)

            print(f"bot replies: {bot.rich_messages}")
            print(f"documents sent: {bot.documents_sent}")

            sandbox_file = SANDBOX_ROOT / str(TELEGRAM_ID) / "greeting.txt"
            assert sandbox_file.exists(), "Bash should have created greeting.txt in the sandbox"
            assert "greeting.txt" in bot.documents_sent, "changed file should be uploaded"
            print("PASS: Bash ran via the real handle_chat_message pipeline, file was sent")
    finally:
        shutil.rmtree(SANDBOX_ROOT, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
