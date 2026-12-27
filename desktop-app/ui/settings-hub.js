// Settings: every setting ABP has, on one page. A list of categories on the left, one category on the right. The cards that used
// to make up the Control Center are written in each app's own page with data-set="<category>" and are moved into that category
// when the page loads, with their ids and handlers; the Agentic Workspace defaults and the helper agent and sandbox form are
// drawn here. Settings that belong to a page of their own (a bot, a module) are linked under "Related pages". The search looks
// through all of it. Old links keep working: #setup, #wizard, #backends, #preferences, #config, #control and the older
// category names land on the matching one, and #settings/<category> opens one directly.
//
// This file is identical in the dashboard (bot/dashboard/static/) and the desktop app (desktop-app/ui/);
// tests/test_settings_hub.py fails if the two differ, if a link points at a page neither app has, or if a page that
// existed before Settings is missing from both the navigation and this index. It uses the page's own api() and draws
// into #settings-root. ABP.settingsIndex is the same table as data (used by the capability index and Agentic Workspace's palette).
// A search also shows matches from ABP's capability index (/api/capabilities) under "Elsewhere in ABP".
(function (api) {
  'use strict';
  if (typeof api !== 'function') return;
  const $ = (id) => document.getElementById(id);
  const E = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const errText = (e) => { let m = e && e.message ? e.message : String(e); try { m = JSON.parse(m).detail || m; } catch (_) { /* plain */ } return String(m); };
  const toast = (m, t) => { if (typeof window.showToast === 'function') window.showToast(m, t); };

  // Each item: [label, what it covers, target] - target is a page id, an element id ("card:<id>"), or an action ("do:<name>").
  const SECTIONS = [
    { id: 'workspace', title: 'Workspace', desc: 'What a new Agentic Workspace session starts with.',
      items: [['Agentic Workspace defaults', 'Default model, agent type, autonomy, cloud assist, worktrees, compaction, auto-archive', 'card:sh-localchat'],
        ['Sessions', 'Past conversations', 'sessions'],
        ['Meetings', 'Notes from recordings and transcripts, the model that writes them and who may read them', 'meetings']] },
    { id: 'sandbox', title: 'Sandbox & helper agent', desc: 'Where agents run when they change files or run commands, and the second agent that joins Factory runs. For any agent.',
      items: [['Helper agent and sandbox', 'Which agent helps in Factory runs, what it does, the sandbox and its internet access', 'card:sh-sandbox'],
        ['Conductor & push queue', 'Integration branches waiting for approval; nothing pushes without it', 'coordination'],
        ['Sandbox activity', 'What ABP has running, cells and limits', 'sns'],
        ['Swarms', 'Several bots on one goal', 'swarms'],
        ['Kanban', 'Task boards per bot', 'kanban'],
        ['Evals', 'Agent eval results', 'evals'],
        ['Traces', 'What each agent run did', 'traces']] },
    { id: 'agents', title: 'Agents & access', desc: 'How ABP\'s agent behaves, what needs your confirmation, and who may use the bots.',
      items: [['Emergency stop', 'Engage or release the agent emergency stop', 'do:estop'],
        ['ABP Agents', 'Agent settings, safety, tools, skills and sub-agents', 'agents'],
        ['Permissions & approvals', 'Approval rules, modes, MCP pins, taint', 'permissions'],
        ['Memory', 'What bots remember, the sources they may read, goals and tool rules', 'memory'],
        ['Skills', 'Skill packs, quarantine and drafts', 'skills'],
        ['Workflows', 'Steps you draw that bots carry out, their schedules and runs', 'workflows'],
        ['Automation', 'Hooks, agent settings and auto-manage', 'automation'],
        ['Routines', 'Saved tasks you can run and re-time', 'routines'],
        ['Bots', 'Bot instances, their platforms and agents', 'bots'],
        ['Platforms', 'Single-bot setup from older versions', 'platforms'],
        ['Remote Bot Chat', 'Talk to any connected bot (Chat with Bot)', 'chat'],
        ['Support Bot', 'The local assistant for server management', 'support-bot', 'support'],
        ['Training', 'Support Bot phrases and bot instructions', 'training'],
        ['User profiles', 'What the agent learned about people', 'profiles'],
        ['Vault', 'Logins the browser agent may use', 'vault']] },
    { id: 'backends', title: 'Models & backends', desc: 'Which backend answers, and the model each one uses. The Agentic Workspace needs no cloud backend.',
      items: [['Run setup again', 'The backend setup wizard: API keys, CLI paths, the Hermes gateway', 'do:wizard'],
        ['Models & providers', 'Providers, API keys and per-model toggles', 'models'],
        ['Model Router', 'Automatic routing between models, its learning and policy', 'router'],
        ['Capacity governor', 'When cloud models help: the current mode, pinning it by hand, probes and handoff packs', 'coordination'],
        ['Usage & limits', 'Model use, allowances, blocks and resets', 'usage'],
        ['Hermes Manager', 'The Hermes agent: gateway, sessions, config, backups', 'hermes-manager']] },
    { id: 'local-models', title: 'Local models', desc: 'The runtimes that run models on this computer.',
      items: [['Ollama', 'Turn the Ollama page, tools and models on or off', 'card:sh-ollama'],
        ['Modules (ModelMistress)', 'The local model hub: install, update, start, its models and settings', 'modules'],
        ['Local AI', 'Local models, server and fine-tuning', 'localai'],
        ['Local Models', 'Pull, load and create models through a connected Ollama (opt-in)', 'ollama'],
        ['Model Studio', 'Local models, fine-tuning and export through a connected Unsloth (opt-in)', 'unsloth'],
        ['Neural Lab', 'Design and train models', 'lab']] },
    { id: 'connections', title: 'Connections', desc: 'MCP servers, linked devices and remote access.',
      items: [['Mobile', 'Pair and manage devices', 'mobile'],
        ['Linked Servers', 'Other AgenticBotPlatform installs', 'servers'],
        ['Server Chat', 'Messages and files between devices', 'server-chat'],
        ['Tailscale', 'Tailnet, Serve and Funnel', 'tailscale'],
        ['SSH Toolkit', 'SSH connections', 'ssh-toolkit'],
        ['Browser', 'Link your real browser', 'browser'],
        ['TransferDaemon', 'Encrypted messages and files', 'transferdaemon']] },
    { id: 'data', title: 'Data & backups', desc: 'How long records are kept, and every way back to an earlier configuration.',
      items: [['Retention', 'How long records are kept, auto-vacuum', 'card:retention-vacuum-days'],
        ['Snapshots', 'Save and restore the whole configuration', 'card:snapshots-card'],
        ['Config history', 'Every config change and a way back', 'card:config-backups-card'],
        ['Database', 'Size, maintenance and queries', 'database'],
        ['Storage', 'File server, parity, backups', 'storage'],
        ['Files', 'Browse the server\'s files', 'files']] },
    { id: 'appearance', title: 'Appearance', desc: 'How ABP looks on this device, and its keyboard shortcuts.',
      items: [['Theme and colours', 'Light or dark, colour themes, your own colours, accent, scale, density, icon (this device only)', 'card:appearance-theme-seg'],
        ['Install as an app', 'ABP in its own window on this device, or on a phone, through the browser', 'card:pwa-card'],
        ['Keyboard shortcuts', 'Every shortcut, and changing them', 'do:shortcuts'],
        ['Customize UI', 'Describe a change, preview, apply', 'customize'],
        ['Studio', 'Change the UI, see it live', 'studio']] },
    { id: 'system', title: 'System', desc: 'The server itself: processes, updates, the environment file and logs.',
      items: [['Updates', 'Check for and install the latest version', 'updates'],
        ['Hot reload', 'Take in changed code without a restart', 'card:hotreload-card'],
        ['Environment', 'The .env file ABP reads', 'card:env-editor'],
        ['Resilience', 'Health checks and recovery', 'resilience'],
        ['Diagnostics', 'Crash reports, processes, support bundle', 'diagnostics'],
        ['Live Logs', 'Streaming tail', 'logs'],
        ['Connections & Telemetry', 'Health, latency and errors', 'telemetry'],
        ['Jobs', 'Queue, history and backends', 'jobs'],
        ['Power', 'Keep awake and wake machines', 'power']] },
  ];
  // Links from before (pages that became a category, and categories that were renamed). Nothing they pointed at was removed.
  const REDIRECTS = { setup: 'backends', wizard: 'backends', 'setup-wizard': 'backends', backends: 'backends', preferences: 'appearance', config: 'data', control: 'backends' };
  const RENAMED = { cloud: 'backends', agent: 'agents', factory: 'sandbox', safety: 'agents', platforms: 'agents', devices: 'connections', storage: 'data', updates: 'system', advanced: 'system' };

  const MODES = ['chat', 'build', 'plan', 'review'];
  const AUTONOMY = ['0 Locked', '1 Cautious', '2 Supervised', '3 Trusted', '4 Autonomous', '5 Sovereign'];
  let query = '';
  let lc = null;          // /api/local-chat/status (settings + hub)
  let models = [];        // chat models from the catalog
  let setup = null;       // /api/setup/status
  let elsewhere = [];     // capability-index matches for the current search
  let capTimer = null;

  window.ABP = window.ABP || {};
  window.ABP.settingsIndex = SECTIONS.map((s) => ({ id: s.id, title: s.title, desc: s.desc,
    items: s.items.map(([label, desc, target, alt]) => ({ label, desc, target, alt: alt || null })) }));

  let current = store('get') || 'workspace';
  function store(what, v) { try { return what === 'get' ? localStorage.getItem('sh-section') : localStorage.setItem('sh-section', v); } catch (_) { return null; } }
  const paint = (el, html) => { if (!el) return; if (window.ABP.paint) window.ABP.paint(el, html); else el.innerHTML = html; };

  const exists = (target) => {
    if (target.startsWith('do:')) return true;
    const id = target.startsWith('card:') ? target.slice(5) : target;
    return !!$(id);
  };
  function resolved([label, desc, target, alt]) {
    if (target === 'ollama' && lc && lc.ollama_enabled === false) return null;      // switched off: its page is not loaded
    const t = exists(target) ? target : alt && exists(alt) ? alt : '';
    return t ? { label, desc, t } : null;
  }
  // A page or an action a category points at. What the category shows itself (card:…) is not repeated as a link.
  function linkHtml(item) {
    const r = resolved(item);
    if (!r || r.t.startsWith('card:')) return '';
    return `<button type="button" class="sh-link" data-sh-go="${E(r.t)}"><b>${E(r.label)}</b><small>${E(r.desc)}</small></button>`;
  }
  function matches(sec, q) {
    if (!q) return true;
    const hay = (sec.title + ' ' + sec.desc + ' ' + sec.items.map((i) => i[0] + ' ' + i[1]).join(' ')).toLowerCase();
    return q.split(/\s+/).every((w) => hay.includes(w));
  }
  function itemMatches(item, q) { return !q || q.split(/\s+/).every((w) => (item[0] + ' ' + item[1]).toLowerCase().includes(w)); }

  function backendsExtra() {
    if (!setup) return '';
    const missing = (setup.missing || setup.required || []).length;
    return `<p class="sh-note">${setup.ready ? 'A backend is set up.' : 'No cloud backend is set up (optional: Agentic Workspace works without one).'}${missing && !setup.ready ? ' ' + E(missing) + ' required field(s) open.' : ''}</p>
<button type="button" class="btn" data-sh-go="do:wizard">Run setup again</button>`;
  }
  const field = (id, label, desc, control) => `<div class="settingrow"><div><label class="st" for="${id}">${E(label)}</label><div class="sd">${E(desc)}</div></div>${control}</div>`;
  const options = (vals, cur, fmt) => vals.map((v, n) => `<option value="${E(v)}"${String(cur) === String(v) ? ' selected' : ''}>${E(fmt ? fmt(v, n) : v)}</option>`).join('');
  function localChatForm() {
    const st = (lc && lc.settings) || {};
    const hub = (lc && lc.hub) || {};
    const hubLine = !lc ? 'Checking the model hub…' : !hub.up ? 'ModelMistress, the local model hub, is not running'
      : 'ModelMistress ' + (hub.version || '') + ' is running' + (hub.degraded ? ' (' + hub.degraded + ')' : '');      // field() escapes it
    return `<div class="card" id="sh-localchat"><h3>New sessions</h3><p class="cardnote">Saved as you change them. Sessions that are already open keep their own.</p>
${field('sh-lc-model', 'Default model', hubLine,
    `<select id="sh-lc-model" data-sh-key="default_model">${options(['', ...models.map((m) => m.id)], st.default_model || '', (v) => (v ? (models.find((m) => m.id === v) || {}).name || v : 'The loaded one, else the best coder'))}</select>`)}
${field('sh-lc-mode', 'Agent type', 'Chat talks, Build edits and runs, Plan asks for approval first, Review only reads', `<select id="sh-lc-mode" data-sh-key="default_mode">${options(MODES, st.default_mode || 'build', (v) => v[0].toUpperCase() + v.slice(1))}</select>`)}
${field('sh-lc-autonomy', 'Permissions', 'How much the agent may do before it asks. Destructive commands always ask', `<select id="sh-lc-autonomy" data-sh-key="default_autonomy" data-sh-int="1">${options([0, 1, 2, 3, 4, 5], st.default_autonomy == null ? 2 : st.default_autonomy, (v, n) => AUTONOMY[n])}</select>`)}
${field('sh-lc-cloud', 'Cloud help', 'Off keeps everything on this computer. Ask adds a button for one message at a time', `<select id="sh-lc-cloud" data-sh-key="cloud_assist">${options(['off', 'ask', 'auto'], st.cloud_assist || 'ask', (v) => ({ off: 'Off', ask: 'Ask me', auto: 'Automatic' }[v]))}</select>`)}
</div><div class="card"><h3>Code sessions</h3>
${field('sh-lc-wt', 'Worktrees', 'Give each code session its own copy of the project, so sessions never overwrite each other', `<select id="sh-lc-wt" data-sh-key="worktrees">${options(['auto', 'off'], st.worktrees || 'auto', (v) => (v === 'auto' ? 'One per code session' : 'Off'))}</select>`)}
${field('sh-lc-prefix', 'Branch prefix', 'Names the branches those copies work on', `<input type="text" id="sh-lc-prefix" data-sh-key="worktree_prefix" value="${E(st.worktree_prefix || 'chat')}">`)}
${field('sh-lc-root', 'Worktree folder', 'Where the copies are kept. Empty uses a short folder in ABP\'s own data', `<input type="text" id="sh-lc-root" data-sh-key="worktree_root" value="${E(st.worktree_root || '')}" placeholder="Default folder">`)}
</div><div class="card"><h3>Long sessions</h3>
${field('sh-lc-compact', 'Summarize older messages', 'When this much of the model\'s context is used', `<select id="sh-lc-compact" data-sh-key="compact_at" data-sh-num="1">${options([0.5, 0.6, 0.7, 0.8, 0.9, 0], st.compact_at == null ? 0.7 : st.compact_at, (v) => (Number(v) ? Math.round(v * 100) + '%' : 'Never'))}</select>`)}
${field('sh-lc-archive', 'Archive quiet sessions', 'They stay searchable and can be restored', `<select id="sh-lc-archive" data-sh-key="auto_archive_days" data-sh-int="1">${options([0, 7, 14, 30, 90], st.auto_archive_days || 0, (v) => (Number(v) ? 'After ' + v + ' days' : 'Never'))}</select>`)}
${field('sh-lc-next', 'Next-step box', 'A task list and one question under the agent\'s last reply', `<input type="checkbox" class="sw" id="sh-lc-next" data-sh-key="next_step_box" data-sh-bool="1"${st.next_step_box !== false ? ' checked' : ''}>`)}</div>`;
  }
  function ollamaCard() {
    return `<div class="card" id="sh-ollama">${field('sh-ollama-on', 'Ollama', 'Off hides its page, tools and models, and nothing uses it', `<input type="checkbox" class="sw" id="sh-ollama-on" data-sh-switch="ollama"${!lc || lc.ollama_enabled !== false ? ' checked' : ''}>`)}</div>`;
  }
  const OWN = {
    workspace: localChatForm,
    sandbox: () => `<div class="card" id="sh-sandbox">${window.ABP.agentAccess ? window.ABP.agentAccess.html() : ''}</div>`,
    backends: () => (setup ? `<div class="card">${backendsExtra()}</div>` : ''),
    'local-models': ollamaCard,
  };

  // ---- the page: the frame once, then only what changes ----------------------------------------------------------------
  function frame(root) {
    root.innerHTML = `<div class="sh"><aside class="sh-side"><input type="search" id="sh-search" aria-label="Search settings" placeholder="Search settings">
<nav class="sh-nav" aria-label="Settings categories">${SECTIONS.map((s) => `<a href="#settings/${E(s.id)}" data-sh-cat="${E(s.id)}">${E(s.title)}</a>`).join('')}</nav></aside>
<div class="sh-main"><div id="sh-results" class="hidden"></div>${SECTIONS.map((s) => `<div class="sh-pane hidden" id="settings-${E(s.id)}" data-sh-pane="${E(s.id)}"><h3 class="sh-title">${E(s.title)}</h3><p class="sh-desc">${E(s.desc)}</p>
<div class="sh-own"></div><div class="sh-cards"></div><div class="sh-related"></div></div>`).join('')}</div></div>`;
    document.querySelectorAll('#control [data-set]').forEach((card) => {
      const pane = root.querySelector(`[data-sh-pane="${card.dataset.set}"] .sh-cards`);
      if (pane) pane.appendChild(card);
    });
  }
  function render() {
    const root = $('settings-root');
    if (!root) return;
    if (!root.querySelector('.sh')) frame(root);
    const q = query.trim().toLowerCase();
    SECTIONS.forEach((s) => {
      const pane = $('settings-' + s.id);
      pane.classList.toggle('hidden', !!q || s.id !== current);
      if (OWN[s.id]) paint(pane.querySelector('.sh-own'), OWN[s.id]());
      const links = s.items.map(linkHtml).join('');
      paint(pane.querySelector('.sh-related'), links ? `<h4>Related pages</h4><div class="sh-links">${links}</div>` : '');
    });
    root.querySelectorAll('[data-sh-cat]').forEach((a) => {
      const on = !q && a.dataset.shCat === current;
      a.classList.toggle('on', on);
      if (on) a.setAttribute('aria-current', 'true'); else a.removeAttribute('aria-current');
    });
    $('sh-results').classList.toggle('hidden', !q);
    if (q) paint($('sh-results'), resultsHtml(q));
  }
  let hits = [];
  function resultsHtml(q) {
    const words = q.split(/\s+/);
    const has = (text) => words.every((w) => text.toLowerCase().includes(w));
    hits = [];
    const row = (label, desc, where, target) => { hits.push(target); return `<button type="button" class="sh-link" data-sh-hit="${hits.length - 1}"><b>${E(label)}</b><small>${E(desc)}</small><em>${E(where)}</em></button>`; };
    const out = SECTIONS.map((s) => {
      const seen = new Set();
      const own = [...$('settings-' + s.id).querySelectorAll('.st, .card h3, .opt b')].map((el) => {
        const line = el.closest('.settingrow, .opt, .card');
        const label = el.textContent.trim();
        const about = line && line.classList.contains('card') ? (line.querySelector('.cardnote') || { textContent: '' }).textContent : line ? line.textContent : '';
        if (!label || seen.has(label) || !has(label + ' ' + about)) return '';
        seen.add(label);
        const d = line && line.querySelector('.sd, small, .cardnote');
        return row(label, d ? d.textContent.trim().slice(0, 140) : '', s.title, line || el);
      }).join('');
      const pages = s.items.filter((i) => itemMatches(i, q) || (matches({ title: s.title, desc: '', items: [] }, q))).map((i) => {
        const r = resolved(i);
        return r && !seen.has(r.label) ? row(r.label, r.desc, s.title, r.t) : '';
      }).join('');
      return own + pages;
    }).join('');
    const more = elsewhere.map((c) => {
      const go = c.where.startsWith('#') ? c.where.slice(1) : c.where.startsWith('action:') ? 'do:action:' + c.where.slice(7) : c.where.startsWith('settings/') ? 'do:section:' + c.where.slice(9) : '';
      return go ? row(c.label, c.desc, c.kind, go) : '';
    }).join('');
    return `<h3 class="sh-title">Results</h3><div class="sh-links sh-found">${out || '<p class="cardnote">No setting matches. Try fewer words.</p>'}</div>${more ? `<h4>Elsewhere in ABP</h4><div class="sh-links sh-found">${more}</div>` : ''}`;
  }

  function flash(el) {
    if (!el) return;
    window.ABP.goTo(el);
    el.classList.remove('sh-flash');
    void el.offsetWidth;
    el.classList.add('sh-flash');
  }
  function go(target) {
    if (typeof target !== 'string') { flash(target); return; }
    if (target === 'do:wizard') { const b = $('btn-open-wizard'); if (b) b.click(); else toast('The setup wizard is not in this app.', 'error'); return; }
    if (target === 'do:shortcuts') { if (window.abpShortcuts) window.abpShortcuts.openHelp(); return; }
    if (target === 'do:estop') { if (window.abpActions) window.abpActions.run('estop.agent'); return; }
    if (target.startsWith('do:action:')) { if (window.abpActions) window.abpActions.run(target.slice(10)); return; }
    if (target.startsWith('do:section:')) { openSection(target.slice(11)); return; }
    if (target.startsWith('card:')) { const el = $(target.slice(5)); flash(el && (el.closest('.card') || el)); return; }
    const link = document.querySelector(`nav.sidenav a[href="#${target}"]`);
    if (link) link.click(); else flash($(target));
  }
  const known = (id) => (RENAMED[id] || id);
  function select(id) {                    // which category shows; the address is showPage's business
    id = known(id);
    if (!SECTIONS.some((s) => s.id === id)) return;
    current = id;
    store('set', id);
    query = '';
    const box = $('sh-search');
    if (box) box.value = '';
    render();
  }
  function openSection(id) { window.ABP.showPage('settings/' + known(id)); }
  // #control, #setup, … open the category their settings are in now
  const before = window.ABP.pageRedirect;
  window.ABP.pageRedirect = (id) => {
    if (Object.prototype.hasOwnProperty.call(REDIRECTS, id)) return 'settings/' + REDIRECTS[id];
    if (id.startsWith('settings/') && RENAMED[id.slice(9)]) return 'settings/' + RENAMED[id.slice(9)];
    return before ? before(id) : id;
  };
  window.ABP.subPage = window.ABP.subPage || {};
  window.ABP.subPage.settings = (sub) => { if (sub) select(sub); };
  window.ABP.reveal = window.ABP.reveal || {};
  window.ABP.reveal.settings = (target) => { const p = target.closest('[data-sh-pane]'); if (p) select(p.dataset.shPane); };

  async function load() {
    const [a, b, c] = await Promise.all([api('/api/local-chat/status').catch(() => null), (window.__abpSetupStatus ? Promise.resolve(window.__abpSetupStatus) : api('/api/setup/status').catch(() => null)),
      api('/api/local-chat/models').catch(() => null)]);
    lc = a; setup = b;
    models = ((c && c.models) || []).filter((m) => m.kind === 'chat');
    render();
  }

  function init() {
    const root = $('settings-root');
    if (!root) return;
    render();
    root.addEventListener('input', (ev) => {
      if (ev.target.id !== 'sh-search') return;
      query = ev.target.value;
      render();
      clearTimeout(capTimer);
      const q = query.trim();
      if (q.length < 2) { elsewhere = []; return; }
      capTimer = setTimeout(() => {
        api('/api/capabilities?limit=8&kind=page&kind=action&kind=command&kind=tool&kind=module&q=' + encodeURIComponent(q))
          .then((d) => { if (query.trim() === q) { elsewhere = d.results || []; render(); } }, () => {});
      }, 250);
    });
    root.addEventListener('click', (ev) => {
      const hit = ev.target.closest('[data-sh-hit]');
      if (hit) { go(hits[Number(hit.dataset.shHit)]); return; }
      const t = ev.target.closest('[data-sh-go]');
      if (t) { ev.preventDefault(); go(t.dataset.shGo); return; }
      const cat = ev.target.closest('[data-sh-cat]');
      if (cat) { ev.preventDefault(); openSection(cat.dataset.shCat); }
    });
    root.addEventListener('change', async (ev) => {
      const t = ev.target;
      if (t.dataset && t.dataset.shSwitch === 'ollama') {
        // the setting (ollama.enabled: what a restart loads) and the running unit (its page, routes and tools) together
        const on = t.checked;
        try {
          await api('/api/config/set', { method: 'POST', body: JSON.stringify({ path: ['ollama', 'enabled'], value: on }) });
          let why = '';                      // saved is not the same as done: the running part can refuse
          await api('/api/runtime/units/ollama/' + (on ? 'load' : 'unload'), { method: 'POST', body: '{}' }).catch((e) => { why = errText(e); });
          if (why) toast('Saved, but it only takes effect when ABP restarts: ' + why, 'error');
          else toast(on ? 'Ollama is on.' : 'Ollama is off: hidden and never used.');
        } catch (e) { toast(errText(e), 'error'); }
        load();
        return;
      }
      if (!t.dataset || !t.dataset.shKey) return;
      const value = t.dataset.shInt || t.dataset.shNum ? Number(t.value) : t.dataset.shBool ? t.checked : t.value.trim();
      try {
        await api('/api/config/set', { method: 'POST', body: JSON.stringify({ path: ['local_chat', t.dataset.shKey], value }) });
        toast('Saved.');
      } catch (e) { toast(errText(e), 'error'); }
      load();
    });
    if (window.ABP.agentAccess) { window.ABP.agentAccess.onChange(render); }
    const sec = root.closest('section') || root;
    if ('IntersectionObserver' in window) new IntersectionObserver((es) => { if (es.some((e) => e.isIntersecting)) { load(); if (window.ABP.agentAccess) window.ABP.agentAccess.load(); } }).observe(sec);   // fresh each time it comes into view
    else load();
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})(typeof api === 'function' ? api : null);
