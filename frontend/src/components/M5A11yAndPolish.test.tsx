import "@testing-library/jest-dom/vitest";

import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type {
  AlertDTO,
  ChangeEventDTO,
  SourceDetailDTO,
  SourceSummaryDTO,
} from "../api/sourcesClient";
import { LocaleProvider, resetLocaleState } from "../i18n";
import { sanitizeSingleLine } from "../lib/format";
import {
  deriveSourceOperationalState,
  localizeProbationBadge,
} from "../lib/recordView";
import { AlertsPanel } from "./AlertsPanel";
import { AppShell } from "./AppShell";
import { ChangeFeed } from "./ChangeFeed";
import { StateBanner } from "./StateBanner";

interface NodeFs {
  readFileSync(path: string, encoding: "utf8"): string;
}
interface NodePath {
  dirname(path: string): string;
  resolve(...parts: string[]): string;
}
interface NodeUrl {
  fileURLToPath(url: string): string;
}

async function readStyleFile(filename: string): Promise<string> {
  const [fs, path, url] = (await Promise.all([
    import(/* @vite-ignore */ ["node", "fs"].join(":")),
    import(/* @vite-ignore */ ["node", "path"].join(":")),
    import(/* @vite-ignore */ ["node", "url"].join(":")),
  ])) as [NodeFs, NodePath, NodeUrl];
  const here = path.dirname(url.fileURLToPath(import.meta.url));
  return fs.readFileSync(path.resolve(here, "../styles", filename), "utf8");
}

function makeSourceSummary(
  overrides: Partial<SourceSummaryDTO> = {},
): SourceSummaryDTO {
  return {
    source_id: "src-b",
    name: "SPA Portal",
    seed_url: "https://spa.example.org/",
    active_spec_version: 1,
    graduation_state: "scripted",
    health_state: "healthy",
    is_stale: false,
    baseline_established: true,
    consecutive_suspect_runs: 0,
    consecutive_fetch_errors: 0,
    probation_verified_runs: 2,
    probation_required_runs: 2,
    schedule_enabled: false,
    schedule_interval_s: 1800,
    notify_on_gone: false,
    next_run_at: null,
    last_run_at: "2026-12-11T10:00:00Z",
    last_healthy_at: "2026-12-11T10:00:00Z",
    last_run_status: "sandbox_unavailable",
    active_record_count: 5,
    extractor_kind: "code",
    fetch_tier: "browser",
    radar_id: null,
    latest_explore_state: null,
    ...overrides,
  };
}

function makeSourceDetail(
  overrides: Partial<SourceDetailDTO> = {},
): SourceDetailDTO {
  return {
    ...makeSourceSummary(),
    record_schema: {
      fields: [
        { name: "id", type: "str", required: true, track_changes: true },
        { name: "title", type: "str", required: true, track_changes: true },
      ],
    },
    record_key: ["id"],
    schema_locked: true,
    last_error_message: "browser_unavailable: browser image missing",
    latest_run_summary: null,
    latest_probation_failure: null,
    repair_attempts_for_incident: 0,
    latest_repair_attempt: null,
    ...overrides,
  };
}

afterEach(() => {
  cleanup();
  resetLocaleState("tr");
});

