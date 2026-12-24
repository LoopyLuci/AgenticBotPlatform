"""Shared pytest fixtures.

`temp_db` points bot.db at a fresh, throwaway SQLite file for the
duration of one test — never the real data/bot.db. This is the same
monkeypatch-DB_PATH-and-reset-the-cached-connection pattern used by every
ad-hoc verification script earlier in this project's history, just made
reusable and permanent instead of hand-written and discarded each time.
"""
from __future__ import annotations

import atexit
import os
import shutil
import sys
import tempfile
from pathlib import Path

# The developer's private overlay (ABP_PRIVATE_DIR, bot/extensions.py) is read at import time too: drop it before any
# bot module loads, so a test run never sees the developer's private config or extensions.
os.environ.pop("ABP_PRIVATE_DIR", None)

# Must run BEFORE any `from bot...` import anywhere in the test session —
# bot/support_bot/hybrid.py loads its persisted classifier state from
# bot.support_bot.model_io.CURRENT_PATH once, at module import time, not
# per-call. Without this override, a real data/support_bot_models/current.json
# left behind by live desktop testing in this same checkout would
# silently win over what every Support Bot test expects to be trained
# fresh from the current bot/support_bot/training_data.py. See
# model_io.py's own comment on CURRENT_PATH for the full explanation.
# A fresh directory per test process (each pytest-xdist worker is its own
# process): nothing persists between runs, so one run's retrained model can
# never leak into the next, and parallel workers never share a file. Set
# unconditionally (not setdefault): a worker inherits the controller's
# environment and must still get its own directory.
_STATE = Path(tempfile.mkdtemp(prefix="abp-pytest-"))


def _drop_state() -> None:
    db = sys.modules.get("bot.db")
    if db is not None:
        db.close_conn()           # Windows will not delete a folder that holds an open database
    shutil.rmtree(_STATE, ignore_errors=True)


atexit.register(_drop_state)
os.environ["AGENTICBOTPLATFORM_SUPPORT_BOT_MODEL_PATH"] = str(_STATE / "support_bot_model.json")
# Same rationale, for bot/support_bot/module_manifest.py's per-Knowledge-
# Module persisted models and manifest — see that module's own comment.
os.environ["AGENTICBOTPLATFORM_SUPPORT_BOT_MODULES_DIR"] = str(_STATE / "support_bot_modules")
os.environ["AGENTICBOTPLATFORM_SUPPORT_BOT_MANIFEST_PATH"] = str(_STATE / "support_bot_manifest.json")
# The live WatchDog (bot/redblue/live.py) journals every incident it sees to data/redblue/ under the project root, which in a
# checkout that also runs ABP is the live install's journal. Tests run tools and permission checks constantly (the
# confinement stress tests try escapes on purpose): off for the session; tests/test_redblue_live.py turns it on with a tmp journal.
os.environ["ABP_REDBLUE_WATCHDOG"] = "off"

# The machine-wide suite lock (bot/conductor/shards.py): a test must neither wait for a real run on this machine nor block one.
os.environ["ABP_SUITE_LOCK"] = str(_STATE / "suite.lock")

# Same rule, same reason, for the process layer: bot/sandbox_ns/guard.py wraps subprocess.Popen so
# every process this session starts is windowless. In the real app this is a boot-time call from
# every entry point (bot/main.py, abp_cli, bot/tui, ...); in the test session it belongs here, in
# the one file that is imported before any test module - otherwise every test outside
# tests/test_sandbox_ns.py spawns unguarded and the blank console window this exists to stop is
# one ordinary subprocess call away. A test that needs the real Popen uninstalls it locally and
# puts it back (tests/test_sandbox_ns.py does exactly that).
from bot.sandbox_ns import guard as _sandbox_guard  # noqa: E402

_sandbox_guard.install()

# The window question can only be answered by Windows itself, so tests/no_windows_plugin.py polls
# EnumWindows for new visible console windows during the session and fails whichever test was
# running. ABP_ALLOW_WINDOWS=1 turns it off for a person deliberately debugging a popup.
pytest_plugins = ["no_windows_plugin"]

import pytest  # noqa: E402

from bot import db as db_module  # noqa: E402


_COMMITTED: dict = {}


