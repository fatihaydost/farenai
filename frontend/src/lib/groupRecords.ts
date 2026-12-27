import type { SourceSummaryDTO } from "../api/sourcesClient";
import { tx, type Locale } from "../i18n";
import { buildRecordBands } from "./recordBands";
import { deriveTableColumns, getRecordTitle, getRecordUrl, type RecordDTO, type SourceDetailDTO } from "./recordView";

export type NewsKind = "new" | "changed";

/** The records of one source, as far as they are loaded, and what its last check found. */
export interface SourceRecords {
  readonly detail: SourceDetailDTO;
  readonly records: readonly RecordDTO[];
}

export interface GroupRow {
  readonly key: string;
  readonly source: SourceSummaryDTO;
  readonly title: string;
  readonly url: string | null;
  /** ISO day, or `null` when the source has no date to order by. */
  readonly day: string | null;
  readonly news: NewsKind | null;
}

export interface GroupRowSection {
  readonly key: string;
  readonly label: string;
  /** Set when the section holds the undated records of one source. */
  readonly source: SourceSummaryDTO | null;
  readonly rows: readonly GroupRow[];
}

const DAY = /^\d{4}-\d{2}-\d{2}/;

function isoDay(date: Date): string {
  const pad = (value: number): string => String(value).padStart(2, "0");
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

function monthLabel(day: string, now: Date, locale: Locale): string {
  const date = new Date(`${day.slice(0, 7)}-15T12:00:00Z`);
  const isThisYear = day.startsWith(String(now.getFullYear()));
  return new Intl.DateTimeFormat(locale === "en" ? "en-GB" : "tr-TR", {
    month: "long",
    timeZone: "UTC",
    ...(isThisYear ? {} : { year: "numeric" }),
  }).format(date);
}

/**
 * One list out of all sources: what the last check brought, what lies ahead, then the past by
 * month. A calendar only adds the days ahead, since its past days are no news. Sources without a
 * usable date keep their own order and stand below under their own names.
 */
export function buildGroupSections(
  sources: readonly SourceSummaryDTO[],
  loaded: Readonly<Record<string, SourceRecords>>,
  news: Readonly<Record<string, Readonly<Record<string, NewsKind>>>>,
  now: Date,
  locale: Locale,
): readonly GroupRowSection[] {
  const today = isoDay(now);
  const fresh: GroupRow[] = [];
  const ahead: GroupRow[] = [];
  const past: GroupRow[] = [];
  const undated: GroupRowSection[] = [];

  for (const source of sources) {
    const entry = loaded[source.source_id];
    if (entry === undefined) {
      continue;
    }
    const { detail, records } = entry;
    const columns = deriveTableColumns(detail.record_schema, detail.record_key, locale);
    const field = buildRecordBands(detail, records, now, locale)?.field ?? null;
    const found = news[source.source_id] ?? {};
    const rows = records.map((record): GroupRow => {
      const value = field === null ? null : record.data[field];
      return {
        key: `${source.source_id}:${record.record_key}`,
        source,
        title: getRecordTitle(record, columns.titleField),
        url: getRecordUrl(record, columns.urlField),
        day: typeof value === "string" && DAY.test(value) ? value.slice(0, 10) : null,
        news: found[record.record_key] ?? null,
      };
    });
    fresh.push(...rows.filter((row) => row.news !== null));
    const calm = rows.filter((row) => row.news === null);
    if (field === null) {
      if (calm.length > 0) {
        undated.push({ key: source.source_id, label: source.name, source, rows: calm });
      }
      continue;
    }
    const later = calm.filter((row) => row.day !== null && row.day > today);
    ahead.push(...later);
    if (later.length === 0) {
      past.push(...calm.filter((row) => row.day !== null));
    }
  }

  const newest = (a: GroupRow, b: GroupRow): number => (b.day ?? "").localeCompare(a.day ?? "");
  const sections: GroupRowSection[] = [
    { key: "news", label: tx("Son kontrolde gelenler", "From the last check", locale), source: null, rows: fresh.sort(newest) },
    { key: "ahead", label: tx("Yaklaşan", "Coming up", locale), source: null, rows: ahead.sort((a, b) => -newest(a, b)) },
  ];
  for (const row of past.sort(newest)) {
    const key = (row.day ?? "").slice(0, 7);
    const last = sections.at(-1);
    if (last?.key === key) {
      (last.rows as GroupRow[]).push(row);
    } else {
      sections.push({ key, label: monthLabel(row.day ?? "", now, locale), source: null, rows: [row] });
    }
  }
  return [...sections, ...undated].filter((section) => section.rows.length > 0);
}
