import { useCallback, useState, useSyncExternalStore } from "react";

export const MAP_PANEL_STORAGE_KEY = "faren.panel";
/** The width from which the panel lies beside the radar; the same value as in map.css. */
const BESIDE = "(min-width: 1160px)";

function readOpen(): boolean {
  try {
    return window.localStorage.getItem(MAP_PANEL_STORAGE_KEY) !== "closed";
  } catch {
    return true;
  }
}

function besideQuery(): MediaQueryList | null {
  return typeof window.matchMedia === "function" ? window.matchMedia(BESIDE) : null;
}

function watchBeside(onChange: () => void): () => void {
  const query = besideQuery();
  query?.addEventListener("change", onChange);
  return () => query?.removeEventListener("change", onChange);
}

export interface MapPanel {
  readonly isOpen: boolean;
  /** Only a panel beside the radar can be put away; below it, it is the page itself. */
  readonly canClose: boolean;
  readonly setOpen: (open: boolean) => void;
}

/** One choice for every map page, kept in this browser. */
export function useMapPanel(): MapPanel {
  const [wanted, setWanted] = useState(readOpen);
  const canClose = useSyncExternalStore(watchBeside, () => besideQuery()?.matches ?? false);
  const setOpen = useCallback((open: boolean) => {
    setWanted(open);
    try {
      if (open) {
        window.localStorage.removeItem(MAP_PANEL_STORAGE_KEY);
      } else {
        window.localStorage.setItem(MAP_PANEL_STORAGE_KEY, "closed");
      }
    } catch {
      // The choice still holds until the page is closed.
    }
  }, []);
  return { isOpen: wanted || !canClose, canClose, setOpen };
}
