"""Misty in Local Chat: her picker rows, one turn of hers through the hub's run operations, /misty for one question, and the
conversation carried between her and ABP's own agent."""
from __future__ import annotations

import asyncio
import threading

import pytest

from bot.backends.base import BackendResult
from bot.localchat import catalog, chat, factory, misty_turn, store
from bot.modelmistress import client
from bot.modelmistress.client import MMError
from localchat_turns import finished

STATUS = {"ready": True, "next": [], "rag": {"collections": [{"collection": "default", "sources": 171, "chunks": 9}]}, "roster": [
    {"role": "fast", "status": "ready", "model": "small-q4", "loaded": False, "hardware": {"runs_on": "cpu", "label": "Small 4b on CPU"}},
    {"role": "main", "status": "missing", "model": None, "hardware": None},
    {"role": "deep", "status": "ready", "model": "big-moe", "loaded": False, "hardware": {"runs_on": "gpu", "label": "Big 35B on GPU"}},
    {"role": "embed", "status": "ready", "model": "embedder", "hardware": {"runs_on": "cpu"}}]}
CODER = "someone/Coder-GGUF:Coder-Q4"


class Hub:
    """The hub's misty.* operations as docs/misty/API.md (ModelMistress) describes them."""

    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.status = STATUS
        self.events = [{"type": "route", "role": "fast"}, {"type": "tool", "name": "rag_search", "status": "ok"},
                       {"type": "token", "text": "It is "}, {"type": "token", "text": "14 March."}]
        self.final = {"type": "final", "status": "done", "text": "It is 14 March.", "role": "fast", "session": "h1", "error": None,
                      "usage": {"completion_tokens": 7}, "citations": [{"n": 1, "source": "notes/release.md", "start_line": 3, "end_line": 9}]}
        self.policy = {"read": "auto", "write": "ask", "exec": "deny", "learn": "auto"}
        self.tools = None
        self.gone: set[str] = set()
        self.hang = threading.Event()
        self.hang.set()

    def __call__(self, op, args=None, **k):
        args = args or {}
        self.calls.append((op, args))
        if op == "misty.status":
            return self.status
        if op == "misty.tools.list":
            names = {"fs_read": "read", "rag_search": "read", "devplat_repos": "read", "fs_write": "write", "shell_run": "exec",
                     "remember": "learn"}
            return {"tools": self.tools if self.tools is not None else [{"name": n, "class": c, "policy": self.policy[c]} for n, c in names.items()]}
        if op == "misty.run.start":
            if args.get("session") in self.gone:
                raise MMError("no such session", 404, "not_found")
            return {"run": "r1", "session": args.get("session") or "h1"}
        if op == "misty.run.get":
            if not self.hang.is_set():
                self.hang.wait(0.05)
                return {"events": [], "next": args["from"], "done": False}
            events = [*self.events, self.final]
            return {"events": events[args["from"]:args["from"] + 2], "next": min(len(events), args["from"] + 2),
                    "done": args["from"] + 2 >= len(events)}
        if op == "misty.session.delete":
            if args["session"] in self.gone:
                raise MMError("no such session", 404, "not_found")
            self.gone.add(args["session"])
            return {"deleted": True}
        if op == "misty.run.cancel":
            return {"cancelled": True}
        raise MMError(f"no operation {op}", 404, "not_found")

    def sent(self, op):
        return [a for o, a in self.calls if o == op]


@pytest.fixture
def hub(temp_db, monkeypatch):
    h = Hub()
    misty_turn.forget()
    monkeypatch.setattr(client, "call", h)
    monkeypatch.setattr(client, "find", lambda *a, **k: object())
    yield h
    misty_turn.forget()


@pytest.fixture
def agent(monkeypatch):
    from bot.router import router

    prompts = []

    async def ask(prompt, **kw):
        prompts.append(prompt)
        return BackendResult(text="From ABP's agent.", tokens=5)

    monkeypatch.setattr(router, "ask", ask)
    monkeypatch.setattr(catalog, "get", lambda **k: {"device": "cpu", "models": []})
    return prompts


