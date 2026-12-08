"""Claude Code wrapper: one turn in, one reply out. No Telegram imports here.

Tool availability is restricted via `tools` (the hard boundary — see
ClaudeAgentOptions docs: `allowed_tools` only skips the approval prompt, it
does not remove a tool from what the model can call); `disallowed_tools`
keeps network tools off regardless of what `tools` contains. Bash is NOT
disallowed here — it's opt-in via the `/tools` picker (core/db.py's
SELECTABLE_TOOLS), off by default.

`edit_mode="auto"` maps to permission_mode="acceptEdits"; `edit_mode="manual"`
maps to permission_mode="default" plus a caller-supplied `can_use_tool`
(the Telegram Allow/Deny bridge lives in bot/approval.py — this module only
knows the callback shape). acceptEdits' docstring says "auto-accept file
EDIT operations" — that's Write/Edit only, not Bash. An earlier spike
(scratch/spike_bash_auto_mode.py) tested only a trivial `echo > file`
redirect and wrongly concluded acceptEdits ran Bash with zero gating; a
follow-up spike with a real command (scratch/spike_bash_acceptedits_nontrivial.py)
showed the CLI actually denies it (`permission_denials=[...]`) since nothing
can answer a prompt with no TTY and no callback — the model then just tells
the user in plain text that it needs permission, with no way to grant it.
Fix (scratch/spike_bash_auto_allow_fix.py, verified live): always attach a
can_use_tool in "auto" mode too — `_auto_allow` below. Per the SDK's own
docs, the callback is never invoked for calls permission_mode already
covers, so it only ever fires for Bash; Write/Edit still go through
acceptEdits' own cwd-boundary check untouched.
"""

import asyncio
import logging
import os
from collections.abc import AsyncIterator, Iterable, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal

