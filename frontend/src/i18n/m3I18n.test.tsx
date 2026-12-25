import "@testing-library/jest-dom/vitest";

import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type {
  AlertDTO,
  BriefDTO,
  FeedbackDTO,
  RadarDetailDTO,
  RadarSummaryDTO,
  SourceSummaryDTO,
} from "../api/sourcesClient";
import { AlertsPanel } from "../components/AlertsPanel";
import { BriefCard } from "../components/BriefCard";
import { FeedbackControls } from "../components/FeedbackControls";
import { RadarWorkspace } from "../components/RadarWorkspace";
import { ScheduleBar } from "../components/ScheduleBar";
import { setActiveLocale } from ".";

const FIXED_NOW = new Date("2026-12-11T10:00:00Z");
const T_BRIEF = "2026-12-11T09:40:00.000000Z";
const T_ALERT = "2026-12-11T09:45:00.000000Z";
const T_NEXT_RUN = "2026-12-11T10:15:00.000000Z";

// Fixture data is plain ASCII English so any Turkish left in the rendered
// output can only come from UI copy, not from user content.
const TURKISH_CHAR_RE = /[çğıöşüÇĞİÖŞÜâ]/;
const TURKISH_WORD_RE =
  /\b(?:ve|bir|kaynak|kayıt|kayit|radar\w*ı|uyarı\w*|özet\w*|okundu|okunmamış|kaydet|vazgeç|kapat|sil|düzenle|duraklat\w*|aktif|her|sonraki|kontrol|ilgili|ilgisiz|yeni|daha|yükle\w*|tümü|filtre\w*|gerekiyor|otomatik|bağlı)\b/i;
const FORBIDDEN_EN_JARGON_RE =
  /\b(?:probation|canary|scripted|quarantined|fallback|explorer|rebaseline|repairer|confirmed_drift|needs_attention|patch_ops_json|batch|backoff)\b/i;

function collectVisibleCopy(container: HTMLElement): string[] {
  const chunks: string[] = [container.textContent ?? ""];
  for (const attr of ["aria-label", "placeholder", "title"]) {
    for (const el of container.querySelectorAll(`[${attr}]`)) {
      chunks.push(el.getAttribute(attr) ?? "");
    }
  }
  return chunks;
}

function assertNoTurkishCopy(container: HTMLElement): void {
  for (const chunk of collectVisibleCopy(container)) {
    expect(chunk, `Turkish character in "${chunk}"`).not.toMatch(
      TURKISH_CHAR_RE,
    );
    expect(chunk, `Turkish word in "${chunk}"`).not.toMatch(TURKISH_WORD_RE);
    expect(chunk, `internal jargon in "${chunk}"`).not.toMatch(
      FORBIDDEN_EN_JARGON_RE,
    );
  }
}

function makeSourceSummary(
  overrides: Partial<SourceSummaryDTO> = {},
): SourceSummaryDTO {
  return {
    source_id: "src_grants",
    name: "University Grants",
    seed_url: "https://example.edu/grants",
    active_spec_version: 1,
    extractor_kind: "code",
    graduation_state: "scripted",
    health_state: "healthy",
    is_stale: false,
    baseline_established: true,
    consecutive_suspect_runs: 0,
    active_record_count: 14,
    probation_verified_runs: 2,
    probation_required_runs: 2,
    latest_explore_state: "approved",
    last_run_at: T_BRIEF,
    last_healthy_at: T_BRIEF,
    last_run_status: "ok",
    radar_id: null,
    schedule_enabled: true,
    schedule_interval_s: 1800,
    next_run_at: T_NEXT_RUN,
    consecutive_fetch_errors: 0,
    notify_on_gone: false,
    ...overrides,
  };
}

function makeRadarSummary(
  overrides: Partial<RadarSummaryDTO> = {},
): RadarSummaryDTO {
  return {
    radar_id: "rad_grants",
    name: "Grants Watch",
    description: "Funding calls worth tracking.",
    status: "active",
    enabled: true,
    batch_running: false,
    member_count: 2,
    unread_alert_count: 3,
    latest_brief_at: T_BRIEF,
    latest_brief_headline: "New PhD grant opened",
    created_at: "2026-12-01T08:00:00Z",
    updated_at: T_BRIEF,
    ...overrides,
  };
}

