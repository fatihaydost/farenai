import { describe, expect, it } from "vitest";

import type { components } from "../api/generated";
import {
  areTimestampsSameRun,
  formatDateTr,
  formatDisplayUrl,
  formatFieldValue,
  formatTimestampTr,
  isSafeHttpUrl,
} from "./format";
import {
  canShowManualRepairButton,
  deriveLatestRunDiffs,
  deriveSourceOperationalState,
  deriveTableColumns,
  filterRecords,
  formatAlertSeverity,
  formatBriefProvenance,
  formatLatestRunSummaryTr,
  formatRebaselineErrorMessage,
  formatRelativeSchedule,
  formatRepairErrorMessage,
  formatScheduleInterval,
  getConnectionStatusLabelTr,
  getFieldLabel,
  getGraduationBadgeLabelTr,
  getHealthLabelTr,
  getIncidentReason,
  getLatestActiveIncident,
  getRecordTitle,
  getRecordUrl,
  getRepairAttemptNumber,
  groupEventsByRun,
  isRepairExhausted,
  isSafeHttpUrl as isSafeHttpUrlFromRecordView,
  localizeApiErrorDetailTr,
  parseBulkSummaryCounts,
  parseManualRebaselineCounts,
  keyRepeatsTitle,
} from "./recordView";

type SourceDetailDTO = components["schemas"]["SourceDetailDTO"];
type RecordDTO = components["schemas"]["RecordDTO"];
type ChangeEventDTO = components["schemas"]["ChangeEventDTO"];
type RecordSchema = components["schemas"]["RecordSchema"];
type FieldDef = components["schemas"]["FieldDef"];

const FIXTURE_SCHEMA: RecordSchema = {
  fields: [
    { name: "id", type: "str", required: true, track_changes: true },
    { name: "title", type: "str", required: true, track_changes: true },
    { name: "deadline", type: "date", required: true, track_changes: true },
    { name: "stipend", type: "int", required: true, track_changes: true },
    { name: "url", type: "url", required: true, track_changes: true },
    { name: "views_text", type: "str", required: false, track_changes: false },
  ],
};

function makeSourceDetail(
  overrides: Partial<SourceDetailDTO> = {},
): SourceDetailDTO {
  return {
    source_id: "src_scholarships",
    name: "Burs Duyuruları",
    seed_url: "http://127.0.0.1:8765/announcements",
    active_spec_version: 1,
    extractor_kind: "builtin",
    graduation_state: "scripted",
    health_state: "healthy",
    is_stale: false,
    baseline_established: true,
    consecutive_suspect_runs: 0,
    active_record_count: 6,
    probation_verified_runs: 0,
    probation_required_runs: 2,
    latest_explore_state: null,
    last_run_at: "2026-12-10T09:42:00.123456Z",
    last_healthy_at: "2026-12-10T09:42:00.123456Z",
    last_run_status: "ok",
    radar_id: null,
    schedule_enabled: false,
    schedule_interval_s: 3600,
    notify_on_gone: false,
    next_run_at: null,
    consecutive_fetch_errors: 0,
    record_key: ["id"],
    record_schema: FIXTURE_SCHEMA,
    schema_locked: true,
    last_error_message: null,
    latest_run_summary: null,
    latest_probation_failure: null,
    repair_attempts_for_incident: 0,
    latest_repair_attempt: null,
    ...overrides,
  };
}

function makeRecord(overrides: Partial<RecordDTO> = {}): RecordDTO {
  return {
    record_key: "ann-01",
    data: {
      id: "ann-01",
      title: "TÜBİTAK Lisansüstü Bursu",
      deadline: "2026-12-15",
      stipend: 2200,
      url: "http://127.0.0.1:8765/announcements/ann-01",
      views_text: "142 görüntülenme",
    },
    status: "active",
    first_seen: "2026-12-09T08:00:00.000000Z",
    last_seen: "2026-12-10T09:42:00.123456Z",
    ...overrides,
  };
}

function makeChangeEvent(
  overrides: Partial<ChangeEventDTO> = {},
): ChangeEventDTO {
  return {
    event_id: "evt_01",
    source_id: "src_scholarships",
    run_id: "run_v2",
    record_key: "ann-01",
    kind: "changed",
    changed_fields: ["stipend"],
    before: {
      id: "ann-01",
      title: "TÜBİTAK Lisansüstü Bursu",
      deadline: "2026-12-15",
      stipend: 1800,
      url: "http://127.0.0.1:8765/announcements/ann-01",
    },
    after: {
      id: "ann-01",
      title: "TÜBİTAK Lisansüstü Bursu",
      deadline: "2026-12-15",
      stipend: 2200,
      url: "http://127.0.0.1:8765/announcements/ann-01",
    },
    quarantined: false,
    created_at: "2026-12-10T09:42:00.123456Z",
    ...overrides,
  };
}

