"""Phase 4 offline check: the exact db + assistant pipeline chat.py uses,
minus the Telegram transport (no bot token available in this environment).

Run: uv run python scratch/spike_phase4.py
"""

import asyncio
import shutil
from pathlib import Path

import aiosqlite

from core import db
from core.assistant import run_turn

TELEGRAM_ID = 555
SANDBOX_ROOT = Path(__file__).parent.parent / "workdir_spike4"


async def main() -> None:
    SANDBOX_ROOT.mkdir(parents=True, exist_ok=True)
    sandbox_path = SANDBOX_ROOT / str(TELEGRAM_ID)
    sandbox_path.mkdir(parents=True, exist_ok=True)

    try:
        async with aiosqlite.connect(":memory:") as conn:
            await db.init_db(conn)
            await db.upsert_pending_user(conn, TELEGRAM_ID, "spiketester", is_admin=True)

            # turn 1 — mirrors bot/handlers/chat.py exactly
            session = await db.ensure_session(conn, TELEGRAM_ID, db.PERSONAL_PROJECT)
            result1 = await run_turn(
                "Remember this secret word: kumquat99. Just say OK.",
                cwd=sandbox_path,
                resume=session.claude_session_id,
            )
            print(f"turn 1: {result1.text!r} session_id={result1.session_id}")
            assert result1.session_id
            await db.set_claude_session_id(
                conn, TELEGRAM_ID, db.PERSONAL_PROJECT, result1.session_id
            )

            # turn 2 — resume pulled from DB, exactly as chat.py does it
            session = await db.ensure_session(conn, TELEGRAM_ID, db.PERSONAL_PROJECT)
            result2 = await run_turn(
                "What was the secret word I told you?",
                cwd=sandbox_path,
                resume=session.claude_session_id,
            )
            print(f"turn 2: {result2.text!r}")
            assert "kumquat99" in result2.text, f"context lost: {result2.text!r}"

            print("PASS: full db+assistant pipeline resumes context correctly")
    finally:
        shutil.rmtree(SANDBOX_ROOT, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
