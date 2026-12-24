"""bot/envfile.py — DASHBOARD_TOKEN auto-generation.

A fresh install must never require a human to invent/paste a dashboard
token by hand; ensure_dashboard_token() is the fix for that (see
bot/main.py's boot sequence, which calls it right after load_dotenv()).
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

from bot import envfile


def test_set_var_appends_a_new_key(tmp_path, monkeypatch):
    env_path = tmp_path / ".env"
    env_path.write_text("SOME_OTHER_VAR=x\n", encoding="utf-8")
    monkeypatch.setattr(envfile, "resolve", lambda: env_path)

    envfile.set_var("DASHBOARD_HOST", "0.0.0.0")

    content = env_path.read_text(encoding="utf-8")
    assert "SOME_OTHER_VAR=x" in content
    assert "DASHBOARD_HOST=0.0.0.0" in content
    assert envfile.get_var("DASHBOARD_HOST") == "0.0.0.0"


def test_set_var_replaces_an_existing_key_in_place(tmp_path, monkeypatch):
    env_path = tmp_path / ".env"
    env_path.write_text("DASHBOARD_HOST=127.0.0.1\nDASHBOARD_TOKEN=secret\n", encoding="utf-8")
    monkeypatch.setattr(envfile, "resolve", lambda: env_path)

    envfile.set_var("DASHBOARD_HOST", "0.0.0.0")

    lines = env_path.read_text(encoding="utf-8").splitlines()
    assert lines.count("DASHBOARD_HOST=0.0.0.0") == 1
    assert "DASHBOARD_TOKEN=secret" in lines


def test_set_var_rejects_bad_keys_and_values(tmp_path, monkeypatch):
    env_path = tmp_path / ".env"
    env_path.write_text("", encoding="utf-8")
    monkeypatch.setattr(envfile, "resolve", lambda: env_path)

    for bad_key in ("", "HAS=EQUALS", "HAS\nNEWLINE"):
        try:
            envfile.set_var(bad_key, "x")
            assert False, f"expected ValueError for key {bad_key!r}"
        except ValueError:
            pass

    try:
        envfile.set_var("OK_KEY", "line1\nline2")
        assert False, "expected ValueError for a multi-line value"
    except ValueError:
        pass


def test_ensure_dashboard_token_generates_when_missing(tmp_path, monkeypatch):
    env_path = tmp_path / ".env"
    env_path.write_text("SOME_OTHER_VAR=x\n", encoding="utf-8")
    monkeypatch.setattr(envfile, "resolve", lambda: env_path)

    token = envfile.ensure_dashboard_token()

    assert token
    assert len(token) >= 32
    content = env_path.read_text(encoding="utf-8")
    assert "SOME_OTHER_VAR=x" in content
    assert f"DASHBOARD_TOKEN={token}" in content


def test_ensure_dashboard_token_is_idempotent(tmp_path, monkeypatch):
    env_path = tmp_path / ".env"
    env_path.write_text("", encoding="utf-8")
    monkeypatch.setattr(envfile, "resolve", lambda: env_path)

    first = envfile.ensure_dashboard_token()
    second = envfile.ensure_dashboard_token()

    assert first == second
    # Only one DASHBOARD_TOKEN line, not appended twice.
    assert env_path.read_text(encoding="utf-8").count("DASHBOARD_TOKEN=") == 1


def test_ensure_dashboard_token_leaves_an_existing_token_untouched(tmp_path, monkeypatch):
    env_path = tmp_path / ".env"
    env_path.write_text("DASHBOARD_TOKEN=already-set-value\n", encoding="utf-8")
    monkeypatch.setattr(envfile, "resolve", lambda: env_path)

    token = envfile.ensure_dashboard_token()

    assert token == "already-set-value"


def test_ensure_dashboard_token_works_on_a_brand_new_install_with_no_env_file(tmp_path, monkeypatch):
    env_path = tmp_path / "nested" / ".env"  # parent dir doesn't exist yet either
    monkeypatch.setattr(envfile, "resolve", lambda: env_path)

    token = envfile.ensure_dashboard_token()

    assert token
    assert env_path.exists()
    assert f"DASHBOARD_TOKEN={token}" in env_path.read_text(encoding="utf-8")


def test_processes_starting_together_on_a_fresh_install_agree_on_one_token(tmp_path):
    env = {**os.environ, "ABP_HOME": str(tmp_path / "home")}
    env.pop("DASHBOARD_TOKEN", None)
    (tmp_path / "home").mkdir()
    go = tmp_path / "go"
    code = ("import time\nfrom pathlib import Path\nfrom bot import envfile, lease\nprint('ready', flush=True)\n"
            f"while not Path({str(go)!r}).exists(): time.sleep(0.001)\n"
            "print(envfile.ensure_dashboard_token(), flush=True)\n")
    root = Path(envfile.__file__).resolve().parents[1]
    procs = [subprocess.Popen([sys.executable, "-c", code], cwd=root, env=env, stdout=subprocess.PIPE, text=True) for _ in range(6)]
    try:
        for p in procs:
            assert p.stdout.readline().strip() == "ready"
        go.write_text("x")
        tokens = {p.communicate(timeout=60)[0].strip() for p in procs}
    finally:
        for p in procs:
            p.kill()
    assert len(tokens) == 1 and tokens != {""}
    assert (tmp_path / "home" / ".env").read_text(encoding="utf-8").count("DASHBOARD_TOKEN=") == 1
