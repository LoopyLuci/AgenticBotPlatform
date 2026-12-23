"""Text in both UIs can be read in both themes: every text colour reaches 4.5:1 (WCAG AA) on the backgrounds it sits on.
Greys at 2.8:1, green chips at 3:1 and white on pale blue buttons had crept in one panel at a time."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
STATIC, DESKTOP = ROOT / "bot" / "dashboard" / "static", ROOT / "desktop-app" / "ui"
PAGES = {"dashboard": STATIC / "dashboard.html", "desktop": DESKTOP / "index.html"}
BACKS = ("bg", "surface", "surface-2")


def _lum(colour: str) -> float:
    parts = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (v / 12.92 if v <= 0.03928 else ((v + 0.055) / 1.055) ** 2.4 for v in parts)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def _ratio(a: str, b: str) -> float:
    hi, lo = sorted((_lum(a), _lum(b)), reverse=True)
    return (hi + 0.05) / (lo + 0.05)


def _themes(page: Path) -> dict:
    """{name: tokens} for light, dark, the system's dark, and each accent on top of them."""
    text = page.read_text(encoding="utf-8")
    out: dict = {}
    accents = []
    for selector, body in re.findall(r"(:root[^{},]*) \{([^{}]*)\}", text):
        tokens = dict(re.findall(r"--([a-z0-9-]+):\s*(#[0-9a-fA-F]{6})", body))
        name = "system dark" if "not(" in selector else "dark" if '"dark"' in selector else "light"
        accent = re.search(r'data-accent="(\w+)"', selector)
        if accent:
            accents.append((name, accent.group(1), tokens))
        else:
            out.setdefault(name, {}).update(tokens)
    for name in ("dark", "system dark"):
        out[name] = {**out["light"], **out[name]}
    for name, accent, tokens in accents:
        out[f"{name} {accent}"] = {**out[name], **tokens}
    return out


@pytest.mark.parametrize("which", list(PAGES))
def test_text_colours_reach_aa_in_every_theme(which):
    themes = _themes(PAGES[which])
    assert {"light", "dark", "system dark"} <= set(themes)
    low = []
    for name, t in themes.items():
        pairs = [(ink, back) for ink in ("ink", "ink-soft", "muted", "accent-text", "good-ink", "critical-ink", "serious-ink",
                                         "warning-ink") for back in BACKS]
        pairs += [(f"{n}-ink", f"{n}-soft") for n in ("good", "critical", "serious", "warning")] + [("accent-text", "accent-soft")]
        for ink, back in pairs:
            if _ratio(t[ink], t[back]) < 4.5:
                low.append(f"{name}: --{ink} on --{back} {_ratio(t[ink], t[back]):.2f}")
        for fill in ("accent-fill", "accent-fill-2"):
            if _ratio("#ffffff", t[fill]) < 4.5:
                low.append(f"{name}: white on --{fill} {_ratio('#ffffff', t[fill]):.2f}")
    assert not low, "\n".join(low)


def test_no_panel_writes_text_in_a_background_colour():
    """--good, --critical, --serious, --warning and --accent are for dots, bars and borders. Text uses the *-ink ones and
    --accent-text; white text sits on --accent-fill."""
    bad = []
    for folder in (STATIC, DESKTOP):
        for path in [*folder.glob("*.js"), *folder.glob("*.css"), *folder.glob("*.html")]:
            for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                if re.search(r"(?<![a-z-])color:\s*var\(--(good|critical|serious|accent)[,)]", line):
                    bad.append(f"{path.name}:{n}")
                if re.search(r"(?<![a-z-])color:\s*var\(--warning[,)]", line) and ".term " not in line:
                    bad.append(f"{path.name}:{n}")
                for rule in re.findall(r"\{[^{}]*\}", line):
                    if re.search(r"(?<![a-z-])color:\s*#fff\b", rule) and re.search(r"background:var\(--accent[,)]", rule.replace(" ", "")):
                        bad.append(f"{path.name}:{n} white on --accent")
    assert not bad, bad


def test_every_theme_colour_a_panel_names_exists():
    """A misspelt or invented name (--danger, --border, --panel) silently falls back to a fixed colour, which is right in one
    theme at most."""
    optional = {"--bubble-out", "--bubble-out-ink"}        # the desktop app's own; the web page falls back to the accent
    missing = []
    for folder in (STATIC, DESKTOP):
        texts = {p.name: p.read_text(encoding="utf-8") for ext in ("js", "css", "html") for p in folder.glob(f"*.{ext}")}
        known = set(re.findall(r"""(--[a-z0-9-]+)(?:\s*:|['"],)""", "".join(texts.values()))) | optional
        for name, text in texts.items():
            missing += [f"{folder.name}/{name} {v}" for v in re.findall(r"var\((--[a-z0-9-]+)", text) if v not in known]
    assert not missing, sorted(set(missing))
