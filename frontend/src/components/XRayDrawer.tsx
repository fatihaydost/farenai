import {
  useCallback,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type KeyboardEvent,
  type RefObject,
} from "react";

import { fetchSecrets, type SecretMetadataDTO } from "../api/settingsClient";
import { ApiError, type SourceDetailDTO } from "../api/sourcesClient";
import {
  fetchSourceSnapshots,
  fetchSourceSpecs,
  fetchSourceXRay,
  type RunEventDTO,
  type SnapshotBundleSummaryDTO,
  type SourceSpecVersionSummaryDTO,
  type SourceXRayResponse,
} from "../api/xrayClient";
import { useLocale, type Locale } from "../i18n";
import { formatCount, formatTimestampTr } from "../lib/format";
import { formatXRayErrorMessage, getHealthLabelTr } from "../lib/recordView";
import {
  ActivityIcon,
  AlertOctagonIcon,
  AlertTriangleIcon,
  CheckCircleIcon,
  ClockIcon,
  RefreshIcon,
  ShieldCheckIcon,
  XIcon,
} from "./Icons";
import { SnapshotInspector } from "./SnapshotInspector";
import { SpecHistoryPanel } from "./SpecHistoryPanel";

type XRayTab = "timeline" | "specs" | "snapshots";

export interface XRayDrawerProps {
  readonly isOpen: boolean;
  /** Part of the page's right pane instead of a drawer over it. */
  readonly isInline?: boolean;
  readonly sourceId: string;
  readonly detail: SourceDetailDTO;
  readonly lastSseEventId?: string | null;
  readonly returnFocusRef?: RefObject<HTMLButtonElement | null>;
  readonly onClose: () => void;
  readonly onSourceMutated: () => void;
  readonly now?: Date;
}

const FOCUSABLE_SELECTOR = [
  "a[href]",
  "button:not([disabled])",
  "input:not([disabled])",
  "select:not([disabled])",
  "textarea:not([disabled])",
  '[tabindex]:not([tabindex="-1"])',
].join(",");

/** The steps of a check. Its end tells the outcome, so these are shown only when asked for. */
const STEP_EVENTS: ReadonlySet<string> = new Set([
  "run.started",
  "fetch.completed",
  "extract.completed",
  "diff.computed",
]);

function getEventTypeLabel(eventType: string, locale: Locale): string {
  switch (eventType) {
    case "run.started":
      return locale === "en" ? "Check started" : "Kontrol başladı";
    case "fetch.completed":
      return locale === "en" ? "Page fetched" : "Sayfa alındı";
    case "extract.completed":
      return locale === "en" ? "Records extracted" : "Kayıtlar çıkarıldı";
    case "diff.computed":
      return locale === "en" ? "Diff computed" : "Fark hesaplandı";
    case "health.changed":
      return locale === "en" ? "Health updated" : "Sağlık durumu değişti";
    case "explore.updated":
      return locale === "en" ? "Exploration updated" : "İnceleme güncellendi";
    case "graduation.changed":
      return locale === "en" ? "Verification updated" : "Doğrulama güncellendi";
    case "repair.started":
      return locale === "en" ? "Auto-repair started" : "Otomatik onarım başladı";
    case "repair.completed":
      return locale === "en"
        ? "Auto-repair finished"
        : "Otomatik onarım bitti";
    case "analyst.completed":
      return locale === "en" ? "Summary updated" : "Özet güncellendi";
    case "spec.updated":
      return locale === "en" ? "Extractor spec updated" : "Sürüm güncellendi";
    case "run.finished":
      return locale === "en" ? "Check finished" : "Kontrol tamamlandı";
    default:
      return eventType;
  }
}

