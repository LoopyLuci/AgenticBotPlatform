#!/usr/bin/env python
"""AgenticBotPlatform's local CI/CD pipeline — 100% on this machine, no cloud runner.

Replaces the GitHub Actions workflow this project used to push every
commit's checks to GitHub's own servers for. This runs the same checks
(Python tests/audit, Rust fmt/clippy/build, Android unit tests, Docker
image build) directly on your machine, then — only if every check that
actually ran passed —
installs the build into the folder the app is launched from and restarts
whichever local OS service is registered to run it, so a green pipeline
means the change is both verified and already live on this install.

That last step is scripts/deploy_local.py, run as-is: a rebuild on its own
is not a deploy (see deploy_local.py's docstring for how a build that lands
in CARGO_TARGET_DIR used to install nothing at all), and the result is
verified rather than assumed.

Invoked automatically by the pre-push git hook (scripts/git-hooks/pre-push,
installed via scripts/install_git_hooks.sh / .ps1) so `git push` itself is
the same trigger point GitHub Actions used to fire on. Can also be run
directly any time:

    python scripts/local_pipeline.py [--no-deploy]

Each check is best-effort about tools that aren't installed: Rust/Docker
checks are skipped (not failed) if cargo/docker aren't on PATH or the
Docker daemon isn't running — this mirrors the project's own "Docker is
optional, never required" stance (see the README's "Headless server
deployment" section) rather than forcing every contributor to have every
toolchain installed just to push a Python-only change.

It's also change-aware (see changed_files()): a push is diffed against
origin/main, and the Rust check, Docker build, and the whole stop/rebuild/
restart cycle are each skipped when the push doesn't touch anything that
step cares about — a docs-only or tests-only push shouldn't pay a multi-
minute Rust+Docker rebuild, or briefly kill the locally running instance,
for a change that instance has nothing new to pick up anyway. When the
changed scope can't be determined, everything runs — unknown always means
"assume the worst," never "assume nothing changed."

There's deliberately no attempt here to replicate the old "bare metal"
GitHub Actions job (spin up a second bot process and hit /healthz) —
doing that against this actual repo would either fight over the real
Telegram bot token with whatever instance is already running, or (worse)
touch the real data/bot.db, since bot/envfile.py's canonical-root pinning
means every local invocation resolves to the one real install on this
machine, not an isolated copy the way an ephemeral CI runner or a Docker
container is. The pytest suite's own FastAPI TestClient coverage (temp_db-
backed, see tests/conftest.py) is what stands in for that check locally.
"""

from __future__ import annotations

import argparse
import datetime
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import time
import traceback
from datetime import date
from pathlib import Path
from typing import NamedTuple, Optional

import psutil

sys.path.insert(0, str(Path(__file__).resolve().parent))
import release_guard  # noqa: E402  (shared pre-flight / lock-healing helpers)
import deploy_local  # noqa: E402  (the build -> stop -> install -> restart -> verify deploy itself)

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

# This script is not always started from a terminal: the pre-push hook (scripts/git-hooks/pre-push)
# is exec'd by git.exe, and anything that starts git.exe without a console - a GUI Git client, an
# editor, an agent's shell - leaves git.exe, the hook's bash and therefore THIS process with no
# console at all. A console-less parent is the one shape that turns into a blank window on this
# person's desktop: every console program started afterwards (cargo, ruff, pytest, docker, git, npm)
# allocates and *shows* a console of its own. bot/sandbox_ns/guard.py fixes that once, process-wide,
# by making subprocess.Popen windowless; a no-op off Windows. See docs/sandbox-nervous-system.md.
from bot.sandbox_ns import guard as _sandbox_guard  # noqa: E402

_sandbox_guard.install()

from abp_cicd import recorder  # noqa: E402  (telemetry: every pipeline run is recorded)

# The run being recorded; a no-op until _run_pipeline starts a real one.
_RUN: "recorder.Run" = recorder.Run(None, "pipeline")
IS_WINDOWS = platform.system() == "Windows"
IS_MACOS = platform.system() == "Darwin"
IS_LINUX = platform.system() == "Linux"


class Step:
    @staticmethod
    def head(text: str) -> None:
        print(f"\n=== {text} ===")

    @staticmethod
    def ok(text: str) -> None:
        print(f"  [ok]   {text}")

    @staticmethod
    def skip(text: str) -> None:
        print(f"  [--]   {text}")

    @staticmethod
    def doing(text: str) -> None:
        print(f"  ->     {text}")

    @staticmethod
    def warn(text: str) -> None:
        print(f"  [!]    {text}")

    @staticmethod
    def err(text: str) -> None:
        print(f"  [ERR]  {text}", file=sys.stderr)


def _venv_python() -> str:
    py = ROOT / ".venv" / ("Scripts/python.exe" if IS_WINDOWS else "bin/python")
    return str(py) if py.exists() else sys.executable


# The whole suite's wall-clock cap. 45 minutes on a quiet machine; a machine that runs other test suites at the same
# time (several agents working on worktrees) needs longer, without a code change: ABP_PIPELINE_PYTEST_TIMEOUT_MIN.
PYTEST_TIMEOUT = int(os.environ.get("ABP_PIPELINE_PYTEST_TIMEOUT_MIN", "45") or 45) * 60
BUILD_TIMEOUT = 30 * 60
# A liveness ping, not a build — must never share BUILD_TIMEOUT's 30 minutes.
# A Windows Docker Desktop backend hiccup that leaves `docker info` hanging
# is exactly what this bounds: fail fast and treat it the same as "daemon
# not running" (see check_docker) rather than wedging the whole push on an
# optional, best-effort check.
DOCKER_INFO_TIMEOUT = 12
# More failures than this is a real regression, not flakiness — don't re-run.
FLAKY_RERUN_LIMIT = 10
# Self-healing re-run: a timing/concurrency flake that lost under the heavy load a push creates (stop +
# rebuild + restart) often loses an immediate parallel re-run too. So re-run the failing subset SERIALLY,
# several times, letting the machine settle (backoff) between attempts. A test that passes on ANY attempt
# is a flake; only tests that fail EVERY attempt are real and block. Both tunable without a code change.
FLAKY_RERUN_ATTEMPTS = int(os.environ.get("ABP_PIPELINE_FLAKY_ATTEMPTS", "3") or 3)
FLAKY_SETTLE_BASE_S = float(os.environ.get("ABP_PIPELINE_FLAKY_SETTLE_S", "6") or 6)
# Machine is "busy enough to cause timing flakes" above this 1s CPU sample; we wait for it to drop (bounded).
FLAKY_BUSY_CPU_PCT = 70.0
FLAKY_BUSY_MAX_WAIT_S = 60.0


def _run(cmd: list[str], cwd: Optional[Path] = None, retries: int = 0,
         timeout: Optional[float] = BUILD_TIMEOUT) -> tuple[bool, str]:
    """Runs `cmd`, returning (ok, combined output). Retries on failure — a
    transient file lock (e.g. an antivirus scan mid-build) shouldn't fail
    the whole pipeline the way a real compile error should. A step that hangs
    is killed (its whole process tree, not just the one process this started
    — a hung `docker info`/gradlew/cargo call can itself spawn helpers) after
    `timeout` and reported as a failure instead of wedging the push forever.

    Deliberately Popen + manual wait rather than subprocess.run(timeout=...):
    that only kills the ONE process it started, so if THIS pipeline run is
    itself later force-killed (a person doing it by hand, or a previous
    pipeline getting reaped — see release_guard.reap_stale_processes), any
    child already past its own subprocess.run(timeout=) call is orphaned
    with nothing left to enforce ITS timeout — exactly how a stuck
    `docker info` from an aborted run survived to block every later one in
    a real session. Killing the full tree here means a killed pipeline
    process takes its own children down with it too."""
    attempt = 0
    proc: Optional[subprocess.Popen] = None
    out = ""
    returncode = 1
    while True:
        try:
            proc = subprocess.Popen(
                cmd, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                encoding="utf-8", errors="replace",       # tools print UTF-8; the console code page cannot decode it
                creationflags=subprocess.CREATE_NEW_PROCESS_GROUP if IS_WINDOWS else 0,
            )
        except FileNotFoundError:
            return False, f"{cmd[0]}: not found"
        try:
            out = proc.communicate(timeout=timeout)[0] or ""
            returncode = proc.returncode
        except subprocess.TimeoutExpired:
            try:
                release_guard.stop_processes([psutil.Process(proc.pid)])
            except psutil.Error:
                proc.kill()  # already gone, or psutil couldn't attach — plain kill as a fallback
            try:
                out = proc.communicate(timeout=5)[0] or ""
            except Exception:
                out = ""
            return False, f"{' '.join(cmd)}: timed out after {timeout:.0f}s\n{out}"  # whole: the pytest step keeps it on disk
        if returncode == 0 or attempt >= retries:
            break
        attempt += 1
        time.sleep(3)
    return returncode == 0, out


