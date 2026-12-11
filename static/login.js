/* Sentinel — login page: password visibility toggle, shake on bad credentials.
   (moved from the inline template script: strict CSP, no inline JS anywhere). */
(function () {
  'use strict';
  var btn = document.getElementById('pw-toggle');
  var pw = document.getElementById('pw');
  if (btn && pw) {
    btn.addEventListener('click', function () {
      pw.type = pw.type === 'password' ? 'text' : 'password';
      btn.classList.toggle('on', pw.type === 'text');
    });
  }
  var card = document.querySelector('.auth-card');
  if (card && card.dataset.shake) card.classList.add('shake');
})();
