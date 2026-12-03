/* Sentinel — tableau des machines + fiche PC par catégories (Système, Réseau, Processus). */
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
     fermer est le bouton en croix : ni le clic en dehors, ni Échap.
     Chaque catégorie n'affiche d'abord qu'un bouton « Collecter » :
     rien n'est collecté automatiquement. Les dernières informations
     de chaque catégorie restent affichées tant qu'on n'appuie pas sur
     « Oublier », et « Re-collecter » les rafraîchit à la demande. */

  var pcm = {
    backdrop: document.getElementById('pc-modal'),
    title: document.getElementById('pcm-title'),
    sub: document.getElementById('pcm-sub'),
    close: document.getElementById('pcm-close'),
    menu: document.querySelector('#pc-modal .pcm-menu'),
    content: document.getElementById('pcm-content')
  };
  var pm = { machineId: null, timer: null, cat: null, awaiting: false, procs: [], total: 0, mode: '', q: '' };

  var CATS = {
    sysinfo: {
      label: 'Système', icon: 'chip',
      desc: 'Nom du PC, adresse MAC, clé Windows, processeur, carte graphique et stockage (C:).'
    },
    reseau: {
      label: 'Réseau', icon: 'globe',
      desc: 'Adresses IP locales du PC, interface par interface (IPv4).'
    },
    processus: {
      label: 'Processus', icon: 'monitor',
      desc: 'Processus en cours d\'exécution : filtrable, avec pause, reprise et arrêt pour chacun.'
    }
  };
  var CAT_LABEL = { sysinfo: 'Système', reseau: 'Réseau', processus: 'Processus' };

  var SYS_FIELDS = [
    ['pc_name', 'Nom du PC'],
    ['mac', 'Adresse MAC'],
    ['win_key', 'Clé Windows'],
    ['cpu', 'Processeur'],
    ['gpu', 'Carte graphique'],
    ['disk', 'Stockage (C:)']
  ];

  var STATUS_FR = {
    running: 'En cours', stopped: 'Suspendu', zombie: 'Zombie', sleeping: 'En veille',
    idle: 'Inactif', dead: 'Terminé', waiting: 'En attente', locked: 'Verrouillé',
    'disk-sleep': 'Disque en veille', 'tracing-stop': 'Arrêté (débogage)'
  };
  var ACTION_DONE = { pause: 'suspendu', resume: 'repris', stop: 'arrêté' };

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
    pm.cat = null;
    pm.procs = [];
    pm.total = 0;
    pm.q = '';
    syncModalHead();
    pcm.menu.querySelectorAll('.menu-item').forEach(function (b) { b.classList.remove('active'); });
    pcm.content.innerHTML = '<p class="pcm-hint">Choisissez une catégorie dans le menu, puis lancez la collecte depuis cette catégorie.</p>';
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

  // Fermeture : uniquement le bouton en croix. Aucun autre chemin de sortie.
  pcm.close.addEventListener('click', closeModal);

  pcm.menu.addEventListener('click', function (ev) {
    var btn = ev.target.closest('.menu-item');
    if (!btn || btn.disabled || !btn.dataset.cat) return;
    selectCategory(btn.dataset.cat);
  });

  function iconHtml(name) {
    return '<svg class="ic" aria-hidden="true"><use href="#i-' + name + '"/></svg>';
  }

  function setMenuActive(cat) {
    pcm.menu.querySelectorAll('.menu-item').forEach(function (b) {
      b.classList.toggle('active', b.dataset.cat === cat);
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
    warn.textContent = 'Ce PC est actuellement hors ligne — il traitera la demande dès son retour.';
    pcm.content.appendChild(warn);
  }

  function setLoadText(txt) {
    var el = document.getElementById('pcm-loading-txt');
    if (el) el.textContent = txt;
  }

  /* Sélection d'une catégorie : on montre les dernières informations
     connues (cache serveur) sans rien collecter. */
  async function selectCategory(cat) {
    if (!pm.machineId || !CATS[cat]) return;
    pm.cat = cat;
    pm.awaiting = false;
    pm.procs = [];
    pm.q = '';
    stopPolling();
    setMenuActive(cat);
    showLoading('Chargement de la catégorie…');
    try {
      var r = await fetch('/api/machines/' + encodeURIComponent(pm.machineId) + '/command?command=' + cat,
        { cache: 'no-store', headers: { 'Accept': 'application/json' } });
      if (r.status === 401) { window.location.href = '/login'; return; }
      if (!r.ok) throw new Error('HTTP ' + r.status);
      var data = await r.json();
      if (!data || !data.ok) throw new Error(data.error || 'réponse invalide');
      if (pm.cat !== cat) return;   // l'utilisateur a changé de catégorie entre-temps
      var c = data.command;
      if (!c) { renderPrompt(cat); return; }
      if (c.status === 'pending') { awaitPollView(cat); return; }   // collecte déjà lancée : on reprend le suivi
      if (c.status === 'done') { renderData(cat, c.result || {}, c.finished_at); return; }
      renderError(cat, c.error || 'La collecte a échoué sur ce PC.');
    } catch (e) {
      if (pm.cat === cat) renderError(cat, 'Lecture impossible : ' + e.message);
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
    var note = document.createElement('p');
    note.className = 'cat-note';
    note.textContent = 'Rien n\'est collecté automatiquement : appuyez sur le bouton pour interroger ce PC.';
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'btn btn-primary btn-collect';
    btn.innerHTML = iconHtml('refresh') + '<span>Collecter</span>';
    btn.addEventListener('click', function () { startCollect(cat); });
    box.appendChild(ico);
    box.appendChild(title);
    box.appendChild(desc);
    box.appendChild(note);
    box.appendChild(btn);
    pcm.content.appendChild(box);
  }

  async function startCollect(cat) {
    if (!pm.machineId || pm.awaiting) return;
    showLoading('Envoi de la demande au serveur…');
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
      renderError(cat, 'Demande impossible : ' + e.message);
      return;
    }
    pm.awaiting = true;
    if (!pm.machineId || pm.cat !== cat) { pm.awaiting = false; return; }  // fermée / changée pendant l'envoi
    awaitPollView(cat);
  }

  function awaitPollView(cat) {
    showLoading('En attente du PC — il répondra au prochain signal (~' + state.hint + ' s)…');
    stopPolling();
    pollCategory(cat);
    pm.timer = setInterval(function () { pollCategory(cat); }, 2000);
  }

  function pollCategory(cat) {
    if (!pm.machineId || pm.cat !== cat) { stopPolling(); return; }  // modale fermée / catégorie changée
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
          setLoadText('Collecte en cours sur le PC…');
          return;
        }
        stopPolling();
        pm.awaiting = false;
        if (c.status === 'done') renderData(cat, c.result || {}, c.finished_at);
        else renderError(cat, c.error || 'La collecte a échoué sur ce PC.');
      })
      .catch(function () { setLoadText('Connexion perdue — nouvelle tentative…'); });
  }

  async function forgetCategory(cat) {
    if (!pm.machineId || !IS_ADMIN) return;
    if (!window.confirm('Oublier les dernières informations « ' + CAT_LABEL[cat] + ' » de ce PC ?')) return;
    try {
      var r = await fetch('/api/machines/' + encodeURIComponent(pm.machineId) + '/command?command=' + cat, {
        method: 'DELETE',
        headers: { 'X-CSRF-Token': CSRF, 'Accept': 'application/json' }
      });
      if (r.status === 401) { window.location.href = '/login'; return; }
      if (!r.ok) throw new Error('HTTP ' + r.status);
      if (pm.cat === cat) renderPrompt(cat);
    } catch (e) {
      window.alert('Oubli impossible. Rechargez la page puis réessayez.');
    }
  }

  /* En-tête commun des vues avec données : Re-collecter / Oublier / Tout copier. */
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
    time.textContent = 'dernières informations' + (finishedAt ? ' · collecté à ' + fmtLast(finishedAt) : '');
    right.appendChild(time);

    var again = document.createElement('button');
    again.type = 'button';
    again.className = 'btn btn-sm';
    again.title = 'Relancer une collecte';
    again.innerHTML = iconHtml('refresh') + '<span>Re-collecter</span>';
    again.addEventListener('click', function () { startCollect(cat); });
    right.appendChild(again);

    if (IS_ADMIN) {
      var forget = document.createElement('button');
      forget.type = 'button';
      forget.className = 'btn btn-sm btn-danger';
      forget.title = 'Effacer les informations enregistrées';
      forget.innerHTML = iconHtml('trash') + '<span>Oublier</span>';
      forget.addEventListener('click', function () { forgetCategory(cat); });
      right.appendChild(forget);
    }

    var copyAll = document.createElement('button');
    copyAll.type = 'button';
    copyAll.className = 'btn btn-sm copy-btn';
    copyAll.title = 'Tout copier';
    copyAll.innerHTML = iconHtml('copy') + '<span>Tout copier</span>';
    copyAll.addEventListener('click', function () { copyText(plainAll(cat, result), copyAll); });
    right.appendChild(copyAll);

    head.appendChild(title);
    head.appendChild(right);
    return head;
  }

  function renderData(cat, result, finishedAt) {
    pcm.content.innerHTML = '';
    pcm.content.appendChild(buildDataHead(cat, result, finishedAt));
    if (cat === 'sysinfo') renderSystemeGrid(result);
    else if (cat === 'reseau') renderReseauGrid(result);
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
    retry.innerHTML = iconHtml('refresh') + '<span>Réessayer</span>';
    retry.addEventListener('click', function () { startCollect(cat); });
    row.appendChild(retry);
    if (IS_ADMIN) {
      var forget = document.createElement('button');
      forget.type = 'button';
      forget.className = 'btn btn-danger';
      forget.innerHTML = iconHtml('trash') + '<span>Oublier</span>';
      forget.addEventListener('click', function () { forgetCategory(cat); });
      row.appendChild(forget);
    }
    box.appendChild(row);
    pcm.content.appendChild(box);
  }

  function isUnknown(v) {
    return !v || /^(inconnu(e)?|n\/a|non disponible)$/i.test(v);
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
    cp.title = 'Copier';
    cp.setAttribute('aria-label', 'Copier : ' + label);
    cp.innerHTML = iconHtml('copy');
    cp.addEventListener('click', function () { copyText(value, cp); });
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
      var value = isUnknown(raw) ? (raw ? raw : 'Non disponible') : raw;
      appendInfoRow(grid, f[1], value, isUnknown(raw));
    });
    pcm.content.appendChild(grid);
  }

  function renderReseauGrid(result) {
    result = result || {};
    var raw = String(result.ips == null ? '' : result.ips).trim();
    var grid = document.createElement('div');
    grid.className = 'info-grid';
    if (isUnknown(raw)) {
      appendInfoRow(grid, 'Adresses IP', raw || 'Non disponible', true);
    } else {
      var added = 0;
      raw.split('\n').forEach(function (line) {
        line = line.trim();
        if (!line) return;
        var idx = line.indexOf(': ');
        var label = idx > 0 ? line.slice(0, idx) : 'Adresse IP';
        var value = idx > 0 ? line.slice(idx + 2).trim() : line;
        if (!value) return;
        appendInfoRow(grid, label, value, false);
        added++;
      });
      if (!added) appendInfoRow(grid, 'Adresses IP', raw, false);
    }
    pcm.content.appendChild(grid);
  }

  /* ---------- catégorie Processus ---------- */
  function frNum(x, digits) { return Number(x || 0).toFixed(digits).replace('.', ','); }
  function fmtPct(v) { return frNum(v, 1) + ' %'; }
  function fmtMem(mb) { return frNum(mb, 1) + ' Mo'; }

  function renderProcessus(result) {
    pm.procs = Array.isArray(result.processes) ? result.processes : [];
    pm.total = result.count != null ? result.count : pm.procs.length;
    pm.mode = result.mode === 'tasklist' ? 'tasklist' : 'psutil';
    pm.q = '';

    var noticeBox = document.createElement('div');
    noticeBox.id = 'proc-notice';
    pcm.content.appendChild(noticeBox);

    var bar = document.createElement('div');
    bar.className = 'proc-bar';
    var search = document.createElement('input');
    search.type = 'search';
    search.className = 'proc-search';
    search.placeholder = 'Filtrer par nom, PID ou utilisateur';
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
    ['PID', 'Nom', 'Utilisateur', 'CPU', 'Mémoire', 'État'].forEach(function (h) {
      var th = document.createElement('th');
      th.textContent = h;
      hr.appendChild(th);
    });
    if (IS_ADMIN) {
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
      var btn = ev.target.closest('.act-btn');
      if (!btn || btn.disabled) return;
      var tr = btn.closest('tr');
      if (!tr) return;
      processAction(parseInt(btn.dataset.pid, 10), btn.dataset.name, btn.dataset.action, tr);
    });

    renderProcTable();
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
    // État connu : pas de pause sur un processus déjà suspendu, pas de reprise sinon.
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
    if (countEl) {
      countEl.textContent = q
        ? list.length + ' / ' + pm.procs.length + ' affichés'
        : pm.procs.length + ' affichés · ' + pm.total + ' au total · via ' + pm.mode;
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
      tdCpu.textContent = p.cpu == null ? '—' : fmtPct(p.cpu);
      var tdMem = document.createElement('td');
      tdMem.className = 'tnum';
      tdMem.textContent = fmtMem(p.mem_mb);
      var tdSt = document.createElement('td');
      var stTxt = STATUS_FR[p.status] || p.status;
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
      if (IS_ADMIN) {
        var tdAct = document.createElement('td');
        tdAct.className = 'td-actions';
        tdAct.appendChild(actionBtn('pause', p, 'Mettre en pause', 'act-pause'));
        tdAct.appendChild(actionBtn('resume', p, 'Reprendre', 'act-resume'));
        tdAct.appendChild(actionBtn('stop', p, 'Arrêter', 'act-stop'));
        tr.appendChild(tdAct);
      }
      tbody.appendChild(tr);
    });
    if (!list.length) {
      var trEmpty = document.createElement('tr');
      var tdEmpty = document.createElement('td');
      tdEmpty.colSpan = IS_ADMIN ? 7 : 6;
      tdEmpty.className = 'muted';
      tdEmpty.style.textAlign = 'center';
      tdEmpty.style.padding = '18px';
      tdEmpty.textContent = pm.procs.length ? 'Aucun processus ne correspond au filtre.' : 'Aucun processus renvoyé par ce PC.';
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
    var btns = tr ? tr.querySelectorAll('.act-btn') : [];
    btns.forEach(function (b) { b.disabled = true; });
    setProcNotice(null, 'Action « ' + action + ' » envoyée à « ' + name + ' » (PID ' + pid + ')…');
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
      setProcNotice(false, 'Action impossible : ' + e.message);
    }
  }

  function followAction(cid, pid, name, action, tr, tries) {
    setTimeout(async function () {
      if (!pm.machineId || (tr && !tr.isConnected)) return;   // vue quittée entre-temps
      try {
        var r = await fetch('/api/machines/' + encodeURIComponent(pm.machineId) + '/commands/' + cid,
          { cache: 'no-store', headers: { 'Accept': 'application/json' } });
        if (r.status === 401) { window.location.href = '/login'; return; }
        if (!r.ok) throw new Error('HTTP ' + r.status);
        var data = await r.json();
        var c = data && data.command;
        if (!data || !data.ok || !c) throw new Error('commande introuvable');
        if (c.status === 'pending') {
          if (tries > 90) throw new Error('aucune réponse du PC (délai dépassé)');
          followAction(cid, pid, name, action, tr, tries + 1);
          return;
        }
        if (tr) tr.querySelectorAll('.act-btn').forEach(function (b) { b.disabled = false; });
        if (c.status === 'done') {
          var res = c.result || {};
          var nm = res.name || name;
          var pd = res.pid || pid;
          setProcNotice(true, '« ' + nm + ' » (' + pd + ') ' + (ACTION_DONE[action] || 'traité') + '. Re-collectez pour actualiser la liste.');
        } else {
          setProcNotice(false, c.error || 'L\'action a échoué sur ce PC.');
        }
      } catch (e) {
        if (tr) tr.querySelectorAll('.act-btn').forEach(function (b) { b.disabled = false; });
        setProcNotice(false, 'Suivi de l\'action impossible : ' + e.message);
      }
    }, 2000);
  }

  /* ---------- copie ---------- */
  function plainAll(cat, result) {
    result = result || {};
    if (cat === 'sysinfo') {
      return SYS_FIELDS.map(function (f) {
        var raw = String(result[f[0]] == null ? '' : result[f[0]]).trim();
        return f[1] + ' : ' + (isUnknown(raw) ? 'Non disponible' : raw);
      }).join('\n');
    }
    if (cat === 'reseau') {
      var raw = String(result.ips == null ? '' : result.ips).trim();
      return 'Adresses IP :\n' + (raw || 'Non disponible');
    }
    var lines = pm.procs.map(function (p) {
      return String(p.pid) + '  ' + (p.name || '?') + '  ' + fmtMem(p.mem_mb) + (p.user ? '  ' + p.user : '');
    });
    return 'Processus (' + lines.length + ' affichés sur ' + pm.total + ') :\n' + lines.join('\n');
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
