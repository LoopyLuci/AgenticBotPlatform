"""Misty from ABP: the thin client (bot/modelmistress/misty.py), the agent's tools, the dashboard routes and `abp misty`.
Everything runs against a stand-in hub (a small FastAPI app on a free port) that answers Misty's `misty.*` operations the
way ModelMistress's docs/misty/DESIGN.md says: the owner's token only, `misty.ask` refusing tools that need approval."""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import socket
import threading
import time

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from bot.modelmistress import client, misty
from bot.modelmistress.client import MMError

OWNER = "owner-token-" + "o" * 20


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class StandInMisty:
    def __init__(self):
        self.calls: list[tuple[str, dict]] = []
        self.answer = {"run": "r1", "status": "done", "text": "The release is on the 14th of March.", "role": "fast",
                       "citations": [{"n": 1, "source": "notes/release.md", "start_line": 3}], "usage": {}, "session": "s1",
                       "ms": 1200, "error": None}
        app = FastAPI()

        @app.get("/v1/health")
        def health():
            return {"ok": True, "pid": os.getpid(), "version": "0.3.0", "uptime_s": 1}

        @app.post("/v1/call/{op}")
        async def call(op: str, request: Request):
            if request.headers.get("authorization") != f"Bearer {OWNER}":
                return JSONResponse({"error": {"code": "unauthorized", "message": "owner only"}}, 401)
            body = await request.json()
            self.calls.append((op, body))
            if op == "misty.status":
                return {"result": {"ready": True, "roster": [{"role": "fast", "model": "bonsai-2b", "status": "ready", "note": ""}],
                                   "cactus": {"available": False, "error": None}, "engines": {"llama_version": "b11556", "stock_q2": True, "prism": False},
                                   "rag": {"collections": [{"collection": "default", "sources": 2, "chunks": 9}]}, "next": ["install the Cactus runtime"]}}
            if op == "misty.ask":
                return {"result": self.answer}
            if op == "misty.rag.search":
                return {"result": {"collection": "default", "hits": [
                    {"chunk": 1, "collection": "default", "source": "notes/release.md", "start_line": 3, "end_line": 9,
                     "text": "The release is on the 14th of March.", "score": 0.03, "coverage": 1.0, "via": "bm25"}]}}
            if op == "misty.rag.ingest":
                return {"result": {"indexed": 2, "skipped": 0, "path": body.get("path")}}
            if op == "misty.rag.sources":
                return {"result": {"sources": [], "collections": []}}
            if op == "misty.setup.plan":
                return {"result": {"components": [{"id": "bonsai-2b", "what": "Ternary Bonsai 2 2B", "kind": "model", "size_bytes": 500_000_000,
                                                   "installed": False, "default": True, "from": "huggingface", "note": ""}],
                                   "default": ["bonsai-2b"], "default_download_bytes": 500_000_000, "how": "..."}}
            if op == "misty.setup.run":
                return {"result": {"jobs": [{"id": i, "job": f"j-{i}"} for i in body["install"]], "skipped": []}}
            if op == "misty.doctor":
                return {"result": {"ok": False, "failed": 1, "checks": [
                    {"check": "engine.llama.cpp", "ok": True, "detail": "b11556", "fix": None},
                    {"check": "cactus.runtime", "ok": False, "detail": "not installed", "fix": "abp misty setup --install cactus"}]}}
            return JSONResponse({"error": {"code": "not_found", "message": f"no operation {op}"}}, 404)

        port = _free_port()
        self.url = f"http://127.0.0.1:{port}"
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        end = time.time() + 10
        while time.time() < end:
            try:
                if httpx.get(self.url + "/v1/health", timeout=1).status_code == 200:
                    return
            except httpx.HTTPError:
                time.sleep(0.05)
        raise RuntimeError("the stand-in hub did not start")

    def stop(self):
        self.server.should_exit = True
        self.thread.join(5)

    def last(self, op: str) -> dict:
        return [b for o, b in self.calls if o == op][-1]


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    for name in ("ABP_MODELMISTRESS_URL", "ABP_MODELMISTRESS_TOKEN", "ABP_NO_MODELMISTRESS"):
        monkeypatch.delenv(name, raising=False)
    client.forget()
    yield
    client.forget()


