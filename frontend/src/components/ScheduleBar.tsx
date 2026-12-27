import { useId, type ReactNode } from "react";

import type {
  RadarSummaryDTO,
  SourceScheduleUpdateRequest,
  SourceSummaryDTO,
} from "../api/sourcesClient";
import {
  formatRelativeSchedule,
  formatScheduleInterval,
} from "../lib/recordView";
import { SCHEDULE_INTERVAL_PRESETS } from "../lib/schedule";
import { type Locale, tx, useLocale } from "../i18n";
import { formatCount } from "../lib/format";
import {
  AlertOctagonIcon,
  AlertTriangleIcon,
  ClockIcon,
  PauseIcon,
} from "./Icons";

export type ScheduleBarSource = Pick<
  SourceSummaryDTO,
  | "source_id"
  | "graduation_state"
  | "health_state"
  | "radar_id"
  | "schedule_enabled"
  | "schedule_interval_s"
  | "next_run_at"
  | "consecutive_fetch_errors"
  | "notify_on_gone"
>;

export interface ScheduleBarProps {
  readonly source: ScheduleBarSource;
  readonly radars: readonly RadarSummaryDTO[];
  readonly busy?: boolean;
  readonly error?: string | null;
  readonly onUpdateSchedule: (
    sourceId: string,
    patch: SourceScheduleUpdateRequest,
  ) => void | Promise<unknown>;
  readonly now?: Date;
}

function invokeCallbackSafely(result: void | Promise<unknown>): void {
  if (result !== undefined && typeof result.then === "function") {
    void result.catch(() => undefined);
  }
}

function buildIntervalOptions(currentInterval: number): readonly number[] {
  if (
    !Number.isSafeInteger(currentInterval) ||
    currentInterval <= 0 ||
    SCHEDULE_INTERVAL_PRESETS.includes(currentInterval)
  ) {
    return SCHEDULE_INTERVAL_PRESETS;
  }

  return [...SCHEDULE_INTERVAL_PRESETS, currentInterval].sort((a, b) => a - b);
}

function renderScheduleStatus(
  source: ScheduleBarSource,
  isParentRadarPaused: boolean,
  locale: Locale,
  now?: Date,
): ReactNode {
  if (source.health_state === "needs_attention") {
    return (
      <span className="schedule-status schedule-status--bad">
        <AlertOctagonIcon />
        <span>
          {source.schedule_enabled && !isParentRadarPaused
            ? tx(
                `İlgilenmeniz gerekiyor · sonraki kontrol: ${formatRelativeSchedule(source.next_run_at, now, locale)}`,
                `Needs attention · next check: ${formatRelativeSchedule(source.next_run_at, now, locale)}`,
                locale,
              )
            : tx("İlgilenmeniz gerekiyor", "Needs attention", locale)}
        </span>
      </span>
    );
  }

  if (!source.schedule_enabled) {
    return (
      <span className="schedule-status schedule-status--muted">
        <ClockIcon />
        <span>{tx("Otomatik kontrol kapalı", "Automatic checks off", locale)}</span>
      </span>
    );
  }

  if (isParentRadarPaused) {
    return (
      <span className="schedule-status schedule-status--muted">
        <PauseIcon />
        <span>{tx("Duraklatıldı", "Paused", locale)}</span>
      </span>
    );
  }

  if (source.graduation_state === "exploring") {
    return (
      <span className="schedule-status schedule-status--muted">
        <ClockIcon />
        <span>{tx("İnceleme bekleniyor", "Waiting for review", locale)}</span>
      </span>
    );
  }

  const relativeText = formatRelativeSchedule(source.next_run_at, now, locale);
  return (
    <span className="schedule-status num">
      <ClockIcon />
      <span>
        {relativeText !== "—"
          ? tx(
              `Sonraki kontrol: ${relativeText}`,
              `Next check: ${relativeText}`,
              locale,
            )
          : tx(
              "Sonraki kontrol planlanıyor",
              "Scheduling next check",
              locale,
            )}
      </span>
    </span>
  );
}

