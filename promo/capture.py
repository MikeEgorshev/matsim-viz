"""Frames of the promo video: one continuous take of the map of an open scenario, made frame by frame.

The script opens the map in Chromium, stops the clock of the page and sets each frame itself: simulation time, camera,
pointer, captions. Thus the video is smooth on any computer. Start the server first:

    python matsim_viz.py <folder with demo/berlin-v7.1-1pct>
    python promo/capture.py --out <frames folder> [--from 0 --to 9999] [--every 1]

The scene times come from the length of the voice lines (promo/audio/durations.json). `--every 15` makes a fast preview.
Then promo/encode.py (Blender) makes the MP4 files with the voice.
"""
import argparse, json, math
from pathlib import Path
from playwright.sync_api import sync_playwright

HERE = Path(__file__).parent
ap = argparse.ArgumentParser()
ap.add_argument("--url", default="http://localhost:8766/?run=demo%2Fberlin-v7.1-1pct")
ap.add_argument("--out", required=True)
ap.add_argument("--from", dest="first", type=int, default=0)
ap.add_argument("--to", dest="last", type=int, default=10 ** 9)
ap.add_argument("--every", type=int, default=1)
ap.add_argument("--link", type=int, default=97738)        # the link of the editor scene (index in the network)
ap.add_argument("--capacity", default="4400")             # the capacity that the pointer types in the editor
A = ap.parse_args()

FPS = 30
DUR = json.loads((HERE / "audio" / "durations.json").read_text())
LEAD, GAP, TAIL = 0.8, 0.5, 2.6
T = []                                                    # start of each scene, s
t = LEAD
for i in range(1, 7):
    T.append(t)
    t += max(DUR[f"en{i}"], DUR[f"ru{i}"]) + GAP
TOTAL = t - GAP + TAIL
T1, T2, T3, T4, T5, T6 = T
(HERE / "timeline.json").write_text(json.dumps({"fps": FPS, "starts": T, "total": TOTAL}))

CENTER = [13.405, 52.515]
# camera: time, center, zoom, bearing, pitch
CAM = [
    (0.0, [13.40, 52.50], 8.9, 0, 0),
    (T2, CENTER, 10.3, -8, 30),
    (T3, [13.39, 52.51], 11.6, -14, 42),
    (T4 - 0.4, [13.37, 52.50], 12.0, -6, 30),
    (T4 + 1.7, "LINK", 15.4, 0, 0),
    (T5 + 0.4, "LINK", 15.4, 0, 0),
    (T5 + 2.6, CENTER, 11.2, 0, 0),
    (T6 + 0.2, CENTER, 11.2, 0, 0),
    (TOTAL, [13.40, 52.51], 9.6, 14, 38),
]
# simulation seconds in one second of the video
RATE = [(0.0, 200), (T4 - 0.4, 200), (T4 + 1.7, 45), (T5 + 0.4, 45), (T5 + 2.6, 200), (TOTAL, 200)]
T0 = 6.4 * 3600

SEL = {
    "speed": "document.querySelector('[data-mode=\"speed\"]')", "flow": "document.querySelector('[data-mode=\"volume\"]')",
    "kind": "document.querySelector('[data-mode=\"kind\"]')", "od0": "document.querySelector('[data-od=\"0\"]')",
    "od1": "document.querySelector('[data-od=\"1\"]')", "period": "document.querySelector('#odperiod [data-p=\"1\"]')",
    "edit": "[...document.querySelectorAll('#link button, #left button')].find((b) => /Edit and test/.test(b.textContent))",
    "cap": "document.querySelector('#edbody input[data-k=\"cap\"]')", "close": "document.getElementById('edclose')",
    "score": "document.querySelector('#right canvas, #right svg')", "right": "document.getElementById('right')",
}
CENTER_OF = "((e) => { const r = e.getBoundingClientRect(); return [r.x + r.width / 2, r.y + r.height / 2]; })"
LINK_XY = f"(() => {{ const l = {A.link}, p = map.project([(SRC[2 * l] + TGT[2 * l]) / 2, (SRC[2 * l + 1] + TGT[2 * l + 1]) / 2]); return [p.x, p.y]; }})()"
WAIT_TEST = "new Promise((res) => { const f = (n) => (!document.getElementById('edwait') && document.querySelector('#edtest table') || n > 1200) ? setTimeout(res, 250) : setTimeout(() => f(n + 1), 50); f(0); })"

