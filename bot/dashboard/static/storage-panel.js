// Storage panel: the ABP File Server (bot/fileserver). Tabs:
//   Overview   the file server (start/stop, its web and WebDAV addresses), the machine (CPU, memory), alerts, events
//   Array      data disks and parity: set up, status (protected, pending, warnings, errors), sync / scrub / rebuild
//   Shares     user shares and folder shares: cache, allocation, split level, access, users; SMB/NFS commands; pools
//   Users      file-server users; share links
//   Disks      every drive: health, SMART, temperature, failure risk with reasons; volumes
//   Search     the content index: search by words / meaning, duplicates, index now
//   Jobs       remotes, transfer jobs (copy / mirror / two-way), backups (encrypted, deduplicated) with restore
//   Apps       one-click containers on the shares (Jellyfin, Nextcloud, Immich, Syncthing...)
//   Recovery   files agents removed (restore, or purge after retention); the state backup's last run and last drill;
//              a plain copy (copy now, or every day when turned on, pruned to the keep counts, never to C:)
// Identical in the dashboard (bot/dashboard/static/) and the desktop app (desktop-app/ui/); tests/test_fileserver.py
// fails if the two differ. It uses the page's own api(), esc() and showToast(), and draws into #stp-root.
(function (api) {
  'use strict';
  if (typeof api !== 'function') return;
  const $ = (id) => document.getElementById(id);
  const E = (s) => (typeof esc === 'function' ? esc(s) : String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])));
  const toast = (m, t) => (typeof showToast === 'function' ? showToast(m, t) : console.log(m));
  const errText = (e) => { if (window.ABP && ABP.unitUnavailable && ABP.unitUnavailable(e)) return 'This module is not loaded.'; let m = e && e.message ? e.message : String(e); try { const d = JSON.parse(m).detail; m = d || m; } catch (_) {} return typeof m === 'string' ? m : JSON.stringify(m); };
  const send = (path, method, body) => api(path, { method, body: body === undefined ? undefined : JSON.stringify(body) });
  const A = '/api/fileserver';
  const human = (n) => { n = +n || 0; const u = ['B', 'KB', 'MB', 'GB', 'TB', 'PB']; let i = 0; while (n >= 1024 && i < 5) { n /= 1024; i++; } return (i ? n.toFixed(1) : n) + ' ' + u[i]; };
  const when = (t) => (t ? new Date(t * 1000).toLocaleString() : 'never');
  const st = { tab: 'overview', busy: false, o: null, form: null };
  try { st.tab = localStorage.getItem('stp.tab') || 'overview'; } catch (_) {}
  const keep = (k, v) => { try { localStorage.setItem(k, v); } catch (_) {} };

  function css() {
    if ($('stp-css')) return;
    const s = document.createElement('style');
    s.id = 'stp-css';
    s.textContent = `.stp-tabs{display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px}.stp-tabs button.on{background:var(--accent-fill);color:#fff;border-color:var(--accent-fill)}
.stp-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(330px,1fr));gap:12px}
.stp-card{border:1px solid var(--line);border-radius:10px;padding:10px 12px;background:var(--surface);min-width:0;display:grid;gap:8px;align-content:start}
.stp-row{display:flex;flex-wrap:wrap;gap:6px;align-items:center}.stp-muted{color:var(--muted);font-size:12px}
.stp-table{width:100%;border-collapse:collapse;font-size:12.5px}.stp-table td,.stp-table th{padding:4px 6px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
.stp-mono{font-family:var(--font-mono,monospace);font-size:12px;white-space:pre-wrap;word-break:break-word}
.stp-log{font-family:var(--font-mono,monospace);font-size:12px;white-space:pre-wrap;background:var(--surface-2);border-radius:8px;padding:8px;max-height:260px;overflow:auto}
.stp-chip{display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:700;background:var(--surface-2);color:var(--ink-soft)}
.stp-chip.ok{background:var(--good-soft);color:var(--good-ink)}.stp-chip.warn{background:var(--warning-soft);color:var(--warning-ink)}.stp-chip.bad{background:var(--critical-soft);color:var(--critical-ink)}
.stp-form{display:grid;grid-template-columns:minmax(120px,170px) 1fr;gap:6px 10px;align-items:center}@media (max-width:640px){.stp-form{grid-template-columns:1fr}}
#stp-root input,#stp-root select,#stp-root textarea{background:var(--surface-2);color:var(--ink);border:1px solid var(--line);border-radius:6px;padding:5px 7px;font:inherit;font-size:12.5px;max-width:100%;min-width:0}
.stp-meter{height:7px;background:var(--surface-2);border-radius:4px;overflow:hidden}.stp-meter i{display:block;height:100%;background:var(--accent)}`;
    document.head.appendChild(s);
  }
  const chip = (cls, text) => `<span class="stp-chip ${cls}">${E(text)}</span>`;
  const meter = (used, total) => `<div class="stp-meter"><i style="width:${total ? Math.min(100, used / total * 100).toFixed(1) : 0}%"></i></div>`;

  async function follow(run, logId, say) {
    const el = $(logId);
    if (el) { el.style.display = ''; el.textContent = ''; }
    let seen = 0;
    for (;;) {
      const r = await api(`${A}/runs/${run.run}?since=${seen}`);
      seen = r.log_total;
      if (el && r.log.length) { el.textContent += (el.textContent ? '\n' : '') + r.log.join('\n'); el.scrollTop = el.scrollHeight; }
      if (r.done) {
        if (el) el.textContent += '\n' + (r.error ? `failed: ${r.error}` : say ? say(r.result) : `done: ${JSON.stringify(r.result).slice(0, 600)}`);
        if (r.error) toast(r.error, 'error'); else toast(`${run.title}: done`);
        return r;
      }
      await new Promise((ok) => setTimeout(ok, 1200));
    }
  }
  const runInto = async (p, logId, say) => { try { await follow(await p, logId, say); } catch (e) { toast(errText(e), 'error'); } st.o = null; };

  // ---- cold data tier and context vault (cards of the overview) ----
  const CATEGORY = { attachments: 'Chat attachments', logs: 'Rotated logs', support_bundles: 'Support bundles' };
  const CAPTURE = { compaction: 'Summaries of long conversations', turn_end: 'Results of finished turns', board: 'Task briefs and results', swarm: 'Swarm results', api_turns: 'Turns of API models', local_turns: 'Turns of local models' };
  function tierCard(t) {
    const files = (t.archived || {}).files || 0, last = t.last_scheduled_run, v = st.tier;
    const rows = v && (v.kind === 'scan' ? v.data.candidates : v.data);
    const list = !v ? '' : `<div class="stp-row"><b>${v.kind === 'scan' ? `${E(v.data.files)} file(s), ${human(v.data.bytes)} would move` : `${E(rows.length)} file(s) in the archive`}</b>
${v.kind === 'scan' && v.data.over_budget ? `<span class="stp-muted">${E(v.data.over_budget)} more wait for the next run</span>` : ''}<button class="btn ghost" id="stp-t-hide">Close</button></div>
<div style="max-height:260px;overflow:auto"><table class="stp-table">${rows.map((r) => `<tr><td class="stp-mono">${E(r.path)}</td><td>${human(r.size)}</td><td>${v.kind === 'scan' ? `${E(Math.round(r.age_days))} days old` : `<button class="btn ghost" data-trecall="${E(r.path)}">Bring back</button>`}</td></tr>`).join('') || '<tr><td class="stp-muted">none</td></tr>'}</table></div>
${v.kind === 'scan' && v.data.files ? `<div class="stp-row"><button class="btn" id="stp-t-apply">Move these ${E(v.data.files)} now</button></div>` : ''}`;
    return `<div class="stp-card"><b>Cold data tier</b>
<div>${t.enabled ? (t.ready ? chip('ok', 'on') : chip('warn', 'needs setup')) : chip('', 'off')} ${E(files)} file(s), ${human((t.archived || {}).bytes || 0)} moved to the archive</div>
${t.error && t.enabled ? `<div class="stp-muted">${E(t.error)}</div>` : ''}${last ? `<div class="stp-muted">Last daily run ${when(last.at)}: ${last.error ? E(last.error) : `${E(last.files || 0)} file(s), ${human(last.bytes || 0)}`}</div>` : ''}
<div class="stp-muted">Moves old files that are rarely opened to a folder on another drive. Each move is checked before the original goes, and an attachment comes back by itself when it is opened.</div>
<label class="stp-row"><input type="checkbox" id="stp-t-on"${t.enabled ? ' checked' : ''}> On</label>
<div class="stp-form"><label for="stp-t-dir">Archive folder</label><input id="stp-t-dir" value="${E(t.archive_dir)}" placeholder="a folder on another drive">
<label for="stp-t-at">Every day at</label><span class="stp-row"><input id="stp-t-at" type="time" value="${E((t.schedule || {}).daily_at || '')}"> <span class="stp-muted">empty: only when you press Move</span></span>
${Object.entries(t.categories || {}).map(([k, c]) => `<label><input type="checkbox" data-tcat="${E(k)}"${c.enabled ? ' checked' : ''}> ${E(CATEGORY[k] || k)} older than</label><span><input type="number" min="1" data-tdays="${E(k)}" value="${E(c.after_days)}" aria-label="${E(CATEGORY[k] || k)}: age in days" style="width:80px"> days</span>`).join('')}</div>
<div class="stp-row"><button class="btn" id="stp-t-save">Save</button><button class="btn ghost" id="stp-t-scan"${t.enabled && t.ready ? '' : ' disabled title="Switch it on first"'}>See what would move</button><button class="btn ghost" id="stp-t-index"${files ? '' : ' disabled'}>What is in the archive</button></div>${list}</div>`;
  }
  function vaultCard(cv) {
    const w = cv.switches || { enabled: cv.enabled, inject_for_local: true, capture: {} };
    const box = (key, on, label) => `<label class="stp-row"><input type="checkbox" data-cv="${E(key)}"${on ? ' checked' : ''}> ${E(label)}</label>`;
    return `<div class="stp-card"><b>Context vault</b><div>${cv.enabled ? chip('ok', 'on') : chip('', 'off')} ${E(cv.items)} item(s)${cv.hit_rate == null ? '' : ` · hit rate ${Math.round(cv.hit_rate * 100)}%`}</div>
<div class="stp-muted">Keeps what models worked out (decisions, plans, fixes) on this computer, so local models can use it later.</div>
${box('enabled', w.enabled, 'On')}${box('inject_for_local', w.inject_for_local, 'Give local models what fits their question')}
<details${st.cvOpen ? ' open' : ''} id="stp-cv-more"><summary>What is kept</summary>${Object.entries(w.capture).map(([k, on]) => box('capture.' + k, on, CAPTURE[k] || k)).join('')}</details>
${(cv.tiers || []).map((t) => `<div class="stp-muted">${E(t.name)}${t.volatile ? ' (RAM cache)' : ''}: ${E(t.items)} item(s), ${human(t.bytes)}${t.max_bytes ? ` of ${human(t.max_bytes)}` : ''}</div>${t.max_bytes ? meter(t.bytes, t.max_bytes) : ''}`).join('')}${cv.counters && Object.keys(cv.counters).length ? `<div class="stp-muted">captured ${E(cv.counters.captured || 0)}, deduped ${E(cv.counters.deduped || 0)}, promoted ${E(cv.counters.promoted || 0)}, demoted ${E(cv.counters.demoted || 0)}</div>` : ''}</div>`;
  }

  // ---- tabs ----
  async function overviewTab() {
    const o = st.o, s = o.server;
    const stats = await api(`${A}/stats`).catch(() => null);
    const cv = await api('/api/context-vault/status').catch(() => null);
    return `<div class="stp-grid"><div class="stp-card"><b>File server</b>
<div>${s.running ? chip('ok', 'running') : chip('', 'stopped')} port ${E(s.port)}</div>
${s.running ? `<div>Web: <a href="${E(s.urls.web)}" target="_blank" rel="noopener">${E(s.urls.web)}</a><br>WebDAV: <span class="stp-mono">${E(s.urls.webdav)}&lt;share&gt;</span></div>` : ''}
<div class="stp-row"><button class="btn" id="stp-srv">${s.running ? 'Stop' : 'Start'}</button><label class="stp-row"><input type="checkbox" id="stp-auto" ${o.settings.autostart ? 'checked' : ''}> start with ABP</label></div>
<div class="stp-muted">To reach it from the internet with HTTPS, add a site on the Hosting page that proxies to http://127.0.0.1:${E(s.port)}.</div></div>
${stats ? `<div class="stp-card"><b>This machine</b><div>CPU ${E(stats.cpu_percent)}% of ${E(stats.cpus)}</div>${meter(stats.cpu_percent, 100)}
<div>Memory ${human(stats.memory.used)} of ${human(stats.memory.total)}</div>${meter(stats.memory.used, stats.memory.total)}
<div class="stp-muted">Up ${Math.round(stats.uptime_s / 3600)} h · network ${human(stats.net.recv)} in, ${human(stats.net.sent)} out since boot</div></div>` : ''}
<div class="stp-card"><b>Alerts</b>${o.alerts.length ? o.alerts.map((a) => `<div>${chip('bad', 'ransomware?')} <b>${E(a.share)}</b> score ${E(a.score)} ${a.frozen ? '(frozen)' : ''}<div class="stp-muted">${E(a.detail.entropy_jumps)} files became random, ${E(a.detail.renamed_to_new_extensions)} renamed, notes: ${E((a.detail.ransom_notes || []).join(', ') || 'none')}</div></div>`).join('') : '<div class="stp-muted">none</div>'}
${o.frozen.length ? `<div>Frozen (read-only): ${E(o.frozen.join(', '))} <button class="btn ghost" id="stp-unfreeze">Unfreeze</button></div>` : ''}</div>
${o.tiering ? tierCard(o.tiering) : ''}
${cv ? vaultCard(cv) : ''}
<div class="stp-card"><b>Recent events</b><table class="stp-table">${o.events.map((e) => `<tr><td class="stp-muted">${when(e.at)}</td><td>${chip(e.level === 'info' ? '' : e.level === 'alert' ? 'bad' : 'warn', e.kind)}</td><td>${E(e.text)}</td></tr>`).join('') || '<tr><td class="stp-muted">nothing yet</td></tr>'}</table></div></div>`;
  }

  function arrayTab() {
    const a = st.o.array;
    const cfg = st.form && st.form.array;
    return `<div class="stp-grid"><div class="stp-card"><b>Array</b>${a.configured ? `
<div>${a.dual_parity ? 'Dual' : 'Single'} parity · ${E(a.block_kib)} KiB blocks · last sync ${when(a.last_sync)} · last scrub ${when(a.last_scrub)}</div>
${a.warnings.map((w) => `<div>${chip('warn', 'note')} ${E(w)}</div>`).join('')}
<table class="stp-table"><tr><th>Disk</th><th>State</th><th>Files</th><th>Protected</th><th>Space</th></tr>
${a.disks.map((d) => `<tr><td><b>${E(d.name)}</b><div class="stp-muted stp-mono">${E(d.path)}</div></td><td>${d.present ? chip('ok', 'ok') : chip('bad', 'missing')}</td><td>${E(d.files)}${d.unsynced ? ` <span class="stp-muted">(${E(d.unsynced)} unsynced)</span>` : ''}</td><td>${human(d.protected_bytes)}</td><td>${d.size ? `${human(d.size - d.free)} / ${human(d.size)}${meter(d.size - d.free, d.size)}` : ''}</td></tr>`).join('')}
${a.parity.map((p) => `<tr><td><b>${E(p.name)}</b> (${E(p.kind)})<div class="stp-muted stp-mono">${E(p.path)}</div></td><td>${p.present ? chip('ok', 'ok') : chip('warn', 'not built')}</td><td></td><td>${human(p.size)}</td><td>${p.free !== undefined ? human(p.free) + ' free' : ''}</td></tr>`).join('')}</table>
<div class="stp-row"><button class="btn" data-arr="sync">Sync parity</button><button class="btn ghost" data-arr="scrub">Scrub 10%</button><button class="btn ghost" data-arr="scrub100">Scrub all</button><button class="btn ghost" data-arr="fix">Repair damaged / missing files</button><button class="btn ghost" id="stp-a-changes">Count unsynced</button></div>
${a.errors.length ? `<div>${chip('bad', `${a.errors.length} corrupted block(s)`)} ${E(a.errors.slice(0, 5).map((x) => `${x.disk}/${x.path}`).join(', '))}</div>` : ''}
<div class="stp-row"><select id="stp-fix-disk"><option value="">Rebuild a disk onto a new drive…</option>${a.disks.map((d) => `<option>${E(d.name)}</option>`).join('')}</select><input id="stp-fix-target" placeholder="the new drive's folder"><button class="btn ghost" id="stp-fix-go">Rebuild</button></div>
<div class="stp-log" id="stp-a-log" style="display:none"></div>` : '<p class="cardnote">Not set up. Each data disk is a folder on its own drive (any size); parity goes on a drive at least as large as the largest data disk.</p>'}</div>
<div class="stp-card"><b>${a.configured ? 'Change the array' : 'Set up the array'}</b><div class="stp-form">
<label>Data disks</label><textarea id="stp-a-disks" rows="4" placeholder="d1=/mnt/disk1&#10;d2=/mnt/disk2">${E(cfg ? cfg.disks : (a.disks || []).map((d) => `${d.name}=${d.path}`).join('\n'))}</textarea>
<label>Parity</label><input id="stp-a-p1" value="${E((a.parity[0] || {}).path || '')}" placeholder="/mnt/parity">
<label>Second parity</label><input id="stp-a-p2" value="${E((a.parity[1] || {}).path || '')}" placeholder="optional: survives two failed disks">
<label>Block size (KiB)</label><select id="stp-a-bs">${[64, 128, 256, 512, 1024].map((b) => `<option ${b === (a.block_kib || 256) ? 'selected' : ''}>${b}</option>`).join('')}</select>
<label>Same drive</label><span><input type="checkbox" id="stp-a-same"> allow parity on a data disk's drive (testing only: no protection)</span></div>
<div class="stp-row"><button class="btn" id="stp-a-save">Save</button></div></div></div>`;
  }

  function shareForm(s) {
    s = s || { cache: 'no', allocation: 'highwater', split_level: 0, access: 'private', users: {}, recycle_bin: true, min_free_gb: 2 };
    const pools = Object.keys(st.o.pools);
    return `<div class="stp-card"><b>${s.name ? `Edit ${E(s.name)}` : 'New share'}</b><div class="stp-form">
<label>Name</label><input id="stp-s-name" value="${E(s.name || '')}" ${s.name ? 'disabled' : ''}>
<label>Comment</label><input id="stp-s-comment" value="${E(s.comment || '')}">
<label>Kind</label><select id="stp-s-kind"><option value="user" ${s.path ? '' : 'selected'}>User share (across the array)</option><option value="folder" ${s.path ? 'selected' : ''}>A folder</option></select>
<label class="k-folder">Folder</label><input class="k-folder" id="stp-s-path" value="${E(s.path || '')}">
<label class="k-user">Cache</label><select class="k-user" id="stp-s-cache">${['no', 'yes', 'only', 'prefer'].map((c) => `<option ${s.cache === c ? 'selected' : ''}>${c}</option>`).join('')}</select>
<label class="k-user">Cache pool</label><select class="k-user" id="stp-s-pool">${pools.map((p) => `<option ${s.cache_pool === p ? 'selected' : ''}>${E(p)}</option>`).join('') || '<option value="">(add a pool below)</option>'}</select>
<label class="k-user">Allocation</label><select class="k-user" id="stp-s-alloc">${[['highwater', 'High-water'], ['mostfree', 'Most free'], ['fillup', 'Fill-up']].map(([k, l]) => `<option value="${k}" ${s.allocation === k ? 'selected' : ''}>${l}</option>`).join('')}</select>
<label class="k-user">Split level</label><input class="k-user" id="stp-s-split" type="number" min="0" value="${E(s.split_level || 0)}">
<label class="k-user">Minimum free (GB)</label><input class="k-user" id="stp-s-minfree" value="${E(s.min_free_gb)}">
<label>Access</label><select id="stp-s-access">${[['public', 'Public: everyone reads and writes'], ['secure', 'Secure: everyone reads, listed users write'], ['private', 'Private: listed users only']].map(([k, l]) => `<option value="${k}" ${s.access === k ? 'selected' : ''}>${l}</option>`).join('')}</select>
<label>Users</label><input id="stp-s-users" value="${E(Object.entries(s.users || {}).map(([u, m]) => `${u}:${m}`).join(', '))}" placeholder="ann:rw, bob:r">
<label>Recycle bin</label><span><input type="checkbox" id="stp-s-bin" ${s.recycle_bin ? 'checked' : ''}> deleted files kept ${E(s.recycle_days || 30)} days</span></div>
<div class="stp-row"><button class="btn" id="stp-s-save" data-name="${E(s.name || '')}">${s.name ? 'Save' : 'Create'}</button><button class="btn ghost" id="stp-s-cancel">Cancel</button></div></div>`;
  }

  async function sharesTab() {
    const sh = await api(`${A}/shares`);
    const edit = st.form && st.form.share;
    return `<div class="stp-row" style="margin-bottom:8px"><button class="btn" id="stp-s-new">New share</button></div>
${edit ? shareForm(edit === 'new' ? null : sh.find((s) => s.name === edit)) : ''}
<div class="stp-grid">${sh.map((s) => `<div class="stp-card"><div class="stp-row"><b>${E(s.name)}</b>${chip('', s.access)}${s.path ? chip('', 'folder') : chip('', `cache ${s.cache}`)}${st.o.frozen.includes(s.name) ? chip('bad', 'frozen') : ''}</div>
<div class="stp-muted">${E(s.comment || '')} ${s.path ? E(s.path) : `${E(s.allocation)} · split ${E(s.split_level)}`}</div>
<div class="stp-muted">${E(Object.entries(s.users || {}).map(([u, m]) => `${u} (${m})`).join(', ') || 'no users listed')}</div>
<div class="stp-row"><button class="btn ghost" data-sedit="${E(s.name)}">Edit</button><button class="btn ghost" data-smb="${E(s.name)}">SMB</button><button class="btn ghost" data-nfs="${E(s.name)}">NFS</button><button class="btn ghost" data-srm="${E(s.name)}">Remove</button></div>
<div class="stp-mono" id="stp-exp-${E(s.name)}"></div></div>`).join('') || '<p class="cardnote">No shares yet.</p>'}</div>
<div class="stp-card" style="margin-top:12px"><b>Cache pools</b><table class="stp-table">${Object.entries(st.o.pools).map(([n, p]) => `<tr><td>${E(n)}</td><td class="stp-mono">${E(p.path)}</td><td><button class="btn ghost" data-poolrm="${E(n)}">Remove</button></td></tr>`).join('')}</table>
<div class="stp-row"><input id="stp-p-name" placeholder="cache" size="10"><input id="stp-p-path" placeholder="a folder on a fast drive (SSD/NVMe)" style="flex:1"><button class="btn ghost" id="stp-p-add">Add pool</button></div></div>`;
  }

  async function usersTab() {
    const [users, links] = await Promise.all([api(`${A}/users`), api(`${A}/links`)]);
    return `<div class="stp-grid"><div class="stp-card"><b>Users</b><table class="stp-table">${users.map((u) => `<tr><td>${E(u.name)} ${u.admin ? chip('', 'admin') : ''}</td><td><button class="btn ghost" data-urm="${E(u.name)}">Remove</button></td></tr>`).join('')}</table>
<div class="stp-row"><input id="stp-u-name" placeholder="name" size="12"><input id="stp-u-pw" type="password" autocomplete="new-password" placeholder="password (8+)" size="14"><label><input type="checkbox" id="stp-u-admin"> admin</label><button class="btn" id="stp-u-add">Add / reset</button></div>
<div class="stp-muted">File-server users sign in to the web file manager and WebDAV; a share's access decides what they see.</div></div>
<div class="stp-card"><b>Share links</b><table class="stp-table">${links.map((l) => `<tr><td class="stp-mono">${E(l.share)}/${E(l.path)}</td><td>${l.has_password ? chip('', 'password') : ''} ${l.allow_upload ? chip('', 'uploads') : ''}<div class="stp-muted">${l.downloads} download(s) · ${l.expires ? 'expires ' + when(l.expires) : 'no expiry'}</div></td><td><button class="btn ghost" data-lrm="${E(l.token)}">Revoke</button></td></tr>`).join('') || '<tr><td class="stp-muted">none (create them in the file manager)</td></tr>'}</table></div></div>`;
  }

  async function disksTab() {
    const inv = await api(`${A}/disks`);
    const band = (b) => chip(b === 'ok' ? 'ok' : b === 'watch' ? 'warn' : b === 'unknown' ? '' : 'bad', b);
    return `<div class="stp-grid">${inv.drives.map((d) => `<div class="stp-card"><div class="stp-row"><b>${E(d.model || d.device)}</b>${band(d.risk.band)}</div>
<div class="stp-muted">${E(d.device)} · ${E(d.media || (d.rotational ? 'HDD' : 'SSD'))} · ${E(d.bus || '')} · ${human(d.size)}${d.volumes && d.volumes.length ? ' · ' + E(d.volumes.join(' ')) : ''}</div>
<div>${d.os_health ? `OS: ${E(d.os_health)} · ` : ''}${d.smart_passed !== undefined && d.smart_passed !== null ? `SMART ${d.smart_passed ? 'passed' : 'FAILED'} · ` : ''}${d.temperature_c ? `${E(d.temperature_c)} °C · ` : ''}${d.power_on_hours ? `${E(d.power_on_hours)} h` : ''}</div>
<div class="stp-muted">failure risk ≈ ${(d.risk.probability * 100).toFixed(1)}%: ${E(d.risk.reasons.join('; '))}</div></div>`).join('')}</div>
${inv.smartctl ? '' : '<p class="stp-muted">Install smartmontools (smartctl) for full SMART data, or run ABP elevated for Windows\' reliability counters.</p>'}
<div class="stp-card" style="margin-top:12px"><b>Volumes</b><table class="stp-table">${inv.volumes.map((v) => `<tr><td class="stp-mono">${E(v.mount)}</td><td>${E(v.fs)}</td><td style="min-width:160px">${human(v.used)} / ${human(v.size)}${meter(v.used, v.size)}</td></tr>`).join('')}</table></div>`;
  }

  async function searchTab() {
    const stats = await api(`${A}/index`).catch(() => ({ shares: {} }));
    return `<div class="stp-card"><div class="stp-row"><input id="stp-q" placeholder="words, or describe what you are looking for" style="flex:1;min-width:220px" value="${E(st.q || '')}"><select id="stp-qm"><option value="auto">Best</option><option value="words">Words</option><option value="meaning">Meaning</option></select><button class="btn" id="stp-q-go">Search</button><button class="btn ghost" id="stp-dups">Find duplicates</button><button class="btn ghost" id="stp-idx">Index now</button></div>
<div class="stp-muted">Indexed: ${E(Object.entries(stats.shares).map(([s, v]) => `${s} ${v.files} files`).join(', ') || 'nothing yet')} · meaning search uses ${E(stats.embedder || '?')} (on this machine)</div>
<div id="stp-results"></div><div class="stp-log" id="stp-i-log" style="display:none"></div></div>`;
  }

  async function jobsTab() {
    const [remotes, tr, bk] = await Promise.all([api(`${A}/remotes`), api(`${A}/transfers`), api(`${A}/backups`)]);
    return `<div class="stp-grid"><div class="stp-card"><b>Remotes</b><table class="stp-table">${remotes.map((r) => `<tr><td><b>${E(r.name)}</b></td><td>${E(r.kind)}</td><td class="stp-mono">${E(r.path || r.share || r.url || r.endpoint || '')}</td><td><button class="btn ghost" data-rrm="${E(r.name)}">Remove</button></td></tr>`).join('') || '<tr><td class="stp-muted">none</td></tr>'}</table>
<div class="stp-row"><input id="stp-r-name" placeholder="name" size="10"><select id="stp-r-kind">${['local', 'share', 'abp', 'webdav', 's3'].map((k) => `<option>${k}</option>`).join('')}</select><input id="stp-r-fields" placeholder='url=https://nas2:8790 user=ann (or path=… / share=… / endpoint= bucket= region= access_key=)' style="flex:1;min-width:200px"><input id="stp-r-secret" type="password" placeholder="password / secret key" size="14"><button class="btn ghost" id="stp-r-add">Save</button></div></div>
<div class="stp-card"><b>Transfers</b><table class="stp-table">${Object.entries(tr.jobs).map(([n, j]) => `<tr><td><b>${E(n)}</b> ${chip('', j.mode)}<div class="stp-muted">${E(j.source.remote ? j.source.remote + ':' + (j.source.path || '') : j.source.path)} → ${E(j.dest.remote ? j.dest.remote + ':' + (j.dest.path || '') : j.dest.path)}${j.every_minutes ? ` · every ${E(j.every_minutes)} min` : ''}</div><div class="stp-muted">${j.last_run ? `last: ${when(j.last_run.at)}, ${E(j.last_run.done)} done, ${E(j.last_run.failed)} failed` : ''}</div></td><td><button class="btn ghost" data-trun="${E(n)}">Run</button> <button class="btn ghost" data-tdry="${E(n)}">Preview</button> <button class="btn ghost" data-trm="${E(n)}">Remove</button></td></tr>`).join('') || '<tr><td class="stp-muted">none</td></tr>'}</table>
<div class="stp-row"><input id="stp-t-name" placeholder="name" size="10"><input id="stp-t-from" placeholder="from: a folder or remote:name/sub" style="flex:1"><input id="stp-t-to" placeholder="to" style="flex:1"><select id="stp-t-mode"><option>copy</option><option>mirror</option><option>two-way</option></select><input id="stp-t-every" placeholder="every min" size="8"><button class="btn ghost" id="stp-t-add">Save</button></div><div class="stp-log" id="stp-t-log" style="display:none"></div></div>
<div class="stp-card"><b>Backups</b><table class="stp-table">${Object.entries(bk).map(([n, j]) => `<tr><td><b>${E(n)}</b><div class="stp-muted">${E(j.sources.join(', '))} → ${E(j.repo)} · every ${E(j.every_hours)} h</div><div class="stp-muted">${j.last_run ? `last: ${when(j.last_run.at)} (${E(j.last_run.files)} files)` : 'not run yet'}</div></td><td><button class="btn ghost" data-brun="${E(n)}">Back up now</button> <button class="btn ghost" data-bchk="${E(n)}">Check</button> <button class="btn ghost" data-bsnap="${E(n)}">Restore…</button> <button class="btn ghost" data-brm="${E(n)}">Remove</button></td></tr>`).join('') || '<tr><td class="stp-muted">none</td></tr>'}</table>
<div class="stp-row"><input id="stp-b-name" placeholder="name" size="10"><input id="stp-b-src" placeholder="folders to back up, ; separated" style="flex:1"><input id="stp-b-repo" placeholder="repository folder (another drive)" style="flex:1"><input id="stp-b-pw" type="password" placeholder="repository password" size="14"><input id="stp-b-every" value="24" size="4" title="hours"><button class="btn ghost" id="stp-b-add">Save</button></div>
<div class="stp-muted">Encrypted with the password (keep it: it cannot be recovered). Deduplicated: unchanged data is never stored twice.</div><div class="stp-log" id="stp-b-log" style="display:none"></div></div></div>`;
  }

  async function appsTab() {
    const cat = await api(`${A}/apps`);
    const shareNames = st.o.shares.map((s) => s.name);
    return `<p class="stp-muted">Containers run through Docker on this machine; installing downloads the image from its registry. Map each of the app's folders to a share (or type a folder).</p>
<div class="stp-grid">${cat.map((a) => `<div class="stp-card"><div class="stp-row"><b>${E(a.title)}</b>${chip('', a.category)}</div><div class="stp-muted">${E(a.about)}</div><div class="stp-muted stp-mono">${E(a.image)} · ports ${E(Object.values(a.ports).join(', '))}</div>
<div class="stp-form">${Object.keys(a.mounts).map((k) => `<label>${E(k)}</label><input list="stp-sharelist" data-mount="${E(a.id)}:${E(k)}" placeholder="share:${E(shareNames[0] || 'media')}/${E(a.id)}-${E(k)}">`).join('')}</div>
<div class="stp-row"><button class="btn ghost" data-app="${E(a.id)}">Install</button></div><div class="stp-log" id="stp-app-${E(a.id)}" style="display:none"></div></div>`).join('')}</div>
<datalist id="stp-sharelist">${shareNames.map((n) => `<option value="share:${E(n)}">`).join('')}</datalist>`;
  }

  // ---- recovery: what the last backup and the last check say (redrawn in place after a run) ----
  const isoWhen = (s) => (s ? new Date(s).toLocaleString() : 'never');
  function lastBackup(run) {
    return run ? `<div>Last backup ${isoWhen(run.at)}: ${E(run.files)} files, ${human(run.bytes)}, snapshot <span class="stp-mono">${E(run.snapshot)}</span></div>
<div class="stp-muted">Left out on purpose: ${E((run.excluded || []).map((x) => x.label).join(', ') || 'nothing')}</div>
${(run.unlisted || []).length ? `<div>${chip('', `${run.unlisted.length} database(s) ABP does not know`)} <span class="stp-muted">kept too: <span class="stp-mono">${E(run.unlisted.join(', '))}</span></span></div>` : ''}` : '<div class="stp-muted">No state backup has run yet.</div>';
  }
  function lastCheck(drill) {
    const drillBad = drill ? drill.bad_files.length + drill.bad_databases.length : 0;
    return drill ? `<div>Last check ${isoWhen(drill.at)}: ${chip(drill.ok && !drillBad ? 'ok' : 'bad', drill.ok && !drillBad ? 'verified' : 'failed')} ${E(drill.files)} files, ${E(drill.databases)} databases${drillBad ? `<div class="stp-muted stp-mono">${E([...drill.bad_files, ...drill.bad_databases].join(', '))}</div>` : ''}</div>` : '<div class="stp-muted">No restore check has run yet.</div>';
  }
  async function recoveryTab() {
    const r = await api(`${A}/recovery`);
    const sb = r.state_backup || {};
    const run = sb.last_run, drill = sb.last_drill;
    const trashRow = (t) => `<tr><td class="stp-mono">${E(t.original)}</td><td>${E(t.session || '')}<div class="stp-muted">${E(t.reason || '')}</div></td><td>${human(t.size)}</td><td>${when(t.trashed_at)}</td>
<td>${t.present ? (t.days_left > 0 ? `${E(t.days_left)} days left` : chip('warn', 'ready to purge')) : chip('bad', 'copy missing')}</td>
<td><button class="btn ghost" data-trestore="${E(t.id)}"${t.present ? '' : ' disabled'}>Restore</button> <button class="btn ghost" data-tpurge="${E(t.id)}"${t.present && t.days_left <= 0 ? '' : ' disabled'}>Purge</button></td></tr>`;
    const sched = r.schedule || { enabled: false, dest: '', keep_daily: 7, keep_weekly: 4, keep_monthly: 6 };
    const plain = sb.last_plain;
    const plainCard = `<div class="stp-card"><b>Plain copy</b>${plain ? `<div>Last copy ${isoWhen(plain.at)}: ${E(plain.databases)} databases (${E(plain.unlisted_copied)} unlisted), ${chip('ok', 'verified')}</div><div class="stp-muted stp-mono">${E(plain.copy)}</div><div class="stp-muted">Left out: ${E((plain.excluded || []).join(', ') || 'nothing')}</div>` : '<div class="stp-muted">No plain copy yet.</div>'}
<div class="stp-row"><input id="stp-p-dest" value="${E(sched.dest)}" placeholder="a folder on another drive, not C:" style="flex:1;min-width:200px"><button class="btn ghost" id="stp-p-run">Copy now</button></div>
<label class="stp-row"><input type="checkbox" id="stp-p-on"${sched.enabled ? ' checked' : ''}> Copy every day (off until ticked)</label>
<div class="stp-row">Keep <input id="stp-p-kd" type="number" min="1" max="999" value="${E(sched.keep_daily)}" style="width:70px"> daily, <input id="stp-p-kw" type="number" min="0" max="999" value="${E(sched.keep_weekly)}" style="width:70px"> weekly, <input id="stp-p-km" type="number" min="0" max="999" value="${E(sched.keep_monthly)}" style="width:70px"> monthly</div>
<div class="stp-row"><button class="btn ghost" id="stp-p-save">Save schedule</button></div>
<div class="stp-muted">After each daily copy the older ones are pruned: the newest copy of each kept day, week and month stays, and the newest copy that passed its check is never deleted.</div>
<div class="stp-muted">Unencrypted, so keep that drive private. Config files with API keys are never copied, credential columns are blanked, key-shaped text is redacted, and a copy that fails the check is removed.</div>
<div class="stp-log" id="stp-p-log" style="display:none"></div></div>`;
    const enc = r.encrypted || { repo: '', enabled: false, password_saved: false, exists: false };
    const fail = sb.last_failure && (!run || sb.last_failure.at > run.at) ? `<div>${chip('bad', 'the last daily backup failed')} ${E(sb.last_failure.error)} <span class="stp-muted">${isoWhen(sb.last_failure.at)}</span></div>` : '';
    const encCard = `<div class="stp-card"><b>Encrypted backup</b><div id="stp-e-last">${lastBackup(run)}</div>${fail}
<div class="stp-muted">ABP's settings, chats and databases, locked with a password. Logins saved in ABP's vault can only be opened with this computer's vault key, which is left out on purpose.</div>
<div class="stp-form"><label for="stp-e-repo">Backup folder</label><input id="stp-e-repo" value="${E(enc.repo)}" placeholder="a folder on another drive">
<label for="stp-e-pw">Password</label><input id="stp-e-pw" type="password" autocomplete="new-password" placeholder="${enc.password_saved ? 'saved on this computer' : 'at least 10 characters'}">
<label for="stp-e-pw2">Again (new backup)</label><input id="stp-e-pw2" type="password" autocomplete="new-password"></div>
<label class="stp-row" style="flex-wrap:nowrap"><input type="checkbox" id="stp-e-on"${enc.enabled ? ' checked' : ''}> Back up every day (needs the saved password)</label>
<div class="stp-row"><button class="btn" id="stp-e-run">Back up now</button><button class="btn ghost" id="stp-e-save">Save folder and password</button>${enc.password_saved ? '<button class="btn ghost" id="stp-e-forget">Forget the password</button>' : ''}</div>
<div>${chip('warn', 'write the password down')} <span class="stp-muted">Nobody can recover it, and the saved copy is lost with this computer. The newest 10 backups are kept.</span></div>
<div class="stp-log" id="stp-e-log" style="display:none"></div></div>`;
    let auto = [];
    try { auto = (await api('/api/sentinel/backups')).backups || []; } catch (e) { /* the card says there are none */ }
    const autoRow = (b) => { const names = Object.keys(b.files || {}); const chats = names.some((n) => n.startsWith('agent/'));
      return `<tr><td>${isoWhen(b.created_at)}<div class="stp-muted">ABP ${E(b.app_version)}, ${human(b.size_bytes)}</div></td><td>${b.verified ? chip('ok', 'good') : chip('bad', 'damaged')}${(b.chat_problems || []).length ? ` ${chip('bad', 'chats damaged')}` : ''}</td>
<td><button class="btn ghost" data-acheck="${E(b.name)}">Check</button> ${chats ? `<button class="btn ghost" data-aback="${E(b.name)}" data-part="chats">Bring back chats</button> ` : ''}<button class="btn ghost" data-aback="${E(b.name)}" data-part="db">Bring back main database</button> <button class="btn ghost" data-aback="${E(b.name)}" data-part="config">Bring back settings</button></td></tr>`; };
    const autoCard = `<div class="stp-card"><b>Automatic backups</b>
<div class="stp-muted">ABP makes these by itself every day and repairs its main database from them. They are on this computer, so they do not help if the drive fails: the encrypted backup does. Chats are only ever brought back when you ask.</div>
<div style="max-height:260px;overflow:auto"><table class="stp-table">${auto.map(autoRow).join('') || '<tr><td class="stp-muted">none yet</td></tr>'}</table></div></div>`;
    const checkCard = `<div class="stp-card"><b>Check and restore</b><div id="stp-c-last">${lastCheck(drill)}</div>
<div class="stp-muted">The check restores the newest backup into a scratch folder and verifies every file, database and row count.</div>
<div class="stp-row"><button class="btn ghost" id="stp-e-check">Check the newest backup</button></div>
<div class="stp-row"><input id="stp-e-target" aria-label="Folder to restore into" placeholder="an empty folder" style="flex:1;min-width:180px"><button class="btn ghost" id="stp-e-restore">Restore into this folder</button></div>
<div class="stp-muted">A restore writes only into that folder, never over what ABP is using. The folder and password above are used.</div>
<div class="stp-log" id="stp-c-log" style="display:none"></div></div>`;
    return `<p class="stp-muted">Files agents remove are moved here, not deleted. Restore puts one back where it was and never overwrites a file that exists again. Purge is permanent and waits for the retention period.</p>
<div class="stp-grid"><div class="stp-card" style="grid-column:1/-1"><b>Removed by agents</b>
<table class="stp-table">${r.trash.map(trashRow).join('') || '<tr><td class="stp-muted">Nothing in the trash.</td></tr>'}</table>
<div class="stp-muted">Kept ${E(r.retention_days)} days.</div></div>
${encCard}${checkCard}${autoCard}${plainCard}</div>`;
  }

  // ---- wiring ----
  function wire() {
    const root = $('stp-root');
    const on = (id, fn) => { const el = $(id); if (el) el.addEventListener('click', fn); };
    const each = (sel, fn) => root.querySelectorAll(sel).forEach((el) => el.addEventListener('click', () => fn(el)));
    const act = async (fn, ok) => { try { await fn(); if (ok) toast(ok); st.o = null; render(); } catch (e) { toast(errText(e), 'error'); } };
    each('[data-tab]', (b) => { st.tab = b.dataset.tab; keep('stp.tab', st.tab); st.form = null; render(); });
    on('stp-srv', () => act(() => send(`${A}/server/${st.o.server.running ? 'stop' : 'start'}`, 'POST'), st.o.server.running ? 'Stopped' : 'Started'));
    const auto = $('stp-auto'); if (auto) auto.addEventListener('change', () => act(() => send(`${A}/settings`, 'PUT', { autostart: auto.checked })));
    on('stp-unfreeze', () => { if (confirm('Unfreeze the shares? Only do this once the cause is found and stopped.')) act(() => send(`${A}/guard/unfreeze`, 'POST', {}), 'Unfrozen'); });
    // cold data tier, context vault
    const T = `${A}/tiering`;
    on('stp-t-save', () => act(() => {
      const cats = {};
      root.querySelectorAll('[data-tcat]').forEach((c) => { cats[c.dataset.tcat] = { enabled: c.checked, after_days: +root.querySelector(`[data-tdays="${c.dataset.tcat}"]`).value }; });
      return send(`${T}/settings`, 'PUT', { enabled: $('stp-t-on').checked, archive_dir: $('stp-t-dir').value.trim(), daily_at: $('stp-t-at').value, categories: cats });
    }, 'Saved'));
    const tierList = async (kind, path) => { try { st.tier = { kind, data: await api(path) }; render(); } catch (e) { toast(errText(e), 'error'); } };
    on('stp-t-scan', () => tierList('scan', `${T}/scan`));
    on('stp-t-index', () => tierList('index', `${T}/index`));
    on('stp-t-hide', () => { st.tier = null; render(); });
    on('stp-t-apply', () => act(async () => { const r = await send(`${T}/apply`, 'POST'); st.tier = null; toast(`${r.files} file(s) moved, ${human(r.bytes)}` + (r.skipped.length ? `; ${r.skipped.length} left where they were (${r.skipped[0].reason})` : '')); }));
    each('[data-trecall]', (b) => act(async () => { await send(`${T}/recall`, 'POST', { path: b.dataset.trecall }); st.tier = { kind: 'index', data: await api(`${T}/index`) }; }, 'Brought back'));
    const more = $('stp-cv-more'); if (more) more.addEventListener('toggle', () => { st.cvOpen = more.open; });
    root.querySelectorAll('[data-cv]').forEach((c) => c.addEventListener('change', () => { const [k, sub] = c.dataset.cv.split('.'); act(() => send('/api/context-vault/settings', 'PUT', sub ? { [k]: { [sub]: c.checked } } : { [k]: c.checked }), 'Saved'); }));
    // array
    each('[data-arr]', (b) => { const a = b.dataset.arr; runInto(a === 'sync' ? send(`${A}/array/sync`, 'POST', {}) : a === 'fix' ? send(`${A}/array/fix`, 'POST', {}) : send(`${A}/array/scrub`, 'POST', { percent: a === 'scrub100' ? 100 : 10 }), 'stp-a-log'); });
    on('stp-a-changes', async () => { try { const r = await api(`${A}/array?changes=true`); toast(r.status.disks.map((d) => `${d.name}: ${d.unsynced ?? '?'} unsynced`).join(' · ')); } catch (e) { toast(errText(e), 'error'); } });
    on('stp-fix-go', () => { const d = $('stp-fix-disk').value, t = $('stp-fix-target').value.trim(); if (!d || !t) { toast('Choose the disk and the new drive\'s folder', 'error'); return; } runInto(send(`${A}/array/fix`, 'POST', { disk: d, target: t }), 'stp-a-log'); });
    on('stp-a-save', () => act(() => send(`${A}/array`, 'PUT', {
      disks: $('stp-a-disks').value.split(/\n+/).map((l) => l.trim()).filter(Boolean).map((l) => { const i = l.indexOf('='); return { name: l.slice(0, i).trim(), path: l.slice(i + 1).trim() }; }),
      parity: [$('stp-a-p1').value.trim(), $('stp-a-p2').value.trim()].filter(Boolean).map((p) => ({ path: p })),
      block_kib: +$('stp-a-bs').value, allow_same_drive: $('stp-a-same').checked }), 'Array saved: run a sync to protect it'));
    // shares
    on('stp-s-new', () => { st.form = { share: 'new' }; render(); });
    on('stp-s-cancel', () => { st.form = null; render(); });
    const kind = $('stp-s-kind');
    if (kind) { const sync = () => root.querySelectorAll('.k-user,.k-folder').forEach((el) => { el.style.display = el.classList.contains(`k-${kind.value}`) ? '' : 'none'; }); kind.addEventListener('change', sync); sync(); }
    on('stp-s-save', (ev) => {
      const name = ev.target.dataset.name || $('stp-s-name').value.trim();
      const users = {}; $('stp-s-users').value.split(',').map((x) => x.trim()).filter(Boolean).forEach((x) => { const [u, m] = x.split(':'); users[u.trim()] = (m || 'r').trim(); });
      const s = { comment: $('stp-s-comment').value, access: $('stp-s-access').value, users, recycle_bin: $('stp-s-bin').checked };
      if ($('stp-s-kind').value === 'folder') s.path = $('stp-s-path').value.trim();
      else Object.assign(s, { path: null, cache: $('stp-s-cache').value, cache_pool: $('stp-s-pool').value || 'cache', allocation: $('stp-s-alloc').value, split_level: +$('stp-s-split').value || 0, min_free_gb: +$('stp-s-minfree').value || 0 });
      act(async () => { if (ev.target.dataset.name) await send(`${A}/shares/${encodeURIComponent(name)}`, 'PATCH', s); else await send(`${A}/shares`, 'POST', { name, settings: s }); st.form = null; }, 'Saved');
    });
    each('[data-sedit]', (b) => { st.form = { share: b.dataset.sedit }; render(); });
    each('[data-srm]', (b) => { if (confirm(`Forget share ${b.dataset.srm}? Its files stay on the disks.`)) act(() => send(`${A}/shares/${encodeURIComponent(b.dataset.srm)}`, 'DELETE'), 'Removed'); });
    each('[data-smb],[data-nfs]', async (b) => { const n = b.dataset.smb || b.dataset.nfs; try { const r = await api(`${A}/shares/${encodeURIComponent(n)}/${b.dataset.smb ? 'smb' : 'nfs'}`); $(`stp-exp-${n}`).textContent = [...(r.commands || []), ...(r.notes || []).map((x) => '# ' + x)].join('\n'); } catch (e) { toast(errText(e), 'error'); } });
    on('stp-p-add', () => act(() => send(`${A}/pools/${encodeURIComponent($('stp-p-name').value.trim() || 'cache')}`, 'PUT', { path: $('stp-p-path').value.trim() }), 'Pool added'));
    each('[data-poolrm]', (b) => act(() => send(`${A}/pools/${encodeURIComponent(b.dataset.poolrm)}`, 'DELETE'), 'Removed'));
    // users, links
    on('stp-u-add', () => act(() => send(`${A}/users`, 'POST', { name: $('stp-u-name').value.trim(), password: $('stp-u-pw').value, admin: $('stp-u-admin').checked }), 'Saved'));
    each('[data-urm]', (b) => { if (confirm(`Remove user ${b.dataset.urm}?`)) act(() => send(`${A}/users/${encodeURIComponent(b.dataset.urm)}`, 'DELETE'), 'Removed'); });
    each('[data-lrm]', (b) => act(() => send(`${A}/links/${encodeURIComponent(b.dataset.lrm)}`, 'DELETE'), 'Revoked'));
    // search
    const doSearch = async () => {
      st.q = $('stp-q').value.trim(); if (!st.q) return;
      try { const res = await api(`${A}/search?q=${encodeURIComponent(st.q)}&mode=${$('stp-qm').value}`); $('stp-results').innerHTML = `<table class="stp-table">${res.map((r) => `<tr><td class="stp-mono">${E(r.share)}/${E(r.path)}</td><td>${E(r.kind)}</td><td>${human(r.size)}</td><td class="stp-muted">${E(r.snippet)} ${E(r.tags.join(', '))}</td></tr>`).join('') || '<tr><td class="stp-muted">nothing found</td></tr>'}</table>`; }
      catch (e) { toast(errText(e), 'error'); }
    };
    on('stp-q-go', doSearch);
    const qi = $('stp-q'); if (qi) qi.addEventListener('keydown', (e) => { if (e.key === 'Enter') doSearch(); });
    on('stp-dups', async () => { try { const d = await api(`${A}/duplicates`); $('stp-results').innerHTML = `<p>${human(d.wasted_bytes)} could be freed.</p>` + d.groups.slice(0, 50).map((g) => `<div class="stp-card" style="margin-bottom:6px"><div>${chip('', g.kind)} ${human(g.wasted)} wasted</div><div class="stp-mono">${g.files.map((f) => `${E(f.share)}/${E(f.path)} (${human(f.size)})`).join('\n')}</div></div>`).join(''); } catch (e) { toast(errText(e), 'error'); } });
    on('stp-idx', () => runInto(send(`${A}/index`, 'POST', {}), 'stp-i-log'));
    // jobs
    on('stp-r-add', () => { const fields = {}; $('stp-r-fields').value.split(/\s+/).filter(Boolean).forEach((kv) => { const i = kv.indexOf('='); if (i > 0) fields[kv.slice(0, i)] = kv.slice(i + 1); }); const sec = $('stp-r-secret').value; const k = $('stp-r-kind').value; if (sec) fields[k === 's3' ? 'secret_key' : 'password'] = sec; act(() => send(`${A}/remotes/${encodeURIComponent($('stp-r-name').value.trim())}`, 'PUT', { kind: k, fields }), 'Saved'); });
    each('[data-rrm]', (b) => act(() => send(`${A}/remotes/${encodeURIComponent(b.dataset.rrm)}`, 'DELETE'), 'Removed'));
    const spec = (v) => (v.startsWith('remote:') ? { remote: v.slice(7).split('/')[0], path: v.slice(7).split('/').slice(1).join('/') } : { path: v });
    on('stp-t-add', () => act(() => send(`${A}/transfers/${encodeURIComponent($('stp-t-name').value.trim())}`, 'PUT', { source: spec($('stp-t-from').value.trim()), dest: spec($('stp-t-to').value.trim()), mode: $('stp-t-mode').value, every_minutes: +$('stp-t-every').value || 0 }), 'Saved'));
    each('[data-trun]', (b) => runInto(send(`${A}/transfers/${encodeURIComponent(b.dataset.trun)}/run`, 'POST'), 'stp-t-log'));
    each('[data-tdry]', (b) => runInto(send(`${A}/transfers/${encodeURIComponent(b.dataset.tdry)}/run?dry=true`, 'POST'), 'stp-t-log'));
    each('[data-trm]', (b) => act(() => send(`${A}/transfers/${encodeURIComponent(b.dataset.trm)}`, 'DELETE'), 'Removed'));
    on('stp-b-add', () => act(() => send(`${A}/backups/${encodeURIComponent($('stp-b-name').value.trim())}`, 'PUT', { repo: $('stp-b-repo').value.trim(), sources: $('stp-b-src').value.split(';').map((x) => x.trim()).filter(Boolean), password: $('stp-b-pw').value, every_hours: +$('stp-b-every').value || 24 }), 'Backup saved'));
    each('[data-brun]', (b) => runInto(send(`${A}/backups/${encodeURIComponent(b.dataset.brun)}/run`, 'POST', {}), 'stp-b-log'));
    each('[data-bchk]', (b) => runInto(send(`${A}/backups/${encodeURIComponent(b.dataset.bchk)}/check`, 'POST', { read_percent: 10 }), 'stp-b-log'));
    each('[data-brm]', (b) => { if (confirm('Forget this backup job? The repository and its snapshots stay.')) act(() => send(`${A}/backups/${encodeURIComponent(b.dataset.brm)}`, 'DELETE'), 'Removed'); });
    each('[data-bsnap]', async (b) => {
      try {
        const snaps = await api(`${A}/backups/${encodeURIComponent(b.dataset.bsnap)}/snapshots`);
        const pick = prompt('Restore which snapshot? ' + snaps.slice(-10).map((s) => `${s.id} (${new Date(s.time * 1000).toLocaleString()}, ${s.stats.files} files)`).join('; '), (snaps[snaps.length - 1] || {}).id || '');
        if (!pick) return; const target = prompt('Restore into which folder? (an empty folder is safest)'); if (!target) return;
        runInto(send(`${A}/backups/${encodeURIComponent(b.dataset.bsnap)}/restore`, 'POST', { snapshot: pick, target }), 'stp-b-log');
      } catch (e) { toast(errText(e), 'error'); }
    });
    // recovery
    each('[data-trestore]', (b) => act(() => send(`${A}/recovery/trash/restore`, 'POST', { id: b.dataset.trestore }), 'Restored'));
    each('[data-tpurge]', (b) => { if (confirm('Purge this file for good? It cannot be recovered after this.')) act(() => send(`${A}/recovery/trash/purge`, 'POST', { id: b.dataset.tpurge }), 'Purged'); });
    on('stp-p-run', () => runInto(send(`${A}/recovery/plain-copy`, 'POST', { dest: $('stp-p-dest').value.trim() }), 'stp-p-log'));
    on('stp-p-save', () => act(() => send(`${A}/recovery/schedule`, 'PUT', { enabled: $('stp-p-on').checked, dest: $('stp-p-dest').value.trim(), keep_daily: +$('stp-p-kd').value, keep_weekly: +$('stp-p-kw').value, keep_monthly: +$('stp-p-km').value }), 'Schedule saved'));
    const enc = (more) => ({ repo: $('stp-e-repo').value.trim(), password: $('stp-e-pw').value, again: $('stp-e-pw2').value, ...more });
    const encRun = async (action, logId, more) => {
      const said = { run: (x) => `Backed up: ${x.files} files, ${human(x.bytes)}.`, check: (x) => (x.ok ? `Verified: ${x.files} files and ${x.databases} databases are good.` : 'The check found damaged files.'),
        restore: (x) => `${x.restored_files} files are in ${x.folder}. ${x.ok ? 'All verified.' : 'Some did not verify.'}` };
      await runInto(send(`${A}/recovery/encrypted/${action}`, 'POST', enc(more)), logId, said[action]);
      try { const s = (await api(`${A}/recovery`)).state_backup || {}; if ($('stp-e-last')) { $('stp-e-last').innerHTML = lastBackup(s.last_run); $('stp-c-last').innerHTML = lastCheck(s.last_drill); } } catch (e) { /* the log above already says how it went */ }
    };
    on('stp-e-run', () => encRun('run', 'stp-e-log'));
    each('[data-acheck]', async (b) => { try { const r = await send(`/api/sentinel/backups/${encodeURIComponent(b.dataset.acheck)}/verify`, 'POST', {}); toast(r.sound ? 'This backup is good' : r.problems.join('; '), r.sound ? undefined : 'error'); } catch (e) { toast(errText(e), 'error'); } });
    each('[data-aback]', (b) => {
      const what = { chats: 'your chats, plans, memory and router history', db: 'the main database (bots, bot chats, schedules, providers)', config: 'the settings files' }[b.dataset.part];
      if (confirm(`Replace ${what} with the copy in this backup? Anything newer is taken out of use, and kept in data/backups/_replaced.`)) act(() => send(`/api/sentinel/backups/${encodeURIComponent(b.dataset.aback)}/restore`, 'POST', { parts: [b.dataset.part] }), 'Brought back');
    });
    on('stp-e-check', () => encRun('check', 'stp-c-log'));
    on('stp-e-restore', () => { const target = $('stp-e-target').value.trim(); if (!target) { toast('Choose the folder to restore into', 'error'); return; } encRun('restore', 'stp-c-log', { target }); });
    on('stp-e-save', () => act(() => send(`${A}/recovery/encrypted`, 'PUT', enc({ enabled: $('stp-e-on').checked })), 'Saved'));
    on('stp-e-forget', () => { if (confirm('Forget the saved password? The daily backup is switched off. The backups stay, and still need the password.')) act(() => send(`${A}/recovery/encrypted`, 'PUT', { repo: $('stp-e-repo').value.trim(), forget_password: true }), 'Forgotten'); });
    // apps
    each('[data-app]', (b) => {
      const id = b.dataset.app; const mounts = {};
      root.querySelectorAll(`[data-mount^="${id}:"]`).forEach((i) => { mounts[i.dataset.mount.split(':')[1]] = i.value.trim() || i.placeholder; });
      const name = prompt('Container name', id); if (!name) return;
      if (!confirm(`Install ${id}? Docker downloads its image from its registry.`)) return;
      runInto(send(`${A}/apps`, 'POST', { app: id, name, mounts }), `stp-app-${id}`);
    });
  }

  async function render() {
    css();
    const root = $('stp-root');
    if (!root || st.busy) return;
    st.busy = true;
    const tabs = [['overview', 'Overview'], ['array', 'Array & parity'], ['shares', 'Shares'], ['users', 'Users & links'], ['disks', 'Disks'], ['search', 'Search'], ['jobs', 'Transfers & backups'], ['apps', 'Apps'], ['recovery', 'Recovery']];
    const head = `<div class="stp-tabs">${tabs.map(([k, l]) => `<button class="btn ghost ${st.tab === k ? 'on' : ''}" data-tab="${k}">${l}</button>`).join('')}</div>`;
    try {
      if (!st.o) st.o = await api(A);
      const t = st.tab;
      const html = t === 'array' ? arrayTab() : t === 'shares' ? await sharesTab() : t === 'users' ? await usersTab() : t === 'disks' ? await disksTab()
        : t === 'search' ? await searchTab() : t === 'jobs' ? await jobsTab() : t === 'apps' ? await appsTab() : t === 'recovery' ? await recoveryTab() : await overviewTab();
      root.innerHTML = head + html;
    } catch (e) { root.innerHTML = head + `<p class="cardnote">${E(errText(e))}</p>`; }
    st.busy = false;
    wire();
  }

  function init() {
    if (!$('stp-root')) return;
    window.ABP.whenShown('storage', () => { st.o = null; render(); });
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})(typeof api === 'function' ? api : null);
