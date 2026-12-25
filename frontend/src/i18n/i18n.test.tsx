import "@testing-library/jest-dom/vitest";

import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import type {
  ExploreCandidateSpecSummaryDTO,
  ExploreSessionDTO,
  ProbationVerificationDTO,
  RecordSchema,
  SourceDetailDTO,
  SourceSummaryDTO,
} from "../api/sourcesClient";
import { App } from "../App";
import { AppShell } from "../components/AppShell";
import { ChangeFeed } from "../components/ChangeFeed";
import { ExploreCreatePanel } from "../components/ExploreCreatePanel";
import { ExploreWorkspace } from "../components/ExploreWorkspace";
import { LanguageSetting } from "../components/LanguageSetting";
import { RecordsTable } from "../components/RecordsTable";
import {
  RecordsToolbar,
  deriveRecordsFilterCounts,
} from "../components/RecordsToolbar";
import { SourceHeader } from "../components/SourceHeader";
import { StateBanner } from "../components/StateBanner";
import {
  deriveLatestRunDiffs,
  deriveSourceOperationalState,
  localizeProbationBadge,
  type ChangeEventDTO,
  type RecordDTO,
} from "../lib/recordView";
import {
  LOCALE_STORAGE_KEY,
  LocaleProvider,
  detectInitialLocale,
  getActiveLocale,
  setActiveLocale,
} from ".";

const FIXED_NOW = new Date("2026-12-11T11:00:00Z");
const T_RUN = "2026-12-11T09:42:00.000000Z";
const T_PREV = "2026-12-10T08:15:00.000000Z";

const TURKISH_CHAR_RE = /[çğıöşüÇĞİÖŞÜâ]/;
const TURKISH_WORD_RE =
  /\b(?:ve|bir|kaynak|kayıt|kayit|uyarı\w*|özet\w*|vazgeç|kapat|sil|kontrol|yeni|daha|yükle\w*|tümü|filtre\w*|gerekiyor|otomatik|bağlı|başlık|değişiklik\w*|incele\w*|doğrulama|onarım)\b/i;
const FORBIDDEN_EN_JARGON_RE =
  /\b(?:probation|canary|scripted|quarantined|fallback|explorer|rebaseline|repairer|confirmed_drift|needs_attention|patch_ops_json|schema\s+lock)\b/i;

const EN_SCHEMA: RecordSchema = {
  fields: [
    { name: "id", type: "str", required: true, track_changes: true },
    { name: "title", type: "str", required: true, track_changes: true },
    { name: "deadline", type: "date", required: false, track_changes: true },
    { name: "stipend", type: "int", required: false, track_changes: true },
    { name: "url", type: "url", required: false, track_changes: true },
    {
      name: "views",
      type: "int",
      required: false,
      track_changes: false,
      label: "Views",
    },
  ],
};

function collectVisibleCopy(container: HTMLElement): string[] {
  // The language options name each language in itself ("Türkçe"), by design.
  const textRoot = container.cloneNode(true) as HTMLElement;
  textRoot.querySelectorAll("[data-locale-btn]").forEach((node) => node.remove());
  const chunks: string[] = [textRoot.textContent ?? ""];
  for (const attr of ["aria-label", "placeholder", "title"]) {
    for (const el of container.querySelectorAll(`[${attr}]`)) {
      // Ignore the language switcher's own "Türkçe" / "TR" label.
      if (
        el.hasAttribute("data-locale-btn") ||
        el.hasAttribute("data-locale-toggle")
      ) {
        continue;
      }
      chunks.push(el.getAttribute(attr) ?? "");
    }
  }
  return chunks;
}

function assertCleanEnglish(container: HTMLElement): void {
  for (const chunk of collectVisibleCopy(container)) {
    // Strip the language switcher button labels ("TREN" / "TR" / "EN").
    const cleaned = chunk.replace(/\bTR\s*EN\b/g, "");
    expect(cleaned, `Turkish character leaked in "${cleaned}"`).not.toMatch(
      TURKISH_CHAR_RE,
    );
    expect(cleaned, `Turkish word leaked in "${cleaned}"`).not.toMatch(
      TURKISH_WORD_RE,
    );
    expect(cleaned, `Internal jargon leaked in "${cleaned}"`).not.toMatch(
      FORBIDDEN_EN_JARGON_RE,
    );
  }
}