# Paths whose change actually requires each expensive step. Anything not
# under one of these (README/CHANGELOG/docs/tests-only edits, for example)
# doesn't need that step re-run — see changed_files() below.
RUST_PREFIXES = ("desktop-app/src-tauri/",)
# Each native/<crate> is its own island with its own gate (`build.py --check`: fmt, clippy, tests).
NATIVE_PREFIXES = ("native/",)
ANDROID_PREFIXES = ("android-app/",)
# The VS Code extension drives abp_acp (which runs turns through abp_run), so a change to
# either side re-runs its tests.
VSCODE_PREFIXES = ("integrations/vscode/", "abp_acp/", "abp_run/")
DOCKER_PREFIXES = ("bot/", "requirements.txt", "requirements.lock", "Dockerfile", "docker-compose.yml",
                   ".dockerignore", "scripts/docker-entrypoint.sh")
# The running instance's bot code, config, and app binary all come from a
# copy baked into the folder the app is launched from (see
# find_running_instance()'s docstring and deploy_local.py) — a push that
# doesn't touch any of these has nothing new for a stop/rebuild/restart
# cycle to actually pick up, so it's pure overhead to run one.
# scripts/stage_bundle.py and docs/api/openapi.json are in this list for the
# same reason: the first decides what the bundle contains, the second is the
# spec the restarted app is verified against.
DEPLOY_PREFIXES = ("bot/", "config/", "desktop-app/", "requirements.txt", "requirements.lock",
                   "abp_acp/", "abp_run/", "abp_agenteval/", "scripts/stage_bundle.py",
                   "docs/api/openapi.json", "native/", "abp_native/")


# The base..head this push is verified over (set by changed_files()); the ML diff-lint reviews the same range.
_DIFF_RANGE: Optional[str] = None


def _matches(changed: set[str], prefixes: tuple[str, ...]) -> bool:
    return any(f.startswith(prefixes) for f in changed)


def _undeployed_files(install_dir: Optional[Path] = None) -> set[str]:
    """Files that differ between the commit the installed bundle was built from (its .abp_build.json) and HEAD.
    A push range only says what is new to GitHub; when live runs an older commit than what was pushed (a deploy that
    built the wrong checkout), the difference must still deploy. Empty when unknown, current, or not an ancestor."""
    try:
        stamp = (install_dir or deploy_local.default_install_dir(ROOT)) / deploy_local.BUILD_STAMP
        built = str(json.loads(stamp.read_text(encoding="utf-8")).get("commit") or "").strip()
    except (OSError, ValueError, AttributeError):
        return set()
    if not built:
        return set()
    ok, head = _run(["git", "rev-parse", "HEAD"], cwd=ROOT)
    if not ok or head.strip() == built:
        return set()
    ok, _ = _run(["git", "merge-base", "--is-ancestor", built, "HEAD"], cwd=ROOT)
    if not ok:
        return set()
    ok, out = _run(["git", "diff", "--name-only", f"{built}..HEAD"], cwd=ROOT)
    if not ok:
        return set()
    return {line.strip().replace(os.sep, "/") for line in out.splitlines() if line.strip()}


def changed_files() -> Optional[set[str]]:
    """Files touched by this push, relative to ROOT with forward slashes,
    or None if that can't be determined — an unknown scope always means
    "run everything", never "assume nothing changed"."""
    range_spec = None
    if os.environ.get("AGENTICBOTPLATFORM_LOCAL_PIPELINE_HOOK") == "1":
        # git feeds a pre-push hook "<local ref> <local sha> <remote ref>
        # <remote sha>" lines on stdin — only read it under this env var
        # (set solely by scripts/git-hooks/pre-push) so a manual run of
        # this script never risks blocking on an unrelated inherited stdin.
        try:
            stdin_data = sys.stdin.read()
        except Exception:
            stdin_data = ""
        for line in stdin_data.splitlines():
            parts = line.split()
            if len(parts) != 4:
                continue
            _local_ref, local_sha, _remote_ref, remote_sha = parts
            if set(remote_sha) == {"0"}:
                continue  # new remote ref -- nothing to diff against, fall through
            range_spec = f"{remote_sha}..{local_sha}"
    if range_spec is None:
        ok, base = _run(["git", "merge-base", "HEAD", "origin/main"], cwd=ROOT)
        if not ok:
            return None
        range_spec = f"{base.strip()}..HEAD"
    global _DIFF_RANGE
    _DIFF_RANGE = range_spec
    ok, out = _run(["git", "diff", "--name-only", range_spec], cwd=ROOT)
    if not ok:
        return None
    return {line.strip().replace(os.sep, "/") for line in out.splitlines() if line.strip()}


_EXE_NAME = "agentic-bot-platform.exe" if IS_WINDOWS else "agentic-bot-platform"
_EXE_PATH = ROOT / "desktop-app" / "src-tauri" / "target" / "release" / _EXE_NAME


def find_running_instance() -> Optional[int]:
    """PID of a currently-running agentic-bot-platform(.exe), or None. Real, not
    theoretical: on Windows, Tauri's own build script re-copies
    tauri.conf.json's bundle.resources (the whole .venv) into
    target/release/ on every cargo check/clippy/build — see the existing
    comment on `terminate_child` above about the venv's python.exe
    spawning a *second* process that holds .venv files open — so as long
    as a previously-built instance is running, the copy step can never
    overwrite its own bundled venv's loaded extension modules and every
    Rust check fails identically and deterministically, not flakily.

    Only an instance running out of THIS checkout's build folders counts: one
    started from another checkout or install (say the owner's live ABP, while
    the pipeline runs in an integration worktree) holds a different venv, can't
    block this build, and is never stopped."""
    for pid, exe in _processes_named(_EXE_NAME):
        if _in_build_dirs(exe):
            return pid
    return None


def _build_dirs() -> list[str]:
    """This checkout's folders a build writes the bundled venv into (normalised, with a trailing separator)."""
    return [os.path.join(p, "") for p in release_guard._guarded_dirs(ROOT)]


def _in_build_dirs(path: Optional[str]) -> bool:
    if not path:
        return False
    p = os.path.normcase(os.path.abspath(path))
    return any(p.startswith(os.path.normcase(d)) for d in _build_dirs())


def _processes_named(name: str) -> list[tuple[int, Optional[str]]]:
    """(pid, executable path) of every process with this image name; the path is None when it can't be read."""
    found = []
    for proc in psutil.process_iter(["pid", "name", "exe"]):
        try:
            if (proc.info["name"] or "").lower() == name.lower():
                found.append((proc.info["pid"], proc.info["exe"]))
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return found


def _pid_alive(pid: int) -> bool:
    if IS_WINDOWS:
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}"], capture_output=True, text=True)
        return str(pid) in out.stdout
    return subprocess.run(["kill", "-0", str(pid)], capture_output=True).returncode == 0


def stop_instance(pid: int) -> None:
    """Graceful close first — on Windows this sends a WM_CLOSE the app's
    own on_window_event(CloseRequested) handler catches, running its real
    shutdown path (bot/main.py's stop_event, task cancellation, backend
    shutdown, an audit log entry) rather than skipping straight to a hard
    kill. Falls back to the same tree-kill (`/T /F`) lib.rs's own
    terminate_child() uses for its spawned Python child, applied here to
    the whole app, only if it's still alive after a few seconds."""
    if IS_WINDOWS:
        subprocess.run(["taskkill", "/PID", str(pid)], capture_output=True)
    else:
        subprocess.run(["kill", str(pid)], capture_output=True)
    for _ in range(10):
        if not _pid_alive(pid):
            return
        time.sleep(1)
    if IS_WINDOWS:
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
    else:
        subprocess.run(["kill", "-9", str(pid)], capture_output=True)
    time.sleep(1)


def find_mcp_server_pids() -> list[int]:
    """PIDs of any `python -m bot.mcp_server` process — a real,
    previously-undiagnosed second cause of the exact same "can't
    overwrite the bundled venv" build failure find_running_instance()
    already documents above. An MCP client (e.g. an editor/agent
    integration) can keep this running from the same
    target/release/.venv a cargo build needs to overwrite, holding its
    compiled extension modules (cryptography's _rust.pyd, etc.) mapped
    into memory — Tauri's build script then fails with a locked-file
    error that looks identical to, but has a different root cause than,
    agentic-bot-platform.exe still running.

    Only servers whose Python lives in THIS checkout's build folders count
    (see find_running_instance): another install's MCP servers are left alone."""
    pids = []
    for proc in psutil.process_iter(["pid", "exe", "cmdline"]):
        try:
            cmd = " ".join(proc.info["cmdline"] or [])
            if "bot.mcp_server" in cmd and _in_build_dirs(proc.info["exe"]):
                pids.append(proc.info["pid"])
        except (psutil.NoSuchProcess, psutil.AccessDenied):
            continue
    return pids


