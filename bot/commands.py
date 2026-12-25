"""Platform-agnostic slash-command core — shared by Telegram (bot/handlers.py),
Discord, and Slack (bot/platforms/*.py) so all three chat platforms offer the
same in-chat settings/management commands instead of Telegram being the only
one with anything beyond a plain message relay.

Each cmd_* function takes a CmdContext plus any args and returns the reply
text — no platform-specific objects (Update, discord.Message, Slack `say`)
ever appear here. Telegram keeps its own nicer inline-keyboard confirm flow
for desktop actions in bot/handlers.py; Discord/Slack (and Telegram, as a
fallback) get a plain-text "reply with `... confirm`" flow via cmd_desktop,
since inline buttons aren't portable across all three platforms.
"""

from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Optional

from bot import db, desktop, kanban, memory, outbox, scheduler, setup_wizard, skills, slash_commands
from bot.agent_runtime import approval as agent_approval
from bot.agent_runtime import engine as agent_engine
from bot.backends.base import BackendError
from bot.config import config
from bot.router import VALID_BACKENDS, router


@dataclass
class CmdContext:
    instance_id: Optional[int]
    instance_name: str
    user_id: Any
    chat_id: Any
    actor: str
    session: dict = field(default_factory=dict)  # per-chat scratch state: project_cwd, action_type
    # Telegram forum-topic id (see /topic) — None outside a topic, and
    # always None on Discord/Slack. Makes a topic behave as its own fully
    # independent session, queue, and pause/stop scope, not just a
    # separate conversation history bucket.
    thread_id: Optional[Any] = None
    # Platform-specific "ask a human to approve this dangerous tool call"
    # hook for the agent-loop engine (bot/agent_runtime/approval.py) — set
    # by handlers.py's _ctx_from() to a closure that sends a real Telegram
    # message with ea: buttons. None on platforms/paths with no chat to
    # notify (approval then just times out and denies — see api_backend.py).
    notify_approval: Optional[Callable[[int, str, dict], Any]] = None
    # Optional "here's what's happening right now" hook for a long-running
    # api-backend tool loop — set by handlers.py to edit one status message
    # in place (thinking… → running tool X → …) instead of the chat
    # staying silent until the whole multi-tool-call turn finishes. None
    # means no live progress (every other platform, and paths with no
    # message to edit).
    progress_notify: Optional[Callable[[str], Any]] = None
    # Live reply text for a channel that can edit its own message (bot/platforms/_stream_edit.py): an async
    # callable taking a transport StreamEvent, handed to the native loop as context["stream_notify"].
    stream_notify: Optional[Callable[[Any], Any]] = None
    # Slash-command permission tiers (bot/slash_access.py). Chat-platform
    # adapters set enforce_access=True, so dispatch_command() applies the same
    # admin/user gate on every platform. Operator surfaces (the dashboard
    # terminal, the Support Bot) leave it off: they are already behind the
    # dashboard token. `scope` is "dm" or "group" (group is the stricter
    # default when a platform can't tell).
    enforce_access: bool = False
    scope: str = "group"


def _access_subject(ctx: CmdContext) -> Any:
    # Slack keeps its real (string) user id in `actor`; user_id is a 0 placeholder there.
    return ctx.user_id if ctx.user_id not in (None, 0, "") else ctx.actor


def access_denied(ctx: CmdContext, command: str) -> Optional[str]:
    """The refusal to send when this user may not run `command` here, else None."""
    if not getattr(ctx, "enforce_access", False) or ctx.instance_id is None:
        return None
    from bot import bot_instances, slash_access

    instance = bot_instances.get_instance(ctx.instance_id)
    if instance is None or slash_access.can_run(instance, _access_subject(ctx), getattr(ctx, "scope", "group"), command):
        return None
    return f"⛔ You are not authorized to run /{command}. Use /whoami to see what you can run."


async def cmd_whoami(ctx: CmdContext, args: list[str]) -> str:
    """Your slash-command tier on this bot — the command every tier may run."""
    from bot import bot_instances, slash_access

    instance = bot_instances.get_instance(ctx.instance_id) if ctx.instance_id is not None else None
    if instance is None:
        return "This chat isn't linked to a bot instance."
    who = _access_subject(ctx)
    t = slash_access.tier(instance, who)
    lines = [f"You — {instance.get('platform', '?')} ({ctx.scope})", f"User ID: {who}", f"Tier: {t}"]
    if t == "unrestricted":
        lines.append("Slash commands: all available (no admin list configured for this bot)")
    elif t == "admin":
        lines.append("Slash commands: all available")
    else:
        allowed = sorted(slash_access.allowed_commands(instance, who, ctx.scope) or [])
        lines.append("Slash commands you can run: " + ", ".join(f"/{c}" for c in allowed))
    return "\n".join(lines)


def _build_help_text() -> str:
    return "Bot Control is online.\n\n" + "\n".join(slash_commands.help_lines())


HELP_TEXT = _build_help_text()  # kept as a platform-agnostic fallback for callers with no CmdContext yet


async def cmd_help(ctx: CmdContext, args: list[str]) -> str:
    """Dynamic per-instance /help — the static HELP_TEXT above has no way
    to know which bot it's for, so it can't mention that bot's installed
    skills; this rebuilds it fresh every call instead. `args` optionally
    filters to lines containing that text, or "skills" to show only the
    skills summary — matching Hermes's own /help [skills|<filter>]."""
    if args and args[0].lower() == "skills":
        if ctx.instance_id is None:
            return "This chat isn't linked to a bot instance."
        return skills.summary(ctx.instance_id) or "No skills installed. /skills install <path>"

    lines = slash_commands.help_lines()
    if args:
        needle = " ".join(args).lower()
        lines = [ln for ln in lines if needle in ln.lower()] or [f"No commands match {needle!r}."]

    out = ["Bot Control is online.", ""]
    out.extend(lines)
    if ctx.instance_id is not None:
        skill_rows = skills.list_for_instance(ctx.instance_id)
        if skill_rows:
            out.append("")
            out.append(f"⚡ {len(skill_rows)} skill(s) installed — /skills list, or /help skills for details.")
    return "\n".join(out)


# Qualified display names for the backend-readiness list — "cli"/"ui" alone
# don't say which model family they run, unlike hermes_cli/hermes_gateway
# which already carry it.
_BACKEND_DISPLAY_NAMES = {
    "api": "claude_api",
    "cli": "claude_cli",
    "ui": "claude_ui",
    "hermes_cli": "hermes_cli",
    "hermes_gateway": "hermes_gateway",
    "custom_model": "custom_model",
    "native_agent": "native_agent",
}


async def cmd_status(ctx: CmdContext, args: list[str]) -> str:
    """Health/activity snapshot for this bot only — backend/model *setup*
    info (which backends are ready, what the default is) moved to
    /gateway, since that's about the whole install, not this one bot's
    current state, and needs family-filtering /status has no reason to
    do. See cmd_gateway below."""
    ov = db.get_overview()
    d = await asyncio.to_thread(desktop.status)
    lines = [
        f"Desktop: {'running' if d.get('running') else 'stopped'}" + (f" (pid {d['pid']})" if d.get("pid") else ""),
    ]
    if ctx.instance_id is not None:
        from bot import bot_instances

        instance = bot_instances.get_instance(ctx.instance_id)
        if instance is not None:
            label = await real_time_model_label(instance)
            lines.append(f"Model: {label}")
    lines.extend([
        f"Jobs running: {ov['jobs_running']} · queued: {ov['jobs_queued']}",
        f"Completed today: {ov['completed_today']} · failed: {ov['failed_today']}",
        f"Success rate (7d): {ov['success_rate_7d']}%",
        f"Avg duration: {ov['avg_duration_ms']}ms",
    ])
    return "\n".join(lines)


async def cmd_gateway(ctx: CmdContext, args: list[str]) -> str:
    """Backend readiness — scoped to this bot's own model family (Claude:
    api/cli/ui, or Hermes: hermes_cli/hermes_gateway), the same real
    boundary /model's picker already enforces via bot.models.BACKEND_FAMILY
    (a Hermes-backed bot has no live Claude models to show, and vice
    versa — showing the other family's readiness here would be just as
    misleading). Outside a linked chat (no bound instance) there's no
    family to scope to, so everything is shown."""
    from bot import bot_instances
    from bot.models import backend_family

    cfg = config.current
    readiness = setup_wizard.backend_readiness()

    family = None
    if ctx.instance_id is not None:
        instance = bot_instances.get_instance(ctx.instance_id)
        if instance is not None:
            family = backend_family(instance["backend"])

    if family == "hermes":
        names = ("hermes_cli", "hermes_gateway")
        default = cfg.get("default_hermes_backend") or "(not set)"
    elif family == "claude":
        names = ("api", "cli", "ui")
        default = cfg.get("default_backend")
    elif family == "custom":
        # custom_model and native_agent share one provider registry
        # (config/providers.yaml) and runtime (NativeAgentBackend) —
        # differentiated by intent (see bot/router.py's native_agent
        # branch), not by readiness. Neither has a meaningful "default"
        # concept the way Claude/Hermes's multiple backends do, so this
        # bot's own actual backend is just named directly.
        names = ("custom_model", "native_agent")
        default = instance["backend"]
    else:
        names = ("api", "cli", "ui", "hermes_cli", "hermes_gateway", "custom_model", "native_agent")
        default = cfg.get("default_backend")

    lines = [f"Default backend: {default}", "Backends:"]
    for name in names:
        info = readiness[name]
        mark = "ready" if info["ready"] else f"not set up ({info['reason']})"
        used = " · in use" if info["in_use"] else ""
        lines.append(f"  {_BACKEND_DISPLAY_NAMES[name]}: {mark}{used}")
    return "\n".join(lines)


async def cmd_backend(ctx: CmdContext, args: list[str]) -> str:
    cfg = config.current
    if not args or args[0] == "show":
        overrides = cfg.get("action_overrides", {})
        lines = [f"default: {cfg.get('default_backend')}"]
        for action, entry in overrides.items():
            lines.append(f"{action}: {entry.get('backend')} (backup: {entry.get('backup', [])})")
        return "\n".join(lines)
    if args[0] == "set" and len(args) >= 3:
        action_or_default, name = args[1], args[2]
        if name not in VALID_BACKENDS:
            return f"unknown backend {name!r}"
        if action_or_default == "default":
            config.set_value(["default_backend"], name, actor=ctx.actor)
        else:
            config.set_value(["action_overrides", action_or_default, "backend"], name, actor=ctx.actor)
        return f"Set {action_or_default} -> {name} (v{config.version})"
    return "Usage: /backend show | /backend set <action|default> <api|cli|ui|hermes_cli|hermes_gateway>"


MODEL_BACKENDS = ("api", "hermes_cli", "hermes_gateway")


