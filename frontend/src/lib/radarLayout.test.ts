import { describe, expect, it } from "vitest";

import {
  boxesOverlap,
  layoutLabels,
  placeTitle,
  type Box,
  type LabelItem,
  type Point,
} from "./radarLayout";

function item(key: string, x: number, base: number): LabelItem {
  return { key, x, base, width: 220, height: 44, topAt: (lift) => base - lift * 500 };
}

const bounds = { width: 1200, height: 800, keep: [] as Box[], dots: [] };

describe("layoutLabels", () => {
  it("keeps labels of neighbouring poles apart", () => {
    const items = [
      item("a", 500, 420),
      item("b", 540, 430),
      item("c", 620, 400),
      item("d", 700, 440),
    ];
    const layout = layoutLabels(items, bounds);
    expect(layout.clashes).toBe(0);
    expect(layout.placements).toHaveLength(4);
    for (const one of layout.placements) {
      for (const other of layout.placements) {
        if (one.key !== other.key) {
          expect(boxesOverlap(one.box, other.box)).toBe(false);
          expect(boxesOverlap(one.box, other.pole)).toBe(false);
        }
      }
    }
  });

  it("stays inside the stage and out of the reserved text", () => {
    const keep: Box[] = [[0, 0, 640, 240]];
    const layout = layoutLabels([item("left", 620, 300), item("right", 1150, 400)], {
      ...bounds,
      keep,
    });
    expect(layout.clashes).toBe(0);
    for (const { box } of layout.placements) {
      expect(box[0]).toBeGreaterThanOrEqual(8);
      expect(box[2]).toBeLessThanOrEqual(1192);
      expect(boxesOverlap(box, keep[0]!)).toBe(false);
    }
  });

  it("returns the same layout for the same input", () => {
    const items = [item("a", 500, 420), item("b", 520, 430), item("c", 560, 410)];
    expect(layoutLabels(items, bounds)).toEqual(layoutLabels(items, bounds));
  });

  it("reports labels it cannot place instead of hiding the problem", () => {
    const layout = layoutLabels([item("wide", 100, 300)], { ...bounds, width: 150 });
    expect(layout.clashes).toBe(1);
  });
});

describe("placeTitle", () => {
  const title = { x: 200, y: 200, width: 120, height: 40 };
  const area = { width: 400, height: 400, keep: [] as Box[], dots: [[200, 200]] as Point[] };

  it("hangs to the right of its own dot when nothing is in the way", () => {
    expect(placeTitle(title, area, [])).toMatchObject({ left: false, dy: -13, hidden: false });
  });

  it("moves to the other side when another record is there", () => {
    const dots: Point[] = [[200, 200], [260, 170], [260, 200], [260, 230]];
    const placed = placeTitle(title, { ...area, dots }, []);
    expect(placed).toMatchObject({ left: true, hidden: false });
  });

  it("steps back rather than cover another record", () => {
    const dots: Point[] = [[200, 200]];
    for (let y = 130; y <= 270; y += 15) {
      dots.push([140, y], [260, y]);
    }
    expect(placeTitle(title, { ...area, dots }, []).hidden).toBe(true);
  });
});
