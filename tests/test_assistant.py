"""Offline tests for message accumulation. Does not spawn the Claude CLI —
that behavior (resume, tool restriction) is proven by scratch/spike_phase1.py
against the real SDK; this only tests our own parsing of its message stream."""

import os
from pathlib import Path
from typing import Any

import pytest
from claude_agent_sdk import (
    AssistantMessage,
    Message,
    ResultMessage,
    TextBlock,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

from core.assistant import (
    _accumulate,
    _auto_allow,
    _extract_text_delta,
    _files_changed_since,
    _make_cwd_guard_hook,
    _options,
    _snapshot_mtimes,
    resolve_within_cwd,
)


def _result(session_id: str = "sess-1", is_error: bool = False) -> ResultMessage:
    return ResultMessage(
        subtype="success",
        duration_ms=1,
        duration_api_ms=1,
        is_error=is_error,
        num_turns=1,
        session_id=session_id,
    )


def test_accumulates_text_across_multiple_assistant_messages() -> None:
    messages: list[Message] = [
        AssistantMessage(content=[TextBlock(text="Hello.")], model="claude"),
        AssistantMessage(content=[TextBlock(text="World.")], model="claude"),
        _result(session_id="sess-42"),
    ]

    result = _accumulate(messages)

    assert result.text == "Hello.\n\nWorld."
    assert result.session_id == "sess-42"
    assert result.is_error is False


def test_error_with_no_text_gets_a_message() -> None:
    messages: list[Message] = [_result(session_id="sess-1", is_error=True)]

    result = _accumulate(messages)

    assert result.is_error is True
    assert result.text == "Claude Code returned an error for this turn."


def test_no_result_message_leaves_session_id_empty() -> None:
    messages: list[Message] = [
        AssistantMessage(content=[TextBlock(text="partial")], model="claude")
    ]

    result = _accumulate(messages)

    assert result.text == "partial"
    assert result.session_id == ""


def test_successful_write_is_reported_as_changed() -> None:
    messages: list[Message] = [
        AssistantMessage(
            content=[ToolUseBlock(id="tu_1", name="Write", input={"file_path": "/x/foo.py"})],
            model="claude",
        ),
        UserMessage(content=[ToolResultBlock(tool_use_id="tu_1", is_error=False)]),
        _result(),
    ]

    result = _accumulate(messages)

    assert result.changed_files == ("/x/foo.py",)


def test_denied_write_is_not_reported_as_changed() -> None:
    """Regression: a manual-mode Deny must never show up in "Changed: ...".
    Verified against the real SDK in scratch/spike_denied_tool_result.py —
    a denied call comes back as ToolResultBlock(is_error=True)."""
    messages: list[Message] = [
        AssistantMessage(
            content=[ToolUseBlock(id="tu_1", name="Write", input={"file_path": "/x/foo.py"})],
            model="claude",
        ),
        UserMessage(content=[ToolResultBlock(tool_use_id="tu_1", is_error=True, content="Denied")]),
        _result(),
    ]

    result = _accumulate(messages)

    assert result.changed_files == ()


def test_mixed_success_and_denied_writes() -> None:
    messages: list[Message] = [
        AssistantMessage(
            content=[
                ToolUseBlock(id="tu_1", name="Write", input={"file_path": "/x/ok.py"}),
                ToolUseBlock(id="tu_2", name="Edit", input={"file_path": "/x/denied.py"}),
            ],
            model="claude",
        ),
        UserMessage(
            content=[
                ToolResultBlock(tool_use_id="tu_1", is_error=False),
                ToolResultBlock(tool_use_id="tu_2", is_error=True, content="Denied"),
            ]
        ),
        _result(),
    ]

    result = _accumulate(messages)

    assert result.changed_files == ("/x/ok.py",)


def test_non_file_tools_are_never_reported_as_changed() -> None:
    messages: list[Message] = [
        AssistantMessage(
            content=[ToolUseBlock(id="tu_1", name="Read", input={"file_path": "/x/foo.py"})],
            model="claude",
        ),
        UserMessage(content=[ToolResultBlock(tool_use_id="tu_1", is_error=False)]),
        _result(),
    ]

    result = _accumulate(messages)

    assert result.changed_files == ()


def test_string_user_message_content_does_not_crash() -> None:
    messages: list[Message] = [
        AssistantMessage(
            content=[ToolUseBlock(id="tu_1", name="Write", input={"file_path": "/x/foo.py"})],
            model="claude",
        ),
        UserMessage(content="plain string content, not a block list"),
        _result(),
    ]

    result = _accumulate(messages)

    assert result.changed_files == ()


def test_duplicate_writes_to_same_file_are_deduplicated() -> None:
    messages: list[Message] = [
        AssistantMessage(
            content=[
                ToolUseBlock(id="tu_1", name="Write", input={"file_path": "/x/foo.py"}),
                ToolUseBlock(id="tu_2", name="Edit", input={"file_path": "/x/foo.py"}),
                ToolUseBlock(id="tu_3", name="Write", input={"file_path": "/x/bar.py"}),
            ],
            model="claude",
        ),
        UserMessage(
            content=[
                ToolResultBlock(tool_use_id="tu_1", is_error=False),
                ToolResultBlock(tool_use_id="tu_2", is_error=False),
                ToolResultBlock(tool_use_id="tu_3", is_error=False),
            ]
        ),
        _result(),
    ]

    result = _accumulate(messages)

    assert result.changed_files == ("/x/foo.py", "/x/bar.py")


def test_unconfirmed_tool_use_is_not_reported_as_changed() -> None:
    messages: list[Message] = [
        AssistantMessage(
            content=[
                ToolUseBlock(id="tu_1", name="Write", input={"file_path": "/x/unconfirmed.py"})
            ],
            model="claude",
        ),
        _result(),
    ]

    result = _accumulate(messages)

    assert result.changed_files == ()


def test_snapshot_and_diff_detects_new_file(tmp_path: Path) -> None:
    (tmp_path / "existing.txt").write_text("a")

    before = _snapshot_mtimes(tmp_path)
    assert before is not None

    (tmp_path / "new.txt").write_text("b")
    changed = _files_changed_since(tmp_path, before)

    assert changed == (str(tmp_path / "new.txt"),)


def test_snapshot_and_diff_detects_modified_file(tmp_path: Path) -> None:
    target = tmp_path / "existing.txt"
    target.write_text("a")

    before = _snapshot_mtimes(tmp_path)
    assert before is not None

    # Force a strictly-later mtime regardless of filesystem timestamp
    # resolution (some filesystems only have ~1s granularity).
    os.utime(target, (target.stat().st_atime, target.stat().st_mtime + 1))
    changed = _files_changed_since(tmp_path, before)

    assert changed == (str(target),)


def test_snapshot_and_diff_reports_nothing_when_untouched(tmp_path: Path) -> None:
    (tmp_path / "existing.txt").write_text("a")

    before = _snapshot_mtimes(tmp_path)
    assert before is not None
    changed = _files_changed_since(tmp_path, before)

    assert changed == ()


def test_snapshot_skips_when_over_the_scan_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import core.assistant as assistant_module

    monkeypatch.setattr(assistant_module, "_MAX_SCAN_FILES", 2)
    for i in range(3):
        (tmp_path / f"f{i}.txt").write_text("x")

    assert _snapshot_mtimes(tmp_path) is None


def test_snapshot_ignores_cache_and_vcs_dirs(tmp_path: Path) -> None:
    for d in (".git", "__pycache__", ".venv", "node_modules"):
        sub = tmp_path / d
        sub.mkdir()
        (sub / "ignored.txt").write_text("before")

    before = _snapshot_mtimes(tmp_path)
    assert before == {}

    (tmp_path / ".git" / "new_obj").write_text("x")
    (tmp_path / "node_modules" / "pkg.js").write_text("x")
    (tmp_path / "real.txt").write_text("ok")

    changed = _files_changed_since(tmp_path, before)
    assert changed == (str(tmp_path / "real.txt"),)


def test_snapshot_detects_same_mtime_size_change(tmp_path: Path) -> None:
    target = tmp_path / "same_tick.txt"
    target.write_text("a")
    st = target.stat()

    before = _snapshot_mtimes(tmp_path)
    assert before is not None

    target.write_text("longer content")
    os.utime(target, ns=(st.st_atime_ns, st.st_mtime_ns))

    changed = _files_changed_since(tmp_path, before)
    assert changed == (str(target),)


def test_extract_text_delta_from_content_block_delta() -> None:
    event: dict[str, Any] = {
        "type": "content_block_delta",
        "delta": {"type": "text_delta", "text": "hi"},
    }
    assert _extract_text_delta(event) == "hi"


def test_extract_text_delta_ignores_non_text_delta() -> None:
    event: dict[str, Any] = {
        "type": "content_block_delta",
        "delta": {"type": "input_json_delta", "partial_json": "{}"},
    }
    assert _extract_text_delta(event) is None


def test_extract_text_delta_ignores_other_event_types() -> None:
    assert _extract_text_delta({"type": "message_start"}) is None
    assert _extract_text_delta({"type": "content_block_start", "delta": None}) is None


async def test_auto_allow_grants_immediately() -> None:
    from claude_agent_sdk import PermissionResultAllow, ToolPermissionContext

    result = await _auto_allow("Bash", {"command": "ls"}, ToolPermissionContext(tool_use_id="tu"))

    assert isinstance(result, PermissionResultAllow)


@pytest.mark.parametrize("tool_name", ["Read", "Write", "Edit", "WebFetch"])
async def test_auto_allow_denies_non_bash_tools(tool_name: str) -> None:
    from claude_agent_sdk import PermissionResultDeny, ToolPermissionContext

    result = await _auto_allow(
        tool_name, {"file_path": "/etc/passwd"}, ToolPermissionContext(tool_use_id="tu")
    )

    assert isinstance(result, PermissionResultDeny)


def test_auto_mode_always_attaches_a_can_use_tool() -> None:
    """Regression: acceptEdits only auto-accepts file EDIT operations, not
    Bash (verified live in scratch/spike_bash_acceptedits_nontrivial.py —
    permission_denials showed the CLI denying a real Bash command with no
    can_use_tool set). "auto" mode must still attach a callback so Bash
    calls (which acceptEdits doesn't cover) have something to answer them,
    instead of the model silently getting denied and asking the user in
    plain text with no way to grant it."""
    options = _options(
        cwd=Path("/tmp"),
        resume=None,
        streaming=False,
        tools=["Read", "Write", "Edit", "Bash"],
        edit_mode="auto",
        can_use_tool=None,
    )

    assert options.can_use_tool is _auto_allow


def test_auto_mode_without_bash_leaves_can_use_tool_none() -> None:
    options = _options(
        cwd=Path("/tmp"),
        resume=None,
        streaming=False,
        tools=["Read", "Write", "Edit"],
        edit_mode="auto",
        can_use_tool=None,
    )

    assert options.can_use_tool is None


def test_manual_mode_uses_the_caller_supplied_can_use_tool() -> None:
    async def custom(tool_name: str, tool_input: dict[str, object], context: object) -> object:
        raise NotImplementedError

    options = _options(
        cwd=Path("/tmp"),
        resume=None,
        streaming=False,
        tools=["Read", "Write", "Edit"],
        edit_mode="manual",
        can_use_tool=custom,  # type: ignore[arg-type]
    )

    assert options.can_use_tool is custom


def test_resolve_within_cwd_accepts_inside_and_rejects_escape(tmp_path: Path) -> None:
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    symlink = sandbox / "escape.txt"
    symlink.symlink_to(outside)

    assert resolve_within_cwd("a.txt", sandbox) == (sandbox / "a.txt").resolve()
    assert (
        resolve_within_cwd(str(sandbox / "sub" / "b.txt"), sandbox)
        == (sandbox / "sub" / "b.txt").resolve()
    )
    assert resolve_within_cwd("../outside.txt", sandbox) is None
    assert resolve_within_cwd(str(outside), sandbox) is None
    assert resolve_within_cwd("escape.txt", sandbox) is None
    assert resolve_within_cwd("", sandbox) is None


@pytest.mark.parametrize("tool_name", ["Read", "Write", "Edit"])
async def test_cwd_guard_hook_denies_out_of_cwd_file_tools(tmp_path: Path, tool_name: str) -> None:
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    outside = tmp_path / "outside.txt"
    outside.write_text("secret")
    (sandbox / "link.txt").symlink_to(outside)
    guard = _make_cwd_guard_hook(sandbox)

    for bad_path in (str(outside), "../outside.txt", "link.txt", ""):
        res = await guard(
            {
                "hook_event_name": "PreToolUse",
                "session_id": "s",
                "transcript_path": "/tmp/t",
                "cwd": str(sandbox),
                "tool_name": tool_name,
                "tool_input": {"file_path": bad_path},
                "tool_use_id": "tu_1",
            },
            "tu_1",
            {"signal": None},
        )
        hook_out = res.get("hookSpecificOutput")
        assert isinstance(hook_out, dict)
        assert hook_out.get("permissionDecision") == "deny"

    missing_res = await guard(
        {
            "hook_event_name": "PreToolUse",
            "session_id": "s",
            "transcript_path": "/tmp/t",
            "cwd": str(sandbox),
            "tool_name": tool_name,
            "tool_input": {},
            "tool_use_id": "tu_2",
        },
        "tu_2",
        {"signal": None},
    )
    missing_out = missing_res.get("hookSpecificOutput")
    assert isinstance(missing_out, dict)
    assert missing_out.get("permissionDecision") == "deny"

    ok_res = await guard(
        {
            "hook_event_name": "PreToolUse",
            "session_id": "s",
            "transcript_path": "/tmp/t",
            "cwd": str(sandbox),
            "tool_name": tool_name,
            "tool_input": {"file_path": "inside.txt"},
            "tool_use_id": "tu_3",
        },
        "tu_3",
        {"signal": None},
    )
    assert ok_res == {}


async def test_cwd_guard_hook_ignores_bash(tmp_path: Path) -> None:
    guard = _make_cwd_guard_hook(tmp_path)
    res = await guard(
        {
            "hook_event_name": "PreToolUse",
            "session_id": "s",
            "transcript_path": "/tmp/t",
            "cwd": str(tmp_path),
            "tool_name": "Bash",
            "tool_input": {"command": "ls"},
            "tool_use_id": "tu_1",
        },
        "tu_1",
        {"signal": None},
    )
    assert res == {}


def test_options_scrubs_bot_secrets_from_subprocess_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", "secret-token")
    monkeypatch.setenv("ADMIN_IDS", "12345")

    options = _options(
        cwd=Path("/tmp"),
        resume=None,
        streaming=False,
        tools=["Read"],
        edit_mode="auto",
        can_use_tool=None,
    )

    assert options.env["BOT_TOKEN"] == ""
    assert options.env["ADMIN_IDS"] == ""
    assert options.strict_mcp_config is True


def test_accumulate_logs_permission_denials(caplog: pytest.LogCaptureFixture) -> None:
    res = ResultMessage(
        subtype="success",
        duration_ms=1,
        duration_api_ms=1,
        is_error=False,
        num_turns=1,
        session_id="sess-denial",
        permission_denials=[{"tool": "Bash"}],
    )
    with caplog.at_level("INFO", logger="core.assistant"):
        _accumulate([res])

    assert any("permission denial" in rec.message for rec in caplog.records)


async def test_stream_turn_yields_deltas_skips_buffering_stream_events_and_merges_bash_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import core.assistant as assistant_module
    from core.assistant import TurnResult, stream_turn

    class FakeClient:
        def __init__(self, options: object) -> None:
            self.options = options

        async def __aenter__(self) -> FakeClient:
            return self

        async def __aexit__(self, *args: object) -> None:
            pass

        async def query(self, prompt: str) -> None:
            (tmp_path / "created_by_bash.txt").write_text("hi")

        async def receive_response(self) -> AsyncIterator[Message]:
            from claude_agent_sdk import StreamEvent

            yield StreamEvent(
                uuid="1",
                session_id="s1",
                event={
                    "type": "content_block_delta",
                    "delta": {"type": "text_delta", "text": "Hi"},
                },
            )
            yield AssistantMessage(content=[TextBlock(text="Hi")], model="claude")
            yield _result(session_id="s1")

    from collections.abc import AsyncIterator

    monkeypatch.setattr(assistant_module, "ClaudeSDKClient", FakeClient)

    items: list[str | TurnResult] = []
    async for item in stream_turn("go", cwd=tmp_path, resume=None, tools=["Read", "Bash"]):
        items.append(item)

    assert items[0] == "Hi"
    assert isinstance(items[1], TurnResult)
    assert items[1].text == "Hi"
    assert items[1].changed_files == (str(tmp_path / "created_by_bash.txt"),)
