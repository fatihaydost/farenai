import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type KeyboardEvent,
  type ReactNode,
} from "react";

import type { components } from "../api/generated";
import type { ConnectionStatus } from "../api/sseClient";
import { useLocale, type Locale } from "../i18n";
import { formatCount } from "../lib/format";
import {
  formatScheduleInterval,
  getConnectionStatusLabelTr,
  getGraduationBadgeLabelTr,
  getHealthLabelTr,
} from "../lib/recordView";
import {
  AlertOctagonIcon,
  AlertTriangleIcon,
  BellIcon,
  CheckCircleIcon,
  ChevronDownIcon,
  ClockIcon,
  CompassIcon,
  PlayIcon,
  PlusIcon,
  RadarIcon,
  ShieldCheckIcon,
  SlidersIcon,
  WifiOffIcon,
} from "./Icons";

type SourceSummaryDTO = components["schemas"]["SourceSummaryDTO"];
type RadarSummaryDTO = components["schemas"]["RadarSummaryDTO"];

export type AppShellView =
  | "source"
  | "create-source"
  | "radar"
  | "create-radar"
  | "alerts"
  | "actions"
  | "settings";

export interface AppShellProps {
  readonly sources: readonly SourceSummaryDTO[];
  readonly selectedSourceId: string | null;
  readonly onSelectSource: (sourceId: string) => void;
  readonly sseStatus: ConnectionStatus;
  readonly isCreatingSource?: boolean;
  readonly onStartCreate?: () => void;
  readonly activeView?: AppShellView;
  readonly radars?: readonly RadarSummaryDTO[];
  readonly selectedRadarId?: string | null;
  readonly onSelectRadar?: (radarId: string) => void;
  readonly onOpenCreateRadar?: () => void;
  readonly unreadAlertCount?: number;
  readonly onOpenAlerts?: () => void;
  readonly pendingActionCount?: number;
  readonly onOpenActions?: () => void;
  readonly onOpenSettings?: () => void;
  readonly liveAnnouncement?: string | null;
  readonly children: ReactNode;
}

type SourceStatusTone = "ok" | "warn" | "bad" | "idle" | "info" | "attention";
type SourceStatusIconKind =
  | "check"
  | "triangle"
  | "octagon"
  | "clock"
  | "compass"
  | "shield"
  | "mark-dot";

interface SourceSidebarMeta {
  readonly tone: SourceStatusTone;
  readonly iconKind: SourceStatusIconKind;
  readonly sublabel: string;
}

function formatRecordCount(count: number, locale: Locale): string {
  const num = formatCount(count, locale);
  if (locale === "en") {
    return `${num} ${count === 1 ? "record" : "records"}`;
  }
  return `${num} kayıt`;
}

function formatRadarSublabel(radar: RadarSummaryDTO, locale: Locale): string {
  const memberNum = formatCount(radar.member_count, locale);
  const countPart =
    locale === "en"
      ? `${memberNum} ${radar.member_count === 1 ? "source" : "sources"}`
      : `${memberNum} kaynak`;
  const isPaused = radar.status === "paused" || !radar.enabled;
  if (isPaused) {
    return `${countPart} · ${locale === "en" ? "Paused" : "Duraklatıldı"}`;
  }
  if (radar.batch_running) {
    return `${countPart} · ${locale === "en" ? "Checking…" : "Kontrol sürüyor"}`;
  }
  if (radar.unread_alert_count > 0) {
    const unreadNum = formatCount(radar.unread_alert_count, locale);
    return locale === "en"
      ? `${countPart} · ${unreadNum} new ${radar.unread_alert_count === 1 ? "alert" : "alerts"}`
      : `${countPart} · ${unreadNum} yeni uyarı`;
  }
  return countPart;
}

function appendScheduleSuffix(
  baseSublabel: string,
  source: SourceSummaryDTO,
  locale: Locale,
): string {
  if (!source.schedule_enabled) {
    return baseSublabel;
  }
  const intervalLabel = formatScheduleInterval(
    source.schedule_interval_s,
    locale,
  );
  if (intervalLabel === "—") {
    return baseSublabel;
  }
  return locale === "en"
    ? `${baseSublabel} · Every ${intervalLabel}`
    : `${baseSublabel} · Her ${intervalLabel}`;
}

