import { describe, expect, it } from "vitest";

import {
  MAX_RADAR_MARKS,
  buildRadarMarks,
  buildStageHeadline,
  markTurnover,
} from "./radarMarks";
import type {
  BriefDTO,
  LatestRunDiffs,
  RecordDTO,
  RecordLatestDiff,
  SourceDetailDTO,
} from "./recordView";

const detail = {
  source_id: "src_1",
  record_key: ["url"],
  record_schema: {
    fields: [
      { name: "title", type: "str", required: true, track_changes: true, label: "Title" },
      { name: "score", type: "int", required: true, track_changes: true, label: "Score" },
      { name: "url", type: "url", required: true, track_changes: true, label: "Link" },
    ],
  },
} as unknown as SourceDetailDTO;

function record(key: string, score: number, status = "active"): RecordDTO {
  return {
    record_key: key,
    status,
    first_seen: "2026-12-15T07:22:03Z",
    last_seen: "2026-12-15T07:22:03Z",
    data: { title: `Title ${key}`, score, url: `https://example.org/${key}` },
  } as unknown as RecordDTO;
}

function diffs(byRecordKey: Record<string, Partial<RecordLatestDiff>>, extra = {}): LatestRunDiffs {
  return {
    isFromLatestRun: true,
    latestBulkSummaryFromLatestRun: false,
    latestIncidentFromLatestRun: false,
    byRecordKey,
    ...extra,
  } as unknown as LatestRunDiffs;
}

const changed: Partial<RecordLatestDiff> = {
  kind: "changed",
  changedFields: ["score"],
  before: { title: "Title b", score: 1318 },
  after: { title: "Title b", score: 1320 },
};

describe("buildRadarMarks", () => {
  it("puts the largest value first and formats old and new values", () => {
    const marks = buildRadarMarks(
      detail,
      [record("a", 5), record("b", 1320), record("c", 90)],
      diffs({ b: changed }),
      null,
      "tr",
    );
    expect(marks.map((mark) => mark.key)).toEqual(["b", "c", "a"]);
    expect(marks[0]).toMatchObject({ kind: "changed", before: "1.318", after: "1.320" });
    expect(marks[1]).toMatchObject({ kind: null, before: null, value: "90" });
  });

  it("does not put a long text change on a pole", () => {
    const marks = buildRadarMarks(
      detail,
      [record("a", 5)],
      diffs({
        a: {
          kind: "changed",
          changedFields: ["title"],
          before: { title: "A rather long former title" },
          after: { title: "A rather long new title" },
        },
      }),
      null,
      "en",
    );
    expect(marks[0]).toMatchObject({ kind: "changed", before: null, after: null });
  });

  it("takes reason and weight from the change summary", () => {
    const brief = {
      items: [{ record_key: "a", score: 0.4, reason: "  Matters.  " }],
    } as unknown as BriefDTO;
    const marks = buildRadarMarks(detail, [record("a", 5)], diffs({ a: changed }), brief, "en");
    expect(marks[0]).toMatchObject({ reason: "Matters.", weight: 0.4 });
  });

  it("leaves out records that disappeared before the latest check", () => {
    const marks = buildRadarMarks(
      detail,
      [record("old", 5, "gone"), record("now", 6, "gone"), record("a", 7)],
      diffs({ now: { kind: "gone", changedFields: [], before: null, after: null } }),
      null,
      "en",
    );
    expect(marks.map((mark) => mark.key)).toEqual(["a", "now"]);
  });

  it("shows no changes while the latest check is an incident", () => {
    const marks = buildRadarMarks(
      detail,
      [record("b", 1320)],
      diffs({ b: changed }, { latestIncidentFromLatestRun: true }),
      null,
      "en",
    );
    expect(marks[0]?.kind).toBeNull();
  });

  it("keeps every changed record when the list is longer than the group can hold", () => {
    const many = Array.from({ length: MAX_RADAR_MARKS + 40 }, (_, i) => record(`r${i}`, 1000 - i));
    const last = `r${MAX_RADAR_MARKS + 39}`;
    const marks = buildRadarMarks(detail, many, diffs({ [last]: changed }), null, "en");
    expect(marks).toHaveLength(MAX_RADAR_MARKS);
    expect(marks.some((mark) => mark.key === last)).toBe(true);
  });
});

describe("markTurnover", () => {
  const RUN = "2026-12-25T23:38:48.803837Z";
  const bulk = diffs({}, {
    isFromLatestRun: false,
    latestBulkSummaryFromLatestRun: true,
    latestBulkSummary: { kind: "bulk_summary", created_at: RUN, after: { new_count: 1 } },
  });
  const fresh = { ...record("fresh", 5), first_seen: RUN } as RecordDTO;

  it("marks the records that arrived with a list that turned over", () => {
    const marked = markTurnover(bulk, [fresh, record("kept", 6), record("left", 7, "gone")]);
    expect(Object.keys(marked.byRecordKey)).toEqual(["fresh"]);
    const marks = buildRadarMarks(detail, [fresh, record("kept", 6)], marked, null, "tr");
    expect(marks.map((mark) => [mark.key, mark.kind])).toEqual([
      ["kept", null],
      ["fresh", "new"],
    ]);
  });

  it("leaves an ordinary check and an incident alone", () => {
    const ordinary = diffs({ b: changed });
    expect(markTurnover(ordinary, [fresh])).toBe(ordinary);
    const incident = { ...bulk, latestIncidentFromLatestRun: true };
    expect(markTurnover(incident, [fresh])).toBe(incident);
  });
});

describe("buildStageHeadline", () => {
  const brief = { status: "ok", headline: " Only scores moved " } as unknown as BriefDTO;

  it("uses the summary of the latest check", () => {
    expect(buildStageHeadline(diffs({}), brief, "en")).toBe("Only scores moved");
  });

  it("stays silent without a finished summary of the latest check", () => {
    expect(buildStageHeadline(diffs({}), null, "en")).toBeNull();
    expect(buildStageHeadline(diffs({}, { isFromLatestRun: false }), brief, "en")).toBeNull();
    const pending = { status: "pending", headline: "" } as unknown as BriefDTO;
    expect(buildStageHeadline(diffs({}), pending, "en")).toBeNull();
  });

  it("says so when the whole list turned over", () => {
    const bulk = diffs({}, {
      isFromLatestRun: false,
      latestBulkSummaryFromLatestRun: true,
      latestBulkSummary: {
        kind: "bulk_summary",
        after: { new_count: 30, changed_count: 0, gone_count: 28, reason: "bulk_rotation" },
      },
    });
    expect(buildStageHeadline(bulk, null, "tr")).toBe(
      "Liste yenilendi: 30 yeni kayıt geldi, 28 kayıt kalktı",
    );
  });
});
