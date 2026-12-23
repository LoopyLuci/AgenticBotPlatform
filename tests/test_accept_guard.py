"""ABP keeps answering after a client hangs up while its connection is being accepted (bot/accept_guard.py), and a listener
that closes for any other reason is opened again (bot/main.py). On Windows, one such hang-up used to leave a process that
looked healthy and refused every connection."""
from __future__ import annotations

import asyncio
import gc
import socket
import struct
import sys
import threading
import time

import pytest

from bot import accept_guard
from bot import main as bot_main


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def _get(port: int) -> bytes:
    reader, writer = await asyncio.wait_for(asyncio.open_connection("127.0.0.1", port), 10)
    writer.write(b"GET / HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n")
    try:
        return await asyncio.wait_for(reader.read(), 10)
    finally:
        writer.close()


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows event loop")
def test_clients_that_hang_up_early_do_not_close_the_listener():
    assert accept_guard.install() and accept_guard.install()      # twice is the same as once
    problems: list = []

    async def main():
        asyncio.get_running_loop().set_exception_handler(lambda _loop, ctx: problems.append(ctx))

        async def answer(reader, writer):
            try:
                await reader.readuntil(b"\r\n\r\n")
                writer.write(b"hello")
            except (OSError, asyncio.IncompleteReadError):
                pass                                        # one of the rude ones
            finally:
                writer.close()

        server = await asyncio.start_server(answer, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        stop, count = threading.Event(), [0]

        def rude():
            while not stop.is_set():
                with socket.socket() as c:
                    c.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("hh", 1, 0))      # close = reset
                    try:
                        c.connect(("127.0.0.1", port))
                        count[0] += 1
                    except OSError:
                        pass

        threads = [threading.Thread(target=rude, daemon=True) for _ in range(4)]
        for t in threads:
            t.start()
        until = time.monotonic() + 20
        while count[0] < 1500 and time.monotonic() < until:
            await asyncio.sleep(0.002)
            time.sleep(0.003)                   # a busy loop is what lets the reset win the race
        stop.set()
        await asyncio.to_thread(lambda: [t.join() for t in threads])
        assert server.sockets[0].fileno() != -1, f"the listener closed after {count[0]} connections"
        assert await _get(port) == b"hello"
        server.close()
        await server.wait_closed()

    asyncio.run(main())
    gc.collect()
    assert not [p for p in problems if "ccept" in str(p.get("message"))], problems


@pytest.mark.skipif(sys.platform != "win32", reason="the Windows event loop")
def test_a_failure_that_is_not_the_clients_is_retried_and_then_given_up(monkeypatch):
    monkeypatch.setattr(accept_guard, "RETRY_S", 0.001)
    tries: list = []

    async def broken(_proactor, _listener):
        tries.append(1)
        raise OSError(22, "no buffer space", None, 10055)

    monkeypatch.setattr(accept_guard, "_accept_one", broken)
    with socket.socket() as listener:
        with pytest.raises(OSError):
            asyncio.run(accept_guard._accept(None, listener))
        assert len(tries) == accept_guard.RETRIES + 1
    tries.clear()
    with pytest.raises(OSError):                # closed on purpose: no retries, the server is stopping
        asyncio.run(accept_guard._accept(None, listener))
    assert len(tries) == 1


def test_a_listener_that_closes_is_opened_again():
    async def app(scope, _receive, send):
        if scope["type"] == "http":
            await send({"type": "http.response.start", "status": 200, "headers": [(b"content-length", b"2")]})
            await send({"type": "http.response.body", "body": b"ok"})

    async def until(check, seconds=15):
        end = time.monotonic() + seconds
        while not check():
            assert time.monotonic() < end, "timed out"
            await asyncio.sleep(0.02)

    async def main():
        port, stop, state = _free_port(), asyncio.Event(), {"server": None, "task": None}
        watch = asyncio.create_task(bot_main._supervise_dashboard(app, "127.0.0.1", port, stop, state, check_s=0.05, retry_s=0.05))
        await until(lambda: state["server"] is not None)
        first = state["server"]
        assert (await _get(port)).endswith(b"ok")
        loop = asyncio.get_running_loop()
        for srv in first.servers:
            for sock in srv.sockets:
                loop._stop_serving(sock._sock)              # what a failed accept did: the socket closes, nothing else notices
        await until(lambda: state["server"] not in (None, first))
        assert (await _get(port)).endswith(b"ok")
        stop.set()
        await asyncio.wait_for(watch, 10)
        state["server"].should_exit = True
        await asyncio.wait_for(state["task"], 10)

    asyncio.run(main())