from claude_agent_sdk import (
    AssistantMessage,
    CanUseTool,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    HookCallback,
    HookContext,
    HookInput,
    HookJSONOutput,
    HookMatcher,
    Message,
    PermissionResultAllow,
    PermissionResultDeny,
    ResultMessage,
    StreamEvent,
    TextBlock,
    ToolPermissionContext,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

from core.db import DEFAULT_TOOLS as _DB_DEFAULT_TOOLS

logger = logging.getLogger(__name__)

DEFAULT_TOOLS = list(_DB_DEFAULT_TOOLS)
DISALLOWED_TOOLS = ["WebFetch", "WebSearch"]
FILE_PATH_TOOLS: frozenset[str] = frozenset({"Read", "Write", "Edit"})
_FILE_CHANGE_TOOLS = {"Write", "Edit"}
_SCRUBBED_ENV_KEYS = ("BOT_TOKEN", "ADMIN_IDS")
_IGNORED_SCAN_DIRS = frozenset(
    {
        ".git",
        "__pycache__",
        ".venv",
        "venv",
        "node_modules",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
    }
)

# Bash has no file_path in its tool_input for _accumulate to track (it's
# just {"command": "..."}), so a file a Bash command creates/edits is
# otherwise invisible. Fall back to an mtime scan of cwd — but only when
# Bash is actually enabled for the turn, so the common (no-Bash) path pays
# no filesystem-walk cost. Capped so an admin pointing a named project at
# a huge directory can't make every turn slow.
_MAX_SCAN_FILES = 20_000

EditMode = Literal["auto", "manual"]


@dataclass(frozen=True)
class TurnResult:
    text: str
    session_id: str
    is_error: bool
    changed_files: tuple[str, ...]


def _accumulate(messages: Iterable[Message]) -> TurnResult:
    text_segments: list[str] = []
    session_id = ""
    is_error = False
    # tool_use_id -> file_path for every Write/Edit call attempted; a call
    # only counts as a real change once its matching ToolResultBlock shows
    # up without is_error — a denied, failed, or unconfirmed call must never
    # appear in the final changed_files list.
    attempted: dict[str, str] = {}
    succeeded_ids: set[str] = set()
    for message in messages:
        if isinstance(message, AssistantMessage):
            msg_text = ""
            for block in message.content:
                if isinstance(block, TextBlock):
                    msg_text += block.text
                elif isinstance(block, ToolUseBlock) and block.name in _FILE_CHANGE_TOOLS:
                    file_path = block.input.get("file_path")
                    if isinstance(file_path, str):
                        attempted[block.id] = file_path
            if msg_text:
                text_segments.append(msg_text)
        elif isinstance(message, UserMessage):
            content = message.content
            if isinstance(content, list):
                for block in content:
                    if isinstance(block, ToolResultBlock) and not block.is_error:
                        succeeded_ids.add(block.tool_use_id)
        elif isinstance(message, ResultMessage):
            session_id = message.session_id
            is_error = message.is_error
            if message.permission_denials:
                logger.info(
                    "turn finished with %d permission denial(s) (session_id=%s): %r",
                    len(message.permission_denials),
                    session_id,
                    message.permission_denials,
                )

    text = "\n\n".join(text_segments)
    changed_files = tuple(
        dict.fromkeys(
            path for tool_use_id, path in attempted.items() if tool_use_id in succeeded_ids
        )
    )

    if not text and is_error:
        text = "Claude Code returned an error for this turn."
    return TurnResult(
        text=text, session_id=session_id, is_error=is_error, changed_files=changed_files
    )


def _snapshot_mtimes(cwd: Path) -> dict[Path, tuple[int, int]] | None:
    """None means "don't trust this snapshot" (too many files, or the walk
    failed) — callers must skip the bash-file-detection step entirely
    rather than comparing against a partial/truncated snapshot."""
    try:
        snapshot: dict[Path, tuple[int, int]] = {}
        for dirpath, dirnames, filenames in os.walk(cwd, topdown=True, followlinks=False):
            dirnames[:] = [d for d in dirnames if d not in _IGNORED_SCAN_DIRS]
            base = Path(dirpath)
            for name in filenames:
                if len(snapshot) >= _MAX_SCAN_FILES:
                    logger.warning(
                        "cwd %s has >%d files, skipping bash file-change scan",
                        cwd,
                        _MAX_SCAN_FILES,
                    )
                    return None
                path = base / name
                if path.is_symlink():
                    continue
                try:
                    st = path.stat()
                except OSError:
                    continue
                snapshot[path] = (st.st_mtime_ns, st.st_size)
        return snapshot
    except OSError:
        logger.warning("failed to scan %s for bash file changes", cwd, exc_info=True)
        return None


def _files_changed_since(cwd: Path, before: dict[Path, tuple[int, int]]) -> tuple[str, ...]:
    changed: list[str] = []
    try:
        for dirpath, dirnames, filenames in os.walk(cwd, topdown=True, followlinks=False):
            dirnames[:] = [d for d in dirnames if d not in _IGNORED_SCAN_DIRS]
            base = Path(dirpath)
            for name in filenames:
                if len(changed) >= _MAX_SCAN_FILES:
                    return tuple(sorted(changed))
                path = base / name
                if path.is_symlink():
                    continue
                try:
                    st = path.stat()
                except OSError:
                    continue
                sig = (st.st_mtime_ns, st.st_size)
                if path not in before or sig != before[path]:
                    changed.append(str(path))
    except OSError:
        logger.warning("failed to re-scan %s for bash file changes", cwd, exc_info=True)
    return tuple(sorted(changed))


def _extract_text_delta(event: dict[str, Any]) -> str | None:
    if event.get("type") != "content_block_delta":
        return None
    delta = event.get("delta")
    if not isinstance(delta, dict) or delta.get("type") != "text_delta":
        return None
    text = delta.get("text")
    return text if isinstance(text, str) else None


def resolve_within_cwd(file_path: str | Path, cwd: Path) -> Path | None:
    """Resolve ``file_path`` against ``cwd`` and return it iff it stays inside ``cwd``."""
    raw = str(file_path)
    if not raw.strip():
        return None
    try:
        root = cwd.resolve()
        candidate = (root / raw).resolve()
    except OSError:
        return None
    return candidate if candidate.is_relative_to(root) else None


def _make_cwd_guard_hook(cwd: Path) -> HookCallback:
    async def _guard(
        hook_input: HookInput,
        tool_use_id: str | None,
        context: HookContext,
    ) -> HookJSONOutput:
        if hook_input["hook_event_name"] != "PreToolUse":
            return {}
        tool_name = hook_input["tool_name"]
        if tool_name not in FILE_PATH_TOOLS:
            return {}
        file_path = hook_input["tool_input"].get("file_path")
        if not isinstance(file_path, str) or resolve_within_cwd(file_path, cwd) is None:
            logger.warning("blocked out-of-cwd %s call: %r (cwd=%s)", tool_name, file_path, cwd)
            return {
                "hookSpecificOutput": {
                    "hookEventName": "PreToolUse",
                    "permissionDecision": "deny",
                    "permissionDecisionReason": "Path is outside the allowed project directory.",
                }
            }
        return {}

    return _guard


async def _auto_allow(
    tool_name: str, tool_input: dict[str, object], context: ToolPermissionContext
) -> PermissionResultAllow | PermissionResultDeny:
    """edit_mode="auto" callback. Only attached when Bash is enabled and only
    grants Bash calls; any other tool escalated here is denied fail-closed."""
    if tool_name == "Bash":
        return PermissionResultAllow()
    logger.warning("_auto_allow denied unexpected tool %s", tool_name)
    return PermissionResultDeny(message=f"Tool {tool_name} requires permission outside auto mode.")


def _options(
    *,
    cwd: Path,
    resume: str | None,
    streaming: bool,
    tools: Sequence[str],
    edit_mode: EditMode,
    can_use_tool: CanUseTool | None,
    anthropic_api_key: str | None = None,
) -> ClaudeAgentOptions:
    effective_can_use_tool: CanUseTool | None
    if edit_mode == "manual":
        effective_can_use_tool = can_use_tool
    elif "Bash" in tools:
        effective_can_use_tool = _auto_allow
    else:
        effective_can_use_tool = None

    scrubbed_env: dict[str, str] = {}
    for key in _SCRUBBED_ENV_KEYS:
        if key in os.environ:
            scrubbed_env[key] = ""
    if anthropic_api_key and "ANTHROPIC_API_KEY" not in os.environ:
        scrubbed_env["ANTHROPIC_API_KEY"] = anthropic_api_key

    return ClaudeAgentOptions(
        cwd=str(cwd),
        tools=list(tools),
        disallowed_tools=DISALLOWED_TOOLS,
        permission_mode="acceptEdits" if edit_mode == "auto" else "default",
        can_use_tool=effective_can_use_tool,
        hooks={
            "PreToolUse": [
                HookMatcher(matcher="Read|Write|Edit", hooks=[_make_cwd_guard_hook(cwd)])
            ]
        },
        env=scrubbed_env,
        resume=resume,
        include_partial_messages=streaming,
        # Isolate from the host operator's own ~/.claude/settings.json,
        # project CLAUDE.md, hooks, and MCP configs — those must never leak into
        # a bot user's reply. See PLAN.md Security §Controls (sandbox isolation).
        setting_sources=[],
        strict_mcp_config=True,
    )


async def stream_turn(
    prompt: str,
    *,
    cwd: Path,
    resume: str | None,
    tools: Sequence[str] = DEFAULT_TOOLS,
    edit_mode: EditMode = "auto",
    can_use_tool: CanUseTool | None = None,
    anthropic_api_key: str | None = None,
) -> AsyncIterator[str | TurnResult]:
    """Yield the accumulated reply text after each token delta, then a final
    TurnResult once the ResultMessage arrives."""
    options = _options(
        cwd=cwd,
        resume=resume,
        streaming=True,
        tools=tools,
        edit_mode=edit_mode,
        can_use_tool=can_use_tool,
        anthropic_api_key=anthropic_api_key,
    )

    before_snapshot = await asyncio.to_thread(_snapshot_mtimes, cwd) if "Bash" in tools else None

    messages: list[Message] = []
    accumulated = ""
    async with ClaudeSDKClient(options=options) as client:
        await client.query(prompt)
        async for message in client.receive_response():
            if isinstance(message, StreamEvent):
                delta = _extract_text_delta(message.event)
                if delta:
                    accumulated += delta
                    yield accumulated
                continue
            messages.append(message)

    result = _accumulate(messages)
    if before_snapshot is not None:
        bash_files = await asyncio.to_thread(_files_changed_since, cwd, before_snapshot)
        if bash_files:
            merged = dict.fromkeys((*result.changed_files, *bash_files))
            result = replace(result, changed_files=tuple(merged))
    yield result


async def run_turn(
    prompt: str,
    *,
    cwd: Path,
    resume: str | None,
    tools: Sequence[str] = DEFAULT_TOOLS,
    edit_mode: EditMode = "auto",
    can_use_tool: CanUseTool | None = None,
    anthropic_api_key: str | None = None,
) -> TurnResult:
    """Non-streaming convenience wrapper over stream_turn."""
    result: TurnResult | None = None
    async for chunk in stream_turn(
        prompt,
        cwd=cwd,
        resume=resume,
        tools=tools,
        edit_mode=edit_mode,
        can_use_tool=can_use_tool,
        anthropic_api_key=anthropic_api_key,
    ):
        if isinstance(chunk, TurnResult):
            result = chunk
    if result is None:
        raise RuntimeError("stream_turn completed without yielding a TurnResult")
    return result
