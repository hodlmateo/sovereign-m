/* M phone avatar app - staged v1 r9 (2026-12-16). Talks only to its own server (same origin); other rig pages open in new tabs. */
(function () {
  'use strict';
  var $ = function (s) { return document.querySelector(s); };
  var $$ = function (s) { return Array.prototype.slice.call(document.querySelectorAll(s)); };
  var POST_H = { 'Content-Type': 'application/json', 'X-M-App': '1' };
  function lsGet(k, d) { try { var v = localStorage.getItem(k); return v === null ? d : v; } catch (e) { return d; } }
  function lsSet(k, v) { try { localStorage.setItem(k, v); } catch (e) { /* private mode */ } }
  var S = {
    models: [], favorites: [], model: lsGet('mp.model', ''), chatId: lsGet('mp.chat', ''), busy: false, last: null,
    attach: null, face: lsGet('mp.face', 'teal-keeper'), name: lsGet('mp.name', 'M'),
    // msco-267: 'auto' = smart route (default); any installed chat model = manual override
    route: lsGet('mp.route', 'auto') || 'auto', lastRoute: null
  };
  function isPc() { return window.matchMedia('(min-width: 900px)').matches; }

  function toast(t) {
    var el = $('#toast'); el.textContent = t; el.hidden = false;
    clearTimeout(toast.h); toast.h = setTimeout(function () { el.hidden = true; }, 3500);
  }
  function api(path, body) {
    var opt = body === undefined ? {} : { method: 'POST', headers: POST_H, body: JSON.stringify(body) };
    return fetch(path, opt).then(function (r) {
      if (r.status === 401) { location.href = '/login'; }     // r4: signed out or session ended
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) throw new Error(j.error || ('HTTP ' + r.status));
        return j;
      });
    });
  }
  function statsText(s) {
    if (!s) return '';
    var p = [];
    if (s.tok_s != null) p.push(s.tok_s + ' tokens/s');
    if (s.ttft_ms != null) p.push('first word ' + (s.ttft_ms / 1000).toFixed(1) + 's');
    if (s.tokens) p.push(s.tokens + ' tokens');
    return p.join(' \u00b7 ');
  }
  function memText(s) {
    if (!s || s.memory_notes == null) return '';
    return 'used memory: ' + s.memory_notes + (s.memory_notes === 1 ? ' note' : ' notes');
  }
  function setAvatarState(st) { $$('m-avatar.live').forEach(function (a) { a.setAttribute('state', st); }); }
  function routeLabel() {
    if (S.route === 'auto') return 'Auto' + (S.lastRoute && S.lastRoute.model ? ' \u2192 ' + S.lastRoute.model : '');
    return S.route;
  }
  function idle() {
    $('#status').textContent = S.busy ? 'Thinking\u2026' :
      ('Ready \u00b7 ' + routeLabel() + (S.last ? ' \u00b7 ' + statsText(S.last) : ''));
    var t = S.last ? statsText(S.last) : 'No replies yet';
    $('#statsPc').textContent = t; $('#statsSheet').textContent = t;
  }
  function applyIdentity() {
    $$('m-avatar.live').forEach(function (a) { a.setAttribute('face', S.face); });
    $('#pname').textContent = S.name; document.title = S.name;   // r8: the main screen shows no name, only the face
    $$('#faceGrid button').forEach(function (b) { b.classList.toggle('on', b.dataset.face === S.face); });
  }
  function buildFaces() {
    var g = $('#faceGrid'); g.textContent = '';
    (window.MAvatar ? window.MAvatar.faces() : []).forEach(function (f) {
      var b = document.createElement('button'), a = document.createElement('m-avatar'), l = document.createElement('span');
      b.type = 'button'; b.dataset.face = f.id; a.setAttribute('face', f.id); l.textContent = f.label;
      b.appendChild(a); b.appendChild(l);
      b.onclick = function () { S.face = f.id; lsSet('mp.face', f.id); applyIdentity(); };
      g.appendChild(b);
    });
  }

  // ---------- models ----------
  function loadModels() {
    return api('api/models').then(function (j) {
      S.models = j.models || [];
      S.favorites = j.favorites || [];
      if (!S.models.some(function (m) { return m.name === S.model; })) S.model = j.default || (S.models[0] ? S.models[0].name : '');
      if (S.route !== 'auto' && !S.models.some(function (m) { return m.name === S.route; })) S.route = 'auto';
      renderModels(); idle();
    }).catch(function (e) { $('#status').textContent = 'Models not reachable: ' + e.message; });
  }
  function renderModels() {
    $$('select.model').forEach(function (sel) {
      sel.textContent = '';
      // msco-267: Auto (Smart Route) first, then every installed chat model the server lists
      sel.appendChild(new Option('Auto (Smart Route)', 'auto'));
      S.models.forEach(function (m) {
        sel.appendChild(new Option(m.name + (m.params ? ' (' + m.params + ')' : '') + (m.vision ? ' \u00b7 sees photos' : ''), m.name));
      });
      sel.value = S.route;
      sel.onchange = function () {
        S.route = sel.value || 'auto'; lsSet('mp.route', S.route);
        if (S.route !== 'auto') { S.model = S.route; lsSet('mp.model', S.model); }
        renderModels(); idle();
        document.dispatchEvent(new CustomEvent('m:routechange'));
      };
    });
  }
  function modelInfo() { return S.models.filter(function (m) { return m.name === S.model; })[0] || null; }

  // ---------- rig ----------
  function loadRig() {
    return api('api/rigstatus').then(function (j) {
      var lines = [];
      // r2: only the heat line(s) and the services line(s)
      ['heat_status', 'services_status'].forEach(function (k) { var v = j[k]; if (v && typeof v === 'object' && typeof v.reply === 'string') lines.push(v.reply); });
      var t = lines.join('\n') || 'No rig status yet';
      $('#rigPc').textContent = t; $('#rigSheet').textContent = t;
    }).catch(function () {
      $('#rigPc').textContent = 'Rig status not reachable right now.'; $('#rigSheet').textContent = 'Rig status not reachable right now.';
    });
  }

  // ---------- chats ----------
  function fmtTime(t) {
    try { return new Date(t * 1000).toLocaleString([], { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' }); } catch (e) { return ''; }
  }
  function loadChats() {
    return api('api/chats').then(function (j) {
      ['#chatListPc', '#chatListSheet'].forEach(function (sel) {
        var ul = $(sel); ul.textContent = '';
        if (!j.chats.length) { var e = document.createElement('li'); e.className = 'soon-note'; e.textContent = 'No chats yet'; ul.appendChild(e); }
        j.chats.forEach(function (c) {
          var li = document.createElement('li'), b = document.createElement('button'), sm = document.createElement('small');
          b.type = 'button'; b.textContent = c.title; sm.textContent = c.model + ' \u00b7 ' + fmtTime(c.updated);
          b.appendChild(sm); if (c.id === S.chatId) b.className = 'on';
          b.onclick = function () { openChat(c.id); closeSheet(); };
          li.appendChild(b); ul.appendChild(li);
        });
      });
    }).catch(function () { /* list stays as it was */ });
  }
  function scrollDown() { var m = $('#msgs'); m.scrollTop = m.scrollHeight; }
  function clearMsgs() { $('#msgs').textContent = ''; document.body.classList.remove('has-msgs'); }
  // msco-267: model + routing reason badge, e.g. "qwen4:35b-a3b \u00b7 deep code"
  function badgeText(stats, route) {
    var r = (stats && stats.route) || route;
    if (r && r.badge) return r.badge;
    if (stats && stats.model) return stats.model;
    return '';
  }
  function setBadge(d, text) {
    var b = d.querySelector('.route-badge');
    if (!b) { b = document.createElement('span'); b.className = 'route-badge'; d.insertBefore(b, d.querySelector('.stats-line')); }
    b.textContent = text || ''; b.hidden = !text;
  }
  function addMsg(role, text, stats, attachName) {
    var d = document.createElement('div'); d.className = 'msg ' + role;
    var t = document.createElement('span'); t.className = 'tx'; t.textContent = text; d.appendChild(t);
    if (attachName) { var a = document.createElement('span'); a.className = 'st'; a.textContent = 'Attached: ' + attachName; d.appendChild(a); }
    if (role === 'assistant') { var rb = document.createElement('span'); rb.className = 'route-badge'; rb.textContent = badgeText(stats); rb.hidden = !rb.textContent; d.appendChild(rb); }
    var s = document.createElement('span'); s.className = 'st stats-line'; s.textContent = statsText(stats); s.hidden = !stats; d.appendChild(s);
    var mm = document.createElement('span'); mm.className = 'st mem-line'; mm.textContent = memText(stats); mm.hidden = !memText(stats); d.appendChild(mm);
    if (stats) d.dataset.done = '1';
    if (role === 'assistant') {     // r9: read this reply out loud with the rig's voice
      var say = document.createElement('button'); say.type = 'button'; say.className = 'say'; say.textContent = '\ud83d\udd0a';
      say.setAttribute('aria-label', 'Read this reply out loud'); say.hidden = !stats || !text; d.appendChild(say);
      d.appendChild(feedbackBox(!stats || !text));   // r10: thumbs up / down
    }
    $('#msgs').appendChild(d); document.body.classList.add('has-msgs'); scrollDown();
    return d;
  }
  function openChat(id) {
    return api('api/chats/' + id).then(function (c) {
      S.chatId = c.id; lsSet('mp.chat', c.id); clearMsgs();
      c.messages.forEach(function (m) { addMsg(m.role, m.role === 'user' ? (m.shown || '(photo)') : m.content, m.stats, m.attach); });
      var withStats = c.messages.filter(function (m) { return m.stats; });
      S.last = withStats.length ? withStats[withStats.length - 1].stats : null;
      if (c.model && S.models.some(function (m) { return m.name === c.model; })) { S.model = c.model; renderModels(); }
      idle(); loadChats();
    }).catch(function () { S.chatId = ''; lsSet('mp.chat', ''); clearMsgs(); idle(); });
  }
  function newChat() { S.chatId = ''; lsSet('mp.chat', ''); S.last = null; clearMsgs(); idle(); loadChats(); closeSheet(); }

  // ---------- attachments (+) ----------
  function clearAttach() { S.attach = null; $('#attachChip').hidden = true; $('#fileIn').value = ''; $('#camIn').value = ''; }
  function showChip() { $('#attachName').textContent = '\ud83d\udcce ' + S.attach.name; $('#attachChip').hidden = false; }
  function onFile(f) {
    $('#plusMenu').hidden = true;
    if (!f) return;
    var rd = new FileReader();
    if (f.type.indexOf('image/') === 0) {
      if (f.size > 8 * 1024 * 1024) { toast('That photo is too big (8 MB max).'); return; }
      rd.onload = function () {
        var s = String(rd.result);
        S.attach = { kind: 'image', name: f.name || 'photo', data: s.slice(s.indexOf(',') + 1) }; showChip();
        if (S.route !== 'auto') { var mi = S.models.filter(function (m) { return m.name === S.route; })[0]; if (!mi || !mi.vision) toast('Tip: switch Model to Auto so M picks qwen2.5vl:7b to see the photo.'); }
      };
      rd.readAsDataURL(f);
    } else if (f.size <= 100000) {
      rd.onload = function () { S.attach = { kind: 'text', name: f.name || 'file', text: String(rd.result) }; showChip(); };
      rd.readAsText(f);
    } else {
      toast('That file is too big. Text files up to 100 KB for now.');
    }
  }

  // ---------- send + stream ----------
  function autosize() { var q = $('#q'); q.style.height = 'auto'; q.style.height = Math.min(q.scrollHeight, 160) + 'px'; }
  function chatDone() { S.busy = false; setAvatarState('idle'); idle(); loadChats(); }
  // r9: one streaming helper for typed messages and for the voice call. Resolves with M's full reply text.
  function streamChat(text, att, model) {
    S.busy = true; idle(); setAvatarState('thinking');
    addMsg('user', text || '(photo)', null, att ? att.name : null);
    var box = addMsg('assistant', '\u2026', null), tx = box.querySelector('.tx'), st = box.querySelector('.stats-line'), ml = box.querySelector('.mem-line'), got = false, full = '';
    var outText = text;
    if (window.M_ACTIVE_BOT && !window.M_ACTIVE_BOT.isDefault && window.M_ACTIVE_BOT.name) {
      outText = '[M Bot: ' + window.M_ACTIVE_BOT.name + '] ' + (text || '');
    }
    return fetch('api/chat', { method: 'POST', headers: POST_H, body: JSON.stringify({ chat_id: S.chatId || null, model: model, message: outText, attach: att }) })
      .then(function (r) {
        if (r.status === 401) { location.href = '/login'; }
        if (!r.ok) return r.json().catch(function () { return {}; }).then(function (j) { throw new Error(j.error || ('HTTP ' + r.status)); });
        var reader = r.body.getReader(), dec = new TextDecoder(), buf = '';
        function handle(o) {
          if (o.t === 'start') { S.chatId = o.chat_id; lsSet('mp.chat', o.chat_id); if (o.route) { S.lastRoute = { model: o.model, reason: o.route.reason }; setBadge(box, o.route.badge || o.model); } else if (o.model) { setBadge(box, o.model); } }
          else if (o.t === 'tok') { if (!got) { got = true; tx.textContent = ''; setAvatarState('speaking'); } tx.textContent += o.c; full += o.c; scrollDown(); }
          else if (o.t === 'done') { S.last = o.stats; if (o.stats && o.stats.route) { S.lastRoute = { model: o.stats.model, reason: o.stats.route.reason }; setBadge(box, badgeText(o.stats)); } st.textContent = statsText(o.stats); st.hidden = false; ml.textContent = memText(o.stats); ml.hidden = !ml.textContent; box.dataset.done = '1'; box.querySelector('.say').hidden = !full; var fb = box.querySelector('.fb'); if (fb) fb.hidden = !full; }
          else if (o.t === 'error') { throw new Error(o.error); }
        }
        function pump() {
          return reader.read().then(function (res) {
            if (res.done) { if (buf.trim()) handle(JSON.parse(buf)); return; }
            buf += dec.decode(res.value, { stream: true });
            var lines = buf.split('\n'); buf = lines.pop();
            lines.forEach(function (l) { if (l.trim()) handle(JSON.parse(l)); });
            return pump();
          });
        }
        return pump();
      })
      .then(function () { chatDone(); return full; },
        function (e) { if (!got) tx.textContent = ''; st.textContent = 'Problem: ' + e.message; st.hidden = false; box.classList.add('err'); chatDone(); throw e; });
  }
  function send(ev) {
    if (ev) ev.preventDefault();
    if (S.busy) return;
    var text = $('#q').value.trim(), att = S.attach;
    if (!text && !att) return;
    if (S.route !== 'auto' && !S.models.some(function (m) { return m.name === S.route; })) { toast('That model is not on the rig. Pick Auto or another model.'); return; }
    if (att && att.kind === 'image' && S.route !== 'auto') { var mi = S.models.filter(function (m) { return m.name === S.route; })[0]; if (!mi || !mi.vision) { toast('That model cannot see photos. Pick Auto or a model that sees photos, like qwen2.5vl:7b.'); return; } }
    var aloud = lsGet('mp.readAloud', '0') === '1';
    if (aloud) unlockAudio();
    $('#q').value = ''; autosize(); clearAttach();
    streamChat(text, att, S.route || 'auto').then(function (full) { if (aloud && full) speak(full); }, function () { /* shown in the reply bubble */ });
  }

  // ---------- voice pickers (r3): voice list comes from the rig (read-only), picks saved on this device only ----------
  var VOICE_KEYS = { voice: 'mp.voice', speed: 'mp.voiceSpeed', lang: 'mp.voiceLang' };
  function fillSelect(sel, items) {
    sel.textContent = '';
    items.forEach(function (it) { sel.appendChild(new Option(it.label, it.value)); });
  }
  function loadVoice() {
    return api('api/voice').then(function (j) {
      var vp = $('#voicePick'), sp = $('#speedPick'), lp = $('#langPick');
      var voices = (j.voices || []).map(function (v) { return { value: v.key, label: v.label }; });
      if (!voices.length) voices = [{ value: 'default', label: 'M default (rig voice)' }];
      fillSelect(vp, voices);
      if ((j.speeds || []).length) fillSelect(sp, j.speeds.map(function (s) { return { value: s, label: s === '1' ? 'Normal (1x)' : s + 'x' }; }));
      if ((j.languages || []).length) fillSelect(lp, j.languages.map(function (l) { return { value: l.code, label: l.label }; }));
      [[vp, 'voice'], [sp, 'speed'], [lp, 'lang']].forEach(function (pair) {
        var sel = pair[0], saved = lsGet(VOICE_KEYS[pair[1]], '');
        if (saved && Array.prototype.some.call(sel.options, function (o) { return o.value === saved; })) sel.value = saved;
        sel.onchange = function () { lsSet(VOICE_KEYS[pair[1]], sel.value); };
      });
      $('#voiceNote').textContent = j.note || 'Coming soon. Your picks are saved on this device.';
    }).catch(function () { $('#voiceNote').textContent = 'Voice settings not reachable right now.'; });
  }

  // ---------- profile sheet ----------
  function openSheet() { $('#plusMenu').hidden = true; $('#sheetBg').hidden = false; $('#sheet').hidden = false; showPanel(null); }
  function closeSheet() { $('#sheetBg').hidden = true; $('#sheet').hidden = true; }
  function showPanel(name) {
    $('#sheetMain').hidden = !!name;
    $$('#sheet .panel').forEach(function (p) { p.hidden = p.dataset.name !== name; });
    if (name === 'computer') { loadModels(); loadRig(); }
    if (name === 'library') loadChats();
    if (name === 'edit') $('#nameIn').value = S.name;
    if (name === 'voice') loadVoice();
    if (name === 'routines') loadRoutines();
    if (name === 'skills') loadSkills();
    if (name === 'blackboard') loadBlackboard();
  }

  // ---------- wire up ----------
  $('#avBtn').onclick = openSheet;
  $('#sheetBg').onclick = closeSheet;
  $('#sheetClose').onclick = closeSheet;
  $('#logoutBtn').onclick = function () {      // r4: end this session on the rig, then go to the login page
    fetch('api/logout', { method: 'POST', headers: POST_H, body: '{}' }).catch(function () { /* still leave */ }).then(function () { location.href = '/login'; });
  };
  $$('#sheet [data-panel]').forEach(function (b) { b.onclick = function () { showPanel(b.dataset.panel); }; });

  // ---------- msco-269: Blackboard & Agent Watch Control Sheet sub-view (textContent only, no iframe) ----------
  function bbStatusClass(st) {
    st = String(st || 'TODO').toUpperCase();
    if (st === 'DONE') return 'st-done';
    if (st === 'BLOCKED') return 'st-blocked';
    if (st === 'CHECKER') return 'st-checker';
    if (st === 'TESTED') return 'st-tested';
    if (st === 'CLAIMED') return 'st-claimed';
    return 'st-todo';
  }
  function renderBlackboard(data) {
    var pill = $('#bbStatusPill'), ptx = $('#bbStatusText'), meta = $('#bbMeta'), note = $('#bbOfflineNote');
    var tasksEl = $('#bbTasks'), feedEl = $('#bbFeed'), badge = $('#bbBadge');
    var online = !!(data && data.online);
    var tasks = (data && Array.isArray(data.tasks)) ? data.tasks : [];
    var msgs = (data && Array.isArray(data.messages)) ? data.messages : [];
    if (pill) { pill.classList.toggle('online', online); pill.classList.toggle('offline', !online); }
    if (ptx) ptx.textContent = online ? 'Live on :8787' : 'Offline';
    if (badge) { badge.textContent = online ? String(tasks.length || 'Live') : ''; badge.hidden = !online; }
    if (meta) meta.textContent = tasks.length + ' task' + (tasks.length === 1 ? '' : 's') + ' · ' + msgs.length + ' message' + (msgs.length === 1 ? '' : 's');
    if (note) note.hidden = online;

    if (tasksEl) {
      tasksEl.textContent = '';
      if (!tasks.length) {
        var e1 = document.createElement('div'); e1.className = 'bb-empty';
        e1.textContent = online ? 'No tasks queued on the blackboard yet.' : 'No live tasks while watch UI is offline.';
        tasksEl.appendChild(e1);
      } else {
        tasks.forEach(function (t) {
          var card = document.createElement('div'); card.className = 'bb-task';
          var top = document.createElement('div'); top.className = 'bb-task-top';
          var title = document.createElement('span'); title.className = 'bb-task-title';
          title.textContent = (t.id ? ('[' + t.id + '] ') : '') + (t.title || t.goal || t.name || 'Untitled task');
          var stVal = String(t.status || t.state || 'TODO').toUpperCase();
          var st = document.createElement('span'); st.className = 'bb-status ' + bbStatusClass(stVal);
          st.textContent = stVal;
          top.appendChild(title); top.appendChild(st);
          var tm = document.createElement('div'); tm.className = 'bb-task-meta';
          var parts = [];
          var rnd = (t.round != null) ? t.round : t.rounds;
          var maxR = (t.max_rounds != null) ? t.max_rounds : t.cap;
          if (rnd != null) parts.push('Round ' + rnd + (maxR != null ? ('/' + maxR) : ''));
          if (t.owner || t.agent || t.claimed_by) parts.push('Agent: ' + (t.owner || t.agent || t.claimed_by));
          tm.textContent = parts.join(' · ') || 'Structured blackboard task';
          card.appendChild(top); card.appendChild(tm);
          tasksEl.appendChild(card);
        });
      }
    }

    if (feedEl) {
      feedEl.textContent = '';
      if (!msgs.length) {
        var e2 = document.createElement('div'); e2.className = 'bb-empty';
        e2.textContent = online ? 'No agent updates or chitchat messages yet.' : 'Start watch_ui.py on the rig to stream updates here.';
        feedEl.appendChild(e2);
      } else {
        msgs.slice(-40).reverse().forEach(function (m) {
          var kind = String(m.kind || m.type || m.channel || 'update').toLowerCase();
          var isChat = kind === 'chitchat' || kind === 'chat';
          var row = document.createElement('div'); row.className = 'bb-msg' + (isChat ? ' chitchat' : '');
          var hd = document.createElement('div'); hd.className = 'bb-msg-head';
          var left = document.createElement('span');
          var who = document.createElement('span'); who.className = 'bb-msg-who';
          who.textContent = m.sender || m.agent || m.from || 'Agent';
          var tag = document.createElement('span'); tag.className = 'bb-tag';
          tag.textContent = isChat ? 'chitchat' : kind;
          left.appendChild(who); left.appendChild(tag);
          var ts = document.createElement('span');
          ts.textContent = m.ts || m.created_at || m.time || '';
          hd.appendChild(left); hd.appendChild(ts);
          var body = document.createElement('div'); body.className = 'bb-msg-body';
          body.textContent = m.text || m.body || m.message || m.summary || '';
          row.appendChild(hd); row.appendChild(body);
          feedEl.appendChild(row);
        });
      }
    }
  }
  function loadBlackboard() {
    var openFull = $('#bbOpenFull');
    if (openFull) openFull.href = 'http://' + window.location.hostname + ':8787/';
    var ptx = $('#bbStatusText');
    if (ptx) ptx.textContent = 'Refreshing…';
    api('api/blackboard/state').then(function (data) {
      renderBlackboard(data);
    }).catch(function () {
      renderBlackboard({ online: false, tasks: [], messages: [] });
    });
  }
  var bbRefreshBtn = $('#bbRefresh');
  if (bbRefreshBtn) bbRefreshBtn.onclick = loadBlackboard;
  var bbOpenLink = $('#bbOpenFull');
  if (bbOpenLink) bbOpenLink.href = 'http://' + window.location.hostname + ':8787/';

  // r6: M Bots page (m-bots.service, served by tailscale serve on port 8468 of this same tailnet host). New tab only:
  // the M Bots page has no login of its own (only tailnet reachability gates it), so anyone on the tailnet can open it.
  // New tab, no iframe: the phone app CSP has frame-ancestors 'none'.
  var botsLink = document.getElementById('botsLink');
  if (botsLink) botsLink.onclick = function () {
    var w = window.open('https://' + window.location.hostname + ':8468/', '_blank', 'noopener,noreferrer');
    if (w) w.opener = null;
  };
  // r7: Skills panel links. M Rules (m-rules.service, port 8477) and ARTEX (docker container artex-artex-1, port 8787),
  // same tailnet host. New tab only, like M Bots: ARTEX sends CSP frame-ancestors 'self', so no iframe.
  // M Rules has no login of its own; ARTEX has its own login (its /api/* routes answer 401 without it).
  [['skillsRules', '8477'], ['skillsArtex', '8787']].forEach(function (pair) {
    var b = document.getElementById(pair[0]);
    if (b) b.onclick = function () {
      var w = window.open('https://' + window.location.hostname + ':' + pair[1] + '/', '_blank', 'noopener,noreferrer');
      if (w) w.opener = null;
    };
  });
  // r8: links to other pages already on this tailnet host (tailscale serve ports), new tab only, no iframe.
  // Allow-list of ports and hashes: anything else is ignored. 8463 = M Jarvis/City (m-avatar.service), 8464 = M Dash,
  // 8465 = M Gallery, 8469 = M Watch. No host or IP is written here; it comes from window.location.hostname.
  var R8_PORTS = { '8463': ['', '#city', '#tools', '#dog'], '8464': [''], '8465': [''], '8469': [''] };
  function openRigPage(port, hash) {
    var ok = R8_PORTS.hasOwnProperty(port) && R8_PORTS[port].indexOf(hash) >= 0;
    if (!ok) return null;
    var w = window.open('https://' + window.location.hostname + ':' + port + '/' + hash, '_blank', 'noopener,noreferrer');
    if (w) w.opener = null;
    return w;
  }
  $$('#sheet button[data-port]').forEach(function (b) {
    b.onclick = function () { openRigPage(b.getAttribute('data-port'), b.getAttribute('data-hash') || ''); };
  });
  $('#jvCam').onclick = function () { closeSheet(); $('#camIn').click(); };
  $('#jvVoice').onclick = function () { showPanel('voice'); };
  $$('#sheet .back').forEach(function (b) { b.onclick = function () { showPanel(null); }; });
  $('#nameIn').onchange = function () { S.name = $('#nameIn').value.trim().slice(0, 24) || 'M'; lsSet('mp.name', S.name); applyIdentity(); };
  $('#rigRefresh').onclick = loadRig;
  $('#newChatPc').onclick = newChat;
  $('#newChatSheet').onclick = newChat;
  $('#composer').onsubmit = send;
  $('#q').oninput = autosize;
  $('#q').onkeydown = function (e) { if (e.key === 'Enter' && !e.shiftKey && isPc()) send(e); };
  $('#plusBtn').onclick = function () { $('#plusMenu').hidden = !$('#plusMenu').hidden; };
  $('#pickFile').onclick = function () { $('#fileIn').click(); };
  $('#pickCam').onclick = function () { $('#camIn').click(); };
  $('#fileIn').onchange = function () { onFile(this.files[0]); };
  $('#camIn').onchange = function () { onFile(this.files[0]); };
  $('#attachX').onclick = clearAttach;
  // ---------- r9: rig voice. Talk-to-text and read-aloud go through this app's own server to the rig's
  // speech-to-text (faster-whisper) and Piper voices, reached server-side on loopback. Audio never leaves the rig. ----------
  var V = { audio: null, unlocked: false, playing: false, token: 0 };
  function voicePick() { return lsGet('mp.voice', 'lessac'); }
  function voiceRate() { var r = parseFloat(lsGet('mp.voiceSpeed', '1')); return r >= 0.5 && r <= 2 ? r : 1; }
  function silentWav() {     // 0.05 s of silence made here (the page CSP allows blob: audio, not data:)
    var n = 800, b = new ArrayBuffer(44 + n * 2), d = new DataView(b);
    function w(o, s) { for (var i = 0; i < s.length; i++) d.setUint8(o + i, s.charCodeAt(i)); }
    w(0, 'RIFF'); d.setUint32(4, 36 + n * 2, true); w(8, 'WAVE'); w(12, 'fmt '); d.setUint32(16, 16, true); d.setUint16(20, 1, true);
    d.setUint16(22, 1, true); d.setUint32(24, 16000, true); d.setUint32(28, 32000, true); d.setUint16(32, 2, true); d.setUint16(34, 16, true);
    w(36, 'data'); d.setUint32(40, n * 2, true);
    return new Blob([b], { type: 'audio/wav' });
  }
  function unlockAudio() {   // iPhone only lets audio start from a tap, so one shared player is started once inside a tap
    if (!V.audio) { V.audio = new Audio(); V.audio.setAttribute('playsinline', ''); }
    if (V.unlocked) return;
    V.unlocked = true;
    try { V.audio.src = URL.createObjectURL(silentWav()); var p = V.audio.play(); if (p && p.catch) p.catch(function () { V.unlocked = false; }); } catch (e) { V.unlocked = false; }
  }
  function speechChunks(text) {
    var parts = String(text).replace(/[*_#\x60>]/g, '').match(/[^.!?\n]+[.!?]*\s*/g) || [], out = [], cur = '';
    parts.forEach(function (p) { if ((cur + p).length > 280 && cur) { out.push(cur.trim()); cur = ''; } cur += p; });
    if (cur.trim()) out.push(cur.trim());
    return out.filter(function (c) { return /\w/.test(c); }).map(function (c) { return c.slice(0, 1500); });
  }
  function fetchWav(t) {
    return fetch('api/speak', { method: 'POST', headers: POST_H, body: JSON.stringify({ text: t, voice: voicePick() }) }).then(function (r) {
      if (r.status === 401) { location.href = '/login'; }
      if (!r.ok) return r.json().catch(function () { return {}; }).then(function (j) { throw new Error(j.error || ('HTTP ' + r.status)); });
      return r.blob();
    });
  }
  function stopSpeaking() { V.token++; if (V.audio) { try { V.audio.pause(); } catch (e) { /* not playing */ } } V.playing = false; }
  function speak(text) {     // resolves when the reply has been read out loud (or was stopped)
    stopSpeaking(); unlockAudio();
    var my = ++V.token, list = speechChunks(text);
    if (!list.length) return Promise.resolve();
    function play(i, pr) {
      if (my !== V.token) return Promise.resolve();
      return pr.then(function (blob) {
        if (my !== V.token) return;
        var after = i + 1 < list.length ? fetchWav(list[i + 1]) : null;    // fetch the next sentence while this one plays
        if (after) after.catch(function () { /* reported when it is played */ });
        var u = URL.createObjectURL(blob);
        return new Promise(function (res) {
          var a = V.audio;
          a.onended = a.onerror = function () { URL.revokeObjectURL(u); res(); };
          a.src = u; a.defaultPlaybackRate = voiceRate(); a.playbackRate = voiceRate();
          V.playing = true; setAvatarState('speaking');
          var pp = a.play(); if (pp && pp.catch) pp.catch(function (e) { toast('Tap the speaker button to hear M (' + e.name + ').'); res(); });
        }).then(function () { if (after && my === V.token) return play(i + 1, after); });
      });
    }
    return play(0, fetchWav(list[0])).catch(function (e) { toast('Read aloud: ' + e.message); })
      .then(function () { if (my === V.token) { V.playing = false; setAvatarState('idle'); } });
  }

  // ---------- r9: microphone (talk-to-text, tap to start, tap again to stop) ----------
  var REC_TYPES = ['audio/webm;codecs=opus', 'audio/webm', 'audio/mp4', 'audio/ogg;codecs=opus'];
  function recType() {
    if (!window.MediaRecorder) return null;
    for (var i = 0; i < REC_TYPES.length; i++) { try { if (MediaRecorder.isTypeSupported(REC_TYPES[i])) return REC_TYPES[i]; } catch (e) { /* next */ } }
    return '';
  }
  function getMic() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) return Promise.reject(new Error('this page needs the https tailnet address to use the microphone'));
    if (recType() === null) return Promise.reject(new Error('this browser cannot record audio'));
    return navigator.mediaDevices.getUserMedia({ audio: { echoCancellation: true, noiseSuppression: true, autoGainControl: true } });
  }
  function blobToB64(blob) {
    return new Promise(function (res, rej) {
      var r = new FileReader();
      r.onload = function () { var s = String(r.result); res(s.slice(s.indexOf(',') + 1)); };
      r.onerror = function () { rej(new Error('could not read the recording')); };
      r.readAsDataURL(blob);
    });
  }
  function transcribe(blob) {
    if (!blob || !blob.size) return Promise.resolve('');
    if (blob.size > 8 * 1024 * 1024) return Promise.reject(new Error('the recording is too long'));
    return blobToB64(blob).then(function (b) { return api('api/listen', { audio_b64: b, mime: (blob.type || 'audio/webm').split(';')[0] }); })
      .then(function (j) { return String(j.text || '').trim(); });
  }
  function startRec(stream) {
    var t = recType(), rec = t ? new MediaRecorder(stream, { mimeType: t }) : new MediaRecorder(stream), parts = [];
    rec.ondataavailable = function (e) { if (e.data && e.data.size) parts.push(e.data); };
    rec.done = new Promise(function (res) { rec.onstop = function () { res(new Blob(parts, { type: rec.mimeType || t || 'audio/webm' })); }; });
    rec.start(250);
    return rec;
  }
  function stopTracks(stream) { if (stream) stream.getTracks().forEach(function (k) { k.stop(); }); }
  var MIC = null, CALL = null;
  function micOn(on) { var b = $('#micBtn'); b.classList.toggle('rec', on); b.setAttribute('aria-pressed', on ? 'true' : 'false'); }
  function micTap() {
    if (CALL) return;
    unlockAudio();
    if (MIC) {
      var m = MIC; MIC = null; clearTimeout(m.cap); micOn(false);
      if (m.rec.state !== 'inactive') m.rec.stop();
      $('#status').textContent = 'Turning your voice into text on the rig\u2026';
      m.rec.done.then(function (blob) { stopTracks(m.stream); return transcribe(blob); }).then(function (text) {
        if (!text) { toast('I did not catch that. Try again.'); return; }
        var q = $('#q'); q.value = (q.value ? q.value.replace(/\s*$/, ' ') : '') + text; autosize(); q.focus();
      }).catch(function (e) { toast('Talk to text: ' + e.message); }).then(idle);
      return;
    }
    getMic().then(function (stream) {
      MIC = { stream: stream, rec: startRec(stream) }; micOn(true);
      $('#status').textContent = 'Listening\u2026 tap the mic again to stop';
      MIC.cap = setTimeout(function () { if (MIC) micTap(); }, 60000);
    }).catch(function (e) { micOn(false); toast('Microphone not available: ' + (e.message || e.name)); });
  }

  // ---------- r9: voice call (hands-free: listen -> text on the rig -> qwen2.5:14b -> the rig's voice) ----------
  // r9b: a call ends by itself after CALL_MAX_TURNS answered turns or CALL_MAX_MS in total, whichever comes first.
  var CALL_MAX_TURNS = 20;
  var CALL_MAX_MS = 15 * 60 * 1000;
  function callState(t, face) {
    $('#callState').textContent = t; if (face) setAvatarState(face);
    vcMood(t, face);   // msco-267 voice: dance state + interim bubble
  }

  // ---------- msco-267 voice: dancing avatar + live speech-to-text mini chat (phone button) ----------
  // Dance states on #call[data-vstate]: idle | listening | thinking | speaking. Decorations are CSS only;
  // the teal mascot image is untouched. All transcript text is written with textContent.
  var VC_INTERIM = null, VC_RAF = 0, VC_FREQ = null;
  function vcMoodOf(t, face) {
    t = String(t || '');
    if (/^Listening/.test(t)) return 'listening';
    if (/talking/.test(t) || face === 'speaking') return 'speaking';
    if (/thinking|Turning your voice/.test(t) || face === 'thinking') return 'thinking';
    return 'idle';
  }
  function vcMood(t, face) {
    var call = $('#call'); if (!call) return;
    var mood = vcMoodOf(t, face);
    call.setAttribute('data-vstate', mood);
    if (window.MAvatar3D) window.MAvatar3D.setState(mood);
    if (mood === 'listening') vcInterim(/^Listening/.test(t) ? 'Listening…' : t);
    else if (/Turning your voice/.test(t)) vcInterim('Turning your voice into text…');
    else if (VC_INTERIM && mood !== 'thinking') vcDropInterim();
  }
  function vcScroll() { var b = $('#callChatList'); if (b) b.scrollTop = b.scrollHeight; }
  function vcBubble(role, text, interim) {
    var d = document.createElement('div'); d.className = 'vc-msg ' + role + (interim ? ' interim' : '');
    var w = document.createElement('span'); w.className = 'vc-who'; w.textContent = role === 'user' ? 'You' : 'M';
    var x = document.createElement('span'); x.className = 'vc-tx'; x.textContent = text || '';
    d.appendChild(w); d.appendChild(x);
    return d;
  }
  function vcInterim(text) {
    var list = $('#callChatList'); if (!list) return;
    if (!VC_INTERIM || !VC_INTERIM.parentNode) { VC_INTERIM = vcBubble('user', text, true); list.appendChild(VC_INTERIM); }
    else VC_INTERIM.querySelector('.vc-tx').textContent = text;
    vcScroll();
  }
  function vcDropInterim() { if (VC_INTERIM && VC_INTERIM.parentNode) VC_INTERIM.parentNode.removeChild(VC_INTERIM); VC_INTERIM = null; }
  function vcAdd(role, text, badge) {
    var list = $('#callChatList'); if (!list) return null;
    if (role === 'user') vcDropInterim();
    var d = vcBubble(role, text, false);
    if (role === 'assistant') {
      var b = document.createElement('span'); b.className = 'route-badge'; b.textContent = badge || ''; b.hidden = !badge;
      d.appendChild(b);
    }
    list.appendChild(d); vcScroll();
    return d;
  }
  function vcClear() { var list = $('#callChatList'); if (list) list.textContent = ''; VC_INTERIM = null; }
  function vcLastBadge() {   // same badge the main Chat tab shows on this reply
    var bs = $$('#msgs .msg.assistant .route-badge');
    for (var i = bs.length - 1; i >= 0; i--) { var t = (bs[i].textContent || '').trim(); if (t && !bs[i].hidden) return t; }
    return '';
  }
  function vcMeterStart(C) {
    vcMeterStop();
    var call = $('#call'), freq = null, smooth = 0;
    function tick() {
      if (CALL !== C) { VC_RAF = 0; return; }
      var mood = call.getAttribute('data-vstate'), lvl = 0, live = false;
      if (mood === 'listening' && C.an && !C.muted) {
        try {
          lvl = Math.min(1, level(C) * 9); live = true;
          if (!freq || freq.length !== C.an.frequencyBinCount) freq = new Uint8Array(C.an.frequencyBinCount);
          C.an.getByteFrequencyData(freq);
          var n = freq.length, bands = [1, 2, 4, 7, 11, 17, 26, 40];
          for (var b = 0; b < 7; b++) {
            var lo = Math.min(n - 1, bands[b]), hi = Math.max(lo + 1, Math.min(n, bands[b + 1])), sum = 0;
            for (var k = lo; k < hi; k++) sum += freq[k];
            var v = Math.min(1, (sum / (hi - lo)) / 170);
            call.style.setProperty('--b' + (b + 1), (0.15 + v * 0.85).toFixed(3));
          }
        } catch (e) { live = false; }
      } else if (mood === 'speaking') {
        lvl = 0.45 + 0.35 * Math.abs(Math.sin(Date.now() / 150));   // rhythmic beat fallback while M talks
      }
      smooth += (lvl - smooth) * 0.35;
      call.style.setProperty('--lvl', smooth.toFixed(3));
      if (window.MAvatar3D) window.MAvatar3D.setLevel(smooth);
      call.classList.toggle('vc-live', live);
      if (VC_INTERIM && mood === 'listening' && /^Listening/.test($('#callState').textContent)) {
        var tx = VC_INTERIM.querySelector('.vc-tx');
        var want = smooth > 0.16 ? 'Hearing you…' : 'Listening…';
        if (tx.textContent !== want) tx.textContent = want;
      }
      VC_RAF = requestAnimationFrame(tick);
    }
    VC_RAF = requestAnimationFrame(tick);
  }
  function vcMeterStop() { if (VC_RAF) cancelAnimationFrame(VC_RAF); VC_RAF = 0; var c = $('#call'); if (c) c.classList.remove('vc-live'); }
  function callModel() { return S.models.some(function (m) { return m.name === 'qwen2.5:14b'; }) ? 'qwen2.5:14b' : S.model; }
  function level(C) {
    if (!C.an) return 1;
    C.an.getFloatTimeDomainData(C.buf);
    var s = 0; for (var i = 0; i < C.buf.length; i++) s += C.buf[i] * C.buf[i];
    return Math.sqrt(s / C.buf.length);
  }
  function startCall() {
    if (CALL || S.busy) return;
    if (MIC) micTap();
    unlockAudio();
    var C = CALL = { muted: false, stream: null, ctx: null, rec: null, timer: 0, turns: 0, capTimer: 0 };
    C.capTimer = setTimeout(function () { endCallAtCap(C, 'Call ended: 15 minute limit reached. Tap the phone button to call again.'); }, CALL_MAX_MS);
    closeSheet(); $('#call').hidden = false; $('#callHeard').textContent = ''; $('#callSaid').textContent = '';
    vcClear(); $('#call').setAttribute('data-vstate', 'idle'); vcMeterStart(C);   // msco-267 voice
    if (window.MAvatar3D) { window.MAvatar3D.mount($('#callAvatar3d'), { callEl: $('#call') }); window.MAvatar3D.setState('idle'); }
    $('#callMute').textContent = 'Mute'; $('#callMute').setAttribute('aria-pressed', 'false');
    callState('Connecting\u2026', 'idle');
    var AC = window.AudioContext || window.webkitAudioContext;
    if (AC) { try { C.ctx = new AC(); if (C.ctx.resume) C.ctx.resume(); } catch (e) { C.ctx = null; } }
    getMic().then(function (stream) {
      if (CALL !== C) { stopTracks(stream); return; }
      C.stream = stream;
      if (C.ctx) { C.an = C.ctx.createAnalyser(); C.an.fftSize = 1024; C.ctx.createMediaStreamSource(stream).connect(C.an); C.buf = new Float32Array(C.an.fftSize); }
      listenTurn(C);
    }).catch(function (e) { if (CALL === C) callState('Microphone not available: ' + (e.message || e.name)); });
  }
  function listenTurn(C) {
    if (CALL !== C) return;
    if (C.turns >= CALL_MAX_TURNS) { endCallAtCap(C, 'Call ended: 20 turns reached. Tap the phone button to call again.'); return; }
    if (C.muted) { callState('Muted. Tap Unmute to talk.', 'idle'); return; }
    callState('Listening\u2026', 'idle');
    var rec = C.rec = startRec(C.stream), t0 = Date.now(), heardAt = 0, quietSince = 0, floor = 0.01, loud = 0;
    clearInterval(C.timer);
    C.timer = setInterval(function () {
      if (CALL !== C || C.rec !== rec) { clearInterval(C.timer); return; }
      var l = level(C), now = Date.now(), thr = Math.max(0.02, floor * 3);
      if (!heardAt) { if (l > thr) { loud += 50; if (loud >= 150) heardAt = now; } else { loud = 0; floor = floor * 0.95 + l * 0.05; } }
      else if (l > thr) quietSince = 0; else if (!quietSince) quietSince = now;
      var endTurn = heardAt && ((quietSince && now - quietSince > 1200) || now - heardAt > 30000);
      var restart = !heardAt && now - t0 > 15000;
      if (!endTurn && !restart) return;
      clearInterval(C.timer); C.rec = null; rec.stop();
      if (restart) { rec.done.then(function () { listenTurn(C); }); return; }
      callState('Turning your voice into text\u2026', 'thinking');
      rec.done.then(transcribe).then(function (text) {
        if (CALL !== C) return;
        if (!text) return listenTurn(C);
        $('#callHeard').textContent = 'You: ' + text; $('#callSaid').textContent = '';
        vcAdd('user', text);   // msco-267 voice: final speech-to-text bubble
        callState('M is thinking\u2026', 'thinking');
        C.vcReply = vcAdd('assistant', '…', '');
        return streamChat(text, null, callModel()).then(function (reply) {
          if (CALL !== C) return;
          $('#callSaid').textContent = 'M: ' + reply; C.turns++;
          if (C.vcReply) { C.vcReply.querySelector('.vc-tx').textContent = reply || '(no reply)'; var vb = C.vcReply.querySelector('.route-badge'); vb.textContent = vcLastBadge(); vb.hidden = !vb.textContent; vcScroll(); C.vcReply = null; }
          else vcAdd('assistant', reply || '(no reply)', vcLastBadge());   // msco-267 voice
          callState('M is talking\u2026', 'speaking');
          return speak(reply);
        }).then(function () { listenTurn(C); });
      }).catch(function (e) {
        if (CALL === C) {
          if (C.vcReply) { if (C.vcReply.querySelector('.vc-tx').textContent === '…') C.vcReply.querySelector('.vc-tx').textContent = 'Problem: ' + e.message; C.vcReply = null; }   // msco-267 voice
          callState('Problem: ' + e.message + '. Listening again…', 'idle'); setTimeout(function () { listenTurn(C); }, 2000);
        }
      });
    }, 50);
  }
  function endCallAtCap(C, msg) {   // r9b: same clean end as Hang up, then a short message on screen; the face is idle
    if (CALL !== C) return;
    endCall();
    toast(msg);
  }
  function endCall() {
    var C = CALL; if (!C) return; CALL = null;
    clearTimeout(C.capTimer);   // r9b
    clearInterval(C.timer);
    if (C.rec && C.rec.state !== 'inactive') { try { C.rec.stop(); } catch (e) { /* already stopped */ } }
    stopTracks(C.stream);
    if (C.ctx && C.ctx.close) C.ctx.close().catch(function () { /* closed */ });
    stopSpeaking(); vcMeterStop(); if (window.MAvatar3D) window.MAvatar3D.unmount(); vcDropInterim(); $('#call').hidden = true; setAvatarState('idle'); idle();
  }
  function toggleMute() {
    var C = CALL; if (!C) return;
    C.muted = !C.muted;
    $('#callMute').textContent = C.muted ? 'Unmute' : 'Mute'; $('#callMute').setAttribute('aria-pressed', C.muted ? 'true' : 'false');
    if (C.stream) C.stream.getAudioTracks().forEach(function (k) { k.enabled = !C.muted; });
    if (C.muted && C.rec) { clearInterval(C.timer); var r = C.rec; C.rec = null; r.stop(); callState('Muted. Tap Unmute to talk.', 'idle'); }
    else if (!C.muted && !C.rec && !V.playing && $('#callState').textContent.indexOf('Muted') === 0) listenTurn(C);
  }

  // ---------- r9: Routines and Skills screens (read only; the only writes are request notes in M's queue) ----------
  function fmtWhen(t) {
    if (!t) return '\u2014';
    var d = new Date(t * 1000), now = new Date();
    try { return d.toDateString() === now.toDateString() ? d.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' }) : d.toLocaleString([], { weekday: 'short', hour: 'numeric', minute: '2-digit' }); } catch (e) { return ''; }
  }
  function addLi(ul, main, sub) {
    var li = document.createElement('li'), b = document.createElement('b'); b.textContent = main; li.appendChild(b);
    if (sub) { var s = document.createElement('small'); s.textContent = sub; li.appendChild(s); }
    ul.appendChild(li); return li;
  }
  function loadRoutines() {
    return api('api/routines').then(function (j) {
      var timers = j.timers || [], notes = j.notes || [], tb = $('#rtTable tbody'); tb.textContent = '';
      timers.forEach(function (r) {
        var tr = document.createElement('tr');
        [r.name, fmtWhen(r.next), fmtWhen(r.last), r.status].forEach(function (v, i) {
          var td = document.createElement('td'); td.textContent = v; if (i === 3) td.className = 'st-' + String(v).split(' ')[0]; tr.appendChild(td);
        });
        tb.appendChild(tr);
      });
      $('#rtNote').textContent = j.error || (timers.length + ' timers on the rig, read only. Times are shown in this device\u2019s time.');
      var ul = $('#rtNotes'); ul.textContent = '';
      notes.forEach(function (n) { addLi(ul, n.name, n.schedule); });
      if (!notes.length) addLi(ul, 'No routine list file found', '');
      var pick = $('#rtPick'), keep = pick.value; pick.textContent = '';
      timers.map(function (r) { return r.name; }).concat(notes.map(function (n) { return n.name; })).concat(['A new routine']).forEach(function (n) { pick.appendChild(new Option(n, n)); });
      if (keep && Array.prototype.some.call(pick.options, function (o) { return o.value === keep; })) pick.value = keep;
    }).catch(function (e) { $('#rtNote').textContent = 'Routines not reachable right now: ' + e.message; });
  }
  function sendRequest(kind, body, btn, after) {
    btn.disabled = true;
    return api('api/requests/' + kind, body).then(function (j) { toast('Saved in M\u2019s request queue (' + j.file + ').'); after(); })
      .catch(function (e) { toast('Not saved: ' + e.message); }).then(function () { btn.disabled = false; });
  }
  function loadSkills() {
    return api('api/skills').then(function (j) {
      var inst = j.installed || [], miss = j.missing || [], reqs = j.requests || [], ul = $('#skList'); ul.textContent = '';
      inst.forEach(function (s) { addLi(ul, s.name + (s.draft ? ' (draft)' : ''), s.when); });
      $('#skNote').textContent = j.error || (inst.length + ' skills in M\u2019s skills index (read only).');
      var mu = $('#skMiss'); mu.textContent = '';
      miss.forEach(function (m) {
        var li = addLi(mu, m.name + ' \u00b7 ' + m.status, m.why), b = document.createElement('button');
        b.type = 'button'; b.className = 'btn mini'; b.textContent = 'Ask M for this';
        b.onclick = function () { $('#skTitle').value = m.name; $('#skText').value = m.why; $('#skText').focus(); };
        li.appendChild(b);
      });
      if (!miss.length) addLi(mu, 'Nothing is listed as missing', '');
      $('#skMissHead').textContent = j.missing_source ? 'Missing skills (MSCO-189 gap check)' : 'Missing skills';
      var ru = $('#skReqs'); ru.textContent = '';
      reqs.forEach(function (r) { addLi(ru, r.title, r.file); });
      if (!reqs.length) addLi(ru, 'No requests yet', '');
    }).catch(function (e) { $('#skNote').textContent = 'Skills not reachable right now: ' + e.message; });
  }
  $('#rtSend').onclick = function () {
    var t = $('#rtText').value.trim(), which = $('#rtPick').value;
    if (!t) { toast('Say what should change first.'); return; }
    sendRequest('routine', { title: 'Change: ' + which, about: which, note: t }, this, function () { $('#rtText').value = ''; });
  };
  $('#skSend').onclick = function () {
    var t = $('#skTitle').value.trim();
    if (!t) { toast('Give the skill a short name first.'); return; }
    sendRequest('skill', { title: t, note: $('#skText').value.trim() }, this, function () { $('#skTitle').value = ''; $('#skText').value = ''; loadSkills(); });
  };
  var ra = $('#readAloud');
  ra.checked = lsGet('mp.readAloud', '0') === '1';
  ra.onchange = function () { lsSet('mp.readAloud', ra.checked ? '1' : '0'); if (ra.checked) unlockAudio(); };
  $('#micBtn').onclick = micTap;
  // msco-267 voice: mirror M's streaming reply (and its model badge) from the main Chat tab bubble into the mini chat
  if (window.MutationObserver && $('#msgs')) {
    new MutationObserver(function () {
      var C = CALL; if (!C || !C.vcReply || !C.vcReply.parentNode) return;
      var boxes = $$('#msgs .msg.assistant'); if (!boxes.length) return;
      var box = boxes[boxes.length - 1], tx = box.querySelector('.tx'), b = box.querySelector('.route-badge');
      if (tx) C.vcReply.querySelector('.vc-tx').textContent = tx.textContent;
      if (b && b.textContent && !b.hidden) { var vb = C.vcReply.querySelector('.route-badge'); vb.textContent = b.textContent; vb.hidden = false; }
      if (box.classList.contains('err')) { var st = box.querySelector('.stats-line'); if (st && st.textContent) C.vcReply.querySelector('.vc-tx').textContent = st.textContent; }
      vcScroll();
    }).observe($('#msgs'), { childList: true, subtree: true, characterData: true, attributes: true, attributeFilter: ['hidden', 'class'] });
  }
  $('#callBtn').onclick = startCall;
  $('#callEnd').onclick = endCall;
  $('#callMute').onclick = toggleMute;
  $('#msgs').addEventListener('click', function (e) {
    var b = e.target.closest ? e.target.closest('button.say') : null;
    if (!b) return;
    unlockAudio(); speak(b.parentNode.querySelector('.tx').textContent);
  });
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') { closeSheet(); $('#plusMenu').hidden = true; } });


  // ---------- r10: thumbs up / down on each M reply (one JSON line per tap in ~/m_hub/feedback/feedback-YYYYMMDD.jsonl) ----------
  function feedbackBox(hide) {
    var box = document.createElement('span'); box.className = 'fb'; box.hidden = hide;
    [['up', '\ud83d\udc4d', 'Good reply'], ['down', '\ud83d\udc4e', 'Bad reply']].forEach(function (v) {
      var b = document.createElement('button'); b.type = 'button'; b.className = 'fbb'; b.dataset.vote = v[0];
      b.textContent = v[1]; b.setAttribute('aria-label', v[2]); b.setAttribute('aria-pressed', 'false'); box.appendChild(b);
    });
    var more = document.createElement('button'); more.type = 'button'; more.className = 'fbc'; more.textContent = 'Add a comment'; more.hidden = true; box.appendChild(more);
    var msg = document.createElement('span'); msg.className = 'fbm'; msg.setAttribute('role', 'status'); box.appendChild(msg);
    return box;
  }
  function sendFeedback(box, vote, comment) {
    var msg = box.querySelector('.fbm');
    var excerpt = (box.parentNode.querySelector('.tx').textContent || '').slice(0, 200);
    msg.textContent = 'Saving\u2026';
    return api('api/feedback', { vote: vote, chat_id: S.chatId || '', excerpt: excerpt, comment: comment || '' }).then(function () {
      box.dataset.vote = vote;
      Array.prototype.forEach.call(box.querySelectorAll('button.fbb'), function (b) {
        var on = b.dataset.vote === vote; b.classList.toggle('on', on); b.setAttribute('aria-pressed', on ? 'true' : 'false');
      });
      box.querySelector('.fbc').hidden = false;
      msg.textContent = comment ? 'Thanks, comment saved' : 'Thanks';
    }).catch(function (e) { msg.textContent = 'Not saved: ' + e.message; });
  }
  function commentBox(box) {
    if (box.querySelector('.fbform')) return;
    var f = document.createElement('span'); f.className = 'fbform';
    var inp = document.createElement('input'); inp.type = 'text'; inp.maxLength = 500; inp.className = 'fbin';
    inp.placeholder = 'Optional comment'; inp.setAttribute('aria-label', 'Optional comment on this reply');
    var send = document.createElement('button'); send.type = 'button'; send.className = 'fbsend'; send.textContent = 'Send';
    f.appendChild(inp); f.appendChild(send); box.appendChild(f); inp.focus();
    send.onclick = function () {
      var c = inp.value.trim(); if (!c) { inp.focus(); return; }
      send.disabled = true;
      sendFeedback(box, box.dataset.vote, c).then(function () { if (/^Thanks/.test(box.querySelector('.fbm').textContent)) f.remove(); else send.disabled = false; });
    };
  }
  $('#msgs').addEventListener('click', function (e) {
    var t = e.target.closest ? e.target.closest('button.fbb, button.fbc') : null;
    if (!t) return;
    var box = t.closest('.fb');
    if (t.classList.contains('fbc')) { commentBox(box); return; }
    sendFeedback(box, t.dataset.vote, '');
  });

  customElements.whenDefined('m-avatar').then(function () { buildFaces(); applyIdentity(); });
  applyIdentity();
  loadModels().then(function () { if (S.chatId) openChat(S.chatId); loadChats(); });
  if (isPc()) loadRig();
  setInterval(function () { if (isPc() && !document.hidden) loadRig(); }, 60000);
})();


// ---------- Phase 4 (m-screen-v2-1219-r1): Status Pill, Approvals, Tools, Systems, Skills v2, Ask Grok ----------
(function () {
  var $ = function (s) { return document.querySelector(s); };
  var $$ = function (s) { return Array.prototype.slice.call(document.querySelectorAll(s)); };
  var POST_H = { 'Content-Type': 'application/json', 'X-M-App': '1' };

  function apiV2(url, body) {
    var opt = body !== undefined ? { method: 'POST', headers: POST_H, body: JSON.stringify(body) } : {};
    return fetch(url, opt).then(function (r) {
      if (r.status === 401) { location.href = '/login'; throw new Error('Sign in required'); }
      return r.json().catch(function () { return {}; }).then(function (j) {
        if (!r.ok) {
          var err = new Error((j && j.error) || ('HTTP ' + r.status));
          err.status = r.status;
          throw err;
        }
        return j;
      });
    });
  }

  function showToast(msg) {
    var el = $('#toast'); if (!el) return;
    el.textContent = msg; el.hidden = false;
    clearTimeout(el._t); el._t = setTimeout(function () { el.hidden = true; }, 3200);
  }

  // Sync hero name with saved M name
  function syncHeroName() {
    var pn = $('#pname'), hn = $('#heroName');
    if (pn && hn) hn.textContent = pn.textContent || 'M';
  }
  syncHeroName();
  var nameIn = $('#nameIn');
  if (nameIn) nameIn.addEventListener('input', function () { setTimeout(syncHeroName, 20); });

  // Live status pill + avatar badge
  function loadStatusPill() {
    return apiV2('api/status').then(function (j) {
      var pill = $('#statusPill'), txt = $('#statusPillText');
      if (pill && txt) {
        pill.className = 'status-pill pill-' + (j.state || 'healthy');
        txt.textContent = j.label || 'Healthy';
      }
      var n = j.pending_approvals || 0;
      var avB = $('#avBadge'), apB = $('#apBadge');
      if (avB) { avB.textContent = String(n); avB.hidden = n <= 0; }
      if (apB) { apB.textContent = String(n); apB.hidden = n <= 0; }
      return j;
    }).catch(function () {
      var txt = $('#statusPillText');
      if (txt) txt.textContent = 'Offline';
    });
  }

  function openSheetPanel(name) {
    var bg = $('#sheetBg'), sh = $('#sheet'), sm = $('#sheetMain');
    if (!bg || !sh || !sm) return;
    $('#plusMenu').hidden = true;
    bg.hidden = false; sh.hidden = false; sm.hidden = true;
    $$('#sheet .panel').forEach(function (p) { p.hidden = p.dataset.name !== name; });
    if (name === 'approvals') loadApprovals();
    if (name === 'tools') loadTools();
    if (name === 'systems') loadSystems();
    if (name === 'skills') loadSkillsV2();
  }

  var pillBtn = $('#statusPill');
  if (pillBtn) pillBtn.onclick = function () { openSheetPanel('systems'); };

  // Hook panel buttons for v2 panels
  $$('#sheet [data-panel]').forEach(function (b) {
    b.addEventListener('click', function () {
      var p = b.dataset.panel;
      if (p === 'approvals') loadApprovals();
      if (p === 'tools') loadTools();
      if (p === 'systems') loadSystems();
      if (p === 'skills') loadSkillsV2();
    });
  });

  // Self-Fix & Pending Approvals panel
  function loadApprovals() {
    var note = $('#apNote'), list = $('#apList');
    if (!note || !list) return;
    note.textContent = 'Loading approvals\u2026';
    return apiV2('api/approvals').then(function (j) {
      var items = j.items || [];
      note.textContent = items.length
        ? (j.pending_count + ' pending (' + j.pass_count + ' with Checker PASS). Approve is locked until Checker PASS.')
        : 'No staged approval items yet.';
      list.textContent = '';
      items.forEach(function (it) {
        var card = document.createElement('div'); card.className = 'ap-card';
        var head = document.createElement('div'); head.className = 'ap-head';
        var title = document.createElement('span'); title.className = 'ap-title'; title.textContent = it.title;
        var kindB = document.createElement('span'); kindB.className = 'badge badge-kind'; kindB.textContent = it.kind;
        var chkB = document.createElement('span'); chkB.className = 'badge badge-' + it.checker_status; chkB.textContent = 'Checker: ' + it.checker_status.toUpperCase();
        var stB = document.createElement('span'); stB.className = 'badge badge-kind'; stB.textContent = it.status;
        head.appendChild(title); head.appendChild(kindB); head.appendChild(chkB); head.appendChild(stB);
        card.appendChild(head);

        if (it.summary) {
          var sm = document.createElement('div'); sm.className = 'small soon-note'; sm.textContent = it.summary;
          card.appendChild(sm);
        }
        if (it.diff) {
          var det = document.createElement('details'); det.className = 'diff-wrap';
          var sum = document.createElement('summary'); sum.textContent = 'Inspect unified diff';
          var pre = document.createElement('pre'); pre.className = 'diff'; pre.textContent = it.diff;
          det.appendChild(sum); det.appendChild(pre); card.appendChild(det);
        }
        var acts = document.createElement('div'); acts.className = 'ap-actions';
        var bApp = document.createElement('button'); bApp.type = 'button'; bApp.className = 'btn primary mini'; bApp.textContent = 'Approve';
        bApp.disabled = it.checker_status !== 'pass' || it.status === 'approved';
        bApp.onclick = function () { actApproval(it.id, 'approve', bApp); };
        var bUndo = document.createElement('button'); bUndo.type = 'button'; bUndo.className = 'btn mini'; bUndo.textContent = 'Undo';
        bUndo.onclick = function () { actApproval(it.id, 'undo', bUndo); };
        var bRej = document.createElement('button'); bRej.type = 'button'; bRej.className = 'btn danger mini'; bRej.textContent = 'Reject';
        bRej.onclick = function () { actApproval(it.id, 'reject', bRej); };
        acts.appendChild(bApp); acts.appendChild(bUndo); acts.appendChild(bRej);
        card.appendChild(acts);
        list.appendChild(card);
      });
    }).catch(function (e) { note.textContent = 'Could not load approvals: ' + e.message; });
  }

  function actApproval(id, action, btn) {
    btn.disabled = true;
    apiV2('api/approvals/' + encodeURIComponent(id) + '/' + action, { note: 'From M Screen v2' })
      .then(function () { showToast('Approval updated: ' + action); loadApprovals(); loadStatusPill(); })
      .catch(function (e) { showToast(e.message); btn.disabled = false; });
  }
  var apRef = $('#apRefresh'); if (apRef) apRef.onclick = loadApprovals;

  // Tools panel (read vs act badges)
  function loadTools() {
    var note = $('#tlNote'), list = $('#tlList');
    if (!note || !list) return;
    note.textContent = 'Loading tools\u2026';
    return apiV2('api/tools').then(function (j) {
      var tools = j.tools || [];
      note.textContent = j.error || (j.total + ' tools (' + j.read_count + ' read, ' + j.act_count + ' act) from tools/registry.py.');
      list.textContent = '';
      if (!tools.length) {
        var empty = document.createElement('div'); empty.className = 'soon-note small';
        empty.textContent = 'No registered tool calls found yet.'; list.appendChild(empty); return;
      }
      tools.forEach(function (t) {
        var card = document.createElement('div'); card.className = 'tl-card';
        var head = document.createElement('div'); head.className = 'tl-head';
        var nm = document.createElement('span'); nm.className = 'tl-name'; nm.textContent = t.name;
        var b = document.createElement('span'); b.className = 'badge badge-' + t.kind; b.textContent = t.safety || t.kind;
        head.appendChild(nm); head.appendChild(b); card.appendChild(head);
        var d = document.createElement('div'); d.className = 'small soon-note'; d.textContent = t.description || t.source;
        card.appendChild(d); list.appendChild(card);
      });
    }).catch(function (e) { note.textContent = 'Could not load tools: ' + e.message; });
  }

  // Systems & Rig Health panel
  function loadSystems() {
    var box = $('#sysSummary'), fl = $('#sysFailed'), sr = $('#sysRig');
    if (!box || !fl) return;
    box.textContent = 'Checking rig health\u2026';
    return loadStatusPill().then(function (j) {
      if (!j) return;
      box.textContent = j.label + ' (failed units: ' + j.failed_count + ', pending approvals: ' + j.pending_approvals + ')';
      fl.textContent = '';
      var units = j.failed_units || [];
      if (!units.length) {
        var li = document.createElement('li'); li.textContent = 'No failed systemd user units.'; fl.appendChild(li);
      } else {
        units.forEach(function (u) {
          var li = document.createElement('li');
          var b = document.createElement('b'); b.textContent = u; b.style.color = '#fde68a';
          li.appendChild(b); fl.appendChild(li);
        });
      }
      if (sr) {
        var r = j.rig || {};
        sr.textContent = Object.keys(r).length ? JSON.stringify(r, null, 2) : 'Rig metrics live on M Dash (port 8464).';
      }
    });
  }
  var sysRef = $('#sysRefresh'); if (sysRef) sysRef.onclick = loadSystems;

  // Upgraded Skills panel (filter, staged toggle, inspect SKILL.md, stage draft, resolved list)
  var _skillsCache = [];
  var _activeSlug = '';
  function renderSkillList() {
    var ul = $('#skList'); if (!ul) return;
    var q = ($('#skFilter') ? $('#skFilter').value : '').trim().toLowerCase();
    ul.textContent = '';
    _skillsCache.filter(function (s) {
      return !q || s.name.toLowerCase().indexOf(q) >= 0 || (s.when || '').toLowerCase().indexOf(q) >= 0;
    }).forEach(function (s) {
      var li = document.createElement('li');
      var top = document.createElement('div'); top.className = 'sk-row';
      var b = document.createElement('b'); b.textContent = s.name + (s.draft ? ' (draft)' : '');
      var lbl = document.createElement('label'); lbl.className = 'small';
      var chk = document.createElement('input'); chk.type = 'checkbox'; chk.checked = s.enabled !== false;
      chk.onchange = function () {
        apiV2('api/skills/' + encodeURIComponent(s.slug) + '/toggle', { enabled: chk.checked })
          .then(function () { s.enabled = chk.checked; showToast((chk.checked ? 'Enabled ' : 'Disabled ') + s.slug + ' (staged config)'); })
          .catch(function (e) { chk.checked = !chk.checked; showToast(e.message); });
      };
      lbl.appendChild(chk); lbl.appendChild(document.createTextNode(' Enabled'));
      top.appendChild(b); top.appendChild(lbl); li.appendChild(top);
      if (s.when) { var sm = document.createElement('small'); sm.textContent = s.when; li.appendChild(sm); }
      var acts = document.createElement('div'); acts.className = 'sk-acts';
      var insp = document.createElement('button'); insp.type = 'button'; insp.className = 'btn mini'; insp.textContent = 'Inspect / Edit Draft';
      insp.onclick = function () { inspectSkill(s.slug); };
      acts.appendChild(insp); li.appendChild(acts);
      ul.appendChild(li);
    });
  }

  function inspectSkill(slug) {
    _activeSlug = slug;
    var box = $('#skDocBox'), pre = $('#skDocPre'), ttl = $('#skDocTitle'), ed = $('#skDraftText');
    if (!box) return;
    box.hidden = false; ttl.textContent = slug + ' (loading\u2026)'; pre.textContent = '';
    apiV2('api/skills/' + encodeURIComponent(slug)).then(function (j) {
      ttl.textContent = slug + ' (' + j.layout + ')';
      pre.textContent = j.content || '';
      if (ed) ed.value = j.content || '';
    }).catch(function (e) {
      ttl.textContent = slug;
      pre.textContent = e.message;
      if (ed) ed.value = '# ' + slug + '\n\n';
    });
  }

  function loadSkillsV2() {
    return apiV2('api/skills').then(function (j) {
      _skillsCache = j.installed || [];
      renderSkillList();
      var note = $('#skNote');
      if (note) note.textContent = j.error || (_skillsCache.length + ' skills indexed. Toggles & edits are staged only (live skills untouched).');
      var du = $('#skDrafts');
      if (du) {
        du.textContent = '';
        var ds = j.drafts || [];
        if (!ds.length) { var li = document.createElement('li'); li.textContent = 'No staged skill drafts yet.'; du.appendChild(li); }
        ds.forEach(function (d) {
          var li = document.createElement('li');
          var b = document.createElement('b'); b.textContent = d.slug + ' \u00b7 ' + d.title;
          var sm = document.createElement('small'); sm.textContent = d.file + (d.reason ? ' \u2014 ' + d.reason : '');
          li.appendChild(b); li.appendChild(sm); du.appendChild(li);
        });
      }
      var ru = $('#skResolved');
      if (ru) {
        ru.textContent = '';
        (j.resolved || []).forEach(function (r) {
          var li = document.createElement('li');
          var b = document.createElement('b'); b.textContent = r.name + ' \u00b7 ' + r.status;
          var sm = document.createElement('small'); sm.textContent = r.resolved_note || r.live_path || '';
          li.appendChild(b); li.appendChild(sm); ru.appendChild(li);
        });
      }
    }).catch(function () { /* base loadSkills handles fallback */ });
  }

  var skFilter = $('#skFilter'); if (skFilter) skFilter.oninput = renderSkillList;
  var skDocClose = $('#skDocClose'); if (skDocClose) skDocClose.onclick = function () { $('#skDocBox').hidden = true; };
  var skDraftSend = $('#skDraftSend');
  if (skDraftSend) skDraftSend.onclick = function () {
    if (!_activeSlug) return;
    var content = ($('#skDraftText') ? $('#skDraftText').value : '').trim();
    if (!content) { showToast('Add skill content first.'); return; }
    skDraftSend.disabled = true;
    apiV2('api/skills/' + encodeURIComponent(_activeSlug) + '/draft', {
      title: 'Proposed edit: ' + _activeSlug,
      reason: ($('#skDraftReason') ? $('#skDraftReason').value : '').trim(),
      content: content
    }).then(function (j) {
      showToast('Staged draft saved: ' + j.file);
      $('#skDraftReason').value = '';
      loadSkillsV2();
    }).catch(function (e) { showToast(e.message); }).then(function () { skDraftSend.disabled = false; });
  };

  // Ask Grok modal (+ menu)
  function openGrokModal() {
    $('#plusMenu').hidden = true;
    $('#grokModalBg').hidden = false;
    $('#grokModal').hidden = false;
    var q = $('#q');
    if (q && q.value.trim() && !$('#ghGoal').value.trim()) $('#ghGoal').value = q.value.trim();
    $('#ghGoal').focus();
  }
  function closeGrokModal() {
    $('#grokModalBg').hidden = true;
    $('#grokModal').hidden = true;
  }
  var askBtn = $('#askGrokBtn'); if (askBtn) askBtn.onclick = openGrokModal;
  var ghCan = $('#ghCancel'); if (ghCan) ghCan.onclick = closeGrokModal;
  var ghBg = $('#grokModalBg'); if (ghBg) ghBg.onclick = closeGrokModal;
  var ghSend = $('#ghSend');
  if (ghSend) ghSend.onclick = function () {
    var goal = $('#ghGoal').value.trim();
    if (!goal) { showToast('Enter a goal or question for Grok.'); return; }
    ghSend.disabled = true;
    apiV2('api/grok_handoff', {
      title: $('#ghTitle').value.trim(),
      goal: goal,
      paths: $('#ghPaths').value.trim(),
      error_text: $('#ghError').value.trim(),
      priority: 'normal'
    }).then(function (j) {
      showToast('Queued m-grok-handoff/1: ' + j.id);
      $('#ghTitle').value = ''; $('#ghGoal').value = ''; $('#ghPaths').value = ''; $('#ghError').value = '';
      closeGrokModal();
    }).catch(function (e) { showToast(e.message); }).then(function () { ghSend.disabled = false; });
  };

  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') closeGrokModal(); });
  loadStatusPill();
  setInterval(function () { if (!document.hidden) loadStatusPill(); }, 60000);
})();
