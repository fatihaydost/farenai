import {
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type FormEvent,
  type ReactNode,
} from "react";

import {
  ApiError,
  type FeedbackCreateRequest,
  type FeedbackDTO,
  type RadarCreateInput,
  type RadarDetailDTO,
  type RadarUpdateRequest,
  type SourceSummaryDTO,
} from "../api/sourcesClient";
import {
  formatScheduleInterval,
  getGraduationBadgeLabelTr,
  getHealthLabelTr,
  localizeApiErrorDetailTr,
} from "../lib/recordView";
import { useGroupFindings } from "../hooks/useGroupFindings";
import { type Locale, tx, useLocale } from "../i18n";
import { formatCount, sanitizeSingleLine as sanitizeSingleLineShared } from "../lib/format";
import { BriefCard } from "./BriefCard";
import { buildGroupNodes, describeFinding } from "../lib/groupNodes";
import { GroupMap } from "./GroupMap";
import { MAX_SCOPE_MARKS, RadarScope } from "./RadarScope";
import {
  AlertOctagonIcon,
  AlertTriangleIcon,
  CheckCircleIcon,
  ClockIcon,
  PauseIcon,
  PencilIcon,
  PlayIcon,
  RadarIcon,
  RefreshIcon,
  ShieldCheckIcon,
} from "./Icons";

export interface RadarCreateModeProps {
  readonly mode: "create";
  readonly sources: readonly SourceSummaryDTO[];
  readonly isMutating?: boolean;
  readonly error?: string | null;
  readonly onCreate: (payload: RadarCreateInput) => void | Promise<unknown>;
  readonly onCancel: () => void;
}

export interface RadarDetailModeProps {
  readonly mode: "detail";
  readonly radar: RadarDetailDTO;
  readonly allSources: readonly SourceSummaryDTO[];
  readonly isBatchRunning?: boolean;
  readonly isMutating?: boolean;
  readonly notice?: string | null;
  readonly error?: string | null;
  readonly feedbackByKey?: Readonly<Record<string, FeedbackDTO>>;
  readonly feedbackBusy?: boolean;
  readonly onTriggerRun: (radarId: string) => void | Promise<unknown>;
  readonly onUpdate: (
    radarId: string,
    payload: RadarUpdateRequest,
  ) => void | Promise<unknown>;
  readonly onDelete: (radarId: string) => void | Promise<unknown>;
  readonly onSelectSource: (sourceId: string) => void;
  readonly onSubmitFeedback?: (
    body: FeedbackCreateRequest,
  ) => void | Promise<unknown>;
  readonly onDeleteFeedback?: (
    feedbackId: string,
    sourceId: string,
    recordKey: string,
  ) => void | Promise<unknown>;
  readonly onDismissNotice?: () => void;
  readonly now?: Date;
}

export type RadarWorkspaceProps = RadarCreateModeProps | RadarDetailModeProps;

const MAX_RADAR_NAME_LENGTH = 120;
const MAX_RADAR_DESCRIPTION_LENGTH = 500;
const MAX_ERROR_MESSAGE_LENGTH = 240;

function sanitizeSingleLine(
  message: string | null | undefined,
): string | null {
  return sanitizeSingleLineShared(message, MAX_ERROR_MESSAGE_LENGTH);
}

function extractErrorMessage(
  error: unknown,
  fallback: string,
  locale: Locale,
): string {
  if (error instanceof ApiError) {
    return localizeApiErrorDetailTr(
      error.status,
      error.detail,
      fallback,
      locale,
    );
  }
  if (error instanceof Error) {
    return localizeApiErrorDetailTr(null, error.message, fallback, locale);
  }
  return fallback;
}

function invokeCallbackSafely(result: void | Promise<unknown>): void {
  if (result !== undefined && typeof result.then === "function") {
    void result.catch(() => undefined);
  }
}

