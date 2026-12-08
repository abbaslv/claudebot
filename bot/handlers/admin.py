"""Admin-only handlers: approve/deny via inline buttons, plus /revoke, /deny,
/users for direct-by-id access ops."""

import logging
from typing import cast

import aiosqlite
from aiogram import Bot, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import Command, CommandObject
from aiogram.types import CallbackQuery, Message

from bot.keyboards import AdminDecisionCallback
from core import db
from core.config import Config

logger = logging.getLogger(__name__)

router = Router(name="admin")


async def _notify(bot: Bot, telegram_id: int, text: str) -> None:
    try:
        await bot.send_message(telegram_id, text)
    except TelegramAPIError:
        logger.warning("could not notify telegram_id=%s (blocked bot?)", telegram_id)


def _parse_target_id(args: str | None) -> int | None:
    if args is None:
        return None
    raw = args.strip()
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value > 0 else None


_TELEGRAM_MESSAGE_LIMIT = 4096


def _chunk_lines(lines: list[str], limit: int = _TELEGRAM_MESSAGE_LIMIT) -> list[str]:
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for line in lines:
        added = len(line) + (1 if current else 0)
        if current and current_len + added > limit:
            chunks.append("\n".join(current))
            current = [line]
            current_len = len(line)
        else:
            current.append(line)
            current_len += added
    if current:
        chunks.append("\n".join(current))
    return chunks


@router.callback_query(AdminDecisionCallback.filter())
async def handle_admin_decision(
    query: CallbackQuery,
    callback_data: AdminDecisionCallback,
    conn: aiosqlite.Connection,
    config: Config,
    bot: Bot,
) -> None:
    admin = query.from_user
    if not config.is_admin(admin.id):
        await query.answer("Admins only.", show_alert=True)
        return

    existing = await db.get_user(conn, callback_data.telegram_id)
    if existing is None:
        await query.answer("User not found.", show_alert=True)
        return
    if existing.status != "pending":
        await query.answer(
            f"Already {existing.status}. Use /allow or /revoke to change.",
            show_alert=True,
        )
        if isinstance(query.message, Message):
            await query.message.edit_text(
                f"{query.message.text}\n\nAlready decided ({existing.status})."
            )
        return

    status: db.UserStatus = "allowed" if callback_data.action == "allow" else "denied"
    await db.set_user_status(conn, callback_data.telegram_id, status)
    logger.info(
        "admin audit: admin_id=%s target_id=%s status=%s via=callback",
        admin.id,
        callback_data.telegram_id,
        status,
    )

    await query.answer(f"User {callback_data.telegram_id} {status}.")
    if isinstance(query.message, Message):
        await query.message.edit_text(
            f"{query.message.text}\n\nDecision: {status} by @{admin.username or admin.id}."
        )

    if status == "allowed":
        await _notify(
            bot,
            callback_data.telegram_id,
            "You're approved. Send a message to start chatting with Claude.",
        )
    else:
        await _notify(bot, callback_data.telegram_id, "Your access request was denied.")


@router.message(Command("allow"))
async def handle_allow(
    message: Message, command: CommandObject, conn: aiosqlite.Connection, config: Config, bot: Bot
) -> None:
    admin = message.from_user
    if admin is None:
        return
    if not config.is_admin(admin.id):
        await message.answer("Admins only.")
        return

    target_id = _parse_target_id(command.args)
    if target_id is None:
        await message.answer("Usage: /allow <telegram_id>")
        return

    if not await db.set_user_status(conn, target_id, "allowed"):
        await message.answer(f"No user found with id {target_id}.")
        return
    logger.info(
        "admin audit: admin_id=%s target_id=%s status=allowed via=command", admin.id, target_id
    )
    await message.answer(f"Allowed access for {target_id}.")
    await _notify(bot, target_id, "You're approved. Send a message to start chatting with Claude.")


@router.message(Command("revoke"))
async def handle_revoke(
    message: Message, command: CommandObject, conn: aiosqlite.Connection, config: Config, bot: Bot
) -> None:
    admin = message.from_user
    if admin is None:
        return
    if not config.is_admin(admin.id):
        await message.answer("Admins only.")
        return

    target_id = _parse_target_id(command.args)
    if target_id is None:
        await message.answer("Usage: /revoke <telegram_id>")
        return

    if not await db.set_user_status(conn, target_id, "denied"):
        await message.answer(f"No user found with id {target_id}.")
        return
    logger.info(
        "admin audit: admin_id=%s target_id=%s status=denied via=revoke", admin.id, target_id
    )
    await message.answer(f"Revoked access for {target_id}.")
    await _notify(bot, target_id, "Your access to this bot has been revoked.")


@router.message(Command("deny"))
async def handle_deny(
    message: Message, command: CommandObject, conn: aiosqlite.Connection, config: Config, bot: Bot
) -> None:
    admin = message.from_user
    if admin is None:
        return
    if not config.is_admin(admin.id):
        await message.answer("Admins only.")
        return

    target_id = _parse_target_id(command.args)
    if target_id is None:
        await message.answer("Usage: /deny <telegram_id>")
        return

    if not await db.set_user_status(conn, target_id, "denied"):
        await message.answer(f"No user found with id {target_id}.")
        return
    logger.info("admin audit: admin_id=%s target_id=%s status=denied via=deny", admin.id, target_id)
    await message.answer(f"Denied access for {target_id}.")
    await _notify(bot, target_id, "Your access request was denied.")


@router.message(Command("users"))
async def handle_list_users(
    message: Message, command: CommandObject, conn: aiosqlite.Connection, config: Config
) -> None:
    admin = message.from_user
    if admin is None:
        return
    if not config.is_admin(admin.id):
        await message.answer("Admins only.")
        return

    status_arg = (command.args or "").strip().lower()
    status: db.UserStatus | None = None
    if status_arg:
        if status_arg not in ("pending", "allowed", "denied"):
            await message.answer("Usage: /users [pending|allowed|denied]")
            return
        status = cast(db.UserStatus, status_arg)

    users = await db.list_users(conn, status=status)
    if not users:
        await message.answer("No users.")
        return

    lines = [f"{u.telegram_id} @{u.username or '?'} — {u.status}" for u in users]
    for chunk in _chunk_lines(lines):
        await message.answer(chunk)
