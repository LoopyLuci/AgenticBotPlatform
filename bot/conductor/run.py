"""Orchestration: plan -> board tasks -> workers -> review -> integration -> push queue.

    conductor = Conductor(repo, worker)
    plan = await conductor.plan("add a --json flag to the status command")
    report = await conductor.run(plan, integrate=True)

The plan's tasks run through the existing swarm board runner (bot/swarm/board_run.py): one board task per planned task, with the
plan's deps, scope (worktree, branch and file locks), capacity hint and stable key, pulled by workers with `next`, heartbeated and
requeued by the board as for any swarm. What is new is what a task does inside a step: the **worker** makes a branch, the
**reviewer** checks the diff against the standing rules before anything depends on it, a rejection sends the reasons back to the
worker, and the second rejection escalates the task (board state `review` with an `ESCALATED:` note, then failed with the same
note, plus a row in the conductor's escalation list, which LF5 reads). Tasks that depend on an escalated one never start.

An optional `on_event(event)` observer (sync or async) hears each task's progress - {"kind": "task_start" | "task_review" |
"task_accepted" | "task_escalated", "plan_id", "task_id", "title", "branch", "worktree", "attempt", ...} - so a surface can show the
workers as they go (Local Chat shows them as linked worker sessions). It only watches: what it does never changes the run, and an
observer that fails is logged and ignored.

A worker is any async callable `worker(spec, feedback) -> {"branch", "worktree"?, "start"?, "created"?, "summary"?}` that leaves
its work committed on `spec["branch"]`. `AgentLoopWorker` is the real one (ABP's native agent on a local model, in a worktree);
tests use scripted ones. Models are local only (llm.py); the capacity state decides which tasks wait (capacity:cloud ones).
Nothing here pushes: green work waits in the push queue (store.py) for `approve()`.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

from bot import conductor as conductor_pkg
from bot.conductor import confine, integrator, knowledge, llm, navctx, planner, proof, reviewer, store
from bot.coordination.model import Blocked

logger = logging.getLogger("bot.conductor.run")

Worker = Callable[[dict, str], Awaitable[dict]]



HW_WAIT_S = 1800.0


async def _hw_workers(want: Optional[int]) -> Optional[int]:
    """The run's parallel workers as the hardware guard allows (bot/hwguard): wait while it says pause (up to HW_WAIT_S,
    then one worker), then cap by the current headroom. `want` None = the coordination setting."""
    from bot.hwguard import governor as hw

    if not hw.settings()["govern"].get("factory", True):
        return want
    if want is None:
        from bot import coordination
        want = int(coordination.settings()["swarm_workers"])
    deadline = time.monotonic() + HW_WAIT_S
    while True:
        got = await asyncio.to_thread(hw.cap, "factory", want)
        if got > 0 or time.monotonic() >= deadline:
            return max(1, got)
        await asyncio.sleep(30)

class Escalated(Blocked):
    """The task needs a decision (Claude or the owner): rejected too often, stuck, or a rule question. The board task goes to
    `blocked`; `context` is the minimum to decide on (kind, question, failing check, diff excerpt)."""


class WorkerStuck(RuntimeError):
    """A worker may raise this to say it cannot make progress (the conductor escalates it after the same rejections limit)."""


KINDS = ("rejections", "stuck", "rule_decision", "environment")
ENVIRONMENT = "environment"      # a finding the worker cannot fix (the proof's Python has no pytest): escalated at once, no retry
RULE_QUESTIONS = {"no_feature_removed": "The change removes an existing feature. May it be removed (name which), or must the worker keep it?",
                  "no_deletions": "The change deletes a file the task did not create. May it be deleted, or must the worker keep it?"}


@dataclass
class RunReport:
    plan_id: str
    tasks: dict[str, dict] = field(default_factory=dict)       # task id -> {status, branch, error, rejections}
    accepted: list[str] = field(default_factory=list)          # branches that passed review, in plan order
    escalated: list[str] = field(default_factory=list)
    not_run: list[str] = field(default_factory=list)           # waiting on an escalated or failed dependency
    integration: Optional[dict] = None

    def to_dict(self) -> dict:
        return dict(self.__dict__)


AUTOFIX_COMMIT = "conductor: ruff safe fixes"


def autofix_lint(worktree: Path, base: str) -> list[str]:
    """Apply every SAFE fix ruff offers (never --unsafe-fixes) to the Python files the branch changed since `base`, and commit them
    on the branch as their own commit. Returns the files it changed ([] when nothing changed or ruff cannot run). An unused import,
    the commonest local-model slip, then never costs a review round; what ruff cannot fix safely still reaches the reviewer's ruff
    check as before.

    It fixes the very copy the review's ruff check lints (reviewer.ruff_copy: the branch's committed files and the repository's own
    root config, `--isolated` without one), not the worktree in place: a worktree inside another project would pick up that
    project's ruff config, fix nothing the review flags (2026-10-20: I001 and RUF010 marked [*] still rejected), and the review
    would reject anyway. Fixed files are written back byte for byte."""
    wt = Path(worktree)
    tmp = Path(tempfile.mkdtemp(prefix="abp-conductor-ruff-fix-"))
    try:
        names = integrator._git(wt, "diff", "--name-only", "--diff-filter=AMR", f"{base}..HEAD", check=False).stdout.splitlines()
        py = [n.strip() for n in names if n.strip().endswith(".py") and (wt / n.strip()).is_file()]
        if not py:
            return []
        opts = reviewer.ruff_copy(tmp, wt, "HEAD", py)
        before = {rel: (tmp / rel).read_bytes() for rel in py if (tmp / rel).is_file()}
        subprocess.run([sys.executable, "-m", "ruff", "check", "--fix", "--no-cache", "--quiet", *opts, *before], cwd=tmp,
                       capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
        changed = [rel for rel, data in before.items() if (tmp / rel).read_bytes() != data]
        if not changed:
            return []
        for rel in changed:
            (wt / rel).write_bytes((tmp / rel).read_bytes())
        integrator._git(wt, "add", "--", *changed)
        if integrator._git(wt, "diff", "--cached", "--quiet", check=False).returncode == 0:
            return []
        integrator._git(wt, "commit", "-q", "-m", AUTOFIX_COMMIT)
        return [c.replace("\\", "/") for c in changed]
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        logger.info("conductor: ruff autofix skipped (%s)", exc)
        return []
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


class ProofEnv:
    """The worker's agent environment for its proof: called, the context manager (in this process); `isolate` sends the proof
    to a child process instead (bot/conductor/isolated.py), with `settings` and `python` to rebuild it there."""

    def __init__(self, settings: dict, python: str, *, isolate: bool = False):
        self.settings, self.python, self.isolate = settings, python, isolate

    def __call__(self):
        from abp_agenteval import factory

        return factory.agent_environment(self.settings, python=self.python)


async def run_proof(spec: dict, worktree: str, timeout_s: Optional[int] = None, *, base: str = "",
                    env: Optional[Callable[[], Any]] = None) -> Optional[reviewer.Finding]:
    """Check a task's proof and run it in the worker's worktree through the sandbox (conductor/proof.py). None when it passes; a
    finding when it is not an allowed proof (never executed) or fails. `base`: where the branch began (for proof.CHANGED_TESTS);
    `env`: the worker's agent environment, so the proof runs with the interpreter and sandbox grants the worker had."""
    cmd = str((spec.get("proof") or {}).get("command") or "").strip()
    if not cmd:
        return None
    missing = await asyncio.to_thread(proof.missing_targets, cmd, Path(worktree))
    if missing:                 # said plainly: "proof not allowed: ... does not exist" read as a broken proof, not a misplaced test
        elsewhere = [f for f in await asyncio.to_thread(proof.test_files_on_branch, Path(worktree), base) if f not in missing]
        return reviewer.Finding("proof", f"the proof runs {' and '.join(missing)}, which does not exist on your branch: write the "
                                "tests in exactly that file (tests anywhere else are not run)" +
                                (f"; this attempt put tests in {', '.join(elsewhere)} instead" if elsewhere else ""),
                                kind="proof", text=cmd)
    try:
        if getattr(env, "isolate", False):          # a conductor inside ABP itself: the proof's environment stays in a child
            from bot.conductor import isolated

            ok, output = await isolated.proof(cmd, Path(worktree), timeout_s, base=base, settings=env.settings, python=env.python)
        else:
            ok, output = await proof.run(cmd, Path(worktree), timeout_s, base=base, env=env)
    except proof.ProofRefused as exc:
        return reviewer.Finding("proof", f"proof not allowed: {exc}", kind="proof", text=cmd)
    except Exception as exc:  # noqa: BLE001 - a proof that cannot run does not pass
        return reviewer.Finding("proof", f"the proof could not run: {type(exc).__name__}: {exc}"[:300], kind="proof", text=cmd)
    if not ok and proof.NO_PYTEST.search(output):
        # The interpreter, not the worker's code: told to the worker it only invites a hand-rolled test script (2026-10-20).
        return reviewer.Finding("proof", "the proof could not start pytest: the Python it runs with has no pytest installed",
                                kind=ENVIRONMENT, text=output[-600:])
    return None if ok else reviewer.Finding("proof", f"the proof failed: {cmd}", kind="proof", text=output[-600:])