def stop_mcp_servers(pids: list[int]) -> None:
    """Tree-kills each one found by find_mcp_server_pids(). No graceful
    shutdown attempt and no restore-on-failure the way stop_instance()
    has for the user-facing app: an MCP client reconnects and respawns
    this on its own next tool call, so there's no real downtime to
    protect here."""
    for pid in pids:
        if IS_WINDOWS:
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True)
        else:
            subprocess.run(["kill", "-9", str(pid)], capture_output=True)


def relaunch_bare() -> None:
    """Brings the app that was running back after the pipeline stopped it
    for a check and then decided not to deploy. It goes through
    deploy_local.start_app, which on Windows launches it through
    explorer.exe so it gets the user's own interactive environment — the
    same way deploy() starts it, so "restore what was there" and "deploy the
    new build" can't differ in how the app comes up."""
    if not _EXE_PATH.exists():
        return
    try:
        deploy_local.start_app(_EXE_PATH, log=Step.doing)
    except deploy_local.DeployError as exc:
        Step.warn(f"could not start agentic-bot-platform again: {exc}")


def restore_prior_state(was_running: bool) -> None:
    """Called whenever the pipeline stops short of deploying a rebuilt
    instance (checks failed, or --no-deploy) — leaves the machine exactly
    as it found it rather than as a side effect of just having run
    checks."""
    if not was_running:
        return
    cmd = _service_restart_command()
    if cmd is not None:
        _run(cmd)
    else:
        relaunch_bare()


def _keep_pytest_output(out: str) -> None:
    """The whole pytest output next to the run's log: the summary below shows only its tail, and a crash's
    traceback (a worker's faulthandler dump) or the test it names would otherwise be lost."""
    try:
        log_dir = ROOT / "logs" / "local_pipeline"
        log_dir.mkdir(parents=True, exist_ok=True)
        path = log_dir / f"{datetime.datetime.now():%Y%m%d-%H%M%S}-pytest.txt"
        path.write_text(out, encoding="utf-8")
        Step.doing(f"full pytest output: {path.relative_to(ROOT)}")
    except OSError:
        pass


def _machine_snapshot() -> dict:
    """A cheap diagnostic snapshot for telemetry: load + which inference ports are up (common flake causes)."""
    snap: dict = {}
    try:
        snap["cpu_pct"] = psutil.cpu_percent(interval=1.0)
        vm = psutil.virtual_memory()
        snap["mem_pct"] = vm.percent
        snap["mem_avail_gb"] = round(vm.available / 2**30, 2)
    except Exception as exc:                                  # telemetry must never break the pipeline
        snap["error"] = str(exc)
    ports = []
    try:
        for c in psutil.net_connections(kind="tcp"):
            if c.status == "LISTEN" and c.laddr and c.laddr.port in (11434, 32301, 8888):
                ports.append(c.laddr.port)
    except Exception:
        pass
    snap["inference_ports_up"] = sorted(set(ports))
    return snap


def _settle(attempt: int) -> dict:
    """Let the box quiet down before a flake re-run: snapshot load, then wait out high CPU (bounded) plus a
    growing backoff. Returns the telemetry snapshot. This is the pipeline's self-healing wait — a timing
    test that lost under load gets a genuinely calmer machine on the next attempt instead of an instant retry."""
    snap = _machine_snapshot()
    waited = 0.0
    try:
        while psutil.cpu_percent(interval=1.0) > FLAKY_BUSY_CPU_PCT and waited < FLAKY_BUSY_MAX_WAIT_S:
            waited += 1.0
    except Exception:
        pass
    backoff = FLAKY_SETTLE_BASE_S * attempt                   # 6s, 12s, 18s ...
    time.sleep(backoff)
    snap["settle_waited_busy_s"] = round(waited, 1)
    snap["settle_backoff_s"] = backoff
    return snap


def _write_flaky_telemetry(record: dict) -> None:
    """Structured JSON next to the run log: the full attempt-by-attempt resolution of every re-run test, so a
    flake that keeps recurring is diagnosable later instead of just scrolling past as a warning."""
    try:
        log_dir = ROOT / "logs" / "local_pipeline"
        log_dir.mkdir(parents=True, exist_ok=True)
        path = log_dir / f"{datetime.datetime.now():%Y%m%d-%H%M%S}-flaky.json"
        path.write_text(json.dumps(record, indent=2, default=str), encoding="utf-8")
        Step.doing(f"flake telemetry: {path.relative_to(ROOT)}")
    except (OSError, TypeError):
        pass


def _dump_crash(tag: str, tb: str, snapshot: Optional[dict] = None) -> Optional[Path]:
    """Persist an unexpected failure (traceback + machine state) next to the run log, so a crash in the
    pipeline itself is diagnosable after the fact instead of scrolling off the console."""
    try:
        log_dir = ROOT / "logs" / "local_pipeline"
        log_dir.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^\w.-]+", "_", tag)[:60]
        path = log_dir / f"{datetime.datetime.now():%Y%m%d-%H%M%S}-crash-{safe}.txt"
        body = f"# pipeline crash: {tag}\n# {datetime.datetime.now().isoformat()}\n\n"
        if snapshot is not None:
            body += "## machine snapshot\n" + json.dumps(snapshot, indent=2, default=str) + "\n\n"
        body += "## traceback\n" + tb
        path.write_text(body, encoding="utf-8")
        Step.doing(f"crash report: {path.relative_to(ROOT)}")
        return path
    except OSError:
        return None


def _startup_diagnostics() -> dict:
    """A record of the exact environment this run executed in — printed and journalled up front so a run
    that behaves differently from another (a different interpreter, a dirty tree, a near-full disk, a busy
    box) can be told apart later without guessing."""
    diag: dict = {}
    try:
        diag["git_head"] = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True,
                                           text=True).stdout.strip()[:12]
        diag["git_dirty"] = bool(subprocess.run(["git", "status", "--porcelain"], cwd=ROOT,
                                                 capture_output=True, text=True).stdout.strip())
    except Exception:
        pass
    diag["python"] = sys.version.split()[0]
    diag["venv_python"] = _venv_python()
    diag["platform"] = platform.platform()
    try:
        du = shutil.disk_usage(str(ROOT))
        diag["disk_free_gb"] = round(du.free / 2**30, 1)
    except Exception:
        pass
    diag.update(_machine_snapshot())
    try:
        Step.doing("env: " + json.dumps({k: diag.get(k) for k in
                    ("git_head", "git_dirty", "python", "disk_free_gb", "cpu_pct", "mem_pct",
                     "inference_ports_up") if k in diag}))
        _RUN.note("startup diagnostics: " + json.dumps(diag, default=str), "info")
    except Exception:
        pass
    return diag


def _recover_flaky(py: str, failed_ids: list[str]) -> tuple[bool, list[str], dict]:
    """Self-healing re-run of a failing subset. Runs them SERIALLY (no xdist load), up to
    FLAKY_RERUN_ATTEMPTS times, settling the machine between attempts. Returns
    (all_resolved, still_failing, telemetry). A test that passes on any attempt is dropped from the
    still-failing set; whatever remains after the last attempt is a real failure."""
    remaining = list(failed_ids)
    telem: dict = {"candidates": list(failed_ids), "attempts": [], "resolved": [], "started": time.time()}
    for attempt in range(1, FLAKY_RERUN_ATTEMPTS + 1):
        snap = _settle(attempt)
        Step.doing(f"self-heal re-run {attempt}/{FLAKY_RERUN_ATTEMPTS} (serial) of {len(remaining)} "
                   f"test(s); machine cpu={snap.get('cpu_pct')}% ports_up={snap.get('inference_ports_up')}")
        ok, out = _run([py, "-m", "pytest", "-q", "-rfE", "-p", "no:xdist", *remaining],
                       cwd=ROOT, timeout=PYTEST_TIMEOUT)
        still = list(dict.fromkeys(re.sub(r"@[\w.-]+$", "", t)
                                   for t in re.findall(r"(?m)^(?:FAILED|ERROR) (\S+)", out)))
        passed_now = [t for t in remaining if t not in still]
        telem["attempts"].append({"n": attempt, "ran": list(remaining), "passed": passed_now,
                                  "still_failing": still, "snapshot": snap})
        telem["resolved"].extend(passed_now)
        remaining = still
        if not remaining:
            break
    telem["still_failing"] = remaining
    telem["ended"] = time.time()
    return (not remaining), remaining, telem


def check_python() -> bool:
    Step.head("Python — compile, tests, audit")
    py = _venv_python()

    ok, out = _run([py, "-m", "compileall", "-q", "bot", "scripts"])
    if not ok:
        Step.err("byte-compile failed:\n" + out)
        return False
    Step.ok("every .py file compiles")

    # The lint gate (rules in pyproject.toml): undefined names, fire-and-forget
    # tasks, blocking calls in async code, lost exception causes. The codebase
    # is clean against it, so any hit is a regression.
    ok, out = _run([py, "-m", "ruff", "check", "--output-format", "concise", "."], cwd=ROOT)
    if not ok:
        if "No module named ruff" in out:
            Step.warn("ruff isn't installed in the venv — pip install -r requirements-dev.txt")
        else:
            Step.err("ruff found problems:\n" + out[-4000:])
            return False
    else:
        Step.ok("ruff: clean")

    job = _start_difflint()          # advisory: the local coder on the GPU while pytest keeps the CPU busy
    try:
        return _check_tests_and_audit(py)
    finally:
        _finish_difflint(job)


