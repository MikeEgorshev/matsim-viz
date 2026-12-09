'use strict';
/* MATSim Viz client. matsim_viz.py supplies the data. CacheBuilder in that file describes the record layout. */

const $ = (id) => document.getElementById(id);
const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
const hms = (t) => [t / 3600, (t / 60) % 60, t % 60].map((v) => String(Math.floor(v)).padStart(2, '0')).join(':');
const num = (v, d = 0) => v.toLocaleString('en-US', {minimumFractionDigits: d, maximumFractionDigits: d});
let RUN = new URLSearchParams(location.search).get('run');  // scenario id; null on the main menu
async function api(path, binary) {
  // each request for scenario data names the scenario
  const scoped = RUN && path.startsWith('/api/') && path !== '/api/runs';
  const r = await fetch(scoped ? `${path}${path.includes('?') ? '&' : '?'}run=${encodeURIComponent(RUN)}` : path);
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `${path}: ${r.status}`);
  return binary ? r.arrayBuffer() : r.json();
}

// Data-visualization palette for a dark surface. On the map, two dots of different classes can be adjacent,
// and only the first three colors pass the all-pairs check. The other vehicle kinds go into "Other".
const SERIES = ['#3987e5', '#d95926', '#199e70', '#c98500', '#d55181', '#0ca30c', '#9085e9', '#e66767'];
const CLASSES = [
  {name: 'Cars', rgb: [57, 135, 229], r: 5},
  {name: 'Public transport', rgb: [217, 89, 38], r: 9},
  {name: 'Trucks', rgb: [25, 158, 112], r: 7},
  {name: 'Other', rgb: [137, 135, 129], r: 5},
];
const classOf = (kind) => (kind === 'car' ? 0 : kind === 'pt' ? 1 : /^(truck|freight|hgv)/.test(kind) ? 2 : 3);
// the order of the modes sets the color of a series: the color belongs to the mode, not to its position in the table
const MODES = {car: 'car', pt: 'PT', truck: 'truck', taxi: 'taxi', ride: 'car passenger', walk: 'walk', bike: 'bike'};
const INK = [240, 239, 236];
// the network itself: light and nearly opaque, so that it stands out from the roads of the base map
const LINK = [196, 194, 186], LINK_A = 185, LINK_PALE_A = 70;
const SPEED = [  // traffic state: the ratio of the speed to the free speed
  {min: 0.7, name: 'Free flow: 70 % of free speed or more', rgb: LINK},
  {min: 0.5, name: 'Slow: 50-70 %', rgb: [250, 178, 25]},
  {min: 0.3, name: 'Heavy: 30-50 %', rgb: [236, 131, 90]},
  {min: 0, name: 'Congested: less than 30 %', rgb: [208, 59, 59]},
];
const FLOW = [  // one hue from dark to light: a larger flow is lighter
  {min: 2500, rgb: [183, 211, 246]}, {min: 1500, rgb: [134, 182, 239]}, {min: 1000, rgb: [85, 152, 231]},
  {min: 600, rgb: [42, 120, 214]}, {min: 300, rgb: [28, 92, 171]}, {min: 100, rgb: [16, 66, 129]},
];
const EDITED = [255, 196, 46], SELECTED = [255, 255, 255];  // links with an edit, links of the object in the editor
const TRIPS = [{rgb: [201, 133, 0], ink: [240, 184, 70]}, {rgb: [144, 133, 233], ink: [186, 178, 246]}];  // generation, absorption
const NODE_ZOOM = 14, NODE_ZOOM_ALL = 16;  // node circles: the intersections from the first zoom, all nodes from the second
const OD_CELL_PX = 90;                     // trip ends: one circle for the links in a square of this size
const OFFSET_M = 3;  // offset to the right of the link axis, so that the two directions do not overlap
const LIBS = 'https://unpkg.com/';
const STATE = {running: 'Running', completed: 'Completed', stopped: 'Stopped', nolog: 'No log'};

const S = {
  net: null, n: 0, src: null, meta: null, t: 0, playing: false, speed: 60, live: false, mode: 'kind',
  show: [true, true, true, true], chunks: new Map(), bins: new Map(), bin: -1, dirty: true,
  last: performance.now(), status: null, sample: 0.1, storage: 1, linkData: null,
  paint: 0, turnKey: '', turnData: null, turnOf: null,  // number of the last paint; the turn curves of the view
  R: null, shown: 0, counts: [0, 0, 0, 0],  // chunk of the last frame, vehicles in the frame, vehicles by class
  edits: new Map(), sel: null, testNo: 0,   // link -> edited attributes; the object in the editor; number of the last test
  od: null, odShow: [false, false], odKey: '', odPts: [], odMax: 1,  // trip ends by link, and their circles at this zoom
  odPeriod: 0, odPeriods: [], odLab: [[], []], odLabKey: '',  // 0 is the day, then the periods; the labels of the view
};
let map, overlay, SRC, TGT, DX, DY, FFT, TT0, QSTEP, QCNT, LCOL, LW, POS, COL, RAD, PICK, KCLASS = [];
// Turn links of expanded intersections: a curve from SRC to TGT with the control point CX, CY (NaN: a straight link).
// The curve is drawn with TURN_SEG segments; TLTGT is the target of the straight-link layer, where a turn has length zero.
// The curves are drawn only for the view, and only if the view has TURN_MAX segments or less: a city has millions of
// them, and each one costs time in each frame. If not, a turn is its chord in the straight-link layer (target TLCH).
// The segments are in the order of the cells of a grid (TG; TCS is the first segment of each cell), thus the segments
// of one row of cells in the view are one range. VT has the buffers for the segments of the view.
const TURN_SEG = 8, TURN_MAX = 200000, TURN_CELL = [0.01, 0.0075];  // a cell is approximately 800 m
let CX, CY, TLTGT, TLCH, TSRC, TTGT, TOF, TD, APPR, TCS, TG = {w: 0}, LPOS, LCOL32, SCOL32;
const VT = {cap: 0};
const LABEL_ZOOM = 16.5, LABEL_MAX = 3000;  // node delay labels: from this zoom, at most this number in the view
// Links with a shape (bend points): the offset polyline SHP from the point SHS (-1: no shape), SHC points, SHCUM length
// along it; the segments SSRC, STGT of their layer, with the link SOF of each segment.
let SHS, SHC, SHP, SHCUM, SSRC, STGT, SCOL, SW, SOF;
// Sites: a node, or an expanded intersection with all its ports. SF, ST: the site at the start and at the end of each
// link; SX, SY: its position; NODES: the circles of the map; TAP, TEX: approach link and exit link of a turn link.
let SF, ST, SX, SY, NODES, TAP, TEX;

// --------------------------------------------------------------------- start

// Full-page message: a load state or an error. An empty heading removes the message.
function message(head, text = '', link = false) {
  $('msg').style.display = head ? 'grid' : 'none';
  $('msghead').textContent = head;
  $('msgtext').textContent = text;
  $('msglink').hidden = !link;
}

// The map libraries load only on the map page: the main menu must open immediately and without the internet.
function loadLibs() {
  const css = document.createElement('link');
  css.rel = 'stylesheet';
  css.href = `${LIBS}maplibre-gl@4.7.1/dist/maplibre-gl.css`;
  document.head.insertBefore(css, document.head.querySelector('style'));  // the page styles must stay stronger
  return Promise.all(['maplibre-gl@4.7.1/dist/maplibre-gl.js', 'deck.gl@9.1.0/dist.min.js'].map((src) => new Promise((ok, fail) => {
    const s = document.createElement('script');
    s.src = LIBS + src; s.onload = ok; s.onerror = fail;
    document.head.append(s);
  })));
}

async function start() {
  const list = await api('/api/runs');
  if (!RUN && list.runs.length !== 1) return showMenu(list);
  RUN = RUN || list.runs[0].id;  // one scenario: the menu has nothing to select
  document.body.className = '';
  fillRuns(list);
  message('Loading the scenario…', 'The first time, the server reads the network. This can take some seconds.');
  try { await loadLibs(); } catch (e) {
    return message('The map libraries did not load',
      'Access to unpkg.com is necessary (MapLibre GL and deck.gl). Check the network connection and load the page again.');
  }
  const [run, net] = await Promise.all([api('/api/run'), api('/api/network')]);
  $('runname').textContent = run.path.split(/[\\/]/).slice(-3).join(' / ');
  $('runname').title = run.path;
  document.title = `MATSim Viz - ${run.name}`;
  S.sample = parseFloat(run.cfg['qsim.flowCapacityFactor']) || 1;
  S.storage = parseFloat(run.cfg['qsim.storageCapacityFactor']) || S.sample;
  S.interval = run.cfg['controller.writeEventsInterval'];
  S.outline = run.area;  // GeoJSON of the area boundary, or null
  prepareNetwork(net);
  loadEdits();
  if (S.outline) S.bounds = geoBounds(S.outline) || S.bounds;  // the map opens on the outlined area

  let style = 'https://basemaps.cartocdn.com/gl/dark-matter-gl-style/style.json';
  try { await api(style); } catch (e) {  // no internet: a map without a base map
    style = {version: 8, sources: {}, layers: [{id: 'bg', type: 'background', paint: {'background-color': '#0d0d0d'}}]};
  }
  message('');
  // the side panels and the time bar cover the map edges: if the window is wide enough, the outlined area is clear of them
  const room = S.outline && innerWidth - 660 >= 120;
  map = new maplibregl.Map({container: 'map', style, bounds: S.bounds,
    fitBoundsOptions: {padding: room ? {top: 30, bottom: 110, left: 315, right: 345} : 60}, attributionControl: {compact: true}});
  map.addControl(new maplibregl.NavigationControl({showCompass: false}), 'bottom-right');
  // a link is one pixel wide: a click needs a tolerance. A pointer move makes deck.gl draw all pickable layers again
  // to find the object below the pointer; the map shows nothing on hover, thus this pass is off.
  overlay = new deck.MapboxOverlay({layers: [], pickingRadius: 6, layerFilter: ({renderPass}) => renderPass !== 'picking:hover'});
  map.addControl(overlay);
  map.on('zoom', () => { S.dirty = true; });
  map.on('moveend', () => { S.dirty = true; });  // the node delay labels follow the view

  paintLinks();
  bindUi();
  drawLegend();
  await pollStatus();
  setInterval(pollStatus, 2000);
  requestAnimationFrame(tick);
}

// ----------------------------------------------------------------- main menu

function ago(t) {
  const s = Date.now() / 1000 - t;
  if (!t) return '';
  if (s < 90) return 'now';
  if (s < 5400) return `${Math.round(s / 60)} min ago`;
  if (s < 129600) return `${Math.round(s / 3600)} h ago`;
  if (s < 30 * 86400) return `${Math.round(s / 86400)} d ago`;
  return new Date(t * 1000).toISOString().slice(0, 10);
}

// Can the map show vehicles for this run? It needs an events file or a recording of the live module.
const watchable = (r) => r.events > 0 || r.live;

function card(r) {
  const it = r.iteration, last = r.last_iteration;
  const done = r.state === 'completed' ? 100 : it !== null && last ? Math.min(100, 100 * it / last) : 0;
  const line = it === null ? 'No run log'
    : `Iteration ${it}${last ? ` of ${last}` : ''}${r.state === 'running' && r.phase ? ` · ${r.phase}${r.clock ? ` ${r.clock}` : ''}` : ''}`;
  const facts = [
    r.live ? 'Live module' : r.events ? `${r.events} events ${r.events === 1 ? 'file' : 'files'}` : 'Statistics only',
    r.updated ? `Updated ${ago(r.updated)}` : '',
  ].filter(Boolean).join(' · ');
  return `<a class="card ${r.state}${watchable(r) ? '' : ' noev'}" href="?run=${encodeURIComponent(r.id)}" title="${esc(r.id)}">
    <div class="top"><span class="pill ${r.state}"><i></i>${STATE[r.state]}</span><span class="chips">
      ${watchable(r) ? '' : '<span class="chip">No events</span>'}
      ${r.sample > 0 && r.sample < 1 ? `<span class="chip">${num(r.sample * 100, r.sample < 0.01 ? 1 : 0)} % sample</span>` : ''}</span></div>
    <h3>${esc(r.name)}</h3>
    <div class="prog"><b style="width:${done}%"></b></div>
    <div class="line">${esc(line)}</div>
    <div class="facts">${esc(facts)}</div></a>`;
}

