"""The swarm form: the same file in both UIs, every way of working it offers can be saved, and a setup that could never run
is refused when it is saved instead of failing when it is run."""
from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bot import bot_instances
from bot.dashboard.server import build_app
from bot.swarm import strategies

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "bot/dashboard/static/swarm-builder.js"
HEAD = {"X-Dashboard-Token": "test-token"}


@pytest.fixture
def client(monkeypatch, temp_db):
    monkeypatch.setenv("DASHBOARD_TOKEN", "test-token")
    monkeypatch.setattr(bot_instances, "get_instance", lambda iid: {"id": iid, "name": f"bot{iid}"} if iid in (1, 2, 3) else None)
    return TestClient(build_app())


def test_the_builder_is_the_same_file_on_both_pages_and_knows_every_strategy():
    text = JS.read_text(encoding="utf-8")
    assert JS.read_bytes() == (ROOT / "desktop-app/ui/swarm-builder.js").read_bytes()
    for page in ("bot/dashboard/static/dashboard.html", "desktop-app/ui/index.html"):
        html = (ROOT / page).read_text(encoding="utf-8")
        assert 'id="sb-root"' in html and re.search(r'<script src="(/static/)?swarm-builder\.js"></script>', html)
        for name in strategies.STRATEGIES:
            assert f'<option value="{name}">' in html and re.search(rf"^    {name}: \[", text, re.M)


GOOD = {
    "fanout_synthesize": {"members": [1, 2]},
    "leader_vote": {"members": [1, 2], "leader": 3},
    "sequential_relay": {"members": [{"instance_id": 1}, {"instance_id": 2, "instruction": "shorten it"}]},
    "decompose_delegate": {"planner": 1, "members": [2], "aggregator": 3},
    "custom": {"steps": [{"id": "draft", "instance_id": 1}, {"id": "check", "instance_id": 2, "depends_on": ["draft"], "instruction": "find mistakes"}]},
}


def test_every_way_of_working_can_be_saved_and_edited(client):
    for strategy, cfg in GOOD.items():
        r = client.post("/api/swarms", json={"name": strategy, "strategy": strategy, "config": cfg}, headers=HEAD)
        assert r.status_code == 200, r.text
        assert client.put(f"/api/swarms/{r.json()['id']}", json={"config": cfg}, headers=HEAD).status_code == 200


@pytest.mark.parametrize("strategy,cfg", [
    ("fanout_synthesize", {}), ("fanout_synthesize", {"members": ["1"]}), ("fanout_synthesize", {"members": [1], "synthesizer": "x"}),
    ("fanout_synthesize", {"members": [1, 99]}), ("leader_vote", {"members": [1]}), ("decompose_delegate", {"members": [1], "planner": 1}),
    ("sequential_relay", {"members": [{"instruction": "no bot"}]}), ("sequential_relay", {"members": [{"instance_id": 99}]}),
    ("custom", {"steps": []}), ("custom", {"steps": [{"id": "a"}]}), ("custom", {"steps": ["a"]}), ("nope", {"members": [1]}),
    ("custom", {"steps": [{"id": "a", "instance_id": 1}, {"id": "a", "instance_id": 2}]}),
    ("custom", {"steps": [{"id": "a", "instance_id": 1, "depends_on": ["b"]}]}),
    ("custom", {"steps": [{"id": "a", "instance_id": 1, "depends_on": ["b"]}, {"id": "b", "instance_id": 1, "depends_on": ["a"]}]}),
    ("custom", {"steps": [{"id": "a", "instance_id": 1, "instruction": 5}]}),
])
def test_a_setup_that_could_not_run_is_refused(client, strategy, cfg):
    r = client.post("/api/swarms", json={"name": "x", "strategy": strategy, "config": cfg}, headers=HEAD)
    assert r.status_code == 400 and r.json()["detail"]


def test_a_custom_step_gets_its_own_instruction_after_its_inputs(monkeypatch, temp_db):
    asked = {}

    async def run_member(instance_id, text, **_kw):
        asked[instance_id] = text
        return f"answer {instance_id}"

    monkeypatch.setattr(strategies, "run_member", run_member)
    monkeypatch.setattr(strategies, "instance_label", lambda i: f"bot{i}")
    row = {"id": 1, "config": GOOD["custom"], "strategy": "custom"}
    result = asyncio.run(strategies.CustomStrategy().run(row, "Write a poem", swarm_run_id="r-instr"))
    assert result.status == "success", result.error
    assert asked[1] == "Write a poem"
    assert asked[2].startswith("Write a poem") and asked[2].index("answer 1") < asked[2].index("find mistakes")