function getSourceSidebarMeta(
  source: SourceSummaryDTO,
  locale: Locale,
): SourceSidebarMeta {
  const staleSuffix = locale === "en" ? "stale" : "bayat";
  if (source.graduation_state === "exploring") {
    const label =
      getGraduationBadgeLabelTr(source, locale) ??
      (locale === "en" ? "Pending inspection" : "İnceleme bekleniyor");
    if (source.latest_explore_state === "awaiting_approval") {
      return {
        tone: "attention",
        iconKind: "mark-dot",
        sublabel: label,
      };
    }
    if (source.latest_explore_state === "running") {
      return {
        tone: "info",
        iconKind: "compass",
        sublabel: label,
      };
    }
    if (source.latest_explore_state === "failed") {
      return {
        tone: "bad",
        iconKind: "octagon",
        sublabel: label,
      };
    }
    if (
      source.active_spec_version !== null &&
      source.active_spec_version !== undefined
    ) {
      return {
        tone: "warn",
        iconKind: "triangle",
        sublabel: label,
      };
    }
    return {
      tone: "idle",
      iconKind: "compass",
      sublabel: label,
    };
  }

  if (source.health_state === "needs_attention") {
    return {
      tone: "bad",
      iconKind: "octagon",
      sublabel: getHealthLabelTr("needs_attention", locale),
    };
  }

  if (source.health_state === "suspect") {
    const label = getHealthLabelTr("suspect", locale);
    return {
      tone: "warn",
      iconKind: "triangle",
      sublabel: source.is_stale ? `${label} · ${staleSuffix}` : label,
    };
  }

  if (source.health_state !== "healthy") {
    const label = getHealthLabelTr(source.health_state, locale);
    return {
      tone: "warn",
      iconKind: "triangle",
      sublabel: source.is_stale ? `${label} · ${staleSuffix}` : label,
    };
  }

  if (source.last_run_status === "sandbox_unavailable") {
    const hasKnownRecords =
      source.baseline_established || source.active_record_count > 0;
    const isBrowserTier = source.fetch_tier === "browser";
    const sbLabel = isBrowserTier
      ? locale === "en"
        ? "Browser unavailable"
        : "Tarayıcı erişilemiyor"
      : locale === "en"
        ? "Sandbox unavailable"
        : "Sandbox erişilemiyor";
    return {
      tone: "warn",
      iconKind: "triangle",
      sublabel: hasKnownRecords
        ? `${sbLabel} · ${formatRecordCount(source.active_record_count, locale)}`
        : sbLabel,
    };
  }

  if (
    source.last_run_status === "fetch_error" ||
    source.last_run_status === "interrupted"
  ) {
    const hasKnownRecords =
      source.baseline_established || source.active_record_count > 0;
    const failureLabel =
      source.last_run_status === "fetch_error" &&
      source.consecutive_fetch_errors > 0
        ? locale === "en"
          ? `Fetch error (${formatCount(source.consecutive_fetch_errors, locale)})`
          : `Erişim hatası (${formatCount(source.consecutive_fetch_errors, locale)})`
        : locale === "en"
          ? "Check failed"
          : "Kontrol başarısız";
    return {
      tone: "warn",
      iconKind: "triangle",
      sublabel: hasKnownRecords
        ? `${failureLabel} · ${formatRecordCount(source.active_record_count, locale)}`
        : failureLabel,
    };
  }

  if (source.graduation_state === "probation") {
    const probLabel =
      getGraduationBadgeLabelTr(source, locale) ??
      `${locale === "en" ? "Verifying" : "Doğrulama"} ${source.probation_verified_runs}/${source.probation_required_runs}`;
    const isPreFirstRunProbation =
      !source.baseline_established &&
      (source.last_run_at === null || source.last_run_at === undefined) &&
      source.active_record_count === 0;
    const baseSublabel = isPreFirstRunProbation
      ? probLabel
      : `${probLabel} · ${formatRecordCount(source.active_record_count, locale)}`;
    return {
      tone: "info",
      iconKind: "shield",
      sublabel: appendScheduleSuffix(baseSublabel, source, locale),
    };
  }

  if (
    !source.baseline_established &&
    (source.last_run_at === null || source.last_run_at === undefined)
  ) {
    return {
      tone: "idle",
      iconKind: "clock",
      sublabel: appendScheduleSuffix(
        locale === "en" ? "Not checked yet" : "Henüz kontrol edilmedi",
        source,
        locale,
      ),
    };
  }

  return {
    tone: "ok",
    iconKind: "check",
    sublabel: appendScheduleSuffix(
      formatRecordCount(source.active_record_count, locale),
      source,
      locale,
    ),
  };
}

function renderStatusIcon(iconKind: SourceStatusIconKind): ReactNode {
  switch (iconKind) {
    case "check":
      return <CheckCircleIcon />;
    case "triangle":
      return <AlertTriangleIcon />;
    case "octagon":
      return <AlertOctagonIcon />;
    case "clock":
      return <ClockIcon />;
    case "compass":
      return <CompassIcon />;
    case "shield":
      return <ShieldCheckIcon />;
    case "mark-dot":
      return <span className="grad-dot" aria-hidden="true" />;
  }
}

function getConnectionClassName(sseStatus: ConnectionStatus): string {
  switch (sseStatus) {
    case "connected":
      return "live";
    case "connecting":
      return "live connecting";
    case "disconnected":
      return "live off";
  }
}

