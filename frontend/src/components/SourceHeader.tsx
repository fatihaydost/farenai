import type { ReactNode, RefObject } from "react";

import { useLocale, type Locale } from "../i18n";
import {
  formatCount,
  formatDisplayUrl,
  formatTimestampTr,
  isSafeHttpUrl,
} from "../lib/format";
import type { RadarMark } from "../lib/radarMarks";
import {
  getAcquisitionModeLabel,
  getGraduationBadgeLabelTr,
  getHealthLabelTr,
  isBrowserUnavailableMessage,
  type HealthState,
  type SourceDetailDTO,
  type SourceOperationalState,
} from "../lib/recordView";
import {
  ActivityIcon,
  AlertOctagonIcon,
  AlertTriangleIcon,
  CheckCircleIcon,
  ClockIcon,
  CompassIcon,
  RefreshIcon,
  ShieldCheckIcon,
} from "./Icons";
import { MAX_SCOPE_MARKS, RadarScope, type RadarScopeMark } from "./RadarScope";
import { RadarStage } from "./RadarStage";

export interface SourceHeaderProps {
  readonly detail: SourceDetailDTO;
  readonly operationalState: SourceOperationalState;
  readonly isRunning: boolean;
  readonly onTriggerRun: () => void;
  readonly onOpenXRay?: () => void;
  readonly xRayButtonRef?: RefObject<HTMLButtonElement | null>;
  /** Records for the radar stage; without them the header stays a plain band. */
  readonly marks?: readonly RadarMark[];
  /** What the latest check found, in one sentence. */
  readonly headline?: string | null;
  readonly now?: Date;
}

function renderHealthIndicator(
  healthState: HealthState,
  locale: Locale,
): ReactNode {
  const label = getHealthLabelTr(healthState, locale);

  switch (healthState) {
    case "healthy":
      return (
        <span className="st ok">
          <CheckCircleIcon />
          <span>{label}</span>
        </span>
      );
    case "needs_attention":
      return (
        <span className="st bad">
          <AlertOctagonIcon />
          <span>{label}</span>
        </span>
      );
    case "suspect":
    case "confirmed_drift":
    case "repairing":
    case "probation":
      return (
        <span className="st warn">
          <AlertTriangleIcon />
          <span>{label}</span>
        </span>
      );
  }
}

function renderGraduationIndicator(
  detail: SourceDetailDTO,
  locale: Locale,
): ReactNode | null {
  const label = getGraduationBadgeLabelTr(detail, locale);
  if (label === null) {
    return null;
  }

  if (detail.graduation_state === "probation") {
    return (
      <span
        className="st grad grad--probation num"
        data-graduation-badge="probation"
      >
        <ShieldCheckIcon />
        <span>{label}</span>
      </span>
    );
  }

  if (detail.graduation_state === "scripted") {
    return (
      <span
        className="st grad grad--scripted"
        data-graduation-badge="scripted"
      >
        <ShieldCheckIcon />
        <span>{label}</span>
      </span>
    );
  }

  if (detail.latest_explore_state === "awaiting_approval") {
    return (
      <span
        className="st grad grad--attention"
        data-graduation-badge="awaiting_approval"
      >
        <span className="grad-dot" aria-hidden="true" />
        <span>{label}</span>
      </span>
    );
  }

  if (detail.latest_explore_state === "running") {
    return (
      <span className="st grad grad--running" data-graduation-badge="running">
        <CompassIcon />
        <span>{label}</span>
      </span>
    );
  }

  if (detail.latest_explore_state === "failed") {
    return (
      <span className="st grad grad--bad" data-graduation-badge="failed">
        <AlertOctagonIcon />
        <span>{label}</span>
      </span>
    );
  }

  if (
    detail.schema_locked === true ||
    (detail.active_spec_version !== null &&
      detail.active_spec_version !== undefined)
  ) {
    return (
      <span
        className="st grad grad--warn"
        data-graduation-badge="reexplore_required"
      >
        <AlertTriangleIcon />
        <span>{label}</span>
      </span>
    );
  }

  return (
    <span className="st grad grad--idle" data-graduation-badge="exploring">
      <CompassIcon />
      <span>{label}</span>
    </span>
  );
}

