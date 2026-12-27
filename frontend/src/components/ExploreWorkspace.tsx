import {
  useEffect,
  useId,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";

import type {
  CanaryDiffRowDTO,
  CanaryDiffStatus,
  ExploreApproveOptions,
  ExploreCandidateSpecSummaryDTO,
  ExploreRejectRequest,
  ExploreSessionDTO,
  FieldDef,
  ProbationStatusResponse,
  ProbationVerificationDTO,
  ReExploreRequest,
  RecordDTO,
  SourceDetailDTO,
} from "../api/sourcesClient";
import { tx, useLocale, type Locale } from "../i18n";
import { normalizeSeedUrlInput } from "../lib/seedUrl";
import { explainFailure } from "../lib/explainFailure";
import {
  formatCount,
  formatFieldValue,
  formatTimestampTr,
  isSafeHttpUrl,
  sanitizeSingleLine,
} from "../lib/format";
import {
  deriveTableColumns,
  formatScheduleInterval,
  getAcquisitionModeLabel,
  getBrowserUnavailableMessage,
  getFieldLabel,
  getInvalidPdfContentTypeMessage,
  getRecordTitle,
  getRecordUrl,
  isBrowserUnavailableMessage,
  isInvalidPdfContentTypeMessage,
  type DerivedTableColumns,
  type TableColumn,
} from "../lib/recordView";
import {
  AlertOctagonIcon,
  AlertTriangleIcon,
  CheckCircleIcon,
  CompassIcon,
  ExternalLinkIcon,
  RefreshIcon,
  ShieldCheckIcon,
} from "./Icons";
import {
  DEFAULT_SCHEDULE_INTERVAL_S,
  SCHEDULE_INTERVAL_PRESETS,
} from "../lib/schedule";

export interface ExploreWorkspaceProps {
  readonly detail: SourceDetailDTO;
  readonly session: ExploreSessionDTO | null;
  readonly probation?: ProbationStatusResponse | null;
  readonly isMutating?: boolean;
  readonly onApprove: (
    sessionId: string,
    options?: ExploreApproveOptions,
  ) => void | Promise<unknown>;
  readonly onReject: (
    sessionId: string,
    payload: ExploreRejectRequest,
  ) => void | Promise<unknown>;
  readonly onReExplore: (
    sourceId: string,
    payload: ReExploreRequest,
  ) => void | Promise<unknown>;
  readonly onDeleteSource?: (sourceId: string) => void | Promise<unknown>;
  readonly browserAvailable?: boolean;
  readonly now?: Date;
}

const FIELD_TYPE_LABELS: Readonly<
  Record<FieldDef["type"], readonly [tr: string, en: string]>
> = {
  str: ["Metin", "Text"],
  int: ["Tam sayı", "Whole number"],
  float: ["Sayı", "Number"],
  bool: ["Evet/Hayır", "Yes/No"],
  date: ["Tarih", "Date"],
  url: ["Bağlantı", "Link"],
};

const MAX_PREVIEW_ROWS = 10;
const MAX_FEEDBACK_NOTE_LENGTH = 500;
const MAX_SUMMARY_LENGTH = 500;
const MAX_ERROR_DETAIL_LENGTH = 240;
const MAX_EXPLORE_TURNS = 8;

const TR_FLOAT_FORMATTER = new Intl.NumberFormat("tr-TR", {
  maximumFractionDigits: 4,
});

const EN_FLOAT_FORMATTER = new Intl.NumberFormat("en-US", {
  maximumFractionDigits: 4,
});

function formatFloat(value: number, locale: Locale): string {
  return (locale === "en" ? EN_FLOAT_FORMATTER : TR_FLOAT_FORMATTER).format(
    value,
  );
}

const SYNTHETIC_DIFF_KEY_RE = /^canary\[(\d+)\]$/i;

function sanitizeSingleLineMessage(
  message: string | null | undefined,
  maxLength: number,
): string | null {
  return sanitizeSingleLine(message, maxLength);
}

function truncateCodePoints(text: string, maxLength: number): string {
  const codePoints = Array.from(text);
  if (codePoints.length <= maxLength) {
    return text;
  }
  return `${codePoints.slice(0, maxLength - 1).join("")}…`;
}

function replaceArchitectureTerms(text: string, locale: Locale): string {
  if (locale === "en") {
    return text
      .replace(/\bprobation\b/gi, "verification")
      .replace(/\bcanary\b/gi, "independent verification")
      .replace(/\bexplorer\b/gi, "page inspection");
  }
  return text
    .replace(/\bschema\s+lock\b/gi, "şema kilidi")
    .replace(/\bprobation\b/gi, "doğrulama")
    .replace(/\bcanary\b/gi, "bağımsız doğrulama")
    .replace(/\bexplorer\b/gi, "sayfa inceleme");
}

function localizeDiagnosticMessage(
  message: string | null | undefined,
  maxLength: number,
  locale: Locale,
): string | null {
  const sanitized = sanitizeSingleLineMessage(message, maxLength * 2);
  if (sanitized === null) {
    return null;
  }

  if (isBrowserUnavailableMessage(sanitized)) {
    return truncateCodePoints(getBrowserUnavailableMessage(locale), maxLength);
  }
  if (isInvalidPdfContentTypeMessage(sanitized)) {
    return truncateCodePoints(
      getInvalidPdfContentTypeMessage(locale),
      maxLength,
    );
  }

  const canaryMismatch = /^canary_mismatch:\s*(.*)$/i.exec(sanitized);
  if (canaryMismatch !== null) {
    const rest = replaceArchitectureTerms(
      (canaryMismatch[1] ?? "").trim(),
      locale,
    );
    return truncateCodePoints(
      rest.length > 0
        ? locale === "en"
          ? `Independent verification mismatch: ${rest}`
          : `Bağımsız doğrulama uyuşmadı: ${rest}`
        : tx(
            "Bağımsız doğrulama uyuşmadı.",
            "Independent verification mismatch.",
            locale,
          ),
      maxLength,
    );
  }

  const canaryFallbackUnavailable =
    /^canary unavailable after fallback:\s*(.*)$/i.exec(sanitized);
  if (canaryFallbackUnavailable !== null) {
    const rest = replaceArchitectureTerms(
      (canaryFallbackUnavailable[1] ?? "").trim(),
      locale,
    );
    return truncateCodePoints(
      rest.length > 0
        ? locale === "en"
          ? `Independent verification could not complete with the backup model: ${rest}`
          : `Bağımsız doğrulama yedek modelle de tamamlanamadı: ${rest}`
        : tx(
            "Bağımsız doğrulama yedek modelle de tamamlanamadı.",
            "Independent verification could not complete with the backup model.",
            locale,
          ),
      maxLength,
    );
  }

  const canaryUnavailable = /^canary unavailable:\s*(.*)$/i.exec(sanitized);
  if (canaryUnavailable !== null) {
    const rest = replaceArchitectureTerms(
      (canaryUnavailable[1] ?? "").trim(),
      locale,
    );
    return truncateCodePoints(
      rest.length > 0
        ? locale === "en"
          ? `Independent verification is temporarily unavailable: ${rest}`
          : `Bağımsız doğrulama geçici olarak kullanılamıyor: ${rest}`
        : tx(
            "Bağımsız doğrulama geçici olarak kullanılamıyor.",
            "Independent verification is temporarily unavailable.",
            locale,
          ),
      maxLength,
    );
  }

  if (/^canary llm is not configured$/i.test(sanitized)) {
    return truncateCodePoints(
      tx(
        "Bağımsız doğrulama için dil modeli yapılandırılmamış.",
        "No language model is configured for independent verification.",
        locale,
      ),
      maxLength,
    );
  }

  const turnLimit =
    /^explorer session reached maximum turn limit \((\d+) turns?\)/i.exec(
      sanitized,
    );
  if (turnLimit !== null) {
    return truncateCodePoints(
      locale === "en"
        ? `Page inspection reached the maximum limit of ${turnLimit[1]} turns.`
        : `Sayfa incelemesi en fazla ${turnLimit[1]} tur sınırına ulaştı.`,
      maxLength,
    );
  }

  if (/^explorer session exceeded total token budget/i.test(sanitized)) {
    return truncateCodePoints(
      tx(
        "Sayfa incelemesi token bütçesi sınırını aştı.",
        "Page inspection exceeded the token budget limit.",
        locale,
      ),
      maxLength,
    );
  }

  const deadlineLimit =
    /^explorer session exceeded wall-clock deadline \((\d+)s\)/i.exec(
      sanitized,
    );
  if (deadlineLimit !== null) {
    return truncateCodePoints(
      locale === "en"
        ? `Page inspection exceeded the time limit (${deadlineLimit[1]}s).`
        : `Sayfa incelemesi süre sınırını (${deadlineLimit[1]} sn) aştı.`,
      maxLength,
    );
  }

  const gaveUp = /^explorer gave up:\s*(.*)$/i.exec(sanitized);
  if (gaveUp !== null) {
    const rest = replaceArchitectureTerms((gaveUp[1] ?? "").trim(), locale);
    return truncateCodePoints(
      rest.length > 0
        ? locale === "en"
          ? `Page inspection could not finish: ${rest}`
          : `Sayfa incelemesi tamamlanamadı: ${rest}`
        : tx(
            "Sayfa incelemesi tamamlanamadı.",
            "Page inspection could not finish.",
            locale,
          ),
      maxLength,
    );
  }

  return truncateCodePoints(
    replaceArchitectureTerms(sanitized, locale),
    maxLength,
  );
}

function invokeCallbackSafely(result: void | Promise<unknown>): void {
  if (result !== undefined && typeof result.then === "function") {
    void result.catch(() => undefined);
  }
}

function serializeComplexValue(value: unknown): string {
  try {
    const serialized = JSON.stringify(value);
    if (typeof serialized === "string") {
      const trimmed = serialized.trim();
      if (trimmed.length > 0) {
        return trimmed;
      }
    }
  } catch {
    // Fall back safely on circular references, BigInt fields, or throwing toJSON.
  }
  return "—";
}

function formatSafeValue(
  value: unknown,
  locale: Locale,
  fieldDef?: FieldDef,
): string {
  if (value === null || value === undefined) {
    return "—";
  }
  if (typeof value === "number") {
    if (!Number.isFinite(value)) {
      return "—";
    }
    if (fieldDef !== undefined) {
      return formatFieldValue(value, fieldDef, locale);
    }
    return Number.isInteger(value)
      ? formatCount(value, locale)
      : formatFloat(value, locale);
  }
  if (typeof value === "object") {
    return serializeComplexValue(value);
  }
  if (typeof value === "bigint") {
    return value.toString();
  }
  if (typeof value === "symbol" || typeof value === "function") {
    return "—";
  }
  if (fieldDef !== undefined) {
    return formatFieldValue(value, fieldDef, locale);
  }
  if (typeof value === "boolean") {
    return value
      ? tx("Evet", "Yes", locale)
      : tx("Hayır", "No", locale);
  }
  if (typeof value === "string") {
    const trimmed = value.trim();
    return trimmed.length === 0 ? "—" : trimmed;
  }
  return "—";
}

function serializeRecordKeyPart(value: unknown): string | null {
  if (value === null || value === undefined) {
    return null;
  }
  if (typeof value === "string") {
    const trimmed = value.trim();
    return trimmed.length > 0 ? trimmed : null;
  }
  if (typeof value === "number") {
    return Number.isFinite(value) ? String(value) : null;
  }
  if (typeof value === "boolean") {
    return value ? "true" : "false";
  }
  if (typeof value === "bigint") {
    return value.toString();
  }
  if (typeof value === "object") {
    const serialized = serializeComplexValue(value);
    return serialized === "—" ? null : serialized;
  }
  return null;
}

function buildPreviewRecordKey(
  raw: Readonly<Record<string, unknown>>,
  recordKeyFields: readonly string[],
  index: number,
  locale: Locale,
): string {
  const parts: string[] = [];
  for (const keyField of recordKeyFields) {
    const text = serializeRecordKeyPart(raw[keyField]);
    if (text !== null) {
      parts.push(text);
    }
  }
  return parts.length > 0
    ? parts.join(" · ")
    : `${tx("Kayıt", "Record", locale)} ${index + 1}`;
}

interface PreviewColumn extends TableColumn {
  readonly tracked: boolean;
}

interface PreviewTableLayout {
  readonly derived: DerivedTableColumns;
  readonly columns: readonly PreviewColumn[];
}

function buildPreviewColumns(
  spec: ExploreCandidateSpecSummaryDTO,
  locale: Locale,
): PreviewTableLayout {
  const derived = deriveTableColumns(
    spec.record_schema,
    spec.record_key,
    locale,
  );
  const keySet = new Set(spec.record_key);
  const usedNames = new Set<string>([
    ...derived.columns.map((column) => column.name),
    ...(derived.titleField !== null ? [derived.titleField.name] : []),
    ...(derived.urlField !== null ? [derived.urlField.name] : []),
  ]);

  const columns: PreviewColumn[] = derived.columns.map((column) => ({
    ...column,
    tracked: true,
  }));

  for (const field of spec.record_schema.fields) {
    if (
      field.track_changes ||
      keySet.has(field.name) ||
      usedNames.has(field.name)
    ) {
      continue;
    }
    usedNames.add(field.name);
    columns.push({
      name: field.name,
      label: getFieldLabel(field, locale),
      field,
      align: field.type === "int" || field.type === "float" ? "right" : "left",
      tracked: false,
    });
  }

  return { derived, columns };
}

interface PreviewRowPresentation {
  readonly rowKey: string;
  readonly recordKey: string;
  readonly record: RecordDTO;
  readonly title: string;
  readonly safeUrl: string | null;
}

function buildPreviewRows(
  previewRecords: readonly Readonly<Record<string, unknown>>[],
  spec: ExploreCandidateSpecSummaryDTO,
  derived: DerivedTableColumns,
  locale: Locale,
): PreviewRowPresentation[] {
  return previewRecords.slice(0, MAX_PREVIEW_ROWS).map((raw, index) => {
    const recordKey = buildPreviewRecordKey(raw, spec.record_key, index, locale);
    const record: RecordDTO = {
      record_key: recordKey,
      data: { ...raw },
      status: "active",
      first_seen: "",
      last_seen: "",
    };
    const title = getRecordTitle(record, derived.titleField);
    const safeUrl = getRecordUrl(record, derived.urlField);
    return {
      rowKey: `${recordKey}-${index}`,
      recordKey,
      record,
      title,
      safeUrl,
    };
  });
}

function renderPreviewColumnCell(
  record: RecordDTO,
  column: PreviewColumn,
  locale: Locale,
): ReactNode {
  const rawValue = record.data[column.name];
  if (column.field.type === "url" && isSafeHttpUrl(rawValue)) {
    return (
      <a href={rawValue} target="_blank" rel="noopener noreferrer">
        {formatFieldValue(rawValue, column.field, locale)}
      </a>
    );
  }
  return formatSafeValue(rawValue, locale, column.field);
}

function renderPreviewExternalLink(
  row: PreviewRowPresentation,
  locale: Locale,
): ReactNode | null {
  if (row.safeUrl === null) {
    return null;
  }

  return (
    <a
      className="icon-link"
      href={row.safeUrl}
      target="_blank"
      rel="noopener noreferrer"
      aria-label={
        locale === "en"
          ? `Open ${row.title} link in a new tab`
          : `${row.title} bağlantısını yeni sekmede aç`
      }
    >
      <ExternalLinkIcon />
    </a>
  );
}

function formatDiffRowKey(rawKey: string, locale: Locale): string {
  const trimmed = rawKey.trim();
  if (trimmed.length === 0) {
    return "";
  }
  const syntheticMatch = SYNTHETIC_DIFF_KEY_RE.exec(trimmed);
  if (syntheticMatch !== null) {
    const idx = Number(syntheticMatch[1]);
    return Number.isSafeInteger(idx)
      ? `${tx("Kayıt", "Record", locale)} ${idx + 1}`
      : tx("Kayıt", "Record", locale);
  }
  return trimmed;
}

function formatDiffFieldLabel(
  rawField: string,
  schemaFieldMap: ReadonlyMap<string, FieldDef>,
  locale: Locale,
): string {
  const trimmed = rawField.trim();
  if (trimmed.length === 0) {
    return "";
  }
  const directDef = schemaFieldMap.get(trimmed);
  if (directDef !== undefined) {
    return getFieldLabel(directDef, locale);
  }
  if (trimmed === "record") {
    return tx("Kayıt", "Record", locale);
  }
  if (trimmed.includes(",")) {
    const parts = trimmed
      .split(",")
      .map((part) => part.trim())
      .filter((part) => part.length > 0)
      .map((part) => getFieldLabel(schemaFieldMap.get(part) ?? part, locale));
    if (parts.length > 0) {
      return parts.join(" · ");
    }
  }
  return getFieldLabel(trimmed, locale);
}

function formatDiffValue(
  value: unknown,
  fieldDef: FieldDef | undefined,
  locale: Locale,
): string {
  return formatSafeValue(value, locale, fieldDef);
}

interface DiffRowPresentation {
  readonly rowKey: string;
  readonly status: CanaryDiffStatus;
  readonly fieldLabel: string;
  readonly displayKey: string;
  readonly showKeySubline: boolean;
  readonly isTabular: boolean;
  readonly canaryText: string;
  readonly extractorText: string;
}

function buildDiffRows(
  diffRows: readonly CanaryDiffRowDTO[],
  schemaFieldMap: ReadonlyMap<string, FieldDef>,
  locale: Locale,
): DiffRowPresentation[] {
  return diffRows.map((row, index) => {
    const fieldDef = schemaFieldMap.get(row.field);
    const displayKey = formatDiffRowKey(row.key, locale);
    const resolvedFieldLabel = formatDiffFieldLabel(
      row.field,
      schemaFieldMap,
      locale,
    );
    const fieldLabel =
      resolvedFieldLabel.length > 0 ? resolvedFieldLabel : displayKey;
    const showKeySubline = displayKey.length > 0 && displayKey !== fieldLabel;
    const isTabular =
      fieldDef?.type === "int" ||
      fieldDef?.type === "float" ||
      fieldDef?.type === "date";

    return {
      rowKey: `${row.key}-${row.field}-${index}`,
      status: row.status,
      fieldLabel,
      displayKey,
      showKeySubline,
      isTabular,
      canaryText: formatDiffValue(row.canary_value, fieldDef, locale),
      extractorText: formatDiffValue(row.extractor_value, fieldDef, locale),
    };
  });
}

function renderDiffStatusBadge(
  status: CanaryDiffStatus,
  locale: Locale,
): ReactNode {
  switch (status) {
    case "matched":
      return (
        <span className="explore-diff-status explore-diff-status--matched">
          <CheckCircleIcon />
          <span>{tx("Eşleşti", "Matched", locale)}</span>
        </span>
      );
    case "mismatch":
      return (
        <span className="explore-diff-status explore-diff-status--mismatch">
          <AlertOctagonIcon />
          <span>{tx("Farklı", "Different", locale)}</span>
        </span>
      );
    case "missing":
      return (
        <span className="explore-diff-status explore-diff-status--missing">
          <AlertTriangleIcon />
          <span>{tx("Eksik", "Missing", locale)}</span>
        </span>
      );
  }
}

function renderDiffTable(
  diffRows: readonly CanaryDiffRowDTO[],
  schemaFieldMap: ReadonlyMap<string, FieldDef>,
  locale: Locale,
): ReactNode {
  if (diffRows.length === 0) {
    return (
      <p className="explore-empty-note" data-empty="diff-table">
        {tx(
          "Karşılaştırma satırı kaydedilmedi.",
          "No comparison rows recorded.",
          locale,
        )}
      </p>
    );
  }

  const rows = buildDiffRows(diffRows, schemaFieldMap, locale);

  return (
    <>
      <div className="tbl-wrap">
        <table className="tbl explore-diff-tbl">
          <thead>
            <tr>
              <th scope="col">{tx("Alan / Anahtar", "Field / Key", locale)}</th>
              <th scope="col">
                {tx("Bağımsız doğrulama", "Independent verification", locale)}
              </th>
              <th scope="col">
                {tx("Çıkarıcı çıktısı", "Extractor output", locale)}
              </th>
              <th scope="col">{tx("Durum", "Status", locale)}</th>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.rowKey} data-diff-status={row.status}>
                <td>
                  <div className="row-primary">
                    <span className="explore-diff-field">{row.fieldLabel}</span>
                    {row.showKeySubline ? (
                      <span className="explore-diff-key num">
                        {row.displayKey}
                      </span>
                    ) : null}
                  </div>
                </td>
                <td
                  className={
                    row.isTabular
                      ? "explore-diff-val num"
                      : "explore-diff-val"
                  }
                >
                  {row.canaryText}
                </td>
                <td
                  className={
                    row.isTabular
                      ? "explore-diff-val num"
                      : "explore-diff-val"
                  }
                >
                  {row.extractorText}
                </td>
                <td>{renderDiffStatusBadge(row.status, locale)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <ul
        className="cards explore-diff-cards"
        aria-label={tx(
          "Bağımsız doğrulama karşılaştırması (mobil)",
          "Independent verification comparison (mobile)",
          locale,
        )}
      >
        {rows.map((row) => (
          <li key={row.rowKey} className="card" data-diff-status={row.status}>
            <div className="card-head">
              <div className="card-title-block">
                <div className="row-primary">
                  <span className="explore-diff-field">{row.fieldLabel}</span>
                  {row.showKeySubline ? (
                    <span className="explore-diff-key num">
                      {row.displayKey}
                    </span>
                  ) : null}
                </div>
              </div>
              {renderDiffStatusBadge(row.status, locale)}
            </div>

            <dl className="card-fields">
              <div className="card-field">
                <dt className="card-field-label">
                  {tx("Bağımsız doğrulama", "Independent verification", locale)}
                </dt>
                <dd
                  className={
                    row.isTabular
                      ? "card-field-value num"
                      : "card-field-value"
                  }
                >
                  {row.canaryText}
                </dd>
              </div>
              <div className="card-field">
                <dt className="card-field-label">
                  {tx("Çıkarıcı çıktısı", "Extractor output", locale)}
                </dt>
                <dd
                  className={
                    row.isTabular
                      ? "card-field-value num"
                      : "card-field-value"
                  }
                >
                  {row.extractorText}
                </dd>
              </div>
            </dl>
          </li>
        ))}
      </ul>
    </>
  );
}

export function ExploreWorkspace({
  detail,
  session,
  probation = null,
  isMutating = false,
  onApprove,
  onReject,
  onReExplore,
  onDeleteSource,
  browserAvailable = false,
  now,
}: ExploreWorkspaceProps) {
  const { locale } = useLocale();
  const rejectFeedbackId = useId();
  const rejectFeedbackErrorId = useId();
  const retryFeedbackId = useId();
  const retryFeedbackErrorId = useId();
  const reExploreFeedbackId = useId();
  const reExploreFeedbackErrorId = useId();
  const confirmResetId = useId();

  const [showRejectFeedback, setShowRejectFeedback] = useState(false);
  const [rejectFeedback, setRejectFeedback] = useState("");
  const [retryFeedback, setRetryFeedback] = useState("");
  const [reExploreFeedback, setReExploreFeedback] = useState("");
  const [confirmReset, setConfirmReset] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [retryUrl, setRetryUrl] = useState(detail.seed_url);
  // 0 means "save the source, but do not check it on its own".
  const [scheduleChoice, setScheduleChoice] = useState(DEFAULT_SCHEDULE_INTERVAL_S);
  const retryUrlId = useId();
  const scheduleChoiceId = useId();
  const [feedbackError, setFeedbackError] = useState<string | null>(null);
  // Fields the user switched off before approval, keyed by session so a new proposal resets it.
  const [untrackedChoice, setUntrackedChoice] = useState<{
    readonly sessionId: string | null;
    readonly names: readonly string[];
  }>({ sessionId: null, names: [] });
  const sessionIdForChoice = session?.session_id ?? null;
  const userUntracked =
    untrackedChoice.sessionId === sessionIdForChoice ? untrackedChoice.names : [];
  const toggleFieldTracking = (fieldName: string): void => {
    setUntrackedChoice((prev) => {
      const current = prev.sessionId === sessionIdForChoice ? prev.names : [];
      const names = current.includes(fieldName)
        ? current.filter((name) => name !== fieldName)
        : [...current, fieldName];
      return { sessionId: sessionIdForChoice, names };
    });
  };

  const scopedProbationFailure: ProbationVerificationDTO | null =
    probation !== null &&
    probation !== undefined &&
    probation.source_id === detail.source_id
      ? (probation.latest_failure ?? null)
      : null;

  const latestFailure: ProbationVerificationDTO | null =
    detail.latest_probation_failure ?? scopedProbationFailure;

  const sessionId = session?.session_id ?? null;
  const sessionState = session?.state ?? null;
  const latestFailureId = latestFailure?.verification_id ?? null;

  // Reset all local confirmation/feedback state across source, session, state, or failure transitions.
  useEffect(() => {
    setConfirmReset(false);
    setConfirmDelete(false);
    setRetryUrl(detail.seed_url);
    setScheduleChoice(DEFAULT_SCHEDULE_INTERVAL_S);
    setReExploreFeedback("");
    setRetryFeedback("");
    setShowRejectFeedback(false);
    setRejectFeedback("");
    setFeedbackError(null);
  }, [detail.source_id, detail.seed_url, sessionId, sessionState, latestFailureId]);

  const isUnapproved = detail.active_spec_version === null;
  const deleteControl =
    isUnapproved && onDeleteSource !== undefined ? (
      <button
        type="button"
        className="btn quiet explore-btn-danger"
        onClick={() => {
          if (confirmDelete) {
            invokeCallbackSafely(onDeleteSource(detail.source_id));
          } else {
            setConfirmDelete(true);
          }
        }}
        onBlur={() => setConfirmDelete(false)}
        disabled={isMutating}
      >
        {confirmDelete
          ? tx("Silmek için yeniden basın", "Press again to delete", locale)
          : tx("Kaynağı sil", "Delete source", locale)}
      </button>
    ) : null;

  // Sub-state A: active running exploration (or awaiting_approval before candidate_spec arrives)
  if (
    session !== null &&
    (session.state === "running" ||
      (session.state === "awaiting_approval" &&
        (session.candidate_spec === null ||
          session.candidate_spec === undefined)))
  ) {
    const turnsText = formatCount(session.turns_used, locale);
    const tokensText = formatCount(session.total_tokens, locale);

    return (
      <section
        className="explore-card explore-card--running"
        role="status"
        aria-live="polite"
        data-explore-state="running"
      >
        <div className="explore-card-head">
          <span className="explore-heading-icon">
            <CompassIcon />
          </span>
          <h2 className="explore-heading">
            {tx("Sayfa inceleniyor", "Inspecting page", locale)}
          </h2>
          <RefreshIcon className="spin" />
        </div>

        <p className="explore-progress-meta num">
          {locale === "en"
            ? `Turn ${turnsText}/${MAX_EXPLORE_TURNS} · ${tokensText} tokens`
            : `Tur ${turnsText}/${MAX_EXPLORE_TURNS} · ${tokensText} token`}
        </p>

        <p className="explore-copy">
          {tx(
            "Sayfa yapısı çözümleniyor, çıkarıcı kod ağsız Docker sandbox içinde test ediliyor.",
            "Analyzing page structure and testing the extractor code inside an isolated offline sandbox.",
            locale,
          )}
        </p>
      </section>
    );
  }

  // Sub-state B: candidate_spec ready for user preview approval & schema lock
  if (
    session !== null &&
    session.state === "awaiting_approval" &&
    session.candidate_spec !== null &&
    session.candidate_spec !== undefined
  ) {
    const spec = session.candidate_spec;
    const { derived, columns: previewColumns } = buildPreviewColumns(
      spec,
      locale,
    );
    const previewRows = buildPreviewRows(
      session.preview_records,
      spec,
      derived,
      locale,
    );
    const shownNote =
      previewRows.length > 0 && previewRows.length < session.preview_record_count
        ? locale === "en"
          ? `first ${formatCount(previewRows.length, locale)} of `
          : `ilk ${formatCount(previewRows.length, locale)} gösteriliyor · `
        : "";
    const exp = spec.expectations;
    const churnPct = Math.round(exp.max_churn_ratio * 100);
    const expectationsLine =
      locale === "en"
        ? `At least ${formatCount(exp.min_records, locale)} records · Up to ${formatCount(churnPct, locale)}% churn · ${exp.can_be_empty ? "Empty list allowed" : "Empty list disallowed"}`
        : `En az ${formatCount(exp.min_records, locale)} kayıt · En fazla %${formatCount(churnPct, locale)} değişim · ${exp.can_be_empty ? "Boş liste izinli" : "Boş liste yasak"}`;
    const sanitizedSummary = sanitizeSingleLineMessage(
      spec.summary,
      MAX_SUMMARY_LENGTH,
    );
    const candidateTierLabel = getAcquisitionModeLabel(spec.fetch_tier, locale);
    const candidateSeedUrl =
      typeof spec.candidate_seed_url === "string" &&
      spec.candidate_seed_url.trim().length > 0
        ? spec.candidate_seed_url.trim()
        : null;

    const handleRejectRetrySubmit = (
      event: FormEvent<HTMLFormElement>,
    ): void => {
      event.preventDefault();
      if (isMutating) {
        return;
      }
      const trimmed = rejectFeedback.trim();
      if (Array.from(trimmed).length > MAX_FEEDBACK_NOTE_LENGTH) {
        setFeedbackError(
          locale === "en"
            ? `Feedback note can be at most ${MAX_FEEDBACK_NOTE_LENGTH} characters.`
            : `Geri bildirim notu en fazla ${MAX_FEEDBACK_NOTE_LENGTH} karakter olabilir.`,
        );
        return;
      }
      setFeedbackError(null);
      invokeCallbackSafely(
        onReject(session.session_id, {
          retry: true,
          feedback_note: trimmed.length > 0 ? trimmed : null,
        }),
      );
    };

    return (
      <section
        className="explore-workspace explore-workspace--approval"
        data-explore-state="awaiting_approval"
        aria-label={tx("Önizleme onayı", "Preview approval", locale)}
      >
        <div className="explore-banner explore-banner--info" role="status">
          <ShieldCheckIcon />
          <div className="explore-banner-body">
            <p>
              {locale === "en" ? (
                <>
                  <strong>Are these the records you want to watch?</strong> Once
                  you approve, FarenAI checks the page on its own and tells you
                  about changes. The first{" "}
                  {formatCount(detail.probation_required_runs, locale)} checks are
                  double-checked by an independent model.
                </>
              ) : (
                <>
                  <strong>İzlemek istediğiniz kayıtlar bunlar mı?</strong>{" "}
                  Onayladığınızda FarenAI sayfayı kendiliğinden kontrol eder ve
                  değişiklikleri bildirir. İlk{" "}
                  {formatCount(detail.probation_required_runs, locale)} kontrol
                  bağımsız bir modelle ayrıca doğrulanır.
                </>
              )}
            </p>
          </div>
        </div>

        <div className="explore-section" data-section="preview-records">
          <div className="explore-section-head">
            <h2 className="explore-section-title">
              {tx("Çıkarılan Örnek Kayıtlar", "Extracted Sample Records", locale)}
            </h2>
            <p className="explore-meta num">
              {locale === "en"
                ? `${shownNote}${formatCount(session.preview_record_count, locale)} sample records · ${formatCount(session.turns_used, locale)} turns · ${formatCount(session.total_tokens, locale)} tokens`
                : `${shownNote}${formatCount(session.preview_record_count, locale)} örnek kayıt · ${formatCount(session.turns_used, locale)} tur · ${formatCount(session.total_tokens, locale)} token`}
            </p>
          </div>

          {previewRows.length === 0 ? (
            <p className="explore-empty-note" data-empty="preview-records">
              {tx(
                "Önizleme için örnek kayıt bulunamadı.",
                "No sample records found for preview.",
                locale,
              )}
            </p>
          ) : (
            <>
              <div className="tbl-wrap">
                <table className="tbl explore-preview-tbl">
                  <thead>
                    <tr>
                      <th scope="col">{derived.titleLabel}</th>
                      {previewColumns.map((column) => {
                        const headerClasses = [
                          column.align === "right" ? "col-num num" : "",
                          !column.tracked ? "col-untracked" : "",
                        ]
                          .filter((cls) => cls.length > 0)
                          .join(" ");

                        return (
                          <th
                            key={column.name}
                            scope="col"
                            className={
                              headerClasses.length > 0
                                ? headerClasses
                                : undefined
                            }
                            data-untracked={!column.tracked ? "true" : undefined}
                          >
                            <span>{column.label}</span>
                            {!column.tracked ? (
                              <>
                                {" "}
                                <span className="explore-col-hint">
                                  {tx("İzlenmez", "Not tracked", locale)}
                                </span>
                              </>
                            ) : null}
                          </th>
                        );
                      })}
                      {derived.urlField !== null ? (
                        <th scope="col" className="col-action">
                          <span className="sr-only">
                            {tx("Bağlantı", "Link", locale)}
                          </span>
                        </th>
                      ) : null}
                    </tr>
                  </thead>
                  <tbody>
                    {previewRows.map((row) => {
                      const showKey = row.title !== row.recordKey;
                      return (
                        <tr key={row.rowKey}>
                          <td className="col-title">
                            <div className="row-primary">
                              <span className="row-title">{row.title}</span>
                              {showKey ? (
                                <div className="row-meta">
                                  <span className="row-key num">
                                    {row.recordKey}
                                  </span>
                                </div>
                              ) : null}
                            </div>
                          </td>

                          {previewColumns.map((column) => {
                            const isNumeric = column.align === "right";
                            const isTabular =
                              isNumeric || column.field.type === "date";
                            const cellClasses = [
                              isNumeric ? "col-num" : "",
                              isTabular ? "num" : "",
                              !column.tracked ? "col-untracked" : "",
                            ]
                              .filter((cls) => cls.length > 0)
                              .join(" ");

                            return (
                              <td
                                key={column.name}
                                className={
                                  cellClasses.length > 0
                                    ? cellClasses
                                    : undefined
                                }
                                data-untracked={
                                  !column.tracked ? "true" : undefined
                                }
                              >
                                {renderPreviewColumnCell(
                                  row.record,
                                  column,
                                  locale,
                                )}
                              </td>
                            );
                          })}

                          {derived.urlField !== null ? (
                            <td className="col-action">
                              {renderPreviewExternalLink(row, locale)}
                            </td>
                          ) : null}
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>

              <ul
                className="cards explore-preview-cards"
                aria-label={tx(
                  "Örnek kayıtlar (mobil)",
                  "Sample records (mobile)",
                  locale,
                )}
              >
                {previewRows.map((row) => {
                  const showKey = row.title !== row.recordKey;
                  return (
                    <li key={row.rowKey} className="card">
                      <div className="card-head">
                        <div className="card-title-block">
                          <div className="row-primary">
                            <span className="row-title">{row.title}</span>
                            {showKey ? (
                              <div className="row-meta">
                                <span className="row-key num">
                                  {row.recordKey}
                                </span>
                              </div>
                            ) : null}
                          </div>
                        </div>
                        {derived.urlField !== null
                          ? renderPreviewExternalLink(row, locale)
                          : null}
                      </div>

                      {previewColumns.length > 0 ? (
                        <dl className="card-fields">
                          {previewColumns.map((column) => {
                            const isNumeric = column.align === "right";
                            const isTabular =
                              isNumeric || column.field.type === "date";
                            const fieldClasses = [
                              "card-field",
                              isNumeric ? "card-field--num" : "",
                              !column.tracked ? "card-field--untracked" : "",
                            ]
                              .filter((cls) => cls.length > 0)
                              .join(" ");

                            return (
                              <div
                                key={column.name}
                                className={fieldClasses}
                                data-untracked={
                                  !column.tracked ? "true" : undefined
                                }
                              >
                                <dt className="card-field-label">
                                  <span>{column.label}</span>
                                  {!column.tracked ? (
                                    <>
                                      {" "}
                                      <span className="explore-col-hint">
                                        {tx("İzlenmez", "Not tracked", locale)}
                                      </span>
                                    </>
                                  ) : null}
                                </dt>
                                <dd
                                  className={
                                    isTabular
                                      ? "card-field-value num"
                                      : "card-field-value"
                                  }
                                >
                                  {renderPreviewColumnCell(
                                    row.record,
                                    column,
                                    locale,
                                  )}
                                </dd>
                              </div>
                            );
                          })}
                        </dl>
                      ) : null}
                    </li>
                  );
                })}
              </ul>
            </>
          )}
        </div>

        <div
          className="explore-section explore-schema-box"
          data-section="schema-lock"
        >
          <h2 className="explore-section-title">
            {tx(
              "İzlenecek bilgiler",
              "What will be watched",
              locale,
            )}
          </h2>

          <div className="explore-schema-row">
            <span className="explore-schema-label">
              {tx("Kayıtları ayırt eden alan:", "Records are told apart by:", locale)}
            </span>
            <div className="explore-key-list">
              {spec.record_key.map((keyName) => {
                const keyField = spec.record_schema.fields.find(
                  (field) => field.name === keyName,
                );
                return (
                  <span
                    key={keyName}
                    className="explore-key-badge"
                    data-key-field={keyName}
                  >
                    {keyField !== undefined
                      ? getFieldLabel(keyField, locale)
                      : keyName}
                  </span>
                );
              })}
            </div>
          </div>

          <div className="explore-schema-row explore-schema-row--fields">
            <span className="explore-schema-label">
              {tx("Alanlar:", "Fields:", locale)}
            </span>
            <ul className="explore-field-list">
              {spec.record_schema.fields.map((field) => {
                const isTracked =
                  field.track_changes && !userUntracked.includes(field.name);
                const canToggle = field.track_changes;
                return (
                <li
                  key={field.name}
                  className={
                    isTracked
                      ? "explore-field-item"
                      : "explore-field-item explore-field-item--untracked"
                  }
                  data-field-name={field.name}
                >
                  <span className="explore-field-name">
                    {getFieldLabel(field, locale)}
                  </span>
                  <span className="explore-tag explore-tag--type">
                    {tx(...FIELD_TYPE_LABELS[field.type], locale)}
                  </span>
                  {field.required ? (
                    <span className="explore-tag explore-tag--required">
                      {tx("Zorunlu", "Required", locale)}
                    </span>
                  ) : null}
                  {canToggle ? (
                    <button
                      type="button"
                      className={
                        isTracked
                          ? "explore-tag explore-tag--tracked explore-tag--toggle"
                          : "explore-tag explore-tag--untracked explore-tag--toggle"
                      }
                      aria-pressed={isTracked}
                      aria-label={
                        isTracked
                          ? tx(
                              `${getFieldLabel(field, locale)}: değişiklikleri izleniyor. İzlemeyi kapat.`,
                              `${getFieldLabel(field, locale)}: changes tracked. Stop tracking.`,
                              locale,
                            )
                          : tx(
                              `${getFieldLabel(field, locale)}: değişiklikleri izlenmiyor. İzlemeyi aç.`,
                              `${getFieldLabel(field, locale)}: changes not tracked. Track changes.`,
                              locale,
                            )
                      }
                      disabled={isMutating}
                      onClick={() => toggleFieldTracking(field.name)}
                    >
                      {isTracked
                        ? tx("Değişiklik izlenir", "Tracked", locale)
                        : tx("İzlenmez", "Not tracked", locale)}
                    </button>
                  ) : (
                    <span className="explore-tag explore-tag--untracked">
                      {tx("İzlenmez", "Not tracked", locale)}
                    </span>
                  )}
                </li>
                );
              })}
            </ul>
            <p className="explore-field-hint">
              {tx(
                "İzlenen bir alan değiştiğinde uyarı gelir. Sıra, puan, oy ya da görüntülenme gibi sürekli değişen alanların etiketine tıklayıp izlemeyi kapatabilirsiniz. Alan listesi onaydan sonra değişmez.",
                "A tracked field raises an alert when it changes. Click the tag of fields that change all the time (rank, score, votes, views) to stop tracking them. The list of fields is fixed after approval.",
                locale,
              )}
            </p>
          </div>

          <div className="explore-schema-row">
            <span className="explore-schema-label">
              {tx("Olağan sayılan sınırlar:", "Limits treated as normal:", locale)}
            </span>
            <p className="explore-expectations num">{expectationsLine}</p>
          </div>

          {candidateTierLabel !== null ? (
            <div className="explore-schema-row" data-schema-tier={spec.fetch_tier}>
              <span className="explore-schema-label">
                {tx("Okuma yöntemi:", "Reading mode:", locale)}
              </span>
              <span
                className="explore-tag explore-tag--tier"
                data-fetch-tier={spec.fetch_tier}
              >
                {candidateTierLabel}
              </span>
            </div>
          ) : null}

          {spec.domain_changed ? (
            <div
              className="explore-alert explore-alert--warn"
              role="alert"
              data-warning="domain-changed"
            >
              <AlertTriangleIcon />
              <p className="explore-alert-text">
                {candidateSeedUrl !== null ? (
                  locale === "en" ? (
                    <>
                      This candidate points to a different domain (
                      <code className="explore-domain-url">
                        {candidateSeedUrl}
                      </code>
                      ). Verify the target address before approving.
                    </>
                  ) : (
                    <>
                      Bu aday kaynak farklı bir alan adına yönleniyor (
                      <code className="explore-domain-url">
                        {candidateSeedUrl}
                      </code>
                      ). Onaylamadan önce hedef adresi kontrol edin.
                    </>
                  )
                ) : (
                  tx(
                    "Bu aday kaynak farklı bir alan adına yönleniyor. Onaylamadan önce hedef adresi kontrol edin.",
                    "This candidate points to a different domain. Verify the target address before approving.",
                    locale,
                  )
                )}
              </p>
            </div>
          ) : null}

          {sanitizedSummary !== null ? (
            <details className="explore-model-note">
              <summary>
                {tx("Modelin notunu göster", "Show the model's note", locale)}
              </summary>
              <p>{sanitizedSummary}</p>
            </details>
          ) : null}
        </div>

        {isUnapproved ? (
          <div className="explore-field explore-schedule-choice">
            <label className="explore-field-label" htmlFor={scheduleChoiceId}>
              {tx("Sayfa ne sıklıkla kontrol edilsin?", "How often should the page be checked?", locale)}
            </label>
            <select
              id={scheduleChoiceId}
              name="approve-schedule"
              className="explore-select"
              value={String(scheduleChoice)}
              disabled={isMutating}
              onChange={(event) => setScheduleChoice(Number(event.target.value))}
            >
              {SCHEDULE_INTERVAL_PRESETS.map((seconds) => (
                <option key={seconds} value={String(seconds)}>
                  {tx(
                    `Her ${formatScheduleInterval(seconds, locale)}`,
                    `Every ${formatScheduleInterval(seconds, locale)}`,
                    locale,
                  )}
                </option>
              ))}
              <option value="0">
                {tx("Yalnızca ben istediğimde", "Only when I ask", locale)}
              </option>
            </select>
          </div>
        ) : null}

        <div className="explore-actions explore-actions--sticky">
          <button
            type="button"
            className="btn primary"
            onClick={() => {
              const options: ExploreApproveOptions = {
                ...(userUntracked.length > 0
                  ? { untrackedFields: userUntracked }
                  : {}),
                ...(isUnapproved
                  ? scheduleChoice === 0
                    ? { scheduleEnabled: false }
                    : { scheduleIntervalS: scheduleChoice }
                  : {}),
              };
              invokeCallbackSafely(onApprove(session.session_id, options));
            }}
            disabled={isMutating}
            aria-busy={isMutating}
          >
            <CheckCircleIcon />
            <span>
              {tx(
                "Onayla ve izlemeyi başlat",
                "Approve & start monitoring",
                locale,
              )}
            </span>
          </button>
        </div>

        <div className="explore-actions">
          <button
            type="button"
            className="btn quiet"
            aria-expanded={showRejectFeedback}
            onClick={() => {
              setFeedbackError(null);
              setShowRejectFeedback((open) => !open);
            }}
            disabled={isMutating}
          >
            {tx("Geri bildirimle yeniden dene", "Retry with feedback", locale)}
          </button>

          <button
            type="button"
            className="btn quiet"
            onClick={() => {
              invokeCallbackSafely(
                onReject(session.session_id, {
                  retry: false,
                  feedback_note: null,
                }),
              );
            }}
            disabled={isMutating}
          >
            {tx("İptal et", "Cancel", locale)}
          </button>

          {deleteControl}
        </div>

        {showRejectFeedback ? (
          <form
            className="explore-feedback-form"
            onSubmit={handleRejectRetrySubmit}
            noValidate
          >
            {feedbackError !== null ? (
              <div
                id={rejectFeedbackErrorId}
                className="explore-alert explore-alert--danger"
                role="alert"
              >
                <AlertOctagonIcon />
                <p className="explore-alert-text">{feedbackError}</p>
              </div>
            ) : null}

            <div className="explore-field">
              <label
                className="explore-field-label"
                htmlFor={rejectFeedbackId}
              >
                {tx(
                  "Geri bildirim notu (isteğe bağlı)",
                  "Feedback note (optional)",
                  locale,
                )}
              </label>
              <input
                id={rejectFeedbackId}
                name="reject-feedback-note"
                type="text"
                className="explore-input"
                maxLength={MAX_FEEDBACK_NOTE_LENGTH}
                value={rejectFeedback}
                onChange={(event) => setRejectFeedback(event.target.value)}
                placeholder={tx(
                  "Örn: Başlık yerine burs adını al, görüntülenme sayısını izleme",
                  "e.g. Use the grant title instead of the heading, do not track view counts",
                  locale,
                )}
                disabled={isMutating}
                aria-invalid={feedbackError !== null ? true : undefined}
                aria-describedby={
                  feedbackError !== null ? rejectFeedbackErrorId : undefined
                }
              />
            </div>

            <div className="explore-actions">
              <button
                type="submit"
                className="btn primary"
                disabled={isMutating}
                aria-busy={isMutating}
              >
                <RefreshIcon className={isMutating ? "spin" : undefined} />
                <span>{tx("Yeniden incele", "Inspect again", locale)}</span>
              </button>

              <button
                type="button"
                className="btn quiet"
                onClick={() => {
                  setShowRejectFeedback(false);
                  setRejectFeedback("");
                  setFeedbackError(null);
                }}
                disabled={isMutating}
              >
                {tx("Vazgeç", "Cancel", locale)}
              </button>
            </div>
          </form>
        ) : null}
      </section>
    );
  }

  // Sub-state D: independent verification failure return (while not running or awaiting_approval)
  if (latestFailure !== null) {
    const schemaFieldMap = new Map<string, FieldDef>();
    for (const field of detail.record_schema?.fields ?? []) {
      schemaFieldMap.set(field.name, field);
    }

    const sanitizedFailureDetail = localizeDiagnosticMessage(
      latestFailure.detail,
      MAX_ERROR_DETAIL_LENGTH,
      locale,
    );
    const subsequentFailureReason =
      session?.state === "failed"
        ? localizeDiagnosticMessage(
            session.failure_reason,
            MAX_ERROR_DETAIL_LENGTH,
            locale,
          )
        : null;
    const failureTimestamp =
      typeof latestFailure.created_at === "string" &&
      latestFailure.created_at.trim().length > 0
        ? latestFailure.created_at
        : null;

    const triggerReExplore = (resetSchema: boolean): void => {
      if (isMutating) {
        return;
      }
      if (resetSchema && !confirmReset) {
        return;
      }
      const trimmed = reExploreFeedback.trim();
      if (Array.from(trimmed).length > MAX_FEEDBACK_NOTE_LENGTH) {
        setFeedbackError(
          locale === "en"
            ? `Feedback note can be at most ${MAX_FEEDBACK_NOTE_LENGTH} characters.`
            : `Geri bildirim notu en fazla ${MAX_FEEDBACK_NOTE_LENGTH} karakter olabilir.`,
        );
        return;
      }
      setFeedbackError(null);
      invokeCallbackSafely(
        onReExplore(detail.source_id, {
          feedback_note: trimmed.length > 0 ? trimmed : null,
          confirm_schema_reset: resetSchema,
        }),
      );
    };

    const handleKeepSchemaSubmit = (
      event: FormEvent<HTMLFormElement>,
    ): void => {
      event.preventDefault();
      triggerReExplore(false);
    };

    return (
      <section
        className="explore-workspace explore-workspace--canary-failed"
        data-explore-state="canary_failed"
        aria-label={tx(
          "Bağımsız doğrulama başarısızlığı",
          "Independent verification mismatch",
          locale,
        )}
      >
        <div className="explore-banner explore-banner--danger" role="alert">
          <AlertOctagonIcon />
          <div className="explore-banner-body">
            <p>
              {locale === "en" ? (
                <>
                  <strong>
                    Independent verification did not match the extractor output.
                  </strong>{" "}
                  The source returned to page inspection; your locked schema and
                  existing records are preserved.
                </>
              ) : (
                <>
                  <strong>
                    Bağımsız doğrulama, çıkarıcı çıktısıyla uyuşmadı.
                  </strong>{" "}
                  Kaynak yeniden incelemeye döndü; şema kilidi ve mevcut
                  kayıtlarınız korundu.
                </>
              )}
            </p>
            {failureTimestamp !== null ? (
              <p className="explore-banner-meta">
                {tx("Son doğrulama:", "Last verification:", locale)}{" "}
                <time dateTime={failureTimestamp}>
                  {formatTimestampTr(failureTimestamp, now, locale)}
                </time>
              </p>
            ) : null}
            {sanitizedFailureDetail !== null ? (
              <code className="state-banner-detail">
                {sanitizedFailureDetail}
              </code>
            ) : null}
            {subsequentFailureReason !== null ? (
              <p
                className="explore-subsequent-error"
                data-subsequent-explore-error="true"
              >
                <strong>
                  {tx(
                    "Son yeniden inceleme başarısız oldu:",
                    "Latest re-inspection failed:",
                    locale,
                  )}
                </strong>{" "}
                <code className="state-banner-detail">
                  {subsequentFailureReason}
                </code>
              </p>
            ) : null}
          </div>
        </div>

        <div className="explore-section" data-section="verification-diff">
          <h2 className="explore-section-title">
            {tx(
              "Bağımsız Doğrulama Karşılaştırma Tablosu",
              "Independent Verification Comparison",
              locale,
            )}
          </h2>
          {renderDiffTable(latestFailure.diff_table, schemaFieldMap, locale)}
        </div>

        <form
          className="explore-feedback-form"
          onSubmit={handleKeepSchemaSubmit}
          noValidate
        >
          {feedbackError !== null ? (
            <div
              id={reExploreFeedbackErrorId}
              className="explore-alert explore-alert--danger"
              role="alert"
            >
              <AlertOctagonIcon />
              <p className="explore-alert-text">{feedbackError}</p>
            </div>
          ) : null}

          <div className="explore-field">
            <label
              className="explore-field-label"
              htmlFor={reExploreFeedbackId}
            >
              {tx(
                "Yeniden inceleme notu (isteğe bağlı)",
                "Re-inspection note (optional)",
                locale,
              )}
            </label>
            <input
              id={reExploreFeedbackId}
              name="reexplore-feedback-note"
              type="text"
              className="explore-input"
              maxLength={MAX_FEEDBACK_NOTE_LENGTH}
              value={reExploreFeedback}
              onChange={(event) => setReExploreFeedback(event.target.value)}
              placeholder={tx(
                "Örn: Tutar bilgisini üçüncü sütundan al, başlık etiketini koru",
                "e.g. Read the amount from the third column and keep the title label",
                locale,
              )}
              disabled={isMutating}
              aria-invalid={feedbackError !== null ? true : undefined}
              aria-describedby={
                feedbackError !== null ? reExploreFeedbackErrorId : undefined
              }
            />
          </div>

          <div className="explore-actions">
            <button
              type="submit"
              className="btn primary"
              disabled={isMutating}
              aria-busy={isMutating}
            >
              <RefreshIcon className={isMutating ? "spin" : undefined} />
              <span>
                {tx(
                  "Şemayı koruyarak yeniden incele",
                  "Re-inspect keeping schema",
                  locale,
                )}
              </span>
            </button>
          </div>
        </form>

        <div className="explore-reset-box">
          <h3 className="explore-reset-title">
            {tx("Şema kilidini sıfırla", "Reset locked schema", locale)}
          </h3>
          <p className="explore-reset-copy">
            {tx(
              "Onayladığınızda mevcut kayıtlar ve başlangıç durumu sıfırlanır; geçmiş değişiklik akışı korunur.",
              "When confirmed, current records and baseline state are cleared; historical change feed is preserved.",
              locale,
            )}
          </p>

          <div className="explore-checkbox-row">
            <input
              id={confirmResetId}
              name="confirm-schema-reset"
              type="checkbox"
              className="explore-checkbox"
              checked={confirmReset}
              onChange={(event) => setConfirmReset(event.target.checked)}
              disabled={isMutating}
            />
            <label className="explore-checkbox-label" htmlFor={confirmResetId}>
              {tx(
                "Mevcut kayıtların ve başlangıç durumunun sıfırlanacağını onaylıyorum",
                "I confirm that current records and baseline state will be cleared",
                locale,
              )}
            </label>
          </div>

          <div className="explore-actions">
            <button
              type="button"
              className="btn quiet explore-btn-danger"
              disabled={!confirmReset || isMutating}
              aria-busy={isMutating}
              onClick={() => triggerReExplore(true)}
            >
              {tx(
                "Şema kilidini sıfırlayarak baştan incele",
                "Reset locked schema & inspect from scratch",
                locale,
              )}
            </button>
          </div>
        </div>
      </section>
    );
  }

  // Sub-state C: failed, rejected, or idle exploring without independent verification failure
  const isRejected = session?.state === "rejected";
  const recoveryState = isRejected ? "rejected" : "failed";
  const sanitizedFailureReason =
    session?.state === "failed"
      ? localizeDiagnosticMessage(
          session.failure_reason,
          MAX_ERROR_DETAIL_LENGTH,
          locale,
        )
      : null;

  const explainedFailure =
    session?.state === "failed"
      ? explainFailure(session.failure_reason, locale)
      : null;

  const submitRetry = (fetchTier?: "browser"): void => {
    if (isMutating) {
      return;
    }
    const nextUrl = normalizeSeedUrlInput(retryUrl);
    if (isUnapproved && !isSafeHttpUrl(nextUrl)) {
      setFeedbackError(
        tx(
          "Geçerli bir http:// veya https:// sayfa adresi girin.",
          "Enter a valid http:// or https:// page URL.",
          locale,
        ),
      );
      return;
    }
    const trimmed = retryFeedback.trim();
    if (Array.from(trimmed).length > MAX_FEEDBACK_NOTE_LENGTH) {
      setFeedbackError(
        locale === "en"
          ? `Feedback note can be at most ${MAX_FEEDBACK_NOTE_LENGTH} characters.`
          : `Geri bildirim notu en fazla ${MAX_FEEDBACK_NOTE_LENGTH} karakter olabilir.`,
      );
      return;
    }
    setFeedbackError(null);
    invokeCallbackSafely(
      onReExplore(detail.source_id, {
        feedback_note: trimmed.length > 0 ? trimmed : null,
        confirm_schema_reset: false,
        ...(isUnapproved && nextUrl !== detail.seed_url
          ? { seed_url: nextUrl }
          : {}),
        ...(fetchTier !== undefined ? { fetch_tier: fetchTier } : {}),
      }),
    );
  };

  const handleRetrySubmit = (event: FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    submitRetry();
  };

  return (
    <section
      className="explore-workspace explore-workspace--recovery"
      data-explore-state={recoveryState}
      aria-label={tx("İnceleme durumu", "Inspection status", locale)}
    >
      <div
        className={
          isRejected
            ? "explore-banner explore-banner--warn"
            : "explore-banner explore-banner--danger"
        }
        role="alert"
      >
        {isRejected ? <AlertTriangleIcon /> : <AlertOctagonIcon />}
        <div className="explore-banner-body">
          {isRejected ? (
            <p>
              {locale === "en" ? (
                <>
                  <strong>Inspection cancelled.</strong> You can add a feedback
                  note and inspect the page again.
                </>
              ) : (
                <>
                  <strong>İnceleme iptal edildi.</strong> İsterseniz geri
                  bildirim ekleyerek sayfayı yeniden inceleyebilirsiniz.
                </>
              )}
            </p>
          ) : session?.state === "failed" ? (
            <>
              <p>
                {locale === "en" ? (
                  <>
                    <strong>Page inspection could not finish.</strong> You can
                    add a feedback note and try again.
                  </>
                ) : (
                  <>
                    <strong>Sayfa incelemesi tamamlanamadı.</strong> Geri
                    bildirim ekleyerek yeniden deneyebilirsiniz.
                  </>
                )}
              </p>
              {explainedFailure !== null ? <p>{explainedFailure}</p> : null}
              {sanitizedFailureReason !== null ? (
                explainedFailure !== null ? (
                  <details className="explore-model-note">
                    <summary>
                      {tx("Teknik ayrıntı", "Technical detail", locale)}
                    </summary>
                    <code className="state-banner-detail">
                      {sanitizedFailureReason}
                    </code>
                  </details>
                ) : (
                  <code className="state-banner-detail">
                    {sanitizedFailureReason}
                  </code>
                )
              ) : null}
            </>
          ) : (
            <p>
              {locale === "en" ? (
                <>
                  <strong>No active page inspection.</strong> Inspect the page
                  again to generate sample records.
                </>
              ) : (
                <>
                  <strong>Aktif bir sayfa incelemesi bulunmuyor.</strong>{" "}
                  Sayfayı yeniden inceleyerek örnek kayıtları oluşturabilirsiniz.
                </>
              )}
            </p>
          )}
        </div>
      </div>

      <form
        className="explore-feedback-form"
        onSubmit={handleRetrySubmit}
        noValidate
      >
        {feedbackError !== null ? (
          <div
            id={retryFeedbackErrorId}
            className="explore-alert explore-alert--danger"
            role="alert"
          >
            <AlertOctagonIcon />
            <p className="explore-alert-text">{feedbackError}</p>
          </div>
        ) : null}

        {isUnapproved ? (
          <div className="explore-field">
            <label className="explore-field-label" htmlFor={retryUrlId}>
              {tx("Sayfa adresi", "Page address", locale)}
            </label>
            <input
              id={retryUrlId}
              name="retry-seed-url"
              type="url"
              inputMode="url"
              autoComplete="off"
              className="explore-input"
              value={retryUrl}
              onChange={(event) => setRetryUrl(event.target.value)}
              disabled={isMutating}
            />
          </div>
        ) : null}

        <div className="explore-field">
          <label className="explore-field-label" htmlFor={retryFeedbackId}>
            {tx(
              "Geri bildirim notu (isteğe bağlı)",
              "Feedback note (optional)",
              locale,
            )}
          </label>
          <input
            id={retryFeedbackId}
            name="retry-feedback-note"
            type="text"
            className="explore-input"
            maxLength={MAX_FEEDBACK_NOTE_LENGTH}
            value={retryFeedback}
            onChange={(event) => setRetryFeedback(event.target.value)}
            placeholder={tx(
              "Örn: Yalnızca ana listedeki güncel duyuruları çıkar",
              "e.g. Extract only current announcements from the main list",
              locale,
            )}
            disabled={isMutating}
            aria-invalid={feedbackError !== null ? true : undefined}
            aria-describedby={
              feedbackError !== null ? retryFeedbackErrorId : undefined
            }
          />
        </div>

        <div className="explore-actions">
          <button
            type="submit"
            className="btn primary"
            disabled={isMutating}
            aria-busy={isMutating}
          >
            <RefreshIcon className={isMutating ? "spin" : undefined} />
            <span>{tx("Yeniden incele", "Inspect again", locale)}</span>
          </button>

          {isUnapproved && browserAvailable && session?.state === "failed" ? (
            <button
              type="button"
              className="btn"
              disabled={isMutating}
              onClick={() => submitRetry("browser")}
            >
              {tx("Tarayıcıyla dene", "Try with the browser", locale)}
            </button>
          ) : null}

          {deleteControl}
        </div>
      </form>
    </section>
  );
}
