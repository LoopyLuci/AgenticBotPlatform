"""The page frame both apps share (ui-shell.js, ui-shell.css) and the one helper/sandbox form (agent-access.js): identical in
both apps, every page has a place in the sidebar, long pages have tabs that hold everything on them, and no menu is named after
a single agent."""
from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WEB, DESK = ROOT / "bot/dashboard/static", ROOT / "desktop-app/ui"
PAGES = {"bot/dashboard/static/dashboard.html": "/static/", "desktop-app/ui/index.html": ""}


def _html(page: str) -> str:
    return (ROOT / page).read_text(encoding="utf-8")


def _nav(html: str) -> str:
    start = html.index('<nav class="sidenav"')
    return html[start:html.index("</nav>", start)]


@pytest.mark.parametrize("name", ["ui-shell.js", "ui-shell.css", "agent-access.js"])
def test_the_shared_files_are_identical_in_both_apps(name):
    a, b = (WEB / name).read_bytes(), (DESK / name).read_bytes()
    assert a == b and len(a) > 2000


@pytest.mark.parametrize("page,prefix", PAGES.items())
def test_both_pages_load_the_frame(page, prefix):
    html = _html(page)
    assert f'<script src="{prefix}ui-shell.js"></script>' in html and f'<script src="{prefix}agent-access.js"></script>' in html
    assert html.index(f"{prefix}ui-prelude.js") < html.index(f"{prefix}ui-shell.js")
    assert html.index("</style>") < html.index(f"{prefix}ui-shell.css")          # after the page's own styles, so it wins


@pytest.mark.parametrize("page", list(PAGES))
def test_every_page_has_one_place_in_the_sidebar(page):
    html = _html(page)
    links = re.findall(r'<a href="#([\w-]+)"', _nav(html))
    assert len(links) == len(set(links))
    assert set(re.findall(r'<section id="([\w-]+)"', html)) == set(links)
    assert len(re.findall(r'class="nav-area-btn"', _nav(html))) <= 12


@pytest.mark.parametrize("page", list(PAGES))
def test_a_page_with_tabs_hides_nothing_for_good(page):
    html = _html(page)
    found = re.findall(r'<section id="([\w-]+)" data-tabs="([^"]+)"', html)
    assert {"bots", "training", "swarms", "ssh-toolkit", "diagnostics"} <= {f[0] for f in found}
    for sec, names in found:
        start = html.index(f'<section id="{sec}"')
        used = set(re.findall(r'data-page-tab="([^"]+)"', html[start:html.index("</section>", start)]))
        assert used == set(names.split("|")), sec                                # no empty tab, no block without a tab button


def test_every_control_center_card_has_a_settings_category():
    ids = set(re.findall(r"\{ id: '([\w-]+)', title: '", (DESK / "settings-hub.js").read_text(encoding="utf-8")))
    for page in PAGES:
        used = set(re.findall(r'data-set="([\w-]+)"', _html(page)))
        assert used and used <= ids, (page, used - ids)


def test_no_menu_is_named_after_one_agent():
    for name in ("local-chat.js", "agent-access.js", "settings-hub.js"):
        js = (DESK / name).read_text(encoding="utf-8")
        for label in ("Grok box", "Grok internet", "Grok mode", "Grok VM"):
            assert label not in js, (name, label)


def test_a_refresh_leaves_an_open_menu_alone():
    shell = (DESK / "ui-shell.js").read_text(encoding="utf-8")
    assert "ABP.menuOpen = " in shell and "ABP.paint = " in shell and "if (name === 'SELECT' && a === open) return;" in shell
    assert "ABP.menuOpen" in (DESK / "ui-prelude.js").read_text(encoding="utf-8")
    assert "innerHTML = " not in re.sub(r"//.*", "", (DESK / "local-chat.js").read_text(encoding="utf-8")).split("function openPop")[1].split("function closePop")[0]
