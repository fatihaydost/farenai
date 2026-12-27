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

import type {
  AlertDTO,
  BriefDTO,
  FeedbackDTO,
  RadarDetailDTO,
  RadarSummaryDTO,
  SourceDetailDTO,
  SourceSummaryDTO,
} from "../api/sourcesClient";
import { makeFeedbackKey } from "../hooks/useRadarsAndAlerts";
import { AlertsPanel } from "./AlertsPanel";
import { BriefCard } from "./BriefCard";
import { FeedbackControls } from "./FeedbackControls";
import {
  BellIcon,
  PauseIcon,
  PlayIcon,
  RadarIcon,
  SparklesIcon,
  ThumbsDownIcon,
  ThumbsUpIcon,
} from "./Icons";
import { RadarWorkspace } from "./RadarWorkspace";
import { ScheduleBar } from "./ScheduleBar";

const FIXED_NOW = new Date("2026-12-11T10:00:00Z");
const T_BRIEF = "2026-12-11T09:40:00.000000Z";
const T_ALERT_1 = "2026-12-11T09:45:00.000000Z";
const T_ALERT_2 = "2026-12-11T08:30:00.000000Z";
const T_NEXT_RUN = "2026-12-11T10:15:00.000000Z";

const FORBIDDEN_EN_JARGON_RE =
  /\b(?:probation|canary|scripted|quarantined|fallback|batch|cursor|webhook|digest|polling|schema\s+lock|explorer|scheduler|analyst)\b/i;

function assertCleanUiHygiene(container: HTMLElement): void {
  expect(container.querySelector("[style]")).toBeNull();
  expect(container.textContent ?? "").not.toMatch(FORBIDDEN_EN_JARGON_RE);

  for (const el of container.querySelectorAll("[aria-label]")) {
    expect(el.getAttribute("aria-label") ?? "").not.toMatch(
      FORBIDDEN_EN_JARGON_RE,
    );
  }
  for (const el of container.querySelectorAll("[placeholder]")) {
    expect(el.getAttribute("placeholder") ?? "").not.toMatch(
      FORBIDDEN_EN_JARGON_RE,
    );
  }

  for (const field of container.querySelectorAll("input, select, textarea")) {
    const id = field.getAttribute("id");
    const name = field.getAttribute("name");
    expect(id, "form control must have explicit id").toBeTruthy();
    expect(name, "form control must have explicit name").toBeTruthy();
    const matchingLabel = container.querySelector(`label[for="${id}"]`);
    expect(
      matchingLabel,
      `form control #${id} must have matching <label htmlFor>`,
    ).not.toBeNull();
  }
}

