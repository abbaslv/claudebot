"""Verify the fix: attaching a can_use_tool callback that unconditionally
allows, alongside permission_mode="acceptEdits", lets a non-trivial Bash
command run without a round trip — while still matching "auto mode runs
enabled tools immediately" semantics. Per the SDK's own docstring,
can_use_tool isn't invoked for tool calls permission_mode already covers
(Write/Edit under acceptEdits), so this should only ever fire for Bash.

Run: PYTHONPATH=. uv run python scratch/spike_bash_auto_allow_fix.py
"""

import asyncio
import shutil
from pathlib import Path

from claude_agent_sdk import (
    ClaudeAgentOptions,
    ClaudeSDKClient,
    PermissionResultAllow,
    ResultMessage,
    TextBlock,
    ToolPermissionContext,
)

SANDBOX = Path(__file__).parent.parent / "workdir_spike_bash_auto_allow_fix"

calls: list[str] = []


async def _auto_allow(
    tool_name: str, tool_input: dict[str, object], context: ToolPermissionContext
) -> PermissionResultAllow:
    calls.append(tool_name)
    return PermissionResultAllow()


async def main() -> None:
    SANDBOX.mkdir(parents=True, exist_ok=True)
    script = SANDBOX / "hello.py"
    script.write_text("print('hello from script')\n")
    try:
        options = ClaudeAgentOptions(
            cwd=str(SANDBOX),
            tools=["Read", "Write", "Edit", "Bash"],
            permission_mode="acceptEdits",
            can_use_tool=_auto_allow,
            setting_sources=[],
        )
        async with ClaudeSDKClient(options=options) as client:
            await client.query(
                "Run `python3 hello.py` using your Bash tool and tell me the output."
            )
            text = ""
            async for message in client.receive_response():
                if hasattr(message, "content"):
                    for block in getattr(message, "content", []):
                        if isinstance(block, TextBlock):
                            text += block.text
                if isinstance(message, ResultMessage):
                    print(f"is_error={message.is_error}")
                    print(f"permission_denials={message.permission_denials}")

        print(f"reply: {text!r}")
        print(f"can_use_tool was invoked for: {calls}")
        if "hello from script" in text and calls == ["Bash"]:
            print("RESULT: fix works — Bash ran via auto-allow, Write/Edit still skip the callback")
        else:
            print("RESULT: unexpected — inspect calls/text above")
    finally:
        shutil.rmtree(SANDBOX, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