def _turn(sid, text, frames=None, **kw):
    async def broadcast(f):
        if frames is not None:
            frames.append(f)

    async def go():
        out = await chat.send(sid, text, broadcast, **kw)
        await finished(chat._running[sid])
        return out
    return asyncio.run(go())


# ---- the picker ----------------------------------------------------------------------------------------------------------------
def test_the_picker_offers_misty_and_her_ready_roles_first(hub):
    rows = misty_turn.rows()
    assert [r["id"] for r in rows] == ["misty/auto", "misty/fast", "misty/deep"]        # main has no model, embed is not for chat
    assert [r["runs_on"] for r in rows] == ["auto", "cpu", "gpu"] and {r["group"] for r in rows} == {"misty"}
    assert "171 file(s)" in str(rows[0]["strengths"])
    doc = catalog.with_misty({"models": [{"id": "x", "kind": "chat", "group": "gpu"}], "groups": ["gpu"]}, rows)
    assert doc["groups"] == ["misty", "gpu"] and doc["models"][-1]["id"] == "x"
    assert catalog.with_misty({"models": []}, []) == {"models": []}


def test_misty_without_a_model_says_what_to_do_and_an_older_hub_does_not_offer_her(hub, monkeypatch):
    [row] = misty_turn.build_rows({"roster": [{"role": "fast", "status": "missing"}], "next": ["install Bonsai"]})
    assert row["runs_on"] == "none" and "install Bonsai" in row["warnings"][0]          # "none": the picker shows no Use button
    monkeypatch.setattr(client, "call", lambda *a, **k: (_ for _ in ()).throw(MMError("no operation misty.status", 404, "not_found")))
    assert misty_turn.rows(refresh=True) == []


# ---- a turn --------------------------------------------------------------------------------------------------------------------
def test_a_turn_streams_her_words_keeps_her_sources_and_continues_her_conversation(hub, tmp_path):
    s = store.create(model="misty/auto", mode="chat", workspace=str(tmp_path))
    frames = []
    assert _turn(s["id"], "When is the release?", frames)["model"] == "misty/auto"
    start = hub.sent("misty.run.start")[0]
    assert start["input"] == "When is the release?" and start["new_session"] is True and "role" not in start
    assert start["cwd"] == str(tmp_path)
    stream = [f for f in frames if f.get("type") == "chat_stream"]
    assert "".join(f["text"] for f in stream if f["kind"] == "text_delta") == "It is 14 March."
    assert [f["tool"] for f in stream if f["kind"] == "tool_start"] == ["rag_search"]
    reply = store.messages(s["id"])[-1]
    assert reply["role"] == "assistant" and reply["tokens"] == 7 and reply["model"] == "misty/auto"
    assert reply["text"].startswith("It is 14 March.") and "[1] notes/release.md, lines 3-9" in reply["text"]
    _turn(s["id"], "And the next one?")
    again = hub.sent("misty.run.start")[1]
    assert again["session"] == "h1" and "new_session" not in again and again["input"] == "And the next one?"


def test_she_never_changes_anything_whatever_her_own_settings_allow(hub):
    s = store.create(model="misty/deep", mode="build")
    _turn(s["id"], "change the file")
    start = hub.sent("misty.run.start")[0]
    # her writes wait for an approval, which is refused here, so she may choose her tools (all of them overflow a small context)
    assert start["approvals"] == "deny" and start["role"] == "deep" and "tools" not in start and "no_tools" not in start
    for loose in ({"write": "auto"}, {"exec": "auto"}, {"write": "something new"}):
        hub.policy = {"read": "auto", "write": "ask", "exec": "deny", "learn": "auto", **loose}
        _turn(s["id"], "change the file")
        assert hub.sent("misty.run.start")[-1]["tools"] == ["fs_read", "rag_search"], loose
    loose = {"name": "fs_write", "class": "write", "policy": "auto"}
    for hub.tools in ([loose], [{**loose, "class": "a new class"}], []):                # no reading tool to hold her to: none at all
        _turn(s["id"], "change the file")
        start = hub.sent("misty.run.start")[-1]
        assert start["no_tools"] is True and "tools" not in start


