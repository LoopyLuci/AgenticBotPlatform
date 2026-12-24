"""The encrypted state backup from the Storage page: a saved (sealed) password, the daily run, check and restore."""
from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from bot import retention
from bot import state_backup as sb

PW = "correct horse battery"


@pytest.fixture
def live(tmp_path, monkeypatch):
    root, data = tmp_path / "codebase", tmp_path / "live-data"
    (root / "config").mkdir(parents=True)
    (root / "config" / "backends.yaml").write_text("backends: {}\n")
    data.mkdir()
    conn = sqlite3.connect(data / "bot.db")
    conn.execute("CREATE TABLE jobs (id INTEGER PRIMARY KEY)")
    conn.execute("INSERT INTO jobs VALUES (1)")
    conn.commit()
    conn.close()
    monkeypatch.setattr(sb, "_defaults", lambda: (data, root, None, []))
    monkeypatch.setattr(sb, "_runtime_part", lambda: None)      # what an earlier test in this process left running is not this data
    monkeypatch.setenv("ABP_VAULT_DIR", str(tmp_path / "vault"))
    return data


def _files(folder: Path) -> str:
    return "".join(p.read_text(encoding="utf-8", errors="replace") for p in folder.rglob("*.json"))


def test_it_is_off_and_empty_until_set_up(live, tmp_path):
    assert sb.encrypted() == {"repo": "", "enabled": False, "password_saved": False, "exists": False}
    assert sb.run_encrypted_scheduled() is None
    with pytest.raises(sb.StateBackupError, match="choose the backup folder"):
        sb.set_encrypted(repo="", enabled=True)
    with pytest.raises(sb.StateBackupError, match="type the backup password"):
        sb.set_encrypted(repo=str(tmp_path / "repo"), enabled=True)
    assert not (tmp_path / "repo").exists()


def test_a_new_backup_needs_the_same_password_twice(live, tmp_path):
    repo = tmp_path / "repo"
    with pytest.raises(sb.StateBackupError, match="not the same"):
        sb.run_encrypted(repo, PW, "correct horse batterz")
    with pytest.raises(sb.StateBackupError, match="at least 10"):
        sb.run_encrypted(repo, "short", "short")
    assert not (repo / "config.json").exists()
    assert sb.run_encrypted(repo, PW, PW)["files"] == 2
    assert sb.run_encrypted(repo, PW)["snapshot"]                       # it exists: once is enough
    with pytest.raises(sb.StateBackupError, match="wrong repository password"):
        sb.run_encrypted(repo, "another password")


def test_the_saved_password_is_sealed_never_shown_and_only_for_its_own_folder(live, tmp_path):
    repo = tmp_path / "repo"
    got = sb.set_encrypted(repo=str(repo), enabled=True, password=PW, again=PW)
    assert got == {"repo": str(repo), "enabled": True, "password_saved": True, "exists": True}
    assert PW not in _files(live)
    assert sb.run_encrypted(repo)["files"] == 2 and sb.check_encrypted(repo)["ok"] is True
    with pytest.raises(sb.StateBackupError, match="belongs to another folder"):
        sb.run_encrypted(tmp_path / "other")
    sb.set_encrypted(repo=str(tmp_path / "other"), enabled=False)        # another folder: the old password does not follow
    assert sb.encrypted()["password_saved"] is False
    sb.set_encrypted(repo=str(repo), enabled=True, password=PW)
    off = sb.set_encrypted(repo=str(repo), enabled=True, forget_password=True)
    assert off["enabled"] is False and off["password_saved"] is False and off["repo"] == str(repo)
    assert (repo / "config.json").is_file()


def test_folders_that_would_do_harm_are_refused(live, tmp_path):
    full = tmp_path / "photos"
    full.mkdir()
    (full / "a.jpg").write_bytes(b"x")
    for bad, why in ((live / "backups", "outside"), (tmp_path / "codebase", "outside"), (Path("relative"), "full path"), (full, "other files")):
        with pytest.raises(sb.StateBackupError, match=why):
            sb.run_encrypted(bad, PW, PW)
    repo = tmp_path / "repo"
    sb.run_encrypted(repo, PW, PW)
    with pytest.raises(sb.StateBackupError, match="not empty"):
        sb.restore_encrypted(repo, full, PW)
    assert [p.name for p in full.iterdir()] == ["a.jpg"]


def test_a_restore_brings_the_newest_backup_into_an_empty_folder(live, tmp_path):
    repo, out = tmp_path / "repo", tmp_path / "back"
    sb.run_encrypted(repo, PW, PW)
    got = sb.restore_encrypted(repo, out, PW)
    assert got["ok"] is True and len(list(out.rglob("bot.db"))) == 1


