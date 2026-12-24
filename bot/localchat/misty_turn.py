"""Misty (ModelMistress's own agent, bot/modelmistress/misty.py) as a choice in Local Chat's model picker, and one turn of hers.

    rows()          the picker's "misty" group: Misty herself (her router picks the size) and each role of hers that is ready
    is_misty(model) whether a session's model is one of those rows ("misty/auto", "misty/fast", ...)
    run(...)        one turn: she answers in the hub, her words stream to the pane, a stop here stops her there
    heads(...)      what a turn starts with: a pending summary, and what the other voice (Misty, or ABP's agent) answered since
                    this one last did

She keeps her own conversation in the hub; the session remembers its id on her answers. She reads and answers only: what needs an
approval is refused, because ABP's approvals decide what changes files and she is not behind them. When her own settings let her
write, run or fetch without asking, she is offered a short list of reading tools instead of choosing for herself (see tools_for).
She may read the session's workspace folder.
"""
from __future__ import annotations

import asyncio
import logging
import threading
import time
from typing import Any, Awaitable, Callable, Optional

from bot.localchat import store

logger = logging.getLogger("bot.localchat.misty")

PREFIX = "misty/"
AUTO = PREFIX + "auto"
GROUP = "misty"
WAIT_MS = 2000             # one poll for her next words; a stop is noticed at once, not after it
CARRY_CHARS = 6000         # how much of the other voice's conversation a turn starts with
READING = ("fs_list", "fs_read", "fs_search", "rag_search", "calc", "datetime")    # short: every tool offered takes context
HARMLESS = ("read", "learn")    # her tool classes that change nothing but her own memory; any other one, or a new one, may
_ROLE_WHAT = {"fast": "quick answers", "main": "everyday questions", "deep": "hard questions, slower"}
_lock = threading.Lock()
_cache: dict[str, Any] = {"ts": 0.0, "rows": []}


def is_misty(model: str) -> bool:
    return str(model or "").startswith(PREFIX)


def answered(message: dict) -> bool:
    """Whether Misty wrote this message."""
    return bool((message.get("meta") or {}).get("misty"))


# ---- the picker --------------------------------------------------------------------------------------------------------------
def _row(role: str, name: str, runs_on: str, strengths: list[str], warnings: list[str], loaded: bool = False) -> dict:
    return {"id": PREFIX + role, "name": name, "kind": "chat", "group": GROUP, "loaded": loaded, "metadata": {"source": "misty"},
            "runs_on": runs_on, "plan": None, "speed": {}, "strengths": [{"text": t, "source": "metadata"} for t in strengths],
            "evals": [], "warnings": warnings}


def build_rows(status: dict) -> list[dict]:
    ready = [r for r in status.get("roster") or [] if r.get("role") in _ROLE_WHAT and r.get("status") == "ready" and r.get("model")]
    if not ready:
        todo = "; ".join(str(n) for n in (status.get("next") or [])[:2])
        return [_row("auto", "Misty", "none", [], ["Misty has no model yet" + (f": {todo}" if todo else ": install one for her on the "
                                                                              "ModelMistress page")])]
    docs = sum(int(c.get("sources") or 0) for c in (status.get("rag") or {}).get("collections") or [])
    good = ["picks the smallest of her models that can answer"]
    if docs:
        good.append(f"answers from the {docs} file(s) in her index, with sources")
    out = [_row("auto", "Misty", "auto", good, ["Reads and answers only: she changes no files here."])]
    for r in ready:
        hw = r.get("hardware") or {}
        where = str(hw.get("runs_on") or r.get("device") or "unknown")
        out.append(_row(r["role"], f"Misty ({r['role']})", where if where in ("gpu", "cpu") else "unknown",
                        [_ROLE_WHAT[r["role"]], f"runs {hw.get('label') or r['model']}"], [], bool(r.get("loaded"))))
    return out


def rows(*, refresh: bool = False, ttl_s: float = 60.0) -> list[dict]:
    """Her picker rows; [] when no hub answers or the hub has no Misty."""
    with _lock:
        if not refresh and _cache["ts"] and time.monotonic() - _cache["ts"] < ttl_s:
            return _cache["rows"]
    from bot.modelmistress import client, misty

    try:
        got = build_rows(misty.status()) if client.find() is not None else []
    except Exception as e:  # noqa: BLE001 - an older hub, or one that is busy: the picker simply does not offer her
        logger.debug("no Misty for the picker: %s", e)
        got = []
    with _lock:
        _cache.update(ts=time.monotonic(), rows=got)
    return got


