import type { ReactNode } from "react";

import type {
  FeedbackCreateRequest,
  FeedbackDTO,
} from "../api/sourcesClient";
import { makeFeedbackKey } from "../hooks/useRadarsAndAlerts";
import { tx, useLocale, type Locale } from "../i18n";
import {
  formatCount,
  formatFieldValue,
  formatTimestampTr,
  isSafeHttpUrl,
  sanitizeSingleLine,
} from "../lib/format";
import {
  DEFAULT_SUSPECT_ESCALATION_THRESHOLD,
  deriveTableColumns,
  formatBriefProvenance,
  getFieldLabel,
  getIncidentReason,
  getRecordTitle,
  groupEventsByRun,
  parseBulkSummaryCounts,
  parseManualRebaselineCounts,
  type BriefDTO,
  type ChangeEventDTO,
  type DerivedTableColumns,
  type FieldDef,
  type RecordDTO,
  type RunEventGroup,
  type SourceDetailDTO,
  keyRepeatsTitle,
} from "../lib/recordView";
import { BriefSummary } from "./BriefCard";
import { FeedbackControls } from "./FeedbackControls";
import {
  AlertOctagonIcon,
  ArrowRightIcon,
  FlagIcon,
  InboxIcon,
  LayersIcon,
  MinusCircleIcon,
} from "./Icons";

export interface ChangeFeedProps {
  readonly detail: SourceDetailDTO;
  readonly events: readonly ChangeEventDTO[];
  readonly records?: readonly RecordDTO[];
  readonly onOpenRecords: () => void;
  readonly hasMore?: boolean;
  readonly isLoadingMore?: boolean;
  readonly onLoadMore?: () => void;
  readonly sourceRadarId?: string | null;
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
  /** Change summaries; each one is told with the check it was written for. */
  readonly briefs?: readonly BriefDTO[];
  readonly now?: Date;
}

interface ChangeFeedFeedbackContext {
  readonly sourceRadarId: string | null;
  readonly feedbackByKey: Readonly<Record<string, FeedbackDTO>>;
  readonly feedbackBusy: boolean;
  readonly onSubmitFeedback: (
    body: FeedbackCreateRequest,
  ) => void | Promise<unknown>;
  readonly onDeleteFeedback: (
    feedbackId: string,
    sourceId: string,
    recordKey: string,
  ) => void | Promise<unknown>;
}

const MAX_INCIDENT_DETAIL_LENGTH = 240;

function formatRunHeadingTimestamp(
  isoTimestamp: string,
  now?: Date,
  locale?: Locale,
): string {
  const formatted = formatTimestampTr(isoTimestamp, now, locale);
  if (formatted.length === 0) {
    return formatted;
  }
  const firstChar = formatted
    .charAt(0)
    .toLocaleUpperCase(locale === "en" ? "en-US" : "tr-TR");
  return `${firstChar}${formatted.slice(1)}`;
}

function sanitizeSingleLineDetail(value: unknown): string | null {
  return sanitizeSingleLine(value, MAX_INCIDENT_DETAIL_LENGTH);
}

function getPositiveSafeInt(value: unknown): number | null {
  return typeof value === "number" && Number.isSafeInteger(value) && value > 0
    ? value
    : null;
}

function extractTitleFromData(
  data: Readonly<Record<string, unknown>> | null | undefined,
  titleField: FieldDef | null,
): string | null {
  if (data === null || data === undefined || titleField === null) {
    return null;
  }
  const rawTitle = data[titleField.name];
  if (typeof rawTitle === "string" && rawTitle.trim().length > 0) {
    return rawTitle.trim();
  }
  return null;
}

