"""Workflows over HTTP (/api/workflows; bot/workflows). The owner's token only: a workflow makes bots work unattended.

    GET    /api/workflows                       every workflow with its last run and how many questions wait
    POST   /api/workflows                       {name, spec, every_minutes?, every_input?}
    GET / PUT / DELETE /api/workflows/{id}
    POST   /api/workflows/{id}/run              {input?}  ->  {run}
    GET    /api/workflows/{id}/runs
    GET    /api/workflow-runs/{run}             the run, its workflow as it was then, and every step
    POST   /api/workflow-runs/{run}/stop | /go-on
    POST   /api/workflow-runs/{run}/steps/{step}/answer      {yes}
"""
from __future__ import annotations

import asyncio
from typing import Any, Callable

from fastapi import Body, Depends, FastAPI, HTTPException

from bot.workflows import run, store
from bot.workflows.spec import WorkflowError


async def _done(aw) -> Any:
    try:
        return await aw
    except KeyError:
        raise HTTPException(404, "That is no longer here") from None
    except WorkflowError as e:
        raise HTTPException(400, str(e)) from e


async def _t(fn, *a) -> Any:
    return await _done(asyncio.to_thread(fn, *a))


async def _audit(action: str, detail: str) -> None:
    from bot import db

    await asyncio.to_thread(db.log_audit, actor="dashboard", action=action, detail=detail[:500])


def register(app: FastAPI, require_token: Callable) -> None:
    dep = [Depends(require_token)]
    W, R = "/api/workflows", "/api/workflow-runs"

    @app.get(W, dependencies=dep)
    async def workflows_list():
        return {"workflows": await _t(store.listing)}

    @app.post(W, dependencies=dep)
    async def workflows_add(body: dict = Body(...)):
        w = await _t(store.save, body)
        await _audit("workflow_save", w["name"])
        return w

    @app.get(f"{W}/{{wid}}", dependencies=dep)
    async def workflows_get(wid: int):
        return await _t(store.get, wid)

    @app.put(f"{W}/{{wid}}", dependencies=dep)
    async def workflows_change(wid: int, body: dict = Body(...)):
        w = await _t(store.save, body, wid)
        await _audit("workflow_save", w["name"])
        return w

    @app.delete(f"{W}/{{wid}}", dependencies=dep)
    async def workflows_delete(wid: int):
        name = (await _t(store.get, wid))["name"]
        await _t(store.delete, wid)
        await _audit("workflow_delete", name)
        return {"deleted": name}

    @app.post(f"{W}/{{wid}}/run", dependencies=dep)
    async def workflows_run(wid: int, body: dict = Body(default={})):
        return {"run": await _done(run.start(wid, body.get("input") or ""))}

    @app.get(f"{W}/{{wid}}/runs", dependencies=dep)
    async def workflows_runs(wid: int):
        await _t(store.get, wid)
        return {"runs": await _t(store.runs, wid)}

    @app.get(f"{R}/{{rid}}", dependencies=dep)
    async def workflow_run(rid: str):
        return await _t(store.run, rid)

    @app.post(f"{R}/{{rid}}/stop", dependencies=dep)
    async def workflow_run_stop(rid: str):
        await _done(run.stop(rid))
        return await _t(store.run, rid)

    @app.post(f"{R}/{{rid}}/go-on", dependencies=dep)
    async def workflow_run_go_on(rid: str):
        await _done(run.go_on(rid))
        return await _t(store.run, rid)

    @app.post(f"{R}/{{rid}}/steps/{{sid}}/answer", dependencies=dep)
    async def workflow_run_answer(rid: str, sid: str, body: dict = Body(...)):
        if not isinstance(body.get("yes"), bool):
            raise HTTPException(400, "Answer with yes: true or false")
        await _done(run.decide(rid, sid, body["yes"]))
        return await _t(store.run, rid)
