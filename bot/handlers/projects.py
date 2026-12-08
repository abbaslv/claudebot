"""/projects and /use: pick which filesystem target a user's messages hit —
their personal sandbox, or one of the admin-configured named projects."""

import aiosqlite
from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.types import Message

from core import db
from core.config import Config

router = Router(name="projects")


async def resolve_active_project(
    conn: aiosqlite.Connection,
    telegram_id: int,
    config: Config,
    *,
    persist_fallback: bool = True,
) -> tuple[str, str | None]:
    """Return ``(active_project, removed_project_name)``.

    If the user's stored ``current_project`` was removed from ``config.projects``,
    fall back to ``personal`` (and optionally clear the stale DB pointer so
    subsequent turns and settings commands stay consistent).
    """
    record = await db.get_user(conn, telegram_id)
    selected = db.current_project_of(record) if record else db.PERSONAL_PROJECT
    if selected == db.PERSONAL_PROJECT or selected in config.projects:
        return selected, None
    if persist_fallback and record is not None:
        await db.set_current_project(conn, telegram_id, db.PERSONAL_PROJECT)
    return db.PERSONAL_PROJECT, selected


@router.message(Command("projects"))
async def handle_projects(message: Message, conn: aiosqlite.Connection, config: Config) -> None:
    user = message.from_user
    if user is None:
        return

    current, _ = await resolve_active_project(conn, user.id, config, persist_fallback=False)

    lines = [_format_option(db.PERSONAL_PROJECT, current)]
    lines += [_format_option(name, current) for name in sorted(config.projects)]
    await message.answer("\n".join(lines) + "\n\nSwitch with /use <name>.")


def _format_option(name: str, current: str) -> str:
    marker = "* " if name == current else "  "
    return f"{marker}{name}"


@router.message(Command("use"))
async def handle_use(
    message: Message, command: CommandObject, conn: aiosqlite.Connection, config: Config
) -> None:
    user = message.from_user
    if user is None:
        return

    name = (command.args or "").strip()
    valid = {db.PERSONAL_PROJECT, *config.projects.keys()}
    if not name or name not in valid:
        await message.answer(f"Usage: /use <name>. Available: {', '.join(sorted(valid))}")
        return

    await db.set_current_project(conn, user.id, name)
    await message.answer(f"Now using project: {name}")