function getEventRecordTitle(
  event: ChangeEventDTO,
  titleField: FieldDef | null,
  recordsByKey: ReadonlyMap<string, RecordDTO>,
  locale: Locale,
): string {
  const recordKey =
    typeof event.record_key === "string" && event.record_key.trim().length > 0
      ? event.record_key.trim()
      : null;
  const matchedRecord =
    recordKey !== null ? recordsByKey.get(recordKey) : undefined;

  if (event.kind === "gone") {
    const fromBefore = extractTitleFromData(event.before, titleField);
    if (fromBefore !== null) {
      return fromBefore;
    }
    if (matchedRecord !== undefined) {
      const fromRecord = extractTitleFromData(matchedRecord.data, titleField);
      if (fromRecord !== null) {
        return fromRecord;
      }
    }
    const fromAfter = extractTitleFromData(event.after, titleField);
    if (fromAfter !== null) {
      return fromAfter;
    }
    return matchedRecord !== undefined
      ? getRecordTitle(matchedRecord, titleField)
      : (recordKey ?? tx("Kayıt", "Record", locale));
  }

  const fromAfter = extractTitleFromData(event.after, titleField);
  if (fromAfter !== null) {
    return fromAfter;
  }
  const fromBefore = extractTitleFromData(event.before, titleField);
  if (fromBefore !== null) {
    return fromBefore;
  }
  if (matchedRecord !== undefined) {
    return getRecordTitle(matchedRecord, titleField);
  }
  return recordKey ?? tx("Kayıt", "Record", locale);
}

function getGroupMetaLabel(group: RunEventGroup, locale: Locale): string {
  if (group.events.length === 1) {
    const onlyEvent = group.events[0];
    if (onlyEvent?.kind === "bulk_summary") {
      return tx("Toplu yenileme", "Bulk refresh", locale);
    }
    if (onlyEvent?.kind === "incident") {
      return getIncidentReason(onlyEvent) === "manual_rebaseline"
        ? tx("Başlangıç yenileme", "Baseline refresh", locale)
        : tx("Olay", "Incident", locale);
    }
  }
  if (locale === "en") {
    const count = formatCount(group.events.length, locale);
    return group.events.length === 1 ? `${count} change` : `${count} changes`;
  }
  return `${formatCount(group.events.length, locale)} değişiklik`;
}

function renderNewEventFields(
  event: ChangeEventDTO,
  columns: DerivedTableColumns,
  locale: Locale,
): ReactNode | null {
  const data = event.after;
  if (data === null || data === undefined || columns.columns.length === 0) {
    return null;
  }

  const entries: Array<{
    readonly name: string;
    readonly label: string;
    readonly value: string;
    readonly isTabular: boolean;
  }> = [];

  for (const column of columns.columns) {
    const rawValue = data[column.name];
    if (rawValue === null || rawValue === undefined) {
      continue;
    }
    const formatted = formatFieldValue(rawValue, column.field, locale);
    if (formatted === "—") {
      continue;
    }
    entries.push({
      name: column.name,
      label: column.label,
      value: formatted,
      isTabular:
        column.align === "right" || column.field.type === "date",
    });
  }

  if (entries.length === 0) {
    return null;
  }

  return (
    <span className="feed-fields">
      {entries.map((entry) => (
        <span key={entry.name} className="feed-field">
          <span className="feed-field-label">{entry.label}</span>{" "}
          <span
            className={
              entry.isTabular ? "feed-field-val num" : "feed-field-val"
            }
          >
            {entry.value}
          </span>
        </span>
      ))}
    </span>
  );
}

