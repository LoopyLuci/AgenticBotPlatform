// Workflows screen (bot/workflows): draw steps on a canvas, say what each does and what it comes after, run it, and watch or answer it.
// This file is identical in the dashboard (bot/dashboard/static/) and the desktop app (desktop-app/ui/);
// tests/test_workflows.py fails if the two differ. It uses the page's own api() and esc(), and draws into #wf-root.
(function (api) {
  'use strict';
  if (typeof api !== 'function') return;
  const $ = (id) => document.getElementById(id);
  const E = (s) => (typeof esc === 'function' ? esc(s) : String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])));
  const errText = (e) => { if (window.ABP && ABP.unitUnavailable && ABP.unitUnavailable(e)) return 'This module is not loaded.'; let m = e && e.message ? e.message : String(e); try { m = JSON.parse(m).detail || m; } catch (_) { /* plain */ } return String(m); };
  const send = (path, method, body) => api(path, { method, ...(body ? { body: JSON.stringify(body) } : {}) });
  // kind: [name, icon, what it does]
  const KINDS = {
    ask: ['Ask a bot', '🤖', 'A bot does this in a conversation of its own. Its answer is the result.'],
    check: ['Check', '❓', 'Looks at a text and goes on along “yes” or “no”.'],
    approve: ['Ask me first', '✋', 'Waits until you answer yes or no.'],
    wait: ['Wait', '⏳', 'Waits, then goes on. A restart of ABP does not lose the time.'],
    send: ['Send a message', '✉', 'A bot sends this text to a chat.'],
  };
  const OPS = { contains: 'contains', not_contains: 'does not contain', is: 'is exactly', empty: 'is empty', more: 'is a number more than', less: 'is a number less than' };
  const STATUS = { running: 'Running', waiting: 'Waiting', done: 'Done', failed: 'Failed', stopped: 'Stopped' };
  const STEP = { pending: 'Not started', running: 'At work', waiting: 'Waiting', done: 'Done', failed: 'Failed', skipped: 'Skipped' };
  const UNITS = [[1440, 'days'], [60, 'hours'], [1, 'minutes']];
  const W = 176, H = 58, MAX = 5000;
  const branching = (s) => s.kind === 'check' || s.kind === 'approve';

  let flows = null;         // the list
  let bots = [];
  let draft = null;         // the workflow being drawn: {id, name, every_minutes, every_input, spec, next_at}
  let saved = '';           // what it looked like when it was last saved
  let runs = [];            // its runs
  let run = null;           // the run being looked at
  let sel = '';             // the chosen step
  let used = 0;             // highest step number handed out, so an id is never used twice
  let input = '';           // what the next run is started with
  let msg = '';
  let err = '';
  let timer = 0;
  let turn = 0;
  let letGo = 0;           // when a drag ended: the click that follows it is not one on the empty canvas

  function css() {
    if ($('wf-css')) return;
    const s = document.createElement('style');
    s.id = 'wf-css';
    s.textContent = `.wf-bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:8px 0 12px}
.wf-note{color:var(--muted);font-size:12px}
.wf-list{list-style:none;margin:0;padding:0}
.wf-item{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:center;padding:10px 0;border-bottom:1px solid var(--line)}
.wf-main{flex:1 1 240px;min-width:0;overflow-wrap:anywhere}
.wf-open{background:none;border:0;padding:0;font:inherit;font-weight:700;color:var(--ink);cursor:pointer;text-align:left;text-decoration:underline;text-underline-offset:3px}
.wf-chip{display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:700;background:var(--surface-2);color:var(--ink-soft)}
.wf-chip[hidden]{display:none}
.wf-chip.waiting,.wf-chip.stopped{background:var(--warning-soft);color:var(--warning-ink)}
.wf-chip.failed{background:var(--critical-soft);color:var(--critical-ink)}
.wf-chip.done{background:var(--good-soft);color:var(--good-ink)}
.wf-alert{background:var(--critical-soft);color:var(--critical-ink);border-radius:8px;padding:8px 12px;overflow-wrap:anywhere}
.wf-alert[hidden]{display:none}
.wf-cols{display:grid;grid-template-columns:minmax(0,1fr) minmax(270px,340px);gap:14px;align-items:start}
@media (max-width:980px){.wf-cols{grid-template-columns:minmax(0,1fr)}}
.wf-canvas{position:relative;overflow:auto;height:min(62vh,560px);border:1px solid var(--line);border-radius:10px;background:var(--surface-2) radial-gradient(var(--line) 1px,transparent 1px) 0 0/20px 20px local}
.wf-space{position:relative}
.wf-space svg{position:absolute;inset:0;pointer-events:none}
.wf-space path{fill:none;stroke:var(--muted);stroke-width:1.8}
.wf-space path.aim{stroke:var(--accent);stroke-dasharray:5 4}
.wf-space marker path{fill:var(--muted);stroke:none}
.wf-space text{fill:var(--ink-soft);font-size:11px;font-weight:700;paint-order:stroke;stroke:var(--surface-2);stroke-width:4px}
.wf-node{position:absolute;width:${W}px;height:${H}px;box-sizing:border-box;padding:8px 14px 8px 10px;border:1px solid var(--line);border-radius:10px;background:var(--surface);color:var(--ink);user-select:none;cursor:pointer}
.wf-edit .wf-node{cursor:grab;touch-action:none}
.wf-node.sel{border-color:var(--accent);box-shadow:0 0 0 2px var(--accent)}
.wf-node.aim{border-color:var(--accent);border-style:dashed}
.wf-node b,.wf-node small{display:block;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.wf-node b{font-size:13px}
.wf-node small{color:var(--muted);font-size:11.5px;margin-top:3px}
.wf-node.skipped{opacity:.55}
.wf-node.running{border-color:var(--accent)}
.wf-node.failed{border-color:var(--critical)}
.wf-node.done{border-color:var(--good)}
.wf-node.waiting{border-color:var(--warning)}
.wf-dot{position:absolute;right:-9px;width:18px;height:18px;border-radius:50%;border:2px solid var(--accent);background:var(--surface);box-sizing:border-box;cursor:crosshair;touch-action:none}
.wf-side{display:grid;gap:10px;min-width:0}
.wf-side label{display:grid;gap:4px;font-size:12.5px}
.wf-side textarea{min-height:110px;resize:vertical}
.wf-put{display:flex;flex-wrap:wrap;gap:5px}
.wf-put button{font-size:11.5px;padding:3px 8px}
.wf-after{display:flex;gap:8px;align-items:center;justify-content:space-between}
#workflows .wf-after label{display:flex;gap:6px;align-items:center}
.wf-out{white-space:pre-wrap;overflow-wrap:anywhere;background:var(--surface-2);border-radius:8px;padding:10px;max-height:46vh;overflow:auto;font-size:13px;margin:0}
#workflows input[type=text],#workflows input[type=number],#workflows textarea,#workflows select{background:var(--surface-2);color:var(--ink);border:1px solid var(--line);border-radius:7px;padding:7px 10px;font:inherit;font-size:13px;max-width:100%;box-sizing:border-box}
.wf-side input[type=text],.wf-side textarea,.wf-side label>select{width:100%}
#workflows input[type=number]{width:86px}`;
    document.head.appendChild(s);
  }

  const btn = (act, label, id, cls) => `<button type="button" class="btn${cls || ''}" data-wf="${act}"${id === undefined ? '' : ` data-id="${E(id)}"`}>${label}</button>`;
  const chip = (s, words) => `<span class="wf-chip ${E(s)}">${E(words[s] || s)}</span>`;
  const when = (ts) => new Date(ts * 1000).toLocaleString();
  const steps = () => (run ? run.spec.steps : draft ? draft.spec.steps : []);
  const step = (id) => steps().find((s) => s.id === id);
  const botName = (id) => { const b = bots.find((x) => x.id === id); return b ? b.name : id == null ? 'No bot chosen' : 'A bot that is gone'; };
  const body = () => ({ name: draft.name, spec: draft.spec, every_minutes: draft.every_minutes, every_input: draft.every_input });
  const changed = () => !!draft && JSON.stringify(body()) !== saved;
  const live = (r) => r && (r.status === 'running' || r.status === 'waiting');
  const split = (m) => { const u = UNITS.find((x) => m && m % x[0] === 0) || UNITS[2]; return [m / u[0], u[0]]; };
  const span = (m) => { const [n, u] = split(m); return n === 1 ? UNITS.find((x) => x[0] === u)[1].slice(0, -1) : n + ' ' + UNITS.find((x) => x[0] === u)[1]; };

  function brief(s) {
    if (s.kind === 'wait') return s.minutes ? 'Wait ' + (split(s.minutes)[0] === 1 ? '1 ' : '') + span(s.minutes) : 'Wait';
    if (s.kind === 'ask' || s.kind === 'send') return KINDS[s.kind][1] + ' ' + botName(s.bot);
    if (s.kind === 'check') return `${OPS[s.op]}${s.op === 'empty' ? '' : ' ' + s.value}`;
    return s.text.trim() || KINDS[s.kind][0];
  }

  // Every step that comes before `id`, near and far.
  function earlier(id) {
    const out = new Set();
    const walk = (x) => ((step(x) || {}).after || []).forEach((a) => { if (!out.has(a.step)) { out.add(a.step); walk(a.step); } });
    walk(id);
    return out;
  }

  // ---- the list ------------------------------------------------------------------------------------------------------------------
  function listHtml() {
    const rows = flows.map((w) => `<li class="wf-item"><div class="wf-main"><button type="button" class="wf-open" data-wf="open" data-id="${w.id}">${E(w.name)}</button>
        <div class="wf-note">${w.steps} step${w.steps === 1 ? '' : 's'}${w.every_minutes ? ` · every ${E(span(w.every_minutes))}, next ${E(when(w.next_at))}` : ''}${w.last_run ? ` · last run ${E(when(w.last_run.started_at))}` : ' · never run'}</div></div>
      ${w.asking ? `<span class="wf-chip waiting">${w.asking} question${w.asking === 1 ? '' : 's'} for you</span>` : w.last_run ? chip(w.last_run.status, STATUS) : ''}
      ${w.last_run ? btn('last', 'Last run', w.id) : ''}${btn('delete', 'Delete', w.id)}</li>`).join('');
    return `<div class="wf-bar">${btn('new', 'New workflow', undefined, ' primary')}</div>
      ${rows ? `<ul class="wf-list">${rows}</ul>` : '<p class="wf-note">No workflows yet. A workflow is a few steps in a row: ask a bot, check its answer, ask you first, send the result.</p>'}`;
  }

  // ---- the canvas ----------------------------------------------------------------------------------------------------------------
  const outY = (s, way) => (branching(s) && way ? (way === 'yes' ? 17 : H - 17) : H / 2);
  const curve = (x1, y1, x2, y2) => { const d = Math.max(28, Math.abs(x2 - x1) / 2); return `M${x1} ${y1}C${x1 + d} ${y1} ${x2 - d} ${y2} ${x2} ${y2}`; };

  function canvasHtml(aim) {
    const all = steps();
    const w = Math.max(320, ...all.map((s) => s.x + W + 60)), h = Math.max(240, ...all.map((s) => s.y + H + 50));
    const by = new Map(all.map((s) => [s.id, s]));
    const lines = all.flatMap((s) => s.after.filter((a) => by.has(a.step)).map((a) => {
      const f = by.get(a.step), x1 = f.x + W, y1 = f.y + outY(f, a.when), y2 = s.y + H / 2;
      return `<path d="${curve(x1, y1, s.x - 3, y2)}" marker-end="url(#wf-tip)"/>${a.when ? `<text x="${x1 + 12}" y="${y1 - 5}">${a.when}</text>` : ''}`;
    })).join('');
    const dots = (s) => (run ? '' : (branching(s) ? ['yes', 'no'] : ['']).map((way) => `<span class="wf-dot" data-way="${way}" style="top:${outY(s, way) - 10}px" title="${way ? `Drag to the step that follows on “${way}”` : 'Drag to the step that comes next'}"></span>`).join(''));
    const nodes = all.map((s) => {
      const st = run ? run.steps[s.id] : null;
      const under = st ? STEP[st.status] + (st.outcome ? ': ' + st.outcome : '') : brief(s);
      return `<div class="wf-node${s.id === sel ? ' sel' : ''}${st ? ' ' + st.status : ''}" role="button" tabindex="0" id="wf-n-${E(s.id)}" data-node="${E(s.id)}" aria-pressed="${s.id === sel}" aria-label="${E(s.name)}, ${E(KINDS[s.kind][0])}, ${E(under)}" style="left:${s.x}px;top:${s.y}px"><b>${KINDS[s.kind][1]} ${E(s.name)}</b><small>${E(under)}</small>${dots(s)}</div>`;
    }).join('');
    return `<div class="wf-space" style="width:${w}px;height:${h}px"><svg width="${w}" height="${h}" aria-hidden="true"><defs><marker id="wf-tip" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="7" markerHeight="7" orient="auto"><path d="M0 0L8 4L0 8z"/></marker></defs>${lines}${aim ? `<path class="aim" d="${aim}"/>` : ''}</svg>${nodes}</div>`;
  }

  function drawCanvas(aim) {
    const c = $('wf-canvas');
    if (!c) return;
    const at = document.activeElement && c.contains(document.activeElement) ? document.activeElement.id : '';
    const [l, t] = [c.scrollLeft, c.scrollTop];
    c.innerHTML = canvasHtml(aim);
    c.scrollLeft = l;
    c.scrollTop = t;
    if (at && $(at)) $(at).focus({ preventScroll: true });
    const dirty = $('wf-dirty');
    if (dirty) dirty.hidden = !changed();
  }

  // Left to right by what comes after what, for a drawing that got tangled.
  function tidy() {
    const col = new Map();
    const open = new Set();
    const depth = (s) => {
      if (col.has(s.id)) return col.get(s.id);
      if (open.has(s.id)) return 0;
      open.add(s.id);
      const d = s.after.reduce((m, a) => (step(a.step) ? Math.max(m, depth(step(a.step)) + 1) : m), 0);
      col.set(s.id, d);
      return d;
    };
    const rows = [];
    steps().forEach((s) => { const c = depth(s); rows[c] = rows[c] || 0; s.x = 30 + c * (W + 70); s.y = 30 + rows[c]++ * (H + 34); });
  }

  function connect(from, way, to) {
    if (from === to) return;
    if (earlier(from).has(to)) { err = `“${step(to).name}” already comes before “${step(from).name}”, so it cannot follow it too.`; return; }
    err = '';
    const s = step(to);
    s.after = s.after.filter((a) => a.step !== from).concat(way ? { step: from, when: way } : { step: from });
    sel = to;
  }

  // Dragging a step moves it; dragging from a dot joins two steps. The keyboard does the same with the arrow keys and the form.
  function drag(ev) {
    const node = ev.target.closest('[data-node]');
    if (!node || run || ev.button) return;
    const s = step(node.dataset.node);
    const dot = ev.target.closest('.wf-dot');
    const box = $('wf-canvas');
    const from = { x: ev.clientX + box.scrollLeft, y: ev.clientY + box.scrollTop, sx: s.x, sy: s.y };
    let moved = false;
    let over = '';
    const move = (e) => {
      if (e.pointerId !== ev.pointerId) return;
      const dx = e.clientX + box.scrollLeft - from.x, dy = e.clientY + box.scrollTop - from.y;
      if (!moved && Math.hypot(dx, dy) < 4) return;
      moved = true;
      if (dot) {
        const r = box.getBoundingClientRect();
        const x = e.clientX - r.left + box.scrollLeft, y = e.clientY - r.top + box.scrollTop;
        const hit = steps().find((t) => t !== s && x >= t.x - 12 && x <= t.x + W + 12 && y >= t.y - 12 && y <= t.y + H + 12);
        over = hit ? hit.id : '';
        drawCanvas(curve(s.x + W, s.y + outY(s, dot.dataset.way), x, y));
        if (over) $('wf-n-' + over).classList.add('aim');
      } else {
        s.x = Math.round(Math.max(0, Math.min(MAX, from.sx + dx)));
        s.y = Math.round(Math.max(0, Math.min(MAX, from.sy + dy)));
        drawCanvas();
      }
    };
    const end = (e) => {
      if (e.pointerId !== ev.pointerId) return;
      window.removeEventListener('pointermove', move);
      window.removeEventListener('pointerup', end);
      window.removeEventListener('pointercancel', end);
      letGo = Date.now();
      if (dot && over && e.type === 'pointerup') connect(s.id, dot.dataset.way, over);
      else if (!moved) sel = s.id;
      if (!moved || dot) { drawCanvas(); drawSide(); complain(); }
      if (!moved && $('wf-n-' + s.id)) $('wf-n-' + s.id).focus({ preventScroll: true });
    };
    ev.preventDefault();
    window.addEventListener('pointermove', move);
    window.addEventListener('pointerup', end);
    window.addEventListener('pointercancel', end);
  }

  function key(ev) {
    const node = ev.target.closest('[data-node]');
    if (!node) return;
    const by = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[ev.key];
    if (ev.key === 'Enter' || ev.key === ' ') { ev.preventDefault(); sel = node.dataset.node; drawCanvas(); drawSide(); } else if (by && !run) {
      ev.preventDefault();
      const s = step(node.dataset.node);
      s.x = Math.max(0, Math.min(MAX, s.x + by[0] * 10));
      s.y = Math.max(0, Math.min(MAX, s.y + by[1] * 10));
      drawCanvas();
    }
  }

  // ---- the form beside it --------------------------------------------------------------------------------------------------------
  const time = (id, minutes) => { const [n, u] = split(minutes); return `<span class="wf-bar" style="margin:0"><input type="number" min="0" step="any" id="${id}-n" data-time="${id}" value="${n}" aria-label="How many"><select id="${id}-u" data-time="${id}" aria-label="Unit">${UNITS.slice().reverse().map((x) => `<option value="${x[0]}"${x[0] === u ? ' selected' : ''}>${x[1]}</option>`).join('')}</select></span>`; };

  function stepForm(s) {
    const near = steps().filter((o) => o !== s);
    const mine = new Map(s.after.map((a) => [a.step, a.when || '']));
    const before = [...earlier(s.id)].filter((x) => step(x) && step(x).kind !== 'wait');
    const put = s.kind === 'wait' ? '' : `<div class="wf-put" role="group" aria-label="Put into the text">${btn('put', 'What the run is started with', 'input')}${before.map((x) => btn('put', (branching(step(x)) ? 'Yes or no of ' : 'Result of ') + E(step(x).name), x)).join('')}</div>`;
    const text = { ask: 'What the bot should do', check: 'Text to look at', approve: 'What to ask you', send: 'Message' }[s.kind];
    const after = near.map((o) => `<div class="wf-after"><label><input type="checkbox" data-after="${E(o.id)}"${mine.has(o.id) ? ' checked' : ''}${!mine.has(o.id) && earlier(o.id).has(s.id) ? ' disabled' : ''}> ${E(o.name)}</label>
      ${mine.has(o.id) && branching(o) ? `<select data-way="${E(o.id)}" aria-label="When ${E(o.name)} says">${[['', 'either way'], ['yes', 'on yes'], ['no', 'on no']].map((w) => `<option value="${w[0]}"${mine.get(o.id) === w[0] ? ' selected' : ''}>${w[1]}</option>`).join('')}</select>` : ''}</div>`).join('');
    return `<div class="wf-note">${E(KINDS[s.kind][2])}</div>
      <label>Name<input type="text" data-f="name" value="${E(s.name)}" maxlength="60"></label>
      ${s.kind === 'ask' || s.kind === 'send' ? `<label>Bot<select data-f="bot"><option value="">Choose a bot</option>${bots.map((b) => `<option value="${E(b.id)}"${b.id === s.bot ? ' selected' : ''}>${E(b.name)}</option>`).join('')}${s.bot != null && !bots.some((b) => b.id === s.bot) ? `<option value="${E(s.bot)}" selected>${E(botName(s.bot))}</option>` : ''}</select></label>` : ''}
      ${s.kind === 'send' ? `<label>Chat to send to (its id)<input type="text" data-f="chat" value="${E(s.chat)}" maxlength="200"></label>` : ''}
      ${text ? `<label>${text}<textarea data-f="text" id="wf-text" maxlength="8000">${E(s.text)}</textarea></label>${put}` : ''}
      ${s.kind === 'check' ? `<div class="wf-bar" style="margin:0"><select data-f="op" aria-label="Goes on along yes when the text">${Object.entries(OPS).map(([k, v]) => `<option value="${k}"${k === s.op ? ' selected' : ''}>${v}</option>`).join('')}</select>${s.op === 'empty' ? '' : `<input type="text" data-f="value" value="${E(s.value)}" maxlength="500" aria-label="Compared with" style="flex:1 1 110px;width:auto">`}</div>` : ''}
      ${s.kind === 'wait' ? `<div>How long${time('wf-wait', s.minutes)}</div>` : ''}
      ${near.length ? `<div role="group" aria-label="Comes after"><div class="wf-note">Comes after${s.after.length > 1 ? ' (waits for all of these)' : ''}</div>${after}</div>` : ''}
      <div>${btn('remove', 'Remove this step', s.id)}</div>`;
  }

  function flowForm() {
    return `<div class="wf-note">Choose a step to change it. Drag from its dot to the step that comes next.</div>
      <div>Repeat every${time('wf-every', draft.every_minutes)}<span class="wf-note">0: only when you run it.${draft.next_at ? ' Next: ' + E(when(draft.next_at)) + '.' : ''}</span></div>
      ${draft.every_minutes ? `<label>Started each time with<textarea id="wf-every-input" maxlength="20000" style="min-height:60px">${E(draft.every_input)}</textarea></label>` : ''}
      ${runs.length ? `<div><div class="wf-note">Runs</div><ul class="wf-list">${runs.slice(0, 10).map((r) => `<li class="wf-item" style="padding:6px 0"><button type="button" class="wf-open wf-main" style="font-weight:400" data-wf="run-open" data-id="${E(r.id)}">${E(when(r.started_at))}</button>${chip(r.status, STATUS)}</li>`).join('')}</ul></div>` : ''}`;
  }

  function resultForm(s) {
    const st = run.steps[s.id];
    const asks = s.kind === 'approve' && st.status === 'waiting' && live(run);
    return `<div class="wf-bar" style="margin:0"><b>${E(s.name)}</b>${chip(st.status, STEP)}</div>
      ${st.error ? `<p class="wf-alert" style="margin:0">${E(st.error)}</p>` : ''}
      ${s.kind === 'wait' && st.wake_at && st.status === 'waiting' ? `<div>Goes on at ${E(when(st.wake_at))}.</div>` : ''}
      ${st.output ? `<p class="wf-out" tabindex="0">${E(st.output)}</p>` : ''}
      ${asks ? `<div class="wf-bar" style="margin:0">${btn('yes', 'Yes', s.id, ' primary')}${btn('no', 'No', s.id)}</div>` : st.outcome ? `<div>${s.kind === 'approve' ? 'You said' : 'The answer was'} <b>${E(st.outcome)}</b>.</div>` : ''}
      ${st.untrusted ? '<div class="wf-note">This may contain text from outside, such as a web page. A bot that is given it asks before it changes anything.</div>' : ''}
      ${st.started_at ? `<div class="wf-note">${E(when(st.started_at))}${st.finished_at ? ` to ${E(when(st.finished_at))}` : ''}</div>` : ''}`;
  }

  function sideHtml() {
    const s = step(sel);
    if (run) return s ? resultForm(s) : `<div class="wf-note">Choose a step to see what came of it.</div>${run.input ? `<div>Started with</div><p class="wf-out" tabindex="0">${E(run.input)}</p>` : ''}`;
    return s ? stepForm(s) : flowForm();
  }

  const toEnd = () => { const b = $('wf-text'); if (b) b.setSelectionRange(b.value.length, b.value.length); };     // where a button puts its {{...}} until the box is clicked

  function drawSide() {
    const side = $('wf-side');
    if (!side) return;
    const inputs = () => [...side.querySelectorAll('input,select,textarea,button')];
    const at = side.contains(document.activeElement) ? inputs().indexOf(document.activeElement) : -1;
    side.innerHTML = sideHtml();
    toEnd();
    if (at >= 0 && inputs()[at]) inputs()[at].focus();
  }

  function editorHtml() {
    const head = run
      ? `${btn('close-run', 'Back to the workflow')}<b>${E(run.name)}</b>${chip(run.status, STATUS)}<span class="wf-note">started ${E(when(run.started_at))} by ${E(run.started_by)}</span>
         ${live(run) ? btn('stop', 'Stop') : ''}${run.status === 'failed' || run.status === 'stopped' ? btn('go-on', 'Go on', undefined, ' primary') : ''}`
      : `${btn('back', 'All workflows')}<input type="text" id="wf-name" value="${E(draft.name)}" maxlength="80" aria-label="Name of the workflow" placeholder="Name" style="flex:1 1 180px">
         <span class="wf-chip waiting" id="wf-dirty"${changed() ? '' : ' hidden'}>Not saved</span>${btn('save', 'Save', undefined, ' primary')}`;
    const tools = run ? '' : `<div class="wf-bar"><span class="wf-note">Add</span>${Object.entries(KINDS).map(([k, v]) => btn('add', v[1] + ' ' + v[0], k)).join('')}${btn('tidy', 'Tidy up')}${btn('plan', 'Schedule and runs')}</div>`;
    const start = run ? '' : `<div class="wf-bar"><input type="text" id="wf-input" value="${E(input)}" maxlength="20000" placeholder="What to start it with (optional)" aria-label="What to start the run with" style="flex:1 1 220px">${btn('run', 'Run now')}</div>`;
    return `<div class="wf-bar">${head}</div>${tools}<div class="wf-cols"><div class="wf-canvas${run ? '' : ' wf-edit'}" id="wf-canvas" role="group" aria-label="${run ? 'Steps of this run' : 'Steps. The arrow keys move the chosen step.'}">${canvasHtml()}</div><div class="wf-side" id="wf-side">${sideHtml()}</div></div>${start}`;
  }

  function render() {
    const root = $('wf-root');
    if (!root) return;
    const old = $('wf-canvas');
    const at = document.activeElement && root.contains(document.activeElement) ? document.activeElement.id : '';
    const [l, t] = old ? [old.scrollLeft, old.scrollTop] : [0, 0];
    root.innerHTML = `<p class="wf-alert" id="wf-alert" role="alert"${err ? '' : ' hidden'}>${E(err)}</p>${msg ? `<p class="wf-note" role="status">${E(msg)}</p>` : ''}
      ${draft || run ? editorHtml() : flows ? listHtml() : err ? '' : '<p class="wf-note">Loading…</p>'}`;
    if ($('wf-canvas')) { $('wf-canvas').scrollLeft = l; $('wf-canvas').scrollTop = t; }
    toEnd();
    if (at && $(at)) $(at).focus({ preventScroll: true });
  }

  function complain() {                    // without redrawing, so what was typed stays
    const a = $('wf-alert');
    if (!a) return;
    a.textContent = err;
    a.hidden = !err;
    if (err) a.scrollIntoView({ block: 'nearest' });
  }

  // ---- loading -------------------------------------------------------------------------------------------------------------------
  const shown = () => { const s = $('workflows'); return !!s && s.offsetParent !== null && !document.hidden; };

  function again() {
    clearTimeout(timer);
    if (run ? live(run) : !draft && flows && flows.some((w) => live(w.last_run))) timer = setTimeout(() => (shown() ? load(true) : again()), 2500);
  }

  async function load(quiet) {
    if (draft && !run && quiet) return;
    const mine = ++turn;
    const was = JSON.stringify([run, flows]);
    try {
      const b = quiet ? null : await api('/api/bots');
      const r = run ? await api('/api/workflow-runs/' + run.id) : null;
      const l = run || draft ? null : (await api('/api/workflows')).workflows;
      if (mine !== turn) return;
      if (b) bots = b.map((x) => ({ id: x.id, name: x.name || 'bot ' + x.id }));
      if (r) { run = r; point(); }
      if (l) flows = l;
      if (!quiet) err = '';
    } catch (e) { if (mine !== turn) return; err = errText(e); }
    if (!quiet) render();
    else if (err) complain();
    else if (JSON.stringify([run, flows]) !== was) render();
    again();
  }

  // Show the question that waits, or what went wrong, unless a step was chosen already.
  function point() {
    if (step(sel) && !(run.steps[sel].status === 'done' && live(run))) return;
    const w = steps().find((s) => s.kind === 'approve' && run.steps[s.id].status === 'waiting') || steps().find((s) => run.steps[s.id].status === 'failed');
    if (w) sel = w.id;
  }

  async function openFlow(id) {
    const [w, r] = await Promise.all([api('/api/workflows/' + id), api(`/api/workflows/${id}/runs`)]);
    take(w);
    runs = r.runs;
  }

  function take(w) {
    draft = { id: w.id, name: w.name, every_minutes: w.every_minutes, every_input: w.every_input, spec: w.spec, next_at: w.next_at };
    saved = JSON.stringify(body());
    used = Math.max(used, ...w.spec.steps.map((s) => Number((/^s(\d+)$/.exec(s.id) || [])[1]) || 0));
  }

  async function save() {
    const w = await send('/api/workflows' + (draft.id ? '/' + draft.id : ''), draft.id ? 'PUT' : 'POST', body());
    take(w);
  }

  function addStep(kind) {
    const last = step(sel) || steps()[steps().length - 1];
    const own = { ask: { bot: bots.length ? bots[0].id : null, text: '' }, check: { text: '', op: 'contains', value: '' }, approve: { text: '' }, wait: { minutes: 60 }, send: { bot: bots.length ? bots[0].id : null, chat: '', text: '' } }[kind];
    const s = { id: 's' + ++used, name: KINDS[kind][0], kind, x: 30, y: 30, after: [], ...own };
    if (last) {
      s.x = Math.min(MAX, last.x + W + 70);
      s.y = last.y;
      while (steps().some((o) => Math.abs(o.x - s.x) < W && Math.abs(o.y - s.y) < H + 8)) s.y += H + 34;
      const way = branching(last) ? ['yes', 'no'].find((x) => !steps().some((o) => o.after.some((a) => a.step === last.id && a.when === x))) : '';
      s.after = [way ? { step: last.id, when: way } : { step: last.id }];
      if (kind !== 'wait' && !branching(last) && last.kind !== 'wait') s.text = kind === 'ask' ? `\n\n{{${last.id}}}` : `{{${last.id}}}`;
    } else if (kind === 'ask') s.text = '{{input}}';
    for (let n = 2; steps().some((o) => o.name === s.name); n++) s.name = KINDS[kind][0] + ' ' + n;
    steps().push(s);
    sel = s.id;
  }

  // ---- what the owner does -------------------------------------------------------------------------------------------------------
  async function act(what, el) {
    const id = el.dataset.id;
    if (what === 'put') {
      const box = $('wf-text'), s = step(sel), a = box.selectionStart, add = `{{${id}}}`;
      box.value = s.text = box.value.slice(0, a) + add + box.value.slice(box.selectionEnd);
      box.focus();
      box.setSelectionRange(a + add.length, a + add.length);
      return drawCanvas();
    }
    if (what === 'plan') { sel = ''; drawCanvas(); drawSide(); return $('wf-side').scrollIntoView({ block: 'nearest' }); }
    if (what === 'back' && changed() && !window.confirm('Leave without saving your changes?')) return undefined;
    if (what === 'delete' && !window.confirm(`Delete "${flows.find((w) => String(w.id) === id).name}" and the record of its runs? This cannot be undone.`)) return undefined;
    msg = '';
    err = '';
    if (what === 'add' || what === 'tidy') {
      if (what === 'add') addStep(id); else tidy();
      render();
      if (sel && $('wf-n-' + sel)) $('wf-n-' + sel).scrollIntoView({ block: 'nearest', inline: 'nearest' });
      return undefined;
    }
    if (what === 'remove') {
      const s = step(id);
      draft.spec.steps = steps().filter((o) => o !== s);
      steps().forEach((o) => { o.after = o.after.filter((a) => a.step !== id); });
      sel = '';
      return render();
    }
    if (what === 'new') {
      used = 0;
      draft = { id: 0, name: '', every_minutes: 0, every_input: '', spec: { steps: [] }, next_at: null };
      runs = [];
      input = '';
      sel = '';
      saved = JSON.stringify(body());
      render();
      return $('wf-name').focus();
    }
    if (what === 'back') { draft = null; sel = ''; return load(); }
    if (what === 'close-run' && draft) {
      run = null;
      sel = '';
      clearTimeout(timer);
      render();
      try { runs = (await api(`/api/workflows/${draft.id}/runs`)).runs; if (!run && draft) drawSide(); } catch (e) { err = errText(e); complain(); }
      return undefined;
    }
    turn++;                               // an answer still on its way is older than this
    el.disabled = true;
    try {
      if (what === 'open') { used = 0; input = ''; sel = ''; await openFlow(id); }
      if (what === 'last') { used = 0; input = ''; sel = ''; await openFlow(id); run = await api('/api/workflow-runs/' + runs[0].id); point(); }
      if (what === 'delete') { await send('/api/workflows/' + id, 'DELETE'); return load(); }
      if (what === 'save') { await save(); msg = 'Saved.'; }
      if (what === 'run') {
        if (changed() || !draft.id) await save();
        run = await api('/api/workflow-runs/' + (await send(`/api/workflows/${draft.id}/run`, 'POST', { input })).run);
        sel = '';
        point();
      }
      if (what === 'run-open') { run = await api('/api/workflow-runs/' + id); sel = ''; point(); }
      if (what === 'stop' || what === 'go-on') { run = await send(`/api/workflow-runs/${run.id}/${what}`, 'POST'); sel = ''; point(); }
      if (what === 'yes' || what === 'no') { run = await send(`/api/workflow-runs/${run.id}/steps/${id}/answer`, 'POST', { yes: what === 'yes' }); }
    } catch (e) { err = errText(e); el.disabled = false; drawCanvas(); return complain(); }
    render();
    return again();
  }

  function typed(t) {                      // a field of the form or the workflow changed
    const s = step(sel);
    if (t.id === 'wf-name') draft.name = t.value;
    else if (t.id === 'wf-input') { input = t.value; return; } else if (t.id === 'wf-every-input') draft.every_input = t.value;
    else if (t.dataset.time) {
      const n = Math.max(0, Number($(t.dataset.time + '-n').value) || 0) * Number($(t.dataset.time + '-u').value);
      if (t.dataset.time === 'wf-wait') s.minutes = n; else { const had = !!draft.every_minutes; draft.every_minutes = Math.round(n); if (had !== !!draft.every_minutes) drawSide(); }
    } else if (t.dataset.f && s) s[t.dataset.f] = t.dataset.f === 'bot' ? (t.value ? Number(t.value) : null) : t.value;
    else return;
    drawCanvas();
  }

  function picked(t) {
    const s = step(sel);
    if (!s || run) return;
    if (t.dataset.after) { if (t.checked) connect(t.dataset.after, '', s.id); else s.after = s.after.filter((a) => a.step !== t.dataset.after); } else if (t.dataset.way !== undefined && t.tagName === 'SELECT') s.after = s.after.map((a) => (a.step === t.dataset.way ? (t.value ? { step: a.step, when: t.value } : { step: a.step }) : a));
    else if (t.dataset.f !== 'op') return;
    drawCanvas();
    drawSide();
  }

  function init() {
    const root = $('wf-root');
    if (!root || !window.ABP || !window.ABP.whenShown) return;
    css();
    root.addEventListener('click', (ev) => {
      const el = ev.target.closest('[data-wf]');
      if (el) { act(el.dataset.wf, el); return; }
      const node = ev.target.closest('[data-node]');
      if (!ev.target.closest('#wf-canvas') || (node && !run) || Date.now() - letGo < 300) return;
      sel = node ? node.dataset.node : '';
      drawCanvas();
      drawSide();
    });
    root.addEventListener('pointerdown', drag);
    root.addEventListener('keydown', key);
    root.addEventListener('input', (ev) => typed(ev.target));
    root.addEventListener('change', (ev) => picked(ev.target));
    window.ABP.whenShown('workflows', () => (draft && !run ? undefined : load()));
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})(typeof window.api === 'function' ? window.api : (typeof api === 'function' ? api : null));
