import { describe, expect, it } from "vitest";

import { buildRecordBands, countBands, formatRecordDay } from "./recordBands";
import type { RecordDTO, SourceDetailDTO } from "./recordView";

const NOW = new Date(2026, 11, 26, 12);

function source(extra: readonly { name: string; type: string }[] = []): SourceDetailDTO {
  return {
    source_id: "src_1",
    record_key: ["url"],
    record_schema: {
      fields: [
        { name: "title", type: "str" },
        { name: "day", type: "date" },
        { name: "url", type: "url" },
        ...extra,
      ].map((field) => ({ ...field, required: true, track_changes: true, label: null })),
    },
  } as unknown as SourceDetailDTO;
}

function record(key: string, day: string | null): RecordDTO {
  return { record_key: key, status: "active", data: { title: key, day } } as unknown as RecordDTO;
}

function shape(records: readonly RecordDTO[], detail = source()) {
  return buildRecordBands(detail, records, NOW, "en")?.bands.map(
    (band) => [band.label, band.recordKeys] as const,
  );
}

describe("buildRecordBands", () => {
  it("sorts past records from the newest out and leaves empty bands away", () => {
    expect(
      shape([
        record("old", "2024-01-01"),
        record("today", "2026-12-26"),
        record("month", "2026-12-08"),
        record("week", "2026-12-19"),
      ]),
    ).toEqual([
      ["Last 7 days", ["today", "week"]],
      ["Last 30 days", ["month"]],
      ["Older", ["old"]],
    ]);
  });

  it("starts a calendar with the nearest day ahead and ends with what has no date", () => {
    expect(
      shape([
        record("later", "2027-09-01"),
        record("none", null),
        record("soon", "2027-01-16"),
        record("gone by", "2026-12-20"),
      ]),
    ).toEqual([
      ["Next 30 days", ["soon"]],
      ["Later", ["later"]],
      ["Last 7 days", ["gone by"]],
      ["No date", ["none"]],
    ]);
  });

  it("steps back when dates are rare or a number already orders the records", () => {
    expect(shape([record("a", "2026-12-26"), record("b", null), record("c", null)])).toBeUndefined();
    expect(shape([record("a", "2026-12-26")], source([{ name: "price", type: "int" }]))).toBeUndefined();
  });

  it("counts only the records that are drawn", () => {
    const bands = buildRecordBands(
      source(),
      [record("a", "2026-12-26"), record("b", "2026-12-25"), record("c", "2026-12-01")],
      NOW,
      "en",
    );
    expect(countBands([{ key: "a" }], bands)).toEqual([{ label: "Last 7 days", count: 1 }]);
    expect(countBands([{ key: "a" }], null)).toEqual([]);
  });
});

describe("formatRecordDay", () => {
  it("drops the year while it goes without saying", () => {
    expect(formatRecordDay("2027-01-16", NOW, "tr")).toBe("16 Oca");
    expect(formatRecordDay("2024-01-16", NOW, "tr")).toBe("16 Oca 2024");
    expect(formatRecordDay(null, NOW, "tr")).toBe("");
  });
});
