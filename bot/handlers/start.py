"""/start and /help: registers the user (pending, unless admin) and notifies admins."""

import logging
import time

import aiosqlite
from aiogram import Bot, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandStart
from aiogram.types import Message

from bot.handlers.projects import resolve_active_project
from bot.keyboards import admin_decision_keyboard
from core import db
from core.config import Config

logger = logging.getLogger(__name__)

router = Router(name="start")

# A pending/denied user can resend /start any number of times (it's their
# only unblocked command), but a still-pending user shouldn't be able to
# spam every admin with a fresh approval request each time. Single process,
# so in-memory is enough — see PLAN.md's single-bot-process assumption.
_NOTIFY_COOLDOWN_SECONDS = 300.0
_last_notified_at: dict[int, float] = {}
_PRIVACY_NOTICE = "Note: Messages you send here are forwarded to Anthropic's Claude API."


@router.message(CommandStart())
async def handle_start(
    message: Message, conn: aiosqlite.Connection, config: Config, bot: Bot
) -> None:
    user = message.from_user
    if user is None:
        return

    record = await db.upsert_pending_user(
        conn, user.id, user.username, is_admin=config.is_admin(user.id)
    )

    if record.status == "allowed":
        summary = await _settings_summary(conn, record, config)
        await message.answer(
            "You're approved. Send a message to start chatting with Claude.\n\n"
            f"{summary}\n{_PRIVACY_NOTICE}"
        )
        return

    if record.status == "denied":
        await message.answer("Your access to this bot has been denied.")
        return

    await message.answer(
        f"Access request sent. You'll be notified once an admin responds.\n\n{_PRIVACY_NOTICE}"
    )
    if _should_notify(user.id):
        notified = await _notify_admins(bot, config, user.id, user.username)
        if notified > 0:
            _last_notified_at[user.id] = time.monotonic()


@router.message(Command("help"))
async def handle_help(message: Message, config: Config) -> None:
    user = message.from_user
    if user is None:
        return

    lines = [
        "Available commands:",
        "/start — show status and current settings",
        "/help — show this help message",
        "/new — start a fresh Claude session for the current project",
        "/projects — list available projects",
        "/use <name> — switch active project (or personal)",
        "/tools — toggle enabled tools for the active project",
        "/mode auto|manual — set approval mode for the active project",
        "/wipe — delete your stored chat history, sessions, and personal sandbox",
    ]
    if config.is_admin(user.id):
        lines.extend(
            [
                "",
                "Admin commands:",
                "/users [pending|allowed|denied] — list users",
                "/allow <telegram_id> — approve user",
                "/revoke <telegram_id> — revoke user access",
                "/deny <telegram_id> — deny user access",
                "/set <key> <value> — update WORKDIR_ROOT or PROJECTS and restart",
                "/restart — restart the bot process",
            ]
        )
    await message.answer("\n".join(lines))


async def _settings_summary(conn: aiosqlite.Connection, record: db.User, config: Config) -> str:
    """Reads the existing session row for the user's current project without
    creating one — /start must have no side effects on a user who hasn't
    chatted yet."""
    project, _ = await resolve_active_project(
        conn, record.telegram_id, config, persist_fallback=False
    )
    session = await db.get_session(conn, record.telegram_id, project)
    tools = ", ".join(session.tools) if session is not None else ", ".join(db.DEFAULT_TOOLS)
    edit_mode = session.edit_mode if session is not None else "auto"
    return f"Project: {project} | Tools: {tools or 'none'} | Mode: {edit_mode}"


def _should_notify(telegram_id: int) -> bool:
    last = _last_notified_at.get(telegram_id)
    if last is None:
        return True
    return (time.monotonic() - last) >= _NOTIFY_COOLDOWN_SECONDS


async def _notify_admins(bot: Bot, config: Config, telegram_id: int, username: str | None) -> int:
    who = f"@{username}" if username else str(telegram_id)
    text = f"Access request from {who} (id {telegram_id})."
    keyboard = admin_decision_keyboard(telegram_id)
    sent = 0
    for admin_id in config.admin_ids:
        try:
            await bot.send_message(admin_id, text, reply_markup=keyboard)
            sent += 1
        except TelegramAPIError:
            logger.warning("could not notify admin_id=%s for user_id=%s", admin_id, telegram_id)
    return sent
