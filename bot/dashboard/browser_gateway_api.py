"""`/api/browser/v1/*` - the OpenAI-compatible model gateway (bot/browser_gateway.py) and the web-session admin routes.

Auth: the desktop dashboard token, sent either as `X-Dashboard-Token` or as an OpenAI-style `Authorization: Bearer` (so any OpenAI client,
and providers.yaml's `api_key_env: DASHBOARD_TOKEN`, work unchanged). A paired browser's own key is NOT accepted here: the extension can
ask to be *used* as a model, but cannot spend the desktop's models or providers.
"""
from __future__ import annotations

import asyncio
import hmac
import os
from typing import Optional

from fastapi import Body, Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse, Response, StreamingResponse

from bot import browser_bridge as bb, db, privacy, voice
from bot import browser_gateway as gw

NAMESPACES = gw.RESERVED_PROVIDERS


def _gateway_auth(x_dashboard_token: Optional[str] = Header(default=None), authorization: Optional[str] = Header(default=None)) -> None:
    expected = os.environ.get("DASHBOARD_TOKEN")
    if not expected:
        raise HTTPException(status_code=503, detail="DASHBOARD_TOKEN is not set in .env")
    supplied = x_dashboard_token or (authorization[7:].strip() if authorization and authorization.lower().startswith("bearer ") else "")
    if supplied and hmac.compare_digest(supplied.encode(), expected.encode()):
        return
    if supplied:
        # an integration key with models:use (bot/integrations.py); the gate already held it to that scope's routes
        from bot import integrations
        scopes = integrations.scopes_for(supplied)
        if scopes is not None and "models:use" in scopes:
            return
    raise HTTPException(status_code=401, detail="invalid dashboard token (or an integration key without models:use)")


def _error(exc: gw.GatewayError) -> JSONResponse:
    return JSONResponse(exc.body(), status_code=exc.status)


