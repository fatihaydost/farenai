import {
  useCallback,
  useEffect,
  useId,
  useRef,
  useState,
  type FormEvent,
  type KeyboardEvent,
  type ReactNode,
} from "react";

import type { components } from "../api/generated";
import {
  createSecret,
  deleteSecret,
  fetchModelConfigs,
  fetchSecrets,
  fetchWorkspaceUsage,
  updateRoleModelConfig,
  updateSecret,
  type ModelConfigsListResponse,
  type ModelTargetDTO,
  type RoleName,
  type SecretKind,
  type SecretMetadataDTO,
  type WorkspaceUsageResponse,
} from "../api/settingsClient";
import { ApiError } from "../api/sourcesClient";
import { useLocale, type Locale } from "../i18n";
import { formatCount, formatTimestampTr } from "../lib/format";
import { formatSettingsErrorMessage } from "../lib/recordView";
import {
  AlertOctagonIcon,
  AlertTriangleIcon,
  BellIcon,
  CheckCircleIcon,
  FileTextIcon,
  KeyIcon,
  PlugIcon,
  PlusIcon,
  ShieldCheckIcon,
  SlidersIcon,
  SparklesIcon,
} from "./Icons";
import { LanguageSetting } from "./LanguageSetting";
import { McpServersTab } from "./McpServersTab";
import { PreferencesTab } from "./PreferencesTab";
import { Reveal } from "./Reveal";
import { SkillsTab } from "./SkillsTab";
import { SummarySetting } from "./SummarySetting";
import { ThemeSetting } from "./ThemeSetting";

type RadarSummaryDTO = components["schemas"]["RadarSummaryDTO"];

type SettingsTab =
  | "general"
  | "preferences"
  | "models"
  | "secrets"
  | "mcp"
  | "skills";

/** Everyday settings first; the last three are only needed for special sources and tools. */
const SETTINGS_TAB_ORDER: readonly SettingsTab[] = [
  "general",
  "preferences",
  "models",
  "secrets",
  "mcp",
  "skills",
];

export interface SettingsViewProps {
  readonly radars?: readonly RadarSummaryDTO[];
  readonly now?: Date;
  readonly onLocaleChange?: (next: Locale) => void;
}

const ROLE_ORDER: readonly RoleName[] = [
  "explorer",
  "canary",
  "repairer",
  "analyst",
];

function getRoleLabel(role: RoleName, locale: Locale): string {
  switch (role) {
    case "explorer":
      return locale === "en" ? "Discovery" : "Keşif";
    case "canary":
      return locale === "en" ? "Verification" : "Doğrulama";
    case "repairer":
      return locale === "en" ? "Auto-repair" : "Otomatik onarım";
    case "analyst":
      return locale === "en" ? "Summaries" : "Özetleme";
  }
}

function getSecretKindLabel(kind: SecretKind, locale: Locale): string {
  switch (kind) {
    case "cookie":
      return locale === "en" ? "Cookie" : "Çerez (Cookie)";
    case "mcp_token":
      return locale === "en" ? "MCP Token" : "MCP Belirteci";
    case "header":
      return locale === "en" ? "HTTP Header" : "HTTP Başlığı";
  }
}

function parseDomainsInput(raw: string): string[] {
  return raw
    .split(/[,\s]+/)
    .map((item) => item.trim())
    .filter((item) => item.length > 0);
}

