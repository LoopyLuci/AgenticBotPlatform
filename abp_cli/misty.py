"""`abp misty ...`: Misty, ModelMistress's own agent, from the command line (the dashboard's /api/modelmistress/misty/*).

  abp misty status                       is she ready: who fills which role, what is indexed, what to install next
  abp misty ask <question...> [--session ID] [--new-session] [--role fast|main|deep] [--docs | --no-docs] [--no-tools]
                                          one answer, with the passages she used; read-only (a tool of hers that needs
                                          approval is refused on this path: use `model-mistress misty chat` for that)
  abp misty search <words...> [-k N] [--collection NAME]     the document index, no model runs
  abp misty ingest <path> [--collection NAME]                add a file or folder (on the ModelMistress machine) to the index
  abp misty setup [--install default|prism,cactus,bonsai-4b,...]   what can be installed; with --install, start the downloads
  abp misty doctor                       check what she relies on, and how to fix what fails

Misty lives in the ModelMistress hub; this is a client of it. Add --json to any command for machine-readable output.
"""
from __future__ import annotations

import json
from typing import Any

A = "/api/modelmistress/misty"


def add_parser(sub) -> None:
    m = sub.add_parser("misty", help="Misty, ModelMistress's own agent: ask, search her documents, set her up")
    ms = m.add_subparsers(dest="misty_cmd", required=True)
    ms.add_parser("status", help="is she ready, and who fills which role")
    p = ms.add_parser("ask", help="one answer from Misty (read-only)")
    p.add_argument("question", nargs="+")
    p.add_argument("--session", default="")
    p.add_argument("--new-session", action="store_true", dest="new_session")
    p.add_argument("--role", choices=["fast", "main", "deep"], default="")
    docs = p.add_mutually_exclusive_group()
    docs.add_argument("--docs", action="store_true", help="always search her documents")
    docs.add_argument("--no-docs", action="store_true", dest="no_docs", help="never search her documents")
    p.add_argument("--collection", default="")
    p.add_argument("--no-tools", action="store_true", dest="no_tools")
    p = ms.add_parser("search", help="search her document index")
    p.add_argument("words", nargs="+")
    p.add_argument("-k", type=int, default=6)
    p.add_argument("--collection", default="")
    p = ms.add_parser("ingest", help="add a file or folder to her index")
    p.add_argument("path")
    p.add_argument("--collection", default="")
    p = ms.add_parser("setup", help="what can be installed for her; --install starts the downloads")
    p.add_argument("--install", default="", help="default, or a comma list: prism,cactus,needle3,whistle,mirage,bonsai-2b,bonsai-4b,bonsai-9b,bonsai-27b")
    ms.add_parser("doctor", help="check everything she relies on")


def _show(data: Any) -> None:
    print(json.dumps(data, indent=1, default=str))


def _mb(n: Any) -> str:
    n = float(n or 0)
    return f"{n / 1e9:.2f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"


async def run(args, client) -> int:
    r = client._request
    c = args.misty_cmd
    if c == "status":
        o = await r("GET", A + "/status", timeout=60.0)
        if args.json:
            _show(o)
            return 0
        print(f"Misty: {'ready' if o.get('ready') else 'NOT ready'}")
        for x in o.get("roster", []):
            print(f"  {x['role']:<8} {x['status']:<12} {x.get('model') or '-':<40} {x.get('note') or ''}")
        cactus = o.get("cactus") or {}
        print(f"Cactus runtime: {'available' if cactus.get('available') else 'not installed'}"
              + (f" ({cactus['error']})" if cactus.get("error") else ""))
        eng = o.get("engines") or {}
        print(f"engines: llama.cpp {eng.get('llama_version') or 'not found'}; ternary Q2_0 on stock: "
              f"{'yes' if eng.get('stock_q2') else 'no'}; Prism engine: {'installed' if eng.get('prism') else 'not installed'}")
        for col in (o.get("rag") or {}).get("collections", []):
            print(f"index {col['collection']}: {col['sources']} sources, {col['chunks']} chunks")
        for line in o.get("next", []):
            print(f"  -> {line}")
        return 0
    if c == "ask":
        body: dict[str, Any] = {"input": " ".join(args.question)}
        if args.session:
            body["session"] = args.session
        elif args.new_session:
            body["new_session"] = True
        if args.role:
            body["role"] = args.role
        if args.docs:
            body["rag"] = True
        elif args.no_docs:
            body["rag"] = False
        if args.collection:
            body["collection"] = args.collection
        if args.no_tools:
            body["no_tools"] = True
        o = await r("POST", A + "/ask", json=body, timeout=1800.0)
        if args.json:
            _show(o)
            return 0 if o.get("status") == "done" else 1
        if o.get("status") != "done":
            print(f"Misty could not answer ({o.get('status')}): {o.get('error') or 'the run did not finish'}")
            return 1
        print(o.get("text", ""))
        for cite in o.get("citations") or []:
            print(f"  [{cite.get('n')}] {cite.get('source')}")
        print(f"-- {o.get('role') or '?'} model, {(o.get('ms') or 0) / 1000:.1f} s, session {o.get('session') or '-'}")
        return 0
    if c == "search":
        o = await r("GET", A + "/search", params={"q": " ".join(args.words), "k": args.k, **({"collection": args.collection} if args.collection else {})}, timeout=90.0)
        if args.json:
            _show(o)
            return 0
        hits = o.get("hits") or []
        for h in hits:
            print(f"{h['source']}:{h['start_line']}-{h['end_line']}  [{h['via']}] score {h['score']:.3f}")
            print("   " + " ".join(str(h["text"]).split())[:200])
        if not hits:
            print("nothing matches (is anything indexed? `abp misty ingest <folder>`)")
        return 0
    if c == "ingest":
        body = {"path": args.path, **({"collection": args.collection} if args.collection else {})}
        _show(await r("POST", A + "/ingest", json=body, timeout=1800.0))
        return 0
    if c == "setup":
        if args.install:
            ids = [i.strip() for i in args.install.split(",") if i.strip()]
            _show(await r("POST", A + "/setup", json={"install": ids}, timeout=120.0))
            return 0
        o = await r("GET", A + "/setup", timeout=60.0)
        if args.json:
            _show(o)
            return 0
        for x in o.get("components", []):
            state = "installed" if x["installed"] else ("default" if x["default"] else "optional")
            print(f"{x['id']:<11} {state:<10} {_mb(x['size_bytes']):>9}  {x['what']}")
        print(f"\nthe default set still to download: {_mb(o.get('default_download_bytes'))}")
        print("install: abp misty setup --install default   (or a comma list)")
        return 0
    if c == "doctor":
        o = await r("POST", A + "/doctor", timeout=600.0)
        if args.json:
            _show(o)
            return 0 if o.get("ok") else 1
        for ck in o.get("checks", []):
            mark = {True: "ok  ", False: "FAIL", None: "skip"}.get(ck.get("ok"), "?   ")
            print(f"{mark} {ck['check']:<28} {ck.get('detail') or ''}")
            if ck.get("ok") is False and ck.get("fix"):
                print(f"       fix: {ck['fix']}")
        return 0 if o.get("ok") else 1
    return 2
