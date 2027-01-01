import { useRef, useState, type ReactNode } from "react";

import type { components } from "../api/generated";
import type { ConnectionStatus } from "../api/sseClient";
import { useBackToClose } from "../hooks/useBackToClose";
import { useScrolledPast } from "../hooks/useScrolledPast";
import { useDialogFocus } from "../hooks/useDialogFocus";
import { useLocale } from "../i18n";
import { foldForSearch, formatCount } from "../lib/format";
import { getConnectionStatusLabelTr } from "../lib/recordView";
import {
  ArrowLeftIcon,
  BellIcon,
  MenuIcon,
  PlayIcon,
  PlusIcon,
  RadarIcon,
  SearchIcon,
  SlidersIcon,
  SunIcon,
  WifiOffIcon,
  XIcon,
} from "./Icons";
import { SourceList } from "./NavTree";

type SourceSummaryDTO = components["schemas"]["SourceSummaryDTO"];

export type PhoneTab = "today" | "sources" | "alerts" | "actions";

export interface PhoneTopBarProps {
  readonly sseStatus: ConnectionStatus;
  /** Given on a page that lies below another one: its button leads back, not to the menu. */
  readonly onBack?: () => void;
  readonly onOpenMenu: (withSearch: boolean) => void;
  /** Takes the place of the page's own title once that has scrolled away. */
  readonly title: string;
  /** How far the page's own title can be scrolled before it is gone. */
  readonly titleDepth: number;
}

/** Round buttons above the page: the menu or the way back on the left, search on the right. */
export function PhoneTopBar({
  sseStatus,
  onBack,
  onOpenMenu,
  title,
  titleDepth,
}: PhoneTopBarProps) {
  const { locale, tx } = useLocale();
  const connection = getConnectionStatusLabelTr(sseStatus, locale);
  const isTitleShown = useScrolledPast(titleDepth);
  return (
    <div className="mbar" data-scrolled={isTitleShown ? "true" : undefined}>
      {onBack !== undefined ? (
        <button type="button" className="round-button" aria-label={tx("Geri", "Back")} onClick={onBack}>
          <ArrowLeftIcon />
        </button>
      ) : (
        <button
          type="button"
          className="round-button"
          aria-label={tx("Menü", "Menu")}
          onClick={() => onOpenMenu(false)}
        >
          <MenuIcon />
        </button>
      )}
      {isTitleShown && sseStatus !== "disconnected" ? (
        <span className="mbar-title" aria-hidden="true">
          {title}
        </span>
      ) : null}
      {/* A working connection needs no sign; screen readers still hear it. */}
      <span
        className={sseStatus === "disconnected" ? "mbar-offline" : "sr-only"}
        role="status"
        aria-label={connection}
        data-status={sseStatus}
      >
        {sseStatus === "disconnected" ? (
          <>
            <WifiOffIcon />
            <span>{connection}</span>
          </>
        ) : null}
      </span>
      <button
        type="button"
        className="round-button"
        aria-label={tx("Kaynak ara", "Search sources")}
        onClick={() => onOpenMenu(true)}
      >
        <SearchIcon />
      </button>
    </div>
  );
}

export interface PhoneTabsProps {
  readonly current: PhoneTab | null;
  /** The page shown is the tab's own page and not one below it. */
  readonly isAtTop: boolean;
  readonly unreadAlertCount: number;
  readonly pendingActionCount: number;
  readonly onOpenToday?: () => void;
  readonly onOpenSources?: () => void;
  readonly onOpenAlerts?: () => void;
  readonly onOpenActions?: () => void;
}

