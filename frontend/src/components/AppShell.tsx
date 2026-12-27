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
import { useLocale } from "../i18n";
import { foldForSearch, formatCount } from "../lib/format";
import { getConnectionStatusLabelTr } from "../lib/recordView";
import {
  BellIcon,
  ChevronDownIcon,
  ClockIcon,
  PanelCloseIcon,
  PanelOpenIcon,
  PlayIcon,
  PlusIcon,
  SearchIcon,
  SlidersIcon,
  SunIcon,
  WifiOffIcon,
} from "./Icons";
import { GroupTree, SourceList, getUngroupedSources } from "./NavTree";

type SourceSummaryDTO = components["schemas"]["SourceSummaryDTO"];
type RadarSummaryDTO = components["schemas"]["RadarSummaryDTO"];

export type AppShellView =
  | "today"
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
  /** The page is a radar with a panel over it and takes the whole room. */
  readonly isMap?: boolean;
  readonly radars?: readonly RadarSummaryDTO[];
  readonly selectedRadarId?: string | null;
  readonly onSelectRadar?: (radarId: string) => void;
  readonly onOpenCreateRadar?: () => void;
  readonly unreadAlertCount?: number;
  readonly onOpenToday?: () => void;
  readonly onOpenAlerts?: () => void;
  readonly pendingActionCount?: number;
  readonly onOpenActions?: () => void;
  readonly onOpenSettings?: () => void;
  readonly liveAnnouncement?: string | null;
  readonly children: ReactNode;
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

const SIDEBAR_KEY = "faren.sidebar";
const GROUPS_KEY = "faren.groups.closed";

function readChoice(key: string): string | null {
  try {
    return window.localStorage.getItem(key);
  } catch {
    return null;
  }
}

function storeChoice(key: string, value: string | null): void {
  try {
    if (value === null) {
      window.localStorage.removeItem(key);
    } else {
      window.localStorage.setItem(key, value);
    }
  } catch {
    // The choice still holds until the page is closed.
  }
}

function readClosedGroups(): ReadonlySet<string> {
  return new Set((readChoice(GROUPS_KEY) ?? "").split(",").filter(Boolean));
}

/** Rows of the open menu in reading order; the add buttons below are reached with Tab. */
function getMenuRows(menu: HTMLElement | null): readonly HTMLButtonElement[] {
  return menu === null
    ? []
    : Array.from(menu.querySelectorAll<HTMLButtonElement>("button[data-nav-row]"));
}

