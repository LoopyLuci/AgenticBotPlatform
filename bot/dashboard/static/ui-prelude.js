// Theme/scale/accent/density bootstrap, loaded synchronously in <head> so a
// saved preference never flashes the wrong look for one frame on load.
// Per-browser (localStorage), not server-side — a viewer preference, not bot
// configuration. Identical in the dashboard (bot/dashboard/static/) and the
// desktop app (desktop-app/ui/); tests/test_csp.py fails if the two differ.
// It used to be an inline <script>; it is a file so each page's
// Content-Security-Policy can forbid inline script (see bot/dashboard/server.py).
// A colour theme (theme-studio.js): {light: {name: '#rrggbb'}, dark: {...}} on top of the page's own colours, or null for
// those alone. Anything that is not a plain colour is left out. `only` shows one side whatever the light/dark setting says.
(function () {
  var ABP = window.ABP = window.ABP || {};
  var sheet = null;
  function rule(selector, scheme, vars) {
    var out = 'color-scheme:' + scheme + ';';
    Object.keys(vars || {}).forEach(function (k) {
      if (/^[a-z0-9-]+$/.test(k) && /^#[0-9a-f]{6}$/.test(vars[k])) out += '--' + k + ':' + vars[k] + ';';
    });
    return selector + '{' + out + '}';
  }
  ABP.applyColours = function (theme, only) {
    if (!sheet) {
      if (!theme) return;
      sheet = new CSSStyleSheet();
      document.adoptedStyleSheets = document.adoptedStyleSheets.concat(sheet);
    }
    // :root three times outranks the page's own light, dark and accent rules
    var root = ':root:root:root';
    sheet.replaceSync(!theme ? '' : only ? rule(root + root, only, theme[only])
      : rule(root, 'light', theme.light) + rule(root + '[data-theme="dark"]', 'dark', theme.dark)
        + '@media (prefers-color-scheme:dark){' + rule(root + ':not([data-theme="light"])', 'dark', theme.dark) + '}');
  };
})();

(function () {
  try {
    var root = document.documentElement;
    var theme = localStorage.getItem('bs-ui-theme');
    if (theme === 'light' || theme === 'dark') root.setAttribute('data-theme', theme);
    var scale = localStorage.getItem('bs-ui-scale');
    if (scale) root.style.zoom = scale;
    var accent = localStorage.getItem('bs-ui-accent');
    if (accent && accent !== 'blue') root.setAttribute('data-accent', accent);
    var density = localStorage.getItem('bs-ui-density');
    if (density === 'compact') root.setAttribute('data-density', density);
    // Applied here too (not just after body loads) so a returning viewer's
    // collapsed sidebar never flashes wide for one frame.
    if (localStorage.getItem('bs-sidebar-collapsed') === '1') root.classList.add('bs-sidebar-collapsed');
    var colours = localStorage.getItem('bs-ui-colours');
    if (colours) window.ABP.applyColours(JSON.parse(colours).vars);
  } catch (_e) { /* localStorage unavailable (private mode, etc.) — fall back to defaults */ }
})();

// Shared by every module panel: true when an API error is the dispatcher's "this unit is not loaded" answer
// (404 {"error": {"code": "unit_unavailable"}}), so a panel can say "module not loaded" instead of raw JSON.
(function () {
  var ABP = window.ABP = window.ABP || {};
  ABP.unitUnavailable = function (e) {
    try {
      var m = e && e.message ? e.message : String(e);
      var d = JSON.parse(m);
      var err = d && (d.error || (d.detail && d.detail.error) || d.detail);
      return !!(err && (err.code === 'unit_unavailable' || d.code === 'unit_unavailable')) || d.code === 'unit_unavailable';
    } catch (_e) { return false; }
  };
})();

// Jumping to a section, for every link and button that does it. The page is one long scroller whose panels fill in when
// they come near the screen, so a position measured once is wrong a moment later: jump, then keep the target in place
// while the panels above it grow, until they are done or the person scrolls.
(function () {
  var ABP = window.ABP = window.ABP || {};
  var current = null;
  var TOUCHED = ['wheel', 'touchstart', 'pointerdown', 'keydown'];
  var HOLD_MS = 30000;
  ABP.goTo = function (target, holdMs) {
    if (!target) return;
    var scroller = document.querySelector('main');
    if (!scroller || !scroller.contains(target)) { target.scrollIntoView({ block: 'start' }); return; }
    if (current) current();
    var sections = document.querySelectorAll('section');
    // Off-screen sections have a placeholder height (content-visibility: auto) until they are laid out for real.
    sections.forEach(function (s) { s.style.contentVisibility = 'visible'; });
    void document.body.offsetHeight;
    var bar = scroller.querySelector('.topbar');      // two rows high on a phone
    function margin() { return Math.max(parseFloat(getComputedStyle(target).scrollMarginTop) || 70, bar ? bar.offsetHeight - 14 : 0); }
    function off() { return target.getBoundingClientRect().top - scroller.getBoundingClientRect().top - margin(); }
    // (a target whose module was just unloaded has no place to go to)
    function align() { if (target.getClientRects().length && Math.abs(off()) > 1) scroller.scrollTo({ top: scroller.scrollTop + off(), behavior: 'instant' }); }
    // Far jumps are instant: gliding past forty panels would load every one of them on the way.
    var near = Math.abs(off()) < scroller.clientHeight * 1.5 && !matchMedia('(prefers-reduced-motion: reduce)').matches;
    if (near) scroller.scrollTo({ top: scroller.scrollTop + off(), behavior: 'smooth' }); else align();
    var watch = 'ResizeObserver' in window ? new ResizeObserver(align) : null;
    var started = setTimeout(function () { align(); if (watch) sections.forEach(function (s) { watch.observe(s); }); }, near ? 600 : 0);
    // Then the off-screen sections go back to placeholders, but the place is still kept: on a busy machine the panels
    // above the target get their answers later than that, and would push it out of sight as they grow.
    var timer = setTimeout(function () { release(); timer = setTimeout(end, HOLD_MS); }, holdMs || 4000);
    function release() { sections.forEach(function (s) { s.style.contentVisibility = ''; }); }
    function end() {
      clearTimeout(started); clearTimeout(timer);
      if (watch) watch.disconnect();
      TOUCHED.forEach(function (e) { removeEventListener(e, end, true); });
      release();
      if (current === end) current = null;
    }
    current = end;
    setTimeout(function () { if (current === end) TOUCHED.forEach(function (e) { addEventListener(e, end, { capture: true, passive: true }); }); }, 0);
  };
  // A link straight to a section (a bookmark, a reload, the back button). #settings/... is the settings page's own.
  function fromHash(holdMs) {
    var id = decodeURIComponent((location.hash || '').slice(1));
    var el = id && document.getElementById(id);
    if (el && el.tagName === 'SECTION' && id !== 'local-chat') ABP.goTo(el, holdMs);
  }
  document.addEventListener('DOMContentLoaded', function () { fromHash(8000); });
  window.addEventListener('hashchange', function () { fromHash(); });
})();

// Loading a panel when its section comes on screen, however the person got there: a sidebar link, a direct link, a
// jump from Settings, or just scrolling. (Panels used to wait for the address to change, which a sidebar click does not
// do, so they stayed on "Connecting...".)
//   opts.every  run load() again this often while the section is on screen and the window is visible
//   opts.stop   run when the section leaves the screen, to end the panel's own timers
// Coming back soon keeps what is there, and nothing reloads over something half typed.
(function () {
  var ABP = window.ABP = window.ABP || {};
  var shown = {};
  var FRESH_MS = 30000;
  ABP.isShown = function (id) { return !!shown[id]; };
  ABP.whenShown = function (id, load, opts) {
    var sec = document.getElementById(id);
    if (!sec) return;
    opts = opts || {};
    var on = false, at = 0, typed = false, settle = null, timer = null;
    sec.addEventListener('input', function () { typed = true; });
    sec.addEventListener('click', function (ev) { if (ev.target.closest && ev.target.closest('button')) typed = false; });
    function run() { at = Date.now(); load(); }
    function tick() { if (!document.hidden && !typed && !sec.querySelector(':focus-visible')) run(); }
    function enter() {
      settle = null;
      shown[id] = on = true;
      if (!at || (!typed && (opts.stop || Date.now() - at > FRESH_MS))) run();
      if (opts.every && !timer) timer = setInterval(tick, opts.every);
    }
    function leave() {
      clearTimeout(settle); settle = null;
      if (!on) return;
      shown[id] = on = false;
      if (sec.hasAttribute('data-unit-hidden')) at = 0;      // its module was unloaded: load afresh when it is back
      clearInterval(timer); timer = null;
      if (opts.stop) opts.stop();
    }
    // Its module was unloaded and is back: load afresh. Not left to the observer below, which reports late and never
    // sees a module that was gone for less than a frame.
    sec.addEventListener('abp:unit-back', function () { at = 0; typed = false; if (on) run(); });
    if (!('IntersectionObserver' in window)) { enter(); return; }
    // A section that only flies past during a jump is not loaded.
    new IntersectionObserver(function (es) {
      if (!es[es.length - 1].isIntersecting) leave();
      else if (!settle && !on) settle = setTimeout(enter, 120);
    }).observe(sec);
  };
})();

// The top bar names the section being read (it said "Agentic Workspace" - before that "Overview" - whatever was on screen).
(function trackTitle() {
  let queued = false;
  function update() {
    queued = false;
    const scroller = document.querySelector('main');
    const title = document.querySelector('.topbar .title');
    if (!scroller || !title) return;
    const top = title.parentNode.getBoundingClientRect().bottom + 32;      // the bar is two rows high on a phone
    let current = null;
    document.querySelectorAll('main > section[id]').forEach((s) => {
      if (s.offsetParent !== null && s.getBoundingClientRect().top <= top) current = s;
    });
    if (!current) current = document.querySelector('main > section[id]');
    if (!current) return;
    const link = document.querySelector(`nav.sidenav a[href="#${current.id}"]`);
    // the desktop app's links also hold a one-line description, the web page's only the name
    const label = link && (link.querySelector('.nav-txt b') || link.querySelector('.nav-txt'));
    const h = current.querySelector('h2');
    // The first screen's heading already says what it is; the bar repeats nothing there.
    const name = current.id === 'local-chat' ? '' : (label && label.textContent || h && h.textContent || '').trim();
    if (title.textContent !== name) title.textContent = name;
  }
  function onScroll() { if (!queued) { queued = true; requestAnimationFrame(update); } }
  function start() {
    const scroller = document.querySelector('main');
    if (!scroller) return;
    scroller.addEventListener('scroll', onScroll, { passive: true });
    // sections hold placeholder heights (content-visibility) until shown, so positions settle only after a jump ends
    scroller.addEventListener('scrollend', onScroll);
    const settle = () => { onScroll(); setTimeout(onScroll, 700); setTimeout(onScroll, 4300); };
    window.addEventListener('hashchange', settle);
    window.addEventListener('resize', onScroll);
    document.addEventListener('click', (e) => { if (e.target.closest && e.target.closest('nav.sidenav a')) settle(); });
    settle();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
})();
