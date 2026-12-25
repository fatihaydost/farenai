import "@testing-library/jest-dom/vitest";

import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { createRef } from "react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { SourceDetailDTO } from "../api/sourcesClient";
import { LocaleProvider, resetLocaleState } from "../i18n";
import { SettingsView } from "./SettingsView";
import { XRayDrawer } from "./XRayDrawer";

function makeJsonResponse(body: unknown, status = 200): Response {
  return new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function makeSourceDetail(
  overrides: Partial<SourceDetailDTO> = {},
): SourceDetailDTO {
  return {
    source_id: "src-1",
    name: "Scholarships Board",
    seed_url: "https://example.org/grants",
    active_spec_version: 2,
    graduation_state: "probation",
    health_state: "healthy",
    is_stale: false,
    baseline_established: true,
    consecutive_suspect_runs: 0,
    consecutive_fetch_errors: 0,
    schema_locked: true,
    probation_verified_runs: 1,
    probation_required_runs: 2,
    schedule_enabled: false,
    schedule_interval_s: 1800,
    notify_on_gone: false,
    next_run_at: null,
    last_run_at: "2026-12-11T10:00:00Z",
    last_healthy_at: "2026-12-11T10:00:00Z",
    last_run_status: "ok",
    last_error_message: null,
    active_record_count: 6,
    extractor_kind: "code",
    fetch_tier: "static_http",
    radar_id: null,
    latest_explore_state: null,
    repair_attempts_for_incident: 0,
    latest_repair_attempt: null,
    latest_run_summary: null,
    latest_probation_failure: null,
    record_schema: {
      fields: [
        {
          name: "id",
          type: "str",
          required: true,
          track_changes: true,
          label: "ID",
        },
        {
          name: "title",
          type: "str",
          required: true,
          track_changes: true,
          label: "Title",
        },
      ],
    },
    record_key: ["id"],
    ...overrides,
  };
}

function makeXRayPayload() {
  return {
    source_id: "src-1",
    active_spec_version: 2,
    graduation_state: "probation",
    health_state: "healthy",
    probation_verified_runs: 1,
    probation_required_runs: 2,
    health_canary_calls_today: 1,
    max_daily_health_canary_calls: 3,
    repair_attempts_today: 0,
    max_daily_repair_attempts: 4,
    usage_7d: {
      days: [
        { day_utc: "2026-12-05", tokens: 0, llm_calls: 0 },
        { day_utc: "2026-12-06", tokens: 0, llm_calls: 0 },
        { day_utc: "2026-12-07", tokens: 420, llm_calls: 1 },
        { day_utc: "2026-12-08", tokens: 0, llm_calls: 0 },
        { day_utc: "2026-12-09", tokens: 850, llm_calls: 2 },
        { day_utc: "2026-12-10", tokens: 0, llm_calls: 0 },
        { day_utc: "2026-12-11", tokens: 1200, llm_calls: 1 },
      ],
      total_tokens_7d: 2470,
      total_llm_calls_7d: 4,
      zero_llm_runs_7d: 14,
      llm_runs_7d: 3,
    },
    events: [
      {
        event_id: "01JEVT0002",
        source_id: "src-1",
        radar_id: null,
        run_id: "run-2",
        event_type: "run.finished",
        payload: { status: "ok", records_extracted: 6, total_tokens: 1200 },
        created_at: "2026-12-11T10:00:00Z",
      },
      {
        event_id: "01JEVT0001",
        source_id: "src-1",
        radar_id: null,
        run_id: "run-1",
        event_type: "spec.updated",
        payload: { to_version: 2, author: "manual" },
        created_at: "2026-12-11T09:00:00Z",
      },
    ],
    next_cursor: null,
  };
}

function makeSpecsList() {
  return {
    source_id: "src-1",
    active_spec_version: 2,
    schema_locked: true,
    items: [
      {
        version: 2,
        is_active: true,
        author: "manual",
        summary: "Updated selector",
        fetch_tier: "static_http",
        extractor_kind: "code",
        schema_compatible_with_active: true,
        created_at: "2026-12-11T09:00:00Z",
      },
      {
        version: 1,
        is_active: false,
        author: "explore",
        summary: "Initial explored spec",
        fetch_tier: "static_http",
        extractor_kind: "code",
        schema_compatible_with_active: true,
        created_at: "2026-12-01T00:00:00Z",
      },
    ],
  };
}

function makeSpecDetail(version: number, kind: "code" | "builtin" = "code") {
  return {
    source_id: "src-1",
    version,
    is_active: version === 2,
    created_at: "2026-12-11T09:00:00Z",
    spec: {
      version,
      author: version === 2 ? "manual" : "explore",
      summary: version === 2 ? "Updated selector" : "Initial explored spec",
      fetch_plan: {
        tier: "static_http",
        seed_urls: ["https://example.org/grants"],
        secret_header_refs: {},
      },
      extractor:
        kind === "code"
          ? {
              kind: "code",
              source:
                'def extract(docs):\n    return [{"id": "1", "title": "Grant A"}]\n',
            }
          : { kind: "builtin", name: "fixture_announcements_v1" },
      record_schema: {
        fields: [
          {
            name: "id",
            type: "str",
            required: true,
            track_changes: true,
          },
          {
            name: "title",
            type: "str",
            required: true,
            track_changes: true,
          },
        ],
      },
      record_key: ["id"],
      expectations: {
        min_records: 1,
        max_drop_ratio: 0.5,
        min_key_overlap: 0.3,
        min_fill_rate: 0.8,
        max_churn_ratio: 0.65,
        can_be_empty: false,
      },
      learnings: [],
    },
  };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  resetLocaleState("tr");
});

