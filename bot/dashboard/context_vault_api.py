"""The context vault over HTTP: its tiers, counters, recent items and switches.

    GET /api/context-vault/status          enabled, per-tier items and bytes, counters, hit rate, the switches
    PUT /api/context-vault/settings        {enabled, inject_for_local, capture: {kind: bool}} (audited)
    GET /api/context-vault/items?kind=&limit=   what is stored (no bodies)
"""
from __future__ import annotations

import asyncio
from typing import Callable

from fastapi import Body, Depends, FastAPI, HTTPException, Query


def _switches() -> dict:
    from bot import context_vault

    cfg = context_vault.settings.load()
    return {"enabled": bool(cfg["enabled"]), "inject_for_local": bool(cfg["inject_for_local"]),
            "capture": {k: v for k, v in cfg["capture"].items() if isinstance(v, bool)}}


def check_change(values: dict) -> dict[tuple[str, ...], bool]:
    """A change of the switches as config edits; ValueError for anything that is not one of them."""
    kinds = set(_switches()["capture"])
    out: dict[tuple[str, ...], bool] = {}
    for k, v in values.items():
        if k in ("enabled", "inject_for_local") and isinstance(v, bool):
            out[("context_vault", k)] = v
        elif k == "capture" and isinstance(v, dict) and set(v) <= kinds and all(isinstance(x, bool) for x in v.values()):
            out.update({("context_vault", "capture", kk): vv for kk, vv in v.items()})
        else:
            raise ValueError(f"not a context-vault switch, or not true or false: {k}")
    return out


def register(app: FastAPI, require_token: Callable) -> None:
    dep = [Depends(require_token)]

    def _status() -> dict:
        from bot import context_vault

        v = context_vault.get_vault()
        if v is None:
            cfg = context_vault.settings.load()
            return {"enabled": False, "items": 0, "tiers": [
                {"name": t.get("name"), "volatile": t.get("kind") == "ram", "items": 0, "bytes": 0,
                 "max_bytes": t.get("max_bytes") or 0, "path": t.get("path") or ""} for t in cfg.get("tiers") or []],
                "counters": {}, "hit_rate": None}
        return v.stats()

    @app.get("/api/context-vault/status", dependencies=dep)
    async def cv_status():
        return await asyncio.to_thread(lambda: {**_status(), "switches": _switches()})

    @app.put("/api/context-vault/settings", dependencies=dep)
    async def cv_settings(body: dict = Body(...)):
        from bot import context_vault, db
        from bot.config import config

        try:
            changes = check_change(body)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from e
        await asyncio.to_thread(config.set_values, changes, "context_vault")
        await asyncio.to_thread(context_vault.reset)      # the running vault is closed; the next use opens one with these settings
        db.log_audit(actor="dashboard", action="context_vault_settings",
                     detail=", ".join(f"{'.'.join(k[1:])}={v}" for k, v in changes.items())[:300])
        return {**await asyncio.to_thread(_status), "switches": _switches()}

    @app.get("/api/context-vault/items", dependencies=dep)
    async def cv_items(kind: str = Query(""), limit: int = Query(50, ge=1, le=500)):
        def go():
            from bot import context_vault

            v = context_vault.get_vault()
            return {"items": v.list_items(limit, kind or None) if v else []}
        return await asyncio.to_thread(go)
