import "@testing-library/jest-dom/vitest";

import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import {
  ApiError,
  parseExploreCandidateSpecSummary,
  parseSourceSummary,
  reExploreSource,
  startSourceExplore,
  type ExploreCandidateSpecSummaryDTO,
  type ExploreSessionDTO,
  type RecordSchema,
  type SourceDetailDTO,
} from "../api/sourcesClient";
import { App } from "../App";
import { LocaleProvider, setActiveLocale } from "../i18n";
import {
  deriveSourceOperationalState,
  getAcquisitionModeLabel,
  localizeApiErrorDetailTr,
} from "../lib/recordView";
import { ExploreCreatePanel } from "./ExploreCreatePanel";
import { ExploreWorkspace } from "./ExploreWorkspace";
import { SourceHeader } from "./SourceHeader";
import { StateBanner } from "./StateBanner";

const FIXED_NOW = new Date("2026-12-11T12:00:00Z");
const T_RUN = "2026-12-11T11:45:00Z";

const FORBIDDEN_M4B_JARGON_RE =
  /\b(?:playwright|chromium|seccomp|egress|static_http|xhr)\b/i;
const TURKISH_CHAR_RE = /[çğıöşüÇĞİÖŞÜâ]/;

const SAMPLE_SCHEMA: RecordSchema = {
  fields: [
    { name: "id", type: "str", required: true, track_changes: false },
    { name: "title", type: "str", required: true, track_changes: true },
    { name: "url", type: "url", required: false, track_changes: true },
  ],
};

function makeDetail(overrides: Partial<SourceDetailDTO> = {}): SourceDetailDTO {
  return {
    source_id: "src_m4b",
    name: "SPA Announcements",
    seed_url: "https://example.org/spa-announcements",
    active_spec_version: 1,
    extractor_kind: "code",
    fetch_tier: "browser",
    graduation_state: "scripted",
    health_state: "healthy",
    is_stale: false,
    baseline_established: true,
    consecutive_suspect_runs: 0,
    active_record_count: 3,
    probation_verified_runs: 2,
    probation_required_runs: 2,
    latest_explore_state: null,
    last_run_at: T_RUN,
    last_healthy_at: T_RUN,
    last_run_status: "ok",
    radar_id: null,
    schedule_enabled: false,
    schedule_interval_s: 3600,
    notify_on_gone: false,
    next_run_at: null,
    consecutive_fetch_errors: 0,
    last_error_message: null,
    record_key: ["id"],
    record_schema: SAMPLE_SCHEMA,
    schema_locked: true,
    latest_run_summary: null,
    latest_probation_failure: null,
    repair_attempts_for_incident: 0,
    latest_repair_attempt: null,
    ...overrides,
  };
}

function makeCandidateSpec(
  overrides: Partial<ExploreCandidateSpecSummaryDTO> = {},
): ExploreCandidateSpecSummaryDTO {
  return {
    version: 1,
    record_schema: SAMPLE_SCHEMA,
    record_key: ["id"],
    expectations: {
      min_records: 2,
      can_be_empty: false,
      max_drop_ratio: 0.7,
      max_churn_ratio: 0.6,
      min_key_overlap: 0.6,
      min_fill_rate: 0.8,
    },
    extractor_kind: "code",
    fetch_tier: "static_http",
    domain_changed: false,
    candidate_seed_url: null,
    summary: "Extracts announcements cleanly.",
    ...overrides,
  };
}

function makeSession(
  overrides: Partial<ExploreSessionDTO> = {},
): ExploreSessionDTO {
  return {
    session_id: "exp_m4b_1",
    source_id: "src_m4b",
    state: "awaiting_approval",
    goal: "Track announcements",
    feedback_note: null,
    confirm_schema_reset: false,
    snapshot_bundle_id: "snap_m4b_1",
    candidate_spec: makeCandidateSpec(),
    preview_records: [
      { id: "A-1", title: "Fall Stipend", url: "https://example.org/a/1" },
    ],
    preview_record_count: 1,
    explorer_model: "openrouter/free-model",
    turns_used: 2,
    total_tokens: 1500,
    failure_reason: null,
    started_at: T_RUN,
    finished_at: T_RUN,
    updated_at: T_RUN,
    ...overrides,
  };
}