def forget() -> None:
    with _lock:
        _cache.update(ts=0.0, rows=[])


# ---- the conversation ----------------------------------------------------------------------------------------------------------
def heads(sid: str, turn_id: str, *, for_misty: bool, fresh: bool = False) -> list[str]:
    """What the turn's message is headed with: the summary after a compaction (until this voice has answered from it), and what
    was said without this voice. fresh: this voice starts over, so everything counts."""
    from bot.localchat import housekeeping

    summary = housekeeping.pending_summary(sid) if fresh or not for_misty else ""
    after = housekeeping._compactions(sid)[-1]["id"] if summary else 0       # the summary already holds what came before it
    return [h for h in (summary, missed(sid, turn_id, for_misty=for_misty, fresh=fresh, after=after)) if h]


def missed(sid: str, turn_id: str, *, for_misty: bool, fresh: bool = False, after: int = 0) -> str:
    """The questions and answers the other voice handled since this one last answered ("" when there were none): Misty and ABP's
    agent each keep their own history, and the person sees one conversation."""
    from bot.localchat import housekeeping

    msgs = [m for m in housekeeping._since_last(sid) if m["turn_id"] != turn_id and m["id"] > after]
    mine = -1 if fresh else max((i for i, m in enumerate(msgs) if m["role"] == "assistant" and answered(m) is for_misty), default=-1)
    rest = msgs[mine + 1:]
    if not any(m["role"] == "assistant" and (fresh or answered(m) is not for_misty) for m in rest):
        return ""
    text = "\n\n".join(f"{'User' if m['role'] == 'user' else 'Misty' if answered(m) else 'Assistant'}: {m['text']}" for m in rest)
    if len(text) > CARRY_CHARS:
        text = "..." + text[-CARRY_CHARS:]
    return f"Said in this conversation since your last answer:\n\n{text}"


def hub_session(sid: str) -> str:
    """Her conversation in the hub for this session ("" to start one: her first answer here, or her last one was rewound)."""
    last = next((m for m in reversed(store.messages(sid, limit=100_000)) if m["role"] == "assistant" and answered(m)), None)
    return "" if last is None or last["reverted"] else str(last["meta"]["misty"].get("session") or "")


def hub_sessions(sid: str) -> set[str]:
    """Her conversations in the hub that belong to this session alone (after a rewind there can be several)."""
    def of(session: str) -> set[str]:
        return {str(m["meta"]["misty"].get("session") or "") for m in store.messages(session, limit=100_000) if answered(m)} - {""}

    mine = of(sid)
    if mine:
        with store._db() as c:
            others = [r[0] for r in c.execute("SELECT DISTINCT session_id FROM messages WHERE session_id<>? AND meta LIKE '%\"misty\"%'", (sid,))]
        for other in others:
            mine -= of(other)
    return mine


def forget_conversations(sessions: set[str]) -> int:
    """Delete these conversations in the hub, for a chat that was deleted here. Returns how many are still there: a hub that
    is off or slow never holds up the delete, and one that no longer has them is fine."""
    from bot.modelmistress import client
    from bot.modelmistress.client import MMError

    left = len(sessions)
    for session in sorted(sessions):
        try:
            if client.find() is None:
                break
            client.call("misty.session.delete", {"session": session}, timeout=10.0)
        except MMError as e:
            if e.code != "not_found":
                logger.info("Misty's side of a deleted chat stays in the hub: %s", e)
                break
        except Exception as e:  # noqa: BLE001 - the chat here is already gone
            logger.info("Misty's side of a deleted chat stays in the hub: %s", e)
            break
        left -= 1
    return left


# ---- a turn -------------------------------------------------------------------------------------------------------------------------
def role_for(model: str) -> str:
    """The role a turn asks for ("" = her router decides). While a Factory run works on the GPU, a role that would load another
    model there is refused, and her router is held to her fast role when that one runs on the CPU."""
    from bot.localchat import factory

    role = str(model).removeprefix(PREFIX)
    role = "" if role == "auto" else role
    if not factory.busy_models():
        return role
    by_role = {r["id"].removeprefix(PREFIX): r for r in rows()}
    pick = by_role.get(role or "fast")
    if pick is not None and (pick["loaded"] or pick["runs_on"] == "cpu"):
        return role or "fast"
    raise RuntimeError("a Factory run is using the GPU, and Misty's model would need it: pick the model the run uses, or wait for "
                       "the run to finish")


