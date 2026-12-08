"""Access gate: blocks every update from a non-allowed user.

Registered as an outer middleware on Dispatcher.update, so it runs before
routing to any specific handler — a single choke point instead of a
per-handler check that's easy to forget on a new command.
"""

from collections.abc import Awaitable, Callable
from typing import Any

import aiosqlite
from aiogram import BaseMiddleware
from aiogram.types import Chat, Message, TelegramObject, Update, User

from core import db
from core.config import Config

# /start is exempt: it's the only handler allowed to run for a user who
# isn't 'allowed' yet, since it's what creates the pending row in the first
# place and reports status back to the user.
_EXEMPT_COMMAND = "/start"


class AccessMiddleware(BaseMiddleware):
    def __init__(self, conn: aiosqlite.Connection, config: Config) -> None:
        self._conn = conn
        self._config = config

    async def __call__(
        self,
        handler: Callable[[TelegramObject, dict[str, Any]], Awaitable[Any]],
        event: TelegramObject,
        data: dict[str, Any],
    ) -> Any:
        if not isinstance(event, Update):
            return None

        user: User | None = data.get("event_from_user")
        if user is None:
            return None

        chat = _extract_chat(event, data)
        if chat is None or chat.type != "private":
            return None

        if event.message is not None and _is_start_command(event.message):
            return await handler(event, data)

        if self._config.is_admin(user.id):
            await db.upsert_pending_user(self._conn, user.id, user.username, is_admin=True)
            return await handler(event, data)

        record = await db.get_user(self._conn, user.id)
        if record is None or record.status != "allowed":
            await _reject(event, record)
            return None

        return await handler(event, data)


def _extract_chat(event: Update, data: dict[str, Any]) -> Chat | None:
    chat = data.get("event_chat")
    if isinstance(chat, Chat):
        return chat
    if event.message is not None:
        return event.message.chat
    if event.callback_query is not None and event.callback_query.message is not None:
        return event.callback_query.message.chat
    return None


def _is_start_command(message: Message) -> bool:
    parts = (message.text or "").split()
    return bool(parts) and parts[0].split("@")[0] == _EXEMPT_COMMAND


async def _reject(event: Update, record: db.User | None) -> None:
    if record is None:
        text = "You need to send /start and wait for admin approval before using this bot."
    elif record.status == "pending":
        text = "Your access request is still pending admin approval."
    else:
        text = "Your access to this bot has been denied."

    if event.message is not None:
        await event.message.answer(text)
    elif event.callback_query is not None:
        await event.callback_query.answer(text, show_alert=True)
