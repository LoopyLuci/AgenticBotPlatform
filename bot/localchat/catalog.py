"""The model picker's catalog: every model the ModelMistress hub can run, one row each, every figure labelled with its source.

    metadata   what the model file says (GGUF via the hub's model.list): architecture, size, quantization, context, MoE, vision
    planned    the hub's model.plan against this machine's GPU: fits / fits after unloading another / does not fit, VRAM
    measured   speeds from real replies and benchmarks here (speed.py); quality from ABP's eval reports (docs/agents/eval-reports)
    estimated  a speed estimate where nothing was measured (speed.py says how)

Grouped for the picker: loaded, gpu (fits on the GPU), cpu (only on the CPU: slow), too_big (does not fit here), other
(Ollama pass-through models the hub does not plan). Built from the hub on demand and cached for local_chat.catalog_ttl_s.
"""
from __future__ import annotations

import json
import logging
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Optional

from bot.localchat import speed

logger = logging.getLogger("bot.localchat.catalog")

GROUP_ORDER = ("loaded", "gpu", "cpu", "too_big", "other")
_QUANT = re.compile(r"(?:UD-)?(?:I?Q\d(?:_[A-Z0-9]+)*|F16|BF16|F32|Q8_0)", re.I)
_lock = threading.Lock()
_cache: dict[str, Any] = {"ts": 0.0, "doc": None}

Call = Callable[[str, Optional[dict]], Any]
LOAD_TIMEOUT_S = 900.0     # a big model from a cold disk; the turn shows it is loading meanwhile


def _hub_call(op: str, args: Optional[dict] = None) -> Any:
    from bot.modelmistress import client

    return client.call(op, args or {}, timeout=60)


# ---- what the model is for ------------------------------------------------------------------------------------------------------
def kind_of(row: dict) -> str:
    text = f"{row.get('id', '')} {row.get('name', '')} {row.get('architecture', '')}".lower()
    if "embed" in text or "rerank" in text:
        return "embedding"
    if "tts" in text or "speech" in text or "whisper" in text:
        return "speech"
    if "diffusion" in text or "sdxl" in text or "flux" in text:
        return "image"
    return "chat"


def strengths(row: dict, evals: list[dict]) -> list[dict]:
    """Short "good for" notes, each with where it came from. Nothing here is a guess: names and metadata say what a model was
    built for; eval reports say how it did here."""
    out: list[dict] = []
    text = f"{row.get('id', '')} {row.get('name', '')}".lower()
    kind = kind_of(row)
    if kind != "chat":
        out.append({"text": {"embedding": "embeddings and search (not for chatting)", "speech": "speech (not for chatting)",
                             "image": "images (not for chatting)"}[kind], "source": "metadata"})
        return out
    if "coder" in text or "code" in text:
        out.append({"text": "coding (a code-tuned model)", "source": "metadata"})
    if row.get("vision"):
        out.append({"text": "reads images", "source": "metadata"})
    if row.get("experts"):
        out.append({"text": f"mixture of experts ({row.get('experts_used') or '?'} of {row['experts']} active): fast for its size",
                    "source": "metadata"})
    ctx = int(row.get("context_length") or 0)
    if ctx >= 65536:
        out.append({"text": f"long context (up to {ctx // 1024}k tokens)", "source": "metadata"})
    if "instruct" in text or "chat" in text:
        out.append({"text": "follows instructions", "source": "metadata"})
    if "thinking" in text or "reason" in text or re.search(r"\br1\b", text):
        out.append({"text": "step-by-step reasoning", "source": "metadata"})
    best = max((e for e in evals if e.get("kind") == "factory"), key=lambda e: e.get("score") or 0, default=None)
    if best:
        out.append({"text": f"agentic coding: {best['passed']}/{best['total']} on ABP's factory bench ({best['when'][:10]})",
                    "source": "measured"})
    return out


def quant_of(model_id: str) -> str:
    tail = model_id.split(":", 1)[-1]
    found = _QUANT.findall(tail)
    return found[-1].upper() if found else ""


