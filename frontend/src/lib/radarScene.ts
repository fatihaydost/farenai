/**
 * The radar: a tilted halftone disc seen from above.
 *
 * Each record is a point on the disc. With bands the distance from the centre is the record's age:
 * every band ends in a ring that carries its name, like the height lines of a map. Records that changed in the latest check lift the ground
 * under them and carry a pole with the old and new value. The dots are drawn with WebGL2; records,
 * poles and the sweep share the same projection on a 2D canvas above it.
 *
 * Purely visual: the host is `aria-hidden`, and everything shown here is also in the page as text.
 */

import {
  boxesOverlap,
  layoutLabels,
  pickReadable,
  type Box,
  type LabelItem,
  type LabelLayout,
  type LabelPlacement,
  type Point,
} from "./radarLayout";
import { isListBeside, paneArea } from "./mapLink";
import { createOrbit } from "./orbit";
import type { RadarMark } from "./radarMarks";

export interface RadarSceneText {
  readonly changed: string;
  readonly added: string;
  readonly removed: string;
}

/** Neighbouring marks that share a ring; the marks come in band order. */
export interface RadarBand {
  readonly label: string;
  readonly count: number;
}

export interface RadarScene {
  setMarks(marks: readonly RadarMark[], text: RadarSceneText, bands?: readonly RadarBand[]): void;
  setRunning(running: boolean): void;
  /** Singles out one record, for example the one under the pointer in the list. */
  setPointed(key: string | null): void;
  /** The panel came or went: the disc glides to the middle of its new room. */
  fit(): void;
  /** Back to the view the page opened with. */
  resetView(): void;
  destroy(): void;
}

export interface RadarSceneOptions {
  /** Draws the disc as a low band; points carry no labels, their names show on hover. */
  readonly strip?: boolean;
  /** Panel lying over the left part of the stage; the disc settles in the room beside it. */
  readonly pane?: HTMLElement;
  /** Called when the pointer reaches or leaves a record on the disc. */
  readonly onHover?: (key: string | null) => void;
  /** The disc was turned by hand, or is back in its resting view. */
  readonly onTurned?: (isTurned: boolean) => void;
}