def _committed_backends():
    """The committed config/backends.yaml, read once. A checkout that also runs ABP keeps its live settings in that same
    file (a linked skill library, router models, ...), and tests must see the shipped defaults, not this machine's."""
    if "text" not in _COMMITTED:
        import subprocess

        text = None
        try:
            r = subprocess.run(["git", "show", "HEAD:config/backends.yaml"], cwd=Path(__file__).resolve().parent.parent,
                               capture_output=True, text=True, encoding="utf-8", timeout=20)
            text = r.stdout if r.returncode == 0 and r.stdout.strip() else None
        except (OSError, subprocess.SubprocessError):
            pass
        _COMMITTED["text"] = text
    return _COMMITTED["text"]


# The main database: a test that does not ask for temp_db must not use the checkout's real data/bot.db either (a fresh
# clone has none, so its tables were missing - Linux VM runs failed on it; a developer's holds real data). One file per
# test process, pointed at once (not per test: reopening a connection for every test ran a Linux worker out of file
# descriptors); temp_db and wider-scoped fixtures that point it elsewhere restore it to this.
_WORKER_DB = _STATE / "bot.db"
db_module.DB_PATH = _WORKER_DB
_worker_db_ready = False


@pytest.fixture(autouse=True)
def _local_chat_tests_have_a_hub(request, monkeypatch):
    """Local Chat tests drive turns with a stand-in agent and no hub (ABP_NO_MODULE_PROVIDERS): chat.send's "no hub answers,
    refuse at once" check would refuse them all. A test about that check has "no_hub" in its name and keeps it."""
    if "localchat" in request.module.__name__ and "no_hub" not in request.node.name:
        from bot.localchat import chat

        monkeypatch.setattr(chat, "_hub_or_raise", lambda: None)


@pytest.fixture(autouse=True)
def _no_machine_mm_home(monkeypatch, tmp_path_factory):
    """MM_HOME set on the machine (a ModelMistress home off the system drive) names the real hub's control file: no test may
    find that hub. A test about the home sets MM_HOME itself."""
    monkeypatch.setenv("MM_HOME", str(tmp_path_factory.mktemp("mm-home-none")))


@pytest.fixture(autouse=True)
def _hwguard_off_and_isolated(monkeypatch, tmp_path_factory):
    """The hardware guard (bot/hwguard) reads the machine's live load and WHEA log: no test is slowed or capped by it, and
    none sees the machine-wide slot. A test about the guard switches it back on itself."""
    monkeypatch.setenv("ABP_HWGUARD", "off")
    monkeypatch.setenv("ABP_HWGUARD_DIR", str(tmp_path_factory.mktemp("hwguard")))


@pytest.fixture(autouse=True)
def _no_grok_sign_in(monkeypatch):
    """The model picker lists Grok models from the real `grok models` when grok is installed and signed in: no test may depend
    on that machine state (tests/test_localchat_grok.py keeps the real parser)."""
    from bot.localchat import catalog

    monkeypatch.setattr(catalog, "grok_models", lambda ttl_s=600.0: [])


@pytest.fixture(autouse=True)
def _no_real_grok_vm(monkeypatch):
    """A confined Grok turn in the real VM costs Grok tokens and minutes: no test may start one by accident (a default that
    reaches it must fail loudly). Live checks call bot.agent_runtime.grok_vm directly, outside the suite."""
    from bot.agent_runtime import grok_vm

    def refuse(*a, **k):
        raise AssertionError("a test reached the real Grok VM (grok_vm.run_task): inject run_vm instead")
    monkeypatch.setattr(grok_vm, "run_task", refuse)


@pytest.fixture(autouse=True)
def _no_real_hermes_gateway(monkeypatch):
    """`hermes serve` is a daemon that outlives the test run, on the developer's own Hermes profile: a route that asks a
    gateway for its models would start one. Tests see a machine without Hermes; one about the spawn patches this itself."""
    from bot.backends import hermes_gateway_backend

    async def refuse(*a, **k):
        raise FileNotFoundError("no real Hermes in tests")

    monkeypatch.setattr(hermes_gateway_backend, "async_spawn", refuse)


@pytest.fixture(autouse=True)
def _no_live_cacheit(monkeypatch):
    """The conductor's caches (bot/conductor/cache.py, buildcache.py) talk to the live CacheIt hub when it runs: no test may read
    a pass recorded by the real machine or write one into it. Tests that want a cache inject their own backend."""
    from bot.conductor import cache as cachelib

    def _down():
        raise OSError("no live CacheIt in tests")

    monkeypatch.setattr(cachelib, "_module_backend", _down)