class Conductor:
    def __init__(self, repo: Any, worker: Worker, *, board: Any = None, base: Optional[str] = None, repo_name: str = "abp",
                 model_complete: Optional[reviewer.ModelCall] = None, suite: Optional[list[str]] = None,
                 rerun: Optional[list[str]] = None, workdir: Optional[Path] = None, run_proofs: bool = True, workers: int = 0,
                 model: str = "", on_event: Optional[Callable[[dict], Any]] = None):
        self.repo = Path(repo)
        self.worker = worker
        self.board = board
        self.cfg = conductor_pkg.settings()
        self.model = model                                     # the planner's model (`--model`), ahead of conductor.model
        self.base = base or self.cfg["base_branch"]
        self.repo_name = repo_name
        self.model_complete = model_complete
        self.suite = suite or list(self.cfg["suite_command"])
        self.rerun = rerun
        self.workdir = workdir
        self.run_proofs = run_proofs
        self.workers = int(workers)                            # parallel workers pulling with `next` (0 = the coordination setting)
        self._plan: Optional[planner.Plan] = None
        self._done: dict[str, dict] = {}                       # task id -> accepted result
        self._model_used = ""
        self._mix: dict[str, dict] = {}                        # task id -> the tool mix of its last attempt (navigation visible)
        self.on_event = on_event                               # watches task progress; never changes the run

    async def _emit(self, kind: str, task: planner.PlannedTask, **fields: Any) -> None:
        if self.on_event is None:
            return
        plan = self._plan
        event = {"kind": kind, "plan_id": plan.id if plan else "", "goal": plan.goal if plan else "", "task_id": task.id,
                 "key": task.key, "title": task.title, **fields}
        try:
            out = self.on_event(event)
            if asyncio.iscoroutine(out):
                await out
        except Exception:  # noqa: BLE001 - an observer can never break the run
            logger.debug("conductor: on_event failed for %s", kind, exc_info=True)

    # ----------------------------------------------------------------- plan
    async def plan(self, goal: str, *, context: str = "", replan: bool = False) -> planner.Plan:
        from bot.agent_runtime.state import state_dir

        root = (self.workdir or state_dir("conductor", "worktrees"))
        cctx = navctx.settings(self.cfg)
        extra = ""
        if cctx["use_codeintel"] and (replan or not planner.plan_exists(goal, self.repo)):
            extra = await asyncio.to_thread(navctx.planning_context, self.repo, planner.goal_from(goal, self.repo)[0], self.cfg)
        learned = await asyncio.to_thread(knowledge.planner_block, self.repo_name, planner.goal_from(goal, self.repo)[0], self.cfg)
        km = await asyncio.to_thread(knowledge.km_block, self.repo, self.repo_name, planner.goal_from(goal, self.repo)[0], None, self.cfg)
        context = chr(10).join(c for c in (context, learned, km, extra) if c)
        return await planner.make_plan(goal, repo=self.repo_name, worktree_root=str(root).replace("\\", "/"), context=context,
                                       model=self.model or self.cfg["model"], max_tasks=int(self.cfg["max_tasks"]), root=self.repo, replan=replan,
                                       context_cap=int(cctx["plan_context_chars"]))

    # ------------------------------------------------------------------ run
    async def run(self, plan: planner.Plan, *, integrate: bool = False) -> RunReport:
        from bot.swarm.board_run import Step, SwarmBoard

        self._plan, self._done = plan, {}
        steps = [Step(id=t.id, instance_id=0, role="conductor", label=t.title[:90], prompt=(lambda _deps, tid=t.id: tid), deps=list(t.deps),
                      capacity=t.capacity, scope=t.scope, priority=t.priority, detail=_detail(t, plan),
                      key=t.key) for t in planner.topo_order(plan.tasks)]
        sb = SwarmBoard({"id": f"conductor-{plan.id}"}, plan.goal, f"{plan.id}", self._call)
        if self.board is not None:
            sb.board = self.board
        if self.workers > 0:
            sb.max_workers = self.workers
        sb.max_workers = await _hw_workers(sb.max_workers)
        results = await sb.run(steps)
        report = RunReport(plan_id=plan.id)
        for t in planner.topo_order(plan.tasks):
            out = results.get(t.id)
            if out is None:
                report.not_run.append(t.id)
                report.tasks[t.id] = {"status": "not_run", "why": "a task it depends on did not finish"}
                continue
            row: dict[str, Any] = {"status": out.get("status"), "rejections": store.rejections(plan.id, t.key)}
            if t.id in self._mix:
                row["tools"] = self._mix[t.id]
            if out.get("status") == "success":
                data = _loads(out.get("result"))
                row.update(branch=data.get("branch", ""), review=data.get("verdict", ""))
                report.accepted.append(data.get("branch", ""))
            else:
                row["error"] = out.get("error", "")
                if str(row["error"]).startswith("ESCALATED"):
                    report.escalated.append(t.id)
            report.tasks[t.id] = row
        report.accepted = [b for b in report.accepted if b]
        if integrate and report.accepted and not report.escalated:
            report.integration = await asyncio.to_thread(self.integrate, report.accepted, plan_id=plan.id,
                                                         tasks=[t.id for t in plan.tasks])
        return report

    def integrate(self, branches: list[str], *, plan_id: str = "", tasks: Optional[list[str]] = None) -> dict:
        integ = integrator.Integrator(self.repo, base=self.base, suite=self.suite, rerun=self.rerun, workdir=self.workdir,
                                      suite_timeout_s=float(self.cfg["suite_timeout_s"]), regen_sdk=bool(self.cfg["regen_sdk"]),
                                      shards=int(self.cfg["suite_shards"]), workers=self.cfg["suite_workers"],
                                      max_workers=int(self.cfg["max_workers"]), lock_wait_s=float(self.cfg["suite_lock_wait_s"]),
                                      gate=list(self.cfg["gate_command"]) or None, gate_timeout_s=float(self.cfg["gate_timeout_s"]))
        return integ.integrate(branches, plan_id=plan_id, tasks=tasks or []).to_dict()

    def _proof_env(self) -> Optional[Callable[[], Any]]:
        """The environment a real worker's proof runs in: the conductor's interpreter first on PATH (so `python -m pytest` has the
        project's packages) and the configured sandbox, as before 0b93f5c. None for a worker without a shell mode (scripted test
        workers: the proof runs as configured)."""
        if getattr(self.worker, "shell", "") not in ("none", "sandbox"):
            return None
        from abp_agenteval import factory

        settings = factory.agent_settings(model="proof", shell="none")
        python = str(getattr(self.worker, "python", "") or sys.executable)     # the interpreter the worker's own tests ran with
        return ProofEnv(settings, python, isolate=bool(getattr(self.worker, "isolate", False)))

    # ------------------------------------------------------- one task's work
    async def _call(self, _instance: int, task_id: str) -> str:
        plan = self._plan
        assert plan is not None
        task = next(t for t in plan.tasks if t.id == task_id)
        max_rej = int(self.cfg["max_rejections"])
        spec = {"plan_id": plan.id, "goal": plan.goal, "repo_name": self.repo_name, "id": task.id, "key": task.key, "title": task.title, "detail": task.detail,
                "files": task.files, "proof": task.proof, "branch": task.branch, "worktree": task.worktree, "base": self.base,
                "after": [self._done[d]["branch"] for d in task.deps if d in self._done]}
        feedback = ""
        stuck = attempt = 0
        while True:
            if store.rejections(plan.id, task.key) >= max_rej:
                await self._escalate(plan, task, "rejected twice and no worker attempt left")
            attempt += 1
            await self._emit("task_start", task, attempt=attempt, branch=task.branch, worktree=task.worktree, feedback=bool(feedback))
            try:
                result = await self.worker(dict(spec), feedback)
            except WorkerStuck as exc:
                result = {"branch": task.branch, "empty": True, "summary": str(exc)}
            branch = str(result.get("branch") or spec["branch"])
            if result.get("tool_mix"):
                self._mix[task.id] = {**result["tool_mix"], "attempt": attempt}
            review_base = str(result.get("start") or (spec["after"][-1] if spec["after"] else self.base))
            if result.get("tool_calls") or result.get("tokens"):          # the confined runner's audit trail: every tool call
                store.add_tool_calls(plan.id, task.key, attempt, result.get("tool_calls") or [],
                                     f"tokens={result.get('tokens', 0)} iterations={result.get('iterations', 0)} "
                                     f"stopped={result.get('stopped', '')} shell={result.get('shell', '')}",
                                     tokens=int(result.get("tokens", 0) or 0))
            if result.get("empty"):                                       # nothing to review: the agent produced no change
                stuck += 1
                feedback = ("Your previous attempt changed nothing" + (" (it ran out of steps or time)" if result.get("stopped") else "") +
                            ". Make the smallest change that does the task, and write it with the edit tools.")
                if stuck >= max_rej:
                    self._learn(plan, task, "stuck", attempt, text=str(result.get("summary", "")) or "attempts produced no change")
                    await self._escalate(plan, task, f"stuck: {stuck} attempts produced no change", kind="stuck",
                                         question="The worker keeps ending without a change. Is the task clear enough, or should it be "
                                                  "split, done by hand, or given to a bigger model?",
                                         base=review_base, branch=branch, summary=str(result.get("summary", "")))
                continue
            if self.cfg.get("autofix_lint") and result.get("worktree"):
                fixed = await asyncio.to_thread(autofix_lint, Path(result["worktree"]), review_base)
                if fixed:
                    result["autofixed"] = fixed
            rep = await asyncio.to_thread(
                reviewer.review, self.repo, review_base, branch, created_files=result.get("created") or [],
                allow_delete=result.get("allow_delete") or [], public=bool(self.cfg["public_repo"]),
                private_dir=os.environ.get("ABP_PRIVATE_DIR") or None, run_ruff=bool(self.cfg["check_ruff"]),
                check_reload=bool(self.cfg["check_hotreload"]),
                # scope check: flag (or, when configured, reject) a diff whose callers fall outside the task's own files
                declared_files=list(task.files or []), scope_root=Path(result["worktree"]) if result.get("worktree") else None,
                scope_fail=bool(self.cfg["review_scope"]["fail"]))
            if self.run_proofs:
                cmd = str((spec.get("proof") or {}).get("command") or "")
                why = proof.check(cmd)
                bad = reviewer.Finding("proof", f"proof not allowed: {why}", kind="proof", text=cmd) if why else None
                if bad is None and rep.accepted and result.get("worktree"):
                    bad = await run_proof(spec, str(result["worktree"]), base=review_base, env=self._proof_env())
                if bad:
                    rep.findings.append(bad)
                    rep.checks["proof"] = "fail"
                    rep.verdict = reviewer.REJECT
                elif not rep.accepted:
                    rep.checks["proof"] = "skipped: not run, the review already rejected"
                else:
                    rep.checks["proof"] = "pass"
                if bad is not None and bad.kind == ENVIRONMENT:
                    store.add_review(plan.id, task.key, branch, rep.to_dict())
                    await self._escalate(plan, task, f"the proof cannot run here: {bad.message}", rep, kind=ENVIRONMENT,
                                         question="The proof's Python has no pytest. Give the repository a .venv with pytest "
                                                  "(or reinstall ABP, whose runtime ships pytest), then run the task again.",
                                         base=review_base, branch=branch, summary=str(result.get("summary", "")))
            if rep.accepted and self.cfg["model_review"]:
                await reviewer.model_review(rep, self.repo, goal=plan.goal, complete=self.model_complete, model=self.cfg["review_model"],
                                            avoid=self.cfg["model"], diff_cap=int(self.cfg["review_diff_cap"]))
            store.add_review(plan.id, task.key, branch, rep.to_dict())
            await self._emit("task_review", task, attempt=attempt, branch=branch, worktree=str(result.get("worktree") or ""),
                             verdict=rep.verdict, summary=str(result.get("summary", ""))[:600],
                             findings=[str(f) for f in rep.findings][:10])
            if rep.accepted:
                navctx.capture(f"Task '{task.title}' was accepted on {branch}: {str(result.get('summary', ''))[:600]}", "task_state",
                               self.repo_name, cfg=self.cfg)
                self._learn(plan, task, "accepted", attempt, text=str(result.get("summary", "")))
                self._done[task.id] = {"branch": branch, "head": rep.head}
                await self._emit("task_accepted", task, attempt=attempt, branch=branch, worktree=str(result.get("worktree") or ""),
                                 head=rep.head, summary=str(result.get("summary", ""))[:600])
                return json.dumps({"branch": branch, "verdict": rep.verdict, "head": rep.head, "summary": result.get("summary", ""),
                                   "checks": rep.checks, "advisory": [str(f) for f in rep.advisory][:10]})
            feedback = rep.feedback()
            navctx.capture(f"Task '{task.title}' attempt {attempt} was rejected by the reviewer: {feedback[:900]}", "review",
                           self.repo_name, cfg=self.cfg)
            self._learn(plan, task, "rejected", attempt, rules=[f.rule for f in rep.findings if getattr(f, "rule", "")], text=feedback)
            if store.rejections(plan.id, task.key) >= max_rej:
                rule = next((f.rule for f in rep.findings if f.rule in RULE_QUESTIONS), "")
                await self._escalate(plan, task, f"{max_rej} review rejections; last: " + feedback.splitlines()[0][:300], rep,
                                     kind="rule_decision" if rule else "rejections", question=RULE_QUESTIONS.get(rule, ""),
                                     base=review_base, branch=branch, summary=str(result.get("summary", "")))

    async def _escalate(self, plan: planner.Plan, task: planner.PlannedTask, reason: str, rep: Optional[reviewer.Review] = None, *,
                        kind: str = "rejections", question: str = "", base: str = "", branch: str = "", summary: str = ""):
        """Stop the task for a decision: a row in the conductor's list (LF5 reads it) and the board task goes to `blocked` with the
        minimum context. Raises Escalated; the swarm runner ends the board task as blocked (not failed, not requeued)."""
        await self._emit("task_escalated", task, reason=reason[:600], escalation_kind=kind, question=question, branch=branch)
        note = f"ESCALATED: {reason}"[:500]
        ctx = await asyncio.to_thread(self._blocked_context, task, reason, rep, kind, question, base, branch or task.branch, summary)
        store.escalate(plan.id, task.key, reason, {"title": task.title, "branch": task.branch,
                                                   "report": rep.to_dict() if rep else None, "blocked": ctx})
        raise Escalated(note, ctx)

    def _learn(self, plan: planner.Plan, task: planner.PlannedTask, outcome: str, attempt: int, *, rules: Optional[list] = None,
               text: str = "") -> None:
        """LF7: one task outcome becomes a lesson the next plan and the next similar task are given."""
        knowledge.record(self.repo_name, plan.id, task.key, task.title, outcome, goal=plan.goal, files=list(task.files or []),
                         attempt=attempt, rules=rules, text=text, cfg=self.cfg)

    def _blocked_context(self, task: planner.PlannedTask, reason: str, rep: Optional[reviewer.Review], kind: str, question: str,
                         base: str, branch: str, summary: str) -> dict:
        diff = ""
        if base and branch:
            try:
                diff = integrator._git(self.repo, "diff", "--no-color", "-U2", f"{base}..{branch}", check=False).stdout
            except Exception:  # noqa: BLE001 - the excerpt is a convenience
                diff = ""
        finding = str(rep.findings[0])[:300] if rep is not None and rep.findings else ""
        failed = [rule for rule, state in (rep.checks if rep is not None else {}).items() if state == "fail"]
        return {"kind": kind, "task": task.title, "branch": branch, "reason": reason[:300],
                "question": question or "The review rejected this task twice. Is the reviewer right? Tell the worker what to change, or "
                                        "accept the change by hand.",
                "failing_check": (", ".join(failed) + (": " if failed and finding else "") + finding)[:400] or summary[:300],
                "diff_excerpt": diff[:1500]}

    # ---------------------------------------------------------------- views
    def status(self) -> dict:
        return status()

    def approve(self, queue_id: str, by: str, note: str = "") -> dict:
        return approve(queue_id, by, note)

    def unblock(self, plan_id: str, task_key: str, by: str, note: str = "") -> dict:
        """A decision on an escalated task: resolve its escalation (its rejection count starts afresh) and put the board task back to
        `open` so the next `run` of the plan picks it up. Boards without a blocked state (AgentSentinel's) are left as they are: there
        the task is `failed` with a BLOCKED: note and the next run re-creates it."""
        if not str(by or "").strip():
            raise ValueError("say who decides (by)")
        esc = store.open_escalation(plan_id, task_key)
        if esc is None:
            raise KeyError(f"no open escalation for {task_key}")
        store.resolve_escalation(esc["id"])
        out: dict[str, Any] = {"escalation": esc["id"], "board": "unchanged"}
        board = self.board
        if board is None:
            from bot import coordination

            board = coordination.get_board()
        for t in board.list_tasks(f"abp/swarm-conductor-{plan_id}", state="blocked", limit=500):
            if t.get("key") == task_key:
                board.unblock(t["id"], by=by, note=note)
                out["board"] = "open"
        return out


