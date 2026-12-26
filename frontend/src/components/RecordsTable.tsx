import { Fragment, useState, type ReactNode } from "react";

import { useLocale, type Locale } from "../i18n";
import {
  formatCount,
  formatDateTr,
  formatFieldValue,
  formatTimestampTr,
  isSafeHttpUrl,
} from "../lib/format";
import { showsLatestDiffs } from "../lib/radarMarks";
import { formatRecordDay, type RecordBands } from "../lib/recordBands";
import {
  deriveTableColumns,
  getRecordTitle,
  getRecordUrl,
  type DerivedTableColumns,
  type FieldDef,
  type LatestRunDiffs,
  type RecordDTO,
  type RecordLatestDiff,
  type RecordsFilterMode,
  type SourceDetailDTO,
  type SourceOperationalState,
  type TableColumn,
} from "../lib/recordView";
import {
  ArrowRightIcon,
  ClockIcon,
  ExternalLinkIcon,
  InboxIcon,
  MinusCircleIcon,
  RefreshIcon,
  SearchIcon,
} from "./Icons";

export interface RecordsTableProps {
  readonly detail: SourceDetailDTO;
  readonly records: readonly RecordDTO[];
  readonly latestRunDiffs: LatestRunDiffs;
  readonly operationalState: SourceOperationalState;
  readonly isStale?: boolean;
  readonly hasActiveFilter?: boolean;
  readonly filterMode?: RecordsFilterMode;
  readonly searchQuery?: string;
  readonly onClearFilters?: () => void;
  readonly hasMore?: boolean;
  readonly isLoadingMore?: boolean;
  readonly onLoadMore?: () => void;
  readonly isRunning?: boolean;
  readonly onTriggerRun?: () => void;
  /** Extra content under records that changed in the latest check, keyed by record key. */
  readonly annotations?: Readonly<Record<string, ReactNode>>;
  /** Age bands of the radar; the narrow list uses them as its headings. */
  readonly bands?: RecordBands | null;
  readonly now?: Date;
}

interface RowPresentation {
  readonly record: RecordDTO;
  readonly title: string;
  readonly safeUrl: string | null;
  readonly latestDiff: RecordLatestDiff | null;
  readonly isGone: boolean;
  readonly hasMarkAccent: boolean;
  readonly urlChanged: boolean;
}

interface RowGroup {
  readonly key: string;
  readonly label: string | null;
  readonly rows: readonly RowPresentation[];
}

function deriveRowPresentation(
  record: RecordDTO,
  columns: DerivedTableColumns,
  showLatestDiffs: boolean,
  latestRunDiffs: LatestRunDiffs,
): RowPresentation {
  const title = getRecordTitle(record, columns.titleField);
  const safeUrl = getRecordUrl(record, columns.urlField);
  const latestDiff = showLatestDiffs
    ? (latestRunDiffs.byRecordKey[record.record_key] ?? null)
    : null;
  const isGone = record.status === "gone" || latestDiff?.kind === "gone";
  const hasMarkAccent =
    !isGone && (latestDiff?.kind === "new" || latestDiff?.kind === "changed");
  const urlChanged =
    !isGone &&
    latestDiff?.kind === "changed" &&
    columns.urlField !== null &&
    latestDiff.changedFields.includes(columns.urlField.name);

  return {
    record,
    title,
    safeUrl,
    latestDiff,
    isGone,
    hasMarkAccent,
    urlChanged,
  };
}

function getFieldAfterValue(
  fieldName: string,
  latestDiff: RecordLatestDiff,
  fallbackValue: unknown,
): unknown {
  if (
    latestDiff.after !== null &&
    Object.prototype.hasOwnProperty.call(latestDiff.after, fieldName)
  ) {
    return latestDiff.after[fieldName];
  }
  return fallbackValue;
}

