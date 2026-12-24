// The swarm form (bot/swarm/strategies.py): pick bots, give each step its own instruction and say what it waits for, with a
// drawing of who works when. It fills the "as text" box (#swarm-new-config), which stays the one thing that is saved, and
// follows it when that is edited by hand. This file is identical in the dashboard (bot/dashboard/static/) and the desktop app
// (desktop-app/ui/); tests/test_swarm_builder.py fails if the two differ. Draws into #sb-root.
(function (api) {
  'use strict';
  const $ = (id) => document.getElementById(id);
  const box = $('swarm-new-config');
  const pick = $('swarm-new-strategy');
  if (typeof api !== 'function' || !$('sb-root') || !box || !pick) return;
  const E = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  // strategy: [what it does, the one bot with a special part (key, label, needed)...]
  const KINDS = {
    fanout_synthesize: ['Every bot answers at the same time, then one bot merges the answers.', ['synthesizer', 'Merges the answers', false]],
    leader_vote: ['Every bot answers at the same time, then one bot picks the best answer.', ['leader', 'Picks the best answer', true]],
    sequential_relay: ['The bots work one after another, each improving what the one before wrote.'],
    decompose_delegate: ['One bot splits the task, the others each do a part, and one bot puts the parts together.', ['planner', 'Splits the task', true], ['aggregator', 'Puts the parts together', true]],
    custom: ['Your own steps. A step starts when every step it waits for is done; steps that wait for nothing start together.'],
  };
  let bots = [];
  let loaded = false;
  let cfg = {};
  let last = pick.value;
  let stash = {};           // what each way of working looked like before switching away from it
  let readable = true;      // the text box holds an object this form can show

  function css() {
    if ($('sb-css')) return;
    const s = document.createElement('style');
    s.id = 'sb-css';
    s.textContent = `.sb-note{color:var(--muted);font-size:12px;margin:6px 0}
.sb-warn{color:var(--warning-ink);font-size:12.5px;margin:8px 0}
.sb-bots{display:flex;flex-wrap:wrap;gap:6px 16px}
.sb-step{border:1px solid var(--line);border-radius:9px;padding:10px 12px;margin:8px 0;display:grid;gap:8px}
.sb-row{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.sb-row input[type=text]{flex:1 1 140px;min-width:0}
.sb-row select{flex:0 1 220px;min-width:0}
.sb-step textarea{width:100%;box-sizing:border-box;min-height:52px;resize:vertical;font:inherit;font-size:13px}
#sb-root input[type=text],#sb-root select,#sb-root textarea{background:var(--surface-2);color:var(--ink);border:1px solid var(--line);border-radius:7px;padding:7px 10px;max-width:100%}
.sb-draw{overflow-x:auto;margin:10px 0;border:1px solid var(--line);border-radius:9px;background:var(--surface-2)}
.sb-draw svg{display:block}
.sb-draw rect{fill:var(--surface);stroke:var(--line)}
.sb-draw .end rect{stroke:var(--accent);stroke-width:2}
.sb-draw path{fill:none;stroke:var(--muted);stroke-width:1.5}
.sb-draw text{fill:var(--ink);font-size:12px}
.sb-draw .who{fill:var(--muted);font-size:11px}`;
    document.head.appendChild(s);
  }

  const list = (v) => (Array.isArray(v) ? v : []);
  const botName = (id) => { const b = bots.find((x) => x.id === id); return b ? b.name : id ? 'missing bot ' + id : 'no bot chosen'; };
  const relay = () => list(cfg.members).map((m) => (m && typeof m === 'object' ? m : { instance_id: m }));
  const steps = () => list(cfg.steps);

  // Everything the drawing needs, whichever way the bots work together: [{id, title, who, deps}]
  function graph() {
    const kind = pick.value;
    if (kind === 'custom') return steps().map((s) => ({ id: s.id, title: s.id, who: botName(s.instance_id), deps: list(s.depends_on) }));
    if (kind === 'sequential_relay') return relay().map((m, i) => ({ id: 'r' + i, title: 'Step ' + (i + 1), who: botName(m.instance_id), deps: i ? ['r' + (i - 1)] : [] }));
    const nodes = [];
    if (kind === 'decompose_delegate') nodes.push({ id: 'planner', title: 'Split the task', who: botName(cfg.planner), deps: [] });
    const work = list(cfg.members).map((m, i) => ({ id: 'w' + i, title: kind === 'decompose_delegate' ? 'Do a part' : 'Answer', who: botName(m), deps: nodes.length ? ['planner'] : [] }));
    const last = kind === 'leader_vote' ? ['leader', 'Pick the best'] : kind === 'decompose_delegate' ? ['aggregator', 'Put together'] : ['synthesizer', 'Merge'];
    const end = cfg[last[0]] ? [{ id: 'end', title: last[1], who: botName(cfg[last[0]]), deps: work.map((w) => w.id) }] : [];
    return nodes.concat(work, end);
  }

  // Column of each step, or null when steps wait for each other in a circle.
  function columns(nodes) {
    const by = new Map(nodes.map((n) => [n.id, n]));
    const col = new Map();
    const open = new Set();
    let circle = false;
    const depth = (n) => {
      if (col.has(n.id)) return col.get(n.id);
      if (open.has(n.id)) { circle = true; return 0; }
      open.add(n.id);
      const d = n.deps.filter((x) => by.has(x)).reduce((m, x) => Math.max(m, depth(by.get(x)) + 1), 0);
      open.delete(n.id);
      col.set(n.id, d);
      return d;
    };
    nodes.forEach(depth);
    return circle ? null : col;
  }

  function problem() {
    const kind = pick.value;
    if (!readable) return 'The text below is not a setup this form can read.';
    const known = (id) => bots.some((b) => b.id === id);
    if (kind === 'custom') {
      if (!steps().length) return 'Add a step.';
      const ids = steps().map((s) => s.id);
      if (ids.some((x) => typeof x !== 'string' || !x.trim())) return 'Every step needs a name.';
      if (new Set(ids).size !== ids.length) return 'Two steps have the same name.';
      const lost = steps().find((s) => !known(s.instance_id));
      if (lost) return 'Choose a bot for “' + lost.id + '”.';
      if (steps().some((s) => list(s.depends_on).some((d) => !ids.includes(d)))) return 'A step waits for a step that is not there.';
      return columns(graph()) ? '' : 'Steps wait for each other in a circle, so none of them could start.';
    }
    if (kind === 'sequential_relay') return !relay().length ? 'Add a step.' : relay().every((m) => known(m.instance_id)) ? '' : 'Choose a bot for every step.';
    if (!list(cfg.members).length) return 'Tick at least one bot.';
    if (!list(cfg.members).every(known)) return 'A bot in this swarm no longer exists.';
    const missing = KINDS[kind].slice(1).find((r) => (r[2] || cfg[r[0]]) && !known(cfg[r[0]]));
    return missing ? 'Choose the bot that ' + missing[1].toLowerCase() + '.' : '';
  }

  function drawing() {
    const nodes = graph();
    const col = nodes.length ? columns(nodes) : null;
    if (!col) return '';
    const W = 156, H = 46, GX = 48, GY = 12, P = 12;
    const rows = [];
    const at = new Map();
    nodes.forEach((n) => { const c = col.get(n.id); rows[c] = rows[c] || 0; at.set(n.id, [P + c * (W + GX), P + rows[c]++ * (H + GY)]); });
    const tall = Math.max(...rows);
    nodes.forEach((n) => { const c = col.get(n.id); at.get(n.id)[1] += ((tall - rows[c]) * (H + GY)) / 2; });
    const short = (s) => { s = String(s); return s.length > 21 ? s.slice(0, 20) + '…' : s; };
    const waited = new Set(nodes.flatMap((n) => n.deps));
    const lines = nodes.flatMap((n) => n.deps.filter((d) => at.has(d)).map((d) => {
      const [x1, y1] = at.get(d), [x2, y2] = at.get(n.id);
      const a = x1 + W, b = y1 + H / 2, e = y2 + H / 2;
      return `<path d="M${a} ${b}C${a + GX / 2} ${b} ${x2 - GX / 2} ${e} ${x2} ${e}"/>`;
    })).join('');
    const boxes = nodes.map((n) => { const [x, y] = at.get(n.id); return `<g${waited.has(n.id) ? '' : ' class="end"'}><title>${E(n.title)}: ${E(n.who)}</title><rect x="${x}" y="${y}" width="${W}" height="${H}" rx="8"/><text x="${x + 10}" y="${y + 19}">${E(short(n.title))}</text><text class="who" x="${x + 10}" y="${y + 35}">${E(short(n.who))}</text></g>`; }).join('');
    const w = P * 2 + rows.length * (W + GX) - GX, h = P * 2 + tall * (H + GY) - GY;
    return `<div class="sb-draw"><svg width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" role="img" aria-label="Who works when, from left to right">${lines}${boxes}</svg></div><p class="sb-note">Left to right. The outlined ${nodes.filter((n) => !waited.has(n.id)).length === 1 ? 'step gives' : 'steps give'} the final answer.</p>`;
  }

  const botPick = (attr, value, label, none) => `<select ${attr} aria-label="${E(label)}"><option value="">${E(none)}</option>${bots.map((b) => `<option value="${E(b.id)}"${b.id === value ? ' selected' : ''}>${E(b.name)}</option>`).join('')}${value && !bots.some((b) => b.id === value) ? `<option value="${E(value)}" selected>${E(botName(value))}</option>` : ''}</select>`;

  function stepCard(s, i, all, custom) {
    const n = custom ? s.id : 'Step ' + (i + 1);
    const others = custom ? all.filter((o) => o !== s) : [];
    return `<div class="sb-step" data-i="${i}"><div class="sb-row">
        ${custom ? `<input type="text" data-sb="name" value="${E(s.id)}" maxlength="60" aria-label="Name of step ${i + 1}">` : `<b>${E(n)}</b>`}
        ${botPick('data-sb="bot"', s.instance_id, 'Bot for ' + n, 'Choose a bot')}
        ${custom ? '' : `<button class="btn" data-sb="up" aria-label="Move ${E(n)} earlier"${i ? '' : ' disabled'}>Earlier</button>`}
        <button class="btn" data-sb="del" aria-label="Remove ${E(n)}">Remove</button></div>
      ${!custom && i === 0 ? '<span class="sb-note">Gets your prompt as it is.</span>' : `<textarea data-sb="text" rows="2" maxlength="8000" aria-label="Instruction for ${E(n)}" placeholder="${custom ? 'What this step should do (optional: it always sees your prompt)' : 'What to do with the step before (blank: improve it)'}">${E(s.instruction)}</textarea>`}
      ${others.length ? `<div class="sb-bots" role="group" aria-label="${E(n)} waits for"><span class="sb-note" style="margin:0">Waits for</span>${others.map((o) => `<label><input type="checkbox" data-sb="dep" value="${E(o.id)}"${list(s.depends_on).includes(o.id) ? ' checked' : ''}> ${E(o.id)}</label>`).join('')}</div>` : ''}</div>`;
  }

  function form() {
    const kind = pick.value;
    if (loaded && !bots.length) return '<p class="sb-note">You have no bots yet. Add one under Bots first.</p>';
    if (!readable) return '';
    if (kind === 'custom') return steps().map((s, i) => stepCard(s, i, steps(), true)).join('') + '<button class="btn" data-sb="add">Add a step</button>';
    if (kind === 'sequential_relay') return relay().map((s, i) => stepCard(s, i, relay(), false)).join('') + '<button class="btn" data-sb="add">Add a step</button>';
    const have = list(cfg.members);
    return `<div class="sb-bots" role="group" aria-label="Bots that work on it"><span class="sb-note" style="margin:0">Bots that work on it</span>${bots.map((b) => `<label><input type="checkbox" data-sb="member" value="${E(b.id)}"${have.includes(b.id) ? ' checked' : ''}> ${E(b.name)}</label>`).join('')}</div>
      ${KINDS[kind].slice(1).map((r) => `<div class="sb-row" style="margin-top:10px"><span style="flex:0 0 190px">${E(r[1])}</span>${botPick(`data-sb="role" data-role="${r[0]}"`, cfg[r[0]], r[1], r[2] ? 'Choose a bot' : 'Nobody: list every answer')}</div>`).join('')}`;
  }

  function status() {
    const p = problem();
    $('sb-out').innerHTML = (loaded && p ? `<p class="sb-warn" role="status">${E(p)}</p>` : '') + (readable ? drawing() : '');
  }

  function draw() {
    css();
    const at = document.activeElement && $('sb-root').contains(document.activeElement) ? [...$('sb-root').querySelectorAll('input,select,textarea,button')].indexOf(document.activeElement) : -1;
    $('sb-root').innerHTML = `<p class="sb-note">${E((KINDS[pick.value] || [''])[0])}</p>${form()}<div id="sb-out"></div>`;
    status();
    if (at >= 0) { const el = $('sb-root').querySelectorAll('input,select,textarea,button')[at]; if (el) el.focus(); }
  }

  const save = () => { box.value = JSON.stringify(cfg, null, 2); };
  function read() {
    readable = true;
    try { cfg = box.value.trim() ? JSON.parse(box.value) : {}; } catch (_) { readable = false; }
    if (readable && (!cfg || typeof cfg !== 'object' || Array.isArray(cfg) || steps().some((s) => !s || typeof s !== 'object'))) readable = false;
    if (!readable) cfg = {};
  }

  // Another way of working keeps the bots that were already chosen.
  function convert() {
    const ids = [...new Set([].concat(steps().map((s) => s.instance_id), relay().map((m) => m.instance_id)).filter((x) => typeof x === 'number'))];
    const kind = pick.value;
    if (kind === 'custom') { if (!steps().length) cfg = { steps: ids.map((x, i) => ({ id: 's' + (i + 1), instance_id: x, depends_on: [] })) }; }
    else if (kind === 'sequential_relay') cfg = { members: relay().length ? relay() : ids.map((x) => ({ instance_id: x })) };
    else {
      const next = { members: ids };
      KINDS[kind].slice(1).forEach((r) => { if (cfg[r[0]]) next[r[0]] = cfg[r[0]]; });
      cfg = next;
    }
  }

  $('sb-root').addEventListener('input', (e) => {
    const act = e.target.dataset.sb;
    if (act !== 'text') return;
    const i = Number(e.target.closest('[data-i]').dataset.i);
    const all = pick.value === 'custom' ? steps() : (cfg.members = relay());
    if (e.target.value.trim()) all[i].instruction = e.target.value; else delete all[i].instruction;
    save();
  });

  $('sb-root').addEventListener('change', (e) => {
    const t = e.target, act = t.dataset.sb, custom = pick.value === 'custom';
    const card = t.closest('[data-i]');
    const i = card ? Number(card.dataset.i) : -1;
    if (act === 'member') {
      const v = Number(t.value);
      cfg.members = t.checked ? list(cfg.members).concat(v) : list(cfg.members).filter((x) => x !== v);
    } else if (act === 'role') {
      if (t.value) cfg[t.dataset.role] = Number(t.value); else delete cfg[t.dataset.role];
    } else if (act === 'bot') {
      if (!custom) cfg.members = relay();
      (custom ? cfg.steps : cfg.members)[i].instance_id = Number(t.value) || null;
    } else if (act === 'name') {
      const old = cfg.steps[i].id, name = t.value.trim();
      if (!name || cfg.steps.some((s, j) => j !== i && s.id === name)) { t.value = old; return; }
      cfg.steps[i].id = name;
      cfg.steps.forEach((s) => { s.depends_on = list(s.depends_on).map((d) => (d === old ? name : d)); });
    } else if (act === 'dep') {
      const s = cfg.steps[i];
      s.depends_on = t.checked ? list(s.depends_on).concat(t.value) : list(s.depends_on).filter((d) => d !== t.value);
    } else return;
    save();
    if (act === 'name') draw(); else status();
  });

  $('sb-root').addEventListener('click', (e) => {
    const b = e.target.closest('button[data-sb]');
    if (!b) return;
    e.preventDefault();
    const custom = pick.value === 'custom';
    const i = b.closest('[data-i]') ? Number(b.closest('[data-i]').dataset.i) : -1;
    const all = custom ? (cfg.steps = steps()) : (cfg.members = relay());
    if (b.dataset.sb === 'add') {
      let n = all.length + 1;
      while (all.some((s) => s.id === 's' + n)) n++;
      all.push(custom ? { id: 's' + n, instance_id: null, depends_on: all.length ? [all[all.length - 1].id] : [] } : { instance_id: null });
    } else if (b.dataset.sb === 'del') {
      const gone = all.splice(i, 1)[0];
      if (custom) all.forEach((s) => { s.depends_on = list(s.depends_on).filter((d) => d !== gone.id); });
    } else if (b.dataset.sb === 'up') all.splice(i - 1, 0, all.splice(i, 1)[0]);
    save();
    draw();
  });

  pick.addEventListener('change', () => {
    if (readable) {
      stash[last] = cfg;
      if (stash[pick.value]) cfg = stash[pick.value]; else convert();
      save();
    }
    last = pick.value;
    draw();
  });
  box.addEventListener('input', () => { read(); draw(); });
  // dashboard.js / main.js: the form was emptied or a saved swarm was loaded into it
  document.addEventListener('abp:swarm-form', () => { stash = {}; last = pick.value; read(); draw(); });
  // ... and the list of bots was read again
  document.addEventListener('abp:swarm-bots', (e) => {
    const next = list(e.detail);
    if (loaded && JSON.stringify(next.map((b) => [b.id, b.name])) === JSON.stringify(bots.map((b) => [b.id, b.name]))) return;
    bots = next; loaded = true; draw();
  });
  window.ABPSwarm = { problem: () => (loaded ? problem() : '') };
  read();
  draw();
})(typeof window.api === 'function' ? window.api : (typeof api === 'function' ? api : null));
