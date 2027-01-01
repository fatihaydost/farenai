/**
 * The group stage: a dome over the sources, where the source page is a disc on the ground.
 *
 * Every source is a star on the dome. A beam turns under it and wakes the stars it passes; one
 * that found something glows and lifts the dome around it. Only those are named, so three and
 * forty sources look equally calm. The dome is drawn with WebGL2, stars and names on a 2D canvas.
 *
 * Purely visual: the host is `aria-hidden`, and the same sources are listed below as buttons.
 */

import { placeOnDome, type DomePlace, type GroupNode } from "./groupNodes";
import { isListBeside, paneArea } from "./mapLink";
import { createOrbit } from "./orbit";
import { boxesOverlap, type Box } from "./radarLayout";

export interface GroupScene {
  setNodes(nodes: readonly GroupNode[]): void;
  setRunning(running: boolean): void;
  /** Singles out one source, for example the one under the pointer in the list. */
  setPointed(key: string | null): void;
  /** The panel came or went: the dome glides to the middle of its new room. */
  fit(): void;
  /** Back to the view the page opened with. */
  resetView(): void;
  destroy(): void;
}

export interface GroupSceneOptions {
  /** Panel lying over the left part of the stage; the dome settles in the room beside it. */
  readonly pane?: HTMLElement;
  /** Called when the pointer reaches or leaves a source on the dome. */
  readonly onHover?: (key: string | null) => void;
  /** The dome was turned by hand, or is back in its resting view. */
  readonly onTurned?: (isTurned: boolean) => void;
}

interface Star extends DomePlace {
  readonly node: GroupNode;
  readonly label: HTMLElement;
  labelW: number;
  labelH: number;
  /** Label offset from the star; `null` while its name is not written. */
  offset: readonly [number, number] | null;
  /** Where the name is on its way there, and how much of it shows. */
  at: readonly [number, number];
  shown: number;
  lit: number;
  glow: number;
}

type Screen = readonly [x: number, y: number, f: number];

const TAU = Math.PI * 2;
const TILT = 0.24;
const DISTANCE = 3.6;
const SWAY = 0.09;
const SWEEP_RATE = 0.55;
const MAX_GLOWS = 12;
const GLOW_WIDTH = 0.018;
const GLOW_HEIGHT = 0.055;
const NARROW_BELOW = 760;
const GLIDE_SECONDS = 0.42;
/** How far the dome can be tipped by hand, in radians from its resting tilt; beyond it reads as a ball. */
const MIN_PITCH = -0.12;
const MAX_PITCH = 0.5;
/** Seconds between two label layouts while the dome is being turned. */
const RELAYOUT_SECONDS = 0.09;
/** With this few sources every name is written, news or not. */
const NAME_ALL_UP_TO = 6;

