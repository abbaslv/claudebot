"""Phase 7 offline check: named-project selection through the real pipeline
(_resolve_project + project-keyed sessions + core.assistant), real Claude CLI.

Run: PYTHONPATH=. uv run python scratch/spike_phase7.py
"""

import asyncio
import shutil
from pathlib import Path
from typing import cast

import aiosqlite
from aiogram.types import Message

from bot.handlers.chat import _resolve_project
from core import db
from core.assistant import run_turn
from core.config import Config

TELEGRAM_ID = 777
ROOT = Path(__file__).parent.parent / "workdir_spike7"


class FakeMessage:
    async def answer(self, text: str) -> None:
        print(f"(bot would say: {text!r})")


async def main() -> None:
    personal_root = ROOT / "personal"
    project_dir = ROOT / "work_project"
    personal_root.mkdir(parents=True, exist_ok=True)
    project_dir.mkdir(parents=True, exist_ok=True)

    config = Config(
        bot_token="x",
        admin_ids=frozenset({TELEGRAM_ID}),
        workdir_root=personal_root,
        db_path=ROOT / "db.sqlite3",
        projects={"work": project_dir},
    )

    try:
        async with aiosqlite.connect(":memory:") as conn:
            await db.init_db(conn)
            await db.upsert_pending_user(conn, TELEGRAM_ID, "spiketester", is_admin=True)

            # default: personal sandbox
            cwd, project = await _resolve_project(
                conn, TELEGRAM_ID, config, cast(Message, FakeMessage())
            )
            assert project == db.PERSONAL_PROJECT and cwd == personal_root / str(TELEGRAM_ID)
            print(f"default resolves to: project={project!r} cwd={cwd}")

            # switch to named project
            await db.set_current_project(conn, TELEGRAM_ID, "work")
            cwd, project = await _resolve_project(
                conn, TELEGRAM_ID, config, cast(Message, FakeMessage())
            )
            assert project == "work" and cwd == project_dir
            print(f"after /use work resolves to: project={project!r} cwd={cwd}")

            session = await db.ensure_session(conn, TELEGRAM_ID, project)
            result = await run_turn(
                "Write a one-line file named marker.txt containing OK, using your Write tool.",
                cwd=cwd,
                resume=session.claude_session_id,
            )
            print(f"claude reply: {result.text!r}")
            assert result.session_id
            await db.set_claude_session_id(conn, TELEGRAM_ID, project, result.session_id)

            marker = project_dir / "marker.txt"
            assert marker.exists(), "Write tool should have created marker.txt in the PROJECT dir"
            print(f"PASS: marker.txt created in project dir, contents={marker.read_text()!r}")

            # personal sandbox must be untouched by the project-dir turn
            assert not (personal_root / str(TELEGRAM_ID) / "marker.txt").exists()
            print("PASS: personal sandbox untouched — project isolation holds")
    finally:
        shutil.rmtree(ROOT, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
