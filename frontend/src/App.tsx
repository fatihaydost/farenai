import {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from "react";

import { fetchActions } from "./api/actionsClient";
import {
  fetchPreferences,
  updatePreferences,
} from "./api/settingsClient";
import type {
  ExploreRejectRequest,
  ExploreStartRequest,
  RadarCreateInput,
  ReExploreRequest,
  SourceScheduleUpdateRequest,
} from "./api/sourcesClient";
import type { SSEEvent } from "./api/sseClient";
import { ActionsPanel } from "./components/ActionsPanel";
import { AlertsPanel } from "./components/AlertsPanel";
import { AppShell, type AppShellView } from "./components/AppShell";
import { BriefCard, BriefItemNote } from "./components/BriefCard";
import { ChangeFeed } from "./components/ChangeFeed";
import { DeleteSourceControl } from "./components/DeleteSourceControl";
import { ExploreCreatePanel } from "./components/ExploreCreatePanel";
import { ExploreWorkspace } from "./components/ExploreWorkspace";
import {
  AlertOctagonIcon,
  InboxIcon,
  PlusIcon,
  RefreshIcon,
  WifiOffIcon,
} from "./components/Icons";
import { RadarWorkspace } from "./components/RadarWorkspace";
import { RecordsTable } from "./components/RecordsTable";
import {
  RecordsToolbar,
  deriveRecordsFilterCounts,
} from "./components/RecordsToolbar";
import { ScheduleBar } from "./components/ScheduleBar";
import { SettingsView } from "./components/SettingsView";
import { SourceHeader } from "./components/SourceHeader";
import { StateBanner } from "./components/StateBanner";
import { XRayDrawer } from "./components/XRayDrawer";
import { makeFeedbackKey, useRadarsAndAlerts } from "./hooks/useRadarsAndAlerts";
import {
  useSourceMonitor,
  type UseSourceMonitorOptions,
} from "./hooks/useSourceMonitor";
import {
  LOCALE_STORAGE_KEY,
  LocaleProvider,
  setActiveLocale,
  tx,
  useLocale,
  type Locale,
} from "./i18n";
import { buildRadarMarks, buildStageHeadline, showsLatestDiffs } from "./lib/radarMarks";
import { formatCount, sanitizeSingleLine } from "./lib/format";
import { formatRouteHash, parseRouteHash, readInitialRoute } from "./lib/route";
import {
  deriveLatestRunDiffs,
  deriveSourceOperationalState,
  filterRecords,
  type RecordsFilterMode,
} from "./lib/recordView";

type WorkspaceTab = "records" | "changes";
type ActiveView =
  | "source"
  | "radar"
  | "create-radar"
  | "alerts"
  | "actions"
  | "settings"
  | "explore";

export interface AppProps extends UseSourceMonitorOptions {
  readonly now?: Date;
}

const MAX_FALLBACK_ERROR_LENGTH = 240;

function sanitizeSingleLineError(message: string | null): string | null {
  return sanitizeSingleLine(message, MAX_FALLBACK_ERROR_LENGTH);
}

function hasExplicitClientLocale(): boolean {
  if (typeof window === "undefined") {
    return false;
  }
  try {
    const params = new URLSearchParams(window.location.search);
    const langParam = params.get("lang");
    if (langParam !== null && langParam.trim().length > 0) {
      return true;
    }
  } catch {
    // Ignore malformed query string.
  }
  try {
    const stored = window.localStorage.getItem(LOCALE_STORAGE_KEY);
    if (stored !== null && stored.trim().length > 0) {
      return true;
    }
  } catch {
    // Ignore storage access restrictions.
  }
  return false;
}

function AppContent({ now, ...monitorOptions }: AppProps) {
  const { locale } = useLocale();
  const [initialRoute] = useState(readInitialRoute);
  const sseEventHandlerRef = useRef<((event: SSEEvent) => void) | null>(null);
  const sseReconnectHandlerRef = useRef<(() => void) | null>(null);
  const externalOnSseEvent = monitorOptions.onSseEvent;
  const externalOnSseReconnect = monitorOptions.onSseReconnect;

  const [lastSseEventId, setLastSseEventId] = useState<string | null>(null);
  const [liveAnnouncement, setLiveAnnouncement] = useState<string | null>(null);
  const [pendingActionCount, setPendingActionCount] = useState<number>(0);
  const [actionsRefreshSeq, setActionsRefreshSeq] = useState<number>(0);

  const refreshPendingActionCount = useCallback(
    (signal?: AbortSignal): void => {
      void fetchActions({ status: "pending", limit: 1 }, signal)
        .then((res) => {
          if (!signal?.aborted) {
            setPendingActionCount(res.pending_count);
          }
        })
        .catch(() => {
          // Silently ignore 404/network errors (e.g. legacy test mocks, I2).
        });
    },
    [],
  );

  const handleForwardSseEvent = useCallback(
    (event: SSEEvent): void => {
      externalOnSseEvent?.(event);
      sseEventHandlerRef.current?.(event);
      if (event.type !== "system.heartbeat") {
        setLastSseEventId(event.event_id);
      }
      if (event.type === "run.finished") {
        setLiveAnnouncement(
          tx("Kaynak kontrolü tamamlandı.", "Source check finished."),
        );
      } else if (event.type === "spec.updated") {
        setLiveAnnouncement(
          tx("Çıkarıcı sürümü güncellendi.", "Extractor spec updated."),
        );
      } else if (event.type === "repair.completed") {
        setLiveAnnouncement(
          tx("Otomatik onarım tamamlandı.", "Automatic repair finished."),
        );
      } else if (event.type === "action.pending") {
        setActionsRefreshSeq((seq) => seq + 1);
        refreshPendingActionCount();
        setLiveAnnouncement(
          tx(
            "Onay bekleyen yeni bir dış eylem önerildi.",
            "A new external action is awaiting your approval.",
          ),
        );
      }
    },
    [externalOnSseEvent, refreshPendingActionCount],
  );

  const handleForwardSseReconnect = useCallback((): void => {
    externalOnSseReconnect?.();
    sseReconnectHandlerRef.current?.();
  }, [externalOnSseReconnect]);

  const {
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
    isLoadingMoreRecords,
    isLoadingMoreEvents,
    isRunning,
    isRebaselining,
    isStartingRepair,
    isMutatingExplore,
    llmConfigured,
    browserAvailable,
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
  } = useSourceMonitor({
    ...monitorOptions,
    initialSourceId: monitorOptions.initialSourceId ?? initialRoute?.sourceId ?? null,
    onSseEvent: handleForwardSseEvent,
    onSseReconnect: handleForwardSseReconnect,
  });

  const handleRefreshSourcesAfterM3Mutation = useCallback((): void => {
    void refresh();
  }, [refresh]);

  const {
    radars,
    selectedRadarId,
    selectRadar,
    radarDetail,
    radarDetailLoading,
    radarDetailError,
    sourceBriefs,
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
    handleSseEvent: handleRadarsSseEvent,
    refreshRadars,
    refreshRadarDetail,
    refreshAlerts,
    refreshAll: refreshAllRadarsAndAlerts,
    clearRadarActionError,
    clearRadarActionNotice,
    clearScheduleError,
    clearFeedbackError,
  } = useRadarsAndAlerts({
    activeSourceId: selectedSourceId,
    initialRadarId: initialRoute?.radarId ?? null,
    onSourceScheduleUpdated: handleRefreshSourcesAfterM3Mutation,
    onRadarMembershipChanged: handleRefreshSourcesAfterM3Mutation,
  });

  sseEventHandlerRef.current = handleRadarsSseEvent;
  sseReconnectHandlerRef.current = () => {
    void refreshAllRadarsAndAlerts();
    refreshPendingActionCount();
    setActionsRefreshSeq((seq) => seq + 1);
  };

  const [activeView, setActiveView] = useState<ActiveView>(
    initialRoute?.view ?? "source",
  );
  const [activeTab, setActiveTab] = useState<WorkspaceTab>("records");
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<RecordsFilterMode>("all");
  const [showBriefHistory, setShowBriefHistory] = useState(false);
  const [isXRayOpen, setIsXRayOpen] = useState(false);

  const effectiveView: ActiveView =
    activeView === "radar" && selectedRadarId === null ? "source" : activeView;

  const returnViewRef = useRef<"source" | "radar">("source");
  const prevEffectiveViewRef = useRef<ActiveView>(effectiveView);
  const prevSelectedSourceIdRef = useRef<string | null>(selectedSourceId);
  const prevLocaleRef = useRef<Locale>(locale);
  const recordsTabRef = useRef<HTMLButtonElement | null>(null);
  const changesTabRef = useRef<HTMLButtonElement | null>(null);
  const xRayButtonRef = useRef<HTMLButtonElement | null>(null);

  // Hydrate locale from server preferences ONLY when neither ?lang= nor localStorage is set (I4)
  useEffect(() => {
    if (hasExplicitClientLocale()) {
      return;
    }
    const controller = new AbortController();
    void fetchPreferences(controller.signal)
      .then((prefs) => {
        if (
          !controller.signal.aborted &&
          !hasExplicitClientLocale() &&
          (prefs.ui_locale === "tr" || prefs.ui_locale === "en")
        ) {
          setActiveLocale(prefs.ui_locale, { persist: false });
        }
      })
      .catch(() => {
        // Ignore when preferences endpoint is unavailable or mocked out in unit tests.
      });
    return () => controller.abort();
  }, []);

  // Quietly hydrate pending HITL action count on startup (404-tolerant for legacy tests, I2)
  useEffect(() => {
    const controller = new AbortController();
    refreshPendingActionCount(controller.signal);
    return () => controller.abort();
  }, [refreshPendingActionCount]);

  // Clear transient notices on live locale switch (Public+i18n m2)
  useEffect(() => {
    if (prevLocaleRef.current !== locale) {
      prevLocaleRef.current = locale;
      clearRunNotice();
      clearRebaselineFeedback();
      clearRepairFeedback();
      clearRadarActionNotice();
      setLiveAnnouncement(null);
    }
  }, [
    locale,
    clearRunNotice,
    clearRebaselineFeedback,
    clearRepairFeedback,
    clearRadarActionNotice,
  ]);

  const handleExplicitLocaleChange = useCallback((next: Locale): void => {
    // Fire-and-forget preference sync triggered ONLY by explicit user click (I4)
    void updatePreferences({ ui_locale: next }).catch(() => {
      // Non-fatal: localStorage and active React state already updated.
    });
  }, []);

  const handleOpenSettings = useCallback((): void => {
    setIsXRayOpen(false);
    setActiveView("settings");
  }, []);

  const handleOpenActions = useCallback((): void => {
    setIsXRayOpen(false);
    if (effectiveView === "actions") {
      setActiveView(
        returnViewRef.current === "radar" && selectedRadarId !== null
          ? "radar"
          : "source",
      );
      return;
    }
    returnViewRef.current =
      effectiveView === "radar" && selectedRadarId !== null
        ? "radar"
        : "source";
    setActiveView("actions");
    setActionsRefreshSeq((seq) => seq + 1);
  }, [effectiveView, selectedRadarId]);

  const handleCloseActions = useCallback((): void => {
    setActiveView(
      returnViewRef.current === "radar" && selectedRadarId !== null
        ? "radar"
        : "source",
    );
  }, [selectedRadarId]);

  const handleOpenXRay = useCallback((): void => {
    setIsXRayOpen(true);
  }, []);

  const handleCloseXRay = useCallback((): void => {
    setIsXRayOpen(false);
  }, []);

  useEffect(() => {
    if (activeView === "radar" && selectedRadarId === null) {
      setActiveView("source");
    }
  }, [activeView, selectedRadarId]);

  useEffect(() => {
    const prevView = prevEffectiveViewRef.current;
    prevEffectiveViewRef.current = effectiveView;
    if (
      prevView === "alerts" &&
      effectiveView !== "alerts" &&
      alertsRadarFilter !== null
    ) {
      setAlertsFilter({ radarId: null });
    }
  }, [effectiveView, alertsRadarFilter, setAlertsFilter]);

  useEffect(() => {
    const previousId = prevSelectedSourceIdRef.current;
    prevSelectedSourceIdRef.current = selectedSourceId;
    if (previousId !== null && selectedSourceId !== previousId) {
      setQuery("");
      setFilter("all");
      setActiveTab("records");
      setShowBriefHistory(false);
      setIsXRayOpen(false);
      clearScheduleError();
      clearFeedbackError();
      clearRebaselineFeedback();
      clearRepairFeedback();
    }
  }, [
    selectedSourceId,
    clearFeedbackError,
    clearRebaselineFeedback,
    clearRepairFeedback,
    clearScheduleError,
  ]);

  const handleSelectSource = useCallback(
    (sourceId: string): void => {
      const trimmed = sourceId.trim();
      const returningFromOtherView = effectiveView !== "source";
      setActiveView("source");
      if (returningFromOtherView) {
        clearFeedbackError();
      }
      if (trimmed.length > 0 && trimmed !== selectedSourceId) {
        setQuery("");
        setFilter("all");
        setActiveTab("records");
        setShowBriefHistory(false);
        clearScheduleError();
        clearFeedbackError();
        clearRebaselineFeedback();
        clearRepairFeedback();
      }
      selectSource(sourceId);
    },
    [
      effectiveView,
      selectSource,
      selectedSourceId,
      clearFeedbackError,
      clearRebaselineFeedback,
      clearRepairFeedback,
      clearScheduleError,
    ],
  );

  const handleStartCreate = useCallback((): void => {
    setActiveView("explore");
  }, []);

  const handleCancelCreate = useCallback((): void => {
    setActiveView("source");
  }, []);

  const handleStartExplore = useCallback(
    async (payload: ExploreStartRequest) => {
      const res = await startExplore(payload);
      setActiveView("source");
      return res;
    },
    [startExplore],
  );

  const handleSelectRadar = useCallback(
    (radarId: string): void => {
      clearFeedbackError();
      setActiveView("radar");
      if (radarId === selectedRadarId) {
        void refreshRadarDetail();
      } else {
        selectRadar(radarId);
      }
    },
    [clearFeedbackError, selectRadar, selectedRadarId, refreshRadarDetail],
  );

  // Keep the address bar in step with the visible view (bookmarks, reload, Back/Forward).
  const routeHash = formatRouteHash({
    view: effectiveView,
    sourceId: selectedSourceId,
    radarId: selectedRadarId,
  });
  const hasSyncedRouteRef = useRef(false);
  useEffect(() => {
    if (typeof window === "undefined") {
      return;
    }
    const isInitialSync = !hasSyncedRouteRef.current;
    if (effectiveView === "source" && selectedSourceId === null && isInitialSync) {
      // Sources are still loading; keep whatever hash the page was opened with.
      return;
    }
    hasSyncedRouteRef.current = true;
    if (window.location.hash === routeHash) {
      return;
    }
    const target =
      routeHash.length > 0
        ? routeHash
        : `${window.location.pathname}${window.location.search}`;
    if (isInitialSync) {
      window.history.replaceState(window.history.state, "", target);
    } else {
      window.history.pushState(null, "", target);
    }
  }, [routeHash, effectiveView, selectedSourceId]);

  const handleSelectSourceRef = useRef(handleSelectSource);
  handleSelectSourceRef.current = handleSelectSource;
  const handleSelectRadarRef = useRef(handleSelectRadar);
  handleSelectRadarRef.current = handleSelectRadar;
  useEffect(() => {
    if (typeof window === "undefined") {
      return;
    }
    const applyLocationRoute = (): void => {
      const route = parseRouteHash(window.location.hash);
      setIsXRayOpen(false);
      if (route === null) {
        setActiveView("source");
        return;
      }
      if (route.view === "source" && route.sourceId !== null) {
        handleSelectSourceRef.current(route.sourceId);
        return;
      }
      if (route.view === "radar" && route.radarId !== null) {
        handleSelectRadarRef.current(route.radarId);
        return;
      }
      setActiveView(route.view);
    };
    window.addEventListener("popstate", applyLocationRoute);
    return () => window.removeEventListener("popstate", applyLocationRoute);
  }, []);

  // A new page starts at the top instead of inheriting the previous page's scroll offset.
  const scrollKey = `${effectiveView}|${selectedSourceId ?? ""}|${selectedRadarId ?? ""}`;
  const prevScrollKeyRef = useRef(scrollKey);
  useEffect(() => {
    if (prevScrollKeyRef.current === scrollKey) {
      return;
    }
    prevScrollKeyRef.current = scrollKey;
    if (typeof window !== "undefined" && typeof window.scrollTo === "function") {
      try {
        window.scrollTo({ top: 0, left: 0 });
      } catch {
        // jsdom and very old engines: ignore.
      }
    }
  }, [scrollKey]);

  const handleOpenCreateRadar = useCallback((): void => {
    returnViewRef.current =
      effectiveView === "radar" && selectedRadarId !== null
        ? "radar"
        : "source";
    clearRadarActionError();
    clearRadarActionNotice();
    setActiveView("create-radar");
  }, [
    effectiveView,
    selectedRadarId,
    clearRadarActionError,
    clearRadarActionNotice,
  ]);

  const handleCancelCreateRadar = useCallback((): void => {
    clearRadarActionError();
    setActiveView(
      returnViewRef.current === "radar" && selectedRadarId !== null
        ? "radar"
        : "source",
    );
  }, [clearRadarActionError, selectedRadarId]);

  const handleCreateRadar = useCallback(
    async (payload: RadarCreateInput) => {
      const created = await createRadarAction(payload);
      if (created !== null) {
        setActiveView("radar");
      }
      return created;
    },
    [createRadarAction],
  );

  const handleDeleteRadar = useCallback(
    async (radarId: string): Promise<boolean> => {
      const deleted = await deleteRadarAction(radarId);
      if (deleted) {
        setActiveView("source");
      }
      return deleted;
    },
    [deleteRadarAction],
  );

  const handleOpenAlerts = useCallback((): void => {
    if (effectiveView === "alerts") {
      setActiveView(
        returnViewRef.current === "radar" && selectedRadarId !== null
          ? "radar"
          : "source",
      );
      return;
    }
    returnViewRef.current =
      effectiveView === "radar" && selectedRadarId !== null
        ? "radar"
        : "source";
    setActiveView("alerts");
    void refreshAlerts();
  }, [effectiveView, selectedRadarId, refreshAlerts]);

  const handleCloseAlerts = useCallback((): void => {
    setActiveView(
      returnViewRef.current === "radar" && selectedRadarId !== null
        ? "radar"
        : "source",
    );
  }, [selectedRadarId]);

  const handleUpdateSchedule = useCallback(
    async (sourceId: string, patch: SourceScheduleUpdateRequest) => {
      const updated = await updateSourceScheduleAction(sourceId, patch);
      if (
        updated !== null &&
        patch.radar_id === undefined &&
        selectedRadarId !== null
      ) {
        void refreshRadarDetail();
      }
      return updated;
    },
    [updateSourceScheduleAction, selectedRadarId, refreshRadarDetail],
  );

  const handleApproveSession = useCallback(
    (sessionId: string, untrackedFields?: readonly string[]) =>
      approveSession(sessionId, untrackedFields),
    [approveSession],
  );

  const handleRejectSession = useCallback(
    (sessionId: string, payload: ExploreRejectRequest) =>
      rejectSession(sessionId, payload),
    [rejectSession],
  );

  const handleReExplore = useCallback(
    (sourceId: string, payload: ReExploreRequest) =>
      reExplore(sourceId, payload),
    [reExplore],
  );

  const handleDeleteApprovedSource = useCallback(
    async (sourceId: string): Promise<boolean> => {
      const deleted = await deleteSource(sourceId, { confirm: true });
      if (deleted) {
        void refreshRadars();
      }
      return deleted;
    },
    [deleteSource, refreshRadars],
  );

  const handleDeleteSource = useCallback(
    async (sourceId: string): Promise<boolean> => {
      const deleted = await deleteSource(sourceId);
      if (deleted) {
        void refreshRadars();
      }
      return deleted;
    },
    [deleteSource, refreshRadars],
  );

  const handleTriggerRun = useCallback((): void => {
    void triggerRun();
  }, [triggerRun]);

  const handleRebaselineSource = useCallback(
    async (sourceId: string) => {
      const result = await rebaselineSourceAction(sourceId);
      if (result !== null) {
        void refreshAllRadarsAndAlerts();
      }
      return result;
    },
    [rebaselineSourceAction, refreshAllRadarsAndAlerts],
  );

  const handleRefresh = useCallback((): void => {
    void refresh();
  }, [refresh]);

  const handleLoadMoreRecords = useCallback((): void => {
    void loadMoreRecords();
  }, [loadMoreRecords]);

  const handleLoadMoreEvents = useCallback((): void => {
    void loadMoreEvents();
  }, [loadMoreEvents]);

  const handleOpenChanges = useCallback((): void => {
    setActiveTab("changes");
  }, []);

  const handleOpenRecords = useCallback((): void => {
    setActiveTab("records");
  }, []);

  const handleClearFilters = useCallback((): void => {
    setQuery("");
    setFilter("all");
  }, []);

  const activateTabWithFocus = useCallback((nextTab: WorkspaceTab): void => {
    setActiveTab(nextTab);
    if (nextTab === "records") {
      recordsTabRef.current?.focus();
    } else {
      changesTabRef.current?.focus();
    }
  }, []);

  const handleJumpToChanges = useCallback((): void => {
    activateTabWithFocus("changes");
  }, [activateTabWithFocus]);

  const handleJumpToRecords = useCallback((): void => {
    activateTabWithFocus("records");
  }, [activateTabWithFocus]);

  const handleTabKeyDown = useCallback(
    (event: KeyboardEvent<HTMLButtonElement>): void => {
      switch (event.key) {
        case "ArrowLeft":
        case "ArrowRight": {
          event.preventDefault();
          activateTabWithFocus(
            activeTab === "records" ? "changes" : "records",
          );
          break;
        }
        case "Home": {
          event.preventDefault();
          activateTabWithFocus("records");
          break;
        }
        case "End": {
          event.preventDefault();
          activateTabWithFocus("changes");
          break;
        }
      }
    },
    [activeTab, activateTabWithFocus],
  );

  const latestRunDiffs = useMemo(
    () =>
      deriveLatestRunDiffs(
        changeEvents,
        detail?.last_run_at,
        detail?.latest_run_summary,
      ),
    [changeEvents, detail?.last_run_at, detail?.latest_run_summary],
  );

  const operationalState = useMemo(
    () =>
      detail !== null
        ? deriveSourceOperationalState(detail, changeEvents, sseStatus)
        : null,
    [detail, changeEvents, sseStatus],
  );

  const filterCounts = useMemo(
    () => deriveRecordsFilterCounts(records, latestRunDiffs),
    [records, latestRunDiffs],
  );

  const filteredRecords = useMemo(
    () =>
      filterRecords(records, {
        query,
        filter,
        latestRunDiffs,
        schema: detail?.record_schema,
      }),
    [records, query, filter, latestRunDiffs, detail?.record_schema],
  );

  const hasActiveFilter = query.trim().length > 0 || filter !== "all";

  // The summary written for the latest check; an older one must not explain today's records.
  const currentBrief =
    sourceBriefs.find(
      (brief) => brief.run_id !== null && brief.run_id === latestRunDiffs.latestRunId,
    ) ?? null;

  const radarMarks = useMemo(
    () =>
      detail !== null
        ? buildRadarMarks(detail, records, latestRunDiffs, currentBrief, locale)
        : [],
    [detail, records, latestRunDiffs, currentBrief, locale],
  );

  /** Reasons and feedback move under the changed records, so no change is explained twice. */
  const annotations = useMemo<Readonly<Record<string, ReactNode>>>(() => {
    const notes: Record<string, ReactNode> = {};
    if (currentBrief === null || !showsLatestDiffs(latestRunDiffs)) {
      return notes;
    }
    const listed = new Set(records.map((record) => record.record_key));
    for (const item of currentBrief.items) {
      if (!listed.has(item.record_key) || latestRunDiffs.byRecordKey[item.record_key] === undefined) {
        continue;
      }
      notes[item.record_key] = (
        <BriefItemNote
          brief={currentBrief}
          item={item}
          feedback={feedbackByKey[makeFeedbackKey(item.source_id, item.record_key)] ?? null}
          feedbackBusy={isMutatingFeedback}
          onSubmitFeedback={submitFeedbackAction}
          onDeleteFeedback={deleteFeedbackAction}
        />
      );
    }
    return notes;
  }, [
    currentBrief,
    records,
    latestRunDiffs,
    feedbackByKey,
    isMutatingFeedback,
    submitFeedbackAction,
    deleteFeedbackAction,
  ]);
  const annotatedKeys = useMemo(() => new Set(Object.keys(annotations)), [annotations]);

  const sourceNamesById = useMemo<Readonly<Record<string, string>>>(() => {
    const map: Record<string, string> = {};
    for (const source of sources) {
      map[source.source_id] = source.name;
    }
    if (radarDetail !== null) {
      for (const source of radarDetail.sources) {
        map[source.source_id] = source.name;
      }
    }
    return map;
  }, [sources, radarDetail]);

  const normalizedApiError = useMemo(
    () => sanitizeSingleLineError(error),
    [error],
  );

  const normalizedFeedbackError = useMemo(
    () => sanitizeSingleLineError(feedbackError),
    [feedbackError],
  );

  const normalizedRadarDetailError = useMemo(
    () => sanitizeSingleLineError(radarDetailError),
    [radarDetailError],
  );

  const renderFallbackBanners = (options?: {
    readonly includeApiError?: boolean;
  }) => {
    const includeApiError = options?.includeApiError ?? true;
    const showSseDisconnected = sseStatus === "disconnected";
    const showApiError = includeApiError && normalizedApiError !== null;
    if (!showSseDisconnected && !showApiError) {
      return null;
    }

    return (
      <div className="state-banners">
        {showSseDisconnected ? (
          <div
            className="state-banner state-banner--warn"
            role="status"
            aria-live="polite"
            data-banner="sse-disconnected"
          >
            <WifiOffIcon />
            <div className="state-banner-body">
              <p>
                {locale === "en" ? (
                  <>
                    <strong>Live updates paused.</strong> The table is accurate
                    as of the last check. When the connection returns, the list
                    reloads automatically so no changes are lost.
                  </>
                ) : (
                  <>
                    <strong>Canlı güncelleme durdu.</strong> Tablo son kontrol
                    itibarıyla doğru. Bağlantı geri gelince liste baştan
                    yüklenir, arada kaçan değişiklik kaybolmaz.
                  </>
                )}
              </p>
            </div>
          </div>
        ) : null}

        {showApiError ? (
          <div
            className="state-banner state-banner--danger"
            role="alert"
            data-banner="api-error"
          >
            <AlertOctagonIcon />
            <div className="state-banner-body">
              <p>{normalizedApiError}</p>
            </div>
            <div className="state-banner-actions">
              <button
                type="button"
                className="btn quiet"
                onClick={handleRefresh}
              >
                <RefreshIcon />
                <span>{tx("Tekrar dene", "Try again", locale)}</span>
              </button>
            </div>
          </div>
        ) : null}
      </div>
    );
  };

  const renderWorkspaceContent = () => {
    if (effectiveView === "explore") {
      return (
        <>
          {renderFallbackBanners({ includeApiError: false })}
          <ExploreCreatePanel
            onSubmit={handleStartExplore}
            onCancel={handleCancelCreate}
            isSubmitting={isMutatingExplore}
            browserAvailable={browserAvailable}
          />
        </>
      );
    }

    if (effectiveView === "create-radar") {
      return (
        <>
          {renderFallbackBanners({ includeApiError: false })}
          <RadarWorkspace
            mode="create"
            sources={sources}
            isMutating={isMutatingRadar}
            error={radarActionError}
            onCreate={handleCreateRadar}
            onCancel={handleCancelCreateRadar}
          />
        </>
      );
    }

    if (effectiveView === "settings") {
      return (
        <>
          {renderFallbackBanners({ includeApiError: false })}
          <SettingsView
            radars={radars}
            now={now}
            onLocaleChange={handleExplicitLocaleChange}
          />
        </>
      );
    }

    if (effectiveView === "actions") {
      return (
        <>
          {renderFallbackBanners({ includeApiError: false })}
          <ActionsPanel
            refreshSignal={actionsRefreshSeq}
            onPendingCountChange={setPendingActionCount}
            onClose={handleCloseActions}
            now={now}
          />
        </>
      );
    }

    if (effectiveView === "alerts") {
      return (
        <>
          {renderFallbackBanners({ includeApiError: false })}
          <AlertsPanel
            alerts={alerts}
            unreadCount={unreadAlertCount}
            radars={radars}
            unreadOnly={alertsUnreadOnly}
            radarFilter={alertsRadarFilter}
            nextCursor={alertsNextCursor}
            isLoading={alertsLoading}
            loadingMore={alertsLoadingMore}
            isMutating={isMutatingAlert}
            error={alertsError}
            sourceNamesById={sourceNamesById}
            onFilterChange={setAlertsFilter}
            onMarkRead={markAlertReadAction}
            onMarkAllRead={markAllAlertsReadAction}
            onLoadMore={loadMoreAlerts}
            onOpenSource={handleSelectSource}
            onOpenRadar={handleSelectRadar}
            onClose={handleCloseAlerts}
            now={now}
          />
        </>
      );
    }

    if (effectiveView === "radar") {
      if (radarDetail !== null) {
        return (
          <>
            {renderFallbackBanners({ includeApiError: false })}
            <RadarWorkspace
              mode="detail"
              radar={radarDetail}
              allSources={sources}
              isBatchRunning={
                runningRadarIds.has(radarDetail.radar_id) ||
                radarDetail.batch_running
              }
              isMutating={isMutatingRadar}
              notice={radarActionNotice}
              error={radarActionError ?? feedbackError}
              feedbackByKey={feedbackByKey}
              feedbackBusy={isMutatingFeedback}
              onTriggerRun={triggerRadarRunAction}
              onUpdate={updateRadarAction}
              onDelete={handleDeleteRadar}
              onSelectSource={handleSelectSource}
              onSubmitFeedback={submitFeedbackAction}
              onDeleteFeedback={deleteFeedbackAction}
              onDismissNotice={clearRadarActionNotice}
              now={now}
            />
          </>
        );
      }

      if (radarDetailLoading) {
        return (
          <>
            {renderFallbackBanners({ includeApiError: false })}
            <div className="workspace-status" role="status" aria-busy="true">
              <RefreshIcon className="spin" />
              <span>{tx("Radar yükleniyor…", "Loading radar…", locale)}</span>
            </div>
          </>
        );
      }

      if (normalizedRadarDetailError !== null) {
        return (
          <>
            {renderFallbackBanners({ includeApiError: false })}
            <div className="state-banners">
              <div
                className="state-banner state-banner--danger"
                role="alert"
                data-banner="radar-load-error"
              >
                <AlertOctagonIcon />
                <div className="state-banner-body">
                  <p>{normalizedRadarDetailError}</p>
                </div>
                <div className="state-banner-actions">
                  <button
                    type="button"
                    className="btn quiet"
                    onClick={() => {
                      void refreshRadarDetail();
                    }}
                  >
                    <RefreshIcon />
                    <span>{tx("Tekrar dene", "Try again", locale)}</span>
                  </button>
                </div>
              </div>
            </div>
          </>
        );
      }

      return (
        <>
          {renderFallbackBanners({ includeApiError: false })}
          <div className="empty-state" data-empty="radar-missing">
            <span className="empty-state-icon">
              <InboxIcon />
            </span>
            <p className="empty-state-body">
              {locale === "en" ? (
                <>
                  <strong>Selected radar not found.</strong> Choose another
                  radar or source from the sidebar.
                </>
              ) : (
                <>
                  <strong>Seçili radar bulunamadı.</strong> Kenar çubuğundan
                  başka bir radar ya da kaynak seçebilirsiniz.
                </>
              )}
            </p>
            <div className="empty-state-actions">
              <button
                type="button"
                className="btn quiet"
                onClick={() => setActiveView("source")}
              >
                {tx("Kaynaklara dön", "Back to sources", locale)}
              </button>
            </div>
          </div>
        </>
      );
    }

    if (detail !== null && operationalState !== null) {
      const isExploring = detail.graduation_state === "exploring";
      const showRecordTabs =
        !isExploring || detail.active_spec_version !== null;
      const effectiveIsStale = recordsIsStale || detail.is_stale;
      const showToolbar =
        !operationalState.isPreFirstRun ||
        records.length > 0 ||
        hasActiveFilter;
      const latestBrief = sourceBriefs[0] ?? null;
      const olderBriefs = sourceBriefs.slice(1);
      const headline = buildStageHeadline(
        latestRunDiffs,
        currentBrief === latestBrief ? currentBrief : null,
        locale,
      );
      const showStage = !isExploring && radarMarks.length > 0;

      return (
        <>
          <SourceHeader
            detail={detail}
            operationalState={operationalState}
            isRunning={isRunning}
            onTriggerRun={handleTriggerRun}
            onOpenXRay={handleOpenXRay}
            xRayButtonRef={xRayButtonRef}
            marks={radarMarks}
            headline={headline}
            now={now}
          />

          <StateBanner
            sourceId={detail.source_id}
            detail={detail}
            operationalState={operationalState}
            runNotice={runNotice}
            apiError={error}
            onRetry={handleRefresh}
            onDismissNotice={clearRunNotice}
            onRebaseline={handleRebaselineSource}
            isRebaselining={isRebaselining}
            rebaselineError={rebaselineError}
            rebaselineNotice={rebaselineNotice}
            onDismissRebaselineFeedback={clearRebaselineFeedback}
            llmConfigured={llmConfigured}
            onTriggerRepair={triggerRepairAction}
            isStartingRepair={isStartingRepair}
            repairError={repairError}
            repairNotice={repairNotice}
            onDismissRepairFeedback={clearRepairFeedback}
          />

          {!isExploring ? (
            <ScheduleBar
              source={detail}
              radars={radars}
              busy={isUpdatingSchedule}
              error={scheduleError}
              onUpdateSchedule={handleUpdateSchedule}
              now={now}
            />
          ) : null}

          {!isExploring && latestBrief !== null ? (
            <section
              className="source-brief-section"
              aria-label={tx(
                "Son değişiklik özeti",
                "Latest change summary",
                locale,
              )}
            >
              <h2 className="sr-only">
                {tx("Son değişiklik özeti", "Latest change summary", locale)}
              </h2>
              <BriefCard
                brief={latestBrief}
                hideHeadline={showStage && headline !== null}
                omitRecordKeys={latestBrief === currentBrief ? annotatedKeys : undefined}
                heading={tx("Değişiklik Özeti", "Change Summary", locale)}
                sourceNamesById={sourceNamesById}
                feedbackByKey={feedbackByKey}
                feedbackBusy={isMutatingFeedback}
                onSubmitFeedback={submitFeedbackAction}
                onDeleteFeedback={deleteFeedbackAction}
                onSelectSource={handleSelectSource}
                now={now}
              />

              {olderBriefs.length > 0 ? (
                <div className="source-brief-history-wrap">
                  <button
                    type="button"
                    className="btn quiet brief-history-toggle"
                    aria-expanded={showBriefHistory}
                    onClick={() => setShowBriefHistory((prev) => !prev)}
                  >
                    {showBriefHistory
                      ? tx(
                          "Önceki özetleri gizle",
                          "Hide previous summaries",
                          locale,
                        )
                      : locale === "en"
                        ? `Show previous summaries (${formatCount(olderBriefs.length, locale)})`
                        : `Önceki özetleri göster (${formatCount(olderBriefs.length, locale)})`}
                  </button>

                  {showBriefHistory ? (
                    <div className="source-brief-history">
                      {olderBriefs.map((brief) => (
                        <BriefCard
                          key={brief.brief_id}
                          brief={brief}
                          heading={tx(
                            "Değişiklik Özeti",
                            "Change Summary",
                            locale,
                          )}
                          sourceNamesById={sourceNamesById}
                          feedbackByKey={feedbackByKey}
                          feedbackBusy={isMutatingFeedback}
                          onSubmitFeedback={submitFeedbackAction}
                          onDeleteFeedback={deleteFeedbackAction}
                          onSelectSource={handleSelectSource}
                          now={now}
                        />
                      ))}
                    </div>
                  ) : null}
                </div>
              ) : null}
            </section>
          ) : null}

          {normalizedFeedbackError !== null ? (
            <div className="state-banners">
              <div
                className="state-banner state-banner--danger"
                role="alert"
                data-banner="feedback-error"
              >
                <AlertOctagonIcon />
                <div className="state-banner-body">
                  <p>{normalizedFeedbackError}</p>
                </div>
                <div className="state-banner-actions">
                  <button
                    type="button"
                    className="btn quiet"
                    onClick={clearFeedbackError}
                  >
                    {tx("Kapat", "Dismiss", locale)}
                  </button>
                </div>
              </div>
            </div>
          ) : null}

          {isExploring ? (
            <ExploreWorkspace
              detail={detail}
              session={exploreSession}
              probation={probation}
              isMutating={isMutatingExplore}
              onApprove={handleApproveSession}
              onReject={handleRejectSession}
              onReExplore={handleReExplore}
              onDeleteSource={handleDeleteSource}
              now={now}
            />
          ) : null}

          {showRecordTabs ? (
            <>
              <div
                className="tabs"
                role="tablist"
                aria-label={tx("Kaynak görünümleri", "Source views", locale)}
              >
                <button
                  ref={recordsTabRef}
                  id="tab-records"
                  type="button"
                  role="tab"
                  className="tab"
                  aria-selected={activeTab === "records"}
                  aria-controls="panel-records"
                  tabIndex={activeTab === "records" ? 0 : -1}
                  onClick={handleOpenRecords}
                  onKeyDown={handleTabKeyDown}
                >
                  <span>{tx("Kayıtlar", "Records", locale)}</span>
                  <span className="tab-count num">
                    {formatCount(recordsTotalCount, locale)}
                  </span>
                </button>

                <button
                  ref={changesTabRef}
                  id="tab-changes"
                  type="button"
                  role="tab"
                  className="tab"
                  aria-selected={activeTab === "changes"}
                  aria-controls="panel-changes"
                  tabIndex={activeTab === "changes" ? 0 : -1}
                  onClick={handleOpenChanges}
                  onKeyDown={handleTabKeyDown}
                >
                  <span>{tx("Değişiklikler", "Changes", locale)}</span>
                  <span className="tab-count num">
                    {formatCount(eventsTotalCount, locale)}
                  </span>
                </button>
              </div>

              <div
                id="panel-records"
                role="tabpanel"
                aria-labelledby="tab-records"
                className="tabpanel"
                tabIndex={activeTab === "records" ? 0 : -1}
                hidden={activeTab !== "records"}
              >
                {activeTab === "records" ? (
                  <>
                    {showToolbar ? (
                      <RecordsToolbar
                        query={query}
                        onQueryChange={setQuery}
                        filter={filter}
                        onFilterChange={setFilter}
                        counts={filterCounts}
                        latestRunDiffs={latestRunDiffs}
                        onOpenChanges={handleJumpToChanges}
                        hasMoreRecords={recordsNextCursor !== null}
                        loadedCount={records.length}
                        totalCount={recordsTotalCount}
                        now={now}
                      />
                    ) : null}

                    <RecordsTable
                      detail={detail}
                      records={filteredRecords}
                      latestRunDiffs={latestRunDiffs}
                      operationalState={operationalState}
                      isStale={effectiveIsStale}
                      hasActiveFilter={hasActiveFilter}
                      filterMode={filter}
                      searchQuery={query}
                      onClearFilters={handleClearFilters}
                      hasMore={recordsNextCursor !== null}
                      isLoadingMore={isLoadingMoreRecords}
                      onLoadMore={handleLoadMoreRecords}
                      isRunning={isRunning}
                      onTriggerRun={isExploring ? undefined : handleTriggerRun}
                      annotations={annotations}
                      now={now}
                    />
                  </>
                ) : null}
              </div>

              <div
                id="panel-changes"
                role="tabpanel"
                aria-labelledby="tab-changes"
                className="tabpanel"
                tabIndex={activeTab === "changes" ? 0 : -1}
                hidden={activeTab !== "changes"}
              >
                {activeTab === "changes" ? (
                  <ChangeFeed
                    detail={detail}
                    events={changeEvents}
                    records={records}
                    onOpenRecords={handleJumpToRecords}
                    hasMore={eventsNextCursor !== null}
                    isLoadingMore={isLoadingMoreEvents}
                    onLoadMore={handleLoadMoreEvents}
                    sourceRadarId={detail.radar_id ?? null}
                    feedbackByKey={feedbackByKey}
                    feedbackBusy={isMutatingFeedback}
                    onSubmitFeedback={submitFeedbackAction}
                    onDeleteFeedback={deleteFeedbackAction}
                    now={now}
                  />
                ) : null}
              </div>
            </>
          ) : null}

          {!isExploring ? (
            <DeleteSourceControl
              sourceId={detail.source_id}
              sourceName={detail.name}
              busy={isRunning || isMutatingExplore}
              onDelete={handleDeleteApprovedSource}
            />
          ) : null}
        </>
      );
    }

    if (isInitialLoading || isSourceLoading) {
      return (
        <>
          {renderFallbackBanners()}
          <div className="workspace-status" role="status" aria-busy="true">
            <RefreshIcon className="spin" />
            <span>
              {isInitialLoading
                ? tx("Veriler yükleniyor…", "Loading data…", locale)
                : tx("Kaynak yükleniyor…", "Loading source…", locale)}
            </span>
          </div>
        </>
      );
    }

    if (sources.length === 0) {
      return (
        <>
          <div className="page-head">
            <div className="grow">
              <h1>{tx("Kaynaklar", "Sources", locale)}</h1>
            </div>
          </div>

          {renderFallbackBanners()}

          {normalizedApiError === null ? (
            <div className="empty-state" data-empty="workspace">
              <span className="empty-state-icon">
                <InboxIcon />
              </span>
              <p className="empty-state-body">
                {locale === "en" ? (
                  <>
                    <strong>No monitored sources yet.</strong> Once you add a
                    source, its records and change feed will appear here.
                  </>
                ) : (
                  <>
                    <strong>Henüz izlenen kaynak yok.</strong> Bir kaynak
                    eklendiğinde kayıtlar ve değişiklik akışı burada görünür.
                  </>
                )}
              </p>
              <div className="empty-state-actions">
                <button
                  type="button"
                  className="btn primary"
                  onClick={handleStartCreate}
                >
                  <PlusIcon />
                  <span>{tx("Kaynak ekle", "Add source", locale)}</span>
                </button>
                <button
                  type="button"
                  className="btn quiet"
                  onClick={handleRefresh}
                >
                  <RefreshIcon />
                  <span>{tx("Yenile", "Refresh", locale)}</span>
                </button>
              </div>
            </div>
          ) : null}
        </>
      );
    }

    const activeSourceSummary =
      selectedSourceId !== null
        ? (sources.find((item) => item.source_id === selectedSourceId) ?? null)
        : null;

    return (
      <>
        <div className="page-head">
          <div className="grow">
            <h1>
              {activeSourceSummary?.name ?? tx("Kaynaklar", "Sources", locale)}
            </h1>
          </div>
        </div>
        {renderFallbackBanners()}
      </>
    );
  };

  const shellView: AppShellView =
    effectiveView === "explore" ? "create-source" : effectiveView;

  return (
    <AppShell
      sources={sources}
      selectedSourceId={selectedSourceId}
      onSelectSource={handleSelectSource}
      sseStatus={sseStatus}
      isCreatingSource={effectiveView === "explore"}
      onStartCreate={handleStartCreate}
      activeView={shellView}
      radars={radars}
      selectedRadarId={selectedRadarId}
      onSelectRadar={handleSelectRadar}
      onOpenCreateRadar={handleOpenCreateRadar}
      unreadAlertCount={unreadAlertCount}
      onOpenAlerts={handleOpenAlerts}
      pendingActionCount={pendingActionCount}
      onOpenActions={handleOpenActions}
      onOpenSettings={handleOpenSettings}
      liveAnnouncement={liveAnnouncement}
    >
      {renderWorkspaceContent()}
      {detail !== null ? (
        <XRayDrawer
          isOpen={isXRayOpen && effectiveView === "source"}
          sourceId={detail.source_id}
          detail={detail}
          lastSseEventId={lastSseEventId}
          returnFocusRef={xRayButtonRef}
          onClose={handleCloseXRay}
          onSourceMutated={handleRefresh}
          now={now}
        />
      ) : null}
    </AppShell>
  );
}

export function App(props: AppProps = {}) {
  return (
    <LocaleProvider>
      <AppContent {...props} />
    </LocaleProvider>
  );
}

export default App;
