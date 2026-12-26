"""Workflows (bot/workflows): what may be drawn, what happens next, carrying it out, a restart in the middle, and the routes."""
from __future__ import annotations

import asyncio
import time

import httpx
import pytest

from bot import outbox
from bot.agent_runtime import taint
from bot.backends.base import BackendResult
from bot.workflows import run, spec, store
from bot.workflows.spec import WorkflowError

HEAD = {"X-Dashboard-Token": "test-token"}


def step(sid, kind="check", after=(), **kw):
    own = {"check": {"text": "{{input}}", "op": "contains", "value": "go"}, "ask": {"bot": 1, "text": "Do {{input}}"}, "approve": {"text": "Sure?"},
           "wait": {"minutes": 10}, "send": {"bot": 1, "chat": "42", "text": "Hi"}}[kind]
    ways = [{"step": a} if isinstance(a, str) else {"step": a[0], "when": a[1]} for a in after]
    return {"id": sid, "name": sid.upper(), "kind": kind, "after": ways, **own, **kw}


def flow(*steps, **kw):
    return store.save({"name": "Flow", "spec": {"steps": list(steps)}, **kw})


@pytest.fixture
def bots(temp_db, monkeypatch):
    """The bots: `say` maps a prompt to an answer, an exception, or a coroutine function."""
    from bot import bot_instances
    from bot.router import router

    class Bots:
        say: dict = {}
        asked: list = []
        sent: list = []
        backend = "cli"
    b = Bots()
    b.say, b.asked, b.sent = {}, [], []

    async def ask(prompt, **kw):
        b.asked.append((prompt, kw))
        a = b.say.get(prompt, f"did {prompt}")
        if callable(a):
            a = await a(kw)
        if isinstance(a, BaseException):
            raise a
        return BackendResult(text=a)

    async def send(bot, chat, text, thread_id=None):
        b.sent.append((bot, chat, text))
    monkeypatch.setattr(router, "ask", ask)
    monkeypatch.setattr(router, "resolve_chain", lambda *a, **k: [b.backend])
    monkeypatch.setattr(bot_instances, "get_instance", lambda i: {"id": i, "name": f"bot {i}"} if i < 9 else None)
    monkeypatch.setattr(outbox, "send_message", send)
    run._at_work.clear()
    return b


async def settled(rid, *, until=("done", "failed", "stopped", "waiting"), seconds=60):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        r = await asyncio.to_thread(store.run, rid)
        if r["status"] in until and not any(k[0] == rid for k in run._at_work):
            return r
        await asyncio.sleep(0.01)
    raise AssertionError(f"still {r['status']}: { {k: v['status'] for k, v in r['steps'].items()} }")


def states(r):
    return {k: v["status"] for k, v in r["steps"].items()}


# ---- what may be drawn ------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("steps, says", [
    ([], "Add a step"), ([step("a"), step("a")], "same id"), ([step("a", after=["b"]), step("b", after=["a"])], "circle"),
    ([step("a", after=["zz"])], "not there"), ([step("a", kind="wait"), step("b", after=[("a", "yes")])], "gives none"),
    ([step("a", "ask"), step("b", "ask", text="Use {{a}}")], "does not come before"), ([step("a", "ask", text="{{nope}}")], "not a step"),
    ([step("a", "ask", bot="1")], "Choose a bot"), ([step("a", "ask", text=" ")], "nothing in its text"), ([step("a", "send", chat="")], "needs the chat"),
    ([step("a", op="more", value="many")], "give it one"), ([step("a", value="")], "nothing to compare"), ([step("a", "wait", minutes=0)], "between 1 minute"),
    ([step("a") | {"kind": "shell"}], "does not know"), ([step("input")], "usable id"), ([step("a", name=" ")], "needs a name"),
])
def test_a_workflow_that_could_not_run_is_refused_with_the_reason(steps, says):
    with pytest.raises(WorkflowError, match=says):
        spec.clean({"steps": steps})


def test_unknown_fields_are_dropped():
    s = spec.clean({"steps": [step("a", evil="x", x=1e9, y="no")], "other": 1})
    assert set(s) == {"steps"} and "evil" not in s["steps"][0] and (s["steps"][0]["x"], s["steps"][0]["y"]) == (5000, 0)