export function SettingsView({ radars = [], now, onLocaleChange }: SettingsViewProps) {
  const { locale, tx } = useLocale();
  const localeRef = useRef<Locale>(locale);
  localeRef.current = locale;
  const headingId = useId();
  const secretNameId = useId();
  const secretKindId = useId();
  const secretDomainsId = useId();
  const secretValueId = useId();
  const roleSelectId = useId();
  const tabRefs = useRef<Partial<Record<SettingsTab, HTMLButtonElement | null>>>({});

  const [activeTab, setActiveTab] = useState<SettingsTab>("general");

  // Secrets state
  const [secrets, setSecrets] = useState<readonly SecretMetadataDTO[]>([]);
  const [secretsLoading, setSecretsLoading] = useState(false);
  const [secretsError, setSecretsError] = useState<string | null>(null);
  const [secretsNotice, setSecretsNotice] = useState<string | null>(null);
  const [newName, setNewName] = useState("");
  const [newKind, setNewKind] = useState<SecretKind>("header");
  const [newDomains, setNewDomains] = useState("");
  const [newValue, setNewValue] = useState("");
  const [creatingSecret, setCreatingSecret] = useState(false);

  // Rotate secret inline form
  const [rotatingName, setRotatingName] = useState<string | null>(null);
  const [rotateKind, setRotateKind] = useState<SecretKind>("header");
  const [rotateDomains, setRotateDomains] = useState("");
  const [rotateValue, setRotateValue] = useState("");
  const [savingRotate, setSavingRotate] = useState(false);

  // Delete secret two-step confirm
  const [confirmDeleteName, setConfirmDeleteName] = useState<string | null>(
    null,
  );
  const [deletingName, setDeletingName] = useState<string | null>(null);

  // Models & Workspace usage state
  const [modelConfigs, setModelConfigs] =
    useState<ModelConfigsListResponse | null>(null);
  const [workspaceUsage, setWorkspaceUsage] =
    useState<WorkspaceUsageResponse | null>(null);
  const [modelsLoading, setModelsLoading] = useState(false);
  const [modelsError, setModelsError] = useState<string | null>(null);
  const [modelsNotice, setModelsNotice] = useState<string | null>(null);
  const [selectedRole, setSelectedRole] = useState<RoleName>("explorer");
  const selectedRoleRef = useRef<RoleName>(selectedRole);
  selectedRoleRef.current = selectedRole;
  const [draftTargets, setDraftTargets] = useState<ModelTargetDTO[]>([]);
  const [savingModels, setSavingModels] = useState(false);

  const loadSecrets = useCallback((signal?: AbortSignal): void => {
    setSecretsLoading(true);
    setSecretsError(null);
    void fetchSecrets(signal)
      .then((res) => {
        if (!signal?.aborted) {
          setSecrets(res.items);
          setSecretsLoading(false);
        }
      })
      .catch((err: unknown) => {
        if (signal?.aborted) {
          return;
        }
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setSecretsError(
          formatSettingsErrorMessage(status, msg, localeRef.current),
        );
        setSecretsLoading(false);
      });
  }, []);

  const loadModelsAndUsage = useCallback((signal?: AbortSignal): void => {
    setModelsLoading(true);
    setModelsError(null);
    void Promise.all([
      fetchModelConfigs(signal),
      fetchWorkspaceUsage(signal),
    ])
      .then(([cfg, usage]) => {
        if (signal?.aborted) {
          return;
        }
        setModelConfigs(cfg);
        setWorkspaceUsage(usage);
        const roleEntry = cfg.roles.find(
          (r) => r.role === selectedRoleRef.current,
        );
        setDraftTargets(
          roleEntry ? roleEntry.targets.map((t) => ({ ...t })) : [],
        );
        setModelsLoading(false);
      })
      .catch((err: unknown) => {
        if (signal?.aborted) {
          return;
        }
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setModelsError(
          formatSettingsErrorMessage(status, msg, localeRef.current),
        );
        setModelsLoading(false);
      });
  }, []);

  useEffect(() => {
    const controller = new AbortController();
    loadSecrets(controller.signal);
    loadModelsAndUsage(controller.signal);
    return () => controller.abort();
  }, [loadSecrets, loadModelsAndUsage]);

  // Clear transient notices on live locale change (Public+i18n m2)
  useEffect(() => {
    setSecretsNotice(null);
    setModelsNotice(null);
  }, [locale]);

  const handleSelectRole = (nextRole: RoleName): void => {
    setSelectedRole(nextRole);
    setModelsError(null);
    setModelsNotice(null);
    const roleEntry = modelConfigs?.roles.find((r) => r.role === nextRole);
    setDraftTargets(roleEntry ? roleEntry.targets.map((t) => ({ ...t })) : []);
  };

  const handleCreateSecret = (event: FormEvent): void => {
    event.preventDefault();
    const trimmedName = newName.trim();
    const domains = parseDomainsInput(newDomains);
    const secretVal = newValue;
    // Always clear plaintext password input immediately on submit
    setNewValue("");
    if (
      trimmedName.length === 0 ||
      domains.length === 0 ||
      secretVal.length === 0
    ) {
      setSecretsError(
        tx(
          "Ad, en az bir alan adı ve gizli değer zorunludur.",
          "Name, at least one allowed domain, and a secret value are required.",
        ),
      );
      return;
    }
    setCreatingSecret(true);
    setSecretsError(null);
    setSecretsNotice(null);
    void createSecret({
      name: trimmedName,
      kind: newKind,
      allowed_domains: domains,
      value: secretVal,
    })
      .then((created) => {
        setNewName("");
        setNewDomains("");
        setCreatingSecret(false);
        setSecretsNotice(
          tx(
            `"${created.name}" şifreli olarak kaydedildi.`,
            `Saved encrypted secret "${created.name}".`,
          ),
        );
        loadSecrets();
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setSecretsError(formatSettingsErrorMessage(status, msg, locale));
        setCreatingSecret(false);
      });
  };

  const handleStartRotate = (item: SecretMetadataDTO): void => {
    setRotatingName(item.name);
    setRotateKind(item.kind);
    setRotateDomains(item.allowed_domains.join(", "));
    setRotateValue("");
    setConfirmDeleteName(null);
    setSecretsError(null);
    setSecretsNotice(null);
  };

  const handleSaveRotate = (name: string): void => {
    const domains = parseDomainsInput(rotateDomains);
    const nextVal = rotateValue;
    setRotateValue("");
    if (domains.length === 0 && nextVal.length === 0) {
      setSecretsError(
        tx(
          "Güncellemek için yeni bir değer veya alan adı girin.",
          "Provide a new value or allowed domains to update.",
        ),
      );
      return;
    }
    setSavingRotate(true);
    setSecretsError(null);
    setSecretsNotice(null);
    void updateSecret(name, {
      kind: rotateKind,
      allowed_domains: domains.length > 0 ? domains : undefined,
      value: nextVal.length > 0 ? nextVal : undefined,
    })
      .then(() => {
        setRotatingName(null);
        setSavingRotate(false);
        setSecretsNotice(
          tx(
            `"${name}" güncellendi.`,
            `Updated secret "${name}".`,
          ),
        );
        loadSecrets();
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setSecretsError(formatSettingsErrorMessage(status, msg, locale));
        setSavingRotate(false);
      });
  };

  const handleDeleteSecret = (name: string): void => {
    setDeletingName(name);
    setSecretsError(null);
    setSecretsNotice(null);
    void deleteSecret(name)
      .then(() => {
        setConfirmDeleteName(null);
        setDeletingName(null);
        setSecretsNotice(
          tx(`"${name}" silindi.`, `Deleted secret "${name}".`),
        );
        loadSecrets();
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setSecretsError(formatSettingsErrorMessage(status, msg, locale));
        setDeletingName(null);
      });
  };

  const handleUpdateTargetField = <K extends keyof ModelTargetDTO>(
    index: number,
    key: K,
    value: ModelTargetDTO[K],
  ): void => {
    setDraftTargets((prev) =>
      prev.map((item, i) => (i === index ? { ...item, [key]: value } : item)),
    );
  };

  const handleAddTarget = (): void => {
    const nextPriority =
      draftTargets.length > 0
        ? Math.max(...draftTargets.map((t) => t.priority)) + 1
        : 1;
    setDraftTargets((prev) => [
      ...prev,
      {
        target_name: `${selectedRole}-${nextPriority}`,
        priority: nextPriority,
        provider: "openrouter",
        model: "",
        base_url: null,
        extra_body: {},
        supports_structured_output: true,
        response_format_mode: "json_object",
        timeout_s: 30,
        max_tokens: 4096,
        enabled: true,
      },
    ]);
  };

  const handleRemoveTarget = (index: number): void => {
    setDraftTargets((prev) => prev.filter((_, i) => i !== index));
  };

  const handleSaveModels = (): void => {
    setSavingModels(true);
    setModelsError(null);
    setModelsNotice(null);

    // Preserve extra_body, supports_structured_output, response_format_mode verbatim (C1)
    const sanitizedTargets: ModelTargetDTO[] = draftTargets.map((t, idx) => ({
      ...t,
      target_name: t.target_name.trim() || `${selectedRole}-${idx + 1}`,
      model: t.model.trim(),
      base_url:
        typeof t.base_url === "string" && t.base_url.trim().length > 0
          ? t.base_url.trim()
          : null,
    }));

    void updateRoleModelConfig(selectedRole, { targets: sanitizedTargets })
      .then((res) => {
        setSavingModels(false);
        setDraftTargets(res.targets.map((t) => ({ ...t })));
        setModelConfigs((prev) =>
          prev === null
            ? prev
            : {
                ...prev,
                roles: prev.roles.map((r) =>
                  r.role === res.role
                    ? { ...r, source: res.source, targets: res.targets }
                    : r,
                ),
              },
        );
        setModelsNotice(
          res.reloaded
            ? tx(
                `${getRoleLabel(selectedRole, locale)} model sırası kaydedildi ve hemen etkinleştirildi.`,
                `Saved ${getRoleLabel(selectedRole, locale)} model chain and hot-reloaded.`,
              )
            : tx(
                `${getRoleLabel(selectedRole, locale)} model sırası kaydedildi. Dil modeli başlangıçta kapalı olduğu için değişikliklerin etkinleşmesi için sunucuyu yeniden başlatın.`,
                `Saved ${getRoleLabel(selectedRole, locale)} model chain. Restart the server to activate because LLM started disabled.`,
              ),
        );
      })
      .catch((err: unknown) => {
        const status = err instanceof ApiError ? err.status : null;
        const msg = err instanceof ApiError ? err.detail : null;
        setModelsError(formatSettingsErrorMessage(status, msg, locale));
        setSavingModels(false);
      });
  };

  const handleTabKeyDown = (event: KeyboardEvent<HTMLButtonElement>): void => {
    const current = SETTINGS_TAB_ORDER.indexOf(activeTab);
    const count = SETTINGS_TAB_ORDER.length;
    let nextIndex: number;
    // The list is vertical on a wide window and a wrapped row on a phone.
    switch (event.key) {
      case "ArrowDown":
      case "ArrowRight":
        nextIndex = (current + 1) % count;
        break;
      case "ArrowUp":
      case "ArrowLeft":
        nextIndex = (current - 1 + count) % count;
        break;
      case "Home":
        nextIndex = 0;
        break;
      case "End":
        nextIndex = count - 1;
        break;
      default:
        return;
    }
    event.preventDefault();
    const next = SETTINGS_TAB_ORDER[nextIndex] ?? "general";
    setActiveTab(next);
    tabRefs.current[next]?.focus();
  };

  const tabs: Readonly<
    Record<SettingsTab, { readonly label: string; readonly lead: string; readonly icon: ReactNode }>
  > = {
    general: {
      label: tx("Genel", "General"),
      lead: tx("Dil ve görünüm.", "Language and appearance."),
      icon: <SlidersIcon />,
    },
    preferences: {
      label: tx("Bildirimler", "Notifications"),
      lead: tx(
        "Nereden haber alacağınız ve hangi değişikliklerin sizin için önemli olduğu.",
        "Where you hear about changes, and which ones matter to you.",
      ),
      icon: <BellIcon />,
    },
    models: {
      label: tx("Yapay zekâ", "AI models"),
      lead: tx(
        "Sayfaları okuyan ve özetleri yazan modeller. Bir model yanıt vermezse sıradaki denenir.",
        "The models that read pages and write summaries. If one does not answer, the next is tried.",
      ),
      icon: <SparklesIcon />,
    },
    secrets: {
      label: tx("Site girişleri", "Site sign-ins"),
      lead: tx(
        "Giriş isteyen sayfaları okumak için çerez ya da anahtar. Değerler bu bilgisayarda şifreli saklanır ve bir daha gösterilmez.",
        "Cookies or keys for pages behind a sign-in. Values are encrypted on this computer and never shown again.",
      ),
      icon: <KeyIcon />,
    },
    mcp: {
      label: tx("Araç bağlantıları", "Tool connections"),
      lead: tx(
        "Bir değişiklikten sonra önerilebilecek dış araçlar (MCP sunucuları). Siz izin vermeden hiçbiri çalışmaz.",
        "Outside tools (MCP servers) that can be suggested after a change. None runs without your permission.",
      ),
      icon: <PlugIcon />,
    },
    skills: {
      label: tx("Yetenekler", "Skills"),
      lead: tx(
        "Özet yazarken yapay zekânın uyacağı kendi talimatlarınız.",
        "Your own instructions for the AI to follow when it writes summaries.",
      ),
      icon: <FileTextIcon />,
    },
  };

  const renderPanelHead = (tab: SettingsTab): ReactNode => (
    <header className="settings-panel-head">
      <h2>{tabs[tab].label}</h2>
      <p>{tabs[tab].lead}</p>
    </header>
  );

  return (
    <section
      className="settings-view"
      aria-labelledby={headingId}
      data-settings-view="true"
    >
      <div className="settings-side">
        <h1 id={headingId}>{tx("Ayarlar", "Settings")}</h1>
        <div
          className="settings-nav"
          role="tablist"
          aria-orientation="vertical"
          aria-label={tx("Ayar bölümleri", "Settings sections")}
        >
          {SETTINGS_TAB_ORDER.map((tab) => (
            <button
              key={tab}
              ref={(node) => {
                tabRefs.current[tab] = node;
              }}
              id={`settings-tab-${tab}`}
              type="button"
              role="tab"
              className="settings-nav-item"
              aria-selected={activeTab === tab}
              aria-controls={`settings-panel-${tab}`}
              tabIndex={activeTab === tab ? 0 : -1}
              onClick={() => setActiveTab(tab)}
              onKeyDown={handleTabKeyDown}
            >
              {tabs[tab].icon}
              <span>{tabs[tab].label}</span>
            </button>
          ))}
        </div>
      </div>

      <div className="settings-main">
      <div
        id="settings-panel-general"
        role="tabpanel"
        aria-labelledby="settings-tab-general"
        tabIndex={activeTab === "general" ? 0 : -1}
        className="tabpanel"
        hidden={activeTab !== "general"}
      >
        {activeTab === "general" ? (
          <>
            {renderPanelHead("general")}
            <LanguageSetting onLocaleChange={onLocaleChange} />
            <ThemeSetting />
          </>
        ) : null}
      </div>

      <div
        id="settings-panel-secrets"
        role="tabpanel"
        aria-labelledby="settings-tab-secrets"
        tabIndex={activeTab === "secrets" ? 0 : -1}
        className="tabpanel"
        hidden={activeTab !== "secrets"}
      >
        {activeTab === "secrets" ? (
          <div className="settings-stack" data-settings-panel="secrets">
            {renderPanelHead("secrets")}

            {secretsError !== null ? (
              <div
                className="state-banner state-banner--danger"
                role="alert"
                data-settings-error="secrets"
              >
                <AlertOctagonIcon />
                <div className="state-banner-body">
                  <p>{secretsError}</p>
                </div>
              </div>
            ) : null}

            {secretsNotice !== null ? (
              <div
                className="state-banner state-banner--ok"
                role="status"
                aria-live="polite"
                data-settings-notice="secrets"
              >
                <CheckCircleIcon />
                <div className="state-banner-body">
                  <p>{secretsNotice}</p>
                </div>
              </div>
            ) : null}

            <section
              className="xray-card"
              aria-label={tx("Kayıtlı gizli anahtarlar", "Saved secrets")}
            >
              <header className="xray-card-head">
                <h2>{tx("Kayıtlı girişler", "Saved sign-ins")}</h2>
                <span className="xray-card-meta num">
                  {formatCount(secrets.length, locale)}
                </span>
              </header>

              {secretsLoading && secrets.length === 0 ? (
                <p className="xray-empty">
                  {tx("Yükleniyor…", "Loading…")}
                </p>
              ) : secrets.length === 0 ? (
                <p className="xray-empty">
                  {tx(
                    "Henüz kayıtlı giriş yok. Herkese açık sayfalar için gerekmez.",
                    "Nothing saved yet. Public pages do not need this.",
                  )}
                </p>
              ) : (
                <ul className="settings-secret-list" data-secrets-list="true">
                  {secrets.map((item) => {
                    const isRotating = rotatingName === item.name;
                    const isConfirmDelete = confirmDeleteName === item.name;
                    return (
                      <li
                        key={item.secret_id}
                        className="settings-secret-item"
                        data-secret-name={item.name}
                      >
                        <div className="xray-spec-item-top">
                          <div className="xray-spec-item-badges">
                            <strong>{item.name}</strong>
                            <span className="xray-chip">
                              {getSecretKindLabel(item.kind, locale)}
                            </span>
                            <span className="xray-chip num">
                              {tx(
                                `${formatCount(item.referenced_by_source_ids?.length ?? 0, locale)} kaynak`,
                                `${formatCount(item.referenced_by_source_ids?.length ?? 0, locale)} ${(item.referenced_by_source_ids?.length ?? 0) === 1 ? "source" : "sources"}`,
                              )}
                            </span>
                            {(item.referenced_by_mcp_server_ids?.length ?? 0) >
                            0 ? (
                              <span
                                className="xray-chip num"
                                data-secret-mcp-refs={item.name}
                              >
                                {tx(
                                  `${formatCount(item.referenced_by_mcp_server_ids?.length ?? 0, locale)} MCP`,
                                  `${formatCount(item.referenced_by_mcp_server_ids?.length ?? 0, locale)} MCP`,
                                )}
                              </span>
                            ) : null}
                          </div>
                          <time
                            className="xray-time num"
                            dateTime={item.updated_at}
                          >
                            {formatTimestampTr(item.updated_at, now, locale)}
                          </time>
                        </div>

                        <p className="xray-helper-text">
                          {tx("Alan adları:", "Allowed domains:")}{" "}
                          <code>{item.allowed_domains.join(", ")}</code>
                        </p>

                        <div className="xray-spec-actions">
                          <button
                            type="button"
                            className="btn quiet"
                            data-rotate-secret={item.name}
                            onClick={() => handleStartRotate(item)}
                          >
                            {tx("Değiştir", "Rotate")}
                          </button>

                          {!isConfirmDelete ? (
                            <button
                              type="button"
                              className="btn quiet"
                              data-delete-secret={item.name}
                              onClick={() => {
                                setConfirmDeleteName(item.name);
                                setRotatingName(null);
                              }}
                            >
                              {tx("Sil", "Delete")}
                            </button>
                          ) : null}
                        </div>

                        {isRotating ? (
                          <div
                            className="xray-inline-confirm"
                            data-rotate-form={item.name}
                          >
                            <div className="xray-field-grid">
                              <div className="xray-field">
                                <label htmlFor={`rotate-val-${item.secret_id}`}>
                                  {tx("Yeni değer (isteğe bağlı)", "New value (optional)")}
                                </label>
                                <input
                                  id={`rotate-val-${item.secret_id}`}
                                  type="password"
                                  autoComplete="new-password"
                                  className="xray-input"
                                  value={rotateValue}
                                  onChange={(e) =>
                                    setRotateValue(e.target.value)
                                  }
                                />
                              </div>
                              <div className="xray-field">
                                <label htmlFor={`rotate-dom-${item.secret_id}`}>
                                  {tx("İzin verilen alan adları", "Allowed domains")}
                                </label>
                                <input
                                  id={`rotate-dom-${item.secret_id}`}
                                  type="text"
                                  className="xray-input"
                                  value={rotateDomains}
                                  onChange={(e) =>
                                    setRotateDomains(e.target.value)
                                  }
                                />
                              </div>
                            </div>
                            <div className="xray-inline-confirm-actions">
                              <button
                                type="button"
                                className="btn primary"
                                disabled={savingRotate}
                                onClick={() => handleSaveRotate(item.name)}
                              >
                                {tx("Güncelle", "Update")}
                              </button>
                              <button
                                type="button"
                                className="btn quiet"
                                disabled={savingRotate}
                                onClick={() => setRotatingName(null)}
                              >
                                {tx("Vazgeç", "Cancel")}
                              </button>
                            </div>
                          </div>
                        ) : null}

                        {isConfirmDelete ? (
                          <div
                            className="xray-inline-confirm"
                            data-delete-confirm={item.name}
                          >
                            <p>
                              {tx(
                                `"${item.name}" kalıcı olarak silinsin mi?`,
                                `Permanently delete "${item.name}"?`,
                              )}
                            </p>
                            <div className="xray-inline-confirm-actions">
                              <button
                                type="button"
                                className="btn primary"
                                disabled={deletingName === item.name}
                                data-confirm-delete-secret={item.name}
                                onClick={() => handleDeleteSecret(item.name)}
                              >
                                {tx("Silmeyi onayla", "Confirm delete")}
                              </button>
                              <button
                                type="button"
                                className="btn quiet"
                                disabled={deletingName === item.name}
                                onClick={() => setConfirmDeleteName(null)}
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

            <Reveal label={tx("Yeni giriş bilgisi ekle", "Add a sign-in")}>
            <form
              className="settings-form"
              onSubmit={handleCreateSecret}
              data-secret-create-form="true"
            >
              <div className="xray-field-grid">
                <div className="xray-field">
                  <label htmlFor={secretNameId}>
                    {tx("Ad", "Name")}
                  </label>
                  <input
                    id={secretNameId}
                    type="text"
                    className="xray-input"
                    placeholder="portal_token"
                    value={newName}
                    onChange={(e) => setNewName(e.target.value)}
                    required
                  />
                </div>

                <div className="xray-field">
                  <label htmlFor={secretKindId}>{tx("Tür", "Kind")}</label>
                  <select
                    id={secretKindId}
                    className="xray-select"
                    value={newKind}
                    onChange={(e) => setNewKind(e.target.value as SecretKind)}
                  >
                    <option value="header">
                      {getSecretKindLabel("header", locale)}
                    </option>
                    <option value="cookie">
                      {getSecretKindLabel("cookie", locale)}
                    </option>
                    <option value="mcp_token">
                      {getSecretKindLabel("mcp_token", locale)}
                    </option>
                  </select>
                </div>

                <div className="xray-field">
                  <label htmlFor={secretDomainsId}>
                    {tx(
                      "İzin verilen alan adları (virgülle)",
                      "Allowed domains (comma-separated)",
                    )}
                  </label>
                  <input
                    id={secretDomainsId}
                    type="text"
                    className="xray-input"
                    placeholder="example.org, portal.example.org"
                    value={newDomains}
                    onChange={(e) => setNewDomains(e.target.value)}
                    required
                  />
                </div>

                <div className="xray-field">
                  <label htmlFor={secretValueId}>
                    {tx("Değer", "Secret value")}
                  </label>
                  <input
                    id={secretValueId}
                    type="password"
                    autoComplete="new-password"
                    className="xray-input"
                    value={newValue}
                    onChange={(e) => setNewValue(e.target.value)}
                    required
                  />
                </div>
              </div>

              <div className="xray-editor-actions">
                <button
                  type="submit"
                  className="btn primary"
                  disabled={creatingSecret}
                  aria-busy={creatingSecret}
                  data-action="create-secret"
                >
                  <PlusIcon />
                  <span>{tx("Kaydet", "Save")}</span>
                </button>
              </div>
            </form>
            </Reveal>
          </div>
        ) : null}
      </div>

      <div
        id="settings-panel-models"
        role="tabpanel"
        aria-labelledby="settings-tab-models"
        tabIndex={activeTab === "models" ? 0 : -1}
        className="tabpanel"
        hidden={activeTab !== "models"}
      >
        {activeTab === "models" ? (
          <div className="settings-stack" data-settings-panel="models">
            {renderPanelHead("models")}
            <SummarySetting />
            {modelConfigs !== null ? (
              <div
                className="xray-notice-bar"
                data-billing-guard={
                  modelConfigs.paid_models_allowed ? "paid-allowed" : "free-only"
                }
              >
                {modelConfigs.paid_models_allowed ? (
                  <AlertTriangleIcon />
                ) : (
                  <ShieldCheckIcon />
                )}
                <span>
                  {modelConfigs.paid_models_allowed
                    ? tx(
                        "Ücretli modeller etkinleştirildi — model maliyetlerini takip edin.",
                        "Paid models are enabled — monitor your provider usage.",
                      )
                    : tx(
                        "Ücretsiz model koruması etkin: yalnızca ':free' modelleri kabul edilir.",
                        "Free-model guard active: only ':free' models are permitted.",
                      )}
                </span>
              </div>
            ) : null}

            {modelsError !== null ? (
              <div
                className="state-banner state-banner--danger"
                role="alert"
                data-settings-error="models"
              >
                <AlertOctagonIcon />
                <div className="state-banner-body">
                  <p>{modelsError}</p>
                </div>
              </div>
            ) : null}

            {modelsNotice !== null ? (
              <div
                className="state-banner state-banner--ok"
                role="status"
                aria-live="polite"
                data-settings-notice="models"
              >
                <CheckCircleIcon />
                <div className="state-banner-body">
                  <p>{modelsNotice}</p>
                </div>
              </div>
            ) : null}

            <section
              className="xray-card"
              aria-label={tx("Rol model yapılandırması", "Role model configuration")}
            >
              <header className="xray-card-head">
                <h2>{tx("Model sırası", "Model order")}</h2>
                <div className="settings-role-picker">
                  <label htmlFor={roleSelectId}>
                    {tx("Hangi iş için?", "For which job?")}
                  </label>
                  <select
                    id={roleSelectId}
                    className="xray-select"
                    value={selectedRole}
                    onChange={(e) =>
                      handleSelectRole(e.target.value as RoleName)
                    }
                  >
                    {ROLE_ORDER.map((role) => (
                      <option key={role} value={role}>
                        {getRoleLabel(role, locale)}
                      </option>
                    ))}
                  </select>
                </div>
              </header>

              {modelsLoading && modelConfigs === null ? (
                <p className="xray-empty">
                  {tx("Model yapılandırması yükleniyor…", "Loading model configs…")}
                </p>
              ) : (
                <div className="settings-targets-list">
                  {draftTargets.map((target, index) => (
                    <div
                      key={`${selectedRole}-${index}`}
                      className="settings-target-card"
                      data-model-target={index}
                    >
                      <div className="xray-field-grid model-row">
                        <div className="xray-field">
                          <label htmlFor={`mt-${selectedRole}-${index}-model`}>
                            {tx("Model kimliği", "Model ID")}
                          </label>
                          <input
                            id={`mt-${selectedRole}-${index}-model`}
                            type="text"
                            className="xray-input"
                            value={target.model}
                            onChange={(e) =>
                              handleUpdateTargetField(
                                index,
                                "model",
                                e.target.value,
                              )
                            }
                          />
                        </div>

                        <div className="xray-field">
                          <label htmlFor={`mt-${selectedRole}-${index}-prov`}>
                            {tx("Sağlayıcı", "Provider")}
                          </label>
                          <select
                            id={`mt-${selectedRole}-${index}-prov`}
                            className="xray-select"
                            value={target.provider}
                            onChange={(e) =>
                              handleUpdateTargetField(
                                index,
                                "provider",
                                e.target.value as ModelTargetDTO["provider"],
                              )
                            }
                          >
                            <option value="openrouter">openrouter</option>
                            <option value="openai_compat">openai_compat</option>
                          </select>
                        </div>

                        <div className="xray-field">
                          <label htmlFor={`mt-${selectedRole}-${index}-prio`}>
                            {tx("Sıra", "Order")}
                          </label>
                          <input
                            id={`mt-${selectedRole}-${index}-prio`}
                            type="number"
                            min={1}
                            max={1000}
                            className="xray-input num"
                            value={target.priority}
                            onChange={(e) =>
                              handleUpdateTargetField(
                                index,
                                "priority",
                                Math.max(
                                  1,
                                  Number.parseInt(e.target.value, 10) || 1,
                                ),
                              )
                            }
                          />
                        </div>

                        <div className="xray-field xray-field--checkbox">
                          <label className="xray-checkbox-label">
                            <input
                              type="checkbox"
                              checked={target.enabled ?? true}
                              onChange={(e) =>
                                handleUpdateTargetField(
                                  index,
                                  "enabled",
                                  e.target.checked,
                                )
                              }
                            />
                            <span>{tx("Etkin", "Enabled")}</span>
                          </label>
                        </div>
                      </div>

                      <Reveal kind="more" label={tx("Gelişmiş", "Advanced")}>
                      <div className="xray-field-grid">
                        <div className="xray-field">
                          <label htmlFor={`mt-${selectedRole}-${index}-name`}>
                            {tx("Kısa ad", "Short name")}
                          </label>
                          <input
                            id={`mt-${selectedRole}-${index}-name`}
                            type="text"
                            className="xray-input"
                            value={target.target_name}
                            onChange={(e) =>
                              handleUpdateTargetField(
                                index,
                                "target_name",
                                e.target.value,
                              )
                            }
                          />
                        </div>

                        <div className="xray-field">
                          <label htmlFor={`mt-${selectedRole}-${index}-url`}>
                            {tx(
                              "Uç nokta (isteğe bağlı base_url)",
                              "Endpoint (optional base_url)",
                            )}
                          </label>
                          <input
                            id={`mt-${selectedRole}-${index}-url`}
                            type="url"
                            className="xray-input"
                            placeholder={tx(
                              "Varsayılan sağlayıcı uç noktası",
                              "Default provider endpoint",
                            )}
                            value={target.base_url ?? ""}
                            onChange={(e) =>
                              handleUpdateTargetField(
                                index,
                                "base_url",
                                e.target.value.trim().length > 0
                                  ? e.target.value
                                  : null,
                              )
                            }
                          />
                        </div>

                        <div className="xray-field">
                          <label htmlFor={`mt-${selectedRole}-${index}-timeout`}>
                            {tx("Zaman aşımı (sn)", "Timeout (s)")}
                          </label>
                          <input
                            id={`mt-${selectedRole}-${index}-timeout`}
                            type="number"
                            min={1}
                            max={300}
                            className="xray-input num"
                            value={target.timeout_s ?? 30}
                            onChange={(e) =>
                              handleUpdateTargetField(
                                index,
                                "timeout_s",
                                Math.max(
                                  1,
                                  Number.parseFloat(e.target.value) || 30,
                                ),
                              )
                            }
                          />
                        </div>

                        <div className="xray-field">
                          <label htmlFor={`mt-${selectedRole}-${index}-maxtok`}>
                            {tx("Maks. token", "Max tokens")}
                          </label>
                          <input
                            id={`mt-${selectedRole}-${index}-maxtok`}
                            type="number"
                            min={64}
                            max={65536}
                            className="xray-input num"
                            value={target.max_tokens ?? 4096}
                            onChange={(e) =>
                              handleUpdateTargetField(
                                index,
                                "max_tokens",
                                Math.max(
                                  64,
                                  Number.parseInt(e.target.value, 10) || 4096,
                                ),
                              )
                            }
                          />
                        </div>
                      </div>
                      </Reveal>

                      {draftTargets.length > 1 ? (
                        <div className="xray-spec-actions">
                          <button
                            type="button"
                            className="btn quiet"
                            onClick={() => handleRemoveTarget(index)}
                          >
                            {tx("Modeli kaldır", "Remove model")}
                          </button>
                        </div>
                      ) : null}
                    </div>
                  ))}

                  <div className="xray-editor-actions">
                    <button
                      type="button"
                      className="btn quiet"
                      onClick={handleAddTarget}
                    >
                      <PlusIcon />
                      <span>{tx("Yedek model ekle", "Add a backup model")}</span>
                    </button>

                    <button
                      type="button"
                      className="btn primary"
                      disabled={savingModels || draftTargets.length === 0}
                      aria-busy={savingModels}
                      data-action="save-model-configs"
                      onClick={handleSaveModels}
                    >
                      <CheckCircleIcon />
                      <span>{tx("Değişiklikleri kaydet", "Save changes")}</span>
                    </button>
                  </div>
                </div>
              )}
            </section>

            {workspaceUsage !== null ? (
              <section
                className="xray-card"
                aria-label={tx("Çalışma alanı kullanımı", "Workspace usage")}
                data-workspace-usage="true"
              >
                <header className="xray-card-head">
                  <h2>{tx("Kullanım", "Usage")}</h2>
                </header>
                <div className="xray-kpi-row">
                  <div className="xray-kpi">
                    <span className="xray-kpi-label">
                      {tx("Son 7 gün", "Last 7 days")}
                    </span>
                    <strong className="xray-kpi-value num">
                      {formatCount(workspaceUsage.total_tokens_7d, locale)}{" "}
                      {tx("token", "tokens")}
                    </strong>
                  </div>
                  <div className="xray-kpi">
                    <span className="xray-kpi-label">
                      {tx("Son 30 gün", "Last 30 days")}
                    </span>
                    <strong className="xray-kpi-value num">
                      {formatCount(workspaceUsage.total_tokens_30d, locale)}{" "}
                      {tx("token", "tokens")}
                    </strong>
                  </div>
                  <div className="xray-kpi">
                    <span className="xray-kpi-label">
                      {tx("Yapay zekâsız kontrol (30 gün)", "Checks without AI (30 days)")}
                    </span>
                    <strong className="xray-kpi-value num">
                      {locale === "en"
                        ? `${Math.round(workspaceUsage.steady_state_zero_cost_ratio * 100)}%`
                        : `%${Math.round(workspaceUsage.steady_state_zero_cost_ratio * 100)}`}
                    </strong>
                  </div>
                </div>
              </section>
            ) : null}
          </div>
        ) : null}
      </div>

      <div
        id="settings-panel-mcp"
        role="tabpanel"
        aria-labelledby="settings-tab-mcp"
        tabIndex={activeTab === "mcp" ? 0 : -1}
        className="tabpanel"
        hidden={activeTab !== "mcp"}
      >
        {activeTab === "mcp" ? (
          <>
            {renderPanelHead("mcp")}
            <McpServersTab
              secrets={secrets}
              onSecretsMutated={loadSecrets}
              now={now}
            />
          </>
        ) : null}
      </div>

      <div
        id="settings-panel-skills"
        role="tabpanel"
        aria-labelledby="settings-tab-skills"
        tabIndex={activeTab === "skills" ? 0 : -1}
        className="tabpanel"
        hidden={activeTab !== "skills"}
      >
        {activeTab === "skills" ? (
          <>
            {renderPanelHead("skills")}
            <SkillsTab radars={radars} now={now} />
          </>
        ) : null}
      </div>

      <div
        id="settings-panel-preferences"
        role="tabpanel"
        aria-labelledby="settings-tab-preferences"
        tabIndex={activeTab === "preferences" ? 0 : -1}
        className="tabpanel"
        hidden={activeTab !== "preferences"}
      >
        {activeTab === "preferences" ? (
          <>
            {renderPanelHead("preferences")}
            <PreferencesTab radars={radars} now={now} />
          </>
        ) : null}
      </div>
      </div>
    </section>
  );
}
