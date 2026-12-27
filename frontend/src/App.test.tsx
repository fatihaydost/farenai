import "@testing-library/jest-dom/vitest";

import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { components } from "./api/generated";
import {
  EVENT_SOURCE_CONNECTING,
  EVENT_SOURCE_OPEN,
  type EventSourceLike,
  type SSEEvent,
} from "./api/sseClient";
import { App } from "./App";

type SourceSummaryDTO = components["schemas"]["SourceSummaryDTO"];
type SourceDetailDTO = components["schemas"]["SourceDetailDTO"];
type RecordDTO = components["schemas"]["RecordDTO"];
type RecordsListResponse = components["schemas"]["RecordsListResponse"];
type ChangeEventDTO = components["schemas"]["ChangeEventDTO"];
type ChangeEventsListResponse = components["schemas"]["ChangeEventsListResponse"];
type RunTriggerResponse = components["schemas"]["RunTriggerResponse"];
type RecordSchema = components["schemas"]["RecordSchema"];
type ExploreSessionDTO = components["schemas"]["ExploreSessionDTO"];
type ExploreStartResponse = components["schemas"]["ExploreStartResponse"];
type ExploreApproveResponse = components["schemas"]["ExploreApproveResponse"];
type ProbationStatusResponse = components["schemas"]["ProbationStatusResponse"];
type ProbationVerificationDTO = components["schemas"]["ProbationVerificationDTO"];
type LatestRunSummaryDTO = components["schemas"]["LatestRunSummaryDTO"];
type RadarSummaryDTO = components["schemas"]["RadarSummaryDTO"];
type RadarDetailDTO = components["schemas"]["RadarDetailDTO"];
type RadarBatchStartResponse = components["schemas"]["RadarBatchStartResponse"];
type BriefDTO = components["schemas"]["BriefDTO"];
type AlertDTO = components["schemas"]["AlertDTO"];
type FeedbackDTO = components["schemas"]["FeedbackDTO"];
type SourceRebaselineResponse = components["schemas"]["SourceRebaselineResponse"];

interface NodeFsModule {
  existsSync(path: string): boolean;
  readFileSync(path: string, encoding: "utf8"): string;
  readdirSync(path: string, options: { withFileTypes: true }): Array<{
    name: string;
    isDirectory(): boolean;
    isFile(): boolean;
  }>;
}

interface NodePathModule {
  dirname(path: string): string;
  join(...segments: string[]): string;
  relative(from: string, to: string): string;
  resolve(...segments: string[]): string;
}

interface NodeUrlModule {
  fileURLToPath(url: string): string;
}

async function loadNodeModules(): Promise<{
  fs: NodeFsModule;
  path: NodePathModule;
  srcDir: string;
}> {
  const fsSpec = ["node", "fs"].join(":");
  const pathSpec = ["node", "path"].join(":");
  const urlSpec = ["node", "url"].join(":");
  const [fs, path, url] = (await Promise.all([
    import(/* @vite-ignore */ fsSpec),
    import(/* @vite-ignore */ pathSpec),
    import(/* @vite-ignore */ urlSpec),
  ])) as [NodeFsModule, NodePathModule, NodeUrlModule];

  const srcDir = path.dirname(url.fileURLToPath(import.meta.url));
  return { fs, path, srcDir };
}