def test_checks():
    def c(op, value, text):
        return spec.check({"op": op, "value": value}, text)
    assert [c("contains", "Yes", "oh YES!"), c("not_contains", "no", "yes"), c("is", "OK", " ok\n"), c("empty", "", "  "), c("empty", "", "x")] == ["yes", "yes", "yes", "yes", "no"]
    assert [c("more", "5", "1,250.5"), c("less", "5", "$ 3"), c("more", "5", "5 %")] == ["yes", "yes", "no"]
    with pytest.raises(WorkflowError, match="is not a number"):
        c("more", "5", "about 7")


def test_what_is_put_in_is_not_looked_through_again():
    assert spec.fill("{{a}} {{ b }} {{gone}}.", {"a": "{{b}}", "b": "B"}) == "{{b}} B ."


# ---- carrying it out --------------------------------------------------------------------------------------------------------
def test_only_the_way_that_was_chosen_is_followed(bots):
    w = flow(step("a"), step("yes1", "ask", [("a", "yes")]), step("no1", "ask", [("a", "no")]), step("no2", "ask", ["no1"]),
             step("end", "send", ["yes1", "no2"], text="{{yes1}}|{{no2}}"))

    async def go(text):
        return await settled(await run.start(w["id"], text))
    r = asyncio.run(go("go now"))
    assert r["status"] == "done" and states(r) == {"a": "done", "yes1": "done", "no1": "skipped", "no2": "skipped", "end": "done"}
    assert bots.sent == [(1, "42", "did Do go now|")]
    r = asyncio.run(go("wait"))
    assert states(r)["yes1"] == "skipped" and states(r)["no2"] == "done" and bots.sent[-1][2] == "|did Do wait"


def test_steps_that_wait_for_nothing_work_at_the_same_time(bots):
    async def go():
        both = asyncio.Event()
        n = 0

        async def meet(kw):
            nonlocal n
            n += 1
            if n == 2:
                both.set()
            await asyncio.wait_for(both.wait(), 60)
            return "met"
        bots.say = {"A": meet, "B": meet}
        w = flow(step("a", "ask", text="A"), step("b", "ask", text="B"), step("c", "ask", ["a", "b"], text="{{a}} {{b}}"))
        return await settled(await run.start(w["id"]))
    r = asyncio.run(go())
    assert r["status"] == "done" and [p for p, _ in bots.asked][-1] == "met met"


def test_a_failure_holds_up_what_follows_and_go_on_does_only_the_rest(bots):
    bots.say = {"B": RuntimeError("no credit")}
    w = flow(step("a", "ask", text="A"), step("b", "ask", ["a"], text="B"), step("c", "ask", ["b"], text="C {{b}}"))

    async def go():
        rid = await run.start(w["id"])
        r = await settled(rid)
        assert (r["status"], r["steps"]["b"]["error"]) == ("failed", "no credit") and states(r)["c"] == "pending" and r["finished_at"]
        bots.say = {"B": "fine"}
        await run.go_on(rid)
        return await settled(rid)
    r = asyncio.run(go())
    assert r["status"] == "done" and [p for p, _ in bots.asked] == ["A", "B", "B", "C fine"]
    with pytest.raises(WorkflowError, match="Only a run"):
        asyncio.run(run.go_on(r["id"]))


def test_a_question_waits_for_the_owner_and_is_answered_once(bots):
    w = flow(step("a", "ask", text="Draft"), step("q", "approve", ["a"], text="Send this?\n{{a}}"), step("s", "send", [("q", "yes")], text="{{a}}"))

    async def go(yes):
        rid = await run.start(w["id"])
        r = await settled(rid)
        assert r["status"] == "waiting" and r["steps"]["q"]["output"] == "Send this?\ndid Draft" and store.listing()[0]["asking"] == 1
        await run.decide(rid, "q", yes)
        with pytest.raises(WorkflowError, match="not waiting"):
            await run.decide(rid, "q", True)
        return await settled(rid, until=("done",))
    assert states(asyncio.run(go(False)))["s"] == "skipped" and bots.sent == []
    assert states(asyncio.run(go(True)))["s"] == "done" and bots.sent == [(1, "42", "did Draft")]


