import { useState, type ReactNode } from "react";

import type { ProbationVerificationDTO } from "../api/sourcesClient";
import { useLocale, type Locale } from "../i18n";
import { sanitizeSingleLine } from "../lib/format";
import {
  canShowManualRepairButton,
  getHealthLabelTr,
  getInvalidPdfContentTypeMessage,
  getRepairAttemptNumber,
  getSecretBindingErrorMessage,
  isBrowserUnavailableMessage,
  isInvalidPdfContentTypeMessage,
  isRepairExhausted,
  isSecretBindingErrorMessage,
  MAX_REPAIR_ATTEMPTS_PER_INCIDENT,
  type SourceDetailDTO,
  type SourceOperationalState,
} from "../lib/recordView";
import {
  AlertOctagonIcon,
  AlertTriangleIcon,
  CheckCircleIcon,
  ClockIcon,
  RefreshIcon,
  ShieldCheckIcon,
  WifiOffIcon,
  XIcon,
} from "./Icons";

export interface StateBannerProps {
  readonly sourceId?: string;
  readonly detail: SourceDetailDTO;
  readonly operationalState: SourceOperationalState;
  readonly runNotice?: string | null;
  readonly apiError?: string | null;
  readonly onRetry?: () => void;
  readonly onDismissNotice?: () => void;
  readonly onRebaseline?: (sourceId: string) => void | Promise<unknown>;
  readonly isRebaselining?: boolean;
  readonly rebaselineError?: string | null;
  readonly rebaselineNotice?: string | null;
  readonly onDismissRebaselineFeedback?: () => void;
  readonly llmConfigured?: boolean;
  /** Outcome of the newest double-check, to tell why the count did not move. */
  readonly lastVerification?: ProbationVerificationDTO | null;
  readonly onTriggerRepair?: (sourceId: string) => void | Promise<unknown>;
  readonly isStartingRepair?: boolean;
  readonly repairError?: string | null;
  readonly repairNotice?: string | null;
  readonly onDismissRepairFeedback?: () => void;
}

interface RebaselineBannerControls {
  readonly isConfirming: boolean;
  readonly isRebaselining: boolean;
  readonly onOpenConfirm: () => void;
  readonly onCancelConfirm: () => void;
  readonly onConfirm: () => void;
}

interface RepairBannerControls {
  readonly canTrigger: boolean;
  readonly isStartingRepair: boolean;
  readonly onTrigger: () => void;
}

const MAX_ERROR_DETAIL_LENGTH = 240;

function sanitizeSingleLineMessage(
  message: string | null | undefined,
): string | null {
  return sanitizeSingleLine(message, MAX_ERROR_DETAIL_LENGTH);
}

function renderManualRepairButton(
  repairControls: RepairBannerControls | null,
  locale: Locale,
): ReactNode | null {
  if (repairControls === null || !repairControls.canTrigger) {
    return null;
  }

  return (
    <button
      type="button"
      className="btn quiet"
      disabled={repairControls.isStartingRepair}
      aria-busy={repairControls.isStartingRepair}
      onClick={repairControls.onTrigger}
      data-action="trigger-repair"
    >
      {locale === "en" ? "Try automatic repair" : "Otomatik onarımı dene"}
    </button>
  );
}

