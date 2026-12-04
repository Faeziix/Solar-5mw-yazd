import * as THREE from 'three';
import {OrbitControls} from 'three/addons/controls/OrbitControls.js';
import '@fontsource/inter/400.css';
import '@fontsource/inter/600.css';
import '@fontsource/inter-tight/700.css';
import './nav.css';
import './style.css';
{
const $ = id => document.getElementById(id);
const msg = $('msg'), view = $('view');
const esc = s => String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let D;
try { const r = await fetch(`${import.meta.env.BASE_URL}scene.json`); D = await r.json(); }
catch (e) { msg.textContent = 'The model file could not be loaded.'; throw e; }

const G = D.geom, XC = D.site.xc, YC = 96, RAD = Math.PI / 180;
const TAN = Math.tan(G.tilt * RAD), SIN = Math.sin(G.tilt * RAD), COS = Math.cos(G.tilt * RAD);
const V = (x, y, h = 0) => new THREE.Vector3(x - XC, h, -(y - YC));
const fmt = (n, d = 0) => Number(n).toLocaleString('en-GB', {minimumFractionDigits: d, maximumFractionDigits: d});
const COLS = D.colours.map(c => new THREE.Color(`rgb(${c})`));

// header figures and notes
const sm = D.summary, en = D.energy;
$('figs').innerHTML = [[`${fmt(sm.p_dc_mwp, 3)} MWp`, `${fmt(sm.export_mw, 1)} MWac export`], [fmt(sm.n_tables), `tables, ${fmt(sm.n_modules)} modules`],
  [fmt(sm.n_strings), `strings on ${sm.n_inverters} inverters`], [`${fmt(en.p50_mwh)} MWh`, `P50 year 1, ${fmt(en.specific_yield)} kWh/kWp`]]
  .map(([b, s]) => `<div><b>${esc(b)}</b><span>${esc(s)}</span></div>`).join('');
$('key').innerHTML = D.colours.map((c, i) => `<li><i style="background:rgb(${esc(c)})"></i>INV-${String(i + 1).padStart(2, '0')} and INV-${i + 10}</li>`).join('');
$('mid').innerHTML = `Built from design model ${esc(D.model_id)}, ${esc(D.checks.pass)} of ${esc(D.checks.n)} design checks passing, the same model as the <a href="./drawings.html">drawing set</a>.`;

// renderer, scene, camera
let renderer;
try { renderer = new THREE.WebGLRenderer({antialias: true}); }
catch (e) { msg.textContent = 'This browser cannot show WebGL, so the 3D model cannot open here.'; throw e; }
renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
renderer.shadowMap.enabled = true; renderer.shadowMap.type = THREE.PCFSoftShadowMap;
renderer.toneMapping = THREE.ACESFilmicToneMapping;
view.prepend(renderer.domElement);
const scene = new THREE.Scene();
scene.background = new THREE.Color('#b9cfe4');
scene.fog = new THREE.Fog('#cfdbe4', 700, 2200);
const camera = new THREE.PerspectiveCamera(38, 1, 0.3, 5000);
const controls = new OrbitControls(camera, renderer.domElement);
controls.enableDamping = true; controls.screenSpacePanning = false;
controls.maxPolarAngle = Math.PI / 2 - 0.02; controls.minDistance = 3; controls.maxDistance = 1400;

const hemi = new THREE.HemisphereLight('#dbe8f7', '#b59e74', 1.15); scene.add(hemi);
const sun = new THREE.DirectionalLight('#fff1dc', 3.0);
sun.castShadow = true;
const msz = Math.min(4096, renderer.capabilities.maxTextureSize);
sun.shadow.mapSize.set(msz, msz); sun.shadow.bias = -0.0004; sun.shadow.normalBias = 0.04;
scene.add(sun, sun.target);

const mat = (c, o = {}) => new THREE.MeshStandardMaterial({color: c, roughness: .85, ...o});
const flat = (pts, y, m) => {
  const sh = new THREE.Shape(pts.outer.map(([x, yy]) => new THREE.Vector2(x - XC, yy - YC)));
  for (const h of pts.holes || []) sh.holes.push(new THREE.Path(h.map(([x, yy]) => new THREE.Vector2(x - XC, yy - YC))));
  const g = new THREE.ShapeGeometry(sh); g.rotateX(-Math.PI / 2);
  const me = new THREE.Mesh(g, m); me.position.y = y; me.receiveShadow = true; scene.add(me); return me;
};
const line = (pts, h, color, parent = scene) => {
  const g = new THREE.BufferGeometry().setFromPoints(pts.map(([x, y]) => V(x, y, h)));
  const l = new THREE.Line(g, new THREE.LineBasicMaterial({color})); parent.add(l); return l;
};
const box = (w, h, d, m, x, y, z0, shadow = true) => {
  const me = new THREE.Mesh(new THREE.BoxGeometry(w, h, d), m);
  me.position.copy(V(x, y, z0 + h / 2)); me.castShadow = shadow; me.receiveShadow = true; scene.add(me); return me;
};

// ground, graded area, roads, boundary, ditch, outside road, 20 kV line
const ground = new THREE.Mesh(new THREE.PlaneGeometry(5000, 5000).rotateX(-Math.PI / 2), mat('#d2bd93', {roughness: 1}));
ground.receiveShadow = true; scene.add(ground);
flat({outer: D.site.fence}, 0.01, mat('#c8b38a', {roughness: 1}));
for (const r of D.site.roads) flat(r, 0.025, mat('#e3d8c1', {roughness: 1}));
line([...D.site.boundary, D.site.boundary[0]], 0.06, '#b3261e');
line(D.site.ditch, 0.05, '#6b4f33');
const sx = D.site, ay = sx.access_y, gy = sx.gate.y;
flat({outer: [[-60, ay[0]], [520, ay[0]], [520, ay[1]], [-60, ay[1]]]}, 0.02, mat('#7a756e', {roughness: .95}));
flat({outer: [[XC - 3, gy], [XC + 3, gy], [XC + 3, ay[0]], [XC - 3, ay[0]]]}, 0.02, mat('#e3d8c1', {roughness: 1}));
const poleX = []; for (let x = -20; x <= 480; x += 50) poleX.push(x); poleX.push(sx.tap.x); poleX.sort((a, b) => a - b);
const concrete = mat('#9b978f');
for (const x of poleX) { box(0.36, 11, 0.36, concrete, x, sx.ohl_y, 0); box(0.14, 0.14, 2.6, concrete, x, sx.ohl_y, 10.4); }
for (const dz of [-1.1, 0, 1.1]) for (let i = 0; i < poleX.length - 1; i++) {
  const a = poleX[i], b = poleX[i + 1], pts = [];
  for (let k = 0; k <= 12; k++) { const t = k / 12; pts.push(new THREE.Vector3(a + (b - a) * t - XC, 10.5 - 0.7 * 4 * t * (1 - t), -(sx.ohl_y - YC) + dz)); }
  scene.add(new THREE.Line(new THREE.BufferGeometry().setFromPoints(pts), new THREE.LineBasicMaterial({color: '#3b3d40'})));
}

// fence: posts and chain-link panels every 3 m, gap at the gate
const fenceGrp = new THREE.Group(); scene.add(fenceGrp);
const fpieces = [];
const fp = sx.fence;
for (let i = 0; i < fp.length - 1; i++) {
  const [x0, y0] = fp[i], [x1, y1] = fp[i + 1], L = Math.hypot(x1 - x0, y1 - y0), n = Math.ceil(L / 3);
  for (let k = 0; k < n; k++) {
    const t0 = k / n, t1 = (k + 1) / n, mx = x0 + (x1 - x0) * (t0 + t1) / 2, my = y0 + (y1 - y0) * (t0 + t1) / 2;
    if (Math.abs(mx - XC) < 3.2 && Math.abs(my - gy) < 3) continue;
    fpieces.push([mx, my, L / n, Math.atan2(y1 - y0, x1 - x0), x0 + (x1 - x0) * t0, y0 + (y1 - y0) * t0]);
  }
}
const m4 = new THREE.Matrix4(), q = new THREE.Quaternion(), e = new THREE.Euler(), one = new THREE.Vector3(1, 1, 1), sc = new THREE.Vector3();
const panels = new THREE.InstancedMesh(new THREE.PlaneGeometry(1, 2.4), new THREE.MeshBasicMaterial({color: '#5d6166', transparent: true, opacity: .2, side: THREE.DoubleSide, depthWrite: false}), fpieces.length);
const fposts = new THREE.InstancedMesh(new THREE.CylinderGeometry(.03, .03, 2.4, 6), mat('#8a8f95', {metalness: .5}), fpieces.length);
fpieces.forEach(([mx, my, w, a, px, py], i) => {
  e.set(0, a, 0); q.setFromEuler(e);
  panels.setMatrixAt(i, m4.compose(V(mx, my, 1.2), q, sc.set(w, 1, 1)));
  fposts.setMatrixAt(i, m4.compose(V(px, py, 1.2), q, one));
});
fenceGrp.add(panels, fposts);

// module texture: 144 half-cells, 6 x 24, light so the instance colour tints it
const cv = document.createElement('canvas'); cv.width = 128; cv.height = 256;
const cx = cv.getContext('2d');
cx.fillStyle = '#c3cad4'; cx.fillRect(0, 0, 128, 256);
cx.fillStyle = '#5f6a7c'; cx.fillRect(4, 4, 120, 248);
for (let c = 0; c < 6; c++) for (let r = 0; r < 24; r++) {
  const y = 6 + r * 10.1 + (r >= 12 ? 2 : 0);
  cx.fillStyle = '#f3f5f9'; cx.fillRect(6 + c * 19.5, y, 18.3, 9.2);
}
const tex = new THREE.CanvasTexture(cv); tex.colorSpace = THREE.SRGBColorSpace; tex.anisotropy = renderer.capabilities.getMaxAnisotropy();

// tables: modules, rafters, purlins, posts
const T = new Map(D.tables.map(t => [t[3], t]));
const NS = G.per_string, S = D.strings;
const modMesh = new THREE.InstancedMesh(new THREE.BoxGeometry(G.mod_w, 0.035, G.mod_l), new THREE.MeshStandardMaterial({map: tex, roughness: .32, metalness: .15}), S.length * NS);
modMesh.castShadow = true; modMesh.receiveShadow = true;
e.set(G.tilt * RAD, 0, 0); const qt = new THREE.Quaternion().setFromEuler(e);
S.forEach((s, si) => {
  const [, x0, x1, y0, y1, , , , tab] = s, t = T.get(tab), yc = (y0 + y1) / 2, d = yc - t[1], p = (x1 - x0) / NS;
  for (let i = 0; i < NS; i++) modMesh.setMatrixAt(si * NS + i, m4.compose(V(x0 + (i + .5) * p, yc, G.lower + d * TAN + .02), qt, one));
});
scene.add(modMesh);
const steel = mat('#a3a8ae', {metalness: .55, roughness: .45});
const nT = D.tables.length, PUR = [0.55, 1.75, 2.83, 4.03];
const raf = new THREE.InstancedMesh(new THREE.BoxGeometry(.07, .12, G.slope), steel, nT * G.frames);
const pur = new THREE.InstancedMesh(new THREE.BoxGeometry(G.len, .07, .09), steel, nT * PUR.length);
const post = new THREE.InstancedMesh(new THREE.BoxGeometry(.13, 1, .13), steel, nT * G.frames * 2);
let ir = 0, ip = 0, io = 0;
for (const [tx, ty] of D.tables) {
  const span = (G.len - 2 * G.overhang) / (G.frames - 1);
  for (let k = 0; k < G.frames; k++) {
    const fx = tx + G.overhang + k * span;
    raf.setMatrixAt(ir++, m4.compose(V(fx, ty + G.depth / 2, G.lower + (G.depth / 2) * TAN - .13), qt, one));
    for (const dp of [G.front_post, G.rear_post]) {
      const h = G.lower + dp * TAN - .2;
      post.setMatrixAt(io++, m4.compose(V(fx, ty + dp, h / 2), q.identity(), sc.set(1, h, 1)));
    }
  }
  for (const s of PUR) pur.setMatrixAt(ip++, m4.compose(V(tx + G.len / 2, ty + s * COS, G.lower + s * SIN - .065), qt, one));
}
for (const m of [raf, pur, post]) { m.castShadow = true; m.receiveShadow = true; scene.add(m); }

// inverters, MV skids, control building, water tanks
const white = mat('#eceff2', {roughness: .6}), grey = mat('#77818b', {roughness: .55, metalness: .3}), dark = mat('#2d333a');
for (const v of D.inverters) box(1.05, .72, .33, white, v.x, v.y, .95);
for (const st of D.stations) {
  box(st.w + 1, .2, st.h + 1, mat('#b9b5ad'), st.x, st.y, 0);
  for (const [dx, w, h, m] of [[-2.65, 2.5, 2.3, white], [0, 2.6, 2.4, grey], [2.75, 1.9, 2.0, white]]) box(w, h, st.h * .7, m, st.x + dx, st.y, .2);
}
const pc = D.poc;
box(pc.w, 3.4, pc.h, white, pc.x, pc.y, 0); box(pc.w + .4, .25, pc.h + .4, mat('#8c939a'), pc.x, pc.y, 3.4);
box(1.1, 2.2, .06, dark, pc.x - 2, pc.y - pc.h / 2 - .03, 0, false);
for (const tk of sx.tanks) {
  const c = new THREE.Mesh(new THREE.CylinderGeometry(tk.r, tk.r, 3.2, 40), mat('#dde2e6', {roughness: .5}));
  c.position.copy(V(tk.x, tk.y, 1.6)); c.castShadow = true; c.receiveShadow = true; scene.add(c);
}

// cable routes
const cab = new THREE.Group(); scene.add(cab);
for (const p of D.dc) line(p, .07, '#2f6fd6', cab);
for (const c of D.lv) line(c.route, .09, '#f08a24', cab);
for (const c of D.mv) line(c.route, .11, '#d61f45', cab);

// colours
let mode = 'nat', selected = -1;
const base = new THREE.Color('#25385e'), tmp = new THREE.Color(), WHITE = new THREE.Color('#ffffff'), ACC = new THREE.Color('#ff4b2b');
const tabShade = new Map(D.tables.map((t, i) => [t[3], 1 + 0.05 * Math.sin(i * 12.9898)]));
function paint() {
  S.forEach((s, si) => {
    const inv = s[5], mp = s[6];
    if (si === selected) tmp.copy(ACC);
    else if (mode === 'nat') tmp.copy(base).multiplyScalar(tabShade.get(s[8]));
    else { tmp.copy(COLS[(inv - 1) % 9]); if (mode === 'str' && mp % 2 === 0) tmp.lerp(WHITE, .5); }
    for (let i = 0; i < NS; i++) modMesh.setColorAt(si * NS + i, tmp);
  });
  modMesh.instanceColor.needsUpdate = true; need = true;
}

// sun: declination, hour angle, elevation, azimuth from north
const LAT = 31.8 * RAD, dir = new THREE.Vector3();
let sunEl = 0, sunAz = 0;
function setSun() {
  const n = +$('day').value, hr = +$('hr').value;
  const dec = 23.44 * RAD * Math.sin(2 * Math.PI * (284 + n) / 365), H = 15 * (hr - 12) * RAD;
  const el = Math.asin(Math.sin(LAT) * Math.sin(dec) + Math.cos(LAT) * Math.cos(dec) * Math.cos(H));
  const azS = Math.atan2(Math.sin(H), Math.cos(H) * Math.sin(LAT) - Math.tan(dec) * Math.cos(LAT));
  sunEl = el / RAD; sunAz = azS / RAD + 180;
  const az = sunAz * RAD;
  dir.set(Math.cos(el) * Math.sin(az), Math.sin(el), -Math.cos(el) * Math.cos(az)).normalize();
  const up = el > 0;
  sun.intensity = up ? 3.0 * Math.min(1, Math.sin(el) * 3) : 0;
  hemi.intensity = up ? 1.15 : .35;
  const hh = Math.floor(hr), mm = Math.round((hr - hh) * 60);
  $('hrTxt').textContent = `${String(hh).padStart(2, '0')}:${String(mm).padStart(2, '0')}`;
  const st = $('sunTxt');
  if (!up) { st.textContent = 'The sun is below the horizon at this time.'; }
  else {
    const g = (sunAz - 180) * RAD, cg = Math.cos(g);
    const head = `Sun ${fmt(sunEl, 1)}° high, bearing ${fmt(sunAz)}°. `;
    if (cg <= 0.02) st.textContent = head + 'It is north of the east-west line, so the rows cannot shade each other.';
    else {
      const prof = Math.atan(Math.tan(el) / cg), needP = G.depth + (G.top - G.lower) / Math.tan(prof);
      st.innerHTML = esc(head) + (needP <= G.pitch
        ? `Rows need ${esc(fmt(needP, 2))} m pitch to stay clear; the plant has ${esc(fmt(G.pitch, 2))} m.`
        : `<b>Rows shade each other:</b> they would need ${esc(fmt(needP, 2))} m pitch, the plant has ${esc(fmt(G.pitch, 2))} m.`);
    }
  }
  need = true;
}
function fitShadow() {
  const t = controls.target, r = Math.min(340, Math.max(30, camera.position.distanceTo(t) * .85));
  sun.position.copy(t).addScaledVector(dir, 700); sun.target.position.copy(t); sun.target.updateMatrixWorld();
  const c = sun.shadow.camera; c.left = -r; c.right = r; c.top = r; c.bottom = -r; c.near = 300; c.far = 1100; c.updateProjectionMatrix();
}

// labels
const LBL = [
  ...D.stations.map(s => [s.tag, V(s.x, s.y, 3.2), 9999]),
  ['Control building', V(pc.x, pc.y, 4), 9999], ['Tap pole', V(sx.tap.x, sx.ohl_y, 11.5), 9999],
  ...D.inverters.map(v => [v.tag, V(v.x, v.y, 3), 110]),
];
const lblEls = LBL.map(([t]) => { const d = document.createElement('div'); d.className = 'lbl'; d.textContent = t; $('lbls').appendChild(d); return d; });
const pv = new THREE.Vector3();
function placeLabels() {
  const on = $('t-lbl').checked, W = view.clientWidth, H = view.clientHeight;
  LBL.forEach(([, p, maxD], i) => {
    const d = camera.position.distanceTo(p); pv.copy(p).project(camera);
    const sy = (1 - pv.y) / 2 * H, vis = on && pv.z < 1 && d < maxD && Math.abs(pv.x) < 1.02 && sy > 64 && sy < H;
    const el = lblEls[i]; el.style.display = vis ? '' : 'none';
    if (vis) { el.style.left = `${(pv.x + 1) / 2 * W}px`; el.style.top = `${sy}px`; }
  });
}

// views
const VIEWS = {
  site: [V(XC - 165, -95, 112), V(XC + 25, 104, 0)],
  block: [V(XC - 42, 52, 26), V(XC - 8, 86, 1)],
  rows: [V(203, 15.6, 3.2), V(150, 22, 1.0)],
  top: [V(XC, 95.5, 560), V(XC, 96, 0)],
};
const RM = matchMedia('(prefers-reduced-motion: reduce)');
let tw = null;
function go(k, now) {
  for (const b of ['site', 'block', 'rows', 'top']) $('v-' + b).setAttribute('aria-pressed', String(b === k));
  const [p, t] = VIEWS[k];
  if (now || RM.matches) { camera.position.copy(p); controls.target.copy(t); need = true; return; }
  tw = {p0: camera.position.clone(), t0: controls.target.clone(), p, t, s: performance.now()};
}
for (const k of Object.keys(VIEWS)) $('v-' + k).addEventListener('click', () => go(k));

// picking
const ray = new THREE.Raycaster(), ndc = new THREE.Vector2();
let down = null;
renderer.domElement.addEventListener('pointerdown', ev => { down = [ev.clientX, ev.clientY]; });
renderer.domElement.addEventListener('pointerup', ev => {
  if (!down || Math.hypot(ev.clientX - down[0], ev.clientY - down[1]) > 5) return;
  const r = renderer.domElement.getBoundingClientRect();
  ndc.set((ev.clientX - r.left) / r.width * 2 - 1, -(ev.clientY - r.top) / r.height * 2 + 1);
  ray.setFromCamera(ndc, camera);
  const hit = ray.intersectObject(modMesh)[0];
  selected = hit ? Math.floor(hit.instanceId / NS) : -1;
  showSel(); paint();
});
function showSel() {
  const box_ = $('sel');
  if (selected < 0) { box_.innerHTML = '<h3>Selected string</h3><p>Click any module to see its string, inverter, MPPT input and cable run.</p>'; return; }
  const [id, , , , , inv, mp, inp, tab, run] = S[selected];
  const v = D.inverters[inv - 1];
  const rows = [['String', id], ['Inverter', `${v.tag}, MVS-${v.st}`], ['MPPT input', `MPPT ${String(mp).padStart(2, '0')}, input ${inp} (${inp === 1 ? 'lower' : 'upper'} row)`],
    ['Table', tab], ['Modules', `${NS} in series`], ['DC cable run', `${fmt(run, 1)} m, + and −`]];
  box_.innerHTML = '<h3>Selected string</h3><dl>' + rows.map(([a, b]) => `<dt>${esc(a)}</dt><dd>${esc(b)}</dd>`).join('') + '</dl>';
}

// controls wiring
const MODES = {nat: 'c-nat', inv: 'c-inv', str: 'c-str'};
for (const [k, id] of Object.entries(MODES)) $(id).addEventListener('click', () => {
  mode = k; for (const [kk, ii] of Object.entries(MODES)) $(ii).setAttribute('aria-pressed', String(kk === k)); paint();
});
$('t-cab').addEventListener('change', ev => { cab.visible = ev.target.checked; need = true; });
$('t-fen').addEventListener('change', ev => { fenceGrp.visible = ev.target.checked; need = true; });
$('t-lbl').addEventListener('change', () => { need = true; });
$('day').addEventListener('change', setSun); $('hr').addEventListener('input', setSun);
controls.addEventListener('change', () => { need = true; });

// size, loop
let need = true;
const ro = new ResizeObserver(() => {
  const w = view.clientWidth, h = view.clientHeight; if (!w || !h) return;
  renderer.setSize(w, h); camera.aspect = w / h; camera.updateProjectionMatrix(); need = true;
});
ro.observe(view);
const arrow = $('nArrow');
const hv = location.hash.slice(1);
go(VIEWS[hv] ? hv : 'site', true);
paint(); setSun();
const ease = t => t < .5 ? 4 * t ** 3 : 1 - ((-2 * t + 2) ** 3) / 2;
function loop(now) {
  requestAnimationFrame(loop);
  if (tw) {
    const k = Math.min(1, (now - tw.s) / 1100), u = ease(k);
    camera.position.lerpVectors(tw.p0, tw.p, u); controls.target.lerpVectors(tw.t0, tw.t, u);
    if (k >= 1) tw = null; need = true;
  }
  if (controls.update()) need = true;
  if (!need) return;
  need = false;
  fitShadow(); renderer.render(scene, camera); placeLabels();
  arrow.style.transform = `rotate(${controls.getAzimuthalAngle() / RAD}deg)`;
}
msg.remove();
requestAnimationFrame(loop);
}