/** The four places of the app, always within reach of the thumb. */
export function PhoneTabs({
  current,
  isAtTop,
  unreadAlertCount,
  pendingActionCount,
  onOpenToday,
  onOpenSources,
  onOpenAlerts,
  onOpenActions,
}: PhoneTabsProps) {
  const { locale, tx } = useLocale();
  const count = (value: number): string => formatCount(value, locale);
  const tabs: ReadonlyArray<{
    readonly key: PhoneTab;
    readonly label: string;
    readonly spoken?: string;
    readonly icon: ReactNode;
    readonly badge?: number;
    readonly onOpen?: () => void;
  }> = [
    { key: "today", label: tx("Bugün", "Today"), icon: <SunIcon />, onOpen: onOpenToday },
    { key: "sources", label: tx("Kaynaklar", "Sources"), icon: <RadarIcon />, onOpen: onOpenSources },
    {
      key: "alerts",
      label: tx("Uyarılar", "Alerts"),
      spoken: tx(
        `Uyarılar, ${count(unreadAlertCount)} okunmamış`,
        `Alerts, ${count(unreadAlertCount)} unread`,
      ),
      icon: <BellIcon />,
      badge: unreadAlertCount,
      onOpen: onOpenAlerts,
    },
    {
      key: "actions",
      label: tx("Onaylar", "Approvals"),
      spoken: tx(
        `Onaylar, ${count(pendingActionCount)} bekliyor`,
        `Approvals, ${count(pendingActionCount)} waiting`,
      ),
      icon: <PlayIcon />,
      badge: pendingActionCount,
      onOpen: onOpenActions,
    },
  ];

  return (
    <nav className="phone-tabs" aria-label={tx("Bölümler", "Sections")}>
      {tabs.map((tab) =>
        tab.onOpen === undefined ? null : (
          <button
            key={tab.key}
            type="button"
            className="phone-tab"
            data-phone-tab={tab.key}
            aria-current={tab.key === current ? "page" : undefined}
            aria-label={(tab.badge ?? 0) > 0 ? tab.spoken : undefined}
            onClick={() => {
              if (tab.key === current && isAtTop) {
                window.scrollTo({ top: 0, behavior: "smooth" });
              } else {
                tab.onOpen?.();
              }
            }}
          >
            <span className="phone-tab-icon">
              {tab.icon}
              {(tab.badge ?? 0) > 0 ? (
                <span className="phone-tab-badge num" aria-hidden="true">
                  {count(tab.badge ?? 0)}
                </span>
              ) : null}
            </span>
            <span>{tab.label}</span>
          </button>
        ),
      )}
    </nav>
  );
}

export interface PhoneMenuProps {
  readonly startsWithSearch: boolean;
  readonly sources: readonly SourceSummaryDTO[];
  readonly currentSourceId: string | null;
  readonly onSelectSource: (sourceId: string) => void;
  readonly onStartCreate?: () => void;
  readonly onOpenSettings?: () => void;
  readonly onClose: () => void;
  /** The same groups and sources as in the desktop sidebar. */
  readonly children: ReactNode;
}

/** The desktop sidebar's list as a sheet from the left; the tabs below cover the rest. */
export function PhoneMenu({
  startsWithSearch,
  sources,
  currentSourceId,
  onSelectSource,
  onStartCreate,
  onOpenSettings,
  onClose,
  children,
}: PhoneMenuProps) {
  const { tx } = useLocale();
  const rootRef = useRef<HTMLDivElement>(null);
  const [search, setSearch] = useState("");
  useDialogFocus(rootRef, onClose);
  useBackToClose(true, onClose);
  const wanted = foldForSearch(search);
  const found =
    wanted === "" ? null : sources.filter((source) => foldForSearch(source.name).includes(wanted));

  return (
    <div
      className="phone-scrim"
      onPointerDown={(event) => event.target === event.currentTarget && onClose()}
    >
      <div
        ref={rootRef}
        className="phone-menu"
        role="dialog"
        aria-modal="true"
        aria-label={tx("Menü", "Menu")}
      >
        <div className="phone-menu-head">
          <img className="on-light" src="/brand/logo-light.svg" alt="FarenAI" width={103} height={26} />
          <img className="on-dark" src="/brand/logo-dark.svg" alt="FarenAI" width={103} height={26} />
          <button
            type="button"
            className="icon-button"
            aria-label={tx("Menüyü kapat", "Close menu")}
            data-autofocus={startsWithSearch ? undefined : ""}
            onClick={onClose}
          >
            <XIcon />
          </button>
        </div>
        <div className="phone-menu-list">
          {found === null ? (
            children
          ) : (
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
          )}
        </div>
        <div className="phone-menu-foot">
          {onOpenSettings !== undefined ? (
            <button
              type="button"
              className="round-button"
              aria-label={tx("Ayarlar", "Settings")}
              data-mobile-settings="true"
              onClick={onOpenSettings}
            >
              <SlidersIcon />
            </button>
          ) : null}
          <label className="phone-search">
            <SearchIcon />
            <input
              name="phone-source-search"
              type="search"
              autoComplete="off"
              aria-label={tx("Kaynak ara", "Search sources")}
              placeholder={tx("Kaynak ara", "Search sources")}
              value={search}
              data-autofocus={startsWithSearch ? "" : undefined}
              onChange={(event) => setSearch(event.target.value)}
            />
          </label>
          {onStartCreate !== undefined ? (
            <button
              type="button"
              className="round-button round-button--primary"
              aria-label={tx("Kaynak ekle", "Add source")}
              onClick={onStartCreate}
            >
              <PlusIcon />
            </button>
          ) : null}
        </div>
      </div>
    </div>
  );
}
