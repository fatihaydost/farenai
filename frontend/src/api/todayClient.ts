import type { components } from "./generated";
import { ApiError } from "./sourcesClient";

export type TodayResponse = components["schemas"]["TodayResponse"];
export type TodaySourceDTO = components["schemas"]["TodaySourceDTO"];
export type TodayItemDTO = components["schemas"]["TodayItemDTO"];

/** What arrived on every source since `since`; the server reads stored rows, never a model. */
export async function fetchToday(
  since: string,
  today: string,
  signal?: AbortSignal,
): Promise<TodayResponse> {
  const query = new URLSearchParams({ since, today });
  const response = await fetch(`/api/today?${query.toString()}`, {
    method: "GET",
    headers: { Accept: "application/json" },
    cache: "no-store",
    ...(signal !== undefined ? { signal } : {}),
  });
  if (!response.ok) {
    throw new ApiError(response.status, response.statusText || `HTTP ${response.status}`);
  }
  const body = (await response.json()) as Partial<TodayResponse> | null;
  if (body === null || !Array.isArray(body.sources)) {
    throw new ApiError(502, "Unexpected response");
  }
  return body as TodayResponse;
}
