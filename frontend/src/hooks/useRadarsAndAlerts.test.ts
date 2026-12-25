import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  type AlertDTO,
  type AlertsListResponse,
  type AlertsReadAllResponse,
  type BriefDTO,
  type BriefsListResponse,
  type FeedbackDTO,
  type FeedbackListResponse,
  type RadarBatchStartResponse,
  type RadarDetailDTO,
  type RadarSummaryDTO,
  type RadarsListResponse,
  type SourceDetailDTO,
  type SourceSummaryDTO,
} from "../api/sourcesClient";
import type { FarenSSEEvent } from "../api/sseClient";
import {
  FEEDBACK_KEY_SEPARATOR,
  RADAR_BATCH_CONFLICT_TR,
  RADAR_DELETE_CONFLICT_TR,
  RADAR_EDIT_CONFLICT_TR,
  SCHEDULE_CONFLICT_TR,
  makeFeedbackKey,
  useRadarsAndAlerts,
  type RadarsAndAlertsClient,
} from "./useRadarsAndAlerts";

interface Deferred<T> {
  readonly promise: Promise<T>;
  resolve: (value: T) => void;
  reject: (reason?: unknown) => void;
}

function createDeferred<T>(): Deferred<T> {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

async function flushMicrotasks(rounds = 8): Promise<void> {
  for (let i = 0; i < rounds; i += 1) {
    await Promise.resolve();
  }
}

function makeSourceSummary(
  overrides: Partial<SourceSummaryDTO> = {},
): SourceSummaryDTO {
  return {
    source_id: "src_alpha",
    name: "Burs Duyuruları",
    seed_url: "http://127.0.0.1:8765/announcements",
    active_spec_version: 1,
    extractor_kind: "builtin",
    graduation_state: "scripted",
    health_state: "healthy",
    is_stale: false,
    baseline_established: true,
    consecutive_suspect_runs: 0,
    active_record_count: 4,
    probation_verified_runs: 0,
    probation_required_runs: 2,
    latest_explore_state: null,
    last_run_at: "2026-12-11T08:00:00Z",
    last_healthy_at: "2026-12-11T08:00:00Z",
    last_run_status: "ok",
    radar_id: "rad_01",
    schedule_enabled: false,
    schedule_interval_s: 3600,
    notify_on_gone: false,
    next_run_at: null,
    consecutive_fetch_errors: 0,
    ...overrides,
  };
}

function makeSourceDetail(
  overrides: Partial<SourceDetailDTO> = {},
): SourceDetailDTO {
  return {
    ...makeSourceSummary(),
    record_key: ["id"],
    record_schema: {
      fields: [
        { name: "id", type: "str", required: true, track_changes: false },
        { name: "title", type: "str", required: true, track_changes: true },
      ],
    },
    schema_locked: true,
    last_error_message: null,
    latest_run_summary: null,
    latest_probation_failure: null,
    repair_attempts_for_incident: 0,
    latest_repair_attempt: null,
    ...overrides,
  };
}

function makeBrief(overrides: Partial<BriefDTO> = {}): BriefDTO {
  return {
    brief_id: "brf_01",
    radar_id: "rad_01",
    source_id: "src_alpha",
    run_id: "run_02",
    status: "ok",
    headline: "Burs tutarlarında güncelleme",
    summary: "Alpha kaynağında 1 değişiklik tespit edildi.",
    items: [
      {
        source_id: "src_alpha",
        record_key: "ann-01",
        event_id: "evt_01",
        title: "TÜBİTAK Bursu",
        priority: "high",
        score: 0.91,
        reason: "Destek tutarı arttı.",
        url: "https://example.edu.tr/ann-01",
      },
    ],
    source_ids: ["src_alpha"],
    change_event_ids: ["evt_01"],
    model_used: "openrouter/free",
    llm_calls: 1,
    total_tokens: 540,
    probation_badge: null,
    created_at: "2026-12-11T08:10:00Z",
    ...overrides,
  };
}

function makeRadarSummary(
  overrides: Partial<RadarSummaryDTO> = {},
): RadarSummaryDTO {
  return {
    radar_id: "rad_01",
    name: "Burs Radarı",
    description: "Lisansüstü burs takibi",
    status: "active",
    enabled: true,
    member_count: 1,
    unread_alert_count: 2,
    latest_brief_at: "2026-12-11T08:10:00Z",
    latest_brief_headline: "Burs tutarlarında güncelleme",
    batch_running: false,
    created_at: "2026-12-10T08:00:00Z",
    updated_at: "2026-12-11T08:10:00Z",
    ...overrides,
  };
}

function makeRadarDetail(
  overrides: Partial<RadarDetailDTO> = {},
): RadarDetailDTO {
  return {
    ...makeRadarSummary(),
    sources: [makeSourceSummary()],
    recent_briefs: [makeBrief()],
    ...overrides,
  };
}

function makeAlert(overrides: Partial<AlertDTO> = {}): AlertDTO {
  return {
    alert_id: "alt_01",
    brief_id: "brf_01",
    radar_id: "rad_01",
    source_id: "src_alpha",
    run_id: "run_02",
    severity: "high",
    title: "Burs tutarlarında güncelleme",
    body: "TÜBİTAK Bursu güncellendi.",
    links: [
      {
        label: "TÜBİTAK Bursu",
        url: "https://example.edu.tr/ann-01",
        source_id: "src_alpha",
        record_key: "ann-01",
      },
    ],
    probation_badge: null,
    read_at: null,
    created_at: "2026-12-11T08:10:00Z",
    ...overrides,
  };
}

function makeFeedback(overrides: Partial<FeedbackDTO> = {}): FeedbackDTO {
  return {
    feedback_id: "fbk_01",
    source_id: "src_alpha",
    record_key: "ann-01",
    event_id: "evt_01",
    brief_id: "brf_01",
    vote: "up",
    note: "Önemli duyuru",
    created_at: "2026-12-11T08:15:00Z",
    updated_at: "2026-12-11T08:15:00Z",
    ...overrides,
  };
}

function createMockClient(
  overrides: Partial<RadarsAndAlertsClient> = {},
): RadarsAndAlertsClient {
  return {
    fetchRadars: vi.fn<RadarsAndAlertsClient["fetchRadars"]>().mockResolvedValue({
      radars: [makeRadarSummary()],
    } satisfies RadarsListResponse),
    createRadar: vi
      .fn<RadarsAndAlertsClient["createRadar"]>()
      .mockResolvedValue(makeRadarDetail({ radar_id: "rad_new", name: "Yeni Grup" })),
    fetchRadarDetail: vi
      .fn<RadarsAndAlertsClient["fetchRadarDetail"]>()
      .mockResolvedValue(makeRadarDetail()),
    updateRadar: vi
      .fn<RadarsAndAlertsClient["updateRadar"]>()
      .mockResolvedValue(makeRadarDetail({ status: "paused", enabled: false })),
    deleteRadar: vi
      .fn<RadarsAndAlertsClient["deleteRadar"]>()
      .mockResolvedValue(undefined),
    triggerRadarRun: vi
      .fn<RadarsAndAlertsClient["triggerRadarRun"]>()
      .mockResolvedValue({
        radar_id: "rad_01",
        status: "accepted",
        accepted_source_ids: ["src_alpha"],
        skipped_source_ids: [],
        started_at: "2026-12-11T08:20:00Z",
      } satisfies RadarBatchStartResponse),
    updateSourceSchedule: vi
      .fn<RadarsAndAlertsClient["updateSourceSchedule"]>()
      .mockResolvedValue(
        makeSourceDetail({
          schedule_enabled: true,
          schedule_interval_s: 1800,
          notify_on_gone: true,
          next_run_at: "2026-12-11T08:50:00Z",
        }),
      ),
    fetchBriefs: vi.fn<RadarsAndAlertsClient["fetchBriefs"]>().mockResolvedValue({
      items: [makeBrief()],
      next_cursor: null,
    } satisfies BriefsListResponse),
    fetchAlerts: vi.fn<RadarsAndAlertsClient["fetchAlerts"]>().mockResolvedValue({
      items: [
        makeAlert({ alert_id: "alt_01" }),
        makeAlert({ alert_id: "alt_02", severity: "medium" }),
      ],
      unread_count: 2,
      next_cursor: "cur_a2",
    } satisfies AlertsListResponse),
    markAlertRead: vi
      .fn<RadarsAndAlertsClient["markAlertRead"]>()
      .mockResolvedValue(makeAlert({ alert_id: "alt_01", read_at: "2026-12-11T08:25:00Z" })),
    markAllAlertsRead: vi
      .fn<RadarsAndAlertsClient["markAllAlertsRead"]>()
      .mockResolvedValue({
        updated_count: 2,
        unread_count: 0,
      } satisfies AlertsReadAllResponse),
    fetchFeedback: vi
      .fn<RadarsAndAlertsClient["fetchFeedback"]>()
      .mockResolvedValue({
        items: [makeFeedback()],
      } satisfies FeedbackListResponse),
    submitFeedback: vi
      .fn<RadarsAndAlertsClient["submitFeedback"]>()
      .mockResolvedValue(makeFeedback({ vote: "down", note: "İlgisiz" })),
    deleteFeedback: vi
      .fn<RadarsAndAlertsClient["deleteFeedback"]>()
      .mockResolvedValue(undefined),
    ...overrides,
  };
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("useRadarsAndAlerts", () => {
  it("loads initial radars, alerts, active source briefs (limit=10), and feedback keyed by \\u001f composite key", async () => {
    const client = createMockClient();

    const { result } = renderHook(() =>
      useRadarsAndAlerts({
        activeSourceId: "src_alpha",
        client,
      }),
    );

    await act(async () => {
      await flushMicrotasks();
    });

    expect(result.current.radarsLoading).toBe(false);
    expect(result.current.radarsError).toBeNull();
    expect(result.current.radars).toHaveLength(1);
    expect(result.current.radars[0]?.radar_id).toBe("rad_01");

    expect(result.current.alertsLoading).toBe(false);
    expect(result.current.alerts.map((a) => a.alert_id)).toEqual([
      "alt_01",
      "alt_02",
    ]);
    expect(result.current.alertsNextCursor).toBe("cur_a2");
    expect(result.current.unreadAlertCount).toBe(2);

    expect(result.current.sourceBriefsLoading).toBe(false);
    expect(result.current.sourceBriefs).toHaveLength(1);
    expect(client.fetchBriefs).toHaveBeenCalledWith(
      { sourceId: "src_alpha", limit: 10 },
      expect.any(AbortSignal),
    );

    const compositeKey = makeFeedbackKey("src_alpha", "ann-01");
    expect(compositeKey).toBe(`src_alpha${FEEDBACK_KEY_SEPARATOR}ann-01`);
    expect(result.current.feedbackByKey[compositeKey]?.feedback_id).toBe("fbk_01");
  });

  it("supports cursor loadMoreAlerts deduplication and setAlertsFilter", async () => {
    const fetchAlerts = vi
      .fn<RadarsAndAlertsClient["fetchAlerts"]>()
      .mockResolvedValueOnce({
        items: [makeAlert({ alert_id: "alt_01" })],
        unread_count: 2,
        next_cursor: "cur_a2",
      })
      .mockResolvedValueOnce({
        items: [
          makeAlert({ alert_id: "alt_01" }),
          makeAlert({ alert_id: "alt_02" }),
        ],
        unread_count: 2,
        next_cursor: null,
      })
      .mockResolvedValueOnce({
        items: [makeAlert({ alert_id: "alt_03", radar_id: "rad_01" })],
        unread_count: 1,
        next_cursor: null,
      });
    const client = createMockClient({ fetchAlerts });

    const { result } = renderHook(() => useRadarsAndAlerts({ client }));

    await act(async () => {
      await flushMicrotasks();
    });

    await act(async () => {
      await result.current.loadMoreAlerts();
      await flushMicrotasks();
    });

    expect(result.current.alerts.map((a) => a.alert_id)).toEqual([
      "alt_01",
      "alt_02",
    ]);
    expect(result.current.alertsNextCursor).toBeNull();
    expect(fetchAlerts).toHaveBeenNthCalledWith(
      2,
      {
        radarId: null,
        unreadOnly: false,
        limit: 50,
        cursor: "cur_a2",
      },
      expect.any(AbortSignal),
    );

    await act(async () => {
      result.current.setAlertsFilter({ unreadOnly: true, radarId: "rad_01" });
      await flushMicrotasks();
    });

    expect(result.current.alertsUnreadOnly).toBe(true);
    expect(result.current.alertsRadarFilter).toBe("rad_01");
    expect(result.current.alerts.map((a) => a.alert_id)).toEqual(["alt_03"]);
    expect(result.current.unreadAlertCount).toBe(1);
    expect(fetchAlerts).toHaveBeenNthCalledWith(
      3,
      {
        radarId: "rad_01",
        unreadOnly: true,
        limit: 50,
      },
      expect.any(AbortSignal),
    );
  });

  it("refreshes alerts, sourceBriefs, radarDetail, and radars on analyst.completed SSE and discards stale out-of-order burst responses", async () => {
    const slowAlertsBurst = createDeferred<AlertsListResponse>();
    const fastAlertsBurst = createDeferred<AlertsListResponse>();
    let alertsCall = 0;

    const fetchAlerts = vi.fn<RadarsAndAlertsClient["fetchAlerts"]>(
      (_params, _signal) => {
        alertsCall += 1;
        if (alertsCall === 1) {
          return Promise.resolve({
            items: [makeAlert({ alert_id: "alt_init" })],
            unread_count: 1,
            next_cursor: null,
          });
        }
        if (alertsCall === 2) {
          return slowAlertsBurst.promise;
        }
        return fastAlertsBurst.promise;
      },
    );

    const fetchBriefs = vi
      .fn<RadarsAndAlertsClient["fetchBriefs"]>()
      .mockResolvedValueOnce({ items: [makeBrief({ brief_id: "brf_init" })], next_cursor: null })
      .mockResolvedValue({ items: [makeBrief({ brief_id: "brf_newest" })], next_cursor: null });

    const fetchRadarDetail = vi
      .fn<RadarsAndAlertsClient["fetchRadarDetail"]>()
      .mockResolvedValueOnce(makeRadarDetail({ latest_brief_headline: "Eski özet" }))
      .mockResolvedValue(makeRadarDetail({ latest_brief_headline: "Yeni özet" }));

    const client = createMockClient({
      fetchAlerts,
      fetchBriefs,
      fetchRadarDetail,
    });

    const { result } = renderHook(() =>
      useRadarsAndAlerts({
        activeSourceId: "src_alpha",
        initialRadarId: "rad_01",
        client,
      }),
    );

    await act(async () => {
      await flushMicrotasks();
    });

    expect(result.current.radarDetail?.latest_brief_headline).toBe("Eski özet");

    const burstEvent1: FarenSSEEvent = {
      v: 1,
      event_id: "01JFA000000000000000000501",
      ts: "2026-12-11T08:30:00Z",
      radar_id: "rad_01",
      source_id: "src_alpha",
      run_id: "run_10",
      type: "analyst.completed",
      payload: {
        brief_id: "brf_stale",
        alert_id: "alt_stale",
        status: "ok",
        headline: "Eski anlık özet",
        item_count: 1,
        llm_calls: 1,
        total_tokens: 300,
      },
    };
    const burstEvent2: FarenSSEEvent = {
      ...burstEvent1,
      event_id: "01JFA000000000000000000502",
      ts: "2026-12-11T08:30:01Z",
      payload: {
        ...burstEvent1.payload,
        brief_id: "brf_newest",
        alert_id: "alt_newest",
        headline: "Yeni özet",
      },
    };

    // Rapid burst: event 1 starts slow request, event 2 supersedes it
    act(() => {
      result.current.handleSseEvent(burstEvent1);
      result.current.handleSseEvent(burstEvent2);
    });

    // Event 2 resolves first
    await act(async () => {
      fastAlertsBurst.resolve({
        items: [makeAlert({ alert_id: "alt_newest", title: "Yeni özet" })],
        unread_count: 3,
        next_cursor: null,
      });
      await flushMicrotasks();
    });

    expect(result.current.alerts.map((a) => a.alert_id)).toEqual(["alt_newest"]);
    expect(result.current.unreadAlertCount).toBe(3);
    expect(result.current.sourceBriefs[0]?.brief_id).toBe("brf_newest");
    expect(result.current.radarDetail?.latest_brief_headline).toBe("Yeni özet");

    // Stale event 1 resolves later — MUST NOT overwrite newer data!
    await act(async () => {
      slowAlertsBurst.resolve({
        items: [makeAlert({ alert_id: "alt_stale", title: "Eski anlık özet" })],
        unread_count: 99,
        next_cursor: null,
      });
      await flushMicrotasks();
    });

    expect(result.current.alerts.map((a) => a.alert_id)).toEqual(["alt_newest"]);
    expect(result.current.unreadAlertCount).toBe(3);
  });

  it("handles Group create, update, delete, 202 batch run, and 409 batch-running conflict", async () => {
    const triggerRadarRun = vi
      .fn<RadarsAndAlertsClient["triggerRadarRun"]>()
      .mockResolvedValueOnce({
        radar_id: "rad_new",
        status: "accepted",
        accepted_source_ids: ["src_alpha"],
        skipped_source_ids: [],
        started_at: "2026-12-11T08:40:00Z",
      })
      .mockRejectedValueOnce(new ApiError(409, "Batch already running"));

    const client = createMockClient({ triggerRadarRun });
    const onRadarMembershipChanged = vi.fn();

    const { result } = renderHook(() =>
      useRadarsAndAlerts({ client, onRadarMembershipChanged }),
    );

    await act(async () => {
      await flushMicrotasks();
    });

    // Create Radar
    let created: RadarDetailDTO | null = null;
    await act(async () => {
      created = await result.current.createRadarAction({
        name: "Yeni Grup",
        description: "Açıklama",
        source_ids: ["src_alpha"],
      });
      await flushMicrotasks();
    });

    expect(created).not.toBeNull();
    expect(result.current.selectedRadarId).toBe("rad_new");
    expect(result.current.radarDetail?.name).toBe("Yeni Grup");
    expect(onRadarMembershipChanged).toHaveBeenCalledTimes(1);

    // Update Radar
    await act(async () => {
      await result.current.updateRadarAction("rad_new", { status: "paused" });
      await flushMicrotasks();
    });
    expect(result.current.radarDetail?.status).toBe("paused");

    // Trigger 202 batch run
    let batchResult: RadarBatchStartResponse | null = null;
    await act(async () => {
      batchResult = await result.current.triggerRadarRunAction("rad_new");
      await flushMicrotasks();
    });
    expect(batchResult).not.toBeNull();
    expect(result.current.radarActionError).toBeNull();

    // Trigger 409 conflict -> clean Turkish conflict error message
    let conflictResult: RadarBatchStartResponse | null = null;
    await act(async () => {
      conflictResult = await result.current.triggerRadarRunAction("rad_new");
      await flushMicrotasks();
    });
    expect(conflictResult).toBeNull();
    expect(result.current.radarActionError).toBe(RADAR_BATCH_CONFLICT_TR);

    // Delete Radar clears selectedRadarId and radarDetail
    let deleted = false;
    await act(async () => {
      deleted = await result.current.deleteRadarAction("rad_new");
      await flushMicrotasks();
    });
    expect(deleted).toBe(true);
    expect(result.current.selectedRadarId).toBeNull();
    expect(result.current.radarDetail).toBeNull();
  });

  it("handles updateSourceScheduleAction success and 409 conflict cleanly", async () => {
    const updateSourceSchedule = vi
      .fn<RadarsAndAlertsClient["updateSourceSchedule"]>()
      .mockResolvedValueOnce(
        makeSourceDetail({
          schedule_enabled: true,
          schedule_interval_s: 900,
          notify_on_gone: true,
          radar_id: "rad_01",
        }),
      )
      .mockRejectedValueOnce(new ApiError(409, "Active batch run"));

    const onSourceScheduleUpdated = vi.fn();
    const client = createMockClient({ updateSourceSchedule });

    const { result } = renderHook(() =>
      useRadarsAndAlerts({ client, onSourceScheduleUpdated }),
    );

    await act(async () => {
      await flushMicrotasks();
    });

    await act(async () => {
      const updated = await result.current.updateSourceScheduleAction("src_alpha", {
        schedule_enabled: true,
        schedule_interval_s: 900,
        notify_on_gone: true,
        radar_id: "rad_01",
      });
      expect(updated?.schedule_enabled).toBe(true);
      await flushMicrotasks();
    });
    expect(onSourceScheduleUpdated).toHaveBeenCalledTimes(1);
    expect(result.current.scheduleError).toBeNull();

    await act(async () => {
      const failed = await result.current.updateSourceScheduleAction("src_alpha", {
        radar_id: null,
      });
      expect(failed).toBeNull();
      await flushMicrotasks();
    });
    expect(result.current.scheduleError).toBe(SCHEDULE_CONFLICT_TR);
  });

  it("handles markAlertReadAction and markAllAlertsReadAction and updates unreadAlertCount accurately", async () => {
    const client = createMockClient();

    const { result } = renderHook(() => useRadarsAndAlerts({ client }));

    await act(async () => {
      await flushMicrotasks();
    });

    expect(result.current.unreadAlertCount).toBe(2);

    await act(async () => {
      await result.current.markAlertReadAction("alt_01");
      await flushMicrotasks();
    });

    expect(result.current.unreadAlertCount).toBe(1);
    expect(result.current.alerts.find((a) => a.alert_id === "alt_01")?.read_at).toBe(
      "2026-12-11T08:25:00Z",
    );

    await act(async () => {
      await result.current.markAllAlertsReadAction();
      await flushMicrotasks();
    });

    expect(result.current.unreadAlertCount).toBe(0);
    expect(result.current.alerts.every((a) => a.read_at !== null)).toBe(true);
  });

  it("handles submitFeedbackAction and deleteFeedbackAction toggle-off with collision-free \\u001f keys", async () => {
    const submitFeedback = vi
      .fn<RadarsAndAlertsClient["submitFeedback"]>()
      .mockResolvedValueOnce(
        makeFeedback({
          feedback_id: "fbk_a",
          source_id: "a:b",
          record_key: "c",
          vote: "up",
          note: "İlk kayıt",
        }),
      )
      .mockResolvedValueOnce(
        makeFeedback({
          feedback_id: "fbk_b",
          source_id: "a",
          record_key: "b:c",
          vote: "down",
          note: "İkinci kayıt",
        }),
      );
    const client = createMockClient({
      submitFeedback,
      fetchFeedback: vi.fn().mockResolvedValue({ items: [] }),
    });

    const { result } = renderHook(() =>
      useRadarsAndAlerts({ activeSourceId: "a:b", client }),
    );

    await act(async () => {
      await flushMicrotasks();
    });

    await act(async () => {
      await result.current.submitFeedbackAction({
        source_id: "a:b",
        record_key: "c",
        vote: "up",
        note: "İlk kayıt",
      });
      await result.current.submitFeedbackAction({
        source_id: "a",
        record_key: "b:c",
        vote: "down",
        note: "İkinci kayıt",
      });
      await flushMicrotasks();
    });

    const key1 = makeFeedbackKey("a:b", "c");
    const key2 = makeFeedbackKey("a", "b:c");
    expect(key1).not.toBe(key2);
    expect(result.current.feedbackByKey[key1]?.vote).toBe("up");
    expect(result.current.feedbackByKey[key2]?.vote).toBe("down");

    await act(async () => {
      const removed = await result.current.deleteFeedbackAction("fbk_a", "a:b", "c");
      expect(removed).toBe(true);
      await flushMicrotasks();
    });

    expect(client.deleteFeedback).toHaveBeenCalledWith(
      "fbk_a",
      expect.any(AbortSignal),
    );
    expect(result.current.feedbackByKey[key1]).toBeUndefined();
    expect(result.current.feedbackByKey[key2]?.vote).toBe("down");
  });

  it("selectRadar loads and clears radarDetail cleanly without aborting active source feedback", async () => {
    const fetchFeedback = vi.fn<RadarsAndAlertsClient["fetchFeedback"]>(
      async (params) => {
        if (params?.sourceId === "src_alpha") {
          return { items: [makeFeedback({ feedback_id: "fbk_src", record_key: "ann-01" })] };
        }
        return { items: [makeFeedback({ feedback_id: "fbk_rad", source_id: "src_beta", record_key: "ann-02" })] };
      },
    );
    const client = createMockClient({ fetchFeedback });

    const { result } = renderHook(() =>
      useRadarsAndAlerts({ activeSourceId: "src_alpha", client }),
    );

    await act(async () => {
      await flushMicrotasks();
    });

    expect(result.current.selectedRadarId).toBeNull();
    expect(result.current.radarDetail).toBeNull();

    await act(async () => {
      result.current.selectRadar("rad_01");
      await flushMicrotasks();
    });

    expect(result.current.selectedRadarId).toBe("rad_01");
    expect(result.current.radarDetail?.radar_id).toBe("rad_01");
    expect(
      result.current.feedbackByKey[makeFeedbackKey("src_alpha", "ann-01")]?.feedback_id,
    ).toBe("fbk_src");
    expect(
      result.current.feedbackByKey[makeFeedbackKey("src_beta", "ann-02")]?.feedback_id,
    ).toBe("fbk_rad");

    await act(async () => {
      result.current.selectRadar(null);
      await flushMicrotasks();
    });

    expect(result.current.selectedRadarId).toBeNull();
    expect(result.current.radarDetail).toBeNull();
    // Clearing radar selection also clears radar-scoped feedback while preserving active source feedback
    expect(
      result.current.feedbackByKey[makeFeedbackKey("src_alpha", "ann-01")]?.feedback_id,
    ).toBe("fbk_src");
    expect(
      result.current.feedbackByKey[makeFeedbackKey("src_beta", "ann-02")],
    ).toBeUndefined();
  });

  it("reconciles feedbackByKey authoritatively on empty [] responses, aborts stale scope loads on switch/delete, and reloads feedback on refreshAll", async () => {
    const slowSourceAlphaFb = createDeferred<FeedbackListResponse>();
    let alphaCalls = 0;

    const fetchFeedback = vi.fn<RadarsAndAlertsClient["fetchFeedback"]>(
      async (params) => {
        if (params?.sourceId === "src_alpha") {
          alphaCalls += 1;
          if (alphaCalls === 1) {
            return {
              items: [makeFeedback({ feedback_id: "fbk_a1", source_id: "src_alpha", record_key: "ann-01" })],
            };
          }
          if (alphaCalls === 2) {
            // Simulates server reset (D5) wiping all feedback for src_alpha
            return { items: [] };
          }
          return slowSourceAlphaFb.promise;
        }
        if (params?.sourceId === "src_beta") {
          return {
            items: [makeFeedback({ feedback_id: "fbk_b1", source_id: "src_beta", record_key: "ann-02" })],
          };
        }
        return { items: [] };
      },
    );
    const client = createMockClient({ fetchFeedback });

    const { result, rerender } = renderHook(
      ({ activeSourceId }: { activeSourceId: string | null }) =>
        useRadarsAndAlerts({ activeSourceId, client }),
      { initialProps: { activeSourceId: "src_alpha" as string | null } },
    );

    await act(async () => {
      await flushMicrotasks();
    });
    expect(
      result.current.feedbackByKey[makeFeedbackKey("src_alpha", "ann-01")]?.feedback_id,
    ).toBe("fbk_a1");

    // refreshAll() reloads active source feedback; empty [] response MUST clear stale entries
    await act(async () => {
      await result.current.refreshAll();
      await flushMicrotasks();
    });
    expect(
      result.current.feedbackByKey[makeFeedbackKey("src_alpha", "ann-01")],
    ).toBeUndefined();
    expect(result.current.feedbackByKey).toEqual({});

    // Start slow refresh for src_alpha, then switch activeSourceId -> src_beta before it resolves
    act(() => {
      void result.current.refreshAll();
    });
    rerender({ activeSourceId: "src_beta" });
    await act(async () => {
      await flushMicrotasks();
    });
    expect(
      result.current.feedbackByKey[makeFeedbackKey("src_beta", "ann-02")]?.feedback_id,
    ).toBe("fbk_b1");

    // Late resolution from aborted src_alpha request MUST NOT leak into src_beta scope
    await act(async () => {
      slowSourceAlphaFb.resolve({
        items: [makeFeedback({ feedback_id: "fbk_stale", source_id: "src_alpha", record_key: "ann-stale" })],
      });
      await flushMicrotasks();
    });
    expect(
      result.current.feedbackByKey[makeFeedbackKey("src_alpha", "ann-stale")],
    ).toBeUndefined();
    expect(
      result.current.feedbackByKey[makeFeedbackKey("src_beta", "ann-02")]?.feedback_id,
    ).toBe("fbk_b1");

    // Clearing activeSourceId clears source-scoped feedback immediately
    rerender({ activeSourceId: null });
    await act(async () => {
      await flushMicrotasks();
    });
    expect(result.current.feedbackByKey).toEqual({});
  });

  it("clears alertsNextCursor on markAllAlertsReadAction in unreadOnly mode and keeps concurrent markAlertReadAction idempotent", async () => {
    const readDeferred = createDeferred<AlertDTO>();
    const markAlertRead = vi
      .fn<RadarsAndAlertsClient["markAlertRead"]>()
      .mockReturnValueOnce(readDeferred.promise);

    const fetchAlerts = vi
      .fn<RadarsAndAlertsClient["fetchAlerts"]>()
      .mockResolvedValueOnce({
        items: [
          makeAlert({ alert_id: "alt_01", radar_id: "rad_01" }),
          makeAlert({ alert_id: "alt_02", radar_id: "rad_01" }),
        ],
        unread_count: 2,
        next_cursor: "cur_unread_2",
      })
      .mockResolvedValueOnce({
        items: [
          makeAlert({ alert_id: "alt_01", radar_id: "rad_01" }),
          makeAlert({ alert_id: "alt_02", radar_id: "rad_01" }),
        ],
        unread_count: 2,
        next_cursor: "cur_unread_2",
      });

    const client = createMockClient({ fetchAlerts, markAlertRead });

    const { result } = renderHook(() =>
      useRadarsAndAlerts({ initialRadarId: "rad_01", client }),
    );

    await act(async () => {
      await flushMicrotasks();
    });

    // Enable unreadOnly filter so cursor pagination is active over unread alerts
    await act(async () => {
      result.current.setAlertsFilter({ unreadOnly: true });
      await flushMicrotasks();
    });
    expect(result.current.alertsUnreadOnly).toBe(true);
    expect(result.current.alertsNextCursor).toBe("cur_unread_2");
    expect(result.current.unreadAlertCount).toBe(2);

    // Fire two concurrent markAlertReadAction("alt_01") calls: must deduplicate & decrement ONCE
    let p1!: Promise<AlertDTO | null>;
    let p2!: Promise<AlertDTO | null>;
    act(() => {
      p1 = result.current.markAlertReadAction("alt_01");
      p2 = result.current.markAlertReadAction("alt_01");
    });

    await act(async () => {
      readDeferred.resolve(
        makeAlert({
          alert_id: "alt_01",
          radar_id: "rad_01",
          read_at: "2026-12-11T09:00:00Z",
        }),
      );
      await Promise.all([p1, p2]);
      await flushMicrotasks();
    });

    expect(markAlertRead).toHaveBeenCalledTimes(1);
    expect(result.current.unreadAlertCount).toBe(1);
    expect(result.current.alerts.map((a) => a.alert_id)).toEqual(["alt_02"]);
    // Selected radarDetail also refreshed because updated.radar_id === selectedRadarId
    expect(client.fetchRadarDetail).toHaveBeenCalledTimes(2);

    // markAllAlertsReadAction in unreadOnly mode MUST clear stale alertsNextCursor and refresh radarDetail
    await act(async () => {
      await result.current.markAllAlertsReadAction();
      await flushMicrotasks();
    });

    expect(result.current.unreadAlertCount).toBe(0);
    expect(result.current.alerts).toEqual([]);
    expect(result.current.alertsNextCursor).toBeNull();
    expect(client.fetchRadarDetail).toHaveBeenCalledTimes(3);
  });

  it("handles updateRadarAction 409, deleteRadarAction 409 (with refreshRadars), and empty group run notice", async () => {
    const updateRadar = vi
      .fn<RadarsAndAlertsClient["updateRadar"]>()
      .mockRejectedValueOnce(new ApiError(409, "Batch in progress"));
    const deleteRadar = vi
      .fn<RadarsAndAlertsClient["deleteRadar"]>()
      .mockRejectedValueOnce(new ApiError(409, "Batch in progress"));
    const triggerRadarRun = vi
      .fn<RadarsAndAlertsClient["triggerRadarRun"]>()
      .mockResolvedValueOnce({
        radar_id: "rad_01",
        status: "accepted",
        accepted_source_ids: [],
        skipped_source_ids: [],
        started_at: "2026-12-11T09:05:00Z",
      });

    const client = createMockClient({
      updateRadar,
      deleteRadar,
      triggerRadarRun,
    });

    const { result } = renderHook(() =>
      useRadarsAndAlerts({ initialRadarId: "rad_01", client }),
    );

    await act(async () => {
      await flushMicrotasks();
    });

    const initialRadarsCalls = vi.mocked(client.fetchRadars).mock.calls.length;

    await act(async () => {
      const updated = await result.current.updateRadarAction("rad_01", {
        name: "Çakışan Ad",
      });
      expect(updated).toBeNull();
      await flushMicrotasks();
    });
    expect(result.current.radarActionError).toBe(RADAR_EDIT_CONFLICT_TR);
    expect(vi.mocked(client.fetchRadars).mock.calls.length).toBeGreaterThan(
      initialRadarsCalls,
    );

    const afterUpdateCalls = vi.mocked(client.fetchRadars).mock.calls.length;

    await act(async () => {
      const deleted = await result.current.deleteRadarAction("rad_01");
      expect(deleted).toBe(false);
      await flushMicrotasks();
    });
    expect(result.current.radarActionError).toBe(RADAR_DELETE_CONFLICT_TR);
    expect(vi.mocked(client.fetchRadars).mock.calls.length).toBeGreaterThan(
      afterUpdateCalls,
    );

    // Empty radar batch run sets calm Turkish notice
    await act(async () => {
      const res = await result.current.triggerRadarRunAction("rad_01");
      expect(res?.accepted_source_ids).toEqual([]);
      await flushMicrotasks();
    });
    expect(result.current.radarActionNotice).toBe(
      "Bu grupta henüz bağlı kaynak yok",
    );
  });

  it("never exposes raw English backend ApiError details on 404/409/500 responses (D1)", async () => {
    const submitFeedback = vi
      .fn<RadarsAndAlertsClient["submitFeedback"]>()
      .mockRejectedValueOnce(new ApiError(404, "Brief not found: 'brf_99'"));
    const fetchRadarDetail = vi
      .fn<RadarsAndAlertsClient["fetchRadarDetail"]>()
      .mockRejectedValueOnce(new ApiError(404, "Radar not found: 'rad_missing'"));
    const createRadar = vi
      .fn<RadarsAndAlertsClient["createRadar"]>()
      .mockRejectedValueOnce(
        new ApiError(
          409,
          "Cannot detach source 'src_1' while Radar 'rad_01' has an active batch run",
        ),
      );

    const client = createMockClient({
      submitFeedback,
      fetchRadarDetail,
      createRadar,
    });

    const { result } = renderHook(() =>
      useRadarsAndAlerts({ initialRadarId: "rad_missing", client }),
    );

    await act(async () => {
      await flushMicrotasks();
    });

    expect(result.current.radarDetailError).toBe("Seçili grup bulunamadı.");
    expect(result.current.radarDetailError).not.toMatch(/not found|rad_missing/i);

    await act(async () => {
      await result.current.submitFeedbackAction({
        source_id: "src_1",
        record_key: "SCH-1",
        vote: "up",
      });
      await flushMicrotasks();
    });

    expect(result.current.feedbackError).toBe("İlgili kayıt artık mevcut değil.");
    expect(result.current.feedbackError).not.toMatch(/Brief|not found|brf_/i);

    await act(async () => {
      await result.current.createRadarAction({
        name: "Yeni Grup",
        description: "Test",
        source_ids: ["src_1"],
      });
      await flushMicrotasks();
    });

    expect(result.current.radarActionError).toBe(RADAR_EDIT_CONFLICT_TR);
    expect(result.current.radarActionError).not.toMatch(/Cannot detach|batch run/i);
  });
});
