import { useCallback, useEffect, useRef, useState } from "react";

import {
  ApiError,
  createRadar,
  deleteFeedback,
  deleteRadar,
  fetchAlerts,
  fetchBriefs,
  fetchFeedback,
  fetchRadarDetail,
  fetchRadars,
  markAlertRead,
  markAllAlertsRead,
  submitFeedback,
  triggerRadarRun,
  updateRadar,
  updateSourceSchedule,
  type AlertDTO,
  type AlertsReadAllResponse,
  type BriefDTO,
  type FeedbackCreateRequest,
  type FeedbackDTO,
  type RadarBatchStartResponse,
  type RadarCreateInput,
  type RadarDetailDTO,
  type RadarSummaryDTO,
  type RadarUpdateRequest,
  type SourceDetailDTO,
  type SourceScheduleUpdateRequest,
} from "../api/sourcesClient";
import type { FarenSSEEvent } from "../api/sseClient";
import { tx } from "../i18n";
import { localizeApiErrorDetailTr } from "../lib/recordView";

export const DEFAULT_ALERTS_PAGE_LIMIT = 50;
export const DEFAULT_SOURCE_BRIEFS_LIMIT = 10;
export const MAX_ALERTS_WINDOW_LIMIT = 200;
export const FEEDBACK_KEY_SEPARATOR = "\u001f";

export const RADAR_BATCH_CONFLICT_TR =
  "Bu grup için toplu kontrol zaten sürüyor";
export const RADAR_BATCH_CONFLICT_EN =
  "A check is already running for this group";
export const RADAR_EDIT_CONFLICT_TR =
  "Toplu kontrol sürerken grup değiştirilemez";
export const RADAR_EDIT_CONFLICT_EN =
  "The group can't be changed while a check is running";
export const RADAR_DELETE_CONFLICT_TR =
  "Toplu kontrol sürerken grup silinemez";
export const RADAR_DELETE_CONFLICT_EN =
  "The group can't be deleted while a check is running";
export const SCHEDULE_CONFLICT_TR =
  "İlgili grupta toplu kontrol sürerken grup üyeliği değiştirilemez";
export const SCHEDULE_CONFLICT_EN =
  "Group membership can't be changed while that group is running a check";

const fallbackRadarsLoadError = (): string =>
  tx(
    "Gruplar yüklenirken bir hata oluştu",
    "Something went wrong while loading groups",
  );
const fallbackRadarDetailError = (): string =>
  tx(
    "Grup ayrıntıları yüklenirken bir hata oluştu",
    "Something went wrong while loading group details",
  );
const fallbackBriefsLoadError = (): string =>
  tx(
    "Özetler yüklenirken bir hata oluştu",
    "Something went wrong while loading summaries",
  );
const fallbackAlertsLoadError = (): string =>
  tx(
    "Uyarılar yüklenirken bir hata oluştu",
    "Something went wrong while loading alerts",
  );
const fallbackRadarCreateError = (): string =>
  tx(
    "Grup oluşturulamadı",
    "Couldn't create the group",
  );
const fallbackRadarUpdateError = (): string =>
  tx(
    "Grup güncellenemedi",
    "Couldn't update the group",
  );
const fallbackRadarDeleteError = (): string =>
  tx(
    "Grup silinemedi",
    "Couldn't delete the group",
  );
const fallbackRadarRunError = (): string =>
  tx(
    "Grup kontrolü başlatılamadı",
    "Couldn't start the group check",
  );
const fallbackScheduleError = (): string =>
  tx(
    "Zamanlama ayarları güncellenemedi",
    "Couldn't update schedule settings",
  );
const fallbackAlertReadError = (): string =>
  tx(
    "Uyarı okundu olarak işaretlenemedi",
    "Couldn't mark the alert as read",
  );
const fallbackAlertsReadAllError = (): string =>
  tx(
    "Uyarılar okundu olarak işaretlenemedi",
    "Couldn't mark alerts as read",
  );
const fallbackFeedbackSaveError = (): string =>
  tx(
    "Geri bildirim kaydedilemedi",
    "Couldn't save feedback",
  );
const fallbackFeedbackDeleteError = (): string =>
  tx(
    "Geri bildirim kaldırılamadı",
    "Couldn't remove feedback",
  );

export function makeFeedbackKey(sourceId: string, recordKey: string): string {
  return `${sourceId}${FEEDBACK_KEY_SEPARATOR}${recordKey}`;
}

export interface RadarsAndAlertsClient {
  readonly fetchRadars: typeof fetchRadars;
  readonly createRadar: typeof createRadar;
  readonly fetchRadarDetail: typeof fetchRadarDetail;
  readonly updateRadar: typeof updateRadar;
  readonly deleteRadar: typeof deleteRadar;
  readonly triggerRadarRun: typeof triggerRadarRun;
  readonly updateSourceSchedule: typeof updateSourceSchedule;
  readonly fetchBriefs: typeof fetchBriefs;
  readonly fetchAlerts: typeof fetchAlerts;
  readonly markAlertRead: typeof markAlertRead;
  readonly markAllAlertsRead: typeof markAllAlertsRead;
  readonly fetchFeedback: typeof fetchFeedback;
  readonly submitFeedback: typeof submitFeedback;
  readonly deleteFeedback: typeof deleteFeedback;
}

export interface AlertsFilterUpdate {
  readonly unreadOnly?: boolean;
  readonly radarId?: string | null;
}

export interface UseRadarsAndAlertsOptions {
  readonly activeSourceId?: string | null;
  readonly initialRadarId?: string | null;
  readonly alertsPageLimit?: number;
  readonly sourceBriefsLimit?: number;
  readonly client?: Partial<RadarsAndAlertsClient>;
  readonly onSourceScheduleUpdated?: (detail: SourceDetailDTO) => void;
  readonly onRadarMembershipChanged?: () => void;
}

export interface UseRadarsAndAlertsResult {
  readonly radars: readonly RadarSummaryDTO[];
  readonly radarsLoading: boolean;
  readonly radarsError: string | null;
  readonly selectedRadarId: string | null;
  readonly selectRadar: (id: string | null) => void;
  readonly radarDetail: RadarDetailDTO | null;
  readonly radarDetailLoading: boolean;
  readonly radarDetailError: string | null;
  readonly sourceBriefs: readonly BriefDTO[];
  readonly sourceBriefsLoading: boolean;
  readonly sourceBriefsError: string | null;
  readonly alerts: readonly AlertDTO[];
  readonly alertsNextCursor: string | null;
  readonly alertsLoading: boolean;
  readonly alertsLoadingMore: boolean;
  readonly alertsError: string | null;
  readonly unreadAlertCount: number;
  readonly alertsUnreadOnly: boolean;
  readonly alertsRadarFilter: string | null;
  readonly feedbackByKey: Readonly<Record<string, FeedbackDTO>>;
  readonly isMutatingRadar: boolean;
  readonly radarActionError: string | null;
  readonly radarActionNotice: string | null;
  readonly runningRadarIds: ReadonlySet<string>;
  readonly isUpdatingSchedule: boolean;
  readonly scheduleError: string | null;
  readonly isMutatingAlert: boolean;
  readonly isMutatingFeedback: boolean;
  readonly feedbackError: string | null;
  readonly loadMoreAlerts: () => Promise<void>;
  readonly setAlertsFilter: (filter: AlertsFilterUpdate) => void;
  readonly createRadarAction: (
    body: RadarCreateInput,
  ) => Promise<RadarDetailDTO | null>;
  readonly updateRadarAction: (
    radarId: string,
    body: RadarUpdateRequest,
  ) => Promise<RadarDetailDTO | null>;
  readonly deleteRadarAction: (radarId: string) => Promise<boolean>;
  readonly triggerRadarRunAction: (
    radarId: string,
  ) => Promise<RadarBatchStartResponse | null>;
  readonly updateSourceScheduleAction: (
    sourceId: string,
    body: SourceScheduleUpdateRequest,
  ) => Promise<SourceDetailDTO | null>;
  readonly markAlertReadAction: (alertId: string) => Promise<AlertDTO | null>;
  readonly markAllAlertsReadAction: (
    radarId?: string | null,
  ) => Promise<AlertsReadAllResponse | null>;
  readonly submitFeedbackAction: (
    body: FeedbackCreateRequest,
  ) => Promise<FeedbackDTO | null>;
  readonly deleteFeedbackAction: (
    feedbackId: string,
    sourceId: string,
    recordKey: string,
  ) => Promise<boolean>;
  readonly handleSseEvent: (event: FarenSSEEvent) => void;
  readonly refreshRadars: () => Promise<void>;
  readonly refreshRadarDetail: () => Promise<void>;
  readonly refreshSourceBriefs: () => Promise<void>;
  readonly refreshAlerts: () => Promise<void>;
  readonly refreshAll: () => Promise<void>;
  readonly clearRadarActionError: () => void;
  readonly clearRadarActionNotice: () => void;
  readonly clearScheduleError: () => void;
  readonly clearFeedbackError: () => void;
}

