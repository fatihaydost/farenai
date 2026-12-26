import type { SourceSummaryDTO } from "../api/sourcesClient";
import type { SourceFinding } from "../hooks/useGroupFindings";
import { tx, type Locale } from "../i18n";
import { formatCount } from "./format";
import { getHealthLabelTr } from "./recordView";

/** One source of a group, as the network draws it. */
export interface GroupNode {
  readonly key: string;
  readonly name: string;
  readonly note: string;
  readonly state: "quiet" | "fresh" | "troubled";
  /** Decides which names are written when there is not room for all. */
  readonly weight: number;
}

/** A place on the dome: height above the horizon and direction, both in radians. */
export interface DomePlace {
  readonly elevation: number;
  readonly azimuth: number;
}

/** "3 new, 1 changed"; `null` when the last check found nothing. */
export function describeFinding(
  finding: SourceFinding | undefined,
  locale: Locale,
): string | null {
  if (finding === undefined) {
    return null;
  }
  const parts = [
    ...(finding.added > 0 ? [`${formatCount(finding.added, locale)} ${tx("yeni", "new", locale)}`] : []),
    ...(finding.changed > 0
      ? [`${formatCount(finding.changed, locale)} ${tx("değişti", "changed", locale)}`]
      : []),
  ];
  return parts.length > 0 ? parts.join(", ") : null;
}

/** The group's own order is kept, so a source stays in its place between visits. */
export function buildGroupNodes(
  sources: readonly SourceSummaryDTO[],
  findings: Readonly<Record<string, SourceFinding>>,
  locale: Locale,
): readonly GroupNode[] {
  return sources.map((source) => {
    const found = findings[source.source_id];
    const finding = describeFinding(found, locale);
    const troubled = source.health_state === "needs_attention";
    const count = source.active_record_count;
    return {
      key: source.source_id,
      name: source.name,
      note: troubled
        ? getHealthLabelTr(source.health_state, locale)
        : (finding ??
          `${formatCount(count, locale)} ${tx("kayıt", count === 1 ? "record" : "records", locale)}`),
      state: troubled ? "troubled" : finding !== null ? "fresh" : "quiet",
      weight: troubled ? Infinity : (found?.added ?? 0) + (found?.changed ?? 0),
    };
  });
}

const GOLDEN = 0.618034;
const LOWEST = 0.2;
const HIGHEST = 1.12;
/** Half of the visible front, so no source hides behind the dome. */
const REACH = 1.12;

/** Spreads any number of sources evenly over the front of the dome, like stars. */
export function placeOnDome(count: number): readonly DomePlace[] {
  const low = Math.sin(LOWEST);
  const high = Math.sin(HIGHEST);
  return Array.from({ length: count }, (_, index) => {
    // Equal steps in height give equal areas on a sphere; the golden ratio keeps columns apart.
    const height = low + ((high - low) * (index + 0.5)) / count;
    const side = ((index * GOLDEN + 0.28) % 1) * 2 - 1;
    return { elevation: Math.asin(height), azimuth: Math.PI / 2 - side * REACH };
  });
}