describe("format utilities", () => {
  describe("isSafeHttpUrl", () => {
    it("accepts valid http and https URLs", () => {
      expect(isSafeHttpUrl("http://127.0.0.1:8765/announcements")).toBe(true);
      expect(isSafeHttpUrl("https://burs.example.org/duyuru?id=42#detay")).toBe(
        true,
      );
      expect(isSafeHttpUrl("HTTPS://EXAMPLE.ORG/path")).toBe(true);
    });

    it("rejects XSS protocols, non-http schemes, relative paths, whitespace, and non-strings", () => {
      const unsafeValues: unknown[] = [
        "javascript:alert(1)",
        "JavaScript:alert(document.cookie)",
        "javascript:\nalert(1)",
        "data:text/html,<script>alert(1)</script>",
        "vbscript:msgbox(1)",
        "file:///etc/passwd",
        "ftp://example.org/file.csv",
        "//evil.example/payload",
        "/announcements/ann-01",
        "announcements/ann-01",
        "example.org/announcements",
        "http:example.org",
        "http://",
        "https://",
        " https://example.org",
        "https://example.org ",
        "https://example.org/\nfoo",
        "",
        "   ",
        null,
        undefined,
        42,
        { href: "https://example.org" },
      ];

      for (const value of unsafeValues) {
        expect(isSafeHttpUrl(value)).toBe(false);
      }
    });

    it("rejects URLs containing userinfo (including bare @ authority) while allowing @ in path, query, or fragment (n4)", () => {
      const userinfoUrls = [
        "https://user:pass@example.com/a",
        "https://user@example.com/a",
        "https://:pass@example.com/a",
        "https://@example.com/a",
        "http://@127.0.0.1:8765/announcements",
        "https://evil.com\\@example.com/a",
      ];
      for (const url of userinfoUrls) {
        expect(isSafeHttpUrl(url), `expected false for ${url}`).toBe(false);
      }

      const safeAtUrls = [
        "https://example.com/path?email=a@b.com",
        "https://example.com/@bolum/duyurular?q=a@b.com#ref@1",
        "https://example.com?email=a@b.com",
        "https://example.com#section@2",
      ];
      for (const url of safeAtUrls) {
        expect(isSafeHttpUrl(url), `expected true for ${url}`).toBe(true);
      }
    });
  });

  describe("formatDisplayUrl", () => {
    it("formats host, non-default port, path, and query cleanly", () => {
      expect(formatDisplayUrl("http://127.0.0.1:8765/announcements")).toBe(
        "127.0.0.1:8765/announcements",
      );
      expect(formatDisplayUrl("https://burs.example.org/duyurular/")).toBe(
        "burs.example.org/duyurular",
      );
      expect(formatDisplayUrl("https://burs.example.org/")).toBe(
        "burs.example.org",
      );
      expect(formatDisplayUrl("https://burs.example.org:443/liste?s=2")).toBe(
        "burs.example.org/liste?s=2",
      );
    });

    it("falls back cleanly on unparseable strings", () => {
      expect(formatDisplayUrl("  not a url  ")).toBe("not a url");
    });
  });

  describe("formatDateTr", () => {
    it("formats ISO date-only strings in Turkish without timezone drift", () => {
      expect(formatDateTr("2026-12-15")).toBe("15 Ara 2026");
      expect(formatDateTr("2026-10-01")).toBe("1 Eki 2026");
    });

    it("formats valid ISO timestamps in Turkish", () => {
      const localNoon = new Date(2026, 11, 15, 12, 0, 0).toISOString();
      expect(formatDateTr(localNoon)).toBe("15 Ara 2026");
    });

    it("returns safe fallback for invalid calendar dates and non-date strings", () => {
      expect(formatDateTr("2026-02-31")).toBe("2026-02-31");
      expect(formatDateTr("Sürekli açık")).toBe("Sürekli açık");
      expect(formatDateTr("12345")).toBe("12345");
      expect(formatDateTr("   ")).toBe("—");
    });
  });

  describe("formatTimestampTr", () => {
    it("formats today, yesterday (including year boundary), same-year, and prior-year timestamps", () => {
      const now = new Date(2026, 11, 10, 15, 30, 0);
      const todayTs = new Date(2026, 11, 10, 9, 42, 0).toISOString();
      const midnightTs = new Date(2026, 11, 10, 0, 5, 0).toISOString();
      const yesterdayTs = new Date(2026, 11, 9, 14, 15, 0).toISOString();
      const earlierSameYearTs = new Date(2026, 9, 1, 8, 15, 0).toISOString();
      const priorYearTs = new Date(2025, 9, 1, 8, 15, 0).toISOString();

      expect(formatTimestampTr(todayTs, now)).toBe("bugün 09:42");
      expect(formatTimestampTr(midnightTs, now)).toBe("bugün 00:05");
      expect(formatTimestampTr(yesterdayTs, now)).toBe("dün 14:15");
      expect(formatTimestampTr(earlierSameYearTs, now)).toBe("1 Eki 08:15");
      expect(formatTimestampTr(priorYearTs, now)).toBe("1 Eki 2025 08:15");

      const newYearDay = new Date(2027, 0, 1, 10, 0, 0);
      const newYearsEve = new Date(2026, 11, 31, 23, 50, 0).toISOString();
      expect(formatTimestampTr(newYearsEve, newYearDay)).toBe("dün 23:50");
    });

    it("falls back safely on invalid timestamps", () => {
      expect(formatTimestampTr("invalid-ts")).toBe("invalid-ts");
      expect(formatTimestampTr("")).toBe("—");
    });
  });

  describe("formatFieldValue", () => {
    it("formats int, float, date, bool, url, str, and nullish values truthfully without inventing currency", () => {
      const intField: FieldDef = {
        name: "stipend",
        type: "int",
        required: true,
        track_changes: true,
      };
      const floatField: FieldDef = {
        name: "gpa",
        type: "float",
        required: false,
        track_changes: true,
      };
      const dateField: FieldDef = {
        name: "deadline",
        type: "date",
        required: true,
        track_changes: true,
      };
      const boolField: FieldDef = {
        name: "remote",
        type: "bool",
        required: false,
        track_changes: true,
      };
      const urlField: FieldDef = {
        name: "url",
        type: "url",
        required: false,
        track_changes: true,
      };
      const strField: FieldDef = {
        name: "department",
        type: "str",
        required: false,
        track_changes: true,
      };

      expect(formatFieldValue(2200, intField)).toBe("2.200");
      expect(formatFieldValue(1234.5, floatField)).toBe("1.234,5");
      expect(formatFieldValue("2026-12-15", dateField)).toBe("15 Ara 2026");
      expect(formatFieldValue(true, boolField)).toBe("Evet");
      expect(formatFieldValue(false, boolField)).toBe("Hayır");
      expect(
        formatFieldValue("http://127.0.0.1:8765/announcements/1", urlField),
      ).toBe("127.0.0.1:8765/announcements/1");
      expect(formatFieldValue("Bilgisayar", strField)).toBe("Bilgisayar");

      expect(formatFieldValue(null, intField)).toBe("—");
      expect(formatFieldValue(undefined, dateField)).toBe("—");
      expect(formatFieldValue("", strField)).toBe("—");
      expect(formatFieldValue("   ", strField)).toBe("—");
      expect(formatFieldValue(Number.NaN, floatField)).toBe("—");
    });
  });

  describe("areTimestampsSameRun", () => {
    it("matches identical and differently formatted UTC timestamps for the same instant", () => {
      expect(
        areTimestampsSameRun(
          "2026-12-10T09:42:00.123456Z",
          "2026-12-10T09:42:00.123456Z",
        ),
      ).toBe(true);
      expect(
        areTimestampsSameRun(
          "2026-12-10T09:42:00.000000Z",
          "2026-12-10T09:42:00Z",
        ),
      ).toBe(true);
      expect(
        areTimestampsSameRun(
          "2026-12-10T09:42:00.123000Z",
          "2026-12-10T09:42:00.123Z",
        ),
      ).toBe(true);
      expect(
        areTimestampsSameRun(
          "2026-12-10T09:42:00.123456+00:00",
          "2026-12-10T09:42:00.123456Z",
        ),
      ).toBe(true);
      expect(
        areTimestampsSameRun(
          "2026-12-10T12:42:00.123456+03:00",
          "2026-12-10T09:42:00.123456Z",
        ),
      ).toBe(true);
      expect(
        areTimestampsSameRun(
          "2026-12-10T04:42:00.123456-05:00",
          "2026-12-10T09:42:00.123456Z",
        ),
      ).toBe(true);
      expect(
        areTimestampsSameRun(
          "2026-12-10T09:42:00.5Z",
          "2026-12-10T09:42:00.500000Z",
        ),
      ).toBe(true);
    });

    it("distinguishes runs even 1 ms or 1 microsecond apart and rejects nullish inputs", () => {
      expect(
        areTimestampsSameRun(
          "2026-12-10T09:42:00.123000Z",
          "2026-12-10T09:42:00.124000Z",
        ),
      ).toBe(false);
      expect(
        areTimestampsSameRun(
          "2026-12-10T09:42:00.123456Z",
          "2026-12-10T09:42:00.123457Z",
        ),
      ).toBe(false);
      expect(
        areTimestampsSameRun(
          "2026-12-10T09:42:00.000001Z",
          "2026-12-10T09:42:00.000100Z",
        ),
      ).toBe(false);
      expect(areTimestampsSameRun(null, "2026-12-10T09:42:00Z")).toBe(false);
      expect(areTimestampsSameRun("2026-12-10T09:42:00Z", undefined)).toBe(
        false,
      );
      expect(areTimestampsSameRun("", "")).toBe(false);
    });
  });
});

describe("deriveTableColumns & record helpers", () => {
  it("excludes track_changes=false fields (views_text) and record_key while mapping M1 Turkish labels", () => {
    const derived = deriveTableColumns(FIXTURE_SCHEMA, ["id"]);

    expect(derived.titleField?.name).toBe("title");
    expect(derived.titleLabel).toBe("Başlık");
    expect(derived.urlField?.name).toBe("url");
    expect(derived.columns.map((col) => col.name)).toEqual([
      "deadline",
      "stipend",
    ]);
    expect(derived.columns.map((col) => col.label)).toEqual([
      "Son başvuru",
      "Tutar",
    ]);
    expect(derived.columns.map((col) => col.align)).toEqual(["left", "right"]);
    expect(derived.columns.some((col) => col.name === "views_text")).toBe(
      false,
    );
    expect(derived.columns.some((col) => col.name === "id")).toBe(false);
  });

  it("derives columns cleanly for arbitrary future schemas without hardcoding M1 field names", () => {
    const customSchema: RecordSchema = {
      fields: [
        { name: "slug", type: "str", required: true, track_changes: true },
        {
          name: "program_name",
          type: "str",
          required: true,
          track_changes: true,
        },
        {
          name: "grant_amount",
          type: "float",
          required: false,
          track_changes: true,
        },
        {
          name: "is_open",
          type: "bool",
          required: false,
          track_changes: true,
        },
        {
          name: "apply_link",
          type: "url",
          required: false,
          track_changes: true,
        },
        {
          name: "scrape_counter",
          type: "str",
          required: false,
          track_changes: false,
        },
      ],
    };

    const derived = deriveTableColumns(customSchema, ["slug"]);

    expect(derived.titleField?.name).toBe("program_name");
    expect(derived.titleLabel).toBe("Program name");
    expect(derived.urlField?.name).toBe("apply_link");
    expect(derived.columns.map((col) => col.name)).toEqual([
      "grant_amount",
      "is_open",
    ]);
    expect(derived.columns.map((col) => col.label)).toEqual([
      "Grant amount",
      "Is open",
    ]);
    expect(derived.columns.map((col) => col.align)).toEqual(["right", "left"]);
    expect(getFieldLabel("institute_name")).toBe("Institute name");
  });

  it("never picks an untracked string field as fallback titleField", () => {
    const schemaWithoutTrackedTitle: RecordSchema = {
      fields: [
        { name: "id", type: "str", required: true, track_changes: true },
        { name: "deadline", type: "date", required: true, track_changes: true },
        {
          name: "views_text",
          type: "str",
          required: false,
          track_changes: false,
        },
      ],
    };

    const derived = deriveTableColumns(schemaWithoutTrackedTitle, ["id"]);
    expect(derived.titleField).toBeNull();
    expect(derived.columns.map((col) => col.name)).toEqual(["deadline"]);
  });

  it("resolves record title safely and rejects unsafe record URLs", () => {
    const derived = deriveTableColumns(FIXTURE_SCHEMA, ["id"]);
    const safeRec = makeRecord();
    const unsafeUrlRec = makeRecord({
      record_key: "ann-xss",
      data: {
        id: "ann-xss",
        title: "   ",
        deadline: "2026-12-15",
        stipend: 1000,
        url: "javascript:alert(1)",
      },
    });

    expect(getRecordTitle(safeRec, derived.titleField)).toBe(
      "TÜBİTAK Lisansüstü Bursu",
    );
    expect(getRecordTitle(unsafeUrlRec, derived.titleField)).toBe("ann-xss");
    expect(getRecordUrl(safeRec, derived.urlField)).toBe(
      "http://127.0.0.1:8765/announcements/ann-01",
    );
    expect(getRecordUrl(unsafeUrlRec, derived.urlField)).toBeNull();
  });
});

