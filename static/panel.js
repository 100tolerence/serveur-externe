/* Sentinel — panel machines : rafraîchi toutes les 5 s, compteurs à la seconde. */
(function () {
  var grid = document.getElementById('grid');
  var emptyBox = document.getElementById('empty');
  var banner = document.getElementById('conn-banner');
  var refreshTxt = document.getElementById('refresh-txt');
  var refreshBox = document.getElementById('refresh');
  var liveDot = document.getElementById('live-dot');
  var searchInput = document.getElementById('search');
  var chipsBox = document.getElementById('chips');
  var statTotal = document.getElementById('stat-total');
  var statOnline = document.getElementById('stat-online');
  var statOffline = document.getElementById('stat-offline');
  if (!grid) return;

  var REFRESH_MS = 5000;
  var state = {
    machines: [],
    threshold: 30,
    offset: 0,          // décalage horloge navigateur <-> serveur
    lastFetch: 0,
    connected: false,
    filter: 'all',
    q: ''
  };
  var cards = new Map();   // machine_id -> élément DOM

  var ICONS = {
    monitor: '<svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="14" rx="2"/><line x1="8" y1="21" x2="16" y2="21"/><line x1="12" y1="17" x2="12" y2="21"/></svg>',
    user: '<svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>',
    cpu: '<svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="4" width="16" height="16" rx="2"/><rect x="9" y="9" width="6" height="6"/><path d="M9 2v2"/><path d="M15 2v2"/><path d="M9 20v2"/><path d="M15 20v2"/><path d="M2 9h2"/><path d="M2 15h2"/><path d="M20 9h2"/><path d="M20 15h2"/></svg>',
    globe: '<svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><line x1="2" y1="12" x2="22" y2="12"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg>',
    clock: '<svg class="ic" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/></svg>'
  };

  function icon(name) {
    var span = document.createElement('span');
    span.innerHTML = ICONS[name] || '';
    return span.firstChild;
  }

  /* ---------- formatage ---------- */
  function nowSec() { return Date.now() / 1000 + state.offset; }

  function fmtDur(s) {
    if (s < 0 || !isFinite(s)) return '–';
    if (s < 60) return Math.round(s) + ' s';
    var m = Math.floor(s / 60);
    if (m < 60) return m + ' min ' + String(Math.floor(s % 60)).padStart(2, '0') + ' s';
    var h = Math.floor(m / 60);
    m = m % 60;
    var d = Math.floor(h / 24);
    if (d >= 1) return d + ' j ' + (h % 24) + ' h';
    return h + ' h ' + String(m).padStart(2, '0');
  }

  var fmtDate = new Intl.DateTimeFormat('fr-FR', {
    day: '2-digit', month: '2-digit', year: 'numeric',
    hour: '2-digit', minute: '2-digit', second: '2-digit'
  });

  /* ---------- données ---------- */
  function setConnected(ok) {
    state.connected = ok;
    refreshBox.classList.toggle('off', !ok);
    banner.classList.toggle('hidden', ok);
    if (liveDot) liveDot.style.animation = ok ? '' : 'none';
  }

  async function fetchMachines() {
    try {
      var r = await fetch('/api/machines', { headers: { 'Accept': 'application/json' }, cache: 'no-store' });
      if (r.status === 401) { window.location.href = '/login'; return; }
      if (!r.ok) throw new Error('HTTP ' + r.status);
      var data = await r.json();
      state.machines = data.machines || [];
      state.threshold = data.threshold || 30;
      state.offset = Date.now() / 1000 - (data.now || 0);
      state.lastFetch = Date.now();
      setConnected(true);
      render();
    } catch (e) {
      setConnected(false);
    }
  }

  /* ---------- rendu ---------- */
  function visibleMachines() {
    var q = state.q.trim().toLowerCase();
    var t = nowSec();
    var list = state.machines.map(function (m) {
      var copy = {};
      for (var k in m) copy[k] = m[k];
      copy._since = t - m.last_seen;
      copy._online = copy._since <= state.threshold;
      return copy;
    });

    if (state.filter === 'online') list = list.filter(function (m) { return m._online; });
    if (state.filter === 'offline') list = list.filter(function (m) { return !m._online; });
    if (q) {
      list = list.filter(function (m) {
        return (
          (m.name || '').toLowerCase().indexOf(q) !== -1 ||
          (m.os_user || '').toLowerCase().indexOf(q) !== -1 ||
          (m.ip || '').toLowerCase().indexOf(q) !== -1 ||
          (m.os_info || '').toLowerCase().indexOf(q) !== -1
        );
      });
    }

    list.sort(function (a, b) {
      if (a._online !== b._online) return a._online ? -1 : 1;
      return b.last_seen - a.last_seen;
    });
    return list;
  }

  function buildCard(m) {
    var card = document.createElement('article');
    card.className = 'card-machine';
    card.dataset.id = m.machine_id;

    /* entête */
    var head = document.createElement('div');
    head.className = 'm-head';
    var mic = document.createElement('div');
    mic.className = 'm-ic';
    mic.appendChild(icon('monitor'));
    var name = document.createElement('span');
    name.className = 'm-name';
    var status = document.createElement('span');
    status.className = 'm-status';
    status.appendChild(document.createElement('span')).className = 's-dot';
    var statusTxt = document.createElement('span');
    status.appendChild(statusTxt);
    head.appendChild(mic);
    head.appendChild(name);
    head.appendChild(status);

    var sub = document.createElement('p');
    sub.className = 'm-sub';

    /* infos */
    var rows = document.createElement('div');
    rows.className = 'm-rows';
    function row(iconName, key) {
      var r = document.createElement('div');
      r.className = 'm-row';
      r.appendChild(icon(iconName));
      var k = document.createElement('span');
      k.className = 'k';
      k.textContent = key;
      var v = document.createElement('span');
      v.className = 'v';
      r.appendChild(k);
      r.appendChild(v);
      rows.appendChild(r);
      return v;
    }
    var vUser = row('user', 'Utilisateur');
    var vOs = row('cpu', 'Système');
    var vIp = row('globe', 'IP publique');
    vIp.classList.add('mono');
    var vLast = row('clock', 'Dernier signal');
    vLast.classList.add('mono');

    /* pied */
    var foot = document.createElement('div');
    foot.className = 'm-foot';
    var timer = document.createElement('span');
    timer.className = 'm-timer';
    var uptime = document.createElement('span');
    uptime.className = 'm-uptime';
    foot.appendChild(timer);
    foot.appendChild(uptime);

    card.appendChild(head);
    card.appendChild(sub);
    card.appendChild(rows);
    card.appendChild(foot);

    card._els = {
      name: name, sub: sub, status: status, statusTxt: statusTxt,
      vUser: vUser, vOs: vOs, vIp: vIp, vLast: vLast,
      timer: timer, uptime: uptime
    };
    return card;
  }

  function updateCard(card, m) {
    var e = card._els;
    var t = nowSec();
    var since = t - m.last_seen;
    var online = since <= state.threshold;

    card.classList.toggle('offline', !online);
    if (card._wasOnline !== online) {
      card.classList.remove('card-machine');
      void card.offsetWidth;               /* relance l'animation CSS */
      card.classList.add('card-machine');
      card._wasOnline = online;
    }

    e.name.textContent = m.name || 'PC-inconnu';
    e.sub.textContent = 'id ' + String(m.machine_id).slice(0, 8) + '…';
    e.status.classList.toggle('online', online);
    e.status.classList.toggle('offline', !online);
    e.statusTxt.textContent = online ? 'En ligne' : 'Hors ligne';

    e.vUser.textContent = m.os_user || '—';
    if (!m.os_user) e.vUser.classList.add('dim'); else e.vUser.classList.remove('dim');
    e.vOs.textContent = m.os_info || '—';
    e.vIp.textContent = m.ip || '—';
    e.vLast.textContent = m.last_seen ? fmtDate.format(new Date(m.last_seen * 1000)) : '—';

    if (online) {
      e.timer.className = 'm-timer t-on';
      e.timer.textContent = 'Vu il y a ' + fmtDur(Math.max(since, 0));
    } else {
      e.timer.className = 'm-timer t-off';
      e.timer.textContent = 'Hors ligne depuis ' + fmtDur(Math.max(since, 0));
    }

    if (m.client_started_at > 0) {
      var up = online
        ? 'Script actif depuis ' + fmtDur(t - m.client_started_at)
        : 'Session script : ' + fmtDur(m.last_seen - m.client_started_at);
      e.uptime.textContent = up;
    } else {
      e.uptime.textContent = '';
    }
  }

  function render() {
    var list = visibleMachines();
    var total = state.machines.length;
    var online = state.machines.filter(function (m) {
      return nowSec() - m.last_seen <= state.threshold;
    }).length;
    var offline = total - online;

    statTotal.textContent = String(total);
    statOnline.textContent = String(online);
    statOffline.textContent = String(offline);
    document.getElementById('c-all').textContent = String(total);
    document.getElementById('c-on').textContent = String(online);
    document.getElementById('c-off').textContent = String(offline);
    document.title = '(' + online + '/' + total + ') Sentinel — Machines';

    emptyBox.classList.toggle('hidden', total !== 0);
    if (total === 0) { grid.innerHTML = ''; cards.clear(); return; }

    /* suppression des cartes disparues */
    var wanted = {};
    list.forEach(function (m) { wanted[m.machine_id] = true; });
    cards.forEach(function (el, id) {
      if (!wanted[id]) { el.remove(); cards.delete(id); }
    });

    /* création / ordre / mise à jour */
    list.forEach(function (m, i) {
      var card = cards.get(m.machine_id);
      if (!card) {
        card = buildCard(m);
        card.style.animationDelay = Math.min(i * 45, 400) + 'ms';
        cards.set(m.machine_id, card);
      }
      updateCard(card, m);
      if (grid.children[i] !== card) {
        grid.insertBefore(card, grid.children[i] || null);   /* repositionne (sans relancer l'animation si déjà à sa place) */
      }
    });
  }

  function tick() {
    /* mise à jour à la seconde entre deux fetch */
    cards.forEach(function (card) {
      var id = card.dataset.id;
      var m = state.machines.find(function (x) { return x.machine_id === id; });
      if (m) updateCard(card, m);
    });
    if (state.lastFetch && refreshTxt) {
      refreshTxt.textContent = state.connected
        ? 'Actualisé il y a ' + Math.round((Date.now() - state.lastFetch) / 1000) + ' s'
        : 'Reconnexion…';
    }
    render();
  }

  /* ---------- filtres ---------- */
  searchInput && searchInput.addEventListener('input', function () {
    state.q = this.value;
    render();
  });
  chipsBox && chipsBox.addEventListener('click', function (ev) {
    var chip = ev.target.closest('.chip');
    if (!chip) return;
    chipsBox.querySelectorAll('.chip').forEach(function (c) { c.classList.remove('active'); });
    chip.classList.add('active');
    state.filter = chip.dataset.f;
    render();
  });

  fetchMachines();
  setInterval(fetchMachines, REFRESH_MS);
  setInterval(tick, 1000);
})();
