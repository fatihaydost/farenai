import "@testing-library/jest-dom/vitest";

import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type { ConnectionStatus } from "../api/sseClient";
import { formatTimestampTr } from "../lib/format";
import {
  deriveSourceOperationalState,
  type ChangeEventDTO,
  type RecordSchema,
  type SourceDetailDTO,
} from "../lib/recordView";
import { SourceHeader } from "./SourceHeader";
import { StateBanner } from "./StateBanner";

const FIXTURE_SCHEMA: RecordSchema = {
  fields: [
    { name: "id", type: "str", required: true, track_changes: true },
    { name: "title", type: "str", required: true, track_changes: true },
    { name: "deadline", type: "date", required: false, track_changes: true },
    { name: "stipend", type: "int", required: false, track_changes: true },
    { name: "url", type: "url", required: false, track_changes: true },
  ],
};

const FIXED_NOW = new Date("2026-12-10T11:00:00Z");

function makeSourceDetail(
  overrides: Partial<SourceDetailDTO> = {},
): SourceDetailDTO {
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
    last_error_message: null,
    record_key: ["id"],
    record_schema: FIXTURE_SCHEMA,
    schema_locked: true,
    latest_run_summary: null,
    latest_probation_failure: null,
    repair_attempts_for_incident: 0,
    latest_repair_attempt: null,
    ...overrides,
  };
}

function makeChangeEvent(
  overrides: Partial<ChangeEventDTO> = {},
): ChangeEventDTO {
  return {
    event_id: "evt_01",
    source_id: "src_burs",
    run_id: "run_01",
    record_key: null,
    kind: "incident",
    changed_fields: [],
    before: null,
    after: { reason: "key_drift" },
    quarantined: true,
    created_at: "2026-12-10T10:15:00Z",
    ...overrides,
  };
}