describe("deriveLatestRunDiffs (C1 latest-run truth rule)", () => {
  const v2Ts = "2026-12-10T09:42:00.123456Z";
  const v2Events: ChangeEventDTO[] = [
    makeChangeEvent({
      event_id: "evt_04",
      run_id: "run_v2",
      record_key: "ann-new",
      kind: "new",
      changed_fields: [],
      before: null,
      after: { id: "ann-new", title: "Yeni Burs", stipend: 3000 },
      created_at: v2Ts,
    }),
    makeChangeEvent({
      event_id: "evt_03",
      run_id: "run_v2",
      record_key: "ann-chg-1",
      kind: "changed",
      changed_fields: ["stipend"],
      created_at: v2Ts,
    }),
    makeChangeEvent({
      event_id: "evt_02",
      run_id: "run_v2",
      record_key: "ann-chg-2",
      kind: "changed",
      changed_fields: ["deadline"],
      created_at: v2Ts,
    }),
    makeChangeEvent({
      event_id: "evt_01",
      run_id: "run_v2",
      record_key: "ann-gone",
      kind: "gone",
      changed_fields: [],
      after: null,
      created_at: v2Ts,
    }),
    // Older run event that must not be mixed into latest-run diffs
    makeChangeEvent({
      event_id: "evt_00",
      run_id: "run_v1b",
      record_key: "ann-old",
      kind: "new",
      changed_fields: [],
      before: null,
      created_at: "2026-12-09T09:00:00.000000Z",
    }),
  ];

  it("computes exact latest-run highlights and summary counts (1 yeni · 2 değişti · 1 kaldırıldı)", () => {
    const diffs = deriveLatestRunDiffs(v2Events, v2Ts);

    expect(diffs.isFromLatestRun).toBe(true);
    expect(diffs.latestRunId).toBe("run_v2");
    expect(diffs.latestChangeAt).toBe(v2Ts);
    expect(diffs.summary).toEqual({
      newCount: 1,
      changedCount: 2,
      goneCount: 1,
      total: 4,
    });
    expect(formatLatestRunSummaryTr(diffs.summary)).toBe(
      "1 yeni · 2 değişti · 1 kaldırıldı",
    );
    expect(Object.keys(diffs.byRecordKey).sort()).toEqual([
      "ann-chg-1",
      "ann-chg-2",
      "ann-gone",
      "ann-new",
    ]);
    expect(diffs.byRecordKey["ann-old"]).toBeUndefined();
    expect(diffs.byRecordKey["ann-chg-1"]?.changedFields).toEqual(["stipend"]);
  });

  it("matches equivalent UTC timestamp formatting (.000000Z vs Z)", () => {
    const eventsWithMicros = [
      makeChangeEvent({
        event_id: "evt_exact",
        run_id: "run_exact",
        record_key: "ann-01",
        kind: "new",
        changed_fields: [],
        before: null,
        created_at: "2026-12-10T10:00:00.000000Z",
      }),
    ];

    const diffs = deriveLatestRunDiffs(
      eventsWithMicros,
      "2026-12-10T10:00:00Z",
    );
    expect(diffs.isFromLatestRun).toBe(true);
    expect(diffs.summary.newCount).toBe(1);
    expect(formatLatestRunSummaryTr(diffs.summary)).toBe("1 yeni");
  });

  it("enforces C1 when a no-change run executes after v2: empty row highlights, zero summary, preserved latestChangeAt", () => {
    const laterNoChangeRunAt = "2026-12-10T10:15:00.000000Z";
    const diffs = deriveLatestRunDiffs(v2Events, laterNoChangeRunAt);

    expect(diffs.isFromLatestRun).toBe(false);
    expect(diffs.latestRunId).toBeNull();
    expect(diffs.latestChangeAt).toBe(v2Ts);
    expect(diffs.byRecordKey).toEqual({});
    expect(diffs.summary).toEqual({
      newCount: 0,
      changedCount: 0,
      goneCount: 0,
      total: 0,
    });
    expect(formatLatestRunSummaryTr(diffs.summary)).toBeNull();
  });

  it("captures bulk_summary and incident events cleanly without polluting per-record highlights", () => {
    const bulkTs = "2026-12-10T11:00:00.000000Z";
    const bulkEvt = makeChangeEvent({
      event_id: "evt_bulk",
      run_id: "run_bulk",
      record_key: null,
      kind: "bulk_summary",
      changed_fields: [],
      before: null,
      after: {
        reason: "bulk_rotation",
        new_count: 6,
        gone_count: 6,
        changed_count: 0,
      },
      quarantined: false,
      created_at: bulkTs,
    });

    const bulkDiffs = deriveLatestRunDiffs([bulkEvt], bulkTs);
    expect(bulkDiffs.isFromLatestRun).toBe(true);
    expect(bulkDiffs.byRecordKey).toEqual({});
    expect(bulkDiffs.summary.total).toBe(0);
    expect(bulkDiffs.latestBulkSummary?.event_id).toBe("evt_bulk");
    expect(bulkDiffs.latestBulkSummaryFromLatestRun).toBe(true);
    expect(parseBulkSummaryCounts(bulkEvt)).toEqual({
      newCount: 6,
      goneCount: 6,
      changedCount: 0,
    });

    const incidentTs = "2026-12-10T12:00:00.000000Z";
    const incidentEvt = makeChangeEvent({
      event_id: "evt_inc",
      run_id: "run_kd_1",
      record_key: null,
      kind: "incident",
      changed_fields: [],
      before: null,
      after: {
        reason: "key_drift",
        churn_ratio: 1.0,
        non_key_match_ratio: 1.0,
      },
      quarantined: true,
      created_at: incidentTs,
    });

    const incidentDiffs = deriveLatestRunDiffs([incidentEvt], incidentTs);
    expect(incidentDiffs.isFromLatestRun).toBe(true);
    expect(incidentDiffs.byRecordKey).toEqual({});
    expect(incidentDiffs.summary.total).toBe(0);
    expect(incidentDiffs.latestChangeAt).toBeNull();
    expect(incidentDiffs.latestIncident?.event_id).toBe("evt_inc");
    expect(incidentDiffs.latestIncidentFromLatestRun).toBe(true);
    expect(getIncidentReason(incidentEvt)).toBe("key_drift");
  });
});

describe("filterRecords", () => {
  const runTs = "2026-12-10T09:42:00.123456Z";
  const records: RecordDTO[] = [
    makeRecord({
      record_key: "ann-01",
      data: {
        id: "ann-01",
        title: "İSTANBUL Büyükşehir Bursu",
        deadline: "2026-12-15",
        stipend: 2200,
        url: "http://127.0.0.1:8765/a/1",
        views_text: "9999 gizli izlenme",
      },
      status: "active",
    }),
    makeRecord({
      record_key: "ann-02",
      data: {
        id: "ann-02",
        title: "IŞIK Vakfı Destek Programı",
        deadline: "2026-11-20",
        stipend: 1500,
        url: "http://127.0.0.1:8765/a/2",
        views_text: "42 görüntülenme",
      },
      status: "active",
    }),
    makeRecord({
      record_key: "ann-03",
      data: {
        id: "ann-03",
        title: "ŞĞÜÖÇ Araştırma Fonu",
        deadline: "2026-10-01",
        stipend: 4000,
        url: "http://127.0.0.1:8765/a/3",
        views_text: "10 görüntülenme",
      },
      status: "gone",
    }),
  ];

  const events: ChangeEventDTO[] = [
    makeChangeEvent({
      event_id: "e1",
      run_id: "r2",
      record_key: "ann-01",
      kind: "new",
      changed_fields: [],
      before: null,
      created_at: runTs,
    }),
    makeChangeEvent({
      event_id: "e2",
      run_id: "r2",
      record_key: "ann-02",
      kind: "changed",
      changed_fields: ["stipend"],
      created_at: runTs,
    }),
    makeChangeEvent({
      event_id: "e3",
      run_id: "r2",
      record_key: "ann-03",
      kind: "gone",
      changed_fields: [],
      after: null,
      created_at: runTs,
    }),
  ];

  it("supports all, changed (new/changed only when isFromLatestRun), and gone filters", () => {
    const latestDiffs = deriveLatestRunDiffs(events, runTs);

    expect(
      filterRecords(records, {
        query: "",
        filter: "all",
        latestRunDiffs: latestDiffs,
        schema: FIXTURE_SCHEMA,
      }).map((r) => r.record_key),
    ).toEqual(["ann-01", "ann-02", "ann-03"]);

    expect(
      filterRecords(records, {
        query: "",
        filter: "changed",
        latestRunDiffs: latestDiffs,
        schema: FIXTURE_SCHEMA,
      }).map((r) => r.record_key),
    ).toEqual(["ann-01", "ann-02"]);

    expect(
      filterRecords(records, {
        query: "",
        filter: "gone",
        latestRunDiffs: latestDiffs,
        schema: FIXTURE_SCHEMA,
      }).map((r) => r.record_key),
    ).toEqual(["ann-03"]);

    // C1: After a no-change run, "Değişenler" must be empty
    const afterNoChangeDiffs = deriveLatestRunDiffs(
      events,
      "2026-12-10T10:30:00.000000Z",
    );
    expect(
      filterRecords(records, {
        query: "",
        filter: "changed",
        latestRunDiffs: afterNoChangeDiffs,
        schema: FIXTURE_SCHEMA,
      }),
    ).toEqual([]);
  });

  it("performs Turkish case-insensitive search (İ/ı/Ş/ğ) across record_key and tracked fields while excluding untracked fields", () => {
    const latestDiffs = deriveLatestRunDiffs(events, runTs);

    expect(
      filterRecords(records, {
        query: "istanbul",
        filter: "all",
        latestRunDiffs: latestDiffs,
        schema: FIXTURE_SCHEMA,
      }).map((r) => r.record_key),
    ).toEqual(["ann-01"]);

    expect(
      filterRecords(records, {
        query: "ışık",
        filter: "all",
        latestRunDiffs: latestDiffs,
        schema: FIXTURE_SCHEMA,
      }).map((r) => r.record_key),
    ).toEqual(["ann-02"]);

    expect(
      filterRecords(records, {
        query: "şğüöç",
        filter: "all",
        latestRunDiffs: latestDiffs,
        schema: FIXTURE_SCHEMA,
      }).map((r) => r.record_key),
    ).toEqual(["ann-03"]);

    expect(
      filterRecords(records, {
        query: "ANN-02",
        filter: "all",
        latestRunDiffs: latestDiffs,
        schema: FIXTURE_SCHEMA,
      }).map((r) => r.record_key),
    ).toEqual(["ann-02"]);

    // Untracked views_text must not match when schema is provided
    expect(
      filterRecords(records, {
        query: "gizli izlenme",
        filter: "all",
        latestRunDiffs: latestDiffs,
        schema: FIXTURE_SCHEMA,
      }),
    ).toEqual([]);

    // Works cleanly when schema is omitted
    expect(
      filterRecords(records, {
        query: "istanbul",
        filter: "all",
        latestRunDiffs: latestDiffs,
      }).map((r) => r.record_key),
    ).toEqual(["ann-01"]);
  });
});

