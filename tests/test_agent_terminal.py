"""Interactive terminals for agents: the screen model, the permission rules, and real programs in a real terminal."""
from __future__ import annotations

import asyncio
import os
import re
import sys

import psutil
import pytest

from bot.agent_runtime import agent_terminal, permissions, sandbox, shell, tools, toolspec
from bot.agent_runtime.errors import ToolError
from bot.agent_runtime.permissions import Rule
from bot.agent_runtime.term_screen import Screen

PY = f'"{sys.executable}"'


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(agent_terminal, "_config", lambda: {"enabled": True})
    monkeypatch.setattr(sandbox, "_global_config", dict)
    yield
    agent_terminal.close_all()


def _run(coro):
    return asyncio.run(coro)


def _in_job(job: int, pid: int) -> bool:
    import ctypes
    from ctypes import wintypes

    k = ctypes.WinDLL("kernel32", use_last_error=True)
    k.OpenProcess.restype = wintypes.HANDLE
    k.IsProcessInJob.argtypes = [wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL)]
    k.CloseHandle.argtypes = [wintypes.HANDLE]
    handle, inside = k.OpenProcess(0x1000, False, pid), wintypes.BOOL()
    assert handle and k.IsProcessInJob(handle, job, ctypes.byref(inside))
    k.CloseHandle(handle)
    return bool(inside.value)


def _id(view: str) -> str:
    return re.search(r"term-[0-9a-f]{6}", view).group(0)


# ---- the screen ------------------------------------------------------------------------------
def test_screen_shows_what_a_person_would_see():
    s = Screen(20, 4)
    s.feed("loading 10%\rloading 90%\r\nok\x1b[31m red\x1b[0m")
    assert s.text() == "loading 90%\nok red"
    s.feed("\x1b[1;1Hdone\x1b[K")
    assert s.text().splitlines()[0] == "done"
    s.feed("\x1b[2J\x1b[H\x1b]0;a title\x07menu")
    assert s.text() == "menu"


def test_screen_takes_sequences_that_arrive_in_pieces():
    s = Screen(20, 4)
    for part in ("ab\x1b", "[", "1;", "1Hx\x1b]0;ti", "tle\x1b", "\\y"):
        s.feed(part)
    assert s.text() == "xy"


def test_screen_wraps_scrolls_and_keeps_what_scrolled_off():
    s = Screen(5, 2)
    s.feed("abcdefg\r\nlast")
    assert s.text() == "fg\nlast"
    assert s.take_scrolled() == (["abcde"], 0)
    assert s.take_scrolled() == ([], 0)
    s.feed("\x1b[H12345\r\n")                     # a full last column does not add an empty line
    assert s.text().splitlines()[0] == "12345"


def test_screen_full_screen_program_gives_the_old_screen_back():
    s = Screen(20, 3)
    s.feed("shell$ \x1b[?1049h\x1b[Heditor\r\n1\r\n2\r\n3\r\n4")
    assert "editor" not in s.text() and s.take_scrolled() == ([], 0)
    s.feed("\x1b[?1049l")
    assert s.text() == "shell$"


def test_screen_edits_lines_and_answers_questions():
    s = Screen(10, 4)
    s.feed("one\r\ntwo\r\nthree\x1b[2;1H\x1b[L new\x1b[6n\x1b[c")
    assert s.text() == "one\n new\ntwo\nthree"
    assert s.take_replies() == "\x1b[2;5R\x1b[?1;0c"
    s.feed("\x1b[M\x1b[1;2H\x1b[P\x1b[@X")
    assert s.text() == "oXe\ntwo\nthree"
    s.feed("\x1b[H\x1b[2K日本e\u0301")
    assert s.text().splitlines()[0] == "日本e\u0301"


def test_screen_survives_nonsense():
    import random

    rnd = random.Random(7)
    s = Screen(12, 5)
    alphabet = "\x1b\x1b\x1b[[[]?;0123456789ABCDEFGHJKLMPSTXrhlmnsu@d78c#(\r\n\t\b日x \x07"
    for _ in range(4000):
        s.feed("".join(rnd.choice(alphabet) for _ in range(rnd.randint(1, 9))))
        assert len(s.grid) == 5 and all(len(r) == 12 for r in s.grid)
        assert 0 <= s.x < 12 and 0 <= s.y < 5


# ---- rules -----------------------------------------------------------------------------------
class _Typed:
    session, id = "x", "t"

    def __init__(self, line="", edited=False):
        self.line, self.edited = line, edited

    def close(self):
        pass


def _decide(monkeypatch, rules, call, term=None, tool="terminal_send"):
    monkeypatch.setitem(agent_terminal._terminals, "t", term or _Typed())
    return permissions.decide(tool, {"id": "t", **call}, rules=[Rule(*r) for r in rules]).decision


