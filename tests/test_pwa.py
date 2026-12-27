"""The web dashboard as an installable app: what browsers ask for is there, the page that can carry the token is never stored,
and a device that is not the ABP computer signs in with its own revocable pairing key."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "bot/dashboard/static"


@pytest.fixture
def client(monkeypatch, temp_db):
    monkeypatch.setenv("DASHBOARD_TOKEN", "test-token")
    from bot.dashboard.server import build_app

    return TestClient(build_app())


def test_the_manifest_has_what_browsers_require(client):
    r = client.get("/manifest.webmanifest")
    assert r.status_code == 200 and r.headers["content-type"].startswith("application/manifest+json")
    m = r.json()
    assert m["name"] and m["start_url"] == "/" and m["scope"] == "/" and m["id"] == "/" and m["display"] == "standalone"
    assert {"192x192", "512x512"} <= {i["sizes"] for i in m["icons"] if i["purpose"] == "any"}
    assert any(i["purpose"] == "maskable" for i in m["icons"])
    from PIL import Image

    for icon in m["icons"] + [i for s in m["shortcuts"] for i in s["icons"]]:
        assert client.get(icon["src"]).status_code == 200
        with Image.open(WEB / icon["src"].removeprefix("/static/")) as im:
            assert f"{im.width}x{im.height}" == icon["sizes"]
    pages = set(re.findall(r'<section id="([\w-]+)"', (WEB / "dashboard.html").read_text(encoding="utf-8")))
    assert {s["url"].removeprefix("/#") for s in m["shortcuts"]} <= pages


def test_the_page_links_the_manifest_and_the_worker_sits_at_the_root(client):
    html = (WEB / "dashboard.html").read_text(encoding="utf-8")
    assert '<link rel="manifest" href="/manifest.webmanifest">' in html and 'rel="apple-touch-icon"' in html
    assert '<script src="/static/pwa.js"></script>' in html
    r = client.get("/sw.js")
    assert r.status_code == 200 and "javascript" in r.headers["content-type"] and r.headers["cache-control"] == "no-cache"


def test_the_worker_stores_only_the_offline_page_and_the_icon():
    js = (WEB / "sw.js").read_text(encoding="utf-8")
    assert "cache.put" not in js and ".put(" not in js and js.count("addAll(") == 1      # nothing fetched later is ever kept
    assert "[OFFLINE, '/static/icons/app-192.png']" in js
    offline = (WEB / "offline.html").read_text(encoding="utf-8")
    assert "<script" not in offline and 'href="/"' in offline


def test_a_page_opened_from_elsewhere_gets_no_token_but_a_pairing_key_works(client):
    from bot import db

    page = client.get("/", headers={"host": "abp.example.ts.net"})
    assert page.status_code == 200 and "__ABP_TOKEN__=" not in page.text
    assert client.get("/api/overview").status_code == 401
    key = db.create_api_key("a browser")[1]
    assert client.get("/api/overview", headers={"X-Dashboard-Token": key}).status_code == 200


def test_a_refusal_does_not_sign_a_paired_device_out(client):
    """Some reads are for the ABP computer alone and answer 401 to a good pairing key. The page asked for a new code then."""
    from bot import db

    key = {"X-Dashboard-Token": db.create_api_key("a browser")[1]}
    assert client.get("/api/snapshots", headers=key).status_code == 401
    assert client.get("/api/overview", headers=key).status_code == 200
    js = (WEB / "pwa.js").read_text(encoding="utf-8")
    refused = js[js.index("function signIn("):js.index("function explain(")]
    assert "if (!stored()) { ask(''); return true; }" in refused
    assert "fetch('/api/overview'" in refused and "if (r.status === 401) ask(" in refused     # only when that is refused too


def test_a_pairing_code_or_a_bare_key_is_understood():
    from bot import mobile_pairing

    node = shutil.which("node")
    if not node:
        pytest.skip("node is not installed")
    code = mobile_pairing.build_pairing_code("k+1/=&x", "10.0.0.2:8787", "", "https://abp.example.ts.net")
    js = (WEB / "pwa.js").read_text(encoding="utf-8")
    fn = js[js.index("function keyOf("):js.index("// After a refused request")]
    script = fn + f"process.stdout.write(JSON.stringify([keyOf({json.dumps(code)}), keyOf(' plain-key '), keyOf('x?host=1')]))"
    r = subprocess.run([node, "-e", script], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    assert json.loads(r.stdout) == ["k+1/=&x", "plain-key", ""]