function showMenu(list) {
  document.body.className = 'menu';
  const input = $('filter');
  const render = () => {
    const words = input.value.toLowerCase().split(/\s+/).filter(Boolean);
    const groups = new Map();
    for (const r of list.runs) {
      if ($('onlyev').checked && !watchable(r)) continue;
      if (!words.every((w) => r.id.toLowerCase().includes(w))) continue;
      if (!groups.has(r.group)) groups.set(r.group, []);
      groups.get(r.group).push(r);
    }
    // the most recent work first: a run in progress, then the newest log
    const rank = (r) => (r.state === 'running' ? 1e12 : 0) + r.updated;
    const sorted = [...groups].map(([g, rs]) => [g, rs.sort((a, b) => rank(b) - rank(a))])
      .sort((a, b) => rank(b[1][0]) - rank(a[1][0]));
    const focus = document.activeElement && document.activeElement.getAttribute('href');
    $('groups').innerHTML = sorted.map(([g, rs]) => `<section class="group">
      <h2>${esc(g.split('/').join(' / ') || 'Scenarios')}<span>${rs.length}</span></h2>
      <div class="cards">${rs.map(card).join('')}</div></section>`).join('')
      || `<p class="sub" style="margin-top:26px">${list.runs.length ? 'No scenario agrees with the filter.'
        : 'No MATSim run output directory was found.'}</p>`;
    if (focus) {  // the list is new after each poll: keep the keyboard position
      const again = [...document.querySelectorAll('.card')].find((a) => a.getAttribute('href') === focus);
      if (again) again.focus();
    }
    const running = list.runs.filter((r) => r.state === 'running').length;
    const shown = sorted.reduce((s, g) => s + g[1].length, 0), all = list.runs.length;
    $('count').textContent = `${shown < all ? `${shown} of ` : ''}${all} ${all === 1 ? 'scenario' : 'scenarios'}`
      + (running ? ` · ${running} running` : '');
    // the directory names only: a full path can contain a user name, and the page can go into a screen recording
    $('foot').textContent = 'The server answers only on this computer (127.0.0.1). Search directories: '
      + list.paths.map((p) => p.split(/[\\/]/).filter(Boolean).pop()).join(', ');
    $('foot').title = list.paths.join('\n');
  };
  input.oninput = $('onlyev').onchange = render;
  document.addEventListener('keydown', (e) => {
    if (e.key === '/' && e.target !== input) { e.preventDefault(); input.focus(); }
  });
  render();
  setInterval(async () => {
    try { list = await api('/api/runs'); } catch (e) { return; }  // the server stopped: keep the last list
    render();
  }, 5000);
}

// The scenario list on the map page. A new selection loads the page again: all state of the old scenario goes away.
function fillRuns(list) {
  const groups = new Map();
  for (const r of list.runs) {
    if (!groups.has(r.group)) groups.set(r.group, []);
    groups.get(r.group).push(r);
  }
  const sel = $('run');
  sel.innerHTML = [...groups].map(([g, rs]) => {
    const opts = rs.map((r) => {
      const tags = [r.state === 'running' ? 'running' : '', watchable(r) ? '' : 'no events'].filter(Boolean).join(', ');
      return `<option value="${esc(r.id)}">${esc(r.name)}${tags ? ` (${tags})` : ''}</option>`;
    }).join('');
    return g ? `<optgroup label="${esc(g.split('/').join(' / '))}">${opts}</optgroup>` : opts;
  }).join('');
  sel.value = RUN;
  sel.onchange = () => { location.search = `?run=${encodeURIComponent(sel.value)}`; };
  $('runrow').hidden = $('home').hidden = list.runs.length < 2;
}

// ------------------------------------------------------------ network and map

function prepareNetwork(net) {
  const n = S.n = net.ids.length;
  S.net = net;
  SRC = new Float64Array(2 * n); TGT = new Float64Array(2 * n);
  DX = new Float64Array(n); DY = new Float64Array(n);
  FFT = new Float32Array(n); TT0 = new Float32Array(n); QSTEP = new Float32Array(n);
  QCNT = new Uint16Array(n); LCOL = new Uint8Array(4 * n); LW = new Float32Array(n);
  // a subarea (cut-out) run: the number of links in the simulated area; the map opens on this area
  S.area = net.out.includes(1) ? net.out.filter((v) => !v).length : 0;
  const sh = net.shape || {i: [], n: [], x: [], y: []}, raw = new Int32Array(n).fill(-1), rawN = new Uint16Array(n);
  SHS = new Int32Array(n).fill(-1); SHC = new Uint16Array(n);
  for (let k = 0, o = 0; k < sh.i.length; o += sh.n[k], k++) { raw[sh.i[k]] = o; rawN[sh.i[k]] = sh.n[k]; }
  SHP = new Float64Array(2 * (sh.x.length + 2 * sh.i.length)); SHCUM = new Float32Array(sh.x.length + 2 * sh.i.length);
  let x0 = 180, y0 = 90, x1 = -180, y1 = -90, top = 0;
  for (let i = 0; i < n; i++) {
    const ax = net.x0[i], ay = net.y0[i], bx = net.x1[i], by = net.y1[i];
    const kx = 111320 * Math.cos((ay + by) * Math.PI / 360), ky = 110540;
    if (raw[i] >= 0) {  // a link with a shape: an offset polyline through its bend points
      const m = rawN[i];
      top = shapeLine(i, [[ax, ay], ...Array.from({length: m}, (_, j) => [sh.x[raw[i] + j], sh.y[raw[i] + j]]), [bx, by]], kx, ky, top);
      DX[i] = bx - ax; DY[i] = by - ay;
    } else {
    let ux = (bx - ax) * kx, uy = (by - ay) * ky;
    const len = Math.hypot(ux, uy) || 1;
    ux /= len; uy /= len;
    const ox = OFFSET_M * uy / kx, oy = -OFFSET_M * ux / ky;  // right normal
    SRC[2 * i] = ax + ox; SRC[2 * i + 1] = ay + oy; TGT[2 * i] = bx + ox; TGT[2 * i + 1] = by + oy;
    DX[i] = bx - ax; DY[i] = by - ay;
    }
    FFT[i] = Math.max(1, net.len[i] / net.fs[i]);
    TT0[i] = Math.floor(net.len[i] / net.fs[i]) + 1;  // QSim cannot traverse a link faster: its time step is one second
    QSTEP[i] = net.cell / (net.lanes[i] * S.storage) / Math.max(1, net.len[i]);
    if (!net.pt[i] && !(S.area && net.out[i])) { x0 = Math.min(x0, ax, bx); x1 = Math.max(x1, ax, bx); y0 = Math.min(y0, ay, by); y1 = Math.max(y1, ay, by); }
  }
  S.bounds = [[x0, y0], [x1, y1]];
  prepareSites(net);
  prepareTurns(net);
  prepareShapes();
  TLCH = Float64Array.from(TLTGT);
  for (let i = 0; i < n; i++) if (CX[i] === CX[i]) { TLCH[2 * i] = TGT[2 * i]; TLCH[2 * i + 1] = TGT[2 * i + 1]; }
  // deck.gl sends an attribute to the GPU again only if its descriptor is a new object: the positions keep theirs
  LPOS = {src: {value: SRC, size: 2}, tgt: {value: TLTGT, size: 2}, chord: {value: TLCH, size: 2},
    ssrc: {value: SSRC, size: 2}, stgt: {value: STGT, size: 2}};
  LCOL32 = new Uint32Array(LCOL.buffer); SCOL32 = new Uint32Array(SCOL.buffer);
}

// Position of each site: the mean of the link ends at it. Node circles: "main" has the sites with three approach links
// or more, "all" has each site with an approach link. A link for PT only is not an approach: its ends are stops.
function prepareSites(net) {
  const n = S.n, ns = net.sid.length, cnt = new Uint32Array(ns), deg = new Uint16Array(ns);
  SF = net.sf; ST = net.st;
  SX = new Float64Array(ns); SY = new Float64Array(ns);
  for (let i = 0; i < n; i++) {
    const a = SF[i], b = ST[i];
    SX[a] += net.x0[i]; SY[a] += net.y0[i]; cnt[a]++;
    SX[b] += net.x1[i]; SY[b] += net.y1[i]; cnt[b]++;
    if (a !== b && !net.pt[i]) deg[b]++;
  }
  const sets = {main: [], all: []};
  for (let k = 0; k < ns; k++) {
    SX[k] /= cnt[k] || 1; SY[k] /= cnt[k] || 1;
    if (deg[k] >= 1) sets.all.push(k);
    if (deg[k] >= 3) sets.main.push(k);
  }
  NODES = {};
  for (const [name, list] of Object.entries(sets)) {
    const pos = new Float64Array(2 * list.length);
    list.forEach((k, j) => { pos[2 * j] = SX[k]; pos[2 * j + 1] = SY[k]; });
    NODES[name] = {site: list, data: {length: list.length, attributes: {getPosition: {value: pos, size: 2}}}};
  }
}

// Polyline of link i shifted OFFSET_M to the right (a miter at each bend), written to SHP from the point index top.
// SRC and TGT of the link become its first and last points; SHCUM is the length along the polyline, m.
function shapeLine(i, pts, kx, ky, top) {
  const m = pts.length, X = pts.map((p) => (p[0] - pts[0][0]) * kx), Y = pts.map((p) => (p[1] - pts[0][1]) * ky);
  const nx = [], ny = [];
  for (let j = 0; j < m - 1; j++) {   // right normal of each segment; a segment of length zero takes the previous one
    const dx = X[j + 1] - X[j], dy = Y[j + 1] - Y[j], d = Math.hypot(dx, dy);
    nx.push(d ? dy / d : (nx[j - 1] ?? 0)); ny.push(d ? -dx / d : (ny[j - 1] ?? 0));
  }
  SHS[i] = top; SHC[i] = m;
  let px = 0, py = 0, cum = 0;
  for (let j = 0; j < m; j++) {
    let ax = nx[Math.min(j, m - 2)], ay = ny[Math.min(j, m - 2)];
    if (j > 0 && j < m - 1) {   // the bisector of the two normals, longer at a sharp bend (at most two offsets)
      const sx = nx[j - 1] + nx[j], sy = ny[j - 1] + ny[j], s = Math.hypot(sx, sy);
      if (s > 1e-6) {
        const bx = sx / s, by = sy / s, c = Math.max(0.5, bx * nx[j] + by * ny[j]);
        ax = bx / c; ay = by / c;
      }
    }
    const x = X[j] + OFFSET_M * ax, y = Y[j] + OFFSET_M * ay;
    if (j) cum += Math.hypot(x - px, y - py);
    px = x; py = y;
    SHP[2 * (top + j)] = pts[0][0] + x / kx; SHP[2 * (top + j) + 1] = pts[0][1] + y / ky; SHCUM[top + j] = cum;
  }
  SRC[2 * i] = SHP[2 * top]; SRC[2 * i + 1] = SHP[2 * top + 1];
  TGT[2 * i] = SHP[2 * (top + m - 1)]; TGT[2 * i + 1] = SHP[2 * (top + m - 1) + 1];
  return top + m;
}

