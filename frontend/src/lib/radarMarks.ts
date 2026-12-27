import { tx, type Locale } from "../i18n";
import type { RecordBands } from "./recordBands";
import { areTimestampsSameRun, formatCount, formatFieldValue } from "./format";
import {
  deriveTableColumns,
  getRecordTitle,
  getRecordUrl,
  parseBulkSummaryCounts,
  type BriefDTO,
  type LatestRunDiffs,
  type RecordDiffKind,
  type RecordDTO,
  type RecordLatestDiff,
  type SourceDetailDTO,
} from "./recordView";

/** One record as the radar stage shows it. */
export interface RadarMark {
  readonly key: string;
  readonly title: string;
  readonly url: string | null;
  /** Current value of the field the radar reports, already formatted. */
  readonly value: string;
  readonly before: string | null;
  readonly after: string | null;
  readonly kind: RecordDiffKind | null;
  /** 0..1 importance from the change summary; decides which labels survive when space is short. */
  readonly weight: number;
  readonly reason: string | null;
}

export const MAX_RADAR_MARKS = 150;
/** Longer values do not fit on a pole; the label then only says that the record changed. */
const MAX_POLE_VALUE_LENGTH = 14;

export function showsLatestDiffs(diffs: LatestRunDiffs): boolean {
  return diffs.isFromLatestRun && !diffs.latestIncidentFromLatestRun;
}

/**
 * When most of a list turns over, the server writes one event with counts instead of one per
 * record. The records that arrived with it are the ones first seen in that same check.
 */
export function markTurnover(
  diffs: LatestRunDiffs,
  records: readonly RecordDTO[],
): LatestRunDiffs {
  const event = diffs.latestBulkSummary;
  if (
    event === null ||
    !diffs.latestBulkSummaryFromLatestRun ||
    diffs.latestIncidentFromLatestRun
  ) {
    return diffs;
  }
  const arrived = records
    .filter(
      (record) =>
        record.status !== "gone" && areTimestampsSameRun(record.first_seen, event.created_at),
    )
    .map((record): [string, RecordLatestDiff] => [
      record.record_key,
      { kind: "new", event, changedFields: [], before: null, after: null },
    ]);
  return {
    ...diffs,
    isFromLatestRun: true,
    byRecordKey: { ...Object.fromEntries(arrived), ...diffs.byRecordKey },
  };
}

/**
 * What the latest check found, in one sentence. A list that turned over completely is reported
 * from its counts; otherwise the summary written for this very check is used. `null` means the
 * page falls back to the plain record count.
 */
export function buildStageHeadline(
  diffs: LatestRunDiffs,
  brief: BriefDTO | null,
  locale: Locale,
): string | null {
  if (diffs.latestBulkSummaryFromLatestRun && diffs.latestBulkSummary !== null) {
    const counts = parseBulkSummaryCounts(diffs.latestBulkSummary);
    const added = formatCount(counts.newCount, locale);
    const gone = formatCount(counts.goneCount, locale);
    return tx(
      `Liste yenilendi: ${added} yeni kayıt geldi, ${gone} kayıt kalktı`,
      `The list turned over: ${added} new, ${gone} removed`,
      locale,
    );
  }
  if (brief === null || brief.status === "pending" || !diffs.isFromLatestRun) {
    return null;
  }
  const headline = brief.headline.trim();
  return headline.length > 0 ? headline : null;
}

export function buildRadarMarks(
  detail: SourceDetailDTO,
  records: readonly RecordDTO[],
  diffs: LatestRunDiffs,
  brief: BriefDTO | null,
  locale: Locale,
  bands: RecordBands | null = null,
): readonly RadarMark[] {
  const columns = deriveTableColumns(detail.record_schema, detail.record_key, locale);
  const numeric = columns.columns.find((column) => column.align === "right") ?? null;
  const shown = numeric ?? columns.columns[0] ?? null;
  const showDiffs = showsLatestDiffs(diffs);
  const notes = new Map((brief?.items ?? []).map((item) => [item.record_key, item]));

  const rows = records.flatMap((record) => {
    const diff = showDiffs ? (diffs.byRecordKey[record.record_key] ?? null) : null;
    // Records that left the page earlier are history, not part of the current picture.
    if (record.status === "gone" && diff === null) {
      return [];
    }
    let before: string | null = null;
    let after: string | null = null;
    if (diff?.kind === "changed" && diff.before !== null && diff.after !== null) {
      const names = diff.changedFields;
      const column =
        (numeric !== null && names.includes(numeric.name) ? numeric : null) ??
        columns.columns.find((item) => names.includes(item.name)) ??
        null;
      if (column !== null) {
        const from = formatFieldValue(diff.before[column.name], column.field, locale);
        const to = formatFieldValue(diff.after[column.name], column.field, locale);
        if (from.length <= MAX_POLE_VALUE_LENGTH && to.length <= MAX_POLE_VALUE_LENGTH) {
          before = from;
          after = to;
        }
      }
    }
    const note = notes.get(record.record_key);
    const raw = numeric !== null ? record.data[numeric.name] : null;
    const mark: RadarMark = {
      key: record.record_key,
      title: getRecordTitle(record, columns.titleField),
      url: getRecordUrl(record, columns.urlField),
      value:
        shown !== null
          ? formatFieldValue(record.data[shown.name], shown.field, locale)
          : "",
      before,
      after,
      kind: diff?.kind ?? null,
      weight: note?.score ?? 0,
      reason: note !== undefined && note.reason.trim().length > 0 ? note.reason.trim() : null,
    };
    return [{ mark, rank: typeof raw === "number" && Number.isFinite(raw) ? raw : null }];
  });

  // With bands the nearest day sits closest to the centre, whatever order the page uses.
  if (bands !== null) {
    const order = new Map(
      bands.bands.flatMap((band) => band.recordKeys).map((key, index) => [key, index]),
    );
    const at = (key: string): number => order.get(key) ?? order.size;
    rows.sort((a, b) => at(a.mark.key) - at(b.mark.key));
  }
  // Largest values sit closest to the centre; without a number the page order is kept.
  if (numeric !== null) {
    rows.sort((a, b) => (b.rank ?? -Infinity) - (a.rank ?? -Infinity) || 0);
  }
  if (rows.length <= MAX_RADAR_MARKS) {
    return rows.map((row) => row.mark);
  }
  const changed = rows.filter((row) => row.mark.kind !== null).slice(0, MAX_RADAR_MARKS);
  const room = MAX_RADAR_MARKS - changed.length;
  const keep = new Set(
    [...changed, ...rows.filter((row) => row.mark.kind === null).slice(0, room)].map(
      (row) => row.mark.key,
    ),
  );
  return rows.filter((row) => keep.has(row.mark.key)).map((row) => row.mark);
}