function makeDetail(overrides: Partial<SourceDetailDTO> = {}): SourceDetailDTO {
  return {
    source_id: "src_grants",
    name: "Research Grants",
    seed_url: "https://example.org/grants",
    active_spec_version: 1,
    extractor_kind: "code",
    graduation_state: "scripted",
    health_state: "healthy",
    is_stale: false,
    baseline_established: true,
    consecutive_suspect_runs: 0,
    active_record_count: 2,
    probation_verified_runs: 2,
    probation_required_runs: 2,
    latest_explore_state: "approved",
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
    record_schema: EN_SCHEMA,
    schema_locked: true,
    latest_run_summary: {
      new_count: 1,
      changed_count: 1,
      gone_count: 0,
      total_events: 2,
    },
    latest_probation_failure: null,
    repair_attempts_for_incident: 0,
    latest_repair_attempt: null,
    ...overrides,
  };
}

function makeSummary(
  overrides: Partial<SourceSummaryDTO> = {},
): SourceSummaryDTO {
  return {
    source_id: "src_grants",
    name: "Research Grants",
    seed_url: "https://example.org/grants",
    active_spec_version: 1,
    extractor_kind: "code",
    graduation_state: "scripted",
    health_state: "healthy",
    is_stale: false,
    baseline_established: true,
    consecutive_suspect_runs: 0,
    active_record_count: 2,
    probation_verified_runs: 2,
    probation_required_runs: 2,
    latest_explore_state: "approved",
    last_run_at: T_RUN,
    last_healthy_at: T_RUN,
    last_run_status: "ok",
    radar_id: null,
    schedule_enabled: false,
    schedule_interval_s: 3600,
    next_run_at: null,
    consecutive_fetch_errors: 0,
    notify_on_gone: false,
    ...overrides,
  };
}

const SAMPLE_RECORDS: RecordDTO[] = [
  {
    record_key: "G-101",
    data: {
      id: "G-101",
      title: "Graduate AI Fellowship",
      deadline: "2027-01-15",
      stipend: 4200,
      url: "https://example.org/grants/101",
    },
    status: "active",
    first_seen: T_PREV,
    last_seen: T_RUN,
  },
  {
    record_key: "G-102",
    data: {
      id: "G-102",
      title: "Open Science Microgrant",
      deadline: "2027-02-01",
      stipend: 1500,
      url: "https://example.org/grants/102",
    },
    status: "active",
    first_seen: T_RUN,
    last_seen: T_RUN,
  },
];

