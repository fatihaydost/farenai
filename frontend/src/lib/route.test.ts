import { describe, expect, it } from "vitest";

import { formatRouteHash, parseRouteHash, type AppRoute } from "./route";

describe("route hash", () => {
  it("round-trips every view", () => {
    const routes: AppRoute[] = [
      { view: "source", sourceId: "src_01ABC", radarId: null },
      { view: "radar", sourceId: null, radarId: "rad_01XYZ" },
      { view: "explore", sourceId: null, radarId: null },
      { view: "create-radar", sourceId: null, radarId: null },
      { view: "today", sourceId: null, radarId: null },
      { view: "alerts", sourceId: null, radarId: null },
      { view: "actions", sourceId: null, radarId: null },
      { view: "settings", sourceId: null, radarId: null },
    ];
    for (const route of routes) {
      expect(parseRouteHash(formatRouteHash(route))).toEqual(route);
    }
  });

  it("returns null for empty or unknown hashes", () => {
    for (const hash of ["", "#", "#/", "#/nope", "#/sources/a/b", "#/radars/"]) {
      expect(parseRouteHash(hash)).toBeNull();
    }
  });

  it("opens the list of all sources", () => {
    const route = { view: "sources", sourceId: null, radarId: null } as const;
    expect(parseRouteHash("#/sources")).toEqual(route);
    expect(formatRouteHash(route)).toBe("#/sources");
  });

  it("rejects ids with unsafe characters", () => {
    expect(parseRouteHash("#/sources/%3Cscript%3E")).toBeNull();
    expect(parseRouteHash("#/sources/..%2F..")).toBeNull();
    expect(parseRouteHash("#/radars/%E0%A4%A")).toBeNull();
  });

  it("tolerates a missing leading slash and a trailing slash", () => {
    expect(parseRouteHash("#settings/")).toEqual({
      view: "settings",
      sourceId: null,
      radarId: null,
    });
  });

  it("formats an empty hash when the selected entity is missing", () => {
    expect(formatRouteHash({ view: "source", sourceId: null, radarId: null })).toBe("");
    expect(formatRouteHash({ view: "radar", sourceId: null, radarId: null })).toBe("");
  });
});