function extractEventMetaSummary(
  event: RunEventDTO,
  locale: Locale,
): string | null {
  const payload = event.payload ?? {};
  const parts: string[] = [];

  const status = payload["status"];
  if (typeof status === "string" && status.length > 0) {
    if (status === "ok") {
      parts.push(locale === "en" ? "OK" : "Başarılı");
    } else if (status === "fetch_error") {
      parts.push(locale === "en" ? "Fetch error" : "Erişim hatası");
    } else if (status === "extract_error") {
      parts.push(locale === "en" ? "Extract error" : "Çıkarma hatası");
    } else if (status === "quarantined") {
      parts.push(locale === "en" ? "Held for review" : "Beklemeye alındı");
    } else if (status === "needs_attention") {
      parts.push(locale === "en" ? "Needs attention" : "İlgilenmeniz gerekiyor");
    } else if (status === "sandbox_unavailable") {
      parts.push(locale === "en" ? "Sandbox unavailable" : "Sandbox erişilemiyor");
    } else if (status === "succeeded") {
      parts.push(locale === "en" ? "Succeeded" : "Başarılı");
    } else if (status === "failed") {
      parts.push(locale === "en" ? "Failed" : "Başarısız");
    }
  }

  const recordCount = payload["records_extracted"] ?? payload["record_count"];
  if (typeof recordCount === "number" && Number.isFinite(recordCount)) {
    parts.push(
      locale === "en"
        ? `${formatCount(recordCount, locale)} records`
        : `${formatCount(recordCount, locale)} kayıt`,
    );
  }

  const version =
    payload["to_version"] ??
    payload["spec_version"] ??
    payload["to_spec_version"] ??
    payload["version"];
  if (typeof version === "number" && Number.isFinite(version)) {
    parts.push(`v${version}`);
  }

  const author = payload["author"];
  if (typeof author === "string") {
    if (author === "manual") {
      parts.push(locale === "en" ? "Manual" : "Manuel");
    } else if (author === "rollback") {
      parts.push(locale === "en" ? "Rollback" : "Geri alma");
    } else if (author === "repair") {
      parts.push(locale === "en" ? "Auto-repair" : "Otomatik onarım");
    }
  }

  const newState = payload["new_state"];
  if (typeof newState === "string" && newState.length > 0) {
    if (newState === "scripted") {
      parts.push(locale === "en" ? "No AI ($0)" : "Yapay zekâsız ($0)");
    } else if (newState === "probation") {
      parts.push(locale === "en" ? "Verifying" : "Doğrulama");
    } else if (newState === "healthy") {
      parts.push(locale === "en" ? "Healthy" : "Sağlıklı");
    } else if (newState === "needs_attention") {
      parts.push(locale === "en" ? "Needs attention" : "İlgilenmeniz gerekiyor");
    }
  }

  return parts.length > 0 ? parts.join(" · ") : null;
}

function extractEventTokens(event: RunEventDTO): number | null {
  const raw = event.payload?.["total_tokens"];
  if (typeof raw === "number" && Number.isFinite(raw) && raw > 0) {
    return raw;
  }
  return null;
}

function formatDayShort(dayUtc: string): string {
  // dayUtc is YYYY-MM-DD -> MM-DD
  return dayUtc.length >= 10 ? dayUtc.slice(5, 10) : dayUtc;
}

