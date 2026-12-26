"""The shape of a workflow and the rule for what happens next. Pure functions: nothing here reads a database or a clock.

    {"steps": [{"id": "s1", "name": "Look it up", "kind": "ask", "bot": 3, "text": "Find news about {{input}}", "x": 40, "y": 40, "after": []},
               {"id": "s2", "name": "Anything?", "kind": "check", "text": "{{s1}}", "op": "contains", "value": "yes", "after": [{"step": "s1"}]},
               {"id": "s3", "name": "Tell me", "kind": "send", "bot": 3, "chat": "123", "text": "{{s1}}", "after": [{"step": "s2", "when": "yes"}]}]}

ask      a bot answers `text`, in a conversation of its own
check    compares `text` with `value`: the way on is "yes" or "no"
approve  waits until the owner answers yes or no
wait     waits `minutes`
send     a bot sends `text` to the chat `chat`

A step starts when every step it comes after has ended and at least one of those ways leads to it. When none does, it is skipped.
`{{input}}` is what the run was started with, `{{s1}}` the result of step s1.
"""
from __future__ import annotations

import re
from typing import Any

KINDS = {"ask": "Ask a bot", "check": "Check", "approve": "Ask me first", "wait": "Wait", "send": "Send a message"}
OPS = {"contains": "contains", "not_contains": "does not contain", "is": "is exactly", "empty": "is empty", "more": "is a number more than",
       "less": "is a number less than"}
MAX_STEPS = 40
MAX_TEXT = 8000
MAX_WAIT = 60 * 24 * 31
MAX_RESULT = 20_000          # characters kept of a step's result, and put in for one {{...}}
ENDED = ("done", "failed", "skipped")
_ID = re.compile(r"[a-z][a-z0-9_]{0,23}")
_REF = re.compile(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}")
_BRANCHING = ("check", "approve")


class WorkflowError(ValueError):
    """Something the owner can put right; the message is shown as it is."""


def refs(text: str) -> list[str]:
    return list(dict.fromkeys(_REF.findall(text or "")))


def fill(text: str, values: dict[str, str]) -> str:
    """`text` with every {{name}} replaced, once: what is put in is never looked through again."""
    return _REF.sub(lambda m: values.get(m.group(1), "")[:MAX_RESULT], text)


def before(steps: list[dict]) -> dict[str, set[str]]:
    """Every step that has to end before each step can start, near and far. WorkflowError when they go in a circle."""
    direct = {s["id"]: [a["step"] for a in s["after"]] for s in steps}
    done: dict[str, set[str]] = {}
    left = dict(direct)
    while left:
        ready = [sid for sid, deps in left.items() if all(d in done for d in deps)]
        if not ready:
            names = {s["id"]: s["name"] for s in steps}
            raise WorkflowError("These steps wait for each other in a circle: " + ", ".join(names[x] for x in left))
        for sid in ready:
            done[sid] = set(left[sid]).union(*(done[d] for d in left[sid]))
            del left[sid]
    return done


def clean(spec: Any) -> dict:
    """The workflow with only what ABP uses, or WorkflowError saying what is wrong with it."""
    raw = spec.get("steps") if isinstance(spec, dict) else None
    if not isinstance(raw, list) or not raw:
        raise WorkflowError("Add a step first")
    if len(raw) > MAX_STEPS:
        raise WorkflowError(f"A workflow has at most {MAX_STEPS} steps")
    steps = []
    for r in raw:
        if not isinstance(r, dict) or not isinstance(r.get("id"), str) or not _ID.fullmatch(r["id"]) or r["id"] == "input":
            raise WorkflowError("A step has no usable id")
        name = str(r.get("name") or "").strip()[:60]
        if not name:
            raise WorkflowError("Every step needs a name")
        if r.get("kind") not in KINDS:
            raise WorkflowError(f"“{name}” is of a kind ABP does not know")
        after = r.get("after") if isinstance(r.get("after"), list) else []
        if not all(isinstance(a, dict) and isinstance(a.get("step"), str) for a in after):
            raise WorkflowError(f"“{name}” comes after something that is not a step")
        s = {"id": r["id"], "name": name, "kind": r["kind"], "x": _spot(r.get("x")), "y": _spot(r.get("y")),
             "after": [{"step": a["step"], **({"when": a["when"]} if a.get("when") in ("yes", "no") else {})} for a in after]}
        steps.append(s | _own(r, name))
    by = {s["id"]: s for s in steps}
    if len(by) != len(steps):
        raise WorkflowError("Two steps have the same id")
    for s in steps:
        seen = [a["step"] for a in s["after"]]
        if any(x not in by for x in seen):
            raise WorkflowError(f"“{s['name']}” comes after a step that is not there")
        if len(set(seen)) != len(seen):
            raise WorkflowError(f"“{s['name']}” comes after the same step twice")
        if any("when" in a and by[a["step"]]["kind"] not in _BRANCHING for a in s["after"]):
            raise WorkflowError(f"“{s['name']}” waits for a yes or no from a step that gives none")
    earlier = before(steps)
    for s in steps:
        for ref in refs(s.get("text", "")):
            if ref != "input" and ref not in earlier[s["id"]]:
                what = f"“{by[ref]['name']}”, which does not come before it" if ref in by else f"{{{{{ref}}}}}, which is not a step"
                raise WorkflowError(f"“{s['name']}” uses the result of {what}")
    return {"steps": steps}