// Point of link l with a shape at the fraction f of its drawn length.
function shapeAt(l, f) {
  const s = SHS[l], m = SHC[l], want = f * SHCUM[s + m - 1];
  let j = 1;
  while (j < m - 1 && SHCUM[s + j] < want) j++;
  const a = SHCUM[s + j - 1], b = SHCUM[s + j], g = b > a ? (want - a) / (b - a) : 0;
  return [SHP[2 * (s + j - 1)] + (SHP[2 * (s + j)] - SHP[2 * (s + j - 1)]) * g,
          SHP[2 * (s + j - 1) + 1] + (SHP[2 * (s + j) + 1] - SHP[2 * (s + j - 1) + 1]) * g];
}

// Direction of link i at its end (last = true) or start, in meters: the end segment of its shape, or the chord.
function linkDir(i, last, kx, ky) {
  let x = DX[i] * kx, y = DY[i] * ky;
  if (SHS[i] >= 0) {
    const s = SHS[i], m = SHC[i], j = last ? s + m - 2 : s;
    x = (SHP[2 * (j + 1)] - SHP[2 * j]) * kx; y = (SHP[2 * (j + 1) + 1] - SHP[2 * j + 1]) * ky;
  }
  const d = Math.hypot(x, y) || 1;
  return [x / d, y / d];
}

// Segments of the links with a shape; in the layer of straight links these links have length zero.
function prepareShapes() {
  let ns = 0;
  for (let i = 0; i < S.n; i++) if (SHS[i] >= 0) ns += SHC[i] - 1;
  SSRC = new Float64Array(2 * ns); STGT = new Float64Array(2 * ns); SCOL = new Uint8Array(4 * ns); SW = new Float32Array(ns);
  SOF = new Uint32Array(ns);
  for (let i = 0, k = 0; i < S.n; i++) {
    if (SHS[i] < 0) continue;
    TLTGT[2 * i] = SRC[2 * i]; TLTGT[2 * i + 1] = SRC[2 * i + 1];
    for (let j = SHS[i]; j < SHS[i] + SHC[i] - 1; j++, k++) {
      SSRC[2 * k] = SHP[2 * j]; SSRC[2 * k + 1] = SHP[2 * j + 1]; STGT[2 * k] = SHP[2 * j + 2]; STGT[2 * k + 1] = SHP[2 * j + 3];
      SOF[k] = i;
    }
  }
}

// Point of the quadratic curve of turn link l at the fraction f.
function curveAt(l, f) {
  const g = 1 - f, a = g * g, b = 2 * g * f, c = f * f;
  return [a * SRC[2 * l] + b * CX[l] + c * TGT[2 * l], a * SRC[2 * l + 1] + b * CY[l] + c * TGT[2 * l + 1]];
}

// Control point of a turn curve from the end Pa of the approach (direction da) to the start Pb of the exit (direction db),
// in meters around Pa: the crossing of the two lines, so that the curve is tangent to both links. Nearly parallel lines
// (straight on), a crossing behind the approach end or far away: the middle of Pa and Pb; a U-turn bulges forward.
function turnControl(ax, ay, dax, day, bx, by, dbx, dby) {
  const gx = bx - ax, gy = by - ay, gap = Math.hypot(gx, gy), cross = dax * dby - day * dbx;
  if (Math.abs(cross) > 0.17) {
    const s = (gx * dby - gy * dbx) / cross, t = (gx * day - gy * dax) / cross;
    // the crossing must be ahead of the approach end and behind the exit start, else the curve makes a hook
    if (s > 0 && t < 0 && s < 3 * gap + 10) return [ax + s * dax, ay + s * day];
  }
  const dot = dax * dbx + day * dby;
  const bulge = 0.6 * gap;  // a U-turn: a short round loop forward, not a spike
  return dot < -0.5 ? [ax + gx / 2 + dax * bulge, ay + gy / 2 + day * bulge] : [ax + gx / 2, ay + gy / 2];
}

// Curves of the turn links: from the end of the approach link to the start of the exit link (both with their offset).
function prepareTurns(net) {
  const n = S.n, t = net.turn || {i: [], a: [], b: []}, nt = t.i.length;
  CX = new Float64Array(n).fill(NaN); CY = new Float64Array(n).fill(NaN);
  TD = new Float32Array(n).fill(-1); APPR = new Uint8Array(n);  // node delay of a turn link, s; an approach link
  TAP = new Int32Array(n).fill(-1); TEX = new Int32Array(n).fill(-1);
  TLTGT = Float64Array.from(TGT);
  TSRC = new Float64Array(2 * TURN_SEG * nt); TTGT = new Float64Array(2 * TURN_SEG * nt); TOF = new Uint32Array(TURN_SEG * nt);
  // the grid: a turn is in the cell of the end of its approach link; a counting sort gives its place in the buffers
  let gx0 = 180, gy0 = 90, gx1 = -180, gy1 = -90;
  for (let k = 0; k < nt; k++) {
    const x = TGT[2 * t.a[k]], y = TGT[2 * t.a[k] + 1];
    gx0 = Math.min(gx0, x); gx1 = Math.max(gx1, x); gy0 = Math.min(gy0, y); gy1 = Math.max(gy1, y);
  }
  const [gdx, gdy] = TURN_CELL, gw = nt ? Math.floor((gx1 - gx0) / gdx) + 1 : 0, gh = nt ? Math.floor((gy1 - gy0) / gdy) + 1 : 0;
  TG = {x0: gx0, y0: gy0, dx: gdx, dy: gdy, w: gw, h: gh};
  const cellOf = (k) => Math.floor((TGT[2 * t.a[k] + 1] - gy0) / gdy) * gw + Math.floor((TGT[2 * t.a[k]] - gx0) / gdx);
  TCS = new Uint32Array(gw * gh + 1);
  for (let k = 0; k < nt; k++) TCS[cellOf(k) + 1] += TURN_SEG;
  for (let c = 0; c < gw * gh; c++) TCS[c + 1] += TCS[c];
  const next = TCS.slice(0, gw * gh);
  for (let k = 0; k < nt; k++) {
    const l = t.i[k], a = t.a[k], b = t.b[k], at = next[cellOf(k)];
    next[cellOf(k)] += TURN_SEG;
    if (t.d) TD[l] = t.d[k];
    APPR[a] = 1; TAP[l] = a; TEX[l] = b;
    const ax = TGT[2 * a], ay = TGT[2 * a + 1], bx = SRC[2 * b], by = SRC[2 * b + 1];
    const kx = 111320 * Math.cos(ay * Math.PI / 180), ky = 110540;
    const [dax, day] = linkDir(a, true, kx, ky), [dbx, dby] = linkDir(b, false, kx, ky);
    const [cx, cy] = turnControl(0, 0, dax, day, (bx - ax) * kx, (by - ay) * ky, dbx, dby);
    SRC[2 * l] = ax; SRC[2 * l + 1] = ay; TGT[2 * l] = bx; TGT[2 * l + 1] = by;
    DX[l] = bx - ax; DY[l] = by - ay;
    CX[l] = ax + cx / kx; CY[l] = ay + cy / ky;
    TLTGT[2 * l] = ax; TLTGT[2 * l + 1] = ay;
    let p = curveAt(l, 0);
    for (let s = 0; s < TURN_SEG; s++) {
      const q = curveAt(l, (s + 1) / TURN_SEG), j = at + s;
      TSRC[2 * j] = p[0]; TSRC[2 * j + 1] = p[1]; TTGT[2 * j] = q[0]; TTGT[2 * j + 1] = q[1];
      TOF[j] = l;
      p = q;
    }
  }
}

// Labels of the node delay in the view. A turn link: the node delay from the network attributes (the turn time of the
// macro model), and its mean time in the selected interval if that is longer. An approach link: the mean time over its
// free time in the interval, that is, the wait in the queue before the intersection. The list changes only with its key.
function delayLabels() {
  const b = map.getBounds(), B = S.mode === 'kind' ? null : S.bins.get(S.bin), n = S.n;
  const key = `${b.toArray().flat().map((v) => v.toFixed(4))}|${S.mode}|${S.bin}|${!!B}`;
  if (key === S.labelKey) return S.labels;
  const inView = (p) => p[0] >= b.getWest() && p[0] <= b.getEast() && p[1] >= b.getSouth() && p[1] <= b.getNorth();
  const mean = (i) => (B && B[2 * n + i] ? B[3 * n + i] / B[2 * n + i] : -1);
  const out = [];
  for (let l = 0; l < n && out.length < LABEL_MAX; l++) {
    if (TD[l] >= 2) {  // a shorter node delay does not stop a vehicle that you can see
      const p = curveAt(l, 0.5);
      if (!inView(p)) continue;
      const tt = mean(l), late = tt > TT0[l] + 2;
      out.push({p, s: late ? `${Math.round(TD[l])} s, now ${Math.round(tt)} s` : `${Math.round(TD[l])} s`,
        c: late ? [255, 166, 77, 255] : [200, 198, 192, 230], w: Math.min(999, late ? 300 + tt : TD[l])});
    } else if (APPR[l] && B) {
      const wait = mean(l) - TT0[l];
      if (wait < 3) continue;
      const p = SHS[l] >= 0 ? shapeAt(l, 0.85) : [SRC[2 * l] + DX[l] * 0.85, SRC[2 * l + 1] + DY[l] * 0.85];
      if (inView(p)) out.push({p, s: `wait ${Math.round(wait)} s`, c: [255, 110, 90, 255], w: Math.min(999, 600 + wait)});
    }
  }
  S.labelKey = key; S.labels = out;
  return out;
}

// Corners of all coordinates of a GeoJSON object (FeatureCollection, Feature or geometry), or null.
function geoBounds(g) {
  const b = [[180, 90], [-180, -90]];
  const walk = (c) => {
    if (!Array.isArray(c)) return;
    if (typeof c[0] !== 'number') return c.forEach(walk);
    b[0][0] = Math.min(b[0][0], c[0]); b[0][1] = Math.min(b[0][1], c[1]);
    b[1][0] = Math.max(b[1][0], c[0]); b[1][1] = Math.max(b[1][1], c[1]);
  };
  for (const f of g.features || [g]) walk((f.geometry || f).coordinates);
  return b[0][0] <= b[1][0] ? b : null;
}

// Color and width of the links for the selected mode and time interval.
function paintLinks() {
  const n = S.n, net = S.net, B = S.mode === 'kind' ? null : S.bins.get(S.bin);
  const hours = S.meta ? S.meta.bin_s / 3600 : 0.25;
  for (let i = 0; i < n; i++) {
    // a link without cars (a direction closed for cars, a footpath, a rail link) is pale, as a link for PT only
    let rgb = LINK, a = net.pt[i] || (net.nocar && net.nocar[i]) ? LINK_PALE_A : LINK_A, w = 1;
    if (B) {
      const flow = (B[i] / S.sample + B[n + i]) / hours;  // veh/h scaled to the full population; PT vehicles are not scaled
      w = flow > 0 ? Math.min(7, 1 + Math.sqrt(flow) / 18) : 0.8;
      a = flow > 0 ? 240 : LINK_PALE_A;
      if (S.mode === 'volume') {
        const c = FLOW.find((f) => flow >= f.min);
        if (c) rgb = c.rgb; else a = 110;
      } else if (B[2 * n + i]) {
        const tt = B[3 * n + i] / B[2 * n + i];
        const ratio = tt - TT0[i] < 2 ? 1 : TT0[i] / tt;  // a delay of less than two seconds gets no color
        rgb = SPEED.find((s) => ratio >= s.min).rgb;
        if (rgb === LINK) a = 160;
      }
    }
    // the object in the editor is white, a link with an edit is yellow: the two are wider than the other links
    if (S.sel && S.sel.set.has(i)) { rgb = SELECTED; a = 255; w = Math.max(w, 3); }
    if (S.edits.has(i)) { rgb = EDITED; a = 255; w = Math.max(w, 3); }
    LCOL[4 * i] = rgb[0]; LCOL[4 * i + 1] = rgb[1]; LCOL[4 * i + 2] = rgb[2]; LCOL[4 * i + 3] = a;
    LW[i] = w;
  }
  // new descriptors for the colors and the widths: the GPU gets these again, but not the positions.
  // linkData has the turns with length zero (their curves are a layer); linkChord has each turn as its chord.
  const col = {value: LCOL, size: 4, normalized: true}, wid = {value: LW, size: 1};
  S.linkData = {length: n, attributes: {getSourcePosition: LPOS.src, getTargetPosition: LPOS.tgt, getColor: col, getWidth: wid}};
  S.linkChord = {length: n, attributes: {getSourcePosition: LPOS.src, getTargetPosition: LPOS.chord, getColor: col, getWidth: wid}};
  for (let j = 0; j < SOF.length; j++) {  // each segment of a link shape has the color and width of its link
    SCOL32[j] = LCOL32[SOF[j]];
    SW[j] = LW[SOF[j]];
  }
  S.shapeData = {length: SOF.length, attributes: {getSourcePosition: LPOS.ssrc, getTargetPosition: LPOS.stgt,
    getColor: {value: SCOL, size: 4, normalized: true}, getWidth: {value: SW, size: 1}}};
  S.paint++;  // the turn curves of the view get their colors from the links again
  S.dirty = true;
}