function renderConnectionGlyph(sseStatus: ConnectionStatus): ReactNode {
  switch (sseStatus) {
    case "connected":
      return <i aria-hidden="true" />;
    case "connecting":
      return <ClockIcon />;
    case "disconnected":
      return <WifiOffIcon />;
  }
}

export function AppShell({
  sources,
  selectedSourceId,
  onSelectSource,
  sseStatus,
  isCreatingSource = false,
  onStartCreate,
  activeView,
  radars = [],
  selectedRadarId = null,
  onSelectRadar,
  onOpenCreateRadar,
  unreadAlertCount = 0,
  onOpenAlerts,
  pendingActionCount = 0,
  onOpenActions,
  onOpenSettings,
  liveAnnouncement = null,
  children,
}: AppShellProps) {
  const { locale, tx } = useLocale();
  const [isSwitcherOpen, setIsSwitcherOpen] = useState(false);
  const listboxId = useId();
  const radarsListboxId = useId();
  const radarsLabelId = useId();

  const switcherRef = useRef<HTMLDivElement | null>(null);
  const switchButtonRef = useRef<HTMLButtonElement | null>(null);
  const addButtonRef = useRef<HTMLButtonElement | null>(null);
  const optionRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const radarOptionRefs = useRef<Array<HTMLButtonElement | null>>([]);
  const pendingFocusTargetRef = useRef<
    | { readonly kind: "radar"; readonly index: number }
    | { readonly kind: "source"; readonly index: number }
    | { readonly kind: "add" }
    | null
  >(null);

  const resolvedView: AppShellView =
    activeView ?? (isCreatingSource ? "create-source" : "source");
  const safeUnreadAlerts = Math.max(0, unreadAlertCount);
  const safePendingActions = Math.max(0, pendingActionCount);
  const showRadarsSection =
    onOpenCreateRadar !== undefined || radars.length > 0;
  const alertsAriaLabel =
    safeUnreadAlerts > 0
      ? locale === "en"
        ? `Alerts, ${formatCount(safeUnreadAlerts, locale)} unread`
        : `Uyarılar, ${formatCount(safeUnreadAlerts, locale)} okunmamış`
      : tx("Uyarılar", "Alerts");
  const actionsAriaLabel =
    safePendingActions > 0
      ? locale === "en"
        ? `Approvals, ${formatCount(safePendingActions, locale)} waiting`
        : `Onaylar, ${formatCount(safePendingActions, locale)} bekliyor`
      : tx("Onaylar", "Approvals");

  const activeSource =
    selectedSourceId !== null
      ? (sources.find((source) => source.source_id === selectedSourceId) ?? null)
      : null;

  const activeRadar =
    selectedRadarId !== null
      ? (radars.find((radar) => radar.radar_id === selectedRadarId) ?? null)
      : null;

  const mobileSwitchLabel = (() => {
    switch (resolvedView) {
      case "alerts":
        return tx("Uyarılar", "Alerts");
      case "actions":
        return tx("Onaylar", "Approvals");
      case "settings":
        return tx("Ayarlar", "Settings");
      case "create-radar":
        return tx("Yeni grup ekle", "Add new group");
      case "create-source":
        return tx("Yeni kaynak ekle", "Add new source");
      case "radar":
        return activeRadar?.name ?? tx("Gruplar", "Groups");
      case "source":
        return activeSource?.name ?? tx("Kaynaklar", "Sources");
    }
  })();

  const connectionLabel = getConnectionStatusLabelTr(sseStatus, locale);
  const connectionClassName = getConnectionClassName(sseStatus);
  const prevSseStatusRef = useRef<ConnectionStatus>(sseStatus);
  const [sseTransitionText, setSseTransitionText] = useState<string>("");

  useEffect(() => {
    if (prevSseStatusRef.current !== sseStatus) {
      prevSseStatusRef.current = sseStatus;
      setSseTransitionText(
        locale === "en"
          ? `Connection status: ${connectionLabel}`
          : `Bağlantı durumu: ${connectionLabel}`,
      );
    }
  }, [sseStatus, connectionLabel, locale]);

  const closeSwitcher = useCallback((restoreFocus: boolean): void => {
    pendingFocusTargetRef.current = null;
    setIsSwitcherOpen(false);
    if (restoreFocus) {
      switchButtonRef.current?.focus();
    }
  }, []);

  useEffect(() => {
    if (!isSwitcherOpen) {
      return;
    }

    const pendingTarget = pendingFocusTargetRef.current;
    if (pendingTarget !== null) {
      pendingFocusTargetRef.current = null;
      if (pendingTarget.kind === "radar") {
        radarOptionRefs.current[pendingTarget.index]?.focus();
      } else if (pendingTarget.kind === "source") {
        optionRefs.current[pendingTarget.index]?.focus();
      } else {
        addButtonRef.current?.focus();
      }
    }

    const handleKeyDown = (event: globalThis.KeyboardEvent): void => {
      if (event.key === "Escape") {
        event.preventDefault();
        closeSwitcher(true);
      }
    };

    const handleOutsideEvent = (event: Event): void => {
      const target = event.target;
      if (
        target instanceof Node &&
        switcherRef.current !== null &&
        !switcherRef.current.contains(target)
      ) {
        closeSwitcher(false);
      }
    };

    document.addEventListener("keydown", handleKeyDown);
    document.addEventListener("mousedown", handleOutsideEvent);
    document.addEventListener("click", handleOutsideEvent);
    document.addEventListener("focusin", handleOutsideEvent);

    return () => {
      document.removeEventListener("keydown", handleKeyDown);
      document.removeEventListener("mousedown", handleOutsideEvent);
      document.removeEventListener("click", handleOutsideEvent);
      document.removeEventListener("focusin", handleOutsideEvent);
    };
  }, [isSwitcherOpen, closeSwitcher]);

  const handleMobileSelect = useCallback(
    (sourceId: string): void => {
      onSelectSource(sourceId);
      closeSwitcher(true);
    },
    [onSelectSource, closeSwitcher],
  );

  const handleMobileSelectRadar = useCallback(
    (radarId: string): void => {
      onSelectRadar?.(radarId);
      closeSwitcher(true);
    },
    [onSelectRadar, closeSwitcher],
  );

  const handleMobileStartCreate = useCallback((): void => {
    onStartCreate?.();
    closeSwitcher(true);
  }, [onStartCreate, closeSwitcher]);

  const handleMobileCreateRadar = useCallback((): void => {
    onOpenCreateRadar?.();
    closeSwitcher(true);
  }, [onOpenCreateRadar, closeSwitcher]);

  const handleMobileOpenAlerts = useCallback((): void => {
    setIsSwitcherOpen(false);
    onOpenAlerts?.();
  }, [onOpenAlerts]);

  const handleMobileOpenActions = useCallback((): void => {
    setIsSwitcherOpen(false);
    onOpenActions?.();
  }, [onOpenActions]);

  const handleRadarListboxKeyDown = useCallback(
    (event: KeyboardEvent<HTMLDivElement>): void => {
      if (
        event.key !== "ArrowDown" &&
        event.key !== "ArrowUp" &&
        event.key !== "Home" &&
        event.key !== "End"
      ) {
        return;
      }

      const buttons = radarOptionRefs.current
        .slice(0, radars.length)
        .filter((node): node is HTMLButtonElement => node !== null);

      if (buttons.length === 0) {
        return;
      }

      event.preventDefault();
      const currentIndex = buttons.findIndex(
        (node) => node === document.activeElement,
      );

      let nextIndex: number;
      switch (event.key) {
        case "ArrowDown":
          nextIndex = currentIndex < 0 ? 0 : (currentIndex + 1) % buttons.length;
          break;
        case "ArrowUp":
          nextIndex =
            currentIndex <= 0 ? buttons.length - 1 : currentIndex - 1;
          break;
        case "Home":
          nextIndex = 0;
          break;
        case "End":
          nextIndex = buttons.length - 1;
          break;
      }

      buttons[nextIndex]?.focus();
    },
    [radars.length],
  );

  const handleSwitchKeyDown = useCallback(
    (event: KeyboardEvent<HTMLButtonElement>): void => {
      if (event.key !== "ArrowDown" && event.key !== "ArrowUp") {
        return;
      }

      const shouldFocusRadar =
        radars.length > 0 &&
        (resolvedView === "radar" || sources.length === 0);

      if (shouldFocusRadar) {
        event.preventDefault();
        const activeIndex = radars.findIndex(
          (radar) => radar.radar_id === selectedRadarId,
        );
        const targetIndex =
          activeIndex >= 0
            ? activeIndex
            : event.key === "ArrowUp"
              ? radars.length - 1
              : 0;
        if (isSwitcherOpen) {
          radarOptionRefs.current[targetIndex]?.focus();
          return;
        }
        pendingFocusTargetRef.current = { kind: "radar", index: targetIndex };
        setIsSwitcherOpen(true);
        return;
      }

      if (sources.length === 0) {
        if (onStartCreate === undefined) {
          return;
        }
        event.preventDefault();
        if (isSwitcherOpen) {
          addButtonRef.current?.focus();
          return;
        }
        pendingFocusTargetRef.current = { kind: "add" };
        setIsSwitcherOpen(true);
        return;
      }

      event.preventDefault();
      const activeIndex = sources.findIndex(
        (source) => source.source_id === selectedSourceId,
      );
      const targetIndex =
        activeIndex >= 0
          ? activeIndex
          : event.key === "ArrowUp"
            ? sources.length - 1
            : 0;
      if (isSwitcherOpen) {
        const optionButton = optionRefs.current[targetIndex];
        if (optionButton !== null && optionButton !== undefined) {
          optionButton.focus();
        }
        return;
      }
      pendingFocusTargetRef.current = { kind: "source", index: targetIndex };
      setIsSwitcherOpen(true);
    },
    [
      isSwitcherOpen,
      radars,
      resolvedView,
      selectedRadarId,
      sources,
      selectedSourceId,
      onStartCreate,
    ],
  );

  const handleListboxKeyDown = useCallback(
    (event: KeyboardEvent<HTMLDivElement>): void => {
      if (
        event.key !== "ArrowDown" &&
        event.key !== "ArrowUp" &&
        event.key !== "Home" &&
        event.key !== "End"
      ) {
        return;
      }

      const buttons = optionRefs.current
        .slice(0, sources.length)
        .filter((node): node is HTMLButtonElement => node !== null);

      if (buttons.length === 0) {
        return;
      }

      event.preventDefault();
      const currentIndex = buttons.findIndex(
        (node) => node === document.activeElement,
      );

      let nextIndex: number;
      switch (event.key) {
        case "ArrowDown":
          nextIndex = currentIndex < 0 ? 0 : (currentIndex + 1) % buttons.length;
          break;
        case "ArrowUp":
          nextIndex =
            currentIndex <= 0 ? buttons.length - 1 : currentIndex - 1;
          break;
        case "Home":
          nextIndex = 0;
          break;
        case "End":
          nextIndex = buttons.length - 1;
          break;
      }

      buttons[nextIndex]?.focus();
    },
    [sources.length],
  );

  return (
    <>
      <a className="skip-link" href="#main-content">
        {tx("İçeriğe geç", "Skip to content")}
      </a>

      <div className="shell">
        <aside className="sidebar" aria-label={tx("Gezinme", "Navigation")}>
          <div className="brand">
            <img
              className="on-light"
              src="/brand/logo-light.svg"
              alt="FarenAI"
              width={103}
              height={26}
            />
            <img
              className="on-dark"
              src="/brand/logo-dark.svg"
              alt="FarenAI"
              width={103}
              height={26}
            />
          </div>

          {onOpenAlerts !== undefined || onOpenActions !== undefined ? (
            <nav
              className="nav nav--primary"
              aria-label={tx("Gelen kutusu", "Inbox")}
            >
              {onOpenAlerts !== undefined ? (
                <button
                  type="button"
                  className={
                    resolvedView === "alerts"
                      ? "nav-item nav-item--primary is-active"
                      : "nav-item nav-item--primary"
                  }
                  aria-current={resolvedView === "alerts" ? "page" : undefined}
                  aria-label={alertsAriaLabel}
                  onClick={onOpenAlerts}
                >
                  <BellIcon />
                  <span>{tx("Uyarılar", "Alerts")}</span>
                  {safeUnreadAlerts > 0 ? (
                    <span className="topbar-alerts-badge num" aria-hidden="true">
                      {formatCount(safeUnreadAlerts, locale)}
                    </span>
                  ) : null}
                </button>
              ) : null}
              {onOpenActions !== undefined ? (
                <button
                  type="button"
                  className={
                    resolvedView === "actions"
                      ? "nav-item nav-item--primary is-active"
                      : "nav-item nav-item--primary"
                  }
                  aria-current={resolvedView === "actions" ? "page" : undefined}
                  aria-label={actionsAriaLabel}
                  data-action="open-actions"
                  onClick={onOpenActions}
                >
                  <PlayIcon />
                  <span>{tx("Onaylar", "Approvals")}</span>
                  {safePendingActions > 0 ? (
                    <span className="topbar-alerts-badge num" aria-hidden="true">
                      {formatCount(safePendingActions, locale)}
                    </span>
                  ) : null}
                </button>
              ) : null}
            </nav>
          ) : null}

          <div className="nav-head">
            <p className="nav-label">{tx("Kaynaklar", "Sources")}</p>
            {onStartCreate !== undefined ? (
              <button
                type="button"
                className={
                  resolvedView === "create-source" ? "nav-add is-active" : "nav-add"
                }
                aria-current={resolvedView === "create-source" ? "page" : undefined}
                aria-label={tx("Kaynak ekle", "Add source")}
                onClick={onStartCreate}
              >
                <PlusIcon />
                <span>{tx("Ekle", "Add")}</span>
              </button>
            ) : null}
          </div>

          <nav className="nav" aria-label={tx("İzlenen kaynaklar", "Watched sources")}>
            {sources.length === 0 ? (
              <p className="nav-empty">
                {tx("Henüz kaynak yok", "No sources yet")}
              </p>
            ) : (
              sources.map((source) => {
                const isSelected =
                  resolvedView === "source" &&
                  source.source_id === selectedSourceId;
                const meta = getSourceSidebarMeta(source, locale);

                return (
                  <button
                    key={source.source_id}
                    type="button"
                    className="nav-item"
                    aria-current={isSelected ? "page" : undefined}
                    onClick={() => onSelectSource(source.source_id)}
                  >
                    <span className={meta.tone}>
                      {renderStatusIcon(meta.iconKind)}
                      {meta.tone === "ok" ? (
                        <span className="sr-only">{getHealthLabelTr("healthy", locale)}</span>
                      ) : null}
                    </span>
                    <span className="nav-item-text">
                      <span className="nm">{source.name}</span>
                      <span
                        className={
                          meta.tone === "attention"
                            ? "mt mt--attention num"
                            : "mt num"
                        }
                      >
                        {meta.sublabel}
                      </span>
                    </span>
                  </button>
                );
              })
            )}
          </nav>

          {showRadarsSection ? (
            <div className="sidebar-section sidebar-section--radars">
              <div className="nav-head">
                <p className="nav-label">{tx("Gruplar", "Groups")}</p>
                {onOpenCreateRadar !== undefined ? (
                  <button
                    type="button"
                    className={
                      resolvedView === "create-radar" ? "nav-add is-active" : "nav-add"
                    }
                    aria-current={resolvedView === "create-radar" ? "page" : undefined}
                    aria-label={tx("Grup ekle", "Add group")}
                    onClick={onOpenCreateRadar}
                  >
                    <PlusIcon />
                    <span>{tx("Ekle", "Add")}</span>
                  </button>
                ) : null}
              </div>

              <nav
                className="nav nav--radars"
                aria-label={tx("Gruplar", "Groups")}
              >
                {radars.length === 0 ? (
                  <p className="nav-empty">
                    {tx("Henüz grup yok", "No groups yet")}
                  </p>
                ) : (
                  radars.map((radar) => {
                    const isSelected =
                      resolvedView === "radar" &&
                      radar.radar_id === selectedRadarId;
                    const isPaused = radar.status === "paused" || !radar.enabled;
                    const hasUnread = radar.unread_alert_count > 0;
                    const sublabel = formatRadarSublabel(radar, locale);

                    return (
                      <button
                        key={radar.radar_id}
                        type="button"
                        className="nav-item nav-item--radar"
                        aria-current={isSelected ? "page" : undefined}
                        onClick={() => onSelectRadar?.(radar.radar_id)}
                      >
                        <span
                          className={
                            isPaused ? "idle" : hasUnread ? "attention" : "info"
                          }
                        >
                          <RadarIcon />
                        </span>
                        <span className="nav-item-text">
                          <span className="nm-row">
                            <span className="nm">{radar.name}</span>
                            {hasUnread ? (
                              <span
                                className="radar-unread-dot"
                                aria-hidden="true"
                              />
                            ) : null}
                          </span>
                          <span
                            className={
                              hasUnread && !isPaused
                                ? "mt mt--attention num"
                                : "mt num"
                            }
                          >
                            {sublabel}
                          </span>
                        </span>
                      </button>
                    );
                  })
                )}
              </nav>
            </div>
          ) : null}

          <div className="sidebar-foot">
            {onOpenSettings !== undefined ? (
              <button
                type="button"
                className={
                  resolvedView === "settings"
                    ? "nav-item nav-item--foot is-active"
                    : "nav-item nav-item--foot"
                }
                aria-current={resolvedView === "settings" ? "page" : undefined}
                data-action="open-settings"
                onClick={onOpenSettings}
              >
                <SlidersIcon />
                <span>{tx("Ayarlar", "Settings")}</span>
              </button>
            ) : null}
          </div>
        </aside>

        <div className="main">
          <div className="mbar">
            <span className="mbar-brand">
              <img
                className="sym on-light"
                src="/brand/symbol-light.svg"
                alt="FarenAI"
                width={33}
                height={24}
              />
              <img
                className="sym on-dark"
                src="/brand/symbol-dark.svg"
                alt="FarenAI"
                width={33}
                height={24}
              />
            </span>

            <div className="mbar-switcher" ref={switcherRef}>
              <button
                ref={switchButtonRef}
                type="button"
                className="switch"
                aria-haspopup="listbox"
                aria-expanded={isSwitcherOpen}
                aria-controls={
                  isSwitcherOpen
                    ? radars.length > 0
                      ? `${radarsListboxId} ${listboxId}`
                      : listboxId
                    : undefined
                }
                onClick={() => setIsSwitcherOpen((open) => !open)}
                onKeyDown={handleSwitchKeyDown}
              >
                <span>{mobileSwitchLabel}</span>
                <ChevronDownIcon />
              </button>

              {isSwitcherOpen ? (
                <div className="mbar-menu">
                  {radars.length > 0 ? (
                    <>
                      <p id={radarsLabelId} className="mbar-section-label">
                        {tx("Gruplar", "Groups")}
                      </p>
                      <div
                        id={radarsListboxId}
                        role="listbox"
                        aria-labelledby={radarsLabelId}
                        className="mbar-listbox"
                        onKeyDown={handleRadarListboxKeyDown}
                      >
                        {radars.map((radar, index) => {
                          const isSelected =
                            resolvedView === "radar" &&
                            radar.radar_id === selectedRadarId;
                          const isPaused =
                            radar.status === "paused" || !radar.enabled;
                          const hasUnread = radar.unread_alert_count > 0;

                          return (
                            <button
                              key={radar.radar_id}
                              ref={(node) => {
                                radarOptionRefs.current[index] = node;
                              }}
                              type="button"
                              role="option"
                              aria-selected={isSelected}
                              className="mbar-option"
                              onClick={() =>
                                handleMobileSelectRadar(radar.radar_id)
                              }
                            >
                              <span
                                className={
                                  isPaused
                                    ? "idle"
                                    : hasUnread
                                      ? "attention"
                                      : "info"
                                }
                              >
                                <RadarIcon />
                              </span>
                              <span className="mbar-option-text">
                                <span className="nm-row">
                                  <span className="nm">{radar.name}</span>
                                  {hasUnread ? (
                                    <span
                                      className="radar-unread-dot"
                                      aria-hidden="true"
                                    />
                                  ) : null}
                                </span>
                                <span
                                  className={
                                    hasUnread && !isPaused
                                      ? "mt mt--attention num"
                                      : "mt num"
                                  }
                                >
                                  {formatRadarSublabel(radar, locale)}
                                </span>
                              </span>
                            </button>
                          );
                        })}
                      </div>
                      <p className="mbar-section-label mbar-section-label--sources">
                        {tx("Kaynaklar", "Sources")}
                      </p>
                    </>
                  ) : null}

                  {sources.length === 0 ? (
                    <div
                      id={listboxId}
                      role="region"
                      aria-label={tx("İzlenen kaynaklar", "Watched sources")}
                    >
                      <p className="mbar-menu-empty">
                        {tx("Henüz kaynak yok", "No sources yet")}
                      </p>
                    </div>
                  ) : (
                    <div
                      id={listboxId}
                      role="listbox"
                      aria-label={tx("İzlenen kaynaklar", "Watched sources")}
                      className="mbar-listbox"
                      onKeyDown={handleListboxKeyDown}
                    >
                      {sources.map((source, index) => {
                        const isSelected =
                          resolvedView === "source" &&
                          source.source_id === selectedSourceId;
                        const meta = getSourceSidebarMeta(source, locale);

                        return (
                          <button
                            key={source.source_id}
                            ref={(node) => {
                              optionRefs.current[index] = node;
                            }}
                            type="button"
                            role="option"
                            aria-selected={isSelected}
                            className="mbar-option"
                            onClick={() => handleMobileSelect(source.source_id)}
                          >
                            <span className={meta.tone}>
                              {renderStatusIcon(meta.iconKind)}
                            </span>
                            <span className="mbar-option-text">
                              <span className="nm">{source.name}</span>
                              <span
                                className={
                                  meta.tone === "attention"
                                    ? "mt mt--attention num"
                                    : "mt num"
                                }
                              >
                                {meta.sublabel}
                              </span>
                            </span>
                          </button>
                        );
                      })}
                    </div>
                  )}

                  {onOpenCreateRadar !== undefined ||
                  onStartCreate !== undefined ||
                  onOpenActions !== undefined ||
                  onOpenSettings !== undefined ? (
                    <div className="mbar-add-wrap">
                      {onOpenCreateRadar !== undefined ? (
                        <button
                          type="button"
                          className={
                            resolvedView === "create-radar"
                              ? "mbar-add is-active"
                              : "mbar-add"
                          }
                          aria-current={
                            resolvedView === "create-radar" ? "page" : undefined
                          }
                          onClick={handleMobileCreateRadar}
                        >
                          <PlusIcon />
                          <span>{tx("Grup ekle", "Add group")}</span>
                        </button>
                      ) : null}

                      {onStartCreate !== undefined ? (
                        <button
                          ref={addButtonRef}
                          type="button"
                          className={
                            resolvedView === "create-source"
                              ? "mbar-add is-active"
                              : "mbar-add"
                          }
                          aria-current={
                            resolvedView === "create-source"
                              ? "page"
                              : undefined
                          }
                          onClick={handleMobileStartCreate}
                        >
                          <PlusIcon />
                          <span>{tx("Kaynak ekle", "Add source")}</span>
                        </button>
                      ) : null}

                      {onOpenActions !== undefined ? (
                        <button
                          type="button"
                          className={
                            resolvedView === "actions"
                              ? "mbar-add is-active"
                              : "mbar-add"
                          }
                          aria-current={
                            resolvedView === "actions" ? "page" : undefined
                          }
                          data-mobile-actions-menu="true"
                          onClick={() => {
                            onOpenActions();
                            closeSwitcher(true);
                          }}
                        >
                          <PlayIcon />
                          <span>
                            {safePendingActions > 0
                              ? `${tx("Onaylar", "Approvals")} (${formatCount(safePendingActions, locale)})`
                              : tx("Onaylar", "Approvals")}
                          </span>
                        </button>
                      ) : null}

                      {onOpenSettings !== undefined ? (
                        <button
                          type="button"
                          className={
                            resolvedView === "settings"
                              ? "mbar-add is-active"
                              : "mbar-add"
                          }
                          aria-current={
                            resolvedView === "settings" ? "page" : undefined
                          }
                          data-mobile-settings="true"
                          onClick={() => {
                            onOpenSettings();
                            closeSwitcher(true);
                          }}
                        >
                          <SlidersIcon />
                          <span>{tx("Ayarlar", "Settings")}</span>
                        </button>
                      ) : null}
                    </div>
                  ) : null}
                </div>
              ) : null}
            </div>

            {onOpenActions !== undefined ? (
              <button
                type="button"
                className={
                  resolvedView === "actions"
                    ? "mbar-alerts mbar-actions is-active"
                    : "mbar-alerts mbar-actions"
                }
                aria-current={resolvedView === "actions" ? "page" : undefined}
                aria-label={actionsAriaLabel}
                data-mobile-actions="true"
                onClick={handleMobileOpenActions}
              >
                <PlayIcon />
                {safePendingActions > 0 ? (
                  <span className="topbar-alerts-badge num" aria-hidden="true">
                    {formatCount(safePendingActions, locale)}
                  </span>
                ) : null}
              </button>
            ) : null}

            {onOpenAlerts !== undefined ? (
              <button
                type="button"
                className={
                  resolvedView === "alerts"
                    ? "mbar-alerts is-active"
                    : "mbar-alerts"
                }
                aria-current={resolvedView === "alerts" ? "page" : undefined}
                aria-label={alertsAriaLabel}
                onClick={handleMobileOpenAlerts}
              >
                <BellIcon />
                {safeUnreadAlerts > 0 ? (
                  <span className="topbar-alerts-badge num" aria-hidden="true">
                    {formatCount(safeUnreadAlerts, locale)}
                  </span>
                ) : null}
              </button>
            ) : null}

            <span
              className={connectionClassName}
              role="status"
              aria-label={connectionLabel}
              data-status={sseStatus}
            >
              {renderConnectionGlyph(sseStatus)}
            </span>
          </div>

          <header className="topbar">
            <div className="crumb">
              {resolvedView === "alerts" ? (
                <b>{tx("Uyarılar", "Alerts")}</b>
              ) : resolvedView === "actions" ? (
                <b>{tx("Onaylar", "Approvals")}</b>
              ) : resolvedView === "settings" ? (
                <b>{tx("Ayarlar", "Settings")}</b>
              ) : resolvedView === "create-radar" ? (
                <>
                  <span>{tx("Gruplar", "Groups")}</span>
                  <span aria-hidden="true">/</span>
                  <b>{tx("Yeni grup ekle", "Add new group")}</b>
                </>
              ) : resolvedView === "radar" ? (
                <>
                  <span>{tx("Gruplar", "Groups")}</span>
                  {activeRadar !== null ? (
                    <>
                      <span aria-hidden="true">/</span>
                      <b>{activeRadar.name}</b>
                    </>
                  ) : null}
                </>
              ) : (
                <>
                  <span>{tx("Kaynaklar", "Sources")}</span>
                  {resolvedView === "create-source" ? (
                    <>
                      <span aria-hidden="true">/</span>
                      <b>{tx("Yeni kaynak ekle", "Add new source")}</b>
                    </>
                  ) : activeSource !== null ? (
                    <>
                      <span aria-hidden="true">/</span>
                      <b>{activeSource.name}</b>
                    </>
                  ) : null}
                </>
              )}
            </div>

            <span className="spacer" aria-hidden="true" />

            <span
              className={connectionClassName}
              role="status"
              aria-live="polite"
              data-status={sseStatus}
            >
              {renderConnectionGlyph(sseStatus)}
              <span>{connectionLabel}</span>
            </span>
          </header>

          <main id="main-content" className="content" tabIndex={-1}>
            <div
              className="sr-only"
              role="status"
              aria-live="polite"
              aria-atomic="true"
              data-live-region="sse"
            >
              {liveAnnouncement && liveAnnouncement.trim().length > 0
                ? liveAnnouncement
                : sseTransitionText}
            </div>
            {children}
          </main>
        </div>
      </div>
    </>
  );
}
