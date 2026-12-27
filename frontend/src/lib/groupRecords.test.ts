import { describe, expect, it } from "vitest";

import type { SourceSummaryDTO } from "../api/sourcesClient";
import { buildGroupSections, type SourceRecords } from "./groupRecords";

const NOW = new Date(2026, 11, 27, 12);
const source = (id: string): SourceSummaryDTO =>
  ({ source_id: id, name: id.toUpperCase(), active_record_count: 3 }) as unknown as SourceSummaryDTO;
const text = (name: string) => ({ name, type: "str", required: true, track_changes: true, label: name });
const day = { ...text("date"), type: "date" };

function list(rows: ReadonlyArray<readonly [string, string | null]>, isDated = true): SourceRecords {
  return {
    detail: { record_schema: { fields: isDated ? [text("title"), day] : [text("title")] }, record_key: ["id"] },
    records: rows.map(([title, date]) => ({ record_key: title, status: "active", data: { title, date } })),
  } as unknown as SourceRecords;
}

describe("buildGroupSections", () => {
  it("joins the sources by date, puts news and coming days first and undated sources last", () => {
    const sections = buildGroupSections(
      [source("news"), source("calendar"), source("plain")],
      {
        news: list([["Eski", "2025-11-02"], ["Sonuç", "2026-12-19"], ["Yeni", "2026-12-27"], ["Kasım", "2026-11-22"]]),
        calendar: list([["Uzak", "2027-02-06"], ["Yakın", "2027-01-16"], ["Geçmiş", "2026-12-13"]]),
        plain: list([["Bir", null], ["İki", null]], false),
      },
      { news: { Yeni: "new" } },
      NOW,
      "tr",
    );
    expect(sections.map((s) => [s.label, s.rows.map((row) => row.title)])).toEqual([
      ["Son kontrolde gelenler", ["Yeni"]],
      ["Yaklaşan", ["Yakın", "Uzak"]],
      ["Aralık", ["Sonuç"]],
      ["Kasım", ["Kasım"]],
      ["Kasım 2025", ["Eski"]],
      ["PLAIN", ["Bir", "İki"]],
    ]);
  });

  it("leaves out a source that could not be read", () => {
    expect(buildGroupSections([source("a")], {}, {}, NOW, "tr")).toEqual([]);
  });
});
