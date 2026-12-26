"""Windows programs for agents: who may use what, and a real window used without the mouse, the keyboard or the focus."""
from __future__ import annotations

import asyncio
import os
import re
import subprocess
import sys
import time

import pytest

from bot import approvals_view, db
from bot.agent_runtime import app_control as apps
from bot.agent_runtime import permissions, sandbox, taint, tools, toolspec, vision  # noqa: F401 - tools registers everything
from bot.agent_runtime.errors import ToolError

WINDOW = '''
import win32con as c, win32gui as g
def proc(h, m, w, l):
    if m == c.WM_COMMAND and g.LOWORD(w) == 4:
        g.SetWindowText(kids[5], "Hello " + g.GetWindowText(kids[1])); return 0
    if m == c.WM_DESTROY: g.PostQuitMessage(0); return 0
    return g.DefWindowProc(h, m, w, l)
wc = g.WNDCLASS(); wc.lpszClassName = "AbpTestWin"; wc.lpfnWndProc = proc; wc.hbrBackground = c.COLOR_WINDOW; g.RegisterClass(wc)
h = g.CreateWindow("AbpTestWin", "ABP test window", c.WS_OVERLAPPEDWINDOW, 50, 50, 320, 260, 0, 0, 0, None)
kids = {i: g.CreateWindowEx(0, k, t, c.WS_CHILD | c.WS_VISIBLE | s, 10, 10 + i * 32, 200, 24, h, i, 0, None) for i, k, t, s in (
    (1, "EDIT", "first", c.WS_BORDER), (2, "EDIT", "hunter2", c.WS_BORDER | c.ES_PASSWORD), (3, "BUTTON", "Loud", c.BS_AUTOCHECKBOX),
    (4, "BUTTON", "Greet", 0), (5, "STATIC", "nothing yet", 0))}
g.ShowWindow(h, c.SW_SHOWNOACTIVATE); print(h, flush=True); g.PumpMessages()
'''


@pytest.fixture(autouse=True)
def _on(monkeypatch):
    monkeypatch.setattr(apps, "_config", lambda: {"enabled": True, "allowed": ["Notepad.exe", "C:\\Tools\\Calc", "chrome.exe"]})
    monkeypatch.setattr(sandbox, "_global_config", dict)
    apps._looks.clear()
    yield
    apps._looks.clear()


def _known(name="Save", kind="button", program="notepad.exe", session=None, **more):
    window = apps.Window(0x1A, 1, program, "Untitled")
    element = apps.Element(None, kind, name, ("invoke",), more.get("password", False), "")
    apps._keep(apps.Look(window, session or toolspec.current_session(), {"3": element}))


def test_off_by_default(monkeypatch):
    monkeypatch.setattr(apps, "_config", dict)
    assert not apps.enabled() and apps.allowed() == set()
    with pytest.raises(ToolError, match="switched off"):
        asyncio.run(apps._list({}))


def test_only_named_programs_and_some_never():
    assert apps.allowed() == {"notepad", "calc"}                       # chrome was listed too
    assert apps.refusal("notepad.exe") is None and apps.refusal("CALC.EXE") is None
    assert "not on the list" in apps.refusal("winword.exe")
    for program in ("chrome.exe", "WindowsTerminal.exe", "pwsh.exe", "Code.exe", "KeePassXC.exe", "regedit.exe", "AgenticBotPlatform.exe",
                    "python.exe", "explorer.exe", "consent.exe"):
        assert "never open to agents" in apps.refusal(program), program


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_a_bot_that_is_not_the_admin_one_is_refused(monkeypatch):
    from bot import agent_settings

    monkeypatch.setattr(agent_settings, "get", lambda i: {"is_admin_instance": i == 1})
    apps._may_use(None)
    apps._may_use(1)
    with pytest.raises(ToolError, match="admin bot"):
        apps._may_use(2)


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_a_stricter_sandbox_refuses_it(monkeypatch):
    monkeypatch.setattr(sandbox, "terminal_refusal", lambda: "docker")
    with pytest.raises(ToolError, match="outside the sandbox"):
        apps._may_use(None)