ENTER = {"keys": ["enter"]}


def test_shell_rules_cover_what_is_typed(monkeypatch):
    deny = [("deny", "run_shell", "git push*")]
    assert _decide(monkeypatch, deny, {"text": "git push origin", **ENTER}) == "deny"
    assert _decide(monkeypatch, deny, {"text": "cd x\ngit push\n"}) == "deny"
    assert _decide(monkeypatch, deny, {"text": "sh origin", **ENTER}, _Typed("git pu")) == "deny"      # typed in pieces
    assert _decide(monkeypatch, deny, {"text": "git status", **ENTER}) == "default"
    assert _decide(monkeypatch, deny, {"command": "git push"}, tool="terminal_open") == "deny"
    ask = [("ask", "run_shell", "rm *"), ("allow", "run_shell", "*")]
    assert _decide(monkeypatch, ask, {"text": "ls\nrm x\n"}) == "ask"
    assert _decide(monkeypatch, ask, {"text": "ls", **ENTER}) == "allow"


def test_allowing_one_command_does_not_allow_typing_it(monkeypatch):
    allow = [("allow", "run_shell", "git status*")]
    assert _decide(monkeypatch, allow, {"text": "git status", **ENTER}) == "default"
    assert _decide(monkeypatch, allow, {"command": "git status"}, tool="terminal_open") == "allow"
    assert _decide(monkeypatch, [("allow", "terminal_send", "y*")], {"text": "yes", **ENTER}) == "allow"


def test_a_line_nobody_can_follow_is_never_allowed_by_a_command_rule(monkeypatch):
    allow = [("allow", "run_shell", "*")]
    assert _decide(monkeypatch, allow, {"keys": ["up", "enter"]}) == "default"
    assert _decide(monkeypatch, allow, ENTER, _Typed("", True)) == "default"
    assert _decide(monkeypatch, allow, {"text": "gi\x1b[Dx", **ENTER}) == "default"
    assert _decide(monkeypatch, allow, {"text": "a & b", **ENTER}) == "default"         # compound commands still ask
    assert _decide(monkeypatch, allow, {"text": "x", "keys": ["no such key"]}) == "default"
    assert permissions.decide("terminal_send", {"id": "gone", "text": "x"}, rules=[Rule("allow", "run_shell", "*")]).decision == "default"


def test_the_typed_line_is_followed():
    after = agent_terminal.after_typing
    assert after("", False, "git pu", []) == ("git pu", False)
    assert after("ab", False, "c\nd", ["space", "backspace", "backspace"]) == ("", False)
    assert after("ab", False, "", ["left"]) == ("ab", True)
    assert after("ab", True, "", ["enter"]) == ("", False)


def test_typing_and_opening_ask_and_looking_does_not():
    assert tools.is_dangerous("terminal_open", {"command": "x"}) and tools.is_dangerous("terminal_send", {"id": "t"})
    assert not tools.is_dangerous("terminal_read", {}) and not tools.is_dangerous("terminal_close", {})
    for name in ("terminal_open", "terminal_send"):
        assert permissions.decide(name, {}, rules=[], mode="plan").decision == "deny"


def test_switched_off_means_not_there(monkeypatch):
    monkeypatch.setattr(agent_terminal, "_config", dict)
    assert not toolspec.has_handler("terminal_open")


# ---- what is refused -------------------------------------------------------------------------
def test_sandboxes_that_cannot_hold_one_refuse(monkeypatch, tmp_path):
    for cfg in ({"network": "none"}, {"backend": "docker"}, {"backend": "ssh"}):
        monkeypatch.setattr(sandbox, "_global_config", lambda cfg=cfg: cfg)
        with pytest.raises(ToolError, match="terminal"):
            _run(agent_terminal._open({"command": "echo hi"}, workspace=tmp_path))
        with pytest.raises(ToolError):
            sandbox.terminal_cell("echo hi")
    assert not agent_terminal._terminals


def test_a_confined_worker_gets_no_terminal(tmp_path):
    with sandbox.confined_override():
        assert sandbox.terminal_refusal()


