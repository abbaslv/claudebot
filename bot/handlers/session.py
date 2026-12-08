"""/new: resets an allowed user's Claude session for their current project,
keeps the underlying files (sandbox or project dir) untouched."""

import aiosqlite
from aiogram import Router
from aiogram.filters import Command
from aiogram.types import Message

from bot.handlers.projects import resolve_active_project
from bot.locks import user_locks
from core import db
from core.config import Config

router = Router(name="session")


@router.message(Command("new"))
async def handle_new(message: Message, conn: aiosqlite.Connection, config: Config) -> None:
    user = message.from_user
    if user is None:
        return

    async with user_locks[user.id]:
        project, removed = await resolve_active_project(
            conn, user.id, config, persist_fallback=True
        )
        await db.reset_session(conn, user.id, project)

    prefix = (
        f"Project '{removed}' is no longer configured — switched to '{project}'.\n"
        if removed is not None
        else ""
    )
    await message.answer(
        f"{prefix}Started a new session for '{project}' — Claude's memory of that conversation is "
        "cleared. Your files there are untouched."
    )
