// Meetings screen (bot/meetings): add a recording or a transcript, read the notes a model wrote from it, and the settings.
// This file is identical in the dashboard (bot/dashboard/static/) and the desktop app (desktop-app/ui/);
// tests/test_meetings.py fails if the two differ. It uses the page's own api() and esc(), and draws into #mt-root.
(function (api) {
  'use strict';
  if (typeof api !== 'function') return;
  const $ = (id) => document.getElementById(id);
  const E = (s) => (typeof esc === 'function' ? esc(s) : String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])));
  const errText = (e) => { if (window.ABP && ABP.unitUnavailable && ABP.unitUnavailable(e)) return 'This module is not loaded.'; let m = e && e.message ? e.message : String(e); try { m = JSON.parse(m).detail || m; } catch (_) { /* plain */ } return String(m); };
  const send = (path, method, body) => api(path, { method, ...(body ? { body: JSON.stringify(body) } : {}) });
  const val = (i) => String(($(i) || {}).value || '').trim();
  const key = (id) => encodeURIComponent(id);
  const ACTIVE = ['queued', 'transcribing', 'writing'];
  const STATUS = { queued: 'Waiting', transcribing: 'Listening', writing: 'Writing', ready: 'Ready', failed: 'Failed', stopped: 'Stopped' };
  const ACCEPT = '.txt,.md,.vtt,.srt,.ogg,.oga,.opus,.mp3,.m4a,.wav,.webm,.aac,.flac,.amr,.wma,.mp4,.mkv,.mov,.m4v';
  let data = null;          // /api/meetings
  let open = null;          // the meeting being read
  let words = false;        // its transcript is shown
  let bots = null;          // for the Kanban button
  let bot = '';
  let paste = false;
  let sending = null;       // the upload under way
  let msg = '';
  let err = '';
  let timer = 0;
  let turn = 0;

  function css() {
    if ($('mt-css')) return;
    const s = document.createElement('style');
    s.id = 'mt-css';
    s.textContent = `.mt-bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:8px 0 12px}
.mt-note{color:var(--muted);font-size:12px}
.mt-list{list-style:none;margin:0;padding:0}
.mt-item{display:flex;flex-wrap:wrap;gap:8px 12px;align-items:flex-start;padding:10px 0;border-bottom:1px solid var(--line)}
.mt-main{flex:1 1 260px;min-width:0;overflow-wrap:anywhere}
.mt-act{display:flex;flex-wrap:wrap;gap:6px;align-items:center}
.mt-open{background:none;border:0;padding:0;font:inherit;font-weight:700;color:var(--ink);cursor:pointer;text-align:left;text-decoration:underline;text-underline-offset:3px}
.mt-chip{display:inline-block;padding:1px 8px;border-radius:999px;font-size:11px;font-weight:700;background:var(--surface-2);color:var(--ink-soft)}
.mt-chip.warn{color:var(--warning-ink)}
.mt-chip.bad{background:var(--critical-soft);color:var(--critical-ink)}
.mt-alert{background:var(--critical-soft);color:var(--critical-ink);border-radius:8px;padding:8px 12px;overflow-wrap:anywhere}
.mt-alert[hidden]{display:none}
.mt-body{max-width:76ch;line-height:1.55;overflow-wrap:anywhere}
.mt-body h3{margin:18px 0 6px}
.mt-quote{display:block;color:var(--muted);font-size:12px;margin-top:2px}
.mt-words{white-space:pre-wrap;background:var(--surface-2);border-radius:8px;padding:12px;max-height:60vh;overflow:auto}
.mt-set{display:grid;grid-template-columns:minmax(0,1fr) auto;gap:4px 14px;align-items:center;padding:10px 0;border-bottom:1px solid var(--line)}
.mt-set.wide{grid-template-columns:minmax(0,1fr) minmax(90px,260px)}
.mt-set input[type=text]{width:100%;box-sizing:border-box}
.mt-set input[type=checkbox]{justify-self:end}
@media (max-width:640px){.mt-set.wide{grid-template-columns:minmax(0,1fr)}}
#meetings textarea{width:100%;box-sizing:border-box;min-height:140px}
#meetings input[type=text],#meetings textarea,#meetings select{background:var(--surface-2);color:var(--ink);border:1px solid var(--line);border-radius:7px;padding:7px 10px;font-size:13px;max-width:100%}`;
    document.head.appendChild(s);
  }

  const btn = (act, label, id, cls) => `<button class="btn${cls || ''}" data-mt="${act}"${id === undefined || id === '' ? '' : ` data-id="${E(id)}"`}>${label}</button>`;
  const chip = (m) => `<span class="mt-chip${m.status === 'failed' ? ' bad' : m.status === 'stopped' ? ' warn' : ''}">${E(STATUS[m.status] || m.status)}</span>`;
  const day = (ts) => new Date(ts * 1000).toLocaleString();
  const size = (n) => (n >= 1e9 ? (n / 1e9).toFixed(1) + ' GB' : n >= 1e6 ? Math.round(n / 1e6) + ' MB' : Math.max(1, Math.round(n / 1e3)) + ' KB');
  const length = (s) => { const m = Math.round(s / 60); return m >= 60 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${Math.max(1, m)} min`; };

  function speechNote() {
    const s = data.speech;
    if (!s.ready) return 'Recordings need speech to text, which is not set up yet: <a href="#agents">ABP Agents</a>, Voice &amp; chat apps. Transcripts work without it.';
    if (!s.ffmpeg) return 'Recordings need ffmpeg, which was not found: set its path in the Video Studio settings. Transcripts work without it.';
    return s.sent_to ? `Recordings are sent to <b>${E(s.sent_to)}</b> to be turned into text.` : 'Recordings are turned into text on this computer.';
  }

  function listHtml() {
    const rows = data.meetings.map((m) => `<li class="mt-item"><div class="mt-main"><button class="mt-open" data-mt="open" data-id="${E(m.id)}">${E(m.title)}</button>
        <div class="mt-note">${E(day(m.created))}${m.length_s ? ' · ' + E(length(m.length_s)) : ''}${m.actions ? ` · ${m.actions} action item${m.actions === 1 ? '' : 's'}` : ''}</div>
        ${m.error ? `<div>${E(m.error)}</div>` : m.progress ? `<div class="mt-note">${E(m.progress)}</div>` : m.summary ? `<div>${E(m.summary)}</div>` : ''}</div>
      <div class="mt-act">${chip(m)}${ACTIVE.includes(m.status) ? btn('stop', 'Stop', m.id) : m.status === 'ready' ? '' : btn('retry', 'Try again', m.id)}${btn('delete', 'Delete', m.id)}</div></li>`).join('');
    const s = data.settings;
    return `<div class="mt-bar"><input type="text" id="mt-title" placeholder="Title (optional)" aria-label="Title" maxlength="200">
        ${sending ? `<span class="mt-note" role="status">Adding ${E(sending.name)}…</span>${btn('cancel', 'Cancel')}`
    : `<button class="btn primary" data-mt="pick">Add a recording or transcript</button>${btn('paste', paste ? 'Close' : 'Paste a transcript')}`}
        <input type="file" id="mt-file" accept="${ACCEPT}" hidden></div>
      ${paste ? `<div><textarea id="mt-text" aria-label="Transcript" placeholder="Paste what was said"></textarea><div class="mt-bar"><button class="btn primary" data-mt="add-text">Write the notes</button></div></div>` : ''}
      <p class="mt-note">${speechNote()}</p>
      ${rows ? `<ul class="mt-list">${rows}</ul>` : '<p class="mt-note">No meetings yet.</p>'}
      <h3>Settings</h3>
      <label class="mt-set wide"><span>Model that writes the notes<br><span class="mt-note">As provider/model. Blank: the best local model. Any other model gets the whole transcript.</span></span><input type="text" id="mt-set-model" data-set="model" value="${E(s.model)}" placeholder="Best local model"></label>
      <label class="mt-set"><span>Keep recordings<br><span class="mt-note">Off: a recording is deleted once its notes are written. The transcript stays.</span></span><input type="checkbox" id="mt-set-keep" data-set="keep_audio"${s.keep_audio ? ' checked' : ''}></label>
      <label class="mt-set"><span>Agents may read meetings<br><span class="mt-note">Gives every ABP agent a tool to look up notes and transcripts, whatever model it runs on.</span></span><input type="checkbox" id="mt-set-agents" data-set="agents_may_read"${s.agents_may_read ? ' checked' : ''}></label>`;
  }

  const basis = (x) => (x.found ? `<span class="mt-quote">“${E(x.quote)}”</span>` : '<span class="mt-quote"><span class="mt-chip warn">Check this</span> The words it is based on are not in the transcript.</span>');

  function meetingHtml() {
    const m = open;
    const n = m.notes;
    const active = ACTIVE.includes(m.status);
    const who = (a) => [a.owner, a.due && 'due ' + a.due].filter(Boolean).map(E).join(', ');
    const board = n && n.actions.length && bots && bots.length ? `<label class="mt-note">Kanban board of <select id="mt-bot">${bots.map((b) => `<option value="${E(b.id)}"${String(b.id) === bot ? ' selected' : ''}>${E(b.name)}</option>`).join('')}</select></label>` : '';
    return `<div class="mt-bar">${btn('back', 'All meetings')}<input type="text" id="mt-rename" value="${E(m.title)}" aria-label="Title" maxlength="200">${chip(m)}</div>
      <p class="mt-note">${E(day(m.created))}${m.model ? ' · notes by ' + E(m.model) : ''}${m.audio ? ' · recording ' + E(size(m.audio_bytes)) : ''}</p>
      ${m.error ? `<p class="mt-alert">${E(m.error)}</p>` : ''}${m.progress ? `<p class="mt-note" role="status">${E(m.progress)}</p>` : ''}
      <div class="mt-bar">${active ? btn('stop', 'Stop', m.id) : btn('retry', n ? 'Write the notes again' : 'Try again', m.id)}${n ? btn('copy', 'Copy') + btn('save', 'Save as Markdown') : ''}${m.audio && !active ? btn('drop', 'Delete the recording', m.id) : ''}${btn('delete', 'Delete the meeting', m.id)}</div>
      <div class="mt-body">${n ? `<h3>Summary</h3><p>${E(n.summary)}</p>
        ${n.decisions.length ? `<h3>Decisions</h3><ul>${n.decisions.map((d) => `<li>${E(d.text)}${basis(d)}</li>`).join('')}</ul>` : ''}
        ${n.actions.length ? `<h3>Action items</h3>${board}<ul class="mt-list">${n.actions.map((a, i) => `<li class="mt-item"><div class="mt-main">${E(a.text)}${who(a) ? ` <b>(${who(a)})</b>` : ''}${basis(a)}</div><div class="mt-act">${board ? btn('card', 'Add to Kanban', i) : ''}</div></li>`).join('')}</ul>` : ''}
        ${n.questions.length ? `<h3>Open questions</h3><ul>${n.questions.map((q) => `<li>${E(q)}</li>`).join('')}</ul>` : ''}` : ''}
        ${m.segments.length ? `<h3>Transcript</h3>${btn('words', words ? 'Hide' : 'Show')}${words ? `<div class="mt-words" tabindex="0">${m.segments.map((s) => (s.start == null ? '' : `<b>${clock(s.start)}</b> `) + E(s.text)).join('\n\n')}</div>` : ''}` : ''}</div>`;
  }

  function clock(sec) {
    const s = Math.floor(sec);
    const two = (x) => String(x).padStart(2, '0');
    return s >= 3600 ? `${Math.floor(s / 3600)}:${two(Math.floor(s / 60) % 60)}:${two(s % 60)}` : `${Math.floor(s / 60)}:${two(s % 60)}`;
  }

  function render() {
    const root = $('mt-root');
    if (!root) return;
    const at = document.activeElement && root.contains(document.activeElement) ? document.activeElement.id : '';
    const typed = ['mt-title', 'mt-text', 'mt-set-model', 'mt-rename'].map((i) => [i, $(i)]).filter((x) => x[1] && x[1].value !== x[1].defaultValue).map((x) => [x[0], x[1].value]);
    const box = root.querySelector('.mt-words');
    const top = box ? box.scrollTop : 0;
    root.innerHTML = `<p class="mt-alert" id="mt-alert" role="alert"${err ? '' : ' hidden'}>${E(err)}</p>${msg ? `<p class="mt-note" role="status">${E(msg)}</p>` : ''}
      ${open ? meetingHtml() : data ? listHtml() : err ? '' : '<p class="mt-note">Loading…</p>'}`;
    typed.forEach(([i, v]) => { if ($(i)) $(i).value = v; });
    const now = root.querySelector('.mt-words');
    if (now) now.scrollTop = top;
    if (at && $(at)) $(at).focus();
  }

  const shown = () => { const s = $('meetings'); return !!s && s.offsetParent !== null && !document.hidden; };

  function again() {                       // look again while something is being worked on
    clearTimeout(timer);
    const busy = open ? ACTIVE.includes(open.status) : data && data.meetings.some((m) => ACTIVE.includes(m.status));
    if (busy) timer = setTimeout(() => (shown() ? load(true) : again()), 3000);
  }

  async function load(quiet) {
    const mine = ++turn;
    const was = JSON.stringify([open, data]);
    try {
      if (open) {
        const m = await api('/api/meetings/' + key(open.id));
        if (mine !== turn) return;
        open = m;
        if (!bots) bots = (await api('/api/bots')).map((b) => ({ id: b.id, name: b.name || 'bot ' + b.id }));
        if (!bot && bots.length) bot = String(bots[0].id);
      } else {
        const d = await api('/api/meetings');
        if (mine !== turn) return;
        data = d;
      }
      if (!quiet) err = '';
    } catch (e) { if (mine !== turn) return; err = errText(e); }
    if (mine !== turn) return;
    if (!quiet || err || JSON.stringify([open, data]) !== was) render();
    again();
  }

  async function add(file) {
    const ctl = new AbortController();
    sending = { name: file.name, ctl };
    const title = val('mt-title');
    msg = '';
    err = '';
    render();
    try {
      // The caller's own signal: the page's 20-second limit is far too short for a recording.
      await api(`/api/meetings?filename=${encodeURIComponent(file.name)}&title=${encodeURIComponent(title)}`, { method: 'POST', body: file, signal: ctl.signal });
      if ($('mt-title')) $('mt-title').value = '';
      msg = 'Added. The notes appear here when they are written.';
    } catch (e) { if (!ctl.signal.aborted) err = errText(e); }
    sending = null;
    const kept = err;
    await load();
    if (kept) { err = kept; render(); }
  }

  async function act(what, el) {
    const id = el.dataset.id;
    const m = open || (data && data.meetings.find((x) => x.id === id));
    if (what === 'pick') return $('mt-file').click();
    if (what === 'cancel') { if (sending) sending.ctl.abort(); return undefined; }
    if (what === 'paste') { paste = !paste; return render(); }
    if (what === 'words') { words = !words; return render(); }
    if (what === 'open') { open = { ...m, segments: [], notes: null }; words = false; msg = ''; err = ''; return load(); }
    if (what === 'back') { open = null; msg = ''; err = ''; return load(); }
    if (what === 'delete' && !window.confirm(`Delete "${m.title}", its notes, transcript and recording? This cannot be undone.`)) return undefined;
    if (what === 'drop' && !window.confirm('Delete the recording? The notes and the transcript stay. This cannot be undone.')) return undefined;
    msg = '';
    err = '';
    el.disabled = true;
    try {
      if (what === 'add-text') {
        const text = $('mt-text').value;
        if (!text.trim()) { err = 'Paste the transcript first.'; el.disabled = false; return complain(); }
        await send('/api/meetings/text', 'POST', { title: val('mt-title'), text });
        $('mt-text').value = '';
        $('mt-title').value = '';
        paste = false;
        msg = 'Added. The notes appear here when they are written.';
      }
      if (what === 'retry') await send(`/api/meetings/${key(id)}/retry`, 'POST');
      if (what === 'stop') await send(`/api/meetings/${key(id)}/stop`, 'POST');
      if (what === 'drop') await send(`/api/meetings/${key(id)}/audio`, 'DELETE');
      if (what === 'delete') { await send(`/api/meetings/${key(id)}`, 'DELETE'); open = null; }
      if (what === 'copy' || what === 'save') {
        const md = (await api(`/api/meetings/${key(open.id)}/markdown`)).markdown;
        if (what === 'copy') { await navigator.clipboard.writeText(md); msg = 'Copied.'; } else {
          const a = document.createElement('a');
          a.href = URL.createObjectURL(new Blob([md], { type: 'text/markdown' }));
          a.download = (open.title.replace(/[^\p{L}\p{N} _-]+/gu, '').trim() || 'meeting') + '.md';
          a.click();
          setTimeout(() => URL.revokeObjectURL(a.href), 10000);
        }
        return render();
      }
      if (what === 'card') {
        const a = open.notes.actions[Number(id)];
        const more = [a.owner, a.due && 'due ' + a.due].filter(Boolean).join(', ');
        await send('/api/kanban/cards', 'POST', { instance_id: Number(bot), text: a.text + (more ? ` (${more})` : '') });
        msg = 'Added to the Kanban board.';
        render();
        return undefined;
      }
    } catch (e) { err = errText(e); el.disabled = false; return complain(); }
    return load();
  }

  function complain() {                    // without redrawing, so what was typed stays
    const a = $('mt-alert');
    if (!a) return;
    a.textContent = err;
    a.hidden = false;
  }

  async function saveSetting(el) {
    const v = el.type === 'checkbox' ? el.checked : el.value.trim();
    msg = '';
    err = '';
    try { data.settings = await send('/api/meetings/settings', 'PUT', { [el.dataset.set]: v }); msg = 'Saved.'; } catch (e) { err = 'Not saved: ' + errText(e); if (el.type === 'checkbox') el.checked = !v; return complain(); }
    const model = $('mt-set-model');          // a name that was refused does not stay behind and look saved
    if (model) model.value = model.defaultValue = data.settings.model;
    return render();
  }

  async function rename(el) {
    try { open = await send('/api/meetings/' + key(open.id), 'PATCH', { title: el.value }); el.defaultValue = el.value = open.title; err = ''; msg = 'Renamed.'; render(); } catch (e) { err = errText(e); complain(); }
  }

  function init() {
    const root = $('mt-root');
    if (!root || !window.ABP || !window.ABP.whenShown) return;
    css();
    root.addEventListener('click', (ev) => { const el = ev.target.closest('[data-mt]'); if (el) act(el.dataset.mt, el); });
    root.addEventListener('change', (ev) => {
      const t = ev.target;
      if (t.dataset.set) return saveSetting(t);
      if (t.id === 'mt-rename') return rename(t);
      if (t.id === 'mt-bot') { bot = t.value; return undefined; }
      if (t.id === 'mt-file' && t.files[0]) return add(t.files[0]);
      return undefined;
    });
    window.ABP.whenShown('meetings', () => load());
  }
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init); else init();
})(typeof window.api === 'function' ? window.api : (typeof api === 'function' ? api : null));
