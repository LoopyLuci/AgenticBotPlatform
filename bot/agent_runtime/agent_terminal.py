"""Interactive terminals for agents: run a program that expects a person at a keyboard, see its screen, answer it.

`run_shell` gives a program no input, so an installer that asks a question, a debugger, a REPL or a full-screen program hangs
until the timeout. These tools hold such a program open in a real terminal (ConPTY through pywinpty on Windows, `pty`
elsewhere) and show the agent what a person would see (term_screen.py).

    terminal_open(command)             start it, returns the screen
    terminal_send(id, text, keys)      type text, then press named keys; returns the screen
    terminal_read(id, wait_for)        look again, or wait for something to appear; without an id, list the terminals
    terminal_close(id)                 stop it and everything it started

Off by default: `native_agent.terminal.enabled`, a switch on the Agents page.

**Same limits as run_shell.** Opening and typing ask for approval like a command does. The program starts in the same cell (a
job object / its own process group) with the same scrubbed environment, and the sandboxes that cannot hold an open program
(docker, ssh, wsl, or no network) refuse it. Whatever the rules say about `run_shell` counts here too, see
`permissions.py`: a deny or ask rule is matched against the line being typed, also when it is typed in pieces. A line that
was edited with other keys (arrows, Tab, history) can no longer be known, so no allow rule covers sending it.
"""
from __future__ import annotations

import asyncio
import atexit
import os
import re
import secrets
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Optional

from bot.agent_runtime import sandbox, toolspec
from bot.agent_runtime.errors import ToolError
from bot.agent_runtime.term_screen import Screen

MAX_PER_SESSION = 4
MAX_TOTAL = 16
MAX_TEXT = 8000
DEFAULT_IDLE_MINUTES = 30
QUIET_S = 0.3                   # the screen counts as settled after this long without output
MAX_WAIT_S = 60
SCROLL_SHOWN = 200              # how many scrolled-off lines one look returns

KEYS = {
    "enter": "\r", "tab": "\t", "shift-tab": "\x1b[Z", "escape": "\x1b", "backspace": "\x7f", "space": " ",
    "up": "\x1b[A", "down": "\x1b[B", "right": "\x1b[C", "left": "\x1b[D", "home": "\x1b[H", "end": "\x1b[F",
    "page-up": "\x1b[5~", "page-down": "\x1b[6~", "insert": "\x1b[2~", "delete": "\x1b[3~",
    "f1": "\x1bOP", "f2": "\x1bOQ", "f3": "\x1bOR", "f4": "\x1bOS", "f5": "\x1b[15~", "f6": "\x1b[17~",
    "f7": "\x1b[18~", "f8": "\x1b[19~", "f9": "\x1b[20~", "f10": "\x1b[21~", "f11": "\x1b[23~", "f12": "\x1b[24~",
    **{f"ctrl-{c}": chr(ord(c) - 96) for c in "abcdefghijklmnopqrstuvwxyz"},
}
_NEW_LINE_KEYS = ("enter", "ctrl-c", "ctrl-d", "ctrl-j", "ctrl-m")

# The first program in the terminal. It waits, without showing anything, until ABP has put it in its job object, so nothing
# the command starts can be outside; then it runs the command the way run_shell does. Ctrl+C is the command's to answer:
# this program ignores it, and undoes "ignore Ctrl+C", which programs hand down to what they start.
_LAUNCHER = """
import ctypes, msvcrt, os, signal, subprocess
signal.signal(signal.SIGINT, signal.SIG_IGN)
ctypes.windll.kernel32.SetConsoleCtrlHandler(None, False)
command = os.environ.pop("ABP_TERMINAL_COMMAND")
while msvcrt.getwch() != "\\r":
    pass
code = subprocess.call(command, shell=True)
os._exit(code if code < 2 ** 31 else code - 2 ** 32)
"""


# ---- configuration ---------------------------------------------------------------------------
def _config() -> dict:
    try:
        from bot.config import config

        return ((config.current.get("native_agent") or {}).get("terminal")) or {}
    except Exception:  # noqa: BLE001
        return {}


def enabled() -> bool:
    return bool(_config().get("enabled", False))


def idle_seconds() -> float:
    try:
        return max(1.0, float(_config().get("idle_minutes", DEFAULT_IDLE_MINUTES))) * 60
    except (TypeError, ValueError):
        return DEFAULT_IDLE_MINUTES * 60.0