class MockEventSource implements EventSourceLike {
  readonly url: string;
  readyState: number = EVENT_SOURCE_CONNECTING;
  closed = false;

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
    this.readyState = 2;
  }

  emitOpen(): void {
    this.readyState = EVENT_SOURCE_OPEN;
    this.dispatch("open", new Event("open"));
  }

  emitError(nextReadyState: number = EVENT_SOURCE_CONNECTING): void {
    this.readyState = nextReadyState;
    this.dispatch("error", new Event("error"));
  }

  emitEvent(event: SSEEvent): void {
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

const FIXED_NOW = new Date("2026-12-10T11:00:00Z");
const T_BASELINE = "2026-12-09T08:15:00.000000Z";
const T_V2 = "2026-12-10T09:42:00.000000Z";
const T_V3 = "2026-12-10T10:15:00.000000Z";

const SCHOLARSHIP_SCHEMA: RecordSchema = {
  fields: [
    { name: "id", type: "str", required: true, track_changes: true },
    { name: "title", type: "str", required: true, track_changes: true },
    { name: "deadline", type: "date", required: true, track_changes: true },
    { name: "stipend", type: "int", required: true, track_changes: true },
    { name: "url", type: "url", required: true, track_changes: true },
    { name: "views_text", type: "str", required: false, track_changes: false },
  ],
};

function makeSummary(overrides: Partial<SourceSummaryDTO> = {}): SourceSummaryDTO {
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
    active_record_count: 3,
    probation_verified_runs: 0,
    probation_required_runs: 2,
    latest_explore_state: null,
    last_run_at: T_V2,
    last_healthy_at: T_V2,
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

function makeDetail(overrides: Partial<SourceDetailDTO> = {}): SourceDetailDTO {
  const {
    record_key = ["id"],
    record_schema = SCHOLARSHIP_SCHEMA,
    schema_locked = true,
    last_error_message = null,
    latest_run_summary = null,
    latest_probation_failure = null,
    repair_attempts_for_incident = 0,
    latest_repair_attempt = null,
    ...summaryOverrides
  } = overrides;
  return {
    ...makeSummary(summaryOverrides),
    record_key,
    record_schema,
    schema_locked,
    last_error_message,
    latest_run_summary,
    latest_probation_failure,
    repair_attempts_for_incident,
    latest_repair_attempt,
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
    first_seen: T_BASELINE,
    last_seen: T_V2,
    ...overrides,
  };
}

function makeEvent(overrides: Partial<ChangeEventDTO> = {}): ChangeEventDTO {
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
    created_at: T_V2,
    ...overrides,
  };
}

function makeJsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

interface SourceFixtureState {
  detail: SourceDetailDTO;
  records: RecordsListResponse;
  events: ChangeEventsListResponse;
  exploreSession?: ExploreSessionDTO | null;
  probation?: ProbationStatusResponse | null;
  recordsByCursor?: Record<string, RecordsListResponse>;
  eventsByCursor?: Record<string, ChangeEventsListResponse>;
  onTriggerRun?: (
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
}

interface MockBackendHandlers {
  onStartExplore?: (
    body: unknown,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
  onApproveSession?: (
    sessionId: string,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
  onRejectSession?: (
    sessionId: string,
    body: unknown,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
  onReExplore?: (
    sourceId: string,
    body: unknown,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
  onRebaseline?: (
    sourceId: string,
    body: unknown,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
  onTriggerRepair?: (
    sourceId: string,
    body: unknown,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
  onDeleteSource?: (
    sourceId: string,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
  onFetchRadars?: () => Promise<Response> | Response;
  onCreateRadar?: (
    body: unknown,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
  onUpdateRadar?: (
    radarId: string,
    body: unknown,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
  onDeleteRadar?: (
    radarId: string,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
  onTriggerRadarRun?: (
    radarId: string,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
  onUpdateSourceSchedule?: (
    sourceId: string,
    body: unknown,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
  onFetchAlerts?: (
    params: URLSearchParams,
  ) => Promise<Response> | Response;
  onMarkAlertRead?: (
    alertId: string,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
  onMarkAllAlertsRead?: (
    body: unknown,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
  onSubmitFeedback?: (
    body: unknown,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
  onDeleteFeedback?: (
    feedbackId: string,
    init: RequestInit | undefined,
  ) => Promise<Response> | Response;
}

interface MockBackendHarness {
  readonly eventSources: MockEventSource[];
  readonly fetchMock: ReturnType<typeof vi.fn<typeof fetch>>;
  readonly runRequests: Array<{ url: string; init: RequestInit | undefined }>;
  setSources(next: SourceSummaryDTO[]): void;
  setSourceState(sourceId: string, state: SourceFixtureState): void;
  deleteSourceState(sourceId: string): void;
  setRadars(next: RadarSummaryDTO[]): void;
  setRadarDetail(radarId: string, detail: RadarDetailDTO): void;
  deleteRadarState(radarId: string): void;
  setBriefs(next: BriefDTO[]): void;
  setAlerts(next: AlertDTO[], nextCursor?: string | null): void;
  setFeedback(next: FeedbackDTO[]): void;
}

function createMockBackend(initial: {
  sources: SourceSummaryDTO[];
  bySource: Record<string, SourceFixtureState>;
  radars?: RadarSummaryDTO[];
  byRadar?: Record<string, RadarDetailDTO>;
  briefs?: BriefDTO[];
  alerts?: AlertDTO[];
  alertsNextCursor?: string | null;
  alertsByCursor?: Record<
    string,
    { items: AlertDTO[]; unread_count: number; next_cursor: string | null }
  >;
  feedback?: FeedbackDTO[];
  llmConfigured?: boolean;
  handlers?: MockBackendHandlers;
}): MockBackendHarness {
  let sources = [...initial.sources];
  const bySource = new Map<string, SourceFixtureState>(
    Object.entries(initial.bySource),
  );
  let radars = [...(initial.radars ?? [])];
  const byRadar = new Map<string, RadarDetailDTO>(
    Object.entries(initial.byRadar ?? {}),
  );
  let briefs = [...(initial.briefs ?? [])];
  let alerts = [...(initial.alerts ?? [])];
  let alertsNextCursor: string | null = initial.alertsNextCursor ?? null;
  const alertsByCursor = initial.alertsByCursor ?? {};
  let feedbackItems = [...(initial.feedback ?? [])];
  const llmConfigured = initial.llmConfigured ?? false;
  const handlers = initial.handlers ?? {};
  const eventSources: MockEventSource[] = [];
  const runRequests: Array<{ url: string; init: RequestInit | undefined }> = [];

  class HarnessEventSource extends MockEventSource {
    constructor(url: string) {
      super(url);
      eventSources.push(this);
    }
  }
  vi.stubGlobal("EventSource", HarnessEventSource);

  const parseJsonBody = (init: RequestInit | undefined): unknown => {
    if (typeof init?.body !== "string" || init.body.trim().length === 0) {
      return null;
    }
    try {
      return JSON.parse(init.body) as unknown;
    } catch {
      return init.body;
    }
  };

  const fetchMock = vi.fn<typeof fetch>(async (input, init) => {
    const rawUrl =
      typeof input === "string"
        ? input
        : input instanceof URL
          ? input.toString()
          : input.url;
    const parsed = new URL(rawUrl, "http://127.0.0.1:5173");
    const method = (init?.method ?? "GET").toUpperCase();

    if (method === "GET" && parsed.pathname === "/api/health") {
      return makeJsonResponse({
        status: "ok",
        version: "0.1.0",
        db_journal_mode: "wal",
        schema_version: "0006_repair_attempts",
        dev_loopback_allow: [],
        sandbox_image_pin_source: "none",
        llm_configured: llmConfigured,
      });
    }

    if (method === "GET" && parsed.pathname === "/api/sources") {
      return makeJsonResponse(sources);
    }

    if (method === "POST" && parsed.pathname === "/api/sources/explore") {
      if (handlers.onStartExplore !== undefined) {
        return handlers.onStartExplore(parseJsonBody(init), init);
      }
      return makeJsonResponse({ detail: "onStartExplore not configured" }, 500);
    }

    const approveMatch = /^\/api\/explore-sessions\/([^/]+)\/approve$/.exec(
      parsed.pathname,
    );
    if (method === "POST" && approveMatch !== null) {
      const sessionId = decodeURIComponent(approveMatch[1] ?? "");
      if (handlers.onApproveSession !== undefined) {
        return handlers.onApproveSession(sessionId, init);
      }
      return makeJsonResponse({ detail: "onApproveSession not configured" }, 500);
    }

    const rejectMatch = /^\/api\/explore-sessions\/([^/]+)\/reject$/.exec(
      parsed.pathname,
    );
    if (method === "POST" && rejectMatch !== null) {
      const sessionId = decodeURIComponent(rejectMatch[1] ?? "");
      if (handlers.onRejectSession !== undefined) {
        return handlers.onRejectSession(sessionId, parseJsonBody(init), init);
      }
      return makeJsonResponse({ detail: "onRejectSession not configured" }, 500);
    }

    const reExploreMatch = /^\/api\/sources\/([^/]+)\/re-explore$/.exec(
      parsed.pathname,
    );
    if (method === "POST" && reExploreMatch !== null) {
      const sourceId = decodeURIComponent(reExploreMatch[1] ?? "");
      if (handlers.onReExplore !== undefined) {
        return handlers.onReExplore(sourceId, parseJsonBody(init), init);
      }
      return makeJsonResponse({ detail: "onReExplore not configured" }, 500);
    }

    const rebaselineMatch = /^\/api\/sources\/([^/]+)\/rebaseline$/.exec(
      parsed.pathname,
    );
    if (method === "POST" && rebaselineMatch !== null) {
      const sourceId = decodeURIComponent(rebaselineMatch[1] ?? "");
      if (handlers.onRebaseline !== undefined) {
        return handlers.onRebaseline(sourceId, parseJsonBody(init), init);
      }
      return makeJsonResponse({ detail: "onRebaseline not configured" }, 500);
    }

    const repairMatch = /^\/api\/sources\/([^/]+)\/repair$/.exec(
      parsed.pathname,
    );
    if (method === "POST" && repairMatch !== null) {
      const sourceId = decodeURIComponent(repairMatch[1] ?? "");
      if (handlers.onTriggerRepair !== undefined) {
        return handlers.onTriggerRepair(sourceId, parseJsonBody(init), init);
      }
      return makeJsonResponse({ detail: "onTriggerRepair not configured" }, 500);
    }

    const exploreSessionMatch =
      /^\/api\/sources\/([^/]+)\/explore-session$/.exec(parsed.pathname);
    if (method === "GET" && exploreSessionMatch !== null) {
      const sourceId = decodeURIComponent(exploreSessionMatch[1] ?? "");
      const state = bySource.get(sourceId);
      if (state === undefined || state.exploreSession == null) {
        return makeJsonResponse({ detail: "No explore session" }, 404);
      }
      return makeJsonResponse(state.exploreSession);
    }

    const probationMatch = /^\/api\/sources\/([^/]+)\/probation$/.exec(
      parsed.pathname,
    );
    if (method === "GET" && probationMatch !== null) {
      const sourceId = decodeURIComponent(probationMatch[1] ?? "");
      const state = bySource.get(sourceId);
      if (state === undefined) {
        return makeJsonResponse({ detail: "Source not found" }, 404);
      }
      if (state.probation != null) {
        return makeJsonResponse(state.probation);
      }
      const fallbackProbation: ProbationStatusResponse = {
        source_id: sourceId,
        active_spec_version: state.detail.active_spec_version ?? null,
        graduation_state: state.detail.graduation_state,
        probation_verified_runs: state.detail.probation_verified_runs,
        probation_required_runs: state.detail.probation_required_runs,
        verifications: [],
        latest_failure: state.detail.latest_probation_failure ?? null,
      };
      return makeJsonResponse(fallbackProbation);
    }

    const runMatch = /^\/api\/sources\/([^/]+)\/run$/.exec(parsed.pathname);
    if (method === "POST" && runMatch !== null) {
      const sourceId = decodeURIComponent(runMatch[1] ?? "");
      runRequests.push({ url: rawUrl, init });
      const state = bySource.get(sourceId);
      if (state?.onTriggerRun !== undefined) {
        return state.onTriggerRun(init);
      }
      const triggerResponse: RunTriggerResponse = {
        run_id: "run_manual_1",
        source_id: sourceId,
        status: "ok",
        records_extracted: state?.records.records.length ?? 0,
        changes_detected: 0,
        health_state: state?.detail.health_state ?? "healthy",
        is_stale: state?.detail.is_stale ?? false,
        duration_ms: 42.5,
      };
      return makeJsonResponse(triggerResponse);
    }

    const recordsMatch = /^\/api\/sources\/([^/]+)\/records$/.exec(
      parsed.pathname,
    );
    if (method === "GET" && recordsMatch !== null) {
      const sourceId = decodeURIComponent(recordsMatch[1] ?? "");
      const state = bySource.get(sourceId);
      if (state === undefined) {
        return makeJsonResponse({ detail: "Source not found" }, 404);
      }
      const cursor = parsed.searchParams.get("cursor");
      if (cursor !== null && state.recordsByCursor?.[cursor] !== undefined) {
        return makeJsonResponse(state.recordsByCursor[cursor]);
      }
      return makeJsonResponse(state.records);
    }

    const eventsMatch = /^\/api\/sources\/([^/]+)\/change-events$/.exec(
      parsed.pathname,
    );
    if (method === "GET" && eventsMatch !== null) {
      const sourceId = decodeURIComponent(eventsMatch[1] ?? "");
      const state = bySource.get(sourceId);
      if (state === undefined) {
        return makeJsonResponse({ detail: "Source not found" }, 404);
      }
      const cursor = parsed.searchParams.get("cursor");
      if (cursor !== null && state.eventsByCursor?.[cursor] !== undefined) {
        return makeJsonResponse(state.eventsByCursor[cursor]);
      }
      return makeJsonResponse(state.events);
    }

    const detailMatch = /^\/api\/sources\/([^/]+)$/.exec(parsed.pathname);
    if (method === "DELETE" && detailMatch !== null) {
      const sourceId = decodeURIComponent(detailMatch[1] ?? "");
      if (handlers.onDeleteSource !== undefined) {
        return handlers.onDeleteSource(sourceId, init);
      }
      sources = sources.filter((item) => item.source_id !== sourceId);
      bySource.delete(sourceId);
      return new Response(null, { status: 204 });
    }
    if (method === "GET" && detailMatch !== null) {
      const sourceId = decodeURIComponent(detailMatch[1] ?? "");
      const state = bySource.get(sourceId);
      if (state === undefined) {
        return makeJsonResponse({ detail: "Source not found" }, 404);
      }
      return makeJsonResponse(state.detail);
    }

    const scheduleMatch = /^\/api\/sources\/([^/]+)\/schedule$/.exec(
      parsed.pathname,
    );
    if (method === "PATCH" && scheduleMatch !== null) {
      const sourceId = decodeURIComponent(scheduleMatch[1] ?? "");
      if (handlers.onUpdateSourceSchedule !== undefined) {
        return handlers.onUpdateSourceSchedule(
          sourceId,
          parseJsonBody(init),
          init,
        );
      }
      const state = bySource.get(sourceId);
      if (state === undefined) {
        return makeJsonResponse({ detail: "Source not found" }, 404);
      }
      const patch = (parseJsonBody(init) ?? {}) as Record<string, unknown>;
      const updatedDetail: SourceDetailDTO = {
        ...state.detail,
        ...(typeof patch["schedule_enabled"] === "boolean"
          ? { schedule_enabled: patch["schedule_enabled"] }
          : {}),
        ...(typeof patch["schedule_interval_s"] === "number"
          ? { schedule_interval_s: patch["schedule_interval_s"] }
          : {}),
        ...(typeof patch["notify_on_gone"] === "boolean"
          ? { notify_on_gone: patch["notify_on_gone"] }
          : {}),
        ...("radar_id" in patch
          ? { radar_id: (patch["radar_id"] as string | null) ?? null }
          : {}),
      };
      state.detail = updatedDetail;
      sources = sources.map((item) =>
        item.source_id === sourceId
          ? {
              ...item,
              schedule_enabled: updatedDetail.schedule_enabled,
              schedule_interval_s: updatedDetail.schedule_interval_s,
              notify_on_gone: updatedDetail.notify_on_gone,
              radar_id: updatedDetail.radar_id,
              next_run_at: updatedDetail.next_run_at,
            }
          : item,
      );
      return makeJsonResponse(updatedDetail);
    }

    if (method === "GET" && parsed.pathname === "/api/radars") {
      if (handlers.onFetchRadars !== undefined) {
        return handlers.onFetchRadars();
      }
      return makeJsonResponse({ radars });
    }

    if (method === "POST" && parsed.pathname === "/api/radars") {
      if (handlers.onCreateRadar !== undefined) {
        return handlers.onCreateRadar(parseJsonBody(init), init);
      }
      return makeJsonResponse({ detail: "onCreateRadar not configured" }, 500);
    }

    const radarRunMatch = /^\/api\/radars\/([^/]+)\/run$/.exec(
      parsed.pathname,
    );
    if (method === "POST" && radarRunMatch !== null) {
      const radarId = decodeURIComponent(radarRunMatch[1] ?? "");
      if (handlers.onTriggerRadarRun !== undefined) {
        return handlers.onTriggerRadarRun(radarId, init);
      }
      const detail = byRadar.get(radarId);
      const response: RadarBatchStartResponse = {
        status: "accepted",
        radar_id: radarId,
        accepted_source_ids: detail?.sources.map((s) => s.source_id) ?? [],
        skipped_source_ids: [],
        started_at: T_V3,
      };
      return makeJsonResponse(response, 202);
    }

    const radarDetailMatch = /^\/api\/radars\/([^/]+)$/.exec(parsed.pathname);
    if (radarDetailMatch !== null) {
      const radarId = decodeURIComponent(radarDetailMatch[1] ?? "");
      if (method === "GET") {
        const detail = byRadar.get(radarId);
        if (detail === undefined) {
          return makeJsonResponse({ detail: "Radar not found" }, 404);
        }
        return makeJsonResponse(detail);
      }
      if (method === "PATCH") {
        if (handlers.onUpdateRadar !== undefined) {
          return handlers.onUpdateRadar(radarId, parseJsonBody(init), init);
        }
        return makeJsonResponse({ detail: "onUpdateRadar not configured" }, 500);
      }
      if (method === "DELETE") {
        if (handlers.onDeleteRadar !== undefined) {
          return handlers.onDeleteRadar(radarId, init);
        }
        radars = radars.filter((r) => r.radar_id !== radarId);
        byRadar.delete(radarId);
        return new Response(null, { status: 204 });
      }
    }

    if (method === "GET" && parsed.pathname === "/api/briefs") {
      const radarId = parsed.searchParams.get("radar_id");
      const sourceId = parsed.searchParams.get("source_id");
      const filtered = briefs.filter((brief) => {
        if (radarId !== null && brief.radar_id !== radarId) {
          return false;
        }
        if (
          sourceId !== null &&
          brief.source_id !== sourceId &&
          !brief.source_ids.includes(sourceId)
        ) {
          return false;
        }
        return true;
      });
      return makeJsonResponse({ items: filtered, next_cursor: null });
    }

    if (method === "POST" && parsed.pathname === "/api/alerts/read-all") {
      if (handlers.onMarkAllAlertsRead !== undefined) {
        return handlers.onMarkAllAlertsRead(parseJsonBody(init), init);
      }
      const body = (parseJsonBody(init) ?? {}) as { radar_id?: string | null };
      const targetRadarId = body.radar_id ?? null;
      let markedCount = 0;
      alerts = alerts.map((alert) => {
        if (
          alert.read_at === null &&
          (targetRadarId === null || alert.radar_id === targetRadarId)
        ) {
          markedCount += 1;
          return { ...alert, read_at: T_V3 };
        }
        return alert;
      });
      const remainingUnread = alerts.filter((a) => a.read_at === null).length;
      return makeJsonResponse({
        updated_count: markedCount,
        unread_count: remainingUnread,
      });
    }

    const alertReadMatch = /^\/api\/alerts\/([^/]+)\/read$/.exec(
      parsed.pathname,
    );
    if (method === "POST" && alertReadMatch !== null) {
      const alertId = decodeURIComponent(alertReadMatch[1] ?? "");
      if (handlers.onMarkAlertRead !== undefined) {
        return handlers.onMarkAlertRead(alertId, init);
      }
      let updated: AlertDTO | null = null;
      alerts = alerts.map((alert) => {
        if (alert.alert_id === alertId) {
          updated = { ...alert, read_at: alert.read_at ?? T_V3 };
          return updated;
        }
        return alert;
      });
      if (updated === null) {
        return makeJsonResponse({ detail: "Alert not found" }, 404);
      }
      return makeJsonResponse(updated);
    }

    if (method === "GET" && parsed.pathname === "/api/alerts") {
      if (handlers.onFetchAlerts !== undefined) {
        return handlers.onFetchAlerts(parsed.searchParams);
      }
      const cursor = parsed.searchParams.get("cursor");
      if (cursor !== null && alertsByCursor[cursor] !== undefined) {
        return makeJsonResponse(alertsByCursor[cursor]);
      }
      const radarId = parsed.searchParams.get("radar_id");
      const unreadOnly = parsed.searchParams.get("unread_only") === "true";
      const scoped = alerts.filter(
        (alert) => radarId === null || alert.radar_id === radarId,
      );
      const unreadCount = scoped.filter((a) => a.read_at === null).length;
      const items = unreadOnly
        ? scoped.filter((a) => a.read_at === null)
        : scoped;
      return makeJsonResponse({
        items,
        unread_count: unreadCount,
        next_cursor: alertsNextCursor,
      });
    }

    const feedbackDeleteMatch = /^\/api\/feedback\/([^/]+)$/.exec(
      parsed.pathname,
    );
    if (method === "DELETE" && feedbackDeleteMatch !== null) {
      const feedbackId = decodeURIComponent(feedbackDeleteMatch[1] ?? "");
      if (handlers.onDeleteFeedback !== undefined) {
        return handlers.onDeleteFeedback(feedbackId, init);
      }
      feedbackItems = feedbackItems.filter(
        (item) => item.feedback_id !== feedbackId,
      );
      return new Response(null, { status: 204 });
    }

    if (method === "GET" && parsed.pathname === "/api/feedback") {
      const sourceId = parsed.searchParams.get("source_id");
      const radarId = parsed.searchParams.get("radar_id");
      const filtered = feedbackItems.filter((item) => {
        if (sourceId !== null && item.source_id !== sourceId) {
          return false;
        }
        if (radarId !== null) {
          const rDetail = byRadar.get(radarId);
          if (
            rDetail !== undefined &&
            !rDetail.sources.some((s) => s.source_id === item.source_id)
          ) {
            return false;
          }
        }
        return true;
      });
      return makeJsonResponse({ items: filtered });
    }

    if (method === "POST" && parsed.pathname === "/api/feedback") {
      if (handlers.onSubmitFeedback !== undefined) {
        return handlers.onSubmitFeedback(parseJsonBody(init), init);
      }
      const body = (parseJsonBody(init) ?? {}) as {
        source_id: string;
        record_key: string;
        vote: "up" | "down";
        note?: string | null;
        event_id?: string | null;
        brief_id?: string | null;
      };
      const existing = feedbackItems.find(
        (item) =>
          item.source_id === body.source_id &&
          item.record_key === body.record_key,
      );
      const saved: FeedbackDTO = {
        feedback_id:
          existing?.feedback_id ?? `fb_${feedbackItems.length + 1}`,
        source_id: body.source_id,
        record_key: body.record_key,
        event_id: body.event_id ?? null,
        brief_id: body.brief_id ?? null,
        vote: body.vote,
        note: body.note ?? null,
        created_at: existing?.created_at ?? T_V3,
        updated_at: T_V3,
      };
      feedbackItems = [
        ...feedbackItems.filter(
          (item) => item.feedback_id !== saved.feedback_id,
        ),
        saved,
      ];
      return makeJsonResponse(saved);
    }

    if (method === "GET" && parsed.pathname === "/api/actions") {
      return makeJsonResponse({ items: [], pending_count: 0 });
    }

    return makeJsonResponse({ detail: `Unhandled route: ${method} ${rawUrl}` }, 404);
  });

  vi.stubGlobal("fetch", fetchMock);

  return {
    eventSources,
    fetchMock,
    runRequests,
    setSources(next) {
      sources = [...next];
    },
    setSourceState(sourceId, state) {
      bySource.set(sourceId, state);
    },
    deleteSourceState(sourceId) {
      sources = sources.filter((item) => item.source_id !== sourceId);
      bySource.delete(sourceId);
    },
    setRadars(next) {
      radars = [...next];
    },
    setRadarDetail(radarId, detail) {
      byRadar.set(radarId, detail);
    },
    deleteRadarState(radarId) {
      radars = radars.filter((r) => r.radar_id !== radarId);
      byRadar.delete(radarId);
    },
    setBriefs(next) {
      briefs = [...next];
    },
    setAlerts(next, nextCursor = null) {
      alerts = [...next];
      alertsNextCursor = nextCursor;
    },
    setFeedback(next) {
      feedbackItems = [...next];
    },
  };
}

function buildStandardV2Fixture(): {
  sources: SourceSummaryDTO[];
  bySource: Record<string, SourceFixtureState>;
} {
  const source1Summary = makeSummary({
    source_id: "src_burs",
    name: "Burs duyuruları",
    active_record_count: 3,
    last_run_at: T_V2,
    last_healthy_at: T_V2,
  });
  const source2Summary = makeSummary({
    source_id: "src_proje",
    name: "Proje çağrıları",
    seed_url: "http://127.0.0.1:8765/projects",
    health_state: "suspect",
    is_stale: true,
    consecutive_suspect_runs: 1,
    active_record_count: 1,
    last_run_at: T_V2,
    last_healthy_at: T_BASELINE,
    last_run_status: "quarantined",
  });

  const v2Records: RecordDTO[] = [
    makeRecord({
      record_key: "SCH-2026-07",
      data: {
        id: "SCH-2026-07",
        title: "Kuantum Ağları Bursu",
        deadline: "2026-12-15",
        stipend: 2600,
        url: "http://127.0.0.1:8765/announcements/SCH-2026-07",
        views_text: "88 görüntülenme",
      },
      status: "active",
      first_seen: T_V2,
      last_seen: T_V2,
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
      status: "active",
      first_seen: T_BASELINE,
      last_seen: T_V2,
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
      status: "active",
      first_seen: T_BASELINE,
      last_seen: T_V2,
    }),
    makeRecord({
      record_key: "SCH-2026-06",
      data: {
        id: "SCH-2026-06",
        title: "Kentsel Sürdürülebilirlik Bursu",
        deadline: "2026-11-25",
        stipend: 1400,
        url: "http://127.0.0.1:8765/announcements/SCH-2026-06",
        views_text: "95 görüntülenme",
      },
      status: "gone",
      first_seen: T_BASELINE,
      last_seen: T_BASELINE,
    }),
  ];

  const v2Events: ChangeEventDTO[] = [
    makeEvent({
      event_id: "evt_new_07",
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
        url: "http://127.0.0.1:8765/announcements/SCH-2026-07",
      },
      created_at: T_V2,
    }),
    makeEvent({
      event_id: "evt_chg_02",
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
      created_at: T_V2,
    }),
    makeEvent({
      event_id: "evt_gone_06",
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
      },
      after: null,
      created_at: T_V2,
    }),
  ];

  return {
    sources: [source1Summary, source2Summary],
    bySource: {
      src_burs: {
        detail: makeDetail({
          ...source1Summary,
          latest_run_summary: {
            new_count: 1,
            changed_count: 1,
            gone_count: 1,
            total_events: 3,
          },
        }),
        records: {
          source_id: "src_burs",
          is_stale: false,
          records: v2Records,
          total_count: v2Records.length,
          next_cursor: null,
        },
        events: {
          source_id: "src_burs",
          events: v2Events,
          total_count: v2Events.length,
          next_cursor: null,
        },
      },
      src_proje: {
        detail: makeDetail(source2Summary),
        records: {
          source_id: "src_proje",
          is_stale: true,
          records: [
            makeRecord({
              record_key: "PRJ-2026-01",
              data: {
                id: "PRJ-2026-01",
                title: "Ufuk Avrupa Ortaklık Çağrısı",
                deadline: "2026-11-10",
                stipend: 5000,
                url: "http://127.0.0.1:8765/projects/PRJ-2026-01",
                views_text: "12 görüntülenme",
              },
              status: "active",
              first_seen: T_BASELINE,
              last_seen: T_BASELINE,
            }),
          ],
          total_count: 1,
          next_cursor: null,
        },
        events: {
          source_id: "src_proje",
          events: [],
          total_count: 0,
          next_cursor: null,
        },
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

describe("App hash routing", () => {
  it("opens the view named in the address, mirrors navigation into it and follows Back", async () => {
    createMockBackend(buildStandardV2Fixture());
    window.history.replaceState(null, "", "/#/settings");

    render(<App invalidationDebounceMs={0} now={FIXED_NOW} />);

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Ayarlar" }),
      ).toBeInTheDocument();
    });
    expect(window.location.hash).toBe("#/settings");

    const sourceButtons = await screen.findAllByRole("button", {
      name: /Burs duyuruları/,
    });
    fireEvent.click(sourceButtons[0] as HTMLElement);
    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Burs duyuruları" }),
      ).toBeInTheDocument();
    });
    expect(window.location.hash).toBe("#/sources/src_burs");

    act(() => {
      window.history.back();
    });
    await waitFor(() => {
      expect(window.location.hash).toBe("#/settings");
    });
    act(() => {
      window.dispatchEvent(new PopStateEvent("popstate"));
    });
    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Ayarlar" }),
      ).toBeInTheDocument();
    });
  });

  it("starts on Today when asked to and the address names no page", async () => {
    createMockBackend(buildStandardV2Fixture());
    window.history.replaceState(null, "", "/");
    const { container } = render(
      <App startView="today" invalidationDebounceMs={0} now={FIXED_NOW} />,
    );
    await waitFor(() => {
      expect(container.querySelector("[data-today-view]")).not.toBeNull();
    });
    expect(window.location.hash).toBe("#/today");

    const sidebar = screen.getByRole("complementary", { name: "Gezinme" });
    fireEvent.click(
      (await within(sidebar).findAllByRole("button", { name: /Burs duyuruları/ }))[0]!,
    );
    await waitFor(() => {
      expect(window.location.hash).toBe("#/sources/src_burs");
    });
    fireEvent.click(within(sidebar).getByRole("button", { name: "Bugün" }));
    expect(container.querySelector("[data-today-view]")).not.toBeNull();
    window.history.replaceState(null, "", "/");
  });

  it("falls back to the first source when the address names an unknown source", async () => {
    createMockBackend(buildStandardV2Fixture());
    window.history.replaceState(null, "", "/#/sources/src_missing");

    render(<App invalidationDebounceMs={0} now={FIXED_NOW} />);

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Burs duyuruları" }),
      ).toBeInTheDocument();
    });
    await waitFor(() => {
      expect(window.location.hash).toBe("#/sources/src_burs");
    });
  });
});

describe("App M1b integration", () => {
  it("hydrates from REST, renders Set A live table, inline diffs, clickable summary, and zero theme toggle", async () => {
    const harness = createMockBackend(buildStandardV2Fixture());

    const { container } = render(
      <App invalidationDebounceMs={0} now={FIXED_NOW} />,
    );

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Burs duyuruları" }),
      ).toBeInTheDocument();
    });

    // Connect SSE and check topbar live status
    act(() => {
      harness.eventSources[0]?.emitOpen();
    });
    const topbar = screen.getByRole("banner");
    expect(within(topbar).getByRole("status")).toHaveTextContent("Canlı");

    // Sidebar lists both sources with active aria-current
    const sidebar = screen.getByRole("complementary", { name: "Gezinme" });
    const bursNav = within(sidebar).getByRole("button", {
      name: /Burs duyuruları/,
    });
    expect(bursNav).toHaveAttribute("aria-current", "page");
    expect(
      within(sidebar).getByRole("button", { name: /Proje çağrıları/ }),
    ).toBeInTheDocument();

    // Accessible tabs with live counts
    const tablist = screen.getByRole("tablist");
    const recordsTab = within(tablist).getByRole("tab", { name: /Kayıtlar/ });
    const changesTab = within(tablist).getByRole("tab", {
      name: /Değişiklikler/,
    });
    expect(recordsTab).toHaveAttribute("aria-selected", "true");
    // The count is what is on the page now; the record that left is not part of it.
    expect(recordsTab).toHaveTextContent("3");
    expect(changesTab).toHaveAttribute("aria-selected", "false");
    expect(changesTab).toHaveTextContent("3");

    // Schema-driven table renders tracked fields and excludes views_text
    const table = screen.getByRole("table");
    expect(
      within(table).queryByText(/görüntülenme/i),
    ).not.toBeInTheDocument();
    expect(
      within(table).getByText("Kuantum Ağları Bursu"),
    ).toBeInTheDocument();
    expect(
      within(table).getByText("Temiz Enerji Araştırma Desteği"),
    ).toBeInTheDocument();

    // Inline diff rendered on changed stipend cell (1.500 -> 1.850)
    const changedRow = table.querySelector('tr[data-record-key="SCH-2026-02"]');
    expect(changedRow).not.toBeNull();
    expect(changedRow).toHaveAttribute("data-accent", "mark");
    expect(changedRow?.textContent).toContain("1.500");
    expect(changedRow?.textContent).toContain("1.850");

    // Toolbar summary shows latest-run counts
    const summaryButton = screen.getByRole("button", {
      name: /Son kontrolde: 1 yeni · 1 değişti · 1 kaldırıldı/,
    });
    expect(summaryButton).toBeInTheDocument();

    // Zero manual theme toggle anywhere
    for (const button of screen.getAllByRole("button")) {
      const text = `${button.textContent ?? ""} ${button.getAttribute("aria-label") ?? ""}`;
      expect(text).not.toMatch(/tema|theme|karanlık|aydınlık|dark|light/i);
    }
    expect(container.querySelector("[data-theme-toggle]")).toBeNull();
  });

  it("supports accessible tab switching, keyboard arrows (ArrowRight/ArrowLeft/Home/End), and clickable summary jump", async () => {
    createMockBackend(buildStandardV2Fixture());

    render(<App invalidationDebounceMs={0} now={FIXED_NOW} />);

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Burs duyuruları" }),
      ).toBeInTheDocument();
    });

    const recordsTab = screen.getByRole("tab", { name: /Kayıtlar/ });
    const changesTab = screen.getByRole("tab", { name: /Değişiklikler/ });

    // Both tabs declare valid aria-controls pointing to mounted role="tabpanel" elements
    // with matching aria-labelledby; only the active panel is unhidden.
    const recordsPanelId = recordsTab.getAttribute("aria-controls");
    const changesPanelId = changesTab.getAttribute("aria-controls");
    expect(recordsPanelId).toBe("panel-records");
    expect(changesPanelId).toBe("panel-changes");

    const recordsPanel = document.getElementById(recordsPanelId!);
    const changesPanel = document.getElementById(changesPanelId!);
    expect(recordsPanel).not.toBeNull();
    expect(changesPanel).not.toBeNull();
    expect(recordsPanel).toHaveAttribute("role", "tabpanel");
    expect(changesPanel).toHaveAttribute("role", "tabpanel");
    expect(recordsPanel).toHaveAttribute("aria-labelledby", recordsTab.id);
    expect(changesPanel).toHaveAttribute("aria-labelledby", changesTab.id);
    expect(recordsPanel).not.toHaveAttribute("hidden");
    expect(changesPanel).toHaveAttribute("hidden");
    expect(changesPanel?.textContent).toBe("");

    // Roving tabindex on initial state
    expect(recordsTab).toHaveAttribute("tabindex", "0");
    expect(changesTab).toHaveAttribute("tabindex", "-1");

    // Clicking toolbar summary jumps straight to Değişiklikler tab and transfers focus cleanly
    fireEvent.click(
      screen.getByRole("button", {
        name: /Son kontrolde: 1 yeni · 1 değişti · 1 kaldırıldı/,
      }),
    );

    expect(changesTab).toHaveAttribute("aria-selected", "true");
    expect(recordsTab).toHaveAttribute("aria-selected", "false");
    expect(changesTab).toHaveAttribute("tabindex", "0");
    expect(recordsTab).toHaveAttribute("tabindex", "-1");
    expect(document.activeElement).toBe(changesTab);
    expect(changesPanel).not.toHaveAttribute("hidden");
    expect(recordsPanel).toHaveAttribute("hidden");
    expect(recordsPanel?.textContent).toBe("");
    expect(screen.getByRole("tabpanel")).toHaveTextContent(
      "Kuantum Ağları Bursu",
    );
    expect(screen.getByRole("tabpanel")).toHaveTextContent("Sayfada artık yok");

    // ArrowLeft moves back to Kayıtlar and focuses it
    changesTab.focus();
    fireEvent.keyDown(changesTab, { key: "ArrowLeft" });
    expect(recordsTab).toHaveAttribute("aria-selected", "true");
    expect(document.activeElement).toBe(recordsTab);

    // End jumps to the check settings and focuses the tab
    const settingsTab = screen.getByRole("tab", { name: /Kontrol ayarları/ });
    fireEvent.keyDown(recordsTab, { key: "End" });
    expect(settingsTab).toHaveAttribute("aria-selected", "true");
    expect(document.activeElement).toBe(settingsTab);

    // Home jumps back to Kayıtlar and focuses it
    fireEvent.keyDown(settingsTab, { key: "Home" });
    expect(recordsTab).toHaveAttribute("aria-selected", "true");
    expect(document.activeElement).toBe(recordsTab);

    // ArrowRight moves forward to Değişiklikler
    fireEvent.keyDown(recordsTab, { key: "ArrowRight" });
    expect(changesTab).toHaveAttribute("aria-selected", "true");
    expect(document.activeElement).toBe(changesTab);
  });

  it("filters records via search and segmented controls, resets filters on source switch, and paginates with Daha fazla yükle", async () => {
    const fixture = buildStandardV2Fixture();
    const bursState = fixture.bySource["src_burs"]!;
    bursState.records = {
      ...bursState.records,
      total_count: 5,
      next_cursor: "rec_page_2",
    };
    // One of the four current records is still on the next page.
    bursState.detail = { ...bursState.detail, active_record_count: 4 };
    bursState.recordsByCursor = {
      rec_page_2: {
        source_id: "src_burs",
        is_stale: false,
        records: [
          makeRecord({
            record_key: "SCH-2026-08",
            data: {
              id: "SCH-2026-08",
              title: "Yapay Zeka Doktora Bursu",
              deadline: "2026-12-20",
              stipend: 3100,
              url: "http://127.0.0.1:8765/announcements/SCH-2026-08",
            },
            status: "active",
            first_seen: T_BASELINE,
            last_seen: T_V2,
          }),
        ],
        total_count: 5,
        next_cursor: null,
      },
    };
    bursState.events = {
      ...bursState.events,
      total_count: 4,
      next_cursor: "evt_page_2",
    };
    bursState.eventsByCursor = {
      evt_page_2: {
        source_id: "src_burs",
        events: [
          makeEvent({
            event_id: "evt_older_01",
            run_id: "run_v1",
            record_key: "SCH-2026-01",
            kind: "new",
            changed_fields: [],
            before: null,
            after: {
              id: "SCH-2026-01",
              title: "Lisansüstü Robotik Bursu",
              deadline: "2026-10-15",
              stipend: 2200,
            },
            created_at: T_BASELINE,
          }),
        ],
        total_count: 4,
        next_cursor: null,
      },
    };

    createMockBackend(fixture);

    render(<App invalidationDebounceMs={0} now={FIXED_NOW} />);

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Burs duyuruları" }),
      ).toBeInTheDocument();
    });

    // Loaded-only scope badge visible while next_cursor !== null
    expect(screen.getByText(/Yüklenenler içinde/)).toBeInTheDocument();

    // Load second page of records
    fireEvent.click(screen.getByRole("button", { name: "Daha fazla yükle" }));
    await waitFor(() => {
      expect(
        within(screen.getByRole("table")).getByText("Yapay Zeka Doktora Bursu"),
      ).toBeInTheDocument();
    });
    expect(screen.queryByText(/Yüklenenler içinde/)).not.toBeInTheDocument();

    // Search filter narrows loaded records
    const searchInput = screen.getByRole("searchbox");
    fireEvent.change(searchInput, { target: { value: "Kuantum" } });
    expect(
      within(screen.getByRole("table")).getByText("Kuantum Ağları Bursu"),
    ).toBeInTheDocument();
    expect(
      within(screen.getByRole("table")).queryByText("Lisansüstü Robotik Bursu"),
    ).not.toBeInTheDocument();

    // Segmented filter to Kaldırılanlar + search produces filtered empty state with clear button
    fireEvent.click(screen.getByRole("button", { name: /Kaldırılanlar/ }));
    expect(
      screen.getByText("Aramanızla eşleşen kayıt yok."),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Filtreyi temizle" }));
    expect(
      within(screen.getByRole("table")).getByText("Lisansüstü Robotik Bursu"),
    ).toBeInTheDocument();

    // Paginate change events in Değişiklikler tab
    fireEvent.click(screen.getByRole("tab", { name: /Değişiklikler/ }));
    fireEvent.click(screen.getByRole("button", { name: "Daha fazla yükle" }));
    await waitFor(() => {
      expect(
        screen.getByRole("tabpanel").querySelector('[data-event-id="evt_older_01"]'),
      ).not.toBeNull();
    });

    // Set a filter again, then switch source in sidebar -> filters & tab reset cleanly
    fireEvent.click(screen.getByRole("tab", { name: /Kayıtlar/ }));
    fireEvent.change(screen.getByRole("searchbox"), {
      target: { value: "Robotik" },
    });
    const sidebar = screen.getByRole("complementary", { name: "Gezinme" });
    fireEvent.click(
      within(sidebar).getByRole("button", { name: /Proje çağrıları/ }),
    );

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Proje çağrıları" }),
      ).toBeInTheDocument();
    });
    expect(screen.getByRole("searchbox")).toHaveValue("");
    expect(
      within(screen.getByRole("table")).getByText(
        "Ufuk Avrupa Ortaklık Çağrısı",
      ),
    ).toBeInTheDocument();
  });

  it("triggers manual POST /api/sources/{id}/run with JSON body, handles 409 conflict calmly, and lets user dismiss notice", async () => {
    const fixture = buildStandardV2Fixture();
    let triggerCount = 0;

    let resolveFirstRun: ((response: Response) => void) | undefined;
    const harness = createMockBackend(fixture);

    fixture.bySource["src_burs"]!.onTriggerRun = () => {
      triggerCount += 1;
      if (triggerCount === 1) {
        return new Promise<Response>((resolve) => {
          resolveFirstRun = resolve;
        });
      }
      return makeJsonResponse({ detail: "Run already in progress" }, 409);
    };

    render(<App invalidationDebounceMs={0} now={FIXED_NOW} />);

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Burs duyuruları" }),
      ).toBeInTheDocument();
    });

    const runButton = screen.getByRole("button", { name: "Şimdi kontrol et" });
    fireEvent.click(runButton);

    await waitFor(() => {
      expect(
        screen.getByRole("button", { name: "Kontrol ediliyor…" }),
      ).toBeDisabled();
    });

    // Verify POST /api/sources/src_burs/run headers and "{}" body
    expect(harness.runRequests).toHaveLength(1);
    const firstReq = harness.runRequests[0]!;
    expect(firstReq.url).toBe("/api/sources/src_burs/run");
    expect(firstReq.init?.method).toBe("POST");
    expect(firstReq.init?.body).toBe("{}");
    expect(firstReq.init?.headers).toEqual({
      "Content-Type": "application/json",
      Accept: "application/json",
    });

    // Backend has a new record ready when the manual run completes
    const updatedSummary = makeSummary({
      source_id: "src_burs",
      active_record_count: 4,
      last_run_at: T_V3,
      last_healthy_at: T_V3,
    });
    harness.setSources([updatedSummary]);
    harness.setSourceState("src_burs", {
      ...fixture.bySource["src_burs"]!,
      detail: makeDetail(updatedSummary),
      records: {
        source_id: "src_burs",
        is_stale: false,
        records: [
          makeRecord({
            record_key: "SCH-2026-09",
            data: {
              id: "SCH-2026-09",
              title: "Fotonik Araştırma Bursu",
              deadline: "2026-12-28",
              stipend: 2900,
              url: "http://127.0.0.1:8765/announcements/SCH-2026-09",
            },
            status: "active",
            first_seen: T_V3,
            last_seen: T_V3,
          }),
          ...fixture.bySource["src_burs"]!.records.records,
        ],
        total_count: 5,
        next_cursor: null,
      },
    });

    await act(async () => {
      resolveFirstRun?.(
        makeJsonResponse({
          run_id: "run_manual_v3",
          source_id: "src_burs",
          status: "ok",
          records_extracted: 4,
          changes_detected: 1,
          health_state: "healthy",
          is_stale: false,
          duration_ms: 55,
        } satisfies RunTriggerResponse),
      );
    });

    await waitFor(() => {
      expect(
        within(screen.getByRole("table")).getByText("Fotonik Araştırma Bursu"),
      ).toBeInTheDocument();
    });

    // Second click gets 409 Conflict -> calm info notice, no danger alert
    fireEvent.click(screen.getByRole("button", { name: "Şimdi kontrol et" }));
    await waitFor(() => {
      expect(screen.getByText("Kontrol zaten sürüyor")).toBeInTheDocument();
    });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();

    // Dismissing notice calls clearRunNotice
    fireEvent.click(screen.getByRole("button", { name: "Kapat" }));
    expect(screen.queryByText("Kontrol zaten sürüyor")).not.toBeInTheDocument();
  });

  it("auto-updates live table and tab counts on SSE run.finished without page reload", async () => {
    const baselineSummary = makeSummary({
      source_id: "src_burs",
      active_record_count: 1,
      last_run_at: T_BASELINE,
      last_healthy_at: T_BASELINE,
    });
    const baselineRecord = makeRecord({
      record_key: "SCH-2026-01",
      first_seen: T_BASELINE,
      last_seen: T_BASELINE,
    });

    const harness = createMockBackend({
      sources: [baselineSummary],
      bySource: {
        src_burs: {
          detail: makeDetail(baselineSummary),
          records: {
            source_id: "src_burs",
            is_stale: false,
            records: [baselineRecord],
            total_count: 1,
            next_cursor: null,
          },
          events: {
            source_id: "src_burs",
            events: [],
            total_count: 0,
            next_cursor: null,
          },
        },
      },
    });

    render(<App invalidationDebounceMs={0} now={FIXED_NOW} />);

    await waitFor(() => {
      expect(
        within(screen.getByRole("table")).getByText("Lisansüstü Robotik Bursu"),
      ).toBeInTheDocument();
    });
    expect(
      screen.getByRole("tab", { name: /Değişiklikler/ }),
    ).toHaveTextContent("0");

    // Backend completes a new run and SSE broadcasts run.finished
    const nextSummary = makeSummary({
      source_id: "src_burs",
      active_record_count: 2,
      last_run_at: T_V2,
      last_healthy_at: T_V2,
    });
    harness.setSources([nextSummary]);
    harness.setSourceState("src_burs", {
      detail: makeDetail({
        ...nextSummary,
        latest_run_summary: {
          new_count: 1,
          changed_count: 0,
          gone_count: 0,
          total_events: 1,
        },
      }),
      records: {
        source_id: "src_burs",
        is_stale: false,
        records: [
          makeRecord({
            record_key: "SCH-2026-07",
            data: {
              id: "SCH-2026-07",
              title: "Kuantum Ağları Bursu",
              deadline: "2026-12-15",
              stipend: 2600,
              url: "http://127.0.0.1:8765/announcements/SCH-2026-07",
            },
            status: "active",
            first_seen: T_V2,
            last_seen: T_V2,
          }),
          baselineRecord,
        ],
        total_count: 2,
        next_cursor: null,
      },
      events: {
        source_id: "src_burs",
        events: [
          makeEvent({
            event_id: "evt_live_01",
            run_id: "run_live_v2",
            record_key: "SCH-2026-07",
            kind: "new",
            changed_fields: [],
            before: null,
            after: {
              id: "SCH-2026-07",
              title: "Kuantum Ağları Bursu",
              deadline: "2026-12-15",
              stipend: 2600,
            },
            created_at: T_V2,
          }),
        ],
        total_count: 1,
        next_cursor: null,
      },
    });

    act(() => {
      harness.eventSources[0]?.emitOpen();
      harness.eventSources[0]?.emitEvent({
        v: 1,
        event_id: "01JFA000000000000000000901",
        ts: T_V2,
        radar_id: null,
        source_id: "src_burs",
        run_id: "run_live_v2",
        type: "run.finished",
        payload: {
          status: "ok",
          records_extracted: 2,
          changes_detected: 1,
          health_state: "healthy",
          is_stale: false,
          duration_ms: 63,
        },
      });
    });

    await waitFor(() => {
      expect(
        within(screen.getByRole("table")).getByText("Kuantum Ağları Bursu"),
      ).toBeInTheDocument();
      expect(
        screen.getByRole("tab", { name: /Kayıtlar/ }),
      ).toHaveTextContent("2");
      expect(
        screen.getByRole("tab", { name: /Değişiklikler/ }),
      ).toHaveTextContent("1");
    });
  });

  it("shows SSE disconnect banner while keeping table readable and performs full reconnect refetch with zero lost changes", async () => {
    const fixture = buildStandardV2Fixture();
    const harness = createMockBackend(fixture);

    render(<App invalidationDebounceMs={0} now={FIXED_NOW} />);

    await waitFor(() => {
      expect(
        within(screen.getByRole("table")).getByText("Lisansüstü Robotik Bursu"),
      ).toBeInTheDocument();
    });

    // Connect then disconnect SSE
    act(() => {
      harness.eventSources[0]?.emitOpen();
      harness.eventSources[0]?.emitError(EVENT_SOURCE_CONNECTING);
    });

    const topbar = screen.getByRole("banner");
    expect(within(topbar).getByRole("status")).toHaveTextContent(
      "Bağlantı kesildi",
    );
    expect(screen.getByText(/Canlı güncelleme durdu\./)).toBeInTheDocument();
    // Table remains readable during outage
    expect(
      within(screen.getByRole("table")).getByText("Lisansüstü Robotik Bursu"),
    ).toBeInTheDocument();

    // Meanwhile, a change occurs on the backend while SSE is disconnected
    const postOutageSummary = makeSummary({
      source_id: "src_burs",
      active_record_count: 4,
      last_run_at: T_V3,
      last_healthy_at: T_V3,
    });
    harness.setSources([postOutageSummary]);
    harness.setSourceState("src_burs", {
      detail: makeDetail({
        ...postOutageSummary,
        latest_run_summary: {
          new_count: 1,
          changed_count: 0,
          gone_count: 0,
          total_events: 1,
        },
      }),
      records: {
        source_id: "src_burs",
        is_stale: false,
        records: [
          makeRecord({
            record_key: "SCH-2026-10",
            data: {
              id: "SCH-2026-10",
              title: "Kesinti Sırasında Gelen Burs",
              deadline: "2026-12-30",
              stipend: 3400,
              url: "http://127.0.0.1:8765/announcements/SCH-2026-10",
            },
            status: "active",
            first_seen: T_V3,
            last_seen: T_V3,
          }),
          ...fixture.bySource["src_burs"]!.records.records,
        ],
        total_count: 5,
        next_cursor: null,
      },
      events: {
        source_id: "src_burs",
        events: [
          makeEvent({
            event_id: "evt_missed_10",
            run_id: "run_v3",
            record_key: "SCH-2026-10",
            kind: "new",
            changed_fields: [],
            before: null,
            after: {
              id: "SCH-2026-10",
              title: "Kesinti Sırasında Gelen Burs",
              deadline: "2026-12-30",
              stipend: 3400,
            },
            created_at: T_V3,
          }),
        ],
        total_count: 1,
        next_cursor: null,
      },
    });

    // Reconnect triggers full REST refetch -> zero lost changes
    act(() => {
      harness.eventSources[0]?.emitOpen();
    });

    await waitFor(() => {
      expect(within(topbar).getByRole("status")).toHaveTextContent("Canlı");
      expect(
        screen.queryByText(/Canlı güncelleme durdu\./),
      ).not.toBeInTheDocument();
      expect(
        within(screen.getByRole("table")).getByText(
          "Kesinti Sırasında Gelen Burs",
        ),
      ).toBeInTheDocument();
    });
  });

  it("renders key-drift, suspect, bulk-rotation (with Kayıtları gör jump), fetch-error, pre-first-run, empty-workspace, and API error retry states", async () => {
    // 1. Key drift
    const keyDriftSummary = makeSummary({
      source_id: "src_drift",
      name: "Burs duyuruları",
      health_state: "needs_attention",
      is_stale: true,
      last_run_at: T_V3,
      last_healthy_at: T_V2,
      last_run_status: "needs_attention",
    });
    createMockBackend({
      sources: [keyDriftSummary],
      bySource: {
        src_drift: {
          detail: makeDetail(keyDriftSummary),
          records: {
            source_id: "src_drift",
            is_stale: true,
            records: [makeRecord()],
            total_count: 1,
            next_cursor: null,
          },
          events: {
            source_id: "src_drift",
            events: [
              makeEvent({
                event_id: "evt_drift",
                source_id: "src_drift",
                run_id: "run_drift",
                record_key: null,
                kind: "incident",
                changed_fields: [],
                before: null,
                after: { reason: "key_drift" },
                quarantined: true,
                created_at: T_V3,
              }),
            ],
            total_count: 1,
            next_cursor: null,
          },
        },
      },
    });

    const firstRender = render(
      <App invalidationDebounceMs={0} now={FIXED_NOW} />,
    );
    await waitFor(() => {
      expect(
        screen.getByText(/Sitedeki tüm kayıt kimlikleri birden değişti\./),
      ).toBeInTheDocument();
    });
    expect(
      screen.getByRole("button", {
        name: "Güncel listeyi yeni başlangıç noktası yap",
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Bu kayıtlar .* son sağlıklı kontrolden/),
    ).toBeInTheDocument();
    firstRender.unmount();

    // 2. Suspect / silent empty
    const suspectSummary = makeSummary({
      source_id: "src_suspect",
      health_state: "suspect",
      is_stale: true,
      consecutive_suspect_runs: 1,
      last_run_at: T_V3,
      last_healthy_at: T_V2,
      last_run_status: "quarantined",
    });
    createMockBackend({
      sources: [suspectSummary],
      bySource: {
        src_suspect: {
          detail: makeDetail(suspectSummary),
          records: {
            source_id: "src_suspect",
            is_stale: true,
            records: [makeRecord()],
            total_count: 1,
            next_cursor: null,
          },
          events: {
            source_id: "src_suspect",
            events: [],
            total_count: 0,
            next_cursor: null,
          },
        },
      },
    });

    const secondRender = render(
      <App invalidationDebounceMs={0} now={FIXED_NOW} />,
    );
    await waitFor(() => {
      expect(screen.getByText(/bu 1\.'si\./)).toBeInTheDocument();
    });
    expect(screen.getByText("Bayat")).toBeInTheDocument();
    secondRender.unmount();

    // 3. Bulk rotation -> quiet card in Değişiklikler + Kayıtları gör jumps back to Kayıtlar
    const bulkSummary = makeSummary({
      source_id: "src_bulk",
      health_state: "healthy",
      is_stale: false,
      last_run_at: T_V3,
      last_healthy_at: T_V3,
      last_run_status: "ok",
    });
    createMockBackend({
      sources: [bulkSummary],
      bySource: {
        src_bulk: {
          detail: makeDetail(bulkSummary),
          records: {
            source_id: "src_bulk",
            is_stale: false,
            records: [makeRecord()],
            total_count: 1,
            next_cursor: null,
          },
          events: {
            source_id: "src_bulk",
            events: [
              makeEvent({
                event_id: "evt_bulk",
                source_id: "src_bulk",
                run_id: "run_bulk",
                record_key: null,
                kind: "bulk_summary",
                changed_fields: [],
                before: null,
                after: { gone_count: 6, new_count: 6, changed_count: 0 },
                created_at: T_V3,
              }),
            ],
            total_count: 1,
            next_cursor: null,
          },
        },
      },
    });

    const thirdRender = render(
      <App invalidationDebounceMs={0} now={FIXED_NOW} />,
    );
    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Burs duyuruları" }),
      ).toBeInTheDocument();
    });
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: /Değişiklikler/ }));
    // The feed renders after the tab switch; wait for it instead of racing the render.
    expect(
      await screen.findByText("Liste baştan yenilendi"),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Kayıtları gör" }));
    const bulkRecordsTab = screen.getByRole("tab", { name: /Kayıtlar/ });
    expect(bulkRecordsTab).toHaveAttribute("aria-selected", "true");
    expect(document.activeElement).toBe(bulkRecordsTab);
    thirdRender.unmount();

    // 4. Fetch error -> Kontrol başarısız beside preserved Sağlıklı + sanitized error line
    const fetchErrSummary = makeSummary({
      source_id: "src_fetch_err",
      health_state: "healthy",
      is_stale: false,
      last_run_at: T_V3,
      last_healthy_at: T_V2,
      last_run_status: "fetch_error",
    });
    createMockBackend({
      sources: [fetchErrSummary],
      bySource: {
        src_fetch_err: {
          detail: makeDetail({
            ...fetchErrSummary,
            last_error_message:
              "ConnectTimeout:\n127.0.0.1:8765 10 sn içinde yanıt vermedi",
          }),
          records: {
            source_id: "src_fetch_err",
            is_stale: false,
            records: [makeRecord()],
            total_count: 1,
            next_cursor: null,
          },
          events: {
            source_id: "src_fetch_err",
            events: [],
            total_count: 0,
            next_cursor: null,
          },
        },
      },
    });

    const fourthRender = render(
      <App invalidationDebounceMs={0} now={FIXED_NOW} />,
    );
    await waitFor(() => {
      expect(
        screen.getByText(/Son kontrolde siteye ulaşılamadı\./),
      ).toBeInTheDocument();
    });
    expect(
      screen.getByText(
        "ConnectTimeout: 127.0.0.1:8765 10 sn içinde yanıt vermedi",
      ),
    ).toBeInTheDocument();
    expect(screen.getByText("Kontrol başarısız")).toBeInTheDocument();
    expect(screen.getByText("Sağlıklı")).toBeInTheDocument();
    fourthRender.unmount();

    // 5. Pre-first-run empty
    const preFirstRunSummary = makeSummary({
      source_id: "src_idle",
      name: "Bölüm ilanları",
      baseline_established: false,
      active_record_count: 0,
      last_run_at: null,
      last_healthy_at: null,
      last_run_status: null,
    });
    createMockBackend({
      sources: [preFirstRunSummary],
      bySource: {
        src_idle: {
          detail: makeDetail(preFirstRunSummary),
          records: {
            source_id: "src_idle",
            is_stale: false,
            records: [],
            total_count: 0,
            next_cursor: null,
          },
          events: {
            source_id: "src_idle",
            events: [],
            total_count: 0,
            next_cursor: null,
          },
        },
      },
    });

    const fifthRender = render(
      <App invalidationDebounceMs={0} now={FIXED_NOW} />,
    );
    await waitFor(() => {
      expect(
        screen.getByText(/Bu kaynakta henüz kayıt yok\./),
      ).toBeInTheDocument();
    });
    expect(
      screen.getAllByRole("button", { name: "Şimdi kontrol et" }).length,
    ).toBeGreaterThanOrEqual(1);
    fifthRender.unmount();

    // 6. Empty workspace (sources: [])
    createMockBackend({ sources: [], bySource: {} });
    const sixthRender = render(
      <App invalidationDebounceMs={0} now={FIXED_NOW} />,
    );
    await waitFor(() => {
      expect(
        screen.getByText(/Henüz izlenen kaynak yok/i),
      ).toBeInTheDocument();
    });
    sixthRender.unmount();

    // 7. Initial REST error with Tekrar dene retry recovery
    const eventSources: MockEventSource[] = [];
    class RetryEventSource extends MockEventSource {
      constructor(url: string) {
        super(url);
        eventSources.push(this);
      }
    }
    vi.stubGlobal("EventSource", RetryEventSource);

    let failedOnce = false;
    const retryFetch = vi.fn<typeof fetch>(async () => {
      if (!failedOnce) {
        failedOnce = true;
        return makeJsonResponse({ detail: "Sunucu geçici olarak kapalı" }, 503);
      }
      return makeJsonResponse([]);
    });
    vi.stubGlobal("fetch", retryFetch);

    render(<App invalidationDebounceMs={0} now={FIXED_NOW} />);
    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Sunucu geçici olarak kapalı",
      );
    });
    fireEvent.click(screen.getByRole("button", { name: "Tekrar dene" }));
    await waitFor(() => {
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
      expect(
        screen.getByText(/Henüz izlenen kaynak yok/i),
      ).toBeInTheDocument();
    });
  });
});