function makeSourceSummary(
  overrides: Partial<SourceSummaryDTO> = {},
): SourceSummaryDTO {
  return {
    source_id: "src_burs",
    name: "Üniversite Burs Duyuruları",
    seed_url: "https://ornek.edu.tr/burslar",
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

function makeSourceDetail(
  overrides: Partial<SourceDetailDTO> = {},
): SourceDetailDTO {
  return {
    ...makeSourceSummary(),
    last_error_message: null,
    record_key: ["id"],
    record_schema: null,
    schema_locked: true,
    latest_run_summary: null,
    latest_probation_failure: null,
    repair_attempts_for_incident: 0,
    latest_repair_attempt: null,
    ...overrides,
  };
}

function makeRadarSummary(
  overrides: Partial<RadarSummaryDTO> = {},
): RadarSummaryDTO {
  return {
    radar_id: "rad_burs",
    name: "Burs Radarı",
    description: "Lisansüstü burs ve hibe duyurularındaki kritik güncellemeler.",
    status: "active",
    enabled: true,
    batch_running: false,
    member_count: 2,
    unread_alert_count: 1,
    latest_brief_at: T_BRIEF,
    latest_brief_headline: "Yeni doktora bursu açıldı",
    created_at: "2026-12-01T08:00:00Z",
    updated_at: T_BRIEF,
    ...overrides,
  };
}

function makeFeedback(overrides: Partial<FeedbackDTO> = {}): FeedbackDTO {
  return {
    feedback_id: "fb_01",
    source_id: "src_burs",
    record_key: "BURS-2026-01",
    event_id: "evt_01",
    brief_id: "brf_01",
    vote: "up",
    note: null,
    created_at: T_BRIEF,
    updated_at: T_BRIEF,
    ...overrides,
  };
}

function makeBrief(overrides: Partial<BriefDTO> = {}): BriefDTO {
  return {
    brief_id: "brf_01",
    radar_id: "rad_burs",
    source_id: "src_burs",
    run_id: "run_02",
    status: "ok",
    headline: "Yeni doktora bursu açıldı ve başvuru tarihi uzatıldı",
    summary:
      "Üniversite Burs Duyuruları kaynağında iki önemli değişiklik tespit edildi.",
    items: [
      {
        source_id: "src_burs",
        record_key: "BURS-2026-01",
        event_id: "evt_01",
        title: "2026 Doktora Araştırma Bursu",
        priority: "high",
        score: 0.92,
        reason: "Yeni açılan yüksek tutarlı burs programı.",
        url: "https://ornek.edu.tr/burs/2026-01",
      },
      {
        source_id: "src_burs",
        record_key: "BURS-2026-02",
        event_id: "evt_02",
        title: "Güvensiz Bağlantılı Kayıt",
        priority: "medium",
        score: 0.64,
        reason: "Son başvuru tarihi 5 gün ertelendi.",
        url: "javascript:alert(1)",
      },
      {
        source_id: "src_burs",
        record_key: "BURS-2026-03",
        event_id: "evt_03",
        title: "Veri URL Kaydı",
        priority: "low",
        score: 0.25,
        reason: "Küçük metin düzeltmesi yapıldı.",
        url: "data:text/html,<b>bad</b>",
      },
    ],
    source_ids: ["src_burs"],
    change_event_ids: ["evt_01", "evt_02", "evt_03"],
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
    radar_id: "rad_burs",
    source_id: "src_burs",
    run_id: "run_02",
    severity: "high",
    title: "Burs Radarı: Yeni doktora bursu açıldı",
    body: "2026 Doktora Araştırma Bursu başvurulara açıldı.",
    links: [
      {
        source_id: "src_burs",
        record_key: "BURS-2026-01",
        label: "2026 Doktora Araştırma Bursu",
        url: "https://ornek.edu.tr/burs/2026-01",
      },
      {
        source_id: "src_burs",
        record_key: "BURS-BAD",
        label: "Kötü Amaçlı Bağlantı",
        url: "javascript:alert(1)",
      },
    ],
    probation_badge: null,
    read_at: null,
    created_at: T_ALERT_1,
    ...overrides,
  };
}

function makeRadarDetail(
  overrides: Partial<RadarDetailDTO> = {},
): RadarDetailDTO {
  const srcA = makeSourceSummary({
    source_id: "src_burs",
    name: "Üniversite Burs Duyuruları",
    radar_id: "rad_burs",
  });
  const srcB = makeSourceSummary({
    source_id: "src_tubitak",
    name: "TÜBİTAK Destek Çağrıları",
    radar_id: "rad_burs",
    graduation_state: "probation",
    probation_verified_runs: 1,
    probation_required_runs: 2,
    schedule_interval_s: 3600,
  });

  return {
    ...makeRadarSummary(),
    sources: [srcA, srcB],
    recent_briefs: [makeBrief({ source_ids: ["src_burs", "src_tubitak"] })],
    ...overrides,
  };
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("M3 Icons", () => {
  const M3_ICONS = [
    ["BellIcon", BellIcon],
    ["RadarIcon", RadarIcon],
    ["ThumbsUpIcon", ThumbsUpIcon],
    ["ThumbsDownIcon", ThumbsDownIcon],
    ["SparklesIcon", SparklesIcon],
    ["PauseIcon", PauseIcon],
    ["PlayIcon", PlayIcon],
  ] as const;

  it("renders all 7 M3 icons as decorative inline SVGs with aria-hidden and focusable=false", () => {
    for (const [name, IconComponent] of M3_ICONS) {
      const { container, unmount } = render(<IconComponent />);
      const svg = container.querySelector("svg");
      expect(svg, `${name} should render <svg>`).not.toBeNull();
      expect(svg).toHaveClass("i");
      expect(svg).toHaveAttribute("aria-hidden", "true");
      expect(svg).toHaveAttribute("focusable", "false");
      expect(svg).toHaveAttribute("viewBox", "0 0 24 24");
      expect(svg).toHaveAttribute("fill", "none");
      expect(svg).toHaveAttribute("stroke", "currentColor");
      expect(svg).toHaveAttribute("stroke-width", "1.5");
      expect(
        svg?.querySelectorAll("path, circle, polygon, line, polyline, rect")
          .length,
        `${name} should contain vector geometry`,
      ).toBeGreaterThan(0);
      expect(container.querySelector("[style]")).toBeNull();
      unmount();
    }
  });

  it("merges custom className on M3 icons", () => {
    const { container } = render(<RadarIcon className="radar-icon-accent" />);
    const svg = container.querySelector("svg");
    expect(svg).toHaveClass("i", "radar-icon-accent");
  });
});

describe("FeedbackControls", () => {
  it("submits vote on thumbs up/down click and hides note input until voted", () => {
    const onSubmit = vi.fn();
    const onDelete = vi.fn();

    const { container } = render(
      <FeedbackControls
        sourceId="src_burs"
        recordKey="BURS-2026-01"
        radarId="rad_burs"
        eventId="evt_01"
        briefId="brf_01"
        feedback={null}
        onSubmit={onSubmit}
        onDelete={onDelete}
      />,
    );

    const upBtn = screen.getByRole("button", { name: "İlgili" });
    const downBtn = screen.getByRole("button", { name: "İlgisiz" });
    expect(upBtn).toHaveAttribute("aria-pressed", "false");
    expect(downBtn).toHaveAttribute("aria-pressed", "false");
    expect(
      screen.queryByPlaceholderText("Kısa not (isteğe bağlı)…"),
    ).not.toBeInTheDocument();

    fireEvent.click(upBtn);
    expect(onSubmit).toHaveBeenCalledWith({
      source_id: "src_burs",
      record_key: "BURS-2026-01",
      vote: "up",
      note: null,
      event_id: "evt_01",
      brief_id: "brf_01",
    });

    fireEvent.click(downBtn);
    expect(onSubmit).toHaveBeenLastCalledWith({
      source_id: "src_burs",
      record_key: "BURS-2026-01",
      vote: "down",
      note: null,
      event_id: "evt_01",
      brief_id: "brf_01",
    });
    expect(onDelete).not.toHaveBeenCalled();

    assertCleanUiHygiene(container);
  });

  it("toggles off an active vote via onDelete and saves an optional note via onSubmit", () => {
    const onSubmit = vi.fn();
    const onDelete = vi.fn();
    const existing = makeFeedback({ vote: "up", note: "İlk not" });

    const { container } = render(
      <FeedbackControls
        sourceId="src_burs"
        recordKey="BURS-2026-01"
        eventId="evt_01"
        briefId="brf_01"
        feedback={existing}
        onSubmit={onSubmit}
        onDelete={onDelete}
      />,
    );

    const upBtn = screen.getByRole("button", { name: "İlgili" });
    const downBtn = screen.getByRole("button", { name: "İlgisiz" });
    expect(upBtn).toHaveAttribute("aria-pressed", "true");
    expect(downBtn).toHaveAttribute("aria-pressed", "false");

    // Clicking active vote toggles off via onDelete
    fireEvent.click(upBtn);
    expect(onDelete).toHaveBeenCalledWith("fb_01", "src_burs", "BURS-2026-01");
    expect(onSubmit).not.toHaveBeenCalled();

    // Editing and saving the optional note calls onSubmit with active vote
    expect(screen.queryByPlaceholderText("Kısa not (isteğe bağlı)…")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "İlk not" }));
    const noteInput = screen.getByPlaceholderText("Kısa not (isteğe bağlı)…");
    expect(noteInput).toHaveValue("İlk not");
    fireEvent.change(noteInput, { target: { value: "  Çok önemli burs  " } });
    fireEvent.click(screen.getByRole("button", { name: "Kaydet" }));

    expect(onSubmit).toHaveBeenCalledWith({
      source_id: "src_burs",
      record_key: "BURS-2026-01",
      vote: "up",
      note: "Çok önemli burs",
      event_id: "evt_01",
      brief_id: "brf_01",
    });

    // Switching vote to down preserves existing note
    fireEvent.click(downBtn);
    expect(onSubmit).toHaveBeenLastCalledWith({
      source_id: "src_burs",
      record_key: "BURS-2026-01",
      vote: "down",
      note: "Çok önemli burs",
      event_id: "evt_01",
      brief_id: "brf_01",
    });

    // Clearing note submits note: null
    fireEvent.click(document.querySelector(".feedback-note-open")!);
    fireEvent.change(screen.getByPlaceholderText("Kısa not (isteğe bağlı)…"), {
      target: { value: "   " },
    });
    fireEvent.click(screen.getByRole("button", { name: "Kaydet" }));
    expect(onSubmit).toHaveBeenLastCalledWith({
      source_id: "src_burs",
      record_key: "BURS-2026-01",
      vote: "up",
      note: null,
      event_id: "evt_01",
      brief_id: "brf_01",
    });

    assertCleanUiHygiene(container);
  });

  it("disables buttons and note editor when busy", () => {
    render(
      <FeedbackControls
        sourceId="src_burs"
        recordKey="BURS-2026-01"
        feedback={makeFeedback({ vote: "down" })}
        busy={true}
        onSubmit={vi.fn()}
        onDelete={vi.fn()}
      />,
    );

    expect(screen.getByRole("button", { name: "İlgili" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "İlgisiz" })).toBeDisabled();
    expect(document.querySelector(".feedback-note-open")).toBeDisabled();
  });

  it("syncs noteDraft across recordKey switches and external feedback.note updates, and rejects notes over 280 chars", () => {
    const onSubmit = vi.fn();
    const onDelete = vi.fn();

    const { rerender } = render(
      <FeedbackControls
        sourceId="src_burs"
        recordKey="BURS-1"
        feedback={makeFeedback({
          feedback_id: "fb_1",
          record_key: "BURS-1",
          note: "Birinci kayıt notu",
        })}
        onSubmit={onSubmit}
        onDelete={onDelete}
      />,
    );

    fireEvent.click(document.querySelector(".feedback-note-open")!);
    const input = screen.getByPlaceholderText("Kısa not (isteğe bağlı)…");
    expect(input).toHaveValue("Birinci kayıt notu");

    // External feedback.note update syncs input
    rerender(
      <FeedbackControls
        sourceId="src_burs"
        recordKey="BURS-1"
        feedback={makeFeedback({
          feedback_id: "fb_1",
          record_key: "BURS-1",
          note: "Sunucudan güncellenen not",
        })}
        onSubmit={onSubmit}
        onDelete={onDelete}
      />,
    );
    expect(input).toHaveValue("Sunucudan güncellenen not");

    // External feedback.note clear to null syncs input to empty
    rerender(
      <FeedbackControls
        sourceId="src_burs"
        recordKey="BURS-1"
        feedback={makeFeedback({
          feedback_id: "fb_1",
          record_key: "BURS-1",
          note: null,
        })}
        onSubmit={onSubmit}
        onDelete={onDelete}
      />,
    );
    expect(input).toHaveValue("");

    // Switching recordKey syncs noteDraft to new record's feedback note
    rerender(
      <FeedbackControls
        sourceId="src_burs"
        recordKey="BURS-2"
        feedback={makeFeedback({
          feedback_id: "fb_2",
          record_key: "BURS-2",
          note: "İkinci kayıt notu",
        })}
        onSubmit={onSubmit}
        onDelete={onDelete}
      />,
    );
    expect(input).toHaveValue("İkinci kayıt notu");

    // Submitting >280 chars displays Turkish validation error without calling onSubmit
    fireEvent.change(input, { target: { value: "a".repeat(281) } });
    fireEvent.click(screen.getByRole("button", { name: "Kaydet" }));
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Not en fazla 280 karakter olabilir.",
    );
    expect(onSubmit).not.toHaveBeenCalled();
  });
});