def test_the_daily_run_happens_once_a_day_and_a_failure_is_shown(live, tmp_path, caplog):
    repo = tmp_path / "repo"
    sb.set_encrypted(repo=str(repo), enabled=True, password=PW, again=PW)
    first = sb.run_encrypted_scheduled()
    assert first and sb.run_encrypted_scheduled() is None                # ABP restarted an hour later: not again
    tomorrow = datetime.now(timezone.utc) + timedelta(hours=24)
    assert sb.run_encrypted_scheduled(tomorrow)["snapshot"] != first["snapshot"]
    cfg = json.loads((repo / "config.json").read_text())
    (repo / "config.json").unlink()                                      # the drive is not there: no new repository in its place
    status = live / "state_backup" / "status.json"
    status.write_text("{}")
    asyncio.run(retention.run_encrypted_backup_once())
    assert "error" in sb.status(live)["last_failure"] and not (repo / "config.json").exists()
    (repo / "config.json").write_text(json.dumps(cfg))
    asyncio.run(retention.run_encrypted_backup_once())
    assert sb.status(live)["last_run"]["files"] == 2


def test_only_one_runs_at_a_time(live, tmp_path):
    with sb._encrypted_lock, pytest.raises(sb.StateBackupError, match="already running"):
        sb.run_encrypted(tmp_path / "repo", PW, PW)


def test_the_routes_need_the_owner_token_and_never_return_the_password(live, tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from bot.dashboard import fileserver_api

    monkeypatch.setenv("DASHBOARD_TOKEN", "owner-token")
    app = FastAPI()
    fileserver_api.register(app, lambda: None)
    c, h, url = TestClient(app), {"X-Dashboard-Token": "owner-token"}, "/api/fileserver/recovery/encrypted"
    body = {"repo": str(tmp_path / "repo"), "enabled": True, "password": PW, "again": PW}
    assert c.put(url, json=body).status_code == 403 and c.post(url + "/run", json=body).status_code == 403
    assert c.put(url, json={**body, "again": "x"}, headers=h).status_code == 400
    assert c.put(url, json=body, headers=h).status_code == 200
    assert c.post(url + "/wipe", json=body, headers=h).status_code == 404

    def finish(action, **more):
        rid = c.post(f"{url}/{action}", json={"repo": body["repo"], **more}, headers=h).json()["run"]
        for _ in range(600):
            got = c.get(f"/api/fileserver/runs/{rid}").json()
            if got["done"]:
                return got
            time.sleep(0.05)
        raise AssertionError("it never ended")
    assert finish("run")["error"] is None and finish("check")["result"]["ok"] is True
    refused = finish("restore", target=str(live))["error"]
    assert "not empty" in refused and "Error" not in refused           # words, not the name of a Python class
    assert finish("restore", target=str(tmp_path / "back"))["result"]["ok"] is True
    shown = c.get("/api/fileserver/recovery").text
    assert PW not in shown and json.loads(shown)["encrypted"]["password_saved"] is True


def _put(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, body TEXT)")
    conn.execute("INSERT INTO messages (body) VALUES (?)", (text,))
    conn.commit()
    conn.close()


def _body(path: Path) -> str:
    conn = sqlite3.connect(path)
    try:
        return conn.execute("SELECT body FROM messages").fetchone()[0]
    finally:
        conn.close()


def test_conversations_and_providers_are_in_the_backup_but_not_what_can_be_made_again(live, tmp_path):
    _put(live / "agent" / "localchat" / "localchat.db", "hello from local chat")
    _put(live / "agent" / "memory_graph.db", "a memory")
    _put(live / "agent" / "code_index" / "aa.db", "an index")
    _put(live / "agent" / "lcwt" / "s1.db", "a worktree's file")
    _put(live / "agent" / "session_index.db", "an index")
    _put(live / "provider_store.db", "a provider")
    _put(live / "somewhere" / "new.db", "nobody claims this one")
    _put(live / "backups" / "older" / "bot.db", "a backup of a backup")
    (live / "agent" / "manager").mkdir()
    (live / "agent" / "manager" / "state.json").write_text("{}")
    sb.run_encrypted(tmp_path / "repo", PW, PW)
    out = tmp_path / "back"
    assert sb.restore_encrypted(tmp_path / "repo", out, PW)["ok"] is True
    root = next(out.rglob("manifest.json")).parent
    assert _body(root / "db/agent/localchat/localchat.db") == "hello from local chat"
    assert _body(root / "unlisted/somewhere/new.db") == "nobody claims this one"
    got = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
    assert {"db/agent/memory_graph.db", "db/provider_store.db", "agent/manager/state.json"} <= got
    assert not [p for p in got if "code_index" in p or "backups" in p or "lcwt" in p or "session_index" in p]


def test_a_key_pasted_into_a_chat_is_redacted_in_the_plain_copy_not_a_reason_to_have_none(live, tmp_path):
    conn = sqlite3.connect(live / "bot.db")
    conn.execute("CREATE TABLE peer_servers (id INTEGER PRIMARY KEY, outbound_api_key TEXT)")
    conn.execute("INSERT INTO peer_servers (outbound_api_key) VALUES ('peer-value-1234')")
    conn.commit()
    conn.close()
    _put(live / "agent" / "localchat" / "localchat.db", "use peer-value-1234 and -----BEGIN PRIVATE KEY-----\nMIIcut off")
    got = sb.plain_copy(dest_root=tmp_path / "out", data=live, project_root=tmp_path / "codebase", private_dir=None, tier_dirs=[])
    text = _body(Path(got["copy"]) / "db/agent/localchat/localchat.db")
    assert got["verify_ok"] and text == "use [redacted] and [redacted]"
