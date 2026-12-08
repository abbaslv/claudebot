"""/wipe: deletes the calling user's stored messages, sessions, and personal sandbox."""

import asyncio
import logging
import shutil
from typing import Literal

import aiosqlite
from aiogram import Router
from aiogram.filters import Command
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from bot.locks import user_locks
from core import db
from core.config import Config

logger = logging.getLogger(__name__)

router = Router(name="wipe")


class WipeConfirmCallback(CallbackData, prefix="wipe"):
    action: Literal["confirm", "cancel"]
    owner_id: int


def _wipe_keyboard(owner_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Confirm wipe",
                    callback_data=WipeConfirmCallback(action="confirm", owner_id=owner_id).pack(),
                ),
                InlineKeyboardButton(
                    text="Cancel",
                    callback_data=WipeConfirmCallback(action="cancel", owner_id=owner_id).pack(),
                ),
            ]
        ]
    )


@router.message(Command("wipe"))
async def handle_wipe(message: Message) -> None:
    user = message.from_user
    if user is None:
        return
    await message.answer(
        "This will permanently delete your stored chat history, Claude session IDs, "
        "and personal sandbox files. Shared named projects are not deleted.\n\n"
        "Are you sure?",
        reply_markup=_wipe_keyboard(user.id),
    )


@router.callback_query(WipeConfirmCallback.filter())
async def handle_wipe_confirm(
    query: CallbackQuery,
    callback_data: WipeConfirmCallback,
    conn: aiosqlite.Connection,
    config: Config,
) -> None:
    user = query.from_user
    if user.id != callback_data.owner_id:
        await query.answer("This confirmation belongs to another user.", show_alert=True)
        return

    if callback_data.action == "cancel":
        await query.answer("Cancelled.")
        if isinstance(query.message, Message):
            await query.message.edit_text("Wipe cancelled.")
        return

    async with user_locks[user.id]:
        deleted_messages, deleted_sessions = await db.wipe_user_data(conn, user.id)
        root = config.workdir_root.resolve()
        sandbox = (root / str(user.id)).resolve()
        if sandbox != root and sandbox.is_relative_to(root):
            await asyncio.to_thread(shutil.rmtree, sandbox, True)

    logger.info(
        "user wiped data: telegram_id=%s deleted_messages=%d deleted_sessions=%d",
        user.id,
        deleted_messages,
        deleted_sessions,
    )
    await query.answer("Wiped.")
    if isinstance(query.message, Message):
        await query.message.edit_text(
            f"Wiped {deleted_messages} message(s), {deleted_sessions} session(s), "
            "and your personal sandbox."
        )