function validateRadarFields(
  name: string,
  description: string,
  locale: Locale,
): { readonly field: "name" | "description"; readonly message: string } | null {
  const trimmedName = name.trim();
  if (trimmedName.length === 0) {
    return {
      field: "name",
      message: tx(
        "Grup adı boş bırakılamaz.",
        "Group name can't be empty.",
        locale,
      ),
    };
  }
  if (Array.from(trimmedName).length > MAX_RADAR_NAME_LENGTH) {
    return {
      field: "name",
      message: tx(
        `Grup adı en fazla ${MAX_RADAR_NAME_LENGTH} karakter olabilir.`,
        `Group name can be at most ${MAX_RADAR_NAME_LENGTH} characters.`,
        locale,
      ),
    };
  }
  if (Array.from(description.trim()).length > MAX_RADAR_DESCRIPTION_LENGTH) {
    return {
      field: "description",
      message: tx(
        `Açıklama en fazla ${MAX_RADAR_DESCRIPTION_LENGTH} karakter olabilir.`,
        `Description can be at most ${MAX_RADAR_DESCRIPTION_LENGTH} characters.`,
        locale,
      ),
    };
  }
  return null;
}

function mergeMemberOptions(
  allSources: readonly SourceSummaryDTO[],
  radarSources: readonly SourceSummaryDTO[],
): SourceSummaryDTO[] {
  const seen = new Set<string>();
  const merged: SourceSummaryDTO[] = [];

  for (const source of allSources) {
    if (!seen.has(source.source_id)) {
      seen.add(source.source_id);
      merged.push(source);
    }
  }
  for (const source of radarSources) {
    if (!seen.has(source.source_id)) {
      seen.add(source.source_id);
      merged.push(source);
    }
  }
  return merged;
}

function renderMemberHealth(
  source: SourceSummaryDTO,
  locale: Locale,
): ReactNode {
  const label = getHealthLabelTr(source.health_state, locale);

  switch (source.health_state) {
    case "healthy":
      return (
        <span className="st ok">
          <CheckCircleIcon />
          <span>{label}</span>
        </span>
      );
    case "needs_attention":
      return (
        <span className="st bad">
          <AlertOctagonIcon />
          <span>{label}</span>
        </span>
      );
    case "suspect":
    case "confirmed_drift":
    case "repairing":
    case "probation":
      return (
        <span className="st warn">
          <AlertTriangleIcon />
          <span>{label}</span>
        </span>
      );
  }
}