def register(app: FastAPI, strict_auth) -> None:
    gdep = [Depends(_gateway_auth)]
    dep = [Depends(strict_auth)]

    async def _chat(request: Request, body: dict, ns: Optional[str]):
        if ns:
            model = str(body.get("model") or "")
            body = {**body, "model": model if model.startswith(f"{ns}/") else f"{ns}/{model}"}
        sensitive = request.headers.get("x-abp-sensitive", "").lower() in ("1", "true", "yes") or bool((body.get("metadata") or {}).get("sensitive"))
        try:
            kind, result = await gw.gateway.chat(body, sensitive=sensitive)
        except gw.GatewayError as exc:
            return _error(exc)
        if kind == "json":
            return JSONResponse(result)
        return StreamingResponse(result, media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/api/browser/v1/chat/completions", dependencies=gdep)
    async def v1_chat(request: Request, body: dict = Body(...)):
        return await _chat(request, body, None)

    @app.post("/api/browser/v1/{ns}/chat/completions", dependencies=gdep)
    async def v1_chat_ns(ns: str, request: Request, body: dict = Body(...)):
        if ns not in NAMESPACES:
            raise HTTPException(status_code=404, detail="unknown model namespace")
        return await _chat(request, body, ns)

    @app.get("/api/browser/v1/models", dependencies=gdep)
    async def v1_models():
        return await gw.gateway.models()

    @app.get("/api/browser/v1/{ns}/models", dependencies=gdep)
    async def v1_models_ns(ns: str):
        if ns not in NAMESPACES:
            raise HTTPException(status_code=404, detail="unknown model namespace")
        allm = await gw.gateway.models()
        pre = f"{ns}/"
        return {"object": "list", "data": [{**m, "id": m["id"][len(pre):]} for m in allm["data"] if m["id"].startswith(pre)]}

    @app.post("/api/browser/v1/embeddings", dependencies=gdep)
    async def v1_embeddings(body: dict = Body(...)):
        try:
            return JSONResponse(await gw.gateway.embeddings(body))
        except gw.GatewayError as exc:
            return _error(exc)

    def _sensitive(request: Request) -> bool:
        return request.headers.get("x-abp-sensitive", "").lower() in ("1", "true", "yes")

    def _voice_ready(kind: str, request: Request) -> None:
        """Speech runs on the engine set up for voice messages (Agents page, Voice & chat apps); refuse plainly when there is none
        or when it would send the content somewhere it may not go."""
        what = "speech to text" if kind == "stt" else "text to speech"
        if not (voice.stt_enabled() if kind == "stt" else voice.tts_enabled()):
            raise gw.GatewayError(503, f"{what} is not set up", code="voice_not_configured", kind="api_error",
                                  hint="choose an engine on the ABP Agents page, Voice & chat apps")
        host = voice.leaves_the_machine(kind)
        if host and privacy.enabled():
            raise gw.GatewayError(403, f"privacy mode is on, and {what} is set to use {host}", code="egress_blocked",
                                  hint="choose an engine that runs on this computer")
        if host and _sensitive(request):
            raise gw.GatewayError(403, f"this request is marked sensitive, and {what} is set to use {host}", code="egress_blocked",
                                  hint="choose an engine that runs on this computer")

    @app.post("/api/browser/v1/audio/transcriptions", dependencies=gdep)
    async def v1_transcriptions(request: Request, file: UploadFile = File(...), model: str = Form(""),
                                response_format: str = Form("json")):
        """`model` is accepted because every client sends one; the configured engine decides which model runs."""
        try:
            await asyncio.to_thread(_voice_ready, "stt", request)
            if response_format not in ("json", "text"):
                raise gw.GatewayError(400, f"response_format {response_format!r} is not supported; use json or text", code="unsupported_format")
            limit = voice.max_bytes()
            audio = await file.read(limit + 1)
            if not audio:
                raise gw.GatewayError(400, "the audio file is empty", code="empty_audio")
            if len(audio) > limit:
                raise gw.GatewayError(413, f"the audio file is larger than the {limit:,} bytes allowed", code="audio_too_large",
                                      hint="raise the longest voice message on the ABP Agents page, Voice & chat apps")
            mime = file.content_type or "application/octet-stream"
            try:
                text = await voice.transcribe(audio, mime, filename=voice.audio_name(file.filename or "", mime))
            except voice.VoiceError as exc:
                raise gw.GatewayError(502, str(exc), code="transcription_failed", kind="api_error") from exc
        except gw.GatewayError as exc:
            return _error(exc)
        return PlainTextResponse(text) if response_format == "text" else JSONResponse({"text": text})

    @app.post("/api/browser/v1/audio/speech", dependencies=gdep)
    async def v1_speech(request: Request, body: dict = Body(...)):
        """Answers in the format asked for, or in the configured one when none is asked for."""
        try:
            await asyncio.to_thread(_voice_ready, "tts", request)
            text, fmt = body.get("input"), str(body.get("response_format") or "").lower()
            if not isinstance(text, str) or not text.strip():
                raise gw.GatewayError(400, "input is required (the text to speak)", code="missing_input")
            if len(text.strip()) > voice.MAX_TTS_CHARS:
                raise gw.GatewayError(400, f"input is longer than {voice.MAX_TTS_CHARS:,} characters; send it in parts", code="input_too_long")
            if fmt and fmt not in voice.tts_formats():
                raise gw.GatewayError(400, f"the configured speech engine cannot make {fmt!r}; it makes {', '.join(voice.tts_formats())}",
                                      code="unsupported_format")
            try:
                audio, mime, ext = await voice.synthesize(text, fmt=fmt, voice=str(body.get("voice") or ""))
            except voice.VoiceError as exc:
                raise gw.GatewayError(502, str(exc), code="speech_failed", kind="api_error") from exc
        except gw.GatewayError as exc:
            return _error(exc)
        return Response(audio, media_type=mime, headers={"Content-Disposition": f'inline; filename="speech.{ext}"'})

    @app.get("/api/browser/models/catalog", dependencies=dep)
    async def models_catalog(task: Optional[str] = None):
        return {"models": await gw.gateway.local_catalog(task)}

    @app.post("/api/browser/models/{model_id}/load", dependencies=dep)
    async def models_load(model_id: str):
        """Loading downloads and compiles real model weights in the browser - can take minutes on a first run, hence the
        long deadline. Progress itself is only shown in the extension's own options page (Models); this just waits."""
        try:
            result = await bb.bridge.call("llm.load", {"id": model_id}, deadline_ms=15 * 60_000)
        except bb.BridgeError as exc:
            return _error(gw.from_bridge(exc))
        await __import__("asyncio").to_thread(db.log_audit, "dashboard", "model_load", model_id)
        return result

    @app.get("/api/browser/web/adapters", dependencies=dep)
    async def web_adapters():
        return {"adapters": await gw.gateway.web_adapters(), "connected": bb.bridge.connected()}

    @app.post("/api/browser/web/{adapter}/selftest", dependencies=dep)
    async def web_selftest(adapter: str):
        try:
            result = await bb.bridge.call("web.selftest", {"adapter": adapter}, deadline_ms=120_000)
        except bb.BridgeError as exc:
            return _error(gw.from_bridge(exc))
        await __import__("asyncio").to_thread(db.log_audit, "dashboard", "web_selftest", adapter)
        return result

    @app.post("/api/browser/gateway/register", dependencies=dep)
    async def gateway_register(request: Request):
        port = request.url.port or 8787
        return gw.register_providers(port)