describe("groupEventsByRun", () => {
  it("groups change events by run_id in newest-first chronological order even when input is unsorted", () => {
    const events: ChangeEventDTO[] = [
      makeChangeEvent({
        event_id: "evt_r1_a",
        run_id: "run_1",
        record_key: "ann-01",
        created_at: "2026-12-09T09:00:00.000000Z",
      }),
      makeChangeEvent({
        event_id: "evt_r3_b",
        run_id: "run_3",
        record_key: "ann-02",
        created_at: "2026-12-10T11:00:00.000000Z",
      }),
      makeChangeEvent({
        event_id: "evt_r2_a",
        run_id: "run_2",
        record_key: "ann-03",
        created_at: "2026-12-10T10:00:00.000000Z",
      }),
      makeChangeEvent({
        event_id: "evt_r3_a",
        run_id: "run_3",
        record_key: "ann-01",
        created_at: "2026-12-10T11:00:00.000000Z",
      }),
    ];

    const groups = groupEventsByRun(events);
    expect(groups.map((g) => g.runId)).toEqual(["run_3", "run_2", "run_1"]);
    expect(groups[0]?.events.map((e) => e.event_id)).toEqual([
      "evt_r3_b",
      "evt_r3_a",
    ]);
    expect(groups[1]?.createdAt).toBe("2026-12-10T10:00:00.000000Z");
    expect(groupEventsByRun([])).toEqual([]);
  });
});

describe("deriveSourceOperationalState (all 7 operational states + edge cases)", () => {
  it("1. identifies SSE disconnected while preserving underlying source health", () => {
    const detail = makeSourceDetail();
    const state = deriveSourceOperationalState(detail, [], "disconnected");

    expect(state.kind).toBe("sse_disconnected");
    expect(state.isSseDisconnected).toBe(true);
    expect(state.healthState).toBe("healthy");
    expect(state.sourceState).toBe("silent_baseline");
  });

  it("2a. identifies key_drift on first escalation run", () => {
    const kdTs = "2026-12-10T10:00:00.000000Z";
    const detail = makeSourceDetail({
      health_state: "needs_attention",
      is_stale: true,
      consecutive_suspect_runs: 1,
      last_run_at: kdTs,
      last_healthy_at: "2026-12-10T09:00:00.000000Z",
      last_run_status: "needs_attention",
      last_error_message: "key_drift: churn_ratio=1.000",
    });
    const incident = makeChangeEvent({
      event_id: "evt_kd",
      run_id: "run_kd_1",
      record_key: null,
      kind: "incident",
      changed_fields: [],
      before: null,
      after: { reason: "key_drift", churn_ratio: 1.0 },
      quarantined: true,
      created_at: kdTs,
    });

    const state = deriveSourceOperationalState(detail, [incident], "connected");
    expect(state.kind).toBe("key_drift");
    expect(state.sourceState).toBe("key_drift");
    expect(state.isStale).toBe(true);
    expect(state.incident?.reason).toBe("key_drift");
    expect(state.incident?.event?.event_id).toBe("evt_kd");
  });

  it("2b. still recognizes key_drift on a 2nd consecutive key_drift run when no second incident event was persisted", () => {
    const firstKdTs = "2026-12-10T10:00:00.000000Z";
    const secondKdTs = "2026-12-10T10:15:00.000000Z";
    const detail = makeSourceDetail({
      health_state: "needs_attention",
      is_stale: true,
      consecutive_suspect_runs: 2,
      last_run_at: secondKdTs,
      last_healthy_at: "2026-12-10T09:00:00.000000Z",
      last_run_status: "needs_attention",
      last_error_message: "key_drift: churn_ratio=1.000",
    });
    const firstIncident = makeChangeEvent({
      event_id: "evt_kd_1",
      run_id: "run_kd_1",
      record_key: null,
      kind: "incident",
      changed_fields: [],
      before: null,
      after: { reason: "key_drift", churn_ratio: 1.0 },
      quarantined: true,
      created_at: firstKdTs,
    });

    const state = deriveSourceOperationalState(
      detail,
      [firstIncident],
      "connected",
    );
    expect(state.kind).toBe("key_drift");
    expect(state.sourceState).toBe("key_drift");
    expect(state.incident?.reason).toBe("key_drift");
    expect(state.incident?.event?.event_id).toBe("evt_kd_1");
  });

  it("3a. identifies suspect/stale state with consecutive count before escalation", () => {
    const detail = makeSourceDetail({
      health_state: "suspect",
      is_stale: true,
      consecutive_suspect_runs: 2,
      last_run_status: "quarantined",
      last_error_message: "zero_records_not_allowed",
    });

    const state = deriveSourceOperationalState(detail, [], "connected");
    expect(state.kind).toBe("suspect");
    expect(state.sourceState).toBe("suspect");
    expect(state.isStale).toBe(true);
    expect(state.consecutiveSuspectRuns).toBe(2);
    expect(state.suspectEscalationThreshold).toBe(3);
  });

  it("3b. identifies consecutive_suspect_escalation on 3rd and 4th consecutive suspect runs", () => {
    const escalationTs = "2026-12-10T10:30:00.000000Z";
    const fourthRunTs = "2026-12-10T10:45:00.000000Z";
    const escalationEvt = makeChangeEvent({
      event_id: "evt_esc",
      run_id: "run_suspect_3",
      record_key: null,
      kind: "incident",
      changed_fields: [],
      before: null,
      after: {
        reason: "consecutive_suspect_escalation",
        consecutive_suspect_runs: 3,
        detail: "zero_records_not_allowed",
      },
      quarantined: true,
      created_at: escalationTs,
    });

    const detailThird = makeSourceDetail({
      health_state: "needs_attention",
      is_stale: true,
      consecutive_suspect_runs: 3,
      last_run_at: escalationTs,
      last_run_status: "needs_attention",
      last_error_message: "zero_records_not_allowed",
    });
    const stateThird = deriveSourceOperationalState(
      detailThird,
      [escalationEvt],
      "connected",
    );
    expect(stateThird.kind).toBe("consecutive_suspect_escalation");
    expect(stateThird.incident?.reason).toBe("consecutive_suspect_escalation");

    const detailFourth = makeSourceDetail({
      ...detailThird,
      consecutive_suspect_runs: 4,
      last_run_at: fourthRunTs,
    });
    const stateFourth = deriveSourceOperationalState(
      detailFourth,
      [escalationEvt],
      "connected",
    );
    expect(stateFourth.kind).toBe("consecutive_suspect_escalation");
    expect(stateFourth.incident?.reason).toBe("consecutive_suspect_escalation");
  });

  it("4. identifies bulk_rotation when latest run is bulk_summary and returns to healthy after a later no-change run", () => {
    const bulkTs = "2026-12-10T11:00:00.000000Z";
    const bulkEvt = makeChangeEvent({
      event_id: "evt_bulk",
      run_id: "run_bulk",
      record_key: null,
      kind: "bulk_summary",
      changed_fields: [],
      before: null,
      after: {
        reason: "bulk_rotation",
        new_count: 6,
        gone_count: 6,
        changed_count: 1,
      },
      quarantined: false,
      created_at: bulkTs,
    });
    const detail = makeSourceDetail({
      health_state: "healthy",
      is_stale: false,
      last_run_at: bulkTs,
      last_healthy_at: bulkTs,
      last_run_status: "ok",
    });

    const bulkState = deriveSourceOperationalState(
      detail,
      [bulkEvt],
      "connected",
    );
    expect(bulkState.kind).toBe("bulk_rotation");
    expect(bulkState.healthState).toBe("healthy");
    expect(bulkState.bulkSummary).toEqual({
      event: bulkEvt,
      newCount: 6,
      goneCount: 6,
      changedCount: 1,
    });

    const afterNoChange = deriveSourceOperationalState(
      makeSourceDetail({
        ...detail,
        last_run_at: "2026-12-10T11:30:00.000000Z",
        last_healthy_at: "2026-12-10T11:30:00.000000Z",
      }),
      [bulkEvt],
      "connected",
    );
    expect(afterNoChange.kind).toBe("healthy");
    expect(afterNoChange.bulkSummary).toBeNull();
  });

  it("5. identifies silent baseline (baseline_established=true, zero events)", () => {
    const detail = makeSourceDetail({
      baseline_established: true,
      health_state: "healthy",
      active_record_count: 6,
    });

    const state = deriveSourceOperationalState(detail, [], "connected");
    expect(state.kind).toBe("silent_baseline");
    expect(state.isSilentBaseline).toBe(true);
    expect(state.isPreFirstRun).toBe(false);
  });

  it("6. identifies pre-first-run empty state", () => {
    const detail = makeSourceDetail({
      baseline_established: false,
      health_state: "healthy",
      is_stale: false,
      active_record_count: 0,
      last_run_at: null,
      last_healthy_at: null,
      last_run_status: null,
    });

    const state = deriveSourceOperationalState(detail, [], "connected");
    expect(state.kind).toBe("pre_first_run");
    expect(state.isPreFirstRun).toBe(true);
    expect(state.isSilentBaseline).toBe(false);
  });

  it("7a. surfaces fetch_error banner while preserving healthy state (n2)", () => {
    const detail = makeSourceDetail({
      health_state: "healthy",
      is_stale: false,
      last_run_status: "fetch_error",
      last_error_message: "HTTP 503 Service Unavailable",
    });

    const state = deriveSourceOperationalState(detail, [], "connected");
    expect(state.kind).toBe("fetch_error");
    expect(state.sourceState).toBe("fetch_error");
    expect(state.healthState).toBe("healthy");
    expect(state.isStale).toBe(false);
    expect(state.runFailure).toEqual({
      status: "fetch_error",
      errorMessage: "HTTP 503 Service Unavailable",
    });
  });

  it("7b. surfaces interrupted run failure banner while preserving healthy state (n2)", () => {
    const detail = makeSourceDetail({
      health_state: "healthy",
      is_stale: false,
      last_run_status: "interrupted",
      last_error_message: "sandbox_unavailable: Docker sandbox is unavailable",
    });

    const state = deriveSourceOperationalState(detail, [], "connected");
    expect(state.kind).toBe("interrupted");
    expect(state.sourceState).toBe("interrupted");
    expect(state.healthState).toBe("healthy");
    expect(state.isStale).toBe(false);
    expect(state.runFailure).toEqual({
      status: "interrupted",
      errorMessage: "sandbox_unavailable: Docker sandbox is unavailable",
    });
  });

  it("preserves orthogonal SSE disconnect and runFailure alongside needs_attention key_drift", () => {
    const incident = makeChangeEvent({
      event_id: "evt_kd",
      run_id: "run_kd_1",
      record_key: null,
      kind: "incident",
      changed_fields: [],
      before: null,
      after: { reason: "key_drift" },
      quarantined: true,
      created_at: "2026-12-10T10:00:00.000000Z",
    });
    const detail = makeSourceDetail({
      health_state: "needs_attention",
      is_stale: true,
      last_run_at: "2026-12-10T10:20:00.000000Z",
      last_run_status: "fetch_error",
      last_error_message: "Connection refused",
    });

    const state = deriveSourceOperationalState(
      detail,
      [incident],
      "disconnected",
    );
    expect(state.kind).toBe("sse_disconnected");
    expect(state.isSseDisconnected).toBe(true);
    expect(state.sourceState).toBe("key_drift");
    expect(state.incident?.reason).toBe("key_drift");
    expect(state.runFailure).toEqual({
      status: "fetch_error",
      errorMessage: "Connection refused",
    });
  });

  it("ignores a historical key_drift incident from before last_healthy_at when classifying a new needs_attention episode", () => {
    const oldPreRecoveryKd = makeChangeEvent({
      event_id: "evt_old_kd",
      run_id: "run_old_kd",
      record_key: null,
      kind: "incident",
      changed_fields: [],
      before: null,
      after: { reason: "key_drift" },
      quarantined: true,
      created_at: "2026-12-09T08:00:00.000000Z",
    });
    const detail = makeSourceDetail({
      health_state: "needs_attention",
      is_stale: true,
      consecutive_suspect_runs: 3,
      last_healthy_at: "2026-12-10T09:00:00.000000Z",
      last_run_at: "2026-12-10T11:00:00.000000Z",
      last_run_status: "needs_attention",
      last_error_message: "zero_records_not_allowed",
    });

    const state = deriveSourceOperationalState(
      detail,
      [oldPreRecoveryKd],
      "connected",
    );
    expect(state.kind).toBe("consecutive_suspect_escalation");
    expect(state.incident?.reason).toBe("consecutive_suspect_escalation");
    expect(state.incident?.event).toBeNull();
  });

  it("returns localized Turkish health and SSE connection status labels", () => {
    expect(getHealthLabelTr("healthy")).toBe("Sağlıklı");
    expect(getHealthLabelTr("suspect")).toBe("Şüpheli");
    expect(getHealthLabelTr("needs_attention")).toBe("İlgilenmeniz gerekiyor");
    expect(getConnectionStatusLabelTr("connected")).toBe("Canlı");
    expect(getConnectionStatusLabelTr("connecting")).toBe("Bağlanıyor");
    expect(getConnectionStatusLabelTr("disconnected")).toBe("Bağlantı kesildi");
  });

  it("matches formatted Turkish date and integer queries and falls back to record_key when titleField is null", () => {
    const rec = makeRecord({
      record_key: "SCH-2026-99",
      data: {
        id: "SCH-2026-99",
        title: "Kuantum Araştırma Bursu",
        deadline: "2026-12-15",
        stipend: 2200,
        url: "https://example.test/burs",
      },
    });
    const emptyDiffs = deriveLatestRunDiffs([], "2026-12-10T09:00:00.000000Z");

    expect(
      filterRecords([rec], {
        query: "15 Ara",
        filter: "all",
        latestRunDiffs: emptyDiffs,
        schema: FIXTURE_SCHEMA,
      }),
    ).toHaveLength(1);
    expect(
      filterRecords([rec], {
        query: "2.200",
        filter: "all",
        latestRunDiffs: emptyDiffs,
        schema: FIXTURE_SCHEMA,
      }),
    ).toHaveLength(1);
    expect(getRecordTitle(rec, null)).toBe("SCH-2026-99");
  });
});

