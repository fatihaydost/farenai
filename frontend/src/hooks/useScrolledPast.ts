import { useSyncExternalStore } from "react";

function watch(onChange: () => void): () => void {
  window.addEventListener("scroll", onChange, { passive: true });
  return () => window.removeEventListener("scroll", onChange);
}

/** Whether the page has been scrolled further than `depth` pixels. */
export function useScrolledPast(depth: number): boolean {
  return useSyncExternalStore(watch, () => window.scrollY > depth);
}
