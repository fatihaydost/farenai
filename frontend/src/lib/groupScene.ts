/**
 * The group stage: a network, where the source page is a single radar.
 *
 * Every source is a small radar on an orbit around the centre. A ring of light leaves the centre
 * and wakes each source as it passes; what a source found runs back along its thread. The number
 * of orbits follows the number of sources, so three and forty both fit.
 *
 * Purely visual: the host is `aria-hidden`, and the same sources are listed below as buttons.
 */

import { layoutNodes, type GroupNode } from "./groupNodes";
import { boxesOverlap, type Box } from "./radarLayout";

export interface GroupScene {
  setNodes(nodes: readonly GroupNode[]): void;
  setRunning(running: boolean): void;
  destroy(): void;
}

interface Body {
  readonly node: GroupNode;
  x: number;
  z: number;
  scale: number;
  readonly phase: number;
  readonly label: HTMLElement;
  /** Label offset from the node's screen position; `null` while there is no room for it. */
  offset: readonly [number, number] | null;
  lift: number;
  lit: number;
  glow: number;
}

type Screen = readonly [x: number, y: number, f: number];

const TAU = Math.PI * 2;
const RAD = Math.PI / 180;
const DISTANCE = 4.2;
const NARROW_BELOW = 760;
/** Seconds between two rings of light. */
const CALM_BEAT = 6;
const FAST_BEAT = 1.5;
const RING_SPEED = 0.42;
const LIFT = 0.13;

