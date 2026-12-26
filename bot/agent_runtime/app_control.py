"""Windows programs for agents: see a program's window, press its buttons, fill in its fields.

Everything goes through UI Automation, the interface Windows offers screen readers. The mouse does not move, nothing is typed
on the keyboard, so a person can go on working at the same time, and an action cannot land in another program. A
program may still bring itself to the front in answer, as it may for a person. The price: only what a program describes to screen readers can be used. A game or a drawing canvas is
one blank area here.

Off by default, and then only for the programs named in `native_agent.apps.allowed` (Agents page):

    app_windows   the open windows of those programs
    app_look      one window: a numbered list of what is in it, and a picture for models that can look at one
    app_act       press / set_text / scroll_to on one of the numbered things; asks for approval like a command

**Never, whatever the list says** (`NEVER`): terminals and code editors (commands there would go around run_shell's sandbox
and rules), browsers and ABP's own windows (an agent could approve its own requests there), password managers, and the parts
of Windows that change the computer. Password fields are not read and not filled in. What a window shows is untrusted
content, as a web page is. Windows itself refuses programs that run as administrator.
"""
from __future__ import annotations

import asyncio
import io
import itertools
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Optional

from bot.agent_runtime import toolspec
from bot.agent_runtime.errors import ToolError

MAX_ELEMENTS = 150
MAX_VALUE = 400
MAX_TEXT = 20_000
CALL_TIMEOUT_S = 25
KEEP_LOOKS = 40

NEVER = {name: why for why, names in {
    "commands typed there would go around the sandbox": (
        "cmd powershell pwsh powershell_ise windowsterminal wt conhost openconsole bash wsl wslhost ubuntu debian mintty putty kitty "
        "alacritty wezterm-gui hyper tabby code cursor windsurf devenv idea64 pycharm64 rider64 webstorm64 zed sublime_text"),
    "an agent could approve its own requests there; use the browser tools": (
        "chrome msedge firefox brave opera vivaldi arc iexplore librewolf waterfox tor chromium msedgewebview2 agenticbotplatform "
        "claude telegram discord slack python pythonw"),
    "it holds passwords": "1password bitwarden keepass keepassxc dashlane lastpass protonpass enpass nordpass roboform",
    "it changes the computer itself": (
        "explorer regedit mmc taskmgr systemsettings control consent logonui credentialuibroker securityhealthsystray sechealthui "
        "msiexec rundll32 applicationframehost shellexperiencehost startmenuexperiencehost searchhost searchapp lockapp gpedit "
        "perfmon resmon eventvwr services procexp procexp64 autoruns autoruns64 parsecd mstsc teamviewer anydesk"),
}.items() for name in names.split()}

ACTIONS = ("press", "set_text", "scroll_to")

# UI Automation's numbers (uiautomationclient.h)
_NAME, _TYPE, _ENABLED, _OFFSCREEN, _PASSWORD, _RECT, _VALUE, _TOGGLE, _SELECTED, _EXPANDED = (
    30005, 30003, 30010, 30022, 30019, 30001, 30045, 30086, 30079, 30070)
_CAN = {"invoke": 30031, "toggle": 30041, "select": 30036, "expand": 30028, "value": 30043, "legacy": 30090}
_READONLY = 30046
_PATTERN = {"invoke": (10000, "IUIAutomationInvokePattern"), "toggle": (10015, "IUIAutomationTogglePattern"),
            "select": (10010, "IUIAutomationSelectionItemPattern"), "expand": (10005, "IUIAutomationExpandCollapsePattern"),
            "value": (10002, "IUIAutomationValuePattern"), "scroll": (10017, "IUIAutomationScrollItemPattern"),
            "legacy": (10018, "IUIAutomationLegacyIAccessiblePattern")}
_TYPES = {50000: "button", 50002: "checkbox", 50003: "drop-down", 50004: "field", 50005: "link", 50006: "picture", 50007: "list item",
          50008: "list", 50009: "menu", 50010: "menu bar", 50011: "menu item", 50012: "progress", 50013: "option", 50015: "slider",
          50016: "spinner", 50017: "status bar", 50018: "tabs", 50019: "tab", 50020: "text", 50023: "tree", 50024: "tree item",
          50028: "table", 50029: "row", 50030: "document", 50031: "split button", 50035: "column title"}
_TOO_PLAIN = {50006, 50033, 50026, 50027, 50032, 50037, 50038, 50025}      # panes, groups, separators: only with something to do


