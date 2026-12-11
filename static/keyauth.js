/* Sentinel — KeyAuth page: licenses table (fetch via the server proxy), search,
   status filters and the remote actions (ban/unban, edit note, delete, HWID
   reset, user ban/unban). The Seller key never leaves the server: every call is
   CSRF-checked and proxied by /api/keyauth/*. */
(function () {
  'use strict';

  var table = document.getElementById('ka-table');
  if (!table) return;
  var CSRF = table.dataset.csrf || '';

  var rows = [];
  var filter = 'all';
  var search = '';

  var elRows = document.getElementById('ka-rows');
  var elError = document.getElementById('ka-error');
  var elErrorTxt = document.getElementById('ka-error-txt');
  var elEmpty = document.getElementById('ka-empty');
  var elNores = document.getElementById('ka-nores');
  var elRefresh = document.getElementById('ka-refresh');
  var elRefreshTxt = document.getElementById('ka-refresh-txt');
  var elToast = document.getElementById('ka-toast');

  var fmtDate = new Intl.DateTimeFormat('en-GB', { day: '2-digit', month: '2-digit', year: 'numeric' });

  /* ---------------- toast ---------------- */
  var toastTimer = null;
  function toast(msg, ok) {
    elToast.textContent = msg;
    elToast.classList.toggle('is-ok', !!ok);
    elToast.classList.toggle('is-bad', !ok);
    elToast.classList.remove('hidden');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { elToast.classList.add('hidden'); }, 4200);
  }

  function showError(msg) {
    elErrorTxt.textContent = msg;
    elError.classList.remove('hidden');
  }
  function hideError() { elError.classList.add('hidden'); }

  /* ---------------- connection ---------------- */
  var elState = document.getElementById('ka-state');
  var elConn = document.getElementById('ka-conn');

  document.getElementById('ka-save').addEventListener('click', async function () {
    var input = document.getElementById('ka-sellerkey');
    var key = (input.value || '').trim();
    if (!key) { toast('Type the Seller key first.', false); return; }
    var r = await api('/api/keyauth/settings', { sellerkey: key });
    if (r.ok) {
      input.value = '';
      elConn.dataset.configured = r.configured ? '1' : '0';
      if (r.connected === false) {
        // the key was saved but KeyAuth did not confirm it (server unreachable right now)
        elState.innerHTML = '<i class="dot dot-bad"></i> Saved — KeyAuth did not confirm yet: <code></code>';
        toast(r.message || 'KeyAuth is unreachable right now — the key is saved, press Load to retry.', false);
      } else {
        elState.innerHTML = '<i class="dot dot-ok"></i> Connected — Seller key <code></code>';
        toast(r.message || 'Seller key saved — licenses are ready to load.', true);
      }
      var code = elState.querySelector('code');
      if (code) code.textContent = r.masked || '';
      load();
    } else {
      // the server surfaces KeyAuth's own refusal (secret pasted instead of the Seller
      // key, wrong length…): the toast shows it verbatim, nothing is stored
      toast(r.error || 'Save failed.', false);
      showError(r.error || 'Save failed.');
    }
  });

  var clearBtn = document.getElementById('ka-clear');
  if (clearBtn) {
    clearBtn.addEventListener('click', function () {
      appConfirm({ title: 'Forget Seller key', message: 'The licenses will stop loading until a new key is saved.', confirmText: 'Forget' })
        .then(async function (ok) {
          if (!ok) return;
          var r = await api('/api/keyauth/settings', { sellerkey: '' });
          if (r.ok) {
            // l'état AFFICHÉ suit l'état EFFECTIF renvoyé par le serveur (une clé
            // KEYAUTH_SELLERKEY définie dans Render continue de fournir la connexion)
            elConn.dataset.configured = r.configured ? '1' : '0';
            if (r.configured) {
              elState.innerHTML = '<i class="dot dot-ok"></i> Connected — Seller key <code></code> (from the KEYAUTH_SELLERKEY environment variable)';
              var c2 = elState.querySelector('code');
              if (c2) c2.textContent = r.masked || '';
            } else {
              elState.innerHTML = '<i class="dot dot-bad"></i> No Seller key configured — paste it below to load the licenses.';
            }
            rows = [];
            render();
            toast('Seller key forgotten.', true);
          } else {
            toast(r.error || 'Failed.', false);
          }
        });
    });
  }

  /* ---------------- fetch ---------------- */
  async function api(url, body) {
    try {
      var r = await fetch(url, {
        method: body === undefined ? 'GET' : 'POST',
        cache: 'no-store',
        headers: body === undefined
          ? { 'Accept': 'application/json' }
          : { 'Accept': 'application/json', 'Content-Type': 'application/json', 'X-CSRF-Token': CSRF },
        body: body === undefined ? undefined : JSON.stringify(body)
      });
      return await r.json();
    } catch (e) {
      return { ok: false, error: 'server unreachable' };
    }
  }

  async function load() {
    hideError();
    // pas de Seller key : le bouton Load RÉPOND quand même — message clair + champ prêt
    // (avant, il restait muet et l'utilisateur croyait un bouton cassé)
    if (elConn.dataset.configured !== '1') {
      rows = [];
      render();
      showError('No Seller key configured — paste it above (KeyAuth dashboard → Seller → Seller Key), press Save, then Load again.');
      toast('Save the Seller key first — then press Load.', false);
      var inp = document.getElementById('ka-sellerkey');
      if (inp) inp.focus();
      return;
    }
    elRefreshTxt.textContent = 'Loading…';
    var r = await api('/api/keyauth/keys');
    elRefreshTxt.textContent = 'Load';
    if (!r.ok) {
      rows = [];
      render();
      showError(r.error || 'The licenses could not be fetched.');
      return;
    }
    rows = r.keys || [];
    render();
    if (!rows.length) toast('Connected — no license returned by KeyAuth yet.', true);
  }

  elRefresh.addEventListener('click', load);
  elRefresh.addEventListener('keydown', function (ev) { if (ev.key === 'Enter' || ev.key === ' ') load(); });

  /* ---------------- render ---------------- */
  function esc(s) {
    var d = document.createElement('div');
    d.textContent = s == null ? '' : String(s);
    return d.innerHTML;
  }

  function durationOf(k) {
    var e = (k.expiry || '').trim();
    if (!e) return '—';
    var n = Number(e);
    if (!isFinite(n)) return esc(e);
    if (n > 100000000000) return fmtDate.format(new Date(n * 1000)); // unix seconds
    if (n > 0) return n + ' day' + (n === 1 ? '' : 's');
    return '—';
  }

  /* a unix timestamp (10 digits) is shown as a real date; anything else as-is */
  function whenOf(v) {
    var s = (v || '').trim();
    if (!s) return '';
    var n = Number(s);
    if (isFinite(n) && n > 1000000000 && n < 4000000000) return fmtDate.format(new Date(n * 1000));
    return esc(s);
  }

  function matches(k) {
    if (filter === 'used' && !k.used) return false;
    if (filter === 'unused' && k.used) return false;
    if (filter === 'banned' && !k.banned) return false;
    if (search) {
      var hay = (k.key + ' ' + k.genby + ' ' + k.usedby + ' ' + k.note + ' ' + k.level).toLowerCase();
      if (hay.indexOf(search) === -1) return false;
    }
    return true;
  }

  function render() {
    var counts = { all: rows.length, used: 0, unused: 0, banned: 0 };
    rows.forEach(function (k) {
      if (k.used) counts.used++; else counts.unused++;
      if (k.banned) counts.banned++;
    });
    document.getElementById('ka-c-all').textContent = counts.all;
    document.getElementById('ka-c-used').textContent = counts.used;
    document.getElementById('ka-c-unused').textContent = counts.unused;
    document.getElementById('ka-c-banned').textContent = counts.banned;

    var list = rows.filter(matches);
    elRows.innerHTML = list.map(function (k) {
      var status = k.banned
        ? '<span class="ka-chip is-bad">Banned</span>'
        : (k.used ? '<span class="ka-chip is-ok">Used</span>' : '<span class="ka-chip">Unused</span>');
      return '<tr data-key="' + esc(k.key) + '" data-user="' + esc(k.usedby) + '">' +
        '<td class="num ka-key" title="' + esc(k.key) + '">' + esc(k.key) + '</td>' +
        '<td>' + durationOf(k) + '</td>' +
        '<td>' + (k.genby ? esc(k.genby) : '<span class="muted">—</span>') + '</td>' +
        '<td>' + (k.gendate ? whenOf(k.gendate) : '<span class="muted">—</span>') + '</td>' +
        '<td>' + status + '</td>' +
        '<td>' + (k.usedby ? esc(k.usedby) : '<span class="muted">—</span>') + '</td>' +
        '<td class="ka-note" title="' + esc(k.note) + '">' + (k.note ? esc(k.note) : '<span class="muted">—</span>') + '</td>' +
        '<td>' + (k.level ? esc(k.level) : '<span class="muted">—</span>') + '</td>' +
        '<td class="th-actions ka-actions">' +
          '<button type="button" class="btn-mini" data-act="note">Note</button>' +
          '<button type="button" class="btn-mini is-bad" data-act="ban">Ban</button>' +
          '<button type="button" class="btn-mini" data-act="unban">Unban</button>' +
          '<button type="button" class="btn-mini is-warn" data-act="resethwid">HWID</button>' +
          '<button type="button" class="btn-mini is-warn" data-act="banuser">Ban user</button>' +
          '<button type="button" class="btn-mini" data-act="unbanuser">Unban</button>' +
          '<button type="button" class="btn-mini is-bad" data-act="delete">Delete</button>' +
        '</td>' +
      '</tr>';
    }).join('');

    elNores.classList.toggle('hidden', list.length > 0 || rows.length === 0);
    elEmpty.classList.toggle('hidden', rows.length > 0);
  }

  /* ---------------- search + filters ---------------- */
  document.getElementById('ka-search').addEventListener('input', function (ev) {
    search = ev.target.value.trim().toLowerCase();
    render();
  });
  document.querySelectorAll('#ka-chips .seg-btn').forEach(function (btn) {
    btn.addEventListener('click', function () {
      document.querySelectorAll('#ka-chips .seg-btn').forEach(function (b) { b.classList.remove('active'); });
      btn.classList.add('active');
      filter = btn.dataset.f || 'all';
      render();
    });
  });

  /* ---------------- action modal ---------------- */
  var modal = document.getElementById('ka-modal');
  var mTitle = document.getElementById('ka-modal-title');
  var mMsg = document.getElementById('ka-modal-msg');
  var mOk = document.getElementById('ka-modal-ok');
  var mCancel = document.getElementById('ka-modal-cancel');
  var mClose = document.getElementById('ka-modal-close');
  var mFields = document.getElementById('ka-modal-fields');
  var fReason = document.getElementById('ka-field-reason');
  var fNote = document.getElementById('ka-field-note');
  var pending = null;

  var LABELS = {
    ban: ['Ban license', 'Ban this license (and its user)?'],
    unban: ['Unban license', 'Remove the ban from this license?'],
    banuser: ['Ban user', 'Ban this user?'],
    unbanuser: ['Unban user', 'Remove the ban from this user?'],
    resethwid: ['Reset HWID', 'Reset the HWID bound to this user? They will be able to log in on a new machine.'],
    note: ['Set note', 'Set the note attached to this license.'],
    delete: ['Delete license', 'Delete this license permanently? This cannot be undone.']
  };

  function openModal(act, key, user) {
    pending = { act: act, key: key, user: user };
    var L = LABELS[act] || [act, 'Confirm?'];
    mTitle.textContent = L[0];
    mMsg.textContent = key ? L[1] + ' (' + key + ')' : L[1];
    fReason.classList.toggle('hidden', act !== 'ban' && act !== 'banuser');
    fNote.classList.toggle('hidden', act !== 'note');
    mFields.classList.toggle('hidden', act === 'unban' || act === 'banuser' || act === 'unbanuser' || act === 'resethwid' || act === 'delete');
    document.getElementById('ka-in-reason').value = '';
    document.getElementById('ka-in-note').value = '';
    modal.classList.remove('hidden');
    setTimeout(function () {
      (act === 'note' ? document.getElementById('ka-in-note') :
       fReason.classList.contains('hidden') ? mOk : document.getElementById('ka-in-reason')).focus();
    }, 30);
  }
  function closeModal() { modal.classList.add('hidden'); pending = null; }

  mCancel.addEventListener('click', closeModal);
  mClose.addEventListener('click', closeModal);
  modal.addEventListener('click', function (ev) { if (ev.target === modal) closeModal(); });
  document.addEventListener('keydown', function (ev) { if (ev.key === 'Escape') closeModal(); });

  mOk.addEventListener('click', async function () {
    if (!pending) return;
    var body = {
      action: pending.act,
      key: pending.key,
      user: pending.user,
      reason: document.getElementById('ka-in-reason').value,
      note: document.getElementById('ka-in-note').value
    };
    var r = await api('/api/keyauth/action', body);
    closeModal();
    if (r.ok) {
      toast(r.message || 'Done.', true);
      load();
    } else {
      toast(r.error || r.message || 'Action failed.', false);
    }
  });

  elRows.addEventListener('click', function (ev) {
    var btn = ev.target.closest('.btn-mini');
    if (!btn) return;
    var tr = btn.closest('tr');
    var act = btn.dataset.act;
    if (act === 'resethwid' && !tr.dataset.user) {
      toast('This license was never used — no HWID to reset.', false);
      return;
    }
    if (act === 'banuser' && !tr.dataset.user) {
      toast('This license was never used — no user to ban.', false);
      return;
    }
    openModal(act, tr.dataset.key, tr.dataset.user);
  });

  /* ---------------- first load ---------------- */
  if (elConn.dataset.configured === '1') load();
  else render();
})();
