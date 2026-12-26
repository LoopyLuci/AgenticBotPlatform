"""The one tool-calling loop shared by every provider-agnostic backend —
replaces what used to be two separately hand-written, near-identical
loops in api_backend.py (Anthropic) and custom_model_backend.py (OpenAI-
compatible). See bot/agent_runtime/transports/base.py's module docstring
for why a Transport exists at all; this class is everything that stays
the same regardless of which one is plugged in: history loading/
persistence, steer-queue draining, the system prompt (bot/agent_runtime/prompt.py),
per-tool progress notifications, and the actual approval/execute/
checkpoint round trip via bot.agent_runtime.tool_loop.run_one_tool().

bot/backends/api_backend.py and custom_model_backend.py are now thin
compatibility shims around this class — their public constructors and
`Backend` contract are unchanged, so bot/router.py needs no changes.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import re
import time
import uuid
from typing import Any, Optional

from bot.agent_runtime import context_window, loop_guard, toolspec, turn_budget, usage_limits
from bot.agent_runtime.transports.base import ProviderTransport
from bot.backends.base import Backend, BackendError, BackendResult

logger = logging.getLogger("bot.backends.native")
# (id of the backend, (transport, model)) while one turn runs on the model the capacity governor chose for it.
_turn_override: contextvars.ContextVar = contextvars.ContextVar("native_turn_override", default=None)

# Kept for anything that imported it; the real limit is native_agent.limits (see loop_guard.py).
MAX_TOOL_ITERATIONS = loop_guard.DEFAULT_MAX_ITERATIONS


class NativeAgentBackend(Backend):
    """`session_prefix` keeps each caller's session-key namespace
    disjoint (e.g. "api-" vs "custom-") even though every native backend
    shares this one loop and the same agent_messages table — matching
    the existing convention those two backends already established."""

    def __init__(
        self,
        transport: ProviderTransport,
        model: str,
        *,
        max_tokens: int = 4096,
        session_prefix: str = "native",
        name: str = "native_agent",
    ):
        self._transport = transport
        self._model = model
        self.max_tokens = max_tokens
        self.session_prefix = session_prefix
        self.name = name
        # model == "auto": the model router picks (and may re-pick) the model; see _ask().
        self._auto = transport is None

    # `transport` and `model` are what this bot is configured with, except inside a turn the capacity governor re-routed to a
    # local model: that turn (and only that turn - the override lives in a contextvar) sees the local pair, so concurrent
    # turns on one bot never affect each other and the attributes themselves never change.
    @property
    def transport(self):
        o = _turn_override.get()
        return o[1][0] if o and o[0] == id(self) else self._transport

    @transport.setter
    def transport(self, value) -> None:
        self._transport = value

    @property
    def model(self):
        o = _turn_override.get()
        return o[1][1] if o and o[0] == id(self) else self._model

    @model.setter
    def model(self, value) -> None:
        self._model = value

    def _leave_cloud_for_capacity(self, route_text: str, instance_id) -> Optional[tuple]:
        """For a bot with a fixed cloud model, while the capacity governor (bot/capacity) says cloud capacity is short: the
        (transport, model) this turn should run on instead - a local model the router picks - else None. Nothing is assigned
        to self; ask() carries the pair through the one turn. capacity.reroute_fixed_models: false turns this off."""
        try:
            from bot import model_router
            from bot.capacity import governor, routing

            if not governor.settings().get("reroute_fixed_models", True) or self._transport is None:
                return None
            if routing.is_local_transport(self._transport):
                return None
            why = routing.leave_reason(model_router.classify(route_text).task_class)
            if not why:
                return None
            transport, model, new_ref = _resolve_auto_transport(route_text, exclude=set(), instance_id=instance_id, mode="capacity")
        except BackendError:
            logger.warning("native backend: capacity is short but no local model is available; keeping %s", self._model)
            return None
        except Exception:  # noqa: BLE001 - the governor must never cost a reply
            logger.exception("native backend: capacity re-route failed")
            return None
        logger.info("native backend: %s - this turn runs on %s instead of %s", why, new_ref, self._model)
        return transport, model

    async def create_session(self) -> str:
        return f"{self.session_prefix}-{uuid.uuid4().hex[:16]}"

    async def ask(self, prompt: str, *, context=None, timeout_s: float = 30) -> BackendResult:
        # Every run is traced (bot/agent_runtime/trace.py) — shape only, never
        # content — so the eval harness and dashboards can read what happened.
        ctx = context or {}
        pair = None if self._auto else self._leave_cloud_for_capacity(str(ctx.get("route_text") or prompt), ctx.get("instance_id"))
        override_token = _turn_override.set((id(self), pair)) if pair else None
        try:
            return await self._ask_traced(prompt, ctx, context, timeout_s)
        finally:
            if override_token is not None:
                _turn_override.reset(override_token)

    async def _ask_traced(self, prompt: str, ctx: dict, context, timeout_s: float) -> BackendResult:
        from bot.agent_runtime import trace
        from bot.agent_runtime import permissions

        # A caller may set the permission mode for this run ("plan" makes it read-only).
        mode_token = permissions.mode_var.set(ctx.get("permission_mode"))
        rules_token = permissions.rules_var.set(tuple(ctx.get("permission_rules") or ()))    # run-level rules (Local Chat autonomy)
        # The turn's dollar meter (turn_budget.py); a sub-agent's ask() shares its parent's.
        _meter, meter_token = turn_budget.begin()
        # The turn's tool pool (tool_discovery.py): what find_tools may load, and the only tools a call may name.
        from bot.agent_runtime import tool_discovery

        pool_token = tool_discovery.begin()
        run = trace.begin(
            agent=self.name, model=self.model, transport=type(self.transport).__name__,
            instance_id=ctx.get("instance_id"), session=ctx.get("desktop_session_key") or "",
            effort=ctx.get("effort") or "", source=ctx.get("source") or "",
            task_type=ctx.get("task_type") or _task_type(ctx.get("route_text") or prompt),
        )
        with run:
            try:
                result = await self._ask_recorded(prompt, context, timeout_s)
            except asyncio.CancelledError:
                run.end("cancelled")
                raise
            except Exception as exc:  # noqa: BLE001 — recorded, then re-raised unchanged
                run.end("failed", error=f"{type(exc).__name__}: {exc}")
                raise
            finally:
                permissions.mode_var.reset(mode_token)
                permissions.rules_var.reset(rules_token)
                turn_budget.end(meter_token)
                tool_discovery.end(pool_token)
            run.end("ok")
            if run.run_id and isinstance(getattr(result, "raw", None), dict):
                result.raw["trace_run"] = run.run_id
            return result

    async def _ask_recorded(self, prompt: str, context, timeout_s: float) -> BackendResult:
        """_ask(), with the turn's handoff pack (bot/capacity/autopack.py) finished however the turn ends. _ask() starts the
        recording once the model is known and puts the recorder in the holder it finds in the context."""
        holder: dict = {}
        ctx = dict(context or {})
        ctx["_pack_holder"] = holder
        from bot.agent_runtime import vision

        shown = vision.shown.set(vision.Shown() if vision.shown_enabled() else None)
        try:
            result = await self._ask(prompt, context=ctx, timeout_s=timeout_s)
        except BaseException as exc:  # noqa: BLE001 - recorded, then re-raised unchanged
            await _end_pack(holder, ok=False, error=f"{type(exc).__name__}: {exc}", interrupted=isinstance(exc, asyncio.CancelledError))
            raise
        finally:
            vision.shown.reset(shown)
        await _end_pack(holder, ok=True, text=getattr(result, "text", ""))
        return result

    async def _ask(self, prompt: str, *, context=None, timeout_s: float = 30) -> BackendResult:
        from bot import db
        from bot.agent_runtime import approval as agent_approval
        from bot.agent_runtime import estop
        from bot.agent_runtime import tool_loop
        from bot.agent_runtime import tools as agent_tools
        from bot.agent_runtime import trace

        # Checked once, at the very start of a new turn — never mid-turn:
        # an already-running ask() finishes rather than being killed.
        estop.check()

        # What the model router classifies: the person's own message when the caller passed it (bot/router.py puts a
        # bot's standing instructions in front of the prompt), else the prompt.
        route_text = str((context or {}).get("route_text") or prompt)
        if self.transport is None:
            # model == "auto" (native_agent backend, bot/router.py) - nothing has been
            # resolved yet. Do it now, once, using this first real prompt as the
            # classification text; resolves to an ordinary, fully-resolved backend for
            # every turn after this one (self.transport/self.model are set below and
            # never revisited unless a later turn's own BackendError failover kicks in).
            from bot.config import config as _config

            router_cfg = ((_config.current.get("native_agent") or {}).get("router")) or {}
            if not bool(router_cfg.get("enabled", True)):
                raise BackendError(
                    "this bot's model is \"auto\" but automatic model routing is turned off "
                    "(native_agent.router.enabled) — set a specific model for this bot instead"
                )
            self.transport, self.model, _auto_ref = await asyncio.to_thread(_resolve_auto_transport, route_text, exclude=set(), instance_id=(context or {}).get("instance_id"))
        elif self._auto:
            # Keep the earlier pick (so a conversation stays on one model) unless the router says otherwise: that model
            # is resting after failures, is blocked by a rule, or the policy re-routes every turn. Every turn is recorded.
            from bot import model_router

            ref = _ref(self.transport, self.model)
            previous = getattr(self.transport, "router_decision", None)
            why = model_router.reroute_reason(ref, route_text)
            if why:
                try:
                    self.transport, self.model, _auto_ref = await asyncio.to_thread(_resolve_auto_transport, route_text, exclude=set(), instance_id=(context or {}).get("instance_id"), mode="reroute", parent_id=previous)
                    logger.info("native backend: re-routed from %s (%s) to %s", ref, why, _auto_ref)
                except BackendError:
                    logger.warning("native backend: %s, but no other model is available; keeping it", why)
                    self.transport.router_decision = model_router.record_sticky(
                        ref, route_text, instance_id=(context or {}).get("instance_id"), parent_id=previous)
            else:
                self.transport.router_decision = model_router.record_sticky(
                    ref, route_text, instance_id=(context or {}).get("instance_id"), parent_id=previous)

        from bot.agent_runtime import hooks

        context = context or {}
        session_key = context.get("desktop_session_key")
        lazily_created = session_key is None
        if lazily_created:
            session_key = await self.create_session()

        instance_id = context.get("instance_id")
        if lazily_created:
            # SessionStart (Phase E of the Claude API/Claude Code parity
            # plan) — fires once per real new session, not on every turn
            # of an existing one.
            session_start_context = await hooks.run_session_start(instance_id=instance_id)
        else:
            session_start_context = None
        user_prompt_context = await hooks.run_user_prompt_submit(prompt, instance_id=instance_id)
        chat_id = context.get("chat_id")
        workspace = agent_tools.resolve_workspace(instance_id or 0, context.get("cwd"))
        pack_rec = _begin_pack(context, prompt, _ref(self.transport, self.model), workspace)
        _run = trace.active()          # what the memory graph needs from this turn; kept in memory, never written to the trace
        _run.goal_hint, _run.workspace = str(context.get("route_text") or prompt)[:600], str(workspace)
        if pack_rec is not None:
            _run.task_id = pack_rec.task_id
        if pack_rec is not None and pack_rec.resume_text:
            # Another model worked on this task before (a re-route, or capacity moved): it starts from the handoff pack.
            prompt = pack_rec.resume_text + "\n\n---\n\n" + prompt
        steer_queue = context.get("steer_queue")
        notify = context.get("approval_notify")
        progress = context.get("progress_notify")
        # Optional per-call tool restriction — used by ephemeral sub-agents
        # (bot/agent_runtime/subagents.py) so a role="leaf" child can't
        # reach spawn_subagent/update_agent_config/etc. Absent for every
        # ordinary top-level ask() call, which offers the full tool list
        # exactly as before this hook existed.
        allowed_tools: Optional[frozenset] = context.get("allowed_tools")
        # Per-device permission tier (Server Chat/Support Bot only — see
        # the "Admin control surface" plan) — None for every ordinary
        # Telegram-driven turn, which never carries a device identity.
        device_tier: Optional[str] = context.get("device_tier")
        # Canonical bot.effort.EFFORT_LADDER value (or None) — each
        # transport maps it onto whatever its own wire protocol actually
        # supports (bot/effort.py's per-backend mapping functions),
        # silently doing nothing when there's no equivalent.
        effort = context.get("effort")

        # Image-understanding (Phase D of the native-parity plan) — see
        # bot/agent_runtime/vision.py's own docstring. Checked against
        # THIS call's primary transport (a mid-turn failover swap, if it
        # ever happens, only affects later iterations' text — the initial
        # image attach decision is made once, here). A transport with no
        # vision support gets every image dropped with one honest note
        # appended to the prompt, never a silent vanish.
        from bot.agent_runtime import vision

        raw_images = context.get("images")
        raw_documents = context.get("documents")
        prompt_text = prompt
        image_blocks: list = []
        document_blocks: list = []
        notes: list[str] = []
        if raw_images:
            if self.transport.supports_vision:
                image_blocks, dropped = vision.prepare(raw_images)
            else:
                image_blocks, dropped = [], len(raw_images)
            note = vision.dropped_note(dropped)
            if note:
                notes.append(note)
        if raw_documents:
            # PDF/document support (Phase C of the Claude API/Claude Code
            # parity plan) — scoped to AnthropicTransport only (see
            # supports_documents on ProviderTransport); every other
            # transport gets every document dropped with the same honest
            # note images already get on a non-vision transport.
            if self.transport.supports_documents:
                document_blocks, dropped = vision.prepare_documents(raw_documents)
            else:
                document_blocks, dropped = [], len(raw_documents)
            note = vision.dropped_note(dropped, kind="document")
            if note:
                notes.append(note)
        if user_prompt_context:
            # UserPromptSubmit's additionalContext (Phase E) — a hook-
            # injected note distinct from the vision/document drop notes
            # above, so kept as its own clearly-labeled block rather than
            # mixed in with them.
            notes.insert(0, f"[Context from a UserPromptSubmit hook: {user_prompt_context}]")
        if notes:
            prompt_text = prompt + "\n\n" + "\n".join(notes)

        # Context compression (Phase F of the native-parity plan) — fires
        # at most once per ask() call, before this turn's own new prompt
        # is appended, so a fresh compression digest is never itself
        # swept back into the next compression's summarized range. See
        # bot/agent_runtime/compression.py's own docstring.
        from bot.agent_runtime import compression

        if await compression.maybe_compress(session_key, self.transport, model=self.model, instance_id=instance_id):
            trace.active().note("history compacted")

        history = db.list_agent_messages(session_key)
        dangling =self.transport.dangling_tool_calls(history) if hasattr(self.transport, "dangling_tool_calls") else []
        if dangling:
            # A previous turn was cut off after the model asked for tools; answer those calls so the
            # provider accepts the conversation again.
            for entry in self.transport.tool_result_messages([(tc, "Cancelled: this call did not finish.") for tc in dangling]):
                history.append(entry)
                db.append_agent_message(session_key, entry["role"], entry["content"])
        # The memory fabric (bot/memoryfabric): turns this loop missed while another model answered are kept in the
        # history (it is reloaded every turn); memories related to this message are sent with it, not stored.
        handoff, recall_note = (context or {}).get("memory_handoff"), (context or {}).get("memory_recall")
        kept_text = f"{handoff}\n\n{prompt_text}" if handoff else prompt_text
        sent_text = f"{recall_note}\n\n{kept_text}" if recall_note else kept_text
        user_entry = self.transport.user_message(sent_text, images=image_blocks or None, documents=document_blocks or None)
        history.append(user_entry)
        stored = user_entry if sent_text == kept_text else self.transport.user_message(
            kept_text, images=image_blocks or None, documents=document_blocks or None)
        db.append_agent_message(session_key, stored["role"], stored["content"])

        tool_schemas = agent_tools.all_tool_schemas()
        # Admin control surface (see docs/adr/0008-single-instance-admin-tool-gate.md):
        # ADMIN_TOOLS_STANDARD is offered only to the one instance flagged
        # agent_settings.is_admin_instance=True; ADMIN_TOOLS_ELEVATED
        # additionally requires an elevated-or-higher device_tier — never
        # true for a Telegram-driven turn, which carries no device_tier at
        # all, so those tools are structurally unreachable from Telegram.
        from bot import agent_settings as _agent_settings

        is_admin_instance = bool(_agent_settings.get(instance_id)["is_admin_instance"])
        if not is_admin_instance:
            tool_schemas = [s for s in tool_schemas if s["name"] not in agent_tools.ADMIN_TOOLS_STANDARD]
        # ADMIN_TOOLS_ELEVATED requires BOTH conditions — being the admin
        # instance AND an elevated-or-higher device_tier — never device
        # tier alone, which would otherwise let a non-admin instance's
        # turn see device/destructive-op tools just by inheriting a
        # device_tier from context.
        if not (is_admin_instance and device_tier in ("elevated", "unrestricted")):
            tool_schemas = [s for s in tool_schemas if s["name"] not in agent_tools.ADMIN_TOOLS_ELEVATED]
        if allowed_tools is not None:
            tool_schemas = [s for s in tool_schemas if s["name"] in allowed_tools]
        pool = list(tool_schemas)          # everything this turn may use; find_tools loads from it (tool_discovery.py)

        # Small-model mode (small_model.py): a local model with a small window is sent a compact tool set and prompt.
        # An agent that names its tools (allowed_tools) gets the intersection with the core set, plus its edit, write,
        # verify and spawn_subagent tools (small_model.filter_allowed).
        from bot.agent_runtime import small_model, tool_discovery

        small = small_model.profile_for(self.transport, self.model)
        if small is not None:
            tool_schemas = (small_model.filter_schemas(tool_schemas, small) if allowed_tools is None
                            else small_model.filter_allowed(tool_schemas, small))
        tool_schemas = list(tool_schemas)
        if len(tool_schemas) < len(pool) and not any(s["name"] == tool_discovery.TOOL_NAME for s in tool_schemas):
            tool_schemas += [s for s in pool if s["name"] == tool_discovery.TOOL_NAME]    # the rest stays one search away
        tool_discovery.attach(pool, tool_schemas)
        if len(tool_schemas) < len(pool):
            prefetched = tool_discovery.prefetch(str(context.get("route_text") or prompt)[:2000])
            if prefetched:
                trace.active().note("tools matching the message, sent with the core set: " + ", ".join(prefetched))
        small_model.announce(session_key, small, self.model, trace.active().note)

        from bot.agent_runtime import prompt as prompt_builder

        system_prompt = prompt_builder.build(
            instance_id, workspace=workspace, session_context=session_start_context,
            agent_prompt=context.get("agent_prompt"),
            include_agents=(allowed_tools is None or "spawn_subagent" in allowed_tools),
            model_line=_model_line(self.transport, self.model), user_id=context.get("user_id"),
            compact=bool(small and small.compact_prompt),
        )
        if len(tool_schemas) < len(pool) and any(s["name"] == tool_discovery.TOOL_NAME for s in tool_schemas):
            system_prompt += tool_discovery.PROMPT_HINT

        # Plan mode (Phase G of the Claude API/Claude Code parity plan) —
        # "propose a plan, get human sign-off, then execute." context["plan_first"]
        # is set either directly by a caller (spawn_subagent(plan_first=True))
        # or by bot/router.py from bot/agent_settings.py's
        # require_plan_approval field for a top-level instance. Enforced
        # by literally omitting tool_schemas on this one extra turn, not
        # just a prompt instruction — a stronger guarantee than asking
        # nicely, since it's then structurally impossible for that turn
        # to contain a real tool_use block regardless of what the model
        # tries to do.
        if context.get("plan_first"):
            plan_denial = await self._run_plan_gate(
                history=history, system_prompt=system_prompt, effort=effort, timeout_s=timeout_s,
                session_key=session_key, instance_id=instance_id, chat_id=chat_id, notify=notify,
            )
            if plan_denial is not None:
                return plan_denial

        # Resolved once per ask() call, not per iteration — a fallback
        # that kicks in on iteration N stays active for the rest of this
        # turn (a primary that just failed is likely still down a moment
        # later), rather than re-attempting the primary every iteration.
        active_transport = self.transport
        active_model = self.model

        # Context vault (bot/context_vault): a LOCAL model's turn gets a small budgeted "Relevant context" block from
        # what API models worked on earlier; never added for API turns, and "" while the vault is off.
        from bot.context_vault import tools as _vault_tools

        _vault_block = await _vault_tools.injection_for_turn(prompt, active_transport, project=_vault_project(workspace))
        if _vault_block:
            system_prompt = f"{system_prompt}\n\n{_vault_block}" if system_prompt else _vault_block

        # Streaming (P0 of docs/agents/ROADMAP.md): a caller that wants reply text as
        # it is generated passes context["stream_notify"], an async callable taking a
        # StreamEvent. A transport that cannot stream simply is not asked to; a
        # callback that raises must never break the turn.
        stream_notify = context.get("stream_notify")
        streamed = False
        # What is actually sent may be a shortened view of `history` (old tool outputs cleared); the stored
        # conversation is never shortened by that.
        view = {"history": history, "chars": 0}
        summaries = 0

        async def _emit(event) -> None:
            try:
                await stream_notify(event)
            except Exception:  # noqa: BLE001
                logger.exception("stream_notify callback failed")

        async def _send_once(transport, kwargs):
            nonlocal streamed
            if stream_notify is not None and getattr(transport, "supports_streaming", False):
                streamed = True
                return await transport.send_stream(on_event=_emit, **kwargs)
            return await transport.send(**kwargs)

        async def _send(transport, model):
            nonlocal streamed
            streamed = False
            usage_limits.current_model.set((getattr(transport, "provider_key", ""), model))
            kwargs = dict(
                model=await _ollama_serving(transport, model), history=view["history"], tool_schemas=tool_schemas, max_tokens=self.max_tokens,
                timeout_s=timeout_s, system_prompt=system_prompt, effort=effort,
            )
            started = time.monotonic()
            try:
                try:
                    response = await _send_once(transport, kwargs)
                except BackendError as first:
                    # Unsloth Studio serves only a model it has loaded: load it (once, shared) and ask again.
                    if not await _load_if_studio(transport, model, str(first)):
                        raise
                    started = time.monotonic()
                    response = await _send_once(transport, kwargs)
            except BackendError as exc:
                from bot.agent_runtime import estop as _estop

                if not isinstance(exc, _estop.EstopEngagedError):
                    await asyncio.to_thread(_observe, transport, model, ok=False, error=str(exc), started=started)
                raise
            await asyncio.to_thread(_observe, transport, model, ok=True, tokens=response.tokens, started=started)     # writes to disk
            return response

        total_tokens = 0
        # Prompt-caching telemetry (AnthropicTransport only — see its
        # own send()) — None means "this transport doesn't report it,"
        # 0 means "it does, and this turn had a full cache miss," so
        # these stay None until at least one response actually reports
        # a value, rather than starting at 0.
        cache_creation_tokens: Optional[int] = None
        cache_read_tokens: Optional[int] = None
        watch = loop_guard.Watchdog(loop_guard.limits())
        meter = turn_budget.active() or turn_budget.Meter()
        pictures = vision.shown.get()              # what read_file put in front of the model this turn
        stop_hook_blocks = 0
        tool_calls_made = 0
        while True:
            stop_reason = watch.before_call(total_tokens, meter)
            if stop_reason:
                trace.active().note(f"stopped: {stop_reason}", level="warn")
                await hooks.run_notification("turn_stopped", f"The turn was stopped because {stop_reason}.",
                                             instance_id=instance_id)
                return await self._wrap_up(
                    stop_reason, history=history, transport=active_transport, model=active_model,
                    system_prompt=system_prompt, effort=effort, timeout_s=timeout_s, session_key=session_key,
                    total_tokens=total_tokens, lazily_created=lazily_created, meter=meter,
                )
            if steer_queue is not None:
                steered = []
                while not steer_queue.empty():
                    steered.append(steer_queue.get_nowait())
                if steered:
                    steer_text = "[The user sent this mid-turn — take it into account:]\n" + "\n".join(steered)
                    steer_entry = active_transport.user_message(steer_text)
                    history.append(steer_entry)
                    db.append_agent_message(session_key, steer_entry["role"], steer_entry["content"])

            small_now = small_model.profile_for(active_transport, active_model)
            report = context_window.manage(history, active_transport, active_model, system_prompt, tool_schemas, small=small_now)
            if report.needs_summary and summaries < 2:
                # Still too full after clearing old tool outputs: summarise the older conversation.
                if await compression.maybe_compress(session_key, active_transport, model=active_model,
                                                    instance_id=instance_id, force=True):
                    summaries += 1
                    history[:] = db.list_agent_messages(session_key)
                    report = context_window.manage(history, active_transport, active_model, system_prompt, tool_schemas,
                                                   small=small_now)
                    trace.active().note("context summarised mid-turn")
            if report.notes:
                trace.active().note("; ".join(report.notes))
            view["history"] = report.history
            view["chars"] = context_window.measure_chars(report.history, system_prompt, tool_schemas)
            _sent_at = time.monotonic()
            try:
                try:
                    response = await _send(active_transport, active_model)
                except BackendError as first:
                    # A model that cannot look at pictures turns the whole request down: ask again without them.
                    if pictures is None or not pictures.fresh or not vision.refused(str(first)):
                        raise
                    pictures.drop("this model could not look at it")
                    pictures.model_sees = False
                    trace.active().note("the model refused a picture; asked again without it")
                    response = await _send(active_transport, active_model)
            except BackendError as exc:
                # A bounded chain of retries: first the one configured fallback
                # provider/model (bot/agent_settings.py's fallback_provider/
                # fallback_model — mirrors Hermes's own real
                # try_activate_fallback concept), then, only if
                # native_agent.router.auto_failover is on, up to
                # native_agent.router.max_failover_hops more picks from the
                # model router (bot/model_router.py), each a provider/model
                # not already tried this turn. Still bounded, matching this
                # codebase's existing "one (or a few) bounded retries, never
                # an open-ended chain" convention. Never retries an
                # EstopEngagedError — that's not a transport failure a
                # different provider would fix. If every hop fails, the LAST
                # hop's own error is what's raised (matching this loop's
                # established single-hop behaviour, generalized: a fallback
                # attempt was never wrapped in its own try/except before this
                # multi-hop chain existed, so its failure simply propagated
                # and replaced the primary's — same outcome here, whichever
                # hop is last).
                from bot.agent_runtime import estop as estop_module

                if isinstance(exc, estop_module.EstopEngagedError) or active_transport is not self.transport:
                    raise
                response = None
                last_exc = exc
                if pictures is not None:
                    pictures.drop("shown to another model")    # each provider has its own form for a picture
                hops = _failover_hops(instance_id, route_text, auto=self._auto, tried={_ref(active_transport, active_model)},
                                      parent_id=getattr(active_transport, "router_decision", None))
                for hop_transport, hop_model in hops:
                    logger.warning("native backend: primary transport failed (%s) — retrying against %s", last_exc, hop_model)
                    active_transport, active_model = hop_transport, hop_model
                    if stream_notify is not None:
                        # Whatever the failed attempt already showed is about to be repeated.
                        from bot.agent_runtime.transports.base import StreamEvent

                        await _emit(StreamEvent("reset"))
                    try:
                        response = await _send(active_transport, active_model)
                        if self._auto and getattr(hop_transport, "router_decision", None):
                            # A bot on auto keeps the model that worked, for the next turns too.
                            self.transport, self.model = hop_transport, hop_model
                        break
                    except BackendError as hop_exc:
                        if isinstance(hop_exc, estop_module.EstopEngagedError):
                            raise
                        last_exc = hop_exc
                        continue
                if response is None:
                    raise last_exc from exc
            if pictures is not None:
                pictures.fresh = False
            context_window.observe(active_model, view["chars"], response.input_tokens)
            call_usd = meter.add(response, active_transport, active_model)
            trace.active().llm_call(
                model=active_model, duration_ms=int((time.monotonic() - _sent_at) * 1000), tokens=response.tokens,
                tool_calls=len(response.tool_calls), cache_read=response.cache_read_tokens,
                cache_create=response.cache_creation_tokens, streamed=streamed, usd=call_usd,
            )
            if response.tokens:
                total_tokens += response.tokens
            if response.cache_creation_tokens is not None:
                cache_creation_tokens = (cache_creation_tokens or 0) + response.cache_creation_tokens
            if response.cache_read_tokens is not None:
                cache_read_tokens = (cache_read_tokens or 0) + response.cache_read_tokens
            if response.thinking_summary and progress is not None and _show_thinking_summary_enabled():
                try:
                    await progress(f"🧠 {response.thinking_summary}")
                except Exception:
                    logger.exception("progress_notify callback failed")

            history.append(response.assistant_message)
            db.append_agent_message(session_key, response.assistant_message["role"], response.assistant_message["content"])

            if response.stop:
                # A Stop hook may ask the agent to carry on (twice at most, so a hook cannot loop it forever).
                if stop_hook_blocks < 2:
                    follow = await hooks.run_stop(response.text, instance_id=instance_id)
                    if follow:
                        stop_hook_blocks += 1
                        entry = active_transport.user_message(f"[A Stop hook asks you to keep going: {follow}]")
                        history.append(entry)
                        db.append_agent_message(session_key, entry["role"], entry["content"])
                        continue
                try:
                    from bot.context_vault import capture as _vault_capture

                    _vault_capture.on_turn_end(history, active_transport, active_model, response.text or "",
                                               session_key=session_key, instance_id=instance_id,
                                               cwd=context.get("cwd") or workspace)
                except Exception:  # noqa: BLE001 - passive capture never breaks a turn
                    pass
                from bot.agent_runtime import skill_learning

                if skill_learning.enabled():
                    # A long task may be worth a skill draft (never installed without a person's approval).
                    await skill_learning.maybe_draft(
                        transport=active_transport, model=active_model, history=history, session=session_key,
                        tool_calls=tool_calls_made, run_id=trace.active().run_id or "")
                from bot.agent_runtime import user_model

                if user_model.enabled() and context.get("user_id"):
                    # Every few turns: proposals about the person, pending until they approve (never used before that).
                    await user_model.maybe_learn(
                        transport=active_transport, model=active_model, history=history, session=session_key,
                        instance_id=instance_id, user_id=context.get("user_id"))
                raw = {"total_tokens": total_tokens}
                if meter.budget.on:
                    raw["cost_usd"] = round(meter.usd, 6)
                if lazily_created:
                    raw["desktop_session_key"] = session_key
                if cache_creation_tokens is not None:
                    raw["cache_creation_tokens"] = cache_creation_tokens
                if cache_read_tokens is not None:
                    raw["cache_read_tokens"] = cache_read_tokens
                return BackendResult(text=response.text, tokens=total_tokens or None, raw=raw)

            results: list = []
            if pictures is not None and pictures.model_sees:
                pictures.model_sees = vision.model_sees(active_transport, active_model)

            async def _one(tc):
                if progress is not None:
                    try:
                        await progress(_progress_line(tc.name, tc.arguments))
                    except Exception:
                        logger.exception("progress_notify callback failed")
                # Tool activity for a live view: the tool NAME only, never its arguments or output.
                if stream_notify is not None:
                    from bot.agent_runtime.transports.base import StreamEvent

                    await _emit(StreamEvent("tool_start", tc.name))
                try:
                    return await tool_loop.run_one_tool(
                        tc.name, tc.arguments, workspace=workspace,
                        instance_id=instance_id, chat_id=chat_id, session_key=session_key,
                        notify=notify, agent_tools=agent_tools, agent_approval=agent_approval,
                        device_tier=device_tier,
                    )
                finally:
                    if stream_notify is not None:
                        await _emit(StreamEvent("tool_end", tc.name))

            try:
                await loop_guard.run_calls(response.tool_calls, _one, toolspec.is_concurrency_safe, results)
            except BaseException:
                # Cancelled (or failed) part-way: every tool call the model made still needs an
                # answer in the history, or the next turn is rejected by the provider.
                done = {id(tc) for tc, _ in results}
                for tc in response.tool_calls:
                    if id(tc) not in done:
                        results.append((tc, "Cancelled: this call did not finish."))
                for entry in active_transport.tool_result_messages(results):
                    history.append(entry)
                    db.append_agent_message(session_key, entry["role"], entry["content"])
                raise

            tool_calls_made += len(results)
            if pack_rec is not None:
                await pack_rec.after_round(results)
            notes = watch.after_round(results)
            results = [(tc, out + note) for (tc, out), note in zip(results, notes)]
            for entry in active_transport.tool_result_messages(results):
                history.append(entry)
                db.append_agent_message(session_key, entry["role"], entry["content"])
            opened = pictures.take(active_transport) if pictures is not None else None
            if opened:
                history.append(opened[0])
                db.append_agent_message(session_key, opened[1]["role"], opened[1]["content"])

    async def _wrap_up(self, reason: str, *, history: list, transport, model: str, system_prompt: str, effort,
                       timeout_s: float, session_key: str, total_tokens: int, lazily_created: bool,
                       meter: Optional[turn_budget.Meter] = None) -> BackendResult:
        """A turn hit a limit or got stuck. Ask for a short summary with no tools, and return it as the
        reply. Nothing is lost: the session keeps every step, so "continue" resumes."""
        from bot import db

        raw: dict = {"total_tokens": total_tokens, "stopped": reason}
        if lazily_created:
            raw["desktop_session_key"] = session_key
        prompt = (f"[The turn was stopped because {reason}. In a few sentences, say what you have done so far and "
                  "what remains. Do not call tools.]")
        try:
            entry = transport.user_message(prompt)
            history.append(entry)
            db.append_agent_message(session_key, entry["role"], entry["content"])
            response = await transport.send(
                model=model, history=history, tool_schemas=[], max_tokens=self.max_tokens, timeout_s=timeout_s,
                system_prompt=system_prompt, effort=effort,
            )
            db.append_agent_message(session_key, response.assistant_message["role"], response.assistant_message["content"])
            text = response.text.strip()
            if response.tokens:
                raw["total_tokens"] = total_tokens + response.tokens
            if meter is not None:
                meter.add(response, transport, model)
        except Exception:  # noqa: BLE001 - the summary is a courtesy; failing to get one must not lose the turn
            logger.exception("native backend: could not get a wrap-up summary")
            text = ""
        if meter is not None and meter.budget.on:
            raw["cost_usd"] = round(meter.usd, 6)
        notice = f"(Stopped: {reason}. Say \"continue\" to carry on.)"
        return BackendResult(text=f"{text}\n\n{notice}" if text else notice, tokens=raw["total_tokens"] or None, raw=raw)

    async def _run_plan_gate(
        self, *, history: list, system_prompt: str, effort, timeout_s: float,
        session_key: str, instance_id, chat_id, notify,
    ) -> Optional[BackendResult]:
        """Plan mode's own extra turn, run before the real tool-enabled
        loop starts. Mutates `history`/persists to db.agent_messages
        exactly like a normal iteration would (the plan proposal and the
        human's "approved" ack both need to survive into the real turns
        that follow). Returns a BackendResult only when the plan was
        denied (the caller should return it immediately, unchanged);
        returns None when approved, meaning "continue as normal.\""""
        from bot import db
        from bot.agent_runtime import approval as agent_approval

        plan_instruction = (
            "Before doing anything else, propose a short, numbered plan of exactly what you intend "
            "to do to accomplish this request. Do not take any action yet — just describe the plan "
            "in your reply; you will get to act on it once it's approved."
        )
        plan_system_prompt = f"{system_prompt}\n\n{plan_instruction}" if system_prompt else plan_instruction
        plan_response = await self.transport.send(
            model=self.model, history=history, tool_schemas=[], max_tokens=self.max_tokens,
            timeout_s=timeout_s, system_prompt=plan_system_prompt, effort=effort,
        )
        history.append(plan_response.assistant_message)
        db.append_agent_message(session_key, plan_response.assistant_message["role"], plan_response.assistant_message["content"])

        if notify is None:
            # No chat to ask — mirrors tool_loop.run_one_tool()'s own
            # "no notify channel" fallback: request_plan_approval still
            # waits out its timeout and denies, rather than silently
            # granting tool access nobody could actually review.
            async def _no_notify(_id, _name, _input):
                logger.warning("plan approval needed but no notify channel is set — will time out and deny")

            notify_fn = _no_notify
        else:
            notify_fn = notify

        approved = await agent_approval.request_plan_approval(
            instance_id, chat_id, session_key, plan_response.text, notify=notify_fn,
            # Read at call time, not relied on as request_plan_approval()'s
            # own default parameter (which would bind to whatever
            # DEFAULT_TIMEOUT_S was at module-import time forever) — this
            # is what actually lets tests/an operator override it.
            timeout_s=agent_approval.DEFAULT_TIMEOUT_S,
        )
        if not approved:
            return BackendResult(text="Plan denied.", tokens=plan_response.tokens, raw={"plan_denied": True})

        approval_entry = self.transport.user_message("Plan approved — proceed.")
        history.append(approval_entry)
        db.append_agent_message(session_key, approval_entry["role"], approval_entry["content"])
        return None