describe("BriefCard", () => {
  it("renders Model özeti provenance, probation badge, verified link only, and wired FeedbackControls", () => {
    const onSubmitFeedback = vi.fn();
    const onDeleteFeedback = vi.fn();
    const existingFeedback = makeFeedback({
      source_id: "src_burs",
      record_key: "BURS-2026-01",
      vote: "up",
    });

    const { container } = render(
      <BriefCard
        brief={makeBrief({ probation_badge: "Doğrulama 1/2" })}
        feedbackByKey={{
          [makeFeedbackKey("src_burs", "BURS-2026-01")]: existingFeedback,
        }}
        onSubmitFeedback={onSubmitFeedback}
        onDeleteFeedback={onDeleteFeedback}
        now={FIXED_NOW}
      />,
    );

    expect(screen.getByText("Model özeti")).toBeInTheDocument();
    expect(screen.getByText("Doğrulama 1/2")).toBeInTheDocument();
    expect(
      screen.getByText("Yeni doktora bursu açıldı ve başvuru tarihi uzatıldı"),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        "Üniversite Burs Duyuruları kaynağında iki önemli değişiklik tespit edildi.",
      ),
    ).toBeInTheDocument();

    // Turkish priority labels
    expect(screen.getByText("Yüksek")).toBeInTheDocument();
    expect(screen.getByText("Orta")).toBeInTheDocument();
    expect(screen.getByText("Düşük")).toBeInTheDocument();

    // Verified https link rendered safely; javascript: and data: links NOT rendered as <a>
    const links = screen.getAllByRole("link");
    expect(links).toHaveLength(1);
    expect(links[0]).toHaveAttribute(
      "href",
      "https://ornek.edu.tr/burs/2026-01",
    );
    expect(links[0]).toHaveAttribute("target", "_blank");
    expect(links[0]).toHaveAttribute("rel", "noopener noreferrer");

    expect(screen.getByText("Güvensiz Bağlantılı Kayıt")).toBeInTheDocument();
    expect(screen.getByText("Veri URL Kaydı")).toBeInTheDocument();

    // Nested FeedbackControls works: first item has active "up", second has inactive
    const itemEls = container.querySelectorAll(".brief-item");
    expect(itemEls).toHaveLength(3);

    const firstItem = itemEls[0] as HTMLElement;
    const firstUp = within(firstItem).getByRole("button", { name: "İlgili" });
    expect(firstUp).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(firstUp);
    expect(onDeleteFeedback).toHaveBeenCalledWith(
      "fb_01",
      "src_burs",
      "BURS-2026-01",
    );

    const secondItem = itemEls[1] as HTMLElement;
    fireEvent.click(within(secondItem).getByRole("button", { name: "İlgisiz" }));
    expect(onSubmitFeedback).toHaveBeenCalledWith({
      source_id: "src_burs",
      record_key: "BURS-2026-02",
      vote: "down",
      note: null,
      event_id: "evt_02",
      brief_id: "brf_01",
    });

    assertCleanUiHygiene(container);
  });

  it("renders Otomatik özet for fallback_host and calm pending state for pending briefs", () => {
    const { container, rerender } = render(
      <BriefCard
        brief={makeBrief({ status: "fallback_host", model_used: null })}
        now={FIXED_NOW}
      />,
    );

    expect(screen.getByText("Otomatik özet")).toBeInTheDocument();
    assertCleanUiHygiene(container);

    rerender(
      <BriefCard
        brief={makeBrief({
          status: "pending",
          headline: "",
          summary: "",
          items: [],
          model_used: null,
        })}
        now={FIXED_NOW}
      />,
    );

    expect(screen.getByText("Özet hazırlanıyor…")).toBeInTheDocument();
    expect(container.querySelector(".spin")).toBeNull();
    assertCleanUiHygiene(container);
  });

  it("caps rendered brief items at 15 and shows Turkish overflow count", () => {
    const manyItems = Array.from({ length: 18 }, (_, index) => ({
      source_id: "src_burs",
      record_key: `BURS-${index + 1}`,
      event_id: `evt_${index + 1}`,
      title: `Duyuru ${index + 1}`,
      priority: "low" as const,
      score: 0.4,
      reason: "Güncellendi.",
      url: null,
    }));

    const { container } = render(
      <BriefCard brief={makeBrief({ items: manyItems })} now={FIXED_NOW} />,
    );

    expect(container.querySelectorAll(".brief-item")).toHaveLength(15);
    expect(screen.getByText("+3 değişiklik daha")).toBeInTheDocument();
    assertCleanUiHygiene(container);
  });

  it("treats undefined source_id on group briefs identically to null for heading and source chips", () => {
    const radarBrief = makeBrief({
      radar_id: "rad_burs",
      source_ids: ["src_burs", "src_burs"],
    });
    delete radarBrief.source_id;

    const { container } = render(
      <BriefCard
        brief={radarBrief}
        sourceNamesById={{ src_burs: "Üniversite Burs Duyuruları" }}
        now={FIXED_NOW}
      />,
    );

    expect(screen.getByText("Grup Özeti")).toBeInTheDocument();
    expect(
      screen.getAllByText("Üniversite Burs Duyuruları").length,
    ).toBeGreaterThanOrEqual(1);
    assertCleanUiHygiene(container);
  });
});

