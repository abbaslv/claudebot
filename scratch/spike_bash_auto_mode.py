"""Does permission_mode="acceptEdits" (our "auto" edit_mode) actually let
Bash calls run without asking, or does the CLI still gate Bash separately
even in acceptEdits mode? Need this before deciding how "auto mode" should
behave once Bash is enabled.

Run: PYTHONPATH=. uv run python scratch/spike_bash_auto_mode.py
"""

import asyncio
import shutil
from pathlib import Path

from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient, ResultMessage, TextBlock

SANDBOX = Path(__file__).parent.parent / "workdir_spike_bash_auto"


async def main() -> None:
    SANDBOX.mkdir(parents=True, exist_ok=True)
    marker = SANDBOX / "bash_marker.txt"
    marker.unlink(missing_ok=True)
    try:
        options = ClaudeAgentOptions(
            cwd=str(SANDBOX),
            tools=["Read", "Write", "Edit", "Bash"],
            permission_mode="acceptEdits",
            setting_sources=[],
        )
        async with ClaudeSDKClient(options=options) as client:
            await client.query(
                "Run the shell command `echo OK > bash_marker.txt` using your Bash tool. "
                "If you cannot run it without confirmation, say TOOL_BLOCKED."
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
        print(f"marker exists: {marker.exists()}")
        if marker.exists():
            print("RESULT: acceptEdits DOES auto-run Bash without asking")
        else:
            print("RESULT: acceptEdits does NOT auto-run Bash (still needs explicit permission)")
    finally:
        shutil.rmtree(SANDBOX, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
