import { act, cleanup, renderHook } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type {
  ChangeEventDTO,
  ChangeEventsListResponse,
  ExploreApproveResponse,
  ExploreRejectResponse,
  ExploreSessionDTO,
  ExploreStartResponse,
  ProbationStatusResponse,
  ProbationVerificationDTO,
  RecordDTO,
  RecordsListResponse,
  RunTriggerResponse,
  SourceDetailDTO,
  SourceSummaryDTO,
} from "../api/sourcesClient";
import { ApiError } from "../api/sourcesClient";
import {
  EVENT_SOURCE_CLOSED,
  EVENT_SOURCE_CONNECTING,
  EVENT_SOURCE_OPEN,
  type EventSourceLike,
  type SSEEvent,
} from "../api/sseClient";
import {
  DEFAULT_INVALIDATION_DEBOUNCE_MS,
  RUN_CONFLICT_NOTICE_TR,
  useSourceMonitor,
} from "./useSourceMonitor";

class MockEventSource implements EventSourceLike {
  readonly url: string;
  readyState: number = EVENT_SOURCE_CONNECTING;
  closed = false;
  closeCalls = 0;

  private readonly listeners = new Map<string, Set<EventListener>>();

  constructor(url: string) {
    this.url = url;
  }

  addEventListener(type: string, listener: EventListener): void {
    let bucket = this.listeners.get(type);
    if (bucket === undefined) {
      bucket = new Set<EventListener>();
      this.listeners.set(type, bucket);
    }
    bucket.add(listener);
  }

  removeEventListener(type: string, listener: EventListener): void {
    const bucket = this.listeners.get(type);
    if (bucket !== undefined) {
      bucket.delete(listener);
      if (bucket.size === 0) {
        this.listeners.delete(type);
      }
    }
  }

  close(): void {
    this.closed = true;
    this.closeCalls += 1;
    this.readyState = EVENT_SOURCE_CLOSED;
  }

  listenerCount(type?: string): number {
    if (type !== undefined) {
      return this.listeners.get(type)?.size ?? 0;
    }
    let total = 0;
    for (const bucket of this.listeners.values()) {
      total += bucket.size;
    }
    return total;
  }

  emitOpen(): void {
    this.readyState = EVENT_SOURCE_OPEN;
    this.dispatch("open", new Event("open"));
  }

  emitError(nextReadyState: number = EVENT_SOURCE_CONNECTING): void {
    this.readyState = nextReadyState;
    this.dispatch("error", new Event("error"));
  }

  emitSSE(event: SSEEvent): void {
    this.dispatch(
      event.type,
      new MessageEvent(event.type, { data: JSON.stringify(event) }),
    );
  }

  private dispatch(type: string, event: Event): void {
    const bucket = this.listeners.get(type);
    if (bucket === undefined) {
      return;
    }
    for (const listener of [...bucket]) {
      listener(event);
    }
  }
}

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
    graduation_state: "scripted",
    health_state: "healthy",
    is_stale: false,
    baseline_established: true,
    consecutive_suspect_runs: 0,
    active_record_count: 2,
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

function makeRecordsResponse(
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

function makeEventsResponse(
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
    records_extracted: 3,
    changes_detected: 2,
    health_state: "healthy",
    is_stale: false,
    duration_ms: 120.5,
    ...overrides,
  };
}

function makeRunStartedEvent(
  sourceId = "src_alpha",
  runId = "run_03",
  eventId = "sse_01",
): SSEEvent {
  return {
    v: 1,
    event_id: eventId,
    ts: "2026-12-10T09:00:00Z",
    radar_id: null,
    source_id: sourceId,
    run_id: runId,
    type: "run.started",
    payload: { spec_version: 1, trigger: "manual" },
  };
}

function makeFetchCompletedEvent(
  sourceId = "src_alpha",
  runId = "run_03",
  eventId = "sse_02",
): SSEEvent {
  return {
    v: 1,
    event_id: eventId,
    ts: "2026-12-10T09:00:01Z",
    radar_id: null,
    source_id: sourceId,
    run_id: runId,
    type: "fetch.completed",
    payload: {
      bundle_id: "bnd_01",
      document_count: 1,
      status: "ok",
      error_code: null,
    },
  };
}

function makeExtractCompletedEvent(
  sourceId = "src_alpha",
  runId = "run_03",
  eventId = "sse_03",
): SSEEvent {
  return {
    v: 1,
    event_id: eventId,
    ts: "2026-12-10T09:00:02Z",
    radar_id: null,
    source_id: sourceId,
    run_id: runId,
    type: "extract.completed",
    payload: {
      status: "ok",
      record_count: 3,
      fill_rate: 1,
    },
  };
}

function makeDiffComputedEvent(
  sourceId = "src_alpha",
  runId = "run_03",
  eventId = "sse_04",
): SSEEvent {
  return {
    v: 1,
    event_id: eventId,
    ts: "2026-12-10T09:00:03Z",
    radar_id: null,
    source_id: sourceId,
    run_id: runId,
    type: "diff.computed",
    payload: {
      baseline: false,
      new_count: 1,
      changed_count: 1,
      gone_count: 0,
      bulk_summary: false,
      quarantined: false,
    },
  };
}

function makeHealthChangedEvent(
  sourceId = "src_alpha",
  runId = "run_03",
  eventId = "sse_05",
): SSEEvent {
  return {
    v: 1,
    event_id: eventId,
    ts: "2026-12-10T09:00:03Z",
    radar_id: null,
    source_id: sourceId,
    run_id: runId,
    type: "health.changed",
    payload: {
      previous_state: "healthy",
      new_state: "suspect",
      reason: "silent_empty",
      consecutive_suspect_runs: 1,
    },
  };
}

function makeRunFinishedEvent(
  sourceId = "src_alpha",
  runId = "run_03",
  eventId = "sse_06",
): SSEEvent {
  return {
    v: 1,
    event_id: eventId,
    ts: "2026-12-10T09:00:04Z",
    radar_id: null,
    source_id: sourceId,
    run_id: runId,
    type: "run.finished",
    payload: {
      status: "ok",
      records_extracted: 3,
      changes_detected: 2,
      health_state: "healthy",
      is_stale: false,
      duration_ms: 120.5,
    },
  };
}

function makeHeartbeatEvent(seq = 1, eventId = "sse_hb_01"): SSEEvent {
  return {
    v: 1,
    event_id: eventId,
    ts: "2026-12-10T09:00:05Z",
    radar_id: null,
    source_id: null,
    run_id: null,
    type: "system.heartbeat",
    payload: {
      seq,
      server_time: "2026-12-10T09:00:05Z",
    },
  };
}

function getRequestUrl(input: RequestInfo | URL): string {
  if (typeof input === "string") {
    return input;
  }
  if (input instanceof URL) {
    return input.toString();
  }
  return input.url;
}

async function flushMicrotasks(rounds = 8): Promise<void> {
  for (let i = 0; i < rounds; i += 1) {
    await Promise.resolve();
  }
}

