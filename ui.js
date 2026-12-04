/* Sentinel — shared UI helpers: real confirm popup (replaces window.confirm),
   copy-to-clipboard feedback, and small toasts. Vanilla JS, no dependency. */
(function () {
  var ICONS = {
    alert: '<svg class="ic" aria-hidden="true"><use href="#i-alert"/></svg>',
    trash: '<svg class="ic" aria-hidden="true"><use href="#i-trash"/></svg>'
  };

  var box = null;          // { backdrop, title, msg, ok, cancel, iconEl }
  var pending = null;      // { resolve, actionHandler }

  function ensureModal() {
    if (box) return box;
    var backdrop = document.createElement('div');
    backdrop.className = 'modal-backdrop hidden confirm-backdrop';
    backdrop.setAttribute('role', 'dialog');
    backdrop.setAttribute('aria-modal', 'true');
    backdrop.innerHTML =
      '<div class="modal modal-confirm">' +
      '  <div class="modal-head">' +
      '    <h3 class="confirm-title">Confirm</h3>' +
      '    <button type="button" class="icon-btn confirm-close" aria-label="Close">' +
      '      <svg class="ic" aria-hidden="true"><use href="#i-x"/></svg>' +
      '    </button>' +
      '  </div>' +
      '  <div class="modal-body confirm-body">' +
      '    <div class="confirm-line"><span class="confirm-ico">' + ICONS.alert + '</span>' +
      '      <p class="confirm-msg"></p></div>' +
      '    <div class="modal-actions">' +
      '      <button type="button" class="btn confirm-cancel">Cancel</button>' +
      '      <button type="button" class="btn btn-danger confirm-ok">Confirm</button>' +
      '    </div>' +
      '  </div>' +
      '</div>';
    document.body.appendChild(backdrop);

    box = {
      backdrop: backdrop,
      title: backdrop.querySelector('.confirm-title'),
      msg: backdrop.querySelector('.confirm-msg'),
      ok: backdrop.querySelector('.confirm-ok'),
      cancel: backdrop.querySelector('.confirm-cancel'),
      close: backdrop.querySelector('.confirm-close'),
      ico: backdrop.querySelector('.confirm-ico'),
      okLabel: null
    };

    function settle(value) {
      if (!pending) return;
      var resolve = pending.resolve;
      pending = null;
      hide();
      resolve(value);
    }

    box.ok.addEventListener('click', function () { settle(true); });
    box.cancel.addEventListener('click', function () { settle(false); });
    box.close.addEventListener('click', function () { settle(false); });
    backdrop.addEventListener('mousedown', function (ev) { if (ev.target === backdrop) settle(false); });
    document.addEventListener('keydown', function (ev) {
      if (!pending) return;
      if (ev.key === 'Escape') { ev.preventDefault(); settle(false); }
      else if (ev.key === 'Enter') { ev.preventDefault(); settle(true); }
    });
    return box;
  }

  function show() { ensureModal().backdrop.classList.remove('hidden'); }
  function hide() { ensureModal().backdrop.classList.add('hidden'); }

  /* uiConfirm({ title, message, ok, danger, icon }) -> Promise<boolean> */
  window.uiConfirm = function (opts) {
    opts = opts || {};
    var b = ensureModal();
    if (pending) return Promise.resolve(false);   // one popup at a time
    b.title.textContent = opts.title || 'Confirm';
    b.msg.textContent = opts.message || '';
    b.ok.textContent = opts.ok || 'Confirm';
    b.ok.classList.toggle('btn-danger', opts.danger !== false);
    b.ok.classList.toggle('btn-primary', opts.danger === false);
    var icon = opts.icon === 'trash' ? ICONS.trash : ICONS.alert;
    b.ico.innerHTML = icon;
    show();
    setTimeout(function () { b.ok.focus(); }, 20);
    return new Promise(function (resolve) { pending = { resolve: resolve }; });
  };

  /* Small toast, used for non blocking feedback. */
  window.uiToast = function (message, kind) {
    var t = document.createElement('div');
    t.className = 'toast ' + (kind === 'bad' ? 'toast-bad' : 'toast-ok');
    t.setAttribute('role', 'status');
    t.textContent = message;
    document.body.appendChild(t);
    setTimeout(function () { t.remove(); }, 4000);
  };

  /* Clipboard with visual feedback on the triggering button. */
  window.uiCopy = function (text, btn) {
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
  };

  function fallbackCopy(text) {
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.cssText = 'position:fixed;top:-9999px;opacity:0;';
    document.body.appendChild(ta);
    ta.select();
    try { document.execCommand('copy'); } catch (e) { /* clipboard-less browser */ }
    ta.remove();
  }
})();
