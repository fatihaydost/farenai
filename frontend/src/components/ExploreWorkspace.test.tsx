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

import {
  ApiError,
  type ExploreCandidateSpecSummaryDTO,
  type ExploreSessionDTO,
  type ProbationStatusResponse,
  type ProbationVerificationDTO,
  type RecordSchema,
  type SourceDetailDTO,
} from "../api/sourcesClient";
import { ExploreCreatePanel } from "./ExploreCreatePanel";
import { ExploreWorkspace } from "./ExploreWorkspace";
import { CompassIcon, PlusIcon, ShieldCheckIcon } from "./Icons";

const FIXED_NOW = new Date("2026-12-10T11:00:00Z");
const T_START = "2026-12-10T09:15:00.000000Z";
const T_UPDATE = "2026-12-10T09:17:30.000000Z";
const T_FAIL = "2026-12-10T10:05:00.000000Z";

const FORBIDDEN_EN_ARCH_RE = /\b(?:probation|schema\s+lock|canary|explorer)\b/i;

const SAMPLE_SCHEMA: RecordSchema = {
  fields: [
    { name: "id", type: "str", required: true, track_changes: true, label: "Burs Kodu" },
    { name: "title", type: "str", required: true, track_changes: true, label: "Burs Adı" },
    { name: "deadline", type: "date", required: true, track_changes: true, label: "Bitiş Tarihi" },
    { name: "stipend", type: "int", required: true, track_changes: true, label: "Aylık Destek" },
    { name: "gpa_min", type: "float", required: false, track_changes: true, label: "Asgari Not" },
    { name: "remote_ok", type: "bool", required: false, track_changes: true, label: "Uzaktan" },
    { name: "url", type: "url", required: true, track_changes: true, label: "Duyuru Bağlantısı" },
    { name: "views_text", type: "str", required: false, track_changes: false, label: "Görüntülenme" },
  ],
};

function makeDetail(overrides: Partial<SourceDetailDTO> = {}): SourceDetailDTO {
  return {
    source_id: "src_burs_new",
    name: "Üniversite Burs Duyuruları",
    seed_url: "https://ornek.edu.tr/duyurular",
    active_spec_version: null,
    extractor_kind: null,
    graduation_state: "exploring",
    health_state: "healthy",
    is_stale: false,
    baseline_established: false,
    consecutive_suspect_runs: 0,
    active_record_count: 0,
    probation_verified_runs: 0,
    probation_required_runs: 2,
    latest_explore_state: "running",
    last_run_at: null,
    last_healthy_at: null,
    last_run_status: null,
    radar_id: null,
    schedule_enabled: false,
    schedule_interval_s: 3600,
    notify_on_gone: false,
    next_run_at: null,
    consecutive_fetch_errors: 0,
    last_error_message: null,
    record_key: [],
    record_schema: null,
    schema_locked: false,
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
      min_records: 3,
      can_be_empty: false,
      max_drop_ratio: 0.7,
      max_churn_ratio: 0.65,
      min_key_overlap: 0.6,
      min_fill_rate: 0.8,
    },
    extractor_kind: "code",
    fetch_tier: "static_http",
    domain_changed: false,
    candidate_seed_url: null,
    summary: "Burs kartlarından kod, ad, tarih ve aylık destek alanlarını çıkarır.\nEk satır temizlenir.",
    ...overrides,
  };
}

function makeSession(overrides: Partial<ExploreSessionDTO> = {}): ExploreSessionDTO {
  return {
    session_id: "exp_01",
    source_id: "src_burs_new",
    state: "running",
    goal: "Burs başlıkları ve tarihler",
    feedback_note: null,
    confirm_schema_reset: false,
    snapshot_bundle_id: "snap_01",
    candidate_spec: null,
    preview_records: [],
    preview_record_count: 0,
    explorer_model: "openrouter/free-model",
    turns_used: 3,
    total_tokens: 12450,
    failure_reason: null,
    started_at: T_START,
    finished_at: null,
    updated_at: T_UPDATE,
    ...overrides,
  };
}

function makeFailureVerification(
  overrides: Partial<ProbationVerificationDTO> = {},
): ProbationVerificationDTO {
  return {
    verification_id: "ver_fail_01",
    source_id: "src_burs_new",
    spec_version: 1,
    run_id: "run_02",
    bundle_id: "snap_02",
    record_set_fingerprint: "fp_abc123",
    outcome: "failed",
    overlap_score: 0.33,
    grounded_canary_count: 3,
    canary_model: "openrouter/verifier-model",
    used_distinct_model: true,
    llm_calls: 2,
    total_tokens: 4100,
    diff_table: [
      {
        key: "SCH-2026-01",
        field: "stipend",
        canary_value: 2500,
        extractor_value: 2500,
        status: "matched",
      },
      {
        key: "SCH-2026-02",
        field: "stipend",
        canary_value: 3200,
        extractor_value: 1850,
        status: "mismatch",
      },
      {
        key: "SCH-2026-03",
        field: "deadline",
        canary_value: "2026-12-20",
        extractor_value: null,
        status: "missing",
      },
    ],
    detail: "Tutar sütunu kaydı ve bir kayıt eksik çıkarıldı.\nSatır sonu temizlenmeli.",
    created_at: T_FAIL,
    ...overrides,
  };
}

function assertAllFormControlsHaveExplicitLabelsAndNames(container: HTMLElement): void {
  const controls = container.querySelectorAll<
    HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement
  >("input, textarea, select");
  for (const control of controls) {
    expect(control.id.trim().length, "control must have non-empty id").toBeGreaterThan(0);
    expect(control.name.trim().length, "control must have non-empty name").toBeGreaterThan(0);
    const pairedLabel = container.querySelector(`label[for="${control.id}"]`);
    expect(pairedLabel, `missing <label htmlFor="${control.id}">`).not.toBeNull();
  }
}

function assertNoForbiddenEnglishTerms(container: HTMLElement): void {
  expect(container.textContent ?? "").not.toMatch(FORBIDDEN_EN_ARCH_RE);
  const labeledEls = container.querySelectorAll("[aria-label]");
  for (const el of labeledEls) {
    expect(el.getAttribute("aria-label") ?? "").not.toMatch(FORBIDDEN_EN_ARCH_RE);
  }
}

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

describe("M2c Icons", () => {
  it("renders PlusIcon, CompassIcon, and ShieldCheckIcon as decorative inline SVGs with zero inline styles", () => {
    const { container } = render(
      <div>
        <PlusIcon />
        <CompassIcon />
        <ShieldCheckIcon className="ok" size={18} />
      </div>,
    );

    expect(container.querySelectorAll("[style]")).toHaveLength(0);
    const svgs = container.querySelectorAll("svg");
    expect(svgs).toHaveLength(3);
    for (const svg of svgs) {
      expect(svg).toHaveClass("i");
      expect(svg).toHaveAttribute("aria-hidden", "true");
      expect(svg).toHaveAttribute("focusable", "false");
    }
    expect(svgs[2]).toHaveClass("i", "ok");
    expect(svgs[2]).toHaveAttribute("width", "18");
    expect(svgs[2]).toHaveAttribute("height", "18");
  });
});