// Curve segments of the turn links in the view, with the color and the width of their links. Null: the view has too
// many segments (or none), and the straight-link layer draws each turn as its chord.
function viewTurns() {
  const g = TG, b = map.getBounds(), pad = 0.001;  // a curve can go out of its cell by some tens of meters
  const x0 = Math.max(0, Math.floor((b.getWest() - pad - g.x0) / g.dx)), x1 = Math.min(g.w - 1, Math.floor((b.getEast() + pad - g.x0) / g.dx));
  const y0 = Math.max(0, Math.floor((b.getSouth() - pad - g.y0) / g.dy)), y1 = Math.min(g.h - 1, Math.floor((b.getNorth() + pad - g.y0) / g.dy));
  const key = `${x0},${x1},${y0},${y1},${S.paint}`;
  if (key === S.turnKey) return S.turnData;
  S.turnKey = key;
  let count = 0;
  if (x0 <= x1) for (let y = y0; y <= y1; y++) count += TCS[y * g.w + x1 + 1] - TCS[y * g.w + x0];
  if (!count || count > TURN_MAX) return (S.turnData = null);
  if (count > VT.cap) {
    VT.cap = Math.min(TURN_MAX, 2 * count);
    VT.src = new Float64Array(2 * VT.cap); VT.tgt = new Float64Array(2 * VT.cap);
    VT.col = new Uint32Array(VT.cap); VT.w = new Float32Array(VT.cap); VT.of = new Uint32Array(VT.cap);
  }
  let o = 0;
  for (let y = y0; y <= y1; y++) {
    const a = TCS[y * g.w + x0], e = TCS[y * g.w + x1 + 1];
    VT.src.set(TSRC.subarray(2 * a, 2 * e), 2 * o); VT.tgt.set(TTGT.subarray(2 * a, 2 * e), 2 * o);
    for (let j = a; j < e; j++, o++) { const l = TOF[j]; VT.of[o] = l; VT.col[o] = LCOL32[l]; VT.w[o] = LW[l]; }
  }
  S.turnOf = VT.of;
  return (S.turnData = {length: count, attributes: {
    getSourcePosition: {value: VT.src.subarray(0, 2 * count), size: 2}, getTargetPosition: {value: VT.tgt.subarray(0, 2 * count), size: 2},
    getColor: {value: new Uint8Array(VT.col.buffer, 0, 4 * count), size: 4, normalized: true},
    getWidth: {value: VT.w.subarray(0, count), size: 1}}});
}

// -------------------------------------------------------------- events source

async function selectSource(key) {
  S.src = key; S.meta = null; S.chunks.clear(); S.bins.clear(); S.bin = -1; S.t = 0; S.playing = true;
  S.R = null; S.shown = 0; S.counts = [0, 0, 0, 0];
  S.od = null; S.odKey = ''; $('odperiod').hidden = true;
  $('src').value = key;
  $('info').innerHTML = '';
  await pollMeta();
  if (S.odShow.some(Boolean)) loadOd();
  if (S.sel) runTest();
  const m = S.meta;
  if (m && m.state !== 'building') S.t = Math.min(8 * 3600, m.chunks * m.chunk_s / 2);  // a complete source starts at the morning peak
  syncUi();
}

// Does the map follow the mobsim now? Live mode is on, and the current iteration writes the selected
// source: an events file (it.N) or a live recording (live.N).
function chasing() {
  const log = S.status && S.status.log;
  return S.live && S.meta && S.meta.state === 'building' && log && log.age_s !== null && log.age_s < 90
    && (S.src === `it.${log.iteration}` || S.src === `live.${log.iteration}`);
}

const sourceName = (key) => (key === 'output' ? 'Final output'
  : `Iteration ${key.slice(key.indexOf('.') + 1)}${key.startsWith('live.') ? ' (live recording)' : ''}`);

async function pollMeta() {
  if (!S.src) return;
  const key = S.src;
  let m;
  try { m = await api(`/api/meta?src=${encodeURIComponent(key)}`); } catch (e) { return; }
  if (key !== S.src) return;
  S.meta = m;
  KCLASS = m.kinds.map(classOf);
  const end = m.chunks * m.chunk_s;
  $('seek').max = Math.max(1, end - 1);
  const state = {building: chasing() ? `Mobsim in progress. Live display, recorded to ${hms(end)}.`
    : `The server parses the events: ${hms(end)} of simulation time.`, done: '',
    truncated: 'The events file is not complete. The map shows the recorded part.', error: `Parse error: ${m.error}`}[m.state];
  $('srcnote').textContent = [state, m.unknown_links ? `Events on links that are not in this network: ${num(m.unknown_links)}.` : '']
    .filter(Boolean).join(' ');
  drawHist();
  S.dirty = true;
  if (m.state === 'building') setTimeout(pollMeta, 1000);
}

function chunk(k) {
  const have = S.chunks.get(k);
  if (have !== undefined) return have || null;
  S.chunks.set(k, 0);  // 0: the request is in progress
  const key = S.src;
  api(`/api/chunk?src=${encodeURIComponent(key)}&i=${k}`, true).then((buf) => {
    if (key !== S.src) return;
    S.chunks.set(k, new Uint32Array(buf));
    for (const old of S.chunks.keys()) if (Math.abs(old - k) > 6) S.chunks.delete(old);
    S.dirty = true;
  }).catch(() => setTimeout(() => { S.chunks.delete(k); S.dirty = true; }, 1000));  // try again after one second, not each frame
  return null;
}

function ensureBin(b) {
  if (b === S.bin || !S.meta || b >= S.meta.bins) return;
  const have = S.bins.get(b);
  if (have) { S.bin = b; paintLinks(); return; }
  if (have === null) return;  // the request is in progress; the map keeps the previous bin until the answer
  S.bins.set(b, null);
  const key = S.src;
  api(`/api/bin?src=${encodeURIComponent(key)}&i=${b}`, true).then((buf) => {
    if (key !== S.src) return;
    S.bins.set(b, new Uint32Array(buf));
    for (const old of S.bins.keys()) if (Math.abs(old - b) > 8) S.bins.delete(old);
    S.dirty = true;
  }).catch(() => setTimeout(() => { S.bins.delete(b); S.dirty = true; }, 1000));
}

// --------------------------------------------------------------------- frame

// Positions of the vehicles at time t. A vehicle moves along the link at the free speed and stops at the
// end of the queue. Its place from the end of the link is the number of vehicles that entered earlier
// and are still on the link. This shows the queues and their spillback to the previous link. The future
// exit time is not necessary, thus the model also applies to a run in progress. The records of a chunk
// are in the order of entry to the link (FIFO).
// shortcut: each vehicle takes one place in the queue, without a passenger car equivalent (PCE);
// read the PCE from the vehicle types if bus queues become a subject of the analysis.
function place(R, t) {
  const n = R.length >> 2;
  if (!POS || POS.length < 2 * n) {
    POS = new Float64Array(2 * n); COL = new Uint8Array(4 * n); RAD = new Float32Array(n); PICK = new Uint32Array(n);
  }
  QCNT.fill(0);
  const byKind = S.mode === 'kind', counts = [0, 0, 0, 0];
  let m = 0;
  for (let i = 0, j = 0; i < n; i++, j += 4) {
    const t0 = R[j];
    if (t0 > t) continue;
    const w = R[j + 1], dur = w & 0xFFFF;
    if (dur !== 0xFFFF && t0 + dur <= t) continue;
    const l = R[j + 2], kf = (w >>> 16) & 0xFF, c = KCLASS[kf & 127];
    const rank = QCNT[l]++;
    counts[c]++;
    if (!S.show[c]) continue;
    let f = kf & 128 ? 1 : (t - t0) / FFT[l];
    const q = 1 - rank * QSTEP[l];
    if (f > q) f = q;
    if (f < 0) f = 0;
    if (SHS[l] >= 0) {  // a link with a shape: along its polyline
      const p = shapeAt(l, f);
      POS[2 * m] = p[0]; POS[2 * m + 1] = p[1];
    } else if (CX[l] === CX[l]) {  // a turn link: along its curve (as curveAt, without a new array for each vehicle)
      const g = 1 - f, a = g * g, b = 2 * g * f, c = f * f;
      POS[2 * m] = a * SRC[2 * l] + b * CX[l] + c * TGT[2 * l]; POS[2 * m + 1] = a * SRC[2 * l + 1] + b * CY[l] + c * TGT[2 * l + 1];
    } else {
      POS[2 * m] = SRC[2 * l] + DX[l] * f; POS[2 * m + 1] = SRC[2 * l + 1] + DY[l] * f;
    }
    const rgb = byKind ? CLASSES[c].rgb : INK;
    COL[4 * m] = rgb[0]; COL[4 * m + 1] = rgb[1]; COL[4 * m + 2] = rgb[2]; COL[4 * m + 3] = byKind ? 235 : 150;
    RAD[m] = CLASSES[c].r;
    PICK[m] = i;
    m++;
  }
  S.counts = counts;
  return m;
}