describe("App M2c Explore & Graduation integration", () => {
  const EXPLORE_SCHEMA: RecordSchema = {
    fields: [
      { name: "id", type: "str", required: true, track_changes: true, label: "İlan No" },
      { name: "title", type: "str", required: true, track_changes: true, label: "Burs Adı" },
      { name: "stipend", type: "int", required: false, track_changes: true, label: "Aylık Tutar" },
      { name: "views", type: "int", required: false, track_changes: false, label: "Görüntülenme" },
      { name: "url", type: "url", required: false, track_changes: true, label: "Bağlantı" },
    ],
  };

  function makeExploreSession(
    overrides: Partial<ExploreSessionDTO> = {},
  ): ExploreSessionDTO {
    return {
      session_id: "exp_01",
      source_id: "src_new_burs",
      state: "running",
      goal: "Burs başlıkları ve aylık tutarlar",
      feedback_note: null,
      confirm_schema_reset: false,
      snapshot_bundle_id: null,
      candidate_spec: null,
      preview_records: [],
      preview_record_count: 0,
      explorer_model: "test-explorer-model",
      turns_used: 1,
      total_tokens: 420,
      failure_reason: null,
      started_at: T_V2,
      finished_at: null,
      updated_at: T_V2,
      ...overrides,
    };
  }

  it("runs full M2c flow: + Kaynak ekle -> explore.updated (running -> awaiting_approval) -> Onayla -> Doğrulama 0/2 -> 1/2 -> Yapay zekâsız ($0)", async () => {
    const startRequests: unknown[] = [];
    const approveRequests: string[] = [];

    const existingSummary = makeSummary({
      source_id: "src_existing",
      name: "Mevcut kaynak",
      extractor_kind: "builtin",
      graduation_state: "scripted",
    });

    const newExploringSummary = makeSummary({
      source_id: "src_new_burs",
      name: "Üniversite Burs Duyuruları",
      seed_url: "https://burs.example.edu.tr/duyurular",
      active_spec_version: null,
      extractor_kind: null,
      graduation_state: "exploring",
      health_state: "healthy",
      is_stale: false,
      baseline_established: false,
      active_record_count: 0,
      probation_verified_runs: 0,
      probation_required_runs: 2,
      latest_explore_state: "running",
      last_run_at: null,
      last_healthy_at: null,
      last_run_status: null,
    });

    const runningSession = makeExploreSession({
      session_id: "exp_01",
      source_id: "src_new_burs",
      state: "running",
      turns_used: 1,
      total_tokens: 420,
    });

    const awaitingSummary: SourceSummaryDTO = {
      ...newExploringSummary,
      latest_explore_state: "awaiting_approval",
    };

    const awaitingSession = makeExploreSession({
      session_id: "exp_01",
      source_id: "src_new_burs",
      state: "awaiting_approval",
      turns_used: 3,
      total_tokens: 1850,
      preview_record_count: 2,
      candidate_spec: {
        version: 1,
        record_schema: EXPLORE_SCHEMA,
        record_key: ["id"],
        expectations: {
          min_records: 1,
          can_be_empty: false,
          max_drop_ratio: 0.7,
          max_churn_ratio: 0.5,
          min_key_overlap: 0.6,
          min_fill_rate: 0.8,
        },
        extractor_kind: "code",
        fetch_tier: "static_http",
        domain_changed: false,
        candidate_seed_url: null,
        summary: "Ana tablodaki burs duyuruları id anahtarı ile çıkarıldı.",
      },
      preview_records: [
        {
          id: "BURS-101",
          title: "Mühendislik Başarı Bursu",
          stipend: 3500,
          views: 412,
          url: "https://burs.example.edu.tr/duyurular/101",
        },
        {
          id: "BURS-102",
          title: "Araştırma Görevlisi Desteği",
          stipend: 4200,
          views: 198,
          url: "https://burs.example.edu.tr/duyurular/102",
        },
      ],
    });

    const prob0Summary = makeSummary({
      source_id: "src_new_burs",
      name: "Üniversite Burs Duyuruları",
      seed_url: "https://burs.example.edu.tr/duyurular",
      active_spec_version: 1,
      extractor_kind: "code",
      graduation_state: "probation",
      health_state: "healthy",
      is_stale: false,
      baseline_established: false,
      active_record_count: 0,
      probation_verified_runs: 0,
      probation_required_runs: 2,
      latest_explore_state: "approved",
      last_run_at: null,
      last_healthy_at: null,
      last_run_status: null,
    });
    const prob0Detail = makeDetail({
      ...prob0Summary,
      record_schema: EXPLORE_SCHEMA,
      record_key: ["id"],
      schema_locked: true,
    });

    const prob1Summary: SourceSummaryDTO = {
      ...prob0Summary,
      baseline_established: true,
      active_record_count: 2,
      probation_verified_runs: 1,
      last_run_at: T_V2,
      last_healthy_at: T_V2,
      last_run_status: "ok",
    };
    const prob1Detail = makeDetail({
      ...prob1Summary,
      record_schema: EXPLORE_SCHEMA,
      record_key: ["id"],
      schema_locked: true,
    });

    const scriptedCodeSummary: SourceSummaryDTO = {
      ...prob1Summary,
      graduation_state: "scripted",
      probation_verified_runs: 2,
      last_run_at: T_V3,
      last_healthy_at: T_V3,
    };
    const scriptedCodeDetail = makeDetail({
      ...scriptedCodeSummary,
      record_schema: EXPLORE_SCHEMA,
      record_key: ["id"],
      schema_locked: true,
    });

    const approvedRecords: RecordDTO[] = [
      makeRecord({
        record_key: "BURS-101",
        data: {
          id: "BURS-101",
          title: "Mühendislik Başarı Bursu",
          stipend: 3500,
          views: 412,
          url: "https://burs.example.edu.tr/duyurular/101",
        },
        first_seen: T_V2,
        last_seen: T_V2,
      }),
    ];

    const harness = createMockBackend({
      sources: [existingSummary],
      bySource: {
        src_existing: {
          detail: makeDetail(existingSummary),
          records: {
            source_id: "src_existing",
            is_stale: false,
            records: [makeRecord()],
            total_count: 1,
            next_cursor: null,
          },
          events: {
            source_id: "src_existing",
            events: [],
            total_count: 0,
            next_cursor: null,
          },
        },
      },
      handlers: {
        onStartExplore: (body) => {
          startRequests.push(body);
          harness.setSources([existingSummary, newExploringSummary]);
          harness.setSourceState("src_new_burs", {
            detail: makeDetail({
              ...newExploringSummary,
              record_schema: null,
              record_key: [],
              schema_locked: false,
            }),
            exploreSession: runningSession,
            records: {
              source_id: "src_new_burs",
              is_stale: false,
              records: [],
              total_count: 0,
              next_cursor: null,
            },
            events: {
              source_id: "src_new_burs",
              events: [],
              total_count: 0,
              next_cursor: null,
            },
          });
          const payload: ExploreStartResponse = {
            source: newExploringSummary,
            session: runningSession,
          };
          return makeJsonResponse(payload, 202);
        },
        onApproveSession: (sessionId) => {
          approveRequests.push(sessionId);
          const approvedSession: ExploreSessionDTO = {
            ...awaitingSession,
            state: "approved",
          };
          harness.setSources([existingSummary, prob0Summary]);
          harness.setSourceState("src_new_burs", {
            detail: prob0Detail,
            exploreSession: approvedSession,
            records: {
              source_id: "src_new_burs",
              is_stale: false,
              records: [],
              total_count: 0,
              next_cursor: null,
            },
            events: {
              source_id: "src_new_burs",
              events: [],
              total_count: 0,
              next_cursor: null,
            },
          });
          const response: ExploreApproveResponse = {
            source: prob0Detail,
            session: approvedSession,
          };
          return makeJsonResponse(response, 200);
        },
      },
    });

    const { container } = render(
      <App invalidationDebounceMs={0} now={FIXED_NOW} />,
    );

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Mevcut kaynak" }),
      ).toBeInTheDocument();
    });

    act(() => {
      harness.eventSources[0]?.emitOpen();
    });

    // Step 1: Click + Kaynak ekle in desktop sidebar
    const sidebar = screen.getByRole("complementary", { name: "Gezinme" });
    fireEvent.click(within(sidebar).getByRole("button", { name: "Kaynak ekle" }));

    expect(
      screen.getByRole("heading", { level: 1, name: "Yeni kaynak ekle" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("banner")).toHaveTextContent("Yeni kaynak ekle");

    // Step 2: Fill form and submit
    fireEvent.change(screen.getByLabelText("Kaynak adı"), {
      target: { value: "Üniversite Burs Duyuruları" },
    });
    fireEvent.change(screen.getByLabelText("Sayfa adresi"), {
      target: { value: "https://burs.example.edu.tr/duyurular" },
    });
    fireEvent.change(screen.getByLabelText("Ne takip edilsin? (isteğe bağlı)"), {
      target: { value: "Burs başlıkları ve aylık tutarlar" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Sayfayı incele" }));

    // Step 3: Running explore workspace shown, Şimdi kontrol et hidden (C5), no empty Kayıtlar tabs
    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Üniversite Burs Duyuruları" }),
      ).toBeInTheDocument();
      expect(screen.getByText("Sayfa inceleniyor")).toBeInTheDocument();
    });
    expect(startRequests).toEqual([
      {
        name: "Üniversite Burs Duyuruları",
        seed_url: "https://burs.example.edu.tr/duyurular",
        goal: "Burs başlıkları ve aylık tutarlar",
        fetch_tier: null,
      },
    ]);
    expect(screen.getByText(/Tur 1\/8 · 420 token/)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Şimdi kontrol et" })).toBeNull();
    expect(screen.queryByRole("tablist")).toBeNull();

    // Step 4: Live explore.updated (running turn 2 -> awaiting_approval)
    act(() => {
      harness.eventSources[0]?.emitEvent({
        v: 1,
        event_id: "01JFA000000000000000001001",
        ts: T_V2,
        radar_id: null,
        source_id: "src_new_burs",
        run_id: null,
        type: "explore.updated",
        payload: {
          session_id: "exp_01",
          state: "running",
          turns_used: 2,
          total_tokens: 910,
          preview_record_count: 0,
          failure_reason: null,
        },
      });
    });
    expect(screen.getByText(/Tur 2\/8 · 910 token/)).toBeInTheDocument();

    // Backend transitions to awaiting_approval and broadcasts SSE
    harness.setSources([existingSummary, awaitingSummary]);
    harness.setSourceState("src_new_burs", {
      detail: makeDetail({
        ...awaitingSummary,
        record_schema: null,
        record_key: [],
        schema_locked: false,
      }),
      exploreSession: awaitingSession,
      records: {
        source_id: "src_new_burs",
        is_stale: false,
        records: [],
        total_count: 0,
        next_cursor: null,
      },
      events: {
        source_id: "src_new_burs",
        events: [],
        total_count: 0,
        next_cursor: null,
      },
    });

    act(() => {
      harness.eventSources[0]?.emitEvent({
        v: 1,
        event_id: "01JFA000000000000000001002",
        ts: T_V2,
        radar_id: null,
        source_id: "src_new_burs",
        run_id: null,
        type: "explore.updated",
        payload: {
          session_id: "exp_01",
          state: "awaiting_approval",
          turns_used: 3,
          total_tokens: 1850,
          preview_record_count: 2,
          failure_reason: null,
        },
      });
    });

    await waitFor(() => {
      expect(screen.getByText("Çıkarılan Örnek Kayıtlar")).toBeInTheDocument();
    });
    expect(screen.getByText(/kayıtlar bunlar mı/)).toBeInTheDocument();
    expect(screen.getByText("Modelin notunu göster")).toBeInTheDocument();
    expect(
      screen.getByText("Ana tablodaki burs duyuruları id anahtarı ile çıkarıldı."),
    ).toBeInTheDocument();
    expect(
      within(screen.getByRole("table")).getByText("Mühendislik Başarı Bursu"),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Şimdi kontrol et" })).toBeNull();

    // Step 5: Approve preview -> Doğrulama 0/2 banner & header badge
    fireEvent.click(
      screen.getByRole("button", { name: "Onayla ve izlemeyi başlat" }),
    );

    await waitFor(() => {
      expect(
        container.querySelector('[data-banner="probation"]'),
      ).toHaveTextContent("Doğrulama 0/2");
    });
    expect(approveRequests).toEqual(["exp_01"]);
    expect(
      container.querySelector('[data-graduation-badge="probation"]'),
    ).toHaveTextContent("Doğrulama 0/2");
    expect(
      screen.getAllByRole("button", { name: "Şimdi kontrol et" }).length,
    ).toBeGreaterThanOrEqual(1);

    // Step 6: Live graduation.changed -> Doğrulama 1/2
    harness.setSources([existingSummary, prob1Summary]);
    harness.setSourceState("src_new_burs", {
      detail: prob1Detail,
      records: {
        source_id: "src_new_burs",
        is_stale: false,
        records: approvedRecords,
        total_count: 1,
        next_cursor: null,
      },
      events: {
        source_id: "src_new_burs",
        events: [],
        total_count: 0,
        next_cursor: null,
      },
    });
    act(() => {
      harness.eventSources[0]?.emitEvent({
        v: 1,
        event_id: "01JFA000000000000000001003",
        ts: T_V2,
        radar_id: null,
        source_id: "src_new_burs",
        run_id: "run_prob_1",
        type: "graduation.changed",
        payload: {
          previous_state: "probation",
          new_state: "probation",
          probation_verified_runs: 1,
          probation_required_runs: 2,
          reason: "verified",
        },
      });
    });

    await waitFor(() => {
      expect(
        container.querySelector('[data-banner="probation"]'),
      ).toHaveTextContent("Doğrulama 1/2");
      expect(
        container.querySelector('[data-graduation-badge="probation"]'),
      ).toHaveTextContent("Doğrulama 1/2");
    });

    // Step 7: Live graduation.changed -> scripted + code -> Yapay zekâsız ($0) & probation banner removed
    harness.setSources([existingSummary, scriptedCodeSummary]);
    harness.setSourceState("src_new_burs", {
      detail: scriptedCodeDetail,
      records: {
        source_id: "src_new_burs",
        is_stale: false,
        records: approvedRecords,
        total_count: 1,
        next_cursor: null,
      },
      events: {
        source_id: "src_new_burs",
        events: [],
        total_count: 0,
        next_cursor: null,
      },
    });
    act(() => {
      harness.eventSources[0]?.emitEvent({
        v: 1,
        event_id: "01JFA000000000000000001004",
        ts: T_V3,
        radar_id: null,
        source_id: "src_new_burs",
        run_id: "run_prob_2",
        type: "graduation.changed",
        payload: {
          previous_state: "probation",
          new_state: "scripted",
          probation_verified_runs: 2,
          probation_required_runs: 2,
          reason: "graduated",
        },
      });
    });

    await waitFor(() => {
      expect(
        container.querySelector('[data-graduation-badge="scripted"]'),
      ).toHaveTextContent("Yapay zekâsız ($0)");
      expect(container.querySelector('[data-banner="probation"]')).toBeNull();
    });
  });

  it("enforces strict D2: builtin scripted source does NOT render Yapay zekâsız ($0)", async () => {
    const builtinSummary = makeSummary({
      source_id: "src_builtin",
      name: "Yerleşik kaynak",
      extractor_kind: "builtin",
      graduation_state: "scripted",
    });

    createMockBackend({
      sources: [builtinSummary],
      bySource: {
        src_builtin: {
          detail: makeDetail(builtinSummary),
          records: {
            source_id: "src_builtin",
            is_stale: false,
            records: [makeRecord()],
            total_count: 1,
            next_cursor: null,
          },
          events: {
            source_id: "src_builtin",
            events: [],
            total_count: 0,
            next_cursor: null,
          },
        },
      },
    });

    const { container } = render(
      <App invalidationDebounceMs={0} now={FIXED_NOW} />,
    );

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Yerleşik kaynak" }),
      ).toBeInTheDocument();
    });

    expect(container.querySelector("[data-graduation-badge]")).toBeNull();
    expect(container.textContent).not.toContain("Yapay zekâsız ($0)");
    expect(container.querySelector('[data-banner="probation"]')).toBeNull();
  });

  it("enforces C5 across exploring sub-states and preserves read-only Kayıtlar below Canary failure diff_table", async () => {
    // 1. Brand-new failed exploring source (active_spec_version === null): hides Şimdi kontrol et & tabs
    const failedSummary = makeSummary({
      source_id: "src_failed_new",
      name: "Hatalı yeni kaynak",
      active_spec_version: null,
      extractor_kind: null,
      graduation_state: "exploring",
      latest_explore_state: "failed",
      baseline_established: false,
      active_record_count: 0,
      last_run_at: null,
      last_healthy_at: null,
      last_run_status: null,
    });
    const failedSession = makeExploreSession({
      session_id: "exp_fail",
      source_id: "src_failed_new",
      state: "failed",
      failure_reason: "sandbox dry-run returned zero records",
    });

    const canaryFailure: ProbationVerificationDTO = {
      verification_id: "ver_fail_01",
      source_id: "src_canary_ret",
      spec_version: 1,
      run_id: "run_canary_fail",
      bundle_id: "bnd_01",
      record_set_fingerprint: "fp_abc",
      outcome: "failed",
      overlap_score: 0.4,
      grounded_canary_count: 2,
      canary_model: "canary-model",
      used_distinct_model: true,
      llm_calls: 1,
      total_tokens: 900,
      diff_table: [
        {
          key: "SCH-2026-01",
          field: "stipend",
          canary_value: 2500,
          extractor_value: 2200,
          status: "mismatch",
        },
      ],
      detail: "Stipend mismatch on SCH-2026-01",
      created_at: T_V3,
    };

    const canaryReturnSummary = makeSummary({
      source_id: "src_canary_ret",
      name: "Canary dönüş kaynağı",
      active_spec_version: 1,
      extractor_kind: "code",
      graduation_state: "exploring",
      latest_explore_state: null,
      active_record_count: 1,
      last_run_at: T_V3,
      last_healthy_at: T_V2,
      last_run_status: "ok",
    });

    createMockBackend({
      sources: [failedSummary, canaryReturnSummary],
      bySource: {
        src_failed_new: {
          detail: makeDetail({
            ...failedSummary,
            record_schema: null,
            record_key: [],
            schema_locked: false,
          }),
          exploreSession: failedSession,
          records: {
            source_id: "src_failed_new",
            is_stale: false,
            records: [],
            total_count: 0,
            next_cursor: null,
          },
          events: {
            source_id: "src_failed_new",
            events: [],
            total_count: 0,
            next_cursor: null,
          },
        },
        src_canary_ret: {
          detail: makeDetail({
            ...canaryReturnSummary,
            schema_locked: true,
            latest_probation_failure: canaryFailure,
          }),
          exploreSession: null,
          probation: {
            source_id: "src_canary_ret",
            active_spec_version: 1,
            graduation_state: "exploring",
            probation_verified_runs: 0,
            probation_required_runs: 2,
            verifications: [canaryFailure],
            latest_failure: canaryFailure,
          },
          records: {
            source_id: "src_canary_ret",
            is_stale: false,
            records: [makeRecord({ record_key: "SCH-2026-01" })],
            total_count: 1,
            next_cursor: null,
          },
          events: {
            source_id: "src_canary_ret",
            events: [],
            total_count: 0,
            next_cursor: null,
          },
        },
      },
    });

    render(<App invalidationDebounceMs={0} now={FIXED_NOW} />);

    // Brand-new failed exploring source
    await waitFor(() => {
      expect(
        screen.getByText(/Sayfa incelemesi tamamlanamadı\./),
      ).toBeInTheDocument();
    });
    expect(
      screen.queryByRole("button", { name: /Şimdi kontrol et|Kontrol ediliyor/ }),
    ).toBeNull();
    expect(screen.queryByRole("tablist")).toBeNull();

    // Switch to Canary failure return source
    const sidebar = screen.getByRole("complementary", { name: "Gezinme" });
    fireEvent.click(
      within(sidebar).getByRole("button", { name: /Canary dönüş kaynağı/ }),
    );

    await waitFor(() => {
      expect(
        screen.getByText("Bağımsız Doğrulama Karşılaştırma Tablosu"),
      ).toBeInTheDocument();
    });

    // Strict C5: Şimdi kontrol et still hidden on Canary failure return
    expect(
      screen.queryByRole("button", { name: /Şimdi kontrol et|Kontrol ediliyor/ }),
    ).toBeNull();

    // Diff table rendered AND read-only Kayıtlar tab + records table preserved below!
    const tables = screen.getAllByRole("table");
    expect(tables).toHaveLength(2);
    expect(within(tables[0]!).getByText("Farklı")).toBeInTheDocument();
    expect(screen.getByRole("tablist")).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: /Kayıtlar/ })).toBeInTheDocument();
    expect(
      within(tables[1]!).getByText("Lisansüstü Robotik Bursu"),
    ).toBeInTheDocument();
  });

  it("renders sandbox_unavailable header badge and banner while preserving Sağlıklı", async () => {
    const sandboxSummary = makeSummary({
      source_id: "src_sandbox",
      name: "Sandbox kaynağı",
      extractor_kind: "code",
      graduation_state: "scripted",
      health_state: "healthy",
      is_stale: false,
      last_run_at: T_V3,
      last_healthy_at: T_V2,
      last_run_status: "sandbox_unavailable",
    });

    createMockBackend({
      sources: [sandboxSummary],
      bySource: {
        src_sandbox: {
          detail: makeDetail({
            ...sandboxSummary,
            last_error_message: "Docker daemon socket inaccessible",
          }),
          records: {
            source_id: "src_sandbox",
            is_stale: false,
            records: [makeRecord()],
            total_count: 1,
            next_cursor: null,
          },
          events: {
            source_id: "src_sandbox",
            events: [],
            total_count: 0,
            next_cursor: null,
          },
        },
      },
    });

    const { container } = render(
      <App invalidationDebounceMs={0} now={FIXED_NOW} />,
    );

    await waitFor(() => {
      expect(
        container.querySelector('[data-banner="sandbox-unavailable"]'),
      ).toBeInTheDocument();
    });

    expect(
      screen.getByText(/Docker sandbox ortamına ulaşılamadı\./),
    ).toBeInTheDocument();
    expect(
      screen.getByText("Docker daemon socket inaccessible"),
    ).toBeInTheDocument();
    expect(container.querySelector(".page-head .st.warn")).toHaveTextContent(
      "Sandbox erişilemiyor",
    );
    expect(container.querySelector(".page-head .st.ok")).toHaveTextContent(
      "Sağlıklı",
    );
  });

  it("deletes an unapproved exploring source and transitions cleanly to remaining source or empty workspace", async () => {
    const deletedIds: string[] = [];
    const unapprovedSummary = makeSummary({
      source_id: "src_unapproved",
      name: "Onaysız taslak",
      active_spec_version: null,
      extractor_kind: null,
      graduation_state: "exploring",
      latest_explore_state: "failed",
      baseline_established: false,
      active_record_count: 0,
      last_run_at: null,
      last_healthy_at: null,
      last_run_status: null,
    });
    const remainingSummary = makeSummary({
      source_id: "src_keep",
      name: "Kalan kaynak",
      extractor_kind: "builtin",
      graduation_state: "scripted",
    });

    const harness = createMockBackend({
      sources: [unapprovedSummary, remainingSummary],
      bySource: {
        src_unapproved: {
          detail: makeDetail({
            ...unapprovedSummary,
            record_schema: null,
            record_key: [],
            schema_locked: false,
          }),
          exploreSession: makeExploreSession({
            session_id: "exp_del",
            source_id: "src_unapproved",
            state: "failed",
            failure_reason: "Fetch returned HTTP 404",
          }),
          records: {
            source_id: "src_unapproved",
            is_stale: false,
            records: [],
            total_count: 0,
            next_cursor: null,
          },
          events: {
            source_id: "src_unapproved",
            events: [],
            total_count: 0,
            next_cursor: null,
          },
        },
        src_keep: {
          detail: makeDetail(remainingSummary),
          records: {
            source_id: "src_keep",
            is_stale: false,
            records: [makeRecord()],
            total_count: 1,
            next_cursor: null,
          },
          events: {
            source_id: "src_keep",
            events: [],
            total_count: 0,
            next_cursor: null,
          },
        },
      },
      handlers: {
        onDeleteSource: (sourceId) => {
          deletedIds.push(sourceId);
          harness.deleteSourceState(sourceId);
          return new Response(null, { status: 204 });
        },
      },
    });

    const firstRender = render(
      <App invalidationDebounceMs={0} now={FIXED_NOW} />,
    );

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Onaysız taslak" }),
      ).toBeInTheDocument();
    });

    // The session arrives after the heading and starts the two steps over.
    await waitFor(() => {
      expect(document.querySelector('[data-explore-state="failed"]')).not.toBeNull();
    });
    fireEvent.click(screen.getByRole("button", { name: "Kaynağı sil" }));
    fireEvent.click(await screen.findByRole("button", { name: "Silmek için yeniden basın" }));

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Kalan kaynak" }),
      ).toBeInTheDocument();
    });
    expect(deletedIds).toEqual(["src_unapproved"]);
    firstRender.unmount();

    // Now test deleting the ONLY source -> empty workspace with + Kaynak ekle CTA
    const soleHarness = createMockBackend({
      sources: [unapprovedSummary],
      bySource: {
        src_unapproved: {
          detail: makeDetail({
            ...unapprovedSummary,
            record_schema: null,
            record_key: [],
            schema_locked: false,
          }),
          exploreSession: makeExploreSession({
            session_id: "exp_del_sole",
            source_id: "src_unapproved",
            state: "failed",
            failure_reason: "Fetch returned HTTP 404",
          }),
          records: {
            source_id: "src_unapproved",
            is_stale: false,
            records: [],
            total_count: 0,
            next_cursor: null,
          },
          events: {
            source_id: "src_unapproved",
            events: [],
            total_count: 0,
            next_cursor: null,
          },
        },
      },
      handlers: {
        onDeleteSource: (sourceId) => {
          soleHarness.deleteSourceState(sourceId);
          return new Response(null, { status: 204 });
        },
      },
    });

    render(<App invalidationDebounceMs={0} now={FIXED_NOW} />);

    await waitFor(() => {
      expect(
        screen.getByRole("button", { name: "Kaynağı sil" }),
      ).toBeInTheDocument();
    });

    // The session arrives after the heading and starts the two steps over.
    await waitFor(() => {
      expect(document.querySelector('[data-explore-state="failed"]')).not.toBeNull();
    });
    fireEvent.click(screen.getByRole("button", { name: "Kaynağı sil" }));
    fireEvent.click(await screen.findByRole("button", { name: "Silmek için yeniden basın" }));

    await waitFor(() => {
      expect(
        screen.getByText(/Henüz izlenen kaynak yok/i),
      ).toBeInTheDocument();
    });

    // Empty workspace offers + Kaynak ekle CTA that opens ExploreCreatePanel
    const main = screen.getByRole("main");
    fireEvent.click(within(main).getByRole("button", { name: "Kaynak ekle" }));
    expect(
      screen.getByRole("heading", { level: 1, name: "Yeni kaynak ekle" }),
    ).toBeInTheDocument();
  });

  it("honors authoritative server latest_run_summary (m2) and keeps sync create errors inside ExploreCreatePanel only (D3)", async () => {
    const serverSummary: LatestRunSummaryDTO = {
      new_count: 30,
      changed_count: 25,
      gone_count: 10,
      total_events: 65,
    };
    const bigSummary = makeSummary({
      source_id: "src_big",
      name: "Büyük liste",
      active_record_count: 55,
      last_run_at: T_V2,
      last_healthy_at: T_V2,
    });

    createMockBackend({
      sources: [bigSummary],
      bySource: {
        src_big: {
          detail: makeDetail({
            ...bigSummary,
            latest_run_summary: serverSummary,
          }),
          records: {
            source_id: "src_big",
            is_stale: false,
            records: [makeRecord()],
            total_count: 55,
            next_cursor: "rec_next",
          },
          events: {
            source_id: "src_big",
            events: [
              makeEvent({
                event_id: "evt_sample_1",
                source_id: "src_big",
                kind: "new",
                created_at: T_V2,
              }),
            ],
            total_count: 65,
            next_cursor: "evt_next",
          },
        },
      },
      handlers: {
        onStartExplore: () =>
          makeJsonResponse(
            { detail: "Başka bir kaynak incelemesi zaten sürüyor" },
            409,
          ),
      },
    });

    render(<App invalidationDebounceMs={0} now={FIXED_NOW} />);

    // Authoritative server summary (65 events) wins over page-1 slice (1 event)
    await waitFor(() => {
      expect(
        screen.getByRole("button", {
          name: /Son kontrolde: 30 yeni · 25 değişti · 10 kaldırıldı/,
        }),
      ).toBeInTheDocument();
    });

    // Open create panel and trigger 409 sync error -> ONLY 1 alert (inline form alert, no duplicate fallback banner)
    const sidebar = screen.getByRole("complementary", { name: "Gezinme" });
    fireEvent.click(within(sidebar).getByRole("button", { name: "Kaynak ekle" }));
    fireEvent.change(screen.getByLabelText("Kaynak adı"), {
      target: { value: "Çakışan kaynak" },
    });
    fireEvent.change(screen.getByLabelText("Sayfa adresi"), {
      target: { value: "https://example.edu.tr/list" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Sayfayı incele" }));

    await waitFor(() => {
      const alerts = screen.getAllByRole("alert");
      expect(alerts).toHaveLength(1);
      expect(alerts[0]).toHaveTextContent(
        "Başka bir kaynak incelemesi zaten sürüyor",
      );
    });
    // Form preserves user inputs on sync error
    expect(screen.getByLabelText("Kaynak adı")).toHaveValue("Çakışan kaynak");
  });
});

describe("App M3 Radars, Analyst Briefs, Web Alerts, Schedule & Feedback integration", () => {
  const FORBIDDEN_EN_JARGON_RE =
    /\b(?:probation|canary|scripted|quarantined|fallback|batch|cursor|webhook|digest|polling|schema\s+lock|explorer|scheduler|analyst)\b/i;

  function makeBrief(overrides: Partial<BriefDTO> = {}): BriefDTO {
    return {
      brief_id: "brf_01",
      radar_id: "rad_burs",
      source_id: "src_burs",
      run_id: "run_v2",
      status: "ok",
      headline: "Kuantum bursu açıldı ve enerji desteği arttı",
      summary: "Burs duyuruları kaynağında iki önemli değişiklik saptandı.",
      items: [
        {
          source_id: "src_burs",
          record_key: "SCH-2026-07",
          event_id: "evt_new_07",
          title: "Kuantum Ağları Bursu",
          priority: "high",
          score: 0.94,
          reason: "Yeni açılan yüksek tutarlı burs programı.",
          url: "http://127.0.0.1:8765/announcements/SCH-2026-07",
        },
      ],
      source_ids: ["src_burs"],
      change_event_ids: ["evt_new_07", "evt_chg_02"],
      model_used: "openrouter/free-model",
      llm_calls: 1,
      total_tokens: 720,
      probation_badge: null,
      created_at: T_V3,
      ...overrides,
    };
  }

  function makeAlert(overrides: Partial<AlertDTO> = {}): AlertDTO {
    return {
      alert_id: "alt_01",
      brief_id: "brf_01",
      radar_id: "rad_burs",
      source_id: "src_burs",
      run_id: "run_v2",
      severity: "high",
      title: "Burs Radarı: Kuantum Ağları Bursu açıldı",
      body: "Yeni açılan Kuantum Ağları Bursu için son başvuru 15 Ara 2026.",
      links: [
        {
          source_id: "src_burs",
          record_key: "SCH-2026-07",
          label: "Kuantum Ağları Bursu",
          url: "http://127.0.0.1:8765/announcements/SCH-2026-07",
        },
        {
          source_id: "src_burs",
          record_key: "SCH-BAD",
          label: "Yasaklı bağlantı",
          url: "javascript:alert(1)",
        },
      ],
      probation_badge: null,
      read_at: null,
      created_at: T_V3,
      ...overrides,
    };
  }

  it("executes full M3 end-to-end flow: create Grup -> assign source -> 202 batch -> live analyst.completed SSE -> BriefCard & Uyarılar -> ScheduleBar -> Feedback submit/note/delete -> zero English jargon", async () => {
    const fixture = buildStandardV2Fixture();
    const createdRadars: RadarSummaryDTO[] = [];
    const schedulePatches: Array<{ sourceId: string; body: unknown }> = [];
    const submittedFeedbacks: unknown[] = [];
    const deletedFeedbackIds: string[] = [];

    const initialOlderBrief = makeBrief({
      brief_id: "brf_old",
      radar_id: null,
      status: "fallback_host",
      headline: "Önceki kontrol özeti",
      summary: "Önceki kontrolde bir kayıt güncellendi.",
      items: [],
      created_at: T_V2,
    });

    const page2Alert = makeAlert({
      alert_id: "alt_02",
      severity: "medium",
      title: "Burs Radarı: Temiz Enerji Desteği güncellendi",
      body: "Aylık burs tutarı 1.500 -> 1.850 olarak güncellendi.",
      links: [
        {
          source_id: "src_burs",
          record_key: "SCH-2026-02",
          label: "Temiz Enerji Araştırma Desteği",
          url: "http://127.0.0.1:8765/announcements/SCH-2026-02",
        },
      ],
      created_at: T_V2,
    });

    const harness = createMockBackend({
      ...fixture,
      radars: [],
      byRadar: {},
      briefs: [initialOlderBrief],
      alerts: [],
      alertsByCursor: {
        alt_cursor_2: {
          items: [page2Alert],
          unread_count: 1,
          next_cursor: null,
        },
      },
      handlers: {
        onCreateRadar: (body) => {
          const payload = body as {
            name: string;
            description: string;
            source_ids: string[];
          };
          const memberSources = fixture.sources
            .filter((s) => payload.source_ids.includes(s.source_id))
            .map((s) => ({ ...s, radar_id: "rad_burs" }));

          const updatedSources = fixture.sources.map((s) =>
            payload.source_ids.includes(s.source_id)
              ? { ...s, radar_id: "rad_burs" }
              : s,
          );
          harness.setSources(updatedSources);
          for (const src of updatedSources) {
            const existingState = fixture.bySource[src.source_id];
            if (existingState !== undefined) {
              existingState.detail = {
                ...existingState.detail,
                radar_id: src.radar_id,
              };
              harness.setSourceState(src.source_id, existingState);
            }
          }

          const summary: RadarSummaryDTO = {
            radar_id: "rad_burs",
            name: payload.name,
            description: payload.description,
            status: "active",
            enabled: true,
            batch_running: false,
            member_count: memberSources.length,
            unread_alert_count: 0,
            latest_brief_at: null,
            latest_brief_headline: null,
            created_at: T_V3,
            updated_at: T_V3,
          };
          const detail: RadarDetailDTO = {
            ...summary,
            sources: memberSources,
            recent_briefs: [],
          };
          createdRadars.push(summary);
          harness.setRadars([summary]);
          harness.setRadarDetail("rad_burs", detail);
          return makeJsonResponse(detail, 201);
        },
        onTriggerRadarRun: (radarId) => {
          const current = createdRadars[0]!;
          const runningSummary: RadarSummaryDTO = {
            ...current,
            batch_running: true,
          };
          const runningDetail: RadarDetailDTO = {
            ...runningSummary,
            sources: [{ ...fixture.sources[0]!, radar_id: "rad_burs" }],
            recent_briefs: [],
          };
          harness.setRadars([runningSummary]);
          harness.setRadarDetail(radarId, runningDetail);
          const response: RadarBatchStartResponse = {
            status: "accepted",
            radar_id: radarId,
            accepted_source_ids: ["src_burs"],
            skipped_source_ids: [],
            started_at: T_V3,
          };
          return makeJsonResponse(response, 202);
        },
        onUpdateSourceSchedule: (sourceId, body) => {
          schedulePatches.push({ sourceId, body });
          const patch = body as Record<string, unknown>;
          const st = fixture.bySource[sourceId]!;
          st.detail = {
            ...st.detail,
            ...(typeof patch["schedule_enabled"] === "boolean"
              ? {
                  schedule_enabled: patch["schedule_enabled"],
                  next_run_at: patch["schedule_enabled"]
                    ? "2026-12-10T11:30:00Z"
                    : null,
                }
              : {}),
            ...(typeof patch["schedule_interval_s"] === "number"
              ? { schedule_interval_s: patch["schedule_interval_s"] }
              : {}),
            ...(typeof patch["notify_on_gone"] === "boolean"
              ? { notify_on_gone: patch["notify_on_gone"] }
              : {}),
            ...("radar_id" in patch
              ? { radar_id: (patch["radar_id"] as string | null) ?? null }
              : {}),
          };
          harness.setSourceState(sourceId, st);
          harness.setSources(
            fixture.sources.map((s) =>
              s.source_id === sourceId
                ? {
                    ...s,
                    schedule_enabled: st.detail.schedule_enabled,
                    schedule_interval_s: st.detail.schedule_interval_s,
                    notify_on_gone: st.detail.notify_on_gone,
                    radar_id: st.detail.radar_id,
                    next_run_at: st.detail.next_run_at,
                  }
                : s,
            ),
          );
          return makeJsonResponse(st.detail);
        },
        onSubmitFeedback: (body) => {
          submittedFeedbacks.push(body);
          const payload = body as {
            source_id: string;
            record_key: string;
            vote: "up" | "down";
            note?: string | null;
            event_id?: string | null;
            brief_id?: string | null;
          };
          const saved: FeedbackDTO = {
            feedback_id: `fb_${payload.record_key}`,
            source_id: payload.source_id,
            record_key: payload.record_key,
            event_id: payload.event_id ?? null,
            brief_id: payload.brief_id ?? null,
            vote: payload.vote,
            note: payload.note ?? null,
            created_at: T_V3,
            updated_at: T_V3,
          };
          harness.setFeedback([saved]);
          return makeJsonResponse(saved);
        },
        onDeleteFeedback: (feedbackId) => {
          deletedFeedbackIds.push(feedbackId);
          harness.setFeedback([]);
          return new Response(null, { status: 204 });
        },
      },
    });

    const { container } = render(
      <App invalidationDebounceMs={0} now={FIXED_NOW} />,
    );

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Burs duyuruları" }),
      ).toBeInTheDocument();
    });

    // Only ONE single SSE connection shared between useSourceMonitor and useRadarsAndAlerts
    expect(harness.eventSources).toHaveLength(1);
    act(() => {
      harness.eventSources[0]?.emitOpen();
    });

    // D1: RecordsTable must have ZERO feedback controls
    const recordsTable = screen.getByRole("table");
    expect(
      within(recordsTable).queryByRole("group", {
        name: "İlgililik geri bildirimi",
      }),
    ).toBeNull();

    // Step 1: Open + Radar ekle in sidebar -> create Radar assigning src_burs
    const sidebar = screen.getByRole("complementary", { name: "Gezinme" });
    fireEvent.click(within(sidebar).getByRole("button", { name: "Grup ekle" }));

    expect(
      screen.getByRole("heading", { level: 1, name: "Yeni grup oluştur" }),
    ).toBeInTheDocument();
    fireEvent.change(screen.getByLabelText("Grup adı"), {
      target: { value: "Burs Radarı" },
    });
    fireEvent.change(screen.getByLabelText("Kısa açıklama (isteğe bağlı)"), {
      target: { value: "Önemli lisansüstü burs değişiklikleri" },
    });
    fireEvent.click(screen.getByLabelText("Burs duyuruları"));
    fireEvent.click(screen.getByRole("button", { name: "Grubu oluştur" }));

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Burs Radarı" }),
      ).toBeInTheDocument();
    });
    expect(createdRadars).toHaveLength(1);
    expect(
      within(sidebar).getByRole("button", { name: /Burs Radarı\s*\d/ }),
    ).toHaveAttribute("aria-current", "page");

    // Step 2: Trigger 202 Radar batch run
    fireEvent.click(screen.getByRole("button", { name: "Şimdi kontrol et" }));
    await waitFor(() => {
      expect(
        screen.getByRole("button", { name: "Kontrol sürüyor…" }),
      ).toBeDisabled();
    });

    // Step 3: Backend finishes Analyst -> emits live analyst.completed SSE on the SINGLE EventSource
    const liveBrief = makeBrief();
    const liveAlert = makeAlert();
    const updatedRadarSummary: RadarSummaryDTO = {
      ...createdRadars[0]!,
      batch_running: false,
      unread_alert_count: 2,
      latest_brief_at: T_V3,
      latest_brief_headline: liveBrief.headline,
    };
    const updatedRadarDetail: RadarDetailDTO = {
      ...updatedRadarSummary,
      sources: [{ ...fixture.sources[0]!, radar_id: "rad_burs" }],
      recent_briefs: [liveBrief],
    };
    harness.setRadars([updatedRadarSummary]);
    harness.setRadarDetail("rad_burs", updatedRadarDetail);
    harness.setBriefs([liveBrief, initialOlderBrief]);
    harness.setAlerts([liveAlert], "alt_cursor_2");

    act(() => {
      harness.eventSources[0]?.emitEvent({
        v: 1,
        event_id: "sse_analyst_01",
        type: "analyst.completed",
        ts: T_V3,
        source_id: "src_burs",
        radar_id: "rad_burs",
        run_id: "run_v2",
        payload: {
          brief_id: "brf_01",
          alert_id: "alt_01",
          status: "ok",
          headline: liveBrief.headline,
          item_count: 1,
          llm_calls: 1,
          total_tokens: 720,
        },
      });
    });

    // BriefCard ("Model özeti") & topbar Uyarılar unread badge update live!
    await waitFor(() => {
      expect(
        screen.getByText("Kuantum bursu açıldı ve enerji desteği arttı"),
      ).toBeInTheDocument();
      expect(screen.getByText("Model özeti")).toBeInTheDocument();
    });

    const inboxNav = container.querySelector<HTMLElement>("aside.sidebar nav.nav--primary")!;
    const alertsTopBtn = within(inboxNav).getByRole("button", {
      name: /Uyarılar, 1 okunmamış/,
    });
    expect(alertsTopBtn).toBeInTheDocument();

    // Zero English jargon in Radar view
    expect(container.textContent ?? "").not.toMatch(FORBIDDEN_EN_JARGON_RE);

    // Step 4: Open Uyarılar -> verify safe links (javascript: stripped), paginate, mark Okundu, open source
    fireEvent.click(alertsTopBtn);
    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Uyarılar" }),
      ).toBeInTheDocument();
    });

    // A row tells the change in one line; its links and actions come when it is opened.
    expect(screen.queryByRole("link", { name: "Kuantum Ağları Bursu" })).toBeNull();
    fireEvent.click(document.querySelector(".alert-card .row-opener")!);
    const verifiedLink = screen.getByRole("link", {
      name: "Kuantum Ağları Bursu",
    });
    expect(verifiedLink).toHaveAttribute(
      "href",
      "http://127.0.0.1:8765/announcements/SCH-2026-07",
    );
    expect(screen.queryByText("Yasaklı bağlantı")).not.toBeInTheDocument();

    // Cursor pagination loads page 2
    fireEvent.click(screen.getByRole("button", { name: "Daha fazla yükle" }));
    await waitFor(() => {
      expect(
        screen.getByText("Burs Radarı: Temiz Enerji Desteği güncellendi"),
      ).toBeInTheDocument();
    });

    // Mark first alert read
    const alertCard1 = container.querySelector<HTMLElement>(
      '[data-alert-id="alt_01"]',
    )!;
    fireEvent.click(within(alertCard1).getByRole("button", { name: "Okundu" }));
    await waitFor(() => {
      expect(alertCard1).toHaveAttribute("data-unread", "false");
    });

    // Jump back to source via Kaynağı aç
    fireEvent.click(
      within(alertCard1).getByRole("button", { name: "Kaynağı aç" }),
    );
    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Burs duyuruları" }),
      ).toBeInTheDocument();
    });

    // Step 5: automatic checks are switched on in the source's own settings tab
    fireEvent.click(screen.getByRole("tab", { name: /Kontrol ayarları/ }));
    const scheduleCheckbox = screen.getByLabelText("Otomatik kontrol");
    expect(scheduleCheckbox).not.toBeChecked();
    fireEvent.click(scheduleCheckbox);
    await waitFor(() => {
      expect(schedulePatches).toContainEqual({
        sourceId: "src_burs",
        body: { schedule_enabled: true },
      });
      expect(screen.getByLabelText("Otomatik kontrol")).toBeChecked();
    });

    fireEvent.click(screen.getByRole("tab", { name: /Kayıtlar/ }));

    // Step 6: Submit 👍 İlgili + optional note on BriefCard, then toggle off on ChangeFeed via DELETE /api/feedback/{id}
    // The reason and feedback sit under the changed record itself, not in a second list.
    const briefCard = container.querySelector<HTMLElement>(
      '.tbl tr[data-record-key="SCH-2026-07"]',
    )!;
    expect(
      container.querySelector('[data-brief-id="brf_01"] [data-record-key="SCH-2026-07"]'),
    ).toBeNull();
    fireEvent.click(within(briefCard).getByRole("button", { name: "İlgili" }));
    fireEvent.click(await waitFor(() => {
      const open = document.querySelector<HTMLElement>(".feedback-note-open");
      expect(open).not.toBeNull();
      return open!;
    }));
    await waitFor(() => {
      const noteInput = within(briefCard).getByPlaceholderText(
        "Kısa not (isteğe bağlı)…",
      );
      expect(noteInput).toBeInTheDocument();
      expect(noteInput).toBeEnabled();
    });
    // Flush passive FeedbackControls sync effect before typing a note
    await act(async () => {
      await Promise.resolve();
    });
    const briefNoteInput = within(briefCard).getByPlaceholderText(
      "Kısa not (isteğe bağlı)…",
    );
    fireEvent.change(briefNoteInput, { target: { value: "Mutlaka başvur" } });
    expect(briefNoteInput).toHaveValue("Mutlaka başvur");
    fireEvent.click(within(briefCard).getByRole("button", { name: "Kaydet" }));
    await waitFor(() => {
      expect(submittedFeedbacks).toContainEqual({
        source_id: "src_burs",
        record_key: "SCH-2026-07",
        vote: "up",
        note: "Mutlaka başvur",
        event_id: "evt_new_07",
        brief_id: "brf_01",
      });
    });

    // Switch to Değişiklikler tab -> same record shows active 👍 İlgili on ChangeFeed card, click toggles off via DELETE
    fireEvent.click(screen.getByRole("tab", { name: /Değişiklikler/ }));
    // The summary is told once, with the check it was written for.
    expect(container.querySelectorAll('[data-run-id="run_v2"] [data-brief-id="brf_01"]')).toHaveLength(1);
    const feedItem = container.querySelector<HTMLElement>(
      '[data-event-id="evt_new_07"]',
    )!;
    const feedUpBtn = within(feedItem).getByRole("button", { name: "İlgili" });
    expect(feedUpBtn).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(feedUpBtn);
    await waitFor(() => {
      expect(deletedFeedbackIds).toEqual(["fb_SCH-2026-07"]);
      expect(
        within(feedItem).getByRole("button", { name: "İlgili" }),
      ).toHaveAttribute("aria-pressed", "false");
    });

    // Step 7: Navigate back to Radar -> two-step D3 delete navigates cleanly back to source view
    fireEvent.click(within(sidebar).getByRole("button", { name: /Burs Radarı\s*\d/ }));
    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Burs Radarı" }),
      ).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("button", { name: "Diğer işlemler" }));
    fireEvent.click(screen.getByRole("button", { name: "Sil" }));
    expect(
      screen.getByText(/Bağlı kaynaklar ve kayıtlar korunur/),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Grubu sil" }));
    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Burs duyuruları" }),
      ).toBeInTheDocument();
    });

    // Final hygiene check: zero inline styles, zero English jargon, still single SSE connection
    expect(container.querySelectorAll("[style]")).toHaveLength(0);
    expect(container.textContent ?? "").not.toMatch(FORBIDDEN_EN_JARGON_RE);
    expect(harness.eventSources).toHaveLength(1);
  });

  it("never flashes radar-missing empty state while post-delete refresh fetches are in flight", async () => {
    const fixture = buildStandardV2Fixture();
    const radarSummary: RadarSummaryDTO = {
      radar_id: "rad_del",
      name: "Silinecek Grup",
      description: "Geçici grup",
      status: "active",
      enabled: true,
      batch_running: false,
      member_count: 1,
      unread_alert_count: 0,
      latest_brief_at: null,
      latest_brief_headline: null,
      created_at: T_V2,
      updated_at: T_V2,
    };
    const radarDetail: RadarDetailDTO = {
      ...radarSummary,
      sources: [fixture.sources[0]!],
      recent_briefs: [],
    };

    let deleteTriggered = false;
    let resolveDeferredRadars: ((res: Response) => void) | null = null;
    let resolveDeferredAlerts: ((res: Response) => void) | null = null;

    const harness = createMockBackend({
      ...fixture,
      radars: [radarSummary],
      byRadar: { rad_del: radarDetail },
      handlers: {
        onDeleteRadar: (radarId) => {
          deleteTriggered = true;
          harness.deleteRadarState(radarId);
          return new Response(null, { status: 204 });
        },
        onFetchRadars: () => {
          if (!deleteTriggered) {
            return makeJsonResponse({ radars: [radarSummary] });
          }
          return new Promise<Response>((resolve) => {
            resolveDeferredRadars = resolve;
          });
        },
        onFetchAlerts: () => {
          if (!deleteTriggered) {
            return makeJsonResponse({
              items: [],
              unread_count: 0,
              next_cursor: null,
            });
          }
          return new Promise<Response>((resolve) => {
            resolveDeferredAlerts = resolve;
          });
        },
      },
    });

    const { container } = render(
      <App invalidationDebounceMs={0} now={FIXED_NOW} />,
    );

    const sidebar = screen.getByRole("complementary", { name: "Gezinme" });
    await waitFor(() => {
      expect(
        within(sidebar).getByRole("button", { name: /Silinecek Grup/ }),
      ).toBeInTheDocument();
    });

    fireEvent.click(
      within(sidebar).getByRole("button", { name: /Silinecek Grup/ }),
    );
    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Silinecek Grup" }),
      ).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: "Diğer işlemler" }));
    fireEvent.click(screen.getByRole("button", { name: "Sil" }));
    fireEvent.click(screen.getByRole("button", { name: "Grubu sil" }));

    // While post-delete refresh promises are STILL unresolved, App must transition cleanly
    // to source view and NEVER render data-empty="radar-missing"
    await waitFor(() => {
      expect(resolveDeferredRadars).not.toBeNull();
      expect(resolveDeferredAlerts).not.toBeNull();
      expect(
        screen.getByRole("heading", { level: 1, name: "Burs duyuruları" }),
      ).toBeInTheDocument();
    });
    expect(container.querySelector('[data-empty="radar-missing"]')).toBeNull();

    // Resolve deferred post-delete refreshes cleanly
    await act(async () => {
      resolveDeferredRadars?.(makeJsonResponse({ radars: [] }));
      resolveDeferredAlerts?.(
        makeJsonResponse({ items: [], unread_count: 0, next_cursor: null }),
      );
      await Promise.resolve();
    });

    expect(container.querySelector('[data-empty="radar-missing"]')).toBeNull();
    expect(
      screen.getByRole("heading", { level: 1, name: "Burs duyuruları" }),
    ).toBeInTheDocument();
  });

  it("clears stale feedbackError across Grup/Source navigation and resets Grup alerts filter when leaving Uyarılar", async () => {
    const fixture = buildStandardV2Fixture();
    const radarA: RadarSummaryDTO = {
      radar_id: "rad_a",
      name: "Burs Radarı",
      description: "Burslar",
      status: "active",
      enabled: true,
      batch_running: false,
      member_count: 1,
      unread_alert_count: 2,
      latest_brief_at: T_V3,
      latest_brief_headline: "Yeni burs",
      created_at: T_V2,
      updated_at: T_V3,
    };
    const radarB: RadarSummaryDTO = {
      radar_id: "rad_b",
      name: "Sessiz Grup",
      description: "Uyarı yok",
      status: "active",
      enabled: true,
      batch_running: false,
      member_count: 1,
      unread_alert_count: 0,
      latest_brief_at: null,
      latest_brief_headline: null,
      created_at: T_V2,
      updated_at: T_V2,
    };
    const briefA = makeBrief({ radar_id: "rad_a", source_id: "src_burs" });
    const radarADetail: RadarDetailDTO = {
      ...radarA,
      sources: [{ ...fixture.sources[0]!, radar_id: "rad_a" }],
      recent_briefs: [briefA],
    };
    const radarBDetail: RadarDetailDTO = {
      ...radarB,
      sources: [{ ...fixture.sources[1]!, radar_id: "rad_b" }],
      recent_briefs: [],
    };
    const alertA1 = makeAlert({ alert_id: "alt_a1", radar_id: "rad_a" });
    const alertA2 = makeAlert({
      alert_id: "alt_a2",
      radar_id: "rad_a",
      title: "İkinci burs uyarısı",
    });

    createMockBackend({
      ...fixture,
      radars: [radarA, radarB],
      byRadar: { rad_a: radarADetail, rad_b: radarBDetail },
      briefs: [briefA],
      alerts: [alertA1, alertA2],
      handlers: {
        onSubmitFeedback: () =>
          makeJsonResponse({ detail: "Geri bildirim sunucu hatası" }, 500),
      },
    });

    const { container } = render(
      <App invalidationDebounceMs={0} now={FIXED_NOW} />,
    );

    const sidebar = screen.getByRole("complementary", { name: "Gezinme" });
    // M8: the alerts entry lives in the sidebar inbox nav.
    const inboxNav = container.querySelector<HTMLElement>("aside.sidebar nav.nav--primary")!;

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Burs duyuruları" }),
      ).toBeInTheDocument();
      expect(
        within(inboxNav).getByRole("button", { name: "Uyarılar, 2 okunmamış" }),
      ).toBeInTheDocument();
      expect(
        container.querySelector(".tbl tr .feedback-controls"),
      ).not.toBeNull();
    });

    // 1. Trigger feedback error on Source -> navigate to Radar -> stale error must be cleared
    const sourceBrief = container.querySelector<HTMLElement>(
      ".tbl tr:has(.feedback-controls)",
    )!;
    fireEvent.click(within(sourceBrief).getByRole("button", { name: "İlgili" }));
    await waitFor(() => {
      expect(
        container.querySelector('[data-banner="feedback-error"]'),
      ).toHaveTextContent("Geri bildirim kaydedilemedi");
    });

    fireEvent.click(within(sidebar).getByRole("button", { name: /Burs Radarı\s*\d/ }));
    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Burs Radarı" }),
      ).toBeInTheDocument();
    });
    expect(container.querySelector('[data-banner="radar-error"]')).toBeNull();

    // 2. Trigger feedback error on Radar -> return to the SAME already-selected Source -> stale error must be cleared
    const radarBrief = container.querySelector<HTMLElement>(
      '[data-brief-id="brf_01"]',
    )!;
    fireEvent.click(within(radarBrief).getByRole("button", { name: "İlgili" }));
    await waitFor(() => {
      expect(
        container.querySelector('[data-banner="radar-error"]'),
      ).toHaveTextContent("Geri bildirim kaydedilemedi");
    });

    fireEvent.click(
      within(sidebar).getByRole("button", { name: /Burs duyuruları/ }),
    );
    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Burs duyuruları" }),
      ).toBeInTheDocument();
    });
    expect(container.querySelector('[data-banner="feedback-error"]')).toBeNull();

    // 3. Open Uyarılar -> filter to Sessiz Radar (0 unread) -> close Uyarılar -> global badge restores 2 okunmamış
    fireEvent.click(
      within(inboxNav).getByRole("button", { name: "Uyarılar, 2 okunmamış" }),
    );
    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Uyarılar" }),
      ).toBeInTheDocument();
    });

    fireEvent.change(screen.getByLabelText("Grup filtresi"), {
      target: { value: "rad_b" },
    });
    await waitFor(() => {
      expect(
        within(inboxNav).getByRole("button", { name: "Uyarılar" }),
      ).toBeInTheDocument();
    });

    fireEvent.click(
      within(sidebar).getByRole("button", { name: /Burs duyuruları/ }),
    );
    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Burs duyuruları" }),
      ).toBeInTheDocument();
      expect(
        within(inboxNav).getByRole("button", { name: "Uyarılar, 2 okunmamış" }),
      ).toBeInTheDocument();
      expect(
        container.querySelector(".tbl tr .feedback-controls"),
      ).not.toBeNull();
    });
  });
});