# ---- ABP's own eval reports ------------------------------------------------------------------------------------------------------
_REPORT = re.compile(r"^\d{4}-\d{2}-\d{2}-(factory|suite)-(.+?)(?:-(run\d+|fulltools|smalloff))?\.json$")


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower())


def eval_reports(folder: Optional[Path] = None) -> list[dict]:
    """[{kind, slug, variant, score, passed, total, when, file}] from docs/agents/eval-reports (factory and suite runs)."""
    from bot.modules import registry

    folder = folder or registry.abp_root() / "docs" / "agents" / "eval-reports"
    out = []
    for p in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        m = _REPORT.match(p.name)
        if not m:
            continue
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(d, dict) or d.get("limited"):
            continue
        total, passed = int(d.get("total") or 0), int(d.get("passed") or 0)
        if not total:
            continue
        out.append({"kind": m.group(1), "slug": m.group(2), "variant": m.group(3) or "", "score": round(passed / total, 3),
                    "passed": passed, "total": total, "when": str(d.get("when") or p.name[:10]), "file": p.name})
    return out


def evals_for(model_id: str, reports: list[dict]) -> list[dict]:
    key = _norm(model_id)
    return [r for r in reports if _norm(r["slug"]) and _norm(r["slug"]) in key]


# ---- one row -----------------------------------------------------------------------------------------------------------------------
def _runs_on(plan: Optional[dict], row: dict, ram_free_gb: float) -> str:
    verdict = (plan or {}).get("verdict")
    if verdict in ("fits", "fits_after_unloading"):
        return "gpu"
    size = float(row.get("size_gb") or 0)
    if verdict in ("does_not_fit", "unknown") or plan is None:
        if size and ram_free_gb and size * 1.1 < ram_free_gb:
            return "cpu"                       # MM never spills a model half onto the CPU by itself; all-CPU still works
        return "none" if size else "unknown"
    return "unknown"


def _display_name(row: dict, mid: str) -> str:
    """An Ollama model is known by its tag (fractions-tutor-large:latest), not by the name inside its GGUF ("Gguf Large")."""
    if str(row.get("source") or "").lower() == "ollama":
        return mid
    return str(row.get("name") or mid)


def build_row(row: dict, plan: Optional[dict], device: str, ram_free_gb: float, reports: list[dict], min_context: int,
              loaded: set[str]) -> dict:
    mid = str(row.get("id") or "")
    ollama = mid.startswith("ollama/")
    is_loaded = mid in loaded or bool(row.get("loaded"))
    runs_on = "unknown" if ollama else _runs_on(plan, row, ram_free_gb)
    if is_loaded and not ollama:       # it runs now: the hub's plan counts its own VRAM as taken and says does_not_fit
        runs_on = "cpu" if "cpu" in str(device).lower() else "gpu"
    serving = (plan or {}).get("serving") or {}
    est = (plan or {}).get("estimate") or {}
    evals = evals_for(mid, reports)
    warnings = []
    per_slot = serving.get("n_ctx_per_slot")
    if per_slot and min_context and int(per_slot) < min_context and kind_of(row) == "chat":
        warnings.append(f"served with {per_slot} tokens per request: below the {min_context} agent work needs")
    if (plan or {}).get("unload"):
        warnings.append("loading it unloads " + ", ".join(str(u) for u in plan["unload"]))
    group = "loaded" if is_loaded else "other" if ollama else {"gpu": "gpu", "cpu": "cpu", "none": "too_big"}.get(runs_on, "other")
    return {
        "id": mid, "name": _display_name(row, mid), "kind": kind_of(row), "group": group, "loaded": is_loaded,
        "metadata": {"architecture": row.get("architecture"), "size_label": row.get("size_label"), "size_gb": row.get("size_gb"),
                     "quant": quant_of(mid), "context_max": row.get("context_length"), "experts": row.get("experts"),
                     "experts_used": row.get("experts_used"), "vision": bool(row.get("vision")), "source": row.get("source")},
        "runs_on": runs_on,
        "plan": None if plan is None else {"verdict": plan.get("verdict"), "device": device, "vram_mib": est.get("total_mib"),
                                           "free_mib": plan.get("free_mib"), "n_ctx_per_slot": per_slot,
                                           "slots": serving.get("slots"), "unload": plan.get("unload") or []},
        "speed": speed.figure(row, device, runs_on),
        "strengths": strengths(row, evals),
        "evals": evals,
        "warnings": warnings,
    }