describe("ExploreCreatePanel", () => {
  it("renders Yeni kaynak ekle form with explicit id, name, htmlFor, placeholders, and zero inline styles", () => {
    const { container } = render(
      <ExploreCreatePanel onSubmit={vi.fn(async () => undefined)} onCancel={vi.fn()} />,
    );

    expect(container.querySelectorAll("[style]")).toHaveLength(0);
    assertNoForbiddenEnglishTerms(container);

    const heading = screen.getByRole("heading", { level: 1, name: "Yeni kaynak ekle" });
    expect(heading).toBeInTheDocument();
    const section = container.querySelector("section.explore-panel.explore-create-panel");
    expect(section).not.toBeNull();
    expect(section).toHaveAttribute("aria-labelledby", heading.id);

    const nameInput = screen.getByLabelText("Kaynak adı") as HTMLInputElement;
    const urlInput = screen.getByLabelText("Sayfa adresi") as HTMLInputElement;
    const goalInput = screen.getByLabelText(
      "Ne takip edilsin? (isteğe bağlı)",
    ) as HTMLTextAreaElement;

    expect(nameInput).toHaveAttribute("name", "source-name");
    expect(nameInput).toHaveAttribute("maxlength", "120");
    expect(nameInput).toBeRequired();
    expect(nameInput).toHaveAttribute("placeholder", "Örn: Üniversite Burs Duyuruları");

    expect(urlInput).toHaveAttribute("name", "seed-url");
    expect(urlInput).toHaveAttribute("type", "url");
    expect(urlInput).toBeRequired();
    expect(urlInput).toHaveAttribute("placeholder", "https://ornek.edu.tr/duyurular");

    expect(goalInput.tagName).toBe("TEXTAREA");
    expect(goalInput).toHaveAttribute("name", "explore-goal");
    expect(goalInput).toHaveAttribute("rows", "2");
    expect(goalInput).toHaveAttribute("maxlength", "500");
    expect(goalInput).toHaveAttribute(
      "placeholder",
      "Örn: Burs başlıkları, son başvuru tarihleri ve aylık tutarlar",
    );

    assertAllFormControlsHaveExplicitLabelsAndNames(container);
  });

  it("validates blank name, invalid URL schemes, userinfo URLs, and goal length client-side before calling onSubmit", () => {
    const onSubmit = vi.fn(async () => undefined);
    const { container } = render(
      <ExploreCreatePanel onSubmit={onSubmit} onCancel={vi.fn()} />,
    );

    const nameInput = screen.getByLabelText("Kaynak adı");
    const urlInput = screen.getByLabelText("Sayfa adresi");
    const goalInput = screen.getByLabelText("Ne takip edilsin? (isteğe bağlı)");
    const submitBtn = screen.getByRole("button", { name: "Sayfayı incele" });

    // 1. Nothing filled in; the message goes away as soon as the user types
    fireEvent.click(submitBtn);
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByRole("alert")).toHaveAttribute("data-error", "explore-form");
    fireEvent.change(urlInput, { target: { value: "https://ornek.edu.tr/duyurular" } });
    expect(screen.queryByRole("alert")).toBeNull();

    // 2. Non-http(s) URL
    fireEvent.change(nameInput, { target: { value: "Burslar" } });
    fireEvent.change(urlInput, { target: { value: "javascript:alert(1)" } });
    fireEvent.click(submitBtn);
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByRole("alert")).toHaveAttribute("data-error", "explore-form");

    // 3. Relative path without a host
    fireEvent.change(urlInput, { target: { value: "/duyurular" } });
    fireEvent.click(submitBtn);
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByRole("alert")).toHaveAttribute("data-error", "explore-form");

    // 4. URL containing userinfo (user:pass@ and bare @)
    fireEvent.change(urlInput, {
      target: { value: "https://user:secret@ornek.edu.tr/duyurular" },
    });
    fireEvent.click(submitBtn);
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByRole("alert")).toHaveAttribute("data-error", "explore-form");

    fireEvent.change(urlInput, {
      target: { value: "https://@ornek.edu.tr/duyurular" },
    });
    fireEvent.click(submitBtn);
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByRole("alert")).toHaveAttribute("data-error", "explore-form");

    // 5. Goal exceeding 500 chars
    fireEvent.change(urlInput, {
      target: { value: "https://ornek.edu.tr/@bolum/duyurular" },
    });
    fireEvent.change(goalInput, { target: { value: "a".repeat(501) } });
    fireEvent.click(submitBtn);
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByRole("alert")).toHaveAttribute("data-error", "explore-form");

    assertNoForbiddenEnglishTerms(container);
  });

  it("suggests the site as the name without replacing a typed one", () => {
    render(<ExploreCreatePanel onSubmit={vi.fn()} onCancel={vi.fn()} />);
    const url = screen.getByLabelText("Sayfa adresi");
    const name = screen.getByLabelText("Kaynak adı");
    fireEvent.change(url, { target: { value: "www.example.org/duyurular" } });
    fireEvent.blur(url);
    expect(name).toHaveValue("example.org");

    fireEvent.change(name, { target: { value: "Burslar" } });
    fireEvent.change(url, { target: { value: "example.com" } });
    fireEvent.blur(url);
    expect(name).toHaveValue("Burslar");
  });

  it("submits trimmed payload (allowing @ in path) and sends goal: null when blank", async () => {
    const onSubmit = vi.fn(async () => ({ ok: true }));
    render(<ExploreCreatePanel onSubmit={onSubmit} onCancel={vi.fn()} />);

    fireEvent.change(screen.getByLabelText("Kaynak adı"), {
      target: { value: "  Burs Duyuruları  " },
    });
    fireEvent.change(screen.getByLabelText("Sayfa adresi"), {
      target: { value: "  https://ornek.edu.tr/@bolum/duyurular?q=a@b  " },
    });
    fireEvent.change(screen.getByLabelText("Ne takip edilsin? (isteğe bağlı)"), {
      target: { value: "   " },
    });

    fireEvent.click(screen.getByRole("button", { name: "Sayfayı incele" }));

    await waitFor(() => {
      expect(onSubmit).toHaveBeenCalledTimes(1);
    });
    expect(onSubmit).toHaveBeenCalledWith({
      name: "Burs Duyuruları",
      seed_url: "https://ornek.edu.tr/@bolum/duyurular?q=a@b",
      goal: null,
      fetch_tier: null,
    });
  });

  it("preserves all inputs and displays sanitized single-line error when onSubmit rejects synchronously with 409/422/503 (D3)", async () => {
    const onSubmit = vi
      .fn<() => Promise<unknown>>()
      .mockRejectedValueOnce(
        new ApiError(503, "LLM yapılandırılmadı.\nLütfen anahtar ekleyin."),
      )
      .mockRejectedValueOnce(new ApiError(409, "Başka bir inceleme zaten sürüyor"));

    render(<ExploreCreatePanel onSubmit={onSubmit} onCancel={vi.fn()} />);

    const nameInput = screen.getByLabelText("Kaynak adı") as HTMLInputElement;
    const urlInput = screen.getByLabelText("Sayfa adresi") as HTMLInputElement;
    const goalInput = screen.getByLabelText(
      "Ne takip edilsin? (isteğe bağlı)",
    ) as HTMLTextAreaElement;

    fireEvent.change(nameInput, { target: { value: "Burs Panosu" } });
    fireEvent.change(urlInput, { target: { value: "https://ornek.edu.tr/burs" } });
    fireEvent.change(goalInput, { target: { value: "Başlık ve tutar" } });

    fireEvent.click(screen.getByRole("button", { name: "Sayfayı incele" }));

    await waitFor(() => {
      const alert = screen.getByRole("alert");
      expect(alert).toHaveAttribute("data-error", "explore-form");
      expect(alert).toHaveTextContent("LLM yapılandırılmadı. Lütfen anahtar ekleyin.");
    });

    // Inputs remain intact after synchronous rejection
    expect(nameInput.value).toBe("Burs Panosu");
    expect(urlInput.value).toBe("https://ornek.edu.tr/burs");
    expect(goalInput.value).toBe("Başlık ve tutar");

    // Second rejection (409) updates inline alert while preserving inputs
    fireEvent.click(screen.getByRole("button", { name: "Sayfayı incele" }));
    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Başka bir inceleme zaten sürüyor",
      );
    });
    expect(nameInput.value).toBe("Burs Panosu");
  });

  it("shows Başlatılıyor… busy state while submitting and invokes onCancel on Vazgeç", async () => {
    let resolveSubmit: () => void = () => undefined;
    const onSubmit = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          resolveSubmit = resolve;
        }),
    );
    const onCancel = vi.fn();

    const { rerender } = render(
      <ExploreCreatePanel onSubmit={onSubmit} onCancel={onCancel} />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Vazgeç" }));
    expect(onCancel).toHaveBeenCalledTimes(1);

    fireEvent.change(screen.getByLabelText("Kaynak adı"), {
      target: { value: "Burslar" },
    });
    fireEvent.change(screen.getByLabelText("Sayfa adresi"), {
      target: { value: "https://ornek.edu.tr/duyurular" },
    });

    fireEvent.click(screen.getByRole("button", { name: "Sayfayı incele" }));

    const busyBtn = await screen.findByRole("button", { name: "Başlatılıyor…" });
    expect(busyBtn).toBeDisabled();
    expect(busyBtn).toHaveAttribute("aria-busy", "true");

    resolveSubmit();
    await waitFor(() => {
      expect(screen.getByRole("button", { name: "Sayfayı incele" })).not.toBeDisabled();
    });

    // External isSubmitting prop also disables primary CTA
    rerender(
      <ExploreCreatePanel
        onSubmit={onSubmit}
        onCancel={onCancel}
        isSubmitting={true}
      />,
    );
    const externalBusyBtn = screen.getByRole("button", { name: "Başlatılıyor…" });
    expect(externalBusyBtn).toBeDisabled();
    expect(externalBusyBtn).toHaveAttribute("aria-busy", "true");
  });

  it("blocks rapid synchronous double-submit and safely handles unmount while onSubmit is pending or rejects", async () => {
    let resolveFirst: () => void = () => undefined;
    const onSubmitPending = vi.fn(
      () =>
        new Promise<void>((resolve) => {
          resolveFirst = resolve;
        }),
    );

    const { container, unmount } = render(
      <ExploreCreatePanel onSubmit={onSubmitPending} onCancel={vi.fn()} />,
    );

    fireEvent.change(screen.getByLabelText("Kaynak adı"), {
      target: { value: "Çift Gönderim Testi" },
    });
    fireEvent.change(screen.getByLabelText("Sayfa adresi"), {
      target: { value: "https://ornek.edu.tr/duyurular" },
    });

    const form = container.querySelector("form") as HTMLFormElement;
    // Two synchronous submits in the same tick before React re-renders disabled state
    fireEvent.submit(form);
    fireEvent.submit(form);
    expect(onSubmitPending).toHaveBeenCalledTimes(1);

    // Unmount while resolve is still in flight
    unmount();
    resolveFirst();
    await Promise.resolve();

    // Unmount while rejection is in flight
    let rejectSecond: (reason?: unknown) => void = () => undefined;
    const onSubmitRejecting = vi.fn(
      () =>
        new Promise<void>((_resolve, reject) => {
          rejectSecond = reject;
        }),
    );
    const second = render(
      <ExploreCreatePanel onSubmit={onSubmitRejecting} onCancel={vi.fn()} />,
    );
    fireEvent.change(screen.getByLabelText("Kaynak adı"), {
      target: { value: "Ayrılma Testi" },
    });
    fireEvent.change(screen.getByLabelText("Sayfa adresi"), {
      target: { value: "https://ornek.edu.tr/duyurular" },
    });
    fireEvent.click(screen.getByRole("button", { name: "Sayfayı incele" }));
    expect(onSubmitRejecting).toHaveBeenCalledTimes(1);

    second.unmount();
    rejectSecond(new ApiError(503, "Sunucu kapalı"));
    await Promise.resolve();
  });
});

