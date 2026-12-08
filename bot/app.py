"""Bot wiring: Bot/Dispatcher construction, middleware + router registration."""

import logging
import os
import sys

import aiosqlite
from aiogram import Bot, Dispatcher
from aiogram.exceptions import TelegramAPIError
from aiogram.types import BotCommand

from bot.handlers import router as root_router
from bot.handlers.ops import RestartState
from bot.middlewares import AccessMiddleware
from core import db
from core.config import Config, load_config, validate_claude_cli

logger = logging.getLogger(__name__)

_BOT_COMMANDS = [
    BotCommand(command="start", description="Show status and settings"),
    BotCommand(command="help", description="List available commands"),
    BotCommand(command="new", description="Reset Claude session for current project"),
    BotCommand(command="projects", description="List available projects"),
    BotCommand(command="use", description="Switch active project"),
    BotCommand(command="tools", description="Toggle tools for active project"),
    BotCommand(command="mode", description="Set approval mode (auto|manual)"),
    BotCommand(command="wipe", description="Delete your chat history, sessions, and sandbox"),
]


def create_bot(config: Config) -> Bot:
    # No bot-wide ParseMode: handlers send plain text or explicit InputRichMessage.
    return Bot(token=config.bot_token)


async def run() -> None:
    logging.basicConfig(level=logging.INFO)
    config = load_config()
    validate_claude_cli()
    restart_state = RestartState()

    async with aiosqlite.connect(config.db_path) as conn:
        await db.init_db(conn)

        bot = create_bot(config)
        try:
            await bot.set_my_commands(_BOT_COMMANDS)
        except TelegramAPIError:
            logger.warning("could not register bot command menu", exc_info=True)
        dp = Dispatcher()
        dp.update.outer_middleware(AccessMiddleware(conn, config))
        dp.include_router(root_router)

        logger.info("starting polling with %d admin(s)", len(config.admin_ids))
        try:
            await dp.start_polling(
                bot,
                close_bot_session=False,
                conn=conn,
                config=config,
                restart_state=restart_state,
            )
        finally:
            if restart_state.requested and restart_state.last_update_id is not None:
                try:
                    await bot.get_updates(offset=restart_state.last_update_id + 1, timeout=0)
                except TelegramAPIError:
                    logger.warning(
                        "failed to acknowledge update offset before restart", exc_info=True
                    )
            await bot.session.close()

    if restart_state.requested:
        logger.info("restarting: re-exec via os.execv")
        os.execv(sys.executable, [sys.executable, *sys.argv])
