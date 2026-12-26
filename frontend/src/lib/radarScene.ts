/**
 * The radar stage: a tilted halftone disc seen from a low camera.
 *
 * Each record is a point on the disc. Records that changed in the latest check lift the ground
 * under them and carry a pole with the old and new value. The dots are drawn with WebGL2; records,
 * poles and the sweep share the same projection on a 2D canvas above it.
 *
 * Purely visual: the host is `aria-hidden`, and everything shown here is also in the page as text.
 */

import {
  boxesOverlap,
  layoutLabels,
  placeTitle,
  type Box,
  type LabelItem,
  type LabelLayout,
  type LabelPlacement,
  type Point,
} from "./radarLayout";
import type { RadarMark } from "./radarMarks";

export interface RadarSceneText {
  readonly changed: string;
  readonly added: string;
  readonly removed: string;
}

export interface RadarScene {
  setMarks(marks: readonly RadarMark[], text: RadarSceneText): void;
  setRunning(running: boolean): void;
  setSelected(key: string | null): void;
  destroy(): void;
}

export interface RadarSceneOptions {
  /** Draws the disc as a low band; points carry no labels, their names show on hover. */
  readonly strip?: boolean;
}

interface View {
  /** Disc centre and size as shares of the stage, so they hold at any window size. */
  readonly x: number;
  readonly y: number;
  readonly widthShare: number;
  readonly heightShare: number;
  /** Degrees above the horizon. */
  readonly tilt: number;
  readonly distance: number;
  readonly turn: number;
  readonly roll: number;
}

const WIDE: View = {
  x: 0.6, y: 0.54, widthShare: 0.47, heightShare: 0.7, tilt: 27, distance: 2.3, turn: -11, roll: 2.5,
};
const NARROW: View = {
  x: 0.5, y: 0.62, widthShare: 0.46, heightShare: 0.6, tilt: 40, distance: 2.5, turn: -11, roll: 2,
};
/** A low band behind a headline: flatter, further right, and without labels. */
const STRIP: View = {
  x: 0.72, y: 0.66, widthShare: 0.4, heightShare: 1.45, tilt: 21, distance: 2.3, turn: -11, roll: 2.5,
};
const STRIP_NARROW: View = {
  x: 0.6, y: 0.8, widthShare: 0.6, heightShare: 0.8, tilt: 24, distance: 2.5, turn: -11, roll: 2,
};
const NARROW_BELOW = 760;

const TAU = Math.PI * 2;
const RAD = Math.PI / 180;
const GOLDEN_ANGLE = 2.399963;
const HILL_HEIGHT = 0.08;
const HILL_WIDTH = 0.13;
const MAX_HILLS = 16;
const MAX_LABELS = 8;
/** With this few records every point can carry its title. */
const FEW = 9;
const RINGS = 42;
const SWEEP_RATE = 0.48;
const FAST_RATE = 1.9;
const INTRO_SECONDS = 2.6;
const INTRO_TILT = 74;
const STILL_SWEEP = 5.2;

/** The camera comes down once per visit, not on every source switch. */
let introPlayed = false;

const VERTEX = `#version 300 es
in vec3 a;
uniform vec2 view, centre;
uniform float size, sweep, time, dpr, reveal, dist, turn;
uniform vec4 cam;
uniform vec3 hills[${MAX_HILLS}];
uniform vec3 base, lit, echo;
out float strength;
out vec3 tone;
void main() {
  float r = a.x, x = r * cos(a.y), z = r * sin(a.y);
  float behind = mod(sweep - a.y, 6.28318);
  float tail = exp(-behind * .62), front = exp(-behind * 5.5);
  float red = 0., h = .012 * sin(r * 9. - time * .5) * r + .030 * front * r;
  for (int i = 0; i < ${MAX_HILLS}; i++) {
    vec2 d = vec2(x, z) - hills[i].xy;
    float w = exp(-dot(d, d) / ${(HILL_WIDTH * HILL_WIDTH).toFixed(5)});
    h += ${HILL_HEIGHT.toFixed(3)} * hills[i].z * w;
    red += hills[i].z * w;
  }
  red = min(red, 1.);
  float tx = x * cos(turn) - z * sin(turn), tz = x * sin(turn) + z * cos(turn);
  float up = h * cam.y - tz * cam.x;
  float f = dist / max(.12, dist - tz * cam.y - h * cam.x);
  vec2 s = vec2(tx * cam.w - up * cam.z, tx * cam.z + up * cam.w);
  vec2 p = centre + vec2(s.x, -s.y) * f * size;
  gl_Position = vec4(p.x / view.x * 2. - 1., 1. - p.y / view.y * 2., 0, 1);
  bool ring = a.z > .5;
  strength = min(1., (ring ? .62 : .24) + .36 * tail + .16 * front + .5 * red)
    * smoothstep(r - .25, r, reveal * 1.3)
    * mix(.55, 1.25, smoothstep(.70, 1.55, f));
  gl_PointSize = ((ring ? 2.3 : 1.75) + 1.05 * tail + .6 * front + 1.3 * red) * f * dpr * max(.62, size / 520.);
  tone = mix(mix(base, lit, clamp(tail + front, 0., 1.)), echo, red);
}`;