describe("App M4a Slice 1 manual rebaseline integration (C9, m8)", () => {
  it("completes key_drift -> two-step confirmation -> POST /rebaseline {confirm: true} -> healthy banner + radars/feedback refresh -> calm Değişiklikler Başlangıç listesi yenilendi card with zero English jargon", async () => {
    const T_REBASELINE = "2026-12-10T10:45:00.000000Z";
    const driftSummaryA = makeSummary({
      source_id: "src_drift",
      name: "Burs duyuruları",
      health_state: "needs_attention",
      is_stale: true,
      active_record_count: 6,
      last_run_at: T_V3,
      last_healthy_at: T_V2,
      last_run_status: "needs_attention",
    });
    const driftSummaryB = makeSummary({
      source_id: "src_other_drift",
      name: "İkinci kaynak",
      health_state: "needs_attention",
      is_stale: true,
      active_record_count: 2,
      last_run_at: T_V3,
      last_healthy_at: T_V2,
      last_run_status: "needs_attention",
    });
    const kdEventA = makeEvent({
      event_id: "evt_kd_a",
      source_id: "src_drift",
      run_id: "run_kd_a",
      record_key: null,
      kind: "incident",
      changed_fields: [],
      before: null,
      after: { reason: "key_drift", churn_ratio: 1.0 },
      quarantined: true,
      created_at: T_V3,
    });
    const kdEventB = makeEvent({
      event_id: "evt_kd_b",
      source_id: "src_other_drift",
      run_id: "run_kd_b",
      record_key: null,
      kind: "incident",
      changed_fields: [],
      before: null,
      after: { reason: "key_drift", churn_ratio: 1.0 },
      quarantined: true,
      created_at: T_V3,
    });

    const rebaselineRequests: Array<{ sourceId: string; body: unknown }> = [];

    const harness = createMockBackend({
      sources: [driftSummaryA, driftSummaryB],
      bySource: {
        src_drift: {
          detail: makeDetail({
            ...driftSummaryA,
            last_error_message: "key_drift: churn_ratio=1.000",
          }),
          records: {
            source_id: "src_drift",
            is_stale: true,
            records: [makeRecord({ record_key: "OLD-01" })],
            total_count: 6,
            next_cursor: null,
          },
          events: {
            source_id: "src_drift",
            events: [kdEventA],
            total_count: 1,
            next_cursor: null,
          },
        },
        src_other_drift: {
          detail: makeDetail({
            ...driftSummaryB,
            last_error_message: "key_drift: churn_ratio=1.000",
          }),
          records: {
            source_id: "src_other_drift",
            is_stale: true,
            records: [makeRecord({ record_key: "OTH-01" })],
            total_count: 2,
            next_cursor: null,
          },
          events: {
            source_id: "src_other_drift",
            events: [kdEventB],
            total_count: 1,
            next_cursor: null,
          },
        },
      },
      handlers: {
        onRebaseline: (sourceId, body) => {
          rebaselineRequests.push({ sourceId, body });
          const healthySummary = makeSummary({
            source_id: "src_drift",
            name: "Burs duyuruları",
            health_state: "healthy",
            is_stale: false,
            baseline_established: true,
            active_record_count: 4,
            last_run_at: T_REBASELINE,
            last_healthy_at: T_REBASELINE,
            last_run_status: "ok",
          });
          const healthyDetail = makeDetail({
            ...healthySummary,
            last_error_message: null,
          });
          const rebaselineAuditEvent = makeEvent({
            event_id: "evt_rebaseline_01",
            source_id: "src_drift",
            run_id: "run_rebaseline_01",
            record_key: null,
            kind: "incident",
            changed_fields: [],
            before: null,
            after: {
              reason: "manual_rebaseline",
              archived_count: 6,
              new_baseline_count: 4,
            },
            quarantined: false,
            created_at: T_REBASELINE,
          });
          harness.setSources([healthySummary, driftSummaryB]);
          harness.setSourceState("src_drift", {
            detail: healthyDetail,
            records: {
              source_id: "src_drift",
              is_stale: false,
              records: [
                makeRecord({
                  record_key: "NEW-01",
                  data: {
                    id: "NEW-01",
                    title: "Yeni Dönem Araştırma Bursu",
                    deadline: "2026-12-20",
                    stipend: 3000,
                    url: "http://127.0.0.1:8765/announcements/NEW-01",
                  },
                  first_seen: T_REBASELINE,
                  last_seen: T_REBASELINE,
                }),
              ],
              total_count: 4,
              next_cursor: null,
            },
            events: {
              source_id: "src_drift",
              events: [rebaselineAuditEvent, kdEventA],
              total_count: 2,
              next_cursor: null,
            },
          });
          const resp: SourceRebaselineResponse = {
            source: healthyDetail,
            run_id: "run_rebaseline_01",
            archived_count: 6,
            new_baseline_count: 4,
          };
          return makeJsonResponse(resp, 200);
        },
      },
    });

    const { container } = render(
      <App invalidationDebounceMs={0} now={FIXED_NOW} />,
    );

    await waitFor(() => {
      expect(
        container.querySelector('[data-banner="key-drift"]'),
      ).not.toBeNull();
    });

    // Step 1: Open inline confirmation on src_drift
    fireEvent.click(
      screen.getByRole("button", {
        name: "Güncel listeyi yeni başlangıç noktası yap",
      }),
    );
    expect(
      container.querySelector('[data-rebaseline-confirm="true"]'),
    ).toHaveTextContent(
      "Eski kayıtlar arşivlenir (Kaldırılanlar filtresi altında görünmeye devam eder) ve sitenin güncel kayıtları yeni başlangıç noktası olarak kaydedilir. Eski kayıtlara ait geri bildirimler temizlenir; bu işlem bildirim veya dil modeli çağrısı üretmez.",
    );

    // Switch to src_other_drift -> confirmation MUST reset synchronously (no leak)
    const sidebar = screen.getByRole("complementary", { name: "Gezinme" });
    fireEvent.click(within(sidebar).getByRole("button", { name: /İkinci kaynak/ }));
    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "İkinci kaynak" }),
      ).toBeInTheDocument();
    });
    expect(container.querySelector('[data-rebaseline-confirm="true"]')).toBeNull();

    // Switch back to src_drift -> open Step 1 -> click Onayla
    fireEvent.click(within(sidebar).getByRole("button", { name: /Burs duyuruları/ }));
    await waitFor(() => {
      expect(
        screen.getByRole("heading", { level: 1, name: "Burs duyuruları" }),
      ).toBeInTheDocument();
    });
    expect(container.querySelector('[data-rebaseline-confirm="true"]')).toBeNull();

    fireEvent.click(
      screen.getByRole("button", {
        name: "Güncel listeyi yeni başlangıç noktası yap",
      }),
    );

    const fetchCallsBeforeConfirm = harness.fetchMock.mock.calls.length;
    fireEvent.click(screen.getByRole("button", { name: "Onayla" }));

    // Banner transitions to healthy (no red incident banner!) and calm notice displays
    await waitFor(() => {
      expect(container.querySelector('[data-banner="key-drift"]')).toBeNull();
      expect(
        container.querySelector('[data-banner="rebaseline-notice"]'),
      ).toHaveTextContent(
        "Güncel liste yeni başlangıç noktası olarak kaydedildi (4 kayıt)",
      );
      expect(
        within(screen.getByRole("table")).getByText("Yeni Dönem Araştırma Bursu"),
      ).toBeInTheDocument();
    });

    expect(rebaselineRequests).toEqual([
      { sourceId: "src_drift", body: { confirm: true } },
    ]);
    expect(screen.queryByRole("alert")).toBeNull();

    // Verify radarsAndAlerts.refreshAll() ran after rebaseline (feedback + radars refreshed)
    const postConfirmUrls = harness.fetchMock.mock.calls
      .slice(fetchCallsBeforeConfirm)
      .map(([input]) => String(input));
    expect(postConfirmUrls.some((u) => u.startsWith("/api/radars"))).toBe(true);
    expect(postConfirmUrls.some((u) => u.startsWith("/api/feedback"))).toBe(true);

    // Switch to Değişiklikler tab -> calm neutral manual-rebaseline info card visible
    fireEvent.click(screen.getByRole("tab", { name: /Değişiklikler/ }));
    const rebaselineCard = container.querySelector<HTMLElement>(
      '[data-event-kind="manual-rebaseline"]',
    );
    expect(rebaselineCard).not.toBeNull();
    expect(rebaselineCard).not.toHaveClass("feed-item--incident");
    expect(rebaselineCard?.querySelector(".feed-incident-row")).toBeNull();
    expect(rebaselineCard).toHaveTextContent("Başlangıç listesi yenilendi");
    expect(rebaselineCard).toHaveTextContent(
      "6 eski kayıt arşivlendi, 4 kayıt yeni başlangıç noktası olarak kaydedildi.",
    );
    expect(
      within(rebaselineCard!).queryByRole("group", {
        name: "İlgililik geri bildirimi",
      }),
    ).toBeNull();

    // Zero inline style attributes and zero English jargon anywhere in rendered DOM
    expect(container.querySelectorAll("[style]")).toHaveLength(0);
    expect(container.textContent ?? "").not.toMatch(
      /\b(rebaseline|manual_rebaseline|key_drift|confirmed_drift|repairing|sandbox_unavailable|probation|canary)\b/i,
    );
  });
});

