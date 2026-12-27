import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { components } from "../api/generated";
import type {
  PreferenceRuleDTO,
  TelegramStatusDTO,
  TemplateCardDTO,
} from "../api/preferencesClient";
import { LocaleProvider } from "../i18n";
import {
  formatPreferenceErrorMessage,
  formatTelegramErrorMessage,
  formatTemplateErrorMessage,
} from "../lib/recordView";
import { ExploreCreatePanel } from "./ExploreCreatePanel";
import { SettingsView } from "./SettingsView";

type RadarSummaryDTO = components["schemas"]["RadarSummaryDTO"];

const FORBIDDEN_EN_JARGON_RE =
  /\b(?:polling|webhook|digest|analyst|crawler|scraper|canary|probation)\b/i;

function makeJsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

const SAMPLE_TEMPLATES: readonly TemplateCardDTO[] = [
  {
    template_id: "scholarships_grants",
    category: "scholarships",
    title_tr: "Burs & Hibe İlanları",
    title_en: "Scholarships & Grants",
    summary_tr: "Burs duyurularını takip edin.",
    summary_en: "Track application deadlines and fellowship calls.",
    goal_tr: "Yeni burs ilanlarını takip et.",
    goal_en: "Track new scholarship and grant calls.",
    recommended_fetch_tier: "static_http",
    recommended_interval_s: 21600,
    starter_skill_slug: "scholarships-grants-triage",
    starter_skill_installed: false,
  },
  {
    template_id: "price_stock_watch",
    category: "price_stock",
    title_tr: "Fiyat & Stok Takibi",
    title_en: "Price & Stock Watch",
    summary_tr: "Fiyat düşüşlerini yakalayın.",
    summary_en: "Catch genuine price drops and stock alerts.",
    goal_tr: "Ürün fiyatı ve stok durumunu izle.",
    goal_en: "Track product price and stock availability.",
    recommended_fetch_tier: "browser",
    recommended_interval_s: 3600,
    starter_skill_slug: "price-stock-signals",
    starter_skill_installed: false,
  },
];

const SAMPLE_RADARS: readonly RadarSummaryDTO[] = [
  {
    radar_id: "rad_1",
    name: "Grants Group",
    description: "Scholarships & grants",
    status: "active",
    enabled: true,
    member_count: 1,
    unread_alert_count: 0,
    batch_running: false,
    latest_brief_at: null,
    created_at: "2026-12-10T10:00:00Z",
    updated_at: "2026-12-10T10:00:00Z",
  },
];

