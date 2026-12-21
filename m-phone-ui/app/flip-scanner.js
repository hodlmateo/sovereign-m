/* msco-274: Phone-Camera Flip Scanner inside the Scanner tab of the M web phone app.
   Live rear camera -> Snap & Scan (1-3 angles) -> POST api/flip/scan (local vision + live eBay sold comps)
   -> AR-style HUD verdict + optional spoken verdict via api/speak. Same origin only.
   Builds DOM with createElement + textContent only (safe DOM APIs). Stops the camera when hidden. */
(function () {
  'use strict';
  var $ = function (s) { return document.querySelector(s); };
  var pane = $('#flipPane'), qrPane = $('#qrPane');
  if (!pane || !qrPane) return;
  var ANGLES = ['front', 'back', 'detail'];
  var MAX_SIDE = 1024, JPEG_Q = 0.82;
  var mode = 'qr', stream = null, camStarting = false, camFailed = false, busy = false;
  var angle = 'front', frames = {}, lastSpoken = '', audio = null, audioUrl = null, speakOn = true;
  var video = $('#flipVideo'), vf = $('#flipVf');

  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = String(text);
    return e;
  }
  function money(v) {
    if (typeof v !== 'number' || !isFinite(v)) return '\u2014';
    return '$' + v.toFixed(2);
  }
  function note(t) { $('#flipNote').textContent = t || ''; }
  function safeEbay(u) {
    return typeof u === 'string' && /^https:\/\/www\.ebay\.com\/(itm\/\d{6,20}|sch\/i\.html\?)/.test(u);
  }
  function link(href, text, cls) {
    var a = el('a', cls || 'flip-link', text);
    a.href = href; a.target = '_blank'; a.rel = 'noopener noreferrer';
    return a;
  }

  // ---------- camera ----------
  function stopCamera() {
    if (stream) {
      try { stream.getTracks().forEach(function (t) { t.stop(); }); } catch (e) { /* ignore */ }
      stream = null;
    }
    if (video.srcObject) video.srcObject = null;
  }
  function cameraWanted() {
    var vs = $('#viewScanner');
    return mode === 'flip' && vs && !vs.hidden && !$('#tabView').hidden && !document.hidden;
  }
  function showFallback(on, msg) {
    $('#flipFallback').hidden = !on;
    $('#flipNoVid').hidden = !on;
    if (msg) note(msg);
  }
  function startCamera() {
    if (stream || camStarting || !cameraWanted()) return;
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      camFailed = true;
      showFallback(true, 'Live camera needs the https address. Use Choose / Take Photo.');
      return;
    }
    camStarting = true;
    navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: 'environment' } }, audio: false }).then(function (s) {
      camStarting = false;
      if (!cameraWanted()) { s.getTracks().forEach(function (t) { t.stop(); }); return; }
      stream = s; camFailed = false;
      video.srcObject = s;
      var p = video.play(); if (p && p.catch) p.catch(function () { /* autoplay guard */ });
      showFallback(false);
      s.getVideoTracks().forEach(function (t) {
        t.addEventListener('ended', function () { if (stream === s) { stream = null; if (cameraWanted()) showFallback(true, 'Camera stopped. Use Choose / Take Photo.'); } });
      });
    }).catch(function (e) {
      camStarting = false; camFailed = true;
      showFallback(true, 'Camera not available (' + ((e && e.name) || 'error') + '). Use Choose / Take Photo.');
    });
  }
  function syncCamera() { if (cameraWanted()) startCamera(); else stopCamera(); }

  // ---------- mode switch ----------
  function setMode(m) {
    mode = m === 'flip' ? 'flip' : 'qr';
    var flip = mode === 'flip';
    pane.hidden = !flip;
    qrPane.hidden = flip;
    [['#scanModeQr', !flip], ['#scanModeFlip', flip]].forEach(function (pair) {
      var b = $(pair[0]);
      b.classList.toggle('on', pair[1]);
      b.setAttribute('aria-selected', pair[1] ? 'true' : 'false');
    });
    syncCamera();
  }
  $('#scanModeQr').addEventListener('click', function () { setMode('qr'); });
  $('#scanModeFlip').addEventListener('click', function () { setMode('flip'); });

  // Stop the camera whenever the Scanner tab is hidden or the page goes to the background.
  if (window.MutationObserver) {
    var mo = new MutationObserver(syncCamera);
    mo.observe($('#viewScanner'), { attributes: true, attributeFilter: ['hidden'] });
    mo.observe($('#tabView'), { attributes: true, attributeFilter: ['hidden'] });
  }
  document.addEventListener('visibilitychange', syncCamera);
  window.addEventListener('pagehide', stopCamera);

  // ---------- angles ----------
  function setAngle(a) {
    angle = a;
    Array.prototype.forEach.call(document.querySelectorAll('.flip-angle'), function (b) {
      var on = b.dataset.angle === a;
      b.classList.toggle('on', on);
      b.setAttribute('aria-pressed', on ? 'true' : 'false');
    });
  }
  function refreshChecks() {
    Array.prototype.forEach.call(document.querySelectorAll('.flip-angle'), function (b) {
      var c = b.querySelector('.flip-chk');
      if (c) c.hidden = !frames[b.dataset.angle];
      b.classList.toggle('done', !!frames[b.dataset.angle]);
    });
  }
  Array.prototype.forEach.call(document.querySelectorAll('.flip-angle'), function (b) {
    b.addEventListener('click', function () { setAngle(b.dataset.angle); });
  });
  function showStill(dataUrl) {
    var img = $('#flipStill');
    if (dataUrl) { img.src = dataUrl; img.hidden = false; } else { img.removeAttribute('src'); img.hidden = true; }
  }
  $('#flipClear').addEventListener('click', function () {
    frames = {}; refreshChecks(); showStill(null); resetHud(); note('Cleared. Snap a new item.');
  });

  // ---------- capture ----------
  function canvasToJpeg(src, w, h) {
    var scale = Math.min(1, MAX_SIDE / Math.max(w, h));
    var c = document.createElement('canvas');
    c.width = Math.max(1, Math.round(w * scale)); c.height = Math.max(1, Math.round(h * scale));
    c.getContext('2d').drawImage(src, 0, 0, c.width, c.height);
    var out = c.toDataURL('image/jpeg', JPEG_Q);
    c.width = 0; c.height = 0;
    return out;
  }
  function captureVideo() {
    if (!stream || !video.videoWidth) return null;
    return canvasToJpeg(video, video.videoWidth, video.videoHeight);
  }
  function fileToJpeg(file) {
    return new Promise(function (resolve, reject) {
      var url = URL.createObjectURL(file);
      var img = new Image();
      img.onload = function () {
        try { var d = canvasToJpeg(img, img.naturalWidth, img.naturalHeight); URL.revokeObjectURL(url); resolve(d); }
        catch (e) { URL.revokeObjectURL(url); reject(e); }
      };
      img.onerror = function () { URL.revokeObjectURL(url); reject(new Error('could not open that photo')); };
      img.src = url;
    });
  }
  function nextAngle() {
    for (var i = 0; i < ANGLES.length; i++) if (!frames[ANGLES[i]]) return ANGLES[i];
    return null;
  }

  $('#flipSnap').addEventListener('click', function () {
    if (busy) return;
    var shot = captureVideo();
    if (shot) {
      frames[angle] = shot; refreshChecks(); showStill(shot);
      var nx = nextAngle();
      if (nx) setAngle(nx);
      scan();
      return;
    }
    if (Object.keys(frames).length && (camFailed || !stream)) { scan(); return; }
    if (camFailed || !stream) { $('#flipFile').click(); return; }
    note('Camera is still starting. Try again in a second.');
  });
  $('#flipPick').addEventListener('click', function () { $('#flipFile').click(); });
  $('#flipFile').addEventListener('change', function () {
    var f = this.files && this.files[0];
    this.value = '';
    if (!f || busy) return;
    fileToJpeg(f).then(function (d) {
      frames[angle] = d; refreshChecks(); showStill(d);
      var nx = nextAngle(); if (nx) setAngle(nx);
      scan();
    }).catch(function (e) { note('Could not use that photo: ' + (e.message || e)); });
  });

  // ---------- scan ----------
  function scan() {
    var list = ANGLES.filter(function (a) { return frames[a]; }).map(function (a) { return { angle: a, data_url: frames[a] }; });
    if (!list.length) { note('Snap a photo first.'); return; }
    var body = { frames: list, fetch_comps: true };
    var ask = $('#flipAsk').value.trim();
    if (ask !== '') {
      var n = Number(ask);
      if (!isFinite(n) || n < 0) { note('Asking price must be a number 0 or more.'); return; }
      body.asking_price = n;
    }
    busy = true;
    $('#flipBusy').hidden = false;
    $('#flipSnap').disabled = true;
    note('Scanning ' + list.length + ' photo' + (list.length === 1 ? '' : 's') + ' on the rig\u2026');
    fetch('api/flip/scan', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-M-App': '1' }, body: JSON.stringify(body) })
      .then(function (r) {
        if (r.status === 401) { location.href = '/login'; }
        return r.json().catch(function () { return {}; }).then(function (j) {
          if (!r.ok) throw new Error(j.error || ('HTTP ' + r.status));
          return j;
        });
      })
      .then(function (j) { render(j); })
      .catch(function (e) { note('Scan failed: ' + (e.message || e)); })
      .then(function () { busy = false; $('#flipBusy').hidden = true; $('#flipSnap').disabled = false; });
  }

  // ---------- render ----------
  function resetHud() {
    vf.dataset.verdict = 'idle';
    $('#flipItem').textContent = 'Point at an item, then Snap & Scan';
    ['#flipTAsking', '#flipTOrig', '#flipTCond', '#flipTResale'].forEach(function (s) { $(s).textContent = '\u2014'; });
    var v = $('#flipVerdict'); v.textContent = 'READY'; v.dataset.v = 'idle';
    $('#flipProfit').textContent = 'Est. Net Profit: \u2014';
    $('#flipReplay').hidden = true;
    lastSpoken = '';
    var b = $('#flipDetailsBody');
    while (b.firstChild) b.removeChild(b.firstChild);
    b.appendChild(el('p', 'soon-note small', 'Snap an item to see authenticity signals, condition notes and real eBay sold comps.'));
    $('#flipDetails').open = false;
  }
  function section(title, items, emptyText) {
    var wrap = el('div', 'flip-sec');
    wrap.appendChild(el('h4', null, title));
    if (items && items.length) {
      var ul = el('ul', 'flip-list');
      items.forEach(function (t) { ul.appendChild(el('li', null, t)); });
      wrap.appendChild(ul);
    } else {
      wrap.appendChild(el('p', 'soon-note small', emptyText));
    }
    return wrap;
  }
  function render(j) {
    var verdict = (j.verdict === 'BUY' || j.verdict === 'PASS' || j.verdict === 'CHECK') ? j.verdict : 'CHECK';
    vf.dataset.verdict = verdict.toLowerCase();
    var name = j.item_name || (j.vision_status === 'ok' ? 'Unidentified item' : 'Vision unavailable');
    var sub = [j.brand, j.era_or_model].filter(function (x) { return x; }).join(' \u00b7 ');
    $('#flipItem').textContent = sub ? name + ' \u2014 ' + sub : name;
    $('#flipTAsking').textContent = money(j.asking_price);
    // ORIGINAL tile: the rig does not look up original retail prices, so show the vision model's
    // authenticity read (visible markings) instead of inventing a number.
    var au = j.authenticity || {};
    // ORIGINAL tile: no original-retail lookup exists, so show the era/model the vision model read (never a made-up price).
    $('#flipTOrig').textContent = j.era_or_model || '\u2014';
    var co = j.condition || {};
    $('#flipTCond').textContent = (typeof co.score === 'number') ? co.score + '/100' : '\u2014';
    $('#flipTResale').textContent = money(j.est_resale);
    var vp = $('#flipVerdict'); vp.textContent = verdict; vp.dataset.v = verdict.toLowerCase();
    $('#flipProfit').textContent = 'Est. Net Profit: ' + (typeof j.est_net_profit === 'number' ? money(j.est_net_profit) : '\u2014');
    if (j.asking_source === 'tag' && typeof j.asking_price === 'number' && $('#flipAsk').value.trim() === '') {
      $('#flipAsk').value = String(j.asking_price);
    }
    var angles = Object.keys(frames).length;
    var msg = 'Scanned ' + angles + ' angle' + (angles === 1 ? '' : 's') + '.';
    if (j.asking_source === 'tag') msg += ' Asking price read from the tag.';
    if (j.comps_status === 'unavailable') msg += ' Live eBay sold comps unavailable right now.';
    else if (j.comps_status === 'no_matches') msg += ' No eBay sold comps matched.';
    if (angles < 3) msg += ' Add another angle and Snap & Scan again for a better read.';
    note(msg);

    var b = $('#flipDetailsBody');
    while (b.firstChild) b.removeChild(b.firstChild);
    b.appendChild(section('Authenticity signals' + (typeof au.score === 'number' ? ' (' + au.score + '/100)' : ''), au.signals, 'No authenticity signals reported.'));
    b.appendChild(section('Condition' + (typeof co.score === 'number' ? ' (' + co.score + '/100)' : ''), co.notes, 'No condition notes reported.'));
    var miss = (j.missing_angles || []).map(function (a) { return 'Add a ' + a + ' photo'; });
    if (miss.length) b.appendChild(section('Missing angles', miss, ''));
    var cs = el('div', 'flip-sec');
    var comps = Array.isArray(j.comps) ? j.comps : [];
    cs.appendChild(el('h4', null, 'eBay sold comps' + (comps.length ? ' (' + comps.length + ')' : '')));
    if (comps.length) {
      var ul = el('ul', 'flip-comps');
      comps.forEach(function (c) {
        if (!c || !safeEbay(c.url) || c.url.indexOf('/itm/') < 0) return;
        var li = el('li', 'flip-comp');
        li.appendChild(link(c.url, c.title || 'Sold listing', 'flip-link flip-comp-title'));
        li.appendChild(el('span', 'flip-comp-price', money(c.price)));
        ul.appendChild(li);
      });
      cs.appendChild(ul);
      var st = el('p', 'flip-stats small');
      st.textContent = 'Low ' + money(j.low) + ' \u00b7 Median ' + money(j.median) + ' \u00b7 High ' + money(j.high) +
        ' \u00b7 Est. fees ' + money(j.est_fees) + ' (13.25%)';
      cs.appendChild(st);
    } else {
      cs.appendChild(el('p', 'soon-note small', j.comps_status === 'no_matches' ? 'No sold comps matched this item.' : 'Live sold comps unavailable. No prices were estimated.'));
    }
    if (safeEbay(j.ebay_search_url)) cs.appendChild(link(j.ebay_search_url, 'Open eBay Sold Comps', 'btn flip-ebay'));
    b.appendChild(cs);
    $('#flipDetails').open = true;

    lastSpoken = typeof j.spoken_summary === 'string' ? j.spoken_summary : '';
    $('#flipReplay').hidden = !lastSpoken;
    if (speakOn && lastSpoken) speak(lastSpoken);
  }

  // ---------- speech ----------
  function stopAudio() {
    if (audio) { try { audio.pause(); } catch (e) { /* ignore */ } audio = null; }
    if (audioUrl) { URL.revokeObjectURL(audioUrl); audioUrl = null; }
  }
  function speak(text) {
    stopAudio();
    fetch('api/speak', { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json', 'X-M-App': '1' }, body: JSON.stringify({ text: text }) })
      .then(function (r) { if (!r.ok) throw new Error('voice HTTP ' + r.status); return r.blob(); })
      .then(function (blob) {
        audioUrl = URL.createObjectURL(blob);
        audio = new Audio(audioUrl);
        var p = audio.play();
        if (p && p.catch) p.catch(function () { note($('#flipNote').textContent + ' (Tap Replay to hear the verdict.)'); });
      })
      .catch(function () { /* voice is optional */ });
  }
  $('#flipSpeak').addEventListener('click', function () {
    speakOn = !speakOn;
    this.classList.toggle('on', speakOn);
    this.setAttribute('aria-pressed', speakOn ? 'true' : 'false');
    this.textContent = speakOn ? '\ud83d\udd0a Speak verdict: ON' : '\ud83d\udd07 Speak verdict: OFF';
    if (!speakOn) stopAudio();
  });
  $('#flipReplay').addEventListener('click', function () { if (lastSpoken) speak(lastSpoken); });

  window.MFlipScanner = { stopCamera: stopCamera, setMode: setMode, render: render };
})();