DIFFLINT_JOIN_SLACK_S = 30.0       # past its own budget, how long the pipeline still waits for the diff-lint thread


class _DiffLintJob:
    """The ML diff-lint (bot/conductor/difflint.py) in a daemon thread next to pytest. It prints nothing while it runs (the
    summary comes after pytest) and can never fail the pipeline: its result is advisory, a crash is one warning line.

    The pipeline has stopped live ABP by now, and the ModelMistress hub live ABP's supervisor keeps up went with it, so the
    stage starts its own hub for the model call (start_hub; ABP_PIPELINE_DIFFLINT_HUB=0 turns that off) and stops it after."""

    def __init__(self, base: str, head: str, budget: float, start_hub: bool = True):
        import threading

        self.base, self.head, self.budget, self.start_hub = base, head, budget, start_hub
        self.report = None
        self.error = ""
        self.thread = threading.Thread(target=self._go, name="difflint", daemon=True)

    def _go(self) -> None:
        try:
            from bot.conductor import difflint

            self.report = difflint.run(ROOT, self.base, self.head, budget=self.budget, start_hub=self.start_hub)
        except Exception as exc:  # noqa: BLE001 - advisory
            self.error = f"{type(exc).__name__}: {exc}"[:300]


def _start_difflint() -> Optional[_DiffLintJob]:
    """Start the ML diff-lint over this push's range, or None (off: ABP_PIPELINE_DIFFLINT=0; or no range). Never raises."""
    try:
        if os.environ.get("ABP_PIPELINE_DIFFLINT", "1").strip().lower() in ("0", "false", "no", "off"):
            Step.skip("ML diff-lint: off (ABP_PIPELINE_DIFFLINT=0)")
            return None
        base, head = (_DIFF_RANGE.split("..", 1) if _DIFF_RANGE and ".." in _DIFF_RANGE else ("", "HEAD"))
        if not base:
            mb = subprocess.run(["git", "merge-base", "HEAD", "origin/main"], cwd=ROOT, capture_output=True, text=True, timeout=30)
            base = mb.stdout.strip() if mb.returncode == 0 else ""
        if not base:
            Step.skip("ML diff-lint: no base to diff against")
            return None
        from bot.conductor import difflint

        own_hub = os.environ.get("ABP_PIPELINE_DIFFLINT_HUB", "1").strip().lower() not in ("0", "false", "no", "off")
        job = _DiffLintJob(base, head or "HEAD", difflint.budget_s(), start_hub=own_hub)
        job.thread.start()
        Step.doing(f"ML diff-lint started next to pytest (advisory, budget {job.budget:.0f}s)")
        return job
    except Exception as exc:  # noqa: BLE001 - advisory: never in the pipeline's way
        Step.warn(f"ML diff-lint could not start ({type(exc).__name__}: {exc})")
        return None


def _finish_difflint(job: Optional[_DiffLintJob]) -> None:
    """Wait out what is left of the diff-lint's budget (pytest is normally the longer one) and print its one-line summary."""
    if job is None:
        return
    try:
        job.thread.join(timeout=job.budget + DIFFLINT_JOIN_SLACK_S)
        if job.thread.is_alive():
            Step.warn(f"ML diff-lint overran its {job.budget:.0f}s budget - left behind (advisory, the pipeline goes on)")
            from bot.conductor import difflint

            difflint.stop_own_hub()          # a hub it started must not outlive the stage into the redeploy
            return
        rep = job.report
        if rep is None:
            Step.warn(f"ML diff-lint crashed ({job.error or 'no report'}) - advisory, the pipeline goes on")
            return
        line = rep.summary()
        if rep.json_path:
            try:
                line = line.replace(rep.json_path, str(Path(rep.json_path).relative_to(ROOT)))
            except ValueError:
                pass
        (Step.skip if rep.status == "skipped" else Step.warn if rep.status == "error" else Step.ok)(line)
        _RUN.note(line, "info")
    except Exception as exc:  # noqa: BLE001
        Step.warn(f"ML diff-lint: {type(exc).__name__}: {exc}")


# The tests this run selects (bot/conductor/testselect.py) and whether a full run is owed anyway (set by _run_pipeline_body).
_CHANGED: Optional[set[str]] = None
_FULL_SUITE_REQUIRED = ""          # non-empty (the reason) when this run deploys: the whole suite always runs before a deploy
TEST_SELECT = os.environ.get("ABP_PIPELINE_TEST_SELECT", "1") != "0"
QUICK_GATE = os.environ.get("ABP_PIPELINE_QUICK_GATE", "1") != "0"
TESTSELECT_STATE = ROOT / "logs" / "local_pipeline" / "testselect_state.json"
# LF8 (bot/conductor/buildcache.py): a selected, non-deploy run skips test files whose exact inputs already passed. A deploy
# never looks anything up (the whole suite runs); every clean run records its passes for the next selected or Factory run.
TEST_CACHE = os.environ.get("ABP_PIPELINE_TEST_CACHE", "1") != "0"
_LAST_FLAKY: list[str] = []        # the tests _pytest_stage accepted as flaky on its last call (never recorded as passes)


def _test_cache(py: str):
    """(TestCache, keys()) or (None, None) when the cache is off or cannot be set up (then every file runs). keys() builds the
    content keys (the import graph, the environment hash: a few seconds) on first use, so a run that never needs them never
    waits for them."""
    if not TEST_CACHE:
        return None, None
    try:
        from bot.conductor import buildcache

        tc = buildcache.TestCache.from_settings()
    except Exception as exc:  # noqa: BLE001 - a cache problem never stops or shrinks a run
        Step.warn(f"test cache unavailable ({type(exc).__name__}: {exc})")
        return None, None
    if not tc.enabled:
        return None, None
    made: list = []

    def keys():
        if not made:
            made.append(buildcache.TestKeys(ROOT, py))
        return made[0]
    return tc, keys


def _record_passes(tc, keys, files: list[str], seconds: float) -> None:
    if tc is None or not files:
        return
    try:
        k = keys()
        kmap = {f: k.key(f) for f in files}
        n = tc.record_passes(kmap, files, seconds, exclude=_LAST_FLAKY)
        Step.doing(f"test cache: recorded {n} passing test file(s)")
    except Exception as exc:  # noqa: BLE001
        Step.warn(f"test cache: could not record passes ({type(exc).__name__})")


def _test_plan():
    """(selection, run_quick_gate, run_full): what pytest runs this time, reported with the reasons."""
    from bot.conductor import testselect

    every_runs, every_hours = testselect.schedule_settings()
    state = testselect.ScheduleState.load(TESTSELECT_STATE)
    if not TEST_SELECT:
        sel = testselect.Selection(True, ["test selection is off (ABP_PIPELINE_TEST_SELECT=0)"])
    else:
        try:
            sel = testselect.select(ROOT, _CHANGED, schedule=state, every_runs=every_runs, every_hours=every_hours)
        except Exception as exc:  # noqa: BLE001 - a selector bug must never shrink the gate: run everything
            sel = testselect.Selection(True, [f"the selector failed ({type(exc).__name__}: {exc})"])
    full = sel.full or bool(_FULL_SUITE_REQUIRED)
    quick = QUICK_GATE and not sel.full and bool(sel.tests) and bool(_FULL_SUITE_REQUIRED)
    for line in sel.report_lines():
        Step.doing("test selection: " + line)
    if _FULL_SUITE_REQUIRED and not sel.full:
        Step.doing(f"full suite anyway: {_FULL_SUITE_REQUIRED}" + (" (the selected tests run first as a quick gate)" if quick else ""))
    reason = "; ".join(sel.reasons) or _FULL_SUITE_REQUIRED or sel.summary()
    _RUN.decision(actor="rules", decision="run the full test suite" if full else f"run {len(sel.tests)} selected test file(s)",
                  reason=reason, rule="test_selection",
                  inputs={"changed": len(sel.changed), "selected": len(sel.tests), "total": sel.total_tests, "quick_gate": quick,
                          "seconds": round(sel.seconds, 2)})
    try:
        log_dir = ROOT / "logs" / "local_pipeline"
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / f"{datetime.datetime.now():%Y%m%d-%H%M%S}-testselect.json").write_text(
            json.dumps({**sel.to_dict(), "full_required": _FULL_SUITE_REQUIRED, "quick_gate": quick, "ran_full": full}, indent=2),
            encoding="utf-8")
    except OSError:
        pass
    return sel, quick, full, state


