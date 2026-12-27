import { tx, type Locale } from "../i18n";
import { formatDateTr, formatDayMonth } from "./format";
import { deriveTableColumns, type RecordDTO, type SourceDetailDTO } from "./recordView";

/**
 * Records by age. The radar draws one ring per band and the list shows the same bands as headings,
 * so the distance from the centre and the place in the list say the same thing.
 */
export interface RecordBand {
  readonly key: string;
  readonly label: string;
  readonly recordKeys: readonly string[];
}

export interface RecordBands {
  /** Name of the date field the bands come from. */
  readonly field: string;
  readonly bands: readonly RecordBand[];
}

const DAY = 86_400_000;
const ISO_DAY = /^(\d{4})-(\d{2})-(\d{2})/;
/** Below this share of dated records the dates cannot carry the picture. */
const MIN_DATED_SHARE = 0.6;

function dayOf(value: unknown): number | null {
  const match = typeof value === "string" ? ISO_DAY.exec(value.trim()) : null;
  if (match === null) {
    return null;
  }
  const at = Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3]));
  return Number.isFinite(at) ? at : null;
}

/**
 * `null` when the source has no usable date, or when a number already orders the records.
 * A list with dates ahead (a calendar) starts with the nearest one instead of the newest.
 */
export function buildRecordBands(
  detail: SourceDetailDTO,
  records: readonly RecordDTO[],
  now: Date,
  locale: Locale,
): RecordBands | null {
  const { columns } = deriveTableColumns(detail.record_schema, detail.record_key, locale);
  const field = columns.find((column) => column.field.type === "date")?.name;
  if (field === undefined || columns.some((column) => column.align === "right")) {
    return null;
  }
  const today = Date.UTC(now.getFullYear(), now.getMonth(), now.getDate());
  const dated = records.flatMap((record) => {
    const at = dayOf(record.data[field]);
    return at === null ? [] : [{ key: record.record_key, days: (at - today) / DAY }];
  });
  if (dated.length === 0 || dated.length < records.length * MIN_DATED_SHARE) {
    return null;
  }

  const ahead = dated.filter((item) => item.days > 0).sort((a, b) => a.days - b.days);
  const past = dated.filter((item) => item.days <= 0).sort((a, b) => b.days - a.days);
  const datedKeys = new Set(dated.map((item) => item.key));
  const undated = records.filter((record) => !datedKeys.has(record.record_key));

  const within = (
    items: typeof dated,
    from: number,
    to: number,
  ): readonly string[] =>
    items
      .filter((item) => Math.abs(item.days) >= from && Math.abs(item.days) < to)
      .map((item) => item.key);

  const all: readonly RecordBand[] = [
    { key: "ahead-30", label: tx("30 gün içinde", "Next 30 days", locale), recordKeys: within(ahead, 0, 31) },
    { key: "ahead-90", label: tx("3 ay içinde", "Next 3 months", locale), recordKeys: within(ahead, 31, 92) },
    { key: "ahead-far", label: tx("Daha ileride", "Later", locale), recordKeys: within(ahead, 92, Infinity) },
    { key: "past-7", label: tx("Son 7 gün", "Last 7 days", locale), recordKeys: within(past, 0, 8) },
    { key: "past-30", label: tx("Son 30 gün", "Last 30 days", locale), recordKeys: within(past, 8, 31) },
    { key: "past-365", label: tx("Son 1 yıl", "Last year", locale), recordKeys: within(past, 31, 366) },
    { key: "past-far", label: tx("Daha eski", "Older", locale), recordKeys: within(past, 366, Infinity) },
    {
      key: "undated",
      label: tx("Tarihsiz", "No date", locale),
      recordKeys: undated.map((record) => record.record_key),
    },
  ];
  return { field, bands: all.filter((band) => band.recordKeys.length > 0) };
}

/** How many of the drawn records fall in each band, in the same order as the marks. */
export function countBands(
  marks: readonly { readonly key: string }[],
  bands: RecordBands | null,
): readonly { readonly label: string; readonly count: number }[] {
  if (bands === null) {
    return [];
  }
  const drawn = new Set(marks.map((mark) => mark.key));
  return bands.bands
    .map((band) => ({
      label: band.label,
      count: band.recordKeys.filter((key) => drawn.has(key)).length,
    }))
    .filter((band) => band.count > 0);
}

/** "19 Ara" while the year goes without saying, the full date otherwise; other text stays as it is. */
export function formatRecordDay(value: unknown, now: Date, locale: Locale): string {
  if (typeof value !== "string" || value.trim().length === 0) {
    return "";
  }
  const at = dayOf(value);
  if (at === null) {
    return formatDateTr(value, locale);
  }
  const near = Math.abs(at - now.getTime()) < 183 * DAY;
  return formatDayMonth(value, near ? new Date(at) : now, locale);
}