function RadarCreateView({
  sources,
  isMutating = false,
  error = null,
  onCreate,
  onCancel,
}: RadarCreateModeProps) {
  const { locale, tx: t } = useLocale();
  const headingId = useId();
  const nameInputId = useId();
  const descInputId = useId();
  const errorId = useId();
  const checkboxPrefix = useId();

  const [name, setName] = useState("");
  const [description, setDescription] = useState("");
  const [selectedIds, setSelectedIds] = useState<ReadonlySet<string>>(
    () => new Set(),
  );
  const [localError, setLocalError] = useState<string | null>(null);
  const [invalidField, setInvalidField] = useState<
    "name" | "description" | null
  >(null);
  const [localSubmitting, setLocalSubmitting] = useState(false);

  const mountedRef = useRef(true);
  const submittingRef = useRef(false);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const busy = isMutating || localSubmitting;
  const visibleError = localError ?? sanitizeSingleLine(error);

  const toggleSource = (sourceId: string): void => {
    setSelectedIds((prev) => {
      const next = new Set(prev);
      if (next.has(sourceId)) {
        next.delete(sourceId);
      } else {
        next.add(sourceId);
      }
      return next;
    });
  };

  const handleSubmit = async (
    event: FormEvent<HTMLFormElement>,
  ): Promise<void> => {
    event.preventDefault();
    if (busy || submittingRef.current) {
      return;
    }

    const validation = validateRadarFields(name, description, locale);
    if (validation !== null) {
      setInvalidField(validation.field);
      setLocalError(validation.message);
      return;
    }

    setInvalidField(null);
    setLocalError(null);
    submittingRef.current = true;
    setLocalSubmitting(true);

    const orderedIds = sources
      .filter((item) => selectedIds.has(item.source_id))
      .map((item) => item.source_id);

    try {
      await onCreate({
        name: name.trim(),
        description: description.trim(),
        source_ids: orderedIds,
      });
    } catch (err: unknown) {
      if (mountedRef.current) {
        setLocalError(
          extractErrorMessage(
            err,
            t("Grup oluşturulamadı.", "Couldn't create the group."),
            locale,
          ),
        );
      }
    } finally {
      submittingRef.current = false;
      if (mountedRef.current) {
        setLocalSubmitting(false);
      }
    }
  };

  return (
    <section
      className="radar-panel radar-create-panel"
      aria-labelledby={headingId}
      data-radar-mode="create"
    >
      <h1 id={headingId} className="radar-panel-title">
        {t("Yeni grup oluştur", "Create a new group")}
      </h1>
      <p className="radar-panel-lead">
        {t(
          "İlgili kaynakları tek bir grup altında toplayın. Bağlı kaynaklarda değişiklik yakalandığında ortak özet ve uyarılar burada birleşir.",
          "Group related sources in one group. When a change shows up on a linked source, the shared summary and alerts come together here.",
        )}
      </p>

      <form
        className="radar-form"
        onSubmit={(event) => {
          void handleSubmit(event);
        }}
        noValidate
      >
        {visibleError !== null ? (
          <div
            id={errorId}
            className="state-banner state-banner--danger"
            role="alert"
            data-error="radar-create"
          >
            <AlertOctagonIcon />
            <div className="state-banner-body">
              <p>{visibleError}</p>
            </div>
          </div>
        ) : null}

        <div className="radar-field">
          <label className="radar-field-label" htmlFor={nameInputId}>
            {t("Grup adı", "Group name")}
          </label>
          <input
            id={nameInputId}
            name="radar-name"
            type="text"
            className="radar-input"
            required
            maxLength={MAX_RADAR_NAME_LENGTH}
            value={name}
            onChange={(event) => {
              setName(event.target.value);
              if (invalidField === "name") {
                setInvalidField(null);
                setLocalError(null);
              }
            }}
            placeholder={t(
              "Örn: Yüksek Lisans Bursları",
              "E.g. Graduate scholarships",
            )}
            disabled={busy}
            autoComplete="off"
            aria-invalid={invalidField === "name" ? true : undefined}
            aria-describedby={
              invalidField === "name" && visibleError !== null
                ? errorId
                : undefined
            }
          />
        </div>

        <div className="radar-field">
          <label className="radar-field-label" htmlFor={descInputId}>
            {t("Kısa açıklama (isteğe bağlı)", "Short description (optional)")}
          </label>
          <textarea
            id={descInputId}
            name="radar-description"
            className="radar-textarea"
            rows={3}
            maxLength={MAX_RADAR_DESCRIPTION_LENGTH}
            value={description}
            onChange={(event) => {
              setDescription(event.target.value);
              if (invalidField === "description") {
                setInvalidField(null);
                setLocalError(null);
              }
            }}
            placeholder={t(
              "Örn: Doktora burs tutarları, son başvuru uzatmaları ve yeni açılan çağrılar öncelikli olsun.",
              "E.g. Prioritize PhD scholarship amounts, deadline extensions and newly opened calls.",
            )}
            disabled={busy}
            aria-invalid={invalidField === "description" ? true : undefined}
            aria-describedby={
              invalidField === "description" && visibleError !== null
                ? errorId
                : undefined
            }
          />
        </div>

        <fieldset className="radar-member-fieldset">
          <legend className="radar-field-label">
            {t("Bağlı kaynaklar (isteğe bağlı)", "Linked sources (optional)")}
          </legend>
          {sources.length === 0 ? (
            <p className="radar-empty-note">
              {t(
                "Henüz eklenmiş kaynak yok; grubu oluşturduktan sonra kaynak bağlayabilirsiniz.",
                "No sources added yet; you can link sources after creating the group.",
              )}
            </p>
          ) : (
            <ul className="radar-member-checklist">
              {sources.map((source) => {
                const checkboxId = `${checkboxPrefix}-${source.source_id}`;
                return (
                  <li key={source.source_id} className="radar-member-check-row">
                    <label
                      className="radar-member-check-label"
                      htmlFor={checkboxId}
                    >
                      <input
                        id={checkboxId}
                        name="radar-source-ids"
                        type="checkbox"
                        value={source.source_id}
                        checked={selectedIds.has(source.source_id)}
                        disabled={busy}
                        onChange={() => toggleSource(source.source_id)}
                      />
                      <span>{source.name}</span>
                    </label>
                    {source.radar_id !== null &&
                    source.radar_id !== undefined ? (
                      <span className="radar-member-hint">
                        {t("Başka grupta", "In another group")}
                      </span>
                    ) : null}
                  </li>
                );
              })}
            </ul>
          )}
        </fieldset>

        <div className="radar-form-actions">
          <button
            type="submit"
            className="btn primary"
            disabled={busy}
            aria-busy={busy}
          >
            {busy ? <RefreshIcon className="spin" /> : <RadarIcon />}
            <span>{busy
                ? t("Oluşturuluyor…", "Creating…")
                : t("Grubu oluştur", "Create group")}</span>
          </button>

          <button
            type="button"
            className="btn quiet"
            disabled={busy}
            onClick={onCancel}
          >
            {t("Vazgeç", "Cancel")}
          </button>
        </div>
      </form>
    </section>
  );
}

