"""Hold a running heavy process still while the hardware guard says pause, and let it go on after."""
from __future__ import annotations

import threading
import time
from typing import Callable, Optional

from bot.hwguard import governor


def follow(kind: str, pid: int, *, every_s: float = 10.0, stop: Optional[threading.Event] = None,
           on_change: Callable[[bool, list], None] = lambda paused, reasons: None) -> float:
    """Suspends process `pid` while the verdict is pause (and `kind` is governed), resumes it after. Returns when the process has
    ended or `stop` is set, never leaving it suspended; the answer is how many seconds it was held. on_change(paused, reasons)
    is told of every change."""
    import psutil

    stop = stop or threading.Event()
    held, since = 0.0, None
    try:
        proc = psutil.Process(pid)
    except psutil.Error:
        return held
    try:
        while not stop.is_set() and proc.is_running() and proc.status() != psutil.STATUS_ZOMBIE:
            cfg = governor.settings()
            v = governor.verdict(max_age_s=30)
            pause = bool(cfg.get("enabled", True) and cfg["govern"].get(kind, True) and v["level"] == governor.PAUSE)
            if pause and since is None:
                proc.suspend()
                since = time.monotonic()
                on_change(True, list(v.get("reasons") or []))
            elif since is not None and not pause:
                proc.resume()
                held, since = held + time.monotonic() - since, None
                on_change(False, [])
            stop.wait(every_s)
    except psutil.Error:
        pass
    finally:
        if since is not None:
            held += time.monotonic() - since
            try:
                proc.resume()
            except psutil.Error:
                pass
    return held


__all__ = ["follow"]