function draw() {
  const m = S.meta;
  if (m && m.chunks) {
    const k = Math.min(Math.floor(S.t / m.chunk_s), m.chunks - 1);
    const loaded = chunk(k);
    if (loaded) { S.R = loaded; S.shown = place(loaded, S.t); }  // while the chunk loads, the map keeps the previous frame
    if ((S.playing || S.live) && k + 1 < m.chunks) chunk(k + 1);
    if (S.mode !== 'kind') ensureBin(Math.min(Math.floor(S.t / m.bin_s), m.bins - 1));
  }
  const shown = S.shown, R = S.R, zoom = map.getZoom();
  const {LineLayer, ScatterplotLayer, GeoJsonLayer} = deck;
  // a small network shows all its nodes at each zoom; a city shows the intersections first, then all nodes
  const nodes = zoom >= NODE_ZOOM_ALL || NODES.all.site.length <= 3000 ? NODES.all : zoom >= NODE_ZOOM ? NODES.main : null;
  const od = S.od && S.odShow.some(Boolean) ? odPoints() : null;
  const odLab = od ? odLabels() : null, turns = S.net.turn ? viewTurns() : null;
  const odR = (v) => (v > 0 ? 3 + 22 * Math.sqrt(v / S.odMax) : 0);  // circle radius, pixels
  const odSize = (k) => (d) => odR(d.v[k]);
  const odShown = `${S.odKey}|${S.odShow.join()}`;
  // The number is outside the circle: generation above it, absorption below it. It has a dark outline, because it
  // is on the map and on the links. The grid of the circles keeps the numbers apart: no collision filter.
  const odText = (k) => new deck.TextLayer({id: `od-text-${k}`, data: odLab[k], getPosition: (d) => d.p,
    getText: (d) => num(Math.round(d.v[k])), getColor: [...TRIPS[k].ink, 255], getSize: 12, sizeUnits: 'pixels',
    fontFamily: 'system-ui, sans-serif', fontWeight: 600, fontSettings: {sdf: true}, outlineWidth: 3, outlineColor: [13, 13, 13, 255],
    characterSet: '0123456789,',  // only the characters of a number: the font atlas with an outline is slow to make
    getPixelOffset: (d) => [0, (k ? 1 : -1) * (Math.max(S.odShow[0] ? odR(d.v[0]) : 0, S.odShow[1] ? odR(d.v[1]) : 0) + 9)],
    updateTriggers: {getText: S.odKey, getPixelOffset: odShown}});
  overlay.setProps({layers: [
    new LineLayer({id: 'links', data: turns ? S.linkData : S.linkChord, widthUnits: 'pixels', widthMinPixels: 0.5, pickable: true,
      onClick: (info) => showLink(info.index)}),
    ...(turns ? [new LineLayer({id: 'turns', data: turns, widthUnits: 'pixels', widthMinPixels: 0.5, pickable: true,
      onClick: (info) => showLink(S.turnOf[info.index])})] : []),
    new LineLayer({id: 'shapes', data: S.shapeData, widthUnits: 'pixels', widthMinPixels: 0.5, pickable: true,
      onClick: (info) => showLink(SOF[info.index])}),
    ...(map.getZoom() >= LABEL_ZOOM ? [new deck.TextLayer({id: 'delay', data: delayLabels(), getPosition: (d) => d.p,
      getText: (d) => d.s, getColor: (d) => d.c, getSize: 11, sizeUnits: 'pixels', fontFamily: 'system-ui, sans-serif',
      background: true, getBackgroundColor: [13, 13, 13, 200], backgroundPadding: [3, 1],
      // labels that overlap: the longer delay stays (a wait first, then a late turn, then the node delay)
      extensions: [new deck.CollisionFilterExtension()], getCollisionPriority: (d) => d.w,
      updateTriggers: {getText: S.labelKey, getColor: S.labelKey, getCollisionPriority: S.labelKey}})] : []),
    new ScatterplotLayer({id: 'veh', data: {length: shown, attributes: {
      getPosition: {value: POS ? POS.subarray(0, 2 * shown) : new Float64Array(0), size: 2},
      getFillColor: {value: COL ? COL.subarray(0, 4 * shown) : new Uint8Array(0), size: 4, normalized: true},
      getRadius: {value: RAD ? RAD.subarray(0, shown) : new Float32Array(0), size: 1}}},
      // at a small zoom the dots are smaller, or the city becomes one spot
      radiusUnits: 'meters', radiusMinPixels: Math.max(1.1, Math.min(2.4, (map.getZoom() - 8.5) * 0.7)),
      radiusMaxPixels: 10, pickable: true,
      onClick: (info) => R && showVehicle(R[4 * PICK[info.index] + 3], R[4 * PICK[info.index] + 2])}),
    ...(nodes ? [new ScatterplotLayer({id: 'nodes', data: nodes.data, radiusUnits: 'pixels', getRadius: 5,
      getFillColor: [...INK, 45], stroked: true, getLineColor: [...INK, 215], lineWidthUnits: 'pixels', getLineWidth: 1.5,
      pickable: true, onClick: (info) => openEditor('node', nodes.site[info.index])})] : []),
    // trip ends: a disc for generation and a ring for absorption (a shape and a color), with the number of trips
    ...(od && S.odShow[0] ? [new ScatterplotLayer({id: 'od-0', data: od, getPosition: (d) => d.p, radiusUnits: 'pixels',
      getRadius: odSize(0), getFillColor: [...TRIPS[0].rgb, 150], stroked: true, lineWidthUnits: 'pixels', getLineWidth: 1,
      getLineColor: [13, 13, 13, 220], pickable: true, onClick: (info) => showTrips(info.object),
      updateTriggers: {getRadius: S.odKey}})] : []),
    ...(od && S.odShow[1] ? [new ScatterplotLayer({id: 'od-1', data: od, getPosition: (d) => d.p, radiusUnits: 'pixels',
      getRadius: odSize(1), filled: false, stroked: true, lineWidthUnits: 'pixels', getLineWidth: 2.5,
      getLineColor: [...TRIPS[1].rgb, 255], pickable: true, onClick: (info) => showTrips(info.object),
      updateTriggers: {getRadius: S.odKey}})] : []),
    ...(od ? [0, 1].filter((k) => S.odShow[k]).map(odText) : []),
    // the boundary of the simulated area: a white line on a dark casing, above the vehicles
    ...(S.outline ? [
      new GeoJsonLayer({id: 'area-casing', data: S.outline, filled: false, lineWidthUnits: 'pixels',
        getLineWidth: 5, getLineColor: [13, 13, 13, 160]}),
      new GeoJsonLayer({id: 'area', data: S.outline, filled: false, lineWidthUnits: 'pixels',
        getLineWidth: 2, getLineColor: [...INK, 235]}),
    ] : []),
  ]});
  $('clock').textContent = hms(S.t);
  $('seek').value = Math.floor(S.t);
}

function tick(now) {
  const dt = Math.min(0.5, (now - S.last) / 1000);  // after a return to the tab, the time does not jump
  S.last = now;
  const m = S.meta, end = m ? Math.max(0, m.chunks * m.chunk_s - 1) : 0;
  if (chasing()) {
    if (end - S.t > 2 * m.chunk_s) S.t = end - m.chunk_s;  // far behind: go to the front in one step
    S.t += (end - S.t) * (1 - Math.exp(-dt / 1.5));
    S.dirty = true;
  } else if (S.playing) {
    S.t = Math.min(end, S.t + dt * S.speed);
    // at the end of the parsed part, wait while the server parses more; at the end of the day, stop
    if (S.t >= end && m && m.state !== 'building') { S.playing = false; syncUi(); }
    S.dirty = true;
  }
  if (S.dirty && overlay) { S.dirty = false; draw(); }
  requestAnimationFrame(tick);
}

// ------------------------------------------------------------------ controls

function syncUi() {
  $('play').textContent = S.playing || chasing() ? '❚❚' : '▶';
  $('live').setAttribute('aria-pressed', S.live);
  for (const b of $('modes').children) b.setAttribute('aria-pressed', b.dataset.mode === S.mode);
}

function bindUi() {
  // a pause or a seek while the map follows the mobsim changes to manual control
  $('play').onclick = () => { if (chasing()) { S.live = false; S.playing = false; } else S.playing = !S.playing; syncUi(); };
  $('speed').onchange = (e) => { S.speed = +e.target.value; };
  $('live').onclick = () => { S.live = !S.live; syncUi(); };
  $('seek').oninput = (e) => { if (chasing()) S.live = false; S.t = +e.target.value; S.dirty = true; syncUi(); };
  $('src').onchange = (e) => selectSource(e.target.value);
  $('modes').onclick = (e) => {
    if (!e.target.dataset.mode) return;
    S.mode = e.target.dataset.mode; S.bin = -1;
    paintLinks(); syncUi(); drawLegend();
  };
  $('legend').onchange = (e) => { S.show[+e.target.dataset.c] = e.target.checked; S.dirty = true; };
  $('od').onchange = (e) => {
    S.odShow[+e.target.dataset.od] = e.target.checked;
    if (S.odShow.some(Boolean) && !S.od) loadOd(); else if (!S.odShow.some(Boolean)) $('odnote').textContent = '';
    S.dirty = true;
  };
  $('odperiod').onclick = (e) => {
    if (!e.target.dataset.p) return;
    S.odPeriod = +e.target.dataset.p;
    for (const b of $('odperiod').children) b.setAttribute('aria-pressed', b === e.target);
    S.dirty = true;
  };
  bindEditor();
  document.addEventListener('keydown', (e) => {
    if (e.code === 'Space' && !/SELECT|INPUT|BUTTON/.test(e.target.tagName)) { e.preventDefault(); $('play').click(); }
  });
  setInterval(() => {  // the legend counters change four times each second, not each frame
    S.counts.forEach((c, i) => { const el = $(`n${i}`); if (el) el.textContent = num(c); });
  }, 250);
  window.addEventListener('resize', drawHist);
}

function drawLegend() {
  const sw = (rgb, line) => `<span class="sw${line ? ' line' : ''}" style="background:rgb(${rgb})"></span>`;
  let html, note;
  if (S.mode === 'kind') {
    html = CLASSES.map((c, i) => `<li><label><input type="checkbox" data-c="${i}" ${S.show[i] ? 'checked' : ''}>
      ${sw(c.rgb)}${c.name}</label><span class="n" id="n${i}">0</span></li>`).join('');
    note = 'The number on the right is the vehicles on the network at this moment. A dot at the end of a link is a vehicle in a queue.';
  } else if (S.mode === 'speed') {
    html = SPEED.map((s) => `<li>${sw(s.rgb, 1)}${s.name}</li>`).join('');
    note = `Mean link speed in ${S.meta ? S.meta.bin_s / 60 : 15} min, as a share of the free speed. The line width shows the flow.`;
  } else {
    html = FLOW.map((f, i) => `<li>${sw(f.rgb, 1)}${i ? `${num(f.min)}-${num(FLOW[i - 1].min)}` : `${num(f.min)} or more`} veh/h</li>`).join('');
    note = `Flow in one direction. The sample is scaled to the full population (×${num(1 / S.sample, 1)}). PT vehicles are not scaled.`;
  }
  note += ' Click a link or a node circle (zoom in to see the circles) for its details.';
  if (S.outline) note += ' The white line is the boundary of the simulated area.';
  if (S.area) note += ` The simulated area has ${num(S.area)} links. Outside it, the link capacity is 1,000,000 veh/h or more.`;
  $('legend').innerHTML = html;
  $('legendnote').textContent = note;
}

// Timeline: the vehicles on the network at the end of each chunk, all kinds together.
function drawHist() {
  const cv = $('hist'), m = S.meta;
  const w = cv.width = cv.clientWidth * devicePixelRatio, h = cv.height = cv.clientHeight * devicePixelRatio;
  const g = cv.getContext('2d');
  g.clearRect(0, 0, w, h);
  if (!m || !m.active.length) return;
  const tot = m.active.map((a) => a.reduce((s, v) => s + v, 0)), max = Math.max(1, ...tot);
  const bw = w / tot.length, dpr = devicePixelRatio, base = h - 14 * dpr;
  g.fillStyle = '#52514e';
  tot.forEach((v, i) => { const bh = (base - 2 * dpr) * v / max; g.fillRect(i * bw, base - bh, Math.max(1, bw - 1), bh); });
  const hours = tot.length * m.chunk_s / 3600, every = hours > 12 ? 6 : hours > 4 ? 2 : 1;
  g.fillStyle = '#898781';
  g.font = `${11 * dpr}px system-ui, sans-serif`;
  for (let hr = every; hr <= hours - every / 2; hr += every) g.fillText(`${String(hr).padStart(2, '0')}:00`, w * hr / hours - 14 * dpr, h - 2 * dpr);
}

// -------------------------------------------------------------- run progress

