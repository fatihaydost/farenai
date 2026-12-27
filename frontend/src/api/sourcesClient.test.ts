import { afterEach, describe, expect, it, vi } from "vitest";

import type { components } from "./generated";
import * as sourcesClientModule from "./sourcesClient";
import {
  ApiError,
  approveExploreSession,
  createRadar,
  deleteFeedback,
  deleteRadar,
  deleteUnapprovedSource,
  fetchAlerts,
  fetchBriefs,
  fetchFeedback,
  fetchHealth,
  fetchRadarDetail,
  fetchRadars,
  fetchSourceChangeEvents,
  fetchSourceDetail,
  fetchSourceExploreSession,
  fetchSourceProbation,
  fetchSourceRecords,
  fetchSources,
  markAlertRead,
  markAllAlertsRead,
  reExploreSource,
  rebaselineSource,
  rejectExploreSession,
  startSourceExplore,
  submitFeedback,
  triggerRadarRun,
  triggerSourceRepair,
  triggerSourceRun,
  updateRadar,
  updateSourceSchedule,
  type AlertDTO,
  type AlertLinkDTO,
  type AlertSeverity,
  type AlertsListResponse,
  type AlertsReadAllResponse,
  type BriefDTO,
  type BriefItemScoreDTO,
  type BriefStatus,
  type BriefsListResponse,
  type CanaryDiffRowDTO,
  type CanaryDiffStatus,
  type Expectations,
  type ExploreApproveResponse,
  type ExploreCandidateSpecSummaryDTO,
  type ExploreRejectRequest,
  type ExploreRejectResponse,
  type ExploreSessionDTO,
  type ExploreSessionState,
  type ExploreStartRequest,
  type ExploreStartResponse,
  type ExtractorKind,
  type FeedbackCreateRequest,
  type FeedbackDTO,
  type FeedbackListResponse,
  type FeedbackVote,
  type LatestRunSummaryDTO,
  type ProbationOutcome,
  type ProbationStatusResponse,
  type ProbationVerificationDTO,
  type RadarBatchStartResponse,
  type RadarCreateRequest,
  type RadarDetailDTO,
  type RadarStatus,
  type RadarSummaryDTO,
  type RadarUpdateRequest,
  type RadarsListResponse,
  type ReExploreRequest,
  type SourceRebaselineRequest,
  type SourceRebaselineResponse,
  type SourceScheduleUpdateRequest,
} from "./sourcesClient";

type SourceSummaryDTO = components["schemas"]["SourceSummaryDTO"];
type SourceDetailDTO = components["schemas"]["SourceDetailDTO"];
type RecordDTO = components["schemas"]["RecordDTO"];
type RecordsListResponse = components["schemas"]["RecordsListResponse"];
type ChangeEventDTO = components["schemas"]["ChangeEventDTO"];
type ChangeEventsListResponse = components["schemas"]["ChangeEventsListResponse"];
type RunTriggerResponse = components["schemas"]["RunTriggerResponse"];

function makeJsonResponse(
  body: unknown,
  status = 200,
  statusText = "",
): Response {
  return new Response(JSON.stringify(body), {
    status,
    statusText,
    headers: { "Content-Type": "application/json" },
  });
}

function makeSourceSummary(
  overrides: Partial<SourceSummaryDTO> = {},
): SourceSummaryDTO {
  return {
    source_id: "src_alpha",
    name: "Alpha Scholarships",
    seed_url: "http://127.0.0.1:8765/announcements",
    active_spec_version: 1,
    extractor_kind: "builtin",
    fetch_tier: "static_http",
    graduation_state: "scripted",
    health_state: "healthy",
    is_stale: false,
    baseline_established: true,
    consecutive_suspect_runs: 0,
    active_record_count: 6,
    probation_verified_runs: 0,
    probation_required_runs: 2,
    latest_explore_state: null,
    last_run_at: "2026-12-10T08:00:00Z",
    last_healthy_at: "2026-12-10T08:00:00Z",
    last_run_status: "ok",
    radar_id: null,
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
        { name: "deadline", type: "date", required: true, track_changes: true },
        { name: "stipend", type: "int", required: false, track_changes: true },
        { name: "url", type: "url", required: false, track_changes: true },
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

function makeRecord(overrides: Partial<RecordDTO> = {}): RecordDTO {
  return {
    record_key: "ann-01",
    data: {
      id: "ann-01",
      title: "Alpha Grant",
      deadline: "2026-07-01",
      stipend: 1500,
      url: "http://127.0.0.1:8765/a/1",
    },
    status: "active",
    first_seen: "2026-12-09T08:00:00Z",
    last_seen: "2026-12-10T08:00:00Z",
    ...overrides,
  };
}

function makeRecordsListResponse(
  overrides: Partial<RecordsListResponse> = {},
): RecordsListResponse {
  return {
    source_id: "src_alpha",
    is_stale: false,
    records: [makeRecord()],
    total_count: 1,
    next_cursor: null,
    ...overrides,
  };
}

function makeChangeEvent(
  overrides: Partial<ChangeEventDTO> = {},
): ChangeEventDTO {
  return {
    event_id: "evt_01",
    source_id: "src_alpha",
    run_id: "run_02",
    record_key: "ann-01",
    kind: "changed",
    changed_fields: ["stipend"],
    before: { stipend: 1500 },
    after: { stipend: 1750 },
    quarantined: false,
    created_at: "2026-12-10T08:00:00Z",
    ...overrides,
  };
}

function makeChangeEventsListResponse(
  overrides: Partial<ChangeEventsListResponse> = {},
): ChangeEventsListResponse {
  return {
    source_id: "src_alpha",
    events: [makeChangeEvent()],
    total_count: 1,
    next_cursor: null,
    ...overrides,
  };
}

function makeRunTriggerResponse(
  overrides: Partial<RunTriggerResponse> = {},
): RunTriggerResponse {
  return {
    run_id: "run_03",
    source_id: "src_alpha",
    status: "ok",
    records_extracted: 6,
    changes_detected: 2,
    health_state: "healthy",
    is_stale: false,
    duration_ms: 142.5,
    ...overrides,
  };
}

afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("ApiError", () => {
  it("sets status, detail, message, and isConflict accurately for 409 vs non-409 statuses", () => {
    const conflict = new ApiError(409, "Run already in progress");
    expect(conflict).toBeInstanceOf(Error);
    expect(conflict).toBeInstanceOf(ApiError);
    expect(conflict.name).toBe("ApiError");
    expect(conflict.status).toBe(409);
    expect(conflict.detail).toBe("Run already in progress");
    expect(conflict.message).toBe("Run already in progress");
    expect(conflict.isConflict).toBe(true);

    const notFound = new ApiError(404, "Source not found");
    expect(notFound.status).toBe(404);
    expect(notFound.isConflict).toBe(false);
  });
});

describe("fetchSources", () => {
  it("fetches and parses GET /api/sources with Accept header, no-store cache, and AbortSignal", async () => {
    const controller = new AbortController();
    const expected: SourceSummaryDTO[] = [
      makeSourceSummary(),
      makeSourceSummary({
        source_id: "src_beta",
        name: "Beta Grants",
        graduation_state: "exploring",
        health_state: "suspect",
        is_stale: true,
        baseline_established: false,
        consecutive_suspect_runs: 1,
        active_record_count: 0,
        last_run_at: null,
        last_healthy_at: null,
        last_run_status: null,
      }),
    ];
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected));
    vi.stubGlobal("fetch", fetchMock);

    const result = await fetchSources(controller.signal);

    expect(result).toEqual(expected);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith("/api/sources", {
      method: "GET",
      headers: { Accept: "application/json" },
      cache: "no-store",
      signal: controller.signal,
    });
  });

  it("supports an empty sources array", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse([]));
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSources()).resolves.toEqual([]);
  });

  it("normalizes omitted optional nullable fields on SourceSummaryDTO to null", async () => {
    const minimalItem = {
      source_id: "src_minimal",
      name: "Minimal Source",
      seed_url: "http://127.0.0.1:8765/minimal",
      active_spec_version: 1,
      graduation_state: "exploring",
      health_state: "healthy",
      is_stale: false,
      baseline_established: false,
      consecutive_suspect_runs: 0,
      active_record_count: 0,
    };
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse([minimalItem]));
    vi.stubGlobal("fetch", fetchMock);

    const result = await fetchSources();
    expect(result).toEqual([
      {
        ...minimalItem,
        extractor_kind: null,
        fetch_tier: null,
        probation_verified_runs: 0,
        probation_required_runs: 2,
        latest_explore_state: null,
        last_run_at: null,
        last_healthy_at: null,
        last_run_status: null,
        radar_id: null,
        schedule_enabled: false,
        schedule_interval_s: 1800,
        notify_on_gone: false,
        next_run_at: null,
        consecutive_fetch_errors: 0,
      },
    ]);
  });

  it("accepts all M1 last_run_status values including 'running' and 'interrupted'", async () => {
    const expected: SourceSummaryDTO[] = [
      makeSourceSummary({ source_id: "src_running", last_run_status: "running" }),
      makeSourceSummary({ source_id: "src_interrupted", last_run_status: "interrupted" }),
    ];
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected));
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSources()).resolves.toEqual(expected);
  });

  it("rejects malformed JSON and unexpected payload shapes", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(new Response("{not-json", { status: 200 }))
      .mockResolvedValueOnce(makeJsonResponse({ sources: [] }))
      .mockResolvedValueOnce(
        makeJsonResponse([{ ...makeSourceSummary(), health_state: "broken" }]),
      )
      .mockResolvedValueOnce(
        makeJsonResponse([{ ...makeSourceSummary(), active_spec_version: 0 }]),
      )
      .mockResolvedValueOnce(
        makeJsonResponse([{ ...makeSourceSummary(), active_record_count: -1 }]),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSources()).rejects.toThrow(ApiError);
    await expect(fetchSources()).rejects.toThrow(ApiError);
    await expect(fetchSources()).rejects.toThrow(ApiError);
    await expect(fetchSources()).rejects.toThrow(ApiError);
    await expect(fetchSources()).rejects.toThrow(ApiError);
  });
});