export function createGroupScene(
  stage: HTMLElement,
  host: HTMLElement,
  onOpen: (key: string) => void,
): GroupScene | null {
  if (typeof ResizeObserver === "undefined" || typeof IntersectionObserver === "undefined") {
    return null;
  }
  const canvas = document.createElement("canvas");
  const context = canvas.getContext("2d");
  if (context === null) {
    return null;
  }
  const g: CanvasRenderingContext2D = context;
  const labels = document.createElement("div");
  host.append(canvas, labels);

  const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const scheme = window.matchMedia("(prefers-color-scheme: dark)");

  let still = motion.matches;
  let width = 1;
  let height = 1;
  let dpr = 1;
  let cx = 0;
  let cy = 0;
  let size = 1;
  let sin = 0.7;
  let cos = 0.7;
  let stretch = 1;
  let orbits: readonly number[] = [];
  let bodies: Body[] = [];
  let hovered: Body | null = null;
  let running = false;
  let visible = true;
  let destroyed = false;
  let frameId = 0;
  let last = performance.now();
  let time = 0;
  let reveal = still ? 1 : 0;
  /** Radii of the rings of light on their way out. */
  let waves: number[] = [];
  let sinceWave = CALM_BEAT;
  let signature = "";
  let palette = readPalette();

  function readPalette() {
    const styles = getComputedStyle(stage);
    // Setting fillStyle normalises any CSS colour to a hex string.
    const read = (name: string): string => {
      g.fillStyle = styles.getPropertyValue(name).trim();
      return String(g.fillStyle);
    };
    return {
      dot: read("--stage-dot"),
      lit: read("--stage-dot-lit"),
      fresh: read("--stage-echo"),
      troubled: read("--stage-alert"),
      text: read("--stage-text"),
    };
  }

  function fade(colour: string, alpha: number): string {
    const channel = Math.round(Math.max(0, Math.min(1, alpha)) * 255);
    return `${colour}${channel.toString(16).padStart(2, "0")}`;
  }

  function project(x: number, y: number, z: number): Screen {
    const f = DISTANCE / Math.max(0.4, DISTANCE - z * cos - y * sin);
    return [cx + x * stretch * f * size, cy - (y * cos - z * sin) * f * size, f];
  }

  function colourOf(body: Body): string {
    return body.node.state === "quiet" ? palette.dot : palette[body.node.state];
  }

  function bob(body: Body): number {
    const drift = still ? 0 : 0.012 * Math.sin(time * 0.8 + body.phase * TAU);
    return body.lift * LIFT + body.glow * 0.03 + drift;
  }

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
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    fit();
    placeLabels();
    if (still) {
      draw(performance.now());
    }
  }

  /** Turns and scales the network into the room between the headline and the buttons. */
  function fit(): void {
    const narrow = width < NARROW_BELOW;
    const keep = keepAreas();
    const textBottom = Math.max(0, ...keep.filter((b) => b[1] < height / 2).map((b) => b[3]));
    const buttonsTop = Math.min(height, ...keep.filter((b) => b[1] >= height / 2).map((b) => b[1]));
    const tilt = (narrow ? 62 : orbits.length > 1 ? 46 : 36) * RAD;
    sin = Math.sin(tilt);
    cos = Math.cos(tilt);
    // A wide window gets wide orbits; names are wider than high.
    stretch = narrow ? 1 : orbits.length > 1 ? 1.5 : 1.25;
    if (bodies.length === 0) {
      return;
    }
    const settle = (area: Box): void => {
      [cx, cy, size] = [0, 0, 1];
      const boxes = bodies.map((body) => spotOf(body));
      const left = Math.min(...boxes.map((box) => box[0]));
      const top = Math.min(...boxes.map((box) => box[1]));
      const right = Math.max(...boxes.map((box) => box[2]));
      const bottom = Math.max(...boxes.map((box) => box[3]));
      const scale = Math.min(
        (area[2] - area[0]) / (right - left),
        (area[3] - area[1]) / (bottom - top),
        narrow ? 260 : 400,
      );
      cx = (area[0] + area[2]) / 2 - ((left + right) / 2) * scale;
      cy = (area[1] + area[3]) / 2 - ((top + bottom) / 2) * scale;
      size = scale;
    };
    if (narrow) {
      settle([34, textBottom + 26, width - 34, buttonsTop - 46]);
      return;
    }
    // Beside the headline there is often room; only when a disc would touch it, start below it.
    const [left, right, bottom] = [width * 0.12, width - 70, height - 74];
    settle([left, height * 0.14, right, bottom]);
    if (bodies.some((body) => keep.some((area) => boxesOverlap(spotOf(body), area)))) {
      settle([left, textBottom + 14, right, bottom]);
    }
    if (bodies.some((body) => keep.some((area) => boxesOverlap(spotOf(body), area)))) {
      settle([left, textBottom + 14, right, buttonsTop - 44]);
    }
  }

  /** The screen box of a node's disc at rest. */
  function spotOf(body: Body): Box {
    const [x, y] = project(body.x, body.node.state === "quiet" ? 0 : LIFT, body.z);
    const [rx, ry] = reach(body);
    return [x - rx, y - ry, x + rx, y + ry];
  }

  /** Half width and half height of a node's disc on screen. */
  function reach(body: Body): readonly [number, number] {
    const [, , f] = project(body.x, 0, body.z);
    return [body.scale * f * size, body.scale * sin * f * size];
  }

  function placeLabels(): void {
    const keep = keepAreas();
    const spots = bodies.map(spotOf);
    const [hx, hy] = project(0, 0, 0);
    const taken: Box[] = [[hx - 16, hy - 12, hx + 16, hy + 12]];
    const rank = { troubled: 0, fresh: 1, quiet: 2 } as const;
    const order = bodies
      .map((body, index) => ({ body, index }))
      .sort((a, b) => rank[a.body.node.state] - rank[b.body.node.state]);
    for (const { body, index } of order) {
      const spot = spots[index] ?? [0, 0, 0, 0];
      const x = (spot[0] + spot[2]) / 2;
      const y = (spot[1] + spot[3]) / 2;
      const w = body.label.offsetWidth;
      const h = body.label.offsetHeight;
      const [rx, ry] = [spot[2] - x, spot[3] - y];
      let best: { cost: number; offset: readonly [number, number]; box: Box } | null = null;
      const choices = [
        [-w / 2, ry + 5],
        [-w / 2, -ry - h - 5],
        [rx + 8, -h / 2],
        [-rx - w - 8, -h / 2],
      ] as const;
      choices.forEach(([dx, dy], choice) => {
        const box: Box = [x + dx, y + dy, x + dx + w, y + dy + h];
        let cost = choice * 3;
        if (box[0] < 6 || box[2] > width - 6 || box[3] > height - 6) {
          cost += 1000;
        }
        cost += 1000 * keep.filter((area) => boxesOverlap(box, area)).length;
        cost += 1000 * taken.filter((area) => boxesOverlap(box, area)).length;
        cost += 90 * spots.filter((other, i) => i !== index && boxesOverlap(box, other)).length;
        if (best === null || cost < best.cost) {
          best = { cost, offset: [dx, dy], box };
        }
      });
      const chosen = best as { cost: number; offset: readonly [number, number]; box: Box } | null;
      // A quiet name that would cover another disc waits until its own is pointed at.
      const limit = body.node.state === "quiet" ? 90 : 1000;
      body.offset = chosen !== null && chosen.cost < limit ? chosen.offset : null;
      if (chosen !== null && body.offset !== null) {
        taken.push(chosen.box);
      }
    }
  }

  function dot(x: number, y: number, radius: number): void {
    g.beginPath();
    g.arc(x, y, radius, 0, TAU);
    g.fill();
  }

  function draw(now: number): void {
    const step = Math.max(0, Math.min(0.05, (now - last) / 1000));
    last = now;
    time += step;
    reveal = still ? 1 : Math.min(1, reveal + step / 1.4);

    const edge = (orbits.at(-1) ?? 0) + 0.5;
    if (!still) {
      sinceWave += step;
      if (sinceWave > (running ? FAST_BEAT : CALM_BEAT)) {
        sinceWave = 0;
        waves.push(0);
      }
      const speed = RING_SPEED * (running ? 1.9 : 1) * Math.max(1, edge * 0.75);
      waves = waves.map((radius) => radius + step * speed).filter((radius) => radius < edge);
    }

    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, width, height);
    drawOrbits();
    for (const radius of waves) {
      drawWave(radius, 1 - radius / edge);
    }
    for (const body of bodies) {
      const distance = Math.hypot(body.x, body.z);
      const passing = waves.some((radius) => Math.abs(radius - distance) < 0.05);
      body.lit = passing ? 1 : Math.max(0, body.lit - step * 0.7);
      const goal = body.node.state === "quiet" || running ? 0 : 1;
      body.lift = still ? goal : body.lift + (goal - body.lift) * (1 - Math.exp(-step * 3));
      const near = body === hovered ? 1 : 0;
      body.glow = still ? near : body.glow + (near - body.glow) * (1 - Math.exp(-step * 9));
      drawThread(body);
    }
    drawCentre();
    // The nearest are drawn last, over the ones behind them.
    for (const body of [...bodies].sort((a, b) => a.z - b.z)) {
      drawNode(body);
    }
  }

  function drawOrbits(): void {
    for (const orbit of orbits) {
      const count = Math.round(orbit * 110);
      g.fillStyle = fade(palette.dot, 0.34 * reveal);
      for (let i = 0; i < count; i += 1) {
        const angle = (i / count) * TAU;
        const [x, y, f] = project(orbit * Math.cos(angle), 0, orbit * Math.sin(angle));
        dot(x, y, 0.9 * f);
      }
    }
  }

  function drawWave(radius: number, strength: number): void {
    // A bright front with two fainter rows behind it.
    for (let row = 0; row < 3; row += 1) {
      const r = radius - row * 0.035;
      if (r <= 0) {
        continue;
      }
      const count = Math.round(40 + r * 130);
      g.fillStyle = fade(palette.lit, strength * (0.75 - row * 0.26));
      for (let i = 0; i < count; i += 1) {
        const angle = ((i + row * 0.5) / count) * TAU;
        const [x, y, f] = project(r * Math.cos(angle), 0.02 * strength, r * Math.sin(angle));
        dot(x, y, (1.5 - row * 0.3) * f);
      }
    }
  }

  function drawThread(body: Body): void {
    const length = Math.hypot(body.x, body.z);
    const end = 1 - body.scale / length;
    const loud = body.node.state !== "quiet";
    const colour = colourOf(body);
    const [ax, ay] = project(body.x * 0.07, 0, body.z * 0.07);
    const lift = bob(body);
    const [bx, by] = project(body.x * end, lift * end, body.z * end);
    g.strokeStyle = fade(colour, (loud ? 0.42 : 0.14) * reveal + 0.4 * body.glow);
    g.lineWidth = 1 + body.glow * 0.6;
    g.beginPath();
    g.moveTo(ax, ay);
    g.lineTo(bx, by);
    g.stroke();
    if (body.node.state === "fresh" && !still && !running) {
      const t = end * (1 - ((time * 0.3 + body.phase * 3) % 1));
      const [x, y, f] = project(body.x * t, lift * t, body.z * t);
      g.fillStyle = fade(colour, reveal);
      dot(x, y, 2.8 * f);
    }
  }

  function drawCentre(): void {
    const [x, y] = project(0, 0, 0);
    const beat = still ? 0.4 : Math.min(1, sinceWave / 1.2);
    g.strokeStyle = fade(palette.lit, 0.8 * (1 - beat) + 0.25);
    g.lineWidth = 1.5;
    for (const radius of [11, 17]) {
      g.beginPath();
      g.ellipse(x, y, radius, radius * sin, 0, 0, TAU);
      g.stroke();
    }
    g.fillStyle = palette.text;
    dot(x, y, 5 * reveal);
  }

  function drawNode(body: Body): void {
    const shown = 1 - (1 - Math.max(0, Math.min(1, reveal * 1.7 - body.phase * 0.7))) ** 3;
    if (shown <= 0) {
      body.label.style.opacity = "0";
      return;
    }
    const colour = colourOf(body);
    const loud = body.node.state !== "quiet";
    const lift = bob(body);
    const [x, y, f] = project(body.x, lift, body.z);
    const [fullX, fullY] = reach(body);
    const rx = fullX * shown * (1 + 0.08 * body.glow);
    const ry = fullY * shown * (1 + 0.08 * body.glow);

    if (lift > 0.03) {
      const [gx, gy] = project(body.x, 0, body.z);
      g.strokeStyle = fade(colour, 0.5 * shown);
      g.lineWidth = 1.4;
      g.beginPath();
      g.moveTo(gx, gy);
      g.lineTo(x, y);
      g.stroke();
    }

    // Its own small radar: a faint plate, dotted rings that thin out with size, and a sweep.
    g.fillStyle = fade(colour, (loud ? 0.13 : 0.07) + 0.1 * body.glow + 0.1 * body.lit);
    g.beginPath();
    g.ellipse(x, y, rx, ry, 0, 0, TAU);
    g.fill();
    const rings = rx > 90 ? 7 : rx > 50 ? 5 : rx > 26 ? 3 : 2;
    const sweep = still ? 5 + body.phase * 5 : time * (running ? 3.2 : 0.8) + body.phase * TAU;
    for (let ring = 1; ring <= rings; ring += 1) {
      const share = ring / rings;
      const count = Math.max(8, Math.round((TAU * rx * share) / (ring === rings ? 5.5 : 8)));
      for (let i = 0; i < count; i += 1) {
        const angle = (i / count) * TAU;
        const behind = (((sweep - angle) % TAU) + TAU) % TAU;
        const tail = Math.exp(-behind * 1.1);
        g.fillStyle = fade(
          tail > 0.35 && !loud ? palette.lit : colour,
          ((ring === rings ? 0.72 : 0.36) + 0.5 * tail + 0.3 * body.lit + 0.2 * body.glow) * shown,
        );
        dot(
          x + rx * share * Math.cos(angle),
          y + ry * share * Math.sin(angle),
          (ring === rings ? 1.15 : 0.95) * f + 0.3 * tail,
        );
      }
    }
    g.strokeStyle = fade(loud ? colour : palette.lit, 0.6 * shown);
    g.lineWidth = 1.2;
    g.beginPath();
    g.moveTo(x, y);
    g.lineTo(x + rx * Math.cos(sweep), y + ry * Math.sin(sweep));
    g.stroke();
    g.fillStyle = loud ? colour : palette.text;
    dot(x, y, (loud ? 4 : 2.6) * f * shown);

    const offset = body.offset ?? (body === hovered ? ([10, -34] as const) : null);
    if (offset !== null) {
      body.label.style.transform = `translate(${x + offset[0]}px, ${y + offset[1]}px)`;
    }
    body.label.style.opacity =
      offset === null ? "0" : String(shown * (loud || body === hovered ? 1 : 0.8));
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

  function bodyAt(event: MouseEvent): Body | null {
    if (event.target instanceof Element && event.target.closest("a, button") !== null) {
      return null;
    }
    const origin = stage.getBoundingClientRect();
    const px = event.clientX - origin.left;
    const py = event.clientY - origin.top;
    let best: Body | null = null;
    let nearest = Infinity;
    for (const body of bodies) {
      const [x, y] = project(body.x, bob(body), body.z);
      const [rx, ry] = reach(body);
      // Small discs keep a comfortable target.
      const distance = Math.hypot((px - x) / Math.max(rx, 20), (py - y) / Math.max(ry, 18));
      const offset = body.offset;
      const onLabel =
        offset !== null &&
        px >= x + offset[0] &&
        px <= x + offset[0] + body.label.offsetWidth &&
        py >= y + offset[1] &&
        py <= y + offset[1] + body.label.offsetHeight;
      const score = onLabel ? 0.5 : distance;
      if (score <= 1 && score < nearest) {
        nearest = score;
        best = body;
      }
    }
    return best;
  }

  const hover = (body: Body | null): void => {
    if (body === hovered) {
      return;
    }
    hovered?.label.classList.remove("is-near");
    hovered = body;
    hovered?.label.classList.add("is-near");
    stage.classList.toggle("is-pointing", body !== null);
    if (still) {
      draw(performance.now());
    }
  };
  const handlePointer = (event: PointerEvent): void => hover(bodyAt(event));
  const handleLeave = (): void => hover(null);
  const handleClick = (event: MouseEvent): void => {
    const body = bodyAt(event);
    if (body !== null) {
      onOpen(body.node.key);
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
    setNodes(nodes) {
      const nextSignature = JSON.stringify(nodes);
      if (nextSignature === signature) {
        return;
      }
      signature = nextSignature;
      hover(null);
      labels.replaceChildren();
      const layout = layoutNodes(nodes.length);
      orbits = layout.orbits;
      bodies = nodes.map((node, index) => {
        const label = document.createElement("div");
        label.className = `node-label node-label--${node.state}`;
        const name = document.createElement("strong");
        name.textContent = node.name;
        const note = document.createElement("span");
        note.textContent = node.note;
        label.append(name, note);
        labels.append(label);
        const place = layout.places[index] ?? { x: 0, z: 0, scale: 0.1 };
        return {
          node, ...place, label,
          phase: index / nodes.length,
          offset: null, lift: 0, lit: 0, glow: 0,
        };
      });
      labels.classList.toggle("is-crowded", nodes.length > 6);
      resize();
      schedule();
    },
    setRunning(value) {
      running = value;
    },
    destroy() {
      destroyed = true;
      cancelAnimationFrame(frameId);
      sizes.disconnect();
      sight.disconnect();
      stage.classList.remove("is-pointing");
      stage.removeEventListener("pointermove", handlePointer);
      stage.removeEventListener("pointerleave", handleLeave);
      stage.removeEventListener("click", handleClick);
      scheme.removeEventListener("change", handleScheme);
      motion.removeEventListener("change", handleMotion);
      host.replaceChildren();
    },
  };
}