async function pollStatus() {
  let st;
  try { st = await api('/api/status'); } catch (e) { return; }
  if (!S.status && st.log.age_s !== null && st.log.age_s < 90) S.live = true;  // the run is in progress: follow it
  S.status = st;
  const sel = $('src'), keys = st.sources.map((s) => s.key);
  if (keys.join() !== sel.dataset.keys) {  // also at the first poll of a run that has no source
    sel.dataset.keys = keys.join();
    sel.innerHTML = st.sources.map((s) => `<option value="${esc(s.key)}">${esc(sourceName(s.key))}</option>`).join('')
      || '<option value="">No events</option>';
    const newest = keys[keys.length - 1];
    if (newest && (!S.src || S.live)) selectSource(newest);  // in live mode, go to the new events source
    else if (S.src) sel.value = S.src;
  }
  syncUi();
  const log = st.log, sw = st.stopwatch, lastIt = st.last_iteration;
  const finished = log.phase === 'completed';
  const alive = !finished && log.age_s !== null && log.age_s < 90;
  $('alive').className = `dot${alive ? ' on' : ''}`;
  $('alivetext').textContent = log.age_s === null ? 'No run log' : finished ? 'Run completed'
    : alive ? 'Run in progress' : `No log output for ${num(Math.round(log.age_s / 60))} min`;
  $('big').textContent = log.iteration === null ? '—'
    : `Iteration ${log.iteration}${lastIt ? ` of ${lastIt}` : ''}`;
  const recent = sw.slice(-5), mean = recent.reduce((s, r) => s + r.s, 0) / (recent.length || 1);
  const left = log.iteration === null ? 0 : Math.max(0, lastIt - log.iteration) * mean;
  $('eta').textContent = [finished ? '' : log.phase + (log.clock ? ` · simulation time ${log.clock}` : ''),
    alive && left ? `approximately ${num(Math.round(left / 60))} min to the end` : ''].filter(Boolean).join(' · ');
  // a run without events: the map has no vehicles, and the page must tell why
  document.body.classList.toggle('noevents', !keys.length);
  const off = S.interval === '0' && !st.module;  // the run writes no events, and no module records it
  $('noevtext').textContent = [
    st.module ? (alive ? 'The live module records the next iteration.' : 'The recording of the live module is not available.')
      : off ? 'MATSim wrote no events: the configuration of this run sets writeEventsInterval to 0.'
        : alive ? 'MATSim did not write an events file yet.'
          : 'The output directory of this run has no events file (output_events.xml.gz or ITERS/it.N/N.events.xml.gz).',
    'The map shows the network only. The panel on the right shows the run statistics.',
    off ? 'To see the vehicles, set writeEventsInterval to 1 or more. Then start the run again. '
      + 'As an alternative, start the run with the live module (README.md).' : '',
  ].join(' ');
  // one line that tells why the map does not follow the mobsim now
  const written = keys.includes(`it.${log.iteration}`) || keys.includes(`live.${log.iteration}`);
  $('hint').textContent = !alive || written ? ''
    : st.module ? 'The live module is active. The map follows the mobsim from the next iteration.'
      : 'This iteration writes no events file. Only this panel is live. To see each iteration on the map, start the run with the live module (README.md).';

  const col = (t, name) => t.rows.map((r) => r[t.head.indexOf(name)]);
  if (st.score.rows.length) {
    lineChart($('c-score'), col(st.score, 'iteration'), [{name: 'score', color: SERIES[0],
      values: col(st.score, st.score.head.includes('avg_executed') ? 'avg_executed' : st.score.head[1])}], 2);
  }
  if (st.modes.rows.length) {
    // the truck subtypes go into one series: three lines of one color are not distinguishable
    const rows = {};
    st.modes.head.slice(1).forEach((h, i) => {
      const key = /^(truck|freight|hgv)/.test(h) ? 'truck' : h;
      const v = st.modes.rows.map((r) => r[i + 1] * 100);
      rows[key] = rows[key] ? rows[key].map((x, j) => x + v[j]) : v;
    });
    const order = [...Object.keys(MODES).filter((k) => rows[k]), ...Object.keys(rows).filter((k) => !MODES[k])].slice(0, 8);
    lineChart($('c-modes'), col(st.modes, 'iteration'), order.map((k) => ({name: MODES[k] || k,
      color: SERIES[MODES[k] ? Object.keys(MODES).indexOf(k) : order.indexOf(k)], values: rows[k]})), 1);
  }
  if (sw.length) lineChart($('c-dur'), sw.map((r) => r.it), [{name: 'duration', color: SERIES[0], values: sw.map((r) => r.s / 60)}], 1);
}

// Line chart: round ticks, the last value as a label or in the key, a crosshair with a tooltip,
// and the same numbers as a table (a value must be readable without a pointer).
// extreme ('max' | 'min'): label and mark the extreme value and not the last one. In a daily
// profile the flow peak and the speed minimum are important, not the value at midnight.
function lineChart(el, xs, series, digits, xname = 'iteration', extreme = '') {
  const sig = JSON.stringify([xs.length, el.clientWidth, series.map((s) => [s.name, s.values[s.values.length - 1]])]);
  if (el.dataset.sig === sig) return;  // the data did not change: keep the pointer state and the open table
  el.dataset.sig = sig;
  const wasOpen = el.querySelector('details') && el.querySelector('details').open;
  const xfmt = (x) => `${xname} ${x}`;
  const v0 = series[0].values;
  const end = extreme ? v0.indexOf((extreme === 'min' ? Math.min : Math.max)(...v0)) : xs.length - 1;
  const mark = extreme ? `${extreme} ${num(v0[end], digits)} at ${esc(xs[end])}` : num(v0[end], digits);
  const W = el.clientWidth || 290, H = 104, L = 40, R = 8, T = 16, B = 18;
  const all = series.flatMap((s) => s.values).filter(Number.isFinite);
  let lo = Math.min(...all), hi = Math.max(...all);
  if (hi === lo) { hi += 1; lo -= 1; }
  const pad = (hi - lo) * 0.08; lo -= pad; hi += pad;
  const X = (i) => L + (W - L - R) * (xs.length > 1 ? i / (xs.length - 1) : 0.5);
  const Y = (v) => T + (H - T - B) * (1 - (v - lo) / (hi - lo));
  // round ticks: a step of 1, 2 or 5 times a power of ten, four lines at most
  const raw = (hi - lo) / 3, mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 5, 10].map((k) => k * mag).find((s) => s >= raw);
  const ticks = [];
  for (let v = Math.ceil(lo / step) * step; v <= hi; v += step) ticks.push(v + 0);  // +0 removes "-0"
  const tickDigits = Math.max(0, -Math.floor(Math.log10(step)));
  const keys = series.length > 1 ? `<ul class="keys">${series.map((s) => `<li><span class="sw line" style="background:${s.color};width:12px"></span>${esc(s.name)} <b>${num(s.values[s.values.length - 1], digits)}</b></li>`).join('')}</ul>` : '';
  el.innerHTML = `${keys}<svg viewBox="0 0 ${W} ${H}" height="${H}">
    ${ticks.map((v) => `<line x1="${L}" x2="${W - R}" y1="${Y(v)}" y2="${Y(v)}" stroke="#2c2c2a"/>
      <text x="${L - 6}" y="${Y(v) + 4}" text-anchor="end">${num(v, tickDigits)}</text>`).join('')}
    <text x="${L}" y="${H - 3}">${esc(xs[0])}</text><text x="${W - R}" y="${H - 3}" text-anchor="end">${esc(xs[xs.length - 1])}</text>
    ${series.map((s) => `<polyline fill="none" stroke="${s.color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"
      points="${s.values.map((v, i) => `${X(i).toFixed(1)},${Y(v).toFixed(1)}`).join(' ')}"/>
      <circle cx="${X(end).toFixed(1)}" cy="${Y(s.values[end]).toFixed(1)}" r="4" fill="${s.color}" stroke="#1a1a19" stroke-width="2"/>`).join('')}
    ${series.length === 1 ? `<text class="v" x="${W - R}" y="11" text-anchor="end">${mark}</text>` : ''}
    <line class="x" y1="${T}" y2="${H - B}" stroke="#898781" visibility="hidden"/>
    <rect x="${L}" y="0" width="${W - L - R}" height="${H}" fill="transparent"/></svg>
    <details${wasOpen ? ' open' : ''}><summary>Table</summary><div class="tbl"><table>
      <tr><th>${esc(xname)}</th>${series.map((s) => `<th>${esc(s.name)}</th>`).join('')}</tr>
      ${xs.map((x, i) => `<tr><td>${esc(x)}</td>${series.map((s) => `<td>${num(s.values[i], digits)}</td>`).join('')}</tr>`).join('')}
    </table></div></details>`;
  const svg = el.querySelector('svg'), cross = svg.querySelector('.x'), tip = $('tip');
  svg.onmousemove = (e) => {
    const box = svg.getBoundingClientRect();
    const i = Math.max(0, Math.min(xs.length - 1, Math.round((e.clientX - box.left - L) / (W - L - R) * (xs.length - 1))));
    cross.setAttribute('x1', X(i)); cross.setAttribute('x2', X(i)); cross.setAttribute('visibility', 'visible');
    tip.innerHTML = `<div class="h">${esc(xfmt(xs[i]))}</div>` + series.map((s) =>
      `<div><span class="sw line" style="background:${s.color};width:12px"></span>${esc(s.name)} <b>${num(s.values[i], digits)}</b></div>`).join('');
    tip.style.display = 'block';
    tip.style.left = `${Math.min(e.clientX + 14, innerWidth - tip.offsetWidth - 8)}px`;
    tip.style.top = `${e.clientY + 14}px`;
  };
  svg.onmouseleave = () => { cross.setAttribute('visibility', 'hidden'); tip.style.display = 'none'; };
}

// --------------------------------------------------- details after a click

async function showLink(i) {
  const net = S.net;
  if (i < 0 || i >= S.n) return;
  const turn = CX[i] === CX[i];
  // QSim storage of the link: at least the flow of one time step and the flow during the free time; it takes a vehicle
  // while the used places are fewer than the storage, so a part of a place counts as a full place
  const flow = net.cap[i] / 3600 * S.sample;
  const places = Math.ceil(Math.max(net.len[i] * net.lanes[i] / net.cell * S.storage, flow, net.len[i] / net.fs[i] * flow));
  $('info').innerHTML = `<h2>Link ${esc(net.ids[i])}</h2>
    ${net.pt[i] ? '<p class="note">For public transport only. In a PT pseudo-network this is a straight line between two stops, not a road.</p>'
      : net.nocar && net.nocar[i] ? '<p class="note">No cars on this link: walk, bike or public transport only (for example, the closed direction of a one-way street).</p>' : ''}
    ${CX[i] === CX[i] ? '<p class="note">A turn inside an expanded intersection. The curve is only a drawing: the length and the time come from the link attributes.</p>' : ''}<dl>
    <dt>Length</dt><dd>${num(net.len[i])} m</dd>
    <dt>Free speed</dt><dd>${num(net.fs[i] * 3.6)} km/h</dd>
    <dt>Capacity</dt><dd>${net.out[i] ? 'No limit (outside the simulated area)' : `${num(net.cap[i])} veh/h`}</dd>
    <dt>Lanes</dt><dd>${num(net.lanes[i], 1)}</dd>
    ${SF[i] === ST[i] ? `<dt>Node</dt><dd><button class="lnk" data-site="${ST[i]}">${esc(net.sid[ST[i]])}</button></dd>`
      : `<dt>From node</dt><dd><button class="lnk" data-site="${SF[i]}">${esc(net.sid[SF[i]])}</button></dd>
    <dt>To node</dt><dd><button class="lnk" data-site="${ST[i]}">${esc(net.sid[ST[i]])}</button></dd>`}
    ${turn ? `${TD[i] >= 0 ? `<dt>Node delay</dt><dd>${num(TD[i], 1)} s</dd>` : ''}
    <dt>Time at free speed</dt><dd>${num(TT0[i])} s</dd>
    <dt>Places</dt><dd>${num(places)} of the sample (${num(places / S.sample)} veh)</dd>` : ''}</dl>
    ${turn ? `<p class="note">A vehicle stays on this link for the node delay. While the places are full, the next vehicle to
      this turn waits at the end of the approach link, and the vehicles behind it wait too: an approach link has one queue
      for all its turns.</p>` : ''}
    ${S.edits.has(i) ? '<p class="note">This link has edits: the editor shows them. The values here are those of the network.</p>' : ''}
    <div class="btns"><button id="b-edit">Edit and test</button></div>
    ${S.src ? `<h2>Flow, veh/h</h2><div class="chart" id="c-flow"></div>
    <h2>${turn ? 'Time on the link, s' : 'Speed, km/h'}</h2><div class="chart" id="c-speed"></div>` : ''}`;
  $('b-edit').onclick = () => openEditor('link', i);
  for (const b of $('info').querySelectorAll('[data-site]')) b.onclick = () => openEditor('node', +b.dataset.site);
  if (S.sel && !(S.sel.kind === 'link' && S.sel.i === i)) openEditor('link', i);  // an open editor goes to the new link
  if (!S.src) return;
  let d;
  try { d = await api(`/api/link?src=${encodeURIComponent(S.src)}&i=${i}`); } catch (e) { return; }
  if (!$('c-flow')) return;  // during the request, a different object took the details panel
  const hours = d.bin_s / 3600, xs = d.rows.map((_, b) => hms(b * d.bin_s).slice(0, 5));
  lineChart($('c-flow'), xs, [{name: 'flow', color: SERIES[0],
    values: d.rows.map((r) => (r[0] / S.sample + r[1]) / hours)}], 0, 'time', 'max');
  lineChart($('c-speed'), xs, turn ? [{name: 'time', color: SERIES[0], values: d.rows.map((r) => (r[2] ? r[3] / r[2] : TT0[i]))}]
    : [{name: 'speed', color: SERIES[0], values: d.rows.map((r) => (r[2] ? net.len[i] / (r[3] / r[2]) : net.fs[i]) * 3.6)}],
    0, 'time', turn ? 'max' : 'min');
}

