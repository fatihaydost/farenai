import { Fragment, useId, type ReactNode } from "react";

import { useLocale, type Locale } from "../i18n";
import { formatCount, formatTimestampTr } from "../lib/format";
import {
  filterRecords,
  formatLatestRunSummaryTr,
  type LatestRunDiffs,
  type RecordDTO,
  type RecordsFilterMode,
} from "../lib/recordView";
import {
  ArrowRightIcon,
  ClockIcon,
  MinusCircleIcon,
  SearchIcon,
} from "./Icons";

export interface RecordsFilterCounts {
  readonly all: number;
  readonly changed: number;
  readonly gone: number;
}

export interface RecordsToolbarProps {
  readonly query: string;
  readonly onQueryChange: (query: string) => void;
  readonly filter: RecordsFilterMode;
  readonly onFilterChange: (filter: RecordsFilterMode) => void;
  readonly counts: RecordsFilterCounts;
  readonly latestRunDiffs: LatestRunDiffs;
  readonly onOpenChanges: () => void;
  readonly hasMoreRecords?: boolean;
  /** The chosen filter already shows everything, even if other pages are not loaded. */
  readonly isListComplete?: boolean;
  readonly loadedCount?: number;
  readonly totalCount?: number;
  readonly searchPlaceholder?: string;
  readonly now?: Date;
}

/** As many records as a phone shows at once. */
const FEW_RECORDS = 8;

interface FilterOption {
  readonly mode: RecordsFilterMode;
  readonly label: string;
}

interface SummaryPart {
  readonly kind: "new" | "changed" | "gone";
  readonly glyph: ReactNode;
  readonly label: string;
}

function getFilterOptions(locale: Locale): readonly FilterOption[] {
  return [
    { mode: "all", label: locale === "en" ? "All" : "Tümü" },
    { mode: "changed", label: locale === "en" ? "Changed" : "Değişenler" },
    { mode: "gone", label: locale === "en" ? "Removed" : "Kaldırılanlar" },
  ];
}

/**
 * Computes loaded-page segmented filter counts consistent with filterRecords and C1.
 */
export function deriveRecordsFilterCounts(
  records: readonly RecordDTO[],
  latestRunDiffs: LatestRunDiffs,
): RecordsFilterCounts {
  const changed = filterRecords(records, {
    query: "",
    filter: "changed",
    latestRunDiffs,
  }).length;
  const gone = filterRecords(records, {
    query: "",
    filter: "gone",
    latestRunDiffs,
  }).length;

  const all = filterRecords(records, {
    query: "",
    filter: "all",
    latestRunDiffs,
  }).length;

  return {
    all,
    changed,
    gone,
  };
}

function buildSummaryParts(
  latestRunDiffs: LatestRunDiffs,
  locale: Locale,
): SummaryPart[] {
  const { summary } = latestRunDiffs;
  const parts: SummaryPart[] = [];

  if (summary.newCount > 0) {
    parts.push({
      kind: "new",
      glyph: <span className="diff-dot" aria-hidden="true" />,
      label: `${formatCount(summary.newCount, locale)} ${locale === "en" ? "new" : "yeni"}`,
    });
  }
  if (summary.changedCount > 0) {
    parts.push({
      kind: "changed",
      glyph: <ArrowRightIcon />,
      label: `${formatCount(summary.changedCount, locale)} ${locale === "en" ? "changed" : "değişti"}`,
    });
  }
  if (summary.goneCount > 0) {
    parts.push({
      kind: "gone",
      glyph: <MinusCircleIcon />,
      label: `${formatCount(summary.goneCount, locale)} ${locale === "en" ? "gone" : "kaldırıldı"}`,
    });
  }

  return parts;
}