# pointer: (start, duration, target). The target is found when the move starts.
MOVES = [
    (T2 + 1.9, 0.8, CENTER_OF + f"({SEL['speed']})"),
    (T2 + 4.3, 0.6, CENTER_OF + f"({SEL['flow']})"),
    (T3 + 0.6, 1.2, "(() => { const r = document.getElementById('right').getBoundingClientRect(); return [r.x + 70, r.y + 170]; })()"),
    (T3 + 2.2, 2.6, "(() => { const r = document.getElementById('right').getBoundingClientRect(); return [r.x + 270, r.y + 150]; })()"),
    (T3 + 5.0, 1.4, "(() => { const r = document.getElementById('right').getBoundingClientRect(); return [r.x + 150, r.y + 380]; })()"),
    (T3 + 6.8, 1.0, CENTER_OF + f"({SEL['speed']})"),
    (T4 + 1.2, 0.9, LINK_XY),
    (T4 + 2.4, 0.7, CENTER_OF + f"({SEL['edit']})"),
    (T4 + 3.4, 0.7, CENTER_OF + f"({SEL['cap']})"),
    (T4 + 6.0, 1.2, "(() => { const r = document.getElementById('edtest').getBoundingClientRect(); return [r.x + 250, Math.min(r.y + 330, 900)]; })()"),
    (T5 - 0.3, 0.6, CENTER_OF + f"({SEL['close']})"),
    (T5 + 0.6, 0.7, CENTER_OF + f"({SEL['kind']})"),
    (T5 + 1.6, 0.6, CENTER_OF + f"({SEL['od0']})"),
    (T5 + 2.4, 0.4, CENTER_OF + f"({SEL['od1']})"),
    (T5 + 3.6, 0.7, CENTER_OF + f"({SEL['period']})"),
    (T5 + 4.8, 1.2, "[1050, 520]"),
    (T6 + 0.1, 0.6, CENTER_OF + f"({SEL['od0']})"),
    (T6 + 0.9, 0.3, CENTER_OF + f"({SEL['od1']})"),
    (T6 + 1.5, 1.4, "[1500, 880]"),
]
# actions: (time, JavaScript, is a click of the pointer)
ACTS = [
    (T2 + 2.8, f"{SEL['speed']}.click()", True),
    (T2 + 5.0, f"{SEL['flow']}.click()", True),
    (T3 + 0.5, "document.getElementById('right').classList.add('promo-glow')", False),
    (T3 + 7.0, "document.getElementById('right').classList.remove('promo-glow')", False),
    (T3 + 7.9, f"{SEL['speed']}.click()", True),
    (T4 + 2.2, f"showLink({A.link})", True),
    (T4 + 3.2, f"{SEL['edit']}.click(); await {WAIT_TEST}", True),
    (T4 + 4.2, f"{SEL['cap']}.focus(); {SEL['cap']}.select()", True),
    (T4 + 5.4, f"{SEL['cap']}.dispatchEvent(new Event('change', {{bubbles: true}})); await new Promise((r) => setTimeout(r, 300)); await {WAIT_TEST}", False),
    (T5 + 0.35, f"{SEL['close']}.click()", True),
    (T5 + 1.35, f"{SEL['kind']}.click()", True),
    (T5 + 2.25, f"{SEL['od0']}.click()", True),
    (T5 + 2.85, f"{SEL['od1']}.click(); for (let i = 0; i < 2400 && !S.od; i++) await new Promise((r) => setTimeout(r, 250))", True),
    (T5 + 4.35, f"{SEL['period']}.click()", True),
    (T6 + 0.75, f"{SEL['od0']}.click()", True),
    (T6 + 1.25, f"{SEL['od1']}.click()", True),
]
TYPE = (T4 + 4.4, T4 + 5.2)                               # the pointer types the capacity in this interval
# captions: (start, end, text)
CAPS = [
    (T2 + 0.1, T2 + 3.1, "Every vehicle of the run, second by second"),
    (T2 + 3.1, T3 - 0.2, "Speed and flow show where the network breaks down"),
    (T3 + 0.1, T3 + 3.0, "Keep control of the run on the same screen"),
    (T3 + 3.0, T4 - 0.2, "Scores · mode shares · iteration time — live"),
    (T4 + 0.1, T4 + 2.6, "Click a link or a junction"),
    (T4 + 2.6, T4 + 5.2, "Change its capacity or its speed"),
    (T4 + 5.2, T5 - 0.2, "The map replays the traffic through it in seconds"),
    (T5 + 0.1, T5 + 2.6, "The analytics stay on the map"),
    (T5 + 2.6, T6 - 0.2, "Where trips start, where they end, and when"),
]
TITLE = (0.25, T2 - 0.35)
CARD = [(T6 + 0.5, "c0"), (T6 + 2.9, "c1"), (T6 + 5.1, "c2"), (T6 + 7.7, "c3")]