interface View {
  /** Middle and size of the disc as shares of its room, so they hold at any window size. */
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

/** Beside the panel: steep enough to read the rings, low enough to keep the depth. */
const WIDE: View = {
  x: 0.5, y: 0.5, widthShare: 0.47, heightShare: 0.66, tilt: 37, distance: 2.7, turn: -11, roll: 0,
};
/** Above the list on a phone: a short, wide window. */
const NARROW: View = {
  x: 0.5, y: 0.47, widthShare: 0.5, heightShare: 0.6, tilt: 36, distance: 2.7, turn: -11, roll: 0,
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
/** Share of the disc records may use; the rim beyond it stays empty. */
const INNER = 0.12;
const OUTER = 0.88;
const MIN_BAND = 0.14;
/** With this few records every point can carry its title. */
const FEW = 9;
const RINGS = 42;
/** One calm pace, always: a sweep that speeds up asks for attention it does not need. */
const SWEEP_RATE = 0.48;
/** Changed records rise by themselves after this long; the sweep may reach them sooner. */
const RISE_AFTER_SECONDS = 1.4;
const INTRO_SECONDS = 2.6;
const INTRO_TILT = 74;
const GLIDE_SECONDS = 0.42;
/** Degrees above the horizon the disc can be turned to by hand. */
const MIN_TILT = 18;
const MAX_TILT = 82;
/** Seconds between two label layouts while the disc is being turned. */
const RELAYOUT_SECONDS = 0.09;
const STILL_SWEEP = 5.2;

/** The camera comes down once per visit, not on every source switch. */
let introPlayed = false;

const VERTEX = `#version 300 es
in vec3 a;
uniform vec2 view, centre;
uniform float size, sweep, time, dpr, reveal, dist, turn, ink;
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
  strength = min(1., (ring ? mix(.62, .88, ink) : mix(.24, .56, ink)) + .36 * tail + .20 * front + .5 * red)
    * smoothstep(r - .25, r, reveal * 1.3)
    * mix(mix(.55, .74, ink), 1.25, smoothstep(.70, 1.55, f));
  gl_PointSize = ((ring ? mix(2.3, 2.8, ink) : mix(1.75, 2.2, ink)) + 1.05 * tail + .6 * front + 1.3 * red) * f * dpr * max(.62, size / 520.);
  tone = mix(mix(base, lit, clamp(tail + front, 0., 1.)), echo, red);
}`;

function isLightHex(hex: string): boolean {
  if (!/^#[0-9a-f]{6}$/i.test(hex)) {
    return false;
  }
  const r = parseInt(hex.slice(1, 3), 16);
  const g = parseInt(hex.slice(3, 5), 16);
  const b = parseInt(hex.slice(5, 7), 16);
  return r * 0.299 + g * 0.587 + b * 0.114 > 135;
}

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
  labelW: number;
  labelH: number;
  lit: number;
  lift: number;
  top: number;
  flip: boolean;
  hidden: boolean;
  /** Shows only the value; the title appears on hover. */
  short: boolean;
  seen: boolean;
  /** Where the label is on its way to `top`, `flip` and `hidden`. */
  now: { top: number; flip: number; shown: number };
  /** Older bands step back. */
  readonly strength: number;
}

interface Ring {
  readonly r: number;
  /** Where the name sits, in degrees from the nearest point of the ring, and where it is now. */
  off: number;
  offNow: number;
  /** Half the size of the name with its margin; 0 while there is no room for it. */
  half: readonly [number, number];
  readonly label: HTMLElement;
  labelW: number;
  labelH: number;
}

/** The seat of the disc; its height follows from the tilt. */
interface Place {
  readonly cx: number;
  readonly size: number;
}

interface Palette {
  readonly bg: string;
  readonly ink: number;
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

/** Outer edge of every band: by the number of records, but never too thin to carry a name. */
function bandEdges(bands: readonly RadarBand[]): readonly number[] {
  const total = bands.reduce((sum, band) => sum + band.count, 0);
  const room = OUTER - INNER;
  const least = Math.min(MIN_BAND, room / bands.length);
  let before = 0;
  const wanted = bands.map((band) => {
    const from = Math.sqrt(before / total);
    before += band.count;
    return (Math.sqrt(before / total) - from) * room;
  });
  const thin = wanted.filter((width) => width < least).length;
  const wide = wanted.filter((width) => width >= least).reduce((sum, width) => sum + width, 0);
  const scale = wide > 0 ? (room - thin * least) / wide : 1;
  let edge = INNER;
  return wanted.map((width) => {
    edge += width < least ? least : Math.max(least, width * scale);
    return Math.min(edge, 0.94);
  });
}

function discPoints(): Float32Array {
  const points: number[] = [];
  for (let i = 2; i <= RINGS; i += 1) {
    const r = i / RINGS;
    const count = Math.round(r * 236);
    const marked = i === RINGS ? 1 : 0;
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
  { strip = false, pane, onHover, onTurned }: RadarSceneOptions = {},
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
  const tipTitle = document.createElement("strong");
  const tipValue = document.createElement("span");
  tip.append(tipTitle, tipValue);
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
  let rings: Ring[] = [];
  let signature = "";
  let pointed: Body | null = null;
  let hovered: Body | null = null;
  let from: Place = { cx: 0, size: 1 };
  let target: Place = from;
  /** 0..1 on the way from one place to the other. */
  let glide = 1;
  let sinceLayout = 0;
  let layoutIsRough = false;
  /** 0..1: how far the other records have stepped back behind the pointed one. */
  let focus = 0;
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
  let camera = -1;
  const intro = !still && !introPlayed && !strip;

  // A band behind a headline is scenery; only a disc with room around it can be turned.
  const orbit = strip
    ? null
    : createOrbit(stage, {
        radius: () => size,
        minPitch: (MIN_TILT - WIDE.tilt) * RAD,
        maxPitch: (MAX_TILT - WIDE.tilt) * RAD,
        isCalm: () => still,
        onStart: () => hover(null),
        onChange: () => {
          if (still) {
            draw(performance.now());
          }
        },
        onTurned: (isTurned) => onTurned?.(isTurned),
      });

  let palette: Palette = readPalette();

  function readPalette(): Palette {
    const styles = getComputedStyle(stage);
    // Setting fillStyle normalises any CSS colour to a hex string.
    const read = (name: string): string => {
      g.fillStyle = styles.getPropertyValue(name).trim();
      return String(g.fillStyle);
    };
    const bg = read("--stage-bg");
    return {
      bg,
      ink: isLightHex(bg) ? (strip ? 0.65 : 1) : 0,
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
      ink: at("ink"), cam: at("cam"), hills: at("hills[0]"), base: at("base"), lit: at("lit"),
      echo: at("echo"),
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
        gl.uniform1f(u.ink, palette.ink);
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
      draw(_hills, _sweep, _time, currentReveal) {
        if ((!stale && camera >= 1 && currentReveal >= 1) || pen === null) {
          return;
        }
        stale = camera < 1 || currentReveal < 1;
        pen.setTransform(dpr, 0, 0, dpr, 0, 0);
        pen.clearRect(0, 0, width, height);
        pen.fillStyle = palette.dot;
        const reach = currentReveal * 1.3;
        for (let i = 0; i < points.length; i += 3) {
          const r = points[i] ?? 0;
          if (r > reach) {
            continue;
          }
          const ring = (points[i + 2] ?? 0) > 0.5;
          const [x, y, f] = project(r, points[i + 1] ?? 0, 0);
          pen.globalAlpha = Math.min(
            1,
            (ring ? 0.62 + 0.24 * palette.ink : 0.3 + 0.25 * palette.ink) * Math.min(1.25, f),
          );
          pen.beginPath();
          pen.arc(
            x,
            y,
            (ring ? 1.15 + 0.25 * palette.ink : 0.9 + 0.2 * palette.ink) * f * (size / 520),
            0,
            TAU,
          );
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
    const areas = Array.from(
      stage.querySelectorAll<HTMLElement>("[data-stage-keep]"),
      (element): Box => {
        const box = element.getBoundingClientRect();
        return [
          box.left - origin.left - 6,
          box.top - origin.top - 4,
          box.right - origin.left + 14,
          box.bottom - origin.top + 6,
        ];
      },
    );
    return pane === undefined ? areas : [...areas, paneArea(stage, pane)];
  }

  function measureLabels(): void {
    for (const ring of rings) {
      ring.labelW = ring.label.offsetWidth;
      ring.labelH = ring.label.offsetHeight;
    }
    for (const body of bodies) {
      body.labelW = body.label?.offsetWidth ?? 0;
      body.labelH = body.label?.offsetHeight ?? 0;
    }
  }

  function resize(gliding = false): void {
    const nextW = stage.clientWidth;
    const nextH = stage.clientHeight;
    if (nextW < 40 || nextH < 40) {
      return;
    }
    measureLabels();
    const held = seat();
    width = Math.max(1, nextW);
    height = Math.max(1, nextH);
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    for (const canvas of [ground, overlay]) {
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
    }
    const narrow = !isListBeside(stage, pane) && width < NARROW_BELOW;
    view = strip ? (narrow ? STRIP_NARROW : STRIP) : narrow ? NARROW : WIDE;
    size = Math.min(width * view.widthShare, height * view.heightShare);
    sinRoll = Math.sin(view.roll * RAD);
    cosRoll = Math.cos(view.roll * RAD);
    if (strip) {
      turn = view.turn * RAD;
      setTilt(view.tilt);
      cx = 0;
      cy = height * view.y;
      const reach = bodies.map((body) => project(body.r, body.angle, 0)[0]);
      const right = Math.max(0, ...reach);
      const left = Math.min(0, ...reach);
      // The empty rim may run off the edge, a record may not.
      cx = Math.max(24 - left, Math.min(width * view.x, width - 34 - right));
      target = { cx, size };
      glide = 1;
    } else {
      target = { cx: width * view.x, size };
      glide = gliding && !still ? 0 : 1;
      from = held;
      layout();
      if (glide >= 1) {
        settleLabels();
      }
    }
    dots.resize();
    // A resized canvas is empty; without this it would flash while the pane is dragged.
    if (still || frameId !== 0) {
      draw(performance.now());
    }
  }

  /** Between two places while the panel comes or goes. */
  function seat(): Place {
    const eased = 1 - Math.pow(1 - glide, 4);
    return {
      cx: from.cx + (target.cx - from.cx) * eased,
      size: from.size + (target.size - from.size) * eased,
    };
  }

  /**
   * Points the camera and fits the disc under it. Seen from above it is taller than from the side,
   * so it steps back as far as it must and stays whole and centred from everywhere.
   */
  function aim(place: Place, settled: number): void {
    turn = view.turn * RAD + (orbit?.yaw ?? 0);
    const tilt = view.tilt + (orbit?.pitch ?? 0) / RAD;
    setTilt(tilt + (1 - settled) * (INTRO_TILT - tilt));
    cx = 0;
    cy = 0;
    size = 1;
    // The near half is drawn larger, so the edges say where the middle is.
    const far = project(1.045, -Math.PI / 2 - turn, 0)[1];
    const near = project(1.045, Math.PI / 2 - turn, 0)[1];
    size = Math.min(place.size, (height * 0.97) / (near - far));
    cx = place.cx;
    cy = height * view.y - ((far + near) / 2) * size;
  }

  /** Labels are laid out for where the disc is going, not for where it is on the way. */
  function layout(rough = false): void {
    aim(target, 1);
    placeLabels(rough);
    aim(seat(), Math.max(0, camera));
  }

  function settleLabels(): void {
    for (const body of bodies) {
      body.now = { top: body.top, flip: body.flip ? 1 : 0, shown: body.hidden ? 0 : 1 };
    }
    for (const ring of rings) {
      ring.offNow = ring.off;
    }
  }

  /** A ring's name sits on its line, on the near side, where no record is in the way. */
  function placeRings(points: readonly Point[]): readonly Box[] {
    const taken: Box[] = [];
    for (const ring of rings) {
      const w = ring.labelW / 2 + 7;
      const h = ring.labelH / 2 + 1;
      let best: { readonly cost: number; readonly box: Box; readonly off: number } | null = null;
      for (let off = 0; off <= 60; off += 4) {
        for (const side of off === 0 ? [1] : [1, -1]) {
          const [x, y] = project(ring.r, (90 + off * side) * RAD - turn, 0);
          const box: Box = [x - w, y - h, x + w, y + h];
          const cost =
            off +
            80 * points.filter(([px, py]) => boxesOverlap(box, [px - 7, py - 7, px + 7, py + 7])).length +
            (box[3] > height - 6 || box[2] > width - 8 ? 2000 : 0) +
            1000 * taken.filter((area) => boxesOverlap(box, area)).length;
          if (best === null || cost < best.cost) {
            best = { cost, box, off: off * side };
          }
        }
      }
      if (best !== null) {
        const { box, cost } = best;
        const fits = cost < 1000;
        ring.off = best.off;
        ring.half = fits ? [w, h] : [0, 0];
        ring.label.classList.toggle("is-off", !fits);
        if (fits) {
          taken.push(box);
        }
      }
    }
    return taken;
  }

  function placeLabels(rough: boolean): void {
    // The first layout may search; while the hand is on the disc every frame counts.
    const tries = rough ? 3 : layoutIsRough ? 8 : 60;
    const narrow = view === NARROW;
    // Above the list there is no room for a name the first row says anyway; a tap still tells it.
    const crowded = narrow && bodies.length >= FEW;
    for (const body of bodies) {
      body.hidden = crowded && body.mark.kind === null;
    }
    const poles = bodies.filter((body) => body.label !== null && !body.hidden);
    // On the move a label keeps the form it has; only its place changes.
    if (!rough) {
      for (const body of poles) {
        setShort(body, narrow && poles.length > 1);
      }
    }
    const quiet: Point[] = bodies
      .filter((body) => body.mark.kind === null)
      .map((body) => {
        const [x, y] = project(body.r, body.angle, settledGround(body));
        return [x, y];
      });
    const [mx, my] = project(0, 0, 0);
    quiet.push([mx, my]);
    // From above a pole has no height, so its label lies beside the point and needs that room.
    const isSteep = cosTilt < 0.5;
    const bases = poles.flatMap((body): Point[] => {
      const [x, y] = project(body.r, body.angle, settledGround(body));
      return isSteep
        ? [0, 50, 110, 170, 230].flatMap((dx): Point[] => [[x + dx, y], [x + dx, y + 36]])
        : [[x, y]];
    });
    const keep = [...keepAreas(), ...placeRings([...quiet, ...bases])];

    const arrange = (): LabelLayout =>
      layoutLabels(
        poles.map((body): LabelItem => {
          const h = settledGround(body);
          const [x, base] = project(body.r, body.angle, h);
          return {
            key: body.mark.key,
            x,
            base,
            width: body.labelW + 12,
            height: body.labelH + 8,
            topAt: (lift) => project(body.r, body.angle, h + lift)[1],
          };
        }),
        { width, height, keep, dots: quiet },
        tries,
      );
    let layout = arrange();
    // Too tight: the least important label in the way gives up its title, then the next one.
    const byWeight = [...poles].sort((a, b) => a.mark.weight - b.mark.weight);
    while (!rough && layout.clashes > 0) {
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
    // Still too tight: the least important labels step back, their poles stay.
    const ranked = [...poles].sort((a, b) => b.mark.weight - a.mark.weight);
    const shown = pickReadable(
      layout.placements,
      ranked.map((body) => body.mark.key),
    );
    const byKey = new Map<string, LabelPlacement>(
      layout.placements.map((placement) => [placement.key, placement]),
    );
    for (const body of ranked) {
      const placement = byKey.get(body.mark.key);
      if (placement === undefined) {
        continue;
      }
      body.top = placement.lift;
      body.flip = placement.flip;
      body.hidden = !shown.has(body.mark.key);
      body.label?.classList.toggle("is-flipped", placement.flip);
    }
  }

  function setShort(body: Body, short: boolean): void {
    if (body.short === short) {
      return;
    }
    body.short = short;
    body.label?.classList.toggle("is-short", short);
    body.labelW = body.label?.offsetWidth ?? 0;
    body.labelH = body.label?.offsetHeight ?? 0;
  }

  function makeLabel(mark: RadarMark, text: RadarSceneText): HTMLElement {
    const label = document.createElement("div");
    label.className = "stage-label stage-label--pole";
    if (mark.kind === null) {
      label.classList.add("is-quiet");
    }
    const title = document.createElement("span");
    title.textContent = mark.title;
    const value = document.createElement("b");
    if (mark.before !== null && mark.after !== null) {
      const old = document.createElement("s");
      old.textContent = mark.before;
      value.append(old, mark.after);
    } else {
      value.textContent =
        mark.kind === null ? mark.value : mark.kind === "new" ? text.added : mark.kind === "gone" ? text.removed : text.changed;
    }
    label.append(value, title);
    label.addEventListener("click", (event) => {
      event.stopPropagation();
      if (orbit?.wasDrag !== true) {
        onSelect(mark.key);
      }
    });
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
      introPlayed ||= intro && settled >= 1;
      if (strip) {
        setTilt(view.tilt);
      }
    }
    reveal = still ? 1 : Math.min(1, reveal + step / 1.2);
    if (!strip) {
      const turning = orbit?.step(step) ?? false;
      if (turning || glide < 1) {
        glide = Math.min(1, glide + step / GLIDE_SECONDS);
        dots.resize();
      }
      sinceLayout += step;
      if (turning && (still || sinceLayout > RELAYOUT_SECONDS)) {
        layout(true);
        sinceLayout = 0;
        layoutIsRough = true;
      } else if (!turning && layoutIsRough) {
        layout();
        layoutIsRough = false;
      }
      aim(seat(), settled);
    }

    sweep = still ? STILL_SWEEP : sweep + step * SWEEP_RATE;

    hillBodies.forEach((body, index) => {
      hills[index * 3] = body.x;
      hills[index * 3 + 1] = body.z;
      hills[index * 3 + 2] =
        body.lift * (pointed !== null && pointed !== body ? 1 - 0.5 * focus : 1);
    });
    dots.draw(hills, sweep, time, reveal);

    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, width, height);
    const goal = pointed === null ? 0 : 1;
    focus = still ? goal : focus + (goal - focus) * (1 - Math.exp(-step * 16));
    drawRings(1 - Math.exp(-step * 12));
    drawSweep();
    clearUnderLabels();
    for (const body of bodies) {
      drawBody(body, step);
    }
    if (pointed !== null) {
      drawPointed(pointed);
    }
    g.globalAlpha = 1;
  }

  function drawRings(follow: number): void {
    g.strokeStyle = fade(palette.lit, (0.34 + 0.28 * palette.ink) * reveal);
    g.lineWidth = 1 + 0.25 * palette.ink;
    for (const ring of rings) {
      const { r, half, label } = ring;
      ring.offNow = still ? ring.off : ring.offNow + (ring.off - ring.offNow) * follow;
      const [mx, my] = project(r, (90 + ring.offNow) * RAD - turn, 0);
      const [w, h] = half;
      if (w > 0) {
        label.style.transform = `translate(${mx - w + 7}px, ${my - h + 1}px)`;
      }
      g.beginPath();
      let open = false;
      for (let i = 0; i <= 180; i += 1) {
        const [x, y] = project(r, (i / 180) * TAU, 0);
        const named = Math.abs(x - mx) < w && Math.abs(y - my) < h + 2;
        if (named) {
          open = false;
        } else if (open) {
          g.lineTo(x, y);
        } else {
          g.moveTo(x, y);
          open = true;
        }
      }
      g.stroke();
    }
  }

  function drawPointed(body: Body): void {
    const [x, y, f] = project(body.r, body.angle, groundAt(body));
    const colour = body.mark.kind === null ? palette.text : palette.echo;
    g.globalAlpha = focus;
    g.fillStyle = colour;
    g.beginPath();
    g.arc(x, y, 5.5 * f, 0, TAU);
    g.fill();
    g.strokeStyle = colour;
    g.lineWidth = 1.5;
    g.beginPath();
    g.arc(x, y, (16 - 4 * focus) * f, 0, TAU);
    g.stroke();
  }

  function drawSweep(): void {
    const centre = project(0, 0, 0);
    const rim = project(1.045, sweep, 0);
    // The light stands on the sweep line and fades upward, layer by layer.
    for (let layer = 0; layer < 10; layer += 1) {
      const low = project(1.045, sweep, 0.016 * layer);
      const high = project(1.045, sweep, 0.016 * (layer + 1));
      const alpha = (0.16 + 0.1 * palette.ink) * (1 - layer / 10) ** 2 * reveal;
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
    g.strokeStyle = fade(palette.lit, (0.5 + 0.28 * palette.ink) * reveal);
    g.lineWidth = 1.4;
    g.beginPath();
    g.moveTo(centre[0], centre[1]);
    g.lineTo(rim[0], rim[1]);
    g.stroke();
    g.fillStyle = palette.text;
    g.beginPath();
    g.arc(centre[0], centre[1], 2.5 * reveal, 0, TAU);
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

    const back = pointed === null || pointed === body ? 1 : 1 - 0.62 * focus;
    const follow = still ? 1 : 1 - Math.exp(-step * 12);
    body.now.top += (body.top - body.now.top) * follow;
    body.now.flip += ((body.flip ? 1 : 0) - body.now.flip) * follow;
    body.now.shown += ((body.hidden ? 0 : 1) - body.now.shown) * follow;
    if (body.mark.kind === null) {
      const baseStrength = Math.max(body.strength, 0.42 + 0.26 * palette.ink);
      g.globalAlpha = Math.min(1, baseStrength + 0.35 * body.lit) * reveal * back;
      g.fillStyle = palette.text;
      g.beginPath();
      g.arc(x, y, (3.1 + 0.35 * palette.ink + 0.9 * body.lit) * f, 0, TAU);
      g.fill();
      if (!strip && palette.ink > 0) {
        g.strokeStyle = fade(palette.bg, 0.9 * reveal);
        g.lineWidth = 1.5 * f;
        g.stroke();
      }
      g.globalAlpha = 1;
      if (body.label !== null) {
        body.lift = still ? 1 : body.lift + (reveal - body.lift) * (1 - Math.exp(-step * 5));
        drawPole(body, h, fade(palette.text, 0.55 * reveal * back * body.now.shown), reveal * back);
      }
      return;
    }

    if (running) {
      body.seen = false;
    } else if (still || (near && time > 0.6) || sinceMarks > RISE_AFTER_SECONDS) {
      body.seen = true;
    }
    const goal = body.seen ? 1 : 0;
    body.lift = still ? goal : body.lift + (goal - body.lift) * (1 - Math.exp(-step * 4.2));
    const dim = back;
    const pulse = still ? 0.4 : (time * 0.35 + body.angle) % 1;
    ring(
      x,
      y,
      (6 + 22 * pulse) * f,
      fade(palette.echo, 0.5 * (1 - pulse) * Math.max(0, body.lift) * dim),
    );
    g.globalAlpha = dim * reveal;
    drawPole(body, h, palette.echo, dim);
    g.fillStyle = palette.echo;
    g.beginPath();
    g.ellipse(x, y, 5.5 * f, 4 * f, 0, 0, TAU);
    g.fill();
    g.globalAlpha = 1;
  }

  /** Lines stop short of a label, so nothing ever runs through its text. */
  function clearUnderLabels(): void {
    g.save();
    g.globalCompositeOperation = "destination-out";
    g.fillStyle = palette.text;
    g.shadowColor = palette.text;
    g.shadowBlur = 14 * dpr;
    for (const body of bodies) {
      if (body.label === null || body.now.shown < 0.5 || body.lift < 0.6) {
        continue;
      }
      const [x] = project(body.r, body.angle, 0);
      const top = project(body.r, body.angle, groundAt(body) + body.now.top * body.lift)[1];
      const w = body.labelW;
      g.fillRect(x - w * body.now.flip, top + 2, w, body.labelH - 6);
    }
    g.shadowBlur = 6 * dpr;
    for (const { r, offNow, half } of rings) {
      const [x, y] = project(r, (90 + offNow) * RAD - turn, 0);
      const [w, h] = half;
      if (w > 0) {
        g.fillRect(x - w + 6, y - h + 3, 2 * w - 12, 2 * h - 6);
      }
    }
    g.restore();
  }

  function drawPole(body: Body, h: number, colour: string, opacity: number): void {
    if (body.label === null) {
      return;
    }
    const [x, y] = project(body.r, body.angle, h);
    const topY = project(body.r, body.angle, h + body.now.top * body.lift)[1];
    g.strokeStyle = colour;
    g.lineWidth = 1.5;
    g.beginPath();
    g.moveTo(x, y);
    g.lineTo(x, topY);
    g.stroke();
    const left = x - body.labelW * body.now.flip;
    body.label.style.transform = `translate(${left}px, ${topY}px)`;
    // The name arrives with the last part of the pole's rise.
    const risen = Math.max(0, Math.min(1, (body.lift - 0.6) / 0.3));
    body.label.style.opacity = String(risen * body.now.shown * opacity);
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

  /** The record under the pointer; a finger needs more room than a cursor. */
  function bodyAt(event: MouseEvent, reach: number): Body | null {
    const origin = stage.getBoundingClientRect();
    const px = event.clientX - origin.left;
    const py = event.clientY - origin.top;
    let best: Body | null = null;
    let nearest = reach;
    for (const body of bodies) {
      const [x, y] = project(body.r, body.angle, groundAt(body));
      const distance = Math.hypot(x - px, y - py);
      if (distance < nearest) {
        nearest = distance;
        best = body;
      }
    }
    return best;
  }

  function point(body: Body | null): void {
    if (body === pointed) {
      return;
    }
    if (body !== null && pointed !== null) {
      // Moving straight to the next record needs no second fade.
      focus = Math.max(focus, 0.6);
    }
    pointed = body;
    if (still) {
      draw(performance.now());
    }
  }

  function hover(body: Body | null): void {
    if (body === hovered) {
      return;
    }
    hovered = body;
    stage.classList.toggle("is-pointing", body !== null);
    // A label that is written out already says it.
    const told = body !== null && body.label !== null && !body.hidden && !body.short;
    tip.classList.toggle("is-on", body !== null && !told);
    if (body !== null && !told) {
      const { mark } = body;
      tipTitle.textContent = mark.title;
      tipValue.textContent =
        mark.before !== null && mark.after !== null ? `${mark.before} → ${mark.after}` : mark.value;
      const [x, y, f] = project(body.r, body.angle, groundAt(body));
      const gap = 16 * f;
      const w = tip.offsetWidth;
      const h = tip.offsetHeight;
      const onRight = x + gap + w <= width - 12;
      const beside = onRight || x - gap - w >= 12;
      const left = beside
        ? onRight ? x + gap : x - gap - w
        : Math.max(12, Math.min(width - w - 12, x - w / 2));
      // Without room on either side it stands above the point, so it never covers it.
      const wanted = beside ? y - h / 2 : y - gap - h >= 12 ? y - gap - h : y + gap;
      const top = beside ? Math.max(12, Math.min(height - h - 12, wanted)) : wanted;
      tip.style.transform = `translate(${left}px, ${top}px)`;
    }
    point(body);
    onHover?.(body?.mark.key ?? null);
  }

  const handlePointer = (event: PointerEvent): void => {
    // A name beside a point that runs away would only flicker.
    if (event.pointerType !== "touch" && orbit?.isMoving !== true) {
      hover(bodyAt(event, 16));
    }
  };
  const handleLeave = (event: PointerEvent): void => {
    if (event.pointerType !== "touch") {
      hover(null);
    }
  };
  /** A click goes to the record; a tap first says what the point is. */
  const handleClick = (event: MouseEvent): void => {
    if (orbit?.wasDrag === true) {
      return;
    }
    const touch = event instanceof PointerEvent && event.pointerType === "touch";
    const body = bodyAt(event, touch ? 26 : 16);
    if (touch) {
      hover(body);
    } else if (body !== null) {
      onSelect(body.mark.key);
    }
  };
  const handleDouble = (event: MouseEvent): void => {
    if (bodyAt(event, 16) === null) {
      orbit?.reset();
    }
  };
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
  stage.addEventListener("click", handleClick);
  stage.addEventListener("dblclick", handleDouble);
  scheme.addEventListener("change", handleScheme);
  motion.addEventListener("change", handleMotion);
  const themeObserver = new MutationObserver(handleScheme);
  themeObserver.observe(document.documentElement, {
    attributes: true,
    attributeFilter: ["data-theme"],
  });
  let resizeTimer: number | null = null;
  const scheduleSettledResize = (gliding: boolean): void => {
    if (resizeTimer !== null) {
      window.clearTimeout(resizeTimer);
    }
    resizeTimer = window.setTimeout(() => {
      resizeTimer = null;
      if (!destroyed) {
        resize(gliding);
      }
    }, 55);
  };
  const sizes = new ResizeObserver(() => {
    const nextW = stage.clientWidth;
    const nextH = stage.clientHeight;
    if (nextW < 40 || nextH < 40) {
      return;
    }
    if (width <= 1 || stage.closest("[data-dragging]") !== null) {
      if (resizeTimer !== null) {
        window.clearTimeout(resizeTimer);
        resizeTimer = null;
      }
      resize();
      return;
    }
    scheduleSettledResize(true);
  });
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
    setMarks(marks, text, bands = []) {
      const nextSignature = JSON.stringify([marks, text, bands]);
      if (nextSignature === signature) {
        return;
      }
      signature = nextSignature;
      labels.replaceChildren();
      hover(null);
      point(null);
      const edges = bands.length > 0 ? bandEdges(bands) : [];
      rings = bands.map((band, index) => {
        const label = document.createElement("span");
        label.className = "stage-ring";
        label.textContent = band.label;
        labels.append(label);
        return { r: edges[index] ?? OUTER, label, labelW: 0, labelH: 0, off: 0, offNow: 0, half: [0, 0] };
      });
      const places = bands.flatMap((band, index) =>
        Array.from({ length: band.count }, (_, i) => {
          // Clear of both lines, evenly spread over the area between them.
          const from = (index === 0 ? 0.06 : (edges[index - 1] ?? 0)) + 0.03;
          const to = (edges[index] ?? OUTER) - 0.03;
          return {
            r: Math.sqrt(from * from + (to * to - from * from) * ((i + 0.5) / band.count)),
            strength: Math.max(0.42, 1 - index * 0.2),
          };
        }),
      );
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
        const place = places[index];
        const r = place?.r ?? 0.15 + 0.67 * Math.sqrt((index + 0.5) / marks.length);
        // The near half of a band is cut off by its edge, so points keep to the far half.
        const angle = strip
          ? Math.PI * (1.02 + 0.98 * ((index * 0.618034 + 0.2) % 1))
          : wrap(index * GOLDEN_ANGLE + 0.9);
        // The newest record is always named, so the picture says something before it is touched.
        // While nothing changed the newest record is named, and a short list names all of them.
        const quietName = marks.length < FEW || (index === 0 && place !== undefined && labelled.size === 0);
        const wantsLabel = mark.kind === null ? !strip && quietName : labelled.has(mark.key);
        return {
          mark,
          r,
          angle,
          x: r * Math.cos(angle),
          z: r * Math.sin(angle),
          label: wantsLabel ? makeLabel(mark, text) : null,
          labelW: 0,
          labelH: 0,
          lit: 0,
          lift: 0,
          top: 0.14,
          flip: false,
          hidden: false,
          short: false,
          seen: false,
          now: { top: 0.14, flip: 0, shown: 1 },
          strength: place?.strength ?? 0.85,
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
    setPointed(key) {
      point(key === null ? null : (bodies.find((body) => body.mark.key === key) ?? null));
    },
    resetView() {
      orbit?.reset();
    },
    fit() {
      hover(null);
      scheduleSettledResize(true);
      schedule();
    },
    destroy() {
      destroyed = true;
      cancelAnimationFrame(frameId);
      if (resizeTimer !== null) {
        window.clearTimeout(resizeTimer);
        resizeTimer = null;
      }
      sizes.disconnect();
      sight.disconnect();
      stage.removeEventListener("pointermove", handlePointer);
      stage.removeEventListener("pointerleave", handleLeave);
      stage.removeEventListener("click", handleClick);
      stage.removeEventListener("dblclick", handleDouble);
      orbit?.destroy();
      scheme.removeEventListener("change", handleScheme);
      motion.removeEventListener("change", handleMotion);
      themeObserver.disconnect();
      ground.removeEventListener("webglcontextlost", handleContextLost);
      dots.destroy();
      host.replaceChildren();
    },
  };
}
