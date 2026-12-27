"""Entrypoint — runs the Telegram bot and the dashboard API in one process,
sharing one asyncio event loop and one SQLite connection.

Usage:
    python -m bot.main              # serve now, lead as soon as the lease is free
    python -m bot.main --standby    # serve now, but never lead

Two things are deliberately decoupled from the process itself:

  the API       the dashboard answers from the moment it is up, whether or
                not this process leads anything. That is what makes a live
                instance a usable hot-swap target: the gate can health-check
                it and route to it before it owns a single singleton.
  the singletons everything in bot/lease.py's LEASE_GATED list - platform
                bots/pollers, the scheduler, the memory fabric, local AI, ...
                - runs only while this process holds the leader lease on its
                data directory. So a standby instance can sit there fully
                warmed up without two pollers fighting over one bot token.

The role comes from the environment, never from config (config is shared by
every instance on the same data):

    ABP_STANDBY=1           --standby: serve the API, never take the lease.
    ABP_SANDBOX_INSTANCE=1  an agent's private copy of the state: never leads,
                            and never starts an outward connector at all.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import logging.handlers
import os
import signal
import sys
import threading
import time
from typing import TYPE_CHECKING, Optional

from dotenv import load_dotenv

from bot.envfile import PROJECT_ROOT as ROOT
from bot.envfile import ensure_dashboard_token, resolve as resolve_env_path
from bot import lease
from bot import tasks as bg

if TYPE_CHECKING:
    import telegram.ext

_env_path = resolve_env_path()
load_dotenv(_env_path)
# A fresh install's .env has no DASHBOARD_TOKEN yet — generate and persist
# one now rather than ever asking a human to invent/paste one. Must run
# after load_dotenv() (so an existing token already in the process's
# real env wins) but before anything reads DASHBOARD_TOKEN.
# `setdefault` is not enough: a blank `DASHBOARD_TOKEN=` line makes
# load_dotenv() put an EMPTY STRING in the environment, setdefault then
# keeps it, and the process ran with no token at all (which also opened
# the token-bootstrap routes). Only generate when there is no real value —
# a host that supplies its own token never gets its .env rewritten.
if not os.environ.get("DASHBOARD_TOKEN"):
    os.environ["DASHBOARD_TOKEN"] = ensure_dashboard_token()

LOG_DIR = ROOT / "logs"
try:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    # A read-only checkout (ABP embedded as a submodule without ABP_HOME) must
    # not die here, at import time, before logging exists to say why. Log to
    # the temp dir instead; setting ABP_HOME is the real fix for state.
    import tempfile
    from pathlib import Path

    LOG_DIR = Path(tempfile.gettempdir()) / "agenticbotplatform-logs"
    LOG_DIR.mkdir(parents=True, exist_ok=True)


def _log_uncaught_exception(exc_type, exc_value, exc_tb) -> None:
    """sys.excepthook replacement — catches anything that escapes all the
    way to the top of the main thread uncaught. Every OTHER error path in
    this file already flows through logging (a normal try/except that
    calls logger.exception/.error, or _handle_asyncio_exception below for
    a task's own unhandled exception) and therefore already reaches both
    logs/bot.log and the Activity tab (bot/activity_log.py's ring buffer
    sits on the root logger) — this is specifically the one class of
    error that wouldn't: a genuinely unhandled exception that unwinds the
    whole process. Without this, that exact class of failure printed to
    stderr only (Python's default behavior) and left zero trace in either
    place, exactly the kind of silent, hard-to-diagnose crash this
    project has hit more than once. Still calls the real default hook
    afterward, so a direct terminal run keeps seeing the traceback too."""
    if issubclass(exc_type, KeyboardInterrupt):
        sys.__excepthook__(exc_type, exc_value, exc_tb)
        return
    logging.getLogger("bot.uncaught").critical(
        "unhandled exception reached the top level — the process is about to exit",
        exc_info=(exc_type, exc_value, exc_tb),
    )
    sys.__excepthook__(exc_type, exc_value, exc_tb)


def _log_uncaught_thread_exception(args: threading.ExceptHookArgs) -> None:
    """threading.excepthook replacement — sys.excepthook above only ever
    fires for the main thread; this is the same safety net for any other
    (a background worker, an asyncio.to_thread call, a library's own
    thread) that lets an exception escape uncaught."""
    thread_name = args.thread.name if args.thread is not None else "?"
    logging.getLogger("bot.uncaught").critical(
        "unhandled exception in thread %r", thread_name,
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
    )
    threading.__excepthook__(args)


def setup_logging() -> None:
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%H:%M:%S")
    file_handler = logging.handlers.RotatingFileHandler(
        LOG_DIR / "bot.log", maxBytes=5_000_000, backupCount=5, encoding="utf-8"
    )
    file_handler.setFormatter(fmt)
    console_handler = logging.StreamHandler()
    console_handler.setFormatter(fmt)

    root = logging.getLogger()
    root.setLevel(logging.INFO)
    root.addHandler(file_handler)
    root.addHandler(console_handler)
    logging.getLogger("httpx").setLevel(logging.WARNING)

    sys.excepthook = _log_uncaught_exception
    threading.excepthook = _log_uncaught_thread_exception

    from bot import activity_log, diagnostics

    activity_log.install()
    diagnostics.install()


logger = logging.getLogger("bot.main")


def _handle_asyncio_exception(loop: asyncio.AbstractEventLoop, context: dict) -> None:
    """Windows' Proactor event loop routinely raises ConnectionResetError
    from its own _call_connection_lost cleanup when a long-poll socket
    (Telegram's HTTP client cycling connections) gets closed by the remote
    side first — harmless, but the default handler logs it at ERROR with a
    full traceback on every occurrence, which under load can happen often
    enough to drown out errors that actually matter. Everything else still
    goes through asyncio's normal default handling unchanged."""
    exc = context.get("exception")
    handle = context.get("handle")
    if (
        isinstance(exc, ConnectionResetError)
        and handle is not None
        and "_call_connection_lost" in repr(handle)
    ):
        logger.debug("benign Proactor connection-lost cleanup: %s", exc)
        return
    loop.default_exception_handler(context)


async def build_telegram_instance(row: dict, *, api_base_url: str = "", polling_error_callback=None) -> "telegram.ext.Application":
    """Builds, initializes, and starts polling for one Telegram bot
    instance — called once per enabled bot_instances row with
    platform="telegram" (bot/platform_supervisor.py owns the task that
    keeps each one alive). Public (not prefixed with _) since
    platform_supervisor imports it directly.

    `api_base_url` is python-telegram-bot's own `base_url` builder option — the
    full prefix including the trailing "/bot" (PTB appends "<token>/<method>"
    to it verbatim), e.g. a self-hosted Bot API server. Empty (the default, and
    every production path) means Telegram's real api.telegram.org.
    `polling_error_callback` is PTB's `error_callback`: platform_supervisor
    passes its own so a 409 Conflict from a second poller of this token stops
    the instance instead of being retried forever (see that module's docstring).
    """
    from telegram import BotCommand, BotCommandScopeAllGroupChats, BotCommandScopeAllPrivateChats, BotCommandScopeDefault
    from telegram.ext import Application, CommandHandler, MessageHandler, CallbackQueryHandler, filters

    from bot import handlers, outbox, slash_commands

    token = row["credentials"]["bot_token"]
    builder = Application.builder().token(token)
    if api_base_url:
        builder = builder.base_url(api_base_url)
    application = builder.build()
    application.bot_data["instance_id"] = row["id"]
    application.bot_data["instance_name"] = row["name"]
    application.bot_data["allowed_ids"] = {int(i) for i in row["allowed_user_ids"]}

    outbox.register(row["id"], lambda chat_id, text: application.bot.send_message(chat_id=chat_id, text=text))
    outbox.register_threaded(
        row["id"],
        lambda chat_id, text, thread_id: application.bot.send_message(
            chat_id=chat_id, text=text, message_thread_id=int(thread_id)
        ),
    )

    async def _send_file(chat_id, file_path, filename, caption):
        with open(file_path, "rb") as f:  # noqa: ASYNC230 — opening a handle is instant; the upload streams it
            await application.bot.send_document(chat_id=chat_id, document=f, filename=filename, caption=caption)

    outbox.register_file_sender(row["id"], _send_file)

    # Table-driven registration: every command lives once in
    # bot/slash_commands.py's registry (name + every alias), and one
    # CommandHandler dispatches all of them through handlers.on_command,
    # which resolves aliases and picks the right implementation — see that
    # module's docstring for why (mirrors the real Hermes Agent's
    # single-entry-point command dispatch instead of one PTB handler per
    # command, which had let /new_session silently go unregistered here).
    application.add_handler(CommandHandler(slash_commands.all_dispatchable_names(), handlers.on_command))
    application.add_handler(CallbackQueryHandler(handlers.on_callback))
    application.add_handler(MessageHandler(filters.Document.ALL, handlers.on_document))
    application.add_handler(MessageHandler(filters.PHOTO, handlers.on_photo))
    application.add_handler(MessageHandler(filters.VOICE | filters.AUDIO, handlers.on_voice))
    application.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handlers.on_text))

    await application.initialize()

    # Populates Telegram's native "/" command menu — nothing did this
    # before, so the blue "/" button showed nothing. Registered across all
    # three scopes so it shows up the same in DMs and groups.
    menu_commands = [BotCommand(name, desc) for name, desc in slash_commands.telegram_menu_commands()]
    for scope_cls in (BotCommandScopeDefault, BotCommandScopeAllPrivateChats, BotCommandScopeAllGroupChats):
        try:
            await application.bot.set_my_commands(menu_commands, scope=scope_cls())
        except Exception:
            logger.exception(
                "failed to register Telegram command menu (scope=%s) for instance %r",
                scope_cls.__name__, row["name"],
            )

    await application.start()
    await application.updater.start_polling(error_callback=polling_error_callback)
    logger.info("Telegram bot instance %r (id=%s) connected", row["name"], row["id"])
    return application


async def _start_dashboard(
    dash_app, host: str, port: int, *, max_attempts: int = 8, retry_delay_s: float = 2.0,
    giveup_is_critical: bool = True, startup_limit_s: float = 180.0,
):
    """Binds and starts the dashboard's uvicorn server, retrying on a bind
    failure instead of letting it take the whole process down.

    uvicorn's own Server.startup() calls `sys.exit(uvicorn.config.
    STARTUP_FAILURE)` — literally `3` — directly on an OSError from
    binding the socket (confirmed by reading uvicorn/server.py and
    uvicorn/config.py). That SystemExit propagates straight out of
    `asyncio.run(run())` and kills the entire interpreter, Telegram/
    Discord/etc. bots included, over what is very often a transient,
    self-resolving port conflict — most commonly a previous instance of
    this exact process that hasn't fully released the socket yet (the
    desktop app's own Rust side now also detects and handles this before
    ever spawning bot.main, but this process can just as well be started
    directly, by an older desktop build, or with something else briefly
    holding the port for any other reason — this needs to be safe on its
    own, not only when something else's pre-check has already run).

    uvicorn runs the app's own startup (the unit runtime, external MCP
    servers) BEFORE it binds, which can take tens of seconds. An attempt that
    is still starting is waited for (up to startup_limit_s), never taken for a
    bind failure: giving up on it started the app twice, and the abandoned
    first one then shut down the runtime the second one was using.

    A dead uvicorn.Server can't be restarted, so this builds a brand new
    Config/Server/task each attempt. Returns (server, dashboard_task)
    once genuinely bound and accepting connections, or (None, None) if
    every attempt failed — the caller keeps every OTHER subsystem
    (Telegram/Discord bots, scheduler, retention, mDNS, hot-reload)
    running either way, rather than taking the whole process down over
    the dashboard API alone.

    Critical detail that broke the first version of this fix: a Task
    whose coroutine raises SystemExit/KeyboardInterrupt is NOT handled
    like a Task raising a normal Exception — asyncio's own Task-stepping
    machinery deliberately lets those two propagate straight out of the
    event loop instead of storing them for a later `.result()`/
    `.exception()` call, confirmed by reproducing this fix's exact
    failure live (the retry loop below never even ran a second attempt;
    the whole process still died on the very first one). Catching
    SystemExit has to happen INSIDE the same coroutine frame uvicorn
    raises it from — _serve() below — never after the fact via the
    task's own result."""
    import uvicorn

    async def _serve(server: "uvicorn.Server") -> None:
        try:
            await server.serve()
        except SystemExit:
            # uvicorn's own bind-failure signal (see this function's
            # docstring) — swallowed here, at the source, so it can never
            # reach asyncio's Task-stepping machinery as an uncaught
            # BaseException and take the whole event loop down with it.
            pass

    for attempt in range(1, max_attempts + 1):
        uv_config = uvicorn.Config(dash_app, host=host, port=port, log_level="warning", loop="asyncio")
        server = uvicorn.Server(uv_config)
        dashboard_task = asyncio.create_task(_serve(server))
        began = time.monotonic()
        told = False
        while not (server.started or dashboard_task.done()):
            waited = time.monotonic() - began
            if waited >= startup_limit_s:
                break
            if waited >= 10 and not told:
                told = True
                logger.info("the dashboard is still starting (external tools can be slow); waiting for it")
            await asyncio.sleep(0.05)
        if server.started:
            if attempt > 1:
                logger.info("dashboard API bound %s:%s on attempt %s/%s", host, port, attempt, max_attempts)
            return server, dashboard_task
        # Bind failed — uvicorn's own logger.error(exc) already printed
        # the real OSError above this. Make sure the task is actually
        # finished (it should be, _serve() already swallowed the
        # SystemExit) before starting a fresh attempt.
        if not dashboard_task.done():
            dashboard_task.cancel()
        try:
            await dashboard_task
        except asyncio.CancelledError:
            pass
        logger.warning(
            "dashboard API failed to bind %s:%s (attempt %s/%s)",
            host, port, attempt, max_attempts,
        )
        if attempt < max_attempts:
            await asyncio.sleep(retry_delay_s)
    # Only the FIRST give-up is a CRITICAL (which also writes a crash report). The
    # supervisor's later once-every-30s retries pass giveup_is_critical=False —
    # otherwise a port held for a while wrote a crash report every 30 seconds.
    (logger.critical if giveup_is_critical else logger.warning)(
        "dashboard API could not bind %s:%s after %s attempts — continuing WITHOUT it. "
        "Telegram/Discord/other configured platforms are still running normally. Close "
        "whatever else is using this port (check `netstat -ano | findstr :%s` on Windows) "
        "and restart AgenticBotPlatform to restore the dashboard/GUI.",
        host, port, max_attempts, port,
    )
    return None, None


def _is_listening(server) -> bool:
    """Whether a started uvicorn server still has an open listening socket."""
    return any(sock.fileno() != -1 for srv in getattr(server, "servers", []) for sock in srv.sockets)


async def _supervise_dashboard(dash_app, host: str, port: int, stop_event: asyncio.Event, state: dict,
                               *, check_s: float = 10.0, retry_s: float = 30.0) -> None:
    """Keep the dashboard reachable until ABP stops.

    _start_dashboard()'s own max_attempts is a bounded initial burst (fast retries for the common case: something
    releases the port within a few seconds). If whatever holds the port sticks around much longer, this keeps trying at
    a slower interval instead of requiring the user to notice and restart the app. And if a listening socket ever closes
    while the server runs, the process would look healthy and answer nobody: that is noticed here and opened again."""
    first = True
    while not stop_event.is_set():
        server, task = state["server"], state["task"]
        if server is not None and (task.done() or not _is_listening(server)):
            logger.error("the dashboard stopped listening on %s:%s; starting it again", host, port)
            server.should_exit = True
            await asyncio.wait({task}, timeout=5)
            if not task.done():
                server.force_exit = True
                await asyncio.wait({task}, timeout=5)
            state.update(server=None, task=None)
            server = None
        if server is None:
            server, task = await (_start_dashboard(dash_app, host, port) if first else _start_dashboard(
                dash_app, host, port, max_attempts=1, giveup_is_critical=False))
            first = False
            state.update(server=server, task=task)
            if server is not None:
                logger.info("Dashboard listening on http://%s:%s", host, port)
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=retry_s if server is None else check_s)
        except asyncio.TimeoutError:
            pass