interface MockBackendState {
  sources: SourceSummaryDTO[];
  details: Record<string, SourceDetailDTO>;
  records: Record<string, Record<string, RecordsListResponse>>;
  events: Record<string, Record<string, ChangeEventsListResponse>>;
  exploreSessions?: Record<string, ExploreSessionDTO | null>;
  probation?: Record<string, ProbationStatusResponse>;
  runHandler?: (
    sourceId: string,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
  startExploreHandler?: (
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
  approveHandler?: (
    sessionId: string,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
  rejectHandler?: (
    sessionId: string,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
  reExploreHandler?: (
    sourceId: string,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
  rebaselineHandler?: (
    sourceId: string,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
  repairHandler?: (
    sourceId: string,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
  healthResponse?: {
    status: "ok";
    version: string;
    db_journal_mode: string;
    schema_version: string | null;
    dev_loopback_allow: string[];
    sandbox_image_pin_source: "env" | "file" | "none";
    llm_configured: boolean;
  };
  deleteHandler?: (
    sourceId: string,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
}

function createRoutedFetch(state: MockBackendState) {
  const requests: Array<{
    url: string;
    method: string;
    init: RequestInit | undefined;
  }> = [];

  const fetchMock = vi.fn<typeof fetch>(
    async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
      const url = getRequestUrl(input);
      const method = (init?.method ?? "GET").toUpperCase();
      requests.push({ url, method, init });

      if (url === "/api/health" && method === "GET") {
        return makeJsonResponse(
          state.healthResponse ?? {
            status: "ok",
            version: "0.1.0",
            db_journal_mode: "wal",
            schema_version: "0006_repair_attempts",
            dev_loopback_allow: [],
            sandbox_image_pin_source: "none",
            llm_configured: false,
          },
        );
      }

      if (url === "/api/sources" && method === "GET") {
        return makeJsonResponse(state.sources);
      }

      if (url === "/api/sources/explore" && method === "POST") {
        if (state.startExploreHandler !== undefined) {
          return await state.startExploreHandler(init);
        }
        return makeJsonResponse({ detail: "Not implemented" }, 500);
      }

      const approveMatch = /^\/api\/explore-sessions\/([^/?]+)\/approve$/.exec(url);
      if (approveMatch !== null && method === "POST") {
        const sessionId = decodeURIComponent(approveMatch[1] ?? "");
        if (state.approveHandler !== undefined) {
          return await state.approveHandler(sessionId, init);
        }
        return makeJsonResponse({ detail: "Not found" }, 404);
      }

      const rejectMatch = /^\/api\/explore-sessions\/([^/?]+)\/reject$/.exec(url);
      if (rejectMatch !== null && method === "POST") {
        const sessionId = decodeURIComponent(rejectMatch[1] ?? "");
        if (state.rejectHandler !== undefined) {
          return await state.rejectHandler(sessionId, init);
        }
        return makeJsonResponse({ detail: "Not found" }, 404);
      }

      const exploreSessionMatch = /^\/api\/sources\/([^/?]+)\/explore-session$/.exec(
        url,
      );
      if (exploreSessionMatch !== null && method === "GET") {
        const sourceId = decodeURIComponent(exploreSessionMatch[1] ?? "");
        const session = state.exploreSessions?.[sourceId] ?? null;
        if (session === null) {
          return makeJsonResponse({ detail: "Explore session not found" }, 404);
        }
        return makeJsonResponse(session);
      }

      const probationMatch = /^\/api\/sources\/([^/?]+)\/probation$/.exec(url);
      if (probationMatch !== null && method === "GET") {
        const sourceId = decodeURIComponent(probationMatch[1] ?? "");
        const payload = state.probation?.[sourceId];
        if (payload === undefined) {
          return makeJsonResponse({ detail: "Source not found" }, 404);
        }
        return makeJsonResponse(payload);
      }

      const repairMatch = /^\/api\/sources\/([^/?]+)\/repair$/.exec(url);
      if (repairMatch !== null && method === "POST") {
        const sourceId = decodeURIComponent(repairMatch[1] ?? "");
        if (state.repairHandler !== undefined) {
          return await state.repairHandler(sourceId, init);
        }
        return makeJsonResponse({ detail: "Not implemented" }, 500);
      }

      const reExploreMatch = /^\/api\/sources\/([^/?]+)\/re-explore$/.exec(url);
      if (reExploreMatch !== null && method === "POST") {
        const sourceId = decodeURIComponent(reExploreMatch[1] ?? "");
        if (state.reExploreHandler !== undefined) {
          return await state.reExploreHandler(sourceId, init);
        }
        return makeJsonResponse({ detail: "Not found" }, 404);
      }

      const rebaselineMatch = /^\/api\/sources\/([^/?]+)\/rebaseline$/.exec(url);
      if (rebaselineMatch !== null && method === "POST") {
        const sourceId = decodeURIComponent(rebaselineMatch[1] ?? "");
        if (state.rebaselineHandler !== undefined) {
          return await state.rebaselineHandler(sourceId, init);
        }
        return makeJsonResponse({ detail: "Not found" }, 404);
      }

      const runMatch = /^\/api\/sources\/([^/?]+)\/run$/.exec(url);
      if (runMatch !== null && method === "POST") {
        const sourceId = decodeURIComponent(runMatch[1] ?? "");
        if (state.runHandler !== undefined) {
          return await state.runHandler(sourceId, init);
        }
        return makeJsonResponse(makeRunTriggerResponse({ source_id: sourceId }));
      }

      const recordsMatch = /^\/api\/sources\/([^/?]+)\/records(?:\?(.*))?$/.exec(
        url,
      );
      if (recordsMatch !== null && method === "GET") {
        const sourceId = decodeURIComponent(recordsMatch[1] ?? "");
        const params = new URLSearchParams(recordsMatch[2] ?? "");
        const cursorKey = params.get("cursor") ?? "__head__";
        const payload = state.records[sourceId]?.[cursorKey];
        if (payload === undefined) {
          return makeJsonResponse({ detail: "Not found" }, 404);
        }
        return makeJsonResponse(payload);
      }

      const eventsMatch =
        /^\/api\/sources\/([^/?]+)\/change-events(?:\?(.*))?$/.exec(url);
      if (eventsMatch !== null && method === "GET") {
        const sourceId = decodeURIComponent(eventsMatch[1] ?? "");
        const params = new URLSearchParams(eventsMatch[2] ?? "");
        const cursorKey = params.get("cursor") ?? "__head__";
        const payload = state.events[sourceId]?.[cursorKey];
        if (payload === undefined) {
          return makeJsonResponse({ detail: "Not found" }, 404);
        }
        return makeJsonResponse(payload);
      }

      const detailMatch = /^\/api\/sources\/([^/?]+)$/.exec(url);
      if (detailMatch !== null && method === "DELETE") {
        const sourceId = decodeURIComponent(detailMatch[1] ?? "");
        if (state.deleteHandler !== undefined) {
          return await state.deleteHandler(sourceId, init);
        }
        return new Response(null, { status: 204 });
      }
      if (detailMatch !== null && method === "GET") {
        const sourceId = decodeURIComponent(detailMatch[1] ?? "");
        const payload = state.details[sourceId];
        if (payload === undefined) {
          return makeJsonResponse({ detail: "Not found" }, 404);
        }
        return makeJsonResponse(payload);
      }

      return makeJsonResponse({ detail: `Unhandled ${method} ${url}` }, 404);
    },
  );

  return { fetchMock, requests };
}

function createTwoSourceBackend(): MockBackendState {
  const alphaSummary = makeSourceSummary({
    source_id: "src_alpha",
    name: "Alpha Scholarships",
    active_record_count: 2,
  });
  const betaSummary = makeSourceSummary({
    source_id: "src_beta",
    name: "Beta Fellowships",
    active_record_count: 1,
    health_state: "suspect",
    is_stale: true,
    consecutive_suspect_runs: 1,
  });

  return {
    sources: [alphaSummary, betaSummary],
    details: {
      src_alpha: makeSourceDetail(alphaSummary),
      src_beta: makeSourceDetail(betaSummary),
    },
    records: {
      src_alpha: {
        __head__: makeRecordsResponse({
          source_id: "src_alpha",
          records: [
            makeRecord({ record_key: "ann-01" }),
            makeRecord({
              record_key: "ann-02",
              data: {
                id: "ann-02",
                title: "Second Grant",
                deadline: "2026-08-01",
                stipend: 2000,
                url: "http://127.0.0.1:8765/a/2",
              },
            }),
          ],
          total_count: 2,
          next_cursor: null,
        }),
      },
      src_beta: {
        __head__: makeRecordsResponse({
          source_id: "src_beta",
          is_stale: true,
          records: [
            makeRecord({
              record_key: "beta-01",
              data: {
                id: "beta-01",
                title: "Beta Fellowship",
                deadline: "2026-09-15",
                stipend: 3000,
                url: "http://127.0.0.1:8765/b/1",
              },
            }),
          ],
          total_count: 1,
          next_cursor: null,
        }),
      },
    },
    events: {
      src_alpha: {
        __head__: makeEventsResponse({
          source_id: "src_alpha",
          events: [makeChangeEvent({ event_id: "evt_a1", source_id: "src_alpha" })],
          total_count: 1,
          next_cursor: null,
        }),
      },
      src_beta: {
        __head__: makeEventsResponse({
          source_id: "src_beta",
          events: [
            makeChangeEvent({
              event_id: "evt_b1",
              source_id: "src_beta",
              record_key: "beta-01",
              kind: "new",
              changed_fields: [],
              before: null,
              after: { title: "Beta Fellowship" },
            }),
          ],
          total_count: 1,
          next_cursor: null,
        }),
      },
    },
  };
}

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("useSourceMonitor", () => {
  describe("initial hydration and auto-selection", () => {
    it("hydrates sources on mount, auto-selects first source, and fetches detail, records(status=all&limit=50), and change-events(limit=50) in parallel", async () => {
      const state = createTwoSourceBackend();
      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const eventSourceFactory = (url: string): EventSourceLike => {
        const es = new MockEventSource(url);
        sseSources.push(es);
        return es;
      };

      const { result } = renderHook(() =>
        useSourceMonitor({ eventSourceFactory }),
      );

      expect(result.current.isInitialLoading).toBe(true);
      expect(result.current.sseStatus).toBe("connecting");
      expect(sseSources).toHaveLength(1);
      expect(sseSources[0]?.url).toBe("/api/events");

      await act(async () => {
        await flushMicrotasks();
      });

      expect(result.current.isInitialLoading).toBe(false);
      expect(result.current.error).toBeNull();
      expect(result.current.sources).toHaveLength(2);
      expect(result.current.selectedSourceId).toBe("src_alpha");
      expect(result.current.detail?.source_id).toBe("src_alpha");
      expect(result.current.records.map((r) => r.record_key)).toEqual([
        "ann-01",
        "ann-02",
      ]);
      expect(result.current.recordsTotalCount).toBe(2);
      expect(result.current.recordsNextCursor).toBeNull();
      expect(result.current.recordsIsStale).toBe(false);
      expect(result.current.changeEvents.map((e) => e.event_id)).toEqual([
        "evt_a1",
      ]);
      expect(result.current.eventsTotalCount).toBe(1);
      expect(result.current.eventsNextCursor).toBeNull();

      expect(requests.map((r) => `${r.method} ${r.url}`)).toEqual([
        "GET /api/sources",
        "GET /api/health",
        "GET /api/sources/src_alpha",
        "GET /api/sources/src_alpha/records?status=all&limit=50",
        "GET /api/sources/src_alpha/change-events?limit=50",
      ]);

      // Opening SSE transitions connecting -> connected WITHOUT duplicating initial REST fetches
      act(() => {
        sseSources[0]?.emitOpen();
      });
      await act(async () => {
        await flushMicrotasks();
      });

      expect(result.current.sseStatus).toBe("connected");
      expect(requests).toHaveLength(5);
    });

    it("preserves initialSourceId when present in sources and falls back to first source when absent", async () => {
      const state = createTwoSourceBackend();
      const { fetchMock } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const eventSourceFactory = (url: string): EventSourceLike => {
        const es = new MockEventSource(url);
        sseSources.push(es);
        return es;
      };

      const { result: kept } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory,
          initialSourceId: "src_beta",
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      expect(kept.current.selectedSourceId).toBe("src_beta");
      expect(kept.current.detail?.source_id).toBe("src_beta");
      expect(kept.current.recordsIsStale).toBe(true);
      expect(kept.current.records.map((r) => r.record_key)).toEqual(["beta-01"]);

      const { result: fallback } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory,
          initialSourceId: "src_missing",
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      expect(fallback.current.selectedSourceId).toBe("src_alpha");
      expect(fallback.current.detail?.source_id).toBe("src_alpha");
    });

    it("handles an empty sources list cleanly without issuing source detail requests", async () => {
      const state: MockBackendState = {
        sources: [],
        details: {},
        records: {},
        events: {},
      };
      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      expect(result.current.isInitialLoading).toBe(false);
      expect(result.current.sources).toEqual([]);
      expect(result.current.selectedSourceId).toBeNull();
      expect(result.current.detail).toBeNull();
      expect(result.current.records).toEqual([]);
      expect(result.current.changeEvents).toEqual([]);
      expect(result.current.error).toBeNull();
      expect(requests.map((r) => r.url)).toEqual(["/api/sources", "/api/health"]);
    });

    it("surfaces initial fetch errors gracefully and clears isInitialLoading", async () => {
      const fetchMock = vi
        .fn<typeof fetch>()
        .mockResolvedValue(
          makeJsonResponse({ detail: "Database temporarily unavailable" }, 503),
        );
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      expect(result.current.isInitialLoading).toBe(false);
      expect(result.current.error).toBe("Database temporarily unavailable");
      expect(result.current.sources).toEqual([]);
    });
  });

  describe("coalesced SSE invalidation", () => {
    it("coalesces a rapid 5-event run burst into 1 immediate REST refresh on run.finished with zero trailing debounce refetch", async () => {
      vi.useFakeTimers();
      expect(DEFAULT_INVALIDATION_DEBOUNCE_MS).toBe(80);

      const state = createTwoSourceBackend();
      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const eventSourceFactory = (url: string): EventSourceLike => {
        const es = new MockEventSource(url);
        sseSources.push(es);
        return es;
      };

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory,
          invalidationDebounceMs: 80,
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      const es = sseSources[0];
      expect(es).toBeDefined();
      act(() => {
        es?.emitOpen();
      });

      // Clear recorded initial hydration requests (4 source requests + 1 /api/health probe)
      expect(requests).toHaveLength(5);
      requests.length = 0;

      // Backend updates to v2 state for src_alpha
      state.sources[0] = makeSourceSummary({
        source_id: "src_alpha",
        active_record_count: 3,
        last_run_at: "2026-12-10T09:00:04Z",
      });
      state.details["src_alpha"] = makeSourceDetail(state.sources[0]);
      state.records["src_alpha"] = {
        __head__: makeRecordsResponse({
          source_id: "src_alpha",
          records: [
            makeRecord({ record_key: "ann-01" }),
            makeRecord({ record_key: "ann-02" }),
            makeRecord({
              record_key: "ann-03",
              data: {
                id: "ann-03",
                title: "Brand New Grant",
                deadline: "2026-10-01",
                stipend: 2500,
                url: "http://127.0.0.1:8765/a/3",
              },
            }),
          ],
          total_count: 3,
          next_cursor: null,
        }),
      };
      state.events["src_alpha"] = {
        __head__: makeEventsResponse({
          source_id: "src_alpha",
          events: [
            makeChangeEvent({
              event_id: "evt_v2_new",
              run_id: "run_03",
              record_key: "ann-03",
              kind: "new",
              changed_fields: [],
              before: null,
              after: { title: "Brand New Grant" },
              created_at: "2026-12-10T09:00:04Z",
            }),
          ],
          total_count: 1,
          next_cursor: null,
        }),
      };

      // Emit 4 non-terminal events over 30ms -> zero REST refreshes yet
      act(() => {
        es?.emitSSE(makeRunStartedEvent("src_alpha", "run_03", "e1"));
      });
      expect(result.current.isRunning).toBe(true);

      await act(async () => {
        await vi.advanceTimersByTimeAsync(10);
      });
      act(() => {
        es?.emitSSE(makeFetchCompletedEvent("src_alpha", "run_03", "e2"));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10);
      });
      act(() => {
        es?.emitSSE(makeExtractCompletedEvent("src_alpha", "run_03", "e3"));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10);
      });
      act(() => {
        es?.emitSSE(makeDiffComputedEvent("src_alpha", "run_03", "e4"));
      });

      expect(requests).toHaveLength(0);

      // 5th event (run.finished) flushes immediately, canceling pending debounce timer
      await act(async () => {
        es?.emitSSE(makeRunFinishedEvent("src_alpha", "run_03", "e5"));
        await flushMicrotasks();
      });

      expect(result.current.isRunning).toBe(false);
      // Exactly 1 full refresh bundle (sources + detail + records + change-events)
      expect(requests.map((r) => `${r.method} ${r.url}`)).toEqual([
        "GET /api/sources",
        "GET /api/sources/src_alpha",
        "GET /api/sources/src_alpha/records?status=all&limit=50",
        "GET /api/sources/src_alpha/change-events?limit=50",
      ]);
      expect(result.current.records.map((r) => r.record_key)).toEqual([
        "ann-01",
        "ann-02",
        "ann-03",
      ]);
      expect(result.current.changeEvents.map((e) => e.event_id)).toEqual([
        "evt_v2_new",
      ]);

      // Advancing past debounce window triggers zero trailing duplicate fetches
      await act(async () => {
        await vi.advanceTimersByTimeAsync(500);
        await flushMicrotasks();
      });
      expect(requests).toHaveLength(4);
    });

    it("debounces non-terminal SSE events and flushes once after invalidationDebounceMs", async () => {
      vi.useFakeTimers();

      const state = createTwoSourceBackend();
      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
          invalidationDebounceMs: 80,
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });
      act(() => {
        sseSources[0]?.emitOpen();
      });
      requests.length = 0;

      act(() => {
        sseSources[0]?.emitSSE(makeRunStartedEvent("src_alpha", "run_04", "d1"));
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(50);
      });
      act(() => {
        sseSources[0]?.emitSSE(
          makeFetchCompletedEvent("src_alpha", "run_04", "d2"),
        );
      });
      // Still 50ms after second event (< 80ms) -> 0 refreshes
      await act(async () => {
        await vi.advanceTimersByTimeAsync(79);
      });
      expect(requests).toHaveLength(0);

      // At 80ms after last non-terminal event -> exactly 1 full refresh
      await act(async () => {
        await vi.advanceTimersByTimeAsync(1);
        await flushMicrotasks();
      });
      expect(requests).toHaveLength(4);
      expect(result.current.isRunning).toBe(true);
    });

    it("flushes immediately on health.changed without waiting for debounce timer", async () => {
      vi.useFakeTimers();

      const state = createTwoSourceBackend();
      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
          invalidationDebounceMs: 80,
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });
      act(() => {
        sseSources[0]?.emitOpen();
      });
      requests.length = 0;

      state.sources[0] = makeSourceSummary({
        source_id: "src_alpha",
        health_state: "suspect",
        is_stale: true,
        consecutive_suspect_runs: 1,
      });
      state.details["src_alpha"] = makeSourceDetail(state.sources[0]);

      act(() => {
        sseSources[0]?.emitSSE(makeExtractCompletedEvent("src_alpha", "run_05", "h1"));
      });
      expect(requests).toHaveLength(0);

      await act(async () => {
        sseSources[0]?.emitSSE(makeHealthChangedEvent("src_alpha", "run_05", "h2"));
        await flushMicrotasks();
      });

      expect(requests).toHaveLength(4);
      expect(result.current.detail?.health_state).toBe("suspect");

      // Debounce timer was canceled — advancing timers does not refetch again
      await act(async () => {
        await vi.advanceTimersByTimeAsync(200);
        await flushMicrotasks();
      });
      expect(requests).toHaveLength(4);
    });

    it("ignores system.heartbeat events and refreshes only sidebar sources for non-selected source events", async () => {
      vi.useFakeTimers();

      const state = createTwoSourceBackend();
      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
          invalidationDebounceMs: 80,
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });
      act(() => {
        sseSources[0]?.emitOpen();
      });
      requests.length = 0;

      // Heartbeat must NEVER trigger REST traffic
      await act(async () => {
        sseSources[0]?.emitSSE(makeHeartbeatEvent(1, "hb1"));
        sseSources[0]?.emitSSE(makeHeartbeatEvent(2, "hb2"));
        await vi.advanceTimersByTimeAsync(300);
        await flushMicrotasks();
      });
      expect(requests).toHaveLength(0);

      // Update beta in sidebar; selected source is still src_alpha
      state.sources[1] = makeSourceSummary({
        source_id: "src_beta",
        name: "Beta Fellowships",
        health_state: "healthy",
        is_stale: false,
        active_record_count: 9,
      });

      await act(async () => {
        sseSources[0]?.emitSSE(makeRunStartedEvent("src_beta", "run_b1", "ob1"));
        sseSources[0]?.emitSSE(makeRunFinishedEvent("src_beta", "run_b1", "ob2"));
        await flushMicrotasks();
      });

      // Only GET /api/sources is fetched; active src_alpha detail/records/events untouched
      expect(requests.map((r) => `${r.method} ${r.url}`)).toEqual([
        "GET /api/sources",
      ]);
      expect(result.current.isRunning).toBe(false);
      expect(
        result.current.sources.find((s) => s.source_id === "src_beta")
          ?.active_record_count,
      ).toBe(9);
      expect(result.current.selectedSourceId).toBe("src_alpha");
    });

    it("preserves full invalidation scope when a selected-source event and another-source event coalesce in the same burst", async () => {
      vi.useFakeTimers();

      const state = createTwoSourceBackend();
      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
          invalidationDebounceMs: 80,
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });
      act(() => {
        sseSources[0]?.emitOpen();
      });
      requests.length = 0;

      // Selected source emits diff.computed (full scope), then other source finishes immediately
      await act(async () => {
        sseSources[0]?.emitSSE(makeDiffComputedEvent("src_alpha", "run_a9", "m1"));
        sseSources[0]?.emitSSE(makeRunFinishedEvent("src_beta", "run_b9", "m2"));
        await flushMicrotasks();
      });

      expect(requests.map((r) => `${r.method} ${r.url}`)).toEqual([
        "GET /api/sources",
        "GET /api/sources/src_alpha",
        "GET /api/sources/src_alpha/records?status=all&limit=50",
        "GET /api/sources/src_alpha/change-events?limit=50",
      ]);
    });
  });

  describe("full reconnect hydration (disconnected -> connected)", () => {
    it("unconditionally performs a full REST refresh on disconnected -> connected so zero outage changes are lost and reconciles stale isRunning", async () => {
      vi.useFakeTimers();

      const state = createTwoSourceBackend();
      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
          reconnectDelayMs: 500,
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      const firstEs = sseSources[0];
      act(() => {
        firstEs?.emitOpen();
      });
      expect(result.current.sseStatus).toBe("connected");

      // A run starts before disconnect
      act(() => {
        firstEs?.emitSSE(makeRunStartedEvent("src_alpha", "run_outage", "o1"));
      });
      expect(result.current.isRunning).toBe(true);

      requests.length = 0;

      // SSE disconnects (CLOSED -> triggers reconnect after 500ms)
      act(() => {
        firstEs?.emitError(EVENT_SOURCE_CLOSED);
      });
      expect(result.current.sseStatus).toBe("disconnected");
      // Existing table stays readable during disconnect
      expect(result.current.records.map((r) => r.record_key)).toEqual([
        "ann-01",
        "ann-02",
      ]);

      // While disconnected, the run finishes on the backend and adds ann-99 + change event
      state.sources[0] = makeSourceSummary({
        source_id: "src_alpha",
        active_record_count: 3,
        last_run_at: "2026-12-10T09:15:00Z",
        last_run_status: "ok",
      });
      state.details["src_alpha"] = makeSourceDetail(state.sources[0]);
      state.records["src_alpha"] = {
        __head__: makeRecordsResponse({
          source_id: "src_alpha",
          records: [
            makeRecord({ record_key: "ann-01" }),
            makeRecord({ record_key: "ann-02" }),
            makeRecord({
              record_key: "ann-99",
              data: {
                id: "ann-99",
                title: "Added During Outage",
                deadline: "2026-11-01",
                stipend: 4000,
                url: "http://127.0.0.1:8765/a/99",
              },
            }),
          ],
          total_count: 3,
          next_cursor: null,
        }),
      };
      state.events["src_alpha"] = {
        __head__: makeEventsResponse({
          source_id: "src_alpha",
          events: [
            makeChangeEvent({
              event_id: "evt_outage_new",
              run_id: "run_outage",
              record_key: "ann-99",
              kind: "new",
              changed_fields: [],
              before: null,
              after: { title: "Added During Outage" },
              created_at: "2026-12-10T09:15:00Z",
            }),
          ],
          total_count: 1,
          next_cursor: null,
        }),
      };

      // Advance reconnect delay -> second EventSource opens -> disconnected -> connected
      await act(async () => {
        await vi.advanceTimersByTimeAsync(500);
      });
      expect(sseSources).toHaveLength(2);
      const secondEs = sseSources[1];

      await act(async () => {
        secondEs?.emitOpen();
        await flushMicrotasks();
      });

      expect(result.current.sseStatus).toBe("connected");
      expect(requests.map((r) => `${r.method} ${r.url}`)).toEqual([
        "GET /api/sources",
        "GET /api/sources/src_alpha",
        "GET /api/sources/src_alpha/records?status=all&limit=50",
        "GET /api/sources/src_alpha/change-events?limit=50",
        "GET /api/health",
      ]);
      expect(result.current.records.map((r) => r.record_key)).toEqual([
        "ann-01",
        "ann-02",
        "ann-99",
      ]);
      expect(result.current.changeEvents.map((e) => e.event_id)).toEqual([
        "evt_outage_new",
      ]);
      // Missed run.finished during disconnect is reconciled cleanly from fresh backend state
      expect(result.current.isRunning).toBe(false);
    });
  });

  describe("rapid source switching and stale response protection", () => {
    it("aborts superseded in-flight fetches on rapid switching and ignores stale out-of-order responses", async () => {
      const alphaSummary = makeSourceSummary({ source_id: "src_alpha", name: "Alpha" });
      const betaSummary = makeSourceSummary({ source_id: "src_beta", name: "Beta" });
      const gammaSummary = makeSourceSummary({ source_id: "src_gamma", name: "Gamma" });

      const betaSignals: AbortSignal[] = [];
      const betaDeferreds: Array<Deferred<Response>> = [];

      const fetchMock = vi.fn<typeof fetch>(
        async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
          const url = getRequestUrl(input);

          if (url === "/api/sources") {
            return makeJsonResponse([alphaSummary, betaSummary, gammaSummary]);
          }
          if (url === "/api/sources/src_alpha") {
            return makeJsonResponse(makeSourceDetail(alphaSummary));
          }
          if (url.startsWith("/api/sources/src_alpha/records")) {
            return makeJsonResponse(
              makeRecordsResponse({
                source_id: "src_alpha",
                records: [makeRecord({ record_key: "alpha-1" })],
                total_count: 1,
              }),
            );
          }
          if (url.startsWith("/api/sources/src_alpha/change-events")) {
            return makeJsonResponse(
              makeEventsResponse({
                source_id: "src_alpha",
                events: [makeChangeEvent({ event_id: "evt_alpha", source_id: "src_alpha" })],
                total_count: 1,
              }),
            );
          }

          // Deliberately hold src_beta requests open (even ignoring signal.aborted to prove seq guard works too!)
          if (url.startsWith("/api/sources/src_beta")) {
            if (init?.signal !== undefined && init.signal !== null) {
              betaSignals.push(init.signal);
            }
            const deferred = createDeferred<Response>();
            betaDeferreds.push(deferred);
            return deferred.promise;
          }

          if (url === "/api/sources/src_gamma") {
            return makeJsonResponse(makeSourceDetail(gammaSummary));
          }
          if (url.startsWith("/api/sources/src_gamma/records")) {
            return makeJsonResponse(
              makeRecordsResponse({
                source_id: "src_gamma",
                records: [makeRecord({ record_key: "gamma-1" })],
                total_count: 1,
              }),
            );
          }
          if (url.startsWith("/api/sources/src_gamma/change-events")) {
            return makeJsonResponse(
              makeEventsResponse({
                source_id: "src_gamma",
                events: [makeChangeEvent({ event_id: "evt_gamma", source_id: "src_gamma" })],
                total_count: 1,
              }),
            );
          }

          return makeJsonResponse({ detail: "Not found" }, 404);
        },
      );
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });
      expect(result.current.selectedSourceId).toBe("src_alpha");
      expect(result.current.records.map((r) => r.record_key)).toEqual(["alpha-1"]);

      // Rapid switch: src_alpha -> src_beta -> src_gamma before src_beta finishes
      act(() => {
        result.current.selectSource("src_beta");
      });
      expect(result.current.selectedSourceId).toBe("src_beta");
      expect(result.current.isSourceLoading).toBe(true);
      expect(betaSignals).toHaveLength(3);
      expect(betaSignals.every((s) => !s.aborted)).toBe(true);

      await act(async () => {
        result.current.selectSource("src_gamma");
        await flushMicrotasks();
      });

      // Every superseded src_beta fetch was aborted immediately
      expect(betaSignals.every((s) => s.aborted)).toBe(true);
      expect(result.current.selectedSourceId).toBe("src_gamma");
      expect(result.current.isSourceLoading).toBe(false);
      expect(result.current.detail?.source_id).toBe("src_gamma");
      expect(result.current.records.map((r) => r.record_key)).toEqual(["gamma-1"]);
      expect(result.current.changeEvents.map((e) => e.event_id)).toEqual(["evt_gamma"]);

      // Even if stale src_beta responses resolve late out-of-order, they NEVER overwrite src_gamma
      await act(async () => {
        betaDeferreds[0]?.resolve(makeJsonResponse(makeSourceDetail(betaSummary)));
        betaDeferreds[1]?.resolve(
          makeJsonResponse(
            makeRecordsResponse({
              source_id: "src_beta",
              records: [makeRecord({ record_key: "stale-beta-1" })],
              total_count: 1,
            }),
          ),
        );
        betaDeferreds[2]?.resolve(
          makeJsonResponse(
            makeEventsResponse({
              source_id: "src_beta",
              events: [makeChangeEvent({ event_id: "stale_evt_beta", source_id: "src_beta" })],
              total_count: 1,
            }),
          ),
        );
        await flushMicrotasks();
      });

      expect(result.current.selectedSourceId).toBe("src_gamma");
      expect(result.current.detail?.source_id).toBe("src_gamma");
      expect(result.current.records.map((r) => r.record_key)).toEqual(["gamma-1"]);
      expect(result.current.changeEvents.map((e) => e.event_id)).toEqual(["evt_gamma"]);
    });

    it("ignores stale superseded full-refresh responses when a newer refresh completes first", async () => {
      const state = createTwoSourceBackend();
      let detailCallCount = 0;
      const staleDetailDeferred = createDeferred<Response>();

      const { fetchMock: baseFetch } = createRoutedFetch(state);
      const fetchMock = vi.fn<typeof fetch>(
        async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
          const url = getRequestUrl(input);
          if (url === "/api/sources/src_alpha" && (init?.method ?? "GET") === "GET") {
            detailCallCount += 1;
            if (detailCallCount === 2) {
              // Refresh #1 hangs
              return staleDetailDeferred.promise;
            }
          }
          return baseFetch(input, init);
        },
      );
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      // Start Refresh #1 (hangs on detail)
      let refresh1Promise: Promise<void> | undefined;
      act(() => {
        refresh1Promise = result.current.refresh();
      });

      // Update backend to newer timestamp and trigger Refresh #2 (supersedes #1)
      state.details["src_alpha"] = makeSourceDetail({
        source_id: "src_alpha",
        last_run_at: "2026-12-10T11:00:00Z",
      });

      await act(async () => {
        await result.current.refresh();
        await flushMicrotasks();
      });

      expect(result.current.detail?.last_run_at).toBe("2026-12-10T11:00:00Z");

      // Now stale Refresh #1 resolves with older timestamp -> MUST be ignored
      await act(async () => {
        staleDetailDeferred.resolve(
          makeJsonResponse(
            makeSourceDetail({
              source_id: "src_alpha",
              last_run_at: "2026-12-10T07:00:00Z",
            }),
          ),
        );
        await refresh1Promise;
        await flushMicrotasks();
      });

      expect(result.current.detail?.last_run_at).toBe("2026-12-10T11:00:00Z");
    });

    it("falls back to the first remaining source when the selected source is removed on full refresh", async () => {
      const state = createTwoSourceBackend();
      const { fetchMock } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
          initialSourceId: "src_beta",
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });
      expect(result.current.selectedSourceId).toBe("src_beta");
      expect(result.current.detail?.source_id).toBe("src_beta");

      // Backend removes src_beta before next full refresh
      state.sources = state.sources.filter((s) => s.source_id !== "src_beta");
      delete state.details["src_beta"];
      delete state.records["src_beta"];
      delete state.events["src_beta"];

      await act(async () => {
        await result.current.refresh();
        await flushMicrotasks();
      });

      expect(result.current.selectedSourceId).toBe("src_alpha");
      expect(result.current.detail?.source_id).toBe("src_alpha");
      expect(result.current.records.map((r) => r.record_key)).toEqual([
        "ann-01",
        "ann-02",
      ]);
      expect(result.current.error).toBeNull();
    });
  });

  describe("manual triggerRun (200 OK, 409 Conflict, errors, and SSE reconciliation)", () => {
    it("sends POST /api/sources/{id}/run with JSON {} body, sets isRunning while pending, clears on 200, and refreshes data", async () => {
      const state = createTwoSourceBackend();
      const runDeferred = createDeferred<Response>();
      let capturedRunInit: RequestInit | undefined;
      let runPostCalls = 0;

      state.runHandler = (_sourceId, init) => {
        runPostCalls += 1;
        capturedRunInit = init;
        return runDeferred.promise;
      };

      const { fetchMock } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      expect(result.current.isRunning).toBe(false);

      // Start triggerRun (and verify duplicate concurrent click is ignored)
      let runPromise: Promise<void> | undefined;
      act(() => {
        runPromise = result.current.triggerRun();
        void result.current.triggerRun();
      });

      expect(result.current.isRunning).toBe(true);
      expect(runPostCalls).toBe(1);
      expect(capturedRunInit?.method).toBe("POST");
      expect(capturedRunInit?.body).toBe("{}");
      const headers = new Headers(capturedRunInit?.headers);
      expect(headers.get("content-type")).toBe("application/json");
      expect(headers.get("accept")).toBe("application/json");

      // Backend updates after run completes
      state.records["src_alpha"] = {
        __head__: makeRecordsResponse({
          source_id: "src_alpha",
          records: [
            makeRecord({ record_key: "ann-01" }),
            makeRecord({ record_key: "ann-02" }),
            makeRecord({ record_key: "ann-after-run" }),
          ],
          total_count: 3,
        }),
      };

      await act(async () => {
        runDeferred.resolve(
          makeJsonResponse(
            makeRunTriggerResponse({ run_id: "run_manual_1", source_id: "src_alpha" }),
          ),
        );
        await runPromise;
        await flushMicrotasks();
      });

      expect(result.current.isRunning).toBe(false);
      expect(result.current.error).toBeNull();
      expect(result.current.runNotice).toBe("Kontrol bitti: 2 değişiklik bulundu.");
      expect(result.current.records.map((r) => r.record_key)).toContain(
        "ann-after-run",
      );
    });

    it("handles 409 Conflict with calm runNotice ('Kontrol zaten sürüyor'), zero error banner, and refreshes state", async () => {
      const state = createTwoSourceBackend();
      state.runHandler = () =>
        makeJsonResponse(
          { detail: "Run already in progress for source src_alpha" },
          409,
        );

      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });
      act(() => {
        sseSources[0]?.emitOpen();
      });
      requests.length = 0;

      // Backend reports source is currently running when refreshed after 409
      state.sources[0] = makeSourceSummary({
        source_id: "src_alpha",
        last_run_status: "running",
      });
      state.details["src_alpha"] = makeSourceDetail(state.sources[0]);

      await act(async () => {
        await result.current.triggerRun();
        await flushMicrotasks();
      });

      expect(result.current.runNotice).toBe(RUN_CONFLICT_NOTICE_TR);
      expect(result.current.runNotice).toBe("Kontrol zaten sürüyor");
      expect(result.current.error).toBeNull();
      expect(result.current.isRunning).toBe(true);
      // Verify state refresh happened after 409
      expect(requests.map((r) => `${r.method} ${r.url}`)).toEqual([
        "POST /api/sources/src_alpha/run",
        "GET /api/sources",
        "GET /api/sources/src_alpha",
        "GET /api/sources/src_alpha/records?status=all&limit=50",
        "GET /api/sources/src_alpha/change-events?limit=50",
      ]);

      // When SSE run.finished arrives, runNotice clears and isRunning reconciles to false
      state.sources[0] = makeSourceSummary({
        source_id: "src_alpha",
        last_run_status: "ok",
      });
      state.details["src_alpha"] = makeSourceDetail(state.sources[0]);

      await act(async () => {
        sseSources[0]?.emitSSE(makeRunFinishedEvent("src_alpha", "run_409", "f409"));
        await flushMicrotasks();
      });

      expect(result.current.runNotice).toBeNull();
      expect(result.current.isRunning).toBe(false);
    });

    it("clears isRunning immediately when SSE run.finished arrives before POST /run resolves and skips redundant duplicate refresh", async () => {
      const state = createTwoSourceBackend();
      const runDeferred = createDeferred<Response>();
      state.runHandler = () => runDeferred.promise;

      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });
      act(() => {
        sseSources[0]?.emitOpen();
      });
      requests.length = 0;

      let runPromise: Promise<void> | undefined;
      act(() => {
        runPromise = result.current.triggerRun();
      });
      expect(result.current.isRunning).toBe(true);

      // SSE run.finished arrives slightly before HTTP 200 resolves
      await act(async () => {
        sseSources[0]?.emitSSE(makeRunFinishedEvent("src_alpha", "run_sync", "rs1"));
        await flushMicrotasks();
      });
      expect(result.current.isRunning).toBe(false);
      // 1 POST + 1 full refresh (4 GETs) = 5
      expect(requests).toHaveLength(5);

      // Now HTTP 200 resolves with the SAME run_id -> no duplicate refresh
      await act(async () => {
        runDeferred.resolve(
          makeJsonResponse(
            makeRunTriggerResponse({ run_id: "run_sync", source_id: "src_alpha" }),
          ),
        );
        await runPromise;
        await flushMicrotasks();
      });
      expect(requests).toHaveLength(5);
      expect(result.current.isRunning).toBe(false);
    });

    it("surfaces non-409 triggerRun errors into error state and clears isRunning", async () => {
      const state = createTwoSourceBackend();
      state.runHandler = () =>
        makeJsonResponse({ detail: "Runner failed unexpectedly" }, 500);

      const { fetchMock } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      await act(async () => {
        await result.current.triggerRun();
        await flushMicrotasks();
      });

      expect(result.current.isRunning).toBe(false);
      expect(result.current.runNotice).toBeNull();
      expect(result.current.error).toBe("Runner failed unexpectedly");
    });

    it("does not let a late HTTP response from an earlier triggerRun clear isRunning for a subsequent manual run", async () => {
      const state = createTwoSourceBackend();
      const run1Deferred = createDeferred<Response>();
      const run2Deferred = createDeferred<Response>();
      let runCalls = 0;

      state.runHandler = () => {
        runCalls += 1;
        return runCalls === 1 ? run1Deferred.promise : run2Deferred.promise;
      };

      const { fetchMock } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });
      act(() => {
        sseSources[0]?.emitOpen();
      });

      // Run #1 starts; SSE run.finished arrives before HTTP #1 settles
      let run1Promise: Promise<void> | undefined;
      act(() => {
        run1Promise = result.current.triggerRun();
      });
      await act(async () => {
        sseSources[0]?.emitSSE(makeRunFinishedEvent("src_alpha", "run_1", "r1f"));
        await flushMicrotasks();
      });
      expect(result.current.isRunning).toBe(false);

      // Run #2 starts immediately before HTTP #1 resolves
      let run2Promise: Promise<void> | undefined;
      act(() => {
        run2Promise = result.current.triggerRun();
      });
      expect(result.current.isRunning).toBe(true);

      // Late HTTP #1 settles -> must NOT clear isRunning for Run #2
      await act(async () => {
        run1Deferred.resolve(
          makeJsonResponse(
            makeRunTriggerResponse({ run_id: "run_1", source_id: "src_alpha" }),
          ),
        );
        await run1Promise;
        await flushMicrotasks();
      });
      expect(result.current.isRunning).toBe(true);

      // HTTP #2 settles -> now isRunning clears cleanly
      await act(async () => {
        run2Deferred.resolve(
          makeJsonResponse(
            makeRunTriggerResponse({ run_id: "run_2", source_id: "src_alpha" }),
          ),
        );
        await run2Promise;
        await flushMicrotasks();
      });
      expect(result.current.isRunning).toBe(false);
    });
  });

  describe("cursor pagination (loadMoreRecords & loadMoreEvents)", () => {
    it("appends next record and event pages using next_cursor, deduplicates overlapping items, and resets to fresh head on full refresh", async () => {
      const state = createTwoSourceBackend();
      state.records["src_alpha"] = {
        __head__: makeRecordsResponse({
          source_id: "src_alpha",
          records: [
            makeRecord({ record_key: "ann-01" }),
            makeRecord({ record_key: "ann-02" }),
          ],
          total_count: 4,
          next_cursor: "cur_r2",
        }),
        cur_r2: makeRecordsResponse({
          source_id: "src_alpha",
          records: [
            // Overlap with ann-02 to verify defensive deduplication by record_key
            makeRecord({ record_key: "ann-02" }),
            makeRecord({ record_key: "ann-03" }),
            makeRecord({ record_key: "ann-04" }),
          ],
          total_count: 4,
          next_cursor: null,
        }),
      };

      state.events["src_alpha"] = {
        __head__: makeEventsResponse({
          source_id: "src_alpha",
          events: [
            makeChangeEvent({ event_id: "evt_01" }),
            makeChangeEvent({ event_id: "evt_02" }),
          ],
          total_count: 4,
          next_cursor: "cur_e2",
        }),
        cur_e2: makeEventsResponse({
          source_id: "src_alpha",
          events: [
            // Overlap with evt_02 to verify defensive deduplication by event_id
            makeChangeEvent({ event_id: "evt_02" }),
            makeChangeEvent({ event_id: "evt_03" }),
            makeChangeEvent({ event_id: "evt_04" }),
          ],
          total_count: 4,
          next_cursor: null,
        }),
      };

      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      expect(result.current.records.map((r) => r.record_key)).toEqual([
        "ann-01",
        "ann-02",
      ]);
      expect(result.current.recordsNextCursor).toBe("cur_r2");
      expect(result.current.changeEvents.map((e) => e.event_id)).toEqual([
        "evt_01",
        "evt_02",
      ]);
      expect(result.current.eventsNextCursor).toBe("cur_e2");

      requests.length = 0;

      // Load page 2 of records
      await act(async () => {
        await result.current.loadMoreRecords();
        await flushMicrotasks();
      });

      expect(requests.map((r) => `${r.method} ${r.url}`)).toEqual([
        "GET /api/sources/src_alpha/records?status=all&limit=50&cursor=cur_r2",
      ]);
      expect(result.current.records.map((r) => r.record_key)).toEqual([
        "ann-01",
        "ann-02",
        "ann-03",
        "ann-04",
      ]);
      expect(result.current.recordsNextCursor).toBeNull();
      expect(result.current.isLoadingMoreRecords).toBe(false);

      // Calling again with null cursor is a no-op
      requests.length = 0;
      await act(async () => {
        await result.current.loadMoreRecords();
      });
      expect(requests).toHaveLength(0);

      // Load page 2 of change events
      await act(async () => {
        await result.current.loadMoreEvents();
        await flushMicrotasks();
      });

      expect(requests.map((r) => `${r.method} ${r.url}`)).toEqual([
        "GET /api/sources/src_alpha/change-events?limit=50&cursor=cur_e2",
      ]);
      expect(result.current.changeEvents.map((e) => e.event_id)).toEqual([
        "evt_01",
        "evt_02",
        "evt_03",
        "evt_04",
      ]);
      expect(result.current.eventsNextCursor).toBeNull();
      expect(result.current.isLoadingMoreEvents).toBe(false);

      // Full refresh resets both lists and cursors cleanly to fresh head
      await act(async () => {
        await result.current.refresh();
        await flushMicrotasks();
      });

      expect(result.current.records.map((r) => r.record_key)).toEqual([
        "ann-01",
        "ann-02",
      ]);
      expect(result.current.recordsNextCursor).toBe("cur_r2");
      expect(result.current.changeEvents.map((e) => e.event_id)).toEqual([
        "evt_01",
        "evt_02",
      ]);
      expect(result.current.eventsNextCursor).toBe("cur_e2");
    });

    it("aborts in-flight pagination on source switch or full refresh so stale page-2 data never contaminates new state", async () => {
      const state = createTwoSourceBackend();
      state.records["src_alpha"] = {
        __head__: makeRecordsResponse({
          source_id: "src_alpha",
          records: [makeRecord({ record_key: "ann-01" })],
          total_count: 2,
          next_cursor: "cur_slow",
        }),
      };

      const slowPageDeferred = createDeferred<Response>();
      let pageSignal: AbortSignal | undefined;

      const { fetchMock: baseFetch } = createRoutedFetch(state);
      const fetchMock = vi.fn<typeof fetch>(
        async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
          const url = getRequestUrl(input);
          if (url.includes("cursor=cur_slow")) {
            pageSignal = init?.signal ?? undefined;
            return slowPageDeferred.promise;
          }
          return baseFetch(input, init);
        },
      );
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      let loadMorePromise: Promise<void> | undefined;
      act(() => {
        loadMorePromise = result.current.loadMoreRecords();
      });

      expect(result.current.isLoadingMoreRecords).toBe(true);
      expect(pageSignal?.aborted).toBe(false);

      // Switch source while page 2 is still in flight
      await act(async () => {
        result.current.selectSource("src_beta");
        await flushMicrotasks();
      });

      expect(pageSignal?.aborted).toBe(true);
      expect(result.current.isLoadingMoreRecords).toBe(false);
      expect(result.current.records.map((r) => r.record_key)).toEqual(["beta-01"]);

      // Late resolution of aborted alpha page 2 must NOT contaminate beta
      await act(async () => {
        slowPageDeferred.resolve(
          makeJsonResponse(
            makeRecordsResponse({
              source_id: "src_alpha",
              records: [makeRecord({ record_key: "stale-alpha-page2" })],
              total_count: 2,
              next_cursor: null,
            }),
          ),
        );
        await loadMorePromise;
        await flushMicrotasks();
      });

      expect(result.current.records.map((r) => r.record_key)).toEqual(["beta-01"]);
    });

    it("preserves loaded records and cursor when loadMoreRecords fails so user can retry", async () => {
      const state = createTwoSourceBackend();
      state.records["src_alpha"] = {
        __head__: makeRecordsResponse({
          source_id: "src_alpha",
          records: [makeRecord({ record_key: "ann-01" })],
          total_count: 2,
          next_cursor: "cur_retry",
        }),
      };

      const { fetchMock: baseFetch } = createRoutedFetch(state);
      let failOnce = true;
      const fetchMock = vi.fn<typeof fetch>(
        async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
          const url = getRequestUrl(input);
          if (url.includes("cursor=cur_retry") && failOnce) {
            failOnce = false;
            return makeJsonResponse({ detail: "Temporary timeout" }, 504);
          }
          if (url.includes("cursor=cur_retry")) {
            return makeJsonResponse(
              makeRecordsResponse({
                source_id: "src_alpha",
                records: [makeRecord({ record_key: "ann-02" })],
                total_count: 2,
                next_cursor: null,
              }),
            );
          }
          return baseFetch(input, init);
        },
      );
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      await act(async () => {
        await result.current.loadMoreRecords();
        await flushMicrotasks();
      });

      expect(result.current.error).toBe("Temporary timeout");
      expect(result.current.records.map((r) => r.record_key)).toEqual(["ann-01"]);
      expect(result.current.recordsNextCursor).toBe("cur_retry");
      expect(result.current.isLoadingMoreRecords).toBe(false);

      // Retry succeeds cleanly
      await act(async () => {
        await result.current.loadMoreRecords();
        await flushMicrotasks();
      });

      expect(result.current.error).toBeNull();
      expect(result.current.records.map((r) => r.record_key)).toEqual([
        "ann-01",
        "ann-02",
      ]);
      expect(result.current.recordsNextCursor).toBeNull();
    });

    it("aborts in-flight loadMoreRecords and loadMoreEvents when a full refresh runs so late pages never append onto fresh head", async () => {
      const state = createTwoSourceBackend();
      state.records["src_alpha"] = {
        __head__: makeRecordsResponse({
          source_id: "src_alpha",
          records: [makeRecord({ record_key: "ann-01" })],
          total_count: 2,
          next_cursor: "cur_r_slow",
        }),
      };
      state.events["src_alpha"] = {
        __head__: makeEventsResponse({
          source_id: "src_alpha",
          events: [makeChangeEvent({ event_id: "evt_01" })],
          total_count: 2,
          next_cursor: "cur_e_slow",
        }),
      };

      const slowRecordsPage = createDeferred<Response>();
      const slowEventsPage = createDeferred<Response>();
      let recordsPageSignal: AbortSignal | undefined;
      let eventsPageSignal: AbortSignal | undefined;

      const { fetchMock: baseFetch } = createRoutedFetch(state);
      const fetchMock = vi.fn<typeof fetch>(
        async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
          const url = getRequestUrl(input);
          if (url.includes("cursor=cur_r_slow")) {
            recordsPageSignal = init?.signal ?? undefined;
            return slowRecordsPage.promise;
          }
          if (url.includes("cursor=cur_e_slow")) {
            eventsPageSignal = init?.signal ?? undefined;
            return slowEventsPage.promise;
          }
          return baseFetch(input, init);
        },
      );
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      let moreRecordsPromise: Promise<void> | undefined;
      let moreEventsPromise: Promise<void> | undefined;
      act(() => {
        moreRecordsPromise = result.current.loadMoreRecords();
        moreEventsPromise = result.current.loadMoreEvents();
      });

      expect(result.current.isLoadingMoreRecords).toBe(true);
      expect(result.current.isLoadingMoreEvents).toBe(true);

      // Backend updates head and full refresh runs while pagination is still in flight
      state.records["src_alpha"] = {
        __head__: makeRecordsResponse({
          source_id: "src_alpha",
          records: [makeRecord({ record_key: "fresh-head-1" })],
          total_count: 1,
          next_cursor: null,
        }),
      };
      state.events["src_alpha"] = {
        __head__: makeEventsResponse({
          source_id: "src_alpha",
          events: [makeChangeEvent({ event_id: "fresh-evt-1" })],
          total_count: 1,
          next_cursor: null,
        }),
      };

      await act(async () => {
        await result.current.refresh();
        await flushMicrotasks();
      });

      expect(recordsPageSignal?.aborted).toBe(true);
      expect(eventsPageSignal?.aborted).toBe(true);
      expect(result.current.isLoadingMoreRecords).toBe(false);
      expect(result.current.isLoadingMoreEvents).toBe(false);

      // Late resolution of stale pagination must NOT append onto the fresh head
      await act(async () => {
        slowRecordsPage.resolve(
          makeJsonResponse(
            makeRecordsResponse({
              source_id: "src_alpha",
              records: [makeRecord({ record_key: "stale-page2-rec" })],
              total_count: 2,
              next_cursor: null,
            }),
          ),
        );
        slowEventsPage.resolve(
          makeJsonResponse(
            makeEventsResponse({
              source_id: "src_alpha",
              events: [makeChangeEvent({ event_id: "stale-page2-evt" })],
              total_count: 2,
              next_cursor: null,
            }),
          ),
        );
        await moreRecordsPromise;
        await moreEventsPromise;
        await flushMicrotasks();
      });

      expect(result.current.records.map((r) => r.record_key)).toEqual([
        "fresh-head-1",
      ]);
      expect(result.current.changeEvents.map((e) => e.event_id)).toEqual([
        "fresh-evt-1",
      ]);
    });
  });

  describe("clean unmount and React StrictMode lifecycle", () => {
    it("aborts in-flight fetches, clears debounce timers, and closes SSE connection on unmount", async () => {
      vi.useFakeTimers();

      const state = createTwoSourceBackend();
      const observedSignals: AbortSignal[] = [];
      const pendingDetail = createDeferred<Response>();
      let detailCalls = 0;

      const { fetchMock: baseFetch } = createRoutedFetch(state);
      const fetchMock = vi.fn<typeof fetch>(
        async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
          if (init?.signal !== undefined && init.signal !== null) {
            observedSignals.push(init.signal);
          }
          const url = getRequestUrl(input);
          if (url === "/api/sources/src_alpha") {
            detailCalls += 1;
            if (detailCalls === 2) {
              return pendingDetail.promise;
            }
          }
          return baseFetch(input, init);
        },
      );
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const { result, unmount } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
          invalidationDebounceMs: 80,
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      const es = sseSources[0];
      act(() => {
        es?.emitOpen();
      });

      // Queue a pending debounce timer AND start an in-flight refresh
      act(() => {
        es?.emitSSE(makeFetchCompletedEvent("src_alpha", "run_u1", "u1"));
        void result.current.refresh();
      });

      const fetchCountBeforeUnmount = fetchMock.mock.calls.length;
      const inFlightSignal = observedSignals[observedSignals.length - 1];
      expect(inFlightSignal?.aborted).toBe(false);

      // Unmount cleans up everything immediately
      unmount();

      expect(es?.closed).toBe(true);
      expect(es?.listenerCount()).toBe(0);
      expect(inFlightSignal?.aborted).toBe(true);

      // Advancing timers far past debounce & heartbeat timeout triggers ZERO fetches & ZERO new EventSources
      await act(async () => {
        await vi.advanceTimersByTimeAsync(60_000);
        await flushMicrotasks();
      });

      expect(fetchMock.mock.calls.length).toBe(fetchCountBeforeUnmount);
      expect(sseSources).toHaveLength(1);
    });

    it("clears a standalone pending SSE debounce timer on unmount without firing any fetch", async () => {
      vi.useFakeTimers();

      const state = createTwoSourceBackend();
      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const { unmount } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
          invalidationDebounceMs: 80,
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });
      act(() => {
        sseSources[0]?.emitOpen();
      });
      requests.length = 0;

      // Queue debounced invalidation and immediately unmount BEFORE 80ms elapses
      act(() => {
        sseSources[0]?.emitSSE(makeFetchCompletedEvent("src_alpha", "run_u2", "u2"));
      });
      unmount();

      await act(async () => {
        await vi.advanceTimersByTimeAsync(1000);
        await flushMicrotasks();
      });

      expect(requests).toHaveLength(0);
      expect(sseSources[0]?.closed).toBe(true);
    });

    it("hydrates cleanly under React StrictMode double-mount with zero leaked SSE connections", async () => {
      const state = createTwoSourceBackend();
      const { fetchMock } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];

      const { result, unmount } = renderHook(
        () =>
          useSourceMonitor({
            eventSourceFactory: (url) => {
              const es = new MockEventSource(url);
              sseSources.push(es);
              return es;
            },
          }),
        { reactStrictMode: true },
      );

      await act(async () => {
        await flushMicrotasks();
      });

      // StrictMode creates 2 EventSources; first must be closed, second active
      expect(sseSources).toHaveLength(2);
      expect(sseSources[0]?.closed).toBe(true);
      expect(sseSources[1]?.closed).toBe(false);

      expect(result.current.isInitialLoading).toBe(false);
      expect(result.current.selectedSourceId).toBe("src_alpha");
      expect(result.current.records.map((r) => r.record_key)).toEqual([
        "ann-01",
        "ann-02",
      ]);

      unmount();
      expect(sseSources[1]?.closed).toBe(true);
    });
  });

  describe("M2c explore, probation, SSE invalidation, and stale-cursor reset", () => {
    function makeExploreSession(
      overrides: Partial<ExploreSessionDTO> = {},
    ): ExploreSessionDTO {
      return {
        session_id: "exp_01",
        source_id: "src_explore",
        state: "running",
        goal: "Bursları izle",
        feedback_note: null,
        confirm_schema_reset: false,
        snapshot_bundle_id: null,
        candidate_spec: null,
        preview_records: [],
        preview_record_count: 0,
        explorer_model: null,
        turns_used: 1,
        total_tokens: 450,
        failure_reason: null,
        started_at: "2026-12-10T09:00:00Z",
        finished_at: null,
        updated_at: "2026-12-10T09:00:05Z",
        ...overrides,
      };
    }

    function makeProbationVerification(
      overrides: Partial<ProbationVerificationDTO> = {},
    ): ProbationVerificationDTO {
      return {
        verification_id: "pv_01",
        source_id: "src_prob",
        spec_version: 1,
        run_id: "run_p1",
        bundle_id: "bnd_p1",
        record_set_fingerprint: "fp_1",
        outcome: "verified",
        overlap_score: 1.0,
        grounded_canary_count: 5,
        canary_model: "openrouter/canary",
        used_distinct_model: true,
        llm_calls: 1,
        total_tokens: 800,
        diff_table: [],
        detail: "",
        created_at: "2026-12-10T09:10:00Z",
        ...overrides,
      };
    }

    function makeProbationStatus(
      overrides: Partial<ProbationStatusResponse> = {},
    ): ProbationStatusResponse {
      return {
        source_id: "src_prob",
        active_spec_version: 1,
        graduation_state: "probation",
        probation_verified_runs: 1,
        probation_required_runs: 2,
        verifications: [makeProbationVerification()],
        latest_failure: null,
        ...overrides,
      };
    }

    it("hydrates exploreSession (ignoring 404) and probation sidecars cleanly on bundle fetch & source switch", async () => {
      const exploringSummary = makeSourceSummary({
        source_id: "src_explore",
        name: "Exploring Source",
        active_spec_version: null,
        extractor_kind: null,
        graduation_state: "exploring",
        latest_explore_state: "awaiting_approval",
        active_record_count: 0,
        baseline_established: false,
        last_run_at: null,
        last_healthy_at: null,
        last_run_status: null,
      });
      const probationSummary = makeSourceSummary({
        source_id: "src_prob",
        name: "Probation Source",
        active_spec_version: 1,
        extractor_kind: "code",
        graduation_state: "probation",
        probation_verified_runs: 1,
        probation_required_runs: 2,
        latest_explore_state: null,
      });
      const noSessionExploringSummary = makeSourceSummary({
        source_id: "src_no_session",
        name: "Exploring Without Session",
        active_spec_version: null,
        extractor_kind: null,
        graduation_state: "exploring",
        latest_explore_state: null,
        active_record_count: 0,
        baseline_established: false,
        last_run_at: null,
        last_healthy_at: null,
        last_run_status: null,
      });

      const session = makeExploreSession({
        source_id: "src_explore",
        state: "awaiting_approval",
        preview_record_count: 4,
      });
      const probStatus = makeProbationStatus({ source_id: "src_prob" });

      const state: MockBackendState = {
        sources: [exploringSummary, probationSummary, noSessionExploringSummary],
        details: {
          src_explore: makeSourceDetail({
            ...exploringSummary,
            record_schema: null,
            record_key: [],
            schema_locked: false,
          }),
          src_prob: makeSourceDetail(probationSummary),
          src_no_session: makeSourceDetail({
            ...noSessionExploringSummary,
            record_schema: null,
            record_key: [],
            schema_locked: false,
          }),
        },
        records: {
          src_explore: {
            __head__: makeRecordsResponse({ source_id: "src_explore", records: [], total_count: 0 }),
          },
          src_prob: { __head__: makeRecordsResponse({ source_id: "src_prob" }) },
          src_no_session: {
            __head__: makeRecordsResponse({ source_id: "src_no_session", records: [], total_count: 0 }),
          },
        },
        events: {
          src_explore: {
            __head__: makeEventsResponse({ source_id: "src_explore", events: [], total_count: 0 }),
          },
          src_prob: { __head__: makeEventsResponse({ source_id: "src_prob" }) },
          src_no_session: {
            __head__: makeEventsResponse({ source_id: "src_no_session", events: [], total_count: 0 }),
          },
        },
        exploreSessions: {
          src_explore: session,
          src_no_session: null, // yields 404 -> cleanly null
        },
        probation: {
          src_prob: probStatus,
        },
      };

      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({ eventSourceFactory: (url) => new MockEventSource(url) }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      expect(result.current.selectedSourceId).toBe("src_explore");
      expect(result.current.exploreSession).toEqual(session);
      expect(result.current.probation).toBeNull();
      expect(result.current.error).toBeNull();

      // Switch to probation source -> clears exploreSession and hydrates probation
      await act(async () => {
        result.current.selectSource("src_prob");
        await flushMicrotasks();
      });
      expect(result.current.exploreSession).toBeNull();
      expect(result.current.probation).toEqual(probStatus);
      expect(result.current.error).toBeNull();

      // Switch to exploring source with latest_explore_state=null -> skips noisy 404 /explore-session GET
      await act(async () => {
        result.current.selectSource("src_no_session");
        await flushMicrotasks();
      });
      expect(result.current.exploreSession).toBeNull();
      expect(result.current.probation).toBeNull();
      expect(result.current.error).toBeNull();
      expect(
        requests.some(
          (r) =>
            r.method === "GET" &&
            r.url === "/api/sources/src_no_session/explore-session",
        ),
      ).toBe(false);
    });

    it("debounces explore.updated(running) and flushes immediately on awaiting_approval and graduation.changed", async () => {
      vi.useFakeTimers();

      const exploringSummary = makeSourceSummary({
        source_id: "src_explore",
        active_spec_version: null,
        extractor_kind: null,
        graduation_state: "exploring",
        latest_explore_state: "running",
      });
      const state: MockBackendState = {
        sources: [exploringSummary],
        details: {
          src_explore: makeSourceDetail({
            ...exploringSummary,
            record_schema: null,
            record_key: [],
            schema_locked: false,
          }),
        },
        records: {
          src_explore: {
            __head__: makeRecordsResponse({ source_id: "src_explore", records: [], total_count: 0 }),
          },
        },
        events: {
          src_explore: {
            __head__: makeEventsResponse({ source_id: "src_explore", events: [], total_count: 0 }),
          },
        },
        exploreSessions: {
          src_explore: makeExploreSession({
            source_id: "src_explore",
            state: "running",
            turns_used: 1,
            total_tokens: 400,
          }),
        },
      };

      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
          invalidationDebounceMs: 80,
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });
      act(() => {
        sseSources[0]?.emitOpen();
      });
      requests.length = 0;

      // explore.updated(running) is debounced
      act(() => {
        sseSources[0]?.emitSSE({
          v: 1,
          event_id: "01JFA000000000000000000901",
          ts: "2026-12-10T09:00:05Z",
          radar_id: null,
          source_id: "src_explore",
          run_id: null,
          type: "explore.updated",
          payload: {
            session_id: "exp_01",
            state: "running",
            turns_used: 2,
            total_tokens: 1100,
            preview_record_count: 0,
            failure_reason: null,
          },
        });
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(40);
      });
      expect(requests).toHaveLength(0);

      // explore.updated(awaiting_approval) flushes immediately without waiting for debounce
      state.exploreSessions!["src_explore"] = makeExploreSession({
        source_id: "src_explore",
        state: "awaiting_approval",
        turns_used: 3,
        total_tokens: 2200,
        preview_record_count: 6,
      });
      state.sources[0] = makeSourceSummary({
        ...exploringSummary,
        latest_explore_state: "awaiting_approval",
      });
      state.details["src_explore"] = makeSourceDetail({
        ...state.sources[0],
        record_schema: null,
        record_key: [],
        schema_locked: false,
      });

      await act(async () => {
        sseSources[0]?.emitSSE({
          v: 1,
          event_id: "01JFA000000000000000000902",
          ts: "2026-12-10T09:00:08Z",
          radar_id: null,
          source_id: "src_explore",
          run_id: null,
          type: "explore.updated",
          payload: {
            session_id: "exp_01",
            state: "awaiting_approval",
            turns_used: 3,
            total_tokens: 2200,
            preview_record_count: 6,
            failure_reason: null,
          },
        });
        await flushMicrotasks();
      });

      expect(requests.length).toBeGreaterThanOrEqual(4);
      expect(result.current.exploreSession?.state).toBe("awaiting_approval");
      expect(result.current.exploreSession?.preview_record_count).toBe(6);

      // graduation.changed flushes immediately
      requests.length = 0;
      const scriptedSummary = makeSourceSummary({
        source_id: "src_explore",
        active_spec_version: 1,
        extractor_kind: "code",
        graduation_state: "scripted",
        probation_verified_runs: 2,
        probation_required_runs: 2,
        latest_explore_state: "approved",
      });
      state.sources[0] = scriptedSummary;
      state.details["src_explore"] = makeSourceDetail(scriptedSummary);

      await act(async () => {
        sseSources[0]?.emitSSE({
          v: 1,
          event_id: "01JFA000000000000000000903",
          ts: "2026-12-10T09:05:00Z",
          radar_id: null,
          source_id: "src_explore",
          run_id: "run_grad",
          type: "graduation.changed",
          payload: {
            previous_state: "probation",
            new_state: "scripted",
            probation_verified_runs: 2,
            probation_required_runs: 2,
            reason: "verified",
          },
        });
        await flushMicrotasks();
      });

      expect(requests.length).toBeGreaterThanOrEqual(4);
      expect(result.current.detail?.graduation_state).toBe("scripted");
      expect(result.current.detail?.extractor_kind).toBe("code");
    });

    it("resets stale 400/422 pagination cursors cleanly to page 1 with zero user-facing error in loadMoreRecords and loadMoreEvents", async () => {
      const state = createTwoSourceBackend();
      state.records["src_alpha"] = {
        __head__: makeRecordsResponse({
          source_id: "src_alpha",
          records: [makeRecord({ record_key: "ann-stale-1" })],
          total_count: 2,
          next_cursor: "legacy_v1_rec_cursor",
        }),
      };
      state.events["src_alpha"] = {
        __head__: makeEventsResponse({
          source_id: "src_alpha",
          events: [makeChangeEvent({ event_id: "evt-stale-1" })],
          total_count: 2,
          next_cursor: "legacy_v1_evt_cursor",
        }),
      };

      let recHeadCalls = 0;
      let evtHeadCalls = 0;
      const { fetchMock: baseFetch } = createRoutedFetch(state);
      const fetchMock = vi.fn<typeof fetch>(
        async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
          const url = getRequestUrl(input);
          if (url.includes("cursor=legacy_v1_rec_cursor")) {
            return makeJsonResponse({ detail: "Invalid pagination cursor" }, 422);
          }
          if (url.includes("cursor=legacy_v1_evt_cursor")) {
            return makeJsonResponse({ detail: "Bad cursor version" }, 400);
          }
          if (
            url.startsWith("/api/sources/src_alpha/records") &&
            !url.includes("cursor=")
          ) {
            recHeadCalls += 1;
            if (recHeadCalls >= 2) {
              return makeJsonResponse(
                makeRecordsResponse({
                  source_id: "src_alpha",
                  records: [makeRecord({ record_key: "ann-v2-head" })],
                  total_count: 2,
                  next_cursor: "v2_rec_cursor",
                }),
              );
            }
          }
          if (
            url.startsWith("/api/sources/src_alpha/change-events") &&
            !url.includes("cursor=")
          ) {
            evtHeadCalls += 1;
            if (evtHeadCalls >= 2) {
              return makeJsonResponse(
                makeEventsResponse({
                  source_id: "src_alpha",
                  events: [makeChangeEvent({ event_id: "evt-v2-head" })],
                  total_count: 2,
                  next_cursor: "v2_evt_cursor",
                }),
              );
            }
          }
          return baseFetch(input, init);
        },
      );
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({ eventSourceFactory: (url) => new MockEventSource(url) }),
      );

      await act(async () => {
        await flushMicrotasks();
      });
      expect(result.current.records.map((r) => r.record_key)).toEqual(["ann-stale-1"]);
      expect(result.current.changeEvents.map((e) => e.event_id)).toEqual(["evt-stale-1"]);

      await act(async () => {
        await result.current.loadMoreRecords();
        await flushMicrotasks();
      });
      expect(result.current.error).toBeNull();
      expect(result.current.isLoadingMoreRecords).toBe(false);
      expect(result.current.records.map((r) => r.record_key)).toEqual(["ann-v2-head"]);
      expect(result.current.recordsNextCursor).toBe("v2_rec_cursor");

      await act(async () => {
        await result.current.loadMoreEvents();
        await flushMicrotasks();
      });
      expect(result.current.error).toBeNull();
      expect(result.current.isLoadingMoreEvents).toBe(false);
      expect(result.current.changeEvents.map((e) => e.event_id)).toEqual(["evt-v2-head"]);
      expect(result.current.eventsNextCursor).toBe("v2_evt_cursor");
    });

    it("startExplore re-throws ApiError on sync 4xx/503 (D3) and selects + seeds + hydrates on 202", async () => {
      const state = createTwoSourceBackend();
      const newSummary = makeSourceSummary({
        source_id: "src_created",
        name: "Created Source",
        seed_url: "https://example.edu.tr/grants",
        active_spec_version: null,
        extractor_kind: null,
        graduation_state: "exploring",
        latest_explore_state: "running",
        active_record_count: 0,
        baseline_established: false,
        last_run_at: null,
        last_healthy_at: null,
        last_run_status: null,
      });
      const newSession = makeExploreSession({
        session_id: "exp_created",
        source_id: "src_created",
        state: "running",
      });

      let attempt = 0;
      state.startExploreHandler = () => {
        attempt += 1;
        if (attempt === 1) {
          return makeJsonResponse({ detail: "No LLM provider configured" }, 503);
        }
        state.sources = [...state.sources, newSummary];
        state.details["src_created"] = makeSourceDetail({
          ...newSummary,
          record_schema: null,
          record_key: [],
          schema_locked: false,
        });
        state.records["src_created"] = {
          __head__: makeRecordsResponse({
            source_id: "src_created",
            records: [],
            total_count: 0,
          }),
        };
        state.events["src_created"] = {
          __head__: makeEventsResponse({
            source_id: "src_created",
            events: [],
            total_count: 0,
          }),
        };
        state.exploreSessions = { src_created: newSession };
        const res: ExploreStartResponse = {
          source: newSummary,
          session: newSession,
        };
        return makeJsonResponse(res, 202);
      };

      const { fetchMock } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({ eventSourceFactory: (url) => new MockEventSource(url) }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      // Attempt 1: sync 503 re-throws ApiError without setting global workspace error
      let caught: unknown;
      await act(async () => {
        try {
          await result.current.startExplore({
            name: "Created Source",
            seed_url: "https://example.edu.tr/grants",
            goal: "Burslar",
          });
        } catch (err: unknown) {
          caught = err;
        }
      });
      expect(caught).toBeInstanceOf(ApiError);
      expect((caught as ApiError).status).toBe(503);
      expect(result.current.error).toBeNull();
      expect(result.current.selectedSourceId).toBe("src_alpha");
      expect(result.current.isMutatingExplore).toBe(false);

      // Attempt 2: 202 selects new source, seeds exploreSession, updates sources, and hydrates
      let started: ExploreStartResponse | undefined;
      await act(async () => {
        started = await result.current.startExplore({
          name: "Created Source",
          seed_url: "https://example.edu.tr/grants",
          goal: "Burslar",
        });
        await flushMicrotasks();
      });
      expect(started?.source.source_id).toBe("src_created");
      expect(result.current.selectedSourceId).toBe("src_created");
      expect(result.current.exploreSession?.session_id).toBe("exp_created");
      expect(result.current.sources.some((s) => s.source_id === "src_created")).toBe(true);
      expect(result.current.detail?.source_id).toBe("src_created");
      expect(result.current.isMutatingExplore).toBe(false);
    });

    it("supports approveSession, rejectSession, reExplore, and deleteSource with clean fallback to next source or null", async () => {
      const unapprovedSummary = makeSourceSummary({
        source_id: "src_unapproved",
        name: "Unapproved",
        active_spec_version: null,
        extractor_kind: null,
        graduation_state: "exploring",
        latest_explore_state: "awaiting_approval",
        active_record_count: 0,
        baseline_established: false,
        last_run_at: null,
        last_healthy_at: null,
        last_run_status: null,
      });
      const keepSummary = makeSourceSummary({
        source_id: "src_keep",
        name: "Keep Source",
      });
      const state: MockBackendState = {
        sources: [unapprovedSummary, keepSummary],
        details: {
          src_unapproved: makeSourceDetail({
            ...unapprovedSummary,
            record_schema: null,
            record_key: [],
            schema_locked: false,
          }),
          src_keep: makeSourceDetail(keepSummary),
        },
        records: {
          src_unapproved: {
            __head__: makeRecordsResponse({
              source_id: "src_unapproved",
              records: [],
              total_count: 0,
            }),
          },
          src_keep: { __head__: makeRecordsResponse({ source_id: "src_keep" }) },
        },
        events: {
          src_unapproved: {
            __head__: makeEventsResponse({
              source_id: "src_unapproved",
              events: [],
              total_count: 0,
            }),
          },
          src_keep: { __head__: makeEventsResponse({ source_id: "src_keep" }) },
        },
        exploreSessions: {
          src_unapproved: makeExploreSession({
            session_id: "exp_1",
            source_id: "src_unapproved",
            state: "awaiting_approval",
          }),
        },
        probation: {},
      };

      state.rejectHandler = (_sessionId) => {
        const rejected = makeExploreSession({
          session_id: "exp_1",
          source_id: "src_unapproved",
          state: "rejected",
        });
        const next = makeExploreSession({
          session_id: "exp_2",
          source_id: "src_unapproved",
          state: "running",
        });
        state.exploreSessions!["src_unapproved"] = next;
        const body: ExploreRejectResponse = {
          rejected_session: rejected,
          next_session: next,
        };
        return makeJsonResponse(body);
      };

      state.approveHandler = () => {
        const approvedSummary = makeSourceSummary({
          ...unapprovedSummary,
          active_spec_version: 1,
          extractor_kind: "code",
          graduation_state: "probation",
          probation_verified_runs: 0,
          probation_required_runs: 2,
          latest_explore_state: "approved",
        });
        const approvedDetail = makeSourceDetail({
          ...approvedSummary,
          schema_locked: true,
        });
        const approvedSession = makeExploreSession({
          session_id: "exp_2",
          source_id: "src_unapproved",
          state: "approved",
        });
        state.sources[0] = approvedSummary;
        state.details["src_unapproved"] = approvedDetail;
        state.exploreSessions!["src_unapproved"] = approvedSession;
        state.probation!["src_unapproved"] = makeProbationStatus({
          source_id: "src_unapproved",
          probation_verified_runs: 0,
          verifications: [],
        });
        const body: ExploreApproveResponse = {
          source: approvedDetail,
          session: approvedSession,
        };
        return makeJsonResponse(body);
      };

      state.reExploreHandler = (sourceId) => {
        const next = makeExploreSession({
          session_id: "exp_3",
          source_id: sourceId,
          state: "running",
        });
        state.exploreSessions![sourceId] = next;
        const currentDetail = state.details[sourceId];
        if (currentDetail !== undefined) {
          state.details[sourceId] = {
            ...currentDetail,
            graduation_state: "exploring",
            latest_explore_state: "running",
          };
        }
        state.sources = state.sources.map((s) =>
          s.source_id === sourceId
            ? {
                ...s,
                graduation_state: "exploring",
                latest_explore_state: "running",
              }
            : s,
        );
        return makeJsonResponse(next, 202);
      };

      state.deleteHandler = (sourceId) => {
        state.sources = state.sources.filter((s) => s.source_id !== sourceId);
        delete state.details[sourceId];
        delete state.records[sourceId];
        delete state.events[sourceId];
        delete state.exploreSessions![sourceId];
        return new Response(null, { status: 204 });
      };

      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({ eventSourceFactory: (url) => new MockEventSource(url) }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      // Reject with retry
      await act(async () => {
        await result.current.rejectSession("exp_1", {
          retry: true,
          feedback_note: "Alanları düzelt",
        });
        await flushMicrotasks();
      });
      expect(result.current.exploreSession?.session_id).toBe("exp_2");
      expect(result.current.exploreSession?.state).toBe("running");

      // Approve -> transitions to probation and hydrates probation
      await act(async () => {
        await result.current.approveSession("exp_2");
        await flushMicrotasks();
      });
      expect(result.current.detail?.graduation_state).toBe("probation");
      expect(result.current.probation?.probation_verified_runs).toBe(0);

      // Re-explore
      await act(async () => {
        await result.current.reExplore("src_unapproved", {
          confirm_schema_reset: false,
          feedback_note: "Yeniden tara",
        });
        await flushMicrotasks();
      });
      expect(result.current.exploreSession?.session_id).toBe("exp_3");

      // Delete selected source -> falls back to src_keep cleanly with zero 404 detail calls
      requests.length = 0;
      await act(async () => {
        await result.current.deleteSource("src_unapproved");
        await flushMicrotasks();
      });
      expect(result.current.selectedSourceId).toBe("src_keep");
      expect(result.current.detail?.source_id).toBe("src_keep");
      expect(result.current.error).toBeNull();
      expect(
        requests.some(
          (r) => r.method === "GET" && r.url.includes("src_unapproved"),
        ),
      ).toBe(false);

      // Delete last remaining source -> falls back cleanly to null
      await act(async () => {
        await result.current.deleteSource("src_keep");
        await flushMicrotasks();
      });
      expect(result.current.sources).toEqual([]);
      expect(result.current.selectedSourceId).toBeNull();
      expect(result.current.detail).toBeNull();
      expect(result.current.exploreSession).toBeNull();
      expect(result.current.probation).toBeNull();
      expect(result.current.error).toBeNull();
    });

    it("hydrates both exploreSession and probation on Canary-failure return (exploring + latest_probation_failure) and refreshes sidebar-only on non-selected graduation.changed", async () => {
      const failure = makeProbationVerification({
        verification_id: "pv_fail_1",
        source_id: "src_canary_fail",
        outcome: "failed",
        overlap_score: 0.2,
        diff_table: [
          {
            key: "SCH-1",
            field: "stipend",
            canary_value: 2500,
            extractor_value: 1500,
            status: "mismatch",
          },
        ],
        detail: "Canary mismatch",
      });
      const canaryFailSummary = makeSourceSummary({
        source_id: "src_canary_fail",
        name: "Canary Failed Source",
        active_spec_version: 1,
        extractor_kind: "code",
        graduation_state: "exploring",
        probation_verified_runs: 0,
        probation_required_runs: 2,
        latest_explore_state: "approved",
      });
      const otherSummary = makeSourceSummary({
        source_id: "src_other",
        name: "Other Probation Source",
        extractor_kind: "code",
        graduation_state: "probation",
        probation_verified_runs: 1,
        probation_required_runs: 2,
      });

      const session = makeExploreSession({
        session_id: "exp_prev",
        source_id: "src_canary_fail",
        state: "approved",
      });
      const probStatus = makeProbationStatus({
        source_id: "src_canary_fail",
        graduation_state: "exploring",
        probation_verified_runs: 0,
        verifications: [failure],
        latest_failure: failure,
      });

      const state: MockBackendState = {
        sources: [canaryFailSummary, otherSummary],
        details: {
          src_canary_fail: makeSourceDetail({
            ...canaryFailSummary,
            schema_locked: true,
            latest_probation_failure: failure,
          }),
          src_other: makeSourceDetail(otherSummary),
        },
        records: {
          src_canary_fail: {
            __head__: makeRecordsResponse({ source_id: "src_canary_fail" }),
          },
          src_other: {
            __head__: makeRecordsResponse({ source_id: "src_other" }),
          },
        },
        events: {
          src_canary_fail: {
            __head__: makeEventsResponse({ source_id: "src_canary_fail" }),
          },
          src_other: {
            __head__: makeEventsResponse({ source_id: "src_other" }),
          },
        },
        exploreSessions: {
          src_canary_fail: session,
        },
        probation: {
          src_canary_fail: probStatus,
        },
      };

      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      expect(result.current.selectedSourceId).toBe("src_canary_fail");
      expect(result.current.exploreSession).toEqual(session);
      expect(result.current.probation).toEqual(probStatus);
      expect(result.current.detail?.latest_probation_failure).toEqual(failure);

      // Non-selected source graduation.changed refreshes ONLY GET /api/sources
      act(() => {
        sseSources[0]?.emitOpen();
      });
      requests.length = 0;
      state.sources[1] = makeSourceSummary({
        ...otherSummary,
        graduation_state: "scripted",
        probation_verified_runs: 2,
      });

      await act(async () => {
        sseSources[0]?.emitSSE({
          v: 1,
          event_id: "01JFA000000000000000000910",
          ts: "2026-12-10T09:30:00Z",
          radar_id: null,
          source_id: "src_other",
          run_id: "run_other",
          type: "graduation.changed",
          payload: {
            previous_state: "probation",
            new_state: "scripted",
            probation_verified_runs: 2,
            probation_required_runs: 2,
            reason: "verified",
          },
        });
        await flushMicrotasks();
      });

      expect(requests.map((r) => `${r.method} ${r.url}`)).toEqual([
        "GET /api/sources",
      ]);
      expect(
        result.current.sources.find((s) => s.source_id === "src_other")
          ?.graduation_state,
      ).toBe("scripted");
    });

    it("preserves 409 Conflict error message after refreshAll settles in approveSession, rejectSession, and reExplore", async () => {
      const exploringSummary = makeSourceSummary({
        source_id: "src_conflict",
        name: "Conflict Source",
        active_spec_version: null,
        extractor_kind: null,
        graduation_state: "exploring",
        latest_explore_state: "awaiting_approval",
      });
      const state: MockBackendState = {
        sources: [exploringSummary],
        details: {
          src_conflict: makeSourceDetail({
            ...exploringSummary,
            record_schema: null,
            record_key: [],
            schema_locked: false,
          }),
        },
        records: {
          src_conflict: {
            __head__: makeRecordsResponse({
              source_id: "src_conflict",
              records: [],
              total_count: 0,
            }),
          },
        },
        events: {
          src_conflict: {
            __head__: makeEventsResponse({
              source_id: "src_conflict",
              events: [],
              total_count: 0,
            }),
          },
        },
        exploreSessions: {
          src_conflict: makeExploreSession({
            session_id: "exp_c1",
            source_id: "src_conflict",
            state: "awaiting_approval",
          }),
        },
        approveHandler: () =>
          makeJsonResponse({ detail: "Session already approved" }, 409),
        rejectHandler: () =>
          makeJsonResponse({ detail: "Another explore session is running" }, 409),
        reExploreHandler: () =>
          makeJsonResponse({ detail: "Source is currently busy" }, 409),
      };

      const { fetchMock } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({ eventSourceFactory: (url) => new MockEventSource(url) }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      await act(async () => {
        const res = await result.current.approveSession("exp_c1");
        expect(res).toBeNull();
        await flushMicrotasks();
      });
      expect(result.current.error).toBe("Session already approved");

      await act(async () => {
        const res = await result.current.rejectSession("exp_c1", { retry: true });
        expect(res).toBeNull();
        await flushMicrotasks();
      });
      expect(result.current.error).toBe("Another explore session is running");

      await act(async () => {
        const res = await result.current.reExplore("src_conflict", {
          confirm_schema_reset: false,
        });
        expect(res).toBeNull();
        await flushMicrotasks();
      });
      expect(result.current.error).toBe("Source is currently busy");

      // A normal manual refresh clears the preserved conflict error cleanly
      await act(async () => {
        await result.current.refresh();
        await flushMicrotasks();
      });
      expect(result.current.error).toBeNull();
    });

    it("guards against concurrent double-click mutations and isolates mid-mutation source switch without overwriting the new source", async () => {
      const exploringSummary = makeSourceSummary({
        source_id: "src_exp",
        name: "Exploring",
        active_spec_version: null,
        extractor_kind: null,
        graduation_state: "exploring",
        latest_explore_state: "awaiting_approval",
      });
      const keepSummary = makeSourceSummary({
        source_id: "src_keep",
        name: "Keep Source",
        extractor_kind: "code",
        graduation_state: "scripted",
        latest_explore_state: "approved",
      });

      const approveDeferred = createDeferred<Response>();
      let approveCalls = 0;
      const reExploreDeferred = createDeferred<Response>();
      let reExploreCalls = 0;

      const state: MockBackendState = {
        sources: [exploringSummary, keepSummary],
        details: {
          src_exp: makeSourceDetail({
            ...exploringSummary,
            record_schema: null,
            record_key: [],
            schema_locked: false,
          }),
          src_keep: makeSourceDetail(keepSummary),
        },
        records: {
          src_exp: {
            __head__: makeRecordsResponse({
              source_id: "src_exp",
              records: [],
              total_count: 0,
            }),
          },
          src_keep: {
            __head__: makeRecordsResponse({
              source_id: "src_keep",
              records: [makeRecord({ record_key: "keep-01" })],
              total_count: 1,
            }),
          },
        },
        events: {
          src_exp: {
            __head__: makeEventsResponse({
              source_id: "src_exp",
              events: [],
              total_count: 0,
            }),
          },
          src_keep: {
            __head__: makeEventsResponse({
              source_id: "src_keep",
              events: [],
              total_count: 0,
            }),
          },
        },
        exploreSessions: {
          src_exp: makeExploreSession({
            session_id: "exp_race",
            source_id: "src_exp",
            state: "awaiting_approval",
          }),
        },
        approveHandler: () => {
          approveCalls += 1;
          return approveDeferred.promise;
        },
        reExploreHandler: () => {
          reExploreCalls += 1;
          return reExploreDeferred.promise;
        },
      };

      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({ eventSourceFactory: (url) => new MockEventSource(url) }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      // Rapid double-click on approveSession sends ONLY 1 network request
      let firstApprove: Promise<ExploreApproveResponse | null> | undefined;
      let secondApprove: Promise<ExploreApproveResponse | null> | undefined;
      act(() => {
        firstApprove = result.current.approveSession("exp_race");
        secondApprove = result.current.approveSession("exp_race");
      });
      expect(approveCalls).toBe(1);
      expect(result.current.isMutatingExplore).toBe(true);
      await expect(secondApprove).resolves.toBeNull();

      // Switch away to src_keep BEFORE approve resolves
      await act(async () => {
        result.current.selectSource("src_keep");
        await flushMicrotasks();
      });
      expect(result.current.selectedSourceId).toBe("src_keep");
      expect(result.current.detail?.source_id).toBe("src_keep");
      // Graduated scripted code source with latest_explore_state="approved" makes ZERO /explore-session GETs
      expect(
        requests.some(
          (r) =>
            r.method === "GET" &&
            r.url === "/api/sources/src_keep/explore-session",
        ),
      ).toBe(false);

      requests.length = 0;

      // Approve for src_exp fails with 409 after user already switched to src_keep
      await act(async () => {
        approveDeferred.resolve(
          makeJsonResponse({ detail: "Conflict on src_exp" }, 409),
        );
        await firstApprove;
        await flushMicrotasks();
      });

      // Must NOT clobber src_keep's error or detail; refreshes sidebar sources only
      expect(result.current.selectedSourceId).toBe("src_keep");
      expect(result.current.detail?.source_id).toBe("src_keep");
      expect(result.current.error).toBeNull();
      expect(result.current.isMutatingExplore).toBe(false);
      expect(requests.map((r) => `${r.method} ${r.url}`)).toEqual([
        "GET /api/sources",
      ]);

      // Mid-mutation source switch on successful reExplore also refreshes sources-only
      requests.length = 0;
      let reExplorePromise: Promise<ExploreSessionDTO | null> | undefined;
      act(() => {
        reExplorePromise = result.current.reExplore("src_exp", {
          confirm_schema_reset: false,
        });
        // Concurrent second reExplore is ignored
        void result.current.reExplore("src_exp", {
          confirm_schema_reset: false,
        });
      });
      expect(reExploreCalls).toBe(1);

      await act(async () => {
        reExploreDeferred.resolve(
          makeJsonResponse(
            makeExploreSession({
              session_id: "exp_re2",
              source_id: "src_exp",
              state: "running",
            }),
            202,
          ),
        );
        await reExplorePromise;
        await flushMicrotasks();
      });

      expect(result.current.selectedSourceId).toBe("src_keep");
      expect(result.current.detail?.source_id).toBe("src_keep");
      expect(result.current.exploreSession).toBeNull();
      expect(requests.map((r) => `${r.method} ${r.url}`)).toEqual([
        "POST /api/sources/src_exp/re-explore",
        "GET /api/sources",
      ]);
    });

    it("clears stale source data immediately on deleted-source fallback when fallback load fails, handles probation 404 -> null, and avoids empty-preview flash on explore.updated(awaiting_approval)", async () => {
      const exploringSummary = makeSourceSummary({
        source_id: "src_gone",
        name: "Soon Gone",
        active_spec_version: null,
        extractor_kind: null,
        graduation_state: "exploring",
        latest_explore_state: "running",
      });
      const brokenFallbackSummary = makeSourceSummary({
        source_id: "src_broken",
        name: "Broken Fallback",
        graduation_state: "probation",
        probation_verified_runs: 0,
        probation_required_runs: 2,
      });

      const state: MockBackendState = {
        sources: [exploringSummary, brokenFallbackSummary],
        details: {
          src_gone: makeSourceDetail({
            ...exploringSummary,
            record_schema: null,
            record_key: [],
            schema_locked: false,
          }),
          // Intentionally omit src_broken detail so fallback fetch returns 404
        },
        records: {
          src_gone: {
            __head__: makeRecordsResponse({
              source_id: "src_gone",
              records: [makeRecord({ record_key: "stale-rec-1" })],
              total_count: 1,
            }),
          },
        },
        events: {
          src_gone: {
            __head__: makeEventsResponse({
              source_id: "src_gone",
              events: [],
              total_count: 0,
            }),
          },
        },
        exploreSessions: {
          src_gone: makeExploreSession({
            session_id: "exp_flash",
            source_id: "src_gone",
            state: "running",
            candidate_spec: null,
            turns_used: 1,
            total_tokens: 300,
          }),
        },
        probation: {},
      };

      const { fetchMock: baseFetch } = createRoutedFetch(state);
      const pendingRefreshDetail = createDeferred<Response>();
      let holdNextGoneDetail = false;
      const fetchMock = vi.fn<typeof fetch>(
        async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
          const url = getRequestUrl(input);
          if (holdNextGoneDetail && url === "/api/sources/src_gone") {
            holdNextGoneDetail = false;
            return pendingRefreshDetail.promise;
          }
          return baseFetch(input, init);
        },
      );
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });
      act(() => {
        sseSources[0]?.emitOpen();
      });

      expect(result.current.exploreSession?.state).toBe("running");

      // Hold the immediate refresh so we can observe the optimistic patch before REST completes
      holdNextGoneDetail = true;
      act(() => {
        sseSources[0]?.emitSSE({
          v: 1,
          event_id: "01JFA000000000000000000920",
          ts: "2026-12-10T09:40:00Z",
          radar_id: null,
          source_id: "src_gone",
          run_id: null,
          type: "explore.updated",
          payload: {
            session_id: "exp_flash",
            state: "awaiting_approval",
            turns_used: 3,
            total_tokens: 1500,
            preview_record_count: 6,
            failure_reason: null,
          },
        });
      });

      // Must keep state="running" (no empty-preview flash while candidate_spec === null) while updating progress
      expect(result.current.exploreSession?.state).toBe("running");
      expect(result.current.exploreSession?.turns_used).toBe(3);
      expect(result.current.exploreSession?.total_tokens).toBe(1500);

      // Now remove src_gone from /api/sources and trigger refresh -> fallback src_broken fails 404
      state.sources = [brokenFallbackSummary];
      delete state.details["src_gone"];
      delete state.records["src_gone"];
      delete state.events["src_gone"];
      delete state.exploreSessions!["src_gone"];

      await act(async () => {
        await result.current.refresh();
        await flushMicrotasks();
      });

      // Stale src_gone detail/records/exploreSession MUST be cleared even though src_broken load failed
      expect(result.current.selectedSourceId).toBe("src_broken");
      expect(result.current.detail).toBeNull();
      expect(result.current.records).toEqual([]);
      expect(result.current.exploreSession).toBeNull();
      expect(result.current.error).not.toBeNull();

      // Now make src_broken detail valid (probation state) while /probation returns 404 -> cleanly null with zero error
      state.details["src_broken"] = makeSourceDetail(brokenFallbackSummary);
      state.records["src_broken"] = {
        __head__: makeRecordsResponse({ source_id: "src_broken" }),
      };
      state.events["src_broken"] = {
        __head__: makeEventsResponse({ source_id: "src_broken" }),
      };

      await act(async () => {
        await result.current.refresh();
        await flushMicrotasks();
      });

      expect(result.current.detail?.source_id).toBe("src_broken");
      expect(result.current.probation).toBeNull();
      expect(result.current.error).toBeNull();
    });
  });

  describe("M3 pagination preservation (M1b m1) and SSE event forwarding", () => {
    function makeRecordRange(start: number, count: number): RecordDTO[] {
      return Array.from({ length: count }, (_, idx) => {
        const num = start + idx;
        return makeRecord({
          record_key: `rec-${String(num).padStart(3, "0")}`,
          data: {
            id: `rec-${String(num).padStart(3, "0")}`,
            title: `Burs ${num}`,
            deadline: "2026-12-31",
            stipend: 2000 + num,
            url: `http://127.0.0.1:8765/a/${num}`,
          },
        });
      });
    }

    it("M1b m1: preserves loaded >50 record window on SSE run.finished refresh (limit=80) and caps at 200", async () => {
      const state = createTwoSourceBackend();
      const first50 = makeRecordRange(1, 50);
      const next30 = makeRecordRange(51, 30);
      const first80 = [...first50, ...next30];
      const huge220 = makeRecordRange(1, 220);

      const requestedRecordUrls: string[] = [];
      const fetchMock = vi.fn<typeof fetch>(
        async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
          const url = getRequestUrl(input);
          const method = (init?.method ?? "GET").toUpperCase();

          if (url === "/api/sources" && method === "GET") {
            return makeJsonResponse(state.sources);
          }
          if (url === "/api/sources/src_alpha" && method === "GET") {
            return makeJsonResponse(state.details["src_alpha"]);
          }
          if (url.startsWith("/api/sources/src_alpha/change-events") && method === "GET") {
            return makeJsonResponse(state.events["src_alpha"]!["__head__"]);
          }
          if (url.startsWith("/api/sources/src_alpha/records") && method === "GET") {
            requestedRecordUrls.push(url);
            const query = url.split("?")[1] ?? "";
            const params = new URLSearchParams(query);
            const cursor = params.get("cursor");
            const limit = Number(params.get("limit") ?? "50");

            if (cursor === "cur_page2") {
              return makeJsonResponse(
                makeRecordsResponse({
                  records: next30,
                  total_count: 250,
                  next_cursor: "cur_page3",
                }),
              );
            }
            if (cursor === "cur_page3") {
              return makeJsonResponse(
                makeRecordsResponse({
                  records: huge220.slice(80, 220),
                  total_count: 250,
                  next_cursor: "cur_page4",
                }),
              );
            }
            if (limit === 80) {
              return makeJsonResponse(
                makeRecordsResponse({
                  records: first80,
                  total_count: 250,
                  next_cursor: "cur_page3",
                }),
              );
            }
            if (limit === 200) {
              return makeJsonResponse(
                makeRecordsResponse({
                  records: huge220.slice(0, 200),
                  total_count: 250,
                  next_cursor: "cur_page4",
                }),
              );
            }
            return makeJsonResponse(
              makeRecordsResponse({
                records: first50,
                total_count: 250,
                next_cursor: "cur_page2",
              }),
            );
          }

          return makeJsonResponse({ detail: `Unhandled ${method} ${url}` }, 404);
        },
      );
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      expect(result.current.records).toHaveLength(50);
      expect(requestedRecordUrls).toEqual([
        "/api/sources/src_alpha/records?status=all&limit=50",
      ]);

      // Load more -> 80 records loaded
      await act(async () => {
        await result.current.loadMoreRecords();
        await flushMicrotasks();
      });

      expect(result.current.records).toHaveLength(80);
      expect(requestedRecordUrls[1]).toBe(
        "/api/sources/src_alpha/records?status=all&limit=50&cursor=cur_page2",
      );

      // SSE run.finished fires -> refresh MUST request limit=80 instead of resetting to 50
      requestedRecordUrls.length = 0;
      await act(async () => {
        sseSources[0]?.emitSSE(makeRunFinishedEvent("src_alpha", "run_m1_01", "sse_m1_1"));
        await flushMicrotasks();
      });

      expect(requestedRecordUrls).toEqual([
        "/api/sources/src_alpha/records?status=all&limit=80",
      ]);
      expect(result.current.records).toHaveLength(80);

      // Load even more so loaded count exceeds 200 (80 + 140 = 220)
      await act(async () => {
        await result.current.loadMoreRecords();
        await flushMicrotasks();
      });
      expect(result.current.records).toHaveLength(220);

      // Next SSE run.finished refresh MUST cap limit at 200
      requestedRecordUrls.length = 0;
      await act(async () => {
        sseSources[0]?.emitSSE(makeRunFinishedEvent("src_alpha", "run_m1_02", "sse_m1_2"));
        await flushMicrotasks();
      });

      expect(requestedRecordUrls).toEqual([
        "/api/sources/src_alpha/records?status=all&limit=200",
      ]);
      expect(result.current.records).toHaveLength(200);
    });

    it("forwards SSE events (including analyst.completed and run.finished) via onSseEvent without opening duplicate connections", async () => {
      const state = createTwoSourceBackend();
      const { fetchMock } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const forwarded: SSEEvent[] = [];

      const { rerender } = renderHook(
        ({ onSseEvent }: { onSseEvent: (event: SSEEvent) => void }) =>
          useSourceMonitor({
            eventSourceFactory: (url) => {
              const es = new MockEventSource(url);
              sseSources.push(es);
              return es;
            },
            onSseEvent,
          }),
        {
          initialProps: {
            onSseEvent: (evt: SSEEvent) => {
              forwarded.push(evt);
            },
          },
        },
      );

      await act(async () => {
        await flushMicrotasks();
      });

      // Re-rendering with a new callback identity must NOT reconnect EventSource
      rerender({
        onSseEvent: (evt: SSEEvent) => {
          forwarded.push(evt);
        },
      });
      expect(sseSources).toHaveLength(1);

      const analystEvent: SSEEvent = {
        v: 1,
        event_id: "01JFA000000000000000000991",
        ts: "2026-12-11T09:00:00Z",
        radar_id: "rad_01",
        source_id: "src_alpha",
        run_id: "run_03",
        type: "analyst.completed",
        payload: {
          brief_id: "brf_01",
          alert_id: "alt_01",
          status: "ok",
          headline: "Burs tutarı güncellendi",
          item_count: 1,
          llm_calls: 1,
          total_tokens: 510,
        },
      };

      await act(async () => {
        sseSources[0]?.emitSSE(analystEvent);
        await flushMicrotasks();
      });

      expect(forwarded).toEqual([analystEvent]);
      expect(sseSources).toHaveLength(1);
    });

    it("M1b m1: preserves loaded >50 changeEvents window on SSE refresh (capped at 200) and resets limits to 50 on selectSource", async () => {
      const state = createTwoSourceBackend();
      const makeEventRange = (start: number, count: number): ChangeEventDTO[] =>
        Array.from({ length: count }, (_, idx) => {
          const num = start + idx;
          return makeChangeEvent({
            event_id: `evt-${String(num).padStart(3, "0")}`,
            record_key: `rec-${String(num).padStart(3, "0")}`,
          });
        });

      const first50Events = makeEventRange(1, 50);
      const next25Events = makeEventRange(51, 25);
      const first75Events = [...first50Events, ...next25Events];
      const more150Events = makeEventRange(76, 150);
      const all225Events = [...first75Events, ...more150Events];

      const requestedUrls: string[] = [];
      const fetchMock = vi.fn<typeof fetch>(
        async (input: RequestInfo | URL, init?: RequestInit): Promise<Response> => {
          const url = getRequestUrl(input);
          const method = (init?.method ?? "GET").toUpperCase();
          requestedUrls.push(`${method} ${url}`);

          if (url === "/api/sources" && method === "GET") {
            return makeJsonResponse(state.sources);
          }
          if (url === "/api/sources/src_alpha" && method === "GET") {
            return makeJsonResponse(state.details["src_alpha"]);
          }
          if (url === "/api/sources/src_beta" && method === "GET") {
            return makeJsonResponse(state.details["src_beta"]);
          }
          if (url.startsWith("/api/sources/src_alpha/records") && method === "GET") {
            return makeJsonResponse(
              makeRecordsResponse({
                records: makeRecordRange(1, 60),
                total_count: 60,
                next_cursor: null,
              }),
            );
          }
          if (url.startsWith("/api/sources/src_beta/records") && method === "GET") {
            return makeJsonResponse(state.records["src_beta"]!["__head__"]);
          }
          if (url.startsWith("/api/sources/src_beta/change-events") && method === "GET") {
            return makeJsonResponse(state.events["src_beta"]!["__head__"]);
          }
          if (url.startsWith("/api/sources/src_alpha/change-events") && method === "GET") {
            const params = new URLSearchParams(url.split("?")[1] ?? "");
            const cursor = params.get("cursor");
            const limit = Number(params.get("limit") ?? "50");

            if (cursor === "evt_p2") {
              return makeJsonResponse(
                makeEventsResponse({
                  events: next25Events,
                  total_count: 250,
                  next_cursor: "evt_p3",
                }),
              );
            }
            if (cursor === "evt_p3") {
              return makeJsonResponse(
                makeEventsResponse({
                  events: more150Events,
                  total_count: 250,
                  next_cursor: "evt_p4",
                }),
              );
            }
            if (limit === 75) {
              return makeJsonResponse(
                makeEventsResponse({
                  events: first75Events,
                  total_count: 250,
                  next_cursor: "evt_p3",
                }),
              );
            }
            if (limit === 200) {
              return makeJsonResponse(
                makeEventsResponse({
                  events: all225Events.slice(0, 200),
                  total_count: 250,
                  next_cursor: "evt_p4",
                }),
              );
            }
            return makeJsonResponse(
              makeEventsResponse({
                events: first50Events,
                total_count: 250,
                next_cursor: "evt_p2",
              }),
            );
          }

          return makeJsonResponse({ detail: `Unhandled ${method} ${url}` }, 404);
        },
      );
      vi.stubGlobal("fetch", fetchMock);

      const sseSources: MockEventSource[] = [];
      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      expect(result.current.changeEvents).toHaveLength(50);

      // Load page 2 -> 75 changeEvents loaded
      await act(async () => {
        await result.current.loadMoreEvents();
        await flushMicrotasks();
      });
      expect(result.current.changeEvents).toHaveLength(75);

      // SSE run.finished -> refresh requests limit=75 for change-events
      requestedUrls.length = 0;
      await act(async () => {
        sseSources[0]?.emitSSE(makeRunFinishedEvent("src_alpha", "run_ev_1", "sse_ev_1"));
        await flushMicrotasks();
      });
      expect(requestedUrls).toContain(
        "GET /api/sources/src_alpha/change-events?limit=75",
      );

      // Load page 3 -> 225 events loaded -> SSE refresh caps at limit=200
      await act(async () => {
        await result.current.loadMoreEvents();
        await flushMicrotasks();
      });
      expect(result.current.changeEvents).toHaveLength(225);

      requestedUrls.length = 0;
      await act(async () => {
        sseSources[0]?.emitSSE(makeRunFinishedEvent("src_alpha", "run_ev_2", "sse_ev_2"));
        await flushMicrotasks();
      });
      expect(requestedUrls).toContain(
        "GET /api/sources/src_alpha/change-events?limit=200",
      );

      // Switching source via selectSource MUST reset both records and change-events limit back to 50
      requestedUrls.length = 0;
      await act(async () => {
        result.current.selectSource("src_beta");
        await flushMicrotasks();
      });
      expect(requestedUrls).toEqual([
        "GET /api/sources/src_beta",
        "GET /api/sources/src_beta/records?status=all&limit=50",
        "GET /api/sources/src_beta/change-events?limit=50",
      ]);
    });
  });

  describe("M4a Slice 1 manual rebaselineSourceAction", () => {
    it("executes rebaseline with duplicate in-flight guard, refreshes detail/records/events/sources, sets calm Turkish notice, and clears feedback on source switch or clearRebaselineFeedback", async () => {
      const state = createTwoSourceBackend();
      state.sources[0] = makeSourceSummary({
        source_id: "src_alpha",
        health_state: "needs_attention",
        is_stale: true,
        last_run_status: "needs_attention",
      });
      state.details["src_alpha"] = makeSourceDetail({
        ...state.sources[0],
        last_error_message: "key_drift: churn_ratio=1.000",
      });

      const rebaselineDeferred = createDeferred<Response>();
      let rebaselineCalls = 0;
      let lastRequestBody: string | undefined;

      state.rebaselineHandler = (sourceId, init) => {
        rebaselineCalls += 1;
        lastRequestBody = typeof init?.body === "string" ? init.body : undefined;
        expect(sourceId).toBe("src_alpha");
        return rebaselineDeferred.promise;
      };

      const { fetchMock } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      expect(result.current.isRebaselining).toBe(false);
      expect(result.current.rebaselineError).toBeNull();
      expect(result.current.rebaselineNotice).toBeNull();

      let firstCall: Promise<unknown> | undefined;
      let secondCall: Promise<unknown> | undefined;
      act(() => {
        firstCall = result.current.rebaselineSourceAction("src_alpha");
        secondCall = result.current.rebaselineSourceAction("src_alpha");
      });

      expect(result.current.isRebaselining).toBe(true);
      expect(rebaselineCalls).toBe(1);
      expect(lastRequestBody).toBe(JSON.stringify({ confirm: true }));
      await expect(secondCall).resolves.toBeNull();

      const recoveredSummary = makeSourceSummary({
        source_id: "src_alpha",
        health_state: "healthy",
        is_stale: false,
        baseline_established: true,
        active_record_count: 8,
        last_run_at: "2026-12-10T10:30:00Z",
        last_healthy_at: "2026-12-10T10:30:00Z",
        last_run_status: "ok",
      });
      const recoveredDetail = makeSourceDetail({
        ...recoveredSummary,
        last_error_message: null,
      });

      state.sources[0] = recoveredSummary;
      state.details["src_alpha"] = recoveredDetail;
      state.records["src_alpha"]!["__head__"] = makeRecordsResponse({
        source_id: "src_alpha",
        is_stale: false,
        records: [makeRecord({ record_key: "new-key-01" })],
        total_count: 8,
      });
      state.events["src_alpha"]!["__head__"] = makeEventsResponse({
        source_id: "src_alpha",
        events: [
          makeChangeEvent({
            event_id: "evt_rebaseline_01",
            run_id: "run_rebaseline_01",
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
            created_at: "2026-12-10T10:30:00Z",
          }),
        ],
        total_count: 1,
      });

      await act(async () => {
        rebaselineDeferred.resolve(
          makeJsonResponse({
            source: recoveredDetail,
            run_id: "run_rebaseline_01",
            archived_count: 6,
            new_baseline_count: 8,
          }),
        );
        const res = await firstCall;
        expect(res).toMatchObject({
          run_id: "run_rebaseline_01",
          archived_count: 6,
          new_baseline_count: 8,
        });
        await flushMicrotasks();
      });

      expect(result.current.isRebaselining).toBe(false);
      expect(result.current.rebaselineError).toBeNull();
      expect(result.current.rebaselineNotice).toBe(
        "Güncel liste yeni başlangıç noktası olarak kaydedildi (8 kayıt)",
      );
      expect(result.current.detail?.health_state).toBe("healthy");
      expect(result.current.records[0]?.record_key).toBe("new-key-01");
      expect(result.current.changeEvents[0]?.event_id).toBe("evt_rebaseline_01");

      // Switching source resets rebaselineNotice cleanly
      await act(async () => {
        result.current.selectSource("src_beta");
        await flushMicrotasks();
      });
      expect(result.current.rebaselineNotice).toBeNull();
      expect(result.current.rebaselineError).toBeNull();
    });

    it("maps 502, 422, 409, and 503 rebaseline errors to calm Turkish without leaking English and resets on clearRebaselineFeedback or source switch", async () => {
      const state = createTwoSourceBackend();
      const responses: Response[] = [
        makeJsonResponse(
          { detail: "ConnectTimeout: upstream host timed out" },
          502,
        ),
        makeJsonResponse(
          {
            detail:
              "Rebaseline fill rate (0.400) is below expectations.min_fill_rate (0.800)",
          },
          422,
        ),
        makeJsonResponse(
          {
            detail:
              "Source 'src_alpha' is in 'repairing' state and cannot be rebaselined while repair is active",
          },
          409,
        ),
        makeJsonResponse(
          { detail: "sandbox_unavailable: Docker daemon offline" },
          503,
        ),
      ];
      let callIndex = 0;
      state.rebaselineHandler = () => {
        const next = responses[callIndex];
        callIndex += 1;
        return next ?? makeJsonResponse({ detail: "unexpected" }, 500);
      };

      const { fetchMock } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => new MockEventSource(url),
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      const expectedMessages = [
        "Kaynak sayfasına şu anda ulaşılamadı; mevcut kayıtlar korundu.",
        "Güncel sayfa beklenen kayıt biçimini karşılamadı; mevcut kayıtlar korundu.",
        "Otomatik onarım sürerken başlangıç listesi yenilenemez; işlem tamamlanınca yeniden deneyin.",
        "Çıkarıcı ortamı şu anda kullanılamıyor; mevcut kayıtlar korundu.",
      ];

      for (const expected of expectedMessages) {
        await act(async () => {
          const res = await result.current.rebaselineSourceAction("src_alpha");
          expect(res).toBeNull();
          await flushMicrotasks();
        });
        expect(result.current.isRebaselining).toBe(false);
        expect(result.current.rebaselineNotice).toBeNull();
        expect(result.current.rebaselineError).toBe(expected);
        expect(result.current.rebaselineError).not.toMatch(
          /\b(ConnectTimeout|rebaseline|fill_rate|repairing|sandbox|Docker|src_)\b/i,
        );
      }

      act(() => {
        result.current.clearRebaselineFeedback();
      });
      expect(result.current.rebaselineError).toBeNull();
    });
  });

  describe("M4a Slice 2 self-healing repair action, health probe, and repair SSE invalidation", () => {
    it("hydrates llmConfigured from /api/health, triggers POST /repair 202, refreshes on repair.started/completed SSE, and localizes 400/409/503 errors", async () => {
      const state = createTwoSourceBackend();
      state.healthResponse = {
        status: "ok",
        version: "0.1.0",
        db_journal_mode: "wal",
        schema_version: "0006_repair_attempts",
        dev_loopback_allow: [],
        sandbox_image_pin_source: "none",
        llm_configured: true,
      };
      state.sources[0] = makeSourceSummary({
        source_id: "src_alpha",
        extractor_kind: "code",
        health_state: "needs_attention",
        is_stale: true,
      });
      state.details["src_alpha"] = makeSourceDetail(state.sources[0]);

      const repairResponses = [
        makeJsonResponse(
          {
            source_id: "src_alpha",
            health_state: "confirmed_drift",
            from_spec_version: 1,
            broken_bundle_id: "bnd_broken_1",
            repair_attempts_today: 1,
            max_daily_repair_attempts: 4,
            queued_at: "2026-12-11T10:05:00Z",
          },
          202,
        ),
        makeJsonResponse(
          { detail: "Builtin extractors cannot be automatically repaired" },
          400,
        ),
        makeJsonResponse(
          { detail: "Daily repair limit reached (4/4 repair attempts today)" },
          409,
        ),
        makeJsonResponse(
          { detail: "Automatic repair is unavailable because no LLM is configured" },
          503,
        ),
      ];
      let repairCall = 0;
      state.repairHandler = () => {
        const res = repairResponses[repairCall];
        repairCall += 1;
        return res ?? makeJsonResponse({ detail: "unexpected" }, 500);
      };

      const sseSources: MockEventSource[] = [];
      const { fetchMock, requests } = createRoutedFetch(state);
      vi.stubGlobal("fetch", fetchMock);

      const { result } = renderHook(() =>
        useSourceMonitor({
          eventSourceFactory: (url) => {
            const es = new MockEventSource(url);
            sseSources.push(es);
            return es;
          },
        }),
      );

      await act(async () => {
        await flushMicrotasks();
      });

      expect(result.current.llmConfigured).toBe(true);

      // 1. Trigger manual repair -> 202 sets repairNotice and refreshes state
      await act(async () => {
        const started = await result.current.triggerRepairAction("src_alpha");
        expect(started?.health_state).toBe("confirmed_drift");
        await flushMicrotasks();
      });
      expect(result.current.isStartingRepair).toBe(false);
      expect(result.current.repairError).toBeNull();
      expect(result.current.repairNotice).toBe(
        "Otomatik onarım sıraya alındı; sonuç canlı olarak güncellenecek.",
      );

      // 2. repair.started & repair.completed SSE trigger immediate refresh & clear repairNotice
      requests.length = 0;
      const es = sseSources[0];
      expect(es).toBeDefined();
      act(() => {
        es?.emitOpen();
        es?.emitSSE({
          v: 1,
          event_id: "01JFA000000000000000000910",
          ts: "2026-12-11T10:05:01Z",
          radar_id: null,
          source_id: "src_alpha",
          run_id: null,
          type: "repair.started",
          payload: {
            attempt_id: "rpr_1",
            attempt_number: 1,
            from_spec_version: 1,
            trigger_reason: "manual",
          },
        });
      });
      await act(async () => {
        await flushMicrotasks();
      });
      expect(requests.some((r) => r.url === "/api/sources/src_alpha")).toBe(true);

      requests.length = 0;
      act(() => {
        es?.emitSSE({
          v: 1,
          event_id: "01JFA000000000000000000911",
          ts: "2026-12-11T10:05:06Z",
          radar_id: null,
          source_id: "src_alpha",
          run_id: null,
          type: "repair.completed",
          payload: {
            attempt_id: "rpr_1",
            attempt_number: 1,
            from_spec_version: 1,
            to_spec_version: 2,
            status: "succeeded",
            shadow_overlap_score: 1.0,
            shadow_fill_rate: 1.0,
            llm_calls: 1,
            total_tokens: 700,
            detail: "ok",
          },
        });
      });
      await act(async () => {
        await flushMicrotasks();
      });
      expect(result.current.repairNotice).toBeNull();
      expect(requests.some((r) => r.url === "/api/sources/src_alpha")).toBe(true);

      // 3. 400 / 409 daily cap / 503 no LLM map to calm Turkish repairError
      const expectedErrors = [
        "Yerleşik çıkarıcılar için otomatik onarım kullanılamaz.",
        "Bu kaynak için günlük otomatik onarım sınırına ulaşıldı; yarın tekrar deneyebilir veya kaynağı yeniden inceleyebilirsiniz.",
        "Dil modeli yapılandırılmadığı için otomatik onarım şu anda kullanılamıyor.",
      ];
      for (const expected of expectedErrors) {
        await act(async () => {
          const res = await result.current.triggerRepairAction("src_alpha");
          expect(res).toBeNull();
          await flushMicrotasks();
        });
        expect(result.current.repairError).toBe(expected);
      }

      // 4. triggerRun 409 during repairing shows repair-in-progress Turkish notice (not rebaseline copy)
      state.runHandler = () =>
        makeJsonResponse(
          { detail: "Source 'src_alpha' is currently in 'repairing' state" },
          409,
        );
      await act(async () => {
        await result.current.triggerRun();
        await flushMicrotasks();
      });
      expect(result.current.runNotice).toBe(
        "Otomatik onarım sürerken bu işlem başlatılamaz; işlem tamamlanınca yeniden deneyin.",
      );
      expect(result.current.runNotice).not.toContain("başlangıç listesi");

      act(() => {
        result.current.clearRepairFeedback();
      });
      expect(result.current.repairError).toBeNull();
    });
  });
});