async function showVehicle(v, link) {
  let d;
  try { d = await api(`/api/vehicle?src=${encodeURIComponent(S.src)}&i=${v}`); } catch (e) { return; }
  $('info').innerHTML = `<h2>Vehicle</h2><dl>
    <dt>ID</dt><dd>${esc(d.id)}</dd>
    <dt>Type</dt><dd>${esc(MODES[d.mode] || d.mode)}</dd>
    ${d.line ? `<dt>PT line</dt><dd>${esc(d.line)}</dd><dt>PT route</dt><dd>${esc(d.route)}</dd>` : ''}
    <dt>On link</dt><dd>${esc(S.net.ids[link])}</dd></dl>`;
}

// ------------------------------------------------ editor of a link or a node

// Value of attribute k of link i: its edit, or the value of the network.
const val = (i, k) => { const e = S.edits.get(i); return e && e[k] !== undefined ? e[k] : S.net[k][i]; };
const isTurn = (i) => CX[i] === CX[i];
const linkName = (i) => (TAP[i] >= 0 ? `${S.net.ids[TAP[i]]} → ${S.net.ids[TEX[i]]}` : S.net.ids[i]);
const storeKey = () => `matsimviz.edits:${RUN}`;

// The edits stay in the browser (localStorage, by link id). The network file of the run does not change.
function loadEdits() {
  let saved = {};
  try { saved = JSON.parse(localStorage.getItem(storeKey()) || '{}'); } catch (e) { /* no storage: the edits last until the page closes */ }
  if (!Object.keys(saved).length) return;
  const index = new Map(S.net.ids.map((id, i) => [id, i]));
  for (const [id, e] of Object.entries(saved)) if (index.has(id)) S.edits.set(index.get(id), e);
}

function editsChanged() {
  try {
    localStorage.setItem(storeKey(), JSON.stringify(Object.fromEntries([...S.edits].map(([i, e]) => [S.net.ids[i], e]))));
  } catch (e) { /* no storage */ }
  $('edcount').textContent = S.edits.size ? `${S.edits.size} ${S.edits.size === 1 ? 'link has' : 'links have'} edits (yellow on the map). `
    + 'They stay in this browser. The network file of the run does not change.' : 'No edits.';
  $('edexport').disabled = $('edclear').disabled = !S.edits.size;
  paintLinks();
}

// Set attribute k of link i to v; without v, remove the edit of this attribute.
function setEdit(i, k, v) {
  const e = S.edits.get(i) || {};
  if (v === undefined) delete e[k]; else e[k] = v;
  if (Object.keys(e).length) S.edits.set(i, e); else S.edits.delete(i);
}

// Time of a vehicle alone on link l, s: QSim keeps it for floor(length / free speed) + 1 seconds. The server gives the
// floor from the values of the network file (S.net.ft): the rounded values of the page can give 1 s more.
function freeTime(l) {
  const e = S.edits.get(l);
  return (e && (e.fs !== undefined || e.len !== undefined) ? Math.floor(val(l, 'len') / val(l, 'fs')) : S.net.ft[l]) + 1;
}

// Number that an editor field shows for link l. k: 'cap', 'lanes', 'len', 'kmh' (free speed) or 'time' (time on a turn
// link, which changes the free speed). net: the value of the network, without the edits.
function shown(l, k, net) {
  const at = (a) => (net ? S.net[a][l] : val(l, a));
  const v = k === 'kmh' ? at('fs') * 3.6 : k === 'time' ? (net ? S.net.ft[l] + 1 : freeTime(l)) : at(k);
  return +v.toFixed(k === 'lanes' ? 2 : 1);
}

// The links of the object in the editor: one link, or the approach links, the turn links and the exit links of a node.
function objectLinks(kind, i) {
  if (kind === 'link') return {appr: [i], turns: [], exits: []};
  const appr = [], turns = [], exits = [];
  for (let l = 0; l < S.n; l++) {
    if (ST[l] === i) (isTurn(l) ? turns : appr).push(l);
    else if (SF[l] === i) exits.push(l);
  }
  return {appr, turns, exits};
}

function openEditor(kind, i) {
  const o = objectLinks(kind, i);
  S.sel = {kind, i, ...o, set: new Set([...o.appr, ...o.turns])};
  document.body.classList.add('editing');
  renderEditor();
  editsChanged();
  runTest();
}

function closeEditor() {
  S.sel = null;
  S.testNo++;  // an answer that arrives later has no editor to go to
  document.body.classList.remove('editing');
  paintLinks();
}

// One number field of the editor.
function field(l, k, name) {
  const e = S.edits.get(l), changed = e && e[k === 'kmh' || k === 'time' ? 'fs' : k] !== undefined;
  return `<input type="number" min="0" step="any" data-l="${l}" data-k="${k}" value="${shown(l, k)}"
    aria-label="${esc(name)}"${changed ? ' class="changed"' : ''}>`;
}

function renderEditor() {
  const sel = S.sel, net = S.net;
  const focus = document.activeElement && document.activeElement.dataset.k
    ? `input[data-l="${document.activeElement.dataset.l}"][data-k="${document.activeElement.dataset.k}"]` : '';
  const link = (l, text) => `<button class="lnk" data-link="${l}">${esc(text)}</button>`;
  let html;
  if (sel.kind === 'link') {
    const i = sel.i, lab = (k, name) => `<label>${name}${field(i, k, name)}</label>`;
    $('edtitle').textContent = `Link ${linkName(i)}`;
    html = `<div class="form">${lab('kmh', 'Free speed, km/h')}${lab('cap', 'Capacity, veh/h')}${lab('lanes', 'Lanes')}
      ${lab('len', 'Length, m')}${isTurn(i) ? lab('time', 'Time on the turn, s') : ''}</div>
      <p class="note">Time at free speed: ${num(freeTime(i))} s.
      ${isTurn(i) ? 'The time on a turn link is the node delay of this turn. It sets the free speed.' : ''}</p>
      <div class="btns"><button data-act="test">Test calculation</button><button data-act="reset">Remove the edits of this link</button>
      <button data-site="${SF[i]}">${SF[i] === ST[i] ? 'Node' : 'Start node'}</button>
      ${SF[i] === ST[i] ? '' : `<button data-site="${ST[i]}">End node</button>`}</div>`;
  } else {
    $('edtitle').textContent = `Node ${net.sid[sel.i]}`;
    const rows = (list, cols) => list.map((l) => `<tr><td>${link(l, linkName(l))}</td>${cols.map(([k, name]) =>
      `<td>${field(l, k, `${name}, ${linkName(l)}`)}</td>`).join('')}</tr>`).join('');
    const A = [['cap', 'Capacity, veh/h'], ['lanes', 'Lanes'], ['kmh', 'Free speed, km/h']];
    const T = [['cap', 'Capacity, veh/h'], ['time', 'Time, s']];
    html = `<p class="note">${sel.turns.length ? 'An expanded intersection: each turn is a link with its capacity and its time (the node delay).'
        : 'A node without turn links: QSim limits each approach link by its flow capacity and by the storage of the next link.'}</p>
      <h2>Approach links</h2>${sel.appr.length ? `<table class="grid"><tr><th>Link</th>${A.map((c) => `<th>${c[1]}</th>`).join('')}</tr>
        ${rows(sel.appr, A)}</table>` : '<p class="note">No link ends at this node.</p>'}
      ${sel.turns.length ? `<h2>Turns</h2><table class="grid"><tr><th>From → to</th>${T.map((c) => `<th>${c[1]}</th>`).join('')}</tr>
        ${rows(sel.turns, T)}</table>` : ''}
      ${sel.exits.length ? `<h2>Exit links</h2><p class="note">${sel.exits.map((l) => link(l, net.ids[l])).join(', ')}</p>` : ''}
      <div class="btns"><button data-act="test">Test calculation</button><button data-act="reset">Remove the edits of this node</button></div>`;
  }
  $('edbody').innerHTML = html;
  if (focus && $('edbody').querySelector(focus)) $('edbody').querySelector(focus).focus();
}

function bindEditor() {
  $('edclose').onclick = closeEditor;
  $('edbody').addEventListener('change', (e) => {
    const l = +e.target.dataset.l, k = e.target.dataset.k, v = parseFloat(e.target.value);
    if (!k) return;
    if (v > 0) {
      const a = k === 'kmh' || k === 'time' ? 'fs' : k;
      // the number that the field shows for the network value is not an edit: it removes the edit of the attribute
      if (+v.toFixed(k === 'lanes' ? 2 : 1) === shown(l, k, true)) setEdit(l, a);
      else setEdit(l, a, k === 'kmh' ? v / 3.6 : k === 'time' ? val(l, 'len') / (Math.max(1, Math.round(v)) - 0.5) : v);
    }  // a value that is not more than zero is not an edit: the field shows the last value again
    renderEditor(); editsChanged(); runTest();
  });
  $('edbody').addEventListener('click', (e) => {
    const d = e.target.dataset;
    if (d.link) { showLink(+d.link); openEditor('link', +d.link); }
    else if (d.site) openEditor('node', +d.site);
    else if (d.act === 'test') runTest();
    else if (d.act === 'reset') { for (const l of S.sel.set) S.edits.delete(l); renderEditor(); editsChanged(); runTest(); }
  });
  $('edclear').onclick = () => { S.edits.clear(); if (S.sel) renderEditor(); editsChanged(); if (S.sel) runTest(); };
  $('edexport').onclick = () => {
    // one record for each link: the changed attributes in the units of the MATSim network file, and the values before
    const names = {fs: 'freespeed', cap: 'capacity', lanes: 'permlanes', len: 'length'};
    const out = [...S.edits].map(([i, e]) => ({link: S.net.ids[i],
      ...Object.fromEntries(Object.entries(e).map(([k, v]) => [names[k], +v.toFixed(4)])),
      before: Object.fromEntries(Object.keys(e).map((k) => [names[k], S.net[k][i]]))}));
    const a = document.createElement('a');
    a.href = URL.createObjectURL(new Blob([JSON.stringify(out, null, 1)], {type: 'application/json'}));
    a.download = 'network_edits.json';
    a.click();
    URL.revokeObjectURL(a.href);
  };
  editsChanged();
}

