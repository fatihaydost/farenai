import { describe, expect, it } from "vitest";

import type { SourceSummaryDTO } from "../api/sourcesClient";
import { buildGroupNodes, layoutNodes } from "./groupNodes";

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

describe("layoutNodes", () => {
  it("places every source without letting two discs, or a disc and the centre, touch", () => {
    for (let count = 1; count <= 80; count += 1) {
      const { places } = layoutNodes(count);
      expect(places, `count ${count}`).toHaveLength(count);
      places.forEach((a, i) => {
        expect(Math.hypot(a.x, a.z), `count ${count}`).toBeGreaterThan(a.scale + 0.08);
        for (const b of places.slice(i + 1)) {
          expect(Math.hypot(a.x - b.x, a.z - b.z), `count ${count}`).toBeGreaterThan(
            a.scale + b.scale,
          );
        }
      });
    }
  });
});