# ---- one terminal ----------------------------------------------------------------------------
class Terminal:
    def __init__(self, session: str, command: str, cwd: Path, cols: int, rows: int) -> None:
        self.id = "term-" + secrets.token_hex(3)
        self.session, self.command = session, command
        self.started = self.last_used = time.monotonic()
        self.screen = Screen(cols, rows)
        self.exit_code: Optional[int] = None
        self.line = ""                          # what has been typed since the last Enter
        self.edited = False                     # ... unless other keys changed it in ways nobody can follow
        self._lock = threading.Lock()
        self._last_output = time.monotonic()
        self._output = 0
        self._done = threading.Event()
        self.cell = sandbox.terminal_cell(command)
        try:
            self._start(cwd, cols, rows)
        except BaseException:
            self.cell.close()
            raise
        threading.Thread(target=self._pump, name=f"abp-{self.id}", daemon=True).start()

    # ---- the program ----------------------------------------------------------------------
    def _start(self, cwd: Path, cols: int, rows: int) -> None:
        env = sandbox.build_env()
        if os.name == "nt":
            try:
                from winpty import PtyProcess
            except ImportError as exc:
                raise ToolError("terminals need the pywinpty package, which is not installed here") from exc

            env["ABP_TERMINAL_COMMAND"] = self.command
            # The base interpreter: a virtual environment's python.exe only starts the real one, outside our job.
            python = getattr(sys, "_base_executable", None) or sys.executable
            self._pty = PtyProcess.spawn([python, "-I", "-S", "-c", _LAUNCHER], cwd=str(cwd), env=env, dimensions=(rows, cols))
            self.pid = int(self._pty.pid)
            try:
                self.cell.admit(self.pid)
            except OSError:
                self._pty.terminate(force=True)
                raise
            self._pty.write("\r")
            return
        import fcntl
        import pty
        import struct
        import termios

        env.setdefault("TERM", "xterm-256color")
        self._fd, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))
        try:
            self._proc = subprocess.Popen(["/bin/sh", "-c", self.command], stdin=slave, stdout=slave, stderr=slave, cwd=str(cwd),
                                          env=env, close_fds=True, start_new_session=True)
        except OSError:
            os.close(self._fd)
            raise
        finally:
            os.close(slave)
        self.pid = self._proc.pid
        self.cell.admit(self.pid)

    def _read(self) -> str:
        """The next output, or "" at the end."""
        if os.name == "nt":
            while True:
                data = self._pty.read(65536)
                if data:
                    return data
                if not self._pty.isalive():
                    return ""
                time.sleep(0.02)
        return self._decode(os.read(self._fd, 65536))

    def _decode(self, data: bytes) -> str:
        import codecs

        if not hasattr(self, "_decoder"):
            self._decoder = codecs.getincrementaldecoder("utf-8")("replace")
        return self._decoder.decode(data) or ("\0" if data else "")      # half a character is not the end

    def _write(self, text: str) -> None:
        if os.name == "nt":
            self._pty.write(text)
        else:
            data = text.encode()
            while data:
                data = data[os.write(self._fd, data):]

    def _pump(self) -> None:
        try:
            while True:
                data = self._read()
                if not data:
                    break
                with self._lock:
                    self.screen.feed(data)
                    replies = self.screen.take_replies()
                    self._output += 1
                    self._last_output = time.monotonic()
                if replies:
                    self._write(replies)
        except (EOFError, OSError, ValueError):
            pass
        finally:
            try:
                self.exit_code = self._pty.wait() if os.name == "nt" else self._proc.wait()
            except Exception:  # noqa: BLE001 - the end is known, its number is not
                self.exit_code = -1 if self.exit_code is None else self.exit_code
            self._done.set()

    # ---- using it --------------------------------------------------------------------------
    @property
    def running(self) -> bool:
        return not self._done.is_set()

    def send(self, text: str, keys: list[str]) -> None:
        self.last_used = time.monotonic()
        self._write(text.replace("\r\n", "\r").replace("\n", "\r") + "".join(KEYS[k] for k in keys))
        self.line, self.edited = after_typing(self.line, self.edited, text, keys)

    async def settle(self, wait_s: float, wait_for: str = "") -> bool:
        """Wait until the output pauses (or `wait_for` shows), at most `wait_s`. True if the text was seen."""
        deadline = time.monotonic() + wait_s
        begun = self._output
        while True:
            now = time.monotonic()
            with self._lock:
                seen = bool(wait_for) and (wait_for in self.screen.text() or any(wait_for in r for r in self.screen.scrolled))
                quiet = self._output > begun and now - self._last_output >= QUIET_S
            if seen or not self.running or now >= deadline or (quiet and not wait_for):
                return seen
            await asyncio.sleep(0.05)

    def view(self) -> str:
        self.last_used = time.monotonic()
        with self._lock:
            lines, lost = self.screen.take_scrolled()
            shown, x, y = self.screen.text(), self.screen.x + 1, self.screen.y + 1
        state = "running" if self.running else f"ended with code {self.exit_code}"
        parts = [f"[{self.id}: {state}, cursor at line {y}, column {x}]"]
        lost += max(0, len(lines) - SCROLL_SHOWN)
        if lost:
            parts.append(f"({lost} earlier lines not shown)")
        if lines:
            parts += ["--- scrolled off since the last look ---", *lines[-SCROLL_SHOWN:]]
        parts += ["--- screen ---", shown or "(empty)"]
        return "\n".join(parts)

    def close(self) -> None:
        self.cell.kill(f"closed {self.id}")
        try:
            if os.name == "nt":
                self._pty.close(force=True)
            elif self._done.wait(2):
                os.close(self._fd)
            else:
                os.killpg(self.pid, signal.SIGKILL)
        except Exception:  # noqa: BLE001 - the cell is what guarantees it is gone
            pass