# How long the tests wait for another suite on this machine (the conductor's integrator, another checkout's pipeline) to
# finish; 0 takes no lock.
SUITE_LOCK_WAIT_S = float(os.environ.get("ABP_PIPELINE_SUITE_LOCK_WAIT_S", "1800"))


def _check_tests_and_audit(py: str) -> bool:
    return _check_tests(py) and _check_audit(py)


def _check_tests(py: str) -> bool:
    """The test stages, under the machine-wide suite lock the integrator takes too: two suites at once starve each other, and
    a timing test then fails for no fault of the change. The lock is held from the first stage to the last."""
    from bot.conductor import shards

    plan = _test_plan()
    if SUITE_LOCK_WAIT_S <= 0 or not (plan[2] or plan[0].tests):
        return _run_test_stages(py, plan)
    try:
        lock = shards.machine_lock(SUITE_LOCK_WAIT_S, label="local pipeline suite", waiting=lambda who: Step.doing(
            f"waiting up to {SUITE_LOCK_WAIT_S / 60:.0f} min for another test run on this machine: {who}"))
        lock.__enter__()
    except shards.MachineBusy as exc:
        Step.err(f"the machine is busy: {exc}")
        return False
    except (OSError, RuntimeError) as exc:                   # no lock is no reason to skip the tests
        Step.warn(f"no machine-wide suite lock ({type(exc).__name__}: {exc}); running without it")
        return _run_test_stages(py, plan)
    try:
        return _run_test_stages(py, plan)
    finally:
        lock.__exit__(None, None, None)


def _run_test_stages(py: str, plan) -> bool:
    sel, quick, full, state = plan
    has_dev, _ = _run([py, "-c", "import xdist, pytest_cov"])
    if not has_dev:
        Step.warn("pytest-xdist/pytest-cov not installed — serial run without the coverage floor "
                  "(pip install -r requirements-dev.txt)")
    if quick and not _pytest_stage(py, sel.tests, has_dev, coverage=False, label="quick gate (selected tests)"):
        return False
    tc, keys = _test_cache(py)
    if full:
        t0 = time.time()
        ok = _pytest_stage(py, [], has_dev, coverage=True, label="full suite")
        state.record(TESTSELECT_STATE, full=True, passed=ok)
        if not ok:
            return False
        if tc is not None:
            from bot.conductor import shards

            _record_passes(tc, keys, [f for f, _ in shards.find_test_files(ROOT)], time.time() - t0)
    elif sel.tests:
        todo = list(sel.tests)
        if tc is not None and not _FULL_SUITE_REQUIRED:          # lookups never happen on a run that deploys
            try:
                cached, todo, _ = tc.partition(keys(), sel.tests)
            except Exception as exc:  # noqa: BLE001 - no keys: every selected file runs
                Step.warn(f"test cache: no keys ({type(exc).__name__})")
                cached, todo = [], list(sel.tests)
            if cached:
                Step.doing(f"test cache: {len(cached)} of {len(sel.tests)} selected file(s) already passed with the same inputs")
                _RUN.decision(actor="rules", decision=f"skip {len(cached)} cached test file(s)", rule="test_cache",
                              reason="their content keys (the file, its imports, the environment) already passed",
                              inputs={"cached": len(cached), "run": len(todo)})
        ok = True
        if todo:
            t0 = time.time()
            ok = _pytest_stage(py, todo, has_dev, coverage=False, label=f"{len(todo)} selected test file(s)")
            if ok:
                _record_passes(tc, keys, todo, time.time() - t0)
        else:
            Step.ok("pytest: every selected test file already passed with the same inputs (test cache)")
        state.record(TESTSELECT_STATE, full=False, passed=ok)
        if not ok:
            return False
    else:
        Step.skip("pytest: no test is affected by this change (and no deploy follows)")
        state.record(TESTSELECT_STATE, full=False, passed=True)
    return True


class AuditException(NamedTuple):
    """One known vulnerability the audit may pass over, for one pinned version and until one date. Owner-approved only."""

    advisory: str
    pin: str          # the exact lock line it covers; any other version is audited in full
    expires: date     # the first day it no longer applies
    reason: str
    plan: str


# See "Audit exceptions" in docs/cicd/README.md. Delete an entry as soon as its fixed version is in the lock.
AUDIT_EXCEPTIONS: tuple[AuditException, ...] = (
    AuditException(
        advisory="GHSA-rr9w-vmjp-9cg9", pin="pillow==13.0.0", expires=date(2027, 1, 16),
        reason="CVE-2026-137940: an ImageMath division by -1 can crash the process; ABP never uses ImageMath",
        plan="update to Pillow 13.1.0, planned for 2027-01-02",
    ),
)


def _audit_exceptions(requirements: str, today: date) -> list[AuditException]:
    """The exceptions that still apply: not expired, and the lock still pins the exact version they were approved for."""
    pins = {line.split()[0].lower() for line in requirements.splitlines() if line.strip()}
    return [e for e in AUDIT_EXCEPTIONS if today < e.expires and e.pin in pins]


def _check_audit(py: str) -> bool:
    lock = ROOT / "requirements.lock"
    target = lock if lock.is_file() else ROOT / "requirements.txt"
    cmd = [py, "-m", "pip_audit", "-r", str(target), "--strict", "--disable-pip", "--no-deps"]
    skipped = _audit_exceptions(target.read_text(encoding="utf-8"), date.today())
    for e in skipped:
        cmd += ["--ignore-vuln", e.advisory]
        Step.warn(f"audit exception until {e.expires}: {e.pin} {e.advisory} ({e.reason}). Plan: {e.plan}")
    ok, out = _run(cmd)
    if not ok:
        Step.err("pip-audit found a vulnerability:\n" + out)
        return False
    Step.ok("no known vulnerabilities" + (f" besides {len(skipped)} approved exception(s)" if skipped else ""))
    return True


HW_WAIT_S = float(os.environ.get("ABP_PIPELINE_HW_WAIT_S", "1800"))


def _hw_gate(kind: str, want: int, label: str) -> Optional[int]:
    """Ask the hardware guard (bot/hwguard) before a heavy step: wait (up to HW_WAIT_S) for the machine-wide heavy-work slot
    and for the governor to leave pause, then cap the workers by the current headroom. None = refused (the step fails, the
    old bundle keeps running). The slot is held until the pipeline exits, so the build after the tests does not stack with
    a render or a model load either. A guard that cannot be imported leaves `want` unchanged."""
    try:
        from bot.hwguard import governor, slot
    except Exception as exc:  # noqa: BLE001
        Step.warn(f"hardware guard unavailable ({exc}); running {want} worker(s) unguarded")
        return want
    res = slot.acquire(kind, f"local pipeline: {label}", wait_s=HW_WAIT_S)
    if not res["granted"]:
        Step.err(f"hardware guard refused {kind} after {HW_WAIT_S:.0f}s: {res['reason']}")
        return None
    if res.get("holder"):
        import atexit
        atexit.register(slot.release)
    got = governor.cap(kind, want)               # returns at once when the guard is off; no reading is taken then
    if got < want:
        v = governor.verdict()
        Step.warn(f"hardware guard ({v['level']}): {kind} workers {want} -> {got}: " + "; ".join(v["reasons"]))
    _RUN.note(f"hardware guard: {kind} workers {got} of {want}", "info")
    return max(1, got)


def _scaled_pytest_timeout(want: int, got: int) -> float:
    """The suite's cap when the hardware guard cut `want` workers to `got`: the same tests take about want/got times as long,
    so the cap grows by that ratio (a serial run, got=1, is want times). Capped at 3x the base so a runaway run still ends."""
    factor = min(3.0, max(1.0, want / max(1, got)))
    return PYTEST_TIMEOUT * factor