const VERTEX = `#version 300 es
in vec4 a;
uniform vec2 view, centre, cam;
uniform float size, sweep, sway, time, dpr, reveal, ink;
uniform vec4 glows[${MAX_GLOWS}];
uniform vec3 base, lit, fresh, troubled;
out float strength;
out vec3 tone;
void main() {
  float e = a.x * reveal, az = a.y + sway;
  vec3 p = vec3(cos(e) * cos(az), sin(e), cos(e) * sin(az)) * a.w;
  vec3 still = vec3(cos(e) * cos(a.y), sin(e), cos(e) * sin(a.y));
  bool ground = a.z > 1.5;
  float warm = 0., worry = 0.;
  if (!ground) {
    for (int i = 0; i < ${MAX_GLOWS}; i++) {
      float w = exp(-(1. - dot(still, glows[i].xyz)) / ${GLOW_WIDTH}) * min(1., abs(glows[i].w));
      if (glows[i].w > 0.) warm += w; else worry += w;
    }
  }
  float sum = min(1., warm + worry);
  p *= 1. + ${GLOW_HEIGHT} * sum + .005 * sin(time * .7 + a.x * 6. + a.y * 2.);
  float behind = mod(sweep - az, 6.28318);
  float tail = exp(-behind * 1.5), front = exp(-behind * 9.);
  float up = p.y * cam.y - p.z * cam.x, depth = p.z * cam.y + p.y * cam.x;
  float f = ${DISTANCE.toFixed(2)} / (${DISTANCE.toFixed(2)} - depth);
  vec2 s = centre + vec2(p.x, -up) * f * size;
  gl_Position = vec4(s.x / view.x * 2. - 1., 1. - s.y / view.y * 2., 0, 1);
  float side = smoothstep(-.35, .5, depth);
  bool ring = a.z > .5;
  strength = ((ring ? mix(.5, .86, ink) : mix(.24, .58, ink)) + .45 * tail + .3 * front + .55 * sum) * mix(mix(.3, .54, ink), 1., side);
  if (ground) strength = (mix(.42, .74, ink) + .5 * tail) * (1.5 - a.w) * 1.5 * mix(mix(.55, .72, ink), 1., side);
  strength = min(1., strength) * reveal;
  gl_PointSize = ((ring ? mix(1.9, 2.45, ink) : mix(1.55, 2.05, ink)) + 1.1 * tail + 1.1 * sum) * f * dpr * max(.7, size / 420.);
  tone = mix(base, lit, clamp(tail + front, 0., 1.));
  tone = mix(mix(tone, fresh, min(1., warm)), troubled, min(1., worry));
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

/** Elevation, azimuth, kind (0 dot, 1 marked ring, 2 ground) and radius of every dot. */
function domePoints(): Float32Array {
  const points: number[] = [];
  const rows = 30;
  for (let row = 0; row < rows; row += 1) {
    const elevation = (row / rows) * (Math.PI / 2);
    const count = Math.max(5, Math.round(Math.cos(elevation) * 168));
    for (let i = 0; i < count; i += 1) {
      points.push(elevation, ((i + (row % 2) * 0.5) / count) * TAU, row % 10 === 0 ? 1 : 0, 1);
    }
  }
  for (let ring = 1; ring <= 6; ring += 1) {
    const radius = 1 + ring * 0.07;
    const count = Math.round(170 * radius);
    for (let i = 0; i < count; i += 1) {
      points.push(0, ((i + (ring % 2) * 0.5) / count) * TAU, 2, radius);
    }
  }
  return new Float32Array(points);
}

export function createGroupScene(
  stage: HTMLElement,
  host: HTMLElement,
  onOpen: (key: string) => void,
  { pane, onHover, onTurned }: GroupSceneOptions = {},
): GroupScene | null {
  if (typeof ResizeObserver === "undefined" || typeof IntersectionObserver === "undefined") {
    return null;
  }
  const overlay = document.createElement("canvas");
  const context = overlay.getContext("2d");
  if (context === null) {
    return null;
  }
  const g: CanvasRenderingContext2D = context;
  const dome = document.createElement("canvas");
  const labels = document.createElement("div");
  host.append(dome, overlay, labels);

  const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const scheme = window.matchMedia("(prefers-color-scheme: dark)");
  const points = domePoints();
  let sin = Math.sin(TILT);
  let cos = Math.cos(TILT);

  let still = motion.matches;
  let width = 1;
  let height = 1;
  let dpr = 1;
  let cx = 0;
  let cy = 0;
  let size = 1;
  let from = { cx: 0, middle: 0, size: 1 };
  let target = from;
  /** 0..1 on the way from one place to the other. */
  let glide = 1;
  let sinceLayout = 0;
  let layoutIsRough = false;
  let stars: Star[] = [];
  let hovered: Star | null = null;
  let running = false;
  let visible = true;
  let destroyed = false;
  let frameId = 0;
  let last = performance.now();
  let time = 0;
  let reveal = still ? 1 : 0;
  let sweep = 0.6;
  let sway = 0;
  let signature = "";
  /** Areas names stay out of. */
  let keep: readonly Box[] = [];
  let palette = readPalette();

  const orbit = createOrbit(stage, {
    radius: () => size,
    minPitch: MIN_PITCH,
    maxPitch: MAX_PITCH,
    isCalm: () => still,
    onStart: () => {
      hover(null);
      onHover?.(null);
    },
    onChange: () => {
      if (still) {
        draw(performance.now());
      }
    },
    onTurned: (isTurned) => onTurned?.(isTurned),
  });

  function readPalette() {
    const styles = getComputedStyle(stage);
    // Setting fillStyle normalises any CSS colour to a hex string.
    const read = (name: string): string => {
      g.fillStyle = styles.getPropertyValue(name).trim();
      return String(g.fillStyle);
    };
    const bg = read("--stage-bg");
    return {
      bg,
      ink: isLightHex(bg) ? 1 : 0,
      dot: read("--stage-dot"),
      lit: read("--stage-dot-lit"),
      fresh: read("--stage-echo"),
      troubled: read("--stage-alert"),
      quiet: read("--stage-text"),
    };
  }

  function fade(colour: string, alpha: number): string {
    const channel = Math.round(Math.max(0, Math.min(1, alpha)) * 255);
    return `${colour}${channel.toString(16).padStart(2, "0")}`;
  }

  function project(elevation: number, azimuth: number, radius: number): Screen {
    const flat = Math.cos(elevation) * radius;
    const x = flat * Math.cos(azimuth);
    const y = Math.sin(elevation) * radius;
    const z = flat * Math.sin(azimuth);
    const f = DISTANCE / (DISTANCE - (z * cos + y * sin));
    return [cx + x * f * size, cy - (y * cos - z * sin) * f * size, f];
  }

  function rise(star: Star): number {
    return star.node.state === "quiet" || running ? 0 : reveal;
  }

  function locate(star: Star, turn = sway): Screen {
    return project(star.elevation * reveal, star.azimuth + turn, 1 + GLOW_HEIGHT * rise(star));
  }

  function createDome(): (() => void) | null {
    const gl = dome.getContext("webgl2", { antialias: false, premultipliedAlpha: true });
    if (gl === null) {
      return null;
    }
    const program = gl.createProgram();
    for (const [type, source] of [
      [gl.VERTEX_SHADER, VERTEX],
      [gl.FRAGMENT_SHADER, FRAGMENT],
    ] as const) {
      const shader = gl.createShader(type);
      if (shader === null) {
        return null;
      }
      gl.shaderSource(shader, source);
      gl.compileShader(shader);
      gl.attachShader(program, shader);
    }
    gl.linkProgram(program);
    if (!gl.getProgramParameter(program, gl.LINK_STATUS)) {
      return null;
    }
    gl.useProgram(program);
    gl.bindBuffer(gl.ARRAY_BUFFER, gl.createBuffer());
    gl.bufferData(gl.ARRAY_BUFFER, points, gl.STATIC_DRAW);
    const slot = gl.getAttribLocation(program, "a");
    gl.enableVertexAttribArray(slot);
    gl.vertexAttribPointer(slot, 4, gl.FLOAT, false, 0, 0);
    gl.enable(gl.BLEND);
    gl.blendFunc(gl.ONE, gl.ONE_MINUS_SRC_ALPHA);
    const at = (name: string): WebGLUniformLocation | null => gl.getUniformLocation(program, name);
    const u = {
      view: at("view"), centre: at("centre"), cam: at("cam"), size: at("size"), sweep: at("sweep"),
      sway: at("sway"), time: at("time"), dpr: at("dpr"), reveal: at("reveal"), ink: at("ink"),
      glows: at("glows[0]"), base: at("base"), lit: at("lit"), fresh: at("fresh"),
      troubled: at("troubled"),
    };
    const channels = (hex: string): [number, number, number] => [
      parseInt(hex.slice(1, 3), 16) / 255,
      parseInt(hex.slice(3, 5), 16) / 255,
      parseInt(hex.slice(5, 7), 16) / 255,
    ];
    const glows = new Float32Array(MAX_GLOWS * 4);
    return () => {
      gl.viewport(0, 0, dome.width, dome.height);
      gl.clearColor(0, 0, 0, 0);
      gl.clear(gl.COLOR_BUFFER_BIT);
      glows.fill(0);
      stars
        .filter((star) => star.node.state !== "quiet")
        .sort((a, b) => b.node.weight - a.node.weight)
        .slice(0, MAX_GLOWS)
        .forEach((star, index) => {
          const flat = Math.cos(star.elevation);
          const strength = rise(star) * (star.node.state === "fresh" ? 1 : -1);
          glows.set(
            [
              flat * Math.cos(star.azimuth),
              Math.sin(star.elevation),
              flat * Math.sin(star.azimuth),
              strength,
            ],
            index * 4,
          );
        });
      gl.uniform2f(u.view, width, height);
      gl.uniform2f(u.centre, cx, cy);
      gl.uniform2f(u.cam, sin, cos);
      gl.uniform1f(u.size, size);
      gl.uniform1f(u.sweep, ((sweep % TAU) + TAU) % TAU);
      gl.uniform1f(u.sway, sway);
      gl.uniform1f(u.time, time);
      gl.uniform1f(u.dpr, dpr);
      gl.uniform1f(u.reveal, reveal);
      gl.uniform1f(u.ink, palette.ink);
      gl.uniform4fv(u.glows, glows);
      gl.uniform3fv(u.base, channels(palette.dot));
      gl.uniform3fv(u.lit, channels(palette.lit));
      gl.uniform3fv(u.fresh, channels(palette.fresh));
      gl.uniform3fv(u.troubled, channels(palette.troubled));
      gl.drawArrays(gl.POINTS, 0, points.length / 4);
    };
  }

  /** Without WebGL2 the front of the dome is drawn plainly, without the beam's afterglow. */
  const drawDome =
    createDome() ??
    ((): void => {
      g.fillStyle = fade(palette.dot, palette.ink > 0 ? 0.65 : 0.4);
      const dotSize = palette.ink > 0 ? 2 : 1.5;
      for (let i = 0; i < points.length; i += 8) {
        const azimuth = (points[i + 1] ?? 0) + sway;
        if (Math.sin(azimuth) > -0.1) {
          const [x, y] = project((points[i] ?? 0) * reveal, azimuth, points[i + 3] ?? 1);
          g.fillRect(x, y, dotSize, dotSize);
        }
      }
    });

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

  function resize(gliding = false): void {
    const nextW = stage.clientWidth;
    const nextH = stage.clientHeight;
    if (nextW < 40 || nextH < 40) {
      return;
    }
    const held = seat();
    width = Math.max(1, nextW);
    height = Math.max(1, nextH);
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    for (const canvas of [dome, overlay]) {
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
    }
    keep =
      pane === undefined ? keepAreas() : [...keepAreas(), paneArea(stage, pane)];
    if (!isListBeside(stage, pane) && width < NARROW_BELOW) {
      const top = Math.max(0, ...keep.filter((b) => b[1] < height / 2).map((b) => b[3]));
      const bottom = Math.min(height, ...keep.filter((b) => b[1] >= height / 2).map((b) => b[1]));
      // Centred in the room between the headline and the buttons.
      target = {
        cx: width / 2,
        middle: (top + bottom) / 2,
        size: Math.min(width * 0.4, (bottom - top - 60) / 1.35),
      };
    } else {
      target = {
        cx: width / 2,
        middle: height / 2,
        size: Math.min(width * 0.4, height * 0.52),
      };
    }
    from = held;
    glide = gliding && !still ? 0 : 1;
    for (const star of stars) {
      star.labelW = star.label.offsetWidth;
      star.labelH = star.label.offsetHeight;
    }
    layout();
    // A resized canvas is empty; without this it would flash while the pane is dragged.
    if (still || frameId !== 0) {
      draw(performance.now());
    }
  }

  /** Between two places while the panel comes or goes. */
  function seat(): typeof target {
    const eased = 1 - Math.pow(1 - glide, 4);
    return {
      cx: from.cx + (target.cx - from.cx) * eased,
      middle: from.middle + (target.middle - from.middle) * eased,
      size: from.size + (target.size - from.size) * eased,
    };
  }

  /** Points the camera; from above the dome is a full circle, so it steps back and moves up. */
  function aim(place: typeof target): void {
    const tilt = TILT + orbit.pitch;
    sin = Math.sin(tilt);
    cos = Math.cos(tilt);
    size = place.size * (1 - 0.12 * Math.max(0, Math.min(1, orbit.pitch / MAX_PITCH)));
    cx = place.cx;
    cy = place.middle + size * 0.55 * (1 - sin);
  }

  /** Names are laid out for where the dome is going, not for where it is on the way. */
  function layout(): void {
    aim(target);
    placeLabels();
    aim(seat());
  }

  function placeLabels(): void {
    const narrow = width < NARROW_BELOW;
    const heldReveal = reveal;
    reveal = 1;
    const spots = stars.map((star) => locate(star, orbit.yaw));
    reveal = heldReveal;
    const taken: Box[] = [];
    const room = narrow ? 4 : 7;
    let written = 0;
    const order = stars
      .map((star, index) => ({ star, index }))
      .sort((a, b) => b.star.node.weight - a.star.node.weight);
    for (const { star, index } of order) {
      star.offset = null;
      const wanted = star.node.state !== "quiet" || stars.length <= NAME_ALL_UP_TO;
      if (!wanted || written >= room) {
        continue;
      }
      const [x, y, f] = spots[index] ?? [0, 0, 1];
      // Behind the dome a quiet source is only a glimmer.
      if (star.node.state === "quiet" && f < 0.93) {
        continue;
      }
      const w = star.labelW;
      const h = star.labelH;
      // Names point away from the middle of the dome.
      const right = [18, -h / 2] as const;
      const left = [-w - 18, -h / 2] as const;
      const sides = x >= cx ? [right, left] : [left, right];
      let best: { cost: number; offset: readonly [number, number]; box: Box } | null = null;
      for (const [choice, [dx, dy]] of [
        ...sides,
        [-w / 2, -h - 16] as const,
        [-w / 2, 16] as const,
      ].entries()) {
        // The dome sways a little, so labels keep that much air.
        const box: Box = [x + dx - 8, y + dy - 3, x + dx + w + 8, y + dy + h + 3];
        const outside = box[0] < 0 || box[2] > width || box[3] > height;
        const cost =
          choice +
          (outside ? 1000 : 0) +
          1000 * [...keep, ...taken].filter((area) => boxesOverlap(box, area)).length +
          20 *
            spots.filter(
              ([px, py], i) =>
                i !== index && boxesOverlap(box, [px - 6, py - 6, px + 6, py + 6]),
            ).length;
        if (best === null || cost < best.cost) {
          best = { cost, offset: [dx, dy], box };
        }
      }
      if (best !== null && best.cost < 1000) {
        star.offset = best.offset;
        taken.push(best.box);
        written += 1;
      }
    }
  }

  function draw(now: number): void {
    const step = Math.max(0, Math.min(0.05, (now - last) / 1000));
    last = now;
    time += step;
    const turning = orbit.step(step);
    if (still) {
      reveal = 1;
      sweep = 1.1;
      sway = orbit.yaw;
    } else {
      reveal += (1 - reveal) * (1 - Math.exp(-step * 2.2));
      sweep += step * SWEEP_RATE;
      sway = orbit.yaw + SWAY * Math.sin(time * 0.22);
    }
    glide = Math.min(1, glide + step / GLIDE_SECONDS);
    sinceLayout += step;
    if (turning && (still || sinceLayout > RELAYOUT_SECONDS)) {
      layout();
      sinceLayout = 0;
      layoutIsRough = true;
    } else if (!turning && layoutIsRough) {
      layout();
      layoutIsRough = false;
    }
    aim(seat());
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, width, height);
    drawDome();
    drawBeam();
    clearUnderLabels();
    for (const star of stars) {
      if (star !== hovered) {
        drawStar(star, step);
      }
    }
    if (hovered !== null) {
      drawStar(hovered, step);
    }
  }

  /** The beam is an arc from the horizon to the top, with light falling off behind it. */
  function drawBeam(): void {
    const front = Math.sin(sweep) * 0.5 + 0.5;
    const baseAlpha = 0.06 + 0.08 * palette.ink;
    const frontAlpha = 0.34 + 0.1 * palette.ink;
    for (let layer = 0; layer < 9; layer += 1) {
      g.strokeStyle = fade(palette.lit, (baseAlpha + frontAlpha * front) * (1 - layer / 9) ** 2 * reveal);
      g.lineWidth = layer === 0 ? 1.6 : 3;
      g.beginPath();
      for (let i = 0; i <= 28; i += 1) {
        const [x, y] = project((i / 28) * (Math.PI / 2) * reveal, sweep - layer * 0.012, 1);
        if (i === 0) {
          g.moveTo(x, y);
        } else {
          g.lineTo(x, y);
        }
      }
      g.stroke();
    }
  }

  /** The beam stops short of a name, so it never runs through the text. */
  function clearUnderLabels(): void {
    g.save();
    g.globalCompositeOperation = "destination-out";
    g.fillStyle = palette.quiet;
    g.shadowColor = palette.quiet;
    g.shadowBlur = 14 * dpr;
    for (const star of stars) {
      if (star.shown > 0.5) {
        const [x, y] = locate(star);
        g.fillRect(
          x + star.at[0],
          y + star.at[1] + 3,
          star.labelW,
          star.labelH - 6,
        );
      }
    }
    g.restore();
  }

  function drawStar(star: Star, step: number): void {
    const behind = (((sweep - star.azimuth - sway) % TAU) + TAU) % TAU;
    star.lit = behind < 0.3 && !still ? 1 : Math.max(0, star.lit - step * 0.55);
    const near = star === hovered ? 1 : 0;
    star.glow = still ? near : star.glow + (near - star.glow) * (1 - Math.exp(-step * 9));
    const loud = star.node.state !== "quiet";
    const colour = palette[star.node.state];
    const [x, y, f] = locate(star);
    // The far side of the dome is seen through its near side.
    const depth = Math.max(0, Math.min(1, (f - 0.84) / 0.18));
    g.globalAlpha = 0.28 + 0.2 * palette.ink + (0.72 - 0.2 * palette.ink) * depth;

    if (loud && !running) {
      const pulse = still ? 0.35 : (time * 0.4 + star.azimuth) % 1;
      g.strokeStyle = fade(colour, 0.6 * (1 - pulse) * reveal);
      g.lineWidth = 1.4;
      g.beginPath();
      g.arc(x, y, (6 + 18 * pulse) * f, 0, TAU);
      g.stroke();
    }
    const halo = (loud ? 15 : 7 + 5 * star.lit + 6 * star.glow) * f;
    const light = g.createRadialGradient(x, y, 0, x, y, halo);
    light.addColorStop(0, fade(colour, (loud ? 0.5 : 0.16 + 0.34 * star.lit + 0.3 * star.glow) * reveal));
    light.addColorStop(1, fade(colour, 0));
    g.fillStyle = light;
    g.beginPath();
    g.arc(x, y, halo, 0, TAU);
    g.fill();
    const radius = ((loud ? 5 : 2.9 + 0.45 * palette.ink + 0.9 * star.lit) + 1.6 * star.glow) * f;
    g.fillStyle = fade(colour, reveal * (loud ? 1 : 0.8 + 0.2 * star.lit));
    g.beginPath();
    g.arc(x, y, radius, 0, TAU);
    g.fill();
    if (palette.ink > 0) {
      g.strokeStyle = fade(palette.bg, 0.9 * reveal);
      g.lineWidth = 1.5 * f;
      g.stroke();
    }

    const offset =
      star.offset ??
      (star === hovered
        ? ([x > width - 200 ? -star.labelW - 18 : 18, -star.labelH / 2] as const)
        : null);
    g.globalAlpha = 1;
    const follow = still ? 1 : 1 - Math.exp(-step * 12);
    if (offset !== null) {
      // An invisible name starts at its place; a visible one walks there.
      const [ax, ay] = star.shown < 0.05 ? offset : star.at;
      star.at = [ax + (offset[0] - ax) * follow, ay + (offset[1] - ay) * follow];
      star.label.style.textAlign = offset[0] < -star.labelW ? "right" : "left";
    }
    star.shown += ((offset === null ? 0 : 1) - star.shown) * follow;
    star.label.style.transform = `translate(${x + star.at[0]}px, ${y + star.at[1]}px)`;
    star.label.style.opacity = String(
      star.shown * (0.4 + 0.6 * depth) * Math.max(0, reveal * 2 - 1),
    );
  }

  function loop(now: number): void {
    frameId = 0;
    if (!destroyed) {
      draw(now);
      schedule();
    }
  }

  function schedule(): void {
    if (!still && visible && !destroyed && frameId === 0) {
      frameId = requestAnimationFrame(loop);
    }
  }

  function starAt(event: MouseEvent): Star | null {
    if (event.target instanceof Element && event.target.closest("a, button") !== null) {
      return null;
    }
    const origin = stage.getBoundingClientRect();
    const px = event.clientX - origin.left;
    const py = event.clientY - origin.top;
    let best: Star | null = null;
    let nearest = 22;
    for (const star of stars) {
      const [x, y] = locate(star);
      const { offset } = star;
      const onLabel =
        offset !== null &&
        px >= x + offset[0] &&
        px <= x + offset[0] + star.labelW &&
        py >= y + offset[1] &&
        py <= y + offset[1] + star.labelH;
      const distance = onLabel ? 1 : Math.hypot(px - x, py - y);
      if (distance < nearest) {
        nearest = distance;
        best = star;
      }
    }
    return best;
  }

  const hover = (star: Star | null): void => {
    if (star === hovered) {
      return;
    }
    hovered?.label.classList.remove("is-near");
    hovered = star;
    hovered?.label.classList.add("is-near");
    stage.classList.toggle("is-pointing", star !== null);
    if (still) {
      draw(performance.now());
    }
  };
  const handlePointer = (event: PointerEvent): void => {
    if (orbit.isMoving) {
      return;
    }
    const star = starAt(event);
    if (star !== hovered) {
      hover(star);
      onHover?.(star?.node.key ?? null);
    }
  };
  const handleLeave = (): void => {
    hover(null);
    onHover?.(null);
  };
  const handleClick = (event: MouseEvent): void => {
    if (orbit.wasDrag) {
      return;
    }
    const star = starAt(event);
    if (star !== null) {
      onOpen(star.node.key);
    }
  };
  const handleDouble = (event: MouseEvent): void => {
    if (starAt(event) === null) {
      orbit.reset();
    }
  };
  const handleScheme = (): void => {
    palette = readPalette();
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
    setNodes(nodes) {
      const nextSignature = JSON.stringify(nodes);
      if (nextSignature === signature) {
        return;
      }
      signature = nextSignature;
      hover(null);
      labels.replaceChildren();
      const places = placeOnDome(nodes.length);
      stars = nodes.map((node, index) => {
        const label = document.createElement("div");
        label.className = `node-label node-label--${node.state}`;
        const name = document.createElement("strong");
        name.textContent = node.name;
        const note = document.createElement("span");
        note.textContent = node.note;
        label.append(name, note);
        labels.append(label);
        const place = places[index] ?? { elevation: 0.5, azimuth: Math.PI / 2 };
        return { node, ...place, label, labelW: 0, labelH: 0, offset: null, at: [0, 0], shown: 0, lit: 0, glow: 0 };
      });
      resize();
      schedule();
    },
    setRunning(value) {
      running = value;
    },
    setPointed(key) {
      hover(stars.find((star) => star.node.key === key) ?? null);
    },
    resetView() {
      orbit.reset();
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
      stage.classList.remove("is-pointing");
      stage.removeEventListener("pointermove", handlePointer);
      stage.removeEventListener("pointerleave", handleLeave);
      stage.removeEventListener("click", handleClick);
      stage.removeEventListener("dblclick", handleDouble);
      orbit.destroy();
      scheme.removeEventListener("change", handleScheme);
      motion.removeEventListener("change", handleMotion);
      themeObserver.disconnect();
      dome.getContext("webgl2")?.getExtension("WEBGL_lose_context")?.loseContext();
      host.replaceChildren();
    },
  };
}