def _show_thinking_summary_enabled() -> bool:
    from bot.config import config

    return (config.current.get("native_agent") or {}).get("show_thinking_summary", False)


def _vault_project(workspace) -> str:
    """The folder name a turn works in: what the context vault files its items under."""
    try:
        return re.split(r"[\\/]", str(workspace).rstrip("\\/"))[-1][:80] if workspace else ""
    except Exception:  # noqa: BLE001
        return ""


def _model_line(transport, model) -> Optional[str]:
    """One line telling the agent what it is running on. Never raises."""
    try:
        from bot import model_catalog

        return model_catalog.prompt_line(getattr(transport, "provider_key", ""), model)
    except Exception:  # noqa: BLE001
        return None


def _resolve_fallback_transport(instance_id) -> Optional[tuple]:
    """(transport, model) for this instance's configured
    fallback_provider/fallback_model (bot/agent_settings.py), or None if
    neither is configured or the provider can't be resolved — a missing/
    broken fallback config must never itself raise, since the caller
    would then lose the ORIGINAL, more informative transport error."""
    if instance_id is None:
        return None
    try:
        from bot import agent_settings

        settings = agent_settings.get(instance_id)
        provider_name = settings.get("fallback_provider")
        model = settings.get("fallback_model")
        if not provider_name or not model:
            return None
        from bot import providers as provider_registry
        from bot.agent_runtime.transports import build_openai_transport

        provider_cfg = provider_registry.get_provider(provider_name)
        if provider_cfg is None:
            return None
        transport = build_openai_transport(
            protocol=provider_cfg.get("protocol", "openai"), base_url=provider_cfg["base_url"],
            api_key=provider_registry.get_api_key(provider_name), catalog_id=provider_cfg.get("catalog_id"), name=provider_name,
        )
        return transport, model
    except Exception:
        logger.exception("native backend: failed to resolve fallback transport for instance %s", instance_id)
        return None


