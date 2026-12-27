import "@testing-library/jest-dom/vitest";

import { useState } from "react";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { formatDateTr, formatTimestampTr } from "../lib/format";
import {
  deriveLatestRunDiffs,
  deriveSourceOperationalState,
  filterRecords,
  type ChangeEventDTO,
  type RecordDTO,
  type RecordSchema,
  type RecordsFilterMode,
  type SourceDetailDTO,
} from "../lib/recordView";
import { markTurnover } from "../lib/radarMarks";
import { RecordsTable } from "./RecordsTable";
import { RecordsToolbar, deriveRecordsFilterCounts } from "./RecordsToolbar";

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

const FIXED_NOW = new Date("2026-12-10T11:00:00Z");
const V1_TS = "2026-12-09T08:00:00.000000Z";
const V2_TS = "2026-12-10T09:42:00.123456Z";
const V3_NO_CHANGE_TS = "2026-12-10T10:30:00.000000Z";

function makeSourceDetail(
  overrides: Partial<SourceDetailDTO> = {},
): SourceDetailDTO {
  return {
    source_id: "src_burs",
    name: "Burs duyuruları",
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
    last_run_at: V2_TS,
    last_healthy_at: V2_TS,
    last_run_status: "ok",
    radar_id: null,
    schedule_enabled: false,
    schedule_interval_s: 3600,
    notify_on_gone: false,
    next_run_at: null,
    consecutive_fetch_errors: 0,
    last_error_message: null,
    record_key: ["id"],
    record_schema: FIXTURE_SCHEMA,
    schema_locked: true,
    latest_run_summary: null,
    latest_probation_failure: null,
    repair_attempts_for_incident: 0,
    latest_repair_attempt: null,
    ...overrides,
  };
}

function makeRecord(overrides: Partial<RecordDTO> = {}): RecordDTO {
  const key = overrides.record_key ?? "SCH-2026-01";
  return {
    record_key: key,
    data: {
      id: key,
      title: "Lisansüstü Robotik Bursu",
      deadline: "2026-10-15",
      stipend: 2200,
      url: `http://127.0.0.1:8765/announcements/${key}`,
      views_text: "142 görüntülenme",
    },
    status: "active",
    first_seen: V1_TS,
    last_seen: V2_TS,
    ...overrides,
  };
}

function makeChangeEvent(
  overrides: Partial<ChangeEventDTO> = {},
): ChangeEventDTO {
  return {
    event_id: "evt_01",
    source_id: "src_burs",
    run_id: "run_v2",
    record_key: "SCH-2026-02",
    kind: "changed",
    changed_fields: ["stipend"],
    before: {
      id: "SCH-2026-02",
      title: "Temiz Enerji Araştırma Desteği",
      deadline: "2026-10-30",
      stipend: 1500,
      url: "http://127.0.0.1:8765/announcements/SCH-2026-02",
    },
    after: {
      id: "SCH-2026-02",
      title: "Temiz Enerji Araştırma Desteği",
      deadline: "2026-10-30",
      stipend: 1850,
      url: "http://127.0.0.1:8765/announcements/SCH-2026-02",
    },
    quarantined: false,
    created_at: V2_TS,
    ...overrides,
  };
}

const V2_RECORDS: readonly RecordDTO[] = [
  makeRecord({
    record_key: "SCH-2026-07",
    data: {
      id: "SCH-2026-07",
      title: "Kuantum Ağları Bursu",
      deadline: "2026-12-15",
      stipend: 2600,
      url: "https://burs.example.org/announcements/SCH-2026-07",
      views_text: "88 görüntülenme",
    },
    first_seen: V2_TS,
    last_seen: V2_TS,
  }),
  makeRecord({
    record_key: "SCH-2026-02",
    data: {
      id: "SCH-2026-02",
      title: "Temiz Enerji Araştırma Desteği",
      deadline: "2026-10-30",
      stipend: 1850,
      url: "http://127.0.0.1:8765/announcements/SCH-2026-02",
      views_text: "210 görüntülenme",
    },
  }),
  makeRecord({
    record_key: "SCH-2026-04",
    data: {
      id: "SCH-2026-04",
      title: "Dağıtık Sistemler Doktora Ödülü",
      deadline: "2026-12-01",
      stipend: 2400,
      url: "http://127.0.0.1:8765/announcements/SCH-2026-04",
      views_text: "95 görüntülenme",
    },
  }),
  makeRecord({
    record_key: "SCH-2026-01",
    data: {
      id: "SCH-2026-01",
      title: "Lisansüstü Robotik Bursu",
      deadline: "2026-10-15",
      stipend: 2200,
      url: "http://127.0.0.1:8765/announcements/SCH-2026-01",
      views_text: "142 görüntülenme",
    },
  }),
  makeRecord({
    record_key: "SCH-2026-06",
    data: {
      id: "SCH-2026-06",
      title: "Kentsel Sürdürülebilirlik Bursu",
      deadline: "2026-11-25",
      stipend: 1400,
      url: "http://127.0.0.1:8765/announcements/SCH-2026-06",
      views_text: "312 görüntülenme",
    },
    status: "gone",
    last_seen: V1_TS,
  }),
];