def after_typing(line: str, edited: bool, text: str, keys: list[str]) -> tuple[str, bool]:
    """The unfinished line, and whether it can still be known, after typing `text` and pressing `keys`."""
    for ch in text.replace("\r\n", "\n"):
        if ch in "\r\n\x03\x04":
            line, edited = "", False
        elif ch < " " or ch == "\x7f":
            edited = True
        else:
            line += ch
    for key in keys:
        if key in _NEW_LINE_KEYS:
            line, edited = "", False
        elif key == "space":
            line += " "
        elif key == "backspace" and not edited:
            line = line[:-1]
        else:
            edited = True
    return line[-MAX_TEXT:], edited


# ---- every terminal --------------------------------------------------------------------------
_terminals: dict[str, Terminal] = {}
_watch: Optional[asyncio.Task] = None


def typed(term_id: str, tool_input: dict) -> tuple[str, bool]:
    """(the line as it stands with this call's text added, whether that is all there is to it). For the permission rules."""
    term = _terminals.get(str(term_id))
    line, edited = (term.line, term.edited) if term else ("", True)
    text = str(tool_input.get("text") or "")
    try:
        keys = _keys(tool_input.get("keys"))
    except ToolError:
        return line + text, False
    whole = line + text
    known = not edited and not any((ch < " " and ch not in "\r\n") or ch == "\x7f" for ch in text)
    for key in keys:
        if key == "space":
            whole += " "
        elif key == "backspace":
            whole = whole[:-1]
        elif key not in _NEW_LINE_KEYS:
            known = False
    return whole, known


def close_session(session: Optional[str] = None) -> int:
    name = session or toolspec.current_session()
    victims = [t for t in list(_terminals.values()) if t.session == name]
    for term in victims:
        _drop(term)
    return len(victims)


def close_all() -> None:
    for term in list(_terminals.values()):
        _drop(term)


atexit.register(close_all)


def _drop(term: Terminal) -> None:
    _terminals.pop(term.id, None)
    term.close()


def reap_idle(now: Optional[float] = None) -> int:
    now = time.monotonic() if now is None else now
    stale = [t for t in list(_terminals.values()) if now - t.last_used > idle_seconds()]
    for term in stale:
        _drop(term)
    return len(stale)


async def _idle_watch() -> None:
    while _terminals:
        await asyncio.sleep(30)
        await asyncio.to_thread(reap_idle)


def _ensure_watch() -> None:
    global _watch
    loop = asyncio.get_running_loop()
    if _watch is None or _watch.done() or _watch.get_loop() is not loop:
        _watch = loop.create_task(_idle_watch())


# ---- the tools -------------------------------------------------------------------------------
def _number(value, default: int, low: int, high: int, what: str) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ToolError(f"{what} must be a number")
    return max(low, min(high, int(value)))


def _keys(value) -> list[str]:
    if value in (None, ""):
        return []
    names = [value] if isinstance(value, str) else value
    if not isinstance(names, list) or len(names) > 100:
        raise ToolError("keys must be a list of at most 100 key names")
    out = []
    for name in names:
        key = re.sub(r"[\s_+]+", "-", str(name).strip().lower())
        key = {"return": "enter", "esc": "escape", "pageup": "page-up", "pagedown": "page-down", "del": "delete"}.get(key, key)
        if key not in KEYS:
            raise ToolError(f"unknown key {name!r}. Known: {', '.join(k for k in KEYS if not k.startswith('ctrl-'))}, ctrl-a to ctrl-z")
        out.append(key)
    return out


def _get(term_id) -> Terminal:
    term = _terminals.get(str(term_id or ""))
    if term is None or term.session != toolspec.current_session():
        raise ToolError(f"no open terminal {term_id!r}; terminal_read without an id lists them")
    return term