def _detail(task: planner.PlannedTask, plan: planner.Plan) -> str:
    return json.dumps({"goal": plan.goal[:500], "detail": task.detail[:1500], "proof": task.proof, "branch": task.branch,
                       "files": task.files})[:15000]


def _loads(text: Any) -> dict:
    try:
        data = json.loads(text) if isinstance(text, str) else text
        return data if isinstance(data, dict) else {}
    except ValueError:
        return {}


# ------------------------------------------------------------ module views
def status() -> dict:
    """The conductor at a glance: the capacity policy, plans, escalations, recent integrations and the push queue."""
    try:
        from bot.capacity import follow

        policy = follow.policy()
    except Exception:  # noqa: BLE001
        policy = {}
    queue = store.list_queue()
    return {"capacity": {"state": policy.get("state"), "cloud_allowed": policy.get("cloud_allowed"),
                         "local_models": policy.get("local_models", [])},
            "models": "local only (ModelMistress first, then Ollama)",
            "plans": store.list_plans(10), "escalations": store.list_escalations(True, 20),
            "integrations": [{k: i.get(k) for k in ("id", "branch", "status", "plan_id", "merged", "flaky", "failed", "note")}
                             for i in store.list_integrations(10)],
            "queue": {"awaiting_approval": [q for q in queue if q["status"] == "awaiting_approval"],
                      "decided": [q for q in queue if q["status"] != "awaiting_approval"][:10]}}


