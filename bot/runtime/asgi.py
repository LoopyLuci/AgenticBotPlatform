"""What every API app (the dashboard and each unit) needs around its routes: answers to bad input, a JSON answer to a crash, and middleware.

Bad input. Most write routes read their body as `body["name"]` or `int(body.get("port"))`. A missing or wrong field then
raised KeyError or ValueError and the caller got a 500, as if ABP had broken. `install_error_handlers` answers 400 and
says which field, but only when the error came from the route function itself reading the caller's body. An error from
anything the route called is ABP's own fault and stays a 500 with its traceback.

Middleware. `@app.middleware("http")` runs every request through an extra task per middleware, and one crash was logged
once per layer. `HttpGate` and `DefaultHeaders` are plain ASGI: no task, and one traceback.
"""
from __future__ import annotations

import inspect
import json
import logging
from typing import Any, Awaitable, Callable, Optional

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from starlette.datastructures import MutableHeaders

logger = logging.getLogger(__name__)

_INNER = ("<listcomp>", "<setcomp>", "<dictcomp>", "<genexpr>")   # a comprehension is a frame of its own (3.11)


def _constants(code: Any) -> set:
    found: set = set()
    stack = list(code.co_consts)
    while stack:
        c = stack.pop()
        if isinstance(c, (tuple, frozenset)):
            stack.extend(c)
        elif isinstance(c, str):
            found.add(c)
        elif hasattr(c, "co_consts") and c.co_name in _INNER:
            stack.extend(c.co_consts)
    return found


def bad_input(endpoint: Any, exc: BaseException) -> Optional[str]:
    """What was wrong with the caller's body, or None when the error is not about the body."""
    code = getattr(inspect.unwrap(endpoint), "__code__", None) if endpoint is not None else None
    if code is None:
        return None
    frame, tb = None, exc.__traceback__
    while tb is not None:
        here = tb.tb_frame.f_code
        if here is code:
            frame = tb.tb_frame
        elif frame is not None and isinstance(exc, json.JSONDecodeError) and here is Request.json.__code__:
            return "the request body is not valid JSON"
        elif frame is not None and not (here.co_filename == code.co_filename and here.co_name in _INNER):
            return None                                            # raised by something the route called
        tb = tb.tb_next
    if frame is None:
        return None
    params = code.co_varnames[:code.co_argcount + code.co_kwonlyargcount]
    bodies = [v for v in (frame.f_locals.get(p) for p in params) if isinstance(v, (dict, list))]
    if not bodies:
        return None
    if isinstance(exc, KeyError):
        key = exc.args[0] if exc.args else None
        # a name the route's own code spells out, and the body lacks; anything else is a lookup in ABP's own data
        if isinstance(key, str) and key in _constants(code) and not any(isinstance(b, dict) and key in b for b in bodies):
            return f"'{key}' is required"
        return None
    if isinstance(exc, AttributeError):                            # {"name": 5} where the route calls name.strip()
        got = getattr(exc, "obj", None)
        if got is not None and any(v is got for b in bodies for v in (b.values() if isinstance(b, dict) else b)):
            return f"a field has the wrong kind of value: {type(got).__name__} was sent"
        return None
    if isinstance(exc, TypeError) and "argument must be" not in str(exc):
        return None                                                # only int(...) / float(...) of what was sent
    return f"a field has the wrong kind of value: {exc}"


def install_error_handlers(app: FastAPI) -> None:
    async def maybe_bad_input(request: Request, exc: Exception) -> Response:
        why = bad_input(request.scope.get("endpoint"), exc) if request.scope["type"] == "http" else None
        if why is None:
            raise exc
        logger.info("%s %s refused: %s", request.method, request.url.path, why)
        return JSONResponse({"detail": why}, status_code=400)

    async def crashed(_request: Request, exc: Exception) -> Response:
        return JSONResponse({"detail": str(exc) or type(exc).__name__}, status_code=500)

    for kind in (KeyError, ValueError, TypeError, AttributeError):
        app.add_exception_handler(kind, maybe_bad_input)
    app.add_exception_handler(Exception, crashed)


class HttpGate:
    """Runs `check(request)` before a request: a response from it is sent instead, None lets the request through.
    A check that lets a request through must not have read its body."""

    def __init__(self, app: Any, check: Callable[[Request], Awaitable[Optional[Response]]]) -> None:
        self.app, self.check = app, check

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        answer = await self.check(Request(scope, receive)) if scope["type"] == "http" else None
        await (answer or self.app)(scope, receive, send)


class DefaultHeaders:
    """Adds `headers()` to every response that does not set them itself."""

    def __init__(self, app: Any, headers: Callable[[], dict[str, str]]) -> None:
        self.app, self.headers = app, headers

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def with_headers(message: Any) -> None:
            if message["type"] == "http.response.start":
                message.setdefault("headers", [])
                have = MutableHeaders(scope=message)
                for name, value in self.headers().items():
                    have.setdefault(name, value)
            await send(message)

        await self.app(scope, receive, with_headers)
