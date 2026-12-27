import { describe, expect, it } from "vitest";

import type { SourceSummaryDTO } from "../api/sourcesClient";
import { buildGroupNodes, placeOnDome } from "./groupNodes";

function source(id: string, health: SourceSummaryDTO["health_state"] = "healthy"): SourceSummaryDTO {
  return {
    source_id: id,
    name: `Kaynak ${id}`,
    health_state: health,
    active_record_count: 5,
  } as SourceSummaryDTO;
}

describe("buildGroupNodes", () => {
  it("tells news and trouble apart from quiet sources, in the group's order", () => {
    const nodes = buildGroupNodes(
      [source("a"), source("b"), source("c", "needs_attention")],
      { b: { added: 30, changed: 2 }, c: { added: 4, changed: 0 } },
      "tr",
    );
    expect(nodes.map(({ key, note, state }) => [key, note, state])).toEqual([
      ["a", "5 kayıt", "quiet"],
      ["b", "30 yeni, 2 değişti", "fresh"],
      ["c", "İlgilenmeniz gerekiyor", "troubled"],
    ]);
  });
});

describe("placeOnDome", () => {
  it("keeps sources apart and in front, however many there are", () => {
    for (const count of [1, 2, 3, 8, 20, 40, 80]) {
      const points = placeOnDome(count).map(({ elevation, azimuth }) => {
        const flat = Math.cos(elevation);
        return [flat * Math.cos(azimuth), Math.sin(elevation), flat * Math.sin(azimuth)] as const;
      });
      expect(points).toHaveLength(count);
      points.forEach((a, i) => {
        expect(a[2]).toBeGreaterThan(0);
        for (const b of points.slice(i + 1)) {
          const apart = Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]);
          expect(apart, `count ${count}`).toBeGreaterThan(0.9 / Math.sqrt(count));
        }
      });
    }
  });
});
