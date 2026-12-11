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