function renderFieldDiffValue(
  field: FieldDef,
  latestDiff: RecordLatestDiff,
  currentValue: unknown,
  locale: Locale,
): ReactNode {
  const afterRaw = getFieldAfterValue(field.name, latestDiff, currentValue);
  const afterFormatted = formatFieldValue(afterRaw, field, locale);

  if (latestDiff.before === null) {
    return <strong className="diff-new">{afterFormatted}</strong>;
  }

  const beforeFormatted = formatFieldValue(
    latestDiff.before[field.name],
    field,
    locale,
  );
  if (beforeFormatted === afterFormatted) {
    return afterFormatted;
  }

  return (
    <span className="diff-inline" data-field-diff={field.name}>
      <del className="diff-old">{beforeFormatted}</del>{" "}
      <span className="diff-arrow" aria-hidden="true">
        →
      </span>{" "}
      <strong className="diff-new">{afterFormatted}</strong>
    </span>
  );
}

function renderRowTitle(
  row: RowPresentation,
  titleField: FieldDef | null,
  locale: Locale,
): ReactNode {
  if (row.isGone) {
    return <s className="row-title row-title--gone">{row.title}</s>;
  }

  if (
    titleField !== null &&
    row.latestDiff?.kind === "changed" &&
    row.latestDiff.changedFields.includes(titleField.name)
  ) {
    return (
      <span className="row-title">
        {renderFieldDiffValue(
          titleField,
          row.latestDiff,
          row.record.data[titleField.name],
          locale,
        )}
      </span>
    );
  }

  return <span className="row-title">{row.title}</span>;
}

function renderRowStateBadge(
  row: RowPresentation,
  locale: Locale,
): ReactNode | null {
  if (row.isGone) {
    return (
      <span className="row-state row-state--gone">
        <MinusCircleIcon />
        <span>{locale === "en" ? "Removed" : "Kalktı"}</span>
      </span>
    );
  }

  if (row.latestDiff?.kind === "new") {
    return (
      <span className="row-state row-state--new">
        <span className="diff-dot" aria-hidden="true" />
        <span>{locale === "en" ? "New" : "Yeni"}</span>
      </span>
    );
  }

  if (row.latestDiff?.kind === "changed") {
    return (
      <span className="row-state row-state--changed">
        <ArrowRightIcon />
        <span>{locale === "en" ? "Changed" : "Değişti"}</span>
      </span>
    );
  }

  return null;
}

function getHost(url: string): string | null {
  try {
    return new URL(url).hostname.replace(/^www\./, "");
  } catch {
    return null;
  }
}

/** A web address says little under a title; its site does, when it is another site. */
function getRowOrigin(row: RowPresentation, sourceHost: string | null): string | null {
  const key = row.record.record_key;
  // A key that starts with the title only repeats it.
  const repeatsTitle = key.startsWith(row.title);
  if (!isSafeHttpUrl(key)) {
    return repeatsTitle ? null : key;
  }
  const host = getHost(row.safeUrl ?? key);
  return host === sourceHost ? null : host;
}

function renderRowPrimaryBlock(
  row: RowPresentation,
  columns: DerivedTableColumns,
  sourceHost: string | null,
  locale: Locale,
  annotation: ReactNode = null,
): ReactNode {
  const stateBadge = renderRowStateBadge(row, locale);
  const origin =
    columns.titleField !== null || row.title !== row.record.record_key
      ? getRowOrigin(row, sourceHost)
      : null;

  return (
    <div className="row-primary">
      {renderRowTitle(row, columns.titleField, locale)}
      {origin !== null || stateBadge !== null ? (
        <div className="row-meta">
          {stateBadge}
          {origin !== null && stateBadge !== null ? " " : null}
          {origin !== null ? <span className="row-key num">{origin}</span> : null}
        </div>
      ) : null}
      {annotation}
    </div>
  );
}

function isColumnChanged(row: RowPresentation, column: TableColumn): boolean {
  return (
    !row.isGone &&
    row.latestDiff?.kind === "changed" &&
    row.latestDiff.changedFields.includes(column.name)
  );
}

function renderColumnValue(
  row: RowPresentation,
  column: TableColumn,
  locale: Locale,
): ReactNode {
  const currentValue = row.record.data[column.name];

  if (isColumnChanged(row, column) && row.latestDiff !== null) {
    return renderFieldDiffValue(
      column.field,
      row.latestDiff,
      currentValue,
      locale,
    );
  }

  return formatFieldValue(currentValue, column.field, locale);
}