@pytest.fixture
def hub(monkeypatch):
    h = StandInMisty()
    monkeypatch.setenv("ABP_MODELMISTRESS_URL", h.url)
    monkeypatch.setenv("ABP_MODELMISTRESS_TOKEN", OWNER)
    yield h
    h.stop()


# ---- the client --------------------------------------------------------------------------------------------------------------------
def test_ask_sends_only_what_was_given_and_returns_the_answer(hub):
    out = misty.ask("When is the release?")
    assert out["text"].startswith("The release") and out["citations"][0]["source"] == "notes/release.md"
    assert hub.last("misty.ask") == {"input": "When is the release?"}
    misty.ask("again", session="s1", role="main", rag=False, collection="work", no_tools=True)
    assert hub.last("misty.ask") == {"input": "again", "session": "s1", "role": "main", "rag": False, "collection": "work", "no_tools": True}
    misty.ask("a fresh one", new_session=True)
    assert hub.last("misty.ask") == {"input": "a fresh one", "new_session": True}


def test_ask_refuses_an_empty_question_and_an_unknown_role_before_calling_the_hub(hub):
    with pytest.raises(MMError) as e:
        misty.ask("   ")
    assert e.value.status == 400
    with pytest.raises(MMError):
        misty.ask("x", role="huge")
    assert not [c for c in hub.calls if c[0] == "misty.ask"]


def test_search_ingest_setup_and_doctor_are_the_hubs_operations(hub):
    assert misty.search("release", k=500)["hits"][0]["via"] == "bm25"
    assert hub.last("misty.rag.search") == {"query": "release", "k": 30}
    assert misty.ingest("/home/notes", collection="work") == {"indexed": 2, "skipped": 0, "path": "/home/notes"}
    assert hub.last("misty.rag.ingest") == {"path": "/home/notes", "collection": "work"}
    assert misty.setup_plan()["default"] == ["bonsai-2b"]
    assert misty.setup_run()["jobs"][0]["id"] == "default"
    assert misty.setup_run(["prism", "cactus"])["jobs"][1]["job"] == "j-cactus"
    assert misty.doctor()["failed"] == 1
    assert misty.status()["ready"] is True and misty.available()
    with pytest.raises(MMError):
        misty.search("")
    with pytest.raises(MMError):
        misty.ingest(" ")


def test_a_hub_without_misty_says_so_and_is_not_available(hub, monkeypatch):
    monkeypatch.setattr(misty.client, "call", lambda *a, **k: (_ for _ in ()).throw(MMError("no operation misty.status", 404, "not_found")))
    assert not misty.available()


def test_no_hub_is_a_clear_error():
    with pytest.raises(MMError) as e:
        misty.status()
    assert e.value.code == "unavailable"
    assert not misty.available()


def test_a_peers_key_cannot_reach_her_operations(hub):
    bob = client.Hub(url=hub.url, token="mmk_" + "p" * 24, peer="bob")
    with pytest.raises(MMError) as e:
        client.call("misty.ask", {"input": "x"}, hub=bob)
    assert e.value.status == 403


# ---- the agent's tools -------------------------------------------------------------------------------------------------------------
def _run_tool(name, inp):
    from bot.agent_runtime import tools

    return asyncio.run(tools.execute_tool(name, inp, workspace=None, instance_id=1))


def test_the_tools_and_which_of_them_need_approval(hub):
    from bot.agent_runtime import tools, toolspec
    from bot.modelmistress import tools as mm_tools

    mm_tools.register_tools()
    client.find(refresh=True)
    names = {n for n in toolspec.registered_names() if n.startswith("misty")}
    assert names == {"misty_status", "misty_ask", "misty_search", "misty_ingest"}
    assert not any(tools.is_dangerous(n) for n in ("misty_status", "misty_ask", "misty_search"))
    assert tools.is_dangerous("misty_ingest"), "indexing a folder changes what she knows: it asks first"


