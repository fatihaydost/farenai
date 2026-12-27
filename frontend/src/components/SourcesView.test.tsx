import "@testing-library/jest-dom/vitest";
import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";

import type { RadarSummaryDTO, SourceSummaryDTO } from "../api/sourcesClient";
import { SourcesView } from "./SourcesView";

vi.mock("../hooks/useToday", () => ({
  useToday: () => ({
    findings: [{ source_id: "s1", new_count: 2, changed_count: 1, items: [], latest: null }],
    failed: false,
    retry: () => undefined,
  }),
}));

afterEach(cleanup);

const make = (over: Partial<SourceSummaryDTO>): SourceSummaryDTO =>
  ({
    seed_url: "https://ornek.edu.tr/",
    radar_id: null,
    graduation_state: "scripted",
    health_state: "healthy",
    active_spec_version: 1,
    active_record_count: 18,
    baseline_established: true,
    last_run_at: "2026-12-27T10:00:00Z",
    last_run_status: "ok",
    schedule_enabled: false,
    ...over,
  }) as SourceSummaryDTO;

it("tells the state, the news and the last check of every source, by group", () => {
  const onSelectSource = vi.fn();
  const onSelectRadar = vi.fn();
  const onStartCreate = vi.fn();
  render(
    <SourcesView
      sources={[
        make({ source_id: "s1", name: "TÜBİTAK", radar_id: "r1" }),
        make({ source_id: "s2", name: "Bozuk", health_state: "needs_attention" }),
        make({ source_id: "s3", name: "Yeni", last_run_at: null }),
      ]}
      radars={[{ radar_id: "r1", name: "Burslar" } as RadarSummaryDTO]}
      onSelectSource={onSelectSource}
      onSelectRadar={onSelectRadar}
      onStartCreate={onStartCreate}
      onCreateRadar={vi.fn()}
      now={new Date("2026-12-27T12:00:00Z")}
    />,
  );
  const group = screen.getByRole("region", { name: "Burslar" });
  expect(within(group).getByRole("button", { name: /TÜBİTAK/ })).toHaveTextContent(
    "3 yenilik · 18 kayıt",
  );
  const loose = screen.getByRole("region", { name: "Grupsuz" });
  const broken = within(loose).getByRole("button", { name: /Bozuk/ });
  expect(broken).toHaveTextContent("İlgilenmeniz gerekiyor");
  expect(broken).not.toHaveTextContent("kayıt");
  expect(within(loose).getByRole("button", { name: /Yeni/ }).querySelector("time")).toBeNull();

  fireEvent.click(broken);
  expect(onSelectSource).toHaveBeenCalledWith("s2");
  fireEvent.click(within(group).getByRole("button", { name: "Burslar" }));
  expect(onSelectRadar).toHaveBeenCalledWith("r1");
  fireEvent.click(screen.getByRole("button", { name: "Kaynak ekle" }));
  expect(onStartCreate).toHaveBeenCalledTimes(1);
});
