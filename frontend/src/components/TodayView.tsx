import { useEffect, useId, useMemo, useRef, useState, type ReactNode } from "react";

import type { RadarSummaryDTO, SourceSummaryDTO } from "../api/sourcesClient";
import { useIsPhone } from "../hooks/useIsPhone";
import { useToday } from "../hooks/useToday";
import { useLocale } from "../i18n";
import { formatCount, formatDayMonth, formatTimestampTr, isSafeHttpUrl } from "../lib/format";
import type { RadarMark } from "../lib/radarMarks";
import { createRadarScene, type RadarScene } from "../lib/radarScene";
import {
  buildRecentRecords,
  buildTodayGroups,
  type RecentRecord,
  type TodayGroup,
  type TodayItem,
} from "../lib/today";
import { AlertOctagonIcon, ArrowRightIcon } from "./Icons";
import { SourceList, sourceNeedsAttention } from "./NavTree";

/** Findings a group shows before the rest is asked for. */
const SHOWN_AT_FIRST = 4;
/** Records a quiet day shows before the rest is asked for. */
const RECENT_AT_FIRST = 10;

/** Sources that need attention shown on a phone before the rest is asked for. */
const TROUBLED_AT_FIRST = 3;

export interface TodayViewProps {
  readonly sources: readonly SourceSummaryDTO[];
  readonly radars: readonly RadarSummaryDTO[];
  /** Changes when a summary has been written, so its sentence appears without a reload. */
  readonly summaryKey?: string;
  readonly onSelectSource: (sourceId: string) => void;
  readonly onSelectRadar: (radarId: string) => void;
  readonly now?: Date;
}

/** Every source is one point on the radar; those with news are lit. Decorative, `aria-hidden`. */
function TodayBand({
  marks,
  children,
}: {
  readonly marks: readonly RadarMark[];
  readonly children: ReactNode;
}) {
  const stageRef = useRef<HTMLElement>(null);
  const hostRef = useRef<HTMLDivElement>(null);
  const sceneRef = useRef<RadarScene | null>(null);

  useEffect(() => {
    if (stageRef.current === null || hostRef.current === null) {
      return;
    }
    const scene = createRadarScene(stageRef.current, hostRef.current, () => {}, { strip: true });
    sceneRef.current = scene;
    return () => {
      scene?.destroy();
      sceneRef.current = null;
    };
  }, []);

  useEffect(() => {
    sceneRef.current?.setMarks(marks, { changed: "", added: "", removed: "" });
  }, [marks]);

  return (
    <header ref={stageRef} className="page-head page-head--band stage stage--strip">
      <div ref={hostRef} className="stage-scene" aria-hidden="true" />
      <div className="stage-copy">{children}</div>
    </header>
  );
}