def _task_type(text: str) -> str:
    """The coarse task type the memory graph files this run under (a name, never content). Never raises."""
    try:
        from bot.memory_graph import tasktype

        return tasktype.classify(str(text))
    except Exception:  # noqa: BLE001
        return ""


def _begin_pack(context: dict, prompt: str, model_ref: str, workspace) -> Optional[Any]:
    """Start the task's handoff pack for this turn (None for an ordinary chat turn). Never raises."""
    holder = context.get("_pack_holder")
    if holder is None:
        return None
    try:
        from bot.capacity import autopack

        rec = autopack.begin(prompt, model=model_ref, workspace=workspace, context=context)
        if rec is not None:
            holder["rec"], holder["token"] = rec, autopack.active.set(rec)
        return rec
    except Exception:  # noqa: BLE001
        logger.debug("native backend: could not start a handoff pack", exc_info=True)
        return None


async def _end_pack(holder: dict, *, ok: bool, text: str = "", error: str = "", interrupted: bool = False) -> None:
    rec = holder.get("rec")
    if rec is None:
        return
    try:
        from bot.capacity import autopack

        try:
            autopack.active.reset(holder["token"])
        except ValueError:
            pass
        await rec.finish(ok, text, error, interrupted=interrupted)
    except Exception:  # noqa: BLE001
        logger.debug("native backend: could not finish a handoff pack", exc_info=True)