def _log_build_provenance() -> None:
    """Say which commit this process is actually running, at boot, and shout
    when it is not the checkout's.

    A release build runs the Python bundled next to its own exe
    (desktop-app/src-tauri/src/lib.rs's resolve_paths), so "I just restarted
    and it is still the old one" is a real, silent failure: the working tree
    is at HEAD, git is happy, and the app is serving code from days earlier
    out of a folder nothing has refreshed. The bundle's own build stamp
    (scripts/stage_bundle.py) is the only thing that can tell the two apart,
    so it is logged here, on every boot, before anything else goes wrong -
    and the same information is served on /healthz."""
    from bot.diagnostics import build_status

    try:
        info = build_status()
    except Exception:  # noqa: BLE001 - provenance is never worth failing a boot over
        return
    if info["stale"]:
        logger.warning(
            "this bundle was built from %s but the checkout is at %s - the running code is STALE, and the source tree "
            "you are looking at is not what is executing. Deploy it: python scripts/deploy_local.py",
            info["commit"] or "an unknown commit", info["checkout_commit"] or "an unknown commit",
        )
    elif info["commit"]:
        logger.info("running bundle %s%s (checkout HEAD)", info["commit"], " (dirty)" if info["dirty"] else "")
    elif info["checkout_commit"]:
        logger.info("no build stamp next to the bundled code; checkout HEAD is %s", info["checkout_commit"])