function joinCounts(parts: readonly ReactNode[], conjunction: string): ReactNode[] {
  const out: ReactNode[] = [];
  parts.forEach((part, index) => {
    if (index > 0) {
      out.push(index === parts.length - 1 ? ` ${conjunction} ` : ", ");
    }
    out.push(part);
  });
  return out;
}

/** One plain sentence instead of a stat strip: every number sits in the sentence it proves. */
function renderBandSignal(detail: SourceDetailDTO, locale: Locale): ReactNode {
  const en = locale === "en";
  const total = detail.active_record_count;
  const summary = detail.latest_run_summary ?? null;
  const records = (
    <strong className="num" data-band-stat="records">
      {formatCount(total, locale)}
    </strong>
  );
  const watching = en ? (
    <>Watching {records} {total === 1 ? "record" : "records"}.</>
  ) : (
    <>{records} kayıt izleniyor.</>
  );
  if (summary === null) {
    return watching;
  }
  const counted: ReactNode[] = [];
  const pushCount = (key: string, value: number, enLabel: string, trLabel: string) => {
    if (value > 0) {
      counted.push(
        <span key={key}>
          <strong className="num" data-band-stat={key}>
            {formatCount(value, locale)}
          </strong>{" "}
          {en ? enLabel : trLabel}
        </span>,
      );
    }
  };
  pushCount("new", summary.new_count, "new", "yeni");
  pushCount("changed", summary.changed_count, "changed", "değişen");
  pushCount("gone", summary.gone_count, "removed", "kaldırılan");
  if (counted.length === 0) {
    return (
      <>
        {watching} {en ? "No changes in the last check." : "Son kontrolde değişiklik yok."}
      </>
    );
  }
  return en ? (
    <>
      {watching} The last check found {joinCounts(counted, "and")}.
    </>
  ) : (
    <>
      {watching} Son kontrolde {joinCounts(counted, "ve")} kayıt var.
    </>
  );
}

function buildScopeMarks(detail: SourceDetailDTO): {
  readonly blips: readonly RadarScopeMark[];
  readonly echoes: readonly RadarScopeMark[];
} {
  const summary = detail.latest_run_summary ?? null;
  const echoCount = summary === null ? 0 : summary.new_count + summary.changed_count;
  const blipCount = Math.min(
    MAX_SCOPE_MARKS,
    Math.max(0, detail.active_record_count - echoCount),
  );
  return {
    blips: Array.from({ length: blipCount }, (_, i) => ({
      key: `${detail.source_id}:record:${i}`,
    })),
    echoes: Array.from({ length: Math.min(MAX_SCOPE_MARKS, echoCount) }, (_, i) => ({
      key: `${detail.source_id}:echo:${i}`,
    })),
  };
}