function renderChangedFieldDiffs(
  event: ChangeEventDTO,
  schemaFieldMap: ReadonlyMap<string, FieldDef>,
  locale: Locale,
): ReactNode {
  const seen = new Set<string>();
  const fieldsToRender: string[] = [];

  for (const fieldName of event.changed_fields) {
    if (seen.has(fieldName)) {
      continue;
    }
    const schemaDef = schemaFieldMap.get(fieldName);
    if (schemaDef !== undefined && !schemaDef.track_changes) {
      continue;
    }
    seen.add(fieldName);
    fieldsToRender.push(fieldName);
  }

  if (fieldsToRender.length === 0) {
    return (
      <p className="feed-note">
        {tx("Kayıt güncellendi", "Record updated", locale)}
      </p>
    );
  }

  return (
    <div className="feed-diffs">
      {fieldsToRender.map((fieldName) => {
        const fieldDef: FieldDef = schemaFieldMap.get(fieldName) ?? {
          name: fieldName,
          type: "str",
          required: false,
          track_changes: true,
        };
        const label = getFieldLabel(fieldDef, locale);
        const isTabular =
          fieldDef.type === "int" ||
          fieldDef.type === "float" ||
          fieldDef.type === "date";
        const afterFormatted = formatFieldValue(
          event.after?.[fieldName],
          fieldDef,
          locale,
        );

        if (event.before === null || event.before === undefined) {
          return (
            <div
              key={fieldName}
              className="feed-diff-item"
              data-field-diff={fieldName}
            >
              <span className="feed-field-label">{label}</span>{" "}
              <strong className={isTabular ? "diff-new num" : "diff-new"}>
                {afterFormatted}
              </strong>
            </div>
          );
        }

        const beforeFormatted = formatFieldValue(
          event.before[fieldName],
          fieldDef,
          locale,
        );

        return (
          <div
            key={fieldName}
            className="feed-diff-item"
            data-field-diff={fieldName}
          >
            <span className="feed-field-label">{label}</span>{" "}
            <span className={isTabular ? "diff-inline num" : "diff-inline"}>
              <del className="diff-old">{beforeFormatted}</del>{" "}
              <span className="diff-arrow" aria-hidden="true">
                →
              </span>{" "}
              <strong className="diff-new">{afterFormatted}</strong>
            </span>
          </div>
        );
      })}
    </div>
  );
}