def _open_database() -> None:
    """db.init_db(), with the Sentinel's repairs in the way of the two
    failures that would otherwise stop ABP from ever starting again: a
    corrupted database file, and a database written by a newer ABP (someone
    rolled the app back)."""
    import sqlite3

    from bot import db
    from bot.sentinel import backup, journal, repair

    try:
        db.init_db()
        return
    except db.SchemaTooNewError as exc:
        good = backup.latest_verified_for_schema(db.SCHEMA_VERSION)
        if good is None:
            raise
        journal.alert("db.schema-too-new", f"{exc} Restoring backup {good['name']}, which this version can read "
                      "(the newer database is kept in data/backups/_replaced/).", level="critical")
        backup.restore_backup(good["name"], parts=("db",))
    except sqlite3.DatabaseError as exc:
        journal.alert("db.integrity", f"database failed to open ({exc}); repairing", level="critical")
        outcome = repair.repair_database()
        if not outcome["ok"]:
            raise
    db.init_db()


async def run() -> None:
    from bot import bot_instances, db, platform_supervisor
    from bot.runtime import legacy as _unit_adapter

    # the feature areas' background tasks (units) run only while this process leads, like the singletons they replace
    _unit_adapter.LEADER_GATED = True
    _unit_adapter.TASKS_ENABLED = True
    from bot.config import config
    from bot.sentinel import bootguard
    from bot.sentinel import sentinel as self_preservation

    bg.bind_loop(asyncio.get_running_loop())
    _open_database()
    logger.info("secrets loaded from %s (exists=%s)", _env_path, _env_path.exists())
    db.log_audit(actor="system", action="startup", detail=f"env: {_env_path}")
    _log_build_provenance()

    from bot import plugins as plugin_registry

    if bootguard.is_safe_mode():
        logger.warning("safe mode: plugins are not loaded this boot (see the Sentinel journal)")
    else:
        plugin_registry.load_enabled()
        # WebAssembly plugins, alongside the Python ones and under the same safe-mode rule. The
        # call is a no-op when the native module is not built - runtime.py has already said so
        # once by then - so ABP starts the same either way.
        from bot import wasm_plugins

        wasm_plugins.load_enabled()

    # The dashboard comes FIRST. The desktop app's window waits on it to finish loading, so nothing that can be
    # slow or fail (connecting external MCP servers, starting chat platforms, a flaky network) may sit in front of
    # it: those start right after, while the dashboard is already answering.
    # dashboard app, sharing this process/loop — see _start_dashboard()
    # above for the actual uvicorn.Server construction/retry.
    from bot.dashboard.server import build_app

    dash_app = build_app()
    host = os.environ.get("DASHBOARD_HOST", "127.0.0.1")
    port = int(os.environ.get("DASHBOARD_PORT", "8787"))

    stop_event = asyncio.Event()

    def _handle_signal(*_args):
        stop_event.set()

    loop = asyncio.get_running_loop()
    loop.set_exception_handler(_handle_asyncio_exception)
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _handle_signal)
        except NotImplementedError:
            pass  # Windows doesn't support add_signal_handler for SIGTERM

    # Holds whatever _start_dashboard() last returned, read by the
    # shutdown path below — a plain dict since _supervise_dashboard()
    # reassigns it from inside a background task, and shutdown needs to
    # see whatever the CURRENT values are at that point, not whatever
    # they were at the moment this task was created.
    dashboard_state: dict[str, object] = {"server": None, "task": None}

    dashboard_supervisor_task = asyncio.create_task(
        _supervise_dashboard(dash_app, host, port, stop_event, dashboard_state))
    bg.spawn(bootguard.watch(stop_event))

    # The Support Bot's neural net trains on first use if there is no saved model (see nn_model.py). Do that now, in a
    # thread, so it neither delays the dashboard nor makes the first Support Bot message wait for it.
    async def _warm_support_bot() -> None:
        try:
            from bot.support_bot import hybrid as _support_hybrid

            await asyncio.to_thread(_support_hybrid.warm_up)
        except Exception:
            logger.warning("Support Bot warm-up failed; it will train on first use instead", exc_info=True)

    from bot.agent_runtime import mcp_client

    # Outbound MCP server CONNECTIONS, deliberately not lease-gated: they are
    # per-process client connections with no shared state behind them, and an
    # agent driving a standby instance's tools expects them to be there.
    await mcp_client.connect_all_enabled()

    # ------------------------------------------------------------- the lease
    # Everything from here to mDNS is a singleton — it must not run twice
    # against one data directory (bot/lease.py's LEASE_GATED is the
    # authoritative list). The two closures below are what the lease
    # controller runs and un-runs, so leadership can move from one live
    # process to another (the gate's hot swap) with neither of them
    # restarting and neither of them losing its API.

    handles: dict[str, object] = {}
    # One start/stop at a time: the supervise loop and POST /api/lease/take are
    # separate coroutines and must never both be inside _start_singletons().
    lifecycle_lock = asyncio.Lock()

    async def _start_singletons() -> None:
        bg.spawn(_warm_support_bot())

        migrated_id = bot_instances.migrate_legacy_env_instance()
        if migrated_id is not None:
            logger.info("migrated legacy .env Telegram config into bot instance #%s", migrated_id)

        # A sandbox starts no poller at all, whatever its (copied, real-token)
        # config says — bot/lease.py's SANDBOX_BLOCKED is the rule and this is
        # its enforcement point. Two pollers on one Telegram token is not a
        # degraded sandbox, it is the real bot answering twice.
        outward_blocked = lease.sandbox_blocked_reason()
        if outward_blocked:
            logger.warning("outward connectors are off: %s", outward_blocked)
            instances: list = []
        else:
            instances = bot_instances.list_instances(enabled_only=True)
            await platform_supervisor.start_all_enabled(instances)

        if not instances:
            logger.info(
                "no bot instances configured yet — dashboard/desktop UI is still "
                "available to add one from the Bots tab"
            )

        # Kernel singletons (not feature areas): each starts on its own, so one that cannot start never stops the
        # rest. The feature areas' own background work (hosting, storage, localai, neurallab, memoryfabric, cluster)
        # runs as the tasks of their units (bot/runtime/legacy.py), started and stopped with the unit.
        tasks: list = []

        def _spawn(name: str, make) -> None:
            try:
                tasks.append(asyncio.create_task(make()))
            except Exception:  # noqa: BLE001 - one singleton failing must not stop the others
                logger.exception("could not start %s; continuing without it", name)

        def _providers_watch():
            from bot import providers as provider_registry   # config/providers.yaml too: a provider added outside the app is picked up at once

            return provider_registry._manager.watch_forever()

        def _hotreload_watch():
            from bot import hotreload

            return hotreload.watch_forever()

        def _scheduler():
            from bot import scheduler

            return scheduler.run_forever(stop_event)

        def _infra():
            from bot import infra_automation

            return infra_automation.run_forever(stop_event)

        def _peers_health():
            from bot import peers

            return peers.health_check_forever(stop_event)

        def _retention():
            from bot import retention

            return retention.run_forever(stop_event)

        def _coordination_watch():
            from bot.coordination import watch

            return watch.run_forever(stop_event)

        def _sentinel():
            self_preservation.start(loop, stop_event)
            return self_preservation.run_forever(stop_event)

        _spawn("config watcher", lambda: config.watch_forever())
        _spawn("providers watcher", _providers_watch)
        _spawn("hot reload", _hotreload_watch)
        _spawn("scheduler", _scheduler)
        _spawn("infra automation", _infra)

        # Reactive half of auto-management (bot/auto_manage.py) — a new
        # kanban card fires a real check-in for that board's owning instance,
        # if it's configured to react to this trigger. The scheduled half
        # needs no separate wiring here: it's a normal scheduled_commands row
        # (kind="auto_manage") the scheduler task above already polls.
        try:
            from bot import auto_manage, db as _db

            def _on_kanban_card_created(card_id: int) -> None:
                bg.spawn(auto_manage.maybe_trigger_from_kanban_card(card_id))

            _db.on_kanban_card_created(_on_kanban_card_created)
        except Exception:  # noqa: BLE001
            logger.exception("could not hook auto-management to new kanban cards; continuing without it")

        _spawn("peer health checks", _peers_health)

        # Git stacks' poller (bot/git_stacks.py): idle unless a stack has auto_deploy on.
        git_stacks_stop = None
        try:
            import threading as _threading

            from bot import git_stacks as _git_stacks
            git_stacks_stop = _threading.Event()
            _threading.Thread(target=_git_stacks.poller_forever, args=(git_stacks_stop,), daemon=True, name="git-stacks-poller").start()
        except Exception:  # noqa: BLE001
            git_stacks_stop = None
            logger.exception("could not start the git stacks poller; continuing without it")

        _spawn("retention", _retention)
        _spawn("sentinel", _sentinel)
        _spawn("work board stuck-work check", _coordination_watch)

        def _capacity_probe():
            from bot.capacity import probe

            return probe.run_forever(stop_event)

        _spawn("capacity recovery probe", _capacity_probe)

        def _modelmistress_hub():
            from bot.modelmistress import supervisor

            return supervisor.run_forever(stop_event)

        _spawn("modelmistress hub watchdog", _modelmistress_hub)

        def _capacity_prune():
            from bot.capacity import handoff

            return handoff.prune_forever(stop_event)

        _spawn("handoff pack pruning", _capacity_prune)

        def _manager_checkins():
            from bot.manager import checkin

            return checkin.run_forever(stop_event)

        _spawn("manager check-ins", _manager_checkins)

        try:
            from bot import mdns_advertise

            # Blocking (real socket I/O to send the mDNS announcement) but brief and
            # one-shot — off the event loop rather than a long-lived task. Failure
            # here (no multicast-capable network stack, etc.) is logged and
            # swallowed inside start() itself; this is discovery sugar for the
            # Android app's NsdDiscoveryClient, never a startup dependency.
            await asyncio.to_thread(mdns_advertise.start, port)
        except Exception:  # noqa: BLE001
            logger.exception("could not start mDNS advertisement; continuing without it")
        handles.update(tasks=tasks, git_stacks_stop=git_stacks_stop)

    async def _stop_singletons() -> None:
        """Give every singleton up, keeping the API answering. Cancels the
        loops instead of setting the process-wide stop_event, because this
        also runs mid-life when the gate hands the lease to a newer instance."""
        tasks: list = list(handles.pop("tasks", []) or [])
        git_stacks_stop = handles.pop("git_stacks_stop", None)
        if git_stacks_stop is not None:
            git_stacks_stop.set()
        # Politely: platform pollers get a real shutdown (stop_polling), which
        # is what keeps the next instance's poller from overlapping them on one
        # bot token.
        await platform_supervisor.stop_all()
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        self_preservation.stop()
        try:
            from bot import mdns_advertise

            await asyncio.to_thread(mdns_advertise.stop)
        except Exception:  # noqa: BLE001 — shutdown continues regardless
            logger.debug("mDNS advertisement could not be withdrawn", exc_info=True)

    async def _start() -> None:
        async with lifecycle_lock:
            await _start_singletons()

    async def _stop() -> None:
        async with lifecycle_lock:
            await _stop_singletons()

    singletons = lease.Controller(_start, _stop)
    lease.set_controller(singletons)
    supervisor_task = asyncio.create_task(singletons.supervise(stop_event))
    if lease.is_sandbox():
        logger.warning(
            "sandbox instance: %s. The API is fully usable; nothing reaches the outside world.",
            lease.sandbox_blocked_reason(),
        )
    elif singletons.lease.locked_by_other():
        logger.warning(
            "another ABP instance holds the leader lease on %s — serving the API only until it frees up",
            singletons.lease.path,
        )
    else:
        logger.info("no other instance holds the leader lease — leading")

    try:
        await stop_event.wait()
        bootguard.mark_closed()
    finally:
        logger.info("shutting down")
        # The lease goes first: giving it up stops every gated service and
        # releases the lock, so an instance waiting behind it can take over at
        # once instead of waiting out this process's whole shutdown.
        supervisor_task.cancel()
        await _stop_singletons()
        lease.set_controller(None)
        await dashboard_supervisor_task  # let its own retry loop notice stop_event and exit
        server = dashboard_state["server"]
        dashboard_task = dashboard_state["task"]
        if server is not None:  # None if every bind attempt ever failed
            server.should_exit = True
            await dashboard_task
        from bot.router import router as _router

        await _router.shutdown_backends()
        # Language servers and the headless browser are child processes that would
        # otherwise outlive ABP. Only touch the modules if something loaded them.
        for mod_name in ("bot.agent_runtime.code_intel", "bot.agent_runtime.browser"):
            mod = sys.modules.get(mod_name)
            if mod is not None:
                try:
                    await asyncio.wait_for(mod.shutdown_all(), timeout=10)
                except Exception:  # noqa: BLE001 — shutdown continues regardless
                    logger.warning("could not stop %s cleanly", mod_name, exc_info=True)
        cancelled = await bg.drain(5.0)
        if cancelled:
            logger.info("cancelled %d background task(s) still running at shutdown", cancelled)
        # Last, after every owner has had its chance to stop its own children cleanly: whatever is
        # still in a Sandbox Nervous System cell that is not meant to outlive ABP goes with it.
        # Daemons (persistent) are only released - they are supposed to keep running.
        from bot.sandbox_ns.registry import registry as ns_registry

        stopped = ns_registry.close_cells()
        if stopped:
            logger.info("sandbox-ns: stopped %d cell(s) left open at shutdown", stopped)
        db.log_audit(actor="system", action="shutdown")