SETUP = r"""
() => {
  const css = document.createElement('style');
  css.textContent = `
    #promo-cur { position: fixed; left: 0; top: 0; z-index: 99; pointer-events: none; width: 28px; height: 28px; }
    #promo-ring { position: fixed; left: 0; top: 0; z-index: 98; pointer-events: none; width: 10px; height: 10px; margin: -5px 0 0 -5px;
      border: 3px solid #5aa9ff; border-radius: 50%; opacity: 0; }
    #promo-cap { position: fixed; left: 935px; top: 34px; transform: translateX(-50%); z-index: 90; pointer-events: none;
      font: 600 31px/1.25 system-ui, 'Segoe UI', sans-serif; color: #f4f3ef; background: rgba(13,13,13,.86);
      border: 1px solid rgba(255,255,255,.16); border-radius: 16px; padding: 14px 30px; white-space: nowrap; opacity: 0;
      box-shadow: 0 10px 40px rgba(0,0,0,.55); }
    #promo-title { position: fixed; left: 935px; top: 330px; transform: translateX(-50%); z-index: 90; pointer-events: none; text-align: center;
      color: #fff; opacity: 0; text-shadow: 0 4px 30px rgba(0,0,0,.95), 0 0 6px rgba(0,0,0,.9); white-space: nowrap; }
    #promo-title b { display: block; font: 700 118px/1.05 system-ui, 'Segoe UI', sans-serif; letter-spacing: -2px; }
    #promo-title span { display: block; margin-top: 18px; font: 500 40px/1.2 system-ui, 'Segoe UI', sans-serif; color: #dfe9f7; }
    #promo-card { position: fixed; left: 935px; top: 215px; transform: translateX(-50%); z-index: 90; pointer-events: none; width: 900px;
      box-sizing: border-box; padding: 44px 52px 46px; border-radius: 26px; background: rgba(13,13,13,.90); opacity: 0;
      border: 1px solid rgba(255,255,255,.16); box-shadow: 0 24px 90px rgba(0,0,0,.7); color: #f4f3ef; font-family: system-ui, 'Segoe UI', sans-serif; }
    #promo-card [data-c] { opacity: 0; }
    #promo-card h1 { margin: 0; font: 700 58px/1.1 system-ui, 'Segoe UI', sans-serif; letter-spacing: -1px; }
    #promo-card .url { margin-top: 14px; font: 500 30px/1.2 Consolas, 'Cascadia Mono', monospace; color: #7fbcff; }
    #promo-card .chips { margin-top: 34px; display: flex; gap: 14px; flex-wrap: wrap; }
    #promo-card .chips span { font: 600 26px/1 system-ui, 'Segoe UI', sans-serif; padding: 15px 22px; border-radius: 999px;
      background: rgba(90,169,255,.16); border: 1px solid rgba(90,169,255,.55); color: #dcecff; }
    #promo-card pre { margin: 30px 0 0; padding: 20px 24px; border-radius: 14px; background: #050505; border: 1px solid rgba(255,255,255,.14);
      font: 500 25px/1.5 Consolas, 'Cascadia Mono', monospace; color: #e9e7e0; white-space: pre; }
    #promo-card pre i { color: #8a8a84; font-style: normal; }
    #promo-card .tag { margin-top: 30px; font: 700 40px/1.15 system-ui, 'Segoe UI', sans-serif; color: #fff; }
    .promo-glow { outline: 3px solid #5aa9ff; outline-offset: 3px; box-shadow: 0 0 46px rgba(90,169,255,.55) !important; }
  `;
  document.head.appendChild(css);
  document.body.insertAdjacentHTML('beforeend', `
    <svg id="promo-cur" viewBox="0 0 28 28"><path d="M4 2 L4 22 L9.5 17 L13.2 25.5 L16.6 24 L13 15.8 L20.5 15.8 Z" fill="#fff" stroke="#111" stroke-width="1.6" stroke-linejoin="round"/></svg>
    <div id="promo-ring"></div><div id="promo-cap"></div>
    <div id="promo-title"><b>MATSim Viz</b><span>Your simulation, alive on the map</span></div>
    <div id="promo-card">
      <h1 data-c="c0">Open source on GitHub</h1>
      <div class="url" data-c="c0">github.com/MikeEgorshev/matsim-viz</div>
      <div class="chips"><span data-c="c1">Fork it</span><span data-c="c1">Plug in your own modules</span><span data-c="c2">Connect any MATSim scenario</span></div>
      <pre data-c="c2"><i># any output folder of MATSim</i>
python matsim_viz.py &lt;your-scenario&gt;</pre>
      <div class="tag" data-c="c3">One command — and your city moves.</div>
    </div>`);
  document.getElementById('play').innerHTML = '&#10074;&#10074;';
  S.playing = false; S.live = false;
  const wait = (ms) => new Promise((r) => setTimeout(r, ms)), raf = () => new Promise((r) => requestAnimationFrame(r));
  window.__frame = async (s) => {
    S.t = s.t; document.getElementById('play').textContent = '❚❚';
    map.jumpTo({center: s.c, zoom: s.z, bearing: s.b, pitch: s.p});
    document.getElementById('promo-cur').style.transform = `translate(${s.cx - 4}px, ${s.cy - 2}px)`;
    const ring = document.getElementById('promo-ring');
    ring.style.transform = `translate(${s.cx}px, ${s.cy}px) scale(${1 + 5 * s.ring})`; ring.style.opacity = s.ring > 0 ? 1 - s.ring : 0;
    const cap = document.getElementById('promo-cap');
    if (s.cap) cap.textContent = s.cap;
    cap.style.opacity = s.capA; cap.style.top = `${34 - 10 * (1 - s.capA)}px`;
    document.getElementById('promo-title').style.opacity = s.title;
    document.getElementById('promo-card').style.opacity = s.card;
    for (const e of document.querySelectorAll('#promo-card [data-c]')) { const a = s.parts[e.dataset.c] || 0; e.style.opacity = a; e.style.transform = `translateY(${12 * (1 - a)}px)`; }
    if (s.typed !== null) { const i = document.querySelector('#edbody input[data-k="cap"]'); if (i) i.value = s.typed; }
    const m = S.meta, k = Math.min(Math.floor(S.t / m.chunk_s), m.chunks - 1);
    for (let i = 0; i < 800 && !S.chunks.get(k); i++) { chunk(k); await wait(25); }
    if (S.mode !== 'kind') {
      const b = Math.min(Math.floor(S.t / m.bin_s), m.bins - 1);
      for (let i = 0; i < 800 && !S.bins.get(b); i++) { ensureBin(b); await wait(25); }
    }
    S.dirty = true;
    await raf(); await raf();
    for (let i = 0; i < 240 && !(map.loaded() && map.areTilesLoaded()); i++) await wait(25);
    S.dirty = true; document.getElementById('play').textContent = '❚❚';
    await raf(); await raf(); await raf();
  };
}
"""


