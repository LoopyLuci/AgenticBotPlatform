"""The helper agent of a Factory run and the sandbox it works in (bot/conductor/helpers.py): one set of settings for any agent."""
import asyncio

import pytest

from bot import conductor
from bot.conductor import grok_worker, helpers
from bot.config import config


@pytest.fixture
def conf(monkeypatch, tmp_path):
    """Set the conductor section; no agent is installed and privacy mode is off unless a test says otherwise."""
    monkeypatch.setenv("ABP_PRIVACY_FILE", str(tmp_path / "privacy.json"))
    monkeypatch.setattr(grok_worker, "installed", lambda: False)
    monkeypatch.setattr(helpers, "_claude_exe", lambda: "")

    def put(**section):
        monkeypatch.setattr(config, "_data", {**config.current, "conductor": section})
    put()
    return put


class Local:
    def __init__(self, wt=None):
        self.wt, self.specs = wt, []

    def prepare(self, spec):
        return self.wt, "abc"

    async def __call__(self, spec, feedback):
        self.specs.append(spec)
        return {"summary": "done"}


def test_the_older_grok_keys_are_read_until_the_shared_ones_are_set(conf):
    conf(grok={"mode": "confined", "network_approved": True, "confine_backend": "appcontainer"})
    assert helpers.settings() == {"agent": "auto", "role": "confined", "kind": "appcontainer", "internet": True}
    conf(grok={"mode": "confined", "network_approved": True}, helper={"role": "advisor"}, sandbox={"internet": False})
    assert helpers.settings() == {"agent": "auto", "role": "advisor", "kind": "wsl_vm", "internet": False}
    g = conductor.settings()["grok"]                      # Grok's worker is told the same thing
    assert (g["mode"], g["network_approved"]) == ("advisor", False)
    assert conductor.DEFAULTS["grok"]["mode"] == "auto"                                # the defaults were not written to


def test_nothing_installed_is_the_plain_local_worker_and_never_another_cloud_agent(conf, monkeypatch):
    monkeypatch.setattr(helpers, "_claude_exe", lambda: "claude")
    local = Local()
    assert helpers.worker(local) is local                 # "auto" does not start sending work to an agent nobody picked
    conf(helper={"agent": "claude", "role": "off"})
    assert helpers.worker(local) is local


def test_any_agent_can_plan_and_the_local_worker_does_the_work(conf, monkeypatch, tmp_path):
    monkeypatch.setattr(helpers, "_claude_exe", lambda: "claude")
    conf(helper={"agent": "claude", "role": "auto"})
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    local = Local(tmp_path)
    w = helpers.worker(local)
    asked = []

    async def advise(agent, prompt, *, timeout_s):
        asked.append((agent, prompt))
        return "change a.py"
    w.advise = advise
    out = asyncio.run(w({"title": "T", "files": ["a.py"]}, ""))
    assert asked[0][0] == "claude" and "x = 1" in asked[0][1]
    assert local.specs[0]["advice"] == "change a.py" and local.specs[0]["advisor"] == "Claude Code"
    assert out["helper"]["role"] == "advisor" and "Claude Code plans" in helpers.describe(w)

    async def broken(agent, prompt, *, timeout_s):
        raise RuntimeError("no credit")
    w.advise = broken
    asyncio.run(w({"title": "T"}, ""))
    assert local.specs[1]["advice"] == ""                 # the task is still done, without a plan


def test_an_agent_that_cannot_work_in_the_sandbox_is_refused_with_the_reason(conf, monkeypatch):
    monkeypatch.setattr(helpers, "_claude_exe", lambda: "claude")
    conf(helper={"agent": "claude", "role": "confined"})
    with pytest.raises(helpers.HelperUnavailable, match="cannot work inside the sandbox"):
        helpers.worker(Local())
    monkeypatch.setattr(helpers, "_claude_exe", lambda: "")
    conf(helper={"agent": "claude", "role": "auto"})
    with pytest.raises(helpers.HelperUnavailable, match="not installed"):
        helpers.worker(Local())


def test_privacy_mode_keeps_the_helper_on_this_computer(conf, monkeypatch):
    from bot import privacy

    monkeypatch.setattr(helpers, "_claude_exe", lambda: "claude")
    monkeypatch.setattr(privacy, "enabled", lambda: True)
    for agent in ("claude", "grok", "model:anthropic/claude-sonnet-5-6"):
        assert "privacy mode" in helpers._missing(agent), agent


def test_claude_plans_with_every_tool_off():
    argv = helpers.claude_argv("claude")
    assert argv[argv.index("--tools") + 1] == "" and "--strict-mcp-config" in argv and "--safe-mode" in argv
    assert not any("bypass" in a or "dangerously" in a for a in argv)


@pytest.mark.parametrize("bad", [{}, {"agent": "nobody"}, {"agent": "model:x"}, {"role": "yolo"}, {"sandbox": "none"}, {"internet": "yes"}])
def test_bad_values_are_refused(bad):
    with pytest.raises(ValueError):
        helpers.changes(bad)


def test_the_page_reads_and_changes_them(temp_db, conf, monkeypatch):
    monkeypatch.setenv("DASHBOARD_TOKEN", "test-token")
    from fastapi.testclient import TestClient

    from bot.dashboard.server import build_app

    written = []
    monkeypatch.setattr(config, "set_values", lambda changes, actor="": written.append(changes))
    c, h = TestClient(build_app()), {"X-Dashboard-Token": "test-token"}
    d = c.get("/api/local-chat/helper", headers=h).json()
    assert d["agent"] == "auto" and d["now"]["role"] == "off" and {a["id"] for a in d["agents"]} == {"grok", "claude"}
    assert [a["can_work"] for a in d["agents"]] == [True, False]
    assert c.put("/api/local-chat/helper", headers=h, json={"sandbox": "appcontainer", "internet": True}).status_code == 200
    assert written == [{("conductor", "sandbox", "kind"): "appcontainer", ("conductor", "sandbox", "internet"): True}]
    assert c.put("/api/local-chat/helper", headers=h, json={"sandbox": "none"}).status_code == 400