def test_a_stop_stops_her_run_in_the_hub(hub):
    s = store.create(model="misty/auto", mode="chat")
    hub.hang.clear()

    async def go():
        async def broadcast(f): ...
        await chat.send(s["id"], "a long question", broadcast)
        while not hub.sent("misty.run.get"):
            await asyncio.sleep(0.01)
        assert await chat.cancel(s["id"]) is True
    asyncio.run(asyncio.wait_for(go(), 60))
    assert hub.sent("misty.run.cancel") == [{"run": "r1"}]
    assert store.messages(s["id"])[-1]["text"] == "Stopped." and store.running_turns() == []


def test_a_failed_run_says_why_and_a_weak_answer_is_taken_back(hub):
    s = store.create(model="misty/auto", mode="chat")
    hub.events, hub.final = [{"type": "token", "text": "hm"}, {"type": "escalate", "from": "fast", "to": "deep"}], {
        "type": "final", "status": "error", "error": "the model did not load"}
    frames = []
    _turn(s["id"], "hello", frames)
    assert "reset" in [f.get("kind") for f in frames]
    last = store.messages(s["id"])[-1]
    assert last["role"] == "error" and "the model did not load" in last["text"]


def test_a_conversation_deleted_in_the_hub_starts_again(hub):
    s = store.create(model="misty/auto", mode="chat")
    _turn(s["id"], "first question")
    hub.gone.add("h1")
    _turn(s["id"], "second question")
    last = hub.sent("misty.run.start")[-1]
    assert last["new_session"] is True and "first question" in last["input"] and last["input"].endswith("second question")


def test_a_message_sent_while_she_answers_is_queued_not_lost(hub):
    s = store.create(model="misty/auto", mode="chat")
    hub.hang.clear()

    async def go():
        async def broadcast(f): ...
        await chat.send(s["id"], "one", broadcast)
        assert chat.steer(s["id"], "two")["queued"] is True
        first = chat._running[s["id"]]
        hub.hang.set()
        await asyncio.wait_for(first, 60)
        while chat.is_running(s["id"]):
            await asyncio.sleep(0.01)
    asyncio.run(go())
    assert [a["input"] for a in hub.sent("misty.run.start")] == ["one", "two"]


def test_an_engaged_emergency_stop_also_stops_her(hub, monkeypatch):
    from bot.agent_runtime import estop

    def engaged():
        raise estop.EstopEngagedError("emergency stop is engaged")
    monkeypatch.setattr(estop, "check", engaged)
    s = store.create(model="misty/auto", mode="chat")
    _turn(s["id"], "hello")
    assert "emergency stop" in store.messages(s["id"])[-1]["text"] and not hub.sent("misty.run.start")


# ---- together with ABP's agent -----------------------------------------------------------------------------------------------------
def test_one_question_to_misty_leaves_the_model_alone_and_each_hears_what_the_other_said(hub, agent):
    s = store.create(model=CODER, mode="chat")
    _turn(s["id"], "build the parser")
    out = _turn(s["id"], "when is the release?", misty=True)
    assert out["model"] == "misty/auto" and store.get(s["id"])["model"] == CODER
    asked = hub.sent("misty.run.start")[0]["input"]
    assert "build the parser" in asked and "Assistant: From ABP's agent." in asked and asked.endswith("when is the release?")
    _turn(s["id"], "then hurry")
    assert "Misty: It is 14 March." in agent[-1] and "build the parser" not in agent[-1] and agent[-1].endswith("then hurry")
    _turn(s["id"], "and again")
    assert agent[-1] == "and again"                                   # told once, not on every turn


def test_a_fork_keeps_its_brief_for_the_agent_when_misty_is_asked_first(hub, agent):
    s = store.create(model=CODER, mode="chat")
    store.add_message(s["id"], "system", "BRIEF from the parent", meta={"context_for_agent": True})
    _turn(s["id"], "a quick question", misty=True)
    assert "BRIEF" in hub.sent("misty.run.start")[0]["input"]
    _turn(s["id"], "now the work")
    assert "BRIEF" in agent[-1]


