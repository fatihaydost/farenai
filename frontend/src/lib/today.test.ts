import { describe, expect, it } from "vitest";

import type { RadarSummaryDTO, SourceSummaryDTO } from "../api/sourcesClient";
import type { TodayItemDTO, TodaySourceDTO } from "../api/todayClient";
import { buildTodayGroups, getTodayWindow } from "./today";

const radar = (id: string): RadarSummaryDTO =>
  ({ radar_id: id, name: id, member_count: 1 }) as unknown as RadarSummaryDTO;
const source = (id: string, radarId: string | null): SourceSummaryDTO =>
  ({ source_id: id, name: id, radar_id: radarId }) as unknown as SourceSummaryDTO;
const item = (key: string, seenAt: string, published: string | null = null): TodayItemDTO => ({
  record_key: key,
  kind: "new",
  title: key,
  url: null,
  seen_at: seenAt,
  published,
  reason: null,
});
const found = (id: string, items: TodayItemDTO[], extra = {}): TodaySourceDTO => ({
  source_id: id,
  new_count: items.length,
  changed_count: 0,
  items,
  latest: null,
  ...extra,
});

describe("getTodayWindow", () => {
  it("starts at local midnight and names the local day", () => {
    const now = new Date(2026, 11, 26, 4, 30);
    expect(getTodayWindow(now)).toEqual({
      since: new Date(2026, 11, 26).toISOString(),
      today: "2026-12-26",
    });
  });
});

describe("buildTodayGroups", () => {
  const radars = [radar("quiet"), radar("busy")];
  const sources = [
    source("q", "quiet"),
    source("b1", "busy"),
    source("b2", "busy"),
    source("lost", "gone_radar"),
  ];

  it("puts groups with news first and merges their sources newest first", () => {
    const groups = buildTodayGroups(radars, sources, [
      found("q", [], { latest: { title: "old", url: null, published: "2026-12-20" } }),
      found("b1", [item("early", "2026-12-26T05:00:00Z")]),
      found("b2", [
        item("late-old", "2026-12-26T09:00:00Z", "2026-12-20"),
        item("late-new", "2026-12-26T09:00:00Z", "2026-12-26"),
      ]),
    ]);
    expect(groups.map((group) => group.radar?.radar_id ?? null)).toEqual(["busy", "quiet", null]);
    expect(groups[0]?.items.map((entry) => entry.title)).toEqual(["late-new", "late-old", "early"]);
    expect(groups[1]?.latest?.title).toBe("old");
  });

  it("counts findings the server left out of the list", () => {
    const groups = buildTodayGroups(radars, sources, [
      found("b1", [item("a", "2026-12-26T05:00:00Z")], { new_count: 60, changed_count: 2 }),
    ]);
    expect(groups[0]?.count).toBe(62);
  });
});