const V2_EVENTS: readonly ChangeEventDTO[] = [
  makeChangeEvent({
    event_id: "evt_new",
    record_key: "SCH-2026-07",
    kind: "new",
    changed_fields: [],
    before: null,
    after: V2_RECORDS[0]?.data ?? null,
    created_at: V2_TS,
  }),
  makeChangeEvent({
    event_id: "evt_chg_stipend",
    record_key: "SCH-2026-02",
    kind: "changed",
    changed_fields: ["stipend"],
    before: {
      id: "SCH-2026-02",
      title: "Temiz Enerji Araştırma Desteği",
      deadline: "2026-10-30",
      stipend: 1500,
      url: "http://127.0.0.1:8765/announcements/SCH-2026-02",
    },
    after: V2_RECORDS[1]?.data ?? null,
    created_at: V2_TS,
  }),
  makeChangeEvent({
    event_id: "evt_chg_deadline",
    record_key: "SCH-2026-04",
    kind: "changed",
    changed_fields: ["deadline"],
    before: {
      id: "SCH-2026-04",
      title: "Dağıtık Sistemler Doktora Ödülü",
      deadline: "2026-11-15",
      stipend: 2400,
      url: "http://127.0.0.1:8765/announcements/SCH-2026-04",
    },
    after: V2_RECORDS[2]?.data ?? null,
    created_at: V2_TS,
  }),
  makeChangeEvent({
    event_id: "evt_gone",
    record_key: "SCH-2026-06",
    kind: "gone",
    changed_fields: [],
    before: V2_RECORDS[4]?.data ?? null,
    after: null,
    created_at: V2_TS,
  }),
];

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("RecordsTable", () => {
  it("renders calm baseline records in desktop table and mobile cards with zero accent bars and views_text hidden", () => {
    const detail = makeSourceDetail({ last_run_at: V1_TS, last_healthy_at: V1_TS });
    const records = [V2_RECORDS[3]!, V2_RECORDS[1]!];
    const diffs = deriveLatestRunDiffs([], detail.last_run_at);
    const opState = deriveSourceOperationalState(detail, [], "connected");

    const { container } = render(
      <RecordsTable
        detail={detail}
        records={records}
        latestRunDiffs={diffs}
        operationalState={opState}
        now={FIXED_NOW}
      />,
    );

    // Zero inline style attributes
    expect(container.querySelectorAll("[style]")).toHaveLength(0);

    // Desktop table headers: schema-driven tracked columns + İlk görülme + sr-only Bağlantı
    const table = screen.getByRole("table");
    const headers = within(table).getAllByRole("columnheader");
    expect(headers.map((th) => th.textContent?.trim())).toEqual([
      "Başlık",
      "Son başvuru",
      "Tutar",
      "İlk görülme",
      "Bağlantı",
    ]);

    // views_text (track_changes: false) must never appear anywhere
    expect(container.textContent).not.toContain("views_text");
    expect(container.textContent).not.toContain("142 görüntülenme");
    expect(container.textContent).not.toContain("210 görüntülenme");

    // Zero accent bars or diff indicators on baseline
    expect(container.querySelectorAll('[data-accent="mark"]')).toHaveLength(0);
    expect(container.querySelectorAll(".diff-inline")).toHaveLength(0);
    expect(container.querySelectorAll(".row-state")).toHaveLength(0);

    // Desktop rows formatted in tr-TR
    const tableRows = within(table).getAllByRole("row").slice(1);
    expect(tableRows).toHaveLength(2);
    expect(tableRows[0]).toHaveTextContent("Lisansüstü Robotik Bursu");
    expect(tableRows[0]).toHaveTextContent("SCH-2026-01");
    expect(tableRows[0]).toHaveTextContent("15 Eki 2026");
    expect(tableRows[0]).toHaveTextContent("2.200");
    expect(tableRows[0]).toHaveTextContent(formatDateTr(V1_TS));

    const stipendCell = tableRows[0]?.querySelector("td.col-num");
    expect(stipendCell).not.toBeNull();
    expect(stipendCell).toHaveClass("num");

    const link = within(tableRows[0]!).getByRole("link");
    expect(link).toHaveAttribute(
      "href",
      "http://127.0.0.1:8765/announcements/SCH-2026-01",
    );
    expect(link).toHaveAttribute("target", "_blank");
    expect(link).toHaveAttribute("rel", "noopener noreferrer");

    // Mobile cards parity
    const cardsList = container.querySelector("ul.cards");
    expect(cardsList).not.toBeNull();
    const cards = within(cardsList as HTMLElement).getAllByRole("listitem");
    expect(cards).toHaveLength(2);
    expect(cards[0]).toHaveTextContent("Lisansüstü Robotik Bursu");
    expect(cards[0]).toHaveTextContent("SCH-2026-01");
    expect(cards[0]).toHaveTextContent("Son başvuru");
    expect(cards[0]).toHaveTextContent("15 Eki 2026");
    expect(cards[0]).toHaveTextContent("Tutar");
    expect(cards[0]).toHaveTextContent("2.200");
    expect(within(cards[0]!).getByRole("link")).toHaveAttribute(
      "href",
      "http://127.0.0.1:8765/announcements/SCH-2026-01",
    );
  });

  it("renders v1 -> v2 diffs (new, changed inline old -> new, gone struck-through) identically across table and mobile cards", () => {
    const detail = makeSourceDetail({ last_run_at: V2_TS, last_healthy_at: V2_TS });
    const diffs = deriveLatestRunDiffs(V2_EVENTS, detail.last_run_at);
    const opState = deriveSourceOperationalState(detail, V2_EVENTS, "connected");

    const { container } = render(
      <RecordsTable
        detail={detail}
        records={V2_RECORDS}
        latestRunDiffs={diffs}
        operationalState={opState}
        now={FIXED_NOW}
      />,
    );

    expect(diffs.isFromLatestRun).toBe(true);

    const table = screen.getByRole("table");
    const cardsList = container.querySelector("ul.cards") as HTMLElement;

    // 1. New row: 2px --mark accent + Yeni state marker
    const newRow = table.querySelector('tr[data-record-key="SCH-2026-07"]');
    const newCard = cardsList.querySelector('li[data-record-key="SCH-2026-07"]');
    for (const el of [newRow, newCard]) {
      expect(el).not.toBeNull();
      expect(el).toHaveAttribute("data-accent", "mark");
      expect(el).toHaveAttribute("data-diff", "new");
      expect(el).toHaveTextContent("Yeni");
      expect(el?.querySelector(".diff-dot")).not.toBeNull();
    }
    expect(newRow).toHaveClass("row--new");
    expect(newCard).toHaveClass("card--new");

    // 2. Changed stipend row: 2px --mark accent + Değişti + inline 1.500 → 1.850
    const chgStipendRow = table.querySelector('tr[data-record-key="SCH-2026-02"]');
    const chgStipendCard = cardsList.querySelector('li[data-record-key="SCH-2026-02"]');
    for (const el of [chgStipendRow, chgStipendCard]) {
      expect(el).not.toBeNull();
      expect(el).toHaveAttribute("data-accent", "mark");
      expect(el).toHaveAttribute("data-diff", "changed");
      expect(el).toHaveTextContent("Değişti");
      const diffSpan = el?.querySelector(".diff-inline");
      expect(diffSpan).not.toBeNull();
      expect(diffSpan?.querySelector("del.diff-old")).toHaveTextContent("1.500");
      expect(diffSpan?.querySelector(".diff-new")).toHaveTextContent("1.850");
      expect(diffSpan).toHaveTextContent("1.500 → 1.850");
    }

    // 3. Changed deadline row: inline 15 Kas 2026 → 1 Ara 2026
    const chgDeadlineRow = table.querySelector('tr[data-record-key="SCH-2026-04"]');
    const chgDeadlineCard = cardsList.querySelector('li[data-record-key="SCH-2026-04"]');
    for (const el of [chgDeadlineRow, chgDeadlineCard]) {
      expect(el).not.toBeNull();
      expect(el).toHaveAttribute("data-accent", "mark");
      const diffSpan = el?.querySelector(".diff-inline");
      expect(diffSpan?.querySelector("del.diff-old")).toHaveTextContent("15 Kas 2026");
      expect(diffSpan?.querySelector(".diff-new")).toHaveTextContent("1 Ara 2026");
    }

    // 4. Unchanged row: zero accent, zero diff
    const unchangedRow = table.querySelector('tr[data-record-key="SCH-2026-01"]');
    const unchangedCard = cardsList.querySelector('li[data-record-key="SCH-2026-01"]');
    for (const el of [unchangedRow, unchangedCard]) {
      expect(el).not.toBeNull();
      expect(el).not.toHaveAttribute("data-accent");
      expect(el?.querySelector(".diff-inline")).toBeNull();
      expect(el?.querySelector(".row-state")).toBeNull();
    }

    // 5. Gone row: muted struck-through title + Kalktı icon & label, zero --mark accent
    const goneRow = table.querySelector('tr[data-record-key="SCH-2026-06"]');
    const goneCard = cardsList.querySelector('li[data-record-key="SCH-2026-06"]');
    for (const el of [goneRow, goneCard]) {
      expect(el).not.toBeNull();
      expect(el).not.toHaveAttribute("data-accent");
      expect(el).toHaveAttribute("data-status", "gone");
      expect(el?.querySelector("s.row-title--gone")).toHaveTextContent(
        "Kentsel Sürdürülebilirlik Bursu",
      );
      const goneBadge = el?.querySelector(".row-state--gone");
      expect(goneBadge).not.toBeNull();
      expect(goneBadge?.querySelector("svg.i")).not.toBeNull();
      expect(goneBadge).toHaveTextContent("Kalktı");
    }
    expect(goneRow).toHaveClass("row--gone");
    expect(goneCard).toHaveClass("card--gone");
  });

  it("enforces Fable C1 after a newer no-change run: zero row accent bars, zero inline diffs, no 'Son kontrolde', and muted 'Son değişiklik' link", () => {
    const detail = makeSourceDetail({
      last_run_at: V3_NO_CHANGE_TS,
      last_healthy_at: V3_NO_CHANGE_TS,
    });
    const diffs = deriveLatestRunDiffs(V2_EVENTS, detail.last_run_at);
    const opState = deriveSourceOperationalState(detail, V2_EVENTS, "connected");
    const onOpenChanges = vi.fn();

    expect(diffs.isFromLatestRun).toBe(false);
    expect(diffs.latestChangeAt).toBe(V2_TS);

    const { container } = render(
      <>
        <RecordsToolbar
          query=""
          onQueryChange={vi.fn()}
          filter="all"
          onFilterChange={vi.fn()}
          counts={deriveRecordsFilterCounts(V2_RECORDS, diffs)}
          latestRunDiffs={diffs}
          onOpenChanges={onOpenChanges}
          now={FIXED_NOW}
        />
        <RecordsTable
          detail={detail}
          records={V2_RECORDS}
          latestRunDiffs={diffs}
          operationalState={opState}
          now={FIXED_NOW}
        />
      </>,
    );

    // Table + cards: zero --mark accents, zero inline diffs, zero Yeni/Değişti badges
    expect(container.querySelectorAll('[data-accent="mark"]')).toHaveLength(0);
    expect(container.querySelectorAll(".row--new, .row--changed, .card--new, .card--changed")).toHaveLength(0);
    expect(container.querySelectorAll(".diff-inline")).toHaveLength(0);
    expect(container.textContent).not.toContain("1.500 → 1.850");
    expect(container.textContent).not.toContain("Son kontrolde");

    // Current values still render normally and gone row stays struck-through
    const table = screen.getByRole("table");
    const stipendRow = table.querySelector('tr[data-record-key="SCH-2026-02"]');
    expect(stipendRow).toHaveTextContent("1.850");
    const goneRow = table.querySelector('tr[data-record-key="SCH-2026-06"]');
    expect(goneRow?.querySelector("s.row-title--gone")).toHaveTextContent(
      "Kentsel Sürdürülebilirlik Bursu",
    );

    // Toolbar shows muted historical summary button that jumps to Değişiklikler
    const expectedTime = formatTimestampTr(V2_TS, FIXED_NOW);
    const historicalBtn = screen.getByRole("button", {
      name: `Son değişiklik ${expectedTime}`,
    });
    expect(historicalBtn).toHaveClass("toolbar-summary", "toolbar-summary--muted");
    expect(historicalBtn).toHaveAttribute("data-summary-mode", "historical");
    expect(historicalBtn.querySelector("time")).toHaveAttribute("datetime", V2_TS);

    fireEvent.click(historicalBtn);
    expect(onOpenChanges).toHaveBeenCalledTimes(1);
  });

  it("never renders unsafe URLs (javascript:, data:, ftp:, relative) as clickable links while preserving safe http(s) links", () => {
    const detail = makeSourceDetail();
    const diffs = deriveLatestRunDiffs([], detail.last_run_at);
    const opState = deriveSourceOperationalState(detail, [], "connected");
    const records: RecordDTO[] = [
      makeRecord({
        record_key: "SAFE-1",
        data: {
          id: "SAFE-1",
          title: "Güvenli Bağlantı",
          deadline: "2026-12-15",
          stipend: 2000,
          url: "https://example.org/safe",
          views_text: "10",
        },
      }),
      makeRecord({
        record_key: "XSS-1",
        data: {
          id: "XSS-1",
          title: "Javascript Payload",
          deadline: "2026-12-15",
          stipend: 2000,
          url: "javascript:alert(1)",
          views_text: "10",
        },
      }),
      makeRecord({
        record_key: "XSS-2",
        data: {
          id: "XSS-2",
          title: "Data Payload",
          deadline: "2026-12-15",
          stipend: 2000,
          url: "data:text/html,<script>alert(1)</script>",
          views_text: "10",
        },
      }),
      makeRecord({
        record_key: "REL-1",
        data: {
          id: "REL-1",
          title: "Relative Path",
          deadline: "2026-12-15",
          stipend: 2000,
          url: "/announcements/rel-1",
          views_text: "10",
        },
      }),
    ];

    const { container } = render(
      <RecordsTable
        detail={detail}
        records={records}
        latestRunDiffs={diffs}
        operationalState={opState}
        now={FIXED_NOW}
      />,
    );

    const allLinks = Array.from(container.querySelectorAll("a"));
    // Exactly 2 links total: 1 in desktop table + 1 in mobile cards (both for SAFE-1)
    expect(allLinks).toHaveLength(2);
    for (const anchor of allLinks) {
      expect(anchor).toHaveAttribute("href", "https://example.org/safe");
      expect(anchor).toHaveAttribute("target", "_blank");
      expect(anchor).toHaveAttribute("rel", "noopener noreferrer");
    }

    for (const unsafeKey of ["XSS-1", "XSS-2", "REL-1"]) {
      const row = container.querySelector(`tr[data-record-key="${unsafeKey}"]`);
      const card = container.querySelector(`li[data-record-key="${unsafeKey}"]`);
      expect(row?.querySelector("a")).toBeNull();
      expect(card?.querySelector("a")).toBeNull();
    }
  });

  it("renders inline diff for changed title field when title is in changed_fields", () => {
    const detail = makeSourceDetail({ last_run_at: V2_TS });
    const record = makeRecord({
      record_key: "SCH-TITLE",
      data: {
        id: "SCH-TITLE",
        title: "Yeni Burs Başlığı",
        deadline: "2026-12-15",
        stipend: 2000,
        url: "https://example.org/title",
      },
    });
    const titleChangeEvent = makeChangeEvent({
      event_id: "evt_title",
      record_key: "SCH-TITLE",
      kind: "changed",
      changed_fields: ["title"],
      before: { ...record.data, title: "Eski Burs Başlığı" },
      after: record.data,
      created_at: V2_TS,
    });
    const diffs = deriveLatestRunDiffs([titleChangeEvent], detail.last_run_at);
    const opState = deriveSourceOperationalState(detail, [titleChangeEvent], "connected");

    const { container } = render(
      <RecordsTable
        detail={detail}
        records={[record]}
        latestRunDiffs={diffs}
        operationalState={opState}
        now={FIXED_NOW}
      />,
    );

    const row = container.querySelector('tr[data-record-key="SCH-TITLE"]');
    expect(row?.querySelector("del.diff-old")).toHaveTextContent("Eski Burs Başlığı");
    expect(row?.querySelector(".diff-new")).toHaveTextContent("Yeni Burs Başlığı");
  });

  it("renders stale footer with formatted last_healthy_at when source is stale, and omits it when healthy", () => {
    const staleDetail = makeSourceDetail({
      health_state: "suspect",
      is_stale: true,
      consecutive_suspect_runs: 1,
      last_run_at: V3_NO_CHANGE_TS,
      last_healthy_at: V2_TS,
      last_run_status: "quarantined",
    });
    const staleDiffs = deriveLatestRunDiffs([], staleDetail.last_run_at);
    const staleState = deriveSourceOperationalState(staleDetail, [], "connected");

    const { rerender } = render(
      <RecordsTable
        detail={staleDetail}
        records={[V2_RECORDS[3]!]}
        latestRunDiffs={staleDiffs}
        operationalState={staleState}
        now={FIXED_NOW}
      />,
    );

    const expectedTime = formatTimestampTr(V2_TS, FIXED_NOW);
    const staleNote = screen.getByRole("status");
    expect(staleNote).toHaveClass("stale-note");
    expect(staleNote).toHaveTextContent(
      `Bu kayıtlar ${expectedTime} itibarıyla son sağlıklı kontrolden`,
    );
    expect(staleNote.querySelector("time")).toHaveAttribute("datetime", V2_TS);
    expect(staleNote.querySelector("svg.i")).not.toBeNull();

    // When healthy and non-stale, stale footer disappears
    const healthyDetail = makeSourceDetail();
    rerender(
      <RecordsTable
        detail={healthyDetail}
        records={[V2_RECORDS[3]!]}
        latestRunDiffs={deriveLatestRunDiffs([], healthyDetail.last_run_at)}
        operationalState={deriveSourceOperationalState(healthyDetail, [], "connected")}
        now={FIXED_NOW}
      />,
    );

    expect(screen.queryByText(/son sağlıklı kontrolden/)).toBeNull();
  });

  it("renders quiet pre-first-run empty state with Şimdi kontrol et CTA and busy state", () => {
    const preDetail = makeSourceDetail({
      baseline_established: false,
      active_record_count: 0,
      last_run_at: null,
      last_healthy_at: null,
      last_run_status: null,
    });
    const diffs = deriveLatestRunDiffs([], null);
    const opState = deriveSourceOperationalState(preDetail, [], "connected");
    const onTriggerRun = vi.fn();

    const { container, rerender } = render(
      <RecordsTable
        detail={preDetail}
        records={[]}
        latestRunDiffs={diffs}
        operationalState={opState}
        isRunning={false}
        onTriggerRun={onTriggerRun}
        now={FIXED_NOW}
      />,
    );

    expect(screen.queryByRole("table")).toBeNull();
    expect(container.querySelector("ul.cards")).toBeNull();

    const emptyBox = container.querySelector('[data-empty="pre-first-run"]');
    expect(emptyBox).not.toBeNull();
    expect(emptyBox?.querySelector("svg.i")).not.toBeNull();
    expect(emptyBox).toHaveTextContent("Bu kaynakta henüz kayıt yok.");
    expect(emptyBox).toHaveTextContent(
      "İlk kontrol sayfadaki listeyi başlangıç olarak kaydeder, bildirim göndermez.",
    );

    const cta = screen.getByRole("button", { name: "Şimdi kontrol et" });
    expect(cta).toHaveClass("btn", "primary");
    fireEvent.click(cta);
    expect(onTriggerRun).toHaveBeenCalledTimes(1);

    // Running state disables CTA cleanly
    rerender(
      <RecordsTable
        detail={preDetail}
        records={[]}
        latestRunDiffs={diffs}
        operationalState={opState}
        isRunning={true}
        onTriggerRun={onTriggerRun}
        now={FIXED_NOW}
      />,
    );

    const busyCta = screen.getByRole("button", { name: "Kontrol ediliyor…" });
    expect(busyCta).toBeDisabled();
    expect(busyCta).toHaveAttribute("aria-busy", "true");
  });

  it("renders zero-search-match empty state with Filtreyi temizle action", () => {
    const detail = makeSourceDetail();
    const diffs = deriveLatestRunDiffs([], detail.last_run_at);
    const opState = deriveSourceOperationalState(detail, [], "connected");
    const onClearFilters = vi.fn();

    const { container } = render(
      <RecordsTable
        detail={detail}
        records={[]}
        latestRunDiffs={diffs}
        operationalState={opState}
        hasActiveFilter={true}
        searchQuery="olmayan terim"
        onClearFilters={onClearFilters}
        now={FIXED_NOW}
      />,
    );

    expect(screen.queryByRole("table")).toBeNull();
    const emptyBox = container.querySelector('[data-empty="no-match"]');
    expect(emptyBox).not.toBeNull();
    expect(emptyBox).toHaveTextContent("Aramanızla eşleşen kayıt yok.");

    const clearBtn = screen.getByRole("button", { name: "Filtreyi temizle" });
    expect(clearBtn).toHaveClass("btn", "quiet");
    fireEvent.click(clearBtn);
    expect(onClearFilters).toHaveBeenCalledTimes(1);
  });

  it("renders Daha fazla yükle cursor pagination button with loading state and omits it when no cursor remains", () => {
    const detail = makeSourceDetail();
    const diffs = deriveLatestRunDiffs([], detail.last_run_at);
    const opState = deriveSourceOperationalState(detail, [], "connected");
    const onLoadMore = vi.fn();

    const { rerender } = render(
      <RecordsTable
        detail={detail}
        records={[V2_RECORDS[3]!]}
        latestRunDiffs={diffs}
        operationalState={opState}
        hasMore={true}
        isLoadingMore={false}
        onLoadMore={onLoadMore}
        now={FIXED_NOW}
      />,
    );

    const loadMoreBtn = screen.getByRole("button", { name: "Daha fazla yükle" });
    expect(loadMoreBtn).toHaveClass("btn", "quiet");
    expect(loadMoreBtn).not.toBeDisabled();
    expect(loadMoreBtn).toHaveAttribute("aria-busy", "false");
    fireEvent.click(loadMoreBtn);
    expect(onLoadMore).toHaveBeenCalledTimes(1);

    rerender(
      <RecordsTable
        detail={detail}
        records={[V2_RECORDS[3]!]}
        latestRunDiffs={diffs}
        operationalState={opState}
        hasMore={true}
        isLoadingMore={true}
        onLoadMore={onLoadMore}
        now={FIXED_NOW}
      />,
    );

    const loadingBtn = screen.getByRole("button", { name: "Yükleniyor…" });
    expect(loadingBtn).toBeDisabled();
    expect(loadingBtn).toHaveAttribute("aria-busy", "true");

    rerender(
      <RecordsTable
        detail={detail}
        records={[V2_RECORDS[3]!]}
        latestRunDiffs={diffs}
        operationalState={opState}
        hasMore={false}
        onLoadMore={onLoadMore}
        now={FIXED_NOW}
      />,
    );

    expect(screen.queryByRole("button", { name: /Daha fazla yükle|Yükleniyor/ })).toBeNull();
  });

  it("handles schema without url column, stale footer fallback when last_healthy_at is null, and filter-specific empty copy", () => {
    const schemaWithoutUrl: RecordSchema = {
      fields: [
        { name: "id", type: "str", required: true, track_changes: true },
        { name: "title", type: "str", required: true, track_changes: true },
        { name: "deadline", type: "date", required: false, track_changes: true },
      ],
    };
    const detail = makeSourceDetail({
      record_schema: schemaWithoutUrl,
      health_state: "needs_attention",
      is_stale: true,
      last_healthy_at: null,
      last_run_status: "needs_attention",
    });
    const diffs = deriveLatestRunDiffs([], detail.last_run_at);
    const opState = deriveSourceOperationalState(detail, [], "connected");

    const { rerender } = render(
      <RecordsTable
        detail={detail}
        records={[V2_RECORDS[3]!]}
        latestRunDiffs={diffs}
        operationalState={opState}
        now={FIXED_NOW}
      />,
    );

    const headers = within(screen.getByRole("table")).getAllByRole("columnheader");
    expect(headers.map((th) => th.textContent?.trim())).toEqual([
      "Başlık",
      "Son başvuru",
      "İlk görülme",
    ]);
    expect(screen.getByRole("status")).toHaveTextContent(
      "Bu kayıtlar son sağlıklı kontrolden",
    );

    rerender(
      <RecordsTable
        detail={makeSourceDetail()}
        records={[]}
        latestRunDiffs={diffs}
        operationalState={deriveSourceOperationalState(makeSourceDetail(), [], "connected")}
        filterMode="changed"
        hasMore={true}
        onLoadMore={vi.fn()}
        now={FIXED_NOW}
      />,
    );
    expect(
      screen.getByText("Yüklenen kayıtlar içinde son kontrolde değişen kayıt yok."),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Daha fazla yükle" }),
    ).toBeInTheDocument();

    rerender(
      <RecordsTable
        detail={makeSourceDetail()}
        records={[]}
        latestRunDiffs={diffs}
        operationalState={deriveSourceOperationalState(makeSourceDetail(), [], "connected")}
        filterMode="gone"
        hasMore={true}
        onLoadMore={vi.fn()}
        now={FIXED_NOW}
      />,
    );
    expect(
      screen.getByText("Yüklenen kayıtlar içinde kaldırılan kayıt yok."),
    ).toBeInTheDocument();

    rerender(
      <RecordsTable
        detail={makeSourceDetail()}
        records={[]}
        latestRunDiffs={diffs}
        operationalState={deriveSourceOperationalState(makeSourceDetail(), [], "connected")}
        searchQuery="kuantum"
        hasMore={true}
        onLoadMore={vi.fn()}
        now={FIXED_NOW}
      />,
    );
    expect(
      screen.getByText("Yüklenen kayıtlar içinde aramanızla eşleşen kayıt yok."),
    ).toBeInTheDocument();

    rerender(
      <RecordsTable
        detail={makeSourceDetail()}
        records={[]}
        latestRunDiffs={diffs}
        operationalState={deriveSourceOperationalState(makeSourceDetail(), [], "connected")}
        filterMode="changed"
        hasMore={false}
        now={FIXED_NOW}
      />,
    );
    expect(screen.getByText("Son kontrolde değişen kayıt yok.")).toBeInTheDocument();

    rerender(
      <RecordsTable
        detail={makeSourceDetail()}
        records={[]}
        latestRunDiffs={diffs}
        operationalState={deriveSourceOperationalState(makeSourceDetail(), [], "connected")}
        filterMode="gone"
        hasMore={false}
        now={FIXED_NOW}
      />,
    );
    expect(screen.getByText("Kaldırılan kayıt yok.")).toBeInTheDocument();
  });

  it("says once that everything is new when the whole list turned over", () => {
    const detail = makeSourceDetail();
    const records = ["a", "b", "c", "d"].map((key) =>
      makeRecord({ record_key: key, first_seen: V2_TS }),
    );
    const bulkEvent = makeChangeEvent({
      event_id: "evt_bulk",
      record_key: null,
      kind: "bulk_summary",
      changed_fields: [],
      before: null,
      after: { new_count: 4, gone_count: 4, changed_count: 0 },
    });
    const show = (rows: readonly RecordDTO[]) =>
      render(
        <RecordsTable
          detail={detail}
          records={rows}
          latestRunDiffs={markTurnover(deriveLatestRunDiffs([bulkEvent], V2_TS), rows)}
          operationalState={deriveSourceOperationalState(detail, [bulkEvent], "connected")}
          now={FIXED_NOW}
        />,
      );

    const whole = show(records);
    expect(whole.container.querySelector("[data-all-new]")).toHaveTextContent("Hepsi yeni");
    expect(whole.container.querySelectorAll(".row--new")).toHaveLength(0);
    whole.unmount();

    // A record that stayed makes the new ones worth marking one by one.
    const mixed = show([...records, makeRecord({ record_key: "kept", first_seen: V1_TS })]);
    expect(mixed.container.querySelector("[data-all-new]")).toBeNull();
    expect(mixed.container.querySelectorAll(".row--new")).toHaveLength(4);
  });
});