describe("fetchSourceDetail", () => {
  it("fetches GET /api/sources/{source_id} with encodeURIComponent and AbortSignal passthrough", async () => {
    const controller = new AbortController();
    const rawId = "src/alpha beta?x=1#top";
    const expected = makeSourceDetail({
      source_id: rawId,
      last_run_status: "fetch_error",
      last_error_message: "HTTP 403 Forbidden",
    });
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected));
    vi.stubGlobal("fetch", fetchMock);

    const result = await fetchSourceDetail(rawId, controller.signal);

    expect(result).toEqual(expected);
    expect(fetchMock).toHaveBeenCalledWith(
      `/api/sources/${encodeURIComponent(rawId)}`,
      {
        method: "GET",
        headers: { Accept: "application/json" },
        cache: "no-store",
        signal: controller.signal,
      },
    );
  });

  it("extracts JSON detail string on 404 Not Found with isConflict === false", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        makeJsonResponse({ detail: "Source not found: 'src_missing'" }, 404, "Not Found"),
      );
    vi.stubGlobal("fetch", fetchMock);

    let caught: unknown;
    try {
      await fetchSourceDetail("src_missing");
    } catch (error: unknown) {
      caught = error;
    }

    expect(caught).toBeInstanceOf(ApiError);
    const apiErr = caught as ApiError;
    expect(apiErr.status).toBe(404);
    expect(apiErr.detail).toBe("Source not found: 'src_missing'");
    expect(apiErr.isConflict).toBe(false);
  });

  it("falls back to HTTP status text (or HTTP <status>) on non-JSON 500 error responses", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        new Response("<html>500 Error</html>", {
          status: 500,
          statusText: "Internal Server Error",
          headers: { "Content-Type": "text/html" },
        }),
      )
      .mockResolvedValueOnce(new Response("", { status: 503 }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSourceDetail("src_alpha")).rejects.toMatchObject({
      name: "ApiError",
      status: 500,
      detail: "Internal Server Error",
      isConflict: false,
    });

    await expect(fetchSourceDetail("src_alpha")).rejects.toMatchObject({
      name: "ApiError",
      status: 503,
      detail: "HTTP 503",
      isConflict: false,
    });
  });

  it("rejects blank sourceId and invalid SourceDetailDTO shapes", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        makeJsonResponse({ ...makeSourceDetail(), record_schema: { fields: [] } }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({ ...makeSourceDetail(), record_key: [] }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeSourceDetail(),
          record_schema: {
            fields: [{ name: "x", type: "blob", required: true, track_changes: true }],
          },
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({ ...makeSourceDetail(), last_error_message: "   " }),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSourceDetail("   ")).rejects.toThrow(/sourceId/i);
    expect(fetchMock).not.toHaveBeenCalled();

    await expect(fetchSourceDetail("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceDetail("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceDetail("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceDetail("src_alpha")).rejects.toThrow(ApiError);
  });
});

describe("fetchSourceRecords", () => {
  it("forwards status, limit, cursor query params and AbortSignal with URL-encoded sourceId", async () => {
    const controller = new AbortController();
    const expected = makeRecordsListResponse({
      source_id: "src/with space",
      total_count: 12,
      next_cursor: "eyJrIjoiYW5uLTA1In0=",
    });
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected));
    vi.stubGlobal("fetch", fetchMock);

    const result = await fetchSourceRecords("src/with space", {
      status: "active",
      limit: 25,
      cursor: "cur+1/2==",
      signal: controller.signal,
    });

    expect(result).toEqual(expected);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/sources/src%2Fwith%20space/records?status=active&limit=25&cursor=cur%2B1%2F2%3D%3D",
      {
        method: "GET",
        headers: { Accept: "application/json" },
        cache: "no-store",
        signal: controller.signal,
      },
    );
  });

  it("omits query string when no options or null cursor are provided", async () => {
    const expected = makeRecordsListResponse();
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected))
      .mockResolvedValueOnce(makeJsonResponse(expected));
    vi.stubGlobal("fetch", fetchMock);

    await fetchSourceRecords("src_alpha");
    await fetchSourceRecords("src_alpha", { cursor: null });

    expect(fetchMock).toHaveBeenNthCalledWith(1, "/api/sources/src_alpha/records", {
      method: "GET",
      headers: { Accept: "application/json" },
      cache: "no-store",
    });
    expect(fetchMock).toHaveBeenNthCalledWith(2, "/api/sources/src_alpha/records", {
      method: "GET",
      headers: { Accept: "application/json" },
      cache: "no-store",
    });
  });

  it("extracts FastAPI 422 validation error detail array cleanly", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      makeJsonResponse(
        {
          detail: [
            {
              loc: ["query", "cursor"],
              msg: "Invalid pagination cursor",
              type: "value_error",
            },
          ],
        },
        422,
        "Unprocessable Entity",
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      fetchSourceRecords("src_alpha", { cursor: "bad" }),
    ).rejects.toMatchObject({
      name: "ApiError",
      status: 422,
      detail: "Invalid pagination cursor",
      isConflict: false,
    });
  });

  it("rejects blank sourceId and invalid non-positive or non-integer limit before calling fetch", async () => {
    const fetchMock = vi.fn<typeof fetch>();
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSourceRecords("")).rejects.toThrow(/sourceId/i);
    await expect(fetchSourceRecords("src_alpha", { limit: 0 })).rejects.toThrow(RangeError);
    await expect(fetchSourceRecords("src_alpha", { limit: -5 })).rejects.toThrow(RangeError);
    await expect(fetchSourceRecords("src_alpha", { limit: Number.NaN })).rejects.toThrow(
      RangeError,
    );
    await expect(fetchSourceRecords("src_alpha", { limit: 1.5 })).rejects.toThrow(RangeError);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejects malformed RecordsListResponse payloads", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeRecordsListResponse(),
          records: [{ ...makeRecord(), status: "deleted" }],
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeRecordsListResponse(),
          records: [{ ...makeRecord(), data: ["not-a-plain-object"] }],
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeRecordsListResponse(),
          is_stale: "false",
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeRecordsListResponse(),
          next_cursor: "   ",
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSourceRecords("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceRecords("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceRecords("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceRecords("src_alpha")).rejects.toThrow(ApiError);
  });
});