@pytest.fixture(autouse=True)
def _agent_trash_in_tmp(monkeypatch, tmp_path):
    """An agent's apply_patch removals move files to the trash (bot/agent_runtime/trash.py). No test may leave
    files in the real data folder's trash, so every test gets its own."""
    from bot.agent_runtime import trash

    monkeypatch.setattr(trash, "trash_root", lambda: tmp_path / "agent-trash")


@pytest.fixture(autouse=True)
def _isolated_cicd_event_store(monkeypatch, tmp_path):
    """Instrumented scripts (release, pipeline) record into the CI/CD event
    store. No test may ever write into the real one, so every test gets its own."""
    global _worker_db_ready
    if not _worker_db_ready and Path(db_module.DB_PATH) == _WORKER_DB:   # its tables, once per test process
        db_module.init_db()
        _worker_db_ready = True
    monkeypatch.setenv("ABP_CICD_DB", str(tmp_path / "cicd-events.db"))
    # Same for agent traces (bot/agent_runtime/trace.py): every native-agent turn records one.
    monkeypatch.setenv("ABP_AGENT_TRACE_DB", str(tmp_path / "agent-traces.db"))
    # Providers served by running module hubs (ModelMistress, an extension's) are real processes on the developer's
    # machine; tests that want them clear this (tests/test_module_providers.py).
    monkeypatch.setenv("ABP_NO_MODULE_PROVIDERS", "1")
    monkeypatch.setenv("ABP_AGENT_STATE_DIR", str(tmp_path / "agent-state"))
    # The work board (bot/coordination): a database of its own per test, and never the AgentSentinel on this machine.
    monkeypatch.setenv("ABP_COORDINATION_DB", str(tmp_path / "coordination.db"))
    monkeypatch.setenv("ABP_COORDINATION_BACKEND", "local")
    from bot import coordination as _coordination

    _coordination.reset()
    # Privacy mode and the memory vault: never the developer's (privacy mode on would refuse every test's cloud backend).
    monkeypatch.setenv("ABP_PRIVACY_FILE", str(tmp_path / "privacy.json"))
    monkeypatch.setenv("ABP_MEMORY_DIR", str(tmp_path / "memory-vault"))
    monkeypatch.setenv("ABP_RESOLVER_FILE", str(tmp_path / "resolver.json"))
    # The Sandbox Nervous System's live process file: a test's reaper must never see (and kill) what another
    # xdist worker, or the developer's running ABP, recorded.
    monkeypatch.setenv("ABP_SANDBOX_NS_FILE", str(tmp_path / "sandbox_ns" / "live.json"))
    # Machine-wide claims on bot tokens (bot/poller_claim.py): a test bot must never park behind, or block, the
    # developer's running ABP.
    monkeypatch.setenv("ABP_POLLER_CLAIM_DIR", str(tmp_path / "poller-claims"))
    monkeypatch.delenv("ABP_CICD_RUN", raising=False)
    # The developer's private overlay (bot/extensions.py): its config and extensions must never leak into a test;
    # tests that exercise the overlay set their own.
    monkeypatch.delenv("ABP_PRIVATE_DIR", raising=False)
    # The model catalog (models.dev) is a downloaded cache; a test must never see the developer's copy.
    from bot import model_catalog, model_pricing
    from bot.agent_runtime import context_window

    monkeypatch.setattr(model_pricing, "CACHE_PATH", tmp_path / "models-dev-cache.json")
    monkeypatch.setitem(model_pricing._memory_cache, "data", None)
    monkeypatch.setattr(model_catalog, "_disk", {"mtime": None, "data": None})
    context_window._catalog_windows.clear()
    # The provider store keeps removed providers and their (encrypted) keys; a test must not write to the real
    # one, nor create a vault key in the real data folder.
    from bot import provider_store

    monkeypatch.setattr(provider_store, "STORE_PATH", tmp_path / "provider-store.db")
    monkeypatch.setattr(provider_store, "_history_summaries", lambda: [])
    monkeypatch.setenv("ABP_VAULT_DIR", str(tmp_path / "vault"))
    # Config files: a test may never write the checkout's real config/providers.yaml (it holds the developer's
    # provider API keys; fake test providers were found leaked into it) or config/backends.yaml. Each test gets
    # private copies; what it reads is unchanged.
    import shutil as _shutil

    from bot import providers as _providers
    from bot.config import config as _config

    prov = tmp_path / "isolated-providers.yaml"
    monkeypatch.setattr(_providers, "PROVIDERS_PATH", prov)
    monkeypatch.setattr(_providers._manager, "path", prov)
    monkeypatch.setattr(_providers._manager, "_data", {})
    backends = tmp_path / "isolated-backends.yaml"
    committed = _committed_backends()
    if committed is not None:
        backends.write_text(committed, encoding="utf-8")
    elif Path(_config.path).is_file():
        _shutil.copy2(_config.path, backends)
    monkeypatch.setattr(_config, "path", backends)
    # ...and the in-memory copy must match that file: otherwise config.current still holds whatever the previous test
    # wrote, and a test reading it sees another test's settings (an importer test did, and wrote nothing because of it).
    monkeypatch.setattr(_config, "_data", _config._read_yaml() if backends.is_file() else {})
    # The Sentinel's journal, backups, scan results and boot records: never the real data folder.
    from bot.sentinel import backup as s_backup, bootguard as s_boot, bug_hunter as s_bugs, cve as s_cve
    from bot.sentinel import journal as s_journal, security as s_security

    sdir = tmp_path / "sentinel"
    monkeypatch.setattr(s_journal, "SENTINEL_DIR", sdir)
    monkeypatch.setattr(s_backup, "BACKUPS_ROOT", tmp_path / "backups")
    monkeypatch.setattr(s_cve, "RESULTS_PATH", sdir / "cve.json")
    monkeypatch.setattr(s_cve, "CACHE_PATH", sdir / "osv-cache.json")
    monkeypatch.setattr(s_security, "MANIFEST_PATH", sdir / "code-manifest.json")
    monkeypatch.setattr(s_boot, "BOOTS_PATH", sdir / "boots.json")
    monkeypatch.setattr(s_boot, "LKG_DIR", sdir / "last-known-good")
    # The .env a backup copies (and the dashboard/TUI tests write) and the config files it globs: a private project
    # root. Otherwise a backup reads the checkout's (or ~/.claude's) real .env at the instant another xdist worker
    # replaces it, and Windows answers PermissionError.
    from bot import envfile as _envfile

    proj = tmp_path / "project"
    (proj / "config").mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(s_backup, "PROJECT_ROOT", proj)
    monkeypatch.setattr(_envfile, "PROJECT_ENV", proj / ".env")
    monkeypatch.setattr(_envfile, "GLOBAL_ENV", proj / "global.env")
    monkeypatch.setattr(_envfile, "CONFIG_PATH", backends)
    monkeypatch.setattr(_envfile, "BACKUP_DIR", proj / "data" / "env_backups")
    monkeypatch.setenv("ABP_ANDROID_KEYSTORE", str(tmp_path / "no-keystore"))
    monkeypatch.setenv("ABP_INSTALL_POINTER", str(tmp_path / "abp-install.json"))
    s_bugs._reset_for_tests(sdir / "issues.json")
    s_journal._reset_for_tests()
    s_boot._reset_for_tests()


