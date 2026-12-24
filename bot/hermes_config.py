"""Reads/writes the `delegation:` section of Hermes Agent's own
config.yaml — a third-party file AgenticBotPlatform does not own.

This is deliberately narrow: only the `delegation` mapping is ever
touched, and only the keys explicitly passed to set_delegation() are
changed — every other key/section, comment, and formatting choice in the
user's real config is preserved byte-for-byte via ruamel.yaml's
round-trip loader (a plain yaml.safe_load()/safe_dump() round trip would
silently strip every one of Hermes's own extensive inline comments, which
this project's own cli-config.yaml.example shows are load-bearing
documentation, not decoration).

Until Phase 5 of the Hermes-swarm plan (per-instance HERMES_HOME) lands,
every hermes_gateway-backed bot instance on this machine shares this one
file — a change here affects every one of them, not just the instance
`configure_delegation()` was called for. This is an honestly-documented
limitation, not silently pretended away (see bot/mcp_server.py's
configure_delegation docstring).
"""

from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Any, Optional

from bot import fsutil

logger = logging.getLogger("bot.hermes_config")


def _default_hermes_home() -> Path:
    """Where Hermes itself resolves its home directory when no explicit
    override is given — mirrors hermes_constants.py's own
    get_hermes_home() resolution EXACTLY: HERMES_HOME env var first (this
    process's own env, not a spawned child's — matches what Hermes's own
    code does when nothing else overrides it), then the platform-native
    default. Found the hard way: an earlier version of this module
    hardcoded ~/.hermes/config.yaml unconditionally, which is Hermes's
    *nix default but NOT its Windows default (%LOCALAPPDATA%\\hermes) —
    a real config.yaml write on a Windows machine silently landed in a
    file the real, already-running Hermes process never reads."""
    env_home = os.environ.get("HERMES_HOME", "").strip()
    if env_home:
        return Path(env_home)
    if sys.platform == "win32":
        local_appdata = os.environ.get("LOCALAPPDATA", "").strip()
        base = Path(local_appdata) if local_appdata else Path.home() / "AppData" / "Local"
        return base / "hermes"
    return Path.home() / ".hermes"


HERMES_CONFIG_PATH = _default_hermes_home() / "config.yaml"

_DELEGATION_KEYS = (
    "provider",
    "model",
    "max_concurrent_children",
    "max_spawn_depth",
    "subagent_auto_approve",
    "reasoning_effort",
)

# Confirmed against the real installed Hermes Agent source
# (hermes_cli/config_defaults.py, agent/reasoning_effort.py): Hermes
# already has this whole feature natively — a global agent.reasoning_effort
# (the manager/orchestrator's own effort), plus the sibling
# delegation.reasoning_effort key above (children's effort). Nothing here
# reimplements Hermes's own real ladder (see bot/effort.py) or its
# per-provider clamping — this module only reads/writes the two config
# keys, exactly like it already does for delegation.provider/model.
_AGENT_KEYS = ("reasoning_effort",)


def _yaml():
    from ruamel.yaml import YAML

    y = YAML(typ="rt")  # round-trip: preserves comments, key order, quoting style
    y.preserve_quotes = True
    y.indent(mapping=2, sequence=4, offset=2)
    return y


def _config_path(hermes_home: Optional[str] = None) -> Path:
    """`hermes_home`/config.yaml when given (a Phase-5-isolated instance's
    own Hermes home — matches Hermes's own HERMES_HOME resolution order,
    explicit override first), else the shared machine-wide default every
    non-isolated hermes_gateway instance still uses."""
    if hermes_home:
        return Path(hermes_home).expanduser() / "config.yaml"
    return HERMES_CONFIG_PATH


def _load_yaml_or_empty(path: Path, yaml) -> dict[str, Any]:
    if not path.is_file():
        path.parent.mkdir(parents=True, exist_ok=True)
        return {}
    with path.open(encoding="utf-8") as f:
        return yaml.load(f) or {}


def _atomic_write_yaml(path: Path, data: dict, yaml) -> None:
    tmp_path = path.with_suffix(".yaml.tmp")
    with tmp_path.open("w", encoding="utf-8") as f:
        yaml.dump(data, f)
    fsutil.replace(tmp_path, path)  # atomic on the same filesystem


def read_delegation_config(hermes_home: Optional[str] = None) -> dict[str, Any]:
    """The current `delegation:` section, or {} if the file or section
    doesn't exist yet (Hermes has never been run, or delegation has never
    been configured — both mean "everything at Hermes's own defaults")."""
    path = _config_path(hermes_home)
    if not path.is_file():
        return {}
    try:
        yaml = _yaml()
        with path.open(encoding="utf-8") as f:
            data = yaml.load(f) or {}
        return dict(data.get("delegation") or {})
    except Exception as exc:
        logger.warning("read_delegation_config: failed to read %s: %s", path, exc)
        return {}