def test_misty_ask_tool_answers_with_sources_and_names_the_model(hub):
    from bot.modelmistress import tools as mm_tools

    mm_tools.register_tools()
    client.find(refresh=True)
    out = _run_tool("misty_ask", {"question": "When is the release?", "documents": True})
    assert "14th of March" in out and "[1] notes/release.md" in out and "Misty's fast model" in out
    assert hub.last("misty.ask") == {"input": "When is the release?", "rag": True}
    assert _run_tool("misty_ask", {}).startswith("Error")


def test_misty_ask_tool_reports_a_failed_run_as_an_error(hub):
    from bot.modelmistress import tools as mm_tools

    mm_tools.register_tools()
    client.find(refresh=True)
    hub.answer = {**hub.answer, "status": "error", "text": "", "error": "no language model is ready"}
    out = _run_tool("misty_ask", {"question": "hi"})
    assert out.startswith("Error: Misty could not answer") and "no language model is ready" in out


def test_misty_search_and_ingest_tools(hub):
    from bot.modelmistress import tools as mm_tools

    mm_tools.register_tools()
    client.find(refresh=True)
    assert "notes/release.md" in _run_tool("misty_search", {"query": "release"})
    assert '"indexed": 2' in _run_tool("misty_ingest", {"path": "/home/notes"})
    assert _run_tool("misty_ingest", {}).startswith("Error")
    assert '"ready": true' in _run_tool("misty_status", {})


# ---- the dashboard routes ----------------------------------------------------------------------------------------------------------
def test_the_dashboard_routes(hub, monkeypatch):
    from fastapi.testclient import TestClient

    from bot.dashboard.server import build_app

    monkeypatch.setenv("DASHBOARD_TOKEN", "t" * 48)
    c = TestClient(build_app())
    h = {"X-Dashboard-Token": "t" * 48}
    assert c.get("/api/modelmistress/misty/status").status_code == 401
    assert c.get("/api/modelmistress/misty/status", headers=h).json()["roster"][0]["model"] == "bonsai-2b"
    assert c.get("/api/modelmistress/misty/search", headers=h, params={"q": "release", "k": 3}).json()["hits"][0]["source"] == "notes/release.md"
    assert c.get("/api/modelmistress/misty/search", headers=h).status_code == 400
    assert c.get("/api/modelmistress/misty/setup", headers=h).json()["default"] == ["bonsai-2b"]
    # what changes something, or spends the machine, needs the desktop token
    assert c.post("/api/modelmistress/misty/ask", json={"input": "x"}).status_code == 401
    ask = c.post("/api/modelmistress/misty/ask", headers=h, json={"input": "When is the release?", "rag": True, "role": "fast"})
    assert ask.status_code == 200 and ask.json()["session"] == "s1"
    assert hub.last("misty.ask") == {"input": "When is the release?", "role": "fast", "rag": True}
    assert c.post("/api/modelmistress/misty/ask", headers=h, json={}).status_code == 400
    assert c.post("/api/modelmistress/misty/ingest", headers=h, json={"path": "/home/notes"}).json()["indexed"] == 2
    assert c.post("/api/modelmistress/misty/setup", headers=h, json={"install": ["prism"]}).json()["jobs"][0]["id"] == "prism"
    assert c.post("/api/modelmistress/misty/setup", headers=h, json={"install": "prism"}).status_code == 400
    assert c.post("/api/modelmistress/misty/doctor", headers=h).json()["failed"] == 1


# ---- abp misty ---------------------------------------------------------------------------------------------------------------------
class FakeClient:
    """What abp_cli talks to: `_request(method, path, **kw)` answering from a table, recording each call."""

    def __init__(self, replies):
        self.replies, self.calls = replies, []

    async def _request(self, method, path, **kw):
        self.calls.append((method, path, kw))
        return self.replies[(method, path)]


