import "@testing-library/jest-dom/vitest";

import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { FeedbackDTO } from "../api/sourcesClient";
import { makeFeedbackKey } from "../hooks/useRadarsAndAlerts";
import { formatTimestampTr } from "../lib/format";
import type {
  ChangeEventDTO,
  RecordDTO,
  RecordSchema,
  SourceDetailDTO,
} from "../lib/recordView";
import { ChangeFeed } from "./ChangeFeed";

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
const RUN_OLD_TS = "2026-12-09T14:15:00.000000Z";
const RUN_NEW_TS = "2026-12-10T09:42:00.123456Z";
const RUN_BULK_TS = "2026-12-10T10:30:00.000000Z";
const RUN_INCIDENT_TS = "2026-12-10T10:45:00.000000Z";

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
    last_run_at: RUN_NEW_TS,
    last_healthy_at: RUN_NEW_TS,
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

function makeChangeEvent(
  overrides: Partial<ChangeEventDTO> = {},
): ChangeEventDTO {
  return {
    event_id: "evt_01",
    source_id: "src_burs",
    run_id: "run_new",
    record_key: "SCH-2026-02",
    kind: "changed",
    changed_fields: ["stipend"],
    before: {
      id: "SCH-2026-02",
      title: "Temiz Enerji Araştırma Desteği",
      deadline: "2026-10-30",
      stipend: 1500,
      url: "http://127.0.0.1:8765/announcements/SCH-2026-02",
      views_text: "100 görüntülenme",
    },
    after: {
      id: "SCH-2026-02",
      title: "Temiz Enerji Araştırma Desteği",
      deadline: "2026-10-30",
      stipend: 1850,
      url: "http://127.0.0.1:8765/announcements/SCH-2026-02",
      views_text: "210 görüntülenme",
    },
    quarantined: false,
    created_at: RUN_NEW_TS,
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
    first_seen: RUN_OLD_TS,
    last_seen: RUN_NEW_TS,
    ...overrides,
  };
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("ChangeFeed", () => {
  it("groups events by run_id in newest-first order regardless of input order and renders run timestamps", () => {
    const detail = makeSourceDetail();
    const events: ChangeEventDTO[] = [
      makeChangeEvent({
        event_id: "evt_old_1",
        run_id: "run_old",
        record_key: "SCH-2026-01",
        kind: "new",
        changed_fields: [],
        before: null,
        after: {
          id: "SCH-2026-01",
          title: "Lisansüstü Robotik Bursu",
          deadline: "2026-10-15",
          stipend: 2200,
          url: "http://127.0.0.1:8765/announcements/SCH-2026-01",
        },
        created_at: RUN_OLD_TS,
      }),
      makeChangeEvent({
        event_id: "evt_new_1",
        run_id: "run_new",
        record_key: "SCH-2026-07",
        kind: "new",
        changed_fields: [],
        before: null,
        after: {
          id: "SCH-2026-07",
          title: "Kuantum Ağları Bursu",
          deadline: "2026-12-15",
          stipend: 2600,
          url: "http://127.0.0.1:8765/announcements/SCH-2026-07",
        },
        created_at: RUN_NEW_TS,
      }),
      makeChangeEvent({
        event_id: "evt_new_2",
        run_id: "run_new",
        record_key: "SCH-2026-02",
        kind: "changed",
        changed_fields: ["stipend"],
        created_at: RUN_NEW_TS,
      }),
    ];

    const { container } = render(
      <ChangeFeed
        detail={detail}
        events={events}
        onOpenRecords={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(container.querySelectorAll("[style]")).toHaveLength(0);

    const groups = Array.from(container.querySelectorAll(".feed-group"));
    expect(groups).toHaveLength(2);
    expect(groups[0]).toHaveAttribute("data-run-id", "run_new");
    expect(groups[1]).toHaveAttribute("data-run-id", "run_old");

    expect(groups[0]).toHaveTextContent("2 değişiklik");
    expect(groups[1]).toHaveTextContent("1 değişiklik");

    const firstGroupTime = groups[0]?.querySelector(".feed-group-time");
    expect(firstGroupTime).toHaveAttribute("datetime", RUN_NEW_TS);
    const secondGroupTime = groups[1]?.querySelector(".feed-group-time");
    expect(secondGroupTime).toHaveAttribute("datetime", RUN_OLD_TS);

    expect(within(groups[0] as HTMLElement).getAllByRole("listitem")).toHaveLength(2);
    expect(within(groups[1] as HTMLElement).getAllByRole("listitem")).toHaveLength(1);
  });

  it("renders new, changed (inline before -> after diffs), and gone events with icons, labels, keys, formatted timestamps, and no untracked fields", () => {
    const detail = makeSourceDetail();
    const events: ChangeEventDTO[] = [
      makeChangeEvent({
        event_id: "evt_new",
        run_id: "run_v2",
        record_key: "SCH-2026-07",
        kind: "new",
        changed_fields: [],
        before: null,
        after: {
          id: "SCH-2026-07",
          title: "Kuantum Ağları Bursu",
          deadline: "2026-12-15",
          stipend: 2600,
          url: "https://burs.example.org/announcements/SCH-2026-07",
          views_text: "88 görüntülenme",
        },
        created_at: RUN_NEW_TS,
      }),
      makeChangeEvent({
        event_id: "evt_changed",
        run_id: "run_v2",
        record_key: "SCH-2026-02",
        kind: "changed",
        changed_fields: ["deadline", "stipend"],
        before: {
          id: "SCH-2026-02",
          title: "Temiz Enerji Araştırma Desteği",
          deadline: "2026-11-15",
          stipend: 1500,
          url: "http://127.0.0.1:8765/announcements/SCH-2026-02",
          views_text: "100 görüntülenme",
        },
        after: {
          id: "SCH-2026-02",
          title: "Temiz Enerji Araştırma Desteği",
          deadline: "2026-12-01",
          stipend: 1850,
          url: "http://127.0.0.1:8765/announcements/SCH-2026-02",
          views_text: "210 görüntülenme",
        },
        created_at: RUN_NEW_TS,
      }),
      makeChangeEvent({
        event_id: "evt_gone",
        run_id: "run_v2",
        record_key: "SCH-2026-06",
        kind: "gone",
        changed_fields: [],
        before: {
          id: "SCH-2026-06",
          title: "Kentsel Sürdürülebilirlik Bursu",
          deadline: "2026-11-25",
          stipend: 1400,
          url: "http://127.0.0.1:8765/announcements/SCH-2026-06",
          views_text: "312 görüntülenme",
        },
        after: null,
        created_at: RUN_NEW_TS,
      }),
    ];

    const { container } = render(
      <ChangeFeed
        detail={detail}
        events={events}
        onOpenRecords={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(container.querySelectorAll("[style]")).toHaveLength(0);

    // Untracked fields (track_changes: false) must never appear
    expect(container.textContent).not.toContain("88 görüntülenme");
    expect(container.textContent).not.toContain("210 görüntülenme");
    expect(container.textContent).not.toContain("312 görüntülenme");

    const expectedTimestamp = formatTimestampTr(RUN_NEW_TS, FIXED_NOW);

    // 1. new event
    const newItem = container.querySelector('[data-event-id="evt_new"]');
    expect(newItem).not.toBeNull();
    expect(newItem).toHaveAttribute("data-event-kind", "new");
    expect(newItem?.querySelector(".feed-kind--new")).toHaveTextContent("Yeni");
    expect(newItem?.querySelector(".diff-dot")).not.toBeNull();
    expect(newItem).toHaveTextContent("Kuantum Ağları Bursu");
    expect(newItem).toHaveTextContent("SCH-2026-07");
    expect(newItem).toHaveTextContent("Son başvuru");
    expect(newItem).toHaveTextContent("15 Ara 2026");
    expect(newItem).toHaveTextContent("Tutar");
    expect(newItem).toHaveTextContent("2.600");
    const newTime = newItem?.querySelector("time");
    expect(newTime).toHaveAttribute("datetime", RUN_NEW_TS);
    expect(newTime).toHaveTextContent(expectedTimestamp);

    // 2. changed event with multiple inline before -> after diffs
    const changedItem = container.querySelector('[data-event-id="evt_changed"]');
    expect(changedItem).not.toBeNull();
    expect(changedItem).toHaveAttribute("data-event-kind", "changed");
    const changedKind = changedItem?.querySelector(".feed-kind--changed");
    expect(changedKind).toHaveTextContent("Değişti");
    expect(changedKind?.querySelector("svg.i")).not.toBeNull();
    expect(changedItem).toHaveTextContent("Temiz Enerji Araştırma Desteği");
    expect(changedItem).toHaveTextContent("SCH-2026-02");

    const deadlineDiff = changedItem?.querySelector('[data-field-diff="deadline"]');
    expect(deadlineDiff).not.toBeNull();
    expect(deadlineDiff).toHaveTextContent("Son başvuru");
    expect(deadlineDiff?.querySelector("del.diff-old")).toHaveTextContent("15 Kas 2026");
    expect(deadlineDiff?.querySelector(".diff-new")).toHaveTextContent("1 Ara 2026");
    expect(deadlineDiff).toHaveTextContent("15 Kas 2026 → 1 Ara 2026");

    const stipendDiff = changedItem?.querySelector('[data-field-diff="stipend"]');
    expect(stipendDiff).not.toBeNull();
    expect(stipendDiff).toHaveTextContent("Tutar");
    expect(stipendDiff?.querySelector("del.diff-old")).toHaveTextContent("1.500");
    expect(stipendDiff?.querySelector(".diff-new")).toHaveTextContent("1.850");
    expect(stipendDiff).toHaveTextContent("1.500 → 1.850");

    const changedTime = changedItem?.querySelector("time");
    expect(changedTime).toHaveAttribute("datetime", RUN_NEW_TS);
    expect(changedTime).toHaveTextContent(expectedTimestamp);

    // 3. gone event
    const goneItem = container.querySelector('[data-event-id="evt_gone"]');
    expect(goneItem).not.toBeNull();
    expect(goneItem).toHaveAttribute("data-event-kind", "gone");
    const goneKind = goneItem?.querySelector(".feed-kind--gone");
    expect(goneKind).toHaveTextContent("Kalktı");
    expect(goneKind?.querySelector("svg.i")).not.toBeNull();
    expect(goneItem).toHaveTextContent("Kentsel Sürdürülebilirlik Bursu");
    expect(goneItem).toHaveTextContent("SCH-2026-06");
    expect(goneItem).toHaveTextContent("Sayfada artık yok");
    const goneTime = goneItem?.querySelector("time");
    expect(goneTime).toHaveAttribute("datetime", RUN_NEW_TS);
    expect(goneTime).toHaveTextContent(expectedTimestamp);
  });

  it("falls back to matching record title or record_key when event snapshot lacks title", () => {
    const detail = makeSourceDetail();
    const events: ChangeEventDTO[] = [
      makeChangeEvent({
        event_id: "evt_from_records",
        run_id: "run_fb",
        record_key: "SCH-2026-01",
        kind: "changed",
        changed_fields: ["stipend"],
        before: { stipend: 2000 },
        after: { stipend: 2200 },
        created_at: RUN_NEW_TS,
      }),
      makeChangeEvent({
        event_id: "evt_key_only",
        run_id: "run_fb",
        record_key: "SCH-2026-99",
        kind: "gone",
        changed_fields: [],
        before: null,
        after: null,
        created_at: RUN_NEW_TS,
      }),
    ];

    const { container } = render(
      <ChangeFeed
        detail={detail}
        events={events}
        records={[makeRecord({ record_key: "SCH-2026-01" })]}
        onOpenRecords={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    const fromRecordsItem = container.querySelector('[data-event-id="evt_from_records"]');
    expect(fromRecordsItem).toHaveTextContent("Lisansüstü Robotik Bursu");
    expect(fromRecordsItem).toHaveTextContent("SCH-2026-01");

    const keyOnlyItem = container.querySelector('[data-event-id="evt_key_only"]');
    expect(keyOnlyItem).toHaveTextContent("SCH-2026-99");
  });

  it("renders bulk_summary card with gone/new counts, optional changed count, and triggers onOpenRecords via Kayıtları gör", () => {
    const detail = makeSourceDetail();
    const onOpenRecords = vi.fn();
    const bulkWithoutChanged = makeChangeEvent({
      event_id: "evt_bulk_1",
      run_id: "run_bulk_1",
      record_key: null,
      kind: "bulk_summary",
      changed_fields: [],
      before: null,
      after: {
        reason: "bulk_rotation",
        churn_ratio: 1.0,
        non_key_match_ratio: 0.0,
        gone_count: 6,
        new_count: 6,
        changed_count: 0,
      },
      quarantined: false,
      created_at: RUN_BULK_TS,
    });

    const { container, rerender } = render(
      <ChangeFeed
        detail={detail}
        events={[bulkWithoutChanged]}
        onOpenRecords={onOpenRecords}
        now={FIXED_NOW}
      />,
    );

    expect(container.querySelectorAll("[style]")).toHaveLength(0);

    const bulkItem = container.querySelector('[data-event-id="evt_bulk_1"]');
    expect(bulkItem).not.toBeNull();
    expect(bulkItem).toHaveAttribute("data-event-kind", "bulk_summary");
    const kindEl = bulkItem?.querySelector(".feed-kind--bulk");
    expect(kindEl).toHaveTextContent("Toplu");
    expect(kindEl?.querySelector("svg.i")).not.toBeNull();
    expect(bulkItem).toHaveTextContent("Dönem listesi yenilendi");
    expect(bulkItem).toHaveTextContent(
      "6 kayıt kaldırıldı, 6 yeni kayıt geldi. Tek değişiklik olarak bildirildi.",
    );
    expect(bulkItem?.textContent).not.toContain("kayıt değişti");

    const timeEl = bulkItem?.querySelector("time");
    expect(timeEl).toHaveAttribute("datetime", RUN_BULK_TS);
    expect(timeEl).toHaveTextContent(formatTimestampTr(RUN_BULK_TS, FIXED_NOW));

    const openRecordsBtn = screen.getByRole("button", { name: "Kayıtları gör" });
    expect(openRecordsBtn).toHaveClass("btn", "quiet");
    fireEvent.click(openRecordsBtn);
    expect(onOpenRecords).toHaveBeenCalledTimes(1);

    // When changed_count > 0, include changed count in summary line
    const bulkWithChanged = makeChangeEvent({
      ...bulkWithoutChanged,
      event_id: "evt_bulk_2",
      after: {
        reason: "bulk_rotation",
        gone_count: 5,
        new_count: 8,
        changed_count: 2,
      },
    });

    rerender(
      <ChangeFeed
        detail={detail}
        events={[bulkWithChanged]}
        onOpenRecords={onOpenRecords}
        now={FIXED_NOW}
      />,
    );

    const updatedBulkItem = container.querySelector('[data-event-id="evt_bulk_2"]');
    expect(updatedBulkItem).toHaveTextContent(
      "5 kayıt kaldırıldı, 8 yeni kayıt geldi, 2 kayıt değişti. Tek değişiklik olarak bildirildi.",
    );
  });

  it("renders key_drift incident row with calm Turkish recovery note", () => {
    const detail = makeSourceDetail({
      health_state: "needs_attention",
      is_stale: true,
    });
    const keyDriftEvent = makeChangeEvent({
      event_id: "evt_key_drift",
      run_id: "run_key_drift",
      record_key: null,
      kind: "incident",
      changed_fields: [],
      before: null,
      after: {
        reason: "key_drift",
        churn_ratio: 1.0,
        non_key_match_ratio: 1.0,
        new_count: 6,
        gone_count: 6,
      },
      quarantined: true,
      created_at: RUN_INCIDENT_TS,
    });

    const { container } = render(
      <ChangeFeed
        detail={detail}
        events={[keyDriftEvent]}
        onOpenRecords={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(container.querySelectorAll("[style]")).toHaveLength(0);

    const incidentItem = container.querySelector('[data-event-id="evt_key_drift"]');
    expect(incidentItem).not.toBeNull();
    expect(incidentItem).toHaveAttribute("data-event-kind", "incident");
    expect(incidentItem).toHaveAttribute("data-incident-reason", "key_drift");

    const kindEl = incidentItem?.querySelector(".feed-kind--incident");
    expect(kindEl).not.toBeNull();
    expect(kindEl?.querySelector("svg.i")).not.toBeNull();

    expect(incidentItem).toHaveTextContent(
      "Sitedeki tüm kayıt kimlikleri birden değişti.",
    );
    expect(incidentItem).toHaveTextContent(
      "İçerik aynı göründüğü için bunu toplu kalkış/ekleme saymadık; değişiklikler uygulanmadı ve bildirim gitmedi.",
    );
    expect(incidentItem).toHaveTextContent(
      "yeni başlangıç noktası olarak kaydedebilirsiniz.",
    );
    expect(incidentItem?.textContent).not.toContain("M4'te eklenir");

    const timeEl = incidentItem?.querySelector("time");
    expect(timeEl).toHaveAttribute("datetime", RUN_INCIDENT_TS);
    expect(timeEl).toHaveTextContent(formatTimestampTr(RUN_INCIDENT_TS, FIXED_NOW));
  });

  it("renders consecutive_suspect_escalation incident row with 3 consecutive suspect runs explanation and sanitized detail, plus unknown reason fallback", () => {
    const detail = makeSourceDetail({
      health_state: "needs_attention",
      is_stale: true,
      consecutive_suspect_runs: 3,
    });
    const escalationEvent = makeChangeEvent({
      event_id: "evt_escalation",
      run_id: "run_esc",
      record_key: null,
      kind: "incident",
      changed_fields: [],
      before: null,
      after: {
        reason: "consecutive_suspect_escalation",
        consecutive_suspect_runs: 3,
        detail: "zero_records_not_allowed\nsecond line\twith\x00control",
      },
      quarantined: true,
      created_at: RUN_INCIDENT_TS,
    });
    const unknownIncidentEvent = makeChangeEvent({
      event_id: "evt_unknown_inc",
      run_id: "run_unknown",
      record_key: null,
      kind: "incident",
      changed_fields: [],
      before: null,
      after: {
        reason: "something_future",
      },
      quarantined: true,
      created_at: RUN_OLD_TS,
    });

    const { container } = render(
      <ChangeFeed
        detail={detail}
        events={[escalationEvent, unknownIncidentEvent]}
        onOpenRecords={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    const escItem = container.querySelector('[data-event-id="evt_escalation"]');
    expect(escItem).not.toBeNull();
    expect(escItem).toHaveAttribute(
      "data-incident-reason",
      "consecutive_suspect_escalation",
    );
    expect(escItem).toHaveTextContent("Üst üste 3");
    expect(escItem).toHaveTextContent("İlgilenmeniz gerekiyor");
    expect(escItem).toHaveTextContent("Fark hesaplaması atlandı");
    expect(escItem).toHaveTextContent("Sağlıklı");

    const detailCode = escItem?.querySelector("code.feed-incident-detail");
    expect(detailCode).not.toBeNull();
    expect(detailCode?.textContent).toBe(
      "zero_records_not_allowed second line withcontrol",
    );

    const unknownItem = container.querySelector('[data-event-id="evt_unknown_inc"]');
    expect(unknownItem).not.toBeNull();
    expect(unknownItem).toHaveAttribute("data-incident-reason", "unknown");
    expect(unknownItem).toHaveTextContent("ilgilenmenizi gerektiriyor");
  });

  it("renders silent baseline empty state when baseline_established is true and events is empty", () => {
    const detail = makeSourceDetail({
      baseline_established: true,
      active_record_count: 6,
    });

    const { container, rerender } = render(
      <ChangeFeed
        detail={detail}
        events={[]}
        onOpenRecords={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(container.querySelectorAll("[style]")).toHaveLength(0);

    const emptyBox = container.querySelector('[data-empty="silent-baseline"]');
    expect(emptyBox).not.toBeNull();
    expect(emptyBox?.querySelector("svg.i")).not.toBeNull();
    expect(emptyBox).toHaveTextContent(
      "Henüz değişiklik yok. İlk kontrolde 6 kayıt başlangıç listesi olarak kaydedildi ve bildirim gönderilmedi.",
    );

    // Formats larger counts with tr-TR grouping
    rerender(
      <ChangeFeed
        detail={makeSourceDetail({
          baseline_established: true,
          active_record_count: 1250,
        })}
        events={[]}
        onOpenRecords={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(container.querySelector('[data-empty="silent-baseline"]')).toHaveTextContent(
      "Henüz değişiklik yok. İlk kontrolde 1.250 kayıt başlangıç listesi olarak kaydedildi ve bildirim gönderilmedi.",
    );
  });

  it("renders pre-first-run empty state when baseline_established is false and events is empty", () => {
    const preDetail = makeSourceDetail({
      baseline_established: false,
      active_record_count: 0,
      last_run_at: null,
      last_healthy_at: null,
      last_run_status: null,
    });

    const { container } = render(
      <ChangeFeed
        detail={preDetail}
        events={[]}
        onOpenRecords={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(container.querySelectorAll("[style]")).toHaveLength(0);

    const emptyBox = container.querySelector('[data-empty="pre-first-run"]');
    expect(emptyBox).not.toBeNull();
    expect(emptyBox?.querySelector("svg.i")).not.toBeNull();
    expect(emptyBox).toHaveTextContent("ilk kontrolden sonra");
    expect(emptyBox?.textContent).not.toContain("başlangıç listesi olarak kaydedildi");

    // When a first run happened (e.g. fetch_error) without establishing baseline, copy stays truthful
    const { container: failedFirstContainer } = render(
      <ChangeFeed
        detail={makeSourceDetail({
          baseline_established: false,
          active_record_count: 0,
          last_run_at: RUN_NEW_TS,
          last_healthy_at: null,
          last_run_status: "fetch_error",
        })}
        events={[]}
        onOpenRecords={vi.fn()}
        now={FIXED_NOW}
      />,
    );
    const failedEmptyBox = failedFirstContainer.querySelector('[data-empty="pre-first-run"]');
    expect(failedEmptyBox).not.toBeNull();
    expect(failedEmptyBox).toHaveTextContent("Başlangıç listesi henüz oluşmadı.");
  });

  it("handles edge cases: untracked changed_fields filtered, null before, empty changed_fields, default escalation threshold, long detail truncation, and mixed multi-run group labels", () => {
    const detail = makeSourceDetail();
    const longDetail = "A".repeat(260);
    const events: ChangeEventDTO[] = [
      makeChangeEvent({
        event_id: "evt_edge_changed",
        run_id: "run_1_std",
        record_key: "SCH-2026-02",
        kind: "changed",
        changed_fields: ["views_text", "stipend", "stipend"],
        before: null,
        after: {
          id: "SCH-2026-02",
          title: "Temiz Enerji Araştırma Desteği",
          stipend: 1900,
          views_text: "999 görüntülenme",
        },
        created_at: RUN_OLD_TS,
      }),
      makeChangeEvent({
        event_id: "evt_edge_empty_fields",
        run_id: "run_1_std",
        record_key: "SCH-2026-03",
        kind: "changed",
        changed_fields: [],
        before: { id: "SCH-2026-03", title: "Deneme Kaydı" },
        after: { id: "SCH-2026-03", title: "Deneme Kaydı" },
        created_at: RUN_OLD_TS,
      }),
      makeChangeEvent({
        event_id: "evt_edge_bulk",
        run_id: "run_2_bulk",
        record_key: null,
        kind: "bulk_summary",
        changed_fields: [],
        before: null,
        after: { gone_count: 4, new_count: 5, changed_count: 0 },
        created_at: RUN_BULK_TS,
      }),
      makeChangeEvent({
        event_id: "evt_edge_esc",
        run_id: "run_3_inc",
        record_key: null,
        kind: "incident",
        changed_fields: [],
        before: null,
        after: {
          reason: "consecutive_suspect_escalation",
          detail: longDetail,
        },
        quarantined: true,
        created_at: RUN_INCIDENT_TS,
      }),
    ];

    const { container } = render(
      <ChangeFeed
        detail={detail}
        events={events}
        onOpenRecords={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    const groups = Array.from(container.querySelectorAll(".feed-group"));
    expect(groups.map((g) => g.getAttribute("data-run-id"))).toEqual([
      "run_3_inc",
      "run_2_bulk",
      "run_1_std",
    ]);
    expect(groups[0]?.querySelector(".feed-group-meta")).toHaveTextContent("Olay");
    expect(groups[1]?.querySelector(".feed-group-meta")).toHaveTextContent("Toplu yenileme");
    expect(groups[2]?.querySelector(".feed-group-meta")).toHaveTextContent("2 değişiklik");

    // Untracked field filtered and duplicate field deduplicated when before is null
    const changedItem = container.querySelector('[data-event-id="evt_edge_changed"]');
    expect(changedItem?.querySelectorAll("[data-field-diff]")).toHaveLength(1);
    expect(changedItem?.querySelector('[data-field-diff="views_text"]')).toBeNull();
    expect(changedItem?.querySelector('[data-field-diff="stipend"] .diff-new')).toHaveTextContent(
      "1.900",
    );

    // Empty changed_fields shows calm fallback note
    const emptyFieldsItem = container.querySelector('[data-event-id="evt_edge_empty_fields"]');
    expect(emptyFieldsItem).toHaveTextContent("Kayıt güncellendi");

    // Escalation falls back to threshold 3 and truncates long detail to 240 code points
    const escItem = container.querySelector('[data-event-id="evt_edge_esc"]');
    expect(escItem).toHaveTextContent("Üst üste 3");
    const detailCode = escItem?.querySelector("code.feed-incident-detail");
    expect(detailCode?.textContent?.length).toBe(240);
    expect(detailCode?.textContent?.endsWith("…")).toBe(true);
  });

  it("renders Daha fazla yükle cursor pagination button with busy state and omits it when hasMore is false", () => {
    const detail = makeSourceDetail();
    const events = [makeChangeEvent()];
    const onLoadMore = vi.fn();

    const { rerender } = render(
      <ChangeFeed
        detail={detail}
        events={events}
        onOpenRecords={vi.fn()}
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
      <ChangeFeed
        detail={detail}
        events={events}
        onOpenRecords={vi.fn()}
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
      <ChangeFeed
        detail={detail}
        events={events}
        onOpenRecords={vi.fn()}
        hasMore={false}
        onLoadMore={onLoadMore}
        now={FIXED_NOW}
      />,
    );

    expect(
      screen.queryByRole("button", { name: /Daha fazla yükle|Yükleniyor/ }),
    ).toBeNull();
  });

  it("renders FeedbackControls on new/changed/gone cards with record_key, omits them on bulk_summary/incident, and forwards submit/delete", () => {
    const detail = makeSourceDetail({ radar_id: "rad_burs" });
    const onSubmitFeedback = vi.fn();
    const onDeleteFeedback = vi.fn();

    const existingFeedback: FeedbackDTO = {
      feedback_id: "fb_changed_02",
      source_id: "src_burs",
      record_key: "SCH-2026-02",
      event_id: "evt_chg_fb",
      brief_id: null,
      vote: "up",
      note: "Takip edelim",
      created_at: RUN_NEW_TS,
      updated_at: RUN_NEW_TS,
    };

    const events: ChangeEventDTO[] = [
      makeChangeEvent({
        event_id: "evt_new_fb",
        run_id: "run_fb_test",
        record_key: "SCH-2026-07",
        kind: "new",
        changed_fields: [],
        before: null,
        after: { id: "SCH-2026-07", title: "Yeni Burs" },
        created_at: RUN_NEW_TS,
      }),
      makeChangeEvent({
        event_id: "evt_chg_fb",
        run_id: "run_fb_test",
        record_key: "SCH-2026-02",
        kind: "changed",
        changed_fields: ["stipend"],
        created_at: RUN_NEW_TS,
      }),
      makeChangeEvent({
        event_id: "evt_gone_fb",
        run_id: "run_fb_test",
        record_key: "SCH-2026-06",
        kind: "gone",
        changed_fields: [],
        before: { id: "SCH-2026-06", title: "Kalkan Burs" },
        after: null,
        created_at: RUN_NEW_TS,
      }),
      makeChangeEvent({
        event_id: "evt_bulk_fb",
        run_id: "run_bulk_fb",
        record_key: null,
        kind: "bulk_summary",
        changed_fields: [],
        before: null,
        after: { gone_count: 4, new_count: 5, changed_count: 0 },
        created_at: RUN_BULK_TS,
      }),
      makeChangeEvent({
        event_id: "evt_inc_fb",
        run_id: "run_inc_fb",
        record_key: null,
        kind: "incident",
        changed_fields: [],
        before: null,
        after: { reason: "key_drift" },
        quarantined: true,
        created_at: RUN_INCIDENT_TS,
      }),
    ];

    const feedbackByKey: Readonly<Record<string, FeedbackDTO>> = {
      [makeFeedbackKey("src_burs", "SCH-2026-02")]: existingFeedback,
    };

    const { container } = render(
      <ChangeFeed
        detail={detail}
        events={events}
        onOpenRecords={vi.fn()}
        sourceRadarId="rad_burs"
        feedbackByKey={feedbackByKey}
        onSubmitFeedback={onSubmitFeedback}
        onDeleteFeedback={onDeleteFeedback}
        now={FIXED_NOW}
      />,
    );

    const newItem = container.querySelector<HTMLElement>('[data-event-id="evt_new_fb"]')!;
    const changedItem = container.querySelector<HTMLElement>('[data-event-id="evt_chg_fb"]')!;
    const goneItem = container.querySelector<HTMLElement>('[data-event-id="evt_gone_fb"]')!;
    const bulkItem = container.querySelector<HTMLElement>('[data-event-id="evt_bulk_fb"]')!;
    const incidentItem = container.querySelector<HTMLElement>('[data-event-id="evt_inc_fb"]')!;

    // Regular cards have FeedbackControls with expected attributes
    for (const item of [newItem, changedItem, goneItem]) {
      const group = within(item).getByRole("group", { name: "İlgililik geri bildirimi" });
      expect(group).toHaveAttribute("data-radar-id", "rad_burs");
    }

    // Bulk summary & incident cards MUST NOT render FeedbackControls
    expect(within(bulkItem).queryByRole("group", { name: "İlgililik geri bildirimi" })).toBeNull();
    expect(
      within(incidentItem).queryByRole("group", { name: "İlgililik geri bildirimi" }),
    ).toBeNull();

    // Clicking 👍 İlgili on new card submits feedback with source_id, record_key, event_id
    fireEvent.click(within(newItem).getByRole("button", { name: "İlgili" }));
    expect(onSubmitFeedback).toHaveBeenCalledWith({
      source_id: "src_burs",
      record_key: "SCH-2026-07",
      vote: "up",
      note: null,
      event_id: "evt_new_fb",
      brief_id: null,
    });

    // Clicking active 👍 İlgili on changed card toggles off via onDeleteFeedback
    const activeUpBtn = within(changedItem).getByRole("button", { name: "İlgili" });
    expect(activeUpBtn).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(activeUpBtn);
    expect(onDeleteFeedback).toHaveBeenCalledWith("fb_changed_02", "src_burs", "SCH-2026-02");

    expect(container.querySelectorAll("[style]")).toHaveLength(0);
  });

  it("renders manual_rebaseline audit event as a calm neutral info card with zero danger styling and zero FeedbackControls (C9)", () => {
    const detail = makeSourceDetail({
      radar_id: "rad_burs",
      health_state: "healthy",
      is_stale: false,
    });
    const rebaselineEvent = makeChangeEvent({
      event_id: "evt_rebaseline_01",
      run_id: "run_rebaseline_01",
      record_key: null,
      kind: "incident",
      changed_fields: [],
      before: null,
      after: {
        reason: "manual_rebaseline",
        archived_count: 6,
        new_baseline_count: 12,
      },
      quarantined: false,
      created_at: RUN_NEW_TS,
    });

    const { container } = render(
      <ChangeFeed
        detail={detail}
        events={[rebaselineEvent]}
        onOpenRecords={vi.fn()}
        sourceRadarId="rad_burs"
        feedbackByKey={{}}
        onSubmitFeedback={vi.fn()}
        onDeleteFeedback={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(container.querySelectorAll("[style]")).toHaveLength(0);

    const card = container.querySelector<HTMLElement>(
      '[data-event-id="evt_rebaseline_01"]',
    );
    expect(card).not.toBeNull();
    expect(card).toHaveAttribute("data-event-kind", "manual-rebaseline");
    expect(card).not.toHaveClass("feed-item--incident");
    expect(card?.querySelector(".feed-incident-row")).toBeNull();
    expect(card?.querySelector(".feed-kind--incident")).toBeNull();
    expect(card?.querySelector(".feed-rebaseline-row")).not.toBeNull();
    expect(card?.querySelector(".feed-kind--info")).toHaveTextContent("Bilgi");
    expect(card).toHaveTextContent("Başlangıç listesi yenilendi");
    expect(card).toHaveTextContent(
      "6 eski kayıt arşivlendi, 12 kayıt yeni başlangıç noktası olarak kaydedildi.",
    );
    expect(
      within(card!).queryByRole("group", { name: "İlgililik geri bildirimi" }),
    ).toBeNull();

    const groupMeta = container.querySelector(".feed-group-meta");
    expect(groupMeta).toHaveTextContent("Başlangıç yenileme");

    const timeEl = card?.querySelector("time");
    expect(timeEl).toHaveAttribute("datetime", RUN_NEW_TS);
    expect(timeEl).toHaveTextContent(formatTimestampTr(RUN_NEW_TS, FIXED_NOW));
  });

  it("renders Turkish repair_exhausted and repair_budget_exhausted incidents and NEVER leaks raw English LLM detail (Fable m1 / Opus F2 / p6)", () => {
    const detail = makeSourceDetail({ health_state: "needs_attention", is_stale: true });
    const rawGiveUp =
      "give_up: Snapshot contains only a 'Portal Redesign In Progress' placeholder with no announcement cards";
    const rawShadow = "shadow_low_key_overlap (0.30 < 0.60, source=src_burs)";

    const events: ChangeEventDTO[] = [
      makeChangeEvent({
        event_id: "evt_repair_exh",
        run_id: "run_repair_exh",
        record_key: null,
        kind: "incident",
        changed_fields: [],
        before: null,
        after: {
          reason: "repair_exhausted",
          trigger_reason: "extract_error",
          attempt_number: 2,
          detail: rawGiveUp,
        },
        quarantined: true,
        created_at: RUN_NEW_TS,
      }),
      makeChangeEvent({
        event_id: "evt_repair_budget",
        run_id: "run_repair_budget",
        record_key: null,
        kind: "incident",
        changed_fields: [],
        before: null,
        after: {
          reason: "repair_budget_exhausted",
          trigger_reason: "empty_drift",
          detail: rawShadow,
        },
        quarantined: true,
        created_at: RUN_INCIDENT_TS,
      }),
    ];

    const { container } = render(
      <ChangeFeed
        detail={detail}
        events={events}
        onOpenRecords={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    const exhCard = container.querySelector<HTMLElement>(
      '[data-event-id="evt_repair_exh"]',
    );
    expect(exhCard).not.toBeNull();
    expect(exhCard).toHaveAttribute("data-incident-reason", "repair_exhausted");
    expect(exhCard).toHaveTextContent("Otomatik onarım tamamlanamadı.");
    expect(exhCard?.querySelector("code.feed-incident-detail")).toBeNull();

    const budgetCard = container.querySelector<HTMLElement>(
      '[data-event-id="evt_repair_budget"]',
    );
    expect(budgetCard).not.toBeNull();
    expect(budgetCard).toHaveAttribute(
      "data-incident-reason",
      "repair_budget_exhausted",
    );
    expect(budgetCard).toHaveTextContent(
      "Günlük otomatik onarım sınırına ulaşıldı.",
    );
    expect(budgetCard?.querySelector("code.feed-incident-detail")).toBeNull();

    expect(container.textContent).not.toContain("give_up");
    expect(container.textContent).not.toContain("Portal Redesign In Progress");
    expect(container.textContent).not.toContain("shadow_low_key_overlap");
    expect(container.textContent).not.toContain("Üst üste 3");
  });

  it("explains an empty-streak incident with its duration and next step", () => {
    const { container } = render(
      <ChangeFeed
        detail={makeSourceDetail({ health_state: "needs_attention", is_stale: true })}
        events={[
          makeChangeEvent({
            event_id: "evt_empty",
            run_id: "run_empty",
            record_key: null,
            kind: "incident",
            changed_fields: [],
            before: null,
            after: { reason: "empty_streak", hours: 73 },
            quarantined: true,
            created_at: RUN_INCIDENT_TS,
          }),
        ]}
        onOpenRecords={vi.fn()}
        now={FIXED_NOW}
      />,
    );
    const item = container.querySelector('[data-event-id="evt_empty"]');
    expect(item).toHaveAttribute("data-incident-reason", "empty_streak");
    expect(item).toHaveTextContent("Sayfa 73 saattir boş.");
    expect(item).toHaveTextContent("sayfayı açıp kontrol edin");
  });
});