def _ref(transport, model) -> str:
    """The "provider/model" name the router knows a transport's model by: the providers.yaml name it was built from
    when known, else the transport's own provider key."""
    provider = getattr(transport, "router_provider", None) or getattr(transport, "provider_key", "") or type(transport).__name__
    return f"{provider}/{model}"


_ollama_names: dict[str, str] = {}


async def _ollama_serving(transport, model: str) -> str:
    """For an Ollama model, the name that runs it at a context that fits (see bot/ollama/harness.py serving_model):
    requests through the OpenAI-compatible endpoint carry no context, and Ollama's default may be far too big to load.
    Anything else is sent as it is. Worked out once per model."""
    base = str(getattr(transport, "base_url", "") or "")
    if ":11434" not in base and "ollama" not in str(getattr(transport, "router_provider", "") or "").lower():
        return model
    if model in _ollama_names:
        return _ollama_names[model]
    try:
        from bot.ollama import client as ollama_client
        from bot.ollama import harness as ollama

        found = await asyncio.to_thread(ollama_client.find)
        if found is None or not base.startswith(found.root):
            return model
        name = await asyncio.to_thread(ollama.serving_model, model)
    except Exception:  # noqa: BLE001 — at worst the model runs at Ollama's own default
        logger.exception("native backend: could not work out Ollama's serving name for %s", model)
        name = model
    _ollama_names[model] = name
    return name