def _config() -> dict:
    try:
        from bot.config import config

        return (config.current.get("native_agent") or {}).get("apps") or {}
    except Exception:  # noqa: BLE001 - no configuration means the default: off
        return {}


def enabled() -> bool:
    return os.name == "nt" and _config().get("enabled") is True


def _stem(name: str) -> str:
    name = str(name or "").strip().lower().replace("\\", "/").rsplit("/", 1)[-1]
    return name.removesuffix(".exe")


def allowed() -> set[str]:
    raw = _config().get("allowed") or []
    return {s for s in (_stem(n) for n in (raw if isinstance(raw, list) else [raw])) if s} - set(NEVER)


def refusal(program: str) -> Optional[str]:
    """Why agents may not use this program, or None."""
    stem = _stem(program)
    if stem in NEVER:
        return f"{program} is never open to agents: {NEVER[stem]}"
    if stem not in allowed():
        return f"{program} is not on the list of programs agents may use (Agents page, Windows programs)"
    return None


def _may_use(instance_id: Optional[int]) -> None:
    """The person at this computer, or the bot they made the admin one: not anybody a bot talks to."""
    from bot.agent_runtime import sandbox

    if not enabled():
        raise ToolError("using Windows programs is switched off (Agents page, Windows programs)")
    if instance_id is not None:
        from bot import agent_settings

        if not agent_settings.get(instance_id)["is_admin_instance"]:
            raise ToolError("only the designated admin bot may use the programs on this computer")
    reason = sandbox.terminal_refusal()
    if reason:
        raise ToolError("the programs on this computer are outside the sandbox that is set for agents, so they can't be used with it")


# ---- one thread for UI Automation -----------------------------------------------------------
_pool: Optional[ThreadPoolExecutor] = None
_mine = threading.local()


def _com_ready() -> None:
    import comtypes

    # 0: no message loop of its own, so a busy program cannot wedge it. The first import of comtypes picks the other mode.
    try:
        comtypes.CoInitializeEx(0)
    except OSError:
        comtypes.CoUninitialize()
        comtypes.CoInitializeEx(0)


async def _run(fn, *args) -> Any:
    """In the thread that owns UI Automation. A program that does not answer costs that thread, not ABP."""
    global _pool
    if _pool is None:
        _pool = ThreadPoolExecutor(1, thread_name_prefix="app-control", initializer=_com_ready)
    pool = _pool
    try:
        return await asyncio.wait_for(asyncio.get_running_loop().run_in_executor(pool, fn, *args), CALL_TIMEOUT_S)
    except asyncio.TimeoutError:
        if _pool is pool:
            _pool = None
        pool.shutdown(wait=False, cancel_futures=True)
        raise ToolError("the program did not answer in time; it may be busy, or showing a question of its own (app_windows)") from None


def _uia() -> tuple[Any, Any]:
    """(the interfaces, this thread's client). Without AutoSetFocus off, filling in a field brings its window to the front."""
    import comtypes.client

    dll = comtypes.client.GetModule("UIAutomationCore.dll")
    client = getattr(_mine, "client", None)
    if client is None:
        client = comtypes.client.CreateObject(dll.CUIAutomation8, interface=dll.IUIAutomation2)
        client.AutoSetFocus = False
        client.ConnectionTimeout, client.TransactionTimeout = 3000, 15_000
        _mine.client = client
    return dll, client


# ---- windows ----------------------------------------------------------------------------------
@dataclass
class Window:
    hwnd: int
    pid: int
    program: str
    title: str

    @property
    def id(self) -> str:
        return f"win-{self.hwnd:x}"


def _window(hwnd: int) -> Optional[Window]:
    import psutil
    import win32gui
    import win32process

    if not win32gui.IsWindow(hwnd) or not win32gui.IsWindowVisible(hwnd):
        return None
    pid = win32process.GetWindowThreadProcessId(hwnd)[1]
    try:
        program = psutil.Process(pid).name()
    except psutil.Error:
        return None
    return Window(hwnd, pid, program, win32gui.GetWindowText(hwnd))


def _windows() -> list[Window]:
    import win32gui

    handles: list[int] = []
    win32gui.EnumWindows(lambda h, _: handles.append(h) or True, None)
    found = [w for w in map(_window, handles) if w and refusal(w.program) is None]
    out = []
    for w in found:
        left, top, right, bottom = win32gui.GetWindowRect(w.hwnd)
        if w.title or (right - left > 40 and bottom - top > 20):
            out.append(w)
    return out


