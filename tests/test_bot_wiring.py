"""Offline wiring smoke test: no network call, just proves the dispatcher
graph (middleware + routers) constructs without error."""

from pathlib import Path

import aiosqlite
from aiogram import Dispatcher

from bot.app import create_bot
from bot.handlers import router as root_router
from bot.middlewares import AccessMiddleware
from core import db
from core.config import Config


async def test_dispatcher_wires_without_error() -> None:
    config = Config(
        bot_token="123456:fake-token-for-wiring-check",
        admin_ids=frozenset({111}),
        workdir_root=Path("/tmp"),
        db_path=Path("/tmp/db.sqlite3"),
    )
    async with aiosqlite.connect(":memory:") as conn:
        await db.init_db(conn)

        bot = create_bot(config)
        assert bot.default.parse_mode is None
        dp = Dispatcher()
        dp.update.outer_middleware(AccessMiddleware(conn, config))
        dp.include_router(root_router)

        assert dp.resolve_used_update_types()
        await bot.session.close()
