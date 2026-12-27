import { useEffect, useId, useRef, useState, type ReactNode } from "react";

import type {
  AlertDTO,
  AlertSeverity,
  RadarSummaryDTO,
} from "../api/sourcesClient";
import type { AlertsFilterUpdate } from "../hooks/useRadarsAndAlerts";
import { type Locale, useLocale } from "../i18n";
import { formatCount, formatTimestampTr } from "../lib/format";
import {
  formatAlertSeverity,
  isSafeHttpUrl,
  localizeProbationBadge,
} from "../lib/recordView";
import {
  AlertOctagonIcon,
  AlertTriangleIcon,
  BellIcon,
  CheckCircleIcon,
  ExternalLinkIcon,
  FlagIcon,
  RadarIcon,
  ShieldCheckIcon,
} from "./Icons";

export interface AlertsPanelProps {
  readonly alerts: readonly AlertDTO[];
  readonly unreadCount: number;
  readonly radars: readonly RadarSummaryDTO[];
  readonly unreadOnly: boolean;
  readonly radarFilter: string | null;
  readonly nextCursor?: string | null;
  readonly isLoading?: boolean;
  readonly loadingMore?: boolean;
  readonly isMutating?: boolean;
  readonly error?: string | null;
  readonly sourceNamesById?: Readonly<Record<string, string>>;
  readonly onFilterChange: (filter: AlertsFilterUpdate) => void;
  readonly onMarkRead: (alertId: string) => void | Promise<unknown>;
  readonly onMarkAllRead: (radarId?: string | null) => void | Promise<unknown>;
  readonly onLoadMore?: () => void | Promise<unknown>;
  readonly onOpenSource?: (sourceId: string) => void;
  readonly onOpenRadar?: (radarId: string) => void;
  readonly onClose?: () => void;
  readonly now?: Date;
}

function invokeCallbackSafely(result: void | Promise<unknown>): void {
  if (result !== undefined && typeof result.then === "function") {
    void result.catch(() => undefined);
  }
}

function sanitizeText(value: string | null | undefined): string | null {
  if (typeof value !== "string") {
    return null;
  }
  const normalized = value.replace(/\s+/g, " ").trim();
  return normalized.length > 0 ? normalized : null;
}

function renderSeverityBadge(
  severity: AlertSeverity,
  locale: Locale,
): ReactNode {
  const label = formatAlertSeverity(severity, locale);

  switch (severity) {
    case "high":
      return (
        <span className="priority-badge priority-badge--high">
          <AlertOctagonIcon />
          <span>{label}</span>
        </span>
      );
    case "medium":
      return (
        <span className="priority-badge priority-badge--medium">
          <AlertTriangleIcon />
          <span>{label}</span>
        </span>
      );
    case "low":
      return (
        <span className="priority-badge priority-badge--low">
          <FlagIcon />
          <span>{label}</span>
        </span>
      );
  }
}

/** "30 yeni, 30 kaldırıldı" in brackets after a title that already says so adds nothing. */
function repeatsTitle(title: string, body: string): boolean {
  const counts = /^[^.]*\(([^)]+)\)\.?$/.exec(body.trim())?.[1];
  return counts !== undefined && title.includes(counts);
}

