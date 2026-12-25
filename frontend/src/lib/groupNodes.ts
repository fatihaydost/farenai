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
}

export interface NodePlace {
  /** Position on the ground around the centre, and the radius of the node's own disc. */
  readonly x: number;
  readonly z: number;
  readonly scale: number;
}

export interface NodeLayout {
  readonly orbits: readonly number[];
  readonly places: readonly NodePlace[];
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
    const finding = describeFinding(findings[source.source_id], locale);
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
    };
  });
}

/**
 * Spreads any number of nodes over one or more orbits. Discs shrink as orbits fill up, so
 * neighbours never touch.
 */
export function layoutNodes(count: number): NodeLayout {
  if (count === 0) {
    return { orbits: [], places: [] };
  }
  const rings = count <= 6 ? 1 : count <= 22 ? 2 : count <= 48 ? 3 : 4;
  const orbits =
    rings === 1 ? [0.8] : Array.from({ length: rings }, (_, i) => 0.52 + i * (rings === 2 ? 0.6 : 0.5));
  const total = orbits.reduce((sum, radius) => sum + radius, 0);
  // Longer orbits take more nodes; rounding leftovers go to the outermost one.
  const shares = orbits.map((radius) => Math.floor((count * radius) / total));
  shares[rings - 1] = (shares[rings - 1] ?? 0) + count - shares.reduce((sum, n) => sum + n, 0);

  const between = rings === 1 ? 0.5 : ((orbits[1] ?? 1) - (orbits[0] ?? 0)) * 0.36;
  const scale = Math.min(
    0.4,
    between,
    ...orbits.map((radius, i) => {
      const n = shares[i] ?? 0;
      return n < 2 ? 1 : Math.sin(Math.PI / n) * radius * 0.72;
    }),
  );
  const places = orbits.flatMap((radius, ring) => {
    const n = shares[ring] ?? 0;
    const start = Math.PI / 2 + (n % 2 === 0 ? Math.PI / Math.max(1, n) : 0) + ring * 0.35;
    return Array.from({ length: n }, (_, i) => {
      const angle = start + (i / n) * Math.PI * 2;
      return { x: radius * Math.cos(angle), z: radius * Math.sin(angle), scale };
    });
  });
  return { orbits, places };
}