describe("App M4a Slice 2 self-healing live flow (C7, C8, m8, p6)", () => {
  it("runs exhausted needs_attention -> Otomatik onarımı dene (202) -> confirmed_drift -> repairing (Deneme 1/2) -> post-repair probation (v2) -> healthy with zero jargon, and hides button when llm_configured=false", async () => {
    const failedAttempt = {
      attempt_id: "rpr_old",
      from_spec_version: 1,
      to_spec_version: null,
      trigger_reason: "extract_error" as const,
      attempt_number: 2,
      status: "exhausted" as const,
      shadow_overlap_score: 0.0,
      shadow_fill_rate: 0.0,
      shadow_record_count: 0,
      model: "test/repair:free",
      detail: "INTERNAL_TRACEBACK_MUST_NOT_LEAK",
      llm_calls: 2,
      total_tokens: 1800,
      duration_ms: 950,
      started_at: "2026-12-11T09:50:00Z",
      finished_at: "2026-12-11T09:50:01Z",
    };

    const initialDetail = makeDetail({
      source_id: "src_heal",
      name: "Burs Portalı",
      extractor_kind: "code",
      active_spec_version: 1,
      graduation_state: "scripted",
      health_state: "needs_attention",
      is_stale: true,
      consecutive_suspect_runs: 3,
      repair_attempts_for_incident: 2,
      latest_repair_attempt: failedAttempt,
      last_error_message: "RAW_EXTRACTOR_CRASH_MUST_NOT_LEAK",
      active_record_count: 1,
    });
    const initialSummary = makeSummary({
      source_id: "src_heal",
      name: "Burs Portalı",
      extractor_kind: "code",
      active_spec_version: 1,
      graduation_state: "scripted",
      health_state: "needs_attention",
      is_stale: true,
      consecutive_suspect_runs: 3,
      active_record_count: 1,
    });

    const records = [makeRecord({ record_key: "SCH-2026-01" })];
    const repairCalls: string[] = [];

    const harness = createMockBackend({
      llmConfigured: true,
      sources: [initialSummary],
      bySource: {
        src_heal: {
          detail: initialDetail,
          records: {
            source_id: "src_heal",
            is_stale: true,
            records,
            total_count: 1,
            next_cursor: null,
          },
          events: {
            source_id: "src_heal",
            events: [],
            total_count: 0,
            next_cursor: null,
          },
        },
      },
      handlers: {
        onTriggerRepair: (sourceId) => {
          repairCalls.push(sourceId);
          const driftSummary = {
            ...initialSummary,
            health_state: "confirmed_drift" as const,
          };
          const driftDetail: SourceDetailDTO = {
            ...initialDetail,
            health_state: "confirmed_drift",
            repair_attempts_for_incident: 0,
            latest_repair_attempt: null,
          };
          harness.setSources([driftSummary]);
          harness.setSourceState("src_heal", {
            detail: driftDetail,
            records: {
              source_id: "src_heal",
              is_stale: true,
              records,
              total_count: 1,
              next_cursor: null,
            },
            events: {
              source_id: "src_heal",
              events: [],
              total_count: 0,
              next_cursor: null,
            },
          });
          return makeJsonResponse(
            {
              source_id: sourceId,
              health_state: "confirmed_drift",
              from_spec_version: 1,
              broken_bundle_id: "bnd_broken_1",
              repair_attempts_today: 1,
              max_daily_repair_attempts: 4,
              queued_at: "2026-12-11T10:00:00Z",
            },
            202,
          );
        },
      },
    });

    const { container, unmount } = render(<App />);

    // 1. Exhausted needs_attention shows Turkish failure note + Otomatik onarımı dene, never raw detail
    const repairBtn = await screen.findByRole("button", {
      name: "Otomatik onarımı dene",
    });
    expect(container.textContent).toContain(
      "Otomatik onarım denemeleri başarısız oldu",
    );
    expect(container.textContent).not.toContain("INTERNAL_TRACEBACK_MUST_NOT_LEAK");
    expect(container.textContent).not.toContain("RAW_EXTRACTOR_CRASH_MUST_NOT_LEAK");

    // 2. Click triggers POST /repair -> confirmed_drift banner + disables Şimdi kontrol et
    fireEvent.click(repairBtn);
    await waitFor(() => {
      expect(
        container.querySelector('[data-banner="confirmed-drift"]'),
      ).not.toBeNull();
    });
    expect(repairCalls).toEqual(["src_heal"]);
    expect(
      screen.getByRole("button", { name: "Şimdi kontrol et" }),
    ).toBeDisabled();

    // 3. repair.started SSE -> repairing banner (Deneme 1/2 + Onarım sürüyor… pill)
    const repairingSummary = {
      ...initialSummary,
      health_state: "repairing" as const,
    };
    const repairingDetail: SourceDetailDTO = {
      ...initialDetail,
      health_state: "repairing",
      repair_attempts_for_incident: 0,
      latest_repair_attempt: {
        ...failedAttempt,
        attempt_id: "rpr_live_1",
        attempt_number: 1,
        trigger_reason: "manual",
        status: "running",
        finished_at: null,
      },
    };
    harness.setSources([repairingSummary]);
    harness.setSourceState("src_heal", {
      detail: repairingDetail,
      records: {
        source_id: "src_heal",
        is_stale: true,
        records,
        total_count: 1,
        next_cursor: null,
      },
      events: {
        source_id: "src_heal",
        events: [],
        total_count: 0,
        next_cursor: null,
      },
    });
    const es = harness.eventSources[0];
    expect(es).toBeDefined();
    act(() => {
      es?.emitOpen();
      es?.emitEvent({
        v: 1,
        event_id: "01JFA000000000000000000950",
        ts: "2026-12-11T10:00:01Z",
        radar_id: null,
        source_id: "src_heal",
        run_id: null,
        type: "repair.started",
        payload: {
          attempt_id: "rpr_live_1",
          attempt_number: 1,
          from_spec_version: 1,
          trigger_reason: "manual",
        },
      });
    });

    await waitFor(() => {
      expect(
        container.querySelector('[data-banner="repairing"]'),
      ).not.toBeNull();
    });
    expect(container.querySelector('[data-banner="repairing"]')).toHaveTextContent(
      "Deneme 1/2",
    );
    expect(
      container.querySelector('[data-repair-pill="running"]'),
    ).toHaveTextContent("Onarım sürüyor…");

    // 4. repair.completed SSE -> post-repair probation banner (sürüm v2, zero duplicate banner)
    const probationSummary = {
      ...initialSummary,
      active_spec_version: 2,
      graduation_state: "probation" as const,
      health_state: "probation" as const,
      probation_verified_runs: 0,
      probation_required_runs: 2,
    };
    const probationDetail: SourceDetailDTO = {
      ...initialDetail,
      active_spec_version: 2,
      graduation_state: "probation",
      health_state: "probation",
      probation_verified_runs: 0,
      probation_required_runs: 2,
      repair_attempts_for_incident: 1,
      latest_repair_attempt: {
        ...failedAttempt,
        attempt_id: "rpr_live_1",
        to_spec_version: 2,
        attempt_number: 1,
        trigger_reason: "manual",
        status: "succeeded",
        shadow_overlap_score: 1.0,
        shadow_fill_rate: 1.0,
        shadow_record_count: 6,
      },
    };
    harness.setSources([probationSummary]);
    harness.setSourceState("src_heal", {
      detail: probationDetail,
      records: {
        source_id: "src_heal",
        is_stale: true,
        records,
        total_count: 1,
        next_cursor: null,
      },
      events: {
        source_id: "src_heal",
        events: [],
        total_count: 0,
        next_cursor: null,
      },
    });
    act(() => {
      es?.emitEvent({
        v: 1,
        event_id: "01JFA000000000000000000951",
        ts: "2026-12-11T10:00:08Z",
        radar_id: null,
        source_id: "src_heal",
        run_id: null,
        type: "repair.completed",
        payload: {
          attempt_id: "rpr_live_1",
          attempt_number: 1,
          from_spec_version: 1,
          to_spec_version: 2,
          status: "succeeded",
          shadow_overlap_score: 1.0,
          shadow_fill_rate: 1.0,
          llm_calls: 1,
          total_tokens: 900,
          detail: "ok",
        },
      });
    });

    await waitFor(() => {
      expect(
        container.querySelector('[data-banner="repair-probation"]'),
      ).not.toBeNull();
    });
    expect(
      container.querySelector('[data-banner="repair-probation"]'),
    ).toHaveTextContent("Çıkarıcı otomatik onarıldı (sürüm v2).");
    expect(container.querySelector('[data-banner="probation"]')).toBeNull();
    expect(
      screen.getByRole("button", { name: "Şimdi kontrol et" }),
    ).toBeEnabled();

    // Zero inline style attributes and zero English jargon anywhere in rendered DOM
    expect(container.querySelectorAll("[style]")).toHaveLength(0);
    expect(container.textContent ?? "").not.toMatch(
      /\b(repairer|health_canary|patch_ops_json|confirmed_drift|repairing|needs_attention|probation|canary)\b/i,
    );

    unmount();

    // 5. When llm_configured=false, "Otomatik onarımı dene" is completely hidden (C8, m8)
    createMockBackend({
      llmConfigured: false,
      sources: [initialSummary],
      bySource: {
        src_heal: {
          detail: initialDetail,
          records: {
            source_id: "src_heal",
            is_stale: true,
            records,
            total_count: 1,
            next_cursor: null,
          },
          events: {
            source_id: "src_heal",
            events: [],
            total_count: 0,
            next_cursor: null,
          },
        },
      },
    });
    render(<App />);
    await screen.findByText(/Otomatik onarım denemeleri başarısız oldu/);
    expect(
      screen.queryByRole("button", { name: "Otomatik onarımı dene" }),
    ).toBeNull();
  });
});

