/*
 * Hero radar in 3D: plain WebGL2, no libraries.
 *
 * Every halftone dot is one particle with a home in two shapes, a radar disc and a web page
 * (before and after a redesign), and the vertex shader moves it between them. The hero demo
 * tells the story and the radar acts it out: an agent reads the page (Learn), the page turns
 * into a radar and changes flare up red (Watch), the page breaks and the same dots settle in
 * the new design (Heal). Without WebGL2 the flat radar in site.js runs instead.
 */
(() => {
  "use strict";

  const hero = document.querySelector(".hero");
  const flat = document.querySelector(".hero-bg");
  if (!hero || !flat) return;
  const root = document.documentElement;
  const canvas = document.createElement("canvas");
  canvas.className = "hero-radar3d";
  canvas.setAttribute("aria-hidden", "true");
  const gl = canvas.getContext("webgl2", { alpha: true, antialias: false, premultipliedAlpha: true });
  if (!gl) return; // the flat radar stays
  flat.after(canvas);

  const TAU = Math.PI * 2;
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const dark = window.matchMedia("(prefers-color-scheme: dark)");
  const clamp = (v, a = 0, b = 1) => Math.min(b, Math.max(a, v));

  /* ---------- Shapes ---------- */

  let seedState = 7;
  const rand = () => {
    seedState = (seedState * 1664525 + 1013904223) >>> 0;
    return seedState / 4294967296;
  };

  const RINGS = 50;
  const PAGE_W = 1.62;
  const PAGE_H = 1.08;
  const disc = [];
  for (let ring = 1; ring <= RINGS; ring += 1) {
    const r = ring / RINGS;
    const count = Math.max(6, Math.round(TAU * ring * 0.98));
    for (let k = 0; k < count; k += 1) disc.push([r, (k / count) * TAU]);
  }
  const N = disc.length;
  const COLS = Math.round(Math.sqrt((N * PAGE_W) / PAGE_H));
  const ROWS = Math.ceil(N / COLS);

  const within = (v, a, b) => v >= a && v < b;
  function chrome(u, v) {
    if (within(v, 0.03, 0.07)) {
      if (within(u, 0.03, 0.11)) return 0.9;
      if (within(u, 0.62, 0.69) || within(u, 0.73, 0.8) || within(u, 0.84, 0.91)) return 0.6;
    }
    return 0;
  }
  // The same six calls as in the demo: cards before the redesign, table rows after it.
  function pageBefore(u, v) {
    const top = chrome(u, v);
    if (top) return [top, -1];
    if (within(v, 0.13, 0.185) && within(u, 0.03, 0.36)) return [1, -1];
    for (let k = 0; k < 6; k += 1) {
      const x = u - (0.03 + (k % 3) * 0.325);
      const y = v - (0.26 + Math.floor(k / 3) * 0.37);
      if (!within(x, 0, 0.29) || !within(y, 0, 0.32)) continue;
      const edge = x < 0.0095 || x > 0.2805 || y < 0.0145 || y > 0.3055;
      if (edge) return [0.4, k];
      if (within(y, 0.05, 0.08) && within(x, 0.03, 0.24)) return [1, k];
      if (within(y, 0.1, 0.13) && within(x, 0.03, 0.17)) return [1, k];
      if (within(y, 0.18, 0.196) && within(x, 0.03, 0.13)) return [0.6, k];
      if (within(y, 0.23, 0.275) && within(x, 0.03, 0.1)) return [1, k];
      return [0, k];
    }
    return [0, -1];
  }
  function pageAfter(u, v) {
    const top = chrome(u, v);
    if (top) return [top, -1];
    if (within(v, 0.13, 0.185) && within(u, 0.32, 0.68)) return [1, -1];
    for (let k = 0; k < 6; k += 1) {
      const y = v - (0.26 + k * 0.118);
      if (!within(y, 0, 0.118)) continue;
      if (y < 0.0145 && within(u, 0.03, 0.97)) return [0.4, k];
      if (within(y, 0.045, 0.082)) {
        if (within(u, 0.05, 0.4 - (k % 3) * 0.045)) return [1, k];
        if (within(u, 0.54, 0.66)) return [0.6, k];
        if (within(u, 0.83, 0.94)) return [1, k];
      }
      return [0, k];
    }
    return [0, -1];
  }
  const cells = (shape) =>
    Array.from({ length: N }, (_, i) => {
      const u = ((i % COLS) + 0.5) / COLS;
      const v = (Math.floor(i / COLS) + 0.5) / ROWS;
      const [ink, rec] = shape(u, v);
      return { u, v, ink, rec };
    });
  const before = cells(pageBefore);
  const after = cells(pageAfter);

  // Pair disc dots with page cells column by column, so the change of shape flows instead of boiling.
  const BUCKETS = 90;
  function flowOrder(points) {
    const order = points.map((_, i) => i).sort((a, b) => points[a][0] - points[b][0]);
    const size = Math.ceil(N / BUCKETS);
    const result = [];
    for (let b = 0; b < BUCKETS; b += 1) {
      result.push(...order.slice(b * size, (b + 1) * size).sort((p, q) => points[p][1] - points[q][1]));
    }
    return result;
  }
  const discOrder = flowOrder(disc.map(([r, a]) => [r * Math.cos(a), r * Math.sin(a)]));
  const pageOrder = flowOrder(before.map((c) => [c.u, c.v]));

  // Each record keeps its own dots through the redesign: card k becomes row k.
  const afterOf = new Int32Array(N).fill(-1);
  {
    const free = new Set(after.keys());
    for (let k = 0; k < 6; k += 1) {
      const from = [...before.keys()].filter((i) => before[i].rec === k && before[i].ink > 0);
      const to = [...after.keys()].filter((i) => after[i].rec === k && after[i].ink > 0);
      for (let i = 0; i < Math.min(from.length, to.length); i += 1) {
        const target = to[Math.floor((i / Math.min(from.length, to.length)) * to.length)];
        afterOf[from[i]] = target;
        free.delete(target);
      }
    }
    for (let i = 0; i < N; i += 1) {
      if (afterOf[i] < 0 && free.has(i)) {
        afterOf[i] = i;
        free.delete(i);
      }
    }
    const rest = [...free];
    for (let i = 0; i < N; i += 1) if (afterOf[i] < 0) afterOf[i] = rest.pop();
  }

  const PILLAR = 16; // extra dots per event: the column that rises from a change
  const EVENTS = 3;
  const TOTAL = N + PILLAR * EVENTS;
  const FLOATS = 12;
  const data = new Float32Array(TOTAL * FLOATS);
  for (let i = 0; i < N; i += 1) {
    const [r, a] = disc[discOrder[i]];
    const from = before[pageOrder[i]];
    const to = after[afterOf[pageOrder[i]]];
    data.set([r, a, rand(), 0, from.u, from.v, from.ink, from.rec, to.u, to.v, to.ink, to.rec], i * FLOATS);
  }
  for (let e = 0; e < EVENTS; e += 1) {
    for (let k = 0; k < PILLAR; k += 1) {
      const row = new Array(FLOATS).fill(0);
      row[0] = e;
      row[1] = (k + 1) / PILLAR;
      row[3] = 1;
      data.set(row, (N + e * PILLAR + k) * FLOATS);
    }
  }

  /* ---------- Shaders ---------- */

  const DISTANCE = 2.7; // from the eye to the centre of the disc
  const TILT = 0.5; // how far the eye looks down on it, in radians
  const LEAN = TILT + 0.86; // the page lies back further still, like a sheet on a desk

  const COMMON = `#version 300 es
  precision highp float;
  const float TAU = 6.2831853;
  uniform vec2 uView;      // css pixels
  uniform vec3 uCentre;    // x, y in css pixels, pixels per unit
  uniform float uTime, uSweep, uDpr;
  uniform vec4 uEv[3];     // position and age in seconds, negative when idle
  uniform vec4 uText[5];   // boxes to keep readable
  uniform float uTextDim[5];
  float behind(float a) { return mod(uSweep - a, TAU); }
  float readable(vec2 px) {
    float keep = 1.0;
    for (int i = 0; i < 5; i++) {
      float d = length(max(abs(px - uText[i].xy) - uText[i].zw, 0.0));
      keep = min(keep, mix(uTextDim[i], 1.0, smoothstep(0.0, 70.0, d)));
    }
    return keep;
  }
  // Height of the wave the sweep pushes through the disc.
  float wave(float r, float b) {
    float crest = exp(-b * 4.2) + exp(-(TAU - b) * 16.0);
    return crest * (0.021 + 0.078 * r) * smoothstep(1.02, 0.72, r) * (0.75 + 0.25 * sin(r * 40.0 - uTime * 5.0));
  }
  const float DIST = ${DISTANCE.toFixed(4)};
  const vec2 TILT = vec2(${Math.cos(TILT).toFixed(6)}, ${Math.sin(TILT).toFixed(6)});
  vec4 project(vec3 p, out float w) {
    float y = p.y * TILT.x - p.z * TILT.y;
    float z = p.y * TILT.y + p.z * TILT.x;
    w = DIST / max(0.35, DIST - z);
    vec2 px = uCentre.xy + vec2(p.x, -y) * w * uCentre.z;
    return vec4(px.x / uView.x * 2.0 - 1.0, 1.0 - px.y / uView.y * 2.0, 0.0, 1.0);
  }`;

  const DOT_VS = `${COMMON}
  layout(location=0) in vec4 aDisc;  // radius, angle, seed; w marks the dots of a change
  layout(location=1) in vec4 aFrom;  // place on the page, ink, record
  layout(location=2) in vec4 aTo;
  uniform float uForm, uPageMix, uBreak, uScan, uKnown, uFields, uIntro, uCalm;
  uniform vec2 uLean;      // cos/sin of the page's lean
  uniform vec3 uBase, uHot, uEcho;
  out vec4 vColour;
  out float vSoft;

  float ease(float t) { t = clamp(t, 0.0, 1.0); return t * t * (3.0 - 2.0 * t); }
  vec3 pagePoint(vec2 uv) {
    vec2 q = (uv - 0.5) * vec2(${PAGE_W.toFixed(2)}, -${PAGE_H.toFixed(2)});
    return vec3(q.x, q.y * uLean.x + 0.03, -q.y * uLean.y);
  }

  void main() {
    float seed = aDisc.z;
    float w;
    float lit = 0.0, shine = 1.0, red = 0.0, alpha, radius;
    vec3 pos;

    if (aDisc.w > 0.5) {
      // A change: a column of dots rising from where the sweep found it.
      vec4 e = uEv[int(aDisc.x)];
      float level = aDisc.y;
      float rise = ease(e.w * 1.8 - level * 0.7);
      pos = e.xyz + vec3(0.0, wave(length(e.xz), behind(atan(e.z, e.x))) + level * 0.2 * rise, 0.0);
      float life = e.w < 0.0 ? 0.0 : rise * exp(-max(0.0, e.w - 1.6) * 0.9) * smoothstep(0.5, 0.95, uForm);
      alpha = life * (1.0 - level * 0.75);
      radius = mix(3.4, 1.3, level);
      if (level > 0.97) { radius = 5.2; alpha = life; }
      red = 1.0;
      lit = 1.0;
    } else {
      /* Disc: the sweep pushes a wave through the dots. */
      float r = aDisc.x, a = aDisc.y;
      vec3 d = vec3(r * cos(a), 0.0, r * sin(a));
      float b = behind(a);
      float glow = pow(max(0.0, 1.0 - b / 3.5), 2.2);
      float crest = exp(-b * 4.2) + exp(-(TAU - b) * 16.0);
      float swell = sin(r * 17.0 - uTime * 1.5) * 0.5 + 0.5;
      d.y = wave(r, b) + swell * 0.012;
      float discLit = clamp(glow * 0.75 + crest * 0.8, 0.0, 1.0);
      float discRed = 0.0;

      vec3 radar = d;
      for (int i = 0; i < 3; i++) {
        if (uEv[i].w < 0.0) continue;
        float dist = distance(d.xz, uEv[i].xz);
        float front = uEv[i].w * 0.42;
        float ring = exp(-pow((dist - front) / 0.035, 2.0)) * exp(-uEv[i].w * 1.7);
        float core = exp(-pow(dist / 0.035, 2.0)) * exp(-max(0.0, uEv[i].w - 2.0) * 0.6);
        radar.y += ring * 0.025;
        discRed = max(discRed, max(ring * 0.75, core));
      }
      discRed = clamp(discRed, 0.0, 1.0);
      float radarLit = max(discLit, discRed);

      /* Page: dots drawn as text, cards and rules; the scan line reads it. */
      float swap = ease(uPageMix * 1.7 - seed * 0.7);
      vec2 uv = mix(aFrom.xy, aTo.xy, swap);
      float ink = mix(aFrom.z, aTo.z, swap);
      float rec = mix(aFrom.w, aTo.w, step(0.5, swap));
      vec3 page = pagePoint(uv);
      vec3 out3 = vec3(0.0, uLean.y, uLean.x);
      float isRec = step(0.0, rec) * step(0.05, ink);
      float fall = uBreak * isRec;
      vec3 dir = vec3(fract(seed * 91.7) - 0.5, fract(seed * 47.3) - 0.62, fract(seed * 13.1) - 0.2);
      float slip = fract(sin(rec * 12.9 + 3.0) * 43758.5) - 0.5;
      float loose = step(0.8, seed);
      page += vec3(slip * 0.1, 0.0, 0.0) * fall + out3 * fall * (0.05 + 0.1 * abs(slip) + 0.012 * sin(uTime * 9.0 + rec * 2.0));
      page += dir * fall * mix(0.025, 0.24 + 0.03 * sin(uTime * 3.0 + seed * 40.0), loose);
      page += out3 * sin(swap * 3.14159) * 0.2 * (0.4 + seed);
      float toScan = uScan - uv.y;
      float line = exp(-abs(toScan) * 38.0);
      float wake = toScan > 0.0 ? exp(-toScan * 3.5) : 0.0;
      page += out3 * line * 0.045;
      float known = max(uKnown, wake);
      float pageLit = clamp(ink * (0.32 + 0.5 * known + uFields * isRec * step(0.55, ink) * 0.35) + line * 0.55, 0.0, 1.0);
      float pageRed = fall;
      pageLit = max(pageLit, fall * 0.6);

      /* From page to radar, each dot in its own time. */
      float m = ease(uForm * 1.8 - seed * 0.8);
      pos = mix(page, radar, m);
      float mid = sin(m * 3.14159);
      pos += vec3(sin(seed * 60.0), 0.6 + seed, cos(seed * 60.0)) * mid * 0.12;
      lit = mix(pageLit, radarLit, m);
      red = mix(pageRed, discRed, m);
      shine = lit * (1.0 - 0.3 * m * (1.0 - red)); // the sweep glows, but does not glare
      float body = mix(ink, 0.35, m);

      /* First appearance: out of a loose cloud. */
      float in1 = ease(uIntro * 1.9 - seed * 0.9);
      vec3 cloud = vec3(sin(seed * 311.0) * 1.7, 0.5 + cos(seed * 173.0) * 0.8, sin(seed * 97.0) * 1.2);
      pos = mix(cloud, pos, in1);

      alpha = mix(mix(0.13, 0.42, body), 1.0, shine) * in1;
      alpha *= mix(1.0, smoothstep(1.02, 0.7, r) * 0.85 + 0.15, m);
      radius = 0.95 + body * 0.7 + lit * mix(1.75, 2.5, m);
    }

    gl_Position = project(pos, w);

    vec2 px = vec2(gl_Position.x + 1.0, 1.0 - gl_Position.y) * 0.5 * uView;
    alpha *= readable(px);

    // Dots close to the viewer are out of focus, as through a lens.
    float blur = clamp((w - 1.25) * 1.6, 0.0, 1.0);
    radius *= w * uCentre.z / 860.0 * (1.0 + blur * 0.9);
    alpha *= 1.0 - blur * 0.55;
    vSoft = mix(0.18, 0.85, blur);
    float size = max(radius * 2.0 * uDpr, 1.0);
    gl_PointSize = size + 1.0;
    vColour = vec4(mix(mix(uBase, uHot, shine), uEcho, red), alpha * uCalm);
  }`;

  const DOT_FS = `#version 300 es
  precision highp float;
  in vec4 vColour;
  in float vSoft;
  uniform float uLight;
  out vec4 o;
  void main() {
    float d = length(gl_PointCoord - 0.5) * 2.0;
    float a = vColour.a * (1.0 - smoothstep(1.0 - vSoft, 1.0, d));
    o = vec4(vColour.rgb * a, a * mix(0.55, 1.0, uLight));
  }`;

  // Light on the disc plane (trail, sweep line, rings of a change) and the upright sheet of light.
  const LIGHT_VS = `${COMMON}
  uniform float uSheet;
  out vec2 vP;
  void main() {
    vec2 c = vec2(gl_VertexID & 1, gl_VertexID >> 1);
    float w;
    vec3 p;
    if (uSheet > 0.5) { p = vec3(c.x * cos(uSweep), c.y * 0.3, c.x * sin(uSweep)); vP = c; }
    else { vP = (c * 2.0 - 1.0) * 1.1; p = vec3(vP.x, 0.0, vP.y); }
    gl_Position = project(p, w);
    // Perspective-correct interpolation of vP.
    gl_Position *= 1.0 / w;
  }`;
  const LIGHT_FS = `${COMMON}
  in vec2 vP;
  uniform float uSheet, uAmount, uLight;
  uniform vec3 uHot, uEcho;
  out vec4 o;
  void main() {
    vec3 c = uHot;
    float a;
    if (uSheet > 0.5) {
      a = pow(1.0 - vP.y, 2.6) * 0.23 * smoothstep(0.0, 0.25, vP.x) * smoothstep(1.0, 0.75, vP.x);
    } else {
      float r = length(vP);
      float b = behind(atan(vP.y, vP.x));
      float edge = smoothstep(1.03, 0.8, r);
      a = pow(max(0.0, 1.0 - b / 1.5), 2.0) * 0.14 * edge;
      float off = r * sin(min(b, TAU - b));
      a += (min(b, TAU - b) < 1.5 ? exp(-pow(off / 0.0035, 2.0)) * 0.52 : 0.0) * edge;
      a += exp(-r * r * 900.0) * 0.6;
      float red = 0.0;
      for (int i = 0; i < 3; i++) {
        if (uEv[i].w < 0.0) continue;
        float d = distance(vP, uEv[i].xz);
        red += exp(-pow((d - uEv[i].w * 0.42) / 0.012, 2.0)) * exp(-uEv[i].w * 1.8) * 0.3;
        red += exp(-d * d * 260.0) * exp(-uEv[i].w * 0.55) * 0.55;
      }
      c = mix(c, uEcho, clamp(red / (a + red + 1e-4), 0.0, 1.0));
      a += red;
    }
    vec2 px = vec2(gl_FragCoord.x / uDpr, uView.y - gl_FragCoord.y / uDpr);
    a = clamp(a, 0.0, 1.0) * uAmount * readable(px);
    o = vec4(c * a, a * mix(0.35, 1.0, uLight));
  }`;

  function program(vs, fs) {
    const p = gl.createProgram();
    for (const [type, source] of [
      [gl.VERTEX_SHADER, vs],
      [gl.FRAGMENT_SHADER, fs],
    ]) {
      const s = gl.createShader(type);
      gl.shaderSource(s, source);
      gl.compileShader(s);
      if (!gl.getShaderParameter(s, gl.COMPILE_STATUS)) throw new Error(gl.getShaderInfoLog(s));
      gl.attachShader(p, s);
    }
    gl.linkProgram(p);
    if (!gl.getProgramParameter(p, gl.LINK_STATUS)) throw new Error(gl.getProgramInfoLog(p));
    const cache = {};
    return { p, u: (name) => (cache[name] ??= gl.getUniformLocation(p, name)) };
  }

  let dots;
  let light;
  try {
    dots = program(DOT_VS, DOT_FS);
    light = program(LIGHT_VS, LIGHT_FS);
  } catch (error) {
    console.error("radar3d:", error.message);
    canvas.remove();
    return;
  }
  const vao = gl.createVertexArray();
  gl.bindVertexArray(vao);
  gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
  gl.bufferData(gl.ARRAY_BUFFER, data, gl.STATIC_DRAW);
  [
    [0, 0],
    [1, 4],
    [2, 8],
  ].forEach(([loc, offset]) => {
    gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc, 4, gl.FLOAT, false, FLOATS * 4, offset * 4);
  });
  const empty = gl.createVertexArray();
  gl.enable(gl.BLEND);
  gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);

  /* ---------- Layout and colour ---------- */

  const view = { w: 0, h: 0, dpr: 1, cx: 0, cy: 360, scale: 800 }; // the disc rests under the headline
  const textBoxes = new Float32Array(20);
  const textDim = new Float32Array([0.35, 0.1, 0.06, 0.1, 0.2]);
  const appBox = { x: 0, y: 0, w: 0, h: 0 };
  let heroTop = 0;
  function resize() {
    const heroBox = hero.getBoundingClientRect();
    // The hero is much longer than what it shows (the window stays while the page scrolls by), so
    // the canvas ends a little below the window. Offsets, because the window may be enlarged now.
    const app = hero.querySelector(".app");
    const track = hero.querySelector("[data-track]").getBoundingClientRect();
    Object.assign(appBox, { x: (hero.clientWidth - app.offsetWidth) / 2, y: track.top - heroBox.top, w: app.offsetWidth, h: app.offsetHeight });
    canvas.style.height = `${Math.round(appBox.y + appBox.h + 260)}px`;
    view.w = canvas.clientWidth;
    view.h = canvas.clientHeight;
    view.dpr = Math.min(window.devicePixelRatio || 1, 1.75);
    canvas.width = Math.round(view.w * view.dpr);
    canvas.height = Math.round(view.h * view.dpr);
    view.cx = view.w / 2;
    view.scale = clamp(view.w * 0.6, 430, 1000);
    [".hero-in .chips", ".hero-in h1", ".hero-in .lead", ".hero-in .actions", ".phases"].forEach((selector, i) => {
      const node = hero.querySelector(selector);
      const b =
        selector === ".phases"
          ? { left: appBox.x, top: track.top + appBox.h + 26, width: node.offsetWidth, height: node.offsetHeight }
          : node.getBoundingClientRect();
      textBoxes.set(
        [b.left - heroBox.left + b.width / 2, b.top - heroBox.top + b.height / 2, b.width / 2, b.height / 2],
        i * 4,
      );
    });
    heroTop = heroBox.top + window.scrollY;
  }
  const probe = document.createElement("canvas").getContext("2d", { willReadFrequently: true });
  function colour(value) {
    probe.fillStyle = value;
    probe.fillRect(0, 0, 1, 1);
    return [...probe.getImageData(0, 0, 1, 1).data].slice(0, 3).map((n) => n / 255);
  }
  let base, hot, echo;
  function readColours() {
    const css = getComputedStyle(root);
    base = colour(css.getPropertyValue("--dot").trim());
    echo = colour(css.getPropertyValue("--echo").trim());
    hot = dark.matches ? colour("#a9f0dc") : colour("#0b6b58");
  }

  /* ---------- State ---------- */

  const now = { form: 0, pageMix: 0, broken: 0, known: 0, fields: 0, scan: -0.2, intro: 0, sweep: 3.6, time: 0 };
  const goal = { form: 0, pageMix: 0, broken: 0, known: 0, fields: 0 };
  const PACE = 0.64; // calms the radar: one turn takes about 11 seconds
  let scanning = true;
  const events = Array.from({ length: EVENTS }, () => ({ p: [0, 0, 0], angle: 0, age: -1, armed: false }));

  function toScreen([x, , z]) {
    const w = DISTANCE / (DISTANCE - z * Math.cos(TILT));
    return [view.cx + x * w * view.scale, view.cy + z * Math.sin(TILT) * w * view.scale];
  }
  function clear([x, y]) {
    const onScreen = y + heroTop - window.scrollY;
    if (x < 30 || x > view.w - 30 || y < 110 || onScreen < 110 || onScreen > window.innerHeight - 40) return false;
    if (x > appBox.x - 20 && x < appBox.x + appBox.w + 20 && y > appBox.y - 20 && y < appBox.y + appBox.h + 20) return false;
    for (let i = 0; i < textDim.length; i += 1) {
      const [bx, by, hw, hh] = textBoxes.subarray(i * 4, i * 4 + 4);
      if (Math.abs(x - bx) < hw + 24 && Math.abs(y - by) < hh + 24) return false;
    }
    return true;
  }
  /** Put `count` changes ahead of the sweep, where the visitor can see them; they flare when it gets there. */
  function arm(count) {
    let placed = 0;
    for (let tries = 0; tries < 900 && placed < count; tries += 1) {
      const angle = now.sweep + 0.6 + Math.random() * 2.4;
      const r = 0.3 + Math.random() * 0.6;
      const p = [r * Math.cos(angle), 0, r * Math.sin(angle)];
      if (!clear(toScreen(p)) && tries < 700) continue;
      if (events.slice(0, placed).some((e) => Math.hypot(e.p[0] - p[0], e.p[2] - p[2]) < 0.3)) continue;
      Object.assign(events[placed], { p, angle, age: -1, armed: true });
      placed += 1;
    }
  }

  /* The demo tells the story; the radar acts it out. These are the steps of its three phases. */
  const STEPS = [
    ["agent", "tool", "code", "tool", "approve", "ok"],
    ["check", "check", "check", "change", "brief"],
    ["warn", "agent", "diff", "tool", "ok"],
  ];
  function act(phase, step) {
    if (phase === 0) {
      if (step === 0) {
        Object.assign(goal, { form: 0, pageMix: 0, broken: 0, known: 0, fields: 0 });
        now.pageMix = now.form > 0.95 ? 0 : now.pageMix;
        now.scan = -0.25;
      }
      scanning = step < 3;
      if (step >= 2) goal.fields = 1;
      if (step >= 3) goal.known = 1;
    } else if (phase === 1) {
      goal.form = 1;
      if (step === 2) arm(3);
    } else {
      if (step === 0) {
        Object.assign(goal, { form: 0, known: 1, fields: 0, broken: 1 });
        now.pageMix = 0;
        goal.pageMix = 0;
        scanning = false;
      }
      if (step === 3) Object.assign(goal, { pageMix: 1, broken: 0, known: 0 });
      if (step === 4) {
        scanning = true;
        now.scan = -0.15;
        goal.fields = 1;
      }
    }
  }
  const inner = { phase: 0, t: 0, step: -1, heard: -1e9 };
  document.addEventListener("farenai:step", ({ detail }) => {
    inner.heard = performance.now();
    inner.phase = detail.phase;
    inner.step = detail.step;
    inner.t = 350 + detail.step * 1250;
    act(detail.phase, detail.step);
  });
  /** The demo only plays while it is on screen; until then the radar keeps the same rhythm by itself. */
  function selfPlay(dt) {
    if (performance.now() - inner.heard < 6000) return;
    inner.t += dt * 1000;
    const steps = STEPS[inner.phase].length;
    const step = Math.floor((inner.t - 350) / 1250);
    if (step > inner.step && step < steps) {
      inner.step = step;
      act(inner.phase, step);
    }
    if (inner.t > 350 + steps * 1250 + 3400) {
      inner.phase = (inner.phase + 1) % 3;
      inner.t = 0;
      inner.step = -1;
    }
  }

  const toward = (key, rate, dt) => {
    const gap = goal[key] - now[key];
    now[key] += Math.sign(gap) * Math.min(Math.abs(gap), rate * dt);
  };
  function advance(dt) {
    const calm = dt * PACE;
    now.time += calm;
    const before = now.sweep;
    now.sweep += (calm / 7) * TAU;
    now.intro = Math.min(1, now.intro + dt / 1.7);
    toward("form", goal.form ? 0.55 : 0.95, dt);
    toward("pageMix", 0.6, dt);
    toward("broken", 0.9, dt);
    toward("known", 0.9, dt);
    toward("fields", 1.2, dt);
    if (scanning) {
      now.scan += dt * 0.42;
      if (now.scan > 1.5) now.scan = -0.2;
    } else now.scan = Math.min(3, now.scan + dt * 0.8);
    for (const e of events) {
      if (e.armed) {
        if (before <= e.angle && now.sweep > e.angle) Object.assign(e, { armed: false, age: 0 });
      } else if (e.age >= 0) {
        e.age += calm;
        if (e.age > 8) e.age = -1;
      }
    }
    selfPlay(dt);
  }

  function draw() {
    const discAmount = clamp((now.form - 0.55) / 0.45) * now.intro;
    const ev = new Float32Array(events.flatMap((e) => [...e.p, e.armed ? -1 : e.age]));
    gl.viewport(0, 0, canvas.width, canvas.height);
    gl.clearColor(0, 0, 0, 0);
    gl.clear(gl.COLOR_BUFFER_BIT);
    for (const prog of [light, dots]) {
      gl.useProgram(prog.p);
      gl.uniform2f(prog.u("uView"), view.w, view.h);
      gl.uniform3f(prog.u("uCentre"), view.cx, view.cy, view.scale);
      gl.uniform1f(prog.u("uDpr"), view.dpr);
      gl.uniform4fv(prog.u("uText[0]"), textBoxes);
      gl.uniform1fv(prog.u("uTextDim[0]"), textDim);
      gl.uniform1f(prog.u("uTime"), now.time);
      gl.uniform1f(prog.u("uSweep"), now.sweep % TAU);
      gl.uniform4fv(prog.u("uEv[0]"), ev);
      gl.uniform3fv(prog.u("uHot"), hot);
      gl.uniform3fv(prog.u("uEcho"), echo);
      gl.uniform1f(prog.u("uLight"), dark.matches ? 0 : 1);
    }
    if (discAmount > 0) {
      gl.useProgram(light.p);
      gl.bindVertexArray(empty);
      gl.uniform1f(light.u("uAmount"), discAmount * (dark.matches ? 0.85 : 0.75));
      for (const sheet of [0, 1]) {
        gl.uniform1f(light.u("uSheet"), sheet);
        gl.drawArrays(gl.TRIANGLE_STRIP, 0, 4);
      }
    }
    gl.useProgram(dots.p);
    gl.bindVertexArray(vao);
    gl.uniform1f(dots.u("uForm"), now.form);
    gl.uniform1f(dots.u("uPageMix"), now.pageMix);
    gl.uniform1f(dots.u("uBreak"), now.broken * now.broken * (3 - 2 * now.broken));
    gl.uniform1f(dots.u("uScan"), now.scan);
    gl.uniform1f(dots.u("uKnown"), now.known);
    gl.uniform1f(dots.u("uFields"), now.fields);
    gl.uniform1f(dots.u("uIntro"), now.intro);
    gl.uniform1f(dots.u("uCalm"), dark.matches ? 0.85 : 0.9);
    gl.uniform2f(dots.u("uLean"), Math.cos(LEAN), Math.sin(LEAN));
    gl.uniform3fv(dots.u("uBase"), base);
    gl.drawArrays(gl.POINTS, 0, TOTAL);
  }

  /* ---------- Loop ---------- */

  let visible = true;
  let lost = false;
  let frame = 0;
  let last = 0;
  const moving = () =>
    !lost && visible && !document.hidden && !reduceMotion.matches && !root.classList.contains("paused");
  function tick(t) {
    frame = 0;
    if (!moving()) return;
    const dt = Math.min(t - last, 60) / 1000;
    last = t;
    advance(dt);
    draw();
    frame = requestAnimationFrame(tick);
  }
  function sync() {
    if (moving() && !frame) {
      last = performance.now();
      frame = requestAnimationFrame(tick);
    }
  }
  function still() {
    // Reduced motion: one calm frame, everything in place.
    now.intro = 1;
    now.form = goal.form = 1;
    draw();
  }

  root.classList.add("radar-3d"); // shows the canvas, hides the flat radar
  const refresh = () => {
    if (lost) return;
    resize();
    if (reduceMotion.matches) still();
    else draw();
  };
  readColours();
  refresh();
  sync();
  canvas.addEventListener("webglcontextlost", () => {
    lost = true;
    root.classList.remove("radar-3d"); // the still scope takes over
  });
  new ResizeObserver(refresh).observe(hero);
  document.fonts?.ready.then(refresh);
  new IntersectionObserver((entries) => {
    visible = entries.some((entry) => entry.isIntersecting);
    sync();
  }).observe(canvas);
  dark.addEventListener("change", () => {
    readColours();
    refresh();
  });
  document.addEventListener("visibilitychange", sync);
  reduceMotion.addEventListener("change", () => (reduceMotion.matches ? still() : sync()));
  new MutationObserver(sync).observe(root, { attributes: true, attributeFilter: ["class"] });
})();
