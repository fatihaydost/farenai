import { useSyncExternalStore } from "react";

/** The width under which the bar at the bottom takes over; the same value as in the styles. */
const PHONE = "(max-width: 720px)";

function query(): MediaQueryList | null {
  return typeof window.matchMedia === "function" ? window.matchMedia(PHONE) : null;
}

function watch(onChange: () => void): () => void {
  const media = query();
  media?.addEventListener?.("change", onChange);
  return () => media?.removeEventListener?.("change", onChange);
}

export function useIsPhone(): boolean {
  return useSyncExternalStore(watch, () => query()?.matches ?? false);
}