async def cmd_model(ctx: CmdContext, args: list[str]) -> str:
    cfg = config.current
    if not args or args[0] == "show":
        lines = []
        for name in MODEL_BACKENDS:
            model = (cfg.get("backends", {}).get(name) or {}).get("model")
            lines.append(f"{name}: {model or '(default)'}")
        return "\n".join(lines)
    if args[0] == "set" and len(args) >= 3:
        name, model = args[1], " ".join(args[2:]).strip()
        if name not in MODEL_BACKENDS:
            return f"unknown backend {name!r} — expected one of {MODEL_BACKENDS}"
        if not model:
            return "model name can't be empty"
        from bot.models import known_models_for

        known = await known_models_for(name)
        if known and model not in known:
            return f"unknown model {model!r} for {name} — expected one of {known}"
        config.set_value(["backends", name, "model"], model, actor=ctx.actor)
        return f"Set {name} model -> {model} (v{config.version})"
    return "Usage: /model show | /model set <api|hermes_cli|hermes_gateway> <model>"


# ------------------------------------- per-instance model (Telegram picker)
# /model set <backend> <model> above changes a *global* per-backend-family
# default (config.backends.<name>.model), shared by every bot instance that
# doesn't override it — useful, but not what someone typing /model in a
# specific bot's chat almost always means. Telegram's interactive /model
# (no args, or the bare `/model <name>` shorthand — see handlers.py)
# instead reads/writes bot_instances.model, the same per-instance override
# field the dashboard's own per-bot Model dropdown already edits, scoped
# to THIS bot's actual backend only — not a picker across all three model
# backends regardless of what this bot is even connected to.

INSTANCE_MODEL_PAGE_SIZE = 6

_FREE_MODEL_RE = re.compile(r"[-:_]free$", re.IGNORECASE)


def is_free_model_id(model_id: str) -> bool:
    """Free-tier model ids follow a "...-free"/"...:free" suffix convention
    across every provider Hermes's cache has shown so far (OpenRouter,
    opencode-free, etc.) — there's no pricing metadata to check instead, so
    this is a naming-convention heuristic, not a guarantee."""
    return bool(_FREE_MODEL_RE.search(model_id))


def _sort_group(model_ids) -> list[str]:
    uniq = sorted(set(model_ids))
    free = [m for m in uniq if is_free_model_id(m)]
    paid = [m for m in uniq if not is_free_model_id(m)]
    return free + paid


async def instance_model_groups(backend: str, instance_id: Optional[int] = None) -> list[dict]:
    """Models available to `backend`, grouped by provider (Hermes's own
    cache is already keyed by provider; the Claude family has exactly one),
    each group's models sorted with free ones first. Replaces the old flat
    instance_model_options() list, which discarded the provider structure
    Hermes's cache already gives us and interleaved every provider's models
    together.

    When `instance_id` is given and `backend` is hermes_gateway, free/paid
    is resolved from that instance's own live gateway pricing data (see
    bot.models.hermes_models_with_pricing) instead of the id-suffix
    heuristic — each group then also carries "free_ids" so callers (e.g.
    instance_model_page's provider free_count) can use the real
    classification instead of re-guessing from the id string."""
    from bot.models import backend_family, live_api_models, live_custom_models, live_hermes_models

    family = backend_family(backend, "claude")
    if family == "hermes":
        if instance_id is not None:
            from bot.models import hermes_models_with_pricing

            priced, source = await hermes_models_with_pricing(instance_id)
            if priced:
                groups = []
                for name, entries in sorted(priced.items(), key=lambda kv: kv[0].lower()):
                    free_ids = {e["id"] for e in entries if e["free"]}
                    ids = sorted({e["id"] for e in entries})
                    ordered = [m for m in ids if m in free_ids] + [m for m in ids if m not in free_ids]
                    groups.append({"provider": name, "models": ordered, "free_ids": free_ids, "pricing_source": source})
                return groups
        grouped = live_hermes_models()
        if not grouped:
            return []
        return [
            {"provider": name, "models": _sort_group(models)}
            for name, models in sorted(grouped.items(), key=lambda kv: kv[0].lower())
            if models
        ]
    if family == "custom":
        grouped = await live_custom_models()
        if not grouped:
            return []
        return [
            {"provider": name, "models": _sort_group(models)}
            for name, models in sorted(grouped.items(), key=lambda kv: kv[0].lower())
            if models
        ]
    live = await live_api_models()
    return [{"provider": "anthropic", "models": _sort_group(live)}] if live else []


