"""Theme Studio (theme-studio.js): whatever colours a person picks, every text on the page can be read, by the same rule the
built-in themes are held to (test_ui_theme_contrast.py)."""
from __future__ import annotations

import json
import random
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.test_ui_theme_contrast import BACKS, _ratio

ROOT = Path(__file__).resolve().parent.parent
STUDIO = ROOT / "bot" / "dashboard" / "static" / "theme-studio.js"

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")


def _node(code: str, data=None):
    out = subprocess.run(["node", "-e", f"const T = require({json.dumps(str(STUDIO))}); const D = JSON.parse(require('fs').readFileSync(0,'utf8'));"
                          f"process.stdout.write(JSON.stringify({code}))"], input=json.dumps(data), capture_output=True, text=True,
                         timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _unreadable(t: dict) -> list[str]:
    pairs = [(ink, back) for ink in ("ink", "ink-soft", "muted", "accent-text", "good-ink", "critical-ink", "serious-ink", "warning-ink")
             for back in (*BACKS, "surface-3")]
    pairs += [(f"{n}-ink", f"{n}-soft") for n in ("good", "critical", "serious", "warning")]
    pairs += [("accent-text", "accent-soft"), ("accent-ink", "accent-soft"), ("bubble-out-ink", "bubble-out"), ("ink", "bubble-in")]
    low = [f"--{a} {t[a]} on --{b} {t[b]}: {_ratio(t[a], t[b]):.2f}" for a, b in pairs if _ratio(t[a], t[b]) < 4.5]
    return low + [f"white on --{f} {t[f]}" for f in ("accent-fill", "accent-fill-2") if _ratio("#ffffff", t[f]) < 4.5]


def test_every_ready_made_theme_can_be_read_on_both_sides():
    themes = _node("T.PRESETS.map(p => [p.name, T.build(p)])")
    assert len(themes) >= 5
    low = [f"{name} {side}: {x}" for name, sides in themes for side in ("light", "dark") for x in _unreadable(sides[side])]
    assert not low, "\n".join(low)


def test_any_colours_a_person_picks_can_be_read():
    rnd = random.Random(7)
    seeds = [{k: f"#{rnd.randrange(1 << 24):06x}" for k in ("bg", "surface", "ink", "accent")} for _ in range(300)]
    seeds += [dict.fromkeys(("bg", "surface", "ink", "accent"), c) for c in ("#000000", "#ffffff", "#808080", "#ffff00", "#0000ff")]
    made = _node("D.map(s => [T.derive(s, false), T.derive(s, true)])", seeds)
    low = [f"{seed} {x}" for seed, sides in zip(seeds, made) for side in sides for x in _unreadable(side)]
    assert not low, "\n".join(low[:20])


def test_a_theme_sets_every_colour_the_page_has_in_a_mode():
    from tests.test_ui_theme_contrast import PAGES, _themes
    made = _node("T.build(T.PRESETS[0]).dark")
    for page in PAGES.values():
        own = {k for k in _themes(page)["dark"]} - {"good", "warning", "serious", "critical", "s2", "s3"}     # the same in every theme
        assert own <= set(made), sorted(own - set(made))


def test_a_pasted_theme_is_only_taken_when_it_is_one():
    ok = {"bg": "#111111", "surface": "#222222", "ink": "#eeeeee", "accent": "#3366ff"}
    bad = {**ok, "bg": "red;} body{display:none"}
    out = _node("D.map(t => T.clean(t))", [
        {"name": "Mine", "light": ok, "dark": ok, "extra": 1}, {"light": ok}, {"light": ok, "dark": bad}, None, "x", {"name": "", "light": ok, "dark": ok}])
    assert out == [{"name": "Mine", "light": ok, "dark": ok}, None, None, None, None, {"name": "My theme", "light": ok, "dark": ok}]