describe("M2c recordView extensions (m2, m3, m12, D1, D2)", () => {
  it("prefers non-blank FieldDef.label in getFieldLabel and deriveTableColumns (m3)", () => {
    const labeledTitle: FieldDef = {
      name: "title",
      type: "str",
      required: true,
      track_changes: true,
      label: "  Burs Programı  ",
    };
    const blankLabelField: FieldDef = {
      name: "stipend",
      type: "int",
      required: false,
      track_changes: true,
      label: "   ",
    };
    const customLabeledField: FieldDef = {
      name: "monthly_grant",
      type: "int",
      required: false,
      track_changes: true,
      label: "Aylık Destek",
    };

    expect(getFieldLabel(labeledTitle)).toBe("Burs Programı");
    expect(getFieldLabel(blankLabelField)).toBe("Tutar");
    expect(getFieldLabel(customLabeledField)).toBe("Aylık Destek");
    expect(
      getFieldLabel({
        name: "department_code",
        type: "str",
        required: false,
        track_changes: true,
        label: null,
      }),
    ).toBe("Department code");

    const schema: RecordSchema = {
      fields: [
        { name: "id", type: "str", required: true, track_changes: false },
        labeledTitle,
        blankLabelField,
        customLabeledField,
      ],
    };
    const derived = deriveTableColumns(schema, ["id"]);
    expect(derived.titleLabel).toBe("Burs Programı");
    expect(derived.columns.map((c) => c.label)).toEqual([
      "Tutar",
      "Aylık Destek",
    ]);

    // Handles null schema safely for unapproved exploring sources
    const emptyDerived = deriveTableColumns(null, []);
    expect(emptyDerived.titleField).toBeNull();
    expect(emptyDerived.columns).toEqual([]);
  });

  it("honors serverSummary in deriveLatestRunDiffs even when page 1 is truncated, and enforces C1 zero summary when serverSummary is explicitly null (m2)", () => {
    const runTs = "2026-12-10T09:42:00.123456Z";
    const page1Events: ChangeEventDTO[] = [
      makeChangeEvent({
        event_id: "evt_p1_1",
        run_id: "run_big",
        record_key: "ann-01",
        kind: "new",
        changed_fields: [],
        before: null,
        created_at: runTs,
      }),
      makeChangeEvent({
        event_id: "evt_p1_2",
        run_id: "run_big",
        record_key: "ann-02",
        kind: "changed",
        changed_fields: ["stipend"],
        created_at: runTs,
      }),
    ];

    const withServerSummary = deriveLatestRunDiffs(page1Events, runTs, {
      new_count: 30,
      changed_count: 25,
      gone_count: 10,
      total_events: 65,
    });
    expect(withServerSummary.isFromLatestRun).toBe(true);
    expect(withServerSummary.summary).toEqual({
      newCount: 30,
      changedCount: 25,
      goneCount: 10,
      total: 65,
    });
    expect(Object.keys(withServerSummary.byRecordKey).sort()).toEqual([
      "ann-01",
      "ann-02",
    ]);

    // Even when events array is empty, non-null serverSummary sets isFromLatestRun = true
    const serverOnlyDiffs = deriveLatestRunDiffs([], runTs, {
      new_count: 4,
      changed_count: 0,
      gone_count: 1,
      total_events: 5,
    });
    expect(serverOnlyDiffs.isFromLatestRun).toBe(true);
    expect(serverOnlyDiffs.summary).toEqual({
      newCount: 4,
      changedCount: 0,
      goneCount: 1,
      total: 5,
    });

    // Explicit null serverSummary enforces C1 zero summary so stale summaries never appear
    const explicitNullDiffs = deriveLatestRunDiffs(page1Events, runTs, null);
    expect(explicitNullDiffs.isFromLatestRun).toBe(false);
    expect(explicitNullDiffs.byRecordKey).toEqual({});
    expect(explicitNullDiffs.summary).toEqual({
      newCount: 0,
      changedCount: 0,
      goneCount: 0,
      total: 0,
    });
    expect(explicitNullDiffs.latestChangeAt).toBe(runTs);

    // Non-zero serverSummary prefers lastRunAt over stale older-run latestChangeAt
    const newerRunTs = "2026-12-10T12:00:00.000000Z";
    const newerWithOlderEvents = deriveLatestRunDiffs(page1Events, newerRunTs, {
      new_count: 2,
      changed_count: 0,
      gone_count: 0,
      total_events: 2,
    });
    expect(newerWithOlderEvents.isFromLatestRun).toBe(true);
    expect(newerWithOlderEvents.latestChangeAt).toBe(newerRunTs);

    // Zero serverSummary with non-matching events sets isFromLatestRun = false
    const zeroWithOlderEvents = deriveLatestRunDiffs(page1Events, newerRunTs, {
      new_count: 0,
      changed_count: 0,
      gone_count: 0,
      total_events: 0,
    });
    expect(zeroWithOlderEvents.isFromLatestRun).toBe(false);
    expect(zeroWithOlderEvents.latestChangeAt).toBe(runTs);
  });

  it("surfaces sandbox_unavailable operational state while preserving healthy healthState and isStale=false (m12)", () => {
    const detail = makeSourceDetail({
      health_state: "healthy",
      is_stale: false,
      last_run_status: "sandbox_unavailable",
      last_error_message: "Docker daemon is not running",
    });

    const state = deriveSourceOperationalState(detail, [], "connected");
    expect(state.kind).toBe("sandbox_unavailable");
    expect(state.sourceState).toBe("sandbox_unavailable");
    expect(state.healthState).toBe("healthy");
    expect(state.isStale).toBe(false);
    expect(state.runFailure).toEqual({
      status: "sandbox_unavailable",
      errorMessage: "Docker daemon is not running",
    });
  });

  it("derives exact Turkish graduation badge labels honoring D1 and strict D2", () => {
    expect(
      getGraduationBadgeLabelTr({
        graduation_state: "probation",
        extractor_kind: "code",
        probation_verified_runs: 0,
        probation_required_runs: 2,
        latest_explore_state: "approved",
      }),
    ).toBe("Doğrulama 0/2");

    expect(
      getGraduationBadgeLabelTr({
        graduation_state: "probation",
        extractor_kind: "code",
        probation_verified_runs: 1,
        probation_required_runs: 2,
        latest_explore_state: "approved",
      }),
    ).toBe("Doğrulama 1/2");

    // Strict D2: Yapay zekâsız ($0) ONLY when scripted AND extractor_kind === "code"
    expect(
      getGraduationBadgeLabelTr({
        graduation_state: "scripted",
        extractor_kind: "code",
        probation_verified_runs: 2,
        probation_required_runs: 2,
        latest_explore_state: "approved",
      }),
    ).toBe("Yapay zekâsız ($0)");

    expect(
      getGraduationBadgeLabelTr({
        graduation_state: "scripted",
        extractor_kind: "builtin",
        probation_verified_runs: 0,
        probation_required_runs: 2,
        latest_explore_state: null,
      }),
    ).toBeNull();

    expect(
      getGraduationBadgeLabelTr({
        graduation_state: "scripted",
        extractor_kind: null,
        probation_verified_runs: 0,
        probation_required_runs: 2,
        latest_explore_state: null,
      }),
    ).toBeNull();

    // Exploring sub-states
    expect(
      getGraduationBadgeLabelTr({
        graduation_state: "exploring",
        extractor_kind: null,
        probation_verified_runs: 0,
        probation_required_runs: 2,
        latest_explore_state: "running",
      }),
    ).toBe("Sayfa inceleniyor…");

    expect(
      getGraduationBadgeLabelTr({
        graduation_state: "exploring",
        extractor_kind: null,
        probation_verified_runs: 0,
        probation_required_runs: 2,
        latest_explore_state: "awaiting_approval",
      }),
    ).toBe("Onay bekliyor");

    expect(
      getGraduationBadgeLabelTr({
        graduation_state: "exploring",
        extractor_kind: null,
        probation_verified_runs: 0,
        probation_required_runs: 2,
        latest_explore_state: "failed",
      }),
    ).toBe("İnceleme başarısız");

    expect(
      getGraduationBadgeLabelTr({
        graduation_state: "exploring",
        extractor_kind: "code",
        probation_verified_runs: 0,
        probation_required_runs: 2,
        latest_explore_state: "approved",
        schema_locked: true,
      }),
    ).toBe("Yeniden inceleme gerekli");

    // SourceSummaryDTO-shaped object (schema_locked omitted, active_spec_version set) on Canary-failure return
    expect(
      getGraduationBadgeLabelTr({
        graduation_state: "exploring",
        extractor_kind: "code",
        active_spec_version: 1,
        probation_verified_runs: 0,
        probation_required_runs: 2,
        latest_explore_state: "approved",
      }),
    ).toBe("Yeniden inceleme gerekli");

    // Brand-new SourceSummaryDTO-shaped object (active_spec_version: null, schema_locked omitted)
    expect(
      getGraduationBadgeLabelTr({
        graduation_state: "exploring",
        extractor_kind: null,
        active_spec_version: null,
        probation_verified_runs: 0,
        probation_required_runs: 2,
        latest_explore_state: null,
      }),
    ).toBe("İnceleme bekleniyor");

    // Explicit schema_locked: false overrides active_spec_version fallback
    expect(
      getGraduationBadgeLabelTr({
        graduation_state: "exploring",
        extractor_kind: "code",
        active_spec_version: 1,
        probation_verified_runs: 0,
        probation_required_runs: 2,
        latest_explore_state: "rejected",
        schema_locked: false,
      }),
    ).toBe("İnceleme bekleniyor");

    expect(
      getGraduationBadgeLabelTr({
        graduation_state: "exploring",
        extractor_kind: null,
        probation_verified_runs: 0,
        probation_required_runs: 2,
        latest_explore_state: "rejected",
        schema_locked: false,
      }),
    ).toBe("İnceleme bekleniyor");

    expect(
      getGraduationBadgeLabelTr({
        graduation_state: "exploring",
        extractor_kind: null,
        probation_verified_runs: 0,
        probation_required_runs: 2,
        latest_explore_state: null,
      }),
    ).toBe("İnceleme bekleniyor");
  });
});