function renderRecordEvent(
  event: ChangeEventDTO,
  columns: DerivedTableColumns,
  schemaFieldMap: ReadonlyMap<string, FieldDef>,
  recordsByKey: ReadonlyMap<string, RecordDTO>,
  feedbackContext: ChangeFeedFeedbackContext | null,
  reason: string | null,
  locale: Locale,
  now?: Date,
): ReactNode {
  const title = getEventRecordTitle(
    event,
    columns.titleField,
    recordsByKey,
    locale,
  );
  const rawRecordKey =
    typeof event.record_key === "string" && event.record_key.trim().length > 0
      ? event.record_key
      : null;
  const recordKey = rawRecordKey !== null ? rawRecordKey.trim() : null;
  // A web address or a key that starts with the title says nothing new; other keys tell records apart.
  const showRecordKey =
    recordKey !== null && !keyRepeatsTitle(recordKey, title) && !isSafeHttpUrl(recordKey);
  const link = event.kind !== "gone" && recordKey !== null && isSafeHttpUrl(recordKey)
    ? recordKey
    : null;

  let kindGlyph: ReactNode;
  let kindLabel: string;
  let kindClass: string;
  let itemModifier: string;

  switch (event.kind) {
    case "new":
      kindGlyph = <span className="diff-dot" aria-hidden="true" />;
      kindLabel = tx("Yeni", "New", locale);
      kindClass = "feed-kind feed-kind--new";
      itemModifier = "feed-item--new";
      break;
    case "changed":
      kindGlyph = <ArrowRightIcon />;
      kindLabel = tx("Değişti", "Changed", locale);
      kindClass = "feed-kind feed-kind--changed";
      itemModifier = "feed-item--changed";
      break;
    case "gone":
      kindGlyph = <MinusCircleIcon />;
      kindLabel = tx("Kalktı", "Removed", locale);
      kindClass = "feed-kind feed-kind--gone";
      itemModifier = "feed-item--gone";
      break;
    default:
      return null;
  }

  const newEventFields =
    event.kind === "new" ? renderNewEventFields(event, columns, locale) : null;

  return (
    <li
      key={event.event_id}
      className={`feed-item ${itemModifier}`}
      data-event-id={event.event_id}
      data-event-kind={event.kind}
      data-record-key={recordKey ?? undefined}
    >
      <div className="feed-row">
        <span className={kindClass}>
          {kindGlyph}
          <span>{kindLabel}</span>
        </span>

        <div className="feed-body">
          <div className="feed-title-row">
            {event.kind === "gone" ? (
              <s className="feed-title feed-title--gone">{title}</s>
            ) : (
              <strong className="feed-title">
                {link !== null ? (
                  <a href={link} target="_blank" rel="noopener noreferrer">
                    {title}
                  </a>
                ) : (
                  title
                )}
              </strong>
            )}
          </div>
          {reason !== null ? <p className="feed-reason">{reason}</p> : null}

          {event.kind === "new" && (showRecordKey || newEventFields !== null) ? (
            <div className="feed-meta">
              {showRecordKey ? (
                <span className="feed-key num">{recordKey}</span>
              ) : null}
              {newEventFields}
            </div>
          ) : null}

          {event.kind === "changed" ? (
            <>
              {showRecordKey ? (
                <div className="feed-meta">
                  <span className="feed-key num">{recordKey}</span>
                </div>
              ) : null}
              {renderChangedFieldDiffs(event, schemaFieldMap, locale)}
            </>
          ) : null}

          {event.kind === "gone" ? (
            <div className="feed-meta">
              {showRecordKey ? (
                <span className="feed-key num">{recordKey}</span>
              ) : null}
              <span className="feed-note">
                {tx("Sayfada artık yok", "No longer on the page", locale)}
              </span>
            </div>
          ) : null}
        </div>

        {feedbackContext !== null && rawRecordKey !== null ? (
          <div className="feed-item-feedback">
            <FeedbackControls
              sourceId={event.source_id}
              recordKey={rawRecordKey}
              radarId={feedbackContext.sourceRadarId}
              eventId={event.event_id}
              briefId={null}
              feedback={
                feedbackContext.feedbackByKey[
                  makeFeedbackKey(event.source_id, rawRecordKey)
                ] ?? null
              }
              busy={feedbackContext.feedbackBusy}
              onSubmit={feedbackContext.onSubmitFeedback}
              onDelete={feedbackContext.onDeleteFeedback}
            />
          </div>
        ) : null}

        <time className="feed-time num" dateTime={event.created_at}>
          {formatTimestampTr(event.created_at, now, locale)}
        </time>
      </div>
    </li>
  );
}

function renderBulkSummaryEvent(
  event: ChangeEventDTO,
  onOpenRecords: () => void,
  locale: Locale,
  now?: Date,
): ReactNode {
  const counts = parseBulkSummaryCounts(event);
  let summaryLine: string;
  if (locale === "en") {
    const parts = [
      `${formatCount(counts.goneCount, locale)} removed`,
      `${formatCount(counts.newCount, locale)} added`,
    ];
    if (counts.changedCount > 0) {
      parts.push(`${formatCount(counts.changedCount, locale)} updated`);
    }
    summaryLine = `${parts.join(", ")}.`;
  } else {
    const parts = [
      `${formatCount(counts.goneCount, locale)} kayıt kaldırıldı`,
      `${formatCount(counts.newCount, locale)} yeni kayıt geldi`,
    ];
    if (counts.changedCount > 0) {
      parts.push(`${formatCount(counts.changedCount, locale)} kayıt değişti`);
    }
    summaryLine = `${parts.join(", ")}.`;
  }

  return (
    <li
      key={event.event_id}
      className="feed-item feed-item--bulk"
      data-event-id={event.event_id}
      data-event-kind="bulk_summary"
    >
      <div className="feed-bulk-card">
        <span className="feed-kind feed-kind--bulk">
          <LayersIcon />
          <span>{tx("Toplu", "Bulk", locale)}</span>
        </span>

        <div className="feed-body">
          <strong className="feed-title">
            {tx("Liste baştan yenilendi", "The list turned over", locale)}
          </strong>
          <p className="feed-detail num">{summaryLine}</p>
          <time className="feed-time num" dateTime={event.created_at}>
            {formatTimestampTr(event.created_at, now, locale)}
          </time>
        </div>

        <div className="feed-actions">
          <button
            type="button"
            className="btn quiet"
            onClick={onOpenRecords}
          >
            {tx("Kayıtları gör", "View records", locale)}
          </button>
        </div>
      </div>
    </li>
  );
}

