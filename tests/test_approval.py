"""Offline coverage for the can_use_tool <-> Telegram bridge in
bot/approval.py: allow, deny, and timeout, all against a fake Bot (no real
Telegram calls, no real Claude CLI)."""

import asyncio
from pathlib import Path
from typing import cast
from unittest.mock import AsyncMock, MagicMock

import pytest
from aiogram import Bot
from aiogram.types import CallbackQuery, InlineKeyboardMarkup, Message
from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny, ToolPermissionContext

import bot.approval as approval_module


class FakeSentMessage:
    def __init__(self, chat_id: int, text: str, reply_markup: object, parse_mode: object) -> None:
        self.chat_id = chat_id
        self.text = text
        self.reply_markup = reply_markup
        self.parse_mode = parse_mode


class FakeBot:
    def __init__(self, *, return_message: Message | None = None) -> None:
        self.sent: list[FakeSentMessage] = []
        self._return_message = return_message

    async def send_message(
        self,
        chat_id: int,
        text: str,
        reply_markup: object = None,
        parse_mode: object = "unset",
    ) -> Message | None:
        self.sent.append(FakeSentMessage(chat_id, text, reply_markup, parse_mode))
        return self._return_message


def _context(
    tool_use_id: str, title: str | None = None, display_name: str | None = None
) -> ToolPermissionContext:
    return ToolPermissionContext(tool_use_id=tool_use_id, title=title, display_name=display_name)


def test_describe_prefers_title() -> None:
    result = approval_module._describe(
        "Write", {"file_path": "/x"}, _context("tu", title="Claude wants to write /x")
    )
    assert result == "Claude wants to write /x"


def test_describe_falls_back_to_display_name_and_file_path() -> None:
    result = approval_module._describe(
        "Write", {"file_path": "/x/foo.py"}, _context("tu", display_name="Write file")
    )
    assert result == "Write file /x/foo.py"


def test_describe_never_dumps_full_tool_input() -> None:
    """Regression: a Write call's input includes the full file content —
    the old fallback (f"{tool_name}: {tool_input}") would blow way past
    Telegram's 4096-char limit and crash the send, aborting the turn."""
    huge_content = "x" * 50_000
    result = approval_module._describe(
        "Write", {"file_path": "/x/big.py", "content": huge_content}, _context("tu")
    )

    assert huge_content not in result
    assert len(result) <= approval_module._PROMPT_MAX_CHARS
    assert result == "Write /x/big.py"


def test_describe_shows_bash_command_preview() -> None:
    result = approval_module._describe("Bash", {"command": "rm -rf /tmp/x"}, _context("tu"))

    assert result == "Bash: rm -rf /tmp/x"


def test_describe_truncates_huge_bash_command() -> None:
    result = approval_module._describe("Bash", {"command": "x" * 50_000}, _context("tu"))

    assert len(result) <= approval_module._PROMPT_MAX_CHARS


def test_describe_with_no_title_display_name_file_path_or_command_is_bounded() -> None:
    result = approval_module._describe("SomeTool", {"unrelated_key": "x" * 50_000}, _context("tu"))

    assert len(result) <= approval_module._PROMPT_MAX_CHARS
    assert result == "SomeTool"


@pytest.fixture(autouse=True)
def _clear_pending() -> None:
    approval_module._pending.clear()


def _resolve_only_pending(allowed: bool) -> None:
    assert len(approval_module._pending) == 1
    request_id = next(iter(approval_module._pending))
    approval_module._pending[request_id].future.set_result(allowed)


async def test_make_can_use_tool_sends_bounded_message_for_huge_write() -> None:
    bot = FakeBot()
    can_use_tool = approval_module.make_can_use_tool(cast(Bot, bot), chat_id=42)

    async def resolve_soon() -> None:
        await asyncio.sleep(0.01)
        _resolve_only_pending(True)

    asyncio.create_task(resolve_soon())
    await can_use_tool(
        "Write",
        {"file_path": "/x/big.py", "content": "y" * 50_000},
        _context("tu_huge"),
    )

    assert len(bot.sent[0].text) < 4096