describe("fetchSourceChangeEvents", () => {
  it("fetches GET /api/sources/{source_id}/change-events with limit, cursor, and AbortSignal", async () => {
    const controller = new AbortController();
    const expected = makeChangeEventsListResponse({
      events: [
        makeChangeEvent(),
        makeChangeEvent({
          event_id: "evt_02",
          record_key: null,
          kind: "bulk_summary",
          changed_fields: [],
          before: null,
          after: { gone_count: 5, new_count: 6 },
          quarantined: false,
        }),
        makeChangeEvent({
          event_id: "evt_03",
          record_key: null,
          kind: "incident",
          changed_fields: [],
          before: null,
          after: { reason: "key_drift" },
          quarantined: true,
        }),
      ],
      total_count: 10,
      next_cursor: "evt-cursor-2",
    });
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected));
    vi.stubGlobal("fetch", fetchMock);

    const result = await fetchSourceChangeEvents("src/alpha&1", {
      limit: 50,
      cursor: "evt-cursor-1",
      signal: controller.signal,
    });

    expect(result).toEqual(expected);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/sources/src%2Falpha%261/change-events?limit=50&cursor=evt-cursor-1",
      {
        method: "GET",
        headers: { Accept: "application/json" },
        cache: "no-store",
        signal: controller.signal,
      },
    );
  });

  it("omits query params when options are absent or cursor is null", async () => {
    const expected = makeChangeEventsListResponse({ events: [], total_count: 0 });
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected))
      .mockResolvedValueOnce(makeJsonResponse(expected));
    vi.stubGlobal("fetch", fetchMock);

    await fetchSourceChangeEvents("src_alpha");
    await fetchSourceChangeEvents("src_alpha", { cursor: null });

    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/sources/src_alpha/change-events",
      {
        method: "GET",
        headers: { Accept: "application/json" },
        cache: "no-store",
      },
    );
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/sources/src_alpha/change-events",
      {
        method: "GET",
        headers: { Accept: "application/json" },
        cache: "no-store",
      },
    );
  });

  it("rejects blank sourceId and invalid limit before calling fetch", async () => {
    const fetchMock = vi.fn<typeof fetch>();
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSourceChangeEvents("  ")).rejects.toThrow(/sourceId/i);
    await expect(fetchSourceChangeEvents("src_alpha", { limit: 0 })).rejects.toThrow(
      RangeError,
    );
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("rejects malformed ChangeEventsListResponse payloads", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeChangeEventsListResponse(),
          events: [{ ...makeChangeEvent(), kind: "unknown_kind" }],
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeChangeEventsListResponse(),
          events: [{ ...makeChangeEvent(), changed_fields: ["title", "  "] }],
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeChangeEventsListResponse(),
          events: [{ ...makeChangeEvent(), before: ["not-an-object"] }],
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeChangeEventsListResponse(),
          total_count: 1.5,
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSourceChangeEvents("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceChangeEvents("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceChangeEvents("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceChangeEvents("src_alpha")).rejects.toThrow(ApiError);
  });
});

describe("triggerSourceRun", () => {
  it("sends POST /api/sources/{source_id}/run with exact JSON write headers, '{}' body, no-store cache, and AbortSignal", async () => {
    const controller = new AbortController();
    const expected = makeRunTriggerResponse();
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected));
    vi.stubGlobal("fetch", fetchMock);

    const result = await triggerSourceRun("src/alpha#1", controller.signal);

    expect(result).toEqual(expected);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith("/api/sources/src%2Falpha%231/run", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: "{}",
      cache: "no-store",
      signal: controller.signal,
    });
  });

  it("throws ApiError with isConflict === true on 409 Conflict", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValueOnce(
      makeJsonResponse(
        { detail: "A run is already in progress for source 'src_alpha'" },
        409,
        "Conflict",
      ),
    );
    vi.stubGlobal("fetch", fetchMock);

    let caught: unknown;
    try {
      await triggerSourceRun("src_alpha");
    } catch (error: unknown) {
      caught = error;
    }

    expect(caught).toBeInstanceOf(ApiError);
    const apiErr = caught as ApiError;
    expect(apiErr.status).toBe(409);
    expect(apiErr.isConflict).toBe(true);
    expect(apiErr.detail).toBe("A run is already in progress for source 'src_alpha'");
  });

  it("throws ApiError with isConflict === true on 409 Conflict even without JSON detail and sets isConflict === false on 404", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(new Response("", { status: 409, statusText: "Conflict" }))
      .mockResolvedValueOnce(
        makeJsonResponse({ detail: "Source not found: 'src_unknown'" }, 404, "Not Found"),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(triggerSourceRun("src_alpha")).rejects.toMatchObject({
      name: "ApiError",
      status: 409,
      detail: "Conflict",
      isConflict: true,
    });

    await expect(triggerSourceRun("src_unknown")).rejects.toMatchObject({
      name: "ApiError",
      status: 404,
      detail: "Source not found: 'src_unknown'",
      isConflict: false,
    });
  });

  it("rejects blank sourceId before calling fetch", async () => {
    const fetchMock = vi.fn<typeof fetch>();
    vi.stubGlobal("fetch", fetchMock);

    await expect(triggerSourceRun("")).rejects.toThrow(/sourceId/i);
    expect(fetchMock).not.toHaveBeenCalled();
  });

  it("propagates native AbortError untouched without wrapping in ApiError", async () => {
    const controller = new AbortController();
    const abortErr = new DOMException("The operation was aborted.", "AbortError");
    const fetchMock = vi.fn<typeof fetch>().mockRejectedValueOnce(abortErr);
    vi.stubGlobal("fetch", fetchMock);

    let caught: unknown;
    try {
      await triggerSourceRun("src_alpha", controller.signal);
    } catch (error: unknown) {
      caught = error;
    }

    expect(caught).toBe(abortErr);
    expect(caught).not.toBeInstanceOf(ApiError);
  });

  it("rejects malformed RunTriggerResponse payloads (e.g., invalid status 'running' or negative duration)", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(new Response("not-json", { status: 200 }))
      .mockResolvedValueOnce(
        makeJsonResponse({ ...makeRunTriggerResponse(), status: "running" }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({ ...makeRunTriggerResponse(), duration_ms: -5 }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({ ...makeRunTriggerResponse(), records_extracted: 1.2 }),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(triggerSourceRun("src_alpha")).rejects.toThrow(ApiError);
    await expect(triggerSourceRun("src_alpha")).rejects.toThrow(ApiError);
    await expect(triggerSourceRun("src_alpha")).rejects.toThrow(ApiError);
    await expect(triggerSourceRun("src_alpha")).rejects.toThrow(ApiError);
  });

  it("accepts 'sandbox_unavailable' status on RunTriggerResponse (m12)", async () => {
    const expected = makeRunTriggerResponse({
      status: "sandbox_unavailable",
      records_extracted: 0,
      changes_detected: 0,
      health_state: "healthy",
      is_stale: false,
    });
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected));
    vi.stubGlobal("fetch", fetchMock);

    await expect(triggerSourceRun("src_alpha")).resolves.toEqual(expected);
  });
});

function makeExpectations(overrides: Partial<Expectations> = {}): Expectations {
  return {
    min_records: 3,
    can_be_empty: false,
    max_drop_ratio: 0.7,
    max_churn_ratio: 0.7,
    min_key_overlap: 0.6,
    min_fill_rate: 0.8,
    sample_records: [{ id: "SCH-1", title: "Robotik Bursu" }],
    ...overrides,
  };
}

function makeCandidateSpec(
  overrides: Partial<ExploreCandidateSpecSummaryDTO> = {},
): ExploreCandidateSpecSummaryDTO {
  return {
    version: 1,
    extractor_kind: "code",
    fetch_tier: "static_http",
    domain_changed: false,
    candidate_seed_url: null,
    record_key: ["id"],
    record_schema: {
      fields: [
        { name: "id", type: "str", required: true, track_changes: false, label: "Kimlik" },
        { name: "title", type: "str", required: true, track_changes: true, label: "Burs Adı" },
      ],
    },
    expectations: makeExpectations(),
    summary: "Burs tablosundaki başlık ve kimlik alanlarını okur.",
    ...overrides,
  };
}