async def _open(inp: dict, *, workspace=None, instance_id=None, device_tier=None) -> str:
    from bot.agent_runtime import shell

    command = inp.get("command")
    if not isinstance(command, str) or not command.strip():
        raise ToolError("command can't be empty")
    reason = sandbox.terminal_refusal()
    if reason:
        raise ToolError(f"a terminal can't be opened: {reason}. Use run_shell for commands that need no answers.")
    session = toolspec.current_session()
    if len(_terminals) >= MAX_TOTAL or sum(1 for t in _terminals.values() if t.session == session) >= MAX_PER_SESSION:
        raise ToolError(f"too many open terminals (at most {MAX_PER_SESSION} here); close one with terminal_close first")
    cols = _number(inp.get("cols"), 100, 40, 240, "cols")
    rows = _number(inp.get("rows"), 30, 10, 100, "rows")
    cwd = shell._resolve_cwd(Path(workspace), inp.get("cwd"))
    try:
        term = await asyncio.to_thread(Terminal, session, command, cwd, cols, rows)
    except OSError as exc:
        raise ToolError(f"could not start the terminal: {exc}") from exc
    _terminals[term.id] = term
    _ensure_watch()
    await term.settle(_number(inp.get("wait_s"), 5, 0, MAX_WAIT_S, "wait_s"))
    return term.view()


async def _send(inp: dict, *, workspace=None, instance_id=None, device_tier=None) -> str:
    term = _get(inp.get("id"))
    text, keys = str(inp.get("text") or ""), _keys(inp.get("keys"))
    if not text and not keys:
        raise ToolError("give text to type, keys to press, or both")
    if len(text) > MAX_TEXT:
        raise ToolError(f"text can be at most {MAX_TEXT} characters; write a file for more")
    if not term.running:
        raise ToolError(f"the program has ended with code {term.exit_code}; open a new terminal to run it again")
    try:
        await asyncio.to_thread(term.send, text, keys)
    except (OSError, EOFError) as exc:
        raise ToolError(f"the program no longer takes input ({exc})") from exc
    await term.settle(_number(inp.get("wait_s"), 5, 0, MAX_WAIT_S, "wait_s"))
    return term.view()


async def _look(inp: dict, *, workspace=None, instance_id=None, device_tier=None) -> str:
    if not inp.get("id"):
        mine = [t for t in _terminals.values() if t.session == toolspec.current_session()]
        if not mine:
            return "No open terminals."
        return "\n".join(f"{t.id}  {'running' if t.running else f'ended with code {t.exit_code}'}  "
                         f"{int(time.monotonic() - t.started)}s  {t.command[:200]}" for t in mine)
    term = _get(inp.get("id"))
    wanted = str(inp.get("wait_for") or "")
    seen = await term.settle(_number(inp.get("wait_s"), 10 if wanted else 0, 0, MAX_WAIT_S, "wait_s"), wanted)
    return (f"({wanted!r} has not appeared yet)\n" if wanted and not seen else "") + term.view()


async def _close(inp: dict, *, workspace=None, instance_id=None, device_tier=None) -> str:
    term = _get(inp.get("id"))
    last = term.view()
    await asyncio.to_thread(_drop, term)
    return f"Closed {term.id}. It showed:\n{last}"


def _schema(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"name": name, "description": description,
            "input_schema": {"type": "object", "properties": properties, "required": required}}


def register_all() -> None:
    ident = {"id": {"type": "string", "description": "The terminal's id, e.g. term-1a2b3c."}}
    wait = {"wait_s": {"type": "integer", "description": "Longest wait in seconds for the output to pause (default 5, up to 60)."}}

    def add(schema: dict, handler, *, read_only: bool = False, asks: Optional[bool] = None) -> None:
        toolspec.register(schema, toolspec.ToolSpec(schema["name"], "read" if read_only else "execute", read_only=read_only,
                                                    needs_approval=asks, max_output_chars=16_000, origin="registered"),
                          handler, enabled=enabled)

    add(_schema("terminal_open",
                "Start a program that needs a person at the keyboard (an installer that asks questions, a REPL, a debugger, a "
                "full-screen program) in a real terminal and return its screen. For ordinary commands use run_shell.",
                {"command": {"type": "string"}, "cwd": {"type": "string", "description": "A folder inside the working directory."},
                 "cols": {"type": "integer"}, "rows": {"type": "integer"}, **wait}, ["command"]), _open)
    add(_schema("terminal_send",
                "Type into an open terminal, then press keys, and return the screen. Text is not submitted by itself: add "
                "keys [\"enter\"]. Key names: enter, tab, escape, backspace, up, down, left, right, home, end, page-up, "
                "page-down, f1 to f12, ctrl-a to ctrl-z.",
                {**ident, "text": {"type": "string"}, "keys": {"type": "array", "items": {"type": "string"}}, **wait}, ["id"]), _send)
    add(_schema("terminal_read",
                "Look at an open terminal's screen again, or wait until some text appears. Without an id, list your terminals.",
                {**ident, "wait_for": {"type": "string", "description": "Wait until this text is on the screen."}, **wait}, []),
        _look, read_only=True)
    add(_schema("terminal_close", "Close a terminal and stop everything it started.", ident, ["id"]), _close, asks=False)


register_all()