def _parse_args(argv: Optional[list[str]] = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        prog="python -m bot.main",
        description="Serve ABP's API, and lead (run the singletons) whenever the leader lease is free.",
    )
    ap.add_argument(
        "--standby", action="store_true",
        help="serve the API but never take the leader lease, even when it is free "
             "(the same as ABP_STANDBY=1)",
    )
    return ap.parse_args(argv)


def main(argv: Optional[list[str]] = None) -> None:
    # First, before anything in this process can start a child: no console window may ever
    # appear on the person's desktop (bot/sandbox_ns/guard.py).
    from bot.sandbox_ns import guard, reaper

    guard.install()
    args = _parse_args(argv)
    if args.standby:
        os.environ[lease.STANDBY_ENV] = "1"
    setup_logging()
    # Then, before this run starts anything of its own: what the last run left running. Matched
    # by pid AND create time, so a pid Windows has since handed to something else is never
    # touched; daemons are persistent by policy and are left alone.
    left = reaper.reap(log=logger.info)
    if left["killed"]:
        logger.info("sandbox-ns: stopped %d process(es) left by a previous run", len(left["killed"]))
    # Before anything reads config: a crash loop rolls config back to
    # last-known-good and starts in safe mode (bot/sentinel/bootguard.py).
    from bot.sentinel import bootguard

    boot = bootguard.begin_boot()
    if ".env" in (boot.get("restored") or []):
        load_dotenv(_env_path, override=True)
    # Tell editors (the VS Code extension) where this ABP is: ~/.abp/install.json.
    from bot import editor_integrations

    editor_integrations.register_install()
    from bot import accept_guard

    accept_guard.install()      # before anything listens: see its docstring
    try:
        asyncio.run(run())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
