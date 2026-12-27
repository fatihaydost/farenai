import { useCallback, useEffect, useRef, useState } from "react";

import {
  ApiError,
  approveExploreSession,
  type ExploreApproveOptions,
  deleteUnapprovedSource,
  fetchHealth,
  fetchSourceChangeEvents,
  fetchSourceDetail,
  fetchSourceExploreSession,
  fetchSourceProbation,
  fetchSourceRecords,
  fetchSources,
  reExploreSource,
  rebaselineSource,
  rejectExploreSession,
  startSourceExplore,
  triggerSourceRepair,
  triggerSourceRun,
  type ChangeEventDTO,
  type ExploreApproveResponse,
  type ExploreRejectRequest,
  type ExploreRejectResponse,
  type ExploreSessionDTO,
  type ExploreStartRequest,
  type ExploreStartResponse,
  type ProbationStatusResponse,
  type ReExploreRequest,
  type RecordDTO,
  type SourceDetailDTO,
  type SourceRebaselineResponse,
  type SourceRepairStartResponse,
  type SourceSummaryDTO,
} from "../api/sourcesClient";
import {
  createSSEConnection,
  type BrowserSandboxMode,
  type ConnectionStatus,
  type EventSourceFactory,
  type SSEConnectionOptions,
  type SSEEvent,
} from "../api/sseClient";
import { explainFailure } from "../lib/explainFailure";
import {
  formatRebaselineErrorMessage as formatScopedRebaselineError,
  formatRepairErrorMessage as formatScopedRepairError,
  localizeApiErrorDetailTr,
} from "../lib/recordView";
import { formatCount } from "../lib/format";
import { tx } from "../i18n";

export const DEFAULT_EVENTS_URL = "/api/events";
export const DEFAULT_INVALIDATION_DEBOUNCE_MS = 80;
export const DEFAULT_RECORDS_PAGE_LIMIT = 50;
export const DEFAULT_EVENTS_PAGE_LIMIT = 50;
export const MAX_PAGINATION_WINDOW_LIMIT = 200;
export const RUN_CONFLICT_NOTICE_TR = "Kontrol zaten sürüyor";
export const RUN_CONFLICT_NOTICE_EN =
  "A check is already running";

const fallbackLoadError = (): string =>
  tx(
    "Veriler yüklenirken bir hata oluştu",
    "Something went wrong while loading data",
  );
const fallbackRunError = (): string =>
  tx(
    "Kontrol başlatılamadı",
    "Couldn't start the check",
  );
const fallbackExploreActionError = (): string =>
  tx(
    "İnceleme işlemi tamamlanamadı",
    "Couldn't finish the page review step",
  );
const fallbackRebaselineError = (): string =>
  tx(
    "Başlangıç listesi yenilenemedi; mevcut kayıtlar korundu.",
    "Couldn't reset the starting list; existing records were kept.",
  );
const fallbackRepairError = (): string =>
  tx(
    "Otomatik onarım başlatılamadı; mevcut kayıtlar korundu.",
    "Couldn't start the automatic fix; existing records were kept.",
  );
const repairStartedNotice = (): string =>
  tx(
    "Otomatik onarım sıraya alındı; sonuç canlı olarak güncellenecek.",
    "Automatic fix queued; the result will update live.",
  );

export interface SourceMonitorClient {
  readonly fetchSources: typeof fetchSources;
  readonly fetchSourceDetail: typeof fetchSourceDetail;
  readonly fetchSourceRecords: typeof fetchSourceRecords;
  readonly fetchSourceChangeEvents: typeof fetchSourceChangeEvents;
  readonly triggerSourceRun: typeof triggerSourceRun;
  readonly rebaselineSource: typeof rebaselineSource;
  readonly triggerSourceRepair: typeof triggerSourceRepair;
  readonly fetchHealth: typeof fetchHealth;
  readonly startSourceExplore: typeof startSourceExplore;
  readonly fetchSourceExploreSession: typeof fetchSourceExploreSession;
  readonly approveExploreSession: typeof approveExploreSession;
  readonly rejectExploreSession: typeof rejectExploreSession;
  readonly reExploreSource: typeof reExploreSource;
  readonly fetchSourceProbation: typeof fetchSourceProbation;
  readonly deleteUnapprovedSource: typeof deleteUnapprovedSource;
}

export interface UseSourceMonitorOptions {
  readonly eventsUrl?: string;
  readonly eventSourceFactory?: EventSourceFactory;
  readonly reconnectDelayMs?: number;
  readonly heartbeatTimeoutMs?: number;
  readonly invalidationDebounceMs?: number;
  readonly recordsPageLimit?: number;
  readonly eventsPageLimit?: number;
  readonly initialSourceId?: string | null;
  readonly onSseEvent?: (event: SSEEvent) => void;
  readonly onSseReconnect?: () => void;
  readonly client?: Partial<SourceMonitorClient>;
}

export interface UseSourceMonitorResult {
  readonly sources: readonly SourceSummaryDTO[];
  readonly selectedSourceId: string | null;
  readonly detail: SourceDetailDTO | null;
  readonly exploreSession: ExploreSessionDTO | null;
  readonly probation: ProbationStatusResponse | null;
  readonly records: readonly RecordDTO[];
  readonly recordsTotalCount: number;
  readonly recordsNextCursor: string | null;
  readonly recordsIsStale: boolean;
  readonly changeEvents: readonly ChangeEventDTO[];
  readonly eventsTotalCount: number;
  readonly eventsNextCursor: string | null;
  readonly sseStatus: ConnectionStatus;
  readonly isInitialLoading: boolean;
  readonly isSourceLoading: boolean;
  readonly isRefreshing: boolean;
  readonly isLoadingMoreRecords: boolean;
  readonly isLoadingMoreEvents: boolean;
  readonly isRunning: boolean;
  readonly isRebaselining: boolean;
  readonly isStartingRepair: boolean;
  readonly isMutatingExplore: boolean;
  readonly llmConfigured: boolean;
  readonly browserAvailable: boolean;
  readonly browserSandboxMode: BrowserSandboxMode;
  readonly error: string | null;
  readonly runNotice: string | null;
  readonly rebaselineError: string | null;
  readonly rebaselineNotice: string | null;
  readonly repairError: string | null;
  readonly repairNotice: string | null;
  readonly selectSource: (sourceId: string) => void;
  readonly refresh: () => Promise<void>;
  readonly triggerRun: () => Promise<void>;
  readonly rebaselineSourceAction: (
    sourceId: string,
  ) => Promise<SourceRebaselineResponse | null>;
  readonly clearRebaselineFeedback: () => void;
  readonly triggerRepairAction: (
    sourceId: string,
  ) => Promise<SourceRepairStartResponse | null>;
  readonly clearRepairFeedback: () => void;
  readonly startExplore: (
    payload: ExploreStartRequest,
  ) => Promise<ExploreStartResponse>;
  readonly approveSession: (
    sessionId: string,
    options?: ExploreApproveOptions,
  ) => Promise<ExploreApproveResponse | null>;
  readonly rejectSession: (
    sessionId: string,
    payload: ExploreRejectRequest,
  ) => Promise<ExploreRejectResponse | null>;
  readonly reExplore: (
    sourceId: string,
    payload: ReExploreRequest,
  ) => Promise<ExploreSessionDTO | null>;
  readonly deleteSource: (
    sourceId: string,
    options?: { readonly confirm?: boolean },
  ) => Promise<boolean>;
  readonly loadMoreRecords: () => Promise<void>;
  readonly loadMoreEvents: () => Promise<void>;
  readonly clearRunNotice: () => void;
}

type PendingInvalidationScope = "none" | "sources_only" | "full";

interface RefreshAllOptions {
  readonly isInitial?: boolean;
  readonly reconcileRunningFromServer?: boolean;
  readonly preserveError?: boolean;
}

const DEFAULT_CLIENT: SourceMonitorClient = {
  fetchSources,
  fetchSourceDetail,
  fetchSourceRecords,
  fetchSourceChangeEvents,
  triggerSourceRun,
  rebaselineSource,
  triggerSourceRepair,
  fetchHealth,
  startSourceExplore,
  fetchSourceExploreSession,
  approveExploreSession,
  rejectExploreSession,
  reExploreSource,
  fetchSourceProbation,
  deleteUnapprovedSource,
};

function isAbortError(error: unknown, signal?: AbortSignal): boolean {
  if (signal?.aborted === true) {
    return true;
  }
  return (
    (error instanceof DOMException || error instanceof Error) &&
    error.name === "AbortError"
  );
}

function formatErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof ApiError && error.detail.trim().length > 0) {
    return explainFailure(error.detail) ?? error.detail.trim();
  }
  if (error instanceof Error && error.message.trim().length > 0) {
    return error.message.trim();
  }
  return fallback;
}