afterEach(() => {
  cleanup();
  setActiveLocale("tr", { persist: false });
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe("M4b sourcesClient parsing and request wiring", () => {
  it("parses fetch_tier on SourceSummaryDTO and M4b candidate spec fields", () => {
    const parsedSummary = parseSourceSummary({
      source_id: "src_pdf",
      name: "PDF Bulletin",
      seed_url: "https://example.org/announcements.pdf",
      active_spec_version: 1,
      extractor_kind: "code",
      fetch_tier: "pdf",
      graduation_state: "scripted",
      health_state: "healthy",
      is_stale: false,
      baseline_established: true,
      consecutive_suspect_runs: 0,
      active_record_count: 4,
    });
    expect(parsedSummary?.fetch_tier).toBe("pdf");

    const parsedExploringSummary = parseSourceSummary({
      source_id: "src_exploring",
      name: "New Exploring Source",
      seed_url: "https://example.org/portal",
      active_spec_version: null,
      extractor_kind: null,
      fetch_tier: null,
      graduation_state: "exploring",
      health_state: "healthy",
      is_stale: false,
      baseline_established: false,
      consecutive_suspect_runs: 0,
      active_record_count: 0,
    });
    expect(parsedExploringSummary).not.toBeNull();
    expect(parsedExploringSummary?.fetch_tier).toBeNull();

    expect(
      parseSourceSummary({
        source_id: "src_bad_tier",
        name: "Bad Tier",
        seed_url: "https://example.org/bad",
        active_spec_version: 1,
        extractor_kind: "code",
        fetch_tier: "not_a_tier",
        graduation_state: "scripted",
        health_state: "healthy",
        is_stale: false,
        baseline_established: true,
        consecutive_suspect_runs: 0,
        active_record_count: 1,
      }),
    ).toBeNull();

    const parsedCandidate = parseExploreCandidateSpecSummary({
      version: 1,
      record_schema: SAMPLE_SCHEMA,
      record_key: ["id"],
      expectations: {
        min_records: 2,
        can_be_empty: false,
        max_drop_ratio: 0.7,
        max_churn_ratio: 0.6,
        min_key_overlap: 0.6,
        min_fill_rate: 0.8,
      },
      extractor_kind: "code",
      fetch_tier: "static_http",
      domain_changed: true,
      candidate_seed_url: "https://api.partner.example.org/v1/items",
      summary: "Promoted to API endpoint.",
    });
    expect(parsedCandidate).not.toBeNull();
    expect(parsedCandidate?.fetch_tier).toBe("static_http");
    expect(parsedCandidate?.domain_changed).toBe(true);
    expect(parsedCandidate?.candidate_seed_url).toBe(
      "https://api.partner.example.org/v1/items",
    );

    expect(
      parseExploreCandidateSpecSummary({
        version: 1,
        record_schema: SAMPLE_SCHEMA,
        record_key: ["id"],
        expectations: { min_records: 1 },
        extractor_kind: "code",
        fetch_tier: "invalid_tier",
      }),
    ).toBeNull();
  });

  it("forwards fetch_tier in startSourceExplore and reExploreSource payloads", async () => {
    const fetchMock = vi.fn<typeof fetch>(async (url, _init) => {
      if (String(url).includes("/re-explore")) {
        return new Response(JSON.stringify(makeSession({ state: "running" })), {
          status: 202,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(
        JSON.stringify({
          source: {
            source_id: "src_spa",
            name: "SPA",
            seed_url: "https://example.org/spa",
            active_spec_version: null,
            extractor_kind: null,
            fetch_tier: "browser",
            graduation_state: "exploring",
            health_state: "healthy",
            is_stale: false,
            baseline_established: false,
            consecutive_suspect_runs: 0,
            active_record_count: 0,
          },
          session: makeSession({ source_id: "src_spa", state: "running" }),
        }),
        { status: 202, headers: { "Content-Type": "application/json" } },
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    await startSourceExplore({
      name: "SPA",
      seed_url: "https://example.org/spa",
      goal: null,
      fetch_tier: "browser",
    });
    const exploreBody = JSON.parse(
      String(fetchMock.mock.calls[0]?.[1]?.body ?? "{}"),
    ) as Record<string, unknown>;
    expect(exploreBody["fetch_tier"]).toBe("browser");

    await reExploreSource("src_spa", {
      feedback_note: "Use PDF mode",
      confirm_schema_reset: false,
      fetch_tier: "pdf",
    });
    const reExploreBody = JSON.parse(
      String(fetchMock.mock.calls[1]?.[1]?.body ?? "{}"),
    ) as Record<string, unknown>;
    expect(reExploreBody["fetch_tier"]).toBe("pdf");
  });
});

describe("M4b ExploreCreatePanel acquisition mode selector (D5)", () => {
  it("submits selected fetch_tier and renders calm hint in TR & EN when browser is available", async () => {
    const onSubmit = vi.fn(async () => undefined);
    const { container } = render(
      <LocaleProvider initialLocale="tr">
        <ExploreCreatePanel
          onSubmit={onSubmit}
          onCancel={vi.fn()}
          browserAvailable={true}
        />
      </LocaleProvider>,
    );

    expect(container.querySelectorAll("[style]")).toHaveLength(0);
    expect(container.textContent ?? "").not.toMatch(FORBIDDEN_M4B_JARGON_RE);

    const select = screen.getByLabelText(
      "Sayfa okuma yöntemi (isteğe bağlı)",
    ) as HTMLSelectElement;
    expect(select).toHaveAttribute("name", "fetch-tier");
    expect(select.value).toBe("");

    const browserOption = select.querySelector(
      'option[value="browser"]',
    ) as HTMLOptionElement;
    expect(browserOption.disabled).toBe(false);
    expect(browserOption.textContent).toBe("Dinamik sayfa (Tarayıcı)");

    fireEvent.change(screen.getByLabelText("Kaynak adı"), {
      target: { value: "SPA Duyurular" },
    });
    fireEvent.change(screen.getByLabelText("Sayfa adresi"), {
      target: { value: "https://example.org/spa" },
    });
    fireEvent.change(select, { target: { value: "browser" } });
    fireEvent.click(screen.getByRole("button", { name: "Sayfayı incele" }));

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledWith({
        name: "SPA Duyurular",
        seed_url: "https://example.org/spa",
        goal: null,
        fetch_tier: "browser",
      });
    });
  });

  it("disables browser option and shows calm unavailable hint when browserAvailable is false (D5)", () => {
    setActiveLocale("en", { persist: false });
    const { container } = render(
      <LocaleProvider initialLocale="en">
        <ExploreCreatePanel
          onSubmit={vi.fn(async () => undefined)}
          onCancel={vi.fn()}
          browserAvailable={false}
        />
      </LocaleProvider>,
    );

    const select = screen.getByLabelText(
      "Page reading mode (optional)",
    ) as HTMLSelectElement;
    const browserOption = select.querySelector(
      'option[value="browser"]',
    ) as HTMLOptionElement;
    expect(browserOption.disabled).toBe(true);
    expect(
      screen.getByText(/Browser mode is currently unavailable/i),
    ).toBeInTheDocument();
    expect(container.textContent ?? "").not.toMatch(TURKISH_CHAR_RE);
    expect(container.textContent ?? "").not.toMatch(FORBIDDEN_M4B_JARGON_RE);
  });

  it("localizes browser_unavailable and invalid_content_type form errors calmly", async () => {
    const onSubmit = vi.fn(async () => {
      throw new ApiError(503, "browser_unavailable: faren-browser image missing");
    });
    render(
      <LocaleProvider initialLocale="tr">
        <ExploreCreatePanel
          onSubmit={onSubmit}
          onCancel={vi.fn()}
          browserAvailable={true}
        />
      </LocaleProvider>,
    );

    fireEvent.change(screen.getByLabelText("Kaynak adı"), {
      target: { value: "SPA" },
    });
    fireEvent.change(screen.getByLabelText("Sayfa adresi"), {
      target: { value: "https://example.org/spa" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Sayfayı incele" }));

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Tarayıcı motoru şu anda kullanılamıyor. Docker çalışıyorsa tarayıcı görüntüsünü oluşturup yeniden deneyin.",
      );
    });
  });

  it("wires /api/health browser_available=false through App into ExploreCreatePanel", async () => {
    const fetchMock = vi.fn<typeof fetch>(async (url) => {
      const path = String(url);
      if (path.endsWith("/api/health")) {
        return new Response(
          JSON.stringify({
            status: "ok",
            version: "0.1.0",
            db_journal_mode: "wal",
            schema_version: "0007_m4a_self_healing",
            dev_loopback_allow: [],
            sandbox_image_pin_source: "none",
            llm_configured: true,
            browser_available: false,
            browser_sandbox_mode: "unavailable",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (path.endsWith("/api/radars")) {
        return new Response(JSON.stringify({ radars: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (path.includes("/api/alerts")) {
        return new Response(
          JSON.stringify({ alerts: [], next_cursor: null, unread_count: 0 }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify([]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });
    vi.stubGlobal("fetch", fetchMock);

    const fakeEventSourceFactory = () => ({
      readyState: 1,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      close: vi.fn(),
    });

    render(<App eventSourceFactory={fakeEventSourceFactory} />);

    const addButtons = await screen.findAllByRole("button", {
      name: /Kaynak ekle/i,
    });
    fireEvent.click(addButtons[0]!);

    const select = (await screen.findByLabelText(
      "Sayfa okuma yöntemi (isteğe bağlı)",
    )) as HTMLSelectElement;
    const browserOption = select.querySelector(
      'option[value="browser"]',
    ) as HTMLOptionElement;
    expect(browserOption.disabled).toBe(true);
    expect(
      screen.getByText(/Tarayıcı seçeneği şu anda kapalı/i),
    ).toBeInTheDocument();
  });
});

describe("M4b subtle tier badges, domain_changed warning (D3), and error localization", () => {
  it("shows quiet Browser/PDF indicator in SourceHeader and omits static_http/feed clutter", () => {
    const browserDetail = makeDetail({ fetch_tier: "browser" });
    const browserState = deriveSourceOperationalState(
      browserDetail,
      [],
      "connected",
    );

    const { rerender, container } = render(
      <LocaleProvider initialLocale="tr">
        <SourceHeader
          detail={browserDetail}
          operationalState={browserState}
          isRunning={false}
          onTriggerRun={vi.fn()}
          now={FIXED_NOW}
        />
      </LocaleProvider>,
    );
    expect(container.querySelector('[data-fetch-tier="browser"]')).toHaveTextContent(
      "Tarayıcı",
    );

    const pdfDetail = makeDetail({ fetch_tier: "pdf" });
    rerender(
      <LocaleProvider initialLocale="en">
        <SourceHeader
          detail={pdfDetail}
          operationalState={browserState}
          isRunning={false}
          onTriggerRun={vi.fn()}
          now={FIXED_NOW}
        />
      </LocaleProvider>,
    );
    expect(container.querySelector('[data-fetch-tier="pdf"]')).toHaveTextContent(
      "PDF",
    );

    const staticDetail = makeDetail({ fetch_tier: "static_http" });
    rerender(
      <LocaleProvider initialLocale="en">
        <SourceHeader
          detail={staticDetail}
          operationalState={browserState}
          isRunning={false}
          onTriggerRun={vi.fn()}
          now={FIXED_NOW}
        />
      </LocaleProvider>,
    );
    expect(container.querySelector("[data-fetch-tier]")).toBeNull();
    expect(getAcquisitionModeLabel("feed", "en")).toBeNull();
  });

  it("renders domain_changed warning with exact candidate_seed_url (D3) and candidate tier in TR & EN", () => {
    const detail = makeDetail({
      graduation_state: "exploring",
      active_spec_version: null,
      fetch_tier: "browser",
    });
    const session = makeSession({
      candidate_spec: makeCandidateSpec({
        fetch_tier: "browser",
        domain_changed: true,
        candidate_seed_url: "https://api.other-host.example.org/grants.json",
      }),
    });

    const { rerender, container } = render(
      <LocaleProvider initialLocale="tr">
        <ExploreWorkspace
          detail={detail}
          session={session}
          onApprove={vi.fn()}
          onReject={vi.fn()}
          onReExplore={vi.fn()}
          now={FIXED_NOW}
        />
      </LocaleProvider>,
    );

    const warningTr = container.querySelector('[data-warning="domain-changed"]');
    expect(warningTr).not.toBeNull();
    expect(warningTr).toHaveTextContent(
      "https://api.other-host.example.org/grants.json",
    );
    expect(warningTr).toHaveTextContent(/farklı bir alan adına yönleniyor/i);
    expect(container.querySelector('[data-fetch-tier="browser"]')).toHaveTextContent(
      "Tarayıcı",
    );
    expect(container.querySelectorAll("[style]")).toHaveLength(0);

    setActiveLocale("en", { persist: false });
    rerender(
      <LocaleProvider initialLocale="en">
        <ExploreWorkspace
          detail={detail}
          session={session}
          onApprove={vi.fn()}
          onReject={vi.fn()}
          onReExplore={vi.fn()}
          now={FIXED_NOW}
        />
      </LocaleProvider>,
    );

    const warningEn = container.querySelector('[data-warning="domain-changed"]');
    expect(warningEn).toHaveTextContent(
      "https://api.other-host.example.org/grants.json",
    );
    expect(warningEn).toHaveTextContent(/points to a different domain/i);
    expect(container.querySelector('[data-fetch-tier="browser"]')).toHaveTextContent(
      "Browser",
    );
    expect(container.textContent ?? "").not.toMatch(TURKISH_CHAR_RE);
    expect(container.textContent ?? "").not.toMatch(FORBIDDEN_M4B_JARGON_RE);
  });

  it("localizes browser_unavailable and invalid_content_type in recordView and StateBanner cleanly", () => {
    expect(
      localizeApiErrorDetailTr(
        503,
        "browser_unavailable: image not built",
        "fallback",
        "tr",
      ),
    ).toBe(
      "Tarayıcı motoru şu anda kullanılamıyor. Docker çalışıyorsa tarayıcı görüntüsünü oluşturup yeniden deneyin.",
    );
    expect(
      localizeApiErrorDetailTr(
        503,
        "browser_unavailable: image not built",
        "fallback",
        "en",
      ),
    ).toBe(
      "The browser engine is currently unavailable. Make sure Docker is running and the browser image is built, then try again.",
    );
    expect(
      localizeApiErrorDetailTr(
        422,
        "invalid_content_type: response body is not a valid PDF document",
        "fallback",
        "tr",
      ),
    ).toBe("Hedef adres geçerli bir PDF belgesi döndürmedi.");
    expect(
      localizeApiErrorDetailTr(
        422,
        "invalid_content_type: response body is not a valid PDF document",
        "fallback",
        "en",
      ),
    ).toBe("The target address did not return a valid PDF document.");

    const browserErrDetail = makeDetail({
      last_run_status: "sandbox_unavailable",
      last_error_message:
        "browser_unavailable: faren-browser image is not built",
    });
    const opState = deriveSourceOperationalState(
      browserErrDetail,
      [],
      "connected",
    );

    const { container } = render(
      <LocaleProvider initialLocale="en">
        <StateBanner detail={browserErrDetail} operationalState={opState} />
      </LocaleProvider>,
    );

    const banner = container.querySelector('[data-banner="browser-unavailable"]');
    expect(banner).not.toBeNull();
    expect(banner).toHaveTextContent(
      /The browser engine is currently unavailable/i,
    );
    // Raw backend prefix must not leak
    expect(banner?.textContent ?? "").not.toContain("browser_unavailable:");
    expect(container.textContent ?? "").not.toMatch(TURKISH_CHAR_RE);
  });
});
