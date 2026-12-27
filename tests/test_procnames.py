"""Finding a process by name, quickly (bot/procnames.py)."""
import os
import sys
from pathlib import Path

import pytest

from bot import desktop, procnames


@pytest.mark.parametrize("look", [procnames.running, procnames._psutil])
def test_this_process_is_found_with_its_name(look):
    mine = dict(look())[os.getpid()].lower()
    assert Path(mine).stem.startswith("python") or mine == Path(sys.executable).name.lower()


def test_the_name_is_matched_in_lower_case(monkeypatch):
    monkeypatch.setattr(procnames, "running", lambda: [(4, "System"), (11, "Claude.exe"), (12, "claude-helper.exe")])
    assert procnames.pids(lambda n: n == "claude.exe") == [11]


def test_claude_desktop_that_is_gone_is_not_reported(monkeypatch):
    """The id can belong to a process that ended, or to another program, by the time it is looked at."""
    monkeypatch.setitem(desktop._last_pid, "pid", None)
    monkeypatch.setattr(procnames, "running", lambda: [(os.getpid(), desktop.PROCESS_NAME), (2 ** 30, desktop.PROCESS_NAME)])
    assert desktop.get_process() is None
    assert desktop.status() == {"running": False}


def test_the_store_apps_path_is_remembered_while_it_exists(monkeypatch, tmp_path):
    exe = tmp_path / "Claude_1.0" / "claude.exe"
    exe.parent.mkdir()
    exe.write_bytes(b"")
    asked = []
    monkeypatch.setattr(desktop, "_msix_exe", [None, 0.0])
    monkeypatch.setattr(desktop.platform, "system", lambda: "Windows")

    def powershell(*_a, **_k):
        asked.append(1)
        return type("R", (), {"stdout": str(exe.parent)})()
    monkeypatch.setattr(desktop.subprocess, "run", powershell)
    assert desktop._find_msix_claude_exe() == desktop._find_msix_claude_exe() == str(exe)
    assert len(asked) == 1
    exe.unlink()                                                      # the app updated itself: its folder has a new name
    assert desktop._find_msix_claude_exe() is None and len(asked) == 2
