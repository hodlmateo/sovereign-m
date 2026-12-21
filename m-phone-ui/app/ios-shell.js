/* msco-267: iOS-style shell for the M web phone app (top bar, bottom tabs, Scanner + Status views,
   model picker hint). Talks only to this app's own server (same origin). Uses textContent only (XSS-safe). */
(function () {
  'use strict';
  var $ = function (s) { return document.querySelector(s); };
  var $$ = function (s) { return Array.prototype.slice.call(document.querySelectorAll(s)); };
  var POST_H = { 'Content-Type': 'application/json', 'X-M-App': '1' };
  var current = 'chat';

  function getJSON(path) {
    return fetch(path, { credentials: 'same-origin' }).then(function (r) {
      if (r.status === 401) { location.href = '/login'; }
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) throw new Error(j.error || ('HTTP ' + r.status));
        return j;
      });
    });
  }
  function postJSON(path, body) {
    return fetch(path, { method: 'POST', headers: POST_H, credentials: 'same-origin', body: JSON.stringify(body) })
      .then(function (r) {
        if (r.status === 401) { location.href = '/login'; }
        return r.json().catch(function () { return {}; }).then(function (j) {
          if (!r.ok) throw new Error(j.error || ('HTTP ' + r.status));
          return j;
        });
      });
  }
  function el(tag, cls, text) {
    var e = document.createElement(tag);
    if (cls) e.className = cls;
    if (text != null) e.textContent = String(text);
    return e;
  }
  function clickIf(sel) { var b = $(sel); if (b) b.click(); }

  // ---------- tabs ----------
  function setTabs(name) {
    $$('#tabbar .tab').forEach(function (b) {
      var on = b.dataset.tab === name;
      b.classList.toggle('on', on);
      if (on) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
    });
  }
  function closeSheetIfOpen() {
    var sh = $('#sheet');
    if (sh && !sh.hidden) { $('#sheetBg').hidden = true; sh.hidden = true; }
  }
  function showChat() {
    current = 'chat';
    $('#tabView').hidden = true;
    $$('#tabView .tv').forEach(function (v) { v.hidden = true; });
    document.body.classList.remove('tab-open');
    closeSheetIfOpen();
    setTabs('chat');
  }
  function showView(name) {
    current = name;
    closeSheetIfOpen();
    $('#tabView').hidden = false;
    $('#viewScanner').hidden = name !== 'scanner';
    $('#viewStatus').hidden = name !== 'status';
    document.body.classList.add('tab-open');
    setTabs(name);
    if (name === 'status') loadStatusView();
  }
  function openSheetPanelNamed(panel, tab) {
    showChat();
    var bg = $('#sheetBg'), sh = $('#sheet'), sm = $('#sheetMain');
    if (!bg || !sh || !sm) return;
    bg.hidden = false; sh.hidden = false;
    sm.hidden = !!panel;
    $$('#sheet .panel').forEach(function (p) { p.hidden = p.dataset.name !== panel; });

    setTabs(tab);
    current = tab;
  }
  function go(tab) {
    if (tab === 'chat') return showChat();
    if (tab === 'scanner' || tab === 'status') return showView(tab);
    if (tab === 'approvals') {
      showChat();
      clickIf('#avBtn');                                          // open the control sheet first
      clickIf('#sheet .rows button[data-panel="approvals"]');   // then the real approvals panel (loads it)
      setTabs('approvals'); current = 'approvals';
      return;
    }
    if (tab === 'more') {
      showChat();
      clickIf('#avBtn');   // opens the existing control sheet (More)
      setTabs('more'); current = 'more';
      return;
    }
  }
  $$('#tabbar .tab').forEach(function (b) { b.addEventListener('click', function () { go(b.dataset.tab); }); });

  // When the sheet closes, the tab bar goes back to showing Chat (unless a tab view is open).
  var sheet = $('#sheet');
  if (sheet && window.MutationObserver) {
    new MutationObserver(function () {
      if (sheet.hidden && (current === 'approvals' || current === 'more') && $('#tabView').hidden) { current = 'chat'; setTabs('chat'); }
    }).observe(sheet, { attributes: true, attributeFilter: ['hidden'] });
  }

  // ---------- top bar ----------
  // ---------- msco-269: Top-left < M Bots Switcher drawer (textContent only) ----------
  var M_BOTS = [
    { id: 'chief', name: 'M Systems · Chief of Staff', abbr: 'M', desc: 'Central router · M-layer & orchestration', isDefault: true },
    { id: 'ops', name: 'Ops', abbr: 'OP', desc: 'Rig health, timers & diagnostics' },
    { id: 'checker', name: 'Checker', abbr: 'CK', desc: 'Independent PASS/FAIL audit' },
    { id: 'misc', name: 'Misc', abbr: 'MI', desc: 'General tasks & quick helpers' },
    { id: 'email', name: 'Email', abbr: 'EM', desc: 'Inbox triage & drafted replies' },
    { id: 'trading', name: 'Trading Desk', abbr: 'TD', desc: 'Paper/live strategy & risk gates' },
    { id: 'studio', name: 'Studio', abbr: 'ST', desc: 'Videos, reels & creative assets' },
    { id: 'brand', name: 'Brand Desk', abbr: 'BD', desc: 'Positioning, copy & socials' },
    { id: 'legal', name: 'Legal & Compliance', abbr: 'LG', desc: 'Contracts, filings & risk checks' },
    { id: 'career', name: 'Career Scout', abbr: 'CS', desc: 'Job matching & resume updates' },
    { id: 'privacy', name: 'Privacy Scout', abbr: 'PS', desc: 'Data broker opt-outs & security' },
    { id: 'institute', name: 'Institute Bot', abbr: 'IN', desc: 'Institute curriculum & lessons' },
    { id: 'gdog', name: 'G Dog', abbr: 'GD', desc: 'Robot dog & hardware control' }
  ];
  function getActiveBotId() {
    try { return localStorage.getItem('m_active_bot') || 'chief'; } catch (e) { return 'chief'; }
  }
  function findBot(id) {
    for (var i = 0; i < M_BOTS.length; i++) if (M_BOTS[i].id === id) return M_BOTS[i];
    return M_BOTS[0];
  }
  function applyActiveBot(id) {
    var bot = findBot(id);
    try { localStorage.setItem('m_active_bot', bot.id); } catch (e) { /* private mode */ }
    window.M_ACTIVE_BOT = bot;
    var title = $('#tbTitle');
    if (title) title.textContent = bot.isDefault ? 'Sovereign M' : bot.name;
    var bar = $('#activeBotBar'), lbl = $('#activeBotLabel');
    if (bar && lbl) {
      bar.hidden = !!bot.isDefault;
      lbl.textContent = 'Bot: ' + bot.name;
    }
    var rst = $('#botsReset');
    if (rst) rst.hidden = !!bot.isDefault;
    renderBotsList();
  }
  function renderBotsList() {
    var list = $('#botsList');
    if (!list) return;
    var cur = (window.M_ACTIVE_BOT && window.M_ACTIVE_BOT.id) || getActiveBotId();
    list.textContent = '';
    M_BOTS.forEach(function (b) {
      var active = b.id === cur;
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'bot-item' + (active ? ' active' : '');
      btn.setAttribute('data-bot', b.id);
      btn.setAttribute('role', 'listitem');
      var dot = el('span', 'bot-dot', b.abbr);
      var info = el('span', 'bot-info');
      info.appendChild(el('span', 'bot-name', b.name));
      info.appendChild(el('span', 'bot-desc', b.desc));
      btn.appendChild(dot);
      btn.appendChild(info);
      if (active) btn.appendChild(el('span', 'bot-pill', 'Active'));
      btn.onclick = function () {
        applyActiveBot(b.id);
        closeBotsDrawer();
        showChat();
      };
      list.appendChild(btn);
    });
  }
  function openBotsDrawer() {
    var bg = $('#botsBg'), dr = $('#botsDrawer');
    if (!bg || !dr) return;
    var host = window.location.hostname;
    var fleetLink = $('#botsOpenFleet'), cityLink = $('#botsOpenCity');
    if (fleetLink) fleetLink.href = 'https://' + host + ':8468/';
    if (cityLink) cityLink.href = 'https://' + host + ':8463/#city';
    renderBotsList();
    bg.hidden = false;
    dr.hidden = false;
  }
  function closeBotsDrawer() {
    var bg = $('#botsBg'), dr = $('#botsDrawer');
    if (bg) bg.hidden = true;
    if (dr) dr.hidden = true;
  }
  var tbBack = $('#tbBack'); if (tbBack) tbBack.onclick = function () { openBotsDrawer(); };
  var botsBg = $('#botsBg'); if (botsBg) botsBg.onclick = closeBotsDrawer;
  var botsClose = $('#botsClose'); if (botsClose) botsClose.onclick = closeBotsDrawer;
  var botsReset = $('#botsReset'); if (botsReset) botsReset.onclick = function () { applyActiveBot('chief'); closeBotsDrawer(); showChat(); };
  var barReset = $('#activeBotReset'); if (barReset) barReset.onclick = function () { applyActiveBot('chief'); };
  applyActiveBot(getActiveBotId());
  var tbSide = $('#tbSide'); if (tbSide) tbSide.onclick = function () { showChat(); clickIf('#avBtn'); setTabs('more'); current = 'more'; };
  var tbNew = $('#tbNew'); if (tbNew) tbNew.onclick = function () { showChat(); clickIf('#newChatSheet'); };

  // ---------- approvals badge on the tab (real count from /api/status) ----------
  function refreshBadge() {
    return getJSON('api/status').then(function (j) {
      var n = j.pending_approvals || 0, b = $('#tabApBadge');
      if (b) { b.textContent = String(n); b.hidden = n <= 0; }
    }).catch(function () { /* badge stays hidden */ });
  }

  // ---------- model picker hint ----------
  function updateHint() {
    var sel = $('#modelPick'), h = $('#routeHint');
    if (!sel || !h) return;
    h.textContent = sel.value === 'auto' || !sel.value
      ? 'Auto picks the best local model for each message.'
      : 'Manual: every message uses ' + sel.value + ' until you switch back to Auto.';
  }
  document.addEventListener('m:routechange', updateHint);
  setTimeout(updateHint, 800);
  setTimeout(updateHint, 2500);

  // ---------- Status view (GET /api/status, /api/models, /api/rigstatus) ----------
  function fillList(ul, items, emptyText) {
    ul.textContent = '';
    if (!items.length) { ul.appendChild(el('li', 'soon-note', emptyText)); return; }
    items.forEach(function (t) { ul.appendChild(el('li', '', t)); });
  }
  function rigLines(j) {
    var lines = [];
    Object.keys(j || {}).forEach(function (k) {
      var v = j[k];
      if (v == null) return;
      if (typeof v === 'object') {
        if (typeof v.reply === 'string') lines.push(v.reply);
        return;
      }
      lines.push(k + ': ' + String(v));
    });
    return lines.join('\n') || 'No rig metrics reported.';
  }
  function loadStatusView() {
    $('#stSummary').textContent = 'Loading\u2026';
    getJSON('api/status').then(function (j) {
      $('#stSummary').textContent = (j.label || 'Unknown') + ' \u00b7 pending approvals: ' + (j.pending_approvals || 0) +
        (j.ts ? ' \u00b7 checked ' + j.ts : '');
      fillList($('#stFailed'), j.failed_units || [], j.systemd_note ? 'Could not read units: ' + j.systemd_note : 'None failed');
    }).catch(function (e) { $('#stSummary').textContent = 'Status not reachable: ' + e.message; });
    getJSON('api/models').then(function (j) {
      fillList($('#stModels'), (j.models || []).map(function (m) {
        return m.name + (m.params ? ' (' + m.params + (m.quant ? ', ' + m.quant : '') + ')' : '') + (m.vision ? ' \u00b7 sees photos' : '');
      }), 'No chat models reported.');
    }).catch(function (e) { fillList($('#stModels'), [], 'Models not reachable: ' + e.message); });
    getJSON('api/rigstatus').then(function (j) { $('#stRig').textContent = rigLines(j); })
      .catch(function () { $('#stRig').textContent = 'Rig status not reachable right now.'; });
  }
  var stR = $('#stRefresh'); if (stR) stR.onclick = loadStatusView;

  // ---------- Scanner view (POST /api/security/qr_inspect) ----------
  function renderScan(j) {
    var box = $('#scanResult');
    box.textContent = '';
    box.hidden = false;
    var v = String(j.verdict || 'UNKNOWN');
    box.appendChild(el('div', 'verdict v-' + v.toLowerCase(), v));
    if (j.final_url) box.appendChild(el('div', 'small', 'Final URL: ' + j.final_url));
    if (j.redirects && j.redirects.length) box.appendChild(el('div', 'small', 'Redirects: ' + j.redirects.join(' \u2192 ')));
    if (j.sandbox_summary) box.appendChild(el('div', 'small', j.sandbox_summary));
    if (j.reasons && j.reasons.length) {
      var ul = el('ul', 'plain');
      j.reasons.forEach(function (r) { ul.appendChild(el('li', '', r)); });
      box.appendChild(ul);
    }
    if (j.web_flags && j.web_flags.length) {
      box.appendChild(el('h4', '', 'Web flags'));
      var uf = el('ul', 'plain');
      j.web_flags.forEach(function (f) { uf.appendChild(el('li', '', (f.source || '') + ': ' + (f.snippet || '') + (f.url ? ' (' + f.url + ')' : ''))); });
      box.appendChild(uf);
    }
  }
  function inspect(payload, source) {
    payload = String(payload || '').trim();
    if (!payload) { $('#scanNote').textContent = 'Paste a QR text or link first.'; return; }
    $('#scanNote').textContent = 'Checking on the rig\u2026';
    $('#scanResult').hidden = true;
    postJSON('api/security/qr_inspect', { payload: payload, source: source || 'm-web-scanner' })
      .then(function (j) { $('#scanNote').textContent = ''; renderScan(j); })
      .catch(function (e) { $('#scanNote').textContent = 'Scanner not available: ' + e.message; });
  }
  var scanGo = $('#scanGo'); if (scanGo) scanGo.onclick = function () { inspect($('#scanText').value, 'm-web-scanner-paste'); };
  var scanPhoto = $('#scanPhoto');
  if (scanPhoto) scanPhoto.onclick = function () { $('#scanFile').click(); };
  var scanFile = $('#scanFile');
  if (scanFile) scanFile.onchange = function () {
    var f = scanFile.files && scanFile.files[0];
    if (!f) return;
    if (!('BarcodeDetector' in window)) {
      $('#scanNote').textContent = 'This browser cannot decode QR photos (iPhone Safari has no built-in QR reader for web pages). Scan the code with the iPhone Camera app, then paste the link here.';
      scanFile.value = '';
      return;
    }
    var url = URL.createObjectURL(f);
    var img = new Image();
    img.onload = function () {
      new window.BarcodeDetector({ formats: ['qr_code'] }).detect(img).then(function (codes) {
        URL.revokeObjectURL(url);
        if (!codes.length) { $('#scanNote').textContent = 'No QR code found in that photo.'; return; }
        $('#scanText').value = codes[0].rawValue || '';
        inspect(codes[0].rawValue, 'm-web-scanner-photo');
      }).catch(function (e) { URL.revokeObjectURL(url); $('#scanNote').textContent = 'Could not read that photo: ' + (e.message || e.name); });
    };
    img.onerror = function () { URL.revokeObjectURL(url); $('#scanNote').textContent = 'Could not open that photo.'; };
    img.src = url;
    scanFile.value = '';
  };
  if (!('BarcodeDetector' in window) && $('#scanNote')) {
    $('#scanNote').textContent = 'QR photo decoding is not available in this browser. Scan with the iPhone Camera app and paste the link below.';
  }

  refreshBadge();
  setInterval(function () { if (!document.hidden) refreshBadge(); }, 60000);
})();
