// The web dashboard as an installed app, and signing in on a device that is not the ABP computer. Web only: the desktop app
// is already an app.
//
// - Installing: the browser offers it on https addresses and on this computer itself. Settings > Appearance > Install shows
//   the button, or says what is missing.
// - Signing in: the ABP computer's own page gets its token from the server. Any other device uses a pairing code from the
//   Mobile page, the same revocable key the Android app uses. It is kept in this browser (localStorage) until Sign out, or
//   until the key is revoked on the Mobile page.
(function () {
  'use strict';
  const KEY = 'abp-device-key';
  const LOCAL = ['localhost', '127.0.0.1', '[::1]'].includes(location.hostname);
  const standalone = () => matchMedia('(display-mode: standalone)').matches || navigator.standalone === true;
  const ios = /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  const E = (s) => esc(s);
  let offer = null;         // the browser's own install question, kept until the button is pressed
  let installed = false;
  let address = '';         // this computer's https address, when it has one

  const stored = () => { try { return localStorage.getItem(KEY) || ''; } catch (_) { return ''; } };

  if (window.isSecureContext && 'serviceWorker' in navigator && window.top === window) {
    navigator.serviceWorker.register('/sw.js').catch((e) => console.warn('The offline page is not available:', e.message));
  }

  // ---- installing ------------------------------------------------------------------------------------------------------
  addEventListener('beforeinstallprompt', (ev) => { ev.preventDefault(); offer = ev; draw(); });
  addEventListener('appinstalled', () => { offer = null; installed = true; draw(); });

  function state() {
    if (standalone()) return ['Installed', 'You are using the installed app.', ''];
    if (installed) return ['Installed', 'Open it from this device\'s apps.', ''];
    if (offer) return ['Install ABP on this device', 'It gets its own window and icon, without the browser around it.', '<button class="btn primary" data-pwa="install">Install</button>'];
    if (!window.isSecureContext) return ['Not possible at this address', 'Browsers install only from a secure (https) address. Tailscale can give this computer one: Serve for your own devices, Funnel for anywhere.', '<button class="btn" data-pwa="tailscale">Open Tailscale</button>'];
    if (ios) return ['Install ABP on this device', 'In Safari, press Share, then Add to Home Screen.', ''];
    return ['Install ABP on this device', 'Open the browser\'s menu and choose Install, or Add to Home screen. If it is not there, ABP is already installed or this browser cannot install apps.', ''];
  }

  function draw() {
    const el = document.getElementById('pwa-body');
    if (!el) return;
    const [title, text, button] = state();
    const other = address
      ? `Open <b>${E(address)}</b> on it, sign in with a pairing code, then install it there.`
      : 'It needs a secure (https) address for this computer, which Tailscale can give it. Then open that address on the device and sign in with a pairing code.';
    window.ABP.paint(el, `<div class="settingrow"><div><div class="st">${title}</div><div class="sd">${text}</div></div>${button}</div>
      <div class="settingrow"><div><div class="st">Another phone, tablet or computer</div><div class="sd">${other}</div></div><button class="btn" data-pwa="mobile">Get a pairing code</button></div>
      ${stored() && !window.__ABP_TOKEN__ ? '<div class="settingrow"><div><div class="st">Signed in with a pairing code</div><div class="sd">Some settings can be changed only on the ABP computer itself.</div></div><button class="btn" data-pwa="signout">Sign out</button></div>' : ''}`);
  }

  async function findAddress() {
    if (location.protocol === 'https:') address = location.origin;
    else {
      try {
        const info = await api('/api/network-info');
        if (/^https:/.test(info.funnel || '')) address = info.funnel;
      } catch (_) { /* the card explains how to get one */ }
    }
    draw();
  }

  document.addEventListener('click', async (ev) => {
    const b = ev.target.closest('[data-pwa]');
    if (!b) return;
    const what = b.dataset.pwa;
    if (what === 'tailscale') window.ABP.showPage('tailscale');
    if (what === 'mobile') window.ABP.showPage('mobile');
    if (what === 'signout') { localStorage.removeItem(KEY); location.reload(); }
    if (what === 'install' && offer) {
      const ask = offer;
      offer = null;                       // a question can be shown once
      ask.prompt();
      const answer = await ask.userChoice;
      if (answer.outcome === 'accepted') installed = true;
      draw();
    }
  });

  // ---- signing in on another device ------------------------------------------------------------------------------------
  // "agenticbotplatform://pair?host=…&key=…", or only the key
  function keyOf(text) {
    const t = String(text).trim();
    const at = t.indexOf('?');
    return at < 0 ? t : new URLSearchParams(t.slice(at + 1)).get('key') || '';
  }

  // After a refused request. A refusal alone does not say that the code is bad: some settings answer only the ABP computer
  // itself, whatever code is sent. So the code is tried on something every paired device may read, once a minute at most.
  // False on the ABP computer itself, where there is nothing to type.
  let tried = 0;
  function signIn(path) {
    if (LOCAL) return false;
    if (!stored()) { ask(''); return true; }
    explain(path || '');
    if (Date.now() - tried < 60000) return true;
    tried = Date.now();
    fetch('/api/overview', { headers: { 'X-Dashboard-Token': stored() } })
      .then((r) => { if (r.status === 401) ask('ABP no longer accepts the code saved here. Enter a new one.'); })
      .catch(() => { tried = 0; });
    return true;
  }

  // One line on the open page, so that an empty list is not taken for "there are none". Not for what every page asks for
  // in the background.
  function explain(path) {
    const page = document.querySelector('main > section.page-on');
    if (!path || /^\/api\/(peers|setup|activity|infra\/hosts)\b/.test(path) || !page || page.querySelector('.pwa-only-there')) return;
    const p = document.createElement('p');
    p.className = 'cardnote pwa-only-there';
    p.style.cssText = 'font-weight:400;color:var(--muted)';
    p.textContent = 'You are signed in with a pairing code. Some things on this page are shown only on the ABP computer itself.';
    const head = page.querySelector('.sec-head');
    if (head) head.after(p); else page.prepend(p);
  }

  // Shown instead of the "could not sign in" notice.
  function ask(why) {
    if (document.getElementById('pwa-signin')) return;
    const d = document.createElement('dialog');
    d.id = 'pwa-signin';
    d.className = 'signin';
    d.setAttribute('aria-labelledby', 'pwa-signin-title');
    d.innerHTML = `<form method="dialog"><img src="/static/icons/app-192.png" alt=""><h2 id="pwa-signin-title">Sign in to ABP</h2>
      <p>On the ABP computer, open <b>Mobile</b>, press <b>Generate key</b> and copy the pairing code.</p>
      <label class="fld">Pairing code<input id="pwa-code" type="password" autocomplete="off" autocapitalize="off" spellcheck="false" required></label>
      <p class="signin-err" role="alert">${E(why || '')}</p><button class="btn primary" type="submit">Sign in</button></form>`;
    document.body.appendChild(d);
    d.addEventListener('cancel', (ev) => ev.preventDefault());
    d.querySelector('form').addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const err = d.querySelector('.signin-err'), button = d.querySelector('button'), key = keyOf(d.querySelector('input').value);
      if (!key) { err.textContent = 'That is not a pairing code.'; return; }
      button.disabled = true;
      err.textContent = '';
      try {
        const r = await fetch('/api/overview', { headers: { 'X-Dashboard-Token': key } });
        if (r.ok) { localStorage.setItem(KEY, key); location.reload(); return; }
        err.textContent = r.status === 401 ? 'ABP does not know this code. It may have been revoked.' : 'ABP answered with an error (' + r.status + ').';
      } catch (_) {
        err.textContent = 'ABP did not answer. Check the connection and try again.';
      }
      button.disabled = false;
    });
    d.showModal();
  }

  window.ABP.signIn = signIn;
  window.ABP.pairingKey = keyOf;
  const notice = document.getElementById('authNotice');        // the page asked the server before this file was loaded
  if (notice && !LOCAL) notice.remove();
  if (!getToken() || (notice && !LOCAL)) signIn('');
  draw();
  if (getToken()) findAddress();
})();