const SAMPLE_EVENTS: ChangeEventDTO[] = [
  {
    event_id: "evt_new",
    source_id: "src_grants",
    run_id: "run_2",
    record_key: "G-102",
    kind: "new",
    changed_fields: [],
    before: null,
    after: SAMPLE_RECORDS[1]!.data,
    quarantined: false,
    created_at: T_RUN,
  },
  {
    event_id: "evt_changed",
    source_id: "src_grants",
    run_id: "run_2",
    record_key: "G-101",
    kind: "changed",
    changed_fields: ["stipend"],
    before: { ...SAMPLE_RECORDS[0]!.data, stipend: 3800 },
    after: SAMPLE_RECORDS[0]!.data,
    quarantined: false,
    created_at: T_RUN,
  },
  {
    event_id: "evt_gone",
    source_id: "src_grants",
    run_id: "run_1",
    record_key: "G-099",
    kind: "gone",
    changed_fields: [],
    before: { id: "G-099", title: "Winter Seed Fund" },
    after: null,
    quarantined: false,
    created_at: T_PREV,
  },
  {
    event_id: "evt_bulk",
    source_id: "src_grants",
    run_id: "run_bulk",
    record_key: null,
    kind: "bulk_summary",
    changed_fields: [],
    before: null,
    after: { new_count: 5, gone_count: 4, changed_count: 1 },
    quarantined: false,
    created_at: "2026-12-09T09:00:00.000000Z",
  },
  {
    event_id: "evt_rebaseline",
    source_id: "src_grants",
    run_id: "run_reb",
    record_key: null,
    kind: "incident",
    changed_fields: [],
    before: null,
    after: {
      reason: "manual_rebaseline",
      archived_count: 6,
      new_baseline_count: 6,
    },
    quarantined: false,
    created_at: "2026-12-08T09:00:00.000000Z",
  },
  {
    event_id: "evt_key_drift",
    source_id: "src_grants",
    run_id: "run_kd",
    record_key: null,
    kind: "incident",
    changed_fields: [],
    before: null,
    after: { reason: "key_drift" },
    quarantined: true,
    created_at: "2026-12-07T09:00:00.000000Z",
  },
  {
    event_id: "evt_repair_ex",
    source_id: "src_grants",
    run_id: "run_rep",
    record_key: null,
    kind: "incident",
    changed_fields: [],
    before: null,
    after: { reason: "repair_exhausted", detail: "raw english give_up note" },
    quarantined: true,
    created_at: "2026-12-06T09:00:00.000000Z",
  },
];

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("locale detection and AppShell live switcher", () => {
  it("prioritizes ?lang query param over localStorage and navigator.language", () => {
    window.localStorage.setItem(LOCALE_STORAGE_KEY, "tr");
    expect(
      detectInitialLocale({ search: "?lang=en", navigatorLanguage: "tr-TR" }),
    ).toBe("en");
    expect(
      detectInitialLocale({ search: "?lang=TR", navigatorLanguage: "en-US" }),
    ).toBe("tr");

    expect(
      detectInitialLocale({ search: "", navigatorLanguage: "en-US" }),
    ).toBe("tr");

    window.localStorage.removeItem(LOCALE_STORAGE_KEY);
    expect(
      detectInitialLocale({ search: "", navigatorLanguage: "en-US" }),
    ).toBe("en");
    expect(
      detectInitialLocale({ search: "", navigatorLanguage: "tr-TR" }),
    ).toBe("tr");
    expect(
      detectInitialLocale({ search: "", navigatorLanguage: "de-DE" }),
    ).toBe("en");
  });

  it("handles SecurityError when accessing window.localStorage getter without crashing", () => {
    const originalDescriptor = Object.getOwnPropertyDescriptor(
      window,
      "localStorage",
    );
    Object.defineProperty(window, "localStorage", {
      configurable: true,
      get() {
        throw new DOMException(
          "The operation is insecure.",
          "SecurityError",
        );
      },
    });
    try {
      expect(
        detectInitialLocale({ search: "", navigatorLanguage: "en-US" }),
      ).toBe("en");
      expect(
        detectInitialLocale({ search: "", navigatorLanguage: "tr-TR" }),
      ).toBe("tr");
      expect(
        detectInitialLocale({ search: "?lang=en", navigatorLanguage: "tr-TR" }),
      ).toBe("en");
    } finally {
      if (originalDescriptor !== undefined) {
        Object.defineProperty(window, "localStorage", originalDescriptor);
      }
    }
  });

  it("localizes server probation badge text for EN while keeping TR intact", () => {
    expect(localizeProbationBadge("Doğrulama 1/2", "en")).toBe("Verifying 1/2");
    expect(localizeProbationBadge("Doğrulama 1/2", "tr")).toBe("Doğrulama 1/2");
    expect(localizeProbationBadge(null, "en")).toBeNull();
  });

  it("switches live between TR and EN from the Settings language control, updates the shell and html lang, and persists to localStorage", () => {
    setActiveLocale("tr", { persist: false });

    const { container } = render(
      <LocaleProvider>
        <AppShell
          sources={[makeSummary()]}
          selectedSourceId="src_grants"
          onSelectSource={vi.fn()}
          sseStatus="connected"
          onStartCreate={vi.fn()}
        >
          <LanguageSetting />
        </AppShell>
      </LocaleProvider>,
    );

    expect(document.documentElement.lang).toBe("tr");
    expect(screen.getAllByText("Kaynaklar").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("Canlı")).toBeInTheDocument();

    fireEvent.click(container.querySelector('[data-locale-btn="en"]')!);

    expect(getActiveLocale()).toBe("en");
    expect(document.documentElement.lang).toBe("en");
    expect(window.localStorage.getItem(LOCALE_STORAGE_KEY)).toBe("en");
    expect(screen.getAllByText("Sources").length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText("Live")).toBeInTheDocument();
    assertCleanEnglish(container);

    // Toggle back via the same control
    fireEvent.click(container.querySelector('[data-locale-btn="tr"]')!);
    expect(getActiveLocale()).toBe("tr");
    expect(document.documentElement.lang).toBe("tr");
    expect(window.localStorage.getItem(LOCALE_STORAGE_KEY)).toBe("tr");
    expect(screen.getAllByText("Kaynaklar").length).toBeGreaterThanOrEqual(1);
  });
});

