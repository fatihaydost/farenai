import "@testing-library/jest-dom/vitest";
import { act, cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { RadarSummaryDTO, SourceSummaryDTO } from "../api/sourcesClient";
import { AppShell, type AppShellProps } from "./AppShell";

const source = (id: string, name: string, radar: string | null = null): SourceSummaryDTO =>
  ({
    source_id: id,
    name,
    seed_url: "https://ornek.edu.tr/",
    radar_id: radar,
    graduation_state: "scripted",
    health_state: "healthy",
    active_spec_version: 1,
    active_record_count: 3,
    baseline_established: true,
    last_run_at: "2026-12-27T10:00:00Z",
    last_run_status: "ok",
    schedule_enabled: false,
  }) as SourceSummaryDTO;

const radar = {
  radar_id: "rad_1",
  name: "Sınavlar",
  status: "active",
  enabled: true,
  member_count: 1,
  unread_alert_count: 0,
} as RadarSummaryDTO;

function show(props: Partial<AppShellProps> = {}) {
  const calls = {
    onSelectSource: vi.fn(),
    onOpenSources: vi.fn(),
    onOpenToday: vi.fn(),
    onOpenAlerts: vi.fn(),
    onOpenActions: vi.fn(),
    onOpenSettings: vi.fn(),
    onStartCreate: vi.fn(),
    onBack: vi.fn(),
  };
  const view = render(
    <AppShell
      sources={[source("s1", "ÖSYM duyuruları", "rad_1"), source("s2", "Burs panosu")]}
      radars={[radar]}
      selectedSourceId="s2"
      sseStatus="connected"
      activeView="today"
      {...calls}
      {...props}
    >
      <p>Sayfa</p>
    </AppShell>,
  );
  const bar = view.container.querySelector<HTMLElement>(".mbar")!;
  const tabs = screen.getByRole("navigation", { name: "Bölümler" });
  return { ...calls, bar, tabs };
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("phone navigation", () => {
  it("keeps four places at the bottom and marks the one a source belongs to", () => {
    const { tabs, onOpenSources } = show({ activeView: "source", unreadAlertCount: 7 });
    expect(within(tabs).getAllByRole("button")).toHaveLength(4);
    const sources = within(tabs).getByRole("button", { name: "Kaynaklar" });
    expect(sources).toHaveAttribute("aria-current", "page");
    fireEvent.click(sources);
    expect(onOpenSources).toHaveBeenCalledTimes(1);
    expect(within(tabs).getByRole("button", { name: "Uyarılar, 7 okunmamış" })).toBeInTheDocument();
  });

  it("scrolls up instead of leaving when the open tab is pressed again", () => {
    const scroll = vi.spyOn(window, "scrollTo").mockImplementation(() => undefined);
    const { tabs, onOpenAlerts } = show({ activeView: "alerts" });
    fireEvent.click(within(tabs).getByRole("button", { name: "Uyarılar" }));
    expect(onOpenAlerts).not.toHaveBeenCalled();
    expect(scroll).toHaveBeenCalled();
    scroll.mockRestore();
  });

  it("leads back from a page below a tab and opens the menu elsewhere", () => {
    const { bar, onBack } = show({ activeView: "source" });
    fireEvent.click(within(bar).getByRole("button", { name: "Geri" }));
    expect(onBack).toHaveBeenCalledTimes(1);
    expect(within(bar).queryByRole("button", { name: "Menü" })).toBeNull();
  });

  it("names the page in the bar once its own title has scrolled away", () => {
    const { bar } = show({ activeView: "source" });
    expect(within(bar).queryByText("Burs panosu")).toBeNull();
    act(() => {
      vi.stubGlobal("scrollY", 400);
      window.dispatchEvent(new Event("scroll"));
    });
    expect(within(bar).getByText("Burs panosu")).toBeInTheDocument();
  });

  it("folds a group in the menu, opens a source from it and then goes away", () => {
    const { bar, onSelectSource } = show();
    fireEvent.click(within(bar).getByRole("button", { name: "Menü" }));
    const menu = screen.getByRole("dialog", { name: "Menü" });
    const toggle = within(menu).getByRole("button", { name: "Sınavlar grubunun kaynakları" });
    fireEvent.click(toggle);
    expect(within(menu).queryByRole("button", { name: /ÖSYM/ })).toBeNull();
    fireEvent.click(toggle);
    fireEvent.click(within(menu).getByRole("button", { name: /ÖSYM/ }));
    expect(onSelectSource).toHaveBeenCalledWith("s1");
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("starts in the search field from the search button and finds without Turkish letters", () => {
    const { bar, onStartCreate } = show();
    fireEvent.click(within(bar).getByRole("button", { name: "Kaynak ara" }));
    const menu = screen.getByRole("dialog", { name: "Menü" });
    const field = within(menu).getByRole("searchbox", { name: "Kaynak ara" });
    expect(field).toHaveFocus();
    fireEvent.change(field, { target: { value: "osym" } });
    const found = within(menu).getByRole("navigation", { name: "Bulunan kaynaklar" });
    expect(within(found).getAllByRole("button")).toHaveLength(1);
    fireEvent.click(within(menu).getByRole("button", { name: "Kaynak ekle" }));
    expect(onStartCreate).toHaveBeenCalledTimes(1);
  });

  it("closes with Escape and with the phone's Back where the browser can tell", () => {
    const watchers: { onclose: (() => void) | null; destroy: () => void }[] = [];
    vi.stubGlobal(
      "CloseWatcher",
      class {
        onclose: (() => void) | null = null;
        destroy = vi.fn();
        constructor() {
          watchers.push(this);
        }
      },
    );
    const { bar } = show();
    const open = () => fireEvent.click(within(bar).getByRole("button", { name: "Menü" }));
    open();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("dialog")).toBeNull();
    open();
    act(() => watchers.at(-1)?.onclose?.());
    expect(screen.queryByRole("dialog")).toBeNull();
  });
});