function RadarDetailView({
  radar,
  allSources,
  isBatchRunning = false,
  isMutating = false,
  notice = null,
  error = null,
  feedbackByKey,
  feedbackBusy = false,
  onTriggerRun,
  onUpdate,
  onDelete,
  onSelectSource,
  onSubmitFeedback,
  onDeleteFeedback,
  onDismissNotice,
  now,
}: RadarDetailModeProps) {
  const { locale, tx: t } = useLocale();
  const editNameId = useId();
  const editDescId = useId();
  const editErrorId = useId();
  const editCheckboxPrefix = useId();
  const membersHeadingId = useId();
  const briefsHeadingId = useId();

  const [isEditing, setIsEditing] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState(false);
  const [editName, setEditName] = useState(radar.name);
  const [editDescription, setEditDescription] = useState(radar.description);
  const [editSourceIds, setEditSourceIds] = useState<ReadonlySet<string>>(
    () => new Set(radar.sources.map((item) => item.source_id)),
  );
  const [editError, setEditError] = useState<string | null>(null);
  const [editInvalidField, setEditInvalidField] = useState<
    "name" | "description" | null
  >(null);
  const [localSubmitting, setLocalSubmitting] = useState(false);

  const mountedRef = useRef(true);
  const submittingRef = useRef(false);
  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  const busy = isMutating || localSubmitting;
  const batchRunning = isBatchRunning || radar.batch_running;
  const isActive = radar.status === "active" && radar.enabled;
  const memberOptions = mergeMemberOptions(allSources, radar.sources);

  const sourceNamesById: Record<string, string> = {};
  for (const source of memberOptions) {
    sourceNamesById[source.source_id] = source.name;
  }

  const normalizedError = sanitizeSingleLine(error);
  const normalizedNotice = sanitizeSingleLine(notice);
  const trimmedDescription = radar.description.trim();

  const openEditMode = (): void => {
    if (isEditing) {
      setIsEditing(false);
      setEditError(null);
      setEditInvalidField(null);
      return;
    }
    setConfirmDelete(false);
    setEditName(radar.name);
    setEditDescription(radar.description);
    setEditSourceIds(new Set(radar.sources.map((item) => item.source_id)));
    setEditError(null);
    setEditInvalidField(null);
    setIsEditing(true);
  };

  const toggleEditSource = (sourceId: string): void => {
    setEditSourceIds((prev) => {
      const next = new Set(prev);
      if (next.has(sourceId)) {
        next.delete(sourceId);
      } else {
        next.add(sourceId);
      }
      return next;
    });
  };

  const handleEditSubmit = async (
    event: FormEvent<HTMLFormElement>,
  ): Promise<void> => {
    event.preventDefault();
    if (busy || submittingRef.current || batchRunning) {
      return;
    }

    const validation = validateRadarFields(
      editName,
      editDescription,
      locale,
    );
    if (validation !== null) {
      setEditInvalidField(validation.field);
      setEditError(validation.message);
      return;
    }

    setEditInvalidField(null);
    setEditError(null);
    submittingRef.current = true;
    setLocalSubmitting(true);

    const orderedIds = memberOptions
      .filter((item) => editSourceIds.has(item.source_id))
      .map((item) => item.source_id);

    try {
      const result = await onUpdate(radar.radar_id, {
        name: editName.trim(),
        description: editDescription.trim(),
        source_ids: orderedIds,
      });
      if (mountedRef.current && result !== null) {
        setIsEditing(false);
      }
    } catch (err: unknown) {
      if (mountedRef.current) {
        setEditError(
          extractErrorMessage(
            err,
            t("Grup güncellenemedi.", "Couldn't update the group."),
            locale,
          ),
        );
      }
    } finally {
      submittingRef.current = false;
      if (mountedRef.current) {
        setLocalSubmitting(false);
      }
    }
  };

  const handleTogglePause = (): void => {
    if (busy || submittingRef.current || batchRunning) {
      return;
    }
    const nextStatus = isActive ? "paused" : "active";
    invokeCallbackSafely(onUpdate(radar.radar_id, { status: nextStatus }));
  };

  const handleConfirmDelete = async (): Promise<void> => {
    if (busy || submittingRef.current || batchRunning) {
      return;
    }
    submittingRef.current = true;
    setLocalSubmitting(true);
    try {
      const result = await onDelete(radar.radar_id);
      if (mountedRef.current && result !== false) {
        setConfirmDelete(false);
      }
    } catch {
      // Errors are surfaced by parent state via `error` prop.
    } finally {
      submittingRef.current = false;
      if (mountedRef.current) {
        setLocalSubmitting(false);
      }
    }
  };

  const healthySourceCount = radar.sources.filter(
    (item) => item.health_state === "healthy",
  ).length;

  const findings = useGroupFindings(radar.sources);
  const nodes = useMemo(
    () => buildGroupNodes(radar.sources, findings, locale),
    [radar.sources, findings, locale],
  );
  const found = Object.values(findings).map((item) => item.added + item.changed);
  const foundCount = found.reduce((sum, count) => sum + count, 0);
  const freshCount = found.filter((count) => count > 0).length;

  const titleRow = (
    <div className="radar-title-row">
      <h1>{radar.name}</h1>
      <span
        className={
          isActive
            ? "radar-status radar-status--active"
            : "radar-status radar-status--paused"
        }
      >
        {isActive ? <PlayIcon /> : <PauseIcon />}
        <span>{isActive ? t("Aktif", "Active") : t("Duraklatıldı", "Paused")}</span>
      </span>
    </div>
  );
  const description =
    trimmedDescription.length > 0 ? (
      <p className="radar-description">{trimmedDescription}</p>
    ) : null;
  const signal = (
    <p className="band-signal">
      {radar.sources.length === 0 ? (
        t("Henüz bağlı kaynak yok.", "No linked sources yet.")
      ) : (
        <>
          {locale === "en" ? "Watching " : null}
          <strong className="num" data-band-stat="sources">
            {formatCount(radar.sources.length, locale)}
          </strong>
          {t(
            " kaynak izleniyor",
            radar.sources.length === 1 ? " source" : " sources",
          )}
          {healthySourceCount === radar.sources.length
            ? t(", hepsi sağlıklı.", radar.sources.length === 1 ? ", healthy." : ", all healthy.")
            : locale === "en"
              ? `, ${formatCount(healthySourceCount, locale)} healthy.`
              : `, ${formatCount(healthySourceCount, locale)} tanesi sağlıklı.`}
        </>
      )}{" "}
      {radar.unread_alert_count > 0 ? (
        <>
          <strong className="num" data-band-stat="unread">
            {formatCount(radar.unread_alert_count, locale)}
          </strong>
          {t(
            " okunmamış uyarı var.",
            radar.unread_alert_count === 1 ? " unread alert." : " unread alerts.",
          )}
        </>
      ) : (
        t("Okunmamış uyarı yok.", "No unread alerts.")
      )}
    </p>
  );
  const actions = (
    <div className="radar-actions">
      <button
        type="button"
        className="btn primary"
        disabled={batchRunning || busy}
        aria-busy={batchRunning}
        title={t("Şimdi kontrol et", "Check now")}
        onClick={() => invokeCallbackSafely(onTriggerRun(radar.radar_id))}
      >
        <RefreshIcon className={batchRunning ? "spin" : undefined} />
        <span>{batchRunning
            ? t("Kontrol sürüyor…", "Checking…")
            : t("Şimdi kontrol et", "Check now")}</span>
      </button>

      <button
        type="button"
        className="btn quiet"
        disabled={batchRunning || busy}
        title={isActive ? t("Duraklat", "Pause") : t("Devam et", "Resume")}
        onClick={handleTogglePause}
      >
        {isActive ? <PauseIcon /> : <PlayIcon />}
        <span>{isActive ? t("Duraklat", "Pause") : t("Devam et", "Resume")}</span>
      </button>

      <button
        type="button"
        className="btn quiet"
        aria-expanded={isEditing}
        disabled={busy}
        title={t("Düzenle", "Edit")}
        onClick={openEditMode}
      >
        <PencilIcon />
        <span>{t("Düzenle", "Edit")}</span>
      </button>
    </div>
  );

  const lead =
    foundCount > 0
      ? locale === "en"
        ? `${formatCount(foundCount, locale)} updates from ${formatCount(freshCount, locale)} ${freshCount === 1 ? "source" : "sources"}`
        : `${formatCount(freshCount, locale)} kaynaktan ${formatCount(foundCount, locale)} yenilik geldi`
      : null;

  const body = (
    <>
      {normalizedError !== null || normalizedNotice !== null ? (
        <div className="state-banners">
          {normalizedError !== null ? (
            <div
              className="state-banner state-banner--danger"
              role="alert"
              data-banner="radar-error"
            >
              <AlertOctagonIcon />
              <div className="state-banner-body">
                <p>{normalizedError}</p>
              </div>
            </div>
          ) : null}

          {normalizedNotice !== null ? (
            <div
              className="state-banner state-banner--info"
              role="status"
              aria-live="polite"
              data-banner="radar-notice"
            >
              <ClockIcon />
              <div className="state-banner-body">
                <p>{normalizedNotice}</p>
              </div>
              {onDismissNotice !== undefined ? (
                <div className="state-banner-actions">
                  <button
                    type="button"
                    className="btn quiet"
                    onClick={onDismissNotice}
                  >
                    {t("Kapat", "Close")}
                  </button>
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      ) : null}

      {isEditing ? (
        <section
          className="radar-edit-card"
          aria-label={t("Grubu düzenle", "Edit grup")}
          data-radar-editing="true"
        >
          {batchRunning ? (
            <p className="radar-edit-notice" role="status">
              {t(
                "Toplu kontrol sürerken grup ayarları değiştirilemez.",
                "Group settings can't be changed while a check is running.",
              )}
            </p>
          ) : null}

          <form
            className="radar-form"
            onSubmit={(event) => {
              void handleEditSubmit(event);
            }}
            noValidate
          >
            {editError !== null ? (
              <div
                id={editErrorId}
                className="state-banner state-banner--danger"
                role="alert"
                data-error="radar-edit"
              >
                <AlertOctagonIcon />
                <div className="state-banner-body">
                  <p>{editError}</p>
                </div>
              </div>
            ) : null}

            <div className="radar-field">
              <label className="radar-field-label" htmlFor={editNameId}>
                {t("Grup adı", "Group name")}
              </label>
              <input
                id={editNameId}
                name="radar-edit-name"
                type="text"
                className="radar-input"
                required
                maxLength={MAX_RADAR_NAME_LENGTH}
                value={editName}
                onChange={(event) => {
                  setEditName(event.target.value);
                  if (editInvalidField === "name") {
                    setEditInvalidField(null);
                    setEditError(null);
                  }
                }}
                disabled={busy || batchRunning}
                autoComplete="off"
                aria-invalid={editInvalidField === "name" ? true : undefined}
                aria-describedby={
                  editInvalidField === "name" && editError !== null
                    ? editErrorId
                    : undefined
                }
              />
            </div>

            <div className="radar-field">
              <label className="radar-field-label" htmlFor={editDescId}>
                {t(
                  "Kısa açıklama (isteğe bağlı)",
                  "Short description (optional)",
                )}
              </label>
              <textarea
                id={editDescId}
                name="radar-edit-description"
                className="radar-textarea"
                rows={3}
                maxLength={MAX_RADAR_DESCRIPTION_LENGTH}
                value={editDescription}
                onChange={(event) => {
                  setEditDescription(event.target.value);
                  if (editInvalidField === "description") {
                    setEditInvalidField(null);
                    setEditError(null);
                  }
                }}
                disabled={busy || batchRunning}
                aria-invalid={
                  editInvalidField === "description" ? true : undefined
                }
                aria-describedby={
                  editInvalidField === "description" && editError !== null
                    ? editErrorId
                    : undefined
                }
              />
            </div>

            <fieldset className="radar-member-fieldset">
              <legend className="radar-field-label">
                {t("Bağlı kaynaklar", "Linked sources")}
              </legend>
              {memberOptions.length === 0 ? (
                <p className="radar-empty-note">
                  {t("Henüz eklenmiş kaynak yok.", "No sources added yet.")}
                </p>
              ) : (
                <ul className="radar-member-checklist">
                  {memberOptions.map((source) => {
                    const checkboxId = `${editCheckboxPrefix}-${source.source_id}`;
                    const inOtherRadar =
                      source.radar_id !== null &&
                      source.radar_id !== undefined &&
                      source.radar_id !== radar.radar_id;

                    return (
                      <li
                        key={source.source_id}
                        className="radar-member-check-row"
                      >
                        <label
                          className="radar-member-check-label"
                          htmlFor={checkboxId}
                        >
                          <input
                            id={checkboxId}
                            name="radar-edit-source-ids"
                            type="checkbox"
                            value={source.source_id}
                            checked={editSourceIds.has(source.source_id)}
                            disabled={busy || batchRunning}
                            onChange={() => toggleEditSource(source.source_id)}
                          />
                          <span>{source.name}</span>
                        </label>
                        {inOtherRadar ? (
                          <span className="radar-member-hint">
                            {t("Başka grupta", "In another group")}
                          </span>
                        ) : null}
                      </li>
                    );
                  })}
                </ul>
              )}
            </fieldset>

            <div className="radar-form-actions">
              <button
                type="submit"
                className="btn primary"
                disabled={busy || batchRunning}
                aria-busy={localSubmitting}
              >
                {t("Kaydet", "Save")}
              </button>
              <button
                type="button"
                className="btn quiet"
                disabled={busy}
                onClick={() => {
                  setIsEditing(false);
                  setEditError(null);
                  setEditInvalidField(null);
                }}
              >
                {t("Vazgeç", "Cancel")}
              </button>
            </div>
          </form>
        </section>
      ) : null}

      <section className="radar-section" aria-labelledby={membersHeadingId}>
        <h2 id={membersHeadingId} className="radar-section-title">
          {t("Bağlı Kaynaklar", "Linked sources")}
        </h2>

        {radar.sources.length === 0 ? (
          <p className="radar-empty-note" data-empty="radar-members">
            {t(
              "Bu gruba henüz kaynak bağlanmadı. Düzenle seçeneğiyle mevcut kaynakları ekleyebilirsiniz.",
              "No sources are linked to this group yet. Use Edit to add existing sources.",
            )}
          </p>
        ) : (
          <ul className="radar-members-list">
            {radar.sources.map((source) => {
              const graduationLabel = getGraduationBadgeLabelTr(source, locale);
              const finding = describeFinding(findings[source.source_id], locale);
              const scheduleLabel = source.schedule_enabled
                ? t(
                    `Her ${formatScheduleInterval(source.schedule_interval_s, locale)}`,
                    `Every ${formatScheduleInterval(source.schedule_interval_s, locale)}`,
                  )
                : t("Otomatik kontrol kapalı", "Automatic checks off");

              return (
                <li
                  key={source.source_id}
                  className="radar-member-item"
                  data-map-key={source.source_id}
                >
                  <button
                    type="button"
                    className="radar-member-card"
                    onClick={() => onSelectSource(source.source_id)}
                  >
                    <span className="radar-member-name">
                      {source.name}
                      {finding !== null ? (
                        <span className="radar-member-news num">{finding}</span>
                      ) : null}
                    </span>

                    <span className="radar-member-meta">
                      {renderMemberHealth(source, locale)}

                      {graduationLabel !== null ? (
                        <>
                          <span className="sep" aria-hidden="true">
                            ·
                          </span>
                          <span className="st grad num">
                            <ShieldCheckIcon />
                            <span>{graduationLabel}</span>
                          </span>
                        </>
                      ) : null}

                      <span className="sep" aria-hidden="true">
                        ·
                      </span>
                      <span className="num">{scheduleLabel}</span>

                      <span className="sep" aria-hidden="true">
                        ·
                      </span>
                      <span className="num">
                        {t(
                          `${formatCount(source.active_record_count, locale)} kayıt`,
                          `${formatCount(source.active_record_count, locale)} ${source.active_record_count === 1 ? "record" : "records"}`,
                        )}
                      </span>
                    </span>
                  </button>
                </li>
              );
            })}
          </ul>
        )}
      </section>

      <section className="radar-section" aria-labelledby={briefsHeadingId}>
        <h2 id={briefsHeadingId} className="radar-section-title">
          {t("Grup Özetleri", "Group summaries")}
        </h2>

        {radar.recent_briefs.length === 0 ? (
          <p className="radar-empty-note" data-empty="radar-briefs">
            {t(
              "Bu grup için henüz değişiklik özeti yok. Bağlı kaynaklarda değişiklik olmadıkça dil modeli çağrılmaz ($0).",
              "No change summaries for this group yet. The AI model isn't called unless a linked source changes ($0).",
            )}
          </p>
        ) : (
          <div className="radar-briefs-list">
            {radar.recent_briefs.map((brief) => (
              <BriefCard
                key={brief.brief_id}
                brief={brief}
                heading={t("Grup Özeti", "Group summary")}
                sourceNamesById={sourceNamesById}
                feedbackByKey={feedbackByKey}
                feedbackBusy={feedbackBusy}
                onSubmitFeedback={onSubmitFeedback}
                onDeleteFeedback={onDeleteFeedback}
                onSelectSource={onSelectSource}
                now={now}
              />
            ))}
          </div>
        )}
      </section>

      {/* Deleting is rare and final, so it stands apart from the everyday buttons. */}
      <section className="radar-section radar-danger">
        <button
          type="button"
          className="btn quiet radar-btn-danger"
          aria-expanded={confirmDelete}
          disabled={batchRunning || busy}
          onClick={() => {
            setIsEditing(false);
            setConfirmDelete((prev) => !prev);
          }}
        >
          {t("Sil", "Delete")}
        </button>

        {confirmDelete ? (
          <div
            className="radar-confirm-delete"
            role="region"
            aria-label={t("Grup silme onayı", "Confirm group deletion")}
            data-confirm-delete="true"
          >
            <div className="radar-confirm-body">
              <AlertTriangleIcon />
              <p className="radar-confirm-copy">
                {t(
                  "Bu grup ve gruba bağlı özetler ile uyarılar silinir. Bağlı kaynaklar ve kayıtlar korunur, yalnızca bağımsız kaynak hâline gelir.",
                  "This deletes the group along with its summaries and alerts. Linked sources and their records are kept; they simply stop belonging to a group.",
                )}
              </p>
            </div>

            {batchRunning ? (
              <p className="radar-edit-notice" role="status">
                {t(
                  "Toplu kontrol sürerken grup silinemez.",
                  "The group can't be deleted while a check is running.",
                )}
              </p>
            ) : null}

            <div className="radar-form-actions">
              <button
                type="button"
                className="btn quiet radar-btn-danger"
                disabled={busy || batchRunning}
                aria-busy={localSubmitting}
                onClick={() => {
                  void handleConfirmDelete();
                }}
              >
                {t("Grubu sil", "Delete group")}
              </button>
              <button
                type="button"
                className="btn quiet"
                disabled={busy}
                onClick={() => setConfirmDelete(false)}
              >
                {t("Vazgeç", "Cancel")}
              </button>
            </div>
          </div>
        ) : null}
      </section>
    </>
  );

  return (
    <div
      className="radar-workspace"
      data-radar-mode="detail"
      data-radar-id={radar.radar_id}
      data-radar-status={isActive ? "active" : "paused"}
    >
      {radar.sources.length > 0 ? (
        <GroupMap
          nodes={nodes}
          isRunning={batchRunning}
          onSelectSource={onSelectSource}
        >
          <header className="page-head pane-head">
            {titleRow}
            {description}
            {lead !== null ? <p className="pane-lead">{lead}</p> : null}
            {signal}
            {actions}
          </header>
          {body}
        </GroupMap>
      ) : (
        <>
          <header className="page-head page-head--band radar-head">
            <div className="grow">
              {titleRow}
              {description}
              {signal}
              {actions}
            </div>

            <RadarScope
              className="page-head-scope"
              blips={radar.sources.map((item) => ({ key: item.source_id }))}
              echoes={Array.from(
                { length: Math.min(MAX_SCOPE_MARKS, radar.unread_alert_count) },
                (_, i) => ({
                  key: `${radar.radar_id}:alert:${i}`,
                }),
              )}
            />
          </header>
          {body}
        </>
      )}
    </div>
  );
}

export function RadarWorkspace(props: RadarWorkspaceProps) {
  if (props.mode === "create") {
    return <RadarCreateView {...props} />;
  }
  return <RadarDetailView key={props.radar.radar_id} {...props} />;
}
