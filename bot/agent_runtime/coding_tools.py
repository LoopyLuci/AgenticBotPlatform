"""Editing, search and planning tools for the native agent (roadmap P1).

    edit_file    replace text in a file (exact match, with a careful fuzzy fallback)
    multi_edit   several edits to one file, all or nothing
    apply_patch  a unified diff across one or more files, all or nothing; removed files go to the trash
    trash_list   files this workspace removed that are still in the trash
    trash_restore  put a trashed file back (never over a live path)
    grep         search file contents (regular expressions)
    glob         find files by pattern
    todo_write / todo_read   the agent's own task list for the session

Every path goes through the workspace guard. Changing an existing file requires that
the agent has read it in this session and that it has not changed since: an edit is
then always based on what is really there, and a concurrent change (a person, a
formatter, another agent) is noticed instead of overwritten. Set
`native_agent.require_read_before_write: false` to relax that.

Nothing here needs a third-party package.
"""

from __future__ import annotations

import asyncio
import difflib
import fnmatch
import json
import os
import re
import stat
import subprocess
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable, Optional

from bot import fsutil
from bot.agent_runtime import regex_search, toolspec, trash
from bot.agent_runtime.errors import ToolError, safe_path
from bot.agent_runtime.state import safe_name, state_dir

SKIP_DIRS = frozenset({".git", ".hg", ".svn", "node_modules", "__pycache__", ".venv", "venv", ".mypy_cache",
                       ".pytest_cache", ".tox", "target", "dist", "build", toolspec.SPILL_DIR})
MAX_FILE_BYTES = 2_000_000
GREP_DEFAULT_RESULTS = 200
GLOB_MAX = 200
SEARCH_TIME_BUDGET_S = 20.0
DIFF_MAX_LINES = 60
NOTEBOOK_OUTPUT_CHARS = 500
PDF_MAX_PAGES = 50


# ---- tracking what the agent has read -----------------------------------------
_reads: dict[tuple[str, str], tuple[int, int]] = {}


def _sig(path: Path) -> tuple[int, int]:
    st = path.stat()
    return (st.st_mtime_ns, st.st_size)


def record_read(path: Path) -> None:
    try:
        _reads[(toolspec.current_session(), str(path))] = _sig(path)
    except OSError:
        pass


def _require_read_first() -> bool:
    try:
        from bot.config import config

        return bool((config.current.get("native_agent") or {}).get("require_read_before_write", True))
    except Exception:  # noqa: BLE001
        return True


def require_fresh(path: Path, rel: str) -> None:
    """Refuse to change a file the agent has not read, or that changed after it did."""
    if not _require_read_first():
        return
    seen = _reads.get((toolspec.current_session(), str(path)))
    if seen is None:
        raise ToolError(f"read {rel} with read_file before changing it, so the change is based on what is really there")
    try:
        now = _sig(path)
    except OSError as exc:
        raise ToolError(f"{rel} is no longer readable") from exc
    if now != seen:
        raise ToolError(f"{rel} changed on disk after you read it; read it again before changing it")


def forget_reads() -> None:
    _reads.clear()


# ---- reading and writing text ---------------------------------------------------
def _load(path: Path, rel: str) -> tuple[str, str]:
    """(text with LF line ends, the file's original line ending)."""
    if path.stat().st_size > MAX_FILE_BYTES * 5:
        raise ToolError(f"{rel} is too large to edit ({path.stat().st_size} bytes)")
    raw = path.read_bytes()
    if b"\x00" in raw[:8192]:
        raise ToolError(f"{rel} is a binary file")
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ToolError(f"{rel} is not valid UTF-8 text") from exc
    eol = "\r\n" if "\r\n" in text else "\n"
    return text.replace("\r\n", "\n"), eol