function renderManualRebaselineEvent(
  event: ChangeEventDTO,
  locale: Locale,
  now?: Date,
): ReactNode {
  const { archivedCount, newBaselineCount } =
    parseManualRebaselineCounts(event);
  const summaryLine =
    locale === "en"
      ? `${formatCount(archivedCount, locale)} previous records archived, ${formatCount(newBaselineCount, locale)} records saved as the new baseline.`
      : `${formatCount(archivedCount, locale)} eski kayıt arşivlendi, ${formatCount(newBaselineCount, locale)} kayıt yeni başlangıç noktası olarak kaydedildi.`;

  return (
    <li
      key={event.event_id}
      className="feed-item feed-item--rebaseline"
      data-event-id={event.event_id}
      data-event-kind="manual-rebaseline"
    >
      <div className="feed-row feed-rebaseline-row">
        <span className="feed-kind feed-kind--info">
          <FlagIcon />
          <span>{tx("Bilgi", "Info", locale)}</span>
        </span>

        <div className="feed-body">
          <strong className="feed-title">
            {tx("Başlangıç listesi yenilendi", "Baseline refreshed", locale)}
          </strong>
          <p className="feed-detail num">{summaryLine}</p>
        </div>

        <time className="feed-time num" dateTime={event.created_at}>
          {formatTimestampTr(event.created_at, now, locale)}
        </time>
      </div>
    </li>
  );
}

