"""The Memory screen: the same file in both UIs, on both pages, calling only routes that exist; and the settings it saves."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from bot.dashboard.server import build_app
from bot.memoryfabric import store

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "bot/dashboard/static/memory-panel.js"
HEAD = {"X-Dashboard-Token": "test-token"}


@pytest.fixture
def client(monkeypatch, temp_db, tmp_path):
    monkeypatch.setenv("DASHBOARD_TOKEN", "test-token")
    monkeypatch.setenv("ABP_MEMORY_DIR", str(tmp_path / "vault"))
    store.reset_cache()
    yield TestClient(build_app())
    store.reset_cache()


def test_the_panel_is_the_same_file_on_both_pages():
    assert JS.read_bytes() == (ROOT / "desktop-app/ui/memory-panel.js").read_bytes()
    for page in ("bot/dashboard/static/dashboard.html", "desktop-app/ui/index.html"):
        text = (ROOT / page).read_text(encoding="utf-8")
        assert 'id="me-root"' in text and 'href="#memory"' in text and re.search(r'<script src="(/static/)?memory-panel\.js"></script>', text)


def test_every_route_the_panel_calls_exists(client):
    have = client.app.openapi()["paths"]
    pats = [re.compile("^" + re.sub(r"\{[^}]+\}", "[^/]+", p) + "$") for p in have]
    calls = {re.sub(r"\$\{.+?\}", "x", p).split("?")[0] for p in re.findall(r"[\'`](/api/[^\'`]+)", JS.read_text(encoding="utf-8"))}
    assert len(calls) >= 15
    assert [c for c in calls if not any(p.match(c) for p in pats)] == []


def test_every_memory_setting_has_a_control(client):
    named = set(re.findall(r"^    \['(\w+)', '", JS.read_text(encoding="utf-8"), re.M))
    assert set(store.DEFAULTS) <= named


def test_a_setting_of_the_wrong_kind_is_refused(client):
    def put(**b):
        return client.put("/api/memory/settings", json=b, headers=HEAD)

    assert put(inject=False, recall_min=0.6, recall_k=8, summarizer="").status_code == 200
    for bad in ({"inject": "yes"}, {"recall_k": True}, {"recall_k": "6"}, {"recall_min": 2}, {"block_chars": -1}, {"summarizer": 3}, {"nope": 1}):
        assert put(**bad).status_code == 400, bad
    s = client.get("/api/memory", headers=HEAD).json()["settings"]
    assert (s["inject"], s["recall_min"], s["recall_k"]) == (False, 0.6, 8)


def test_sources_can_be_limited_over_http(client, tmp_path):
    (tmp_path / "docs").mkdir()
    kinds = client.get("/api/memory/source-kinds", headers=HEAD).json()
    assert kinds["folder"] == ["path"] and "notes" not in kinds
    made = client.post("/api/memory/sources", json={"kind": "folder", "path": str(tmp_path / "docs"), "bots": []}, headers=HEAD).json()
    assert made["bots"] == []
    url = f"/api/memory/sources/{made['id']}"
    assert client.patch(url, json={"bots": [3, 1, 3]}, headers=HEAD).json()["bots"] == [1, 3]
    assert client.patch(url, json={"bots": ["1"]}, headers=HEAD).status_code == 400
    assert client.patch(url, json={"enabled": False}, headers=HEAD).json()["bots"] == [1, 3]       # untouched
    assert client.patch(url, json={"bots": None}, headers=HEAD).json()["bots"] is None
