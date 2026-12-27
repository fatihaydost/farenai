import { useCallback, useEffect, useId, useRef, useState } from "react";

import {
  approveAction,
  fetchActions,
  rejectAction,
  type PendingActionDTO,
  type PendingActionStatus,
} from "../api/actionsClient";
import { ApiError } from "../api/sourcesClient";
import { useLocale, type Locale } from "../i18n";
import { formatCount, formatTimestampTr } from "../lib/format";
import { formatActionErrorMessage } from "../lib/recordView";
import {
  AlertOctagonIcon,
  AlertTriangleIcon,
  CheckCircleIcon,
  ClockIcon,
  PlayIcon,
  RefreshIcon,
  XIcon,
} from "./Icons";

type ActionFilterMode = "pending" | "all" | "executed" | "rejected";

export interface ActionsPanelProps {
  readonly refreshSignal?: number;
  readonly onPendingCountChange?: (count: number) => void;
  readonly onClose?: () => void;
  readonly now?: Date;
}

function canonicalizeJsonValue(value: unknown): unknown {
  if (Array.isArray(value)) {
    return value.map((item) => canonicalizeJsonValue(item));
  }
  if (typeof value === "object" && value !== null) {
    const sorted: Record<string, unknown> = {};
    for (const key of Object.keys(value as Record<string, unknown>).sort()) {
      sorted[key] = canonicalizeJsonValue(
        (value as Record<string, unknown>)[key],
      );
    }
    return sorted;
  }
  return value;
}

function canonicalJsonKey(raw: string): string {
  try {
    return JSON.stringify(canonicalizeJsonValue(JSON.parse(raw)));
  } catch {
    return raw.trim();
  }
}

function prettyJsonObject(raw: string): string {
  try {
    const parsed: unknown = JSON.parse(raw);
    if (typeof parsed === "object" && parsed !== null && !Array.isArray(parsed)) {
      return JSON.stringify(parsed, null, 2);
    }
  } catch {
    // Keep raw string when malformed.
  }
  return raw;
}

function getActionStatusLabel(
  status: PendingActionStatus,
  locale: Locale,
): string {
  switch (status) {
    case "pending":
      return locale === "en" ? "Pending approval" : "Onay bekliyor";
    case "executing":
      return locale === "en" ? "Executing" : "Çalıştırılıyor";
    case "executed":
      return locale === "en" ? "Executed" : "Çalıştırıldı";
    case "failed":
      return locale === "en" ? "Failed" : "Başarısız";
    case "rejected":
      return locale === "en" ? "Rejected" : "Reddedildi";
    case "expired":
      return locale === "en" ? "Expired" : "Süresi doldu";
  }
}

function getActionStatusClass(status: PendingActionStatus): string {
  switch (status) {
    case "pending":
      return "mcp-status-chip mcp-status-chip--warn";
    case "executing":
      return "mcp-status-chip";
    case "executed":
      return "mcp-status-chip mcp-status-chip--ok";
    case "failed":
      return "mcp-status-chip mcp-status-chip--danger";
    case "rejected":
    case "expired":
      return "mcp-status-chip";
  }
}

/** One field per value of a flat argument object; anything deeper is left to the JSON view. */
function ArgumentFields({
  draft,
  disabled,
  onChange,
}: {
  readonly draft: string;
  readonly disabled: boolean;
  readonly onChange: (next: string) => void;
}) {
  let values: Record<string, unknown>;
  try {
    const parsed: unknown = JSON.parse(draft);
    if (typeof parsed !== "object" || parsed === null || Array.isArray(parsed)) {
      return null;
    }
    values = parsed as Record<string, unknown>;
  } catch {
    return null;
  }
  return Object.entries(values)
    .filter(([, value]) => typeof value === "string")
    .map(([name, value]) => (
      <label key={name} className="xray-field">
        <span className="xray-label">{name}</span>
        <input
          type="text"
          className="xray-input"
          value={value as string}
          disabled={disabled}
          onChange={(event) =>
            onChange(JSON.stringify({ ...values, [name]: event.target.value }, null, 2))
          }
        />
      </label>
    ));
}

