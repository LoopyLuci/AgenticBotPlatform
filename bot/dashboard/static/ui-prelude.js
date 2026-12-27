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
  document.documentElement.classList.add('paged');       // one page at a time (ui-shell.js), set here so the others never flash by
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

// Loading a panel when its section comes on screen, however the person got there: a sidebar link, a direct link, a
// jump from Settings, or Back. (Panels used to wait for the address to change, which a sidebar click does not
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
    function tick() { if (!document.hidden && !typed && !(ABP.menuOpen && ABP.menuOpen()) && !sec.querySelector(':focus-visible')) run(); }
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