describe("RecordsToolbar", () => {
  it("renders search box, segmented filters with counts, and clickable latest-run summary invoking onOpenChanges", () => {
    const diffs = deriveLatestRunDiffs(V2_EVENTS, V2_TS);
    const counts = deriveRecordsFilterCounts(V2_RECORDS, diffs);
    const onQueryChange = vi.fn();
    const onFilterChange = vi.fn();
    const onOpenChanges = vi.fn();

    expect(counts).toEqual({ all: 5, changed: 3, gone: 1 });

    const { container } = render(
      <RecordsToolbar
        query=""
        onQueryChange={onQueryChange}
        filter="all"
        onFilterChange={onFilterChange}
        counts={counts}
        latestRunDiffs={diffs}
        onOpenChanges={onOpenChanges}
        hasMoreRecords={false}
        now={FIXED_NOW}
      />,
    );

    expect(container.querySelectorAll("[style]")).toHaveLength(0);

    // Search box
    const searchInput = screen.getByRole("searchbox", { name: "Kayıt ara" });
    fireEvent.change(searchInput, { target: { value: "Kuantum" } });
    expect(onQueryChange).toHaveBeenCalledWith("Kuantum");

    // Segmented filter buttons
    const filterGroup = screen.getByRole("group", { name: "Kayıt filtresi" });
    const allBtn = within(filterGroup).getByRole("button", { name: "Tümü 5" });
    const changedBtn = within(filterGroup).getByRole("button", { name: "Değişenler 3" });
    const goneBtn = within(filterGroup).getByRole("button", { name: "Kaldırılanlar 1" });

    expect(allBtn).toHaveAttribute("aria-pressed", "true");
    expect(allBtn).toHaveClass("seg-btn", "is-active");
    expect(changedBtn).toHaveAttribute("aria-pressed", "false");
    expect(goneBtn).toHaveAttribute("aria-pressed", "false");

    fireEvent.click(changedBtn);
    expect(onFilterChange).toHaveBeenCalledWith("changed");
    fireEvent.click(goneBtn);
    expect(onFilterChange).toHaveBeenCalledWith("gone");

    // No loaded-scope indicator when all records are loaded
    expect(container.querySelector(".toolbar-scope")).toBeNull();

    // Clickable latest-run summary bar
    const summaryBtn = screen.getByRole("button", {
      name: "Son kontrolde: 1 yeni · 2 değişti · 1 kaldırıldı",
    });
    expect(summaryBtn).toHaveClass("toolbar-summary");
    expect(summaryBtn).toHaveAttribute("data-summary-mode", "latest-run");
    expect(summaryBtn.querySelector(".toolbar-summary-prefix")).toHaveTextContent(
      "Son kontrolde:",
    );

    fireEvent.click(summaryBtn);
    expect(onOpenChanges).toHaveBeenCalledTimes(1);
  });

  it("omits zero diff counts in the latest-run summary bar", () => {
    const singleChangeEvents = [V2_EVENTS[1]!];
    const diffs = deriveLatestRunDiffs(singleChangeEvents, V2_TS);

    render(
      <RecordsToolbar
        query=""
        onQueryChange={vi.fn()}
        filter="all"
        onFilterChange={vi.fn()}
        counts={{ all: 5, changed: 1, gone: 0 }}
        latestRunDiffs={diffs}
        onOpenChanges={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    const summaryBtn = screen.getByRole("button", {
      name: "Son kontrolde: 1 değişti",
    });
    expect(summaryBtn).toBeInTheDocument();
    expect(summaryBtn.textContent).not.toContain("yeni");
    expect(summaryBtn.textContent).not.toContain("kaldırıldı");
  });

  it("hides summary bar for silent baseline, bulk_summary latest run, and incident latest run", () => {
    const bulkEvent = makeChangeEvent({
      event_id: "evt_bulk",
      record_key: null,
      kind: "bulk_summary",
      changed_fields: [],
      before: null,
      after: { new_count: 6, gone_count: 6, changed_count: 0 },
      quarantined: false,
      created_at: V2_TS,
    });
    const incidentEvent = makeChangeEvent({
      event_id: "evt_inc",
      record_key: null,
      kind: "incident",
      changed_fields: [],
      before: null,
      after: { reason: "key_drift" },
      quarantined: true,
      created_at: V3_NO_CHANGE_TS,
    });

    const cases = [
      deriveLatestRunDiffs([], V2_TS),
      deriveLatestRunDiffs([bulkEvent], V2_TS),
      deriveLatestRunDiffs([incidentEvent, ...V2_EVENTS], V3_NO_CHANGE_TS),
    ];

    for (const diffs of cases) {
      const { container, unmount } = render(
        <RecordsToolbar
          query=""
          onQueryChange={vi.fn()}
          filter="all"
          onFilterChange={vi.fn()}
          counts={{ all: 5, changed: 0, gone: 0 }}
          latestRunDiffs={diffs}
          onOpenChanges={vi.fn()}
          now={FIXED_NOW}
        />,
      );

      expect(container.querySelector(".toolbar-summary")).toBeNull();
      expect(container.textContent).not.toContain("Son kontrolde");
      expect(container.textContent).not.toContain("Son değişiklik");
      unmount();
    }
  });

  it("enforces Fable n3 when hasMoreRecords is true: labels loaded-page scope 'Yüklenenler içinde' and omits subset counts", () => {
    const diffs = deriveLatestRunDiffs(V2_EVENTS, V2_TS);

    const { container, rerender } = render(
      <RecordsToolbar
        query=""
        onQueryChange={vi.fn()}
        filter="all"
        onFilterChange={vi.fn()}
        counts={{ all: 50, changed: 3, gone: 1 }}
        latestRunDiffs={diffs}
        onOpenChanges={vi.fn()}
        hasMoreRecords={true}
        loadedCount={50}
        totalCount={120}
        now={FIXED_NOW}
      />,
    );

    const filterGroup = screen.getByRole("group", { name: "Kayıt filtresi" });
    expect(within(filterGroup).getByRole("button", { name: "Tümü" })).toBeInTheDocument();
    expect(within(filterGroup).getByRole("button", { name: "Değişenler" })).toBeInTheDocument();
    expect(within(filterGroup).getByRole("button", { name: "Kaldırılanlar" })).toBeInTheDocument();
    expect(filterGroup.querySelectorAll(".seg-count")).toHaveLength(0);

    const scopeLabel = container.querySelector(".toolbar-scope");
    expect(scopeLabel).not.toBeNull();
    expect(scopeLabel).toHaveAttribute("data-scope", "loaded-only");
    expect(scopeLabel).toHaveTextContent("Yüklenenler içinde (50 / 120)");

    // Works cleanly without optional loadedCount/totalCount too
    rerender(
      <RecordsToolbar
        query=""
        onQueryChange={vi.fn()}
        filter="all"
        onFilterChange={vi.fn()}
        counts={{ all: 50, changed: 3, gone: 1 }}
        latestRunDiffs={diffs}
        onOpenChanges={vi.fn()}
        hasMoreRecords={true}
        now={FIXED_NOW}
      />,
    );

    expect(container.querySelector(".toolbar-scope")).toHaveTextContent(
      "Yüklenenler içinde",
    );
  });

  it("wires toolbar search and segmented filter with filterRecords + RecordsTable interactively", () => {
    const detail = makeSourceDetail({ last_run_at: V2_TS });
    const diffs = deriveLatestRunDiffs(V2_EVENTS, detail.last_run_at);
    const opState = deriveSourceOperationalState(detail, V2_EVENTS, "connected");

    function LiveRecordsHarness() {
      const [query, setQuery] = useState("");
      const [filter, setFilter] = useState<RecordsFilterMode>("all");
      const visible = filterRecords(V2_RECORDS, {
        query,
        filter,
        latestRunDiffs: diffs,
        schema: detail.record_schema,
      });

      return (
        <>
          <RecordsToolbar
            query={query}
            onQueryChange={setQuery}
            filter={filter}
            onFilterChange={setFilter}
            counts={deriveRecordsFilterCounts(V2_RECORDS, diffs)}
            latestRunDiffs={diffs}
            onOpenChanges={vi.fn()}
            now={FIXED_NOW}
          />
          <RecordsTable
            detail={detail}
            records={visible}
            latestRunDiffs={diffs}
            operationalState={opState}
            hasActiveFilter={query.trim().length > 0 || filter !== "all"}
            filterMode={filter}
            searchQuery={query}
            onClearFilters={() => {
              setQuery("");
              setFilter("all");
            }}
            now={FIXED_NOW}
          />
        </>
      );
    }

    render(<LiveRecordsHarness />);

    const getRowKeys = () =>
      Array.from(screen.getByRole("table").querySelectorAll("tbody tr[data-record-key]")).map(
        (tr) => tr.getAttribute("data-record-key"),
      );

    expect(getRowKeys()).toHaveLength(5);

    // Filter to Değişenler (new + changed = 3 rows)
    fireEvent.click(screen.getByRole("button", { name: "Değişenler 3" }));
    expect(getRowKeys()).toEqual(["SCH-2026-07", "SCH-2026-02", "SCH-2026-04"]);

    // Filter to Kaldırılanlar (gone = 1 row)
    fireEvent.click(screen.getByRole("button", { name: "Kaldırılanlar 1" }));
    expect(getRowKeys()).toEqual(["SCH-2026-06"]);

    // Back to Tümü + Turkish search
    fireEvent.click(screen.getByRole("button", { name: "Tümü 5" }));
    const searchbox = screen.getByRole("searchbox", { name: "Kayıt ara" });
    expect(searchbox).toHaveAttribute("name", "records-search");
    expect(searchbox.id).toBeTruthy();
    expect(searchbox.closest("label")).toHaveAttribute("for", searchbox.id);
    fireEvent.change(searchbox, { target: { value: "dağıtık" } });
    expect(getRowKeys()).toEqual(["SCH-2026-04"]);

    // Searching hidden views_text yields zero matches + Filtreyi temizle restores all
    fireEvent.change(searchbox, { target: { value: "görüntülenme" } });
    expect(screen.queryByRole("table")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Filtreyi temizle" }));
    expect(getRowKeys()).toHaveLength(5);
  });

  it("keeps records that left in an earlier check out of Tümü but reachable", () => {
    const detail = makeSourceDetail();
    const quiet = deriveLatestRunDiffs([], detail.last_run_at, null);
    const options = { query: "", latestRunDiffs: quiet, schema: detail.record_schema };

    const all = filterRecords(V2_RECORDS, { ...options, filter: "all" });
    expect(all).toHaveLength(4);
    expect(all.every((record) => record.status === "active")).toBe(true);
    expect(
      filterRecords(V2_RECORDS, { ...options, filter: "gone" }).map((r) => r.record_key),
    ).toEqual(["SCH-2026-06"]);
    expect(deriveRecordsFilterCounts(V2_RECORDS, quiet)).toEqual({ all: 4, changed: 0, gone: 1 });
  });

  it("sorts by a column in both directions and returns to page order", () => {
    const detail = makeSourceDetail();
    const records = V2_RECORDS.filter((record) => record.status === "active");
    const diffs = deriveLatestRunDiffs([], detail.last_run_at, null);
    render(
      <RecordsTable
        detail={detail}
        records={records}
        latestRunDiffs={diffs}
        operationalState={deriveSourceOperationalState(detail, [], "connected")}
        now={FIXED_NOW}
      />,
    );
    const table = screen.getByRole("table");
    const stipends = () =>
      Array.from(table.querySelectorAll("tr[data-record-key]")).map(
        (tr) =>
          records.find((r) => r.record_key === tr.getAttribute("data-record-key"))?.data["stipend"],
      );
    const numbers = records.map((record) => Number(record.data["stipend"]));
    const header = within(table).getByRole("columnheader", { name: "Tutar" });
    const sort = within(header).getByRole("button");

    fireEvent.click(sort);
    expect(header).toHaveAttribute("aria-sort", "descending");
    expect(stipends()).toEqual([...numbers].sort((a, b) => b - a));
    fireEvent.click(sort);
    expect(header).toHaveAttribute("aria-sort", "ascending");
    expect(stipends()).toEqual([...numbers].sort((a, b) => a - b));
    fireEvent.click(sort);
    expect(header).not.toHaveAttribute("aria-sort");
    expect(stipends()).toEqual(numbers);
  });

  it("hides Şimdi kontrol et in pre-first-run empty state when graduation_state === 'exploring' (C5)", () => {
    const detail = makeSourceDetail({
      graduation_state: "exploring",
      active_spec_version: null,
      extractor_kind: null,
      latest_explore_state: "running",
      baseline_established: false,
      active_record_count: 0,
      last_run_at: null,
      last_healthy_at: null,
      last_run_status: null,
    });
    const diffs = deriveLatestRunDiffs([], detail.last_run_at, null);
    const opState = deriveSourceOperationalState(detail, [], "connected");

    render(
      <RecordsTable
        detail={detail}
        records={[]}
        latestRunDiffs={diffs}
        operationalState={opState}
        onTriggerRun={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(
      screen.getByText(/Bu kaynakta henüz kayıt yok\./),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Şimdi kontrol et|Kontrol ediliyor/ }),
    ).toBeNull();
  });
});