describe("M7 Starter Template Gallery, Preference Rules & Telegram Settings UI", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("fills only the description from a template, gives typed text back, and handles 409 install calmly", async () => {
    let installCalls = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();
      if (url === "/api/templates" && method === "GET") {
        return makeJsonResponse({ items: SAMPLE_TEMPLATES });
      }
      if (
        url === "/api/templates/scholarships_grants/install-skill" &&
        method === "POST"
      ) {
        installCalls += 1;
        return makeJsonResponse({ detail: "Already installed" }, 409);
      }
      return makeJsonResponse({ detail: "Not found" }, 404);
    });

    const onSubmit = vi.fn().mockResolvedValue(undefined);
    render(
      <LocaleProvider initialLocale="en">
        <ExploreCreatePanel
          onSubmit={onSubmit}
          onCancel={vi.fn()}
          browserAvailable={false}
        />
      </LocaleProvider>,
    );

    await waitFor(() => {
      expect(screen.getByText("Scholarships & Grants")).toBeInTheDocument();
    });

    fireEvent.change(screen.getByLabelText(/What should be tracked/i), {
      target: { value: "Only laptops" },
    });
    fireEvent.click(screen.getByText("Price & Stock Watch"));
    const goalBox = screen.getByLabelText(
      /What should be tracked/i,
    ) as HTMLTextAreaElement;
    expect(goalBox.value).toBe("Track product price and stock availability.");
    const tierSelect = screen.getByLabelText(
      /Page reading mode/i,
    ) as HTMLSelectElement;
    expect(tierSelect.value).toBe("");
    fireEvent.click(screen.getByRole("button", { name: "Bring mine back" }));
    expect(goalBox.value).toBe("Only laptops");

    // 409 on install transitions calmly to Installed chip with zero error alert (m5)
    fireEvent.click(
      document.querySelector(
        '[data-install-template-skill="scholarships_grants"]',
      ) as HTMLButtonElement,
    );
    await waitFor(() => {
      expect(
        document.querySelector(
          '[data-template-installed="scholarships_grants"]',
        ),
      ).toBeInTheDocument();
    });
    expect(installCalls).toBe(1);
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(document.body.textContent ?? "").not.toMatch(FORBIDDEN_EN_JARGON_RE);
  });

  it("manages Preference Rules CRUD, Distill, and Telegram controls in Settings -> Preferences with zero forbidden jargon", async () => {
    let rules: PreferenceRuleDTO[] = [
      {
        rule_id: "prf_1",
        scope_radar_id: "rad_1",
        source_id: null,
        kind: "mute",
        pattern: "newsletter",
        field_name: null,
        weight: 0.0,
        enabled: true,
        origin: "user",
        created_at: "2026-12-12T09:00:00Z",
        updated_at: "2026-12-12T09:00:00Z",
      },
    ];
    let telegramStatus: TelegramStatusDTO = {
      configured: true,
      enabled: false,
      masked_chat_id: "*****3456",
      last_sent_at: null,
      last_error: null,
    };
    const deleteBodies: string[] = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();
      if (url === "/api/secrets") return makeJsonResponse({ items: [] });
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
      if (url === "/api/preference-rules" && method === "GET") {
        return makeJsonResponse({ items: rules });
      }
      if (url === "/api/preference-rules" && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as {
          kind: PreferenceRuleDTO["kind"];
          pattern: string;
          weight: number;
          scope_radar_id: string | null;
        };
        const created: PreferenceRuleDTO = {
          rule_id: "prf_2",
          scope_radar_id: body.scope_radar_id,
          source_id: null,
          kind: body.kind,
          pattern: body.pattern,
          field_name: null,
          weight: body.weight,
          enabled: true,
          origin: "user",
          created_at: "2026-12-12T10:00:00Z",
          updated_at: "2026-12-12T10:00:00Z",
        };
        rules = [created, ...rules];
        return makeJsonResponse(created, 201);
      }
      if (url === "/api/preference-rules/distill" && method === "POST") {
        const distilled: PreferenceRuleDTO = {
          rule_id: "prf_3",
          scope_radar_id: null,
          source_id: null,
          kind: "boost",
          pattern: "fellowship",
          field_name: null,
          weight: 0.35,
          enabled: true,
          origin: "distilled",
          created_at: "2026-12-12T10:01:00Z",
          updated_at: "2026-12-12T10:01:00Z",
        };
        rules = [distilled, ...rules];
        return makeJsonResponse({
          created: [distilled],
          skipped_existing: 0,
          analyzed_feedback_count: 4,
          mode: "deterministic",
        });
      }
      if (url === "/api/preference-rules/prf_1" && method === "DELETE") {
        deleteBodies.push(String(init?.body ?? ""));
        rules = rules.filter((r) => r.rule_id !== "prf_1");
        return makeJsonResponse({ deleted: true, rule_id: "prf_1" });
      }
      if (url === "/api/telegram/status" && method === "GET") {
        return makeJsonResponse(telegramStatus);
      }
      if (url === "/api/telegram/settings" && method === "PUT") {
        const body = JSON.parse(String(init?.body ?? "{}")) as {
          enabled: boolean;
        };
        telegramStatus = { ...telegramStatus, enabled: body.enabled };
        return makeJsonResponse(telegramStatus);
      }
      if (url === "/api/telegram/test" && method === "POST") {
        return makeJsonResponse({
          ok: true,
          message_id: 99,
          sent_at: "2026-12-12T10:02:00Z",
        });
      }
      return makeJsonResponse({ detail: "Not found" }, 404);
    });

    render(
      <LocaleProvider initialLocale="en">
        <SettingsView
          radars={SAMPLE_RADARS}
          now={new Date("2026-12-12T10:05:00Z")}
        />
      </LocaleProvider>,
    );

    fireEvent.click(screen.getByRole("tab", { name: "Notifications" }));
    await waitFor(() => {
      expect(screen.getByText("newsletter")).toBeInTheDocument();
      expect(screen.getByText("*****3456")).toBeInTheDocument();
    });

    // Distill button creates distilled badge rule
    fireEvent.click(
      document.querySelector(
        '[data-action="distill-preferences"]',
      ) as HTMLButtonElement,
    );
    await waitFor(() => {
      expect(screen.getByText("fellowship")).toBeInTheDocument();
      expect(screen.getByText("Distilled")).toBeInTheDocument();
    });

    // Create rule
    fireEvent.change(screen.getByLabelText(/Match text/i), {
      target: { value: "webinar" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Add rule/i }));
    await waitFor(() => {
      expect(screen.getByText("webinar")).toBeInTheDocument();
    });

    // Enable Telegram & send test message
    fireEvent.click(
      document.querySelector(
        '[data-action="toggle-telegram"]',
      ) as HTMLButtonElement,
    );
    await waitFor(() => {
      expect(
        screen.getByText(/Telegram push alerts enabled/i),
      ).toBeInTheDocument();
    });
    fireEvent.click(
      document.querySelector(
        '[data-action="send-telegram-test"]',
      ) as HTMLButtonElement,
    );
    await waitFor(() => {
      expect(
        screen.getByText(/Test message sent to your Telegram chat/i),
      ).toBeInTheDocument();
    });

    // Two-step delete sends "{}"
    const delButtons = screen.getAllByRole("button", { name: /^Delete$/i });
    fireEvent.click(delButtons[delButtons.length - 1]!);
    fireEvent.click(screen.getByRole("button", { name: /Confirm delete/i }));
    await waitFor(() => {
      expect(deleteBodies).toEqual(["{}"]);
    });

    // Zero forbidden EN jargon (m5: no polling/webhook/analyst/digest)
    expect(document.body.textContent ?? "").not.toMatch(FORBIDDEN_EN_JARGON_RE);

    // Localized error helpers
    expect(formatPreferenceErrorMessage(409, "limit", "tr")).toContain("200");
    expect(formatTelegramErrorMessage(409, "not configured", "tr")).toContain(
      "TELEGRAM_BOT_TOKEN",
    );
    expect(formatTemplateErrorMessage(409, "exists", "en")).toContain(
      "already installed",
    );
  });
});
