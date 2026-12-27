import type { components } from "../api/generated";
import type { ConnectionStatus } from "../api/sseClient";
import { getActiveLocale, tx, type Locale } from "../i18n";
import {
  areTimestampsSameRun,
  compareTimestampsDesc,
  formatFieldValue,
  isSafeHttpUrl,
  parseUtcTimestampParts,
} from "./format";

export { isSafeHttpUrl };

export type SourceSummaryDTO = components["schemas"]["SourceSummaryDTO"];
export type SourceDetailDTO = components["schemas"]["SourceDetailDTO"];
export type LatestRunSummaryDTO = components["schemas"]["LatestRunSummaryDTO"];
export type RecordDTO = components["schemas"]["RecordDTO"];
export type ChangeEventDTO = components["schemas"]["ChangeEventDTO"];
export type RecordSchema = components["schemas"]["RecordSchema"];
export type FieldDef = components["schemas"]["FieldDef"];
export type HealthState = SourceDetailDTO["health_state"];
export type FetchTier = NonNullable<SourceDetailDTO["fetch_tier"]>;
export type BriefDTO = components["schemas"]["BriefDTO"];
export type AlertDTO = components["schemas"]["AlertDTO"];
export type AlertSeverity = AlertDTO["severity"];
export type BriefStatus = BriefDTO["status"];

export const DEFAULT_SUSPECT_ESCALATION_THRESHOLD = 3;

const KNOWN_FIELD_LABELS: Record<Locale, Readonly<Record<string, string>>> = {
  tr: {
    id: "Kimlik",
    title: "Başlık",
    deadline: "Son başvuru",
    stipend: "Tutar",
    url: "Bağlantı",
    score: "Puan",
    date: "Tarih",
    time: "Saat",
    price: "Fiyat",
    author: "Yazar",
    category: "Kategori",
    location: "Konum",
    description: "Açıklama",
    summary: "Özet",
    status: "Durum",
  },
  en: {
    id: "ID",
    title: "Title",
    deadline: "Deadline",
    stipend: "Stipend",
    url: "Link",
  },
};

export interface TableColumn {
  readonly name: string;
  readonly label: string;
  readonly field: FieldDef;
  readonly align: "left" | "right";
}

export interface DerivedTableColumns {
  readonly titleField: FieldDef | null;
  readonly titleLabel: string;
  readonly urlField: FieldDef | null;
  readonly columns: readonly TableColumn[];
  readonly allTrackedFields: readonly FieldDef[];
}

export type RecordDiffKind = "new" | "changed" | "gone";

export interface RecordLatestDiff {
  readonly kind: RecordDiffKind;
  readonly event: ChangeEventDTO;
  readonly changedFields: readonly string[];
  readonly before: Readonly<Record<string, unknown>> | null;
  readonly after: Readonly<Record<string, unknown>> | null;
}

export interface LatestRunDiffSummary {
  readonly newCount: number;
  readonly changedCount: number;
  readonly goneCount: number;
  readonly total: number;
}

export interface LatestRunDiffs {
  readonly isFromLatestRun: boolean;
  readonly latestRunId: string | null;
  readonly latestChangeAt: string | null;
  readonly byRecordKey: Readonly<Record<string, RecordLatestDiff>>;
  readonly summary: LatestRunDiffSummary;
  readonly latestIncident: ChangeEventDTO | null;
  readonly latestIncidentFromLatestRun: boolean;
  readonly latestBulkSummary: ChangeEventDTO | null;
  readonly latestBulkSummaryFromLatestRun: boolean;
}

export type RecordsFilterMode = "all" | "changed" | "gone";

export interface FilterRecordsOptions {
  readonly query: string;
  readonly filter: RecordsFilterMode;
  readonly latestRunDiffs: LatestRunDiffs;
  readonly schema?: RecordSchema | null;
}

export interface RunEventGroup {
  readonly runId: string;
  readonly createdAt: string;
  readonly events: readonly ChangeEventDTO[];
}

export type IncidentReason =
  | "key_drift"
  | "consecutive_suspect_escalation"
  | "empty_streak"
  | "repair_exhausted"
  | "repair_budget_exhausted"
  | "manual_rebaseline"
  | "unknown";

export type ActiveIncidentReason = Exclude<
  IncidentReason,
  "manual_rebaseline"
>;

export interface ManualRebaselineCounts {
  readonly archivedCount: number;
  readonly newBaselineCount: number;
}

export interface BulkSummaryCounts {
  readonly newCount: number;
  readonly goneCount: number;
  readonly changedCount: number;
}

export interface BulkSummaryInfo extends BulkSummaryCounts {
  readonly event: ChangeEventDTO;
}

export interface RunFailureInfo {
  readonly status: "fetch_error" | "interrupted" | "sandbox_unavailable";
  readonly errorMessage: string | null;
}

export interface OperationalIncidentInfo {
  readonly event: ChangeEventDTO | null;
  readonly reason: ActiveIncidentReason;
}

export type SourceStateKind =
  | "key_drift"
  | "consecutive_suspect_escalation"
  | "confirmed_drift"
  | "repairing"
  | "probation"
  | "suspect"
  | "fetch_error"
  | "interrupted"
  | "sandbox_unavailable"
  | "bulk_rotation"
  | "silent_baseline"
  | "pre_first_run"
  | "healthy";

export type OperationalStateKind = "sse_disconnected" | SourceStateKind;

export interface SourceOperationalState {
  readonly kind: OperationalStateKind;
  readonly sourceState: SourceStateKind;
  readonly sseStatus: ConnectionStatus;
  readonly isSseDisconnected: boolean;
  readonly healthState: HealthState;
  readonly isStale: boolean;
  readonly isPreFirstRun: boolean;
  readonly isSilentBaseline: boolean;
  readonly consecutiveSuspectRuns: number;
  readonly suspectEscalationThreshold: number;
  readonly lastHealthyAt: string | null;
  readonly lastRunAt: string | null;
  readonly runFailure: RunFailureInfo | null;
  readonly incident: OperationalIncidentInfo | null;
  readonly bulkSummary: BulkSummaryInfo | null;
}

