"""The `hermes serve` process a gateway backend starts: stopped when it never gets ready, and read for as long as it runs."""
from __future__ import annotations

import asyncio
import sys

import psutil
import pytest

from bot.backends import hermes_gateway_backend as hgb
from bot.backends.base import BackendError
from bot.sandbox_ns.spawn import async_spawn as real_async_spawn


@pytest.fixture
def gateway(monkeypatch, tmp_path):
    """gateway(script) -> a backend whose `hermes` is that Python script; every process it starts is in .started."""
    started = []

    def make(script: str, **kw):
        path = tmp_path / "hermes_stand_in.py"
        path.write_text(script, encoding="utf-8")

        async def spawn(argv, **k):
            proc = await real_async_spawn([sys.executable, "-u", str(path)], **k)
            started.append(proc.pid)
            return proc
        monkeypatch.setattr(hgb, "async_spawn", spawn)
        b = hgb.HermesGatewayBackend()
        for k, v in kw.items():
            setattr(b, k, v)
        b.started = started
        return b
    yield make
    for pid in started:                 # whatever a failing test left behind
        try:
            for p in [*psutil.Process(pid).children(recursive=True), psutil.Process(pid)]:
                p.kill()
        except psutil.Error:
            pass


def _family(pid):
    try:
        p = psutil.Process(pid)
        return [p, *p.children(recursive=True)]
    except psutil.Error:
        return []


async def _gone(procs):
    for _ in range(100):
        if not [p for p in procs if p.is_running() and p.status() != psutil.STATUS_ZOMBIE]:
            return True
        await asyncio.sleep(0.1)
    return False


def test_one_that_never_gets_ready_is_stopped(gateway):
    b = gateway("import time\ntime.sleep(300)\n", spawn_timeout_s=2.0)
    family = []

    async def go():
        task = asyncio.create_task(b._spawn_if_needed())
        while not b.started:
            await asyncio.sleep(0.02)
        await asyncio.sleep(1.0)
        family.extend(_family(b.started[0]))
        with pytest.raises(BackendError, match="did not become ready"):
            await task
        assert family and await _gone(family)
        assert b._proc is None and b._cell is None
    asyncio.run(go())


def test_giving_up_while_it_starts_stops_it_too(gateway):
    b = gateway("import time\ntime.sleep(300)\n", spawn_timeout_s=60.0)

    async def go():
        task = asyncio.create_task(b._spawn_if_needed())
        while not b.started:
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.5)
        family = _family(b.started[0])
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert family and await _gone(family)
    asyncio.run(go())


def test_what_it_prints_never_blocks_it(gateway, tmp_path):
    marker = tmp_path / "printed"
    b = gateway("import pathlib, sys, time\n"
                f"print({hgb._READY_MARKER.decode()!r})\n"
                "for _ in range(400): print('x' * 10000)\n"         # far more than a pipe holds
                f"pathlib.Path({str(marker)!r}).write_text('done')\n"
                "time.sleep(300)\n", spawn_timeout_s=30.0)

    async def go():
        await b._spawn_if_needed()
        family = _family(b.started[0])
        for _ in range(200):
            if marker.exists():
                break
            await asyncio.sleep(0.1)
        assert marker.exists(), "it is blocked on its own output"
        await b._spawn_if_needed()                       # running: not started twice
        assert len(b.started) == 1
        await b.shutdown()
        assert await _gone(family)
    asyncio.run(go())