def ease(x):
    x = min(1.0, max(0.0, x))
    return x * x * (3 - 2 * x)


def lerp(a, b, f):
    return a + (b - a) * f


def camera(tau, link):
    pts = [(k[0], link if k[1] == "LINK" else k[1], *k[2:]) for k in CAM]
    for a, b in zip(pts, pts[1:]):
        if tau <= b[0]:
            f = ease((tau - a[0]) / (b[0] - a[0]))
            # a zoom change moves the center faster at the low zoom: weight the center by the scale
            g = f if abs(b[2] - a[2]) < 0.5 else (2 ** (-(lerp(a[2], b[2], f))) - 2 ** (-a[2])) / (2 ** (-b[2]) - 2 ** (-a[2]))
            return [lerp(a[1][0], b[1][0], g), lerp(a[1][1], b[1][1], g)], lerp(a[2], b[2], f), lerp(a[3], b[3], f), lerp(a[4], b[4], f)
    return pts[-1][1], pts[-1][2], pts[-1][3], pts[-1][4]


def sim_time(tau):
    t, prev = T0, RATE[0]
    for cur in RATE[1:]:
        if tau <= prev[0]:
            break
        end = min(tau, cur[0])
        f0, f1 = 0.0, (end - prev[0]) / (cur[0] - prev[0])
        r1 = lerp(prev[1], cur[1], f1)
        t += (prev[1] + r1) / 2 * (end - prev[0])
        prev = cur
    return t


