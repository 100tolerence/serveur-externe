/* Sentinel — machines table + PC sheet per category (System, Network, Processes).
   Also: per-reader permission enforcement (locked categories), sortable process
   columns, ipconfig-style network view, and real confirm popups (uiConfirm). */
(function () {
  var rowsEl = document.getElementById('rows');
  if (!rowsEl) return;

  var tableCard = document.getElementById('table-card');
  var emptyBox = document.getElementById('empty');
  var noRes = document.getElementById('nores');
  var banner = document.getElementById('conn-banner');
  var refreshTxt = document.getElementById('refresh-txt');
  var liveDot = document.getElementById('live-dot');
  var searchInput = document.getElementById('search');
  var chipsBox = document.getElementById('chips');

  var table = document.getElementById('machines-table');
  var IS_ADMIN = table && table.dataset.admin === '1';
  var CSRF = table ? table.dataset.csrf : '';
  var PERMS = {};
  try { PERMS = JSON.parse(table.dataset.perms || '{}') || {}; } catch (e) { PERMS = {}; }
  function can(perm) { return !!IS_ADMIN || !!PERMS[perm]; }

  var REFRESH_MS = 5000;
  var state = { machines: [], threshold: 30, offset: 0, lastFetch: 0, connected: false, filter: 'all', q: '', hint: 10 };
  var rows = new Map();   // machine_id -> <tr>

  function $(id) { return document.getElementById(id); }
  function nowSec() { return Date.now() / 1000 + state.offset; }

  function fmtDur(s) {
    if (!isFinite(s) || s < 0) return '–';
    s = Math.floor(s);
    if (s < 60) return s + ' s';
    var m = Math.floor(s / 60);
    if (m < 60) return m + ' min ' + String(s % 60).padStart(2, '0') + ' s';
    var h = Math.floor(m / 60);
    if (h < 24) return h + ' h ' + String(m % 60).padStart(2, '0') + ' min';
    return Math.floor(h / 24) + ' d ' + (h % 24) + ' h';
  }

  var fmtTime = new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  var fmtDay = new Intl.DateTimeFormat('en-GB', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' });
  function fmtLast(ts) {
    var d = new Date(ts * 1000);
    return (d.toDateString() === new Date().toDateString() ? fmtTime : fmtDay).format(d);
  }

  function setConnected(ok) {
    state.connected = ok;
    banner.classList.toggle('hidden', ok);
    liveDot.classList.toggle('dot-ok', ok);
    liveDot.classList.toggle('dot-bad', !ok);
  }

  async function fetchMachines() {
    try {
      var r = await fetch('/api/machines', { headers: { 'Accept': 'application/json' }, cache: 'no-store' });
      if (r.status === 401) { window.location.href = '/login'; return; }
      if (!r.ok) throw new Error('HTTP ' + r.status);
      var data = await r.json();
      state.machines = data.machines || [];
      state.threshold = data.threshold || 30;
      state.hint = data.heartbeat_hint || 10;
      state.offset = data.now ? data.now - Date.now() / 1000 : 0;
      state.lastFetch = Date.now();
      setConnected(true);
      render();
    } catch (e) {
      setConnected(false);
    }
  }

  function isOnline(m, t) { return t - m.last_seen <= state.threshold; }

  function visibleMachines(t) {
    var q = state.q.trim().toLowerCase();
    var list = state.machines.filter(function (m) {
      var on = isOnline(m, t);
      if (state.filter === 'online' && !on) return false;
      if (state.filter === 'offline' && on) return false;
      if (!q) return true;
      return [m.name, m.os_user, m.ip, m.os_info].some(function (v) {
        return (v || '').toLowerCase().indexOf(q) !== -1;
      });
    });
    list.sort(function (a, b) {
      var oa = isOnline(a, t), ob = isOnline(b, t);
      if (oa !== ob) return oa ? -1 : 1;
      return b.last_seen - a.last_seen;
    });
    return list;
  }

  function cell(tr, cls) {
    var td = document.createElement('td');
    if (cls) td.className = cls;
    tr.appendChild(td);
    return td;
  }

  function buildRow(m) {
    var tr = document.createElement('tr');
    tr.dataset.id = m.machine_id;

    var tdState = cell(tr, 'c-state');
    var dot = document.createElement('i');
    dot.className = 'dot';
    var stateTxt = document.createElement('span');
    tdState.appendChild(dot);
    tdState.appendChild(stateTxt);

    var tdName = cell(tr, 'c-name');
    var name = document.createElement('span');
    name.className = 'strong';
    var id = document.createElement('span');
    id.className = 'sub num';
    tdName.appendChild(name);
    tdName.appendChild(id);

    var tdUser = cell(tr);
    var tdOs = cell(tr);
    var tdIp = cell(tr, 'num');
    var tdDur = cell(tr, 'tnum');
    var tdUp = cell(tr, 'tnum muted');
    if (can('delete_machine')) {
      var tdAct = cell(tr, 'td-actions');
      var del = document.createElement('button');
      del.type = 'button';
      del.className = 'icon-btn row-del';
      del.setAttribute('aria-label', 'Delete this machine');
      del.title = 'Delete this machine';
      del.innerHTML = '<svg class="ic" aria-hidden="true"><use href="#i-trash"/></svg>';
      del.addEventListener('click', function () { deleteMachine(tr.dataset.id, tr._els.name.textContent); });
      tdAct.appendChild(del);
    }

    tr._els = { dot: dot, stateTxt: stateTxt, name: name, id: id, user: tdUser, os: tdOs, ip: tdIp, dur: tdDur, up: tdUp };

    // Row click (outside the delete button) => PC sheet.
    tr.addEventListener('click', function (ev) {
      if (ev.target.closest('.row-del')) return;
      var m = machineById(tr.dataset.id);
      if (m) openModal(m);
    });

    return tr;
  }

  async function deleteMachine(id, name) {
    var okgo = await window.uiConfirm({
      title: 'Delete machine',
      message: 'Remove "' + name + '" from the list? If the script still runs on this PC, it will reappear at its next heartbeat.',
      ok: 'Delete',
      icon: 'trash'
    });
    if (!okgo) return;
    try {
      var r = await fetch('/api/machines/' + encodeURIComponent(id), {
        method: 'DELETE',
        headers: { 'X-CSRF-Token': CSRF, 'Accept': 'application/json' }
      });
      if (r.status === 401) { window.location.href = '/login'; return; }
      if (!r.ok) throw new Error('HTTP ' + r.status);
      state.machines = state.machines.filter(function (m) { return m.machine_id !== id; });
      render();
    } catch (e) {
      window.uiToast('Delete failed. Reload the page and try again.', 'bad');
    }
  }

  function updateRow(tr, m, t) {
    var e = tr._els;
    var since = Math.max(t - m.last_seen, 0);
    var on = since <= state.threshold;

    tr.classList.toggle('is-off', !on);
    e.dot.className = 'dot ' + (on ? 'dot-ok' : 'dot-bad');
    e.stateTxt.textContent = on ? 'Online' : 'Offline';
    e.name.textContent = m.name || 'Unknown-PC';
    e.id.textContent = String(m.machine_id).slice(0, 8);
    e.user.textContent = m.os_user || '—';
    e.user.classList.toggle('muted', !m.os_user);
    e.os.textContent = m.os_info || '—';
    e.ip.textContent = m.ip || '—';
    e.dur.title = m.last_seen ? 'Last signal: ' + fmtLast(m.last_seen) : '';
    e.dur.textContent = on ? fmtDur(since) + ' ago' : 'Offline for ' + fmtDur(since);

    if (m.client_started_at > 0) {
      e.up.textContent = on ? fmtDur(t - m.client_started_at) : '—';
    } else {
      e.up.textContent = '—';
    }
  }

  function render() {
    var t = nowSec();
    var total = state.machines.length;
    var online = state.machines.filter(function (m) { return isOnline(m, t); }).length;
    var offline = total - online;

    $('stat-total').textContent = total;
    $('stat-online').textContent = online;
    $('stat-offline').textContent = offline;
    $('c-all').textContent = total;
    $('c-on').textContent = online;
    $('c-off').textContent = offline;
    document.title = '(' + online + '/' + total + ') Machines — Sentinel';

    emptyBox.classList.toggle('hidden', total !== 0);
    tableCard.classList.toggle('hidden', total === 0);
    if (total === 0) { rowsEl.innerHTML = ''; rows.clear(); return; }

    var list = visibleMachines(t);
    noRes.classList.toggle('hidden', list.length !== 0);

    var wanted = {};
    list.forEach(function (m) { wanted[m.machine_id] = true; });
    rows.forEach(function (el, id) {
      if (!wanted[id]) { el.remove(); rows.delete(id); }
    });

    list.forEach(function (m, i) {
      var tr = rows.get(m.machine_id);
      if (!tr) { tr = buildRow(m); rows.set(m.machine_id, tr); }
      updateRow(tr, m, t);
      if (rowsEl.children[i] !== tr) rowsEl.insertBefore(tr, rowsEl.children[i] || null);
    });

    syncModal();
  }

  function tick() {
    if (state.lastFetch) {
      refreshTxt.textContent = state.connected
        ? 'Updated ' + Math.max(0, Math.round((Date.now() - state.lastFetch) / 1000)) + ' s ago'
        : 'Reconnecting…';
    }
    render();
  }

  searchInput.addEventListener('input', function () { state.q = this.value; render(); });
  chipsBox.addEventListener('click', function (ev) {
    var btn = ev.target.closest('.seg-btn');
    if (!btn) return;
    chipsBox.querySelectorAll('.seg-btn').forEach(function (b) { b.classList.remove('active'); });
    btn.classList.add('active');
    state.filter = btn.dataset.f;
    render();
  });

  /* ================= PC sheet (modal) =================
     Opens on row click; only the cross button closes it.
     Categories the reader is not allowed to see stay visible
     but locked (lock icon). Each allowed category shows the last
     known data from the server cache; "Collect" / "Re-collect"
     refresh it on demand, "Forget" (admin) clears it. */

  var pcm = {
    backdrop: document.getElementById('pc-modal'),
    title: document.getElementById('pcm-title'),
    sub: document.getElementById('pcm-sub'),
    close: document.getElementById('pcm-close'),
    menu: document.querySelector('#pc-modal .pcm-menu'),
    content: document.getElementById('pcm-content')
  };
  var pm = { machineId: null, timer: null, cat: null, awaiting: false, procs: [], total: 0, q: '', sort: { key: 'pid', dir: 1 } };

  var CATS = {
    sysinfo: {
      label: 'System', icon: 'chip',
      desc: 'PC name, MAC address, Windows key, processor, graphics card and storage (C:).'
    },
    reseau: {
      label: 'Network', icon: 'globe',
      desc: 'Adapters with their ipconfig-style details: IPv4 / IPv6 addresses, subnet mask, gateway, DNS.'
    },
    processus: {
      label: 'Processes', icon: 'monitor',
      desc: 'Running processes: sortable columns, with pause, resume and kill for each.'
    }
  };
  var CAT_LABEL = { sysinfo: 'System', reseau: 'Network', processus: 'Processes' };

  var SYS_FIELDS = [
    ['pc_name', 'PC name'],
    ['mac', 'MAC address'],
    ['win_key', 'Windows key'],
    ['cpu', 'Processor'],
    ['gpu', 'Graphics card'],
    ['disk', 'Storage (C:)']
  ];

  var STATUS_EN = {
    running: 'Running', stopped: 'Suspended', zombie: 'Zombie', sleeping: 'Sleeping',
    idle: 'Idle', dead: 'Terminated', waiting: 'Waiting', locked: 'Locked',
    'disk-sleep': 'Disk sleep', 'tracing-stop': 'Tracing stop'
  };
  var ACTION_DONE = { pause: 'suspended', resume: 'resumed', stop: 'killed' };

  function machineById(id) {
    return state.machines.find(function (m) { return m.machine_id === id; }) || null;
  }

  function stopPolling() {
    if (pm.timer) { clearInterval(pm.timer); pm.timer = null; }
  }

  function syncModalHead() {
    var m = machineById(pm.machineId);
    if (!m) return;
    pcm.title.textContent = m.name || 'Unknown-PC';
    while (pcm.sub.firstChild) pcm.sub.removeChild(pcm.sub.firstChild);
    var on = isOnline(m, nowSec());
    var dot = document.createElement('i');
    dot.className = 'dot ' + (on ? 'dot-ok' : 'dot-bad');
    pcm.sub.appendChild(dot);
    [['#' + String(m.machine_id).slice(0, 8), 'num'],
     [on ? 'Online' : 'Offline', ''],
     [m.os_user || '', ''],
     [m.os_info || '', ''],
     [m.ip || '', 'num']].forEach(function (p) {
      if (!p[0]) return;
      var s = document.createElement('span');
      if (p[1]) s.className = p[1];
      s.textContent = p[0];
      pcm.sub.appendChild(s);
    });
  }

  function syncModal() {
    if (!pm.machineId) return;
    if (!machineById(pm.machineId)) { closeModal(); return; }  // machine deleted
    syncModalHead();
  }

  function setMenuLocks() {
    pcm.menu.querySelectorAll('.menu-item').forEach(function (btn) {
      var locked = !!btn.dataset.perm && !can(btn.dataset.perm);
      btn.classList.toggle('locked', locked);
    });
  }

  function openModal(m) {
    stopPolling();
    pm.machineId = m.machine_id;
    pm.awaiting = false;
    pm.cat = null;
    pm.procs = [];
    pm.total = 0;
    pm.q = '';
    pm.sort = { key: 'pid', dir: 1 };
    syncModalHead();
    setMenuLocks();
    pcm.menu.querySelectorAll('.menu-item').forEach(function (b) { b.classList.remove('active'); });
    pcm.content.innerHTML = '<p class="pcm-hint">Select a category on the left.</p>';
    pcm.backdrop.classList.remove('hidden');
  }

  function closeModal() {
    stopPolling();
    pm.machineId = null;
    pm.awaiting = false;
    pm.cat = null;
    pm.procs = [];
    pcm.backdrop.classList.add('hidden');
    pcm.content.innerHTML = '';
  }

  // Closing: only the cross button. No other exit path.
  pcm.close.addEventListener('click', closeModal);

  pcm.menu.addEventListener('click', function (ev) {
    var btn = ev.target.closest('.menu-item');
    if (!btn || !btn.dataset.cat) return;
    if (btn.classList.contains('locked')) {
      renderLocked(btn.dataset.cat);
      return;
    }
    selectCategory(btn.dataset.cat);
  });

  function iconHtml(name) {
    return '<svg class="ic" aria-hidden="true"><use href="#i-' + name + '"/></svg>';
  }

  function setMenuActive(cat) {
    pcm.menu.querySelectorAll('.menu-item').forEach(function (b) {
      b.classList.toggle('active', b.dataset.cat === cat && !b.classList.contains('locked'));
    });
  }

  function showLoading(txt) {
    pcm.content.innerHTML = '';
    var box = document.createElement('div');
    box.className = 'pcm-loading';
    var dot = document.createElement('i');
    dot.className = 'dot dot-ok';
    var span = document.createElement('span');
    span.id = 'pcm-loading-txt';
    span.textContent = txt;
    box.appendChild(dot);
    box.appendChild(span);
    pcm.content.appendChild(box);
    var warn = document.createElement('div');
    warn.id = 'pcm-wait-warn';
    warn.className = 'notice notice-warn hidden';
    warn.textContent = 'This PC is currently offline — it will process the request when it comes back.';
    pcm.content.appendChild(warn);
  }

  function setLoadText(txt) {
    var el = document.getElementById('pcm-loading-txt');
    if (el) el.textContent = txt;
  }

  function renderLocked(cat) {
    stopPolling();
    setMenuActive(cat);
    pm.cat = null;
    pcm.content.innerHTML = '';
    var box = document.createElement('div');
    box.className = 'cat-prompt';
    var ico = document.createElement('span');
    ico.className = 'cat-ico cat-ico-locked';
    ico.innerHTML = iconHtml('lock');
    var title = document.createElement('p');
    title.className = 'cat-title';
    title.textContent = CATS[cat] ? CATS[cat].label : 'Category';
    var desc = document.createElement('p');
    desc.className = 'cat-desc';
    desc.textContent = 'This category is locked for your account. An administrator can grant you access to it from the Users page.';
    box.appendChild(ico);
    box.appendChild(title);
    box.appendChild(desc);
    pcm.content.appendChild(box);
  }

  /* Selecting a category: shows the last known data (server cache),
     collects nothing by itself. */
  async function selectCategory(cat) {
    if (!pm.machineId || !CATS[cat]) return;
    pm.cat = cat;
    pm.awaiting = false;
    pm.procs = [];
    pm.q = '';
    pm.sort = { key: 'pid', dir: 1 };
    stopPolling();
    setMenuActive(cat);
    showLoading('Loading the category…');
    try {
      var r = await fetch('/api/machines/' + encodeURIComponent(pm.machineId) + '/command?command=' + cat,
        { cache: 'no-store', headers: { 'Accept': 'application/json' } });
      if (r.status === 401) { window.location.href = '/login'; return; }
      if (r.status === 403) { renderLocked(cat); return; }
      if (!r.ok) throw new Error('HTTP ' + r.status);
      var data = await r.json();
      if (!data || !data.ok) throw new Error(data.error || 'invalid response');
      if (pm.cat !== cat) return;   // the user switched category meanwhile
      var c = data.command;
      if (!c) { renderPrompt(cat); return; }
      if (c.status === 'pending') { awaitPollView(cat); return; }   // collection already running: keep following it
      if (c.status === 'done') { renderData(cat, c.result || {}, c.finished_at); return; }
      renderError(cat, c.error || 'The collection failed on this PC.');
    } catch (e) {
      if (pm.cat === cat) renderError(cat, 'Cannot read the data: ' + e.message);
    }
  }

  function renderPrompt(cat) {
    var meta = CATS[cat];
    pcm.content.innerHTML = '';
    var box = document.createElement('div');
    box.className = 'cat-prompt';
    var ico = document.createElement('span');
    ico.className = 'cat-ico';
    ico.innerHTML = iconHtml(meta.icon);
    var title = document.createElement('p');
    title.className = 'cat-title';
    title.textContent = meta.label;
    var desc = document.createElement('p');
    desc.className = 'cat-desc';
    desc.textContent = meta.desc;
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn btn-primary btn-collect';
    btn.innerHTML = iconHtml('refresh') + '<span>Collect</span>';
    btn.addEventListener('click', function () { startCollect(cat); });
    box.appendChild(ico);
    box.appendChild(title);
    box.appendChild(desc);
    box.appendChild(btn);
    pcm.content.appendChild(box);
  }

  async function startCollect(cat) {
    if (!pm.machineId || pm.awaiting) return;
    showLoading('Sending the request to the server…');
    try {
      var r = await fetch('/api/machines/' + encodeURIComponent(pm.machineId) + '/command', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': CSRF, 'Accept': 'application/json' },
        body: JSON.stringify({ command: cat })
      });
      if (r.status === 401) { window.location.href = '/login'; return; }
      var data = await r.json().catch(function () { return {}; });
      if (!r.ok || !data.ok) throw new Error(data.error || ('HTTP ' + r.status));
    } catch (e) {
      renderError(cat, 'Request failed: ' + e.message);
      return;
    }
    pm.awaiting = true;
    if (!pm.machineId || pm.cat !== cat) { pm.awaiting = false; return; }  // closed / switched meanwhile
    awaitPollView(cat);
  }

  function awaitPollView(cat) {
    showLoading('Waiting for the PC — it will answer at its next heartbeat (~' + state.hint + ' s)…');
    stopPolling();
    pollCategory(cat);
    pm.timer = setInterval(function () { pollCategory(cat); }, 2000);
  }

  function pollCategory(cat) {
    if (!pm.machineId || pm.cat !== cat) { stopPolling(); return; }  // modal closed / category changed
    syncModalHead();
    var m = machineById(pm.machineId);
    var warnEl = document.getElementById('pcm-wait-warn');
    if (warnEl) warnEl.classList.toggle('hidden', !m || isOnline(m, nowSec()));
    fetch('/api/machines/' + encodeURIComponent(pm.machineId) + '/command?command=' + cat,
        { cache: 'no-store', headers: { 'Accept': 'application/json' } })
      .then(function (r) {
        if (r.status === 401) { window.location.href = '/login'; return null; }
        return r.json();
      })
      .then(function (data) {
        if (!pm.machineId || pm.cat !== cat) return;
        if (!data || !data.ok) return;
        var c = data.command;
        if (!c) { stopPolling(); pm.awaiting = false; renderPrompt(cat); return; }
        if (c.status === 'pending') {
          setLoadText('Collection running on the PC…');
          return;
        }
        stopPolling();
        pm.awaiting = false;
        if (c.status === 'done') renderData(cat, c.result || {}, c.finished_at);
        else renderError(cat, c.error || 'The collection failed on this PC.');
      })
      .catch(function () { setLoadText('Connection lost — retrying…'); });
  }

  async function forgetCategory(cat) {
    if (!pm.machineId || !IS_ADMIN) return;
    var okgo = await window.uiConfirm({
      title: 'Forget data',
      message: 'Forget the last "' + CAT_LABEL[cat] + '" data collected from this PC?',
      ok: 'Forget',
      icon: 'trash'
    });
    if (!okgo) return;
    try {
      var r = await fetch('/api/machines/' + encodeURIComponent(pm.machineId) + '/command?command=' + cat, {
        method: 'DELETE',
        headers: { 'X-CSRF-Token': CSRF, 'Accept': 'application/json' }
      });
      if (r.status === 401) { window.location.href = '/login'; return; }
      if (!r.ok) throw new Error('HTTP ' + r.status);
      if (pm.cat === cat) renderPrompt(cat);
    } catch (e) {
      window.uiToast('Forget failed. Reload the page and try again.', 'bad');
    }
  }

  /* Common header of data views: Re-collect / Forget / Copy all. */
  function buildDataHead(cat, result, finishedAt) {
    var head = document.createElement('div');
    head.className = 'info-head';
    var title = document.createElement('span');
    title.className = 'info-title';
    title.textContent = CAT_LABEL[cat];
    var right = document.createElement('div');
    right.className = 'head-actions';

    var time = document.createElement('span');
    time.className = 'info-time';
    time.textContent = finishedAt ? 'Collected at ' + fmtLast(finishedAt) : '';
    right.appendChild(time);

    var again = document.createElement('button');
    again.type = 'button';
    again.className = 'btn btn-sm';
    again.title = 'Run a new collection';
    again.innerHTML = iconHtml('refresh') + '<span>Re-collect</span>';
    again.addEventListener('click', function () { startCollect(cat); });
    right.appendChild(again);

    if (IS_ADMIN) {
      var forget = document.createElement('button');
      forget.type = 'button';
      forget.className = 'btn btn-sm btn-danger';
      forget.title = 'Clear the stored information';
      forget.innerHTML = iconHtml('trash') + '<span>Forget</span>';
      forget.addEventListener('click', function () { forgetCategory(cat); });
      right.appendChild(forget);
    }

    var copyAll = document.createElement('button');
    copyAll.type = 'button';
    copyAll.className = 'btn btn-sm copy-btn';
    copyAll.title = 'Copy everything';
    copyAll.innerHTML = iconHtml('copy') + '<span>Copy all</span>';
    copyAll.addEventListener('click', function () { window.uiCopy(plainAll(cat, result), copyAll); });
    right.appendChild(copyAll);

    head.appendChild(title);
    head.appendChild(right);
    return head;
  }

  function renderData(cat, result, finishedAt) {
    pcm.content.innerHTML = '';
    pcm.content.appendChild(buildDataHead(cat, result, finishedAt));
    if (cat === 'sysinfo') renderSystemeGrid(result);
    else if (cat === 'reseau') renderAdapters(result);
    else renderProcessus(result);
  }

  function renderError(cat, msg) {
    pm.awaiting = false;
    pcm.content.innerHTML = '';
    var n = document.createElement('div');
    n.className = 'notice notice-bad';
    n.innerHTML = iconHtml('alert');
    var s = document.createElement('span');
    s.textContent = msg;
    n.appendChild(s);
    pcm.content.appendChild(n);

    var box = document.createElement('div');
    box.className = 'cat-prompt cat-prompt-sm';
    var row = document.createElement('div');
    row.className = 'row-actions';
    var retry = document.createElement('button');
    retry.type = 'button';
    retry.className = 'btn btn-primary';
    retry.innerHTML = iconHtml('refresh') + '<span>Retry</span>';
    retry.addEventListener('click', function () { startCollect(cat); });
    row.appendChild(retry);
    if (IS_ADMIN) {
      var forget = document.createElement('button');
      forget.type = 'button';
      forget.className = 'btn btn-danger';
      forget.innerHTML = iconHtml('trash') + '<span>Forget</span>';
      forget.addEventListener('click', function () { forgetCategory(cat); });
      row.appendChild(forget);
    }
    box.appendChild(row);
    pcm.content.appendChild(box);
  }

  function isUnknown(v) {
    return !v || /^(unknown|n\/a|not available)$/i.test(v);
  }

  function appendInfoRow(grid, label, value, unknown) {
    var row = document.createElement('div');
    row.className = 'info-row';
    var lab = document.createElement('span');
    lab.className = 'info-label';
    lab.textContent = label;
    lab.title = label;
    var val = document.createElement('p');
    val.className = 'info-val';
    val.textContent = value;
    if (unknown) val.classList.add('unknown');
    var cp = document.createElement('button');
    cp.type = 'button';
    cp.className = 'icon-btn val-copy copy-btn';
    cp.title = 'Copy';
    cp.setAttribute('aria-label', 'Copy: ' + label);
    cp.innerHTML = iconHtml('copy');
    cp.addEventListener('click', function () { window.uiCopy(value, cp); });
    row.appendChild(lab);
    row.appendChild(val);
    row.appendChild(cp);
    grid.appendChild(row);
  }

  function renderSystemeGrid(result) {
    result = result || {};
    var grid = document.createElement('div');
    grid.className = 'info-grid';
    SYS_FIELDS.forEach(function (f) {
      var raw = String(result[f[0]] == null ? '' : result[f[0]]).trim();
      var value = isUnknown(raw) ? (raw ? raw : 'Not available') : raw;
      appendInfoRow(grid, f[1], value, isUnknown(raw));
    });
    pcm.content.appendChild(grid);
  }

  /* ---------- Network category: ipconfig-style, adapter by adapter ---------- */
  function ipv4Mask(prefix) {
    if (!prefix || prefix <= 0 || prefix > 32) return '';
    var bits = (0xFFFFFFFF << (32 - prefix)) >>> 0;
    return [(bits >>> 24) & 255, (bits >>> 16) & 255, (bits >>> 8) & 255, bits & 255].join('.');
  }

  function ipLabel(entry) {
    var fam = entry.family === 'IPv6' ? 'IPv6' : 'IPv4';
    var scope = entry.scope || 'global';
    if (fam === 'IPv4') {
      if (scope === 'link') return 'Autoconfiguration IPv4';
      if (scope === 'loopback') return 'IPv4 Address (loopback)';
      return 'IPv4 Address';
    }
    if (scope === 'link') return 'Link-local IPv6 Address';
    if (scope === 'ul') return 'Unique-local IPv6 Address';
    if (scope === 'loopback') return 'IPv6 Address (loopback)';
    return 'IPv6 Address';
  }

  function adapterStatusText(st) {
    var s = String(st || '').toLowerCase();
    if (!s) return '';
    if (s === 'up' || s === 'connected') return 'Up';
    if (s === 'down' || s === 'disconnected') return 'Disconnected';
    if (s === 'disabled') return 'Disabled';
    if (s === 'not present') return 'Not present';
    if (s === 'degraded') return 'Degraded';
    return st;
  }

  function renderAdapters(result) {
    result = result || {};
    var adapters = Array.isArray(result.adapters) ? result.adapters : [];

    if (!adapters.length && result.raw) {
      var pre = document.createElement('pre');
      pre.className = 'net-raw';
      pre.textContent = String(result.raw);
      pcm.content.appendChild(pre);
      return;
    }

    if (!adapters.length) {
      appendInfoRow(pcm.content, 'Network', 'Not available', true);
      return;
    }

    adapters.forEach(function (a) {
      var block = document.createElement('div');
      block.className = 'adapter';

      var head = document.createElement('div');
      head.className = 'adapter-head';
      var nm = document.createElement('span');
      nm.className = 'adapter-name strong';
      nm.textContent = a.name || 'Adapter';
      head.appendChild(nm);
      if (a.desc) {
        var ds = document.createElement('span');
        ds.className = 'adapter-desc muted';
        ds.textContent = a.desc;
        ds.title = a.desc;
        head.appendChild(ds);
      }
      var st = adapterStatusText(a.status);
      if (st) {
        var badge = document.createElement('span');
        badge.className = 'badge-status' + (st === 'Up' ? ' st-up' : '');
        badge.textContent = st;
        head.appendChild(badge);
      }
      block.appendChild(head);

      var grid = document.createElement('div');
      grid.className = 'info-grid';

      if (a.mac) appendInfoRow(grid, 'MAC Address', a.mac, false);
      if (a.speed) appendInfoRow(grid, 'Link Speed', a.speed, false);
      if (a.dns_suffix) appendInfoRow(grid, 'DNS Suffix', a.dns_suffix, false);

      (a.ips || []).forEach(function (entry) {
        appendInfoRow(grid, ipLabel(entry), entry.address + (entry.prefix ? ' / ' + entry.prefix : ''), false);
        if (entry.family === 'IPv4') {
          var mask = ipv4Mask(entry.prefix);
          if (mask) appendInfoRow(grid, 'Subnet Mask', mask, false);
        }
      });

      if (Array.isArray(a.gateway) && a.gateway.length) {
        appendInfoRow(grid, 'Default Gateway', a.gateway.join(', '), false);
      }
      if (Array.isArray(a.dns) && a.dns.length) {
        appendInfoRow(grid, 'DNS Servers', a.dns.join(', '), false);
      }

      block.appendChild(grid);
      pcm.content.appendChild(block);
    });
  }

  /* ---------- Processes category ---------- */
  function fmtNum(x, digits) { return Number(x || 0).toFixed(digits); }
  function fmtPct(v) { return v == null ? '—' : fmtNum(v, 1) + ' %'; }
  function fmtMem(mb) { return fmtNum(mb, 1) + ' MB'; }

  var PROC_COLUMNS = [
    { key: 'pid', label: 'PID' },
    { key: 'name', label: 'Name' },
    { key: 'user', label: 'User' },
    { key: 'cpu', label: 'CPU' },
    { key: 'mem_mb', label: 'Memory' },
    { key: 'status', label: 'State' }
  ];

  function renderProcessus(result) {
    pm.procs = Array.isArray(result.processes) ? result.processes : [];
    pm.total = result.count != null ? result.count : pm.procs.length;
    pm.q = '';
    pm.sort = { key: 'pid', dir: 1 };

    var noticeBox = document.createElement('div');
    noticeBox.id = 'proc-notice';
    pcm.content.appendChild(noticeBox);

    var bar = document.createElement('div');
    bar.className = 'proc-bar';
    var search = document.createElement('input');
    search.type = 'search';
    search.className = 'proc-search';
    search.placeholder = 'Filter by name, PID or user';
    search.autocomplete = 'off';
    search.addEventListener('input', function () { pm.q = this.value; renderProcTable(); });
    var count = document.createElement('span');
    count.className = 'proc-count';
    count.id = 'proc-count';
    bar.appendChild(search);
    bar.appendChild(count);
    pcm.content.appendChild(bar);

    var wrap = document.createElement('div');
    wrap.className = 'proc-wrap';
    var ptable = document.createElement('table');
    ptable.className = 'proc-table';
    var thead = document.createElement('thead');
    var hr = document.createElement('tr');
    PROC_COLUMNS.forEach(function (col) {
      var th = document.createElement('th');
      th.className = 'th-sort';
      th.dataset.key = col.key;
      th.title = 'Sort by ' + col.label.toLowerCase();
      hr.appendChild(th);
    });
    if (can('proc_action')) {
      var thA = document.createElement('th');
      thA.className = 'th-actions';
      thA.textContent = 'Actions';
      hr.appendChild(thA);
    }
    thead.appendChild(hr);
    ptable.appendChild(thead);
    var tbody = document.createElement('tbody');
    tbody.id = 'proc-tbody';
    ptable.appendChild(tbody);
    wrap.appendChild(ptable);
    pcm.content.appendChild(wrap);

    ptable.addEventListener('click', function (ev) {
      var th = ev.target.closest('.th-sort');
      if (th && th.dataset.key) {
        if (pm.sort.key === th.dataset.key) pm.sort.dir = -pm.sort.dir;
        else pm.sort = { key: th.dataset.key, dir: 1 };
        renderProcHead();
        renderProcTable();
        return;
      }
      var btn = ev.target.closest('.act-btn');
      if (!btn || btn.disabled) return;
      var tr = btn.closest('tr');
      if (!tr) return;
      processAction(parseInt(btn.dataset.pid, 10), btn.dataset.name, btn.dataset.action, tr);
    });

    renderProcHead();
    renderProcTable();
  }

  function renderProcHead() {
    var thead = pcm.content.querySelector('.proc-table thead tr');
    if (!thead) return;
    thead.querySelectorAll('.th-sort').forEach(function (th) {
      var col = PROC_COLUMNS.find(function (c) { return c.key === th.dataset.key; });
      th.innerHTML = col.label + (pm.sort.key === th.dataset.key
        ? '<span class="sort-ind">' + (pm.sort.dir === 1 ? '▲' : '▼') + '</span>'
        : '');
      th.classList.toggle('sorted', pm.sort.key === th.dataset.key);
    });
  }

  function procCompare(a, b) {
    var k = pm.sort.key, dir = pm.sort.dir;
    var va, vb;
    if (k === 'pid' || k === 'cpu' || k === 'mem_mb') {
      va = a[k] == null ? -1 : a[k];
      vb = b[k] == null ? -1 : b[k];
      return (va - vb) * dir;
    }
    if (k === 'status') {
      va = STATUS_EN[a.status] || a.status || '';
      vb = STATUS_EN[b.status] || b.status || '';
      return va.localeCompare(vb) * dir;
    }
    va = String(a[k] || '');
    vb = String(b[k] || '');
    return va.localeCompare(vb) * dir;
  }

  function actionBtn(action, p, title, cls) {
    var b = document.createElement('button');
    b.type = 'button';
    b.className = 'icon-btn act-btn ' + cls;
    b.title = title + ' — ' + (p.name || p.pid);
    b.setAttribute('aria-label', title + ' — ' + (p.name || p.pid));
    b.innerHTML = iconHtml(action === 'pause' ? 'pause' : action === 'resume' ? 'play' : 'stop');
    b.dataset.action = action;
    b.dataset.pid = String(p.pid);
    b.dataset.name = p.name || ('PID ' + p.pid);
    // Known state: no pause on an already suspended process, no resume otherwise.
    if (p.status === 'stopped') { if (action === 'pause') b.disabled = true; }
    else if (action === 'resume') b.disabled = true;
    return b;
  }

  function renderProcTable() {
    var tbody = document.getElementById('proc-tbody');
    var countEl = document.getElementById('proc-count');
    if (!tbody) return;
    var q = pm.q.trim().toLowerCase();
    var list = pm.procs.filter(function (p) {
      if (!q) return true;
      return String(p.pid).indexOf(q) !== -1 ||
             String(p.name || '').toLowerCase().indexOf(q) !== -1 ||
             String(p.user || '').toLowerCase().indexOf(q) !== -1;
    });
    list.sort(procCompare);
    if (countEl) {
      countEl.textContent = q
        ? list.length + ' of ' + pm.procs.length + ' shown'
        : (pm.total > pm.procs.length
            ? pm.procs.length + ' processes (of ' + pm.total + ')'
            : pm.procs.length + ' processes');
    }
    tbody.innerHTML = '';
    list.forEach(function (p) {
      var tr = document.createElement('tr');
      var tdPid = document.createElement('td');
      tdPid.className = 'num';
      tdPid.textContent = p.pid;
      var tdName = document.createElement('td');
      tdName.className = 'p-name strong';
      tdName.textContent = p.name || '?';
      tdName.title = p.name || '';
      var tdUser = document.createElement('td');
      tdUser.className = 'muted';
      tdUser.textContent = p.user || '—';
      tdUser.title = p.user || '';
      var tdCpu = document.createElement('td');
      tdCpu.className = 'tnum';
      tdCpu.textContent = fmtPct(p.cpu);
      var tdMem = document.createElement('td');
      tdMem.className = 'tnum';
      tdMem.textContent = fmtMem(p.mem_mb);
      var tdSt = document.createElement('td');
      var stTxt = STATUS_EN[p.status] || p.status;
      if (stTxt) {
        var badge = document.createElement('span');
        badge.className = 'badge-status' + (p.status === 'stopped' ? ' st-stopped' : '');
        badge.textContent = stTxt;
        tdSt.appendChild(badge);
      } else {
        tdSt.className = 'muted';
        tdSt.textContent = '—';
      }
      tr.appendChild(tdPid);
      tr.appendChild(tdName);
      tr.appendChild(tdUser);
      tr.appendChild(tdCpu);
      tr.appendChild(tdMem);
      tr.appendChild(tdSt);
      if (can('proc_action')) {
        var tdAct = document.createElement('td');
        tdAct.className = 'td-actions';
        tdAct.appendChild(actionBtn('pause', p, 'Suspend', 'act-pause'));
        tdAct.appendChild(actionBtn('resume', p, 'Resume', 'act-resume'));
        tdAct.appendChild(actionBtn('stop', p, 'Kill', 'act-stop'));
        tr.appendChild(tdAct);
      }
      tbody.appendChild(tr);
    });
    if (!list.length) {
      var trEmpty = document.createElement('tr');
      var tdEmpty = document.createElement('td');
      tdEmpty.colSpan = can('proc_action') ? 7 : 6;
      tdEmpty.className = 'muted';
      tdEmpty.style.textAlign = 'center';
      tdEmpty.style.padding = '18px';
      tdEmpty.textContent = pm.procs.length ? 'No process matches the filter.' : 'No process returned by this PC.';
      trEmpty.appendChild(tdEmpty);
      tbody.appendChild(trEmpty);
    }
  }

  function setProcNotice(state, msg) {
    var box = document.getElementById('proc-notice');
    if (!box) return;
    box.innerHTML = '';
    if (!msg) return;
    var n = document.createElement('div');
    n.className = 'notice ' + (state === true ? 'notice-ok' : state === false ? 'notice-bad' : 'notice-warn');
    if (state === true) n.innerHTML = iconHtml('check');
    if (state === false) n.innerHTML = iconHtml('alert');
    var s = document.createElement('span');
    s.textContent = msg;
    n.appendChild(s);
    box.appendChild(n);
  }

  async function processAction(pid, name, action, tr) {
    if (!pm.machineId) return;
    if (action === 'stop') {
      var okgo = await window.uiConfirm({
        title: 'Kill process',
        message: 'Kill "' + name + '" (PID ' + pid + ')? The process will be terminated.',
        ok: 'Kill',
        icon: 'trash'
      });
      if (!okgo) return;
    }
    var btns = tr ? tr.querySelectorAll('.act-btn') : [];
    btns.forEach(function (b) { b.disabled = true; });
    setProcNotice(null, 'Action "' + action + '" sent to "' + name + '" (PID ' + pid + ')…');
    try {
      var r = await fetch('/api/machines/' + encodeURIComponent(pm.machineId) + '/command', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': CSRF, 'Accept': 'application/json' },
        body: JSON.stringify({ command: 'proc_action', params: { pid: pid, name: name, action: action } })
      });
      if (r.status === 401) { window.location.href = '/login'; return; }
      var data = await r.json().catch(function () { return {}; });
      if (!r.ok || !data.ok) throw new Error(data.error || ('HTTP ' + r.status));
      followAction(data.command_id, pid, name, action, tr, 0);
    } catch (e) {
      btns.forEach(function (b) { b.disabled = false; });
      setProcNotice(false, 'Action failed: ' + e.message);
    }
  }

  function followAction(cid, pid, name, action, tr, tries) {
    setTimeout(async function () {
      if (!pm.machineId || (tr && !tr.isConnected)) return;   // view left meanwhile
      try {
        var r = await fetch('/api/machines/' + encodeURIComponent(pm.machineId) + '/commands/' + cid,
          { cache: 'no-store', headers: { 'Accept': 'application/json' } });
        if (r.status === 401) { window.location.href = '/login'; return; }
        if (!r.ok) throw new Error('HTTP ' + r.status);
        var data = await r.json();
        var c = data && data.command;
        if (!data || !data.ok || !c) throw new Error('command not found');
        if (c.status === 'pending') {
          if (tries > 90) throw new Error('no answer from the PC (timed out)');
          followAction(cid, pid, name, action, tr, tries + 1);
          return;
        }
        if (tr) tr.querySelectorAll('.act-btn').forEach(function (b) { b.disabled = false; });
        if (c.status === 'done') {
          var res = c.result || {};
          var nm = res.name || name;
          var pd = res.pid || pid;
          setProcNotice(true, '"' + nm + '" (' + pd + ') ' + (ACTION_DONE[action] || 'handled') + '. Re-collect to refresh the list.');
        } else {
          setProcNotice(false, c.error || 'The action failed on this PC.');
        }
      } catch (e) {
        if (tr) tr.querySelectorAll('.act-btn').forEach(function (b) { b.disabled = false; });
        setProcNotice(false, 'Cannot follow the action: ' + e.message);
      }
    }, 2000);
  }

  /* ---------- copy ---------- */
  function plainAll(cat, result) {
    result = result || {};
    if (cat === 'sysinfo') {
      return SYS_FIELDS.map(function (f) {
        var raw = String(result[f[0]] == null ? '' : result[f[0]]).trim();
        return f[1] + ': ' + (isUnknown(raw) ? 'Not available' : raw);
      }).join('\n');
    }
    if (cat === 'reseau') {
      var adapters = Array.isArray(result.adapters) ? result.adapters : [];
      if (!adapters.length) return 'Network: ' + (String(result.raw || '') || 'Not available');
      return adapters.map(function (a) {
        var lines = [a.name + (a.desc ? ' — ' + a.desc : '') + (a.status ? ' [' + adapterStatusText(a.status) + ']' : '')];
        (a.ips || []).forEach(function (e) {
          lines.push('   ' + ipLabel(e) + ' . . . : ' + e.address + (e.prefix ? ' / ' + e.prefix : ''));
          if (e.family === 'IPv4') {
            var mask = ipv4Mask(e.prefix);
            if (mask) lines.push('   Subnet Mask . . . . : ' + mask);
          }
        });
        if (Array.isArray(a.gateway) && a.gateway.length) lines.push('   Default Gateway . . : ' + a.gateway.join(', '));
        if (Array.isArray(a.dns) && a.dns.length) lines.push('   DNS Servers . . . . : ' + a.dns.join(', '));
        return lines.join('\n');
      }).join('\n\n');
    }
    var lines = pm.procs.map(function (p) {
      return String(p.pid) + '\t' + (p.name || '?') + '\t' + fmtMem(p.mem_mb) +
             '\t' + fmtPct(p.cpu) + '\t' + (STATUS_EN[p.status] || p.status || '') +
             (p.user ? '\t' + p.user : '');
    });
    return 'PID\tName\tMemory\tCPU\tState\tUser\n' + lines.join('\n');
  }

  fetchMachines();
  setInterval(fetchMachines, REFRESH_MS);
  setInterval(tick, 1000);
})();