function makeExploreSession(
  overrides: Partial<ExploreSessionDTO> = {},
): ExploreSessionDTO {
  return {
    session_id: "exp_01",
    source_id: "src_new",
    state: "awaiting_approval",
    goal: "Bursları takip et",
    feedback_note: null,
    confirm_schema_reset: false,
    snapshot_bundle_id: "bnd_01",
    candidate_spec: makeCandidateSpec(),
    preview_records: [{ id: "SCH-1", title: "Robotik Bursu" }],
    preview_record_count: 1,
    explorer_model: "openrouter/free-model",
    turns_used: 3,
    total_tokens: 4200,
    failure_reason: null,
    started_at: "2026-12-10T09:00:00Z",
    finished_at: "2026-12-10T09:00:12Z",
    updated_at: "2026-12-10T09:00:12Z",
    ...overrides,
  };
}

function makeCanaryDiffRow(
  overrides: Partial<CanaryDiffRowDTO> = {},
): CanaryDiffRowDTO {
  return {
    key: "SCH-1",
    field: "stipend",
    canary_value: 2500,
    extractor_value: 1500,
    status: "mismatch",
    ...overrides,
  };
}

function makeProbationVerification(
  overrides: Partial<ProbationVerificationDTO> = {},
): ProbationVerificationDTO {
  return {
    verification_id: "pv_01",
    source_id: "src_new",
    spec_version: 1,
    run_id: "run_01",
    bundle_id: "bnd_01",
    record_set_fingerprint: "fp_abc123",
    outcome: "verified",
    overlap_score: 1.0,
    grounded_canary_count: 5,
    canary_model: "openrouter/canary-model",
    used_distinct_model: true,
    llm_calls: 1,
    total_tokens: 950,
    diff_table: [],
    detail: "",
    created_at: "2026-12-10T09:10:00Z",
    ...overrides,
  };
}

