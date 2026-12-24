"""Putting a finished file in place of another one.

os.replace() is atomic, but on Windows it is refused (WinError 5 or 32) while any program has the old file open, even for the
few milliseconds a config watcher, a virus scanner or a second reader needs. Giving up at once turned that into a failed save.
Standard library only: bot/envfile.py uses this before anything else is loaded."""
from __future__ import annotations

import os
import time
from typing import Union

_Path = Union[str, "os.PathLike[str]"]


def replace(src: _Path, dst: _Path, wait_s: float = 2.0) -> None:
    """os.replace(), tried again for up to `wait_s` while Windows says the target is in use."""
    end, pause = time.monotonic() + wait_s, 0.01
    while True:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if os.name != "nt" or time.monotonic() >= end:
                raise
            time.sleep(pause)
            pause = min(pause * 2, 0.2)