def fade(tau, a, b, d=0.3):
    return max(0.0, min(1.0, (tau - a) / d, (b - tau) / d))


with sync_playwright() as p:
    browser = p.chromium.launch(headless=False, args=["--use-angle=d3d11", "--disable-backgrounding-occluded-windows",
        "--disable-renderer-backgrounding", "--disable-features=CalculateNativeWinOcclusion", "--window-size=1940,1180",
        "--force-device-scale-factor=1", "--hide-scrollbars"])
    page = browser.new_page(viewport={"width": 1920, "height": 1080})
    page.goto(A.url)
    page.wait_for_function("typeof S !== 'undefined' && S.net && S.linkData && S.meta && S.src && map && map.loaded()", timeout=300000)
    page.evaluate(SETUP)
    link = page.evaluate(f"[(SRC[2 * {A.link}] + TGT[2 * {A.link}]) / 2, (SRC[2 * {A.link} + 1] + TGT[2 * {A.link} + 1]) / 2]")
    out = Path(A.out)
    out.mkdir(parents=True, exist_ok=True)
    cur, moves, done = [1180.0, 640.0], {}, set()
    nframes = int(round(TOTAL * FPS))
    clicks = [a[0] for a in ACTS if a[2]]
    for n in range(nframes):
        tau = n / FPS
        # the actions and the pointer moves run for each frame, also for the frames that are not saved: the state must be right
        for i, (t0, js, _) in enumerate(ACTS):
            if tau >= t0 and i not in done:
                done.add(i)
                page.evaluate(f"(async () => {{ {js}; }})()")
        c, z, b, pitch = camera(tau, link)
        for i, (t0, d, target) in enumerate(MOVES):
            if tau >= t0 and i not in moves:
                page.evaluate("(s) => { map.jumpTo(s); }", {"center": c, "zoom": z, "bearing": b, "pitch": pitch})
                moves[i] = (list(cur), page.evaluate(target))
            if i in moves and t0 <= tau <= t0 + d + 1e-9:
                f = ease((tau - t0) / d)
                cur = [lerp(moves[i][0][0], moves[i][1][0], f), lerp(moves[i][0][1], moves[i][1][1], f)]
        if n < A.first or n > A.last or n % A.every:
            continue
        ring = max([(tau - tc) / 0.38 for tc in clicks if 0 <= tau - tc < 0.38] + [0])
        cap = next(((a, e, s) for a, e, s in CAPS if a <= tau < e), None)
        typed = None
        if TYPE[0] <= tau:
            k = min(len(A.capacity), int((tau - TYPE[0]) / (TYPE[1] - TYPE[0]) * len(A.capacity)) + 1)
            typed = A.capacity[:k] if tau < T4 + 5.4 else None
        state = {"t": sim_time(tau), "c": c, "z": z, "b": b, "p": pitch, "cx": cur[0], "cy": cur[1], "ring": ring,
                 "cap": cap[2] if cap else "", "capA": fade(tau, cap[0], cap[1]) if cap else 0.0,
                 "title": fade(tau, *TITLE, d=0.5), "card": fade(tau, CARD[0][0], TOTAL + 9, d=0.5),
                 "parts": {k: ease((tau - t0) / 0.45) for t0, k in CARD}, "typed": typed}
        page.evaluate("(s) => window.__frame(s)", state)
        page.screenshot(path=str(out / f"f_{n:05d}.jpg"), type="jpeg", quality=95)
        if n % 60 == 0:
            print(f"frame {n} of {nframes}, {tau:.1f} s", flush=True)
    browser.close()
print("frames", nframes, "seconds", round(TOTAL, 2))