async def instance_model_page(instance_id: int, provider: Optional[int], page: int) -> Optional[dict]:
    """Two-level picker data: with multiple provider groups and no
    `provider` index chosen yet, returns a provider-list payload (mode
    "providers"); otherwise returns a paginated model-list payload (mode
    "models") scoped to that provider group. A backend with only one
    provider group (Claude, or a Hermes install whose cache only has one
    provider) skips straight to "models" — there's nothing to pick between."""
    from bot import bot_instances

    instance = bot_instances.get_instance(instance_id)
    if instance is None:
        return None
    backend = instance["backend"]
    groups = await instance_model_groups(backend, instance_id=instance_id)
    current_model = instance.get("model")

    if not groups:
        return {"mode": "models", "backend": backend, "provider": None, "provider_idx": None,
                "page": 0, "total_pages": 1, "models": [], "current_model": current_model,
                "has_known_list": False}

    if len(groups) > 1 and provider is None:
        providers = [
            {
                "idx": i,
                "name": g["provider"],
                "count": len(g["models"]),
                "free_count": (
                    len(g["free_ids"]) if "free_ids" in g
                    else sum(1 for m in g["models"] if is_free_model_id(m))
                ),
                "is_current": current_model in g["models"],
            }
            for i, g in enumerate(groups)
        ]
        return {"mode": "providers", "backend": backend, "providers": providers, "current_model": current_model}

    idx = provider if (provider is not None and 0 <= provider < len(groups)) else 0
    group = groups[idx]
    models = group["models"]
    total_pages = max(1, -(-len(models) // INSTANCE_MODEL_PAGE_SIZE))
    page = max(0, min(page, total_pages - 1))
    start = page * INSTANCE_MODEL_PAGE_SIZE
    return {
        "mode": "models",
        "backend": backend,
        "provider": group["provider"],
        "provider_idx": idx,
        "multi_provider": len(groups) > 1,
        "page": page,
        "total_pages": total_pages,
        "models": models[start : start + INSTANCE_MODEL_PAGE_SIZE],
        "current_model": current_model,
        "has_known_list": bool(models),
    }


async def format_model_label(backend: str, model: Optional[str]) -> str:
    """"(backend default)" for no override, "provider/model" when `model`
    is found in one of this backend's live provider groups, or the bare
    model id as a last resort (a manually-typed model that isn't in the
    live list — still worth showing, just without a provider we can't
    determine)."""
    if not model:
        return "(backend default)"
    for group in await instance_model_groups(backend):
        if model in group["models"]:
            return f"{group['provider']}/{model}"
    return model


async def real_time_model_label(instance: dict) -> str:
    """The model actually in effect for `instance` right now — an explicit
    per-instance override if one is set, otherwise the real default this
    backend will use, resolved live wherever that's genuinely knowable
    (never a generic "(backend default)" placeholder). `api`/`hermes_cli`/
    `hermes_gateway` resolve to a config value or that backend's own
    on-disk default, both real. `cli` reads the same settings.json the
    `claude` subprocess itself reads for its default model. `ui` (Claude
    Desktop's UI-selected model) has no local, readable source at all —
    that's stated plainly rather than guessed."""
    backend = instance["backend"]
    override = instance.get("model")
    if override:
        return await format_model_label(backend, override)

    from bot import models

    if backend == "api":
        cfg_model = (config.current.get("backends", {}).get("api") or {}).get("model")
        return await format_model_label("api", cfg_model or models.DEFAULT_API_MODEL)

    if backend == "cli":
        model = models.local_cli_default_model()
        return f"{model} (Claude Code CLI's own default)" if model else "(Claude Code CLI's own default — not detected)"

    if backend == "ui":
        return "(selected in Claude Desktop — not visible to AgenticBotPlatform)"

    if backend in ("custom_model", "native_agent"):
        return "(no model configured — set one with /model, as '<provider>/<model_id>')"

    # hermes_cli / hermes_gateway
    cfg_model = (config.current.get("backends", {}).get(backend) or {}).get("model")
    if cfg_model:
        return await format_model_label(backend, cfg_model)
    model = models.local_hermes_default_model()
    return f"{model} (Hermes's own default)" if model else "(Hermes's own default — not set)"


async def apply_instance_model(instance_id: int, model: str, actor: str) -> str:
    from bot import bot_instances

    instance = bot_instances.get_instance(instance_id)
    backend = instance["backend"] if instance else "api"
    bot_instances.update_instance(instance_id, model=(model or None), actor=actor)
    label = await format_model_label(backend, model)
    return f"Model set for this bot -> {label}"


async def cmd_mcp(ctx: CmdContext, args: list[str]) -> str:
    if not args or args[0] == "list":
        servers = desktop.list_mcp_servers()
        if not servers:
            return "No MCP servers configured."
        return "\n".join(f"{'✓' if s['enabled'] else '✗'} {s['name']}" for s in servers)
    if args[0] in ("enable", "disable") and len(args) >= 2:
        name = args[1]
        try:
            if args[0] == "enable":
                desktop.enable_mcp(name)
            else:
                desktop.disable_mcp(name)
            return f"{name} {args[0]}d. Restart Desktop to apply."
        except KeyError as exc:
            return str(exc)
    if args[0] == "logs" and len(args) >= 2:
        return "\n".join(desktop.tail_mcp_log(args[1], lines=30))
    return "Usage: /mcp list | enable <name> | disable <name> | logs <name>"


async def cmd_devices(ctx: CmdContext, args: list[str]) -> str:
    """Paired-device management as a command — the same actions the
    dashboard's Devices tab exposes as buttons (bot/dashboard/server.py's
    /api/mobile-keys/* routes), reused here rather than reimplemented so
    there's exactly one place that enforces tier rules. This command
    always acts with the desktop's own unrestricted authority (matching
    _resolve_actor_tier's "caller_device_id is None" case in server.py) —
    it's only reachable from the terminal panel's own authenticated
    dashboard-token session, never from a paired device's own connection."""
    from bot import device_tiers

    if not args or args[0] == "list":
        devices = db.list_devices()  # already excludes revoked devices
        if not devices:
            return "No paired devices."
        lines = [f"{d['id']}: {db.device_label(d['id'])} — tier={d['permission_tier']}" for d in devices]
        return "\n".join(lines)
    if args[0] == "revoke" and len(args) >= 2:
        try:
            key_id = int(args[1])
        except ValueError:
            return f"not a device id: {args[1]!r}"
        if db.get_api_key(key_id) is None:
            return f"no such device: {key_id}"
        db.revoke_api_key(key_id)
        db.log_audit(actor=ctx.actor, action="mobile_key_revoke", detail=f"revoked key {key_id} via /devices")
        return f"Revoked device {key_id}."
    if args[0] == "retier" and len(args) >= 3:
        try:
            key_id = int(args[1])
        except ValueError:
            return f"not a device id: {args[1]!r}"
        new_tier = args[2]
        if not device_tiers.is_valid_tier(new_tier):
            return f"unknown permission tier {new_tier!r} — valid: {', '.join(device_tiers.TIERS)}"
        if db.get_api_key(key_id) is None:
            return f"no such device: {key_id}"
        db.set_api_key_tier(key_id, new_tier)
        db.log_audit(actor=ctx.actor, action="mobile_key_set_tier", detail=f"set key {key_id} tier -> {new_tier!r} via /devices")
        return f"Device {key_id} tier set to {new_tier!r}."
    return "Usage: /devices list | revoke <id> | retier <id> <tier>"


async def cmd_project(ctx: CmdContext, args: list[str]) -> str:
    if len(args) >= 2 and args[0] == "open":
        path = " ".join(args[1:])
        ctx.session["project_cwd"] = path
        ctx.session["action_type"] = "project_task"
        return f"Project set to {path} — next /ask runs with action_type=project_task"
    return "Usage: /project open <path>"


async def cmd_effort(ctx: CmdContext, args: list[str]) -> str:
    """Only meaningful for a "ui"-backend instance — Claude Desktop's own
    "Effort" toolbar slider (see bot/backends/ui_backend.py's
    EFFORT_LEVELS) defaults to Low for every bot instance and is forced
    back to whatever level is stored here before every single automated
    send, so it can never silently drift up to a costlier tier."""
    from bot.backends.ui_backend import EFFORT_LEVELS
    from bot import bot_instances

    if ctx.instance_id is None:
        return "no bot instance for this chat"
    instance = bot_instances.get_instance(ctx.instance_id)
    if instance is None:
        return "bot instance not found"
    if not args:
        current = instance.get("desktop_effort") or "low"
        return f"Effort: {current} (levels: {', '.join(EFFORT_LEVELS)})"
    level = args[0].strip().lower()
    if level not in EFFORT_LEVELS:
        return f"unknown effort level {level!r} — expected one of {', '.join(EFFORT_LEVELS)}"
    bot_instances.update_instance(ctx.instance_id, actor=ctx.actor, desktop_effort=level)
    return f"Effort set to {level} for future sends"


_AGENT_SETTINGS_INT_FIELDS = ("max_concurrent_children",)
_AGENT_SETTINGS_EFFORT_FIELDS = ("worker_effort", "manager_effort")
_AGENT_SETTINGS_STR_FIELDS = ("worker_provider", "worker_model")


async def cmd_agent_settings(ctx: CmdContext, args: list[str]) -> str:
    """Unified agent/swarm control settings (bot/agent_settings.py) — how
    many subagents run in parallel, what provider/model workers use, and
    what effort (bot/effort.py) both workers and this instance's own
    turns think at. For a hermes_cli/hermes_gateway-backed instance,
    worker_effort/manager_effort write through to Hermes's own real
    config (delegation.reasoning_effort/agent.reasoning_effort) instead
    of this table — Hermes already owns that state natively."""
    from bot import agent_settings, bot_instances, effort as effort_module

    if ctx.instance_id is None:
        return "no bot instance for this chat"
    instance = bot_instances.get_instance(ctx.instance_id)
    if instance is None:
        return "bot instance not found"

    if not args or args[0] == "show":
        resolved = agent_settings.get(ctx.instance_id)
        lines = [f"{k}: {v if v is not None else '(unset)'}" for k, v in resolved.items()]
        return "Agent settings for this instance:\n" + "\n".join(lines)

    if args[0] in ("set", "clear") and len(args) >= 2:
        field = args[1]
        is_hermes = instance.get("backend") in ("hermes_cli", "hermes_gateway")
        clearing = args[0] == "clear"
        if not clearing and len(args) < 3:
            return f"Usage: /agent_settings set {field} <value>"
        raw_value = None if clearing else " ".join(args[2:])

        if field in _AGENT_SETTINGS_EFFORT_FIELDS:
            value: Any = None
            if not clearing:
                level = raw_value.strip().lower()
                if not effort_module.is_valid(level):
                    return f"unknown effort level {level!r} — expected one of {', '.join(effort_module.EFFORT_LADDER)}"
                value = level
            if is_hermes:
                from bot import hermes_config

                hermes_home = instance.get("hermes_home")
                if field == "manager_effort":
                    hermes_config.set_agent_config(reasoning_effort=value, hermes_home=hermes_home, actor=ctx.actor)
                else:
                    hermes_config.set_delegation_config(reasoning_effort=value, hermes_home=hermes_home, actor=ctx.actor)
                return f"{field} set to {value!r} in this instance's Hermes config."
            agent_settings.set_settings(ctx.instance_id, **{field: value})
            return f"{field} set to {value!r}."

        if field in _AGENT_SETTINGS_INT_FIELDS:
            if clearing:
                agent_settings.set_settings(ctx.instance_id, **{field: None})
                return f"{field} cleared."
            if not raw_value.strip().isdigit():
                return f"{field} must be a positive integer"
            agent_settings.set_settings(ctx.instance_id, **{field: int(raw_value.strip())})
            return f"{field} set to {raw_value.strip()}."

        if field in _AGENT_SETTINGS_STR_FIELDS:
            agent_settings.set_settings(ctx.instance_id, **{field: None if clearing else raw_value.strip()})
            return f"{field} {'cleared' if clearing else f'set to {raw_value.strip()!r}'}."

        return (
            f"unknown field {field!r} — expected one of "
            f"{', '.join(_AGENT_SETTINGS_INT_FIELDS + _AGENT_SETTINGS_EFFORT_FIELDS + _AGENT_SETTINGS_STR_FIELDS)}"
        )

    return "Usage: /agent_settings show | set <field> <value> | clear <field>"


async def cmd_auto_manage(ctx: CmdContext, args: list[str]) -> str:
    """Autonomous manager check-ins for this instance (bot/auto_manage.py)
    — scheduled, reactive (a new kanban card), or both. Only meaningful
    for a persona="manager" instance, since a check-in prompt assumes the
    instance has real delegation tools (delegate_to_instance,
    spawn_subagent, dispatch_*_swarm_goal) to act on it with."""
    from bot import auto_manage, bot_instances

    if ctx.instance_id is None:
        return "no bot instance for this chat"
    instance = bot_instances.get_instance(ctx.instance_id)
    if instance is None:
        return "bot instance not found"

    if not args or args[0] == "show":
        cfg = auto_manage.get_config(ctx.instance_id)
        if not cfg.get("enabled"):
            return "Auto-management is off for this instance."
        lines = [f"{k}: {v}" for k, v in cfg.items() if k != "schedule_id"]
        return "Auto-management is on:\n" + "\n".join(lines)

    if args[0] == "enable":
        from bot import personas

        if not personas.is_manager_like(instance.get("persona")):
            return "Auto-management requires this instance's persona to be \"manager\" or \"auto_orchestrator\"."
        try:
            cfg = auto_manage.enable(ctx.instance_id, chat_id=ctx.chat_id, thread_id=ctx.thread_id, actor=ctx.actor)
        except auto_manage.AutoManageError as exc:
            return str(exc)
        return f"Auto-management enabled (trigger={cfg['trigger']}, interval={cfg['interval']})."

    if args[0] == "disable":
        auto_manage.disable(ctx.instance_id, actor=ctx.actor)
        return "Auto-management disabled."

    if args[0] == "set-trigger" and len(args) >= 2:
        trigger = args[1].strip().lower()
        if trigger not in auto_manage.VALID_TRIGGERS:
            return f"trigger must be one of {auto_manage.VALID_TRIGGERS}"
        cfg = auto_manage.get_config(ctx.instance_id)
        if cfg.get("enabled"):
            auto_manage.enable(
                ctx.instance_id, chat_id=cfg.get("chat_id", ctx.chat_id), thread_id=cfg.get("thread_id"),
                trigger=trigger, interval=cfg.get("interval", "30m"), goal_template=cfg.get("goal_template"),
                actor=ctx.actor,
            )
        else:
            auto_manage.set_config(ctx.instance_id, actor=ctx.actor, trigger=trigger)
        return f"Trigger set to {trigger!r}."

    if args[0] == "set-interval" and len(args) >= 2:
        interval = args[1].strip()
        cfg = auto_manage.get_config(ctx.instance_id)
        if cfg.get("enabled") and cfg.get("trigger") in ("scheduled", "both"):
            try:
                auto_manage.enable(
                    ctx.instance_id, chat_id=cfg.get("chat_id", ctx.chat_id), thread_id=cfg.get("thread_id"),
                    trigger=cfg.get("trigger", "scheduled"), interval=interval, goal_template=cfg.get("goal_template"),
                    actor=ctx.actor,
                )
            except auto_manage.AutoManageError as exc:
                return str(exc)
        else:
            auto_manage.set_config(ctx.instance_id, actor=ctx.actor, interval=interval)
        return f"Interval set to {interval!r}."

    if args[0] == "set-goal" and len(args) >= 2:
        goal_template = " ".join(args[1:])
        auto_manage.set_config(ctx.instance_id, actor=ctx.actor, goal_template=goal_template)
        return "Goal template updated."

    return "Usage: /auto_manage show | enable | disable | set-trigger <scheduled|kanban_card_created|both> | set-interval <duration> | set-goal <text>"


async def cmd_estop(ctx: CmdContext, args: list[str]) -> str:
    """Global emergency stop (bot/agent_runtime/estop.py) — engaging it
    refuses all NEW turns/dispatches/scheduled fires/auto-manage
    check-ins process-wide until disengaged; anything already running
    finishes normally, it is never killed mid-turn."""
    from bot.agent_runtime import estop

    if not args or args[0] == "status":
        state = estop.status()
        if not state["engaged"]:
            return "Emergency stop: not engaged."
        reason = f" ({state['reason']})" if state["reason"] else ""
        return f"Emergency stop: ENGAGED{reason} by {state['actor']} at {state['changed_at']}."

    if args[0] == "engage":
        reason = " ".join(args[1:]) or None
        estop.engage(reason, actor=ctx.actor)
        return "Emergency stop ENGAGED — no new work will start until /estop disengage."

    if args[0] == "disengage":
        estop.disengage(actor=ctx.actor)
        return "Emergency stop disengaged — new work can start again."

    return "Usage: /estop status | engage [reason] | disengage"


async def cmd_mcp_external(ctx: CmdContext, args: list[str]) -> str:
    """Manages third-party MCP servers connected via
    bot/agent_runtime/mcp_client.py — distinct from /mcp above, which
    manages Claude Desktop's own MCP server list for the `ui` backend.
    Config-only (add/enable/disable/remove) — never something an agent's
    own tool loop can do, since connecting to an arbitrary external
    process/URL is a materially bigger trust boundary than a local
    plugin (see that module's docstring)."""
    from bot import db
    from bot.agent_runtime import mcp_client

    if not args or args[0] == "list":
        rows = db.list_external_mcp_servers()
        if not rows:
            return "No external MCP servers configured. Use /mcp_external add to add one."
        connected = set(mcp_client.connected_servers())
        lines = ["External MCP servers:"]
        for row in rows:
            auth_url = mcp_client.oauth_authorization_url(row["name"])
            if auth_url:
                status = f"awaiting authorization — open: {auth_url}"
            elif row["name"] in connected:
                status = "connected"
            else:
                status = "enabled" if row["enabled"] else "disabled"
            lines.append(f"- {row['name']} ({row['transport']}, {status})")
        return "\n".join(lines)

    if args[0] == "add":
        if len(args) < 3:
            return (
                "Usage: /mcp_external add <name> stdio <command> [args...] | "
                "/mcp_external add <name> remote <url> [auth_token|oauth]"
            )
        name, transport = args[1], args[2]
        if transport not in ("stdio", "remote"):
            return "transport must be 'stdio' or 'remote'"
        if db.get_external_mcp_server(name) is not None:
            return f"A server named {name!r} already exists — remove it first."
        rest = args[3:]
        if transport == "stdio":
            if not rest:
                return "Usage: /mcp_external add <name> stdio <command> [args...]"
            db.add_external_mcp_server(name, "stdio", command=rest[0], args_json=json.dumps(rest[1:]))
        else:
            if not rest:
                return "Usage: /mcp_external add <name> remote <url> [auth_token|oauth]"
            # A literal "oauth" in the auth-token slot opts this server into
            # a real OAuth 2.1 flow (dynamic registration + PKCE) instead
            # of a static bearer token — see mcp_client.py's own docstring
            # for why that needs a browser step, surfaced below and by
            # /mcp_external list's "awaiting authorization" status.
            wants_oauth = len(rest) > 1 and rest[1].lower() == "oauth"
            db.add_external_mcp_server(
                name, "remote", url=rest[0],
                auth_token=None if wants_oauth else (rest[1] if len(rest) > 1 else None),
                oauth_enabled=wants_oauth,
            )
        ok = await mcp_client.connect(name)
        if ok:
            return f"Added {name!r}. Connected."
        auth_url = mcp_client.oauth_authorization_url(name)
        if auth_url:
            return f"Added {name!r}. Open this URL to authorize it:\n{auth_url}"
        return f"Added {name!r}. Could not connect yet — check its configuration."

    if args[0] in ("enable", "disable", "remove") and len(args) >= 2:
        name = args[1]
        if db.get_external_mcp_server(name) is None:
            return f"No external MCP server named {name!r}."
        if args[0] == "enable":
            db.set_external_mcp_server_enabled(name, True)
            ok = await mcp_client.connect(name)
            if ok:
                return f"Enabled {name!r}. Connected."
            auth_url = mcp_client.oauth_authorization_url(name)
            if auth_url:
                return f"Enabled {name!r}. Open this URL to authorize it:\n{auth_url}"
            return f"Enabled {name!r}. Could not connect — check its configuration."
        if args[0] == "disable":
            db.set_external_mcp_server_enabled(name, False)
            await mcp_client.disconnect(name)
            return f"Disabled {name!r}."
        db.delete_external_mcp_server(name)
        await mcp_client.disconnect(name)
        return f"Removed {name!r}."

    return "Usage: /mcp_external list | add <name> stdio|remote ... | enable <name> | disable <name> | remove <name>"


async def cmd_hooks(ctx: CmdContext, args: list[str]) -> str:
    """Manages Claude Code-style lifecycle hooks (bot/agent_runtime/hooks.py)
    — operator-configured local automation firing on PreToolUse/PostToolUse/
    SessionStart/UserPromptSubmit. Config-only, mirroring /mcp_external's
    exact shape — never something an agent's own tool loop can create,
    since a hook is trusted local code with the same reach as run_shell."""
    from bot import db
    from bot.agent_runtime import hooks as agent_hooks

    if not args or args[0] == "list":
        event_filter = args[1] if len(args) > 1 else None
        rows = db.list_agent_hooks(event=event_filter)
        if not rows:
            return "No hooks configured. Use /hooks add to add one."
        lines = ["Hooks:"]
        for row in rows:
            status = "enabled" if row["enabled"] else "disabled"
            matcher = f" matcher={row['matcher']}" if row["matcher"] else ""
            lines.append(f"- #{row['id']} {row['event']}{matcher} ({status}): {row['command']}")
        return "\n".join(lines)

    if args[0] == "add":
        if len(args) < 3:
            return "Usage: /hooks add <PreToolUse|PostToolUse|SessionStart|UserPromptSubmit> <matcher|*> <command...>"
        event = args[1]
        if event not in agent_hooks.VALID_EVENTS:
            return f"event must be one of {sorted(agent_hooks.VALID_EVENTS)}"
        matcher = None if args[2] == "*" else args[2]
        command = " ".join(args[3:]).strip()
        if not command:
            return "Usage: /hooks add <PreToolUse|PostToolUse|SessionStart|UserPromptSubmit> <matcher|*> <command...>"
        problem = agent_hooks.validate_hook_command(command)
        if problem:
            return f"Hook rejected: {problem}"
        hook_id = db.add_agent_hook(event, command, matcher=matcher)
        return f"Added hook #{hook_id}."

    if args[0] in ("enable", "disable", "remove") and len(args) >= 2:
        try:
            hook_id = int(args[1])
        except ValueError:
            return "hook id must be a number — see /hooks list."
        if db.get_agent_hook(hook_id) is None:
            return f"No hook #{hook_id}."
        if args[0] == "enable":
            db.set_agent_hook_enabled(hook_id, True)
            return f"Enabled hook #{hook_id}."
        if args[0] == "disable":
            db.set_agent_hook_enabled(hook_id, False)
            return f"Disabled hook #{hook_id}."
        db.delete_agent_hook(hook_id)
        return f"Removed hook #{hook_id}."

    return "Usage: /hooks list [event] | add <event> <matcher|*> <command...> | enable <id> | disable <id> | remove <id>"


_DESKTOP_ACTIONS: dict[str, Callable[[], bool]] = {
    "start": desktop.start,
    "stop": desktop.stop,
    "restart": desktop.restart,
}


async def cmd_desktop(ctx: CmdContext, action: str, args: list[str]) -> str:
    """Shared handler for /start_desktop, /stop_desktop, /restart_desktop.
    start isn't destructive; stop/restart require a trailing "confirm" arg
    when confirm_destructive is on — a plain-text equivalent of Telegram's
    inline-keyboard confirm (bot/handlers.py keeps that nicer flow for
    itself, calling straight into desktop.stop()/restart() once confirmed;
    this text-based path is what Discord/Slack use, and what Telegram falls
    back to if it ever needs to)."""
    if action == "start":
        try:
            await asyncio.to_thread(desktop.start)
            return "Claude Desktop starting."
        except FileNotFoundError as exc:
            return str(exc)

    confirm_needed = (config.current.get("security") or {}).get("confirm_destructive", True)
    confirmed = bool(args) and args[0] == "confirm"
    if confirm_needed and not confirmed:
        return f"{action.capitalize()} Claude Desktop? Reply `/{action}_desktop confirm` to proceed."
    _DESKTOP_ACTIONS[action]()
    return f"Claude Desktop {action}ed."


def _ask_context(ctx: CmdContext) -> Optional[dict]:
    cwd = ctx.session.get("project_cwd")
    out: dict = {}
    if cwd:
        out["cwd"] = cwd
    if ctx.notify_approval is not None:
        out["approval_notify"] = ctx.notify_approval
    if ctx.progress_notify is not None:
        out["progress_notify"] = ctx.progress_notify
    if ctx.stream_notify is not None:
        out["stream_notify"] = ctx.stream_notify
    # Raw {"data": bytes, "mime_type": str} entries for this one turn
    # (see bot/handlers.py's _handle_ask, bot/agent_runtime/vision.py) —
    # validated/base64-encoded downstream, never here.
    images = ctx.session.get("images")
    if images:
        out["images"] = images
    documents = ctx.session.get("documents")
    if documents:
        out["documents"] = documents
    return out or None


def _deliver_result(ctx: CmdContext):
    """Builds the on_result callback for a queued or backgrounded turn —
    the only way its eventual outcome reaches the chat, since by the time
    it actually runs the request/reply cycle that triggered it is long
    over. Pushed via bot/outbox.py so it works for any connected
    platform, not just Telegram."""

    async def _deliver(outcome: str, result) -> None:
        if ctx.instance_id is None:
            return
        if outcome == "ran":
            text = result.text
        elif outcome == "stopped":
            text = "(stopped)"
        else:
            text = f"Backend failed: {result}"
        try:
            await outbox.send_message(ctx.instance_id, ctx.chat_id, text, thread_id=ctx.thread_id)
        except RuntimeError:
            pass  # instance disconnected between queuing and delivery — nothing to do

    return _deliver


async def cmd_ask(ctx: CmdContext, raw: str) -> str:
    prompt, backend_override = _parse_backend_flag(raw)
    if not prompt:
        return "Usage: /ask <text> [--backend=api|cli|ui|hermes_cli|hermes_gateway]"

    action_type = ctx.session.get("action_type", "quick_question")
    outcome, result = await agent_engine.run_turn(
        prompt,
        action_type=action_type,
        user_id=ctx.user_id,
        instance_id=ctx.instance_id,
        chat_id=ctx.chat_id,
        thread_id=ctx.thread_id,
        backend_override=backend_override,
        context=_ask_context(ctx),
        on_result=_deliver_result(ctx),
    )
    if outcome == "queued":
        return "A message is already in progress for this chat — yours is queued and will run next."
    if outcome == "paused":
        return "This bot is paused (see /pause) — your message is queued and will run once resumed."
    if outcome == "stopped":
        return "Stopped."
    if outcome == "error":
        return f"Backend failed: {result}"
    return result.text


async def cmd_background(ctx: CmdContext, raw: str) -> str:
    """Runs a prompt in the background — replies immediately instead of
    blocking on the answer, delivering it later via outbox when it's
    ready. Same engine path as /ask; the only difference is background=True."""
    prompt, backend_override = _parse_backend_flag(raw)
    if not prompt:
        return "Usage: /background <text>"
    action_type = ctx.session.get("action_type", "quick_question")
    outcome, _ = await agent_engine.run_turn(
        prompt,
        action_type=action_type,
        user_id=ctx.user_id,
        instance_id=ctx.instance_id,
        chat_id=ctx.chat_id,
        thread_id=ctx.thread_id,
        backend_override=backend_override,
        context=_ask_context(ctx),
        background=True,
        on_result=_deliver_result(ctx),
    )
    if outcome == "queued":
        return "Something's already running for this chat — queued, will run in the background after."
    if outcome == "paused":
        return "This bot is paused — queued, will run in the background once resumed."
    return "Running in the background — I'll send the result here when it's done."


async def cmd_stop(ctx: CmdContext, args: list[str]) -> str:
    if ctx.instance_id is None:
        return "This chat isn't linked to a bot instance."
    stopped = await agent_engine.stop(ctx.instance_id, ctx.chat_id, thread_id=ctx.thread_id)
    return "Stopped." if stopped else "Nothing is running for this chat."


async def cmd_queue(ctx: CmdContext, raw: str) -> str:
    """Explicitly queues a prompt for after whatever's currently running
    finishes, without interrupting it — same effect /ask has automatically
    when this chat is already busy, offered as its own command so you can
    queue several in a row on purpose."""
    return await cmd_ask(ctx, raw)


async def cmd_steer(ctx: CmdContext, raw: str) -> str:
    """Injects a message into the currently-running turn instead of
    waiting for it to finish — delivered at the next tool-call boundary
    for the api backend's own loop (see api_backend.py), or as an
    immediately-following prompt for other backends (there's no tool-call
    boundary AgenticBotPlatform can see inside an external program's own loop)."""
    text = raw.strip()
    if not text:
        return "Usage: /steer <text>"
    if ctx.instance_id is None:
        return "This chat isn't linked to a bot instance."
    delivered = agent_engine.push_steer(ctx.instance_id, ctx.chat_id, text, thread_id=ctx.thread_id)
    return "Steered." if delivered else "Nothing is running for this chat to steer."


async def cmd_pause(ctx: CmdContext, args: list[str]) -> str:
    if ctx.instance_id is None:
        return "This chat isn't linked to a bot instance."
    if args and args[0] == "off":
        agent_engine.resume(ctx.instance_id)
        return "Resumed — queued messages (if any) will start running now."
    agent_engine.pause(ctx.instance_id)
    return "Paused — new messages for this bot will queue instead of running. `/pause off` to resume."


async def cmd_agents(ctx: CmdContext, args: list[str]) -> str:
    if ctx.instance_id is None:
        return "This chat isn't linked to a bot instance."
    running = agent_engine.list_running(ctx.instance_id)
    if not running:
        return "Nothing running for this bot right now."
    lines = ["Running:"]
    for r in running:
        where = f"chat {r['chat_id']}" + (f" topic {r['thread_id']}" if r["thread_id"] is not None else "")
        lines.append(f"  {where}" + (" (background)" if r["background"] else ""))
    return "\n".join(lines)


async def cmd_approve(ctx: CmdContext, args: list[str]) -> str:
    """Approves the oldest pending tool-call approval for this chat —
    `/approve` alone means "once", `/approve session` or `/approve always`
    extend it the same way the ea:session / ea:always buttons do."""
    if ctx.instance_id is None:
        return "This chat isn't linked to a bot instance."
    pending = agent_approval.oldest_pending(ctx.instance_id, ctx.chat_id)
    if pending is None:
        return "Nothing is waiting for approval in this chat."
    outcome = args[0] if args and args[0] in ("session", "always") else "once"
    ok = agent_approval.resolve(pending["id"], outcome, actor=str(ctx.user_id))
    return f"Approved ({outcome})." if ok else "That approval was already resolved."


async def cmd_deny(ctx: CmdContext, args: list[str]) -> str:
    if ctx.instance_id is None:
        return "This chat isn't linked to a bot instance."
    pending = agent_approval.oldest_pending(ctx.instance_id, ctx.chat_id)
    if pending is None:
        return "Nothing is waiting for approval in this chat."
    ok = agent_approval.resolve(pending["id"], "deny", actor=str(ctx.user_id))
    return "Denied." if ok else "That approval was already resolved."


# ------------------------------------------------------------ checkpoints -
# Real git snapshots of the api-backend workspace (see
# bot/agent_runtime/checkpoints.py and api_backend.py's auto-checkpoint
# after each dangerous tool call) — /rollback, /undo, /branch, /compress,
# /worktree. All five refuse to run while a turn is actively running for
# this chat, since resetting the working directory out from under a
# tool-call loop mid-flight would be actively dangerous, not just confusing.

def _checkpoint_workspace(ctx: CmdContext):
    from bot.agent_runtime import tools as agent_tools

    if ctx.instance_id is None:
        return None
    return agent_tools.resolve_workspace(ctx.instance_id, ctx.session.get("project_cwd"))


def _checkpoint_busy_guard(ctx: CmdContext) -> Optional[str]:
    if ctx.instance_id is None:
        return "This chat isn't linked to a bot instance."
    if agent_engine.is_running(ctx.instance_id, ctx.chat_id, ctx.thread_id):
        return "A turn is running for this chat — /stop it first before touching checkpoints."
    return None


async def cmd_rollback(ctx: CmdContext, args: list[str]) -> str:
    from bot.agent_runtime import checkpoints

    guard = _checkpoint_busy_guard(ctx)
    if guard:
        return guard
    steps = int(args[0]) if args and args[0].isdigit() else 1
    workspace = _checkpoint_workspace(ctx)
    try:
        return await asyncio.to_thread(checkpoints.rollback, workspace, steps=steps)
    except checkpoints.CheckpointError as exc:
        return f"Rollback failed: {exc}"


async def cmd_undo(ctx: CmdContext, args: list[str]) -> str:
    from bot.agent_runtime import checkpoints

    guard = _checkpoint_busy_guard(ctx)
    if guard:
        return guard
    workspace = _checkpoint_workspace(ctx)
    try:
        return await asyncio.to_thread(checkpoints.undo, workspace)
    except checkpoints.CheckpointError as exc:
        return f"Undo failed: {exc}"


async def cmd_branch(ctx: CmdContext, args: list[str]) -> str:
    from bot.agent_runtime import checkpoints

    guard = _checkpoint_busy_guard(ctx)
    if guard:
        return guard
    if not args:
        return "Usage: /branch <name>"
    workspace = _checkpoint_workspace(ctx)
    try:
        return await asyncio.to_thread(checkpoints.branch, workspace, args[0])
    except checkpoints.CheckpointError as exc:
        return f"Branch failed: {exc}"


async def cmd_compress(ctx: CmdContext, args: list[str]) -> str:
    from bot.agent_runtime import checkpoints

    guard = _checkpoint_busy_guard(ctx)
    if guard:
        return guard
    workspace = _checkpoint_workspace(ctx)
    try:
        return await asyncio.to_thread(checkpoints.compress, workspace)
    except checkpoints.CheckpointError as exc:
        return f"Compress failed: {exc}"


async def cmd_worktree(ctx: CmdContext, args: list[str]) -> str:
    from bot.agent_runtime import checkpoints

    guard = _checkpoint_busy_guard(ctx)
    if guard:
        return guard
    if not args:
        return "Usage: /worktree <name>"
    workspace = _checkpoint_workspace(ctx)
    try:
        return await asyncio.to_thread(checkpoints.worktree, workspace, args[0])
    except checkpoints.CheckpointError as exc:
        return f"Worktree failed: {exc}"


async def cmd_new_session(ctx: CmdContext, args: list[str]) -> str:
    """Opens a brand-new linked chat/session in the real Claude Desktop or
    Hermes app, for THIS chat specifically — see Router.create_session()
    and db.link_chat_session(). Every /ask from this chat from now on
    reselects that exact conversation instead of whatever this instance's
    other chats (or the dashboard) happen to have linked, so this is the
    only supported way to deliberately start a fresh conversation with a
    ui/hermes_gateway bot. Matches Hermes's busy_policy=interrupt_then_dispatch
    for /new: if this chat has a job in flight, it asks for confirmation
    first rather than silently abandoning it."""
    if ctx.instance_id is None:
        return "/new needs a bot instance — this chat isn't linked to one."
    if agent_engine.is_running(ctx.instance_id, ctx.chat_id, ctx.thread_id) and not (args and args[0] == "confirm"):
        return "A message is still in flight for this chat. Reply `/new confirm` to start a new session anyway."
    from bot.agent_runtime import hooks as agent_hooks_events

    await agent_hooks_events.run_session_end(instance_id=ctx.instance_id, reason="new_session")
    try:
        key = await router.create_session(ctx.instance_id, chat_id=ctx.chat_id, thread_id=ctx.thread_id)
    except BackendError as exc:
        return f"Could not create a session: {exc}"
    return f"New session linked: {key!r}. Future messages from this chat go there."


async def cmd_desktop_projects(ctx: CmdContext, args: list[str]) -> str:
    """Browse and continue REAL, already-existing Claude Desktop
    projects/chats — distinct from /sessions and /resume, which only know
    about sessions AgenticBotPlatform itself created via /new. This surfaces
    whatever's actually sitting in the live sidebar, including chats a
    human created by hand, and lets this chat be pointed at one of them
    directly. Only meaningful for a "ui"-backend instance."""
    if ctx.instance_id is None:
        return "/desktop_projects needs a bot instance — this chat isn't linked to one."
    from bot import bot_instances

    instance = bot_instances.get_instance(ctx.instance_id)
    if instance is None or instance.get("backend") != "ui":
        return "/desktop_projects only applies to a \"ui\"-backend instance."

    if not args:
        try:
            grouped = await router.list_desktop_projects_with_sessions()
        except BackendError as exc:
            return f"Could not read Claude Desktop's sidebar: {exc}"
        if not grouped:
            return "No projects/chats currently visible in Claude Desktop."
        lines = ["Projects in Claude Desktop:"]
        for name, sessions in grouped.items():
            plural = "s" if len(sessions) != 1 else ""
            lines.append(f"- {name} ({len(sessions)} chat{plural})")
        lines.append("\nUse /desktop_projects <project> to see its chats.")
        return "\n".join(lines)

    # A numeric (optionally "#N") LAST token, with something before it,
    # selects a chat within the project named by everything before it;
    # otherwise the whole remainder is a project name to list.
    index: Optional[int] = None
    project_tokens = args
    last = args[-1].lstrip("#")
    if last.isdigit() and len(args) > 1:
        index = int(last)
        project_tokens = args[:-1]
    project = " ".join(project_tokens)

    try:
        grouped = await router.list_desktop_projects_with_sessions()
    except BackendError as exc:
        return f"Could not read Claude Desktop's sidebar: {exc}"
    sessions = grouped.get(project)
    if sessions is None:
        return f"No project named {project!r} currently visible — use /desktop_projects to see what's available."

    if index is None:
        if not sessions:
            return f"{project!r} has no chats yet."
        lines = [f"Chats in {project!r}:"]
        for i, title in enumerate(sessions, 1):
            lines.append(f"{i}. {title}")
        lines.append(f"\nUse /desktop_projects {project} <#> to continue one of these.")
        return "\n".join(lines)

    if index < 1 or index > len(sessions):
        return f"{project!r} only has {len(sessions)} chat(s) — pick a number between 1 and {len(sessions)}."
    title = sessions[index - 1]
    try:
        await router.link_existing_desktop_session(ctx.instance_id, ctx.chat_id, title, thread_id=ctx.thread_id)
    except BackendError as exc:
        return f"Could not link to that chat: {exc}"
    return f"This chat is now continuing {title!r} in {project!r}."


async def cmd_sessions(ctx: CmdContext, args: list[str]) -> str:
    """Lists this chat's linked backend sessions — the currently-active one
    plus history, newest first. See db.list_chat_sessions()."""
    if ctx.instance_id is None:
        return "/sessions needs a bot instance — this chat isn't linked to one."
    rows = db.list_chat_sessions(ctx.instance_id, chat_id=ctx.chat_id, thread_id=ctx.thread_id, limit=20)
    if not rows:
        return "No linked sessions yet for this chat — use /new to create one."
    lines = ["Sessions for this chat (newest first):"]
    for r in rows:
        mark = "* " if r["archived_at"] is None else "  "
        label = r["title"] or r["desktop_session_key"]
        lines.append(f"{mark}#{r['id']} {label} — linked {r['created_at']}")
    lines.append("\nUse /resume <id> to switch back to an earlier one.")
    return "\n".join(lines)


async def cmd_resume(ctx: CmdContext, args: list[str]) -> str:
    """Re-links this chat to a previously-created backend session instead
    of starting a new one — see Router.resume_session()."""
    if ctx.instance_id is None:
        return "/resume needs a bot instance — this chat isn't linked to one."
    if not args or not args[0].lstrip("#").isdigit():
        return "Usage: /resume <id> — see /sessions for the list of ids."
    chat_session_id = int(args[0].lstrip("#"))
    try:
        target = await router.resume_session(ctx.instance_id, ctx.chat_id, chat_session_id, thread_id=ctx.thread_id)
    except BackendError as exc:
        return f"Could not resume: {exc}"
    label = target["title"] or target["desktop_session_key"]
    return f"Resumed session #{chat_session_id} ({label}). Future messages from this chat go there."


async def cmd_title(ctx: CmdContext, args: list[str]) -> str:
    """Sets a display title on this chat's currently-active linked
    session, shown by /sessions instead of the raw backend key."""
    if ctx.instance_id is None:
        return "/title needs a bot instance — this chat isn't linked to one."
    active = db.get_active_chat_session(ctx.instance_id, ctx.chat_id, thread_id=ctx.thread_id)
    if active is None:
        return "This chat has no active session to title — use /new first."
    title = " ".join(args).strip()
    if not title:
        return "Usage: /title <name>"
    db.set_chat_session_title(active["id"], title)
    return f"Session #{active['id']} titled {title!r}."


async def cmd_topic(ctx: CmdContext, args: list[str]) -> str:
    """Telegram forum-topic session isolation — each topic in a group with
    Topics enabled gets its own independent /new, /queue, /pause, /stop,
    everything, the same as a completely separate chat would. See
    bot/db.py's chat_sessions.thread_id and bot/agent_runtime/engine.py's
    3-part (instance_id, chat_id, thread_id) key."""
    if ctx.instance_id is None:
        return "This chat isn't linked to a bot instance."

    if args and args[0].lower() == "list":
        rows = db.list_topic_sessions(ctx.instance_id, ctx.chat_id)
        if not rows:
            return "No topics have their own session yet in this group."
        lines = ["Topics with their own session:"]
        for r in rows:
            label = r["title"] or r["desktop_session_key"]
            lines.append(f"  topic {r['thread_id']}: {label}")
        return "\n".join(lines)

    if ctx.thread_id is None:
        return (
            "This is the group's main thread, not a forum topic. Enable Topics in this "
            "group's settings, then open (or create) a topic and run /new there — each "
            "topic gets its own independent session. /topic list shows what's active."
        )

    active = db.get_active_chat_session(ctx.instance_id, ctx.chat_id, thread_id=ctx.thread_id)
    if active is None:
        return "This topic has no session yet — /new creates one, scoped to just this topic."
    label = active["title"] or active["desktop_session_key"]
    return f"This topic's active session: #{active['id']} {label}. /new, /resume, /sessions all apply to just this topic."


async def cmd_commands(ctx: CmdContext, args: list[str]) -> str:
    page = int(args[0]) if args and args[0].isdigit() else 1
    text = slash_commands.commands_page(page)
    from bot import custom_commands
    from bot.agent_runtime import tools as _agent_tools

    try:
        extra = custom_commands.listing(_agent_tools.resolve_workspace(ctx.instance_id or 0, (ctx.session or {}).get("project_cwd")))
    except Exception:  # noqa: BLE001
        extra = ""
    return f"{text}\n\n{extra}" if extra and page == 1 else text


_PROFILE_SUBS = ("show", "pending", "approve", "reject", "edit", "forget", "export")


def _user_profile_cmd(ctx: CmdContext, args: list[str]) -> str:
    """`/profile show | pending | approve <id> | reject <id> | edit <id> <text> | forget <id>|all | export`: the person's
    own profile in this bot (agent_runtime/user_model.py). It only ever reads and changes the sender's own."""
    from bot.agent_runtime import user_model as um

    sub, iid, uid = args[0].lower(), ctx.instance_id, ctx.user_id
    if not uid:
        return "I can't tell who you are in this chat, so there is no profile to show."
    try:
        if sub == "forget" and len(args) == 2 and args[1].lower() == "all":
            return f"Forgot everything about you in this bot ({um.forget_all(iid, uid)} item(s))."
        if sub == "export":
            import json

            return json.dumps(um.export(iid, uid), indent=1, default=str)
        if sub in ("approve", "reject", "forget") and len(args) == 2 and args[1].isdigit():
            if sub == "forget":
                um.forget_item(iid, uid, int(args[1]))
                return f"Forgot #{args[1]}."
            um.decide(iid, uid, int(args[1]), sub == "approve")
            return f"{'Approved' if sub == 'approve' else 'Rejected'} #{args[1]}."
        if sub == "edit" and len(args) >= 3 and args[1].isdigit():
            item = um.edit_item(iid, uid, int(args[1]), " ".join(args[2:]))
            return f"Updated #{item['id']} and approved it."
        if sub in ("show", "pending") and len(args) == 1:
            if not um.enabled():
                return "The user model is off for this ABP (native_agent.user_model.enabled). Nothing is learned or used."
            items = um.list_items(iid, uid, "pending" if sub == "pending" else None)
            if sub == "show":
                items = [i for i in items if i["status"] != "rejected"]
            if not items:
                return "Nothing pending." if sub == "pending" else "No profile yet."
            return ("Pending (not used until you approve):" if sub == "pending" else "Your profile (pending items are not used):") + "\n" + "\n".join(
                f"  #{i['id']} [{i['kind']}{'' if i['status'] == 'approved' else ', ' + i['status']}] {i['text']}" for i in items)
    except ValueError as exc:
        return str(exc)
    return "Usage: /profile show | pending | approve <id> | reject <id> | edit <id> <text> | forget <id> | forget all | export"


async def cmd_profile(ctx: CmdContext, args: list[str]) -> str:
    """Shows this chat's active bot instance name and backend — the closest
    equivalent to Hermes's /profile (active profile name + home directory),
    adapted since AgenticBotPlatform's unit is a bot instance, not a CLI profile."""
    if ctx.instance_id is None:
        return "This chat isn't linked to a bot instance."
    if args and args[0].lower() in _PROFILE_SUBS:
        return _user_profile_cmd(ctx, args)
    from bot import bot_instances

    instance = bot_instances.get_instance(ctx.instance_id)
    if instance is None:
        return f"Bot instance {ctx.instance_id} no longer exists."
    lines = [
        f"Bot: {instance['name']} (#{instance['id']})",
        f"Platform: {instance['platform']}",
        f"Backend: {instance['backend']}",
        f"Persona: {instance['persona']}",
    ]
    if instance.get("model"):
        lines.append(f"Model: {instance['model']}")
    return "\n".join(lines)


# ------------------------------------------------------------------- cron -

async def cmd_cron(ctx: CmdContext, raw: str) -> str:
    if ctx.instance_id is None:
        return "This chat isn't linked to a bot instance."
    parts = raw.split(None, 1)
    sub = parts[0].lower() if parts else "list"
    rest = parts[1] if len(parts) > 1 else ""

    if sub == "list":
        rows = scheduler.list_for_chat(ctx.instance_id, ctx.chat_id, thread_id=ctx.thread_id)
        if not rows:
            return "No scheduled commands for this chat. /cron add <interval> <prompt>"
        lines = ["Scheduled:"]
        for r in rows:
            mark = "on " if r["enabled"] else "off"
            lines.append(f"  #{r['id']} [{mark}] {r['kind']} every {r['interval_s']}s: {r['prompt'][:60]!r}")
        return "\n".join(lines)
    if sub == "add":
        bits = rest.split(None, 1)
        if len(bits) < 2:
            return "Usage: /cron add <interval> <prompt>"
        try:
            interval_s = scheduler.parse_duration(bits[0])
            sched_id = scheduler.create(ctx.instance_id, ctx.chat_id, "cron", bits[1], interval_s, thread_id=ctx.thread_id)
        except scheduler.ScheduleError as exc:
            return str(exc)
        return f"Scheduled #{sched_id}, every {bits[0]}."
    if sub in ("remove", "pause", "resume") and rest.strip().isdigit():
        sched_id = int(rest.strip())
        {"remove": scheduler.remove, "pause": scheduler.pause, "resume": scheduler.resume}[sub](sched_id)
        return f"{sub.capitalize()}d #{sched_id}."
    return "Usage: /cron list | add <interval> <prompt> | pause <id> | resume <id> | remove <id>"


async def cmd_loop(ctx: CmdContext, raw: str) -> str:
    if ctx.instance_id is None:
        return "This chat isn't linked to a bot instance."
    max_runs: Optional[int] = None
    text = raw
    if "--times" in text:
        text, _, times_s = text.partition("--times")
        try:
            max_runs = int(times_s.strip().split()[0])
        except (ValueError, IndexError):
            return "Usage: /loop <interval> <prompt> [--times N]"
    bits = text.strip().split(None, 1)
    if len(bits) < 2:
        return "Usage: /loop <interval> <prompt> [--times N]"
    try:
        interval_s = scheduler.parse_duration(bits[0])
        sched_id = scheduler.create(
            ctx.instance_id, ctx.chat_id, "loop", bits[1], interval_s, max_runs=max_runs, thread_id=ctx.thread_id
        )
    except scheduler.ScheduleError as exc:
        return str(exc)
    suffix = f", {max_runs} times" if max_runs else ""
    return f"Looping #{sched_id}, every {bits[0]}{suffix}. /cron list to manage it."


async def cmd_heartbeat(ctx: CmdContext, raw: str) -> str:
    if ctx.instance_id is None:
        return "This chat isn't linked to a bot instance."
    existing = [
        r for r in scheduler.list_for_chat(ctx.instance_id, ctx.chat_id, thread_id=ctx.thread_id)
        if r["kind"] == "heartbeat"
    ]
    args = raw.strip().split()
    sub = args[0].lower() if args else ""

    if sub == "status" or not sub:
        if not existing:
            return "No heartbeat set. /heartbeat every <interval> <prompt>"
        r = existing[0]
        return f"Heartbeat #{r['id']}: every {r['interval_s']}s, {'on' if r['enabled'] else 'paused'}: {r['prompt'][:80]!r}"
    if sub == "pause" and existing:
        scheduler.pause(existing[0]["id"])
        return "Heartbeat paused."
    if sub == "resume" and existing:
        scheduler.resume(existing[0]["id"])
        return "Heartbeat resumed."
    if sub == "clear" and existing:
        scheduler.remove(existing[0]["id"])
        return "Heartbeat cleared."
    if sub == "every":
        bits = raw.strip().split(None, 2)
        if len(bits) < 3:
            return "Usage: /heartbeat every <interval> <prompt>"
        try:
            interval_s = scheduler.parse_duration(bits[1])
        except scheduler.ScheduleError as exc:
            return str(exc)
        for r in existing:
            scheduler.remove(r["id"])  # one heartbeat per chat
        sched_id = scheduler.create(ctx.instance_id, ctx.chat_id, "heartbeat", bits[2], interval_s, thread_id=ctx.thread_id)
        return f"Heartbeat #{sched_id} set, every {bits[1]}."
    return "Usage: /heartbeat every <interval> <prompt> | status | pause | resume | clear"


# ----------------------------------------------------------------- kanban -

async def cmd_kanban(ctx: CmdContext, args: list[str]) -> str:
    if ctx.instance_id is None:
        return "This chat isn't linked to a bot instance."
    sub = args[0].lower() if args else "boards"

    if sub == "boards":
        boards = kanban.list_boards(ctx.instance_id)
        if not boards:
            return "No boards yet. /kanban add <board> <column> <text> creates one."
        return "Boards: " + ", ".join(b["name"] for b in boards)
    if sub == "list":
        board = args[1] if len(args) > 1 else "default"
        return kanban.format_board(ctx.instance_id, board)
    if sub == "add" and len(args) >= 4:
        board, column, text = args[1], args[2], " ".join(args[3:])
        try:
            card = kanban.add_card(ctx.instance_id, board, column, text)
        except kanban.KanbanError as exc:
            return str(exc)
        return f"Added #{card['id']} to {board}/{column}."
    if sub == "move" and len(args) >= 3 and args[1].isdigit():
        try:
            card = kanban.move_card(ctx.instance_id, int(args[1]), args[2])
        except kanban.KanbanError as exc:
            return str(exc)
        return f"Card #{card['id']} moved to {card['column_name']}."
    if sub == "done" and len(args) >= 2 and args[1].isdigit():
        try:
            card = kanban.move_card(ctx.instance_id, int(args[1]), "done")
        except kanban.KanbanError as exc:
            return str(exc)
        return f"Card #{card['id']} marked done."
    if sub == "delete" and len(args) >= 2 and args[1].isdigit():
        ok = kanban.delete_card(ctx.instance_id, int(args[1]))
        return "Deleted." if ok else "Card not found."
    if sub == "workboard":
        try:
            return await asyncio.to_thread(kanban.format_work_board, args[1] if len(args) > 1 else None)
        except kanban.KanbanError as exc:
            return str(exc)
    return ("Usage: /kanban boards | list <board> | add <board> <column> <text> | move <id> <column> | done <id> | delete <id>"
            " | workboard [board] (read-only view of the agents' work board)")


# ----------------------------------------------------------------- memory -

async def cmd_memory(ctx: CmdContext, raw: str) -> str:
    if ctx.instance_id is None:
        return "This chat isn't linked to a bot instance."
    args = raw.strip().split()
    sub = args[0].lower() if args else "pending"

    if sub in ("pending", ""):
        rows = memory.pending(ctx.instance_id)
        if not rows:
            return "Nothing pending."
        return "Pending:\n" + "\n".join(f"  #{r['id']} {r['content'][:100]!r}" for r in rows)
    if sub == "approve" and len(args) >= 2 and args[1].isdigit():
        entry = memory.approve(int(args[1]))
        return f"Approved #{args[1]}." if entry else "Not found or already resolved."
    if sub == "reject" and len(args) >= 2 and args[1].isdigit():
        entry = memory.reject(int(args[1]))
        return f"Rejected #{args[1]}." if entry else "Not found or already resolved."
    if sub == "approval" and len(args) >= 2 and args[1] in ("on", "off"):
        memory.set_approval_required(ctx.instance_id, args[1] == "on", actor=str(ctx.user_id))
        return f"Memory approval gate: {args[1]}."
    if sub == "list":
        kind = args[1].lower() if len(args) > 1 else None
        rows = memory.listing(ctx.instance_id, kind)
        if not rows:
            return "No memories yet." if kind is None else f"No {kind} memories."
        return "Memories:\n" + "\n".join(f"  #{r['id']} [{r.get('kind', 'fact')}] {r['content'][:100]!r}" for r in rows)
    if sub == "forget" and len(args) >= 2 and args[1].isdigit():
        return f"Forgot #{args[1]}." if memory.forget(ctx.instance_id, int(args[1])) else "Not found."
    if sub == "add":
        content = raw.strip()[3:].strip() if raw.strip().lower().startswith("add") else ""
        kind = "fact"
        head, _, rest = content.partition(":")
        if rest and head.strip().lower() in memory.KINDS:
            kind, content = head.strip().lower(), rest.strip()
        if not content:
            return "Usage: /memory add [user|feedback|project|reference:] <text>"
        result = memory.remember_full(ctx.instance_id, content, source="user", kind=kind)
        if result["duplicate"]:
            return f"Already remembered as #{result['id']}; refreshed it."
        return f"Saved as #{result['id']} ({result['kind']})" + ("." if result["approved"] else ", pending approval.")
    return "Usage: /memory [pending] | list [kind] | approve <id> | reject <id> | forget <id> | approval on|off | add [kind:] <text>"


# ----------------------------------------------------------------- skills -

async def cmd_skills(ctx: CmdContext, args: list[str]) -> str:
    if ctx.instance_id is None:
        return "This chat isn't linked to a bot instance."
    sub = args[0].lower() if args else "list"

    if sub == "list":
        rows = skills.list_for_instance(ctx.instance_id)
        if not rows:
            return "No skills installed. /skills install <path>"
        return "Skills:\n" + "\n".join(f"  {r['name']}: {r['description']}" for r in rows)
    if sub == "install" and len(args) >= 2:
        try:
            info = skills.install(ctx.instance_id, " ".join(args[1:]))
        except skills.SkillError as exc:
            return str(exc)
        return f"Installed {info['name']!r}: {info['description']}"
    if sub == "remove" and len(args) >= 2:
        ok = skills.remove(ctx.instance_id, args[1])
        if ok:
            return "Removed."
        return await _skills_admin(ctx, "remove-pack", args)
    if sub == "remove-pack" and len(args) >= 2:
        return await _skills_admin(ctx, sub, args)
    if sub == "inspect" and len(args) >= 2:
        content = skills.get_content(ctx.instance_id, args[1])
        return content if content is not None else "Not found."
    if sub in ("packs", "fetch", "quarantine", "approve", "reject", "drafts", "check-draft", "approve-draft", "reject-draft"):
        return await _skills_admin(ctx, sub, args)
    return ("Usage: /skills list | install <path> | remove <name> | inspect <name> | packs | "
            "fetch <git-url> [ref] | quarantine | approve <name> | reject <name> | drafts | check-draft <name> | approve-draft <name> | reject-draft <name>")


async def _skills_admin(ctx: CmdContext, sub: str, args: list[str]) -> str:
    """Skill packs: listing, fetching from git, the quarantine, and drafts the agent wrote. Anything that
    installs, or that reaches the network, is for the bot's admins only."""
    import asyncio

    from bot import bot_instances, skill_install, skill_packs, slash_access
    from bot.agent_runtime import skill_learning
    from bot.agent_runtime.errors import ToolError

    if sub == "packs":
        packs = skill_packs.discover(None)
        return "Skill packs:\n" + "\n".join(f"  {s.name}: {s.description[:100]}" for s in packs.values()) if packs else "No skill packs."
    instance = bot_instances.get_instance(ctx.instance_id) if ctx.instance_id is not None else None
    if instance is None or not slash_access.is_admin(instance, ctx.user_id):
        return "Only this bot's admins can fetch, approve or reject skills."
    try:
        if sub == "fetch":
            if not args[1:]:
                return "Usage: /skills fetch <https git url> [ref]"
            info = await asyncio.to_thread(skill_install.install_from_git, args[1], args[2] if len(args) > 2 else None)
            return _describe_quarantined(info)
        if sub == "quarantine":
            held = skill_install.list_quarantine()
            return "Quarantine:\n" + "\n".join(
                f"  {i['quarantine_name']}: {'OK to approve' if i['ok'] else 'BLOCKED'}, {len(i['findings'])} finding(s), signature {i['signature']}"
                for i in held) if held else "Nothing in quarantine."
        if sub == "remove-pack" and len(args) >= 2:
            from bot import db

            await asyncio.to_thread(skill_install.remove_installed, args[1])
            db.log_audit(actor=f"user:{ctx.user_id}", action="skill_pack_remove", detail=args[1])
            return f"Removed the installed skill pack {args[1]}."
        if sub in ("approve", "reject") and len(args) >= 2:
            if sub == "approve":
                out = skill_install.approve(args[1])
                return f"Installed {out['installed']}."
            await asyncio.to_thread(skill_install.reject, args[1])
            return f"Removed {args[1]} from quarantine."
        if sub == "drafts":
            drafts = skill_learning.list_drafts()
            return "Skill drafts written by the agent:\n" + "\n".join(
                f"  {d['name']}: {d['description'][:100]}" + (f"  (similar to: {', '.join(d['similar_to'])})" if d.get("similar_to") else "")
                for d in drafts) if drafts else "No drafts."
        if sub == "check-draft" and len(args) >= 2:
            from bot.agent_runtime import skill_draft_eval

            return skill_draft_eval.summary(skill_draft_eval.evaluate_draft(args[1]))
        if sub == "approve-draft" and len(args) >= 2:
            return f"Installed {skill_learning.approve_draft(args[1])['installed']}."
        if sub == "reject-draft" and len(args) >= 2:
            skill_learning.reject_draft(args[1])
            return f"Removed draft {args[1]}."
    except ToolError as exc:
        return str(exc)
    return "Usage: /skills fetch <url> [ref] | quarantine | approve <name> | reject <name> | drafts | check-draft <name> | approve-draft <name> | reject-draft <name>"


def _describe_quarantined(info: dict) -> str:
    lines = [f"Fetched {info['name']!r} into quarantine ({info['files']} files). Signature: {info['signature']}."]
    for f in info["findings"][:12]:
        lines.append(f"  [{f['severity']}] {f['file']}: {f['message']}")
    lines.append("It can be approved with /skills approve " + info["quarantine_name"] if info["ok"]
                 else "It has blocking findings and cannot be approved.")
    return "\n".join(lines)


# ------------------------------------------------------------------ usage -

async def cmd_usage(ctx: CmdContext, args: list[str]) -> str:
    if ctx.instance_id is None:
        return "This chat isn't linked to a bot instance."
    u = db.get_usage_summary(ctx.instance_id)
    return (
        f"Tokens today: {u['tokens_today']} ({u['jobs_today']} jobs)\n"
        f"Tokens total: {u['tokens_total']} ({u['jobs_total']} jobs)"
    )


def _kv(tokens: list[str]) -> dict:
    out = {}
    for t in tokens:
        key, sep, val = t.partition("=")
        if sep and key:
            out[key] = val
    return out


async def cmd_routine(ctx: CmdContext, raw: str) -> str:
    """Saved tasks (roadmap P6). The agent creates them with its routine_save tool; this runs and schedules them."""
    import shlex

    from bot import routines

    if ctx.instance_id is None:
        return "This chat isn't linked to a bot instance."
    try:
        words = shlex.split(raw)
    except ValueError:
        return "Could not read that (unbalanced quotes?)."
    sub = words[0].lower() if words else "list"
    name = words[1] if len(words) > 1 else ""
    if sub == "list":
        items = routines.listing(ctx.instance_id)
        if not items:
            return "No routines yet. Do a task with the agent, then ask it to save that as a routine."
        lines = ["Routines:"]
        for r in items:
            sched = ", ".join(f"#{s['id']} every {s['interval_s']}s {'on' if s['enabled'] else 'paused'}" for s in r["schedules"]) or "not scheduled"
            lines.append(f"  {r['name']}({', '.join(r['params'])}): {r['description'][:70] or '(no description)'} - {sched}")
        return "\n".join(lines)
    routine = routines.get(ctx.instance_id, name) if name else None
    if sub in ("show", "run", "schedule", "pause", "resume", "history", "delete") and routine is None:
        return f"No routine named {name!r}. /routine list" if name else "Usage: /routine <list|show|run|schedule|pause|resume|history|delete> <name>"
    try:
        if sub == "show":
            params = "\n".join(f"  {k}: {v.get('description', '')}" + (f" (default {v['default']})" if 'default' in v else "") for k, v in routine["params"].items())
            return f"{routine['name']}: {routine['description']}\n\nTemplate:\n{routine['template']}\n\nParameters:\n{params or '  none'}"
        if sub == "run":
            prompt = routines.render(routine, _kv(words[2:]))
            routines.record_run(routine["id"], "started", "run by hand")
            return await _RAW_ARG_COMMANDS["ask"](ctx, prompt)
        if sub == "schedule":
            rest = words[2:]
            if not rest or rest[0].lower() != "every" or len(rest) < 2:
                return "Usage: /routine schedule <name> every <interval> [k=v ...]"
            from bot import scheduler

            sid = routines.schedule(routine, ctx.chat_id, scheduler.parse_duration(rest[1]), _kv(rest[2:]), thread_id=ctx.thread_id)
            return f"Scheduled {routine['name']} as #{sid}, every {rest[1]}. /routine pause {routine['name']} stops it."
        if sub in ("pause", "resume"):
            n = routines.set_active(routine["id"], sub == "resume")
            return f"{'Resumed' if sub == 'resume' else 'Paused'} {n} schedule(s) of {routine['name']}." if n else f"{routine['name']} has no schedules."
        if sub == "history":
            rows = routines.history(routine["id"], 10)
            return "\n".join(f"  {time.strftime('%Y-%m-%d %H:%M', time.localtime(r['started_at']))} {r['outcome']} {r['summary'][:80]}" for r in rows) or "Never run."
        if sub == "delete":
            routines.delete(routine["id"])
            return f"Deleted {routine['name']} and its schedules."
    except (routines.RoutineError, ValueError) as exc:
        return str(exc)
    except Exception as exc:  # scheduler.ScheduleError and friends
        return str(exc)
    return "Usage: /routine list | show <name> | run <name> [k=v ...] | schedule <name> every <interval> [k=v ...] | pause <name> | resume <name> | history <name> | delete <name>"


async def cmd_route(ctx: CmdContext, raw: str) -> str:
    """Advice on which model to use for a task (bot/model_router.py). It ranks; it never switches anything."""
    from bot import model_router

    task = raw.strip()
    if not task:
        return "Usage: /route <describe the task in a sentence or two>"
    cls, ranked, skipped = await asyncio.to_thread(model_router.recommend, task)
    model_router.record_advice(task, cls, ranked, skipped, instance_id=getattr(ctx, "instance_id", None))
    return model_router.describe(cls, ranked, skipped)


async def cmd_export(ctx: CmdContext, args: list[str]) -> str:
    """The current conversation as a Markdown transcript with secrets removed (roadmap P5). Long ones are cut for
    chat; the dashboard route /api/agent/sessions/<key>/export returns the whole thing."""
    from bot.agent_runtime import session_export

    if ctx.instance_id is None:
        return "/export needs a bot instance - this chat isn't linked to one."
    active = db.get_active_chat_session(ctx.instance_id, ctx.chat_id, thread_id=ctx.thread_id)
    if active is None:
        return "There is no conversation to export yet."
    fmt = "json" if args and args[0].lower() == "json" else "md"
    try:
        text = session_export.export_session(active["desktop_session_key"], fmt, title=active["title"] or "Agent conversation")
    except LookupError as exc:
        return str(exc)
    limit = 3500
    if len(text) > limit:
        text = text[:limit] + f"\n\n... cut for chat ({len(text) - limit} more characters). The full export: /api/agent/sessions/{active['desktop_session_key']}/export"
    return text


async def cmd_modelinfo(ctx: CmdContext, args: list[str]) -> str:
    """Capabilities, price and limits of a model, and how much of its allowance is used (roadmap PM)."""
    from bot import bot_instances, model_catalog
    from bot.agent_runtime import usage_limits

    sub = args[0].lower() if args else ""
    if sub == "refresh":
        source = await model_catalog.refresh(force=True)
        return f"Model catalog: {source}."
    if sub == "usage":
        rows = usage_limits.report(1)
        if not rows:
            return "No model calls in the last 24 hours."
        return "Last 24 hours:\n" + "\n".join(
            f"  {r['provider']}/{r['model']}: {r['calls']} calls, {r['tokens']:,} tokens"
            + (f", {r['rate_limited']} rate-limited" if r["rate_limited"] else "") for r in rows[:25])
    ref = args[0] if args else ""
    if not ref and ctx.instance_id is not None:
        inst = bot_instances.get_instance(ctx.instance_id) or {}
        ref = str(inst.get("model") or "")
    if not ref:
        return "Usage: /modelinfo <provider/model> | usage | refresh"
    provider, _, model = ref.partition("/") if "/" in ref else ("anthropic", "", ref)
    info = model_catalog.lookup(provider, model)
    snap = usage_limits.snapshot(provider, model)
    lines = [model_catalog.describe(info)]
    for w in snap["windows"]:
        lines.append(f"  {w['name']}: {w['used']:,} of {w['limit']:,} used, {w['remaining']:,} left; "
                     f"frees up {usage_limits.show_time(w['resets_at'])} (in {usage_limits.show_span(w['resets_in_s'])})")
    if snap["blocked_until"]:
        lines.append(f"  the provider asked us to wait until {usage_limits.show_time(snap['blocked_until'])}")
    lines.append(f"  last 24 h: {snap['calls_24h']} calls, {snap['tokens_24h']:,} tokens")
    return "\n".join(lines)


async def cmd_insights(ctx: CmdContext, args: list[str]) -> str:
    if ctx.instance_id is None:
        return "This chat isn't linked to a bot instance."
    days = 7
    if args and args[0].isdigit():
        days = max(1, min(90, int(args[0])))
    data = db.get_insights(ctx.instance_id, days=days)
    if not data["by_day"]:
        return f"No activity in the last {days} day(s)."
    lines = [f"Last {days} day(s) — {data['messages_in']} messages in:"]
    for day, stats in sorted(data["by_day"].items()):
        lines.append(f"  {day}: {stats['success']} ok, {stats['failed']} failed, {stats['tokens']} tokens")
    return "\n".join(lines)


def _parse_backend_flag(text: str) -> tuple[str, Optional[str]]:
    parts = text.rsplit("--backend=", 1)
    if len(parts) == 2:
        rest, override = parts
        override = override.strip().split()[0]
        if override in VALID_BACKENDS:
            return rest.strip(), override
    return text, None


COMMANDS: dict[str, Callable[[CmdContext, list[str]], Any]] = {
    "whoami": cmd_whoami,
    "start": cmd_help,
    "help": cmd_help,
    "status": cmd_status,
    "gateway": cmd_gateway,
    "backend": cmd_backend,
    "model": cmd_model,
    "mcp": cmd_mcp,
    "devices": cmd_devices,
    "project": cmd_project,
    "effort": cmd_effort,
    "agent_settings": cmd_agent_settings,
    "auto_manage": cmd_auto_manage,
    "estop": cmd_estop,
    "mcp_external": cmd_mcp_external,
    "hooks": cmd_hooks,
    "new": cmd_new_session,
    "desktop_projects": cmd_desktop_projects,
    "sessions": cmd_sessions,
    "resume": cmd_resume,
    "title": cmd_title,
    "profile": cmd_profile,
    "stop": cmd_stop,
    "pause": cmd_pause,
    "agents": cmd_agents,
    "approve": cmd_approve,
    "deny": cmd_deny,
    "rollback": cmd_rollback,
    "undo": cmd_undo,
    "branch": cmd_branch,
    "compress": cmd_compress,
    "worktree": cmd_worktree,
    "kanban": cmd_kanban,
    "topic": cmd_topic,
    "skills": cmd_skills,
    "usage": cmd_usage,
    "modelinfo": cmd_modelinfo,
    "export": cmd_export,
    "insights": cmd_insights,
    "commands": cmd_commands,
}

# Commands whose handler wants the raw remainder text, not a split arg
# list — same reasoning as /ask always having (prompt can contain
# arbitrary punctuation/backend flags that word-splitting would mangle).
_RAW_ARG_COMMANDS: dict[str, Callable[[CmdContext, str], Any]] = {
    "ask": cmd_ask,
    "background": cmd_background,
    "queue": cmd_queue,
    "steer": cmd_steer,
    "cron": cmd_cron,
    "loop": cmd_loop,
    "heartbeat": cmd_heartbeat,
    "memory": cmd_memory,
    "routine": cmd_routine,
    "route": cmd_route,
}

_DESKTOP_COMMANDS = {
    "start_desktop": "start",
    "stop_desktop": "stop",
    "restart_desktop": "restart",
}


async def dispatch_command(text: str, ctx: CmdContext) -> Optional[str]:
    """Parses a raw message as a slash command and runs it, returning the
    reply text — or None if `text` isn't a recognized command, so the
    caller falls through to a normal router.ask() instead of the message
    silently vanishing. /ask (and the other raw-text commands) is handled
    here too, not just the bare prefix-less relay, so all three platforms
    accept the same explicit `/ask --backend=... <text>` form Telegram
    already documents."""
    text = (text or "").strip()
    if not text.startswith("/"):
        # Plain chat is not tier-gated on any platform (Telegram's on_text never
        # was); the tiers govern slash commands.
        return None
    cmd, *rest = text[1:].split(None, 1)
    cmd = slash_commands.resolve_command(cmd) or cmd
    args_text = rest[0] if rest else ""
    args = args_text.split() if args_text else []
    denied = access_denied(ctx, cmd)
    if denied is not None:
        return denied

    if cmd in _RAW_ARG_COMMANDS:
        return await _RAW_ARG_COMMANDS[cmd](ctx, args_text)
    if cmd in _DESKTOP_COMMANDS:
        return await cmd_desktop(ctx, _DESKTOP_COMMANDS[cmd], args)
    handler = COMMANDS.get(cmd)
    if handler is not None:
        return await handler(ctx, args)

    # A Markdown command file (.claude/commands/name.md, ...) is a saved prompt: send its text to the agent.
    from bot import custom_commands
    from bot.agent_runtime import tools as _agent_tools

    try:
        workspace = _agent_tools.resolve_workspace(ctx.instance_id or 0, (ctx.session or {}).get("project_cwd"))
    except Exception:  # noqa: BLE001
        workspace = None
    prompt = custom_commands.expand(cmd, args_text, workspace)
    if prompt is not None:
        return await _RAW_ARG_COMMANDS["ask"](ctx, prompt)

    from bot import plugins as plugin_registry

    plugin_cmd = plugin_registry.get_command(cmd)
    if plugin_cmd is not None:
        if plugin_cmd["raw_args"]:
            return await plugin_cmd["handler"](ctx, args_text)
        return await plugin_cmd["handler"](ctx, args)
    return None