describe("AlertsPanel", () => {
  it("renders unread count, severity badges, verified links only, read actions, filters, and cursor load-more", () => {
    const onFilterChange = vi.fn();
    const onMarkRead = vi.fn();
    const onMarkAllRead = vi.fn();
    const onLoadMore = vi.fn();
    const onOpenSource = vi.fn();

    const unreadAlert = makeAlert({
      alert_id: "alt_1",
      severity: "high",
      probation_badge: "Doğrulama 1/2",
      read_at: null,
    });
    const readAlert = makeAlert({
      alert_id: "alt_2",
      severity: "low",
      title: "Eski uyarı",
      body: "Önceden okunmuş değişiklik.",
      links: [
        {
          source_id: "src_burs",
          record_key: "BURS-DATA",
          label: "Veri Linki",
          url: "data:text/plain,bad",
        },
      ],
      read_at: T_ALERT_2,
      created_at: T_ALERT_2,
    });

    const { container } = render(
      <AlertsPanel
        alerts={[unreadAlert, readAlert]}
        unreadCount={2}
        radars={[makeRadarSummary()]}
        unreadOnly={false}
        radarFilter={null}
        nextCursor="cur_next_1"
        loadingMore={false}
        sourceNamesById={{ src_burs: "Üniversite Burs Duyuruları" }}
        onFilterChange={onFilterChange}
        onMarkRead={onMarkRead}
        onMarkAllRead={onMarkAllRead}
        onLoadMore={onLoadMore}
        onOpenSource={onOpenSource}
        now={FIXED_NOW}
      />,
    );

    expect(
      screen.getByRole("heading", { level: 1, name: "Uyarılar" }),
    ).toBeInTheDocument();
    expect(screen.getByText("2 okunmamış")).toBeInTheDocument();
    expect(screen.getByText("Yüksek")).toBeInTheDocument();
    expect(screen.getByText("Düşük")).toBeInTheDocument();
    expect(screen.getByText("Doğrulama 1/2")).toBeInTheDocument();

    // Closed rows show no links; the second one has nothing safe to show even when open
    const openers = container.querySelectorAll<HTMLElement>(".row-opener");
    expect(screen.queryByRole("link")).toBeNull();
    fireEvent.click(openers[1]!);
    expect(screen.queryByRole("link")).toBeNull();
    fireEvent.click(openers[0]!);
    expect(openers[0]).toHaveAttribute("aria-expanded", "true");
    expect(openers[1]).toHaveAttribute("aria-expanded", "false");

    // Only safe https:// link rendered as <a>; javascript: and data: links omitted
    const links = screen.getAllByRole("link");
    expect(links).toHaveLength(1);
    expect(links[0]).toHaveAttribute(
      "href",
      "https://ornek.edu.tr/burs/2026-01",
    );
    expect(links[0]).toHaveAttribute("target", "_blank");
    expect(links[0]).toHaveAttribute("rel", "noopener noreferrer");

    // Mark single unread alert read; already-read alert has muted label, not button
    const markReadBtns = screen.getAllByRole("button", { name: "Okundu" });
    expect(markReadBtns).toHaveLength(1);
    fireEvent.click(markReadBtns[0] as HTMLElement);
    expect(onMarkRead).toHaveBeenCalledWith("alt_1");

    // Mark all read
    const markAllBtn = screen.getByRole("button", {
      name: "Tümünü okundu yap",
    });
    expect(markAllBtn).toBeEnabled();
    fireEvent.click(markAllBtn);
    expect(onMarkAllRead).toHaveBeenCalledWith(null);

    // Filter segmented buttons
    const allFilterBtn = screen.getByRole("button", { name: "Tümü" });
    const unreadFilterBtn = screen.getByRole("button", { name: "Okunmamış" });
    expect(allFilterBtn).toHaveAttribute("aria-pressed", "true");
    expect(unreadFilterBtn).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(unreadFilterBtn);
    expect(onFilterChange).toHaveBeenCalledWith({ unreadOnly: true });

    // Radar filter select
    const radarSelect = screen.getByLabelText("Grup filtresi");
    fireEvent.change(radarSelect, { target: { value: "rad_burs" } });
    expect(onFilterChange).toHaveBeenCalledWith({ radarId: "rad_burs" });

    // Open source jump
    const openSourceBtns = screen.getAllByRole("button", {
      name: "Kaynağı aç",
    });
    fireEvent.click(openSourceBtns[0] as HTMLElement);
    expect(onOpenSource).toHaveBeenCalledWith("src_burs");

    // Load more pagination
    const loadMoreBtn = screen.getByRole("button", {
      name: "Daha fazla yükle",
    });
    fireEvent.click(loadMoreBtn);
    expect(onLoadMore).toHaveBeenCalledTimes(1);

    assertCleanUiHygiene(container);
  });

  it("renders calm Turkish empty states, disables mark-all when 0 unread, and shows loadingMore state", () => {
    const { container, rerender } = render(
      <AlertsPanel
        alerts={[]}
        unreadCount={0}
        radars={[]}
        unreadOnly={false}
        radarFilter={null}
        nextCursor={null}
        onFilterChange={vi.fn()}
        onMarkRead={vi.fn()}
        onMarkAllRead={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(screen.getByText(/Henüz uyarı yok/)).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Tümünü okundu yap" }),
    ).toBeDisabled();
    expect(
      screen.queryByRole("button", { name: "Daha fazla yükle" }),
    ).not.toBeInTheDocument();
    assertCleanUiHygiene(container);

    // Unread-only with no more pages -> calm final empty message, no load-more button
    rerender(
      <AlertsPanel
        alerts={[]}
        unreadCount={0}
        radars={[]}
        unreadOnly={true}
        radarFilter={null}
        nextCursor={null}
        onFilterChange={vi.fn()}
        onMarkRead={vi.fn()}
        onMarkAllRead={vi.fn()}
        onLoadMore={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(screen.getByText(/Okunmamış uyarı kalmadı/)).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Daha fazla yükle" }),
    ).not.toBeInTheDocument();
    assertCleanUiHygiene(container);

    // Unread-only with nextCursor present -> non-contradictory copy + disabled loading button
    rerender(
      <AlertsPanel
        alerts={[]}
        unreadCount={0}
        radars={[]}
        unreadOnly={true}
        radarFilter={null}
        nextCursor="cur_2"
        loadingMore={true}
        onFilterChange={vi.fn()}
        onMarkRead={vi.fn()}
        onMarkAllRead={vi.fn()}
        onLoadMore={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(
      screen.getByText(/Bu sayfada okunmamış uyarı kalmadı/),
    ).toBeInTheDocument();
    const loadingBtn = screen.getByRole("button", { name: "Yükleniyor…" });
    expect(loadingBtn).toBeDisabled();
    assertCleanUiHygiene(container);
  });

  it("isolates per-alert busy state without disabling sibling unread alerts and ignores double-clicks", async () => {
    let resolveFirst!: () => void;
    const onMarkRead = vi.fn(
      (alertId: string) =>
        new Promise<void>((resolve) => {
          if (alertId === "alt_1") {
            resolveFirst = resolve;
          } else {
            resolve();
          }
        }),
    );

    const alert1 = makeAlert({
      alert_id: "alt_1",
      title: "Birinci uyarı",
      read_at: null,
    });
    const alert2 = makeAlert({
      alert_id: "alt_2",
      title: "İkinci uyarı",
      read_at: null,
    });

    const { rerender } = render(
      <AlertsPanel
        alerts={[alert1, alert2]}
        unreadCount={2}
        radars={[]}
        unreadOnly={false}
        radarFilter={null}
        nextCursor={null}
        isMutating={false}
        onFilterChange={vi.fn()}
        onMarkRead={onMarkRead}
        onMarkAllRead={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    const cards = screen.getAllByRole("listitem");
    const firstBtn = within(cards[0] as HTMLElement).getByRole("button", {
      name: "Okundu",
      hidden: true,
    });
    const secondBtn = within(cards[1] as HTMLElement).getByRole("button", {
      name: "Okundu",
      hidden: true,
    });

    // Click alert 1 -> disabled + aria-busy="true", even when parent flips global isMutating=true
    fireEvent.click(firstBtn);
    rerender(
      <AlertsPanel
        alerts={[alert1, alert2]}
        unreadCount={2}
        radars={[]}
        unreadOnly={false}
        radarFilter={null}
        nextCursor={null}
        isMutating={true}
        onFilterChange={vi.fn()}
        onMarkRead={onMarkRead}
        onMarkAllRead={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(firstBtn).toBeDisabled();
    expect(firstBtn).toHaveAttribute("aria-busy", "true");
    expect(secondBtn).toBeEnabled();
    expect(secondBtn).toHaveAttribute("aria-busy", "false");
    expect(
      screen.getByRole("button", { name: "Tümünü okundu yap" }),
    ).toBeDisabled();

    // Double-click on alert 1 is ignored; clicking alert 2 works independently
    fireEvent.click(firstBtn);
    fireEvent.click(secondBtn);
    expect(onMarkRead).toHaveBeenCalledTimes(2);
    expect(onMarkRead).toHaveBeenNthCalledWith(1, "alt_1");
    expect(onMarkRead).toHaveBeenNthCalledWith(2, "alt_2");

    resolveFirst();
    await waitFor(() => {
      expect(firstBtn).toHaveAttribute("aria-busy", "false");
    });
  });
});

describe("ScheduleBar", () => {
  it("updates schedule_enabled, interval, notify_on_gone, and group membership (including detach to null)", () => {
    const onUpdateSchedule = vi.fn();
    const radars = [
      makeRadarSummary({ radar_id: "rad_burs", name: "Burs Radarı" }),
      makeRadarSummary({
        radar_id: "rad_ihale",
        name: "İhale Radarı",
        status: "paused",
      }),
    ];

    const { container } = render(
      <ScheduleBar
        source={makeSourceDetail({
          source_id: "src_burs",
          schedule_enabled: true,
          schedule_interval_s: 1200,
          notify_on_gone: false,
          radar_id: "rad_burs",
          next_run_at: T_NEXT_RUN,
          consecutive_fetch_errors: 2,
        })}
        radars={radars}
        onUpdateSchedule={onUpdateSchedule}
        now={FIXED_NOW}
      />,
    );

    // Relative schedule & backoff notice
    expect(screen.getByText(/15 dk sonra/)).toBeInTheDocument();
    expect(screen.getByText(/2 erişim hatası/)).toBeInTheDocument();

    // Custom 1200s interval preserved in <select>
    const intervalSelect = screen.getByLabelText(
      "Kontrol aralığı",
    ) as HTMLSelectElement;
    expect(intervalSelect.value).toBe("1200");
    expect(
      within(intervalSelect).getByRole("option", { name: "Her 20 dakika" }),
    ).toBeInTheDocument();

    // Toggle automatic schedule
    fireEvent.click(screen.getByLabelText("Otomatik kontrol"));
    expect(onUpdateSchedule).toHaveBeenCalledWith("src_burs", {
      schedule_enabled: false,
    });

    // Change interval
    fireEvent.change(intervalSelect, { target: { value: "3600" } });
    expect(onUpdateSchedule).toHaveBeenCalledWith("src_burs", {
      schedule_interval_s: 3600,
    });

    // Toggle notify_on_gone
    fireEvent.click(screen.getByLabelText("Kaldırılan kayıtları bildir"));
    expect(onUpdateSchedule).toHaveBeenCalledWith("src_burs", {
      notify_on_gone: true,
    });

    // Detach from radar -> radar_id: null
    const radarSelect = screen.getByLabelText("Group");
    fireEvent.change(radarSelect, { target: { value: "" } });
    expect(onUpdateSchedule).toHaveBeenCalledWith("src_burs", {
      radar_id: null,
    });

    // Attach to another radar
    fireEvent.change(radarSelect, { target: { value: "rad_ihale" } });
    expect(onUpdateSchedule).toHaveBeenCalledWith("src_burs", {
      radar_id: "rad_ihale",
    });

    assertCleanUiHygiene(container);
  });

  it("shows Duraklatıldı for paused parent Grup, Dikkat gerekiyor for needs_attention, and error alert", () => {
    const pausedRadar = makeRadarSummary({
      radar_id: "rad_paused",
      name: "Duraklatılmış Grup",
      status: "paused",
    });

    const { container, rerender } = render(
      <ScheduleBar
        source={makeSourceDetail({
          schedule_enabled: true,
          radar_id: "rad_paused",
        })}
        radars={[pausedRadar]}
        error="İlgili grupta toplu kontrol sürerken grup üyeliği değiştirilemez"
        onUpdateSchedule={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(screen.getByText("Duraklatıldı")).toBeInTheDocument();
    expect(screen.getByRole("alert")).toHaveTextContent(
      "İlgili grupta toplu kontrol sürerken grup üyeliği değiştirilemez",
    );
    assertCleanUiHygiene(container);

    rerender(
      <ScheduleBar
        source={makeSourceDetail({
          schedule_enabled: true,
          health_state: "needs_attention",
          radar_id: null,
        })}
        radars={[pausedRadar]}
        onUpdateSchedule={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(screen.getByText(/^İlgilenmeniz gerekiyor/)).toBeInTheDocument();
    assertCleanUiHygiene(container);
  });

  it("starts default presets at 300s, preserves custom 60s interval, handles exploring state and enabled=false parent group", () => {
    const disabledRadar = makeRadarSummary({
      radar_id: "rad_disabled",
      name: "Devre Dışı Grup",
      status: "active",
      enabled: false,
    });

    const { container, rerender } = render(
      <ScheduleBar
        source={makeSourceDetail({
          schedule_enabled: true,
          schedule_interval_s: 1800,
          radar_id: "rad_disabled",
        })}
        radars={[disabledRadar]}
        onUpdateSchedule={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    const intervalSelect = screen.getByLabelText("Kontrol aralığı");
    // Default presets start at 300s (Her 5 dakika), no default 60s option
    expect(
      within(intervalSelect).queryByRole("option", { name: "Her 1 dakika" }),
    ).not.toBeInTheDocument();
    expect(
      within(intervalSelect).getByRole("option", { name: "Her 5 dakika" }),
    ).toBeInTheDocument();
    // Parent radar with enabled=false is treated as paused
    expect(screen.getByText("Duraklatıldı")).toBeInTheDocument();
    assertCleanUiHygiene(container);

    // Custom 60s interval on an existing source is dynamically preserved, and exploring state shows İnceleme bekleniyor
    rerender(
      <ScheduleBar
        source={makeSourceDetail({
          schedule_enabled: true,
          schedule_interval_s: 60,
          graduation_state: "exploring",
          radar_id: null,
        })}
        radars={[disabledRadar]}
        onUpdateSchedule={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(
      within(screen.getByLabelText("Kontrol aralığı")).getByRole("option", {
        name: "Her 1 dakika",
      }),
    ).toBeInTheDocument();
    expect(screen.getByText("İnceleme bekleniyor")).toBeInTheDocument();
    assertCleanUiHygiene(container);
  });
});

const pickAction = (name: string): void => {
  fireEvent.click(screen.getByRole("button", { name: "Diğer işlemler" }));
  fireEvent.click(screen.getByRole("button", { name }));
};

describe("RadarWorkspace", () => {
  it("validates and submits Create Group form with member source checkboxes", async () => {
    const onCreate = vi.fn().mockResolvedValue(makeRadarDetail());
    const onCancel = vi.fn();

    const sources = [
      makeSourceSummary({
        source_id: "src_burs",
        name: "Üniversite Burs Duyuruları",
      }),
      makeSourceSummary({
        source_id: "src_tubitak",
        name: "TÜBİTAK Destek Çağrıları",
      }),
    ];

    const { container } = render(
      <RadarWorkspace
        mode="create"
        sources={sources}
        onCreate={onCreate}
        onCancel={onCancel}
      />,
    );

    // Empty name triggers validation error
    fireEvent.click(screen.getByRole("button", { name: "Grubu oluştur" }));
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Grup adı boş bırakılamaz.",
    );
    expect(onCreate).not.toHaveBeenCalled();

    // Fill name, description, and check both sources
    fireEvent.change(screen.getByLabelText("Grup adı"), {
      target: { value: "  Akademik Burslar  " },
    });
    fireEvent.change(screen.getByLabelText("Kısa açıklama (isteğe bağlı)"), {
      target: { value: "  Doktora burs tutarları ve son tarihler.  " },
    });
    fireEvent.click(screen.getByLabelText("Üniversite Burs Duyuruları"));
    fireEvent.click(screen.getByLabelText("TÜBİTAK Destek Çağrıları"));

    fireEvent.click(screen.getByRole("button", { name: "Grubu oluştur" }));

    await waitFor(() => {
      expect(onCreate).toHaveBeenCalledWith({
        name: "Akademik Burslar",
        description: "Doktora burs tutarları ve son tarihler.",
        source_ids: ["src_burs", "src_tubitak"],
      });
    });

    fireEvent.click(screen.getByRole("button", { name: "Vazgeç" }));
    expect(onCancel).toHaveBeenCalledTimes(1);

    assertCleanUiHygiene(container);
  });

  it("supports detail actions: trigger run, pause/resume, inline edit, two-step D3 delete, member click, and BriefCards", async () => {
    const onTriggerRun = vi.fn();
    const onUpdate = vi.fn().mockResolvedValue(makeRadarDetail());
    const onDelete = vi.fn().mockResolvedValue(true);
    const onSelectSource = vi.fn();
    const onSubmitFeedback = vi.fn();
    const onDeleteFeedback = vi.fn();

    const extraSource = makeSourceSummary({
      source_id: "src_yok",
      name: "YÖK Duyuruları",
      radar_id: null,
    });
    const detail = makeRadarDetail();

    const { container, rerender } = render(
      <RadarWorkspace
        mode="detail"
        radar={detail}
        allSources={[...detail.sources, extraSource]}
        notice="Kontrol başlatıldı"
        feedbackByKey={{}}
        onTriggerRun={onTriggerRun}
        onUpdate={onUpdate}
        onDelete={onDelete}
        onSelectSource={onSelectSource}
        onSubmitFeedback={onSubmitFeedback}
        onDeleteFeedback={onDeleteFeedback}
        now={FIXED_NOW}
      />,
    );

    expect(
      screen.getByRole("heading", { level: 1, name: "Burs Radarı" }),
    ).toBeInTheDocument();
    expect(screen.getByText("Aktif")).toBeInTheDocument();
    expect(screen.getByRole("status")).toHaveTextContent("Kontrol başlatıldı");

    // Primary batch run button
    fireEvent.click(screen.getByRole("button", { name: "Şimdi kontrol et" }));
    expect(onTriggerRun).toHaveBeenCalledWith("rad_burs");

    // Pause toggle
    pickAction("Duraklat");
    expect(onUpdate).toHaveBeenCalledWith("rad_burs", { status: "paused" });

    // Recent BriefCard rendered with multi-source chip click and FeedbackControls
    const briefsRegion = screen.getByRole("region", {
      name: "Grup Özetleri",
    });
    expect(
      within(briefsRegion).getByText(
        "Yeni doktora bursu açıldı ve başvuru tarihi uzatıldı",
      ),
    ).toBeInTheDocument();
    fireEvent.click(
      within(briefsRegion).getByRole("button", {
        name: "Üniversite Burs Duyuruları",
      }),
    );
    expect(onSelectSource).toHaveBeenLastCalledWith("src_burs");

    // Inline Edit flow
    pickAction("Düzenle");
    fireEvent.change(screen.getByLabelText("Grup adı"), {
      target: { value: "Güncel Burs Radarı" },
    });
    fireEvent.click(screen.getByLabelText("YÖK Duyuruları"));
    fireEvent.click(screen.getByRole("button", { name: "Kaydet" }));

    await waitFor(() => {
      expect(onUpdate).toHaveBeenCalledWith("rad_burs", {
        name: "Güncel Burs Radarı",
        description:
          "Lisansüstü burs ve hibe duyurularındaki kritik güncellemeler.",
        source_ids: ["src_burs", "src_tubitak", "src_yok"],
      });
    });

    // Two-step D3 Delete confirmation
    pickAction("Sil");
    expect(onDelete).not.toHaveBeenCalled();

    const confirmRegion = screen.getByRole("region", {
      name: "Grup silme onayı",
    });
    expect(confirmRegion).toHaveTextContent(
      "Bu grup ve gruba bağlı özetler ile uyarılar silinir. Bağlı kaynaklar ve kayıtlar korunur, yalnızca bağımsız kaynak hâline gelir.",
    );

    // Cancel step 2 keeps radar intact
    fireEvent.click(within(confirmRegion).getByRole("button", { name: "Vazgeç" }));
    expect(onDelete).not.toHaveBeenCalled();
    expect(
      screen.queryByRole("region", { name: "Grup silme onayı" }),
    ).not.toBeInTheDocument();

    // Confirm step 2 calls onDelete
    pickAction("Sil");
    fireEvent.click(screen.getByRole("button", { name: "Grubu sil" }));
    await waitFor(() => {
      expect(onDelete).toHaveBeenCalledWith("rad_burs");
    });

    assertCleanUiHygiene(container);

    // Paused + batch_running + empty members/briefs state
    rerender(
      <RadarWorkspace
        mode="detail"
        radar={makeRadarDetail({
          status: "paused",
          enabled: false,
          batch_running: true,
          sources: [],
          recent_briefs: [],
        })}
        allSources={[extraSource]}
        onTriggerRun={onTriggerRun}
        onUpdate={onUpdate}
        onDelete={onDelete}
        onSelectSource={onSelectSource}
        now={FIXED_NOW}
      />,
    );

    expect(screen.getByText("Duraklatıldı")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Kontrol sürüyor…" }),
    ).toBeDisabled();
    expect(screen.getByText(/Bu gruba henüz kaynak bağlanmadı/)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Diğer işlemler" }));
    expect(screen.getByRole("button", { name: "Devam et" })).toBeDisabled();
    fireEvent.click(screen.getByRole("button", { name: "Diğer işlemler" }));

    // Opening inline edit while batch_running disables Kaydet with calm notice
    pickAction("Düzenle");
    expect(screen.getByRole("button", { name: "Kaydet" })).toBeDisabled();
    expect(
      screen.getByText("Toplu kontrol sürerken grup ayarları değiştirilemez."),
    ).toBeInTheDocument();

    assertCleanUiHygiene(container);
  });

  it("resumes a paused Group when not batch_running", () => {
    const onUpdate = vi.fn();

    render(
      <RadarWorkspace
        mode="detail"
        radar={makeRadarDetail({
          status: "paused",
          enabled: false,
          batch_running: false,
        })}
        allSources={[]}
        onTriggerRun={vi.fn()}
        onUpdate={onUpdate}
        onDelete={vi.fn()}
        onSelectSource={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    pickAction("Devam et");
    expect(onUpdate).toHaveBeenCalledWith("rad_burs", { status: "active" });
  });

  it("remounts cleanly on Radar switch (zero flash/cross-radar async race) and treats enabled=false as Duraklatıldı", async () => {
    let resolveRadarAUpdate!: (value: RadarDetailDTO) => void;
    const onUpdate = vi.fn(
      (radarId: string) =>
        new Promise<RadarDetailDTO>((resolve) => {
          if (radarId === "rad_a") {
            resolveRadarAUpdate = resolve;
          } else {
            resolve(radarB);
          }
        }),
    );

    const radarA = makeRadarDetail({
      radar_id: "rad_a",
      name: "Group A",
      status: "active",
      enabled: true,
    });
    const radarB = makeRadarDetail({
      radar_id: "rad_b",
      name: "Group B",
      status: "active",
      enabled: false,
      sources: [],
      recent_briefs: [],
    });

    const { rerender } = render(
      <RadarWorkspace
        mode="detail"
        radar={radarA}
        allSources={radarA.sources}
        onTriggerRun={vi.fn()}
        onUpdate={onUpdate}
        onDelete={vi.fn()}
        onSelectSource={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    // Open edit mode on Radar A and start an in-flight update (also tests double-submit guard)
    pickAction("Düzenle");
    fireEvent.change(screen.getByLabelText("Grup adı"), {
      target: { value: "Grup A Yeni" },
    });
    const saveBtnA = screen.getByRole("button", { name: "Kaydet" });
    fireEvent.click(saveBtnA);
    expect(saveBtnA).toBeDisabled();
    fireEvent.click(saveBtnA);
    expect(onUpdate).toHaveBeenCalledTimes(1);

    // Switch to Radar B while Radar A's edit is still in flight
    rerender(
      <RadarWorkspace
        mode="detail"
        radar={radarB}
        allSources={radarA.sources}
        onTriggerRun={vi.fn()}
        onUpdate={onUpdate}
        onDelete={vi.fn()}
        onSelectSource={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    // Edit form is immediately closed on Radar B, and enabled=false shows Duraklatıldı + Devam et
    expect(screen.queryByLabelText("Grup adı")).not.toBeInTheDocument();
    expect(screen.getByText("Duraklatıldı")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Diğer işlemler" }));
    expect(screen.getByRole("button", { name: "Devam et" })).toBeEnabled();
    fireEvent.click(screen.getByRole("button", { name: "Diğer işlemler" }));

    // Open edit mode on Radar B, then resolve Radar A's stale in-flight update
    pickAction("Düzenle");
    expect(screen.getByLabelText("Grup adı")).toHaveValue("Group B");

    resolveRadarAUpdate(radarA);
    await Promise.resolve();

    // Radar B's edit form MUST remain open and unaffected by Radar A's late settlement
    expect(screen.getByLabelText("Grup adı")).toHaveValue("Group B");

    // Open delete confirm on Radar B and switch back to Radar A -> delete confirm resets synchronously
    pickAction("Sil");
    expect(
      screen.getByRole("region", { name: "Grup silme onayı" }),
    ).toBeInTheDocument();

    rerender(
      <RadarWorkspace
        mode="detail"
        radar={radarA}
        allSources={radarA.sources}
        onTriggerRun={vi.fn()}
        onUpdate={onUpdate}
        onDelete={vi.fn()}
        onSelectSource={vi.fn()}
        now={FIXED_NOW}
      />,
    );
    expect(
      screen.queryByRole("region", { name: "Grup silme onayı" }),
    ).not.toBeInTheDocument();
  });

  it("renders M4a-2 member health labels consistently via recordView (confirmed_drift, repairing, probation) (p7)", () => {
    const memberSources = [
      makeSourceSummary({
        source_id: "src_drift",
        name: "Kayma Kaynağı",
        health_state: "confirmed_drift",
        is_stale: true,
      }),
      makeSourceSummary({
        source_id: "src_rep",
        name: "Onarılan Kaynak",
        health_state: "repairing",
        is_stale: true,
      }),
      makeSourceSummary({
        source_id: "src_prob",
        name: "İzlemedeki Kaynak",
        health_state: "probation",
        is_stale: true,
      }),
    ];
    const radarDetail = makeRadarDetail({
      radar_id: "rad_health",
      name: "Sağlık Radarı",
      sources: memberSources,
    });

    const { container } = render(
      <RadarWorkspace
        mode="detail"
        radar={radarDetail}
        allSources={memberSources}
        onTriggerRun={vi.fn()}
        onUpdate={vi.fn()}
        onDelete={vi.fn()}
        onSelectSource={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(screen.getByText("Kayma doğrulandı")).toBeInTheDocument();
    expect(screen.getByText("Onarılıyor")).toBeInTheDocument();
    expect(screen.getByText("İzlemede")).toBeInTheDocument();
    expect(container.textContent).not.toMatch(
      /\b(confirmed_drift|repairing|probation)\b/i,
    );
    assertCleanUiHygiene(container);
  });
});
