"""Verify os.execv(sys.executable, [sys.executable, *sys.argv]) re-execs in
place (same PID) the way bot/handlers/ops.py's /restart relies on.

Run: uv run python scratch/spike_execv.py
"""

import os
import sys
from pathlib import Path

MARKER = Path(__file__).parent / "_execv_spike_marker"

pid = os.getpid()

if not MARKER.exists():
    MARKER.write_text(str(pid))
    print(f"first run: pid={pid}, execv'ing now")
    os.execv(sys.executable, [sys.executable, *sys.argv])
    print("UNREACHABLE if execv worked")
else:
    original_pid = int(MARKER.read_text())
    MARKER.unlink()
    print(f"post-restart: pid={pid}, original pid={original_pid}")
    if pid == original_pid:
        print("PASS: same PID across execv, exactly what systemd would see as 'no restart'")
    else:
        print("FAIL: PID changed — os.execv did not behave as expected")
        sys.exit(1)
