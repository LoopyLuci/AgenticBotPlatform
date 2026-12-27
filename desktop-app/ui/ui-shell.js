// The frame around every page: which page is on screen, the sidebar's areas, the breadcrumb, and menus that stay open.
// ABP shows one page at a time (each <section> of <main> is a page); the sidebar groups the pages into a few areas and opens
// the one being read. The markup of the areas is in each app's own page; a page a module or an extension adds at runtime joins
// the "Add-ons" area. Identical in the dashboard (bot/dashboard/static/) and the desktop app (desktop-app/ui/).
//   ABP.showPage(id)   put a page on screen (and in the address bar, so Back works)
//   ABP.goTo(element)  put the element's page on screen, and the element in view
//   ABP.page()         the id of the page on screen
//   ABP.subPage[id], ABP.reveal[id]   a page with parts of its own: open a part, or the part that holds an element
//   ABP.menuOpen()     a drop-down list is open: nothing may redraw it now
(function () {
  'use strict';
  var ABP = window.ABP = window.ABP || {};
  var ALIAS = { 'support-bot': 'support', support: 'support-bot' };      // the same page has another id in the other app
  var HOME = 'local-chat';
  var current = '';
  var places = {};                                                      // page -> where it was scrolled to
  var holding = null;

  function pageOf(id) {
    var el = id && document.getElementById(id);
    if (!el && ALIAS[id]) el = document.getElementById(ALIAS[id]);
    return el && el.tagName === 'SECTION' && el.parentNode && el.parentNode.tagName === 'MAIN' ? el : null;
  }
  ABP.page = function () { return current; };

  // ---- one page at a time --------------------------------------------------------------------------------------------
  ABP.showPage = function (id, opts) {
    opts = opts || {};
    var asked = id;
    if (ABP.pageRedirect) id = ABP.pageRedirect(id) || id;
    var page = pageOf(id.split('/')[0]);
    if (!page) return false;
    var main = document.querySelector('main');
    if (page.id !== current) {
      if (current && main) places[current] = main.scrollTop;
      if (holding) holding();
      document.querySelectorAll('main > section.page-on').forEach(function (s) { s.classList.remove('page-on'); });
      page.classList.add('page-on');
      current = page.id;
      if (main) main.scrollTo({ top: opts.keepPlace ? places[current] || 0 : 0, behavior: 'instant' });
      mark();
      window.dispatchEvent(new CustomEvent('abp:page', { detail: current }));
    }
    var sub = id.indexOf('/') > 0 ? id.slice(id.indexOf('/') + 1) : '';
    if (ABP.subPage && ABP.subPage[page.id]) ABP.subPage[page.id](sub);
    var hash = '#' + page.id + (sub ? '/' + sub : '');
    if (location.hash !== hash) {
      if (!opts.fromAddress) history.pushState(null, '', hash);
      else if (asked !== id) history.replaceState(null, '', hash);          // an old link: show where it leads now
    }
    return true;
  };

  ABP.goTo = function (target, holdMs) {
    if (!target) return;
    var page = target.closest && target.closest('main > section');
    if (!page) { target.scrollIntoView({ block: 'nearest' }); return; }
    if (ABP.reveal && ABP.reveal[page.id]) ABP.reveal[page.id](target);  // the page's own tabs or categories
    ABP.showPage(page.id);
    if (target === page) return;
    for (var d = target.parentElement; d && d !== page; d = d.parentElement) if (d.tagName === 'DETAILS') d.open = true;
    if (holding) holding();
    // The page's panels fill in after it opens: keep the target in place until they are done or the person scrolls.
    var main = document.querySelector('main');
    function align() {
      if (!target.getClientRects().length) return;
      var bar = main.querySelector('.topbar');
      var off = target.getBoundingClientRect().top - main.getBoundingClientRect().top - (bar ? bar.offsetHeight : 0) - 14;
      if (Math.abs(off) > 1) main.scrollTo({ top: main.scrollTop + off, behavior: 'instant' });
    }
    align();
    var watch = 'ResizeObserver' in window ? new ResizeObserver(align) : null;
    if (watch) watch.observe(page);
    var touched = ['wheel', 'touchstart', 'pointerdown', 'keydown'];
    var timer = setTimeout(end, holdMs || 6000);
    function end() {
      clearTimeout(timer);
      if (watch) watch.disconnect();
      touched.forEach(function (e) { removeEventListener(e, end, true); });
      if (holding === end) holding = null;
    }
    holding = end;
    setTimeout(function () { if (holding === end) touched.forEach(function (e) { addEventListener(e, end, { capture: true, passive: true }); }); }, 0);
  };

  function fromAddress(keepPlace) {
    var h = decodeURIComponent((location.hash || '').slice(1));
    if (!h) { ABP.showPage(HOME, { fromAddress: true }); return; }
    if (ABP.showPage(h, { fromAddress: true, keepPlace: keepPlace })) return;
    var el = document.getElementById(h);                                 // a link to something inside a page
    if (el && el.closest('main > section')) ABP.goTo(el);
    else if (!current) ABP.showPage(HOME, { fromAddress: true });
  }

  // ---- the sidebar ---------------------------------------------------------------------------------------------------
  function links() { return Array.prototype.slice.call(document.querySelectorAll('#sidenav a[href^="#"]')); }
  function label(a) {
    var t = a.querySelector('.nav-txt b') || a.querySelector('.nav-txt');
    return (t ? t.textContent : a.textContent).trim();
  }
  function openArea(area) {
    document.querySelectorAll('#sidenav .nav-area').forEach(function (x) {
      var on = x === area;
      x.classList.toggle('open', on);
      x.querySelector('.nav-area-btn').setAttribute('aria-expanded', String(on));
    });
  }
  function mark() {
    var link = null;
    links().forEach(function (a) {
      var on = a.getAttribute('href') === '#' + current;
      a.classList.toggle('active', on);
      if (on) { a.setAttribute('aria-current', 'page'); link = a; } else a.removeAttribute('aria-current');
    });
    var area = link && link.closest('.nav-area');
    document.querySelectorAll('#sidenav .nav-area').forEach(function (x) { x.classList.toggle('here', x === area); });
    if (link) openArea(area);
    if (area && link.scrollIntoView) link.scrollIntoView({ block: 'nearest' });
    crumb(link, area);
  }
  function crumb(link, area) {
    var title = document.querySelector('.topbar .title');
    var page = pageOf(current);
    if (!title || !page) return;
    var h = page.querySelector('h2');
    var name = link ? label(link) : h ? h.textContent.trim() : '';
    title.textContent = '';
    if (area) {
      var a = document.createElement('span');
      a.className = 'crumb-area';
      a.textContent = area.querySelector('.nav-area-name').textContent;
      title.appendChild(a);
    }
    var b = document.createElement('span');
    b.className = 'crumb-page';
    b.textContent = name;
    title.appendChild(b);
    document.title = name ? name + ' · ABP' : 'ABP';
  }
  function addOns() {
    var nav = document.getElementById('sidenav');
    var area = nav.querySelector('[data-area="add-ons"]');
    if (area) return area;
    area = document.createElement('div');
    area.className = 'nav-area';
    area.dataset.area = 'add-ons';
    area.innerHTML = '<button type="button" class="nav-area-btn" aria-expanded="false" title="Add-ons"><svg class="ico" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 4a2 2 0 0 1 4 0v2h4a1 1 0 0 1 1 1v4h1a2 2 0 0 1 0 4h-1v4a1 1 0 0 1-1 1h-4v-1a2 2 0 0 0-4 0v1H6a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h3z"/></svg><span class="nav-area-name">Add-ons</span><svg class="nav-chev" viewBox="0 0 24 24" aria-hidden="true"><path d="M9 6l6 6-6 6"/></svg></button><div class="nav-pages"></div>';
    nav.insertBefore(area, nav.querySelector('a.nav-settings'));
    return area;
  }
  // An area whose every page belongs to an unloaded module has nothing to open.
  function tidyAreas() {
    document.querySelectorAll('#sidenav .nav-area').forEach(function (x) {
      var any = Array.prototype.some.call(x.querySelectorAll('a'), function (a) { return !a.hidden && !a.hasAttribute('data-unit-hidden'); });
      x.classList.toggle('empty', !any);
    });
  }

  // ---- a long page's own tabs --------------------------------------------------------------------------------------------
  // <section data-tabs="First|Second"> with data-page-tab="First" on its blocks: one tab's blocks show at a time. A block without
  // data-page-tab shows on every tab. #page/second opens one directly.
  var slug = function (t) { return t.toLowerCase().replace(/[^a-z0-9]+/g, '-'); };
  function tabs(sec) {
    var names = sec.dataset.tabs.split('|');
    var bar = document.createElement('div');
    bar.className = 'page-tabs';
    bar.setAttribute('role', 'tablist');
    bar.setAttribute('aria-label', 'Parts of this page');
    names.forEach(function (n) {
      var b = document.createElement('button');
      b.type = 'button';
      b.setAttribute('role', 'tab');
      b.dataset.go = slug(n);
      b.textContent = n;
      bar.appendChild(b);
    });
    var headEl = sec.querySelector('.sec-head');
    if (headEl) headEl.after(bar); else sec.prepend(bar);
    function show(id) {
      if (!names.some(function (n) { return slug(n) === id; })) return;
      sec.dataset.tabOn = id;
      Array.prototype.forEach.call(bar.children, function (b) {
        var on = b.dataset.go === id;
        b.setAttribute('aria-selected', String(on));
        b.tabIndex = on ? 0 : -1;
      });
      sec.querySelectorAll('[data-page-tab]').forEach(function (x) { x.classList.toggle('tab-off', slug(x.dataset.pageTab) !== id); });
    }
    bar.addEventListener('click', function (ev) { var b = ev.target.closest('button'); if (b) ABP.showPage(sec.id + '/' + b.dataset.go); });
    bar.addEventListener('keydown', function (ev) {
      var step = ev.key === 'ArrowRight' ? 1 : ev.key === 'ArrowLeft' ? -1 : 0;
      if (!step) return;
      var all = Array.prototype.slice.call(bar.children), at = all.indexOf(document.activeElement);
      var to = all[(at + step + all.length) % all.length];
      to.focus(); to.click();
    });
    ABP.subPage = ABP.subPage || {};
    ABP.reveal = ABP.reveal || {};
    ABP.subPage[sec.id] = function (sub) { show(sub || sec.dataset.tabOn || slug(names[0])); };
    ABP.reveal[sec.id] = function (el) { var x = el.closest('[data-page-tab]'); if (x) show(slug(x.dataset.pageTab)); };
    show(slug(names[0]));
  }

  function start() {
    var nav = document.getElementById('sidenav');
    var main = document.querySelector('main');
    if (!nav || !main) return;
    nav.addEventListener('click', function (ev) {
      var btn = ev.target.closest('.nav-area-btn');
      if (!btn) return;
      var area = btn.parentNode;
      if (document.documentElement.classList.contains('bs-sidebar-collapsed') && !document.querySelector('.side.mobile-open')) {
        // only the icons are showing: the icon opens the area's page used last, or its first
        var to = area.querySelector('a.active') || area.querySelector('a:not([hidden]):not([data-unit-hidden])');
        if (to) to.click();
        return;
      }
      openArea(area.classList.contains('open') ? null : area);
    });
    new MutationObserver(function () {
      Array.prototype.slice.call(nav.children).forEach(function (a) {
        if (a.tagName === 'A' && a.hasAttribute('data-ext-panel')) addOns().querySelector('.nav-pages').appendChild(a);
      });
      tidyAreas();
      if (current && !nav.querySelector('a.active')) mark();
    }).observe(nav, { childList: true, subtree: true, attributes: true, attributeFilter: ['data-unit-hidden', 'hidden'] });
    new MutationObserver(function () {                                   // the page on screen was removed (its extension went)
      if (current && !document.getElementById(current)) { current = ''; ABP.showPage(HOME); }
      else if (location.hash.slice(1) !== current && !location.hash.startsWith('#' + current + '/')) fromAddress();
    }).observe(main, { childList: true });
    window.addEventListener('popstate', function () { fromAddress(true); });
    window.addEventListener('hashchange', function () { fromAddress(); });
    document.querySelectorAll('main > section[data-tabs]').forEach(tabs);
    tidyAreas();
    fromAddress();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();

  // ---- an open drop-down list ----------------------------------------------------------------------------------------
  // The browser closes a list the moment its <select> is redrawn, and pages redraw themselves every few seconds. Whatever
  // refreshes a page asks menuOpen() first and leaves it alone until the person has chosen, moved on or pressed Escape.
  var open = null, openAt = 0;
  function close() { open = null; }
  document.addEventListener('pointerdown', function (ev) {
    var s = ev.target.closest && ev.target.closest('select');
    if (s && s !== open && !s.multiple && !(s.size > 1)) { open = s; openAt = Date.now(); } else close();
  }, true);
  document.addEventListener('keydown', function (ev) {
    var s = ev.target;
    if (s && s.tagName === 'SELECT' && (ev.key === ' ' || ev.key === 'F4' || (ev.altKey && ev.key === 'ArrowDown'))) { open = s; openAt = Date.now(); }
    else if (ev.key === 'Escape' || ev.key === 'Enter' || ev.key === 'Tab') close();
  }, true);
  document.addEventListener('change', close, true);
  document.addEventListener('focusout', function (ev) { if (ev.target === open) close(); }, true);
  ABP.menuOpen = function () {
    if (open && (!open.isConnected || Date.now() - openAt > 120000)) open = null;
    return !!open || !!document.querySelector('[data-popover-open]');
  };

  // ---- drawing without tearing down ----------------------------------------------------------------------------------
  // ABP.paint(el, html): like el.innerHTML = html, but only what differs is touched. An open menu, the text being typed,
  // the scroll position and a folded-out part stay as they are, so a panel can refresh while somebody uses it. For panels
  // whose events are delegated (data-… attributes): handlers bound to an element that is kept are kept too.
  function sameNode(a, b) {
    if (a.nodeType !== b.nodeType || a.nodeName !== b.nodeName) return false;
    if (a.nodeType !== 1) return true;
    return (a.id || '') === (b.id || '') && (a.getAttribute('data-key') || '') === (b.getAttribute('data-key') || '') &&
      (a.nodeName !== 'INPUT' || a.type === b.type);
  }
  function syncNode(a, b) {
    if (a.nodeType !== 1) { if (a.nodeValue !== b.nodeValue) a.nodeValue = b.nodeValue; return; }
    var name = a.nodeName, busy = a === document.activeElement;
    if (name === 'SELECT' && a === open) return;
    var changed = {};
    Array.prototype.slice.call(a.attributes).forEach(function (x) {
      if (!b.hasAttribute(x.name) && !(name === 'DETAILS' && x.name === 'open')) { changed[x.name] = 1; a.removeAttribute(x.name); }
    });
    Array.prototype.slice.call(b.attributes).forEach(function (x) {
      if (a.getAttribute(x.name) !== x.value && !(name === 'DETAILS' && x.name === 'open')) { changed[x.name] = 1; a.setAttribute(x.name, x.value); }
    });
    if (name === 'INPUT') {
      if (a.type === 'checkbox' || a.type === 'radio') a.checked = b.hasAttribute('checked');
      else if (changed.value && !busy) a.value = b.getAttribute('value') || '';
    }
    if (name === 'TEXTAREA') { if (!busy && a.defaultValue !== b.defaultValue) { a.defaultValue = b.defaultValue; a.value = b.defaultValue; } return; }
    syncKids(a, b);
    if (name === 'SELECT' && a.value !== b.value) a.value = b.value;
  }
  function syncKids(a, b) {
    var want = Array.prototype.slice.call(b.childNodes);
    want.forEach(function (n, i) {
      var have = a.childNodes[i];
      if (!have) { a.appendChild(n); return; }
      if (!sameNode(have, n)) {
        // the wanted one may only have moved down (a row was added above it): bring it up instead of rebuilding
        var later = null;
        if (n.nodeType === 1 && (n.id || n.hasAttribute('data-key'))) {
          for (var k = have.nextSibling; k; k = k.nextSibling) if (sameNode(k, n)) { later = k; break; }
        }
        if (!later) { a.insertBefore(n, have); if (!(have.nodeType === 1 && (have.id || have.hasAttribute('data-key')))) have.remove(); return; }
        a.insertBefore(later, have);
        have = later;
      }
      syncNode(have, n);
    });
    while (a.childNodes.length > want.length) a.lastChild.remove();
  }
  ABP.paint = function (el, html) {
    if (!el) return;
    var t = document.createElement(el.nodeName);
    t.innerHTML = html;
    syncKids(el, t);
  };
})();
