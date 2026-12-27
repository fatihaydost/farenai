import { useId, type ReactNode } from "react";

import type { components } from "../api/generated";
import { useLocale, type Locale } from "../i18n";
import { formatCount } from "../lib/format";
import {
  formatScheduleInterval,
  getGraduationBadgeLabelTr,
  getHealthLabelTr,
} from "../lib/recordView";
import {
  AlertOctagonIcon,
  AlertTriangleIcon,
  CheckCircleIcon,
  ChevronDownIcon,
  ClockIcon,
  CompassIcon,
  ShieldCheckIcon,
} from "./Icons";

type SourceSummaryDTO = components["schemas"]["SourceSummaryDTO"];
type RadarSummaryDTO = components["schemas"]["RadarSummaryDTO"];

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

/** A source that simply works needs no second line; its details are on its page. */
function isCalm(meta: SourceSidebarMeta): boolean {
  return meta.iconKind === "check" || meta.iconKind === "shield";
}

/** The source shows a warning in the menu: a failed check, a doubt or a waiting approval. */
export function sourceNeedsAttention(source: SourceSummaryDTO, locale: Locale): boolean {
  return ["warn", "bad", "attention"].includes(getSourceSidebarMeta(source, locale).tone);
}

/** What is wrong or still open on a source, in the menu's words; `null` when it simply works. */
export function describeSourceState(source: SourceSummaryDTO, locale: Locale): string | null {
  const meta = getSourceSidebarMeta(source, locale);
  return isCalm(meta) ? null : meta.sublabel;
}

/** The mark a source carries in the menu. */
export function SourceStatusIcon({ source }: { readonly source: SourceSummaryDTO }) {
  const { locale } = useLocale();
  const meta = getSourceSidebarMeta(source, locale);
  return <span className={meta.tone}>{renderStatusIcon(meta.iconKind)}</span>;
}

/** Sources outside every known group, in their usual order. */
export function getUngroupedSources(
  sources: readonly SourceSummaryDTO[],
  radars: readonly RadarSummaryDTO[],
): readonly SourceSummaryDTO[] {
  const known = new Set(radars.map((radar) => radar.radar_id));
  return sources.filter(
    (source) =>
      source.radar_id === null || source.radar_id === undefined || !known.has(source.radar_id),
  );
}

export interface SourceListProps {
  readonly sources: readonly SourceSummaryDTO[];
  readonly currentSourceId: string | null;
  readonly onSelectSource: (sourceId: string) => void;
}

export function SourceList({ sources, currentSourceId, onSelectSource }: SourceListProps) {
  const { locale } = useLocale();
  return sources.map((source) => {
    const meta = getSourceSidebarMeta(source, locale);
    const lineClass = meta.tone === "attention" ? "mt mt--attention num" : "mt num";
    return (
      <button
        key={source.source_id}
        type="button"
        className="nav-item nav-item--source"
        data-nav-row="source"
        aria-current={source.source_id === currentSourceId ? "page" : undefined}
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
          <span className={isCalm(meta) ? `${lineClass} sr-only` : lineClass}>
            {meta.sublabel}
          </span>
        </span>
      </button>
    );
  });
}

export interface GroupTreeProps {
  readonly radars: readonly RadarSummaryDTO[];
  readonly sources: readonly SourceSummaryDTO[];
  readonly currentRadarId: string | null;
  readonly currentSourceId: string | null;
  /** Groups the reader has folded; all others show their sources. */
  readonly closedRadarIds: ReadonlySet<string>;
  readonly onToggleRadar: (radarId: string) => void;
  readonly onSelectRadar: (radarId: string) => void;
  readonly onSelectSource: (sourceId: string) => void;
}

export function GroupTree({
  radars,
  sources,
  currentRadarId,
  currentSourceId,
  closedRadarIds,
  onToggleRadar,
  onSelectRadar,
  onSelectSource,
}: GroupTreeProps) {
  const { locale, tx } = useLocale();
  const idPrefix = useId();

  return radars.map((radar) => {
    const members = sources.filter((source) => source.radar_id === radar.radar_id);
    const isOpen = members.length > 0 && !closedRadarIds.has(radar.radar_id);
    const isPaused = radar.status === "paused" || !radar.enabled;
    const hasUnread = radar.unread_alert_count > 0 && !isPaused;
    const tones = members.map((source) => getSourceSidebarMeta(source, locale).tone);
    // An open group shows the trouble on the source itself.
    const trouble = isOpen
      ? null
      : (["bad", "warn", "attention"] as const).find((tone) => tones.includes(tone)) ?? null;
    const membersId = `${idPrefix}-${radar.radar_id}`;

    return (
      <div key={radar.radar_id} className="nav-group">
        {members.length > 0 ? (
          <button
            type="button"
            className="nav-toggle"
            aria-expanded={isOpen}
            aria-controls={isOpen ? membersId : undefined}
            aria-label={
              locale === "en"
                ? `Sources of ${radar.name}`
                : `${radar.name} grubunun kaynakları`
            }
            onClick={() => onToggleRadar(radar.radar_id)}
          >
            <ChevronDownIcon />
          </button>
        ) : null}
        <button
          type="button"
          className="nav-item nav-item--radar"
          data-nav-row="group"
          aria-current={radar.radar_id === currentRadarId ? "page" : undefined}
          onClick={() => onSelectRadar(radar.radar_id)}
        >
          <span className="nm">{radar.name}</span>
          {trouble !== null ? (
            <span className={trouble} data-group-trouble={trouble}>
              {trouble === "bad" ? <AlertOctagonIcon /> : <AlertTriangleIcon />}
              <span className="sr-only">
                {tx("İlgilenmeniz gereken kaynak var", "A source needs your attention")}
              </span>
            </span>
          ) : null}
          <span
            className={hasUnread ? "nav-count nav-count--new num" : "nav-count num"}
            aria-hidden="true"
          >
            {isPaused
              ? tx("Duraklatıldı", "Paused")
              : radar.batch_running
                ? tx("Kontrol sürüyor", "Checking…")
                : hasUnread
                  ? `${formatCount(radar.unread_alert_count, locale)} ${tx("yeni", "new")}`
                  : formatCount(radar.member_count, locale)}
          </span>
          <span className="mt sr-only">{formatRadarSublabel(radar, locale)}</span>
        </button>
        {isOpen ? (
          <div id={membersId} className="nav-members" role="group" aria-label={radar.name}>
            <SourceList
              sources={members}
              currentSourceId={currentSourceId}
              onSelectSource={onSelectSource}
            />
          </div>
        ) : null}
      </div>
    );
  });
}