export function AppShell({
  sources,
  selectedSourceId,
  onSelectSource,
  sseStatus,
  isCreatingSource = false,
  onStartCreate,
  activeView,
  isMap = false,
  radars = [],
  selectedRadarId = null,
  onSelectRadar,
  onOpenCreateRadar,
  unreadAlertCount = 0,
  onOpenToday,
  onOpenAlerts,
  pendingActionCount = 0,
  onOpenActions,
  onOpenSettings,
  liveAnnouncement = null,
  children,
}: AppShellProps) {
  const { locale, tx } = useLocale();
  const [isSwitcherOpen, setIsSwitcherOpen] = useState(false);
  const menuId = useId();

  const switcherRef = useRef<HTMLDivElement | null>(null);
  const switchButtonRef = useRef<HTMLButtonElement | null>(null);
  const addButtonRef = useRef<HTMLButtonElement | null>(null);
  const menuRef = useRef<HTMLDivElement | null>(null);
  /** Set while the menu is being opened with an arrow key: which end takes the focus. */
  const pendingFocusRef = useRef<"first" | "last" | null>(null);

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

  const currentSourceId = resolvedView === "source" ? selectedSourceId : null;
  const currentRadarId = resolvedView === "radar" ? selectedRadarId : null;
  const ungroupedSources = getUngroupedSources(sources, radars);
  const homeRadarId =
    currentRadarId ?? (resolvedView === "source" ? (activeSource?.radar_id ?? null) : null);
  const [closedRadarIds, setClosedRadarIds] = useState<ReadonlySet<string>>(readClosedGroups);
  const [isSidebarOpen, setIsSidebarOpen] = useState(() => readChoice(SIDEBAR_KEY) !== "closed");
  const [search, setSearch] = useState<string | null>(null);
  const sidebarButtonRef = useRef<HTMLButtonElement | null>(null);

  const toggleSidebar = (): void => {
    const next = !isSidebarOpen;
    setIsSidebarOpen(next);
    storeChoice(SIDEBAR_KEY, next ? null : "closed");
    // The pressed button is gone with its pane; the other one takes the focus.
    requestAnimationFrame(() => sidebarButtonRef.current?.focus());
  };

  const foldRadar = useCallback((radarId: string, isClosed: boolean): void => {
    setClosedRadarIds((current) => {
      if (current.has(radarId) === isClosed) {
        return current;
      }
      const next = new Set(current);
      if (isClosed) {
        next.add(radarId);
      } else {
        next.delete(radarId);
      }
      storeChoice(GROUPS_KEY, next.size > 0 ? [...next].join(",") : null);
      return next;
    });
  }, []);

  // The group of the page being looked at opens by itself; any other choice is the user's.
  useEffect(() => {
    if (homeRadarId !== null) {
      foldRadar(homeRadarId, false);
    }
  }, [homeRadarId, foldRadar]);

  const toggleRadar = (radarId: string): void => foldRadar(radarId, !closedRadarIds.has(radarId));

  const handleSelectRadar = useCallback(
    (radarId: string): void => {
      foldRadar(radarId, false);
      onSelectRadar?.(radarId);
    },
    [onSelectRadar, foldRadar],
  );

  const mobileSwitchLabel = (() => {
    switch (resolvedView) {
      case "today":
        return tx("Bugün", "Today");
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
    pendingFocusRef.current = null;
    setIsSwitcherOpen(false);
    if (restoreFocus) {
      switchButtonRef.current?.focus();
    }
  }, []);

  /** The current page's row, else the first or last one; without rows, the add button. */
  const focusMenuRow = useCallback((end: "first" | "last"): void => {
    const rows = getMenuRows(menuRef.current);
    const row =
      rows.find((node) => node.getAttribute("aria-current") === "page") ??
      rows.at(end === "first" ? 0 : -1);
    (row ?? addButtonRef.current)?.focus();
  }, []);

  useEffect(() => {
    if (!isSwitcherOpen) {
      return;
    }

    const pendingEnd = pendingFocusRef.current;
    if (pendingEnd !== null) {
      pendingFocusRef.current = null;
      focusMenuRow(pendingEnd);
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
  }, [isSwitcherOpen, closeSwitcher, focusMenuRow]);

  const handleMobileSelect = useCallback(
    (sourceId: string): void => {
      onSelectSource(sourceId);
      closeSwitcher(true);
    },
    [onSelectSource, closeSwitcher],
  );

  const handleMobileSelectRadar = useCallback(
    (radarId: string): void => {
      handleSelectRadar(radarId);
      closeSwitcher(true);
    },
    [handleSelectRadar, closeSwitcher],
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

  const handleMenuKeyDown = useCallback((event: KeyboardEvent<HTMLDivElement>): void => {
    const rows = getMenuRows(menuRef.current);
    const index = rows.findIndex((node) => node === document.activeElement);
    let next: number;
    switch (event.key) {
      case "ArrowDown":
        next = (index + 1) % rows.length;
        break;
      case "ArrowUp":
        next = index <= 0 ? rows.length - 1 : index - 1;
        break;
      case "Home":
        next = 0;
        break;
      case "End":
        next = rows.length - 1;
        break;
      default:
        return;
    }
    if (rows.length > 0) {
      event.preventDefault();
      rows[next]?.focus();
    }
  }, []);

  const handleSwitchKeyDown = useCallback(
    (event: KeyboardEvent<HTMLButtonElement>): void => {
      if (event.key !== "ArrowDown" && event.key !== "ArrowUp") {
        return;
      }
      if (sources.length === 0 && radars.length === 0 && onStartCreate === undefined) {
        return;
      }
      event.preventDefault();
      const end = event.key === "ArrowUp" ? "last" : "first";
      if (isSwitcherOpen) {
        focusMenuRow(end);
        return;
      }
      pendingFocusRef.current = end;
      setIsSwitcherOpen(true);
    },
    [isSwitcherOpen, radars.length, sources.length, onStartCreate, focusMenuRow],
  );

  const sourcesLabel =
    radars.length > 0 && ungroupedSources.length > 0
      ? tx("Grupsuz", "Ungrouped")
      : tx("Kaynaklar", "Sources");
  const showSourcesSection = sources.length === 0 || ungroupedSources.length > 0;

  const renderSourceList = (onSelect: (sourceId: string) => void): ReactNode => (
    <nav className="nav" aria-label={tx("İzlenen kaynaklar", "Watched sources")}>
      {sources.length === 0 ? (
        <p className="nav-empty">{tx("Henüz kaynak yok", "No sources yet")}</p>
      ) : (
        <SourceList
          sources={ungroupedSources}
          currentSourceId={currentSourceId}
          onSelectSource={onSelect}
        />
      )}
    </nav>
  );

  const renderGroupTree = (
    onSelectGroup: (radarId: string) => void,
    onSelect: (sourceId: string) => void,
  ): ReactNode => (
    <nav className="nav nav--radars" aria-label={tx("Gruplar", "Groups")}>
      {radars.length === 0 ? (
        <p className="nav-empty">{tx("Henüz grup yok", "No groups yet")}</p>
      ) : (
        <GroupTree
          radars={radars}
          sources={sources}
          currentRadarId={currentRadarId}
          currentSourceId={currentSourceId}
          closedRadarIds={closedRadarIds}
          onToggleRadar={toggleRadar}
          onSelectRadar={onSelectGroup}
          onSelectSource={onSelect}
        />
      )}
    </nav>
  );

  const sourcesSection = showSourcesSection ? (
    <div className="sidebar-section">
      <div className="nav-head">
        <p className="nav-label">{sourcesLabel}</p>
      </div>
      {renderSourceList(onSelectSource)}
    </div>
  ) : null;

  const wanted = foldForSearch(search ?? "");
  const found =
    wanted === ""
      ? null
      : sources.filter((source) => foldForSearch(source.name).includes(wanted));

  const groupsSection = showRadarsSection ? (
    <div className="sidebar-section sidebar-section--radars">
      <div className="nav-head">
        <p className="nav-label">{tx("Gruplar", "Groups")}</p>
        {onOpenCreateRadar !== undefined ? (
          <button
            type="button"
            className={resolvedView === "create-radar" ? "nav-add is-active" : "nav-add"}
            aria-current={resolvedView === "create-radar" ? "page" : undefined}
            aria-label={tx("Grup ekle", "Add group")}
            onClick={onOpenCreateRadar}
          >
            <PlusIcon />
            <span>{tx("Ekle", "Add")}</span>
          </button>
        ) : null}
      </div>
      {renderGroupTree(handleSelectRadar, onSelectSource)}
    </div>
  ) : null;

  return (
    <>
      <a className="skip-link" href="#main-content">
        {tx("İçeriğe geç", "Skip to content")}
      </a>

      <div
        className={isMap ? "shell shell--map" : "shell"}
        data-sidebar={isSidebarOpen ? "open" : "closed"}
      >
        <aside className="sidebar" hidden={!isSidebarOpen} aria-label={tx("Gezinme", "Navigation")}>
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
            <span className="spacer" aria-hidden="true" />
            {sources.length > 0 ? (
              <button
                type="button"
                className="icon-button"
                aria-label={tx("Kaynak ara", "Search sources")}
                title={tx("Kaynak ara", "Search sources")}
                aria-expanded={search !== null}
                onClick={() => setSearch(search === null ? "" : null)}
              >
                <SearchIcon />
              </button>
            ) : null}
            <button
              ref={isSidebarOpen ? sidebarButtonRef : undefined}
              type="button"
              className="icon-button"
              aria-label={tx("Menüyü kapat", "Hide menu")}
              title={tx("Menüyü kapat", "Hide menu")}
              onClick={toggleSidebar}
            >
              <PanelCloseIcon size={18} />
            </button>
          </div>
          {search !== null ? (
            <input
              autoFocus
              type="search"
              className="sidebar-search"
              aria-label={tx("Kaynak ara", "Search sources")}
              placeholder={tx("Kaynak ara", "Search sources")}
              value={search}
              onChange={(event) => setSearch(event.target.value)}
              onKeyDown={(event) => {
                if (event.key === "Escape") {
                  setSearch(null);
                }
              }}
            />
          ) : null}

          {onStartCreate !== undefined ? (
            <button
              type="button"
              className={
                resolvedView === "create-source"
                  ? "nav-item nav-item--primary nav-new is-active"
                  : "nav-item nav-item--primary nav-new"
              }
              aria-current={resolvedView === "create-source" ? "page" : undefined}
              onClick={onStartCreate}
            >
              <PlusIcon />
              <span>{tx("Kaynak ekle", "Add source")}</span>
            </button>
          ) : null}

          {onOpenToday !== undefined ||
          onOpenAlerts !== undefined ||
          onOpenActions !== undefined ? (
            <nav
              className="nav nav--primary"
              aria-label={tx("Gelen kutusu", "Inbox")}
            >
              {onOpenToday !== undefined ? (
                <button
                  type="button"
                  className={
                    resolvedView === "today"
                      ? "nav-item nav-item--primary is-active"
                      : "nav-item nav-item--primary"
                  }
                  aria-current={resolvedView === "today" ? "page" : undefined}
                  onClick={onOpenToday}
                >
                  <SunIcon />
                  <span>{tx("Bugün", "Today")}</span>
                </button>
              ) : null}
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

          {/* Groups lead once there are any; until then the sources do. */}
          {found !== null ? (
            <nav className="nav nav--found" aria-label={tx("Bulunan kaynaklar", "Sources found")}>
              <SourceList
                sources={found}
                currentSourceId={currentSourceId}
                onSelectSource={onSelectSource}
              />
              {found.length === 0 ? (
                <p className="nav-empty">{tx("Eşleşen kaynak yok", "No matching source")}</p>
              ) : null}
            </nav>
          ) : (
            <>
              {radars.length > 0 ? groupsSection : sourcesSection}
              {radars.length > 0 ? sourcesSection : groupsSection}
            </>
          )}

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
                aria-expanded={isSwitcherOpen}
                aria-controls={isSwitcherOpen ? menuId : undefined}
                onClick={() => setIsSwitcherOpen((open) => !open)}
                onKeyDown={handleSwitchKeyDown}
              >
                <span>{mobileSwitchLabel}</span>
                <ChevronDownIcon />
              </button>

              {isSwitcherOpen ? (
                <div ref={menuRef} id={menuId} className="mbar-menu" onKeyDown={handleMenuKeyDown}>
                  {onStartCreate !== undefined || onOpenSettings !== undefined ? (
                    <div className="mbar-add-wrap mbar-add-wrap--top">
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
                  {onOpenToday !== undefined ? (
                    <button
                      type="button"
                      className="nav-item nav-item--primary"
                      data-nav-row="today"
                      aria-current={resolvedView === "today" ? "page" : undefined}
                      onClick={() => {
                        onOpenToday();
                        closeSwitcher(true);
                      }}
                    >
                      <SunIcon />
                      <span>{tx("Bugün", "Today")}</span>
                    </button>
                  ) : null}
                  {radars.length > 0 ? (
                    <>
                      <p className="mbar-section-label">{tx("Gruplar", "Groups")}</p>
                      {renderGroupTree(handleMobileSelectRadar, handleMobileSelect)}
                    </>
                  ) : null}
                  {radars.length > 0 && showSourcesSection ? (
                    <p className="mbar-section-label mbar-section-label--sources">{sourcesLabel}</p>
                  ) : null}
                  {showSourcesSection ? renderSourceList(handleMobileSelect) : null}

                  {onOpenCreateRadar !== undefined || onOpenActions !== undefined ? (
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
            {isSidebarOpen ? null : (
              <button
                ref={sidebarButtonRef}
                type="button"
                className="icon-button"
                aria-label={tx("Menüyü aç", "Show menu")}
                title={tx("Menüyü aç", "Show menu")}
                onClick={toggleSidebar}
              >
                <PanelOpenIcon size={18} />
              </button>
            )}
            <div className="crumb">
              {resolvedView === "today" ? (
                <b>{tx("Bugün", "Today")}</b>
              ) : resolvedView === "alerts" ? (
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