function renderSummaryAction(
  latestRunDiffs: LatestRunDiffs,
  onOpenChanges: () => void,
  locale: Locale,
  now?: Date,
): ReactNode | null {
  if (
    latestRunDiffs.latestBulkSummaryFromLatestRun ||
    latestRunDiffs.latestIncidentFromLatestRun
  ) {
    return null;
  }

  if (
    latestRunDiffs.isFromLatestRun &&
    formatLatestRunSummaryTr(latestRunDiffs.summary, locale) !== null
  ) {
    const parts = buildSummaryParts(latestRunDiffs, locale);
    if (parts.length === 0) {
      return null;
    }

    const summaryPartsText = parts.map((part) => part.label).join(" · ");
    const prefix = locale === "en" ? "Last check:" : "Son kontrolde:";

    return (
      <button
        type="button"
        className="toolbar-summary"
        data-summary-mode="latest-run"
        aria-label={`${prefix} ${summaryPartsText}`}
        onClick={onOpenChanges}
      >
        <span className="toolbar-summary-prefix">{prefix}</span>{" "}
        <span className="toolbar-summary-parts">
          {parts.map((part, index) => (
            <Fragment key={part.kind}>
              {index > 0 ? (
                <>
                  {" "}
                  <span className="sep" aria-hidden="true">
                    ·
                  </span>{" "}
                </>
              ) : null}
              <span
                className={`toolbar-summary-part toolbar-summary-part--${part.kind}`}
              >
                {part.glyph}
                <span className="num">{part.label}</span>
              </span>
            </Fragment>
          ))}
        </span>
      </button>
    );
  }

  const historicalChangeAt =
    !latestRunDiffs.isFromLatestRun &&
    typeof latestRunDiffs.latestChangeAt === "string" &&
    latestRunDiffs.latestChangeAt.trim().length > 0
      ? latestRunDiffs.latestChangeAt
      : null;

  if (historicalChangeAt !== null) {
    return (
      <button
        type="button"
        className="toolbar-summary toolbar-summary--muted"
        data-summary-mode="historical"
        onClick={onOpenChanges}
      >
        <ClockIcon />
        <span>
          {locale === "en" ? "Last change" : "Son değişiklik"}{" "}
          <time dateTime={historicalChangeAt}>
            {formatTimestampTr(historicalChangeAt, now, locale)}
          </time>
        </span>
      </button>
    );
  }

  return null;
}

export function RecordsToolbar({
  query,
  onQueryChange,
  filter,
  onFilterChange,
  counts,
  latestRunDiffs,
  onOpenChanges,
  hasMoreRecords = false,
  isListComplete = false,
  loadedCount,
  totalCount,
  searchPlaceholder,
  now,
}: RecordsToolbarProps) {
  const { locale, tx } = useLocale();
  const searchInputId = useId();
  const effectiveSearchPlaceholder =
    searchPlaceholder ?? tx("Kayıt ara", "Search records");
  const filterOptions = getFilterOptions(locale);
  // A filter that would show nothing is not offered, unless unloaded pages may still match it.
  const shownOptions = filterOptions.filter(
    (option) =>
      option.mode === "all" ||
      option.mode === filter ||
      counts[option.mode] > 0 ||
      (hasMoreRecords && (option.mode === "gone" || latestRunDiffs.isFromLatestRun)),
  );
  const summaryAction = renderSummaryAction(
    latestRunDiffs,
    onOpenChanges,
    locale,
    now,
  );

  const showDetailedScopeCounts =
    hasMoreRecords &&
    loadedCount !== undefined &&
    totalCount !== undefined &&
    totalCount > loadedCount;

  return (
    <div
      className="toolbar"
      // On a phone a list that fits the screen needs no search above it.
      data-few={counts.all <= FEW_RECORDS && query.length === 0 && !hasMoreRecords ? "true" : undefined}
    >
      <div className="toolbar-controls">
        <label className="search" htmlFor={searchInputId}>
          <span className="sr-only">{effectiveSearchPlaceholder}</span>
          <SearchIcon />
          <input
            id={searchInputId}
            name="records-search"
            type="search"
            className="search-input"
            value={query}
            onChange={(event) => onQueryChange(event.target.value)}
            placeholder={effectiveSearchPlaceholder}
          />
        </label>

        {shownOptions.length > 1 ? (
        <div
          className="seg"
          role="group"
          aria-label={tx("Kayıt filtresi", "Record filter")}
        >
          {shownOptions.map((option) => {
            const isActive = filter === option.mode;
            const count = counts[option.mode];

            return (
              <button
                key={option.mode}
                type="button"
                className={isActive ? "seg-btn is-active" : "seg-btn"}
                aria-pressed={isActive}
                onClick={() => onFilterChange(option.mode)}
              >
                <span>{option.label}</span>
                {!hasMoreRecords ? (
                  <>
                    {" "}
                    <span className="seg-count num">
                      {formatCount(count, locale)}
                    </span>
                  </>
                ) : null}
              </button>
            );
          })}
        </div>
        ) : null}

        {hasMoreRecords && !isListComplete ? (
          <span className="toolbar-scope" data-scope="loaded-only">
            {showDetailedScopeCounts
              ? locale === "en"
                ? `Within loaded (${formatCount(loadedCount, locale)} / ${formatCount(totalCount, locale)})`
                : `Yüklenenler içinde (${formatCount(loadedCount, locale)} / ${formatCount(totalCount, locale)})`
              : tx("Yüklenenler içinde", "Within loaded")}
          </span>
        ) : null}
      </div>

      {summaryAction}
    </div>
  );
}
