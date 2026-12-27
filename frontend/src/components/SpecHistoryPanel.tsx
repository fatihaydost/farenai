import { useEffect, useId, useMemo, useRef, useState } from "react";

import type { SecretMetadataDTO } from "../api/settingsClient";
import {
  ApiError,
  type FetchTier,
  type SourceDetailDTO,
} from "../api/sourcesClient";
import {
  fetchSourceSpecDetail,
  fetchSourceSpecDiff,
  rollbackSourceSpec,
  submitManualSpecEdit,
  type DryRunResultDTO,
  type ManualSpecEditPayloadDTO,
  type SourceSpecDetailDTO,
  type SourceSpecDiffResponse,
  type SourceSpecVersionSummaryDTO,
} from "../api/xrayClient";
import { useLocale, type Locale } from "../i18n";
import { formatCount, formatTimestampTr } from "../lib/format";
import { formatXRayErrorMessage } from "../lib/recordView";
import {
  AlertOctagonIcon,
  AlertTriangleIcon,
  CheckCircleIcon,
  CodeIcon,
  PlusIcon,
  RefreshIcon,
  RotateCcwIcon,
  ShieldCheckIcon,
} from "./Icons";

export interface SpecHistoryPanelProps {
  readonly sourceId: string;
  readonly detail: SourceDetailDTO;
  readonly specs: readonly SourceSpecVersionSummaryDTO[];
  readonly schemaLocked: boolean;
  readonly secrets: readonly SecretMetadataDTO[];
  readonly isLoading: boolean;
  readonly error: string | null;
  readonly onSpecCommitted: () => void;
  readonly onDirtyChange?: (dirty: boolean) => void;
  readonly now?: Date;
}

interface SecretHeaderBindingRow {
  readonly id: number;
  readonly headerName: string;
  readonly secretName: string;
}

function getAuthorLabel(
  author: SourceSpecVersionSummaryDTO["author"],
  locale: Locale,
): string {
  switch (author) {
    case "explore":
      return locale === "en" ? "Explore" : "Keşif";
    case "repair":
      return locale === "en" ? "Auto-repair" : "Otomatik onarım";
    case "manual":
      return locale === "en" ? "Manual" : "Manuel";
    case "rollback":
      return locale === "en" ? "Rollback" : "Geri alma";
  }
}

function getTierLabel(tier: FetchTier, locale: Locale): string {
  switch (tier) {
    case "static_http":
      return "HTTP";
    case "feed":
      return "Feed";
    case "pdf":
      return "PDF";
    case "browser":
      return locale === "en" ? "Browser" : "Tarayıcı";
  }
}

function getDiffLineClass(line: string): string {
  if (line.startsWith("+++") || line.startsWith("---")) {
    return "xray-diff-line xray-diff-line--meta";
  }
  if (line.startsWith("@@")) {
    return "xray-diff-line xray-diff-line--hunk";
  }
  if (line.startsWith("+")) {
    return "xray-diff-line xray-diff-line--add";
  }
  if (line.startsWith("-")) {
    return "xray-diff-line xray-diff-line--del";
  }
  return "xray-diff-line";
}

function toBindingRows(
  refs: Readonly<Record<string, string>> | undefined,
): SecretHeaderBindingRow[] {
  if (refs === undefined) {
    return [];
  }
  return Object.entries(refs).map(([headerName, secretName], idx) => ({
    id: idx + 1,
    headerName,
    secretName,
  }));
}

function describeDryRunError(line: string, locale: Locale): string {
  if (/^Sandbox dry-run failed with status=/.test(line)) {
    return locale === "en"
      ? "The code failed while running. The last line below names the reason."
      : "Kod çalışırken hata verdi. Nedeni aşağıdaki son satırda.";
  }
  const few = /^too_few_records: extracted (\d+), at least (\d+) expected$/.exec(line);
  return few === null
    ? line
    : locale === "en"
      ? `The code found ${few[1]} records; at least ${few[2]} are expected.`
      : `Kod ${few[1]} kayıt buldu; en az ${few[2]} kayıt bekleniyor.`;
}

