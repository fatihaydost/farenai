import { describe, expect, it } from "vitest";

import {
  boxesOverlap,
  layoutLabels,
  pickReadable,
  type Box,
  type LabelItem,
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

describe("pickReadable", () => {
  const at = (key: string, left: number, clashes: boolean) => ({
    key,
    lift: 0.2,
    flip: false,
    clashes,
    pole: [0, 0, 0, 0] as Box,
    box: [left, 10, left + 100, 50] as Box,
  });

  it("never shows two overlapping labels, whichever of them carries the clash", () => {
    const placements = [at("a", 10, false), at("b", 60, true), at("c", 300, false)];
    expect([...pickReadable(placements, ["b", "a", "c"])]).toEqual(["b", "c"]);
    expect([...pickReadable(placements, ["a", "b", "c"])]).toEqual(["a", "c"]);
  });

  it("leaves out a label without a place", () => {
    const nowhere = { ...at("a", 0, true), box: [0, 0, 0, 0] as Box };
    expect(pickReadable([nowhere], ["a"]).size).toBe(0);
  });
});