def test_auto_cloud_assist_never_sends_a_misty_session_to_the_cloud(hub, agent, monkeypatch):
    monkeypatch.setattr(chat, "wants_cloud", lambda *a: True)
    s = store.create(model="misty/auto", mode="chat", cloud_assist="auto")
    assert _turn(s["id"], "private question")["cloud"] is False and agent == []


# ---- Factory -----------------------------------------------------------------------------------------------------------------------
def test_a_factory_run_never_gets_misty_as_its_model():
    assert chat.agent_model("misty/auto") == "" == chat.agent_model("grok/grok-4.7") == chat.agent_model("")
    assert chat.agent_model(CODER) == "modelmistress/" + CODER


def test_she_does_not_push_a_running_factorys_model_off_the_gpu(hub, monkeypatch):
    monkeypatch.setattr(factory, "busy_models", lambda: {CODER})
    assert misty_turn.role_for("misty/auto") == "fast"                 # her fast model runs on the CPU
    with pytest.raises(RuntimeError, match="Factory run is using the GPU"):
        misty_turn.role_for("misty/deep")
    monkeypatch.setattr(factory, "busy_models", lambda: set())
    assert misty_turn.role_for("misty/auto") == "" and misty_turn.role_for("misty/deep") == "deep"


# ---- deleting a chat ---------------------------------------------------------------------------------------------------------------------
def test_deleting_a_chat_deletes_her_side_of_it_unless_another_chat_uses_it(hub, monkeypatch):
    from fastapi.testclient import TestClient

    from bot.dashboard.server import build_app

    monkeypatch.setenv("DASHBOARD_TOKEN", "test-token")
    c, h = TestClient(build_app()), {"X-Dashboard-Token": "test-token"}

    def chat_with(*sessions):
        sid = store.create(model="misty/auto")["id"]
        for session in sessions:
            store.add_message(sid, "assistant", "hello", meta={"misty": {"session": session}})
        return sid

    def delete(sid):
        return c.delete(f"/api/local-chat/sessions/{sid}", headers=h).json()
    a, b, plain = chat_with("h1", "h2", ""), chat_with("h2"), store.create(model="x")["id"]
    assert delete(plain) == {"deleted": True} and hub.sent("misty.session.delete") == []
    assert delete(a) == {"deleted": True, "misty_left": 0} and hub.sent("misty.session.delete") == [{"session": "h1"}]
    assert delete(b)["misty_left"] == 0 and hub.gone == {"h1", "h2"}
    assert delete(chat_with("h1"))["misty_left"] == 0                    # already gone there: fine

    off = chat_with("h3", "h4")
    monkeypatch.setattr(client, "find", lambda *a, **k: None)
    assert delete(off) == {"deleted": True, "misty_left": 2} and store.get(off) is None      # an absent hub never holds it up


# ---- the routes ------------------------------------------------------------------------------------------------------------------------
def test_the_routes_list_her_and_take_the_one_question_flag(hub, monkeypatch):
    from fastapi.testclient import TestClient

    from bot.dashboard.server import build_app

    monkeypatch.setenv("DASHBOARD_TOKEN", "test-token")
    monkeypatch.setattr(catalog, "get", lambda **k: {"device": "cpu", "models": [], "groups": []})
    c, h = TestClient(build_app()), {"X-Dashboard-Token": "test-token"}
    doc = c.get("/api/local-chat/models", headers=h).json()
    assert [m["id"] for m in doc["models"]][:1] == ["misty/auto"] and doc["default_model"] == ""      # offered, never the default
    seen = {}

    async def send(sid, text, broadcast, **kw):
        seen.update(kw, text=text)
        return {"turn_id": "t"}
    monkeypatch.setattr(chat, "send", send)
    s = store.create(model="misty/auto")
    assert c.post(f"/api/local-chat/sessions/{s['id']}/send", headers=h, json={"text": "hi", "misty": True}).status_code == 200
    assert seen == {"cloud": False, "misty": True, "text": "hi"}
    assert c.get(f"/api/local-chat/sessions/{s['id']}/context", headers=h).json()["tools"] == "misty"