export function AlertsPanel({
  alerts,
  unreadCount,
  radars,
  unreadOnly,
  radarFilter,
  nextCursor = null,
  isLoading = false,
  loadingMore = false,
  isMutating = false,
  error = null,
  sourceNamesById,
  onFilterChange,
  onMarkRead,
  onMarkAllRead,
  onLoadMore,
  onOpenSource,
  onOpenRadar,
  onClose,
  now,
}: AlertsPanelProps) {
  const { locale, isEn, tx } = useLocale();
  const headingId = useId();
  /** One alert at a time shows its whole text, its links and what can be done with it. */
  const [openId, setOpenId] = useState<string | null>(null);
  const radarSelectId = useId();

  const mountedRef = useRef(true);
  const inFlightAlertIdsRef = useRef<Set<string>>(new Set());
  const markingAllRef = useRef(false);
  const [pendingAlertIds, setPendingAlertIds] = useState<ReadonlySet<string>>(
    () => new Set(),
  );
  const [isMarkingAll, setIsMarkingAll] = useState(false);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const radarNameById = new Map<string, string>();
  for (const radar of radars) {
    radarNameById.set(radar.radar_id, radar.name);
  }

  const normalizedError = sanitizeText(error);
  const safeUnreadCount = Math.max(0, unreadCount);
  const hasMore =
    nextCursor !== null &&
    nextCursor !== undefined &&
    nextCursor.trim().length > 0 &&
    onLoadMore !== undefined;

  const handleMarkRead = (alertId: string): void => {
    if (
      inFlightAlertIdsRef.current.has(alertId) ||
      markingAllRef.current ||
      (isMutating && inFlightAlertIdsRef.current.size === 0)
    ) {
      return;
    }

    inFlightAlertIdsRef.current.add(alertId);
    let result: void | Promise<unknown>;
    try {
      result = onMarkRead(alertId);
    } catch {
      inFlightAlertIdsRef.current.delete(alertId);
      return;
    }

    if (result === undefined || typeof result.then !== "function") {
      inFlightAlertIdsRef.current.delete(alertId);
      return;
    }

    setPendingAlertIds(new Set(inFlightAlertIdsRef.current));

    void Promise.resolve(result)
      .catch(() => undefined)
      .finally(() => {
        inFlightAlertIdsRef.current.delete(alertId);
        if (mountedRef.current) {
          setPendingAlertIds(new Set(inFlightAlertIdsRef.current));
        }
      });
  };

  const handleMarkAllRead = (): void => {
    if (
      safeUnreadCount === 0 ||
      isLoading ||
      isMutating ||
      markingAllRef.current ||
      inFlightAlertIdsRef.current.size > 0
    ) {
      return;
    }

    markingAllRef.current = true;
    let result: void | Promise<unknown>;
    try {
      result = onMarkAllRead(radarFilter);
    } catch {
      markingAllRef.current = false;
      return;
    }

    if (result === undefined || typeof result.then !== "function") {
      markingAllRef.current = false;
      return;
    }

    setIsMarkingAll(true);

    void Promise.resolve(result)
      .catch(() => undefined)
      .finally(() => {
        markingAllRef.current = false;
        if (mountedRef.current) {
          setIsMarkingAll(false);
        }
      });
  };

  return (
    <section className="alerts-panel" aria-labelledby={headingId}>
      <header className="page-head alerts-head">
        <div className="grow">
          <div className="alerts-title-row">
            <h1 id={headingId}>{tx("Uyarılar", "Alerts")}</h1>
            <span
              className={
                safeUnreadCount > 0
                  ? "alerts-unread-pill alerts-unread-pill--active num"
                  : "alerts-unread-pill num"
              }
              data-unread-count={safeUnreadCount}
            >
              {tx(
                `${formatCount(safeUnreadCount, locale)} okunmamış`,
                `${formatCount(safeUnreadCount, locale)} unread`,
              )}
            </span>
          </div>
        </div>

        <div className="alerts-head-actions">
          <button
            type="button"
            className="btn quiet alerts-read-all"
            disabled={
              safeUnreadCount === 0 ||
              isMutating ||
              isMarkingAll ||
              pendingAlertIds.size > 0 ||
              isLoading
            }
            aria-busy={isMarkingAll}
            onClick={handleMarkAllRead}
          >
            <CheckCircleIcon />
            <span>{tx("Tümünü okundu yap", "Mark all as read")}</span>
          </button>

          {onClose !== undefined ? (
            <button type="button" className="btn quiet" onClick={onClose}>
              {tx("Kapat", "Close")}
            </button>
          ) : null}
        </div>
      </header>

      <div className="alerts-toolbar">
        <div className="seg" role="group" aria-label={tx("Uyarı durumu filtresi", "Alert status filter")}>
          <button
            type="button"
            className={!unreadOnly ? "seg-btn is-active" : "seg-btn"}
            aria-pressed={!unreadOnly}
            onClick={() => onFilterChange({ unreadOnly: false })}
          >
            {tx("Tümü", "All")}
          </button>
          <button
            type="button"
            className={unreadOnly ? "seg-btn is-active" : "seg-btn"}
            aria-pressed={unreadOnly}
            onClick={() => onFilterChange({ unreadOnly: true })}
          >
            {tx("Okunmamış", "Unread")}
          </button>
        </div>

        {radars.length > 0 ? (
        <div className="alerts-radar-filter">
          <label className="alerts-filter-label" htmlFor={radarSelectId}>
            {tx("Grup filtresi", "Group filter")}
          </label>
          <select
            id={radarSelectId}
            name="alerts-radar-filter"
            className="alerts-select"
            value={radarFilter ?? ""}
            onChange={(event) => {
              const nextValue = event.target.value.trim();
              onFilterChange({
                radarId: nextValue.length > 0 ? nextValue : null,
              });
            }}
          >
            <option value="">{tx("Tüm gruplar", "All groups")}</option>
            {radars.map((radar) => (
              <option key={radar.radar_id} value={radar.radar_id}>
                {radar.name}
              </option>
            ))}
          </select>
        </div>
        ) : null}
      </div>

      {normalizedError !== null ? (
        <div
          className="state-banner state-banner--danger"
          role="alert"
          data-banner="alerts-error"
        >
          <AlertOctagonIcon />
          <div className="state-banner-body">
            <p>{normalizedError}</p>
          </div>
        </div>
      ) : null}

      {isLoading && alerts.length === 0 ? (
        <p className="alerts-loading" role="status" aria-live="polite">
          {tx("Uyarılar yükleniyor…", "Loading alerts…")}
        </p>
      ) : alerts.length === 0 ? (
        <div
          className="empty-state alerts-empty"
          data-empty={unreadOnly ? "alerts-unread" : "alerts-all"}
        >
          <span className="empty-state-icon">
            <BellIcon />
          </span>
          <p className="empty-state-body">
            {isEn ? (
              unreadOnly ? (
                hasMore ? (
                  <>
                    <strong>No unread alerts left on this page;</strong> you
                    can load more.
                  </>
                ) : (
                  <>
                    <strong>No unread alerts left.</strong> You have reviewed
                    every recent change alert.
                  </>
                )
              ) : (
                <>
                  <strong>No alerts yet.</strong> When a confirmed change is
                  spotted on a monitored source, it shows up here.
                </>
              )
            ) : unreadOnly ? (
              hasMore ? (
                <>
                  <strong>Bu sayfada okunmamış uyarı kalmadı;</strong> daha
                  fazla yükleyebilirsiniz.
                </>
              ) : (
                <>
                  <strong>Okunmamış uyarı kalmadı.</strong> Tüm güncel
                  değişiklik uyarılarını incelediniz.
                </>
              )
            ) : (
              <>
                <strong>Henüz uyarı yok.</strong> İzlenen kaynaklarda
                doğrulanmış bir değişiklik yakalandığında burada görünür.
              </>
            )}
          </p>
        </div>
      ) : (
        <ul className="alerts-list" aria-label={tx("Uyarı listesi", "Alert list")}>
          {alerts.map((alert) => {
            const isUnread =
              alert.read_at === null || alert.read_at === undefined;
            const probationBadge = localizeProbationBadge(
              sanitizeText(alert.probation_badge),
              locale,
            );
            const radarName =
              alert.radar_id !== null && alert.radar_id !== undefined
                ? (radarNameById.get(alert.radar_id) ?? null)
                : null;
            const sourceName =
              alert.source_id !== null &&
              alert.source_id !== undefined &&
              sourceNamesById !== undefined
                ? (sourceNamesById[alert.source_id] ?? null)
                : null;
            const safeLinks = alert.links.filter((link) =>
              isSafeHttpUrl(link.url),
            );

            return (
              <li
                key={alert.alert_id}
                data-open={openId === alert.alert_id ? "true" : undefined}
                className={
                  isUnread
                    ? "alert-card alert-card--unread"
                    : "alert-card alert-card--read"
                }
                data-alert-id={alert.alert_id}
                data-unread={isUnread ? "true" : "false"}
                data-severity={alert.severity}
              >
                <div className="alert-card-head">
                  <div className="alert-card-meta">
                    {isUnread ? (
                      <span className="alert-unread-indicator">
                        <span
                          className="alert-unread-dot"
                          aria-hidden="true"
                        />
                        <span className="sr-only">{tx("Yeni", "New")}</span>
                      </span>
                    ) : null}

                    {renderSeverityBadge(alert.severity, locale)}

                    {radarName !== null ? (
                      <span className="alert-scope-chip">
                        <RadarIcon />
                        <span>{radarName}</span>
                      </span>
                    ) : null}

                    {sourceName !== null ? (
                      <span className="alert-scope-chip">{sourceName}</span>
                    ) : null}

                    {probationBadge !== null ? (
                      <span
                        className="brief-probation num"
                        data-probation-badge="true"
                      >
                        <ShieldCheckIcon />
                        <span>{probationBadge}</span>
                      </span>
                    ) : null}
                  </div>

                  <time className="alert-time num" dateTime={alert.created_at}>
                    {formatTimestampTr(alert.created_at, now, locale)}
                  </time>
                </div>

                <h2 className="alert-title">
                  <button
                    type="button"
                    className="row-opener"
                    aria-expanded={openId === alert.alert_id}
                    onClick={() =>
                      setOpenId((current) => (current === alert.alert_id ? null : alert.alert_id))
                    }
                  >
                    {alert.title}
                  </button>
                </h2>
                {repeatsTitle(alert.title, alert.body) ? null : (
                  <p className="alert-body">{alert.body}</p>
                )}

                {openId === alert.alert_id && safeLinks.length > 0 ? (
                  <div className="alert-links">
                    {(() => {
                      const labelCounts = new Map<string, number>();
                      for (const link of safeLinks) {
                        const baseLabel =
                          link.label.trim().length > 0
                            ? link.label.trim()
                            : link.record_key;
                        const norm = baseLabel.toLocaleLowerCase(
                          locale === "en" ? "en-US" : "tr-TR",
                        );
                        labelCounts.set(norm, (labelCounts.get(norm) ?? 0) + 1);
                      }
                      return safeLinks.map((link, linkIndex) => {
                        const baseLabel =
                          link.label.trim().length > 0
                            ? link.label.trim()
                            : link.record_key;
                        const norm = baseLabel.toLocaleLowerCase(
                          locale === "en" ? "en-US" : "tr-TR",
                        );
                        const linkSourceName =
                          sourceNamesById !== undefined
                            ? (sourceNamesById[link.source_id] ?? null)
                            : null;
                        const linkLabel =
                          (labelCounts.get(norm) ?? 0) > 1 &&
                          linkSourceName !== null &&
                          linkSourceName.trim().length > 0
                            ? `${baseLabel} — ${linkSourceName.trim()}`
                            : baseLabel;
                        return (
                          <a
                            key={`${link.source_id}:${link.record_key}:${linkIndex}`}
                            className="alert-link-chip"
                            href={link.url}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            <span>{linkLabel}</span>
                            <ExternalLinkIcon />
                          </a>
                        );
                      });
                    })()}
                  </div>
                ) : null}

                <div className="alert-actions" hidden={openId !== alert.alert_id}>
                  {alert.source_id !== null &&
                  alert.source_id !== undefined &&
                  onOpenSource !== undefined ? (
                    <button
                      type="button"
                      className="btn quiet"
                      onClick={() => onOpenSource(alert.source_id as string)}
                    >
                      {tx("Kaynağı aç", "Open source")}
                    </button>
                  ) : alert.radar_id !== null &&
                    alert.radar_id !== undefined &&
                    onOpenRadar !== undefined ? (
                    <button
                      type="button"
                      className="btn quiet"
                      onClick={() => onOpenRadar(alert.radar_id as string)}
                    >
                      {tx("Grubu aç", "Open group")}
                    </button>
                  ) : null}

                  {isUnread ? (
                    (() => {
                      const isAlertBusy = pendingAlertIds.has(alert.alert_id);
                      return (
                        <button
                          type="button"
                          className="btn quiet alert-read-btn"
                          disabled={
                            isAlertBusy ||
                            isMarkingAll ||
                            (isMutating && pendingAlertIds.size === 0)
                          }
                          aria-busy={isAlertBusy}
                          onClick={() => handleMarkRead(alert.alert_id)}
                        >
                          {tx("Okundu", "Mark as read")}
                        </button>
                      );
                    })()
                  ) : null}
                </div>
              </li>
            );
          })}
        </ul>
      )}

      {hasMore ? (
        <div className="alerts-footer">
          <div className="load-more">
            <button
              type="button"
              className="btn quiet"
              disabled={loadingMore}
              aria-busy={loadingMore}
              onClick={() => invokeCallbackSafely(onLoadMore())}
            >
              {loadingMore
                ? tx("Yükleniyor…", "Loading…")
                : tx("Daha fazla yükle", "Load more")}
            </button>
          </div>
        </div>
      ) : null}
    </section>
  );
}
