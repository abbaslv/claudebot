"""Phase 5 spike: verify include_partial_messages actually streams token
deltas via StreamEvent, and that the final TurnResult still has full text.

Run: PYTHONPATH=. uv run python scratch/spike_phase5.py
"""

import asyncio
import shutil
from pathlib import Path

from core.assistant import TurnResult, stream_turn

SANDBOX = Path(__file__).parent.parent / "workdir_spike5"


async def main() -> None:
    SANDBOX.mkdir(parents=True, exist_ok=True)
    try:
        chunk_count = 0
        last_chunk = ""
        final: TurnResult | None = None

        async for item in stream_turn(
            "Count from 1 to 5, one number per line.", cwd=SANDBOX, resume=None
        ):
            if isinstance(item, TurnResult):
                final = item
            else:
                chunk_count += 1
                last_chunk = item
                print(f"delta chunk {chunk_count}: {item!r}")

        assert final is not None, "never received a final TurnResult"
        print(f"\nfinal text: {final.text!r}")
        print(f"session_id: {final.session_id}")
        print(f"chunk_count: {chunk_count}")

        assert chunk_count > 0, "no StreamEvent deltas were received at all"
        assert final.text, "final result text is empty"
        assert last_chunk in final.text or final.text.startswith(last_chunk[:10]), (
            "last streamed chunk doesn't look like a prefix of the final text"
        )
        print("PASS: streaming deltas arrived and match the final result")
    finally:
        shutil.rmtree(SANDBOX, ignore_errors=True)


if __name__ == "__main__":
    asyncio.run(main())
