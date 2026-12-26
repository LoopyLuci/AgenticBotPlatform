"""Meeting notes over HTTP (/api/meetings; bot/meetings). The owner's token only: these are other people's words.

    GET    /api/meetings                        the list, the settings, and what a recording needs to be heard
    POST   /api/meetings?filename=&title=       the file itself as the body: a recording, or a transcript (.txt .md .vtt .srt)
    POST   /api/meetings/text                   {title, text}
    PUT    /api/meetings/settings               model, keep_audio, agents_may_read
    GET / PATCH {title} / DELETE /api/meetings/{id}
    POST   /api/meetings/{id}/retry             go on, or write the notes again
    POST   /api/meetings/{id}/stop
    DELETE /api/meetings/{id}/audio
    GET    /api/meetings/{id}/markdown          {markdown}
"""
from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Callable

from fastapi import Body, Depends, FastAPI, HTTPException, Query, Request

from bot import fsutil
from bot.meetings import store, work

MAX_AUDIO = 4 * 1024 ** 3
MAX_TEXT = 5 * 1024 ** 2


async def _t(fn, *a, **kw):
    try:
        return await asyncio.to_thread(fn, *a, **kw)
    except KeyError:
        raise HTTPException(404, "that meeting is no longer here") from None
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


async def _start(mid: str) -> dict:
    try:
        return work.start(mid)
    except KeyError:
        raise HTTPException(404, "that meeting is no longer here") from None
    except ValueError as e:
        raise HTTPException(409, str(e)) from e


async def _from_text(title: str, filename: str, raw: bytes) -> dict:
    text = raw.decode("utf-8-sig", "replace") if not raw.startswith((b"\xff\xfe", b"\xfe\xff")) else raw.decode("utf-16", "replace")
    segments = await _t(store.parse_transcript, text, Path(filename).suffix.lower() or ".txt")
    if not segments:
        raise HTTPException(400, "there is no text in that transcript")
    m = await _t(store.create, title, source="text", filename=filename, segments=segments)
    return await _start(m["id"])


def register(app: FastAPI, require_token: Callable) -> None:
    dep = [Depends(require_token)]
    M = "/api/meetings"

    @app.get(M, dependencies=dep)
    async def meetings_list():
        def go():
            from bot import voice
            from bot.video import media

            return {"meetings": [work.seen(m) for m in store.listing()], "settings": store.settings(),
                    "speech": {"ready": voice.stt_enabled(), "sent_to": voice.leaves_the_machine("stt"), "ffmpeg": bool(media.ffmpeg_path())}}
        return await _t(go)

    @app.post(M, dependencies=dep)
    async def meetings_add(request: Request, filename: str = Query(...), title: str = ""):
        suffix = Path(filename).suffix.lower()
        if suffix not in store.TEXT | store.AUDIO:
            raise HTTPException(400, f"ABP cannot read a {suffix or 'nameless'} file here; add a recording or a .txt, .vtt or .srt transcript")
        limit = MAX_TEXT if suffix in store.TEXT else MAX_AUDIO
        if int(request.headers.get("content-length") or 0) > limit:
            raise HTTPException(413, f"that file is larger than {limit // 1024 ** 2} MB")
        if suffix in store.TEXT:
            raw = b""
            async for part in request.stream():
                raw += part
                if len(raw) > limit:
                    raise HTTPException(413, f"that file is larger than {limit // 1024 ** 2} MB")
            return await _from_text(title, filename, raw)
        size = 0
        dest = store.audio_dir() / f"upload-{uuid.uuid4().hex}.part"
        try:
            with await asyncio.to_thread(open, dest, "wb") as f:
                async for part in request.stream():
                    size += len(part)
                    if size > limit:
                        raise HTTPException(413, f"that file is larger than {limit // 1024 ** 2} MB")
                    await asyncio.to_thread(f.write, part)
            if not size:
                raise HTTPException(400, "that file is empty")
        except BaseException:                      # also when the page went away half-way
            dest.unlink(missing_ok=True)
            raise
        m = await _t(store.create, title, source="audio", filename=filename)
        name = m["id"] + suffix
        await _t(fsutil.replace, dest, dest.with_name(name))
        await _t(store.update, m["id"], audio=name, audio_bytes=size)
        return await _start(m["id"])

    @app.post(f"{M}/text", dependencies=dep)
    async def meetings_add_text(body: dict = Body(...)):
        text = body.get("text")
        if not isinstance(text, str) or len(text) > MAX_TEXT:
            raise HTTPException(400, "send the transcript as text, up to 5 MB")
        return await _from_text(str(body.get("title") or ""), "", text.encode("utf-8", "replace"))

    @app.put(f"{M}/settings", dependencies=dep)
    async def meetings_settings(body: dict = Body(...)):
        new = await _t(store.set_settings, body)
        from bot import db

        await asyncio.to_thread(db.log_audit, actor="dashboard", action="meetings_settings_set", detail=", ".join(f"{k}={v}" for k, v in body.items()))
        return new

    @app.get(f"{M}/{{mid}}", dependencies=dep)
    async def meetings_get(mid: str):
        return work.seen(await _t(store.get, mid))

    @app.patch(f"{M}/{{mid}}", dependencies=dep)
    async def meetings_rename(mid: str, body: dict = Body(...)):
        return work.seen(await _t(store.rename, mid, body.get("title")))

    @app.delete(f"{M}/{{mid}}", dependencies=dep)
    async def meetings_delete(mid: str):
        await _t(store.get, mid)
        await work.stop(mid)
        await _t(store.delete, mid)
        return {"deleted": mid}

    @app.post(f"{M}/{{mid}}/retry", dependencies=dep)
    async def meetings_retry(mid: str):
        return await _start(mid)

    @app.post(f"{M}/{{mid}}/stop", dependencies=dep)
    async def meetings_stop(mid: str):
        await work.stop(mid)
        return work.seen(await _t(store.get, mid))

    @app.delete(f"{M}/{{mid}}/audio", dependencies=dep)
    async def meetings_drop_audio(mid: str):
        if work.running(mid):
            raise HTTPException(409, "the recording is still being worked on")
        return await _t(store.drop_audio, mid)

    @app.get(f"{M}/{{mid}}/markdown", dependencies=dep)
    async def meetings_markdown(mid: str):
        return {"markdown": store.markdown(await _t(store.get, mid))}
