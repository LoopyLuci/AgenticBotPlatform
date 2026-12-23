"""Slow probes of this machine are remembered for a short time (bot/probecache.py)."""
from __future__ import annotations

import threading
import time

import pytest

from bot import probecache


def test_an_answer_is_kept_copied_and_asked_again_on_refresh():
    calls = []

    @probecache.remember(60)
    def probe(x):
        calls.append(x)
        return {"n": len(calls), "list": []}

    first = probe(1)
    first["list"].append("changed by the caller")
    assert probe(1) == {"n": 1, "list": []} and probe(2)["n"] == 2 and calls == [1, 2]
    assert probe.refresh(1)["n"] == 3 and probe(1)["n"] == 3
    probecache.forget_all()
    assert probe(1)["n"] == 4


def test_an_answer_expires():
    calls = []

    @probecache.remember(0.05)
    def probe():
        calls.append(1)
        return len(calls)

    assert probe() == 1
    time.sleep(0.08)
    assert probe() == 2


def test_errors_are_kept_only_when_asked():
    calls = []

    def fail():
        calls.append(1)
        raise RuntimeError("no router")

    forgetful, keeps = probecache.remember(60)(fail), probecache.remember(60, errors_s=60)(fail)
    for fn, expected in ((forgetful, 2), (keeps, 3)):
        for _ in range(2):
            with pytest.raises(RuntimeError, match="no router"):
                fn()
        assert len(calls) == expected


def test_callers_that_arrive_together_share_one_probe():
    calls, started = [], threading.Barrier(5)

    @probecache.remember(60)
    def probe():
        calls.append(1)
        time.sleep(0.1)
        return len(calls)

    got = []

    def ask():
        started.wait()
        got.append(probe())

    threads = [threading.Thread(target=ask) for _ in range(5)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert got == [1] * 5 and calls == [1]


def test_only_this_machine_gets_the_short_connect_timeout():
    for url in ("http://127.0.0.1:11434", "http://localhost:8888", "http://[::1]:1"):
        assert probecache.probe_timeout(url, 3.0).connect == 0.5
    assert probecache.probe_timeout("http://10.0.0.5:11434", 3.0).connect == 3.0
    assert probecache.probe_timeout("http://127.0.0.1:1", 0.2).connect == 0.2
