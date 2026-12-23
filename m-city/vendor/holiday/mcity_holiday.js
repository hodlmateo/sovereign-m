/* mcity-holiday-1223: date-switched holiday decorations for M's City (#sky).
   Reads vendor/holiday/mcity_holiday_dates.txt (same line format as the Blackboard idle_theme_dates.txt:
   "START END theme words", inclusive, rig local date America/New_York). Adds one pointer-events:none layer
   inside #sky. Outside the ranges, or on any error, it adds nothing and the City looks exactly as before.
   Test-only overrides: ?holiday_theme=christmas|newyear|none and ?holiday_date=YYYY-MM-DD. */
(function () {
  'use strict';
  var SCHEDULE_URL = 'vendor/holiday/mcity_holiday_dates.txt';
  var LAYER_ID = 'mcityHoliday';

  function nyDate(d) {
    try {
      var p = new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit' }).formatToParts(d || new Date());
      var o = {}; p.forEach(function (x) { o[x.type] = x.value; });
      return o.year + '-' + o.month + '-' + o.day;
    } catch (e) {
      var n = d || new Date();
      return n.getFullYear() + '-' + String(n.getMonth() + 1).padStart(2, '0') + '-' + String(n.getDate()).padStart(2, '0');
    }
  }

  function themeOf(words) {
    var w = String(words || '').toLowerCase();
    if (/christmas|xmas/.test(w)) return 'christmas';
    if (/new\s*year/.test(w)) return 'newyear';
    return '';
  }

  // Same rule as the Blackboard: first inclusive range that contains today wins.
  function pick(text, today) {
    var lines = String(text || '').split(/\r?\n/);
    for (var i = 0; i < lines.length; i++) {
      var line = lines[i].trim();
      if (!line || line.charAt(0) === '#') continue;
      var m = line.match(/^(\d{4}-\d{2}-\d{2})\s+(\d{4}-\d{2}-\d{2})\s+(.+)$/);
      if (!m || m[1] > m[2]) continue;
      if (today >= m[1] && today <= m[2]) return themeOf(m[3]);
    }
    return '';
  }

  function el(tag, cls) { var e = document.createElement(tag); if (cls) e.className = cls; return e; }

  function svgEl(tag, attrs, parent) {
    var e = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (var k in attrs) e.setAttribute(k, attrs[k]);
    if (parent) parent.appendChild(e);
    return e;
  }

  function seeded(seed) { var s = seed >>> 0; return function () { s = (s * 1664525 + 1013904223) >>> 0; return s / 4294967296; }; }

  function lights(layer) {
    var strip = el('div', 'mhLights');
    var cols = ['#ff4d4d', '#3ddc6a', '#ffd34d', '#4da3ff'];
    for (var i = 0; i < 22; i++) {
      var b = el('span', 'mhBulb');
      b.style.background = cols[i % cols.length];
      b.style.color = cols[i % cols.length];
      b.style.animationDelay = (i * 0.17).toFixed(2) + 's';
      strip.appendChild(b);
    }
    layer.appendChild(strip);
  }

  function tree(layer) {
    var svg = svgEl('svg', { 'class': 'mhTree', viewBox: '0 0 60 84', 'aria-hidden': 'true' }, null);
    svgEl('rect', { x: 26, y: 66, width: 8, height: 14, rx: 1.5, fill: '#6b3e1e' }, svg);
    svgEl('polygon', { points: '30,4 10,34 50,34', fill: '#1f8f3a', stroke: '#146b2a', 'stroke-width': 1 }, svg);
    svgEl('polygon', { points: '30,18 6,52 54,52', fill: '#23a343', stroke: '#146b2a', 'stroke-width': 1 }, svg);
    svgEl('polygon', { points: '30,34 3,70 57,70', fill: '#27b64b', stroke: '#146b2a', 'stroke-width': 1 }, svg);
    svgEl('polygon', { points: '30,0 32,4 36,4 33,7 34,11 30,8.5 26,11 27,7 24,4 28,4', fill: '#ffd84d' }, svg);
    [[22, 28, '#ff4d4d'], [37, 30, '#ffd34d'], [17, 46, '#4da3ff'], [31, 44, '#ff4d4d'], [43, 48, '#ffd34d'],
     [13, 63, '#ffd34d'], [25, 60, '#4da3ff'], [36, 64, '#ff4d4d'], [47, 61, '#ffffff']].forEach(function (o) {
      svgEl('circle', { cx: o[0], cy: o[1], r: 2.2, fill: o[2] }, svg);
    });
    layer.appendChild(svg);
  }

  function snow(layer) {
    var rnd = seeded(1223), glyphs = ['\u2744', '\u2745', '\u2022', '\u2746'];
    for (var i = 0; i < 34; i++) {
      var f = el('span', 'mhFlake');
      f.textContent = glyphs[i % glyphs.length];
      f.style.left = (rnd() * 100).toFixed(2) + '%';
      f.style.fontSize = (7 + rnd() * 9).toFixed(1) + 'px';
      f.style.opacity = (0.35 + rnd() * 0.45).toFixed(2);
      var dur = 9 + rnd() * 9;
      f.style.animationDuration = dur.toFixed(1) + 's';
      f.style.animationDelay = (-rnd() * dur).toFixed(1) + 's';
      layer.appendChild(f);
    }
  }

  function burst(parent, cx, cy, r, color, delay) {
    var g = svgEl('g', { 'class': 'mhBurst' }, parent);
    g.style.animationDelay = delay + 's';
    var inner = svgEl('g', { transform: 'translate(' + cx + ' ' + cy + ')' }, g);
    for (var i = 0; i < 14; i++) {
      var a = (i / 14) * Math.PI * 2, x2 = Math.cos(a) * r, y2 = Math.sin(a) * r;
      svgEl('line', { x1: (Math.cos(a) * r * 0.25).toFixed(1), y1: (Math.sin(a) * r * 0.25).toFixed(1), x2: x2.toFixed(1), y2: y2.toFixed(1), stroke: color, 'stroke-width': 2, 'stroke-linecap': 'round' }, inner);
      svgEl('circle', { cx: x2.toFixed(1), cy: y2.toFixed(1), r: 2.2, fill: color }, inner);
    }
    svgEl('circle', { cx: 0, cy: 0, r: 3, fill: '#fff6cf' }, inner);
  }

  function fireworks(layer) {
    var svg = svgEl('svg', { 'class': 'mhFireworks', viewBox: '0 0 1000 600', preserveAspectRatio: 'none', 'aria-hidden': 'true' }, null);
    burst(svg, 160, 24, 18, '#ffd34d', 0);
    burst(svg, 575, 75, 17, '#ff8ad8', 0.8);
    burst(svg, 905, 150, 15, '#7fe3ff', 1.5);
    burst(svg, 300, 26, 16, '#ffd34d', 2.2);
    burst(svg, 80, 22, 13, '#b9ff8a', 2.9);
    layer.appendChild(svg);
    var spark = seeded(2027);
    for (var i = 0; i < 18; i++) {
      var s = el('span', 'mhSpark');
      s.style.left = (spark() * 100).toFixed(2) + '%';
      s.style.top = (spark() * 12).toFixed(2) + '%';
      s.style.animationDelay = (spark() * 3).toFixed(2) + 's';
      layer.appendChild(s);
    }
  }

  function banner(layer, text) {
    var b = el('div', 'mhBanner');
    b.textContent = text;
    layer.appendChild(b);
  }

  function render(theme) {
    var sky = document.getElementById('sky');
    if (!sky) return;
    var old = document.getElementById(LAYER_ID);
    if (old) old.remove();
    sky.classList.remove('mhChristmas', 'mhNewyear');
    if (theme !== 'christmas' && theme !== 'newyear') { sky.removeAttribute('data-holiday'); return; }
    var layer = el('div');
    layer.id = LAYER_ID;
    layer.setAttribute('aria-hidden', 'true');
    layer.setAttribute('data-theme', theme);
    if (theme === 'christmas') {
      sky.classList.add('mhChristmas');
      lights(layer); snow(layer); tree(layer);
    } else {
      sky.classList.add('mhNewyear');
      fireworks(layer); banner(layer, '\u2728 Happy New Year! \u2728');
    }
    sky.appendChild(layer);
    sky.setAttribute('data-holiday', theme);
  }

  function start() {
    var q = new URLSearchParams(location.search);
    var forced = q.get('holiday_theme');
    if (forced !== null) { render(forced === 'christmas' || forced === 'newyear' ? forced : ''); return; }
    var d = q.get('holiday_date');
    var today = (d && /^\d{4}-\d{2}-\d{2}$/.test(d)) ? d : nyDate();
    fetch(SCHEDULE_URL, { cache: 'no-cache' }).then(function (r) {
      if (!r.ok) return '';
      return r.text();
    }).then(function (t) { render(pick(t, today)); }).catch(function () { /* no schedule: leave the City as is */ });
  }

  window.mcityHoliday = { pick: pick, nyDate: nyDate, render: render };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start); else start();
})();
