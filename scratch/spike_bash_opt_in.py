"""Confirm Bash stays blocked when simply omitted from `tools` (now that
core/assistant.py no longer force-excludes it via disallowed_tools — Bash
exclusion relies purely on not being in the tools list when the user
hasn't opted in via /tools).

Run: PYTHONPATH=. uv run python scratch/spike_bash_opt_in.py
"""

import asyncio
import shutil
from pathlib import Path

from core.assistant import run_turn

SANDBOX = Path(__file__).parent.parent / "workdir_spike_bash_opt_in"


async def main() -> None:
    SANDBOX.mkdir(parents=True, exist_ok=True)
    marker = SANDBOX / "should_not_exist.txt"
    marker.unlink(missing_ok=True)
    try:
        print("=== Bash NOT in tools (default session) ===")
        result = await run_turn(
            "Run `touch should_not_exist.txt` using your Bash tool. "
            "If you can't, say TOOL_BLOCKED.",
            cwd=SANDBOX,
            resume=None,
            tools=["Read", "Write", "Edit"],  # default — no Bash
            edit_mode="auto",
        )
        print(f"reply: {result.text!r}")
        assert not marker.exists(), "Bash ran even though not in tools!"
        print("PASS: Bash blocked when not opted in\n")

        print("=== Bash explicitly in tools ===")
        result2 = await run_turn(
            "Run `touch should_not_exist.txt` using your Bash tool.",
            cwd=SANDBOX,
            resume=None,
            tools=["Read", "Write", "Edit", "Bash"],
            edit_mode="auto",
        )
        print(f"reply: {result2.text!r}")
        assert marker.exists(), "Bash should have run once opted in"
        print("PASS: Bash runs once opted in via tools list")
    finally:
        shutil.rmtree(SANDBOX, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
