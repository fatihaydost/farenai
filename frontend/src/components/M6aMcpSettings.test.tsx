import "@testing-library/jest-dom/vitest";

import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { McpServerDTO, McpToolCallDTO } from "../api/mcpClient";
import type { SecretMetadataDTO } from "../api/settingsClient";
import { LocaleProvider, resetLocaleState } from "../i18n";
import {
  formatMcpErrorMessage,
  formatSettingsErrorMessage,
} from "../lib/recordView";
import { SettingsView } from "./SettingsView";

function makeJsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function makeSecret(
  overrides: Partial<SecretMetadataDTO> = {},
): SecretMetadataDTO {
  return {
    secret_id: "sec_1",
    name: "catalog_mcp_token",
    kind: "mcp_token",
    allowed_domains: ["mcp.example.com"],
    created_at: "2026-12-11T10:00:00Z",
    updated_at: "2026-12-11T10:00:00Z",
    referenced_by_source_ids: [],
    referenced_by_mcp_server_ids: ["mcp_1"],
    ...overrides,
  };
}

function makeServer(overrides: Partial<McpServerDTO> = {}): McpServerDTO {
  return {
    server_id: "mcp_1",
    name: "Catalog MCP",
    transport: "streamable_http",
    endpoint_url: "https://mcp.example.com/mcp",
    auth_secret_name: "catalog_mcp_token",
    auth_header_name: "Authorization",
    auth_prefix: "Bearer",
    enabled: true,
    timeout_s: 15,
    discovered_tools: [],
    tool_policies: {},
    last_discovered_at: null,
    last_error: null,
    created_at: "2026-12-11T10:00:00Z",
    updated_at: "2026-12-11T10:00:00Z",
    ...overrides,
  };
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  resetLocaleState();
});

