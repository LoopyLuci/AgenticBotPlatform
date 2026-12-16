"""Misty, ModelMistress's own agent, driven from ABP. ABP is a thin client: Misty (her router, models, document index,
tools and memory) lives in the ModelMistress hub, and every function here is one of the hub's `misty.*` operations.

    status()        is she ready: who fills which role, the Cactus runtime, engines, the index, what to do next
    ask(text)       one question, answered with her documents and read-only tools; returns text, role, citations
    search(query)   the passages of her document index that match (no model is run)
    ingest(path)    add a file or folder on the hub's machine to her index
    setup_plan()    what can be installed (Prism engine, Cactus runtime and models, Bonsai models) and what is here
    setup_run(ids)  install components (downloads, checked by size and SHA-256), as jobs
    doctor()        check what she relies on and say how to fix what fails

`ask` never lets her change anything: a tool of hers that needs the owner's approval (a file write, a command, the
network) is refused on this path, because ABP has its own approval for what an ABP agent does. To let her write, use
her own surfaces (`model-mistress misty chat`, the ModelMistress dashboard) where you answer the question yourself.

Only a hub on this machine (or one configured with its owner token) answers: a linked peer's key reaches the OpenAI
routes only, and Misty's operations are the owner's. Through the OpenAI routes she is also a model, `modelmistress/misty`
(and `misty-fast`, `misty-main`, `misty-deep`), listed by `modelmistress_models`.
"""
from __future__ import annotations

from typing import Any, Optional

from bot.modelmistress import client
from bot.modelmistress.client import MMError

ROLES = ("fast", "main", "deep")


def status() -> dict:
    return client.call("misty.status", timeout=30)


def ask(text: str, *, session: str = "", role: str = "", rag: Optional[bool] = None, collection: str = "",
        no_tools: bool = False, new_session: bool = False) -> dict:
    """One answer. {text, role, citations, session, status, ms, error}; `error` is set when the run failed."""
    text = (text or "").strip()
    if not text:
        raise MMError("give Misty something to answer", 400, "invalid")
    if role and role not in ROLES:
        raise MMError(f"role must be one of {', '.join(ROLES)}", 400, "invalid")
    args: dict[str, Any] = {"input": text}
    if session:
        args["session"] = session
    elif new_session:
        args["new_session"] = True
    if role:
        args["role"] = role
    if rag is not None:
        args["rag"] = bool(rag)
    if collection:
        args["collection"] = collection
    if no_tools:
        args["no_tools"] = True
    # a small model on a CPU can take minutes; the hub ends the run itself when it fails
    return client.call("misty.ask", args, timeout=1800)


def search(query: str, *, k: int = 6, collection: str = "") -> dict:
    query = (query or "").strip()
    if not query:
        raise MMError("give something to search for", 400, "invalid")
    args: dict[str, Any] = {"query": query, "k": max(1, min(int(k or 6), 30))}
    if collection:
        args["collection"] = collection
    return client.call("misty.rag.search", args, timeout=60)


def sources(collection: str = "") -> dict:
    return client.call("misty.rag.sources", {"collection": collection} if collection else {}, timeout=30)


def ingest(path: str, *, collection: str = "") -> dict:
    path = (path or "").strip()
    if not path:
        raise MMError("give a file or folder to index", 400, "invalid")
    args: dict[str, Any] = {"path": path}
    if collection:
        args["collection"] = collection
    return client.call("misty.rag.ingest", args, timeout=1800)


def setup_plan() -> dict:
    return client.call("misty.setup.plan", timeout=30)


def setup_run(install: Optional[list[str]] = None) -> dict:
    return client.call("misty.setup.run", {"install": list(install or ["default"])}, timeout=60)


def doctor() -> dict:
    return client.call("misty.doctor", timeout=300)


def available() -> bool:
    """Whether a hub answers and has Misty (an older hub has no `misty.*` operations)."""
    try:
        client.call("misty.status", timeout=20)
        return True
    except MMError:
        return False


__all__ = ["MMError", "ROLES", "ask", "available", "doctor", "ingest", "search", "setup_plan", "setup_run", "sources", "status"]