function describeFinishedRun(records: number, changes: number): string {
  return changes === 0
    ? tx(
        `Kontrol bitti: değişiklik yok, ${formatCount(records, "tr")} kayıt okundu.`,
        `Check finished: no changes, ${formatCount(records, "en")} records read.`,
      )
    : tx(
        `Kontrol bitti: ${formatCount(changes, "tr")} değişiklik bulundu.`,
        `Check finished: ${formatCount(changes, "en")} ${changes === 1 ? "change" : "changes"} found.`,
      );
}

function formatRebaselineErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    return formatScopedRebaselineError(
      error.status,
      error.detail,
      fallbackRebaselineError(),
    );
  }
  if (error instanceof Error) {
    return formatScopedRebaselineError(
      null,
      error.message,
      fallbackRebaselineError(),
    );
  }
  return fallbackRebaselineError();
}

function formatRepairErrorMessage(error: unknown): string {
  if (error instanceof ApiError) {
    return formatScopedRepairError(
      error.status,
      error.detail,
      fallbackRepairError(),
    );
  }
  if (error instanceof Error) {
    return formatScopedRepairError(
      null,
      error.message,
      fallbackRepairError(),
    );
  }
  return fallbackRepairError();
}

function normalizeDebounceMs(value: number | undefined): number {
  if (value !== undefined && Number.isFinite(value) && value >= 0) {
    return value;
  }
  return DEFAULT_INVALIDATION_DEBOUNCE_MS;
}

function normalizePageLimit(value: number | undefined, fallback: number): number {
  if (value !== undefined && Number.isSafeInteger(value) && value >= 1) {
    return value;
  }
  return fallback;
}

function computeRefreshWindowLimit(
  loadedCount: number,
  baseLimit: number,
): number {
  if (loadedCount <= baseLimit) {
    return baseLimit;
  }
  return Math.min(loadedCount, MAX_PAGINATION_WINDOW_LIMIT);
}

function normalizeInitialSourceId(
  value: string | null | undefined,
): string | null {
  if (typeof value !== "string") {
    return null;
  }
  const trimmed = value.trim();
  return trimmed.length > 0 ? trimmed : null;
}

interface SourceBundleResult {
  readonly detail: SourceDetailDTO;
  readonly records: Awaited<ReturnType<typeof fetchSourceRecords>>;
  readonly events: Awaited<ReturnType<typeof fetchSourceChangeEvents>>;
  readonly exploreSession: ExploreSessionDTO | null;
  readonly probation: ProbationStatusResponse | null;
}

function shouldFetchExploreSession(detail: SourceDetailDTO): boolean {
  return (
    detail.graduation_state === "exploring" &&
    detail.latest_explore_state !== null &&
    detail.latest_explore_state !== undefined
  );
}

function shouldFetchProbation(detail: SourceDetailDTO): boolean {
  return (
    detail.graduation_state === "probation" ||
    (detail.latest_probation_failure !== null &&
      detail.latest_probation_failure !== undefined)
  );
}

async function fetchM2cSidecars(
  client: SourceMonitorClient,
  detail: SourceDetailDTO,
  signal: AbortSignal,
): Promise<{
  readonly exploreSession: ExploreSessionDTO | null;
  readonly probation: ProbationStatusResponse | null;
}> {
  const needExplore = shouldFetchExploreSession(detail);
  const needProbation = shouldFetchProbation(detail);
  if (!needExplore && !needProbation) {
    return { exploreSession: null, probation: null };
  }

  const [exploreSession, probation] = await Promise.all([
    needExplore
      ? client
          .fetchSourceExploreSession(detail.source_id, signal)
          .catch((err: unknown) => {
            if (err instanceof ApiError && err.status === 404) {
              return null;
            }
            throw err;
          })
      : Promise.resolve(null),
    needProbation
      ? client
          .fetchSourceProbation(detail.source_id, signal)
          .catch((err: unknown) => {
            if (err instanceof ApiError && err.status === 404) {
              return null;
            }
            throw err;
          })
      : Promise.resolve(null),
  ]);

  return { exploreSession, probation };
}

function appendUniqueByKey<T>(
  previous: readonly T[],
  incoming: readonly T[],
  getKey: (item: T) => string,
): T[] {
  const seen = new Set<string>();
  const merged: T[] = [];

  for (const item of previous) {
    const key = getKey(item);
    if (!seen.has(key)) {
      seen.add(key);
      merged.push(item);
    }
  }
  for (const item of incoming) {
    const key = getKey(item);
    if (!seen.has(key)) {
      seen.add(key);
      merged.push(item);
    }
  }

  return merged;
}

async function fetchSourceBundle(
  client: SourceMonitorClient,
  sourceId: string,
  recordsLimit: number,
  eventsLimit: number,
  signal: AbortSignal,
): Promise<SourceBundleResult> {
  const [detail, records, events] = await Promise.all([
    client.fetchSourceDetail(sourceId, signal),
    client.fetchSourceRecords(sourceId, {
      status: "all",
      limit: recordsLimit,
      signal,
    }),
    client.fetchSourceChangeEvents(sourceId, {
      limit: eventsLimit,
      signal,
    }),
  ]);
  const { exploreSession, probation } = await fetchM2cSidecars(
    client,
    detail,
    signal,
  );
  return { detail, records, events, exploreSession, probation };
}

function setsEqual(
  left: ReadonlySet<string>,
  right: ReadonlySet<string>,
): boolean {
  if (left.size !== right.size) {
    return false;
  }
  for (const item of left) {
    if (!right.has(item)) {
      return false;
    }
  }
  return true;
}

function resolveClient(
  overrides: Partial<SourceMonitorClient> | undefined,
): SourceMonitorClient {
  if (overrides === undefined) {
    return DEFAULT_CLIENT;
  }
  return {
    fetchSources: overrides.fetchSources ?? DEFAULT_CLIENT.fetchSources,
    fetchSourceDetail:
      overrides.fetchSourceDetail ?? DEFAULT_CLIENT.fetchSourceDetail,
    fetchSourceRecords:
      overrides.fetchSourceRecords ?? DEFAULT_CLIENT.fetchSourceRecords,
    fetchSourceChangeEvents:
      overrides.fetchSourceChangeEvents ??
      DEFAULT_CLIENT.fetchSourceChangeEvents,
    triggerSourceRun:
      overrides.triggerSourceRun ?? DEFAULT_CLIENT.triggerSourceRun,
    rebaselineSource:
      overrides.rebaselineSource ?? DEFAULT_CLIENT.rebaselineSource,
    triggerSourceRepair:
      overrides.triggerSourceRepair ?? DEFAULT_CLIENT.triggerSourceRepair,
    fetchHealth: overrides.fetchHealth ?? DEFAULT_CLIENT.fetchHealth,
    startSourceExplore:
      overrides.startSourceExplore ?? DEFAULT_CLIENT.startSourceExplore,
    fetchSourceExploreSession:
      overrides.fetchSourceExploreSession ??
      DEFAULT_CLIENT.fetchSourceExploreSession,
    approveExploreSession:
      overrides.approveExploreSession ?? DEFAULT_CLIENT.approveExploreSession,
    rejectExploreSession:
      overrides.rejectExploreSession ?? DEFAULT_CLIENT.rejectExploreSession,
    reExploreSource:
      overrides.reExploreSource ?? DEFAULT_CLIENT.reExploreSource,
    fetchSourceProbation:
      overrides.fetchSourceProbation ?? DEFAULT_CLIENT.fetchSourceProbation,
    deleteUnapprovedSource:
      overrides.deleteUnapprovedSource ?? DEFAULT_CLIENT.deleteUnapprovedSource,
  };
}

/**
 * Coordinates M1 source monitoring state: initial REST hydration, coalesced SSE
 * invalidation, full reconnect hydration on disconnected -> connected transitions,
 * abort-safe source switching, manual run triggering with 409 conflict handling,
 * and cursor pagination for records and change events.
 */
