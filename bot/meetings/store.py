"""What ABP keeps of a meeting: one JSON file each (data/agent/meetings/<id>.json, in the state backup) and, while the owner
wants it, the recording next to it (audio/<id><suffix>, not in the backup)."""
from __future__ import annotations

import json
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Optional

from bot import fsutil

_lock = threading.RLock()
_ID = re.compile(r"[0-9a-f]{12}")
DEFAULTS: dict[str, Any] = {"model": "", "keep_audio": True, "agents_may_read": False}
MAX_TITLE = 200
AUDIO = frozenset({".ogg", ".oga", ".opus", ".mp3", ".m4a", ".wav", ".webm", ".aac", ".flac", ".amr", ".wma", ".mp4", ".mkv", ".mov", ".m4v"})
TEXT = frozenset({".txt", ".md", ".vtt", ".srt"})


def root() -> Path:
    from bot.agent_runtime.state import state_dir

    return state_dir("meetings")


def audio_dir() -> Path:
    from bot.agent_runtime.state import state_dir

    return state_dir("meetings", "audio")


def _write(path: Path, data: Any) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    fsutil.replace(tmp, path)


def settings() -> dict:
    with _lock:
        try:
            saved = json.loads((root() / "settings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            saved = {}
    return {k: saved.get(k, v) if isinstance(saved, dict) else v for k, v in DEFAULTS.items()}


def set_settings(changes: dict) -> dict:
    for k, v in changes.items():
        if k not in DEFAULTS:
            raise ValueError(f"there is no setting {k!r}")
        if type(v) is not type(DEFAULTS[k]):
            raise ValueError(f"{k} must be {'on or off' if isinstance(DEFAULTS[k], bool) else 'text'}")
    if changes.get("model"):
        changes = {**changes, "model": changes["model"].strip()}
        if changes["model"] and "/" not in changes["model"]:
            raise ValueError("write the model as provider/model, or leave it blank for the best local one")
    with _lock:
        new = {**settings(), **changes}
        _write(root() / "settings.json", new)
    return new


def _file(mid: str) -> Path:
    if not _ID.fullmatch(str(mid)):
        raise KeyError(mid)
    return root() / f"{mid}.json"


def create(title: str, *, source: str, filename: str = "", segments: Optional[list] = None) -> dict:
    m = {"id": uuid.uuid4().hex[:12], "title": (title or Path(filename).stem or "Meeting").strip()[:MAX_TITLE], "created": time.time(),
         "source": source, "filename": filename[:MAX_TITLE], "status": "queued", "progress": "", "error": "", "parts_done": 0, "heard": False,
         "segments": segments or [], "notes": None, "model": "", "audio": "", "audio_bytes": 0}
    with _lock:
        _write(_file(m["id"]), m)
    return m


def get(mid: str) -> dict:
    """The meeting, or KeyError."""
    with _lock:
        try:
            return json.loads(_file(mid).read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise KeyError(mid) from exc


def update(mid: str, **fields: Any) -> dict:
    with _lock:
        m = {**get(mid), **fields}
        _write(_file(mid), m)
        return m


def rename(mid: str, title: str) -> dict:
    if not isinstance(title, str) or not title.strip():
        raise ValueError("a meeting needs a title")
    return update(mid, title=title.strip()[:MAX_TITLE])


def listing() -> list[dict]:
    """Newest first, without the transcript and the notes' lists."""
    out = []
    with _lock:
        for f in root().glob("*.json"):
            if not _ID.fullmatch(f.stem):
                continue
            try:
                m = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            notes = m.pop("notes") or {}
            m["length_s"] = max((s.get("end") or s.get("start") or 0 for s in m.pop("segments")), default=0)
            out.append({**m, "summary": str(notes.get("summary") or "")[:300], "actions": len(notes.get("actions") or [])})
    return sorted(out, key=lambda m: -m["created"])


def drop_audio(mid: str) -> dict:
    m = get(mid)
    if m["audio"]:
        (audio_dir() / m["audio"]).unlink(missing_ok=True)
    return update(mid, audio="", audio_bytes=0)


def sweep() -> None:
    """Remove what a crash left: cut-up parts, and uploads that never finished. Called while no other meeting is being listened to."""
    for p in audio_dir().iterdir():
        if p.is_dir() and p.name.startswith("split-"):
            shutil.rmtree(p, ignore_errors=True)
        elif p.suffix == ".part" and time.time() - p.stat().st_mtime > 86_400:
            p.unlink(missing_ok=True)


def delete(mid: str) -> None:
    drop_audio(mid)
    with _lock:
        _file(mid).unlink(missing_ok=True)


# ---- transcripts --------------------------------------------------------------------------------------------------------------
_CUE = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})\s*-->\s*(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})")
_VOICE = re.compile(r"<v(?:\.[^ >]*)?\s+([^>]+)>")
_TAG = re.compile(r"</?[a-zA-Z0-9.:]+[^>]*>|<\d[^>]*>")


def _seconds(h, m, s, ms) -> float:
    return int(h or 0) * 3600 + int(m) * 60 + int(s) + int(ms.ljust(3, "0")) / 1000


def parse_transcript(text: str, suffix: str = ".txt") -> list[dict]:
    """[{text, start?, end?}] from plain text, WebVTT or SubRip. A speaker named in a cue goes in front of what they said."""
    text = text.replace("\r\n", "\n").replace("\r", "\n").lstrip("\ufeff").strip()
    if suffix not in (".vtt", ".srt") and not text.startswith("WEBVTT"):
        return [{"text": p.strip()} for p in re.split(r"\n\s*\n", text) if p.strip()]
    out: list[dict] = []
    for block in re.split(r"\n\s*\n", text):
        lines = block.split("\n")
        at = next((i for i, line in enumerate(lines) if _CUE.search(line)), None)
        if at is None:
            continue
        g = _CUE.search(lines[at]).groups()
        said = " ".join(_TAG.sub("", _VOICE.sub(r"\1: ", line)).strip() for line in lines[at + 1:]).strip()
        if said:
            out.append({"start": _seconds(*g[:4]), "end": _seconds(*g[4:]), "text": said})
    return out


def clock(seconds: Optional[float]) -> str:
    s = int(seconds or 0)
    return f"{s // 3600}:{s // 60 % 60:02d}:{s % 60:02d}" if s >= 3600 else f"{s // 60}:{s % 60:02d}"


def transcript(m: dict) -> str:
    return "\n".join((f"[{clock(s['start'])}] " if s.get("start") is not None else "") + s["text"] for s in m["segments"])


def markdown(m: dict) -> str:
    """The notes and the transcript as one document."""
    n = m["notes"] or {}
    out = [f"# {m['title']}", "", time.strftime("%Y-%m-%d %H:%M", time.localtime(m["created"])), ""]
    if n.get("summary"):
        out += ["## Summary", "", n["summary"], ""]
    if n.get("decisions"):
        out += ["## Decisions", "", *(f"- {d['text']}" for d in n["decisions"]), ""]
    if n.get("actions"):
        out += ["## Action items", ""]
        for a in n["actions"]:
            who = ", ".join(x for x in (a.get("owner"), f"due {a['due']}" if a.get("due") else "") if x)
            out.append(f"- [ ] {a['text']}" + (f" ({who})" if who else ""))
        out.append("")
    if n.get("questions"):
        out += ["## Open questions", "", *(f"- {q}" for q in n["questions"]), ""]
    if m["segments"]:
        out += ["## Transcript", "", transcript(m).replace("\n", "\n\n"), ""]
    return "\n".join(out)