describe("ExploreWorkspace — Sub-state A (running)", () => {
  it("renders live running status card with tr-TR turn & token progress and Turkish sandbox copy", () => {
    const detail = makeDetail();
    const session = makeSession({
      state: "running",
      turns_used: 3,
      total_tokens: 12450,
    });

    const { container } = render(
      <ExploreWorkspace
        detail={detail}
        session={session}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onReExplore={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(container.querySelectorAll("[style]")).toHaveLength(0);
    assertNoForbiddenEnglishTerms(container);

    const card = container.querySelector('[data-explore-state="running"]');
    expect(card).not.toBeNull();
    expect(card).toHaveAttribute("role", "status");
    expect(card).toHaveAttribute("aria-live", "polite");
    expect(card).toHaveClass("explore-card", "explore-card--running");

    expect(
      screen.getByRole("heading", { name: "Sayfa inceleniyor" }),
    ).toBeInTheDocument();
    expect(card).toHaveTextContent("Tur 3/8 · 12.450 token");
    expect(card).toHaveTextContent(
      "Sayfa yapısı çözümleniyor, çıkarıcı kod ağsız Docker sandbox içinde test ediliyor.",
    );
    expect(card?.querySelector(".spin")).not.toBeNull();
  });
});

describe("ExploreWorkspace — Sub-state B (awaiting_approval)", () => {
  it("renders preview table honoring FieldDef.label, safe URL checks, 10-row cap, şema kilidi summary, expectations, and Model notu", () => {
    const detail = makeDetail({ latest_explore_state: "awaiting_approval" });
    const spec = makeCandidateSpec();
    const previewRecords = Array.from({ length: 12 }, (_, idx) => ({
      id: `SCH-2026-${String(idx + 1).padStart(2, "0")}`,
      title: `Burs Programı ${idx + 1}`,
      deadline: "2026-12-15",
      stipend: 2000 + idx * 100,
      gpa_min: 3.25,
      remote_ok: idx % 2 === 0,
      url:
        idx === 0
          ? "https://ornek.edu.tr/burs/1"
          : idx === 1
            ? "javascript:alert(1)"
            : idx === 2
              ? "/relative/unsafe"
              : `https://ornek.edu.tr/burs/${idx + 1}`,
      views_text: `${idx + 100} görüntülenme`,
    }));

    const session = makeSession({
      state: "awaiting_approval",
      candidate_spec: spec,
      preview_records: previewRecords,
      preview_record_count: 12,
      turns_used: 4,
      total_tokens: 18900,
    });

    const { container } = render(
      <ExploreWorkspace
        detail={detail}
        session={session}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onReExplore={vi.fn()}
        onDeleteSource={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(container.querySelectorAll("[style]")).toHaveLength(0);
    assertNoForbiddenEnglishTerms(container);

    const workspace = container.querySelector('[data-explore-state="awaiting_approval"]');
    expect(workspace).not.toBeNull();

    // Banner copy
    expect(workspace).toHaveTextContent("İzlemek istediğiniz kayıtlar bunlar mı?");
    expect(workspace).toHaveTextContent(
      "Onayladığınızda FarenAI sayfayı kendiliğinden kontrol eder ve değişiklikleri bildirir. İlk 2 kontrol bağımsız bir modelle ayrıca doğrulanır.",
    );

    // Preview section meta
    expect(workspace).toHaveTextContent("ilk 10 gösteriliyor · 12 örnek kayıt · 4 tur · 18.900 token");

    // Table headers honor FieldDef.label and include track_changes: false (views_text) clearly marked as İzlenmez
    const table = screen.getByRole("table");
    const headerCells = within(table).getAllByRole("columnheader");
    const headers = headerCells.map((th) =>
      (th.textContent ?? "").replace(/\s+/g, " ").trim(),
    );
    expect(headers).toEqual([
      "Burs Adı",
      "Bitiş Tarihi",
      "Aylık Destek",
      "Asgari Not",
      "Uzaktan",
      "Görüntülenme İzlenmez",
      "Bağlantı",
    ]);

    const untrackedHeader = headerCells[5];
    expect(untrackedHeader).toHaveClass("col-untracked");
    expect(untrackedHeader).toHaveAttribute("data-untracked", "true");
    expect(untrackedHeader?.querySelector(".explore-col-hint")).toHaveTextContent(
      "İzlenmez",
    );

    // Capped at 10 rows even though 12 records were provided
    const bodyRows = within(table).getAllByRole("row").slice(1);
    expect(bodyRows).toHaveLength(10);
    expect(bodyRows[0]).toHaveTextContent("Burs Programı 1");
    expect(bodyRows[0]).toHaveTextContent("SCH-2026-01");
    expect(bodyRows[0]).toHaveTextContent("15 Ara 2026");
    expect(bodyRows[0]).toHaveTextContent("2.000");
    expect(bodyRows[0]).toHaveTextContent("3,25");
    expect(bodyRows[0]).toHaveTextContent("Evet");
    expect(bodyRows[0]).toHaveTextContent("100 görüntülenme");
    const untrackedCell = bodyRows[0]?.querySelector("td.col-untracked");
    expect(untrackedCell).not.toBeNull();
    expect(untrackedCell).toHaveAttribute("data-untracked", "true");
    expect(untrackedCell).toHaveTextContent("100 görüntülenme");
    expect(within(table).queryByText("Burs Programı 11")).toBeNull();

    // Safe URL check: row 0 has link, rows 1 (javascript:) & 2 (relative) have NO link
    const row0Link = within(bodyRows[0]!).getByRole("link");
    expect(row0Link).toHaveAttribute("href", "https://ornek.edu.tr/burs/1");
    expect(row0Link).toHaveAttribute("rel", "noopener noreferrer");
    expect(within(bodyRows[1]!).queryByRole("link")).toBeNull();
    expect(within(bodyRows[2]!).queryByRole("link")).toBeNull();

    // Responsive mobile cards parity (also capped at 10 and marks untracked field clearly)
    const mobileList = container.querySelector("ul.cards");
    expect(mobileList).not.toBeNull();
    const mobileCards = within(mobileList as HTMLElement).getAllByRole("listitem");
    expect(mobileCards).toHaveLength(10);
    const untrackedCardField = mobileCards[0]?.querySelector(".card-field--untracked");
    expect(untrackedCardField).not.toBeNull();
    expect(untrackedCardField).toHaveAttribute("data-untracked", "true");
    expect(untrackedCardField).toHaveTextContent("Görüntülenme");
    expect(untrackedCardField).toHaveTextContent("İzlenmez");
    expect(untrackedCardField).toHaveTextContent("100 görüntülenme");

    // Section 2: Schema Lock & Expectations
    const schemaSection = container.querySelector('[data-section="schema-lock"]');
    expect(schemaSection).not.toBeNull();
    expect(schemaSection).toHaveTextContent("Kayıtları ayırt eden alan:");
    expect(schemaSection?.querySelector(".explore-key-badge")).toHaveAttribute(
      "data-key-field",
      "id",
    );

    // Field tags: Zorunlu, Değişiklik izlenir, İzlenmez, types
    const viewsItem = schemaSection?.querySelector('[data-field-name="views_text"]');
    expect(viewsItem).not.toBeNull();
    expect(viewsItem).toHaveTextContent("Görüntülenme");
    expect(viewsItem).toHaveTextContent("Metin");
    expect(viewsItem).toHaveTextContent("İzlenmez");
    expect(viewsItem).not.toHaveTextContent("Zorunlu");

    const titleItem = schemaSection?.querySelector('[data-field-name="title"]');
    expect(titleItem).toHaveTextContent("Burs Adı");
    expect(titleItem).toHaveTextContent("Zorunlu");
    expect(titleItem).toHaveTextContent("Değişiklik izlenir");

    // Expectations copy
    expect(schemaSection).toHaveTextContent(
      "En az 3 kayıt · En fazla %65 değişim · Boş liste yasak",
    );

    // Collapsible Model notu with sanitized single-line summary
    const detailsEl = container.querySelector("details.explore-model-note");
    expect(detailsEl).not.toBeNull();
    expect(detailsEl?.querySelector("summary")).toHaveTextContent("Modelin notunu göster");
    expect(detailsEl).toHaveTextContent(
      "Burs kartlarından kod, ad, tarih ve aylık destek alanlarını çıkarır. Ek satır temizlenir.",
    );
  });

  it("renders empty preview note, Boş liste izinli, and no model note when the summary is blank", () => {
    const detail = makeDetail({ latest_explore_state: "awaiting_approval" });
    const spec = makeCandidateSpec({
      summary: "   \n  ",
      expectations: {
        min_records: 0,
        can_be_empty: true,
        max_drop_ratio: 0.7,
        max_churn_ratio: 0.5,
        min_key_overlap: 0.6,
        min_fill_rate: 0.8,
      },
    });
    const session = makeSession({
      state: "awaiting_approval",
      candidate_spec: spec,
      preview_records: [],
      preview_record_count: 0,
    });

    const { container } = render(
      <ExploreWorkspace
        detail={detail}
        session={session}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onReExplore={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(screen.queryByRole("table")).toBeNull();
    expect(container.querySelector('[data-empty="preview-records"]')).toBeInTheDocument();
    expect(container).toHaveTextContent(
      "En az 0 kayıt · En fazla %50 değişim · Boş liste izinli",
    );
    expect(container.querySelector("details.explore-model-note")).toBeNull();
  });

  it("lets the user switch off change tracking per field before approving", () => {
    const onApprove = vi.fn();
    const session = makeSession({
      session_id: "exp_track_1",
      state: "awaiting_approval",
      candidate_spec: makeCandidateSpec(),
      preview_records: [{ id: "1", title: "Deneme", deadline: "2026-12-01", stipend: 1000, url: "https://ornek.edu.tr/1" }],
      preview_record_count: 1,
    });
    render(
      <ExploreWorkspace
        detail={makeDetail({ active_spec_version: null, latest_explore_state: "awaiting_approval" })}
        session={session}
        onApprove={onApprove}
        onReject={vi.fn()}
        onReExplore={vi.fn()}
        onDeleteSource={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    const toggles = screen.getAllByRole("button", { name: /değişiklikleri izleniyor/ });
    expect(toggles.length).toBeGreaterThan(1);
    const firstToggle = toggles[0] as HTMLElement;
    expect(firstToggle).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(firstToggle);
    expect(firstToggle).toHaveAttribute("aria-pressed", "false");
    expect(firstToggle).toHaveTextContent("İzlenmez");
    const fieldName = firstToggle.closest("li")?.getAttribute("data-field-name");
    expect(fieldName).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Onayla ve izlemeyi başlat" }));
    expect(onApprove).toHaveBeenCalledWith("exp_track_1", {
      untrackedFields: [fieldName],
      scheduleIntervalS: 3600,
    });

    // Switching it back on approves with no overrides.
    fireEvent.click(firstToggle);
    fireEvent.click(screen.getByRole("button", { name: "Onayla ve izlemeyi başlat" }));
    expect(onApprove).toHaveBeenLastCalledWith("exp_track_1", { scheduleIntervalS: 3600 });
  });

  it("handles approve, inline feedback retry, cancel, and unapproved-only Kaynağı sil", () => {
    const onApprove = vi.fn();
    const onReject = vi.fn();
    const onDeleteSource = vi.fn();

    const detail = makeDetail({
      active_spec_version: null,
      latest_explore_state: "awaiting_approval",
    });
    const session = makeSession({
      session_id: "exp_approve_1",
      state: "awaiting_approval",
      candidate_spec: makeCandidateSpec(),
      preview_records: [{ id: "1", title: "Deneme", deadline: "2026-12-01", stipend: 1000, url: "https://ornek.edu.tr/1" }],
      preview_record_count: 1,
    });

    const { container, rerender } = render(
      <ExploreWorkspace
        detail={detail}
        session={session}
        onApprove={onApprove}
        onReject={onReject}
        onReExplore={vi.fn()}
        onDeleteSource={onDeleteSource}
        now={FIXED_NOW}
      />,
    );

    // Approve
    fireEvent.click(screen.getByRole("button", { name: "Onayla ve izlemeyi başlat" }));
    expect(onApprove).toHaveBeenCalledWith("exp_approve_1", { scheduleIntervalS: 3600 });

    // The user picks how often the page is checked, or turns automatic checks off
    const interval = screen.getByLabelText("Sayfa ne sıklıkla kontrol edilsin?");
    fireEvent.change(interval, { target: { value: "0" } });
    fireEvent.click(screen.getByRole("button", { name: "Onayla ve izlemeyi başlat" }));
    expect(onApprove).toHaveBeenLastCalledWith("exp_approve_1", { scheduleEnabled: false });

    // Cancel
    fireEvent.click(screen.getByRole("button", { name: "İptal et" }));
    expect(onReject).toHaveBeenCalledWith("exp_approve_1", {
      retry: false,
      feedback_note: null,
    });

    // Toggle inline feedback retry form
    fireEvent.click(screen.getByRole("button", { name: "Geri bildirimle yeniden dene" }));
    assertAllFormControlsHaveExplicitLabelsAndNames(container);

    const feedbackInput = screen.getByPlaceholderText(
      "Örn: Başlık yerine burs adını al, görüntülenme sayısını izleme",
    );
    expect(feedbackInput).toHaveAttribute("maxlength", "500");

    fireEvent.change(feedbackInput, { target: { value: "  Görüntülenme sayısını alma  " } });
    fireEvent.click(screen.getByRole("button", { name: "Yeniden incele" }));
    expect(onReject).toHaveBeenCalledWith("exp_approve_1", {
      retry: true,
      feedback_note: "Görüntülenme sayısını alma",
    });

    // Close feedback form with Vazgeç
    fireEvent.click(screen.getByRole("button", { name: "Vazgeç" }));
    expect(
      screen.queryByPlaceholderText(
        "Örn: Başlık yerine burs adını al, görüntülenme sayısını izleme",
      ),
    ).toBeNull();

    // Unapproved source exposes Kaynağı sil
    fireEvent.click(screen.getByRole("button", { name: "Kaynağı sil" }));
    expect(onDeleteSource).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Silmek için yeniden basın" }));
    expect(onDeleteSource).toHaveBeenCalledWith("src_burs_new");

    // Approved source (active_spec_version !== null) MUST NOT render Kaynağı sil
    rerender(
      <ExploreWorkspace
        detail={makeDetail({ active_spec_version: 1, schema_locked: true })}
        session={session}
        onApprove={onApprove}
        onReject={onReject}
        onReExplore={vi.fn()}
        onDeleteSource={onDeleteSource}
        now={FIXED_NOW}
      />,
    );
    expect(screen.queryByRole("button", { name: "Kaynağı sil" })).toBeNull();
  });
});

describe("ExploreWorkspace — Sub-state C (failed / rejected)", () => {
  it("renders failed alert with sanitized failure_reason, retry with feedback, and unapproved-only delete guard", () => {
    const onReExplore = vi.fn();
    const onDeleteSource = vi.fn();

    const detailUnapproved = makeDetail({
      active_spec_version: null,
      latest_explore_state: "failed",
    });
    const failedSession = makeSession({
      state: "failed",
      failure_reason: "Sayfa zaman aşımına uğradı.\nLütfen tekrar deneyin.",
    });

    const { container, rerender } = render(
      <ExploreWorkspace
        detail={detailUnapproved}
        session={failedSession}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onReExplore={onReExplore}
        onDeleteSource={onDeleteSource}
        now={FIXED_NOW}
      />,
    );

    expect(container.querySelectorAll("[style]")).toHaveLength(0);
    assertNoForbiddenEnglishTerms(container);
    assertAllFormControlsHaveExplicitLabelsAndNames(container);

    const workspace = container.querySelector('[data-explore-state="failed"]');
    expect(workspace).not.toBeNull();
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Sayfa zaman aşımına uğradı. Lütfen tekrar deneyin.",
    );

    const feedbackInput = container.querySelector('input[name="retry-feedback-note"]') as HTMLInputElement;
    expect(feedbackInput).not.toBeNull();
    expect(feedbackInput).toHaveAttribute("maxlength", "500");

    fireEvent.change(feedbackInput, { target: { value: "  Sadece aktif ilanlar  " } });
    fireEvent.click(screen.getByRole("button", { name: "Yeniden incele" }));
    expect(onReExplore).toHaveBeenCalledWith("src_burs_new", {
      feedback_note: "Sadece aktif ilanlar",
      confirm_schema_reset: false,
    });

    // Unapproved source can delete
    fireEvent.click(screen.getByRole("button", { name: "Kaynağı sil" }));
    expect(onDeleteSource).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Silmek için yeniden basın" }));
    expect(onDeleteSource).toHaveBeenCalledWith("src_burs_new");

    // Approved source (active_spec_version !== null) MUST NEVER render Kaynağı sil
    rerender(
      <ExploreWorkspace
        detail={makeDetail({ active_spec_version: 2, schema_locked: true })}
        session={failedSession}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onReExplore={onReExplore}
        onDeleteSource={onDeleteSource}
        now={FIXED_NOW}
      />,
    );
    expect(screen.queryByRole("button", { name: "Kaynağı sil" })).toBeNull();
  });

  it("explains the failure, and lets the user correct the address or use the browser", () => {
    const onReExplore = vi.fn();
    render(
      <ExploreWorkspace
        detail={makeDetail({ active_spec_version: null, latest_explore_state: "failed" })}
        session={makeSession({
          state: "failed",
          failure_reason:
            "network_error for 'https://ornek.edu.tr': [Errno -2] Name or service not known",
        })}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onReExplore={onReExplore}
        browserAvailable
        now={FIXED_NOW}
      />,
    );
    expect(screen.getByRole("alert")).toHaveTextContent("Bu adreste bir site bulunamadı.");
    const address = screen.getByLabelText("Sayfa adresi");
    fireEvent.change(address, { target: { value: "yeni.edu.tr/duyurular" } });
    fireEvent.click(screen.getByRole("button", { name: "Yeniden incele" }));
    expect(onReExplore).toHaveBeenLastCalledWith("src_burs_new", {
      feedback_note: null,
      confirm_schema_reset: false,
      seed_url: "https://yeni.edu.tr/duyurular",
    });
    fireEvent.click(screen.getByRole("button", { name: "Tarayıcıyla dene" }));
    expect(onReExplore.mock.lastCall?.[1]).toMatchObject({ fetch_tier: "browser" });
  });

  it("renders rejected alert copy cleanly", () => {
    const detail = makeDetail({
      active_spec_version: null,
      latest_explore_state: "rejected",
    });
    const rejectedSession = makeSession({
      state: "rejected",
      failure_reason: null,
    });

    const { container } = render(
      <ExploreWorkspace
        detail={detail}
        session={rejectedSession}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onReExplore={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    assertNoForbiddenEnglishTerms(container);
    expect(container.querySelector('[data-explore-state="rejected"]')).not.toBeNull();
    expect(screen.getByRole("alert")).toHaveTextContent("İnceleme iptal edildi");
  });
});

describe("ExploreWorkspace — Sub-state D (Bağımsız doğrulama başarısızlığı dönüşü)", () => {
  it("renders diff_table with Turkish statuses, preserves schema lock retry, and enforces two-step confirm_schema_reset guard", () => {
    const onReExplore = vi.fn();
    const failure = makeFailureVerification();
    const detail = makeDetail({
      source_id: "src_locked_1",
      active_spec_version: 1,
      extractor_kind: "code",
      schema_locked: true,
      record_schema: SAMPLE_SCHEMA,
      record_key: ["id"],
      latest_explore_state: "failed",
      latest_probation_failure: failure,
    });
    const subsequentFailedSession = makeSession({
      source_id: "src_locked_1",
      state: "failed",
      failure_reason: "İkinci denemede sandbox zaman aşımı oluştu.",
    });

    const { container, rerender } = render(
      <ExploreWorkspace
        detail={detail}
        session={subsequentFailedSession}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onReExplore={onReExplore}
        onDeleteSource={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(container.querySelectorAll("[style]")).toHaveLength(0);
    assertNoForbiddenEnglishTerms(container);
    assertAllFormControlsHaveExplicitLabelsAndNames(container);

    const workspace = container.querySelector('[data-explore-state="canary_failed"]');
    expect(workspace).not.toBeNull();

    // Calm danger alert + sanitized detail + subsequent re-explore failure reason
    const alert = screen.getByRole("alert");
    expect(alert).toHaveTextContent(
      "Bağımsız doğrulama, çıkarıcı çıktısıyla uyuşmadı. Kaynak yeniden incelemeye döndü; şema kilidi ve mevcut kayıtlarınız korundu.",
    );
    expect(alert).toHaveTextContent(
      "Tutar sütunu kaydı ve bir kayıt eksik çıkarıldı. Satır sonu temizlenmeli.",
    );
    expect(alert).toHaveTextContent("İkinci denemede sandbox zaman aşımı oluştu.");

    // Approved source never renders Kaynağı sil
    expect(screen.queryByRole("button", { name: "Kaynağı sil" })).toBeNull();

    // Diff table (desktop + mobile parity)
    const table = screen.getByRole("table");
    const headers = within(table)
      .getAllByRole("columnheader")
      .map((th) => th.textContent?.trim());
    expect(headers).toEqual([
      "Alan / Anahtar",
      "Bağımsız doğrulama",
      "Çıkarıcı çıktısı",
      "Durum",
    ]);

    const rows = within(table).getAllByRole("row").slice(1);
    expect(rows).toHaveLength(3);
    expect(rows[0]).toHaveTextContent("Aylık Destek");
    expect(rows[0]).toHaveTextContent("SCH-2026-01");
    expect(rows[0]).toHaveTextContent("2.500");
    expect(rows[0]).toHaveTextContent("Eşleşti");

    expect(rows[1]).toHaveTextContent("3.200");
    expect(rows[1]).toHaveTextContent("1.850");
    expect(rows[1]).toHaveTextContent("Farklı");

    expect(rows[2]).toHaveTextContent("Bitiş Tarihi");
    expect(rows[2]).toHaveTextContent("20 Ara 2026");
    expect(rows[2]).toHaveTextContent("—");
    expect(rows[2]).toHaveTextContent("Eksik");

    const mobileCards = container.querySelector("ul.cards");
    expect(mobileCards).not.toBeNull();
    expect(within(mobileCards as HTMLElement).getAllByRole("listitem")).toHaveLength(3);

    // Optional feedback + Primary CTA preserving Schema Lock
    const feedbackInput = container.querySelector(
      'input[name="reexplore-feedback-note"]',
    ) as HTMLInputElement;
    expect(feedbackInput).not.toBeNull();
    fireEvent.change(feedbackInput, {
      target: { value: "  Tutar kolonunu üçüncü hücreden al  " },
    });

    fireEvent.click(
      screen.getByRole("button", { name: "Şemayı koruyarak yeniden incele" }),
    );
    expect(onReExplore).toHaveBeenCalledWith("src_locked_1", {
      feedback_note: "Tutar kolonunu üçüncü hücreden al",
      confirm_schema_reset: false,
    });

    // Two-step confirm_schema_reset box
    const resetBox = container.querySelector(".explore-reset-box");
    expect(resetBox).not.toBeNull();
    expect(resetBox).toHaveTextContent(
      "Onayladığınızda mevcut kayıtlar ve başlangıç durumu sıfırlanır; geçmiş değişiklik akışı korunur.",
    );

    const resetCheckbox = container.querySelector(
      'input[name="confirm-schema-reset"]',
    ) as HTMLInputElement;
    const resetButton = screen.getByRole("button", {
      name: "Şema kilidini sıfırlayarak baştan incele",
    });

    // 1 click CANNOT trigger reset while checkbox is unchecked
    expect(resetCheckbox.checked).toBe(false);
    expect(resetButton).toBeDisabled();
    fireEvent.click(resetButton);
    expect(onReExplore).toHaveBeenCalledTimes(1);

    // Step 1: check confirmation box -> button enables
    fireEvent.click(resetCheckbox);
    expect(resetCheckbox.checked).toBe(true);
    expect(resetButton).not.toBeDisabled();

    // Step 2: click reset button -> confirms schema reset
    fireEvent.click(resetButton);
    expect(onReExplore).toHaveBeenCalledTimes(2);
    expect(onReExplore).toHaveBeenLastCalledWith("src_locked_1", {
      feedback_note: "Tutar kolonunu üçüncü hücreden al",
      confirm_schema_reset: true,
    });

    // Switching detail.source_id MUST reset checkbox back to unchecked
    rerender(
      <ExploreWorkspace
        detail={{
          ...detail,
          source_id: "src_locked_2",
        }}
        session={null}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onReExplore={onReExplore}
        now={FIXED_NOW}
      />,
    );
    const nextCheckbox = container.querySelector(
      'input[name="confirm-schema-reset"]',
    ) as HTMLInputElement;
    expect(nextCheckbox.checked).toBe(false);
    expect(
      screen.getByRole("button", {
        name: "Şema kilidini sıfırlayarak baştan incele",
      }),
    ).toBeDisabled();
  });

  it("falls back to probation.latest_failure and lets running/awaiting_approval take precedence over Canary failure return", () => {
    const failure = makeFailureVerification();
    const detailWithoutFailure = makeDetail({
      active_spec_version: 1,
      schema_locked: true,
      latest_probation_failure: null,
    });
    const probation: ProbationStatusResponse = {
      source_id: "src_burs_new",
      active_spec_version: 1,
      graduation_state: "exploring",
      probation_verified_runs: 0,
      probation_required_runs: 2,
      latest_failure: failure,
      verifications: [failure],
    };

    const { container, rerender } = render(
      <ExploreWorkspace
        detail={detailWithoutFailure}
        session={null}
        probation={probation}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onReExplore={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(container.querySelector('[data-explore-state="canary_failed"]')).not.toBeNull();

    // Active running session takes precedence over prior Canary failure
    rerender(
      <ExploreWorkspace
        detail={detailWithoutFailure}
        session={makeSession({ state: "running" })}
        probation={probation}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onReExplore={vi.fn()}
        now={FIXED_NOW}
      />,
    );
    expect(container.querySelector('[data-explore-state="running"]')).not.toBeNull();
    expect(container.querySelector('[data-explore-state="canary_failed"]')).toBeNull();

    // Active awaiting_approval session also takes precedence
    rerender(
      <ExploreWorkspace
        detail={detailWithoutFailure}
        session={makeSession({
          state: "awaiting_approval",
          candidate_spec: makeCandidateSpec(),
        })}
        probation={probation}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onReExplore={vi.fn()}
        now={FIXED_NOW}
      />,
    );
    expect(
      container.querySelector('[data-explore-state="awaiting_approval"]'),
    ).not.toBeNull();
  });

  it("localizes synthetic diff keys without leaking English terms and disables controls while isMutating is true", () => {
    const syntheticFailure = makeFailureVerification({
      diff_table: [
        {
          key: "canary[0]",
          field: "record",
          canary_value: "Örnek Kayıt",
          extractor_value: null,
          status: "missing",
        },
      ],
      detail: "Kayıt eşleşmedi.",
    });
    const detail = makeDetail({
      active_spec_version: 1,
      schema_locked: true,
      latest_probation_failure: syntheticFailure,
    });

    const { container } = render(
      <ExploreWorkspace
        detail={detail}
        session={null}
        isMutating={true}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onReExplore={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    assertNoForbiddenEnglishTerms(container);
    const table = screen.getByRole("table");
    expect(table).toHaveTextContent("Kayıt");
    expect(table).toHaveTextContent("Kayıt 1");
    expect(
      screen.getByRole("button", { name: "Şemayı koruyarak yeniden incele" }),
    ).toBeDisabled();
    expect(
      screen.getByRole("button", {
        name: "Şema kilidini sıfırlayarak baştan incele",
      }),
    ).toBeDisabled();
  });

  it("renders idle exploring recovery cleanly when session is null and no verification failure exists", () => {
    const detail = makeDetail({
      active_spec_version: null,
      latest_explore_state: null,
      latest_probation_failure: null,
    });

    const { container } = render(
      <ExploreWorkspace
        detail={detail}
        session={null}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onReExplore={vi.fn()}
        onDeleteSource={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    assertNoForbiddenEnglishTerms(container);
    assertAllFormControlsHaveExplicitLabelsAndNames(container);
    expect(container.querySelector('[data-explore-state="failed"]')).not.toBeNull();
    expect(screen.getByRole("button", { name: "Yeniden incele" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Kaynağı sil" })).toBeInTheDocument();
  });

  it("safely serializes missing, null, nested, null-prototype, array, circular, BigInt, and non-finite values in preview_records and diff_table without throwing or rendering [object Object]", () => {
    const nullProtoKey = Object.assign(Object.create(null) as Record<string, unknown>, {
      code: "NP-1",
    });
    const nullProtoVal = Object.assign(Object.create(null) as Record<string, unknown>, {
      tier: "A",
    });
    const circularObj: Record<string, unknown> = { label: "döngü" };
    circularObj["self"] = circularObj;
    const bigIntObj: Record<string, unknown> = { count: 9007199254740993n };

    const complexSchema: RecordSchema = {
      fields: [
        { name: "id", type: "str", required: true, track_changes: true },
        { name: "title", type: "str", required: true, track_changes: true },
        { name: "deadline", type: "date", required: false, track_changes: true },
        { name: "stipend", type: "int", required: false, track_changes: true },
        { name: "meta", type: "str", required: false, track_changes: true, label: "Detay" },
        { name: "tags", type: "str", required: false, track_changes: false, label: "Etiketler" },
      ],
    };

    const previewSession = makeSession({
      state: "awaiting_approval",
      candidate_spec: makeCandidateSpec({ record_schema: complexSchema }),
      preview_record_count: 4,
      preview_records: [
        {
          id: nullProtoKey,
          title: "Karmaşık Kayıt 1",
          deadline: Number.NaN,
          stipend: Number.POSITIVE_INFINITY,
          meta: { nested: true },
          tags: ["burs", "doktora"],
        },
        {
          id: circularObj,
          title: "Karmaşık Kayıt 2",
          deadline: null,
          meta: nullProtoVal,
          tags: circularObj,
        },
        {
          id: Number.NaN,
          title: "Karmaşık Kayıt 3",
          stipend: 1500,
          meta: bigIntObj,
          tags: 12345n,
        },
        {
          // Missing id and most fields
          title: "Eksik Alanlı Kayıt",
        },
      ],
    });

    const previewRender = render(
      <ExploreWorkspace
        detail={makeDetail({ latest_explore_state: "awaiting_approval" })}
        session={previewSession}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onReExplore={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(previewRender.container.textContent).not.toContain("[object Object]");
    expect(previewRender.container.textContent).not.toContain("NaN");
    expect(previewRender.container.textContent).not.toContain("Infinity");
    expect(previewRender.container.textContent).toContain('{"code":"NP-1"}');
    expect(previewRender.container.textContent).toContain('{"nested":true}');
    expect(previewRender.container.textContent).toContain('["burs","doktora"]');
    expect(previewRender.container.textContent).toContain('{"tier":"A"}');
    expect(previewRender.container.textContent).toContain("12345");
    expect(previewRender.container.textContent).toContain("Kayıt 2");
    expect(previewRender.container.textContent).toContain("Kayıt 3");
    expect(previewRender.container.textContent).toContain("Kayıt 4");
    previewRender.unmount();

    // Also test diff_table with complex, circular, null-prototype, array, and non-finite values
    const complexFailure = makeFailureVerification({
      diff_table: [
        {
          key: "K-1",
          field: "meta",
          canary_value: { a: 1 },
          extractor_value: nullProtoVal,
          status: "mismatch",
        },
        {
          key: "K-2",
          field: "tags",
          canary_value: ["x", "y"],
          extractor_value: circularObj,
          status: "mismatch",
        },
        {
          key: "K-3",
          field: "stipend",
          canary_value: Number.NaN,
          extractor_value: Number.NEGATIVE_INFINITY,
          status: "missing",
        },
        {
          key: "K-4",
          field: "unknown_field",
          canary_value: bigIntObj,
          extractor_value: undefined,
          status: "missing",
        },
      ],
    });

    const diffRender = render(
      <ExploreWorkspace
        detail={makeDetail({
          active_spec_version: 1,
          schema_locked: true,
          record_schema: complexSchema,
          latest_probation_failure: complexFailure,
        })}
        session={null}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onReExplore={vi.fn()}
        now={FIXED_NOW}
      />,
    );

    expect(diffRender.container.textContent).not.toContain("[object Object]");
    expect(diffRender.container.textContent).not.toContain("NaN");
    expect(diffRender.container.textContent).not.toContain("Infinity");
    expect(diffRender.container.textContent).toContain('{"a":1}');
    expect(diffRender.container.textContent).toContain('{"tier":"A"}');
    expect(diffRender.container.textContent).toContain('["x","y"]');
  });

  it("resets confirmReset and feedbackError across same-source and same-session state transitions", () => {
    const onReExplore = vi.fn();
    const failure = makeFailureVerification();
    const lockedDetail = makeDetail({
      source_id: "src_same",
      active_spec_version: 1,
      schema_locked: true,
      record_schema: SAMPLE_SCHEMA,
      latest_probation_failure: failure,
    });

    // (a) Same-source: Sub-state D (checkbox checked) -> running -> Sub-state D resets confirmReset to false
    const { container, rerender } = render(
      <ExploreWorkspace
        detail={lockedDetail}
        session={null}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onReExplore={onReExplore}
        now={FIXED_NOW}
      />,
    );

    const checkbox = container.querySelector(
      'input[name="confirm-schema-reset"]',
    ) as HTMLInputElement;
    fireEvent.click(checkbox);
    expect(checkbox.checked).toBe(true);
    expect(
      screen.getByRole("button", {
        name: "Şema kilidini sıfırlayarak baştan incele",
      }),
    ).not.toBeDisabled();

    // Transition to running on the SAME source
    rerender(
      <ExploreWorkspace
        detail={lockedDetail}
        session={makeSession({
          source_id: "src_same",
          session_id: "exp_retry_1",
          state: "running",
        })}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onReExplore={onReExplore}
        now={FIXED_NOW}
      />,
    );
    expect(container.querySelector('[data-explore-state="running"]')).not.toBeNull();

    // Transition back to Sub-state D on the SAME source (re-explore failed)
    rerender(
      <ExploreWorkspace
        detail={lockedDetail}
        session={makeSession({
          source_id: "src_same",
          session_id: "exp_retry_1",
          state: "failed",
          failure_reason: "Zaman aşımı",
        })}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onReExplore={onReExplore}
        now={FIXED_NOW}
      />,
    );

    const returnedCheckbox = container.querySelector(
      'input[name="confirm-schema-reset"]',
    ) as HTMLInputElement;
    const returnedResetBtn = screen.getByRole("button", {
      name: "Şema kilidini sıfırlayarak baştan incele",
    });
    expect(returnedCheckbox.checked).toBe(false);
    expect(returnedResetBtn).toBeDisabled();
    fireEvent.click(returnedResetBtn);
    expect(onReExplore).not.toHaveBeenCalled();

    // (b) Same session_id: awaiting_approval (with >500-char feedbackError) -> rejected clears feedbackError
    const unapprovedDetail = makeDetail({
      source_id: "src_same_sess",
      active_spec_version: null,
      latest_probation_failure: null,
    });
    const approvalSession = makeSession({
      source_id: "src_same_sess",
      session_id: "exp_same_id",
      state: "awaiting_approval",
      candidate_spec: makeCandidateSpec(),
    });

    rerender(
      <ExploreWorkspace
        detail={unapprovedDetail}
        session={approvalSession}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onReExplore={onReExplore}
        now={FIXED_NOW}
      />,
    );

    fireEvent.click(screen.getByRole("button", { name: "Geri bildirimle yeniden dene" }));
    const rejectInput = container.querySelector(
      'input[name="reject-feedback-note"]',
    ) as HTMLInputElement;
    fireEvent.change(rejectInput, { target: { value: "x".repeat(501) } });
    fireEvent.click(screen.getByRole("button", { name: "Yeniden incele" }));
    expect(screen.getByText(/en fazla 500 karakter/i)).toBeInTheDocument();

    // Transition SAME session_id from awaiting_approval -> rejected
    rerender(
      <ExploreWorkspace
        detail={unapprovedDetail}
        session={{
          ...approvalSession,
          state: "rejected",
        }}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onReExplore={onReExplore}
        now={FIXED_NOW}
      />,
    );

    expect(container.querySelector('[data-explore-state="rejected"]')).not.toBeNull();
    expect(screen.queryByText(/en fazla 500 karakter/i)).toBeNull();
  });

  it("validates >500-char feedback notes with accessible aria-invalid/aria-describedby, guards isMutating submits, scopes probation by source_id, and fails closed on undefined active_spec_version", () => {
    const onReject = vi.fn();
    const onReExplore = vi.fn();
    const onDeleteSource = vi.fn();

    // 1. Sub-state B: >500 chars links aria-invalid + aria-describedby, blocks onReject
    const approvalDetail = makeDetail({
      source_id: "src_guard",
      active_spec_version: undefined,
      latest_explore_state: "awaiting_approval",
    });
    const approvalSession = makeSession({
      source_id: "src_guard",
      session_id: "exp_guard",
      state: "awaiting_approval",
      candidate_spec: makeCandidateSpec(),
    });

    const { container, rerender } = render(
      <ExploreWorkspace
        detail={approvalDetail}
        session={approvalSession}
        onApprove={vi.fn()}
        onReject={onReject}
        onReExplore={onReExplore}
        onDeleteSource={onDeleteSource}
        now={FIXED_NOW}
      />,
    );

    // active_spec_version === undefined fails closed (Kaynağı sil hidden)
    expect(screen.queryByRole("button", { name: "Kaynağı sil" })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: "Geri bildirimle yeniden dene" }));
    const rejectInput = container.querySelector(
      'input[name="reject-feedback-note"]',
    ) as HTMLInputElement;
    fireEvent.change(rejectInput, { target: { value: "b".repeat(501) } });
    fireEvent.submit(container.querySelector("form.explore-feedback-form")!);
    expect(onReject).not.toHaveBeenCalled();
    expect(rejectInput).toHaveAttribute("aria-invalid", "true");
    const rejectErrId = rejectInput.getAttribute("aria-describedby");
    expect(rejectErrId).toBeTruthy();
    expect(document.getElementById(rejectErrId!)).toHaveTextContent(
      /en fazla 500 karakter/i,
    );

    // Defensive isMutating blocks programmatic form submission in Sub-state B
    rerender(
      <ExploreWorkspace
        detail={approvalDetail}
        session={approvalSession}
        isMutating={true}
        onApprove={vi.fn()}
        onReject={onReject}
        onReExplore={onReExplore}
        now={FIXED_NOW}
      />,
    );
    fireEvent.change(rejectInput, { target: { value: "geçerli not" } });
    fireEvent.submit(container.querySelector("form.explore-feedback-form")!);
    expect(onReject).not.toHaveBeenCalled();

    // 2. Sub-state C: probation belonging to a DIFFERENT source_id does NOT trigger Sub-state D
    const foreignProbation: ProbationStatusResponse = {
      source_id: "src_other_source",
      active_spec_version: 1,
      graduation_state: "exploring",
      probation_verified_runs: 0,
      probation_required_runs: 2,
      latest_failure: makeFailureVerification({ source_id: "src_other_source" }),
      verifications: [],
    };
    const failedSession = makeSession({
      source_id: "src_guard",
      session_id: "exp_guard_fail",
      state: "failed",
      failure_reason: "Hata",
    });

    rerender(
      <ExploreWorkspace
        detail={makeDetail({
          source_id: "src_guard",
          active_spec_version: undefined,
          latest_probation_failure: null,
        })}
        session={failedSession}
        probation={foreignProbation}
        onApprove={vi.fn()}
        onReject={onReject}
        onReExplore={onReExplore}
        onDeleteSource={onDeleteSource}
        now={FIXED_NOW}
      />,
    );

    expect(container.querySelector('[data-explore-state="failed"]')).not.toBeNull();
    expect(container.querySelector('[data-explore-state="canary_failed"]')).toBeNull();
    expect(screen.queryByRole("button", { name: "Kaynağı sil" })).toBeNull();

    const retryInput = container.querySelector(
      'input[name="retry-feedback-note"]',
    ) as HTMLInputElement;
    fireEvent.change(retryInput, { target: { value: "c".repeat(501) } });
    fireEvent.submit(container.querySelector("form.explore-feedback-form")!);
    expect(onReExplore).not.toHaveBeenCalled();
    expect(retryInput).toHaveAttribute("aria-invalid", "true");
    const retryErrId = retryInput.getAttribute("aria-describedby");
    expect(retryErrId).toBeTruthy();
    expect(document.getElementById(retryErrId!)).toHaveTextContent(
      /en fazla 500 karakter/i,
    );

    // 3. Sub-state D: >500 chars links aria-invalid + aria-describedby, blocks onReExplore
    rerender(
      <ExploreWorkspace
        detail={makeDetail({
          source_id: "src_guard",
          active_spec_version: 1,
          schema_locked: true,
          latest_probation_failure: makeFailureVerification({ source_id: "src_guard" }),
        })}
        session={null}
        onApprove={vi.fn()}
        onReject={onReject}
        onReExplore={onReExplore}
        now={FIXED_NOW}
      />,
    );

    const reExploreInput = container.querySelector(
      'input[name="reexplore-feedback-note"]',
    ) as HTMLInputElement;
    fireEvent.change(reExploreInput, { target: { value: "d".repeat(501) } });
    fireEvent.submit(container.querySelector("form.explore-feedback-form")!);
    expect(onReExplore).not.toHaveBeenCalled();
    expect(reExploreInput).toHaveAttribute("aria-invalid", "true");
    const reExploreErrId = reExploreInput.getAttribute("aria-describedby");
    expect(reExploreErrId).toBeTruthy();
    expect(document.getElementById(reExploreErrId!)).toHaveTextContent(
      /en fazla 500 karakter/i,
    );

    // Defensive isMutating blocks programmatic form submission in Sub-state D
    rerender(
      <ExploreWorkspace
        detail={makeDetail({
          source_id: "src_guard",
          active_spec_version: 1,
          schema_locked: true,
          latest_probation_failure: makeFailureVerification({ source_id: "src_guard" }),
        })}
        session={null}
        isMutating={true}
        onApprove={vi.fn()}
        onReject={onReject}
        onReExplore={onReExplore}
        now={FIXED_NOW}
      />,
    );
    fireEvent.change(reExploreInput, { target: { value: "geçerli" } });
    fireEvent.submit(container.querySelector("form.explore-feedback-form")!);
    expect(onReExplore).not.toHaveBeenCalled();
  });

  it("localizes real backend Explorer and Canary failure strings into Turkish without leaking English architecture jargon (D1 / W2)", () => {
    const backendFailureReasons = [
      {
        raw: "Explorer session reached maximum turn limit (8 turns) without completing a validated proposal",
        expected: "Sayfa incelemesi en fazla 8 tur sınırına ulaştı.",
      },
      {
        raw: "Explorer session exceeded total token budget (120500 > 120000)",
        expected: "Sayfa incelemesi token bütçesi sınırını aştı.",
      },
      {
        raw: "Explorer session exceeded wall-clock deadline (180s)",
        expected: "Sayfa incelemesi süre sınırını (180 sn) aştı.",
      },
      {
        raw: "Explorer gave up: Sayfa JavaScript gerektiriyor",
        expected: "Sayfa incelemesi tamamlanamadı: Sayfa JavaScript gerektiriyor",
      },
    ];

    for (const item of backendFailureReasons) {
      const { container, unmount } = render(
        <ExploreWorkspace
          detail={makeDetail({ active_spec_version: null, latest_explore_state: "failed" })}
          session={makeSession({
            state: "failed",
            failure_reason: item.raw,
          })}
          onApprove={vi.fn()}
          onReject={vi.fn()}
          onReExplore={vi.fn()}
          now={FIXED_NOW}
        />,
      );
      assertNoForbiddenEnglishTerms(container);
      expect(container).toHaveTextContent(item.expected);
      unmount();
    }

    // Sub-state D: raw backend "canary_mismatch: ..." + subsequent failed "Explorer gave up: ..."
    const { container } = render(
      <ExploreWorkspace
        detail={makeDetail({
          active_spec_version: 1,
          schema_locked: true,
          latest_probation_failure: makeFailureVerification({
            detail: "canary_mismatch: Confirmed overlap 0.25 below threshold 0.60",
          }),
        })}
        session={makeSession({
          state: "failed",
          failure_reason: "Explorer session reached maximum turn limit (8 turns)",
        })}
        onApprove={vi.fn()}
        onReject={vi.fn()}
        onReExplore={vi.fn()}
        now={FIXED_NOW}
      />,
    );
    assertNoForbiddenEnglishTerms(container);
    expect(container).toHaveTextContent("Bağımsız doğrulama uyuşmadı:");
    expect(container).toHaveTextContent("Sayfa incelemesi en fazla 8 tur sınırına ulaştı.");
  });
});
