"""Keep listening when a client hangs up at the wrong moment (Windows).

A phone changing networks or a browser being closed can reset a connection between the moment Windows accepts it and the
moment asyncio picks it up. Python's Windows event loop took that error (WinError 64) for a broken listener and closed the
listening socket: the process stayed up and looked healthy, but refused every connection until it was restarted. Python
fixed it after 3.13 (gh-93821); this gives the versions ABP runs on the same behaviour, for every server in the process.

`install()` before the event loop starts serving. It does nothing on other systems.
"""
from __future__ import annotations

import asyncio
import logging
import socket
import struct
import sys

logger = logging.getLogger("bot.accept_guard")

NEEDS = ("_register_with_iocp", "_get_accept_socket", "_register", "accept")
GONE = (64, 1236, 10053, 10054)     # the client reset or aborted the connection: nothing is wrong with the listener
RETRIES, RETRY_S = 5, 1.0           # anything else (no sockets left, say) gets a few chances before the listener is given up


async def _accept_one(proactor, listener):
    """One AcceptEx, as asyncio.windows_events does it, except that a failed one never leaks its socket."""
    import _overlapped

    proactor._register_with_iocp(listener)
    conn = proactor._get_accept_socket(listener.family)
    try:
        ov = _overlapped.Overlapped(0)
        ov.AcceptEx(listener.fileno(), conn.fileno())

        def finish(_transferred, _key, ov):
            ov.getresult()
            conn.setsockopt(socket.SOL_SOCKET, _overlapped.SO_UPDATE_ACCEPT_CONTEXT, struct.pack("@P", listener.fileno()))
            conn.settimeout(listener.gettimeout())
            return conn, conn.getpeername()

        return await proactor._register(ov, listener, finish)
    except BaseException:
        conn.close()
        raise


async def _accept(proactor, listener):
    failed = 0
    while True:
        try:
            return await _accept_one(proactor, listener)
        except OSError as exc:
            if listener.fileno() == -1:
                raise                       # closed on purpose: the server is stopping
            if isinstance(exc, ConnectionError) or getattr(exc, "winerror", None) in GONE:
                await asyncio.sleep(0)      # a stream of rude clients must not keep the loop from its other work
                continue
            failed += 1
            if failed > RETRIES:
                raise
            logger.warning("could not accept a connection (%s); trying again", exc)
            await asyncio.sleep(RETRY_S)


def install() -> bool:
    """Whether the guard is in place."""
    if sys.platform != "win32":
        return False
    from asyncio import windows_events

    cls = windows_events.IocpProactor
    if getattr(cls, "_abp_accept_guard", False):
        return True
    if not all(hasattr(cls, name) for name in NEEDS):
        logger.warning("this Python's Windows event loop is not one ABP knows; its own accept handling stays")
        return False
    cls.accept = lambda self, listener: self._loop.create_task(_accept(self, listener))
    cls._abp_accept_guard = True
    return True
