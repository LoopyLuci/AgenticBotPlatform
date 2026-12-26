"""Workflows and their runs, in ABP's main database (so in every backup). A run keeps its own copy of the workflow: changing or
deleting the workflow does not change what is already under way."""
from __future__ import annotations

import json
import time
import uuid
from typing import Any, Optional

from bot import db
from bot.workflows import spec as sp
from bot.workflows.spec import WorkflowError

KEEP_RUNS = 50
MIN_EVERY = 5
MAX_EVERY = 60 * 24 * 366
MAX_INPUT = 20_000
LIVE = ("running", "waiting")


def _conn():
    conn = db.get_conn()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS workflows (
            id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL UNIQUE, spec TEXT NOT NULL, every_minutes INTEGER NOT NULL DEFAULT 0,
            every_input TEXT NOT NULL DEFAULT '', next_at REAL, created_at REAL NOT NULL, updated_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS workflow_runs (
            id TEXT PRIMARY KEY, workflow_id INTEGER NOT NULL, name TEXT NOT NULL, spec TEXT NOT NULL, input TEXT NOT NULL, status TEXT NOT NULL,
            started_by TEXT NOT NULL, started_at REAL NOT NULL, finished_at REAL);
        CREATE INDEX IF NOT EXISTS idx_workflow_runs ON workflow_runs (workflow_id, started_at);
        CREATE TABLE IF NOT EXISTS workflow_steps (
            run_id TEXT NOT NULL, step_id TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', outcome TEXT, output TEXT NOT NULL DEFAULT '',
            error TEXT NOT NULL DEFAULT '', untrusted INTEGER NOT NULL DEFAULT 0, wake_at REAL, tries INTEGER NOT NULL DEFAULT 0,
            started_at REAL, finished_at REAL, PRIMARY KEY (run_id, step_id));
    """)
    return conn


def _all(sql: str, *args: Any) -> list[dict]:
    return [dict(r) for r in _conn().execute(sql, args).fetchall()]


def _do(*statements: tuple) -> int:
    """Run the statements as one change; returns the rows the last one touched."""
    conn = _conn()
    with db._lock:
        n = 0
        try:
            for sql, *args in statements:
                n = conn.execute(sql, args).rowcount
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
        return n


# ---- workflows ------------------------------------------------------------------------------------------------------------------
def _workflow(row: dict) -> dict:
    return {**row, "spec": json.loads(row["spec"])}


def get(wid: int) -> dict:
    rows = _all("SELECT * FROM workflows WHERE id=?", wid)
    if not rows:
        raise KeyError(wid)
    return _workflow(rows[0])


def listing() -> list[dict]:
    """Every workflow with its last run and how many of its runs wait for an answer."""
    last = {r["workflow_id"]: r for r in _all("SELECT workflow_id, id, status, MAX(started_at) AS started_at, finished_at FROM workflow_runs GROUP BY workflow_id")}
    asking = {r["workflow_id"]: r["n"] for r in _all(
        "SELECT r.workflow_id, COUNT(*) AS n FROM workflow_steps s JOIN workflow_runs r ON r.id = s.run_id "
        "WHERE s.status='waiting' AND s.wake_at IS NULL AND r.status IN ('running','waiting') GROUP BY r.workflow_id")}
    out = []
    for row in _all("SELECT * FROM workflows ORDER BY name COLLATE NOCASE"):
        w = _workflow(row)
        out.append({**{k: w[k] for k in ("id", "name", "every_minutes", "next_at", "updated_at")}, "steps": len(w["spec"]["steps"]),
                    "last_run": last.get(w["id"]), "asking": asking.get(w["id"], 0)})
    return out


def save(body: dict, wid: Optional[int] = None) -> dict:
    """Make a workflow, or change one. Everything is checked before anything is written."""
    old = get(wid) if wid is not None else {"every_minutes": 0, "next_at": None}
    name = str(body.get("name") or "").strip()[:80]
    if not name:
        raise WorkflowError("A workflow needs a name")
    spec = sp.clean(body.get("spec"))
    every, text = body.get("every_minutes") or 0, body.get("every_input") or ""
    if not isinstance(every, int) or isinstance(every, bool) or (every and not MIN_EVERY <= every <= MAX_EVERY):
        raise WorkflowError(f"Repeat every {MIN_EVERY} minutes or more, or 0 for never")
    if not isinstance(text, str) or len(text) > MAX_INPUT:
        raise WorkflowError(f"The input is longer than {MAX_INPUT} characters")
    if _all("SELECT 1 FROM workflows WHERE name=? COLLATE NOCASE AND id IS NOT ?", name, wid):
        raise WorkflowError(f"There is already a workflow called {name}")
    now = time.time()
    due = None if not every else old["next_at"] if every == old["every_minutes"] and old["next_at"] else now + every * 60
    if wid is None:
        _do(("INSERT INTO workflows (name, spec, every_minutes, every_input, next_at, created_at, updated_at) VALUES (?,?,?,?,?,?,?)",
             name, json.dumps(spec), every, text, due, now, now))
        wid = _all("SELECT id FROM workflows WHERE name=?", name)[0]["id"]
    else:
        _do(("UPDATE workflows SET name=?, spec=?, every_minutes=?, every_input=?, next_at=?, updated_at=? WHERE id=?",
             name, json.dumps(spec), every, text, due, now, wid))
    return get(wid)


def delete(wid: int) -> None:
    """The workflow and its finished runs. ValueError while a run is under way."""
    get(wid)
    if live_runs(wid):
        raise WorkflowError("A run of this workflow is still under way; stop it first")
    _do(("DELETE FROM workflow_steps WHERE run_id IN (SELECT id FROM workflow_runs WHERE workflow_id=?)", wid),
        ("DELETE FROM workflow_runs WHERE workflow_id=?", wid), ("DELETE FROM workflows WHERE id=?", wid))


def take_due(now: float) -> list[dict]:
    """The workflows whose time has come, each handed out once and set for its next time from now (missed times are not made up)."""
    out = []
    for w in _all("SELECT * FROM workflows WHERE every_minutes > 0 AND next_at <= ?", now):
        if _do(("UPDATE workflows SET next_at=? WHERE id=? AND next_at=?", now + w["every_minutes"] * 60, w["id"], w["next_at"])):
            out.append(_workflow(w))
    return out


# ---- runs -------------------------------------------------------------------------------------------------------------------------
def live_runs(wid: Optional[int] = None) -> list[str]:
    return [r["id"] for r in _all("SELECT id FROM workflow_runs WHERE status IN ('running','waiting') AND (? IS NULL OR workflow_id=?)", wid, wid)]


def new_run(w: dict, text: str, by: str) -> str:
    if not isinstance(text, str) or len(text) > MAX_INPUT:
        raise WorkflowError(f"The input is longer than {MAX_INPUT} characters")
    rid = uuid.uuid4().hex[:16]
    old = [r["id"] for r in _all("SELECT id FROM workflow_runs WHERE workflow_id=? AND status NOT IN ('running','waiting') ORDER BY started_at DESC LIMIT -1 OFFSET ?",
                                 w["id"], KEEP_RUNS - 1)]
    _do(*((sql, x) for x in old for sql in ("DELETE FROM workflow_steps WHERE run_id=?", "DELETE FROM workflow_runs WHERE id=?")),
        *(("INSERT INTO workflow_steps (run_id, step_id) VALUES (?,?)", rid, s["id"]) for s in w["spec"]["steps"]),
        ("INSERT INTO workflow_runs (id, workflow_id, name, spec, input, status, started_by, started_at) VALUES (?,?,?,?,?,'running',?,?)",
         rid, w["id"], w["name"], json.dumps(w["spec"]), text, by, time.time()))
    return rid


def run(rid: str) -> dict:
    """The run with its workflow as it was and `steps`: {id: row}."""
    rows = _all("SELECT * FROM workflow_runs WHERE id=?", rid)
    if not rows:
        raise KeyError(rid)
    steps = {s.pop("step_id"): s for s in _all("SELECT * FROM workflow_steps WHERE run_id=?", rid)}
    return {**rows[0], "spec": json.loads(rows[0]["spec"]), "steps": steps}


def runs(wid: int, limit: int = KEEP_RUNS) -> list[dict]:
    return _all("SELECT id, status, started_by, started_at, finished_at FROM workflow_runs WHERE workflow_id=? ORDER BY started_at DESC LIMIT ?", wid, limit)


def set_run(rid: str, status: str) -> None:
    _do(("UPDATE workflow_runs SET status=?, finished_at=? WHERE id=?", status, None if status in LIVE else time.time(), rid))


def move(rid: str, sid: str, frm: str, to: str, **fields: Any) -> bool:
    """Change a step's status only if it is still `frm`. True for the one caller who did it."""
    now = time.time()
    fields |= {"started_at": now} if to in ("running", "waiting") else {"finished_at": now} if to in sp.ENDED else {}
    cols = "".join(f", {k}=?" for k in fields)
    return bool(_do((f"UPDATE workflow_steps SET status=?{cols} WHERE run_id=? AND step_id=? AND status=?", to, *fields.values(), rid, sid, frm)))


def reset_failed(rid: str) -> int:
    return _do(("UPDATE workflow_steps SET status='pending', outcome=NULL, output='', error='', untrusted=0, wake_at=NULL, started_at=NULL, finished_at=NULL "
                "WHERE run_id=? AND status='failed'", rid))


def due_waits(now: float) -> list[tuple[str, str]]:
    return [(r["run_id"], r["step_id"]) for r in _all(
        "SELECT s.run_id, s.step_id FROM workflow_steps s JOIN workflow_runs r ON r.id=s.run_id WHERE s.status='waiting' AND s.wake_at <= ? "
        "AND r.status IN ('running','waiting')", now)]


def cut_off(before: float) -> list[tuple[str, str]]:
    """Steps at work since before `before`."""
    return [(r["run_id"], r["step_id"]) for r in _all(
        "SELECT s.run_id, s.step_id FROM workflow_steps s JOIN workflow_runs r ON r.id=s.run_id WHERE s.status='running' AND r.status IN ('running','waiting') AND s.started_at < ?", before)]
