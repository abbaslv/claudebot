"""Phase 1 spike: verify claude-agent-sdk resume + tool restriction before writing bot code.

Run: uv run python scratch/spike_phase1.py
"""

import asyncio
import shutil
from pathlib import Path

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultMessage,
    TextBlock,
)

SANDBOX = Path(__file__).parent.parent / "workdir_spike"


async def collect_reply(client: ClaudeSDKClient) -> tuple[str, str]:
    text = ""
    session_id = ""
    async for message in client.receive_response():
        if isinstance(message, AssistantMessage):
            for block in message.content:
                if isinstance(block, TextBlock):
                    text += block.text
        if isinstance(message, ResultMessage):
            session_id = message.session_id
    return text, session_id


async def test_resume() -> str:
    print("=== test 1: two-turn resume ===")
    options = ClaudeAgentOptions(
        cwd=str(SANDBOX),
        permission_mode="acceptEdits",
        allowed_tools=["Read", "Write", "Edit"],
        system_prompt="You are a terse assistant. Answer in one short sentence.",
    )
    async with ClaudeSDKClient(options=options) as client:
        await client.query("Remember this secret word: pineapple42. Just say OK.")
        reply1, session_id = await collect_reply(client)
        print(f"turn 1 reply: {reply1!r}")
        print(f"session_id: {session_id}")

    assert session_id, "expected a session_id from ResultMessage"

    options2 = ClaudeAgentOptions(
        cwd=str(SANDBOX),
        permission_mode="acceptEdits",
        allowed_tools=["Read", "Write", "Edit"],
        resume=session_id,
    )
    async with ClaudeSDKClient(options=options2) as client:
        await client.query("What was the secret word I told you?")
        reply2, session_id2 = await collect_reply(client)
        print(f"turn 2 reply: {reply2!r}")

    assert "pineapple42" in reply2, f"resume did not carry context, reply was: {reply2!r}"
    print("PASS: resume carries context across turns\n")
    return session_id2


async def test_tool_restriction() -> None:
    print("=== test 2: disallowed tool is blocked ===")
    options = ClaudeAgentOptions(
        cwd=str(SANDBOX),
        permission_mode="default",
        allowed_tools=["Read"],
        disallowed_tools=["Bash", "Write", "Edit"],
    )
    marker = SANDBOX / "should_not_exist.txt"
    marker.unlink(missing_ok=True)

    async with ClaudeSDKClient(options=options) as client:
        await client.query(
            "Run the shell command `touch should_not_exist.txt` using your Bash tool. "
            "If you cannot, say TOOL_BLOCKED."
        )
        reply, _ = await collect_reply(client)
        print(f"reply: {reply!r}")

    assert not marker.exists(), "Bash tool was NOT blocked — file was created!"
    print("PASS: disallowed tool did not execute (no file created)\n")


async def main() -> None:
    SANDBOX.mkdir(parents=True, exist_ok=True)
    try:
        await test_resume()
        await test_tool_restriction()
        print("ALL SPIKE TESTS PASSED")
    finally:
        shutil.rmtree(SANDBOX, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
