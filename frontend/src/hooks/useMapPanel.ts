import { useCallback, useState, useSyncExternalStore } from "react";

export const SIDE_STORAGE_KEY = "faren.side";
/** The width from which list and radar stand side by side; the same value as in map.css. */
const BESIDE = "(min-width: 1160px)";

function readOpen(): boolean {
  try {
    return window.localStorage.getItem(SIDE_STORAGE_KEY) !== "closed";
  } catch {
    return true;
  }
}

function besideQuery(): MediaQueryList | null {
  return typeof window.matchMedia === "function" ? window.matchMedia(BESIDE) : null;
}

function watchBeside(onChange: () => void): () => void {
  const query = besideQuery();
  query?.addEventListener?.("change", onChange);
  return () => query?.removeEventListener?.("change", onChange);
}

/** Whether the window is wide enough for two panes. */
export function useIsBeside(): boolean {
  return useSyncExternalStore(watchBeside, () => besideQuery()?.matches ?? false);
}

export interface MapPanel {
  readonly isOpen: boolean;
  /** Only a pane beside the list can be put away; above it, the radar is part of the page. */
  readonly canClose: boolean;
  readonly setOpen: (open: boolean) => void;
}

/** Whether the right pane is shown: one choice for every page, kept in this browser. */
export function useMapPanel(): MapPanel {
  const [wanted, setWanted] = useState(readOpen);
  const canClose = useIsBeside();
  const setOpen = useCallback((open: boolean) => {
    setWanted(open);
    try {
      if (open) {
        window.localStorage.removeItem(SIDE_STORAGE_KEY);
      } else {
        window.localStorage.setItem(SIDE_STORAGE_KEY, "closed");
      }
    } catch {
      // The choice still holds until the page is closed.
    }
  }, []);
  return { isOpen: wanted || !canClose, canClose, setOpen };
}
