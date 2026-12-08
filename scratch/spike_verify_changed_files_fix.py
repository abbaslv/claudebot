"""Live end-to-end verification of the changed_files fix: a manual-mode
Deny must produce an empty changed_files tuple, an Allow must produce a
non-empty one with the actual path.

Run: PYTHONPATH=. uv run python scratch/spike_verify_changed_files_fix.py
"""

import asyncio
import shutil
from pathlib import Path

from claude_agent_sdk import PermissionResultAllow, PermissionResultDeny, ToolPermissionContext

from core.assistant import run_turn

SANDBOX = Path(__file__).parent.parent / "workdir_spike_verify_fix"


async def deny_everything(
    tool_name: str, tool_input: dict[str, object], context: ToolPermissionContext
) -> PermissionResultDeny:
    return PermissionResultDeny(message="no")


async def allow_everything(
    tool_name: str, tool_input: dict[str, object], context: ToolPermissionContext
) -> PermissionResultAllow:
    return PermissionResultAllow()


async def main() -> None:
    SANDBOX.mkdir(parents=True, exist_ok=True)
    try:
        deny_result = await run_turn(
            "Create a file named denied.txt containing OK, using your Write tool.",
            cwd=SANDBOX,
            resume=None,
            edit_mode="manual",
            can_use_tool=deny_everything,
        )
        print(f"deny run: changed_files={deny_result.changed_files}")
        assert deny_result.changed_files == (), "BUG STILL PRESENT: denied write was reported"
        assert not (SANDBOX / "denied.txt").exists()
        print("PASS: denied write correctly absent from changed_files\n")

        allow_result = await run_turn(
            "Create a file named allowed.txt containing OK, using your Write tool.",
            cwd=SANDBOX,
            resume=None,
            edit_mode="manual",
            can_use_tool=allow_everything,
        )
        print(f"allow run: changed_files={allow_result.changed_files}")
        assert allow_result.changed_files, "allowed write should be reported"
        assert (SANDBOX / "allowed.txt").exists()
        print("PASS: allowed write correctly present in changed_files")
    finally:
        shutil.rmtree(SANDBOX, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