function renderOperationalHealthBanner(
  detail: SourceDetailDTO,
  operationalState: SourceOperationalState,
  rebaselineControls: RebaselineBannerControls | null,
  repairControls: RepairBannerControls | null,
  locale: Locale,
): ReactNode | null {
  const repairExhausted = isRepairExhausted(detail);
  const healthErrorDetail =
    operationalState.runFailure === null && !repairExhausted
      ? sanitizeSingleLineMessage(detail.last_error_message)
      : null;
  const repairButton = renderManualRepairButton(repairControls, locale);

  switch (operationalState.sourceState) {
    case "key_drift":
      return (
        <div
          key="key-drift"
          className="state-banner state-banner--danger"
          role="alert"
          data-banner="key-drift"
        >
          <AlertOctagonIcon />
          <div className="state-banner-body">
            <p>
              <strong>
                {locale === "en"
                  ? "All record IDs on the site changed at once."
                  : "Sitedeki tüm kayıt kimlikleri birden değişti."}
              </strong>{" "}
              {locale === "en"
                ? "Because the content looked unchanged, we did not treat this as a bulk add/remove; no changes were applied and no alerts were sent. Previous records are shown."
                : "İçerik aynı göründüğü için bunu toplu kalkış/ekleme saymadık; değişiklikler uygulanmadı ve bildirim gitmedi. Önceki kayıtlar gösteriliyor."}{" "}
              {repairExhausted
                ? locale === "en"
                  ? "Automatic repair could not resolve the ID change either; if the new IDs are permanent, you can save the current list as a new baseline."
                  : "Otomatik onarım da kimlik değişimini çözemedi; kimlikler kalıcı olarak değiştiyse güncel listeyi yeni başlangıç noktası olarak kaydedebilirsiniz."
                : locale === "en"
                  ? "If the ID change is permanent, save the current list as a new baseline, or wait for the next check to recover automatically if the site reverts."
                  : "Kimlikler kalıcı olarak değiştiyse güncel listeyi yeni başlangıç noktası olarak kaydedebilir ya da site eski kimliklere döndüğünde sonraki kontrolle kaynağın yeniden sağlıklı olmasını bekleyebilirsiniz."}
            </p>
            {rebaselineControls !== null ? (
              rebaselineControls.isConfirming ? (
                <div
                  className="state-banner-confirm"
                  role="region"
                  aria-label={
                    locale === "en"
                      ? "Confirm baseline reset"
                      : "Başlangıç listesini yenileme onayı"
                  }
                  data-rebaseline-confirm="true"
                >
                  <p className="state-banner-confirm-copy">
                    {locale === "en"
                      ? "Previous records will be archived (and remain visible under Removed) while the site's current list is saved as the new baseline. Feedback on archived records is cleared; this action sends no alerts and makes no language model calls."
                      : "Eski kayıtlar arşivlenir (Kaldırılanlar filtresi altında görünmeye devam eder) ve sitenin güncel kayıtları yeni başlangıç noktası olarak kaydedilir. Eski kayıtlara ait geri bildirimler temizlenir; bu işlem bildirim veya dil modeli çağrısı üretmez."}
                  </p>
                  <div className="state-banner-confirm-actions">
                    <button
                      type="button"
                      className="btn primary"
                      disabled={rebaselineControls.isRebaselining}
                      aria-busy={rebaselineControls.isRebaselining}
                      onClick={rebaselineControls.onConfirm}
                    >
                      {locale === "en" ? "Confirm" : "Onayla"}
                    </button>
                    <button
                      type="button"
                      className="btn quiet"
                      disabled={rebaselineControls.isRebaselining}
                      onClick={rebaselineControls.onCancelConfirm}
                    >
                      {locale === "en" ? "Cancel" : "Vazgeç"}
                    </button>
                  </div>
                </div>
              ) : (
                <div className="state-banner-inline-actions">
                  <button
                    type="button"
                    className="btn quiet"
                    onClick={rebaselineControls.onOpenConfirm}
                  >
                    {locale === "en"
                      ? "Save current list as new baseline"
                      : "Güncel listeyi yeni başlangıç noktası yap"}
                  </button>
                  {repairButton}
                </div>
              )
            ) : repairButton !== null ? (
              <div className="state-banner-inline-actions">{repairButton}</div>
            ) : null}
          </div>
        </div>
      );

    case "confirmed_drift":
      return (
        <div
          key="confirmed-drift"
          className="state-banner state-banner--warn"
          role="status"
          aria-live="polite"
          data-banner="confirmed-drift"
        >
          <AlertTriangleIcon />
          <div className="state-banner-body">
            <p>
              <strong>
                {locale === "en"
                  ? "Page layout changed."
                  : "Sayfa düzeni değişti."}
              </strong>{" "}
              {locale === "en"
                ? "The current extractor could not read the updated page. Automatic repair is queued; your last healthy records are preserved."
                : "Kaynak sayfası değiştiği için mevcut çıkarıcı sonuç üretemedi. Otomatik onarım sıraya alındı; son sağlıklı kayıtlar korunuyor."}
            </p>
          </div>
        </div>
      );

    case "repairing": {
      const attemptNumber = getRepairAttemptNumber(detail);
      return (
        <div
          key="repairing"
          className="state-banner state-banner--warn"
          role="status"
          aria-live="polite"
          data-banner="repairing"
        >
          <AlertTriangleIcon />
          <div className="state-banner-body">
            <p>
              {locale === "en" ? (
                <>
                  <strong>Automatically repairing extractor…</strong> FarenAI is
                  patching the extractor for the updated layout and testing it
                  in an isolated sandbox (
                  <span className="num">
                    Attempt {attemptNumber}/{MAX_REPAIR_ATTEMPTS_PER_INCIDENT}
                  </span>
                  ). Last healthy records remain visible.
                </>
              ) : (
                <>
                  <strong>Çıkarıcı otomatik onarılıyor…</strong> FarenAI güncel
                  sayfa yapısına uygun yama üretip yalıtılmış ortamda test ediyor
                  (
                  <span className="num">
                    Deneme {attemptNumber}/{MAX_REPAIR_ATTEMPTS_PER_INCIDENT}
                  </span>
                  ). Son sağlıklı kayıtlar görünür kalır.
                </>
              )}
            </p>
            <div className="state-banner-inline-actions">
              <span
                className="repair-status-pill"
                aria-disabled="true"
                data-repair-pill="running"
              >
                {locale === "en" ? "Repair in progress…" : "Onarım sürüyor…"}
              </span>
            </div>
          </div>
        </div>
      );
    }

    case "probation": {
      const hasSucceededRepair =
        detail.latest_repair_attempt?.status === "succeeded" &&
        detail.active_spec_version !== null &&
        detail.active_spec_version !== undefined;

      return (
        <div
          key="repair-probation"
          className="state-banner state-banner--info"
          role="status"
          aria-live="polite"
          data-banner="repair-probation"
        >
          <ShieldCheckIcon />
          <div className="state-banner-body">
            <p>
              {hasSucceededRepair ? (
                locale === "en" ? (
                  <>
                    <strong className="num">
                      Extractor automatically repaired (version v
                      {detail.active_spec_version}).
                    </strong>{" "}
                    Last healthy records stay visible until the first live check
                    completes; once{" "}
                    <span className="num">
                      Verifying {detail.probation_verified_runs}/
                      {detail.probation_required_runs}
                    </span>{" "}
                    finishes, checks run without AI ($0) again.
                  </>
                ) : (
                  <>
                    <strong className="num">
                      Çıkarıcı otomatik onarıldı (sürüm v
                      {detail.active_spec_version}).
                    </strong>{" "}
                    Yeni sürümle ilk canlı kontrol tamamlanana kadar son
                    sağlıklı kayıtlar görünür kalır;{" "}
                    <span className="num">
                      Doğrulama {detail.probation_verified_runs}/
                      {detail.probation_required_runs}
                    </span>{" "}
                    bitince yeniden yapay zekâsız ($0) çalışır.
                  </>
                )
              ) : locale === "en" ? (
                <>
                  <strong>Extractor version under monitoring.</strong> Last
                  healthy records stay visible until the first live check
                  completes; once{" "}
                  <span className="num">
                    Verifying {detail.probation_verified_runs}/
                    {detail.probation_required_runs}
                  </span>{" "}
                  finishes, checks run without AI ($0) again.
                </>
              ) : (
                <>
                  <strong>Çıkarıcı sürümü izlemede.</strong> İlk canlı kontrol
                  tamamlanana kadar son sağlıklı kayıtlar görünür kalır;{" "}
                  <span className="num">
                    Doğrulama {detail.probation_verified_runs}/
                    {detail.probation_required_runs}
                  </span>{" "}
                  bitince yeniden yapay zekâsız ($0) çalışır.
                </>
              )}
            </p>
          </div>
        </div>
      );
    }

    case "consecutive_suspect_escalation": {
      if (operationalState.incident?.reason === "empty_streak") {
        return (
          <div
            key="empty-streak"
            className="state-banner state-banner--danger"
            role="alert"
            data-banner="empty-streak"
          >
            <AlertOctagonIcon />
            <div className="state-banner-body">
              <p>
                {locale === "en" ? (
                  <>
                    <strong>This page has been empty for days.</strong> It used
                    to have records. Open the page to check whether the list is
                    really empty or the site has changed.
                  </>
                ) : (
                  <>
                    <strong>Bu sayfa günlerdir boş.</strong> Daha önce burada
                    kayıt vardı. Liste gerçekten boş mu, yoksa site mi değişti,
                    sayfayı açıp kontrol edin.
                  </>
                )}
              </p>
            </div>
          </div>
        );
      }
      if (operationalState.incident?.reason === "repair_exhausted") {
        return (
          <div
            key="repair-exhausted"
            className="state-banner state-banner--danger"
            role="alert"
            data-banner="repair-exhausted"
          >
            <AlertOctagonIcon />
            <div className="state-banner-body">
              <p>
                {locale === "en" ? (
                  <>
                    <strong>Automatic repair could not finish.</strong> Diffing
                    was skipped and no alerts were sent; previous records are
                    preserved. Automatic repair attempts failed; you can retry
                    or re-inspect the source.
                  </>
                ) : (
                  <>
                    <strong>Otomatik onarım tamamlanamadı.</strong> Fark
                    hesaplaması atlandı ve bildirim gönderilmedi; önceki
                    kayıtlar korunuyor. Otomatik onarım denemeleri başarısız
                    oldu; yeniden deneyebilir veya kaynağı yeniden
                    inceleyebilirsiniz.
                  </>
                )}
              </p>
              {repairButton !== null ? (
                <div className="state-banner-inline-actions">
                  {repairButton}
                </div>
              ) : null}
            </div>
          </div>
        );
      }

      if (operationalState.incident?.reason === "repair_budget_exhausted") {
        return (
          <div
            key="repair-budget-exhausted"
            className="state-banner state-banner--danger"
            role="alert"
            data-banner="repair-budget-exhausted"
          >
            <AlertOctagonIcon />
            <div className="state-banner-body">
              <p>
                {locale === "en" ? (
                  <>
                    <strong>Daily automatic repair limit reached.</strong> This
                    source has used its daily automatic repair allowance;
                    previous records are preserved. Try again tomorrow or
                    re-inspect the source.
                  </>
                ) : (
                  <>
                    <strong>Günlük otomatik onarım sınırına ulaşıldı.</strong>{" "}
                    Bu kaynak için günlük otomatik onarım hakkı doldu; önceki
                    kayıtlar korunuyor. Yarın yeniden deneyebilir veya kaynağı
                    yeniden inceleyebilirsiniz.
                  </>
                )}
              </p>
              {repairButton !== null ? (
                <div className="state-banner-inline-actions">
                  {repairButton}
                </div>
              ) : null}
            </div>
          </div>
        );
      }

      if (operationalState.incident?.reason === "unknown") {
        return (
          <div
            key="needs-attention-other"
            className="state-banner state-banner--danger"
            role="alert"
            data-banner="needs-attention-other"
          >
            <AlertOctagonIcon />
            <div className="state-banner-body">
              <p>
                <strong>
                  {locale === "en"
                    ? "This source needs your attention."
                    : "Bu kaynak ilgilenmenizi gerektiriyor."}
                </strong>{" "}
                {locale === "en"
                  ? "Expected records could not be verified on the latest check, so changes were not applied; previous records are preserved."
                  : "Son kontrolde beklenen kayıtlar doğrulanamadığı için değişiklikler uygulanmadı; önceki kayıtlar korunuyor."}{" "}
                {repairExhausted
                  ? locale === "en"
                    ? "Automatic repair attempts failed; you can retry or re-inspect the source."
                    : "Otomatik onarım denemeleri başarısız oldu; yeniden deneyebilir veya kaynağı yeniden inceleyebilirsiniz."
                  : locale === "en"
                    ? "Once the page returns to its expected structure, the next check will restore Healthy. Automatic checks go on, at most hourly."
                    : "Sayfa beklenen yapıya döndüğünde bir sonraki kontrol kaynağı yeniden Sağlıklı yapar. Otomatik kontrol en çok saatte bir sürüyor."}
              </p>
              {healthErrorDetail !== null ? (
                <code className="state-banner-detail">{healthErrorDetail}</code>
              ) : null}
              {repairButton !== null ? (
                <div className="state-banner-inline-actions">
                  {repairButton}
                </div>
              ) : null}
            </div>
          </div>
        );
      }

      const escalationCount =
        operationalState.consecutiveSuspectRuns > 0
          ? operationalState.consecutiveSuspectRuns
          : operationalState.suspectEscalationThreshold;

      return (
        <div
          key="consecutive-suspect-escalation"
          className="state-banner state-banner--danger"
          role="alert"
          data-banner="consecutive-suspect-escalation"
        >
          <AlertOctagonIcon />
          <div className="state-banner-body">
            <p>
              <strong>
                {locale === "en"
                  ? `Could not read valid records for ${escalationCount} consecutive checks.`
                  : `Üst üste ${escalationCount} kontrolde sayfadan geçerli kayıt alınamadı.`}
              </strong>{" "}
              {locale === "en"
                ? "Diffing was skipped and no alerts were sent; previous records are shown as stale."
                : "Fark hesaplaması atlandı ve bildirim gönderilmedi; önceki kayıtlar bayat olarak gösteriliyor."}{" "}
              {repairExhausted
                ? locale === "en"
                  ? "Automatic repair attempts failed; you can retry or re-inspect the source."
                  : "Otomatik onarım denemeleri başarısız oldu; yeniden deneyebilir veya kaynağı yeniden inceleyebilirsiniz."
                : locale === "en"
                  ? "Once the page returns to its expected structure, the next check will restore Healthy. Automatic checks go on, at most hourly."
                  : "Sayfa beklenen yapıya döndüğünde bir sonraki kontrol kaynağı yeniden Sağlıklı yapar. Otomatik kontrol en çok saatte bir sürüyor."}
            </p>
            {healthErrorDetail !== null ? (
              <code className="state-banner-detail">{healthErrorDetail}</code>
            ) : null}
            {repairButton !== null ? (
              <div className="state-banner-inline-actions">{repairButton}</div>
            ) : null}
          </div>
        </div>
      );
    }

    case "suspect": {
      if (/^empty_held\b/.test(detail.last_error_message ?? "")) {
        return (
          <div
            key="empty-held"
            className="state-banner state-banner--warn"
            role="status"
            aria-live="polite"
            data-banner="empty-held"
          >
            <AlertTriangleIcon />
            <div className="state-banner-body">
              <p>
                <strong>
                  {locale === "en"
                    ? "The page came back empty."
                    : "Sayfa boş geldi."}
                </strong>{" "}
                {locale === "en"
                  ? "Your records are kept. If the page stays empty for at least an hour and three checks, they are marked as removed."
                  : "Kayıtlarınız duruyor. Sayfa en az bir saat ve üç kontrol boyunca boş kalırsa kaldırılmış sayılırlar."}
              </p>
            </div>
          </div>
        );
      }
      if (detail.health_state !== "suspect") {
        return (
          <div
            key="health-transition"
            className="state-banner state-banner--warn"
            role="status"
            aria-live="polite"
            data-banner="health-transition"
          >
            <AlertTriangleIcon />
            <div className="state-banner-body">
              <p>
                <strong>
                  {locale === "en"
                    ? `Source status: ${getHealthLabelTr(detail.health_state, locale)}.`
                    : `Kaynak durumu: ${getHealthLabelTr(detail.health_state, locale)}.`}
                </strong>{" "}
                {locale === "en"
                  ? "Previous records remain visible until confirmed."
                  : "Emin olana kadar önceki kayıtlar gösteriliyor."}
              </p>
              {healthErrorDetail !== null ? (
                <code className="state-banner-detail">{healthErrorDetail}</code>
              ) : null}
            </div>
          </div>
        );
      }

      const suspectCount =
        operationalState.consecutiveSuspectRuns > 0
          ? operationalState.consecutiveSuspectRuns
          : 1;

      return (
        <div
          key="suspect-stale"
          className="state-banner state-banner--warn"
          role="status"
          aria-live="polite"
          data-banner="suspect-stale"
        >
          <AlertTriangleIcon />
          <div className="state-banner-body">
            <p>
              {locale === "en" ? (
                <>
                  <strong>
                    Could not read expected records on the latest check.
                  </strong>{" "}
                  The page layout may have changed or the list may be
                  temporarily empty. No records are marked removed until
                  confirmed; previous records remain visible. After{" "}
                  {operationalState.suspectEscalationThreshold} consecutive
                  suspect checks it moves to &quot;Needs attention&quot; (check{" "}
                  {suspectCount} of{" "}
                  {operationalState.suspectEscalationThreshold}).
                </>
              ) : (
                <>
                  <strong>
                    Son kontrolde sayfadan beklenen kayıtlar alınamadı.
                  </strong>{" "}
                  Sayfa düzeni değişmiş veya liste geçici olarak boş gelmiş
                  olabilir. Emin olana kadar hiçbir kaydı kaldırılmış saymıyoruz;
                  önceki kayıtlar gösteriliyor. Üst üste{" "}
                  {operationalState.suspectEscalationThreshold} kontrol böyle
                  geçerse &quot;İlgilenmeniz gerekiyor&quot; olur; bu{" "}
                  {suspectCount}.&apos;si.
                </>
              )}
            </p>
            {healthErrorDetail !== null ? (
              <code className="state-banner-detail">{healthErrorDetail}</code>
            ) : null}
            {repairButton !== null ? (
              <div className="state-banner-inline-actions">{repairButton}</div>
            ) : null}
          </div>
        </div>
      );
    }

    case "fetch_error":
    case "interrupted":
    case "sandbox_unavailable":
    case "bulk_rotation":
    case "silent_baseline":
    case "pre_first_run":
    case "healthy":
      return null;
  }
}