describe("M2c sourcesClient extensions (D5, m3, m12)", () => {
  it("does NOT expose any replay UI client function (D5) and re-exports M2c types", () => {
    const replayExports = Object.keys(sourcesClientModule).filter((key) =>
      /replay/i.test(key),
    );
    expect(replayExports).toEqual([]);

    // Compile-time type checks on re-exported M2c types
    const kind: ExtractorKind = "code";
    const sessionState: ExploreSessionState = "awaiting_approval";
    const outcome: ProbationOutcome = "unchanged_skipped";
    const diffStatus: CanaryDiffStatus = "missing";
    const summary: LatestRunSummaryDTO = {
      new_count: 1,
      changed_count: 2,
      gone_count: 0,
      total_events: 3,
    };
    expect([kind, sessionState, outcome, diffStatus, summary.total_events]).toEqual([
      "code",
      "awaiting_approval",
      "unchanged_skipped",
      "missing",
      3,
    ]);
  });

  it("parses M2c SourceSummaryDTO fields including null active_spec_version, extractor_kind, probation counts, latest_explore_state, and sandbox_unavailable", async () => {
    const expected: SourceSummaryDTO[] = [
      makeSourceSummary({
        source_id: "src_exploring",
        active_spec_version: null,
        extractor_kind: null,
        graduation_state: "exploring",
        probation_verified_runs: 0,
        probation_required_runs: 2,
        latest_explore_state: "running",
        last_run_status: null,
      }),
      makeSourceSummary({
        source_id: "src_code_probation",
        active_spec_version: 2,
        extractor_kind: "code",
        graduation_state: "probation",
        probation_verified_runs: 1,
        probation_required_runs: 2,
        latest_explore_state: "approved",
        last_run_status: "sandbox_unavailable",
      }),
    ];
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected));
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSources()).resolves.toEqual(expected);
  });

  it("rejects invalid M2c SourceSummaryDTO fields", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        makeJsonResponse([{ ...makeSourceSummary(), extractor_kind: "llm" }]),
      )
      .mockResolvedValueOnce(
        makeJsonResponse([{ ...makeSourceSummary(), latest_explore_state: "paused" }]),
      )
      .mockResolvedValueOnce(
        makeJsonResponse([{ ...makeSourceSummary(), probation_verified_runs: -1 }]),
      )
      .mockResolvedValueOnce(
        makeJsonResponse([{ ...makeSourceSummary(), probation_required_runs: 0 }]),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSources()).rejects.toThrow(ApiError);
    await expect(fetchSources()).rejects.toThrow(ApiError);
    await expect(fetchSources()).rejects.toThrow(ApiError);
    await expect(fetchSources()).rejects.toThrow(ApiError);
  });

  it("parses FieldDef.label (m3), nullable record_schema/empty record_key, schema_locked, latest_run_summary, and latest_probation_failure on SourceDetailDTO", async () => {
    const unapprovedDetail = makeSourceDetail({
      source_id: "src_unapproved",
      active_spec_version: null,
      extractor_kind: null,
      graduation_state: "exploring",
      latest_explore_state: "running",
      record_schema: null,
      record_key: [],
      schema_locked: false,
      latest_run_summary: null,
      latest_probation_failure: null,
    });

    const richDetail = makeSourceDetail({
      source_id: "src_rich",
      extractor_kind: "code",
      graduation_state: "exploring",
      schema_locked: true,
      record_schema: {
        fields: [
          { name: "id", type: "str", required: true, track_changes: false, label: null },
          {
            name: "title",
            type: "str",
            required: true,
            track_changes: true,
            label: "Burs Adı",
          },
          { name: "stipend", type: "int", required: false, track_changes: true },
        ],
      },
      latest_run_summary: {
        new_count: 10,
        changed_count: 45,
        gone_count: 5,
        total_events: 60,
      },
      latest_probation_failure: makeProbationVerification({
        source_id: "src_rich",
        outcome: "failed",
        overlap_score: 0.25,
        diff_table: [makeCanaryDiffRow()],
        detail: "Canary mismatch on stipend",
      }),
    });

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(unapprovedDetail))
      .mockResolvedValueOnce(makeJsonResponse(richDetail));
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSourceDetail("src_unapproved")).resolves.toEqual(unapprovedDetail);
    await expect(fetchSourceDetail("src_rich")).resolves.toEqual(richDetail);
  });

  it("rejects blank or non-string FieldDef.label and inconsistent latest_run_summary on SourceDetailDTO", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeSourceDetail(),
          record_schema: {
            fields: [
              { name: "id", type: "str", required: true, track_changes: true, label: "   " },
            ],
          },
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeSourceDetail(),
          record_schema: {
            fields: [
              { name: "id", type: "str", required: true, track_changes: true, label: 42 },
            ],
          },
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeSourceDetail(),
          latest_run_summary: {
            new_count: 1,
            changed_count: 2,
            gone_count: 0,
            total_events: 99,
          },
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...makeSourceDetail(),
          schema_locked: "yes",
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSourceDetail("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceDetail("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceDetail("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceDetail("src_alpha")).rejects.toThrow(ApiError);
  });

  it("startSourceExplore sends POST /api/sources/explore with JSON headers/body and parses 202 response", async () => {
    const controller = new AbortController();
    const payload: ExploreStartRequest = {
      name: "Yeni Burslar",
      seed_url: "https://example.edu.tr/burslar",
      goal: "Burs adları ve son tarihler",
    };
    const expected: ExploreStartResponse = {
      source: makeSourceSummary({
        source_id: "src_new",
        name: "Yeni Burslar",
        seed_url: "https://example.edu.tr/burslar",
        active_spec_version: null,
        extractor_kind: null,
        graduation_state: "exploring",
        latest_explore_state: "running",
      }),
      session: makeExploreSession({
        state: "running",
        candidate_spec: null,
        preview_records: [],
        preview_record_count: 0,
        finished_at: null,
      }),
    };
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected, 202));
    vi.stubGlobal("fetch", fetchMock);

    const result = await startSourceExplore(payload, controller.signal);

    expect(result).toEqual(expected);
    expect(fetchMock).toHaveBeenCalledWith("/api/sources/explore", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify(payload),
      cache: "no-store",
      signal: controller.signal,
    });
  });

  it("fetchSourceExploreSession returns null on 404, parses 200 session, and throws ApiError on 500", async () => {
    const controller = new AbortController();
    const expected = makeExploreSession();
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse({ detail: "Not found" }, 404))
      .mockResolvedValueOnce(makeJsonResponse(expected, 200))
      .mockResolvedValueOnce(makeJsonResponse({ detail: "DB error" }, 500));
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      fetchSourceExploreSession("src/new", controller.signal),
    ).resolves.toBeNull();
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/sources/src%2Fnew/explore-session",
      {
        method: "GET",
        headers: { Accept: "application/json" },
        cache: "no-store",
        signal: controller.signal,
      },
    );

    await expect(fetchSourceExploreSession("src_new")).resolves.toEqual(expected);
    await expect(fetchSourceExploreSession("src_new")).rejects.toMatchObject({
      name: "ApiError",
      status: 500,
      detail: "DB error",
    });
    await expect(fetchSourceExploreSession("  ")).rejects.toThrow(/sourceId/i);
  });

  it("approveExploreSession sends POST /api/explore-sessions/{id}/approve with '{}' body and parses response", async () => {
    const controller = new AbortController();
    const expected: ExploreApproveResponse = {
      source: makeSourceDetail({
        source_id: "src_new",
        extractor_kind: "code",
        graduation_state: "probation",
        probation_verified_runs: 0,
        probation_required_runs: 2,
        latest_explore_state: "approved",
        schema_locked: true,
      }),
      session: makeExploreSession({ state: "approved" }),
    };
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected, 200));
    vi.stubGlobal("fetch", fetchMock);

    const result = await approveExploreSession("exp/01", controller.signal);

    expect(result).toEqual(expected);
    expect(fetchMock).toHaveBeenCalledWith("/api/explore-sessions/exp%2F01/approve", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: "{}",
      cache: "no-store",
      signal: controller.signal,
    });
    await expect(approveExploreSession("  ")).rejects.toThrow(/sessionId/i);
  });


  it("approveExploreSession sends untracked_fields when the user switched fields off", async () => {
    const fetchMock = vi.fn().mockResolvedValue(
      new Response("{}", { status: 500, headers: { "Content-Type": "application/json" } }),
    );
    vi.stubGlobal("fetch", fetchMock);
    await expect(
      approveExploreSession("exp_1", undefined, {
        untrackedFields: ["score", "rank", "score"],
        scheduleIntervalS: 900,
      }),
    ).rejects.toThrow();
    const init = fetchMock.mock.calls[0]?.[1] as RequestInit;
    expect(JSON.parse(String(init.body))).toEqual({
      untracked_fields: ["score", "rank"],
      schedule_interval_s: 900,
    });
  });
  it("rejectExploreSession sends POST /api/explore-sessions/{id}/reject with JSON payload and parses nullable next_session", async () => {
    const controller = new AbortController();
    const payload: ExploreRejectRequest = {
      retry: true,
      feedback_note: "Başlık alanını düzelt",
    };
    const expected: ExploreRejectResponse = {
      rejected_session: makeExploreSession({
        session_id: "exp_01",
        state: "rejected",
        feedback_note: "Başlık alanını düzelt",
      }),
      next_session: makeExploreSession({
        session_id: "exp_02",
        state: "running",
        candidate_spec: null,
        preview_records: [],
        preview_record_count: 0,
        finished_at: null,
      }),
    };
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected, 200))
      .mockResolvedValueOnce(
        makeJsonResponse({ rejected_session: expected.rejected_session, next_session: null }, 200),
      );
    vi.stubGlobal("fetch", fetchMock);

    const retryResult = await rejectExploreSession("exp_01", payload, controller.signal);
    expect(retryResult).toEqual(expected);
    expect(fetchMock).toHaveBeenNthCalledWith(1, "/api/explore-sessions/exp_01/reject", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify(payload),
      cache: "no-store",
      signal: controller.signal,
    });

    const cancelResult = await rejectExploreSession("exp_01", { retry: false });
    expect(cancelResult.next_session).toBeNull();
  });

  it("reExploreSource sends POST /api/sources/{id}/re-explore with JSON payload and parses 202 ExploreSessionDTO", async () => {
    const controller = new AbortController();
    const payload: ReExploreRequest = {
      confirm_schema_reset: false,
      feedback_note: "Yeni tablo yapısını kullan",
    };
    const expected = makeExploreSession({
      session_id: "exp_03",
      state: "running",
      confirm_schema_reset: false,
      candidate_spec: null,
      preview_records: [],
      preview_record_count: 0,
      finished_at: null,
    });
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected, 202));
    vi.stubGlobal("fetch", fetchMock);

    const result = await reExploreSource("src/new", payload, controller.signal);
    expect(result).toEqual(expected);
    expect(fetchMock).toHaveBeenCalledWith("/api/sources/src%2Fnew/re-explore", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify(payload),
      cache: "no-store",
      signal: controller.signal,
    });
  });

  it("fetchSourceProbation fetches GET /api/sources/{id}/probation and validates verification rows", async () => {
    const controller = new AbortController();
    const failure = makeProbationVerification({
      verification_id: "pv_fail",
      outcome: "failed",
      overlap_score: 0.4,
      diff_table: [makeCanaryDiffRow()],
      detail: "Mismatch detected",
    });
    const expected: ProbationStatusResponse = {
      source_id: "src_new",
      active_spec_version: 1,
      graduation_state: "probation",
      probation_verified_runs: 1,
      probation_required_runs: 2,
      verifications: [makeProbationVerification(), failure],
      latest_failure: failure,
    };
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected, 200))
      .mockResolvedValueOnce(
        makeJsonResponse({
          ...expected,
          verifications: [{ ...makeProbationVerification(), overlap_score: 1.5 }],
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      fetchSourceProbation("src/new", controller.signal),
    ).resolves.toEqual(expected);
    expect(fetchMock).toHaveBeenNthCalledWith(1, "/api/sources/src%2Fnew/probation", {
      method: "GET",
      headers: { Accept: "application/json" },
      cache: "no-store",
      signal: controller.signal,
    });
    await expect(fetchSourceProbation("src_new")).rejects.toThrow(ApiError);
  });

  it("deleteUnapprovedSource sends DELETE with JSON '{}' body for LocalhostGuardMiddleware and resolves void on 204", async () => {
    const controller = new AbortController();
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(new Response(null, { status: 204 }))
      .mockResolvedValueOnce(
        makeJsonResponse({ detail: "Source is already approved" }, 409, "Conflict"),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      deleteUnapprovedSource("src/unapproved", controller.signal),
    ).resolves.toBeUndefined();
    expect(fetchMock).toHaveBeenNthCalledWith(1, "/api/sources/src%2Funapproved", {
      method: "DELETE",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: "{}",
      cache: "no-store",
      signal: controller.signal,
    });

    await expect(deleteUnapprovedSource("src_approved")).rejects.toMatchObject({
      name: "ApiError",
      status: 409,
      isConflict: true,
      detail: "Source is already approved",
    });
    await expect(deleteUnapprovedSource("   ")).rejects.toThrow(/sourceId/i);
  });
});

function makeBriefItem(
  overrides: Partial<BriefItemScoreDTO> = {},
): BriefItemScoreDTO {
  return {
    source_id: "src_alpha",
    record_key: "ann-01",
    event_id: "evt_01",
    title: "TÜBİTAK Doktora Bursu",
    priority: "high",
    score: 0.92,
    reason: "Aylık burs tutarı güncellendi.",
    url: "https://example.edu.tr/burs/ann-01",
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
    headline: "Burs tutarlarında 1 önemli artış",
    summary: "Alpha Scholarships kaynağında destek tutarı yükseldi.",
    items: [makeBriefItem()],
    source_ids: ["src_alpha"],
    change_event_ids: ["evt_01"],
    model_used: "openrouter/free-analyst",
    llm_calls: 1,
    total_tokens: 640,
    probation_badge: null,
    created_at: "2026-12-10T09:15:00Z",
    ...overrides,
  };
}

