// Coordination panel: the work board that keeps ABP's agents from racing, duplicating work or sitting idle. Shows which
// board is in use (AgentSentinel's or ABP's own), per board the task counts, who holds which files and resources,
// leases about to run out, idle agents and tasks that are blocked with the reason, plus a filterable task list.
// Beside the boards, a card shows the capacity governor (cloud-led / hybrid / local-only) with a way to pin it by hand.
// A conductor card lists the push queue (green integration branches) with Approve / Reject; approving never pushes.
// Otherwise read-only. This file is identical in the dashboard (bot/dashboard/static/) and the desktop app (desktop-app/ui/);
// tests/test_coordination_panel.py fails if the two differ. It uses the page's own api() and esc(), and draws into #co-root.
(function (api) {
  'use strict';
  if (typeof api !== 'function') return;
  const $ = (id) => document.getElementById(id);
  const E = (s) => (typeof esc === 'function' ? esc(s) : String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])));
  const errText = (e) => { if (window.ABP && ABP.unitUnavailable && ABP.unitUnavailable(e)) return 'This module is not loaded.'; let m = e && e.message ? e.message : String(e); try { m = JSON.parse(m).detail || m; } catch (_) {} return m; };
  const STATES = ['open', 'claimed', 'running', 'review', 'blocked', 'done', 'failed', 'cancelled'];
  const when = (ms) => (ms ? new Date(ms).toLocaleTimeString() : '-');
  const left = (ms) => (ms == null ? '-' : (ms < 0 ? 'expired' : Math.round(ms / 1000) + ' s'));
  let f = { board: '', state: '' };
  let data = null;      // {backend, enabled, summary}
  let tasks = null;     // {tasks}
  let cap = null;       // {state, mode, auto, override, probe} from /api/capacity/state
  let packList = [];    // handoff packs, newest first, from /api/capacity/handoff
  let cond = null;      // {queue, escalations, integrations} from /api/conductor/status
  let loading = false;
  let err = '';         // why the board could not be read
  let actErr = '';      // why the last button did not work; stays until the next one

  function css() {
    if ($('co-css')) return;
    const s = document.createElement('style');
    s.id = 'co-css';
    s.textContent = `.co-bar{display:flex;flex-wrap:wrap;gap:6px;align-items:center;margin:6px 0 10px}
.co-note{color:var(--muted);font-size:12px}
.co-scroll{overflow-x:auto}
.co-table{width:100%;border-collapse:collapse;font-size:12.5px}
.co-table th{text-align:left;color:var(--muted);font-weight:600;padding:6px;border-bottom:1px solid var(--line);white-space:nowrap}
.co-table td{padding:6px;border-bottom:1px solid var(--line);vertical-align:top}
.co-chip{display:inline-block;padding:1px 8px;margin:1px 2px;border-radius:999px;font-size:11px;font-weight:700;background:var(--surface-2);color:var(--ink-soft)}
.co-chip.bad{background:var(--critical-soft);color:var(--critical-ink)}
.co-chip.run{background:var(--surface-2);color:var(--warning-ink)}
.co-card{background:var(--surface-2);border-radius:8px;padding:10px 12px;margin:8px 0}
.co-mono{font-family:ui-monospace,monospace;word-break:break-all}
.co-empty{color:var(--muted);text-align:center;padding:18px}`;
    document.head.appendChild(s);
  }

  const chip = (st, n) => `<span class="co-chip ${(st === 'failed' || st === 'blocked') ? 'bad' : (st === 'running' || st === 'claimed') ? 'run' : ''}">${E(st)}${n != null ? ' ' + E(n) : ''}</span>`;

  function boardCard(name, b) {
    const counts = STATES.filter((s) => (b.counts || {})[s]).map((s) => chip(s, b.counts[s])).join('') || '<span class="co-note">no tasks</span>';
    const holders = (b.holders || []).length
      ? `<div class="co-scroll"><table class="co-table"><thead><tr><th>Resource</th><th>Held by</th><th>Task</th><th>Lease ends</th></tr></thead><tbody>${b.holders.map((h) =>
        `<tr><td class="co-mono">${E(h.resource)}${h.mode === 'shared' ? ' (shared)' : ''}</td><td>${E(h.owner || h.agent || '')}</td><td>${E(h.title || h.task || '')}</td><td>${E(when(h.lease_until))}</td></tr>`).join('')}</tbody></table></div>`
      : '<p class="co-note">Nothing locked.</p>';
    const blocked = (b.blocked || []).length
      ? `<p class="co-note">Waiting:</p><ul>${b.blocked.map((t) => `<li><b>${E(t.title)}</b> - ${E(blockWhy(t))}</li>`).join('')}</ul>` : '';
    const expiring = (b.expiring || []).length
      ? `<p class="co-note">Leases running out:</p><ul>${b.expiring.map((t) => `<li>${E(t.title)} (${E(t.owner || '')}) in ${E(left(t.in_ms))}</li>`).join('')}</ul>` : '';
    const idle = (b.idle_agents || []).length ? `<p class="co-note">Idle agents: ${b.idle_agents.map((a) => E(a)).join(', ')}</p>` : '';
    return `<div class="co-card"><h3>${E(name)}</h3><div>${counts}</div>${holders}${blocked}${expiring}${idle}</div>`;
  }

  function capacityCard() {
    if (!cap) return '';
    const a = cap.auto || {};
    const o = cap.override;
    const bad = cap.state !== 'cloud-led';
    const until = (ms) => (ms ? ' until ' + new Date(ms * 1000).toLocaleString() : '');
    const why = o ? 'pinned by ' + E(o.actor) + until(o.expires_at) + (o.reason ? ' - ' + E(o.reason) : '')
      : (a.state !== 'cloud-led' ? E(a.reason) + until(a.until) : 'automatic');
    const opts = ['auto', 'cloud-led', 'hybrid', 'local-only'].map((s) => `<option value="${s}"${o && o.state === s ? ' selected' : ''}>${s}</option>`).join('');
    const pr = cap.probe || {};
    const last = pr.last ? (pr.last.ok ? 'answered' : (pr.last.status || 'failed')) + ' ' + new Date(pr.last.ts * 1000).toLocaleTimeString() : 'none yet';
    const probe = bad && pr.enabled
      ? `<p class="co-note">Recovery probe: last ${E(last)}${pr.next_at ? ', next ' + new Date(pr.next_at * 1000).toLocaleTimeString() : ''}; ${pr.last_hour || 0}/${pr.max_per_hour || 0} this hour. <button class="btn" data-co="cap-probe">Probe now</button></p>`
      : '';
    const packs = packList.length
      ? `<p class="co-note">Handoff packs: ${packList.slice(0, 5).map((p) => E(p.task_id.slice(0, 8)) + ' ' + E(p.status || '') + (p.model ? ' on ' + E(p.model) : '')).join('; ')}${packList.length > 5 ? ' ...' : ''}</p>`
      : '';
    return `<div class="co-card"><h3>Capacity</h3><p><span class="co-chip ${bad ? 'bad' : ''}">${E(cap.state)}</span> <span class="co-note">${why}</span></p>
      <div class="co-bar"><select id="co-cap-state" aria-label="Capacity state">${opts}</select>
      <button class="btn" data-co="cap-set">Pin</button><button class="btn" data-co="cap-clear">Back to automatic</button></div>
      <p class="co-note">New work follows this state: local-only uses local models only, hybrid keeps hard tasks on cloud models. Work already running is not interrupted.</p>${probe}${packs}</div>`;
  }

  function conductorCard() {
    if (!cond) return '';
    const q = (cond.queue || {}).awaiting_approval || [];
    const esc = cond.escalations || [];
    const ints = (cond.integrations || []).slice(0, 3);
    const rows = q.map((e) => `<tr><td class="co-mono">${E(e.branch)}</td><td class="co-mono">${E((e.head_sha || '').slice(0, 10))}</td><td>${E((e.flaky || []).length)} flaky</td>
      <td><button class="btn" data-co="cond-approve" data-id="${E(e.id)}">Approve</button> <button class="btn" data-co="cond-reject" data-id="${E(e.id)}">Reject</button></td></tr>`).join('');
    const table = q.length ? `<div class="co-scroll"><table class="co-table"><thead><tr><th>Branch</th><th>Commit</th><th>Flakes</th><th></th></tr></thead><tbody>${rows}</tbody></table></div>` : '<p class="co-note">Nothing waits for approval.</p>';
    const escs = esc.length ? `<p class="co-note">Escalated: ${esc.slice(0, 5).map((e) => E(e.reason)).join('; ')}</p>` : '';
    const last = ints.length ? `<p class="co-note">Integrations: ${ints.map((i) => E(i.branch) + ' ' + E(i.status)).join('; ')}</p>` : '';
    return `<div class="co-card"><h3>Local conductor: push queue</h3>${table}${escs}${last}
      <p class="co-note">Approving records the decision; it does not push. Models: local only.</p></div>`;
  }

  // A button's request: a failure stays on the screen, the refresh that follows does not wipe it.
  function act(what, path, body) {
    actErr = '';
    return api(path, { method: 'POST', body: JSON.stringify(body) }).catch((e) => { actErr = what + ' did not work: ' + errText(e); }).finally(load);
  }

  function blockWhy(t) {
    if (t.reason === 'deps') return 'waiting for ' + (t.waiting_for || []).length + ' task(s) to finish';
    if (t.reason === 'locks') return 'locked by ' + (t.holders || []).map((h) => (h.agent || h.owner || '?') + (h.title ? ' (' + h.title + ')' : '')).join(', ');
    if (t.reason === 'needs') return 'no live agent has ' + (t.needs || []).join(', ');
    return t.reason || '';
  }

  function render() {
    const root = $('co-root');
    if (!root) return;
    const keep = document.activeElement && document.activeElement.id;
    const d = data;
    const boards = d && d.summary && d.summary.boards ? Object.keys(d.summary.boards).sort() : [];
    const ag = d && d.summary && d.summary.agents ? d.summary.agents : {};
    const head = d
      ? `<p><span class="co-chip">${E(d.backend === 'sentinel' ? 'AgentSentinel board' : 'ABP local board')}</span>${d.enabled ? '' : ' <span class="co-chip bad">sub-agent coordination off</span>'}
         <span class="co-note"> ${E((ag.idle || []).length)} idle agent(s), ${E((ag.gone || []).length)} gone</span></p>` : '';
    const shown = boards.filter((n) => !f.board || n === f.board);
    const cards = shown.length ? shown.map((n) => boardCard(n, d.summary.boards[n])).join('') : `<p class="co-empty">${d ? 'No work on the board yet. Sub-agents and swarm runs appear here as they start.' : err ? 'The board could not be read. This page keeps trying.' : 'Loading…'}</p>`;
    const rows = ((tasks && tasks.tasks) || []).map((t) => `<tr><td>${chip(t.state)}</td><td>${E(t.title)}<br><span class="co-note co-mono">${E(t.board)}</span></td><td>${E(t.owner || '-')}</td><td>${E(t.attempts)} of ${E(t.max_attempts)}</td><td>${E(t.note || '')}</td></tr>`).join('');
    root.innerHTML = (err ? `<p class="cardnote">Coordination unavailable: ${E(err)}</p>` : '') +
      (actErr ? `<p class="cardnote" role="alert"><span class="co-chip bad">not done</span> ${E(actErr)}</p>` : '') + head +
      `<div class="co-bar"><select id="co-board" aria-label="Board"><option value="">All boards</option>${boards.map((b) => `<option value="${E(b)}"${f.board === b ? ' selected' : ''}>${E(b)}</option>`).join('')}</select>
        <select id="co-state" aria-label="State"><option value="">Any state</option>${STATES.map((s) => `<option value="${s}"${f.state === s ? ' selected' : ''}>${s}</option>`).join('')}</select>
        <button class="btn" data-co="apply">Apply</button><button class="btn" data-co="refresh">Refresh</button></div>` +
      capacityCard() + conductorCard() + cards + `<h3>Tasks</h3><div class="co-scroll"><table class="co-table"><thead><tr><th>State</th><th>Task</th><th>Owner</th><th title="How often its agent stopped answering and the task was handed out again, and how often that may happen">Restarts</th><th>Note</th></tr></thead><tbody>${rows || `<tr><td colspan="5" class="co-empty">${tasks ? 'No tasks match.' : '-'}</td></tr>`}</tbody></table></div>`;
    if (keep && $(keep)) { try { $(keep).focus(); } catch (_) {} }
  }

  async function load() {
    if (!$('co-root') || loading) return;
    loading = true;
    try {
      const p = new URLSearchParams({ limit: '200' });
      if (f.board) p.set('board', f.board);
      if (f.state) p.set('state', f.state);
      const [s, t] = await Promise.all([api('/api/coordination/summary'), api('/api/coordination/tasks?' + p.toString())]);
      data = s; tasks = t; err = '';
      try { cap = await api('/api/capacity/state'); } catch (_) { cap = null; }
      try { packList = ((await api('/api/capacity/handoff?limit=10')) || {}).packs || []; } catch (_) { packList = []; }
      try { cond = await api('/api/conductor/status'); } catch (_) { cond = null; }
    } catch (e) {
      err = errText(e);
    } finally {
      loading = false;
      render();
    }
  }

  function init() {
    const root = $('co-root');
    if (!root) return;
    css();
    render();
    root.addEventListener('click', (ev) => {
      const el = ev.target.closest('[data-co]');
      if (!el) return;
      if (el.dataset.co === 'cap-set' || el.dataset.co === 'cap-clear') {
        const st = el.dataset.co === 'cap-clear' ? 'auto' : (($('co-cap-state') || {}).value || 'auto');
        if (st === 'auto') act('Going back to automatic', '/api/capacity/clear', {});
        else act('Pinning ' + st, '/api/capacity/override', { state: st, reason: 'set on the Coordination page' });
        return;
      }
      if (el.dataset.co === 'cond-approve' || el.dataset.co === 'cond-reject') {
        const verb = el.dataset.co === 'cond-approve' ? 'approve' : 'reject';
        act(verb === 'approve' ? 'Approving' : 'Rejecting', '/api/conductor/queue/' + encodeURIComponent(el.dataset.id) + '/' + verb, { by: 'owner (dashboard)', note: '' });
        return;
      }
      if (el.dataset.co === 'cap-probe') {
        act('The probe', '/api/capacity/probe', { force: true });
        return;
      }
      if (el.dataset.co === 'apply') f = { board: ($('co-board') || {}).value || '', state: ($('co-state') || {}).value || '' };
      load();
    });
    window.ABP.whenShown('coordination', () => load(), { every: 5000 });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})(typeof api === 'function' ? api : null);