export function TodayView({
  sources,
  radars,
  summaryKey = "",
  onSelectSource,
  onSelectRadar,
  now,
}: TodayViewProps) {
  const { locale, tx } = useLocale();
  const attentionId = useId();
  const isPhone = useIsPhone();
  const [showsAllTroubled, setShowsAllTroubled] = useState(false);
  const reference = now ?? new Date();
  const checks = sources.map((source) => source.last_run_at ?? "").join("|");
  const { findings, failed, retry } = useToday(reference, `${checks}#${summaryKey}`);

  const groups = useMemo(
    () => buildTodayGroups(radars, sources, findings ?? []),
    [radars, sources, findings],
  );
  const recent = useMemo(() => buildRecentRecords(sources, findings ?? []), [sources, findings]);
  const total = groups.reduce((sum, group) => sum + group.count, 0);
  const count = (value: number): string => formatCount(value, locale);

  const marks = useMemo<readonly RadarMark[]>(() => {
    const news = new Map(
      (findings ?? []).map((found) => [found.source_id, found.new_count + found.changed_count]),
    );
    return sources.map((source) => {
      const amount = news.get(source.source_id) ?? 0;
      return {
        key: source.source_id,
        title: source.name,
        url: null,
        value:
          amount > 0
            ? tx(`${formatCount(amount, "tr")} yenilik`, `${formatCount(amount, "en")} new`)
            : tx("yenilik yok", "nothing new"),
        before: null,
        after: null,
        kind: amount > 0 ? "new" : null,
        weight: 0,
        reason: null,
      };
    });
  }, [findings, sources, tx]);

  const headline =
    findings === null
      ? tx("Bugün", "Today")
      : total === 0
        ? tx("Bugün yeni bir şey yok", "Nothing new today")
        : tx(
            `Bugün ${count(total)} yenilik var`,
            total === 1 ? "1 update today" : `${count(total)} updates today`,
          );

  const troubled = sources.filter((source) => sourceNeedsAttention(source, locale));
  const waiting = troubled.length;
  const watched = sources.filter((source) => source.active_spec_version !== null).length;
  const lastCheck = sources
    .map((source) => source.last_run_at ?? "")
    .reduce((latest, at) => (at > latest ? at : latest), "");

  return (
    <div className="today" data-today-view="true" aria-busy={findings === null && !failed}>
      <TodayBand marks={marks}>
        <h1 className="stage-headline" data-stage-keep="">
          {headline}
        </h1>
        <p className="band-signal" data-stage-keep="">
          {tx(
            `${count(watched)} kaynak izleniyor, `,
            `Watching ${count(watched)} ${watched === 1 ? "source" : "sources"}, `,
          )}
          {waiting === 0 ? (
            tx("hepsi sağlıklı.", "all healthy.")
          ) : (
            <a href={`#${attentionId}`} onClick={(event) => {
              // The address holds the page's route, so the jump is made by hand.
              event.preventDefault();
              document.getElementById(attentionId)?.scrollIntoView({ block: "start" });
            }}>
              {tx(
                `${count(waiting)} kaynak ilginizi bekliyor.`,
                `${count(waiting)} ${waiting === 1 ? "needs" : "need"} your attention.`,
              )}
            </a>
          )}
          {lastCheck !== ""
            ? tx(
                ` Son kontrol ${formatTimestampTr(lastCheck, reference, "tr")}.`,
                ` Last check ${formatTimestampTr(lastCheck, reference, "en")}.`,
              )
            : null}
        </p>
      </TodayBand>

      {failed ? (
        <div className="state-banner state-banner--danger" role="alert" data-error="today">
          <AlertOctagonIcon />
          <div className="state-banner-body">
            <p>{tx("Bugünün yenilikleri okunamadı.", "Today's updates could not be read.")}</p>
          </div>
          <button type="button" className="btn quiet" onClick={retry}>
            {tx("Yeniden dene", "Try again")}
          </button>
        </div>
      ) : null}

      {waiting > 0 ? (
        <section
          id={attentionId}
          className="today-group"
          aria-label={tx("İlginizi bekleyenler", "Needs your attention")}
          data-today-attention="true"
        >
          <div className="today-group-head">
            <h2>{tx("İlginizi bekleyenler", "Needs your attention")}</h2>
          </div>
          <div className="today-group-body today-attention">
            <SourceList
              sources={isPhone && !showsAllTroubled ? troubled.slice(0, TROUBLED_AT_FIRST) : troubled}
              currentSourceId={null}
              onSelectSource={onSelectSource}
            />
            {isPhone && !showsAllTroubled && waiting > TROUBLED_AT_FIRST ? (
              <button type="button" className="today-more" onClick={() => setShowsAllTroubled(true)}>
                {tx(
                  `${count(waiting - TROUBLED_AT_FIRST)} kaynak daha`,
                  `${count(waiting - TROUBLED_AT_FIRST)} more`,
                )}
              </button>
            ) : null}
          </div>
        </section>
      ) : null}

      {findings !== null && total === 0 && recent.length > 0 ? (
        <RecentSection records={recent} now={reference} onSelectSource={onSelectSource} />
      ) : null}

      {findings !== null && total > 0
        ? groups.map((group) => (
            <TodayGroupSection
              key={group.radar?.radar_id ?? "ungrouped"}
              group={group}
              now={reference}
              onSelectSource={onSelectSource}
              onSelectRadar={onSelectRadar}
            />
          ))
        : null}
    </div>
  );
}

function RecentSection({
  records,
  now,
  onSelectSource,
}: {
  readonly records: readonly RecentRecord[];
  readonly now: Date;
  readonly onSelectSource: (sourceId: string) => void;
}) {
  const { tx } = useLocale();
  const [isOpen, setIsOpen] = useState(false);
  const shown = isOpen ? records : records.slice(0, RECENT_AT_FIRST);
  const rest = records.length - shown.length;

  return (
    <section className="today-group" data-today-recent="true">
      <div className="today-group-head">
        <h2>{tx("Son kayıtlar", "Latest records")}</h2>
        <p className="today-quiet">
          {tx("Her kaynağın en yeni kaydı", "The newest from each source")}
        </p>
      </div>
      <div className="today-group-body">
        <ul className="today-list">
          {shown.map((record) => (
            <TodayRow
              key={record.source.source_id}
              item={{ ...record, kind: "latest", reason: null }}
              now={now}
              onSelectSource={onSelectSource}
            />
          ))}
        </ul>
        {rest > 0 ? (
          <button type="button" className="today-more" onClick={() => setIsOpen(true)}>
            {tx(`${formatCount(rest, "tr")} tane daha göster`, `Show ${formatCount(rest, "en")} more`)}
          </button>
        ) : null}
      </div>
    </section>
  );
}