describe("M3 Turkish formatting helpers (D1, D2)", () => {
  it("formatScheduleInterval formats standard presets and custom durations cleanly in Turkish", () => {
    expect(formatScheduleInterval(60)).toBe("1 dakika");
    expect(formatScheduleInterval(300)).toBe("5 dakika");
    expect(formatScheduleInterval(900)).toBe("15 dakika");
    expect(formatScheduleInterval(1800)).toBe("30 dakika");
    expect(formatScheduleInterval(3600)).toBe("1 saat");
    expect(formatScheduleInterval(10800)).toBe("3 saat");
    expect(formatScheduleInterval(21600)).toBe("6 saat");
    expect(formatScheduleInterval(43200)).toBe("12 saat");
    expect(formatScheduleInterval(86400)).toBe("24 saat");

    expect(formatScheduleInterval(45)).toBe("45 saniye");
    expect(formatScheduleInterval(90)).toBe("1 dakika 30 saniye");
    expect(formatScheduleInterval(5400)).toBe("1 saat 30 dakika");
    expect(formatScheduleInterval(0)).toBe("—");
    expect(formatScheduleInterval(-10)).toBe("—");
    expect(formatScheduleInterval(Number.NaN)).toBe("—");
  });

  it("formatBriefProvenance maps ok, fallback_host, and pending to D2 Turkish labels and tones", () => {
    expect(
      formatBriefProvenance({ status: "ok", model_used: "openrouter/free" }),
    ).toEqual({
      label: "Model özeti",
      tone: "llm",
    });
    expect(
      formatBriefProvenance({ status: "fallback_host", model_used: null }),
    ).toEqual({
      label: "Otomatik özet",
      tone: "fallback",
    });
    expect(
      formatBriefProvenance({ status: "pending", model_used: null }),
    ).toEqual({
      label: "Özet hazırlanıyor…",
      tone: "pending",
    });
  });

  it("formatAlertSeverity returns strict Turkish severity labels", () => {
    expect(formatAlertSeverity("high")).toBe("Yüksek");
    expect(formatAlertSeverity("medium")).toBe("Orta");
    expect(formatAlertSeverity("low")).toBe("Düşük");
  });

  it("formatRelativeSchedule formats upcoming next_run_at timestamps calmly in Turkish", () => {
    const now = new Date("2026-12-11T10:00:00Z");

    expect(formatRelativeSchedule(null, now)).toBe("—");
    expect(formatRelativeSchedule("", now)).toBe("—");
    expect(formatRelativeSchedule("invalid-ts", now)).toBe("—");
    expect(formatRelativeSchedule("2026-12-11T09:55:00Z", now)).toBe("Yakında");
    expect(formatRelativeSchedule("2026-12-11T10:00:45Z", now)).toBe("Yakında");
    expect(formatRelativeSchedule("2026-12-11T10:12:00Z", now)).toBe("12 dk sonra");
    expect(formatRelativeSchedule("2026-12-11T12:00:00Z", now)).toBe("2 saat sonra");
    expect(formatRelativeSchedule("2026-12-12T10:00:00Z", now)).toBe("1 gün sonra");
    expect(formatRelativeSchedule("2026-12-11T10:12:00.123456Z", now)).toBe(
      "12 dk sonra",
    );
  });

  it("re-exports isSafeHttpUrl from recordView for link validation in UI components", () => {
    expect(isSafeHttpUrlFromRecordView).toBe(isSafeHttpUrl);
    expect(isSafeHttpUrlFromRecordView("https://example.edu.tr/burs/1")).toBe(
      true,
    );
    expect(isSafeHttpUrlFromRecordView("javascript:alert(1)")).toBe(false);
  });

  it("localizeApiErrorDetailTr maps real backend English 409/404/400/503 details to Turkish without leaking English or IDs (D1)", () => {
    const cases: Array<[number | null, string, string]> = [
      [
        409,
        "Radar batch run is already in progress for radar 'rad_01'",
        "Bu grup için kontrol zaten sürüyor.",
      ],
      [
        409,
        "Cannot modify Radar 'rad_01' while a batch run is in progress",
        "Toplu kontrol sürerken grup düzenlenemez.",
      ],
      [
        409,
        "Cannot delete Radar 'rad_01' while a batch run is in progress",
        "Toplu kontrol sürerken grup silinemez.",
      ],
      [
        409,
        "Cannot detach source 'src_1' while Radar 'rad_01' has an active batch run",
        "İlgili grupta toplu kontrol sürerken kaynak üyeliği değiştirilemez.",
      ],
      [404, "Brief not found: 'brf_99'", "İlgili kayıt artık mevcut değil."],
      [
        404,
        "ChangeEvent not found: 'evt_99'",
        "İlgili kayıt artık mevcut değil.",
      ],
      [404, "Record not found for source 'src_1'", "İlgili kayıt artık mevcut değil."],
      [404, "Alert not found: 'alt_99'", "Uyarı artık mevcut değil."],
      [404, "Feedback not found: 'fbk_99'", "Geri bildirim kaydı bulunamadı."],
      [404, "Radar not found: 'rad_99'", "Seçili grup bulunamadı."],
      [404, "Source not found: 'src_99'", "Seçili kaynak bulunamadı."],
      [
        400,
        "Invalid cursor value",
        "Sayfa bilgisi geçersiz; liste yenilenerek tekrar denenebilir.",
      ],
      [
        503,
        "Database is not initialized",
        "Yerel servis henüz hazır değil; biraz sonra yeniden deneyin.",
      ],
      [
        null,
        "Failed to fetch",
        "Yerel sunucuya ulaşılamadı; bağlantıyı kontrol edin.",
      ],
      [500, "Unexpected internal scheduler crash", "İşlem tamamlanamadı."],
    ];

    for (const [status, detail, expected] of cases) {
      const actual = localizeApiErrorDetailTr(
        status,
        detail,
        "İşlem tamamlanamadı.",
      );
      expect(actual).toBe(expected);
      expect(actual).not.toMatch(
        /\b(Brief|Analyst|Scheduler|Alert|ChangeEvent|batch run|not found|rad_|brf_|evt_|alt_|fbk_|src_)\b/i,
      );
    }
  });
});