def _spot(v: Any) -> int:
    return max(0, min(5000, int(v))) if isinstance(v, (int, float)) and not isinstance(v, bool) and v == v else 0


def _own(r: dict, name: str) -> dict:
    """The fields that belong to the step's kind."""
    kind, out = r["kind"], {}
    if kind != "wait":
        text = r.get("text")
        if not isinstance(text, str) or not text.strip():
            raise WorkflowError(f"“{name}” has nothing in its text")
        if len(text) > MAX_TEXT:
            raise WorkflowError(f"The text of “{name}” is longer than {MAX_TEXT} characters")
        out["text"] = text
    if kind in ("ask", "send"):
        if not isinstance(r.get("bot"), int) or isinstance(r["bot"], bool):
            raise WorkflowError(f"Choose a bot for “{name}”")
        out["bot"] = r["bot"]
    if kind == "send":
        out["chat"] = str(r.get("chat") or "").strip()[:200]
        if not out["chat"]:
            raise WorkflowError(f"“{name}” needs the chat to send to")
    if kind == "check":
        if r.get("op") not in OPS:
            raise WorkflowError(f"Choose what “{name}” checks for")
        out |= {"op": r["op"], "value": str(r.get("value") or "").strip()[:500]}
        if out["op"] in ("more", "less") and number(out["value"]) is None:
            raise WorkflowError(f"“{name}” compares with a number, so give it one")
        if out["op"] in ("contains", "not_contains", "is") and not out["value"]:
            raise WorkflowError(f"“{name}” has nothing to compare with")
    if kind == "wait":
        m = r.get("minutes")
        if not isinstance(m, (int, float)) or isinstance(m, bool) or not 0 < m <= MAX_WAIT:
            raise WorkflowError(f"“{name}” waits between 1 minute and 31 days")
        out["minutes"] = m
    return out


def number(text: str) -> Any:
    """The number `text` is, or None. "1,250.5" and " 7 % " count; a sentence with a number in it does not."""
    m = re.fullmatch(r"\s*[^\w\s.,+-]?\s*([+-]?\d[\d,]*(?:\.\d+)?|[+-]?\.\d+)\s*[^\w\s.,]?\s*", text)
    return float(m.group(1).replace(",", "")) if m else None


def check(step: dict, text: str) -> str:
    """"yes" or "no". WorkflowError when a number was needed and the text is not one."""
    op, value, t = step["op"], step["value"], text.strip()
    if op in ("more", "less"):
        n = number(t)
        if n is None:
            raise WorkflowError(f"“{t[:80]}” is not a number, so it cannot be compared with {value}")
        ok = n > number(value) if op == "more" else n < number(value)
    elif op == "empty":
        ok = not t
    elif op == "is":
        ok = t.casefold() == value.casefold()
    else:
        ok = (value.casefold() in t.casefold()) == (op == "contains")
    return "yes" if ok else "no"


def next_steps(steps: list[dict], state: dict[str, dict]) -> tuple[list[str], list[str]]:
    """(steps that can start now, steps that are skipped now). `state`: {id: {status, outcome}}. A failed step holds up what comes after it."""
    start, skip = [], []
    gone = {sid: s["status"] for sid, s in state.items()}
    moved = True
    while moved:                                  # a skipped step can decide the next one
        moved = False
        for s in steps:
            if gone[s["id"]] != "pending":
                continue
            if any(gone[a["step"]] not in ("done", "skipped") for a in s["after"]):
                continue
            leads = not s["after"] or any(gone[a["step"]] == "done" and a.get("when") in (None, state[a["step"]].get("outcome")) for a in s["after"])
            gone[s["id"]] = "started" if leads else "skipped"
            (start if leads else skip).append(s["id"])
            moved = True
    return start, skip