function TodayGroupSection({
  group,
  now,
  onSelectSource,
  onSelectRadar,
}: {
  readonly group: TodayGroup;
  readonly now: Date;
  readonly onSelectSource: (sourceId: string) => void;
  readonly onSelectRadar: (radarId: string) => void;
}) {
  const { locale, tx } = useLocale();
  const [isOpen, setIsOpen] = useState(false);
  const { radar, items, latest } = group;
  const shown = isOpen ? items : items.slice(0, SHOWN_AT_FIRST);
  const rest = items.length - shown.length;
  const unlisted = group.count - items.length;

  return (
    <section className="today-group" data-today-group={radar?.radar_id ?? "ungrouped"}>
      <div className="today-group-head">
        <h2>
          {radar !== null ? (
            <button type="button" onClick={() => onSelectRadar(radar.radar_id)}>
              {radar.name}
            </button>
          ) : (
            tx("Grupsuz kaynaklar", "Ungrouped sources")
          )}
        </h2>
        <p className={group.count > 0 ? "today-count num" : "today-quiet"}>
          {group.count > 0
            ? tx(
                `${formatCount(group.count, "tr")} yenilik`,
                `${formatCount(group.count, "en")} ${group.count === 1 ? "update" : "updates"}`,
              )
            : tx("Yenilik yok", "Nothing new")}
        </p>
      </div>

      <div className="today-group-body">
        {items.length > 0 ? (
          <ul className="today-list">
            {shown.map((item) => (
              <TodayRow
                key={`${item.source.source_id}:${item.record_key}`}
                item={item}
                now={now}
                onSelectSource={onSelectSource}
              />
            ))}
          </ul>
        ) : latest !== null ? (
          <p className="today-latest">
            {tx("Son kayıt: ", "Latest record: ")}
            {isSafeHttpUrl(latest.url) ? (
              <a href={latest.url} target="_blank" rel="noopener noreferrer">
                {latest.title}
              </a>
            ) : (
              latest.title
            )}
            {` (${latest.sourceName}, ${formatDayMonth(latest.published, now, locale)})`}
          </p>
        ) : null}
        {rest > 0 ? (
          <button type="button" className="today-more" onClick={() => setIsOpen(true)}>
            {tx(`${formatCount(rest, "tr")} tane daha göster`, `Show ${formatCount(rest, "en")} more`)}
          </button>
        ) : unlisted > 0 ? (
          <p className="today-quiet">
            {tx(
              `${formatCount(unlisted, "tr")} yenilik daha kaynak sayfalarında.`,
              `${formatCount(unlisted, "en")} more on the source pages.`,
            )}
          </p>
        ) : null}
      </div>
    </section>
  );
}

interface TodayRowItem extends Pick<TodayItem, "title" | "url" | "published" | "reason" | "source"> {
  readonly kind: TodayItem["kind"] | "latest";
}

function TodayRow({
  item,
  now,
  onSelectSource,
}: {
  readonly item: TodayRowItem;
  readonly now: Date;
  readonly onSelectSource: (sourceId: string) => void;
}) {
  const { locale, tx } = useLocale();
  return (
    <li className="today-row">
      <div className="today-row-main">
        {isSafeHttpUrl(item.url) ? (
          <a className="today-title" href={item.url} target="_blank" rel="noopener noreferrer">
            {item.title}
          </a>
        ) : (
          <span className="today-title">{item.title}</span>
        )}
        {item.reason !== null ? <p className="today-reason">{item.reason}</p> : null}
      </div>
      <div className="today-row-meta">
        {item.kind === "changed" ? (
          <span className="row-state row-state--changed">
            <ArrowRightIcon />
            <span>{tx("Değişti", "Changed")}</span>
          </span>
        ) : null}
        <button type="button" onClick={() => onSelectSource(item.source.source_id)}>
          {item.source.name}
        </button>
        {item.published !== null ? (
          <time dateTime={item.published}>{formatDayMonth(item.published, now, locale)}</time>
        ) : null}
      </div>
    </li>
  );
}
