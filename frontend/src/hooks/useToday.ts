import { useCallback, useEffect, useState } from "react";

import { fetchToday, type TodaySourceDTO } from "../api/todayClient";
import { getTodayWindow } from "../lib/today";

export interface TodayState {
  /** `null` until the first answer. */
  readonly findings: readonly TodaySourceDTO[] | null;
  readonly failed: boolean;
  readonly retry: () => void;
}

/** Reads today's findings; `refreshKey` changes whenever a check or a summary has finished. */
export function useToday(now: Date, refreshKey: string): TodayState {
  const { since, today } = getTodayWindow(now);
  const [findings, setFindings] = useState<readonly TodaySourceDTO[] | null>(null);
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    const controller = new AbortController();
    fetchToday(since, today, controller.signal)
      .then((response) => {
        if (!controller.signal.aborted) {
          setFindings(response.sources);
          setFailed(false);
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setFailed(true);
        }
      });
    return () => controller.abort();
  }, [since, today, refreshKey, attempt]);

  const retry = useCallback((): void => setAttempt((count) => count + 1), []);
  return { findings, failed, retry };
}
