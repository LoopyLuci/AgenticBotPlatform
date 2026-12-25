"""Matching text against a pattern a model wrote, where it cannot stop the rest of ABP.

Python's `re` keeps the interpreter lock for as long as one match takes, and some short patterns ("(a+)+$") take hours on one
line of forty characters: a thread does not help, every bot and the dashboard stand still. So the matching is done by this file
run as a small program of its own (about 0.1 s to start), which is ended when its time is up. What it had found by then is kept.

Standard library only, and nothing from `bot` is imported: the program starts with `python -I -S`.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import threading
import time
from typing import Callable, Iterator, Optional


class OutOfTime(Exception):
    """The matching was ended before it had looked at everything."""


def scan(rel: str, raw: bytes, test: Callable[[str], object], mode: str, context: int, room: int) -> Optional[tuple]:
    """One file: (lines that match, the text to show, whether some were left out), or None without a match."""
    if b"\x00" in raw[:4096]:
        return None
    lines = raw.decode("utf-8", errors="replace").split("\n")
    hits = [i for i, line in enumerate(lines) if test(line)]
    if not hits:
        return None
    out: list[str] = []
    shown = -1
    for h in hits[:room] if mode == "content" else ():
        lo, hi = max(0, h - context), min(len(lines) - 1, h + context)
        if context and shown >= 0 and lo > shown + 1:
            out.append("--")
        for i in range(max(lo, shown + 1), hi + 1):
            sep = ":" if i == h else "-"
            out.append(f"{rel}{sep}{i + 1}{sep}{lines[i][:300]}")
        shown = max(shown, hi)
    return len(hits), out, mode == "content" and len(hits) > room


def _ask(request: dict, deadline: float) -> Iterator[object]:
    """What the program answers, as it comes. Raises OutOfTime when it had to be ended."""
    proc = subprocess.Popen([sys.executable, "-I", "-S", __file__], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.DEVNULL, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    timer = threading.Timer(max(0.0, deadline - time.monotonic()), proc.kill)
    timer.daemon = True
    timer.start()
    finished = False
    try:
        try:
            proc.stdin.write(json.dumps(request).encode("ascii"))
            proc.stdin.close()
        except OSError:                                       # ended already: told below
            pass
        for line in proc.stdout:
            if not line.endswith(b"\n"):                      # cut off in the middle
                break
            answer = json.loads(line)
            if answer is True:
                finished = True
                break
            yield answer
        if not finished:
            if time.monotonic() < deadline:
                raise RuntimeError("the search program ended early")
            raise OutOfTime
    finally:
        timer.cancel()
        proc.kill()
        for pipe in (proc.stdin, proc.stdout):
            try:
                pipe.close()
            except OSError:
                pass
        proc.wait()


def search_files(files: list[tuple[str, str]], pattern: str, *, ignore_case: bool, mode: str, context: int, limit: int,
                 max_bytes: int, deadline: float) -> Iterator[tuple]:
    """(rel, count, shown lines, cut) for every file (rel, path) that matches, up to `limit` matches shown."""
    yield from _ask({"files": files, "pattern": pattern, "ignore_case": ignore_case, "mode": mode, "context": context,
                     "limit": limit, "max_bytes": max_bytes}, deadline)


def matching_rows(rows: list[str], pattern: str, *, ignore_case: bool, within_s: float = 10.0) -> list[int]:
    """The indexes of the rows that match."""
    return list(_ask({"rows": rows, "pattern": pattern, "ignore_case": ignore_case}, time.monotonic() + within_s))


def main() -> None:
    request = json.loads(sys.stdin.buffer.read())
    out = sys.stdout

    def say(answer: object) -> None:
        out.write(json.dumps(answer) + "\n")
        out.flush()

    test = re.compile(request["pattern"], re.IGNORECASE if request["ignore_case"] else 0).search
    for i, row in enumerate(request.get("rows", ())):
        if test(row):
            say(i)
    room = request.get("limit", 0)
    for rel, path in request.get("files", ()):
        try:
            with open(path, "rb") as f:
                raw = f.read(request["max_bytes"] + 1)
        except OSError:
            continue
        if len(raw) > request["max_bytes"]:
            continue
        found = scan(rel, raw, test, request["mode"], request["context"], room)
        if found:
            say([rel, *found])
            room -= found[0] if request["mode"] == "content" else 1
            if found[2] or room < 0:
                break
    say(True)


if __name__ == "__main__":
    main()
