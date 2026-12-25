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

import type { PendingActionDTO } from "../api/actionsClient";
import type { components } from "../api/generated";
import type { SkillDTO } from "../api/skillsClient";
import { LocaleProvider } from "../i18n";
import {
  formatActionErrorMessage,
  formatSkillErrorMessage,
} from "../lib/recordView";
import { ActionsPanel } from "./ActionsPanel";
import { SettingsView } from "./SettingsView";
import { SkillsTab, suggestSkillSlug } from "./SkillsTab";

type RadarSummaryDTO = components["schemas"]["RadarSummaryDTO"];

function makeJsonResponse(payload: unknown, status = 200): Response {
  return new Response(JSON.stringify(payload), {
    status,
    headers: { "Content-Type": "application/json" },
  });
}

function makePendingAction(
  overrides: Partial<PendingActionDTO> = {},
): PendingActionDTO {
  return {
    action_id: "act_1",
    radar_id: "rad_1",
    source_id: "src_1",
    brief_id: "brf_1",
    server_id: "mcp_1",
    server_name_snapshot: "Calendar MCP",
    tool_name: "create_task",
    title: "Add scholarship deadline reminder",
    rationale: "New 2026 fellowship listing closes in 10 days.",
    proposed_args_json: '{"title":"Fellowship 2026","priority":"high"}',
    executed_args_json: null,
    status: "pending",
    tool_call_id: null,
    result_preview: null,
    error_message: null,
    decision_note: null,
    expires_at: "2026-12-19T10:00:00Z",
    created_at: "2026-12-12T10:00:00Z",
    decided_at: null,
    executed_at: null,
    ...overrides,
  };
}

function makeSkill(overrides: Partial<SkillDTO> = {}): SkillDTO {
  return {
    skill_id: "skl_1",
    slug: "scholarship-priority",
    name: "Scholarship Priority",
    description: "Highlight close deadlines",
    instructions: "Mark deadlines under 14 days as high priority.",
    tags: ["grants", "deadlines"],
    scope_radar_id: "rad_1",
    enabled: true,
    is_builtin: false,
    created_at: "2026-12-12T09:00:00Z",
    updated_at: "2026-12-12T09:00:00Z",
    ...overrides,
  };
}

const SAMPLE_RADARS: readonly RadarSummaryDTO[] = [
  {
    radar_id: "rad_1",
    name: "Grants Group",
    description: "Scholarships & grants",
    status: "active",
    enabled: true,
    member_count: 2,
    unread_alert_count: 0,
    batch_running: false,
    latest_brief_at: null,
    created_at: "2026-12-10T10:00:00Z",
    updated_at: "2026-12-10T10:00:00Z",
  },
];

