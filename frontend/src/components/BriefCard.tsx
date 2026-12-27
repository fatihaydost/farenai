import { useState } from "react";

import type { ReactNode } from "react";

import type {
  AlertSeverity,
  BriefDTO,
  BriefItemScoreDTO,
  FeedbackCreateRequest,
  FeedbackDTO,
} from "../api/sourcesClient";
import { makeFeedbackKey } from "../hooks/useRadarsAndAlerts";
import { type Locale, useLocale } from "../i18n";
import { formatCount, formatTimestampTr } from "../lib/format";
import {
  formatAlertSeverity,
  formatBriefProvenance,
  isSafeHttpUrl,
  localizeProbationBadge,
} from "../lib/recordView";
import { FeedbackControls } from "./FeedbackControls";
import {
  AlertOctagonIcon,
  AlertTriangleIcon,
  ClockIcon,
  ExternalLinkIcon,
  FlagIcon,
  LayersIcon,
  ShieldCheckIcon,
  SparklesIcon,
} from "./Icons";

export interface BriefCardProps {
  readonly brief: BriefDTO;
  readonly heading?: string;
  readonly sourceNamesById?: Readonly<Record<string, string>>;
  readonly feedbackByKey?: Readonly<Record<string, FeedbackDTO>>;
  readonly feedbackBusy?: boolean;
  readonly onSubmitFeedback?: (
    body: FeedbackCreateRequest,
  ) => void | Promise<unknown>;
  readonly onDeleteFeedback?: (
    feedbackId: string,
    sourceId: string,
    recordKey: string,
  ) => void | Promise<unknown>;
  readonly onSelectSource?: (sourceId: string) => void;
  /** The page already opens with the headline, so the card does not repeat it. */
  readonly hideHeadline?: boolean;
  /** Changes that the record list explains in place; the card lists only the rest. */
  readonly omitRecordKeys?: ReadonlySet<string>;
  readonly now?: Date;
}

const MAX_VISIBLE_BRIEF_ITEMS = 15;

function sanitizeBadgeText(value: string | null | undefined): string | null {
  if (typeof value !== "string") {
    return null;
  }
  const normalized = value.replace(/\s+/g, " ").trim();
  return normalized.length > 0 ? normalized : null;
}

