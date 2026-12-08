"""Check what a denied tool call's ToolResultBlock actually looks like —
need this to fix core/assistant.py's changed_files, which currently
reports a file as "changed" even when the user denied the Write.

Run: PYTHONPATH=. uv run python scratch/spike_denied_tool_result.py
"""

import asyncio
import shutil
from pathlib import Path

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    PermissionResultDeny,
    ToolPermissionContext,
    ToolResultBlock,
    ToolUseBlock,
    UserMessage,
)

SANDBOX = Path(__file__).parent.parent / "workdir_spike_deny_result"


async def always_deny(
    tool_name: str, tool_input: dict[str, object], context: ToolPermissionContext
) -> PermissionResultDeny:
    return PermissionResultDeny(message="Denied by spike test")


async def main() -> None:
    SANDBOX.mkdir(parents=True, exist_ok=True)
    try:
        options = ClaudeAgentOptions(
            cwd=str(SANDBOX),
            tools=["Read", "Write", "Edit"],
            permission_mode="default",
            can_use_tool=always_deny,
            setting_sources=[],
        )
        async with ClaudeSDKClient(options=options) as client:
            await client.query("Create a file named x.txt containing OK, using your Write tool.")
            async for message in client.receive_response():
                if isinstance(message, AssistantMessage):
                    for block in message.content:
                        if isinstance(block, ToolUseBlock):
                            print(f"ToolUseBlock: id={block.id!r} name={block.name!r}")
                elif isinstance(message, UserMessage):
                    content = message.content
                    if isinstance(content, list):
                        for block in content:
                            if isinstance(block, ToolResultBlock):
                                print(
                                    f"ToolResultBlock: tool_use_id={block.tool_use_id!r} "
                                    f"is_error={block.is_error!r} content={block.content!r}"
                                )
                    else:
                        print(f"UserMessage (str content): {content!r}")
    finally:
        shutil.rmtree(SANDBOX, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