function isNonNegativeSafeInt(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

function normalizeSearch(
  text: string,
  locale: Locale = getActiveLocale(),
): string {
  return text
    .normalize("NFC")
    .toLocaleLowerCase(locale === "en" ? "en-US" : "tr-TR");
}

function isKeyDriftErrorMessage(message: string | null | undefined): boolean {
  if (typeof message !== "string") {
    return false;
  }
  return message.trim().toLowerCase().startsWith("key_drift");
}

/**
 * Resolves display label for a schema field: prefers non-blank FieldDef.label (m3),
 * then falls back to known locale labels and humanized snake_case identifiers.
 */
export function getFieldLabel(
  fieldOrName: string | FieldDef,
  locale: Locale = getActiveLocale(),
): string {
  let fieldName: string;
  if (typeof fieldOrName === "string") {
    fieldName = fieldOrName;
  } else {
    if (
      typeof fieldOrName.label === "string" &&
      fieldOrName.label.trim().length > 0 &&
      // "Score" for `score` is the field name again, not a label someone chose.
      !(
        KNOWN_FIELD_LABELS[locale][fieldOrName.name] !== undefined &&
        fieldOrName.label.trim().toLowerCase() ===
          fieldOrName.name.replace(/[_-]+/g, " ").toLowerCase()
      )
    ) {
      return fieldOrName.label.trim();
    }
    fieldName = fieldOrName.name;
  }

  const known = KNOWN_FIELD_LABELS[locale][fieldName];
  if (known !== undefined) {
    return known;
  }

  const words = fieldName
    .trim()
    .replace(/[_-]+/g, " ")
    .replace(/\s+/g, " ");
  if (words.length === 0) {
    return fieldName;
  }
  return words.charAt(0).toUpperCase() + words.slice(1);
}

/** Comma-list style fields (tags, categories) make poor row titles; prefer the record key. */
const NAME_LIKE_FIELD_NAME = /(?:^|_)(?:name|title|ad|adi|isim|baslik)$/i;
const LIST_LIKE_FIELD_NAME =
  /^(?:tags?|labels?|categor(?:y|ies)|keywords?|topics?|etiket(?:ler)?|kategori(?:ler)?)$/i;

/**
 * Derives schema-driven primary title, external URL action, and tracked display columns.
 * Fields with track_changes === false (e.g., views_text) and recordKey fields are excluded from display columns.
 */
export function deriveTableColumns(
  schema: RecordSchema | null | undefined,
  recordKey: readonly string[],
  locale: Locale = getActiveLocale(),
): DerivedTableColumns {
  if (schema === null || schema === undefined) {
    return {
      titleField: null,
      titleLabel: tx("Başlık", "Title", locale),
      urlField: null,
      columns: [],
      allTrackedFields: [],
    };
  }

  const keySet = new Set(recordKey);
  const trackedFields = schema.fields.filter((field) => field.track_changes);

  const keyTexts = trackedFields.filter(
    (field) =>
      field.type === "str" && keySet.has(field.name) && !LIST_LIKE_FIELD_NAME.test(field.name),
  );
  // Records known by their name ("exam_name") are titled by it, not by the next text beside it.
  const keyName = keyTexts.find((field) => NAME_LIKE_FIELD_NAME.test(field.name)) ?? null;
  // A key made of several fields ("name date") reads badly as a title; its text part reads well.
  const keyTitle = keyName ?? (keySet.size > 1 ? (keyTexts[0] ?? null) : null);

  const titleField =
    trackedFields.find(
      (field) =>
        field.name === "title" &&
        field.type !== "url" &&
        !keySet.has(field.name),
    ) ??
    keyName ??
    trackedFields.find(
      (field) =>
        field.type === "str" &&
        !keySet.has(field.name) &&
        !LIST_LIKE_FIELD_NAME.test(field.name),
    ) ??
    trackedFields.find(
      (field) => field.name === "title" && field.type !== "url",
    ) ??
    keyTitle;

  const urlField =
    trackedFields.find(
      (field) => field.type === "url" && !keySet.has(field.name),
    ) ??
    trackedFields.find((field) => field.type === "url") ??
    null;

  const columns: TableColumn[] = [];
  for (const field of trackedFields) {
    // Once the key's text is the title, its other parts have no other place to be read.
    const saidByKey = keySet.has(field.name) && (keyTitle === null || titleField !== keyTitle);
    if (
      saidByKey ||
      field.name === titleField?.name ||
      field.name === urlField?.name
    ) {
      continue;
    }
    columns.push({
      name: field.name,
      label: getFieldLabel(field, locale),
      field,
      align:
        field.type === "int" || field.type === "float" ? "right" : "left",
    });
  }

  return {
    titleField,
    titleLabel:
      titleField !== null
        ? getFieldLabel(titleField, locale)
        : tx("Başlık", "Title", locale),
    urlField,
    columns,
    allTrackedFields: trackedFields,
  };
}

/**
 * Returns the primary display title for a record, falling back to record_key.
 */
export function getRecordTitle(
  record: RecordDTO,
  titleField: FieldDef | null,
): string {
  if (titleField !== null) {
    const rawTitle = record.data[titleField.name];
    if (typeof rawTitle === "string" && rawTitle.trim().length > 0) {
      return rawTitle.trim();
    }
  }

  return record.record_key;
}

/** A key that starts with the title says nothing new; pages differ in how they space the same words. */
export function keyRepeatsTitle(recordKey: string, title: string): boolean {
  const plain = (text: string): string => text.replace(/\s+/g, " ").trim();
  return plain(recordKey).startsWith(plain(title));
}

/**
 * Returns a validated http(s) URL for a record's URL field, or null if absent or unsafe.
 */
export function getRecordUrl(
  record: RecordDTO,
  urlField: FieldDef | null,
): string | null {
  if (urlField === null) {
    return null;
  }
  const rawUrl = record.data[urlField.name];
  return isSafeHttpUrl(rawUrl) ? rawUrl : null;
}

/**
 * Groups change events by run_id in newest-first chronological order.
 */
export function groupEventsByRun(
  events: readonly ChangeEventDTO[],
): RunEventGroup[] {
  if (events.length === 0) {
    return [];
  }

  interface MutableRunGroup {
    readonly runId: string;
    createdAt: string;
    readonly firstIndex: number;
    readonly events: ChangeEventDTO[];
  }

  const byRunId = new Map<string, MutableRunGroup>();

  for (let index = 0; index < events.length; index += 1) {
    const event = events[index];
    if (event === undefined) {
      continue;
    }
    const existing = byRunId.get(event.run_id);
    if (existing === undefined) {
      byRunId.set(event.run_id, {
        runId: event.run_id,
        createdAt: event.created_at,
        firstIndex: index,
        events: [event],
      });
    } else {
      existing.events.push(event);
      if (compareTimestampsDesc(event.created_at, existing.createdAt) < 0) {
        existing.createdAt = event.created_at;
      }
    }
  }

  const sorted = Array.from(byRunId.values()).sort((left, right) => {
    const tsOrder = compareTimestampsDesc(left.createdAt, right.createdAt);
    if (tsOrder !== 0) {
      return tsOrder;
    }
    return left.firstIndex - right.firstIndex;
  });

  return sorted.map((group) => ({
    runId: group.runId,
    createdAt: group.createdAt,
    events: group.events,
  }));
}

/**
 * Extracts normalized reason from an incident ChangeEventDTO.
 */
export function getIncidentReason(event: ChangeEventDTO): IncidentReason {
  const rawReason = event.after?.["reason"];
  if (rawReason === "key_drift") {
    return "key_drift";
  }
  if (rawReason === "consecutive_suspect_escalation") {
    return "consecutive_suspect_escalation";
  }
  if (rawReason === "empty_streak") {
    return "empty_streak";
  }
  if (rawReason === "repair_exhausted") {
    return "repair_exhausted";
  }
  if (rawReason === "repair_budget_exhausted") {
    return "repair_budget_exhausted";
  }
  if (rawReason === "manual_rebaseline") {
    return "manual_rebaseline";
  }
  return "unknown";
}

/**
 * Extracts optional trigger_reason metadata recorded on a repair incident event (W1).
 */
export function getIncidentTriggerReason(event: ChangeEventDTO): string | null {
  const rawTrigger = event.after?.["trigger_reason"];
  return typeof rawTrigger === "string" && rawTrigger.trim().length > 0
    ? rawTrigger.trim()
    : null;
}

/**
 * Extracts validated archived/new counts from a manual_rebaseline audit event.
 */
export function parseManualRebaselineCounts(
  event: ChangeEventDTO,
): ManualRebaselineCounts {
  const rawArchived = event.after?.["archived_count"];
  const rawNewBaseline = event.after?.["new_baseline_count"];

  return {
    archivedCount: isNonNegativeSafeInt(rawArchived) ? rawArchived : 0,
    newBaselineCount: isNonNegativeSafeInt(rawNewBaseline) ? rawNewBaseline : 0,
  };
}

/**
 * Returns the newest operational incident event created at or after lastHealthyAt,
 * explicitly excluding non-actionable manual_rebaseline audit rows (C9).
 */
export function getLatestActiveIncident(
  events: readonly ChangeEventDTO[],
  lastHealthyAt: string | null | undefined,
): ChangeEventDTO | null {
  const groups = groupEventsByRun(events);
  for (const group of groups) {
    for (const event of group.events) {
      if (
        event.kind !== "incident" ||
        getIncidentReason(event) === "manual_rebaseline"
      ) {
        continue;
      }
      if (
        lastHealthyAt === null ||
        lastHealthyAt === undefined ||
        compareTimestampsDesc(event.created_at, lastHealthyAt) <= 0
      ) {
        return event;
      }
      return null;
    }
  }
  return null;
}

/**
 * Extracts validated non-negative counts from a bulk_summary ChangeEventDTO.
 */
export function parseBulkSummaryCounts(
  event: ChangeEventDTO,
): BulkSummaryCounts {
  const rawNew = event.after?.["new_count"];
  const rawGone = event.after?.["gone_count"];
  const rawChanged = event.after?.["changed_count"];

  return {
    newCount: isNonNegativeSafeInt(rawNew) ? rawNew : 0,
    goneCount: isNonNegativeSafeInt(rawGone) ? rawGone : 0,
    changedCount: isNonNegativeSafeInt(rawChanged) ? rawChanged : 0,
  };
}

/**
 * Formats non-zero latest-run diff counts into Turkish summary parts
 * (e.g., "1 yeni · 2 değişti · 1 kaldırıldı"), or null when total is 0.
 */
export function formatLatestRunSummaryTr(
  summary: LatestRunDiffSummary,
  locale: Locale = getActiveLocale(),
): string | null {
  if (summary.total === 0) {
    return null;
  }

  const parts: string[] = [];
  if (summary.newCount > 0) {
    parts.push(`${summary.newCount} ${tx("yeni", "new", locale)}`);
  }
  if (summary.changedCount > 0) {
    parts.push(`${summary.changedCount} ${tx("değişti", "changed", locale)}`);
  }
  if (summary.goneCount > 0) {
    parts.push(`${summary.goneCount} ${tx("kaldırıldı", "gone", locale)}`);
  }

  return parts.length > 0 ? parts.join(" · ") : null;
}

/**
 * Enforces the C1 latest-run truth rule: compares the newest change-event group's
 * created_at against SourceDetailDTO.last_run_at, and honors server-computed
 * LatestRunSummaryDTO (m2) when provided:
 * - non-null serverSummary: uses authoritative server counts even when page 1 is truncated;
 * - explicit null serverSummary: enforces C1 zero summary so stale summaries never appear;
 * - undefined serverSummary: preserves backward-compatible M1b client derivation.
 */
export function deriveLatestRunDiffs(
  events: readonly ChangeEventDTO[],
  lastRunAt: string | null | undefined,
  serverSummary?: LatestRunSummaryDTO | null,
): LatestRunDiffs {
  const groups = groupEventsByRun(events);
  const newestGroup = groups[0] ?? null;

  let latestIncident: ChangeEventDTO | null = null;
  let latestBulkSummary: ChangeEventDTO | null = null;
  let latestChangeAt: string | null = null;

  for (const group of groups) {
    for (const event of group.events) {
      if (
        latestIncident === null &&
        event.kind === "incident" &&
        getIncidentReason(event) !== "manual_rebaseline"
      ) {
        latestIncident = event;
      }
      if (latestBulkSummary === null && event.kind === "bulk_summary") {
        latestBulkSummary = event;
      }
      if (
        latestChangeAt === null &&
        !event.quarantined &&
        event.kind !== "incident"
      ) {
        latestChangeAt = event.created_at;
      }
    }
  }

  const latestIncidentFromLatestRun =
    latestIncident !== null &&
    areTimestampsSameRun(latestIncident.created_at, lastRunAt);

  const latestBulkSummaryFromLatestRun =
    latestBulkSummary !== null &&
    areTimestampsSameRun(latestBulkSummary.created_at, lastRunAt);

  if (serverSummary === null) {
    return {
      isFromLatestRun: false,
      latestRunId: null,
      latestChangeAt,
      byRecordKey: {},
      summary: {
        newCount: 0,
        changedCount: 0,
        goneCount: 0,
        total: 0,
      },
      latestIncident,
      latestIncidentFromLatestRun,
      latestBulkSummary,
      latestBulkSummaryFromLatestRun,
    };
  }

  const groupMatchesLatestRun =
    newestGroup !== null &&
    areTimestampsSameRun(newestGroup.createdAt, lastRunAt);

  const byRecordKey: Record<string, RecordLatestDiff> = {};
  let newCount = 0;
  let changedCount = 0;
  let goneCount = 0;

  if (groupMatchesLatestRun && newestGroup !== null) {
    for (const event of newestGroup.events) {
      if (event.quarantined) {
        continue;
      }
      if (
        event.kind !== "new" &&
        event.kind !== "changed" &&
        event.kind !== "gone"
      ) {
        continue;
      }
      const recordKey = event.record_key ?? null;
      if (recordKey === null || recordKey.trim().length === 0) {
        continue;
      }
      if (Object.prototype.hasOwnProperty.call(byRecordKey, recordKey)) {
        continue;
      }

      byRecordKey[recordKey] = {
        kind: event.kind,
        event,
        changedFields: [...event.changed_fields],
        before: event.before ?? null,
        after: event.after ?? null,
      };

      if (event.kind === "new") {
        newCount += 1;
      } else if (event.kind === "changed") {
        changedCount += 1;
      } else {
        goneCount += 1;
      }
    }
  }

  if (serverSummary !== undefined) {
    const hasServerChanges = serverSummary.total_events > 0;
    const normalizedLastRunAt =
      typeof lastRunAt === "string" && lastRunAt.trim().length > 0
        ? lastRunAt
        : null;
    return {
      isFromLatestRun: hasServerChanges || groupMatchesLatestRun,
      latestRunId:
        groupMatchesLatestRun && newestGroup !== null
          ? newestGroup.runId
          : null,
      latestChangeAt: hasServerChanges
        ? (normalizedLastRunAt ?? latestChangeAt)
        : latestChangeAt,
      byRecordKey,
      summary: {
        newCount: serverSummary.new_count,
        changedCount: serverSummary.changed_count,
        goneCount: serverSummary.gone_count,
        total: serverSummary.total_events,
      },
      latestIncident,
      latestIncidentFromLatestRun,
      latestBulkSummary,
      latestBulkSummaryFromLatestRun,
    };
  }

  if (!groupMatchesLatestRun || newestGroup === null) {
    return {
      isFromLatestRun: false,
      latestRunId: null,
      latestChangeAt,
      byRecordKey: {},
      summary: {
        newCount: 0,
        changedCount: 0,
        goneCount: 0,
        total: 0,
      },
      latestIncident,
      latestIncidentFromLatestRun,
      latestBulkSummary,
      latestBulkSummaryFromLatestRun,
    };
  }

  return {
    isFromLatestRun: true,
    latestRunId: newestGroup.runId,
    latestChangeAt,
    byRecordKey,
    summary: {
      newCount,
      changedCount,
      goneCount,
      total: newCount + changedCount + goneCount,
    },
    latestIncident,
    latestIncidentFromLatestRun,
    latestBulkSummary,
    latestBulkSummaryFromLatestRun,
  };
}

function recordMatchesQuery(
  record: RecordDTO,
  normalizedQuery: string,
  schema?: RecordSchema | null,
): boolean {
  if (normalizeSearch(record.record_key).includes(normalizedQuery)) {
    return true;
  }

  if (schema !== undefined && schema !== null) {
    for (const field of schema.fields) {
      if (!field.track_changes) {
        continue;
      }
      const rawValue = record.data[field.name];
      if (rawValue === null || rawValue === undefined) {
        continue;
      }
      const rawStr =
        typeof rawValue === "string" ? rawValue : String(rawValue);
      if (normalizeSearch(rawStr).includes(normalizedQuery)) {
        return true;
      }
      const formatted = formatFieldValue(rawValue, field);
      if (
        formatted !== "—" &&
        normalizeSearch(formatted).includes(normalizedQuery)
      ) {
        return true;
      }
    }
    return false;
  }

  for (const value of Object.values(record.data)) {
    if (
      typeof value !== "string" &&
      typeof value !== "number" &&
      typeof value !== "boolean"
    ) {
      continue;
    }
    const text = typeof value === "string" ? value : String(value);
    if (normalizeSearch(text).includes(normalizedQuery)) {
      return true;
    }
  }

  return false;
}

function isFreshlyGone(record: RecordDTO, diffs: LatestRunDiffs): boolean {
  return (
    diffs.isFromLatestRun && diffs.byRecordKey[record.record_key]?.kind === "gone"
  );
}

/**
 * Filters records by mode ("all" | "changed" | "gone") and Turkish case-insensitive search.
 * Under C1, "changed" returns [] whenever latestRunDiffs.isFromLatestRun is false.
 */
export function filterRecords(
  records: readonly RecordDTO[],
  options: FilterRecordsOptions,
): RecordDTO[] {
  const { query, filter, latestRunDiffs, schema } = options;
  const normalizedQuery = normalizeSearch(query.trim());

  return records.filter((record) => {
    if (filter === "gone") {
      if (record.status !== "gone") {
        return false;
      }
    } else if (filter === "changed") {
      if (!latestRunDiffs.isFromLatestRun) {
        return false;
      }
      const diff = latestRunDiffs.byRecordKey[record.record_key];
      if (diff === undefined || (diff.kind !== "new" && diff.kind !== "changed")) {
        return false;
      }
    } else if (record.status === "gone" && !isFreshlyGone(record, latestRunDiffs)) {
      // "All" means what is on the page now. Records that left in an earlier check stay
      // reachable through the "gone" filter instead of mixing with current ones.
      return false;
    }

    if (normalizedQuery.length === 0) {
      return true;
    }

    return recordMatchesQuery(record, normalizedQuery, schema);
  });
}

/**
 * Deterministically derives all 7 M1 operational states plus orthogonal SSE disconnect
 * and fetch_error/interrupted (n2) run-failure metadata.
 */
export function deriveSourceOperationalState(
  detail: SourceDetailDTO,
  events: readonly ChangeEventDTO[],
  sseStatus: ConnectionStatus,
): SourceOperationalState {
  const lastRunAt = detail.last_run_at ?? null;
  const lastHealthyAt = detail.last_healthy_at ?? null;
  const lastRunStatus = detail.last_run_status ?? null;
  const lastErrorMessage = detail.last_error_message ?? null;

  const latestRunDiffs = deriveLatestRunDiffs(events, lastRunAt);

  const runFailure: RunFailureInfo | null =
    lastRunStatus === "fetch_error" ||
    lastRunStatus === "interrupted" ||
    lastRunStatus === "sandbox_unavailable"
      ? {
          status: lastRunStatus,
          errorMessage: lastErrorMessage,
        }
      : null;

  const isPreFirstRun =
    !detail.baseline_established &&
    detail.active_record_count === 0 &&
    lastRunAt === null;

  const isSilentBaseline = detail.baseline_established && events.length === 0;

  let sourceState: SourceStateKind;
  let incident: OperationalIncidentInfo | null = null;
  let bulkSummary: BulkSummaryInfo | null = null;

  switch (detail.health_state) {
    case "needs_attention": {
      const activeIncident = getLatestActiveIncident(events, lastHealthyAt);
      const activeReason =
        activeIncident !== null ? getIncidentReason(activeIncident) : null;
      const incidentTrigger =
        activeIncident !== null
          ? getIncidentTriggerReason(activeIncident)
          : null;
      const isKeyDriftTriggered =
        activeReason === "key_drift" ||
        ((activeReason === "repair_exhausted" ||
          activeReason === "repair_budget_exhausted" ||
          activeReason === null) &&
          (incidentTrigger === "key_drift" ||
            detail.latest_repair_attempt?.trigger_reason === "key_drift" ||
            isKeyDriftErrorMessage(lastErrorMessage)));

      if (isKeyDriftTriggered) {
        sourceState = "key_drift";
        incident = { event: activeIncident, reason: "key_drift" };
      } else {
        const reason: ActiveIncidentReason =
          activeReason !== null && activeReason !== "manual_rebaseline"
            ? activeReason
            : isRepairExhausted(detail)
              ? "repair_exhausted"
              : "consecutive_suspect_escalation";
        sourceState = "consecutive_suspect_escalation";
        incident = { event: activeIncident, reason };
      }
      break;
    }
    case "confirmed_drift": {
      sourceState = "confirmed_drift";
      break;
    }
    case "repairing": {
      sourceState = "repairing";
      break;
    }
    case "probation": {
      sourceState = "probation";
      break;
    }
    case "suspect": {
      sourceState = "suspect";
      break;
    }
    case "healthy": {
      if (runFailure !== null) {
        sourceState = runFailure.status;
      } else if (isPreFirstRun) {
        sourceState = "pre_first_run";
      } else if (
        latestRunDiffs.latestBulkSummaryFromLatestRun &&
        latestRunDiffs.latestBulkSummary !== null
      ) {
        sourceState = "bulk_rotation";
        bulkSummary = {
          event: latestRunDiffs.latestBulkSummary,
          ...parseBulkSummaryCounts(latestRunDiffs.latestBulkSummary),
        };
      } else if (isSilentBaseline) {
        sourceState = "silent_baseline";
      } else {
        sourceState = "healthy";
      }
      break;
    }
  }

  const isSseDisconnected = sseStatus === "disconnected";
  const kind: OperationalStateKind = isSseDisconnected
    ? "sse_disconnected"
    : sourceState;

  return {
    kind,
    sourceState,
    sseStatus,
    isSseDisconnected,
    healthState: detail.health_state,
    isStale: detail.is_stale,
    isPreFirstRun,
    isSilentBaseline,
    consecutiveSuspectRuns: detail.consecutive_suspect_runs,
    suspectEscalationThreshold: DEFAULT_SUSPECT_ESCALATION_THRESHOLD,
    lastHealthyAt,
    lastRunAt,
    runFailure,
    incident,
    bulkSummary,
  };
}

export function getAcquisitionModeLabel(
  fetchTier: FetchTier | null | undefined,
  locale: Locale = getActiveLocale(),
): string | null {
  switch (fetchTier) {
    case "browser":
      return tx("Tarayıcı", "Browser", locale);
    case "pdf":
      return "PDF";
    case "static_http":
    case "feed":
    case null:
    case undefined:
      return null;
  }
}

export function isBrowserUnavailableMessage(
  message: string | null | undefined,
): boolean {
  if (typeof message !== "string") {
    return false;
  }
  return /\bbrowser_unavailable\b|browser (?:fetcher|engine|image|mode).*(?:unavailable|not configured|not built|missing)/i.test(
    message,
  );
}

export function isInvalidPdfContentTypeMessage(
  message: string | null | undefined,
): boolean {
  if (typeof message !== "string") {
    return false;
  }
  return /\binvalid_content_type\b|not a valid pdf|valid pdf document|expected pdf/i.test(
    message,
  );
}

export function isSecretBindingErrorMessage(
  message: string | null | undefined,
): boolean {
  if (typeof message !== "string") {
    return false;
  }
  return /\bsecret_binding_error\b|secret.*not found|allowed_domains|domain mismatch|cannot bind secret/i.test(
    message,
  );
}

export function getSecretBindingErrorMessage(
  locale: Locale = getActiveLocale(),
): string {
  return tx(
    "Kimlik doğrulama anahtarı bu alan adı için geçersiz veya eksik; Ayarlar → Gizli Anahtarlar bölümünden kontrol edin.",
    "The authentication secret is missing or not permitted for this domain; review it under Settings → Secrets.",
    locale,
  );
}

export function getBrowserUnavailableMessage(
  locale: Locale = getActiveLocale(),
): string {
  return tx(
    "Tarayıcı motoru şu anda kullanılamıyor. Docker çalışıyorsa tarayıcı görüntüsünü oluşturup yeniden deneyin.",
    "The browser engine is currently unavailable. Make sure Docker is running and the browser image is built, then try again.",
    locale,
  );
}

export function getInvalidPdfContentTypeMessage(
  locale: Locale = getActiveLocale(),
): string {
  return tx(
    "Hedef adres geçerli bir PDF belgesi döndürmedi.",
    "The target address did not return a valid PDF document.",
    locale,
  );
}

export function getHealthLabelTr(
  healthState: HealthState,
  locale: Locale = getActiveLocale(),
): string {
  switch (healthState) {
    case "healthy":
      return tx("Sağlıklı", "Healthy", locale);
    case "suspect":
      return tx("Şüpheli", "Suspect", locale);
    case "needs_attention":
      return tx("İlgilenmeniz gerekiyor", "Needs attention", locale);
    case "confirmed_drift":
      return tx("Kayma doğrulandı", "Layout changed", locale);
    case "repairing":
      return tx("Onarılıyor", "Repairing", locale);
    case "probation":
      return tx("İzlemede", "Monitoring", locale);
  }
}

export const MAX_REPAIR_ATTEMPTS_PER_INCIDENT = 2;

/**
 * Returns true when automatic repair has failed/exhausted for this needs_attention source.
 */
export function isRepairExhausted(
  detail: Pick<
    SourceDetailDTO,
    "health_state" | "repair_attempts_for_incident" | "latest_repair_attempt"
  >,
): boolean {
  if (detail.health_state !== "needs_attention") {
    return false;
  }
  const latestStatus = detail.latest_repair_attempt?.status ?? null;
  if (
    latestStatus === "failed" ||
    latestStatus === "exhausted" ||
    latestStatus === "rejected_shadow"
  ) {
    return true;
  }
  return detail.repair_attempts_for_incident >= MAX_REPAIR_ATTEMPTS_PER_INCIDENT;
}

/**
 * Derives the active 1..2 repair attempt index shown in the repairing banner.
 * RepairerService increments repair_attempts_for_incident atomically at claim time
 * (1 during Attempt 1, 2 during Attempt 2), so fallback uses max(1, count) without +1.
 */
export function getRepairAttemptNumber(
  detail: Pick<
    SourceDetailDTO,
    "repair_attempts_for_incident" | "latest_repair_attempt"
  >,
): number {
  const latest = detail.latest_repair_attempt ?? null;
  if (
    latest !== null &&
    latest.status === "running" &&
    latest.attempt_number >= 1 &&
    latest.attempt_number <= MAX_REPAIR_ATTEMPTS_PER_INCIDENT
  ) {
    return latest.attempt_number;
  }
  const derived = Math.max(1, detail.repair_attempts_for_incident);
  return Math.min(MAX_REPAIR_ATTEMPTS_PER_INCIDENT, derived);
}

/**
 * Returns true iff the manual "Otomatik onarımı dene" button may be rendered (C8, m8).
 */
export function canShowManualRepairButton(
  detail: Pick<SourceDetailDTO, "extractor_kind" | "health_state">,
  llmConfigured: boolean,
): boolean {
  if (!llmConfigured || detail.extractor_kind !== "code") {
    return false;
  }
  return (
    detail.health_state === "needs_attention" ||
    detail.health_state === "suspect"
  );
}

export function getConnectionStatusLabelTr(
  status: ConnectionStatus,
  locale: Locale = getActiveLocale(),
): string {
  switch (status) {
    case "connected":
      return tx("Canlı", "Live", locale);
    case "connecting":
      return tx("Bağlanıyor", "Connecting", locale);
    case "disconnected":
      return tx("Bağlantı kesildi", "Disconnected", locale);
  }
}

export type GraduationBadgeSource = Pick<
  SourceSummaryDTO,
  | "graduation_state"
  | "extractor_kind"
  | "probation_verified_runs"
  | "probation_required_runs"
  | "latest_explore_state"
> & {
  readonly active_spec_version?: number | null;
  readonly schema_locked?: boolean;
};

/**
 * Derives localized graduation badge labels per M2c D1 & strict D2:
 * "Yapay zekâsız ($0)" / "No AI ($0)" is shown ONLY when graduation_state === "scripted" AND extractor_kind === "code".
 */
export function getGraduationBadgeLabelTr(
  source: GraduationBadgeSource,
  locale: Locale = getActiveLocale(),
): string | null {
  switch (source.graduation_state) {
    case "probation":
      return `${tx("Doğrulama", "Verifying", locale)} ${source.probation_verified_runs}/${source.probation_required_runs}`;
    case "scripted":
      return source.extractor_kind === "code"
        ? tx("Yapay zekâsız ($0)", "No AI ($0)", locale)
        : null;
    case "exploring": {
      if (source.latest_explore_state === "running") {
        return tx("Sayfa inceleniyor…", "Inspecting page…", locale);
      }
      if (source.latest_explore_state === "awaiting_approval") {
        return tx("Onay bekliyor", "Awaiting approval", locale);
      }
      if (source.latest_explore_state === "failed") {
        return tx("İnceleme başarısız", "Inspection failed", locale);
      }
      if (
        source.schema_locked === true ||
        (source.schema_locked === undefined &&
          source.active_spec_version !== null &&
          source.active_spec_version !== undefined)
      ) {
        return tx("Yeniden inceleme gerekli", "Re-inspection needed", locale);
      }
      return tx("İnceleme bekleniyor", "Pending inspection", locale);
    }
  }
}

export interface BriefProvenance {
  readonly label: string;
  readonly tone: "llm" | "fallback" | "pending";
}

/**
 * Formats a schedule interval in seconds into calm copy in the active locale.
 */
export function formatScheduleInterval(
  seconds: number,
  locale: Locale = getActiveLocale(),
): string {
  if (!Number.isFinite(seconds) || seconds <= 0) {
    return "—";
  }

  const totalSeconds = Math.round(seconds);
  if (totalSeconds <= 0) {
    return "—";
  }
  const secUnit = (n: number) =>
    locale === "en" ? (n === 1 ? "second" : "seconds") : "saniye";
  const minUnit = (n: number) =>
    locale === "en" ? (n === 1 ? "minute" : "minutes") : "dakika";
  const hourUnit = (n: number) =>
    locale === "en" ? (n === 1 ? "hour" : "hours") : "saat";

  if (totalSeconds < 60) {
    return `${totalSeconds} ${secUnit(totalSeconds)}`;
  }
  if (totalSeconds % 3600 === 0) {
    const h = totalSeconds / 3600;
    return `${h} ${hourUnit(h)}`;
  }
  if (totalSeconds % 60 === 0) {
    if (totalSeconds < 3600) {
      const m = totalSeconds / 60;
      return `${m} ${minUnit(m)}`;
    }
    const hours = Math.floor(totalSeconds / 3600);
    const minutes = Math.floor((totalSeconds % 3600) / 60);
    return `${hours} ${hourUnit(hours)} ${minutes} ${minUnit(minutes)}`;
  }

  if (totalSeconds < 3600) {
    const minutes = Math.floor(totalSeconds / 60);
    const remSeconds = totalSeconds % 60;
    return `${minutes} ${minUnit(minutes)} ${remSeconds} ${secUnit(remSeconds)}`;
  }

  const hours = Math.floor(totalSeconds / 3600);
  const minutes = Math.round((totalSeconds % 3600) / 60);
  if (minutes === 60) {
    return `${hours + 1} ${hourUnit(hours + 1)}`;
  }
  return minutes > 0
    ? `${hours} ${hourUnit(hours)} ${minutes} ${minUnit(minutes)}`
    : `${hours} ${hourUnit(hours)}`;
}

/**
 * Maps BriefDTO provenance status to localized D2 labels distinguishing LLM-authored text
 * from deterministic host fallback and transient pending state.
 */
export function formatBriefProvenance(
  brief: Pick<BriefDTO, "status" | "model_used">,
  locale: Locale = getActiveLocale(),
): BriefProvenance {
  switch (brief.status) {
    case "ok":
      return { label: tx("Model özeti", "AI summary", locale), tone: "llm" };
    case "fallback_host":
      return {
        label: tx("Otomatik özet", "Auto summary", locale),
        tone: "fallback",
      };
    case "pending":
      return {
        label: tx("Özet hazırlanıyor…", "Preparing summary…", locale),
        tone: "pending",
      };
  }
}

/**
 * Formats AlertDTO severity / BriefItemScoreDTO priority in the active locale.
 */
export function formatAlertSeverity(
  severity: AlertDTO["severity"],
  locale: Locale = getActiveLocale(),
): string {
  switch (severity) {
    case "high":
      return tx("Yüksek", "High", locale);
    case "medium":
      return tx("Orta", "Medium", locale);
    case "low":
      return tx("Düşük", "Low", locale);
  }
}

/**
 * Formats an upcoming next_run_at ISO timestamp as a calm relative time
 * (e.g., "Yakında" / "Soon", "12 dk sonra" / "in 12 min", "2 saat sonra" / "in 2 hr").
 */
export function formatRelativeSchedule(
  iso: string | null | undefined,
  now?: Date,
  locale: Locale = getActiveLocale(),
): string {
  if (typeof iso !== "string") {
    return "—";
  }
  const trimmed = iso.trim();
  if (trimmed.length === 0) {
    return "—";
  }

  const utcParts = parseUtcTimestampParts(trimmed);
  const targetMs =
    utcParts !== null ? utcParts.epochMs : Date.parse(trimmed);
  if (!Number.isFinite(targetMs)) {
    return "—";
  }

  const referenceMs = (now ?? new Date()).getTime();
  const diffMs = targetMs - referenceMs;

  if (diffMs <= 60_000) {
    return tx("Yakında", "Soon", locale);
  }

  if (diffMs < 3_600_000) {
    const minutes = Math.round(diffMs / 60_000);
    if (minutes >= 60) {
      return tx("1 saat sonra", "in 1 hr", locale);
    }
    const clamped = Math.max(1, minutes);
    return locale === "en" ? `in ${clamped} min` : `${clamped} dk sonra`;
  }

  if (diffMs < 86_400_000) {
    const hours = Math.round(diffMs / 3_600_000);
    if (hours >= 24) {
      return tx("1 gün sonra", "in 1 day", locale);
    }
    const clamped = Math.max(1, hours);
    return locale === "en" ? `in ${clamped} hr` : `${clamped} saat sonra`;
  }

  const days = Math.max(1, Math.round(diffMs / 86_400_000));
  return locale === "en"
    ? `in ${days} ${days === 1 ? "day" : "days"}`
    : `${days} gün sonra`;
}

function normalizeErrorDetail(detail: string | null | undefined): string {
  return typeof detail === "string"
    ? detail
        .replace(/[\u0000-\u001F\u007F]+/g, " ")
        .replace(/\s+/g, " ")
        .trim()
    : "";
}

/**
 * Localizes backend English API/network error details into calm UI copy in the active locale.
 * Scoped strictly to general API errors (M4a-1 m2 / Opus W3): rebaseline-only and
 * repair-only rules live in formatRebaselineErrorMessage and formatRepairErrorMessage.
 */
export function localizeApiErrorDetailTr(
  status: number | null,
  detail: string | null | undefined,
  fallback: string,
  locale: Locale = getActiveLocale(),
): string {
  const normalized = normalizeErrorDetail(detail);

  if (normalized.length > 0) {
    if (/radar batch run is already in progress/i.test(normalized)) {
      return tx(
        "Bu grup için kontrol zaten sürüyor.",
        "A check is already running for this group.",
        locale,
      );
    }
    if (
      /cannot modify radar .* while a batch run is in progress/i.test(
        normalized,
      )
    ) {
      return tx(
        "Toplu kontrol sürerken grup düzenlenemez.",
        "Cannot edit this group while a batch check is running.",
        locale,
      );
    }
    if (
      /cannot delete radar .* while a batch run is in progress/i.test(
        normalized,
      )
    ) {
      return tx(
        "Toplu kontrol sürerken grup silinemez.",
        "Cannot delete this group while a batch check is running.",
        locale,
      );
    }
    if (
      /cannot (?:detach|reassign|move|assign|change).*batch run|while radar .* has an active batch run/i.test(
        normalized,
      )
    ) {
      return tx(
        "İlgili grupta toplu kontrol sürerken kaynak üyeliği değiştirilemez.",
        "Cannot change source membership while the group has an active check.",
        locale,
      );
    }
    if (/run (?:is )?already in progress/i.test(normalized)) {
      return tx(
        "Bu kaynak için kontrol zaten sürüyor.",
        "A check is already running for this source.",
        locale,
      );
    }
    if (
      /\b(?:confirmed_drift|repairing)\b|repair is (?:already )?(?:active|in progress)/i.test(
        normalized,
      )
    ) {
      return tx(
        "Otomatik onarım sürerken bu işlem başlatılamaz; işlem tamamlanınca yeniden deneyin.",
        "Cannot start this action while automatic repair is running; try again once it finishes.",
        locale,
      );
    }
    if (/radar not found/i.test(normalized)) {
      return tx("Seçili grup bulunamadı.", "Selected group was not found.", locale);
    }
    if (/source not found/i.test(normalized)) {
      return tx(
        "Seçili kaynak bulunamadı.",
        "Selected source was not found.",
        locale,
      );
    }
    if (/alert not found/i.test(normalized)) {
      return tx("Uyarı artık mevcut değil.", "Alert no longer exists.", locale);
    }
    if (/feedback not found/i.test(normalized)) {
      return tx(
        "Geri bildirim kaydı bulunamadı.",
        "Feedback entry was not found.",
        locale,
      );
    }
    if (
      /(?:brief|changeevent|change event|record) not found/i.test(normalized)
    ) {
      return tx(
        "İlgili kayıt artık mevcut değil.",
        "The requested item no longer exists.",
        locale,
      );
    }
    if (/\bcursor\b/i.test(normalized)) {
      return tx(
        "Sayfa bilgisi geçersiz; liste yenilenerek tekrar denenebilir.",
        "Pagination cursor is invalid; refresh the list and try again.",
        locale,
      );
    }
    if (
      /(?:database|radar batch service|run orchestrator) is not initialized/i.test(
        normalized,
      )
    ) {
      return tx(
        "Yerel servis henüz hazır değil; biraz sonra yeniden deneyin.",
        "Local service is still starting up; please try again shortly.",
        locale,
      );
    }
    if (isBrowserUnavailableMessage(normalized)) {
      return getBrowserUnavailableMessage(locale);
    }
    if (isInvalidPdfContentTypeMessage(normalized)) {
      return getInvalidPdfContentTypeMessage(locale);
    }
    if (/\bsandbox\b|sandbox_unavailable/i.test(normalized)) {
      return tx(
        "Çıkarıcı ortamı şu anda kullanılamıyor; mevcut kayıtlar korundu.",
        "Extractor runtime is currently unavailable; existing records were kept.",
        locale,
      );
    }
    if (/failed to fetch|networkerror|load failed/i.test(normalized)) {
      return tx(
        "Yerel sunucuya ulaşılamadı; bağlantıyı kontrol edin.",
        "Could not reach the local server; check your connection.",
        locale,
      );
    }
  }

  if (status === 409) {
    return tx(
      "İşlem başka bir kontrolle çakıştı; bitince yeniden deneyin.",
      "Action conflicted with another running check; try again once it finishes.",
      locale,
    );
  }
  if (status === 404) {
    return tx(
      "İstenen kayıt bulunamadı.",
      "The requested item was not found.",
      locale,
    );
  }
  if (status === 400 || status === 422) {
    return tx(
      "Girilen bilgiler geçersiz; alanları kontrol edip yeniden deneyin.",
      "Input is invalid; check the fields and try again.",
      locale,
    );
  }
  if (status === 502) {
    return tx(
      "Uzak sunucudan geçersiz yanıt alındı; biraz sonra yeniden deneyin.",
      "Upstream server returned an invalid response; try again shortly.",
      locale,
    );
  }
  if (status === 503) {
    return tx(
      "Yerel servis şu anda kullanılamıyor.",
      "Local service is currently unavailable.",
      locale,
    );
  }

  return fallback;
}

/**
 * Scoped error formatter for POST /api/sources/{id}/rebaseline (M4a-1 m2 / Opus W3).
 */
export function formatRebaselineErrorMessage(
  status: number | null,
  detail: string | null | undefined,
  fallback?: string,
  locale: Locale = getActiveLocale(),
): string {
  const effectiveFallback =
    fallback ??
    tx(
      "Başlangıç listesi yenilenemedi; mevcut kayıtlar korundu.",
      "Could not reset the baseline list; existing records were kept.",
      locale,
    );
  if (status === 422) {
    return tx(
      "Güncel sayfa beklenen kayıt biçimini karşılamadı; mevcut kayıtlar korundu.",
      "The live page did not match the expected record format; existing records were kept.",
      locale,
    );
  }
  if (status === 502) {
    return tx(
      "Kaynak sayfasına şu anda ulaşılamadı; mevcut kayıtlar korundu.",
      "Could not reach the source page right now; existing records were kept.",
      locale,
    );
  }

  const normalized = normalizeErrorDetail(detail);
  if (normalized.length > 0) {
    if (
      /live fetch failed during rebaseline|fetch failed during rebaseline/i.test(
        normalized,
      )
    ) {
      return tx(
        "Kaynak sayfasına şu anda ulaşılamadı; mevcut kayıtlar korundu.",
        "Could not reach the source page right now; existing records were kept.",
        locale,
      );
    }
    if (
      /is in ['"]exploring['"] state.*rebaseline|exploring.*cannot be rebaselined/i.test(
        normalized,
      )
    ) {
      return tx(
        "Kaynak inceleme aşamasındayken başlangıç listesi yenilenemez.",
        "Cannot reset the baseline while the source is still being inspected.",
        locale,
      );
    }
    if (
      /\b(?:confirmed_drift|repairing)\b|cannot be rebaselined while repair is active/i.test(
        normalized,
      )
    ) {
      return tx(
        "Otomatik onarım sürerken başlangıç listesi yenilenemez; işlem tamamlanınca yeniden deneyin.",
        "Cannot reset the baseline while automatic repair is running; try again once it finishes.",
        locale,
      );
    }
    if (/has no active sourcespec.*rebaseline/i.test(normalized)) {
      return tx(
        "Aktif çıkarıcı tanımı olmayan kaynakta başlangıç listesi yenilenemez.",
        "Cannot reset the baseline for a source without an active extractor.",
        locale,
      );
    }
    if (/active spec changed during rebaseline/i.test(normalized)) {
      return tx(
        "İşlem sırasında kaynak yapısı güncellendi; sayfayı yenileyip tekrar deneyin.",
        "Source configuration changed during the reset; refresh and try again.",
        locale,
      );
    }
    if (/cannot be rebaselined/i.test(normalized)) {
      return tx(
        "Kaynak şu anki durumunda yeniden başlangıç noktası olarak kaydedilemez.",
        "This source cannot be reset to a new baseline in its current state.",
        locale,
      );
    }
    if (
      /\b(?:rebaseline\b.*\b(?:validation|extracted|fill rate|min_records|min_fill_rate)|min_fill_rate|min_records|fill[_ ]rate|validation failed|extractor_error|extract_error|extractor failed|invalid_output|nonzero_exit|does not allow empty)\b/i.test(
        normalized,
      )
    ) {
      return tx(
        "Güncel sayfa beklenen kayıt biçimini karşılamadı; mevcut kayıtlar korundu.",
        "The live page did not match the expected record format; existing records were kept.",
        locale,
      );
    }
  }

  return localizeApiErrorDetailTr(status, detail, effectiveFallback, locale);
}

/**
 * Scoped error formatter for POST /api/sources/{id}/repair (M4a-2 D1, m2/W3).
 */
export function formatRepairErrorMessage(
  status: number | null,
  detail: string | null | undefined,
  fallback?: string,
  locale: Locale = getActiveLocale(),
): string {
  const effectiveFallback =
    fallback ??
    tx(
      "Otomatik onarım başlatılamadı; mevcut kayıtlar korundu.",
      "Could not start automatic repair; existing records were kept.",
      locale,
    );
  const normalized = normalizeErrorDetail(detail);

  if (
    status === 400 ||
    /\bbuiltin\b|cannot be automatically repaired/i.test(normalized)
  ) {
    return tx(
      "Yerleşik çıkarıcılar için otomatik onarım kullanılamaz.",
      "Automatic repair is not available for built-in extractors.",
      locale,
    );
  }

  if (
    status === 503 ||
    /no llm|llm (?:is )?not configured|self[- ]healing.*disabled|repair.*unavailable/i.test(
      normalized,
    )
  ) {
    return tx(
      "Dil modeli yapılandırılmadığı için otomatik onarım şu anda kullanılamıyor.",
      "Automatic repair is unavailable because no language model is configured.",
      locale,
    );
  }

  if (normalized.length > 0) {
    if (
      /daily.*(?:limit|cap|quota)|repair attempts today|max_daily/i.test(
        normalized,
      )
    ) {
      return tx(
        "Bu kaynak için günlük otomatik onarım sınırına ulaşıldı; yarın tekrar deneyebilir veya kaynağı yeniden inceleyebilirsiniz.",
        "Daily automatic repair limit reached for this source; try again tomorrow or re-inspect the source.",
        locale,
      );
    }
    if (
      /\b(?:confirmed_drift|repairing)\b|already repairing|repair.*already in progress/i.test(
        normalized,
      )
    ) {
      return tx(
        "Bu kaynak için otomatik onarım zaten sürüyor.",
        "Automatic repair is already running for this source.",
        locale,
      );
    }
    if (
      /\b(?:healthy|probation)\b|does not need repair|not in a repairable/i.test(
        normalized,
      )
    ) {
      return tx(
        "Kaynak şu anda onarım gerektirmiyor.",
        "This source does not currently need repair.",
        locale,
      );
    }
    if (
      /\bexploring\b|no active sourcespec|no active spec/i.test(normalized)
    ) {
      return tx(
        "Kaynak inceleme aşamasındayken otomatik onarım başlatılamaz.",
        "Cannot start automatic repair while the source is being inspected.",
        locale,
      );
    }
    if (
      /no (?:stored )?snapshot|missing.*snapshot|no broken bundle/i.test(
        normalized,
      )
    ) {
      return tx(
        "Onarım için kayıtlı sayfa örneği bulunamadı; önce yeni bir kontrol çalıştırın.",
        "No saved page snapshot is available for repair; run a check first.",
        locale,
      );
    }
    if (/run (?:is )?already in progress/i.test(normalized)) {
      return tx(
        "Bu kaynak için kontrol zaten sürüyor; bitince yeniden deneyin.",
        "A check is already running for this source; try again once it finishes.",
        locale,
      );
    }
  }

  return localizeApiErrorDetailTr(status, detail, effectiveFallback, locale);
}

const PROBATION_BADGE_TR_RE = /^Doğrulama\s+(\d+)\s*\/\s*(\d+)$/i;
const PROBATION_BADGE_EN_RE = /^Verifying\s+(\d+)\s*\/\s*(\d+)$/i;

/**
 * Localizes server-emitted probation badge text bidirectionally between
 * Turkish ("Doğrulama 1/2") and English ("Verifying 1/2") while preserving
 * unrecognized values.
 */
export function localizeProbationBadge(
  badge: string | null | undefined,
  locale: Locale = getActiveLocale(),
): string | null {
  if (typeof badge !== "string") {
    return null;
  }
  const trimmed = badge.trim();
  if (trimmed.length === 0) {
    return null;
  }
  if (locale === "en") {
    const trMatch = PROBATION_BADGE_TR_RE.exec(trimmed);
    if (trMatch !== null) {
      return `Verifying ${trMatch[1]}/${trMatch[2]}`;
    }
    const enMatch = PROBATION_BADGE_EN_RE.exec(trimmed);
    if (enMatch !== null) {
      return `Verifying ${enMatch[1]}/${enMatch[2]}`;
    }
  } else {
    const enMatch = PROBATION_BADGE_EN_RE.exec(trimmed);
    if (enMatch !== null) {
      return `Doğrulama ${enMatch[1]}/${enMatch[2]}`;
    }
    const trMatch = PROBATION_BADGE_TR_RE.exec(trimmed);
    if (trMatch !== null) {
      return `Doğrulama ${trMatch[1]}/${trMatch[2]}`;
    }
  }
  return trimmed;
}

/**
 * Scoped error formatter for M5 X-Ray, manual spec edit, and rollback APIs.
 */
export function formatXRayErrorMessage(
  status: number | null,
  detail: string | null | undefined,
  locale: Locale = getActiveLocale(),
): string {
  const normalized = normalizeErrorDetail(detail);
  const fallback = tx(
    "İşlem tamamlanamadı; değişiklik kaydedilmedi.",
    "Action could not be completed; no changes were saved.",
    locale,
  );

  if (normalized.length > 0) {
    if (/dry-run failed with status=/i.test(normalized)) {
      return tx(
        "Kod çalışırken hata verdi; değişiklik kaydedilmedi. Hatanın satırını görmek için “Test et”e basın.",
        "The code failed while running, so nothing was saved. Choose “Dry-run test” to see the failing line.",
        locale,
      );
    }
    const few = /too_few_records: extracted (\d+), at least (\d+) expected/i.exec(normalized);
    if (few !== null) {
      return tx(
        `Kod ${few[1]} kayıt buldu; en az ${few[2]} kayıt bekleniyor. Değişiklik kaydedilmedi.`,
        `The code found ${few[1]} records; at least ${few[2]} are expected. Nothing was saved.`,
        locale,
      );
    }
    if (/schema.*locked|record_schema.*immutable|record_key.*immutable|incompatible.*schema/i.test(normalized)) {
      return tx(
        "Şema ve kayıt anahtarı kilitli olduğu için değiştirilemez.",
        "Schema and record key are locked and cannot be changed.",
        locale,
      );
    }
    if (/run.*in progress|repair.*in progress|busy|already running|lock/i.test(normalized)) {
      return tx(
        "Bu kaynak için bir işlem zaten sürüyor; tamamlandığında yeniden deneyin.",
        "Another operation is already running for this source; try again once it finishes.",
        locale,
      );
    }
    if (/secret.*not found|allowed_domains|domain|secret_header_refs|browser.*secret/i.test(normalized)) {
      return tx(
        "Gizli anahtar bağlaması geçersiz veya izin verilen alan adıyla eşleşmiyor.",
        "Secret header binding is invalid or does not match the secret's allowed domains.",
        locale,
      );
    }
    if (/ssrf|private|loopback|blocked.*url|scheme|userinfo/i.test(normalized)) {
      return tx(
        "Hedef adres güvenlik kuralları nedeniyle kabul edilmedi.",
        "Target address was rejected by network safety rules.",
        locale,
      );
    }
    if (/sandbox_unavailable|docker.*unavailable/i.test(normalized)) {
      return tx(
        "Yalıtılmış çalıştırma ortamı şu anda erişilemiyor.",
        "The isolated sandbox environment is currently unavailable.",
        locale,
      );
    }
    if (/no.*snapshot|snapshot.*not found/i.test(normalized)) {
      return tx(
        "Kuru çalıştırma için kayıtlı anlık görüntü bulunamadı; önce bir kontrol çalıştırın.",
        "No saved snapshot is available for dry-run testing; run a check first.",
        locale,
      );
    }
    if (/ast|syntax|extract\(|import|forbidden/i.test(normalized)) {
      return tx(
        "Çıkarıcı kodu güvenlik veya sözdizimi denetiminden geçemedi.",
        "Extractor code did not pass syntax or safety checks.",
        locale,
      );
    }
  }

  return localizeApiErrorDetailTr(status, detail, fallback, locale);
}

/**
 * Scoped error formatter for M5 Settings (Secrets & Model Configs) APIs.
 */
export function formatSettingsErrorMessage(
  status: number | null,
  detail: string | null | undefined,
  locale: Locale = getActiveLocale(),
): string {
  const normalized = normalizeErrorDetail(detail);
  const fallback = tx(
    "Ayar kaydedilemedi; lütfen girdiğiniz değerleri kontrol edin.",
    "Could not save settings; please check the values you entered.",
    locale,
  );

  if (normalized.length > 0) {
    if (
      status === 409 &&
      /referenced|in use|active.*source|source.*uses|mcp server/i.test(normalized)
    ) {
      const hasMcp = /mcp server/i.test(normalized);
      const hasSource = /source/i.test(normalized);
      if (hasMcp && hasSource) {
        return tx(
          "Bu gizli anahtar etkin kaynaklar ve MCP sunucuları tarafından kullanılıyor; önce bağlamalarını kaldırın.",
          "This secret is referenced by active sources and MCP servers; remove those bindings first.",
          locale,
        );
      }
      if (hasMcp) {
        return tx(
          "Bu gizli anahtar kayıtlı bir MCP sunucusu tarafından kullanılıyor; önce sunucunun bağlamasını kaldırın.",
          "This secret is referenced by a registered MCP server; remove the binding from that server first.",
          locale,
        );
      }
      return tx(
        "Bu gizli anahtar etkin bir kaynak tarafından kullanılıyor; önce kaynağın bağlamasını kaldırın.",
        "This secret is referenced by an active source; remove the binding from that source first.",
        locale,
      );
    }
    if (status === 409 && /already exists|duplicate/i.test(normalized)) {
      return tx(
        "Bu adla kayıtlı bir gizli anahtar zaten var.",
        "A secret with this name already exists.",
        locale,
      );
    }
    if (/:free|paid model|allow_paid|b-r1|free-only/i.test(normalized)) {
      return tx(
        "Ücretsiz model koruması etkin: yalnızca ':free' modelleri kaydedilebilir.",
        "Free-model guard is active: only ':free' models can be saved.",
        locale,
      );
    }
    if (/base_url|openrouter|ssrf|private|loopback|https|userinfo|self[- ]?bind/i.test(normalized)) {
      return tx(
        "Model uç noktası (base_url) güvenlik kuralları nedeniyle kabul edilmedi.",
        "Model endpoint URL was rejected by safety rules.",
        locale,
      );
    }
    if (/allowed_domains|wildcard|domain|ip address/i.test(normalized)) {
      return tx(
        "İzin verilen alan adları geçersiz; joker karakter veya IP adresi olmadan tam alan adı girin.",
        "Allowed domains are invalid; enter exact hostnames without wildcards or IP addresses.",
        locale,
      );
    }
    if (/secret.*name|slug|pattern/i.test(normalized)) {
      return tx(
        "Gizli anahtar adı yalnızca harf, rakam, nokta, tire veya alt çizgi içerebilir.",
        "Secret name may only contain letters, digits, dots, hyphens, or underscores.",
        locale,
      );
    }
    if (/at least one.*enabled|enabled target/i.test(normalized)) {
      return tx(
        "Her rol için en az bir etkin model hedefi gereklidir.",
        "At least one enabled model target is required for each role.",
        locale,
      );
    }
  }

  return localizeApiErrorDetailTr(status, detail, fallback, locale);
}

/**
 * Scoped error formatter for M6a MCP Server Registry, Discovery, and Tool Test APIs.
 */
export function formatMcpErrorMessage(
  status: number | null,
  detail: string | null | undefined,
  locale: Locale = getActiveLocale(),
): string {
  const normalized = normalizeErrorDetail(detail);
  const fallback = tx(
    "MCP sunucusu işlemi tamamlanamadı; ayarları kontrol edip tekrar deneyin.",
    "Could not complete the MCP server operation; check your settings and try again.",
    locale,
  );

  if (normalized.length > 0) {
    if (status === 409 && /already exists|duplicate/i.test(normalized)) {
      return tx(
        "Bu adla kayıtlı bir MCP sunucusu zaten var.",
        "An MCP server with this name already exists.",
        locale,
      );
    }
    if (status === 409 && /in progress|busy|endpoint_url changed/i.test(normalized)) {
      return tx(
        "Bu MCP sunucusunda başka bir işlem sürüyor; tamamlandığında yeniden deneyin.",
        "Another operation is already in progress for this MCP server; try again once it finishes.",
        locale,
      );
    }
    if (status === 403 && /disabled|read_only|policy/i.test(normalized)) {
      return tx(
        "Bu araç yalnızca sunucu etkinken ve araç politikası 'Salt-okuma' iken test edilebilir.",
        "This tool can only be tested when the server is enabled and the tool policy is set to Read-only.",
        locale,
      );
    }
    if (status === 404 && /tool.*not.*discovered/i.test(normalized)) {
      return tx(
        "Araç bu sunucuda bulunamadı; önce araçları yeniden keşfedin.",
        "Tool was not found on this server; rediscover tools first.",
        locale,
      );
    }
    if (status === 404) {
      return tx(
        "MCP sunucusu bulunamadı.",
        "MCP server was not found.",
        locale,
      );
    }
    if (status === 504 || /timed out|timeout/i.test(normalized)) {
      return tx(
        "MCP sunucusu zaman aşımına uğradı; yanıt süresini veya uç noktayı kontrol edin.",
        "The MCP server timed out; check the timeout setting or endpoint.",
        locale,
      );
    }
    if (/redirect/i.test(normalized)) {
      return tx(
        "MCP sunucusu yönlendirme (3xx) döndürdü; güvenlik gereği yönlendirmeler engellenir.",
        "The MCP server returned a redirect (3xx); redirects are blocked for safety.",
        locale,
      );
    }
    if (/allowed_domains|not authorized|secret.*not found|kind=|auth_header|auth_prefix/i.test(normalized)) {
      return tx(
        "Kimlik doğrulama gizli anahtarı bu MCP alan adı veya başlık türüyle uyumlu değil.",
        "The selected authentication secret is not authorized for this MCP host or header kind.",
        locale,
      );
    }
    if (/endpoint_url|ssrf|private|loopback|https|userinfo|own loopback|localhost|scheme/i.test(normalized)) {
      return tx(
        "MCP uç noktası adresi güvenlik kuralları nedeniyle kabul edilmedi (uzak sunucular için HTTPS zorunludur).",
        "The MCP endpoint URL was rejected by safety rules (HTTPS is required for remote servers).",
        locale,
      );
    }
    if (/tool_policies.*endpoint_url|unknown tool name/i.test(normalized)) {
      return tx(
        "Araç politikaları güncel keşfedilen araç listesiyle eşleşmiyor.",
        "Tool policies do not match the currently discovered tools.",
        locale,
      );
    }
    if (/arguments.*exceed|json object|invalid mcp tool name/i.test(normalized)) {
      return tx(
        "Test argümanları geçerli bir JSON nesnesi olmalı ve 8 KB sınırını aşmamalıdır.",
        "Test arguments must be a valid JSON object within the 8 KB limit.",
        locale,
      );
    }
    if (status === 502) {
      return tx(
        "MCP sunucusuna bağlanılamadı veya geçersiz yanıt alındı.",
        "Could not connect to the MCP server or received an invalid response.",
        locale,
      );
    }
  }

  return localizeApiErrorDetailTr(status, detail, fallback, locale);
}

/**
 * Scoped error formatter for M6b Non-Blocking HITL Action Queue APIs.
 */
export function formatActionErrorMessage(
  status: number | null,
  detail: string | null | undefined,
  locale: Locale = getActiveLocale(),
): string {
  const normalized = normalizeErrorDetail(detail);
  const fallback = tx(
    "Eylem işlemi tamamlanamadı; parametreleri kontrol edip tekrar deneyin.",
    "Could not complete the action operation; check the parameters and try again.",
    locale,
  );

  if (normalized.length > 0) {
    const missing = /^missing_arguments:\s*(.+)$/i.exec(normalized);
    if (missing !== null) {
      return tx(
        `Bu araç şu bilgiler olmadan çalışmaz: ${missing[1]}. Parametrelere değerini yazıp yeniden onaylayın.`,
        `This tool cannot run without: ${missing[1]}. Fill it in under the parameters and approve again.`,
        locale,
      );
    }
    if (status === 404) {
      return tx(
        "Eylem kaydı bulunamadı.",
        "Action entry was not found.",
        locale,
      );
    }
    if (status === 403 && /server.*disabled|enable it/i.test(normalized)) {
      return tx(
        "İlgili MCP sunucusu devre dışı; çalıştırmadan önce Ayarlar'dan etkinleştirin.",
        "The associated MCP server is disabled; enable it in Settings before approving.",
        locale,
      );
    }
    if (status === 403 && /policy=|disabled tools/i.test(normalized)) {
      return tx(
        "Bu aracın politikası 'Kapalı' durumda; çalıştırmak için Ayarlar'dan 'Onay gerektirir' olarak açın.",
        "This tool's policy is set to Disabled; set it to Requires approval in Settings first.",
        locale,
      );
    }
    if (status === 409 && /expired/i.test(normalized)) {
      return tx(
        "Bu eylem önerisinin süresi doldu; artık onaylanamaz.",
        "This action proposal has expired and can no longer be approved.",
        locale,
      );
    }
    if (status === 409 && /deleted|no longer exists/i.test(normalized)) {
      return tx(
        "İlgili MCP sunucusu silindiği için bu eylem çalıştırılamaz.",
        "The associated MCP server was deleted, so this action can no longer run.",
        locale,
      );
    }
    if (status === 409 && /no longer discovered/i.test(normalized)) {
      return tx(
        "Bu araç artık sunucunun güncel araç listesinde yer almıyor.",
        "This tool is no longer present in the server's current discovered tools.",
        locale,
      );
    }
    if (status === 409 && /in progress|busy/i.test(normalized)) {
      return tx(
        "Bu MCP sunucusunda başka bir işlem sürüyor; tamamlandığında yeniden deneyin.",
        "Another operation is already in progress for this MCP server; try again shortly.",
        locale,
      );
    }
    if (status === 409) {
      return tx(
        "Bu eylem artık onay bekleyen durumda değil.",
        "This action is no longer waiting for approval.",
        locale,
      );
    }
    if (status === 422 && /arguments|json|exceeds|8,?192/i.test(normalized)) {
      return tx(
        "Argümanlar geçerli bir JSON nesnesi olmalı ve 8 KB sınırını aşmamalıdır.",
        "Arguments must be a valid JSON object within the 8 KB limit.",
        locale,
      );
    }
    if (status === 422 && /decision_note|control char/i.test(normalized)) {
      return tx(
        "Karar notu en fazla 500 karakter olabilir ve kontrol karakteri içeremez.",
        "Decision note must be at most 500 characters without control characters.",
        locale,
      );
    }
  }

  return localizeApiErrorDetailTr(status, detail, fallback, locale);
}

/**
 * Scoped error formatter for M6b User-Defined Skills CRUD & Markdown Import/Export APIs.
 */
export function formatSkillErrorMessage(
  status: number | null,
  detail: string | null | undefined,
  locale: Locale = getActiveLocale(),
): string {
  const normalized = normalizeErrorDetail(detail);
  const fallback = tx(
    "Yetenek işlemi tamamlanamadı; alanları kontrol edip tekrar deneyin.",
    "Could not complete the skill operation; check the fields and try again.",
    locale,
  );

  if (normalized.length > 0) {
    if (status === 409 && /slug|already exists|duplicate/i.test(normalized)) {
      return tx(
        "Bu kısa ada (slug) sahip bir yetenek zaten kayıtlı.",
        "A skill with this slug already exists.",
        locale,
      );
    }
    if (status === 404 && /radar/i.test(normalized)) {
      return tx(
        "Seçilen grup bulunamadı.",
        "The selected group was not found.",
        locale,
      );
    }
    if (status === 404) {
      return tx(
        "Yetenek bulunamadı.",
        "Skill was not found.",
        locale,
      );
    }
    if (
      status === 422 &&
      /frontmatter|delimiter|yaml|anchor|block scalar|duplicate|unknown/i.test(
        normalized,
      )
    ) {
      return tx(
        "Markdown ön-bilgi (YAML frontmatter) biçimi geçersiz; düz alanlar ve '---' ayırıcıları kullanın.",
        "Invalid Markdown frontmatter format; use flat YAML fields enclosed in '---' delimiters.",
        locale,
      );
    }
    if (status === 422 && /slug/i.test(normalized)) {
      return tx(
        "Kısa ad (slug) yalnızca küçük ASCII harf, rakam, tire ve alt çizgi içerebilir.",
        "Slug may only contain lowercase ASCII letters, digits, hyphens, and underscores.",
        locale,
      );
    }
    if (status === 422 && /tag/i.test(normalized)) {
      return tx(
        "Etiketler en fazla 10 adet olmalı ve küçük ASCII harf/rakam biçimine uymalıdır.",
        "Provide at most 10 tags using lowercase ASCII letters, digits, hyphens, or underscores.",
        locale,
      );
    }
    if (status === 422 && /8,?192|4,?000|exceeds/i.test(normalized)) {
      return tx(
        "Yetenek metni veya belge boyutu izin verilen sınırı aşıyor (talimat <= 4.000 karakter, belge <= 8 KB).",
        "Skill instructions or document size exceeds the limit (instructions <= 4,000 chars, doc <= 8 KB).",
        locale,
      );
    }
    if (status === 422 && /instructions|empty|control char/i.test(normalized)) {
      return tx(
        "Yetenek adı ve talimatlar boş olamaz ve kontrol karakteri içeremez.",
        "Skill name and instructions cannot be empty or contain control characters.",
        locale,
      );
    }
  }

  return localizeApiErrorDetailTr(status, detail, fallback, locale);
}

/**
 * Localizes M7 Preference Rule API errors cleanly in TR/EN.
 */
export function formatPreferenceErrorMessage(
  status: number | null,
  detail: string | null | undefined,
  locale: Locale = getActiveLocale(),
): string {
  const fallback = tx(
    "Tercih kuralı işlemi tamamlanamadı.",
    "Could not complete the preference rule request.",
    locale,
  );
  const normalized = normalizeErrorDetail(detail);
  if (status === 404) {
    if (normalized && /radar/i.test(normalized)) {
      return tx(
        "Seçilen grup bulunamadı.",
        "Selected group was not found.",
        locale,
      );
    }
    return tx(
      "Tercih kuralı bulunamadı.",
      "Preference rule was not found.",
      locale,
    );
  }
  if (status === 409) {
    return tx(
      "Çalışma alanı tercih kuralı sınırına (200) ulaşıldı; önce eski kuralları silin.",
      "Workspace preference rule limit (200) reached; remove older rules first.",
      locale,
    );
  }
  if (status === 422) {
    if (normalized && /pattern/i.test(normalized)) {
      return tx(
        "Anahtar ifade 2 ile 160 karakter arasında olmalı ve kontrol karakteri içermemelidir.",
        "Pattern must be 2 to 160 characters without control characters.",
        locale,
      );
    }
    if (normalized && /weight/i.test(normalized)) {
      return tx(
        "Öncelik ağırlığı 0,01 ile 1,00 arasında olmalıdır.",
        "Boost weight must be between 0.01 and 1.00.",
        locale,
      );
    }
    if (normalized && /field_name/i.test(normalized)) {
      return tx(
        "Alan adı yalnızca harf, rakam, nokta, tire ve alt çizgi içerebilir.",
        "Field name may only contain letters, digits, dots, hyphens, and underscores.",
        locale,
      );
    }
    return tx(
      "Tercih kuralı alanları geçersiz; girdileri kontrol edin.",
      "Preference rule fields are invalid; check your inputs.",
      locale,
    );
  }
  return localizeApiErrorDetailTr(status, detail, fallback, locale);
}

/**
 * Localizes M7 Telegram API errors cleanly in TR/EN.
 */
export function formatTelegramErrorMessage(
  status: number | null,
  detail: string | null | undefined,
  locale: Locale = getActiveLocale(),
): string {
  const fallback = tx(
    "Telegram bildirim işlemi tamamlanamadı.",
    "Could not complete the Telegram notification request.",
    locale,
  );
  if (status === 409) {
    return tx(
      "Telegram yapılandırılmamış; ~/.config/faren/.env dosyasında TELEGRAM_BOT_TOKEN ve TELEGRAM_CHAT_ID tanımlayın.",
      "Telegram is not configured; set TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID in ~/.config/faren/.env.",
      locale,
    );
  }
  if (status === 502) {
    return tx(
      "Telegram API'sine ulaşılamadı veya istek reddedildi; bot bilgilerini kontrol edin.",
      "Could not reach Telegram API or request was rejected; check bot credentials.",
      locale,
    );
  }
  return localizeApiErrorDetailTr(status, detail, fallback, locale);
}

/**
 * Localizes M7 Starter Template Skill install errors cleanly in TR/EN.
 */
export function formatTemplateErrorMessage(
  status: number | null,
  detail: string | null | undefined,
  locale: Locale = getActiveLocale(),
): string {
  const fallback = tx(
    "Başlangıç yeteneği kurulamadı.",
    "Could not install the starter skill.",
    locale,
  );
  if (status === 404) {
    return tx(
      "Seçilen şablon bulunamadı.",
      "Selected starter template was not found.",
      locale,
    );
  }
  if (status === 409) {
    return tx(
      "Bu başlangıç yeteneği zaten kurulu.",
      "This starter skill is already installed.",
      locale,
    );
  }
  return localizeApiErrorDetailTr(status, detail, fallback, locale);
}