def _pytest_stage(py: str, targets: list[str], has_dev: bool, *, coverage: bool, label: str) -> bool:
    """One pytest run (the whole suite when `targets` is empty) with the self-healing flaky re-run.

    pytest-xdist workers are capped (testselect.worker_count: half the CPUs, at most 4, ABP_PYTEST_MAX_WORKERS overrides) - the
    owner's CPU has had machine-check crashes under long all-core load, so `-n auto` is not used. The coverage floor applies only
    to the whole suite (a subset can never meet it)."""
    from bot.conductor import testselect

    extra: list[str] = []
    workers = testselect.worker_count(len(targets) if targets else None) if has_dev else 0
    wanted = workers
    if workers:
        workers = _hw_gate("pytest", workers, label)
        if workers is None:
            return False
    if workers:
        # --max-worker-restart=0: a worker that dies (a native crash) ends the run at once, naming the test it was
        # running, instead of the session waiting out PYTEST_TIMEOUT for a replacement that never finishes.
        extra = ["-n", str(workers), "--dist", "loadgroup", "--max-worker-restart=0"]
    elif has_dev:
        extra = ["-p", "no:xdist"]
    if coverage and has_dev:
        extra += ["--cov=bot", "--cov=abp_cicd", "--cov-report=term:skip-covered"]
    _LAST_FLAKY.clear()
    Step.doing(f"pytest ({label}): " + (f"{workers} worker(s)" if workers else "serial"))
    timeout = PYTEST_TIMEOUT
    if workers and workers < wanted:
        timeout = _scaled_pytest_timeout(wanted, workers)
        Step.doing(f"hardware guard cut pytest to {workers} worker(s): time limit {timeout / 60:.0f} min "
                   f"(was {PYTEST_TIMEOUT / 60:.0f} min)")
    ok, out = _run([py, "-m", "pytest", "-q", "-rfE", *extra, *targets], cwd=ROOT, timeout=timeout)
    _keep_pytest_output(out)
    if not ok:
        # A test that fails once and passes alone is a flake (a busy port, a
        # timing race), not a regression: re-run ONLY the failures once. A
        # real failure fails again and still blocks; a flake is reported, not
        # silently forgiven.
        # xdist's loadgroup mode reports ids as "path::test@group"; the group is not part of the test's id.
        # Setup/teardown ERRORs (seen only under parallel load) are re-run like failures;
        # a collection error (no "::") is never a flake.
        found = re.findall(r"(?m)^(?:FAILED|ERROR) (\S+)", out)
        failed_ids = list(dict.fromkeys(re.sub(r"@[\w.-]+$", "", t) for t in found))
        if failed_ids:
            Step.warn("failed/errored: " + ", ".join(failed_ids[:40]))
        if failed_ids and all("::" in t for t in failed_ids) and len(failed_ids) <= FLAKY_RERUN_LIMIT:
            Step.warn(f"{len(failed_ids)} test(s) failed/errored under parallel load — self-healing: "
                      f"serial re-run up to {FLAKY_RERUN_ATTEMPTS}x with the machine settled between attempts")
            resolved_all, still_failing, telem = _recover_flaky(py, failed_ids)
            _write_flaky_telemetry(telem)
            flaky = [t for t in failed_ids if t not in still_failing]
            _LAST_FLAKY.extend(failed_ids)
            if flaky:
                _RUN.note("flaky tests (failed under load, passed on a settled serial re-run): "
                          + ", ".join(flaky), "warn")
                _RUN.decision(actor="rules",
                              decision="accept flaky tests after self-healing serial re-runs",
                              reason=f"{len(flaky)} test(s) passed once the machine settled",
                              rule="flaky_rerun",
                              inputs={"flaky": len(flaky), "attempts": len(telem.get("attempts", []))})
            if not resolved_all:
                Step.err(f"pytest: {len(still_failing)} test(s) failed EVERY one of {FLAKY_RERUN_ATTEMPTS} "
                         "settled serial re-runs — real failure, not a flake: " + ", ".join(still_failing))
                _RUN.note("real test failures (survived all self-heal re-runs): "
                          + ", ".join(still_failing), "error")
                return False
            Step.warn(f"all {len(flaky)} recovered on a settled serial re-run — FLAKY, please look at: "
                      + ", ".join(flaky))
        else:
            Step.err("pytest failed" + (": " + ", ".join(failed_ids[:40]) if failed_ids else "") + "\n" + out[-4000:])
            return False
    Step.ok(f"{label}: " + (out.strip().splitlines()[-1] if out.strip() else "tests passed"))
    return True


def check_rust() -> Optional[bool]:
    Step.head("Rust — format, clippy, build check")
    if not shutil.which("cargo"):
        Step.skip("cargo not on PATH — skipping (install Rust to enable this check)")
        return None
    src_tauri = ROOT / "desktop-app" / "src-tauri"

    # tauri_build fails if any bundled resource is missing, and the staged copy
    # only refreshes on a full build. After a resource is added (or a stage
    # folder is deleted) rebuild it instead of failing with a confusing error.
    missing = release_guard.missing_bundle_resources(ROOT)
    if missing:
        Step.doing(f"staged bundle is out of date (missing {', '.join(missing)}) — re-running stage_bundle.py")
        ok, out = _run([_venv_python(), str(ROOT / "scripts" / "stage_bundle.py")], cwd=ROOT)
        if not ok:
            Step.err("couldn't rebuild the staged bundle:\n" + out[-2000:])
            return False
        _RUN.decision(actor="rules", decision="rebuild the staged bundle", rule="stale_stage",
                      reason=f"missing resources: {', '.join(missing)}"[:300])

    ok, out = _run(["cargo", "fmt", "--check"], cwd=src_tauri)
    if not ok:
        Step.err("cargo fmt --check failed — run `cargo fmt` in desktop-app/src-tauri:\n" + out)
        return False
    Step.ok("formatting clean")

    ok, out = _run(["cargo", "clippy", "--all-targets", "--", "-D", "warnings"], cwd=src_tauri)
    if not ok:
        Step.err("clippy found warnings:\n" + out[-4000:])
        return False
    Step.ok("clippy clean")

    # tauri_build validates every tauri.conf.json bundle.resources path
    # exists even for a plain check — this repo's own .venv already
    # satisfies that here (unlike a fresh CI checkout), so no placeholder
    # directory is needed the way the old GitHub Actions job needed one.
    ok, out = _run(["cargo", "check", "--release"], cwd=src_tauri, retries=1)
    if not ok:
        Step.err("cargo check --release failed:\n" + out[-4000:])
        return False
    Step.ok("release build check passed")
    return True


def check_native() -> Optional[bool]:
    """Every native/<crate>'s own gate, `build.py --check` (fmt, clippy with warnings as errors, the crate's
    tests). The bundle builds the same crates from this tree (scripts/stage_bundle.py's stage_native), so a
    crate that fails here would fail the deploy anyway - this says which one, and why, before anything stops."""
    Step.head("Native crates — format, clippy, tests")
    crates = sorted(p.parent for p in (ROOT / "native").glob("*/build.py"))
    if not crates:
        Step.skip("no native/ crates")
        return None
    if not shutil.which("cargo"):
        Step.skip("cargo not on PATH — skipping (ABP runs its Python fallbacks without the native crates)")
        return None
    for crate in crates:
        ok, out = _run([_venv_python(), str(crate / "build.py"), "--check"], cwd=crate)
        if not ok:
            Step.err(f"native/{crate.name}: build.py --check failed:\n" + out[-4000:])
            return False
        Step.ok(f"native/{crate.name}: fmt, clippy and tests clean")
    return True


def check_android() -> Optional[bool]:
    Step.head("Android — unit tests")
    android_dir = ROOT / "android-app"
    gradlew = android_dir / ("gradlew.bat" if IS_WINDOWS else "gradlew")
    if not gradlew.exists():
        Step.skip("android-app/gradlew not found — skipping")
        return None
    if not (shutil.which("java") or os.environ.get("JAVA_HOME")):
        Step.skip("no JDK on PATH/JAVA_HOME — skipping (install a JDK to enable this check)")
        return None
    ok, out = _run([str(gradlew), "testDebugUnitTest", "--console=plain"], cwd=android_dir)
    if not ok:
        Step.err("./gradlew testDebugUnitTest failed:\n" + out[-4000:])
        return False
    Step.ok("unit tests passed")
    return True


def check_leak_guard() -> bool:
    """The public-repo leak guard over every tracked file: no machine paths, and nothing the
    private denylist lists. Always runs and never skips — this repo is public, so a leak here
    is a leak to everyone, unlike the toolchain-dependent checks around it."""
    Step.head("Public-repo leak guard")
    import leak_guard

    raw = os.environ.get("ABP_PRIVATE_DIR", "").strip()
    private = Path(os.path.expandvars(raw)).expanduser() if raw else None
    cfg = leak_guard.settings(private)
    findings = leak_guard.scan(ROOT, private_dir=private, allow=cfg["allow"])
    failing, warning = leak_guard.report(findings, cfg["modes"])
    for f in failing:
        Step.err(str(f))
    for f in warning:
        Step.warn(str(f))
    if failing:
        Step.err(f"{len(failing)} finding(s) that must not be in a public repo "
                 f"({len(warning)} warning(s)) - fix these or allow them in the private leak_guard.yaml")
        return False
    if warning:
        Step.warn(f"leak guard: {len(warning)} warning(s), nothing failing")
    else:
        Step.ok("no machine paths and no private terms in the tracked files")
    return True


def check_extension_tests() -> Optional[bool]:
    """The test directories local extensions declared (ABP_PRIVATE_DIR/extensions/<name>/
    tests). None when no extension declared any — the ordinary public install has none."""
    Step.head("Extension tests")
    try:
        from bot import extensions
        dirs = extensions.test_dirs()
    except Exception as exc:  # noqa: BLE001 — a broken private folder must not fail the pipeline here
        Step.warn(f"couldn't read the extensions: {exc}")
        return None
    if not dirs:
        Step.skip("no extension declared a test directory")
        return None
    for d in dirs:
        Step.doing(str(d))
        ok, out = _run([_venv_python(), "-m", "pytest", "-q", str(d)], cwd=ROOT)
        if not ok:
            Step.err(f"the extension tests in {d} failed:\n" + out[-4000:])
            return False
    Step.ok(f"tests from {len(dirs)} extension test director(ies) passed")
    return True


