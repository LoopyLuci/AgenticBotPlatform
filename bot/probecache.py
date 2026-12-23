"""Remember the answer of a slow probe of this machine for a short time.

Some facts take seconds to ask for (a PowerShell start, a network search that waits for answers) and change rarely: the
drives' health, whether a network card may wake the machine, what the router says about itself. `@remember(60)` keeps a
function's answer for that many seconds, per arguments. Callers that arrive while it is being worked out wait for that
one answer instead of starting the same probe again, and each caller gets its own copy, so changing it is safe. An
exception is not remembered unless `errors_s` says for how long (a router that did not answer will not answer a second
later either).

`fn.refresh(...)` asks again now; `forget_all()` empties every cache (tests).
"""
from __future__ import annotations

import copy
import functools
import threading
import time
from typing import Any, Callable

_clears: list[Callable[[], None]] = []


def remember(ttl_s: float, *, errors_s: float = 0.0) -> Callable[[Callable], Callable]:
    def wrap(fn: Callable) -> Callable:
        kept: dict[tuple, tuple[float, bool, Any]] = {}       # arguments -> (good until, it is an exception, the answer)
        answers: dict[tuple, int] = {}                        # how often it was asked for real (monotonic() is too coarse to order two calls)
        locks: dict[tuple, threading.Lock] = {}
        guard = threading.Lock()

        def ask(key: tuple, args: tuple, kwargs: dict, fresh: bool) -> Any:
            before = answers.get(key, 0)
            with guard:
                lock = locks.setdefault(key, threading.Lock())
            with lock:
                hit = kept.get(key)
                # A refresh accepts an answer that another caller finished while this one waited for the lock.
                if hit and time.monotonic() < hit[0] and (not fresh or answers[key] != before):
                    if hit[1]:
                        raise hit[2].with_traceback(None)
                    return copy.deepcopy(hit[2])
                answers[key] = answers.get(key, 0) + 1
                try:
                    value = fn(*args, **kwargs)
                except Exception as exc:
                    if errors_s > 0:
                        kept[key] = (time.monotonic() + errors_s, True, exc)
                    else:
                        kept.pop(key, None)
                    raise
                kept[key] = (time.monotonic() + ttl_s, False, value)
                return copy.deepcopy(value)

        @functools.wraps(fn)
        def call(*args: Any, **kwargs: Any) -> Any:
            return ask((args, tuple(sorted(kwargs.items()))), args, kwargs, False)

        def refresh(*args: Any, **kwargs: Any) -> Any:
            return ask((args, tuple(sorted(kwargs.items()))), args, kwargs, True)

        call.refresh = refresh        # type: ignore[attr-defined]
        call.forget = kept.clear      # type: ignore[attr-defined]
        _clears.append(kept.clear)
        return call

    return wrap


def forget_all() -> None:
    for clear in _clears:
        clear()


LOOPBACK = ("127.0.0.1", "localhost", "::1")


def probe_timeout(url: str, timeout_s: float) -> Any:
    """The httpx timeout for "is a server running there?". On this machine a server accepts at once or is not running, but
    Windows retries a refused connection for two seconds before saying so; half a second is enough to connect."""
    import httpx

    local = (httpx.URL(url).host or "") in LOOPBACK if url else False
    return httpx.Timeout(timeout_s, connect=min(timeout_s, 0.5)) if local else httpx.Timeout(timeout_s)