const DEFAULT_CLIENT: RadarsAndAlertsClient = {
  fetchRadars,
  createRadar,
  fetchRadarDetail,
  updateRadar,
  deleteRadar,
  triggerRadarRun,
  updateSourceSchedule,
  fetchBriefs,
  fetchAlerts,
  markAlertRead,
  markAllAlertsRead,
  fetchFeedback,
  submitFeedback,
  deleteFeedback,
};

function resolveClient(
  overrides: Partial<RadarsAndAlertsClient> | undefined,
): RadarsAndAlertsClient {
  if (overrides === undefined) {
    return DEFAULT_CLIENT;
  }
  return {
    fetchRadars: overrides.fetchRadars ?? DEFAULT_CLIENT.fetchRadars,
    createRadar: overrides.createRadar ?? DEFAULT_CLIENT.createRadar,
    fetchRadarDetail:
      overrides.fetchRadarDetail ?? DEFAULT_CLIENT.fetchRadarDetail,
    updateRadar: overrides.updateRadar ?? DEFAULT_CLIENT.updateRadar,
    deleteRadar: overrides.deleteRadar ?? DEFAULT_CLIENT.deleteRadar,
    triggerRadarRun:
      overrides.triggerRadarRun ?? DEFAULT_CLIENT.triggerRadarRun,
    updateSourceSchedule:
      overrides.updateSourceSchedule ?? DEFAULT_CLIENT.updateSourceSchedule,
    fetchBriefs: overrides.fetchBriefs ?? DEFAULT_CLIENT.fetchBriefs,
    fetchAlerts: overrides.fetchAlerts ?? DEFAULT_CLIENT.fetchAlerts,
    markAlertRead: overrides.markAlertRead ?? DEFAULT_CLIENT.markAlertRead,
    markAllAlertsRead:
      overrides.markAllAlertsRead ?? DEFAULT_CLIENT.markAllAlertsRead,
    fetchFeedback: overrides.fetchFeedback ?? DEFAULT_CLIENT.fetchFeedback,
    submitFeedback: overrides.submitFeedback ?? DEFAULT_CLIENT.submitFeedback,
    deleteFeedback: overrides.deleteFeedback ?? DEFAULT_CLIENT.deleteFeedback,
  };
}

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
  if (error instanceof ApiError) {
    return localizeApiErrorDetailTr(error.status, error.detail, fallback);
  }
  if (error instanceof Error) {
    return localizeApiErrorDetailTr(null, error.message, fallback);
  }
  return fallback;
}

function normalizeOptionalId(
  value: string | null | undefined,
): string | null {
  if (typeof value !== "string") {
    return null;
  }
  const trimmed = value.trim();
  return trimmed.length > 0 ? trimmed : null;
}

function normalizePositiveLimit(
  value: number | undefined,
  fallback: number,
): number {
  if (value !== undefined && Number.isSafeInteger(value) && value >= 1) {
    return value;
  }
  return fallback;
}

function computeAlertsRefreshLimit(
  loadedCount: number,
  baseLimit: number,
): number {
  if (loadedCount <= baseLimit) {
    return baseLimit;
  }
  return Math.min(loadedCount, MAX_ALERTS_WINDOW_LIMIT);
}

