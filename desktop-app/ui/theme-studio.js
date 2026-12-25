// Theme Studio: ready-made colour themes, and your own from four colours for light and four for dark. Every other shade is
// worked out here, and any text colour that could not be read on its background is moved until it can (WCAG AA, 4.5:1), so
// no choice of colours makes a page unreadable. Saved on this device only, like the rest of Appearance.
// Identical in the dashboard and the desktop app. ui-prelude.js puts the chosen theme on the page before the first paint.
(function () {
  const WHITE = '#ffffff', BLACK = '#000000', HEX = /^#[0-9a-f]{6}$/;
  const SEEDS = [['bg', 'Background'], ['surface', 'Panels'], ['ink', 'Text'], ['accent', 'Accent']];

  const parts = (c) => [1, 3, 5].map((i) => parseInt(c.slice(i, i + 2), 16));
  const mix = (a, b, t) => { const q = parts(b); return '#' + parts(a).map((v, i) => Math.round(v + (q[i] - v) * t).toString(16).padStart(2, '0')).join(''); };
  function lum(c) {
    const [r, g, b] = parts(c).map((v) => { v /= 255; return v <= 0.03928 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4; });
    return 0.2126 * r + 0.7152 * g + 0.0722 * b;
  }
  function ratio(a, b) { const x = lum(a), y = lum(b); return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05); }
  // `colour`, moved towards `to` only as far as it takes to reach `min` on every one of `backs`.
  function readable(colour, backs, min, to) {
    for (let t = 0; t < 1; t += 0.02) {
      const c = mix(colour, to, t);
      if (backs.every((b) => ratio(c, b) >= min)) return c;
    }
    return to;
  }

  // Every colour of the page for one mode, from its four.
  function derive(seed, dark) {
    const text = dark ? WHITE : BLACK, paper = dark ? BLACK : WHITE;
    // A light theme has light backgrounds and a dark one dark ones, whatever was picked: the text must have somewhere to go.
    const bg = readable(seed.bg, [text], 11, paper), surface = readable(seed.surface, [text], 11, paper);
    const ink0 = readable(seed.ink, [bg, surface], 7, text);
    const s2 = mix(surface, ink0, dark ? 0.05 : 0.04), s3 = mix(surface, ink0, dark ? 0.11 : 0.08);
    const backs = [bg, surface, s2, s3];
    const ink = readable(ink0, backs, 7, text), accent = seed.accent;
    const fill = readable(accent, [WHITE], 4.6, BLACK), accentSoft = mix(surface, accent, dark ? 0.2 : 0.13);
    const accentText = readable(accent, [...backs, accentSoft], 4.6, text), bubble = mix(surface, accent, dark ? 0.3 : 0.16);
    const v = {
      bg, surface, 'surface-2': s2, 'surface-3': s3, ink,
      'ink-soft': readable(mix(ink, surface, 0.36), backs, 4.6, text), muted: readable(mix(ink, surface, 0.42), backs, 4.6, text),
      line: mix(surface, ink, dark ? 0.13 : 0.14),
      accent, 'accent-2': mix(accent, BLACK, 0.16), 'accent-soft': accentSoft, 'accent-ink': readable(accentText, [accentSoft], 6, text),
      'accent-text': accentText, 'accent-fill': fill, 'accent-fill-2': mix(fill, BLACK, 0.1), s1: accent, 'chart-surface': surface,
      'bubble-in': dark ? s2 : surface, 'bubble-out': bubble, 'bubble-out-ink': readable(ink, [bubble], 6, text),
    };
    for (const [name, base] of [['good', '#0ca30c'], ['warning', '#fab219'], ['serious', '#ec835a'], ['critical', '#d8433b']]) {
      v[`${name}-soft`] = mix(surface, base, dark ? 0.17 : 0.13);
      v[`${name}-ink`] = readable(base, [...backs, v[`${name}-soft`]], 4.6, text);
    }
    return v;
  }

  const P = (id, name, light, dark) => {
    const seed = (s) => { const [bg, surface, ink, accent] = s.split(' '); return { bg, surface, ink, accent }; };
    return { id, name, light: seed(light), dark: seed(dark) };
  };
  const PRESETS = [
    P('forest', 'Forest', '#eef3ec #ffffff #1b261d #2f7d4f', '#0f1712 #17211b #e6eee8 #4fb57c'),
    P('paper', 'Warm paper', '#f4eee3 #fffbf3 #2b2318 #b0602a', '#1a1510 #241d16 #f1e8da #e09a5c'),
    P('dusk', 'Dusk', '#f1eef8 #ffffff #241d38 #7a4fe0', '#14111f #1d192c #ebe7f7 #a98bff'),
    P('ocean', 'Ocean', '#e8f2f5 #ffffff #11262e #0f7f96', '#09161b #102229 #e2f0f4 #3cc0d8'),
    P('rose', 'Rose', '#f9eff2 #ffffff #331a22 #c93a6d', '#1b1115 #271a1f #f6e8ed #ff86ae'),
    P('graphite', 'Graphite', '#eeeeee #ffffff #1c1c1c #55606e', '#101010 #1a1a1a #ededed #a7b3c2'),
    P('contrast', 'High contrast', '#ffffff #ffffff #000000 #0037b3', '#000000 #000000 #ffffff #ffd60a'),
  ];

  const seedOk = (s) => !!s && SEEDS.every(([k]) => HEX.test(s[k]));
  // A theme from outside (an import, or storage): only the known fields, only plain colours. Null when it is not one.
  function clean(t) {
    if (!t || typeof t !== 'object' || !seedOk(t.light) || !seedOk(t.dark)) return null;
    const pick = (s) => Object.fromEntries(SEEDS.map(([k]) => [k, s[k]]));
    return { name: String(t.name || 'My theme').trim().slice(0, 40) || 'My theme', light: pick(t.light), dark: pick(t.dark) };
  }
  const build = (t) => ({ light: derive(t.light, false), dark: derive(t.dark, true) });

  if (typeof module === 'object' && module.exports) { module.exports = { derive, build, clean, ratio, PRESETS }; return; }

  const root = document.getElementById('theme-studio');
  if (!root || !window.ABP || !window.ABP.applyColours) return;
  const ACTIVE = 'bs-ui-colours', MINE = 'bs-ui-my-themes';
  const load = (key, other) => { try { return JSON.parse(localStorage.getItem(key)) || other; } catch (_e) { return other; } };
  const store = (key, value) => {
    try { if (value === null) localStorage.removeItem(key); else localStorage.setItem(key, JSON.stringify(value)); return true; } catch (_e) { return false; }
  };
  const el = (tag, props, ...kids) => { const n = Object.assign(document.createElement(tag), props || {}); n.append(...kids); return n; };

  const mine = () => load(MINE, []).map((t) => { const c = clean(t); return c && { ...c, id: String(t.id || c.name) }; }).filter(Boolean);
  const active = () => load(ACTIVE, null);
  let draft = null, mode = 'light';

  function use(theme) {
    if (!theme) { store(ACTIVE, null); window.ABP.applyColours(null); } else {
      const vars = build(theme);
      store(ACTIVE, { id: theme.id, name: theme.name, vars });
      window.ABP.applyColours(vars);
    }
    draft = null;
    draw();
  }
  function say(text) { const s = root.querySelector('[role="status"]'); if (s) s.textContent = text; }

  function swatch(theme, current) {
    const showDark = getComputedStyle(document.documentElement).colorScheme === 'dark';
    const s = theme.light && derive(showDark ? theme.dark : theme.light, showDark);
    const dots = el('span', { className: 'ts-dots', ariaHidden: 'true' });
    if (s) {
      dots.style.background = s.bg;
      for (const k of ['surface', 'ink', 'accent']) { const d = el('i'); d.style.background = s[k]; dots.append(d); }
    } else dots.classList.add('ts-default');
    const b = el('button', { type: 'button', className: 'ts-theme' }, dots, el('span', { textContent: theme.name }));
    b.setAttribute('aria-pressed', String(current));
    b.onclick = () => use(theme.light ? theme : null);
    return b;
  }

  function draw() {
    const now = active(), own = mine(), all = [...PRESETS, ...own];
    const grid = el('div', { className: 'ts-grid' }, swatch({ name: 'Standard' }, !now), ...all.map((t) => swatch(t, !!now && now.id === t.id)));
    const kids = [
      el('div', { className: 'st', textContent: 'Colour theme' }),
      el('div', { className: 'sd', textContent: 'Each has a light and a dark side; the switch above picks which. Text always stays readable.'
        + (document.getElementById('appearance-accent-picker') ? ' The accent colour below is for Standard; every other theme has its own.' : '') }),
      grid,
    ];
    const selected = now && own.find((t) => t.id === now.id);
    const actions = el('div', { className: 'ts-row' });
    const button = (label, fn) => { const b = el('button', { type: 'button', className: 'btn small', textContent: label }); b.onclick = fn; actions.append(b); };
    if (!draft) {
      button('Make your own', () => edit(null));
      if (selected) {
        button(`Change "${selected.name}"`, () => edit(selected));
        button('Delete it', () => {
          if (!confirm(`Delete the theme "${selected.name}"?`)) return;
          store(MINE, own.filter((t) => t.id !== selected.id));
          use(null);
        });
      }
      const shown = now && all.find((t) => t.id === now.id);
      if (shown) button('Copy as text', async () => {
        const text = JSON.stringify(clean(shown));
        try { await navigator.clipboard.writeText(text); say('Copied. Paste it under "Add from text" on another device.'); } catch (_e) { say(text); }
      });
      button('Add from text', paste);
    }
    const status = el('div', { className: 'sd ts-status' });
    status.setAttribute('role', 'status');
    root.replaceChildren(...kids, ...(draft ? [editor()] : []), actions, status);
  }

  function edit(theme) {
    const from = theme || [...PRESETS, ...mine()].find((t) => (active() || {}).id === t.id) || PRESETS[3];
    draft = { id: theme ? theme.id : `my-${Date.now().toString(36)}`, name: theme ? theme.name : 'My theme', light: { ...from.light }, dark: { ...from.dark } };
    mode = getComputedStyle(document.documentElement).colorScheme === 'dark' ? 'dark' : 'light';
    preview();
    draw();
    root.querySelector('.ts-name').focus();
  }
  // While editing, the page shows the side being edited, whatever the light/dark switch says.
  function preview() {
    const v = build(draft)[mode];
    window.ABP.applyColours({ [mode]: v }, mode);
    const moved = ['bg', 'surface', 'ink'].filter((k) => v[k] !== draft[mode][k]).map((k) => SEEDS.find(([key]) => key === k)[1].toLowerCase());
    return moved.length ? `Made ${mode === 'dark' && !moved.includes('text') ? 'darker' : mode === 'light' && !moved.includes('text') ? 'lighter' : 'easier to read'} than you picked, so that text can be read: ${moved.join(', ')}.` : '';
  }
  function stop() { draft = null; const a = active(); window.ABP.applyColours(a && a.vars); draw(); }

  function editor() {
    const name = el('input', { type: 'text', className: 'ts-name', value: draft.name, maxLength: 40 });
    name.setAttribute('aria-label', 'Theme name');
    name.oninput = () => { draft.name = name.value; };
    const sides = el('div', { className: 'segmented' });
    for (const m of ['light', 'dark']) {
      const b = el('button', { type: 'button', className: m === mode ? 'active' : '', textContent: m === 'light' ? 'Light side' : 'Dark side' });
      b.onclick = () => { mode = m; const note = preview(); draw(); say(note); };
      sides.append(b);
    }
    const colours = el('div', { className: 'ts-row' });
    for (const [key, label] of SEEDS) {
      const pick = el('input', { type: 'color', value: draft[mode][key] });
      pick.oninput = () => { draft[mode][key] = pick.value.toLowerCase(); say(preview()); };
      colours.append(el('label', { className: 'ts-colour' }, pick, label));
    }
    const save = el('button', { type: 'button', className: 'btn small primary', textContent: 'Save and use' });
    save.onclick = () => {
      const theme = { ...clean(draft), id: draft.id };
      if (!store(MINE, [...mine().filter((t) => t.id !== theme.id), theme])) { say('This browser does not let the page save anything.'); return; }
      use(theme);
    };
    const cancel = el('button', { type: 'button', className: 'btn small', textContent: 'Cancel' });
    cancel.onclick = stop;
    return el('div', { className: 'ts-editor' }, el('div', { className: 'ts-row' }, name, sides), colours, el('div', { className: 'ts-row' }, save, cancel));
  }

  function paste() {
    const box = el('textarea', { rows: 3, placeholder: 'Paste a theme copied from another device', spellcheck: false });
    box.setAttribute('aria-label', 'Theme as text');
    const add = el('button', { type: 'button', className: 'btn small primary', textContent: 'Add' });
    add.onclick = () => {
      let theme = null;
      try { theme = clean(JSON.parse(box.value)); } catch (_e) { /* not JSON: said below */ }
      if (!theme) { say('That is not a theme: copy one with "Copy as text" and paste all of it.'); return; }
      const added = { ...theme, id: `my-${Date.now().toString(36)}` };
      store(MINE, [...mine(), added]);
      use(added);
    };
    const cancel = el('button', { type: 'button', className: 'btn small', textContent: 'Cancel' });
    cancel.onclick = draw;
    root.querySelector('.ts-status').before(el('div', { className: 'ts-editor' }, box, el('div', { className: 'ts-row' }, add, cancel)));
    box.focus();
  }

  // Chosen in another window of this browser, or the light/dark switch moved: show it here too.
  addEventListener('storage', (e) => { if (e.key === ACTIVE || e.key === MINE) { if (!draft) stop(); } });
  new MutationObserver(() => { if (!draft) draw(); }).observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme'] });
  draw();
})();
