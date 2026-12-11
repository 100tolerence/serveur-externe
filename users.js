/* Sentinel — Users page: dates, password modal, permissions modal, confirmations.
   Also keeps a snapshot of the accounts (localStorage) used to restore
   everything automatically after a Render restart. */
(function () {
  var fmt = new Intl.DateTimeFormat('en-GB', {
    day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit'
  });

  document.querySelectorAll('.cell-date[data-epoch]').forEach(function (el) {
    var epoch = parseFloat(el.dataset.epoch);
    el.textContent = epoch > 0 ? fmt.format(new Date(epoch * 1000)) : '—';
  });

  document.querySelectorAll('.pw-toggle[data-pw-target]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var input = document.getElementById(btn.dataset.pwTarget);
      if (!input) return;
      input.type = input.type === 'password' ? 'text' : 'password';
      btn.classList.toggle('on', input.type === 'text');
    });
  });

  /* ---- account snapshot (persistence without external service) ---- */
  var USERS_KEY = 'sentinel.users.v1';
  async function saveUsersSnapshot() {
    try {
      var r = await fetch('/api/users', { cache: 'no-store', headers: { 'Accept': 'application/json' } });
      if (!r.ok) return;
      var data = await r.json();
      if (data && data.ok && Array.isArray(data.users)) {
        localStorage.setItem(USERS_KEY, JSON.stringify(data.users));
      }
    } catch (e) { /* ignore */ }
  }
  saveUsersSnapshot();

  /* ---- confirm before deleting an account (styled popup) ---- */
  document.querySelectorAll('form[data-confirm]').forEach(function (form) {
    form.addEventListener('submit', function (ev) {
      ev.preventDefault();
      var msg = form.dataset.confirm || 'Are you sure?';
      if (window.appConfirm) {
        window.appConfirm({
          title: 'Delete account',
          message: msg,
          confirmText: 'Delete'
        }).then(function (ok) { if (ok) form.submit(); });
      } else if (window.confirm(msg)) {
        form.submit();
      }
    });
  });

  /* ---- password modal ---- */
  var modal = document.getElementById('modal-pw');
  var modalUser = document.getElementById('modal-pw-user');
  var modalName = document.getElementById('modal-pw-name');
  var modalInput = document.getElementById('pw-modal');

  function openPwModal(username) {
    modalUser.value = username;
    modalName.textContent = username;
    modalInput.value = '';
    modal.classList.remove('hidden');
    setTimeout(function () { modalInput.focus(); }, 30);
  }
  function closePwModal() { modal.classList.add('hidden'); }

  document.querySelectorAll('.act-pw').forEach(function (btn) {
    btn.addEventListener('click', function () { openPwModal(btn.dataset.user); });
  });
  document.getElementById('modal-pw-close').addEventListener('click', closePwModal);
  document.getElementById('modal-pw-cancel').addEventListener('click', closePwModal);

  /* ---- permissions modal ---- */
  var pmodal = document.getElementById('modal-perms');
  var pmodalUser = document.getElementById('modal-perms-user');
  var pmodalName = document.getElementById('modal-perms-name');

  function openPermsModal(username, perms) {
    pmodalUser.value = username;
    pmodalName.textContent = username;
    perms = perms || {};
    var cats = perms.cats || [];
    pmodal.querySelectorAll('input[name="cats"]').forEach(function (cb) {
      cb.checked = cats.indexOf(cb.value) !== -1;
    });
    pmodal.querySelector('input[name="proc_actions"]').checked = !!perms.proc_actions;
    pmodal.querySelector('input[name="delete_machine"]').checked = !!perms.delete_machine;
    pmodal.classList.remove('hidden');
  }
  function closePermsModal() { pmodal.classList.add('hidden'); }

  document.querySelectorAll('.act-perms').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var perms = {};
      try { perms = JSON.parse(btn.dataset.perms || '{}'); } catch (e) { perms = {}; }
      openPermsModal(btn.dataset.user, perms);
    });
  });
  document.getElementById('modal-perms-close').addEventListener('click', closePermsModal);
  document.getElementById('modal-perms-cancel').addEventListener('click', closePermsModal);

  function bindModalBackdrop(el, closeFn) {
    if (!el) return;
    el.addEventListener('click', function (ev) { if (ev.target === el) closeFn(); });
  }
  bindModalBackdrop(modal, closePwModal);
  bindModalBackdrop(pmodal, closePermsModal);
  document.addEventListener('keydown', function (ev) {
    if (ev.key === 'Escape') { closePwModal(); closePermsModal(); }
  });

  /* ---- toasts ---- */
  document.querySelectorAll('[data-toast]').forEach(function (toast) {
    setTimeout(function () { toast.remove(); }, 4500);
  });
})();
