"""ModelMistress API: ABP's routes for the hub that replaces Ollama / Unsloth Studio for local models.

    GET  /api/modelmistress/hub            up/down, url, version, autostart, home, last restart
    GET  /api/modelmistress/status?peer=   version, loaded models, backends, running downloads (a peer: its model list)
    GET  /api/modelmistress/models?peer=   models that can be served (&refresh=true rescans the disk)
    GET  /api/modelmistress/jobs           downloads, running and finished
    POST /api/modelmistress/pull           {"model", "wait", "source"} -> a download job
    POST /api/modelmistress/load           {"model", "ctx_size", "gpu_layers", "parallel"}
    POST /api/modelmistress/unload         {"model"}  ("*" unloads every model)
    GET  /api/modelmistress/misty/status   Misty (ModelMistress's own agent): ready?, who fills which role, what is indexed
    GET  /api/modelmistress/misty/search?q=&k=&collection=   her document index (no model runs)
    GET  /api/modelmistress/misty/setup    what can be installed for her, and what is here
    POST /api/modelmistress/misty/ask      {"input", "session", "role", "rag", "collection", "no_tools"}: one answer (read-only: her
                                           tools that need approval are refused on this path)
    POST /api/modelmistress/misty/ingest   {"path", "collection"}: add a file or folder to her index
    POST /api/modelmistress/misty/setup    {"install": ["default"]}: install components (downloads, checked by SHA-256)
    POST /api/modelmistress/misty/doctor   check what she relies on, and how to fix what fails
    GET  /api/modelmistress/v1/models               the hub's OpenAI routes, relayed: a client that cannot reach the hub
    POST /api/modelmistress/v1/chat/completions     itself (no control file or token where it runs, e.g. a sandboxed agent)
    POST /api/modelmistress/v1/completions          uses ABP's base URL and the desktop token as its API key; streaming
    POST /api/modelmistress/v1/embeddings           answers stream through. The hub's own token never leaves ABP.

Reading uses the dashboard's normal auth; anything that changes the hub needs the desktop dashboard token. The relay
takes the desktop token as X-Dashboard-Token or as an OpenAI-style `Authorization: Bearer` key.
"""
from __future__ import annotations

import asyncio
import hmac
import os
from typing import Any, Callable, Optional

from fastapi import Body, Depends, FastAPI, Header, HTTPException


