/**
 * Quiet table rows as halftone: every letter becomes one dot at its own place, sized by how much
 * ink the letter carries. The text stays in the document and returns on hover, on keyboard focus
 * or for all rows at once. Without a canvas nothing happens and the rows stay plain text.
 */

export interface Halftone {
  /** Shows every quiet row as text. */
  setReadable(readable: boolean): void;
  /** Runs the red scan line once, turning rows into text as it passes. */
  scan(): void;
  destroy(): void;
}

interface Row {
  readonly element: HTMLElement;
  top: number;
  height: number;
  /** x, y, radius, scatter */
  letters: number[];
  shown: number;
  held: boolean;
}

const INK_FONT_PX = 24;

function approach(value: number, goal: number, step: number): number {
  return value + (goal - value) * (1 - Math.exp(-step * (goal > value ? 13 : 4.5)));
}

export function createHalftone(wrap: HTMLElement): Halftone | null {
  if (typeof ResizeObserver === "undefined") {
    return null;
  }
  const canvas = document.createElement("canvas");
  const context = canvas.getContext("2d");
  const probe = document.createElement("canvas");
  probe.width = 40;
  probe.height = 40;
  const probeContext = probe.getContext("2d", { willReadFrequently: true });
  if (context === null || probeContext === null) {
    return null;
  }
  const g: CanvasRenderingContext2D = context;
  const ink: CanvasRenderingContext2D = probeContext;
  canvas.className = "halftone";
  canvas.setAttribute("aria-hidden", "true");
  wrap.append(canvas);
  wrap.classList.add("is-halftone");

  const motion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const scheme = window.matchMedia("(prefers-color-scheme: dark)");
  const weights = new Map<string, number>();
  let width = 0;
  let height = 0;
  let dpr = 1;
  let readable = false;
  let scanY = -1;
  let frameId = 0;
  let last = 0;
  let destroyed = false;

  const rows: Row[] = Array.from(
    wrap.querySelectorAll<HTMLElement>("tr[data-quiet]"),
    (element) => ({ element, top: 0, height: 0, letters: [], shown: 0, held: false }),
  );

  function weigh(letter: string, family: string): number {
    const known = weights.get(letter);
    if (known !== undefined) {
      return known;
    }
    ink.clearRect(0, 0, 40, 40);
    ink.font = `600 ${INK_FONT_PX}px ${family}`;
    ink.textBaseline = "middle";
    ink.fillText(letter, 4, 20);
    const pixels = ink.getImageData(0, 0, 40, 40).data;
    let sum = 0;
    for (let i = 3; i < pixels.length; i += 4) {
      sum += pixels[i] ?? 0;
    }
    const weight = sum / 255;
    weights.set(letter, weight);
    return weight;
  }

  function measure(): void {
    width = wrap.scrollWidth;
    height = wrap.clientHeight;
    dpr = Math.min(window.devicePixelRatio || 1, 2);
    canvas.width = Math.max(1, Math.round(width * dpr));
    canvas.height = Math.max(1, Math.round(height * dpr));
    canvas.style.width = `${width}px`;
    canvas.style.height = `${height}px`;
    const origin = wrap.getBoundingClientRect();
    const family = getComputedStyle(wrap).fontFamily;
    const range = document.createRange();
    for (const row of rows) {
      const box = row.element.getBoundingClientRect();
      row.top = box.top - origin.top;
      row.height = box.height;
      row.letters = [];
      const walker = document.createTreeWalker(row.element, NodeFilter.SHOW_TEXT);
      for (let node = walker.nextNode(); node !== null; node = walker.nextNode()) {
        const text = node.textContent ?? "";
        for (let i = 0; i < text.length; i += 1) {
          const letter = text.charAt(i);
          if (letter.trim().length === 0) {
            continue;
          }
          range.setStart(node, i);
          range.setEnd(node, i + 1);
          const spot = range.getBoundingClientRect();
          if (spot.width === 0) {
            continue;
          }
          const radius = 0.55 + Math.sqrt(weigh(letter, family)) * 0.235;
          row.letters.push(
            (spot.left + spot.right) / 2 - origin.left + wrap.scrollLeft,
            (spot.top + spot.bottom) / 2 - origin.top,
            Math.min(3.7, Math.max(1.1, radius)),
            Math.random(),
          );
        }
      }
    }
    wake();
  }

  function draw(now: number): void {
    frameId = 0;
    if (destroyed) {
      return;
    }
    const step = Math.max(0, Math.min(0.05, (now - last) / 1000));
    last = now;
    let busy = false;
    if (scanY >= 0) {
      scanY += step * Math.max(320, height / 3.2);
      busy = true;
      if (scanY > height + 160) {
        scanY = -1;
      }
    }
    const styles = getComputedStyle(wrap);
    g.setTransform(dpr, 0, 0, dpr, 0, 0);
    g.clearRect(0, 0, width, height);
    g.fillStyle = styles.getPropertyValue("--primary").trim();
    for (const row of rows) {
      const near =
        scanY >= 0 ? Math.max(0, 1 - Math.abs(scanY - row.top - row.height / 2) / 110) : 0;
      const goal = Math.max(readable || row.held ? 1 : 0, near);
      if (motion.matches || Math.abs(goal - row.shown) < 0.004) {
        row.shown = goal;
      } else {
        row.shown = approach(row.shown, goal, step);
        busy = true;
      }
      row.element.style.setProperty("--shown", Math.max(0, (row.shown - 0.35) / 0.65).toFixed(3));
      const left = 1 - Math.min(1, row.shown * 1.25);
      if (left <= 0) {
        continue;
      }
      g.globalAlpha = 0.52 * Math.min(1, left * 1.4);
      g.beginPath();
      for (let i = 0; i < row.letters.length; i += 4) {
        const scatter = row.letters[i + 3] ?? 0;
        const drift = row.shown * 5 * scatter;
        const x = (row.letters[i] ?? 0) + Math.cos(scatter * 6.283) * drift;
        const y = (row.letters[i + 1] ?? 0) + Math.sin(scatter * 6.283) * drift;
        const radius = (row.letters[i + 2] ?? 0) * (1 + 0.35 * row.shown) * left;
        g.moveTo(x + radius, y);
        g.arc(x, y, radius, 0, Math.PI * 2);
      }
      g.fill();
    }
    if (scanY >= 0 && scanY < height) {
      g.globalAlpha = 1;
      g.fillStyle = styles.getPropertyValue("--mark").trim();
      for (let x = 2; x < width; x += 7) {
        g.beginPath();
        g.arc(x, scanY, Math.max(0.5, 1.1 + 0.9 * Math.sin(x * 0.05 + now * 0.006)), 0, Math.PI * 2);
        g.fill();
      }
    }
    g.globalAlpha = 1;
    if (busy) {
      frameId = requestAnimationFrame(draw);
    }
  }

  function wake(): void {
    if (frameId === 0 && !destroyed) {
      last = performance.now();
      frameId = requestAnimationFrame(draw);
    }
  }

  const rowOf = (target: EventTarget | null): Row | undefined => {
    const element = target instanceof Element ? target.closest("tr[data-quiet]") : null;
    return element === null ? undefined : rows.find((row) => row.element === element);
  };
  const hold = (event: Event): void => {
    const row = rowOf(event.target);
    if (row !== undefined && !row.held) {
      row.held = true;
      wake();
    }
  };
  const release = (event: PointerEvent | FocusEvent): void => {
    const row = rowOf(event.target);
    if (row !== undefined && rowOf(event.relatedTarget) !== row) {
      row.held = false;
      wake();
    }
  };
  wrap.addEventListener("pointerover", hold);
  wrap.addEventListener("pointerout", release);
  wrap.addEventListener("focusin", hold);
  wrap.addEventListener("focusout", release);
  scheme.addEventListener("change", wake);
  const sizes = new ResizeObserver(measure);
  sizes.observe(wrap);
  void document.fonts?.ready.then(() => {
    if (!destroyed) {
      measure();
    }
  });

  return {
    setReadable(value) {
      readable = value;
      wake();
    },
    scan() {
      if (!motion.matches && !readable) {
        scanY = 0;
        wake();
      }
    },
    destroy() {
      destroyed = true;
      cancelAnimationFrame(frameId);
      sizes.disconnect();
      wrap.removeEventListener("pointerover", hold);
      wrap.removeEventListener("pointerout", release);
      wrap.removeEventListener("focusin", hold);
      wrap.removeEventListener("focusout", release);
      scheme.removeEventListener("change", wake);
      wrap.classList.remove("is-halftone");
      for (const row of rows) {
        row.element.style.removeProperty("--shown");
      }
      canvas.remove();
    },
  };
}