describe("M5 A11y & Polish Gates", () => {
  it("darkens light-mode --faint to #44514e (WCAG AA on Muted Sage) and defines forced-colors fallback (M1b m9)", async () => {
    const tokensCss = await readStyleFile("tokens.css");
    const appCss = await readStyleFile("app.css");
    expect(tokensCss).toContain("--faint: #44514e;");
    expect(appCss).toContain("@media (forced-colors: active)");
  });

  it("translates probation badge bidirectionally TR <-> EN (I4)", () => {
    expect(localizeProbationBadge("Doğrulama 1/2", "en")).toBe("Verifying 1/2");
    expect(localizeProbationBadge("Verifying 1/2", "tr")).toBe("Doğrulama 1/2");
    expect(localizeProbationBadge("Verifying 2/2", "en")).toBe("Verifying 2/2");
    expect(localizeProbationBadge("Doğrulama 2/2", "tr")).toBe("Doğrulama 2/2");
  });

  it("consolidates sanitizeSingleLine cleanly without breaking surrogate pairs", () => {
    expect(sanitizeSingleLine("  hello\r\n\tworld  ", 20)).toBe("hello world");
    expect(sanitizeSingleLine("a🚀b🚀c", 4)).toBe("a🚀b…");
  });

  it("renders ChangeFeed run group headings as semantic <h3> elements (M1b m4)", () => {
    const detail = makeSourceDetail({ last_run_status: "ok" });
    const events: ChangeEventDTO[] = [
      {
        event_id: "evt-1",
        source_id: "src-b",
        run_id: "run-1",
        record_key: "R-1",
        kind: "new",
        changed_fields: ["title"],
        before: null,
        after: { id: "R-1", title: "New Notice" },
        quarantined: false,
        created_at: "2026-12-11T10:00:00Z",
      },
    ];
    render(
      <LocaleProvider initialLocale="en">
        <ChangeFeed detail={detail} events={events} onOpenRecords={vi.fn()} />
      </LocaleProvider>,
    );
    const headings = screen.getAllByRole("heading", { level: 3 });
    expect(headings.length).toBeGreaterThanOrEqual(1);
    expect(headings[0]).toHaveClass("feed-group-head");
  });

  it("shows Browser unavailable in sidebar for browser sources, places mobile Settings in switcher sheet, renders sr-only SSE live region, and keeps language out of the shell (W2/I5/m4; M8: language lives in Settings)", () => {
    const onOpenSettings = vi.fn();

    const { container } = render(
      <LocaleProvider initialLocale="en">
        <AppShell
          sources={[makeSourceSummary()]}
          selectedSourceId="src-b"
          onSelectSource={vi.fn()}
          sseStatus="connected"
          onOpenSettings={onOpenSettings}
          liveAnnouncement="Source check finished."
        >
          <div>content</div>
        </AppShell>
      </LocaleProvider>,
    );

    // Sidebar W2 parity: "Browser unavailable · 5 records"
    expect(
      screen.getByText("Browser unavailable · 5 records"),
    ).toBeInTheDocument();

    // sr-only aria-live region (M1b m4)
    const liveRegion = container.querySelector('[data-live-region="sse"]');
    expect(liveRegion).not.toBeNull();
    expect(liveRegion).toHaveClass("sr-only");
    expect(liveRegion).toHaveAttribute("aria-live", "polite");
    expect(liveRegion).toHaveTextContent("Source check finished.");

    // Mobile .mbar stays compact (Settings is inside switcher sheet, NOT a direct child of .mbar)
    const mbar = container.querySelector(".mbar");
    expect(mbar?.querySelector('[data-mobile-settings="true"]')).toBeNull();

    // Open mobile switcher sheet -> Settings button is present inside sheet
    fireEvent.click(container.querySelector(".mbar .round-button") as HTMLElement);
    const mobileSettingsBtn = container.querySelector(
      '[data-mobile-settings="true"]',
    );
    expect(mobileSettingsBtn).not.toBeNull();
    fireEvent.click(mobileSettingsBtn as HTMLElement);
    expect(onOpenSettings).toHaveBeenCalledTimes(1);

    // M8: no language controls in the sidebar or the mobile bar
    expect(container.querySelector("[data-locale-btn]")).toBeNull();
    expect(container.querySelector("[data-locale-toggle]")).toBeNull();
  });

  it("disambiguates duplicate alert link titles with source name (M3 m5)", () => {
    const alerts: AlertDTO[] = [
      {
        alert_id: "alt-1",
        brief_id: "brf-1",
        radar_id: "rad-1",
        source_id: null,
        run_id: null,
        severity: "high",
        title: "2 new updates",
        body: "Updates detected across sources.",
        links: [
          {
            label: "Spring Announcement",
            url: "https://a.example.org/1",
            source_id: "src-a",
            record_key: "1",
          },
          {
            label: "Spring Announcement",
            url: "https://b.example.org/1",
            source_id: "src-b",
            record_key: "1",
          },
          {
            label: "Unique Grant",
            url: "https://b.example.org/2",
            source_id: "src-b",
            record_key: "2",
          },
        ],
        probation_badge: null,
        read_at: null,
        created_at: "2026-12-11T10:00:00Z",
      },
    ];
    render(
      <LocaleProvider initialLocale="en">
        <AlertsPanel
          alerts={alerts}
          unreadCount={1}
          radars={[]}
          unreadOnly={false}
          radarFilter={null}
          sourceNamesById={{ "src-a": "Alpha Dept", "src-b": "Beta Dept" }}
          onFilterChange={vi.fn()}
          onMarkRead={vi.fn()}
          onMarkAllRead={vi.fn()}
        />
      </LocaleProvider>,
    );
    fireEvent.click(document.querySelector(".row-opener")!);
    expect(
      screen.getByRole("link", { name: "Spring Announcement — Alpha Dept" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Spring Announcement — Beta Dept" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("link", { name: "Unique Grant" }),
    ).toBeInTheDocument();
  });

  it("localizes secret_binding_error calmly without leaking raw prefix (r2) and clarifies archived rows in rebaseline confirmation (W1)", () => {
    const secretDetail = makeSourceDetail({
      last_run_status: "fetch_error",
      last_error_message:
        "secret_binding_error: secret 'tok' allowed_domains mismatch",
    });
    const opSecret = deriveSourceOperationalState(secretDetail, [], "connected");
    render(
      <LocaleProvider initialLocale="en">
        <StateBanner detail={secretDetail} operationalState={opSecret} />
      </LocaleProvider>,
    );
    expect(
      screen.getByText(/authentication secret is missing or not permitted/i),
    ).toBeInTheDocument();
    expect(screen.queryByText(/secret_binding_error/i)).not.toBeInTheDocument();

    cleanup();

    const keyDriftDetail = makeSourceDetail({
      health_state: "needs_attention",
      last_run_status: "needs_attention",
      last_error_message: "key_drift",
    });
    const keyDriftEvents: ChangeEventDTO[] = [
      {
        event_id: "inc-1",
        source_id: "src-b",
        run_id: "run-9",
        record_key: null,
        kind: "incident",
        changed_fields: [],
        before: null,
        after: { reason: "key_drift" },
        quarantined: true,
        created_at: "2026-12-11T10:00:00Z",
      },
    ];
    const opDrift = deriveSourceOperationalState(
      keyDriftDetail,
      keyDriftEvents,
      "connected",
    );
    render(
      <LocaleProvider initialLocale="en">
        <StateBanner
          sourceId="src-b"
          detail={keyDriftDetail}
          operationalState={opDrift}
          onRebaseline={vi.fn()}
        />
      </LocaleProvider>,
    );
    fireEvent.click(
      screen.getByRole("button", { name: "Save current list as new baseline" }),
    );
    expect(
      screen.getByText(/remain visible under Removed/i),
    ).toBeInTheDocument();
  });
});