export function SpecHistoryPanel({
  sourceId,
  detail,
  specs,
  schemaLocked,
  secrets,
  isLoading,
  error,
  onSpecCommitted,
  onDirtyChange,
  now,
}: SpecHistoryPanelProps) {
  const { locale, tx } = useLocale();
  const localeRef = useRef<Locale>(locale);
  localeRef.current = locale;
  const fromSelectId = useId();
  const toSelectId = useId();
  const seedUrlId = useId();
  const tierSelectId = useId();
  const minRecordsId = useId();
  const summaryId = useId();
  const codeEditorId = useId();

  const sortedSpecs = useMemo(
    () => [...specs].sort((a, b) => b.version - a.version),
    [specs],
  );
  const nextVersionNumber =
    sortedSpecs.length > 0 ? (sortedSpecs[0]?.version ?? 0) + 1 : 1;

  // Rollback confirmation state
  const [confirmRollbackVersion, setConfirmRollbackVersion] = useState<
    number | null
  >(null);
  const [isRollingBack, setIsRollingBack] = useState(false);

  // Diff viewer state
  const [diffFromVersion, setDiffFromVersion] = useState<number | null>(null);
  const [diffToVersion, setDiffToVersion] = useState<number | null>(null);
  const [diffData, setDiffData] = useState<SourceSpecDiffResponse | null>(null);
  const [diffLoading, setDiffLoading] = useState(false);
  const [diffError, setDiffError] = useState<string | null>(null);

  // Manual editor state
  const [loadedSpec, setLoadedSpec] = useState<SourceSpecDetailDTO | null>(
    null,
  );
  const [editorLoading, setEditorLoading] = useState(false);
  const [seedUrl, setSeedUrl] = useState(detail.seed_url);
  const [fetchTier, setFetchTier] = useState<FetchTier>(
    detail.fetch_tier ?? "static_http",
  );
  const [minRecords, setMinRecords] = useState<string>("0");
  const [canBeEmpty, setCanBeEmpty] = useState<boolean>(false);
  const [extractorCode, setExtractorCode] = useState<string>("");
  const [bindings, setBindings] = useState<SecretHeaderBindingRow[]>([]);
  const [nextBindingId, setNextBindingId] = useState<number>(10);
  const [summary, setSummary] = useState<string>("");
  const [isDirty, setIsDirty] = useState<boolean>(false);

  // Action feedback
  const [isDryRunning, setIsDryRunning] = useState(false);
  const [isSaving, setIsSaving] = useState(false);
  /** The failed step was started in the editor, so its message belongs next to those buttons. */
  const [editorFailed, setEditorFailed] = useState(false);
  const [dryRunResult, setDryRunResult] = useState<DryRunResultDTO | null>(
    null,
  );
  const [actionError, setActionError] = useState<string | null>(null);
  const [actionNotice, setActionNotice] = useState<string | null>(null);

  useEffect(() => {
    onDirtyChange?.(isDirty);
  }, [isDirty, onDirtyChange]);

  // Reset diff selection when spec list changes
  useEffect(() => {
    if (sortedSpecs.length >= 2) {
      const latest = sortedSpecs[0]?.version ?? null;
      const previous = sortedSpecs[1]?.version ?? null;
      setDiffToVersion((prev) =>
        prev !== null && sortedSpecs.some((s) => s.version === prev)
          ? prev
          : latest,
      );
      setDiffFromVersion((prev) =>
        prev !== null && sortedSpecs.some((s) => s.version === prev)
          ? prev
          : previous,
      );
    } else {
      setDiffFromVersion(null);
      setDiffToVersion(null);
      setDiffData(null);
    }
  }, [sortedSpecs]);

  // Load diff whenever both versions are selected and differ
  useEffect(() => {
    if (
      diffFromVersion === null ||
      diffToVersion === null ||
      diffFromVersion === diffToVersion
    ) {
      setDiffData(null);
      setDiffError(null);
      return;
    }
    const controller = new AbortController();
    setDiffLoading(true);
    setDiffError(null);
    void fetchSourceSpecDiff(
      sourceId,
      diffFromVersion,
      diffToVersion,
      controller.signal,
    )
      .then((res) => {
        if (!controller.signal.aborted) {
          setDiffData(res);
          setDiffLoading(false);
        }
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) {
          return;
        }
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setDiffError(formatXRayErrorMessage(status, msg, localeRef.current));
        setDiffLoading(false);
      });
    return () => controller.abort();
  }, [sourceId, diffFromVersion, diffToVersion]);

  // Load active spec into editor when sourceId or active_spec_version changes
  const activeVersion =
    detail.active_spec_version ?? sortedSpecs[0]?.version ?? null;

  useEffect(() => {
    if (activeVersion === null) {
      setLoadedSpec(null);
      setIsDirty(false);
      return;
    }
    const controller = new AbortController();
    setEditorLoading(true);
    void fetchSourceSpecDetail(sourceId, activeVersion, controller.signal)
      .then((specDetail) => {
        if (controller.signal.aborted) {
          return;
        }
        setLoadedSpec(specDetail);
        setSeedUrl(
          specDetail.spec.fetch_plan.seed_urls[0] ?? detail.seed_url,
        );
        setFetchTier(specDetail.spec.fetch_plan.tier);
        setMinRecords(
          String(specDetail.spec.expectations?.min_records ?? 0),
        );
        setCanBeEmpty(Boolean(specDetail.spec.expectations?.can_be_empty));
        setExtractorCode(
          specDetail.spec.extractor.kind === "code"
            ? specDetail.spec.extractor.source
            : "",
        );
        const rows = toBindingRows(
          specDetail.spec.fetch_plan.secret_header_refs,
        );
        setBindings(rows);
        setNextBindingId(rows.length + 10);
        setSummary("");
        setIsDirty(false);
        setDryRunResult(null);
        setEditorLoading(false);
      })
      .catch((err: unknown) => {
        if (controller.signal.aborted) {
          return;
        }
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setActionError(formatXRayErrorMessage(status, msg, localeRef.current));
        setEditorLoading(false);
      });
    return () => controller.abort();
  }, [sourceId, activeVersion]);

  const loadVersionIntoEditor = (version: number): void => {
    setEditorLoading(true);
    setActionError(null);
    setActionNotice(null);
    void fetchSourceSpecDetail(sourceId, version)
      .then((specDetail) => {
        setLoadedSpec(specDetail);
        setSeedUrl(
          specDetail.spec.fetch_plan.seed_urls[0] ?? detail.seed_url,
        );
        setFetchTier(specDetail.spec.fetch_plan.tier);
        setMinRecords(
          String(specDetail.spec.expectations?.min_records ?? 0),
        );
        setCanBeEmpty(Boolean(specDetail.spec.expectations?.can_be_empty));
        setExtractorCode(
          specDetail.spec.extractor.kind === "code"
            ? specDetail.spec.extractor.source
            : "",
        );
        const rows = toBindingRows(
          specDetail.spec.fetch_plan.secret_header_refs,
        );
        setBindings(rows);
        setNextBindingId(rows.length + 10);
        setSummary(
          tx(`v${version} temel alınarak düzenlendi`, `Edited from v${version}`),
        );
        setIsDirty(true);
        setDryRunResult(null);
        setEditorLoading(false);
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setActionError(formatXRayErrorMessage(status, msg, locale));
        setEditorLoading(false);
      });
  };

  const buildPayload = (dryRun: boolean): ManualSpecEditPayloadDTO | null => {
    if (loadedSpec === null) {
      return null;
    }
    const parsedMin = Number.parseInt(minRecords, 10);
    const safeMin =
      Number.isFinite(parsedMin) && parsedMin >= 0 ? parsedMin : 0;

    const secretRefs: Record<string, string> = {};
    if (fetchTier !== "browser") {
      for (const row of bindings) {
        const hdr = row.headerName.trim();
        const sec = row.secretName.trim();
        if (hdr.length > 0 && sec.length > 0) {
          secretRefs[hdr] = sec;
        }
      }
    }

    const primarySeed =
      seedUrl.trim() ||
      loadedSpec.spec.fetch_plan.seed_urls[0] ||
      detail.seed_url;
    const updatedFetchPlan = {
      ...loadedSpec.spec.fetch_plan,
      tier: fetchTier,
      seed_urls: [
        primarySeed,
        ...loadedSpec.spec.fetch_plan.seed_urls.slice(1),
      ],
      secret_header_refs: secretRefs,
    };

    const existingExp = loadedSpec.spec.expectations;
    const updatedExpectations = {
      min_records: safeMin,
      can_be_empty: canBeEmpty,
      max_drop_ratio: existingExp?.max_drop_ratio ?? 0.5,
      min_key_overlap: existingExp?.min_key_overlap ?? 0.3,
      min_fill_rate: existingExp?.min_fill_rate ?? 0.8,
      max_churn_ratio: existingExp?.max_churn_ratio ?? 0.65,
      sample_records: existingExp?.sample_records,
    };

    const updatedExtractor =
      loadedSpec.spec.extractor.kind === "code"
        ? {
            ...loadedSpec.spec.extractor,
            source: extractorCode,
          }
        : loadedSpec.spec.extractor;

    const effectiveSummary =
      summary.trim().length > 0
        ? summary.trim()
        : dryRun
          ? tx("Kuru çalıştırma testi", "Dry-run test")
          : tx("Manuel güncelleme", "Manual edit");

    return {
      fetch_plan: updatedFetchPlan,
      expectations: updatedExpectations,
      extractor: updatedExtractor,
      summary: effectiveSummary,
      dry_run: dryRun,
    };
  };

  const handleDryRun = (): void => {
    const payload = buildPayload(true);
    if (payload === null) {
      return;
    }
    setIsDryRunning(true);
    setActionError(null);
    setEditorFailed(true);
    setActionNotice(null);
    setDryRunResult(null);
    void submitManualSpecEdit(sourceId, payload)
      .then((res) => {
        setDryRunResult(res.dry_run ?? null);
        setIsDryRunning(false);
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setActionError(formatXRayErrorMessage(status, msg, locale));
        setIsDryRunning(false);
      });
  };

  const handleSaveManual = (): void => {
    const payload = buildPayload(false);
    if (payload === null) {
      return;
    }
    setIsSaving(true);
    setActionError(null);
    setEditorFailed(true);
    setActionNotice(null);
    void submitManualSpecEdit(sourceId, payload)
      .then((res) => {
        setDryRunResult(res.dry_run ?? null);
        setIsSaving(false);
        setIsDirty(false);
        setSummary("");
        const newVer = res.spec?.version;
        setActionNotice(
          newVer !== undefined
            ? tx(
                `v${newVer} kaydedildi ve etkinleştirildi.`,
                `Saved and activated v${newVer}.`,
              )
            : tx(
                "Yeni sürüm kaydedildi ve etkinleştirildi.",
                "New version saved and activated.",
              ),
        );
        onSpecCommitted();
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setActionError(formatXRayErrorMessage(status, msg, locale));
        setIsSaving(false);
      });
  };

  const handleConfirmRollback = (targetVersion: number): void => {
    setIsRollingBack(true);
    setActionError(null);
    setEditorFailed(false);
    setActionNotice(null);
    void rollbackSourceSpec(sourceId, { target_version: targetVersion })
      .then((res) => {
        setConfirmRollbackVersion(null);
        setIsRollingBack(false);
        setIsDirty(false);
        setActionNotice(
          tx(
            `v${res.rolled_back_to_version} sürümüne geri dönüldü (yeni v${res.spec.version}).`,
            `Rolled back to v${res.rolled_back_to_version} (created v${res.spec.version}).`,
          ),
        );
        onSpecCommitted();
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setActionError(formatXRayErrorMessage(status, msg, locale));
        setIsRollingBack(false);
      });
  };

  const isBuiltin = loadedSpec?.spec.extractor.kind === "builtin";

  const errorBanner =
    actionError !== null ? (
      <div
        className="state-banner state-banner--danger"
        role="alert"
        data-xray-error="specs"
      >
        <AlertOctagonIcon />
        <div className="state-banner-body">
          <p>{actionError}</p>
        </div>
      </div>
    ) : null;

  return (
    <div className="xray-section-stack" data-xray-panel="specs">
      {error !== null ? (
        <div className="state-banner state-banner--danger" role="alert">
          <AlertOctagonIcon />
          <div className="state-banner-body">
            <p>{error}</p>
          </div>
        </div>
      ) : null}

      {editorFailed ? null : errorBanner}

      {actionNotice !== null ? (
        <div
          className="state-banner state-banner--ok"
          role="status"
          aria-live="polite"
          data-xray-notice="specs"
        >
          <CheckCircleIcon />
          <div className="state-banner-body">
            <p>{actionNotice}</p>
          </div>
        </div>
      ) : null}

      <section className="xray-card" aria-label={tx("Sürüm geçmişi", "Version history")}>
        <header className="xray-card-head">
          <h3>{tx("Sürüm geçmişi", "Version history")}</h3>
          <span className="xray-card-meta num">
            {tx(
              `${formatCount(sortedSpecs.length, locale)} sürüm`,
              `${formatCount(sortedSpecs.length, locale)} ${sortedSpecs.length === 1 ? "version" : "versions"}`,
            )}
          </span>
        </header>

        {isLoading && sortedSpecs.length === 0 ? (
          <p className="xray-empty">
            {tx("Sürümler yükleniyor…", "Loading versions…")}
          </p>
        ) : sortedSpecs.length === 0 ? (
          <p className="xray-empty">
            {tx(
              "Henüz onaylanmış çıkarıcı sürümü yok.",
              "No approved extractor versions yet.",
            )}
          </p>
        ) : (
          <ul className="xray-spec-list">
            {sortedSpecs.map((item) => {
              const isConfirming = confirmRollbackVersion === item.version;
              const canRollback =
                !item.is_active && item.schema_compatible_with_active;
              return (
                <li
                  key={item.version}
                  className={
                    item.is_active
                      ? "xray-spec-item xray-spec-item--active"
                      : "xray-spec-item"
                  }
                  data-spec-version={item.version}
                >
                  <div className="xray-spec-item-top">
                    <div className="xray-spec-item-badges">
                      <strong className="num">v{item.version}</strong>
                      {item.is_active ? (
                        <span className="xray-chip xray-chip--active">
                          {tx("Etkin", "Active")}
                        </span>
                      ) : null}
                      <span className="xray-chip">
                        {getAuthorLabel(item.author, locale)}
                      </span>
                      <span className="xray-chip">
                        {getTierLabel(item.fetch_tier, locale)}
                      </span>
                    </div>
                    <time className="xray-time num" dateTime={item.created_at}>
                      {formatTimestampTr(item.created_at, now, locale)}
                    </time>
                  </div>

                  {item.summary.trim().length > 0 ? (
                    <p className="xray-spec-summary">{item.summary}</p>
                  ) : null}

                  <div className="xray-spec-actions">
                    <button
                      type="button"
                      className="btn quiet"
                      onClick={() => loadVersionIntoEditor(item.version)}
                    >
                      <CodeIcon />
                      <span>
                        {tx("Düzenleyiciye yükle", "Load into editor")}
                      </span>
                    </button>

                    {canRollback && !isConfirming ? (
                      <button
                        type="button"
                        className="btn quiet"
                        data-rollback-version={item.version}
                        onClick={() => setConfirmRollbackVersion(item.version)}
                      >
                        <RotateCcwIcon />
                        <span>{tx("Geri al", "Roll back")}</span>
                      </button>
                    ) : null}
                  </div>

                  {isConfirming ? (
                    <div
                      className="xray-inline-confirm"
                      role="region"
                      aria-label={tx("Geri alma onayı", "Rollback confirmation")}
                      data-rollback-confirm={item.version}
                    >
                      <p>
                        {tx(
                          `v${item.version} sürümüne geri dönülsün mü? Yeni bir v${nextVersionNumber} sürümü oluşturulur.`,
                          `Roll back to v${item.version}? This creates a new v${nextVersionNumber} version.`,
                        )}
                      </p>
                      <div className="xray-inline-confirm-actions">
                        <button
                          type="button"
                          className="btn primary"
                          disabled={isRollingBack}
                          aria-busy={isRollingBack}
                          data-confirm-rollback={item.version}
                          onClick={() => handleConfirmRollback(item.version)}
                        >
                          {tx("Onayla", "Confirm")}
                        </button>
                        <button
                          type="button"
                          className="btn quiet"
                          disabled={isRollingBack}
                          onClick={() => setConfirmRollbackVersion(null)}
                        >
                          {tx("Vazgeç", "Cancel")}
                        </button>
                      </div>
                    </div>
                  ) : null}
                </li>
              );
            })}
          </ul>
        )}
      </section>

      {sortedSpecs.length >= 2 ? (
        <section className="xray-card" aria-label={tx("Sürüm farkı", "Version diff")}>
          <header className="xray-card-head">
            <h3>{tx("Sürüm farkı", "Version diff")}</h3>
            <div className="xray-diff-selectors">
              <label htmlFor={fromSelectId} className="sr-only">
                {tx("Eski sürüm", "From version")}
              </label>
              <select
                id={fromSelectId}
                className="xray-select"
                value={diffFromVersion ?? ""}
                onChange={(e) => setDiffFromVersion(Number(e.target.value))}
              >
                {sortedSpecs.map((s) => (
                  <option key={s.version} value={s.version}>
                    v{s.version}
                  </option>
                ))}
              </select>
              <span aria-hidden="true">→</span>
              <label htmlFor={toSelectId} className="sr-only">
                {tx("Yeni sürüm", "To version")}
              </label>
              <select
                id={toSelectId}
                className="xray-select"
                value={diffToVersion ?? ""}
                onChange={(e) => setDiffToVersion(Number(e.target.value))}
              >
                {sortedSpecs.map((s) => (
                  <option key={s.version} value={s.version}>
                    v{s.version}
                  </option>
                ))}
              </select>
            </div>
          </header>

          {diffLoading ? (
            <p className="xray-empty">
              {tx("Fark hesaplanıyor…", "Computing diff…")}
            </p>
          ) : diffError !== null ? (
            <p className="xray-error-text">{diffError}</p>
          ) : diffData !== null ? (
            <div className="xray-diff-body" data-spec-diff="true">
              <div className="xray-diff-flags">
                {diffData.fetch_plan_changed ? (
                  <span className="xray-chip xray-chip--warn">
                    {tx("Erişim planı değişti", "Fetch plan changed")}
                  </span>
                ) : null}
                {diffData.expectations_changed ? (
                  <span className="xray-chip xray-chip--warn">
                    {tx("Beklentiler değişti", "Expectations changed")}
                  </span>
                ) : null}
                {!diffData.fetch_plan_changed &&
                !diffData.expectations_changed &&
                diffData.extractor_unified_diff.trim().length === 0 ? (
                  <span className="xray-chip">
                    {tx("Kod farkı yok", "No extractor code changes")}
                  </span>
                ) : null}
              </div>

              {diffData.extractor_unified_diff.trim().length > 0 ? (
                <pre className="xray-diff-pre">
                  {diffData.extractor_unified_diff
                    .split("\n")
                    .map((line, index) => (
                      <span key={index} className={getDiffLineClass(line)}>
                        {line}
                      </span>
                    ))}
                </pre>
              ) : null}
            </div>
          ) : (
            <p className="xray-empty">
              {tx(
                "Karşılaştırmak için iki farklı sürüm seçin.",
                "Select two different versions to compare.",
              )}
            </p>
          )}
        </section>
      ) : null}

      <section
        className="xray-card"
        aria-label={tx("Manuel düzenleyici", "Manual editor")}
      >
        <header className="xray-card-head">
          <h3>{tx("Manuel düzenleyici", "Manual editor")}</h3>
          {loadedSpec !== null ? (
            <span className="xray-card-meta num">
              {tx(
                `Temel: v${loadedSpec.version}`,
                `Base: v${loadedSpec.version}`,
              )}
            </span>
          ) : null}
        </header>

        {schemaLocked ? (
          <div className="xray-notice-bar" data-schema-locked="true">
            <ShieldCheckIcon />
            <span>
              {tx(
                "Şema ve kayıt anahtarı kilitlidir",
                "Schema and record key are locked",
              )}
            </span>
          </div>
        ) : null}

        {editorLoading ? (
          <p className="xray-empty">
            {tx("Sürüm ayrıntısı yükleniyor…", "Loading spec details…")}
          </p>
        ) : loadedSpec === null ? (
          <p className="xray-empty">
            {tx(
              "Düzenlenecek etkin çıkarıcı sürümü yok.",
              "No active extractor spec available to edit.",
            )}
          </p>
        ) : (
          <div className="xray-editor-form">
            {isBuiltin ? (
              <div className="xray-notice-bar" data-builtin-notice="true">
                <AlertTriangleIcon />
                <span>
                  {tx(
                    "Yerleşik çıkarıcı: Python kodu düzenlenmez; erişim planı ve beklentiler güncellenebilir.",
                    "Built-in extractor: Python code is managed internally; fetch plan and expectations can still be edited.",
                  )}
                </span>
              </div>
            ) : null}

            <div className="xray-field-grid">
              <div className="xray-field">
                <label htmlFor={seedUrlId}>
                  {tx("Başlangıç adresi", "Seed URL")}
                </label>
                <input
                  id={seedUrlId}
                  type="url"
                  className="xray-input"
                  value={seedUrl}
                  onChange={(e) => {
                    setSeedUrl(e.target.value);
                    setIsDirty(true);
                  }}
                />
              </div>

              <div className="xray-field">
                <label htmlFor={tierSelectId}>
                  {tx("Erişim modu", "Fetch mode")}
                </label>
                <select
                  id={tierSelectId}
                  className="xray-select"
                  value={fetchTier}
                  onChange={(e) => {
                    setFetchTier(e.target.value as FetchTier);
                    setIsDirty(true);
                  }}
                >
                  <option value="static_http">HTTP</option>
                  <option value="feed">Feed</option>
                  <option value="pdf">PDF</option>
                  <option value="browser">
                    {tx("Tarayıcı", "Browser")}
                  </option>
                </select>
              </div>

              <div className="xray-field">
                <label htmlFor={minRecordsId}>
                  {tx("En az kayıt", "Minimum records")}
                </label>
                <input
                  id={minRecordsId}
                  type="number"
                  min={0}
                  step={1}
                  className="xray-input num"
                  value={minRecords}
                  onChange={(e) => {
                    setMinRecords(e.target.value);
                    setIsDirty(true);
                  }}
                />
              </div>

              <div className="xray-field xray-field--checkbox">
                <label className="xray-checkbox-label">
                  <input
                    type="checkbox"
                    checked={canBeEmpty}
                    onChange={(e) => {
                      setCanBeEmpty(e.target.checked);
                      setIsDirty(true);
                    }}
                  />
                  <span>
                    {tx("Boş listeye izin ver", "Allow empty list")}
                  </span>
                </label>
              </div>
            </div>

            <div className="xray-subblock">
              <div className="xray-subblock-head">
                <span className="xray-subblock-title">
                  {tx("Gizli başlık bağlamaları", "Secret header bindings")}
                </span>
                <button
                  type="button"
                  className="btn quiet"
                  disabled={
                    fetchTier === "browser" ||
                    secrets.filter(
                      (sec) => sec.kind === "header" || sec.kind === "cookie",
                    ).length === 0
                  }
                  onClick={() => {
                    const tier1Secrets = secrets.filter(
                      (sec) => sec.kind === "header" || sec.kind === "cookie",
                    );
                    setBindings((prev) => [
                      ...prev,
                      {
                        id: nextBindingId,
                        headerName: "Authorization",
                        secretName: tier1Secrets[0]?.name ?? "",
                      },
                    ]);
                    setNextBindingId((n) => n + 1);
                    setIsDirty(true);
                  }}
                >
                  <PlusIcon />
                  <span>{tx("Başlık bağla", "Bind secret")}</span>
                </button>
              </div>

              {fetchTier === "browser" ? (
                <p className="xray-helper-text">
                  {tx(
                    "Gizli başlık ekleme yalnızca HTTP / Feed / PDF modlarında desteklenir.",
                    "Secret header injection is only supported for HTTP, Feed, and PDF modes.",
                  )}
                </p>
              ) : bindings.length === 0 ? (
                <p className="xray-helper-text">
                  {secrets.filter(
                    (sec) => sec.kind === "header" || sec.kind === "cookie",
                  ).length === 0
                    ? tx(
                        "Henüz kayıtlı site girişi yok (Ayarlar → Site girişleri).",
                        "No sign-ins saved yet (add one under Settings → Site sign-ins).",
                      )
                    : tx(
                        "Bu kaynağa bağlı gizli başlık yok.",
                        "No secret headers bound to this source.",
                      )}
                </p>
              ) : (
                <div className="xray-bindings-list">
                  {bindings.map((row) => (
                    <div key={row.id} className="xray-binding-row">
                      <input
                        type="text"
                        className="xray-input"
                        aria-label={tx("HTTP başlık adı", "HTTP header name")}
                        placeholder="Authorization"
                        value={row.headerName}
                        onChange={(e) => {
                          const val = e.target.value;
                          setBindings((prev) =>
                            prev.map((item) =>
                              item.id === row.id
                                ? { ...item, headerName: val }
                                : item,
                            ),
                          );
                          setIsDirty(true);
                        }}
                      />
                      <select
                        className="xray-select"
                        aria-label={tx("Gizli anahtar", "Secret name")}
                        value={row.secretName}
                        onChange={(e) => {
                          const val = e.target.value;
                          setBindings((prev) =>
                            prev.map((item) =>
                              item.id === row.id
                                ? { ...item, secretName: val }
                                : item,
                            ),
                          );
                          setIsDirty(true);
                        }}
                      >
                        <option value="">
                          {tx("Anahtar seçin", "Select secret")}
                        </option>
                        {secrets
                          .filter(
                            (sec) =>
                              sec.kind === "header" || sec.kind === "cookie",
                          )
                          .map((sec) => (
                            <option key={sec.name} value={sec.name}>
                              {sec.name} ({sec.allowed_domains.join(", ")})
                            </option>
                          ))}
                      </select>
                      <button
                        type="button"
                        className="btn quiet"
                        onClick={() => {
                          setBindings((prev) =>
                            prev.filter((item) => item.id !== row.id),
                          );
                          setIsDirty(true);
                        }}
                      >
                        {tx("Kaldır", "Remove")}
                      </button>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {!isBuiltin ? (
              <div className="xray-field">
                <label htmlFor={codeEditorId}>
                  {tx("Çıkarıcı kodu (Python)", "Extractor code (Python)")}
                </label>
                <textarea
                  id={codeEditorId}
                  className="xray-code-editor"
                  spellCheck={false}
                  rows={14}
                  value={extractorCode}
                  onChange={(e) => {
                    setExtractorCode(e.target.value);
                    setIsDirty(true);
                  }}
                />
              </div>
            ) : null}

            <div className="xray-field">
              <label htmlFor={summaryId}>
                {tx("Değişiklik özeti", "Change summary")}
              </label>
              <input
                id={summaryId}
                type="text"
                className="xray-input"
                maxLength={240}
                placeholder={tx(
                  "Örn. Yeni fiyat seçicisi güncellendi",
                  "e.g. Updated price selector for new layout",
                )}
                value={summary}
                onChange={(e) => {
                  setSummary(e.target.value);
                  setIsDirty(true);
                }}
              />
            </div>

            <div className="xray-editor-actions">
              <button
                type="button"
                className="btn quiet"
                disabled={isDryRunning || isSaving}
                aria-busy={isDryRunning}
                data-action="dry-run-spec"
                onClick={handleDryRun}
              >
                <RefreshIcon className={isDryRunning ? "spin" : undefined} />
                <span>
                  {tx("Test et (Kuru çalıştırma)", "Dry-run test")}
                </span>
              </button>

              <button
                type="button"
                className="btn primary"
                disabled={isDryRunning || isSaving}
                aria-busy={isSaving}
                data-action="save-manual-spec"
                onClick={handleSaveManual}
              >
                <CheckCircleIcon />
                <span>
                  {tx("Kaydet ve etkinleştir", "Save & activate")}
                </span>
              </button>
            </div>

            {editorFailed ? errorBanner : null}

            {dryRunResult !== null ? (
              <div
                className={
                  dryRunResult.ok
                    ? "xray-dryrun-box xray-dryrun-box--ok"
                    : "xray-dryrun-box xray-dryrun-box--err"
                }
                data-dry-run-ok={dryRunResult.ok ? "true" : "false"}
              >
                <div className="xray-dryrun-head">
                  <strong>
                    {dryRunResult.ok
                      ? tx(
                          `Kuru çalıştırma geçti — ${formatCount(dryRunResult.records_extracted, locale)} kayıt`,
                          `Dry-run passed — ${formatCount(dryRunResult.records_extracted, locale)} records`,
                        )
                      : tx(
                          "Kuru çalıştırma başarısız",
                          "Dry-run failed",
                        )}
                  </strong>
                  <span className="xray-time num">
                    {Math.round(dryRunResult.duration_ms)} ms
                  </span>
                </div>

                {(dryRunResult.validation_errors?.length ?? 0) > 0 ? (
                  <ul className="xray-dryrun-errors">
                    {(dryRunResult.validation_errors ?? []).map(
                      (errLine, i) => (
                        <li key={i}>{describeDryRunError(errLine, locale)}</li>
                      ),
                    )}
                  </ul>
                ) : null}

                {!dryRunResult.ok && dryRunResult.stderr_tail.trim().length > 0 ? (
                  <pre className="xray-preview-pre" data-dry-run-stderr="true">
                    {dryRunResult.stderr_tail.trim()}
                  </pre>
                ) : null}

                {(dryRunResult.preview_records?.length ?? 0) > 0 ? (
                  <pre className="xray-preview-pre">
                    {JSON.stringify(
                      (dryRunResult.preview_records ?? []).slice(0, 5),
                      null,
                      2,
                    )}
                  </pre>
                ) : null}
              </div>
            ) : null}
          </div>
        )}
      </section>
    </div>
  );
}