const FRAGMENT = `#version 300 es
precision mediump float;
in float strength;
in vec3 tone;
out vec4 colour;
void main() {
  float m = smoothstep(.5, .34, length(gl_PointCoord - .5)) * strength;
  colour = vec4(tone * m, m);
}`;

interface Body {
  readonly mark: RadarMark;
  readonly r: number;
  readonly angle: number;
  readonly x: number;
  readonly z: number;
  readonly label: HTMLElement | null;
  lit: number;
  lift: number;
  top: number;
  flip: boolean;
  hidden: boolean;
  /** Shows only the value; the title appears on hover. */
  short: boolean;
  seen: boolean;
  side: { readonly left: boolean; readonly dy: number };
}

interface Palette {
  readonly dot: string;
  readonly lit: string;
  readonly echo: string;
  readonly text: string;
}

interface Dots {
  draw(hills: Float32Array, sweep: number, time: number, reveal: number): void;
  resize(): void;
  palette(): void;
  destroy(): void;
}

function wrap(angle: number): number {
  return ((angle % TAU) + TAU) % TAU;
}

function discPoints(): Float32Array {
  const points: number[] = [];
  for (let i = 2; i <= RINGS; i += 1) {
    const r = i / RINGS;
    const count = Math.round(r * 236);
    const marked = i === RINGS || (i % 10 === 2 && i > 2) ? 1 : 0;
    for (let j = 0; j < count; j += 1) {
      points.push(r, ((j + (i % 2) * 0.5) / count) * TAU, marked);
    }
  }
  for (let j = 0; j < 120; j += 1) {
    points.push(1.045, (j / 120) * TAU, j % 10 === 0 ? 1 : 0);
  }
  return new Float32Array(points);
}