def _save(path: Path, text: str, eol: str) -> None:
    """Atomic: write beside the target, then replace, so a crash never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".abp-tmp")
    data = (text.replace("\n", eol) if eol != "\n" else text).encode("utf-8")
    try:
        tmp.write_bytes(data)
        fsutil.replace(tmp, path)
        from bot.agent_runtime import code_intel

        code_intel.note_written(path)     # formatters and language servers follow up (code_intel.py)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass


def _diff(before: str, after: str, rel: str) -> str:
    lines = list(difflib.unified_diff(before.split("\n"), after.split("\n"), f"a/{rel}", f"b/{rel}", n=2, lineterm=""))
    if len(lines) > DIFF_MAX_LINES:
        lines = lines[:DIFF_MAX_LINES] + [f"... ({len(lines) - DIFF_MAX_LINES} more diff lines)"]
    return "\n".join(lines)


# ---- edits ----------------------------------------------------------------------
def _indent(line: str) -> str:
    return line[: len(line) - len(line.lstrip())]


def apply_edit(text: str, old: str, new: str, replace_all: bool = False) -> tuple[str, int, str]:
    """Replace `old` with `new` in `text`. Returns (new text, replacements, how).
    Exact match first. If there is none, a whole-line match that ignores indentation
    and trailing whitespace is accepted when it is unique, with the replacement
    re-indented to fit. Anything ambiguous is refused, never guessed."""
    if old == new:
        raise ToolError("old_string and new_string are identical; nothing to change")
    old, new = old.replace("\r\n", "\n"), new.replace("\r\n", "\n")
    count = text.count(old)
    if count == 1 or (count > 1 and replace_all):
        return text.replace(old, new), count, "exact"
    if count > 1:
        where = [text.count("\n", 0, m.start()) + 1 for m in re.finditer(re.escape(old), text)][:5]
        raise ToolError(f"old_string matches {count} places (lines {where}); add surrounding lines so it is unique, "
                        "or set replace_all to change every one")

    old_lines = old.split("\n")
    if old_lines and old_lines[-1] == "":
        old_lines.pop()
    new_lines = new.split("\n")
    if old.endswith("\n") and new_lines and new_lines[-1] == "":
        new_lines.pop()
    if not any(line.strip() for line in old_lines):
        raise ToolError("old_string is blank")
    lines = text.split("\n")
    width = len(old_lines)
    hits = [i for i in range(len(lines) - width + 1)
            if all(lines[i + k].strip() == old_lines[k].strip() for k in range(width))]
    if not hits:
        first = next(line.strip() for line in old_lines if line.strip())
        close = difflib.get_close_matches(first, [ln.strip() for ln in lines if ln.strip()], n=1, cutoff=0.6)
        hint = ""
        if close:
            at = next(i for i, ln in enumerate(lines) if ln.strip() == close[0]) + 1
            hint = f" The closest line is {at}: {close[0][:120]!r}."
        raise ToolError("old_string was not found in the file." + hint + " Read the file again and copy the text exactly.")
    if len(hits) > 1:
        raise ToolError(f"old_string matches {len(hits)} places once whitespace is ignored "
                        f"(lines {[h + 1 for h in hits[:5]]}); add surrounding lines so it is unique")
    at = hits[0]
    file_indent = _indent(next(lines[at + k] for k in range(width) if lines[at + k].strip()))
    old_indent = _indent(next(ln for ln in old_lines if ln.strip()))
    if file_indent != old_indent:
        new_lines = [file_indent + ln[len(old_indent):] if ln.startswith(old_indent) else ln for ln in new_lines]
    lines[at:at + width] = new_lines
    return "\n".join(lines), 1, "whitespace-insensitive"


def verify_saved(path: Path, rel: str, expected: str) -> str:
    """Read the file back after an edit. A write that did not land (another writer, a formatter, a sync tool) is an error;
    a Python file that no longer parses gets a warning naming the line, so the model fixes it in its next step instead of
    learning it from a failing test much later."""
    try:
        got = path.read_bytes().decode("utf-8", errors="replace").replace("\r\n", "\n")
    except OSError as exc:
        raise ToolError(f"{rel} could not be read back after the edit: {exc}") from exc
    if got != expected:
        raise ToolError(f"{rel} does not hold the edit after saving (something else changed it); read it again and redo the edit")
    if path.suffix == ".py":
        try:
            compile(got, rel, "exec", dont_inherit=True)
        except SyntaxError as exc:
            return f"\nWARNING: {rel} no longer parses: {exc.msg} at line {exc.lineno}. Fix that line next."
    return ""


async def _edit_file(inp: dict, *, workspace: Path, instance_id=None, device_tier=None) -> str:
    rel = inp.get("path") or ""
    path = safe_path(workspace, rel)
    old, new = inp.get("old_string"), inp.get("new_string")
    if not isinstance(old, str) or not isinstance(new, str):
        raise ToolError("old_string and new_string are required")
    if not path.exists():
        if old == "":
            _save(path, new, "\n")
            record_read(path)
            return f"Created {rel} ({len(new)} characters)."
        raise ToolError(f"{rel!r} does not exist (to create a file use write_file, or edit_file with an empty old_string)")
    if not path.is_file():
        raise ToolError(f"{rel!r} is not a file")
    if old == "":
        raise ToolError("old_string is empty; to replace a whole file use write_file")
    require_fresh(path, rel)
    text, eol = _load(path, rel)
    new_text, n, how = apply_edit(text, old, new, bool(inp.get("replace_all")))
    _save(path, new_text, eol)
    warn = verify_saved(path, rel, new_text)
    record_read(path)
    note = "" if how == "exact" else f" ({how} match)"
    return f"Edited {rel}: {n} replacement{'s' if n != 1 else ''}{note}.\n{_diff(text, new_text, rel)}{warn}"


async def _multi_edit(inp: dict, *, workspace: Path, instance_id=None, device_tier=None) -> str:
    rel = inp.get("path") or ""
    path = safe_path(workspace, rel)
    edits = inp.get("edits")
    if not isinstance(edits, list) or not edits:
        raise ToolError("edits must be a non-empty list of {old_string, new_string}")
    if len(edits) > 50:
        raise ToolError("at most 50 edits per call")
    if not path.is_file():
        raise ToolError(f"{rel!r} does not exist or is not a file")
    require_fresh(path, rel)
    original, eol = _load(path, rel)
    text, total = original, 0
    for i, edit in enumerate(edits, 1):
        if not isinstance(edit, dict) or not isinstance(edit.get("old_string"), str) or not isinstance(edit.get("new_string"), str):
            raise ToolError(f"edit {i}: needs old_string and new_string")
        if edit["old_string"] == "":
            raise ToolError(f"edit {i}: old_string is empty")
        try:
            text, n, _ = apply_edit(text, edit["old_string"], edit["new_string"], bool(edit.get("replace_all")))
        except ToolError as exc:
            raise ToolError(f"edit {i} of {len(edits)}: {exc} (nothing was changed)") from exc
        total += n
    _save(path, text, eol)
    warn = verify_saved(path, rel, text)
    record_read(path)
    return f"Edited {rel}: {len(edits)} edits, {total} replacements.\n{_diff(original, text, rel)}{warn}"


# ---- unified diffs --------------------------------------------------------------
@dataclass
class _Hunk:
    old_start: int
    old: list[str] = field(default_factory=list)
    new: list[str] = field(default_factory=list)


@dataclass
class _FilePatch:
    old_name: Optional[str]
    new_name: Optional[str]
    hunks: list[_Hunk] = field(default_factory=list)


_HUNK = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _patch_name(raw: str) -> Optional[str]:
    name = raw.split("\t")[0].strip()
    if name == "/dev/null":
        return None
    if name.startswith(("a/", "b/")):
        name = name[2:]
    return name.strip('"')


def parse_patch(patch: str) -> list[_FilePatch]:
    lines = patch.replace("\r\n", "\n").split("\n")
    i, files = 0, []
    while i < len(lines):
        if not lines[i].startswith("--- "):
            i += 1
            continue
        old_name = _patch_name(lines[i][4:])
        i += 1
        if i >= len(lines) or not lines[i].startswith("+++ "):
            raise ToolError("malformed patch: a '--- ' line must be followed by a '+++ ' line")
        fp = _FilePatch(old_name, _patch_name(lines[i][4:]))
        i += 1
        while i < len(lines) and lines[i].startswith("@@"):
            m = _HUNK.match(lines[i])
            if not m:
                raise ToolError(f"malformed hunk header: {lines[i][:80]!r}")
            old_count = int(m.group(2)) if m.group(2) is not None else 1
            new_count = int(m.group(4)) if m.group(4) is not None else 1
            hunk = _Hunk(old_start=int(m.group(1)))
            i += 1
            while (len(hunk.old) < old_count or len(hunk.new) < new_count) and i < len(lines):
                line = lines[i]
                tag, body = (line[:1], line[1:])
                if line.startswith("\\"):
                    i += 1
                    continue
                if tag == "+":
                    hunk.new.append(body)
                elif tag == "-":
                    hunk.old.append(body)
                elif tag == " " or line == "":
                    hunk.old.append(body)
                    hunk.new.append(body)
                else:
                    break
                i += 1
            if len(hunk.old) != old_count or len(hunk.new) != new_count:
                raise ToolError(f"hunk at line {hunk.old_start} is shorter than its header says")
            fp.hunks.append(hunk)
        if not fp.hunks:
            raise ToolError(f"patch for {fp.new_name or fp.old_name} has no hunks")
        files.append(fp)
    if not files:
        raise ToolError("no file changes found; expected a unified diff ('--- a/x', '+++ b/x', '@@ ... @@')")
    return files


def _find(cur: list[str], old: list[str], guess: int) -> Optional[int]:
    """Where `old` occurs in `cur`, nearest to `guess`; exact first, then ignoring trailing whitespace."""
    if not old:
        return max(0, min(guess, len(cur)))
    for norm in (lambda s: s, lambda s: s.rstrip()):
        want = [norm(x) for x in old]
        best = None
        for p in range(0, len(cur) - len(old) + 1):
            if [norm(x) for x in cur[p:p + len(old)]] == want and (best is None or abs(p - guess) < abs(best - guess)):
                best = p
        if best is not None:
            return best
    return None


def _apply_hunks(text: str, fp: _FilePatch, label: str) -> str:
    lines = text.split("\n")
    trailing = bool(lines) and lines[-1] == ""
    if trailing:
        lines.pop()
    offset = 0
    for n, hunk in enumerate(fp.hunks, 1):
        guess = max(hunk.old_start - 1, 0) + offset
        at = _find(lines, hunk.old, guess)
        if at is None:
            raise ToolError(f"hunk {n} for {label} does not apply: its context was not found near line {hunk.old_start}")
        lines[at:at + len(hunk.old)] = hunk.new
        offset += len(hunk.new) - len(hunk.old)
    return "\n".join(lines) + ("\n" if trailing or not text else "")


async def _apply_patch(inp: dict, *, workspace: Path, instance_id=None, device_tier=None) -> str:
    patch = inp.get("patch")
    if not isinstance(patch, str) or not patch.strip():
        raise ToolError("patch is required (a unified diff)")
    plan: list[tuple[Path, Optional[str], str, str]] = []      # path, new text (None = delete), eol, label
    removals: list[Path] = []
    for fp in parse_patch(patch):
        target_rel = fp.new_name or fp.old_name
        if fp.old_name is None:                               # a new file
            path = safe_path(workspace, fp.new_name)
            if path.exists():
                raise ToolError(f"{fp.new_name} already exists; a patch that creates a file cannot overwrite it")
            plan.append((path, _apply_hunks("", fp, fp.new_name), "\n", fp.new_name))
            continue
        src = safe_path(workspace, fp.old_name)
        if not src.is_file():
            raise ToolError(f"{fp.old_name} does not exist")
        named = Path(workspace) / fp.old_name                 # safe_path resolves links; the name the patch gave is what matters
        if named.is_symlink() and (fp.new_name is None or fp.new_name != fp.old_name):
            raise ToolError(f"{fp.old_name} is a link; apply_patch does not delete or rename links (nothing was changed)")
        require_fresh(src, fp.old_name)
        text, eol = _load(src, fp.old_name)
        new_text = _apply_hunks(text, fp, fp.old_name)
        if fp.new_name is None:                               # deleted
            if new_text.strip():
                raise ToolError(f"patch deletes {fp.old_name} but leaves content behind")
            removals.append(src)
        elif fp.new_name != fp.old_name:                      # renamed
            dest = safe_path(workspace, fp.new_name)
            if dest.exists():
                raise ToolError(f"{fp.new_name} already exists")
            plan.append((dest, new_text, eol, fp.new_name))
            removals.append(src)
        else:
            plan.append((src, new_text, eol, target_rel))
    for path, new_text, eol, _ in plan:                       # nothing is written until every hunk applied
        _save(path, new_text, eol)
        record_read(path)
    for path in removals:                                     # moved to the trash, never unlinked (trash.py, contract C3)
        trash.trash_file(workspace, path, session=toolspec.current_session(), reason="apply_patch: deleted or renamed away")
        _reads.pop((toolspec.current_session(), str(path)), None)
    names = [label for _, _, _, label in plan] + [f"(deleted) {p.name}" for p in removals]
    return f"Patch applied to {len(names)} file(s): " + ", ".join(names)


async def _trash_list(inp: dict, *, workspace: Path, instance_id=None, device_tier=None) -> str:
    rows = trash.items(workspace=workspace)
    if not rows:
        return "Nothing this workspace removed is in the trash."
    return "\n".join(f"{r['id']}  {r['original']}  {r['size']} bytes  {r['days_left']} days left" for r in rows)


async def _trash_restore(inp: dict, *, workspace: Path, instance_id=None, device_tier=None) -> str:
    item_id = inp.get("id")
    if not isinstance(item_id, str) or not item_id.strip():
        raise ToolError("id is required (take it from trash_list)")
    try:
        res = trash.restore(item_id.strip(), workspace=workspace)
    except trash.TrashError as exc:
        raise ToolError(str(exc)) from exc
    return f"Restored {res['restored']}"


# ---- search ---------------------------------------------------------------------
def _walk(root: Path, deadline: float):
    """Files under root, skipping vendored and generated folders (unless root is one)."""
    if root.is_file():
        yield root
        return
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS)
        for name in sorted(filenames):
            if time.monotonic() > deadline:
                return
            yield Path(dirpath) / name


@dataclass
class _Listing:
    """The files a search looks at, and the folders left out because .gitignore names them."""
    files: Iterable[Path]
    ignored: list[str] = field(default_factory=list)


def _git_ls(root: Path, *args: str) -> Optional[list[str]]:
    # The folder may hold somebody else's repository: core.fsmonitor in its config would name a program for git to run.
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
    try:
        proc = subprocess.run(["git", "-c", "core.fsmonitor=false", "-C", str(root), "ls-files", "-z", "--others",
                               "--exclude-standard", *args],
                              capture_output=True, timeout=SEARCH_TIME_BUDGET_S / 2, check=False,
                              env={**env, "GIT_OPTIONAL_LOCKS": "0"},
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return [r for r in proc.stdout.decode("utf-8", errors="replace").split("\0") if r]


def _listing(root: Path, deadline: float) -> _Listing:
    """In a git checkout: its tracked and new files, and single files .gitignore names, but not whole ignored folders. Those
    hold build output, data and copies of the project, and walking them used up the time before the project itself was
    searched. Elsewhere, and when `root` is itself an ignored folder: everything below it."""
    listed = _git_ls(root, "--cached") if root.is_dir() else None
    if not listed:
        return _Listing(_walk(root, deadline))
    extra = _git_ls(root, "--ignored", "--directory") or []

    def vendored(rel: str) -> bool:
        return any(part in SKIP_DIRS for part in rel.rstrip("/").split("/")[:None if rel.endswith("/") else -1])

    ignored = [r for r in extra if r.endswith("/") and not vendored(r)]
    ignored = [r for r in ignored if not any(r != o and r.startswith(o) for o in ignored)]

    def files():
        for rel in dict.fromkeys(listed + [r for r in extra if not r.endswith("/")]):
            if time.monotonic() > deadline:
                return
            if vendored(rel):
                continue
            path = root / rel
            try:
                mode = path.lstat().st_mode
                if stat.S_ISLNK(mode) and not path.is_file():
                    continue
            except OSError:                                   # listed by git, deleted from the disk
                continue
            if stat.S_ISDIR(mode):                            # a repository inside this one
                yield from _walk(path, deadline)
            else:
                yield path
    return _Listing(files(), ignored)


def _ignored_note(ignored: list[str]) -> str:
    if not ignored:
        return ""
    names = ", ".join(r.rstrip("/") for r in ignored[:8]) + (f" and {len(ignored) - 8} more" if len(ignored) > 8 else "")
    return f" (not searched, because .gitignore names them: {names}; give one as path to search it)"


_TIMED_OUT = "the search ran out of time, so this is not everything; narrow the path or use a simpler pattern"


def _path_match(names: list[str], pattern: list[str]) -> bool:
    """A path against a pattern as pathlib reads it: * stays inside one name, ** is any number of folders."""
    if not pattern:
        return not names
    if pattern[0] == "**":
        rest = pattern[1:]
        return not rest or any(_path_match(names[i:], rest) for i in range(len(names)))
    return bool(names) and fnmatch.fnmatch(names[0], pattern[0]) and _path_match(names[1:], pattern[1:])


def _matches_glob(rel: str, pattern: Optional[str]) -> bool:
    if not pattern:
        return True
    if "/" not in pattern:
        return fnmatch.fnmatch(rel.rsplit("/", 1)[-1], pattern)
    # fnmatch lets * cross folders, which this argument always allowed; the other reading lets src/**/x.py find src/x.py.
    return fnmatch.fnmatch(rel, pattern) or _path_match(rel.split("/"), pattern.split("/"))


def _search_text(files: Iterable[Path], workspace: Path, text: str, mode: str, context: int, limit: int):
    """Plain text, which is quick to look for: matched here, as the files are listed."""
    needle, room = text.encode("utf-8"), limit
    for file in files:
        try:
            if file.stat().st_size > MAX_FILE_BYTES:
                continue
            raw = file.read_bytes()
        except OSError:
            continue
        if needle not in raw:
            continue
        rel = file.relative_to(workspace).as_posix()
        found = regex_search.scan(rel, raw, lambda line: text in line, mode, context, room)
        if found:
            yield (rel, *found)
            room -= found[0] if mode == "content" else 0


def _grep_sync(workspace: Path, inp: dict) -> str:
    pattern = inp.get("pattern")
    if not isinstance(pattern, str) or not pattern:
        raise ToolError("pattern is required")
    workspace = Path(workspace).resolve()
    root = safe_path(workspace, inp.get("path") or ".")
    if not root.exists():
        raise ToolError(f"{inp.get('path')!r} does not exist")
    flags = re.IGNORECASE if inp.get("ignore_case") else 0
    try:
        rx = re.compile(re.escape(pattern) if inp.get("fixed_strings") else pattern, flags)
    except re.error as exc:
        raise ToolError(f"invalid regular expression: {exc}") from exc
    mode = inp.get("output_mode") or "content"
    if mode not in ("content", "files", "count"):
        raise ToolError("output_mode must be content, files or count")
    context = max(0, min(int(inp.get("context") or 0), 10))
    limit = max(1, min(int(inp.get("max_results") or GREP_DEFAULT_RESULTS), 2000))
    deadline = time.monotonic() + SEARCH_TIME_BUDGET_S
    listing = _listing(root, deadline)
    files = (f for f in listing.files if _matches_glob(f.relative_to(workspace).as_posix(), inp.get("glob")))
    if not flags and (inp.get("fixed_strings") or re.escape(pattern) == pattern):
        found = _search_text(files, workspace, pattern, mode, context, limit)
    else:                                                     # a pattern can take forever, so it is matched in its own process
        found = regex_search.search_files([(f.relative_to(workspace).as_posix(), str(f)) for f in files], rx.pattern,
                                          ignore_case=bool(flags), mode=mode, context=context, limit=limit,
                                          max_bytes=MAX_FILE_BYTES, deadline=deadline)
    out: list[str] = []
    files_with, counts, total, truncated, timed_out = [], {}, 0, False, False
    try:
        for rel, count, shown, cut in found:
            if (mode == "content" and total >= limit) or (mode != "content" and len(files_with) >= limit):
                truncated = True
                break
            files_with.append(rel)
            counts[rel] = count
            out.extend(shown)
            total += count
            if cut:
                truncated = True
                break
    except regex_search.OutOfTime:
        timed_out = True
    except (OSError, RuntimeError) as exc:
        raise ToolError(f"the search could not be run: {exc}") from exc
    timed_out = timed_out or time.monotonic() > deadline
    if mode == "files":
        out = files_with[:limit]
    elif mode == "count":
        out = [f"{f}:{counts[f]}" for f in files_with[:limit]]
    if not out:
        return "No matches." + (f" ({_TIMED_OUT})" if timed_out else "") + _ignored_note(listing.ignored)
    note = ""
    if truncated:
        note = (f"\n... (stopped at {limit} matches; narrow the pattern, path or glob)" if mode == "content"
                else f"\n... (more than {limit} files)")
    elif timed_out:
        note = f"\n... ({_TIMED_OUT})"
    return "\n".join(out) + note


async def _grep(inp: dict, *, workspace: Path, instance_id=None, device_tier=None) -> str:
    return await asyncio.to_thread(_grep_sync, workspace, inp)


def _glob_sync(workspace: Path, inp: dict) -> str:
    pattern = inp.get("pattern")
    if not isinstance(pattern, str) or not pattern:
        raise ToolError("pattern is required")
    if Path(pattern).anchor or pattern.startswith(("/", "\\")) or ".." in Path(pattern).parts:
        raise ToolError("pattern must be relative and stay inside the working directory")
    workspace = Path(workspace).resolve()
    root = safe_path(workspace, inp.get("path") or ".")
    if not root.is_dir():
        raise ToolError(f"{inp.get('path') or '.'!r} is not a folder")
    # The folders the pattern names outright are where the search starts, so an ignored folder can be named in the pattern too.
    parts = [p for p in pattern.replace("\\", "/").split("/") if p not in ("", ".")]
    while len(parts) > 1 and not re.search(r"[*?[]", parts[0]):
        if parts[0] in SKIP_DIRS:
            return f"No files match. ({parts[0]} is skipped; give it as path to search it)"
        root = root / parts.pop(0)
    if not parts:
        raise ToolError("pattern is required")
    root = safe_path(workspace, str(root))                    # a link among those folders must not lead outside
    if not root.is_dir():
        return "No files match."
    parts = [p for i, p in enumerate(parts) if p != "**" or parts[i - 1:i] != ["**"]]
    found = []
    deadline = time.monotonic() + SEARCH_TIME_BUDGET_S
    listing = _listing(root, deadline)
    for p in listing.files:
        if not _path_match(list(p.relative_to(root).parts), parts):
            continue
        try:
            found.append((p.stat().st_mtime, p.relative_to(workspace).as_posix()))
        except (OSError, ValueError):
            continue
    timed_out = time.monotonic() > deadline
    if not found:
        return "No files match." + (f" ({_TIMED_OUT})" if timed_out else "") + _ignored_note(listing.ignored)
    found.sort(key=lambda t: (-t[0], t[1]))
    shown = [name for _, name in found[:GLOB_MAX]]
    more = f"\n... ({len(found) - GLOB_MAX} more; narrow the pattern)" if len(found) > GLOB_MAX else ""
    if timed_out:
        more += f"\n... ({_TIMED_OUT})"
    return "\n".join(shown) + more


async def _glob(inp: dict, *, workspace: Path, instance_id=None, device_tier=None) -> str:
    return await asyncio.to_thread(_glob_sync, workspace, inp)


# ---- reading (used by read_file in tools.py) ------------------------------------
IMAGE_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".tif", ".tiff"}


def _notebook_text(path: Path) -> str:
    try:
        nb = json.loads(path.read_text(encoding="utf-8"))
        cells = nb["cells"]
    except (OSError, ValueError, KeyError) as exc:
        raise ToolError("could not read this notebook as JSON") from exc
    out = []
    for i, cell in enumerate(cells):
        source = cell.get("source", "")
        source = "".join(source) if isinstance(source, list) else str(source)
        out.append(f"# [cell {i}: {cell.get('cell_type', '?')}]\n{source}")
        for o in cell.get("outputs", []) or []:
            text = o.get("text") or (o.get("data") or {}).get("text/plain") or ""
            text = "".join(text) if isinstance(text, list) else str(text)
            if text.strip():
                out.append(f"# [output]\n{text[:NOTEBOOK_OUTPUT_CHARS]}")
    return "\n\n".join(out)


def _new_notebook() -> dict:
    return {"cells": [], "metadata": {}, "nbformat": 4, "nbformat_minor": 5}


async def _notebook_edit(inp: dict, *, workspace: Path, instance_id=None, device_tier=None) -> str:
    """Change one cell. Cells are numbered from 0, as read_file shows them. A changed code cell loses its old output: that output
    belongs to code that is no longer there."""
    rel = inp.get("path") or ""
    path = safe_path(workspace, rel)
    if path.suffix.lower() != ".ipynb":
        raise ToolError(f"{rel!r} is not a notebook (.ipynb); use edit_file")
    mode = str(inp.get("mode") or "replace")
    if mode not in ("replace", "insert", "delete"):
        raise ToolError("mode must be replace, insert or delete")
    kind = inp.get("cell_type")
    if kind is not None and kind not in ("code", "markdown", "raw"):
        raise ToolError("cell_type must be code, markdown or raw")
    source = inp.get("source")
    if mode != "delete" and not isinstance(source, str):
        raise ToolError("source is required (the cell's whole new text)")
    if path.exists():
        if not path.is_file():
            raise ToolError(f"{rel!r} is not a file")
        require_fresh(path, rel)
        text, eol = _load(path, rel)
        try:
            nb = json.loads(text)
        except ValueError as exc:
            raise ToolError(f"{rel} is not valid notebook JSON: {exc}") from exc
    elif mode == "insert":
        text, eol, nb = "", "\n", _new_notebook()
    else:
        raise ToolError(f"{rel!r} does not exist (mode insert creates a new notebook)")
    cells = nb.get("cells") if isinstance(nb, dict) else None
    if not isinstance(cells, list) or not all(isinstance(c, dict) for c in cells):
        raise ToolError(f"{rel} has no list of cells (only notebook format 4 is supported)")
    at = inp.get("cell")
    if at is None and mode == "insert":
        at = len(cells)
    last = len(cells) if mode == "insert" else len(cells) - 1
    if isinstance(at, bool) or not isinstance(at, int) or not 0 <= at <= last:
        raise ToolError(f"cell must be a number from 0 to {last}" if last >= 0 else f"{rel} has no cells; use mode insert")

    before = "" if mode == "insert" else cells[at].get("source", "")
    before = "".join(before) if isinstance(before, list) else str(before)
    after = "" if mode == "delete" else source.replace("\r\n", "\n")
    if mode == "delete":
        cells.pop(at)
    else:
        if mode == "insert":
            cell: dict = {"cell_type": kind or "code", "metadata": {}}
            if (nb.get("nbformat"), nb.get("nbformat_minor", 0)) >= (4, 5):
                cell["id"] = uuid.uuid4().hex[:8]           # required since format 4.5
            cells.insert(at, cell)
        else:
            cell = cells[at]
            cell["cell_type"] = kind or cell.get("cell_type") or "code"
        cell["source"] = after.splitlines(keepends=True)
        if cell["cell_type"] == "code":
            cell["execution_count"], cell["outputs"] = None, []
        else:
            cell.pop("execution_count", None)
            cell.pop("outputs", None)
    found = re.match(r"\{\n([ \t]+)", text)                 # keep the file's own indentation, so only this cell shows in a diff
    new_text = json.dumps(nb, ensure_ascii=False, indent=found.group(1) if found else 1)
    if not text or text.endswith("\n"):
        new_text += "\n"
    _save(path, new_text, eol)
    verify_saved(path, rel, new_text)
    record_read(path)
    done = {"replace": "Changed", "insert": "Added", "delete": "Deleted"}[mode]
    return f"{done} cell {at} of {rel}; it now has {len(cells)} cell{'s' if len(cells) != 1 else ''}.\n{_diff(before, after, f'{rel}#cell{at}')}"


def _pdf_text(path: Path) -> str:
    try:
        import pypdf
    except ImportError:
        return "[PDF: reading PDFs needs the optional 'pypdf' package (pip install pypdf); it is not installed here]"
    try:
        reader = pypdf.PdfReader(str(path))
        pages = reader.pages[:PDF_MAX_PAGES]
        found = [(p.extract_text() or "").strip() for p in pages]
        if not any(found):
            return f"[PDF with {len(reader.pages)} page(s) and no text in it: probably scanned pages]"
        text = "\n\n".join(f"# [page {i + 1}]\n{t}" for i, t in enumerate(found))
        more = f"\n\n... ({len(reader.pages) - PDF_MAX_PAGES} more pages)" if len(reader.pages) > PDF_MAX_PAGES else ""
        return text + more
    except Exception as exc:  # noqa: BLE001 - a bad PDF is a message, not a crash
        return f"[PDF could not be read: {exc}]"


BIG_FILE_CHARS = 12_000
_CODE_SUFFIXES = {".py", ".pyi", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".go", ".rs", ".java", ".kt", ".kts", ".cs",
                  ".swift", ".rb", ".php"}


def _navigation_hint(suffix: str, chars: int) -> str:
    """For a big source file read whole: say what costs less (the tools are in bot/codeintel)."""
    if suffix not in _CODE_SUFFIXES:
        return ""
    return (f"\n(Big source file, ~{int(chars / 3.5)} tokens. Next time: outline(path) lists its symbols with line ranges, "
            "read_symbol(target) returns one function or class, and read_file with offset/limit reads a range.)")


def read_text(path: Path, rel: str, *, offset: Optional[int] = None, limit: Optional[int] = None,
              numbered: bool = False, max_chars: int = 20000) -> str:
    """What read_file returns. Plain text is unchanged from before unless offset, limit or
    line numbers are asked for; notebooks and PDFs are turned into text; images and other
    binary files are reported, not dumped."""
    suffix = path.suffix.lower()
    record_read(path)
    if suffix in IMAGE_SUFFIXES:
        from bot.agent_runtime import vision

        turn = vision.shown.get()
        return turn.offer(path, rel) if turn is not None \
            else f"[image file {rel}, {path.stat().st_size} bytes; it cannot be shown as text]"
    if suffix == ".ipynb":
        text = _notebook_text(path)
    elif suffix == ".pdf":
        text = _pdf_text(path)
    else:
        raw = path.read_bytes()
        if b"\x00" in raw[:8192]:
            return f"[binary file {rel}, {len(raw)} bytes; it cannot be shown as text]"
        text = raw.decode("utf-8", errors="replace")
    if offset is None and limit is None and not numbered:
        if len(text) > max_chars:
            return (text[:max_chars] + f"\n… truncated ({len(text)} chars total); "
                    "call read_file again with offset and limit to see the rest" + _navigation_hint(suffix, len(text)))
        return text + (_navigation_hint(suffix, len(text)) if len(text) > BIG_FILE_CHARS else "")
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    start = max(1, int(offset or 1))
    count = max(1, min(int(limit or 2000), 5000))
    chunk = lines[start - 1:start - 1 + count]
    body = "\n".join(f"{start + i:>6}\t{line}" for i, line in enumerate(chunk)) if numbered or offset or limit \
        else "\n".join(chunk)
    left = len(lines) - (start - 1 + len(chunk))
    if left > 0:
        body += f"\n… {left} more lines; call again with offset={start + len(chunk)}"
    if not chunk:
        body = f"(no lines at offset {start}; the file has {len(lines)} lines)"
    return body


def check_overwrite(path: Path, rel: str) -> None:
    """write_file over an existing file follows the same read-first rule as edits."""
    if path.exists() and path.is_file():
        require_fresh(path, rel)


# ---- the agent's own todo list --------------------------------------------------
TODO_STATUSES = ("pending", "in_progress", "completed")
_MARK = {"pending": "[ ]", "in_progress": "[~]", "completed": "[x]"}


def _todo_file() -> Path:
    return state_dir("todos") / f"{safe_name(toolspec.current_session())}.json"


def _todo_load() -> list[dict]:
    try:
        return json.loads(_todo_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []


def _todo_render(items: list[dict]) -> str:
    if not items:
        return "The todo list is empty."
    done = sum(1 for t in items if t["status"] == "completed")
    body = "\n".join(f"{_MARK[t['status']]} {t['content']}" for t in items)
    return f"Todo list ({done}/{len(items)} done):\n{body}"


async def _todo_write(inp: dict, *, workspace=None, instance_id=None, device_tier=None) -> str:
    todos = inp.get("todos")
    if not isinstance(todos, list) or len(todos) > 50:
        raise ToolError("todos must be a list of at most 50 items")
    clean = []
    for i, t in enumerate(todos, 1):
        if not isinstance(t, dict) or not str(t.get("content", "")).strip():
            raise ToolError(f"todo {i}: needs non-empty content")
        status = t.get("status", "pending")
        if status not in TODO_STATUSES:
            raise ToolError(f"todo {i}: status must be one of {', '.join(TODO_STATUSES)}")
        clean.append({"content": str(t["content"]).strip()[:200], "status": status})
    _todo_file().write_text(json.dumps(clean), encoding="utf-8")
    text = _todo_render(clean)
    if sum(1 for t in clean if t["status"] == "in_progress") > 1:
        text += "\n(note: more than one item is in progress; keep to one at a time)"
    return text


async def _todo_read(inp: dict, *, workspace=None, instance_id=None, device_tier=None) -> str:
    items = _todo_load()
    return _todo_render(items) if items else "No todo list yet."


# ---- registration ---------------------------------------------------------------
def _schema(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"name": name, "description": description,
            "input_schema": {"type": "object", "properties": properties, "required": required}}


def register_all() -> None:
    from bot.agent_runtime import code_intel

    S = {"type": "string"}
    toolspec.register(_schema(
        "edit_file",
        "Replace text in an existing file. Give old_string exactly as it appears (with enough surrounding lines to "
        "be unique) and new_string. You must have read the file with read_file first. To create a new file pass an "
        "empty old_string, or use write_file. Set replace_all to change every occurrence. Prefer this to write_file "
        "for changes to existing files.",
        {"path": S, "old_string": S, "new_string": S, "replace_all": {"type": "boolean"}},
        ["path", "old_string", "new_string"]), toolspec.ToolSpec("edit_file", "write", origin="registered"), code_intel.followup(_edit_file))
    toolspec.register(_schema(
        "multi_edit",
        "Make several edits to one file in one call, applied in order; if any edit fails nothing is changed. "
        "Read the file first.",
        {"path": S, "edits": {"type": "array", "items": {"type": "object", "properties": {
            "old_string": S, "new_string": S, "replace_all": {"type": "boolean"}}, "required": ["old_string", "new_string"]}}},
        ["path", "edits"]), toolspec.ToolSpec("multi_edit", "write", origin="registered"), code_intel.followup(_multi_edit))
    toolspec.register(_schema(
        "notebook_edit",
        "Change one cell of a Jupyter notebook (.ipynb). cell is the number read_file shows, from 0. mode: replace (default) "
        "gives the cell a new source, insert puts a new cell before that number (leave cell out to add it at the end; a "
        "missing notebook is created), delete removes the cell. A changed code cell loses its old output. Read the notebook "
        "first. Use this instead of edit_file, which sees the raw JSON.",
        {"path": S, "cell": {"type": "integer"}, "source": S, "mode": {"type": "string", "enum": ["replace", "insert", "delete"]},
         "cell_type": {"type": "string", "enum": ["code", "markdown", "raw"]}},
        ["path"]), toolspec.ToolSpec("notebook_edit", "write", origin="registered"), code_intel.followup(_notebook_edit))
    toolspec.register(_schema(
        "apply_patch",
        "Apply a unified diff ('--- a/file', '+++ b/file', '@@ -l,c +l,c @@' hunks) to one or more files, "
        "including creating (--- /dev/null) and deleting (+++ /dev/null) files. All or nothing.",
        {"patch": S}, ["patch"]), toolspec.ToolSpec("apply_patch", "write", origin="registered"), code_intel.followup(_apply_patch))
    toolspec.register(_schema(
        "trash_list",
        "List the files this workspace removed (apply_patch deletes and renames) that are still in the trash, newest "
        "first, with the days left before the owner can purge them.",
        {}, []),
        toolspec.ToolSpec("trash_list", "read", read_only=True, concurrency_safe=True, origin="registered"), _trash_list)
    toolspec.register(_schema(
        "trash_restore",
        "Move a trashed file back to the path it was removed from. Refuses if that path exists again.",
        {"id": S}, ["id"]),
        toolspec.ToolSpec("trash_restore", "write", origin="registered"), _trash_restore)
    toolspec.register(_schema(
        "grep",
        "Search file contents with a regular expression. output_mode: content (matching lines with line numbers, "
        "default), files (just paths) or count. Narrow with path and glob (e.g. '*.py'). context adds lines "
        "around each match. In a git checkout whole folders named in .gitignore are left out unless path points at one.",
        {"pattern": S, "path": S, "glob": S, "ignore_case": {"type": "boolean"}, "fixed_strings": {"type": "boolean"},
         "context": {"type": "integer"}, "output_mode": {"type": "string", "enum": ["content", "files", "count"]},
         "max_results": {"type": "integer"}}, ["pattern"]),
        toolspec.ToolSpec("grep", "read", read_only=True, concurrency_safe=True, origin="registered"), _grep)
    toolspec.register(_schema(
        "glob",
        "Find files by pattern, e.g. '**/*.py' or 'src/**/test_*.py'. Newest first. Skips .git, node_modules and "
        "similar folders, and folders named in .gitignore unless path or the pattern names one.",
        {"pattern": S, "path": S}, ["pattern"]),
        toolspec.ToolSpec("glob", "read", read_only=True, concurrency_safe=True, origin="registered"), _glob)
    toolspec.register(_schema(
        "todo_write",
        "Keep a task list for a multi-step job: replace the whole list. Each item has content and a status "
        "(pending, in_progress, completed). Use it for work with three or more steps; keep one item in progress; "
        "mark items completed as you finish them.",
        {"todos": {"type": "array", "items": {"type": "object", "properties": {
            "content": S, "status": {"type": "string", "enum": list(TODO_STATUSES)}}, "required": ["content"]}}},
        ["todos"]), toolspec.ToolSpec("todo_write", "agent", needs_approval=False, origin="registered"), _todo_write)
    toolspec.register(_schema("todo_read", "Show your current task list.", {}, []),
                      toolspec.ToolSpec("todo_read", "read", read_only=True, concurrency_safe=True, origin="registered"),
                      _todo_read)


register_all()
