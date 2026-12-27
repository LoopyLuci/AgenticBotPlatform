"""The helper of a Factory run: a second agent that plans each task, or carries it out in the sandbox.

One set of settings for whichever agent is picked, in the Workspace and in Settings:

- `conductor.helper.agent`: "auto" (Grok Build when it is installed, else no helper), an agent's id (`AGENTS`), or
  "model:<provider>/<model>" for any model set up on the Models page.
- `conductor.helper.role`: off | advisor (plans, the confined local worker makes the change) | confined (does the work itself in
  the sandbox) | auto (confined where that is possible and approved, else advisor).
- `conductor.sandbox.kind`: where an agent that does the work runs: wsl_vm (a throw-away Linux VM) | appcontainer.
- `conductor.sandbox.internet`: the owner's approval for an agent in that sandbox to reach the internet (never this machine's own
  services or the local network).

What each agent can do is a fact about the agent, so it is listed here and shown next to it: every one of them can plan, since
planning needs no tools at all; working in the sandbox needs the agent's own program inside it, which only Grok Build has today
(bot/conductor/grok_worker.py). ABP's own local worker is not affected by any of this: it always runs in an AppContainer with no
network. The older `conductor.grok.*` keys are still read where the new ones are not set (bot/conductor/__init__.py).
"""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
import tempfile
from typing import Any, Awaitable, Callable, Optional

logger = logging.getLogger("bot.conductor.helpers")

ROLES = ("off", "advisor", "confined", "auto")
SANDBOXES = ("wsl_vm", "appcontainer")
MODEL = "model:"


def _grok_installed() -> bool:
    from bot.conductor import grok_worker

    return grok_worker.installed()


def _claude_exe() -> str:
    from bot import desktop
    from bot.config import config

    configured = str(((config.current.get("backends") or {}).get("cli") or {}).get("binary") or "claude")
    return desktop.find_cli_path(configured) or shutil.which(configured) or ""


# id -> (name, is it installed here, can it work in the sandbox)
AGENTS: dict[str, tuple[str, Callable[[], bool], bool]] = {
    "grok": ("Grok Build", _grok_installed, True),
    "claude": ("Claude Code", lambda: bool(_claude_exe()), False),
}


class HelperUnavailable(RuntimeError):
    release_task = True       # not the task's fault: the board task is handed back


def settings(cfg: Optional[dict] = None) -> dict:
    """{"agent", "role", "kind", "internet"} as set."""
    from bot import conductor

    cfg = cfg or conductor.settings()
    h, s = cfg.get("helper") or {}, cfg.get("sandbox") or {}
    return {"agent": str(h.get("agent") or "auto"), "role": str(h.get("role") or "off"),
            "kind": str(s.get("kind") or "wsl_vm"), "internet": bool(s.get("internet"))}


def valid_agent(agent: str) -> bool:
    return agent == "auto" or agent in AGENTS or (agent.startswith(MODEL) and "/" in agent[len(MODEL):].strip("/"))


def picked(st: dict) -> str:
    """The agent a run would use: "" for none ("auto" never picks one that sends work to a service the owner did not set up)."""
    if st["role"] == "off":
        return ""
    if st["agent"] == "auto":
        return "grok" if _grok_installed() else ""
    return st["agent"]


def name(agent: str) -> str:
    if agent.startswith(MODEL):
        return agent[len(MODEL):]
    return AGENTS[agent][0] if agent in AGENTS else agent


def _missing(agent: str) -> str:
    """Why `agent` cannot be used now, or ''."""
    if agent.startswith(MODEL):
        try:
            _transport(agent[len(MODEL):])
        except Exception as exc:  # noqa: BLE001 - said to the person as it is
            return str(exc)
        return ""
    if agent not in AGENTS:
        return f"there is no agent called {agent!r}"
    from bot import privacy

    if privacy.enabled():
        return f"privacy mode is on, and {name(agent)} works in the cloud"
    return "" if AGENTS[agent][1]() else f"{name(agent)} is not installed on this computer"