function makeFeedback(overrides: Partial<FeedbackDTO> = {}): FeedbackDTO {
  return {
    feedback_id: "fb_01",
    source_id: "src_grants",
    record_key: "GRANT-01",
    event_id: "evt_01",
    brief_id: "brf_01",
    vote: "up",
    note: null,
    created_at: T_BRIEF,
    updated_at: T_BRIEF,
    ...overrides,
  };
}

const PRIORITIES: readonly BriefDTO["items"][number]["priority"][] = [
  "high",
  "medium",
  "low",
];

function makeBrief(overrides: Partial<BriefDTO> = {}): BriefDTO {
  const items: BriefDTO["items"] = Array.from({ length: 17 }, (_, index) => ({
    source_id: index % 2 === 0 ? "src_grants" : "src_calls",
    record_key: `GRANT-${String(index + 1).padStart(2, "0")}`,
    event_id: `evt_${index + 1}`,
    title: `Grant item ${index + 1}`,
    priority: PRIORITIES[index % PRIORITIES.length] ?? "low",
    score: 0.42,
    reason: "Deadline moved.",
    url: "https://example.edu/grants/item",
  }));
  return {
    brief_id: "brf_01",
    radar_id: "rad_grants",
    source_id: null,
    run_id: "run_02",
    status: "ok",
    headline: "New PhD grant opened",
    summary: "Two notable changes were spotted.",
    items,
    source_ids: ["src_grants", "src_calls"],
    change_event_ids: ["evt_1"],
    model_used: "openrouter/free-model",
    llm_calls: 1,
    total_tokens: 840,
    probation_badge: null,
    created_at: T_BRIEF,
    ...overrides,
  };
}

function makeAlert(overrides: Partial<AlertDTO> = {}): AlertDTO {
  return {
    alert_id: "alt_01",
    brief_id: "brf_01",
    radar_id: "rad_grants",
    source_id: "src_grants",
    run_id: "run_02",
    severity: "high",
    title: "Grants Watch: New PhD grant opened",
    body: "The 2026 PhD research grant is open for applications.",
    links: [
      {
        source_id: "src_grants",
        record_key: "GRANT-01",
        label: "PhD research grant",
        url: "https://example.edu/grants/01",
      },
    ],
    probation_badge: null,
    read_at: null,
    created_at: T_ALERT,
    ...overrides,
  };
}

function makeRadarDetail(
  overrides: Partial<RadarDetailDTO> = {},
): RadarDetailDTO {
  return {
    ...makeRadarSummary(),
    sources: [
      makeSourceSummary({ radar_id: "rad_grants" }),
      makeSourceSummary({
        source_id: "src_calls",
        name: "Research Calls",
        radar_id: "rad_grants",
        graduation_state: "probation",
        health_state: "needs_attention",
        probation_verified_runs: 1,
        probation_required_runs: 2,
        schedule_interval_s: 3600,
        active_record_count: 1,
      }),
    ],
    recent_briefs: [makeBrief()],
    ...overrides,
  };
}

