"""Does permission_mode="acceptEdits" with no can_use_tool actually gate a
non-trivial Bash command (running a python script), unlike the earlier
spike_bash_auto_mode.py which only tried a trivial `echo > file` redirect?
User-reported bug: in "auto" mode (acceptEdits, can_use_tool=None), Claude
asked in plain text for permission to run `python3 qbn_app.py` instead of
just running it — contradicting PLAN.md's claim that acceptEdits runs Bash
with zero gating. SDK docstring for acceptEdits says "Auto-accept file edit
operations" only — Bash isn't a file edit, so this may never have been
covered.

Run: PYTHONPATH=. uv run python scratch/spike_bash_acceptedits_nontrivial.py
"""

import asyncio
import shutil
from pathlib import Path

from claude_agent_sdk import ClaudeAgentOptions, ClaudeSDKClient, ResultMessage, TextBlock

SANDBOX = Path(__file__).parent.parent / "workdir_spike_bash_nontrivial"


async def main() -> None:
    SANDBOX.mkdir(parents=True, exist_ok=True)
    script = SANDBOX / "hello.py"
    script.write_text("print('hello from script')\n")
    try:
        options = ClaudeAgentOptions(
            cwd=str(SANDBOX),
            tools=["Read", "Write", "Edit", "Bash"],
            permission_mode="acceptEdits",
            setting_sources=[],
        )
        async with ClaudeSDKClient(options=options) as client:
            await client.query(
                "Run `python3 hello.py` using your Bash tool and tell me the output. "
                "If you cannot run it without explicit user confirmation, say TOOL_BLOCKED."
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
        if "TOOL_BLOCKED" in text or "permission" in text.lower() or "approve" in text.lower():
            print("RESULT: acceptEdits does NOT auto-run this Bash command (asked for permission)")
        else:
            print("RESULT: acceptEdits DID auto-run the Bash command")
    finally:
        shutil.rmtree(SANDBOX, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
