/* M phone avatar app - login page script (r4). Same-origin only. The password is sent once, in a JSON body, and is never stored. */
(function () {
  'use strict';
  var form = document.getElementById('lgForm'), pass = document.getElementById('lgPass'),
      msg = document.getElementById('lgMsg'), go = document.getElementById('lgGo');
  function say(t) { msg.textContent = t; }
  form.addEventListener('submit', function (e) {
    e.preventDefault();
    if (!pass.value) { say('Type your password.'); return; }
    go.disabled = true; say('Checking\u2026');
    fetch('/api/login', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-M-App': '1' },
      body: JSON.stringify({ password: pass.value })
    }).then(function (r) {
      return r.json().catch(function () { return {}; }).then(function (j) { return { status: r.status, j: j }; });
    }).then(function (o) {
      pass.value = '';
      if (o.status === 200) { say('Signed in.'); location.replace('/'); return; }
      if (o.status === 401) say('That password is not right.');
      else if (o.status === 429) say('Too many tries. Wait a few minutes, then try again.');
      else if (o.status === 503) say('The password is not set up on the rig yet.');
      else say('Could not sign in (HTTP ' + o.status + ').');
      go.disabled = false; pass.focus();
    }).catch(function () { pass.value = ''; say('Could not reach the rig.'); go.disabled = false; });
  });
})();

