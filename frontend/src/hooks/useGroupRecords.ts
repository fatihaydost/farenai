import { useEffect, useState } from "react";

import { fetchSourceDetail, fetchSourceRecords, type SourceSummaryDTO } from "../api/sourcesClient";
import type { SourceRecords } from "../lib/groupRecords";

/** Keeps a very large group from flooding the local server with reads. */
const MAX_READ = 60;
const PER_SOURCE = 100;

export interface GroupRecordsState {
  readonly loaded: Readonly<Record<string, SourceRecords>>;
  readonly isLoading: boolean;
}

/** Reads the records of every member again whenever one of them has been checked. */
export function useGroupRecords(sources: readonly SourceSummaryDTO[]): GroupRecordsState {
  const [loaded, setLoaded] = useState<GroupRecordsState["loaded"]>({});
  const [doneKey, setDoneKey] = useState<string | null>(null);
  const key = JSON.stringify(
    sources.slice(0, MAX_READ).map((source) => [source.source_id, source.last_run_at ?? null]),
  );

  useEffect(() => {
    const members = JSON.parse(key) as [string, string | null][];
    const controller = new AbortController();
    const { signal } = controller;
    void Promise.allSettled(
      members.map(async ([id]) => {
        const [detail, page] = await Promise.all([
          fetchSourceDetail(id, signal),
          fetchSourceRecords(id, { status: "active", limit: PER_SOURCE, signal }),
        ]);
        return [id, { detail, records: page.records }] as const;
      }),
    ).then((results) => {
      if (!signal.aborted) {
        setLoaded(
          Object.fromEntries(
            results.flatMap((result) => (result.status === "fulfilled" ? [result.value] : [])),
          ),
        );
        setDoneKey(key);
      }
    });
    return () => controller.abort();
  }, [key]);

  return { loaded, isLoading: doneKey !== key };
}