function makeRadarSummary(
  overrides: Partial<RadarSummaryDTO> = {},
): RadarSummaryDTO {
  return {
    radar_id: "rad_01",
    name: "Lisansüstü Bursları",
    description: "TÜBİTAK ve üniversite burs duyuruları",
    status: "active",
    enabled: true,
    member_count: 2,
    unread_alert_count: 1,
    latest_brief_at: "2026-12-10T09:15:00Z",
    latest_brief_headline: "Burs tutarlarında 1 önemli artış",
    batch_running: false,
    created_at: "2026-12-09T08:00:00Z",
    updated_at: "2026-12-10T09:15:00Z",
    ...overrides,
  };
}

function makeRadarDetail(
  overrides: Partial<RadarDetailDTO> = {},
): RadarDetailDTO {
  return {
    ...makeRadarSummary(),
    sources: [makeSourceSummary({ radar_id: "rad_01" })],
    recent_briefs: [makeBrief()],
    ...overrides,
  };
}

function makeAlertLink(
  overrides: Partial<AlertLinkDTO> = {},
): AlertLinkDTO {
  return {
    label: "TÜBİTAK Doktora Bursu",
    url: "https://example.edu.tr/burs/ann-01",
    source_id: "src_alpha",
    record_key: "ann-01",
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
    title: "Burs tutarlarında 1 önemli artış",
    body: "Alpha Scholarships kaynağında destek tutarı yükseldi.",
    links: [makeAlertLink()],
    probation_badge: null,
    read_at: null,
    created_at: "2026-12-10T09:15:00Z",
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
    note: "Tam aradığım burs",
    created_at: "2026-12-10T09:20:00Z",
    updated_at: "2026-12-10T09:20:00Z",
    ...overrides,
  };
}

