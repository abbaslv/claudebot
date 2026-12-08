"""Phase 11 spike: verify the can_use_tool bridge before wiring it into the
bot. edit_mode="manual" + a callback that logs what it's asked and either
allows or denies — proves the callback actually fires, what context fields
are populated, and that a Deny genuinely prevents the file write.

Run: PYTHONPATH=. uv run python scratch/spike_can_use_tool.py
"""

import asyncio
import shutil
from pathlib import Path
from typing import Any

from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny, ToolPermissionContext

from core.assistant import run_turn

SANDBOX = Path(__file__).parent.parent / "workdir_spike_can_use_tool"


async def logging_deny(
    tool_name: str, tool_input: dict[str, Any], context: ToolPermissionContext
) -> PermissionResultAllow | PermissionResultDeny:
    print(f"can_use_tool called: tool={tool_name!r} input={tool_input!r}")
    print(f"  context.title={context.title!r}")
    print(f"  context.display_name={context.display_name!r}")
    print(f"  context.description={context.description!r}")
    print(f"  context.tool_use_id={context.tool_use_id!r}")
    return PermissionResultDeny(message="Denied by spike test")


async def logging_allow(
    tool_name: str, tool_input: dict[str, Any], context: ToolPermissionContext
) -> PermissionResultAllow | PermissionResultDeny:
    print(f"can_use_tool called: tool={tool_name!r} input={tool_input!r}")
    return PermissionResultAllow()


async def main() -> None:
    SANDBOX.mkdir(parents=True, exist_ok=True)
    try:
        print("=== test 1: manual mode + deny ===")
        marker = SANDBOX / "deny_marker.txt"
        marker.unlink(missing_ok=True)
        result = await run_turn(
            "Create a file named deny_marker.txt containing OK, using your Write tool.",
            cwd=SANDBOX,
            resume=None,
            edit_mode="manual",
            can_use_tool=logging_deny,
        )
        print(f"reply: {result.text!r}")
        print(f"changed_files: {result.changed_files}")
        assert not marker.exists(), "file should NOT exist — callback denied it"
        print("PASS: deny prevented the write\n")

        print("=== test 2: manual mode + allow ===")
        marker2 = SANDBOX / "allow_marker.txt"
        marker2.unlink(missing_ok=True)
        result2 = await run_turn(
            "Create a file named allow_marker.txt containing OK, using your Write tool.",
            cwd=SANDBOX,
            resume=None,
            edit_mode="manual",
            can_use_tool=logging_allow,
        )
        print(f"reply: {result2.text!r}")
        print(f"changed_files: {result2.changed_files}")
        assert marker2.exists(), "file SHOULD exist — callback allowed it"
        print("PASS: allow let the write through")

        print("\nALL can_use_tool SPIKE TESTS PASSED")
    finally:
        shutil.rmtree(SANDBOX, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