async def _load_if_studio(transport, model: str, error: str) -> bool:
    """When Unsloth Studio says it has no model loaded, load `model` there. True if it did (the caller asks again)."""
    try:
        from bot.modelmistress import client as mm_client
        from bot.unsloth import client as studio_client
        from bot.unsloth import harness as studio

        if mm_client.hub_available() and not mm_client.unsloth_allowed():     # ModelMistress is the default local path
            return False
        if not studio.not_loaded_error(error):
            return False
        found = await asyncio.to_thread(studio_client.find)
        base = str(getattr(transport, "base_url", "") or "")
        if found is None or not base.startswith(found.root):
            return False
        logger.info("native backend: Unsloth Studio has %s unloaded; loading it", model)
        await asyncio.to_thread(studio.ensure_loaded, model)
        return True
    except Exception:  # noqa: BLE001 — a failed load leaves the original error to be reported
        logger.exception("native backend: loading %s in Unsloth Studio failed", model)
        return False


def _observe(transport, model, *, ok: bool, started: float, tokens=None, error: str = "") -> None:
    """Tell the router how a call went (every call, automatic or not): it learns reliability, speed and when to rest a model."""
    try:
        from bot.router_brain import learn

        learn.observe(_ref(transport, model), ok=ok, latency_ms=(time.monotonic() - started) * 1000, tokens=tokens, error=error,
                      decision_id=getattr(transport, "router_decision", None), task_class=getattr(transport, "router_class", None))
    except Exception:  # noqa: BLE001 — learning must never cost a reply
        logger.exception("native backend: could not record the call's outcome")