export function ScheduleBar({
  source,
  radars,
  busy = false,
  error = null,
  onUpdateSchedule,
  now,
}: ScheduleBarProps) {
  const { locale, tx: t } = useLocale();
  const enabledInputId = useId();
  const intervalSelectId = useId();
  const notifyGoneInputId = useId();
  const radarSelectId = useId();

  const intervalOptions = buildIntervalOptions(source.schedule_interval_s);
  const parentRadar =
    source.radar_id !== null && source.radar_id !== undefined
      ? (radars.find((item) => item.radar_id === source.radar_id) ?? null)
      : null;
  const hasUnlistedRadar =
    source.radar_id !== null &&
    source.radar_id !== undefined &&
    parentRadar === null;
  const isParentRadarPaused =
    parentRadar !== null &&
    (parentRadar.status === "paused" || !parentRadar.enabled);
  const trimmedError =
    typeof error === "string" && error.trim().length > 0 ? error.trim() : null;

  return (
    <section
      className="schedule-bar"
      aria-label={t("Zamanlama ve grup ayarları", "Schedule and group settings")}
      data-source-id={source.source_id}
    >
      <div className="setting-row">
        <label className="setting-text" htmlFor={enabledInputId}>
          <span className="setting-name">{t("Otomatik kontrol", "Automatic checks")}</span>
          <span className="setting-hint">
            {t(
              "Kapalıyken yalnız “Şimdi kontrol et” dediğinizde bakılır.",
              "When off, the page is read only when you choose “Check now”.",
            )}
          </span>
        </label>
        <input
          id={enabledInputId}
          name="schedule-enabled"
          type="checkbox"
          className="switch-input"
          aria-label={t("Otomatik kontrol", "Automatic checks")}
          checked={source.schedule_enabled}
          disabled={busy}
          onChange={(event) => {
            invokeCallbackSafely(
              onUpdateSchedule(source.source_id, {
                schedule_enabled: event.target.checked,
              }),
            );
          }}
        />
      </div>

      <div className="setting-row">
        <label className="setting-text" htmlFor={intervalSelectId}>
          <span className="setting-name">{t("Kontrol aralığı", "Check interval")}</span>
          <span className="setting-hint">
            {t(
              "Otomatik kontrol açıkken geçerlidir.",
              "Applies while automatic checks are on.",
            )}
          </span>
        </label>
        <select
          id={intervalSelectId}
          name="schedule-interval"
          className="schedule-select"
          aria-label={t("Kontrol aralığı", "Check interval")}
          value={String(source.schedule_interval_s)}
          disabled={busy}
          onChange={(event) => {
            const parsed = Number(event.target.value);
            if (!Number.isSafeInteger(parsed) || parsed <= 0) {
              return;
            }
            invokeCallbackSafely(
              onUpdateSchedule(source.source_id, {
                schedule_interval_s: parsed,
              }),
            );
          }}
        >
          {intervalOptions.map((seconds) => (
            <option key={seconds} value={String(seconds)}>
              {t(
                `Her ${formatScheduleInterval(seconds, locale)}`,
                `Every ${formatScheduleInterval(seconds, locale)}`,
              )}
            </option>
          ))}
        </select>
      </div>

      <div className="setting-row">
        <label className="setting-text" htmlFor={notifyGoneInputId}>
          <span className="setting-name">
            {t("Kaldırılan kayıtları bildir", "Notify when records disappear")}
          </span>
          <span className="setting-hint">
            {t(
              "Bir kayıt sayfadan silindiğinde de uyarı gelir.",
              "You are also alerted when a record leaves the page.",
            )}
          </span>
        </label>
        <input
          id={notifyGoneInputId}
          name="notify-on-gone"
          type="checkbox"
          className="switch-input"
          aria-label={t("Kaldırılan kayıtları bildir", "Notify when records disappear")}
          checked={source.notify_on_gone}
          disabled={busy}
          onChange={(event) => {
            invokeCallbackSafely(
              onUpdateSchedule(source.source_id, {
                notify_on_gone: event.target.checked,
              }),
            );
          }}
        />
      </div>

      <div className="setting-row">
        <label className="setting-text" htmlFor={radarSelectId}>
          <span className="setting-name">{t("Grup", "Group")}</span>
          <span className="setting-hint">
            {t(
              "Aynı konudaki kaynaklar birlikte özetlenir.",
              "Sources on the same topic are summarized together.",
            )}
          </span>
        </label>
        <select
          id={radarSelectId}
          name="source-radar"
          className="schedule-select"
          aria-label="Group"
          value={source.radar_id ?? ""}
          disabled={busy}
          onChange={(event) => {
            const rawValue = event.target.value.trim();
            invokeCallbackSafely(
              onUpdateSchedule(source.source_id, {
                radar_id: rawValue.length > 0 ? rawValue : null,
              }),
            );
          }}
        >
          <option value="">{t("Bağımsız kaynak", "No group")}</option>
          {hasUnlistedRadar && source.radar_id !== null && source.radar_id !== undefined ? (
            <option value={source.radar_id}>{t("Seçili grup", "Selected group")}</option>
          ) : null}
          {radars.map((radar) => (
            <option key={radar.radar_id} value={radar.radar_id}>
              {radar.name}
            </option>
          ))}
        </select>
      </div>

      <div className="schedule-meta">
        {renderScheduleStatus(source, isParentRadarPaused, locale, now)}

        {source.consecutive_fetch_errors > 0 ? (
          <span className="schedule-backoff num" data-backoff="true">
            <AlertTriangleIcon />
            <span>
              {t(
                `Gecikmeli yeniden deneme (${formatCount(source.consecutive_fetch_errors, locale)} erişim hatası)`,
                `Retrying later (${formatCount(source.consecutive_fetch_errors, locale)} failed ${source.consecutive_fetch_errors === 1 ? "check" : "checks"})`,
              )}
            </span>
          </span>
        ) : null}

        {busy ? (
          <span className="schedule-saving" role="status" aria-live="polite">
            {t("Kaydediliyor…", "Saving…")}
          </span>
        ) : null}
      </div>

      {trimmedError !== null ? (
        <div className="schedule-error" role="alert" data-error="schedule-bar">
          <AlertOctagonIcon />
          <span>{trimmedError}</span>
        </div>
      ) : null}
    </section>
  );
}
