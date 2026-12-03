/* ============================================================
   MIDNIGHT MONITOR — panel temps réel
   Polling 2 s (heartbeat agent : 10 s) + compteurs qui tickent
   ============================================================ */
(() => {
  'use strict';

  const POLL_MS = 2000;
  const $ = (id) => document.getElementById(id);

  const state = {
    agents: [],
    stats: { total: 0, online: 0, late: 0, offline: 0 },
    interval: 10,
    offlineAfter: 30,
    offset: 0,            // décalage horloge client / serveur
    lastSync: 0,          // timestamp client du dernier succès
    filter: 'all',
    query: '',
    firstLoad: true,
    previous: new Map(),  // id -> statut précédent (pour les notifications)
    cards: new Map(),     // id -> élément DOM
    failures: 0,
    user: ''
  };

  const serverNow = () => (Date.now() + state.offset) / 1000;

  /* ---------- utilitaires ---------- */
  const esc = (value) => String(value == null ? '' : value)
    .replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

  function duration(seconds) {
    const s = Math.max(0, Math.floor(seconds));
    if (s < 60) return `${s} s`;
    const m = Math.floor(s / 60);
    if (m < 60) return `${m} min ${String(s % 60).padStart(2, '0')} s`;
    const h = Math.floor(m / 60);
    if (h < 24) return `${h} h ${String(m % 60).padStart(2, '0')} min`;
    return `${Math.floor(h / 24)} j ${h % 24} h`;
  }

  const STATUS = {
    online:  { label: 'En ligne',   timer: 'En ligne depuis' },
    late:    { label: 'En retard',  timer: 'Dernier signal il y a' },
    offline: { label: 'Hors ligne', timer: 'Hors ligne depuis' }
  };

  const ICONS = {
    user: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M20 21v-2a4 4 0 0 0-4-4H8a4 4 0 0 0-4 4v2"/><circle cx="12" cy="7" r="4"/></svg>',
    net: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.5 2.7 2.5 15.3 0 18M12 3c-2.5 2.7-2.5 15.3 0 18"/></svg>',
    wave: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M2 12h4l2.5-7 4 14 3-9 2 2h4.5"/></svg>',
    pc: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/></svg>',
    trash: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 6h18M8 6V4h8v2M6 6l1 14h10l1-14"/></svg>'
  };

  function toast(kind, title, detail) {
    const box = $('toasts');
    const el = document.createElement('div');
    el.className = `toast ${kind}`;
    el.innerHTML = `<span class="tdot"></span><div><b>${esc(title)}</b>${detail ? `<small>${esc(detail)}</small>` : ''}</div>`;
    box.appendChild(el);
    setTimeout(() => {
      el.classList.add('out');
      setTimeout(() => el.remove(), 320);
    }, 4200);
    while (box.children.length > 4) box.firstChild.remove();
  }

  /* ---------- fabrication / mise à jour des cartes ---------- */
  function buildCard(agent) {
    const el = document.createElement('article');
    el.className = `card glass ${agent.status}`;
    el.dataset.id = agent.id;
    el.innerHTML = `
      <span class="halo"></span>
      <div class="card-head">
        <div class="pc-icon">${ICONS.pc}</div>
        <div class="pc-title">
          <h3 data-name></h3>
          <div class="os" data-os></div>
        </div>
        <span class="badge"><span class="dot"></span><span data-badge></span></span>
      </div>
      <div class="rows">
        <div class="row">${ICONS.user}<span class="lbl">Utilisateur</span><span class="val" data-user></span></div>
        <div class="row">${ICONS.net}<span class="lbl">Adresse</span><span class="val mono" data-ip></span></div>
        <div class="row">${ICONS.wave}<span class="lbl">Dernier signal</span><span class="val mono" data-last></span></div>
      </div>
      <div class="pulse-strip" data-strip title="Historique des signaux de vie récents"></div>
      <div class="card-foot">
        <div class="timer">
          <div class="t-lbl" data-tlbl></div>
          <div class="t-val" data-tval></div>
        </div>
        <button class="icon-btn danger" data-del title="Retirer cette machine du panel" aria-label="Retirer">${ICONS.trash}</button>
      </div>`;

    const strip = el.querySelector('[data-strip]');
    for (let i = 0; i < 24; i++) strip.appendChild(document.createElement('i'));

    el.querySelector('[data-del]').addEventListener('click', () => removeAgent(agent.id, el));
    // l'animation d'entrée ne doit pas se rejouer quand la carte change de place
    setTimeout(() => { el.style.animation = 'none'; }, 650);
    return el;
  }

  function paintCard(el, agent) {
    if (el.dataset.status !== agent.status) {
      el.classList.remove('online', 'late', 'offline');
      el.classList.add(agent.status);
      el.dataset.status = agent.status;
    }
    const setText = (sel, value) => {
      const node = el.querySelector(sel);
      if (node.textContent !== value) node.textContent = value;
    };
    setText('[data-name]', agent.pc_name);
    setText('[data-os]', agent.os || 'Système inconnu');
    setText('[data-badge]', STATUS[agent.status].label);
    setText('[data-tlbl]', STATUS[agent.status].timer);

    const user = el.querySelector('[data-user]');
    setText('[data-user]', agent.username || 'aucun');
    user.classList.toggle('none', !agent.username);
    setText('[data-ip]', agent.ip || '—');

    // barres d'activité : 24 créneaux sur la fenêtre récente
    const slot = agent.interval || state.interval;
    const now = serverNow();
    const bars = el.querySelector('[data-strip]').children;
    const hits = new Array(24).fill(false);
    (agent.history || []).forEach((t) => {
      const index = 23 - Math.floor((now - t) / slot);
      if (index >= 0 && index < 24) hits[index] = true;
    });
    for (let i = 0; i < 24; i++) bars[i].classList.toggle('hit', hits[i]);

    tickCard(el, agent);
  }

  function tickCard(el, agent) {
    const now = serverNow();
    const age = Math.max(0, now - agent.last_seen);
    el.querySelector('[data-last]').textContent = `il y a ${duration(age)}`;
    const value = agent.status === 'online'
      ? Math.max(0, now - (agent.online_since || agent.last_seen))
      : age;
    el.querySelector('[data-tval]').textContent = duration(value);
  }

  async function removeAgent(id, el) {
    const name = el.querySelector('[data-name]').textContent;
    if (!window.confirm(`Retirer « ${name} » du panel ?\n\nLa fiche sera supprimée ; si l'agent tourne encore, elle réapparaîtra au prochain signal.`)) return;
    try {
      const response = await fetch(`/api/agents/${encodeURIComponent(id)}`, { method: 'DELETE' });
      if (response.ok) {
        el.remove();
        state.cards.delete(id);
        state.previous.delete(id);
        toast('info', 'Machine retirée', name);
        poll();
      } else {
        toast('ko', 'Suppression impossible', 'Réessaie dans un instant.');
      }
    } catch (error) {
      toast('ko', 'Serveur injoignable');
    }
  }

  /* ---------- rendu global ---------- */
  function visibleAgents() {
    const q = state.query.trim().toLowerCase();
    return state.agents.filter((a) => {
      if (state.filter === 'online' && a.status === 'offline') return false;
      if (state.filter === 'offline' && a.status !== 'offline') return false;
      if (!q) return true;
      return `${a.pc_name} ${a.username} ${a.ip} ${a.os}`.toLowerCase().includes(q);
    });
  }

  function render() {
    const grid = $('grid');
    const list = visibleAgents();
    const keep = new Set(list.map((a) => a.id));

    state.cards.forEach((el, id) => {
      if (!keep.has(id)) { el.remove(); state.cards.delete(id); }
    });

    list.forEach((agent) => {
      let el = state.cards.get(agent.id);
      if (!el) { el = buildCard(agent); state.cards.set(agent.id, el); }
      paintCard(el, agent);
    });

    // ordre : en ligne → en retard → hors ligne, puis alphabétique
    list.forEach((agent, index) => {
      const el = state.cards.get(agent.id);
      if (grid.children[index] !== el) grid.insertBefore(el, grid.children[index] || null);
    });

    const empty = $('empty');
    const isEmpty = list.length === 0;
    empty.classList.toggle('show', isEmpty);
    if (isEmpty) {
      const filtering = state.agents.length > 0;
      $('empty-title').textContent = filtering ? 'Aucun résultat' : 'Aucune machine pour l\'instant';
      $('empty-text').textContent = filtering
        ? 'Aucune machine ne correspond à cette recherche ou à ce filtre.'
        : 'Lance l\'agent sur un PC : il enverra son premier signal de vie en moins de dix secondes et apparaîtra ici automatiquement.';
    }

    const s = state.stats;
    $('s-total').textContent = s.total;
    $('s-online').textContent = s.online;
    $('s-late').textContent = s.late;
    $('s-offline').textContent = s.offline;
    $('c-all').textContent = s.total;
    $('c-online').textContent = s.online + s.late;
    $('c-offline').textContent = s.offline;
    $('s-online-sub').textContent = s.online ? `${Math.round((s.online / Math.max(1, s.total)) * 100)} % du parc actif` : 'aucun signal récent';
    const oldest = state.agents.filter((a) => a.status === 'offline').sort((a, b) => a.last_seen - b.last_seen)[0];
    $('s-offline-sub').textContent = oldest ? `plus long silence : ${duration(serverNow() - oldest.last_seen)}` : 'aucun silence prolongé';
    $('hb').textContent = state.interval;
    $('oa').textContent = state.offlineAfter;
  }

  function notifyChanges() {
    if (state.firstLoad) {
      state.agents.forEach((a) => state.previous.set(a.id, a.status));
      state.firstLoad = false;
      return;
    }
    state.agents.forEach((agent) => {
      const before = state.previous.get(agent.id);
      if (before === undefined) {
        toast('info', 'Nouvelle machine', `${agent.pc_name}${agent.username ? ' · ' + agent.username : ''}`);
      } else if (before !== 'offline' && agent.status === 'offline') {
        toast('ko', `${agent.pc_name} hors ligne`, 'Plus aucun signal de vie reçu.');
      } else if (before === 'offline' && agent.status !== 'offline') {
        toast('ok', `${agent.pc_name} de retour`, 'Signal de vie reçu.');
      }
      state.previous.set(agent.id, agent.status);
    });
  }

  /* ---------- boucle de rafraîchissement ---------- */
  let timer = null;

  async function poll() {
    clearTimeout(timer);
    try {
      const response = await fetch('/api/agents', { cache: 'no-store' });
      if (response.status === 401) { window.location.href = '/login'; return; }
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const data = await response.json();

      state.offset = data.now * 1000 - Date.now();
      state.agents = data.agents;
      state.stats = data.stats;
      state.interval = data.interval || 10;
      state.offlineAfter = data.offline_after || 30;
      state.lastSync = Date.now();
      state.failures = 0;
      if (data.user && data.user !== state.user) {
        state.user = data.user;
        $('who').textContent = data.user;
        $('avatar').textContent = data.user.slice(0, 1);
      }
      notifyChanges();
      render();
      $('live').classList.remove('stale');
      $('live-label').textContent = 'Live';
    } catch (error) {
      state.failures += 1;
      $('live').classList.add('stale');
      $('live-label').textContent = 'Reconnexion';
    }
    const delay = state.failures ? Math.min(10000, POLL_MS * state.failures) : POLL_MS;
    if (!document.hidden) timer = setTimeout(poll, delay);
  }

  /* ---------- horloges locales (tick 1 s) ---------- */
  setInterval(() => {
    state.cards.forEach((el, id) => {
      const agent = state.agents.find((a) => a.id === id);
      if (agent) tickCard(el, agent);
    });
    const sync = $('sync');
    if (state.lastSync) {
      const ago = Math.round((Date.now() - state.lastSync) / 1000);
      sync.textContent = ago <= 1 ? 'à l\'instant' : `il y a ${ago} s`;
    }
    $('foot-clock').textContent = new Date().toLocaleTimeString('fr-FR');
    const oldest = state.agents.filter((a) => a.status === 'offline').sort((a, b) => a.last_seen - b.last_seen)[0];
    if (oldest) $('s-offline-sub').textContent = `plus long silence : ${duration(serverNow() - oldest.last_seen)}`;
  }, 1000);

  /* ---------- interactions ---------- */
  $('q').addEventListener('input', (event) => { state.query = event.target.value; render(); });
  $('chips').addEventListener('click', (event) => {
    const chip = event.target.closest('.chip');
    if (!chip) return;
    state.filter = chip.dataset.filter;
    [...$('chips').children].forEach((c) => c.classList.toggle('active', c === chip));
    render();
  });
  $('refresh').addEventListener('click', () => {
    const icon = $('refresh');
    icon.style.transition = 'transform .6s cubic-bezier(.2,.8,.2,1)';
    icon.style.transform = 'rotate(360deg)';
    setTimeout(() => { icon.style.transition = 'none'; icon.style.transform = 'none'; }, 620);
    poll();
  });
  $('logout').addEventListener('click', async () => {
    try { await fetch('/api/logout', { method: 'POST' }); } catch (error) { /* rien */ }
    window.location.href = '/login';
  });
  document.addEventListener('keydown', (event) => {
    if (event.key === '/' && document.activeElement !== $('q')) { event.preventDefault(); $('q').focus(); }
    if (event.key === 'Escape' && document.activeElement === $('q')) { $('q').value = ''; state.query = ''; $('q').blur(); render(); }
  });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) clearTimeout(timer);
    else poll();
  });

  poll();
})();