def tools_for(listed: dict) -> Optional[list[str]]:
    """The tools to hold a turn to, from her misty.tools.list ([]: none at all). None leaves the choice to her, which is best (she
    offers tools only when a question needs them, and all of them at once do not fit a small context): safe while every tool that
    changes something waits for an approval, since a turn here refuses those."""
    tools = listed.get("tools") or []
    if tools and all(t.get("policy") in ("ask", "deny") for t in tools if t.get("class") not in HARMLESS):
        return None
    return [t["name"] for t in tools if t.get("class") == "read" and t.get("name") in READING]


def _sources(citations: Any) -> str:
    lines = []
    for c in citations if isinstance(citations, list) else []:
        span = f", lines {c['start_line']}-{c['end_line']}" if c.get("start_line") and c.get("end_line") else ""
        lines.append(f"- [{c.get('n')}] {c.get('source')}{span}")
    return "\n\nSources:\n" + "\n".join(lines) if lines else ""


async def run(sid: str, turn_id: str, text: str, model: str, *, cwd: Optional[str],
              notify: Callable[[Any], Awaitable[None]]) -> tuple[str, int, dict]:
    """(reply, tokens, meta) of one turn of hers. Raises when it failed; cancelling the task cancels her run."""
    from bot.agent_runtime import estop
    from bot.agent_runtime.transports.base import StreamEvent
    from bot.modelmistress import client
    from bot.modelmistress.client import MMError

    estop.check()

    async def call(op: str, args: dict, timeout: float = 60.0) -> Any:
        return await asyncio.to_thread(client.call, op, args, timeout=timeout)

    role = await asyncio.to_thread(role_for, model)
    listed = await call("misty.tools.list", {})
    held = tools_for(listed)
    args: dict[str, Any] = {"approvals": "deny", **({} if held is None else {"tools": held} if held else {"no_tools": True})}
    if role:
        args["role"] = role
    if cwd:
        args["cwd"] = cwd
    session = hub_session(sid)

    def ask(fresh: bool) -> dict:
        from bot.localchat import links

        brief = [b for b in [links.pending_context(sid)] if b] if fresh else []      # a fork / task starts with its parent's context
        prompt = "\n\n---\n\n".join([*brief, *heads(sid, turn_id, for_misty=True, fresh=fresh), text])
        return {**args, "input": prompt, **({"new_session": True} if fresh else {"session": session})}

    try:
        started = await call("misty.run.start", ask(not session))
    except MMError as e:
        if not session or e.code != "not_found":
            raise
        started = await call("misty.run.start", ask(True))       # her side of the conversation was deleted: begin again
    run_id, final, at = started["run"], {}, 0
    try:
        while True:
            got = await call("misty.run.get", {"run": run_id, "from": at, "wait_ms": WAIT_MS})
            for e in got.get("events") or []:
                kind = e.get("type")
                if kind == "token":
                    await notify(StreamEvent("text", str(e.get("text") or "")))
                elif kind == "escalate":                       # a weak answer: a bigger model of hers starts over
                    await notify(StreamEvent("reset", ""))
                elif kind == "tool":
                    await notify(StreamEvent("tool_start", str(e.get("name") or "")))
                    await notify(StreamEvent("tool_end", str(e.get("name") or "")))
                elif kind == "final":
                    final = e
            at = got.get("next", at)
            if got.get("done"):
                break
            await asyncio.sleep(0.03)                          # her words come one by one: gather a few per call
    except BaseException:                                      # a stop, a shutdown, a hub that went away: never leave her working
        try:
            await asyncio.shield(call("misty.run.cancel", {"run": run_id}, 10.0))
        except (Exception, asyncio.CancelledError):  # noqa: BLE001 - the reason the turn ended is what matters
            logger.debug("could not cancel Misty's run %s", run_id, exc_info=True)
        raise
    if final.get("status") != "done":
        raise RuntimeError(f"Misty could not answer: {final.get('error') or final.get('status') or 'the run ended without an answer'}")
    reply = str(final.get("text") or "").strip() + _sources(final.get("citations"))
    tokens = int((final.get("usage") or {}).get("completion_tokens") or 0)
    return reply, tokens, {"misty": {"session": final.get("session") or started.get("session") or "", "role": final.get("role") or role,
                                     "run": run_id}}


__all__ = ["AUTO", "GROUP", "PREFIX", "answered", "build_rows", "forget", "forget_conversations", "heads", "hub_session", "hub_sessions", "is_misty", "missed", "role_for", "rows", "run", "tools_for"]