// ----------------------------------------------------------- test calculation

// The server sends the vehicles of the run through the object again: with the attributes of the run, and with the edits.
async function runTest() {
  const sel = S.sel, box = $('edtest');
  if (!sel) return;
  if (!S.src) { box.innerHTML = '<h2>Test calculation</h2><p class="note">A test calculation needs the events of the run.</p>'; return; }
  const edits = {};
  for (const l of sel.set) if (S.edits.has(l)) edits[l] = S.edits.get(l);
  const no = ++S.testNo;
  box.insertAdjacentHTML('afterbegin', '<p class="note" id="edwait">Test calculation in progress. The first one for an object reads all vehicles of the day.</p>');
  let d;
  try {
    d = await api(`/api/test?src=${encodeURIComponent(S.src)}&kind=${sel.kind}&i=${sel.i}&e=${encodeURIComponent(JSON.stringify(edits))}`);
  } catch (e) {
    if (no === S.testNo) box.innerHTML = `<h2>Test calculation</h2><p class="note">The test calculation failed: ${esc(e.message)}</p>`;
    return;
  }
  if (no === S.testNo) renderTest(d);
}

function renderTest(d) {
  const box = $('edtest'), f = S.sample, ed = d.edited, hours = d.bin_s / 3600;
  if (!d.links.some((L) => L.n)) {
    box.innerHTML = '<h2>Test calculation</h2><p class="note">No vehicle of this events source passes the object.</p>';
    return;
  }
  const mean = (L, k) => (L.n ? L.sum[k] / L.n : L.free[Math.max(0, k - 1)]);
  // Time that the vehicles lose on the object, veh·h of the full population: run, replay, replay with the edits.
  // A row is [vehicles, time of the run, time of each replay, time without other vehicles for each replay].
  const R = ed ? 2 : 1;
  const lost = (rows, k) => Math.max(0, rows.reduce((s, r) => s + r[1 + k] - r[2 + R + Math.max(0, k - 1)], 0)) / 3600 / f;
  const total = (rows, k) => rows.reduce((s, r) => s + r[1 + k], 0) / 3600 / f;
  const ks = [0, 1, 2].slice(0, R + 1), sums = d.links.map((L) => [L.n, ...L.sum, ...L.fsum]);
  const day = ks.map((k) => lost(sums, k)), all = ks.map((k) => total(sums, k));
  const three = (v) => `run ${num(v[0], 1)}, replay ${num(v[1], 1)}${ed ? `, edited <b>${num(v[2], 1)}</b>` : ''}`;
  const gate = [0, 1].slice(0, ed ? 2 : 1).map((r) => d.links.reduce((s, L) => s + L.gate[r], 0) / 3600 / f);
  const late = d.links.filter((L) => L.n && mean(L, 0) - mean(L, 1) > Math.max(3, 0.3 * mean(L, 1)));
  const unserved = d.links.reduce((s, L) => s + L.lost[ed ? 1 : 0], 0);
  const fill = (L, r) => (isTurn(L.i) ? '–' : `${num(100 * Math.min(1, L.maxq[r] / L.room[r]))} %`);
  box.innerHTML = `<h2>Test calculation</h2>
    <p class="note">${num(d.vehicles / f)} vehicles in a day pass the object again at their times of the run. "Replay" uses the
      attributes of the run${ed ? ', "Edited" uses your edits' : ''}. The routes do not change.</p>
    <table class="grid"><tr><th>Link</th><th>Veh/day</th><th>Run, s</th><th>Replay, s</th>${ed ? '<th>Edited, s</th>' : ''}<th>Fill</th></tr>
    ${d.links.map((L) => `<tr class="${ed && L.n ? (mean(L, 2) > mean(L, 1) + 0.5 ? 'worse' : mean(L, 2) < mean(L, 1) - 0.5 ? 'better' : '') : ''}">
      <td>${esc(linkName(L.i))}</td><td>${num(L.n / f)}</td><td>${num(mean(L, 0), 1)}</td><td>${num(mean(L, 1), 1)}</td>
      ${ed ? `<td class="t">${num(mean(L, 2), 1)}</td>` : ''}<td>${fill(L, 0)}${ed && !isTurn(L.i) ? ` → ${fill(L, 1)}` : ''}</td></tr>`).join('')}</table>
    <p class="note">Mean time on each link. "Fill" is the largest load of the link as a share of its storage; a turn link
      has storage for one vehicle only.</p>
    <dl><dt>Time on the object</dt><dd>${three(all)} veh·h in a day</dd>
    <dt>Of this, in queues</dt><dd>${three(day)} veh·h</dd>
    ${gate.some((g) => g >= 0.05) ? `<dt>Wait before the object</dt><dd>replay ${num(gate[0], 1)}${ed ? `, edited <b>${num(gate[1], 1)}</b>` : ''} veh·h: the
      object was full, and the queue goes to the links before it</dd>` : ''}</dl>
    ${ed && day[2] + gate[1] > 3 * (day[1] + gate[0]) + 20 ? `<p class="note"><b>With the edits, the object cannot serve the vehicles of the
      run: the queue grows through the day.</b> In a full run, the drivers change their routes and times, and the queue is shorter.</p>` : ''}
    ${unserved ? `<p class="note">${num(unserved / f)} vehicle traversals did not end 12 hours after the last arrival.</p>` : ''}
    ${late.length ? `<p class="note">In the run, the time is longer than in the replay on: ${late.map((L) => esc(linkName(L.i))).join(', ')}.
      The cause is not in the attributes of the object: a queue from the links after it holds the vehicles.</p>` : ''}
    <h2>${d.links.length > 1 ? 'Time on the object, veh·h in an hour' : 'Time on the link, s'}</h2><div class="chart" id="c-test"></div>
    <p class="note">The test shows the effect of the attributes on this object only. The traffic before and after it, and
      the route choice, need a full run.</p>`;
  const nb = d.links[0].bins.length, xs = Array.from({length: nb}, (_, b) => hms(b * d.bin_s).slice(0, 5));
  const names = ['run', 'replay', 'edited'].slice(0, ed ? 3 : 2);
  const series = names.map((name, k) => ({name, color: SERIES[[3, 0, 1][k]], values: xs.map((_, b) => (d.links.length > 1
    ? total(d.links.map((L) => L.bins[b]), k) / hours
    : (d.links[0].bins[b][0] ? d.links[0].bins[b][1 + k] / d.links[0].bins[b][0] : d.links[0].free[Math.max(0, k - 1)])))}));
  lineChart($('c-test'), xs, series, 1, 'time');
}

// ------------------------------------------------------------------ trip ends

// Trip ends by link from the server: activities that end on the link (generation) and that start on it (absorption).
// The first request for an events file starts the count; the page asks again until the count is complete.
async function loadOd() {
  const key = S.src, note = $('odnote');
  if (!key) { note.textContent = 'Trip ends need the events of the run.'; return; }
  let st;
  try { st = await api(`/api/od?src=${encodeURIComponent(key)}`); } catch (e) { note.textContent = `No trip ends: ${e.message}`; return; }
  if (key !== S.src || !S.odShow.some(Boolean)) return;
  if (st.state === 'building') {
    note.textContent = `The server counts the trip ends in the events file${st.size ? `: ${num(100 * st.read / st.size)} %` : ''}. This occurs one time.`;
    setTimeout(loadOd, 1500);
    return;
  }
  if (st.state !== 'done' && st.state !== 'truncated') { note.textContent = st.error || 'No trip ends for this source.'; return; }
  const raw = new Uint32Array(await api(`/api/oddata?src=${encodeURIComponent(key)}`, true));
  if (key !== S.src) return;
  // generation and absorption for the day, then for each period
  S.od = Array.from({length: raw.length / S.n}, (_, k) => raw.subarray(k * S.n, (k + 1) * S.n));
  S.odPeriods = ['Day', ...(st.periods || []).map(([a, b]) => `${hms(a).slice(0, 5)}–${hms(b).slice(0, 5)}`)].slice(0, S.od.length / 2);
  S.odPeriod = Math.min(S.odPeriod, S.odPeriods.length - 1);
  S.odKey = '';
  $('odperiod').hidden = false;
  $('odperiod').innerHTML = S.odPeriods.map((name, k) =>
    `<button data-p="${k}" aria-pressed="${k === S.odPeriod}">${name}</button>`).join('');
  note.textContent = `Trips of persons, all modes, scaled to the full population (×${num(1 / S.sample, 1)}). A circle is the sum of `
    + 'the links around it: zoom in for more detail. Click a circle for its numbers. In the morning, the trips start '
    + 'where the persons live and end where they work.'
    + (st.state === 'truncated' ? ' The events file is not complete: the numbers are for the recorded part.' : '');
  S.dirty = true;
}

// Circles of the trip ends at this zoom: the links in one square of OD_CELL_PX pixels give one circle at their
// weighted center. v: generation and absorption of the full population.
function odPoints() {
  const z = Math.round(map.getZoom() * 2) / 2, key = `${z}|${S.src}|${S.odPeriod}`;
  if (key === S.odKey) return S.odPts;
  const net = S.net, g = S.od[2 * S.odPeriod], a = S.od[2 * S.odPeriod + 1];
  const cell = 360 / 2 ** z / 512 * OD_CELL_PX, celly = cell * Math.cos((S.bounds[0][1] + S.bounds[1][1]) * Math.PI / 360);
  const cells = new Map();
  for (let i = 0; i < S.n; i++) {
    const w = g[i] + a[i];
    if (!w) continue;
    const x = (net.x0[i] + net.x1[i]) / 2, y = (net.y0[i] + net.y1[i]) / 2;
    const k = Math.floor(x / cell) * 4194304 + Math.floor(y / celly);
    let c = cells.get(k);
    if (!c) cells.set(k, c = {x: 0, y: 0, w: 0, g: 0, a: 0, n: 0});
    c.x += x * w; c.y += y * w; c.w += w; c.g += g[i]; c.a += a[i]; c.n++;
  }
  S.odPts = [...cells.values()].map((c) => ({p: [c.x / c.w, c.y / c.w], v: [c.g / S.sample, c.a / S.sample], n: c.n}));
  S.odMax = 1;
  for (const d of S.odPts) S.odMax = Math.max(S.odMax, d.v[0], d.v[1]);
  S.odKey = key;
  return S.odPts;
}

// Labels of the trip-end circles: only the circles in the view. A text layer makes the geometry of each label in
// JavaScript, thus the labels of all circles of a city stop the page for seconds. The list changes only with its key:
// a new list in each frame makes the layer build its geometry again in each frame.
function odLabels() {
  const b = map.getBounds(), key = `${S.odKey}|${b.toArray().flat().map((v) => v.toFixed(3)).join()}`;
  if (key !== S.odLabKey) {
    S.odLabKey = key;
    const seen = S.odPts.filter((d) => b.contains(d.p));
    S.odLab = [0, 1].map((k) => seen.filter((d) => d.v[k] >= 0.5));
  }
  return S.odLab;
}

function showTrips(d) {
  const when = S.odPeriod ? `from ${S.odPeriods[S.odPeriod].replace('–', ' to ')}` : 'in a day';
  $('info').innerHTML = `<h2>Trip ends</h2><dl>
    <dt>Generation</dt><dd>${num(Math.round(d.v[0]))} trips start here ${when}</dd>
    <dt>Absorption</dt><dd>${num(Math.round(d.v[1]))} trips end here ${when}</dd>
    <dt>Links</dt><dd>${num(d.n)} in this circle</dd></dl>
    <p class="note">A trip starts where an activity ends, and it ends where the next activity starts. The numbers are
      persons of all modes, scaled to the full population.</p>`;
}

start().catch((e) => { document.body.className = ''; message('The scenario did not open', e.message, true); });