function renderIncidentEvent(
  event: ChangeEventDTO,
  locale: Locale,
  now?: Date,
): ReactNode {
  const reason = getIncidentReason(event);
  if (reason === "manual_rebaseline") {
    return renderManualRebaselineEvent(event, locale, now);
  }

  // p6 / D1: Never render raw English/LLM diagnostic `after.detail` for repair incidents.
  const isRepairIncident =
    reason === "repair_exhausted" || reason === "repair_budget_exhausted";
  const detailText = isRepairIncident
    ? null
    : sanitizeSingleLineDetail(event.after?.["detail"]);

  let heading: string;
  let description: string;

  switch (reason) {
    case "key_drift":
      heading = tx(
        "Sitedeki tüm kayıt kimlikleri birden değişti.",
        "All record identifiers on the site changed at once.",
        locale,
      );
      description = tx(
        "İçerik aynı göründüğü için bunu toplu kalkış/ekleme saymadık; değişiklikler uygulanmadı ve bildirim gitmedi. Önceki kayıtlar korunuyor. Site eski kimliklere döndüğünde bir sonraki kontrol kaynağı yeniden sağlıklı yapar; kimlikler kalıcı olarak değiştiyse güncel listeyi yeni başlangıç noktası olarak kaydedebilirsiniz.",
        "Because the content looks the same, we did not treat this as a bulk removal or addition; changes were not applied and no alert was sent. Previous records are preserved. If the site returns to its old identifiers, the next check will mark the source healthy again; if the change is permanent, you can save the current list as a new baseline.",
        locale,
      );
      break;
    case "consecutive_suspect_escalation": {
      const escalationCount =
        getPositiveSafeInt(event.after?.["consecutive_suspect_runs"]) ??
        DEFAULT_SUSPECT_ESCALATION_THRESHOLD;
      heading =
        locale === "en"
          ? `No valid records were retrieved in ${formatCount(escalationCount, locale)} consecutive uncertain checks.`
          : `Üst üste ${formatCount(escalationCount, locale)} şüpheli kontrolde geçerli kayıt alınamadı.`;
      description = tx(
        'Kaynak "İlgilenmeniz gerekiyor" durumuna geçti. Fark hesaplaması atlandı ve bildirim gönderilmedi; önceki kayıtlar korunuyor. Sayfa beklenen yapıya döndüğünde bir sonraki kontrol kaynağı yeniden Sağlıklı yapar.',
        'The source moved to "Needs attention". Diffing was skipped and no alert was sent; previous records are preserved. Once the page returns to its expected structure, the next check will mark the source Healthy again.',
        locale,
      );
      break;
    }
    case "empty_streak": {
      const emptyHours = getPositiveSafeInt(event.after?.["hours"]) ?? 72;
      heading =
        locale === "en"
          ? `The page has been empty for ${formatCount(emptyHours, locale)} hours.`
          : `Sayfa ${formatCount(emptyHours, locale)} saattir boş.`;
      description = tx(
        'Bu kaynakta daha önce kayıt vardı. Liste gerçekten boş olabilir ya da site değişmiş olabilir; sayfayı açıp kontrol edin. Kayıtlar yeniden göründüğünde kaynak kendiliğinden Sağlıklı durumuna döner.',
        "This source used to have records. The list may really be empty, or the site may have changed; open the page to check. When records appear again, the source returns to Healthy on its own.",
        locale,
      );
      break;
    }
    case "repair_exhausted":
      heading = tx(
        "Otomatik onarım tamamlanamadı.",
        "Automatic repair could not finish.",
        locale,
      );
      description = tx(
        'Çıkarıcı otomatik onarım denemelerinde düzeltilemediği için kaynak "İlgilenmeniz gerekiyor" durumuna geçti. Fark hesaplaması atlandı ve bildirim gönderilmedi; önceki kayıtlar korunuyor.',
        'The extractor could not be repaired automatically, so the source moved to "Needs attention". Diffing was skipped and no alert was sent; previous records are preserved.',
        locale,
      );
      break;
    case "repair_budget_exhausted":
      heading = tx(
        "Günlük otomatik onarım sınırına ulaşıldı.",
        "Daily automatic repair limit reached.",
        locale,
      );
      description = tx(
        'Günlük onarım hakkı dolduğu için yeni otomatik onarım başlatılmadı ve kaynak "İlgilenmeniz gerekiyor" durumuna geçti. Önceki kayıtlar korunuyor.',
        'No new automatic repair was started because the daily limit was reached, and the source moved to "Needs attention". Previous records are preserved.',
        locale,
      );
      break;
    case "unknown":
      heading = tx(
        "Bu kaynak ilgilenmenizi gerektiriyor.",
        "This source needs your attention.",
        locale,
      );
      description = tx(
        "Son kontrolde beklenen kayıtlar doğrulanamadığı için değişiklikler uygulanmadı; önceki kayıtlar korunuyor. Sayfa beklenen yapıya döndüğünde bir sonraki kontrol kaynağı yeniden Sağlıklı yapar.",
        "Expected records could not be verified on the latest check, so changes were not applied and previous records are preserved. Once the page returns to its expected structure, the next check will mark the source Healthy again.",
        locale,
      );
      break;
  }

  return (
    <li
      key={event.event_id}
      className="feed-item feed-item--incident"
      data-event-id={event.event_id}
      data-event-kind="incident"
      data-incident-reason={reason}
    >
      <div className="feed-row feed-incident-row">
        <span className="feed-kind feed-kind--incident">
          <AlertOctagonIcon />
          <span>{tx("Olay", "Incident", locale)}</span>
        </span>

        <div className="feed-body">
          <p className="feed-incident-copy">
            <strong className="feed-title">{heading}</strong> {description}
          </p>
          {detailText !== null ? (
            <code className="feed-incident-detail">{detailText}</code>
          ) : null}
        </div>

        <time className="feed-time num" dateTime={event.created_at}>
          {formatTimestampTr(event.created_at, now, locale)}
        </time>
      </div>
    </li>
  );
}