def _checked(ident: Any) -> Window:
    """The window with this id, as it is now: a handle can have passed to another program since."""
    try:
        hwnd = int(str(ident).removeprefix("win-"), 16)
    except ValueError:
        raise ToolError(f"unknown window {ident!r}; app_windows lists them") from None
    w = _window(hwnd)
    if w is None:
        raise ToolError("that window is no longer open; app_windows lists the ones there are")
    why = refusal(w.program)
    if why:
        raise ToolError(why)
    return w


# ---- looking ------------------------------------------------------------------------------------
@dataclass
class Element:
    raw: Any
    kind: str
    name: str
    can: tuple[str, ...]
    password: bool
    line: str


@dataclass
class Look:
    window: Window
    session: str
    elements: dict[str, Element] = field(default_factory=dict)
    at: float = field(default_factory=time.monotonic)


_count = itertools.count(1)
_looks: dict[tuple[str, str], Look] = {}                      # (session, window id) -> what its numbers mean


def _clip(text: Any, limit: int) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[:limit] + f"... ({len(text):,} characters)"


def _scan(window: Window, session: str) -> tuple[Look, int]:
    dll, auto = _uia()
    want = auto.CreateCacheRequest()
    for prop in (_NAME, _TYPE, _ENABLED, _OFFSCREEN, _PASSWORD, _VALUE, _READONLY, _TOGGLE, _SELECTED, _EXPANDED, *_CAN.values()):
        want.AddProperty(prop)
    root = auto.ElementFromHandle(window.hwnd)
    found = root.FindAllBuildCache(dll.TreeScope_Descendants, auto.ControlViewCondition, want)
    # Numbers are never used twice: what a person approved for 7.3 can't become another button by a second look.
    look, left_out, turn = Look(window, session), 0, next(_count)
    for i in range(found.Length):
        raw = found.GetElement(i)

        def get(prop, raw=raw):
            return raw.GetCachedPropertyValue(prop)
        kind_no, can = int(get(_TYPE)), tuple(k for k, prop in _CAN.items() if get(prop) is True)
        useful = [k for k in can if k != "legacy"]
        name, password = _clip(get(_NAME), 160), get(_PASSWORD) is True
        if get(_OFFSCREEN) is True or (kind_no in _TOO_PLAIN and not useful) or (not name and not useful):
            continue
        if len(look.elements) >= MAX_ELEMENTS:
            left_out += 1
            continue
        kind, notes = _TYPES.get(kind_no, "item"), []
        if password:
            notes.append("password field: only the person can fill it in")
        elif "value" in can and get(_VALUE):
            notes.append(f"contains \"{_clip(get(_VALUE), MAX_VALUE)}\"")
        if "toggle" in can:
            notes.append({0: "off", 1: "on"}.get(get(_TOGGLE), "partly on"))
        if "select" in can and get(_SELECTED) is True:
            notes.append("selected")
        if "expand" in can and get(_EXPANDED) in (0, 1):
            notes.append("open" if get(_EXPANDED) else "closed")
        if get(_ENABLED) is False:
            notes.append("greyed out")
        number = f"{turn}.{len(look.elements) + 1}"
        line = f"[{number}] {kind}" + (f" \"{name}\"" if name else "") + (f" ({', '.join(notes)})" if notes else "")
        look.elements[number] = Element(raw, kind, name, can, password, line)
    return look, left_out


def _picture(hwnd: int) -> Optional[bytes]:
    """The window alone, also when others cover it. None when it is minimized or draws nothing."""
    import ctypes

    import win32gui
    import win32ui
    from PIL import Image

    if win32gui.IsIconic(hwnd):
        return None
    left, top, right, bottom = win32gui.GetWindowRect(hwnd)
    width, height = right - left, bottom - top
    if width < 8 or height < 8:
        return None
    window_dc = win32gui.GetWindowDC(hwnd)
    source = win32ui.CreateDCFromHandle(window_dc)
    memory, bitmap = source.CreateCompatibleDC(), win32ui.CreateBitmap()
    try:
        bitmap.CreateCompatibleBitmap(source, width, height)
        memory.SelectObject(bitmap)
        if not ctypes.windll.user32.PrintWindow(hwnd, memory.GetSafeHdc(), 2):      # 2: also what the graphics card draws
            return None
        img = Image.frombuffer("RGB", (width, height), bitmap.GetBitmapBits(True), "raw", "BGRX", 0, 1)
        out = io.BytesIO()
        img.save(out, "PNG")
        return out.getvalue()
    finally:
        memory.DeleteDC()
        source.DeleteDC()
        win32gui.ReleaseDC(hwnd, window_dc)
        win32gui.DeleteObject(bitmap.GetHandle())