function renderPriorityBadge(
  priority: AlertSeverity,
  locale: Locale,
): ReactNode {
  const label = formatAlertSeverity(priority, locale);

  switch (priority) {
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

function formatScorePercent(score: number, locale: Locale): string | null {
  if (!Number.isFinite(score)) {
    return null;
  }
  const clamped = Math.max(0, Math.min(1, score));
  const percent = formatCount(Math.round(clamped * 100), locale);
  return locale === "en" ? `${percent}%` : `%${percent}`;
}

function resolveItemTitle(item: BriefItemScoreDTO): string {
  const trimmedTitle = item.title.trim();
  if (trimmedTitle.length > 0) {
    return trimmedTitle;
  }
  return item.record_key;
}

export interface BriefItemNoteProps {
  readonly brief: BriefDTO;
  readonly item: BriefItemScoreDTO;
  readonly feedback: FeedbackDTO | null;
  readonly feedbackBusy?: boolean;
  readonly onSubmitFeedback: NonNullable<BriefCardProps["onSubmitFeedback"]>;
  readonly onDeleteFeedback: NonNullable<BriefCardProps["onDeleteFeedback"]>;
}

/** Why a change matters, shown under the record itself: priority, reason and one-click feedback. */
export function BriefItemNote({
  brief,
  item,
  feedback,
  feedbackBusy = false,
  onSubmitFeedback,
  onDeleteFeedback,
}: BriefItemNoteProps) {
  const { locale } = useLocale();
  const reason = item.reason.trim();
  return (
    <div className="brief-note" data-priority={item.priority}>
      {reason.length > 0 ? <p className="brief-item-reason">{reason}</p> : null}
      <div className="brief-note-row">
        {item.priority !== "low" ? renderPriorityBadge(item.priority, locale) : null}
        <div className="brief-item-feedback">
          <FeedbackControls
            sourceId={item.source_id}
            recordKey={item.record_key}
            radarId={brief.radar_id ?? null}
            eventId={item.event_id ?? null}
            briefId={brief.brief_id}
            feedback={feedback}
            busy={feedbackBusy}
            onSubmit={onSubmitFeedback}
            onDelete={onDeleteFeedback}
          />
        </div>
      </div>
    </div>
  );
}

/** Longer summaries show their first two lines until the rest is asked for. */
const SHORT_SUMMARY_CHARS = 140;

export function BriefSummary({
  text,
  className = "brief-summary",
}: {
  readonly text: string;
  readonly className?: string;
}) {
  const { tx } = useLocale();
  const [isOpen, setIsOpen] = useState(false);
  const isLong = Array.from(text).length > SHORT_SUMMARY_CHARS;
  return (
    <>
      <p className={isLong && !isOpen ? `${className} brief-summary--short` : className}>
        {text}
      </p>
      {isLong ? (
        <button
          type="button"
          className="quiet-more"
          aria-expanded={isOpen}
          onClick={() => setIsOpen((open) => !open)}
        >
          {isOpen ? tx("Kısalt", "Show less") : tx("Devamını oku", "Read more")}
        </button>
      ) : null}
    </>
  );
}

export function BriefCard({
  brief,
  heading,
  sourceNamesById,
  feedbackByKey,
  feedbackBusy = false,
  onSubmitFeedback,
  onDeleteFeedback,
  onSelectSource,
  hideHeadline = false,
  omitRecordKeys,
  now,
}: BriefCardProps) {
  const { locale, tx } = useLocale();
  const provenance = formatBriefProvenance(brief, locale);
  const probationBadge = localizeProbationBadge(
    sanitizeBadgeText(brief.probation_badge),
    locale,
  );
  const uniqueSourceIds = Array.from(new Set(brief.source_ids));
  const isMissingSourceId =
    brief.source_id === null || brief.source_id === undefined;
  const isCrossSource =
    uniqueSourceIds.length > 1 ||
    (isMissingSourceId && uniqueSourceIds.length > 0);
  const cardHeading =
    heading ??
    (brief.radar_id !== null &&
    brief.radar_id !== undefined &&
    isMissingSourceId
      ? tx("Grup Özeti", "Group summary")
      : tx("Değişiklik Özeti", "Change summary"));

  const listedItems =
    omitRecordKeys === undefined
      ? brief.items
      : brief.items.filter((item) => !omitRecordKeys.has(item.record_key));
  const visibleItems = listedItems.slice(0, MAX_VISIBLE_BRIEF_ITEMS);
  const hiddenCount = Math.max(0, listedItems.length - visibleItems.length);
  const showFeedbackControls =
    onSubmitFeedback !== undefined && onDeleteFeedback !== undefined;

  const trimmedHeadline = brief.headline.trim();
  const trimmedSummary = brief.summary.trim();

  return (
    <article
      className={`brief-card brief-card--${provenance.tone}`}
      data-brief-id={brief.brief_id}
      data-brief-status={brief.status}
    >
      <header className="brief-head">
        <div className="brief-head-meta">
          <span className="brief-kicker">{cardHeading}</span>

          <span
            className={`brief-provenance brief-provenance--${provenance.tone}`}
            data-provenance={provenance.tone}
          >
            {provenance.tone === "llm" ? (
              <SparklesIcon />
            ) : provenance.tone === "pending" ? (
              <ClockIcon />
            ) : (
              <LayersIcon />
            )}
            <span>{provenance.label}</span>
          </span>

          {probationBadge !== null ? (
            <span className="brief-probation num" data-probation-badge="true">
              <ShieldCheckIcon />
              <span>{probationBadge}</span>
            </span>
          ) : null}
        </div>

        <time className="brief-time num" dateTime={brief.created_at}>
          {formatTimestampTr(brief.created_at, now, locale)}
        </time>
      </header>

      {isCrossSource && sourceNamesById !== undefined ? (
        <div className="brief-sources" aria-label={tx("Özetlenen kaynaklar", "Summarized sources")}>
          {uniqueSourceIds.map((sourceId) => {
            const label = sourceNamesById[sourceId] ?? sourceId;
            if (onSelectSource !== undefined) {
              return (
                <button
                  key={sourceId}
                  type="button"
                  className="brief-source-chip brief-source-chip--btn"
                  onClick={() => onSelectSource(sourceId)}
                >
                  {label}
                </button>
              );
            }
            return (
              <span key={sourceId} className="brief-source-chip">
                {label}
              </span>
            );
          })}
        </div>
      ) : null}

      {brief.status === "pending" ? (
        <p className="brief-pending" role="status" aria-live="polite">
          {tx(
            "Değişiklikler kaydedildi; kısa özet birazdan burada görünür.",
            "Changes saved; a short summary will appear here shortly.",
          )}
        </p>
      ) : (
        <>
          {trimmedHeadline.length > 0 && !hideHeadline ? (
            <h3 className="brief-headline">{trimmedHeadline}</h3>
          ) : null}

          {trimmedSummary.length > 0 ? (
            <BriefSummary text={trimmedSummary} />
          ) : null}

          {visibleItems.length > 0 ? (
            <ul className="brief-items" aria-label={tx("Öne çıkan değişiklikler", "Top changes")}>
              {visibleItems.map((item, index) => {
                const displayTitle = resolveItemTitle(item);
                const safeUrl =
                  item.url !== null &&
                  item.url !== undefined &&
                  isSafeHttpUrl(item.url)
                    ? item.url
                    : null;
                const scoreText = formatScorePercent(item.score, locale);
                const sourceName =
                  isCrossSource && sourceNamesById !== undefined
                    ? (sourceNamesById[item.source_id] ?? null)
                    : null;
                const trimmedReason = item.reason.trim();
                const existingFeedback =
                  feedbackByKey?.[
                    makeFeedbackKey(item.source_id, item.record_key)
                  ] ?? null;

                return (
                  <li
                    key={`${item.source_id}:${item.record_key}:${index}`}
                    className={`brief-item brief-item--${item.priority}`}
                    data-record-key={item.record_key}
                    data-priority={item.priority}
                  >
                    <div className="brief-item-head">
                      <div className="brief-item-badges">
                        {renderPriorityBadge(item.priority, locale)}
                        {scoreText !== null ? (
                          <span className="brief-item-score num">
                            {scoreText}
                          </span>
                        ) : null}
                        {sourceName !== null ? (
                          <span className="brief-item-source">
                            {sourceName}
                          </span>
                        ) : null}
                      </div>

                      <div className="brief-item-title-wrap">
                        {safeUrl !== null ? (
                          <a
                            className="brief-item-link"
                            href={safeUrl}
                            target="_blank"
                            rel="noopener noreferrer"
                          >
                            <span>{displayTitle}</span>
                            <ExternalLinkIcon />
                          </a>
                        ) : (
                          <strong className="brief-item-title">
                            {displayTitle}
                          </strong>
                        )}
                      </div>
                    </div>

                    {trimmedReason.length > 0 ? (
                      <p className="brief-item-reason">{trimmedReason}</p>
                    ) : null}

                    {showFeedbackControls ? (
                      <div className="brief-item-feedback">
                        <FeedbackControls
                          sourceId={item.source_id}
                          recordKey={item.record_key}
                          radarId={brief.radar_id ?? null}
                          eventId={item.event_id ?? null}
                          briefId={brief.brief_id}
                          feedback={existingFeedback}
                          busy={feedbackBusy}
                          onSubmit={onSubmitFeedback}
                          onDelete={onDeleteFeedback}
                        />
                      </div>
                    ) : null}
                  </li>
                );
              })}
            </ul>
          ) : null}

          {hiddenCount > 0 ? (
            <p className="brief-overflow num">
              {tx(
                `+${formatCount(hiddenCount, locale)} değişiklik daha`,
                `+${formatCount(hiddenCount, locale)} more ${hiddenCount === 1 ? "change" : "changes"}`,
              )}
            </p>
          ) : null}
        </>
      )}
    </article>
  );
}