def resolve(st: Optional[dict] = None) -> dict:
    """{"agent", "role", "why"}: what a run gets now. role "off" with a `why` means the setting cannot be carried out."""
    from bot.conductor import grok_worker

    st = st or settings()
    agent = picked(st)
    if not agent:
        return {"agent": "", "role": "off", "why": "" if st["role"] == "off" else "no helper agent is installed, so the local worker works alone"}
    why = _missing(agent)
    if why:
        return {"agent": agent, "role": "off", "why": why}
    if agent == "grok":
        try:
            role = grok_worker.resolve_mode(grok_worker.settings())
        except grok_worker.GrokUnavailable as exc:
            return {"agent": agent, "role": "off", "why": str(exc)}
        if role == "advisor" and st["role"] == "auto" and grok_worker._confined_broken:
            return {"agent": agent, "role": role, "why": f"it could not act in the sandbox earlier ({grok_worker._confined_broken})"}
        return {"agent": agent, "role": role, "why": ""}
    if st["role"] == "confined":
        return {"agent": agent, "role": "off", "why": f"{name(agent)} can plan, but it cannot work inside the sandbox yet"}
    return {"agent": agent, "role": "advisor", "why": ""}


def worker(local: Any) -> Any:
    """`local` itself, or a worker that adds the helper. Raises HelperUnavailable (or GrokUnavailable) when what was asked for
    cannot be done; "auto" with no helper installed is the plain local worker."""
    from bot.conductor import grok_worker

    st = settings()
    agent = picked(st)
    if not agent:
        return local
    now = resolve(st)
    if now["role"] == "off":
        raise HelperUnavailable(now["why"])
    if agent == "grok":
        return grok_worker.GrokWorker(local)
    return PlannedWorker(local, agent)


def describe(w: Any) -> str:
    """How a run's workers are confined, as the start message says it."""
    from bot.conductor import grok_worker

    if isinstance(w, PlannedWorker) or (isinstance(w, grok_worker.GrokWorker) and w.mode == "advisor"):
        who = name(w.agent) if isinstance(w, PlannedWorker) else name("grok")
        return f"{who} plans with no tools; the local worker edits in an AppContainer with no network"
    if isinstance(w, grok_worker.GrokWorker):
        return (f"{name('grok')} in a throw-away Linux VM with internet only" if w.box == "wsl_vm"
                else f"{name('grok')} in its own AppContainer with internet only")
    return "AppContainer, no network"


# ---- planning with any agent -------------------------------------------------------------------------------------------------
class PlannedWorker:
    """A conductor worker: `agent` plans from the task's text and files, with no tools; `local` makes the change."""

    def __init__(self, local: Any, agent: str, *, timeout_s: float = 300,
                 advise: Optional[Callable[..., Awaitable[str]]] = None):
        self.local, self.agent, self.timeout_s = local, agent, timeout_s
        self.advise = advise or ask

    async def __call__(self, spec: dict, feedback: str) -> dict:
        from bot.conductor import grok_worker

        wt, _ = await asyncio.to_thread(self.local.prepare, spec)
        text = await asyncio.to_thread(grok_worker._files_block, wt, list(dict.fromkeys(spec.get("files") or [])))
        try:
            plan = await self.advise(self.agent, grok_worker.advice_prompt(spec, text, feedback), timeout_s=self.timeout_s)
        except Exception as exc:  # noqa: BLE001 - the local worker still does the task without the plan
            logger.info("helper %s failed (%s); the local worker goes on without its plan", name(self.agent), exc)
            plan = ""
        out = await self.local({**spec, "advice": plan, "advisor": name(self.agent)}, feedback)
        return {**out, "helper": {"agent": self.agent, "role": "advisor", "advice_chars": len(plan)}}


async def ask(agent: str, prompt: str, *, timeout_s: float) -> str:
    """One answer in text, with no tools."""
    if agent.startswith(MODEL):
        transport, model = await asyncio.to_thread(_transport, agent[len(MODEL):])
        resp = await asyncio.wait_for(transport.send(model=model, history=[transport.user_message(prompt)], tool_schemas=[],
                                                     max_tokens=4000, timeout_s=timeout_s, system_prompt=""), timeout=timeout_s + 10)
        return (resp.text or "").strip()
    if agent == "claude":
        return await _ask_claude(prompt, timeout_s)
    raise HelperUnavailable(f"{name(agent)} cannot be asked for a plan here")