def register(app: FastAPI, read_auth: Callable, write_auth: Callable) -> None:
    from bot import db
    from bot.modelmistress import harness, misty
    from bot.modelmistress.client import MMError

    read = [Depends(read_auth)]
    write = [Depends(write_auth)]

    async def run(fn, *args, **kwargs) -> Any:
        try:
            return await asyncio.to_thread(fn, *args, **kwargs)
        except MMError as exc:
            code = 503 if exc.code == "unavailable" else (exc.status if exc.status and exc.status < 500 else 502)
            raise HTTPException(status_code=code, detail=str(exc)) from exc

    def need(payload: dict, key: str) -> str:
        value = str(payload.get(key) or "").strip()
        if not value:
            raise HTTPException(status_code=400, detail=f"{key} is required")
        return value

    @app.get("/api/modelmistress/hub", dependencies=read)
    async def modelmistress_hub():
        from bot.modelmistress import supervisor

        return await asyncio.to_thread(supervisor.status)

    @app.get("/api/modelmistress/status", dependencies=read)
    async def modelmistress_status(peer: str = ""):
        return await run(harness.status, peer)

    @app.get("/api/modelmistress/models", dependencies=read)
    async def modelmistress_models(peer: str = "", refresh: bool = False):
        return {"models": await run(harness.models, peer, refresh=refresh)}

    @app.get("/api/modelmistress/jobs", dependencies=read)
    async def modelmistress_jobs():
        return {"jobs": await run(harness.jobs)}

    @app.post("/api/modelmistress/pull", dependencies=write)
    async def modelmistress_pull(payload: dict = Body(...)):
        model = need(payload, "model")
        db.log_audit(actor="dashboard", action="modelmistress_pull", detail=model[:500])
        return await run(harness.pull, model, wait=bool(payload.get("wait")), source=payload.get("source") or None)

    @app.post("/api/modelmistress/load", dependencies=write)
    async def modelmistress_load(payload: dict = Body(...)):
        model = need(payload, "model")
        options = {k: payload[k] for k in ("ctx_size", "gpu_layers", "parallel", "threads", "embeddings", "reranking", "reload")
                   if payload.get(k) is not None}
        db.log_audit(actor="dashboard", action="modelmistress_load", detail=model[:500])
        return await run(harness.load, model, **options)

    @app.post("/api/modelmistress/unload", dependencies=write)
    async def modelmistress_unload(payload: dict = Body(...)):
        model = need(payload, "model")
        db.log_audit(actor="dashboard", action="modelmistress_unload", detail=model[:500])
        return await run(harness.unload, model)

    @app.get("/api/modelmistress/misty/status", dependencies=read)
    async def misty_status():
        return await run(misty.status)

    @app.get("/api/modelmistress/misty/search", dependencies=read)
    async def misty_search(q: str = "", k: int = 6, collection: str = ""):
        if not q.strip():
            raise HTTPException(status_code=400, detail="q is required")
        return await run(misty.search, q, k=k, collection=collection)

    @app.get("/api/modelmistress/misty/setup", dependencies=read)
    async def misty_setup_plan():
        return await run(misty.setup_plan)

    @app.post("/api/modelmistress/misty/ask", dependencies=write)
    async def misty_ask(payload: dict = Body(...)):
        text = need(payload, "input")
        db.log_audit(actor="dashboard", action="misty_ask", detail=text[:500])
        rag = payload.get("rag")
        return await run(misty.ask, text, session=str(payload.get("session") or ""), role=str(payload.get("role") or ""),
                         rag=None if rag is None else bool(rag), collection=str(payload.get("collection") or ""),
                         no_tools=bool(payload.get("no_tools")), new_session=bool(payload.get("new_session")))

    @app.post("/api/modelmistress/misty/ingest", dependencies=write)
    async def misty_ingest(payload: dict = Body(...)):
        path = need(payload, "path")
        db.log_audit(actor="dashboard", action="misty_ingest", detail=path[:500])
        return await run(misty.ingest, path, collection=str(payload.get("collection") or ""))

    @app.post("/api/modelmistress/misty/setup", dependencies=write)
    async def misty_setup_run(payload: dict = Body(default={})):
        install = payload.get("install") or ["default"]
        if not isinstance(install, list) or not all(isinstance(i, str) for i in install):
            raise HTTPException(status_code=400, detail="install must be a list of component names")
        db.log_audit(actor="dashboard", action="misty_setup", detail=",".join(install)[:500])
        return await run(misty.setup_run, install)

    @app.post("/api/modelmistress/misty/doctor", dependencies=write)
    async def misty_doctor():
        return await run(misty.doctor)

    relay = [Depends(relay_auth)]

    @app.get("/api/modelmistress/v1/models", dependencies=relay)
    async def modelmistress_relay_models():
        return await _relay("GET", "/v1/models", None)

    @app.post("/api/modelmistress/v1/chat/completions", dependencies=relay)
    async def modelmistress_relay_chat(payload: dict = Body(...)):
        return await _relay("POST", "/v1/chat/completions", payload)

    @app.post("/api/modelmistress/v1/completions", dependencies=relay)
    async def modelmistress_relay_completions(payload: dict = Body(...)):
        return await _relay("POST", "/v1/completions", payload)

    @app.post("/api/modelmistress/v1/embeddings", dependencies=relay)
    async def modelmistress_relay_embeddings(payload: dict = Body(...)):
        return await _relay("POST", "/v1/embeddings", payload)


def relay_auth(x_dashboard_token: Optional[str] = Header(default=None), authorization: Optional[str] = Header(default=None)) -> None:
    """The desktop token, as X-Dashboard-Token or as an OpenAI client's `Authorization: Bearer` key."""
    expected = os.environ.get("DASHBOARD_TOKEN")
    if not expected:
        raise HTTPException(status_code=503, detail="DASHBOARD_TOKEN is not set in .env")
    supplied = x_dashboard_token or (authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else "")
    if not supplied or not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(status_code=401, detail="invalid dashboard token")


async def _relay(method: str, path: str, body: Optional[dict]) -> Any:
    """One request to the local hub with ABP's own credentials; a streamed answer streams through unchanged."""
    import httpx
    from fastapi.responses import JSONResponse, StreamingResponse

    from bot.modelmistress import client

    hub = await asyncio.to_thread(client.find)
    if hub is None:
        raise HTTPException(status_code=503, detail="the ModelMistress hub is not running")
    url, headers = hub.url + path, client._headers(hub)
    if body and body.get("stream"):
        http = httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=10.0))
        try:
            upstream = await http.send(http.build_request(method, url, json=body, headers=headers), stream=True)
        except httpx.HTTPError as exc:
            await http.aclose()
            raise HTTPException(status_code=502, detail=f"the ModelMistress hub is not reachable: {exc}") from exc

        async def chunks():
            try:
                async for part in upstream.aiter_raw():
                    yield part
            finally:
                await upstream.aclose()
                await http.aclose()
        return StreamingResponse(chunks(), status_code=upstream.status_code,
                                 media_type=upstream.headers.get("content-type", "text/event-stream"),
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
    async with httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=10.0)) as http:
        try:
            r = await http.request(method, url, json=body, headers=headers)
        except httpx.HTTPError as exc:
            raise HTTPException(status_code=502, detail=f"the ModelMistress hub is not reachable: {exc}") from exc
    try:
        data = r.json() if r.content else None
    except ValueError:
        data = {"error": {"message": r.text[:2000]}}
    return JSONResponse(data, status_code=r.status_code)