export function SourceHeader({
  detail,
  operationalState,
  isRunning,
  onTriggerRun,
  onOpenXRay,
  xRayButtonRef,
  marks,
  headline = null,
  now,
}: SourceHeaderProps) {
  const { locale, tx } = useLocale();
  const lastRunAt =
    typeof detail.last_run_at === "string" &&
    detail.last_run_at.trim().length > 0
      ? detail.last_run_at
      : null;

  const hasRunOrBaseline =
    lastRunAt !== null ||
    detail.baseline_established ||
    operationalState.runFailure !== null ||
    detail.health_state !== "healthy";

  const showStaleBadge =
    detail.is_stale && detail.health_state !== "healthy";

  const displayUrl =
    formatDisplayUrl(detail.seed_url) || detail.seed_url.trim();

  const graduationIndicator = renderGraduationIndicator(detail, locale);
  const acquisitionLabel = getAcquisitionModeLabel(detail.fetch_tier, locale);
  const isBrowserFailure =
    operationalState.runFailure?.status === "sandbox_unavailable" &&
    isBrowserUnavailableMessage(operationalState.runFailure.errorMessage);
  const runFailureLabel =
    operationalState.runFailure?.status === "sandbox_unavailable"
      ? isBrowserFailure
        ? tx("Tarayıcı erişilemiyor", "Browser unavailable")
        : tx("Sandbox erişilemiyor", "Sandbox unavailable")
      : tx("Kontrol başarısız", "Check failed");
  const showRunButton = detail.graduation_state !== "exploring";
  const isRepairBlockingRun =
    detail.health_state === "confirmed_drift" ||
    detail.health_state === "repairing";

  const meta = (
    <div className="meta">
      {displayUrl.length > 0 ? (
        <span className="meta-item">
          {isSafeHttpUrl(detail.seed_url) ? (
            <a
              href={detail.seed_url}
              target="_blank"
              rel="noopener noreferrer"
            >
              {displayUrl}
            </a>
          ) : (
            <span className="meta-url">{displayUrl}</span>
          )}
        </span>
      ) : null}

      <span className="meta-item">
        {lastRunAt !== null ? (
          <span>
            {tx("Son kontrol", "Last check")}{" "}
            <time dateTime={lastRunAt}>
              {formatTimestampTr(lastRunAt, now, locale)}
            </time>
          </span>
        ) : (
          <span>{tx("Henüz kontrol edilmedi", "Not checked yet")}</span>
        )}
      </span>

      {hasRunOrBaseline ? (
        <>
          {operationalState.runFailure !== null ? (
            <span className="meta-item">
              <span className="st warn">
                <AlertTriangleIcon />
                <span>{runFailureLabel}</span>
              </span>
            </span>
          ) : null}

          <span className="meta-item">
            {renderHealthIndicator(detail.health_state, locale)}
          </span>

          {showStaleBadge ? (
            <span className="meta-item">
              <span className="st warn">
                <ClockIcon />
                <span>{tx("Bayat", "Stale")}</span>
              </span>
            </span>
          ) : null}
        </>
      ) : null}

      {graduationIndicator !== null ? (
        <span className="meta-item">{graduationIndicator}</span>
      ) : null}

      {acquisitionLabel !== null ? (
        <span className="meta-item">
          <span className="st tier" data-fetch-tier={detail.fetch_tier}>
            <span>{acquisitionLabel}</span>
          </span>
        </span>
      ) : null}
    </div>
  );
  const signal = hasRunOrBaseline ? renderBandSignal(detail, locale) : null;
  const actions =
    onOpenXRay !== undefined || showRunButton ? (
      <div className="page-head-actions">
        {showRunButton ? (
          <button
            type="button"
            className="btn primary"
            onClick={onTriggerRun}
            disabled={isRunning || isRepairBlockingRun}
            aria-busy={isRunning}
          >
            <RefreshIcon className={isRunning ? "spin" : undefined} />
            <span>
              {isRunning
                ? tx("Kontrol ediliyor…", "Checking…")
                : tx("Şimdi kontrol et", "Check now")}
            </span>
          </button>
        ) : null}

        {onOpenXRay !== undefined ? (
          <button
            ref={xRayButtonRef}
            type="button"
            className="btn quiet xray-trigger-btn"
            onClick={onOpenXRay}
            aria-haspopup="dialog"
            data-action="open-xray"
          >
            <ActivityIcon />
            <span>X-Ray</span>
          </button>
        ) : null}
      </div>
    ) : null;

  if (marks !== undefined && marks.length > 0 && detail.graduation_state !== "exploring") {
    const lead = headline ?? signal;
    return (
      <RadarStage key={detail.source_id} marks={marks} isRunning={isRunning}>
        <div className="stage-top" data-stage-keep="">
          <h1>{detail.name}</h1>
          {meta}
        </div>
        {lead !== null ? (
          <p className="stage-headline" data-stage-keep="">
            {lead}
          </p>
        ) : null}
        {headline !== null && signal !== null ? (
          <p className="band-signal" data-stage-keep="">
            {signal}
          </p>
        ) : null}
        {actions !== null ? (
          <div className="stage-actions" data-stage-keep="">
            {actions}
          </div>
        ) : null}
      </RadarStage>
    );
  }

  const scopeMarks = buildScopeMarks(detail);

  return (
    <div className="page-head page-head--band">
      <div className="grow">
        <h1>{detail.name}</h1>
        {meta}
        {signal !== null ? <p className="band-signal">{signal}</p> : null}
        {actions}
      </div>

      <RadarScope
        className="page-head-scope"
        blips={scopeMarks.blips}
        echoes={scopeMarks.echoes}
      />
    </div>
  );
}