function appendUniqueAlerts(
  previous: readonly AlertDTO[],
  incoming: readonly AlertDTO[],
): AlertDTO[] {
  const seen = new Set<string>();
  const merged: AlertDTO[] = [];
  for (const item of previous) {
    if (!seen.has(item.alert_id)) {
      seen.add(item.alert_id);
      merged.push(item);
    }
  }
  for (const item of incoming) {
    if (!seen.has(item.alert_id)) {
      seen.add(item.alert_id);
      merged.push(item);
    }
  }
  return merged;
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

function buildFeedbackMap(
  items: readonly FeedbackDTO[],
): Readonly<Record<string, FeedbackDTO>> {
  const next: Record<string, FeedbackDTO> = {};
  for (const item of items) {
    next[makeFeedbackKey(item.source_id, item.record_key)] = item;
  }
  return next;
}

/**
 * Companion M3 hook (D6) managing multi-source Radars, Analyst Briefs,
 * cursor-paginated Web Alerts, per-record Feedback votes, schedule updates,
 * and abort-safe SSE invalidations without opening a duplicate EventSource.
 */
export function useRadarsAndAlerts(
  options: UseRadarsAndAlertsOptions = {},
): UseRadarsAndAlertsResult {
  const normalizedActiveSourceId = normalizeOptionalId(options.activeSourceId);
  const initialSelectedRadarId = normalizeOptionalId(options.initialRadarId);

  const [radars, setRadars] = useState<readonly RadarSummaryDTO[]>([]);
  const [radarsLoading, setRadarsLoading] = useState(true);
  const [radarsError, setRadarsError] = useState<string | null>(null);

  const [selectedRadarId, setSelectedRadarId] = useState<string | null>(
    initialSelectedRadarId,
  );
  const [radarDetail, setRadarDetail] = useState<RadarDetailDTO | null>(null);
  const [radarDetailLoading, setRadarDetailLoading] = useState(
    initialSelectedRadarId !== null,
  );
  const [radarDetailError, setRadarDetailError] = useState<string | null>(null);

  const [sourceBriefs, setSourceBriefs] = useState<readonly BriefDTO[]>([]);
  const [sourceBriefsLoading, setSourceBriefsLoading] = useState(
    normalizedActiveSourceId !== null,
  );
  const [sourceBriefsError, setSourceBriefsError] = useState<string | null>(
    null,
  );

  const [alerts, setAlerts] = useState<readonly AlertDTO[]>([]);
  const [alertsNextCursor, setAlertsNextCursor] = useState<string | null>(null);
  const [alertsLoading, setAlertsLoading] = useState(true);
  const [alertsLoadingMore, setAlertsLoadingMore] = useState(false);
  const [alertsError, setAlertsError] = useState<string | null>(null);
  const [unreadAlertCount, setUnreadAlertCount] = useState(0);
  const [alertsUnreadOnly, setAlertsUnreadOnly] = useState(false);
  const [alertsRadarFilter, setAlertsRadarFilter] = useState<string | null>(
    null,
  );

  const [feedbackByKey, setFeedbackByKey] = useState<
    Readonly<Record<string, FeedbackDTO>>
  >({});

  const [isMutatingRadar, setIsMutatingRadar] = useState(false);
  const [radarActionError, setRadarActionError] = useState<string | null>(null);
  const [radarActionNotice, setRadarActionNotice] = useState<string | null>(
    null,
  );
  const [runningRadarIds, setRunningRadarIds] = useState<ReadonlySet<string>>(
    () => new Set(),
  );
  const [isUpdatingSchedule, setIsUpdatingSchedule] = useState(false);
  const [scheduleError, setScheduleError] = useState<string | null>(null);
  const [isMutatingAlert, setIsMutatingAlert] = useState(false);
  const [isMutatingFeedback, setIsMutatingFeedback] = useState(false);
  const [feedbackError, setFeedbackError] = useState<string | null>(null);

  // Latest option values kept in refs for stable callback identities
  const clientRef = useRef<RadarsAndAlertsClient>(
    resolveClient(options.client),
  );
  clientRef.current = resolveClient(options.client);

  const alertsPageLimitRef = useRef<number>(
    normalizePositiveLimit(options.alertsPageLimit, DEFAULT_ALERTS_PAGE_LIMIT),
  );
  alertsPageLimitRef.current = normalizePositiveLimit(
    options.alertsPageLimit,
    DEFAULT_ALERTS_PAGE_LIMIT,
  );

  const sourceBriefsLimitRef = useRef<number>(
    normalizePositiveLimit(
      options.sourceBriefsLimit,
      DEFAULT_SOURCE_BRIEFS_LIMIT,
    ),
  );
  sourceBriefsLimitRef.current = normalizePositiveLimit(
    options.sourceBriefsLimit,
    DEFAULT_SOURCE_BRIEFS_LIMIT,
  );

  const onSourceScheduleUpdatedRef = useRef<
    ((detail: SourceDetailDTO) => void) | undefined
  >(options.onSourceScheduleUpdated);
  onSourceScheduleUpdatedRef.current = options.onSourceScheduleUpdated;

  const onRadarMembershipChangedRef = useRef<(() => void) | undefined>(
    options.onRadarMembershipChanged,
  );
  onRadarMembershipChangedRef.current = options.onRadarMembershipChanged;

  // Lifecycle & race-guard refs
  const mountedRef = useRef(false);
  const activeSourceIdRef = useRef<string | null>(normalizedActiveSourceId);
  activeSourceIdRef.current = normalizedActiveSourceId;
  const selectedRadarIdRef = useRef<string | null>(initialSelectedRadarId);
  const radarDetailRef = useRef<RadarDetailDTO | null>(null);
  const alertsRef = useRef<readonly AlertDTO[]>([]);
  const alertsNextCursorRef = useRef<string | null>(null);
  const unreadAlertCountRef = useRef(0);
  const alertsUnreadOnlyRef = useRef(false);
  const alertsRadarFilterRef = useRef<string | null>(null);
  const isLoadingMoreAlertsRef = useRef(false);
  const sourceFeedbackMapRef = useRef<Readonly<Record<string, FeedbackDTO>>>(
    {},
  );
  const radarFeedbackMapRef = useRef<Readonly<Record<string, FeedbackDTO>>>({});
  const inFlightAlertReadsRef = useRef<Map<string, Promise<AlertDTO | null>>>(
    new Map(),
  );

  // Monotonic sequence counters
  const radarsSeqRef = useRef(0);
  const radarDetailSeqRef = useRef(0);
  const sourceBriefsSeqRef = useRef(0);
  const alertsSeqRef = useRef(0);
  const alertsMoreSeqRef = useRef(0);
  const sourceFeedbackSeqRef = useRef(0);
  const radarFeedbackSeqRef = useRef(0);

  // Active AbortControllers
  const radarsControllerRef = useRef<AbortController | null>(null);
  const radarDetailControllerRef = useRef<AbortController | null>(null);
  const sourceBriefsControllerRef = useRef<AbortController | null>(null);
  const alertsControllerRef = useRef<AbortController | null>(null);
  const alertsMoreControllerRef = useRef<AbortController | null>(null);
  const sourceFeedbackControllerRef = useRef<AbortController | null>(null);
  const radarFeedbackControllerRef = useRef<AbortController | null>(null);
  const mutationControllersRef = useRef<Set<AbortController>>(new Set());

  const activeRadarMutationsRef = useRef(0);
  const activeScheduleMutationsRef = useRef(0);
  const activeAlertMutationsRef = useRef(0);
  const activeFeedbackMutationsRef = useRef(0);

  const trackMutationController = useCallback((): AbortController => {
    const controller = new AbortController();
    mutationControllersRef.current.add(controller);
    return controller;
  }, []);

  const releaseMutationController = useCallback(
    (controller: AbortController): void => {
      mutationControllersRef.current.delete(controller);
    },
    [],
  );

  const syncFeedbackByKey = useCallback((): void => {
    if (!mountedRef.current) {
      return;
    }
    setFeedbackByKey({
      ...radarFeedbackMapRef.current,
      ...sourceFeedbackMapRef.current,
    });
  }, []);

  const clearSourceFeedbackScope = useCallback((): void => {
    sourceFeedbackControllerRef.current?.abort();
    sourceFeedbackControllerRef.current = null;
    sourceFeedbackSeqRef.current += 1;
    sourceFeedbackMapRef.current = {};
    syncFeedbackByKey();
  }, [syncFeedbackByKey]);

  const clearRadarFeedbackScope = useCallback((): void => {
    radarFeedbackControllerRef.current?.abort();
    radarFeedbackControllerRef.current = null;
    radarFeedbackSeqRef.current += 1;
    radarFeedbackMapRef.current = {};
    syncFeedbackByKey();
  }, [syncFeedbackByKey]);

  const loadFeedbackScope = useCallback(
    async (
      scope:
        | { readonly kind: "source"; readonly sourceId: string }
        | { readonly kind: "radar"; readonly radarId: string },
    ): Promise<void> => {
      if (!mountedRef.current) {
        return;
      }

      const isSourceScope = scope.kind === "source";
      const controllerRef = isSourceScope
        ? sourceFeedbackControllerRef
        : radarFeedbackControllerRef;
      const seqRef = isSourceScope ? sourceFeedbackSeqRef : radarFeedbackSeqRef;

      controllerRef.current?.abort();
      const controller = new AbortController();
      controllerRef.current = controller;
      const seq = ++seqRef.current;

      const isCurrentScope = (): boolean =>
        scope.kind === "source"
          ? activeSourceIdRef.current === scope.sourceId
          : selectedRadarIdRef.current === scope.radarId;

      try {
        const response = await clientRef.current.fetchFeedback(
          scope.kind === "source"
            ? { sourceId: scope.sourceId }
            : { radarId: scope.radarId },
          controller.signal,
        );
        if (
          !mountedRef.current ||
          controller.signal.aborted ||
          seq !== seqRef.current ||
          !isCurrentScope()
        ) {
          return;
        }
        const scopedMap = buildFeedbackMap(response.items);
        if (scope.kind === "source") {
          sourceFeedbackMapRef.current = scopedMap;
        } else {
          radarFeedbackMapRef.current = scopedMap;
        }
        syncFeedbackByKey();
      } catch (err: unknown) {
        if (
          !mountedRef.current ||
          seq !== seqRef.current ||
          !isCurrentScope() ||
          isAbortError(err, controller.signal)
        ) {
          return;
        }
        // Keep feedback load failures quiet so they never block workspace rendering
      } finally {
        if (controllerRef.current === controller) {
          controllerRef.current = null;
        }
      }
    },
    [syncFeedbackByKey],
  );

  const refreshRadars = useCallback(async (): Promise<void> => {
    if (!mountedRef.current) {
      return;
    }

    radarsControllerRef.current?.abort();
    const controller = new AbortController();
    radarsControllerRef.current = controller;
    const seq = ++radarsSeqRef.current;

    setRadarsLoading(true);
    try {
      const response = await clientRef.current.fetchRadars(controller.signal);
      if (
        !mountedRef.current ||
        controller.signal.aborted ||
        seq !== radarsSeqRef.current
      ) {
        return;
      }
      setRadars(response.radars);
      setRadarsError(null);
      const serverRunning = new Set(
        response.radars
          .filter((item) => item.batch_running)
          .map((item) => item.radar_id),
      );
      setRunningRadarIds((prev) =>
        setsEqual(prev, serverRunning) ? prev : serverRunning,
      );
    } catch (err: unknown) {
      if (
        !mountedRef.current ||
        seq !== radarsSeqRef.current ||
        isAbortError(err, controller.signal)
      ) {
        return;
      }
      setRadarsError(formatErrorMessage(err, fallbackRadarsLoadError()));
    } finally {
      if (radarsControllerRef.current === controller) {
        radarsControllerRef.current = null;
      }
      if (mountedRef.current && seq === radarsSeqRef.current) {
        setRadarsLoading(false);
      }
    }
  }, []);

  const loadRadarDetailForId = useCallback(
    async (radarId: string | null): Promise<void> => {
      if (!mountedRef.current) {
        return;
      }

      radarDetailControllerRef.current?.abort();
      radarDetailControllerRef.current = null;
      const seq = ++radarDetailSeqRef.current;

      if (radarId === null) {
        radarDetailRef.current = null;
        setRadarDetail(null);
        setRadarDetailError(null);
        setRadarDetailLoading(false);
        return;
      }

      const controller = new AbortController();
      radarDetailControllerRef.current = controller;
      setRadarDetailLoading(true);

      try {
        const detail = await clientRef.current.fetchRadarDetail(
          radarId,
          controller.signal,
        );
        if (
          !mountedRef.current ||
          controller.signal.aborted ||
          seq !== radarDetailSeqRef.current ||
          selectedRadarIdRef.current !== radarId
        ) {
          return;
        }
        radarDetailRef.current = detail;
        setRadarDetail(detail);
        setRadarDetailError(null);
      } catch (err: unknown) {
        if (
          !mountedRef.current ||
          seq !== radarDetailSeqRef.current ||
          selectedRadarIdRef.current !== radarId ||
          isAbortError(err, controller.signal)
        ) {
          return;
        }
        setRadarDetailError(
          formatErrorMessage(err, fallbackRadarDetailError()),
        );
      } finally {
        if (radarDetailControllerRef.current === controller) {
          radarDetailControllerRef.current = null;
        }
        if (mountedRef.current && seq === radarDetailSeqRef.current) {
          setRadarDetailLoading(false);
        }
      }
    },
    [],
  );

  const loadSourceBriefsForId = useCallback(
    async (sourceId: string | null): Promise<void> => {
      if (!mountedRef.current) {
        return;
      }

      sourceBriefsControllerRef.current?.abort();
      sourceBriefsControllerRef.current = null;
      const seq = ++sourceBriefsSeqRef.current;

      if (sourceId === null) {
        setSourceBriefs([]);
        setSourceBriefsError(null);
        setSourceBriefsLoading(false);
        return;
      }

      const controller = new AbortController();
      sourceBriefsControllerRef.current = controller;
      setSourceBriefsLoading(true);

      try {
        const response = await clientRef.current.fetchBriefs(
          {
            sourceId,
            limit: sourceBriefsLimitRef.current,
          },
          controller.signal,
        );
        if (
          !mountedRef.current ||
          controller.signal.aborted ||
          seq !== sourceBriefsSeqRef.current ||
          activeSourceIdRef.current !== sourceId
        ) {
          return;
        }
        setSourceBriefs(response.items);
        setSourceBriefsError(null);
      } catch (err: unknown) {
        if (
          !mountedRef.current ||
          seq !== sourceBriefsSeqRef.current ||
          activeSourceIdRef.current !== sourceId ||
          isAbortError(err, controller.signal)
        ) {
          return;
        }
        setSourceBriefsError(
          formatErrorMessage(err, fallbackBriefsLoadError()),
        );
      } finally {
        if (sourceBriefsControllerRef.current === controller) {
          sourceBriefsControllerRef.current = null;
        }
        if (mountedRef.current && seq === sourceBriefsSeqRef.current) {
          setSourceBriefsLoading(false);
        }
      }
    },
    [],
  );

  const abortAlertsLoadMore = useCallback((): void => {
    alertsMoreControllerRef.current?.abort();
    alertsMoreControllerRef.current = null;
    alertsMoreSeqRef.current += 1;
    if (isLoadingMoreAlertsRef.current) {
      isLoadingMoreAlertsRef.current = false;
      if (mountedRef.current) {
        setAlertsLoadingMore(false);
      }
    }
  }, []);

  const refreshAlertsInternal = useCallback(
    async (refreshOptions: { readonly preserveWindow?: boolean } = {}): Promise<void> => {
      if (!mountedRef.current) {
        return;
      }

      alertsControllerRef.current?.abort();
      abortAlertsLoadMore();

      const controller = new AbortController();
      alertsControllerRef.current = controller;
      const seq = ++alertsSeqRef.current;

      const limit =
        refreshOptions.preserveWindow === true
          ? computeAlertsRefreshLimit(
              alertsRef.current.length,
              alertsPageLimitRef.current,
            )
          : alertsPageLimitRef.current;

      setAlertsLoading(true);

      try {
        const response = await clientRef.current.fetchAlerts(
          {
            radarId: alertsRadarFilterRef.current,
            unreadOnly: alertsUnreadOnlyRef.current,
            limit,
          },
          controller.signal,
        );
        if (
          !mountedRef.current ||
          controller.signal.aborted ||
          seq !== alertsSeqRef.current
        ) {
          return;
        }
        alertsRef.current = response.items;
        alertsNextCursorRef.current = response.next_cursor ?? null;
        unreadAlertCountRef.current = response.unread_count;
        setAlerts(response.items);
        setAlertsNextCursor(response.next_cursor ?? null);
        setUnreadAlertCount(response.unread_count);
        setAlertsError(null);
      } catch (err: unknown) {
        if (
          !mountedRef.current ||
          seq !== alertsSeqRef.current ||
          isAbortError(err, controller.signal)
        ) {
          return;
        }
        setAlertsError(formatErrorMessage(err, fallbackAlertsLoadError()));
      } finally {
        if (alertsControllerRef.current === controller) {
          alertsControllerRef.current = null;
        }
        if (mountedRef.current && seq === alertsSeqRef.current) {
          setAlertsLoading(false);
        }
      }
    },
    [abortAlertsLoadMore],
  );

  const refreshAlerts = useCallback(async (): Promise<void> => {
    await refreshAlertsInternal({ preserveWindow: true });
  }, [refreshAlertsInternal]);

  const refreshRadarDetail = useCallback(async (): Promise<void> => {
    await loadRadarDetailForId(selectedRadarIdRef.current);
  }, [loadRadarDetailForId]);

  const refreshSourceBriefs = useCallback(async (): Promise<void> => {
    await loadSourceBriefsForId(activeSourceIdRef.current);
  }, [loadSourceBriefsForId]);

  const refreshAll = useCallback(async (): Promise<void> => {
    const currentSourceId = activeSourceIdRef.current;
    const currentRadarId = selectedRadarIdRef.current;
    await Promise.all([
      refreshRadars(),
      refreshAlerts(),
      loadSourceBriefsForId(currentSourceId),
      loadRadarDetailForId(currentRadarId),
      currentSourceId !== null
        ? loadFeedbackScope({ kind: "source", sourceId: currentSourceId })
        : Promise.resolve(),
      currentRadarId !== null
        ? loadFeedbackScope({ kind: "radar", radarId: currentRadarId })
        : Promise.resolve(),
    ]);
  }, [
    loadFeedbackScope,
    loadRadarDetailForId,
    loadSourceBriefsForId,
    refreshAlerts,
    refreshRadars,
  ]);

  // Mount hydration and unmount abort cleanup
  useEffect(() => {
    mountedRef.current = true;
    void refreshRadars();
    void refreshAlertsInternal({ preserveWindow: false });
    if (selectedRadarIdRef.current !== null) {
      void loadRadarDetailForId(selectedRadarIdRef.current);
      void loadFeedbackScope({
        kind: "radar",
        radarId: selectedRadarIdRef.current,
      });
    }

    return () => {
      mountedRef.current = false;
      radarsControllerRef.current?.abort();
      radarsControllerRef.current = null;
      radarDetailControllerRef.current?.abort();
      radarDetailControllerRef.current = null;
      sourceBriefsControllerRef.current?.abort();
      sourceBriefsControllerRef.current = null;
      alertsControllerRef.current?.abort();
      alertsControllerRef.current = null;
      alertsMoreControllerRef.current?.abort();
      alertsMoreControllerRef.current = null;
      sourceFeedbackControllerRef.current?.abort();
      sourceFeedbackControllerRef.current = null;
      radarFeedbackControllerRef.current?.abort();
      radarFeedbackControllerRef.current = null;
      for (const controller of mutationControllersRef.current) {
        controller.abort();
      }
      mutationControllersRef.current.clear();
      inFlightAlertReadsRef.current.clear();
      isLoadingMoreAlertsRef.current = false;
    };
  }, [
    loadFeedbackScope,
    loadRadarDetailForId,
    refreshAlertsInternal,
    refreshRadars,
  ]);

  // React to activeSourceId changes: clear stale source feedback, then fetch briefs + feedback
  useEffect(() => {
    if (!mountedRef.current) {
      return;
    }
    clearSourceFeedbackScope();
    void loadSourceBriefsForId(normalizedActiveSourceId);
    if (normalizedActiveSourceId !== null) {
      void loadFeedbackScope({
        kind: "source",
        sourceId: normalizedActiveSourceId,
      });
    }
  }, [
    clearSourceFeedbackScope,
    loadFeedbackScope,
    loadSourceBriefsForId,
    normalizedActiveSourceId,
  ]);

  const selectRadar = useCallback(
    (id: string | null): void => {
      if (!mountedRef.current) {
        return;
      }
      const nextId = normalizeOptionalId(id);
      if (nextId === selectedRadarIdRef.current) {
        return;
      }
      selectedRadarIdRef.current = nextId;
      setSelectedRadarId(nextId);
      setRadarActionError(null);
      setRadarActionNotice(null);
      clearRadarFeedbackScope();
      if (nextId === null) {
        void loadRadarDetailForId(null);
        return;
      }
      radarDetailRef.current = null;
      setRadarDetail(null);
      setRadarDetailError(null);
      void loadRadarDetailForId(nextId);
      void loadFeedbackScope({ kind: "radar", radarId: nextId });
    },
    [clearRadarFeedbackScope, loadFeedbackScope, loadRadarDetailForId],
  );

  const loadMoreAlerts = useCallback(async (): Promise<void> => {
    const cursor = alertsNextCursorRef.current;
    if (
      !mountedRef.current ||
      cursor === null ||
      isLoadingMoreAlertsRef.current
    ) {
      return;
    }

    alertsMoreControllerRef.current?.abort();
    const controller = new AbortController();
    alertsMoreControllerRef.current = controller;
    const seq = ++alertsMoreSeqRef.current;
    const baseAlertsSeq = alertsSeqRef.current;

    isLoadingMoreAlertsRef.current = true;
    setAlertsLoadingMore(true);

    const isStale = (): boolean =>
      !mountedRef.current ||
      controller.signal.aborted ||
      seq !== alertsMoreSeqRef.current ||
      baseAlertsSeq !== alertsSeqRef.current;

    try {
      const response = await clientRef.current.fetchAlerts(
        {
          radarId: alertsRadarFilterRef.current,
          unreadOnly: alertsUnreadOnlyRef.current,
          limit: alertsPageLimitRef.current,
          cursor,
        },
        controller.signal,
      );
      if (isStale()) {
        return;
      }
      const merged = appendUniqueAlerts(alertsRef.current, response.items);
      alertsRef.current = merged;
      alertsNextCursorRef.current = response.next_cursor ?? null;
      unreadAlertCountRef.current = response.unread_count;
      setAlerts(merged);
      setAlertsNextCursor(response.next_cursor ?? null);
      setUnreadAlertCount(response.unread_count);
      setAlertsError(null);
    } catch (err: unknown) {
      if (isStale() || isAbortError(err, controller.signal)) {
        return;
      }
      if (err instanceof ApiError && (err.status === 400 || err.status === 422)) {
        alertsNextCursorRef.current = null;
        setAlertsNextCursor(null);
        await refreshAlertsInternal({ preserveWindow: false });
        return;
      }
      setAlertsError(formatErrorMessage(err, fallbackAlertsLoadError()));
    } finally {
      if (alertsMoreControllerRef.current === controller) {
        alertsMoreControllerRef.current = null;
      }
      if (mountedRef.current && seq === alertsMoreSeqRef.current) {
        isLoadingMoreAlertsRef.current = false;
        setAlertsLoadingMore(false);
      }
    }
  }, [refreshAlertsInternal]);

  const setAlertsFilter = useCallback(
    (filter: AlertsFilterUpdate): void => {
      if (!mountedRef.current) {
        return;
      }
      if (filter.unreadOnly !== undefined) {
        alertsUnreadOnlyRef.current = filter.unreadOnly;
        setAlertsUnreadOnly(filter.unreadOnly);
      }
      if (filter.radarId !== undefined) {
        const normalized = normalizeOptionalId(filter.radarId);
        alertsRadarFilterRef.current = normalized;
        setAlertsRadarFilter(normalized);
      }
      void refreshAlertsInternal({ preserveWindow: false });
    },
    [refreshAlertsInternal],
  );

  const createRadarAction = useCallback(
    async (body: RadarCreateInput): Promise<RadarDetailDTO | null> => {
      if (!mountedRef.current) {
        return null;
      }
      const controller = trackMutationController();
      activeRadarMutationsRef.current += 1;
      setIsMutatingRadar(true);
      setRadarActionError(null);
      setRadarActionNotice(null);

      try {
        const created = await clientRef.current.createRadar(
          body,
          controller.signal,
        );
        if (!mountedRef.current || controller.signal.aborted) {
          return null;
        }
        radarDetailControllerRef.current?.abort();
        radarDetailControllerRef.current = null;
        radarDetailSeqRef.current += 1;
        selectedRadarIdRef.current = created.radar_id;
        radarDetailRef.current = created;
        setSelectedRadarId(created.radar_id);
        setRadarDetail(created);
        setRadarDetailError(null);
        setRadarDetailLoading(false);
        clearRadarFeedbackScope();
        if (created.sources.length > 0) {
          void loadFeedbackScope({ kind: "radar", radarId: created.radar_id });
        }
        await refreshRadars();
        if (body.source_ids && body.source_ids.length > 0) {
          onRadarMembershipChangedRef.current?.();
        }
        return created;
      } catch (err: unknown) {
        if (!mountedRef.current || isAbortError(err, controller.signal)) {
          return null;
        }
        if (err instanceof ApiError && err.isConflict) {
          setRadarActionError(tx(RADAR_EDIT_CONFLICT_TR, RADAR_EDIT_CONFLICT_EN));
        } else {
          setRadarActionError(
            formatErrorMessage(err, fallbackRadarCreateError()),
          );
        }
        return null;
      } finally {
        releaseMutationController(controller);
        activeRadarMutationsRef.current = Math.max(
          0,
          activeRadarMutationsRef.current - 1,
        );
        if (mountedRef.current && activeRadarMutationsRef.current === 0) {
          setIsMutatingRadar(false);
        }
      }
    },
    [
      clearRadarFeedbackScope,
      loadFeedbackScope,
      refreshRadars,
      releaseMutationController,
      trackMutationController,
    ],
  );

  const updateRadarAction = useCallback(
    async (
      radarId: string,
      body: RadarUpdateRequest,
    ): Promise<RadarDetailDTO | null> => {
      if (!mountedRef.current) {
        return null;
      }
      const controller = trackMutationController();
      activeRadarMutationsRef.current += 1;
      setIsMutatingRadar(true);
      setRadarActionError(null);
      setRadarActionNotice(null);

      try {
        const updated = await clientRef.current.updateRadar(
          radarId,
          body,
          controller.signal,
        );
        if (!mountedRef.current || controller.signal.aborted) {
          return null;
        }
        if (selectedRadarIdRef.current === radarId) {
          radarDetailControllerRef.current?.abort();
          radarDetailControllerRef.current = null;
          radarDetailSeqRef.current += 1;
          radarDetailRef.current = updated;
          setRadarDetail(updated);
          setRadarDetailError(null);
          setRadarDetailLoading(false);
          if (body.source_ids !== undefined) {
            void loadFeedbackScope({ kind: "radar", radarId });
          }
        }
        await refreshRadars();
        if (body.source_ids !== undefined) {
          onRadarMembershipChangedRef.current?.();
        }
        return updated;
      } catch (err: unknown) {
        if (!mountedRef.current || isAbortError(err, controller.signal)) {
          return null;
        }
        if (err instanceof ApiError && err.isConflict) {
          setRadarActionError(tx(RADAR_EDIT_CONFLICT_TR, RADAR_EDIT_CONFLICT_EN));
          await refreshRadars();
          if (selectedRadarIdRef.current === radarId) {
            await loadRadarDetailForId(radarId);
          }
        } else {
          setRadarActionError(
            formatErrorMessage(err, fallbackRadarUpdateError()),
          );
        }
        return null;
      } finally {
        releaseMutationController(controller);
        activeRadarMutationsRef.current = Math.max(
          0,
          activeRadarMutationsRef.current - 1,
        );
        if (mountedRef.current && activeRadarMutationsRef.current === 0) {
          setIsMutatingRadar(false);
        }
      }
    },
    [
      loadFeedbackScope,
      loadRadarDetailForId,
      refreshRadars,
      releaseMutationController,
      trackMutationController,
    ],
  );

  const deleteRadarAction = useCallback(
    async (radarId: string): Promise<boolean> => {
      if (!mountedRef.current) {
        return false;
      }
      const controller = trackMutationController();
      activeRadarMutationsRef.current += 1;
      setIsMutatingRadar(true);
      setRadarActionError(null);
      setRadarActionNotice(null);

      try {
        await clientRef.current.deleteRadar(radarId, controller.signal);
        if (!mountedRef.current || controller.signal.aborted) {
          return false;
        }
        setRadars((prev) => prev.filter((item) => item.radar_id !== radarId));
        if (selectedRadarIdRef.current === radarId) {
          radarDetailControllerRef.current?.abort();
          radarDetailControllerRef.current = null;
          radarDetailSeqRef.current += 1;
          selectedRadarIdRef.current = null;
          radarDetailRef.current = null;
          setSelectedRadarId(null);
          setRadarDetail(null);
          setRadarDetailError(null);
          setRadarDetailLoading(false);
          clearRadarFeedbackScope();
        }
        if (alertsRadarFilterRef.current === radarId) {
          alertsRadarFilterRef.current = null;
          setAlertsRadarFilter(null);
        }
        await Promise.all([
          refreshRadars(),
          refreshAlertsInternal({ preserveWindow: false }),
          activeSourceIdRef.current !== null
            ? loadSourceBriefsForId(activeSourceIdRef.current)
            : Promise.resolve(),
        ]);
        onRadarMembershipChangedRef.current?.();
        return true;
      } catch (err: unknown) {
        if (!mountedRef.current || isAbortError(err, controller.signal)) {
          return false;
        }
        if (err instanceof ApiError && err.isConflict) {
          setRadarActionError(tx(RADAR_DELETE_CONFLICT_TR, RADAR_DELETE_CONFLICT_EN));
          await refreshRadars();
          if (selectedRadarIdRef.current === radarId) {
            await loadRadarDetailForId(radarId);
          }
        } else {
          setRadarActionError(
            formatErrorMessage(err, fallbackRadarDeleteError()),
          );
        }
        return false;
      } finally {
        releaseMutationController(controller);
        activeRadarMutationsRef.current = Math.max(
          0,
          activeRadarMutationsRef.current - 1,
        );
        if (mountedRef.current && activeRadarMutationsRef.current === 0) {
          setIsMutatingRadar(false);
        }
      }
    },
    [
      clearRadarFeedbackScope,
      loadRadarDetailForId,
      loadSourceBriefsForId,
      refreshAlertsInternal,
      refreshRadars,
      releaseMutationController,
      trackMutationController,
    ],
  );

  const triggerRadarRunAction = useCallback(
    async (radarId: string): Promise<RadarBatchStartResponse | null> => {
      if (!mountedRef.current) {
        return null;
      }
      const controller = trackMutationController();
      activeRadarMutationsRef.current += 1;
      setIsMutatingRadar(true);
      setRadarActionError(null);
      setRadarActionNotice(null);

      try {
        const result = await clientRef.current.triggerRadarRun(
          radarId,
          controller.signal,
        );
        if (!mountedRef.current || controller.signal.aborted) {
          return null;
        }
        if (result.accepted_source_ids.length > 0) {
          setRunningRadarIds((prev) => {
            if (prev.has(radarId)) {
              return prev;
            }
            const next = new Set(prev);
            next.add(radarId);
            return next;
          });
          setRadars((prev) =>
            prev.map((item) =>
              item.radar_id === radarId
                ? { ...item, batch_running: true }
                : item,
            ),
          );
          if (selectedRadarIdRef.current === radarId) {
            setRadarDetail((prev) => {
              const next =
                prev !== null && prev.radar_id === radarId
                  ? { ...prev, batch_running: true }
                  : prev;
              radarDetailRef.current = next;
              return next;
            });
          }
        } else if (result.skipped_source_ids.length > 0) {
          setRadarActionNotice(
            tx(
              "Kontrol edilebilecek uygun kaynak bulunamadı",
              "No sources are ready to be checked",
            ),
          );
        } else {
          setRadarActionNotice(
            tx(
              "Bu grupta henüz bağlı kaynak yok",
              "This group has no linked sources yet",
            ),
          );
        }
        await refreshRadars();
        if (selectedRadarIdRef.current === radarId) {
          await loadRadarDetailForId(radarId);
        }
        return result;
      } catch (err: unknown) {
        if (!mountedRef.current || isAbortError(err, controller.signal)) {
          return null;
        }
        if (err instanceof ApiError && err.isConflict) {
          setRadarActionError(tx(RADAR_BATCH_CONFLICT_TR, RADAR_BATCH_CONFLICT_EN));
          await refreshRadars();
          if (selectedRadarIdRef.current === radarId) {
            await loadRadarDetailForId(radarId);
          }
        } else {
          setRadarActionError(
            formatErrorMessage(err, fallbackRadarRunError()),
          );
        }
        return null;
      } finally {
        releaseMutationController(controller);
        activeRadarMutationsRef.current = Math.max(
          0,
          activeRadarMutationsRef.current - 1,
        );
        if (mountedRef.current && activeRadarMutationsRef.current === 0) {
          setIsMutatingRadar(false);
        }
      }
    },
    [
      loadRadarDetailForId,
      refreshRadars,
      releaseMutationController,
      trackMutationController,
    ],
  );

  const updateSourceScheduleAction = useCallback(
    async (
      sourceId: string,
      body: SourceScheduleUpdateRequest,
    ): Promise<SourceDetailDTO | null> => {
      if (!mountedRef.current) {
        return null;
      }
      const controller = trackMutationController();
      activeScheduleMutationsRef.current += 1;
      setIsUpdatingSchedule(true);
      setScheduleError(null);

      try {
        const updated = await clientRef.current.updateSourceSchedule(
          sourceId,
          body,
          controller.signal,
        );
        if (!mountedRef.current || controller.signal.aborted) {
          return null;
        }
        onSourceScheduleUpdatedRef.current?.(updated);
        if (body.radar_id !== undefined) {
          await refreshRadars();
          if (selectedRadarIdRef.current !== null) {
            await loadRadarDetailForId(selectedRadarIdRef.current);
          }
        }
        return updated;
      } catch (err: unknown) {
        if (!mountedRef.current || isAbortError(err, controller.signal)) {
          return null;
        }
        if (err instanceof ApiError && err.isConflict) {
          setScheduleError(tx(SCHEDULE_CONFLICT_TR, SCHEDULE_CONFLICT_EN));
        } else {
          setScheduleError(formatErrorMessage(err, fallbackScheduleError()));
        }
        return null;
      } finally {
        releaseMutationController(controller);
        activeScheduleMutationsRef.current = Math.max(
          0,
          activeScheduleMutationsRef.current - 1,
        );
        if (mountedRef.current && activeScheduleMutationsRef.current === 0) {
          setIsUpdatingSchedule(false);
        }
      }
    },
    [
      loadRadarDetailForId,
      refreshRadars,
      releaseMutationController,
      trackMutationController,
    ],
  );

  const markAlertReadAction = useCallback(
    async (alertId: string): Promise<AlertDTO | null> => {
      if (!mountedRef.current) {
        return null;
      }
      const existingInFlight = inFlightAlertReadsRef.current.get(alertId);
      if (existingInFlight !== undefined) {
        return existingInFlight;
      }

      const controller = trackMutationController();
      activeAlertMutationsRef.current += 1;
      setIsMutatingAlert(true);
      setAlertsError(null);

      let requestPromise: Promise<AlertDTO | null> | null = null;
      const runRequest = async (): Promise<AlertDTO | null> => {
        try {
          const updated = await clientRef.current.markAlertRead(
            alertId,
            controller.signal,
          );
          if (!mountedRef.current || controller.signal.aborted) {
            return null;
          }

          const liveAlert = alertsRef.current.find(
            (item) => item.alert_id === alertId,
          );
          const matchesFilter =
            alertsRadarFilterRef.current === null ||
            updated.radar_id === alertsRadarFilterRef.current;

          if (liveAlert !== undefined) {
            const nextAlerts = alertsUnreadOnlyRef.current
              ? alertsRef.current.filter((item) => item.alert_id !== alertId)
              : alertsRef.current.map((item) =>
                  item.alert_id === alertId ? updated : item,
                );
            alertsRef.current = nextAlerts;
            setAlerts(nextAlerts);

            if (
              liveAlert.read_at === null &&
              updated.read_at !== null &&
              matchesFilter
            ) {
              const nextUnread = Math.max(0, unreadAlertCountRef.current - 1);
              unreadAlertCountRef.current = nextUnread;
              setUnreadAlertCount(nextUnread);
              if (alertsUnreadOnlyRef.current && nextUnread === 0) {
                alertsNextCursorRef.current = null;
                setAlertsNextCursor(null);
              }
            }
          } else if (matchesFilter) {
            void refreshAlertsInternal({ preserveWindow: true });
          }

          if (updated.radar_id !== null) {
            void refreshRadars();
            if (updated.radar_id === selectedRadarIdRef.current) {
              void loadRadarDetailForId(updated.radar_id);
            }
          }
          return updated;
        } catch (err: unknown) {
          if (!mountedRef.current || isAbortError(err, controller.signal)) {
            return null;
          }
          setAlertsError(formatErrorMessage(err, fallbackAlertReadError()));
          return null;
        } finally {
          if (
            requestPromise !== null &&
            inFlightAlertReadsRef.current.get(alertId) === requestPromise
          ) {
            inFlightAlertReadsRef.current.delete(alertId);
          }
          releaseMutationController(controller);
          activeAlertMutationsRef.current = Math.max(
            0,
            activeAlertMutationsRef.current - 1,
          );
          if (mountedRef.current && activeAlertMutationsRef.current === 0) {
            setIsMutatingAlert(false);
          }
        }
      };

      requestPromise = runRequest();
      inFlightAlertReadsRef.current.set(alertId, requestPromise);
      return requestPromise;
    },
    [
      abortAlertsLoadMore,
      loadRadarDetailForId,
      refreshAlertsInternal,
      refreshRadars,
      releaseMutationController,
      trackMutationController,
    ],
  );

  const markAllAlertsReadAction = useCallback(
    async (radarId?: string | null): Promise<AlertsReadAllResponse | null> => {
      if (!mountedRef.current) {
        return null;
      }
      const controller = trackMutationController();
      activeAlertMutationsRef.current += 1;
      setIsMutatingAlert(true);
      setAlertsError(null);

      const normalizedRadarId = normalizeOptionalId(radarId);

      try {
        const result = await clientRef.current.markAllAlertsRead(
          normalizedRadarId,
          controller.signal,
        );
        if (!mountedRef.current || controller.signal.aborted) {
          return null;
        }

        const readTimestamp = new Date().toISOString();
        const matchesScope = (alert: AlertDTO): boolean =>
          normalizedRadarId === null || alert.radar_id === normalizedRadarId;

        const nextAlerts = alertsUnreadOnlyRef.current
          ? alertsRef.current.filter((item) => !matchesScope(item))
          : alertsRef.current.map((item) =>
              matchesScope(item) && item.read_at === null
                ? { ...item, read_at: readTimestamp }
                : item,
            );
        alertsRef.current = nextAlerts;
        setAlerts(nextAlerts);

        const scopeCoversActiveFilter =
          normalizedRadarId === null ||
          normalizedRadarId === alertsRadarFilterRef.current;

        if (scopeCoversActiveFilter) {
          unreadAlertCountRef.current = result.unread_count;
          setUnreadAlertCount(result.unread_count);
          if (alertsUnreadOnlyRef.current) {
            abortAlertsLoadMore();
            alertsNextCursorRef.current = null;
            setAlertsNextCursor(null);
          }
        } else {
          void refreshAlertsInternal({ preserveWindow: true });
        }
        void refreshRadars();
        if (
          selectedRadarIdRef.current !== null &&
          (normalizedRadarId === null ||
            normalizedRadarId === selectedRadarIdRef.current)
        ) {
          void loadRadarDetailForId(selectedRadarIdRef.current);
        }
        return result;
      } catch (err: unknown) {
        if (!mountedRef.current || isAbortError(err, controller.signal)) {
          return null;
        }
        setAlertsError(
          formatErrorMessage(err, fallbackAlertsReadAllError()),
        );
        return null;
      } finally {
        releaseMutationController(controller);
        activeAlertMutationsRef.current = Math.max(
          0,
          activeAlertMutationsRef.current - 1,
        );
        if (mountedRef.current && activeAlertMutationsRef.current === 0) {
          setIsMutatingAlert(false);
        }
      }
    },
    [
      abortAlertsLoadMore,
      loadRadarDetailForId,
      refreshAlertsInternal,
      refreshRadars,
      releaseMutationController,
      trackMutationController,
    ],
  );

  const submitFeedbackAction = useCallback(
    async (body: FeedbackCreateRequest): Promise<FeedbackDTO | null> => {
      if (!mountedRef.current) {
        return null;
      }
      const controller = trackMutationController();
      activeFeedbackMutationsRef.current += 1;
      setIsMutatingFeedback(true);
      setFeedbackError(null);

      try {
        const saved = await clientRef.current.submitFeedback(
          body,
          controller.signal,
        );
        if (!mountedRef.current || controller.signal.aborted) {
          return null;
        }
        const key = makeFeedbackKey(saved.source_id, saved.record_key);
        const updateSourceScope =
          activeSourceIdRef.current === saved.source_id ||
          selectedRadarIdRef.current === null;
        const updateRadarScope =
          selectedRadarIdRef.current !== null &&
          (Object.prototype.hasOwnProperty.call(
            radarFeedbackMapRef.current,
            key,
          ) ||
            activeSourceIdRef.current !== saved.source_id ||
            (radarDetailRef.current !== null &&
              radarDetailRef.current.sources.some(
                (src) => src.source_id === saved.source_id,
              )));

        if (updateSourceScope) {
          sourceFeedbackMapRef.current = {
            ...sourceFeedbackMapRef.current,
            [key]: saved,
          };
        }
        if (updateRadarScope) {
          radarFeedbackMapRef.current = {
            ...radarFeedbackMapRef.current,
            [key]: saved,
          };
        }
        syncFeedbackByKey();
        return saved;
      } catch (err: unknown) {
        if (!mountedRef.current || isAbortError(err, controller.signal)) {
          return null;
        }
        setFeedbackError(
          formatErrorMessage(err, fallbackFeedbackSaveError()),
        );
        return null;
      } finally {
        releaseMutationController(controller);
        activeFeedbackMutationsRef.current = Math.max(
          0,
          activeFeedbackMutationsRef.current - 1,
        );
        if (mountedRef.current && activeFeedbackMutationsRef.current === 0) {
          setIsMutatingFeedback(false);
        }
      }
    },
    [releaseMutationController, syncFeedbackByKey, trackMutationController],
  );

  const deleteFeedbackAction = useCallback(
    async (
      feedbackId: string,
      sourceId: string,
      recordKey: string,
    ): Promise<boolean> => {
      if (!mountedRef.current) {
        return false;
      }
      const controller = trackMutationController();
      activeFeedbackMutationsRef.current += 1;
      setIsMutatingFeedback(true);
      setFeedbackError(null);

      try {
        await clientRef.current.deleteFeedback(feedbackId, controller.signal);
        if (!mountedRef.current || controller.signal.aborted) {
          return false;
        }
        const key = makeFeedbackKey(sourceId, recordKey);
        let changed = false;

        if (sourceFeedbackMapRef.current[key]?.feedback_id === feedbackId) {
          const nextSource = { ...sourceFeedbackMapRef.current };
          delete nextSource[key];
          sourceFeedbackMapRef.current = nextSource;
          changed = true;
        }
        if (radarFeedbackMapRef.current[key]?.feedback_id === feedbackId) {
          const nextRadar = { ...radarFeedbackMapRef.current };
          delete nextRadar[key];
          radarFeedbackMapRef.current = nextRadar;
          changed = true;
        }
        if (changed) {
          syncFeedbackByKey();
        }
        return true;
      } catch (err: unknown) {
        if (!mountedRef.current || isAbortError(err, controller.signal)) {
          return false;
        }
        setFeedbackError(
          formatErrorMessage(err, fallbackFeedbackDeleteError()),
        );
        return false;
      } finally {
        releaseMutationController(controller);
        activeFeedbackMutationsRef.current = Math.max(
          0,
          activeFeedbackMutationsRef.current - 1,
        );
        if (mountedRef.current && activeFeedbackMutationsRef.current === 0) {
          setIsMutatingFeedback(false);
        }
      }
    },
    [releaseMutationController, syncFeedbackByKey, trackMutationController],
  );

  const handleSseEvent = useCallback(
    (event: FarenSSEEvent): void => {
      if (!mountedRef.current) {
        return;
      }

      if (event.type === "health.changed" && event.payload.new_state === "needs_attention") {
        // Such an alert has no summary, so no "analyst.completed" follows it.
        void refreshAlertsInternal({ preserveWindow: true });
        return;
      }

      if (event.type === "analyst.completed") {
        void refreshAlertsInternal({ preserveWindow: true });
        void refreshRadars();

        const currentSourceId = activeSourceIdRef.current;
        if (
          currentSourceId !== null &&
          (event.source_id === currentSourceId ||
            (event.source_id === null && event.radar_id !== null))
        ) {
          void loadSourceBriefsForId(currentSourceId);
        }

        const currentRadarId = selectedRadarIdRef.current;
        if (currentRadarId !== null && event.radar_id === currentRadarId) {
          void loadRadarDetailForId(currentRadarId);
        }
        return;
      }

      if (event.type === "run.finished") {
        if (event.radar_id !== null) {
          void refreshRadars();
          if (selectedRadarIdRef.current === event.radar_id) {
            void loadRadarDetailForId(event.radar_id);
          }
        }
        if (
          activeSourceIdRef.current !== null &&
          event.source_id === activeSourceIdRef.current &&
          event.payload.changes_detected > 0
        ) {
          void loadSourceBriefsForId(activeSourceIdRef.current);
        }
      }
    },
    [
      loadRadarDetailForId,
      loadSourceBriefsForId,
      refreshAlertsInternal,
      refreshRadars,
    ],
  );

  const clearRadarActionError = useCallback((): void => {
    setRadarActionError(null);
  }, []);

  const clearRadarActionNotice = useCallback((): void => {
    setRadarActionNotice(null);
  }, []);

  const clearScheduleError = useCallback((): void => {
    setScheduleError(null);
  }, []);

  const clearFeedbackError = useCallback((): void => {
    setFeedbackError(null);
  }, []);

  return {
    radars,
    radarsLoading,
    radarsError,
    selectedRadarId,
    selectRadar,
    radarDetail,
    radarDetailLoading,
    radarDetailError,
    sourceBriefs,
    sourceBriefsLoading,
    sourceBriefsError,
    alerts,
    alertsNextCursor,
    alertsLoading,
    alertsLoadingMore,
    alertsError,
    unreadAlertCount,
    alertsUnreadOnly,
    alertsRadarFilter,
    feedbackByKey,
    isMutatingRadar,
    radarActionError,
    radarActionNotice,
    runningRadarIds,
    isUpdatingSchedule,
    scheduleError,
    isMutatingAlert,
    isMutatingFeedback,
    feedbackError,
    loadMoreAlerts,
    setAlertsFilter,
    createRadarAction,
    updateRadarAction,
    deleteRadarAction,
    triggerRadarRunAction,
    updateSourceScheduleAction,
    markAlertReadAction,
    markAllAlertsReadAction,
    submitFeedbackAction,
    deleteFeedbackAction,
    handleSseEvent,
    refreshRadars,
    refreshRadarDetail,
    refreshSourceBriefs,
    refreshAlerts,
    refreshAll,
    clearRadarActionError,
    clearRadarActionNotice,
    clearScheduleError,
    clearFeedbackError,
  };
}
