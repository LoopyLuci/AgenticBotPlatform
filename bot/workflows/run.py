"""Carrying workflows out.

Every change of a step is written down before and after it happens, so a run goes on after a restart: waits keep their time, a question
stays a question, and what was finished is not done again. A step that was at work when ABP stopped is different: a bot may already
have done what it was asked. Such a step is marked failed, saying so, and "Go on" does it again only when the owner asks.

A bot's turn is an ordinary one (the same engine as a scheduled command): its tools, permission rules, approvals and traces all apply.
When the text given to a step contains the result of a step that read untrusted content, that step's conversation starts out marked as
having read it, so permissions.py keeps asking before changes. Bots that do not run on ABP's own agent count as having read some,
because ABP cannot see what they read.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Optional

from bot.workflows import spec as sp
from bot.workflows import store
from bot.workflows.spec import WorkflowError

logger = logging.getLogger("bot.workflows")

TICK_S = 5.0
_BOOT = time.time()              # a step at work since before this was started by an ABP that is gone
_at_work: dict[tuple[str, str], asyncio.Task] = {}


# ---- what the owner does ----------------------------------------------------------------------------------------------------------
async def start(wid: int, text: str = "", by: str = "you") -> str:
    w = await asyncio.to_thread(store.get, wid)
    rid = await asyncio.to_thread(store.new_run, w, text, by)
    await advance(rid)
    return rid


async def stop(rid: str) -> None:
    r = await asyncio.to_thread(store.run, rid)
    if r["status"] not in store.LIVE:
        return
    await asyncio.to_thread(store.set_run, rid, "stopped")
    tasks = [t for (run_id, _), t in _at_work.items() if run_id == rid]
    for t in tasks:
        t.cancel()
    if tasks:
        await asyncio.wait(tasks, timeout=30)
    for sid in r["steps"]:                        # one stopped before its first moment never got to say so itself
        await asyncio.to_thread(store.move, rid, sid, "running", "failed", error="Stopped while it was at work.")


async def decide(rid: str, sid: str, yes: bool) -> None:
    """The owner's answer to an "Ask me first" step."""
    r = await asyncio.to_thread(store.run, rid)
    step = next((s for s in r["spec"]["steps"] if s["id"] == sid), None)
    if step is None or step["kind"] != "approve" or r["status"] not in store.LIVE or not await asyncio.to_thread(
            store.move, rid, sid, "waiting", "done", outcome="yes" if yes else "no"):
        raise WorkflowError("This step is not waiting for an answer any more")
    await advance(rid)


async def go_on(rid: str) -> None:
    """Take up a run that failed or was stopped: its failed steps are done again, the finished ones are not."""
    r = await asyncio.to_thread(store.run, rid)
    if r["status"] not in ("failed", "stopped"):
        raise WorkflowError("Only a run that failed or was stopped can go on")
    await asyncio.to_thread(store.reset_failed, rid)
    await asyncio.to_thread(store.set_run, rid, "running")
    await advance(rid)


# ---- what happens next ---------------------------------------------------------------------------------------------------------------
async def advance(rid: str) -> None:
    """Start every step whose turn it is and settle the run's own status. Safe to call at any time, from several places at once."""
    from bot import tasks

    for sid in await asyncio.to_thread(_claim, rid):
        task = tasks.spawn(_work(rid, sid), name=f"workflow {rid} {sid}")
        _at_work[rid, sid] = task
        task.add_done_callback(lambda t, key=(rid, sid): _at_work.pop(key, None) if _at_work.get(key) is t else None)


def _claim(rid: str) -> list[str]:
    try:
        r = store.run(rid)
    except KeyError:
        return []
    if r["status"] not in store.LIVE:
        return []
    steps = {s["id"]: s for s in r["spec"]["steps"]}
    mine = []
    if not any(s["status"] == "failed" for s in r["steps"].values()):     # what is at work may finish; nothing new starts
        start_now, skip = sp.next_steps(r["spec"]["steps"], r["steps"])
        for sid in skip:
            store.move(rid, sid, "pending", "skipped")
        for sid in start_now:
            s = steps[sid]
            if s["kind"] == "wait":
                store.move(rid, sid, "pending", "waiting", wake_at=time.time() + s["minutes"] * 60)
            elif s["kind"] == "approve":
                store.move(rid, sid, "pending", "waiting", output=sp.fill(s["text"], _values(r)))
            elif store.move(rid, sid, "pending", "running", tries=r["steps"][sid]["tries"] + 1):
                mine.append(sid)
        r = store.run(rid)
    now = [s["status"] for s in r["steps"].values()]
    status = ("running" if "running" in now else "failed" if "failed" in now else "waiting" if "waiting" in now else
              "running" if "pending" in now else "done")
    if status != r["status"] and r["status"] in store.LIVE:
        store.set_run(rid, status)
    return mine


def _values(r: dict) -> dict[str, str]:
    return {"input": r["input"], **{sid: s["outcome"] or "" if k in ("check", "approve") else s["output"]
                                    for sid, s in r["steps"].items() for k in [_kind(r, sid)]}}


def _kind(r: dict, sid: str) -> str:
    return next(s["kind"] for s in r["spec"]["steps"] if s["id"] == sid)