describe("M3 sourcesClient extensions (Radars, Briefs, Alerts, Feedback, Schedule)", () => {
  it("re-exports M3 DTO and union types and parses M3 fields on SourceSummaryDTO", async () => {
    const status: RadarStatus = "paused";
    const briefStatus: BriefStatus = "fallback_host";
    const severity: AlertSeverity = "medium";
    const vote: FeedbackVote = "down";
    expect([status, briefStatus, severity, vote]).toEqual([
      "paused",
      "fallback_host",
      "medium",
      "down",
    ]);

    const expected: SourceSummaryDTO[] = [
      makeSourceSummary({
        radar_id: "rad_01",
        schedule_enabled: true,
        schedule_interval_s: 900,
        notify_on_gone: true,
        next_run_at: "2026-12-10T09:30:00Z",
        consecutive_fetch_errors: 2,
      }),
    ];
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected));
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSources()).resolves.toEqual(expected);
  });

  it("rejects invalid M3 schedule fields on SourceSummaryDTO", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        makeJsonResponse([{ ...makeSourceSummary(), schedule_interval_s: 30 }]),
      )
      .mockResolvedValueOnce(
        makeJsonResponse([{ ...makeSourceSummary(), schedule_interval_s: 90_000 }]),
      )
      .mockResolvedValueOnce(
        makeJsonResponse([{ ...makeSourceSummary(), consecutive_fetch_errors: -1 }]),
      )
      .mockResolvedValueOnce(
        makeJsonResponse([{ ...makeSourceSummary(), radar_id: "   " }]),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchSources()).rejects.toThrow(ApiError);
    await expect(fetchSources()).rejects.toThrow(ApiError);
    await expect(fetchSources()).rejects.toThrow(ApiError);
    await expect(fetchSources()).rejects.toThrow(ApiError);
  });

  it("fetchRadars, createRadar, fetchRadarDetail, updateRadar, deleteRadar, and triggerRadarRun use exact methods, headers, and parsers", async () => {
    const controller = new AbortController();
    const listResp: RadarsListResponse = { radars: [makeRadarSummary()] };
    const createdResp: RadarDetailDTO = makeRadarDetail();
    const updatedResp: RadarDetailDTO = makeRadarDetail({
      name: "Güncel Burs Radarı",
      status: "paused",
      enabled: false,
    });
    const batchResp: RadarBatchStartResponse = {
      radar_id: "rad_01",
      status: "accepted",
      accepted_source_ids: ["src_alpha"],
      skipped_source_ids: ["src_exploring"],
      started_at: "2026-12-10T09:30:00Z",
    };

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(listResp, 200))
      .mockResolvedValueOnce(makeJsonResponse(createdResp, 201))
      .mockResolvedValueOnce(makeJsonResponse(createdResp, 200))
      .mockResolvedValueOnce(makeJsonResponse(updatedResp, 200))
      .mockResolvedValueOnce(makeJsonResponse(batchResp, 202))
      .mockResolvedValueOnce(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(fetchRadars(controller.signal)).resolves.toEqual(listResp);
    expect(fetchMock).toHaveBeenNthCalledWith(1, "/api/radars", {
      method: "GET",
      headers: { Accept: "application/json" },
      cache: "no-store",
      signal: controller.signal,
    });

    const createPayload: RadarCreateRequest = {
      name: "Lisansüstü Bursları",
      description: "TÜBİTAK ve üniversite burs duyuruları",
      source_ids: ["src_alpha"],
    };
    await expect(createRadar(createPayload, controller.signal)).resolves.toEqual(
      createdResp,
    );
    expect(fetchMock).toHaveBeenNthCalledWith(2, "/api/radars", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify(createPayload),
      cache: "no-store",
      signal: controller.signal,
    });

    await expect(fetchRadarDetail("rad/01", controller.signal)).resolves.toEqual(
      createdResp,
    );
    expect(fetchMock).toHaveBeenNthCalledWith(3, "/api/radars/rad%2F01", {
      method: "GET",
      headers: { Accept: "application/json" },
      cache: "no-store",
      signal: controller.signal,
    });

    const updatePayload: RadarUpdateRequest = {
      name: "Güncel Burs Radarı",
      status: "paused",
    };
    await expect(
      updateRadar("rad/01", updatePayload, controller.signal),
    ).resolves.toEqual(updatedResp);
    expect(fetchMock).toHaveBeenNthCalledWith(4, "/api/radars/rad%2F01", {
      method: "PATCH",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify(updatePayload),
      cache: "no-store",
      signal: controller.signal,
    });

    await expect(triggerRadarRun("rad/01", controller.signal)).resolves.toEqual(
      batchResp,
    );
    expect(fetchMock).toHaveBeenNthCalledWith(5, "/api/radars/rad%2F01/run", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: "{}",
      cache: "no-store",
      signal: controller.signal,
    });

    await expect(deleteRadar("rad/01", controller.signal)).resolves.toBeUndefined();
    expect(fetchMock).toHaveBeenNthCalledWith(6, "/api/radars/rad%2F01", {
      method: "DELETE",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: "{}",
      cache: "no-store",
      signal: controller.signal,
    });

    await expect(fetchRadarDetail("  ")).rejects.toThrow(/radarId/i);
    await expect(deleteRadar("  ")).rejects.toThrow(/radarId/i);
    await expect(triggerRadarRun("")).rejects.toThrow(/radarId/i);
  });

  it("updateSourceSchedule sends PATCH /api/sources/{id}/schedule, distinguishes omitted radar_id vs explicit null, and surfaces 409 conflicts", async () => {
    const controller = new AbortController();
    const payload: SourceScheduleUpdateRequest = {
      schedule_enabled: true,
      schedule_interval_s: 1800,
      notify_on_gone: true,
      radar_id: "rad_01",
    };
    const expected = makeSourceDetail({
      schedule_enabled: true,
      schedule_interval_s: 1800,
      notify_on_gone: true,
      radar_id: "rad_01",
      next_run_at: "2026-12-10T10:00:00Z",
    });
    const detachedExpected = makeSourceDetail({
      schedule_enabled: true,
      schedule_interval_s: 1800,
      notify_on_gone: false,
      radar_id: null,
      next_run_at: "2026-12-10T10:00:00Z",
    });

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected, 200))
      .mockResolvedValueOnce(makeJsonResponse(expected, 200))
      .mockResolvedValueOnce(makeJsonResponse(detachedExpected, 200))
      .mockResolvedValueOnce(
        makeJsonResponse({ detail: "Radar batch running" }, 409, "Conflict"),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      updateSourceSchedule("src/alpha", payload, controller.signal),
    ).resolves.toEqual(expected);
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/sources/src%2Falpha/schedule",
      {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
        },
        body: JSON.stringify(payload),
        cache: "no-store",
        signal: controller.signal,
      },
    );

    // Omitting radar_id must NOT serialize a radar_id key (keeps existing membership untouched)
    await expect(
      updateSourceSchedule("src_alpha", { schedule_enabled: true }),
    ).resolves.toEqual(expected);
    expect(fetchMock).toHaveBeenNthCalledWith(
      2,
      "/api/sources/src_alpha/schedule",
      {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
        },
        body: '{"schedule_enabled":true}',
        cache: "no-store",
      },
    );

    // Explicit radar_id: null MUST serialize {"radar_id":null} to detach source from Radar
    await expect(
      updateSourceSchedule("src_alpha", { radar_id: null }),
    ).resolves.toEqual(detachedExpected);
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      "/api/sources/src_alpha/schedule",
      {
        method: "PATCH",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
        },
        body: '{"radar_id":null}',
        cache: "no-store",
      },
    );

    await expect(
      updateSourceSchedule("src_alpha", { radar_id: null }),
    ).rejects.toMatchObject({
      name: "ApiError",
      status: 409,
      isConflict: true,
      detail: "Radar batch running",
    });
  });

  it("fetchBriefs encodes query params, degrades unsafe item URLs to null instead of failing, and rejects non-string URLs", async () => {
    const controller = new AbortController();
    const expected: BriefsListResponse = {
      items: [
        makeBrief(),
        makeBrief({
          brief_id: "brf_pending",
          status: "pending",
          headline: "",
          summary: "",
          items: [],
          model_used: null,
          llm_calls: 0,
          total_tokens: 0,
          probation_badge: "Doğrulama 1/2",
        }),
      ],
      next_cursor: "cur_b2",
    };
    const degradedBrief = makeBrief({
      brief_id: "brf_unsafe_url",
      items: [
        makeBriefItem({ record_key: "ann-01", url: "javascript:alert(1)" }),
        makeBriefItem({ record_key: "ann-02", url: "https://example.edu.tr/burs/ann-02" }),
      ],
    });
    const radarWithUnsafeBriefUrl = makeRadarDetail({
      recent_briefs: [degradedBrief],
    });

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected, 200))
      .mockResolvedValueOnce(
        makeJsonResponse({ items: [degradedBrief], next_cursor: null }, 200),
      )
      .mockResolvedValueOnce(makeJsonResponse(radarWithUnsafeBriefUrl, 200))
      .mockResolvedValueOnce(
        makeJsonResponse({
          items: [
            makeBrief({
              items: [{ ...makeBriefItem(), url: 123 as unknown as string }],
            }),
          ],
          next_cursor: null,
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      fetchBriefs(
        {
          radarId: "rad_01",
          sourceId: "src_alpha",
          limit: 10,
          cursor: "cur_b1",
        },
        controller.signal,
      ),
    ).resolves.toEqual(expected);
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/briefs?radar_id=rad_01&source_id=src_alpha&limit=10&cursor=cur_b1",
      {
        method: "GET",
        headers: { Accept: "application/json" },
        cache: "no-store",
        signal: controller.signal,
      },
    );

    const parsedDegraded = await fetchBriefs();
    expect(parsedDegraded.items).toHaveLength(1);
    expect(parsedDegraded.items[0]?.items[0]?.url).toBeNull();
    expect(parsedDegraded.items[0]?.items[1]?.url).toBe(
      "https://example.edu.tr/burs/ann-02",
    );

    const parsedRadarDetail = await fetchRadarDetail("rad_01");
    expect(parsedRadarDetail.recent_briefs[0]?.items[0]?.url).toBeNull();
    expect(parsedRadarDetail.recent_briefs[0]?.items[1]?.url).toBe(
      "https://example.edu.tr/burs/ann-02",
    );

    await expect(fetchBriefs()).rejects.toThrow(ApiError);
  });

  it("fetchAlerts, markAlertRead, and markAllAlertsRead handle cursor pagination, unread_only, bodyless POST '{}', and drop unsafe alert links gracefully", async () => {
    const controller = new AbortController();
    const listResp: AlertsListResponse = {
      items: [makeAlert()],
      unread_count: 3,
      next_cursor: "cur_a2",
    };
    const readResp: AlertDTO = makeAlert({ read_at: "2026-12-10T09:25:00Z" });
    const readAllResp: AlertsReadAllResponse = {
      updated_count: 3,
      unread_count: 0,
    };
    const safeLink = makeAlertLink({
      record_key: "ann-safe",
      url: "https://example.edu.tr/burs/ann-safe",
    });

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(listResp, 200))
      .mockResolvedValueOnce(makeJsonResponse(readResp, 200))
      .mockResolvedValueOnce(makeJsonResponse(readAllResp, 200))
      .mockResolvedValueOnce(makeJsonResponse(readAllResp, 200))
      .mockResolvedValueOnce(
        makeJsonResponse({
          items: [
            makeAlert({
              links: [
                makeAlertLink({ url: "data:text/html,<script>" }),
                safeLink,
                makeAlertLink({ url: "http://bad host/with spaces" }),
              ],
            }),
          ],
          unread_count: 1,
          next_cursor: null,
        }),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({
          items: [
            makeAlert({
              links: [{ ...makeAlertLink(), url: 42 as unknown as string }],
            }),
          ],
          unread_count: 1,
          next_cursor: null,
        }),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      fetchAlerts(
        {
          radarId: "rad_01",
          unreadOnly: true,
          limit: 50,
          cursor: "cur_a1",
        },
        controller.signal,
      ),
    ).resolves.toEqual(listResp);
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/alerts?radar_id=rad_01&unread_only=true&limit=50&cursor=cur_a1",
      {
        method: "GET",
        headers: { Accept: "application/json" },
        cache: "no-store",
        signal: controller.signal,
      },
    );

    await expect(markAlertRead("alt/01", controller.signal)).resolves.toEqual(
      readResp,
    );
    expect(fetchMock).toHaveBeenNthCalledWith(2, "/api/alerts/alt%2F01/read", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: "{}",
      cache: "no-store",
      signal: controller.signal,
    });

    await expect(
      markAllAlertsRead("rad/01", controller.signal),
    ).resolves.toEqual(readAllResp);
    expect(fetchMock).toHaveBeenNthCalledWith(
      3,
      "/api/alerts/read-all?radar_id=rad%2F01",
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
        },
        body: "{}",
        cache: "no-store",
        signal: controller.signal,
      },
    );

    await expect(markAllAlertsRead()).resolves.toEqual(readAllResp);
    expect(fetchMock).toHaveBeenNthCalledWith(4, "/api/alerts/read-all", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: "{}",
      cache: "no-store",
    });

    const parsedDegradedAlerts = await fetchAlerts();
    expect(parsedDegradedAlerts.items).toHaveLength(1);
    expect(parsedDegradedAlerts.items[0]?.links).toEqual([safeLink]);

    // Non-string malformed link url still fails validation
    await expect(fetchAlerts()).rejects.toThrow(ApiError);
    await expect(markAlertRead("  ")).rejects.toThrow(/alertId/i);
  });

  it("fetchFeedback, submitFeedback, and deleteFeedback handle filters, JSON mutations, and 204 deletes", async () => {
    const controller = new AbortController();
    const listResp: FeedbackListResponse = { items: [makeFeedback()] };
    const savedResp: FeedbackDTO = makeFeedback({ vote: "down", note: "İlgisiz" });
    const createPayload: FeedbackCreateRequest = {
      source_id: "src_alpha",
      record_key: "ann-01",
      vote: "down",
      note: "İlgisiz",
      event_id: "evt_01",
      brief_id: "brf_01",
    };

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(listResp, 200))
      .mockResolvedValueOnce(makeJsonResponse(savedResp, 200))
      .mockResolvedValueOnce(new Response(null, { status: 204 }));
    vi.stubGlobal("fetch", fetchMock);

    await expect(
      fetchFeedback(
        {
          sourceId: "src_alpha",
          radarId: "rad_01",
          recordKey: "ann-01",
          limit: 100,
        },
        controller.signal,
      ),
    ).resolves.toEqual(listResp);
    expect(fetchMock).toHaveBeenNthCalledWith(
      1,
      "/api/feedback?source_id=src_alpha&radar_id=rad_01&record_key=ann-01&limit=100",
      {
        method: "GET",
        headers: { Accept: "application/json" },
        cache: "no-store",
        signal: controller.signal,
      },
    );

    await expect(submitFeedback(createPayload, controller.signal)).resolves.toEqual(
      savedResp,
    );
    expect(fetchMock).toHaveBeenNthCalledWith(2, "/api/feedback", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: JSON.stringify(createPayload),
      cache: "no-store",
      signal: controller.signal,
    });

    await expect(
      deleteFeedback("fbk/01", controller.signal),
    ).resolves.toBeUndefined();
    expect(fetchMock).toHaveBeenNthCalledWith(3, "/api/feedback/fbk%2F01", {
      method: "DELETE",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: "{}",
      cache: "no-store",
      signal: controller.signal,
    });

    await expect(deleteFeedback("   ")).rejects.toThrow(/feedbackId/i);
  });
});