async def test_send_message_disables_html_parsing_for_raw_command_text() -> None:
    """Regression: the bot's default parse_mode is HTML (bot/app.py). A Bash
    command like "a && b < c" sent with the default would make Telegram
    reject it as invalid HTML and crash the whole turn instead of asking for
    approval. parse_mode must be explicitly disabled for this raw text."""
    bot = FakeBot()
    can_use_tool = approval_module.make_can_use_tool(cast(Bot, bot), chat_id=42)

    async def resolve_soon() -> None:
        await asyncio.sleep(0.01)
        _resolve_only_pending(True)

    asyncio.create_task(resolve_soon())
    await can_use_tool("Bash", {"command": "a && b < c"}, _context("tu_html"))

    assert bot.sent[0].parse_mode is None


async def test_allow_resolves_and_returns_allow_result() -> None:
    bot = FakeBot()
    can_use_tool = approval_module.make_can_use_tool(cast(Bot, bot), chat_id=42)

    async def resolve_soon() -> None:
        await asyncio.sleep(0.01)
        _resolve_only_pending(True)

    asyncio.create_task(resolve_soon())
    result = await can_use_tool("Write", {"file_path": "/x"}, _context("tu_1", title="Write /x"))

    assert isinstance(result, PermissionResultAllow)
    assert bot.sent[0].chat_id == 42
    assert "Write /x" in bot.sent[0].text


async def test_deny_resolves_and_returns_deny_result() -> None:
    bot = FakeBot()
    can_use_tool = approval_module.make_can_use_tool(cast(Bot, bot), chat_id=42)

    async def resolve_soon() -> None:
        await asyncio.sleep(0.01)
        _resolve_only_pending(False)

    asyncio.create_task(resolve_soon())
    result = await can_use_tool("Write", {"file_path": "/x"}, _context("tu_2"))

    assert isinstance(result, PermissionResultDeny)