def _resolve_auto_transport(task_text: str, *, exclude: set, instance_id=None, mode: str = "auto", parent_id=None) -> tuple:
    """The model router's pick that isn't in `exclude` (a set of "provider/model"
    strings already tried), as (transport, model, ref) - `ref` is the exact
    "provider/model" string this pick was chosen under, for a caller to add to its own
    `exclude` set without having to reconstruct it from the transport afterward (a
    transport's own `provider_key` can differ from the config/providers.yaml name it was
    built from - its catalog_id, if the provider has one, or its base URL's host
    otherwise - so re-deriving it would risk silently failing to recognize a repeat).

    The choice is made by model_router.route(), which records it with its reasoning (the
    dashboard's Router page); the transport carries that decision's id, so each call's
    outcome is filed against it and the router learns from it.

    Used to resolve model="auto" the first time (bot/router.py's native_agent branch), to
    re-route a bot on auto whose model is resting, and as failover hops beyond the one
    static fallback_provider/fallback_model.

    Raises BackendError - never returns a silent nothing - if the router has no viable
    candidate: a bot on "auto" with no free provider configured must fail loudly and
    actionably, never fall back to Claude or hang."""
    from bot import model_router
    from bot import providers as provider_registry
    from bot.agent_runtime.transports import build_openai_transport

    def usable(ref: str) -> bool:
        return provider_registry.get_provider(ref.partition("/")[0]) is not None

    decision = model_router.route(task_text or "", mode=mode, instance_id=instance_id, exclude=exclude,
                                  candidates=model_router.candidate_models(), usable=usable, parent_id=parent_id)
    if decision.chosen:
        provider_name, _, model_id = decision.chosen.partition("/")
        provider_cfg = provider_registry.get_provider(provider_name)
        transport = build_openai_transport(
            protocol=provider_cfg.get("protocol", "openai"), base_url=provider_cfg["base_url"],
            api_key=provider_registry.get_api_key(provider_name), catalog_id=provider_cfg.get("catalog_id"), name=provider_name,
        )
        transport.router_decision = decision.id
        transport.router_class = decision.classification.task_class
        return transport, model_id, decision.chosen
    resting = [s for s in decision.skipped if "resting" in s]
    raise BackendError(
        "no free model available for automatic routing — add a provider (the Models page) "
        "or set native_agent.router.candidates"
        + (f" ({len(resting)} model(s) are resting after failures; see the Router page)" if resting else "")
    )