function deriveState(
  detail: SourceDetailDTO,
  events: readonly ChangeEventDTO[] = [],
  sseStatus: ConnectionStatus = "connected",
) {
  return deriveSourceOperationalState(detail, events, sseStatus);
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("SourceHeader", () => {
  it("renders source heading, safe clickable seed_url, formatted last_run_at, healthy indicator, and primary CTA", () => {
    const detail = makeSourceDetail();
    const state = deriveState(detail);
    const onTriggerRun = vi.fn();

    const { container } = render(
      <SourceHeader
        detail={detail}
        operationalState={state}
        isRunning={false}
        onTriggerRun={onTriggerRun}
        now={FIXED_NOW}
      />,
    );

    const head = container.querySelector(".page-head");
    expect(head).not.toBeNull();
    expect(head?.querySelector(".grow")).not.toBeNull();

    const heading = screen.getByRole("heading", { level: 1, name: "Burs duyuruları" });
    expect(heading).toBeInTheDocument();

    const seedLink = screen.getByRole("link", { name: "127.0.0.1:8765/announcements" });
    expect(seedLink).toHaveAttribute("href", "http://127.0.0.1:8765/announcements");
    expect(seedLink).toHaveAttribute("target", "_blank");
    expect(seedLink).toHaveAttribute("rel", "noopener noreferrer");

    const timeEl = container.querySelector("time");
    expect(timeEl).not.toBeNull();
    expect(timeEl).toHaveAttribute("datetime", "2026-12-10T09:42:00Z");
    expect(timeEl).toHaveTextContent(formatTimestampTr("2026-12-10T09:42:00Z", FIXED_NOW));
    expect(container.querySelector(".meta")).toHaveTextContent("Son kontrol");

    const okBadge = container.querySelector(".st.ok");
    expect(okBadge).not.toBeNull();
    expect(okBadge?.querySelector("svg.i")).not.toBeNull();
    expect(okBadge).toHaveTextContent("Sağlıklı");
    expect(container.querySelector(".st.warn")).toBeNull();
    expect(container.querySelector(".st.bad")).toBeNull();

    const cta = screen.getByRole("button", { name: "Şimdi kontrol et" });
    expect(cta).toHaveClass("btn", "primary");
    expect(cta).toHaveAttribute("type", "button");
    expect(cta).not.toBeDisabled();
    expect(cta).toHaveAttribute("aria-busy", "false");
    expect(cta.querySelector("svg.i")).not.toBeNull();
    expect(cta.querySelector("svg.i")).not.toHaveClass("spin");

    fireEvent.click(cta);
    expect(onTriggerRun).toHaveBeenCalledTimes(1);
    expect(container.querySelectorAll("[style]")).toHaveLength(0);
  });

  it("falls back to plain text span when seed_url uses a non-http(s) scheme", () => {
    for (const unsafeUrl of [
      "javascript:alert(1)",
      "data:text/html,<script>alert(1)</script>",
      "ftp://example.com/list",
    ]) {
      const detail = makeSourceDetail({ seed_url: unsafeUrl });
      const { container, unmount } = render(
        <SourceHeader
          detail={detail}
          operationalState={deriveState(detail)}
          isRunning={false}
          onTriggerRun={vi.fn()}
          now={FIXED_NOW}
        />,
      );

      expect(screen.queryByRole("link")).toBeNull();
      const meta = container.querySelector(".meta");
      expect(meta).not.toBeNull();
      expect(meta?.querySelector("a")).toBeNull();
      expect(meta).toHaveTextContent(unsafeUrl);
      unmount();
    }
  });

  it("shows busy disabled CTA with spinning icon while a run is in flight", () => {
    const detail = makeSourceDetail();
    const onTriggerRun = vi.fn();

    render(
      <SourceHeader
        detail={detail}
        operationalState={deriveState(detail)}
        isRunning={true}
        onTriggerRun={onTriggerRun}
        now={FIXED_NOW}
      />,
    );

    const cta = screen.getByRole("button", { name: "Kontrol ediliyor…" });
    expect(cta).toBeDisabled();
    expect(cta).toHaveAttribute("aria-busy", "true");
    expect(cta.querySelector("svg.i")).toHaveClass("spin");

    fireEvent.click(cta);
    expect(onTriggerRun).not.toHaveBeenCalled();
  });

  it("renders pre-first-run metadata ('Henüz kontrol edilmedi') without a premature health badge", () => {
    const detail = makeSourceDetail({
      baseline_established: false,
      active_record_count: 0,
      last_run_at: null,
      last_healthy_at: null,
      last_run_status: null,
      health_state: "healthy",
    });

    const { container } = render(
      <SourceHeader
        detail={detail}
        operationalState={deriveState(detail)}
        isRunning={false}
        onTriggerRun={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(container.querySelector(".meta")).toHaveTextContent("Henüz kontrol edilmedi");
    expect(container.querySelector("time")).toBeNull();
    expect(container.querySelector(".st")).toBeNull();
  });

  it("preserves Sağlıklı beside Kontrol başarısız for both fetch_error and interrupted runs (n2)", () => {
    for (const runStatus of ["fetch_error", "interrupted"] as const) {
      const detail = makeSourceDetail({
        health_state: "healthy",
        is_stale: false,
        last_run_status: runStatus,
        last_error_message:
          runStatus === "fetch_error"
            ? "HTTP 503 Service Unavailable"
            : "sandbox_unavailable: Docker daemon offline",
      });

      const { container, unmount } = render(
        <SourceHeader
          detail={detail}
          operationalState={deriveState(detail)}
          isRunning={false}
          onTriggerRun={vi.fn()}
          now={FIXED_NOW}
        />,
      );

      const warnBadge = container.querySelector(".st.warn");
      const okBadge = container.querySelector(".st.ok");

      expect(warnBadge).not.toBeNull();
      expect(warnBadge?.querySelector("svg.i")).not.toBeNull();
      expect(warnBadge).toHaveTextContent("Kontrol başarısız");

      expect(okBadge).not.toBeNull();
      expect(okBadge?.querySelector("svg.i")).not.toBeNull();
      expect(okBadge).toHaveTextContent("Sağlıklı");

      unmount();
    }
  });

  it("shows Şüpheli + Bayat when suspect and stale, and omits Bayat when not stale", () => {
    const staleDetail = makeSourceDetail({
      health_state: "suspect",
      is_stale: true,
      consecutive_suspect_runs: 2,
      last_run_status: "quarantined",
    });

    const { container, rerender } = render(
      <SourceHeader
        detail={staleDetail}
        operationalState={deriveState(staleDetail)}
        isRunning={false}
        onTriggerRun={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    const warnBadges = Array.from(container.querySelectorAll(".st.warn"));
    expect(warnBadges).toHaveLength(2);
    expect(warnBadges[0]).toHaveTextContent("Şüpheli");
    expect(warnBadges[0]?.querySelector("svg.i")).not.toBeNull();
    expect(warnBadges[1]).toHaveTextContent("Bayat");
    expect(warnBadges[1]?.querySelector("svg.i")).not.toBeNull();

    const freshSuspect = makeSourceDetail({
      health_state: "suspect",
      is_stale: false,
      consecutive_suspect_runs: 1,
      last_run_status: "quarantined",
    });
    rerender(
      <SourceHeader
        detail={freshSuspect}
        operationalState={deriveState(freshSuspect)}
        isRunning={false}
        onTriggerRun={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    const freshBadges = Array.from(container.querySelectorAll(".st.warn"));
    expect(freshBadges).toHaveLength(1);
    expect(freshBadges[0]).toHaveTextContent("Şüpheli");
  });

  it("shows İlgilenmeniz gerekiyor with octagon icon and Bayat only when needs_attention is stale", () => {
    const staleDetail = makeSourceDetail({
      health_state: "needs_attention",
      is_stale: true,
      consecutive_suspect_runs: 3,
      last_run_status: "needs_attention",
    });

    const { container, rerender } = render(
      <SourceHeader
        detail={staleDetail}
        operationalState={deriveState(staleDetail)}
        isRunning={false}
        onTriggerRun={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    const badBadge = container.querySelector(".st.bad");
    expect(badBadge).not.toBeNull();
    expect(badBadge?.querySelector("svg.i polygon")).not.toBeNull();
    expect(badBadge).toHaveTextContent("İlgilenmeniz gerekiyor");

    const staleBadge = container.querySelector(".st.warn");
    expect(staleBadge).not.toBeNull();
    expect(staleBadge).toHaveTextContent("Bayat");

    const nonStaleDetail = makeSourceDetail({
      health_state: "needs_attention",
      is_stale: false,
      consecutive_suspect_runs: 3,
      last_run_status: "needs_attention",
    });
    rerender(
      <SourceHeader
        detail={nonStaleDetail}
        operationalState={deriveState(nonStaleDetail)}
        isRunning={false}
        onTriggerRun={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(container.querySelector(".st.bad")).toHaveTextContent("İlgilenmeniz gerekiyor");
    expect(container.querySelector(".st.warn")).toBeNull();
  });

  it("renders future health states (confirmed_drift, repairing, probation) with AlertTriangleIcon and Turkish labels", () => {
    const cases = [
      ["confirmed_drift", "Kayma doğrulandı"],
      ["repairing", "Onarılıyor"],
      ["probation", "İzlemede"],
    ] as const;

    for (const [healthState, expectedLabel] of cases) {
      const detail = makeSourceDetail({
        health_state: healthState,
        is_stale: false,
      });

      const { container, unmount } = render(
        <SourceHeader
          detail={detail}
          operationalState={deriveState(detail)}
          isRunning={false}
          onTriggerRun={vi.fn()}
          now={FIXED_NOW}
        />,
      );

      const warnBadge = container.querySelector(".st.warn");
      expect(warnBadge).not.toBeNull();
      expect(warnBadge?.querySelector("svg.i")).not.toBeNull();
      expect(warnBadge).toHaveTextContent(expectedLabel);
      unmount();
    }
  });

  it("renders orthogonal graduation badge for probation (including pre-first-run) and keeps Şimdi kontrol et visible", () => {
    const preRunProbation = makeSourceDetail({
      extractor_kind: "code",
      graduation_state: "probation",
      probation_verified_runs: 0,
      probation_required_runs: 2,
      baseline_established: false,
      active_record_count: 0,
      last_run_at: null,
      last_healthy_at: null,
      last_run_status: null,
    });

    const { container, rerender } = render(
      <SourceHeader
        detail={preRunProbation}
        operationalState={deriveState(preRunProbation)}
        isRunning={false}
        onTriggerRun={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    const preBadge = container.querySelector('[data-graduation-badge="probation"]');
    expect(preBadge).not.toBeNull();
    expect(preBadge).toHaveClass("num");
    expect(preBadge?.querySelector("svg.i")).not.toBeNull();
    expect(preBadge).toHaveTextContent("Doğrulama 0/2");
    expect(
      screen.getByRole("button", { name: "Şimdi kontrol et" }),
    ).toBeInTheDocument();

    const activeProbation = makeSourceDetail({
      extractor_kind: "code",
      graduation_state: "probation",
      probation_verified_runs: 1,
      probation_required_runs: 2,
    });
    rerender(
      <SourceHeader
        detail={activeProbation}
        operationalState={deriveState(activeProbation)}
        isRunning={false}
        onTriggerRun={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(
      container.querySelector('[data-graduation-badge="probation"]'),
    ).toHaveTextContent("Doğrulama 1/2");
    expect(container.querySelector(".st.ok")).toHaveTextContent("Sağlıklı");
  });

  it("renders Yapay zekâsız ($0) strictly when scripted AND extractor_kind === 'code' (D2)", () => {
    const codeScripted = makeSourceDetail({
      extractor_kind: "code",
      graduation_state: "scripted",
    });

    const { container, rerender } = render(
      <SourceHeader
        detail={codeScripted}
        operationalState={deriveState(codeScripted)}
        isRunning={false}
        onTriggerRun={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    const badge = container.querySelector('[data-graduation-badge="scripted"]');
    expect(badge).not.toBeNull();
    expect(badge?.querySelector("svg.i")).not.toBeNull();
    expect(badge).toHaveTextContent("Yapay zekâsız ($0)");
    expect(container.querySelector(".st.ok")).toHaveTextContent("Sağlıklı");

    const builtinScripted = makeSourceDetail({
      extractor_kind: "builtin",
      graduation_state: "scripted",
    });
    rerender(
      <SourceHeader
        detail={builtinScripted}
        operationalState={deriveState(builtinScripted)}
        isRunning={false}
        onTriggerRun={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(container.querySelector("[data-graduation-badge]")).toBeNull();
    expect(container.textContent).not.toContain("Yapay zekâsız ($0)");
  });

  it("hides Şimdi kontrol et across ALL exploring sub-states (C5) and shows localized graduation badges", () => {
    const cases: ReadonlyArray<{
      readonly detail: SourceDetailDTO;
      readonly expectedLabel: string;
      readonly expectDot?: boolean;
    }> = [
      {
        detail: makeSourceDetail({
          active_spec_version: null,
          extractor_kind: null,
          graduation_state: "exploring",
          latest_explore_state: "running",
          schema_locked: false,
          baseline_established: false,
          active_record_count: 0,
          last_run_at: null,
          last_healthy_at: null,
          last_run_status: null,
        }),
        expectedLabel: "Sayfa inceleniyor…",
      },
      {
        detail: makeSourceDetail({
          active_spec_version: null,
          extractor_kind: null,
          graduation_state: "exploring",
          latest_explore_state: "awaiting_approval",
          schema_locked: false,
          baseline_established: false,
          active_record_count: 0,
          last_run_at: null,
          last_healthy_at: null,
          last_run_status: null,
        }),
        expectedLabel: "Onay bekliyor",
        expectDot: true,
      },
      {
        detail: makeSourceDetail({
          active_spec_version: null,
          extractor_kind: null,
          graduation_state: "exploring",
          latest_explore_state: "failed",
          schema_locked: false,
          baseline_established: false,
          active_record_count: 0,
          last_run_at: null,
          last_healthy_at: null,
          last_run_status: null,
        }),
        expectedLabel: "İnceleme başarısız",
      },
      {
        detail: makeSourceDetail({
          active_spec_version: 1,
          extractor_kind: "code",
          graduation_state: "exploring",
          latest_explore_state: null,
          schema_locked: true,
        }),
        expectedLabel: "Yeniden inceleme gerekli",
      },
    ];

    for (const testCase of cases) {
      const { container, unmount } = render(
        <SourceHeader
          detail={testCase.detail}
          operationalState={deriveState(testCase.detail)}
          isRunning={false}
          onTriggerRun={vi.fn()}
          now={FIXED_NOW}
        />,
      );

      expect(
        screen.queryByRole("button", { name: /Şimdi kontrol et|Kontrol ediliyor/ }),
      ).toBeNull();
      const gradBadge = container.querySelector("[data-graduation-badge]");
      expect(gradBadge).not.toBeNull();
      expect(gradBadge).toHaveTextContent(testCase.expectedLabel);
      if (testCase.expectDot) {
        expect(gradBadge?.querySelector(".grad-dot")).not.toBeNull();
      } else {
        expect(gradBadge?.querySelector("svg.i")).not.toBeNull();
      }
      unmount();
    }
  });

  it("renders Sandbox erişilemiyor badge alongside preserved Sağlıklı on sandbox_unavailable", () => {
    const detail = makeSourceDetail({
      extractor_kind: "code",
      graduation_state: "scripted",
      health_state: "healthy",
      is_stale: false,
      last_run_status: "sandbox_unavailable",
      last_error_message: "Docker daemon socket not reachable",
    });

    const { container } = render(
      <SourceHeader
        detail={detail}
        operationalState={deriveState(detail)}
        isRunning={false}
        onTriggerRun={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    const warnBadge = container.querySelector(".st.warn");
    expect(warnBadge).not.toBeNull();
    expect(warnBadge?.querySelector("svg.i")).not.toBeNull();
    expect(warnBadge).toHaveTextContent("Sandbox erişilemiyor");
    expect(warnBadge).not.toHaveTextContent("Kontrol başarısız");
    expect(container.querySelector(".st.ok")).toHaveTextContent("Sağlıklı");
  });
});

describe("StateBanner", () => {
  it("renders null when healthy, connected (or connecting), and free of failures or notices", () => {
    const healthyDetail = makeSourceDetail();
    const silentBaselineDetail = makeSourceDetail({
      baseline_established: true,
      active_record_count: 6,
    });
    const preFirstRunDetail = makeSourceDetail({
      baseline_established: false,
      active_record_count: 0,
      last_run_at: null,
      last_healthy_at: null,
      last_run_status: null,
    });
    const bulkTs = "2026-12-10T10:30:00Z";
    const bulkDetail = makeSourceDetail({
      last_run_at: bulkTs,
      last_healthy_at: bulkTs,
    });
    const bulkEvent = makeChangeEvent({
      kind: "bulk_summary",
      quarantined: false,
      created_at: bulkTs,
      after: { reason: "bulk_rotation", new_count: 6, gone_count: 6, changed_count: 0 },
    });

    const quietCases = [
      deriveState(healthyDetail, [], "connected"),
      deriveState(healthyDetail, [], "connecting"),
      deriveState(silentBaselineDetail, [], "connected"),
      deriveState(preFirstRunDetail, [], "connected"),
      deriveState(bulkDetail, [bulkEvent], "connected"),
    ];

    for (const opState of quietCases) {
      const { container, unmount } = render(
        <StateBanner
          detail={healthyDetail}
          operationalState={opState}
          runNotice={null}
          apiError={null}
        />,
      );
      expect(container.firstChild).toBeNull();
      unmount();
    }
  });

  it("1. renders calm SSE disconnected notice with role='status' and WifiOffIcon", () => {
    const detail = makeSourceDetail();
    const state = deriveState(detail, [], "disconnected");

    const { container } = render(
      <StateBanner detail={detail} operationalState={state} />,
    );

    const statusNotice = screen.getByRole("status");
    expect(statusNotice).toHaveClass("state-banner", "state-banner--warn");
    expect(statusNotice.querySelector("svg.i")).not.toBeNull();
    expect(statusNotice).toHaveTextContent(
      "Canlı güncelleme durdu. Tablo son kontrol itibarıyla doğru. Bağlantı geri gelince liste baştan yüklenir, arada kaçan değişiklik kaybolmaz.",
    );
    expect(container.querySelectorAll("[style]")).toHaveLength(0);
  });

  it("2. renders key_drift alert with calm recovery guidance when onRebaseline is omitted", () => {
    const kdTs = "2026-12-10T10:15:00Z";
    const detail = makeSourceDetail({
      health_state: "needs_attention",
      is_stale: true,
      consecutive_suspect_runs: 1,
      last_run_at: kdTs,
      last_run_status: "needs_attention",
      last_error_message: "key_drift: churn_ratio=1.000",
    });
    const kdEvent = makeChangeEvent({
      kind: "incident",
      after: { reason: "key_drift", churn_ratio: 1.0 },
      created_at: kdTs,
    });

    render(
      <StateBanner
        detail={detail}
        operationalState={deriveState(detail, [kdEvent], "connected")}
      />,
    );

    const alert = screen.getByRole("alert");
    expect(alert).toHaveClass("state-banner", "state-banner--danger");
    expect(alert.querySelector("svg.i polygon")).not.toBeNull();
    expect(alert).toHaveTextContent(
      "Sitedeki tüm kayıt kimlikleri birden değişti. İçerik aynı göründüğü için bunu toplu kalkış/ekleme saymadık; değişiklikler uygulanmadı ve bildirim gitmedi. Önceki kayıtlar gösteriliyor.",
    );
    expect(alert.textContent).not.toContain("M4'te eklenir");
    expect(
      screen.queryByRole("button", {
        name: "Güncel listeyi yeni başlangıç noktası yap",
      }),
    ).toBeNull();
  });

  it("3a. renders suspect/stale notice with consecutive N/3 count and optional sanitized detail", () => {
    const detail = makeSourceDetail({
      health_state: "suspect",
      is_stale: true,
      consecutive_suspect_runs: 2,
      last_run_status: "quarantined",
      last_error_message: "zero_records_not_allowed\nextractor returned 0 rows",
    });

    render(
      <StateBanner
        detail={detail}
        operationalState={deriveState(detail, [], "connected")}
      />,
    );

    const statusNotice = screen.getByRole("status");
    expect(statusNotice).toHaveClass("state-banner", "state-banner--warn");
    expect(statusNotice.querySelector("svg.i")).not.toBeNull();
    expect(statusNotice).toHaveTextContent(
      'Son kontrolde sayfadan beklenen kayıtlar alınamadı. Sayfa düzeni değişmiş veya liste geçici olarak boş gelmiş olabilir. Emin olana kadar hiçbir kaydı kaldırılmış saymıyoruz; önceki kayıtlar gösteriliyor. Üst üste 3 kontrol böyle geçerse "İlgilenmeniz gerekiyor" olur; bu 2.\'si.',
    );

    const detailCode = statusNotice.querySelector("code.state-banner-detail");
    expect(detailCode).not.toBeNull();
    expect(detailCode).toHaveTextContent(
      "zero_records_not_allowed extractor returned 0 rows",
    );
    expect(detailCode?.textContent).not.toContain("\n");
  });

  it("3b. renders consecutive_suspect_escalation alert with failure count, recovery path, and detail block", () => {
    const escTs = "2026-12-10T10:30:00Z";
    const detail = makeSourceDetail({
      health_state: "needs_attention",
      is_stale: true,
      consecutive_suspect_runs: 3,
      last_run_at: escTs,
      last_run_status: "needs_attention",
      last_error_message: "zero_records_not_allowed",
    });
    const escEvent = makeChangeEvent({
      kind: "incident",
      after: {
        reason: "consecutive_suspect_escalation",
        consecutive_suspect_runs: 3,
      },
      created_at: escTs,
    });

    render(
      <StateBanner
        detail={detail}
        operationalState={deriveState(detail, [escEvent], "connected")}
      />,
    );

    const alert = screen.getByRole("alert");
    expect(alert).toHaveClass("state-banner", "state-banner--danger");
    expect(alert.querySelector("svg.i polygon")).not.toBeNull();
    expect(alert).toHaveTextContent(/Üst üste 3 kontrolde/);
    expect(alert).toHaveTextContent(/Sağlıklı/);

    const detailCode = alert.querySelector("code.state-banner-detail");
    expect(detailCode).not.toBeNull();
    expect(detailCode).toHaveTextContent("zero_records_not_allowed");
  });

  it("renders other needs_attention (unknown incident reason) with calm explanation and optional error detail", () => {
    const incTs = "2026-12-10T10:30:00Z";
    const detail = makeSourceDetail({
      health_state: "needs_attention",
      is_stale: true,
      consecutive_suspect_runs: 1,
      last_run_at: incTs,
      last_run_status: "needs_attention",
      last_error_message: "schema_mismatch: unexpected field type",
    });
    const otherIncident = makeChangeEvent({
      kind: "incident",
      after: { reason: "custom_unknown_reason" },
      created_at: incTs,
    });

    render(
      <StateBanner
        detail={detail}
        operationalState={deriveState(detail, [otherIncident], "connected")}
      />,
    );

    const alert = screen.getByRole("alert");
    expect(alert).toHaveClass("state-banner", "state-banner--danger");
    expect(alert.querySelector("svg.i polygon")).not.toBeNull();
    expect(alert).toHaveTextContent(/ilgilenmenizi gerektiriyor/i);
    expect(alert.querySelector("code.state-banner-detail")).toHaveTextContent(
      "schema_mismatch: unexpected field type",
    );
  });

  it("7a. renders fetch_error banner with sanitized single-line errorMessage and no-drift assurance (n2)", () => {
    const detail = makeSourceDetail({
      health_state: "healthy",
      is_stale: false,
      last_run_status: "fetch_error",
      last_error_message: "ConnectTimeout:\r\n\t127.0.0.1:8765  10 sn içinde yanıt vermedi\u0007",
    });

    render(
      <StateBanner
        detail={detail}
        operationalState={deriveState(detail, [], "connected")}
      />,
    );

    const alert = screen.getByRole("alert");
    expect(alert).toHaveClass("state-banner", "state-banner--warn");
    expect(alert.querySelector("svg.i")).not.toBeNull();
    expect(alert).toHaveTextContent(
      "Son kontrolde siteye ulaşılamadı. Kayıtlar değişmedi ve bu bir site değişikliği sayılmaz. Sonraki kontrolde yeniden denenir.",
    );

    const detailCode = alert.querySelector("code.state-banner-detail");
    expect(detailCode).not.toBeNull();
    expect(detailCode?.textContent).toBe(
      "ConnectTimeout: 127.0.0.1:8765 10 sn içinde yanıt vermedi",
    );
  });

  it("7b. renders interrupted run failure banner and omits detail code block when errorMessage is blank", () => {
    const detailWithErr = makeSourceDetail({
      health_state: "healthy",
      is_stale: false,
      last_run_status: "interrupted",
      last_error_message: "sandbox_unavailable: Docker sandbox is unavailable",
    });

    const { rerender } = render(
      <StateBanner
        detail={detailWithErr}
        operationalState={deriveState(detailWithErr, [], "connected")}
      />,
    );

    let alert = screen.getByRole("alert");
    expect(alert).toHaveClass("state-banner", "state-banner--warn");
    expect(alert).toHaveTextContent(
      "Son kontrol teknik bir aksaklık nedeniyle tamamlanamadı. Kayıtlar değişmedi ve bu bir site değişikliği sayılmaz.",
    );
    expect(alert.querySelector("code.state-banner-detail")).toHaveTextContent(
      "sandbox_unavailable: Docker sandbox is unavailable",
    );

    const detailBlankErr = makeSourceDetail({
      health_state: "healthy",
      is_stale: false,
      last_run_status: "interrupted",
      last_error_message: "   \n  ",
    });

    rerender(
      <StateBanner
        detail={detailBlankErr}
        operationalState={deriveState(detailBlankErr, [], "connected")}
      />,
    );

    alert = screen.getByRole("alert");
    expect(alert.querySelector("code.state-banner-detail")).toBeNull();
  });

  it("stacks orthogonal SSE disconnect, needs_attention, and fetch_error without duplicating fetch_error detail", () => {
    const kdTs = "2026-12-10T10:00:00Z";
    const detail = makeSourceDetail({
      health_state: "needs_attention",
      is_stale: true,
      last_run_at: "2026-12-10T10:20:00Z",
      last_run_status: "fetch_error",
      last_error_message: "Connection refused",
    });
    const kdEvent = makeChangeEvent({
      kind: "incident",
      after: { reason: "key_drift" },
      created_at: kdTs,
    });

    render(
      <StateBanner
        detail={detail}
        operationalState={deriveState(detail, [kdEvent], "disconnected")}
      />,
    );

    expect(screen.getByRole("status")).toHaveTextContent("Canlı güncelleme durdu.");

    const alerts = screen.getAllByRole("alert");
    expect(alerts).toHaveLength(2);
    expect(alerts[0]).toHaveTextContent(/Sitedeki tüm kayıt kimlikleri birden değişti/);
    expect(alerts[0]?.querySelector("code.state-banner-detail")).toBeNull();

    expect(alerts[1]).toHaveTextContent(/Son kontrolde siteye ulaşılamadı/);
    expect(alerts[1]?.querySelector("code.state-banner-detail")).toHaveTextContent(
      "Connection refused",
    );
  });

  it("renders quiet info runNotice (409 Conflict) with role='status' and optional dismiss handler", () => {
    const detail = makeSourceDetail();
    const state = deriveState(detail, [], "connected");
    const onDismissNotice = vi.fn();

    render(
      <StateBanner
        detail={detail}
        operationalState={state}
        runNotice="Kontrol zaten sürüyor"
        onDismissNotice={onDismissNotice}
      />,
    );

    expect(screen.queryByRole("alert")).toBeNull();
    const statusNotice = screen.getByRole("status");
    expect(statusNotice).toHaveClass("state-banner", "state-banner--info");
    expect(statusNotice).toHaveTextContent("Kontrol zaten sürüyor");

    const dismissBtn = within(statusNotice).getByRole("button", { name: "Kapat" });
    fireEvent.click(dismissBtn);
    expect(onDismissNotice).toHaveBeenCalledTimes(1);
  });

  it("renders apiError alert with optional Tekrar dene retry button", () => {
    const detail = makeSourceDetail();
    const state = deriveState(detail, [], "connected");
    const onRetry = vi.fn();

    const { rerender } = render(
      <StateBanner
        detail={detail}
        operationalState={state}
        apiError="Veriler yüklenirken bir hata oluştu"
        onRetry={onRetry}
      />,
    );

    let alert = screen.getByRole("alert");
    expect(alert).toHaveClass("state-banner", "state-banner--danger");
    expect(alert).toHaveTextContent("Veriler yüklenirken bir hata oluştu");

    const retryBtn = within(alert).getByRole("button", { name: "Tekrar dene" });
    expect(retryBtn).toHaveClass("btn", "quiet");
    fireEvent.click(retryBtn);
    expect(onRetry).toHaveBeenCalledTimes(1);

    rerender(
      <StateBanner
        detail={detail}
        operationalState={state}
        apiError="Veriler yüklenirken bir hata oluştu"
      />,
    );

    alert = screen.getByRole("alert");
    expect(within(alert).queryByRole("button", { name: "Tekrar dene" })).toBeNull();
  });

  it("renders repairing banner calmly with attempt counter and truncates/escapes overlong suspect error messages safely", () => {
    const longUntrustedErr = `${"<img src=x onerror=alert(1)>"} ${"x".repeat(300)}`;
    const repairingDetail = makeSourceDetail({
      extractor_kind: "code",
      health_state: "repairing",
      is_stale: true,
      repair_attempts_for_incident: 0,
      last_error_message: longUntrustedErr,
    });

    const { container, rerender } = render(
      <StateBanner
        detail={repairingDetail}
        operationalState={deriveState(repairingDetail, [], "connected")}
        runNotice={"   "}
        apiError={"\t\n"}
      />,
    );

    const repairingBanner = container.querySelector<HTMLElement>(
      '[data-banner="repairing"]',
    );
    expect(repairingBanner).not.toBeNull();
    expect(repairingBanner).toHaveClass("state-banner", "state-banner--warn");
    expect(repairingBanner).toHaveTextContent("Çıkarıcı otomatik onarılıyor…");
    expect(repairingBanner).toHaveTextContent("Deneme 1/2");
    expect(repairingBanner).toHaveTextContent("Onarım sürüyor…");
    expect(container.querySelector("img")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();

    // Suspect banner still safely truncates and escapes overlong untrusted error text
    const suspectDetail = makeSourceDetail({
      health_state: "suspect",
      is_stale: true,
      consecutive_suspect_runs: 1,
      last_error_message: longUntrustedErr,
    });
    rerender(
      <StateBanner
        detail={suspectDetail}
        operationalState={deriveState(suspectDetail, [], "connected")}
      />,
    );
    const statusNotice = screen.getByRole("status");
    const code = statusNotice.querySelector("code.state-banner-detail");
    expect(code).not.toBeNull();
    expect(code?.textContent?.length).toBeLessThanOrEqual(240);
    expect(code?.textContent?.endsWith("…")).toBe(true);
    expect(code?.textContent).toContain("<img src=x onerror=alert(1)>");
  });

  it("collapses vertical-tab/form-feed/NEL control separators cleanly without splitting surrogate pairs", () => {
    const detail = makeSourceDetail({
      health_state: "healthy",
      last_run_status: "fetch_error",
      last_error_message: `alpha\u000Bbeta\u000Cgamma\u0085delta ${"🚀".repeat(250)}`,
    });

    render(
      <StateBanner
        detail={detail}
        operationalState={deriveState(detail, [], "connected")}
      />,
    );

    const code = screen.getByRole("alert").querySelector("code.state-banner-detail");
    expect(code?.textContent).toContain("alpha beta gamma delta");
    expect(code?.textContent?.endsWith("…")).toBe(true);
    // Must not contain unpaired UTF-16 surrogates
    expect(/[\uD800-\uDFFF]/.test((code?.textContent ?? "").replace(/🚀/g, ""))).toBe(false);
  });

  it("renders calm Doğrulama k/N info banner during probation and hides it for scripted or exploring", () => {
    const probationDetail = makeSourceDetail({
      extractor_kind: "code",
      graduation_state: "probation",
      probation_verified_runs: 1,
      probation_required_runs: 2,
    });

    const { container, rerender } = render(
      <StateBanner
        detail={probationDetail}
        operationalState={deriveState(probationDetail, [], "connected")}
      />,
    );

    const banner = container.querySelector('[data-banner="probation"]');
    expect(banner).not.toBeNull();
    expect(banner).toHaveClass("state-banner", "state-banner--info");
    expect(banner).toHaveAttribute("role", "status");
    expect(banner).toHaveAttribute("aria-live", "polite");
    expect(banner?.querySelector("svg.i")).not.toBeNull();
    expect(banner).toHaveTextContent(
      "FarenAI bu sayfayı doğru okuduğundan emin oluyor. İki farklı listeden sonra kontroller yapay zekâ kullanmadan, ücretsiz sürer.",
    );
    // One line at first; the reason is behind it.
    expect(banner?.querySelector("summary")).toHaveTextContent("Doğrulama 1/2");
    expect(banner?.querySelector("details")).not.toHaveAttribute("open");

    const scriptedDetail = makeSourceDetail({
      extractor_kind: "code",
      graduation_state: "scripted",
      probation_verified_runs: 2,
      probation_required_runs: 2,
    });
    rerender(
      <StateBanner
        detail={scriptedDetail}
        operationalState={deriveState(scriptedDetail, [], "connected")}
      />,
    );
    expect(container.querySelector('[data-banner="probation"]')).toBeNull();

    const exploringDetail = makeSourceDetail({
      extractor_kind: null,
      active_spec_version: null,
      graduation_state: "exploring",
      latest_explore_state: "running",
      schema_locked: false,
      baseline_established: false,
      active_record_count: 0,
      last_run_at: null,
      last_healthy_at: null,
      last_run_status: null,
    });
    rerender(
      <StateBanner
        detail={exploringDetail}
        operationalState={deriveState(exploringDetail, [], "connected")}
      />,
    );
    expect(container.querySelector('[data-banner="probation"]')).toBeNull();
  });

  it("renders dedicated sandbox_unavailable banner with sanitized detail while preserving Sağlıklı", () => {
    const detail = makeSourceDetail({
      extractor_kind: "code",
      graduation_state: "probation",
      probation_verified_runs: 1,
      probation_required_runs: 2,
      health_state: "healthy",
      is_stale: false,
      last_run_status: "sandbox_unavailable",
      last_error_message: "Docker daemon\noffline at /var/run/docker.sock",
    });

    const { container } = render(
      <StateBanner
        detail={detail}
        operationalState={deriveState(detail, [], "connected")}
      />,
    );

    const sandboxBanner = container.querySelector(
      '[data-banner="sandbox-unavailable"]',
    );
    expect(sandboxBanner).not.toBeNull();
    expect(sandboxBanner).toHaveClass("state-banner", "state-banner--warn");
    expect(sandboxBanner).toHaveAttribute("role", "alert");
    expect(sandboxBanner?.querySelector("svg.i")).not.toBeNull();
    expect(sandboxBanner).toHaveTextContent(
      "Docker sandbox ortamına ulaşılamadı. Kayıtlar değişmedi ve bu bir site değişikliği sayılmaz. Docker çalışır duruma geldiğinde yeniden deneyebilirsiniz.",
    );
    expect(
      sandboxBanner?.querySelector("code.state-banner-detail"),
    ).toHaveTextContent("Docker daemon offline at /var/run/docker.sock");

    // Probation info banner still stacks calmly below
    expect(container.querySelector('[data-banner="probation"]')).not.toBeNull();
  });

  it("renders two-step manual rebaseline confirmation on key_drift, supports Cancel, busy guard, synchronous source-switch reset, and localized error/notice banners (m8)", () => {
    const kdTs = "2026-12-10T10:15:00Z";
    const sourceA = makeSourceDetail({
      source_id: "src_a",
      name: "Kaynak A",
      health_state: "needs_attention",
      is_stale: true,
      last_run_at: kdTs,
      last_run_status: "needs_attention",
      last_error_message: "key_drift: churn_ratio=1.000",
    });
    const sourceB = makeSourceDetail({
      source_id: "src_b",
      name: "Kaynak B",
      health_state: "needs_attention",
      is_stale: true,
      last_run_at: kdTs,
      last_run_status: "needs_attention",
      last_error_message: "key_drift: churn_ratio=1.000",
    });
    const kdEventA = makeChangeEvent({
      source_id: "src_a",
      kind: "incident",
      after: { reason: "key_drift" },
      created_at: kdTs,
    });
    const kdEventB = makeChangeEvent({
      source_id: "src_b",
      kind: "incident",
      after: { reason: "key_drift" },
      created_at: kdTs,
    });

    const onRebaseline = vi.fn();
    const onDismissRebaselineFeedback = vi.fn();

    const { container, rerender } = render(
      <StateBanner
        sourceId={sourceA.source_id}
        detail={sourceA}
        operationalState={deriveState(sourceA, [kdEventA], "connected")}
        onRebaseline={onRebaseline}
        isRebaselining={false}
        rebaselineError={null}
        rebaselineNotice={null}
        onDismissRebaselineFeedback={onDismissRebaselineFeedback}
      />,
    );

    expect(container.querySelectorAll("[style]")).toHaveLength(0);

    // Step 1 button visible, Step 2 confirmation closed initially
    const step1Btn = screen.getByRole("button", {
      name: "Güncel listeyi yeni başlangıç noktası yap",
    });
    expect(step1Btn).toHaveClass("btn", "quiet");
    expect(container.querySelector('[data-rebaseline-confirm="true"]')).toBeNull();
    expect(screen.queryByRole("button", { name: "Onayla" })).toBeNull();

    // Clicking Step 1 opens inline confirmation with exact Turkish explanation
    fireEvent.click(step1Btn);
    const confirmRegion = container.querySelector<HTMLElement>(
      '[data-rebaseline-confirm="true"]',
    );
    expect(confirmRegion).not.toBeNull();
    expect(confirmRegion).toHaveTextContent(
      "Eski kayıtlar arşivlenir (Kaldırılanlar filtresi altında görünmeye devam eder) ve sitenin güncel kayıtları yeni başlangıç noktası olarak kaydedilir. Eski kayıtlara ait geri bildirimler temizlenir; bu işlem bildirim veya dil modeli çağrısı üretmez.",
    );

    // Cancel closes confirmation panel without invoking onRebaseline
    fireEvent.click(screen.getByRole("button", { name: "Vazgeç" }));
    expect(container.querySelector('[data-rebaseline-confirm="true"]')).toBeNull();
    expect(onRebaseline).not.toHaveBeenCalled();

    // Open Step 2 again and click Onayla -> invokes onRebaseline with source_id
    fireEvent.click(
      screen.getByRole("button", {
        name: "Güncel listeyi yeni başlangıç noktası yap",
      }),
    );
    const confirmBtn = screen.getByRole("button", { name: "Onayla" });
    expect(confirmBtn).toHaveAttribute("aria-busy", "false");
    expect(confirmBtn).not.toBeDisabled();
    fireEvent.click(confirmBtn);
    expect(onRebaseline).toHaveBeenCalledTimes(1);
    expect(onRebaseline).toHaveBeenCalledWith("src_a");

    // Busy state disables Onayla & Vazgeç and guards against duplicate clicks
    rerender(
      <StateBanner
        sourceId={sourceA.source_id}
        detail={sourceA}
        operationalState={deriveState(sourceA, [kdEventA], "connected")}
        onRebaseline={onRebaseline}
        isRebaselining={true}
        rebaselineError={null}
        rebaselineNotice={null}
        onDismissRebaselineFeedback={onDismissRebaselineFeedback}
      />,
    );
    const busyConfirmBtn = screen.getByRole("button", { name: "Onayla" });
    expect(busyConfirmBtn).toBeDisabled();
    expect(busyConfirmBtn).toHaveAttribute("aria-busy", "true");
    expect(screen.getByRole("button", { name: "Vazgeç" })).toBeDisabled();
    fireEvent.click(busyConfirmBtn);
    expect(onRebaseline).toHaveBeenCalledTimes(1);

    // Localized 502 error displays calmly in role="alert"
    rerender(
      <StateBanner
        sourceId={sourceA.source_id}
        detail={sourceA}
        operationalState={deriveState(sourceA, [kdEventA], "connected")}
        onRebaseline={onRebaseline}
        isRebaselining={false}
        rebaselineError="Kaynak sayfasına şu anda ulaşılamadı; mevcut kayıtlar korundu."
        rebaselineNotice={null}
        onDismissRebaselineFeedback={onDismissRebaselineFeedback}
      />,
    );
    const errBanner = container.querySelector<HTMLElement>(
      '[data-banner="rebaseline-error"]',
    );
    expect(errBanner).not.toBeNull();
    expect(errBanner).toHaveAttribute("role", "alert");
    expect(errBanner).toHaveTextContent(
      "Kaynak sayfasına şu anda ulaşılamadı; mevcut kayıtlar korundu.",
    );

    // Switching sources synchronously resets confirmation panel so Source B starts closed
    rerender(
      <StateBanner
        sourceId={sourceB.source_id}
        detail={sourceB}
        operationalState={deriveState(sourceB, [kdEventB], "connected")}
        onRebaseline={onRebaseline}
        isRebaselining={false}
        rebaselineError={null}
        rebaselineNotice={null}
        onDismissRebaselineFeedback={onDismissRebaselineFeedback}
      />,
    );
    expect(container.querySelector('[data-rebaseline-confirm="true"]')).toBeNull();
    expect(
      screen.getByRole("button", {
        name: "Güncel listeyi yeni başlangıç noktası yap",
      }),
    ).toBeInTheDocument();

    // Switching back to Source A keeps confirmation closed (no stale leak)
    rerender(
      <StateBanner
        sourceId={sourceA.source_id}
        detail={sourceA}
        operationalState={deriveState(sourceA, [kdEventA], "connected")}
        onRebaseline={onRebaseline}
        isRebaselining={false}
        rebaselineError={null}
        rebaselineNotice={null}
        onDismissRebaselineFeedback={onDismissRebaselineFeedback}
      />,
    );
    expect(container.querySelector('[data-rebaseline-confirm="true"]')).toBeNull();

    // After recovery to healthy, calm rebaselineNotice displays with dismiss action
    const recoveredA = makeSourceDetail({
      source_id: "src_a",
      name: "Kaynak A",
      health_state: "healthy",
      is_stale: false,
      last_run_status: "ok",
    });
    rerender(
      <StateBanner
        sourceId={recoveredA.source_id}
        detail={recoveredA}
        operationalState={deriveState(recoveredA, [], "connected")}
        onRebaseline={onRebaseline}
        isRebaselining={false}
        rebaselineError={null}
        rebaselineNotice="Güncel liste yeni başlangıç noktası olarak kaydedildi (8 kayıt)"
        onDismissRebaselineFeedback={onDismissRebaselineFeedback}
      />,
    );
    expect(container.querySelector('[data-banner="key-drift"]')).toBeNull();
    const noticeBanner = container.querySelector<HTMLElement>(
      '[data-banner="rebaseline-notice"]',
    );
    expect(noticeBanner).not.toBeNull();
    expect(noticeBanner).toHaveAttribute("role", "status");
    expect(noticeBanner).toHaveTextContent(
      "Güncel liste yeni başlangıç noktası olarak kaydedildi (8 kayıt)",
    );
    fireEvent.click(within(noticeBanner!).getByRole("button", { name: "Kapat" }));
    expect(onDismissRebaselineFeedback).toHaveBeenCalled();
    expect(container.querySelectorAll("[style]")).toHaveLength(0);
  });

  it("renders confirmed_drift, repairing (Deneme 2/2), post-repair probation (no duplicate banner), and gates Otomatik onarımı dene strictly on code + llmConfigured (C7, C8, m8, p6)", () => {
    const onTriggerRepair = vi.fn();
    const onDismissRepairFeedback = vi.fn();

    // 1. confirmed_drift
    const driftDetail = makeSourceDetail({
      extractor_kind: "code",
      health_state: "confirmed_drift",
      is_stale: true,
    });
    const { container, rerender } = render(
      <StateBanner
        detail={driftDetail}
        operationalState={deriveState(driftDetail, [], "connected")}
        llmConfigured={true}
        onTriggerRepair={onTriggerRepair}
      />,
    );
    const driftBanner = container.querySelector<HTMLElement>(
      '[data-banner="confirmed-drift"]',
    );
    expect(driftBanner).not.toBeNull();
    expect(driftBanner).toHaveTextContent("Sayfa düzeni değişti.");
    expect(driftBanner).toHaveTextContent("Otomatik onarım sıraya alındı");
    expect(
      screen.queryByRole("button", { name: "Otomatik onarımı dene" }),
    ).toBeNull();

    // 2. repairing with running attempt 2/2 + disabled Onarım sürüyor… pill (no spinner)
    const repairingDetail = makeSourceDetail({
      extractor_kind: "code",
      health_state: "repairing",
      is_stale: true,
      repair_attempts_for_incident: 1,
      latest_repair_attempt: {
        attempt_id: "rpr_2",
        from_spec_version: 1,
        to_spec_version: null,
        trigger_reason: "extract_error",
        attempt_number: 2,
        status: "running",
        shadow_overlap_score: null,
        shadow_fill_rate: null,
        shadow_record_count: null,
        model: "test/repair:free",
        detail: "internal_secret_debug_detail",
        llm_calls: 1,
        total_tokens: 900,
        duration_ms: null,
        started_at: "2026-12-11T10:00:00Z",
        finished_at: null,
      },
    });
    rerender(
      <StateBanner
        detail={repairingDetail}
        operationalState={deriveState(repairingDetail, [], "connected")}
        llmConfigured={true}
        onTriggerRepair={onTriggerRepair}
      />,
    );
    const repBanner = container.querySelector<HTMLElement>(
      '[data-banner="repairing"]',
    );
    expect(repBanner).not.toBeNull();
    expect(repBanner).toHaveTextContent("Çıkarıcı otomatik onarılıyor…");
    expect(repBanner).toHaveTextContent("Deneme 2/2");
    expect(
      repBanner?.querySelector('[data-repair-pill="running"]'),
    ).toHaveTextContent("Onarım sürüyor…");
    expect(repBanner?.querySelector(".spin")).toBeNull();
    expect(repBanner?.textContent).not.toContain("internal_secret_debug_detail");

    // 3. Post-repair probation: shows single repair-probation banner (NO duplicate M2c probation banner)
    const probationDetail = makeSourceDetail({
      extractor_kind: "code",
      active_spec_version: 2,
      graduation_state: "probation",
      health_state: "probation",
      is_stale: true,
      probation_verified_runs: 0,
      probation_required_runs: 2,
      repair_attempts_for_incident: 1,
      latest_repair_attempt: {
        attempt_id: "rpr_ok",
        from_spec_version: 1,
        to_spec_version: 2,
        trigger_reason: "extract_error",
        attempt_number: 1,
        status: "succeeded",
        shadow_overlap_score: 1.0,
        shadow_fill_rate: 1.0,
        shadow_record_count: 6,
        model: "test/repair:free",
        detail: "patch_succeeded_internal",
        llm_calls: 1,
        total_tokens: 800,
        duration_ms: 420,
        started_at: "2026-12-11T10:00:00Z",
        finished_at: "2026-12-11T10:00:01Z",
      },
    });
    rerender(
      <StateBanner
        detail={probationDetail}
        operationalState={deriveState(probationDetail, [], "connected")}
        llmConfigured={true}
        onTriggerRepair={onTriggerRepair}
      />,
    );
    const repairProbBanner = container.querySelector<HTMLElement>(
      '[data-banner="repair-probation"]',
    );
    expect(repairProbBanner).not.toBeNull();
    expect(repairProbBanner).toHaveTextContent(
      "Çıkarıcı otomatik onarıldı (sürüm v2).",
    );
    expect(repairProbBanner).toHaveTextContent("Doğrulama 0/2");
    expect(repairProbBanner).toHaveTextContent("yapay zekâsız ($0)");
    expect(container.querySelector('[data-banner="probation"]')).toBeNull();
    expect(repairProbBanner?.textContent).not.toContain("patch_succeeded_internal");

    // 4. Exhausted needs_attention: shows Turkish failure note, NEVER raw detail (p6),
    //    shows "Otomatik onarımı dene" ONLY when code + llmConfigured=true
    const exhaustedDetail = makeSourceDetail({
      source_id: "src_exh",
      extractor_kind: "code",
      health_state: "needs_attention",
      is_stale: true,
      consecutive_suspect_runs: 3,
      repair_attempts_for_incident: 2,
      last_error_message: "RAW_ENGLISH_STACK_TRACE",
      latest_repair_attempt: {
        attempt_id: "rpr_exh",
        from_spec_version: 1,
        to_spec_version: null,
        trigger_reason: "extract_error",
        attempt_number: 2,
        status: "exhausted",
        shadow_overlap_score: 0.0,
        shadow_fill_rate: 0.0,
        shadow_record_count: 0,
        model: "test/repair:free",
        detail: "RAW_REPAIR_DETAIL_FORBIDDEN",
        llm_calls: 2,
        total_tokens: 1800,
        duration_ms: 1100,
        started_at: "2026-12-11T10:00:00Z",
        finished_at: "2026-12-11T10:00:02Z",
      },
    });
    rerender(
      <StateBanner
        sourceId="src_exh"
        detail={exhaustedDetail}
        operationalState={deriveState(exhaustedDetail, [], "connected")}
        llmConfigured={true}
        onTriggerRepair={onTriggerRepair}
        repairError="Bu kaynak için günlük otomatik onarım sınırına ulaşıldı; yarın tekrar deneyebilir veya kaynağı yeniden inceleyebilirsiniz."
        repairNotice="Otomatik onarım sıraya alındı; sonuç canlı olarak güncellenecek."
        onDismissRepairFeedback={onDismissRepairFeedback}
      />,
    );
    expect(container.textContent).toContain(
      "Otomatik onarım denemeleri başarısız oldu; yeniden deneyebilir veya kaynağı yeniden inceleyebilirsiniz.",
    );
    expect(container.textContent).not.toContain("RAW_REPAIR_DETAIL_FORBIDDEN");
    expect(container.textContent).not.toContain("RAW_ENGLISH_STACK_TRACE");

    const repairBtn = screen.getByRole("button", { name: "Otomatik onarımı dene" });
    fireEvent.click(repairBtn);
    expect(onTriggerRepair).toHaveBeenCalledWith("src_exh");
    expect(container.querySelector('[data-banner="repair-error"]')).not.toBeNull();
    expect(container.querySelector('[data-banner="repair-notice"]')).not.toBeNull();
    fireEvent.click(
      within(container.querySelector<HTMLElement>('[data-banner="repair-error"]')!).getByRole(
        "button",
        { name: "Kapat" },
      ),
    );
    expect(onDismissRepairFeedback).toHaveBeenCalled();

    // 5. Hidden when llmConfigured=false (C8, m8)
    rerender(
      <StateBanner
        sourceId="src_exh"
        detail={exhaustedDetail}
        operationalState={deriveState(exhaustedDetail, [], "connected")}
        llmConfigured={false}
        onTriggerRepair={onTriggerRepair}
      />,
    );
    expect(
      screen.queryByRole("button", { name: "Otomatik onarımı dene" }),
    ).toBeNull();

    // 6. Hidden for builtin extractor even when llmConfigured=true (C8, m8)
    const builtinExhausted = { ...exhaustedDetail, extractor_kind: "builtin" as const };
    rerender(
      <StateBanner
        sourceId="src_exh"
        detail={builtinExhausted}
        operationalState={deriveState(builtinExhausted, [], "connected")}
        llmConfigured={true}
        onTriggerRepair={onTriggerRepair}
      />,
    );
    expect(
      screen.queryByRole("button", { name: "Otomatik onarımı dene" }),
    ).toBeNull();
    expect(container.querySelectorAll("[style]")).toHaveLength(0);
  });

  it("maps repair_exhausted and repair_budget_exhausted banners without 'Üst üste 3 kontrolde', and keeps rebaseline button on key_drift repair exhaustion (Fable m1 / Opus F2 / W1)", () => {
    const onRebaseline = vi.fn();
    const onTriggerRepair = vi.fn();

    const baseExhausted = makeSourceDetail({
      source_id: "src_exh_inc",
      extractor_kind: "code",
      health_state: "needs_attention",
      is_stale: true,
      repair_attempts_for_incident: 2,
      last_error_message: "RAW_ENGLISH_SHOULD_NOT_SHOW",
      latest_repair_attempt: {
        attempt_id: "rpr_exh_2",
        from_spec_version: 1,
        to_spec_version: null,
        trigger_reason: "extract_error",
        attempt_number: 2,
        status: "exhausted",
        shadow_overlap_score: 0.0,
        shadow_fill_rate: 0.0,
        shadow_record_count: 0,
        model: "meta/muse:free",
        detail: "give_up: Portal Redesign In Progress",
        llm_calls: 3,
        total_tokens: 4500,
        duration_ms: 1200,
        started_at: "2026-12-11T10:00:00Z",
        finished_at: "2026-12-11T10:00:02Z",
      },
    });

    // 1. repair_exhausted incident renders dedicated Turkish banner (never "Üst üste 3 kontrolde")
    const exhIncident = makeChangeEvent({
      event_id: "evt_exh_banner",
      kind: "incident",
      after: {
        reason: "repair_exhausted",
        trigger_reason: "extract_error",
        detail: "give_up: Portal Redesign In Progress",
      },
      quarantined: true,
    });
    const { container, rerender } = render(
      <StateBanner
        sourceId="src_exh_inc"
        detail={baseExhausted}
        operationalState={deriveState(baseExhausted, [exhIncident], "connected")}
        llmConfigured={true}
        onTriggerRepair={onTriggerRepair}
      />,
    );
    expect(container.querySelector('[data-banner="repair-exhausted"]')).not.toBeNull();
    expect(container.textContent).toContain("Otomatik onarım tamamlanamadı.");
    expect(container.textContent).not.toContain("Üst üste");
    expect(container.textContent).not.toContain("give_up");
    expect(container.textContent).not.toContain("RAW_ENGLISH_SHOULD_NOT_SHOW");

    // 2. repair_budget_exhausted renders dedicated Turkish daily-cap banner
    const budgetIncident = makeChangeEvent({
      event_id: "evt_budget_banner",
      kind: "incident",
      after: {
        reason: "repair_budget_exhausted",
        trigger_reason: "empty_drift",
        detail: "repair_budget_exhausted (today=4)",
      },
      quarantined: true,
    });
    rerender(
      <StateBanner
        sourceId="src_exh_inc"
        detail={baseExhausted}
        operationalState={deriveState(baseExhausted, [budgetIncident], "connected")}
        llmConfigured={true}
        onTriggerRepair={onTriggerRepair}
      />,
    );
    expect(
      container.querySelector('[data-banner="repair-budget-exhausted"]'),
    ).not.toBeNull();
    expect(container.textContent).toContain(
      "Günlük otomatik onarım sınırına ulaşıldı.",
    );
    expect(container.textContent).not.toContain("Üst üste");

    // 3. Opus W1 regression: key_drift-triggered repair exhaustion MUST preserve rebaseline button!
    const keyDriftExhausted = {
      ...baseExhausted,
      latest_repair_attempt: {
        ...baseExhausted.latest_repair_attempt!,
        trigger_reason: "key_drift" as const,
      },
    };
    const keyDriftExhIncident = makeChangeEvent({
      event_id: "evt_kd_exh",
      kind: "incident",
      after: {
        reason: "repair_exhausted",
        trigger_reason: "key_drift",
        detail: "shadow_low_key_overlap (0.00 < 0.60)",
      },
      quarantined: true,
    });
    rerender(
      <StateBanner
        sourceId="src_exh_inc"
        detail={keyDriftExhausted}
        operationalState={deriveState(
          keyDriftExhausted,
          [keyDriftExhIncident],
          "connected",
        )}
        llmConfigured={true}
        onRebaseline={onRebaseline}
        onTriggerRepair={onTriggerRepair}
      />,
    );
    expect(container.querySelector('[data-banner="key-drift"]')).not.toBeNull();
    expect(
      screen.getByRole("button", {
        name: "Güncel listeyi yeni başlangıç noktası yap",
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Otomatik onarımı dene" }),
    ).toBeInTheDocument();
    expect(container.textContent).toContain(
      "Otomatik onarım da kimlik değişimini çözemedi",
    );
    expect(container.textContent).not.toContain("shadow_low_key_overlap");
  });

  it("shows the empty-streak banner instead of the uncertain-checks text", () => {
    const at = "2026-12-10T10:00:00.000000Z";
    const detail = makeSourceDetail({
      health_state: "needs_attention",
      is_stale: true,
      last_run_at: at,
      last_healthy_at: "2026-12-10T09:00:00.000000Z",
      last_run_status: "needs_attention",
    });
    const incident = makeChangeEvent({
      event_id: "evt_empty",
      run_id: "run_empty",
      record_key: null,
      kind: "incident",
      changed_fields: [],
      before: null,
      after: { reason: "empty_streak", hours: 73 },
      quarantined: true,
      created_at: at,
    });
    const { container } = render(
      <StateBanner
        detail={detail}
        operationalState={deriveState(detail, [incident])}
      />,
    );
    const banner = container.querySelector('[data-banner="empty-streak"]');
    expect(banner).toHaveTextContent("Bu sayfa günlerdir boş.");
  });
});
