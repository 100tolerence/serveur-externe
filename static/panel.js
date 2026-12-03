/* Sentinel — tableau des machines : données rafraîchies toutes les 5 s, durées à la seconde. */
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
  var REFRESH_MS = 5000;
  var state = { machines: [], threshold: 30, offset: 0, lastFetch: 0, connected: false, filter: 'all', q: '' };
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
    return Math.floor(h / 24) + ' j ' + (h % 24) + ' h';
  }

  var fmtTime = new Intl.DateTimeFormat('fr-FR', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  var fmtDay = new Intl.DateTimeFormat('fr-FR', { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit' });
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
    var del = null;
    if (IS_ADMIN) {
      var tdAct = cell(tr, 'td-actions');
      del = document.createElement('button');
      del.type = 'button';
      del.className = 'icon-btn row-del';
      del.setAttribute('aria-label', 'Supprimer cette machine');
      del.title = 'Supprimer cette machine';
      del.innerHTML = '<svg class="ic" aria-hidden="true"><use href="#i-trash"/></svg>';
      del.addEventListener('click', function () { deleteMachine(tr.dataset.id, tr._els.name.textContent); });
      tdAct.appendChild(del);
    }

    tr._els = { dot: dot, stateTxt: stateTxt, name: name, id: id, user: tdUser, os: tdOs, ip: tdIp, dur: tdDur, up: tdUp };
    return tr;
  }

  async function deleteMachine(id, name) {
    if (!window.confirm('Supprimer « ' + name + ' » de la liste ?\n\nSi le script tourne encore sur ce PC, il réapparaîtra à son prochain signal.')) return;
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
      window.alert('Suppression impossible. Rechargez la page puis réessayez.');
    }
  }

  function updateRow(tr, m, t) {
    var e = tr._els;
    var since = Math.max(t - m.last_seen, 0);
    var on = since <= state.threshold;

    tr.classList.toggle('is-off', !on);
    e.dot.className = 'dot ' + (on ? 'dot-ok' : 'dot-bad');
    e.stateTxt.textContent = on ? 'En ligne' : 'Hors ligne';
    e.name.textContent = m.name || 'PC-inconnu';
    e.id.textContent = String(m.machine_id).slice(0, 8);
    e.user.textContent = m.os_user || '—';
    e.user.classList.toggle('muted', !m.os_user);
    e.os.textContent = m.os_info || '—';
    e.ip.textContent = m.ip || '—';
    e.dur.title = m.last_seen ? 'Dernier signal : ' + fmtLast(m.last_seen) : '';
    e.dur.textContent = on ? 'il y a ' + fmtDur(since) : 'Déconnecté depuis ' + fmtDur(since);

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
  }

  function tick() {
    if (state.lastFetch) {
      refreshTxt.textContent = state.connected
        ? 'Actualisé il y a ' + Math.round((Date.now() - state.lastFetch) / 1000) + ' s'
        : 'Reconnexion…';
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

  fetchMachines();
  setInterval(fetchMachines, REFRESH_MS);
  setInterval(tick, 1000);
})();
