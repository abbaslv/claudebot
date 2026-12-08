"""Plain-text messages from an allowed user become a Claude Code prompt.

Replies stream live via sendMessageDraft/sendRichMessageDraft (Bot API 9.3 /
10.1) while Claude is generating, then persist via sendRichMessage — with a
plain-text sendMessage fallback if the client/relay rejects rich content
(see PLAN.md Caveats: rich-message client support is only weeks old).
"""

import asyncio
import logging
import time
from collections.abc import Sequence
from contextlib import suppress
from pathlib import Path

import aiosqlite
from aiogram import Bot, Router
from aiogram.exceptions import TelegramAPIError
from aiogram.filters import CommandStart
from aiogram.types import FSInputFile, InputRichMessage, Message
from claude_agent_sdk import CanUseTool

from bot.approval import make_can_use_tool
from bot.handlers.projects import resolve_active_project
from bot.locks import user_locks
from core import db
from core.assistant import TurnResult, resolve_within_cwd, stream_turn
from core.config import Config

logger = logging.getLogger(__name__)

router = Router(name="chat")

_TELEGRAM_MESSAGE_LIMIT = 4096
_DRAFT_MIN_INTERVAL_SECONDS = 1.2
_DRAFT_PLACEHOLDER = "Thinking…"
_DRAFT_KEEPALIVE_SECONDS = 15.0
_DRAFT_TRUNCATION_SUFFIX = "\n…"
_MAX_UPLOAD_FILES = 10
_MAX_UPLOAD_BYTES = 50 * 1024 * 1024
_MAX_CHANGED_DISPLAY = 20

# Backward-compatible module alias for tests; shared lock table lives in bot/locks.py.
_user_locks = user_locks


@router.message(~CommandStart())
async def handle_chat_message(
    message: Message, conn: aiosqlite.Connection, config: Config, bot: Bot
) -> None:
    user = message.from_user
    if user is None:
        return
    if not message.text:
        await message.answer("Only plain text messages are supported right now.")
        return
    stripped = message.text.lstrip()
    if stripped.startswith("/"):
        cmd = stripped.split()[0]
        await message.answer(f"Unknown command {cmd}. Send /help to see available commands.")
        return

    async with _user_locks[user.id]:
        await _handle_locked(message, user.id, message.text, conn=conn, config=config, bot=bot)


async def _handle_locked(
    message: Message,
    telegram_id: int,
    text: str,
    *,
    conn: aiosqlite.Connection,
    config: Config,
    bot: Bot,
) -> None:
    if not config.is_admin(telegram_id):
        record = await db.get_user(conn, telegram_id)
        if record is None or record.status != "allowed":
            if record is None:
                await message.answer(
                    "You need to send /start and wait for admin approval before using this bot."
                )
            elif record.status == "pending":
                await message.answer("Your access request is still pending admin approval.")
            else:
                await message.answer("Your access to this bot has been revoked.")
            return

    cwd, project = await _resolve_project(conn, telegram_id, config, message)

    session = await db.ensure_session(conn, telegram_id, project)
    await db.add_message(conn, telegram_id, "user", text)
    preview = " ".join(text.split())[:40]
    logger.info(
        "message audit: telegram_id=%s project=%s chars=%d preview=%r",
        telegram_id,
        project,
        len(text),
        preview,
    )

    draft_id = message.message_id
    can_use_tool = (
        make_can_use_tool(bot, message.chat.id, cwd=cwd, owner_user_id=telegram_id)
        if session.edit_mode == "manual"
        else None
    )
    try:
        result = await _stream_reply(
            bot=bot,
            chat_id=message.chat.id,
            draft_id=draft_id,
            prompt=text,
            cwd=cwd,
            resume=session.claude_session_id,
            tools=session.tools,
            edit_mode=session.edit_mode,
            can_use_tool=can_use_tool,
            anthropic_api_key=config.anthropic_api_key,
        )
    except Exception:
        logger.exception("Claude turn failed for telegram_id=%s", telegram_id)
        await message.answer(
            "Something went wrong running that — please try again "
            "(or send /new to reset your session)."
        )
        return

    if result.session_id:
        await db.set_claude_session_id(conn, telegram_id, project, result.session_id)
    await db.add_message(conn, telegram_id, "assistant", result.text)

    try:
        await _finalize(
            bot,
            message.chat.id,
            result.text or "(empty response)",
            result.changed_files,
            cwd=cwd,
        )
    except TelegramAPIError:
        logger.exception("failed to send finalized reply for telegram_id=%s", telegram_id)

    if result.changed_files:
        await _send_changed_files(bot, message.chat.id, result.changed_files, cwd)


async def _resolve_project(
    conn: aiosqlite.Connection, telegram_id: int, config: Config, message: Message
) -> tuple[Path, str]:
    """Personal sandbox by default; an admin-configured named project if the
    user /use'd one and it's still in config (a project removed from config
    after being selected falls back to personal and persists the fallback)."""
    project, removed = await resolve_active_project(
        conn, telegram_id, config, persist_fallback=True
    )
    if removed is not None:
        await message.answer(
            f"Project '{removed}' is no longer configured — using your personal sandbox. "
            "Pick a current one with /projects."
        )

    if project != db.PERSONAL_PROJECT:
        return config.projects[project], project

    sandbox_path = config.workdir_root / str(telegram_id)
    sandbox_path.mkdir(parents=True, exist_ok=True)
    return sandbox_path, db.PERSONAL_PROJECT