describe("XRayDrawer (M5 Dialog A11y, Timeline, Specs/Diff/Rollback, Snapshots)", () => {
  it("renders accessible dialog, 7-day progress bars without inline styles, specs diff, dry-run, rollback, dirty discard, and PDF snapshot notice", async () => {
    const fetchMock = vi.fn<typeof fetch>(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();

      if (url.includes("/api/sources/src-1/xray")) {
        return makeJsonResponse(makeXRayPayload());
      }
      if (url.includes("/api/sources/src-1/specs/diff")) {
        return makeJsonResponse({
          source_id: "src-1",
          from_version: 1,
          to_version: 2,
          extractor_unified_diff:
            "--- v1\n+++ v2\n@@ -1,2 +1,2 @@\n-old\n+new\n",
          fetch_plan_changed: false,
          fetch_plan_diff: {},
          expectations_changed: true,
          expectations_diff: { min_records: { from: 0, to: 1 } },
          schema_changed: false,
          learnings_changed: false,
        });
      }
      if (url.includes("/api/sources/src-1/specs/manual") && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as {
          dry_run?: boolean;
        };
        if (body.dry_run) {
          return makeJsonResponse({
            dry_run_only: true,
            dry_run: {
              ok: true,
              bundle_id: "bnd-1",
              records_extracted: 2,
              preview_records: [{ id: "1", title: "Grant A" }],
              validation_errors: [],
              stderr_tail: "",
              duration_ms: 42,
            },
            source: null,
            spec: null,
          });
        }
        return makeJsonResponse({
          dry_run_only: false,
          dry_run: {
            ok: true,
            bundle_id: "bnd-1",
            records_extracted: 2,
            preview_records: [],
            validation_errors: [],
            stderr_tail: "",
            duration_ms: 35,
          },
          source: makeSourceDetail({ active_spec_version: 3 }),
          spec: makeSpecDetail(3),
        });
      }
      if (
        url.includes("/api/sources/src-1/specs/rollback") &&
        method === "POST"
      ) {
        return makeJsonResponse({
          source: makeSourceDetail({ active_spec_version: 3 }),
          spec: makeSpecDetail(3),
          rolled_back_to_version: 1,
        });
      }
      if (url.includes("/api/sources/src-1/specs/2")) {
        return makeJsonResponse(makeSpecDetail(2));
      }
      if (url.includes("/api/sources/src-1/specs")) {
        return makeJsonResponse(makeSpecsList());
      }
      if (url.includes("/api/secrets")) {
        return makeJsonResponse({
          items: [
            {
              secret_id: "sec-1",
              name: "portal_auth",
              kind: "header",
              allowed_domains: ["example.org"],
              created_at: "2026-12-01T00:00:00Z",
              updated_at: "2026-12-01T00:00:00Z",
              referenced_by_source_ids: [],
            },
          ],
        });
      }
      if (url.includes("/api/sources/src-1/snapshots/bnd-pdf/preview")) {
        return makeJsonResponse({
          bundle_id: "bnd-pdf",
          source_id: "src-1",
          doc_index: 0,
          xhr_index: null,
          url: "https://example.org/notice.pdf",
          content_type: "application/pdf",
          size_bytes: 20480,
          is_pdf: true,
          truncated: false,
          preview_text: "",
        });
      }
      if (url.includes("/api/sources/src-1/snapshots")) {
        return makeJsonResponse({
          source_id: "src-1",
          items: [
            {
              bundle_id: "bnd-pdf",
              source_id: "src-1",
              fetched_at: "2026-12-11T10:00:00Z",
              document_count: 1,
              size_bytes: 20480,
              pinned: true,
              is_last_healthy: true,
              documents: [
                {
                  doc_index: 0,
                  url: "https://example.org/notice.pdf",
                  content_type: "application/pdf",
                  status_code: 200,
                  is_pdf: true,
                  xhr_count: 0,
                  xhr_urls: [],
                },
              ],
            },
          ],
        });
      }
      return makeJsonResponse({});
    });
    vi.stubGlobal("fetch", fetchMock);

    const onClose = vi.fn();
    const onSourceMutated = vi.fn();
    const triggerRef = createRef<HTMLButtonElement>();

    const { container } = render(
      <LocaleProvider initialLocale="en">
        <button ref={triggerRef} type="button">
          X-Ray
        </button>
        <XRayDrawer
          isOpen
          sourceId="src-1"
          detail={makeSourceDetail()}
          returnFocusRef={triggerRef}
          onClose={onClose}
          onSourceMutated={onSourceMutated}
        />
      </LocaleProvider>,
    );

    const dialog = screen.getByRole("dialog");
    expect(dialog).toHaveAttribute("aria-modal", "true");
    expect(dialog).toHaveAttribute("aria-labelledby");

    // Timeline tab renders 7-day progress bars & zero inline styles
    await waitFor(() => {
      expect(screen.getByText(/2,470 tokens/)).toBeInTheDocument();
    });
    expect(container.querySelectorAll("[style]")).toHaveLength(0);
    expect(container.querySelectorAll("progress.xray-day-progress")).toHaveLength(7);

    // Switch to Specs & Rollback tab
    fireEvent.click(screen.getByRole("tab", { name: "Specs & Rollback" }));
    await waitFor(() => {
      expect(screen.getByText("Schema and record key are locked")).toBeInTheDocument();
      expect(screen.getByText("+new")).toBeInTheDocument();
    });

    // Dry-run test
    fireEvent.click(screen.getByRole("button", { name: "Dry-run test" }));
    await waitFor(() => {
      expect(screen.getByText(/Dry-run passed — 2 records/)).toBeInTheDocument();
    });

    // Two-step rollback confirmation
    fireEvent.click(screen.getByRole("button", { name: "Roll back" }));
    expect(
      screen.getByText("Roll back to v1? This creates a new v3 version."),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Confirm" }));
    await waitFor(() => {
      expect(onSourceMutated).toHaveBeenCalledTimes(1);
    });

    // Edit code -> dirty discard guard on Escape
    const textarea = screen.getByLabelText("Extractor code (Python)");
    fireEvent.change(textarea, { target: { value: "def extract(docs): return []" } });
    fireEvent.keyDown(document, { key: "Escape" });
    expect(
      screen.getByText("You have unsaved editor changes. Close and discard them?"),
    ).toBeInTheDocument();
    expect(onClose).not.toHaveBeenCalled();

    // Switch to Snapshots tab and check PDF sandbox-only notice
    fireEvent.click(screen.getByRole("tab", { name: "Snapshots" }));
    await waitFor(() => {
      expect(screen.getByRole("button", { name: /PDF #1/ })).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("button", { name: /PDF #1/ }));
    await waitFor(() => {
      expect(
        screen.getByText("PDF bytes are parsed strictly inside the isolated sandbox."),
      ).toBeInTheDocument();
    });

    // Confirm discard closes drawer
    fireEvent.click(screen.getByRole("button", { name: "Discard & close" }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });
});

describe("SettingsView (M5 Secrets & Model Configs)", () => {
  it("clears secret value on create, sends JSON DELETE body, localizes 409/B-R1 errors, and preserves extra_body verbatim on model save (C1/I5)", async () => {
    let capturedPutModelsBody: Record<string, unknown> | null = null;
    let capturedDeleteInit: RequestInit | undefined;

    const fetchMock = vi.fn<typeof fetch>(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();

      if (url === "/api/secrets" && method === "GET") {
        return makeJsonResponse({
          items: [
            {
              secret_id: "sec-1",
              name: "in_use_token",
              kind: "header",
              allowed_domains: ["example.org"],
              created_at: "2026-12-01T00:00:00Z",
              updated_at: "2026-12-01T00:00:00Z",
              referenced_by_source_ids: ["src-1"],
            },
          ],
        });
      }
      if (url === "/api/secrets" && method === "POST") {
        return makeJsonResponse(
          {
            secret_id: "sec-2",
            name: "portal_cookie",
            kind: "cookie",
            allowed_domains: ["portal.example.org"],
            created_at: "2026-12-11T10:00:00Z",
            updated_at: "2026-12-11T10:00:00Z",
            referenced_by_source_ids: [],
          },
          201,
        );
      }
      if (url === "/api/secrets/in_use_token" && method === "DELETE") {
        capturedDeleteInit = init;
        return makeJsonResponse(
          {
            detail:
              "Secret 'in_use_token' is referenced by active sources: src-1",
          },
          409,
        );
      }
      if (url === "/api/model-configs" && method === "GET") {
        return makeJsonResponse({
          paid_models_allowed: false,
          llm_configured: true,
          roles: [
            {
              role: "explorer",
              source: "default",
              targets: [
                {
                  target_name: "or-free-1",
                  priority: 1,
                  provider: "openrouter",
                  model: "nvidia/nemotron-3-super-120b-a12b:free",
                  base_url: null,
                  extra_body: { reasoning: { enabled: false } },
                  supports_structured_output: true,
                  response_format_mode: "json_object",
                  timeout_s: 45,
                  max_tokens: 4096,
                  enabled: true,
                },
              ],
            },
            { role: "canary", source: "default", targets: [] },
            { role: "repairer", source: "default", targets: [] },
            { role: "analyst", source: "default", targets: [] },
          ],
        });
      }
      if (url === "/api/usage" && method === "GET") {
        return makeJsonResponse({
          days_7d: [],
          total_tokens_7d: 3200,
          total_tokens_30d: 14500,
          total_llm_calls_7d: 4,
          total_llm_calls_30d: 18,
          zero_llm_runs_30d: 92,
          total_runs_30d: 100,
          steady_state_zero_cost_ratio: 0.92,
        });
      }
      if (url === "/api/model-configs/explorer" && method === "PUT") {
        capturedPutModelsBody = JSON.parse(String(init?.body ?? "{}")) as Record<
          string,
          unknown
        >;
        return makeJsonResponse({
          role: "explorer",
          source: "db",
          targets: (capturedPutModelsBody["targets"] as unknown[]) ?? [],
          reloaded: false,
        });
      }
      return makeJsonResponse({});
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <LocaleProvider initialLocale="tr">
        <SettingsView />
      </LocaleProvider>,
    );

    // Everyday settings open first; credentials have their own section
    expect(screen.getByRole("tab", { name: "Genel" })).toHaveAttribute("aria-selected", "true");
    fireEvent.click(screen.getByRole("tab", { name: "Site girişleri" }));
    expect(
      screen.getByText(/şifreli saklanır ve bir daha gösterilmez/),
    ).toBeInTheDocument();
    fireEvent.click(screen.getByText("Yeni giriş bilgisi ekle"));

    // Create secret clears password input immediately
    fireEvent.change(screen.getByLabelText("Ad"), {
      target: { value: "portal_cookie" },
    });
    fireEvent.change(screen.getByLabelText("Tür"), {
      target: { value: "cookie" },
    });
    fireEvent.change(
      screen.getByLabelText("İzin verilen alan adları (virgülle)"),
      { target: { value: "portal.example.org" } },
    );
    const valInput = screen.getByLabelText("Değer") as HTMLInputElement;
    fireEvent.change(valInput, { target: { value: "super-secret-value" } });
    fireEvent.click(screen.getByRole("button", { name: "Kaydet" }));
    expect(valInput.value).toBe("");

    // Two-step delete sends JSON Content-Type + "{}" and localizes 409 in Turkish
    await waitFor(() => {
      expect(screen.getByText("in_use_token")).toBeInTheDocument();
    });
    const secretRow = screen
      .getByText("in_use_token")
      .closest("li") as HTMLElement;
    fireEvent.click(within(secretRow).getByRole("button", { name: "Sil" }));
    fireEvent.click(
      within(secretRow).getByRole("button", { name: "Silmeyi onayla" }),
    );
    await waitFor(() => {
      expect(
        screen.getByText(
          "Bu gizli anahtar etkin bir kaynak tarafından kullanılıyor; önce kaynağın bağlamasını kaldırın.",
        ),
      ).toBeInTheDocument();
    });
    expect(capturedDeleteInit?.body).toBe("{}");
    expect(
      (capturedDeleteInit?.headers as Record<string, string>)["Content-Type"],
    ).toBe("application/json");

    // Models tab: free guard banner, workspace usage, extra_body preserved verbatim, reloaded=false notice
    fireEvent.click(screen.getByRole("tab", { name: "Yapay zekâ" }));
    await waitFor(() => {
      expect(
        screen.getByText(
          "Ücretsiz model koruması etkin: yalnızca ':free' modelleri kabul edilir.",
        ),
      ).toBeInTheDocument();
      expect(screen.getByText("%92")).toBeInTheDocument();
    });

    fireEvent.click(
      screen.getByRole("button", { name: "Değişiklikleri kaydet" }),
    );
    await waitFor(() => {
      expect(
        screen.getByText(/sunucuyu yeniden başlatın/i),
      ).toBeInTheDocument();
    });
    const savedTargets = (
      capturedPutModelsBody as Record<string, unknown> | null
    )?.["targets"] as Array<Record<string, unknown>> | undefined;
    expect(savedTargets?.[0]?.["extra_body"]).toEqual({
      reasoning: { enabled: false },
    });
    expect(savedTargets?.[0]?.["supports_structured_output"]).toBe(true);
    expect(savedTargets?.[0]?.["response_format_mode"]).toBe("json_object");
  });
});