export function XRayDrawer({
  isOpen,
  isInline = false,
  sourceId,
  detail,
  lastSseEventId = null,
  returnFocusRef,
  onClose,
  onSourceMutated,
  now,
}: XRayDrawerProps) {
  const { locale, tx } = useLocale();
  const localeRef = useRef<Locale>(locale);
  localeRef.current = locale;
  const titleId = useId();
  const drawerRef = useRef<HTMLDivElement | null>(null);
  const closeButtonRef = useRef<HTMLButtonElement | null>(null);
  const tabTimelineRef = useRef<HTMLButtonElement | null>(null);
  const tabSpecsRef = useRef<HTMLButtonElement | null>(null);
  const tabSnapshotsRef = useRef<HTMLButtonElement | null>(null);

  const [activeTab, setActiveTab] = useState<XRayTab>("timeline");
  const bodyRef = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    // Each tab opens at its top instead of the previous tab's scroll offset.
    if (bodyRef.current !== null) {
      bodyRef.current.scrollTop = 0;
    }
  }, [activeTab]);
  const [isEditorDirty, setIsEditorDirty] = useState(false);
  const [confirmDiscardOpen, setConfirmDiscardOpen] = useState(false);

  // Tab 1: X-Ray timeline & usage
  const [xray, setXRay] = useState<SourceXRayResponse | null>(null);
  const [showsSteps, setShowsSteps] = useState(false);
  const [xrayLoading, setXRayLoading] = useState(false);
  const [xrayLoadingMore, setXRayLoadingMore] = useState(false);
  const [xrayError, setXRayError] = useState<string | null>(null);
  const latestEventIdRef = useRef<string | null>(null);

  // Tab 2: Specs & secrets
  const [specs, setSpecs] = useState<readonly SourceSpecVersionSummaryDTO[]>(
    [],
  );
  const [schemaLocked, setSchemaLocked] = useState<boolean>(
    Boolean(detail.schema_locked),
  );
  const [specsLoading, setSpecsLoading] = useState(false);
  const [specsError, setSpecsError] = useState<string | null>(null);
  const [secrets, setSecrets] = useState<readonly SecretMetadataDTO[]>([]);

  // Tab 3: Snapshots
  const [snapshots, setSnapshots] = useState<
    readonly SnapshotBundleSummaryDTO[]
  >([]);
  const [snapshotsLoading, setSnapshotsLoading] = useState(false);
  const [snapshotsError, setSnapshotsError] = useState<string | null>(null);

  const finalizeClose = useCallback((): void => {
    setConfirmDiscardOpen(false);
    setIsEditorDirty(false);
    onClose();
    requestAnimationFrame(() => {
      returnFocusRef?.current?.focus();
    });
  }, [onClose, returnFocusRef]);

  const requestClose = useCallback((): void => {
    if (isEditorDirty) {
      setConfirmDiscardOpen(true);
      return;
    }
    finalizeClose();
  }, [isEditorDirty, finalizeClose]);

  const loadAll = useCallback(
    (signal?: AbortSignal): void => {
      setXRayLoading(true);
      setXRayError(null);
      void fetchSourceXRay(sourceId, { limit: 30, signal })
        .then((res) => {
          if (!signal?.aborted) {
            setXRay(res);
            latestEventIdRef.current = res.events[0]?.event_id ?? null;
            setXRayLoading(false);
          }
        })
        .catch((err: unknown) => {
          if (signal?.aborted) {
            return;
          }
          const status = err instanceof ApiError ? err.status : null;
          const msg = err instanceof ApiError ? err.detail : null;
          setXRayError(formatXRayErrorMessage(status, msg, localeRef.current));
          setXRayLoading(false);
        });

      setSpecsLoading(true);
      setSpecsError(null);
      void fetchSourceSpecs(sourceId, signal)
        .then((res) => {
          if (!signal?.aborted) {
            setSpecs(res.items);
            setSchemaLocked(res.schema_locked);
            setSpecsLoading(false);
          }
        })
        .catch((err: unknown) => {
          if (signal?.aborted) {
            return;
          }
          const status = err instanceof ApiError ? err.status : null;
          const msg = err instanceof ApiError ? err.detail : null;
          setSpecsError(formatXRayErrorMessage(status, msg, localeRef.current));
          setSpecsLoading(false);
        });

      void fetchSecrets(signal)
        .then((res) => {
          if (!signal?.aborted) {
            setSecrets(res.items);
          }
        })
        .catch(() => {
          // Non-fatal: secrets list is optional for read-only inspection.
        });

      setSnapshotsLoading(true);
      setSnapshotsError(null);
      void fetchSourceSnapshots(sourceId, signal)
        .then((res) => {
          if (!signal?.aborted) {
            setSnapshots(res.items);
            setSnapshotsLoading(false);
          }
        })
        .catch((err: unknown) => {
          if (signal?.aborted) {
            return;
          }
          const status = err instanceof ApiError ? err.status : null;
          const msg = err instanceof ApiError ? err.detail : null;
          setSnapshotsError(
            formatXRayErrorMessage(status, msg, localeRef.current),
          );
          setSnapshotsLoading(false);
        });
    },
    [sourceId],
  );

  // Fetch initial data & move focus when drawer opens
  useEffect(() => {
    if (!isOpen) {
      return;
    }
    setConfirmDiscardOpen(false);
    const controller = new AbortController();
    loadAll(controller.signal);
    const focusHandle = requestAnimationFrame(() => {
      if (!isInline) {
        closeButtonRef.current?.focus();
      }
    });
    return () => {
      cancelAnimationFrame(focusHandle);
      controller.abort();
    };
  }, [isOpen, isInline, loadAll]);

  // Incremental live refresh via after_event_id when SSE advances
  useEffect(() => {
    if (!isOpen || lastSseEventId === null || lastSseEventId.length === 0) {
      return;
    }
    const afterId = latestEventIdRef.current;
    const controller = new AbortController();
    void fetchSourceXRay(sourceId, {
      afterEventId: afterId,
      limit: 30,
      signal: controller.signal,
    })
      .then((res) => {
        if (controller.signal.aborted) {
          return;
        }
        setXRay((prev) => {
          if (prev === null || afterId === null) {
            latestEventIdRef.current = res.events[0]?.event_id ?? null;
            return res;
          }
          const existingIds = new Set(prev.events.map((e) => e.event_id));
          const fresh = res.events.filter((e) => !existingIds.has(e.event_id));
          const merged = [...fresh, ...prev.events];
          latestEventIdRef.current = merged[0]?.event_id ?? afterId;
          return {
            ...res,
            events: merged,
            next_cursor: prev.next_cursor,
          };
        });
      })
      .catch(() => {
        // Ignore transient background refresh failures.
      });
    return () => controller.abort();
  }, [isOpen, sourceId, lastSseEventId]);

  // Escape key & focus trap inside dialog
  useEffect(() => {
    if (!isOpen || isInline) {
      return;
    }
    const handleKeyDown = (event: globalThis.KeyboardEvent): void => {
      if (event.key === "Escape") {
        event.preventDefault();
        requestClose();
        return;
      }
      if (event.key !== "Tab") {
        return;
      }
      const container = drawerRef.current;
      if (container === null) {
        return;
      }
      const focusables = Array.from(
        container.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR),
      ).filter((el) => !el.hasAttribute("disabled") && el.tabIndex !== -1);
      if (focusables.length === 0) {
        return;
      }
      const first = focusables[0];
      const last = focusables[focusables.length - 1];
      if (first === undefined || last === undefined) {
        return;
      }
      if (event.shiftKey) {
        if (
          document.activeElement === first ||
          !container.contains(document.activeElement)
        ) {
          event.preventDefault();
          last.focus();
        }
      } else if (
        document.activeElement === last ||
        !container.contains(document.activeElement)
      ) {
        event.preventDefault();
        first.focus();
      }
    };

    document.addEventListener("keydown", handleKeyDown);
    return () => document.removeEventListener("keydown", handleKeyDown);
  }, [isOpen, isInline, requestClose]);

  const handleLoadMoreEvents = (): void => {
    if (xray === null || !xray.next_cursor || xrayLoadingMore) {
      return;
    }
    setXRayLoadingMore(true);
    void fetchSourceXRay(sourceId, { cursor: xray.next_cursor, limit: 30 })
      .then((res) => {
        setXRay((prev) => {
          if (prev === null) {
            return res;
          }
          const seen = new Set(prev.events.map((e) => e.event_id));
          const tail = res.events.filter((e) => !seen.has(e.event_id));
          return {
            ...res,
            events: [...prev.events, ...tail],
          };
        });
        setXRayLoadingMore(false);
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setXRayError(formatXRayErrorMessage(status, msg, locale));
        setXRayLoadingMore(false);
      });
  };

  const handleTabKeyDown = (event: KeyboardEvent<HTMLButtonElement>): void => {
    const order: readonly XRayTab[] = ["timeline", "specs", "snapshots"];
    const refs: Record<XRayTab, RefObject<HTMLButtonElement | null>> = {
      timeline: tabTimelineRef,
      specs: tabSpecsRef,
      snapshots: tabSnapshotsRef,
    };
    const idx = order.indexOf(activeTab);
    let nextTab: XRayTab | null = null;
    if (event.key === "ArrowRight") {
      nextTab = order[(idx + 1) % order.length] ?? null;
    } else if (event.key === "ArrowLeft") {
      nextTab = order[(idx - 1 + order.length) % order.length] ?? null;
    } else if (event.key === "Home") {
      nextTab = "timeline";
    } else if (event.key === "End") {
      nextTab = "snapshots";
    }
    if (nextTab !== null) {
      event.preventDefault();
      setActiveTab(nextTab);
      refs[nextTab].current?.focus();
    }
  };

  const maxDayTokens = useMemo(() => {
    if (xray === null || xray.usage_7d.days.length === 0) {
      return 1;
    }
    return Math.max(1, ...xray.usage_7d.days.map((d) => d.tokens));
  }, [xray]);

  const handleSpecCommitted = useCallback((): void => {
    loadAll();
    onSourceMutated();
  }, [loadAll, onSourceMutated]);

  if (!isOpen) {
    return null;
  }

  const graduationStep =
    (xray?.graduation_state ?? detail.graduation_state) === "scripted"
      ? 2
      : (xray?.graduation_state ?? detail.graduation_state) === "probation"
        ? 1
        : 0;
  const verifiedRuns =
    xray?.probation_verified_runs ?? detail.probation_verified_runs ?? 0;
  const requiredRuns =
    xray?.probation_required_runs ?? detail.probation_required_runs ?? 2;
  const healthState = xray?.health_state ?? detail.health_state;

  return (
    <div
      className={isInline ? "xray-inline" : "xray-backdrop"}
      data-xray-backdrop={isInline ? undefined : "true"}
      onClick={(event) => {
        if (!isInline && event.target === event.currentTarget) {
          requestClose();
        }
      }}
    >
      <div
        ref={drawerRef}
        className="xray-drawer"
        role={isInline ? "group" : "dialog"}
        aria-modal={isInline ? undefined : true}
        aria-labelledby={titleId}
        data-xray-drawer="true"
      >
        <header className="xray-header">
          <div className="xray-header-title">
            <ActivityIcon />
            <div>
              <h2 id={titleId}>{detail.name} · X-Ray</h2>
              <p className="xray-header-sub num">
                {detail.active_spec_version !== null &&
                detail.active_spec_version !== undefined
                  ? `v${detail.active_spec_version} · ${getHealthLabelTr(healthState, locale)}`
                  : getHealthLabelTr(healthState, locale)}
              </p>
            </div>
          </div>

          <button
            ref={closeButtonRef}
            type="button"
            className="btn quiet xray-close-btn"
            aria-label={tx("X-Ray çekmecesini kapat", "Close X-Ray drawer")}
            data-action="close-xray"
            onClick={requestClose}
          >
            <XIcon />
            <span>{tx("Kapat", "Close")}</span>
          </button>
        </header>

        {confirmDiscardOpen ? (
          <div
            className="xray-discard-bar"
            role="alert"
            data-xray-discard-confirm="true"
          >
            <p>
              {tx(
                "Kaydedilmemiş düzenleyici değişiklikleri var. Yine de kapatılsın mı?",
                "You have unsaved editor changes. Close and discard them?",
              )}
            </p>
            <div className="xray-discard-actions">
              <button
                type="button"
                className="btn primary"
                data-confirm-discard="true"
                onClick={finalizeClose}
              >
                {tx("Değişiklikleri sil ve kapat", "Discard & close")}
              </button>
              <button
                type="button"
                className="btn quiet"
                onClick={() => setConfirmDiscardOpen(false)}
              >
                {tx("Düzenlemeye dön", "Keep editing")}
              </button>
            </div>
          </div>
        ) : null}

        <div
          className="xray-tabs"
          role="tablist"
          aria-label={tx("X-Ray sekmeleri", "X-Ray tabs")}
        >
          <button
            ref={tabTimelineRef}
            id="xray-tab-timeline"
            type="button"
            role="tab"
            className="tab"
            aria-selected={activeTab === "timeline"}
            aria-controls="xray-panel-timeline"
            tabIndex={activeTab === "timeline" ? 0 : -1}
            onClick={() => setActiveTab("timeline")}
            onKeyDown={handleTabKeyDown}
          >
            {tx("Geçmiş", "History")}
          </button>

          <button
            ref={tabSpecsRef}
            id="xray-tab-specs"
            type="button"
            role="tab"
            className="tab"
            aria-selected={activeTab === "specs"}
            aria-controls="xray-panel-specs"
            tabIndex={activeTab === "specs" ? 0 : -1}
            onClick={() => setActiveTab("specs")}
            onKeyDown={handleTabKeyDown}
          >
            {tx("Sürümler", "Versions")}
          </button>

          <button
            ref={tabSnapshotsRef}
            id="xray-tab-snapshots"
            type="button"
            role="tab"
            className="tab"
            aria-selected={activeTab === "snapshots"}
            aria-controls="xray-panel-snapshots"
            tabIndex={activeTab === "snapshots" ? 0 : -1}
            onClick={() => setActiveTab("snapshots")}
            onKeyDown={handleTabKeyDown}
          >
            {tx("Sayfalar", "Pages")}
          </button>
        </div>

        <div className="xray-body" ref={bodyRef}>
          <div
            id="xray-panel-timeline"
            role="tabpanel"
            aria-labelledby="xray-tab-timeline"
            tabIndex={activeTab === "timeline" ? 0 : -1}
            hidden={activeTab !== "timeline"}
          >
            {activeTab === "timeline" ? (
              <div className="xray-section-stack" data-xray-panel="timeline">
                {xrayError !== null ? (
                  <div className="state-banner state-banner--danger" role="alert">
                    <AlertOctagonIcon />
                    <div className="state-banner-body">
                      <p>{xrayError}</p>
                    </div>
                  </div>
                ) : null}

                <section
                  className="xray-card"
                  aria-label={tx("Doğrulama ve sağlık", "Verification and health")}
                >
                  <header className="xray-card-head">
                    <h3>{tx("Doğrulama ve sağlık", "Verification & health")}</h3>
                    <button
                      type="button"
                      className="icon-button"
                      aria-label={tx("Yenile", "Refresh")}
                      title={tx("Yenile", "Refresh")}
                      onClick={() => loadAll()}
                      disabled={xrayLoading}
                    >
                      <RefreshIcon className={xrayLoading ? "spin" : undefined} />
                    </button>
                  </header>

                  <ol className="xray-stepper" aria-label={tx("Mezuniyet aşaması", "Graduation stage")}>
                    <li
                      className={
                        graduationStep >= 0
                          ? "xray-step is-done"
                          : "xray-step"
                      }
                    >
                      <CheckCircleIcon />
                      <span>{tx("Keşif", "Exploring")}</span>
                    </li>
                    <li
                      className={
                        graduationStep >= 2
                          ? "xray-step is-done"
                          : graduationStep === 1
                            ? "xray-step is-current"
                            : "xray-step"
                      }
                    >
                      <ShieldCheckIcon />
                      <span className="num">
                        {tx(
                          `Doğrulama ${verifiedRuns}/${requiredRuns}`,
                          `Verification ${verifiedRuns}/${requiredRuns}`,
                        )}
                      </span>
                    </li>
                    <li
                      className={
                        graduationStep >= 2
                          ? "xray-step is-done"
                          : "xray-step"
                      }
                    >
                      <CheckCircleIcon />
                      <span>{tx("Yapay zekâsız ($0)", "No AI ($0)")}</span>
                    </li>
                  </ol>

                  {xray !== null ? (
                    <div className="xray-budget-grid">
                      <div className="xray-budget-item">
                        <div className="xray-budget-row">
                          <span>
                            {tx("Günlük sağlık doğrulaması", "Daily health checks")}
                          </span>
                          <strong className="num">
                            {formatCount(xray.health_canary_calls_today, locale)}/
                            {formatCount(xray.max_daily_health_canary_calls, locale)}
                          </strong>
                        </div>
                        <progress
                          className="xray-meter"
                          max={xray.max_daily_health_canary_calls}
                          value={xray.health_canary_calls_today}
                        />
                      </div>

                      <div className="xray-budget-item">
                        <div className="xray-budget-row">
                          <span>
                            {tx("Günlük otomatik onarım", "Daily auto-repairs")}
                          </span>
                          <strong className="num">
                            {formatCount(xray.repair_attempts_today, locale)}/
                            {formatCount(xray.max_daily_repair_attempts, locale)}
                          </strong>
                        </div>
                        <progress
                          className="xray-meter"
                          max={xray.max_daily_repair_attempts}
                          value={xray.repair_attempts_today}
                        />
                      </div>
                    </div>
                  ) : null}
                </section>

                {xray !== null ? (
                  <section
                    className="xray-card"
                    aria-label={tx("7 günlük token kullanımı", "7-day token usage")}
                  >
                    <header className="xray-card-head">
                      <h3>{tx("7 günlük kullanım", "7-day usage")}</h3>
                      <span className="xray-card-meta num">
                        {formatCount(xray.usage_7d.total_tokens_7d, locale)}{" "}
                        {tx("token", "tokens")}
                      </span>
                    </header>

                    <div className="xray-kpi-row">
                      <div className="xray-kpi">
                        <span className="xray-kpi-label">
                          {tx("$0,00 otomatik kontrol", "$0.00 auto checks")}
                        </span>
                        <strong className="xray-kpi-value num">
                          {formatCount(xray.usage_7d.zero_llm_runs_7d, locale)}
                        </strong>
                      </div>
                      <div className="xray-kpi">
                        <span className="xray-kpi-label">
                          {tx("Model destekli kontrol", "Model-assisted checks")}
                        </span>
                        <strong className="xray-kpi-value num">
                          {formatCount(xray.usage_7d.llm_runs_7d, locale)}
                        </strong>
                      </div>
                      <div className="xray-kpi">
                        <span className="xray-kpi-label">
                          {tx("Toplam çağrı", "Total calls")}
                        </span>
                        <strong className="xray-kpi-value num">
                          {formatCount(xray.usage_7d.total_llm_calls_7d, locale)}
                        </strong>
                      </div>
                    </div>

                    <div className="xray-usage-strip" data-usage-strip="7d">
                      {xray.usage_7d.days.filter((day) => day.tokens > 0).map((day) => (
                        <div key={day.day_utc} className="xray-usage-day">
                          <span className="xray-usage-day-label num">
                            {formatDayShort(day.day_utc)}
                          </span>
                          <progress
                            className="xray-day-progress"
                            max={maxDayTokens}
                            value={day.tokens}
                            aria-label={`${day.day_utc}: ${formatCount(day.tokens, locale)} ${tx("token", "tokens")}`}
                          />
                          <span className="xray-usage-day-val num">
                            {formatCount(day.tokens, locale)}
                          </span>
                        </div>
                      ))}
                    </div>
                  </section>
                ) : null}

                <section
                  className="xray-card"
                  aria-label={tx("Olay zaman çizelgesi", "Event timeline")}
                >
                  <header className="xray-card-head">
                    <h3>{tx("Zaman çizelgesi", "Event timeline")}</h3>
                    <button
                      type="button"
                      className="quiet-more"
                      aria-pressed={showsSteps}
                      onClick={() => setShowsSteps((shown) => !shown)}
                    >
                      {showsSteps
                        ? tx("Adımları gizle", "Hide steps")
                        : tx("Bütün adımlar", "All steps")}
                    </button>
                  </header>

                  {xrayLoading && xray === null ? (
                    <p className="xray-empty">
                      {tx("Zaman çizelgesi yükleniyor…", "Loading timeline…")}
                    </p>
                  ) : xray === null || xray.events.length === 0 ? (
                    <p className="xray-empty">
                      {tx(
                        "Bu kaynak için henüz kaydedilmiş olay yok.",
                        "No persisted events for this source yet.",
                      )}
                    </p>
                  ) : (
                    <>
                      <ul className="xray-timeline-list" data-xray-timeline="true">
                        {(showsSteps
                          ? xray.events
                          : xray.events.filter((event) => !STEP_EVENTS.has(event.event_type))
                        ).map((evt) => {
                          const metaSummary = extractEventMetaSummary(
                            evt,
                            locale,
                          );
                          const tokens = extractEventTokens(evt);
                          return (
                            <li
                              key={evt.event_id}
                              className="xray-timeline-item"
                              data-event-type={evt.event_type}
                            >
                              <span className="xray-timeline-icon">
                                {evt.event_type === "health.changed" ||
                                evt.event_type === "repair.started" ? (
                                  <AlertTriangleIcon />
                                ) : evt.event_type === "run.finished" ||
                                  evt.event_type === "spec.updated" ? (
                                  <CheckCircleIcon />
                                ) : (
                                  <ClockIcon />
                                )}
                              </span>
                              <div className="xray-timeline-body">
                                <div className="xray-timeline-row">
                                  <strong>
                                    {getEventTypeLabel(evt.event_type, locale)}
                                  </strong>
                                  <time
                                    className="xray-time num"
                                    dateTime={evt.created_at}
                                  >
                                    {formatTimestampTr(
                                      evt.created_at,
                                      now,
                                      locale,
                                    )}
                                  </time>
                                </div>
                                {metaSummary !== null || tokens !== null ? (
                                  <div className="xray-timeline-meta">
                                    {metaSummary !== null ? (
                                      <span>{metaSummary}</span>
                                    ) : null}
                                    {tokens !== null ? (
                                      <span className="xray-chip num">
                                        {formatCount(tokens, locale)}{" "}
                                        {tx("token", "tokens")}
                                      </span>
                                    ) : null}
                                  </div>
                                ) : null}
                              </div>
                            </li>
                          );
                        })}
                      </ul>

                      {xray.next_cursor ? (
                        <div className="xray-load-more">
                          <button
                            type="button"
                            className="btn quiet"
                            disabled={xrayLoadingMore}
                            aria-busy={xrayLoadingMore}
                            onClick={handleLoadMoreEvents}
                          >
                            {xrayLoadingMore
                              ? tx("Yükleniyor…", "Loading…")
                              : tx("Daha fazla yükle", "Load more")}
                          </button>
                        </div>
                      ) : null}
                    </>
                  )}
                </section>
              </div>
            ) : null}
          </div>

          <div
            id="xray-panel-specs"
            role="tabpanel"
            aria-labelledby="xray-tab-specs"
            tabIndex={activeTab === "specs" ? 0 : -1}
            hidden={activeTab !== "specs"}
          >
            {activeTab === "specs" ? (
              <SpecHistoryPanel
                sourceId={sourceId}
                detail={detail}
                specs={specs}
                schemaLocked={schemaLocked}
                secrets={secrets}
                isLoading={specsLoading}
                error={specsError}
                onSpecCommitted={handleSpecCommitted}
                onDirtyChange={setIsEditorDirty}
                now={now}
              />
            ) : null}
          </div>

          <div
            id="xray-panel-snapshots"
            role="tabpanel"
            aria-labelledby="xray-tab-snapshots"
            tabIndex={activeTab === "snapshots" ? 0 : -1}
            hidden={activeTab !== "snapshots"}
          >
            {activeTab === "snapshots" ? (
              <SnapshotInspector
                sourceId={sourceId}
                snapshots={snapshots}
                isLoading={snapshotsLoading}
                error={snapshotsError}
                now={now}
              />
            ) : null}
          </div>
        </div>
      </div>
    </div>
  );
}
