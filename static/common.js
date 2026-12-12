/* Sentinel — shared UI helpers: styled confirm dialog (replaces window.confirm). */
(function () {
  'use strict';

  var ACTIVE_CLASS = 'hidden';
  var backdrop = null;

  function ensureBackdrop() {
    if (!backdrop) {
      backdrop = document.createElement('div');
      backdrop.className = 'modal-backdrop confirm-backdrop hidden';
      backdrop.setAttribute('role', 'dialog');
      backdrop.setAttribute('aria-modal', 'true');
      document.body.appendChild(backdrop);
    }
    return backdrop;
  }

  /**
   * appConfirm({ title, message, confirmText, cancelText, danger })
   * Resolves true (confirmed) or false (cancelled). Escape / backdrop click / Cancel => false.
   */
  function appConfirm(opts) {
    opts = opts || {};
    var box = ensureBackdrop();
    var danger = opts.danger !== false;   // destructive by default

    box.innerHTML = '';

    var modal = document.createElement('div');
    modal.className = 'modal modal-confirm' + (danger ? ' confirm-danger' : '');

    var head = document.createElement('div');
    head.className = 'modal-head';
    var h3 = document.createElement('h3');
    var ico = document.createElement('span');
    ico.className = 'confirm-ico' + (danger ? ' is-bad' : '');
    ico.innerHTML = '<svg class="ic" aria-hidden="true"><use href="#i-' + (danger ? 'alert' : 'shield') + '"/></svg>';
    h3.appendChild(ico);
    h3.appendChild(document.createTextNode(opts.title || 'Confirmation'));
    head.appendChild(h3);
    var close = document.createElement('button');
    close.type = 'button';
    close.className = 'icon-btn';
    close.setAttribute('aria-label', 'Close');
    close.innerHTML = '<svg class="ic" aria-hidden="true"><use href="#i-x"/></svg>';
    head.appendChild(close);
    modal.appendChild(head);

    var body = document.createElement('div');
    body.className = 'modal-body confirm-body';
    var msg = document.createElement('p');
    msg.className = 'confirm-msg';
    msg.textContent = opts.message || 'Are you sure?';
    body.appendChild(msg);
    modal.appendChild(body);

    var actions = document.createElement('div');
    actions.className = 'modal-actions';
    var cancel = document.createElement('button');
    cancel.type = 'button';
    cancel.className = 'btn';
    cancel.textContent = opts.cancelText || 'Cancel';
    var ok = document.createElement('button');
    ok.type = 'button';
    ok.className = 'btn ' + (danger ? 'btn-danger-solid' : 'btn-primary');
    ok.textContent = opts.confirmText || 'Confirm';
    actions.appendChild(cancel);
    actions.appendChild(ok);
    body.appendChild(actions);

    box.appendChild(modal);
    box.classList.remove(ACTIVE_CLASS);

    function done(result) {
      box.classList.add(ACTIVE_CLASS);
      box.innerHTML = '';
      document.removeEventListener('keydown', onKey);
      resolve(result);
    }

    var resolve;
    var promise = new Promise(function (res) { resolve = res; });

    ok.addEventListener('click', function () { done(true); });
    cancel.addEventListener('click', function () { done(false); });
    close.addEventListener('click', function () { done(false); });
    box.addEventListener('click', function (ev) { if (ev.target === box) done(false); });
    document.addEventListener('keydown', onKey);
    function onKey(ev) { if (ev.key === 'Escape') done(false); }

    setTimeout(function () { ok.focus(); }, 30);
    return promise;
  }

  window.appConfirm = appConfirm;
})();

/* Sentinel — top bar clock (moved from the inline layout script: strict CSP). */
(function () {
  'use strict';
  var el = document.getElementById('clock');
  if (!el) return;
  var fmt = new Intl.DateTimeFormat('en-GB', { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  function tick() { el.textContent = fmt.format(new Date()); }
  tick();
  setInterval(tick, 1000);
})();

/* Sentinel — license accounts snapshot (survives server restarts AND updates).
   Runs on EVERY page while an administrator is logged in:
   1. the CSRF token seen on any page is remembered (the restore needs it);
   2. the accounts are snapshotted to localStorage on every page load, so the
      backup is always fresh even if the admin never visits the Users page;
   3. after a server restart / redeploy (database wiped, only the bootstrapped
      admin left) the snapshot is re-seeded automatically — with RETRIES, from
      ANY page. Users no longer disappear when the server restarts. */
(function () {
  'use strict';
  var USERS_KEY = 'sentinel.users.v1';
  var CSRF_KEY = 'sentinel.csrf.v1';
  var MACH_KEY = 'sentinel.machines.v1';

  function role() {
    var el = document.querySelector('[data-role]');
    return el ? (el.getAttribute('data-role') || '') : '';
  }

  function grabCsrf() {
    var el = document.querySelector('[data-csrf]');
    if (el) {
      var t = el.getAttribute('data-csrf') || '';
      if (t) { try { localStorage.setItem(CSRF_KEY, t); } catch (e) { /* private mode */ } }
    }
    try { return localStorage.getItem(CSRF_KEY) || ''; } catch (e) { return ''; }
  }

  function loadJson(key, fallback) {
    try { return JSON.parse(localStorage.getItem(key) || 'null') || fallback; } catch (e) { return fallback; }
  }

  function saveUsersSnapshot() {
    return fetch('/api/users', { cache: 'no-store', headers: { 'Accept': 'application/json' } })
      .then(function (r) { if (!r.ok) throw 0; return r.json(); })
      .then(function (d) {
        if (d && d.ok && Array.isArray(d.users) && d.users.length) {
          try { localStorage.setItem(USERS_KEY, JSON.stringify(d.users)); } catch (e) { /* private mode */ }
        }
      })
      .catch(function () { /* offline or not admin: nothing to do */ });
  }

  function usersCount() {
    return fetch('/api/state', { cache: 'no-store', headers: { 'Accept': 'application/json' } })
      .then(function (r) { if (!r.ok) throw 0; return r.json(); })
      .then(function (d) { return (d && d.ok) ? (d.users_count || 0) : -1; });
  }

  function restoreOnce(users, machines) {
    var csrf = grabCsrf();
    if (!csrf) return Promise.reject(0);
    return fetch('/api/restore', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf, 'Accept': 'application/json' },
      body: JSON.stringify({ users: users, machines: machines })
    }).then(function (r) { if (!r.ok) throw 0; return r.json(); });
  }

  function maybeRestore() {
    if (role() !== 'admin') return;
    grabCsrf();
    var users = loadJson(USERS_KEY, null);
    if (!users || !users.length) { saveUsersSnapshot(); return; }
    usersCount().then(function (n) {
      // Database intact (more than the bootstrapped admin): snapshot refresh only.
      if (n > 1) { saveUsersSnapshot(); return; }
      // Database wiped: re-seed the accounts + remembered machines, up to 6 tries.
      var machines = loadJson(MACH_KEY, []);
      var tries = 0;
      var attempt = function () {
        tries++;
        restoreOnce(users, machines)
          .then(function () { saveUsersSnapshot(); })
          .catch(function () { if (tries < 6) setTimeout(attempt, 1500 * tries); });
      };
      attempt();
    }).catch(function () { /* server unreachable: retried on the next page */ });
  }

  maybeRestore();
})();
