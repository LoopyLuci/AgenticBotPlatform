"""Every screen must fill in however the person reaches it.

Found by clicking through the sidebar: thirteen screens stayed on "Connecting to the ABP server..." because they waited
for the address to change, which a sidebar click does not do, and Model Router showed the Routines table because both
panels drew into one element.
"""
import re
import shutil
import subprocess
from collections import Counter
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "bot/dashboard/static"
DESK = ROOT / "desktop-app/ui"
PAGES = [WEB / "dashboard.html", DESK / "index.html"]
# These two scripts own the page rather than one screen of it.
NOT_PANELS = {"ui-prelude.js", "shortcuts.js", "module-host.js", "settings-hub.js", "dashboard.js", "main.js"}


def _panels(folder):
    return [p for p in sorted(folder.glob("*.js")) if p.name not in NOT_PANELS]


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.name)
def test_no_two_elements_share_an_id(page):
    ids = Counter(re.findall(r'\bid="([^"]+)"', page.read_text(encoding="utf-8")))
    assert [i for i, n in ids.items() if n > 1] == []


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.name)
def test_no_attribute_is_cut_short_by_a_backslash_quote(page):
    """HTML has no backslash escape: placeholder="e.g. \\"My Phone\\"" shows as "e.g. \\"."""
    assert re.findall(r'="[^"\n]*\\"', page.read_text(encoding="utf-8")) == []


@pytest.mark.parametrize("folder", [WEB, DESK], ids=["web", "desktop"])
def test_no_two_panels_share_a_stylesheet_id(folder):
    """The second panel's styles would never be added."""
    ids = Counter(i for p in _panels(folder) for i in set(re.findall(r"\bs\.id = '([^']+)'", p.read_text(encoding="utf-8"))))
    assert [i for i, n in ids.items() if n > 1] == []


@pytest.mark.parametrize("folder", [WEB, DESK], ids=["web", "desktop"])
def test_a_panel_never_waits_for_the_address_to_change(folder):
    waiting = []
    for p in _panels(folder):
        if p.name == "ui-shell.js":
            continue                                             # it is what turns an address into a page
        text = p.read_text(encoding="utf-8")
        if "'hashchange'" in text and "IntersectionObserver" not in text and "ABP.whenShown(" not in text:
            waiting.append(p.name)
    assert waiting == [], "load with ABP.whenShown(section, load) so a sidebar click or a scroll fills the screen"


@pytest.mark.parametrize("folder", [WEB, DESK], ids=["web", "desktop"])
def test_every_section_a_panel_waits_for_is_on_the_page(folder):
    page = (folder / ("dashboard.html" if folder == WEB else "index.html")).read_text(encoding="utf-8")
    sections = set(re.findall(r'<section[^>]*\bid="([^"]+)"', page))
    named = {i for p in _panels(folder) for i in re.findall(r"ABP\.(?:whenShown|isShown)\('([^']+)'", p.read_text(encoding="utf-8"))}
    assert len(named) >= 14 and named <= sections


HARNESS = r"""
const assert = require('assert');
const fs = require('fs');
let now = 1000, timers = [], observers = [];
const later = (fn, ms, every) => { const t = { fn, at: now + ms, every, dead: false }; timers.push(t); return t; };
const pass = (ms) => { const end = now + ms; for (;;) { const t = timers.filter((x) => !x.dead && x.at <= end).sort((a, b) => a.at - b.at)[0]; if (!t) break; now = t.at; if (t.every) t.at += t.every; else t.dead = true; t.fn(); } now = end; };
const heard = {};
const section = { gone: false, hasAttribute: (a) => a === 'data-unit-hidden' && section.gone, addEventListener: (e, f) => { heard[e] = f; }, querySelector: () => section.focused || null };
const w = { addEventListener() {}, IntersectionObserver: 1 };
const doc = { hidden: false, documentElement: { style: {}, setAttribute() {}, classList: { add() {} } }, addEventListener() {}, querySelector: () => null, getElementById: (id) => (id === 'storage' ? section : null) };
class IO { constructor(cb) { this.cb = cb; observers.push(this); } observe(el) { this.el = el; } }
new Function('window', 'document', 'localStorage', 'IntersectionObserver', 'setTimeout', 'clearTimeout', 'setInterval', 'clearInterval', 'Date', 'addEventListener', 'removeEventListener', 'location',
  fs.readFileSync(process.argv[2], 'utf8'))(w, doc, { getItem: () => null }, IO, (f, ms) => later(f, ms || 0), (t) => { if (t) t.dead = true; }, (f, ms) => later(f, ms, ms), (t) => { if (t) t.dead = true; }, { now: () => now }, () => {}, () => {}, { hash: '' });
let loads = 0, stops = 0;
w.ABP.whenShown('missing', () => assert.fail('no such section'));
w.ABP.whenShown('storage', () => { loads++; }, { every: 5000 });
const see = (on) => observers[0].cb([{ isIntersecting: on }]);
assert.equal(loads, 0, 'nothing loads before it is on screen');
see(true); pass(50); see(false); pass(500);
assert.equal(loads, 0, 'a section that flies past is not loaded');
see(true); pass(200);
assert.equal(loads, 1); assert.ok(w.ABP.isShown('storage'));
pass(5000); assert.equal(loads, 2, 'it refreshes while on screen');
doc.hidden = true; pass(20000); assert.equal(loads, 2, 'not while the window is hidden'); doc.hidden = false;
heard.input(); pass(20000); assert.equal(loads, 2, 'never over something half typed');
see(false); assert.ok(!w.ABP.isShown('storage')); pass(60000); assert.equal(loads, 2, 'not while off screen');
see(true); pass(200); assert.equal(loads, 2, 'still half typed when the person comes back');
heard.click({ target: { closest: () => true } }); pass(5000); assert.equal(loads, 3, 'refreshing again once it is sent');
see(false); see(true); pass(200); assert.equal(loads, 3, 'coming straight back keeps what is there');
see(false); pass(31000); see(true); pass(200); assert.equal(loads, 4, 'coming back later loads it again');
section.gone = true; see(false); section.gone = false; see(true); pass(200); assert.equal(loads, 5, 'a module that was unloaded loads afresh when it is back');
w.ABP.whenShown('storage', () => { loads = 100; }, { stop: () => { stops++; } });
const see2 = (on) => observers[1].cb([{ isIntersecting: on }]);
see2(true); pass(200); assert.equal(loads, 100); see2(false); assert.equal(stops, 1);
loads = 0; see2(true); pass(200); assert.equal(loads, 100, 'a panel whose own timers were stopped starts them again');
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
def test_when_shown_loads_refreshes_and_stops(tmp_path):
    script = tmp_path / "when_shown.js"
    script.write_text(HARNESS, encoding="utf-8")
    run = subprocess.run([shutil.which("node"), str(script), str(WEB / "ui-prelude.js")], capture_output=True, text=True, timeout=60)
    assert run.returncode == 0, run.stderr[-1500:]
