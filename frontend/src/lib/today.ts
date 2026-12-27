import type { RadarSummaryDTO, SourceSummaryDTO } from "../api/sourcesClient";
import type { TodayItemDTO, TodaySourceDTO } from "../api/todayClient";

export interface TodayItem extends TodayItemDTO {
  readonly source: SourceSummaryDTO;
}

export interface TodayLatest {
  readonly title: string;
  readonly url: string | null;
  readonly published: string;
  /** A title such as "v13.49.0" says little without its source. */
  readonly sourceName: string;
}

/** The newest dated record of one source. */
export interface RecentRecord {
  readonly title: string;
  readonly url: string | null;
  readonly published: string;
  readonly source: SourceSummaryDTO;
}

export interface TodayGroup {
  /** `null` stands for the sources outside every group. */
  readonly radar: RadarSummaryDTO | null;
  readonly items: readonly TodayItem[];
  /** All findings, also those the server left out of `items`. */
  readonly count: number;
  /** Newest dated record, told when the group has nothing new. */
  readonly latest: TodayLatest | null;
}

export interface TodayWindow {
  /** Local midnight as a UTC timestamp. */
  readonly since: string;
  /** The reader's calendar day, `YYYY-MM-DD`. */
  readonly today: string;
}

export function getTodayWindow(now: Date): TodayWindow {
  const pad = (value: number): string => String(value).padStart(2, "0");
  return {
    since: new Date(now.getFullYear(), now.getMonth(), now.getDate()).toISOString(),
    today: `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`,
  };
}

function newestFirst(a: TodayItem, b: TodayItem): number {
  return (
    b.seen_at.localeCompare(a.seen_at) || (b.published ?? "").localeCompare(a.published ?? "")
  );
}

/** What a quiet day shows instead of news: the newest record of every source, newest first. */
export function buildRecentRecords(
  sources: readonly SourceSummaryDTO[],
  findings: readonly TodaySourceDTO[],
): readonly RecentRecord[] {
  const bySource = new Map(findings.map((found) => [found.source_id, found.latest]));
  return sources
    .flatMap((source) => {
      const latest = bySource.get(source.source_id) ?? null;
      return latest === null ? [] : [{ ...latest, source }];
    })
    .sort((a, b) => b.published.localeCompare(a.published));
}

/** One section per group; groups with news come first, otherwise the menu's order is kept. */
export function buildTodayGroups(
  radars: readonly RadarSummaryDTO[],
  sources: readonly SourceSummaryDTO[],
  findings: readonly TodaySourceDTO[],
): readonly TodayGroup[] {
  const bySource = new Map(findings.map((found) => [found.source_id, found]));
  const known = new Set(radars.map((radar) => radar.radar_id));

  const build = (
    radar: RadarSummaryDTO | null,
    members: readonly SourceSummaryDTO[],
  ): TodayGroup => {
    const found = members.flatMap((source) => {
      const entry = bySource.get(source.source_id);
      return entry === undefined ? [] : [{ source, entry }];
    });
    const latest = found
      .flatMap(({ source, entry }) =>
        entry.latest === null ? [] : [{ ...entry.latest, sourceName: source.name }],
      )
      .sort((a, b) => b.published.localeCompare(a.published));
    return {
      radar,
      items: found
        .flatMap(({ source, entry }) => entry.items.map((item) => ({ ...item, source })))
        .sort(newestFirst),
      count: found.reduce((sum, { entry }) => sum + entry.new_count + entry.changed_count, 0),
      latest: latest[0] ?? null,
    };
  };

  const groups = radars
    .map((radar) =>
      build(
        radar,
        sources.filter((source) => source.radar_id === radar.radar_id),
      ),
    )
    .filter((group) => (group.radar?.member_count ?? 0) > 0);
  const loose = sources.filter(
    (source) =>
      source.radar_id === null || source.radar_id === undefined || !known.has(source.radar_id),
  );
  if (loose.length > 0) {
    groups.push(build(null, loose));
  }
  return [
    ...groups.filter((group) => group.count > 0),
    ...groups.filter((group) => group.count === 0),
  ];
}