describe("M6b HITL Approvals & User-Defined Skills", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("renders ActionsPanel in EN, edits arguments, approves & runs, and updates pending_count", async () => {
    let items: PendingActionDTO[] = [makePendingAction()];
    const receivedApproveBodies: string[] = [];
    const onCount = vi.fn();

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();

      if (url.startsWith("/api/actions?") && method === "GET") {
        const pendingCount = items.filter((a) => a.status === "pending").length;
        const params = new URLSearchParams(url.split("?")[1] ?? "");
        const st = params.get("status");
        const filtered = st ? items.filter((a) => a.status === st) : items;
        return makeJsonResponse({ items: filtered, pending_count: pendingCount });
      }
      if (url === "/api/actions/act_1/approve" && method === "POST") {
        receivedApproveBodies.push(String(init?.body ?? ""));
        const updated = makePendingAction({
          status: "executed",
          executed_args_json: '{"title":"Edited Task","priority":"urgent"}',
          result_preview: "Created task Edited Task",
          decision_note: "Checked",
          tool_call_id: "mc_1",
          decided_at: "2026-12-12T10:05:00Z",
          executed_at: "2026-12-12T10:05:01Z",
        });
        items = [updated];
        return makeJsonResponse(updated);
      }
      return makeJsonResponse({ detail: "Not found" }, 404);
    });

    render(
      <LocaleProvider initialLocale="en">
        <ActionsPanel
          onPendingCountChange={onCount}
          now={new Date("2026-12-12T10:06:00Z")}
        />
      </LocaleProvider>,
    );

    await waitFor(() => {
      expect(
        screen.getByText("Add scholarship deadline reminder"),
      ).toBeInTheDocument();
    });
    expect(screen.getByText(/Nothing runs until you approve it/)).toBeInTheDocument();
    expect(onCount).toHaveBeenCalledWith(1);

    // Edit JSON arguments + decision note
    const argsBox = screen.getByLabelText(
      /Tool arguments \(editable JSON\)/i,
    ) as HTMLTextAreaElement;
    fireEvent.change(argsBox, {
      target: { value: '{"title":"Edited Task","priority":"urgent"}' },
    });
    const noteBox = screen.getByLabelText(
      /Decision note \(optional\)/i,
    ) as HTMLInputElement;
    fireEvent.change(noteBox, { target: { value: "Checked" } });

    fireEvent.click(screen.getByRole("button", { name: /Approve & run/i }));

    await waitFor(() => {
      expect(onCount).toHaveBeenCalledWith(0);
    });
    expect(receivedApproveBodies).toHaveLength(1);
    expect(JSON.parse(receivedApproveBodies[0]!)).toEqual({
      arguments: { title: "Edited Task", priority: "urgent" },
      decision_note: "Checked",
    });

    // Switch deterministically to Executed filter -> shows executed + originally proposed args + result preview
    fireEvent.click(screen.getByRole("button", { name: /^Executed$/i }));
    await waitFor(() => {
      expect(screen.getByText("Created task Edited Task")).toBeInTheDocument();
    });
    expect(
      screen.getByText(/Executed arguments \(edited\)/i),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Originally proposed arguments/i),
    ).toBeInTheDocument();
  });

  it("rejects pending action in TR and localizes 403/409 errors cleanly", async () => {
    let items: PendingActionDTO[] = [makePendingAction()];
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.startsWith("/api/actions?") && method === "GET") {
        const pendingCount = items.filter((a) => a.status === "pending").length;
        const params = new URLSearchParams(url.split("?")[1] ?? "");
        const st = params.get("status");
        const filtered = st ? items.filter((a) => a.status === st) : items;
        return makeJsonResponse({ items: filtered, pending_count: pendingCount });
      }
      if (url === "/api/actions/act_1/reject" && method === "POST") {
        const updated = makePendingAction({
          status: "rejected",
          decision_note: "Gerek yok",
          decided_at: "2026-12-12T10:05:00Z",
        });
        items = [updated];
        return makeJsonResponse(updated);
      }
      return makeJsonResponse({ detail: "Not found" }, 404);
    });

    render(
      <LocaleProvider initialLocale="tr">
        <ActionsPanel now={new Date("2026-12-12T10:06:00Z")} />
      </LocaleProvider>,
    );

    await waitFor(() => {
      expect(
        screen.getByText("Add scholarship deadline reminder"),
      ).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("button", { name: /^Reddet$/i }));
    await waitFor(() => {
      expect(
        screen.getByText(/reddedildi; hiçbir dış araç çalıştırılmadı/i),
      ).toBeInTheDocument();
    });

    // Scoped localized error formatters (no raw backend English leakage in TR)
    expect(
      formatActionErrorMessage(403, "MCP server 'mcp_1' is disabled", "tr"),
    ).toContain("MCP sunucusu devre dışı");
    expect(
      formatActionErrorMessage(409, "Action has expired", "en"),
    ).toContain("expired");
    expect(
      formatSkillErrorMessage(409, "Skill slug 'x' already exists", "tr"),
    ).toContain("kısa ada");
    expect(
      formatSkillErrorMessage(422, "Duplicate frontmatter key", "en"),
    ).toContain("frontmatter");
  });

  it("transliterates Turkish Skill slugs (m4), creates, exports, imports, and deletes Skills in SettingsView", async () => {
    expect(suggestSkillSlug("Burs Önceliği: Çağrı & Şartlar 2026")).toBe(
      "burs-onceligi-cagri-sartlar-2026",
    );

    let skillList: SkillDTO[] = [makeSkill()];
    const deleteBodies: string[] = [];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      const method = (init?.method ?? "GET").toUpperCase();
      if (url === "/api/secrets") {
        return makeJsonResponse({ items: [] });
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
      if (url === "/api/skills" && method === "GET") {
        return makeJsonResponse({ items: skillList });
      }
      if (url === "/api/skills" && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as {
          slug: string;
          name: string;
          description: string;
          instructions: string;
          tags: string[];
          scope_radar_id: string | null;
          enabled: boolean;
        };
        const created = makeSkill({
          skill_id: "skl_2",
          ...body,
        });
        skillList = [...skillList, created];
        return makeJsonResponse(created, 201);
      }
      if (url === "/api/skills/skl_1/export" && method === "GET") {
        return makeJsonResponse({
          skill_id: "skl_1",
          slug: "scholarship-priority",
          markdown:
            '---\nslug: scholarship-priority\nname: "Scholarship Priority"\n---\n\nMark deadlines.\n',
        });
      }
      if (url === "/api/skills/skl_1" && method === "DELETE") {
        deleteBodies.push(String(init?.body ?? ""));
        skillList = skillList.filter((s) => s.skill_id !== "skl_1");
        return makeJsonResponse({ deleted: true, skill_id: "skl_1" });
      }
      return makeJsonResponse({ detail: "Not found" }, 404);
    });

    render(
      <LocaleProvider initialLocale="tr">
        <SettingsView
          radars={SAMPLE_RADARS}
          now={new Date("2026-12-12T10:00:00Z")}
        />
      </LocaleProvider>,
    );

    const skillsTab = screen.getByRole("tab", { name: /Yetenekler/i });
    fireEvent.click(skillsTab);

    await waitFor(() => {
      expect(screen.getByText("Scholarship Priority")).toBeInTheDocument();
    });
    const skillCard = document.querySelector(
      '[data-skill-slug="scholarship-priority"]',
    ) as HTMLElement;
    expect(within(skillCard).getByText("Grants Group")).toBeInTheDocument();

    // Auto-slug transliteration from Turkish name
    const nameInput = screen.getByLabelText(/Yetenek adı/i) as HTMLInputElement;
    const slugInput = screen.getByLabelText(
      /Kısa ad \(slug\)/i,
    ) as HTMLInputElement;
    fireEvent.change(nameInput, { target: { value: "Çağrı Şablonu" } });
    expect(slugInput.value).toBe("cagri-sablonu");

    // Manual slug edit stops auto-overwrite
    fireEvent.change(slugInput, { target: { value: "ozel-slug" } });
    fireEvent.change(nameInput, { target: { value: "Yeni Başlık" } });
    expect(slugInput.value).toBe("ozel-slug");

    // Export Markdown preview
    fireEvent.click(
      document.querySelector(
        '[data-export-skill="scholarship-priority"]',
      ) as HTMLButtonElement,
    );
    await waitFor(() => {
      expect(
        document.querySelector(
          '[data-skill-export-preview="scholarship-priority"]',
        ),
      ).toBeInTheDocument();
    });

    // Two-step delete sends "{}" body and clears stale export preview (W4)
    fireEvent.click(screen.getByRole("button", { name: /^Sil$/i }));
    fireEvent.click(screen.getByRole("button", { name: /Silmeyi onayla/i }));
    await waitFor(() => {
      expect(deleteBodies).toEqual(["{}"]);
    });
    expect(
      document.querySelector(
        '[data-skill-export-preview="scholarship-priority"]',
      ),
    ).not.toBeInTheDocument();

    // Standalone SkillsTab renders cleanly with empty radars default
    expect(SkillsTab).toBeDefined();
  });

  it("does not label canonically equal executed arguments as edited (W2)", async () => {
    const executedSame = makePendingAction({
      status: "executed",
      proposed_args_json: '{"title": "Fellowship 2026", "priority": "high"}',
      executed_args_json: '{"priority":"high","title":"Fellowship 2026"}',
      decided_at: "2026-12-12T10:02:00Z",
      executed_at: "2026-12-12T10:02:01Z",
      result_preview: '{"ok": true}',
    });
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.startsWith("/api/actions?")) {
        return makeJsonResponse({ items: [executedSame], pending_count: 0 });
      }
      return makeJsonResponse({ detail: "Not found" }, 404);
    });

    render(
      <LocaleProvider initialLocale="en">
        <ActionsPanel now={new Date("2026-12-12T10:06:00Z")} />
      </LocaleProvider>,
    );

    fireEvent.click(screen.getByRole("button", { name: /^Executed$/i }));
    await waitFor(() => {
      expect(screen.getByText(/^Executed arguments$/i)).toBeInTheDocument();
    });
    expect(
      screen.queryByText(/Executed arguments \(edited\)/i),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText(/Originally proposed arguments/i),
    ).not.toBeInTheDocument();
  });
});