def test_a_wait_keeps_its_time_and_a_stopped_run_does_not_wake(bots):
    w = flow(step("w", "wait"), step("a", "ask", ["w"], text="A"))

    async def go():
        rid = await run.start(w["id"])
        await run.tick(time.time() + 9 * 60)
        assert (await settled(rid))["status"] == "waiting" and bots.asked == []
        await run.stop(rid)
        await run.tick(time.time() + 11 * 60)
        assert (await settled(rid))["status"] == "stopped" and bots.asked == []
        await run.go_on(rid)
        await run.tick(time.time() + 11 * 60)
        return await settled(rid, until=("done",))
    assert states(asyncio.run(go())) == {"w": "done", "a": "done"}


def test_a_stop_reaches_the_bot_even_before_it_began(bots):
    async def go():
        begun = asyncio.Event()
        cancelled = []

        async def forever(kw):
            begun.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                cancelled.append(kw["chat_id"])
                raise
        bots.say = {"A": forever}
        w = flow(step("a", "ask", text="A"))
        rid = await run.start(w["id"])
        await asyncio.wait_for(begun.wait(), 60)
        await run.stop(rid)
        await asyncio.sleep(0.05)
        first, at_once = await settled(rid), await run.start(w["id"])
        await run.stop(at_once)
        return first, await settled(at_once), cancelled
    first, at_once, cancelled = asyncio.run(go())
    assert first["status"] == at_once["status"] == "stopped" and states(first) == states(at_once) == {"a": "failed"} and cancelled


def test_after_a_restart_finished_steps_stay_finished_and_a_cut_off_one_is_named(bots, monkeypatch):
    w = flow(step("a", "ask", text="A"), step("b", "ask", ["a"], text="B"))
    rid, other = store.new_run(w, "", "you"), store.new_run(w, "", "you")
    store.move(rid, "a", "pending", "running")                   # at work when ABP was ended
    store.move(other, "a", "pending", "running")
    store.move(other, "a", "running", "done", output="kept")     # ended between two steps
    monkeypatch.setattr(run, "_BOOT", time.time() + 1)

    async def go():
        await run.recover()
        return await settled(rid), await settled(other)
    cut, fine = asyncio.run(go())
    assert cut["status"] == "failed" and "may or may not" in cut["steps"]["a"]["error"]
    assert fine["status"] == "done" and fine["steps"]["a"]["output"] == "kept" and [p for p, _ in bots.asked] == ["B"]


def test_a_schedule_starts_one_run_at_a_time_and_misses_are_not_made_up(bots):
    w = flow(step("q", "approve", text="{{input}}?"), every_minutes=10, every_input="Tea")
    now = time.time()

    async def go():
        await run.tick(now + 60)
        assert store.runs(w["id"]) == []
        await run.tick(now + 3600)
        await run.tick(now + 3601)
        (first,) = store.runs(w["id"])
        assert first["started_by"] == "its schedule" and store.run(first["id"])["steps"]["q"]["output"] == "Tea?"
        await run.tick(now + 7200)
        assert len(store.runs(w["id"])) == 1                     # the first one still waits
        await run.decide(first["id"], "q", True)
        await run.tick(now + 10800)
        assert len(store.runs(w["id"])) == 2
    asyncio.run(go())


def test_what_read_untrusted_content_stays_marked_in_the_next_conversation(bots, monkeypatch):
    from bot import db

    bots.backend = "native_agent"
    marked = {}

    async def reads_the_web(kw):
        key = kw["context"]["desktop_session_key"]
        db.append_agent_message(key, "user", "x")
        taint.mark(key, "web_fetch")
        return "from the web"

    async def looks(kw):
        key = kw["context"]["desktop_session_key"]
        db.append_agent_message(key, "user", "x")
        marked[kw["route"] if "route" in kw else len(marked)] = taint.is_tainted(key)
        return "ok"
    bots.say = {"Read": reads_the_web, "Use from the web": looks, "Alone": looks, "Then ok": looks}
    w = flow(step("r", "ask", text="Read"), step("u", "ask", ["r"], text="Use {{r}}"), step("n", "ask", ["u"], text="Alone"), step("t", "ask", ["n"], text="Then {{n}}"))

    async def go():
        return await settled(await run.start(w["id"]))
    r = asyncio.run(go())
    assert r["status"] == "done" and marked == {0: True, 1: False, 2: False}
    assert [r["steps"][s]["untrusted"] for s in "runt"] == [1, 1, 0, 0]
    bots.backend = "cli"                                         # ABP cannot see what another program read
    bots.say = {}
    r = asyncio.run(go())
    assert r["steps"]["n"]["untrusted"] == 1 and all((kw["context"] or {}) == {} or "desktop_session_key" not in kw["context"] for _, kw in bots.asked[-4:])


