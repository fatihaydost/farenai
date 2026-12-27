import type { components } from "./generated";
import { ApiError, buildJsonMutationInit } from "./sourcesClient";
import type { RoleModelConfigDTO, RoleName } from "./settingsClient";

type Schemas = components["schemas"];
export type ProviderDTO = Schemas["ProviderDTO"];
export type ProviderPreset = ProviderDTO["preset"];
export type ProviderModelDTO = Schemas["ProviderModel"];
export type ProvidersListResponse = Schemas["ProvidersListResponse"];
export type ProviderSaveRequest = Schemas["ProviderSaveRequest"];
export type ProviderSaveResponse = Schemas["ProviderSaveResponse"];
export type ProviderCheckRequest = Schemas["ProviderCheckRequest"];
export type ProviderCheckResponse = Schemas["ProviderCheckResponse"];

async function request<T>(url: string, init: RequestInit): Promise<T> {
  const response = await fetch(url, init);
  if (!response.ok) {
    let detail = response.statusText || `HTTP ${response.status}`;
    try {
      const body = (await response.json()) as { detail?: unknown };
      if (typeof body.detail === "string") {
        detail = body.detail;
      }
    } catch {
      // The status line has to do.
    }
    throw new ApiError(response.status, detail);
  }
  return (await response.json()) as T;
}

const read = (signal?: AbortSignal): RequestInit => ({
  method: "GET",
  headers: { Accept: "application/json" },
  cache: "no-store",
  ...(signal === undefined ? {} : { signal }),
});

export const fetchProviders = (signal?: AbortSignal): Promise<ProvidersListResponse> =>
  request("/api/providers", read(signal));

export const fetchProviderModels = (id: string): Promise<Schemas["ProviderModelsResponse"]> =>
  request(`/api/providers/${encodeURIComponent(id)}/models`, read());

export const checkProvider = (body: ProviderCheckRequest): Promise<ProviderCheckResponse> =>
  request("/api/providers/check", buildJsonMutationInit("POST", JSON.stringify(body)));

export const saveProvider = (
  id: string | null,
  body: ProviderSaveRequest,
): Promise<ProviderSaveResponse> =>
  id === null
    ? request("/api/providers", buildJsonMutationInit("POST", JSON.stringify(body)))
    : request(`/api/providers/${encodeURIComponent(id)}`, buildJsonMutationInit("PUT", JSON.stringify(body)));

export const deleteProvider = (id: string): Promise<ProvidersListResponse> =>
  request(`/api/providers/${encodeURIComponent(id)}`, buildJsonMutationInit("DELETE"));

export const setFreeOnly = (freeOnly: boolean): Promise<ProvidersListResponse> =>
  request("/api/model-policy", buildJsonMutationInit("PUT", JSON.stringify({ free_only: freeOnly })));

export const resetRoleModels = (role: RoleName): Promise<RoleModelConfigDTO> =>
  request(`/api/model-configs/${role}`, buildJsonMutationInit("DELETE"));