def set_delegation_config(
    *,
    provider: Optional[str] = None,
    model: Optional[str] = None,
    max_concurrent_children: Optional[int] = None,
    max_spawn_depth: Optional[int] = None,
    subagent_auto_approve: Optional[bool] = None,
    reasoning_effort: Optional[str] = None,
    hermes_home: Optional[str] = None,
    actor: str = "dashboard",
) -> dict[str, Any]:
    """Merges only the given (non-None) keys into Hermes's own
    `delegation:` section and writes the file back atomically
    (tmp-then-replace), preserving everything else in the file exactly as
    it was. Returns the resulting delegation dict. Creates the config file
    fresh (containing only this one section) if it doesn't exist yet —
    Hermes merges a partial config over its own built-in defaults, the
    same as a user hand-seeding cli-config.yaml.example's documented
    shape. Pass `hermes_home` for a Phase-5-isolated instance to target
    its own config.yaml instead of the shared default."""
    from bot import db

    changes = {
        k: v
        for k, v in {
            "provider": provider,
            "model": model,
            "max_concurrent_children": max_concurrent_children,
            "max_spawn_depth": max_spawn_depth,
            "subagent_auto_approve": subagent_auto_approve,
            "reasoning_effort": reasoning_effort,
        }.items()
        if v is not None
    }
    if not changes:
        return read_delegation_config(hermes_home)

    path = _config_path(hermes_home)
    yaml = _yaml()
    data = _load_yaml_or_empty(path, yaml)

    delegation = data.get("delegation")
    if delegation is None:
        delegation = {}
        data["delegation"] = delegation
    delegation.update(changes)

    _atomic_write_yaml(path, data, yaml)

    db.log_audit(actor=actor, action="hermes_delegation_config", detail=f"{path}: {changes}")
    logger.info("delegation config updated at %s: %s", path, changes)
    return dict(delegation)


def read_agent_config(hermes_home: Optional[str] = None) -> dict[str, Any]:
    """The current `agent:` section's reasoning_effort — Hermes's own
    manager/orchestrator effort level, distinct from delegation's (its
    children's effort). {} if never configured (Hermes's own default
    applies)."""
    path = _config_path(hermes_home)
    if not path.is_file():
        return {}
    try:
        yaml = _yaml()
        with path.open(encoding="utf-8") as f:
            data = yaml.load(f) or {}
        agent = dict(data.get("agent") or {})
        return {k: v for k, v in agent.items() if k in _AGENT_KEYS}
    except Exception as exc:
        logger.warning("read_agent_config: failed to read %s: %s", path, exc)
        return {}


def set_agent_config(
    *,
    reasoning_effort: Optional[str] = None,
    hermes_home: Optional[str] = None,
    actor: str = "dashboard",
) -> dict[str, Any]:
    """Merges only the given (non-None) keys into Hermes's own top-level
    `agent:` section — the manager/orchestrator's OWN effort, as opposed
    to set_delegation_config's `delegation.reasoning_effort` (its
    children's). Same comment-preserving round-trip write as
    set_delegation_config; only the `reasoning_effort` key is ever
    touched here, everything else under `agent:` (and the rest of the
    file) is left exactly as it was."""
    from bot import db

    changes = {k: v for k, v in {"reasoning_effort": reasoning_effort}.items() if v is not None}
    if not changes:
        return read_agent_config(hermes_home)

    path = _config_path(hermes_home)
    yaml = _yaml()
    data = _load_yaml_or_empty(path, yaml)

    agent = data.get("agent")
    if agent is None:
        agent = {}
        data["agent"] = agent
    agent.update(changes)

    _atomic_write_yaml(path, data, yaml)

    db.log_audit(actor=actor, action="hermes_agent_config", detail=f"{path}: {changes}")
    logger.info("agent config updated at %s: %s", path, changes)
    return dict(agent)