export function ActionsPanel({
  refreshSignal = 0,
  onPendingCountChange,
  onClose,
  now,
}: ActionsPanelProps) {
  const { locale, tx } = useLocale();
  const localeRef = useRef<Locale>(locale);
  localeRef.current = locale;
  const headingId = useId();

  // Deterministic initial default filter: user controls switching, never auto-jumps (m2).
  const [filterMode, setFilterMode] = useState<ActionFilterMode>("pending");
  const filterModeRef = useRef<ActionFilterMode>(filterMode);
  filterModeRef.current = filterMode;
  const [actions, setActions] = useState<readonly PendingActionDTO[]>([]);
  const [pendingCount, setPendingCount] = useState<number>(0);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Per-action editable arguments and decision notes
  const [argsDraftById, setArgsDraftById] = useState<Record<string, string>>({});
  const [noteDraftById, setNoteDraftById] = useState<Record<string, string>>({});
  const [busyActionId, setBusyActionId] = useState<string | null>(null);

  const onPendingCountChangeRef = useRef(onPendingCountChange);
  onPendingCountChangeRef.current = onPendingCountChange;

  /** `null` until a request is opened or closed by hand. */
  const [openId, setOpenId] = useState<string | null>(null);

  const loadActions = useCallback(
    (mode: ActionFilterMode, signal?: AbortSignal): void => {
      setLoading(true);
      setError(null);
      const statusParam: PendingActionStatus | undefined =
        mode === "all" ? undefined : mode;
      void fetchActions({ status: statusParam, limit: 50 }, signal)
        .then((res) => {
          if (signal?.aborted) {
            return;
          }
          setActions(res.items);
          setPendingCount(res.pending_count);
          onPendingCountChangeRef.current?.(res.pending_count);
          setArgsDraftById((prev) => {
            const next = { ...prev };
            for (const item of res.items) {
              if (item.status === "pending" && next[item.action_id] === undefined) {
                next[item.action_id] = prettyJsonObject(item.proposed_args_json);
              }
            }
            return next;
          });
          setLoading(false);
        })
        .catch((err: unknown) => {
          if (signal?.aborted) {
            return;
          }
          const status = err instanceof ApiError ? err.status : null;
          const detail = err instanceof ApiError ? err.detail : null;
          setError(
            formatActionErrorMessage(status, detail, localeRef.current),
          );
          setLoading(false);
        });
    },
    [],
  );

  useEffect(() => {
    const controller = new AbortController();
    loadActions(filterMode, controller.signal);
    return () => controller.abort();
  }, [filterMode, refreshSignal, loadActions]);

  // Clear transient notices on live locale switch
  useEffect(() => {
    setNotice(null);
  }, [locale]);

  const handleApprove = (action: PendingActionDTO): void => {
    const rawDraft =
      argsDraftById[action.action_id] ??
      prettyJsonObject(action.proposed_args_json);
    let parsedArgs: Record<string, unknown>;
    try {
      const parsed: unknown = JSON.parse(rawDraft.trim() || "{}");
      if (
        typeof parsed !== "object" ||
        parsed === null ||
        Array.isArray(parsed)
      ) {
        setError(
          tx(
            "Argümanlar geçerli bir JSON nesnesi ({...}) olmalıdır.",
            "Arguments must be a valid JSON object ({...}).",
          ),
        );
        return;
      }
      parsedArgs = parsed as Record<string, unknown>;
    } catch {
      setError(
        tx(
          "Argümanlar geçerli JSON biçiminde değil; söz dizimini kontrol edin.",
          "Arguments are not valid JSON; check the syntax and try again.",
        ),
      );
      return;
    }

    const rawNote = (noteDraftById[action.action_id] ?? "").trim();
    setBusyActionId(action.action_id);
    setError(null);
    setNotice(null);

    void approveAction(action.action_id, {
      arguments: parsedArgs,
      decision_note: rawNote.length > 0 ? rawNote : null,
    })
      .then((settled) => {
        setBusyActionId(null);
        if (settled.status === "executed") {
          setNotice(
            tx(
              `"${settled.title}" onaylandı ve çalıştırıldı.`,
              `Approved and executed "${settled.title}".`,
            ),
          );
        } else {
          setNotice(
            tx(
              `"${settled.title}" çalıştırıldı ancak uzak sunucu hata döndürdü.`,
              `"${settled.title}" ran, but the remote server reported an error.`,
            ),
          );
        }
        loadActions(filterModeRef.current);
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const detail = err instanceof ApiError ? err.detail : null;
        setBusyActionId(null);
        // Reloading clears the previous message, so this one is set after it.
        loadActions(filterModeRef.current);
        setError(formatActionErrorMessage(status, detail, localeRef.current));
      });
  };

  const handleReject = (action: PendingActionDTO): void => {
    const rawNote = (noteDraftById[action.action_id] ?? "").trim();
    setBusyActionId(action.action_id);
    setError(null);
    setNotice(null);

    void rejectAction(action.action_id, {
      decision_note: rawNote.length > 0 ? rawNote : null,
    })
      .then((rejected) => {
        setBusyActionId(null);
        setNotice(
          tx(
            `"${rejected.title}" reddedildi; hiçbir dış araç çalıştırılmadı.`,
            `Rejected "${rejected.title}"; no external tool was executed.`,
          ),
        );
        loadActions(filterModeRef.current);
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const detail = err instanceof ApiError ? err.detail : null;
        setBusyActionId(null);
        // Reloading clears the previous message, so this one is set after it.
        loadActions(filterModeRef.current);
        setError(formatActionErrorMessage(status, detail, localeRef.current));
      });
  };

  const filters: readonly {
    readonly key: ActionFilterMode;
    readonly label: string;
  }[] = [
    {
      key: "pending",
      label:
        pendingCount > 0
          ? `${tx("Onay bekleyen", "Pending")} (${formatCount(pendingCount, locale)})`
          : tx("Onay bekleyen", "Pending"),
    },
    { key: "all", label: tx("Tümü", "All") },
    { key: "executed", label: tx("Çalıştırılan", "Executed") },
    { key: "rejected", label: tx("Reddedilen", "Rejected") },
  ];

  return (
    <section
      className="actions-view"
      aria-labelledby={headingId}
      data-actions-panel="true"
    >
      <div className="page-head">
        <div>
          <h1 id={headingId}>{tx("Onaylar", "Approvals")}</h1>
          <p className="page-sub">
            {tx(
              "Siz onaylamadan hiçbiri çalışmaz.",
              "Nothing runs until you approve it.",
            )}
          </p>
        </div>

        <div className="actions-head-controls">
          <button
            type="button"
            className="icon-button"
            aria-label={tx("Yenile", "Refresh")}
            title={tx("Yenile", "Refresh")}
            disabled={loading}
            onClick={() => loadActions(filterMode)}
          >
            <RefreshIcon />
          </button>
          {onClose !== undefined ? (
            <button type="button" className="btn" onClick={onClose}>
              <span>{tx("Geri dön", "Back")}</span>
            </button>
          ) : null}
        </div>
      </div>

      <div className="actions-filter-bar" role="group" aria-label={tx("Durum filtresi", "Status filter")}>
        {filters.map((item) => {
          const active = filterMode === item.key;
          return (
            <button
              key={item.key}
              type="button"
              className={active ? "seg-btn is-active" : "seg-btn"}
              aria-pressed={active}
              data-actions-filter={item.key}
              onClick={() => {
                setFilterMode(item.key);
                setError(null);
              }}
            >
              {item.label}
            </button>
          );
        })}
      </div>

      {error ? (
        <div className="state-banner state-banner--danger" role="alert">
          <AlertOctagonIcon />
          <p className="state-banner-text">{error}</p>
        </div>
      ) : null}

      {notice ? (
        <div className="state-banner state-banner--ok" role="status">
          <CheckCircleIcon />
          <p className="state-banner-text">{notice}</p>
        </div>
      ) : null}

      {loading && actions.length === 0 ? (
        <p className="xray-muted">
          {tx("Yükleniyor…", "Loading…")}
        </p>
      ) : actions.length === 0 ? (
        <div className="empty-state" data-actions-empty="true">
          <p className="empty-state-body">
            {filterMode === "pending"
              ? tx(
                  "Onayınızı bekleyen bir şey yok. Dış araç kullanmak isterseniz Ayarlar > Araç bağlantıları bölümünden ekleyebilirsiniz.",
                  "Nothing is waiting for your approval. To use outside tools, add one in Settings > Tool connections.",
                )
              : tx(
                  "Bu filtrede kayıt yok.",
                  "No actions match this filter.",
                )}
          </p>
        </div>
      ) : (
        <div className="actions-list" data-actions-list="true">
          {actions.map((action) => {
            const isBusy = busyActionId === action.action_id;
            // A single request has nothing to be picked from, so it is open from the start.
            const isOpen = openId === null ? actions.length === 1 : openId === action.action_id;
            const argsId = `action-args-${action.action_id}`;
            const noteId = `action-note-${action.action_id}`;
            const argsDraft =
              argsDraftById[action.action_id] ??
              prettyJsonObject(action.proposed_args_json);
            const noteDraft = noteDraftById[action.action_id] ?? "";
            const wasEdited =
              typeof action.executed_args_json === "string" &&
              canonicalJsonKey(action.executed_args_json) !==
                canonicalJsonKey(action.proposed_args_json ?? "{}");

            return (
              <article
                key={action.action_id}
                className="list-item action-card"
                data-action-id={action.action_id}
                data-action-status={action.status}
                data-open={isOpen ? "true" : undefined}
              >
                <div className="action-card-head">
                  <div className="action-card-title-group">
                    <h2 className="action-card-title">
                      <button
                        type="button"
                        className="row-opener"
                        aria-expanded={isOpen}
                        onClick={() => setOpenId(isOpen ? "" : action.action_id)}
                      >
                        {action.title}
                      </button>
                    </h2>
                    <div className="action-card-meta">
                      <code className="action-tool-badge">
                        {action.server_name_snapshot} · {action.tool_name}
                      </code>
                      <span className="xray-muted action-card-time num">
                        <ClockIcon />
                        <span>
                          {formatTimestampTr(action.created_at, now, locale)}
                        </span>
                      </span>
                      {isOpen && action.status === "pending" ? (
                        <span className="xray-muted num">
                          {tx("Son onay:", "Expires:")}{" "}
                          {formatTimestampTr(action.expires_at, now, locale)}
                        </span>
                      ) : null}
                    </div>
                  </div>
                  {filterMode === "all" ? (
                    <span className={getActionStatusClass(action.status)}>
                      {getActionStatusLabel(action.status, locale)}
                    </span>
                  ) : null}
                </div>

                {action.rationale ? (
                  <p className="action-card-rationale">{action.rationale}</p>
                ) : null}

                {isOpen && action.status === "pending" ? (
                  <div className="action-pending-editor">
                    <ArgumentFields
                      draft={argsDraft}
                      disabled={isBusy}
                      onChange={(next) =>
                        setArgsDraftById((prev) => ({ ...prev, [action.action_id]: next }))
                      }
                    />
                    <details className="quiet-details">
                      <summary>{tx("JSON olarak düzenle", "Edit as JSON")}</summary>
                      <label className="sr-only" htmlFor={argsId}>
                        {tx(
                          "Araç argümanları (düzenlenebilir JSON)",
                          "Tool arguments (editable JSON)",
                        )}
                      </label>
                      <textarea
                        id={argsId}
                        className="mcp-args-textarea"
                        rows={4}
                        spellCheck={false}
                        value={argsDraft}
                        disabled={isBusy}
                        onChange={(e) =>
                          setArgsDraftById((prev) => ({
                            ...prev,
                            [action.action_id]: e.target.value,
                          }))
                        }
                      />
                    </details>

                    <div className="xray-field">
                      <label className="xray-label" htmlFor={noteId}>
                        {tx("Karar notu (isteğe bağlı)", "Decision note (optional)")}
                      </label>
                      <input
                        id={noteId}
                        type="text"
                        className="xray-input"
                        maxLength={500}
                        value={noteDraft}
                        disabled={isBusy}
                        placeholder={tx(
                          "İsteğe bağlı kısa not ekleyin",
                          "Optional short note",
                        )}
                        onChange={(e) =>
                          setNoteDraftById((prev) => ({
                            ...prev,
                            [action.action_id]: e.target.value,
                          }))
                        }
                      />
                    </div>

                    <div className="action-card-buttons">
                      <button
                        type="button"
                        className="btn primary"
                        disabled={isBusy}
                        data-approve-action={action.action_id}
                        onClick={() => handleApprove(action)}
                      >
                        <PlayIcon />
                        <span>
                          {isBusy
                            ? tx("Çalıştırılıyor…", "Running…")
                            : tx("Onayla ve çalıştır", "Approve & run")}
                        </span>
                      </button>

                      <button
                        type="button"
                        className="btn"
                        disabled={isBusy}
                        data-reject-action={action.action_id}
                        onClick={() => handleReject(action)}
                      >
                        <XIcon />
                        <span>{tx("Reddet", "Reject")}</span>
                      </button>
                    </div>
                  </div>
                ) : null}

                {isOpen && (action.status === "executed" || action.status === "failed") ? (
                  <div className="action-result-block">
                    {action.executed_at ? (
                      <p className="xray-muted num">
                        {tx("Çalıştırılma zamanı:", "Executed at:")}{" "}
                        {formatTimestampTr(action.executed_at, now, locale)}
                      </p>
                    ) : null}
                    {action.executed_args_json ? (
                      <div className="action-args-summary">
                        <span className="xray-label">
                          {wasEdited
                            ? tx(
                                "Çalıştırılan argümanlar (düzenlendi)",
                                "Executed arguments (edited)",
                              )
                            : tx("Çalıştırılan argümanlar", "Executed arguments")}
                        </span>
                        <pre className="mcp-result-pre">
                          {prettyJsonObject(action.executed_args_json)}
                        </pre>
                      </div>
                    ) : null}
                    {wasEdited ? (
                      <div className="action-args-summary">
                        <span className="xray-label">
                          {tx("İlk önerilen argümanlar", "Originally proposed arguments")}
                        </span>
                        <pre className="mcp-result-pre">
                          {prettyJsonObject(action.proposed_args_json)}
                        </pre>
                      </div>
                    ) : null}
                    {action.result_preview ? (
                      <div className="action-args-summary">
                        <span className="xray-label">
                          {tx("Sonuç önizlemesi", "Result preview")}
                        </span>
                        <pre className="mcp-result-pre">
                          {action.result_preview}
                        </pre>
                      </div>
                    ) : null}
                    {action.error_message ? (
                      <div className="state-banner state-banner--warn">
                        <AlertTriangleIcon />
                        <pre className="mcp-result-pre">
                          {action.error_message}
                        </pre>
                      </div>
                    ) : null}
                    {action.decision_note ? (
                      <p className="xray-muted">
                        {tx("Not:", "Note:")} {action.decision_note}
                      </p>
                    ) : null}
                  </div>
                ) : null}

                {isOpen && (action.status === "rejected" || action.status === "expired") ? (
                  <div className="action-result-block">
                    {action.decided_at ? (
                      <p className="xray-muted num">
                        {action.status === "rejected"
                          ? tx("Reddedilme zamanı:", "Rejected at:")
                          : tx("Süre dolumu:", "Expired at:")}{" "}
                        {formatTimestampTr(action.decided_at, now, locale)}
                      </p>
                    ) : null}
                    {action.decision_note ? (
                      <p className="xray-muted">
                        {tx("Not:", "Note:")} {action.decision_note}
                      </p>
                    ) : null}
                  </div>
                ) : null}
              </article>
            );
          })}
        </div>
      )}
    </section>
  );
}