def check_vscode() -> Optional[bool]:
    Step.head("VS Code extension - typecheck, unit tests, tests in a real VS Code")
    ext = ROOT / "integrations" / "vscode"
    npm = shutil.which("npm")
    if not npm or not (ext / "package.json").is_file():
        Step.skip("npm not on PATH - skipping (install Node.js 20+ to enable this check)")
        return None
    if not (ext / "node_modules").is_dir():
        Step.doing("installing the extension's development dependencies (npm ci)")
        ok, out = _run([npm, "ci", "--no-audit", "--no-fund"], cwd=ext, retries=1)
        if not ok:
            Step.err("npm ci failed:\n" + out[-3000:])
            return False
    for label, script in (("typecheck", "typecheck"), ("unit tests (against the real abp_acp)", "test")):
        ok, out = _run([npm, "run", script], cwd=ext)
        if not ok:
            Step.err(f"{label} failed:\n" + out[-4000:])
            return False
        Step.ok(f"{label} passed")
    # runTest.ts uses an installed VS Code, and downloads one only if none is found.
    ok, out = _run([npm, "run", "test:vscode"], cwd=ext, retries=1)
    if not ok:
        Step.err("the tests inside VS Code failed:\n" + out[-4000:])
        return False
    Step.ok("tests inside a real VS Code passed")
    return True


def check_docker() -> Optional[bool]:
    Step.head("Docker — image builds")
    if not shutil.which("docker"):
        Step.skip("docker not on PATH — skipping (Docker is optional, see README)")
        return None
    # A `docker info`/`docker build` orphaned by a previous pipeline run
    # being force-killed (rather than exiting on its own) survives
    # indefinitely and blocks THIS run's own docker.exe from ever getting a
    # clean answer from the backend — reap anything old enough to be a
    # leftover, never something this run itself might have just started.
    reaped = release_guard.reap_stale_processes(("docker", "docker.exe"))
    if reaped:
        Step.doing("reaped stale docker process(es) left over from an earlier interrupted run: " + ", ".join(reaped))
    info_ok, _ = _run(["docker", "info"], timeout=DOCKER_INFO_TIMEOUT)
    if not info_ok:
        Step.skip("Docker daemon not running or not responding — skipping (Docker is optional, see README)")
        return None
    ok, out = _run(["docker", "build", "-t", "agenticbotplatform:local-ci", str(ROOT)])
    if not ok:
        Step.err("docker build failed:\n" + out[-4000:])
        return False
    Step.ok("image builds")
    return True


def _service_restart_command() -> Optional[list[str]]:
    """The command to restart whichever OS service scripts/install_*
    registered on this machine, or None if none is registered — deploying
    means restarting whatever's actually configured to run this app, not
    assuming one specific mechanism exists."""
    if IS_WINDOWS:
        check = subprocess.run(
            ["powershell.exe", "-NoProfile", "-Command",
             "if (Get-ScheduledTask -TaskName AgenticBotPlatform -ErrorAction SilentlyContinue) { exit 0 } else { exit 1 }"],
            capture_output=True,
        )
        if check.returncode != 0:
            return None
        return ["powershell.exe", "-NoProfile", "-Command",
                "Stop-ScheduledTask -TaskName AgenticBotPlatform -ErrorAction SilentlyContinue; "
                "Start-ScheduledTask -TaskName AgenticBotPlatform"]
    if IS_MACOS:
        plist = Path.home() / "Library" / "LaunchAgents" / "com.agenticbotplatform.app.plist"
        if not plist.exists():
            return None
        return ["launchctl", "kickstart", "-k", f"gui/{os.getuid()}/com.agenticbotplatform.app"]
    if IS_LINUX:
        unit = Path.home() / ".config" / "systemd" / "user" / "agentic-bot-platform.service"
        if not unit.exists():
            return None
        return ["systemctl", "--user", "restart", "agentic-bot-platform.service"]
    return None


def _restart_registered_service() -> None:
    """Restarts whichever OS service scripts/install_* registered on this
    machine. An install registered as a service must be restarted through
    its service manager, not by starting a second copy of the app next to
    the one the service supervises."""
    cmd = _service_restart_command()
    if cmd is None:
        raise deploy_local.DeployError("no registered OS service")
    ok, out = _run(cmd)
    if not ok:
        raise deploy_local.DeployError(f"service restart failed:\n{out[-2000:]}")


def deploy(was_running: bool) -> bool:
    """Builds, installs and restarts the local app through
    scripts/deploy_local.py — the same code `python scripts/deploy_local.py`
    runs by hand, so a push and a person cannot deploy differently.

    This used to rebuild with `cargo tauri build` and then relaunch the exe
    from where it always sat, which silently deployed nothing whenever
    CARGO_TARGET_DIR pointed the build somewhere else: Tauri copies the
    bundled resources into the build directory, not into the folder the app
    runs from, and a release build runs the Python sitting next to its own
    exe. Every restart therefore reloaded whatever was last mirrored there.
    deploy_local installs the build into the folder the app is launched
    from, restarts it, and then proves the app that came back is serving
    this commit's API."""
    Step.head("Deploy — build, install and restart the local install")
    cmd = _service_restart_command()
    if not was_running and cmd is None:
        Step.skip("no registered OS service, and nothing was running before this "
                  "pipeline started — run scripts/install_service.sh (Linux), "
                  "install_service_macos.sh (macOS), or install_task.ps1 (Windows) "
                  "once to enable automatic restart on future pushes")
    # Same stance as every other tool-specific step here: no Rust toolchain,
    # no rebuild — but still say plainly that what gets installed is the build
    # that was already there, rather than calling it a fresh one.
    can_build = shutil.which("cargo") is not None
    if not can_build:
        Step.warn("cargo not available — installing the build that is already there, unchanged")
    try:
        result = deploy_local.deploy(ROOT, do_build=can_build, start=was_running or cmd is not None,
                                     restart=_restart_registered_service if cmd is not None else None,
                                     log=Step.doing)
    except deploy_local.DeployError as exc:
        Step.err(str(exc))
        return False
    for message in result.failures:
        Step.err(message)
    return result.ok


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--no-deploy", action="store_true", help="run checks only, skip the rebuild/restart step")
    args = parser.parse_args()

    # The release script runs this whole pipeline once on the release commit
    # (before tagging) and tells the pre-push hook so. Re-running it — worse,
    # rebuilding the app over the installer about to be signed and uploaded —
    # would only add time and risk.
    passed = release_guard.pipeline_already_passed(ROOT)
    if passed:
        print("AgenticBotPlatform local CI/CD pipeline\n"
              f"  [ok]   already verified at {passed[:10]} (release gate, or an earlier green deployed run of "
              "this exact commit) — nothing to re-run")
        with recorder.start_run("pipeline", title="pre-push (already verified)") as run:
            run.decision(actor="release_gate", decision="skip the pipeline", rule="pipeline_already_passed",
                         reason=f"commit {passed[:10]} was already verified")
        return 0

    # One pipeline/release at a time. A push made from inside a release is a
    # descendant of the release process and may re-enter.
    try:
        with release_guard.PipelineLock(ROOT / ".pipeline.lock", "pipeline"):
            return _run_pipeline(args)
    except release_guard.Busy as exc:
        print(f"  [ERR]  {exc} — wait for it to finish (or delete .pipeline.lock if it is stale)", file=sys.stderr)
        return 1


def _timed(name: str, fn):
    """Runs one check as a recorded step: True -> ok, False -> failed, None -> skipped.

    Catches an UNEXPECTED exception out of a check (a bug in the check itself, not a test it ran) so it
    is reported as a clean failure with its traceback and a machine snapshot — captured to the journal
    and a crash file — instead of aborting the pipeline with a bare stack dump nobody keeps."""
    with _RUN.step(name) as st:
        try:
            result = fn()
        except Exception as exc:
            tb = traceback.format_exc()
            snap = _machine_snapshot()
            Step.err(f"the '{name}' check itself crashed ({type(exc).__name__}: {exc}) — treating as failed\n"
                     + tb[-3000:])
            _dump_crash(f"check-{name}", tb, snap)
            try:
                st.set(status="failed")
                _RUN.note(f"check '{name}' raised {type(exc).__name__}: {exc}", "error")
            except Exception:
                pass
            return False
        if result is None:
            st.set(status="skipped", skipped_reason="tool not installed or not applicable")
        elif result is False:
            st.set(status="failed")
            try:                                             # a failed check: keep the machine state that produced it
                _RUN.note(f"step '{name}' failed; machine snapshot: {json.dumps(_machine_snapshot())}", "warn")
            except Exception:
                pass
        return result


