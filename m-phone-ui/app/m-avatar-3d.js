// Sovereign M — Real-time 3D WebGL dancing mascot for the #call voice screen.
// Zero external CDNs; uses locally bundled Three.js (vendor/three.min.js).
// Pure DOM APIs (createElement / textContent only). Graceful fallback to 2D PNG if WebGL fails.
(function () {
  'use strict';

  var INST = null;

  function reducedMotion() {
    try {
      return !!(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
    } catch (e) {
      return false;
    }
  }

  function makeBellyTexture(THREE) {
    var c = document.createElement('canvas');
    c.width = 512;
    c.height = 512;
    var ctx = c.getContext('2d');
    if (!ctx) return null;

    // Warm cream belly fill (#f5ebd1 -> subtle soft shading)
    var bg = ctx.createRadialGradient(256, 224, 40, 256, 256, 260);
    bg.addColorStop(0, '#f8eed5');
    bg.addColorStop(0.75, '#eedab2');
    bg.addColorStop(1, '#dfc38f');
    ctx.fillStyle = bg;
    ctx.fillRect(0, 0, 512, 512);

    // Centered rounded-square teal badge matching teal-keeper-face.png
    var bx = 136, by = 136, bw = 240, bh = 240, r = 46;
    ctx.beginPath();
    ctx.moveTo(bx + r, by);
    ctx.lineTo(bx + bw - r, by);
    ctx.quadraticCurveTo(bx + bw, by, bx + bw, by + r);
    ctx.lineTo(bx + bw, by + bh - r);
    ctx.quadraticCurveTo(bx + bw, by + bh, bx + bw - r, by + bh);
    ctx.lineTo(bx + r, by + bh);
    ctx.quadraticCurveTo(bx, by + bh, bx, by + bh - r);
    ctx.lineTo(bx, by + r);
    ctx.quadraticCurveTo(bx, by, bx + r, by);
    ctx.closePath();

    var badgeGrad = ctx.createLinearGradient(bx, by, bx, by + bh);
    badgeGrad.addColorStop(0, '#2ea397');
    badgeGrad.addColorStop(1, '#1d8278');
    ctx.fillStyle = badgeGrad;
    ctx.fill();
    ctx.lineWidth = 7;
    ctx.strokeStyle = '#155e57';
    ctx.stroke();

    // Crisp geometric white "M" drawn via vector paths (no external fonts)
    ctx.fillStyle = '#ffffff';
    ctx.beginPath();
    // Outer left leg up -> inner valley -> outer right leg
    var lx = 186, rx = 326, ty = 192, byM = 322, sw = 28;
    ctx.moveTo(lx, byM);
    ctx.lineTo(lx, ty);
    ctx.lineTo(lx + sw, ty);
    ctx.lineTo(256, ty + 68);
    ctx.lineTo(rx - sw, ty);
    ctx.lineTo(rx, ty);
    ctx.lineTo(rx, byM);
    ctx.lineTo(rx - sw, byM);
    ctx.lineTo(rx - sw, ty + 46);
    ctx.lineTo(256, ty + 106);
    ctx.lineTo(lx + sw, ty + 46);
    ctx.lineTo(lx + sw, byM);
    ctx.closePath();
    ctx.fill();

    var tex = new THREE.CanvasTexture(c);
    tex.encoding = THREE.sRGBEncoding;
    tex.anisotropy = 4;
    tex.needsUpdate = true;
    return tex;
  }

  function makeGlowTexture(THREE) {
    var c = document.createElement('canvas');
    c.width = 128;
    c.height = 128;
    var ctx = c.getContext('2d');
    if (!ctx) return null;
    var g = ctx.createRadialGradient(64, 64, 4, 64, 64, 64);
    g.addColorStop(0, 'rgba(255,248,200,0.95)');
    g.addColorStop(0.35, 'rgba(245,194,66,0.52)');
    g.addColorStop(0.7, 'rgba(245,194,66,0.14)');
    g.addColorStop(1, 'rgba(245,194,66,0)');
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, 128, 128);
    var tex = new THREE.CanvasTexture(c);
    tex.encoding = THREE.sRGBEncoding;
    return tex;
  }

  function makeShadowTexture(THREE) {
    var c = document.createElement('canvas');
    c.width = 128;
    c.height = 128;
    var ctx = c.getContext('2d');
    if (!ctx) return null;
    var g = ctx.createRadialGradient(64, 64, 6, 64, 64, 62);
    g.addColorStop(0, 'rgba(8,22,38,0.55)');
    g.addColorStop(0.55, 'rgba(18,52,70,0.22)');
    g.addColorStop(1, 'rgba(8,22,38,0)');
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, 128, 128);
    var tex = new THREE.CanvasTexture(c);
    return tex;
  }

  function buildMascot(THREE) {
    var disposables = { geos: [], mats: [], texs: [] };
    function trackGeo(g) { disposables.geos.push(g); return g; }
    function trackMat(m) { disposables.mats.push(m); return m; }
    function trackTex(t) { if (t) disposables.texs.push(t); return t; }

    // Vinyl/clay materials matching teal-keeper-face.png
    var tealMat = trackMat(new THREE.MeshStandardMaterial({
      color: 0x178076, roughness: 0.32, metalness: 0.06
    }));
    var tealAccentMat = trackMat(new THREE.MeshStandardMaterial({
      color: 0x105e56, roughness: 0.40, metalness: 0.06
    }));
    var eyeWhiteMat = trackMat(new THREE.MeshStandardMaterial({
      color: 0xfbf8ef, roughness: 0.24, metalness: 0.02
    }));
    var pupilMat = trackMat(new THREE.MeshStandardMaterial({
      color: 0x102a2d, roughness: 0.14, metalness: 0.1
    }));
    var specMat = trackMat(new THREE.MeshStandardMaterial({
      color: 0xffffff, emissive: 0xffffff, emissiveIntensity: 0.5, roughness: 0.1
    }));
    var mouthMat = trackMat(new THREE.MeshStandardMaterial({
      color: 0x102a2d, roughness: 0.28, metalness: 0.05
    }));
    var tongueMat = trackMat(new THREE.MeshStandardMaterial({
      color: 0xe66a78, roughness: 0.45, metalness: 0.02
    }));
    var blushMat = trackMat(new THREE.MeshStandardMaterial({
      color: 0xf08892, roughness: 0.6, transparent: true, opacity: 0.24
    }));
    var orbMat = trackMat(new THREE.MeshStandardMaterial({
      color: 0xf5c242, emissive: 0xf5a623, emissiveIntensity: 0.75, roughness: 0.22, metalness: 0.08
    }));
    var orbCoreMat = trackMat(new THREE.MeshStandardMaterial({
      color: 0xfff8d6, emissive: 0xfff2b0, emissiveIntensity: 0.9, roughness: 0.15
    }));

    var bellyTex = trackTex(makeBellyTexture(THREE));
    var bellyMat = trackMat(new THREE.MeshStandardMaterial({
      map: bellyTex, color: 0xffffff, roughness: 0.44, metalness: 0.02
    }));

    var glowTex = trackTex(makeGlowTexture(THREE));
    var glowMat = trackMat(new THREE.SpriteMaterial({
      map: glowTex, color: 0xf5c242, transparent: true, opacity: 0.78,
      blending: THREE.AdditiveBlending, depthWrite: false
    }));

    var shadowTex = trackTex(makeShadowTexture(THREE));
    var shadowMat = trackMat(new THREE.MeshBasicMaterial({
      map: shadowTex, transparent: true, opacity: 0.85, depthWrite: false
    }));

    var root = new THREE.Group();

    // Ground contact shadow
    var shadowMesh = new THREE.Mesh(trackGeo(new THREE.PlaneGeometry(1.75, 1.75)), shadowMat);
    shadowMesh.rotation.x = -Math.PI / 2;
    shadowMesh.position.set(0, -1.26, 0);
    root.add(shadowMesh);

    // Hips / body root (moves & bounces)
    var hips = new THREE.Group();
    hips.position.set(0, -0.26, 0);
    root.add(hips);

    // Chubby torso
    var torso = new THREE.Group();
    hips.add(torso);

    var bodyMesh = new THREE.Mesh(trackGeo(new THREE.SphereGeometry(0.60, 36, 28)), tealMat);
    bodyMesh.scale.set(1.02, 1.04, 0.88);
    torso.add(bodyMesh);

    // Curved front cream belly oval with crisp teal M badge (planar front UV mapping)
    var bellyGeo = trackGeo(new THREE.SphereGeometry(0.45, 32, 24));
    var posAttr = bellyGeo.attributes.position;
    var uvAttr = bellyGeo.attributes.uv;
    for (var i = 0; i < posAttr.count; i++) {
      var px = posAttr.getX(i);
      var py = posAttr.getY(i);
      var u = 0.5 + (px / 0.84);
      var v = 0.5 + (py / 0.84);
      uvAttr.setXY(i, u, v);
    }
    uvAttr.needsUpdate = true;
    var bellyMesh = new THREE.Mesh(bellyGeo, bellyMat);
    bellyMesh.scale.set(0.95, 1.05, 0.34);
    bellyMesh.position.set(0, -0.02, 0.41);
    torso.add(bellyMesh);

    // Articulated arms (shoulder pivots)
    function makeArm(side) {
      var pivot = new THREE.Group();
      pivot.position.set(side * 0.58, 0.16, 0.04);

      var armGeo = trackGeo(new THREE.CapsuleGeometry(0.135, 0.28, 12, 20));
      var armMesh = new THREE.Mesh(armGeo, tealMat);
      armMesh.position.set(side * 0.08, -0.20, 0.02);
      armMesh.rotation.z = side * 0.26;
      pivot.add(armMesh);

      var handMesh = new THREE.Mesh(trackGeo(new THREE.SphereGeometry(0.15, 20, 16)), tealMat);
      handMesh.scale.set(1.0, 0.96, 0.92);
      handMesh.position.set(side * 0.14, -0.40, 0.05);
      pivot.add(handMesh);

      var thumbMesh = new THREE.Mesh(trackGeo(new THREE.SphereGeometry(0.062, 14, 12)), tealMat);
      thumbMesh.scale.set(0.9, 1.25, 0.9);
      thumbMesh.position.set(side * 0.03, -0.34, 0.13);
      thumbMesh.rotation.z = -side * 0.4;
      pivot.add(thumbMesh);

      return pivot;
    }

    var leftArm = makeArm(-1);
    var rightArm = makeArm(1);
    torso.add(leftArm);
    torso.add(rightArm);

    // Articulated legs & cute chubby feet
    function makeLeg(side) {
      var pivot = new THREE.Group();
      pivot.position.set(side * 0.25, -0.52, 0.02);

      var legMesh = new THREE.Mesh(trackGeo(new THREE.CapsuleGeometry(0.135, 0.16, 10, 16)), tealMat);
      legMesh.position.set(0, -0.15, 0);
      pivot.add(legMesh);

      var footMesh = new THREE.Mesh(trackGeo(new THREE.SphereGeometry(0.165, 20, 16)), tealAccentMat);
      footMesh.scale.set(0.96, 0.62, 1.32);
      footMesh.position.set(side * 0.02, -0.34, 0.07);
      pivot.add(footMesh);

      return pivot;
    }

    var leftLeg = makeLeg(-1);
    var rightLeg = makeLeg(1);
    hips.add(leftLeg);
    hips.add(rightLeg);

    // Head group pivoted at neck
    var headGroup = new THREE.Group();
    headGroup.position.set(0, 0.46, 0);
    torso.add(headGroup);

    var headCenter = new THREE.Group();
    headCenter.position.set(0, 0.56, 0);
    headGroup.add(headCenter);

    // Plump round teal head
    var headMesh = new THREE.Mesh(trackGeo(new THREE.SphereGeometry(0.75, 40, 32)), tealMat);
    headMesh.scale.set(1.08, 0.96, 0.95);
    headCenter.add(headMesh);

    // Two round teddy-bear ears on top
    var earGeo = trackGeo(new THREE.SphereGeometry(0.235, 24, 20));
    var leftEar = new THREE.Mesh(earGeo, tealMat);
    leftEar.scale.set(1.0, 0.95, 0.72);
    leftEar.position.set(-0.52, 0.60, 0.04);
    headCenter.add(leftEar);

    var rightEar = new THREE.Mesh(earGeo, tealMat);
    rightEar.scale.set(1.0, 0.95, 0.72);
    rightEar.position.set(0.52, 0.60, 0.04);
    headCenter.add(rightEar);

    // Two cute side cheek-nubs (matching teal-keeper-face.png)
    var nubGeo = trackGeo(new THREE.SphereGeometry(0.155, 20, 16));
    var leftNub = new THREE.Mesh(nubGeo, tealMat);
    leftNub.scale.set(0.84, 1.0, 0.66);
    leftNub.position.set(-0.79, -0.09, 0.02);
    headCenter.add(leftNub);

    var rightNub = new THREE.Mesh(nubGeo, tealMat);
    rightNub.scale.set(0.84, 1.0, 0.66);
    rightNub.position.set(0.79, -0.09, 0.02);
    headCenter.add(rightNub);

    // Curved antenna stalk + glowing golden-yellow orb
    var antennaPivot = new THREE.Group();
    antennaPivot.position.set(0, 0.69, 0.0);
    headCenter.add(antennaPivot);

    var collarMesh = new THREE.Mesh(trackGeo(new THREE.CylinderGeometry(0.085, 0.11, 0.07, 20)), tealAccentMat);
    collarMesh.position.set(0, 0.02, 0);
    antennaPivot.add(collarMesh);

    var stalkCurve = new THREE.CatmullRomCurve3([
      new THREE.Vector3(0, 0.03, 0),
      new THREE.Vector3(0.02, 0.17, 0.02),
      new THREE.Vector3(-0.01, 0.32, 0.04)
    ]);
    var stalkMesh = new THREE.Mesh(trackGeo(new THREE.TubeGeometry(stalkCurve, 16, 0.045, 14, false)), tealMat);
    antennaPivot.add(stalkMesh);

    var orbGroup = new THREE.Group();
    orbGroup.position.set(-0.01, 0.39, 0.04);
    antennaPivot.add(orbGroup);

    var orbMesh = new THREE.Mesh(trackGeo(new THREE.SphereGeometry(0.155, 24, 20)), orbMat);
    orbGroup.add(orbMesh);

    var orbCore = new THREE.Mesh(trackGeo(new THREE.SphereGeometry(0.075, 16, 14)), orbCoreMat);
    orbCore.position.set(0, 0.01, 0.09);
    orbGroup.add(orbCore);

    var orbGlow = new THREE.Sprite(glowMat);
    orbGlow.scale.set(0.72, 0.72, 1);
    orbGroup.add(orbGlow);

    var orbLight = new THREE.PointLight(0xf5c242, 0.75, 3.6);
    orbGroup.add(orbLight);

    // Expressive big white eyes with dark pupils, catchlights & animated eyelids
    var eyeWhiteGeo = trackGeo(new THREE.SphereGeometry(0.225, 28, 22));
    var pupilGeo = trackGeo(new THREE.SphereGeometry(0.135, 24, 20));
    var specGeo = trackGeo(new THREE.SphereGeometry(0.042, 14, 12));
    var spec2Geo = trackGeo(new THREE.SphereGeometry(0.018, 10, 10));
    var lidGeo = trackGeo(new THREE.SphereGeometry(0.238, 24, 16, 0, Math.PI * 2, 0, Math.PI * 0.52));

    function makeEye(side) {
      var g = new THREE.Group();
      g.position.set(side * 0.30, 0.05, 0.64);
      g.rotation.y = side * 0.16;

      var white = new THREE.Mesh(eyeWhiteGeo, eyeWhiteMat);
      white.scale.set(1.0, 1.03, 0.44);
      g.add(white);

      var pupilGroup = new THREE.Group();
      pupilGroup.position.set(0, 0, 0.065);
      g.add(pupilGroup);

      var pupil = new THREE.Mesh(pupilGeo, pupilMat);
      pupil.scale.set(1.0, 1.03, 0.38);
      pupilGroup.add(pupil);

      var spec = new THREE.Mesh(specGeo, specMat);
      spec.position.set(-0.045, 0.048, 0.045);
      pupilGroup.add(spec);

      var spec2 = new THREE.Mesh(spec2Geo, specMat);
      spec2.position.set(0.045, -0.042, 0.044);
      pupilGroup.add(spec2);

      // Upper eyelid cap — rotates forward (rotation.x) to blink closed
      var lidPivot = new THREE.Group();
      lidPivot.position.set(0, 0, 0.0);
      var lid = new THREE.Mesh(lidGeo, tealMat);
      lid.scale.set(1.02, 1.05, 0.50);
      // Resting open: tilted back behind top of eye
      lidPivot.rotation.x = -1.65;
      lidPivot.add(lid);
      g.add(lidPivot);

      return { group: g, pupil: pupilGroup, lid: lidPivot };
    }

    var leftEye = makeEye(-1);
    var rightEye = makeEye(1);
    headCenter.add(leftEye.group);
    headCenter.add(rightEye.group);

    // Subtle rosy cheeks
    var cheekGeo = trackGeo(new THREE.SphereGeometry(0.095, 16, 12));
    var leftCheek = new THREE.Mesh(cheekGeo, blushMat);
    leftCheek.scale.set(1.25, 0.65, 0.25);
    leftCheek.position.set(-0.46, -0.17, 0.58);
    leftCheek.rotation.y = -0.35;
    headCenter.add(leftCheek);

    var rightCheek = new THREE.Mesh(cheekGeo, blushMat);
    rightCheek.scale.set(1.25, 0.65, 0.25);
    rightCheek.position.set(0.46, -0.17, 0.58);
    rightCheek.rotation.y = 0.35;
    headCenter.add(rightCheek);

    // Cute expressive mouth: resting smile + animated open talking mouth
    var mouthGroup = new THREE.Group();
    mouthGroup.position.set(0, -0.28, 0.67);
    headCenter.add(mouthGroup);

    var smileMesh = new THREE.Mesh(
      trackGeo(new THREE.TorusGeometry(0.14, 0.024, 12, 24, Math.PI * 0.68)),
      mouthMat
    );
    smileMesh.rotation.z = Math.PI * 1.16;
    smileMesh.position.set(0, 0.09, 0.01);
    mouthGroup.add(smileMesh);

    var openMouth = new THREE.Group();
    openMouth.position.set(0, -0.02, 0.01);
    openMouth.scale.set(1, 0.01, 1);
    openMouth.visible = false;
    mouthGroup.add(openMouth);

    var mouthCavity = new THREE.Mesh(trackGeo(new THREE.SphereGeometry(0.125, 20, 16)), mouthMat);
    mouthCavity.scale.set(1.15, 0.92, 0.34);
    openMouth.add(mouthCavity);

    var tongue = new THREE.Mesh(trackGeo(new THREE.SphereGeometry(0.075, 16, 12)), tongueMat);
    tongue.scale.set(1.05, 0.55, 0.38);
    tongue.position.set(0, -0.045, 0.025);
    openMouth.add(tongue);

    return {
      root: root,
      hips: hips,
      torso: torso,
      headGroup: headGroup,
      headCenter: headCenter,
      leftEar: leftEar,
      rightEar: rightEar,
      antennaPivot: antennaPivot,
      orbGroup: orbGroup,
      orbMat: orbMat,
      orbGlow: orbGlow,
      glowMat: glowMat,
      orbLight: orbLight,
      leftArm: leftArm,
      rightArm: rightArm,
      leftLeg: leftLeg,
      rightLeg: rightLeg,
      leftEye: leftEye,
      rightEye: rightEye,
      smileMesh: smileMesh,
      openMouth: openMouth,
      shadowMesh: shadowMesh,
      disposables: disposables
    };
  }

  function lerp(a, b, t) { return a + (b - a) * t; }

  function normalizeState(st) {
    st = String(st || 'idle').toLowerCase();
    if (st === 'talking' || st === 'speaking') return 'talking';
    if (st === 'listening') return 'listening';
    if (st === 'thinking') return 'thinking';
    return 'idle';
  }

  function mount(container, opts) {
    if (!container) return false;
    if (INST && INST.container === container) return true;
    unmount();

    var THREE = window.THREE;
    if (!THREE || !THREE.WebGLRenderer) return false;

    var callEl = (opts && opts.callEl) || document.getElementById('call');
    var renderer = null;
    try {
      renderer = new THREE.WebGLRenderer({
        antialias: true,
        alpha: true,
        powerPreference: 'high-performance'
      });
    } catch (e) {
      return false;
    }

    var gl = null;
    try { gl = renderer.getContext(); } catch (e) { gl = null; }
    if (!gl) {
      try { renderer.dispose(); } catch (e) { /* ignore */ }
      return false;
    }

    renderer.setClearColor(0x000000, 0);
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.outputEncoding = THREE.sRGBEncoding;
    renderer.toneMapping = THREE.ACESFilmicToneMapping;
    renderer.toneMappingExposure = 0.98;

    var scene = new THREE.Scene();
    var w = container.clientWidth || 240;
    var h = container.clientHeight || 224;
    renderer.setSize(w, h, false);

    var camera = new THREE.PerspectiveCamera(34, w / h, 0.1, 40);
    camera.position.set(0, 0.26, 6.05);
    camera.lookAt(0, 0.26, 0);

    // Studio 3-point lighting + soft hemisphere fill
    var hemi = new THREE.HemisphereLight(0xeef8ff, 0x142238, 0.66);
    scene.add(hemi);

    var keyLight = new THREE.DirectionalLight(0xfff4e2, 1.08);
    keyLight.position.set(3.2, 4.4, 4.2);
    scene.add(keyLight);

    var rimLight = new THREE.DirectionalLight(0x52e5ff, 0.88);
    rimLight.position.set(-3.4, 2.4, -2.8);
    scene.add(rimLight);

    var fillLight = new THREE.PointLight(0xffffff, 0.28, 12);
    fillLight.position.set(0.2, -0.4, 3.6);
    scene.add(fillLight);

    var mascot = buildMascot(THREE);
    scene.add(mascot.root);

    // Clear container safely via textContent and append WebGL canvas
    container.textContent = '';
    var canvas = renderer.domElement;
    canvas.className = 'm-avatar-3d-canvas';
    canvas.setAttribute('aria-hidden', 'true');
    container.appendChild(canvas);

    var inst = INST = {
      THREE: THREE,
      container: container,
      callEl: callEl,
      renderer: renderer,
      scene: scene,
      camera: camera,
      mascot: mascot,
      canvas: canvas,
      raf: 0,
      state: normalizeState(callEl ? callEl.getAttribute('data-vstate') : 'idle'),
      level: 0,
      smoothLevel: 0,
      t: 0,
      lastTs: 0,
      nextBlink: 2.2,
      blinkProg: -1,
      wavePhase: 0,
      orbColor: new THREE.Color(0xf5c242),
      targetOrbColor: new THREE.Color(0xf5c242),
      onResize: null,
      onContextLost: null
    };

    if (callEl) callEl.classList.add('vc-3d-on');

    inst.onResize = function () {
      if (INST !== inst) return;
      var nw = container.clientWidth || 240;
      var nh = container.clientHeight || 224;
      camera.aspect = nw / nh;
      camera.updateProjectionMatrix();
      renderer.setSize(nw, nh, false);
    };
    window.addEventListener('resize', inst.onResize);

    inst.onContextLost = function (ev) {
      if (ev && ev.preventDefault) ev.preventDefault();
      unmount();
    };
    canvas.addEventListener('webglcontextlost', inst.onContextLost, false);

    function step(ts) {
      if (INST !== inst) return;
      var dt = inst.lastTs ? Math.min(0.05, Math.max(0.001, (ts - inst.lastTs) / 1000)) : 0.016;
      inst.lastTs = ts;
      inst.t += dt;

      var reduced = reducedMotion();
      var st = inst.state;
      var m = inst.mascot;
      var t = inst.t;

      // Smooth audio level
      inst.smoothLevel += (inst.level - inst.smoothLevel) * Math.min(1, dt * 14);
      var lvl = inst.smoothLevel;

      // Targets for all joints
      var hipsX = 0, hipsY = -0.26, hipsZ = 0;
      var hipsRotY = 0, hipsRotZ = 0;
      var hipsScaleX = 1, hipsScaleY = 1;
      var torsoRotX = 0, torsoRotY = 0, torsoRotZ = 0;
      var headRotX = 0, headRotY = 0, headRotZ = 0;
      var earScale = 1;
      var antRotX = 0, antRotZ = 0;
      var orbEmissive = 0.75, orbScale = 1, orbLightInt = 0.75;
      var lArmX = 0, lArmZ = -0.14;
      var rArmX = 0, rArmZ = 0.14;
      var lLegX = 0, lLegZ = 0;
      var rLegX = 0, rLegZ = 0;
      var pupilX = 0, pupilY = 0;
      var mouthOpen = 0;

      if (reduced) {
        // Respect prefers-reduced-motion: calm grounded pose, subtle orb tint & mouth hint only
        if (st === 'listening') {
          inst.targetOrbColor.setHex(0x4af2ff);
          orbEmissive = 0.95;
        } else if (st === 'thinking') {
          inst.targetOrbColor.setHex(0xffd24c);
          orbEmissive = 1.1;
          pupilY = 0.04;
        } else if (st === 'talking') {
          inst.targetOrbColor.setHex(0xf5c242);
          mouthOpen = 0.35 + lvl * 0.45;
        } else {
          inst.targetOrbColor.setHex(0xf5c242);
        }
      } else if (st === 'idle') {
        inst.targetOrbColor.setHex(0xf5c242);
        var breath = Math.sin(t * 2.1);
        hipsY = -0.26 + breath * 0.045;
        hipsScaleX = 1 + breath * 0.018;
        hipsScaleY = 1 - breath * 0.018;
        torsoRotZ = Math.sin(t * 1.05) * 0.04;
        headRotY = Math.sin(t * 0.85) * 0.10;
        headRotZ = Math.sin(t * 1.05 + 0.5) * 0.045;
        antRotZ = -torsoRotZ * 1.6 + Math.sin(t * 2.1 - 0.6) * 0.06;
        lArmZ = -0.14 - Math.sin(t * 2.1) * 0.04;
        rArmZ = 0.14 + Math.sin(t * 2.1) * 0.04;

        // Occasional friendly wave every ~6.5 seconds
        var waveCycle = t % 6.5;
        if (waveCycle > 4.2 && waveCycle < 6.1) {
          var wEnv = Math.sin(((waveCycle - 4.2) / 1.9) * Math.PI);
          rArmZ = lerp(rArmZ, 2.25 + Math.sin(t * 12) * 0.30, wEnv);
          rArmX = lerp(0, -0.35, wEnv);
          headRotZ += 0.08 * wEnv;
        }
      } else if (st === 'listening') {
        inst.targetOrbColor.setHex(0x4af2ff);
        var react = Math.min(1, lvl * 1.3);
        hipsY = -0.24 + Math.sin(t * 3.0) * 0.03 + react * 0.04;
        hipsZ = 0.18;
        torsoRotX = 0.13;
        headRotX = -0.05 + react * 0.06;
        headRotZ = Math.sin(t * 2.2) * 0.10 + react * 0.12;
        headRotY = Math.sin(t * 1.6) * 0.12;
        earScale = 1.07 + react * 0.08;
        antRotX = 0.12;
        antRotZ = -headRotZ * 1.4;
        orbEmissive = 0.95 + react * 0.65;
        orbScale = 1.04 + react * 0.16;
        orbLightInt = 0.95 + react * 0.6;
        lArmZ = -0.36 - react * 0.22;
        rArmZ = 0.36 + react * 0.22;
        lArmX = -0.28;
        rArmX = -0.28;
      } else if (st === 'thinking') {
        inst.targetOrbColor.setHex(0xffd24c);
        hipsY = -0.25 + Math.sin(t * 2.6) * 0.04;
        torsoRotZ = Math.sin(t * 1.5) * 0.06;
        headRotZ = 0.18 + Math.sin(t * 1.8) * 0.06;
        headRotX = -0.10;
        headRotY = Math.sin(t * 1.1) * 0.16;
        pupilY = 0.052;
        pupilX = Math.sin(t * 1.2) * 0.025;
        // Antenna orb pulses & spins bright gold
        antRotZ = Math.sin(t * 5.2) * 0.22;
        antRotX = Math.cos(t * 5.2) * 0.18;
        orbEmissive = 1.1 + Math.sin(t * 6.5) * 0.45;
        orbScale = 1.08 + Math.sin(t * 6.5) * 0.14;
        orbLightInt = 1.15 + Math.sin(t * 6.5) * 0.4;
        lArmZ = -0.22 - Math.sin(t * 1.5) * 0.08;
        rArmZ = 1.05 + Math.sin(t * 2.2) * 0.14;
        rArmX = -0.68;
      } else if (st === 'talking') {
        inst.targetOrbColor.setHex(0xf5c242);
        // Full groovy 3D dance!
        var beat = t * 7.6;
        var halfBeat = beat * 0.5;
        var hop = Math.abs(Math.sin(beat));
        var amp = Math.max(0.45, Math.min(1, 0.45 + lvl * 0.75));

        hipsX = Math.sin(halfBeat) * 0.18 * amp;
        hipsY = -0.28 + hop * 0.22 * amp;
        hipsRotY = Math.sin(halfBeat) * 0.28 * amp;
        hipsRotZ = Math.sin(halfBeat) * 0.12 * amp;
        // Squash on landing, stretch at jump apex
        var stretch = (hop - 0.35) * 0.14 * amp;
        hipsScaleX = 1 - stretch * 0.65;
        hipsScaleY = 1 + stretch;

        torsoRotZ = Math.sin(halfBeat + 0.4) * 0.11 * amp;
        torsoRotX = Math.sin(beat) * 0.06 * amp;

        headRotZ = -Math.sin(halfBeat) * 0.16 * amp;
        headRotX = -0.04 + Math.sin(beat - 0.3) * 0.11 * amp;
        headRotY = Math.sin(halfBeat + 0.3) * 0.22 * amp;

        // Alternating arms-up groovy dance moves
        var groove = Math.sin(halfBeat);
        lArmZ = -1.75 + groove * 0.78 * amp;
        rArmZ = 1.75 + groove * 0.78 * amp;
        lArmX = -0.35 - Math.cos(beat) * 0.28 * amp;
        rArmX = -0.35 + Math.cos(beat) * 0.28 * amp;

        // Bouncy stepping / kicking feet
        lLegX = Math.sin(halfBeat) * 0.38 * amp;
        rLegX = -Math.sin(halfBeat) * 0.38 * amp;
        lLegZ = Math.max(0, Math.sin(halfBeat)) * 0.16 * amp;
        rLegZ = -Math.max(0, -Math.sin(halfBeat)) * 0.16 * amp;

        // Wagging yellow antenna with spring lag
        antRotZ = -Math.sin(halfBeat - 0.55) * 0.38 * amp;
        antRotX = Math.sin(beat - 0.4) * 0.18 * amp;
        orbEmissive = 0.9 + hop * 0.45;
        orbScale = 1.04 + hop * 0.12;
        orbLightInt = 0.95 + hop * 0.35;

        // Animated mouth synced to audio level + lively speech fallback rhythm
        var speechWave = 0.5 + 0.5 * Math.sin(t * 16.5) * Math.cos(t * 7.3);
        mouthOpen = Math.max(0.18, Math.min(1, lvl * 0.85 + speechWave * 0.55));
      }

      // Smoothly apply joint transforms
      var k = Math.min(1, dt * 12);
      m.hips.position.x = lerp(m.hips.position.x, hipsX, k);
      m.hips.position.y = lerp(m.hips.position.y, hipsY, k);
      m.hips.position.z = lerp(m.hips.position.z, hipsZ, k);
      m.hips.rotation.y = lerp(m.hips.rotation.y, hipsRotY, k);
      m.hips.rotation.z = lerp(m.hips.rotation.z, hipsRotZ, k);
      m.hips.scale.x = lerp(m.hips.scale.x, hipsScaleX, k);
      m.hips.scale.y = lerp(m.hips.scale.y, hipsScaleY, k);
      m.hips.scale.z = lerp(m.hips.scale.z, hipsScaleX, k);

      // Ground shadow reacts to height
      var lift = Math.max(0, m.hips.position.y - (-0.28));
      var shScale = Math.max(0.62, 1.0 - lift * 0.9);
      m.shadowMesh.scale.set(shScale, shScale, 1);
      m.shadowMesh.position.x = m.hips.position.x * 0.7;

      m.torso.rotation.x = lerp(m.torso.rotation.x, torsoRotX, k);
      m.torso.rotation.y = lerp(m.torso.rotation.y, torsoRotY, k);
      m.torso.rotation.z = lerp(m.torso.rotation.z, torsoRotZ, k);

      m.headGroup.rotation.x = lerp(m.headGroup.rotation.x, headRotX, k);
      m.headGroup.rotation.y = lerp(m.headGroup.rotation.y, headRotY, k);
      m.headGroup.rotation.z = lerp(m.headGroup.rotation.z, headRotZ, k);

      var es = lerp(m.leftEar.scale.x, earScale, k);
      m.leftEar.scale.set(es, es * 0.95, 0.72);
      m.rightEar.scale.set(es, es * 0.95, 0.72);

      m.antennaPivot.rotation.x = lerp(m.antennaPivot.rotation.x, antRotX, k);
      m.antennaPivot.rotation.z = lerp(m.antennaPivot.rotation.z, antRotZ, k);

      // Orb color + glow
      inst.orbColor.lerp(inst.targetOrbColor, Math.min(1, dt * 8));
      m.orbMat.color.copy(inst.orbColor);
      m.orbMat.emissive.copy(inst.orbColor);
      m.orbMat.emissiveIntensity = lerp(m.orbMat.emissiveIntensity, orbEmissive, k);
      m.glowMat.color.copy(inst.orbColor);
      m.orbLight.color.copy(inst.orbColor);
      m.orbLight.intensity = lerp(m.orbLight.intensity, orbLightInt, k);
      var os = lerp(m.orbGroup.scale.x, orbScale, k);
      m.orbGroup.scale.set(os, os, os);
      if (st === 'thinking' && !reduced) {
        m.orbGroup.rotation.y += dt * 4.5;
      }

      m.leftArm.rotation.x = lerp(m.leftArm.rotation.x, lArmX, k);
      m.leftArm.rotation.z = lerp(m.leftArm.rotation.z, lArmZ, k);
      m.rightArm.rotation.x = lerp(m.rightArm.rotation.x, rArmX, k);
      m.rightArm.rotation.z = lerp(m.rightArm.rotation.z, rArmZ, k);

      m.leftLeg.rotation.x = lerp(m.leftLeg.rotation.x, lLegX, k);
      m.leftLeg.rotation.z = lerp(m.leftLeg.rotation.z, lLegZ, k);
      m.rightLeg.rotation.x = lerp(m.rightLeg.rotation.x, rLegX, k);
      m.rightLeg.rotation.z = lerp(m.rightLeg.rotation.z, rLegZ, k);

      // Pupils
      m.leftEye.pupil.position.x = lerp(m.leftEye.pupil.position.x, pupilX, k);
      m.leftEye.pupil.position.y = lerp(m.leftEye.pupil.position.y, pupilY, k);
      m.rightEye.pupil.position.x = lerp(m.rightEye.pupil.position.x, pupilX, k);
      m.rightEye.pupil.position.y = lerp(m.rightEye.pupil.position.y, pupilY, k);

      // Periodic blinking
      if (!reduced) {
        if (inst.blinkProg < 0 && t >= inst.nextBlink) {
          inst.blinkProg = 0;
        }
        var lidRot = -1.65;
        if (inst.blinkProg >= 0) {
          inst.blinkProg += dt / 0.16;
          if (inst.blinkProg >= 1) {
            inst.blinkProg = -1;
            inst.nextBlink = t + 2.6 + (Math.sin(t * 12.7) * 0.5 + 0.5) * 2.2;
          } else {
            var bAmt = Math.sin(inst.blinkProg * Math.PI);
            lidRot = lerp(-1.65, 0.08, bAmt);
          }
        }
        m.leftEye.lid.rotation.x = lidRot;
        m.rightEye.lid.rotation.x = lidRot;
      } else {
        m.leftEye.lid.rotation.x = -1.65;
        m.rightEye.lid.rotation.x = -1.65;
      }

      // Mouth animation
      if (mouthOpen > 0.06) {
        m.openMouth.visible = true;
        m.openMouth.scale.y = lerp(m.openMouth.scale.y, 0.25 + mouthOpen * 0.95, Math.min(1, dt * 20));
        m.openMouth.scale.x = lerp(m.openMouth.scale.x, 0.92 + mouthOpen * 0.18, Math.min(1, dt * 20));
        m.smileMesh.visible = false;
      } else {
        m.openMouth.visible = false;
        m.openMouth.scale.y = 0.01;
        m.smileMesh.visible = true;
      }

      renderer.render(scene, camera);
      inst.raf = requestAnimationFrame(step);
    }

    inst.raf = requestAnimationFrame(step);
    return true;
  }

  function unmount() {
    var inst = INST;
    if (!inst) return;
    INST = null;
    if (inst.raf) cancelAnimationFrame(inst.raf);
    if (inst.onResize) window.removeEventListener('resize', inst.onResize);
    if (inst.canvas && inst.onContextLost) {
      inst.canvas.removeEventListener('webglcontextlost', inst.onContextLost, false);
    }
    if (inst.callEl) inst.callEl.classList.remove('vc-3d-on');
    try {
      var d = inst.mascot && inst.mascot.disposables;
      if (d) {
        for (var i = 0; i < d.geos.length; i++) d.geos[i].dispose();
        for (var j = 0; j < d.mats.length; j++) d.mats[j].dispose();
        for (var k = 0; k < d.texs.length; k++) d.texs[k].dispose();
      }
      inst.renderer.dispose();
      if (inst.renderer.forceContextLoss) inst.renderer.forceContextLoss();
    } catch (e) { /* already disposed */ }
    if (inst.container) inst.container.textContent = '';
  }

  function setState(st) {
    if (!INST) return;
    INST.state = normalizeState(st);
  }

  function setLevel(lvl) {
    if (!INST) return;
    var n = Number(lvl);
    INST.level = isFinite(n) ? Math.max(0, Math.min(1, n)) : 0;
  }

  function isActive() {
    return !!INST;
  }

  window.MAvatar3D = {
    mount: mount,
    unmount: unmount,
    setState: setState,
    setLevel: setLevel,
    isActive: isActive
  };
})();
