"""Hermes Agent gateway backend — talks to `hermes serve`'s JSON-RPC-over-
WebSocket API instead of shelling out per-prompt (see hermes_cli_backend.py
for the simpler one-shot alternative).

Protocol facts below were confirmed live against a real running gateway
this session (not guessed from docs):

  - `hermes serve --host 127.0.0.1 --port <port> --isolated --skip-build`
    prints a line containing "HERMES_BACKEND_READY" to stdout once it's
    listening. `--isolated` gives this invocation its own web/API server
    process and port — but the underlying agent *gateway* (session store,
    MCP connections, cwd) is still the one shared machine-wide instance
    Hermes calls "single" gateway mode; there is currently no flag that
    fully sandboxes agent state per Agentic Bot Platform instance. This is worth
    knowing (a prompt sent here can see the same sessions/MCP servers as
    the user's own interactive `hermes` usage) even though it doesn't
    block a working integration.
  - Auth for the WS route specifically is a **query parameter**
    (`?token=<HERMES_DASHBOARD_SESSION_TOKEN>`), *not* the
    `X-Hermes-Session-Token` header — that header authenticates Hermes's
    plain HTTP endpoints only. Set `HERMES_DASHBOARD_SESSION_TOKEN` in the
    spawned process's env so this backend knows the token deterministically
    instead of scraping it from a log.
  - On connect the server pushes an unsolicited
    `{"jsonrpc":"2.0","method":"event","params":{"type":"gateway.ready",...}}`
    frame before anything else.
  - `session.create` (id-correlated request/response) returns
    `{"result": {"session_id": "..."}}`.
  - `prompt.background` with `{"session_id","text"}` returns immediately
    `{"result": {"task_id": "bg_xxxxx"}}` — the actual answer arrives later
    as an event frame `{"method":"event","params":{"type":"background.complete",
    "session_id":..., "payload": {"task_id":..., "text": "..."}}}`. Other
    unrelated event frames (e.g. "session.info", "sessions.changed") can
    arrive interleaved before it — this backend dispatches by matching
    `id` for RPC responses and `payload.task_id` for background completion,
    not by assuming strict frame ordering.

Session identity is threaded through from Router.ask() via
`context["desktop_session_key"]` (this instance's persisted, real Hermes
`session_id` — see bot_instances.desktop_session_key / Router.create_session)
so a given bot instance's messages keep landing in the *same* Hermes
session/conversation instead of a throwaway one-shot session per call. If
`context` carries no key (first-ever call for that instance, or the caller
passed `force_new_session`), a fresh `session.create` is issued and its
`session_id` is returned via `BackendResult.raw["desktop_session_key"]` for
the router to persist. A call with no bot instance at all (instance_id is
None — e.g. an ad-hoc /ask with no linked instance) still gets a fresh
throwaway session each time, matching the old stateless behavior.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import secrets
import subprocess
from typing import Any, Optional

from bot.backends.base import Backend, BackendError, BackendResult, process_cell
from bot.sandbox_ns.spawn import async_spawn

logger = logging.getLogger("bot.backends.hermes_gateway")

_READY_MARKER = b"HERMES_BACKEND_READY"

# Confirmed live, twice: a genuinely fresh session's first
# session.create/prompt.background round trip can take real cold-start
# time (agent construction, MCP server discovery, skill/prompt building —
# confirmed against the real gateway source as synchronous work on first
# use) well past what looked like a generous 15s when this was written.
# One real Telegram message hit this exact wall. 15s is fine for every
# later call against an already-warm session; it's specifically the
# "getting started" RPCs that need more room.
SESSION_START_TIMEOUT_S = 45


class HermesGatewayBackend(Backend):
    name = "hermes_gateway"

    def __init__(
        self,
        binary: str = "hermes",
        port: int = 8799,
        spawn_timeout_s: float = 30,
        model: Optional[str] = None,
        hermes_home: Optional[str] = None,
    ):
        self.binary = binary
        self.port = port
        self.spawn_timeout_s = spawn_timeout_s
        self.model = model
        # Per-instance HERMES_HOME override — see this module's docstring
        # on why every hermes_gateway-backed instance shares one Hermes
        # runtime's sessions/MCP connections/cwd by default. Setting this
        # (Phase 5 of the Hermes-swarm plan) gives this specific backend
        # its own Hermes home directory (own config.yaml, own session
        # store, own cwd) — None preserves the historical shared behavior.
        self.hermes_home = hermes_home
        self._token = secrets.token_urlsafe(24)
        self._proc: Optional[asyncio.subprocess.Process] = None
        self._cell: Optional[Any] = None             # the sandbox_ns cell `hermes serve` lives in
        self._drain_task: Optional[asyncio.Task] = None  # reads its output for as long as it runs
        self._ws: Optional[Any] = None
        self._reader_task: Optional[asyncio.Task] = None
        self._pending: dict[int, asyncio.Future] = {}
        self._bg_pending: dict[str, asyncio.Future] = {}
        self._next_id = 0
        self._connect_lock = asyncio.Lock()

    def _session_params(self) -> dict[str, str]:
        """Confirmed against the real Hermes gateway source
        (tui_gateway/methods_session.py's session.create handler): it
        reads `provider` and `model` as two SEPARATE top-level params,
        not one combined string — sending only `{"model": self.model}`
        (the original shape here) meant a value like
        "nous/some-model-id" was passed whole as `model` with no
        `provider` at all, and the gateway couldn't resolve a provider
        for it, failing with "No inference provider configured" even
        though a perfectly valid model was configured. self.model
        follows this project's own established "<provider>/<model_id>"
        convention (matching custom_model/native_agent) and is split on
        the first "/" here — model ids can themselves contain "/", so a
        naive split(", ", 1) on the right side would be wrong."""
        if not self.model:
            return {}
        provider, sep, model_id = self.model.partition("/")
        if not sep:
            # No "/" at all — nothing to split, pass it through bare and
            # let the gateway's own error surface if that's wrong, rather
            # than guessing a provider.
            return {"model": self.model}
        return {"provider": provider, "model": model_id}

    async def ask(self, prompt: str, *, context=None, timeout_s: float = 60) -> BackendResult:
        context = context or {}
        instance_id = context.get("instance_id")
        job_id = context.get("job_id")
        action_type = context.get("action_type")
        session_key = context.get("desktop_session_key") if not context.get("force_new_session") else None
        try:
            text, session_id, created = await self._ask_once(
                prompt, timeout_s, session_key, instance_id, job_id, action_type
            )
        except (ConnectionError, asyncio.IncompleteReadError, BackendError) as first_exc:
            logger.warning("hermes_gateway connection issue, retrying once: %s", first_exc)
            await self._teardown_connection()
            # Confirmed live: a persisted desktop_session_key can outlive
            # the actual Hermes session it names — its gateway process
            # died (this project's own hermes_gateway backends spawn a
            # real subprocess per Backend object; a AgenticBotPlatform restart, or
            # this backend's own process exiting for any reason, discards
            # it) and Hermes's session store is in-memory/lazy (confirmed
            # against the real gateway source — a session has no state.db
            # row until its first prompt), so nothing durable survives to
            # let a *new* process recognize the old id. Retrying with the
            # exact same stale key just fails identically a second time —
            # confirmed live via a real "session not found" (code 4001)
            # reported back through an actual Telegram message. Detecting
            # that specific failure and forcing a fresh session on the
            # retry is what actually recovers, instead of surfacing the
            # same dead end twice.
            retry_session_key = session_key
            if session_key and "session not found" in str(first_exc):
                logger.warning(
                    "hermes_gateway session %r no longer exists on the current gateway process — "
                    "starting a fresh one instead of retrying the same stale key", session_key,
                )
                retry_session_key = None
            try:
                text, session_id, created = await self._ask_once(
                    prompt, timeout_s, retry_session_key, instance_id, job_id, action_type
                )
            except Exception as exc:
                raise BackendError(f"hermes_gateway failed after retry: {exc}") from exc
        raw = {"desktop_session_key": session_id} if created else None
        return BackendResult(text=text, tokens=None, raw=raw)

    async def stream_tool_events(self, session_id: str, timeout_s: float = 20):
        """Best-effort async generator over this gateway's SSE
        `/api/sessions/{session_id}/chat/stream` endpoint — a genuinely
        different request path than the WS protocol every other method in
        this class uses (see the module docstring). Yields decoded event
        dicts whose top-level tool name is "delegate_task"
        (tool_started/tool_completed only — Hermes's own gateway does not
        emit per-child delegate_task progress over this stream today; see
        bot/swarm/observability.py's docstring for the confirmed reason).
        Raises on connection failure — callers that treat this as purely
        optional observability (not required for a dispatch to work) must
        wrap the call in their own try/except, same as
        bot/swarm/observability.py does."""
        import httpx

        url = f"http://127.0.0.1:{self.port}/api/sessions/{session_id}/chat/stream"
        headers = {"X-Hermes-Session-Token": self._token, "Accept": "text/event-stream"}
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout_s, read=None)) as client:
            async with client.stream("POST", url, headers=headers, json={}) as resp:
                resp.raise_for_status()
                event_name = None
                async for line in resp.aiter_lines():
                    if line.startswith("event:"):
                        event_name = line[len("event:"):].strip()
                    elif line.startswith("data:"):
                        raw_data = line[len("data:"):].strip()
                        if not raw_data:
                            continue
                        try:
                            payload = json.loads(raw_data)
                        except json.JSONDecodeError:
                            continue
                        if payload.get("name") == "delegate_task":
                            yield {"event": event_name, **payload}
                        event_name = None

    async def fetch_model_options(self, refresh: bool = False, timeout_s: float = 20) -> dict:
        """GET this gateway's own `/api/model/options` — the same
        pricing-aware provider/model inventory Hermes's own dashboard/TUI
        picker uses (`hermes_cli.inventory.build_model_options_payload()`),
        including a real `free: bool` per model, not a naming-convention
        guess. Auth here is the `X-Hermes-Session-Token` header (Hermes's
        plain-HTTP auth) — distinct from the WS route's `?token=` query
        param `_connect()` uses; see this module's docstring. Spawns the
        gateway process first (via _ensure_connected(), same lazy-spawn
        path ask() uses) if it isn't already running — discovery should
        work even before the first ask()."""
        import httpx

        await self._ensure_connected()
        url = f"http://127.0.0.1:{self.port}/api/model/options"
        params = {"refresh": "true"} if refresh else {}
        headers = {"X-Hermes-Session-Token": self._token}
        try:
            async with httpx.AsyncClient(timeout=timeout_s) as client:
                resp = await client.get(url, params=params, headers=headers)
                resp.raise_for_status()
                return resp.json()
        except httpx.HTTPError as exc:
            raise BackendError(f"hermes gateway /api/model/options failed: {exc}") from exc

    async def create_session(self, timeout_s: float = SESSION_START_TIMEOUT_S) -> str:
        """Explicitly opens a brand-new Hermes session and returns its
        session_id as the key the caller (Router.create_session) should
        persist against the bot instance."""
        await self._ensure_connected()
        session_params = self._session_params()
        session = await self._call("session.create", session_params, timeout_s=timeout_s)
        session_id = session.get("session_id")
        if not session_id:
            raise BackendError("hermes session.create returned no session_id")
        return session_id

    async def _ask_once(
        self,
        prompt: str,
        timeout_s: float,
        session_key: Optional[str],
        instance_id: Optional[int],
        job_id: Optional[int] = None,
        action_type: Optional[str] = None,
    ) -> tuple[str, Optional[str], bool]:
        await self._ensure_connected()
        created = False
        session_id = session_key
        if not session_id:
            if instance_id is None:
                # No linked bot instance at all — keep the old stateless
                # behavior (a fresh throwaway session every call) rather than
                # persisting anything nowhere.
                session_params = self._session_params()
                session = await self._call("session.create", session_params, timeout_s=SESSION_START_TIMEOUT_S)
                session_id = session.get("session_id")
                if not session_id:
                    raise BackendError("hermes session.create returned no session_id")
            else:
                session_id = await self.create_session(timeout_s=SESSION_START_TIMEOUT_S)
                created = True

        if job_id is not None and action_type == "swarm_dispatch":
            # Best-effort, fire-and-forget — its own bounded lifetime (see
            # observability.watch_dispatch) means nothing here needs to
            # track or cancel it; a failure inside is caught and logged by
            # _maybe_start_observability itself, never propagated here.
            self._maybe_start_observability(job_id, session_id)

        bg = await self._call("prompt.background", {"session_id": session_id, "text": prompt}, timeout_s=SESSION_START_TIMEOUT_S)
        return await self._await_background_reply(bg, session_id, created, timeout_s)

    def _maybe_start_observability(self, job_id: int, session_id: str) -> Optional[asyncio.Task]:
        """Fire-and-forget best-effort live tool-event tap for this one
        dispatch — never allowed to affect the actual prompt.background
        call above. Gated by config so an operator without a live-events-
        capable Hermes version (or who simply doesn't want the extra
        connection) can turn it off with zero code changes."""
        try:
            from bot.config import config

            if not (config.current.get("swarm_observability") or {}).get("live_tool_events", True):
                return None
            from bot.swarm import observability

            return asyncio.create_task(observability.watch_dispatch(job_id, self, session_id))
        except Exception:
            logger.info("could not start swarm observability tap for job %s", job_id, exc_info=True)
            return None

    async def _await_background_reply(
        self, bg: dict, session_id: str, created: bool, timeout_s: float
    ) -> tuple[str, Optional[str], bool]:
        task_id = bg.get("task_id")
        if not task_id:
            raise BackendError("hermes prompt.background returned no task_id")

        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._bg_pending[task_id] = fut
        try:
            text = await asyncio.wait_for(fut, timeout=timeout_s)
        except asyncio.TimeoutError as exc:
            self._bg_pending.pop(task_id, None)
            raise BackendError(f"hermes_gateway timed out after {timeout_s}s waiting for a response") from exc
        return text, session_id, created

    # ------------------------------------------------------- connection ---

    async def _ensure_connected(self) -> None:
        async with self._connect_lock:
            if self._ws is not None:
                return
            await self._spawn_if_needed()
            await self._connect()

    async def _spawn_if_needed(self) -> None:
        if self._proc is not None and self._proc.returncode is None:
            return
        await self._stop_process("it ended by itself")             # what is left of an earlier one
        env = os.environ.copy()
        env["HERMES_DASHBOARD_SESSION_TOKEN"] = self._token
        if self.hermes_home:
            env["HERMES_HOME"] = self.hermes_home
        # A daemon, so preset "daemon": the cell is persistent, which is what makes this the one
        # backend whose process is meant to survive ABP's own exit (and be recorded, and windowless,
        # and bounded). shutdown() below is what stops it, and the cell's close only lets go.
        self._cell = process_cell(f"hermes serve :{self.port}", preset="daemon", owner="backends.hermes_gateway")
        try:
            self._proc = await async_spawn(
                [self.binary, "serve", "--host", "127.0.0.1", "--port", str(self.port),
                 "--isolated", "--skip-build"],
                cell=self._cell,
                env=env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
                name=f"hermes serve :{self.port}",
                owner="backends.hermes_gateway",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except FileNotFoundError as exc:
            self._cell.close()
            self._cell = None
            raise BackendError(f"'{self.binary}' not found on PATH — is Hermes Agent installed?") from exc

        try:
            async with asyncio.timeout(self.spawn_timeout_s):
                while True:
                    line = await self._proc.stdout.readline()
                    if not line:
                        raise BackendError("hermes serve exited before becoming ready")
                    if _READY_MARKER in line:
                        break
        except BaseException as exc:            # it is a daemon: one that is not going to be used is stopped, never left running
            await asyncio.shield(self._stop_process("it did not become ready"))
            if isinstance(exc, TimeoutError):
                raise BackendError(f"hermes serve did not become ready within {self.spawn_timeout_s}s") from exc
            raise
        self._drain_task = asyncio.create_task(self._drain(self._proc.stdout))

    @staticmethod
    async def _drain(stdout: asyncio.StreamReader) -> None:
        """Read what it prints for as long as it runs: with nobody reading, the pipe fills and its next print blocks it for good."""
        while await stdout.read(65536):
            pass

    async def _stop_process(self, why: str) -> None:
        proc, cell, drain = self._proc, self._cell, self._drain_task
        self._proc = self._cell = self._drain_task = None
        if proc is not None and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), timeout=10)
            except asyncio.TimeoutError:
                proc.kill()
        if cell is not None:
            # A daemon cell's close only lets go of the job handle - the process above was stopped
            # on purpose, and this releases what the cell was holding so nothing is left registered.
            cell.kill(f"stopping hermes serve :{self.port}: {why}")
        if drain is not None:
            drain.cancel()

    async def _connect(self) -> None:
        import websockets

        uri = f"ws://127.0.0.1:{self.port}/api/ws?token={self._token}"
        try:
            self._ws = await websockets.connect(uri, open_timeout=15)
        except Exception as exc:
            raise BackendError(f"failed to connect to hermes gateway: {exc}") from exc

        try:
            first = json.loads(await asyncio.wait_for(self._ws.recv(), timeout=15))
        except Exception as exc:
            raise BackendError(f"hermes gateway didn't send a ready event: {exc}") from exc
        if not (first.get("method") == "event" and (first.get("params") or {}).get("type") == "gateway.ready"):
            logger.warning("hermes gateway's first frame wasn't gateway.ready: %r", first)

        self._reader_task = asyncio.create_task(self._read_loop())

    async def _read_loop(self) -> None:
        try:
            async for raw in self._ws:
                try:
                    frame = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                frame_id = frame.get("id")
                if frame_id is not None and frame_id in self._pending:
                    fut = self._pending.pop(frame_id)
                    if not fut.done():
                        fut.set_result(frame)
                    continue
                if frame.get("method") == "event":
                    params = frame.get("params") or {}
                    if params.get("type") == "background.complete":
                        payload = params.get("payload") or {}
                        task_id = payload.get("task_id")
                        fut = self._bg_pending.pop(task_id, None) if task_id else None
                        if fut and not fut.done():
                            fut.set_result(payload.get("text", ""))
        except Exception as exc:
            logger.info("hermes gateway read loop ended: %s", exc)
        finally:
            self._fail_all_pending(BackendError("hermes gateway connection closed"))
            self._ws = None

    def _fail_all_pending(self, exc: Exception) -> None:
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(exc)
        self._pending.clear()
        for fut in list(self._bg_pending.values()):
            if not fut.done():
                fut.set_exception(exc)
        self._bg_pending.clear()

    async def _call(self, method: str, params: dict, timeout_s: float) -> dict:
        self._next_id += 1
        req_id = self._next_id
        loop = asyncio.get_running_loop()
        fut: asyncio.Future = loop.create_future()
        self._pending[req_id] = fut
        await self._ws.send(json.dumps({"jsonrpc": "2.0", "id": req_id, "method": method, "params": params}))
        try:
            frame = await asyncio.wait_for(fut, timeout=timeout_s)
        except asyncio.TimeoutError as exc:
            self._pending.pop(req_id, None)
            raise BackendError(f"hermes {method} timed out after {timeout_s}s") from exc
        if "error" in frame:
            raise BackendError(f"hermes {method} error: {frame['error']}")
        return frame.get("result") or {}

    async def _teardown_connection(self) -> None:
        if self._reader_task is not None:
            self._reader_task.cancel()
            self._reader_task = None
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None

    async def shutdown(self) -> None:
        """Terminates the dedicated hermes serve subprocess this backend
        spawned — called from bot/main.py's shutdown path. Never touches
        any other Hermes process."""
        await self._teardown_connection()
        await self._stop_process("shutting down")

    def __repr__(self) -> str:
        home = f", hermes_home={self.hermes_home!r}" if self.hermes_home else ""
        return f"HermesGatewayBackend(port={self.port}{home})"
