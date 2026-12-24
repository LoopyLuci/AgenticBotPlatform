"""The hardware guard holds a running render still, in ABP's own video jobs too."""
from __future__ import annotations

import subprocess
import sys
import threading
import time
from pathlib import Path

import psutil
import pytest

from bot.hwguard import governor, watch
from bot.video import backends, jobs, registry, workflows


@pytest.fixture
def verdict(monkeypatch):
    v = {"level": governor.OK, "reasons": []}
    cfg = {"enabled": True, "govern": {k: True for k in governor.KINDS}}
    monkeypatch.setattr(governor, "verdict", lambda max_age_s=60.0: v)
    monkeypatch.setattr(governor, "settings", lambda: cfg)
    v["cfg"] = cfg
    return v


def _until(what, s=20.0):
    end = time.monotonic() + s
    while not what():
        assert time.monotonic() < end, "it never happened"
        time.sleep(0.02)


@pytest.fixture
def child():
    p = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(120)"])
    yield p
    p.kill()
    p.wait()


def test_a_process_is_held_while_the_guard_says_pause_and_goes_on_after(verdict, child):
    told, stop, out = [], threading.Event(), []
    t = threading.Thread(target=lambda: out.append(watch.follow("render", child.pid, every_s=0.05, stop=stop,
                                                                on_change=lambda p, r: told.append((p, r)))))
    t.start()
    verdict.update(level=governor.PAUSE, reasons=["a machine check"])
    _until(lambda: told)
    assert told == [(True, ["a machine check"])] and psutil.Process(child.pid).status() == psutil.STATUS_STOPPED
    verdict.update(level=governor.CAUTION, reasons=[])
    _until(lambda: len(told) == 2)
    assert psutil.Process(child.pid).status() != psutil.STATUS_STOPPED
    verdict.update(level=governor.PAUSE)
    _until(lambda: len(told) == 3)
    stop.set()                                                    # whoever follows it goes away: it is not left suspended
    t.join(20)
    assert out[0] > 0 and psutil.Process(child.pid).status() != psutil.STATUS_STOPPED


def test_renders_that_are_not_governed_are_left_alone(verdict, child):
    verdict.update(level=governor.PAUSE)
    verdict["cfg"]["govern"]["render"] = False
    told, stop = [], threading.Event()
    threading.Timer(0.5, stop.set).start()
    assert watch.follow("render", child.pid, every_s=0.05, stop=stop, on_change=lambda *a: told.append(a)) == 0 and told == []


def test_a_running_video_job_pauses_and_its_pause_is_not_counted_as_render_time(verdict, tmp_path, monkeypatch):
    exe = tmp_path / "sd-cli.exe"
    exe.write_bytes(b"")
    out_file = tmp_path / "output.webm"
    script = ("import time, pathlib\nprint('|=>  | 1/3 - 1s/it', flush=True)\n"
              "for i in range(20): time.sleep(0.1); print('tick', flush=True)\n"
              f"pathlib.Path({str(out_file)!r}).write_bytes(b'webm')\n")
    monkeypatch.setattr(jobs, "settings", lambda: {"sdcpp_bin": str(exe)})
    b = backends.get("sdcpp")
    monkeypatch.setattr(type(b), "command", lambda self, ctx, files, out: [sys.executable, "-c", script])
    monkeypatch.setattr(registry, "resolve", lambda mid, **kw: {})
    monkeypatch.setattr(backends, "GUARD_EVERY_S", 0.05)
    said = []

    def progress(frac, msg, now=False):
        said.append((round(frac, 2), msg, now))
        if msg.startswith("step 1/3"):
            verdict.update(level=governor.PAUSE, reasons=["a machine check"])
            threading.Timer(8.0, lambda: verdict.update(level=governor.OK, reasons=[])).start()
    wf = workflows.get("wan22-ti2v-5b")
    t0 = time.monotonic()
    ctx = backends.RenderContext("vj_x", wf, {}, Path(tmp_path), timeout_s=7.0, progress=progress)      # shorter than the pause
    assert b.render(ctx) == out_file
    assert time.monotonic() - t0 > 8.0
    held = [m for m in said if m[2]]
    assert held[0] == (0.33, "paused by the hardware guard: a machine check", True) and "going on" in held[1][1]
