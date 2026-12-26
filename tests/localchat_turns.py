"""Shared by the Local Chat tests."""
from __future__ import annotations

import asyncio


async def finished(turn: asyncio.Future, seconds: float = 120) -> None:
    """Wait for a turn to end. The time is only there so a hang cannot last forever: git worktrees and disk writes take their
    time on a busy machine. asyncio.wait_for would cancel a slow turn, the chat records that as "Stopped", and the test then
    fails on something that has nothing to do with it (no file, no answer)."""
    done, _ = await asyncio.wait({turn}, timeout=seconds)
    assert done, f"the turn was still running after {seconds:g} s"
    await turn