describe("M4a Slice 1 manual_rebaseline exclusion (C9) and Turkish error localization", () => {
  it("excludes manual_rebaseline incident events from getLatestActiveIncident, deriveLatestRunDiffs, and deriveSourceOperationalState (C9)", () => {
    const oldKdTs = "2026-12-10T09:00:00.000000Z";
    const rebaselineTs = "2026-12-10T10:30:00.000000Z";

    const rebaselineEvent = makeChangeEvent({
      event_id: "evt_rebaseline",
      run_id: "run_rebaseline",
      record_key: null,
      kind: "incident",
      changed_fields: [],
      before: null,
      after: {
        reason: "manual_rebaseline",
        archived_count: 6,
        new_baseline_count: 8,
      },
      quarantined: false,
      created_at: rebaselineTs,
    });
    const priorKeyDriftEvent = makeChangeEvent({
      event_id: "evt_old_kd",
      run_id: "run_old_kd",
      record_key: null,
      kind: "incident",
      changed_fields: [],
      before: null,
      after: { reason: "key_drift", churn_ratio: 1.0 },
      quarantined: true,
      created_at: oldKdTs,
    });

    expect(getIncidentReason(rebaselineEvent)).toBe("manual_rebaseline");
    expect(parseManualRebaselineCounts(rebaselineEvent)).toEqual({
      archivedCount: 6,
      newBaselineCount: 8,
    });
    expect(
      parseManualRebaselineCounts(
        makeChangeEvent({
          kind: "incident",
          after: { reason: "manual_rebaseline", archived_count: -2, new_baseline_count: "bad" },
        }),
      ),
    ).toEqual({
      archivedCount: 0,
      newBaselineCount: 0,
    });

    // Freshly rebaselined source MUST derive healthy and never treat manual_rebaseline as active incident
    const healthyAfterRebaseline = makeSourceDetail({
      health_state: "healthy",
      is_stale: false,
      baseline_established: true,
      active_record_count: 8,
      consecutive_suspect_runs: 0,
      last_run_at: rebaselineTs,
      last_healthy_at: rebaselineTs,
      last_run_status: "ok",
      last_error_message: null,
    });

    expect(
      getLatestActiveIncident([rebaselineEvent, priorKeyDriftEvent], rebaselineTs),
    ).toBeNull();
    expect(getLatestActiveIncident([rebaselineEvent], null)).toBeNull();

    const diffs = deriveLatestRunDiffs(
      [rebaselineEvent, priorKeyDriftEvent],
      rebaselineTs,
    );
    expect(diffs.latestIncident?.event_id).toBe("evt_old_kd");
    expect(diffs.latestIncidentFromLatestRun).toBe(false);

    const healthyState = deriveSourceOperationalState(
      healthyAfterRebaseline,
      [rebaselineEvent, priorKeyDriftEvent],
      "connected",
    );
    expect(healthyState.kind).toBe("healthy");
    expect(healthyState.sourceState).toBe("healthy");
    expect(healthyState.incident).toBeNull();

    // Even if a source later enters needs_attention with only a manual_rebaseline event present,
    // manual_rebaseline is NEVER selected as active incident or classified as unknown/key_drift.
    const laterAttentionDetail = makeSourceDetail({
      health_state: "needs_attention",
      is_stale: true,
      consecutive_suspect_runs: 3,
      last_run_at: "2026-12-10T11:30:00.000000Z",
      last_healthy_at: rebaselineTs,
      last_run_status: "needs_attention",
      last_error_message: "zero_records_not_allowed",
    });

    const laterAttentionState = deriveSourceOperationalState(
      laterAttentionDetail,
      [rebaselineEvent],
      "connected",
    );
    expect(laterAttentionState.kind).toBe("consecutive_suspect_escalation");
    expect(laterAttentionState.incident?.event).toBeNull();
    expect(laterAttentionState.incident?.reason).toBe(
      "consecutive_suspect_escalation",
    );
  });

  it("localizes manual rebaseline 502, 422, 409, and 503 backend errors into calm Turkish without leaking English", () => {
    const cases: Array<[number | null, string, string]> = [
      [
        502,
        "ConnectTimeout: 127.0.0.1:8765 timed out",
        "Kaynak sayfasına şu anda ulaşılamadı; mevcut kayıtlar korundu.",
      ],
      [
        502,
        "Live fetch failed during rebaseline for source 'src_1'",
        "Kaynak sayfasına şu anda ulaşılamadı; mevcut kayıtlar korundu.",
      ],
      [
        422,
        "Rebaseline extracted 0 records and source does not allow empty results",
        "Güncel sayfa beklenen kayıt biçimini karşılamadı; mevcut kayıtlar korundu.",
      ],
      [
        422,
        "Rebaseline extracted 1 record(s), below expectations.min_records (3)",
        "Güncel sayfa beklenen kayıt biçimini karşılamadı; mevcut kayıtlar korundu.",
      ],
      [
        422,
        "Rebaseline fill rate (0.500) is below expectations.min_fill_rate (0.800)",
        "Güncel sayfa beklenen kayıt biçimini karşılamadı; mevcut kayıtlar korundu.",
      ],
      [
        422,
        "Validation failed: missing required field 'title'",
        "Güncel sayfa beklenen kayıt biçimini karşılamadı; mevcut kayıtlar korundu.",
      ],
      [
        422,
        "Extractor failed with status=extract_error",
        "Güncel sayfa beklenen kayıt biçimini karşılamadı; mevcut kayıtlar korundu.",
      ],
      [
        409,
        "Source 'src_1' is in 'exploring' state and cannot be rebaselined",
        "Kaynak inceleme aşamasındayken başlangıç listesi yenilenemez.",
      ],
      [
        409,
        "Source 'src_1' is in 'confirmed_drift' state and cannot be rebaselined while repair is active",
        "Otomatik onarım sürerken başlangıç listesi yenilenemez; işlem tamamlanınca yeniden deneyin.",
      ],
      [
        409,
        "Source 'src_1' is in 'repairing' state and cannot be rebaselined while repair is active",
        "Otomatik onarım sürerken başlangıç listesi yenilenemez; işlem tamamlanınca yeniden deneyin.",
      ],
      [
        409,
        "A run is already in progress for source 'src_1'",
        "Bu kaynak için kontrol zaten sürüyor.",
      ],
      [
        503,
        "sandbox_unavailable: Docker daemon offline",
        "Çıkarıcı ortamı şu anda kullanılamıyor; mevcut kayıtlar korundu.",
      ],
      [
        503,
        "Sandbox runner is not configured or unavailable",
        "Çıkarıcı ortamı şu anda kullanılamıyor; mevcut kayıtlar korundu.",
      ],
    ];

    for (const [status, detail, expected] of cases) {
      const actual = formatRebaselineErrorMessage(
        status,
        detail,
        "Başlangıç listesi yenilenemedi.",
      );
      expect(actual).toBe(expected);
      expect(actual).not.toMatch(
        /\b(rebaseline|confirmed_drift|repairing|exploring|sandbox|fill_rate|min_records|src_|Validation|Extractor|ConnectTimeout)\b/i,
      );
    }
  });
});