def register_agenticbotplatform_mcp_server(
    *,
    hermes_home: Optional[str] = None,
    dashboard_token: Optional[str] = None,
    actor: str = "dashboard",
) -> dict[str, Any]:
    """Registers AgenticBotPlatform's own MCP control server (bot/mcp_server.py)
    into this Hermes instance's `mcp_servers:` section under the name
    "agenticbotplatform", pointing at this project's own top-level .venv python
    (see envfile.stable_python_executable) rather than sys.executable —
    mirrors bot/desktop.py's register_self_mcp() for Claude Desktop
    (same fix, same reason: sys.executable would resolve to the
    Tauri-bundled copy in production, and a long-lived MCP server
    subprocess spawned from it can block the next `cargo tauri build`
    with a Windows file-in-use error — confirmed live, this exact
    failure blocked a real deploy in this project's history), adapted to
    Hermes's `mcp_servers:` (snake_case) config key rather than Claude
    Desktop's `mcpServers` (camelCase) claude_desktop_config.json.

    This is what completes the "Hermes can organize swarms too" half of
    the Hermes-swarm plan: a Hermes agent already gets its own delegate_task
    for spawning its own children (Phase 3), but had no way to reach
    OTHER AgenticBotPlatform bot_instances (a different Hermes worker, or a
    Claude-backed one) the way Claude itself can via this same MCP
    server, or an `api`-backend agent can via delegate_to_instance
    (Phase 4). Registering this server gives a Hermes agent — mid-turn,
    via its own native MCP client, the exact mechanism real installs
    already use for the "agentic_toolkit" entry — direct access to
    ask_instance/run_swarm/dispatch_swarm_goal/list_available_models/
    create_bot_instance/configure_delegation, closing the loop in both
    directions.

    Idempotent — re-running overwrites the one "agenticbotplatform" entry (so it
    stays correct after a token rotation). Takes effect only once this
    instance's Hermes gateway process is restarted — `mcp_servers` are
    read at gateway startup, not hot-reloaded — so the caller is expected
    to evict/reconnect the backend afterward (see the dashboard route
    this backs, which does exactly that)."""
    from bot import db
    from bot.envfile import stable_python_executable

    python = stable_python_executable()
    project_root = str(_project_root())
    env_vars = {"PYTHONPATH": project_root}
    if dashboard_token:
        env_vars["DASHBOARD_TOKEN"] = dashboard_token

    path = _config_path(hermes_home)
    yaml = _yaml()
    data = _load_yaml_or_empty(path, yaml)

    mcp_servers = data.get("mcp_servers")
    if mcp_servers is None:
        mcp_servers = {}
        data["mcp_servers"] = mcp_servers
    mcp_servers["agenticbotplatform"] = {
        "command": python,
        "args": ["-m", "bot.mcp_server"],
        "env": env_vars,
        "timeout": 180,
        "connect_timeout": 60,
    }

    _atomic_write_yaml(path, data, yaml)

    db.log_audit(actor=actor, action="hermes_mcp_register", detail=f"{path}: agenticbotplatform -> {python}")
    logger.info("registered agenticbotplatform MCP server at %s -> %s", path, python)
    return {"name": "agenticbotplatform", "command": python, "config_path": str(path)}


def is_agenticbotplatform_mcp_registered(hermes_home: Optional[str] = None) -> bool:
    """Whether this instance's Hermes config currently has the
    "agenticbotplatform" entry under `mcp_servers:` — i.e. whether
    register_agenticbotplatform_mcp_server() has been run for it (and not since
    unregistered). Read-only, no write, so safe to call on every
    dashboard render. Does NOT reflect whether the instance's live
    gateway process has actually picked up the change yet — mcp_servers
    are read at gateway startup, so a freshly-registered entry only takes
    effect after the next spawn (see register_agenticbotplatform_mcp_server's
    docstring); this only reports what the config FILE says."""
    path = _config_path(hermes_home)
    if not path.is_file():
        return False
    try:
        yaml = _yaml()
        with path.open(encoding="utf-8") as f:
            data = yaml.load(f) or {}
    except Exception as exc:
        logger.warning("is_agenticbotplatform_mcp_registered: failed to read %s: %s", path, exc)
        return False
    return "agenticbotplatform" in (data.get("mcp_servers") or {})


def unregister_agenticbotplatform_mcp_server(hermes_home: Optional[str] = None, actor: str = "dashboard") -> bool:
    """Removes the "agenticbotplatform" entry from this instance's `mcp_servers:`
    section, if present. Returns whether an entry was actually removed.
    Same "takes effect on next gateway spawn" caveat as registering —
    the caller is expected to evict/reconnect the backend afterward."""
    from bot import db

    path = _config_path(hermes_home)
    if not path.is_file():
        return False
    yaml = _yaml()
    data = _load_yaml_or_empty(path, yaml)
    mcp_servers = data.get("mcp_servers") or {}
    if "agenticbotplatform" not in mcp_servers:
        return False
    del mcp_servers["agenticbotplatform"]
    _atomic_write_yaml(path, data, yaml)
    db.log_audit(actor=actor, action="hermes_mcp_unregister", detail=f"{path}: removed agenticbotplatform")
    logger.info("unregistered agenticbotplatform MCP server at %s", path)
    return True


def _project_root():
    from bot.envfile import CODE_ROOT

    return CODE_ROOT
