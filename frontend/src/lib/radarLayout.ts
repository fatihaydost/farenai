/**
 * Label placement for the radar stage. Pure geometry, no DOM.
 *
 * Every changed record stands on the disc as a pole with a label at its top. A pole may be raised
 * and its label may hang to either side; the search tries several placement orders and keeps the
 * calmest result: no overlaps first, short poles second.
 */

/** left, top, right, bottom */
export type Box = readonly [number, number, number, number];
export type Point = readonly [number, number];

export interface LabelItem {
  readonly key: string;
  readonly x: number;
  readonly base: number;
  readonly width: number;
  readonly height: number;
  /** Screen y of the pole's top for a lift above the ground. */
  readonly topAt: (lift: number) => number;
}

export interface LabelBounds {
  readonly width: number;
  readonly height: number;
  /** Areas labels must stay out of, such as the headline. */
  readonly keep: readonly Box[];
  /** Quiet records; covering one is allowed but avoided. */
  readonly dots: readonly Point[];
}

export interface LabelPlacement {
  readonly key: string;
  readonly lift: number;
  readonly flip: boolean;
  readonly box: Box;
  readonly pole: Box;
  readonly clashes: boolean;
}

export interface LabelLayout {
  readonly placements: readonly LabelPlacement[];
  readonly clashes: number;
}

const MIN_LIFT = 0.12;
const MAX_LIFT = 0.85;
const LIFT_STEP = 0.02;
const LABEL_CLASH = 1000;
const POLE_CLASH = 600;
const DOT_CLASH = 60;

export function boxesOverlap(a: Box, b: Box): boolean {
  return a[0] < b[2] && a[2] > b[0] && a[1] < b[3] && a[3] > b[1];
}

interface Candidate extends LabelPlacement {
  readonly cost: number;
}

function placeOne(
  item: LabelItem,
  bounds: LabelBounds,
  done: readonly Candidate[],
): Candidate {
  let best: Candidate | null = null;
  for (let lift = MIN_LIFT; lift < MAX_LIFT; lift += LIFT_STEP) {
    const top = item.topAt(lift);
    if (top < 16) {
      break;
    }
    for (const flip of [false, true]) {
      const box: Box = flip
        ? [item.x - item.width, top, item.x, top + item.height]
        : [item.x, top, item.x + item.width, top + item.height];
      if (box[0] < 8 || box[2] > bounds.width - 8) {
        continue;
      }
      if (bounds.keep.some((area) => boxesOverlap(box, area))) {
        continue;
      }
      const pole: Box = [item.x - 5, top, item.x + 5, item.base];
      let cost = lift * 40;
      let clashes = false;
      // A pole through the headline is worse than any height.
      if (bounds.keep.some((area) => boxesOverlap(pole, area))) {
        cost += LABEL_CLASH;
        clashes = true;
      }
      for (const other of done) {
        if (boxesOverlap(box, other.box)) {
          cost += LABEL_CLASH;
          clashes = true;
        }
        if (boxesOverlap(box, other.pole) || boxesOverlap(pole, other.box)) {
          cost += POLE_CLASH;
          clashes = true;
        }
      }
      for (const [x, y] of bounds.dots) {
        if (x > box[0] - 7 && x < box[2] + 7 && y > box[1] - 7 && y < box[3] + 5) {
          cost += DOT_CLASH;
        }
      }
      if (best === null || cost < best.cost) {
        best = { key: item.key, lift, flip, box, pole, clashes, cost };
      }
    }
  }
  return (
    best ?? {
      key: item.key,
      lift: MIN_LIFT,
      flip: false,
      box: [0, 0, 0, 0],
      pole: [0, 0, 0, 0],
      clashes: true,
      cost: LABEL_CLASH * 5,
    }
  );
}

export function layoutLabels(
  items: readonly LabelItem[],
  bounds: LabelBounds,
  maxTries = 320,
): LabelLayout {
  let winner: { readonly cost: number; readonly done: readonly Candidate[] } | null = null;
  let order = [...items];
  // A fixed seed keeps the layout identical between visits.
  let seed = 7;
  const next = (): number => {
    seed = (seed * 16807) % 2147483647;
    return seed;
  };
  const enough = Math.min(120, maxTries);

  for (let attempt = 0; attempt < maxTries; attempt += 1) {
    if (winner !== null && winner.cost < POLE_CLASH && attempt >= enough) {
      break;
    }
    const done: Candidate[] = [];
    let cost = 0;
    for (const item of order) {
      const placed = placeOne(item, bounds, done);
      cost += placed.cost;
      done.push(placed);
    }
    if (winner === null || cost < winner.cost) {
      winner = { cost, done };
    }
    order = items
      .map((item) => ({ item, rank: next() }))
      .sort((a, b) => a.rank - b.rank)
      .map(({ item }) => item);
  }

  const placements = winner?.done ?? [];
  return { placements, clashes: placements.filter((item) => item.clashes).length };
}

export interface TitleItem {
  /** Screen position of the record's own dot. */
  readonly x: number;
  readonly y: number;
  readonly width: number;
  readonly height: number;
}

export interface TitlePlacement {
  readonly left: boolean;
  /** Top of the title relative to its dot. */
  readonly dy: number;
  readonly box: Box;
  readonly hidden: boolean;
}

const TITLE_GAP = 14;
const TITLE_BLOCKED = 500;
/** Half the size of a drawn dot, with a little air. */
const DOT_REACH = 7;

/**
 * Side and height for the title of a quiet record. A title that could only stand on the text, on
 * another label or on another record's dot stays hidden; hovering the dot still tells it.
 */
export function placeTitle(
  item: TitleItem,
  bounds: LabelBounds,
  taken: readonly Box[],
): TitlePlacement {
  const { x, y, width: w, height: h } = item;
  const others = bounds.dots.filter(([px, py]) => Math.hypot(px - x, py - y) > 2);
  let best: TitlePlacement & { readonly cost: number } = {
    cost: Infinity, left: false, dy: -13, box: [0, 0, 0, 0], hidden: true,
  };
  for (const left of [false, true]) {
    for (const dy of [-13, 12 - h, -h / 2, -h - 12, 14]) {
      const start = left ? x - w - TITLE_GAP : x + TITLE_GAP;
      const box: Box = [start, y + dy, start + w, y + dy + h];
      const padded: Box = [box[0] - 8, box[1] - 6, box[2] + 8, box[3] + 6];
      let cost = (left ? 3 : 0) + Math.abs(dy + 13) * 0.1;
      if (box[0] < 8 || box[2] > bounds.width - 8 || box[3] > bounds.height - 10) {
        cost += 900;
      }
      cost += 900 * bounds.keep.filter((area) => boxesOverlap(padded, area)).length;
      cost += TITLE_BLOCKED * taken.filter((area) => boxesOverlap(padded, area)).length;
      for (const [px, py] of others) {
        if (boxesOverlap(box, [px - DOT_REACH, py - DOT_REACH, px + DOT_REACH, py + DOT_REACH])) {
          cost += TITLE_BLOCKED;
        } else if (boxesOverlap(padded, [px, py, px + 1, py + 1])) {
          cost += DOT_CLASH;
        }
      }
      if (cost < best.cost) {
        best = { cost, left, dy, box, hidden: cost >= TITLE_BLOCKED };
      }
    }
  }
  return { left: best.left, dy: best.dy, box: best.box, hidden: best.hidden };
}
