import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from "react";

import type { components } from "../api/generated";
import type { ConnectionStatus } from "../api/sseClient";
import { useLocale } from "../i18n";
import { foldForSearch, formatCount } from "../lib/format";
import { getConnectionStatusLabelTr } from "../lib/recordView";
import {
  BellIcon,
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
import { PhoneMenu, PhoneTabs, PhoneTopBar, type PhoneTab } from "./PhoneNav";
import { GroupTree, SourceList, getUngroupedSources } from "./NavTree";

type SourceSummaryDTO = components["schemas"]["SourceSummaryDTO"];
type RadarSummaryDTO = components["schemas"]["RadarSummaryDTO"];

export type AppShellView =
  | "today"
  | "sources"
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
  /** The list of all sources: a page of its own on a phone, the sidebar elsewhere. */
  readonly onOpenSources?: () => void;
  /** Leads from a source, a group or a form to the page before it. */
  readonly onBack?: () => void;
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
  onOpenSources,
  onBack,
  onOpenAlerts,
  pendingActionCount = 0,
  onOpenActions,
  onOpenSettings,
  liveAnnouncement = null,
  children,
}: AppShellProps) {
  const { locale, tx } = useLocale();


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

  const [menu, setMenu] = useState<{ readonly withSearch: boolean } | null>(null);
  const closeMenu = useCallback((): void => setMenu(null), []);
  const leaveMenu = (go: () => void): void => {
    setMenu(null);
    go();
  };
  const phoneTab = ((): PhoneTab | null => {
    switch (resolvedView) {
      case "today":
      case "alerts":
      case "actions":
        return resolvedView;
      case "settings":
        return null;
      default:
        return "sources";
    }
  })();
  const phoneTitle = ((): string => {
    switch (resolvedView) {
      case "today":
        return tx("Bugün", "Today");
      case "alerts":
        return tx("Uyarılar", "Alerts");
      case "actions":
        return tx("Onaylar", "Approvals");
      case "settings":
        return tx("Ayarlar", "Settings");
      case "create-source":
        return tx("Yeni kaynak ekle", "Add new source");
      case "create-radar":
        return tx("Yeni grup ekle", "Add new group");
      case "radar":
        return activeRadar?.name ?? tx("Gruplar", "Groups");
      case "source":
        return activeSource?.name ?? tx("Kaynaklar", "Sources");
      case "sources":
        return tx("Kaynaklar", "Sources");
    }
  })();
  /** A single source, a group or a form lies below the list of sources. */
  const isBelowTab =
    onBack !== undefined &&
    (["source", "radar", "create-source", "create-radar"] as const).some(
      (view) => view === resolvedView,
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
              name="sidebar-source-search"
              type="search"
              autoComplete="off"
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
          <PhoneTopBar
            sseStatus={sseStatus}
            onBack={isBelowTab ? onBack : undefined}
            onOpenMenu={(withSearch) => setMenu({ withSearch })}
            title={phoneTitle}
            titleDepth={isMap ? 300 : 70}
          />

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
              ) : resolvedView === "sources" ? (
                <b>{tx("Kaynaklar", "Sources")}</b>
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

          <PhoneTabs
            current={phoneTab}
            isAtTop={phoneTab === resolvedView}
            unreadAlertCount={safeUnreadAlerts}
            pendingActionCount={safePendingActions}
            onOpenToday={onOpenToday}
            onOpenSources={onOpenSources}
            onOpenAlerts={onOpenAlerts}
            onOpenActions={onOpenActions}
          />
        </div>
      </div>

      {menu !== null ? (
        <PhoneMenu
          startsWithSearch={menu.withSearch}
          sources={sources}
          currentSourceId={currentSourceId}
          onSelectSource={(sourceId) => leaveMenu(() => onSelectSource(sourceId))}
          onStartCreate={
            onStartCreate !== undefined ? () => leaveMenu(onStartCreate) : undefined
          }
          onOpenSettings={
            onOpenSettings !== undefined ? () => leaveMenu(onOpenSettings) : undefined
          }
          onClose={closeMenu}
        >
          {radars.length > 0
            ? renderGroupTree(
                (radarId) => leaveMenu(() => handleSelectRadar(radarId)),
                (sourceId) => leaveMenu(() => onSelectSource(sourceId)),
              )
            : null}
          {showSourcesSection ? (
            <>
              {radars.length > 0 ? <p className="nav-label">{sourcesLabel}</p> : null}
              {renderSourceList((sourceId) => leaveMenu(() => onSelectSource(sourceId)))}
            </>
          ) : null}
        </PhoneMenu>
      ) : null}
    </>
  );
}
