import "@testing-library/jest-dom/vitest";

import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { components } from "../api/generated";
import type { ConnectionStatus } from "../api/sseClient";
import { AppShell } from "./AppShell";
import {
  AlertOctagonIcon,
  AlertTriangleIcon,
  ArrowRightIcon,
  CheckCircleIcon,
  ChevronDownIcon,
  ClockIcon,
  CompassIcon,
  ExternalLinkIcon,
  FlagIcon,
  InboxIcon,
  LayersIcon,
  MinusCircleIcon,
  PlusIcon,
  RefreshIcon,
  SearchIcon,
  ShieldCheckIcon,
  WifiOffIcon,
} from "./Icons";

type SourceSummaryDTO = components["schemas"]["SourceSummaryDTO"];
type RadarSummaryDTO = components["schemas"]["RadarSummaryDTO"];

function makeRadar(overrides: Partial<RadarSummaryDTO> = {}): RadarSummaryDTO {
  return {
    radar_id: "rad_burs",
    name: "Burs Radarı",
    description: "Lisansüstü burs duyuruları",
    status: "active",
    enabled: true,
    batch_running: false,
    member_count: 2,
    unread_alert_count: 0,
    latest_brief_at: "2026-12-10T09:42:00Z",
    latest_brief_headline: "Yeni burs açıldı",
    created_at: "2026-12-01T08:00:00Z",
    updated_at: "2026-12-10T09:42:00Z",
    ...overrides,
  };
}

function makeSource(overrides: Partial<SourceSummaryDTO> = {}): SourceSummaryDTO {
  return {
    source_id: "src_burs",
    name: "Burs duyuruları",
    seed_url: "http://127.0.0.1:8765/announcements",
    active_spec_version: 1,
    extractor_kind: "builtin",
    graduation_state: "scripted",
    health_state: "healthy",
    is_stale: false,
    baseline_established: true,
    consecutive_suspect_runs: 0,
    active_record_count: 6,
    probation_verified_runs: 0,
    probation_required_runs: 2,
    latest_explore_state: null,
    last_run_at: "2026-12-10T09:42:00Z",
    last_healthy_at: "2026-12-10T09:42:00Z",
    last_run_status: "ok",
    radar_id: null,
    schedule_enabled: false,
    schedule_interval_s: 3600,
    notify_on_gone: false,
    next_run_at: null,
    consecutive_fetch_errors: 0,
    ...overrides,
  };
}

const MULTI_SOURCES: readonly SourceSummaryDTO[] = [
  makeSource({
    source_id: "src_burs",
    name: "Burs duyuruları",
    health_state: "healthy",
    active_record_count: 6,
    baseline_established: true,
    last_run_at: "2026-12-10T09:42:00Z",
    last_run_status: "ok",
  }),
  makeSource({
    source_id: "src_proje",
    name: "Proje çağrıları",
    health_state: "suspect",
    is_stale: true,
    consecutive_suspect_runs: 1,
    active_record_count: 4,
    baseline_established: true,
    last_run_at: "2026-12-10T09:30:00Z",
    last_run_status: "quarantined",
  }),
  makeSource({
    source_id: "src_drift",
    name: "Kongre takvimi",
    health_state: "needs_attention",
    is_stale: true,
    consecutive_suspect_runs: 3,
    active_record_count: 12,
    baseline_established: true,
    last_run_at: "2026-12-10T09:20:00Z",
    last_run_status: "needs_attention",
  }),
  makeSource({
    source_id: "src_fetch_err",
    name: "Araştırma fonları",
    health_state: "healthy",
    is_stale: false,
    active_record_count: 4,
    baseline_established: true,
    last_run_at: "2026-12-10T09:15:00Z",
    last_run_status: "fetch_error",
  }),
  makeSource({
    source_id: "src_idle",
    name: "Bölüm ilanları",
    health_state: "healthy",
    is_stale: false,
    active_record_count: 0,
    baseline_established: false,
    last_run_at: null,
    last_healthy_at: null,
    last_run_status: null,
  }),
];

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("Icons", () => {
  const ALL_ICONS = [
    ["CheckCircleIcon", CheckCircleIcon],
    ["AlertTriangleIcon", AlertTriangleIcon],
    ["AlertOctagonIcon", AlertOctagonIcon],
    ["ClockIcon", ClockIcon],
    ["RefreshIcon", RefreshIcon],
    ["SearchIcon", SearchIcon],
    ["ExternalLinkIcon", ExternalLinkIcon],
    ["ChevronDownIcon", ChevronDownIcon],
    ["ArrowRightIcon", ArrowRightIcon],
    ["MinusCircleIcon", MinusCircleIcon],
    ["LayersIcon", LayersIcon],
    ["FlagIcon", FlagIcon],
    ["InboxIcon", InboxIcon],
    ["WifiOffIcon", WifiOffIcon],
  ] as const;

  it("renders all 14 crisp 16x16 inline SVG icons with semantic stroke defaults and aria-hidden", () => {
    for (const [name, IconComponent] of ALL_ICONS) {
      const { container, unmount } = render(<IconComponent />);
      const svg = container.querySelector("svg");
      expect(svg, `${name} should render an <svg>`).not.toBeNull();
      expect(svg).toHaveClass("i");
      expect(svg).toHaveAttribute("width", "16");
      expect(svg).toHaveAttribute("height", "16");
      expect(svg).toHaveAttribute("viewBox", "0 0 24 24");
      expect(svg).toHaveAttribute("fill", "none");
      expect(svg).toHaveAttribute("stroke", "currentColor");
      expect(svg).toHaveAttribute("stroke-width", "1.75");
      expect(svg).toHaveAttribute("aria-hidden", "true");
      expect(
        svg?.querySelectorAll("path, circle, polygon, line, polyline, rect").length,
        `${name} should contain vector geometry`,
      ).toBeGreaterThan(0);
      unmount();
    }
  });

  it("preserves base 'i' class when merging a custom className", () => {
    const { container } = render(<RefreshIcon className="spin" />);
    const svg = container.querySelector("svg");
    expect(svg).toHaveClass("i", "spin");
  });
});

