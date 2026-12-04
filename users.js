/* Sentinel — Users page: dates, password modal, permissions editor,
   custom confirm popups. */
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

  /* Confirm popups on destructive forms (no native window.confirm). */
  document.querySelectorAll('form[data-confirm-message]').forEach(function (form) {
    form.addEventListener('submit', function (ev) {
      ev.preventDefault();
      window.uiConfirm({
        title: form.dataset.confirmTitle || 'Confirm',
        message: form.dataset.confirmMessage || '',
        ok: 'Delete',
        icon: 'trash'
      }).then(function (ok) {
        if (ok) form.submit();
      });
    });
  });

  /* ---------- password modal ---------- */
  var modal = document.getElementById('modal-pw');
  var modalUser = document.getElementById('modal-pw-user');
  var modalName = document.getElementById('modal-pw-name');
  var modalInput = document.getElementById('pw-modal');
  if (!modal) return;

  function openModal(username) {
    modalUser.value = username;
    modalName.textContent = username;
    modalInput.value = '';
    modal.classList.remove('hidden');
    setTimeout(function () { modalInput.focus(); }, 30);
  }
  function closeModal() { modal.classList.add('hidden'); }

  document.querySelectorAll('.act-pw').forEach(function (btn) {
    btn.addEventListener('click', function () { openModal(btn.dataset.user); });
  });
  document.getElementById('modal-pw-close').addEventListener('click', closeModal);
  document.getElementById('modal-pw-cancel').addEventListener('click', closeModal);
  modal.addEventListener('click', function (ev) { if (ev.target === modal) closeModal(); });

  /* ---------- permissions modal ---------- */
  var permsModal = document.getElementById('modal-perms');
  var permsUser = document.getElementById('modal-perms-user');
  var permsName = document.getElementById('modal-perms-name');
  var permsForm = document.getElementById('perms-form');

  function openPerms(username, perms) {
    permsUser.value = username;
    permsName.textContent = username;
    permsForm.querySelectorAll('input[type="checkbox"][data-perm]').forEach(function (cb) {
      cb.checked = !!perms[cb.dataset.perm];
    });
    permsModal.classList.remove('hidden');
  }
  function closePerms() { permsModal.classList.add('hidden'); }

  document.querySelectorAll('.act-perms').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var perms = {};
      try { perms = JSON.parse(btn.dataset.perms || '{}') || {}; } catch (e) { perms = {}; }
      openPerms(btn.dataset.user, perms);
    });
  });
  document.getElementById('modal-perms-close').addEventListener('click', closePerms);
  document.getElementById('modal-perms-cancel').addEventListener('click', closePerms);
  permsModal.addEventListener('click', function (ev) { if (ev.target === permsModal) closePerms(); });
  document.addEventListener('keydown', function (ev) {
    if (ev.key === 'Escape') { closeModal(); closePerms(); }
  });

  permsForm.addEventListener('submit', function (ev) {
    ev.preventDefault();
    var username = permsUser.value;
    var perms = {};
    permsForm.querySelectorAll('input[type="checkbox"][data-perm]').forEach(function (cb) {
      if (cb.checked) perms[cb.dataset.perm] = true;
    });
    var csrf = document.querySelector('#modal-pw input[name="csrf"]');
    fetch('/api/users/' + encodeURIComponent(username) + '/permissions', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': csrf ? csrf.value : '' },
      body: JSON.stringify({ perms: perms })
    }).then(function (r) {
      if (r.status === 401) { window.location.href = '/login'; return null; }
      return r.json();
    }).then(function (data) {
      if (!data) return;
      if (!data.ok) throw new Error(data.error || 'HTTP error');
      var btn = document.querySelector('.act-perms[data-user="' + username.replace(/"/g, '\\"') + '"]');
      if (btn) btn.dataset.perms = JSON.stringify(perms);
      closePerms();
      window.uiToast('Permissions of "' + username + '" saved.', 'ok');
    }).catch(function (e) {
      window.uiToast('Save failed: ' + e.message, 'bad');
    });
  });

  document.querySelectorAll('[data-toast]').forEach(function (toast) {
    setTimeout(function () { toast.remove(); }, 4500);
  });
})();