function renderExternalLink(
  row: RowPresentation,
  locale: Locale,
): ReactNode | null {
  if (row.safeUrl === null) {
    return null;
  }

  return (
    <a
      className={row.urlChanged ? "icon-link icon-link--changed" : "icon-link"}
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

function getRowModifierClass(
  base: "row" | "card",
  row: RowPresentation,
): string {
  if (row.isGone) {
    return `${base} ${base}--gone`;
  }
  if (row.latestDiff?.kind === "new") {
    return `${base} ${base}--new`;
  }
  if (row.latestDiff?.kind === "changed") {
    return `${base} ${base}--changed`;
  }
  return base;
}

function renderEmptyFilterMessage(
  searchQuery: string | undefined,
  filterMode: RecordsFilterMode | undefined,
  hasMore: boolean,
  locale: Locale,
): { readonly title: string; readonly detail: string } {
  if (typeof searchQuery === "string" && searchQuery.trim().length > 0) {
    if (locale === "en") {
      return hasMore
        ? {
            title: "No loaded records match your search.",
            detail:
              "Use Load more to inspect remaining records or clear the filter.",
          }
        : {
            title: "No records match your search.",
            detail: "Try a different keyword or clear the filter.",
          };
    }
    return hasMore
      ? {
          title: "Yüklenen kayıtlar içinde aramanızla eşleşen kayıt yok.",
          detail:
            "Daha fazla yükle ile kalan kayıtları kontrol edin veya filtreyi temizleyin.",
        }
      : {
          title: "Aramanızla eşleşen kayıt yok.",
          detail: "Farklı bir anahtar kelime deneyin veya filtreyi temizleyin.",
        };
  }

  if (filterMode === "changed") {
    if (locale === "en") {
      return hasMore
        ? {
            title: "No loaded records changed in the latest check.",
            detail:
              "Use Load more to inspect remaining records or switch the filter to All.",
          }
        : {
            title: "No records changed in the latest check.",
            detail: "Switch the filter to All to view every record.",
          };
    }
    return hasMore
      ? {
          title: "Yüklenen kayıtlar içinde son kontrolde değişen kayıt yok.",
          detail:
            "Daha fazla yükle ile kalan kayıtları kontrol edin veya filtreyi Tümü olarak değiştirin.",
        }
      : {
          title: "Son kontrolde değişen kayıt yok.",
          detail: "Tüm kayıtları görmek için filtreyi Tümü olarak değiştirin.",
        };
  }

  if (filterMode === "gone") {
    if (locale === "en") {
      return hasMore
        ? {
            title: "No loaded records were removed.",
            detail:
              "Use Load more to inspect remaining records or switch the filter to All.",
          }
        : {
            title: "No removed records.",
            detail: "Switch the filter to All to view every record.",
          };
    }
    return hasMore
      ? {
          title: "Yüklenen kayıtlar içinde kaldırılan kayıt yok.",
          detail:
            "Daha fazla yükle ile kalan kayıtları kontrol edin veya filtreyi Tümü olarak değiştirin.",
        }
      : {
          title: "Kaldırılan kayıt yok.",
          detail: "Tüm kayıtları görmek için filtreyi Tümü olarak değiştirin.",
        };
  }

  if (locale === "en") {
    return hasMore
      ? {
          title: "No loaded records match this filter.",
          detail:
            "Use Load more to inspect remaining records or clear the filter.",
        }
      : {
          title: "No records match this filter.",
          detail: "Clear the filter to view every record.",
        };
  }
  return hasMore
    ? {
        title: "Yüklenen kayıtlar içinde bu filtreyle eşleşen kayıt yok.",
        detail:
          "Daha fazla yükle ile kalan kayıtları kontrol edin veya filtreyi temizleyin.",
      }
    : {
        title: "Bu filtreyle eşleşen kayıt yok.",
        detail: "Tüm kayıtları görmek için filtreyi temizleyin.",
      };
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
    <div className="load-more">
      <button
        type="button"
        className="btn quiet"
        onClick={onLoadMore}
        disabled={isLoadingMore}
        aria-busy={isLoadingMore}
      >
        {isLoadingMore
          ? locale === "en"
            ? "Loading…"
            : "Yükleniyor…"
          : locale === "en"
            ? "Load more"
            : "Daha fazla yükle"}
      </button>
    </div>
  );
}

function renderStaleFooter(
  lastHealthyAt: string | null,
  locale: Locale,
  now?: Date,
): ReactNode {
  return (
    <p className="stale-note" role="status" data-stale-footer="true">
      <ClockIcon />
      <span>
        {lastHealthyAt !== null ? (
          locale === "en" ? (
            <>
              These records are from the last healthy check on{" "}
              <time dateTime={lastHealthyAt}>
                {formatTimestampTr(lastHealthyAt, now, locale)}
              </time>
            </>
          ) : (
            <>
              Bu kayıtlar{" "}
              <time dateTime={lastHealthyAt}>
                {formatTimestampTr(lastHealthyAt, now, locale)}
              </time>{" "}
              itibarıyla son sağlıklı kontrolden
            </>
          )
        ) : locale === "en" ? (
          "These records are from the last healthy check"
        ) : (
          "Bu kayıtlar son sağlıklı kontrolden"
        )}
      </span>
    </p>
  );
}

/** Column name used while sorting by the title or by the first-seen date. */
const TITLE_COLUMN = "\u0000title";
const SEEN_COLUMN = "\u0000seen";
/** From this many rows on, a date shared by all of them is one sentence, not a column. */
const SHARED_DATE_MIN_ROWS = 4;

interface SortState {
  readonly column: string;
  readonly descending: boolean;
}

function getSortValue(row: RowPresentation, column: string): unknown {
  if (column === TITLE_COLUMN) {
    return row.title;
  }
  return column === SEEN_COLUMN ? row.record.first_seen : row.record.data[column];
}

function sortRows(
  rows: readonly RowPresentation[],
  sort: SortState,
  locale: Locale,
): readonly RowPresentation[] {
  const collator = new Intl.Collator(locale, { numeric: true, sensitivity: "base" });
  const isEmpty = (value: unknown): boolean =>
    value === null || value === undefined || value === "";
  return [...rows].sort((left, right) => {
    const a = getSortValue(left, sort.column);
    const b = getSortValue(right, sort.column);
    // Empty values stay at the end in both directions.
    if (isEmpty(a) || isEmpty(b)) {
      return Number(isEmpty(a)) - Number(isEmpty(b));
    }
    const order =
      typeof a === "number" && typeof b === "number"
        ? a - b
        : collator.compare(String(a), String(b));
    return sort.descending ? -order : order;
  });
}

function hasValue(value: unknown): boolean {
  return value !== null && value !== undefined && value !== "";
}

/** Splits the quiet rows by age; what changed in the last check keeps its place at the top. */
function groupByBand(
  groups: readonly RowGroup[],
  bands: RecordBands | null,
): readonly RowGroup[] {
  if (bands === null) {
    return groups;
  }
  return groups.flatMap((group) => {
    if (group.key === "fresh") {
      return [group];
    }
    const byKey = new Map(group.rows.map((row) => [row.record.record_key, row]));
    return bands.bands
      .map((band) => ({
        key: band.key,
        label: band.label,
        rows: band.recordKeys.flatMap((key) => {
          const row = byKey.get(key);
          return row === undefined ? [] : [row];
        }),
      }))
      .filter((band) => band.rows.length > 0);
  });
}

export function RecordsTable({
  detail,
  records,
  latestRunDiffs,
  operationalState,
  isStale,
  hasActiveFilter = false,
  filterMode,
  searchQuery,
  onClearFilters,
  hasMore = false,
  isLoadingMore = false,
  onLoadMore,
  isRunning = false,
  onTriggerRun,
  annotations,
  bands = null,
  now,
}: RecordsTableProps) {
  const { locale, tx } = useLocale();
  const [sort, setSort] = useState<SortState | null>(null);
  const showLatestDiffs = showsLatestDiffs(latestRunDiffs);
  const effectiveIsStale =
    Boolean(isStale) || operationalState.isStale || detail.is_stale;

  const lastHealthyAt =
    typeof operationalState.lastHealthyAt === "string" &&
    operationalState.lastHealthyAt.trim().length > 0
      ? operationalState.lastHealthyAt
      : typeof detail.last_healthy_at === "string" &&
          detail.last_healthy_at.trim().length > 0
        ? detail.last_healthy_at
        : null;

  const isFilteredEmpty =
    hasActiveFilter ||
    (typeof searchQuery === "string" && searchQuery.trim().length > 0) ||
    (filterMode !== undefined && filterMode !== "all");

  if (records.length === 0) {
    if (operationalState.isPreFirstRun) {
      const canTriggerRun =
        onTriggerRun !== undefined && detail.graduation_state !== "exploring";
      return (
        <section
          className="records-section"
          aria-label={tx("Kayıt listesi", "Records list")}
        >
          <div className="empty-state" data-empty="pre-first-run">
            <span className="empty-state-icon">
              <InboxIcon />
            </span>
            <p className="empty-state-body">
              <strong>
                {tx(
                  "Bu kaynakta henüz kayıt yok.",
                  "No records for this source yet.",
                )}
              </strong>{" "}
              {tx(
                "İlk kontrol sayfadaki listeyi başlangıç olarak kaydeder, bildirim göndermez.",
                "The first check saves the current list as a baseline without sending alerts.",
              )}
            </p>
            {canTriggerRun ? (
              <button
                type="button"
                className="btn primary"
                onClick={onTriggerRun}
                disabled={isRunning}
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
          </div>
        </section>
      );
    }

    if (isFilteredEmpty) {
      const emptyCopy = renderEmptyFilterMessage(
        searchQuery,
        filterMode,
        hasMore,
        locale,
      );
      const loadMoreControl = renderLoadMoreControl(
        hasMore,
        isLoadingMore,
        onLoadMore,
        locale,
      );

      return (
        <section
          className="records-section"
          aria-label={tx("Kayıt listesi", "Records list")}
        >
          <div className="empty-state" data-empty="no-match">
            <span className="empty-state-icon">
              <SearchIcon />
            </span>
            <p className="empty-state-body">
              <strong>{emptyCopy.title}</strong> {emptyCopy.detail}
            </p>
            {onClearFilters !== undefined ? (
              <button
                type="button"
                className="btn quiet"
                onClick={onClearFilters}
              >
                {tx("Filtreyi temizle", "Clear filter")}
              </button>
            ) : null}
          </div>
          {loadMoreControl !== null ? (
            <div className="table-footer">{loadMoreControl}</div>
          ) : null}
        </section>
      );
    }

    return (
      <section
        className="records-section"
        aria-label={tx("Kayıt listesi", "Records list")}
      >
        <div className="empty-state" data-empty="empty">
          <span className="empty-state-icon">
            <InboxIcon />
          </span>
          <p className="empty-state-body">
            <strong>
              {tx(
                "Bu kaynakta gösterilecek kayıt yok.",
                "No records to display for this source.",
              )}
            </strong>{" "}
            {tx(
              "Yeni bir kontrol yapıldığında kayıtlar burada listelenir.",
              "Records will appear here after the next check.",
            )}
          </p>
        </div>
        {effectiveIsStale ? (
          <div className="table-footer">
            {renderStaleFooter(lastHealthyAt, locale, now)}
          </div>
        ) : null}
      </section>
    );
  }

  const columns = deriveTableColumns(
    detail.record_schema,
    detail.record_key,
    locale,
  );
  // When the whole list arrived in the last check, one sentence says it instead of every row.
  const isAllNew =
    showLatestDiffs &&
    latestRunDiffs.latestBulkSummaryFromLatestRun &&
    records.length >= SHARED_DATE_MIN_ROWS &&
    records.every((record) => latestRunDiffs.byRecordKey[record.record_key]?.kind === "new");
  const pageRows = records.map((record) =>
    deriveRowPresentation(record, columns, showLatestDiffs && !isAllNew, latestRunDiffs),
  );
  const rows = sort === null ? pageRows : sortRows(pageRows, sort, locale);

  const seenDays = new Set(
    records.map((record) => formatDateTr(record.first_seen, locale)),
  );
  const sharedSeenDay =
    records.length >= SHARED_DATE_MIN_ROWS && seenDays.size === 1
      ? ([...seenDays][0] ?? null)
      : null;
  const showFirstSeenColumn =
    sharedSeenDay === null &&
    !columns.columns.some((column) => column.name === "first_seen");

  // In page order, what changed comes first and says so; a chosen order is left alone.
  const freshRows = rows.filter((row) => row.latestDiff !== null);
  const groups: readonly RowGroup[] =
    sort !== null || freshRows.length === 0 || freshRows.length === rows.length
      ? [{ key: "all", label: null, rows }]
      : [
          {
            key: "fresh",
            label: tx("Son kontrolde değişenler", "Changed in the last check"),
            rows: freshRows,
          },
          {
            key: "same",
            label: tx("Aynı kalanlar", "Unchanged"),
            rows: rows.filter((row) => row.latestDiff === null),
          },
        ];
  /** The narrow list is read top to bottom like the rings from the centre out. */
  const listGroups = groupByBand(groups, sort === null ? bands : null);
  const dayField = bands?.field ?? null;
  const columnCount =
    1 +
    columns.columns.length +
    (showFirstSeenColumn ? 1 : 0) +
    (columns.urlField !== null ? 1 : 0);
  const sourceHost = getHost(detail.seed_url);

  /** Numbers and dates start with the largest; a third click returns to page order. */
  const renderSortHeader = (
    column: string,
    label: string,
    className: string | undefined,
    startsDescending: boolean,
  ): ReactNode => {
    const active = sort?.column === column ? sort : null;
    return (
      <th
        key={column}
        scope="col"
        className={className}
        aria-sort={
          active === null ? undefined : active.descending ? "descending" : "ascending"
        }
      >
        <button
          type="button"
          className="th-sort"
          onClick={() =>
            setSort(
              active === null
                ? { column, descending: startsDescending }
                : active.descending === startsDescending
                  ? { column, descending: !startsDescending }
                  : null,
            )
          }
        >
          {label}
        </button>
      </th>
    );
  };

  const loadMoreControl = renderLoadMoreControl(
    hasMore,
    isLoadingMore,
    onLoadMore,
    locale,
  );
  const showFooter = effectiveIsStale || loadMoreControl !== null;

  return (
    <section
      className="records-section"
      aria-label={tx("Kayıt listesi", "Records list")}
    >
      {sharedSeenDay !== null ? (
        <p className="records-note" data-all-new={isAllNew ? "true" : undefined}>
          {isAllNew ? (
            <span className="row-state row-state--new">
              <span className="diff-dot" aria-hidden="true" />
              <span>{tx("Hepsi yeni", "All new")}</span>
            </span>
          ) : null}
          {isAllNew ? " " : null}
          {tx(
            isAllNew
              ? `Son kontrolde geldi, ${sharedSeenDay}.`
              : `Hepsi ilk kez ${sharedSeenDay} tarihinde görüldü.`,
            isAllNew
              ? `Arrived in the last check, ${sharedSeenDay}.`
              : `All first seen on ${sharedSeenDay}.`,
          )}
        </p>
      ) : null}
      <div className="tbl-wrap">
        <table className="tbl tbl--records">
          <thead>
            <tr>
              {renderSortHeader(TITLE_COLUMN, columns.titleLabel, "col-title", false)}
              {columns.columns.map((column) =>
                renderSortHeader(
                  column.name,
                  column.label,
                  column.align === "right" ? "col-num num" : undefined,
                  column.align === "right" || column.field.type === "date",
                ),
              )}
              {showFirstSeenColumn
                ? renderSortHeader(
                    SEEN_COLUMN,
                    tx("İlk görülme", "First seen"),
                    "col-seen",
                    true,
                  )
                : null}
              {columns.urlField !== null ? (
                <th scope="col" className="col-action">
                  <span className="sr-only">{tx("Bağlantı", "Link")}</span>
                </th>
              ) : null}
            </tr>
          </thead>

          {groups.map((group) => (
          <tbody key={group.key} data-group={group.key}>
            {group.label !== null ? (
              <tr className="row-group">
                <th scope="rowgroup" colSpan={columnCount}>
                  {group.label}{" "}
                  <span className="num">{formatCount(group.rows.length, locale)}</span>
                </th>
              </tr>
            ) : null}
            {group.rows.map((row) => (
              <tr
                key={row.record.record_key}
                className={getRowModifierClass("row", row)}
                data-record-key={row.record.record_key}
                data-status={row.record.status}
                data-diff={row.latestDiff?.kind}
                data-accent={row.hasMarkAccent ? "mark" : undefined}
              >
                <td className="col-title">
                  {renderRowPrimaryBlock(
                    row,
                    columns,
                    sourceHost,
                    locale,
                    row.latestDiff !== null ? annotations?.[row.record.record_key] : null,
                  )}
                </td>

                {columns.columns.map((column) => {
                  const isNumeric = column.align === "right";
                  const isTabular = isNumeric || column.field.type === "date";
                  const changed = isColumnChanged(row, column);
                  const cellClasses = [
                    isNumeric ? "col-num" : "",
                    isTabular ? "num" : "",
                    changed ? "cell-changed" : "",
                  ]
                    .filter((name) => name.length > 0)
                    .join(" ");

                  return (
                    <td
                      key={column.name}
                      className={cellClasses.length > 0 ? cellClasses : undefined}
                    >
                      {renderColumnValue(row, column, locale)}
                    </td>
                  );
                })}

                {showFirstSeenColumn ? (
                  <td className="col-seen num">
                    {row.record.first_seen.trim().length > 0 ? (
                      <time dateTime={row.record.first_seen}>
                        {formatDateTr(row.record.first_seen, locale)}
                      </time>
                    ) : (
                      "—"
                    )}
                  </td>
                ) : null}

                {columns.urlField !== null ? (
                  <td className="col-action">
                    {renderExternalLink(row, locale)}
                  </td>
                ) : null}
              </tr>
            ))}
          </tbody>
          ))}
        </table>
      </div>

      <ul
        className="cards"
        aria-label={tx("Kayıt listesi (mobil)", "Records list (mobile)")}
      >
        {listGroups.map((group) => (
          <Fragment key={group.key}>
            {group.label !== null ? (
              <li className="cards-head" data-group={group.key}>
                {group.label}
              </li>
            ) : null}
            {group.rows.map((row) => {
              const day =
                dayField !== null
                  ? formatRecordDay(row.record.data[dayField], now ?? new Date(), locale)
                  : "";
              const dayColumn = columns.columns.find((column) => column.name === dayField);
              const dayChanged = dayColumn !== undefined && isColumnChanged(row, dayColumn);
              // A day that moved needs room for both dates, so it joins the fields below the title.
              const fields = columns.columns.filter(
                (column) =>
                  isColumnChanged(row, column) ||
                  (column.name !== dayField && hasValue(row.record.data[column.name])),
              );
              return (
                <li
                  key={row.record.record_key}
                  className={getRowModifierClass("card", row)}
                  data-record-key={row.record.record_key}
                  data-status={row.record.status}
                  data-diff={row.latestDiff?.kind}
                  data-accent={row.hasMarkAccent ? "mark" : undefined}
                >
                  <div className="card-head">
                    <div className="card-title-block">
                      {renderRowPrimaryBlock(
                        row,
                        columns,
                        sourceHost,
                        locale,
                        row.latestDiff !== null ? annotations?.[row.record.record_key] : null,
                      )}
                    </div>
                    {dayColumn !== undefined && day.length > 0 && !dayChanged ? (
                      <span className="card-day num">
                        <span className="sr-only">{dayColumn.label}: </span>
                        {day}
                      </span>
                    ) : null}
                    {columns.urlField !== null ? renderExternalLink(row, locale) : null}
                  </div>

                  {fields.length > 0 ? (
                    <dl className="card-fields">
                      {fields.map((column) => {
                        const isNumeric = column.align === "right";
                        const isTabular = isNumeric || column.field.type === "date";
                        const changed = isColumnChanged(row, column);
                        const valueClasses = [
                          "card-field-value",
                          isTabular ? "num" : "",
                          changed ? "cell-changed" : "",
                        ]
                          .filter((name) => name.length > 0)
                          .join(" ");

                        return (
                          <div
                            key={column.name}
                            className={isNumeric ? "card-field card-field--num" : "card-field"}
                          >
                            <dt className="card-field-label">{column.label}</dt>
                            <dd className={valueClasses}>
                              {renderColumnValue(row, column, locale)}
                            </dd>
                          </div>
                        );
                      })}
                    </dl>
                  ) : null}
                </li>
              );
            })}
          </Fragment>
        ))}
      </ul>

      {showFooter ? (
        <div className="table-footer">
          {effectiveIsStale
            ? renderStaleFooter(lastHealthyAt, locale, now)
            : null}
          {loadMoreControl}
        </div>
      ) : null}
    </section>
  );
}
