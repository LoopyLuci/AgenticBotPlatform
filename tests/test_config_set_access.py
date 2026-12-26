"""POST /api/config/set with a paired phone's key: the phone's own settings screen keeps working, and the agent's settings
(permission mode and rules, sandbox, limits, ...) stay with the computer, as their own route already demands."""
from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from bot.agent_runtime import settings_schema
from bot.dashboard.server import build_app

# What the Android app changes (SettingsRepository.kt).
PHONE = [["default_backend"], ["default_hermes_backend"], ["agent_control", "mode"], ["backends", "api", "model"],
         ["features", "ui_automation_enabled"], ["security", "confirm_destructive"], ["features", "verbose_telemetry"]]


@pytest.fixture
def saved(monkeypatch, temp_db):
    from bot.config import config

    monkeypatch.setenv("DASHBOARD_TOKEN", "test-token")
    done = []
    monkeypatch.setattr(config, "set_value", lambda path, value, actor="dashboard": done.append((list(path), value, actor)))
    return done


@pytest.fixture
def send(saved):
    from bot import db

    client = TestClient(build_app())
    _id, key = db.create_api_key("phone", permission_tier="none")

    def post(path, value, *, phone=True):
        return client.post("/api/config/set", headers={"X-Dashboard-Token": key if phone else "test-token"},
                           json={"path": path, "value": value}).status_code

    return post


AGENT = [
    (["native_agent", "permissions", "mode"], "bypass"),
    (["native_agent", "permissions"], {"allow_bypass": True}),
    (["native_agent"], {}),
    (["native_agent", "permissions", "rules"], []),
    (["native_agent", "something_new"], 1),
]


def test_a_phone_cannot_loosen_the_agent_but_its_own_settings_still_work(send, saved):
    for path, value in AGENT:
        assert send(path, value) == 403, path
    assert saved == []
    for path, value in AGENT:
        assert send(path, value, phone=False) == 200, path
    assert saved == [(path, value, "dashboard") for path, value in AGENT]
    saved.clear()
    for path in PHONE:
        assert send(path, "x") == 200, path
    assert saved == [(path, "x", "mobile") for path in PHONE], "and they are logged as the phone's"


def test_every_agent_setting_and_every_branch_above_it_is_covered():
    for field in settings_schema.FIELDS:
        path = settings_schema._path(field)
        if path in settings_schema.PHONE_SETTINGS:
            assert path[0] != "native_agent" and list(path) in PHONE
            continue
        for n in range(1, len(path) + 1):
            assert settings_schema.owner_only(path[:n]), path[:n]
        assert settings_schema.owner_only((*path, "deeper"))

