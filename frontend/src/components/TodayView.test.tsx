import "@testing-library/jest-dom/vitest";

import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { RadarSummaryDTO, SourceSummaryDTO } from "../api/sourcesClient";
import { SummarySetting } from "./SummarySetting";
import { TodayView } from "./TodayView";

const NOW = new Date(2026, 11, 26, 12, 0);

const RADARS = [
  { radar_id: "rad_a", name: "Burslar", member_count: 1 },
  { radar_id: "rad_b", name: "Sınavlar", member_count: 1 },
] as unknown as readonly RadarSummaryDTO[];

const source = (id: string, name: string, radarId: string): SourceSummaryDTO =>
  ({
    source_id: id,
    name,
    radar_id: radarId,
    graduation_state: "scripted",
    health_state: "healthy",
    baseline_established: true,
    active_record_count: 3,
    last_run_status: "ok",
    last_run_at: "2026-12-26T07:00:00Z",
    schedule_enabled: false,
    schedule_interval_s: 3600,
  }) as unknown as SourceSummaryDTO;
const SOURCES = [source("s1", "TÜBİTAK", "rad_a"), source("s2", "ÖSYM", "rad_b")];

const item = (index: number, extra = {}) => ({
  record_key: `r${index}`,
  kind: "new",
  title: `Çağrı ${index}`,
  url: `https://example.org/${index}`,
  seen_at: "2026-12-26T07:00:00Z",
  published: `2026-12-${String(26 - index).padStart(2, "0")}`,
  reason: null,
  ...extra,
});

function answer(body: unknown, status = 200) {
  return vi.fn(async (_url: string, _init?: RequestInit) =>
    new Response(JSON.stringify(body), { status }),
  );
}

function show(props = {}) {
  return render(
    <TodayView
      sources={SOURCES}
      radars={RADARS}
      onSelectSource={vi.fn()}
      onSelectRadar={vi.fn()}
      now={NOW}
      {...props}
    />,
  );
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("TodayView", () => {
  it("lists today's findings under their group and opens the rest on request", async () => {
    const items = [0, 1, 2, 3, 4, 5].map((index) => item(index));
    items[0] = item(0, { reason: "Başvuru açıldı." });
    vi.stubGlobal(
      "fetch",
      answer({
        since: "x",
        sources: [
          { source_id: "s1", new_count: 0, changed_count: 0, items: [], latest: null },
          { source_id: "s2", new_count: 6, changed_count: 0, items, latest: null },
        ],
      }),
    );
    const onSelectSource = vi.fn();
    const onSelectRadar = vi.fn();
    const { container } = show({ onSelectSource, onSelectRadar });

    expect(await screen.findByRole("heading", { level: 1 })).toHaveTextContent("Bugün");
    await screen.findByText("Bugün 6 yenilik var");
    const sections = container.querySelectorAll<HTMLElement>("[data-today-group]");
    expect([...sections].map((node) => node.dataset["todayGroup"])).toEqual(["rad_b", "rad_a"]);
    expect(within(sections[0]!).getAllByRole("listitem")).toHaveLength(4);
    expect(screen.getByRole("link", { name: "Çağrı 0" })).toHaveAttribute(
      "href",
      "https://example.org/0",
    );
    expect(screen.getByText("Başvuru açıldı.")).toBeInTheDocument();
    expect(screen.getByText("26 Ara")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "2 tane daha göster" }));
    expect(within(sections[0]!).getAllByRole("listitem")).toHaveLength(6);

    fireEvent.click(within(sections[0]!).getAllByRole("button", { name: "ÖSYM" })[0]!);
    expect(onSelectSource).toHaveBeenCalledWith("s2");
    fireEvent.click(screen.getByRole("button", { name: "Sınavlar" }));
    expect(onSelectRadar).toHaveBeenCalledWith("rad_b");
  });

  it("shows the latest record of every source on a quiet day, newest first", async () => {
    vi.stubGlobal(
      "fetch",
      answer({
        since: "x",
        sources: [
          {
            source_id: "s1",
            new_count: 0,
            changed_count: 0,
            items: [],
            latest: { title: "GÖLGE çağrısı", url: null, published: "2026-12-19" },
          },
          {
            source_id: "s2",
            new_count: 0,
            changed_count: 0,
            items: [],
            latest: { title: "e-YDS sonuçları", url: null, published: "2026-12-24" },
          },
        ],
      }),
    );
    const onSelectSource = vi.fn();
    show({ onSelectSource });
    await screen.findByText("Bugün yeni bir şey yok");
    const rows = screen.getAllByRole("listitem");
    expect(rows.map((row) => row.textContent)).toEqual([
      "e-YDS sonuçlarıÖSYM24 Ara",
      "GÖLGE çağrısıTÜBİTAK19 Ara",
    ]);
    expect(screen.queryByText("Yenilik yok")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "TÜBİTAK" }));
    expect(onSelectSource).toHaveBeenCalledWith("s1");
  });

  it("never claims a quiet day when the findings could not be read, and retries", async () => {
    vi.stubGlobal("fetch", answer({ detail: "x" }, 500));
    show();
    await screen.findByRole("alert");
    expect(screen.queryByText("Bugün yeni bir şey yok")).toBeNull();

    vi.stubGlobal("fetch", answer({ since: "x", sources: [] }));
    fireEvent.click(screen.getByRole("button", { name: "Yeniden dene" }));
    await screen.findByText("Bugün yeni bir şey yok");
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("SummarySetting", () => {
  it("shows the stored choice and saves only that setting", async () => {
    const fetchMock = vi.fn(async (_url: string, init?: RequestInit) =>
      new Response(
        JSON.stringify({ ui_locale: "tr", summarize_changes: init?.method !== "PUT" }),
      ),
    );
    vi.stubGlobal("fetch", fetchMock);
    render(<SummarySetting />);
    const off = screen.getByRole("button", { name: "Kapalı" });
    await waitFor(() => expect(off).toBeEnabled());
    expect(screen.getByRole("button", { name: "Açık" })).toHaveAttribute("aria-pressed", "true");

    fireEvent.click(off);
    await waitFor(() => expect(off).toHaveAttribute("aria-pressed", "true"));
    const put = fetchMock.mock.calls.find(([, init]) => init?.method === "PUT");
    expect(JSON.parse(String(put?.[1]?.body))).toEqual({ summarize_changes: false });
  });
});
