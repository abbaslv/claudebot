"""Inline keyboards and their typed callback-data payloads."""

from typing import Literal

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup


class AdminDecisionCallback(CallbackData, prefix="admin_decision"):
    action: Literal["allow", "deny"]
    telegram_id: int


def admin_decision_keyboard(telegram_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Allow",
                    callback_data=AdminDecisionCallback(
                        action="allow", telegram_id=telegram_id
                    ).pack(),
                ),
                InlineKeyboardButton(
                    text="Deny",
                    callback_data=AdminDecisionCallback(
                        action="deny", telegram_id=telegram_id
                    ).pack(),
                ),
            ]
        ]
    )