def test_the_emergency_stop_holds_workflows(bots, monkeypatch):
    from bot.agent_runtime import estop

    w = flow(step("a", "ask", text="A"), step("s", "send"), every_minutes=5)
    monkeypatch.setattr(estop, "is_engaged", lambda: True)

    async def go():
        await run.tick(time.time() + 3600)
        assert store.runs(w["id"]) == []
        return await settled(await run.start(w["id"]))
    r = asyncio.run(go())
    assert r["status"] == "failed" and bots.asked == [] and bots.sent == []


def test_both_uis_have_the_same_page():
    from pathlib import Path

    root = Path(__file__).resolve().parent.parent
    a, b = (root / p / "workflows-panel.js" for p in ("bot/dashboard/static", "desktop-app/ui"))
    assert a.read_bytes() == b.read_bytes()


# ---- keeping them ----------------------------------------------------------------------------------------------------------
def test_a_run_keeps_the_workflow_as_it_was_and_old_runs_go(bots, monkeypatch):
    monkeypatch.setattr(store, "KEEP_RUNS", 3)
    w = flow(step("a"))
    rid = store.new_run(w, "", "you")
    changed = store.save({"name": "Other", "spec": {"steps": [step("b")]}}, w["id"])
    assert list(store.run(rid)["spec"]["steps"][0]["id"]) == ["a"] and changed["name"] == "Other"
    with pytest.raises(WorkflowError, match="under way"):
        store.delete(w["id"])
    store.set_run(rid, "done")
    for _ in range(5):
        store.set_run(store.new_run(changed, "", "you"), "done")
    assert len(store.runs(w["id"])) == 3
    store.delete(w["id"])
    assert store.listing() == [] and store._all("SELECT * FROM workflow_steps") == []


def test_the_routes(bots, monkeypatch):
    monkeypatch.setenv("DASHBOARD_TOKEN", "test-token")
    from bot.dashboard.server import build_app

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=build_app()), base_url="http://127.0.0.1", headers=HEAD, timeout=120) as c:
            W, R = "/api/workflows", "/api/workflow-runs"
            assert (await c.get(W, headers={"X-Dashboard-Token": "no"})).status_code == 401
            bad = await c.post(W, json={"name": "F", "spec": {"steps": []}})
            assert bad.status_code == 400 and bad.json()["detail"] == "Add a step first"
            body = {"name": "F", "spec": {"steps": [step("q", "approve", text="{{input}}?")]}}
            wid = (await c.post(W, json=body)).json()["id"]
            assert (await c.post(W, json=body | {"name": "f"})).status_code == 400            # the name is taken
            assert (await c.put(f"{W}/{wid}", json=body | {"every_minutes": 1})).status_code == 400
            assert (await c.put(f"{W}/{wid}", json=body | {"every_minutes": 60})).json()["next_at"] > time.time()
            rid = (await c.post(f"{W}/{wid}/run", json={"input": "Go"})).json()["run"]
            assert (await c.get(W)).json()["workflows"][0]["asking"] == 1
            assert (await c.delete(f"{W}/{wid}")).status_code == 400
            assert (await c.post(f"{R}/{rid}/steps/q/answer", json={"yes": "yes"})).status_code == 400
            assert (await c.post(f"{R}/{rid}/steps/q/answer", json={"yes": True})).json()["status"] == "done"
            assert (await c.post(f"{R}/{rid}/go-on")).status_code == 400
            assert [r["id"] for r in (await c.get(f"{W}/{wid}/runs")).json()["runs"]] == [rid]
            assert (await c.delete(f"{W}/{wid}")).status_code == 200
            for path in (f"{W}/{wid}", f"{W}/{wid}/runs", f"{R}/{rid}"):
                assert (await c.get(path)).status_code == 404
    asyncio.run(go())
