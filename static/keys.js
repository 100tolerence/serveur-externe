/* Sentinel — Keys page: the WHOLE license system of Hermure lives here now.
   Generate keys (HERMURE-XXXXXX-…, any duration up to Lifetime), suspend/resume,
   reset the HWID, edit the note, delete, export/import JSON — and register the
   hash of the official .exe that alone can redeem. Like machines/users, the keys
   are snapshotted in the browser (localStorage) and re-seeded automatically after
   a Render restart, so NOTHING is ever lost. Every call is CSRF-checked. */
(function () {
  'use strict';

  var table = document.getElementById('hk-table');
  if (!table) return;
  var CSRF = table.dataset.csrf || '';
  var CACHE_KEY = 'sentinel_keys_cache_v1';

  var rows = [];
  var filter = 'all';
  var search = '';
  var hashSettings = { app_hash: '', app_hash_meta: {}, app_hashes: [] };

  var elRows = document.getElementById('hk-rows');
  var elError = document.getElementById('hk-error');
  var elErrorTxt = document.getElementById('hk-error-txt');
  var elEmpty = document.getElementById('hk-empty');
  var elNores = document.getElementById('hk-nores');
  var elRefresh = document.getElementById('hk-refresh');
  var elRefreshTxt = document.getElementById('hk-refresh-txt');
  var elToast = document.getElementById('hk-toast');

  var fmtDate = new Intl.DateTimeFormat('en-GB', { day: '2-digit', month: '2-digit', year: 'numeric' });
  var fmtStamp = new Intl.DateTimeFormat('en-GB', { day: '2-digit', month: '2-digit', year: '2-digit', hour: '2-digit', minute: '2-digit' });

  /* ---------------- toast / error ---------------- */
  var toastTimer = null;
  function toast(msg, ok) {
    elToast.textContent = msg;
    elToast.classList.toggle('is-ok', !!ok);
    elToast.classList.toggle('is-bad', !ok);
    elToast.classList.remove('hidden');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(function () { elToast.classList.add('hidden'); }, 4600);
  }
  function showError(msg) { elErrorTxt.textContent = msg; elError.classList.remove('hidden'); }
  function hideError() { elError.classList.add('hidden'); }

  /* ---------------- api ---------------- */
  async function api(url, body, method) {
    try {
      var opt = { cache: 'no-store', headers: { 'Accept': 'application/json' } };
      if (body !== undefined || method === 'DELETE') {
        opt.method = method || (body === undefined ? 'DELETE' : 'POST');
        opt.headers['X-CSRF-Token'] = CSRF;
        if (body instanceof FormData) { opt.body = body; }
        else if (body !== undefined) {
          opt.headers['Content-Type'] = 'application/json';
          opt.body = JSON.stringify(body);
        }
      }
      var r = await fetch(url, opt);
      return await r.json();
    } catch (e) {
      return { ok: false, error: 'server unreachable' };
    }
  }

  /* ---------------- snapshot (survives the Render restarts) ---------------- */
  function readSnapshot() {
    try { return JSON.parse(localStorage.getItem(CACHE_KEY) || 'null'); } catch (e) { return null; }
  }
  function saveSnapshot() {
    try { localStorage.setItem(CACHE_KEY, JSON.stringify({ keys: rows.slice(0, 5000), settings: hashSettings })); } catch (e) { /* private mode */ }
  }
  async function maybeRestore() {
    try {
      var st = await api('/api/state');
      if (st.ok && st.keys_count === 0) {
        var snap = readSnapshot();
        if (snap && Array.isArray(snap.keys) && snap.keys.length) {
          var r = await api('/api/keys/restore', { keys: snap.keys, settings: snap.settings || {} });
          if (r.ok) toast(r.keys + ' key(s) restored from the local snapshot after the restart.', true);
        }
      }
    } catch (e) { /* first visit: nothing to restore */ }
  }

  /* ---------------- keys list ---------------- */
  async function load() {
    hideError();
    elRefreshTxt.textContent = 'Loading…';
    var r = await api('/api/keys');
    elRefreshTxt.textContent = 'Load';
    if (!r.ok) {
      rows = [];
      render();
      showError(r.error || 'The keys could not be loaded.');
      return;
    }
    rows = r.keys || [];
    render();
    saveSnapshot();
  }

  /* ---------------- .exe hash (multi-builds v1.8.30) ---------------- */
  var elHash = document.getElementById('hk-hash');
  var elHashState = document.getElementById('hk-state');
  var elHashList = document.getElementById('hk-hash-list');

  function fmtSize(n) {
    if (!n) return '';
    var mb = n / (1024 * 1024);
    return (mb >= 1 ? mb.toFixed(1) + ' MB' : Math.max(1, Math.round(n / 1024)) + ' KB');
  }

  function renderHash(masked, configured, metaName, count, envProtected) {
    elHash.dataset.configured = configured ? '1' : '0';
    var clearBtn = document.getElementById('hk-clear');
    if (clearBtn) clearBtn.classList.toggle('hidden', !configured);
    if (configured) {
      var n = count || 0;
      var head = '<i class="dot dot-ok"></i> Protected — ' + n + ' build' + (n === 1 ? '' : 's') + ' accepted: ANY of them can redeem keys.';
      if (!n && envProtected) head = '<i class="dot dot-ok"></i> Protected by the HERMURE_APP_HASH environment variable.';
      elHashState.innerHTML = head + (metaName && n ? ' <span class="muted">latest: ' + esc(metaName) + ' (<code></code>)</span>' : (envProtected && n ? ' <span class="muted">+ the HERMURE_APP_HASH env var also passes</span>' : ''));
      var code = elHashState.querySelector('code');
      if (code) code.textContent = masked || '';
    } else {
      elHashState.innerHTML = '<i class="dot dot-bad"></i> No hash registered — keys CANNOT be redeemed until you upload the Hermure .exe below.';
    }
  }

  function renderHashList(list) {
    var rows = Array.isArray(list) ? list : [];
    elHashList.innerHTML = rows.map(function (h) {
      var meta = [];
      if (h.size) meta.push(fmtSize(h.size));
      if (h.date) meta.push(fmtStamp.format(new Date(h.date * 1000)));
      return '<div class="hk-hash-row" data-hash="' + esc(h.hash) + '">' +
        '<span class="hk-hash-name">' + esc(h.name || 'Hermure.exe') + '</span>' +
        '<code title="' + esc(h.hash) + '">' + esc(h.masked || '') + '</code>' +
        (meta.length ? '<span class="hk-hash-meta">' + esc(meta.join(' · ')) + '</span>' : '') +
        '<button type="button" class="btn-mini is-bad" data-act="del-hash">Delete</button>' +
      '</div>';
    }).join('');
  }

  function applyHashPayload(r) {
    hashSettings = {
      app_hash: r.full || '',
      app_hash_meta: r.meta || {},
      app_hashes: r.hashes || []
    };
    renderHash(r.masked, r.configured, (r.meta && r.meta.name) || '', (r.hashes || []).length, !!r.env_protected);
    renderHashList(r.hashes || []);
    saveSnapshot();
  }

  async function loadHash() {
    var r = await api('/api/keys/hash');
    if (!r.ok) return;
    applyHashPayload(r);
  }

  document.getElementById('hk-file').addEventListener('change', async function () {
    var f = this.files && this.files[0];
    this.value = '';
    if (!f) return;
    toast('Hashing ' + f.name + '…', true);
    var fd = new FormData();
    fd.append('file', f);
    var nameInput = document.getElementById('hk-name');
    var wanted = (nameInput.value || '').trim();
    if (wanted) fd.append('name', wanted);
    var r = await api('/api/keys/hash', fd);
    if (r.ok) {
      if (wanted) nameInput.value = '';
      applyHashPayload(r);
      toast(r.added === false
        ? (r.message || 'Already registered.')
        : 'Hash added — ' + ((r.hashes || []).length) + ' build(s) can redeem keys now.', true);
    } else {
      toast(r.error || 'Upload failed.', false);
    }
  });

  document.getElementById('hk-paste-save').addEventListener('click', async function () {
    var input = document.getElementById('hk-paste');
    var h = (input.value || '').trim().toLowerCase();
    if (!/^[0-9a-f]{64}$/.test(h)) { toast('Give a full SHA-256: 64 hexadecimal characters.', false); return; }
    var nameInput = document.getElementById('hk-name');
    var wanted = (nameInput.value || '').trim();
    var r = await api('/api/keys/hash', { hash: h, name: wanted });
    if (r.ok) {
      input.value = '';
      if (wanted) nameInput.value = '';
      applyHashPayload(r);
      toast(r.added === false
        ? (r.message || 'Already registered.')
        : 'Hash added — ' + ((r.hashes || []).length) + ' build(s) can redeem keys now.', true);
    } else {
      toast(r.error || 'Save failed.', false);
    }
  });

  /* delete ONE hash (the name label keeps the list readable) */
  elHashList.addEventListener('click', function (ev) {
    var btn = ev.target.closest('.btn-mini[data-act="del-hash"]');
    if (!btn) return;
    var row = btn.closest('.hk-hash-row');
    var h = row && row.dataset.hash;
    if (!h) return;
    var name = (row.querySelector('.hk-hash-name') || {}).textContent || h.slice(0, 12);
    appConfirm({ title: 'Delete this build\'s hash', message: '"' + name + '" will no longer be able to redeem keys. The other registered builds keep working.', confirmText: 'Delete' })
      .then(async function (ok) {
        if (!ok) return;
        var r = await api('/api/keys/hash', { hash: h }, 'DELETE');
        if (r.ok) {
          applyHashPayload(r);
          toast('Hash deleted — ' + ((r.hashes || []).length) + ' build(s) left.', true);
        } else {
          toast(r.error || 'Failed.', false);
        }
      });
  });

  var clearBtn = document.getElementById('hk-clear');
  if (clearBtn) {
    clearBtn.addEventListener('click', function () {
      appConfirm({ title: 'Forget ALL the .exe hashes', message: 'Keys can no longer be redeemed until a new hash is registered (the HERMURE_APP_HASH environment variable, if set, keeps protecting the app).', confirmText: 'Forget all' })
        .then(async function (ok) {
          if (!ok) return;
          var r = await api('/api/keys/hash', undefined, 'DELETE');
          if (r.ok) {
            hashSettings = { app_hash: '', app_hash_meta: {}, app_hashes: [] };
            renderHash('', r.configured, '', 0, !!r.env_protected);
            renderHashList([]);
            saveSnapshot();
            toast(r.configured ? 'Forgotten — but the HERMURE_APP_HASH environment variable still protects the app.' : 'All hashes forgotten.', r.configured);
          } else {
            toast(r.error || 'Failed.', false);
          }
        });
    });
  }

  /* ---------------- render ---------------- */
  function esc(s) {
    var d = document.createElement('div');
    d.textContent = s == null ? '' : String(s);
    return d.innerHTML;
  }

  function durationLabel(k) {
    if (k.unit === 'lifetime') return 'Lifetime';
    var names = { min: 'min', hour: 'hour', day: 'day', month: 'month', year: 'year' };
    var n = names[k.unit] || k.unit;
    var v = k.duration;
    return v + ' ' + n + (v > 1 ? 's' : '');
  }

  function expiresLabel(k) {
    if (!k.hwid) return '<span class="muted">starts on first use</span>';
    if (!k.expires) return 'Never';
    var left = k.expires - Date.now() / 1000;
    if (left <= 0) return fmtStamp.format(new Date(k.expires * 1000));
    var d = Math.floor(left / 86400);
    var h = Math.floor((left % 86400) / 3600);
    var m = Math.floor((left % 3600) / 60);
    var rem = d > 0 ? d + 'd ' + h + 'h' : (h > 0 ? h + 'h ' + m + 'm' : m + 'm');
    return fmtStamp.format(new Date(k.expires * 1000)) + ' <span class="muted">· ' + rem + ' left</span>';
  }

  // dernier reset HWID + cooldown restant (1 reset libre-service / 7 jours)
  function resetLabel(k) {
    if (!k.hwid) return '';
    var style = ' style="display:block;font-size:12px;margin-top:2px"';
    if (!k.last_reset) return '<span class="muted"' + style + '>never reset</span>';
    var when = fmtDate.format(new Date(k.last_reset * 1000));
    var left = (k.next_reset || 0) - Date.now() / 1000;
    if (left <= 0) return '<span class="muted"' + style + '>last reset ' + when + ' · reset available</span>';
    var d = Math.floor(left / 86400);
    var h = Math.floor((left % 86400) / 3600);
    var m = Math.floor((left % 3600) / 60);
    var rem = d > 0 ? d + 'd ' + h + 'h' : (h > 0 ? h + 'h ' + m + 'm' : m + 'm');
    return '<span class="muted"' + style + '>last reset ' + when + ' · next in ' + rem + '</span>';
  }

  function chip(k) {
    if (k.status === 'suspended') return '<span class="ka-chip is-bad">Suspended</span>';
    if (k.status === 'expired') return '<span class="ka-chip is-warn">Expired</span>';
    if (k.status === 'unused') return '<span class="ka-chip">Unused</span>';
    return '<span class="ka-chip is-ok">Active</span>';
  }

  function shortHw(h) {
    if (!h) return '';
    return h.length > 14 ? h.slice(0, 8) + '…' + h.slice(-4) : h;
  }

  function matches(k) {
    if (filter !== 'all' && k.status !== filter) return false;
    if (search) {
      var hay = (k.key + ' ' + k.hwid + ' ' + k.usedby + ' ' + k.note + ' ' + k.genby).toLowerCase();
      if (hay.indexOf(search) === -1) return false;
    }
    return true;
  }

  function render() {
    var counts = { all: rows.length, active: 0, unused: 0, expired: 0, suspended: 0 };
    rows.forEach(function (k) { if (counts[k.status] !== undefined) counts[k.status]++; });
    ['all', 'active', 'unused', 'expired', 'suspended'].forEach(function (f) {
      var el = document.getElementById('hk-c-' + f);
      if (el) el.textContent = counts[f];
    });

    var list = rows.filter(matches);
    elRows.innerHTML = list.map(function (k) {
      var actions =
        '<button type="button" class="btn-mini" data-act="copy">Copy</button>' +
        '<button type="button" class="btn-mini" data-act="note">Note</button>' +
        (k.suspended
          ? '<button type="button" class="btn-mini" data-act="resume">Resume</button>'
          : '<button type="button" class="btn-mini is-warn" data-act="suspend">Suspend</button>') +
        (k.hwid ? '<button type="button" class="btn-mini is-warn" data-act="resethwid">HWID</button>' : '') +
        '<button type="button" class="btn-mini is-bad" data-act="delete">Delete</button>';
      return '<tr data-key="' + esc(k.key) + '">' +
        '<td class="num ka-key" title="' + esc(k.key) + '">' + esc(k.key) + '</td>' +
        '<td>' + esc(durationLabel(k)) + '</td>' +
        '<td title="' + esc(k.genby) + '">' + (k.gendate ? fmtDate.format(new Date(k.gendate * 1000)) : '—') +
          (k.genby ? ' <span class="muted">· ' + esc(k.genby) + '</span>' : '') + '</td>' +
        '<td>' + chip(k) + '</td>' +
        '<td class="num">' + expiresLabel(k) + '</td>' +
        '<td class="num" title="' + esc(k.hwid) + '">' + (k.hwid ? esc(shortHw(k.hwid)) + resetLabel(k) : '<span class="muted">—</span>') + '</td>' +
        '<td>' + (k.usedby ? esc(k.usedby) : '<span class="muted">—</span>') + '</td>' +
        '<td>' + (k.last_seen ? fmtStamp.format(new Date(k.last_seen * 1000)) : '<span class="muted">—</span>') + '</td>' +
        '<td class="ka-note" title="' + esc(k.note) + '">' + (k.note ? esc(k.note) : '<span class="muted">—</span>') + '</td>' +
        '<td class="th-actions ka-actions">' + actions + '</td>' +
      '</tr>';
    }).join('');

    elNores.classList.toggle('hidden', list.length > 0 || rows.length === 0);
    elEmpty.classList.toggle('hidden', rows.length > 0);
  }

  /* ---------------- search + filters ---------------- */
  document.getElementById('hk-search').addEventListener('input', function (ev) {
    search = ev.target.value.trim().toLowerCase();
    render();
  });
  document.querySelectorAll('#hk-chips .seg-btn').forEach(function (btn) {
    btn.addEventListener('click', function () {
      document.querySelectorAll('#hk-chips .seg-btn').forEach(function (b) { b.classList.remove('active'); });
      btn.classList.add('active');
      filter = btn.dataset.f || 'all';
      render();
    });
  });

  elRefresh.addEventListener('click', load);
  elRefresh.addEventListener('keydown', function (ev) { if (ev.key === 'Enter' || ev.key === ' ') load(); });

  /* ---------------- generate ---------------- */
  var genModal = document.getElementById('hk-modal-gen');
  function openGen() {
    document.getElementById('hk-gen-count').value = 1;
    document.getElementById('hk-gen-duration').value = 1;
    document.getElementById('hk-gen-unit').value = 'day';
    document.getElementById('hk-gen-note').value = '';
    genModal.classList.remove('hidden');
    setTimeout(function () { document.getElementById('hk-gen-count').focus(); }, 30);
  }
  function closeGen() { genModal.classList.add('hidden'); }
  document.getElementById('hk-generate').addEventListener('click', openGen);
  document.getElementById('hk-gen-close').addEventListener('click', closeGen);
  document.getElementById('hk-gen-cancel').addEventListener('click', closeGen);
  genModal.addEventListener('click', function (ev) { if (ev.target === genModal) closeGen(); });

  document.getElementById('hk-gen-ok').addEventListener('click', async function () {
    var count = parseInt(document.getElementById('hk-gen-count').value, 10) || 0;
    var unit = document.getElementById('hk-gen-unit').value;
    var duration = parseFloat(document.getElementById('hk-gen-duration').value) || 0;
    var note = document.getElementById('hk-gen-note').value.trim();
    if (unit !== 'lifetime' && duration < 1) { toast('Give a duration of 1 or more (or pick Lifetime).', false); return; }
    if (count < 1 || count > 100) { toast('Generate between 1 and 100 keys.', false); return; }
    var r = await api('/api/keys/create', { count: count, duration: duration, unit: unit, note: note });
    if (r.ok) {
      closeGen();
      showCreated(r.keys || [], r.duration_label || '');
      load();
    } else {
      toast(r.error || 'Generation failed.', false);
    }
  });

  /* created keys modal */
  var createdModal = document.getElementById('hk-modal-created');
  var createdKeys = [];
  function showCreated(keys, label) {
    createdKeys = keys || [];
    document.getElementById('hk-created-msg').textContent =
      createdKeys.length + ' key(s) generated' + (label ? ' — ' + label : '') + '. Copy them now and share:';
    document.getElementById('hk-created-list').innerHTML = createdKeys.map(function (k) {
      return '<code class="hk-created-key">' + esc(k) + '</code>';
    }).join('');
    createdModal.classList.remove('hidden');
  }
  document.getElementById('hk-created-close').addEventListener('click', function () { createdModal.classList.add('hidden'); });
  document.getElementById('hk-created-done').addEventListener('click', function () { createdModal.classList.add('hidden'); });
  document.getElementById('hk-created-copy').addEventListener('click', function () {
    if (!createdKeys.length) return;
    (navigator.clipboard && navigator.clipboard.writeText
      ? navigator.clipboard.writeText(createdKeys.join('\n'))
      : Promise.reject())
      .then(function () { toast('All keys copied to the clipboard.', true); })
      .catch(function () { toast('Select the keys and copy them manually.', false); });
  });

  /* ---------------- row actions ---------------- */
  var modal = document.getElementById('hk-modal');
  var mTitle = document.getElementById('hk-modal-title');
  var mMsg = document.getElementById('hk-modal-msg');
  var mOk = document.getElementById('hk-modal-ok');
  var mFields = document.getElementById('hk-modal-fields');
  var fReason = document.getElementById('hk-field-reason');
  var fNote = document.getElementById('hk-field-note');
  var pending = null;

  var LABELS = {
    suspend: ['Suspend key', 'Suspend this key? The user will be refused immediately (HWID and remaining time are kept).'],
    resume: ['Resume key', 'Resume this key? It works again exactly where it stopped.'],
    resethwid: ['Reset HWID', 'Unbind this PC? The next redeem will bind the new machine — remaining time is untouched. This also counts as the key\'s last reset, so the user\'s 7-day cooldown restarts.'],
    note: ['Edit note', 'Set the note attached to this key.'],
    delete: ['Delete key', 'Delete this key PERMANENTLY? The user loses access immediately and nothing can restore it.']
  };

  function openModal(act, key, note, reason) {
    pending = { act: act, key: key };
    var L = LABELS[act] || [act, 'Confirm?'];
    mTitle.textContent = L[0];
    mMsg.textContent = L[1] + ' (' + key + ')';
    fReason.classList.toggle('hidden', act !== 'suspend');
    fNote.classList.toggle('hidden', act !== 'note');
    mFields.classList.toggle('hidden', act === 'resume' || act === 'resethwid' || act === 'delete');
    document.getElementById('hk-in-reason').value = reason || '';
    document.getElementById('hk-in-note').value = note || '';
    modal.classList.remove('hidden');
    setTimeout(function () {
      (act === 'note' ? document.getElementById('hk-in-note') :
       act === 'suspend' ? document.getElementById('hk-in-reason') : mOk).focus();
    }, 30);
  }
  function closeModal() { modal.classList.add('hidden'); pending = null; }
  document.getElementById('hk-modal-cancel').addEventListener('click', closeModal);
  document.getElementById('hk-modal-close').addEventListener('click', closeModal);
  modal.addEventListener('click', function (ev) { if (ev.target === modal) closeModal(); });
  document.addEventListener('keydown', function (ev) { if (ev.key === 'Escape') { closeModal(); closeGen(); createdModal.classList.add('hidden'); } });

  mOk.addEventListener('click', async function () {
    if (!pending) return;
    var body = {
      action: pending.act,
      key: pending.key,
      reason: document.getElementById('hk-in-reason').value,
      note: document.getElementById('hk-in-note').value
    };
    var r = await api('/api/keys/action', body);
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
    var key = tr.dataset.key;
    var k = rows.find(function (x) { return x.key === key; });
    var act = btn.dataset.act;
    if (act === 'copy') {
      (navigator.clipboard && navigator.clipboard.writeText ? navigator.clipboard.writeText(key) : Promise.reject())
        .then(function () { toast('Key copied.', true); })
        .catch(function () { toast('Copy failed — select it manually.', false); });
      return;
    }
    if (act === 'suspend') { openModal('suspend', key, k && k.note, (k && k.susp_reason) || ''); return; }
    if (act === 'note') { openModal('note', key, (k && k.note) || ''); return; }
    openModal(act, key);
  });

  /* ---------------- export / import ---------------- */
  document.getElementById('hk-export').addEventListener('click', function () {
    window.location.href = '/api/keys/export';
  });

  var importFile = document.getElementById('hk-import-file');
  document.getElementById('hk-import').addEventListener('click', function () { importFile.click(); });
  importFile.addEventListener('change', function () {
    var f = this.files && this.files[0];
    this.value = '';
    if (!f) return;
    var reader = new FileReader();
    reader.onload = async function () {
      var data;
      try { data = JSON.parse(String(reader.result)); } catch (e) { toast('This file is not valid JSON.', false); return; }
      var entries = Array.isArray(data) ? data : (Array.isArray(data.keys) ? data.keys : null);
      if (!entries) { toast('No key list found in this file.', false); return; }
      var r = await api('/api/keys/import', { keys: entries });
      if (r.ok) {
        toast(r.imported + ' key(s) imported.', true);
        load();
      } else {
        toast(r.error || 'Import failed.', false);
      }
    };
    reader.readAsText(f);
  });

  /* ---------------- boot ---------------- */
  (async function () {
    await maybeRestore();
    await load();
    await loadHash();
  })();
})();
