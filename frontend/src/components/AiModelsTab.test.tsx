import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { LocaleProvider } from "../i18n";
import { AiModelsTab } from "./AiModelsTab";

const ROUTER = "https://openrouter.example/v1";
const target = (model: string, extra = {}) => ({
  target_name: "x",
  priority: 1,
  provider: "openrouter",
  model,
  base_url: ROUTER,
  extra_body: { reasoning: { enabled: false } },
  supports_structured_output: true,
  response_format_mode: "json_object",
  timeout_s: 30,
  max_tokens: 4096,
  enabled: true,
  ...extra,
});
const model = (id: string, name: string, isFree: boolean) => ({
  model: id,
  name,
  context_length: 1_000_000,
  is_free: isFree,
  prompt_usd_per_m: isFree ? 0 : 0.05,
  completion_usd_per_m: isFree ? 0 : 0.24,
  extra_body: { reasoning: { effort: "low" } },
  response_format_mode: "json_object",
  timeout_s: 60,
  max_tokens: 8192,
});

interface Call {
  readonly method: string;
  readonly url: string;
  readonly body: Record<string, unknown>;
}

function setup(checkAnswer: object = { ok: true, model_count: 3, free_count: 2 }) {
  const calls: Call[] = [];
  let freeOnly = true;
  let items: object[] = [
    { provider_id: "openrouter", preset: "openrouter", name: "OpenRouter", base_url: ROUTER, key_source: "file", used_by_roles: [] },
  ];
  const presets = [
    { preset: "openrouter", default_base_url: ROUTER, key_url: null },
    { preset: "local", default_base_url: "http://127.0.0.1:11434/v1", key_url: null },
  ];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string, init?: RequestInit) => {
      const method = init?.method ?? "GET";
      const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
      if (method !== "GET") {
        calls.push({ method, url, body });
      }
      const reply = (data: unknown, status = 200) => new Response(JSON.stringify(data), { status });
      const list = () => ({ items, presets, free_only: freeOnly });
      if (url === "/api/providers/check") {
        return reply({ latency_ms: 10, reason: null, detail: null, model_count: 0, free_count: 0, ...checkAnswer });
      }
      if (url === "/api/providers" && method === "POST") {
        const added = { provider_id: "p2", preset: body["preset"], name: "Ollama", base_url: "http://127.0.0.1:11434/v1", key_source: "none", used_by_roles: [] };
        items = [...items, added];
        return reply({ provider: added, restart_required: false }, 201);
      }
      if (url === "/api/providers") {
        return reply(list());
      }
      if (url.endsWith("/models")) {
        return reply({ provider_id: "x", models: url.includes("p2") ? [] : [model("a/super:free", "Süper", true), model("b/fast:free", "Hızlı", true), model("c/paid", "Ücretli Zeka", false)] });
      }
      if (url === "/api/model-policy") {
        freeOnly = body["free_only"] as boolean;
        return reply(list());
      }
      if (url === "/api/model-configs") {
        return reply({
          paid_models_allowed: false,
          llm_configured: true,
          roles: ["explorer", "canary", "repairer", "analyst"].map((role) => ({
            role,
            source: "default",
            targets: role === "canary" ? [target("b/fast:free"), target("a/super:free")] : [target("a/super:free"), target("b/fast:free")],
          })),
        });
      }
      if (url.startsWith("/api/model-configs/")) {
        return reply({ role: url.split("/").at(-1), source: "database", targets: body["targets"], reloaded: true });
      }
      return reply({ ui_locale: "tr", summarize_changes: true });
    }),
  );
  render(
    <LocaleProvider initialLocale="tr">
      <AiModelsTab />
    </LocaleProvider>,
  );
  return calls;
}

const row = (role: string): HTMLElement =>
  document.querySelector<HTMLElement>(`[data-role="${role}"]`)!;
