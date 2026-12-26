"""Local Chat's database: quick writes while a chat is in use, and a file that can be moved once it is not."""
from __future__ import annotations

import sqlite3
import time

import pytest

from bot.localchat import store


@pytest.fixture(autouse=True)
def _own_state(tmp_path, monkeypatch):
    monkeypatch.setenv("ABP_AGENT_STATE_DIR", str(tmp_path / "state"))
    store.release()
    yield
    store.release()


def _log(path):
    return path.with_name(path.name + "-wal")


def test_the_log_stays_open_between_writes_so_none_of_them_waits_for_the_disk():
    s = store.create(model="m", mode="chat")
    log = _log(store.db_path())
    size = log.stat().st_size
    store.add_message(s["id"], "user", "hello")
    assert log.stat().st_size > size, "the log was copied back and removed after a write"
    with store._db() as c:
        assert c.execute("PRAGMA synchronous").fetchone()[0] == 1       # NORMAL


def test_what_was_written_is_there_for_everyone_and_after_a_release():
    s = store.create(model="m", mode="chat")
    store.add_message(s["id"], "user", "hello")
    other = sqlite3.connect(str(store.db_path()))
    assert other.execute("SELECT text FROM messages").fetchall() == [("hello",)]
    other.close()
    store.release()
    assert not _log(store.db_path()).exists() and store.messages(s["id"])[0]["text"] == "hello"


def test_the_file_can_be_moved_after_a_release_and_when_idle(monkeypatch):
    store.create(model="m", mode="chat")
    path = store.db_path()
    store.release()
    path.rename(path.with_name("moved.db"))
    monkeypatch.setattr(store, "IDLE_S", 0.05)
    if store._timer:
        store._timer.cancel()
    monkeypatch.setattr(store, "_timer", None)
    store.create(model="m", mode="chat")
    until = time.monotonic() + 30
    while store._open and time.monotonic() < until:
        time.sleep(0.02)
    assert store._open is None and store._timer is None
    path.rename(path.with_name("moved-too.db"))


def test_another_state_folder_gets_its_own_connection(tmp_path, monkeypatch):
    first = store.create(model="m", mode="chat")
    monkeypatch.setenv("ABP_AGENT_STATE_DIR", str(tmp_path / "other"))
    assert store.get(first["id"]) is None
    assert store._open[0] == str(store.db_path())
