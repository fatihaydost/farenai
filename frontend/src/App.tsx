import {
  Suspense,
  lazy,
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
  ExploreApproveOptions,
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
import { BriefItemNote } from "./components/BriefCard";
import { ChangeFeed } from "./components/ChangeFeed";
import { DeleteSourceControl } from "./components/DeleteSourceControl";
import { useUnreadSignal } from "./hooks/useUnreadSignal";
import { ExploreCreatePanel } from "./components/ExploreCreatePanel";
import { ExploreWorkspace } from "./components/ExploreWorkspace";
import {
  ActivityIcon,
  AlertOctagonIcon,
  ClockIcon,
  InboxIcon,
  PlusIcon,
  RadarIcon,
  RefreshIcon,
  SlidersIcon,
  WifiOffIcon,
} from "./components/Icons";
import { RadarWorkspace } from "./components/RadarWorkspace";
import { RecordsTable } from "./components/RecordsTable";
import {
  RecordsToolbar,
  deriveRecordsFilterCounts,
} from "./components/RecordsToolbar";
import { ScheduleBar } from "./components/ScheduleBar";
import { RecordMap } from "./components/RecordMap";
import { SourceHeader } from "./components/SourceHeader";
import { StateBanner } from "./components/StateBanner";
import { SourcesView } from "./components/SourcesView";
import { TodayView } from "./components/TodayView";

const SettingsView = lazy(() =>
  import("./components/SettingsView").then((m) => ({ default: m.SettingsView })),
);
const XRayDrawer = lazy(() =>
  import("./components/XRayDrawer").then((m) => ({ default: m.XRayDrawer })),
);
import { useIsBeside } from "./hooks/useMapPanel";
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
import { buildRecordBands, countBands } from "./lib/recordBands";
import { buildRadarMarks, buildStageHeadline, markTurnover, showsLatestDiffs } from "./lib/radarMarks";
import { formatCount, sanitizeSingleLine } from "./lib/format";
import { formatRouteHash, parseRouteHash, readInitialRoute } from "./lib/route";
import {
  deriveLatestRunDiffs,
  deriveSourceOperationalState,
  filterRecords,
  formatScheduleInterval,
  type RecordsFilterMode,
} from "./lib/recordView";

type WorkspaceTab = "records" | "changes" | "settings";
/** Tabs of the pane beside the records on a wide window. */
type SideTab = "radar" | "changes" | "xray" | "settings";
const SIDE_TABS: readonly SideTab[] = ["radar", "changes", "xray", "settings"];
const WORKSPACE_TABS: readonly WorkspaceTab[] = ["records", "changes", "settings"];
/** Marks history entries made by the app: before such an entry lies another page of the app. */
const IN_APP = "inApp";

type ActiveView =
  | "today"
  | "sources"
  | "source"
  | "radar"
  | "create-radar"
  | "alerts"
  | "actions"
  | "settings"
  | "explore";

export interface AppProps extends UseSourceMonitorOptions {
  readonly now?: Date;
  /** Page shown when the address names none. */
  readonly startView?: "today" | "source";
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

function AppContent({ now, startView = "source", ...monitorOptions }: AppProps) {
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

  useUnreadSignal(unreadAlertCount, alerts[0] ?? null);

  sseEventHandlerRef.current = handleRadarsSseEvent;
  sseReconnectHandlerRef.current = () => {
    void refreshAllRadarsAndAlerts();
    refreshPendingActionCount();
    setActionsRefreshSeq((seq) => seq + 1);
  };

  const [activeView, setActiveView] = useState<ActiveView>(
    initialRoute?.view ?? startView,
  );
  const [activeTab, setActiveTab] = useState<WorkspaceTab>("records");
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<RecordsFilterMode>("all");
  const [isXRayOpen, setIsXRayOpen] = useState(false);

  const effectiveView: ActiveView =
    (activeView === "radar" && selectedRadarId === null) ||
    // Without any source there is nothing to report; the empty workspace says how to start.
    (activeView === "today" && !isInitialLoading && sources.length === 0)
      ? "source"
      : activeView;

  // Settings lie over the page they were opened from.
  const pageViewRef = useRef<Exclude<ActiveView, "settings">>("today");
  if (effectiveView !== "settings") {
    pageViewRef.current = effectiveView;
  }
  const pageView =
    pageViewRef.current === "today" && !isInitialLoading && sources.length === 0
      ? "source"
      : pageViewRef.current;
  const isBeside = useIsBeside();
  const [sideTab, setSideTab] = useState<SideTab>("radar");
  /** X-Ray stays mounted once opened, so an edit there survives a look at another tab. */
  const [wasXRayShown, setWasXRayShown] = useState(false);
  const sideTabRefs = useRef<Partial<Record<SideTab, HTMLButtonElement | null>>>({});

  const returnViewRef = useRef<"source" | "radar">("source");
  const prevEffectiveViewRef = useRef<ActiveView>(effectiveView);
  const prevSelectedSourceIdRef = useRef<string | null>(selectedSourceId);
  const prevLocaleRef = useRef<Locale>(locale);
  const tabRefs = useRef<Partial<Record<WorkspaceTab, HTMLButtonElement | null>>>({});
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

  const handleCloseSettings = useCallback((): void => {
    setActiveView(pageViewRef.current);
  }, []);

  const handleOpenToday = useCallback((): void => {
    setIsXRayOpen(false);
    setActiveView("today");
  }, []);

  // Every finished summary writes an alert, so the newest one tells when to read again.
  const todaySummaryKey = `${alerts[0]?.alert_id ?? ""}:${unreadAlertCount}`;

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

  const handleOpenXRay = useCallback((): void => {
    // Its own history entry, so Back on a phone closes the window instead of leaving the page.
    window.history.pushState({ overlay: "xray", [IN_APP]: true }, "");
    setIsXRayOpen(true);
  }, []);

  const handleCloseXRay = useCallback((): void => {
    setIsXRayOpen(false);
    const state: unknown = window.history.state;
    if (typeof state === "object" && state !== null && "overlay" in state) {
      window.history.back();
    }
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
      setSideTab("radar");
      setWasXRayShown(false);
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
      window.history.pushState({ [IN_APP]: true }, "", target);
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
        setActiveView(startView);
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
  }, [startView]);

  const handleOpenSources = useCallback((): void => setActiveView("sources"), []);

  const handleBack = useCallback((): void => {
    const state: unknown = window.history.state;
    if (typeof state === "object" && state !== null && IN_APP in state) {
      window.history.back();
    } else {
      setActiveView("sources");
    }
  }, []);

  // A new page starts at the top instead of inheriting the previous page's scroll offset.
  const scrollKey = `${pageView}|${selectedSourceId ?? ""}|${selectedRadarId ?? ""}`;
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
    (sessionId: string, options?: ExploreApproveOptions) =>
      approveSession(sessionId, options),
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

  const handleClearFilters = useCallback((): void => {
    setQuery("");
    setFilter("all");
  }, []);

  const activateTabWithFocus = useCallback((nextTab: WorkspaceTab): void => {
    setActiveTab(nextTab);
    tabRefs.current[nextTab]?.focus();
  }, []);

  const handleJumpToRecords = useCallback((): void => {
    activateTabWithFocus("records");
  }, [activateTabWithFocus]);

  const handleTabKeyDown = useCallback(
    (event: KeyboardEvent<HTMLButtonElement>, tabs: readonly WorkspaceTab[]): void => {
      const current = tabs.indexOf(activeTab);
      let next: number;
      switch (event.key) {
        case "ArrowLeft":
          next = (current - 1 + tabs.length) % tabs.length;
          break;
        case "ArrowRight":
          next = (current + 1) % tabs.length;
          break;
        case "Home":
          next = 0;
          break;
        case "End":
          next = tabs.length - 1;
          break;
        default:
          return;
      }
      event.preventDefault();
      activateTabWithFocus(tabs[next] ?? "records");
    },
    [activeTab, activateTabWithFocus],
  );

  const latestRunDiffs = useMemo(
    () =>
      markTurnover(
        deriveLatestRunDiffs(
          changeEvents,
          detail?.last_run_at,
          detail?.latest_run_summary,
        ),
        records,
      ),
    [changeEvents, detail?.last_run_at, detail?.latest_run_summary, records],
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

  // Records are paged with removed ones last, so "All" is complete before the pages run out.
  const hasMoreShown =
    recordsNextCursor !== null &&
    (filter !== "all" ||
      detail === null ||
      records.filter((record) => record.status !== "gone").length <
        detail.active_record_count);

  const hasActiveFilter = query.trim().length > 0 || filter !== "all";

  // The summary written for the latest check; an older one must not explain today's records.
  const currentBrief =
    sourceBriefs.find(
      (brief) => brief.run_id !== null && brief.run_id === latestRunDiffs.latestRunId,
    ) ?? null;

  const recordBands = useMemo(
    () =>
      detail !== null ? buildRecordBands(detail, records, now ?? new Date(), locale) : null,
    [detail, records, now, locale],
  );

  const radarMarks = useMemo(
    () =>
      detail !== null
        ? buildRadarMarks(detail, records, latestRunDiffs, currentBrief, locale, recordBands)
        : [],
    [detail, records, latestRunDiffs, currentBrief, locale, recordBands],
  );

  const radarBands = useMemo(
    () => countBands(radarMarks, recordBands),
    [radarMarks, recordBands],
  );

  const onMap =
    pageView === "source"
      ? detail !== null &&
        operationalState !== null &&
        detail.graduation_state !== "exploring" &&
        radarMarks.length > 0
      : pageView === "radar" && radarDetail !== null && radarDetail.sources.length > 0;

  const isSplit = onMap && isBeside && pageView === "source";

  const activateSideTab = useCallback((next: SideTab): void => {
    setSideTab(next);
    if (next === "xray") {
      setWasXRayShown(true);
    }
    sideTabRefs.current[next]?.focus();
  }, []);

  const handleJumpToChanges = useCallback((): void => {
    if (isSplit) {
      activateSideTab("changes");
    } else {
      activateTabWithFocus("changes");
    }
  }, [isSplit, activateSideTab, activateTabWithFocus]);

  const showRecordsTab = useCallback(() => setActiveTab("records"), []);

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
    if (pageView === "explore") {
      return (
        <>
          {renderFallbackBanners({ includeApiError: false })}
          <ExploreCreatePanel
            onSubmit={handleStartExplore}
            onCancel={handleCancelCreate}
            isSubmitting={isMutatingExplore}
            browserAvailable={browserAvailable}
            sources={sources}
            onSelectSource={handleSelectSource}
            onOpenSettings={llmConfigured || isInitialLoading ? undefined : handleOpenSettings}
          />
        </>
      );
    }

    if (pageView === "sources") {
      return (
        <>
          {renderFallbackBanners({ includeApiError: true })}
          <SourcesView
            sources={sources}
            radars={radars}
            onSelectSource={handleSelectSource}
            onSelectRadar={handleSelectRadar}
            onStartCreate={handleStartCreate}
            onCreateRadar={handleOpenCreateRadar}
            now={now}
          />
        </>
      );
    }

    if (pageView === "create-radar") {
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

    if (pageView === "today") {
      return (
        <>
          {renderFallbackBanners({ includeApiError: true })}
          <TodayView
            sources={sources}
            radars={radars}
            summaryKey={todaySummaryKey}
            onSelectSource={handleSelectSource}
            onSelectRadar={handleSelectRadar}
            now={now}
          />
        </>
      );
    }

    if (pageView === "actions") {
      return (
        <>
          {renderFallbackBanners({ includeApiError: false })}
          <ActionsPanel
            refreshSignal={actionsRefreshSeq}
            onPendingCountChange={setPendingActionCount}
            now={now}
          />
        </>
      );
    }

    if (pageView === "alerts") {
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
            now={now}
          />
        </>
      );
    }

    if (pageView === "radar") {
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
              <span>{tx("Grup yükleniyor…", "Loading group…", locale)}</span>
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
                  <strong>Selected group not found.</strong> Choose another
                  group or source from the sidebar.
                </>
              ) : (
                <>
                  <strong>Seçili grup bulunamadı.</strong> Kenar çubuğundan
                  başka bir grup ya da kaynak seçebilirsiniz.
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
      const headline = buildStageHeadline(
        latestRunDiffs,
        currentBrief === (sourceBriefs[0] ?? null) ? currentBrief : null,
        locale,
      );
      // An unapproved source has nothing to schedule yet.
      const tabs = isExploring
        ? WORKSPACE_TABS.filter((tab) => tab !== "settings")
        : WORKSPACE_TABS;
      const shownTab = !isSplit && tabs.includes(activeTab) ? activeTab : "records";
      const tabLabels: Readonly<Record<WorkspaceTab, string>> = {
        records: tx("Kayıtlar", "Records", locale),
        changes: tx("Değişiklikler", "Changes", locale),
        settings: tx("Kontrol", "Checks", locale),
      };
      const tabHints: Readonly<Record<WorkspaceTab, string>> = {
        records: formatCount(detail.active_record_count, locale),
        changes: formatCount(eventsTotalCount, locale),
        settings: detail.schedule_enabled
          ? formatScheduleInterval(detail.schedule_interval_s, locale)
          : tx("otomatik kapalı", "manual", locale),
      };

      const changesPanel = (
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
                    briefs={sourceBriefs}
                    now={now}
                  />
      );
      const settingsPanel = (
                    <>
                      <ScheduleBar
                        source={detail}
                        radars={radars}
                        busy={isUpdatingSchedule}
                        error={scheduleError}
                        onUpdateSchedule={handleUpdateSchedule}
                        now={now}
                      />
                      <DeleteSourceControl
                        sourceId={detail.source_id}
                        sourceName={detail.name}
                        busy={isRunning || isMutatingExplore}
                        onDelete={handleDeleteApprovedSource}
                      />
                    </>
      );

      const page = (
        <>
          <SourceHeader
            detail={detail}
            operationalState={operationalState}
            isRunning={isRunning}
            onTriggerRun={handleTriggerRun}
            onOpenXRay={
              // Before the first approval there is no reading to look into.
              isSplit || detail.active_spec_version === null ? undefined : handleOpenXRay
            }
            xRayButtonRef={xRayButtonRef}
            inPane={onMap}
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
            lastVerification={
              probation?.source_id === detail.source_id
                ? (probation.verifications?.[0] ?? null)
                : null
            }
            onTriggerRepair={triggerRepairAction}
            isStartingRepair={isStartingRepair}
            repairError={repairError}
            repairNotice={repairNotice}
            onDismissRepairFeedback={clearRepairFeedback}
          />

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
              browserAvailable={browserAvailable}
              now={now}
            />
          ) : null}

          {showRecordTabs ? (
            <>
              {isSplit ? null : (
              <div
                className="tabs tabs--page"
                role="tablist"
                aria-label={tx("Kaynak görünümleri", "Source views", locale)}
              >
                {tabs.map((tab) => (
                  <button
                    key={tab}
                    ref={(node) => {
                      tabRefs.current[tab] = node;
                    }}
                    id={`tab-${tab}`}
                    type="button"
                    role="tab"
                    className="tab"
                    aria-selected={shownTab === tab}
                    aria-controls={`panel-${tab}`}
                    tabIndex={shownTab === tab ? 0 : -1}
                    onClick={() => setActiveTab(tab)}
                    onKeyDown={(event) => handleTabKeyDown(event, tabs)}
                  >
                    <span>{tabLabels[tab]}</span>
                    <span className="tab-count num">{tabHints[tab]}</span>
                  </button>
                ))}
              </div>
              )}

              <div
                id="panel-records"
                role={isSplit ? "region" : "tabpanel"}
                aria-label={isSplit ? tabLabels.records : undefined}
                aria-labelledby={isSplit ? undefined : "tab-records"}
                className="tabpanel"
                tabIndex={shownTab === "records" ? 0 : -1}
                hidden={shownTab !== "records"}
              >
                {shownTab === "records" ? (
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
                        isListComplete={!hasMoreShown}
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
                      hasMore={hasMoreShown}
                      isLoadingMore={isLoadingMoreRecords}
                      onLoadMore={handleLoadMoreRecords}
                      isRunning={isRunning}
                      onTriggerRun={isExploring ? undefined : handleTriggerRun}
                      annotations={annotations}
                      bands={recordBands}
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
                tabIndex={shownTab === "changes" ? 0 : -1}
                hidden={shownTab !== "changes"}
              >
                {shownTab === "changes" ? (
                  changesPanel
                ) : null}
              </div>

              {!isExploring ? (
                <div
                  id="panel-settings"
                  role="tabpanel"
                  aria-labelledby="tab-settings"
                  className="tabpanel"
                  tabIndex={shownTab === "settings" ? 0 : -1}
                  hidden={shownTab !== "settings"}
                >
                  {shownTab === "settings" ? (
                    settingsPanel
                  ) : null}
                </div>
              ) : null}
            </>
          ) : null}
        </>
      );
      const sideLabels: Readonly<Record<SideTab, string>> = {
        radar: "Radar",
        changes: tx("Değişiklikler", "Changes", locale),
        xray: "X-Ray",
        settings: tx("Kontrol", "Checks", locale),
      };
      const sideIcons: Readonly<Record<SideTab, ReactNode>> = {
        radar: <RadarIcon />,
        changes: <ClockIcon />,
        xray: <ActivityIcon />,
        settings: <SlidersIcon />,
      };
      const sideHead = isSplit ? (
        <div className="side-tabs" role="tablist" aria-label={tx("Yan panel", "Side panel", locale)}>
          {SIDE_TABS.map((tab, index) => (
            <button
              key={tab}
              ref={(node) => {
                sideTabRefs.current[tab] = node;
              }}
              id={`side-tab-${tab}`}
              type="button"
              role="tab"
              className="side-tab"
              aria-selected={sideTab === tab}
              aria-controls={`side-panel-${tab}`}
              tabIndex={sideTab === tab ? 0 : -1}
              onClick={() => activateSideTab(tab)}
              onKeyDown={(event) => {
                const step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
                if (step !== 0) {
                  event.preventDefault();
                  activateSideTab(SIDE_TABS.at((index + step) % SIDE_TABS.length) ?? "radar");
                }
              }}
            >
              {sideIcons[tab]}
              <span>{sideLabels[tab]}</span>
              {tab === "changes" && eventsTotalCount > 0 ? (
                <span className="tab-count num">{formatCount(eventsTotalCount, locale)}</span>
              ) : null}
            </button>
          ))}
        </div>
      ) : null;
      const sideBody = isSplit ? (
        <>
          {sideTab === "changes" || sideTab === "settings" ? (
            <div
              id={`side-panel-${sideTab}`}
              className="side-body"
              role="tabpanel"
              aria-labelledby={`side-tab-${sideTab}`}
            >
              {sideTab === "changes" ? changesPanel : settingsPanel}
            </div>
          ) : null}
          {wasXRayShown ? (
            <div
              id="side-panel-xray"
              className="side-body side-body--xray"
              role="tabpanel"
              aria-labelledby="side-tab-xray"
              hidden={sideTab !== "xray"}
            >
              <Suspense fallback={null}>
                <XRayDrawer
                  isOpen
                  isInline
                  sourceId={detail.source_id}
                  detail={detail}
                  lastSseEventId={lastSseEventId}
                  onClose={() => activateSideTab("radar")}
                  onSourceMutated={handleRefresh}
                  now={now}
                />
              </Suspense>
            </div>
          ) : null}
        </>
      ) : null;
      return onMap ? (
        <RecordMap
          key={detail.source_id}
          marks={radarMarks}
          bands={radarBands}
          isRunning={isRunning}
          onShowRecords={showRecordsTab}
          sideHead={sideHead}
          sideBody={sideBody}
          isStageShown={!isSplit || sideTab === "radar"}
        >
          {page}
        </RecordMap>
      ) : (
        page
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
      isMap={onMap}
      radars={radars}
      selectedRadarId={selectedRadarId}
      onSelectRadar={handleSelectRadar}
      onOpenCreateRadar={handleOpenCreateRadar}
      unreadAlertCount={unreadAlertCount}
      onOpenToday={handleOpenToday}
      onOpenSources={handleOpenSources}
      onBack={handleBack}
      onOpenAlerts={handleOpenAlerts}
      pendingActionCount={pendingActionCount}
      onOpenActions={handleOpenActions}
      onOpenSettings={handleOpenSettings}
      liveAnnouncement={liveAnnouncement}
    >
      <div className="page">{renderWorkspaceContent()}</div>
      {effectiveView === "settings" ? (
        <Suspense fallback={null}>
          <SettingsView
            radars={radars}
            now={now}
            onLocaleChange={handleExplicitLocaleChange}
            onClose={handleCloseSettings}
          />
        </Suspense>
      ) : null}
      {detail !== null && isXRayOpen && !isSplit && effectiveView === "source" ? (
        <Suspense fallback={null}>
          <XRayDrawer
            isOpen
            sourceId={detail.source_id}
            detail={detail}
            lastSseEventId={lastSseEventId}
            returnFocusRef={xRayButtonRef}
            onClose={handleCloseXRay}
            onSourceMutated={handleRefresh}
            now={now}
          />
        </Suspense>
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
