"""Process control and MCP config management for Claude Desktop.

Deliberately outside the backend router: these are direct Windows/file
operations on the Desktop app itself (start/stop/restart, editing
claude_desktop_config.json), not "ask Claude something". Destructive
actions are flagged for the caller to gate behind a confirmation step —
this module does the action, the caller (handlers.py / dashboard) decides
whether to ask first.
"""

from __future__ import annotations

import glob
import json
import logging
import os
import platform
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Optional

from bot import db, envfile, fsutil
from bot.config import config

logger = logging.getLogger("bot.desktop")

PROCESS_NAME = "Claude.exe"


def _require_appdata() -> str:
    # Claude Desktop itself only ships for Windows/macOS — there is no
    # config/log directory to find on Linux. Raising here (instead of
    # quietly resolving to a bogus cwd-relative "Claude/..." path when
    # APPDATA is unset) turns every MCP-config caller below into a clear
    # "not supported on this platform" error instead of either a stray
    # file write or a confusing FileNotFoundError three layers down.
    appdata = os.environ.get("APPDATA", "")
    if not appdata:
        raise RuntimeError(
            "Claude Desktop's MCP config isn't available on this platform "
            "(no APPDATA — Claude Desktop only ships for Windows/macOS)."
        )
    return appdata


def _claude_dir() -> Path:
    """Claude Desktop's own folder: %APPDATA%\\Claude on Windows, ~/Library/Application Support/Claude on macOS.
    Raises (see _require_appdata) where Claude Desktop does not exist."""
    if platform.system() == "Darwin":
        return Path.home() / "Library" / "Application Support" / "Claude"
    return Path(_require_appdata()) / "Claude"


def _mcp_config_path() -> Path:
    return _claude_dir() / "claude_desktop_config.json"


def _mcp_log_dir() -> Path:
    return _claude_dir() / "logs"


_msix_exe: list = [None, 0.0]                                         # the path found last, and when