def queue(status_filter: str = "") -> list[dict]:
    return store.list_queue(status_filter)


def approve(queue_id: str, by: str, note: str = "", reject: bool = False) -> dict:
    """Record the owner's (or Claude's) decision on a queued integration branch. Approving does not push: the entry says what
    to push, and the pusher (off by default; `push`) or the approver does it."""
    entry = store.decide(queue_id, "rejected" if reject else "approved", by, note)
    entry["push_command"] = integrator.push_command(entry)
    return entry


# ------------------------------------------------------------ the real worker
class AgentLoopWorker:
    """ABP's native agent on a local model, in its own git worktree and branch. Whatever it changes is committed on the branch.
    `drive` is the call that runs the agent (tests replace it); the default uses abp_agenteval.factory.drive_agent, the headless
    loop LF2 benchmarks, with small-model mode."""

    _agent_lock = proof.ENV_LOCK        # the agent's config overlay and ephemeral environment are process-global: one turn (or proof) at a time

    def __init__(self, repo: Any, *, model: str = "", timeout_s: float = 900, max_iterations: int = 60,
                 drive: Optional[Callable[..., Awaitable[Any]]] = None, shell: str = "none", sandbox_paths: Optional[list[str]] = None,
                 context_cfg: Optional[dict] = None, isolate: bool = False):
        if shell not in ("none", "sandbox"):
            raise ValueError("shell must be 'none' (file + test tools only) or 'sandbox' (run_shell inside an AppContainer, no network)")
        self.repo = Path(repo)
        self.model = model
        self.timeout_s = timeout_s
        self.max_iterations = max_iterations
        self.shell = shell
        self.python = confine.test_python(self.repo)           # the repo's venv when it has pytest, else ABP's runtime (ships pytest)
        if self.python == sys.executable:                      # LF8: a cached venv for the repo's requirements (conductor.buildcache.venvs)
            from bot.conductor import buildcache

            self.python = buildcache.venv_for(self.repo, cfg=context_cfg) or self.python
        self.sandbox_paths = list(sandbox_paths) if sandbox_paths else None
        self.drive = drive or self._drive
        # True inside ABP itself (Local Chat's Factory): the agent turn and the proof run in child processes
        # (bot/conductor/isolated.py), since their environment is process-global and would be the whole server's
        self.isolate = isolate
        self._verified = False
        self._context_ok: set[str] = set()
        self.cfg = context_cfg                                 # the conductor settings (None = read them)
        self._packs: dict[str, tuple] = {}                      # task key -> its context_pack, built once and reused on a retry
        self._rejected: dict[str, list[str]] = {}               # task key -> what the reviewer already rejected
        self._kms: dict[str, str] = {}                          # task key -> its project knowledge module slice (LF7)
        if shell == "sandbox" and not confine.supported():          # refused up front, never degraded to an unconfined shell
            raise confine.SandboxUnavailable("--shell sandbox needs a Windows AppContainer; use --shell none here")

    def prepare(self, spec: dict) -> tuple[Path, str]:
        """The task's worktree on its branch (made from the base, or the branch it builds on); its starting commit."""
        wt = Path(spec["worktree"])
        if not wt.is_dir():
            wt.parent.mkdir(parents=True, exist_ok=True)
            start = (spec.get("after") or [spec.get("base") or "main"])[-1]
            exists = integrator._git(self.repo, "rev-parse", "--verify", "-q", f"refs/heads/{spec['branch']}", check=False).returncode == 0
            if exists:
                integrator._git(self.repo, "worktree", "add", "-q", str(wt), spec["branch"])
            else:
                integrator._git(self.repo, "worktree", "add", "-q", "-b", spec["branch"], str(wt), start)
            for other in (spec.get("after") or [])[:-1]:
                integrator._git(wt, "merge", "--no-ff", "--no-edit", other)
        start_ref = (spec.get("after") or [spec.get("base") or "main"])[-1]
        base = integrator._git(wt, "merge-base", start_ref, "HEAD", check=False).stdout.strip()   # where the branch began, whatever it holds now
        return wt, base or integrator._git(wt, "rev-parse", "HEAD").stdout.strip()

    async def __call__(self, spec: dict, feedback: str) -> dict:
        wt, start = await asyncio.to_thread(self.prepare, spec)
        key = str(spec.get("key") or spec["id"])
        if key not in self._packs:                              # built once per task; a retry reuses it
            text = f"{spec['title']}\n{spec.get('detail') or ''}"
            cap = int(navctx.settings(self.cfg)["pack_tokens"])
            dec = await asyncio.to_thread(navctx.decide_pack, wt, text, list(spec.get("files") or []), cap, self.cfg)
            built = await asyncio.to_thread(navctx.task_pack, wt, text, dec["tokens"], self.cfg) if dec["tokens"] > 0 else ""
            self._packs[key] = (built, dec)
        pack, dec = self._packs[key]
        vault = await asyncio.to_thread(navctx.vault_block, f"{spec['title']} {str(spec.get('detail') or '')[:300]}", self.cfg)
        learned = await asyncio.to_thread(knowledge.task_block, str(spec.get("repo_name") or "abp"), spec["title"],
                                          str(spec.get("detail") or ""), list(spec.get("files") or []),
                                          plan_id=str(spec.get("plan_id") or ""), cfg=self.cfg)
        if key not in self._kms:                                # the project KM slice, chosen once per task
            self._kms[key] = await asyncio.to_thread(knowledge.km_block, wt, str(spec.get("repo_name") or "abp"),
                                                     f"{spec['title']}\n{spec.get('detail') or ''}", list(spec.get("files") or []), self.cfg)
        km = self._kms[key]
        before = await asyncio.to_thread(navctx.usage, wt) if pack else {}
        proof_cmd = str((spec.get("proof") or {}).get("command", "") or "")
        test_files = proof.target_files(proof_cmd)
        files = list(dict.fromkeys([*(spec.get("files") or []), *test_files]))     # the proof's test file is one of the task's files
        nav = navctx.settings(self.cfg)["use_codeintel"]
        prompt = (f"Task: {spec['title']}\n\n{spec.get('detail') or ''}\n\nOverall goal: {spec['goal']}\n"
                  f"Files likely involved: {', '.join(files) or '(find them)'}\n"
                  f"It is done when this passes: {proof.describe(proof_cmd) or '(the tests)'}\n" +
                  (f"Put the tests in exactly {' and '.join(test_files)}: that is the file the check runs, and without it the task is "
                   "rejected. Every test file you add or change is run too. Write them as pytest test functions (def test_...) and run them with "
                   "pytest; do not write a test script of your own.\n" if test_files else "") +
                  "Rules: never remove or rename an existing feature (command, flag, route, tool, page, setting); do not delete files; "
                  "add or update a test for what you change; test only what the task asks for: do not invent expected values, messages "
                  "or formats it does not give (a test that asserts a guess fails for no reason); keep the change small; no unused imports." +
                  ("\nReading code: call outline(path) first and read_symbol / find_symbol for the parts you need; read a whole file "
                   "with read_file only when it is short or you need all of it." if nav else "") +
                  (f"\n\nCode context for this task (pre-fetched; use outline / read_symbol / find_symbol for more instead of reading "
                   f"whole files):\n{pack}" if pack else "") + (f"\n\n{vault}" if vault else "") + (f"\n\n{learned}" if learned else "") + (f"\n\n{km}" if km else "") +
                  (f"\n\nPlan from {spec.get('advisor') or 'the planning agent'} (follow it unless it breaks the rules above):\n{spec['advice']}"
                   if spec.get("advice") else "") +
                  (f"\n\nYour previous attempt was REJECTED by the reviewer. Fix exactly these:\n{feedback}" if feedback else ""))
        if feedback:
            hist = self._rejected.setdefault(key, [])
            earlier = [e for e in hist[-3:] if e != feedback]
            if feedback not in hist:
                hist.append(feedback)
            if earlier:
                prompt += "\n\nEarlier rejections of this task (do not repeat them):\n" + "\n---\n".join(e[:600] for e in earlier)
        if self.shell == "sandbox" and not self._verified:
            if self.isolate:
                from bot.conductor import isolated

                await isolated.verify(wt, self.sandbox_paths or confine.sandbox_paths(self.python))
                self._verified = True
            else:
                await asyncio.to_thread(self._verify_sandbox, wt)
        res = await self.drive(prompt, wt)
        if not isinstance(res, str) and getattr(res, "ok", True) is False and not getattr(res, "tool_calls", None):
            raise llm.WorkerModelError(f"the model did not answer: {str(getattr(res, 'error', '') or 'no reply')[:300]}")
        await asyncio.to_thread(self._commit, wt, spec)
        made = (await asyncio.to_thread(integrator._git, wt, "rev-list", "--count", f"{start}..HEAD", check=False)).stdout.strip()
        out = {"branch": spec["branch"], "worktree": str(wt), "start": start, "shell": self.shell, "empty": made in ("", "0")}
        if isinstance(res, str):
            return {**out, "summary": res[:500]}
        reply = str(getattr(res, "reply", "") or getattr(res, "error", "") or "")
        calls = list(getattr(res, "tool_calls", None) or [])
        mix = navctx.tool_mix(calls)
        mix["context_pack_tokens"] = len(pack) // 4 if pack else 0
        mix["adaptive"] = {k: dec[k] for k in ("adaptive", "tokens", "reason", "files", "bytes") if k in dec}
        if pack:
            mix["codeintel"] = navctx.usage_delta(before, await asyncio.to_thread(navctx.usage, wt))
        return {**out, "tool_mix": mix, "summary": reply[:500], "tool_calls": calls,
                "tokens": int(getattr(res, "tokens", 0) or 0), "iterations": int(getattr(res, "iterations", 0) or 0),
                "stopped": str(getattr(res, "stopped", "") or "")}

    def _check_context(self, ref: str, name: str) -> None:
        """Once per model: a ModelMistress model served with too little context per request (n_ctx / slots) would have
        every longer request refused mid-task ("exceeds the available context size"), so the worker does not start."""
        if not ref.startswith("modelmistress/") or ref in self._context_ok:
            return
        from bot.modelmistress import client as mm
        from bot.modelmistress import guard

        try:
            models = mm.models()
        except Exception:  # noqa: BLE001 - the hub's own error comes with the turn
            return
        from bot import conductor

        need = int((self.cfg or conductor.settings()).get("min_context") or 0)
        problem = guard.context_problem(models, name, need)
        if problem:
            raise llm.WorkerModelError(problem)
        self._context_ok.add(ref)

    def _verify_sandbox(self, wt: Path) -> None:
        with self._agent_lock:
            confine.verify(wt, extra_paths=self.sandbox_paths or confine.sandbox_paths(self.python))
        self._verified = True

    # Python's caches never belong on a task branch (a repository without a .gitignore had them committed, 2026-10-20)
    CACHE_PATHSPECS = (":(exclude,glob)**/__pycache__/**", ":(exclude,glob)**/*.pyc")

    @staticmethod
    def _commit(wt: Path, spec: dict) -> None:
        integrator._git(wt, "add", "-A", "--", ".", *AgentLoopWorker.CACHE_PATHSPECS)
        if integrator._git(wt, "diff", "--cached", "--quiet", check=False).returncode != 0:
            integrator._git(wt, "commit", "-q", "-m", f"{spec['title']}\n\nconductor task {spec['key']}")

    async def _drive(self, prompt: str, wt: Path) -> str:
        from abp_agenteval import factory

        refs = llm.candidates(self.model)
        if not refs:
            raise llm.NoLocalModel("no local model is available (start ModelMistress or Ollama)")
        transport, name = await asyncio.to_thread(llm.transport_for_ref, refs[0])
        await asyncio.to_thread(self._check_context, refs[0], name)
        paths = (self.sandbox_paths or confine.sandbox_paths(self.python)) if self.shell == "sandbox" else None
        if self.isolate:
            from bot.conductor import isolated

            return await isolated.turn(prompt, wt, refs[0], timeout_s=self.timeout_s, max_iterations=self.max_iterations,
                                       python=self.python, shell=self.shell, sandbox_paths=paths,
                                       extra_tools=navctx.tool_names(self.cfg))

        def turn():
            with self._agent_lock:
                return factory.drive_agent(prompt, wt, transport, name, timeout_s=self.timeout_s, max_iterations=self.max_iterations,
                                           python=self.python, shell=self.shell, sandbox_paths=paths,
                                           extra_tools=navctx.tool_names(self.cfg))
        # shell "none": file tools + run_tests only, no shell tool at all. "sandbox": run_shell inside an AppContainer, no network.
        return await asyncio.to_thread(turn)


def push(queue_id: str, by: str, **kw) -> dict:
    """Push an approved queue entry with the pusher (conductor.pusher.enabled must be true). Raises pusher.PushRefused."""
    from bot.conductor import pusher

    return pusher.push(queue_id, by, **kw)
