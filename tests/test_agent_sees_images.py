"""read_file on a picture shows it to the model: once, scaled down, never kept in the session, and never at the price of the
turn when the model cannot look at pictures."""
from __future__ import annotations

import asyncio
import base64
import io
import json

import httpx
import pytest
from PIL import Image

from bot.agent_runtime import coding_tools, context_window, vision
from bot.agent_runtime.transports.anthropic import AnthropicTransport
from bot.agent_runtime.transports.openai_compatible import OpenAICompatibleTransport
from bot.agent_runtime.transports.responses_api import ResponsesApiTransport
from bot.backends.custom_model_backend import CustomModelBackend


def _picture(path, size=(40, 30), fmt="PNG"):
    Image.new("RGB", size, (200, 30, 30)).save(path, fmt)
    return path


class _Client:
    """Answers each request from a list: a dict is a reply, a number is an HTTP error."""

    def __init__(self, replies):
        self.replies, self.sent = list(replies), []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, url, json=None, headers=None):
        self.sent.append(json_copy(json))
        r = self.replies.pop(0)
        req = httpx.Request("POST", url)
        return httpx.Response(r, json={"error": "no"}, request=req) if isinstance(r, int) else httpx.Response(200, json=r, request=req)


def json_copy(v):
    return json.loads(json.dumps(v))


def _call(*paths):
    return {"choices": [{"message": {"role": "assistant", "content": "", "tool_calls": [
        {"id": f"c{i}", "type": "function", "function": {"name": "read_file", "arguments": json.dumps({"path": p})}}
        for i, p in enumerate(paths)]}}]}


SAY = {"choices": [{"message": {"role": "assistant", "content": "a red box"}}]}


def _ask(monkeypatch, ws, replies, **ctx):
    client = _Client(replies)
    monkeypatch.setattr("bot.agent_runtime.transports.openai_compatible.httpx.AsyncClient", lambda *, timeout: client)
    backend = CustomModelBackend(provider_name="local_ollama", model_id="some-model", base_url="http://127.0.0.1:11434/v1")
    result = asyncio.run(backend.ask("what is in it?", context={"cwd": str(ws), **ctx}))
    return client, result


def _images(request):
    return [b for m in request["messages"] if isinstance(m.get("content"), list) for b in m["content"] if b.get("type") == "image_url"]


@pytest.fixture
def ws(tmp_path, temp_db):
    d = tmp_path / "ws"
    d.mkdir()
    _picture(d / "box.png")
    return d


def test_the_model_sees_a_picture_it_opens_and_the_session_does_not_keep_it(monkeypatch, ws):
    from bot import db

    client, result = _ask(monkeypatch, ws, [_call("box.png"), SAY])
    assert result.text == "a red box"
    first, second = client.sent
    assert not _images(first) and len(_images(second)) == 1
    assert [m["role"] for m in second["messages"]][-3:] == ["assistant", "tool", "user"]
    stored = json.dumps(db.list_agent_messages(result.raw["desktop_session_key"]))
    assert "Shown to you here: box.png" in stored
    assert "base64" not in stored


def test_a_model_that_refuses_pictures_still_finishes_the_turn(monkeypatch, ws):
    client, result = _ask(monkeypatch, ws, [_call("box.png"), 400, _call("box.png"), SAY])
    assert result.text == "a red box"
    assert [len(_images(r)) for r in client.sent] == [0, 1, 0, 0]
    assert "could not look at it" in json.dumps(client.sent[2]) and "cannot look at pictures" in json.dumps(client.sent[3])


def test_only_the_latest_pictures_stay_in_view(monkeypatch, ws):
    for i in range(6):
        _picture(ws / f"p{i}.png")
    client, _ = _ask(monkeypatch, ws, [_call(f"p{i}.png") for i in range(6)] + [SAY])
    assert [len(_images(r)) for r in client.sent] == [0, 1, 2, 3, 4, 4, 4]


def test_the_setting_turns_it_off(monkeypatch, ws):
    monkeypatch.setattr(vision, "shown_enabled", lambda: False)
    client, _ = _ask(monkeypatch, ws, [_call("box.png"), SAY])
    assert not _images(client.sent[1]) and "cannot be shown as text" in json.dumps(client.sent[1])
    assert vision.shown.get() is None


def test_outside_a_turn_read_file_only_reports_the_picture(tmp_path):
    assert "cannot be shown as text" in coding_tools.read_text(_picture(tmp_path / "a.png"), "a.png")


def test_pictures_are_scaled_down_and_odd_formats_converted(tmp_path):
    big = vision.shrink(_picture(tmp_path / "b.jpg", (4000, 1000), "JPEG").read_bytes())
    with Image.open(io.BytesIO(base64.b64decode(big["data_b64"]))) as img:
        assert max(img.size) == vision.MAX_EDGE and big["mime_type"] == "image/jpeg"
    assert vision.shrink(_picture(tmp_path / "c.bmp", fmt="BMP").read_bytes())["mime_type"] == "image/png"
    with pytest.raises(ValueError):
        vision.shrink(b"not a picture")
    monkey = vision.Shown()
    (tmp_path / "bad.png").write_bytes(b"\x89PNG broken")
    assert "damaged" in monkey.offer(tmp_path / "bad.png", "bad.png") and monkey.take(OpenAICompatibleTransport("http://x")) is None


@pytest.mark.parametrize("cls", [OpenAICompatibleTransport, AnthropicTransport, ResponsesApiTransport])
def test_every_provider_counts_a_picture_by_its_cost_not_its_bytes(cls, tmp_path):
    transport = cls.__new__(cls)
    turn = vision.Shown()
    turn.offer(_picture(tmp_path / "n.png"), "n.png")
    turn._waiting[0][1]["data_b64"] = "A" * 900_000
    entry, stored = turn.take(transport)
    assert context_window.measure_chars([entry]) < 10_000 and isinstance(stored["content"], str)
    assert turn.drop("gone") and "gone" in entry["content"] and not turn.drop("again")