def _find_msix_claude_exe() -> Optional[str]:
    """Claude Desktop can also be installed as an MSIX/Store package rather
    than the legacy Squirrel installer the AnthropicClaude glob below
    covers — its install folder is versioned
    (...\\WindowsApps\\Claude_<version>_x64_...) and moves on every update,
    so the answer is kept only for ten minutes, and only while that file
    exists (asking PowerShell takes 0.7 s, and both UIs ask at every start),
    never saved into .env's CLAUDE_DESKTOP_EXE, which is exactly why that
    field stays optional: a static path would go stale the next time
    Claude Desktop auto-updates, while this keeps working across updates
    with zero maintenance."""
    if platform.system() != "Windows":
        return None
    found, at = _msix_exe
    if found and time.monotonic() - at < 600 and Path(found).exists():
        return found
    try:
        result = subprocess.run(
            [
                "powershell.exe", "-NoProfile", "-Command",
                "(Get-AppxPackage -Name 'Claude' -ErrorAction SilentlyContinue).InstallLocation",
            ],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        install_dir = result.stdout.strip()
    except Exception:
        return None
    if not install_dir or not Path(install_dir).exists():
        return None
    matches = glob.glob(str(Path(install_dir) / "**" / "claude.exe"), recursive=True)
    if not matches:
        return None
    _msix_exe[:] = [matches[0], time.monotonic()]
    return matches[0]


def find_cli_path(binary: str = "claude") -> Optional[str]:
    """Resolves the Claude Code CLI: PATH first (a real global npm
    install), then Claude Desktop's own bundled copy at
    %APPDATA%\\Claude\\claude-code\\<version>\\claude.exe. Desktop ships
    that copy for its own local-agent-mode use and never puts it on
    PATH, so without this fallback the `cli` backend looks broken even
    on a machine where a working claude.exe is sitting right there —
    same shape of fix as find_exe_path()'s MSIX fallback below."""
    found = shutil.which(binary)
    if found:
        return found
    if platform.system() != "Windows":
        return None
    appdata = os.environ.get("APPDATA", "")
    candidates = sorted(
        Path(appdata, "Claude", "claude-code").glob("*/claude.exe"),
        key=lambda p: p.parent.name,
        reverse=True,
    )
    return str(candidates[0]) if candidates else None


def install_cli(actor: str = "dashboard") -> dict[str, Any]:
    """Installs or updates the standalone Claude Code CLI via
    `npm install -g @anthropic-ai/claude-code`. Not strictly required if
    find_cli_path() already resolves Desktop's bundled copy — mainly
    useful on a machine without Desktop installed, or to get a newer CLI
    version than Desktop currently bundles. Requires npm on PATH."""
    npm = shutil.which("npm")
    if not npm:
        return {"ok": False, "output": "npm not found on PATH — install Node.js from nodejs.org, then retry."}
    try:
        result = subprocess.run(
            [npm, "install", "-g", "@anthropic-ai/claude-code"],
            capture_output=True,
            text=True,
            timeout=180,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "output": "npm install timed out after 180s"}
    except Exception as exc:
        return {"ok": False, "output": str(exc)}
    ok = result.returncode == 0
    output = ((result.stdout or "") + (result.stderr or ""))[-4000:]
    db.log_audit(actor=actor, action="cli_install", detail=f"npm install -g @anthropic-ai/claude-code -> {'ok' if ok else 'failed'}")
    return {"ok": ok, "output": output}


def find_exe_path() -> Optional[str]:
    # A configured/env path is only trusted if it still exists — Claude
    # Desktop auto-updates its versioned MSIX install folder (see
    # _find_msix_claude_exe()'s docstring), so a path saved even a few
    # updates ago silently goes stale. Falling through to auto-detection
    # instead of returning a dead path is the whole reason that resolver
    # exists; short-circuiting here on an unchecked env var defeated it.
    cfg_path = (config.current.get("desktop") or {}).get("exe_path")
    if cfg_path and Path(cfg_path).exists():
        return cfg_path
    env_path = os.environ.get("CLAUDE_DESKTOP_EXE")
    if env_path and Path(env_path).exists():
        return env_path
    local = os.environ.get("LOCALAPPDATA", "")
    candidates = glob.glob(str(Path(local) / "AnthropicClaude" / "**" / PROCESS_NAME), recursive=True)
    if candidates:
        return candidates[0]
    return _find_msix_claude_exe()


_last_pid: dict[str, Optional[int]] = {"pid": None}


def get_process() -> Optional["psutil.Process"]:  # noqa: F821
    import psutil

    from bot import procnames

    # The pid found last time, checked first: /api/overview and /api/telemetry ask every 5 s.
    known = [_last_pid["pid"]] if _last_pid["pid"] is not None else []
    for pid in (*known, *procnames.pids(lambda n: n == PROCESS_NAME.lower())):
        try:
            proc = psutil.Process(pid)
            if proc.name().lower() == PROCESS_NAME.lower():
                _last_pid["pid"] = pid
                return proc
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    _last_pid["pid"] = None
    return None


def status() -> dict[str, Any]:
    proc = get_process()
    if not proc:
        return {"running": False}
    try:
        with proc.oneshot():
            # interval=None (non-blocking): compares against psutil's own
            # last-call cache instead of sleeping 100ms synchronously here.
            # status() runs on the dashboard's asyncio event loop (see
            # api_overview()/api_telemetry() in dashboard/server.py, which
            # offload this whole call to a thread anyway) — a blocking
            # sleep here would freeze every other request and the Telegram
            # bots' long-polling for its duration on every single call.
            return {
                "running": True,
                "pid": proc.pid,
                "cpu_percent": proc.cpu_percent(interval=None),
                "memory_mb": round(proc.memory_info().rss / (1024 * 1024), 1),
                "started_at": proc.create_time(),
            }
    except Exception:
        return {"running": True, "pid": proc.pid}


def start() -> bool:
    if get_process():
        return True
    exe = find_exe_path()
    if not exe or not Path(exe).exists():
        raise FileNotFoundError(
            "could not locate Claude.exe — set desktop.exe_path in config/backends.yaml"
        )
    subprocess.Popen([exe], close_fds=True)
    db.log_connection_event(component="desktop", event="start")
    db.log_audit(actor="system", action="desktop_start", detail=exe)
    return True


def stop(grace_s: float = 5.0) -> bool:
    proc = get_process()
    if not proc:
        return True
    try:
        proc.terminate()
        proc.wait(timeout=grace_s)
    except Exception:
        try:
            proc.kill()
        except Exception:
            pass
    db.log_connection_event(component="desktop", event="stop")
    db.log_audit(actor="system", action="desktop_stop")
    return True


def restart() -> bool:
    stop()
    time.sleep(1.0)
    start()
    db.log_audit(actor="system", action="desktop_restart")
    return True


# --------------------------------------------------------- MCP servers ----

def load_mcp_config() -> dict[str, Any]:
    try:
        path = _mcp_config_path()
    except RuntimeError:   # no Claude Desktop on this platform (Linux): it has no MCP servers to list; writes still raise
        return {"mcpServers": {}, "mcpServers_disabled": {}}
    if not path.exists():
        return {"mcpServers": {}, "mcpServers_disabled": {}}
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    # setdefault() alone only fills these in when the key is ABSENT — a
    # config that ever ends up with "mcpServers": null (a plausible state
    # after an external tool or manual edit clears the section) left
    # every downstream .items()/[...] access in this module (all of which
    # go through this one function first) crashing with AttributeError/
    # KeyError instead of just seeing an empty server list. Fixed at this
    # single choke point rather than patching each call site.
    if data.get("mcpServers") is None:
        data["mcpServers"] = {}
    if data.get("mcpServers_disabled") is None:
        data["mcpServers_disabled"] = {}
    return data


def _save_mcp_config(data: dict[str, Any]) -> None:
    path = _mcp_config_path()
    tmp = path.with_suffix(".json.tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)
    fsutil.replace(tmp, path)


def list_mcp_servers() -> list[dict[str, Any]]:
    data = load_mcp_config()
    out = []
    for name, cfg in data.get("mcpServers", {}).items():
        out.append({"name": name, "enabled": True, "command": cfg.get("command", "")})
    for name, cfg in data.get("mcpServers_disabled", {}).items():
        out.append({"name": name, "enabled": False, "command": cfg.get("command", "")})
    return out


def enable_mcp(name: str) -> bool:
    data = load_mcp_config()
    if name in data["mcpServers"]:
        return True
    if name not in data["mcpServers_disabled"]:
        raise KeyError(f"unknown MCP server {name!r}")
    data["mcpServers"][name] = data["mcpServers_disabled"].pop(name)
    _save_mcp_config(data)
    db.log_mcp_event(server=name, event="enabled")
    db.log_audit(actor="dashboard", action="mcp_enable", detail=name)
    return True


def disable_mcp(name: str) -> bool:
    data = load_mcp_config()
    if name in data["mcpServers_disabled"]:
        return True
    if name not in data["mcpServers"]:
        raise KeyError(f"unknown MCP server {name!r}")
    data["mcpServers_disabled"][name] = data["mcpServers"].pop(name)
    _save_mcp_config(data)
    db.log_mcp_event(server=name, event="disabled")
    db.log_audit(actor="dashboard", action="mcp_disable", detail=name)
    return True


def register_self_mcp(actor: str = "dashboard") -> dict[str, Any]:
    """Adds this app's own control server (bot/mcp_server.py) to Claude
    Desktop's claude_desktop_config.json under the name "agentic-bot-platform",
    pointing at this project's own top-level .venv python (see
    envfile.stable_python_executable) — deliberately NOT sys.executable,
    which would resolve to whichever interpreter happens to be running
    THIS process (the Tauri-bundled copy in production, the exact
    directory `cargo tauri build` overwrites on every deploy). Claude
    Desktop can keep an MCP server subprocess alive across many turns;
    if it were spawned from the bundled copy, that live process's open
    file handles on the interpreter's DLLs can make the next build fail
    with a Windows file-in-use error — confirmed live, this exact
    failure mode blocked a real deploy in this project's history (via
    enable_hermes_swarm_tools's identical pattern, fixed the same way).
    This is what closes the loop the rest of the app is built around:
    the Telegram bot can drive Claude Desktop (ui_backend.py), and now
    Claude Desktop (or Claude Code, via the equivalent `claude mcp add`)
    can drive this app back, over MCP instead of Telegram/HTTP/GUI.

    Idempotent — re-running just overwrites the one "agentic-bot-platform" entry with
    the current python path and token, so it stays correct after a token
    rotation or a venv rebuild. Also drops a stale "telegram-agentic-bot-platform"
    entry left over from before the project was renamed. Sets PYTHONPATH
    explicitly rather than relying on an MCP client honoring a "cwd" key
    (not all do), since `-m bot.mcp_server` needs the project root
    importable regardless of what working directory the client launches it
    from.
    """
    python = envfile.stable_python_executable()
    project_root = str(envfile.CODE_ROOT)
    token = os.environ.get("DASHBOARD_TOKEN", "")
    env_vars = {"PYTHONPATH": project_root}
    if token:
        env_vars["DASHBOARD_TOKEN"] = token
    entry = {
        "command": python,
        "args": ["-m", "bot.mcp_server"],
        "cwd": project_root,
        "env": env_vars,
    }
    data = load_mcp_config()
    data.setdefault("mcpServers", {})
    data["mcpServers"]["agentic-bot-platform"] = entry
    data["mcpServers"].pop("telegram-agentic-bot-platform", None)
    data.get("mcpServers_disabled", {}).pop("agentic-bot-platform", None)
    data.get("mcpServers_disabled", {}).pop("telegram-agentic-bot-platform", None)
    _save_mcp_config(data)
    db.log_audit(actor=actor, action="mcp_self_register", detail=f"registered agentic-bot-platform -> {python}")
    return {"name": "agentic-bot-platform", "command": python, "cwd": project_root}


def tail_mcp_log(name: str, lines: int = 50) -> list[str]:
    log_dir = _mcp_log_dir()
    matches = sorted(log_dir.glob(f"*{name}*.log"), key=lambda p: p.stat().st_mtime, reverse=True)
    if not matches:
        return [f"no log file found for MCP server {name!r} in {log_dir}"]
    with open(matches[0], "r", encoding="utf-8", errors="replace") as f:
        all_lines = f.readlines()
    return [ln.rstrip("\n") for ln in all_lines[-lines:]]