function renderLoadMoreControl(
  hasMore: boolean,
  isLoadingMore: boolean,
  onLoadMore: (() => void) | undefined,
  locale: Locale,
): ReactNode | null {
  if (!hasMore || onLoadMore === undefined) {
    return null;
  }

  return (
    <div className="feed-footer">
      <div className="load-more">
        <button
          type="button"
          className="btn quiet"
          onClick={onLoadMore}
          disabled={isLoadingMore}
          aria-busy={isLoadingMore}
        >
          {isLoadingMore
            ? tx("Yükleniyor…", "Loading…", locale)
            : tx("Daha fazla yükle", "Load more", locale)}
        </button>
      </div>
    </div>
  );
}

/**
 * The summary written for one check. A host-made one only restates the counts listed below it,
 * so it is left out.
 */
function renderGroupBrief(brief: BriefDTO | undefined, locale: Locale): ReactNode {
  if (brief === undefined) {
    return null;
  }
  if (brief.status === "pending") {
    return (
      <p className="feed-brief-pending" role="status">
        {tx("Kısa özet hazırlanıyor…", "Writing a short summary…", locale)}
      </p>
    );
  }
  if (formatBriefProvenance(brief, locale).tone !== "llm") {
    return null;
  }
  const headline = brief.headline.trim();
  const summary = brief.summary.trim();
  return (
    <div className="feed-brief" data-brief-id={brief.brief_id}>
      {headline.length > 0 ? <p className="feed-brief-headline">{headline}</p> : null}
      {summary.length > 0 ? (
        <BriefSummary text={summary} className="feed-brief-summary" />
      ) : null}
    </div>
  );
}