def build(call: Call = _hub_call, *, reports: Optional[list[dict]] = None, min_context: Optional[int] = None) -> dict:
    """The whole catalog from the hub (no cache). {"hub": {...}, "device": ..., "groups": [...], "models": [...]}."""
    if min_context is None:
        try:
            from bot import conductor

            min_context = int(conductor.settings().get("min_context") or 0)
        except Exception:  # noqa: BLE001
            min_context = 0
    status = call("service.status", None) or {}
    listed = call("model.list", None) or []
    listed = listed if isinstance(listed, list) else (listed.get("models") or [])
    from bot import ollama

    if not ollama.enabled():        # switched off: the hub's Ollama pass-through models are not offered
        listed = [r for r in listed if not str(r.get("id") or "").startswith("ollama/")]
    try:
        loaded = loaded_ids(call)
    except Exception:  # noqa: BLE001
        loaded = set()
    ram_free_gb = float(((status.get("system") or {}).get("available_mb") or 0)) / 1024
    reports = eval_reports() if reports is None else reports

    def plan_of(row: dict) -> Optional[dict]:
        mid = str(row.get("id") or "")
        if not mid or mid.startswith("ollama/"):
            return None
        try:
            p = call("model.plan", {"model": mid})
            return p if isinstance(p, dict) else None
        except Exception as e:  # noqa: BLE001 - one model the hub cannot plan still gets a row
            logger.debug("model.plan %s: %s", mid, e)
            return None

    with ThreadPoolExecutor(max_workers=4) as ex:
        plans = list(ex.map(plan_of, listed))
    device = next((str(d.get("name")) for p in plans if p for d in (p.get("devices") or []) if d.get("name")), "cpu")
    rows = [build_row(r, p, device, ram_free_gb, reports, min_context, loaded) for r, p in zip(listed, plans)]
    rows.sort(key=lambda r: (GROUP_ORDER.index(r["group"]), r["kind"] != "chat", -(r["speed"].get("tokens_per_s") or 0)))
    return {"hub": {"version": status.get("version"), "engine": bool(status.get("llama_server")),
                    "engine_version": status.get("llama_built_in") or status.get("llama_version")},
            "device": device, "ram_free_gb": round(ram_free_gb, 1), "min_context": min_context,
            "groups": [g for g in GROUP_ORDER if any(r["group"] == g for r in rows)], "models": rows, "built": time.time()}


def loaded_ids(call: Call = _hub_call) -> set[str]:
    """The models the hub has loaded right now (asked fresh: the cached catalog is stale after a hub restart)."""
    rows = call("model.loaded", None) or []
    rows = rows if isinstance(rows, list) else (rows.get("models") or [])
    return {str(r.get("model") or r.get("id") or "") for r in rows if isinstance(r, dict)}


def load(model: str) -> Any:
    """Load `model` on the hub with the hub's own plan (what an on-demand load would use); waits until it is ready."""
    from bot.modelmistress import client

    from bot.hwguard import slot

    with slot.heavy("model_load", f"Local Chat load {model}", wait_s=120):     # never stacks with other heavy work (bot/hwguard)
        return client.call("model.load", {"model": model}, timeout=LOAD_TIMEOUT_S)


def get(*, refresh: bool = False, ttl_s: Optional[float] = None) -> dict:
    """The cached catalog (rebuilt when older than local_chat.catalog_ttl_s, or on refresh)."""
    from bot import localchat

    ttl = float(localchat.settings()["catalog_ttl_s"] if ttl_s is None else ttl_s)
    with _lock:
        doc = _cache["doc"]
        if doc is not None and not refresh and time.time() - _cache["ts"] < ttl:
            return doc
    doc = build()
    with _lock:
        _cache.update(ts=time.time(), doc=doc)
    return doc


def forget() -> None:
    with _lock:
        _cache.update(ts=0.0, doc=None)


