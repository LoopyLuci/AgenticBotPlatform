// The helper agent of a Factory run and the sandbox agents work in: one form for any agent, shown in the Agentic Workspace
// (the Factory button) and in Settings. Reads and writes /api/local-chat/helper; the next run uses it, nothing restarts.
// Identical in the dashboard (bot/dashboard/static/) and the desktop app (desktop-app/ui/).
//   ABP.agentAccess.load()        read it again; ABP.agentAccess.html() the form; .onChange(fn) after every change
//   ABP.agentAccess.label()       the choice in a few words, for a button
(function () {
  'use strict';
  var ABP = window.ABP = window.ABP || {};
  var st = null, err = '', listeners = [], custom = false, poll = null;
  var E = function (s) { return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) { return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]; }); };
  var ROLE = {
    off: ['No helper', 'The local model plans and does the work alone.'],
    auto: ['Automatic', 'Works in the sandbox when it can, otherwise it plans.'],
    advisor: ['Plans only', 'Writes the plan, with no tools. The local model makes the changes.'],
    confined: ['Works in the sandbox', 'Makes the changes itself, inside the sandbox below.'],
  };
  var BOX = {
    wsl_vm: ['Linux virtual machine', 'A fresh machine for each task, thrown away afterwards. It sees only the task\'s copy of the code.'],
    appcontainer: ['Windows AppContainer', 'Windows\' own app isolation. Lighter, but some agents cannot edit existing files in it.'],
  };
  function toast(m, t) { if (typeof window.showToast === 'function') window.showToast(m, t); }
  function message(e) { var m = e && e.message ? e.message : String(e); try { m = JSON.parse(m).detail || m; } catch (_) { /* plain text */ } return String(m); }
  function tell() { listeners.forEach(function (fn) { try { fn(st); } catch (_) { /* a panel that is gone */ } }); }
  function load() {
    if (typeof api !== 'function') return Promise.resolve();
    return api('/api/local-chat/helper').then(function (d) { st = d; err = ''; watchImage(); }, function (e) { err = message(e); }).then(tell);
  }
  function watchImage() {                                        // the sandbox image updates in the background
    var on = st && st.image && st.image.building;
    if (on && !poll) poll = setInterval(load, 15000);
    if (!on && poll) {
      clearInterval(poll); poll = null;
      toast(st.image.error ? 'The sandbox image was not updated: ' + st.image.error : 'The sandbox image is up to date.', st.image.error ? 'error' : undefined);
    }
  }
  function save(change) {
    return api('/api/local-chat/helper', { method: 'PUT', body: JSON.stringify(change) }).then(function (d) { st = d; toast('Saved. The next Factory run uses it.'); },
      function (e) { toast(message(e), 'error'); }).then(tell);
  }
  function agentName(id) {
    if (id === 'auto') return st.auto_agent ? 'Automatic (' + st.auto_agent + ')' : 'Automatic';
    if (id.indexOf('model:') === 0) return id.slice(6);
    var a = st.agents.filter(function (x) { return x.id === id; })[0];
    return a ? a.name : id;
  }
  function label() {
    if (!st) return 'Helper agent';
    return st.role === 'off' ? 'No helper' : 'Helper: ' + agentName(st.agent);
  }
  function radio(name, value, on, title, desc, disabled) {
    return '<label class="opt' + (on ? ' on' : '') + (disabled ? ' off' : '') + '"><input type="radio" name="aa-' + name + '" data-aa="' + name + '" value="' + E(value) + '"' + (on ? ' checked' : '') + (disabled ? ' disabled' : '') + '><span><b>' + E(title) + '</b><small>' + E(desc) + '</small></span></label>';
  }
  function html() {
    if (!st) return '<p class="cardnote">' + E(err || 'Reading the settings…') + '</p>';
    var isModel = custom || st.agent.indexOf('model:') === 0;
    var picked = st.agents.filter(function (a) { return a.id === (st.agent === 'auto' ? 'grok' : st.agent); })[0];
    var canWork = !isModel && !!picked && picked.can_work;
    var works = st.role === 'confined' || st.role === 'auto';
    var now = st.now, im = st.image;
    var nowText = now.role === 'off' ? 'The local model works alone' + (now.why ? ': ' + now.why : '') + '.'
      : now.role === 'confined' ? now.name + ' does the work in the sandbox.' : now.name + ' plans, the local model makes the changes' + (now.why ? ' (' + now.why + ')' : '') + '.';
    var models = ((ABP.localChat && ABP.localChat.state.catalog && ABP.localChat.state.catalog.models) || []).filter(function (m) { return String(m.id).indexOf('/') > 0 && m.kind === 'chat'; });
    return '<div class="aa">' +
      '<div class="opt-group"><h4>Helper agent</h4><p class="cardnote">A second agent that joins Factory runs. Any agent or model can plan.</p>' +
      '<select class="aa-select" data-aa="agent" aria-label="Helper agent"' + (st.role === 'off' ? ' disabled' : '') + '><option value="auto"' + (!isModel && st.agent === 'auto' ? ' selected' : '') + '>' + E(agentName('auto')) + '</option>' +
      st.agents.map(function (a) { return '<option value="' + E(a.id) + '"' + (!isModel && st.agent === a.id ? ' selected' : '') + '>' + E(a.name + (a.installed ? '' : ' (not installed)')) + '</option>'; }).join('') +
      '<option value="model"' + (isModel ? ' selected' : '') + '>A model I choose…</option></select>' +
      (isModel ? '<input type="text" class="aa-select" data-aa="model" list="aa-models" aria-label="The helper model, as provider/model" placeholder="provider/model" value="' + E(st.agent.indexOf('model:') === 0 ? st.agent.slice(6) : '') + '"><datalist id="aa-models">' + models.map(function (m) { return '<option value="' + E(m.id) + '">' + E(m.name) + '</option>'; }).join('') + '</datalist>' : '') + '</div>' +
      '<div class="opt-group"><h4>What it does</h4>' + ['auto', 'advisor', 'confined', 'off'].filter(function (r) { return st.roles.indexOf(r) >= 0; }).map(function (r) {
        var blocked = r === 'confined' && !canWork;
        return radio('role', r, st.role === r, ROLE[r][0], blocked ? agentName(st.agent) + ' can plan, but cannot work inside the sandbox yet.' : ROLE[r][1], blocked && st.role !== r);
      }).join('') + '</div>' +
      '<div class="opt-group"><h4>Sandbox</h4><p class="cardnote">Where a helper that makes changes runs. The local model always works in an AppContainer without internet.</p>' + st.sandboxes.map(function (b) {
        var t = BOX[b.id] || [b.id, ''];
        return radio('sandbox', b.id, st.sandbox === b.id, t[0], b.ready ? t[1] : 'Not set up on this computer.');
      }).join('') +
      '<label class="settingrow"><div><div class="st">Internet in the sandbox</div><div class="sd">Never this computer or your home network. A cloud agent needs it to work there.</div></div><input type="checkbox" class="sw" data-aa="internet" aria-label="Internet in the sandbox"' + (st.internet ? ' checked' : '') + '></label>' +
      (im.building ? '<p class="cardnote" role="status">Updating the sandbox image…</p>' : im.stale ? '<div class="settingrow"><div><div class="st">Sandbox image update</div><div class="sd">Version ' + E(im.host_version) + ' is ready; the sandbox has ' + E(im.version || 'an older one') + '.</div></div><button type="button" class="btn" data-aa="image">Update</button></div>' : '') +
      (im.error && !im.building ? '<p class="cardnote aa-warn">The last image update failed: ' + E(im.error) + '</p>' : '') + '</div>' +
      '<p class="aa-now' + (works && now.role === 'off' ? ' aa-warn' : '') + '" role="status"><b>Next run:</b> ' + E(nowText) + '</p></div>';
  }
  document.addEventListener('change', function (ev) {
    var t = ev.target, k = t.dataset && t.dataset.aa;
    if (!k || !st) return;
    if (k === 'agent') {
      custom = t.value === 'model';
      if (custom) { tell(); return; }
      save({ agent: t.value });
    } else if (k === 'model') {
      var ref = t.value.trim();
      if (ref) save({ agent: 'model:' + ref }).then(function () { custom = false; tell(); });
    } else if (k === 'internet') save({ internet: t.checked });
    else if (k === 'role' || k === 'sandbox') { var c = {}; c[k] = t.value; save(c); }
  });
  document.addEventListener('click', function (ev) {
    var b = ev.target.closest && ev.target.closest('button[data-aa="image"]');
    if (!b) return;
    b.disabled = true;
    api('/api/local-chat/grok-vm/rebuild', { method: 'POST', body: '{}' }).then(function () { toast('Updating the sandbox image. The current one keeps working until it is done.'); return load(); },
      function (e) { toast(message(e), 'error'); b.disabled = false; });
  });
  ABP.agentAccess = { load: load, html: html, label: label, onChange: function (fn) { listeners.push(fn); }, get: function () { return st; } };
})();