def test_acting_asks_and_the_question_says_what_it_is():
    spec = toolspec.spec_for("app_act")
    assert not spec.read_only and spec.needs_approval is not False
    assert toolspec.spec_for("app_look").read_only and toolspec.spec_for("app_windows").read_only
    _known()
    inp = {"window": "win-1a", "element": "[3]", "action": "press"}
    assert apps.described(inp) == 'notepad.exe: press button "Save"'
    assert permissions.subjects("app_act", inp) == ['notepad.exe: press button "Save"']
    shown = approvals_view.preview("app_act", {**inp, "text": "hello"}) if hasattr(approvals_view, "preview") else None
    if shown:
        assert "notepad.exe" in shown["summary"] and shown["body"] == "hello"


def test_an_unknown_target_is_never_described_as_a_known_program():
    _known(session="somebody else")
    assert apps.described({"window": "win-1a", "element": "3", "action": "press"}).startswith("unknown program")
    _known()
    assert apps.described({"window": "win-1a", "element": "9", "action": "press"}).startswith("unknown program")


def test_what_a_window_shows_is_untrusted():
    assert taint.source_of("app_look") and taint.source_of("app_act")


def test_a_picture_without_a_file():
    from io import BytesIO

    from PIL import Image

    out = BytesIO()
    Image.new("RGB", (40, 30)).save(out, "PNG")
    turn = vision.Shown()
    assert "shown to you" in turn.offer_bytes(out.getvalue(), "window win-1a")
    assert "cannot be shown" in turn.offer_bytes(b"no picture", "window win-1a")
    assert [name for name, _ in turn._waiting] == ["window win-1a"]


@pytest.mark.skipif(os.name != "nt", reason="Windows only")
def test_a_real_window(monkeypatch):
    import win32gui

    if not win32gui.GetForegroundWindow():
        pytest.skip("no desktop to put a window on")
    program = os.path.basename(sys.executable)
    monkeypatch.setattr(apps, "NEVER", {k: v for k, v in apps.NEVER.items() if k != "python"})
    monkeypatch.setattr(apps, "_config", lambda: {"enabled": True, "allowed": [program]})
    audit: list = []
    monkeypatch.setattr(db, "log_audit", lambda **k: audit.append(k["detail"]))
    child = subprocess.Popen([sys.executable, "-c", WINDOW], stdout=subprocess.PIPE, text=True)

    async def use():
        hwnd = int(await asyncio.to_thread(child.stdout.readline))
        window = f"win-{hwnd:x}"
        assert window in await apps._list({})

        async def act(what: str, action: str, text: str = "") -> str:
            found = re.search(r"\[([\d.]+)\] " + what, await apps._look_tool({"window": window}))
            assert found, what
            return await apps._act({"window": window, "element": found[1], "action": action, "text": text})

        # What keeps the window where it is. (Which window is in front can't be asserted: other tests open and close some too.)
        assert (await apps._run(lambda: apps._uia()[1].AutoSetFocus)) in (0, False)
        monkeypatch.setitem(apps._PATTERN, "invoke", None)               # a classic button must not go through UI Automation
        monkeypatch.setitem(apps._PATTERN, "toggle", None)
        assert "hunter2" not in await apps._look_tool({"window": window})
        assert '(contains "Ada")' in await act(r'field \(contains "first"', "set_text", "Ada")
        assert '"Loud" (on)' in await act("checkbox", "press")
        assert '"Hello Ada"' in await act('button "Greet"', "press")
        with pytest.raises(ToolError, match="password field"):
            await act("field .*password", "set_text", "x")
        old = re.search(r'\[([\d.]+)\] button "Greet"', await apps._look_tool({"window": window}))[1]
        await apps._look_tool({"window": window})
        with pytest.raises(ToolError, match="no such number"):         # approved for the first look, not for what came after it
            await apps._act({"window": window, "element": old, "action": "press"})
        assert (await apps._run(apps._picture, hwnd))[:4] == b"\x89PNG"
        child.kill()
        await asyncio.to_thread(child.wait, 10)
        time.sleep(0.2)
        with pytest.raises(ToolError, match="no longer open"):
            await apps._look_tool({"window": window})

    try:
        asyncio.run(use())
    finally:
        child.kill()
    assert audit == [f'{program}: set_text field ""', f'{program}: press checkbox "Loud"', f'{program}: press button "Greet"']