export function StateBanner({
  sourceId,
  detail,
  operationalState,
  runNotice = null,
  apiError = null,
  onRetry,
  onDismissNotice,
  onRebaseline,
  isRebaselining = false,
  rebaselineError = null,
  rebaselineNotice = null,
  onDismissRebaselineFeedback,
  llmConfigured = false,
  lastVerification = null,
  onTriggerRepair,
  isStartingRepair = false,
  repairError = null,
  repairNotice = null,
  onDismissRepairFeedback,
}: StateBannerProps) {
  const { locale, tx } = useLocale();
  const effectiveSourceId = sourceId ?? detail.source_id;
  const [confirmingSourceId, setConfirmingSourceId] = useState<string | null>(
    null,
  );

  // Synchronously reset confirmation panel on source switch or leaving key_drift.
  if (
    confirmingSourceId !== null &&
    (confirmingSourceId !== effectiveSourceId ||
      operationalState.sourceState !== "key_drift")
  ) {
    setConfirmingSourceId(null);
  }

  const isConfirmingRebaseline =
    confirmingSourceId === effectiveSourceId &&
    operationalState.sourceState === "key_drift";

  const rebaselineControls: RebaselineBannerControls | null =
    onRebaseline !== undefined
      ? {
          isConfirming: isConfirmingRebaseline,
          isRebaselining,
          onOpenConfirm: () => {
            onDismissRebaselineFeedback?.();
            setConfirmingSourceId(effectiveSourceId);
          },
          onCancelConfirm: () => {
            if (!isRebaselining) {
              setConfirmingSourceId(null);
            }
          },
          onConfirm: () => {
            if (!isRebaselining) {
              void onRebaseline(effectiveSourceId);
            }
          },
        }
      : null;

  const repairControls: RepairBannerControls | null =
    onTriggerRepair !== undefined
      ? {
          canTrigger: canShowManualRepairButton(detail, llmConfigured),
          isStartingRepair,
          onTrigger: () => {
            if (!isStartingRepair) {
              onDismissRepairFeedback?.();
              void onTriggerRepair(effectiveSourceId);
            }
          },
        }
      : null;

  const verificationNote =
    lastVerification === null
      ? null
      : lastVerification.outcome === "inconclusive"
        ? /unavailable|not configured/i.test(lastVerification.detail)
          ? tx(
              "Son doğrulamada yapay zekâ modeli yanıt vermedi; sonraki kontrolde yeniden denenecek.",
              "The AI model did not answer during the last verification; it is tried again on the next check.",
            )
          : tx(
              "Son doğrulama kesin sonuç vermedi; sonraki kontrolde yeniden denenecek.",
              "The last verification was not conclusive; it is tried again on the next check.",
            )
        : lastVerification.outcome === "verified" && detail.probation_verified_runs > 0
          ? tx(
              "Sayım, sayfadaki liste değiştiğinde ilerler.",
              "The count moves on when the list on the page changes.",
            )
          : null;

  const banners: ReactNode[] = [];

  if (operationalState.isSseDisconnected) {
    banners.push(
      <div
        key="sse-disconnected"
        className="state-banner state-banner--warn"
        role="status"
        aria-live="polite"
        data-banner="sse-disconnected"
      >
        <WifiOffIcon />
        <div className="state-banner-body">
          <p>
            <strong>
              {tx("Canlı güncelleme durdu.", "Live updates paused.")}
            </strong>{" "}
            {tx(
              "Tablo son kontrol itibarıyla doğru. Bağlantı geri gelince liste baştan yüklenir, arada kaçan değişiklik kaybolmaz.",
              "The table reflects the latest check. Once connection returns, the list refreshes automatically without losing missed changes.",
            )}
          </p>
        </div>
      </div>,
    );
  }

  const healthBanner = renderOperationalHealthBanner(
    detail,
    operationalState,
    rebaselineControls,
    repairControls,
    locale,
  );
  if (healthBanner !== null) {
    banners.push(healthBanner);
  }

  const dismissLabel = tx("Kapat", "Dismiss");

  const normalizedRepairError = sanitizeSingleLineMessage(repairError);
  if (normalizedRepairError !== null) {
    banners.push(
      <div
        key="repair-error"
        className="state-banner state-banner--danger"
        role="alert"
        data-banner="repair-error"
      >
        <AlertOctagonIcon />
        <div className="state-banner-body">
          <p>{normalizedRepairError}</p>
        </div>
        {onDismissRepairFeedback !== undefined ? (
          <div className="state-banner-actions">
            <button
              type="button"
              className="icon-button"
              aria-label={dismissLabel}
              title={dismissLabel}
              onClick={onDismissRepairFeedback}
            >
              <XIcon />
            </button>
          </div>
        ) : null}
      </div>,
    );
  }

  const normalizedRepairNotice = sanitizeSingleLineMessage(repairNotice);
  if (normalizedRepairNotice !== null) {
    banners.push(
      <div
        key="repair-notice"
        className="state-banner state-banner--info"
        role="status"
        aria-live="polite"
        data-banner="repair-notice"
      >
        <ClockIcon />
        <div className="state-banner-body">
          <p>{normalizedRepairNotice}</p>
        </div>
        {onDismissRepairFeedback !== undefined ? (
          <div className="state-banner-actions">
            <button
              type="button"
              className="icon-button"
              aria-label={dismissLabel}
              title={dismissLabel}
              onClick={onDismissRepairFeedback}
            >
              <XIcon />
            </button>
          </div>
        ) : null}
      </div>,
    );
  }

  const normalizedRebaselineError = sanitizeSingleLineMessage(rebaselineError);
  if (normalizedRebaselineError !== null) {
    banners.push(
      <div
        key="rebaseline-error"
        className="state-banner state-banner--danger"
        role="alert"
        data-banner="rebaseline-error"
      >
        <AlertOctagonIcon />
        <div className="state-banner-body">
          <p>{normalizedRebaselineError}</p>
        </div>
        {onDismissRebaselineFeedback !== undefined ? (
          <div className="state-banner-actions">
            <button
              type="button"
              className="icon-button"
              aria-label={dismissLabel}
              title={dismissLabel}
              onClick={onDismissRebaselineFeedback}
            >
              <XIcon />
            </button>
          </div>
        ) : null}
      </div>,
    );
  }

  const normalizedRebaselineNotice = sanitizeSingleLineMessage(rebaselineNotice);
  if (normalizedRebaselineNotice !== null) {
    banners.push(
      <div
        key="rebaseline-notice"
        className="state-banner state-banner--info"
        role="status"
        aria-live="polite"
        data-banner="rebaseline-notice"
      >
        <CheckCircleIcon />
        <div className="state-banner-body">
          <p>{normalizedRebaselineNotice}</p>
        </div>
        {onDismissRebaselineFeedback !== undefined ? (
          <div className="state-banner-actions">
            <button
              type="button"
              className="icon-button"
              aria-label={dismissLabel}
              title={dismissLabel}
              onClick={onDismissRebaselineFeedback}
            >
              <XIcon />
            </button>
          </div>
        ) : null}
      </div>,
    );
  }

  if (operationalState.runFailure !== null) {
    const failureDetail = sanitizeSingleLineMessage(
      operationalState.runFailure.errorMessage,
    );
    const failureStatus = operationalState.runFailure.status;
    const isBrowserUnavailable =
      failureStatus === "sandbox_unavailable" &&
      isBrowserUnavailableMessage(failureDetail);
    const isInvalidPdf =
      failureStatus === "fetch_error" &&
      isInvalidPdfContentTypeMessage(failureDetail);
    const isSecretBinding =
      failureStatus === "fetch_error" &&
      isSecretBindingErrorMessage(failureDetail);
    const bannerAttr =
      failureStatus === "fetch_error"
        ? "fetch-error"
        : failureStatus === "sandbox_unavailable"
          ? isBrowserUnavailable
            ? "browser-unavailable"
            : "sandbox-unavailable"
          : "interrupted";

    banners.push(
      <div
        key="run-failure"
        className="state-banner state-banner--warn"
        role="alert"
        data-banner={bannerAttr}
      >
        <AlertTriangleIcon />
        <div className="state-banner-body">
          {failureStatus === "fetch_error" ? (
            isInvalidPdf ? (
              <p>
                <strong>{getInvalidPdfContentTypeMessage(locale)}</strong>{" "}
                {tx(
                  "Kayıtlar değişmedi ve bu bir site değişikliği sayılmaz. Sonraki kontrolde yeniden denenir.",
                  "Records were not modified and this is not treated as a site change. It will retry on the next check.",
                )}
              </p>
            ) : isSecretBinding ? (
              <p>
                <strong>{getSecretBindingErrorMessage(locale)}</strong>{" "}
                {tx(
                  "Kayıtlar değişmedi ve bu bir site değişikliği sayılmaz.",
                  "Records were not modified and this is not treated as a site change.",
                )}
              </p>
            ) : (
              <p>
                <strong>
                  {tx(
                    "Son kontrolde siteye ulaşılamadı.",
                    "Could not reach the site on the latest check.",
                  )}
                </strong>{" "}
                {tx(
                  "Kayıtlar değişmedi ve bu bir site değişikliği sayılmaz. Sonraki kontrolde yeniden denenir.",
                  "Records were not modified and this is not treated as a site change. It will retry on the next check.",
                )}
              </p>
            )
          ) : failureStatus === "sandbox_unavailable" ? (
            isBrowserUnavailable ? (
              <p>
                <strong>
                  {tx(
                    "Tarayıcı motoru şu anda kullanılamıyor.",
                    "The browser engine is currently unavailable.",
                  )}
                </strong>{" "}
                {tx(
                  "Docker çalışıyorsa tarayıcı görüntüsünü oluşturup yeniden deneyin. Kayıtlar değişmedi.",
                  "Make sure Docker is running and the browser image is built, then try again. Existing records were kept.",
                )}
              </p>
            ) : (
              <p>
                <strong>
                  {tx(
                    "Docker sandbox ortamına ulaşılamadı.",
                    "Docker sandbox is currently unavailable.",
                  )}
                </strong>{" "}
                {tx(
                  "Kayıtlar değişmedi ve bu bir site değişikliği sayılmaz. Docker çalışır duruma geldiğinde yeniden deneyebilirsiniz.",
                  "Records were not modified and this is not treated as a site change. Retry once Docker is running.",
                )}
              </p>
            )
          ) : (
            <p>
              <strong>
                {tx(
                  "Son kontrol teknik bir aksaklık nedeniyle tamamlanamadı.",
                  "The latest check could not finish due to a technical issue.",
                )}
              </strong>{" "}
              {tx(
                "Kayıtlar değişmedi ve bu bir site değişikliği sayılmaz.",
                "Records were not modified and this is not treated as a site change.",
              )}
            </p>
          )}
          {failureDetail !== null &&
          !isBrowserUnavailable &&
          !isInvalidPdf &&
          !isSecretBinding ? (
            <code className="state-banner-detail">{failureDetail}</code>
          ) : null}
        </div>
      </div>,
    );
  }

  const normalizedApiError = sanitizeSingleLineMessage(apiError);
  if (normalizedApiError !== null) {
    banners.push(
      <div
        key="api-error"
        className="state-banner state-banner--danger"
        role="alert"
        data-banner="api-error"
      >
        <AlertOctagonIcon />
        <div className="state-banner-body">
          <p>{normalizedApiError}</p>
        </div>
        {onRetry !== undefined ? (
          <div className="state-banner-actions">
            <button type="button" className="btn quiet" onClick={onRetry}>
              <RefreshIcon />
              <span>{tx("Tekrar dene", "Retry")}</span>
            </button>
          </div>
        ) : null}
      </div>,
    );
  }

  if (
    detail.graduation_state === "probation" &&
    detail.health_state !== "probation"
  ) {
    banners.push(
      <div
        key="probation"
        className="state-banner state-banner--info"
        role="status"
        aria-live="polite"
        data-banner="probation"
      >
        <ShieldCheckIcon />
        <div className="state-banner-body">
          <details className="quiet-details">
            <summary className="num">
              {tx("Doğrulama", "Verifying")} {detail.probation_verified_runs}/
              {detail.probation_required_runs}
            </summary>
            <p>
              {tx(
                "FarenAI bu sayfayı doğru okuduğundan emin oluyor. İki farklı listeden sonra kontroller yapay zekâ kullanmadan, ücretsiz sürer.",
                "FarenAI is still making sure it reads this page correctly. After two different lists, checks run without AI and cost nothing.",
              )}
            </p>
            {verificationNote !== null ? (
              <p data-verification-note="true">{verificationNote}</p>
            ) : null}
          </details>
        </div>
      </div>,
    );
  }

  const normalizedRunNotice = sanitizeSingleLineMessage(runNotice);
  if (normalizedRunNotice !== null) {
    banners.push(
      <div
        key="run-notice"
        className="state-banner state-banner--info"
        role="status"
        aria-live="polite"
        data-banner="run-notice"
      >
        <ClockIcon />
        <div className="state-banner-body">
          <p>{normalizedRunNotice}</p>
        </div>
        {onDismissNotice !== undefined ? (
          <div className="state-banner-actions">
            <button
              type="button"
              className="icon-button"
              aria-label={dismissLabel}
              title={dismissLabel}
              onClick={onDismissNotice}
            >
              <XIcon />
            </button>
          </div>
        ) : null}
      </div>,
    );
  }

  if (banners.length === 0) {
    return null;
  }

  return <div className="state-banners">{banners}</div>;
}
