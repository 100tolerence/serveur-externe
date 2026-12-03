/* Sentinel — page utilisateurs : dates relatives, modale mot de passe, confirmations. */
(function () {
  var fmt = new Intl.DateTimeFormat('fr-FR', {
    day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit'
  });

  /* dates de création */
  document.querySelectorAll('.cell-date[data-epoch]').forEach(function (el) {
    var epoch = parseFloat(el.dataset.epoch);
    if (epoch > 0) el.textContent = fmt.format(new Date(epoch * 1000));
    else el.textContent = '—';
  });

  /* affichage mot de passe */
  document.querySelectorAll('.pw-toggle[data-pw-target]').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var input = document.getElementById(btn.dataset.pwTarget);
      if (!input) return;
      input.type = input.type === 'password' ? 'text' : 'password';
      btn.classList.toggle('on', input.type === 'text');
    });
  });

  /* confirmation de suppression */
  document.querySelectorAll('form[data-confirm]').forEach(function (form) {
    form.addEventListener('submit', function (ev) {
      if (!window.confirm(form.dataset.confirm)) ev.preventDefault();
    });
  });

  /* modale mot de passe */
  var modal = document.getElementById('modal-pw');
  var modalUser = document.getElementById('modal-pw-user');
  var modalName = document.getElementById('modal-pw-name');
  var modalInput = document.getElementById('pw-modal');

  function openModal(username) {
    if (!modal) return;
    modalUser.value = username;
    modalName.textContent = username;
    modalInput.value = '';
    modal.classList.remove('hidden');
    setTimeout(function () { modalInput.focus(); }, 60);
  }
  function closeModal() {
    if (!modal) return;
    modal.classList.add('hidden');
  }

  document.querySelectorAll('.act-pw').forEach(function (btn) {
    btn.addEventListener('click', function () { openModal(btn.dataset.user); });
  });
  document.getElementById('modal-pw-close') &&
    document.getElementById('modal-pw-close').addEventListener('click', closeModal);
  document.getElementById('modal-pw-cancel') &&
    document.getElementById('modal-pw-cancel').addEventListener('click', closeModal);
  modal && modal.addEventListener('click', function (ev) {
    if (ev.target === modal) closeModal();
  });
  document.addEventListener('keydown', function (ev) {
    if (ev.key === 'Escape') closeModal();
  });

  /* fermeture automatique des toasts */
  document.querySelectorAll('[data-toast]').forEach(function (toast) {
    setTimeout(function () { toast.remove(); }, 4200);
  });
})();