def _failover_hops(instance_id, task_text: str, *, auto: bool = False, tried: Optional[set] = None, parent_id=None):
    """The alternatives to try, one at a time, after the primary transport fails: the
    one explicit, per-bot fallback_provider/fallback_model first (if configured), then
    up to native_agent.router.max_failover_hops picks from the model router, each one
    excluding every ref already tried - when native_agent.router.auto_failover is on, or,
    for a bot on auto, when the router policy's failover_for_auto is (the default).
    A generator, so a router pick is only made (and recorded) when it is actually tried.
    Never raises - a broken hop-building step must not hide the primary's own error."""
    tried = set(tried or ())
    static = _resolve_fallback_transport(instance_id)
    if static is not None:
        try:
            from bot import agent_settings

            settings = agent_settings.get(instance_id) if instance_id is not None else {}
            tried.add(f"{settings.get('fallback_provider')}/{settings.get('fallback_model')}")
        except Exception:  # noqa: BLE001
            pass
        yield static
    try:
        from bot.config import config

        router_cfg = ((config.current.get("native_agent") or {}).get("router")) or {}
        use_router = bool(router_cfg.get("auto_failover"))
        if auto and not use_router:
            from bot.router_brain import policy as router_policy

            use_router = bool(router_policy.current()["learning"]["failover_for_auto"])
        if not use_router:
            # While cloud capacity is short, a failed cloud call always gets the router's (local) alternatives.
            from bot import capacity

            use_router = capacity.effective_state() != capacity.CLOUD_LED
        if not use_router:
            return
        max_hops = max(0, int(router_cfg.get("max_failover_hops") or 2))
    except Exception:  # noqa: BLE001
        logger.exception("native backend: failed to build router failover hops")
        return
    for _ in range(max_hops):
        try:
            transport, model, ref = _resolve_auto_transport(task_text, exclude=tried, instance_id=instance_id, mode="failover",
                                                            parent_id=parent_id)
        except BackendError:
            return
        except Exception:  # noqa: BLE001
            logger.exception("native backend: failed to build router failover hops")
            return
        tried.add(ref)
        yield transport, model


def _progress_line(tool_name: str, tool_input: dict) -> str:
    if tool_name == "run_shell":
        return f"🔧 Running: {tool_input.get('command', '')[:200]}"
    if tool_name in ("read_file", "write_file"):
        return f"🔧 {tool_name}: {tool_input.get('path', '')}"
    if tool_name == "list_dir":
        return f"🔧 Listing: {tool_input.get('path', '.')}"
    if tool_name in ("git_status", "git_diff"):
        return f"🔧 {tool_name.replace('_', ' ')}"
    if tool_name == "save_memory":
        return "🔧 Saving a memory…"
    if tool_name == "read_skill":
        return f"🔧 Loading skill: {tool_input.get('name', '')}"
    return f"🔧 {tool_name}"