describe("rebaselineSource (M4a Slice 1)", () => {
  it("sends POST /api/sources/{source_id}/rebaseline with JSON confirm: true body, headers, and AbortSignal and parses response cleanly", async () => {
    const controller = new AbortController();
    const requestContractCheck: SourceRebaselineRequest = { confirm: true };
    expect(requestContractCheck).toEqual({ confirm: true });

    const expected: SourceRebaselineResponse = {
      source: makeSourceDetail({
        source_id: "src/alpha#1",
        health_state: "healthy",
        is_stale: false,
        baseline_established: true,
        active_record_count: 8,
        last_run_status: "ok",
      }),
      run_id: "run_rebaseline_01",
      archived_count: 6,
      new_baseline_count: 8,
    };

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(expected, 200));
    vi.stubGlobal("fetch", fetchMock);

    const actual = await rebaselineSource("src/alpha#1", controller.signal);

    expect(actual).toEqual(expected);
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/sources/src%2Falpha%231/rebaseline",
      {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          Accept: "application/json",
        },
        body: JSON.stringify({ confirm: true }),
        cache: "no-store",
        signal: controller.signal,
      },
    );
  });

  it("propagates ApiError on 404/409/422/502/503 and rejects blank sourceId or malformed response payloads", async () => {
    const validResponse: SourceRebaselineResponse = {
      source: makeSourceDetail(),
      run_id: "run_rebaseline_02",
      archived_count: 4,
      new_baseline_count: 6,
    };

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        makeJsonResponse({ detail: "Source 'src_alpha' is in 'repairing' state" }, 409),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({ detail: "Rebaseline fill rate below expectations" }, 422),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({ detail: "Live fetch failed during rebaseline" }, 502),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({ detail: "Sandbox unavailable" }, 503),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({ ...validResponse, run_id: "   " }, 200),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({ ...validResponse, archived_count: -1 }, 200),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({ ...validResponse, new_baseline_count: 1.5 }, 200),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({ ...validResponse, source: null }, 200),
      );
    vi.stubGlobal("fetch", fetchMock);

    await expect(rebaselineSource("   ")).rejects.toThrow(/sourceId/i);
    expect(fetchMock).not.toHaveBeenCalled();

    await expect(rebaselineSource("src_alpha")).rejects.toMatchObject({
      name: "ApiError",
      status: 409,
      isConflict: true,
    });
    await expect(rebaselineSource("src_alpha")).rejects.toMatchObject({
      name: "ApiError",
      status: 422,
      isConflict: false,
    });
    await expect(rebaselineSource("src_alpha")).rejects.toMatchObject({
      name: "ApiError",
      status: 502,
      isConflict: false,
    });
    await expect(rebaselineSource("src_alpha")).rejects.toMatchObject({
      name: "ApiError",
      status: 503,
      isConflict: false,
    });

    await expect(rebaselineSource("src_alpha")).rejects.toThrow(ApiError);
    await expect(rebaselineSource("src_alpha")).rejects.toThrow(ApiError);
    await expect(rebaselineSource("src_alpha")).rejects.toThrow(ApiError);
    await expect(rebaselineSource("src_alpha")).rejects.toThrow(ApiError);
  });

  it("triggerSourceRepair posts {} to /api/sources/{id}/repair, parses 202 response, and surfaces 400/409/503 ApiError; fetchHealth reads llm_configured", async () => {
    const startPayload = {
      source_id: "src_code",
      health_state: "confirmed_drift" as const,
      from_spec_version: 1,
      broken_bundle_id: "bnd_broken_1",
      repair_attempts_today: 1,
      max_daily_repair_attempts: 4,
      queued_at: "2026-12-11T10:05:00Z",
    };
    const healthPayload = {
      status: "ok" as const,
      version: "0.1.0",
      db_journal_mode: "wal",
      schema_version: "0006_repair_attempts",
      dev_loopback_allow: [],
      sandbox_image_pin_source: "none" as const,
      llm_configured: true,
    };

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(startPayload, 202))
      .mockResolvedValueOnce(
        makeJsonResponse({ detail: "Builtin extractors cannot be automatically repaired" }, 400),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({ detail: "Daily repair limit reached" }, 409),
      )
      .mockResolvedValueOnce(
        makeJsonResponse({ detail: "No LLM configured" }, 503),
      )
      .mockResolvedValueOnce(makeJsonResponse(healthPayload, 200));
    vi.stubGlobal("fetch", fetchMock);

    const started = await triggerSourceRepair("src_code");
    expect(started).toEqual(startPayload);
    expect(fetchMock).toHaveBeenNthCalledWith(1, "/api/sources/src_code/repair", {
      method: "POST",
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json",
      },
      body: "{}",
      cache: "no-store",
    });

    await expect(triggerSourceRepair("src_builtin")).rejects.toMatchObject({
      name: "ApiError",
      status: 400,
    });
    await expect(triggerSourceRepair("src_code")).rejects.toMatchObject({
      name: "ApiError",
      status: 409,
      isConflict: true,
    });
    await expect(triggerSourceRepair("src_code")).rejects.toMatchObject({
      name: "ApiError",
      status: 503,
    });

    const health = await fetchHealth();
    expect(health.llm_configured).toBe(true);
    expect(health.schema_version).toBe("0006_repair_attempts");
  });

  it("parses repair_attempts_for_incident and latest_repair_attempt on SourceDetailDTO and rejects invalid values", async () => {
    const validDetail = {
      ...makeSourceDetail(),
      repair_attempts_for_incident: 2,
      latest_repair_attempt: {
        attempt_id: "rpr_1",
        from_spec_version: 1,
        to_spec_version: 2,
        trigger_reason: "manual",
        attempt_number: 1,
        status: "succeeded",
        shadow_overlap_score: 1.0,
        shadow_fill_rate: 0.95,
        shadow_record_count: 6,
        model: "test/repair:free",
        detail: "ok",
        llm_calls: 1,
        total_tokens: 720,
        duration_ms: 410,
        started_at: "2026-12-11T10:00:00Z",
        finished_at: "2026-12-11T10:00:01Z",
      },
    };

    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(makeJsonResponse(validDetail, 200))
      .mockResolvedValueOnce(
        makeJsonResponse({ ...validDetail, repair_attempts_for_incident: -1 }, 200),
      )
      .mockResolvedValueOnce(
        makeJsonResponse(
          {
            ...validDetail,
            latest_repair_attempt: {
              ...validDetail.latest_repair_attempt,
              attempt_number: 9,
            },
          },
          200,
        ),
      );
    vi.stubGlobal("fetch", fetchMock);

    const parsed = await fetchSourceDetail("src_alpha");
    expect(parsed.repair_attempts_for_incident).toBe(2);
    expect(parsed.latest_repair_attempt?.attempt_id).toBe("rpr_1");
    expect(parsed.latest_repair_attempt?.status).toBe("succeeded");

    await expect(fetchSourceDetail("src_alpha")).rejects.toThrow(ApiError);
    await expect(fetchSourceDetail("src_alpha")).rejects.toThrow(ApiError);
  });
});