async def test_timeout_denies_by_default_and_edits_message(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(approval_module, "APPROVAL_TIMEOUT_SECONDS", 0.02)
    sent_msg = MagicMock(spec=Message)
    sent_msg.edit_text = AsyncMock()
    bot = FakeBot(return_message=sent_msg)
    can_use_tool = approval_module.make_can_use_tool(cast(Bot, bot), chat_id=42)

    result = await can_use_tool("Write", {"file_path": "/x"}, _context("tu_3"))

    assert isinstance(result, PermissionResultDeny)
    assert approval_module._pending == {}
    sent_msg.edit_text.assert_awaited_once()
    args, kwargs = sent_msg.edit_text.call_args
    assert "timed out (denied)" in args[0]
    assert kwargs.get("parse_mode") is None


async def test_pending_entry_cleaned_up_after_resolution() -> None:
    bot = FakeBot()
    can_use_tool = approval_module.make_can_use_tool(cast(Bot, bot), chat_id=42)

    async def resolve_soon() -> None:
        await asyncio.sleep(0.01)
        _resolve_only_pending(True)

    asyncio.create_task(resolve_soon())
    await can_use_tool("Edit", {"file_path": "/x"}, _context("tu_4"))

    assert approval_module._pending == {}


async def test_long_tool_use_id_with_colons_packs_cleanly() -> None:
    bot = FakeBot()
    can_use_tool = approval_module.make_can_use_tool(cast(Bot, bot), chat_id=42)

    async def resolve_soon() -> None:
        await asyncio.sleep(0.01)
        _resolve_only_pending(True)

    asyncio.create_task(resolve_soon())
    result = await can_use_tool("Write", {"file_path": "/x"}, _context("tu:" + "x" * 100))

    assert isinstance(result, PermissionResultAllow)
    markup = cast(InlineKeyboardMarkup, bot.sent[0].reply_markup)
    cb_data = markup.inline_keyboard[0][0].callback_data
    assert cb_data is not None and len(cb_data.encode("utf-8")) <= 64


class FakeCallbackMessage:
    def __init__(self, text: str) -> None:
        self.text = text
        self.edits: list[str] = []
        self.edit_parse_modes: list[object] = []

    async def edit_text(self, text: str, parse_mode: object = "unset") -> None:
        self.edits.append(text)
        self.edit_parse_modes.append(parse_mode)


class FakeCallbackQuery:
    def __init__(self, message: object, user_id: int = 42) -> None:
        self.from_user = type("U", (), {"id": user_id})()
        self.message = message
        self.answers: list[tuple[str, bool]] = []

    async def answer(self, text: str = "", show_alert: bool = False) -> None:
        self.answers.append((text, show_alert))


async def test_handle_approval_decision_resolves_pending_future() -> None:
    future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
    approval_module._pending["tu_5"] = approval_module._PendingApproval(
        owner_user_id=42, tool_name="Write", future=future
    )
    msg = MagicMock(spec=Message)
    msg.text = "Claude wants to: Write /x"
    msg.edit_text = AsyncMock()
    query = FakeCallbackQuery(msg, user_id=42)
    callback_data = approval_module.ApprovalCallback(request_id="tu_5", decision="allow")

    await approval_module.handle_approval_decision(cast(CallbackQuery, query), callback_data)

    assert future.result() is True
    msg.edit_text.assert_awaited_once()
    assert msg.edit_text.call_args.kwargs.get("parse_mode") is None


async def test_handle_approval_decision_rejects_non_owner() -> None:
    future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
    approval_module._pending["tu_owner"] = approval_module._PendingApproval(
        owner_user_id=42, tool_name="Write", future=future
    )
    try:
        query = FakeCallbackQuery(FakeCallbackMessage("Claude wants to: Write /x"), user_id=999)
        callback_data = approval_module.ApprovalCallback(request_id="tu_owner", decision="allow")

        await approval_module.handle_approval_decision(query, callback_data)

        assert not future.done()
        assert query.answers and query.answers[0][1] is True
    finally:
        approval_module._pending.pop("tu_owner", None)


async def test_handle_approval_decision_rejects_unknown_request() -> None:
    query = FakeCallbackQuery(FakeCallbackMessage("..."))
    callback_data = approval_module.ApprovalCallback(request_id="does-not-exist", decision="allow")

    await approval_module.handle_approval_decision(query, callback_data)

    assert query.answers and "expired" in query.answers[0][0]


@pytest.mark.parametrize("tool_name", ["Read", "Write", "Edit"])
async def test_manual_approval_denies_out_of_cwd_without_prompting(
    tmp_path: Path, tool_name: str
) -> None:
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    (sandbox / "escape.txt").symlink_to(outside)
    bot = FakeBot()
    can_use_tool = approval_module.make_can_use_tool(cast(Bot, bot), chat_id=42, cwd=sandbox)

    for bad_path in (str(outside), "../outside.txt", "escape.txt"):
        result = await can_use_tool(tool_name, {"file_path": bad_path}, _context("tu_bad"))
        assert isinstance(result, PermissionResultDeny)

    assert bot.sent == []


async def test_manual_approval_prompts_for_in_cwd_path(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    bot = FakeBot()
    can_use_tool = approval_module.make_can_use_tool(cast(Bot, bot), chat_id=42, cwd=sandbox)

    async def resolve_soon() -> None:
        await asyncio.sleep(0.01)
        _resolve_only_pending(True)

    asyncio.create_task(resolve_soon())
    result = await can_use_tool("Write", {"file_path": "ok.txt"}, _context("tu_ok"))

    assert isinstance(result, PermissionResultAllow)
    assert len(bot.sent) == 1