def _run_pipeline(args: argparse.Namespace) -> int:
    """Runs the pipeline inside a recorded run (see docs/cicd/README.md)."""
    global _RUN
    trigger = "pre-push" if os.environ.get("AGENTICBOTPLATFORM_LOCAL_PIPELINE_HOOK") == "1" else "manual"
    release_guard.clear_pipeline_passed(ROOT)
    head = release_guard.head_sha(ROOT)
    with recorder.start_run("pipeline", title=trigger) as run:
        _RUN = run
        try:
            code = _run_pipeline_body(args)
            if code == 0 and not args.no_deploy:
                try:
                    _stamp_green_run(head)
                except Exception as exc:                 # best effort: never turns a green run red
                    print(f"  [!]    couldn't record the verified commit ({exc}) — a retried push re-runs the pipeline")
        except Exception as exc:                             # an unexpected crash in the pipeline itself
            tb = traceback.format_exc()
            snap = _machine_snapshot()
            path = _dump_crash("pipeline", tb, snap)
            print("  [ERR]  pipeline crashed (not a check failure): "
                  f"{type(exc).__name__}: {exc}" + (f" — see {path}" if path else ""), file=sys.stderr)
            print(tb[-3000:], file=sys.stderr)
            try:
                run.note("pipeline crashed: " + tb[-4000:], "error")
            except Exception:
                pass
            code = 1
        finally:
            _RUN = recorder.Run(None, "pipeline")
        run.finish("ok" if code == 0 else "failed", "" if code == 0 else "pipeline failed")
        return code


def _stamp_green_run(head: str) -> None:
    """Remember that `head` went green and was deployed, so the push that follows (or its retry after GitHub
    drops the SSH connection the ~25-min hook left idle) skips straight to the upload. Only when what was tested
    IS that commit: HEAD unchanged since the run started and no tracked edits outside the local-only config/."""
    if not head or release_guard.head_sha(ROOT) != head:
        print("  [!]    HEAD moved during the run — not recording it as verified; the push will re-run the pipeline")
        return
    dirty = release_guard.tracked_changes_outside(ROOT)
    if dirty:
        print("  [!]    uncommitted tracked changes (" + ", ".join(dirty[:4]) + ") — not recording "
              f"{head[:10]} as verified; the push will re-run the pipeline")
        return
    release_guard.record_pipeline_passed(ROOT, head)
    print(f"  [ok]   recorded {head[:10]} as verified — a `git push` of this exact commit now uploads without "
          "re-running the pipeline")


def _run_pipeline_body(args: argparse.Namespace) -> int:
    log_dir = ROOT / "logs" / "local_pipeline"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{datetime.datetime.now():%Y%m%d-%H%M%S}.log"

    buf = io.StringIO()

    class _Tee:
        def write(self, s):
            sys.__stdout__.write(s)
            buf.write(s)
            return len(s)

        def flush(self):
            sys.__stdout__.flush()

    real_stdout, real_stderr = sys.stdout, sys.stderr
    sys.stdout = sys.stderr = _Tee()
    try:
        print("AgenticBotPlatform local CI/CD pipeline")
        _startup_diagnostics()

        Step.head("Change detection")
        changed = changed_files()
        behind = _undeployed_files()
        if changed is not None and behind:
            Step.doing(f"the running bundle is behind HEAD — {len(behind)} file(s) it has not got yet count as changed")
            changed |= behind
        if changed is None:
            Step.warn("couldn't determine which files changed — running the full pipeline")
            rust_needed = docker_needed = android_needed = vscode_needed = deploy_needed = native_needed = True
        else:
            rust_needed = _matches(changed, RUST_PREFIXES)
            native_needed = _matches(changed, NATIVE_PREFIXES)
            docker_needed = _matches(changed, DOCKER_PREFIXES)
            android_needed = _matches(changed, ANDROID_PREFIXES)
            vscode_needed = _matches(changed, VSCODE_PREFIXES)
            deploy_needed = _matches(changed, DEPLOY_PREFIXES)
            Step.ok(f"{len(changed)} file(s) changed since the last push")
            for name, needed, why in (("rust", rust_needed, "no desktop-app/src-tauri changes"),
                                      ("native", native_needed, "no native/ changes"),
                                      ("docker", docker_needed, "no Docker-relevant changes"),
                                      ("android", android_needed, "no android-app changes"),
                                      ("vscode", vscode_needed, "no VS Code extension or ACP changes")):
                if not needed:
                    _RUN.decision(actor="rules", decision=f"skip {name}", reason=why, rule="change_detection",
                                  inputs={"files_changed": len(changed)})
            if not rust_needed:
                Step.skip("no desktop-app/src-tauri changes — skipping Rust fmt/clippy/check")
            if not native_needed:
                Step.skip("no native/ changes - skipping the native crates' fmt/clippy/tests")
            if not docker_needed:
                Step.skip("no Docker-relevant changes — skipping the Docker image build")
            if not android_needed:
                Step.skip("no android-app changes — skipping Android unit tests")
            if not vscode_needed:
                Step.skip("no VS Code extension or ACP changes - skipping the extension's tests")
            if not deploy_needed:
                Step.skip("no bot/config/desktop-app changes — nothing new for a "
                          "stop/rebuild/restart cycle to pick up, skipping it entirely")

        global _CHANGED, _FULL_SUITE_REQUIRED
        _CHANGED = changed
        if deploy_needed and not args.no_deploy:
            _FULL_SUITE_REQUIRED = "this run deploys, and every deploy runs the whole suite first"

        running_pid = find_running_instance() if deploy_needed else None
        was_running = running_pid is not None
        if was_running:
            Step.head("Stopping the running instance")
            Step.doing(f"a build check can't succeed while its own bundled venv is in "
                       f"use — stopping agentic-bot-platform (pid {running_pid})")
            stop_instance(running_pid)
            Step.ok("stopped")

        if rust_needed or deploy_needed:
            mcp_pids = find_mcp_server_pids()
            if mcp_pids:
                if not was_running:
                    Step.head("Stopping processes holding the bundled venv open")
                Step.doing(f"an MCP client is holding the same bundled venv open "
                           f"(bot.mcp_server, pid {', '.join(map(str, mcp_pids))}) — stopping it too; "
                           f"it respawns on its own next tool call")
                stop_mcp_servers(mcp_pids)
                Step.ok("stopped")

            # Anything else running out of the built app or the staged venv
            # (an orphaned backend whose parent exe was killed, say) pins files
            # the rebuild must overwrite — the exact failure that broke a
            # release. Stop it and prove the files are free.
            healed = release_guard.heal_locks(ROOT, log=Step.doing)
            if healed.still_locked:
                Step.warn("still locked by something outside this repo: " + ", ".join(healed.still_locked[:3]))

        results: dict[str, Optional[bool]] = {"python": _timed("python", check_python)}
        # Two checks no change-detection can skip: this repo is public, so a leak is a leak to
        # everyone, and the extensions a local install adds are its own to test.
        results["leak-guard"] = _timed("leak-guard", check_leak_guard)
        results["extension-tests"] = _timed("extension-tests", check_extension_tests)
        for name, needed, fn in (("rust", rust_needed, check_rust), ("native", native_needed, check_native),
                                 ("android", android_needed, check_android),
                                 ("vscode", vscode_needed, check_vscode),
                                 ("docker", docker_needed, check_docker)):
            if needed:
                results[name] = _timed(name, fn)
            else:
                results[name] = None
                _RUN.record_step(name, "skipped", 0, skipped_reason="not affected by this change")

        failed = [name for name, ok in results.items() if ok is False]
        skipped = [name for name, ok in results.items() if ok is None]

        Step.head("Summary")
        for name, ok in results.items():
            (Step.ok if ok else Step.skip if ok is None else Step.err)(name)

        if failed:
            Step.err(f"pipeline failed: {', '.join(failed)}")
            restore_prior_state(was_running)
            return 1

        if skipped:
            Step.warn(f"ran with some checks skipped (not applicable to this change, "
                      f"or tooling not installed): {', '.join(skipped)}")

        if args.no_deploy:
            Step.skip("--no-deploy passed — not rebuilding/restarting")
            restore_prior_state(was_running)
            return 0

        if not deploy_needed:
            Step.skip("nothing deploy-relevant changed — leaving the running instance untouched")
            return 0

        with _RUN.step("deploy") as st:
            deployed = deploy(was_running)
            if not deployed:
                st.set(status="failed")
        if not deployed:
            restore_prior_state(was_running)
            return 1

        Step.ok("pipeline green, deployed")
        return 0
    finally:
        sys.stdout, sys.stderr = real_stdout, real_stderr
        log_path.write_text(buf.getvalue(), encoding="utf-8")
        print(f"\n(full log: {log_path.relative_to(ROOT)})")


if __name__ == "__main__":
    sys.exit(main())