def _look_now(ident: Any, session: str) -> tuple[Look, str]:
    window = _checked(ident)
    look, left_out = _scan(window, session)
    lines = [f"{window.program}: \"{window.title}\" ({window.id})", *(e.line for e in look.elements.values())]
    if left_out:
        lines.append(f"({left_out} more not listed)")
    if not look.elements:
        lines.append("(this program describes nothing in this window, so nothing in it can be used from here)")
    others = [w for w in _windows() if w.pid == window.pid and w.hwnd != window.hwnd]
    if others:
        lines.append("Other windows of this program: " + "; ".join(f"{w.id} \"{w.title}\"" for w in others[:8]))
    return look, "\n".join(lines)


def _keep(look: Look) -> None:
    _looks[(look.session, look.window.id)] = look
    while len(_looks) > KEEP_LOOKS:
        _looks.pop(min(_looks, key=lambda k: _looks[k].at))


# ---- doing ----------------------------------------------------------------------------------------
def _pattern(element: Element, which: str):
    number, interface = _PATTERN[which]
    got = element.raw.GetCurrentPattern(number)
    return got.QueryInterface(getattr(_uia()[0], interface)) if got else None


def _press_classic(element: Element) -> bool:
    """A classic Windows button, told it was clicked the way a click tells it. UI Automation would bring its window to the front."""
    import win32con
    import win32gui

    button = int(element.raw.CurrentNativeWindowHandle or 0)
    if not button or win32gui.GetClassName(button) != "Button" or not (parent := win32gui.GetParent(button)):
        return False
    style = win32gui.GetWindowLong(button, win32con.GWL_STYLE) & 0xF
    if style == win32con.BS_AUTOCHECKBOX:
        checked = win32gui.SendMessageTimeout(button, win32con.BM_GETCHECK, 0, 0, win32con.SMTO_ABORTIFHUNG, 3000)[1]
        win32gui.PostMessage(button, win32con.BM_SETCHECK, 0 if checked else 1, 0)
    elif style not in (win32con.BS_PUSHBUTTON, win32con.BS_DEFPUSHBUTTON):
        return False
    number = win32gui.GetDlgCtrlID(button) & 0xFFFF
    win32gui.PostMessage(parent, win32con.WM_COMMAND, (win32con.BN_CLICKED << 16) | number, button)
    return True


def _act_now(look: Look, element: Element, action: str, text: str) -> str:
    import comtypes

    _checked(look.window.id)
    try:
        if _clip(element.raw.CurrentName, 160) != element.name or not element.raw.CurrentIsEnabled:
            raise ToolError("that has changed since you looked, or is greyed out now; look again with app_look")
        if element.raw.CurrentProcessId != look.window.pid:
            raise ToolError("that belongs to another program")
        if action == "scroll_to":
            found = _pattern(element, "scroll")
            if not found:
                raise ToolError("that cannot be scrolled to")
            found.ScrollIntoView()
            return "Scrolled to it."
        if action == "set_text":
            if element.password or element.raw.CurrentIsPassword:
                raise ToolError("that is a password field; ask the person to fill it in")
            found = _pattern(element, "value")
            if not found or found.CurrentIsReadOnly:
                raise ToolError("that takes no text")
            found.SetValue(text)
            return "Set the text."
        if _press_classic(element):
            return "Pressed it."
        for which in ("invoke", "toggle", "select", "expand", "legacy"):
            if which not in element.can:
                continue
            found = _pattern(element, which)
            if not found:
                continue
            if which == "expand":
                found.Collapse() if found.CurrentExpandCollapseState == 1 else found.Expand()
            else:
                getattr(found, {"invoke": "Invoke", "toggle": "Toggle", "select": "Select", "legacy": "DoDefaultAction"}[which])()
            return "Pressed it."
        raise ToolError("that cannot be pressed")
    except comtypes.COMError as exc:
        raise ToolError(f"Windows refused that ({exc.hresult & 0xFFFFFFFF:#x}); the window may have changed: look again with app_look") from exc