@pytest.fixture
def fake_browser():
    """A stand-in for a browser session the agent opened, sitting in bot.agent_runtime.browser._sessions.

    Every exit path (abp_run, abp_cli, abp_acp) has to close whatever is in there - the module's own
    shutdown_all() does, and a real Chromium is only needed where the test starts one (tests/test_browser.py).
    Yields the session; if it is still open when the test ends, that is the failure."""
    from bot.agent_runtime import browser

    class Session:
        closed = False

        async def close(self):
            self.closed = True

    session = Session()
    browser._sessions["fake"] = session
    yield session
    browser._sessions.pop("fake", None)
    assert session.closed, "the browser outlived the run that opened it"


@pytest.fixture
def temp_db(monkeypatch, tmp_path):
    monkeypatch.setattr(db_module, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(db_module, "_conn", None)
    conn = db_module.get_conn()
    db_module.init_db()
    # bot_instances.BACKUP_DIR is a module-level constant pointing at the
    # REAL data/bot_instances_backups/ — not test-isolated by the DB-path
    # patch above. Without this, every test that creates/updates/deletes a
    # bot instance (a lot of them) leaks a real JSON file into the shared
    # project directory forever. Confirmed: this was unpatched for the
    # project's entire history and left 47,000+ files there, which in turn
    # made the dashboard's Bots-tab backups table (no row cap) render an
    # enormous DOM and made the whole app sluggish to resize/scroll.
    from bot import bot_instances as bot_instances_module

    monkeypatch.setattr(bot_instances_module, "BACKUP_DIR", tmp_path / "bot_instances_backups")
    yield conn
    db_module.close_conn()   # its connection and every per-thread one opened to its file
    monkeypatch.setattr(db_module, "_conn", None)