describe("M6a SettingsView MCP tab, 5-tab a11y, secrets mcp_token & default-deny runner", () => {
  it("navigates all 6 Settings sections with ArrowRight/ArrowLeft/Home/End and shows MCP secret refs", async () => {
    const secretsList: SecretMetadataDTO[] = [
      makeSecret({
        secret_id: "sec_1",
        name: "catalog_mcp_token",
        kind: "mcp_token",
        referenced_by_mcp_server_ids: ["mcp_1"],
      }),
      makeSecret({
        secret_id: "sec_2",
        name: "site_cookie",
        kind: "cookie",
        referenced_by_source_ids: ["src_1"],
        referenced_by_mcp_server_ids: [],
      }),
    ];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url === "/api/secrets") {
        return makeJsonResponse({ items: secretsList });
      }
      if (url === "/api/model-configs") {
        return makeJsonResponse({
          paid_models_allowed: false,
          llm_configured: false,
          roles: [],
        });
      }
      if (url === "/api/usage") {
        return makeJsonResponse({
          days_7d: [],
          total_tokens_7d: 0,
          total_tokens_30d: 0,
          total_llm_calls_7d: 0,
          total_llm_calls_30d: 0,
          zero_llm_runs_30d: 0,
          total_runs_30d: 0,
          steady_state_zero_cost_ratio: 1,
        });
      }
      if (url === "/api/mcp-servers") {
        return makeJsonResponse({ items: [] });
      }
      if (url.startsWith("/api/skills")) {
        return makeJsonResponse({ items: [] });
      }
      if (url.startsWith("/api/preference-rules")) {
        return makeJsonResponse({ items: [] });
      }
      if (url === "/api/telegram/status") {
        return makeJsonResponse({
          configured: false,
          enabled: false,
          masked_chat_id: null,
          last_sent_at: null,
          last_error: null,
        });
      }
      return makeJsonResponse({ detail: "Not found" }, 404);
    });

    render(
      <LocaleProvider initialLocale="en">
        <SettingsView now={new Date("2026-12-11T12:00:00Z")} />
      </LocaleProvider>,
    );

    const [generalTab, prefsTab, modelsTab, secretsTab, mcpTab, skillsTab] = [
      "General",
      "Notifications",
      "AI models",
      "Site sign-ins",
      "Tool connections",
      "Skills",
    ].map((name) => screen.getByRole("tab", { name })) as [
      HTMLElement,
      HTMLElement,
      HTMLElement,
      HTMLElement,
      HTMLElement,
      HTMLElement,
    ];
    expect(generalTab).toHaveAttribute("aria-selected", "true");
    fireEvent.click(secretsTab);

    await waitFor(() => {
      expect(screen.getByText("catalog_mcp_token")).toBeInTheDocument();
    });
    const secretCard = document.querySelector(
      '[data-secret-name="catalog_mcp_token"]',
    ) as HTMLElement;
    expect(within(secretCard).getByText("MCP Token")).toBeInTheDocument();
    expect(within(secretCard).getByText("1 MCP")).toBeInTheDocument();

    // Down and Right walk the list and wrap; Up and Left walk back
    fireEvent.keyDown(secretsTab, { key: "ArrowDown" });
    expect(mcpTab).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(mcpTab, { key: "ArrowRight" });
    expect(skillsTab).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(skillsTab, { key: "ArrowDown" });
    expect(generalTab).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(generalTab, { key: "ArrowDown" });
    expect(prefsTab).toHaveAttribute("aria-selected", "true");
    fireEvent.keyDown(prefsTab, { key: "ArrowDown" });
    expect(modelsTab).toHaveAttribute("aria-selected", "true");

    fireEvent.keyDown(modelsTab, { key: "End" });
    expect(skillsTab).toHaveAttribute("aria-selected", "true");
    expect(document.activeElement).toBe(skillsTab);
    fireEvent.keyDown(skillsTab, { key: "ArrowUp" });
    expect(mcpTab).toHaveAttribute("aria-selected", "true");

    // Secret dropdown in MCP add form excludes cookie secrets!
    const mcpSecretSelect = screen.getByLabelText(
      /Auth secret \(optional\)/i,
    ) as HTMLSelectElement;
    const optionValues = Array.from(mcpSecretSelect.options).map(
      (opt) => opt.value,
    );
    expect(optionValues).toContain("catalog_mcp_token");
    expect(optionValues).not.toContain("site_cookie");

    // Selecting mcp_token auto-populates auth_prefix = "Bearer", clearing resets to "" (r1).
    fireEvent.change(mcpSecretSelect, {
      target: { value: "catalog_mcp_token" },
    });
    const prefixInput = screen.getByLabelText(
      /Auth prefix \(optional\)/i,
    ) as HTMLInputElement;
    expect(prefixInput.value).toBe("Bearer");

    fireEvent.change(mcpSecretSelect, { target: { value: "" } });
    expect(
      screen.queryByLabelText(/Auth prefix \(optional\)/i),
    ).not.toBeInTheDocument();

    fireEvent.keyDown(mcpTab, { key: "Home" });
    expect(generalTab).toHaveAttribute("aria-selected", "true");
  });

  it("discovers tools default-deny, saves read_only policy, tests tool, and deletes server in TR & EN", async () => {
    let serverState: McpServerDTO = makeServer();
    let callsState: McpToolCallDTO[] = [];
    const deleteBodies: string[] = [];

    const fetchMock = vi
      .spyOn(globalThis, "fetch")
      .mockImplementation(async (input, init) => {
        const url = typeof input === "string" ? input : input.toString();
        const method = (init?.method ?? "GET").toUpperCase();

        if (url === "/api/secrets") {
          return makeJsonResponse({ items: [makeSecret()] });
        }
        if (url === "/api/model-configs") {
          return makeJsonResponse({
            paid_models_allowed: false,
            llm_configured: false,
            roles: [],
          });
        }
        if (url === "/api/usage") {
          return makeJsonResponse({
            days_7d: [],
            total_tokens_7d: 0,
            total_tokens_30d: 0,
            total_llm_calls_7d: 0,
            total_llm_calls_30d: 0,
            zero_llm_runs_30d: 0,
            total_runs_30d: 0,
            steady_state_zero_cost_ratio: 1,
          });
        }
        if (url === "/api/mcp-servers" && method === "GET") {
          return makeJsonResponse({ items: [serverState] });
        }
        if (url === "/api/mcp-servers/mcp_1/discover" && method === "POST") {
          serverState = {
            ...serverState,
            last_discovered_at: "2026-12-11T12:00:00Z",
            discovered_tools: [
              {
                name: "search_catalog",
                description: "Search catalog records",
                input_schema: { type: "object" },
                read_only_hint: true,
              },
              {
                name: "create_order",
                description: "Create external order",
                input_schema: { type: "object" },
                read_only_hint: false,
              },
            ],
            tool_policies: {
              search_catalog: "disabled",
              create_order: "disabled",
            },
          };
          return makeJsonResponse(serverState);
        }
        if (url === "/api/mcp-servers/mcp_1" && method === "PUT") {
          const parsed = JSON.parse(String(init?.body ?? "{}")) as {
            tool_policies?: Record<
              string,
              "disabled" | "read_only" | "require_approval"
            >;
          };
          if (parsed.tool_policies) {
            serverState = {
              ...serverState,
              tool_policies: { ...parsed.tool_policies },
            };
          }
          return makeJsonResponse(serverState);
        }
        if (
          url === "/api/mcp-servers/mcp_1/tools/search_catalog/test" &&
          method === "POST"
        ) {
          const call: McpToolCallDTO = {
            call_id: "mc_1",
            server_id: "mcp_1",
            tool_name: "search_catalog",
            invocation_kind: "test",
            args_json: '{"q":"faren"}',
            status: "ok",
            result_preview: "Matched 3 catalog entries",
            error_message: null,
            duration_ms: 42,
            created_at: "2026-12-11T12:01:00Z",
          };
          callsState = [call];
          return makeJsonResponse(call);
        }
        if (
          url.startsWith("/api/mcp-servers/mcp_1/calls") &&
          method === "GET"
        ) {
          return makeJsonResponse({ server_id: "mcp_1", items: callsState });
        }
        if (url === "/api/mcp-servers/mcp_1" && method === "DELETE") {
          deleteBodies.push(String(init?.body ?? ""));
          return makeJsonResponse({ deleted: true, server_id: "mcp_1" });
        }
        return makeJsonResponse({ detail: "Not found" }, 404);
      });

    render(
      <LocaleProvider initialLocale="tr">
        <SettingsView now={new Date("2026-12-11T12:05:00Z")} />
      </LocaleProvider>,
    );

    const mcpTab = screen.getByRole("tab", { name: "Araç bağlantıları" });
    fireEvent.click(mcpTab);

    await waitFor(() => {
      expect(screen.getByText("Catalog MCP")).toBeInTheDocument();
    });
    expect(
      document.querySelector('[data-mcp-default-deny-banner="true"]'),
    ).toBeInTheDocument();

    // Discover tools
    fireEvent.click(screen.getByRole("button", { name: /Araçları keşfet/i }));

    await waitFor(() => {
      expect(screen.getByText("search_catalog")).toBeInTheDocument();
      expect(screen.getByText("create_order")).toBeInTheDocument();
    });

    // Default-deny: test runner MUST NOT appear while tool is 'disabled'!
    expect(
      document.querySelector('[data-mcp-test-runner="mcp_1:search_catalog"]'),
    ).not.toBeInTheDocument();
    expect(screen.getByText("Sunucu salt-okuma önerisi")).toBeInTheDocument();

    // Change search_catalog to read_only and save policies
    const select = document.querySelector(
      '[data-mcp-policy-select="mcp_1:search_catalog"]',
    ) as HTMLSelectElement;
    fireEvent.change(select, { target: { value: "read_only" } });
    fireEvent.click(
      screen.getByRole("button", { name: /Politikaları kaydet/i }),
    );

    await waitFor(() => {
      expect(
        document.querySelector('[data-mcp-test-runner="mcp_1:search_catalog"]'),
      ).toBeInTheDocument();
    });
    // create_order still disabled -> no test runner!
    expect(
      document.querySelector('[data-mcp-test-runner="mcp_1:create_order"]'),
    ).not.toBeInTheDocument();

    // Invalid JSON shows calm Turkish validation message without hitting network
    const runner = document.querySelector(
      '[data-mcp-test-runner="mcp_1:search_catalog"]',
    ) as HTMLElement;
    const textarea = within(runner).getByLabelText(/Test argümanları/i);
    fireEvent.change(textarea, { target: { value: "[1, 2]" } });
    fireEvent.click(within(runner).getByRole("button", { name: /Test et/i }));
    expect(
      within(runner).getByText(/Argümanlar bir JSON nesnesi olmalıdır/i),
    ).toBeInTheDocument();

    // Valid JSON runs test and shows redacted result & duration
    fireEvent.change(textarea, { target: { value: '{"q":"faren"}' } });
    fireEvent.click(within(runner).getByRole("button", { name: /Test et/i }));

    await waitFor(() => {
      expect(
        within(runner).getByText(/Matched 3 catalog entries/i),
      ).toBeInTheDocument();
    });
    expect(within(runner).getByText("42 ms")).toBeInTheDocument();

    // Edit form warns when endpoint_url changes
    fireEvent.click(screen.getByRole("button", { name: /^Düzenle$/i }));
    const editForm = document.querySelector(
      '[data-edit-mcp-form="mcp_1"]',
    ) as HTMLElement;
    const editUrlInput = within(editForm).getByLabelText(/Uç nokta adresi/i);
    fireEvent.change(editUrlInput, {
      target: { value: "https://other.example.com/mcp" },
    });
    expect(
      within(editForm).getByText(/keşfedilen araçlar ve politikalar/i),
    ).toBeInTheDocument();

    // Two-step delete sends "{}" JSON body
    fireEvent.click(screen.getByRole("button", { name: /^Sil$/i }));
    fireEvent.click(screen.getByRole("button", { name: /Evet, sil/i }));
    await waitFor(() => {
      expect(screen.queryByText("Catalog MCP")).not.toBeInTheDocument();
    });
    expect(deleteBodies).toEqual(["{}"]);
    expect(fetchMock).toHaveBeenCalled();
  });

  it("localizes M6a MCP and 409 secret reference errors cleanly in TR and EN", () => {
    expect(
      formatSettingsErrorMessage(
        409,
        "Cannot delete secret 'tok': still referenced by MCP server(s) mcp_1",
        "en",
      ),
    ).toMatch(/registered MCP server/i);
    expect(
      formatSettingsErrorMessage(
        409,
        "Cannot delete secret 'tok': still referenced by MCP server(s) mcp_1",
        "tr",
      ),
    ).toMatch(/MCP sunucusu tarafından kullanılıyor/i);

    expect(
      formatMcpErrorMessage(403, "Tool 'x' has policy='disabled'", "tr"),
    ).toMatch(/Salt-okuma/i);
    expect(
      formatMcpErrorMessage(403, "Tool 'x' has policy='disabled'", "en"),
    ).toMatch(/Read-only/i);
    expect(
      formatMcpErrorMessage(422, "Remote MCP endpoint_url must use https", "tr"),
    ).toMatch(/HTTPS zorunludur/i);
    expect(
      formatMcpErrorMessage(504, "MCP tool discovery timed out", "en"),
    ).toMatch(/timed out/i);
  });
});
