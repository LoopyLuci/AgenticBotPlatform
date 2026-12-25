"""Nothing that waits may be called straight from an async function: the bots, the dashboard and the agents share one event
loop, and a git command or a request to a server that is not there stops all of them for as long as it takes.

This reads the code, it does not run it: for every async function in bot/ it follows the plain functions it calls, up to
three deep, to a call that is known to wait. Put such a call in `asyncio.to_thread(...)`, or make a dashboard route that
awaits nothing a plain `def` (FastAPI then runs it in a thread)."""
from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

WAITS = {"time.sleep", "subprocess.run", "subprocess.check_output", "subprocess.check_call", "subprocess.call", "requests.get",
         "requests.post", "urllib.request.urlopen", "shutil.copytree", "shutil.rmtree", "httpx.get", "httpx.post", "httpx.request",
         "socket.create_connection", "psutil.process_iter", "psutil.wait_procs"}

# What a function makes itself, and the methods of it that wait.
WAITING_METHODS = {"subprocess.Popen": {"communicate", "wait"}, "threading.Thread": {"join"}, "threading.Event": {"wait"},
                   "httpx.Client": {"get", "post", "put", "delete", "request", "send"}}

# Reached, but fine: they wait only in a rare case and then for milliseconds, or end a process group (a fraction of a second,
# and it has to happen even while the caller is being cancelled).
FINE = {"bot.fsutil.replace", "bot.db._enable_wal", "bot.agent_runtime.sandbox.kill", "bot.envfile.write_content",
        "bot.sentinel.backup.retry_while_open"}
# The start of the program, before anything else runs; a shell that takes over the terminal; a restore swaps the database and must not share the loop with a user of it.
CALLERS = {"bot.main.run", "bot.agent_runtime.tools._execute_tool -> bot.snapshots.restore_snapshot",
           "bot.tui.screens.infra.ContainersScreen.shell_into"}
WAITS_ON = "waits on "


def _dotted(node: ast.AST) -> str:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    return ".".join([node.id, *reversed(parts)]) if isinstance(node, ast.Name) else ""


def _imports(tree: ast.AST) -> dict[str, str]:
    out = {}
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom) and n.module and not n.level:
            out.update({a.asname or a.name: f"{n.module}.{a.name}" for a in n.names})
        elif isinstance(n, ast.Import):
            out.update({a.asname or a.name.split(".")[0]: a.name if a.asname else a.name.split(".")[0] for a in n.names})
    return out


def _own_calls(fn: ast.AST):
    stack = list(fn.body)
    while stack:
        n = stack.pop()
        if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)):
            continue
        if isinstance(n, ast.Call):
            yield n
        stack.extend(ast.iter_child_nodes(n))


def _made_here(fn: ast.AST, names: dict[str, str]) -> dict[str, str]:
    """Local name -> what it was made from, for `p = subprocess.Popen(...)` and `with httpx.Client() as c`."""
    out = {}
    for n in ast.walk(fn):
        if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name):
            made, name = n.value, n.targets[0].id
        elif isinstance(n, ast.withitem) and isinstance(n.optional_vars, ast.Name):
            made, name = n.context_expr, n.optional_vars.id
        else:
            continue
        if isinstance(made, ast.Call):
            head, _, rest = _dotted(made.func).partition(".")
            out[name] = names.get(head, head) + ("." + rest if rest else "")
    return out


class _Code:
    def __init__(self, sources: dict[str, str]):
        self.calls: dict[str, list[tuple[str, int]]] = {}
        self.is_async: dict[str, bool] = {}
        for module, text in sources.items():
            tree = ast.parse(text)
            self._body(tree.body, module, "", _imports(tree))

    def _body(self, body, module: str, owner: str, names: dict[str, str]) -> None:
        for n in body:
            if isinstance(n, ast.ClassDef):
                self._body(n.body, module, n.name, names)
            elif isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)):
                here = {**names, **_imports(n)}
                self._add(n, f"{module}.{owner + '.' if owner else ''}{n.name}", module, owner, here)
                for inner in ast.walk(n):
                    if inner is not n and isinstance(inner, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        self._add(inner, f"{module}.{n.name}.<{inner.name}>", module, owner, here)

    def _add(self, fn, key: str, module: str, owner: str, names: dict[str, str]) -> None:
        self.is_async[key] = isinstance(fn, ast.AsyncFunctionDef)
        self.calls[key] = out = []
        made = _made_here(fn, names)
        for call in _own_calls(fn):
            name = _dotted(call.func)
            head, _, rest = name.partition(".")
            if not name:
                continue
            if rest in WAITING_METHODS.get(made.get(head, ""), ()):
                out.append((WAITS_ON + f"{made[head]}.{rest}", call.lineno))
            elif head == "self" and owner:
                out.append((f"{module}.{owner}.{rest}", call.lineno))
            elif head in names:
                out.append((names[head] + ("." + rest if rest else ""), call.lineno))
            else:
                out.append((f"{module}.{name}", call.lineno))

    def _way(self, key: str, depth: int) -> list[str]:
        for target, _ in self.calls.get(key, ()):
            if target in WAITS or target.startswith(WAITS_ON):
                return [target]
            if depth and target not in FINE and self.is_async.get(target) is False:
                way = self._way(target, depth - 1)
                if way:
                    return [target, *way]
        return []

    def found(self) -> list[str]:
        out = []
        for key, calls in self.calls.items():
            if not self.is_async[key] or key in CALLERS:
                continue
            for target, line in calls:
                if target in FINE or f"{key} -> {target}" in CALLERS:
                    continue
                way = [target] if target in WAITS or target.startswith(WAITS_ON) else (
                    [target, *w] if self.is_async.get(target) is False and (w := self._way(target, 2)) else [])
                if way:
                    out.append(f"{key} (line {line}): " + " -> ".join(way))
        return sorted(out)


def test_no_async_function_waits_on_the_event_loop():
    sources = {}
    for p in (ROOT / "bot").rglob("*.py"):
        rel = p.relative_to(ROOT)
        if not {"node_modules", "__pycache__"} & set(rel.parts):
            sources[".".join(rel.with_suffix("").parts).removesuffix(".__init__")] = p.read_text(encoding="utf-8")
    assert len(sources) > 100
    found = _Code(sources).found()
    assert not found, "these hold up every bot and the dashboard while they wait:\n  " + "\n  ".join(found)


def test_the_check_itself_sees_what_it_should():
    code = _Code({"a": "import subprocess, asyncio\nfrom b import deep\n"
                       "def git():\n    subprocess.run(['git'])\n"
                       "async def direct():\n    git()\n"
                       "async def threaded():\n    await asyncio.to_thread(git)\n"
                       "async def through():\n    deep()\n"
                       "async def program():\n    p = subprocess.Popen(['x'])\n    p.communicate()\n"
                       "def register(app):\n    async def route():\n        subprocess.run(['x'])\n    def plain():\n        git()\n",
                  "b": "import time\ndef deep():\n    deeper()\ndef deeper():\n    time.sleep(1)\n"})
    assert [f.split(" ")[0] for f in code.found()] == ["a.direct", "a.program", "a.register.<route>", "a.through"]