describe("Core workspace views in English (zero Turkish or jargon leaks)", () => {
  it("renders SourceHeader, RecordsToolbar, RecordsTable, and ChangeFeed cleanly in EN", () => {
    setActiveLocale("en", { persist: false });
    const detail = makeDetail();
    const state = deriveSourceOperationalState(detail, SAMPLE_EVENTS, "connected");
    const diffs = deriveLatestRunDiffs(
      SAMPLE_EVENTS,
      detail.last_run_at,
      detail.latest_run_summary,
    );
    const counts = deriveRecordsFilterCounts(SAMPLE_RECORDS, diffs);

    const { container } = render(
      <LocaleProvider>
        <div>
          <SourceHeader
            detail={detail}
            operationalState={state}
            isRunning={false}
            onTriggerRun={vi.fn()}
            now={FIXED_NOW}
          />
          <RecordsToolbar
            query=""
            onQueryChange={vi.fn()}
            filter="all"
            onFilterChange={vi.fn()}
            counts={counts}
            latestRunDiffs={diffs}
            onOpenChanges={vi.fn()}
            hasMoreRecords={false}
            loadedCount={2}
            totalCount={2}
            now={FIXED_NOW}
          />
          <RecordsTable
            detail={detail}
            records={SAMPLE_RECORDS}
            latestRunDiffs={diffs}
            operationalState={state}
            isStale={false}
            hasActiveFilter={false}
            filterMode="all"
            searchQuery=""
            onClearFilters={vi.fn()}
            hasMore={true}
            isLoadingMore={false}
            onLoadMore={vi.fn()}
            isRunning={false}
            onTriggerRun={vi.fn()}
            now={FIXED_NOW}
          />
          <ChangeFeed
            detail={detail}
            events={SAMPLE_EVENTS}
            records={SAMPLE_RECORDS}
            onOpenRecords={vi.fn()}
            hasMore={true}
            isLoadingMore={false}
            onLoadMore={vi.fn()}
            now={FIXED_NOW}
          />
        </div>
      </LocaleProvider>,
    );

    expect(screen.getByText("Check now")).toBeInTheDocument();
    expect(screen.getByText("No AI ($0)")).toBeInTheDocument();
    expect(screen.getByText("Healthy")).toBeInTheDocument();
    expect(screen.getByText("All")).toBeInTheDocument();
    expect(screen.getAllByText("Load more").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("The list turned over")).toBeInTheDocument();
    expect(screen.getByText("Baseline refreshed")).toBeInTheDocument();
    expect(screen.getByText("Automatic repair could not finish.")).toBeInTheDocument();
    expect(screen.queryByText(/raw english give_up note/i)).not.toBeInTheDocument();
    assertCleanEnglish(container);
  });

  it("renders StateBanner operational states cleanly in EN", () => {
    setActiveLocale("en", { persist: false });
    const keyDriftDetail = makeDetail({
      health_state: "needs_attention",
      is_stale: true,
    });
    const keyDriftEvent: ChangeEventDTO = {
      ...SAMPLE_EVENTS.find((evt) => evt.event_id === "evt_key_drift")!,
      created_at: "2026-12-11T10:00:00.000000Z",
    };
    const keyDriftState = deriveSourceOperationalState(
      keyDriftDetail,
      [keyDriftEvent],
      "disconnected",
    );

    const { container, rerender } = render(
      <LocaleProvider>
        <StateBanner
          sourceId={keyDriftDetail.source_id}
          detail={keyDriftDetail}
          operationalState={keyDriftState}
          onRetry={vi.fn()}
          onRebaseline={vi.fn()}
          llmConfigured={true}
          onTriggerRepair={vi.fn()}
        />
      </LocaleProvider>,
    );

    expect(
      screen.getByText("Save current list as new baseline"),
    ).toBeInTheDocument();
    expect(screen.getByText("Try automatic repair")).toBeInTheDocument();
    expect(screen.getByText("Live updates paused.")).toBeInTheDocument();
    assertCleanEnglish(container);

    // Switch to repairing state
    const repairingDetail = makeDetail({
      health_state: "repairing",
      repair_attempts_for_incident: 1,
    });
    const repairingState = deriveSourceOperationalState(
      repairingDetail,
      [],
      "connected",
    );
    rerender(
      <LocaleProvider>
        <StateBanner
          sourceId={repairingDetail.source_id}
          detail={repairingDetail}
          operationalState={repairingState}
          onRetry={vi.fn()}
        />
      </LocaleProvider>,
    );
    expect(
      screen.getByText(/Automatically repairing extractor/),
    ).toBeInTheDocument();
    expect(screen.getByText(/Attempt 1\/2/)).toBeInTheDocument();
    assertCleanEnglish(container);
  });

  it("renders ExploreCreatePanel and ExploreWorkspace states cleanly in EN", () => {
    setActiveLocale("en", { persist: false });

    const candidateSpec: ExploreCandidateSpecSummaryDTO = {
      version: 1,
      record_schema: EN_SCHEMA,
      record_key: ["id"],
      expectations: {
        min_records: 3,
        can_be_empty: false,
        max_drop_ratio: 0.7,
        max_churn_ratio: 0.5,
        min_key_overlap: 0.6,
        min_fill_rate: 0.8,
      },
      extractor_kind: "code",
      fetch_tier: "static_http",
      domain_changed: false,
      candidate_seed_url: null,
      summary: "Extracts grant title, deadline, and stipend.",
    };

    const approvalSession: ExploreSessionDTO = {
      session_id: "exp_en_1",
      source_id: "src_grants",
      state: "awaiting_approval",
      goal: "Track open grants",
      feedback_note: null,
      confirm_schema_reset: false,
      snapshot_bundle_id: "snap_1",
      candidate_spec: candidateSpec,
      preview_records: [SAMPLE_RECORDS[0]!.data],
      preview_record_count: 1,
      explorer_model: "openrouter/free-model",
      turns_used: 2,
      total_tokens: 4200,
      failure_reason: null,
      started_at: T_PREV,
      finished_at: null,
      updated_at: T_RUN,
    };

    const failureVerification: ProbationVerificationDTO = {
      verification_id: "ver_1",
      source_id: "src_grants",
      spec_version: 1,
      run_id: "run_fail",
      bundle_id: "snap_1",
      record_set_fingerprint: "fp_en_1",
      outcome: "failed",
      overlap_score: 0.5,
      grounded_canary_count: 3,
      canary_model: "openrouter/free-model",
      used_distinct_model: true,
      llm_calls: 1,
      total_tokens: 1200,
      detail: "canary_mismatch: stipend differed on G-101",
      diff_table: [
        {
          key: "G-101",
          field: "stipend",
          canary_value: 4500,
          extractor_value: 4200,
          status: "mismatch",
        },
      ],
      created_at: T_RUN,
    };

    const { container } = render(
      <LocaleProvider>
        <div>
          <ExploreCreatePanel onSubmit={vi.fn()} onCancel={vi.fn()} />
          <ExploreWorkspace
            detail={makeDetail({
              graduation_state: "exploring",
              active_spec_version: null,
            })}
            session={approvalSession}
            onApprove={vi.fn()}
            onReject={vi.fn()}
            onReExplore={vi.fn()}
            onDeleteSource={vi.fn()}
            now={FIXED_NOW}
          />
          <ExploreWorkspace
            detail={makeDetail({
              graduation_state: "exploring",
              latest_probation_failure: failureVerification,
            })}
            session={null}
            onApprove={vi.fn()}
            onReject={vi.fn()}
            onReExplore={vi.fn()}
            now={FIXED_NOW}
          />
        </div>
      </LocaleProvider>,
    );

    expect(screen.getByText("Add new source")).toBeInTheDocument();
    expect(screen.getByText("Approve & start monitoring")).toBeInTheDocument();
    expect(screen.getByText("Independent Verification Comparison")).toBeInTheDocument();
    expect(
      screen.getByText(/Independent verification mismatch: stipend differed on G-101/),
    ).toBeInTheDocument();
    assertCleanEnglish(container);
  });

  it("switches a live App shell from TR to EN cleanly", async () => {
    setActiveLocale("tr", { persist: false });

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.includes("/api/sources")) {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/radars")) {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/alerts")) {
        return new Response(
          JSON.stringify({ items: [], next_cursor: null, unread_count: 0 }),
          {
            status: 200,
            headers: { "Content-Type": "application/json" },
          },
        );
      }
      return new Response(
        JSON.stringify({ status: "ok", llm_configured: true }),
        {
          status: 200,
          headers: { "Content-Type": "application/json" },
        },
      );
    });
    vi.stubGlobal("fetch", fetchMock);

    const fakeEventSourceFactory = () =>
      ({
        onopen: null,
        onerror: null,
        onmessage: null,
        close: vi.fn(),
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
      }) as unknown as EventSource;

    const { container } = render(
      <App eventSourceFactory={fakeEventSourceFactory} now={FIXED_NOW} />,
    );

    await waitFor(() => {
      expect(screen.getByText("Henüz izlenen kaynak yok.")).toBeInTheDocument();
    });

    // M8: the control itself lives in Settings (covered by LanguageSetting.test.tsx); here the
    // whole live App must follow an active-locale change without a reload.
    act(() => {
      setActiveLocale("en", { persist: false });
    });
    await waitFor(() => {
      expect(screen.getByText("No monitored sources yet.")).toBeInTheDocument();
    });
    expect(document.documentElement.lang).toBe("en");
    assertCleanEnglish(container);
  });
});
