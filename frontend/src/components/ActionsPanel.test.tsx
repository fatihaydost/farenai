import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import { LocaleProvider } from "../i18n";
import { formatXRayErrorMessage } from "../lib/recordView";
import { ActionsPanel } from "./ActionsPanel";

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { "Content-Type": "application/json" },
  });

it("keeps the reason on screen when an approval is refused", async () => {
  const action = {
    action_id: "act_1",
    server_id: "mcp_1",
    server_name: "DeepWiki",
    tool_name: "read_wiki_structure",
    title: "Wiki yapısını oku",
    rationale: "Deneme",
    status: "pending",
    proposed_args_json: '{"repoName": ""}',
    created_at: "2026-12-27T10:00:00Z",
    expires_at: "2027-01-03T10:00:00Z",
  };
  vi.spyOn(globalThis, "fetch").mockImplementation(async (_url, init) =>
    init?.method === "POST"
      ? json({ detail: "missing_arguments: repoName" }, 422)
      : json({ items: [action], pending_count: 1, next_cursor: null }),
  );
  render(
    <LocaleProvider initialLocale="tr">
      <ActionsPanel />
    </LocaleProvider>,
  );
  fireEvent.click(await screen.findByRole("button", { name: "Onayla ve çalıştır" }));
  expect(await screen.findByText(/şu bilgiler olmadan çalışmaz: repoName/)).toBeInTheDocument();
  await waitFor(() => expect(fetch).toHaveBeenCalledTimes(3));
  expect(screen.getByText(/repoName\. Parametrelere/)).toBeInTheDocument();
});

it("does not blame the sandbox for an error in the code", () => {
  const detail =
    "Manual spec dry-run failed: Sandbox dry-run failed with status='extractor_error' (exit_code=1)";
  expect(formatXRayErrorMessage(422, detail, "tr")).toMatch(/^Kod çalışırken hata verdi/);
});

it("asks for values by name and opens a single request by itself", async () => {
  const sent: unknown[] = [];
  const action = {
    action_id: "act_2",
    tool_name: "read",
    title: "Tek istek",
    status: "pending",
    proposed_args_json: '{"repoName": ""}',
    created_at: "2026-12-27T10:00:00Z",
    expires_at: "2027-01-03T10:00:00Z",
  };
  vi.spyOn(globalThis, "fetch").mockImplementation(async (_url, init) => {
    if (init?.method === "POST") {
      sent.push(JSON.parse(String(init.body)));
      return json({ ...action, status: "executed" });
    }
    return json({ items: [action], pending_count: 1, next_cursor: null });
  });
  render(
    <LocaleProvider initialLocale="tr">
      <ActionsPanel />
    </LocaleProvider>,
  );
  fireEvent.change(await screen.findByLabelText("repoName"), {
    target: { value: "python/cpython" },
  });
  fireEvent.click(screen.getByRole("button", { name: "Onayla ve çalıştır" }));
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0]).toMatchObject({ arguments: { repoName: "python/cpython" } });
});
