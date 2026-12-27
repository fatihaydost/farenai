import { useEffect, useRef } from "react";

import type { AlertDTO } from "../api/sourcesClient";
import { isNotifyOn } from "../lib/desktopNotify";

const TITLE = "FarenAI";

/** Shows the unread count in the tab title, and a desktop notification while the tab is hidden. */
export function useUnreadSignal(unread: number, newest: AlertDTO | null): void {
  useEffect(() => {
    document.title = unread > 0 ? `(${unread}) ${TITLE}` : TITLE;
    return () => {
      document.title = TITLE;
    };
  }, [unread]);

  // `undefined` until the first list has arrived: old alerts are not news.
  const seenRef = useRef<string | undefined>(undefined);
  const alertId = newest?.alert_id;
  useEffect(() => {
    if (newest === null || alertId === undefined) {
      return;
    }
    const isFirst = seenRef.current === undefined;
    // Alert ids grow with time, so a filter that shows older ones raises nothing.
    if (!isFirst && alertId > (seenRef.current ?? "") && document.hidden && isNotifyOn()) {
      try {
        new Notification(newest.title, { body: newest.body, tag: alertId });
      } catch {
        // The alert is still in the app; a refused notification must not break the page.
      }
    }
    if (isFirst || alertId > (seenRef.current ?? "")) {
      seenRef.current = alertId;
    }
  }, [alertId, newest]);
}