# ---- real programs ---------------------------------------------------------------------------
def test_a_program_that_asks_a_question_gets_its_answer(tmp_path):
    (tmp_path / "ask.py").write_text("name = input('Your name? ')\nprint('Hello', name.upper())\nraise SystemExit(3)\n")

    async def go():
        view = await agent_terminal._open({"command": f"{PY} ask.py", "wait_s": 0}, workspace=tmp_path)
        term = _id(view)
        view = await agent_terminal._look({"id": term, "wait_for": "Your name?", "wait_s": 30})
        assert "running" in view and "Your name?" in view
        await agent_terminal._send({"id": term, "text": "ada", "keys": ["enter"]})
        view = await agent_terminal._look({"id": term, "wait_for": "Hello ADA", "wait_s": 30})
        assert "Hello ADA" in view
        await asyncio.to_thread(agent_terminal._terminals[term]._done.wait, 30)
        view = await agent_terminal._look({"id": term})
        assert "ended with code 3" in view
        with pytest.raises(ToolError, match="has ended"):
            await agent_terminal._send({"id": term, "text": "x"})
        assert term in await agent_terminal._look({})
        assert "Closed" in await agent_terminal._close({"id": term})
        assert await agent_terminal._look({}) == "No open terminals."

    _run(go())


def test_ctrl_c_reaches_the_program(tmp_path):
    (tmp_path / "loop.py").write_text("import time\nprint('ready')\ntry:\n    time.sleep(300)\nexcept KeyboardInterrupt:\n    print('interrupted')\n")

    async def go():
        term = _id(await agent_terminal._open({"command": f"{PY} loop.py", "wait_s": 0}, workspace=tmp_path))
        assert "not appeared" not in await agent_terminal._look({"id": term, "wait_for": "ready", "wait_s": 30})
        await agent_terminal._send({"id": term, "keys": ["Ctrl+C"]})
        assert "not appeared" not in await agent_terminal._look({"id": term, "wait_for": "interrupted", "wait_s": 30})

    _run(go())


def test_closing_stops_everything_and_the_environment_is_scrubbed(tmp_path, monkeypatch):
    monkeypatch.setenv("SOME_API_KEY", "sk-should-not-be-there")
    (tmp_path / "tree.py").write_text(
        "import os, subprocess, sys, time\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(300)'])\n"
        "print('key', os.environ.get('SOME_API_KEY'), 'cmd', os.environ.get('ABP_TERMINAL_COMMAND'), 'tty', sys.stdin.isatty())\n"
        "open('pids.tmp', 'w').write(f'{os.getpid()} {p.pid}')\nos.replace('pids.tmp', 'pids')\ntime.sleep(300)\n")

    async def go():
        term = _id(await agent_terminal._open({"command": f"{PY} tree.py", "wait_s": 0}, workspace=tmp_path))
        view = await agent_terminal._look({"id": term, "wait_for": "tty True", "wait_s": 30})
        assert "key None cmd None tty True" in view
        for _ in range(300):
            if (tmp_path / "pids").exists():
                break
            await asyncio.sleep(0.1)
        pids = [int(p) for p in (tmp_path / "pids").read_text().split()]
        assert all(psutil.pid_exists(p) for p in pids)
        if os.name == "nt":
            term_ = agent_terminal._terminals[term]
            assert all(_in_job(term_.cell.job_handle(), p) for p in [term_.pid, *pids])
        await shell.kill_session_jobs()
        gone, alive = await asyncio.to_thread(psutil.wait_procs, [psutil.Process(p) for p in pids if psutil.pid_exists(p)], 15)
        assert not alive and not agent_terminal._terminals

    _run(go())


def test_terminals_belong_to_their_session_and_are_limited(tmp_path):
    async def go():
        ids = [_id(await agent_terminal._open({"command": f"{PY} -c \"input()\"", "wait_s": 0}, workspace=tmp_path))
               for _ in range(agent_terminal.MAX_PER_SESSION)]
        with pytest.raises(ToolError, match="too many"):
            await agent_terminal._open({"command": "echo hi"}, workspace=tmp_path)
        token = toolspec.session_var.set("somebody else")
        try:
            with pytest.raises(ToolError, match="no open terminal"):
                await agent_terminal._look({"id": ids[0]})
            assert await agent_terminal._look({}) == "No open terminals."
        finally:
            toolspec.session_var.reset(token)
        agent_terminal._terminals[ids[0]].last_used -= 31 * 60
        assert agent_terminal.reap_idle() == 1 and ids[0] not in agent_terminal._terminals

    _run(go())


def test_bad_input_is_explained(tmp_path):
    async def go():
        with pytest.raises(ToolError, match="empty"):
            await agent_terminal._open({"command": " "}, workspace=tmp_path)
        with pytest.raises(ToolError):
            await agent_terminal._open({"command": "echo hi", "cwd": "../.."}, workspace=tmp_path)
        with pytest.raises(ToolError, match="no open terminal"):
            await agent_terminal._send({"id": "term-000000", "text": "x"})
        with pytest.raises(ToolError, match="unknown key"):
            agent_terminal._keys(["hyper"])
        assert agent_terminal._keys(["Return", "CTRL C", "PageUp"]) == ["enter", "ctrl-c", "page-up"]

    _run(go())