beforeEach(() => {
  setActiveLocale("en", { persist: false });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("M3 views in English", () => {
  it("FeedbackControls renders English labels and validation copy", () => {
    const onSubmit = vi.fn();
    const { container } = render(
      <FeedbackControls
        sourceId="src_grants"
        recordKey="GRANT-01"
        feedback={makeFeedback()}
        onSubmit={onSubmit}
        onDelete={vi.fn()}
      />,
    );

    expect(
      screen.getByRole("group", { name: "Relevance feedback" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Relevant" })).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Not relevant" }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Add a note")).toHaveAttribute(
      "placeholder",
      "Short note (optional)…",
    );
    expect(screen.getByRole("button", { name: "Save" })).toBeInTheDocument();
    assertNoTurkishCopy(container);

    fireEvent.change(screen.getByLabelText("Add a note"), {
      target: { value: "x".repeat(281) },
    });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Notes can be at most 280 characters.",
    );
    expect(onSubmit).not.toHaveBeenCalled();
    assertNoTurkishCopy(container);
  });

  it("ScheduleBar renders English schedule controls and status", () => {
    const { container } = render(
      <ScheduleBar
        source={makeSourceSummary({
          radar_id: "rad_grants",
          consecutive_fetch_errors: 3,
        })}
        radars={[makeRadarSummary()]}
        busy
        onUpdateSchedule={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(
      screen.getByRole("region", { name: "Schedule and group settings" }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Automatic checks")).toBeChecked();
    const intervalSelect = screen.getByLabelText("Check interval");
    expect(
      within(intervalSelect).getByRole("option", { name: "Every 30 minutes" }),
    ).toBeInTheDocument();
    expect(
      within(intervalSelect).getByRole("option", { name: "Every 1 hour" }),
    ).toBeInTheDocument();
    expect(
      screen.getByLabelText("Notify when records disappear"),
    ).toBeInTheDocument();
    expect(
      within(screen.getByLabelText("Group")).getByRole("option", {
        name: "No group",
      }),
    ).toBeInTheDocument();
    expect(screen.getByText("Next check: in 15 min")).toBeInTheDocument();
    expect(
      screen.getByText("Retrying later (3 failed checks)"),
    ).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Saving…");
    assertNoTurkishCopy(container);
  });

  it("ScheduleBar shows calm English states for paused and attention cases", () => {
    const { container, rerender } = render(
      <ScheduleBar
        source={makeSourceSummary({ health_state: "needs_attention" })}
        radars={[]}
        onUpdateSchedule={vi.fn()}
        now={FIXED_NOW}
      />,
    );
    expect(screen.getByText("Needs attention")).toBeInTheDocument();
    assertNoTurkishCopy(container);

    rerender(
      <ScheduleBar
        source={makeSourceSummary({ schedule_enabled: false })}
        radars={[]}
        onUpdateSchedule={vi.fn()}
        now={FIXED_NOW}
      />,
    );
    expect(screen.getByText("Automatic checks off")).toBeInTheDocument();

    rerender(
      <ScheduleBar
        source={makeSourceSummary({ radar_id: "rad_grants" })}
        radars={[makeRadarSummary({ status: "paused" })]}
        onUpdateSchedule={vi.fn()}
        now={FIXED_NOW}
      />,
    );
    expect(screen.getByText("Paused")).toBeInTheDocument();
    assertNoTurkishCopy(container);
  });

  it("BriefCard renders English provenance, priorities, scores and overflow", () => {
    const { container } = render(
      <BriefCard
        brief={makeBrief()}
        sourceNamesById={{
          src_grants: "University Grants",
          src_calls: "Research Calls",
        }}
        feedbackByKey={{}}
        onSubmitFeedback={vi.fn()}
        onDeleteFeedback={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(screen.getByText("Group summary")).toBeInTheDocument();
    expect(screen.getByText("AI summary")).toBeInTheDocument();
    expect(
      screen.getByRole("list", { name: "Top changes" }),
    ).toBeInTheDocument();
    expect(screen.getAllByText("High").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Medium").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Low").length).toBeGreaterThan(0);
    expect(screen.getAllByText("42%").length).toBeGreaterThan(0);
    expect(screen.getByText("+2 more changes")).toBeInTheDocument();
    expect(
      screen.getAllByRole("button", { name: "Relevant" }).length,
    ).toBeGreaterThan(0);
    assertNoTurkishCopy(container);
  });

  it("BriefCard renders the English pending and auto-summary states", () => {
    const { container, rerender } = render(
      <BriefCard
        brief={makeBrief({ status: "pending", source_id: "src_grants" })}
        now={FIXED_NOW}
      />,
    );
    expect(screen.getByText("Change summary")).toBeInTheDocument();
    expect(screen.getByText("Preparing summary…")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent(
      "Changes saved; a short summary will appear here shortly.",
    );
    assertNoTurkishCopy(container);

    rerender(
      <BriefCard
        brief={makeBrief({ status: "fallback_host", items: [] })}
        now={FIXED_NOW}
      />,
    );
    expect(screen.getByText("Auto summary")).toBeInTheDocument();
    assertNoTurkishCopy(container);
  });

  it("AlertsPanel renders English header, filters, cards and actions", () => {
    const { container } = render(
      <AlertsPanel
        alerts={[
          makeAlert(),
          makeAlert({
            alert_id: "alt_02",
            severity: "low",
            read_at: T_ALERT,
          }),
        ]}
        unreadCount={1}
        radars={[makeRadarSummary()]}
        unreadOnly={false}
        radarFilter={null}
        nextCursor="cursor_2"
        sourceNamesById={{ src_grants: "University Grants" }}
        onFilterChange={vi.fn()}
        onMarkRead={vi.fn()}
        onMarkAllRead={vi.fn()}
        onLoadMore={vi.fn()}
        onOpenSource={vi.fn()}
        onClose={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(
      screen.getByRole("heading", { name: "Alerts" }),
    ).toBeInTheDocument();
    expect(screen.getByText("1 unread")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Mark all as read" }),
    ).toBeEnabled();
    expect(screen.getByRole("button", { name: "Close" })).toBeInTheDocument();
    const filterGroup = screen.getByRole("group", {
      name: "Alert status filter",
    });
    expect(
      within(filterGroup).getByRole("button", { name: "All" }),
    ).toBeInTheDocument();
    expect(
      within(filterGroup).getByRole("button", { name: "Unread" }),
    ).toBeInTheDocument();
    expect(
      within(screen.getByLabelText("Group filter")).getByRole("option", {
        name: "All groups",
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("list", { name: "Alert list" }),
    ).toBeInTheDocument();
    expect(screen.getByText("New")).toBeInTheDocument();
    expect(screen.getAllByRole("button", { name: "Open source" })).toHaveLength(
      2,
    );
    expect(
      screen.getByRole("button", { name: "Mark as read" }),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Load more" })).toBeInTheDocument();
    assertNoTurkishCopy(container);
  });

  it("AlertsPanel renders English loading and empty states", () => {
    const baseProps = {
      unreadCount: 0,
      radars: [] as RadarSummaryDTO[],
      radarFilter: null,
      onFilterChange: vi.fn(),
      onMarkRead: vi.fn(),
      onMarkAllRead: vi.fn(),
    };
    const { container, rerender } = render(
      <AlertsPanel {...baseProps} alerts={[]} unreadOnly={false} isLoading />,
    );
    expect(screen.getByRole("status")).toHaveTextContent("Loading alerts…");
    assertNoTurkishCopy(container);

    rerender(<AlertsPanel {...baseProps} alerts={[]} unreadOnly={false} />);
    expect(container.textContent).toContain("No alerts yet.");
    assertNoTurkishCopy(container);

    rerender(<AlertsPanel {...baseProps} alerts={[]} unreadOnly />);
    expect(container.textContent).toContain("No unread alerts left.");
    assertNoTurkishCopy(container);

    rerender(
      <AlertsPanel
        {...baseProps}
        alerts={[]}
        unreadOnly
        nextCursor="cursor_2"
        onLoadMore={vi.fn()}
      />,
    );
    expect(container.textContent).toContain(
      "No unread alerts left on this page;",
    );
    assertNoTurkishCopy(container);
  });

  it("RadarWorkspace create mode renders English form copy and validation", () => {
    const onCreate = vi.fn();
    const { container } = render(
      <RadarWorkspace
        mode="create"
        sources={[
          makeSourceSummary(),
          makeSourceSummary({
            source_id: "src_calls",
            name: "Research Calls",
            radar_id: "rad_other",
          }),
        ]}
        onCreate={onCreate}
        onCancel={vi.fn()}
      />,
    );

    expect(
      screen.getByRole("heading", { name: "Create a new group" }),
    ).toBeInTheDocument();
    expect(screen.getByLabelText("Group name")).toHaveAttribute(
      "placeholder",
      "E.g. Graduate scholarships",
    );
    expect(
      screen.getByLabelText("Short description (optional)"),
    ).toBeInTheDocument();
    expect(screen.getByText("Linked sources (optional)")).toBeInTheDocument();
    expect(screen.getByText("In another group")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Cancel" })).toBeInTheDocument();
    assertNoTurkishCopy(container);

    fireEvent.click(screen.getByRole("button", { name: "Create group" }));
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Group name can't be empty.",
    );
    expect(onCreate).not.toHaveBeenCalled();
    assertNoTurkishCopy(container);
  });

  it("RadarWorkspace detail mode renders English header, members, briefs, edit and delete copy", () => {
    const { container } = render(
      <RadarWorkspace
        mode="detail"
        radar={makeRadarDetail()}
        allSources={[]}
        notice="Check queued."
        onTriggerRun={vi.fn()}
        onUpdate={vi.fn()}
        onDelete={vi.fn()}
        onSelectSource={vi.fn()}
        onDismissNotice={vi.fn()}
        onSubmitFeedback={vi.fn()}
        onDeleteFeedback={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(screen.getByText("Active")).toBeInTheDocument();
    const signal = document.querySelector(".band-signal");
    expect(signal).toHaveTextContent(/^Watching 2 sources, .+ 3 unread alerts\.$/);
    expect(document.querySelector('[data-band-stat="sources"]')).toHaveTextContent(/^2$/);
    expect(document.querySelector('[data-band-stat="unread"]')).toHaveTextContent(/^3$/);
    expect(screen.getByRole("button", { name: "Check now" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Pause" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Close" })).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "Linked sources" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Healthy")).toBeInTheDocument();
    expect(screen.getByText("Needs attention")).toBeInTheDocument();
    expect(screen.getByText("No AI ($0)")).toBeInTheDocument();
    expect(screen.getByText("Verifying 1/2")).toBeInTheDocument();
    expect(screen.getByText("Every 30 minutes")).toBeInTheDocument();
    expect(screen.getByText("Every 1 hour")).toBeInTheDocument();
    expect(screen.getByText("14 records")).toBeInTheDocument();
    expect(screen.getByText("1 record")).toBeInTheDocument();
    expect(
      screen.getByRole("heading", { name: "Group summaries" }),
    ).toBeInTheDocument();
    expect(screen.getAllByText("Group summary").length).toBeGreaterThan(0);
    assertNoTurkishCopy(container);

    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    const editRegion = screen.getByRole("region", { name: "Edit grup" });
    expect(within(editRegion).getByLabelText("Group name")).toHaveValue(
      "Grants Watch",
    );
    expect(within(editRegion).getByText("Linked sources")).toBeInTheDocument();
    expect(
      within(editRegion).getByRole("button", { name: "Save" }),
    ).toBeInTheDocument();
    assertNoTurkishCopy(container);

    fireEvent.click(screen.getByRole("button", { name: "Delete" }));
    const confirmRegion = screen.getByRole("region", {
      name: "Confirm group deletion",
    });
    expect(
      within(confirmRegion).getByRole("button", { name: "Delete group" }),
    ).toBeInTheDocument();
    expect(confirmRegion).toHaveTextContent(
      "This deletes the group along with its summaries and alerts.",
    );
    assertNoTurkishCopy(container);
  });

  it("RadarWorkspace detail mode renders English paused, running and empty states", () => {
    const { container } = render(
      <RadarWorkspace
        mode="detail"
        radar={makeRadarDetail({
          status: "paused",
          batch_running: true,
          unread_alert_count: 0,
          sources: [],
          recent_briefs: [],
        })}
        allSources={[]}
        onTriggerRun={vi.fn()}
        onUpdate={vi.fn()}
        onDelete={vi.fn()}
        onSelectSource={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(screen.getByText("Paused")).toBeInTheDocument();
    expect(document.querySelector(".band-signal")).toHaveTextContent(/^No linked sources yet\./);
    expect(screen.getByRole("button", { name: "Checking…" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Resume" })).toBeDisabled();
    expect(
      screen.getByText(
        "No sources are linked to this group yet. Use Edit to add existing sources.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "No change summaries for this group yet. The AI model isn't called unless a linked source changes ($0).",
      ),
    ).toBeInTheDocument();
    assertNoTurkishCopy(container);

    fireEvent.click(screen.getByRole("button", { name: "Edit" }));
    expect(
      screen.getByText(
        "Group settings can't be changed while a check is running.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByText("No sources added yet.")).toBeInTheDocument();
    assertNoTurkishCopy(container);
  });

  it("switches copy live when the active locale changes", () => {
    render(
      <AlertsPanel
        alerts={[]}
        unreadCount={4}
        radars={[]}
        unreadOnly={false}
        radarFilter={null}
        onFilterChange={vi.fn()}
        onMarkRead={vi.fn()}
        onMarkAllRead={vi.fn()}
      />,
    );
    expect(
      screen.getByRole("heading", { name: "Alerts" }),
    ).toBeInTheDocument();
    expect(screen.getByText("4 unread")).toBeInTheDocument();

    act(() => {
      setActiveLocale("tr", { persist: false });
    });
    expect(
      screen.getByRole("heading", { name: "Uyarılar" }),
    ).toBeInTheDocument();
    expect(screen.getByText("4 okunmamış")).toBeInTheDocument();
  });
});