describe("M4a Slice 2 self-healing states, repair eligibility, and scoped error localization (m2/W3)", () => {
  it("derives distinct confirmed_drift, repairing, and probation operational states", () => {
    for (const state of ["confirmed_drift", "repairing", "probation"] as const) {
      const detail = makeSourceDetail({
        health_state: state,
        is_stale: true,
      });
      const op = deriveSourceOperationalState(detail, [], "connected");
      expect(op.sourceState).toBe(state);
      expect(op.kind).toBe(state);
    }
  });

  it("evaluates isRepairExhausted, getRepairAttemptNumber, and canShowManualRepairButton (C8, m8)", () => {
    const failedAttempt = {
      attempt_id: "rpr_1",
      from_spec_version: 1,
      to_spec_version: null,
      trigger_reason: "extract_error" as const,
      attempt_number: 2,
      status: "exhausted" as const,
      shadow_overlap_score: null,
      shadow_fill_rate: 0.0,
      shadow_record_count: 0,
      model: "test/repair:free",
      detail: "raw_internal_error_never_shown",
      llm_calls: 2,
      total_tokens: 1500,
      duration_ms: 420,
      started_at: "2026-12-11T10:00:00Z",
      finished_at: "2026-12-11T10:00:01Z",
    };

    expect(
      isRepairExhausted(
        makeSourceDetail({
          health_state: "needs_attention",
          repair_attempts_for_incident: 2,
          latest_repair_attempt: failedAttempt,
        }),
      ),
    ).toBe(true);
    expect(
      isRepairExhausted(
        makeSourceDetail({
          health_state: "healthy",
          repair_attempts_for_incident: 0,
          latest_repair_attempt: failedAttempt,
        }),
      ),
    ).toBe(false);

    expect(
      getRepairAttemptNumber(
        makeSourceDetail({
          repair_attempts_for_incident: 0,
          latest_repair_attempt: { ...failedAttempt, status: "running", attempt_number: 2 },
        }),
      ),
    ).toBe(2);
    expect(
      getRepairAttemptNumber(
        makeSourceDetail({
          repair_attempts_for_incident: 1,
          latest_repair_attempt: null,
        }),
      ),
    ).toBe(1);
    expect(
      getRepairAttemptNumber(
        makeSourceDetail({
          repair_attempts_for_incident: 2,
          latest_repair_attempt: null,
        }),
      ),
    ).toBe(2);

    expect(
      canShowManualRepairButton(
        makeSourceDetail({ extractor_kind: "code", health_state: "needs_attention" }),
        true,
      ),
    ).toBe(true);
    expect(
      canShowManualRepairButton(
        makeSourceDetail({ extractor_kind: "code", health_state: "suspect" }),
        true,
      ),
    ).toBe(true);
    expect(
      canShowManualRepairButton(
        makeSourceDetail({ extractor_kind: "code", health_state: "needs_attention" }),
        false,
      ),
    ).toBe(false);
    expect(
      canShowManualRepairButton(
        makeSourceDetail({ extractor_kind: "builtin", health_state: "needs_attention" }),
        true,
      ),
    ).toBe(false);
    expect(
      canShowManualRepairButton(
        makeSourceDetail({ extractor_kind: "code", health_state: "repairing" }),
        true,
      ),
    ).toBe(false);
    expect(
      canShowManualRepairButton(
        makeSourceDetail({ extractor_kind: "code", health_state: "healthy" }),
        true,
      ),
    ).toBe(false);
  });

  it("keeps localizeApiErrorDetailTr free of rebaseline-specific leakage on non-rebaseline 502/409/422 errors (M4a-1 m2 / Opus W3)", () => {
    const generic502 = localizeApiErrorDetailTr(
      502,
      "Upstream proxy bad gateway",
      "İşlem tamamlanamadı.",
    );
    expect(generic502).toBe(
      "Uzak sunucudan geçersiz yanıt alındı; biraz sonra yeniden deneyin.",
    );
    expect(generic502).not.toContain("mevcut kayıtlar korundu");
    expect(generic502).not.toContain("başlangıç listesi");

    const runRepairConflict = localizeApiErrorDetailTr(
      409,
      "Source 'src_1' is currently in 'repairing' state",
      "Kontrol başlatılamadı.",
    );
    expect(runRepairConflict).toBe(
      "Otomatik onarım sürerken bu işlem başlatılamaz; işlem tamamlanınca yeniden deneyin.",
    );
    expect(runRepairConflict).not.toContain("başlangıç listesi");

    const runAlreadyShort = localizeApiErrorDetailTr(
      409,
      "Run already in progress for source 'src_1'",
      "Kontrol başlatılamadı.",
    );
    expect(runAlreadyShort).toBe("Bu kaynak için kontrol zaten sürüyor.");

    const generic422 = localizeApiErrorDetailTr(
      422,
      "min_records must be >= 1",
      "Kayıt başarısız.",
    );
    expect(generic422).toBe(
      "Girilen bilgiler geçersiz; alanları kontrol edip yeniden deneyin.",
    );
    expect(generic422).not.toContain("mevcut kayıtlar korundu");
  });

  it("formatRepairErrorMessage maps 400/409/503 /repair errors into calm Turkish without leaking English", () => {
    const cases: Array<[number | null, string, string]> = [
      [
        400,
        "Builtin extractors cannot be automatically repaired",
        "Yerleşik çıkarıcılar için otomatik onarım kullanılamaz.",
      ],
      [
        503,
        "Automatic repair is unavailable because no LLM is configured",
        "Dil modeli yapılandırılmadığı için otomatik onarım şu anda kullanılamıyor.",
      ],
      [
        409,
        "Daily repair limit reached for source 'src_1' (4/4 repair attempts today)",
        "Bu kaynak için günlük otomatik onarım sınırına ulaşıldı; yarın tekrar deneyebilir veya kaynağı yeniden inceleyebilirsiniz.",
      ],
      [
        409,
        "Source 'src_1' is already in 'repairing' state",
        "Bu kaynak için otomatik onarım zaten sürüyor.",
      ],
      [
        409,
        "Source 'src_1' is 'healthy' and does not need repair",
        "Kaynak şu anda onarım gerektirmiyor.",
      ],
      [
        409,
        "Source 'src_1' is in 'exploring' state and cannot be repaired",
        "Kaynak inceleme aşamasındayken otomatik onarım başlatılamaz.",
      ],
      [
        409,
        "No stored snapshot available for repair on source 'src_1'",
        "Onarım için kayıtlı sayfa örneği bulunamadı; önce yeni bir kontrol çalıştırın.",
      ],
      [
        409,
        "Run already in progress for source 'src_1'",
        "Bu kaynak için kontrol zaten sürüyor; bitince yeniden deneyin.",
      ],
    ];

    for (const [status, detail, expected] of cases) {
      const actual = formatRepairErrorMessage(status, detail);
      expect(actual).toBe(expected);
      expect(actual).not.toMatch(
        /\b(Builtin|LLM|daily|repair|confirmed_drift|repairing|healthy|exploring|snapshot|src_)\b/i,
      );
    }
  });
});


describe("deriveTableColumns list-like fields", () => {
  it("does not pick a tags field as the row title", () => {
    const derived = deriveTableColumns(
      {
        fields: [
          { name: "text", type: "str", required: true, track_changes: true, label: null },
          { name: "author", type: "str", required: true, track_changes: true, label: null },
          { name: "tags", type: "str", required: true, track_changes: true, label: null },
        ],
      },
      ["text", "author"],
      "tr",
    );
    expect(derived.titleField?.name).toBe("text");
    expect(derived.columns.map((column) => column.name)).toEqual(["author", "tags"]);
  });

  it("titles records by the name in their key instead of the next text field", () => {
    const field = (name: string, type: "str" | "date") => ({
      name, type, required: true, track_changes: true, label: null,
    });
    const calendar = deriveTableColumns(
      { fields: [field("exam_name", "str"), field("exam_date", "date"), field("application_dates", "str")] },
      ["exam_name"],
      "tr",
    );
    expect(calendar.titleField?.name).toBe("exam_name");
    expect(calendar.columns.map((column) => column.name)).toEqual(["exam_date", "application_dates"]);

    const notices = deriveTableColumns(
      { fields: [field("baslik", "str"), field("tarih", "date")] },
      ["baslik", "tarih"],
      "tr",
    );
    expect(notices.titleField?.name).toBe("baslik");
    expect(notices.columns.map((column) => column.name)).toEqual(["tarih"]);
  });
});

describe("keyRepeatsTitle", () => {
  it("sees through different spaces, but not different words", () => {
    expect(keyRepeatsTitle("Sınav 2026 Tarım\u001f2026-10-15", "Sınav 2026\u00a0Tarım")).toBe(true);
    expect(keyRepeatsTitle("ann-17", "Sınav 2026 Tarım")).toBe(false);
  });
});