export function useSourceMonitor(
  options: UseSourceMonitorOptions = {},
): UseSourceMonitorResult {
  const eventsUrl = options.eventsUrl ?? DEFAULT_EVENTS_URL;
  const reconnectDelayMs = options.reconnectDelayMs;
  const heartbeatTimeoutMs = options.heartbeatTimeoutMs;

  const initialPreferredSourceId = normalizeInitialSourceId(
    options.initialSourceId,
  );

  const [sources, setSources] = useState<readonly SourceSummaryDTO[]>([]);
  const [selectedSourceId, setSelectedSourceId] = useState<string | null>(
    initialPreferredSourceId,
  );
  const [detail, setDetail] = useState<SourceDetailDTO | null>(null);
  const [exploreSession, setExploreSession] =
    useState<ExploreSessionDTO | null>(null);
  const [probation, setProbation] = useState<ProbationStatusResponse | null>(
    null,
  );
  const [records, setRecords] = useState<readonly RecordDTO[]>([]);
  const [recordsTotalCount, setRecordsTotalCount] = useState(0);
  const [recordsNextCursor, setRecordsNextCursor] = useState<string | null>(
    null,
  );
  const [recordsIsStale, setRecordsIsStale] = useState(false);
  const [changeEvents, setChangeEvents] = useState<readonly ChangeEventDTO[]>(
    [],
  );
  const [eventsTotalCount, setEventsTotalCount] = useState(0);
  const [eventsNextCursor, setEventsNextCursor] = useState<string | null>(null);
  const [sseStatus, setSseStatus] = useState<ConnectionStatus>("connecting");
  const [isInitialLoading, setIsInitialLoading] = useState(true);
  const [isSourceLoading, setIsSourceLoading] = useState(false);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const [isLoadingMoreRecords, setIsLoadingMoreRecords] = useState(false);
  const [isLoadingMoreEvents, setIsLoadingMoreEvents] = useState(false);
  const [runningSourceIds, setRunningSourceIds] = useState<ReadonlySet<string>>(
    () => new Set(),
  );
  const [rebaseliningSourceIds, setRebaseliningSourceIds] = useState<
    ReadonlySet<string>
  >(() => new Set());
  const [repairStartingSourceIds, setRepairStartingSourceIds] = useState<
    ReadonlySet<string>
  >(() => new Set());
  const [llmConfigured, setLlmConfigured] = useState(false);
  const [browserAvailable, setBrowserAvailable] = useState(false);
  const [browserSandboxMode, setBrowserSandboxMode] =
    useState<BrowserSandboxMode>("unavailable");
  const [isMutatingExplore, setIsMutatingExplore] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [runNotice, setRunNotice] = useState<string | null>(null);
  const [rebaselineError, setRebaselineError] = useState<string | null>(null);
  const [rebaselineNotice, setRebaselineNotice] = useState<string | null>(null);
  const [repairError, setRepairError] = useState<string | null>(null);
  const [repairNotice, setRepairNotice] = useState<string | null>(null);

  const hasCustomClientWithoutFetchHealthRef = useRef(
    options.client !== undefined && options.client.fetchHealth === undefined,
  );
  hasCustomClientWithoutFetchHealthRef.current =
    options.client !== undefined && options.client.fetchHealth === undefined;

  // Latest option values kept in refs so callback & effect identities stay stable
  const clientRef = useRef<SourceMonitorClient>(resolveClient(options.client));
  clientRef.current = resolveClient(options.client);

  const eventSourceFactoryRef = useRef<EventSourceFactory | undefined>(
    options.eventSourceFactory,
  );
  eventSourceFactoryRef.current = options.eventSourceFactory;

  const onSseEventRef = useRef<((event: SSEEvent) => void) | undefined>(
    options.onSseEvent,
  );
  onSseEventRef.current = options.onSseEvent;

  const onSseReconnectRef = useRef<(() => void) | undefined>(
    options.onSseReconnect,
  );
  onSseReconnectRef.current = options.onSseReconnect;

  const debounceMsRef = useRef<number>(
    normalizeDebounceMs(options.invalidationDebounceMs),
  );
  debounceMsRef.current = normalizeDebounceMs(options.invalidationDebounceMs);

  const recordsPageLimitRef = useRef<number>(
    normalizePageLimit(options.recordsPageLimit, DEFAULT_RECORDS_PAGE_LIMIT),
  );
  recordsPageLimitRef.current = normalizePageLimit(
    options.recordsPageLimit,
    DEFAULT_RECORDS_PAGE_LIMIT,
  );

  const eventsPageLimitRef = useRef<number>(
    normalizePageLimit(options.eventsPageLimit, DEFAULT_EVENTS_PAGE_LIMIT),
  );
  eventsPageLimitRef.current = normalizePageLimit(
    options.eventsPageLimit,
    DEFAULT_EVENTS_PAGE_LIMIT,
  );

  // Lifecycle & mutable state refs for async race guards
  const mountedRef = useRef(false);
  const selectedSourceIdRef = useRef<string | null>(initialPreferredSourceId);
  const recordsRef = useRef<readonly RecordDTO[]>([]);
  const changeEventsRef = useRef<readonly ChangeEventDTO[]>([]);
  const recordsNextCursorRef = useRef<string | null>(null);
  const eventsNextCursorRef = useRef<string | null>(null);
  const isLoadingMoreRecordsRef = useRef(false);
  const isLoadingMoreEventsRef = useRef(false);

  // Monotonically increasing request sequence guards
  const sourcesSeqRef = useRef(0);
  const sourceDataSeqRef = useRef(0);
  const recordsMoreSeqRef = useRef(0);
  const eventsMoreSeqRef = useRef(0);
  const lastErrorFromSourcesOnlyRef = useRef(false);

  // Active AbortControllers
  const sourcesControllerRef = useRef<AbortController | null>(null);
  const sourceDataControllerRef = useRef<AbortController | null>(null);
  const recordsMoreControllerRef = useRef<AbortController | null>(null);
  const eventsMoreControllerRef = useRef<AbortController | null>(null);
  const runControllersRef = useRef<Set<AbortController>>(new Set());
  const mutationControllersRef = useRef<Set<AbortController>>(new Set());
  const activeExploreMutationsRef = useRef(0);

  // Coalesced SSE invalidation timer & scope
  const debounceTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pendingInvalidationScopeRef =
    useRef<PendingInvalidationScope>("none");

  // Running state tracking per source ID
  const manualRunningIdsRef = useRef<Set<string>>(new Set());
  const activeManualRunBySourceRef = useRef<Map<string, AbortController>>(
    new Map(),
  );
  const sseRunningIdsRef = useRef<Set<string>>(new Set());
  const serverRunningIdsRef = useRef<Set<string>>(new Set());
  const rebaselineInFlightIdsRef = useRef<Set<string>>(new Set());
  const repairInFlightIdsRef = useRef<Set<string>>(new Set());
  const healthControllerRef = useRef<AbortController | null>(null);
  const lastFinishedRunIdBySourceRef = useRef<Map<string, string>>(new Map());

  const syncRebaseliningState = useCallback((): void => {
    if (!mountedRef.current) {
      return;
    }
    const next = new Set<string>(rebaselineInFlightIdsRef.current);
    setRebaseliningSourceIds((prev) => (setsEqual(prev, next) ? prev : next));
  }, []);

  const syncRepairStartingState = useCallback((): void => {
    if (!mountedRef.current) {
      return;
    }
    const next = new Set<string>(repairInFlightIdsRef.current);
    setRepairStartingSourceIds((prev) => (setsEqual(prev, next) ? prev : next));
  }, []);

  const refreshHealthCapabilities = useCallback(async (): Promise<void> => {
    if (!mountedRef.current || hasCustomClientWithoutFetchHealthRef.current) {
      return;
    }
    healthControllerRef.current?.abort();
    const controller = new AbortController();
    healthControllerRef.current = controller;
    try {
      const health = await clientRef.current.fetchHealth(controller.signal);
      if (!mountedRef.current || controller.signal.aborted) {
        return;
      }
      setLlmConfigured(health.llm_configured === true);
      setBrowserAvailable(health.browser_available === true);
      setBrowserSandboxMode(health.browser_sandbox_mode ?? "unavailable");
    } catch {
      // Non-fatal capability probe: keep current llmConfigured value (defaults to false).
    } finally {
      if (healthControllerRef.current === controller) {
        healthControllerRef.current = null;
      }
    }
  }, []);

  const syncRunningState = useCallback((): void => {
    if (!mountedRef.current) {
      return;
    }
    const merged = new Set<string>();
    for (const id of manualRunningIdsRef.current) {
      merged.add(id);
    }
    for (const id of sseRunningIdsRef.current) {
      merged.add(id);
    }
    for (const id of serverRunningIdsRef.current) {
      merged.add(id);
    }
    setRunningSourceIds((prev) => (setsEqual(prev, merged) ? prev : merged));
  }, []);

  const clearDebounceTimer = useCallback((): void => {
    if (debounceTimerRef.current !== null) {
      clearTimeout(debounceTimerRef.current);
      debounceTimerRef.current = null;
    }
    pendingInvalidationScopeRef.current = "none";
  }, []);

  const abortPaginationRequests = useCallback((): void => {
    recordsMoreControllerRef.current?.abort();
    recordsMoreControllerRef.current = null;
    recordsMoreSeqRef.current += 1;
    if (isLoadingMoreRecordsRef.current) {
      isLoadingMoreRecordsRef.current = false;
      if (mountedRef.current) {
        setIsLoadingMoreRecords(false);
      }
    }

    eventsMoreControllerRef.current?.abort();
    eventsMoreControllerRef.current = null;
    eventsMoreSeqRef.current += 1;
    if (isLoadingMoreEventsRef.current) {
      isLoadingMoreEventsRef.current = false;
      if (mountedRef.current) {
        setIsLoadingMoreEvents(false);
      }
    }
  }, []);

  const clearSelectedSourceData = useCallback((): void => {
    recordsRef.current = [];
    changeEventsRef.current = [];
    recordsNextCursorRef.current = null;
    eventsNextCursorRef.current = null;
    setDetail(null);
    setExploreSession(null);
    setProbation(null);
    setRecords([]);
    setRecordsTotalCount(0);
    setRecordsNextCursor(null);
    setRecordsIsStale(false);
    setChangeEvents([]);
    setEventsTotalCount(0);
    setEventsNextCursor(null);
  }, []);

  const beginExploreMutation = useCallback((): AbortController => {
    const controller = new AbortController();
    mutationControllersRef.current.add(controller);
    activeExploreMutationsRef.current += 1;
    if (mountedRef.current) {
      setIsMutatingExplore(true);
    }
    return controller;
  }, []);

  const endExploreMutation = useCallback((controller: AbortController): void => {
    mutationControllersRef.current.delete(controller);
    activeExploreMutationsRef.current = Math.max(
      0,
      activeExploreMutationsRef.current - 1,
    );
    if (mountedRef.current && activeExploreMutationsRef.current === 0) {
      setIsMutatingExplore(false);
    }
  }, []);

  const applyServerRunningHintForDetail = useCallback(
    (nextDetail: SourceDetailDTO): void => {
      if (nextDetail.last_run_status === "running") {
        serverRunningIdsRef.current.add(nextDetail.source_id);
      } else {
        serverRunningIdsRef.current.delete(nextDetail.source_id);
      }
      syncRunningState();
    },
    [syncRunningState],
  );

  const reconcileRunningSetsFromSources = useCallback(
    (nextSources: readonly SourceSummaryDTO[]): void => {
      const presentIds = new Set(nextSources.map((s) => s.source_id));

      for (const id of [...sseRunningIdsRef.current]) {
        if (!presentIds.has(id)) {
          sseRunningIdsRef.current.delete(id);
        }
      }
      for (const id of [...serverRunningIdsRef.current]) {
        if (!presentIds.has(id)) {
          serverRunningIdsRef.current.delete(id);
        }
      }

      for (const source of nextSources) {
        if (source.last_run_status === "running") {
          serverRunningIdsRef.current.add(source.source_id);
        } else {
          serverRunningIdsRef.current.delete(source.source_id);
          sseRunningIdsRef.current.delete(source.source_id);
        }
      }
      syncRunningState();
    },
    [syncRunningState],
  );

  const refreshSourcesOnly = useCallback(async (): Promise<void> => {
    if (!mountedRef.current) {
      return;
    }

    sourcesControllerRef.current?.abort();
    const controller = new AbortController();
    sourcesControllerRef.current = controller;
    const sourcesSeq = ++sourcesSeqRef.current;

    try {
      const nextSources = await clientRef.current.fetchSources(
        controller.signal,
      );
      if (
        !mountedRef.current ||
        controller.signal.aborted ||
        sourcesSeq !== sourcesSeqRef.current
      ) {
        return;
      }
      setSources(nextSources);
      if (lastErrorFromSourcesOnlyRef.current) {
        lastErrorFromSourcesOnlyRef.current = false;
        setError(null);
      }
    } catch (err: unknown) {
      if (
        !mountedRef.current ||
        sourcesSeq !== sourcesSeqRef.current ||
        isAbortError(err, controller.signal)
      ) {
        return;
      }
      lastErrorFromSourcesOnlyRef.current = true;
      setError(formatErrorMessage(err, fallbackLoadError()));
    } finally {
      if (sourcesControllerRef.current === controller) {
        sourcesControllerRef.current = null;
      }
    }
  }, []);

  const refreshAll = useCallback(
    async (refreshOptions: RefreshAllOptions = {}): Promise<void> => {
      if (!mountedRef.current) {
        return;
      }

      const isInitial = refreshOptions.isInitial === true;
      const reconcileRunningFromServer =
        refreshOptions.reconcileRunningFromServer === true;
      const preserveError = refreshOptions.preserveError === true;

      clearDebounceTimer();
      sourcesControllerRef.current?.abort();
      sourcesControllerRef.current = null;
      sourceDataControllerRef.current?.abort();
      abortPaginationRequests();

      const controller = new AbortController();
      sourceDataControllerRef.current = controller;
      const sourcesSeq = ++sourcesSeqRef.current;
      const dataSeq = ++sourceDataSeqRef.current;

      const baseRecordsLimit = recordsPageLimitRef.current;
      const baseEventsLimit = eventsPageLimitRef.current;
      const refreshRecordsLimit = computeRefreshWindowLimit(
        recordsRef.current.length,
        baseRecordsLimit,
      );
      const refreshEventsLimit = computeRefreshWindowLimit(
        changeEventsRef.current.length,
        baseEventsLimit,
      );
      const currentSelectedId = selectedSourceIdRef.current;

      if (isInitial) {
        setIsInitialLoading(true);
      } else {
        setIsRefreshing(true);
      }

      const isStale = (): boolean =>
        !mountedRef.current ||
        controller.signal.aborted ||
        dataSeq !== sourceDataSeqRef.current;

      const applySourceBundle = (
        nextDetail: SourceDetailDTO,
        nextRecords: Awaited<ReturnType<typeof fetchSourceRecords>>,
        nextEvents: Awaited<ReturnType<typeof fetchSourceChangeEvents>>,
        nextExploreSession: ExploreSessionDTO | null,
        nextProbation: ProbationStatusResponse | null,
      ): void => {
        recordsRef.current = nextRecords.records;
        changeEventsRef.current = nextEvents.events;
        recordsNextCursorRef.current = nextRecords.next_cursor ?? null;
        eventsNextCursorRef.current = nextEvents.next_cursor ?? null;

        setDetail(nextDetail);
        setExploreSession(nextExploreSession);
        setProbation(nextProbation);
        setRecords(nextRecords.records);
        setRecordsTotalCount(nextRecords.total_count);
        setRecordsNextCursor(nextRecords.next_cursor ?? null);
        setRecordsIsStale(nextRecords.is_stale);
        setChangeEvents(nextEvents.events);
        setEventsTotalCount(nextEvents.total_count);
        setEventsNextCursor(nextEvents.next_cursor ?? null);
        if (!preserveError) {
          setError(null);
        }
        applyServerRunningHintForDetail(nextDetail);
      };

      try {
        if (isInitial || currentSelectedId === null) {
          const nextSources = await clientRef.current.fetchSources(
            controller.signal,
          );
          if (isStale()) {
            return;
          }

          if (sourcesSeq === sourcesSeqRef.current) {
            setSources(nextSources);
          }
          if (reconcileRunningFromServer) {
            reconcileRunningSetsFromSources(nextSources);
          }

          const preferredId = selectedSourceIdRef.current;
          const resolvedId =
            preferredId !== null &&
            nextSources.some((item) => item.source_id === preferredId)
              ? preferredId
              : (nextSources[0]?.source_id ?? null);

          if (resolvedId !== selectedSourceIdRef.current) {
            selectedSourceIdRef.current = resolvedId;
            setSelectedSourceId(resolvedId);
          }

          if (resolvedId === null) {
            clearSelectedSourceData();
            if (!preserveError) {
              setError(null);
            }
            return;
          }

          const bundle = await fetchSourceBundle(
            clientRef.current,
            resolvedId,
            baseRecordsLimit,
            baseEventsLimit,
            controller.signal,
          );
          if (isStale()) {
            return;
          }

          applySourceBundle(
            bundle.detail,
            bundle.records,
            bundle.events,
            bundle.exploreSession,
            bundle.probation,
          );
          return;
        }

        // Subsequent full refresh with known active source: fetch all 4 endpoints in parallel
        // Preserving loaded pagination window (M1b m1) up to MAX_PAGINATION_WINDOW_LIMIT (200)
        const [sourcesRes, detailRes, recordsRes, eventsRes] =
          await Promise.allSettled([
            clientRef.current.fetchSources(controller.signal),
            clientRef.current.fetchSourceDetail(
              currentSelectedId,
              controller.signal,
            ),
            clientRef.current.fetchSourceRecords(currentSelectedId, {
              status: "all",
              limit: refreshRecordsLimit,
              signal: controller.signal,
            }),
            clientRef.current.fetchSourceChangeEvents(currentSelectedId, {
              limit: refreshEventsLimit,
              signal: controller.signal,
            }),
          ]);

        if (isStale()) {
          return;
        }

        if (sourcesRes.status === "rejected") {
          if (isAbortError(sourcesRes.reason, controller.signal)) {
            return;
          }
          setError(
            formatErrorMessage(sourcesRes.reason, fallbackLoadError()),
          );
          return;
        }

        const nextSources = sourcesRes.value;
        if (sourcesSeq === sourcesSeqRef.current) {
          setSources(nextSources);
        }
        if (reconcileRunningFromServer) {
          reconcileRunningSetsFromSources(nextSources);
        }

        const selectedStillPresent = nextSources.some(
          (item) => item.source_id === currentSelectedId,
        );

        if (selectedStillPresent) {
          if (detailRes.status === "rejected") {
            if (!isAbortError(detailRes.reason, controller.signal)) {
              setError(
                formatErrorMessage(detailRes.reason, fallbackLoadError()),
              );
            }
            return;
          }
          if (recordsRes.status === "rejected") {
            if (!isAbortError(recordsRes.reason, controller.signal)) {
              setError(
                formatErrorMessage(recordsRes.reason, fallbackLoadError()),
              );
            }
            return;
          }
          if (eventsRes.status === "rejected") {
            if (!isAbortError(eventsRes.reason, controller.signal)) {
              setError(
                formatErrorMessage(eventsRes.reason, fallbackLoadError()),
              );
            }
            return;
          }

          const sidecars = await fetchM2cSidecars(
            clientRef.current,
            detailRes.value,
            controller.signal,
          );
          if (isStale()) {
            return;
          }

          applySourceBundle(
            detailRes.value,
            recordsRes.value,
            eventsRes.value,
            sidecars.exploreSession,
            sidecars.probation,
          );
          return;
        }

        // Previously selected source no longer exists in /api/sources: fall back cleanly
        const fallbackId = nextSources[0]?.source_id ?? null;
        selectedSourceIdRef.current = fallbackId;
        setSelectedSourceId(fallbackId);
        setRunNotice(null);
        setRebaselineError(null);
        setRebaselineNotice(null);
        setRepairError(null);
        setRepairNotice(null);
        clearSelectedSourceData();

        if (fallbackId === null) {
          if (!preserveError) {
            setError(null);
          }
          return;
        }

        const fallbackBundle = await fetchSourceBundle(
          clientRef.current,
          fallbackId,
          baseRecordsLimit,
          baseEventsLimit,
          controller.signal,
        );

        if (isStale()) {
          return;
        }

        applySourceBundle(
          fallbackBundle.detail,
          fallbackBundle.records,
          fallbackBundle.events,
          fallbackBundle.exploreSession,
          fallbackBundle.probation,
        );
      } catch (err: unknown) {
        if (isStale() || isAbortError(err, controller.signal)) {
          return;
        }
        setError(formatErrorMessage(err, fallbackLoadError()));
      } finally {
        if (sourceDataControllerRef.current === controller) {
          sourceDataControllerRef.current = null;
        }
        if (mountedRef.current && dataSeq === sourceDataSeqRef.current) {
          setIsInitialLoading(false);
          setIsSourceLoading(false);
          setIsRefreshing(false);
        }
      }
    },
    [
      abortPaginationRequests,
      applyServerRunningHintForDetail,
      clearDebounceTimer,
      clearSelectedSourceData,
      reconcileRunningSetsFromSources,
    ],
  );

  const loadSelectedSourceBundle = useCallback(
    async (targetSourceId: string): Promise<void> => {
      if (!mountedRef.current) {
        return;
      }

      sourceDataControllerRef.current?.abort();
      abortPaginationRequests();

      const controller = new AbortController();
      sourceDataControllerRef.current = controller;
      const dataSeq = ++sourceDataSeqRef.current;

      const recordsLimit = recordsPageLimitRef.current;
      const eventsLimit = eventsPageLimitRef.current;

      setIsSourceLoading(true);
      setIsRefreshing(false);

      const isStale = (): boolean =>
        !mountedRef.current ||
        controller.signal.aborted ||
        dataSeq !== sourceDataSeqRef.current ||
        selectedSourceIdRef.current !== targetSourceId;

      try {
        const bundle = await fetchSourceBundle(
          clientRef.current,
          targetSourceId,
          recordsLimit,
          eventsLimit,
          controller.signal,
        );

        if (isStale()) {
          return;
        }

        recordsRef.current = bundle.records.records;
        changeEventsRef.current = bundle.events.events;
        recordsNextCursorRef.current = bundle.records.next_cursor ?? null;
        eventsNextCursorRef.current = bundle.events.next_cursor ?? null;

        setDetail(bundle.detail);
        setExploreSession(bundle.exploreSession);
        setProbation(bundle.probation);
        setRecords(bundle.records.records);
        setRecordsTotalCount(bundle.records.total_count);
        setRecordsNextCursor(bundle.records.next_cursor ?? null);
        setRecordsIsStale(bundle.records.is_stale);
        setChangeEvents(bundle.events.events);
        setEventsTotalCount(bundle.events.total_count);
        setEventsNextCursor(bundle.events.next_cursor ?? null);
        setError(null);
        applyServerRunningHintForDetail(bundle.detail);
      } catch (err: unknown) {
        if (isStale() || isAbortError(err, controller.signal)) {
          return;
        }
        setError(formatErrorMessage(err, fallbackLoadError()));
      } finally {
        if (sourceDataControllerRef.current === controller) {
          sourceDataControllerRef.current = null;
        }
        if (mountedRef.current && dataSeq === sourceDataSeqRef.current) {
          setIsInitialLoading(false);
          setIsSourceLoading(false);
        }
      }
    },
    [abortPaginationRequests, applyServerRunningHintForDetail],
  );

  const flushInvalidation = useCallback((): void => {
    const scope = pendingInvalidationScopeRef.current;
    clearDebounceTimer();
    if (!mountedRef.current || scope === "none") {
      return;
    }

    if (scope === "full" || selectedSourceIdRef.current === null) {
      void refreshAll();
    } else {
      void refreshSourcesOnly();
    }
  }, [clearDebounceTimer, refreshAll, refreshSourcesOnly]);

  const scheduleInvalidation = useCallback(
    (scope: "sources_only" | "full", immediate: boolean): void => {
      if (!mountedRef.current) {
        return;
      }

      // Preserve the stronger scope ("full" dominates "sources_only") across a burst
      const nextScope: PendingInvalidationScope =
        pendingInvalidationScopeRef.current === "full" || scope === "full"
          ? "full"
          : "sources_only";
      pendingInvalidationScopeRef.current = nextScope;

      if (immediate) {
        flushInvalidation();
        return;
      }

      if (debounceTimerRef.current !== null) {
        clearTimeout(debounceTimerRef.current);
      }
      debounceTimerRef.current = setTimeout(() => {
        debounceTimerRef.current = null;
        flushInvalidation();
      }, debounceMsRef.current);
    },
    [flushInvalidation],
  );

  const handleSSEEvent = useCallback(
    (event: SSEEvent): void => {
      if (!mountedRef.current) {
        return;
      }

      const resolveScope = (sourceId: string): "full" | "sources_only" =>
        selectedSourceIdRef.current === null ||
        sourceId === selectedSourceIdRef.current
          ? "full"
          : "sources_only";

      switch (event.type) {
        case "system.heartbeat": {
          return;
        }
        case "run.started": {
          sseRunningIdsRef.current.add(event.source_id);
          syncRunningState();
          scheduleInvalidation(resolveScope(event.source_id), false);
          return;
        }
        case "fetch.completed":
        case "extract.completed":
        case "diff.computed": {
          scheduleInvalidation(resolveScope(event.source_id), false);
          return;
        }
        case "health.changed": {
          scheduleInvalidation(resolveScope(event.source_id), true);
          return;
        }
        case "explore.updated": {
          if (event.source_id === selectedSourceIdRef.current) {
            setExploreSession((prev) => {
              if (prev === null || prev.session_id !== event.payload.session_id) {
                return prev;
              }
              const nextState =
                event.payload.state === "awaiting_approval" &&
                prev.candidate_spec === null
                  ? prev.state
                  : event.payload.state;
              return {
                ...prev,
                state: nextState,
                turns_used: event.payload.turns_used,
                total_tokens: event.payload.total_tokens,
                preview_record_count: event.payload.preview_record_count,
                failure_reason: event.payload.failure_reason,
              };
            });
          }
          scheduleInvalidation(
            resolveScope(event.source_id),
            event.payload.state !== "running",
          );
          return;
        }
        case "graduation.changed": {
          scheduleInvalidation(resolveScope(event.source_id), true);
          return;
        }
        case "repair.started": {
          scheduleInvalidation(resolveScope(event.source_id), true);
          return;
        }
        case "repair.completed": {
          if (event.source_id === selectedSourceIdRef.current) {
            setRepairNotice(null);
          }
          scheduleInvalidation(resolveScope(event.source_id), true);
          return;
        }
        case "analyst.completed": {
          // Handled by companion hook useRadarsAndAlerts via onSseEvent
          return;
        }
        case "spec.updated": {
          scheduleInvalidation(resolveScope(event.source_id), true);
          return;
        }
        case "run.finished": {
          lastFinishedRunIdBySourceRef.current.set(
            event.source_id,
            event.run_id,
          );
          sseRunningIdsRef.current.delete(event.source_id);
          manualRunningIdsRef.current.delete(event.source_id);
          activeManualRunBySourceRef.current.delete(event.source_id);
          serverRunningIdsRef.current.delete(event.source_id);
          syncRunningState();
          if (event.source_id === selectedSourceIdRef.current) {
            setRunNotice(null);
          }
          scheduleInvalidation(resolveScope(event.source_id), true);
          return;
        }
      }
    },
    [scheduleInvalidation, syncRunningState],
  );

  // Mount hydration and unmount cleanup
  useEffect(() => {
    mountedRef.current = true;
    void refreshAll({ isInitial: true });
    void refreshHealthCapabilities();

    return () => {
      mountedRef.current = false;
      clearDebounceTimer();
      healthControllerRef.current?.abort();
      healthControllerRef.current = null;
      sourcesControllerRef.current?.abort();
      sourcesControllerRef.current = null;
      sourceDataControllerRef.current?.abort();
      sourceDataControllerRef.current = null;
      recordsMoreControllerRef.current?.abort();
      recordsMoreControllerRef.current = null;
      eventsMoreControllerRef.current?.abort();
      eventsMoreControllerRef.current = null;
      for (const controller of runControllersRef.current) {
        controller.abort();
      }
      runControllersRef.current.clear();
      for (const controller of mutationControllersRef.current) {
        controller.abort();
      }
      mutationControllersRef.current.clear();
      activeExploreMutationsRef.current = 0;
      rebaselineInFlightIdsRef.current.clear();
      repairInFlightIdsRef.current.clear();
      isLoadingMoreRecordsRef.current = false;
      isLoadingMoreEventsRef.current = false;
      activeManualRunBySourceRef.current.clear();
    };
  }, [clearDebounceTimer, refreshAll, refreshHealthCapabilities]);

  // SSE subscription & disconnected -> connected full reconnect hydration
  useEffect(() => {
    let effectActive = true;
    let wasDisconnected = false;

    const sseOptions: SSEConnectionOptions = {
      ...(reconnectDelayMs === undefined ? {} : { reconnectDelayMs }),
      ...(heartbeatTimeoutMs === undefined ? {} : { heartbeatTimeoutMs }),
    };

    const delegatedEventSourceFactory: EventSourceFactory = (
      targetUrl: string,
    ) => {
      const currentFactory = eventSourceFactoryRef.current;
      if (currentFactory !== undefined) {
        return currentFactory(targetUrl);
      }
      if (typeof globalThis.EventSource !== "function") {
        throw new Error("EventSource is not available in this environment");
      }
      return new globalThis.EventSource(targetUrl);
    };

    const connection = createSSEConnection(
      eventsUrl,
      {
        onStatusChange: (nextStatus) => {
          if (!effectActive || !mountedRef.current) {
            return;
          }
          setSseStatus(nextStatus);

          if (nextStatus === "disconnected") {
            wasDisconnected = true;
            clearDebounceTimer();
          } else if (nextStatus === "connected" && wasDisconnected) {
            wasDisconnected = false;
            void refreshAll({ reconcileRunningFromServer: true });
            void refreshHealthCapabilities();
            onSseReconnectRef.current?.();
          }
        },
        onEvent: (event) => {
          if (!effectActive || !mountedRef.current) {
            return;
          }
          handleSSEEvent(event);
          onSseEventRef.current?.(event);
        },
      },
      delegatedEventSourceFactory,
      sseOptions,
    );

    return () => {
      effectActive = false;
      clearDebounceTimer();
      connection.close();
    };
  }, [
    clearDebounceTimer,
    eventsUrl,
    handleSSEEvent,
    heartbeatTimeoutMs,
    reconnectDelayMs,
    refreshAll,
    refreshHealthCapabilities,
  ]);

  const selectSource = useCallback(
    (nextSourceId: string): void => {
      const trimmed = nextSourceId.trim();
      if (
        !mountedRef.current ||
        trimmed.length === 0 ||
        trimmed === selectedSourceIdRef.current
      ) {
        return;
      }

      // If an SSE invalidation for the previous source was queued, downgrade it to sidebar-only
      if (pendingInvalidationScopeRef.current === "full") {
        pendingInvalidationScopeRef.current = "sources_only";
      }

      selectedSourceIdRef.current = trimmed;
      setSelectedSourceId(trimmed);
      setRunNotice(null);
      setRebaselineError(null);
      setRebaselineNotice(null);
      setRepairError(null);
      setRepairNotice(null);
      setError(null);
      clearSelectedSourceData();
      void loadSelectedSourceBundle(trimmed);
    },
    [clearSelectedSourceData, loadSelectedSourceBundle],
  );

  const refresh = useCallback(async (): Promise<void> => {
    await refreshAll();
  }, [refreshAll]);

  const triggerRun = useCallback(async (): Promise<void> => {
    const targetSourceId = selectedSourceIdRef.current;
    if (
      !mountedRef.current ||
      targetSourceId === null ||
      manualRunningIdsRef.current.has(targetSourceId)
    ) {
      return;
    }

    const controller = new AbortController();
    runControllersRef.current.add(controller);
    activeManualRunBySourceRef.current.set(targetSourceId, controller);

    manualRunningIdsRef.current.add(targetSourceId);
    syncRunningState();
    setRunNotice(null);
    setRebaselineError(null);
    setRebaselineNotice(null);
    setRepairError(null);
    setRepairNotice(null);
    setError(null);

    const releaseManualRunIfCurrent = (): void => {
      if (activeManualRunBySourceRef.current.get(targetSourceId) === controller) {
        activeManualRunBySourceRef.current.delete(targetSourceId);
        manualRunningIdsRef.current.delete(targetSourceId);
        syncRunningState();
      }
    };

    try {
      const result = await clientRef.current.triggerSourceRun(
        targetSourceId,
        controller.signal,
      );
      if (!mountedRef.current || controller.signal.aborted) {
        return;
      }

      releaseManualRunIfCurrent();

      if (selectedSourceIdRef.current === targetSourceId && result.status === "ok") {
        setRunNotice(describeFinishedRun(result.records_extracted, result.changes_detected));
      }

      // If SSE run.finished already refreshed this exact run_id, skip redundant refetch
      const alreadyRefreshedRunId =
        lastFinishedRunIdBySourceRef.current.get(targetSourceId);
      if (alreadyRefreshedRunId === result.run_id) {
        return;
      }

      if (selectedSourceIdRef.current === targetSourceId) {
        await refreshAll();
      } else {
        await refreshSourcesOnly();
      }
    } catch (err: unknown) {
      if (!mountedRef.current || isAbortError(err, controller.signal)) {
        return;
      }

      releaseManualRunIfCurrent();

      if (err instanceof ApiError && err.isConflict) {
        if (selectedSourceIdRef.current === targetSourceId) {
          const notice =
            /\b(?:confirmed_drift|repairing)\b|repair is (?:already )?(?:active|in progress)/i.test(
              err.detail,
            )
              ? localizeApiErrorDetailTr(
                  err.status,
                  err.detail,
                  tx(RUN_CONFLICT_NOTICE_TR, RUN_CONFLICT_NOTICE_EN),
                )
              : tx(RUN_CONFLICT_NOTICE_TR, RUN_CONFLICT_NOTICE_EN);
          setRunNotice(notice);
          setError(null);
          await refreshAll();
        } else {
          await refreshSourcesOnly();
        }
        return;
      }

      if (selectedSourceIdRef.current === targetSourceId) {
        setRunNotice(null);
        setError(formatErrorMessage(err, fallbackRunError()));
      }
    } finally {
      runControllersRef.current.delete(controller);
    }
  }, [refreshAll, refreshSourcesOnly, syncRunningState]);

  const loadMoreRecords = useCallback(async (): Promise<void> => {
    const targetSourceId = selectedSourceIdRef.current;
    const cursor = recordsNextCursorRef.current;
    if (
      !mountedRef.current ||
      targetSourceId === null ||
      cursor === null ||
      isLoadingMoreRecordsRef.current
    ) {
      return;
    }

    recordsMoreControllerRef.current?.abort();
    const controller = new AbortController();
    recordsMoreControllerRef.current = controller;
    const seq = ++recordsMoreSeqRef.current;
    const baseDataSeq = sourceDataSeqRef.current;

    isLoadingMoreRecordsRef.current = true;
    setIsLoadingMoreRecords(true);

    const isStale = (): boolean =>
      !mountedRef.current ||
      controller.signal.aborted ||
      seq !== recordsMoreSeqRef.current ||
      baseDataSeq !== sourceDataSeqRef.current ||
      selectedSourceIdRef.current !== targetSourceId;

    try {
      const response = await clientRef.current.fetchSourceRecords(
        targetSourceId,
        {
          status: "all",
          limit: recordsPageLimitRef.current,
          cursor,
          signal: controller.signal,
        },
      );
      if (isStale()) {
        return;
      }

      const mergedRecords = appendUniqueByKey(
        recordsRef.current,
        response.records,
        (item) => item.record_key,
      );
      recordsRef.current = mergedRecords;
      recordsNextCursorRef.current = response.next_cursor ?? null;
      setRecords(mergedRecords);
      setRecordsTotalCount(response.total_count);
      setRecordsNextCursor(response.next_cursor ?? null);
      setRecordsIsStale(response.is_stale);
      setError(null);
    } catch (err: unknown) {
      if (isStale() || isAbortError(err, controller.signal)) {
        return;
      }
      if (err instanceof ApiError && (err.status === 400 || err.status === 422)) {
        recordsNextCursorRef.current = null;
        setRecordsNextCursor(null);
        try {
          const headResponse = await clientRef.current.fetchSourceRecords(
            targetSourceId,
            {
              status: "all",
              limit: recordsPageLimitRef.current,
              signal: controller.signal,
            },
          );
          if (isStale()) {
            return;
          }
          recordsRef.current = headResponse.records;
          recordsNextCursorRef.current = headResponse.next_cursor ?? null;
          setRecords(headResponse.records);
          setRecordsTotalCount(headResponse.total_count);
          setRecordsNextCursor(headResponse.next_cursor ?? null);
          setRecordsIsStale(headResponse.is_stale);
          setError(null);
        } catch (fallbackErr: unknown) {
          if (isStale() || isAbortError(fallbackErr, controller.signal)) {
            return;
          }
          setError(formatErrorMessage(fallbackErr, fallbackLoadError()));
        }
        return;
      }
      setError(formatErrorMessage(err, fallbackLoadError()));
    } finally {
      if (recordsMoreControllerRef.current === controller) {
        recordsMoreControllerRef.current = null;
      }
      if (mountedRef.current && seq === recordsMoreSeqRef.current) {
        isLoadingMoreRecordsRef.current = false;
        setIsLoadingMoreRecords(false);
      }
    }
  }, []);

  const loadMoreEvents = useCallback(async (): Promise<void> => {
    const targetSourceId = selectedSourceIdRef.current;
    const cursor = eventsNextCursorRef.current;
    if (
      !mountedRef.current ||
      targetSourceId === null ||
      cursor === null ||
      isLoadingMoreEventsRef.current
    ) {
      return;
    }

    eventsMoreControllerRef.current?.abort();
    const controller = new AbortController();
    eventsMoreControllerRef.current = controller;
    const seq = ++eventsMoreSeqRef.current;
    const baseDataSeq = sourceDataSeqRef.current;

    isLoadingMoreEventsRef.current = true;
    setIsLoadingMoreEvents(true);

    const isStale = (): boolean =>
      !mountedRef.current ||
      controller.signal.aborted ||
      seq !== eventsMoreSeqRef.current ||
      baseDataSeq !== sourceDataSeqRef.current ||
      selectedSourceIdRef.current !== targetSourceId;

    try {
      const response = await clientRef.current.fetchSourceChangeEvents(
        targetSourceId,
        {
          limit: eventsPageLimitRef.current,
          cursor,
          signal: controller.signal,
        },
      );
      if (isStale()) {
        return;
      }

      const mergedEvents = appendUniqueByKey(
        changeEventsRef.current,
        response.events,
        (item) => item.event_id,
      );
      changeEventsRef.current = mergedEvents;
      eventsNextCursorRef.current = response.next_cursor ?? null;
      setChangeEvents(mergedEvents);
      setEventsTotalCount(response.total_count);
      setEventsNextCursor(response.next_cursor ?? null);
      setError(null);
    } catch (err: unknown) {
      if (isStale() || isAbortError(err, controller.signal)) {
        return;
      }
      if (err instanceof ApiError && (err.status === 400 || err.status === 422)) {
        eventsNextCursorRef.current = null;
        setEventsNextCursor(null);
        try {
          const headResponse = await clientRef.current.fetchSourceChangeEvents(
            targetSourceId,
            {
              limit: eventsPageLimitRef.current,
              signal: controller.signal,
            },
          );
          if (isStale()) {
            return;
          }
          changeEventsRef.current = headResponse.events;
          eventsNextCursorRef.current = headResponse.next_cursor ?? null;
          setChangeEvents(headResponse.events);
          setEventsTotalCount(headResponse.total_count);
          setEventsNextCursor(headResponse.next_cursor ?? null);
          setError(null);
        } catch (fallbackErr: unknown) {
          if (isStale() || isAbortError(fallbackErr, controller.signal)) {
            return;
          }
          setError(formatErrorMessage(fallbackErr, fallbackLoadError()));
        }
        return;
      }
      setError(formatErrorMessage(err, fallbackLoadError()));
    } finally {
      if (eventsMoreControllerRef.current === controller) {
        eventsMoreControllerRef.current = null;
      }
      if (mountedRef.current && seq === eventsMoreSeqRef.current) {
        isLoadingMoreEventsRef.current = false;
        setIsLoadingMoreEvents(false);
      }
    }
  }, []);

  const startExplore = useCallback(
    async (payload: ExploreStartRequest): Promise<ExploreStartResponse> => {
      if (!mountedRef.current) {
        throw new DOMException("Component unmounted", "AbortError");
      }
      if (activeExploreMutationsRef.current > 0) {
        throw new ApiError(
          409,
          tx(
            "Başka bir inceleme işlemi sürüyor",
            "Another page review step is already running",
          ),
        );
      }
      const controller = beginExploreMutation();
      try {
        const res = await clientRef.current.startSourceExplore(
          payload,
          controller.signal,
        );
        if (!mountedRef.current || controller.signal.aborted) {
          return res;
        }

        clearDebounceTimer();
        sourceDataControllerRef.current?.abort();
        abortPaginationRequests();
        clearSelectedSourceData();

        selectedSourceIdRef.current = res.source.source_id;
        setSelectedSourceId(res.source.source_id);
        setSources((prev) => {
          const withoutDup = prev.filter(
            (item) => item.source_id !== res.source.source_id,
          );
          return [...withoutDup, res.source];
        });
        setExploreSession(res.session);
        setProbation(null);
        setRunNotice(null);
        setRebaselineError(null);
        setRebaselineNotice(null);
        setError(null);

        await refreshAll();
        return res;
      } finally {
        endExploreMutation(controller);
      }
    },
    [
      abortPaginationRequests,
      beginExploreMutation,
      clearDebounceTimer,
      clearSelectedSourceData,
      endExploreMutation,
      refreshAll,
    ],
  );

  const approveSession = useCallback(
    async (
      sessionId: string,
      options?: ExploreApproveOptions,
    ): Promise<ExploreApproveResponse | null> => {
      if (!mountedRef.current || activeExploreMutationsRef.current > 0) {
        return null;
      }
      const originSourceId = selectedSourceIdRef.current;
      const controller = beginExploreMutation();
      setRunNotice(null);
      setError(null);
      try {
        const res =
          options !== undefined
            ? await clientRef.current.approveExploreSession(
                sessionId,
                controller.signal,
                options,
              )
            : await clientRef.current.approveExploreSession(
                sessionId,
                controller.signal,
              );
        if (!mountedRef.current || controller.signal.aborted) {
          return null;
        }
        if (selectedSourceIdRef.current === res.source.source_id) {
          setDetail(res.source);
          setExploreSession(res.session);
          await refreshAll();
        } else {
          await refreshSourcesOnly();
        }
        return res;
      } catch (err: unknown) {
        if (!mountedRef.current || isAbortError(err, controller.signal)) {
          return null;
        }
        const stillOnOrigin =
          originSourceId !== null &&
          selectedSourceIdRef.current === originSourceId;
        if (stillOnOrigin) {
          setError(formatErrorMessage(err, fallbackExploreActionError()));
          if (err instanceof ApiError && err.isConflict) {
            await refreshAll({ preserveError: true });
          }
        } else if (err instanceof ApiError && err.isConflict) {
          await refreshSourcesOnly();
        }
        return null;
      } finally {
        endExploreMutation(controller);
      }
    },
    [beginExploreMutation, endExploreMutation, refreshAll, refreshSourcesOnly],
  );

  const rejectSession = useCallback(
    async (
      sessionId: string,
      payload: ExploreRejectRequest,
    ): Promise<ExploreRejectResponse | null> => {
      if (!mountedRef.current || activeExploreMutationsRef.current > 0) {
        return null;
      }
      const originSourceId = selectedSourceIdRef.current;
      const controller = beginExploreMutation();
      setRunNotice(null);
      setError(null);
      try {
        const res = await clientRef.current.rejectExploreSession(
          sessionId,
          payload,
          controller.signal,
        );
        if (!mountedRef.current || controller.signal.aborted) {
          return null;
        }
        if (selectedSourceIdRef.current === res.rejected_session.source_id) {
          setExploreSession(res.next_session ?? res.rejected_session);
          await refreshAll();
        } else {
          await refreshSourcesOnly();
        }
        return res;
      } catch (err: unknown) {
        if (!mountedRef.current || isAbortError(err, controller.signal)) {
          return null;
        }
        const stillOnOrigin =
          originSourceId !== null &&
          selectedSourceIdRef.current === originSourceId;
        if (stillOnOrigin) {
          setError(formatErrorMessage(err, fallbackExploreActionError()));
          if (err instanceof ApiError && err.isConflict) {
            await refreshAll({ preserveError: true });
          }
        } else if (err instanceof ApiError && err.isConflict) {
          await refreshSourcesOnly();
        }
        return null;
      } finally {
        endExploreMutation(controller);
      }
    },
    [beginExploreMutation, endExploreMutation, refreshAll, refreshSourcesOnly],
  );

  const reExplore = useCallback(
    async (
      sourceId: string,
      payload: ReExploreRequest,
    ): Promise<ExploreSessionDTO | null> => {
      if (!mountedRef.current || activeExploreMutationsRef.current > 0) {
        return null;
      }
      const controller = beginExploreMutation();
      if (selectedSourceIdRef.current === sourceId) {
        setRunNotice(null);
        setError(null);
      }
      try {
        const res = await clientRef.current.reExploreSource(
          sourceId,
          payload,
          controller.signal,
        );
        if (!mountedRef.current || controller.signal.aborted) {
          return null;
        }
        if (selectedSourceIdRef.current === sourceId) {
          setExploreSession(res);
          await refreshAll();
        } else {
          await refreshSourcesOnly();
        }
        return res;
      } catch (err: unknown) {
        if (!mountedRef.current || isAbortError(err, controller.signal)) {
          return null;
        }
        if (selectedSourceIdRef.current === sourceId) {
          setError(formatErrorMessage(err, fallbackExploreActionError()));
          if (err instanceof ApiError && err.isConflict) {
            await refreshAll({ preserveError: true });
          }
        } else if (err instanceof ApiError && err.isConflict) {
          await refreshSourcesOnly();
        }
        return null;
      } finally {
        endExploreMutation(controller);
      }
    },
    [beginExploreMutation, endExploreMutation, refreshAll, refreshSourcesOnly],
  );

  const deleteSource = useCallback(
    async (
      sourceId: string,
      options?: { readonly confirm?: boolean },
    ): Promise<boolean> => {
      if (!mountedRef.current || activeExploreMutationsRef.current > 0) {
        return false;
      }
      const controller = beginExploreMutation();
      if (selectedSourceIdRef.current === sourceId) {
        setRunNotice(null);
        setError(null);
      }
      try {
        if (options?.confirm === true) {
          await clientRef.current.deleteUnapprovedSource(
            sourceId,
            controller.signal,
            { confirm: true },
          );
        } else {
          await clientRef.current.deleteUnapprovedSource(
            sourceId,
            controller.signal,
          );
        }
        if (!mountedRef.current || controller.signal.aborted) {
          return false;
        }
        setSources((prev) =>
          prev.filter((item) => item.source_id !== sourceId),
        );
        if (selectedSourceIdRef.current === sourceId) {
          selectedSourceIdRef.current = null;
          setSelectedSourceId(null);
          setRebaselineError(null);
          setRebaselineNotice(null);
          setRepairError(null);
          setRepairNotice(null);
          clearSelectedSourceData();
          await refreshAll();
        } else {
          await refreshSourcesOnly();
        }
        return true;
      } catch (err: unknown) {
        if (!mountedRef.current || isAbortError(err, controller.signal)) {
          return false;
        }
        if (selectedSourceIdRef.current === sourceId) {
          setError(formatErrorMessage(err, fallbackExploreActionError()));
        }
        return false;
      } finally {
        endExploreMutation(controller);
      }
    },
    [
      beginExploreMutation,
      clearSelectedSourceData,
      endExploreMutation,
      refreshAll,
      refreshSourcesOnly,
    ],
  );

  const rebaselineSourceAction = useCallback(
    async (sourceId: string): Promise<SourceRebaselineResponse | null> => {
      const trimmedId = sourceId.trim();
      if (
        !mountedRef.current ||
        trimmedId.length === 0 ||
        rebaselineInFlightIdsRef.current.has(trimmedId)
      ) {
        return null;
      }

      const controller = new AbortController();
      mutationControllersRef.current.add(controller);
      rebaselineInFlightIdsRef.current.add(trimmedId);
      syncRebaseliningState();

      if (selectedSourceIdRef.current === trimmedId) {
        setRebaselineError(null);
        setRebaselineNotice(null);
        setError(null);
      }

      try {
        const result = await clientRef.current.rebaselineSource(
          trimmedId,
          controller.signal,
        );
        if (!mountedRef.current || controller.signal.aborted) {
          return null;
        }

        const formattedCount = formatCount(result.new_baseline_count);
        const successNotice = tx(
          `Güncel liste yeni başlangıç noktası olarak kaydedildi (${formattedCount} kayıt)`,
          `Current list saved as the new starting point (${formattedCount} ${result.new_baseline_count === 1 ? "record" : "records"})`,
        );

        if (selectedSourceIdRef.current === trimmedId) {
          setDetail(result.source);
          setRebaselineError(null);
          setRebaselineNotice(successNotice);
          await refreshAll();
        } else {
          await refreshSourcesOnly();
        }
        return result;
      } catch (err: unknown) {
        if (!mountedRef.current || isAbortError(err, controller.signal)) {
          return null;
        }
        const localized = formatRebaselineErrorMessage(err);
        if (selectedSourceIdRef.current === trimmedId) {
          setRebaselineNotice(null);
          setRebaselineError(localized);
          if (err instanceof ApiError && err.isConflict) {
            await refreshAll({ preserveError: true });
          }
        } else if (err instanceof ApiError && err.isConflict) {
          await refreshSourcesOnly();
        }
        return null;
      } finally {
        mutationControllersRef.current.delete(controller);
        rebaselineInFlightIdsRef.current.delete(trimmedId);
        syncRebaseliningState();
      }
    },
    [refreshAll, refreshSourcesOnly, syncRebaseliningState],
  );

  const clearRebaselineFeedback = useCallback((): void => {
    setRebaselineError(null);
    setRebaselineNotice(null);
  }, []);

  const triggerRepairAction = useCallback(
    async (sourceId: string): Promise<SourceRepairStartResponse | null> => {
      const trimmedId = sourceId.trim();
      if (
        !mountedRef.current ||
        trimmedId.length === 0 ||
        repairInFlightIdsRef.current.has(trimmedId)
      ) {
        return null;
      }

      const controller = new AbortController();
      mutationControllersRef.current.add(controller);
      repairInFlightIdsRef.current.add(trimmedId);
      syncRepairStartingState();

      if (selectedSourceIdRef.current === trimmedId) {
        setRepairError(null);
        setRepairNotice(null);
        setError(null);
      }

      try {
        const result = await clientRef.current.triggerSourceRepair(
          trimmedId,
          controller.signal,
        );
        if (!mountedRef.current || controller.signal.aborted) {
          return null;
        }

        if (selectedSourceIdRef.current === trimmedId) {
          setRepairError(null);
          setRepairNotice(repairStartedNotice());
          await refreshAll();
        } else {
          await refreshSourcesOnly();
        }
        return result;
      } catch (err: unknown) {
        if (!mountedRef.current || isAbortError(err, controller.signal)) {
          return null;
        }
        const localized = formatRepairErrorMessage(err);
        if (selectedSourceIdRef.current === trimmedId) {
          setRepairNotice(null);
          setRepairError(localized);
          if (err instanceof ApiError && err.isConflict) {
            await refreshAll({ preserveError: true });
          }
        } else if (err instanceof ApiError && err.isConflict) {
          await refreshSourcesOnly();
        }
        return null;
      } finally {
        mutationControllersRef.current.delete(controller);
        repairInFlightIdsRef.current.delete(trimmedId);
        syncRepairStartingState();
      }
    },
    [refreshAll, refreshSourcesOnly, syncRepairStartingState],
  );

  const clearRepairFeedback = useCallback((): void => {
    setRepairError(null);
    setRepairNotice(null);
  }, []);

  const clearRunNotice = useCallback((): void => {
    setRunNotice(null);
  }, []);

  const isRunning =
    selectedSourceId !== null && runningSourceIds.has(selectedSourceId);
  const isRebaselining =
    selectedSourceId !== null && rebaseliningSourceIds.has(selectedSourceId);
  const isStartingRepair =
    selectedSourceId !== null && repairStartingSourceIds.has(selectedSourceId);

  return {
    sources,
    selectedSourceId,
    detail,
    exploreSession,
    probation,
    records,
    recordsTotalCount,
    recordsNextCursor,
    recordsIsStale,
    changeEvents,
    eventsTotalCount,
    eventsNextCursor,
    sseStatus,
    isInitialLoading,
    isSourceLoading,
    isRefreshing,
    isLoadingMoreRecords,
    isLoadingMoreEvents,
    isRunning,
    isRebaselining,
    isStartingRepair,
    isMutatingExplore,
    llmConfigured,
    browserAvailable,
    browserSandboxMode,
    error,
    runNotice,
    rebaselineError,
    rebaselineNotice,
    repairError,
    repairNotice,
    selectSource,
    refresh,
    triggerRun,
    rebaselineSourceAction,
    clearRebaselineFeedback,
    triggerRepairAction,
    clearRepairFeedback,
    startExplore,
    approveSession,
    rejectSession,
    reExplore,
    deleteSource,
    loadMoreRecords,
    loadMoreEvents,
    clearRunNotice,
  };
}
