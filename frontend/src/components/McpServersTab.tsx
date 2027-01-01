import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type FormEvent,
} from "react";

import {
  createMcpServer,
  deleteMcpServer,
  discoverMcpServerTools,
  fetchMcpServers,
  fetchMcpToolCalls,
  testMcpTool,
  updateMcpServer,
  type McpServerDTO,
  type McpToolCallDTO,
  type McpToolPolicy,
} from "../api/mcpClient";
import type { SecretMetadataDTO } from "../api/settingsClient";
import { ApiError } from "../api/sourcesClient";
import { useLocale, type Locale } from "../i18n";
import { formatCount, formatTimestampTr } from "../lib/format";
import { formatMcpErrorMessage } from "../lib/recordView";
import {
  AlertOctagonIcon,
  AlertTriangleIcon,
  CheckCircleIcon,
  PlayIcon,
  PlusIcon,
  RefreshIcon,
} from "./Icons";
import { Reveal } from "./Reveal";

export interface McpServersTabProps {
  readonly secrets: readonly SecretMetadataDTO[];
  readonly onSecretsMutated?: () => void;
  readonly now?: Date;
}

function getPolicyLabel(policy: McpToolPolicy, locale: Locale): string {
  switch (policy) {
    case "disabled":
      return locale === "en" ? "Disabled" : "Kapalı";
    case "read_only":
      return locale === "en" ? "Read-only" : "Salt-okuma";
    case "require_approval":
      return locale === "en" ? "Requires approval" : "Onay gerektirir";
  }
}

function getCallStatusLabel(
  status: McpToolCallDTO["status"],
  locale: Locale,
): string {
  switch (status) {
    case "ok":
      return locale === "en" ? "OK" : "Başarılı";
    case "error":
      return locale === "en" ? "Error" : "Hata";
    case "timeout":
      return locale === "en" ? "Timed out" : "Zaman aşımı";
    case "blocked":
      return locale === "en" ? "Blocked" : "Engellendi";
  }
}

function getCallStatusToneClass(status: McpToolCallDTO["status"]): string {
  switch (status) {
    case "ok":
      return "mcp-status-chip mcp-status-chip--ok";
    case "error":
    case "blocked":
      return "mcp-status-chip mcp-status-chip--danger";
    case "timeout":
      return "mcp-status-chip mcp-status-chip--warn";
  }
}

function defaultPrefixForSecret(
  secretName: string,
  secrets: readonly SecretMetadataDTO[],
): string {
  if (!secretName) {
    return "";
  }
  const found = secrets.find((sec) => sec.name === secretName);
  if (found?.kind === "mcp_token") {
    return "Bearer";
  }
  return "";
}