describe("AppShell", () => {
  it("renders skip link targeting #main-content and wraps children inside main.content", () => {
    render(
      <AppShell
        sources={MULTI_SOURCES}
        selectedSourceId="src_burs"
        onSelectSource={vi.fn()}
        sseStatus="connected"
      >
        <div data-testid="workspace-body">İçerik alanı</div>
      </AppShell>,
    );

    const skipLink = screen.getByRole("link", { name: "İçeriğe geç" });
    expect(skipLink).toHaveClass("skip-link");
    expect(skipLink).toHaveAttribute("href", "#main-content");

    const main = screen.getByRole("main");
    expect(main).toHaveAttribute("id", "main-content");
    expect(main).toHaveClass("content");
    expect(within(main).getByTestId("workspace-body")).toHaveTextContent("İçerik alanı");
  });

  it("carries a logo for each theme in the sidebar and mobile bar, with no theme toggle in the shell", () => {
    const { container } = render(
      <AppShell
        sources={MULTI_SOURCES}
        selectedSourceId="src_burs"
        onSelectSource={vi.fn()}
        sseStatus="connected"
      >
        <div>Body</div>
      </AppShell>,
    );

    const sidebar = screen.getByRole("complementary", { name: "Gezinme" });
    const brandDiv = sidebar.querySelector(".brand");
    expect(brandDiv).not.toBeNull();
    for (const [scope, name, width, height] of [
      [brandDiv, "logo", "103", "26"],
      [container.querySelector(".mbar"), "symbol", "33", "24"],
    ] as const) {
      for (const theme of ["light", "dark"]) {
        const image = scope?.querySelector(`img.on-${theme}`);
        expect(image).toHaveAttribute("src", `/brand/${name}-${theme}.svg`);
        expect(image).toHaveAttribute("alt", "FarenAI");
        expect(image).toHaveAttribute("width", width);
        expect(image).toHaveAttribute("height", height);
      }
    }

    // Verify NO manual theme toggle exists anywhere in the shell
    const allButtons = screen.getAllByRole("button");
    for (const btn of allButtons) {
      const label = `${btn.textContent ?? ""} ${btn.getAttribute("aria-label") ?? ""}`;
      expect(label).not.toMatch(/tema|theme|karanlık|aydınlık|dark|light|modu/i);
    }
    expect(container.querySelector("[data-theme-toggle]")).toBeNull();
  });

  it("renders multi-source sidebar with status icons, Turkish sublabels, active aria-current='page', and click switching", () => {
    const onSelectSource = vi.fn();

    render(
      <AppShell
        sources={MULTI_SOURCES}
        selectedSourceId="src_burs"
        onSelectSource={onSelectSource}
        sseStatus="connected"
      >
        <div>Body</div>
      </AppShell>,
    );

    const sidebar = screen.getByRole("complementary", { name: "Gezinme" });
    expect(within(sidebar).getByText("Kaynaklar")).toBeInTheDocument();

    const nav = within(sidebar).getByRole("navigation", { name: "İzlenen kaynaklar" });
    const buttons = within(nav).getAllByRole("button");
    expect(buttons).toHaveLength(5);

    const [healthyBtn, suspectBtn, attentionBtn, fetchErrBtn, idleBtn] = buttons;
    expect(healthyBtn).toBeDefined();
    expect(suspectBtn).toBeDefined();
    expect(attentionBtn).toBeDefined();
    expect(fetchErrBtn).toBeDefined();
    expect(idleBtn).toBeDefined();

    // Active source marked with aria-current="page"
    expect(healthyBtn).toHaveAttribute("aria-current", "page");
    expect(healthyBtn?.querySelector(".ok svg.i")).not.toBeNull();
    expect(healthyBtn?.querySelector(".nm")).toHaveTextContent("Burs duyuruları");
    expect(healthyBtn?.querySelector(".mt")).toHaveTextContent("6 kayıt");

    // Suspect + stale source
    expect(suspectBtn).not.toHaveAttribute("aria-current");
    expect(suspectBtn?.querySelector(".warn svg.i")).not.toBeNull();
    expect(suspectBtn?.querySelector(".nm")).toHaveTextContent("Proje çağrıları");
    expect(suspectBtn?.querySelector(".mt")).toHaveTextContent("Şüpheli · bayat");

    // Needs attention source (distinct octagon icon + bad tone)
    expect(attentionBtn).not.toHaveAttribute("aria-current");
    expect(attentionBtn?.querySelector(".bad svg.i")).not.toBeNull();
    expect(attentionBtn?.querySelector(".bad svg.i polygon")).not.toBeNull();
    expect(attentionBtn?.querySelector(".nm")).toHaveTextContent("Kongre takvimi");
    expect(attentionBtn?.querySelector(".mt")).toHaveTextContent("İlgilenmeniz gerekiyor");

    // Fetch error on healthy source
    expect(fetchErrBtn).not.toHaveAttribute("aria-current");
    expect(fetchErrBtn?.querySelector(".warn svg.i")).not.toBeNull();
    expect(fetchErrBtn?.querySelector(".nm")).toHaveTextContent("Araştırma fonları");
    expect(fetchErrBtn?.querySelector(".mt")).toHaveTextContent("Kontrol başarısız · 4 kayıt");

    // Pre-first-run idle source
    expect(idleBtn).not.toHaveAttribute("aria-current");
    expect(idleBtn?.querySelector(".idle svg.i")).not.toBeNull();
    expect(idleBtn?.querySelector(".nm")).toHaveTextContent("Bölüm ilanları");
    expect(idleBtn?.querySelector(".mt")).toHaveTextContent("Henüz kontrol edilmedi");

    // Clicking another source triggers callback with its source_id
    if (suspectBtn !== undefined) {
      fireEvent.click(suspectBtn);
    }
    expect(onSelectSource).toHaveBeenCalledTimes(1);
    expect(onSelectSource).toHaveBeenCalledWith("src_proje");
  });

  it("shows warning icon and failure sublabel for interrupted runs too", () => {
    const interruptedSource = makeSource({
      source_id: "src_interrupted",
      name: "Staj ilanları",
      health_state: "healthy",
      baseline_established: false,
      active_record_count: 0,
      last_run_at: "2026-12-10T09:00:00Z",
      last_run_status: "interrupted",
    });

    render(
      <AppShell
        sources={[interruptedSource]}
        selectedSourceId="src_interrupted"
        onSelectSource={vi.fn()}
        sseStatus="connected"
      >
        <div>Body</div>
      </AppShell>,
    );

    const nav = screen.getByRole("navigation", { name: "İzlenen kaynaklar" });
    const btn = within(nav).getByRole("button");
    expect(btn.querySelector(".warn svg.i")).not.toBeNull();
    expect(btn.querySelector(".mt")).toHaveTextContent("Kontrol başarısız");
  });

  it("renders quiet empty-sidebar note and fallback labels when sources list is empty", () => {
    const { container } = render(
      <AppShell
        sources={[]}
        selectedSourceId={null}
        onSelectSource={vi.fn()}
        sseStatus="connected"
      >
        <div>Boş çalışma alanı</div>
      </AppShell>,
    );

    const sidebar = screen.getByRole("complementary", { name: "Gezinme" });
    expect(within(sidebar).getByText("Henüz kaynak yok")).toBeInTheDocument();

    const mobileBar = container.querySelector(".mbar");
    expect(mobileBar).not.toBeNull();
    const switchBtn = mobileBar?.querySelector("button.switch");
    expect(switchBtn).toHaveTextContent("Kaynaklar");

    const topbar = container.querySelector("header.topbar");
    expect(topbar?.querySelector(".crumb")).toHaveTextContent("Kaynaklar");
    expect(topbar?.querySelector(".crumb b")).toBeNull();
  });

  it("renders desktop topbar breadcrumb and all 3 SSE connection indicator states", () => {
    const cases: ReadonlyArray<{
      readonly status: ConnectionStatus;
      readonly expectedLabel: string;
      readonly expectDot: boolean;
      readonly expectSvg: boolean;
      readonly expectOffClass: boolean;
    }> = [
      {
        status: "connected",
        expectedLabel: "Canlı",
        expectDot: true,
        expectSvg: false,
        expectOffClass: false,
      },
      {
        status: "connecting",
        expectedLabel: "Bağlanıyor",
        expectDot: false,
        expectSvg: true,
        expectOffClass: false,
      },
      {
        status: "disconnected",
        expectedLabel: "Bağlantı kesildi",
        expectDot: false,
        expectSvg: true,
        expectOffClass: true,
      },
    ];

    for (const testCase of cases) {
      const { container, unmount } = render(
        <AppShell
          sources={MULTI_SOURCES}
          selectedSourceId="src_proje"
          onSelectSource={vi.fn()}
          sseStatus={testCase.status}
        >
          <div>Body</div>
        </AppShell>,
      );

      const topbar = container.querySelector<HTMLElement>("header.topbar");
      expect(topbar).not.toBeNull();

      // Breadcrumb displays active source name in <b>
      const crumb = topbar?.querySelector(".crumb");
      expect(crumb).toHaveTextContent("Kaynaklar");
      expect(crumb?.querySelector("b")).toHaveTextContent("Proje çağrıları");

      // Desktop live status indicator
      const desktopStatus = topbar !== null ? within(topbar).getByRole("status") : null;
      expect(desktopStatus).not.toBeNull();
      expect(desktopStatus).toHaveAttribute("aria-live", "polite");
      expect(desktopStatus).toHaveAttribute("data-status", testCase.status);
      expect(desktopStatus).toHaveTextContent(testCase.expectedLabel);
      if (testCase.expectDot) {
        const dot = desktopStatus?.querySelector("i");
        expect(dot).not.toBeNull();
        expect(dot).toHaveAttribute("aria-hidden", "true");
      } else {
        expect(desktopStatus?.querySelector("i")).toBeNull();
      }
      if (testCase.expectSvg) {
        expect(desktopStatus?.querySelector("svg.i")).not.toBeNull();
      } else {
        expect(desktopStatus?.querySelector("svg.i")).toBeNull();
      }
      if (testCase.expectOffClass) {
        expect(desktopStatus).toHaveClass("off");
      } else {
        expect(desktopStatus).not.toHaveClass("off");
      }

      // Mobile live status indicator
      const mobileBar = container.querySelector<HTMLElement>(".mbar");
      const mobileStatus = mobileBar !== null ? within(mobileBar).getByRole("status") : null;
      expect(mobileStatus).not.toBeNull();
      expect(mobileStatus).toHaveAttribute("aria-label", testCase.expectedLabel);
      expect(mobileStatus).toHaveAttribute("data-status", testCase.status);
      if (testCase.expectDot) {
        expect(mobileStatus?.querySelector("i")).not.toBeNull();
      }
      if (testCase.expectSvg) {
        expect(mobileStatus?.querySelector("svg.i")).not.toBeNull();
      }

      unmount();
    }
  });

  it("opens mobile source switcher listbox, switches source on selection, and closes on select, Escape, or outside click", () => {
    const onSelectSource = vi.fn();

    const { container } = render(
      <AppShell
        sources={MULTI_SOURCES}
        selectedSourceId="src_burs"
        onSelectSource={onSelectSource}
        sseStatus="connected"
      >
        <div>İçerik</div>
      </AppShell>,
    );

    const mobileBar = container.querySelector<HTMLElement>(".mbar");
    expect(mobileBar).not.toBeNull();
    const switchBtn = mobileBar?.querySelector<HTMLButtonElement>("button.switch") ?? null;
    expect(switchBtn).not.toBeNull();
    if (switchBtn === null) {
      throw new Error("Expected mobile switch button");
    }
    expect(switchBtn).toHaveAttribute("aria-haspopup", "listbox");
    expect(switchBtn).toHaveAttribute("aria-expanded", "false");
    expect(switchBtn).toHaveTextContent("Burs duyuruları");
    expect(screen.queryByRole("listbox")).toBeNull();

    // Open switcher
    fireEvent.click(switchBtn);
    expect(switchBtn).toHaveAttribute("aria-expanded", "true");
    const listbox = screen.getByRole("listbox", { name: "İzlenen kaynaklar" });
    expect(switchBtn).toHaveAttribute("aria-controls", listbox.id);

    const options = within(listbox).getAllByRole("option");
    expect(options).toHaveLength(5);
    expect(options[0]).toHaveAttribute("aria-selected", "true");
    expect(options[1]).toHaveAttribute("aria-selected", "false");
    expect(options[1]).toHaveTextContent("Proje çağrıları");
    expect(options[1]).toHaveTextContent("Şüpheli · bayat");

    // Select an option -> invokes onSelectSource, closes menu, restores focus
    if (options[1] !== undefined) {
      fireEvent.click(options[1]);
    }
    expect(onSelectSource).toHaveBeenCalledTimes(1);
    expect(onSelectSource).toHaveBeenCalledWith("src_proje");
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(switchBtn).toHaveAttribute("aria-expanded", "false");
    expect(document.activeElement).toBe(switchBtn);

    // Toggle closed on second click of switch button
    fireEvent.click(switchBtn);
    expect(screen.getByRole("listbox")).toBeInTheDocument();
    fireEvent.click(switchBtn);
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(switchBtn).toHaveAttribute("aria-expanded", "false");

    // Re-open and close with Escape -> restores focus to trigger
    fireEvent.click(switchBtn);
    expect(screen.getByRole("listbox")).toBeInTheDocument();
    fireEvent.keyDown(document, { key: "Escape" });
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(switchBtn).toHaveAttribute("aria-expanded", "false");
    expect(document.activeElement).toBe(switchBtn);

    // Re-open and close with outside mousedown
    fireEvent.click(switchBtn);
    expect(screen.getByRole("listbox")).toBeInTheDocument();
    fireEvent.mouseDown(screen.getByRole("main"));
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(switchBtn).toHaveAttribute("aria-expanded", "false");

    // Re-open and close with outside click
    fireEvent.click(switchBtn);
    expect(screen.getByRole("listbox")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("main"));
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(switchBtn).toHaveAttribute("aria-expanded", "false");

    // Re-open and close when keyboard focus moves outside switcher
    fireEvent.click(switchBtn);
    expect(screen.getByRole("listbox")).toBeInTheDocument();
    fireEvent.focusIn(screen.getByRole("main"));
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(switchBtn).toHaveAttribute("aria-expanded", "false");
  });

  it("formats Turkish thousands in record counts, omits 'bayat' on non-stale suspect, and emits zero inline styles", () => {
    const sources: readonly SourceSummaryDTO[] = [
      makeSource({
        source_id: "src_large",
        name: "Büyük arşiv",
        health_state: "healthy",
        active_record_count: 1250,
      }),
      makeSource({
        source_id: "src_suspect_fresh",
        name: "Yeni şüpheli",
        health_state: "suspect",
        is_stale: false,
        active_record_count: 3,
      }),
    ];

    const { container } = render(
      <AppShell
        sources={sources}
        selectedSourceId="src_large"
        onSelectSource={vi.fn()}
        sseStatus="connected"
      >
        <div>Body</div>
      </AppShell>,
    );

    const nav = screen.getByRole("navigation", { name: "İzlenen kaynaklar" });
    const [largeBtn, suspectBtn] = within(nav).getAllByRole("button");
    expect(largeBtn?.querySelector(".mt")).toHaveTextContent("1.250 kayıt");
    expect(suspectBtn?.querySelector(".mt")).toHaveTextContent("Şüpheli");
    expect(suspectBtn?.querySelector(".mt")?.textContent).toBe("Şüpheli");
    expect(container.querySelectorAll("[style]")).toHaveLength(0);
  });

  it("supports keyboard navigation inside the mobile source switcher listbox", () => {
    const onSelectSource = vi.fn();

    const { container } = render(
      <AppShell
        sources={MULTI_SOURCES}
        selectedSourceId="src_burs"
        onSelectSource={onSelectSource}
        sseStatus="connected"
      >
        <div>İçerik</div>
      </AppShell>,
    );

    const switchBtn = container.querySelector<HTMLButtonElement>(".mbar button.switch");
    expect(switchBtn).not.toBeNull();

    // Opening via ArrowDown opens listbox
    if (switchBtn !== null) {
      fireEvent.keyDown(switchBtn, { key: "ArrowDown" });
    }
    const listbox = screen.getByRole("listbox", { name: "İzlenen kaynaklar" });
    const options = within(listbox).getAllByRole("option");

    expect(options[0]).toBeDefined();
    expect(options[1]).toBeDefined();
    expect(options[4]).toBeDefined();

    options[0]?.focus();
    fireEvent.keyDown(listbox, { key: "ArrowDown" });
    expect(document.activeElement).toBe(options[1]);

    fireEvent.keyDown(listbox, { key: "End" });
    expect(document.activeElement).toBe(options[4]);

    fireEvent.keyDown(listbox, { key: "Home" });
    expect(document.activeElement).toBe(options[0]);

    fireEvent.keyDown(listbox, { key: "ArrowUp" });
    expect(document.activeElement).toBe(options[4]);

    // ArrowDown on trigger while already open steps focus back into listbox
    switchBtn?.focus();
    if (switchBtn !== null) {
      fireEvent.keyDown(switchBtn, { key: "ArrowDown" });
    }
    expect(document.activeElement).toBe(options[0]);
  });

  it("renders empty mobile switcher menu without invalid empty listbox role", () => {
    const { container } = render(
      <AppShell
        sources={[]}
        selectedSourceId={null}
        onSelectSource={vi.fn()}
        sseStatus="connected"
      >
        <div>İçerik</div>
      </AppShell>,
    );

    const switchBtn = container.querySelector<HTMLButtonElement>(".mbar button.switch");
    expect(switchBtn).not.toBeNull();
    if (switchBtn !== null) {
      fireEvent.click(switchBtn);
    }

    expect(screen.queryByRole("listbox")).toBeNull();
    const emptyRegion = screen.getByRole("region", { name: "İzlenen kaynaklar" });
    expect(within(emptyRegion).getByText("Henüz kaynak yok")).toBeInTheDocument();
  });

  it("renders M2c icons (PlusIcon, CompassIcon, ShieldCheckIcon) cleanly with aria-hidden", () => {
    for (const IconComponent of [PlusIcon, CompassIcon, ShieldCheckIcon]) {
      const { container, unmount } = render(<IconComponent />);
      const svg = container.querySelector("svg");
      expect(svg).not.toBeNull();
      expect(svg).toHaveClass("i");
      expect(svg).toHaveAttribute("aria-hidden", "true");
      unmount();
    }
  });

  it("renders + Kaynak ekle in sidebar below Kaynaklar header, reflects active create mode, and updates topbar/mobile labels", () => {
    const onStartCreate = vi.fn();
    const onSelectSource = vi.fn();

    const { container, rerender } = render(
      <AppShell
        sources={MULTI_SOURCES}
        selectedSourceId="src_burs"
        onSelectSource={onSelectSource}
        sseStatus="connected"
        isCreatingSource={false}
        onStartCreate={onStartCreate}
      >
        <div>Body</div>
      </AppShell>,
    );

    const sidebar = screen.getByRole("complementary", { name: "Gezinme" });
    const addBtn = sidebar.querySelector<HTMLButtonElement>("button.nav-add");
    expect(addBtn).not.toBeNull();
    expect(addBtn).toHaveAccessibleName("Kaynak ekle");
    expect(addBtn?.querySelector("svg.i")).not.toBeNull();
    expect(addBtn).not.toHaveAttribute("aria-current");

    // In the same heading row as its section label
    const navLabel = sidebar.querySelector("p.nav-label");
    expect(navLabel?.nextElementSibling).toBe(addBtn);

    // Click triggers onStartCreate
    if (addBtn !== null) {
      fireEvent.click(addBtn);
    }
    expect(onStartCreate).toHaveBeenCalledTimes(1);

    // Active create mode: addBtn claims aria-current="page", source items do NOT
    rerender(
      <AppShell
        sources={MULTI_SOURCES}
        selectedSourceId="src_burs"
        onSelectSource={onSelectSource}
        sseStatus="connected"
        isCreatingSource={true}
        onStartCreate={onStartCreate}
      >
        <div>Create form</div>
      </AppShell>,
    );

    const activeAddBtn = sidebar.querySelector<HTMLButtonElement>("button.nav-add");
    expect(activeAddBtn).toHaveAttribute("aria-current", "page");

    const nav = within(sidebar).getByRole("navigation", { name: "İzlenen kaynaklar" });
    for (const btn of within(nav).getAllByRole("button")) {
      expect(btn).not.toHaveAttribute("aria-current");
    }

    // Topbar breadcrumb & mobile switch reflect create mode
    const topbar = container.querySelector<HTMLElement>("header.topbar");
    expect(topbar?.querySelector(".crumb")).toHaveTextContent("Kaynaklar");
    expect(topbar?.querySelector(".crumb b")).toHaveTextContent("Yeni kaynak ekle");

    const switchBtn = container.querySelector<HTMLButtonElement>(".mbar button.switch");
    expect(switchBtn).toHaveTextContent("Yeni kaynak ekle");
  });

  it("renders + Kaynak ekle as a valid sibling outside role='listbox' inside .mbar-menu and closes switcher on click", () => {
    const onStartCreate = vi.fn();

    const { container, rerender } = render(
      <AppShell
        sources={MULTI_SOURCES}
        selectedSourceId="src_burs"
        onSelectSource={vi.fn()}
        sseStatus="connected"
        isCreatingSource={false}
        onStartCreate={onStartCreate}
      >
        <div>Body</div>
      </AppShell>,
    );

    const switchBtn = container.querySelector<HTMLButtonElement>(".mbar button.switch");
    expect(switchBtn).not.toBeNull();
    fireEvent.click(switchBtn!);

    const listbox = screen.getByRole("listbox", { name: "İzlenen kaynaklar" });
    expect(switchBtn).toHaveAttribute("aria-controls", listbox.id);
    // Every direct child of role="listbox" must remain role="option"
    for (const child of Array.from(listbox.children)) {
      expect(child).toHaveAttribute("role", "option");
    }

    const menu = container.querySelector(".mbar-menu");
    expect(menu).not.toBeNull();
    const addWrap = menu?.querySelector(".mbar-add-wrap");
    expect(addWrap).not.toBeNull();
    expect(listbox.contains(addWrap!)).toBe(false);

    const mobileAddBtn = addWrap?.querySelector<HTMLButtonElement>("button.mbar-add");
    expect(mobileAddBtn).not.toBeNull();
    expect(mobileAddBtn).toHaveTextContent("Kaynak ekle");
    expect(mobileAddBtn?.querySelector("svg.i")).not.toBeNull();
    expect(mobileAddBtn).not.toHaveAttribute("aria-current");

    fireEvent.click(mobileAddBtn!);
    expect(onStartCreate).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(switchBtn).toHaveAttribute("aria-expanded", "false");
    expect(document.activeElement).toBe(switchBtn);

    // Active create mode reflects aria-current="page" on mobile .mbar-add too
    rerender(
      <AppShell
        sources={MULTI_SOURCES}
        selectedSourceId="src_burs"
        onSelectSource={vi.fn()}
        sseStatus="connected"
        isCreatingSource={true}
        onStartCreate={onStartCreate}
      >
        <div>Create form</div>
      </AppShell>,
    );
    fireEvent.click(container.querySelector<HTMLButtonElement>(".mbar button.switch")!);
    const activeMobileAdd = container.querySelector<HTMLButtonElement>(
      ".mbar-add-wrap button.mbar-add",
    );
    expect(activeMobileAdd).toHaveAttribute("aria-current", "page");
    fireEvent.keyDown(document, { key: "Escape" });

    // Empty sources still renders .mbar-add-wrap cleanly alongside empty region
    // and supports ArrowDown/ArrowUp opening + focusing .mbar-add
    rerender(
      <AppShell
        sources={[]}
        selectedSourceId={null}
        onSelectSource={vi.fn()}
        sseStatus="connected"
        isCreatingSource={false}
        onStartCreate={onStartCreate}
      >
        <div>Empty</div>
      </AppShell>,
    );
    const emptySwitchBtn = container.querySelector<HTMLButtonElement>(".mbar button.switch")!;
    fireEvent.keyDown(emptySwitchBtn, { key: "ArrowDown" });
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(screen.getByRole("region", { name: "İzlenen kaynaklar" })).toHaveTextContent(
      "Henüz kaynak yok",
    );
    const emptyMobileAdd = container.querySelector<HTMLButtonElement>(".mbar-add-wrap button.mbar-add");
    expect(emptyMobileAdd).not.toBeNull();
    expect(document.activeElement).toBe(emptyMobileAdd);

    // ArrowUp while already open moves focus back from trigger to .mbar-add
    emptySwitchBtn.focus();
    fireEvent.keyDown(emptySwitchBtn, { key: "ArrowUp" });
    expect(document.activeElement).toBe(emptyMobileAdd);

    fireEvent.click(emptyMobileAdd!);
    expect(onStartCreate).toHaveBeenCalledTimes(2);
    expect(document.activeElement).toBe(emptySwitchBtn);
  });

  it("displays M2c graduation and sandbox_unavailable secondary line priorities in sidebar and mobile switcher", () => {
    const m2cSources: readonly SourceSummaryDTO[] = [
      makeSource({
        source_id: "src_running",
        name: "Çalışan inceleme",
        active_spec_version: null,
        extractor_kind: null,
        graduation_state: "exploring",
        latest_explore_state: "running",
        baseline_established: false,
        active_record_count: 0,
        last_run_at: null,
        last_healthy_at: null,
        last_run_status: null,
      }),
      makeSource({
        source_id: "src_approval",
        name: "Onay bekleyen",
        active_spec_version: null,
        extractor_kind: null,
        graduation_state: "exploring",
        latest_explore_state: "awaiting_approval",
        baseline_established: false,
        active_record_count: 0,
        last_run_at: null,
        last_healthy_at: null,
        last_run_status: null,
      }),
      makeSource({
        source_id: "src_failed",
        name: "Başarısız inceleme",
        active_spec_version: null,
        extractor_kind: null,
        graduation_state: "exploring",
        latest_explore_state: "failed",
        baseline_established: false,
        active_record_count: 0,
        last_run_at: null,
        last_healthy_at: null,
        last_run_status: null,
      }),
      makeSource({
        source_id: "src_canary_ret",
        name: "Canary dönüşü",
        active_spec_version: 1,
        extractor_kind: "code",
        graduation_state: "exploring",
        latest_explore_state: null,
        active_record_count: 5,
      }),
      makeSource({
        source_id: "src_prob_new",
        name: "Yeni doğrulama",
        active_spec_version: 1,
        extractor_kind: "code",
        graduation_state: "probation",
        probation_verified_runs: 0,
        probation_required_runs: 2,
        baseline_established: false,
        active_record_count: 0,
        last_run_at: null,
        last_healthy_at: null,
        last_run_status: null,
      }),
      makeSource({
        source_id: "src_prob_active",
        name: "Aktif doğrulama",
        active_spec_version: 1,
        extractor_kind: "code",
        graduation_state: "probation",
        probation_verified_runs: 1,
        probation_required_runs: 2,
        baseline_established: true,
        active_record_count: 6,
      }),
      makeSource({
        source_id: "src_prob_warn",
        name: "Şüpheli doğrulama",
        active_spec_version: 1,
        extractor_kind: "code",
        graduation_state: "probation",
        health_state: "suspect",
        is_stale: true,
        probation_verified_runs: 1,
        probation_required_runs: 2,
        active_record_count: 6,
      }),
      makeSource({
        source_id: "src_sandbox_down",
        name: "Sandbox kapalı",
        active_spec_version: 1,
        extractor_kind: "code",
        graduation_state: "scripted",
        health_state: "healthy",
        active_record_count: 8,
        last_run_status: "sandbox_unavailable",
      }),
      makeSource({
        source_id: "src_sandbox_empty",
        name: "Sandbox boş",
        active_spec_version: 1,
        extractor_kind: "code",
        graduation_state: "probation",
        health_state: "healthy",
        baseline_established: false,
        active_record_count: 0,
        last_run_status: "sandbox_unavailable",
      }),
    ];

    render(
      <AppShell
        sources={m2cSources}
        selectedSourceId="src_running"
        onSelectSource={vi.fn()}
        sseStatus="connected"
      >
        <div>Body</div>
      </AppShell>,
    );

    const nav = screen.getByRole("navigation", { name: "İzlenen kaynaklar" });
    const btns = within(nav).getAllByRole("button");
    expect(btns).toHaveLength(9);

    expect(btns[0]?.querySelector(".mt")).toHaveTextContent("Sayfa inceleniyor…");
    expect(btns[0]?.querySelector("svg.i")).not.toBeNull();

    expect(btns[1]?.querySelector(".mt")).toHaveTextContent("Onay bekliyor");
    expect(btns[1]?.querySelector(".grad-dot")).not.toBeNull();

    expect(btns[2]?.querySelector(".mt")).toHaveTextContent("İnceleme başarısız");
    expect(btns[2]?.querySelector(".bad svg.i")).not.toBeNull();

    expect(btns[3]?.querySelector(".mt")).toHaveTextContent("Yeniden inceleme gerekli");
    expect(btns[3]?.querySelector(".warn svg.i")).not.toBeNull();

    expect(btns[4]?.querySelector(".mt")).toHaveTextContent(/^Doğrulama 0\/2$/);
    expect(btns[4]?.querySelector("svg.i")).not.toBeNull();

    expect(btns[5]?.querySelector(".mt")).toHaveTextContent("Doğrulama 1/2 · 6 kayıt");
    expect(btns[5]?.querySelector("svg.i")).not.toBeNull();

    expect(btns[6]?.querySelector(".mt")).toHaveTextContent("Şüpheli · bayat");
    expect(btns[6]?.querySelector(".warn svg.i")).not.toBeNull();

    expect(btns[7]?.querySelector(".mt")).toHaveTextContent("Sandbox erişilemiyor · 8 kayıt");
    expect(btns[7]?.querySelector(".warn svg.i")).not.toBeNull();

    expect(btns[8]?.querySelector(".mt")).toHaveTextContent(/^Sandbox erişilemiyor$/);
    expect(btns[8]?.querySelector(".warn svg.i")).not.toBeNull();
  });

  it("renders the Gruplar section below Kaynaklar with + Group ekle, member count, paused/unread indicators, and aria-current='page'", () => {
    const onSelectRadar = vi.fn();
    const onOpenCreateRadar = vi.fn();
    const onSelectSource = vi.fn();
    const radars: readonly RadarSummaryDTO[] = [
      makeRadar({
        radar_id: "rad_burs",
        name: "Burs Radarı",
        member_count: 2,
        unread_alert_count: 3,
        status: "active",
        enabled: true,
      }),
      makeRadar({
        radar_id: "rad_hibe",
        name: "Hibe Radarı",
        member_count: 1,
        unread_alert_count: 0,
        status: "paused",
        enabled: false,
      }),
    ];

    const { container, rerender } = render(
      <AppShell
        sources={MULTI_SOURCES}
        selectedSourceId="src_burs"
        onSelectSource={onSelectSource}
        sseStatus="connected"
        onStartCreate={vi.fn()}
        activeView="radar"
        radars={radars}
        selectedRadarId="rad_burs"
        onSelectRadar={onSelectRadar}
        onOpenCreateRadar={onOpenCreateRadar}
        unreadAlertCount={3}
        onOpenAlerts={vi.fn()}
      >
        <div>Radar içeriği</div>
      </AppShell>,
    );

    const sidebar = screen.getByRole("complementary", { name: "Gezinme" });
    const labels = Array.from(sidebar.querySelectorAll("p.nav-label"));
    expect(labels.map((el) => el.textContent)).toEqual(["Kaynaklar", "Gruplar"]);

    const addRadarBtn = within(sidebar).getByRole("button", { name: "Grup ekle" });
    expect(addRadarBtn).toHaveClass("nav-add");
    expect(addRadarBtn).not.toHaveAttribute("aria-current");
    fireEvent.click(addRadarBtn);
    expect(onOpenCreateRadar).toHaveBeenCalledTimes(1);

    const radarNav = within(sidebar).getByRole("navigation", { name: "Gruplar" });
    const radarBtns = within(radarNav).getAllByRole("button");
    expect(radarBtns).toHaveLength(2);

    // Active Radar has aria-current="page", RadarIcon, member count, unread indicator & dot
    expect(radarBtns[0]).toHaveAttribute("aria-current", "page");
    expect(radarBtns[0]?.querySelector("svg.i")).not.toBeNull();
    expect(radarBtns[0]?.querySelector(".radar-unread-dot")).not.toBeNull();
    expect(radarBtns[0]?.querySelector(".nm")).toHaveTextContent("Burs Radarı");
    expect(radarBtns[0]?.querySelector(".mt")).toHaveTextContent("2 kaynak · 3 yeni uyarı");

    // Paused Radar shows Duraklatıldı
    expect(radarBtns[1]).not.toHaveAttribute("aria-current");
    expect(radarBtns[1]?.querySelector(".radar-unread-dot")).toBeNull();
    expect(radarBtns[1]?.querySelector(".nm")).toHaveTextContent("Hibe Radarı");
    expect(radarBtns[1]?.querySelector(".mt")).toHaveTextContent("1 kaynak · Duraklatıldı");

    fireEvent.click(radarBtns[1]!);
    expect(onSelectRadar).toHaveBeenCalledWith("rad_hibe");

    // Source nav buttons must NOT claim aria-current="page" while viewing a Radar
    const sourceNav = within(sidebar).getByRole("navigation", { name: "İzlenen kaynaklar" });
    for (const btn of within(sourceNav).getAllByRole("button")) {
      expect(btn).not.toHaveAttribute("aria-current");
    }

    // Topbar breadcrumb shows Radarlar / Burs Radarı
    const topbar = container.querySelector<HTMLElement>("header.topbar");
    expect(topbar?.querySelector(".crumb")).toHaveTextContent("Gruplar");
    expect(topbar?.querySelector(".crumb b")).toHaveTextContent("Burs Radarı");

    // Create-radar view highlights + Radar ekle
    rerender(
      <AppShell
        sources={MULTI_SOURCES}
        selectedSourceId="src_burs"
        onSelectSource={onSelectSource}
        sseStatus="connected"
        onStartCreate={vi.fn()}
        activeView="create-radar"
        radars={radars}
        selectedRadarId="rad_burs"
        onSelectRadar={onSelectRadar}
        onOpenCreateRadar={onOpenCreateRadar}
        unreadAlertCount={0}
        onOpenAlerts={vi.fn()}
      >
        <div>Yeni radar</div>
      </AppShell>,
    );
    expect(within(sidebar).getByRole("button", { name: "Grup ekle" })).toHaveAttribute(
      "aria-current",
      "page",
    );
    expect(topbar?.querySelector(".crumb b")).toHaveTextContent("Yeni grup ekle");
    expect(container.querySelectorAll("[style]")).toHaveLength(0);
  });

  it("renders sidebar inbox and mobile Uyarılar button with unread badge, aria-current='page', and calm Turkish aria-label", () => {
    const onOpenAlerts = vi.fn();

    const { container, rerender } = render(
      <AppShell
        sources={MULTI_SOURCES}
        selectedSourceId="src_burs"
        onSelectSource={vi.fn()}
        sseStatus="connected"
        activeView="source"
        unreadAlertCount={4}
        onOpenAlerts={onOpenAlerts}
      >
        <div>Body</div>
      </AppShell>,
    );

    const topbar = container.querySelector<HTMLElement>("header.topbar");
    expect(topbar).not.toBeNull();
    // M8: Alerts/Actions live in the sidebar inbox nav; the top bar keeps only the breadcrumb and status.
    const inboxNav = container.querySelector<HTMLElement>("aside.sidebar nav.nav--primary");
    expect(inboxNav).not.toBeNull();
    const desktopAlertsBtn = within(inboxNav!).getByRole("button", {
      name: "Uyarılar, 4 okunmamış",
    });
    expect(desktopAlertsBtn).not.toHaveAttribute("aria-current");
    expect(desktopAlertsBtn.querySelector("svg.i")).not.toBeNull();
    expect(desktopAlertsBtn.querySelector(".topbar-alerts-badge")).toHaveTextContent("4");
    fireEvent.click(desktopAlertsBtn);
    expect(onOpenAlerts).toHaveBeenCalledTimes(1);

    const mobileBar = container.querySelector<HTMLElement>(".mbar");
    expect(mobileBar).not.toBeNull();
    const mobileAlertsBtn = within(mobileBar!).getByRole("button", {
      name: "Uyarılar, 4 okunmamış",
    });
    expect(mobileAlertsBtn.querySelector(".topbar-alerts-badge")).toHaveTextContent("4");
    fireEvent.click(mobileAlertsBtn);
    expect(onOpenAlerts).toHaveBeenCalledTimes(2);

    // Active alerts view + zero unread hides badge and sets aria-current="page"
    rerender(
      <AppShell
        sources={MULTI_SOURCES}
        selectedSourceId="src_burs"
        onSelectSource={vi.fn()}
        sseStatus="connected"
        activeView="alerts"
        unreadAlertCount={0}
        onOpenAlerts={onOpenAlerts}
      >
        <div>Uyarılar</div>
      </AppShell>,
    );

    const activeDesktopBtn = within(inboxNav!).getByRole("button", {
      name: "Uyarılar",
    });
    expect(activeDesktopBtn).toHaveAttribute("aria-current", "page");
    expect(activeDesktopBtn.querySelector(".topbar-alerts-badge")).toBeNull();
    expect(topbar?.querySelector(".crumb b")).toHaveTextContent("Uyarılar");
    expect(mobileBar?.querySelector("button.switch")).toHaveTextContent("Uyarılar");
  });

  it("renders valid mobile switcher ARIA with separate Gruplar & Kaynaklar listboxes and + Group ekle / + Kaynak ekle outside listbox", () => {
    const onSelectRadar = vi.fn();
    const onOpenCreateRadar = vi.fn();
    const onStartCreate = vi.fn();
    const radars: readonly RadarSummaryDTO[] = [
      makeRadar({ radar_id: "rad_burs", name: "Burs Radarı", unread_alert_count: 2 }),
    ];

    const { container } = render(
      <AppShell
        sources={MULTI_SOURCES}
        selectedSourceId="src_burs"
        onSelectSource={vi.fn()}
        sseStatus="connected"
        onStartCreate={onStartCreate}
        activeView="radar"
        radars={radars}
        selectedRadarId="rad_burs"
        onSelectRadar={onSelectRadar}
        onOpenCreateRadar={onOpenCreateRadar}
        unreadAlertCount={2}
        onOpenAlerts={vi.fn()}
      >
        <div>Radar</div>
      </AppShell>,
    );

    const switchBtn = container.querySelector<HTMLButtonElement>(".mbar button.switch")!;
    expect(switchBtn).toHaveTextContent("Burs Radarı");
    fireEvent.click(switchBtn);

    const radarsListbox = screen.getByRole("listbox", { name: "Gruplar" });
    const sourcesListbox = screen.getByRole("listbox", { name: "İzlenen kaynaklar" });

    // Every direct child of BOTH listboxes must strictly have role="option"
    for (const lb of [radarsListbox, sourcesListbox]) {
      for (const child of Array.from(lb.children)) {
        expect(child).toHaveAttribute("role", "option");
      }
    }

    const radarOptions = within(radarsListbox).getAllByRole("option");
    expect(radarOptions).toHaveLength(1);
    expect(radarOptions[0]).toHaveAttribute("aria-selected", "true");
    expect(radarOptions[0]).toHaveTextContent("Burs Radarı");

    const addWrap = container.querySelector(".mbar-menu .mbar-add-wrap")!;
    expect(radarsListbox.contains(addWrap)).toBe(false);
    expect(sourcesListbox.contains(addWrap)).toBe(false);

    const mobileAddRadar = within(addWrap as HTMLElement).getByRole("button", {
      name: "Grup ekle",
    });
    const mobileAddSource = within(addWrap as HTMLElement).getByRole("button", {
      name: "Kaynak ekle",
    });
    expect(mobileAddRadar).toBeInTheDocument();
    expect(mobileAddSource).toBeInTheDocument();

    fireEvent.click(mobileAddRadar);
    expect(onOpenCreateRadar).toHaveBeenCalledTimes(1);
    expect(screen.queryByRole("listbox")).toBeNull();

    // Reopen and select radar option
    fireEvent.click(switchBtn);
    fireEvent.click(within(screen.getByRole("listbox", { name: "Gruplar" })).getByRole("option"));
    expect(onSelectRadar).toHaveBeenCalledWith("rad_burs");
  });

  it("appends schedule interval and fetch error count in source sidebar sublabel per M3 design", () => {
    const scheduledSources: readonly SourceSummaryDTO[] = [
      makeSource({
        source_id: "src_sched",
        name: "Zamanlı kaynak",
        health_state: "healthy",
        active_record_count: 5,
        schedule_enabled: true,
        schedule_interval_s: 1800,
      }),
      makeSource({
        source_id: "src_err",
        name: "Hatalı kaynak",
        health_state: "healthy",
        active_record_count: 3,
        last_run_status: "fetch_error",
        consecutive_fetch_errors: 2,
      }),
    ];

    render(
      <AppShell
        sources={scheduledSources}
        selectedSourceId="src_sched"
        onSelectSource={vi.fn()}
        sseStatus="connected"
      >
        <div>Body</div>
      </AppShell>,
    );

    const nav = screen.getByRole("navigation", { name: "İzlenen kaynaklar" });
    const [schedBtn, errBtn] = within(nav).getAllByRole("button");
    expect(schedBtn?.querySelector(".mt")).toHaveTextContent(
      "5 kayıt · Her 30 dakika",
    );
    expect(errBtn?.querySelector(".mt")).toHaveTextContent("Erişim hatası (2) · 3 kayıt");
  });

  it("focuses Group options via ArrowDown/ArrowUp on mobile switch button when viewing a Group or when sources is empty", () => {
    const radars: readonly RadarSummaryDTO[] = [
      makeRadar({ radar_id: "rad_burs", name: "Burs Radarı" }),
      makeRadar({ radar_id: "rad_hibe", name: "Hibe Radarı" }),
    ];

    const { container, rerender } = render(
      <AppShell
        sources={MULTI_SOURCES}
        selectedSourceId="src_burs"
        onSelectSource={vi.fn()}
        sseStatus="connected"
        activeView="radar"
        radars={radars}
        selectedRadarId="rad_hibe"
        onSelectRadar={vi.fn()}
        onOpenCreateRadar={vi.fn()}
        onStartCreate={vi.fn()}
      >
        <div>Radar</div>
      </AppShell>,
    );

    const switchBtn = container.querySelector<HTMLButtonElement>(".mbar button.switch")!;
    fireEvent.keyDown(switchBtn, { key: "ArrowDown" });

    const radarListbox = screen.getByRole("listbox", { name: "Gruplar" });
    const radarOptions = within(radarListbox).getAllByRole("option");
    expect(document.activeElement).toBe(radarOptions[1]);

    // ArrowUp inside radar listbox moves focus to first radar option
    fireEvent.keyDown(radarListbox, { key: "ArrowUp" });
    expect(document.activeElement).toBe(radarOptions[0]);

    // ArrowDown on trigger while already open focuses active radar option again
    switchBtn.focus();
    fireEvent.keyDown(switchBtn, { key: "ArrowDown" });
    expect(document.activeElement).toBe(radarOptions[1]);

    fireEvent.keyDown(document, { key: "Escape" });

    // When sources is empty but radars exist, ArrowUp opens switcher onto last radar option
    rerender(
      <AppShell
        sources={[]}
        selectedSourceId={null}
        onSelectSource={vi.fn()}
        sseStatus="connected"
        activeView="source"
        radars={radars}
        selectedRadarId={null}
        onSelectRadar={vi.fn()}
        onOpenCreateRadar={vi.fn()}
        onStartCreate={vi.fn()}
      >
        <div>Boş</div>
      </AppShell>,
    );

    const emptySourcesSwitch = container.querySelector<HTMLButtonElement>(".mbar button.switch")!;
    fireEvent.keyDown(emptySourcesSwitch, { key: "ArrowUp" });
    const emptyRadarOptions = within(
      screen.getByRole("listbox", { name: "Gruplar" }),
    ).getAllByRole("option");
    expect(document.activeElement).toBe(emptyRadarOptions[1]);
  });
});