async def _stream_reply(
    *,
    bot: Bot,
    chat_id: int,
    draft_id: int,
    prompt: str,
    cwd: Path,
    resume: str | None,
    tools: Sequence[str],
    edit_mode: db.EditMode,
    can_use_tool: CanUseTool | None,
    anthropic_api_key: str | None = None,
) -> TurnResult:
    latest_text = _DRAFT_PLACEHOLDER
    last_sent_at = time.monotonic()
    await _try_send_draft(bot, chat_id, draft_id, latest_text)

    async def _keepalive() -> None:
        nonlocal last_sent_at
        while True:
            await asyncio.sleep(_DRAFT_KEEPALIVE_SECONDS)
            if time.monotonic() - last_sent_at >= _DRAFT_KEEPALIVE_SECONDS:
                last_sent_at = time.monotonic()
                await _try_send_draft(bot, chat_id, draft_id, latest_text)

    keepalive_task = asyncio.create_task(_keepalive())
    result: TurnResult | None = None
    try:
        async for item in stream_turn(
            prompt,
            cwd=cwd,
            resume=resume,
            tools=tools,
            edit_mode=edit_mode,
            can_use_tool=can_use_tool,
            anthropic_api_key=anthropic_api_key,
        ):
            if isinstance(item, TurnResult):
                result = item
                break

            latest_text = item
            now = time.monotonic()
            if now - last_sent_at < _DRAFT_MIN_INTERVAL_SECONDS:
                continue
            last_sent_at = now
            await _try_send_draft(bot, chat_id, draft_id, item)
    finally:
        keepalive_task.cancel()
        with suppress(asyncio.CancelledError):
            await keepalive_task

    if result is None:
        raise RuntimeError("stream_turn completed without yielding a TurnResult")
    return result


async def _send_changed_files(
    bot: Bot, chat_id: int, changed_files: tuple[str, ...], cwd: Path
) -> None:
    """Upload each successfully-written file inside ``cwd`` as a Telegram document,
    bounded by count and size caps."""
    uploaded = 0
    skipped_oversize = 0
    skipped_cap = 0

    for file_path in changed_files:
        path = resolve_within_cwd(file_path, cwd)
        if path is None:
            logger.warning("refusing to upload out-of-cwd path %r (cwd=%s)", file_path, cwd)
            continue
        if not path.is_file():
            logger.info("changed file %s no longer exists, skipping upload", file_path)
            continue
        try:
            size = path.stat().st_size
        except OSError:
            continue
        if size > _MAX_UPLOAD_BYTES:
            skipped_oversize += 1
            logger.warning(
                "skipping oversized changed file %s (%d bytes > %d)",
                path,
                size,
                _MAX_UPLOAD_BYTES,
            )
            continue
        if uploaded >= _MAX_UPLOAD_FILES:
            skipped_cap += 1
            continue
        uploaded += 1
        try:
            await bot.send_document(chat_id, FSInputFile(path))
        except TelegramAPIError:
            logger.warning("failed to send changed file %s", file_path, exc_info=True)

    notes: list[str] = []
    if skipped_cap:
        notes.append(f"{skipped_cap} additional file(s) omitted (max {_MAX_UPLOAD_FILES} per turn)")
    if skipped_oversize:
        max_mib = _MAX_UPLOAD_BYTES // (1024 * 1024)
        notes.append(f"{skipped_oversize} file(s) skipped (exceeded {max_mib} MiB limit)")
    if notes:
        try:
            await bot.send_message(chat_id, "Upload note: " + "; ".join(notes) + ".")
        except TelegramAPIError:
            logger.warning("failed to send upload note", exc_info=True)


def _truncate_draft(text: str) -> str:
    if not text:
        return _DRAFT_PLACEHOLDER
    if len(text) <= _TELEGRAM_MESSAGE_LIMIT:
        return text
    limit = _TELEGRAM_MESSAGE_LIMIT - len(_DRAFT_TRUNCATION_SUFFIX)
    return text[:limit] + _DRAFT_TRUNCATION_SUFFIX


async def _try_send_draft(bot: Bot, chat_id: int, draft_id: int, text: str) -> None:
    try:
        await bot.send_rich_message_draft(
            chat_id=chat_id,
            draft_id=draft_id,
            rich_message=InputRichMessage(markdown=_truncate_draft(text)),
        )
    except TelegramAPIError:
        logger.debug("rich draft update failed, skipping this interval", exc_info=True)


def _format_changed_path(raw: str, cwd: Path | None) -> str:
    if cwd is not None:
        resolved = resolve_within_cwd(raw, cwd)
        if resolved is not None:
            display = resolved.relative_to(cwd.resolve()).as_posix() or "."
        else:
            display = Path(raw).name or raw
    else:
        display = raw
    sanitized = display.replace("`", "'")
    return f"`{sanitized}`"


async def _finalize(
    bot: Bot,
    chat_id: int,
    text: str,
    changed_files: tuple[str, ...] = (),
    *,
    cwd: Path | None = None,
) -> None:
    if changed_files:
        shown = [_format_changed_path(p, cwd) for p in changed_files[:_MAX_CHANGED_DISPLAY]]
        extra = len(changed_files) - len(shown)
        summary = ", ".join(shown)
        if extra > 0:
            summary = f"{summary} (+{extra} more)"
        text = f"{text}\n\nChanged: {summary}"

    try:
        await bot.send_rich_message(chat_id=chat_id, rich_message=InputRichMessage(markdown=text))
        return
    except TelegramAPIError:
        logger.warning("sendRichMessage rejected, falling back to plain text", exc_info=True)

    for start in range(0, len(text), _TELEGRAM_MESSAGE_LIMIT):
        # parse_mode=None (not omitted): the bot-wide default is HTML (see
        # bot/app.py), and this fallback carries raw Claude markdown output —
        # unescaped '<'/'&' in a code block would make Telegram reject the
        # send as invalid HTML, defeating the one path meant to always work.
        await bot.send_message(
            chat_id, text[start : start + _TELEGRAM_MESSAGE_LIMIT], parse_mode=None
        )
