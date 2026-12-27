// Agentic Workspace: ABP's first screen. A chat with local models on the ModelMistress hub, with ABP's own agent
// (bot/localchat, /api/local-chat). Sessions on the left with the hub's state under them, the conversation in the middle, and
// what the next message uses (agent type, model, folder, permissions, the Factory's helper agent and sandbox) under the box it
// is typed in, each opening a small panel that explains the choices. Session, Factory and Create details are on the right.
// Everything is drawn with ABP.paint, so a refresh never closes an open menu or loses what is being typed. The model picker shows every model the hub can run with each figure labelled by where it
// came from (measured, planned, metadata, estimated). Replies stream from /api/ws (chat_stream frames for chat_id
// "localchat:<sid>"); a tool that needs a person arrives as a local_chat_approval frame and is decided inline.
// Sessions (S2): the sidebar groups them (Pinned, Needs you, Working now, user groups, Today, Earlier, Archived) with a
// status dot, unread, model / workspace / branch chips, filters and a right-click menu; each pane has a session header with
// its worktree (branch, ahead / behind, changed files) and Diff / Sync / Commit / Merge (through the push queue) / Keep /
// Discard; a turn that changed files can be undone; a message sent while it works steers it or waits in the queue; two
// sessions can sit side by side (split view); the browser notifies when a session needs you or finishes out of sight.
// Linked sessions (S3): Fork, New task and Hand off from a session's menu; children are listed under their parent (and in
// its header), a child's turn end lands in the parent as a note with an Open button, and Factory workers are read-only.
// Agent and Factory (P4): Factory mode turns a goal into a conductor plan with a Run button (confined workers; the first
// run in a repository asks), the result's push-queue entry can be approved from the chat (approving never pushes), cloud
// assist adds "Ask the cloud" for one message, and the right panel shows the context meter, tokens (local / cloud), the
// agent's autonomy and tools, the session's Factory board, the manager's digest and escalations, and WatchDog incidents.
// Long sessions (S4): the agent's task list and next-step question show under its last reply (answer buttons send the
// answer), compactions and chapters are visible dividers (Chapters jumps to one), and Compact / Export are one click.
// The `/` palette (P5) also searches ABP's capability index (/api/capabilities): pages, settings, actions, tools.
//
// This file and local-chat.css are identical in the dashboard (bot/dashboard/static/) and the desktop app
// (desktop-app/ui/); tests/test_local_chat_ui.py fails if they differ. It uses the page's own api() and draws into #lc-root.
// The page forwards every socket frame as a window "abp:ws-frame" event; nothing here opens a socket of its own.
(function (api) {
  'use strict';
  if (typeof api !== 'function') return;
  const $ = (id) => document.getElementById(id);
  const E = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  const errText = (e) => {
    if (e && e.name === 'AbortError' || /signal is aborted|aborted without reason/i.test(String(e && e.message))) return 'The ABP server took too long to answer. Try again in a moment.';
    let m = e && e.message ? e.message : (e && typeof e === 'object' ? (e.detail || e.error || JSON.stringify(e)) : String(e));
    try { m = JSON.parse(m).detail || m; } catch (_) { /* plain text */ }
    if (m && typeof m === 'object') m = m.error || m.message || JSON.stringify(m);   // a detail object ({error, code})
    return String(m);
  };
  const toast = (m, t) => { if (typeof window.showToast === 'function') window.showToast(m, t); };
  const post = (path, body) => api(path, { method: 'POST', body: JSON.stringify(body || {}) });
  const patch = (path, body) => api(path, { method: 'PATCH', body: JSON.stringify(body || {}) });
  const store = { get(k) { try { return localStorage.getItem('lc-' + k); } catch (_) { return null; } }, set(k, v) { try { localStorage.setItem('lc-' + k, v); } catch (_) { /* private mode */ } } };

  const MODES = [['chat', 'Chat', 'Talk with every tool on hand: skills, memory, search, web, generation (edits ask first)'], ['build', 'Build', 'The agent edits and runs commands; edits ask as usual'],
    ['plan', 'Plan', 'Proposes a plan for your approval first'], ['review', 'Review', 'Reads only'],
    ['factory', 'Factory', 'A goal becomes a conductor plan; confined workers run it only when you press Run']];
  const AUTONOMY = [['Locked', 'Asks before everything, even reading.'], ['Cautious', 'Reads on its own. Asks before every edit and command.'],
    ['Supervised', 'Follows each tool\'s own approval setting: edits ask first.'], ['Trusted', 'Edits files in the project folder. Asks before commands.'],
    ['Autonomous', 'Edits, builds and runs tests. Asks before other commands.'], ['Sovereign', 'Edits and runs any single command without asking.']];
  const CLOUD = [['off', 'Off', 'Only local models. Nothing leaves this computer.'], ['ask', 'Ask me', 'A button sends one message to a cloud model when you want it.'],
    ['auto', 'Automatic', 'ABP uses a cloud model when the local one is not enough and capacity allows.']];
  const ICON = {
    chat: '<path d="M21 12a8 8 0 0 1-8 8H4l2-3.2A8 8 0 1 1 21 12z"/>', build: '<path d="M14.5 6.5a4 4 0 0 0-5.3 4.9L4 16.6 7.4 20l5.2-5.2a4 4 0 0 0 4.9-5.3L15 12l-3-3z"/>',
    plan: '<path d="M9 6h11M9 12h11M9 18h11M4 6h.01M4 12h.01M4 18h.01"/>', review: '<path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z"/><circle cx="12" cy="12" r="2.8"/>',
    factory: '<path d="M3 20V10l6 4v-4l6 4V5h6v15z"/><path d="M8 17h.01M12 17h.01M16 17h.01"/>', model: '<path d="M12 3l8 4.5v9L12 21l-8-4.5v-9z"/><path d="M4 7.5l8 4.5 8-4.5M12 12v9"/>',
    folder: '<path d="M3 7a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/>', shield: '<path d="M12 3l7 3v5c0 4.5-3 8-7 10-4-2-7-5.5-7-10V6z"/>',
    people: '<circle cx="9" cy="8" r="3.2"/><path d="M3 20c0-3.5 2.7-6 6-6s6 2.5 6 6M16 5.2a3.2 3.2 0 0 1 0 5.8M17.5 14.3c2.1.7 3.5 2.8 3.5 5.7"/>', more: '<path stroke-width="3.2" d="M5 12h.01M12 12h.01M19 12h.01"/>',
    cloud: '<path d="M7 18.5a4.5 4.5 0 0 1-.4-9 5.5 5.5 0 0 1 10.6 1.1A4 4 0 0 1 17.5 18.5z"/>',
    panel: '<rect x="3.5" y="4.5" width="17" height="15" rx="2"/><path d="M14.5 4.5v15"/>', side: '<rect x="3.5" y="4.5" width="17" height="15" rx="2"/><path d="M9.5 4.5v15"/>', close: '<path d="M6 6l12 12M18 6L6 18"/>',
    plus: '<path d="M12 5v14M5 12h14"/>', filter: '<path d="M4 6h16M7 12h10M10 18h4"/>', send: '<path d="M12 19V5M6 11l6-6 6 6"/>', stop: '<rect x="7" y="7" width="10" height="10" rx="1.5"/>', book: '<path d="M6 4h12v16l-6-4-6 4z"/>',
  };
  const ico = (n) => `<svg class="ico" viewBox="0 0 24 24" aria-hidden="true">${ICON[n]}</svg>`;
  const folderName = (w) => String(w || '').split(/[\\/]/).filter(Boolean).pop() || '';
  const GROUP_LABEL = { loaded: 'Loaded', gpu: 'Fits on the GPU', cpu: 'Runs on the CPU (slow)', too_big: 'Too big for this machine', other: 'Other (not planned by the hub)', cloud: 'Cloud (Grok, xAI)', misty: 'Misty, ModelMistress\'s own agent' };
  const SOURCE_LABEL = { measured: 'measured', estimated: 'estimated', rough_estimate: 'rough estimate', planned: 'planned', metadata: 'metadata', unknown: 'unknown' };
  const RUNS_ON = { gpu: 'GPU', cpu: 'CPU', none: 'does not fit', unknown: 'unknown', cloud: 'xAI cloud', auto: 'picked per question' };
  const STATUS_LABEL = { working: 'working', needs_you: 'needs you', idle: 'idle', error: 'error', done: 'done' };
  const SLASH = [['/new', 'Start a new session'], ['/model', 'Open the model picker'], ['/misty [question]', 'Ask Misty one question; without one, use her for this session'], ['/mode chat|build|plan|review|factory', 'Switch the agent type'],
    ['/autonomy 0-5', 'Set autonomy'], ['/cloud off|ask|auto', 'Set cloud assist'], ['/export', 'Download this session as Markdown'],
    ['/settings', 'Open the settings']];

  // ---- state ---------------------------------------------------------------------------------------------------------
  const S = {
    sessions: [], groups: [], query: '', showArchived: false, filter: { status: '', model: '', workspace: '' },
    collapsed: (() => { try { return JSON.parse(store.get('collapsed') || '{}'); } catch (_) { return {}; } })(),
    catalog: null, catalogErr: '', status: null, setup: null,
    panes: [],                // [{sid, session, messages, running, draft:{text, tools}, approvals, err, el}]
    active: 0, pickerFor: -1, rightOpen: store.get('right') === '1', rightTab: store.get('right-tab') || 'session', pop: null, filtersOpen: false, visible: false, timer: null,
    defaults: { mode: 'build', autonomy: 2, cloud_assist: 'ask', workspace: store.get('workspace') || '' },
  };
  const ABP = window.ABP = window.ABP || {};
  const paint = (el, html) => { if (ABP.paint) ABP.paint(el, html); else el.innerHTML = html; };

  // ---- markdown (everything escaped first; only a fixed set of tags is produced) --------------------------------------
  function inline(s) {
    return E(s)
      .replace(/`([^`]+)`/g, '<code>$1</code>')
      .replace(/\*\*([^*]+)\*\*/g, '<b>$1</b>')
      .replace(/(^|[^*])\*([^*\s][^*]*)\*/g, '$1<i>$2</i>')
      .replace(/\[([^\]]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
  }
  function blocks(text) {
    const out = [];
    let list = null;
    let para = [];
    const flushPara = () => { if (para.length) { out.push('<p>' + para.map(inline).join('<br>') + '</p>'); para = []; } };
    const flushList = () => { if (list) { out.push(`<${list.tag}>${list.items.map((i) => '<li>' + inline(i) + '</li>').join('')}</${list.tag}>`); list = null; } };
    String(text).split('\n').forEach((line) => {
      let m;
      if (!line.trim()) { flushPara(); flushList(); return; }
      if ((m = line.match(/^(#{1,4})\s+(.*)$/))) { flushPara(); flushList(); out.push(`<h${m[1].length + 2}>${inline(m[2])}</h${m[1].length + 2}>`); return; }
      if ((m = line.match(/^\s*[-*]\s+(.*)$/)) || (m = line.match(/^\s*\d+[.)]\s+(.*)$/))) {
        flushPara();
        const tag = /^\s*\d/.test(line) ? 'ol' : 'ul';
        if (!list || list.tag !== tag) { flushList(); list = { tag, items: [] }; }
        list.items.push(m[1]);
        return;
      }
      if ((m = line.match(/^>\s?(.*)$/))) { flushPara(); flushList(); out.push('<blockquote>' + inline(m[1]) + '</blockquote>'); return; }
      flushList();
      para.push(line);
    });
    flushPara(); flushList();
    return out.join('');
  }
  function md(src) {
    return String(src || '').split('```').map((part, i) => {
      if (!(i % 2)) return blocks(part);
      const nl = part.indexOf('\n');
      const lang = nl >= 0 ? part.slice(0, nl).trim() : '';
      const code = (nl >= 0 ? part.slice(nl + 1) : part).replace(/\n$/, '');
      return `<div class="lc-code"><div class="lc-code-bar"><span>${E(lang || 'code')}</span><button type="button" class="lc-mini" data-lc="copy-code" aria-label="Copy this code">Copy</button></div><pre><code>${E(code)}</code></pre></div>`;
    }).join('');
  }
  ABP.localChatMarkdown = md;     // for the tests and for other panels that want the same rendering

  // ---- helpers -------------------------------------------------------------------------------------------------------
  const pane = (i) => S.panes[i == null ? S.active : i];
  const modelRow = (id) => ((S.catalog && S.catalog.models) || []).find((r) => r.id === id) || null;
  const shortModel = (id) => { const r = modelRow(id); if (!r && String(id || '').startsWith('misty/')) return id === 'misty/auto' ? 'Misty' : `Misty (${id.slice(6)})`; const s = String((r && r.name) || id || ''); return s.split(':').pop().split('/').pop(); };
  const fmtTps = (v) => (v ? (v >= 10 ? Math.round(v) : v.toFixed(1)) + ' tok/s' : '');
  const gb = (mib) => (mib ? (mib / 1024).toFixed(1) + ' GB' : '?');
  const badge = (src) => `<span class="lc-src lc-src-${E(src || 'unknown')}" title="Where this figure came from">${E(SOURCE_LABEL[src] || src || 'unknown')}</span>`;
  const when = (t) => { if (!t) return ''; const d = new Date(t * 1000); const today = new Date(); return d.toDateString() === today.toDateString() ? d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : d.toLocaleDateString(); };

  function download(name, text, type) {
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([text], { type: type || 'text/plain' }));
    a.download = name;
    document.body.appendChild(a);
    a.click();
    setTimeout(() => { URL.revokeObjectURL(a.href); a.remove(); }, 1000);
  }
  function asMarkdown(p) {
    const s = p.session || {};
    const lines = [`# ${s.title || 'Agentic Workspace session'}`, '', `Model: ${s.model || '-'} · mode: ${s.mode || '-'} · workspace: ${s.workspace || '-'}`, ''];
    p.messages.forEach((m) => { lines.push(`## ${m.role}${m.model && m.role === 'assistant' ? ' (' + shortModel(m.model) + ')' : ''}`, '', m.text, ''); });
    return lines.join('\n');
  }

  // ---- loading -------------------------------------------------------------------------------------------------------
  async function loadSessions() {
    try {
      const q = (S.query ? '&q=' + encodeURIComponent(S.query) : '')
        + (S.filter.source ? '&limit=500&source=' + encodeURIComponent(S.filter.source === 'here' ? '' : S.filter.source) : '');
      const [d, g] = await Promise.all([api('/api/local-chat/sessions?archived=' + (S.showArchived ? 'true' : 'false') + q),
        api('/api/local-chat/groups').catch(() => ({ groups: [] }))]);
      S.sessions = d.sessions || [];
      S.groups = g.groups || [];
    } catch (e) { S.sessions = []; S.sessionsErr = errText(e); }
    renderSide();
  }
  async function loadWorktree(i) {
    const p = pane(i);
    if (!p || !p.sid) return;
    const sid = p.sid;
    try {
      const [w, c, q] = await Promise.all([api('/api/local-chat/sessions/' + encodeURIComponent(sid) + '/worktree').catch((e) => ({ worktree: null, err: errText(e) })),
        api('/api/local-chat/sessions/' + encodeURIComponent(sid) + '/checkpoints').catch(() => ({ checkpoints: [] })),
        api('/api/local-chat/sessions/' + encodeURIComponent(sid) + '/queued').catch(() => ({ queued: [] }))]);
      if (p.sid !== sid) return;
      p.wt = w.worktree; p.wtErr = w.err || '';
      p.checkpoints = c.checkpoints || [];
      p.queued = q.queued || [];
      p.children = (await api('/api/local-chat/sessions/' + encodeURIComponent(sid) + '/children').catch(() => ({ children: [] }))).children || [];
      const [ctx, fb] = await Promise.all([api('/api/local-chat/sessions/' + encodeURIComponent(sid) + '/context').catch(() => null),
        api('/api/local-chat/sessions/' + encodeURIComponent(sid) + '/factory').catch(() => null)]);
      p.ctx = ctx; p.factory = fb;
      loadSide();
    } catch (_) { /* the header just stays as it was */ }
    renderHead(i); renderMsgs(i); renderComposerState(i); renderRight(i);
  }
  async function loadSide() {                // the manager's digest and escalations, WatchDog incidents (shared by every pane)
    if (S.sideAt && Date.now() - S.sideAt < 30000) return;
    S.sideAt = Date.now();
    const [dg, es, rb, ci] = await Promise.all([api('/api/manager/digest?text=true').catch(() => null), api('/api/manager/escalations?limit=5').catch(() => null),
      api('/api/redblue/summary?limit=3').catch(() => null), api('/api/manager/checkin').catch(() => null)]);
    const [kn, bc] = await Promise.all([api('/api/conductor/knowledge').catch(() => null), api('/api/conductor/buildcache').catch(() => null)]);
    S.side = { digest: dg, escalations: es, watchdog: rb, checkin: ci, knowledge: kn, buildcache: bc };
    S.panes.forEach((_, n) => renderRight(n));
  }
  function markRead(i) {
    const p = pane(i);
    if (!p || !p.sid || document.hidden) return;
    const row = S.sessions.find((r) => r.id === p.sid);
    if (row && !row.unread && !(p.session && p.session.unread)) return;
    if (row) row.unread = false;
    post('/api/local-chat/sessions/' + encodeURIComponent(p.sid) + '/read').then(() => renderSide()).catch(() => {});
  }
  async function loadCatalog(refresh) {
    try {
      S.catalog = await api('/api/local-chat/models' + (refresh ? '?refresh=true' : ''));
      S.catalogErr = S.catalog.error || '';
    } catch (e) { S.catalogErr = errText(e); }
    S.panes.forEach((p, i) => { renderTop(i); renderRight(i); if (!p.sid) renderMsgs(i); });
    if (S.pickerFor >= 0) renderPicker();
    renderStatus();
  }
  async function loadStatus() {
    try { S.status = await api('/api/local-chat/status'); } catch (e) { S.status = { error: errText(e) }; }
    if (S.status && S.status.settings && !S.defaultsLoaded) {
      const st = S.status.settings;
      S.defaults = { ...S.defaults, mode: st.default_mode || 'build', autonomy: st.default_autonomy == null ? 2 : st.default_autonomy, cloud_assist: st.cloud_assist || 'ask' };
      S.defaultsLoaded = true;
      S.panes.forEach((p, i) => { if (!p.sid) renderTop(i); });
    }
    S.panes.forEach((p, i) => { if (!p.sid) renderMsgs(i); });       // the empty state says when the hub is down
    renderStatus();
  }
  async function setCheckins(change) {
    try {
      const ci = await api('/api/manager/checkin/settings', { method: 'PUT', body: JSON.stringify(change) });
      S.side = { ...(S.side || {}), checkin: ci };
      toast('enabled' in change ? `Claude check-ins ${ci.enabled ? 'on' : 'off'}.` : `Check-ins every ${Math.round(ci.interval_s / 60)} min.`);
    } catch (e) { toast(errText(e), 'error'); }
    S.panes.forEach((_, n) => renderRight(n));
  }
  const KNOW = { enabled: 'Record lessons', for_planner: 'Give the planner earlier runs', for_workers: 'Give workers outcomes of similar tasks',
    owner_rules: 'Owner rules to the planner', to_memoryfabric: 'Mirror into the memory fabric', project_km: 'Project knowledge module' };
  const KNOW_TIP = { enabled: 'Each accepted, rejected, stuck or escalated task becomes a lesson.', for_planner: 'Similar earlier plans, their outcomes and the review rules that keep failing go into planning.',
    for_workers: 'A worker prompt gets earlier outcomes of tasks on the same files or with a similar title.', owner_rules: 'Standing rules from the memory fabric go into planning.',
    to_memoryfabric: 'Lessons also go into the memory fabric knowledge base, so the memory graph links them.',
    project_km: 'The repo as an mmkm/1 knowledge module (conventions, module contracts, review findings): the relevant part goes into each prompt.' };
  async function setKnowledge(change) {         // LF7: what the Factory learns from earlier runs, each part on/off
    try {
      const kn = await api('/api/conductor/knowledge/settings', { method: 'PUT', body: JSON.stringify(change) });
      S.side = { ...(S.side || {}), knowledge: kn };
      const [k, v] = Object.entries(change)[0];
      toast(`Factory knowledge: ${KNOW[k] || k} ${v ? 'on' : 'off'} for the next run.`);
    } catch (e) { toast(errText(e), 'error'); }
    S.panes.forEach((_, n) => renderRight(n));
  }
  const BCACHE = { tests: 'Reuse passing test files', wheels: 'Cache wheels', venvs: 'Cached venvs for workers', cargo: 'Cache cargo/maturin builds' };
  const BCACHE_TIP = { tests: 'A test file whose content key (the file, everything it imports, the environment) already passed is not run again. A deploy always runs the whole suite.',
    wheels: 'Wheels built for a lock file are kept in CacheIt and reused instead of rebuilt.', venvs: 'A repository without its own .venv gets one venv per set of requirements, built once and shared by its workers. Installs the requirements of the repository.',
    cargo: 'A Rust crate gets one target folder per exact content, so an unchanged crate is not rebuilt.' };
  async function setBuildCache(change) {        // LF8: build and test caches, each part on/off
    try {
      const bc = await api('/api/conductor/buildcache/settings', { method: 'PUT', body: JSON.stringify(change) });
      S.side = { ...(S.side || {}), buildcache: bc };
      const [k, v] = Object.entries(change)[0];
      toast(`Factory caches: ${BCACHE[k] || k} ${v ? 'on' : 'off'}.`);
    } catch (e) { toast(errText(e), 'error'); }
    S.panes.forEach((_, n) => renderRight(n));
  }
  async function loadSetup() {
    try { S.setup = await api('/api/setup/status'); } catch (_) { S.setup = null; }
    renderHint();
  }
  async function openSession(sid, i) {
    const p = pane(i);
    if (!p) return;
    p.fresh = true; p.sid = sid; p.session = null; p.messages = []; p.draft = null; p.approvals = []; p.err = ''; p.wt = null; p.checkpoints = []; p.queued = [];
    if (sid) store.set('last', sid);
    renderPane(i == null ? S.active : i);
    if (!sid) return;
    try {
      const d = await api('/api/local-chat/sessions/' + encodeURIComponent(sid));
      if (p.sid !== sid) return;
      p.session = d.session; p.messages = d.messages || []; p.running = !!d.running;
      if (p.running && !p.draft) p.draft = { text: '', tools: [] };
    } catch (e) { p.err = errText(e); }
    renderPane(i == null ? S.active : i);
    renderSide();
    loadWorktree(i == null ? S.active : i);
    markRead(i == null ? S.active : i);
  }
  async function refreshMessages(i) {
    const p = pane(i);
    if (!p || !p.sid) return;
    // the last message the server stored: a pending one shown before the server answered has a made-up id (n + 0.5)
    const real = p.messages.filter((m) => !m.pending && Number.isInteger(m.id));
    const last = real.length ? real[real.length - 1].id : 0;
    try {
      const d = await api('/api/local-chat/sessions/' + encodeURIComponent(p.sid) + '?after=' + last);
      p.session = d.session;
      if ((d.messages || []).length) p.messages = p.messages.concat(d.messages);
      const was = p.running;
      p.running = !!d.running;
      if (was && !p.running) { p.draft = null; loadWorktree(i); markRead(i); }
    } catch (e) { p.err = errText(e); }
    renderMsgs(i); renderTop(i); renderRight(i); renderComposerState(i);
  }

  // ---- changing a session --------------------------------------------------------------------------------------------
  async function setField(i, field, value) {
    const p = pane(i);
    if (!p.sid) {
      S.defaults[field] = value;
      if (field === 'workspace') store.set('workspace', value);
      renderTop(i);
      return;
    }
    try {
      p.session = await patch('/api/local-chat/sessions/' + encodeURIComponent(p.sid), { [field]: value });
      if (field === 'workspace') store.set('workspace', value);
    } catch (e) { toast(errText(e), 'error'); }
    renderTop(i); renderRight(i);
    if (field === 'title' || field === 'pinned' || field === 'archived' || field === 'model') loadSessions();
  }
  async function newSession(i) {
    await openSession('', i);
    const el = pane(i) && pane(i).el && pane(i).el.querySelector('.lc-input');
    if (el) el.focus();
  }
  async function ensureSession(i, firstText) {
    const p = pane(i);
    if (p.sid) return p.sid;
    const d = S.defaults;
    const title = String(firstText || '').split(/\s+/).join(' ').slice(0, 60);     // also names the worktree's branch
    const s = await post('/api/local-chat/sessions', { title, model: d.model || '', mode: d.mode, autonomy: d.autonomy, cloud_assist: d.cloud_assist, workspace: d.workspace || '' });
    p.sid = s.id; p.session = s; p.messages = [];
    store.set('last', s.id);
    loadSessions();
    loadWorktree(i);
    return s.id;
  }

  // ---- sending -------------------------------------------------------------------------------------------------------
  function slash(i, text) {
    const [cmd, arg] = text.trim().split(/\s+/, 2);
    const p = pane(i);
    if (cmd === '/new') { newSession(i); return true; }
    if (cmd === '/model') { openPicker(i); return true; }
    if (cmd === '/misty' && !arg) { useMisty(i); return true; }
    if (cmd === '/mode' && MODES.some((m) => m[0] === arg)) { setField(i, 'mode', arg); return true; }
    if (cmd === '/autonomy' && /^[0-5]$/.test(arg || '')) { setField(i, 'autonomy', Number(arg)); return true; }
    if (cmd === '/cloud' && CLOUD.some((c) => c[0] === arg)) { setField(i, 'cloud_assist', arg); return true; }
    if (cmd === '/export') { if (p.sid) download((p.session.title || 'session').replace(/[^\w.-]+/g, '_') + '.md', asMarkdown(p), 'text/markdown'); return true; }
    if (cmd === '/settings') { const a = document.querySelector('nav.sidenav a[href="#settings"]') || document.querySelector('nav.sidenav a[href="#control"]'); if (a) a.click(); return true; }
    return false;
  }
  async function useModel(i, id) {
    S.defaults.model = id;
    if (pane(i) && pane(i).sid) await setField(i, 'model', id); else renderTop(i);
    renderRight(i);
  }
  async function useMisty(i) {
    if (!S.catalog) await loadCatalog(false);
    const row = modelRow('misty/auto');
    if (!row || row.runs_on === 'none') { toast(row ? row.warnings.join(' ') : 'Misty is not available: ModelMistress is not running, or it is a version without her.', 'error'); return; }
    await useModel(i, 'misty/auto');
    toast('This session now talks to Misty. /model switches back.');
  }
  async function send(i, textArg, cloud, misty) {
    const p = pane(i);
    const box = p.el.querySelector('.lc-input');
    let text = (textArg != null ? textArg : box.value).trim();
    if (!text) return;
    const toMisty = textArg == null && !cloud ? /^\/misty\s+([\s\S]+)$/.exec(text) : null;
    if (toMisty && p.running) { toast('This session is still answering. Ask Misty when it is done.', 'error'); return; }
    if (toMisty) text = toMisty[1].trim();
    else if (text.startsWith('/') && textArg == null && slash(i, text)) { box.value = ''; hideSlash(i); return; }
    if (p.running) { steer(i, text, 'steer'); return; }
    p.err = '';
    try {
      const sid = await ensureSession(i, text);
      if (textArg == null) box.value = '';
      hideSlash(i);
      p.messages.push({ id: (p.messages.length ? p.messages[p.messages.length - 1].id : 0) + 0.5, role: 'user', text, created: Date.now() / 1000, pending: true });
      p.running = true; p.draft = { text: '', tools: [] };
      renderMsgs(i); renderComposerState(i);
      const r = await post('/api/local-chat/sessions/' + encodeURIComponent(sid) + '/send', { text, ...(cloud ? { cloud: true } : {}), ...(toMisty || misty ? { misty: true } : {}) });
      p.turn = r.turn_id;
      p.messages = p.messages.filter((m) => !m.pending);
      await refreshMessages(i);
      if (p.running && !p.draft) p.draft = { text: '', tools: [] };
      renderMsgs(i); renderComposerState(i);
    } catch (e) {
      p.messages = p.messages.filter((m) => !m.pending);
      p.running = false; p.draft = null; p.err = errText(e);
      if (textArg == null && !box.value) box.value = text;
      renderMsgs(i); renderComposerState(i);
    }
  }
  async function steer(i, textArg, how) {
    const p = pane(i);
    const box = p.el.querySelector('.lc-input');
    const text = (textArg != null ? textArg : box.value).trim();
    if (!text || !p.sid) return;
    try {
      const r = await post('/api/local-chat/sessions/' + encodeURIComponent(p.sid) + '/steer', { text, how });
      if (box.value.trim() === text) box.value = '';
      toast(r.steered ? 'Sent to the running turn.' : 'Queued: it starts when this turn finishes.');
      if (r.steered) refreshMessages(i); else loadWorktree(i);
    } catch (e) { toast(errText(e), 'error'); }
  }
  async function cancel(i) {
    const p = pane(i);
    if (!p.sid || !p.running) return;
    try { await post('/api/local-chat/sessions/' + encodeURIComponent(p.sid) + '/cancel'); } catch (e) { toast(errText(e), 'error'); }
    refreshMessages(i);
  }

  // ---- socket frames -------------------------------------------------------------------------------------------------
  function onFrame(msg) {
    if (!msg || typeof msg !== 'object') return;
    const sid = msg.type === 'chat_stream' ? (String(msg.chat_id || '').startsWith('localchat:') ? msg.chat_id.slice(10) : null) : msg.session_id;
    if (!sid) return;
    S.panes.forEach((p, i) => {
      if (p.sid !== sid) return;
      if (msg.type === 'chat_stream') {
        if (!p.draft) p.draft = { text: '', tools: [] };
        p.running = true;
        if (msg.kind === 'text_delta') p.draft.text += msg.text || '';
        else if (msg.kind === 'reset') p.draft.text = '';
        else if (msg.kind === 'loading') p.draft.loading = msg.model || 'the model';
        else if (msg.kind === 'loaded') p.draft.loading = '';
        else if (msg.kind === 'tool_start') p.draft.tools.push({ name: msg.tool, state: 'running' });
        else if (msg.kind === 'tool_end') { const t = p.draft.tools.slice().reverse().find((x) => x.name === msg.tool && x.state === 'running'); if (t) t.state = 'done'; }
        renderDraft(i);
      } else if (msg.type === 'local_chat_approval') {
        p.approvals = (p.approvals || []).filter((a) => a.approval_id !== msg.approval_id).concat([msg]);
        renderMsgs(i);
      } else if (msg.type === 'local_chat_turn') {
        p.running = false; p.draft = null; p.approvals = [];
        p.lastTurn = msg;
        refreshMessages(i).then(() => { loadWorktree(i); markRead(i); });
        renderStatus();
      }
    });
    if (msg.type === 'local_chat_turn') loadSessions();
    if (msg.type === 'local_chat_session' && msg.session) onSessionFrame(msg);
    if (msg.type === 'local_chat_compacted') S.panes.forEach((p, i) => { if (p.sid === msg.session_id) refreshMessages(i); });
    if (msg.type === 'local_chat_note') S.panes.forEach((p, i) => { if (p.sid === msg.session_id) { refreshMessages(i); loadWorktree(i); } });
  }
  function onSessionFrame(msg) {
    const s = msg.session;
    const row = S.sessions.find((r) => r.id === s.id);
    const was = row ? row.status : '';
    if (row) Object.assign(row, s);
    else if (!S.showArchived && !s.archived) { loadSessions(); }
    const open = S.panes.some((p) => p.sid === s.id);
    S.panes.forEach((p, i) => { if (p.sid === s.id) { p.session = { ...(p.session || {}), ...s }; renderHead(i); if (s.unread) markRead(i); } });
    renderSide();
    if (was !== s.status && (s.status === 'needs_you' || s.status === 'done' || s.status === 'error') && (document.hidden || !open)) {
      notify(s);
    }
  }
  function notify(s) {
    const text = s.status === 'needs_you' ? 'needs you (an approval is waiting)' : s.status === 'error' ? 'stopped with an error' : 'finished';
    if (typeof Notification === 'undefined' || Notification.permission !== 'granted' || store.get('notify') !== '1') {
      toast((s.title || 'A session') + ' ' + text + '.');
      return;
    }
    try {
      const n = new Notification('Agentic Workspace: ' + (s.title || 'session'), { body: text, tag: 'lc-' + s.id });
      n.onclick = () => { window.focus(); openSession(s.id, S.active); n.close(); };
    } catch (_) { toast((s.title || 'A session') + ' ' + text + '.'); }
  }
  window.addEventListener('abp:ws-frame', (ev) => onFrame(ev.detail));

  async function decide(i, approvalId, outcome) {
    const p = pane(i);
    try {
      await post('/api/approvals/' + encodeURIComponent(approvalId) + '/resolve', { outcome });
      p.approvals = (p.approvals || []).filter((a) => String(a.approval_id) !== String(approvalId));
    } catch (e) { toast(errText(e), 'error'); }
    renderMsgs(i);
  }

  // ---- rendering: skeleton -------------------------------------------------------------------------------------------
  function render() {
    const root = $('lc-root');
    if (!root) return;
    if (!root.querySelector('.lc')) {
      root.innerHTML = `<div class="lc-hint hidden" id="lc-hint" role="status"></div>
<div class="lc${S.rightOpen ? '' : ' lc-noright'}"><button type="button" class="lc-scrim" data-lc="side" aria-label="Close the session list"></button>
  <aside class="lc-side" aria-label="Agentic Workspace sessions">
    <div class="lc-side-head"><button type="button" class="btn primary lc-new" data-lc="new">${ico('plus')}New session</button>
      <button type="button" class="lc-icon" data-lc="side-more" aria-haspopup="menu" aria-label="More: groups, import, notifications" title="More">${ico('more')}</button></div>
    <div class="lc-side-find"><input type="search" class="lc-search" id="lc-search" aria-label="Search sessions and messages" placeholder="Search sessions">
      <button type="button" class="lc-icon" data-lc="filters" id="lc-filter-btn" aria-expanded="false" aria-controls="lc-filters" aria-label="Filter the sessions" title="Filter">${ico('filter')}</button></div>
    <div class="lc-filters hidden" id="lc-filters"></div>
    <div class="lc-list" id="lc-list" role="list"></div>
    <div class="lc-status" id="lc-status" role="status" aria-live="polite"></div>
  </aside>
  <div class="lc-panes" id="lc-panes"></div>
</div>
<div class="lc-picker hidden" id="lc-picker" role="dialog" aria-label="Choose a model"></div>
<div class="lc-picker lc-modal hidden" id="lc-modal" role="dialog" aria-modal="true" aria-label="Agentic Workspace"></div>`;
    }
    const host = $('lc-panes');
    while (host.children.length > S.panes.length) host.lastChild.remove();
    S.panes.forEach((p, i) => {
      if (!host.children[i]) {
        const div = document.createElement('div');
        div.className = 'lc-pane';
        div.dataset.pane = String(i);
        div.innerHTML = paneSkeleton(i);
        host.appendChild(div);
      }
      p.el = host.children[i];
      renderPane(i);
    });
    host.classList.toggle('lc-split', S.panes.length > 1);
    renderSide(); renderHint(); renderStatus();
  }
  function paneSkeleton(i) {
    return `<div class="lc-top" data-part="top"></div>
<div class="lc-head" data-part="head"></div>
<div class="lc-body"><div class="lc-center">
  <div class="lc-msgs" data-part="msgs" role="log" aria-live="polite" aria-label="Conversation"></div>
  <div class="lc-composer">
    <div class="lc-slash hidden" data-part="slash" role="listbox" aria-label="Commands"></div>
    <div class="lc-pop hidden" data-part="pop" role="dialog" tabindex="-1"></div>
    <div class="lc-box">
      <textarea class="lc-input" rows="2" aria-label="Message to the agent" placeholder="Describe a task or ask a question"></textarea>
      <div class="lc-compose-bar"><div class="lc-tools-row" data-part="tools"></div>
        <button type="button" class="btn hidden" data-lc="queue" aria-label="Queue this message for the next turn">Queue</button>
        <button type="button" class="lc-icon hidden" data-lc="cloud-send" aria-label="Send this one message to the cloud model" title="Ask the cloud: only this message goes to a cloud model">${ico('cloud')}</button>
        <button type="button" class="lc-round lc-stop hidden" data-lc="cancel" aria-label="Stop the reply (Ctrl+C)" title="Stop (Ctrl+C)">${ico('stop')}</button>
        <button type="button" class="lc-round" data-lc="send" aria-label="Send (Ctrl+Enter)" title="Send (Ctrl+Enter)">${ico('send')}</button>
      </div>
    </div>
    <p class="lc-foot"><span data-part="cnote"></span><span class="lc-keys"><kbd>Ctrl</kbd> <kbd>Enter</kbd> send · <kbd>/</kbd> commands · <kbd>Tab</kbd> agent type</span></p>
  </div>
</div><aside class="lc-right" data-part="right" aria-label="Details"></aside></div>`;
  }
  function renderPane(i) {
    const p = pane(i);
    if (!p || !p.el) return;
    p.el.classList.toggle('lc-active', i === S.active && S.panes.length > 1);
    renderTop(i); renderHead(i); renderMsgs(i); renderRight(i); renderComposerState(i);
  }
  const part = (i, name) => { const p = pane(i); return p && p.el ? p.el.querySelector(`[data-part="${name}"]`) : null; };

  // ---- the top bar ---------------------------------------------------------------------------------------------------
  function currentModel(p) { return (p.session && p.session.model) || S.defaults.model || (S.catalog && S.catalog.default_model) || ''; }
  function renderTop(i) {                       // the session's title and menus, and the row of choices under the message box
    const el = part(i, 'top');
    if (!el) return;
    const p = pane(i);
    paint(el, `<button type="button" class="lc-icon lc-side-btn" data-lc="side" aria-label="Show the session list" title="Sessions">${ico('side')}</button>
<h3 class="lc-title" title="${E((p.session && p.session.title) || '')}">${E((p.session && p.session.title) || 'New session')}</h3><span class="lc-top-gap"></span>
${p.sid ? `<button type="button" class="lc-icon" data-lc="pop" data-v="chapters" aria-haspopup="dialog" aria-label="Chapters" title="Chapters">${ico('book')}</button>
<button type="button" class="lc-icon" data-lc="menu" data-sid="${E(p.sid)}" aria-haspopup="menu" aria-label="More for this session" title="More">${ico('more')}</button>` : ''}
${S.panes.length > 1 ? `<button type="button" class="lc-icon" data-lc="close-pane" aria-label="Close this pane" title="Close pane">${ico('close')}</button>` : ''}
<button type="button" class="lc-icon${S.rightOpen ? ' on' : ''}" data-lc="right" aria-label="${S.rightOpen ? 'Hide' : 'Show'} the details panel" aria-expanded="${S.rightOpen}" title="Details">${ico('panel')}</button>`);
    renderTools(i);
  }
  const popOpen = (i, name) => !!S.pop && S.pop.i === i && (!name || S.pop.name === name);
  function renderTools(i) {
    const el = part(i, 'tools');
    if (!el) return;
    const p = pane(i);
    const s = p.session || S.defaults;
    const model = currentModel(p);
    const mode = MODES.find((m) => m[0] === s.mode) || MODES[1];
    const level = AUTONOMY[Number(s.autonomy)] || AUTONOMY[2];
    const tool = (name, icon, text, label, cls) => `<button type="button" class="lc-tool-btn${popOpen(i, name) ? ' on' : ''}${cls ? ' ' + cls : ''}" data-lc="pop" data-v="${name}" data-key="${name}" aria-haspopup="dialog" aria-expanded="${popOpen(i, name)}" aria-label="${E(label)}: ${E(text)}" title="${E(label)}">${ico(icon)}<span>${E(text)}</span></button>`;
    paint(el, tool('mode', mode[0], mode[1], 'Agent type', 'lc-tool-main')
      + `<button type="button" class="lc-tool-btn" data-lc="picker" data-key="model" aria-haspopup="dialog" aria-label="Choose the model" title="${E(model || 'Choose the model')}">${ico('model')}<span>${E(model ? shortModel(model) : (S.catalogErr ? 'No models' : 'Pick a model'))}</span></button>`
      + tool('folder', 'folder', folderName(s.workspace) || 'No folder', 'Project folder')
      + tool('access', 'shield', level[0], 'Permissions')
      + (s.mode === 'factory' && ABP.agentAccess ? tool('factory', 'people', ABP.agentAccess.label(), 'Helper agent and sandbox') : ''));
    renderPop(i);
  }

  // ---- the small panels over the message box: each choice with what it means -------------------------------------------
  const opt = (i, act, v, on, title, desc, icon) => `<button type="button" class="opt${on ? ' on' : ''}" role="radio" aria-checked="${!!on}" data-lc="${act}" data-v="${E(v)}">${icon ? ico(icon) : ''}<span><b>${E(title)}</b><small>${E(desc)}</small></span></button>`;
  const POPS = {
    mode: (i, p, s) => ['How should the agent work?', `<div role="radiogroup" aria-label="Agent type">${MODES.map(([id, label, tip]) => opt(i, 'mode', id, s.mode === id, label, tip, id)).join('')}</div>`],
    access: (i, p, s) => ['Permissions', `<div class="opt-group"><h4>What it may do without asking</h4><div role="radiogroup" aria-label="What it may do without asking">${AUTONOMY.map(([label, tip], n) =>
        opt(i, 'autonomy', n, Number(s.autonomy) === n, label, tip)).join('')}</div><p class="lc-note">Destructive commands always ask. Pushing code only happens after your approval.</p></div>
<div class="opt-group"><h4>Cloud help</h4><div role="radiogroup" aria-label="Cloud help">${CLOUD.map(([v, label, tip]) => opt(i, 'cloud', v, s.cloud_assist === v, label, tip)).join('')}</div></div>`],
    folder: (i, p, s) => {
      const known = [...new Set(S.sessions.map((x) => x.workspace).filter(Boolean))].slice(0, 6);
      return ['Project folder', `<p class="lc-note">The agent reads and edits files here. Leave it empty for a plain conversation.</p>
<input type="text" class="lc-ws" data-lc="workspace" aria-label="Project folder" placeholder="Full path to a folder" value="${E(s.workspace || '')}">
${known.length ? `<div class="opt-group"><h4>Used before</h4>${known.map((w) => opt(i, 'folder-pick', w, w === s.workspace, folderName(w), w, 'folder')).join('')}</div>` : ''}
${s.workspace ? '<button type="button" class="btn" data-lc="folder-pick" data-v="">Use no folder</button>' : ''}`];
    },
    factory: () => ['Helper agent and sandbox', `<p class="lc-note">For every Factory run, whichever agent it uses.</p>${ABP.agentAccess.html()}`],
    chapters: (i, p) => {
      const ch = p.messages.filter((m) => m.meta && m.meta.chapter);
      return ['Chapters', `${ch.length ? ch.map((m) => `<button type="button" class="opt" data-lc="chapter-jump" data-v="${E(m.id)}"><span><b>${E(m.meta.chapter)}</b><small>${E(when(m.created))}</small></span></button>`).join('') : '<p class="lc-note">Mark a place in a long session to jump back to it.</p>'}
<button type="button" class="btn" data-lc="chapter-jump" data-v="+">Add a chapter here</button>`];
    },
  };
  function renderPop(i) {
    const el = part(i, 'pop');
    if (!el) return;
    const on = popOpen(i);
    el.classList.toggle('hidden', !on);
    if (!on) { el.textContent = ''; return; }
    const p = pane(i);
    const [title, body] = POPS[S.pop.name](i, p, p.session || S.defaults);
    el.setAttribute('aria-label', title);
    el.dataset.pop = S.pop.name;
    paint(el, `<div class="lc-pop-head"><b>${E(title)}</b><button type="button" class="lc-icon" data-lc="pop-close" aria-label="Close">${ico('close')}</button></div><div class="lc-pop-body">${body}</div>`);
  }
  function openPop(i, name) {
    const was = S.pop;
    S.pop = popOpen(i, name) ? null : { i, name };
    if (was && was.i !== i) renderTools(was.i);
    if (S.pop && name === 'factory') ABP.agentAccess.load();
    renderTools(i);
    const el = part(i, 'pop');
    if (S.pop && el) { const f = el.querySelector('.opt.on, input') || el; f.focus({ preventScroll: true }); if (f !== el) f.scrollIntoView({ block: 'nearest' }); }
  }
  function closePop(back) {
    if (!S.pop) return;
    const { i, name } = S.pop;
    S.pop = null;
    renderTools(i);
    const b = back && pane(i) && pane(i).el && pane(i).el.querySelector(`[data-lc="pop"][data-v="${name}"]`);
    if (b) b.focus();
  }

  // ---- messages ------------------------------------------------------------------------------------------------------
  function msgHtml(m, i, isLastUser) {
    const role = m.role;
    const mm = m.meta || {};
    if (mm.chapter) return `<div class="lc-divider lc-chapter" id="lc-ch-${E(m.id)}" data-id="${E(m.id)}"><span>${E(mm.chapter)}</span></div>`;
    if (mm.compaction) {
      return `<div class="lc-divider lc-compacted" data-id="${E(m.id)}"><span>Compacted: ${E(mm.compaction.messages)} earlier message(s) summarized${mm.compaction.source === 'extract' ? ' (without a model)' : ''}</span>
<details><summary>The summary the agent continues from</summary><pre class="lc-pre">${E(mm.compaction.summary)}</pre></details></div>`;
    }
    const head = role === 'assistant'
      ? `<span class="lc-who">${E(shortModel(m.model) || 'assistant')}</span>${m.tokens_per_s ? `<span class="lc-meta">${E(fmtTps(m.tokens_per_s))} ${badge('measured')}</span>` : ''}${m.tokens ? `<span class="lc-meta">${E(m.tokens)} tokens</span>` : ''}`
      : `<span class="lc-who">${E(role === 'user' ? 'You' : role === 'error' ? 'Error' : 'ABP')}</span>`;
    const body = role === 'assistant' ? md(m.text) : `<p>${E(m.text).replace(/\n/g, '<br>')}</p>`;
    const actions = [`<button type="button" class="lc-mini" data-lc="copy-msg" data-id="${E(m.id)}" aria-label="Copy this message">Copy</button>`];
    const p = pane(i);
    const cp = role === 'user' && m.turn_id && !m.reverted ? (p.checkpoints || []).find((c) => c.turn_id === m.turn_id && !c.rewound) : null;
    const plan = m.meta && m.meta.factory_plan;
    if (plan) actions.push(`<button type="button" class="btn primary" data-lc="factory-run" data-plan="${E(plan.id)}" aria-label="Run this plan with confined workers">Run (confined workers)</button>`);
    const qid = m.meta && m.meta.queue_id;
    if (qid) {
      const q = ((p.factory && p.factory.queue) || []).find((x) => x.id === qid);
      if (!q || q.status === 'awaiting_approval') {
        actions.push(`<button type="button" class="btn primary" data-lc="queue-approve" data-id="${E(qid)}" aria-label="Approve this integration branch (does not push)">Approve</button>`);
        actions.push(`<button type="button" class="btn" data-lc="queue-reject" data-id="${E(qid)}" aria-label="Reject this integration branch">Reject</button>`);
      } else actions.push(`<span class="lc-chip">push queue: ${E(q.status)}</span>`);
    }
    const child = m.meta && m.meta.child;
    if (child) actions.push(`<button type="button" class="lc-mini" data-lc="open" data-sid="${E(child)}" aria-label="Open the linked session">Open</button>`);
    if (cp && !p.running) actions.push(`<button type="button" class="lc-mini" data-lc="rewind" data-turn="${E(m.turn_id)}" aria-label="Undo this turn's file changes">Undo this turn</button>`);
    if (role === 'user' && isLastUser) {
      actions.push(`<button type="button" class="lc-mini" data-lc="retry" data-id="${E(m.id)}" aria-label="Send this message again">Retry</button>`);
      actions.push(`<button type="button" class="lc-mini" data-lc="edit" data-id="${E(m.id)}" aria-label="Edit this message and send it again">Edit</button>`);
    }
    const tags = (m.reverted ? '<span class="lc-chip">reverted</span>' : '') + (m.meta && m.meta.steered ? '<span class="lc-chip">steered</span>' : '')
      + (m.meta && m.meta.cloud ? '<span class="lc-chip lc-cloud">cloud</span>' : '');
    const steps = mm.steps ? `<ul class="lc-steps" aria-label="Task list">${mm.steps.map((st) => `<li class="${st.done ? 'done' : ''}">${st.done ? '☑' : '☐'} ${E(st.text)}</li>`).join('')}</ul>` : '';
    const nxt = mm.next && isLastAssistant(i, m) ? `<div class="lc-next" role="group" aria-label="Next step"><p>${E(mm.next.recap)}</p>${mm.next.ask ? `<p><b>${E(mm.next.ask)}</b></p>` : ''}
${(mm.next.options || []).map((o) => `<button type="button" class="btn" data-lc="answer" data-v="${E(o)}">${E(o)}</button>`).join('')}</div>` : '';
    return `<div class="lc-msg lc-${E(role)}${m.reverted ? ' lc-reverted' : ''}" data-id="${E(m.id)}"><div class="lc-msg-head">${head}<span class="lc-meta">${E(when(m.created))}</span>${tags}</div>${steps}${nxt}
<div class="lc-msg-body">${body}</div><div class="lc-msg-actions">${actions.join('')}</div></div>`;
  }
  function isLastAssistant(i, m) {
    const p = pane(i);
    const last = [...p.messages].reverse().find((x) => x.role === 'assistant');
    return !!last && last.id === m.id && !p.running;
  }
  function approvalHtml(a) {
    const pv = a.preview || {};
    return `<div class="lc-approval" role="alert"><div class="lc-msg-head"><span class="lc-who">Needs you: ${E(a.tool)}</span></div>
<p>${E(pv.summary || a.tool)}</p>${pv.body ? `<pre class="lc-pre ${pv.kind === 'diff' ? 'lc-diff' : ''}">${E(pv.body)}</pre>` : ''}
<div class="lc-msg-actions"><button type="button" class="btn primary" data-lc="approve" data-v="once" data-id="${E(a.approval_id)}">Allow once</button>
<button type="button" class="btn" data-lc="approve" data-v="session" data-id="${E(a.approval_id)}">Allow for this session</button>
<button type="button" class="btn danger" data-lc="approve" data-v="deny" data-id="${E(a.approval_id)}">Deny</button></div></div>`;
  }
  function draftHtml(p) {
    const d = p.draft;
    if (!d) return '';
    const tools = d.tools.length ? `<div class="lc-tools">${d.tools.map((t) => `<span class="lc-tool lc-tool-${E(t.state)}">${t.state === 'running' ? '⟳' : '✓'} ${E(t.name)}</span>`).join('')}</div>` : '';
    const text = d.loading ? `<p class="lc-note">Loading ${E(shortModel(d.loading))} on ModelMistress first (it was not loaded, e.g. after a hub restart); a big model can take a minute.</p>`
      : d.text ? md(d.text) : '<p class="lc-note">Thinking…</p>';
    return `<div class="lc-msg lc-assistant lc-draft"><div class="lc-msg-head"><span class="lc-who">${E(shortModel(p.session && p.session.model) || 'assistant')}</span><span class="lc-meta">${d.loading ? 'loading the model…' : 'answering…'}</span></div>${tools}<div class="lc-msg-body">${text}</div></div>`;
  }
  function emptyHtml() {
    const model = S.catalog && S.catalog.default_model;
    const hub = (S.status && S.status.hub) || null;
    const down = hub && !hub.up ? `<p class="lc-warn">ModelMistress (the local model hub) is not running. Start it from <a href="#modules">Modules</a>; with autostart on, ABP restarts it by itself.</p>` : '';
    const starts = [['build', 'Build something', 'Edit code and run commands in a project folder'], ['chat', 'Ask or research', 'Talk it through with every tool on hand'],
      ['plan', 'Plan first', 'Get a plan to approve before anything changes'], ['factory', 'Run a Factory', 'Turn a goal into tasks for several agents']];
    return `<div class="lc-empty"><h3>What should we work on?</h3>${down}
${S.catalogErr && !down ? `<p class="lc-warn">${E(S.catalogErr)}</p>` : model || down ? '' : '<p class="lc-note">Load or download a model on ModelMistress to start.</p>'}
<div class="lc-starts">${starts.map(([m, t, d]) => `<button type="button" class="lc-start${S.defaults.mode === m ? ' on' : ''}" data-lc="start" data-v="${m}">${ico(m)}<b>${t}</b><small>${d}</small></button>`).join('')}</div>
<p class="lc-note">Runs on your own models. Nothing here needs the internet.</p></div>`;
  }
  function renderMsgs(i) {
    const el = part(i, 'msgs');
    if (!el) return;
    const p = pane(i);
    const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 60;
    if (!p.sid && !p.messages.length) { paint(el, emptyHtml()); return; }
    const lastUser = p.messages.map((m) => m.role).lastIndexOf('user');
    paint(el, p.messages.map((m, n) => msgHtml(m, i, n === lastUser && !p.running)).join('')
      + (p.approvals || []).map(approvalHtml).join('')
      + `<div data-part="draft">${draftHtml(p)}</div>`
      + (p.err ? `<div class="lc-msg lc-error"><div class="lc-msg-body"><p>${E(p.err)}</p></div></div>` : ''));
    if (atBottom || p.fresh) el.scrollTop = el.scrollHeight;
    if (p.session) p.fresh = false;
  }
  function renderDraft(i) {
    const el = part(i, 'draft');
    if (!el) { renderMsgs(i); return; }
    const box = part(i, 'msgs');
    const follow = !box || box.scrollHeight - box.scrollTop - box.clientHeight < 80;      // scrolled up to read: stay there
    paint(el, draftHtml(pane(i)));
    if (box && follow) box.scrollTop = box.scrollHeight;
    renderComposerState(i);
  }
  function renderComposerState(i) {
    const p = pane(i);
    if (!p || !p.el) return;
    const ro = !!(p.session && p.session.link === 'worker');
    p.el.querySelector('.lc-input').disabled = ro;
    p.el.querySelector('[data-lc="send"]').disabled = ro;
    p.el.querySelector('[data-lc="cancel"]').classList.toggle('hidden', !p.running);
    p.el.querySelector('[data-lc="queue"]').classList.toggle('hidden', !p.running);
    const assist = (p.session || S.defaults).cloud_assist;
    const mode = (p.session || S.defaults).mode;
    p.el.querySelector('[data-lc="cloud-send"]').classList.toggle('hidden', p.running || ro || assist === 'off' || mode === 'factory');
    const sendBtn = p.el.querySelector('[data-lc="send"]');
    sendBtn.setAttribute('aria-label', p.running ? 'Add this to the running turn (Ctrl+Enter)' : 'Send (Ctrl+Enter)');
    sendBtn.title = p.running ? 'Steer: add this to the running turn (Ctrl+Enter)' : 'Send (Ctrl+Enter)';
    const note = part(i, 'cnote');
    const q = (p.queued || []).length;
    if (note) note.textContent = ro ? 'A Factory worker is read-only: talk to the session that started the run.'
      : (p.running ? 'Answering… Send adds to this turn, Queue waits for the next.' : '') + (q ? ` ${q} queued.` : '');
  }

  // ---- the session header: worktree and its actions --------------------------------------------------------------------
  function renderHead(i) {
    const el = part(i, 'head');
    if (!el) return;
    const p = pane(i);
    const s = p.session;
    if (!s) { el.innerHTML = ''; el.classList.add('hidden'); return; }
    el.classList.remove('hidden');
    const parentRow = s.parent_id ? S.sessions.find((r) => r.id === s.parent_id) : null;
    const linkTxt = { fork: 'fork of', task: 'task from', handoff: 'handed off from', worker: 'worker for' }[s.link] || 'linked to';
    const up = s.parent_id ? `<button type="button" class="lc-mini" data-lc="open" data-sid="${E(s.parent_id)}" aria-label="Open the parent session">↰ ${E(linkTxt)} ${E((parentRow && parentRow.title) || 'its parent')}</button>` : '';
    const kids = (p.children || []).length ? `<span class="lc-note">linked:</span>${p.children.map((c) =>
      `<button type="button" class="lc-mini" data-lc="open" data-sid="${E(c.id)}" aria-label="Open the linked session ${E(c.title)}"><span class="lc-dot lc-dot-${E(c.status || 'idle')}" aria-hidden="true"></span> ${E(c.title || c.id)}</button>`).join('')}` : '';
    const st = `${up}<span class="lc-dot lc-dot-${E(s.status || 'idle')}" aria-hidden="true"></span><span class="lc-note">${E(STATUS_LABEL[s.status] || s.status || 'idle')}</span>${kids}`;
    const w = p.wt;
    if (s.link === 'worker') {
      el.innerHTML = `${st}<span class="lc-note">A Factory worker: confined, read-only here.</span>${w && w.branch ? `<span class="lc-chip">⎇ ${E(w.branch)}</span>` : ''}`;
      return;
    }
    if (!w && !s.workspace && !up && !kids) { el.innerHTML = ''; el.classList.add('hidden'); return; }
    if (!w) {
      el.innerHTML = `${st}${s.workspace ?  `<span class="lc-note" title="${E(s.workspace)}">${E(folderName(s.workspace))}</span><span class="lc-top-gap"></span>
<button type="button" class="lc-mini" data-lc="wt-create" aria-label="Give this session its own git worktree">Make a worktree</button>` : ''}
${p.wtErr ? `<span class="lc-warn">${E(p.wtErr)}</span>` : ''}`;
      return;
    }
    const changed = (w.dirty || []).length;
    el.innerHTML = `${st}<span class="lc-chip" title="${E(w.path || '')}">⎇ ${E(w.branch)}</span><span class="lc-note">from ${E(w.base)}</span>
<span class="lc-note" title="commits ahead of / behind the base">↑${E(w.ahead)} ↓${E(w.behind)}</span>
<span class="lc-note">${changed ? `${changed} changed` : 'clean'}</span>
${(w.conflicts || []).length ? `<span class="lc-warn">conflicts: ${E(w.conflicts.join(', '))}</span>` : ''}
<span class="lc-top-gap"></span>
<button type="button" class="lc-mini" data-lc="wt-diff" aria-label="Show the session's changes against its base">Diff</button>
<button type="button" class="lc-mini" data-lc="wt-sync" aria-label="Merge the base branch into this session">Sync${w.behind ? ' (' + E(w.behind) + ')' : ''}</button>
<button type="button" class="lc-mini" data-lc="wt-commit" aria-label="Commit the changes"${changed ? '' : ' disabled'}>Commit</button>
<button type="button" class="lc-mini" data-lc="wt-merge" aria-label="Ask to merge this branch (push queue, needs approval)"${w.ahead ? '' : ' disabled'}>Merge…</button>
<label class="lc-note lc-keep"><input type="checkbox" data-lc="wt-keep"${w.keep ? ' checked' : ''}> keep</label>
<button type="button" class="lc-mini" data-lc="wt-discard" aria-label="Discard this worktree">Discard</button>`;
  }
  function openModal(title, body, actions) {
    const el = $('lc-modal');
    if (!el) return;
    el.innerHTML = `<div class="lc-picker-head"><b>${E(title)}</b><span class="lc-top-gap"></span>
<button type="button" class="lc-icon" data-lcx="close" aria-label="Close">✕</button></div><div class="lc-picker-body lc-pad">${body}</div>
<div class="lc-modal-foot">${(actions || []).map((a, n) => `<button type="button" class="btn${n === 0 ? ' primary' : ''}${a.danger ? ' danger' : ''}" data-lcx="${n}">${E(a.label)}</button>`).join('')}</div>`;
    el.__actions = actions || [];
    el.classList.remove('hidden');
    const first = el.querySelector('textarea,button[data-lcx="0"]');
    if (first) first.focus();
  }
  // ---- import from Hermes Agent and OpenCode (/api/local-chat/import) ----------------------------------------------------
  const IMPORT_LABEL = { hermes: 'Hermes', opencode: 'OpenCode' };
  const IMPORT_KINDS = [['sessions', 'Chats and sessions'], ['memories', 'Memories'], ['skills', 'Skills (kept in the import library, not active)'],
    ['config', 'Model and provider settings (summary; secrets left out)']];
  let importPoll = null;
  async function openImport() {
    openModal('Import from Hermes and OpenCode', '<p class="lc-note">Reading the sources…</p>', [{ label: 'Close', run: closeImport }]);
    const el = $('lc-modal');
    if (el && !el.__imp) {
      el.__imp = true;
      el.addEventListener('change', (ev) => {
        const t = ev.target;
        if (!t.dataset || !t.dataset.imp) return;
        const [src, key] = t.dataset.imp.split('.');
        const val = t.type === 'checkbox' ? t.checked : t.value;
        const change = key ? { [src]: { [key]: val } } : { [src]: val };
        api('/api/local-chat/import', { method: 'PUT', body: JSON.stringify(change) }).then(refreshImport, (e) => toast(errText(e), 'error'));
      });
      el.addEventListener('click', (ev) => {
        const b = ev.target.closest && ev.target.closest('[data-impx]');
        if (!b) return;
        const what = b.dataset.impx;
        if (what === 'run' || what === 'full') post('/api/local-chat/import/run', { full: what === 'full' }).then(refreshImport, (e) => toast(errText(e), 'error'));
        else if (what === 'cancel') post('/api/local-chat/import/cancel', {}).then(refreshImport, (e) => toast(errText(e), 'error'));
        else if (what === 'show') { closeImport(); const box = $('lc-search'); if (box) box.value = ''; S.filter.source = b.dataset.src; loadSessions(); }
      });
    }
    await refreshImport();
  }
  function closeImport() { if (importPoll) { clearInterval(importPoll); importPoll = null; } closeModal(); }
  function importCounts(c) {
    const n = (v) => Number(v || 0).toLocaleString();
    return `${n(c.sessions_new)} new sessions, ${n(c.messages_added)} new messages${c.messages_updated ? ', ' + n(c.messages_updated) + ' updated' : ''}`
      + `${c.memories_added ? ', ' + n(c.memories_added) + ' memories' : ''}${c.skills_added ? ', ' + n(c.skills_added) + ' skills' : ''}`;
  }
  async function refreshImport() {
    const el = $('lc-modal');
    if (!el || el.classList.contains('hidden')) { if (importPoll) { clearInterval(importPoll); importPoll = null; } return; }
    let d;
    try { d = await api('/api/local-chat/import'); } catch (e) { toast(errText(e), 'error'); return; }
    const body = el.querySelector('.lc-picker-body');
    if (!body) return;
    const job = d.job || {};
    const last = job.last || {};
    const num = (v) => (v == null ? '–' : Number(v).toLocaleString());
    const srcs = Object.entries((d.preview || {}).sources || {}).map(([k, p]) => {
      const st = (d.settings || {})[k] || {};
      const ses = p.sessions || {};
      const counts = {
        sessions: `${num(ses.total)} in ${IMPORT_LABEL[k]} (${num(ses.messages)} messages) · ${num((p.imported || {}).sessions)} imported`,
        memories: `${num((p.memories || {}).total)} found${(p.memories || {}).new != null ? ', ' + num(p.memories.new) + ' new' : ''}`,
        skills: `${num((p.skills || {}).total)} found, ${num((p.skills || {}).new)} new`,
        config: (p.config || {}).total ? 'found' : 'none found',
      };
      return `<section class="lc-card"><h3><label><input type="checkbox" data-imp="${k}.enabled"${st.enabled ? ' checked' : ''}> ${E(p.label || k)}</label>
<span class="lc-chip">${p.found ? 'found' : 'not found'}</span></h3>
<label class="lc-note">Location <input type="text" data-imp="${k}.path" value="${E(st.path || '')}" placeholder="${E(p.path || 'automatic')}" aria-label="${E(p.label || k)} location (empty = automatic)"></label>
${p.error ? `<p class="lc-note">${E(p.error)}</p>` : ''}
${IMPORT_KINDS.map(([kind, label]) => `<label class="lc-note" style="display:block"><input type="checkbox" data-imp="${k}.${kind}"${st[kind] ? ' checked' : ''}${st.enabled ? '' : ' disabled'}> ${E(label)}: <b>${E(counts[kind])}</b></label>`).join('')}
<button type="button" class="lc-mini" data-impx="show" data-src="${k}">Show imported sessions</button></section>`;
    }).join('');
    const counts = Object.entries(job.counts || last.counts || {}).map(([k, c]) => `${IMPORT_LABEL[k] || k}: ${importCounts(c)}`).join(' · ');
    const state = job.running ? `Importing: ${E(job.phase || '')}`
      : last.finished ? `Last run ${E(when(last.finished))}: ${E(last.phase || '')}${last.error ? ' – ' + E(last.error) : ''}` : 'Not run yet.';
    const log = (job.log || []).slice(-60).reverse().map((l) => `<div>${E(new Date(l.at * 1000).toLocaleTimeString())} ${E(l.text)}</div>`).join('');
    body.innerHTML = `<p class="lc-note">Imported sessions appear in the session list marked ⇩ with their source, in an "Imported" group. Re-running adds only new items. The sources are only read, never changed.</p>
${srcs}
<label class="lc-note" style="display:block"><input type="checkbox" data-imp="include_tools"${(d.settings || {}).include_tools ? ' checked' : ''}> Include tool calls and their output (as shortened system messages)</label>
<div class="lc-modal-foot"><button type="button" class="btn primary" data-impx="run"${job.running ? ' disabled' : ''}>Import new</button>
<button type="button" class="btn" data-impx="full"${job.running ? ' disabled' : ''} title="Read every source from the start again (still without duplicates)">Re-scan all</button>
<button type="button" class="btn danger" data-impx="cancel"${job.running ? '' : ' disabled'}>Stop</button></div>
<p class="lc-note" role="status" aria-live="polite"><b>${state}</b>${counts ? '<br>' + E(counts) : ''}</p>
<div class="lc-pre" style="max-height:200px;overflow:auto" aria-label="Import log">${log || '<span class="lc-note">The live log shows here while an import runs.</span>'}</div>`;
    if (job.running && !importPoll) importPoll = setInterval(refreshImport, 1500);
    if (!job.running && importPoll) { clearInterval(importPoll); importPoll = null; loadSessions(); }
  }
  function closeModal() { const el = $('lc-modal'); if (el) { el.classList.add('hidden'); el.innerHTML = ''; } }
  function diffHtml(text) {
    return `<pre class="lc-pre lc-diff lc-diffview">${String(text || '').split('\n').map((ln) => {
      const cls = ln.startsWith('+') && !ln.startsWith('+++') ? 'lc-add' : ln.startsWith('-') && !ln.startsWith('---') ? 'lc-del' : ln.startsWith('@@') ? 'lc-hunk' : '';
      return `<span class="${cls}">${E(ln)}</span>`;
    }).join('\n')}</pre>`;
  }
  async function worktreeAction(i, a, t) {
    const p = pane(i);
    if (!p.sid) return;
    const base = '/api/local-chat/sessions/' + encodeURIComponent(p.sid) + '/worktree';
    try {
      if (a === 'wt-create') { await post(base, {}); toast('This session now has its own worktree.'); }
      else if (a === 'wt-diff') {
        const d = await api(base + '/diff');
        openModal('Changes against ' + d.base, `<p class="lc-note">${E(d.stat || 'No changes.')}</p>${d.untracked.length ? `<p class="lc-note">New files: ${E(d.untracked.join(', '))}</p>` : ''}
${d.clipped ? '<p class="lc-warn">Long diff: only the first part is shown.</p>' : ''}${diffHtml(d.diff)}`, [{ label: 'Close', run: closeModal }]);
        return;
      } else if (a === 'wt-sync') {
        const r = await post(base + '/sync', {});
        if (r.conflicts && r.conflicts.length) {
          openModal('Sync stopped on conflicts', `<p>Merging ${E(p.wt.base)} stopped on conflicts in:</p><ul>${r.conflicts.map((f) => `<li>${E(f)}</li>`).join('')}</ul>
<p class="lc-note">The merge is left in progress. Ask the agent to resolve them, or resolve them yourself and commit.</p>`,
          [{ label: 'Ask the agent to resolve them', run: () => { closeModal(); send(i, r.prompt); } }, { label: 'Later', run: closeModal }]);
        } else toast(r.merged ? 'Synced with ' + p.wt.base + '.' : 'Already up to date.');
      } else if (a === 'wt-commit') {
        const d = await api(base + '/commit-message');
        openModal('Commit the changes', `<p class="lc-note">Message (${E(d.source)}; edit it as you like):</p>
<textarea class="lc-input" id="lc-commit-msg" rows="8" aria-label="Commit message">${E(d.message)}</textarea>`,
        [{ label: 'Commit', run: async () => { const m = ($('lc-commit-msg') || {}).value || ''; try { await post(base + '/commit', { message: m }); closeModal(); toast('Committed.'); loadWorktree(i); } catch (e) { toast(errText(e), 'error'); } } },
          { label: 'Cancel', run: closeModal }]);
        return;
      } else if (a === 'wt-merge') {
        openModal('Merge this branch', `<p>This puts <b>${E(p.wt.branch)}</b> (${E(p.wt.ahead)} commit(s)) in the push queue for <b>${E(p.wt.base)}</b>.</p>
<p class="lc-note">Nothing is merged or pushed until you approve it in the push queue (Coordination → Conductor), and the pusher checks it again before it pushes.</p>`,
        [{ label: 'Put it in the push queue', run: async () => { try { const r = await post(base + '/queue-merge', {}); closeModal(); toast('Queued for approval (' + r.queued.id + ').'); } catch (e) { toast(errText(e), 'error'); } } },
          { label: 'Cancel', run: closeModal }]);
        return;
      } else if (a === 'wt-keep') { await post(base + '/keep', { keep: !!t.checked }); }
      else if (a === 'wt-discard') {
        try { await post(base + '/discard', {}); toast('Worktree removed (it had nothing unmerged).'); }
        catch (e) {
          let d = null;
          try { d = JSON.parse(e.message).detail; } catch (_) { /* not the 409 */ }
          if (!d || !d.would_lose) throw e;
          openModal('Discard work?', `<p class="lc-warn">${E(d.message)}.</p>
${d.would_lose.uncommitted.length ? `<p>Uncommitted:</p><ul>${d.would_lose.uncommitted.slice(0, 30).map((f) => `<li>${E(f)}</li>`).join('')}</ul>` : ''}
${d.would_lose.commits.length ? `<p>Commits not on the base:</p><ul>${d.would_lose.commits.slice(0, 30).map((c) => `<li>${E(c)}</li>`).join('')}</ul>` : ''}`,
          [{ label: 'Keep it', run: closeModal }, { label: 'Discard it all', danger: true, run: async () => { try { await post(base + '/discard', { confirm: true }); closeModal(); toast('Discarded.'); loadWorktree(i); } catch (x) { toast(errText(x), 'error'); } } }]);
          return;
        }
      }
    } catch (e) { toast(errText(e), 'error'); }
    loadWorktree(i);
  }
  async function serverExport(p, fmt) {
    try {
      const headers = {};
      const token = typeof getToken === 'function' ? getToken() : '';
      if (token) headers['X-Dashboard-Token'] = token;
      const base = typeof API_BASE === 'string' ? API_BASE : '';
      const res = await fetch(base + '/api/local-chat/sessions/' + encodeURIComponent(p.sid) + '/export?format=' + fmt, { headers });
      if (!res.ok) throw new Error(await res.text());
      download((p.session.title || 'session').replace(/[^\w.-]+/g, '_') + '.' + fmt, await res.text(), fmt === 'json' ? 'application/json' : 'text/markdown');
    } catch (_) {                              // offline from the server: the copy in the page still exports
      if (fmt === 'md') download((p.session.title || 'session').replace(/[^\w.-]+/g, '_') + '.md', asMarkdown(p), 'text/markdown');
      else download((p.session.title || 'session').replace(/[^\w.-]+/g, '_') + '.json', JSON.stringify({ session: p.session, messages: p.messages }, null, 1), 'application/json');
    }
  }
  async function chapterJump(i, v) {
    const p = pane(i);
    if (!v) return;
    if (v === '+') {
      const title = window.prompt('Chapter title');
      if (!title) return;
      try { await post('/api/local-chat/sessions/' + encodeURIComponent(p.sid) + '/chapters', { title }); await refreshMessages(i); } catch (e) { toast(errText(e), 'error'); }
      return;
    }
    const el = p.el.querySelector(`[data-id="${CSS && CSS.escape ? CSS.escape(v) : v}"]`);
    if (el) el.scrollIntoView({ block: 'start' });
  }
  async function factoryRun(i, planId, confirmed) {
    const p = pane(i);
    try {
      const r = await post('/api/local-chat/sessions/' + encodeURIComponent(p.sid) + '/factory/run', { plan_id: planId, confirm: !!confirmed });
      toast(`Factory run started: ${r.tasks} task(s), workers confined. They appear under this session.`);
      loadWorktree(i); loadSessions();
    } catch (e) {
      let d = null;
      try { d = JSON.parse(e.message).detail; } catch (_) { /* not the 409 */ }
      if (d && d.needs_confirmation) {
        openModal(/first Factory run/.test(d.message || '') ? 'First Factory run here' : 'Run this plan again',`<p>${E(d.message)}.</p><p class="lc-note">Workers are ABP's agent on your local model, each in its own worktree, with commands only inside a Windows AppContainer without network. The reviewer checks every change; the green result waits in the push queue for your approval.</p>`,
          [{ label: 'Run it', run: () => { closeModal(); factoryRun(i, planId, true); } }, { label: 'Not now', run: closeModal }]);
        return;
      }
      toast(errText(e), 'error');
    }
  }
  async function queueDecide(i, id, approve) {
    const note = approve ? '' : (window.prompt('Why reject it? (optional)') || '');
    try {
      const r = await post('/api/conductor/queue/' + encodeURIComponent(id) + '/' + (approve ? 'approve' : 'reject'), { by: 'owner (Agentic Workspace)', note });
      toast(approve ? 'Approved. Nothing was pushed: ' + (r.push_command || 'the pusher pushes it when enabled') : 'Rejected.');
    } catch (e) { toast(errText(e), 'error'); }
    loadWorktree(i);
  }
  async function rewind(i, turnId) {
    const p = pane(i);
    if (!window.confirm('Undo this turn? The files go back to how they were before it (and every later turn). The messages stay, marked reverted, and the current state is kept as a checkpoint.')) return;
    try {
      const r = await post('/api/local-chat/sessions/' + encodeURIComponent(p.sid) + '/rewind', { turn_id: turnId });
      toast(`Rewound. ${r.messages_reverted} message(s) marked reverted.`);
      await openSession(p.sid, i);
    } catch (e) { toast(errText(e), 'error'); }
  }

  // ---- right panel: the model and the session ------------------------------------------------------------------------
  function modelDetails(row) {
    if (!row) return '<p class="lc-note">No model chosen yet.</p>';
    const md0 = row.metadata || {};
    const pl = row.plan || {};
    const spd = row.speed || {};
    const facts = [
      md0.size_label && ['Size', md0.size_label + (md0.size_gb ? ` (${md0.size_gb} GB)` : ''), 'metadata'],
      md0.quant && ['Quantization', md0.quant, 'metadata'],
      md0.experts && ['Experts', `${md0.experts_used || '?'} of ${md0.experts} active`, 'metadata'],
      md0.context_max && ['Context', `${md0.context_max.toLocaleString()} max` + (pl.n_ctx_per_slot ? ` · ${pl.n_ctx_per_slot.toLocaleString()} served per request` : ''), pl.n_ctx_per_slot ? 'planned' : 'metadata'],
      ['Runs on', (RUNS_ON[row.runs_on] || row.runs_on) + (pl.vram_mib ? ` · needs ${gb(pl.vram_mib)} of ${gb(pl.free_mib)} free` : ''), row.plan ? 'planned' : row.group === 'misty' ? 'metadata' : 'unknown'],
      row.group !== 'misty' && ['Speed', spd.tokens_per_s ? fmtTps(spd.tokens_per_s) : 'not known', spd.source || 'unknown'],
    ].filter(Boolean);
    return `<h4>${E(row.name)}</h4><div class="lc-kv">${facts.map(([k, v, src]) => `<div><span>${E(k)}</span><b>${E(v)}</b>${badge(src)}</div>`).join('')}</div>
${(row.strengths || []).length ? `<p class="lc-note">Good for</p><ul class="lc-good">${row.strengths.map((s) => `<li>${E(s.text)} ${badge(s.source)}</li>`).join('')}</ul>` : ''}
${(row.warnings || []).map((w) => `<p class="lc-warn">${E(w)}</p>`).join('')}`;
  }
  function renderRight(i) {
    const el = part(i, 'right');
    if (!el) return;
    const p = pane(i);
    const s = p.session;
    const model = (s && s.model) || S.defaults.model || (S.catalog && S.catalog.default_model) || '';
    const msgs = p.messages || [];
    const tokens = msgs.reduce((n, m) => n + (m.tokens || 0), 0);
    const c = p.ctx;
    const meter = c && c.meter ? (() => {
      const pct = c.meter.limit ? Math.min(100, Math.round(100 * c.meter.used / c.meter.limit)) : null;
      return `<div class="lc-meter" role="meter" aria-label="Context used" aria-valuemin="0" aria-valuemax="${E(c.meter.limit || 0)}" aria-valuenow="${E(c.meter.used)}"><span style="width:${pct == null ? 0 : pct}%" class="${pct != null && pct > 85 ? 'lc-meter-hot' : ''}"></span></div>
<div class="lc-kv"><div><span>Context</span><b>≈${E(c.meter.used.toLocaleString())}${c.meter.limit ? ' of ' + E(c.meter.limit.toLocaleString()) : ''} tokens</b>${badge('estimated')}</div>
<div><span>Tokens</span><b>${E(c.tokens.local.toLocaleString())} local · ${E(c.tokens.cloud.toLocaleString())} cloud</b>${badge('measured')}</div></div>
${pct != null && pct > 85 ? '<p class="lc-warn">Near the model\'s context: older turns are summarized before the next turn.</p>' : ''}
<button type="button" class="lc-mini" data-lc="compact" aria-label="Summarize the older turns now">Compact now</button>`;
    })() : '<p class="lc-note">A session starts with your first message.</p>';
    const agent = c ? `<div class="lc-kv"><div><span>Autonomy</span><b>${E(c.autonomy.level)} ${E(c.autonomy.label)}</b></div><div><span>Means</span><b>${E(c.autonomy.summary)}</b></div>
<div><span>Tools</span><b>${c.tools === 'all' ? 'the agent\'s full set' : c.tools === 'none' ? 'none (chat)' : c.tools === 'misty' ? 'Misty\'s own, reading only' : E(c.tools.length) + ' read-only'}</b></div>
<div><span>Cloud</span><b>${E(c.cloud.assist)}${c.cloud.governor ? ' · governor ' + E(c.cloud.governor) : ''}</b></div></div>
<p class="lc-note">Destructive commands always ask; pushing only happens through the push queue.</p>` : '';
    const fb = p.factory;
    const board = fb && (fb.workers.length || fb.queue.length || fb.running) ? `<section class="lc-card"><h3>Factory</h3>${fb.running ? '<p class="lc-note">A run is going. <button type="button" class="lc-mini" data-lc="factory-stop">Stop it</button></p>' : ''}
${fb.workers.map((w) => `<div class="lc-kv"><div><button type="button" class="lc-mini" data-lc="open" data-sid="${E(w.id)}" aria-label="Open the worker session ${E(w.title)}"><span class="lc-dot lc-dot-${E(w.status || 'idle')}" aria-hidden="true"></span> ${E(w.title)}</button></div></div>`).join('')}
${fb.queue.map((q) => `<p class="lc-note">push queue ${E(q.id)}: <b>${E(q.status)}</b> (${E(q.branch)})</p>`).join('')}</section>` : '';
    const sd = S.side || {};
    const esc = sd.escalations && sd.escalations.count ? `<p class="lc-warn">${E(sd.escalations.count)} escalation(s) waiting for a decision.</p>` : '';
    const dg = sd.digest && sd.digest.text ? `<pre class="lc-pre lc-digest">${E(String(sd.digest.text).slice(0, 1200))}</pre>` : '';
    const ci = sd.checkin;
    const IV = [[900, '15 min'], [3600, '1 hour'], [14400, '4 hours'], [86400, '1 day']];
    const checkins = ci ? `<div class="lc-kv"><div><label title="Claude reads a capped digest of the Factory on a schedule, only while cloud capacity exists. Costs Claude tokens; off by default."><input type="checkbox" data-lc="mgr-checkins"${ci.enabled ? ' checked' : ''}> Claude check-ins</label>
<select class="lc-sel" data-lc="mgr-interval" aria-label="Check-in interval">${IV.map(([v, l]) => `<option value="${v}"${Number(ci.interval_s) === v ? ' selected' : ''}>every ${l}</option>`).join('')}${IV.some(([v]) => v === Number(ci.interval_s)) ? '' : `<option value="${E(ci.interval_s)}" selected>every ${E(ci.interval_s)} s</option>`}</select></div>
<div><span>Check-ins so far</span><b>${E(ci.count || 0)} (${E(Number(ci.tokens_total || 0).toLocaleString())} tokens)</b></div></div>` : '';
    const kn = sd.knowledge;
    const knowledge = kn ? `<section class="lc-card"><h3>Factory knowledge</h3><p class="lc-note">${E(kn.lessons || 0)} lesson(s) from ${E(kn.plans || 0)} earlier run(s): ${E((kn.by_outcome || {}).accepted || 0)} accepted, ${E((kn.by_outcome || {}).rejected || 0)} rejected.</p>
<div class="lc-kv">${(kn.switches || []).map((k) => `<div><label title="${E(KNOW_TIP[k] || '')}"><input type="checkbox" data-lc="know" data-key="${E(k)}"${kn.settings && kn.settings[k] ? ' checked' : ''}> ${E(KNOW[k] || k)}</label></div>`).join('')}</div>
${(kn.failing_rules || []).length ? `<p class="lc-note">Keeps failing: ${kn.failing_rules.map((r) => `${E(r.rule)} (${E(r.count)}x)`).join(', ')}</p>` : ''}</section>` : '';
    const bc = sd.buildcache;
    const bt = bc && bc.stats && bc.stats.tests;
    const caches = bc ? `<section class="lc-card"><h3>Factory caches</h3>${bt ? `<p class="lc-note">Test files: ${E(bt.hits || 0)} reused, ${E(bt.misses || 0)} run, about ${E(Math.round(bt.seconds_saved || 0))} s saved.</p>` : ''}
<div class="lc-kv">${(bc.switches || []).map((k) => `<div><label title="${E(BCACHE_TIP[k] || '')}"><input type="checkbox" data-lc="bcache" data-key="${E(k)}"${bc.settings && bc.settings[k] ? ' checked' : ''}> ${E(BCACHE[k] || k)}</label></div>`).join('')}</div></section>` : '';
    const wd = sd.watchdog ? `<p class="lc-note">WatchDog: ${E(sd.watchdog.total || 0)} incident(s)${sd.watchdog.escapes ? `, <b class="lc-warn">${E(sd.watchdog.escapes)} escape(s)</b>` : ''}. Containment is only proposed, never run.</p>` : '';
    const tabs = [['session', 'Session'], ['factory', 'Factory'], ['create', 'Create']].filter(([t]) => t !== 'create' || window.ABPLikeness || window.ABPVideo);
    const tab = tabs.some(([t]) => t === S.rightTab) ? S.rightTab : 'session';
    const bodies = {
      session: () => `<section class="lc-card"><h3>Context</h3>${meter}</section>${c ? `<section class="lc-card"><h3>Agent</h3>${agent}</section>` : ''}
<section class="lc-card"><h3>Model</h3>${modelDetails(modelRow(model))}</section>
${s ? `<section class="lc-card"><h3>Session</h3><div class="lc-kv"><div><span>Messages</span><b>${msgs.length}</b></div><div><span>Tokens</span><b>${tokens.toLocaleString()}</b></div>
<div><span>Folder</span><b>${E(s.workspace || 'none')}</b></div></div></section>` : ''}`,
      factory: () => `${board}${checkins || esc || dg || wd ? `<section class="lc-card"><h3>Manager &amp; WatchDog</h3>${esc}${wd}${checkins}${dg}</section>` : ''}${knowledge}${caches}
<p class="lc-note"><a href="#settings/sandbox">Helper agent and sandbox settings</a></p>`,
      create: () => `${window.ABPLikeness ? window.ABPLikeness.card() : ''}${window.ABPVideo ? window.ABPVideo.card() : ''}`,
    };
    paint(el, `<div class="page-tabs" role="tablist">${tabs.map(([t, label]) => `<button type="button" role="tab" aria-selected="${t === tab}" data-lc="right-tab" data-v="${t}">${label}</button>`).join('')}</div>
<div data-key="${tab}">${bodies[tab]()}</div>`);
  }

  // ---- the sidebar ---------------------------------------------------------------------------------------------------
  function sectionOf(s) {
    if (s.parent_id && S.sessions.some((r) => r.id === s.parent_id)) return 'child';      // drawn under its parent
    if (S.showArchived) return 'archived';
    if (s.pinned) return 'pinned';
    if (s.status === 'needs_you') return 'needs';
    if (s.status === 'working') return 'working';
    if (s.group_id && S.groups.some((g) => g.id === s.group_id)) return 'g:' + s.group_id;
    return new Date(s.updated * 1000).toDateString() === new Date().toDateString() ? 'today' : 'earlier';
  }
  function sessionRows(s, open, depth) {
    const kids = depth > 3 ? [] : S.sessions.filter((r) => r.parent_id === s.id);
    return sessionRow(s, open, depth) + kids.map((k) => sessionRows(k, open, depth + 1)).join('');
  }
  function sessionRow(s, open, depth) {
    const wt = s.worktree && s.worktree.branch ? `<span class="lc-chip" title="worktree branch">⎇ ${E(s.worktree.branch.split('/').pop())}</span>` : '';
    const ws = s.workspace ? `<span class="lc-chip" title="${E(s.workspace)}">${E(s.workspace.split(/[\\/]/).filter(Boolean).pop() || s.workspace)}</span>` : '';
    const src = s.source ? `<span class="lc-chip" title="imported from ${E(IMPORT_LABEL[s.source] || s.source)}">⇩ ${E(IMPORT_LABEL[s.source] || s.source)}</span>` : '';
    const link = s.link ? `<span class="lc-chip" title="linked session">${E({ fork: 'fork', task: 'task', handoff: 'hand-off', worker: 'worker' }[s.link] || s.link)}</span>` : '';
    return `<div class="lc-row${open.has(s.id) ? ' on' : ''}${s.unread ? ' lc-unread' : ''}${depth ? ' lc-child' : ''}" role="listitem" data-sid="${E(s.id)}" data-key="${E(s.id)}"${depth ? ` style="margin-left:${Math.min(depth, 3) * 14}px"` : ''}>
<button type="button" class="lc-row-main" data-lc="open" data-sid="${E(s.id)}" aria-label="Open session ${E(s.title || 'untitled')}, ${E(STATUS_LABEL[s.status] || 'idle')}${s.unread ? ', unread' : ''}">
<span class="lc-row-title"><span class="lc-dot lc-dot-${E(s.status || 'idle')}" aria-hidden="true"></span>${E(s.title || 'Untitled session')}</span>
<span class="lc-row-sub"><span>${E(when(s.updated))}</span>${ws}${wt}${src}${link}</span></button>
<button type="button" class="lc-icon lc-row-menu" data-lc="menu" data-sid="${E(s.id)}" aria-label="More for ${E(s.title || 'this session')}" title="More">${ico('more')}</button></div>`;
  }
  function renderFilters() {
    const el = $('lc-filters');
    if (!el) return;
    const uniq = (k) => [...new Set(S.sessions.map((s) => s[k]).filter(Boolean))].sort();
    const sel = (key, label, opts, fmt) => `<select class="lc-sel" data-lcf="${key}" aria-label="Filter by ${label}"><option value="">${E(label)}: all</option>${opts.map((o) =>
      `<option value="${E(o)}"${S.filter[key] === o ? ' selected' : ''}>${E(fmt ? fmt(o) : o)}</option>`).join('')}</select>`;
    const on = Object.values(S.filter).some(Boolean) || S.showArchived;
    el.classList.toggle('hidden', !S.filtersOpen && !on);
    const btn = $('lc-filter-btn');
    if (btn) { btn.classList.toggle('on', on); btn.setAttribute('aria-expanded', String(S.filtersOpen || on)); }
    paint(el, sel('status', 'status', Object.keys(STATUS_LABEL), (o) => STATUS_LABEL[o])
      + sel('source', 'source', ['here', 'hermes', 'opencode'], (o) => (o === 'here' ? 'made here' : 'imported: ' + (IMPORT_LABEL[o] || o)))
      + sel('model', 'model', uniq('model'), shortModel)
      + sel('workspace', 'folder', uniq('workspace'), (o) => folderName(o) || o)
      + `<label class="lc-arch"><input type="checkbox" id="lc-archived"${S.showArchived ? ' checked' : ''}> Show archived</label>`);
  }
  function renderSide() {
    const el = $('lc-list');
    if (!el) return;
    renderFilters();
    const open = new Set(S.panes.map((p) => p.sid));
    const f = S.filter;
    const rows = S.sessions.filter((s) => (!f.status || s.status === f.status) && (!f.model || s.model === f.model) && (!f.workspace || s.workspace === f.workspace));
    if (!rows.length) { paint(el, `<p class="lc-note lc-pad">${S.query || f.status || f.model || f.workspace || f.source ? 'Nothing matches.' : S.showArchived ? 'No archived sessions.' : 'Your sessions show here.'}</p>`); return; }
    const sections = [['pinned', 'Pinned'], ['needs', 'Needs you'], ['working', 'Working now'],
      ...S.groups.map((g) => ['g:' + g.id, g.name, g.id]), ['today', 'Today'], ['earlier', 'Earlier'], ['archived', 'Archived']];
    paint(el, sections.map(([key, label, gid]) => {
      const inS = rows.filter((s) => sectionOf(s) === key);
      if (!inS.length && !gid) return '';
      const closed = !!S.collapsed[key];
      const unread = inS.filter((s) => s.unread).length;
      return `<div class="lc-sec" data-key="${E(key)}"><div class="lc-sec-head"><button type="button" class="lc-sec-btn" data-lc="collapse" data-key="${E(key)}" aria-expanded="${!closed}">${E(label)}${closed ? ` <span class="lc-note">${inS.length}</span>` : ''}${unread ? ` <span class="lc-note">${unread} new</span>` : ''}</button>
${gid ? `<button type="button" class="lc-icon" data-lc="group-menu" data-gid="${E(gid)}" aria-label="Rename or remove the group ${E(label)}" title="Group">${ico('more')}</button>` : ''}</div>
${closed ? '' : inS.map((s) => sessionRows(s, open, 0)).join('') || '<p class="lc-note lc-pad">Empty: move a session here from its menu.</p>'}</div>`;
    }).join(''));
  }
  function sessionMenu(sid, x, y) {
    const s = S.sessions.find((r) => r.id === sid);
    if (!s) return;
    closeMenu();
    const m = document.createElement('div');
    m.className = 'lc-menu';
    m.id = 'lc-menu';
    m.setAttribute('role', 'menu');
    const items = [['rename', 'Rename'], ['pin', s.pinned ? 'Unpin' : 'Pin'], ['split', 'Open in split view'], ['fork', 'Fork (its own worktree)'],
      ['task', 'New task from here…'], ['handoff', 'Hand off the rest…'], ['export-md', 'Export as Markdown'],
      ['export-json', 'Export as JSON'], ['archive', s.archived ? 'Restore from the archive' : 'Archive'], ['delete', 'Delete…']];
    const groups = S.groups.filter((g) => g.id !== s.group_id).map((g) => [`group:${g.id}`, `Move to ${g.name}`]);
    if (s.group_id) groups.push(['group:', 'Remove from its group']);
    groups.push(['group-new', 'Move to a new group…']);
    m.innerHTML = [...items.slice(0, 6), ...groups, ...items.slice(6)].map(([a, label]) => `<button type="button" role="menuitem" data-lcm="${E(a)}" data-sid="${E(sid)}">${E(label)}</button>`).join('');
    placeMenu(m, x, y);
  }
  function placeMenu(m, x, y) {
    document.body.appendChild(m);
    m.style.left = Math.max(8, Math.min(x, window.innerWidth - m.offsetWidth - 8)) + 'px';
    m.style.top = Math.max(8, Math.min(y, window.innerHeight - m.offsetHeight - 8)) + 'px';
    const first = m.querySelector('button');
    if (first) first.focus();
  }
  function sideMenu(x, y) {
    closeMenu();
    const m = document.createElement('div');
    m.className = 'lc-menu';
    m.id = 'lc-menu';
    m.setAttribute('role', 'menu');
    m.innerHTML = [['new-group', 'New group'], ['import', 'Import from Hermes or OpenCode'], ['notify', store.get('notify') === '1' ? 'Turn notifications off' : 'Notify me when a session needs me'],
      ['prune', 'Clean up unused worktrees']].map(([a, label]) => `<button type="button" role="menuitem" data-lcs="${a}">${E(label)}</button>`).join('');
    placeMenu(m, x, y);
  }
  function sideAction(a) {
    closeMenu();
    if (a === 'import') openImport();
    else if (a === 'new-group') { const name = window.prompt('Name of the new group'); if (name) post('/api/local-chat/groups', { name }).then(loadSessions, (e) => toast(errText(e), 'error')); }
    else if (a === 'notify') {
      if (typeof Notification === 'undefined') { toast('This browser cannot show notifications.', 'error'); return; }
      if (store.get('notify') === '1') { store.set('notify', '0'); toast('Desktop notifications off.'); return; }
      Notification.requestPermission().then((perm) => { store.set('notify', perm === 'granted' ? '1' : '0'); toast(perm === 'granted' ? 'You will be notified when a session needs you or finishes.' : 'Notifications were not allowed.'); });
    } else if (a === 'prune') {
      post('/api/local-chat/worktrees/prune', {}).then((r) => toast(`Removed ${r.removed.length} orphan worktree(s); kept ${r.kept.length}.`), (e) => toast(errText(e), 'error'));
    }
  }
  function closeMenu() { const m = $('lc-menu'); if (m) m.remove(); }
  async function menuAction(action, sid) {
    closeMenu();
    const s = S.sessions.find((r) => r.id === sid) || {};
    const url = '/api/local-chat/sessions/' + encodeURIComponent(sid);
    try {
      if (action === 'rename') {
        const t = window.prompt('Rename the session', s.title || '');
        if (t != null) { await patch(url, { title: t }); }
      } else if (action === 'pin') await patch(url, { pinned: !s.pinned });
      else if (action === 'archive') await patch(url, { archived: !s.archived });
      else if (action === 'split') { openSplit(sid); return; }
      else if (action.startsWith('group:')) await patch(url, { group_id: action.slice(6) });
      else if (action === 'fork' || action === 'task' || action === 'handoff') {
        let body = {};
        if (action === 'task') { const brief = window.prompt('The task for the new session (its brief)'); if (!brief) return; body = { brief }; }
        if (action === 'handoff') {
          const plan = window.prompt('What is left to do? The new session continues from here with this plan.');
          if (!plan) return;
          body = { plan, stop: window.confirm('Stop this session\'s running turn first? (Cancel keeps it running.)') };
        }
        const r = await post(url + '/' + action, body);
        toast(action === 'fork' ? 'Forked.' : action === 'task' ? 'Task started.' : 'Handed off.');
        if (r.not_carried && r.not_carried.length) toast(r.not_carried.length + ' uncommitted change(s) were not carried into the fork: commit them first to include them.');
        await loadSessions();
        openSplit(r.session.id);
        return;
      }
      else if (action === 'group-new') {
        const name = window.prompt('Name of the new group');
        if (!name) return;
        const g = await post('/api/local-chat/groups', { name });
        await patch(url, { group_id: g.id });
      }
      else if (action === 'export-md' || action === 'export-json') {
        const d = await api(url);
        const name = (d.session.title || 'session').replace(/[^\w.-]+/g, '_');
        if (action === 'export-json') download(name + '.json', JSON.stringify(d, null, 1), 'application/json');
        else download(name + '.md', asMarkdown({ session: d.session, messages: d.messages || [] }), 'text/markdown');
        return;
      } else if (action === 'delete') {
        if (!window.confirm('Delete "' + (s.title || 'this session') + '" and all its messages? This cannot be undone. Archive keeps it instead.')) return;
        let gone;
        try { gone = await api(url, { method: 'DELETE' }); }
        catch (e) {
          let d = null;
          try { d = JSON.parse(e.message).detail; } catch (_) { /* not the 409 */ }
          if (!d || !d.would_lose) throw e;
          const lost = d.would_lose.uncommitted.length + ' uncommitted change(s) and ' + d.would_lose.commits.length + ' commit(s)';
          if (!window.confirm('Its worktree holds unmerged work: ' + lost + ' would be lost. Delete anyway?')) return;
          gone = await api(url + '?confirm=true', { method: 'DELETE' });
        }
        if (gone && gone.misty_left) toast('Deleted here. Misty\'s own copy is still in ModelMistress, which did not answer: delete it there.', 'error');
        S.panes.forEach((p, i) => { if (p.sid === sid) openSession('', i); });
      }
    } catch (e) { toast(errText(e), 'error'); }
    S.panes.forEach((p, i) => { if (p.sid === sid && action !== 'delete') openSession(sid, i); });
    loadSessions();
  }
  async function groupMenu(gid) {
    const g = S.groups.find((x) => x.id === gid);
    if (!g) return;
    const name = window.prompt(`Rename the group "${g.name}" (leave it empty to remove the group; its sessions stay)`, g.name);
    if (name == null) return;
    try {
      if (name.trim()) await patch('/api/local-chat/groups/' + encodeURIComponent(gid), { name });
      else await api('/api/local-chat/groups/' + encodeURIComponent(gid), { method: 'DELETE' });
    } catch (e) { toast(errText(e), 'error'); }
    loadSessions();
  }

  // ---- split view ----------------------------------------------------------------------------------------------------
  function newPane() { return { sid: '', session: null, messages: [], running: false, draft: null, approvals: [], err: '', el: null }; }
  function openSplit(sid) {
    if (S.panes.length < 2) S.panes.push(newPane());
    S.active = S.panes.length - 1;
    render();
    openSession(sid, S.active);
  }
  function closePane(i) {
    if (S.panes.length < 2) return;
    S.panes.splice(i, 1);
    S.active = 0;
    const host = $('lc-panes');
    if (host) host.innerHTML = '';
    render();
  }

  // ---- the model picker ----------------------------------------------------------------------------------------------
  function openPicker(i) {
    S.pickerFor = i;
    renderPicker();
    if (!S.catalog) loadCatalog(false);
  }
  function closePicker() { S.pickerFor = -1; const el = $('lc-picker'); if (el) el.classList.add('hidden'); }
  function pickerRow(r, current) {
    const md0 = r.metadata || {};
    const pl = r.plan || {};
    const spd = r.speed || {};
    const bits = [md0.size_label, md0.quant, md0.experts ? `MoE ${md0.experts_used || '?'}/${md0.experts}` : '',
      md0.context_max ? `${Math.round(md0.context_max / 1024)}k ctx` + (pl.n_ctx_per_slot ? ` (${Math.round(pl.n_ctx_per_slot / 1024)}k served)` : '') : ''].filter(Boolean);
    const runs = `${E(RUNS_ON[r.runs_on] || r.runs_on)}${pl.vram_mib ? ` · ${E(gb(pl.vram_mib))} of ${E(gb(pl.free_mib))} free` : ''} ${badge(r.plan ? 'planned' : 'unknown')}`;
    const speedTxt = spd.tokens_per_s ? `${E(fmtTps(spd.tokens_per_s))} ${badge(spd.source)}` : `speed not known ${badge('unknown')}`;
    const good = (r.strengths || []).slice(0, 3).map((s) => `${E(s.text)} ${badge(s.source)}`).join(' · ');
    return `<div class="lc-prow${r.id === current ? ' on' : ''}${r.kind !== 'chat' ? ' lc-dim' : ''}">
<div class="lc-prow-main"><b>${E(r.name)}</b> <span class="lc-note">${E(bits.join(' · '))}</span>
<div class="lc-prow-line">Runs on: ${r.group === 'misty' ? E(RUNS_ON[r.runs_on] || r.runs_on) : `${runs} · ${speedTxt}`}</div>${good ? `<div class="lc-prow-line">Good for: ${good}</div>` : ''}
${(r.warnings || []).map((w) => `<div class="lc-warn">${E(w)}</div>`).join('')}
${(pl.unload || []).filter((u) => ((S.catalog && S.catalog.factory_models) || []).includes(u)).map((u) => `<div class="lc-warn">A Factory run is using ${E(shortModel(u))}: this model would unload it, so chat turns on it wait until the run ends.</div>`).join('')}</div>
<div class="lc-prow-act">${r.kind === 'chat' && r.runs_on !== 'none' ? `<button type="button" class="btn primary" data-lcp="use" data-id="${E(r.id)}">${r.id === current ? 'In use' : 'Use'}</button>` : ''}
${r.loaded && r.group !== 'misty' ? `<button type="button" class="btn" data-lcp="unload" data-id="${E(r.id)}">Unload</button>` : (r.runs_on === 'gpu' || r.runs_on === 'cpu') && r.group !== 'other' && r.group !== 'misty' ? `<button type="button" class="btn" data-lcp="load" data-id="${E(r.id)}">Load</button>` : ''}
${r.group !== 'other' && r.group !== 'misty' && r.runs_on !== 'none' && r.runs_on !== 'cloud' ? `<button type="button" class="btn" data-lcp="bench" data-id="${E(r.id)}" title="Measure its speed on this machine">Benchmark</button>` : ''}</div></div>`;
  }
  function renderPicker() {
    const el = $('lc-picker');
    if (!el) return;
    if (S.pickerFor < 0) { el.classList.add('hidden'); return; }
    const p = pane(S.pickerFor);
    const current = (p && p.session && p.session.model) || S.defaults.model || (S.catalog && S.catalog.default_model) || '';
    const c = S.catalog;
    const filter = (S.pickerQuery || '').toLowerCase();
    let body;
    if (!c) body = `<p class="lc-note lc-pad">${S.catalogErr ? E(S.catalogErr) : 'Asking ModelMistress…'}</p>`;
    else {
      const rows = c.models.filter((r) => !filter || (r.id + ' ' + r.name).toLowerCase().includes(filter));
      body = (c.groups || []).map((g) => {
        const inG = rows.filter((r) => r.group === g);
        return inG.length ? `<div class="lc-pgroup"><h4>${E(GROUP_LABEL[g] || g)}</h4>${inG.map((r) => pickerRow(r, current)).join('')}</div>` : '';
      }).join('') || '<p class="lc-note lc-pad">No model matches.</p>';
    }
    paint(el, `<div class="lc-picker-head"><b>Choose a model</b>
<input type="search" id="lc-picker-q" aria-label="Filter models" placeholder="Filter" value="${E(S.pickerQuery || '')}">
<button type="button" class="btn" data-lcp="refresh">Refresh</button><a class="btn" href="#localai" data-lcp="more">Get more models</a>
<button type="button" class="lc-icon" data-lcp="close" aria-label="Close the model picker">${ico('close')}</button></div>
${c ? `<p class="lc-note lc-pad">Device: ${E(c.device)} · ${E(c.ram_free_gb)} GB RAM free · hub ${E((c.hub || {}).version || '?')}. Every figure says where it came from.</p>` : ''}
<div class="lc-picker-body">${body}</div>`);
    el.classList.remove('hidden');
  }
  async function pickerAction(action, id) {
    const i = S.pickerFor;
    try {
      if (action === 'use') { await useModel(i, id); closePicker(); return; }
      if (action === 'refresh') { S.catalog = null; renderPicker(); await loadCatalog(true); return; }
      if (action === 'close' || action === 'more') { closePicker(); return; }
      if (action === 'load' || action === 'unload') {
        toast(`${action === 'load' ? 'Loading' : 'Unloading'} ${shortModel(id)}…`);
        await post('/api/modelmistress/' + action, { model: id });
      }
      if (action === 'bench') {
        toast(`Measuring ${shortModel(id)} on this machine. This can take a few minutes.`);
        const r = await post('/api/local-chat/models/benchmark', { model: id });
        toast(r.tokens_per_s ? `${shortModel(id)}: ${fmtTps(r.tokens_per_s)} measured` : 'The benchmark gave no speed.');
      }
      await loadCatalog(true);
    } catch (e) { toast(errText(e), 'error'); }
  }

  // ---- hint and status strip -----------------------------------------------------------------------------------------
  function renderHint() {
    const el = $('lc-hint');
    if (!el) return;
    const show = S.setup && S.setup.ready === false && store.get('hint-dismissed') !== '1';
    el.classList.toggle('hidden', !show);
    if (show) {
      el.innerHTML = `<span>No cloud backend is connected. That is optional: Agentic Workspace runs on local models without one.</span>
<button type="button" class="btn" data-lc="setup">Connect a cloud backend</button><button type="button" class="lc-icon" data-lc="hint-close" aria-label="Dismiss this hint">${ico('close')}</button>`;
    }
  }
  function renderStatus() {
    const el = $('lc-status');
    if (!el) return;
    const st = S.status || {};
    const hub = st.hub || {};
    const loaded = ((S.catalog && S.catalog.models) || []).filter((r) => r.loaded);
    const p = pane();
    const last = p && p.messages ? [...p.messages].reverse().find((m) => m.role === 'assistant' && m.tokens_per_s) : null;
    const dot = st.error ? 'bad' : !hub.up ? 'bad' : hub.degraded ? 'warn' : 'ok';
    const hubTxt = st.error ? 'ABP did not answer' : !st.hub ? 'Checking ModelMistress…' : !hub.up ? 'ModelMistress is not running' : 'ModelMistress ' + (hub.version || '') + (hub.degraded ? ' (degraded: ' + hub.degraded + ')' : '');
    paint(el, `<span class="lc-dot lc-dot-${dot}" aria-hidden="true"></span><span class="lc-hub">${E(hubTxt)}</span>
<small>${loaded.length ? 'Loaded: ' + loaded.map((r) => E(shortModel(r.id))).join(', ') : 'No model loaded'}${last ? ` · ${E(fmtTps(last.tokens_per_s))}` : ''}${(st.running || []).length ? ` · ${st.running.length} answering` : ''}</small>`);
  }

  // ---- events --------------------------------------------------------------------------------------------------------
  function paneOf(el) { const p = el && el.closest ? el.closest('.lc-pane') : null; return p ? Number(p.dataset.pane) : S.active; }
  let capTimer = null;
  function showSlash(i) {
    const p = pane(i);
    const box = p.el.querySelector('.lc-input');
    const el = part(i, 'slash');
    const v = box.value;
    if (!v.startsWith('/') || v.includes('\n')) { el.classList.add('hidden'); return; }
    const hits = SLASH.filter(([c]) => c.startsWith(v.split(' ')[0]));
    const draw = (caps) => {
      el.innerHTML = hits.map(([c, d]) => `<button type="button" role="option" data-lc="slash" data-v="${E(c.split(' ')[0])}"><b>${E(c)}</b> <span class="lc-note">${E(d)}</span></button>`).join('')
        + (caps || []).map((c) => `<button type="button" role="option" data-lc="cap" data-where="${E(c.where)}"><span class="lc-chip">${E(c.kind)}</span> <b>${E(c.label)}</b> <span class="lc-note">${E(c.desc)}${c.network ? ' · needs the internet' : ''}${c.cloud ? ' · cloud' : ''}</span></button>`).join('');
      el.classList.toggle('hidden', !el.innerHTML);
    };
    draw(null);
    clearTimeout(capTimer);
    const q = v.slice(1).trim();
    if (q.length < 2 || hits.some(([c]) => c.split(' ')[0] === v.split(' ')[0])) return;
    capTimer = setTimeout(() => {
      api('/api/capabilities?limit=8&kind=page&kind=setting&kind=action&kind=command&kind=tool&kind=module&q=' + encodeURIComponent(q))
        .then((d) => { if (box.value === v) draw(d.results); }, () => {});
    }, 200);
  }
  function goCapability(i, where) {
    hideSlash(i);
    const box = pane(i).el.querySelector('.lc-input');
    box.value = '';
    if (where.startsWith('#')) { const a = document.querySelector(`nav.sidenav a[href="${where}"]`); if (a) a.click(); else location.hash = where; return; }
    if (where.startsWith('action:')) { if (window.abpActions) window.abpActions.run(where.slice(7)); return; }
    if (where.startsWith('settings/')) { location.hash = '#' + where; return; }
    if (where.startsWith('tool:')) { box.value = `Use the ${where.slice(5)} tool to `; box.focus(); return; }
    box.value = where; box.focus();
  }
  function hideSlash(i) { const el = part(i, 'slash'); if (el) el.classList.add('hidden'); }

  function wire() {
    const root = $('lc-root');
    if (!root || root.__lcWired) return;
    root.__lcWired = true;
    root.addEventListener('click', (ev) => {
      const t = ev.target.closest('[data-lc],[data-lcp]');
      if (!t) return;
      const i = paneOf(t);
      if (t.closest('.lc-pane')) S.active = i;
      if (t.dataset.lcp) { ev.preventDefault(); pickerAction(t.dataset.lcp, t.dataset.id); return; }
      if (t.dataset.lc && t.dataset.lc.startsWith('wt-') && t.dataset.lc !== 'wt-keep') { worktreeAction(i, t.dataset.lc, t); return; }
      const a = t.dataset.lc;
      const p = pane(i);
      if (a === 'new') newSession(S.active);
      else if (a === 'open') { root.querySelector('.lc').classList.remove('lc-showside'); openSession(t.dataset.sid, S.active); }
      else if (a === 'menu') { const r = t.getBoundingClientRect(); ev.stopPropagation(); sessionMenu(t.dataset.sid, r.left, r.bottom); }
      else if (a === 'send') send(i);
      else if (a === 'queue') steer(i, null, 'queue');
      else if (a === 'cloud-send') send(i, null, true);
      else if (a === 'factory-run') factoryRun(i, t.dataset.plan, false);
      else if (a === 'factory-stop') post('/api/local-chat/sessions/' + encodeURIComponent(p.sid) + '/factory/stop').then(() => loadWorktree(i), (e) => toast(errText(e), 'error'));
      else if (a === 'queue-approve' || a === 'queue-reject') queueDecide(i, t.dataset.id, a === 'queue-approve');
      else if (a === 'rewind') rewind(i, t.dataset.turn);
      else if (a === 'collapse') { S.collapsed[t.dataset.key] = !S.collapsed[t.dataset.key]; store.set('collapsed', JSON.stringify(S.collapsed)); renderSide(); }
      else if (a === 'group-menu') groupMenu(t.dataset.gid);
      else if (a === 'side-more') { const r = t.getBoundingClientRect(); ev.stopPropagation(); sideMenu(r.left, r.bottom + 4); }
      else if (a === 'filters') { S.filtersOpen = !S.filtersOpen; renderFilters(); }
      else if (a === 'side') root.querySelector('.lc').classList.toggle('lc-showside');
      else if (a === 'pop') openPop(i, t.dataset.v);
      else if (a === 'pop-close') closePop(true);
      else if (a === 'autonomy') setField(i, 'autonomy', Number(t.dataset.v));
      else if (a === 'cloud') setField(i, 'cloud_assist', t.dataset.v);
      else if (a === 'folder-pick') { closePop(true); setField(i, 'workspace', t.dataset.v); }
      else if (a === 'chapter-jump') { closePop(); chapterJump(i, t.dataset.v); }
      else if (a === 'right-tab') { S.rightTab = t.dataset.v; store.set('right-tab', S.rightTab); S.panes.forEach((_, n) => renderRight(n)); }
      else if (a === 'start') { setField(i, 'mode', t.dataset.v).then(() => renderMsgs(i)); p.el.querySelector('.lc-input').focus(); }
      else if (a === 'cancel') cancel(i);
      else if (a === 'picker') { closePop(); openPicker(i); }
      else if (a === 'mode') { closePop(true); setField(i, 'mode', t.dataset.v); }
      else if (a === 'right') {
        const lc = root.querySelector('.lc');
        if (window.innerWidth <= 1250) lc.classList.toggle('lc-showright');      // narrow: hidden unless asked for
        else { S.rightOpen = !S.rightOpen; store.set('right', S.rightOpen ? '1' : '0'); lc.classList.toggle('lc-noright', !S.rightOpen); }
        S.panes.forEach((_, n) => renderTop(n));
      }
      else if ((a === 'export' || a === 'export-json') && p.sid) serverExport(p, a === 'export' ? 'md' : 'json');
      else if (a === 'answer') send(i, t.dataset.v);
      else if (a === 'compact') post('/api/local-chat/sessions/' + encodeURIComponent(p.sid) + '/compact').then((r) => { toast(r.compacted ? `Compacted ${r.messages} message(s).` : r.why); refreshMessages(i); loadWorktree(i); }, (e) => toast(errText(e), 'error'));
      else if (a === 'close-pane') closePane(i);
      else if (a === 'approve') decide(i, t.dataset.id, t.dataset.v);
      else if (a === 'copy-code') { const code = t.closest('.lc-code').querySelector('code').textContent; copyOut(code); }
      else if (a === 'copy-msg') { const m = p.messages.find((x) => String(x.id) === t.dataset.id); if (m) copyOut(m.text); }
      else if (a === 'retry') { const m = p.messages.find((x) => String(x.id) === t.dataset.id); if (m) send(i, m.text, false, String(m.model || '').startsWith('misty/')); }
      else if (a === 'edit') { const m = p.messages.find((x) => String(x.id) === t.dataset.id); if (m) { const box = p.el.querySelector('.lc-input'); box.value = m.text; box.focus(); } }
      else if (a === 'cap') goCapability(i, t.dataset.where);
      else if (a === 'slash') { const box = p.el.querySelector('.lc-input'); box.value = t.dataset.v + ' '; box.focus(); showSlash(i); }
      else if (a === 'hint-close') { store.set('hint-dismissed', '1'); renderHint(); }
      else if (a === 'setup') { const b = $('btn-open-wizard'); if (b) b.click(); }
    });
    root.addEventListener('change', (ev) => {
      const t = ev.target;
      const i = paneOf(t);
      if (t.id === 'lc-archived') { S.showArchived = t.checked; loadSessions(); return; }
      if (t.dataset.lcf) { S.filter[t.dataset.lcf] = t.value; if (t.dataset.lcf === 'source') loadSessions(); else renderSide(); return; }
      if (t.dataset.lc === 'wt-keep') { worktreeAction(i, 'wt-keep', t); return; }
      if (t.dataset.lc === 'mgr-checkins') setCheckins({ enabled: t.checked });
      else if (t.dataset.lc === 'know') setKnowledge({ [t.dataset.key]: t.checked });
      else if (t.dataset.lc === 'bcache') setBuildCache({ [t.dataset.key]: t.checked });
      else if (t.dataset.lc === 'mgr-interval') setCheckins({ interval_s: Number(t.value) });
      else if (t.dataset.lc === 'workspace') setField(i, 'workspace', t.value.trim());
    });
    let qTimer = null;
    root.addEventListener('input', (ev) => {
      const t = ev.target;
      if (t.id === 'lc-search') { clearTimeout(qTimer); qTimer = setTimeout(() => { S.query = t.value.trim(); loadSessions(); }, 250); return; }
      if (t.id === 'lc-picker-q') { S.pickerQuery = t.value; renderPicker(); return; }
      if (t.classList.contains('lc-input')) showSlash(paneOf(t));
    });
    root.addEventListener('keydown', (ev) => {
      const t = ev.target;
      if (ev.key === 'Escape') { if (S.pickerFor >= 0) { closePicker(); ev.preventDefault(); } if (S.pop) { closePop(true); ev.preventDefault(); } closeModal(); closeMenu(); return; }
      if (!t.classList || !t.classList.contains('lc-input')) return;
      const i = paneOf(t);
      S.active = i;
      const mod = ev.ctrlKey || ev.metaKey;
      if (ev.key === 'Enter' && mod) { ev.preventDefault(); ev.stopPropagation(); send(i); return; }
      if (ev.key === 'Tab' && !ev.shiftKey && !mod && !ev.altKey) {
        ev.preventDefault();
        const cur = (pane(i).session || S.defaults).mode;
        const n = MODES.findIndex((m) => m[0] === cur);
        setField(i, 'mode', MODES[(n + 1) % MODES.length][0]);
        return;
      }
      if ((ev.key === 'c' || ev.key === 'C') && ev.ctrlKey && pane(i).running && t.selectionStart === t.selectionEnd) { ev.preventDefault(); cancel(i); }
    });
    root.addEventListener('contextmenu', (ev) => {
      const row = ev.target.closest('.lc-row');
      if (!row) return;
      ev.preventDefault();
      sessionMenu(row.dataset.sid, ev.clientX, ev.clientY);
    });
    root.addEventListener('dragover', (ev) => { if (ev.target.closest && ev.target.closest('.lc-composer')) ev.preventDefault(); });
    root.addEventListener('drop', (ev) => {
      const comp = ev.target.closest && ev.target.closest('.lc-composer');
      if (!comp || !ev.dataTransfer || !ev.dataTransfer.files.length) return;
      ev.preventDefault();
      addFiles(paneOf(comp), ev.dataTransfer.files);
    });
    root.addEventListener('paste', (ev) => {
      const t = ev.target;
      if (!t.classList || !t.classList.contains('lc-input') || !ev.clipboardData || !ev.clipboardData.files.length) return;
      ev.preventDefault();
      addFiles(paneOf(t), ev.clipboardData.files);
    });
    root.addEventListener('click', (ev) => {
      const x = ev.target.closest && ev.target.closest('[data-lcx]');
      if (!x) return;
      const modal = $('lc-modal');
      if (x.dataset.lcx === 'close') { closeModal(); return; }
      const act = (modal.__actions || [])[Number(x.dataset.lcx)];
      if (act && act.run) act.run();
    });
    document.addEventListener('visibilitychange', () => { if (!document.hidden) S.panes.forEach((_, n) => markRead(n)); });
    document.addEventListener('click', (ev) => {
      const m = ev.target.closest && ev.target.closest('[data-lcm]');
      if (m) { menuAction(m.dataset.lcm, m.dataset.sid); return; }
      const sm = ev.target.closest && ev.target.closest('[data-lcs]');
      if (sm) { sideAction(sm.dataset.lcs); return; }
      if (S.pop && ev.target.isConnected && !ev.target.closest('.lc-pop,[data-lc="pop"]')) closePop();
      if ($('lc-menu') && !ev.target.closest('.lc-menu')) closeMenu();
    });
  }
  function copyOut(text) {
    if (typeof window.copyText === 'function') { window.copyText(text, 'Text'); return; }
    if (navigator.clipboard) navigator.clipboard.writeText(text).then(() => toast('Copied.'), () => toast('Could not copy.', 'error'));
  }
  function addFiles(i, files) {
    const box = pane(i).el.querySelector('.lc-input');
    Array.from(files).forEach((f) => {
      if (f.type.startsWith('image/')) { toast(`${f.name}: images are not sent yet (text only in this build).`, 'error'); return; }
      if (f.size > 200 * 1024) { toast(`${f.name} is over 200 KB; attach a smaller file or point the agent at it in the workspace.`, 'error'); return; }
      const r = new FileReader();
      r.onload = () => { box.value += `${box.value ? '\n\n' : ''}${f.name}:\n\`\`\`\n${String(r.result).replace(/```/g, '`​``')}\n\`\`\`\n`; box.focus(); };
      r.readAsText(f);
    });
  }

  // ---- lifecycle: poll only while the screen is visible --------------------------------------------------------------
  function tick() {
    if (!S.visible) return;
    loadStatus();
    if (S.pop && S.pop.name === 'factory' && ABP.agentAccess) ABP.agentAccess.load();
    S.panes.forEach((p, i) => { if (p.running) refreshMessages(i); });
  }
  function setVisible(on) {
    if (on === S.visible) return;
    S.visible = on;
    if (on) {
      tick();
      if (!S.catalog) loadCatalog(false);
      loadSessions();
      if (!S.timer) S.timer = setInterval(tick, 5000);
    } else if (S.timer) { clearInterval(S.timer); S.timer = null; }
  }
  function init() {
    const root = $('lc-root');
    if (!root) return;
    S.panes = [newPane()];
    render();
    wire();
    loadSetup();
    if (ABP.agentAccess) { ABP.agentAccess.onChange(() => S.panes.forEach((_, n) => renderTools(n))); ABP.agentAccess.load(); }
    const last = store.get('last');
    loadSessions().then(() => { if (last && S.sessions.some((s) => s.id === last)) openSession(last, 0); });
    const sec = root.closest('section') || root;
    if ('IntersectionObserver' in window) new IntersectionObserver((es) => setVisible(es.some((e) => e.isIntersecting))).observe(sec);
    else setVisible(true);
  }
  ABP.localChat = { open: (sid) => openSession(sid, S.active), newSession: () => newSession(S.active), split: openSplit, state: S, sectionOf };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})(typeof api === 'function' ? api : null);