def _transport(ref: str) -> tuple[Any, str]:
    """(transport, model) for a provider's model. In privacy mode only one that runs on this machine."""
    from abp_run.core import split_model, transport_for
    from bot import privacy
    from bot.capacity import routing

    if privacy.enabled() and not routing.is_local_ref(ref):
        raise HelperUnavailable(f"privacy mode is on, and {ref} does not run on this computer")
    if routing.is_local_ref(ref):
        from bot.conductor import llm

        return llm.transport_for_ref(ref)
    provider, model = split_model(ref)
    return transport_for(provider, model), model


def claude_argv(exe: str) -> list[str]:
    """Claude Code answering once with every built-in tool off, no MCP servers, and none of the person's own instructions or hooks."""
    return [exe, "-p", "--output-format", "json", "--tools", "", "--strict-mcp-config", "--safe-mode"]


async def _ask_claude(prompt: str, timeout_s: float) -> str:
    from bot.backends.base import process_cell
    from bot.sandbox_ns.spawn import async_spawn

    exe = await asyncio.to_thread(_claude_exe)
    if not exe:
        raise HelperUnavailable("Claude Code is not installed on this computer")
    with tempfile.TemporaryDirectory(prefix="abp-helper-") as empty:
        cell = process_cell("factory helper claude", owner="conductor.helpers")
        try:
            # the prompt goes in on stdin: with the files in it, it is longer than a Windows command line may be
            proc = await async_spawn(claude_argv(exe), cell=cell, cwd=empty, stdin=asyncio.subprocess.PIPE,
                                     stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                                     name="factory helper claude", owner="conductor.helpers")
            try:
                out, err = await asyncio.wait_for(proc.communicate(prompt.encode("utf-8")), timeout=timeout_s)
            except BaseException:
                cell.kill("the helper took too long or the run was stopped")
                await proc.wait()
                raise
        finally:
            cell.close()
    text = out.decode("utf-8", "replace")
    try:
        doc = json.loads(text)
    except ValueError:
        doc = {}
    if proc.returncode != 0 or doc.get("is_error"):
        raise HelperUnavailable(f"Claude Code failed: {str(doc.get('result') or err.decode('utf-8', 'replace') or text)[:300]}")
    return str(doc.get("result") or text).strip()


# ---- what the pages show -----------------------------------------------------------------------------------------------------
def status() -> dict:
    """Every setting, every choice with what it can do, and what a run would get now."""
    from bot.agent_runtime import appcontainer, grok_vm

    st = settings()
    vm = grok_vm.status()
    agents = [{"id": a, "name": n, "installed": bool(here()), "can_work": works} for a, (n, here, works) in AGENTS.items()]
    auto = next((a["name"] for a in agents if a["id"] == "grok" and a["installed"]), "")
    now = resolve(st)
    return {"agent": st["agent"], "role": st["role"], "sandbox": st["kind"], "internet": st["internet"],
            "agents": agents, "auto_agent": auto, "roles": list(ROLES),
            "sandboxes": [{"id": "wsl_vm", "ready": bool(grok_vm.available())},
                          {"id": "appcontainer", "ready": bool(appcontainer.is_supported())}],
            "now": {**now, "name": name(now["agent"]) if now["agent"] else ""},
            "image": {"stale": bool(vm.get("stale")), "building": bool(vm.get("building")), "error": str(vm.get("error") or ""),
                      "version": str(vm.get("version") or ""), "host_version": str(vm.get("host_version") or "")}}


def changes(payload: dict) -> dict:
    """The config changes for a request; ValueError says what is wrong with it."""
    out: dict = {}
    if "agent" in payload:
        agent = str(payload["agent"] or "").strip()
        if not valid_agent(agent):
            raise ValueError(f"agent must be auto, {', '.join(AGENTS)} or model:<provider>/<model>")
        out[("conductor", "helper", "agent")] = agent
    if "role" in payload:
        if payload["role"] not in ROLES:
            raise ValueError(f"role must be one of: {', '.join(ROLES)}")
        out[("conductor", "helper", "role")] = payload["role"]
    if "sandbox" in payload:
        if payload["sandbox"] not in SANDBOXES:
            raise ValueError(f"sandbox must be one of: {', '.join(SANDBOXES)}")
        out[("conductor", "sandbox", "kind")] = payload["sandbox"]
    if "internet" in payload:
        if not isinstance(payload["internet"], bool):
            raise ValueError("internet must be true or false")
        out[("conductor", "sandbox", "internet")] = payload["internet"]
    if not out:
        raise ValueError("send agent, role, sandbox and/or internet")
    return out


