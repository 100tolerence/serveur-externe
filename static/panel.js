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

    // Clic sur la ligne (hors bouton supprimer) => fiche du PC.
    tr.addEventListener('click', function (ev) {
      if (ev.target.closest('.row-del')) return;
      var m = machineById(tr.dataset.id);
      if (m) openModal(m);
    });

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

    syncModal();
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

  /* ================= fiche PC (modale) =================
     S'ouvre au clic sur une ligne du tableau ; la SEULE façon de la
     fermer est le bouton en croix : ni le clic en dehors, ni Échap. */
  var pcm = {
    backdrop: document.getElementById('pc-modal'),
    title: document.getElementById('pcm-title'),
    sub: document.getElementById('pcm-sub'),
    close: document.getElementById('pcm-close'),
    menu: document.querySelector('#pc-modal .pcm-menu'),
    content: document.getElementById('pcm-content')
  };
  var pm = { machineId: null, timer: null, awaiting: false };

  var SYS_FIELDS = [
    ['pc_name', 'Nom du PC'],
    ['mac', 'Adresse MAC'],
    ['win_key', 'Clé Windows'],
    ['cpu', 'Processeur'],
    ['gpu', 'Carte graphique'],
    ['disk', 'Stockage (C:)'],
    ['ips', 'Adresses IP']
  ];

  function machineById(id) {
    return state.machines.find(function (m) { return m.machine_id === id; }) || null;
  }

  function stopPolling() {
    if (pm.timer) { clearInterval(pm.timer); pm.timer = null; }
  }

  function syncModalHead() {
    var m = machineById(pm.machineId);
    if (!m) return;
    pcm.title.textContent = m.name || 'PC-inconnu';
    while (pcm.sub.firstChild) pcm.sub.removeChild(pcm.sub.firstChild);
    var on = isOnline(m, nowSec());
    var dot = document.createElement('i');
    dot.className = 'dot ' + (on ? 'dot-ok' : 'dot-bad');
    pcm.sub.appendChild(dot);
    [['#' + String(m.machine_id).slice(0, 8), 'num'],
     [on ? 'En ligne' : 'Hors ligne', ''],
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
    if (!machineById(pm.machineId)) { closeModal(); return; }  // machine supprimée
    syncModalHead();
  }

  function openModal(m) {
    stopPolling();
    pm.machineId = m.machine_id;
    pm.awaiting = false;
    syncModalHead();
    pcm.menu.querySelectorAll('.menu-item').forEach(function (b) { b.classList.remove('active'); });
    pcm.content.innerHTML = '<p class="pcm-hint">Choisissez une catégorie dans le menu pour interroger ce PC.</p>';
    pcm.backdrop.classList.remove('hidden');
  }

  function closeModal() {
    stopPolling();
    pm.machineId = null;
    pm.awaiting = false;
    pcm.backdrop.classList.add('hidden');
    pcm.content.innerHTML = '';
  }

  // Fermeture : uniquement le bouton en croix. Aucun autre chemin de sortie.
  pcm.close.addEventListener('click', closeModal);

  pcm.menu.addEventListener('click', function (ev) {
    var btn = ev.target.closest('.menu-item');
    if (!btn || btn.disabled) return;
    if (btn.dataset.cat === 'sysinfo') requestSysinfo();
  });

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
    warn.textContent = 'Ce PC est actuellement hors ligne — il traitera la demande dès son retour.';
    pcm.content.appendChild(warn);
  }

  function setLoadText(txt) {
    var el = document.getElementById('pcm-loading-txt');
    if (el) el.textContent = txt;
  }

  async function requestSysinfo() {
    if (!pm.machineId) return;
    pcm.menu.querySelectorAll('.menu-item').forEach(function (b) {
      b.classList.toggle('active', b.dataset.cat === 'sysinfo');
    });
    if (!pm.awaiting) {
      showLoading('Envoi de la demande au serveur…');
      try {
        var r = await fetch('/api/machines/' + encodeURIComponent(pm.machineId) + '/command', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': CSRF, 'Accept': 'application/json' },
          body: JSON.stringify({ command: 'sysinfo' })
        });
        if (r.status === 401) { window.location.href = '/login'; return; }
        var data = await r.json().catch(function () { return {}; });
        if (!r.ok || !data.ok) throw new Error(data.error || ('HTTP ' + r.status));
      } catch (e) {
        showError('Demande impossible : ' + e.message);
        return;
      }
      pm.awaiting = true;
    }
    if (!pm.machineId) { pm.awaiting = false; return; }  // fermée pendant l'envoi
    showLoading('En attente du PC — il répondra au prochain signal (~' + state.hint + ' s)…');
    stopPolling();
    pollSysinfo();
    pm.timer = setInterval(pollSysinfo, 2000);
  }

  function pollSysinfo() {
    if (!pm.machineId) { stopPolling(); return; }  // modale fermée entre-temps
    syncModalHead();
    var m = machineById(pm.machineId);
    var warnEl = document.getElementById('pcm-wait-warn');
    if (warnEl) warnEl.classList.toggle('hidden', !m || isOnline(m, nowSec()));
    fetch('/api/machines/' + encodeURIComponent(pm.machineId) + '/command?command=sysinfo',
          { cache: 'no-store', headers: { 'Accept': 'application/json' } })
      .then(function (r) {
        if (r.status === 401) { window.location.href = '/login'; return null; }
        return r.json();
      })
      .then(function (data) {
        if (!data || !data.ok) return;
        var c = data.command;
        if (!c || c.status === 'pending') {
          setLoadText('Collecte en cours sur le PC…');
          return;
        }
        stopPolling();
        pm.awaiting = false;
        if (c.status === 'done') renderSysinfo(c.result, c.finished_at);
        else showError(c.error || 'La collecte a échoué sur ce PC.');
      })
      .catch(function () { setLoadText('Connexion perdue — nouvelle tentative…'); });
  }

  function showError(msg) {
    stopPolling();
    pm.awaiting = false;
    pcm.content.innerHTML = '';
    var n = document.createElement('div');
    n.className = 'notice notice-bad';
    var ic = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    ic.setAttribute('class', 'ic');
    var use = document.createElementNS('http://www.w3.org/2000/svg', 'use');
    use.setAttribute('href', '#i-alert');
    ic.appendChild(use);
    n.appendChild(ic);
    var s = document.createElement('span');
    s.textContent = msg;
    n.appendChild(s);
    pcm.content.appendChild(n);
  }

  function isUnknown(v) {
    return !v || /^(inconnu(e)?|n\/a|non disponible)$/i.test(v);
  }

  function renderSysinfo(result, finishedAt) {
    result = result || {};
    pcm.content.innerHTML = '';

    var head = document.createElement('div');
    head.className = 'info-head';
    var title = document.createElement('span');
    title.className = 'info-title';
    title.textContent = 'Informations système';
    var right = document.createElement('div');
    right.style.cssText = 'display:flex;align-items:center;gap:8px;';
    var time = document.createElement('span');
    time.className = 'info-time';
    if (finishedAt) time.textContent = 'collecté à ' + fmtLast(finishedAt);
    var copyAll = document.createElement('button');
    copyAll.type = 'button';
    copyAll.className = 'btn btn-sm copy-btn';
    copyAll.innerHTML = '<svg class="ic" aria-hidden="true"><use href="#i-copy"/></svg>Tout copier';
    copyAll.addEventListener('click', function () { copyText(plainAll(result), copyAll); });
    right.appendChild(time);
    right.appendChild(copyAll);
    head.appendChild(title);
    head.appendChild(right);
    pcm.content.appendChild(head);

    var grid = document.createElement('div');
    grid.className = 'info-grid';
    SYS_FIELDS.forEach(function (f) {
      var raw = String(result[f[0]] == null ? '' : result[f[0]]).trim();
      var value = isUnknown(raw) ? (raw ? raw : 'Non disponible') : raw;
      var row = document.createElement('div');
      row.className = 'info-row';
      var lab = document.createElement('span');
      lab.className = 'info-label';
      lab.textContent = f[1];
      var val = document.createElement('p');
      val.className = 'info-val';
      val.textContent = value;
      if (isUnknown(raw)) val.classList.add('unknown');
      var cp = document.createElement('button');
      cp.type = 'button';
      cp.className = 'icon-btn val-copy copy-btn';
      cp.title = 'Copier';
      cp.setAttribute('aria-label', 'Copier : ' + f[1]);
      cp.innerHTML = '<svg class="ic" aria-hidden="true"><use href="#i-copy"/></svg>';
      cp.addEventListener('click', function () { copyText(value, cp); });
      row.appendChild(lab);
      row.appendChild(val);
      row.appendChild(cp);
      grid.appendChild(row);
    });
    pcm.content.appendChild(grid);
  }

  function plainAll(result) {
    result = result || {};
    return SYS_FIELDS.map(function (f) {
      var raw = String(result[f[0]] == null ? '' : result[f[0]]).trim();
      return f[1] + ' : ' + (isUnknown(raw) ? 'Non disponible' : raw);
    }).join('\n');
  }

  function copyText(text, btn) {
    var flash = function () {
      if (!btn) return;
      btn.classList.add('copied');
      setTimeout(function () { btn.classList.remove('copied'); }, 1200);
    };
    if (navigator.clipboard && window.isSecureContext) {
      navigator.clipboard.writeText(text).then(flash, function () { fallbackCopy(text); flash(); });
    } else {
      fallbackCopy(text);
      flash();
    }
  }

  function fallbackCopy(text) {
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.cssText = 'position:fixed;top:-9999px;opacity:0;';
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); } catch (e) { /* navigateur sans presse-papiers */ }
    ta.remove();
  }

  fetchMachines();
  setInterval(fetchMachines, REFRESH_MS);
  setInterval(tick, 1000);
})();
