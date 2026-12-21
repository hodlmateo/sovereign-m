/* <m-avatar> - self-contained M avatar face (staged v1, 2026-12-15).
 * No dependencies, no network calls of its own besides loading its face image.
 * Reusable later (Halo glasses, a Noa-like app, the Roblox game): copy this file plus the avatars/ images.
 *   <m-avatar face="teal-keeper" state="idle|thinking|speaking" base=""></m-avatar>
 *   size: CSS custom property --size (default 220px). Glow colour: --glow.
 *   window.MAvatar.faces() lists the built-in faces.
 */
(function () {
  'use strict';
  var FACES = {
    'teal-keeper': { label: 'Teal Keeper', src: 'avatars/teal-keeper-face.png', r: 0.5 },
    'orb-bot': { label: 'Orb Bot', src: 'avatars/orb-bot-face.png', r: 0.5 }
  };
  var CSS = ':host{display:inline-block;width:var(--size,220px);height:var(--size,220px);--glow:#3ff0ff;vertical-align:middle}' +
    '.wrap{position:relative;width:100%;height:100%}' +
    '.halo{position:absolute;inset:-7%;border-radius:50%;opacity:calc(.25 + var(--e,0) * 1.4);' +
    'background:radial-gradient(circle,var(--glow) 0%,transparent 70%);filter:blur(6px)}' +
    '.face{position:absolute;inset:0;border-radius:50%;overflow:hidden;background:#0b1220;' +
    'box-shadow:0 0 calc(8px + var(--e,0) * 60px) var(--glow),inset 0 0 0 2px rgba(63,240,255,.35)}' +
    'img{width:100%;height:100%;object-fit:cover;display:block;transform:scale(calc(var(--s,1) * (1 + var(--e,0) * .04)))}' +
    ':host([state=thinking]) .face{animation:think 1.6s ease-in-out infinite}' +
    '@keyframes think{50%{filter:brightness(1.18)}}' +
    '@media (prefers-reduced-motion:reduce){:host([state=thinking]) .face{animation:none}}';

  class MAvatar extends HTMLElement {
    static get observedAttributes() { return ['face', 'state', 'base']; }
  }
  MAvatar.faces = function () { return Object.keys(FACES).map(function (id) { return { id: id, label: FACES[id].label, src: FACES[id].src }; }); };

  MAvatar.prototype._init = function () {
    if (this._root) return;
    var root = this.attachShadow({ mode: 'open' });
    var st = document.createElement('style'); st.textContent = CSS;
    var wrap = document.createElement('div'); wrap.className = 'wrap'; wrap.setAttribute('part', 'wrap');
    var halo = document.createElement('div'); halo.className = 'halo';
    var face = document.createElement('div'); face.className = 'face'; face.setAttribute('part', 'face');
    var img = document.createElement('img'); img.alt = ''; img.decoding = 'async';
    face.appendChild(img); wrap.appendChild(halo); wrap.appendChild(face);
    root.appendChild(st); root.appendChild(wrap);
    this._root = root; this._wrap = wrap; this._img = img; this._e = 0;
    this.setAttribute('role', 'img');
  };
  MAvatar.prototype.connectedCallback = function () { this._init(); this._render(); this._loop(); };
  MAvatar.prototype.disconnectedCallback = function () { cancelAnimationFrame(this._raf); this._raf = 0; };
  MAvatar.prototype.attributeChangedCallback = function () { if (this._root) this._render(); };
  MAvatar.prototype._render = function () {
    var f = FACES[this.getAttribute('face')] || FACES['teal-keeper'];
    var src = (this.getAttribute('base') || '') + f.src;
    if (this._img.getAttribute('src') !== src) this._img.setAttribute('src', src);
    this._wrap.style.setProperty('--s', (0.5 / f.r).toFixed(3));
    this.setAttribute('aria-label', f.label + ' avatar, ' + (this.getAttribute('state') || 'idle'));
  };
  MAvatar.prototype._loop = function () {
    var self = this;
    if (self._raf) return;
    function tick() {
      var st = self.getAttribute('state') || 'idle';
      var want = st === 'speaking' ? 0.3 + Math.random() * 0.45 : st === 'thinking' ? 0.18 : 0.04;
      self._e += (want - self._e) * 0.2;
      self._wrap.style.setProperty('--e', self._e.toFixed(3));
      self._raf = requestAnimationFrame(tick);
    }
    self._raf = requestAnimationFrame(tick);
  };
  ['face', 'state'].forEach(function (k) {
    Object.defineProperty(MAvatar.prototype, k, {
      get: function () { return this.getAttribute(k) || (k === 'state' ? 'idle' : 'teal-keeper'); },
      set: function (v) { this.setAttribute(k, v); }
    });
  });
  if (!customElements.get('m-avatar')) customElements.define('m-avatar', MAvatar);
  window.MAvatar = MAvatar;
})();