export function createRadarScene(
  stage: HTMLElement,
  host: HTMLElement,
  onSelect: (key: string) => void,
  { strip = false }: RadarSceneOptions = {},
): RadarScene | null {
  if (typeof ResizeObserver === "undefined" || typeof IntersectionObserver === "undefined") {
    return null;
  }
  const overlay = document.createElement("canvas");
  const context = overlay.getContext("2d");
  if (context === null) {
    return null;
  }
  const g: CanvasRenderingContext2D = context;
  let ground = document.createElement("canvas");
  const labels = document.createElement("div");
  const tip = document.createElement("div");
  tip.className = "stage-tip";
  host.append(ground, overlay, labels, tip);

  const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const scheme = window.matchMedia("(prefers-color-scheme: dark)");
  let still = motion.matches;

  let width = 1;
  let height = 1;
  let dpr = 1;
  let view = WIDE;
  let cx = 0;
  let cy = 0;
  let size = 1;
  let sinTilt = 0;
  let cosTilt = 1;
  let sinRoll = 0;
  let cosRoll = 1;
  let turn = 0;

  let bodies: Body[] = [];
  let hillBodies: Body[] = [];
  let signature = "";
  let selected: string | null = null;
  let running = false;
  let destroyed = false;
  let visible = true;
  let frameId = 0;

  const hills = new Float32Array(MAX_HILLS * 3);
  let time = 0;
  let sinceMarks = 0;
  let last = 0;
  let sweep = -2.2;
  let reveal = still ? 1 : 0;
  let rate = SWEEP_RATE;
  let camera = -1;
  const intro = !still && !introPlayed && !strip;

  let palette: Palette = readPalette();

  function readPalette(): Palette {
    const styles = getComputedStyle(stage);
    // Setting fillStyle normalises any CSS colour to a hex string.
    const read = (name: string): string => {
      g.fillStyle = styles.getPropertyValue(name).trim();
      return String(g.fillStyle);
    };
    return {
      dot: read("--stage-dot"),
      lit: read("--stage-dot-lit"),
      echo: read("--stage-echo"),
      text: read("--stage-text"),
    };
  }

  /** Adds an alpha channel to a normalised hex colour. */
  function fade(colour: string, alpha: number): string {
    const channel = Math.round(Math.max(0, Math.min(1, alpha)) * 255);
    return `${colour}${channel.toString(16).padStart(2, "0")}`;
  }

  function setTilt(degrees: number): void {
    sinTilt = Math.sin(degrees * RAD);
    cosTilt = Math.cos(degrees * RAD);
  }

  function project(r: number, angle: number, h: number): readonly [number, number, number] {
    const x = r * Math.cos(angle + turn);
    const z = r * Math.sin(angle + turn);
    const up = h * cosTilt - z * sinTilt;
    const f = view.distance / Math.max(0.12, view.distance - z * cosTilt - h * sinTilt);
    return [
      cx + (x * cosRoll - up * sinRoll) * f * size,
      cy - (x * sinRoll + up * cosRoll) * f * size,
      f,
    ];
  }

  /** Same ground shape as the shader, so records and poles never float or sink. */
  function groundAt(body: Body): number {
    const behind = wrap(sweep - body.angle);
    let h =
      0.012 * Math.sin(body.r * 9 - time * 0.5) * body.r +
      0.03 * Math.exp(-behind * 5.5) * body.r;
    for (let i = 0; i < MAX_HILLS; i += 1) {
      const lift = hills[i * 3 + 2] ?? 0;
      if (lift > 0) {
        const dx = body.x - (hills[i * 3] ?? 0);
        const dz = body.z - (hills[i * 3 + 1] ?? 0);
        h += HILL_HEIGHT * lift * Math.exp(-(dx * dx + dz * dz) / (HILL_WIDTH * HILL_WIDTH));
      }
    }
    return h;
  }

  function settledGround(body: Body): number {
    return hillBodies.reduce((sum, hill) => {
      const dx = body.x - hill.x;
      const dz = body.z - hill.z;
      return (
        sum + HILL_HEIGHT * Math.exp(-(dx * dx + dz * dz) / (HILL_WIDTH * HILL_WIDTH))
      );
    }, 0);
  }

  function createGlDots(canvas: HTMLCanvasElement): Dots | null {
    const gl = canvas.getContext("webgl2", { antialias: false, premultipliedAlpha: true });
    if (gl === null) {
      return null;
    }
    const compile = (type: number, source: string): WebGLShader | null => {
      const shader = gl.createShader(type);
      if (shader === null) {
        return null;
      }
      gl.shaderSource(shader, source);
      gl.compileShader(shader);
      return gl.getShaderParameter(shader, gl.COMPILE_STATUS) ? shader : null;
    };
    const vertex = compile(gl.VERTEX_SHADER, VERTEX);
    const fragment = compile(gl.FRAGMENT_SHADER, FRAGMENT);
    const program = gl.createProgram();
    if (vertex === null || fragment === null || program === null) {
      return null;
    }
    gl.attachShader(program, vertex);
    gl.attachShader(program, fragment);
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
      return null;
    }
    gl.useProgram(program);
    const points = discPoints();
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, points, gl.STATIC_DRAW);
    const slot = gl.getAttribLocation(program, "a");
    gl.enableVertexAttribArray(slot);
    gl.vertexAttribPointer(slot, 3, gl.FLOAT, false, 0, 0);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    const at = (name: string): WebGLUniformLocation | null => gl.getUniformLocation(program, name);
    const u = {
      view: at("view"), centre: at("centre"), size: at("size"), sweep: at("sweep"),
      time: at("time"), dpr: at("dpr"), reveal: at("reveal"), dist: at("dist"), turn: at("turn"),
      cam: at("cam"), hills: at("hills[0]"), base: at("base"), lit: at("lit"), echo: at("echo"),
    };
    const channels = (hex: string): [number, number, number] => [
      parseInt(hex.slice(1, 3), 16) / 255,
      parseInt(hex.slice(3, 5), 16) / 255,
      parseInt(hex.slice(5, 7), 16) / 255,
    ];
    return {
      draw(currentHills, currentSweep, currentTime, currentReveal) {
        gl.viewport(0, 0, canvas.width, canvas.height);
        gl.clearColor(0, 0, 0, 0);
        gl.clear(gl.COLOR_BUFFER_BIT);
        gl.uniform2f(u.view, width, height);
        gl.uniform2f(u.centre, cx, cy);
        gl.uniform1f(u.size, size);
        gl.uniform1f(u.sweep, wrap(currentSweep));
        gl.uniform1f(u.time, currentTime);
        gl.uniform1f(u.dpr, dpr);
        gl.uniform1f(u.reveal, currentReveal);
        gl.uniform1f(u.dist, view.distance);
        gl.uniform1f(u.turn, turn);
        gl.uniform4f(u.cam, sinTilt, cosTilt, sinRoll, cosRoll);
        gl.uniform3fv(u.hills, currentHills);
        gl.drawArrays(gl.POINTS, 0, points.length / 3);
      },
      resize() {},
      palette() {
        gl.uniform3fv(u.base, channels(palette.dot));
        gl.uniform3fv(u.lit, channels(palette.lit));
        gl.uniform3fv(u.echo, channels(palette.echo));
      },
      destroy() {
        gl.getExtension("WEBGL_lose_context")?.loseContext();
      },
    };
  }

  /** Without WebGL2 the disc is drawn once and stays still; records and poles work as usual. */
  function createStillDots(canvas: HTMLCanvasElement): Dots {
    const pen = canvas.getContext("2d");
    const points = discPoints();
    let stale = true;
    return {
      draw() {
        if (!stale || pen === null || camera < 1) {
          return;
        }
        stale = false;
        pen.setTransform(dpr, 0, 0, dpr, 0, 0);
        pen.clearRect(0, 0, width, height);
        pen.fillStyle = palette.dot;
        for (let i = 0; i < points.length; i += 3) {
          const ring = (points[i + 2] ?? 0) > 0.5;
          const [x, y, f] = project(points[i] ?? 0, points[i + 1] ?? 0, 0);
          pen.globalAlpha = Math.min(1, (ring ? 0.62 : 0.3) * Math.min(1.25, f));
          pen.beginPath();
          pen.arc(x, y, (ring ? 1.15 : 0.9) * f * (size / 520), 0, TAU);
          pen.fill();
        }
        pen.globalAlpha = 1;
      },
      resize() {
        stale = true;
      },
      palette() {
        stale = true;
      },
      destroy() {},
    };
  }

  let dots: Dots;
  {
    const accelerated = createGlDots(ground);
    if (accelerated === null) {
      // A canvas that failed to give WebGL may refuse a 2D context, so start from a clean one.
      const plain = document.createElement("canvas");
      ground.replaceWith(plain);
      ground = plain;
    }
    dots = accelerated ?? createStillDots(ground);
  }
  dots.palette();
  const handleContextLost = (event: Event): void => {
    event.preventDefault();
    const plain = document.createElement("canvas");
    ground.replaceWith(plain);
    ground = plain;
    dots = createStillDots(plain);
    resize();
  };
  ground.addEventListener("webglcontextlost", handleContextLost, { once: true });

  function keepAreas(): readonly Box[] {
    const origin = stage.getBoundingClientRect();
    return Array.from(stage.querySelectorAll<HTMLElement>("[data-stage-keep]"), (element) => {
      const box = element.getBoundingClientRect();
      return [
        box.left - origin.left - 6,
        box.top - origin.top - 4,
        box.right - origin.left + 14,
        box.bottom - origin.top + 6,
      ] as const;
    });
  }

  function resize(): void {
    width = Math.max(1, stage.clientWidth);
    height = Math.max(1, stage.clientHeight);
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    for (const canvas of [ground, overlay]) {
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
    }
    const narrow = width < NARROW_BELOW;
    view = strip ? (narrow ? STRIP_NARROW : STRIP) : narrow ? NARROW : WIDE;
    size = Math.min(width * view.widthShare, height * view.heightShare);
    turn = view.turn * RAD;
    sinRoll = Math.sin(view.roll * RAD);
    cosRoll = Math.cos(view.roll * RAD);
    // Labels are laid out for the settled camera, also while the entrance still plays.
    const [heldSin, heldCos] = [sinTilt, cosTilt];
    setTilt(view.tilt);
    cx = 0;
    cy = height * view.y;
    const reach = bodies.map((body) => project(body.r, body.angle, 0)[0]);
    const right = Math.max(0, ...reach);
    const left = Math.min(0, ...reach);
    // The empty rim may run off the edge, a record may not.
    cx = Math.max(24 - left, Math.min(width * view.x, width - 34 - right));
    placeLabels();
    if (camera >= 0 && camera < 1) {
      sinTilt = heldSin;
      cosTilt = heldCos;
    }
    dots.resize();
    if (still) {
      draw(performance.now());
    }
  }

  function placeLabels(): void {
    const narrow = width < NARROW_BELOW;
    const poles = bodies.filter((body) => body.mark.kind !== null && body.label !== null);
    for (const body of poles) {
      const f = project(body.r, body.angle, 0)[2];
      const scale = narrow ? 1 : Math.min(1.2, 0.68 + 0.32 * f);
      body.label?.style.setProperty("--k", scale.toFixed(3));
      setShort(body, narrow);
    }
    const keep = keepAreas();
    const quiet: Point[] = bodies
      .filter((body) => body.mark.kind === null)
      .map((body) => {
        const [x, y] = project(body.r, body.angle, settledGround(body));
        return [x, y];
      });
    const [mx, my] = project(0, 0, 0);
    quiet.push([mx, my]);

    const arrange = (): LabelLayout =>
      layoutLabels(
        poles.map((body): LabelItem => {
          const h = settledGround(body);
          const [x, base] = project(body.r, body.angle, h);
          return {
            key: body.mark.key,
            x,
            base,
            width: (body.label?.offsetWidth ?? 0) + 12,
            height: (body.label?.offsetHeight ?? 0) + 8,
            topAt: (lift) => project(body.r, body.angle, h + lift)[1],
          };
        }),
        { width, height, keep, dots: quiet },
      );
    let layout = arrange();
    // Too tight: the least important label in the way gives up its title, then the next one.
    const byWeight = [...poles].sort((a, b) => a.mark.weight - b.mark.weight);
    while (layout.clashes > 0) {
      const clashing = new Set(
        layout.placements.filter((item) => item.clashes).map((item) => item.key),
      );
      const next =
        byWeight.find((body) => !body.short && clashing.has(body.mark.key)) ??
        byWeight.find((body) => !body.short);
      if (next === undefined) {
        break;
      }
      setShort(next, true);
      layout = arrange();
    }
    const byKey = new Map<string, LabelPlacement>(
      layout.placements.map((placement) => [placement.key, placement]),
    );
    const taken: Box[] = [];
    // Still too tight: the least important labels step back, their poles stay.
    const ranked = [...poles].sort((a, b) => b.mark.weight - a.mark.weight);
    for (const body of ranked) {
      const placement = byKey.get(body.mark.key);
      if (placement === undefined) {
        continue;
      }
      body.top = placement.lift;
      body.flip = placement.flip;
      body.hidden = placement.clashes && taken.some((box) => boxesOverlap(box, placement.box));
      if (!body.hidden) {
        taken.push(placement.box);
      }
      body.label?.classList.toggle("is-flipped", placement.flip);
    }
    placeTitles(taken, keep, quiet);
  }

  function setShort(body: Body, short: boolean): void {
    body.short = short;
    body.label?.classList.toggle("is-short", short);
  }

  /** Titles of quiet records take the side and height that stay clear of everything else. */
  function placeTitles(taken: Box[], keep: readonly Box[], quiet: readonly Point[]): void {
    const dots: readonly Point[] = [
      ...quiet,
      ...bodies
        .filter((body) => body.mark.kind !== null)
        .map((body): Point => {
          const [x, y] = project(body.r, body.angle, settledGround(body));
          return [x, y];
        }),
    ];
    const titled = bodies
      .filter((body) => body.mark.kind === null && body.label !== null)
      .map((body) => ({ body, at: project(body.r, body.angle, 0) }))
      .sort((a, b) => b.at[1] - a.at[1]);
    for (const { body, at } of titled) {
      const placed = placeTitle(
        {
          x: at[0],
          y: at[1],
          width: body.label?.offsetWidth ?? 0,
          height: body.label?.offsetHeight ?? 0,
        },
        { width, height, keep, dots },
        taken,
      );
      if (!placed.hidden) {
        taken.push(placed.box);
      }
      body.side = { left: placed.left, dy: placed.dy };
      body.hidden = placed.hidden;
      body.label?.classList.toggle("is-flipped", placed.left);
    }
  }

  function makeLabel(mark: RadarMark, text: RadarSceneText): HTMLElement {
    const label = document.createElement("div");
    label.className = mark.kind === null ? "stage-label" : "stage-label stage-label--pole num";
    const title = document.createElement("span");
    title.textContent = mark.title;
    if (mark.kind === null) {
      const value = document.createElement("small");
      value.textContent = mark.value;
      label.append(title, value);
    } else {
      const value = document.createElement("b");
      if (mark.before !== null && mark.after !== null) {
        const old = document.createElement("s");
        old.textContent = mark.before;
        value.append(old, mark.after);
      } else {
        value.textContent =
          mark.kind === "new" ? text.added : mark.kind === "gone" ? text.removed : text.changed;
      }
      label.append(value, title);
    }
    label.addEventListener("click", () => onSelect(mark.key));
    labels.append(label);
    return label;
  }

  function draw(now: number): void {
    const step = Math.max(0, Math.min(0.05, (now - last) / 1000));
    last = now;
    time += step;
    sinceMarks += step;

    const settled = still || !intro ? 1 : 1 - Math.pow(1 - Math.min(1, time / INTRO_SECONDS), 3);
    if (settled !== camera) {
      camera = settled;
      setTilt(view.tilt + (1 - settled) * (INTRO_TILT - view.tilt));
      introPlayed ||= intro && settled >= 1;
    }
    reveal = still ? 1 : Math.min(1, reveal + step / 1.2);

    // A running check sweeps fast; a fresh result gets one quick turn, then the calm pace returns.
    const quick = running || sinceMarks < TAU / FAST_RATE + 0.4;
    rate += ((quick ? FAST_RATE : SWEEP_RATE) - rate) * (1 - Math.exp(-step * 2.4));
    sweep = still ? STILL_SWEEP : sweep + step * rate;

    hillBodies.forEach((body, index) => {
      hills[index * 3] = body.x;
      hills[index * 3 + 1] = body.z;
      hills[index * 3 + 2] =
        body.lift * (selected !== null && selected !== body.mark.key ? 0.35 : 1);
    });
    dots.draw(hills, sweep, time, reveal);

    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, width, height);
    drawSweep();
    for (const body of bodies) {
      drawBody(body, step);
    }
    g.globalAlpha = 1;
  }

  function drawSweep(): void {
    const centre = project(0, 0, 0);
    const rim = project(1.045, sweep, 0);
    // The light stands on the sweep line and fades upward, layer by layer.
    for (let layer = 0; layer < 10; layer += 1) {
      const low = project(1.045, sweep, 0.016 * layer);
      const high = project(1.045, sweep, 0.016 * (layer + 1));
      const alpha = 0.16 * (1 - layer / 10) ** 2 * reveal;
      const light = g.createLinearGradient(centre[0], centre[1], rim[0], rim[1]);
      light.addColorStop(0, fade(palette.lit, 0));
      light.addColorStop(0.75, fade(palette.lit, alpha));
      light.addColorStop(1, fade(palette.lit, alpha / 2));
      g.fillStyle = light;
      g.beginPath();
      g.moveTo(centre[0], centre[1]);
      g.lineTo(low[0], low[1]);
      g.lineTo(high[0], high[1]);
      g.fill();
    }
    g.strokeStyle = fade(palette.lit, 0.5 * reveal);
    g.lineWidth = 1.4;
    g.beginPath();
    g.moveTo(centre[0], centre[1]);
    g.lineTo(rim[0], rim[1]);
    g.stroke();
    g.fillStyle = palette.text;
    g.beginPath();
    g.arc(centre[0], centre[1], 4.5 * reveal, 0, TAU);
    g.fill();
  }

  function ring(x: number, y: number, radius: number, colour: string): void {
    g.strokeStyle = colour;
    g.lineWidth = 1.2;
    g.beginPath();
    g.ellipse(x, y, radius, radius * Math.max(0.3, sinTilt * 1.05), 0, 0, TAU);
    g.stroke();
  }

  function drawBody(body: Body, step: number): void {
    const near = wrap(sweep - body.angle) < 0.35;
    body.lit = near && !still ? 1 : Math.max(0, body.lit - step * 0.5);
    const h = groundAt(body);
    const [x, y, f] = project(body.r, body.angle, h);

    if (body.mark.kind === null) {
      g.globalAlpha = (0.8 + 0.2 * body.lit) * reveal;
      g.fillStyle = palette.text;
      g.beginPath();
      g.arc(x, y, (4 + 1.4 * body.lit) * f, 0, TAU);
      g.fill();
      g.globalAlpha = 1;
      if (body.lit > 0.02) {
        ring(x, y, (8 + 12 * (1 - body.lit)) * f, fade(palette.text, 0.5 * body.lit));
      }
      if (body.label !== null) {
        const left = body.side.left ? x - body.label.offsetWidth - 14 : x + 14;
        body.label.style.transform = `translate(${left}px, ${y + body.side.dy}px)`;
        body.label.style.opacity = body.hidden
          ? "0"
          : String((0.76 + 0.24 * body.lit) * reveal * (selected === null || selected === body.mark.key ? 1 : 0.4));
      }
      return;
    }

    if (running) {
      body.seen = false;
    } else if (still || (near && time > 0.6) || sinceMarks > TAU / FAST_RATE + 1.5) {
      body.seen = true;
    }
    const goal = body.seen ? 1 : 0;
    body.lift = still ? goal : body.lift + (goal - body.lift) * (1 - Math.exp(-step * 4.2));
    const dim = selected !== null && selected !== body.mark.key ? 0.35 : 1;
    const pulse = still ? 0.4 : (time * 0.35 + body.angle) % 1;
    ring(
      x,
      y,
      (6 + 22 * pulse) * f,
      fade(palette.echo, 0.5 * (1 - pulse) * Math.max(0, body.lift) * dim),
    );
    g.globalAlpha = dim * reveal;
    if (body.label !== null) {
      const topY = project(body.r, body.angle, h + body.top * body.lift)[1];
      g.strokeStyle = palette.echo;
      g.lineWidth = 2;
      g.beginPath();
      g.moveTo(x, y);
      g.lineTo(x, topY);
      g.stroke();
      const left = body.flip ? x - body.label.offsetWidth : x;
      body.label.style.transform = `translate(${left}px, ${topY}px)`;
      body.label.style.opacity = body.hidden || body.lift < 0.6 ? "0" : String(dim);
    }
    g.fillStyle = palette.echo;
    g.beginPath();
    g.ellipse(x, y, 5.5 * f, 4 * f, 0, 0, TAU);
    g.fill();
    g.globalAlpha = 1;
  }

  function loop(now: number): void {
    frameId = 0;
    if (destroyed) {
      return;
    }
    draw(now);
    schedule();
  }

  function schedule(): void {
    if (!still && visible && !destroyed && frameId === 0) {
      frameId = requestAnimationFrame(loop);
    }
  }

  const handlePointer = (event: PointerEvent): void => {
    const origin = stage.getBoundingClientRect();
    const px = event.clientX - origin.left;
    const py = event.clientY - origin.top;
    const over = bodies.find((body) => {
      if (body.label !== null && !body.hidden && !body.short) {
        return false;
      }
      const [x, y] = project(body.r, body.angle, groundAt(body));
      return Math.hypot(x - px, y - py) < 13;
    });
    if (over !== undefined) {
      const { mark } = over;
      const value =
        mark.before !== null && mark.after !== null ? `${mark.before} → ${mark.after}` : mark.value;
      tip.textContent = value.length > 0 ? `${mark.title}, ${value}` : mark.title;
      const [x, y] = project(over.r, over.angle, groundAt(over));
      const left = Math.max(8, Math.min(width - tip.offsetWidth - 10, x + 12));
      tip.style.transform = `translate(${left}px, ${y - 36}px)`;
    }
    tip.classList.toggle("is-on", over !== undefined);
  };
  const handleLeave = (): void => tip.classList.remove("is-on");
  const handleScheme = (): void => {
    palette = readPalette();
    dots.palette();
    if (still) {
      draw(performance.now());
    }
  };
  const handleMotion = (): void => {
    still = motion.matches;
    last = performance.now();
    draw(last);
    schedule();
  };

  stage.addEventListener("pointermove", handlePointer);
  stage.addEventListener("pointerleave", handleLeave);
  scheme.addEventListener("change", handleScheme);
  motion.addEventListener("change", handleMotion);
  const sizes = new ResizeObserver(resize);
  sizes.observe(stage);
  const sight = new IntersectionObserver((entries) => {
    visible = entries.at(-1)?.isIntersecting ?? true;
    last = performance.now();
    schedule();
  });
  sight.observe(stage);
  // Label widths depend on the web fonts.
  void document.fonts?.ready.then(() => {
    if (!destroyed) {
      resize();
    }
  });

  return {
    setMarks(marks, text) {
      const nextSignature = JSON.stringify([marks, text]);
      if (nextSignature === signature) {
        return;
      }
      signature = nextSignature;
      labels.replaceChildren();
      // When the whole list is new, a pole on every record would say nothing; colour is enough.
      const allNew = marks.length >= FEW && marks.every((mark) => mark.kind === "new");
      const bare = strip || allNew;
      const labelled = new Set(
        (bare ? [] : marks)
          .filter((mark) => mark.kind !== null)
          .sort((a, b) => b.weight - a.weight)
          .slice(0, MAX_LABELS)
          .map((mark) => mark.key),
      );
      bodies = marks.map((mark, index) => {
        const r = 0.15 + 0.67 * Math.sqrt((index + 0.5) / marks.length);
        // The near half of a band is cut off by its edge, so points keep to the far half.
        const angle = strip
          ? Math.PI * (1.02 + 0.98 * ((index * 0.618034 + 0.2) % 1))
          : wrap(index * GOLDEN_ANGLE + 0.9);
        const wantsLabel = mark.kind === null ? !strip && marks.length < FEW : labelled.has(mark.key);
        return {
          mark,
          r,
          angle,
          x: r * Math.cos(angle),
          z: r * Math.sin(angle),
          label: wantsLabel ? makeLabel(mark, text) : null,
          lit: 0,
          lift: 0,
          top: 0.14,
          flip: false,
          hidden: false,
          short: false,
          seen: false,
          side: { left: false, dy: -13 },
        };
      });
      hillBodies = (bare ? [] : bodies)
        .filter((body) => body.mark.kind !== null)
        .sort((a, b) => b.mark.weight - a.mark.weight)
        .slice(0, MAX_HILLS);
      hills.fill(0);
      sinceMarks = 0;
      resize();
      schedule();
    },
    setRunning(value) {
      if (running && !value) {
        sinceMarks = 0;
      }
      running = value;
    },
    setSelected(key) {
      selected = key;
      if (still) {
        draw(performance.now());
      }
    },
    destroy() {
      destroyed = true;
      cancelAnimationFrame(frameId);
      sizes.disconnect();
      sight.disconnect();
      stage.removeEventListener("pointermove", handlePointer);
      stage.removeEventListener("pointerleave", handleLeave);
      scheme.removeEventListener("change", handleScheme);
      motion.removeEventListener("change", handleMotion);
      ground.removeEventListener("webglcontextlost", handleContextLost);
      dots.destroy();
      host.replaceChildren();
    },
  };
}