# ---- one step ---------------------------------------------------------------------------------------------------------------------------
async def _work(rid: str, sid: str) -> None:
    try:
        r = await asyncio.to_thread(store.run, rid)
        s = next(x for x in r["spec"]["steps"] if x["id"] == sid)
        text = sp.fill(s["text"], _values(r))
        untrusted = any(r["steps"][x]["untrusted"] for x in sp.refs(s["text"]) if x in r["steps"])
        end: dict[str, Any] = {"untrusted": int(untrusted)}
        if s["kind"] == "check":
            end = {"outcome": sp.check(s, text), "output": text[:sp.MAX_RESULT]}      # later steps get only the yes or no
        elif s["kind"] == "send":
            await _send(s, text)
            end["output"] = text[:sp.MAX_RESULT]
        else:
            said, unsure = await ask(s["bot"], text, f"workflow-{rid}-{sid}-{r['steps'][sid]['tries']}", untrusted)
            end = {"output": said[:sp.MAX_RESULT], "untrusted": int(unsure)}
        await asyncio.to_thread(store.move, rid, sid, "running", "done", **end)
    except asyncio.CancelledError:
        await asyncio.to_thread(store.move, rid, sid, "running", "failed", error="Stopped while it was at work.")
        raise
    except Exception as exc:  # noqa: BLE001 - shown with the step, and logged; the other runs go on
        if not isinstance(exc, WorkflowError):
            logger.warning("workflow %s: step %s failed", rid, sid, exc_info=True)
        await asyncio.to_thread(store.move, rid, sid, "running", "failed", error=(str(exc) or type(exc).__name__)[:1000])
    await advance(rid)


async def _send(s: dict, text: str) -> None:
    from bot import outbox
    from bot.agent_runtime import estop

    if await asyncio.to_thread(estop.is_engaged):
        raise WorkflowError("The emergency stop is on, so nothing was sent")
    if not text.strip():
        raise WorkflowError("There was nothing to send: the text came out empty")
    try:
        await outbox.send_message(s["bot"], s["chat"], text)
    except RuntimeError as exc:
        raise WorkflowError(str(exc)) from exc


async def ask(bot: int, text: str, session: str, untrusted: bool) -> tuple[str, bool]:
    """(the bot's answer, whether it may contain something untrusted). A fresh conversation each time."""
    from bot import bot_instances, db
    from bot.agent_runtime import engine, estop, taint
    from bot.router import router

    if await asyncio.to_thread(estop.is_engaged):
        raise WorkflowError("The emergency stop is on, so the bot was not asked")
    if await asyncio.to_thread(bot_instances.get_instance, bot) is None:
        raise WorkflowError("That bot no longer exists; choose another one for this step")
    own = (await asyncio.to_thread(router.resolve_chain, "scheduled", None, bot))[0] == "native_agent"
    if untrusted:
        taint.mark(session, "an earlier step of the workflow")
    ended: asyncio.Future = asyncio.get_running_loop().create_future()

    async def on_result(outcome: str, result: Any) -> None:
        if not ended.done():
            ended.set_result((outcome, result))
    try:
        await engine.run_turn(text, action_type="scheduled", user_id=0, instance_id=bot, chat_id=session, background=True, on_result=on_result,
                              context={"desktop_session_key": session} if own else None)
        outcome, result = await ended
    except asyncio.CancelledError:
        await engine.stop(bot, session)
        raise
    if outcome == "stopped":
        raise WorkflowError("The bot was stopped while it was at work")
    if outcome != "ran":
        raise WorkflowError(str(result) or "The bot could not answer")
    seen = own and bool(await asyncio.to_thread(db.list_agent_messages, session))     # it was ABP's own agent, not one it fell back to
    unsure = taint.is_tainted(session) if seen else True
    taint.clear(session)
    return result.text or "", unsure


# ---- the clock --------------------------------------------------------------------------------------------------------------------------
def _name_cut_off() -> None:
    for rid, sid in store.cut_off(_BOOT):
        store.move(rid, sid, "running", "failed", error="ABP stopped while this step was at work, so it may or may not have done its job. Go on does it again.")


async def tick(now: Optional[float] = None) -> None:
    now = now or time.time()
    for rid, sid in await asyncio.to_thread(store.due_waits, now):
        if await asyncio.to_thread(store.move, rid, sid, "waiting", "done"):
            await advance(rid)
    from bot.agent_runtime import estop

    for w in await asyncio.to_thread(store.take_due, now):
        if await asyncio.to_thread(estop.is_engaged):
            logger.info("workflow %s: not started, the emergency stop is on", w["name"])
        elif await asyncio.to_thread(store.live_runs, w["id"]):
            logger.info("workflow %s: not started, its last run is still under way", w["name"])
        else:
            await advance(await asyncio.to_thread(store.new_run, w, w["every_input"], "its schedule"))


async def recover() -> None:
    """After a start: name what was cut off, and let every other run go on."""
    await asyncio.to_thread(_name_cut_off)
    for rid in await asyncio.to_thread(store.live_runs):
        await advance(rid)


async def run_forever(stop_event: asyncio.Event) -> None:
    first = True
    while not stop_event.is_set():
        try:
            if first:
                await recover()
                first = False
            await tick()
        except Exception:  # noqa: BLE001 - the next tick tries again
            logger.exception("workflow tick failed")
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=TICK_S)
        except asyncio.TimeoutError:
            pass