def described(inp: dict) -> str:
    """'notepad.exe: press button "Save"', for the approval question and the permission rules. Says so when it is not known."""
    element = look = None
    for (session, window), candidate in _looks.items():
        if session == toolspec.current_session() and window == str(inp.get("window") or ""):
            look, element = candidate, candidate.elements.get(str(inp.get("element") or "").strip("[]"))
    action = str(inp.get("action") or "")
    if look is None or element is None:
        return f"unknown program: {action}"
    return f"{look.window.program}: {action} {element.kind} \"{element.name}\""


# ---- the tools ------------------------------------------------------------------------------------
async def _list(inp: dict, *, workspace=None, instance_id=None, device_tier=None) -> str:
    _may_use(instance_id)
    found = await _run(_windows)
    if found:
        return "\n".join(f"{w.id}  {w.program}  \"{w.title}\"" for w in found)
    names = ", ".join(sorted(allowed()))
    return f"No open windows of the programs you may use ({names})." if names else "No program has been allowed yet (Agents page, Windows programs)."


async def _look_tool(inp: dict, *, workspace=None, instance_id=None, device_tier=None) -> str:
    from bot.agent_runtime import vision

    _may_use(instance_id)
    look, text = await _run(_look_now, inp.get("window"), toolspec.current_session())
    _keep(look)
    turn = vision.shown.get()
    if turn is not None and turn.model_sees and inp.get("picture", True) is not False:
        try:
            data = await _run(_picture, look.window.hwnd)
        except ToolError:
            raise
        except Exception:  # noqa: BLE001 - the list is what matters; some windows cannot be drawn
            data = None
        text += "\n" + (turn.offer_bytes(data, f"window {look.window.id}") if data else "(no picture: the window is minimized or draws nothing)")
    return text


async def _act(inp: dict, *, workspace=None, instance_id=None, device_tier=None) -> str:
    _may_use(instance_id)
    action, session = str(inp.get("action") or ""), toolspec.current_session()
    if action not in ACTIONS:
        raise ToolError(f"action must be one of {', '.join(ACTIONS)}")
    look = _looks.get((session, str(inp.get("window") or "")))
    if look is None:
        raise ToolError("look at the window with app_look first")
    element = look.elements.get(str(inp.get("element") or "").strip("[]"))
    if element is None:
        raise ToolError("there is no such number in what app_look listed last; every look gives new numbers")
    text = str(inp.get("text") or "")
    if len(text) > MAX_TEXT:
        raise ToolError(f"text can be at most {MAX_TEXT:,} characters")
    what = described(inp)
    done = await _run(_act_now, look, element, action, text)
    from bot import db

    await asyncio.to_thread(db.log_audit, actor=f"agent:{instance_id if instance_id is not None else 'local'}", action="app_act",
                            detail=what[:300])
    await asyncio.sleep(0.4)                                 # let the program react before looking
    try:
        after, view = await _run(_look_now, look.window.id, session)
    except ToolError as exc:
        _looks.pop((session, look.window.id), None)
        return f"{done} ({exc})"
    _keep(after)
    return f"{done} The window now (new numbers):\n{view}"


def _schema(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"name": name, "description": description,
            "input_schema": {"type": "object", "properties": properties, "required": required}}


def register_all() -> None:
    window = {"window": {"type": "string", "description": "The window's id from app_windows, e.g. win-1a2b3c."}}

    def add(schema: dict, handler, *, read_only: bool) -> None:
        toolspec.register(schema, toolspec.ToolSpec(schema["name"], "read" if read_only else "execute", read_only=read_only,
                                                    max_output_chars=16_000, origin="registered"), handler, enabled=enabled)

    add(_schema("app_windows", "List the open windows of the Windows programs you may use.", {}, []), _list, read_only=True)
    add(_schema("app_look", "Look at one window of a Windows program: a numbered list of its buttons, fields and texts, and a "
                "picture if you can look at one.",
                {**window, "picture": {"type": "boolean", "description": "false leaves the picture out."}}, ["window"]),
        _look_tool, read_only=True)
    add(_schema("app_act", "Use one numbered thing in a window you looked at: press it (buttons, menus, checkboxes, list items), "
                "set_text (replaces what the field contains) or scroll_to it. Returns the window afterwards, with new numbers.",
                {**window, "element": {"type": "string", "description": "The number from the last list, e.g. 7.3."},
                 "action": {"type": "string", "enum": list(ACTIONS)}, "text": {"type": "string", "description": "For set_text."}},
                ["window", "element", "action"]), _act, read_only=False)


register_all()
