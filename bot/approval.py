"""Bridges Claude's can_use_tool permission requests (core/assistant.py,
edit_mode="manual") to Telegram: send Allow/Deny buttons, block the turn on
an asyncio.Future until the matching callback_query resolves it or a
timeout denies by default. This is intentionally Telegram-specific — the
core/ package only knows the CanUseTool callback shape, not how it's
answered.
"""

import asyncio
import logging
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from aiogram import Bot, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters.callback_data import CallbackData
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message
from claude_agent_sdk import (
    CanUseTool,
    PermissionResultAllow,
    PermissionResultDeny,
    ToolPermissionContext,
)

from core.assistant import FILE_PATH_TOOLS, resolve_within_cwd

logger = logging.getLogger(__name__)

router = Router(name="approval")

APPROVAL_TIMEOUT_SECONDS = 120.0
# Telegram's plain-text message cap (4096) minus room for our own "Claude
# wants to: " prefix and a little slack.
_PROMPT_MAX_CHARS = 3800


# Keyed by request_id. One user's turns are already serialized
# (bot/handlers/chat.py's per-user lock), so there's never more than one live
# entry per user at a time.
@dataclass(frozen=True)
class _PendingApproval:
    owner_user_id: int
    tool_name: str
    future: asyncio.Future[bool]


_pending: dict[str, _PendingApproval] = {}


class ApprovalCallback(CallbackData, prefix="approval"):
    request_id: str
    decision: Literal["allow", "deny"]


def _describe(tool_name: str, tool_input: dict[str, object], context: ToolPermissionContext) -> str:
    """context.title is the SDK's own full prompt sentence, but it isn't
    always populated (observed None for plain Write calls in
    scratch/spike_can_use_tool.py and spike_phase11_e2e.py) — the fallback
    must never dump raw tool_input: a Write call's input includes the FULL
    file content, which can trivially blow past Telegram's message limit
    and crash the send, aborting the whole turn."""
    if context.title:
        return context.title[:_PROMPT_MAX_CHARS]

    label = context.display_name or tool_name
    file_path = tool_input.get("file_path")
    if isinstance(file_path, str):
        return f"{label} {file_path}"[:_PROMPT_MAX_CHARS]
    command = tool_input.get("command")
    if isinstance(command, str):
        return f"{label}: {command}"[:_PROMPT_MAX_CHARS]
    return label[:_PROMPT_MAX_CHARS]


def _approval_keyboard(request_id: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text="Allow",
                    callback_data=ApprovalCallback(request_id=request_id, decision="allow").pack(),
                ),
                InlineKeyboardButton(
                    text="Deny",
                    callback_data=ApprovalCallback(request_id=request_id, decision="deny").pack(),
                ),
            ]
        ]
    )


def make_can_use_tool(
    bot: Bot,
    chat_id: int,
    *,
    cwd: Path | None = None,
    owner_user_id: int | None = None,
) -> CanUseTool:
    """One of these per turn (closed over chat_id) — pass as
    core.assistant.stream_turn's can_use_tool argument when edit_mode is
    "manual"."""

    async def _can_use_tool(
        tool_name: str, tool_input: dict[str, object], context: ToolPermissionContext
    ) -> PermissionResultAllow | PermissionResultDeny:
        if cwd is not None and tool_name in FILE_PATH_TOOLS:
            file_path = tool_input.get("file_path")
            if not isinstance(file_path, str) or resolve_within_cwd(file_path, cwd) is None:
                logger.warning(
                    "manual mode denied out-of-cwd %s call: %r (cwd=%s)",
                    tool_name,
                    file_path,
                    cwd,
                )
                return PermissionResultDeny(
                    message="Path is outside the allowed project directory."
                )

        request_id = secrets.token_urlsafe(12)

        prompt = _describe(tool_name, tool_input, context)
        future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        effective_owner_id = owner_user_id if owner_user_id is not None else chat_id
        _pending[request_id] = _PendingApproval(
            owner_user_id=effective_owner_id, tool_name=tool_name, future=future
        )

        sent: object = None
        try:
            # parse_mode=None: prompt can be a raw shell command or file path
            # — e.g. "a && b" or "x < y".
            sent = await bot.send_message(
                chat_id,
                f"Claude wants to: {prompt}",
                reply_markup=_approval_keyboard(request_id),
                parse_mode=None,
            )
            try:
                allowed = await asyncio.wait_for(future, timeout=APPROVAL_TIMEOUT_SECONDS)
            except TimeoutError:
                logger.info(
                    "approval audit: user_id=%s request_id=%s tool=%s decision=timeout",
                    effective_owner_id,
                    request_id,
                    tool_name,
                )
                allowed = False
                if isinstance(sent, Message):
                    try:
                        await sent.edit_text(
                            f"Claude wants to: {prompt}\n\nDecision: timed out (denied).",
                            parse_mode=None,
                        )
                    except TelegramAPIError:
                        logger.debug("failed to edit timed-out approval prompt", exc_info=True)
        finally:
            _pending.pop(request_id, None)

        if allowed:
            return PermissionResultAllow()
        return PermissionResultDeny(message="Denied by user (or the request timed out)")

    return _can_use_tool


@router.callback_query(ApprovalCallback.filter())
async def handle_approval_decision(query: CallbackQuery, callback_data: ApprovalCallback) -> None:
    entry = _pending.get(callback_data.request_id)
    if entry is None or entry.future.done():
        await query.answer("This request already expired or was answered.", show_alert=True)
        return
    if query.from_user.id != entry.owner_user_id:
        await query.answer("This approval prompt belongs to another user.", show_alert=True)
        return

    logger.info(
        "approval audit: user_id=%s request_id=%s tool=%s decision=%s",
        query.from_user.id,
        callback_data.request_id,
        entry.tool_name,
        callback_data.decision,
    )
    entry.future.set_result(callback_data.decision == "allow")
    await query.answer(f"{callback_data.decision.capitalize()}ed.")
    if isinstance(query.message, Message):
        # Echoes the original prompt back — same raw-command HTML risk as
        # the send above, so same parse_mode=None override.
        await query.message.edit_text(
            f"{query.message.text}\n\nDecision: {callback_data.decision}.", parse_mode=None
        )
