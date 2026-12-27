import { useEffect, useState } from "react";

import { fetchSourceChangeEvents, type SourceSummaryDTO } from "../api/sourcesClient";
import type { NewsKind } from "../lib/groupRecords";
import { showsLatestDiffs } from "../lib/radarMarks";
import { deriveLatestRunDiffs, parseBulkSummaryCounts } from "../lib/recordView";

/** Keeps a very large group from flooding the local server with reads. */
const MAX_READ = 60;

/** What the last check of one source found. */
export interface SourceFinding {
  readonly added: number;
  readonly changed: number;
  /** Which records, as far as the change log names them one by one. */
  readonly keys?: Readonly<Record<string, NewsKind>>;
}

const NOTHING: SourceFinding = { added: 0, changed: 0 };

async function readSource(
  sourceId: string,
  lastRunAt: string | null,
  signal: AbortSignal,
): Promise<SourceFinding> {
  const { events } = await fetchSourceChangeEvents(sourceId, { signal });
  const diffs = deriveLatestRunDiffs(events, lastRunAt);
  if (diffs.latestBulkSummaryFromLatestRun && diffs.latestBulkSummary !== null) {
    const counts = parseBulkSummaryCounts(diffs.latestBulkSummary);
    return { added: counts.newCount, changed: counts.changedCount };
  }
  return showsLatestDiffs(diffs)
    ? {
        added: diffs.summary.newCount,
        changed: diffs.summary.changedCount,
        keys: Object.fromEntries(
          Object.entries(diffs.byRecordKey).flatMap(([key, { kind }]) =>
            kind === "new" || kind === "changed" ? [[key, kind] as const] : [],
          ),
        ),
      }
    : NOTHING;
}

/**
 * Reads what the last check of every member found. A source that cannot be read is left out: it
 * then counts as quiet, and its state is still told by the list.
 */
export function useGroupFindings(
  sources: readonly SourceSummaryDTO[],
): Readonly<Record<string, SourceFinding>> {
  const [findings, setFindings] = useState<Readonly<Record<string, SourceFinding>>>({});
  const key = JSON.stringify(
    sources.slice(0, MAX_READ).map((source) => [source.source_id, source.last_run_at ?? null]),
  );

  useEffect(() => {
    const members = JSON.parse(key) as [string, string | null][];
    const controller = new AbortController();
    void Promise.allSettled(
      members.map(
        async ([id, lastRunAt]) => [id, await readSource(id, lastRunAt, controller.signal)] as const,
      ),
    ).then((results) => {
      if (!controller.signal.aborted) {
        setFindings(
          Object.fromEntries(
            results.flatMap((result) => (result.status === "fulfilled" ? [result.value] : [])),
          ),
        );
      }
    });
    return () => controller.abort();
  }, [key]);

  return findings;
}