def _parse(argv):
    from abp_cli import misty as cli

    root = argparse.ArgumentParser()
    root.add_argument("--json", action="store_true")
    sub = root.add_subparsers(dest="cmd")
    cli.add_parser(sub)
    return root.parse_args(argv)


def _cli(argv, replies, capsys):
    from abp_cli import misty as cli

    fake = FakeClient(replies)
    code = asyncio.run(cli.run(_parse(argv), fake))
    return code, capsys.readouterr().out, fake


ANSWER = {"status": "done", "text": "On the 14th.", "role": "fast", "citations": [{"n": 1, "source": "notes/release.md"}], "ms": 900, "session": "s1"}


def test_cli_ask_prints_the_answer_its_sources_and_the_model(capsys):
    code, out, fake = _cli(["misty", "ask", "When", "is", "it?", "--docs", "--role", "fast"], {("POST", "/api/modelmistress/misty/ask"): ANSWER}, capsys)
    assert code == 0 and "On the 14th." in out and "[1] notes/release.md" in out and "fast model" in out
    assert fake.calls[0][2]["json"] == {"input": "When is it?", "role": "fast", "rag": True}


def test_cli_ask_fails_with_a_message_when_the_run_did_not_finish(capsys):
    bad = {**ANSWER, "status": "error", "error": "no language model is ready"}
    code, out, _ = _cli(["misty", "ask", "hi"], {("POST", "/api/modelmistress/misty/ask"): bad}, capsys)
    assert code == 1 and "no language model is ready" in out


def test_cli_status_says_what_to_do_next(capsys):
    status = {"ready": False, "roster": [{"role": "fast", "status": "missing", "model": None, "note": "no model"}],
              "cactus": {"available": False}, "engines": {"llama_version": "b11272", "stock_q2": False, "prism": False},
              "rag": {"collections": []}, "next": ["no language model is ready: run `model-mistress misty setup`"]}
    code, out, _ = _cli(["misty", "status"], {("GET", "/api/modelmistress/misty/status"): status}, capsys)
    assert code == 0 and "NOT ready" in out and "misty setup" in out and "b11272" in out


def test_cli_setup_lists_components_and_starts_the_install(capsys):
    plan = {"components": [{"id": "bonsai-2b", "what": "Ternary Bonsai 2 2B", "installed": False, "default": True, "size_bytes": 500_000_000}],
            "default_download_bytes": 500_000_000}
    code, out, _ = _cli(["misty", "setup"], {("GET", "/api/modelmistress/misty/setup"): plan}, capsys)
    assert code == 0 and "bonsai-2b" in out and "500 MB" in out
    code, out, fake = _cli(["misty", "setup", "--install", "prism, cactus"], {("POST", "/api/modelmistress/misty/setup"): {"jobs": []}}, capsys)
    assert fake.calls[0][2]["json"] == {"install": ["prism", "cactus"]}


def test_cli_doctor_exit_code_follows_the_checks(capsys):
    report = {"ok": False, "checks": [{"check": "cactus.runtime", "ok": False, "detail": "not installed", "fix": "abp misty setup --install cactus"}]}
    code, out, _ = _cli(["misty", "doctor"], {("POST", "/api/modelmistress/misty/doctor"): report}, capsys)
    assert code == 1 and "FAIL" in out and "fix: abp misty setup --install cactus" in out


def test_cli_search_prints_file_lines_and_text(capsys):
    hits = {"hits": [{"source": "notes/release.md", "start_line": 3, "end_line": 9, "via": "bm25", "score": 0.0312, "text": "The release\nis on the 14th"}]}
    code, out, fake = _cli(["misty", "search", "release", "-k", "3"], {("GET", "/api/modelmistress/misty/search"): hits}, capsys)
    assert code == 0 and "notes/release.md:3-9" in out and "The release is on the 14th" in out
    assert fake.calls[0][2]["params"] == {"q": "release", "k": 3}
    assert json.loads(json.dumps(fake.calls[0][2]["params"]))
