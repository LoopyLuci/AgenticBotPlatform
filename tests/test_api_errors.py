"""Bad input is the caller's mistake (400, naming the field); a crash is ABP's (500, still raised so it is logged)."""
import traceback

import pytest
from fastapi import Body, FastAPI, Request
from fastapi.responses import StreamingResponse
from fastapi.testclient import TestClient

from bot.runtime.asgi import DefaultHeaders, HttpGate, install_error_handlers

TABLE = {"known": 1}


def _deep(value):
    return int(value)


@pytest.fixture
def client():
    app = FastAPI()
    install_error_handlers(app)

    @app.post("/field")
    def field(body: dict = Body(...)):
        return {"name": body["name"], "port": int(body.get("port") or 0)}

    @app.post("/async-field")
    async def async_field(body: dict = Body(...)):
        return {k: body[k] for k in ("a", "b")}

    @app.post("/strip")
    def strip(body: dict = Body(...)):
        return {"name": body.get("name").strip()}

    @app.post("/raw")
    async def raw(request: Request):
        return await request.json()

    @app.post("/lookup")
    def lookup(body: dict = Body(...)):
        return TABLE[body.get("id")]

    @app.post("/deep")
    def deep(body: dict = Body(...)):
        return _deep(body.get("n"))

    @app.post("/bug")
    def bug(body: dict = Body(...)):
        return None + 1

    @app.get("/get-bug")
    def get_bug():
        return {}["gone"]

    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize("path, body, says", [
    ("/field", {}, "'name' is required"),
    ("/field", {"name": "x", "port": "abc"}, "abc"),
    ("/field", {"name": "x", "port": [1]}, "list"),
    ("/async-field", {"a": 1}, "'b' is required"),
    ("/strip", {"name": 5}, "int was sent"),
])
def test_a_bad_field_is_a_400_that_names_it(client, path, body, says):
    r = client.post(path, json=body)
    assert r.status_code == 400 and says in r.json()["detail"], r.text


def test_a_body_that_is_not_json_is_a_400(client):
    r = client.post("/raw", content=b"{not json")
    assert r.status_code == 400 and r.json()["detail"] == "the request body is not valid JSON"


@pytest.mark.parametrize("method, path, body", [
    ("post", "/lookup", {"id": "nope"}),      # ABP's own table, not the body
    ("post", "/deep", {"n": "abc"}),          # raised by something the route called
    ("post", "/bug", {}), ("get", "/get-bug", None),
])
def test_an_error_of_our_own_stays_a_500_in_json(client, method, path, body):
    r = client.request(method, path, json=body)
    assert r.status_code == 500 and r.json()["detail"]


def test_a_crash_is_still_raised_for_the_log_and_only_once():
    app = FastAPI()
    install_error_handlers(app)

    async def let_through(request):
        return None

    app.add_middleware(HttpGate, check=let_through)
    app.add_middleware(HttpGate, check=let_through)
    app.add_middleware(DefaultHeaders, headers=lambda: {"X-A": "1"})

    @app.get("/boom")
    async def boom():
        raise RuntimeError("the real reason")

    with pytest.raises(RuntimeError) as caught:
        TestClient(app).get("/boom")
    text = "".join(traceback.format_exception(caught.value))
    assert text.count("Traceback (most recent call last)") == 1 and "ExceptionGroup" not in text


def test_the_gate_answers_or_passes_the_whole_request_on():
    app = FastAPI()

    async def gate(request):
        from fastapi.responses import JSONResponse
        return JSONResponse({"detail": "no"}, status_code=403) if request.headers.get("x-key") == "bad" else None

    app.add_middleware(HttpGate, check=gate)
    app.add_middleware(DefaultHeaders, headers=lambda: {"X-A": "default", "X-B": "default"})

    @app.post("/echo")
    async def echo(body: dict = Body(...)):
        return body

    @app.get("/stream")
    async def stream():
        return StreamingResponse(iter(["a", "b"]), headers={"X-A": "mine"})

    with TestClient(app) as c:
        assert c.post("/echo", json={"a": 1}, headers={"x-key": "bad"}).status_code == 403
        r = c.post("/echo", json={"a": "x" * 200_000})
        assert len(r.json()["a"]) == 200_000 and r.headers["x-a"] == "default"
        s = c.get("/stream")
        assert s.text == "ab" and s.headers["x-a"] == "mine" and s.headers["x-b"] == "default"
