import { useMemo } from "react";

import type { RadarSummaryDTO, SourceSummaryDTO } from "../api/sourcesClient";
import { useToday } from "../hooks/useToday";
import { useLocale } from "../i18n";
import { formatCount, formatTimestampTr } from "../lib/format";
import { ChevronRightIcon, PlusIcon } from "./Icons";
import { SourceStatusIcon, describeSourceState, getUngroupedSources } from "./NavTree";

export interface SourcesViewProps {
  readonly sources: readonly SourceSummaryDTO[];
  readonly radars: readonly RadarSummaryDTO[];
  readonly onSelectSource: (sourceId: string) => void;
  readonly onSelectRadar: (radarId: string) => void;
  readonly onStartCreate: () => void;
  readonly onCreateRadar: () => void;
  readonly now?: Date;
}

/** Every source with its state, what is new on it and when it was last read. Used on phones. */
export function SourcesView({
  sources,
  radars,
  onSelectSource,
  onSelectRadar,
  onStartCreate,
  onCreateRadar,
  now,
}: SourcesViewProps) {
  const { locale, tx } = useLocale();
  const reference = now ?? new Date();
  const { findings } = useToday(
    reference,
    sources.map((source) => source.last_run_at ?? "").join("|"),
  );
  const news = useMemo(
    () =>
      new Map(
        (findings ?? []).map((found) => [found.source_id, found.new_count + found.changed_count]),
      ),
    [findings],
  );

  const row = (source: SourceSummaryDTO) => {
    const fresh = news.get(source.source_id) ?? 0;
    const trouble = describeSourceState(source, locale);
    const amount = formatCount(source.active_record_count, locale);
    return (
      <li key={source.source_id}>
        <button
          type="button"
          className="source-row"
          data-source-row={source.source_id}
          onClick={() => onSelectSource(source.source_id)}
        >
          <SourceStatusIcon source={source} />
          <span className="source-row-text">
            <span className="source-row-name">{source.name}</span>
            <span className="source-row-note num">
              {trouble !== null ? (
                trouble
              ) : (
                <>
                  {fresh > 0 ? (
                    <>
                      <b>{tx(`${formatCount(fresh, "tr")} yenilik`, `${formatCount(fresh, "en")} new`)}</b>
                      {" · "}
                    </>
                  ) : null}
                  {tx(
                    `${amount} kayıt`,
                    `${amount} ${source.active_record_count === 1 ? "record" : "records"}`,
                  )}
                </>
              )}
            </span>
          </span>
          {source.last_run_at !== null && source.last_run_at !== undefined ? (
            <time className="source-row-time num" dateTime={source.last_run_at}>
              {formatTimestampTr(source.last_run_at, reference, locale)}
            </time>
          ) : null}
        </button>
      </li>
    );
  };

  const loose = getUngroupedSources(sources, radars);
  return (
    <div className="sources-view" data-sources-view="true">
      <h1>{tx("Kaynaklar", "Sources")}</h1>
      <div className="phone-sheet">
        {radars.map((radar) => (
          <section key={radar.radar_id} aria-label={radar.name}>
            <h2 className="source-group">
              <button type="button" onClick={() => onSelectRadar(radar.radar_id)}>
                <span>{radar.name}</span>
                <ChevronRightIcon />
              </button>
            </h2>
            <ul>{sources.filter((source) => source.radar_id === radar.radar_id).map(row)}</ul>
          </section>
        ))}
        {loose.length > 0 ? (
          <section aria-label={tx("Grupsuz", "Ungrouped")}>
            {radars.length > 0 ? (
              <h2 className="source-group">{tx("Grupsuz", "Ungrouped")}</h2>
            ) : null}
            <ul>{loose.map(row)}</ul>
          </section>
        ) : null}
        <button type="button" className="sources-add-group" onClick={onCreateRadar}>
          <PlusIcon />
          <span>{tx("Grup ekle", "Add group")}</span>
        </button>
      </div>
      <button type="button" className="phone-fab" onClick={onStartCreate}>
        <PlusIcon />
        <span>{tx("Kaynak ekle", "Add source")}</span>
      </button>
    </div>
  );
}
