"""/restart and /set: admin-only process control and whitelisted .env edits.

Restart re-execs the process in place (os.execv, same PID) rather than
shelling out to systemctl — needs no extra host permissions and works the
same whether or not a supervisor is watching. See PLAN.md v2 decision log.
"""

import asyncio
import logging
import os
import sys
from dataclasses import dataclass

from aiogram import Bot, Dispatcher, Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message, Update
from dotenv import set_key

from core.config import (
    ENV_PATH,
    SETTABLE_KEYS,
    Config,
    ConfigError,
    parse_projects,
    validate_workdir_root,
)

logger = logging.getLogger(__name__)

router = Router(name="ops")


@dataclass
class RestartState:
    requested: bool = False
    last_update_id: int | None = None


@router.message(Command("restart"))
async def handle_restart(
    message: Message,
    config: Config,
    bot: Bot,
    dispatcher: Dispatcher | None = None,
    restart_state: RestartState | None = None,
    event_update: Update | None = None,
) -> None:
    admin = message.from_user
    if admin is None:
        return
    if not config.is_admin(admin.id):
        await message.answer("Admins only.")
        return

    await message.answer("Restarting…")
    await _request_restart(
        bot, dispatcher=dispatcher, restart_state=restart_state, event_update=event_update
    )


@router.message(Command("set"))
async def handle_set(
    message: Message,
    command: CommandObject,
    config: Config,
    bot: Bot,
    dispatcher: Dispatcher | None = None,
    restart_state: RestartState | None = None,
    event_update: Update | None = None,
) -> None:
    admin = message.from_user
    if admin is None:
        return
    if not config.is_admin(admin.id):
        await message.answer("Admins only.")
        return

    parts = (command.args or "").strip().split(maxsplit=1)
    if len(parts) == 1 and parts[0] == "PROJECTS":
        key, value = "PROJECTS", ""
    elif len(parts) != 2:
        await message.answer(
            f"Usage: /set <key> <value>. Settable keys: {', '.join(sorted(SETTABLE_KEYS))}"
        )
        return
    else:
        key, value = parts

    if key not in SETTABLE_KEYS:
        await message.answer(
            f"'{key}' isn't remotely settable (see PLAN.md v2 decision log). "
            f"Settable keys: {', '.join(sorted(SETTABLE_KEYS))}"
        )
        return

    if key == "PROJECTS":
        try:
            parse_projects(value)
        except ConfigError as exc:
            await message.answer(f"Rejected, PROJECTS wouldn't parse: {exc}")
            return
    elif key == "WORKDIR_ROOT":
        try:
            validate_workdir_root(value)
        except ConfigError as exc:
            await message.answer(f"Rejected, WORKDIR_ROOT is invalid: {exc}")
            return

    set_key(ENV_PATH, key, value)
    await message.answer(f"Saved {key}. Restarting to apply…")
    await _request_restart(
        bot, dispatcher=dispatcher, restart_state=restart_state, event_update=event_update
    )


async def _request_restart(
    bot: Bot,
    *,
    dispatcher: Dispatcher | None,
    restart_state: RestartState | None,
    event_update: Update | None,
) -> None:
    if restart_state is not None and dispatcher is not None:
        restart_state.requested = True
        restart_state.last_update_id = event_update.update_id if event_update is not None else None
        logger.info(
            "restart requested (update_id=%s); stopping polling", restart_state.last_update_id
        )
        asyncio.create_task(dispatcher.stop_polling())
        return

    logger.info("restarting: re-exec via os.execv")
    await bot.session.close()
    os.execv(sys.executable, [sys.executable, *sys.argv])
