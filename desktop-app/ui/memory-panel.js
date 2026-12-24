// Memory screen (bot/memoryfabric): what every bot and model remembers, the sources that feed the knowledge base and which
// bots may read each one, goals and tool rules, and the settings. This file is identical in the dashboard
// (bot/dashboard/static/) and the desktop app (desktop-app/ui/); tests/test_memory_panel.py fails if the two differ.
// It uses the page's own api() and esc(), and draws into #me-root.
(function (api) {
  'use strict';
  if (typeof api !== 'function') return;
  const $ = (id) => document.getElementById(id);
  const E = (s) => (typeof esc === 'function' ? esc(s) : String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])));
  const errText = (e) => { if (window.ABP && ABP.unitUnavailable && ABP.unitUnavailable(e)) return 'This module is not loaded.'; let m = e && e.message ? e.message : String(e); try { m = JSON.parse(m).detail || m; } catch (_) {} return m; };
  const when = (ts) => (ts ? new Date(ts * 1000).toLocaleString() : 'never');
  const TABS = [['memories', 'Memories'], ['sources', 'Sources'], ['goals', 'Goals & rules'], ['settings', 'Settings']];
  const MEMORY_KINDS = [['fact', 'Fact'], ['user', 'About you'], ['feedback', 'How to work'], ['project', 'Project'], ['reference', 'Where to find things']];
  const SOURCE_KINDS = { folder: 'Folder on this computer', github: 'GitHub repository', rss: 'RSS or Atom feed', web: 'Web page', conversation: 'ABP conversations', notes: 'Notes' };
  const FIELD = { path: 'Folder path', repo: 'owner/name', url: 'https://…' };
  const SETTINGS = [
    ['inject', 'Give memories to every model', 'Off: models that build no prompt of their own get no memories and no hand-over of the conversation.'],
    ['shared_approval', 'Review shared memories first', 'A memory for every bot waits here until you approve it.'],
    ['auto_extract', 'Suggest memories from what people say', 'Such as "remember that…" or "I prefer…". They go through the same review.'],
    ['vault', 'Keep a Markdown copy', 'Memories, summaries and notes as files you can open in Obsidian.'],
    ['auto_fetch_minutes', 'Refresh sources every (minutes)', '0 turns automatic refresh off.'],
    ['recall_k', 'Related memories per message', 'The most that ride along with one message.'],
    ['recall_min', 'How closely a memory must match (0 to 1)', 'Used with an embedding model; higher means fewer, closer matches.'],
    ['block_chars', 'Room for memories (characters)', 'The size of the memory block in a prompt.'],
    ['handoff_chars', 'Room for the conversation (characters)', 'What a model gets of a chat another model answered.'],
    ['handoff_turns', 'Latest turns kept in full', 'Older ones are summarised.'],
    ['summarizer', 'Summary model', 'A model in ABP\'s own model server. Blank: summaries are made without a model.'],
  ];
  let tab = 'memories';
  let scope = 'shared';
  let bots = [];
  let over = null;          // /api/memory
  let entries = null;
  let sources = null;
  let kinds = {};
  let goals = null;
  let rules = null;
  let folder = null;        // the Markdown copy's place
  let found = null;         // search results, or null
  let q = '';
  let newKind = 'folder';
  let openBots = '';        // the source whose bots are being chosen
  let msg = '';
  let err = '';             // what an action answered
  let loadErr = '';
  let busy = '';
  let turn = 0;

  function css() {
    if ($('me-css')) return;
    const s = document.createElement('style');
    s.id = 'me-css';
    s.textContent = `.me-bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:8px 0 12px}
.me-bar input[type=text],.me-bar input[type=search]{flex:1 1 200px;min-width:0}
.me-note{color:var(--muted);font-size:12px}
.me-list{list-style:none;margin:0;padding:0}
.me-item{display:flex;flex-wrap:wrap;gap:8px;align-items:flex-start;padding:10px 0;border-bottom:1px solid var(--line)}
.me-main{flex:1 1 260px;min-width:0;overflow-wrap:anywhere}
.me-act{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.me-chip{display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:700;background:var(--surface-2);color:var(--ink-soft);margin-right:4px}
.me-chip[hidden]{display:none}
.me-chip.warn{color:var(--warning-ink)}
.me-chip.bad{background:var(--critical-soft);color:var(--critical-ink)}
.me-bots{flex-basis:100%;background:var(--surface-2);border-radius:8px;padding:10px 12px;display:flex;flex-wrap:wrap;gap:6px 16px;align-items:center}
.me-set{display:grid;grid-template-columns:minmax(0,1fr) minmax(90px,180px);gap:4px 14px;align-items:center;padding:10px 0;border-bottom:1px solid var(--line)}
.me-set input:not([type=checkbox]){width:100%;box-sizing:border-box}
.me-set input[type=checkbox]{justify-self:end}
.me-empty{color:var(--muted);padding:14px 0}
#memory input:not([type=checkbox]),#memory select{background:var(--surface-2);color:var(--ink);border:1px solid var(--line);border-radius:7px;padding:7px 10px;font-size:13px;max-width:100%}`;
    document.head.appendChild(s);
  }

  const botName = (id) => { const b = bots.find((x) => x.id === id); return b ? b.name : 'bot ' + id; };
  const kindName = (k) => SOURCE_KINDS[k] || k;
  const opt = (v, label, on) => `<option value="${E(v)}"${on ? ' selected' : ''}>${E(label)}</option>`;
  const btn = (act, label, data, off) => `<button class="btn" data-me="${act}"${data || ''}${off ? ' disabled' : ''}>${label}</button>`;
  const id = (v) => ` data-id="${E(v)}"`;

  function memoriesHtml() {
    const kindOf = (k) => (MEMORY_KINDS.find((x) => x[0] === k) || ['', k || 'fact'])[1];
    const list = found || (entries || []).filter((m) => m.status !== 'rejected').sort((a, b) => (a.status === 'pending' ? 0 : 1) - (b.status === 'pending' ? 0 : 1) || b.id - a.id);
    const rows = list.map((m) => `<li class="me-item"><div class="me-main">${E(m.content)}<br><span class="me-chip">${E(kindOf(m.kind))}</span>${m.status === 'pending' ? '<span class="me-chip warn">waiting for you</span>' : ''}${found && m.shared ? '<span class="me-chip">every bot</span>' : ''}</div>
      <div class="me-act">${m.status === 'pending' ? btn('approve', 'Approve', id(m.id)) + btn('reject', 'Reject', id(m.id)) : btn('forget', 'Delete', id(m.id) + (m.shared ? ' data-scope="shared"' : ''))}</div></li>`).join('');
    const none = found ? 'No memory matches that.' : entries === null ? 'Loading…' : 'Nothing remembered here yet.';
    return `<div class="me-bar"><label class="me-note" for="me-scope">Whose</label><select id="me-scope">${opt('shared', 'Every bot', scope === 'shared')}${bots.map((b) => opt(b.id, b.name, scope === String(b.id))).join('')}</select>
        <input id="me-q" type="search" placeholder="Search by meaning" aria-label="Search memories" value="${E(q)}">${btn('search', 'Search')}${found ? btn('clear', 'Show all') : ''}</div>
      <ul class="me-list">${rows || `<li class="me-empty">${none}</li>`}</ul>
      <h3>Add a memory</h3><div class="me-bar"><input id="me-new" type="text" maxlength="2000" placeholder="Something to remember" aria-label="New memory"><select id="me-kind" aria-label="Kind">${MEMORY_KINDS.map((k) => opt(k[0], k[1])).join('')}</select>${btn('add', 'Add')}</div>
      <p class="me-note">${scope === 'shared' ? 'Goes to every bot and every model.' : 'Only for ' + E(botName(Number(scope))) + ', whichever model it uses.'}</p>`;
  }

  function whoReads(s) {
    if (s.bots == null) return 'Every bot';
    return s.bots.length ? 'Only ' + s.bots.map(botName).join(', ') : 'No bot, only you';
  }

  function sourceRow(s) {
    const st = s.status || {};
    const place = s.path || s.repo || s.url || '';
    const state = busy === s.id || st.stage === 'fetching' || st.stage === 'ingesting' ? 'Reading…'
      : st.stage === 'failed' ? `<span class="me-chip bad">failed</span> ${E(st.error)}` : `Read ${E(when(s.last_sync))}, ${E(s.kept || 0)} piece${s.kept === 1 ? '' : 's'} kept`;
    const picker = openBots !== s.id ? '' : `<div class="me-bots" role="group" aria-label="Who may read it">
      <label><input type="radio" name="me-who" value="all"${s.bots == null ? ' checked' : ''}> Every bot</label><label><input type="radio" name="me-who" value="some"${s.bots != null ? ' checked' : ''}> Only these (none ticked: no bot)</label>
      ${bots.map((b) => `<label><input type="checkbox" class="me-bot" value="${E(b.id)}"${(s.bots || []).includes(b.id) ? ' checked' : ''}> ${E(b.name)}</label>`).join('')}
      ${btn('who-save', 'Save', id(s.id))}${btn('who-close', 'Cancel')}</div>`;
    return `<li class="me-item"><div class="me-main"><b>${E(s.label)}</b> <span class="me-chip">${E(kindName(s.kind))}</span>${s.enabled ? '' : '<span class="me-chip warn">off</span>'}
        ${place && place !== s.label ? `<br><span class="me-note">${E(place)}</span>` : ''}<br><span class="me-note">${state}. Read by: ${E(whoReads(s))}</span></div>
      <div class="me-act">${btn('who', 'Who may read it', id(s.id))}${btn('sync', 'Read now', id(s.id), !!busy)}${btn('toggle', s.enabled ? 'Turn off' : 'Turn on', id(s.id))}${s.kind === 'notes' ? '' : btn('remove', 'Remove', id(s.id))}</div>${picker}</li>`;
  }

  function sourcesHtml() {
    const extra = newKind === 'folder' ? [['glob', 'Which files (blank: Markdown and text)']] : newKind === 'web' ? [['selector', 'Part of the page, e.g. #main (optional)']] : [];
    const fields = (kinds[newKind] || []).map((f) => [f, FIELD[f] || f]).concat(extra);
    return `<p class="me-note">What bots can look up. A bot other people can talk to can repeat anything it may read, so limit private sources to the bots that need them.</p>
      <ul class="me-list">${sources === null ? '<li class="me-empty">Loading…</li>' : sources.map(sourceRow).join('')}</ul>
      <h3>Add a source</h3><div class="me-bar"><select id="me-src-kind" aria-label="Kind of source">${Object.keys(kinds).map((k) => opt(k, kindName(k), k === newKind)).join('')}</select>
        ${fields.map((f) => `<input type="text" class="me-field" data-field="${E(f[0])}" placeholder="${E(f[1])}" aria-label="${E(f[1])}">`).join('')}
        <input type="text" id="me-src-label" placeholder="Name (optional)" aria-label="Name">
        <select id="me-src-who" aria-label="Who may read it">${opt('none', 'No bot yet')}${opt('all', 'Every bot')}</select>${btn('src-add', 'Add')}</div>
      ${folder ? `<p class="me-note">Your own notes go in <b>${E(folder.path)}</b>, folder “notes”. ${btn('vault', 'Update the Markdown copy')}</p>` : ''}`;
  }

  function goalsHtml() {
    const g = (goals || []).map((x) => `<li class="me-item"><div class="me-main">${E(x.text)}${x.status === 'active' ? '' : ` <span class="me-chip">${E(x.status)}</span>`}</div><div class="me-act">
        ${x.status === 'done' ? btn('goal', 'Reopen', id(x.id) + ' data-to="active"') : btn('goal', 'Done', id(x.id) + ' data-to="done"') + btn('goal', x.status === 'paused' ? 'Resume' : 'Pause', id(x.id) + ` data-to="${x.status === 'paused' ? 'active' : 'paused'}"`)}${btn('goal-del', 'Delete', id(x.id))}</div></li>`).join('');
    const r = (rules || []).map((x) => `<li class="me-item"><div class="me-main"><b>${E(x.tool)}</b>: ${E(x.rule)}<br><span class="me-chip${x.priority === 'critical' ? ' bad' : ''}">${E(x.priority)}</span></div><div class="me-act">${btn('rule-del', 'Delete', id(x.id))}</div></li>`).join('');
    return `<h3>Goals</h3><p class="me-note">What you are working towards. Every agent sees the open ones.</p><ul class="me-list">${g || '<li class="me-empty">No goals yet.</li>'}</ul>
      <div class="me-bar"><input id="me-goal" type="text" maxlength="500" placeholder="A goal" aria-label="New goal">${btn('goal-add', 'Add')}</div>
      <h3>Tool rules</h3><p class="me-note">What an agent must do or never do with a tool. Critical and high ones are in every prompt. They guide the agent; to block a tool for certain, use Permissions.</p><ul class="me-list">${r || '<li class="me-empty">No rules yet.</li>'}</ul>
      <div class="me-bar"><input id="me-rule-tool" type="text" placeholder="Tool, e.g. run_shell" aria-label="Tool"><input id="me-rule" type="text" maxlength="500" placeholder="The rule" aria-label="Rule"><select id="me-rule-pri" aria-label="Priority">${opt('critical', 'Critical')}${opt('high', 'High')}${opt('normal', 'Normal')}</select>${btn('rule-add', 'Add')}</div>`;
  }

  function settingsHtml() {
    if (!over) return '<p class="me-empty">Loading…</p>';
    const rows = SETTINGS.map(([k, label, help]) => {
      const v = over.settings[k];
      const box = typeof v === 'boolean' ? `<input type="checkbox" id="me-s-${k}" data-set="${k}"${v ? ' checked' : ''}>`
        : `<input type="${typeof v === 'number' ? 'number' : 'text'}" id="me-s-${k}" data-set="${k}" value="${E(v)}"${typeof v === 'number' ? ' min="0" step="any"' : ''}>`;
      return `<div class="me-set"><label for="me-s-${k}">${E(label)}<br><span class="me-note">${E(help)}</span></label>${box}</div>`;
    }).join('');
    const by = over.embedder === 'hash-tfidf' ? 'by shared words, because no embedding model is running' : 'by meaning, with ' + E(over.embedder);
    return `<p class="me-note">Memories are matched ${by}. Changes are saved as you make them.</p>${rows}`;
  }

  function render() {
    const root = $('me-root');
    if (!root) return;
    const focus = document.activeElement && root.contains(document.activeElement) ? document.activeElement.id : '';
    root.innerHTML = `<div class="segmented" role="tablist">${TABS.map((t) => `<button role="tab" id="me-tab-${t[0]}" aria-selected="${t[0] === tab}" class="${t[0] === tab ? 'active' : ''}" data-me="tab" data-id="${t[0]}">${E(t[1])}</button>`).join('')}</div>
      <p class="me-chip bad" id="me-alert" role="alert"${err || loadErr ? '' : ' hidden'}>${E(err || loadErr)}</p>${msg ? `<p class="me-note" role="status">${E(msg)}</p>` : ''}
      <div>${tab === 'memories' ? memoriesHtml() : tab === 'sources' ? sourcesHtml() : tab === 'goals' ? goalsHtml() : settingsHtml()}</div>`;
    if (focus && $(focus)) { try { $(focus).focus(); } catch (_) {} }
  }

  async function load() {
    if (!$('me-root')) return;
    const mine = ++turn;
    try {
      const parts = { memories: ['/api/memory/entries?scope=' + encodeURIComponent(scope)], sources: ['/api/memory/sources', '/api/memory/source-kinds', '/api/memory/vault'],
        goals: ['/api/memory/goals?all=true', '/api/memory/tool-rules'], settings: ['/api/memory'] }[tab];
      const at = tab;
      const got = await Promise.all([api('/api/bots')].concat(parts.map((p) => api(p))));
      if (mine !== turn) return;        // a newer load is on its way
      bots = got[0].map((b) => ({ id: b.id, name: b.name || 'bot ' + b.id }));
      if (at === 'memories') entries = got[1];
      if (at === 'sources') { sources = got[1]; kinds = got[2]; folder = got[3]; }
      if (at === 'goals') { goals = got[1]; rules = got[2]; }
      if (at === 'settings') over = got[1];
      loadErr = '';
    } catch (e) { if (mine === turn) loadErr = errText(e); else return; }
    render();
  }

  const send = (path, method, body) => api(path, { method, ...(body ? { body: JSON.stringify(body) } : {}) });
  const val = (i) => String(($(i) || {}).value || '').trim();

  async function act(what, el) {
    const key = encodeURIComponent(el.dataset.id || '');
    const s = (sources || []).find((x) => x.id === el.dataset.id);
    if (what === 'tab') { tab = el.dataset.id; msg = ''; err = ''; found = null; render(); return load(); }
    if (what === 'clear') { found = null; q = ''; return render(); }
    if (what === 'who') { openBots = openBots === el.dataset.id ? '' : el.dataset.id; return render(); }
    if (what === 'who-close') { openBots = ''; return render(); }
    if (what === 'forget' && !window.confirm('Delete this memory? This cannot be undone.')) return;
    if (what === 'remove' && !window.confirm(`Remove the source "${s ? s.label : ''}"? ABP forgets what it read from it. The original is not touched.`)) return;
    if (what === 'goal-del' && !window.confirm('Delete this goal?')) return;
    if (what === 'rule-del' && !window.confirm('Delete this rule? Agents will no longer be told about it.')) return;
    msg = '';
    err = '';
    let made = null;
    try {
      if (what === 'search') {
        q = val('me-q');
        if (!q) { found = null; return render(); }
        found = (await api('/api/memory/search?limit=30&q=' + encodeURIComponent(q) + (scope === 'shared' ? '' : '&instance_id=' + encodeURIComponent(scope)))) || [];
        return render();
      }
      if (what === 'add') {
        const content = val('me-new');
        if (!content) return;
        const shared = scope === 'shared';
        const r = await send('/api/memory/entries', 'POST', { content, kind: val('me-kind'), shared, ...(shared ? {} : { instance_id: Number(scope) }) });
        msg = r.duplicate ? 'That was already remembered.' : r.approved ? 'Remembered.' : 'Added. It waits for your approval in the list.';
        found = null;
      }
      if (what === 'approve') await send(`/api/memory/entries/${key}/approve`, 'POST');
      if (what === 'reject') await send(`/api/memory/entries/${key}/reject`, 'POST');
      if (what === 'forget') { await send(`/api/memory/entries/${key}?scope=${encodeURIComponent(el.dataset.scope || scope)}`, 'DELETE'); if (found) found = found.filter((m) => String(m.id) !== el.dataset.id); }
      if (what === 'toggle' && s) await send(`/api/memory/sources/${key}`, 'PATCH', { enabled: !s.enabled });
      if (what === 'who-save') {
        const root = $('me-root');
        const all = (root.querySelector('input[name="me-who"]:checked') || {}).value === 'all';
        await send(`/api/memory/sources/${key}`, 'PATCH', { bots: all ? null : [...root.querySelectorAll('.me-bot:checked')].map((c) => Number(c.value)) });
        openBots = '';
        msg = 'Saved. It applies from each bot\'s next look-up.';
      }
      if (what === 'remove') await send(`/api/memory/sources/${key}`, 'DELETE');
      if (what === 'sync') await sync(el.dataset.id);
      if (what === 'src-add') {
        const body = { kind: newKind, label: val('me-src-label'), bots: val('me-src-who') === 'all' ? null : [] };
        $('me-root').querySelectorAll('.me-field').forEach((f) => { if (f.value.trim()) body[f.dataset.field] = f.value.trim(); });
        made = await send('/api/memory/sources', 'POST', body);
        if (body.bots) openBots = made.id;
        await load();
        await sync(made.id);
      }
      if (what === 'vault') { await send('/api/memory/vault/sync', 'POST'); msg = 'The Markdown copy is up to date.'; }
      if (what === 'goal-add') { if (!val('me-goal')) return; await send('/api/memory/goals', 'POST', { text: val('me-goal') }); }
      if (what === 'goal') { const g = goals.find((x) => x.id === el.dataset.id); await send('/api/memory/goals', 'POST', { id: g.id, text: g.text, status: el.dataset.to }); }
      if (what === 'goal-del') await send(`/api/memory/goals/${key}`, 'DELETE');
      if (what === 'rule-add') await send('/api/memory/tool-rules', 'POST', { tool: val('me-rule-tool'), rule: val('me-rule'), priority: val('me-rule-pri') });
      if (what === 'rule-del') await send(`/api/memory/tool-rules/${key}`, 'DELETE');
    } catch (e) {
      err = errText(e);
      if (what === 'sync' || (what === 'src-add' && made)) return load();
      return complain();
    }
    return load();
  }

  function complain() {              // without redrawing, so what was typed stays
    const a = $('me-alert');
    if (!a) return render();
    a.textContent = err;
    a.hidden = false;
  }

  async function sync(sid) {
    busy = sid;
    render();
    try {
      const r = await send(`/api/memory/sources/${encodeURIComponent(sid)}/sync`, 'POST');
      if (r.stage === 'completed') msg = `Read ${r.items} item(s): ${r.added} new, ${r.changed} changed, ${r.removed} gone.`;
      else err = 'It could not be read: ' + (r.error || r.stage);
    } finally { busy = ''; }
  }

  async function saveSetting(el) {
    const k = el.dataset.set;
    const old = over.settings[k];
    const v = el.type === 'checkbox' ? el.checked : el.type === 'number' ? (el.value.trim() === '' ? NaN : Number(el.value)) : el.value.trim();
    msg = '';
    err = '';
    if (Number.isNaN(v)) { err = 'That setting needs a number.'; return complain(); }
    if (v === old) return;
    try { over.settings = await send('/api/memory/settings', 'PUT', { [k]: v }); msg = 'Saved.'; } catch (e) { err = 'Not saved: ' + errText(e); }
    render();
  }

  function init() {
    const root = $('me-root');
    if (!root || !window.ABP || !window.ABP.whenShown) return;
    css();
    render();
    root.addEventListener('click', (ev) => { const el = ev.target.closest('[data-me]'); if (el) act(el.dataset.me, el); });
    root.addEventListener('keydown', (ev) => {
      if (ev.key !== 'Enter' || ev.target.tagName !== 'INPUT' || ev.target.dataset.set) return;
      const go = ev.target.closest('.me-bar');
      const b = go && go.querySelector('[data-me]');
      if (b) { ev.preventDefault(); b.click(); }
    });
    root.addEventListener('change', (ev) => {
      const t = ev.target;
      if (t.dataset.set) return saveSetting(t);
      if (t.id === 'me-scope') { scope = t.value; entries = null; found = null; render(); return load(); }
      if (t.id === 'me-src-kind') { newKind = t.value; return render(); }
      if (t.classList.contains('me-bot')) { const some = root.querySelector('input[name="me-who"][value="some"]'); if (some) some.checked = true; }
    });
    window.ABP.whenShown('memory', () => load());
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})(typeof api === 'function' ? api : null);
