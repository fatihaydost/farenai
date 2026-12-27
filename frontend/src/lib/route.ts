/**
 * Hash-based routes so a view can be bookmarked, reloaded and navigated with Back/Forward.
 *
 * Hash routing needs no server fallback, so it works with `vite dev`, `vite preview` and
 * any static host without configuration.
 */

export type RouteView =
  | "today"
  | "sources"
  | "source"
  | "radar"
  | "create-radar"
  | "alerts"
  | "actions"
  | "settings"
  | "explore";

export interface AppRoute {
  readonly view: RouteView;
  readonly sourceId: string | null;
  readonly radarId: string | null;
}

const ID_PATTERN = /^[A-Za-z0-9_-]{1,128}$/;

const STATIC_VIEWS: Readonly<Record<string, RouteView>> = {
  today: "today",
  alerts: "alerts",
  actions: "actions",
  settings: "settings",
};

function cleanId(raw: string | undefined): string | null {
  if (raw === undefined) {
    return null;
  }
  let decoded: string;
  try {
    decoded = decodeURIComponent(raw);
  } catch {
    return null;
  }
  return ID_PATTERN.test(decoded) ? decoded : null;
}

/** Parse `location.hash`; returns `null` for an empty or unrecognised hash. */
export function parseRouteHash(hash: string): AppRoute | null {
  const path = hash.replace(/^#/, "").replace(/^\/+/, "").replace(/\/+$/, "");
  if (path.length === 0) {
    return null;
  }
  const [head, second, ...rest] = path.split("/");
  if (rest.length > 0) {
    return null;
  }
  if (second === undefined && head !== undefined && head in STATIC_VIEWS) {
    return { view: STATIC_VIEWS[head] as RouteView, sourceId: null, radarId: null };
  }
  if (head === "sources") {
    if (second === undefined) {
      return { view: "sources", sourceId: null, radarId: null };
    }
    if (second === "new") {
      return { view: "explore", sourceId: null, radarId: null };
    }
    const sourceId = cleanId(second);
    return sourceId === null ? null : { view: "source", sourceId, radarId: null };
  }
  if (head === "radars") {
    if (second === "new") {
      return { view: "create-radar", sourceId: null, radarId: null };
    }
    const radarId = cleanId(second);
    return radarId === null ? null : { view: "radar", sourceId: null, radarId };
  }
  return null;
}

/** Format the hash for a route; `""` means "no specific route" (an empty workspace). */
export function formatRouteHash(route: AppRoute): string {
  switch (route.view) {
    case "today":
    case "alerts":
    case "actions":
    case "settings":
    case "sources":
      return `#/${route.view}`;
    case "explore":
      return "#/sources/new";
    case "create-radar":
      return "#/radars/new";
    case "radar":
      return route.radarId === null ? "" : `#/radars/${encodeURIComponent(route.radarId)}`;
    case "source":
      return route.sourceId === null ? "" : `#/sources/${encodeURIComponent(route.sourceId)}`;
  }
}

export function readInitialRoute(): AppRoute | null {
  if (typeof window === "undefined") {
    return null;
  }
  return parseRouteHash(window.location.hash);
}
