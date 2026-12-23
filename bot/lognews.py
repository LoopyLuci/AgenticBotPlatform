"""Log a standing problem when it starts and when it changes, not on every retry.

A retry loop that logs the same line each time buries everything else: one optional unit that could not start wrote 217
warnings, and the training-environment notice 195. `if lognews.news("unit:video", why): logger.warning(...)` is True for a
reason not seen last time under that key, and again once an hour, so a problem that lasts stays visible.
"""
from __future__ import annotations

import threading
import time

AGAIN_S = 3600.0
_lock = threading.Lock()
_last: dict[str, tuple[str, float]] = {}


def news(key: str, text: object, again_s: float = AGAIN_S) -> bool:
    now, text = time.monotonic(), str(text)
    with _lock:
        before = _last.get(key)
        if before is not None and before[0] == text and now - before[1] < again_s:
            return False
        _last[key] = (text, now)
        return True


def over(key: str) -> None:
    """The problem ended: the next one is news even if it reads the same."""
    with _lock:
        _last.pop(key, None)