describe("Static CSS & Component Hygiene Audit", () => {
  it("imports both tokens.css and app.css from main.tsx and verifies app.css has zero hex/rgb/hsl/font/CDN literals and required layout contracts", async () => {
    const { fs, path, srcDir } = await loadNodeModules();

    const mainTsx = fs.readFileSync(path.resolve(srcDir, "main.tsx"), "utf8");
    expect(mainTsx).toMatch(/import\s+["']\.\/styles\/tokens\.css["'];/);
    expect(mainTsx).toMatch(/import\s+["']\.\/styles\/app\.css["'];/);

    const appCssPath = path.resolve(srcDir, "styles/app.css");
    expect(fs.existsSync(appCssPath), "frontend/src/styles/app.css must exist").toBe(
      true,
    );

    const rawCss = fs.readFileSync(appCssPath, "utf8");
    const css = rawCss.replace(/\/\*[\s\S]*?\*\//g, "");

    // ZERO hardcoded hex colors, rgb/rgba/hsl/hsla literals, font names, or external URLs
    expect(css.match(/#[0-9a-fA-F]{3,8}\b/g) ?? []).toEqual([]);
    expect(css.match(/\b(?:rgb|rgba|hsl|hsla)\s*\(/gi) ?? []).toEqual([]);
    expect(
      css.match(
        /\b(?:Atkinson|Inter|Roboto|Segoe UI|Helvetica|Arial|Menlo|Consolas|SFMono|sans-serif|monospace)\b/gi,
      ) ?? [],
    ).toEqual([]);
    expect(css.match(/(?:https?:)?\/\/[^\s"'`)<>]+/gi) ?? []).toEqual([]);

    // Required desktop & mobile layout invariants (M8: 268px tree sidebar, 52px breadcrumb bar)
    expect(css).toContain("268px");
    expect(css).toContain("52px");
    expect(css).toContain("1180px");
    expect(css).toContain("60px");
    expect(css).toMatch(/@media\s*\(\s*max-width\s*:\s*720px\s*\)/);
    expect(css).toMatch(/min-height\s*:\s*44px/);
    expect(css).toContain(".toolbar-summary-prefix");
    expect(css).toContain(".tbl-wrap");
    expect(css).toContain(".cards");
    expect(css).toContain(".nav-add");
    expect(css).toContain(".grad-dot");
    expect(css).toContain(".explore-create-panel");
    expect(css).toContain(".explore-workspace");
    expect(css).toContain(".explore-diff-tbl");
    // M3 component selectors & specificity invariants
    expect(css).toContain(".topbar-alerts");
    expect(css).toContain(".topbar-alerts-badge");
    expect(css).toContain(".nav-count--new");
    expect(css).toContain(".schedule-bar");
    expect(css).toContain(".brief-card");
    expect(css).toContain(".feedback-controls");
    expect(css).toContain(".alerts-panel");
    expect(css).toContain(".alert-card");
    expect(css).toContain(".radar-workspace");
    expect(css).toContain(".radar-create-panel");
    expect(css).toContain(".state-banner-inline-actions");
    expect(css).toContain(".state-banner-confirm");
    expect(css).toContain(".repair-status-pill");
    expect(css).toContain(".feed-rebaseline-row");
    expect(css).toContain(".feed-kind--info");
    expect(css).toMatch(
      /\.btn\.quiet\.radar-btn-danger\s*\{[^}]*color\s*:\s*var\(--danger\)/,
    );
    expect(css).not.toMatch(/(?:^|[\s,}])\.radar-btn-danger\b/);

    // Specific layout & accessibility invariants verified in review:
    // 1. Table cell helpers outrank `.tbl tbody td` / `.tbl thead th` specificity
    expect(css).toMatch(/\.tbl\s+tbody\s+td\.col-seen\s*\{[^}]*color\s*:\s*var\(--muted\)/);
    expect(css).toMatch(
      /\.tbl\s+thead\s+th\.col-action[\s\S]*\.tbl\s+tbody\s+td\.col-action\s*\{[^}]*padding-top\s*:\s*6px/,
    );
    // 2. Search <input> itself meets >= 44px tap-target minimum
    expect(css).toMatch(/\.search-input\s*\{[^}]*min-height\s*:\s*44px/);
    // 3. Banner body uses flex-basis 0% so icon stays inline on mobile wrap
    expect(css).toMatch(/\.state-banner-body\s*\{[^}]*flex\s*:\s*1\s+1\s+0%/);
    // 5. Mobile segmented filter uses proportional flex instead of squeezing 3 equal grid columns
    const mobileBlock = css.split(/@media\s*\(\s*max-width\s*:\s*720px\s*\)/)[1] ?? "";
    expect(mobileBlock).toMatch(/\.seg\s*\{[^}]*display\s*:\s*flex/);
    expect(mobileBlock).not.toMatch(/grid-template-columns\s*:\s*repeat\(3/);
    // 5b. Mobile column feedback note input resets flex-basis so input stays compact (>= 44px, not 200px tall)
    expect(mobileBlock).toMatch(
      /\.feedback-note-input\s*\{[^}]*flex\s*:\s*0\s+0\s+auto/,
    );
    // 6. Desktop table row accent bar uses ::before pseudo-element (avoids Chromium border-collapse inset shadow artifact)
    expect(css).toMatch(
      /\.tbl\s+tbody\s+tr\.row--new\s+td:first-child::before[\s\S]*background-color\s*:\s*var\(--mark\)/,
    );
    // 7. Danger quiet button outranks `.btn.quiet` specificity (0,3,0 vs 0,2,0) — no bare `.explore-btn-danger`
    expect(css).toMatch(
      /\.btn\.quiet\.explore-btn-danger\s*\{[^}]*color\s*:\s*var\(--danger\)/,
    );
    expect(css).toMatch(
      /\.btn\.quiet\.explore-btn-danger:hover:not\(:disabled\)\s*\{[^}]*background-color\s*:\s*var\(--banner-danger-bg\)/,
    );
    expect(css).not.toMatch(/(?:^|[\s,}])\.explore-btn-danger\b/);
    // 8. Untracked schema field row preserves AA contrast (mutes field name only, never row opacity)
    expect(css).toMatch(
      /\.explore-field-item--untracked\s+\.explore-field-name\s*\{[^}]*color\s*:\s*var\(--muted\)/,
    );
    expect(css).not.toMatch(/\.explore-field-item--untracked\s*\{[^}]*opacity\s*:/);

    // --mark MUST NEVER be assigned to normal text color (only icons .i / svg or non-text properties)
    const ruleRegex = /([^{}]+)\{([^{}]+)\}/g;
    for (const match of css.matchAll(ruleRegex)) {
      const selector = (match[1] ?? "").trim();
      const body = match[2] ?? "";
      if (/(?:^|[;\s])color\s*:\s*var\(\s*--mark\s*\)/i.test(body)) {
        const selectorParts = selector.split(",").map((s) => s.trim());
        for (const part of selectorParts) {
          expect(
            /(?:\.i|svg)\b/.test(part),
            `--mark used as text color in non-icon selector "${part}"`,
          ).toBe(true);
        }
      }
      // Links must NEVER have text-decoration: none in app.css
      if (/(?:^|[\s,+>~])a(?:[:.\s\[]|$)/.test(selector)) {
        expect(
          body,
          `link selector "${selector}" must keep text-decoration: underline`,
        ).not.toMatch(/text-decoration\s*:\s*none/i);
      }
    }
  });

  it("enforces ZERO hardcoded hex/rgb/hsl colors, inline style= attributes, hardcoded font names, or external URLs across all non-test src/**/*.{ts,tsx} files", async () => {
    const { fs, path, srcDir } = await loadNodeModules();

    const sourceFiles: string[] = [];
    const walk = (dir: string): void => {
      for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
        const fullPath = path.join(dir, entry.name);
        if (entry.isDirectory()) {
          walk(fullPath);
        } else if (
          entry.isFile() &&
          (entry.name.endsWith(".tsx") || entry.name.endsWith(".ts")) &&
          !entry.name.endsWith(".test.tsx") &&
          !entry.name.endsWith(".test.ts") &&
          entry.name !== "generated.ts"
        ) {
          sourceFiles.push(fullPath);
        }
      }
    };
    walk(srcDir);

    expect(sourceFiles.length).toBeGreaterThanOrEqual(14);

    const stripJsCommentsPreservingUrls = (source: string): string =>
      source.replace(
        /"(?:\\.|[^"\\\r\n])*"|'(?:\\.|[^'\\\r\n])*'|`(?:\\.|[^`\\])*`|https?:\/\/[^\s"'`)<>]+|\/\*[\s\S]*?\*\/|\/\/[^\r\n]*/gi,
        (match) => (match.startsWith("/") ? "" : match),
      );

    const findExternalUrls = (source: string): string[] =>
      stripJsCommentsPreservingUrls(source).match(
        /(?:https?:)?\/\/[^\s"'`)<>]+/gi,
      ) ?? [];

    // Self-check: ensure the URL detector genuinely flags synthetic external URLs
    // while ignoring ordinary JS line comments.
    expect(findExternalUrls('const u = "https://example.com/a.css";')).toEqual([
      "https://example.com/a.css",
    ]);
    expect(findExternalUrls("const u = 'http://example.com/b';")).toEqual([
      "http://example.com/b",
    ]);
    expect(findExternalUrls('<script src="//cdn.example.com/lib.js" />')).toEqual([
      "//cdn.example.com/lib.js",
    ]);
    expect(findExternalUrls("<p>https://example.com</p>")).toEqual([
      "https://example.com",
    ]);
    expect(findExternalUrls("// ordinary comment with no url\nconst x = 1;")).toEqual(
      [],
    );

    for (const filePath of sourceFiles) {
      const rel = path.relative(srcDir, filePath);
      const raw = fs.readFileSync(filePath, "utf8");
      const stripped = stripJsCommentsPreservingUrls(raw);

      expect(
        stripped.match(/#[0-9a-fA-F]{3,8}\b/g) ?? [],
        `hardcoded hex color in ${rel}`,
      ).toEqual([]);
      expect(
        stripped.match(/\b(?:rgb|rgba|hsl|hsla)\s*\(/gi) ?? [],
        `hardcoded rgb/hsl color in ${rel}`,
      ).toEqual([]);
      expect(
        stripped.match(/\bstyle\s*=\s*\{/g) ?? [],
        `inline style= attribute in ${rel}`,
      ).toEqual([]);
      expect(
        stripped.match(
          /\b(?:Atkinson|Inter|Roboto|Segoe UI|Helvetica|Arial|Menlo|Consolas)\b/gi,
        ) ?? [],
        `hardcoded font name in ${rel}`,
      ).toEqual([]);
      expect(findExternalUrls(raw), `external URL in ${rel}`).toEqual([]);
    }
  });
});