def rank(r: dict) -> tuple:
    """How good a catalog chat row is for real work: measured here first (Factory runs, then the suite), then a code-tuned
    model, then the bigger one. Never the list's order (that put a 1B tutor model ahead of the measured coder)."""
    best = {k: max((e["score"] for e in r.get("evals") or [] if e["kind"] == k), default=-1.0) for k in ("factory", "suite")}
    coder = any("coding" in s["text"] for s in r.get("strengths") or [])
    return (best["factory"], best["suite"], coder, float((r.get("metadata") or {}).get("size_gb") or 0))


def ranked_chat(doc: dict) -> list[str]:
    """Chat model ids, best first: the ones that fit the GPU (or are loaded) by rank(), then the rest by rank()."""
    chat = [r for r in doc.get("models", []) if r["kind"] == "chat" and r.get("group") != "cloud"]
    fits = sorted((r for r in chat if r["group"] in ("gpu", "loaded")), key=rank, reverse=True)
    rest = sorted((r for r in chat if r["group"] not in ("gpu", "loaded")), key=rank, reverse=True)
    return [r["id"] for r in fits + rest]


def default_model(doc: dict) -> str:
    """The model a new session starts on: local_chat.default_model, else a loaded chat model, else the best measured local
    coder that fits the GPU, else any chat model that fits."""
    from bot import localchat

    want = str(localchat.settings().get("default_model") or "")
    ids = {r["id"] for r in doc.get("models", [])}
    if want and want in ids:
        return want
    chat = [r for r in doc.get("models", []) if r["kind"] == "chat"]
    for r in chat:
        if r["loaded"]:
            return r["id"]
    gpu = [r for r in chat if r["group"] == "gpu"]
    scored = sorted(gpu, key=rank, reverse=True)
    if scored:
        return scored[0]["id"]
    return chat[0]["id"] if chat else ""


# ---- cloud models a session may pick explicitly (Grok Build through the `grok` backend) --------------------------------------
GROK_PREFIX = "grok/"
_grok_cache: tuple[float, list[str]] = (0.0, [])


def grok_models(ttl_s: float = 600.0) -> list[str]:
    """Model names `grok models` lists (signed-in account); [] when grok is not installed or not signed in."""
    import shutil
    import subprocess
    import time as _time

    global _grok_cache
    if _grok_cache[1] and _time.monotonic() - _grok_cache[0] < ttl_s:
        return _grok_cache[1]
    from bot.config import config

    binary = ((config.current.get("backends") or {}).get("grok") or {}).get("binary", "grok")
    exe = shutil.which(binary)
    if not exe:
        return []
    try:
        out = subprocess.run([exe, "models"], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    if "not authenticated" in out.lower():
        return []
    names = [ln.strip().lstrip("*-").strip().split(" ")[0] for ln in out.splitlines() if ln.strip()[:1] in ("*", "-")]
    _grok_cache = (_time.monotonic(), [n for n in names if n])
    return _grok_cache[1]


def cloud_rows(names: Optional[list[str]] = None) -> list[dict]:
    """Picker rows for the Grok models: group "cloud", runs on xAI's servers, never loaded or benchmarked here."""
    names = grok_models() if names is None else names
    return [{"id": f"{GROK_PREFIX}{n}", "name": f"Grok {n.removeprefix('grok-')} (xAI)", "kind": "chat", "group": "cloud",
             "loaded": False, "metadata": {"source": "grok"}, "runs_on": "cloud", "plan": None, "speed": {}, "strengths": [],
             "evals": [], "warnings": ["Cloud: messages leave this machine and use your Grok Build allowance."]} for n in names]


def with_cloud(doc: dict, rows: list[dict]) -> dict:
    if not rows:
        return doc
    groups = list(doc.get("groups") or [])
    return {**doc, "models": [*(doc.get("models") or []), *rows], "groups": [*groups, "cloud"] if "cloud" not in groups else groups}


def with_misty(doc: dict, rows: list[dict]) -> dict:
    """Misty's rows (misty_turn.rows) come first: she is an agent of her own, not one more model file."""
    if not rows:
        return doc
    return {**doc, "models": [*rows, *(doc.get("models") or [])], "groups": ["misty", *(doc.get("groups") or [])]}
