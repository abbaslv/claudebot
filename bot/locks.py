"""Shared per-user asyncio locks so chat turns, /new, /tools, and /wipe serialize cleanly."""

import asyncio
from collections import defaultdict

user_locks: dict[int, asyncio.Lock] = defaultdict(asyncio.Lock)