const button = (role: string): HTMLElement => row(role).querySelector<HTMLElement>(".picker-button")!;

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("AiModelsTab", () => {
  it("picks a model from a searchable list and keeps the role's backup", async () => {
    const calls = setup();
    await waitFor(() => expect(button("explorer")).toHaveTextContent("Otomatik · Süper"));
    fireEvent.click(button("explorer"));
    const search = within(row("explorer")).getByRole("combobox");
    fireEvent.change(search, { target: { value: "hız" } });
    expect(within(row("explorer")).getAllByRole("option")).toHaveLength(1);
    fireEvent.keyDown(search, { key: "Enter" });

    await waitFor(() => expect(button("explorer")).toHaveTextContent(/^Hızlı$/));
    const targets = calls[0]?.body["targets"] as Array<Record<string, unknown>>;
    expect(calls[0]?.url).toBe("/api/model-configs/explorer");
    expect(targets.map((t) => [t["model"], t["priority"]])).toEqual([["b/fast:free", 1], ["a/super:free", 2]]);
    // The list knows how to call the new model; the backup keeps its own settings.
    expect(targets.map((t) => t["extra_body"])).toEqual([{ reasoning: { effort: "low" } }, { reasoning: { enabled: false } }]);
    expect(row("canary")).toHaveTextContent("Keşifle aynı model");
    expect(button("explorer")).toHaveFocus();
  });

  it("keeps paid models out of reach until the switch is turned off", async () => {
    const calls = setup();
    await waitFor(() => expect(button("analyst")).toHaveTextContent("Süper"));
    fireEvent.click(button("analyst"));
    const paid = within(row("analyst")).getByRole("option", { name: /Ücretli Zeka/ });
    expect(paid).toHaveAttribute("aria-disabled", "true");
    expect(paid).toHaveTextContent("$0,05 / $0,24");
    fireEvent.click(paid);
    expect(calls).toHaveLength(0);
    fireEvent.keyDown(within(row("analyst")).getByRole("combobox"), { key: "Escape" });

    fireEvent.click(screen.getByRole("switch", { name: "Yalnız ücretsiz modeller" }));
    await waitFor(() => expect(screen.getByRole("switch")).toHaveAttribute("aria-checked", "false"));
    fireEvent.click(button("analyst"));
    fireEvent.click(within(row("analyst")).getByRole("option", { name: /Ücretli Zeka/ }));
    await waitFor(() => expect(button("analyst")).toHaveTextContent("Ücretli Zeka"));
  });

  it("sets one backup for all four jobs", async () => {
    const calls = setup();
    await waitFor(() => expect(button("backup")).toHaveTextContent("Otomatik"));
    fireEvent.click(button("backup"));
    fireEvent.click(within(row("backup")).getByRole("option", { name: /Hızlı/ }));
    await waitFor(() => expect(button("backup")).toHaveTextContent("Hızlı"));
    const chains = calls.map((c) => (c.body["targets"] as Array<{ model: string }>).map((t) => t.model));
    expect(chains).toEqual([
      ["a/super:free", "b/fast:free"],
      ["b/fast:free"],
      ["a/super:free", "b/fast:free"],
      ["a/super:free", "b/fast:free"],
    ]);
  });

  it("checks a provider before it saves it", async () => {
    const calls = setup();
    fireEvent.click(await screen.findByRole("button", { name: "Sağlayıcı ekle" }));
    const dialog = screen.getByRole("dialog", { name: "Sağlayıcı ekle" });
    fireEvent.click(within(dialog).getByRole("radio", { name: /Ollama/ }));
    expect(within(dialog).queryByLabelText("API anahtarı")).toBeNull();
    fireEvent.click(within(dialog).getByRole("button", { name: "Sına ve kaydet" }));
    await screen.findByText("Ollama bağlandı.");
    expect(calls.map((c) => c.url)).toEqual(["/api/providers/check", "/api/providers"]);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("does not save a refused key, but lets an unreachable server be saved", async () => {
    const calls = setup({ ok: false, reason: "key" });
    fireEvent.click(await screen.findByRole("button", { name: "OpenRouter: düzenle" }));
    fireEvent.change(screen.getByLabelText("API anahtarı"), { target: { value: "wrong" } });
    fireEvent.click(screen.getByRole("button", { name: "Sına ve kaydet" }));
    await screen.findByText(/Anahtar kabul edilmedi/);
    expect(calls.map((c) => c.url)).toEqual(["/api/providers/check"]);
    expect(screen.getByRole("button", { name: "Sına ve kaydet" })).toBeEnabled();

    cleanup();
    const later = setup({ ok: false, reason: "address" });
    fireEvent.click(await screen.findByRole("button", { name: "Sağlayıcı ekle" }));
    fireEvent.click(screen.getByRole("radio", { name: /Ollama/ }));
    fireEvent.click(screen.getByRole("button", { name: "Sına ve kaydet" }));
    fireEvent.click(await screen.findByRole("button", { name: "Yine de kaydet" }));
    await screen.findByText("Ollama bağlandı.");
    expect(later.map((c) => c.url)).toEqual(["/api/providers/check", "/api/providers"]);
  });
});