export function McpServersTab({
  secrets,
  onSecretsMutated,
  now,
}: McpServersTabProps) {
  const { locale, tx } = useLocale();
  const localeRef = useRef<Locale>(locale);
  localeRef.current = locale;

  const addNameId = useId();
  const addUrlId = useId();
  const addSecretId = useId();
  const addHeaderId = useId();
  const addPrefixId = useId();
  const addTimeoutId = useId();
  const addEnabledId = useId();
  const errorId = useId();

  const mcpSecrets = secrets.filter(
    (sec) => sec.kind === "header" || sec.kind === "mcp_token",
  );

  const [servers, setServers] = useState<readonly McpServerDTO[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [invalidMcpField, setInvalidMcpField] = useState<
    "create-timeout" | "edit-timeout" | "create-url" | "edit-url" | null
  >(null);
  const [notice, setNotice] = useState<string | null>(null);

  // Add server form state
  const [newName, setNewName] = useState("");
  const [newUrl, setNewUrl] = useState("");
  const [newSecretName, setNewSecretName] = useState("");
  const [newHeaderName, setNewHeaderName] = useState("Authorization");
  const [newPrefix, setNewPrefix] = useState("");
  const [newTimeout, setNewTimeout] = useState("15");
  const [newEnabled, setNewEnabled] = useState(true);
  const [creating, setCreating] = useState(false);

  // Edit server inline state
  const [editingId, setEditingId] = useState<string | null>(null);
  const [editName, setEditName] = useState("");
  const [editUrl, setEditUrl] = useState("");
  const [editSecretName, setEditSecretName] = useState("");
  const [editHeaderName, setEditHeaderName] = useState("Authorization");
  const [editPrefix, setEditPrefix] = useState("");
  const [editTimeout, setEditTimeout] = useState("15");
  const [editEnabled, setEditEnabled] = useState(true);
  const [savingEdit, setSavingEdit] = useState(false);

  // Delete confirm & discover/policy/test per-server state
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  const [deletingId, setDeletingId] = useState<string | null>(null);
  const [discoveringId, setDiscoveringId] = useState<string | null>(null);
  const [policyDrafts, setPolicyDrafts] = useState<
    Record<string, Record<string, McpToolPolicy>>
  >({});
  const [savingPoliciesId, setSavingPoliciesId] = useState<string | null>(null);

  // Inline read-only tool test state keyed by `${serverId}:${toolName}`
  const [argsDrafts, setArgsDrafts] = useState<Record<string, string>>({});
  const [argsErrors, setArgsErrors] = useState<Record<string, string | null>>(
    {},
  );
  const [testingKey, setTestingKey] = useState<string | null>(null);
  const [lastResults, setLastResults] = useState<
    Record<string, McpToolCallDTO>
  >({});

  // Recent tool calls per server
  const [callsByServer, setCallsByServer] = useState<
    Record<string, readonly McpToolCallDTO[]>
  >({});
  const [expandedCalls, setExpandedCalls] = useState<Record<string, boolean>>(
    {},
  );
  const [loadingCallsId, setLoadingCallsId] = useState<string | null>(null);

  const syncPolicyDraftsFromServers = useCallback(
    (items: readonly McpServerDTO[]) => {
      setPolicyDrafts((prev) => {
        const next: Record<string, Record<string, McpToolPolicy>> = {};
        for (const srv of items) {
          const savedPolicies = srv.tool_policies ?? {};
          const merged: Record<string, McpToolPolicy> = {};
          for (const tool of srv.discovered_tools ?? []) {
            const existing = prev[srv.server_id]?.[tool.name];
            merged[tool.name] =
              existing ?? savedPolicies[tool.name] ?? "disabled";
          }
          next[srv.server_id] = merged;
        }
        return next;
      });
    },
    [],
  );

  const loadServers = useCallback(
    (signal?: AbortSignal) => {
      setLoading(true);
      fetchMcpServers(signal)
        .then((res) => {
          setServers(res.items);
          syncPolicyDraftsFromServers(res.items);
          setLoading(false);
        })
        .catch((err: unknown) => {
          if (err instanceof DOMException && err.name === "AbortError") {
            return;
          }
          const status = err instanceof ApiError ? err.status : null;
          const detail = err instanceof ApiError ? err.detail : null;
          setError(formatMcpErrorMessage(status, detail, localeRef.current));
          setLoading(false);
        });
    },
    [syncPolicyDraftsFromServers],
  );

  useEffect(() => {
    const controller = new AbortController();
    loadServers(controller.signal);
    return () => controller.abort();
  }, [loadServers]);

  const loadCallsForServer = useCallback((serverId: string) => {
    setLoadingCallsId(serverId);
    fetchMcpToolCalls(serverId, 25)
      .then((res) => {
        setCallsByServer((prev) => ({ ...prev, [serverId]: res.items }));
        setLoadingCallsId(null);
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const detail = err instanceof ApiError ? err.detail : null;
        setError(formatMcpErrorMessage(status, detail, localeRef.current));
        setLoadingCallsId(null);
      });
  }, []);

  const handleCreateServer = (event: FormEvent<HTMLFormElement>): void => {
    event.preventDefault();
    const parsedTimeout = Number.parseFloat(newTimeout);
    if (!Number.isFinite(parsedTimeout) || parsedTimeout < 1 || parsedTimeout > 60) {
      setInvalidMcpField("create-timeout");
      setError(
        tx(
          "Zaman aşımı 1 ile 60 saniye arasında olmalıdır.",
          "Timeout must be between 1 and 60 seconds.",
        ),
      );
      return;
    }

    setCreating(true);
    setInvalidMcpField(null);
    setError(null);
    setNotice(null);

    const hasSecret = newSecretName.trim().length > 0;
    createMcpServer({
      name: newName.trim(),
      endpoint_url: newUrl.trim(),
      transport: "streamable_http",
      auth_secret_name: hasSecret ? newSecretName.trim() : null,
      auth_header_name: newHeaderName.trim() || "Authorization",
      auth_prefix: hasSecret ? newPrefix.trim() : "",
      enabled: newEnabled,
      timeout_s: parsedTimeout,
    })
      .then((created) => {
        setServers((prev) => [...prev, created].sort((a, b) => a.name.localeCompare(b.name)));
        setPolicyDrafts((prev) => ({ ...prev, [created.server_id]: {} }));
        setNewName("");
        setNewUrl("");
        setNewSecretName("");
        setNewHeaderName("Authorization");
        setNewPrefix("");
        setNewTimeout("15");
        setNewEnabled(true);
        setNotice(
          tx(
            `"${created.name}" MCP sunucusu eklendi.`,
            `MCP server "${created.name}" was added.`,
          ),
        );
        setCreating(false);
        onSecretsMutated?.();
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const detail = err instanceof ApiError ? err.detail : null;
        setInvalidMcpField("create-url");
        setError(formatMcpErrorMessage(status, detail, localeRef.current));
        setCreating(false);
      });
  };

  const handleStartEdit = (srv: McpServerDTO): void => {
    setEditingId(srv.server_id);
    setConfirmDeleteId(null);
    setEditName(srv.name);
    setEditUrl(srv.endpoint_url);
    setEditSecretName(srv.auth_secret_name ?? "");
    setEditHeaderName(srv.auth_header_name ?? "Authorization");
    setEditPrefix(srv.auth_prefix ?? "");
    setEditTimeout(String(srv.timeout_s));
    setEditEnabled(srv.enabled ?? true);
    setInvalidMcpField(null);
    setError(null);
    setNotice(null);
  };

  const handleSaveEdit = (serverId: string): void => {
    const parsedTimeout = Number.parseFloat(editTimeout);
    if (!Number.isFinite(parsedTimeout) || parsedTimeout < 1 || parsedTimeout > 60) {
      setInvalidMcpField("edit-timeout");
      setError(
        tx(
          "Zaman aşımı 1 ile 60 saniye arasında olmalıdır.",
          "Timeout must be between 1 and 60 seconds.",
        ),
      );
      return;
    }

    setSavingEdit(true);
    setInvalidMcpField(null);
    setError(null);
    setNotice(null);

    const hasSecret = editSecretName.trim().length > 0;
    updateMcpServer(serverId, {
      name: editName.trim(),
      endpoint_url: editUrl.trim(),
      auth_secret_name: hasSecret ? editSecretName.trim() : null,
      auth_header_name: editHeaderName.trim() || "Authorization",
      auth_prefix: hasSecret ? editPrefix.trim() : "",
      enabled: editEnabled,
      timeout_s: parsedTimeout,
    })
      .then((updated) => {
        setServers((prev) =>
          prev
            .map((item) => (item.server_id === updated.server_id ? updated : item))
            .sort((a, b) => a.name.localeCompare(b.name)),
        );
        setPolicyDrafts((prev) => ({
          ...prev,
          [updated.server_id]: { ...(updated.tool_policies ?? {}) },
        }));
        setEditingId(null);
        setSavingEdit(false);
        setNotice(
          tx(
            `"${updated.name}" güncellendi.`,
            `"${updated.name}" was updated.`,
          ),
        );
        onSecretsMutated?.();
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const detail = err instanceof ApiError ? err.detail : null;
        setInvalidMcpField("edit-url");
        setError(formatMcpErrorMessage(status, detail, localeRef.current));
        setSavingEdit(false);
      });
  };

  const handleDeleteServer = (serverId: string): void => {
    setDeletingId(serverId);
    setError(null);
    setNotice(null);
    deleteMcpServer(serverId)
      .then(() => {
        setServers((prev) => prev.filter((item) => item.server_id !== serverId));
        setConfirmDeleteId(null);
        setDeletingId(null);
        setNotice(
          tx("MCP sunucusu silindi.", "MCP server was deleted."),
        );
        onSecretsMutated?.();
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const detail = err instanceof ApiError ? err.detail : null;
        setError(formatMcpErrorMessage(status, detail, localeRef.current));
        setDeletingId(null);
      });
  };

  const handleDiscoverTools = (srv: McpServerDTO): void => {
    setDiscoveringId(srv.server_id);
    setError(null);
    setNotice(null);
    discoverMcpServerTools(srv.server_id)
      .then((updated) => {
        setServers((prev) =>
          prev.map((item) =>
            item.server_id === updated.server_id ? updated : item,
          ),
        );
        setPolicyDrafts((prev) => ({
          ...prev,
          [updated.server_id]: { ...(updated.tool_policies ?? {}) },
        }));
        const count = updated.discovered_tools?.length ?? 0;
        setNotice(
          tx(
            `"${updated.name}" için ${formatCount(count, locale)} araç keşfedildi. Yeni araçlar varsayılan olarak kapalıdır.`,
            `Discovered ${formatCount(count, locale)} ${count === 1 ? "tool" : "tools"} on "${updated.name}". New tools default to disabled.`,
          ),
        );
        setDiscoveringId(null);
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const detail = err instanceof ApiError ? err.detail : null;
        setError(formatMcpErrorMessage(status, detail, localeRef.current));
        setDiscoveringId(null);
        loadServers();
      });
  };

  const handleSavePolicies = (srv: McpServerDTO): void => {
    const draft = policyDrafts[srv.server_id] ?? {};
    setSavingPoliciesId(srv.server_id);
    setError(null);
    setNotice(null);
    updateMcpServer(srv.server_id, { tool_policies: draft })
      .then((updated) => {
        setServers((prev) =>
          prev.map((item) =>
            item.server_id === updated.server_id ? updated : item,
          ),
        );
        setPolicyDrafts((prev) => ({
          ...prev,
          [updated.server_id]: { ...(updated.tool_policies ?? {}) },
        }));
        setNotice(
          tx(
            `"${updated.name}" araç politikaları kaydedildi.`,
            `Tool policies saved for "${updated.name}".`,
          ),
        );
        setSavingPoliciesId(null);
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const detail = err instanceof ApiError ? err.detail : null;
        setError(formatMcpErrorMessage(status, detail, localeRef.current));
        setSavingPoliciesId(null);
      });
  };

  const handleRunToolTest = (srv: McpServerDTO, toolName: string): void => {
    const key = `${srv.server_id}:${toolName}`;
    const rawArgs = (argsDrafts[key] ?? "{}").trim() || "{}";
    let parsed: unknown;
    try {
      parsed = JSON.parse(rawArgs);
    } catch {
      setArgsErrors((prev) => ({
        ...prev,
        [key]: tx(
          "Geçerli bir JSON nesnesi girin (ör. {}).",
          "Enter a valid JSON object (e.g. {}).",
        ),
      }));
      return;
    }
    if (
      typeof parsed !== "object" ||
      parsed === null ||
      Array.isArray(parsed)
    ) {
      setArgsErrors((prev) => ({
        ...prev,
        [key]: tx(
          "Argümanlar bir JSON nesnesi olmalıdır (dizi veya tekil değer değil).",
          "Arguments must be a JSON object (not an array or primitive).",
        ),
      }));
      return;
    }

    setArgsErrors((prev) => ({ ...prev, [key]: null }));
    setTestingKey(key);
    setError(null);
    setNotice(null);

    testMcpTool(srv.server_id, toolName, {
      arguments: parsed as Record<string, unknown>,
    })
      .then((call) => {
        setLastResults((prev) => ({ ...prev, [key]: call }));
        setExpandedCalls((prev) => ({ ...prev, [srv.server_id]: true }));
        loadCallsForServer(srv.server_id);
        setTestingKey(null);
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const detail = err instanceof ApiError ? err.detail : null;
        setError(formatMcpErrorMessage(status, detail, localeRef.current));
        setTestingKey(null);
      });
  };

  const toggleCalls = (serverId: string): void => {
    const nextOpen = !(expandedCalls[serverId] ?? false);
    setExpandedCalls((prev) => ({ ...prev, [serverId]: nextOpen }));
    if (nextOpen) {
      loadCallsForServer(serverId);
    }
  };

  return (
    <div className="settings-stack" data-settings-panel="mcp">
      {error !== null ? (
        <div
          id={errorId}
          className="state-banner state-banner--danger"
          role="alert"
          data-settings-error="mcp"
        >
          <AlertOctagonIcon />
          <div className="state-banner-body">
            <p>{error}</p>
          </div>
        </div>
      ) : null}

      {notice !== null ? (
        <div
          className="state-banner state-banner--ok"
          role="status"
          aria-live="polite"
          data-settings-notice="mcp"
        >
          <CheckCircleIcon />
          <div className="state-banner-body">
            <p>{notice}</p>
          </div>
        </div>
      ) : null}

      <section
        className="xray-card"
        aria-label={tx("Kayıtlı MCP sunucuları", "Registered MCP servers")}
      >
        <header className="xray-card-head">
          <h2>{tx("Bağlantılar", "Connections")}</h2>
          <span className="xray-card-meta num">
            {formatCount(servers.length, locale)}
          </span>
        </header>

        {loading && servers.length === 0 ? (
          <p className="xray-empty">{tx("Yükleniyor…", "Loading…")}</p>
        ) : servers.length === 0 ? (
          <p className="xray-empty">
            {tx(
              "Henüz bağlantı yok. Yalnız değişiklikten sonra başka bir araçta işlem yaptırmak isterseniz gerekir.",
              "No connections yet. You only need one to have another tool act after a change.",
            )}
          </p>
        ) : (
          <>
          <p className="xray-helper-text" data-mcp-default-deny-banner="true">
            {tx(
              "Yeni bulunan araçlar kapalı gelir. Yalnız “Salt-okuma” işaretlenenler buradan denenebilir.",
              "Newly discovered tools start disabled. Only tools marked “Read-only” can be tested here.",
            )}
          </p>
          <ul className="mcp-server-list" data-mcp-servers-list="true">
            {servers.map((srv) => {
              const isEditing = editingId === srv.server_id;
              const isConfirmDelete = confirmDeleteId === srv.server_id;
              const isDiscovering = discoveringId === srv.server_id;
              const isSavingPol = savingPoliciesId === srv.server_id;
              const tools = srv.discovered_tools ?? [];
              const savedPolicies = srv.tool_policies ?? {};
              const draftPol = policyDrafts[srv.server_id] ?? savedPolicies;
              const callsOpen = expandedCalls[srv.server_id] ?? false;
              const calls = callsByServer[srv.server_id] ?? [];

              return (
                <li
                  key={srv.server_id}
                  className="mcp-server-card"
                  data-mcp-server-id={srv.server_id}
                >
                  <div className="xray-spec-item-top">
                    <div className="xray-spec-item-badges">
                      <strong>{srv.name}</strong>
                      <span
                        className={
                          srv.enabled
                            ? "mcp-status-chip mcp-status-chip--ok"
                            : "xray-chip"
                        }
                      >
                        {srv.enabled
                          ? tx("Etkin", "Enabled")
                          : tx("Devre dışı", "Disabled")}
                      </span>
                      {srv.auth_secret_name ? (
                        <span className="xray-chip">
                          {tx("Anahtar:", "Secret:")} {srv.auth_secret_name}
                        </span>
                      ) : null}
                      <span className="xray-chip num">
                        {formatCount(tools.length, locale)}{" "}
                        {tx("araç", tools.length === 1 ? "tool" : "tools")}
                      </span>
                    </div>
                    {srv.last_discovered_at ? (
                      <time
                        className="xray-time num"
                        dateTime={srv.last_discovered_at}
                      >
                        {tx("Son keşif:", "Last discovered:")}{" "}
                        {formatTimestampTr(srv.last_discovered_at, now, locale)}
                      </time>
                    ) : (
                      <span className="xray-time">
                        {tx("Henüz keşfedilmedi", "Not discovered yet")}
                      </span>
                    )}
                  </div>

                  <p className="xray-helper-text mcp-endpoint-line">
                    <code>{srv.endpoint_url}</code>
                  </p>

                  {srv.last_error ? (
                    <div className="mcp-inline-error" role="status">
                      <AlertTriangleIcon />
                      <span>
                        {formatMcpErrorMessage(null, srv.last_error, locale)}
                      </span>
                    </div>
                  ) : null}

                  <div className="xray-spec-actions">
                    <button
                      type="button"
                      className="btn primary"
                      disabled={isDiscovering}
                      aria-busy={isDiscovering}
                      data-discover-mcp={srv.server_id}
                      onClick={() => handleDiscoverTools(srv)}
                    >
                      <RefreshIcon />
                      <span>
                        {isDiscovering
                          ? tx("Keşfediliyor…", "Discovering…")
                          : tx("Araçları keşfet", "Discover tools")}
                      </span>
                    </button>

                    <button
                      type="button"
                      className="btn quiet"
                      data-edit-mcp={srv.server_id}
                      onClick={() => handleStartEdit(srv)}
                    >
                      {tx("Düzenle", "Edit")}
                    </button>

                    {!isConfirmDelete ? (
                      <button
                        type="button"
                        className="btn quiet"
                        data-delete-mcp={srv.server_id}
                        onClick={() => {
                          setConfirmDeleteId(srv.server_id);
                          setEditingId(null);
                        }}
                      >
                        {tx("Sil", "Delete")}
                      </button>
                    ) : null}

                    <button
                      type="button"
                      className="btn quiet"
                      aria-expanded={callsOpen}
                      data-toggle-mcp-calls={srv.server_id}
                      onClick={() => toggleCalls(srv.server_id)}
                    >
                      {callsOpen
                        ? tx("Son çağrıları gizle", "Hide recent calls")
                        : tx("Son çağrılar", "Recent calls")}
                    </button>
                  </div>

                  {isEditing ? (
                    <div
                      className="xray-inline-confirm"
                      data-edit-mcp-form={srv.server_id}
                    >
                      <div className="xray-field-grid">
                        <div className="xray-field">
                          <label htmlFor={`mcp-edit-name-${srv.server_id}`}>
                            {tx("Sunucu adı", "Server name")}
                          </label>
                          <input
                            id={`mcp-edit-name-${srv.server_id}`}
                            type="text"
                            className="xray-input"
                            value={editName}
                            onChange={(e) => setEditName(e.target.value)}
                          />
                        </div>

                        <div className="xray-field">
                          <label htmlFor={`mcp-edit-url-${srv.server_id}`}>
                            {tx("Uç nokta adresi", "Endpoint URL")}
                          </label>
                          <input
                            id={`mcp-edit-url-${srv.server_id}`}
                            type="url"
                            className="xray-input"
                            aria-invalid={invalidMcpField === "edit-url" ? true : undefined}
                            aria-describedby={error !== null && invalidMcpField === "edit-url" ? errorId : undefined}
                            value={editUrl}
                            onChange={(e) => {
                              setEditUrl(e.target.value);
                              if (invalidMcpField === "edit-url") setInvalidMcpField(null);
                            }}
                          />
                        </div>

                        <div className="xray-field">
                          <label htmlFor={`mcp-edit-sec-${srv.server_id}`}>
                            {tx("Kimlik doğrulama anahtarı", "Auth secret")}
                          </label>
                          <select
                            id={`mcp-edit-sec-${srv.server_id}`}
                            className="xray-select"
                            value={editSecretName}
                            onChange={(e) => {
                              const selected = e.target.value;
                              setEditSecretName(selected);
                              setEditPrefix(
                                defaultPrefixForSecret(selected, mcpSecrets),
                              );
                            }}
                          >
                            <option value="">
                              {tx("Yok (kimlik doğrulamasız)", "None")}
                            </option>
                            {mcpSecrets.map((sec) => (
                              <option key={sec.name} value={sec.name}>
                                {sec.name} ({sec.allowed_domains.join(", ")})
                              </option>
                            ))}
                          </select>
                        </div>

                        {editSecretName ? (
                          <>
                            <div className="xray-field">
                              <label htmlFor={`mcp-edit-hdr-${srv.server_id}`}>
                                {tx("HTTP başlık adı", "Auth header name")}
                              </label>
                              <input
                                id={`mcp-edit-hdr-${srv.server_id}`}
                                type="text"
                                className="xray-input"
                                value={editHeaderName}
                                onChange={(e) =>
                                  setEditHeaderName(e.target.value)
                                }
                              />
                            </div>
                            <div className="xray-field">
                              <label htmlFor={`mcp-edit-pfx-${srv.server_id}`}>
                                {tx("Başlık ön eki", "Auth prefix")}
                              </label>
                              <input
                                id={`mcp-edit-pfx-${srv.server_id}`}
                                type="text"
                                className="xray-input"
                                value={editPrefix}
                                onChange={(e) => setEditPrefix(e.target.value)}
                              />
                            </div>
                          </>
                        ) : null}

                        <div className="xray-field">
                          <label htmlFor={`mcp-edit-to-${srv.server_id}`}>
                            {tx("Zaman aşımı (sn)", "Timeout (s)")}
                          </label>
                          <input
                            id={`mcp-edit-to-${srv.server_id}`}
                            type="number"
                            min={1}
                            max={60}
                            className="xray-input"
                            aria-invalid={invalidMcpField === "edit-timeout" ? true : undefined}
                            aria-describedby={error !== null && invalidMcpField === "edit-timeout" ? errorId : undefined}
                            value={editTimeout}
                            onChange={(e) => {
                              setEditTimeout(e.target.value);
                              if (invalidMcpField === "edit-timeout") setInvalidMcpField(null);
                            }}
                          />
                        </div>

                        <div className="xray-field xray-field--checkbox">
                          <label
                            htmlFor={`mcp-edit-en-${srv.server_id}`}
                            className="xray-checkbox-label"
                          >
                            <input
                              id={`mcp-edit-en-${srv.server_id}`}
                              type="checkbox"
                              checked={editEnabled}
                              onChange={(e) => setEditEnabled(e.target.checked)}
                            />
                            <span>{tx("Etkin", "Enabled")}</span>
                          </label>
                        </div>
                      </div>

                      {editUrl.trim() !== srv.endpoint_url ? (
                        <p className="mcp-warning-note" role="status">
                          <AlertTriangleIcon />
                          <span>
                            {tx(
                              "Uç nokta adresi değiştiğinde keşfedilen araçlar ve politikalar güvenlik gereği sıfırlanır.",
                              "Changing the endpoint URL resets discovered tools and policies to default-deny for safety.",
                            )}
                          </span>
                        </p>
                      ) : null}

                      <div className="xray-inline-confirm-actions">
                        <button
                          type="button"
                          className="btn primary"
                          disabled={savingEdit}
                          data-save-edit-mcp={srv.server_id}
                          onClick={() => handleSaveEdit(srv.server_id)}
                        >
                          {tx("Kaydet", "Save")}
                        </button>
                        <button
                          type="button"
                          className="btn quiet"
                          disabled={savingEdit}
                          onClick={() => setEditingId(null)}
                        >
                          {tx("Vazgeç", "Cancel")}
                        </button>
                      </div>
                    </div>
                  ) : null}

                  {isConfirmDelete ? (
                    <div
                      className="xray-inline-confirm"
                      data-delete-mcp-confirm={srv.server_id}
                    >
                      <p>
                        {tx(
                          `"${srv.name}" sunucusu ve çağrı geçmişi silinecek. Devam edilsin mi?`,
                          `Delete "${srv.name}" and its tool call history?`,
                        )}
                      </p>
                      <div className="xray-inline-confirm-actions">
                        <button
                          type="button"
                          className="btn primary"
                          disabled={deletingId === srv.server_id}
                          data-confirm-delete-mcp={srv.server_id}
                          onClick={() => handleDeleteServer(srv.server_id)}
                        >
                          {tx("Evet, sil", "Yes, delete")}
                        </button>
                        <button
                          type="button"
                          className="btn quiet"
                          disabled={deletingId === srv.server_id}
                          onClick={() => setConfirmDeleteId(null)}
                        >
                          {tx("Vazgeç", "Cancel")}
                        </button>
                      </div>
                    </div>
                  ) : null}

                  {tools.length > 0 ? (
                    <div
                      className="mcp-tools-section"
                      data-mcp-tools-list={srv.server_id}
                    >
                      <div className="mcp-tools-head">
                        <h3>{tx("Keşfedilen araçlar", "Discovered tools")}</h3>
                        <button
                          type="button"
                          className="btn primary"
                          disabled={isSavingPol}
                          aria-busy={isSavingPol}
                          data-save-mcp-policies={srv.server_id}
                          onClick={() => handleSavePolicies(srv)}
                        >
                          <CheckCircleIcon />
                          <span>
                            {tx("Politikaları kaydet", "Save policies")}
                          </span>
                        </button>
                      </div>

                      <ul className="mcp-tool-list">
                        {tools.map((tool) => {
                          const savedPolicy: McpToolPolicy =
                            savedPolicies[tool.name] ?? "disabled";
                          const selectedPolicy: McpToolPolicy =
                            draftPol[tool.name] ?? savedPolicy;
                          const toolKey = `${srv.server_id}:${tool.name}`;
                          const canRunTest =
                            srv.enabled === true && savedPolicy === "read_only";
                          const testResult = lastResults[toolKey];
                          const argsError = argsErrors[toolKey];
                          const isTesting = testingKey === toolKey;
                          const policySelectId = `mcp-pol-${srv.server_id}-${tool.name}`;
                          const argsInputId = `mcp-args-${srv.server_id}-${tool.name}`;

                          return (
                            <li
                              key={tool.name}
                              className="mcp-tool-row"
                              data-mcp-tool={tool.name}
                            >
                              <div className="mcp-tool-main">
                                <div className="mcp-tool-title-row">
                                  <code className="mcp-tool-name">
                                    {tool.name}
                                  </code>
                                  {tool.read_only_hint === true ? (
                                    <span className="xray-chip">
                                      {tx(
                                        "Sunucu salt-okuma önerisi",
                                        "Server read-only hint",
                                      )}
                                    </span>
                                  ) : null}
                                </div>
                                {tool.description ? (
                                  <p className="xray-helper-text">
                                    {tool.description}
                                  </p>
                                ) : null}
                              </div>

                              <div className="mcp-tool-policy-col">
                                <label htmlFor={policySelectId}>
                                  {tx("FarenAI politikası", "FarenAI policy")}
                                </label>
                                <select
                                  id={policySelectId}
                                  className="xray-select"
                                  data-mcp-policy-select={toolKey}
                                  value={selectedPolicy}
                                  onChange={(e) => {
                                    const nextVal = e.target
                                      .value as McpToolPolicy;
                                    setPolicyDrafts((prev) => ({
                                      ...prev,
                                      [srv.server_id]: {
                                        ...(prev[srv.server_id] ??
                                          savedPolicies),
                                        [tool.name]: nextVal,
                                      },
                                    }));
                                  }}
                                >
                                  <option value="disabled">
                                    {getPolicyLabel("disabled", locale)}
                                  </option>
                                  <option value="read_only">
                                    {getPolicyLabel("read_only", locale)}
                                  </option>
                                  <option value="require_approval">
                                    {getPolicyLabel("require_approval", locale)}
                                  </option>
                                </select>
                              </div>

                              {canRunTest ? (
                                <div
                                  className="mcp-test-runner"
                                  data-mcp-test-runner={toolKey}
                                >
                                  <div className="xray-field">
                                    <label htmlFor={argsInputId}>
                                      {tx(
                                        "Test argümanları (JSON nesnesi)",
                                        "Test arguments (JSON object)",
                                      )}
                                    </label>
                                    <textarea
                                      id={argsInputId}
                                      className="mcp-args-textarea"
                                      rows={3}
                                      spellCheck={false}
                                      value={argsDrafts[toolKey] ?? "{}"}
                                      onChange={(e) => {
                                        const val = e.target.value;
                                        setArgsDrafts((prev) => ({
                                          ...prev,
                                          [toolKey]: val,
                                        }));
                                        if (argsErrors[toolKey]) {
                                          setArgsErrors((prev) => ({
                                            ...prev,
                                            [toolKey]: null,
                                          }));
                                        }
                                      }}
                                    />
                                  </div>

                                  {argsError ? (
                                    <p
                                      className="xray-error-text"
                                      role="alert"
                                    >
                                      {argsError}
                                    </p>
                                  ) : null}

                                  <div className="mcp-test-actions">
                                    <button
                                      type="button"
                                      className="btn quiet"
                                      disabled={isTesting}
                                      aria-busy={isTesting}
                                      data-test-mcp-tool={toolKey}
                                      onClick={() =>
                                        handleRunToolTest(srv, tool.name)
                                      }
                                    >
                                      <PlayIcon />
                                      <span>
                                        {isTesting
                                          ? tx("Çalıştırılıyor…", "Running…")
                                          : tx("Test et", "Run test")}
                                      </span>
                                    </button>
                                  </div>

                                  {testResult ? (
                                    <div
                                      className="mcp-test-result"
                                      data-mcp-test-result={toolKey}
                                    >
                                      <div className="mcp-test-result-head">
                                        <span
                                          className={getCallStatusToneClass(
                                            testResult.status,
                                          )}
                                        >
                                          {getCallStatusLabel(
                                            testResult.status,
                                            locale,
                                          )}
                                        </span>
                                        <span className="xray-card-meta num">
                                          {formatCount(
                                            testResult.duration_ms ?? 0,
                                            locale,
                                          )}{" "}
                                          ms
                                        </span>
                                      </div>
                                      <pre className="mcp-result-pre">
                                        {testResult.result_preview ??
                                          testResult.error_message ??
                                          "—"}
                                      </pre>
                                    </div>
                                  ) : null}
                                </div>
                              ) : null}
                            </li>
                          );
                        })}
                      </ul>
                    </div>
                  ) : null}

                  {callsOpen ? (
                    <div
                      className="mcp-calls-section"
                      data-mcp-calls={srv.server_id}
                    >
                      <div className="mcp-tools-head">
                        <h3>
                          {tx("Son araç çağrıları", "Recent tool calls")}
                        </h3>
                        <button
                          type="button"
                          className="btn quiet"
                          disabled={loadingCallsId === srv.server_id}
                          onClick={() => loadCallsForServer(srv.server_id)}
                        >
                          <RefreshIcon />
                          <span>{tx("Yenile", "Refresh")}</span>
                        </button>
                      </div>

                      {loadingCallsId === srv.server_id && calls.length === 0 ? (
                        <p className="xray-empty">
                          {tx("Yükleniyor…", "Loading…")}
                        </p>
                      ) : calls.length === 0 ? (
                        <p className="xray-empty">
                          {tx(
                            "Henüz kayıtlı araç çağrısı yok.",
                            "No tool calls recorded yet.",
                          )}
                        </p>
                      ) : (
                        <ul className="mcp-calls-list">
                          {calls.map((call) => (
                            <li key={call.call_id} className="mcp-call-item">
                              <div className="xray-spec-item-top">
                                <div className="xray-spec-item-badges">
                                  <code>{call.tool_name}</code>
                                  <span
                                    className={getCallStatusToneClass(
                                      call.status,
                                    )}
                                  >
                                    {getCallStatusLabel(call.status, locale)}
                                  </span>
                                  <span className="xray-chip num">
                                    {formatCount(call.duration_ms ?? 0, locale)}{" "}
                                    ms
                                  </span>
                                </div>
                                <time
                                  className="xray-time num"
                                  dateTime={call.created_at}
                                >
                                  {formatTimestampTr(
                                    call.created_at,
                                    now,
                                    locale,
                                  )}
                                </time>
                              </div>
                              {call.error_message ? (
                                <p className="xray-error-text">
                                  {call.error_message}
                                </p>
                              ) : null}
                            </li>
                          ))}
                        </ul>
                      )}
                    </div>
                  ) : null}
                </li>
              );
            })}
          </ul>
          </>
        )}
      </section>

      <Reveal label={tx("Yeni bağlantı ekle", "Add a connection")}>
      <form
        className="settings-form"
        onSubmit={handleCreateServer}
        data-mcp-create-form="true"
      >
        <div className="xray-field-grid">
          <div className="xray-field">
            <label htmlFor={addNameId}>{tx("Sunucu adı", "Server name")}</label>
            <input
              id={addNameId}
              type="text"
              className="xray-input"
              placeholder={tx("Örn. Katalog MCP", "e.g. Catalog MCP")}
              value={newName}
              onChange={(e) => setNewName(e.target.value)}
              required
            />
          </div>

          <div className="xray-field">
            <label htmlFor={addUrlId}>
              {tx("Uç nokta adresi (HTTPS)", "Endpoint URL (HTTPS)")}
            </label>
            <input
              id={addUrlId}
              type="url"
              className="xray-input"
              placeholder="mcp.example.com/mcp"
              aria-invalid={invalidMcpField === "create-url" ? true : undefined}
              aria-describedby={error !== null && invalidMcpField === "create-url" ? errorId : undefined}
              value={newUrl}
              onChange={(e) => {
                setNewUrl(e.target.value);
                if (invalidMcpField === "create-url") setInvalidMcpField(null);
              }}
              required
            />
          </div>

          <div className="xray-field">
            <label htmlFor={addSecretId}>
              {tx("Kimlik doğrulama anahtarı (isteğe bağlı)", "Auth secret (optional)")}
            </label>
            <select
              id={addSecretId}
              className="xray-select"
              value={newSecretName}
              onChange={(e) => {
                const selected = e.target.value;
                setNewSecretName(selected);
                setNewPrefix(defaultPrefixForSecret(selected, mcpSecrets));
              }}
            >
              <option value="">{tx("Yok (kimlik doğrulamasız)", "None")}</option>
              {mcpSecrets.map((sec) => (
                <option key={sec.name} value={sec.name}>
                  {sec.name} ({sec.allowed_domains.join(", ")})
                </option>
              ))}
            </select>
          </div>

          {newSecretName ? (
            <>
              <div className="xray-field">
                <label htmlFor={addHeaderId}>
                  {tx("HTTP başlık adı", "Auth header name")}
                </label>
                <input
                  id={addHeaderId}
                  type="text"
                  className="xray-input"
                  value={newHeaderName}
                  onChange={(e) => setNewHeaderName(e.target.value)}
                  required
                />
              </div>

              <div className="xray-field">
                <label htmlFor={addPrefixId}>
                  {tx("Başlık ön eki (isteğe bağlı)", "Auth prefix (optional)")}
                </label>
                <input
                  id={addPrefixId}
                  type="text"
                  className="xray-input"
                  placeholder="Bearer"
                  value={newPrefix}
                  onChange={(e) => setNewPrefix(e.target.value)}
                />
              </div>
            </>
          ) : null}

          <div className="xray-field">
            <label htmlFor={addTimeoutId}>
              {tx("Zaman aşımı (sn, 1–60)", "Timeout (s, 1–60)")}
            </label>
            <input
              id={addTimeoutId}
              type="number"
              min={1}
              max={60}
              step={1}
              className="xray-input"
              aria-invalid={invalidMcpField === "create-timeout" ? true : undefined}
              aria-describedby={error !== null && invalidMcpField === "create-timeout" ? errorId : undefined}
              value={newTimeout}
              onChange={(e) => {
                setNewTimeout(e.target.value);
                if (invalidMcpField === "create-timeout") setInvalidMcpField(null);
              }}
              required
            />
          </div>

          <div className="xray-field xray-field--checkbox">
            <label htmlFor={addEnabledId} className="xray-checkbox-label">
              <input
                id={addEnabledId}
                type="checkbox"
                checked={newEnabled}
                onChange={(e) => setNewEnabled(e.target.checked)}
              />
              <span>{tx("Etkin", "Enabled")}</span>
            </label>
          </div>
        </div>

        <div className="xray-editor-actions">
          <button
            type="submit"
            className="btn primary"
            disabled={creating}
            aria-busy={creating}
            data-action="create-mcp-server"
          >
            <PlusIcon />
            <span>{tx("Sunucu ekle", "Add server")}</span>
          </button>
        </div>
      </form>
      </Reveal>
    </div>
  );
}
