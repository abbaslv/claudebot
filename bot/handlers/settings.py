"""/tools and /mode: per (user, current project) tool picker and edit mode.

Network tools (WebFetch/WebSearch) are never offered. Bash is offered but
off by default — unlike Read/Write/Edit it has no cwd boundary (a shell
command isn't a path the CLI can check), see PLAN.md v4 decision log.
"""

from typing import cast

import aiosqlite
from aiogram import Router
from aiogram.filters import Command, CommandObject
from aiogram.filters.callback_data import CallbackData
from aiogram.types import (
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

from bot.handlers.projects import resolve_active_project
from bot.locks import user_locks
from core import db
from core.config import Config

router = Router(name="settings")


class ToolToggleCallback(CallbackData, prefix="tool_toggle"):
    project: str
    tool: db.SelectableTool


def _tools_keyboard(
    enabled: tuple[str, ...], project: str = db.PERSONAL_PROJECT
) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(
            text=f"{'[x]' if tool in enabled else '[ ]'} {tool}",
            callback_data=ToolToggleCallback(project=project, tool=tool).pack(),
        )
        for tool in db.SELECTABLE_TOOLS
    ]
    # Two per row — four buttons in one row renders cramped on mobile.
    rows = [buttons[i : i + 2] for i in range(0, len(buttons), 2)]
    return InlineKeyboardMarkup(inline_keyboard=rows)


@router.message(Command("tools"))
async def handle_tools(message: Message, conn: aiosqlite.Connection, config: Config) -> None:
    user = message.from_user
    if user is None:
        return

    project, removed = await resolve_active_project(conn, user.id, config, persist_fallback=True)
    session = await db.ensure_session(conn, user.id, project)
    prefix = (
        f"Project '{removed}' is no longer configured — switched to '{project}'.\n\n"
        if removed is not None
        else ""
    )
    await message.answer(
        f"{prefix}Tools enabled for '{project}':\n"
        "Bash has no cwd boundary — commands can touch anything this bot's "
        "host user can reach, not just this project's files.",
        reply_markup=_tools_keyboard(session.tools, project),
    )


@router.callback_query(ToolToggleCallback.filter())
async def handle_tool_toggle(
    query: CallbackQuery,
    callback_data: ToolToggleCallback,
    conn: aiosqlite.Connection,
    config: Config,
) -> None:
    user = query.from_user
    project = callback_data.project
    if project != db.PERSONAL_PROJECT and project not in config.projects:
        await query.answer(f"Project '{project}' is no longer configured.", show_alert=True)
        return

    async with user_locks[user.id]:
        session = await db.ensure_session(conn, user.id, project)

        tools = set(session.tools)
        if callback_data.tool in tools:
            tools.discard(callback_data.tool)
        else:
            tools.add(callback_data.tool)
        ordered = tuple(t for t in db.SELECTABLE_TOOLS if t in tools)

        await db.set_session_tools(conn, user.id, project, ordered)

    await query.answer()
    if isinstance(query.message, Message):
        await query.message.edit_reply_markup(reply_markup=_tools_keyboard(ordered, project))


@router.message(Command("mode"))
async def handle_mode(
    message: Message, command: CommandObject, conn: aiosqlite.Connection, config: Config
) -> None:
    user = message.from_user
    if user is None:
        return

    arg = (command.args or "").strip().lower()
    if arg not in ("auto", "manual"):
        await message.answer(
            "Usage: /mode auto|manual\n"
            "auto: edits and enabled tool calls run immediately. "
            "manual: Claude asks (Allow/Deny buttons) before each file change or tool call."
        )
        return

    project, removed = await resolve_active_project(conn, user.id, config, persist_fallback=True)
    await db.ensure_session(conn, user.id, project)
    await db.set_session_edit_mode(conn, user.id, project, cast(db.EditMode, arg))
    prefix = (
        f"Project '{removed}' is no longer configured — switched to '{project}'.\n"
        if removed is not None
        else ""
    )
    await message.answer(f"{prefix}Edit mode for '{project}' set to: {arg}")