export function ChangeFeed({
  detail,
  events,
  records,
  onOpenRecords,
  hasMore = false,
  isLoadingMore = false,
  onLoadMore,
  sourceRadarId,
  feedbackByKey,
  feedbackBusy = false,
  onSubmitFeedback,
  onDeleteFeedback,
  briefs = [],
  now,
}: ChangeFeedProps) {
  const { locale } = useLocale();
  const feedbackContext: ChangeFeedFeedbackContext | null =
    feedbackByKey !== undefined &&
    onSubmitFeedback !== undefined &&
    onDeleteFeedback !== undefined
      ? {
          sourceRadarId: sourceRadarId ?? detail.radar_id ?? null,
          feedbackByKey,
          feedbackBusy,
          onSubmitFeedback,
          onDeleteFeedback,
        }
      : null;
  const loadMoreControl = renderLoadMoreControl(
    hasMore,
    isLoadingMore,
    onLoadMore,
    locale,
  );

  if (events.length === 0) {
    if (detail.baseline_established) {
      return (
        <section
          className="feed"
          aria-label={tx("Değişiklik akışı", "Change feed", locale)}
        >
          <div className="empty-state feed-empty" data-empty="silent-baseline">
            <span className="empty-state-icon">
              <FlagIcon />
            </span>
            <p className="empty-state-body">
              {locale === "en" ? (
                <>
                  <strong>No changes yet.</strong> The initial check saved{" "}
                  <span className="num">
                    {formatCount(detail.active_record_count, locale)}
                  </span>{" "}
                  records as the baseline without sending an alert. Any future
                  changes will appear here.
                </>
              ) : (
                <>
                  <strong>Henüz değişiklik yok.</strong> İlk kontrolde{" "}
                  <span className="num">
                    {formatCount(detail.active_record_count, locale)}
                  </span>{" "}
                  kayıt başlangıç listesi olarak kaydedildi ve bildirim
                  gönderilmedi. Bundan sonra değişen her şey burada görünür.
                </>
              )}
            </p>
          </div>
          {loadMoreControl}
        </section>
      );
    }

    const hasRunBefore =
      typeof detail.last_run_at === "string" &&
      detail.last_run_at.trim().length > 0;

    return (
      <section
        className="feed"
        aria-label={tx("Değişiklik akışı", "Change feed", locale)}
      >
        <div className="empty-state feed-empty" data-empty="pre-first-run">
          <span className="empty-state-icon">
            <InboxIcon />
          </span>
          <p className="empty-state-body">
            {hasRunBefore ? (
              locale === "en" ? (
                <>
                  <strong>Baseline not created yet.</strong> The first
                  successful check saves the initial list silently; changes will
                  appear here on subsequent checks.
                </>
              ) : (
                <>
                  <strong>Başlangıç listesi henüz oluşmadı.</strong> İlk
                  başarılı kontrol başlangıç listesini sessizce kaydeder;
                  değişiklikler sonraki kontrollerden itibaren burada görünür.
                </>
              )
            ) : locale === "en" ? (
              <>
                <strong>Not checked yet.</strong> The first check saves the
                initial list silently; changes will appear here after the first
                check.
              </>
            ) : (
              <>
                <strong>Henüz kontrol yapılmadı.</strong> İlk kontrol başlangıç
                listesini sessizce kaydeder; değişiklikler ilk kontrolden sonra
                burada görünür.
              </>
            )}
          </p>
        </div>
        {loadMoreControl}
      </section>
    );
  }

  const columns = deriveTableColumns(
    detail.record_schema,
    detail.record_key,
    locale,
  );
  const schemaFieldMap = new Map<string, FieldDef>();
  for (const field of detail.record_schema?.fields ?? []) {
    schemaFieldMap.set(field.name, field);
  }

  const recordsByKey = new Map<string, RecordDTO>();
  if (records !== undefined) {
    for (const record of records) {
      recordsByKey.set(record.record_key, record);
    }
  }

  const groups = groupEventsByRun(events);
  const briefsByRun = new Map<string, BriefDTO>();
  for (const brief of briefs) {
    if (brief.run_id !== null && brief.run_id !== undefined && !briefsByRun.has(brief.run_id)) {
      briefsByRun.set(brief.run_id, brief);
    }
  }

  return (
    <section
      className="feed"
      aria-label={tx("Değişiklik akışı", "Change feed", locale)}
    >
      {groups.map((group) => (
        <div
          key={group.runId}
          className="feed-group"
          data-run-id={group.runId}
        >
          <h3 className="feed-group-head">
            <time className="feed-group-time num" dateTime={group.createdAt}>
              {formatRunHeadingTimestamp(group.createdAt, now, locale)}
            </time>
            <span className="feed-group-meta num">
              {getGroupMetaLabel(group, locale)}
            </span>
          </h3>
          {renderGroupBrief(briefsByRun.get(group.runId), locale)}

          <ul className="feed-list">
            {group.events.map((event) => {
              switch (event.kind) {
                case "new":
                case "changed":
                case "gone":
                  return renderRecordEvent(
                    event,
                    columns,
                    schemaFieldMap,
                    recordsByKey,
                    feedbackContext,
                    briefsByRun
                      .get(group.runId)
                      ?.items.find((item) => item.record_key === event.record_key)
                      ?.reason.trim() || null,
                    locale,
                    now,
                  );
                case "bulk_summary":
                  return renderBulkSummaryEvent(
                    event,
                    onOpenRecords,
                    locale,
                    now,
                  );
                case "incident":
                  return renderIncidentEvent(event, locale, now);
              }
            })}
          </ul>
        </div>
      ))}

      {loadMoreControl}
    </section>
  );
}
