import { useMemo, useState } from "react";

import type { SourceSummaryDTO } from "../api/sourcesClient";
import type { SourceFinding } from "../hooks/useGroupFindings";
import { useGroupRecords } from "../hooks/useGroupRecords";
import { useLocale } from "../i18n";
import { formatCount, isSafeHttpUrl } from "../lib/format";
import { buildGroupSections, type GroupRow, type GroupRowSection } from "../lib/groupRecords";
import { formatRecordDay } from "../lib/recordBands";

/** Beyond this a row of buttons is harder to read than a list to choose from. */
const MAX_CHIPS = 6;
const PAST_AT_FIRST = 12;
const OTHER_AT_FIRST = 3;

export interface GroupRecordsProps {
  readonly sources: readonly SourceSummaryDTO[];
  readonly findings: Readonly<Record<string, SourceFinding>>;
  readonly onSelectSource: (sourceId: string) => void;
  readonly now?: Date;
}

/** The records of all sources of a group in one list, with a filter by source. */
export function GroupRecords({ sources, findings, onSelectSource, now }: GroupRecordsProps) {
  const { locale, tx } = useLocale();
  const { loaded, isLoading } = useGroupRecords(sources);
  const [chosen, setChosen] = useState<string | null>(null);
  const [openKeys, setOpenKeys] = useState<ReadonlySet<string>>(new Set());
  const only = sources.find((source) => source.source_id === chosen) ?? null;
  const reference = useMemo(() => now ?? new Date(), [now]);

  const sections = useMemo(() => {
    const news = Object.fromEntries(
      Object.entries(findings).map(([id, finding]) => [id, finding.keys ?? {}]),
    );
    return buildGroupSections(only === null ? sources : [only], loaded, news, reference, locale);
  }, [sources, only, loaded, findings, reference, locale]);

  const open = (key: string): void => setOpenKeys((keys) => new Set([...keys, key]));
  const choose = (sourceId: string | null): void => {
    setChosen(sourceId);
    setOpenKeys(new Set());
  };

  const renderRow = (row: GroupRow) => (
    <li key={row.key} className="group-row" data-map-key={row.source.source_id}>
      <div className="group-row-main">
        {isSafeHttpUrl(row.url) ? (
          <a href={row.url} target="_blank" rel="noopener noreferrer">
            {row.title}
          </a>
        ) : (
          <span>{row.title}</span>
        )}
        {row.news !== null ? (
          <span className="group-row-news">
            {row.news === "new" ? tx("Yeni", "New") : tx("Değişti", "Changed")}
          </span>
        ) : null}
      </div>
      {row.day !== null ? (
        <time dateTime={row.day}>{formatRecordDay(row.day, reference, locale)}</time>
      ) : null}
      {only === null ? (
        <button
          type="button"
          className="group-row-source"
          onClick={() => onSelectSource(row.source.source_id)}
        >
          {row.source.name}
        </button>
      ) : null}
    </li>
  );

  const more = (key: string, count: number) => (
    <button type="button" className="group-more" onClick={() => open(key)}>
      {tx(`${formatCount(count, "tr")} tane daha göster`, `Show ${formatCount(count, "en")} more`)}
    </button>
  );

  /** News are shown whole; the rest starts short. */
  const renderSection = (section: GroupRowSection, room: number) => {
    const shown = section.key === "news" || openKeys.has(section.key) ? section.rows : section.rows.slice(0, room);
    const { source } = section;
    const total = source?.active_record_count ?? 0;
    return (
      <section key={section.key} className="group-part" data-group-part={section.key}>
        <h3>
          {source !== null && only === null ? (
            <button type="button" onClick={() => onSelectSource(source.source_id)}>
              {section.label}
            </button>
          ) : source !== null ? (
            tx("Kayıtlar", "Records")
          ) : (
            section.label
          )}
        </h3>
        <ul>{shown.map((row) => (source === null ? renderRow(row) : renderRow({ ...row, day: null })))}</ul>
        {shown.length < section.rows.length ? more(section.key, section.rows.length - shown.length) : null}
        {source !== null && shown.length === section.rows.length && total > section.rows.length ? (
          <button type="button" className="group-more" onClick={() => onSelectSource(source.source_id)}>
            {tx("Tamamı kaynak sayfasında", "All of them on the source page")}
          </button>
        ) : null}
      </section>
    );
  };

  // The months share one budget, so a busy month does not push the others far down.
  let room = openKeys.has("past") ? Infinity : PAST_AT_FIRST;
  const isMonth = (section: GroupRowSection): boolean => /^\d{4}-\d{2}$/.test(section.key);
  const pastCount = sections.filter(isMonth).reduce((sum, section) => sum + section.rows.length, 0);
  const lastMonth = sections.filter(isMonth).at(-1)?.key;

  return (
    <div className="group-records">
      {sources.length > 1 ? (
        sources.length <= MAX_CHIPS ? (
          <div className="group-chips" role="group" aria-label={tx("Kaynağa göre süz", "Filter by source")}>
            {[null, ...sources].map((source) => {
              const isOn = (source?.source_id ?? null) === (only?.source_id ?? null);
              return (
                <button
                  key={source?.source_id ?? "all"}
                  type="button"
                  className={isOn ? "group-chip is-on" : "group-chip"}
                  aria-pressed={isOn}
                  data-map-key={source?.source_id}
                  onClick={() => choose(source?.source_id ?? null)}
                >
                  {source?.name ?? tx("Tümü", "All")}
                </button>
              );
            })}
          </div>
        ) : (
          <select
            name="group-source-filter"
            className="group-select"
            aria-label={tx("Kaynağa göre süz", "Filter by source")}
            value={only?.source_id ?? ""}
            onChange={(event) => choose(event.target.value || null)}
          >
            <option value="">{tx(`Tümü (${sources.length} kaynak)`, `All (${sources.length} sources)`)}</option>
            {sources.map((source) => (
              <option key={source.source_id} value={source.source_id}>
                {source.name}
              </option>
            ))}
          </select>
        )
      ) : null}
      {only !== null ? (
        <button type="button" className="group-more" onClick={() => onSelectSource(only.source_id)}>
          {tx("Kaynak sayfasını aç", "Open the source page")}
        </button>
      ) : null}

      {sections.map((section) => {
        if (!isMonth(section)) {
          return renderSection(section, only === null ? OTHER_AT_FIRST : PAST_AT_FIRST);
        }
        const shown = room;
        room -= section.rows.length;
        const isLast = section.key === lastMonth;
        return (
          <div key={section.key} className="group-month">
            {shown > 0 ? (
              <section className="group-part" data-group-part={section.key}>
                <h3>{section.label}</h3>
                <ul>{section.rows.slice(0, shown).map(renderRow)}</ul>
              </section>
            ) : null}
            {isLast && !openKeys.has("past") && pastCount > PAST_AT_FIRST
              ? more("past", pastCount - PAST_AT_FIRST)
              : null}
          </div>
        );
      })}

      {sections.length === 0 ? (
        <p className="radar-empty-note" aria-busy={isLoading}>
          {isLoading
            ? tx("Kayıtlar yükleniyor…", "Loading records…")
            : tx("Henüz kayıt yok. “Şimdi kontrol et” ile başlayabilirsiniz.", "No records yet. Start with “Check now”.")}
        </p>
      ) : null}
    </div>
  );
}
